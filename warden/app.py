"""The HTTP service. M0 only exposes health and version; the checks arrive in M1 to M4."""

from __future__ import annotations

from fastapi import FastAPI

from . import __version__
from .settings import Settings, load


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load()
    app = FastAPI(title="Warden", version=__version__)
    app.state.settings = settings

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/version")
    def version() -> dict:
        return {"name": "warden", "version": __version__}

    return app
