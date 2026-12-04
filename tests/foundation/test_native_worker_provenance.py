"""Vendored native source provenance covers the whole tree, not only listed files."""
from pathlib import Path
import hashlib,importlib.util,json,os
import pytest
ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('build_inference',ROOT/'scripts/build_inference.py');build=importlib.util.module_from_spec(spec);spec.loader.exec_module(build)
sha=lambda data:hashlib.sha256(data).hexdigest()

def test_current_vendored_tree_is_fully_recorded():
    assert build.verify_sources()['revision']

@pytest.fixture
def tree(tmp_path):
    vendor=tmp_path/'vendor';source=vendor/'llama.cpp';(source/'src/models').mkdir(parents=True);(source/'ggml/src/ggml-cuda').mkdir(parents=True)
    (source/'src/models/kept.cpp').write_bytes(b'kept');(source/'src/models/patched.cpp').write_bytes(b'patched')
    (vendor/'patches').mkdir();(vendor/'patches/p.patch').write_bytes(b'diff')
    (vendor/'model-templates').mkdir();(vendor/'model-templates/qwen3-coder-next.jinja').write_bytes(b'tmpl')
    (vendor/'model-templates/provenance.json').write_text(json.dumps({'sha256':sha(b'tmpl')}))
    (vendor/'llama.cpp.provenance.json').write_text(json.dumps({'revision':'r','unmodified_files':{'src/models/kept.cpp':sha(b'kept'),'src/models/patched.cpp':sha(b'original')},
        'local_patches':[{'file':'src/models/patched.cpp','original_sha256':sha(b'original'),'sha256':sha(b'patched'),'patch':'vendor/patches/p.patch','patch_sha256':sha(b'diff')}]}))
    return tmp_path

def test_recorded_and_patched_files_pass(tree):
    assert build.verify_sources(tree)['revision']=='r'

@pytest.mark.parametrize('extra',['ggml/src/ggml-cuda/extra.cu','src/models/x.cpp','.hidden','src/models/kept.cpp.orig'])
def test_unrecorded_file_under_vendored_tree_is_refused(tree,extra):
    (tree/'vendor/llama.cpp'/extra).write_bytes(b'injected')
    with pytest.raises(RuntimeError,match='unrecorded files: '+extra.replace('.','\\.')):build.verify_sources(tree)

def test_links_inside_vendored_tree_are_refused(tree):
    outside=tree/'outside';outside.mkdir();(outside/'y.cpp').write_bytes(b'y')
    os.symlink(outside,tree/'vendor/llama.cpp/src/models/linked')
    with pytest.raises(RuntimeError,match='linked \\(link\\)'):build.verify_sources(tree)

def test_recorded_file_swapped_for_link_is_refused(tree):
    target=tree/'kept.cpp';target.write_bytes(b'kept');kept=tree/'vendor/llama.cpp/src/models/kept.cpp';kept.unlink();os.symlink(target,kept)
    with pytest.raises(RuntimeError,match='kept.cpp \\(link\\)'):build.verify_sources(tree)

def test_modified_listed_file_is_still_refused(tree):
    (tree/'vendor/llama.cpp/src/models/kept.cpp').write_bytes(b'changed')
    with pytest.raises(RuntimeError,match='without a recorded patch'):build.verify_sources(tree)
