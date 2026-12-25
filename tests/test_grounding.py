import json
from pathlib import Path

import pytest

from sdr import grounding
from sdr.drafting import Sender

ROOT = Path(__file__).resolve().parent.parent
LEADS = {json.loads(l)["lead_id"]: json.loads(l)["record"] for l in (ROOT / "data/leads.synthetic.jsonl").read_text().splitlines()}
CASES = [json.loads(l) for l in (ROOT / "evals/checker_cases.jsonl").read_text().splitlines() if l.strip()]
SENDER = Sender.load()


def run(case):
    return grounding.check(case["body"], LEADS[case["lead"]], SENDER.evidence, [SENDER.name, SENDER.company],
                           subject=case.get("subject", ""))


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_checker_labeled_cases(case):
    g = run(case)
    assert g.grounded == case["grounded"], json.dumps(g.to_dict(), indent=1)


def test_fact_fields_attributed():
    g = run({"lead": "syn-001", "body": "You are Chief Revenue Officer at Quillmark Freight and lead a 1001-5000 person team in Lyon."})
    fields = {f.field for c in g.claims for f in c.facts}
    assert {"Current Job", "Company Name", "Company Headcount", "Location"} <= fields


def test_feedback_names_the_bad_fact():
    g = run({"lead": "syn-001", "body": "Saw that Quillmark Freight raised a Series B last month."})
    assert "Series B" in grounding.feedback(g)
