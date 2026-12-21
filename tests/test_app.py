from fastapi.testclient import TestClient

from warden import __version__
from warden.app import create_app
from warden.cli import main
from warden.policy import Policy
from warden.settings import load


def test_health():
    client = TestClient(create_app(policy=Policy()), base_url="http://localhost")
    assert client.get("/health").json() == {"status": "ok"}


def test_version_endpoint():
    client = TestClient(create_app(policy=Policy()), base_url="http://localhost")
    assert client.get("/version").json() == {"name": "warden", "version": __version__}


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("WARDEN_PORT", "9001")
    monkeypatch.setenv("WARDEN_UPSTREAM_URL", "https://api.groq.com/openai/v1")
    s = load()
    assert s.port == 9001
    assert s.upstream_url == "https://api.groq.com/openai/v1"


def test_cli_version(capsys):
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == __version__
