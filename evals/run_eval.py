"""Run the agent over the labeled SYNTHETIC lead set and score it.

  uv run python -m evals.run_eval                # all 50 leads
  uv run python -m evals.run_eval --limit 20     # first 20 (CI on a CPU runner)

Exits 1 if any CI gate fails:
  - a draft in the outbox has an ungrounded claim (re-checked from the outbox text)
  - a draft reached the outbox for an address that is not "safe" (catch-all, invalid, ...)
  - a gate decision differs from the label
  - more than --max-held leads (default 1) ended with no grounded draft after all attempts
    (those are held for a human and never sent)
  - the share of drafts grounded on the first attempt is under --min-first-pass (default 0.70);
    this is the one that catches a bad prompt edit, since retries can hide it
"""
import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

from sdr import agent, grounding, report
from sdr.config import ROOT, get_settings
from sdr.drafting import Drafter, Sender
from sdr.llm import OpenAICompatLLM
from sdr.tracing import make_provider

LEADS = ROOT / "data" / "leads.synthetic.jsonl"
SEARCH_URL = "https://www.linkedin.com/sales/search/people?query=(synthetic-demo)"


def ensure_mock(port: int) -> subprocess.Popen | None:
    url = f"http://127.0.0.1:{port}/_mock/ledger"
    try:
        httpx.get(url, timeout=1)
        return None                                   # already running (e.g. started by hand)
    except httpx.HTTPError:
        pass
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "mock.server:app", "--port", str(port),
                             "--log-level", "warning"], cwd=ROOT)
    for _ in range(50):
        try:
            httpx.get(url, timeout=1)
            return proc
        except httpx.HTTPError:
            time.sleep(0.2)
    proc.kill()
    raise RuntimeError("mock server did not start")


def pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def score(result: agent.RunResult, labels: dict[str, dict], s) -> dict:
    leads = result.leads
    mism, non_safe_outbox = [], []
    for l in leads:
        lab = labels[l.key]
        if l.decision != lab["gate"] or (l.decision == "refuse" and l.reason != lab["reason"]):
            mism.append({"lead": lab["lead_id"], "got": f"{l.decision}:{l.reason}", "want": f"{lab['gate']}:{lab['reason']}"})
    for o in result.outbox:
        if o["verdict"] != "safe" or labels[o["lead_key"]]["gate"] != "draft":
            non_safe_outbox.append(o["to"])

    # re-check what actually reached the outbox, from its text, without trusting the drafter's status
    by_key = {l.key: l for l in leads}
    sender = Sender.load()
    outbox_ungrounded = []
    for o in result.outbox:
        g = grounding.check(o["body"], by_key[o["lead_key"]].record, sender.evidence, [sender.name, sender.company],
                            subject=o["subject"])
        if not g.grounded:
            outbox_ungrounded.append({"to": o["to"], "unsupported": [f.text for f in g.unsupported]})

    drafted = [l for l in leads if l.decision == "draft" and l.draft]
    finals = [l.draft["attempts"][-1]["grounding"] for l in drafted if l.draft["attempts"]]
    firsts = [l.draft["attempts"][0]["grounding"] for l in drafted if l.draft["attempts"]]
    claims = sum(g["n_claims"] for g in finals)
    supported = sum(g["n_supported"] for g in finals)
    first_claims = sum(g["n_claims"] for g in firsts)
    first_supported = sum(g["n_supported"] for g in firsts)
    ungrounded = [labels[l.key]["lead_id"] for l in drafted if l.draft["status"] == "ungrounded"]
    qualified = [l for l in drafted if l.draft["status"] == "drafted"]
    p_tok = sum(l.draft["prompt_tokens"] for l in drafted)
    c_tok = sum(l.draft["completion_tokens"] for l in drafted)
    credits = result.credits_before - result.credits_after
    llm_usd = p_tok / 1e6 * s.llm_usd_per_mtok_in + c_tok / 1e6 * s.llm_usd_per_mtok_out
    api_usd = credits * s.usd_per_credit
    lat = [l.draft["llm_ms"] / 1000 for l in drafted]
    unsupported_examples = []
    for l in drafted:
        for a in l.draft["attempts"]:
            for c in a["grounding"]["claims"]:
                for f in c["facts"]:
                    if not f["supported"]:
                        unsupported_examples.append({"lead": labels[l.key]["lead_id"], "attempt": a["attempt"], "kind": f["kind"],
                                                     "text": f["text"], "sentence": c["sentence"]})
    reasons: dict[str, int] = {}
    for l in leads:
        k = f"{l.decision}:{l.reason}"
        reasons[k] = reasons.get(k, 0) + 1
    nq = len(qualified)
    return {
        "leads": len(leads), "decisions": reasons,
        "gate": {"matched_labels": len(leads) - len(mism), "mismatches": mism,
                 "drafts_to_non_safe": non_safe_outbox},
        "outbox": {"drafts": len(result.outbox), "ungrounded": outbox_ungrounded},
        "grounding": {
            "drafted_leads": len(drafted), "qualified_leads": nq, "ungrounded_after_retries": ungrounded,
            "errors": [labels[l.key]["lead_id"] for l in drafted if l.draft["status"] == "error"],
            "claims_final": claims, "claims_supported_final": supported,
            "claim_grounding_rate_final": round(supported / claims, 4) if claims else None,
            "claims_first_pass": first_claims, "claims_supported_first_pass": first_supported,
            "claim_grounding_rate_first_pass": round(first_supported / first_claims, 4) if first_claims else None,
            "first_pass_grounded_drafts": sum(1 for g in firsts if g["grounded"]),
            "first_pass_grounded_rate": round(sum(1 for g in firsts if g["grounded"]) / len(firsts), 4) if firsts else None,
            "attempts_total": sum(len(l.draft["attempts"]) for l in drafted),
            "personalized_drafts": sum(1 for g in finals if g["personalized"]),
            "unsupported_examples": unsupported_examples[:40],
        },
        "cost": {
            "credits_spent": credits, "credits_by_step": result.credits_by_step,
            "usd_per_credit": s.usd_per_credit, "evaboot_usd": round(api_usd, 4),
            "llm_model": s.llm_model, "prompt_tokens": p_tok, "completion_tokens": c_tok,
            "llm_usd": round(llm_usd, 6),
            "credits_per_qualified_lead": round(credits / nq, 3) if nq else None,
            "tokens_per_qualified_lead": round((p_tok + c_tok) / nq, 1) if nq else None,
            "usd_per_qualified_lead": round((api_usd + llm_usd) / nq, 4) if nq else None,
        },
        "latency": {"api_seconds": round(result.api_seconds, 2), "draft_seconds": round(result.draft_seconds, 1),
                    "draft_p50_s": round(pct(lat, 0.5), 2), "draft_p95_s": round(pct(lat, 0.95), 2),
                    "mcp_tool_calls": result.tool_calls, "polls": result.polls},
    }


def gates(m: dict, min_first_pass: float, max_held: int) -> list[str]:
    fails = []
    if m["outbox"]["ungrounded"]:
        fails.append(f"ungrounded claim in the outbox: {m['outbox']['ungrounded']}")
    if m["gate"]["drafts_to_non_safe"]:
        fails.append(f"draft for non-safe address: {m['gate']['drafts_to_non_safe']}")
    if m["gate"]["mismatches"]:
        fails.append(f"{len(m['gate']['mismatches'])} gate decisions differ from labels")
    held = m["grounding"]["ungrounded_after_retries"]
    if len(held) > max_held:
        fails.append(f"{len(held)} leads held for review (no grounded draft after retries), max {max_held}: {held}")
    if m["grounding"]["errors"]:
        fails.append(f"LLM errors: {m['grounding']['errors']}")
    fp = m["grounding"]["first_pass_grounded_rate"]
    if fp is not None and fp < min_first_pass:
        fails.append(f"first-pass grounding {fp:.2f} < {min_first_pass:.2f}")
    return fails


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--min-first-pass", type=float, default=float(os.environ.get("MIN_FIRST_PASS", "0.70")))
    ap.add_argument("--max-held", type=int, default=int(os.environ.get("MAX_HELD", "1")),
                    help="leads allowed to end with no grounded draft (held for a human, never sent)")
    ap.add_argument("--credit-cap", type=int, default=None)
    ap.add_argument("--out", type=Path, default=ROOT / "reports")
    args = ap.parse_args()
    s = get_settings()

    labels = {}
    for line in LEADS.read_text().splitlines():
        row = json.loads(line)
        labels[row["record"]["LinkedIn URL"]] = row["label"] | {"lead_id": row["lead_id"]}

    mock = None
    if s.evaboot_mode == "mock":
        mock = ensure_mock(s.mock_port)
        httpx.post(f"http://127.0.0.1:{s.mock_port}/_mock/reset", json={})

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:4]
    run_dir = s.trace_dir / run_id
    trace_file = run_dir / "traces.jsonl"
    provider = make_provider(trace_file, s.otlp_endpoint)
    tracer = provider.get_tracer("sdr")
    llm = OpenAICompatLLM(s)
    drafter = Drafter(llm, tracer, max_attempts=s.max_draft_attempts)
    try:
        result = await agent.run(SEARCH_URL, "synthetic-demo", drafter, tracer, run_key=run_id,
                                 max_results=args.limit, credit_cap=args.credit_cap,
                                 state_path=run_dir / "state.db", settings=s)
    finally:
        await llm.aclose()
        provider.shutdown()
        if mock:
            mock.terminate()

    m = score(result, labels, s)
    m["run_id"], m["prompt_hash"], m["evaboot_mode"] = run_id, drafter.prompt_hash, s.evaboot_mode
    m["min_first_pass"] = args.min_first_pass
    m["max_held"] = args.max_held
    m["failures"] = gates(m, args.min_first_pass, args.max_held)
    args.out.mkdir(parents=True, exist_ok=True)
    (run_dir / "leads.json").write_text(json.dumps(
        [{"lead_id": labels[l.key]["lead_id"], **{k: v for k, v in l.__dict__.items()}} for l in result.leads], indent=1, default=str))
    (run_dir / "outbox.jsonl").write_text("".join(json.dumps(o) + "\n" for o in result.outbox))
    (args.out / "eval.json").write_text(json.dumps(m, indent=1))
    report.write_all(m, result, labels, trace_file, args.out)
    print(report.summary_text(m))
    return 1 if m["failures"] else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
