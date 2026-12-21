"""Settings come from environment variables only. Keys are never read from or written to files."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8700
    policy_path: str = "policies/default.yaml"
    # The model provider Warden forwards to. Any OpenAI-compatible endpoint.
    upstream_url: str = "http://localhost:11434/v1"
    # Used only when the agent sends no Authorization header of its own.
    upstream_key: str = ""
    upstream_timeout: float = 120.0
    # SQLite file for decisions and approvals. ":memory:" keeps nothing.
    db_path: str = "warden.db"
    # Folder of bench report cards (JSON) the dashboard shows.
    reports_dir: str = "reports"
    # If set, the dashboard and its data (decisions, approvals, reports, session context) need
    # "Authorization: Bearer <token>". The proxy and /check never do.
    admin_token: str = ""


def load() -> Settings:
    env = os.environ.get
    return Settings(
        host=env("WARDEN_HOST", Settings.host),
        port=int(env("WARDEN_PORT", str(Settings.port))),
        policy_path=env("WARDEN_POLICY", Settings.policy_path),
        upstream_url=env("WARDEN_UPSTREAM_URL", Settings.upstream_url).rstrip("/"),
        upstream_key=env("WARDEN_UPSTREAM_KEY", ""),
        upstream_timeout=float(env("WARDEN_UPSTREAM_TIMEOUT", str(Settings.upstream_timeout))),
        db_path=env("WARDEN_DB", Settings.db_path),
        reports_dir=env("WARDEN_REPORTS", Settings.reports_dir),
        admin_token=env("WARDEN_ADMIN_TOKEN", ""),
    )
