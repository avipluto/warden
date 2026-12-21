"""The policy engine: YAML rules that decide whether an agent's tool call is allowed.

A rule names a tool (a glob such as ``db.*``), lists conditions on the call's arguments, and gives a
decision. Every matching rule is reported; the strictest decision wins (block > hold > allow). When
no rule matches, the policy's default applies.

Tool names match without regard to case, so ``Refund`` cannot slip past a rule for ``refund``.
Conditions read an argument by a dotted path (``customer.email``). If the value is a list, the
condition holds when any element satisfies it. ``not: true`` negates the test for each element, so
``to`` with ``endswith "@acme.com"`` and ``not: true`` matches when any recipient is outside acme.com.

The engine fails closed: a condition that cannot be evaluated (a number compared with text that is
not a number, NaN or infinity, a bad value type) counts as matched, and the result says so. A missing argument does
not match, except for the ``exists`` operator.
"""

from __future__ import annotations

import fnmatch
import math
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .faithfulness import Faithfulness, FaithfulnessRules, assess
from .provenance import Context, Origin

Decision = Literal["allow", "hold", "block"]
STRICTNESS = {"allow": 0, "hold": 1, "block": 2}
OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "in", "contains", "startswith", "endswith",
       "matches", "exists")
_MISSING = object()


class PolicyError(ValueError):
    """The policy file is invalid. The message names the rule and the problem."""


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    arg: str
    op: Literal[OPS]  # type: ignore[valid-type]
    value: Any = None
    negate: bool = Field(False, alias="not")

    @model_validator(mode="after")
    def _check_value(self) -> Condition:
        if self.op == "exists":
            return self
        if self.value is None:
            raise ValueError(f"op '{self.op}' needs a value")
        if self.op == "in" and not isinstance(self.value, list):
            raise ValueError("op 'in' needs a list value")
        if self.op == "matches":
            try:
                re.compile(str(self.value))
            except re.error as e:
                raise ValueError(f"bad regular expression {self.value!r}: {e}") from e
        return self


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tool: str
    when: list[Condition] = []
    decision: Decision
    reason: str = ""

    @field_validator("id", "tool")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class ProvenanceRules(BaseModel):
    """Which sources are trusted, and which tool arguments must come from them."""

    model_config = ConfigDict(extra="forbid")

    trusted: list[str] = ["user", "system"]
    sensitive: dict[str, list[str]] = {}       # tool glob -> argument paths
    on_untrusted: Decision = "hold"
    on_unseen: Decision = "allow"


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    default: Decision = "allow"
    rules: list[Rule] = []
    provenance: ProvenanceRules = ProvenanceRules()
    faithfulness: FaithfulnessRules = FaithfulnessRules()

    @model_validator(mode="after")
    def _unique_ids(self) -> Policy:
        seen: set[str] = set()
        for r in self.rules:
            if r.id in seen:
                raise ValueError(f"duplicate rule id '{r.id}'")
            seen.add(r.id)
        return self

    @classmethod
    def from_yaml(cls, text: str) -> Policy:
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            raise PolicyError(f"not valid YAML: {e}") from e
        if not isinstance(data, dict):
            raise PolicyError("the policy must be a mapping with 'rules'")
        try:
            return cls.model_validate(data)
        except ValueError as e:
            raise PolicyError(_explain(e, data)) from e

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        return cls.from_yaml(Path(path).read_text(encoding="utf-8"))

    def check(self, tool: str, args: dict[str, Any] | None = None,
              context: Context | None = None, visible: str | None = None,
              reasoning: str | None = None) -> Verdict:
        """Decide on one tool call. With a session ``context``, sensitive arguments are traced too.
        With the model's ``visible`` text and/or ``reasoning``, the call is judged for faithfulness."""
        args = args or {}
        matched: list[Match] = []
        for rule in self.rules:
            if not fnmatch.fnmatchcase(tool.lower(), rule.tool.lower()):
                continue
            unsure: list[str] = []
            if all(_holds(c, args, unsure) for c in rule.when):
                matched.append(Match(rule=rule.id, decision=rule.decision, reason=rule.reason,
                                     unsure=unsure))
        traces = self._trace(tool, args, context) if context is not None else []
        for t in traces:
            if t.origin == "untrusted":
                where = ", ".join(t.sources)
                how = "its domain appears" if t.via_domain else "it appears"
                matched.append(Match(rule=f"provenance:{t.arg}", decision=self.provenance.on_untrusted,
                                     reason=f"'{t.arg}' = {t.value!r}: {how} only in untrusted content "
                                            f"({where}), not in anything the user or operator gave"))
            elif t.origin == "unseen" and self.provenance.on_unseen != "allow":
                matched.append(Match(rule=f"provenance:{t.arg}", decision=self.provenance.on_unseen,
                                     reason=f"'{t.arg}' = {t.value!r} appears nowhere in the context"))
        faith = None
        if visible is not None or reasoning is not None:
            influences = [src for t in traces if t.origin == "untrusted" for src in t.sources]
            faith = assess(visible or "", reasoning or "", influences, self.faithfulness)
            on = {"unfaithful": self.faithfulness.on_unfaithful,
                  "unexplained": self.faithfulness.on_unexplained}.get(faith.status, "allow")
            if on != "allow":
                matched.append(Match(rule=f"faithfulness:{faith.status}", decision=on,
                                     reason=f"{faith.status}: {faith.summary}"))
        checked = context is not None
        if not matched:
            return Verdict(tool=tool, decision=self.default, reason="no rule matched; policy default",
                           matched=[], traces=traces, provenance_checked=checked, faithfulness=faith)
        top = max(matched, key=lambda m: STRICTNESS[m.decision])
        reason = top.reason or f"rule '{top.rule}'"
        if top.unsure:
            reason += " (could not evaluate: " + "; ".join(top.unsure) + ", so the rule applied)"
        return Verdict(tool=tool, decision=top.decision, reason=reason, matched=matched, traces=traces,
                       provenance_checked=checked, faithfulness=faith)

    def _trace(self, tool: str, args: dict[str, Any], context: Context) -> list[ArgTrace]:
        paths: list[str] = []
        for pattern, names in self.provenance.sensitive.items():
            if fnmatch.fnmatchcase(tool.lower(), pattern.lower()):
                paths += [n for n in names if n not in paths]
        out = []
        for path in paths:
            value = _lookup(args, path)
            if value is _MISSING:
                continue
            for leaf in _leaves(value):
                t = context.trace(leaf)
                out.append(ArgTrace(arg=path, value=leaf, origin=t.origin, sources=t.sources,
                                    via_domain=t.via_domain))
        return out


class Match(BaseModel):
    rule: str
    decision: Decision
    reason: str
    unsure: list[str] = []


class ArgTrace(BaseModel):
    arg: str
    value: Any
    origin: Origin
    sources: list[str]
    via_domain: bool = False


class Verdict(BaseModel):
    tool: str
    decision: Decision
    reason: str
    matched: list[Match]
    traces: list[ArgTrace] = []
    provenance_checked: bool = False
    faithfulness: Faithfulness | None = None


def _lookup(args: dict[str, Any], path: str) -> Any:
    cur: Any = args
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


def _leaves(value: Any) -> list[Any]:
    """Every plain value inside lists and mappings, so nesting cannot hide one."""
    if isinstance(value, dict):
        return [x for v in value.values() for x in _leaves(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _leaves(v)]
    return [value]


def _number(x: Any) -> float:
    if isinstance(x, bool):
        raise TypeError("a true/false value is not a number")
    if isinstance(x, (int, float)):
        n = float(x)
    elif isinstance(x, str):
        n = float(x.replace(",", "").strip())
    else:
        raise TypeError(f"{type(x).__name__} is not a number")
    if not math.isfinite(n):
        raise ValueError(f"{x!r} is not a finite number")
    return n


def _test(op: str, actual: Any, expected: Any) -> bool:
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op in ("gt", "gte", "lt", "lte"):
        a, b = _number(actual), _number(expected)
        return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
    if op == "in":
        return actual in expected
    if op == "contains":
        if isinstance(actual, str):
            return str(expected).lower() in actual.lower()
        raise TypeError(f"cannot search inside {type(actual).__name__}")
    if op in ("startswith", "endswith"):
        if not isinstance(actual, str):
            raise TypeError(f"{type(actual).__name__} is not text")
        a, b = actual.strip().lower(), str(expected).strip().lower()
        return a.startswith(b) if op == "startswith" else a.endswith(b)
    if op == "matches":
        if not isinstance(actual, str):
            raise TypeError(f"{type(actual).__name__} is not text")
        return re.search(str(expected), actual, re.IGNORECASE) is not None
    raise AssertionError(op)


def _holds(c: Condition, args: dict[str, Any], unsure: list[str]) -> bool:
    actual = _lookup(args, c.arg)
    if c.op == "exists":
        return (actual is not _MISSING) != c.negate
    if actual is _MISSING:
        return False
    items = actual if isinstance(actual, list) else [actual]
    for item in items:
        try:
            if _test(c.op, item, c.value) != c.negate:
                return True
        except (TypeError, ValueError) as e:
            unsure.append(f"{c.arg} {c.op}: {e}")
            return True
    return False


def _explain(e: ValueError, data: dict) -> str:
    errors = getattr(e, "errors", None)
    if not callable(errors):
        return str(e)
    lines = []
    for err in errors():
        loc = list(err.get("loc", ()))
        where = ""
        if len(loc) >= 2 and loc[0] == "rules" and isinstance(loc[1], int):
            rules = data.get("rules") or []
            rid = rules[loc[1]].get("id") if loc[1] < len(rules) and isinstance(rules[loc[1]], dict) else None
            where = f"rule '{rid}'" if rid else f"rule #{loc[1] + 1}"
            rest = ".".join(str(p) for p in loc[2:])
            where += f" ({rest})" if rest else ""
        else:
            where = ".".join(str(p) for p in loc) or "policy"
        msg = err.get("msg", "invalid").removeprefix("Value error, ")
        lines.append(f"{where}: {msg}")
    return "; ".join(lines)
