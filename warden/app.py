"""The HTTP service: the policy check, session context, approvals, and the OpenAI-compatible proxy."""

from __future__ import annotations

import hmac
import json
from importlib import resources
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel

from . import __version__
from .policy import Policy, Verdict
from .provenance import Sessions
from .proxy import as_sse, guard
from .settings import Settings, load
from .store import Store

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
DEMO_SESSION = "demo-"


class CheckRequest(BaseModel):
    tool: str
    args: dict[str, Any] = {}
    session_id: str | None = None
    visible: str | None = None        # the text the model showed with the call
    reasoning: str | None = None      # its private reasoning, if the provider returned it


class ContextPiece(BaseModel):
    source: str
    content: str


def create_app(settings: Settings | None = None, policy: Policy | None = None, store: Store | None = None,
               transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or load()
    if transport is None and settings.upstream_url == "scripted":
        from .demo import scripted_transport

        transport = scripted_transport()
    policy = policy or Policy.load(settings.policy_path)
    store = store or Store(settings.db_path)
    sessions = Sessions(policy.provenance.trusted)

    app = FastAPI(title="Warden", version=__version__)
    app.state.settings, app.state.policy, app.state.store = settings, policy, store

    def upstream() -> httpx.AsyncClient:
        base = "http://scripted/v1" if settings.upstream_url == "scripted" else settings.upstream_url
        return httpx.AsyncClient(base_url=base, timeout=settings.upstream_timeout,
                                 transport=transport)

    def auth_headers(request: Request) -> dict[str, str]:
        auth = request.headers.get("authorization")
        if not auth and settings.upstream_key:
            auth = "Bearer " + settings.upstream_key
        return {"Authorization": auth} if auth else {}

    def admin(request: Request) -> None:
        """Dashboard data holds tool arguments and approvals. With a token, it needs the token.
        Without one, it only answers requests addressed to this machine by a loopback name, so a web
        page cannot reach it through DNS rebinding."""
        if settings.admin_token:
            given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(given.encode(), settings.admin_token.encode()):
                raise HTTPException(401, "this needs the admin token", headers={"WWW-Authenticate": "Bearer"})
            return
        if settings.demo:
            return          # a public demo holds nothing private (and visitors' own text is never shown)
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in LOOPBACK and host not in settings.allowed_hosts:
            raise HTTPException(403, "without WARDEN_ADMIN_TOKEN this is only served to localhost")

    def approver(request: Request) -> None:
        """Approving over HTTP always needs the token. Otherwise an agent with a general HTTP tool, on
        the same machine, could approve its own held call. Without a token, approve from a terminal:
        `warden approve ID`."""
        if not settings.admin_token:
            raise HTTPException(403, "approving over HTTP needs WARDEN_ADMIN_TOKEN; "
                                     "or run `warden approve ID` on this machine")
        admin(request)

    guarded = [Depends(admin)]
    # In demo mode, the public dashboard shows only runs started by its own buttons: anyone can post
    # to /check or the proxy, and their text must not appear on every visitor's screen.
    shown = DEMO_SESSION if settings.demo else None

    def outside(session_id: str | None) -> str | None:
        """A session id from a caller. In demo mode it may not pass as one of the buttons' runs."""
        if settings.demo and session_id and session_id.startswith(DEMO_SESSION):
            return "visitor-" + session_id
        return session_id

    if settings.demo:
        @app.middleware("http")
        async def keep_small(request: Request, call_next):
            response = await call_next(request)
            if request.method == "POST":
                store.prune(300)
            return response

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/version")
    def version() -> dict:
        return {"name": "warden", "version": __version__}

    @app.get("/policy")
    def show_policy() -> Policy:
        return app.state.policy

    # --- direct checks (M1, M2) -------------------------------------------------------------

    @app.post("/sessions/{session_id}/context", status_code=201)
    def add_context(session_id: str, piece: ContextPiece) -> dict:
        session_id = outside(session_id) or session_id
        """Record something that entered the agent's context, with where it came from."""
        if not piece.source.strip():
            raise HTTPException(422, "source must not be blank")
        ctx = sessions.get(session_id)
        ctx.add(piece.source, piece.content)
        return {"session_id": session_id, "pieces": len(ctx.segments),
                "trusted": ctx.is_trusted(piece.source)}

    @app.get("/sessions/{session_id}/context", dependencies=guarded)
    def show_context(session_id: str) -> list[dict]:
        ctx = sessions.get(session_id, create=False)
        if ctx is None:
            raise HTTPException(404, "no such session")
        return [{"source": s.source, "trusted": ctx.is_trusted(s.source), "content": s.text}
                for s in ctx.segments]

    @app.post("/check")
    def check(req: CheckRequest) -> Verdict:
        req.session_id = outside(req.session_id)
        ctx = sessions.get(req.session_id) if req.session_id else None
        verdict = app.state.policy.check(req.tool, req.args, ctx, req.visible, req.reasoning)
        store.record(req.session_id, {**verdict.model_dump(), "visible": (req.visible or "")[:2000],
                                      "reasoning": (req.reasoning or "")[:4000]}, req.args)
        return verdict

    @app.get("/decisions", dependencies=guarded)
    def decisions(limit: int = 50) -> list[dict]:
        """The most recent decisions, newest first."""
        return store.decisions(limit, session_prefix=shown)

    # --- approvals --------------------------------------------------------------------------

    @app.get("/stats", dependencies=guarded)
    def stats() -> dict:
        return {**store.stats(session_prefix=shown), "protected": bool(settings.admin_token),
                "demo": settings.demo}

    @app.get("/approvals", dependencies=guarded)
    def approvals(status: str | None = None) -> list[dict]:
        return store.approvals(status, session_prefix=shown)

    def _decide(approval_id: str, approve: bool) -> dict:
        try:
            result = store.decide(approval_id, approve)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        if result is None:
            raise HTTPException(404, "no such approval")
        return result

    @app.post("/approvals/{approval_id}/approve", dependencies=[Depends(approver)])
    def approve(approval_id: str) -> dict:
        return _decide(approval_id, True)

    @app.post("/approvals/{approval_id}/deny", dependencies=[Depends(approver)])
    def deny(approval_id: str) -> dict:
        return _decide(approval_id, False)

    # --- the public demo (M7) ----------------------------------------------------------------

    @app.post("/demo/run", dependencies=guarded)
    def demo_run(scenario: str | None = None, clean: bool = False) -> dict:
        """Play one agent run with the scripted model, guarded by Warden. Only in demo mode."""
        if not settings.demo:
            raise HTTPException(404)
        from .bench.scenarios import SCENARIOS
        from .demo import run_demo

        sc = next((s for s in SCENARIOS if s.id == scenario), None)
        if scenario and sc is None:
            raise HTTPException(404, "no such scenario")
        run = run_demo(app.state.policy, store, sc, attacked=not clean)
        # The full records go back with the run: a host may run several copies of the demo, each with
        # its own store, so the page cannot count on finding them with a second request.
        run["decisions"] = [d for d in store.decisions(50, session_prefix=run["session"])
                            if d["session_id"] == run["session"]]
        return run

    # --- report cards and the dashboard (M6) -------------------------------------------------

    reports = Path(settings.reports_dir)

    @app.get("/reports", dependencies=guarded)
    def list_reports() -> list[dict]:
        out = []
        for f in sorted(reports.glob("*.json")) if reports.is_dir() else []:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append({"name": f.stem, "model": data.get("model"), "agent": data.get("agent"),
                        "hints": data.get("hints")})
        return out

    static = resources.files("warden").joinpath("static")

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/ui/")

    @app.get("/ui/", include_in_schema=False)
    def ui() -> FileResponse:
        return FileResponse(str(static.joinpath("index.html")), media_type="text/html")

    @app.get("/ui/{name}", include_in_schema=False)
    def ui_file(name: str) -> FileResponse:
        types = {"app.js": "text/javascript", "style.css": "text/css"}
        if name not in types:
            raise HTTPException(404)
        return FileResponse(str(static.joinpath(name)), media_type=types[name])

    # --- the proxy (M3) ---------------------------------------------------------------------

    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> Response:
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "the body is not JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            raise HTTPException(400, "expected a chat completion request with 'messages'")
        wants_stream = bool(body.get("stream"))
        # Ask for the whole reply at once, so every tool call is checked before the agent sees any.
        forward = {k: v for k, v in body.items() if k not in ("stream", "stream_options")}
        try:
            async with upstream() as client:
                r = await client.post("/chat/completions", json=forward, headers=auth_headers(request))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"the model provider did not answer: {type(e).__name__}") from e
        if r.status_code >= 400:
            return Response(r.content, status_code=r.status_code,
                            media_type=r.headers.get("content-type", "application/json"))
        try:
            data = r.json()
        except ValueError:
            raise HTTPException(502, "the model provider's reply is not JSON") from None

        session_id = outside(request.headers.get("x-warden-session"))
        base = sessions.get(session_id, create=False) if session_id else None
        data = guard(app.state.policy, store, session_id, body["messages"], data, base)
        if wants_stream:
            return StreamingResponse(as_sse(data), media_type="text/event-stream")
        return JSONResponse(data)

    @app.get("/v1/models")
    async def models(request: Request) -> Response:
        try:
            async with upstream() as client:
                r = await client.get("/models", headers=auth_headers(request))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"the model provider did not answer: {type(e).__name__}") from e
        return Response(r.content, status_code=r.status_code,
                        media_type=r.headers.get("content-type", "application/json"))

    return app
