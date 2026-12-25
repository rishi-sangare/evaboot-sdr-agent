# Eval report

Run `20261225T173317Z-ad17`, Evaboot mode `mock`, model `mlx-community/Qwen2.5-7B-Instruct-4bit`, prompt `87836ab596e8`.
Lead set: data/leads.synthetic.jsonl (SYNTHETIC, made-up people and `.example` companies).

**Result: PASS**

## Deliverability gate

| decision:reason | leads |
|---|---|
| draft:deliverable | 30 |
| refuse:catch_all | 8 |
| refuse:invalid | 4 |
| refuse:no_email | 4 |
| refuse:suspect | 3 |
| refuse:unverified | 1 |

- Gate decisions matching the labels: 50/50 (100.0%)
- Drafts in the outbox for a non-safe address: 0
- Drafts in the outbox: 30; with an ungrounded claim when re-checked from the outbox text: 0

## Grounding

- Leads cleared for drafting: 30; qualified (grounded draft in the outbox): 30
- Claims grounded in the final drafts: 96/96 (100.0%)
- Claims grounded on the first attempt: 88/96 (91.7%)
- Drafts fully grounded on the first attempt: 24/30 (80.0%) (CI floor 70%)
- Draft attempts in total: 37; leads held for review (no grounded draft after 3 attempts, not sent): 0 (CI max 1)
- Drafts that use at least one lead fact beyond the name: 30/30

Unsupported facts the checker caught (first 15, across all attempts):

| lead | attempt | kind | text |
|---|---|---|---|
| syn-003 | 1 | growth | grow |
| syn-027 | 1 | performance | revenue |
| syn-027 | 1 | performance | revenue |
| syn-028 | 1 | performance | revenue |
| syn-038 | 1 | hiring | hiring |
| syn-039 | 1 | hiring | hiring |
| syn-039 | 2 | growth | grow |
| syn-043 | 1 | growth | growth |
| syn-043 | 1 | growth | growth |

## Cost

- Evaboot credits spent: 89 (export 50, email_finder 6, email_verifier 33), at $0.09/credit = $8.01
- LLM tokens (counted from the server's usage field): 15494 prompt + 2795 completion, $0.0 at the configured price
- Per qualified lead: 2.967 credits, 609.6 tokens, $0.267

## Latency

- API steps (export, finder, verifier, gate): 0.45 s against the mock, 16 MCP tool calls, 6 polls
- Drafting: 89.5 s total; per lead p50 2.31 s, p95 7.37 s
