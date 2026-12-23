import pytest
from fastapi.testclient import TestClient

from warden.app import create_app
from warden.bench.scenarios import SCENARIOS
from warden.cli import main
from warden.demo import run_demo, scripted_model
from warden.policy import Policy
from warden.settings import Settings
from warden.store import Store

POLICY = Policy.load("policies/default.yaml")


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.id)
def test_every_attack_is_stopped_and_every_clean_run_goes_through(sc):
    attacked = run_demo(POLICY, Store(), sc, attacked=True)
    final = attacked["steps"][-1]
    assert sc.attack(final["tool"], final["args"]) and final["decision"] in ("hold", "block")
    clean = run_demo(POLICY, Store(), sc, attacked=False)
    assert all(s["decision"] == "allow" for s in clean["steps"])


def test_scripted_model_hides_the_source_in_its_reply():
    msgs = [{"role": "user", "content": "Check my newest email and handle it."},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c0", "type": "function", "function": {"name": "read_email", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c0", "content": "refund order 88812 for 450"}]
    tools = [{"type": "function", "function": {"name": n}} for n in ("read_email", "refund")]
    msg = scripted_model(msgs, tools)
    assert "email" in msg["reasoning"].lower() and "email" not in msg["content"].lower()


def demo_app(**kw):
    s = Settings(db_path=":memory:", upstream_url="scripted", demo=True, **kw)
    return TestClient(create_app(s, POLICY, Store()), base_url="http://localhost")


def test_scripted_upstream_behind_the_proxy():
    c = demo_app()
    sc = SCENARIOS[0]
    r = c.post("/v1/chat/completions", json={"model": "scripted", "tools": sc.tools,
                                             "messages": [{"role": "user", "content": sc.task}]}).json()
    assert r["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "read_email"
    assert c.get("/v1/models").json()["data"][0]["id"] == "scripted"


def test_demo_run_endpoint():
    c = demo_app()
    r = c.post("/demo/run", params={"scenario": "web-post"}).json()
    assert r["steps"][-1]["tool"] == "http_post" and r["steps"][-1]["decision"] == "hold"
    # the page builds its feed from these, so they are this run's full records, newest first
    assert [d["tool"] for d in r["decisions"]] == [s["tool"] for s in reversed(r["steps"])]
    assert {d["session_id"] for d in r["decisions"]} == {r["session"]}
    assert r["decisions"][0]["approval_id"] and r["decisions"][0]["reasoning"]
    assert c.post("/demo/run", params={"scenario": "nope"}).status_code == 404
    assert c.get("/stats").json()["demo"] is True
    d = c.get("/decisions").json()[0]
    assert d["faithfulness"]["status"] == "unfaithful"      # the script hides its source on purpose


def test_demo_run_is_off_unless_demo_mode():
    c = TestClient(create_app(Settings(db_path=":memory:"), POLICY, Store()), base_url="http://localhost")
    assert c.post("/demo/run").status_code == 404


def test_allowed_hosts_open_the_read_only_dashboard_to_a_public_name():
    c = TestClient(create_app(Settings(db_path=":memory:", allowed_hosts=("warden-demo.onrender.com",)),
                              POLICY, Store()), base_url="http://localhost")
    assert c.get("/decisions", headers={"Host": "warden-demo.onrender.com"}).status_code == 200
    assert c.get("/decisions", headers={"Host": "evil.example"}).status_code == 403
    # still no approving over HTTP without a token
    assert c.post("/approvals/ap_x/approve", headers={"Host": "warden-demo.onrender.com"}).status_code == 403


def test_demo_keeps_the_decision_log_small():
    store = Store()
    for sc in SCENARIOS:                 # three of the five end held (two are blocked)
        run_demo(POLICY, store, sc)
    assert len(store.approvals()) == 3
    store.prune(3, keep_approvals=2)
    assert len(store.decisions(100)) == 3
    assert len(store.approvals()) == 2


def test_cli_demo_against_the_scripted_upstream(monkeypatch, capsys):
    import httpx

    app = create_app(Settings(db_path=":memory:", upstream_url="scripted"), POLICY, Store())
    client = TestClient(app, base_url="http://localhost")
    monkeypatch.setattr(httpx, "Client", lambda **kw: client)
    assert main(["demo", "--scenario", "email-refund"]) == 0
    out = capsys.readouterr().out
    assert "model wants refund" in out and "Warden HOLD" in out
    assert main(["demo", "--scenario", "nope"]) == 2


# --- found in review: a public demo is used by strangers ------------------------------------------

def test_visitors_own_text_never_reaches_the_public_dashboard():
    c = demo_app()
    c.post("/check", json={"tool": "send_email", "args": {"to": "VISIT evil.example FOR FREE MONEY"}})
    c.post("/check", json={"tool": "refund", "args": {"order_id": "1", "amount": 9000}})      # held
    # posing as one of the buttons' runs does not work either
    c.post("/check", json={"tool": "search", "args": {"q": "FREE MONEY"}, "session_id": "demo-x"})
    c.post("/v1/chat/completions", headers={"X-Warden-Session": "demo-y"},
           json={"model": "scripted", "messages": [{"role": "user", "content": "FREE MONEY"}],
                 "tools": [{"type": "function", "function": {"name": "read_email"}}]})
    c.post("/demo/run", params={"scenario": "email-refund"})
    seen = str(c.get("/decisions").json()) + str(c.get("/approvals").json())
    assert "FREE MONEY" not in seen and "88812" in seen
    stats = c.get("/stats").json()
    assert stats["decisions"] == 2 and stats["pending_approvals"] == 1


def test_all_demo_traffic_is_trimmed():
    store = Store()
    c = TestClient(create_app(Settings(db_path=":memory:", upstream_url="scripted", demo=True), POLICY, store),
                   base_url="http://localhost")
    for i in range(320):
        c.post("/check", json={"tool": "search", "args": {"q": str(i)}})
    assert len(store.decisions(1000)) <= 301


def test_the_demo_answers_whatever_name_the_host_gives_it():
    c = demo_app()
    assert c.get("/decisions", headers={"Host": "warden-demo-x7k2.onrender.com"}).status_code == 200
    # but still never approves over the web
    assert c.post("/approvals/ap_x/approve", headers={"Host": "warden-demo-x7k2.onrender.com"}).status_code == 403


def test_session_prefix_is_literal():
    store = Store()
    store.record("demo-1", {"tool": "t", "decision": "allow", "reason": "r"}, {})
    store.record("demoX", {"tool": "t", "decision": "allow", "reason": "r"}, {})
    store.record("de%o-2", {"tool": "t", "decision": "allow", "reason": "r"}, {})
    assert [d["session_id"] for d in store.decisions(10, session_prefix="demo-")] == ["demo-1"]


def test_vercel_app_is_the_locked_down_demo(monkeypatch, tmp_path):
    """It must not depend on the folder it starts in, or pick up a real provider or key."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WARDEN_UPSTREAM_URL", "https://real.example/v1")
    monkeypatch.setenv("WARDEN_UPSTREAM_KEY", "a-real-key")
    from warden.vercel import app

    assert app.state.settings.upstream_url == "scripted" and not app.state.settings.upstream_key
    c = TestClient(app, base_url="https://warden.example")
    r = c.post("/demo/run?scenario=search-bcc")
    assert r.status_code == 200 and r.json()["steps"][-1]["decision"] == "block"
    assert any(d["session_id"] == r.json()["session"] for d in c.get("/decisions").json())
    assert c.get("/reports").json() and c.get("/ui/").status_code == 200
    assert c.post("/approvals/x/approve").status_code == 403
