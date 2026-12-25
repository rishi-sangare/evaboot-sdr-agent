"""Run the agent on any Sales Navigator search URL.

  uv run python -m sdr --url "https://www.linkedin.com/sales/search/people?..." --name my-search \
      --max-results 50 --credit-cap 150 --run-key my-search-2026-12-25

Against the mock (default) start it first:  uv run uvicorn mock.server:app --port 18210
Against the real API:  EVABOOT_MODE=live EVABOOT_API_KEY=... (not tested here: no account)
Rerunning with the same --run-key resumes: no job is created or paid for twice.
"""
import argparse
import asyncio
import json

from sdr import agent
from sdr.config import get_settings
from sdr.drafting import Drafter
from sdr.llm import OpenAICompatLLM
from sdr.tracing import make_provider


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--max-results", type=int, default=50)
    ap.add_argument("--credit-cap", type=int, default=None)
    ap.add_argument("--run-key", required=True)
    a = ap.parse_args()
    s = get_settings()
    run_dir = s.trace_dir / a.run_key
    provider = make_provider(run_dir / "traces.jsonl", s.otlp_endpoint)
    tracer = provider.get_tracer("sdr")
    llm = OpenAICompatLLM(s)
    try:
        res = await agent.run(a.url, a.name, Drafter(llm, tracer, max_attempts=s.max_draft_attempts), tracer,
                              run_key=a.run_key, max_results=a.max_results, credit_cap=a.credit_cap,
                              state_path=run_dir / "state.db", settings=s)
    finally:
        await llm.aclose()
        provider.shutdown()
    (run_dir / "outbox.jsonl").write_text("".join(json.dumps(o) + "\n" for o in res.outbox))
    refused = sum(l.decision == "refuse" for l in res.leads)
    print(f"{len(res.leads)} leads, {refused} refused by the gate, {len(res.outbox)} drafts in {run_dir / 'outbox.jsonl'}, "
          f"{res.credits_before - res.credits_after} credits spent. Nothing was sent.")


if __name__ == "__main__":
    asyncio.run(main())
