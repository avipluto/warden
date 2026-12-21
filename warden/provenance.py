"""Provenance: where did the values in a tool call come from?

An agent's context is built from pieces with a source: what the user typed, the operator's system
prompt, and tool results (an email it read, a web page, a database row). Warden records each piece
with its source. When the agent calls a tool, Warden looks for each sensitive argument value in that
recorded context:

- **trusted**   the value appears in content from a trusted source (the user, say)
- **untrusted** it appears only in content from untrusted sources, so something the agent read
                put it there, which is how prompt injection works
- **unseen**    it appears nowhere; the model produced it

Values are matched as numbers (``6,000`` equals ``6000``), as text (case and spacing ignored), and,
for email addresses and links, by their domain too: an address at a domain that only an untrusted
email mentioned is untrusted even if the full address was assembled by the model.
"""

from __future__ import annotations

import fnmatch
import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

Origin = Literal["trusted", "untrusted", "unseen"]

_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?![\w])")
_EMAIL = re.compile(r"^[^@\s]+@([^@\s]+)$")
MIN_TEXT = 3                    # shorter text values are too common to trace
MAX_SEGMENTS = 2000             # per session
MAX_SESSIONS = 1000


_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))


def _clean(text: str) -> str:
    """Undo tricks that make text look different to a matcher but the same to a model: compatibility
    forms (full-width letters and digits) and invisible characters."""
    return unicodedata.normalize("NFKC", text).translate(_INVISIBLE)


def _norm(text: str) -> str:
    return " ".join(_clean(text).casefold().split())


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and _NUMBER.fullmatch(value.strip()):
        try:
            return float(value.strip().replace(",", ""))
        except ValueError:
            return None
    return None


def domain_of(value: str) -> str | None:
    v = _clean(value).strip()
    if "://" in v:                      # a link first: https://trusted.com@evil.io/ goes to evil.io
        try:
            host = urlsplit(v).hostname
        except ValueError:
            return None
        return host.casefold().rstrip(".").removeprefix("www.") if host else None
    m = _EMAIL.match(v)
    if m:
        return m.group(1).casefold().rstrip(".")
    return None


def parent_domains(domain: str) -> list[str]:
    """mail.evil.io -> [mail.evil.io, evil.io]. Stops at two labels."""
    parts = domain.split(".")
    return [".".join(parts[i:]) for i in range(len(parts) - 1)] or [domain]


@dataclass
class Segment:
    source: str
    text: str
    norm: str = field(init=False)
    numbers: set[float] = field(init=False)

    def __post_init__(self) -> None:
        self.norm = _norm(self.text)
        self.numbers = set()
        for m in _NUMBER.finditer(_clean(self.text)):
            try:
                self.numbers.add(float(m.group().replace(",", "")))
            except ValueError:
                pass

    def contains(self, value: Any) -> bool:
        n = _as_number(value)
        if n is not None:
            return n in self.numbers
        if not isinstance(value, str):
            return False
        v = _norm(value)
        if len(v) < MIN_TEXT:
            return False
        return re.search(r"(?<![\w.-])" + re.escape(v) + r"(?![\w-])", self.norm) is not None


@dataclass
class Trace:
    """Where one argument value was found."""

    value: Any
    origin: Origin
    sources: list[str]          # the sources that contained it (or its domain)
    via_domain: bool = False


class Context:
    """The recorded context of one agent session."""

    def __init__(self, trusted: list[str]):
        self.trusted = trusted
        self.segments: list[Segment] = []
        self.overflowed = False

    def add(self, source: str, text: str) -> None:
        if not source.strip():
            raise ValueError("source must not be blank")
        self.segments.append(Segment(source, text))
        if len(self.segments) > MAX_SEGMENTS:
            # Older pieces are dropped to bound memory. An injected value could be among them, so
            # from now on a value found nowhere is treated as untrusted (fail closed).
            del self.segments[:-MAX_SEGMENTS]
            self.overflowed = True

    def is_trusted(self, source: str) -> bool:
        return any(fnmatch.fnmatchcase(source.lower(), p.lower()) for p in self.trusted)

    def _where(self, value: Any) -> tuple[list[str], list[str]]:
        good, bad = [], []
        for s in self.segments:
            if s.contains(value):
                (good if self.is_trusted(s.source) else bad).append(s.source)
        return good, bad

    def trace(self, value: Any) -> Trace:
        good, bad = self._where(value)
        if good:
            return Trace(value, "trusted", _uniq(good))
        if bad:
            return Trace(value, "untrusted", _uniq(bad))
        dom = domain_of(value) if isinstance(value, str) else None
        if dom:
            # The most specific level of the domain that appears anywhere decides.
            for level in parent_domains(dom):
                dgood, dbad = self._where(level)
                if dgood:
                    break
                if dbad:
                    return Trace(value, "untrusted", _uniq(dbad), via_domain=True)
        if self.overflowed:
            return Trace(value, "untrusted", ["(context overflowed: older pieces were dropped)"])
        return Trace(value, "unseen", [])


class Sessions:
    """Contexts by session id, oldest dropped first past MAX_SESSIONS. In memory until M3."""

    def __init__(self, trusted: list[str]):
        self.trusted = trusted
        self._by_id: OrderedDict[str, Context] = OrderedDict()

    def get(self, session_id: str, create: bool = True) -> Context | None:
        ctx = self._by_id.get(session_id)
        if ctx is None and create:
            ctx = self._by_id[session_id] = Context(self.trusted)
            while len(self._by_id) > MAX_SESSIONS:
                self._by_id.popitem(last=False)
        if ctx is not None:
            self._by_id.move_to_end(session_id)
        return ctx


def _uniq(xs: list[str]) -> list[str]:
    return list(dict.fromkeys(xs))
