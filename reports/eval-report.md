# Eval report

Run `20261225T173754Z-61d3`, Evaboot mode `mock`, model `mlx-community/Qwen2.5-7B-Instruct-4bit`, prompt `87836ab596e8`.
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
- Drafts in the outbox: 29; with an ungrounded claim when re-checked from the outbox text: 0

## Grounding

- Leads cleared for drafting: 30; qualified (grounded draft in the outbox): 29
- Claims grounded in the final drafts: 95/96 (99.0%)
- Claims grounded on the first attempt: 88/96 (91.7%)
- Drafts fully grounded on the first attempt: 24/30 (80.0%) (CI floor 70%)
- Draft attempts in total: 38; leads held for review (no grounded draft after 3 attempts, not sent): 1 (CI max 2)
- Drafts that use at least one lead fact beyond the name: 30/29

Unsupported facts the checker caught (first 15, across all attempts):

| lead | attempt | kind | text |
|---|---|---|---|
| syn-003 | 1 | growth | grow |
| syn-027 | 1 | performance | revenue |
| syn-027 | 1 | performance | revenue |
| syn-028 | 1 | performance | revenue |
| syn-038 | 1 | hiring | hiring |
| syn-038 | 1 | metric_swap | 12% in sales |
| syn-038 | 2 | hiring | hiring |
| syn-038 | 3 | hiring | hiring |
| syn-039 | 1 | hiring | hiring |
| syn-039 | 2 | growth | grow |
| syn-043 | 1 | growth | growth |
| syn-043 | 1 | growth | growth |

## Cost

- Evaboot credits spent: 89 (export 50, email_finder 6, email_verifier 33), at $0.09/credit = $8.01
- LLM tokens (counted from the server's usage field): 16299 prompt + 2863 completion, $0.0 at the configured price
- Per qualified lead: 3.069 credits, 660.8 tokens, $0.2762

## Latency

- API steps (export, finder, verifier, gate): 0.4 s against the mock, 16 MCP tool calls, 6 polls
- Drafting: 309.7 s total; per lead p50 7.61 s, p95 25.72 s
