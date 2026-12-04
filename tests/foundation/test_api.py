from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect
from fyp_supervisor.api import create_app
from fyp_supervisor.store import Store


def test_http_host_origin_and_secret_are_all_checked(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    with TestClient(create_app(store, "secret"), base_url="http://127.0.0.1") as client:
        for headers in [{}, {"Authorization": "Bearer wrong"},
                        {"Authorization": "Bearer secret", "Origin": "https://evil.example"},
                        {"Authorization": "Bearer secret", "Host": "attacker.example"}]:
            assert client.get("/v1/health", headers=headers).status_code == 401
        good = {"Authorization": "Bearer secret"}
        assert client.get("/v1/health", headers=good).json()["mode"] == "local_only"
        assert client.get("/v1/events?after=-1", headers=good).status_code == 400
        assert client.post("/v1/shutdown", headers={**good, "Content-Length": "99999"}).status_code == 413
    store.close()


def test_websocket_auth_origin_and_event_connection(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    with TestClient(create_app(store, "secret"), base_url="http://127.0.0.1") as client:
        for headers in [{}, {"Authorization": "Bearer secret", "Origin": "https://evil.example"}]:
            with pytest.raises(WebSocketDisconnect), client.websocket_connect("ws://127.0.0.1/v1/events/ws", headers=headers):
                pass
        with client.websocket_connect("ws://127.0.0.1/v1/events/ws", headers={"Authorization": "Bearer secret"}) as ws:
            assert ws.receive_json() == {"version": 1, "events": []}
    store.close()
