import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
import pytest
from websockets.sync.client import connect
from websockets.exceptions import InvalidStatus


def call(connection, path, *, token=None, post=False, body=None):
    request = urllib.request.Request(connection['url']+path, data=json.dumps(body or {}).encode() if post else None,
                                     headers={'Authorization':'Bearer '+(token or connection['token']), 'Content-Type':'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=3) as response:
        return json.load(response)


def start(profile):
    process=subprocess.Popen([sys.executable,'-m','fyp_supervisor','--state',str(profile)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    descriptor=profile/'connection.json'
    try:
        for _ in range(120):
            if process.poll() is not None:raise RuntimeError('Supervisor exited')
            if descriptor.exists():
                data=json.loads(descriptor.read_text())
                if data['pid']==process.pid:
                    try:call(data,'/v1/health');return process,data
                    except OSError:pass
            time.sleep(.05)
        raise TimeoutError('Readiness deadline')
    except BaseException:
        process.terminate();process.wait(timeout=5);raise


def stop(process, connection):
    if process.poll() is None:
        try:call(connection,'/v1/shutdown',post=True)
        except OSError:process.terminate()
        try:process.wait(timeout=6)
        except subprocess.TimeoutExpired:process.kill();process.wait()


def test_real_service_auth_event_connection_rotation_and_cleanup(tmp_path):
    profile=tmp_path/'profile';process,first=start(profile)
    try:
        assert (profile/'connection.json').stat().st_mode & 0o777 == 0o600
        assert profile.stat().st_mode & 0o777 == 0o700
        with pytest.raises(urllib.error.HTTPError) as denied:call(first,'/v1/health',token='wrong')
        assert denied.value.code==401
        ws_url=first['url'].replace('http:','ws:')+'/v1/events/ws'
        with pytest.raises(InvalidStatus):connect(ws_url,open_timeout=2)
        with connect(ws_url,additional_headers={'Authorization':'Bearer '+first['token']},open_timeout=2) as socket:
            assert json.loads(socket.recv(timeout=2))['version']==1
        duplicate=subprocess.run([sys.executable,'-m','fyp_supervisor','--state',str(profile)],capture_output=True,timeout=5)
        assert duplicate.returncode!=0
        assert json.loads((profile/'connection.json').read_text())['pid']==process.pid
    finally:stop(process,first)
    assert not (profile/'connection.json').exists()
    process,second=start(profile)
    try:
        assert first['token']!=second['token']
        assert first['identity']==second['identity']
        with pytest.raises(urllib.error.HTTPError):call(second,'/v1/health',token=first['token'])
    finally:stop(process,second)
