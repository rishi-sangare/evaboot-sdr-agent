"""The SDR agent: an MCP client that runs Evaboot's documented flow, then drafts.

  1. export_sn_search_or_list  -> poll get_export      (Sales Navigator leads, some with emails)
  2. find_emails_bulk          -> poll get_email_finder_job  (only leads the export had no email for)
  3. verify_emails_bulk        -> poll get_email_verification_job  (only addresses that look sendable)
  4. deliverability gate       (code: only "safe" passes)
  5. draft + grounding check   (LLM; regenerate with feedback, max N attempts)

Orchestration is plain code, not an LLM planner: every step spends credits, so the order and the
spend caps are fixed and testable. The LLM only writes the email.

Idempotency: job ids and finished drafts are kept in a small SQLite file keyed by run_key, so a
rerun after a crash polls the jobs it already paid for instead of starting new ones.
"""
import asyncio
import json
import os
import sqlite3
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from opentelemetry.trace import Tracer

from sdr.config import ROOT, Settings, get_settings
from sdr.drafting import Drafter
from sdr.gate import decide


class CreditCapReached(RuntimeError):
    pass


@dataclass
class LeadState:
    key: str                         # LinkedIn URL: stable across reruns
    record: dict
    email: str | None = None
    email_source: str | None = None  # export | finder
    export_status: str | None = None
    finder_validity: str | None = None
    verify_validity: str | None = None
    decision: str = "pending"        # draft | refuse | skipped
    reason: str = ""
    draft: dict | None = None


@dataclass
class RunResult:
    run_key: str
    leads: list[LeadState]
    credits_before: int
    credits_after: int
    credits_by_step: dict[str, int]
    api_seconds: float
    draft_seconds: float
    tool_calls: int
    polls: int
    outbox: list[dict] = field(default_factory=list)


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("create table if not exists jobs (run_key text, step text, job_id text, primary key (run_key, step))")
        self.db.execute("create table if not exists drafts (run_key text, lead_key text, prompt_hash text, model text,"
                        " outcome text, primary key (run_key, lead_key, prompt_hash, model))")

    def job(self, run_key: str, step: str) -> str | None:
        row = self.db.execute("select job_id from jobs where run_key=? and step=?", (run_key, step)).fetchone()
        return row[0] if row else None

    def save_job(self, run_key: str, step: str, job_id: str) -> None:
        self.db.execute("insert or replace into jobs values (?,?,?)", (run_key, step, job_id))
        self.db.commit()

    def draft(self, run_key: str, lead_key: str, prompt_hash: str, model: str) -> dict | None:
        row = self.db.execute("select outcome from drafts where run_key=? and lead_key=? and prompt_hash=? and model=?",
                              (run_key, lead_key, prompt_hash, model)).fetchone()
        return json.loads(row[0]) if row else None

    def save_draft(self, run_key: str, lead_key: str, prompt_hash: str, model: str, outcome: dict) -> None:
        self.db.execute("insert or replace into drafts values (?,?,?,?,?)",
                        (run_key, lead_key, prompt_hash, model, json.dumps(outcome)))
        self.db.commit()


class Tools:
    """Thin wrapper over the MCP session: one span per tool call, JSON in and out."""

    def __init__(self, session: ClientSession, tracer: Tracer, poll_s: float, poll_timeout_s: float):
        self.s, self.tracer, self.poll_s, self.poll_timeout_s = session, tracer, poll_s, poll_timeout_s
        self.calls = 0
        self.polls = 0

    async def call(self, name: str, **args) -> dict:
        with self.tracer.start_as_current_span(f"mcp.{name}") as span:
            span.set_attribute("mcp.tool", name)
            self.calls += 1
            res = await self.s.call_tool(name, {k: v for k, v in args.items() if v is not None})
            text = res.content[0].text if res.content else "{}"
            out = json.loads(text)
            span.set_attribute("http.status", out.get("http_status", 0))
            if res.isError or "error" in out:
                span.set_attribute("error", text[:300])
                raise RuntimeError(f"{name} failed: {text[:300]}")
            return out

    async def until_done(self, name: str, **args) -> dict:
        deadline = time.monotonic() + self.poll_timeout_s
        while True:
            out = await self.call(name, **args)
            if out["http_status"] == 200:
                return out["body"]
            self.polls += 1
            if time.monotonic() > deadline:
                raise TimeoutError(f"{name} still running after {self.poll_timeout_s}s")
            await asyncio.sleep(self.poll_s)


async def _credits(tools: Tools) -> int:
    return int((await tools.call("get_daily_export_quota"))["body"]["credits"])


def _check_cap(spent: int, next_cost: int, cap: int | None, balance: int, step: str) -> None:
    if cap is not None and spent + next_cost > cap:
        raise CreditCapReached(f"{step} could cost {next_cost} credits; {spent} spent, cap is {cap}")
    if next_cost > balance:
        raise CreditCapReached(f"{step} could cost {next_cost} credits; balance is {balance}")


async def run(*args, **kw) -> "RunResult":
    try:
        return await _run(*args, **kw)
    except BaseExceptionGroup as eg:       # the MCP client's task group wraps errors; surface the first
        first = eg
        while isinstance(first, BaseExceptionGroup):
            first = first.exceptions[0]
        raise first from eg


async def _run(linkedin_url: str, search_name: str, drafter: Drafter, tracer: Tracer, *,
              run_key: str, max_results: int = 50, credit_cap: int | None = None,
              state_path: Path | None = None, settings: Settings | None = None) -> RunResult:
    s = settings or get_settings()
    state = State(state_path or ROOT / "state" / "sdr.db")
    params = StdioServerParameters(command=sys.executable, args=["-m", "sdr.mcp_server"],
                                   env={**os.environ, "PYTHONPATH": str(ROOT)}, cwd=str(ROOT))
    async with AsyncExitStack() as stack:
        read, write = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        tools = Tools(session, tracer, s.poll_interval_s, s.poll_timeout_s)

        with tracer.start_as_current_span("sdr.run") as root:
            root.set_attribute("run.key", run_key)
            root.set_attribute("evaboot.mode", s.evaboot_mode)
            t_api = time.perf_counter()
            credits_before = await _credits(tools)
            by_step: dict[str, int] = {}

            async def spent_on(step: str, before: int) -> int:
                now = await _credits(tools)
                by_step[step] = before - now
                return now

            # 1. export
            with tracer.start_as_current_span("evaboot.export") as span:
                _check_cap(0, max_results, credit_cap, credits_before, "export")
                ext_id = state.job(run_key, "export")
                if not ext_id:
                    ext_id = (await tools.call("export_sn_search_or_list", linkedin_url=linkedin_url,
                                               search_name=search_name, max_results=max_results))["body"]["extraction_id"]
                    state.save_job(run_key, "export", ext_id)
                span.set_attribute("extraction_id", ext_id)
                body = await tools.until_done("get_export", extraction_id=ext_id)
                if body.get("status") == "FAILED":
                    raise RuntimeError(f"export failed: {body.get('failure_reason')}")
                prospects = list(body["prospects"])
                while body.get("has_more"):
                    body = await tools.until_done("get_export", extraction_id=ext_id,
                                                  start=body["start"] + body["returned_count"])
                    prospects += body["prospects"]
                span.set_attribute("leads", len(prospects))
                credits = await spent_on("export", credits_before)

            leads = [LeadState(key=p.get("LinkedIn URL") or p.get("Full Name"), record=p,
                               email=p.get("Email") or None, email_source="export" if p.get("Email") else None,
                               export_status=p.get("Email Status") or None) for p in prospects]

            # 2. email finder, only for leads without an address
            need = [l for l in leads if not l.email]
            if need:
                with tracer.start_as_current_span("evaboot.email_finder") as span:
                    span.set_attribute("prospects", len(need))
                    _check_cap(credits_before - credits, len(need), credit_cap, credits, "email_finder")
                    job = state.job(run_key, "finder")
                    if not job:
                        job = (await tools.call("find_emails_bulk", job_name=f"{search_name} finder", prospects=[
                            {"first_name": l.record["First Name"], "last_name": l.record["Last Name"],
                             "company_name": l.record["Company Name"], "company_domain": l.record.get("Company Domain"),
                             "source_ref": l.key} for l in need]))["body"]["job_id"]
                        state.save_job(run_key, "finder", job)
                    res = await tools.until_done("get_email_finder_job", job_id=job)
                    by_name = {(p["first_name"], p["last_name"], p.get("company_domain")): p for p in res["prospects"]}
                    for l in need:
                        p = by_name.get((l.record["First Name"], l.record["Last Name"], l.record.get("Company Domain")))
                        if p and p.get("found_email"):
                            l.email, l.email_source, l.finder_validity = p["found_email"], "finder", p.get("email_validity")
                    span.set_attribute("found", sum(1 for l in need if l.email))
                    credits = await spent_on("email_finder", credits)

            # pre-filter: an address Evaboot already called riskier/invalid/suspect is not worth a verify credit
            candidates = []
            for l in leads:
                status = l.export_status if l.email_source == "export" else l.finder_validity
                ok, reason = decide(l.email, status)
                if ok:
                    candidates.append(l)
                else:
                    l.decision, l.reason = "refuse", reason

            # 3. verify right before drafting: export-time statuses go stale
            if candidates:
                with tracer.start_as_current_span("evaboot.email_verifier") as span:
                    span.set_attribute("addresses", len(candidates))
                    _check_cap(credits_before - credits, len(candidates), credit_cap, credits, "email_verifier")
                    job = state.job(run_key, "verify")
                    if not job:
                        job = (await tools.call("verify_emails_bulk", job_name=f"{search_name} verify", prospects=[
                            {"email": l.email, "source_ref": l.key} for l in candidates]))["body"]["job_id"]
                        state.save_job(run_key, "verify", job)
                    res = await tools.until_done("get_email_verification_job", job_id=job)
                    verdicts = {p["email"].lower(): p.get("email_validity") for p in res["prospects"]}
                    for l in candidates:
                        l.verify_validity = verdicts.get(l.email.lower())
                    credits = await spent_on("email_verifier", credits)

            # 4. gate
            with tracer.start_as_current_span("gate") as span:
                for l in candidates:
                    ok, reason = decide(l.email, l.verify_validity)
                    l.decision, l.reason = ("draft" if ok else "refuse"), reason
                span.set_attribute("cleared", sum(l.decision == "draft" for l in leads))
                span.set_attribute("refused", sum(l.decision == "refuse" for l in leads))
            api_seconds = time.perf_counter() - t_api

            # 5. draft
            t_draft = time.perf_counter()
            outbox = []
            for l in leads:
                with tracer.start_as_current_span("lead") as span:
                    span.set_attribute("lead.key", l.key)
                    span.set_attribute("lead.company", l.record.get("Company Name", ""))
                    span.set_attribute("lead.email_verdict", str(l.verify_validity or l.export_status or l.finder_validity))
                    span.set_attribute("lead.decision", l.decision)
                    span.set_attribute("lead.reason", l.reason)
                    if l.decision != "draft":
                        continue
                    cached = state.draft(run_key, l.key, drafter.prompt_hash, drafter.llm.model)
                    if cached:
                        l.draft = cached
                        span.set_attribute("draft.cached", True)
                    else:
                        outcome = await drafter.draft(l.record, l.email, l.verify_validity)
                        l.draft = asdict(outcome) | {"first_pass_grounded": outcome.first_pass_grounded}
                        if outcome.status != "error":
                            state.save_draft(run_key, l.key, drafter.prompt_hash, drafter.llm.model, l.draft)
                    span.set_attribute("draft.status", l.draft["status"])
                    span.set_attribute("draft.attempts", len(l.draft["attempts"]))
                    if l.draft["status"] == "drafted":
                        outbox.append({"to": l.email, "verdict": l.verify_validity, "lead_key": l.key,
                                       "subject": l.draft["subject"], "body": l.draft["body"]})
            draft_seconds = time.perf_counter() - t_draft
            root.set_attribute("credits.spent", credits_before - credits)
            root.set_attribute("outbox", len(outbox))

        return RunResult(run_key, leads, credits_before, credits, by_step, api_seconds, draft_seconds,
                         tools.calls, tools.polls, outbox)
