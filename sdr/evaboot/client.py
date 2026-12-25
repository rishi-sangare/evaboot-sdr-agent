"""Adapter for the Evaboot REST API. Same code for the mock and the real API: only the base URL
and key change (EVABOOT_MODE). Handles the documented async pattern (202 while running, 200 when
done), 429 with Retry-After, and maps the documented error codes to exceptions."""
import asyncio
import logging
import time

import httpx

from sdr.config import Settings, get_settings

log = logging.getLogger("evaboot")


class EvabootError(RuntimeError):
    def __init__(self, status: int, type_: str, message: str):
        super().__init__(f"{status} {type_}: {message}")
        self.status, self.type, self.message = status, type_, message


class InsufficientCredits(EvabootError): ...
class LinkedInSessionError(EvabootError): ...
class QuotaExceeded(EvabootError): ...


ERRORS = {402: InsufficientCredits, 409: LinkedInSessionError}


class EvabootClient:
    def __init__(self, settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 max_retry_wait_s: float = 60):
        self.s = settings or get_settings()
        self.max_retry_wait_s = max_retry_wait_s
        self._http = httpx.AsyncClient(base_url=self.s.evaboot_base_url, timeout=40, transport=transport,
                                       headers={"Authorization": f"Bearer {self.s.evaboot_key}"})
        self.retries = 0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def request(self, method: str, path: str, **kw) -> tuple[int, dict]:
        last = ""
        for attempt in range(6):
            try:
                r = await self._http.request(method, path, **kw)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                self.retries += 1
                await asyncio.sleep(min(2 ** attempt, 20))
                last = str(e)
                continue
            if r.status_code == 429:
                body = _json(r)
                wait = float(r.headers.get("retry-after") or body.get("error", {}).get("retry_after_seconds") or 2)
                if wait > self.max_retry_wait_s:   # a daily quota reset is not worth waiting for in-process
                    raise QuotaExceeded(429, body.get("error", {}).get("type", "QuotaExceeded"),
                                        f"retry after {wait:.0f}s exceeds the {self.max_retry_wait_s:.0f}s cap")
                self.retries += 1
                log.info("429 on %s %s, waiting %.1fs", method, path, wait)
                await asyncio.sleep(wait)
                continue
            if r.status_code >= 500:
                self.retries += 1
                await asyncio.sleep(min(2 ** attempt, 20))
                last = f"http {r.status_code}"
                continue
            body = _json(r)
            if r.status_code >= 400:
                e = body.get("error") or {}
                cls = ERRORS.get(r.status_code, EvabootError)
                raise cls(r.status_code, e.get("type", "Error"), e.get("message", r.text[:200]))
            return r.status_code, body
        raise EvabootError(0, "RetriesExhausted", f"{method} {path}: {last}")

    async def poll(self, path: str, params: dict | None = None) -> dict:
        """GET until the job answers 200. Polling GETs are free on Evaboot."""
        deadline = time.monotonic() + self.s.poll_timeout_s
        while True:
            status, body = await self.request("GET", path, params=params)
            if status == 200:
                return body
            if time.monotonic() > deadline:
                raise EvabootError(408, "PollTimeout", f"{path} still running after {self.s.poll_timeout_s}s")
            await asyncio.sleep(self.s.poll_interval_s)

    # ---- account
    async def quota(self) -> dict:
        return (await self.request("GET", "/v1/quota/"))[1]["quota"]

    # ---- Sales Navigator extraction
    async def export_search(self, linkedin_url: str, search_name: str, max_results: int | None = None,
                            list_category: str | None = None) -> dict:
        body = {"linkedin_url": linkedin_url, "search_name": search_name}
        if max_results:
            body["max_results"] = max_results
        if list_category:
            body["list_category"] = list_category
        return (await self.request("POST", "/v1/extractions/url/", json=body))[1]

    async def get_export(self, extraction_id: str, start: int = 0, limit: int | None = None) -> tuple[int, dict]:
        params = {"start": start} | ({"limit": limit} if limit is not None else {})
        return await self.request("GET", f"/v1/extractions/{extraction_id}/", params=params)

    # ---- email finder
    async def find_emails_bulk(self, prospects: list[dict], job_name: str | None = None) -> dict:
        return (await self.request("POST", "/v1/email-finder/", json={"job_name": job_name, "prospects": prospects}))[1]

    async def get_email_finder_job(self, job_id: str) -> tuple[int, dict]:
        return await self.request("GET", f"/v1/email-finder/{job_id}/")

    # ---- email verifier
    async def verify_emails_bulk(self, prospects: list[dict], job_name: str | None = None) -> dict:
        return (await self.request("POST", "/v1/email-validation/", json={"job_name": job_name, "prospects": prospects}))[1]

    async def get_email_verification_job(self, job_id: str) -> tuple[int, dict]:
        return await self.request("GET", f"/v1/email-validation/{job_id}/")


def _json(r: httpx.Response) -> dict:
    try:
        data = r.json()
        return data if isinstance(data, dict) else {"data": data}
    except ValueError:
        return {}
