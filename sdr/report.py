"""Eval report writers: reports/eval-report.md (committed), reports/drafts.md and
reports/index.html (drafts table + trace waterfall, opened in a browser for the demo)."""
import html
import json
from pathlib import Path

from sdr.tracing import load_spans


def summary_text(m: dict) -> str:
    g, c, gate = m["grounding"], m["cost"], m["gate"]
    lines = [
        f"leads {m['leads']}  cleared {g['drafted_leads']}  qualified {g['qualified_leads']}",
        f"gate matched labels {gate['matched_labels']}/{m['leads']}  drafts to non-safe {len(gate['drafts_to_non_safe'])}",
        f"claims grounded (final) {g['claims_supported_final']}/{g['claims_final']}  "
        f"first-pass drafts grounded {g['first_pass_grounded_drafts']}/{g['drafted_leads']}",
        f"credits {c['credits_spent']} (${c['evaboot_usd']})  tokens {c['prompt_tokens']}+{c['completion_tokens']}  "
        f"per qualified lead: {c['credits_per_qualified_lead']} credits, {c['tokens_per_qualified_lead']} tokens, "
        f"${c['usd_per_qualified_lead']}",
        "PASS" if not m["failures"] else "FAIL: " + "; ".join(m["failures"]),
    ]
    return "\n".join(lines)


def _rate(a, b) -> str:
    return f"{a}/{b} ({a / b:.1%})" if b else "n/a"


def eval_markdown(m: dict) -> str:
    g, c, lat, gate = m["grounding"], m["cost"], m["latency"], m["gate"]
    dec = "\n".join(f"| {k} | {v} |" for k, v in sorted(m["decisions"].items()))
    steps = ", ".join(f"{k} {v}" for k, v in c["credits_by_step"].items())
    ex = "\n".join(f"| {e['lead']} | {e['attempt']} | {e['kind']} | {html.escape(e['text'])} |"
                   for e in g["unsupported_examples"][:15]) or "| - | - | - | none |"
    return f"""# Eval report

Run `{m['run_id']}`, Evaboot mode `{m['evaboot_mode']}`, model `{c['llm_model']}`, prompt `{m['prompt_hash']}`.
Lead set: data/leads.synthetic.jsonl (SYNTHETIC, made-up people and `.example` companies).

**Result: {"PASS" if not m["failures"] else "FAIL"}**{"" if not m["failures"] else chr(10) + chr(10).join("- " + f for f in m["failures"])}

## Deliverability gate

| decision:reason | leads |
|---|---|
{dec}

- Gate decisions matching the labels: {_rate(gate['matched_labels'], m['leads'])}
- Drafts in the outbox for a non-safe address: {len(gate['drafts_to_non_safe'])}
- Drafts in the outbox: {m['outbox']['drafts']}; with an ungrounded claim when re-checked from the outbox text: {len(m['outbox']['ungrounded'])}

## Grounding

- Leads cleared for drafting: {g['drafted_leads']}; qualified (grounded draft in the outbox): {g['qualified_leads']}
- Claims grounded in the final drafts: {_rate(g['claims_supported_final'], g['claims_final'])}
- Claims grounded on the first attempt: {_rate(g['claims_supported_first_pass'], g['claims_first_pass'])}
- Drafts fully grounded on the first attempt: {_rate(g['first_pass_grounded_drafts'], g['drafted_leads'])} (CI floor {m['min_first_pass']:.0%})
- Draft attempts in total: {g['attempts_total']}; leads held for review (no grounded draft after {m.get('max_attempts', 3)} attempts, not sent): {len(g['ungrounded_after_retries'])} (CI max {m['max_held']})
- Drafts that use at least one lead fact beyond the name: {g['personalized_drafts']}/{g['qualified_leads']}

Unsupported facts the checker caught (first 15, across all attempts):

| lead | attempt | kind | text |
|---|---|---|---|
{ex}

## Cost

- Evaboot credits spent: {c['credits_spent']} ({steps}), at ${c['usd_per_credit']}/credit = ${c['evaboot_usd']}
- LLM tokens (counted from the server's usage field): {c['prompt_tokens']} prompt + {c['completion_tokens']} completion, ${c['llm_usd']} at the configured price
- Per qualified lead: {c['credits_per_qualified_lead']} credits, {c['tokens_per_qualified_lead']} tokens, ${c['usd_per_qualified_lead']}

## Latency

- API steps (export, finder, verifier, gate): {lat['api_seconds']} s against the mock, {lat['mcp_tool_calls']} MCP tool calls, {lat['polls']} polls
- Drafting: {lat['draft_seconds']} s total; per lead p50 {lat['draft_p50_s']} s, p95 {lat['draft_p95_s']} s
"""


def drafts_markdown(result, labels: dict) -> str:
    out = ["# Drafts\n", "Every lead the gate cleared, with the final draft and its grounding score.\n"]
    for l in result.leads:
        if not l.draft:
            continue
        g = l.draft["attempts"][-1]["grounding"] if l.draft["attempts"] else {"n_supported": 0, "n_claims": 0}
        out.append(f"## {labels[l.key]['lead_id']} · {l.record['Full Name']}, {l.record['Current Job']} at "
                   f"{l.record['Company Name']}\n")
        out.append(f"To `{l.email}` ({l.verify_validity}) · {l.draft['status']} · claims {g['n_supported']}/{g['n_claims']}"
                   f" · attempts {len(l.draft['attempts'])}\n")
        out.append(f"**{l.draft['subject'] or (l.draft['attempts'][-1]['subject'] if l.draft['attempts'] else '')}**\n")
        body = l.draft["body"] or (l.draft["attempts"][-1]["body"] if l.draft["attempts"] else "")
        out.append("> " + body.replace("\n", "\n> ") + "\n")
    return "\n".join(out)


def index_html(m: dict, result, labels: dict, spans: list[dict]) -> str:
    g, c = m["grounding"], m["cost"]
    rows = []
    for l in result.leads:
        d = l.draft or {}
        att = d.get("attempts") or []
        fg = att[-1]["grounding"] if att else None
        verdict = l.verify_validity or l.finder_validity or l.export_status or "-"
        claims = f"{fg['n_supported']}/{fg['n_claims']}" if fg else "-"
        subject = html.escape(d.get("subject") or (att[-1]["subject"] if att else ""))
        body = html.escape(d.get("body") or (att[-1]["body"] if att else "")).replace("\n", "<br>")
        cls = "ok" if d.get("status") == "drafted" else ("bad" if l.decision == "draft" else "muted")
        rows.append(f"<tr class='{cls}'><td>{labels[l.key]['lead_id']}</td><td>{html.escape(l.record['Full Name'])}<br>"
                    f"<small>{html.escape(l.record['Current Job'])}, {html.escape(l.record['Company Name'])}</small></td>"
                    f"<td><code>{verdict}</code></td><td>{l.decision}<br><small>{l.reason}</small></td>"
                    f"<td>{claims}</td><td>{len(att) or '-'}</td>"
                    f"<td><details><summary>{subject or '<i>no draft</i>'}</summary><p>{body}</p></details></td></tr>")

    # waterfall: root span and its non-lead children, plus each cleared lead's span with its attempts
    t0 = min(s["start_ns"] for s in spans) if spans else 0
    t1 = max(s["end_ns"] for s in spans) if spans else 1
    by_parent: dict = {}
    for s in spans:
        by_parent.setdefault(s["parent_id"], []).append(s)

    def bar(s, depth):
        left = (s["start_ns"] - t0) / (t1 - t0) * 100
        width = max((s["end_ns"] - s["start_ns"]) / (t1 - t0) * 100, 0.3)
        a = {k: v for k, v in s["attributes"].items()}
        lead = labels.get(a.get("lead.key"), {}).get("lead_id", "") if s["name"] == "lead" else ""
        label = s["name"] + (f" · {lead} · {a.get('lead.company', '')}" if lead else "")
        tip = html.escape(json.dumps(a, default=str)[:600])
        return (f"<div class='span' title='{tip}'><div class='name' style='padding-left:{depth * 14}px'>{html.escape(label)}</div>"
                f"<div class='track'><div class='bar {'err' if a.get('grounding.grounded') is False else ''}' "
                f"style='left:{left:.2f}%;width:{width:.2f}%'></div></div><div class='ms'>{s['duration_ms']:.0f} ms</div></div>")

    lines = []

    def walk(s, depth):
        if s["name"] == "lead" and s["attributes"].get("lead.decision") != "draft":
            return
        if s["name"].startswith("mcp.get_") and depth > 2:
            return    # polls: collapsed, counted in the summary
        lines.append(bar(s, depth))
        for ch in sorted(by_parent.get(s["span_id"], []), key=lambda x: x["start_ns"]):
            walk(ch, depth + 1)

    for root in [s for s in spans if s["parent_id"] is None]:
        walk(root, 0)

    tiles = [("Leads in", m["leads"]), ("Cleared by gate", g["drafted_leads"]), ("Qualified", g["qualified_leads"]),
             ("Claims grounded", f"{g['claims_supported_final']}/{g['claims_final']}"),
             ("First-pass grounded", f"{g['first_pass_grounded_drafts']}/{g['drafted_leads']}"),
             ("Drafts to catch-all", len(m["gate"]["drafts_to_non_safe"])),
             ("Credits / qualified lead", c["credits_per_qualified_lead"]),
             ("Tokens / qualified lead", c["tokens_per_qualified_lead"])]
    tiles_html = "".join(f"<div class='tile'><div class='v'>{v}</div><div class='k'>{k}</div></div>" for k, v in tiles)
    verdict = "PASS" if not m["failures"] else "FAIL: " + html.escape("; ".join(m["failures"]))
    return f"""<!DOCTYPE html><html><head><meta charset='utf-8'><title>evaboot-sdr-agent · run {m['run_id']}</title>
<style>
body{{font:14px/1.45 -apple-system,system-ui,sans-serif;margin:24px;color:#1d1d1f;background:#fafafa}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:16px;margin:28px 0 8px}} small{{color:#666}}
.meta{{color:#666;margin-bottom:16px}} .verdict{{font-weight:600;padding:6px 10px;border-radius:6px;display:inline-block;
background:{'#e6f4ea' if not m['failures'] else '#fde7e7'};color:{'#1e6b34' if not m['failures'] else '#a11'}}}
.tiles{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:16px 0}}
.tile{{background:#fff;border:1px solid #e3e3e3;border-radius:8px;padding:10px 12px}} .tile .v{{font-size:22px;font-weight:600}}
.tile .k{{color:#666;font-size:12px}}
table{{border-collapse:collapse;width:100%;background:#fff}} td,th{{border-bottom:1px solid #eee;padding:6px 8px;vertical-align:top;text-align:left}}
tr.muted td{{color:#888}} tr.bad td{{background:#fff4f4}} details p{{max-width:640px;margin:6px 0}}
.span{{display:grid;grid-template-columns:300px 1fr 80px;align-items:center;font-size:12px;height:20px}}
.track{{position:relative;height:10px;background:#f0f0f0;border-radius:3px}} .bar{{position:absolute;top:0;height:10px;background:#4a7bd0;border-radius:3px}}
.bar.err{{background:#d05a4a}} .ms{{text-align:right;color:#666}} .name{{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
</style></head><body>
<h1>evaboot-sdr-agent · eval run</h1>
<div class='meta'>run {m['run_id']} · Evaboot mode <b>{m['evaboot_mode']}</b> · model {html.escape(c['llm_model'])} · prompt {m['prompt_hash']}
 · leads are SYNTHETIC</div>
<div class='verdict'>{verdict}</div>
<div class='tiles'>{tiles_html}</div>
<h2>Drafts</h2>
<table><tr><th>lead</th><th>who</th><th>email verdict</th><th>gate</th><th>claims grounded</th><th>attempts</th><th>draft</th></tr>
{''.join(rows)}</table>
<h2>Trace</h2>
<p><small>OpenTelemetry spans from reports/runs/{m['run_id']}/traces.jsonl (a copy is committed as reports/sample-trace.jsonl). Hover a row for its attributes. Red = an attempt the grounding check rejected. Poll calls are collapsed.</small></p>
{''.join(lines)}
</body></html>"""


def write_all(m: dict, result, labels: dict, trace_file: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "eval-report.md").write_text(eval_markdown(m))
    (out / "drafts.md").write_text(drafts_markdown(result, labels))
    (out / "index.html").write_text(index_html(m, result, labels, load_spans(trace_file)))
