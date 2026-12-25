"""Gate rules, and the whole agent over MCP against a real mock server process, with a fake LLM
that writes grounded emails from the facts it is given (no model needed)."""
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from sdr import agent
from sdr.config import ROOT, Settings
from sdr.drafting import Drafter
from sdr.gate import RefusedToDraft, assert_sendable, decide
from sdr.llm import LLMResult, ScriptedLLM
from sdr.tracing import load_spans, make_provider


@pytest.mark.parametrize("verdict,ok,reason", [
    ("safe", True, "deliverable"), ("riskier", False, "catch_all"), ("suspect", False, "suspect"),
    ("invalid", False, "invalid"), ("unable_to_check", False, "unverified"), (None, False, "unverified"),
])
def test_gate(verdict, ok, reason):
    assert decide("a@b.example", verdict) == (ok, reason)


def test_gate_no_email():
    assert decide(None, "safe") == (False, "no_email")


async def test_drafter_refuses_catch_all_even_if_called_directly(tmp_path):
    tracer = make_provider(tmp_path / "t.jsonl").get_tracer("t")
    llm = ScriptedLLM([{"subject": "x", "body": "y"}])
    d = Drafter(llm, tracer)
    with pytest.raises(RefusedToDraft):
        await d.draft({"First Name": "A"}, "a@b.example", "riskier")
    assert llm.seen == []               # the model was never called


class FactLLM:
    """Writes an email from LEAD FACTS only. Optionally invents a fact on the first attempt."""
    model = "fact-llm"

    def __init__(self, invent_first=False):
        self.invent_first, self.calls = invent_first, 0

    async def complete_json(self, messages, max_tokens=400, **kw):
        self.calls += 1
        facts = dict(re.findall(r"^([A-Za-z ()0-9]+): (.+)$", messages[1]["content"], re.M))
        body = (f"Hi {facts['First Name']}, you are {facts['Current Job']} at {facts['Company Name']}. "
                "Northwind Outreach drops catch-all and invalid addresses so bounce rates stay low. "
                "Open to a short call next week to see if it fits?\nAlex")
        if self.invent_first and len(messages) == 2:
            body = body.replace("Northwind", f"Congrats on the Series B. Northwind")
        return LLMResult({"subject": f"Lead lists at {facts['Company Name']}", "body": body}, 5, 120, 60)

    async def aclose(self):
        pass


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def mock_server(monkeypatch):
    port = _free_port()
    env = {**os.environ, "MOCK_POLLS_BEFORE_DONE": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "mock.server:app", "--port", str(port),
                             "--log-level", "warning"], cwd=ROOT, env=env)
    for _ in range(50):
        try:
            httpx.get(f"http://127.0.0.1:{port}/_mock/ledger", timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.2)
    monkeypatch.setenv("MOCK_PORT", str(port))
    monkeypatch.setenv("EVABOOT_MODE", "mock")
    monkeypatch.setenv("EVABOOT_POLL_S", "0.01")
    yield port
    proc.terminate()


URL = "https://www.linkedin.com/sales/search/people?query=test"
LABELS = {json.loads(l)["record"]["LinkedIn URL"]: json.loads(l)["label"]
          for l in (ROOT / "data/leads.synthetic.jsonl").read_text().splitlines()}


async def _run(tmp_path, llm, run_key="r1", **kw):
    provider = make_provider(tmp_path / "traces.jsonl")
    tracer = provider.get_tracer("t")
    d = Drafter(llm, tracer)
    res = await agent.run(URL, "test", d, tracer, run_key=run_key, state_path=tmp_path / "state.db",
                          settings=Settings(), **kw)
    provider.shutdown()
    return res


async def test_agent_end_to_end_matches_labels(mock_server, tmp_path):
    res = await _run(tmp_path, FactLLM())
    assert len(res.leads) == 50
    for l in res.leads:
        assert (l.decision, l.reason if l.decision == "refuse" else "deliverable") == \
               (LABELS[l.key]["gate"], LABELS[l.key]["reason"]), l.key
    assert all(o["verdict"] == "safe" for o in res.outbox)
    assert len(res.outbox) == 30
    # credits: 50 export + 6 found (4 safe + 2 riskier) + 33 verified (34 checked, unable_to_check is free)
    assert res.credits_by_step == {"export": 50, "email_finder": 6, "email_verifier": 33}
    names = {s["name"] for s in load_spans(tmp_path / "traces.jsonl")}
    assert {"sdr.run", "evaboot.export", "evaboot.email_finder", "evaboot.email_verifier", "gate",
            "lead", "draft.attempt", "mcp.export_sn_search_or_list"} <= names


async def test_ungrounded_first_draft_is_regenerated(mock_server, tmp_path):
    llm = FactLLM(invent_first=True)
    res = await _run(tmp_path, llm, max_results=5)
    drafted = [l for l in res.leads if l.draft]
    assert drafted and all(l.draft["status"] == "drafted" for l in drafted)
    assert all(len(l.draft["attempts"]) == 2 and not l.draft["first_pass_grounded"] for l in drafted)
    assert all("Series B" not in o["body"] for o in res.outbox)


async def test_rerun_is_idempotent_and_spends_nothing(mock_server, tmp_path):
    first = await _run(tmp_path, FactLLM(), run_key="same")
    llm = FactLLM()
    second = await _run(tmp_path, llm, run_key="same")
    assert first.credits_before - first.credits_after == 89
    assert second.credits_before - second.credits_after == 0      # same jobs polled, drafts reused
    assert llm.calls == 0
    assert [o["body"] for o in first.outbox] == [o["body"] for o in second.outbox]


async def test_credit_cap_stops_before_spending(mock_server, tmp_path):
    with pytest.raises(agent.CreditCapReached):
        await _run(tmp_path, FactLLM(), credit_cap=55)          # export 50 fits, finder (10 more, worst case) does not
