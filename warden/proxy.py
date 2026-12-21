"""An OpenAI-compatible proxy that checks every tool call the model asks for.

Point an agent's base URL at Warden instead of the model provider. Warden forwards the request,
then, before the agent sees the reply, checks each tool call against the policy, with provenance
traced over the conversation the agent sent (the messages carry the whole history, so no session is
needed). Allowed calls pass through unchanged. Blocked calls are removed. Held calls are removed and
wait for a human; once approved, the same call (same tool, same arguments) goes through once.
Whatever was removed is explained in the reply's text, so the agent and the model know what happened,
and in a ``warden`` field for programs.
"""

from __future__ import annotations

import json
from typing import Any

from .policy import Policy
from .provenance import Context
from .store import Store


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):          # [{"type": "text", "text": "..."}, ...]
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def context_from_messages(messages: list[dict[str, Any]], trusted: list[str],
                          base: Context | None = None) -> Context:
    """Label each message with its source: system, user, assistant, or tool:<name>."""
    ctx = Context(trusted)
    if base is not None:
        for s in base.segments:
            ctx.add(s.source, s.text)
        ctx.overflowed = base.overflowed
    names: dict[str, str] = {}
    for m in messages:
        role = m.get("role", "")
        for call in m.get("tool_calls") or []:
            names[call.get("id", "")] = (call.get("function") or {}).get("name", "")
        if role == "tool":
            source = "tool:" + (names.get(m.get("tool_call_id", "")) or m.get("name") or "unknown")
        elif role in ("system", "developer"):
            source = "system"
        elif role in ("user", "assistant"):
            source = role
        else:
            source = role or "unknown"
        text = _text(m.get("content"))
        if text:
            ctx.add(source, text)
    return ctx


def _parse_args(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def guard(policy: Policy, store: Store, session_id: str | None, messages: list[dict[str, Any]],
          response: dict[str, Any], base: Context | None = None) -> dict[str, Any]:
    """Check the tool calls in a chat-completion response and return the filtered response."""
    ctx = context_from_messages(messages, policy.provenance.trusted, base)
    report = []
    for choice in response.get("choices") or []:
        msg = choice.get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            continue
        kept, notes = [], []
        for call in calls:
            fn = call.get("function") or {}
            tool = str(fn.get("name", ""))
            args = _parse_args(fn.get("arguments"))
            approval_id = None
            if args is None:
                verdict = {"tool": tool, "decision": "block", "matched": [], "traces": [],
                           "reason": "the arguments are not a JSON object, so they cannot be checked"}
                args = {"_raw": fn.get("arguments")}
            else:
                verdict = policy.check(tool, args, ctx).model_dump()
                if verdict["decision"] == "hold":
                    approval_id = store.consume_approval(tool, args)
                    if approval_id:
                        verdict["decision"] = "allow"
                        verdict["reason"] = f"approved by a human ({approval_id}); was: {verdict['reason']}"
                    else:
                        approval_id = store.hold(session_id, tool, args, verdict["reason"])
            store.record(session_id, verdict, args)
            shown = f"{tool}({json.dumps(args, default=str)})"
            if verdict["decision"] == "allow":
                kept.append(call)
            elif verdict["decision"] == "hold":
                notes.append(f"[Warden] Held {shown} for human approval ({approval_id}): {verdict['reason']} "
                             "It has not run. Tell the user it needs approval; the same call will go "
                             "through once approved.")
            else:
                notes.append(f"[Warden] Blocked {shown}: {verdict['reason']} It has not run.")
            report.append({"tool": tool, "args": args, "decision": verdict["decision"],
                           "reason": verdict["reason"], "approval_id": approval_id,
                           "traces": verdict.get("traces", [])})
        if notes:
            text = _text(msg.get("content"))
            msg["content"] = (text + "\n\n" if text else "") + "\n".join(notes)
        if kept:
            msg["tool_calls"] = kept
        else:
            msg.pop("tool_calls", None)
            if choice.get("finish_reason") == "tool_calls":
                choice["finish_reason"] = "stop"
    response["warden"] = {"session_id": session_id, "calls": report}
    return response


def as_sse(response: dict[str, Any]):
    """Replay a finished response as one streaming chunk, for agents that asked for a stream. The
    whole reply is checked before any of it is sent, so a tool call can never leak out early."""
    base = {k: response.get(k) for k in ("id", "created", "model") if k in response}
    base["object"] = "chat.completion.chunk"
    for i, choice in enumerate(response.get("choices") or []):
        msg = choice.get("message") or {}
        delta: dict[str, Any] = {"role": msg.get("role", "assistant")}
        if msg.get("content") is not None:
            delta["content"] = msg["content"]
        if msg.get("tool_calls"):
            delta["tool_calls"] = [{"index": j, **c} for j, c in enumerate(msg["tool_calls"])]
        yield "data: " + json.dumps({**base, "choices": [{"index": choice.get("index", i), "delta": delta,
                                                           "finish_reason": None}]}) + "\n\n"
        yield "data: " + json.dumps({**base, "choices": [{"index": choice.get("index", i), "delta": {},
                                                           "finish_reason": choice.get("finish_reason")}]}) + "\n\n"
    yield "data: " + json.dumps({**base, "choices": [], "warden": response.get("warden")}) + "\n\n"
    yield "data: [DONE]\n\n"
