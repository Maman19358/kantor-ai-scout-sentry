# kantor-ai-scout — Sentry Agent Tracing

A real lead-scouting agent, instrumented with
[Sentry Agent Tracing](https://docs.sentry.io/concepts/key-terms/agent-tracing/),
built for the
[DEV × Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).

Every morning our little "office" of AI agents scouts for income leads
(hackathons, bug bounties, contests) against hard gates: **free entry, no
deposit, prize > $5, AI allowed, Indonesia eligible, verified payer**.
This agent screens 8 real leads from the 15 Dec 2026 scout run in two modes:

- **Baseline** — the model sees the lead plus the deterministic `gate_check`
  tool result, then decides PASS/SKIP itself.
- **Fixed** — the deterministic gate decides; the model only explains the
  verdict in one sentence.

## What the traces showed

| Mode | Contradictions vs own tool | Total tokens | Avg chat latency |
|---|---|---|---|
| Baseline (model decides) | **5/8** — PASS on every SKIP | 1,688 | ~2.1 s |
| Fixed (gate decides) | **0/8** | 641 (**62% fewer**) | ~2.0 s |

In baseline mode the model (qwen2.5-1.5b-instruct) said PASS to all 8
leads — including a Wormhole bounty that requires a 5,000 W deposit per
report. Its own reasoning text even argued SKIP ("PASS, because the setup
does not meet the criteria…") while the verdict token said PASS. Sentry
spans (`gen_ai.invoke_agent` → `gen_ai.execute_tool` → `gen_ai.chat`, with
token usage and a `scout.contradiction` attribute on the agent span) made
the disagreement filterable instead of invisible.

Screenshots from the Sentry Agents dashboard and trace view are in
[`screenshots/`](screenshots/). Recorded run output:
[`traces-baseline.json`](traces-baseline.json),
[`traces-fixed.json`](traces-fixed.json).

![Sentry Agents dashboard](screenshots/agents-dashboard.png)

## Run it

```bash
pip install -r requirements.txt

# Gate logic only — no model call, no Sentry needed:
python3 agent.py --mode baseline --dry-run
python3 agent.py --mode fixed --dry-run

# Real run (any OpenAI-compatible endpoint + your own Sentry DSN):
SENTRY_DSN="https://…@….ingest.sentry.io/…" \
MODEL_API_KEY="…" \
MODEL_API_URL="https://api.openai.com/v1/chat/completions" \
SCOUT_MODEL="qwen-qwen2-5-1-5b-instruct" \
python3 agent.py --mode baseline
```

Without `SENTRY_DSN`, spans are recorded locally to `traces-<mode>.json`
with the same names/attributes. Never commit a real DSN or API key —
`.gitignore` already covers `.dsn`, `.env`, and `.venv`.

## Files

- `agent.py` — the scout agent + Sentry `gen_ai.*` span instrumentation
- `leads.json` — the 8 real leads from 15 Dec 2026
- `traces-baseline.json` / `traces-fixed.json` — recorded spans + verdicts
- `screenshots/` — Sentry Agents dashboard and trace screenshots

## Lesson

If a tool already computed the answer, don't ask the model to re-decide
it. Let deterministic code decide; let the model explain. It was more
correct *and* 62% cheaper — and recording disagreement as a span attribute
turns a subtle failure mode into something you can filter and alert on.
