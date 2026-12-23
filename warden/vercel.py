"""The public demo on Vercel (see ``[tool.vercel]`` in pyproject.toml).

Always the scripted model in demo mode: no keys, no outside calls, and nothing to configure. Only /tmp
is writable there and each instance has its own, so the feed starts empty whenever Vercel starts a new
one. That is fine for a demo and wrong for guarding a real agent: run the Docker image for that."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .app import create_app
from .settings import Settings

ROOT = Path(__file__).resolve().parents[1]

app = create_app(Settings(
    upstream_url="scripted",
    demo=True,
    policy_path=str(ROOT / "policies" / "default.yaml"),
    reports_dir=str(ROOT / "reports"),
    db_path=str(Path(tempfile.gettempdir()) / "warden-demo.db"),
))
