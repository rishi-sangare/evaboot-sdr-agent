"""Grounding check: every factual claim in a draft must map to a field of the lead record (or to
the sender's own fact sheet). Deterministic, so CI gives the same verdict for the same text.

What counts as a fact in a sentence:
  - numbers (headcount ranges, percentages, tenure like "2 years")
  - capitalised names that are not sentence-initial (people, companies, places, titles)
  - claim patterns that need a specific field: a role change, company growth, a LinkedIn post,
    a previous employer. Some patterns can never be grounded from an export: funding, revenue,
    awards, "we met", "following up".
A sentence with at least one fact is a claim. A claim is grounded only if all its facts are.

In a subject line or at the start of a sentence, capitalisation means little, so there only words
that are rare in English (wordfreq) are treated as names. Known gap: an invented name made of
common words ("Blue Harbor") is missed in those two positions; mid-sentence it is caught.
"""
import re
from dataclasses import asdict, dataclass, field

from wordfreq import zipf_frequency

COMMON_ZIPF = 3.0   # roughly the 15k most common English words

FACT_FIELDS = ["First Name", "Last Name", "Full Name", "Current Job", "Company Name", "Company Domain",
               "Company Industry", "Company Headcount", "Company Headcount Growth (1y)", "Location",
               "Months in Current Position", "Changed Jobs (90d)", "Previous Company", "Recent LinkedIn Post"]

ALLOW = {"i", "i'm", "i've", "i'd", "i'll", "hi", "hello", "hey", "dear", "thanks", "thank", "best", "cheers",
         "regards", "congrats", "congratulations", "linkedin", "sales", "navigator", "crm", "sdr", "sdrs",
         "b2b", "saas", "ai", "ps", "p.s.", "monday", "tuesday", "wednesday", "thursday", "friday",
         "ok", "okay", "re", "fyi", "email", "emails"}

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10, "a": 1, "an": 1}


def _positive_growth(r: dict) -> bool:
    g = str(r.get("Company Headcount Growth (1y)") or "")
    return g.startswith("+")


# (name, pattern, supported-if, field). supported-if None means no export field can support it.
TRIGGERS = [
    ("role_change", r"\b(new (role|position|job|seat|gig)|recently (joined|started|moved|took)|just (joined|started|moved|took)"
                    r"|congrat\w*|promot\w+|stepped (into|up)|took over|step(ping)? into|settl(e|ed|ing) in)\b",
     lambda r: r.get("Changed Jobs (90d)") == "Yes", "Changed Jobs (90d)"),
    ("growth", r"\b(grow\w*|growth|expan\w*|scaling up)\b",
     _positive_growth, "Company Headcount Growth (1y)"),
    # headcount growth is not hiring: no export field says a company is hiring
    ("hiring", r"\b(hiring|hired|recruiting|open roles?)\b", None, None),
    ("social", r"\b(your (recent )?(post|article|talk|podcast|webinar|comment|thread)|you (wrote|posted|shared|mentioned|said)"
               r"|saw (you|your))\b",
     lambda r: bool(r.get("Recent LinkedIn Post")), "Recent LinkedIn Post"),
    ("previous_company", r"\b(previously|before joining|your time at|formerly|prior to joining)\b",
     lambda r: bool(r.get("Previous Company")), "Previous Company"),
    # the only growth number an export has is headcount growth; pinning it on sales is a wrong claim
    ("metric_swap", r"\b\d+(\.\d+)?\s?%\s+(\w+\s+){0,2}(in|of)\s+(sales|revenue|arr|bookings|pipeline|customers|users)\b"
                    r"|\b(sales|revenue|pipeline|bookings|arr) (growth|grew|up|increase\w*)\b", None, None),
    ("funding", r"\b(rais(e|ed|ing) (a |your |their )?(round|series|seed|capital|money)|funding|funded|series [a-e]\b|investors?"
                r"|valuation|ipo|acquisition|acquired)\b", None, None),
    ("relationship", r"\b(we met|met at|mutual (friend|connection)s?|our (last )?(chat|call|conversation)|as promised"
                     r"|following up|circling back|last time we)\b", None, None),
    ("performance", r"\b(revenue(?! (operations|officer|ops|team|org|leader))|arr|profit\w*|award\w*|ranked|fastest[- ]growing|doubl\w+|tripl\w+|market leader|record (year|quarter)"
                    r"|(customers|clients) (like|such as|including))\b", None, None),
]

CTA_NUMBER = re.compile(r"^\s*[- ]?(min|mins|minute|minutes)\b", re.I)
TENURE = re.compile(r"^\s*(\+\s*)?(year|years|yr|yrs|month|months)\b", re.I)
NUMBER = re.compile(r"(?<![\w.])\$?\d+(?:[.,]\d+)?(?:\s?[-–]\s?\d+)?\s?%?\+?")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9&'’.\-]*")


@dataclass
class Fact:
    kind: str          # number | tenure | name | entity | <trigger name>
    text: str
    supported: bool
    field: str | None = None


@dataclass
class Claim:
    sentence: str
    facts: list[Fact]

    @property
    def supported(self) -> bool:
        return all(f.supported for f in self.facts)


@dataclass
class GroundingResult:
    claims: list[Claim] = field(default_factory=list)

    @property
    def n_claims(self) -> int:
        return len(self.claims)

    @property
    def n_supported(self) -> int:
        return sum(c.supported for c in self.claims)

    @property
    def grounded(self) -> bool:
        return all(c.supported for c in self.claims)

    @property
    def unsupported(self) -> list[Fact]:
        return [f for c in self.claims for f in c.facts if not f.supported]

    @property
    def personalized(self) -> bool:
        return any(f.supported and f.kind != "name" and f.field and f.field not in ("sender",)
                   for c in self.claims for f in c.facts)

    def to_dict(self) -> dict:
        return {"grounded": self.grounded, "n_claims": self.n_claims, "n_supported": self.n_supported,
                "personalized": self.personalized,
                "claims": [{"sentence": c.sentence, "supported": c.supported, "facts": [asdict(f) for f in c.facts]}
                           for c in self.claims]}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("’", "'").lower()).strip()


def _num(s: str) -> str:
    return re.sub(r"[\s$,+]", "", s).replace("–", "-")


class Evidence:
    def __init__(self, record: dict, sender_facts: list[str]):
        self.record = record
        self.fields = {k: _norm(str(record.get(k) or "")) for k in FACT_FIELDS if record.get(k) not in (None, "")}
        self.fields["sender"] = _norm(" ".join(sender_facts))
        self.words = {k: set(re.findall(r"[a-z0-9&]+", v)) for k, v in self.fields.items()}

    def locate(self, text: str) -> str | None:
        t = _norm(text)
        for k, v in self.fields.items():
            if t and t in v:
                return k
        return None

    def locate_words(self, words: list[str]) -> str | None:
        ws = [w for w in (re.sub(r"[^a-z0-9&]", "", _norm(w)) for w in words) if w]
        for k, v in self.words.items():
            # allow a plural ("Chief Revenue Officers" for "Chief Revenue Officer")
            if ws and all(w in v or (w.endswith("s") and w[:-1] in v) for w in ws):
                return k
        return None

    def locate_number(self, text: str) -> str | None:
        n = _num(text)
        for k, v in self.fields.items():
            if n and n in _num(v):
                return k
        return None


def _split_sentences(text: str) -> list[str]:
    parts = []
    for line in text.splitlines():
        line = line.strip()
        if line:
            parts.extend(s for s in re.split(r"(?<=[.!?])\s+", line) if s.strip())
    return parts


def _tenure_ok(value: int, unit: str, months: int | None) -> bool:
    if months is None:
        return False
    if unit.startswith(("year", "yr")):
        return abs(months / 12 - value) < 1
    return abs(months - value) <= 1


COMPANY_SUFFIX = {"labs", "inc", "software", "health", "freight", "energy", "security", "analytics", "robotics",
                  "logistics", "payroll", "group", "systems", "capital", "partners", "technologies", "tech", "ai",
                  "corp", "co", "ltd", "gmbh", "solutions", "digital", "data", "cloud", "networks", "bio", "media"}


def _common(word: str) -> bool:
    w = word.lower()
    stems = {w, w.rstrip("s"), w[:-3] if w.endswith("ing") else w, w[:-3] + "e" if w.endswith("ing") else w,
             w[:-2] if w.endswith("ed") else w}
    return max(zipf_frequency(x, "en") for x in stems if x) >= COMMON_ZIPF


def _key(t: str) -> str:
    return t.lower().replace("’", "'")


def check(body: str, record: dict, sender_facts: list[str], sender_names: list[str],
          subject: str = "") -> GroundingResult:
    ev = Evidence(record, sender_facts)
    allow = ALLOW | {w.lower() for n in sender_names for w in n.split()}
    try:
        months = int(record.get("Months in Current Position"))
    except (TypeError, ValueError):
        months = None
    first, full = _norm(record.get("First Name", "")), _norm(record.get("Full Name", ""))
    result = GroundingResult()

    sentences = [(x, True) for x in _split_sentences(subject)] + [(x, False) for x in _split_sentences(body)]
    for sentence, in_subject in sentences:
        facts: list[Fact] = []
        low = sentence.lower()

        # numbers and tenure
        for m in NUMBER.finditer(sentence):
            tail = sentence[m.end():]
            raw = m.group(0).strip()
            if CTA_NUMBER.match(tail):
                continue
            t = TENURE.match(tail)
            if t:
                unit = t.group(2).lower()
                val = int(re.sub(r"\D.*", "", raw.lstrip("$")) or 0)
                facts.append(Fact("tenure", f"{raw} {unit}", _tenure_ok(val, unit, months), "Months in Current Position"))
                continue
            f = ev.locate_number(raw)
            facts.append(Fact("number", raw, f is not None, f))
        for m in re.finditer(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|a|an)\s+(years?|months?)\b", low):
            if m.group(1) in ("a", "an") and not re.search(r"\b(over|about|almost|nearly|just over|more than) (a|an) (year|month)", low):
                continue
            val, unit = NUM_WORDS[m.group(1)], m.group(2)
            facts.append(Fact("tenure", m.group(0), _tenure_ok(val, unit, months), "Months in Current Position"))

        # capitalised names
        words = [w.group(0) for w in WORD.finditer(sentence)]
        runs: list[list[tuple[str, int]]] = []
        for i, w in enumerate(words):
            if w[0].isupper():
                joined = runs and runs[-1][-1][1] == i - 1 and not re.search(r"['’]s$", runs[-1][-1][0])
                if joined:
                    runs[-1].append((w, i))
                else:
                    runs.append([(w, i)])
        for run in runs:
            toks = [re.sub(r"['’]s$|[.\-]+$", "", w) for w, _ in run]
            toks = [t for t in toks if t and _key(t) not in allow]
            if not toks:
                continue
            if in_subject or run[0][1] == 0:
                # Title Case subjects and sentence starts capitalise ordinary words, so there
                # only rare words ("Quillmark") count as names, unless the whole run is a record value
                if not (ev.locate(" ".join(toks)) or ev.locate_words(toks)):
                    # keep from the first rare word on: "Cleaner Lists For Quillmark Labs" -> "Quillmark Labs"
                    rare = [i for i, t in enumerate(toks) if not _common(t)]
                    if not rare:
                        toks = []
                    else:
                        # a rare word plus company suffixes is a company name; check it whole.
                        # otherwise only the rare words are names ("RevOps Growth Opportunity" -> "RevOps")
                        tail = toks[rare[0]:]
                        if all(t.lower() in COMPANY_SUFFIX or not _common(t) for t in tail):
                            toks = tail
                        else:
                            toks = [t for t in tail if not _common(t)]
                if not toks:
                    continue
            phrase = " ".join(toks)
            p = _norm(phrase)
            if p in (first, full) or p == _norm(record.get("Last Name", "")):
                facts.append(Fact("name", phrase, True, "Full Name"))
                continue
            f = ev.locate(phrase) or ev.locate_words(toks)
            facts.append(Fact("entity", phrase, f is not None, f))

        # claim patterns
        # mask record values first, so "Chief Revenue Officer" does not read as a revenue claim
        masked = low
        for v in sorted(ev.fields.values(), key=len, reverse=True):
            if len(v) > 3:
                masked = masked.replace(v, " _ ")
        for name, pattern, ok, fld in TRIGGERS:
            m = re.search(pattern, low if name == "metric_swap" else masked)   # the number itself is a record value
            if not m:
                continue
            if ok is None:
                facts.append(Fact(name, m.group(0), False, None))
            else:
                facts.append(Fact(name, m.group(0), bool(ok(record)), fld if ok(record) else None))

        if facts:
            # a greeting that only names the lead is checked but is not a claim about them
            if all(f.kind == "name" and f.supported for f in facts):
                continue
            result.claims.append(Claim(sentence, facts))
    return result


def feedback(result: GroundingResult) -> str:
    lines = []
    for c in result.claims:
        for f in c.facts:
            if f.supported:
                continue
            where = f'in "{c.sentence}"'
            if f.kind in ("funding", "relationship", "performance", "hiring", "metric_swap"):
                why = "the lead record and sender facts say nothing about this. Remove it."
            elif f.kind == "tenure":
                why = "does not match Months in Current Position. Use the exact field or drop it."
            elif f.kind in ("role_change", "growth", "social", "previous_company"):
                why = f"the record does not support a {f.kind.replace('_', ' ')} claim. Remove it."
            else:
                why = "not found in LEAD FACTS or SENDER FACTS. Use only listed values."
            lines.append(f'- "{f.text}" {where}: {why}')
    return "\n".join(lines)
