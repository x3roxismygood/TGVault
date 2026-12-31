import pytest


@pytest.fixture(autouse=True)
def key_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("TD_KEY_DIR", str(tmp_path / "keys"))
