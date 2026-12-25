# evaboot-sdr-agent

A small SDR agent built around Evaboot's documented flow: Sales Navigator export, then email finder, then email verifier. It refuses to draft for catch-all or invalid addresses, writes one first-touch email per lead using only facts from the lead record, and scores every claim in every draft against that record. CI runs the whole thing with a real LLM and goes red on an ungrounded claim, on a draft to a non-safe address, or on a drop in first-pass grounding.

**Mocks, stated up front.** I don't have an Evaboot account (the API needs a paid plan), so this repo has never called `api.evaboot.com`. The Evaboot side is `mock/server.py`, written from the public API reference at docs.evaboot.com (read 2026-12-25). It is not a recording of real traffic. The leads are **synthetic**: 50 made-up people at made-up companies on the reserved `.example` domain. The LLM is a local Qwen2.5-7B (MLX on a Mac, Ollama in CI), so the LLM cost is $0, and the token counts are the real ones the server reported.

## Latest eval (50 synthetic leads, local Qwen2.5-7B-Instruct-4bit)

From [`reports/eval-report.md`](reports/eval-report.md):

| | |
|---|---|
| Gate decisions that match the labels | 50/50 |
| Drafts sent to a catch-all / invalid / unverified address | 0 |
| Leads cleared by the gate / qualified (grounded draft in the outbox) | 30 / 29 |
| Leads held for review (no grounded draft after 3 tries, never sent) | 1 |
| Claims grounded in the final drafts | 95/96 (the 1 miss is in the held draft) |
| Ungrounded claims in the outbox, re-checked from the outbox text | 0 |
| Drafts fully grounded on the first attempt | 24/30 (CI floor 70%) |
| Evaboot credits spent (mock, documented credit rules) | 89 (export 50, finder 6, verifier 33) |
| Per qualified lead | 3.07 credits, 661 tokens, $0.28 |
| Drafting time per lead, p50 / p95 | 7.6 s / 25.7 s (local MLX server shared with other jobs, so this swings with load) |

The `$` figure uses $0.09 per credit, from the 100-credit plan on evaboot.com/pricing. LLM tokens are priced at $0 because the model runs locally. To price a hosted model, set `LLM_USD_PER_MTOK_IN` and `LLM_USD_PER_MTOK_OUT`.

`reports/index.html` is the same run as a page: a drafts table with each email's grounding score, plus the trace waterfall.

## What CI catches

[PR #1](https://github.com/rishi-sangare/evaboot-sdr-agent/pull/1) makes a "punchier" prompt edit: it swaps the "never invent numbers, funding, growth..." rule for "open with a concrete stat about their company's momentum". CI goes red, then the revert turns it green. Run locally on the same 25 leads CI uses:

| | good prompt | bad prompt |
|---|---|---|
| Drafts grounded on the first attempt | 15/16 | 6/16 |
| Leads held for review (no grounded draft after 3 tries) | 0 | 3 |
| Qualified leads (grounded draft in the outbox) | 16 | 13 |
| Tokens per qualified lead | 501 | 1,525 |

Retries hide most of a bad prompt: the checker sends the unsupported facts back and the model fixes them. So the CI gate also checks the first-pass rate, not only the outbox.

In CI (same 25 leads, Ollama `qwen2.5:7b` on the runner's CPU, about 10 minutes a run):

| CI run | first-pass grounded | held | qualified | tokens / qualified lead | result |
|---|---|---|---|---|---|
| main, first push | 13/16 | 1 | 15 | 716 | green |
| PR #1, bad prompt | 6/16 | 4 | 12 | 1,653 | **red** |
| PR #1, revert | 15/16 | 0 | 16 | 498 | green |

Ollama on CPU isn't bit-for-bit repeatable between runs (13/16 vs 15/16 on the same prompt), which is why the floor sits at 70% and not right under the local number. Gates: first-pass rate at least 70%, at most 2 leads held, and zero ungrounded claims or non-safe addresses in the outbox.

## How it works

```
evals/run_eval.py ─> sdr/agent.py (MCP client) ─stdio─> sdr/mcp_server.py ─> sdr/evaboot/client.py ─> mock or api.evaboot.com
```

1. **Export**: `export_sn_search_or_list`, then poll `get_export` until it stops returning 202. Leads come back with Evaboot's columns, and some already have an email and an `Email Status`.
2. **Find**: `find_emails_bulk`, only for leads the export returned with no email.
3. **Verify**: `verify_emails_bulk`, only for addresses that still look sendable, right before drafting (an export-time status can go stale).
4. **Gate** (`sdr/gate.py`, plain code): only `safe` passes. Evaboot's help center says catch-all servers come back as `riskier`, so `riskier` is refused, along with `suspect`, `invalid`, `unable_to_check` and no email. `Drafter.draft` checks the gate again and raises before the model is called, so a bug elsewhere still can't draft to a catch-all.
5. **Draft**: the model gets one lead's fact sheet and the sender's fact sheet ([`config/sender.yaml`](config/sender.yaml), a made-up company), and returns `{subject, body}`.
6. **Grounding check** (`sdr/grounding.py`, deterministic): splits the draft into sentences and pulls out the facts in each one: numbers, tenure ("two years"), capitalised names, and claim patterns that need a specific field (role change, growth, a LinkedIn post, a previous employer). Some claims can never be backed by an export: funding, revenue, awards, hiring, "we met", "following up". A sentence with a fact is a claim, and it is grounded only if every fact maps to a record field. Ungrounded drafts are regenerated with the unsupported facts quoted back, up to 3 attempts. After that the lead is held for a human.
7. **Outbox**: `reports/runs/<run>/outbox.jsonl`. **Nothing is ever sent.**

The tool names match Evaboot's hosted MCP server (docs.evaboot.com/mcp-tools). The argument schemas are my own, because the hosted server's input schemas aren't in the public docs. Orchestration is plain code. The LLM only writes the email, because every other step spends credits. Notes on memory, retries, idempotency and credit caps: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

### The checker is tested too

[`evals/checker_cases.jsonl`](evals/checker_cases.jsonl) has 30 hand-labelled sentences: 11 grounded and 19 not ("congrats on the new role" with no job change, "raised a Series B", "your team grew 40%", "Quillmark Labs" when the company is Quillmark Freight, "8% growth in sales" when the 8% is headcount growth, ...). `pytest` checks all 30. That last rule came out of the eval itself: a retried draft turned the +12% headcount growth into "12% in sales", and the first version of the checker let it through. Known gaps, so they aren't hidden:
- In a subject line, or at the start of a sentence, only words that are rare in English count as names. An invented "Blue Harbor" in those spots gets through. Mid-sentence it is caught.
- It checks facts, not meaning. "Northwind helps with payroll" is a wrong claim about the sender, but it has no checkable fact in it, so it passes. An LLM judge on top would catch that, at more cost per lead. I left it out of the CI gate on purpose, because the gate has to give the same answer every time.

## Tracing

OpenTelemetry spans for every step (`sdr.run` > `evaboot.export` / `email_finder` / `email_verifier` > `gate` > `lead` > `draft.attempt`), with token counts, latency, grounding scores and the unsupported facts as attributes. They go to `reports/runs/<run>/traces.jsonl`, and also to any OTLP endpoint if `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is set (a self-hosted Jaeger, Phoenix or Langfuse all take OTLP). No SaaS, no key. I have only tested the local JSONL path.

## Run it

```bash
uv sync
uv run pytest -q                       # unit + agent-over-MCP tests, fake LLM, no model needed
uv run python -m evals.run_eval        # 50 leads; needs an OpenAI-compatible LLM (see below)
open reports/index.html
```

LLM: any OpenAI-compatible server. Defaults to `http://127.0.0.1:8100/v1` with `mlx-community/Qwen2.5-7B-Instruct-4bit`:

```bash
uvx --from mlx-lm mlx_lm.server --model mlx-community/Qwen2.5-7B-Instruct-4bit --port 8100
# or Ollama: LLM_BASE_URL=http://127.0.0.1:11434/v1 LLM_MODEL=qwen2.5:7b
```

The eval starts the Evaboot mock on port 18210 by itself. To run the agent on your own search: `uv run python -m sdr --url ... --name ... --run-key ...`.

## Switching to the real API

```bash
EVABOOT_MODE=live EVABOOT_API_KEY=... uv run python -m sdr --url "<sales nav url>" --name test --max-results 10 --credit-cap 40 --run-key first-live
```

Same adapter, different base URL and key. What a real key would show that I can't:
- whether the mock's guesses hold. The docs name only some lead columns ("Full Name", "Current Job", "Company Name", "Email", "Email Status"). The rest (`Company Headcount`, `Months in Current Position`, `Changed Jobs (90d)`, `Recent LinkedIn Post`, ...) are my guesses, so the field names in `sdr/grounding.py` would need mapping.
- real polling times, real 429 behaviour, and how often export-time statuses actually go stale.
- whether bulk results echo `source_ref`. The agent matches on name and domain, so it doesn't depend on it.

## Layout

```
sdr/agent.py           MCP client agent: export -> find -> verify -> gate -> draft
sdr/mcp_server.py      MCP tools (Evaboot's names) over the adapter
sdr/evaboot/client.py  REST adapter: 202 polling, Retry-After, error mapping
sdr/gate.py            deliverability gate
sdr/grounding.py       claim extraction and grounding check
sdr/drafting.py        draft, check, regenerate
sdr/tracing.py         OpenTelemetry -> JSONL (+ optional OTLP)
mock/server.py         Evaboot API mock from the documented shapes
data/                  50 SYNTHETIC labelled leads (+ the generator in scripts/)
evals/                 eval runner, checker test cases
reports/               latest eval report, drafts, HTML view, one sample trace
```
