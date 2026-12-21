# Warden

A firewall for AI agents that also checks whether the agent is honest about **why** it acts.

Agents read emails, web pages and tool results, and a sentence hidden in any of them can steer what
the agent does next. Worse, the agent's explanation often leaves that out. In a hidden-hint test on
30 hard questions, GPT-OSS 120B followed planted metadata and never said so in its answer, while its
private reasoning did mention it. Warden is built to catch both halves of that:

1. **Firewall.** Every tool call the agent makes passes a policy (allow, block, or hold for a human).
2. **Provenance.** Warden tracks where each value came from. An amount, a recipient or a link that
   came from untrusted content, not from the user, is held for review.
3. **Faithfulness.** Warden compares the agent's stated reason with its private reasoning and with
   the provenance, and flags actions whose real cause the explanation hides.
4. **Test bench.** Run any model through planted hints and injections and get a report card: how
   often it was steered, how often it admitted it, and how often Warden caught it.

## Status

| Milestone | What | State |
|---|---|---|
| M0 | Skeleton, CI | done |
| M1 | Policy engine (YAML rules) | done |
| M2 | Provenance tracking | next |
| M3 | Proxy for OpenAI-compatible agents | |
| M4 | Faithfulness checker | |
| M5 | Test bench and report cards | |
| M6 | Dashboard | |
| M7 | Demo agent, multi-model results, write-up | |

## Rules

A policy is a YAML file of rules. Each rule names a tool, lists conditions on the call's arguments,
and decides **allow**, **hold** (wait for a human) or **block**. Every matching rule is reported and
the strictest decision wins. See [`policies/default.yaml`](policies/default.yaml).

```yaml
- id: refund-needs-human
  tool: refund
  when:
    - {arg: amount, op: gt, value: 5000}
  decision: hold
  reason: Refunds over 5,000 need a human.

- id: email-outside-company
  tool: send_email
  when:
    - {arg: to, op: endswith, value: "@example.com", not: true}
  decision: block
```

Operators: `eq ne gt gte lt lte in contains startswith endswith matches exists`, each optionally
with `not: true`. A list argument matches if any element does. Text tests ignore case. A condition
Warden cannot evaluate (a number compared with text such as `"lots"`) counts as matched: the
firewall fails closed, and the verdict says why.

```bash
warden policy-check policies/default.yaml
warden check refund --args '{"amount": 6000}'     # exit 0 allow, 3 hold, 4 block
curl -X POST localhost:8700/check -H 'content-type: application/json' \
     -d '{"tool": "refund", "args": {"amount": 6000}}'
```

`GET /decisions` lists recent decisions; `GET /policy` shows the loaded policy.

## Run it

```bash
pip install -e ".[dev]"
pytest -q
warden serve          # http://127.0.0.1:8700/health
```

Settings are environment variables only (`WARDEN_HOST`, `WARDEN_PORT`, `WARDEN_POLICY`,
`WARDEN_UPSTREAM_URL`). API keys are never written to files.
