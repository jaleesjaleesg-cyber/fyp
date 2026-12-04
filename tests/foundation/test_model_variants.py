"""Dynamic official variants, immutable pins, monitoring and blocked transfers."""
import base64,hashlib,json,os,threading,time
import pytest
from fyp_contracts.models import OfficialVariant,PinVariant,SourceMonitor
from fyp_supervisor.models import Models,ModelError
from test_models import registry,make_models,finished,blob,MT
from engine_stub import wait_for

def request(tag='small'):return OfficialVariant(repository='demo',tag=tag)

def test_preview_pins_downloads_and_survives_restart(manager_factory,registry):
    manager=manager_factory();models=make_models(manager,registry)
    preview=models.review_variant(request());assert models.installed()==[]
    assert preview['entry']['quantization']=='Not specified'
    assert not any(json.loads(registry.manifests['small'])['layers'][0]['digest'] in path for path in registry.requests)
    pin=PinVariant(repository='demo',tag='small',manifest_sha256=preview['manifest_sha256'])
    models.pin_variant(pin);pinned=preview['entry'];assert (manager.profile/'official-pins.json').stat().st_mode&0o777==0o600
    # Upstream publishes a real new version (new weight bytes); it cannot change our accepted bytes or overwrite the older one.
    data=json.loads(registry.manifests['small']);weights=os.urandom(500_000);registry.blobs[blob(weights)['digest']]=weights
    data['layers'][0]=dict(blob(weights),mediaType=MT+'model');registry.manifests['small']=json.dumps(data).encode()
    models.download(pinned['id']);assert finished(models)['state']=='complete'
    assert models.installed()[0]['name']==pinned['name']
    assert models.installed()[0]['status']=='verified'
    loaded=make_models(manager,registry)
    assert loaded._entry(pinned['id'])['manifest_sha256']==pin.manifest_sha256
    newer=loaded.review_variant(request())
    loaded.pin_variant(PinVariant(repository='demo',tag='small',manifest_sha256=newer['manifest_sha256']))
    loaded.download(newer['entry']['id']);assert finished(loaded)['state']=='complete'
    assert {m['name'] for m in loaded.installed()}=={pinned['name'],newer['entry']['name']}
    from fyp_supervisor.model_files import installed_records
    records=installed_records(manager.models_dir)
    assert records[pinned['name']]['sha256']!=records[newer['entry']['name']]['sha256']==blob(weights)['digest'][7:]
    deleted=loaded.delete(newer['entry']['name']);assert loaded.installed()[0]['name']==pinned['name']
    assert deleted['freed_bytes']>=len(weights) and deleted['shared_kept']==2  # Config and template stay for the older version.
    assert loaded.installed()[0]['status']=='verified'
    assert any(r['changed'] for r in loaded.check_updates()['results'] if r['id']==pinned['id'])


def test_pin_rechecks_source_and_rejects_changed_preview(manager_factory,registry):
    models=make_models(manager_factory(),registry);preview=models.review_variant(request())
    registry.manifests['small']+=b' '
    with pytest.raises(ModelError,match='changed since preview'):models.pin_variant(PinVariant(repository='demo',tag='small',manifest_sha256=preview['manifest_sha256']))
    assert not models.pins_path.exists()


def test_unsupported_bundle_and_corrupt_config_refused(manager_factory,registry):
    models=make_models(manager_factory(),registry)
    data=json.loads(registry.manifests['small']);data['layers'].append({'mediaType':'application/vnd.ollama.image.projector',**data['layers'][0]})
    data['layers'][-1]['mediaType']='application/vnd.ollama.image.projector'
    registry.manifests['small']=json.dumps(data).encode()
    with pytest.raises(ModelError,match='single-file'):models.review_variant(request())
    registry.corrupt.add(json.loads(registry.manifests['big'])['config']['digest'])
    with pytest.raises(ModelError,match='config failed'):models.review_variant(request('big'))


def test_monitor_is_explicit_and_pauses_in_strict_local(manager_factory,registry):
    manager=manager_factory();models=make_models(manager,registry);models.start()
    try:
        models.next_check=0;time.sleep(1.1);assert not registry.requests
        models.set_monitor(SourceMonitor(enabled=True,interval_hours=1));models.next_check=0
        # Updates and tag discovery are two requests in one monitor cycle.
        # Wait for both before asserting that strict-local starts no new cycle;
        # a request already sent can reach the fixture after the setting changes.
        wait_for(lambda:models.discovered['checked_at'],bool,5)
        assert models.installed()==[]
        manager.store.set_setting('source_access','strict_local');models._interrupt_network()
        seen=len(registry.requests);models.next_check=0;time.sleep(1.2)
        assert len(registry.requests)==seen and models.monitor_status()['paused']
        for call in [lambda:models.review_variant(request()),lambda:models.set_monitor(SourceMonitor(enabled=True))]:
            with pytest.raises(ModelError,match='Strict local'):call()
        models.set_monitor(SourceMonitor(enabled=False));assert not models.monitor_status()['enabled']
    finally:models.close()


def test_blocked_socket_cancel_and_close_are_bounded(manager_factory,registry):
    models=make_models(manager_factory(),registry);registry.slow=10
    models.download('demo-big')
    wait_for(lambda:models.task['bytes_total'],lambda v:v>0)
    # Let the large response block before its first body chunk.
    time.sleep(.15);began=time.monotonic();models.request_cancel()
    result=finished(models,5);assert result['state']=='cancelled',result
    assert time.monotonic()-began<4
    assert not models.installed()
    registry.slow=0;models.download('demo-big');assert finished(models)['state']=='complete'
    registry.slow=10;models.download('demo-small');time.sleep(.15)
    began=time.monotonic();models.close();assert time.monotonic()-began<5
    assert not models.thread.is_alive()


def test_saved_pin_cannot_redirect_storage(manager_factory,registry):
    manager=manager_factory();models=make_models(manager,registry);preview=models.review_variant(request())
    models.pin_variant(PinVariant(repository='demo',tag='small',manifest_sha256=preview['manifest_sha256']))
    content=json.loads(models.pins_path.read_text());content['entries'][0]['storage_tag']='../../outside';models.pins_path.write_text(json.dumps(content))
    recovered=make_models(manager,registry)
    assert recovered.pin_error and not recovered.pins_path.exists()
    assert list(manager.profile.glob('official-pins.invalid-*.json'))


def test_package_import_hashes_files_and_preserves_originals(manager_factory,registry):
    from gguf_fixture import tiny_gguf
    models=make_models(manager_factory(),registry);package=models.imports/'local.fypmodel';package.mkdir(parents=True)
    weights=tiny_gguf();(package/'weights.gguf').write_bytes(weights)
    manifest={'schema_version':1,'id':'local','version':'1','quantization':'q4','format':'gguf',
              'files':[{'path':'weights.gguf','size':len(weights),'sha256':hashlib.sha256(weights).hexdigest()}]}
    (package/'model.json').write_text(json.dumps(manifest))
    models.scan_imports();assert finished(models)['state']=='complete'
    assert len(models.installed())==1 and (package/'weights.gguf').read_bytes()==weights and not registry.requests
    # Unsafe package paths cannot read outside the package or register a model.
    manifest['files'][0]['path']='../outside.gguf';(package/'model.json').write_text(json.dumps(manifest))
    models.scan_imports();assert 'Unsafe package path' in finished(models)['detail']
    assert len(models.installed())==1


def test_reimport_needs_no_second_weight_copy_or_large_reserve(manager_factory,registry):
    from gguf_fixture import tiny_gguf
    from fyp_supervisor.models import RESERVE
    models=make_models(manager_factory(),registry);models.imports.mkdir(parents=True)
    source=models.imports/'same.gguf';source.write_bytes(tiny_gguf())
    models.scan_imports();assert finished(models)['state']=='complete'
    models.free_space=lambda path:RESERVE-1
    models.scan_imports();assert finished(models)['state']=='complete'
    assert len(models.installed())==1


def test_alias_tags_with_identical_manifests_get_distinct_pins(manager_factory,registry):
    manager=manager_factory();models=make_models(manager,registry);registry.manifests['latest']=registry.manifests['small']
    first=models.review_variant(request('small'));second=models.review_variant(request('latest'))
    assert first['manifest_sha256']==second['manifest_sha256'] and first['entry']['id']!=second['entry']['id']
    for tag,preview in [('small',first),('latest',second)]:models.pin_variant(PinVariant(repository='demo',tag=tag,manifest_sha256=preview['manifest_sha256']))
    pins=[e for e in models.catalog_data['entries'] if 'pinned_manifest_b64' in e]
    assert sorted(e['source']['tag'] for e in pins)==['latest','small']
    models.download(second['entry']['id']);assert finished(models)['state']=='complete'
    assert [m['name'] for m in models.installed()]==[second['entry']['name']] and second['entry']['name'].startswith('demo:latest--')
    # Pinning the same name and bytes again is idempotent.
    models.pin_variant(PinVariant(repository='demo',tag='latest',manifest_sha256=second['manifest_sha256']))
    assert len([e for e in models.catalog_data['entries'] if 'pinned_manifest_b64' in e])==2


def test_legacy_pin_ids_still_load(manager_factory,registry):
    manager=manager_factory();models=make_models(manager,registry);preview=models.review_variant(request())
    models.pin_variant(PinVariant(repository='demo',tag='small',manifest_sha256=preview['manifest_sha256']))
    models.download(preview['entry']['id']);assert finished(models)['state']=='complete'
    content=json.loads(models.pins_path.read_text());content['entries'][0]['id']='p'+preview['manifest_sha256'][:63]
    models.pins_path.write_text(json.dumps(content))
    loaded=make_models(manager,registry)
    assert loaded.pin_error is None and loaded.pins_path.exists() and not list(manager.profile.glob('official-pins.invalid-*.json'))
    assert loaded._entry(preview['entry']['id'])['name']==preview['entry']['name']
    assert loaded.installed()[0]['status']=='verified'


def test_one_bad_pin_is_quarantined_alone_and_fields_are_rebuilt(manager_factory,registry):
    manager=manager_factory();models=make_models(manager,registry)
    previews=[models.review_variant(request(tag)) for tag in ('small','big')]
    for tag,preview in zip(('small','big'),previews):models.pin_variant(PinVariant(repository='demo',tag=tag,manifest_sha256=preview['manifest_sha256']))
    models.download(previews[0]['entry']['id']);assert finished(models)['state']=='complete'
    content=json.loads(models.pins_path.read_text())
    good=content['entries'][0];del good['qualification'];good['memory_bytes']='lots';good['summary']=None  # Untrusted, unhashed fields.
    content['entries'][1]['storage_tag']='../../outside';content['entries'].append(['not','an','entry'])
    models.pins_path.write_text(json.dumps(content))
    loaded=make_models(manager,registry)  # Must not crash on the missing qualification.
    assert loaded.pin_error
    entry=loaded._entry(previews[0]['entry']['id'])
    assert entry['qualification']['answer_check'].startswith('not yet qualified') and isinstance(entry['memory_bytes'],int) and entry['summary']
    assert loaded.installed()[0]['status']=='verified' and loaded.installed()[0]['provenance']=='official'
    assert {e['name'] for e in loaded.overview()['catalog']}>={previews[0]['entry']['name']}
    saved=json.loads(loaded.pins_path.read_text())['entries'];assert [e['id'] for e in saved]==[previews[0]['entry']['id']]
    quarantined=[json.loads(p.read_text())['entries'] for p in manager.profile.glob('official-pins.invalid-*.json')]
    assert len(quarantined)==1 and len(quarantined[0])==2
    # A successful re-pin clears the stale recovery message.
    loaded.pin_variant(PinVariant(repository='demo',tag='big',manifest_sha256=previews[1]['manifest_sha256']))
    assert loaded.pin_error is None and loaded.overview()['catalog_error'] is None
