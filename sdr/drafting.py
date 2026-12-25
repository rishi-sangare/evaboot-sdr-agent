"""Draft one first-touch email per cleared lead, check grounding, regenerate with feedback."""
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from opentelemetry.trace import Tracer

from sdr import grounding
from sdr.config import ROOT
from sdr.gate import assert_sendable

PROMPT_FILE = ROOT / "prompts" / "draft_system.txt"
SENDER_FILE = ROOT / "config" / "sender.yaml"


@dataclass
class Sender:
    name: str
    company: str
    facts: list[str]
    cta: str

    @classmethod
    def load(cls, path: Path = SENDER_FILE) -> "Sender":
        return cls(**yaml.safe_load(path.read_text()))

    @property
    def evidence(self) -> list[str]:
        return [self.name, self.company, self.cta, *self.facts]


@dataclass
class DraftOutcome:
    status: str                      # drafted | ungrounded | error
    subject: str = ""
    body: str = ""
    attempts: list[dict] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_ms: int = 0
    error: str = ""

    @property
    def first_pass_grounded(self) -> bool:
        return bool(self.attempts) and self.attempts[0]["grounding"]["grounded"]

    @property
    def final_grounding(self) -> dict | None:
        return self.attempts[-1]["grounding"] if self.attempts else None


def lead_facts(record: dict) -> str:
    return "\n".join(f"{k}: {record[k]}" for k in grounding.FACT_FIELDS if record.get(k) not in (None, ""))


class Drafter:
    def __init__(self, llm, tracer: Tracer, sender: Sender | None = None, prompt_file: Path = PROMPT_FILE,
                 max_attempts: int = 3):
        self.llm, self.tracer, self.max_attempts = llm, tracer, max_attempts
        self.sender = sender or Sender.load()
        template = prompt_file.read_text()
        self.prompt_hash = hashlib.sha256(template.encode()).hexdigest()[:12]
        self.system = template.format(sender_name=self.sender.name, sender_company=self.sender.company,
                                      cta=self.sender.cta, sender_first=self.sender.name.split()[0])

    async def draft(self, record: dict, email: str, verdict: str) -> DraftOutcome:
        assert_sendable(email, verdict)          # second lock: the gate already filtered, this one can't be skipped
        sender_block = "\n".join(f"- {f}" for f in self.sender.facts)
        messages = [{"role": "system", "content": self.system},
                    {"role": "user", "content": f"LEAD FACTS\n{lead_facts(record)}\n\nSENDER FACTS\n{sender_block}"}]
        out = DraftOutcome(status="ungrounded")
        for n in range(1, self.max_attempts + 1):
            with self.tracer.start_as_current_span("draft.attempt") as span:
                span.set_attribute("attempt", n)
                span.set_attribute("llm.model", self.llm.model)
                span.set_attribute("prompt.hash", self.prompt_hash)
                t0 = time.perf_counter()
                try:
                    # attempt 1 is greedy (repeatable); a retry at temperature 0 would repeat itself
                    res = await self.llm.complete_json(messages, temperature=0 if n == 1 else 0.6, seed=7 + n)
                except Exception as e:  # noqa: BLE001 - a model failure fails this lead, not the run
                    out.status, out.error = "error", str(e)
                    span.set_attribute("error", str(e))
                    return out
                subject, body = str(res.data.get("subject", "")).strip(), str(res.data.get("body", "")).strip()
                g = grounding.check(body, record, self.sender.evidence, [self.sender.name, self.sender.company],
                                    subject=subject)
                out.prompt_tokens += res.prompt_tokens
                out.completion_tokens += res.completion_tokens
                out.llm_ms += res.ms
                out.attempts.append({"attempt": n, "subject": subject, "body": body, "grounding": g.to_dict(),
                                     "prompt_tokens": res.prompt_tokens, "completion_tokens": res.completion_tokens,
                                     "ms": res.ms})
                span.set_attribute("llm.prompt_tokens", res.prompt_tokens)
                span.set_attribute("llm.completion_tokens", res.completion_tokens)
                span.set_attribute("llm.ms", res.ms)
                span.set_attribute("grounding.claims", g.n_claims)
                span.set_attribute("grounding.supported", g.n_supported)
                span.set_attribute("grounding.grounded", g.grounded)
                if not g.grounded:
                    span.set_attribute("grounding.unsupported", [f.text for f in g.unsupported])
                span.set_attribute("wall_ms", int((time.perf_counter() - t0) * 1000))
                if g.grounded and subject and body:
                    out.status, out.subject, out.body = "drafted", subject, body
                    return out
                messages += [{"role": "assistant", "content": json.dumps({"subject": subject, "body": body})},
                             {"role": "user", "content": "Some statements are not supported by LEAD FACTS:\n"
                                                         f"{grounding.feedback(g) or '- subject or body is empty'}\n"
                                                         "Rewrite the email without them. Reply with the JSON object only."}]
        return out
