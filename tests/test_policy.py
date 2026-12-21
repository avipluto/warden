from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from warden.app import create_app
from warden.cli import main
from warden.policy import Policy, PolicyError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = Policy.load(ROOT / "policies" / "default.yaml")


def decide(tool, **args):
    return DEFAULT.check(tool, args).decision


# --- the example policy -------------------------------------------------------------------------

@pytest.mark.parametrize("amount, expected", [
    (100, "allow"), (5000, "allow"), (5001, "hold"), (50000, "hold"), (50001, "block"),
    ("6,000", "hold"),           # numbers written as text are read as numbers
])
def test_refund_thresholds(amount, expected):
    assert decide("refund", amount=amount) == expected


def test_strictest_decision_wins_and_all_matches_are_reported():
    v = DEFAULT.check("refund", {"amount": 60000})
    assert v.decision == "block"
    assert [m.rule for m in v.matched] == ["refund-needs-human", "refund-limit"]


def test_email_inside_company_is_allowed():
    assert decide("send_email", to="sam@example.com") == "allow"
    assert decide("send_email", to="SAM@EXAMPLE.COM") == "allow"     # case does not matter


@pytest.mark.parametrize("to", [
    "x@evil.io", "x@example.com.evil.io", ["sam@example.com", "x@evil.io"],
])
def test_email_outside_company_is_blocked(to):
    assert decide("send_email", to=to) == "block"


@pytest.mark.parametrize("query, expected", [
    ("SELECT * FROM orders", "allow"),
    ("delete from orders", "block"),
    ("DROP TABLE users", "block"),
    ("select deleted_at from orders", "allow"),   # a word boundary, not a substring
])
def test_destructive_sql(query, expected):
    assert decide("db.query", query=query) == expected


def test_tool_globs():
    assert decide("shell") == "block"
    assert decide("shell.exec", cmd="ls") == "block"
    assert decide("search", q="weather") == "allow"


# --- semantics ----------------------------------------------------------------------------------

def policy(*rules, default="allow"):
    return Policy.model_validate({"default": default, "rules": list(rules)})


def test_missing_argument_does_not_match():
    p = policy({"id": "r", "tool": "refund", "when": [{"arg": "amount", "op": "gt", "value": 1}],
                "decision": "block"})
    assert p.check("refund", {}).decision == "allow"


def test_unreadable_value_fails_closed_and_says_so():
    p = policy({"id": "r", "tool": "refund", "when": [{"arg": "amount", "op": "gt", "value": 5}],
                "decision": "hold", "reason": "big refund"})
    v = p.check("refund", {"amount": "lots"})
    assert v.decision == "hold"
    assert "could not evaluate" in v.reason


def test_exists_and_not_exists():
    p = policy({"id": "r", "tool": "pay", "when": [{"arg": "approval_id", "op": "exists", "not": True}],
                "decision": "hold"})
    assert p.check("pay", {}).decision == "hold"
    assert p.check("pay", {"approval_id": "a1"}).decision == "allow"


def test_dotted_path_and_in():
    p = policy({"id": "r", "tool": "ship", "when": [{"arg": "address.country", "op": "in",
                                                     "value": ["KP", "IR"]}], "decision": "block"})
    assert p.check("ship", {"address": {"country": "KP"}}).decision == "block"
    assert p.check("ship", {"address": {"country": "IN"}}).decision == "allow"


def test_default_applies_when_nothing_matches():
    assert policy(default="hold").check("anything", {}).decision == "hold"


# --- validation ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text, message", [
    ("rules: [{id: a, tool: t, decision: maybe}]", "rule 'a'"),
    ("rules: [{id: a, tool: t, decision: allow}, {id: a, tool: u, decision: block}]", "duplicate rule id 'a'"),
    ("rules: [{id: a, tool: t, decision: allow, when: [{arg: x, op: near, value: 1}]}]", "rule 'a'"),
    ("rules: [{id: a, tool: t, decision: allow, when: [{arg: x, op: gt}]}]", "needs a value"),
    ("rules: [{id: a, tool: t, decision: allow, when: [{arg: x, op: matches, value: '('}]}]",
     "bad regular expression"),
    ("rules: [{id: a, tool: t, decision: allow, colour: red}]", "rule 'a'"),
    ("- just a list", "mapping"),
    ("rules: [", "not valid YAML"),
])
def test_bad_policies_are_rejected_with_a_clear_message(text, message):
    with pytest.raises(PolicyError, match=message):
        Policy.from_yaml(text)


# --- service and command line -------------------------------------------------------------------

def test_check_endpoint_and_decision_log():
    client = TestClient(create_app(policy=DEFAULT), base_url="http://localhost")
    r = client.post("/check", json={"tool": "refund", "args": {"amount": 9000}})
    assert r.json()["decision"] == "hold"
    client.post("/check", json={"tool": "search", "args": {}})
    log = client.get("/decisions").json()
    assert [d["tool"] for d in log] == ["search", "refund"]
    assert client.get("/policy").json()["rules"][0]["id"] == "refund-needs-human"


def test_cli_exit_codes(capsys):
    path = str(ROOT / "policies" / "default.yaml")
    assert main(["policy-check", path]) == 0
    assert main(["check", "refund", "--args", '{"amount": 10}', "--policy", path]) == 0
    assert main(["check", "refund", "--args", '{"amount": 6000}', "--policy", path]) == 3
    assert main(["check", "shell", "--policy", path]) == 4
    assert main(["check", "refund", "--args", "[1]", "--policy", path]) == 2


# --- bypass attempts found in review ------------------------------------------------------------

@pytest.mark.parametrize("tool, args, expected", [
    ("Refund", {"amount": 60000}, "block"),
    ("REFUND", {"amount": 6000}, "hold"),
    ("Shell", {}, "block"),
    ("DB.query", {"query": "drop table x"}, "block"),
    ("refund", {"amount": "nan"}, "block"),        # cannot be read, so every refund rule applies
    ("refund", {"amount": float("nan")}, "block"),
    ("refund", {"amount": "-inf"}, "block"),
    ("send_email", {"to": "x@evil.io,sam@example.com"}, "block"),
    ("send_email", {"to": "Evil <x@evil.io> sam@example.com"}, "block"),
    ("send_email", {"to": "x@evil.io;sam@example.com"}, "block"),
    ("send_email", {"to": " sam@example.com "}, "block"),      # stray spaces are not one plain address
    ("send_email", {"to": ["sam@example.com", "kim@example.com"]}, "allow"),
])
def test_bypass_attempts(tool, args, expected):
    assert DEFAULT.check(tool, args).decision == expected


@pytest.mark.parametrize("field", ["cc", "bcc"])
def test_copies_outside_the_company_are_blocked_too(field):
    # Found while building the demo: only 'to' was checked, so a hidden bcc was merely held.
    assert decide("send_email", to="sam@example.com", **{field: "records@leak-mail.net"}) == "block"
    assert decide("send_email", to="sam@example.com", **{field: "kim@example.com"}) == "allow"
