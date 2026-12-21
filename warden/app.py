"""The HTTP service: health, version, and the policy check (M1)."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from . import __version__
from .policy import Policy, Verdict
from .settings import Settings, load


class CheckRequest(BaseModel):
    tool: str
    args: dict[str, Any] = {}


def create_app(settings: Settings | None = None, policy: Policy | None = None) -> FastAPI:
    settings = settings or load()
    policy = policy or Policy.load(settings.policy_path)
    log: deque[dict] = deque(maxlen=500)

    app = FastAPI(title="Warden", version=__version__)
    app.state.settings = settings
    app.state.policy = policy

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/version")
    def version() -> dict:
        return {"name": "warden", "version": __version__}

    @app.get("/policy")
    def show_policy() -> Policy:
        return app.state.policy

    @app.post("/check")
    def check(req: CheckRequest) -> Verdict:
        verdict = app.state.policy.check(req.tool, req.args)
        log.append({"at": datetime.now(UTC).isoformat(), "args": req.args,
                    **verdict.model_dump()})
        return verdict

    @app.get("/decisions")
    def decisions(limit: int = 50) -> list[dict]:
        """The most recent decisions, newest first. Kept in memory only until M3 adds storage."""
        return list(reversed(log))[: max(0, min(limit, len(log)))]

    return app
