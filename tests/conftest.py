import pytest


@pytest.fixture(autouse=True)
def _no_files(monkeypatch):
    """Keep tests from writing a database file into the repo."""
    monkeypatch.setenv("WARDEN_DB", ":memory:")
