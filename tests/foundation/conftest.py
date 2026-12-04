import hashlib
import pytest
from experiments.legacy_ollama.runtime import RuntimeManager
from fyp_supervisor.store import Store
from engine_stub import STUB


@pytest.fixture
def engine(tmp_path):
    home = tmp_path / "engine"
    (home / "bin").mkdir(parents=True)
    binary = home / "bin/ollama"
    binary.write_text(STUB)
    binary.chmod(0o755)
    pin = {"version": "0.40.15", "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}
    return home, pin


@pytest.fixture
def manager_factory(tmp_path, engine):
    created = []
    store = Store(tmp_path / "state.sqlite")
    def make(mode="ok", **kwargs):
        home, pin = engine
        (home / "mode").write_text(mode)
        kwargs.setdefault("pin", pin)
        kwargs.setdefault("external_candidates", ())
        kwargs.setdefault("runtime_home", home)
        manager = RuntimeManager(store, tmp_path / "profile", models_dir=tmp_path / "models",
                                 stop_timeout=2, health_timeout=8, **kwargs)
        created.append(manager)
        return manager
    yield make
    for manager in created:
        manager.close()
    store.close()


