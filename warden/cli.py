"""Command line: `warden serve` runs the service, `warden version` prints the version."""

from __future__ import annotations

import argparse

from . import __version__
from .settings import load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="warden")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the Warden service")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    sub.add_parser("version", help="print the version")
    args = parser.parse_args(argv)

    if args.command == "version":
        print(__version__)
        return 0

    import uvicorn

    from .app import create_app

    settings = load()
    uvicorn.run(create_app(settings), host=args.host if args.host is not None else settings.host,
                port=args.port if args.port is not None else settings.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
