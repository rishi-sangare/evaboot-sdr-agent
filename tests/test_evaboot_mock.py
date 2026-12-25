"""Adapter against the mock, in-process (no network): documented shapes, polling, retries, errors."""
import importlib

import httpx
import pytest

from sdr.config import Settings
from sdr.evaboot.client import EvabootClient, EvabootError, InsufficientCredits


@pytest.fixture
def mock(monkeypatch):
    def make(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, str(v))
        import mock.server as srv
        srv = importlib.reload(srv)
        return srv
    return make


def client_for(srv, key="mock-key") -> EvabootClient:
    s = Settings(evaboot_mode="mock", evaboot_api_key=key, poll_interval_s=0)
    return EvabootClient(s, transport=httpx.ASGITransport(app=srv.app))


URL = "https://www.linkedin.com/sales/search/people?query=test"


async def test_export_polls_202_then_200_and_charges_on_completion(mock):
    srv = mock(MOCK_POLLS_BEFORE_DONE=2, MOCK_CREDITS=100)
    c = client_for(srv)
    ext = await c.export_search(URL, "t", max_results=5)
    assert ext["success"] and ext["extraction_id"].startswith("ext-") and ext["count"] == 0
    status, body = await c.get_export(ext["extraction_id"])
    assert status == 202 and body["status"] == "EXECUTING" and 0 <= body["progress"] < 100
    assert (await c.quota())["credits"] == 100          # nothing charged while running
    body = await c.poll(f"/v1/extractions/{ext['extraction_id']}/")
    assert body["status"] == "EXECUTED" and body["total_count"] == 5 and not body["has_more"]
    assert {"Full Name", "Current Job", "Company Name", "Email", "Email Status"} <= set(body["prospects"][0])
    assert (await c.quota())["credits"] == 95           # 1 credit per lead


async def test_pagination(mock):
    srv = mock(MOCK_POLLS_BEFORE_DONE=0)
    c = client_for(srv)
    ext = await c.export_search(URL, "t", max_results=10)
    _, page = await c.get_export(ext["extraction_id"], start=0, limit=4)
    assert page["returned_count"] == 4 and page["has_more"]
    _, last = await c.get_export(ext["extraction_id"], start=8, limit=4)
    assert last["returned_count"] == 2 and not last["has_more"]


async def test_bad_key_is_401(mock):
    srv = mock()
    with pytest.raises(EvabootError) as e:
        await client_for(srv, key="wrong").quota()
    assert e.value.status == 401


async def test_validation_error_422(mock):
    srv = mock()
    with pytest.raises(EvabootError) as e:
        await client_for(srv).export_search("https://example.com/not-sales-nav", "t")
    assert e.value.status == 422


async def test_429_is_retried_after_retry_after(mock, monkeypatch):
    srv = mock(MOCK_429_EVERY=2)
    c = client_for(srv)
    import asyncio
    slept = []

    async def fake_sleep(s):
        slept.append(s)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await c.quota()
    await c.quota()                       # 2nd request gets 429, retried
    assert c.retries == 1 and slept == [1.0]


async def test_insufficient_credits_402(mock):
    srv = mock(MOCK_CREDITS=2)
    c = client_for(srv)
    with pytest.raises(InsufficientCredits):
        await c.verify_emails_bulk([{"email": f"a{i}@x.example"} for i in range(3)])


async def test_finder_charges_only_found(mock):
    srv = mock(MOCK_POLLS_BEFORE_DONE=0, MOCK_CREDITS=100)
    c = client_for(srv)
    leads = [l for l in srv.world.leads if not l["record"]["Email"]]
    found = [l for l in leads if l["world"]["finder_email"]]
    job = await c.find_emails_bulk([{"first_name": l["record"]["First Name"], "last_name": l["record"]["Last Name"],
                                     "company_domain": l["record"]["Company Domain"]} for l in leads])
    res = await c.poll(f"/v1/email-finder/{job['job_id']}/")
    assert res["status"] == "complete"
    assert sum(1 for p in res["prospects"] if p["found_email"]) == len(found)
    assert all(p["status"] == "failed" and p["found_email"] is None for p in res["prospects"] if not p["found_email"])
    assert (await c.quota())["credits"] == 100 - len(found)


async def test_verifier_verdict_enum(mock):
    srv = mock(MOCK_POLLS_BEFORE_DONE=0)
    c = client_for(srv)
    emails = [l["record"]["Email"] for l in srv.world.leads if l["record"]["Email"]]
    job = await c.verify_emails_bulk([{"email": e} for e in emails])
    res = await c.poll(f"/v1/email-validation/{job['job_id']}/")
    seen = {p["email_validity"] for p in res["prospects"]}
    assert seen <= {"safe", "riskier", "suspect", "invalid", "unable_to_check"}
    assert {"safe", "riskier", "invalid"} <= seen
