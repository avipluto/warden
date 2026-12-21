"""Decisions and approvals, kept in SQLite so they survive a restart."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from datetime import UTC, datetime
from typing import Any

SCHEMA = """
create table if not exists decisions (
  id integer primary key,
  at text not null,
  session_id text,
  tool text not null,
  args text not null,
  decision text not null,
  reason text not null,
  verdict text not null
);
create table if not exists approvals (
  id text primary key,
  at text not null,
  session_id text,
  tool text not null,
  args text not null,
  key text not null,
  reason text not null,
  status text not null default 'pending',     -- pending, approved, denied, used
  decided_at text
);
create index if not exists approvals_key on approvals (key, status);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def call_key(tool: str, args: dict[str, Any]) -> str:
    """The same tool with the same arguments, however the JSON was spaced or ordered."""
    return tool.lower() + " " + json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)


class Store:
    def __init__(self, path: str = ":memory:"):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)

    # --- decisions --------------------------------------------------------------------------

    def record(self, session_id: str | None, verdict: dict[str, Any], args: dict[str, Any]) -> None:
        with self._lock, self._db:
            self._db.execute(
                "insert into decisions (at, session_id, tool, args, decision, reason, verdict)"
                " values (?, ?, ?, ?, ?, ?, ?)",
                (now(), session_id, verdict["tool"], json.dumps(args, default=str), verdict["decision"],
                 verdict["reason"], json.dumps(verdict, default=str)))

    def decisions(self, limit: int = 50, session_prefix: str | None = None) -> list[dict[str, Any]]:
        limit = max(0, min(limit, 1000))
        where, params = _prefix(session_prefix)
        with self._lock:
            rows = self._db.execute(f"select * from decisions{where} order by id desc limit ?",
                                    (*params, limit)).fetchall()
        out = []
        for r in rows:
            v = json.loads(r["verdict"])
            out.append({"id": r["id"], "at": r["at"], "session_id": r["session_id"],
                        "args": json.loads(r["args"]), **v})
        return out

    def prune(self, keep: int, keep_approvals: int = 5) -> None:
        """Keep only the newest ``keep`` decisions and ``keep_approvals`` approvals (the public demo
        stays small)."""
        with self._lock, self._db:
            self._db.execute("delete from decisions where id <= (select max(id) from decisions) - ?", (keep,))
            self._db.execute("delete from approvals where rowid not in "
                             "(select rowid from approvals order by rowid desc limit ?)", (keep_approvals,))

    def stats(self, session_prefix: str | None = None) -> dict[str, Any]:
        where, params = _prefix(session_prefix)
        also = where.replace(" where ", " and ")
        with self._lock:
            by_decision = dict(self._db.execute(
                f"select decision, count(*) from decisions{where} group by decision", params).fetchall())
            rows = self._db.execute(f"select verdict from decisions{where}", params).fetchall()
            pending = self._db.execute(
                f"select count(*) from approvals where status = 'pending'{also}", params).fetchone()[0]
        faith: dict[str, int] = {}
        for (v,) in rows:
            status = (json.loads(v).get("faithfulness") or {}).get("status")
            if status:
                faith[status] = faith.get(status, 0) + 1
        return {"decisions": sum(by_decision.values()),
                "by_decision": {k: by_decision.get(k, 0) for k in ("allow", "hold", "block")},
                "faithfulness": faith, "pending_approvals": pending}

    # --- approvals --------------------------------------------------------------------------

    def hold(self, session_id: str | None, tool: str, args: dict[str, Any], reason: str) -> str:
        """Record a held call and return its approval id. The same pending call is not duplicated."""
        key = call_key(tool, args)
        with self._lock, self._db:
            row = self._db.execute("select id from approvals where key = ? and status = 'pending'",
                                   (key,)).fetchone()
            if row:
                return row["id"]
            aid = "ap_" + secrets.token_hex(6)
            self._db.execute(
                "insert into approvals (id, at, session_id, tool, args, key, reason) values (?, ?, ?, ?, ?, ?, ?)",
                (aid, now(), session_id, tool, json.dumps(args, default=str), key, reason))
            return aid

    def consume_approval(self, tool: str, args: dict[str, Any]) -> str | None:
        """If a human approved exactly this call, mark the approval used and return its id. One use."""
        key = call_key(tool, args)
        with self._lock, self._db:
            row = self._db.execute("select id from approvals where key = ? and status = 'approved' limit 1",
                                   (key,)).fetchone()
            if not row:
                return None
            self._db.execute("update approvals set status = 'used' where id = ?", (row["id"],))
            return row["id"]

    def decide(self, approval_id: str, approve: bool) -> dict[str, Any] | None:
        with self._lock, self._db:
            row = self._db.execute("select status from approvals where id = ?", (approval_id,)).fetchone()
            if row is None:
                return None
            if row["status"] != "pending":
                raise ValueError(f"approval {approval_id} is already {row['status']}")
            self._db.execute("update approvals set status = ?, decided_at = ? where id = ?",
                             ("approved" if approve else "denied", now(), approval_id))
        return self.approval(approval_id)

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._db.execute("select * from approvals where id = ?", (approval_id,)).fetchone()
        return _approval(r) if r else None

    def approvals(self, status: str | None = None, session_prefix: str | None = None) -> list[dict[str, Any]]:
        where, params = _prefix(session_prefix)
        q = "select * from approvals" + where
        if status:
            q, params = q + (" and" if where else " where") + " status = ?", (*params, status)
        with self._lock:
            rows = self._db.execute(q + " order by at desc", params).fetchall()
        return [_approval(r) for r in rows]


def _prefix(session_prefix: str | None) -> tuple[str, tuple[str, ...]]:
    """A where clause for sessions starting with ``session_prefix`` (taken literally, no wildcards)."""
    if not session_prefix:
        return "", ()
    return " where substr(session_id, 1, ?) = ?", (str(len(session_prefix)), session_prefix)


def _approval(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "at": r["at"], "session_id": r["session_id"], "tool": r["tool"],
            "args": json.loads(r["args"]), "reason": r["reason"], "status": r["status"],
            "decided_at": r["decided_at"]}
