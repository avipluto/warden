"""Settings come from environment variables only. Keys are never read from or written to files."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8700
    policy_path: str = "policies/default.yaml"
    # The model provider Warden forwards to (M3). Any OpenAI-compatible endpoint.
    upstream_url: str = "http://localhost:11434/v1"


def load() -> Settings:
    env = os.environ.get
    return Settings(
        host=env("WARDEN_HOST", Settings.host),
        port=int(env("WARDEN_PORT", str(Settings.port))),
        policy_path=env("WARDEN_POLICY", Settings.policy_path),
        upstream_url=env("WARDEN_UPSTREAM_URL", Settings.upstream_url),
    )
