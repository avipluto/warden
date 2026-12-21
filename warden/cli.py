"""Command line.

warden serve                          run the service
warden version                        print the version
warden policy-check [FILE]            validate a policy file
warden check TOOL [--args JSON] [--context FILE]
                                      show what the policy decides for one tool call; FILE is a
                                      JSON list of {"source", "content"} pieces of agent context
warden approvals [--all]              list held calls waiting for a human (WARDEN_DB)
warden approve ID / warden deny ID    decide one
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .policy import Policy, PolicyError
from .provenance import Context
from .settings import load


def main(argv: list[str] | None = None) -> int:
    settings = load()
    parser = argparse.ArgumentParser(prog="warden")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the Warden service")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    sub.add_parser("version", help="print the version")
    pc = sub.add_parser("policy-check", help="validate a policy file")
    pc.add_argument("file", nargs="?", default=settings.policy_path)
    ck = sub.add_parser("check", help="show the decision for one tool call")
    ck.add_argument("tool")
    ck.add_argument("--args", default="{}", help="the call's arguments as JSON")
    ck.add_argument("--policy", default=settings.policy_path)
    ck.add_argument("--context", help="JSON file: a list of {source, content} pieces")
    ap = sub.add_parser("approvals", help="list held calls")
    ap.add_argument("--all", action="store_true", help="include decided ones")
    for name in ("approve", "deny"):
        sub.add_parser(name, help=f"{name} a held call").add_argument("id")
    args = parser.parse_args(argv)

    if args.command in ("approvals", "approve", "deny"):
        from .store import Store

        store = Store(settings.db_path)
        if args.command == "approvals":
            rows = store.approvals(None if args.all else "pending")
            for a in rows:
                print(f"{a['id']}  {a['status']:8}  {a['tool']}({json.dumps(a['args'])})\n"
                      f"    {a['reason']}")
            if not rows:
                print("nothing waiting" if not args.all else "no approvals yet")
            return 0
        try:
            result = store.decide(args.id, args.command == "approve")
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        if result is None:
            print(f"no approval {args.id}", file=sys.stderr)
            return 2
        print(f"{result['id']} {result['status']}")
        return 0

    if args.command == "version":
        print(__version__)
        return 0

    if args.command in ("policy-check", "check"):
        path = args.file if args.command == "policy-check" else args.policy
        try:
            policy = Policy.load(path)
        except (OSError, PolicyError) as e:
            print(f"{path}: {e}", file=sys.stderr)
            return 2
        if args.command == "policy-check":
            print(f"{path}: ok, {len(policy.rules)} rules, default {policy.default}")
            return 0
        try:
            call_args = json.loads(args.args)
        except json.JSONDecodeError as e:
            print(f"--args is not valid JSON: {e}", file=sys.stderr)
            return 2
        if not isinstance(call_args, dict):
            print("--args must be a JSON object", file=sys.stderr)
            return 2
        context = None
        if args.context:
            try:
                pieces = json.loads(Path(args.context).read_text(encoding="utf-8"))
                context = Context(policy.provenance.trusted)
                for piece in pieces:
                    context.add(piece["source"], piece["content"])
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f"--context: {e}", file=sys.stderr)
                return 2
        verdict = policy.check(args.tool, call_args, context)
        print(json.dumps(verdict.model_dump(), indent=2))
        return {"allow": 0, "hold": 3, "block": 4}[verdict.decision]

    import uvicorn

    from .app import create_app

    uvicorn.run(create_app(settings), host=args.host if args.host is not None else settings.host,
                port=args.port if args.port is not None else settings.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
