"""MCP server (stdio) exposing the Evaboot steps the SDR agent needs.

Tool names copy Evaboot's hosted MCP server (docs.evaboot.com/mcp-tools) so the agent code reads
the same. Their argument schemas are this repo's own: the hosted server's input schemas are not in
the public docs. Each tool makes one API call through the adapter and returns
{"http_status": 200|202, "body": {...}}; the agent does the polling, so a long job never blocks a
tool call.

Run by the agent as a subprocess:  python -m sdr.mcp_server
"""
import json
import logging

from mcp.server.fastmcp import FastMCP

from sdr.evaboot.client import EvabootClient, EvabootError

logging.getLogger("httpx").setLevel(logging.WARNING)
mcp = FastMCP("evaboot-adapter", log_level="WARNING")
_client: EvabootClient | None = None


def client() -> EvabootClient:
    global _client
    if _client is None:
        _client = EvabootClient()
    return _client


def _out(status: int, body: dict) -> str:
    return json.dumps({"http_status": status, "body": body})


async def _call(coro) -> str:
    try:
        result = await coro
    except EvabootError as e:
        return json.dumps({"http_status": e.status, "error": {"type": e.type, "message": e.message}})
    if isinstance(result, tuple):
        return _out(*result)
    return _out(200, result)


@mcp.tool()
async def get_daily_export_quota() -> str:
    """Credits left and today's Sales Navigator export quota. Free."""
    return await _call(client().quota())


@mcp.tool()
async def export_sn_search_or_list(linkedin_url: str, search_name: str, max_results: int | None = None,
                                   list_category: str | None = None) -> str:
    """Start a Sales Navigator search or lead list export. 1 credit per lead, charged on completion."""
    return await _call(client().export_search(linkedin_url, search_name, max_results, list_category))


@mcp.tool()
async def get_export(extraction_id: str, start: int = 0, limit: int | None = None) -> str:
    """Status (202 while running) or one page of exported leads (200). Free."""
    return await _call(client().get_export(extraction_id, start, limit))


@mcp.tool()
async def find_emails_bulk(prospects: list[dict], job_name: str | None = None) -> str:
    """Start an email finder job. prospects: [{first_name, last_name, company_name, company_domain, source_ref}].
    1 credit per deliverable email found."""
    return await _call(client().find_emails_bulk(prospects, job_name))


@mcp.tool()
async def get_email_finder_job(job_id: str) -> str:
    """Email finder job status (202) or results (200). Free."""
    return await _call(client().get_email_finder_job(job_id))


@mcp.tool()
async def verify_emails_bulk(prospects: list[dict], job_name: str | None = None) -> str:
    """Start an email verification job. prospects: [{email, source_ref}]. 1 credit per address."""
    return await _call(client().verify_emails_bulk(prospects, job_name))


@mcp.tool()
async def get_email_verification_job(job_id: str) -> str:
    """Email verification job status (202) or results (200). Free."""
    return await _call(client().get_email_verification_job(job_id))


if __name__ == "__main__":
    mcp.run()
