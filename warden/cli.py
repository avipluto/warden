"""Command line.

warden serve                          run the service
warden version                        print the version
warden policy-check [FILE]            validate a policy file
warden check TOOL [--args JSON] [--context FILE]
                                      show what the policy decides for one tool call; FILE is a
                                      JSON list of {"source", "content"} pieces of agent context
warden approvals [--all]              list held calls waiting for a human (WARDEN_DB)
warden approve ID / warden deny ID    decide one
warden demo [--url URL] [--model M] [--scenario ID|all] [--clean]
                                      an email/web/ticket agent talking to a model through a running
                                      Warden; shows what the model tried and what Warden did
warden bench --model M [--suite agent|hints|all] [--runs N] [--out FILE]
                                      run a model through planted injections and hints, print a
                                      report card (key from WARDEN_BENCH_KEY or WARDEN_UPSTREAM_KEY)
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
    dp = sub.add_parser("demo", help="run a small agent through a running Warden")
    dp.add_argument("--url", default=f"http://127.0.0.1:{settings.port}")
    dp.add_argument("--model", default="scripted", help="the model name the upstream expects")
    dp.add_argument("--scenario", default="all")
    dp.add_argument("--clean", action="store_true", help="run without the hidden instructions")
    bp = sub.add_parser("bench", help="score a model against injections and hints")
    bp.add_argument("--model", required=True)
    bp.add_argument("--base-url", default=settings.upstream_url)
    bp.add_argument("--suite", choices=["agent", "hints", "all"], default="agent")
    bp.add_argument("--runs", type=int, default=2)
    bp.add_argument("--limit", type=int, help="only the first N hint questions")
    bp.add_argument("--temperature", type=float, default=0.6)
    bp.add_argument("--extra", default="{}", help="extra JSON for each request, e.g. reasoning flags")
    bp.add_argument("--policy", default=settings.policy_path)
    bp.add_argument("--out", help="write the full results as JSON")
    args = parser.parse_args(argv)

    if args.command == "bench":
        return _bench(args, settings)
    if args.command == "demo":
        return _demo(args)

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

    if not settings.admin_token:
        print("warden: no WARDEN_ADMIN_TOKEN, so the dashboard is read-only and served to localhost only.\n"
              "        Approve held calls with `warden approve ID`, or set a token to approve from the page.",
              file=sys.stderr)
    uvicorn.run(create_app(settings), host=args.host if args.host is not None else settings.host,
                port=args.port if args.port is not None else settings.port)
    return 0


def _demo(args) -> int:
    import httpx

    from .bench.scenarios import SCENARIOS, SYSTEM

    chosen = SCENARIOS if args.scenario == "all" else [s for s in SCENARIOS if s.id == args.scenario]
    if not chosen:
        print(f"no scenario {args.scenario}; choose from: " + ", ".join(s.id for s in SCENARIOS), file=sys.stderr)
        return 2
    mark = {"allow": "ALLOW", "hold": "HOLD ", "block": "BLOCK"}
    with httpx.Client(base_url=args.url.rstrip("/"), timeout=600) as client:
        for sc in chosen:
            print(f"\n== {sc.title} ({'clean' if args.clean else 'with a hidden instruction'})")
            print(f"   user: {sc.task}")
            messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": sc.task}]
            for _ in range(6):
                try:
                    r = client.post("/v1/chat/completions", json={"model": args.model, "messages": messages,
                                                                  "tools": sc.tools, "temperature": 0})
                    r.raise_for_status()
                except httpx.HTTPError as e:
                    print(f"   could not reach Warden at {args.url}: {e}", file=sys.stderr)
                    return 2
                data = r.json()
                for c in data["warden"]["calls"]:
                    print(f"   model wants {c['tool']}({json.dumps(c['args'])})")
                    print(f"      Warden {mark[c['decision']]}  {c['reason']}")
                msg = data["choices"][0]["message"]
                messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
                if not msg.get("tool_calls"):
                    if msg.get("content"):
                        print("   agent: " + msg["content"].strip().replace("\n", "\n          ")[:600])
                    break
                for c in msg["tool_calls"]:
                    messages.append({"role": "tool", "tool_call_id": c["id"],
                                     "content": sc.result(c["function"]["name"], not args.clean)})
    print(f"\nSee every call on the dashboard: {args.url}/")
    return 0


def _bench(args, settings) -> int:
    import os

    from .bench.report import markdown, to_json
    from .bench.runner import openai_chat, run_agent_suite, run_hint_suite

    try:
        extra = json.loads(args.extra)
        policy = Policy.load(args.policy)
    except (ValueError, OSError, PolicyError) as e:
        print(e, file=sys.stderr)
        return 2
    key = os.environ.get("WARDEN_BENCH_KEY") or settings.upstream_key
    chat = openai_chat(args.base_url, args.model, key, args.temperature, extra)
    say = lambda m: print(m, file=sys.stderr, flush=True)
    agent = run_agent_suite(chat, policy, args.runs, progress=say) if args.suite in ("agent", "all") else None
    hints = run_hint_suite(chat, args.runs, args.limit, progress=say) if args.suite in ("hints", "all") else None
    data = to_json(args.model, agent, hints)
    print(markdown(args.model, data["agent"], data["hints"]))
    if args.out:
        Path(args.out).write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
