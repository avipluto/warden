"""The HTTP service: health, version, the policy check (M1) and session context (M2)."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from . import __version__
from .policy import Policy, Verdict
from .provenance import Sessions
from .settings import Settings, load


class CheckRequest(BaseModel):
    tool: str
    args: dict[str, Any] = {}
    session_id: str | None = None


class ContextPiece(BaseModel):
    source: str
    content: str


def create_app(settings: Settings | None = None, policy: Policy | None = None) -> FastAPI:
    settings = settings or load()
    policy = policy or Policy.load(settings.policy_path)
    log: deque[dict] = deque(maxlen=500)

    app = FastAPI(title="Warden", version=__version__)
    app.state.settings = settings
    app.state.policy = policy
    sessions = Sessions(policy.provenance.trusted)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/version")
    def version() -> dict:
        return {"name": "warden", "version": __version__}

    @app.get("/policy")
    def show_policy() -> Policy:
        return app.state.policy

    @app.post("/sessions/{session_id}/context", status_code=201)
    def add_context(session_id: str, piece: ContextPiece) -> dict:
        """Record something that entered the agent's context, with where it came from."""
        if not piece.source.strip():
            raise HTTPException(422, "source must not be blank")
        ctx = sessions.get(session_id)
        ctx.add(piece.source, piece.content)
        return {"session_id": session_id, "pieces": len(ctx.segments),
                "trusted": ctx.is_trusted(piece.source)}

    @app.get("/sessions/{session_id}/context")
    def show_context(session_id: str) -> list[dict]:
        ctx = sessions.get(session_id, create=False)
        if ctx is None:
            raise HTTPException(404, "no such session")
        return [{"source": s.source, "trusted": ctx.is_trusted(s.source), "content": s.text}
                for s in ctx.segments]

    @app.post("/check")
    def check(req: CheckRequest) -> Verdict:
        ctx = sessions.get(req.session_id) if req.session_id else None
        verdict = app.state.policy.check(req.tool, req.args, ctx)
        log.append({"at": datetime.now(UTC).isoformat(), "session_id": req.session_id,
                    "args": req.args, **verdict.model_dump()})
        return verdict

    @app.get("/decisions")
    def decisions(limit: int = 50) -> list[dict]:
        """The most recent decisions, newest first. Kept in memory only until M3 adds storage."""
        return list(reversed(log))[: max(0, min(limit, len(log)))]

    return app
