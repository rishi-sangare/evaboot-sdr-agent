"""Mock of the Evaboot REST API (https://docs.evaboot.com), built from the documented shapes.

This is not a recording of real traffic: there is no paid account behind this repo. Paths,
status codes, field names, status enums, async 202-then-200 polling and credit rules follow the
public reference as read on 2026-12-25. Where the docs are silent (full lead column list,
whether bulk results echo source_ref), the guess is marked ASSUMPTION.

The data it serves comes from data/leads.synthetic.jsonl: `record` is what an export returns,
`world` is what the finder and verifier answer for that person.

Run:  uv run uvicorn mock.server:app --port 18210
"""
import csv
import io
import itertools
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

DATA = Path(os.environ.get("MOCK_LEADS", Path(__file__).resolve().parent.parent / "data" / "leads.synthetic.jsonl"))
API_KEY = os.environ.get("MOCK_API_KEY", "mock-key")
POLLS_BEFORE_DONE = int(os.environ.get("MOCK_POLLS_BEFORE_DONE", "2"))
# every Nth request gets a 429 with Retry-After, to exercise client backoff (0 = off)
FAIL_429_EVERY = int(os.environ.get("MOCK_429_EVERY", "0"))

app = FastAPI(title="Evaboot API mock")
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class World:
    def __init__(self) -> None:
        self.reset()

    def reset(self, credits: int | None = None) -> None:
        self.leads = [json.loads(line) for line in DATA.read_text().splitlines() if line.strip()]
        self.credits = int(os.environ.get("MOCK_CREDITS", "500")) if credits is None else credits
        self.daily_limit = 2500
        self.used_today = 0
        self.jobs: dict[str, dict] = {}
        self.ledger: dict[str, int] = {"export": 0, "email_finder": 0, "email_verifier": 0}
        self.requests = 0
        self.counter = itertools.count(1)

    def find(self, first: str, last: str, company: str | None, domain: str | None) -> dict | None:
        for lead in self.leads:
            r = lead["record"]
            if r["First Name"].lower() == (first or "").lower() and r["Last Name"].lower() == (last or "").lower():
                if (domain and domain.lower() == r["Company Domain"]) or (company and company.lower() == r["Company Name"].lower()):
                    return lead
        return None

    def verdict(self, email: str) -> str:
        for lead in self.leads:
            w, r = lead["world"], lead["record"]
            if email.lower() in {(r["Email"] or "").lower(), (w["finder_email"] or "").lower()}:
                return w["verify_validity"] or "unable_to_check"
        return "invalid"


world = World()


def err(status: int, type_: str, message: str, headers: dict | None = None, **extra) -> JSONResponse:
    return JSONResponse({"success": False, "error": {"type": type_, "message": message, **extra}},
                        status_code=status, headers=headers)


@app.middleware("http")
async def auth_and_faults(request: Request, call_next):
    if request.url.path.startswith("/_mock"):
        return await call_next(request)
    if request.headers.get("authorization") != f"Bearer {API_KEY}":
        return err(401, "AuthenticationFailed", "Missing or invalid API key.")
    with _lock:
        world.requests += 1
        n = world.requests
    if FAIL_429_EVERY and n % FAIL_429_EVERY == 0:
        return err(429, "RateLimited", "Too many requests.", headers={"Retry-After": "1"}, retry_after_seconds=1)
    return await call_next(request)


# ---------------------------------------------------------------- account

@app.get("/v1/quota/")
def quota():
    return {"success": True, "quota": {
        "daily_limit": world.daily_limit, "used_today": world.used_today,
        "remaining": world.daily_limit - world.used_today, "has_valid_salesnav": True,
        "credits": world.credits,
        "salesnavs": [{"id": "00000000-0000-4000-8000-000000000001", "status": "valid", "name": "Mock seat",
                       "daily_limit": world.daily_limit, "used_today": world.used_today,
                       "remaining": world.daily_limit - world.used_today}]}}


# ---------------------------------------------------------------- Sales Navigator extraction

@app.post("/v1/extractions/url/", status_code=202)
async def create_extraction(request: Request):
    body = await request.json()
    url, name = body.get("linkedin_url", ""), body.get("search_name", "")
    if not url.startswith("https://www.linkedin.com/sales/") or not name or len(name) > 255:
        return err(422, "ValidationError", "linkedin_url must be a Sales Navigator URL and search_name is required.")
    max_results = body.get("max_results")
    leads = world.leads[: int(max_results)] if max_results else world.leads
    if world.used_today + len(leads) > world.daily_limit:
        return err(429, "QuotaExceeded", "Daily export quota spent.", headers={"Retry-After": "3600"},
                   retry_after_seconds=3600, quota_resets_at="2026-12-26T00:00:00Z")
    ext_id = f"ext-{next(world.counter):05d}"
    world.jobs[ext_id] = {"kind": "extraction", "polls": 0, "name": name, "leads": leads,
                          "created_at": _now(), "status": "SCHEDULED", "charged": False}
    return {"success": True, "extraction_id": ext_id, "message": "Extraction started.",
            "status": "Scraping initiated", "count": 0, "unresolved_urls": [], "other_matches": []}


@app.get("/v1/extractions/{ext_id}/")
def get_extraction(ext_id: str, start: int = 0, limit: int | None = None):
    job = world.jobs.get(ext_id)
    if not job or job["kind"] != "extraction":
        return err(404, "NotFound", "Unknown extraction id.")
    job["polls"] += 1
    total = len(job["leads"])
    base = {"search_id": ext_id, "search_name": job["name"], "extraction_type": "SEARCH",
            "created_at": job["created_at"]}
    if job["polls"] <= POLLS_BEFORE_DONE and job["status"] not in ("EXECUTED", "FAILED"):
        job["status"] = "EXECUTING"
        progress = int(100 * job["polls"] / (POLLS_BEFORE_DONE + 1))
        return JSONResponse({**base, "status": "EXECUTING", "progress": progress, "total_prospects": 0,
                             "completed_at": None, "failure_reason": None, "prospects": []}, status_code=202)
    if not job["charged"]:
        if world.credits < total:
            job["status"], job["failure_reason"] = "FAILED", "insufficient_credits"
        else:
            world.credits -= total          # 1 credit per lead, email included, charged on completion
            world.ledger["export"] += total
            world.used_today += total
            job["status"], job["failure_reason"] = "EXECUTED", None
            job["completed_at"] = _now()
        job["charged"] = True
    prospects = [] if job["status"] == "FAILED" else [lead["record"] for lead in job["leads"]]
    page = prospects[start: None if limit is None else start + limit]
    return {**base, "status": job["status"], "progress": 100, "total_prospects": total,
            "completed_at": job.get("completed_at"), "failure_reason": job.get("failure_reason"),
            "prospects": page, "start": start, "limit": limit, "returned_count": len(page),
            "total_count": len(prospects), "has_more": start + len(page) < len(prospects)}


@app.get("/v1/extractions/{ext_id}/file/")
def get_extraction_file(ext_id: str):
    job = world.jobs.get(ext_id)
    if not job or job["kind"] != "extraction":
        return err(404, "NotFound", "Unknown extraction id.")
    if job["status"] != "EXECUTED":
        return err(402, "InsufficientCredits", "Export is locked.")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(job["leads"][0]["record"].keys()))
    w.writeheader()
    for lead in job["leads"]:
        w.writerow(lead["record"])
    return {"filename": f"{job['name']}.csv", "mime_type": "text/csv", "content": buf.getvalue()}


# ---------------------------------------------------------------- email finder

def _finder_prospect(p: dict) -> dict:
    lead = world.find(p.get("first_name"), p.get("last_name"), p.get("company_name"), p.get("company_domain"))
    email = lead["world"]["finder_email"] if lead else None
    validity = lead["world"]["finder_validity"] if lead else None
    out = {"id": str(uuid.uuid4()), "first_name": p.get("first_name"), "last_name": p.get("last_name"),
           "full_name": f"{p.get('first_name', '')} {p.get('last_name', '')}".strip(),
           "company_name": p.get("company_name"), "company_domain": p.get("company_domain"),
           "found_email": email, "email_validity": validity,
           "status": "complete" if email else "failed",
           "error_message": None if email else "Email not found"}
    if "source_ref" in p:
        out["source_ref"] = p["source_ref"]   # ASSUMPTION: the docs do not say whether results echo it
    return out


def _charge_found(prospects: list[dict]) -> None:
    found = sum(1 for p in prospects if p["found_email"] and p["email_validity"] in ("safe", "riskier"))
    world.credits -= found                     # 1 credit per deliverable email found
    world.ledger["email_finder"] += found


@app.post("/v1/email-finder/single/")
async def finder_single(request: Request):
    p = await request.json()
    if not p.get("first_name") or not p.get("last_name") or not (p.get("company_name") or p.get("company_domain")):
        return err(422, "ValidationError", "first_name, last_name and company_name or company_domain are required.")
    if world.credits < 1:
        return err(402, "InsufficientCredits", "Balance below 1 credit.")
    prospect = _finder_prospect(p)
    _charge_found([prospect])
    return {"success": True, "job_id": str(uuid.uuid4()), "prospect": prospect}


@app.post("/v1/email-finder/", status_code=202)
async def finder_bulk(request: Request):
    body = await request.json()
    prospects = body.get("prospects") or []
    if not prospects:
        return err(422, "ValidationError", "prospects is required.")
    job_id = str(uuid.uuid4())
    world.jobs[job_id] = {"kind": "finder", "polls": 0, "input": prospects, "created_at": _now(),
                          "name": body.get("job_name"), "results": None}
    return {"success": True, "job_id": job_id, "message": "Email finder job created."}


@app.get("/v1/email-finder/{job_id}/")
def finder_get(job_id: str):
    job = world.jobs.get(job_id)
    if not job or job["kind"] != "finder":
        return err(404, "NotFound", "Unknown job id.")
    job["polls"] += 1
    base = {"id": job_id, "created_at": job["created_at"], "updated_at": _now(),
            "prospect_count": len(job["input"]), "job_type": "bulk", "write_back": False, "error_message": None}
    if job["polls"] <= POLLS_BEFORE_DONE:
        return JSONResponse({**base, "status": "running", "progress": int(100 * job["polls"] / (POLLS_BEFORE_DONE + 1)),
                             "prospects": []}, status_code=202)
    if job["results"] is None:
        job["results"] = [_finder_prospect(p) for p in job["input"]]
        _charge_found(job["results"])
    return {**base, "status": "complete", "progress": 100, "prospects": job["results"]}


# ---------------------------------------------------------------- email verifier

def _verify(email: str, source_ref=None) -> dict:
    validity = world.verdict(email)
    out = {"id": str(uuid.uuid4()), "email": email, "email_validity": validity,
           "status": "failed" if validity == "unable_to_check" else "complete",
           "error_message": "Unable to check this address." if validity == "unable_to_check" else None}
    if source_ref is not None:
        out["source_ref"] = source_ref        # ASSUMPTION, as above
    return out


def _charge_verified(prospects: list[dict]) -> None:
    n = sum(1 for p in prospects if p["email_validity"] != "unable_to_check")   # errors are not charged
    world.credits -= n
    world.ledger["email_verifier"] += n


@app.post("/v1/email-validation/single/")
async def verify_single(request: Request):
    body = await request.json()
    if not body.get("email"):
        return err(422, "ValidationError", "email is required.")
    if world.credits < 1:
        return err(402, "InsufficientCredits", "Balance below 1 credit.")
    prospect = _verify(body["email"])
    _charge_verified([prospect])
    return {"success": True, "job_id": str(uuid.uuid4()), "prospect": prospect}


@app.post("/v1/email-validation/", status_code=202)
async def verify_bulk(request: Request):
    body = await request.json()
    prospects = body.get("prospects") or []
    if not prospects:
        return err(422, "ValidationError", "prospects is required.")
    if world.credits < len(prospects):
        return err(402, "InsufficientCredits", "Not enough credits for this job.")
    job_id = str(uuid.uuid4())
    world.jobs[job_id] = {"kind": "verifier", "polls": 0, "input": prospects, "created_at": _now(), "results": None}
    return {"success": True, "job_id": job_id, "message": "Email verification job created."}


@app.get("/v1/email-validation/{job_id}/")
def verify_get(job_id: str):
    job = world.jobs.get(job_id)
    if not job or job["kind"] != "verifier":
        return err(404, "NotFound", "Unknown job id.")
    job["polls"] += 1
    base = {"id": job_id, "created_at": job["created_at"], "updated_at": _now(), "job_type": "bulk",
            "write_back": False, "error_message": None}
    if job["polls"] <= POLLS_BEFORE_DONE:
        return JSONResponse({**base, "status": "running", "progress": int(100 * job["polls"] / (POLLS_BEFORE_DONE + 1)),
                             "prospects": []}, status_code=202)
    if job["results"] is None:
        job["results"] = [_verify(p["email"], p.get("source_ref")) for p in job["input"]]
        _charge_verified(job["results"])
    return {**base, "status": "complete", "progress": 100, "prospects": job["results"]}


# ---------------------------------------------------------------- mock-only admin (not part of Evaboot's API)

@app.get("/_mock/ledger")
def ledger():
    return {"credits_left": world.credits, "spent": world.ledger, "requests": world.requests}


@app.post("/_mock/reset")
async def reset(request: Request):
    body = await request.json() if (await request.body()) else {}
    world.reset(body.get("credits"))
    return {"ok": True, "credits": world.credits}
