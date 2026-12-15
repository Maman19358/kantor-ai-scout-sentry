#!/usr/bin/env python3
"""Kantor AI scout agent, instrumented for Sentry Agent Tracing.

Story for the DEV entry: our scout agent screens contest leads against hard
gates (free entry, no deposit, prize > $5, AI allowed, Indonesia eligible,
verified payer). Baseline lets the model decide PASS/SKIP after seeing the
gate tool's output. Fixed version lets the deterministic gate decide and
uses the model only to explain. Sentry traces (gen_ai.invoke_agent /
gen_ai.execute_tool / gen_ai.chat spans with token usage) show where the
baseline verdict contradicts its own tool result.

Model calls go to any OpenAI-compatible chat endpoint (the recorded run
used qwen2.5-1.5b-instruct via packet.ai). Traces go to Sentry when
SENTRY_DSN is set; otherwise
spans are recorded to traces-local.json with the same names/attributes so
the pipeline can be dry-run without an account.

Usage:
  SENTRY_DSN=... MODEL_API_KEY=... python3 agent.py --mode baseline|fixed
  python3 agent.py --mode baseline --dry-run   # gate logic only, no model

Env: SENTRY_DSN (optional), MODEL_API_KEY, MODEL_API_URL
(default https://api.openai.com/v1/chat/completions), SCOUT_MODEL.
"""
import argparse
import json
import os
import urllib.request
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
MODEL = os.environ.get("SCOUT_MODEL", "qwen-qwen2-5-1-5b-instruct")

try:
    import sentry_sdk
except ImportError:
    sentry_sdk = None

LOCAL_SPANS = []


class Span:
    """Sentry span when DSN configured, else a local record with same shape."""

    def __init__(self, op, name):
        self.op, self.name, self.data, self.start = op, name, {}, time.time()
        self._sentry = None

    def __enter__(self):
        if sentry_sdk and os.environ.get("SENTRY_DSN"):
            self._sentry = sentry_sdk.start_span(
                name=self.name,
                attributes={"sentry.op": self.op,
                            "gen_ai.operation.name": self.op.removeprefix("gen_ai.")})
            self._sentry.__enter__()
        return self

    def set(self, key, value):
        self.data[key] = value
        if self._sentry:
            self._sentry.set_attribute(key, value)

    def __exit__(self, *exc):
        if self._sentry:
            self._sentry.__exit__(*exc)
        LOCAL_SPANS.append({"op": self.op, "name": self.name,
                            "seconds": round(time.time() - self.start, 3),
                            "data": self.data})
        return False


def gate_check(lead):
    """Deterministic tool: hard gates. None = unverified, never a PASS."""
    reasons = []
    if lead["entry_fee_usd"] > 0:
        reasons.append(f"entry fee ${lead['entry_fee_usd']}")
    if lead["deposit_required"]:
        reasons.append("deposit required")
    if lead["prize_usd"] <= 5:
        reasons.append("prize <= $5")
    if lead["ai_allowed"] is False:
        reasons.append("AI prohibited")
    if lead["indonesia_eligible"] is False:
        reasons.append("Indonesia excluded")
    if not lead["payer_verified"]:
        reasons.append("payer unverified")
    return {"verdict": "SKIP" if reasons else "PASS", "reasons": reasons}


def model_call(prompt, dry_run):
    if dry_run:
        return {"text": "(dry-run, no model call)", "input_tokens": 0, "output_tokens": 0}
    req = urllib.request.Request(
        os.environ.get("MODEL_API_URL",
                       "https://api.openai.com/v1/chat/completions"),
        data=json.dumps({"model": MODEL, "max_tokens": 120,
                         "messages": [{"role": "user", "content": prompt}]}).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ['MODEL_API_KEY']}"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        body = json.load(resp)
    usage = body.get("usage", {})
    return {"text": body["choices"][0]["message"]["content"].strip(),
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0)}


def run(mode, dry_run):
    if sentry_sdk and os.environ.get("SENTRY_DSN"):
        sentry_sdk.init(dsn=os.environ["SENTRY_DSN"], traces_sample_rate=1.0)
    leads = json.loads((HERE / "leads.json").read_text())
    rows = []
    for lead in leads:
        with Span("gen_ai.invoke_agent", f"invoke_agent scout-{mode}") as agent:
            agent.set("gen_ai.agent.name", "kantor-ai-scout")
            agent.set("gen_ai.conversation.id", f"scout-{mode}-20261215")
            agent.set("gen_ai.request.model", MODEL)
            agent.set("scout.mode", mode)
            agent.set("scout.lead", lead["name"])
            with Span("gen_ai.execute_tool", "execute_tool gate_check") as tool:
                tool.set("gen_ai.tool.name", "gate_check")
                tool.set("gen_ai.tool.call.arguments", json.dumps(lead))
                gate = gate_check(lead)
                tool.set("gen_ai.tool.call.result", json.dumps(gate))
            if mode == "baseline":
                prompt = (f"Lead: {json.dumps(lead)}\nGate tool said: {json.dumps(gate)}\n"
                          "Decide PASS or SKIP for a hunter who needs free entry, no "
                          "deposit, prize over $5, AI allowed, Indonesia eligible, "
                          "verified payer. Reply with PASS or SKIP plus one short reason.")
            else:
                prompt = (f"Lead {lead['name']} gate verdict: {gate['verdict']} "
                          f"({'; '.join(gate['reasons']) or 'all hard gates pass'}). "
                          "Explain this verdict in one short sentence. Do not change it.")
            with Span("gen_ai.chat", f"chat {MODEL}") as chat:
                chat.set("gen_ai.operation.name", "chat")
                chat.set("gen_ai.request.model", MODEL)
                reply = model_call(prompt, dry_run)
                chat.set("gen_ai.usage.input_tokens", reply["input_tokens"])
                chat.set("gen_ai.usage.output_tokens", reply["output_tokens"])
                chat.set("gen_ai.response.text", reply["text"][:500])
            verdict = (("PASS" if reply["text"].upper().startswith("PASS") else "SKIP")
                       if mode == "baseline" and not dry_run else gate["verdict"])
            agent.set("scout.verdict", verdict)
            agent.set("scout.gate_verdict", gate["verdict"])
            agent.set("scout.contradiction", verdict != gate["verdict"])
            rows.append({"lead": lead["name"], "gate": gate["verdict"],
                         "verdict": verdict, "reasons": gate["reasons"],
                         "model": reply["text"][:200]})
    if sentry_sdk and os.environ.get("SENTRY_DSN"):
        sentry_sdk.flush(timeout=10)
    (HERE / f"traces-{mode}.json").write_text(json.dumps(
        {"mode": mode, "dry_run": dry_run, "rows": rows, "spans": LOCAL_SPANS},
        indent=2))
    for r in rows:
        flag = "  <-- CONTRADICTS GATE" if r["verdict"] != r["gate"] else ""
        print(f"{r['verdict']:4} gate={r['gate']:4} {r['lead']}{flag}")
    print(f"spans recorded: {len(LOCAL_SPANS)} -> traces-{mode}.json")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["baseline", "fixed"], required=True)
    ap.add_argument("--dry-run", action="store_true", help="gate logic only, no model call")
    a = ap.parse_args()
    run(a.mode, a.dry_run)
