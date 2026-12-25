# Demo script (90 seconds)

Record at 1440p, browser zoom at 125%. Before you hit record:
- run `uv run python -m evals.run_eval` once so `reports/index.html` is fresh
- open the README, `reports/index.html` and the PR page in three tabs

Every number below comes from the committed run (`reports/eval-report.md`) or from the PR's CI runs. Don't round them up.

---

**0:00 to 0:10, README top.**
"This is a small SDR agent built around Evaboot's flow: Sales Navigator export, then email finder, then verifier. I don't have a paid account, so the Evaboot side is a mock I wrote from your public API docs, and the 50 leads are synthetic. Switching to the real API is one env var."

**0:10 to 0:25, terminal: the eval summary lines (pre-recorded, the full run takes about 2 minutes).**
"It's an MCP client. The tools have the same names as your hosted MCP server: export, find, verify. The gate is plain code. Only `safe` gets a draft, and 20 of the 50 got refused: 8 catch-all, 4 invalid, 3 suspect, 1 unverifiable, 4 with no email. 4 of those were `safe` at export time and failed the recheck right before drafting."

**0:25 to 0:45, `reports/index.html`: tiles, then the drafts table.**
Scroll past a grey refused row, then open one green draft.
"30 leads cleared. Every claim in every email has to map to a field in that lead's record, things like title, company, headcount range, tenure, a job change. 29 drafts made it to the outbox, all grounded, none to a non-safe address. One lead kept getting an invented claim for three tries, so it's held for a human and never sent."

**0:45 to 1:00, same page, trace waterfall.** Hover the red `draft.attempt` bar under syn-003.
"Every step is an OpenTelemetry span, written to a local file with no SaaS. This red one is an attempt the checker rejected. The model wrote 'you're in a great position to grow', but this company's headcount growth is minus 4 percent. The agent quotes that back to the model, and the next attempt drops it."

**1:00 to 1:20, PR page: red check, then green check.**
"Here's the part I care about. This PR makes the prompt punchier: open with a stat about the company's momentum. CI runs the agent with a real model and goes red, because first-pass grounding falls through the floor. Locally it went from 15 of 16 drafts to 6 of 16, and tokens per qualified lead roughly tripled because of the retries. Revert it and CI is green again."

**1:20 to 1:30, README cost row.**
"Cost per qualified lead from real counts: about 3 Evaboot credits, so 28 cents at your $0.09 plan price, and about 660 tokens on a local 7B model. The write-up on retries, idempotency and credit caps is in the docs folder."

---

Checks before you post it:
- Say "mock" and "synthetic" out loud once (0:00 covers it).
- If you re-run before recording and the numbers change, read the new ones from `reports/eval-report.md`.
- Use the CI numbers shown in the PR's job summary, not the local ones, if you show that screen.
