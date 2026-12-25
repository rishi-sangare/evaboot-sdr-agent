# Architecture notes: memory, retries, idempotency, credit caps

One page on the parts that matter once this runs against a real Evaboot account with real credits.

## Shape

```
evals/run_eval.py ──> sdr/agent.py  (MCP client, plain-code orchestration)
                          │  stdio
                          ▼
                     sdr/mcp_server.py  (tools named like Evaboot's hosted MCP)
                          │
                          ▼
                     sdr/evaboot/client.py  (REST adapter)
                          │  EVABOOT_MODE=mock | live
                 ┌────────┴─────────┐
           mock/server.py      api.evaboot.com
```

The LLM is only used to write the email. Which step runs, in what order, and how many credits it may spend is code. A planner LLM choosing tools would be easy to add, but every Evaboot step costs credits and the order never changes, so letting a model decide it adds risk and nothing else.

## Memory

There are two kinds, kept apart on purpose.

- **Run state** is in `state.db` (SQLite) with two tables. `jobs` stores the Evaboot job id for each step (export, finder, verify), keyed by `run_key`. `drafts` stores each finished draft, keyed by `(run_key, lead, prompt_hash, model)`. That is all the agent remembers between runs, and it is enough to resume.
- **Lead facts** are never "remembered" by the model. Each draft call gets one lead record and the sender's fact sheet, and nothing else. No conversation history carries over between leads, so one lead's facts can't leak into another lead's email. The grounding check also only accepts evidence from that one record.

For a production version I'd add a contact-history table (last touch, reply, opt-out) and check it before the export step, so the agent never re-drafts someone who replied or opted out.

## Retries

- **Evaboot 429**: wait for `Retry-After` (or `error.retry_after_seconds`), then retry. If the wait is longer than `max_retry_wait_s` (60 s by default), raise `QuotaExceeded`. A daily quota reset at 00:00 UTC is not worth holding a process for. The run stops and resumes later from its saved job ids.
- **5xx and network errors**: exponential backoff, up to 6 tries.
- **402, 409, 422**: no retry. Insufficient credits, a broken LinkedIn session, or a bad request won't get better by asking again.
- **202 polling**: poll the GET endpoint (free on Evaboot) every `EVABOOT_POLL_S` until it returns 200, with a timeout. The MCP tools never block: each tool makes one call and the agent does the waiting, so a long export never times out a tool call.
- **LLM**: a malformed JSON reply is retried with a "JSON only" nudge. An ungrounded draft is regenerated with feedback that quotes the unsupported facts, at most `MAX_DRAFT_ATTEMPTS` (3) times. The first attempt runs at temperature 0, so it can be repeated. Retries run at 0.6, because a greedy retry tends to return the same text.
- A lead that still has no grounded draft after 3 attempts is **held for review**. It is never sent.

## Idempotency

The expensive mistake is paying twice: re-exporting 2,500 leads because the process died while polling.

- A job id is saved **before** polling starts. A rerun with the same `run_key` polls the existing job and does not create a new one.
- Evaboot charges the export on completion, and finder and verifier per result, so a resumed poll is free.
- Finished drafts are cached by `(run_key, lead, prompt_hash, model)`. A rerun reuses them, but a prompt or model change makes new ones.
- `tests/test_gate_and_agent.py::test_rerun_is_idempotent_and_spends_nothing` runs the agent twice with the same key. The second run spends 0 credits and makes 0 LLM calls.
- Webhooks are not used here. If they were: verify `X-Evaboot-Signature-V2` (HMAC-SHA256 over `"<t>.<raw body>"`), reject old timestamps, and make the handler upsert by job id, because the docs say a retried delivery keeps the same timestamp.

## Credit spend caps

- `--credit-cap N` is a hard ceiling per run. Before each paid step the agent works out that step's worst-case cost: export = `max_results`, finder = one credit per lead with no email, verifier = one per address. If spent plus worst case would go over the cap, or over the live balance from `get_daily_export_quota`, the agent raises `CreditCapReached` **before** calling the paid tool. Tested in `test_credit_cap_stops_before_spending`.
- Spending less is better than capping:
  - The finder runs only for leads the export returned with no email.
  - The verifier runs only on addresses that still look sendable. If the export or finder already said `riskier`, `invalid` or `suspect`, the agent refuses that lead without paying to check it again.
  - Addresses that were `safe` at export time are re-verified right before drafting, because export-time statuses go stale. In the synthetic set that recheck catches 4 of the 50 leads: 2 turned catch-all, 1 invalid and 1 unverifiable.
- Credits spent are measured as the difference in the account balance from `GET /v1/quota/`, not estimated. Against the mock this matches the documented rules (see `test_agent_end_to_end_matches_labels`).

## The deliverability gate

`sdr/gate.py` lets only `safe` through. Evaboot's help center says catch-all servers show up as `riskier`, so `riskier` counts as catch-all and is refused. `suspect`, `invalid`, `unable_to_check` and no email are refused too. The gate is checked twice: once in the agent and again inside `Drafter.draft`, which raises `RefusedToDraft` before the model is called. A bug in the orchestration still can't produce a draft for a catch-all address.

## What changes for live mode

`EVABOOT_MODE=live` plus `EVABOOT_API_KEY` points the same adapter at `https://api.evaboot.com`. Things I could not check without an account:
- the full lead column list (the docs name only some columns; see the README)
- whether bulk finder and verifier results echo `source_ref` (the agent matches by name and domain, so it doesn't need it)
- real timings: set `EVABOOT_POLL_S=5` or so, because the docs only say to poll "in a few seconds"

The other way to go live is to point the agent's MCP client at Evaboot's hosted server (`https://mcp.evaboot.com/mcp`). The tool names here already match it. The argument schemas would need checking against its `tools/list`, because the public docs don't publish them.
