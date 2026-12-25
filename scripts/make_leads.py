"""Generate the SYNTHETIC labeled lead set (data/leads.synthetic.jsonl and .csv).

Every person and company here is made up. Companies use the reserved `.example` TLD so no
address can belong to anyone. Rerun with the same seed to get the same file.

Each line has three parts:
  record: what an Evaboot Sales Navigator export returns for the lead (column names: see README)
  world:  what the mock email finder / verifier will say about this person (the "truth" the
          mock replays; a real account would answer this instead)
  label:  what a human reviewer expects the agent to do (draft or refuse, and why)
"""
import csv
import json
import random
from pathlib import Path

SEED = 42
OUT = Path(__file__).resolve().parent.parent / "data"

FIRST = ["Priya", "Marcus", "Elena", "Tomasz", "Aisha", "Jonah", "Mei", "Rafael", "Ingrid", "Kofi",
         "Sofia", "Dev", "Hannah", "Luca", "Noor", "Owen", "Yuki", "Camila", "Arjun", "Freya",
         "Mateo", "Zara", "Felix", "Leila", "Ravi", "Greta", "Samir", "Chloe", "Bram", "Imani",
         "Viktor", "Ana", "Theo", "Rhea", "Diego", "Maja", "Kenji", "Isla", "Omar", "Nadia",
         "Pablo", "Esme", "Hugo", "Tara", "Niko", "Lina", "Caleb", "Selin", "Ezra", "Mira"]
LAST = ["Okafor", "Lindqvist", "Moreau", "Nowak", "Haddad", "Brennan", "Tanaka", "Silva", "Berg",
        "Mensah", "Romano", "Kapoor", "Fischer", "Ricci", "Rahman", "Gallagher", "Sato", "Reyes",
        "Iyer", "Holm", "Castro", "Abbasi", "Weber", "Farah", "Menon", "Vogel", "Aziz", "Dubois",
        "Jansen", "Mwangi", "Petrov", "Costa", "Laurent", "Desai", "Ortiz", "Kowalska", "Mori",
        "Fraser", "Saleh", "Ivanova", "Navarro", "Hart", "Leclerc", "Bose", "Virtanen", "Novak",
        "Pierce", "Demir", "Stone", "Rao"]
COMPANY_A = ["Quillmark", "Brightfold", "Larchway", "Tidewell", "Corvane", "Pellucid", "Marrowind",
             "Stonebay", "Fenwick Row", "Halcyra", "Orchardine", "Veldtline", "Kestrelyn", "Duskmere",
             "Aurelith", "Copperleaf", "Glimmerfen", "Northrill", "Saltmarsh", "Wrenhollow"]
COMPANY_B = ["Freight", "Analytics", "Health", "Payroll", "Robotics", "Logistics", "Labs", "Software",
             "Security", "Energy"]
INDUSTRY = {"Freight": "Transportation, Logistics, Supply Chain and Storage",
            "Logistics": "Transportation, Logistics, Supply Chain and Storage",
            "Analytics": "Software Development", "Software": "Software Development",
            "Labs": "Biotechnology Research", "Health": "Hospitals and Health Care",
            "Payroll": "Human Resources Services", "Robotics": "Industrial Machinery Manufacturing",
            "Security": "Computer and Network Security", "Energy": "Renewable Energy"}
TITLES = ["VP of Sales", "Head of Revenue Operations", "Sales Director", "Head of Growth",
          "Chief Revenue Officer", "Director of Business Development", "Head of Sales Development",
          "VP Marketing", "Founder & CEO", "RevOps Manager"]
HEADCOUNT = ["11-50", "51-200", "201-500", "501-1000", "1001-5000"]
CITIES = ["Berlin, Germany", "Austin, Texas, United States", "Lyon, France", "Toronto, Ontario, Canada",
          "Amsterdam, Netherlands", "Bengaluru, Karnataka, India", "Manchester, England, United Kingdom",
          "Lisbon, Portugal", "Warsaw, Poland", "Denver, Colorado, United States"]
POSTS = ["cleaning up CRM data before a territory planning cycle",
         "why their SDR team stopped buying static lead lists",
         "lessons from moving outbound from 3 tools to 1",
         "how they measure reply rate by persona",
         "hiring their first RevOps analyst"]

# 50 leads: (extraction email status, finder result, verifier verdict at send time, expected gate)
# finder result: "skip" = extraction already had an email; "found" / "not_found" otherwise.
PLAN = (
    [("safe", "skip", "safe", "draft")] * 26 +                  # clean, deliverable
    [("", "found", "safe", "draft")] * 4 +                      # email found by the finder, safe
    [("safe", "skip", "riskier", "refuse:catch_all")] * 2 +     # stale: export said safe, recheck says catch-all
    [("riskier", "skip", None, "refuse:catch_all")] * 4 +       # catch-all at export time
    [("", "found_riskier", None, "refuse:catch_all")] * 2 +     # finder returns a catch-all address
    [("invalid", "skip", None, "refuse:invalid")] * 3 +
    [("safe", "skip", "invalid", "refuse:invalid")] * 1 +       # mailbox gone since export
    [("suspect", "skip", None, "refuse:suspect")] * 3 +
    [("safe", "skip", "unable_to_check", "refuse:unverified")] * 1 +
    [("", "not_found", None, "refuse:no_email")] * 4
)
assert len(PLAN) == 50, len(PLAN)


def main() -> None:
    rng = random.Random(SEED)
    plan = PLAN[:]
    rng.shuffle(plan)
    firsts, lasts = FIRST[:], LAST[:]
    rng.shuffle(firsts)
    rng.shuffle(lasts)
    rows = []
    for i, (export_status, finder, verdict, gate) in enumerate(plan):
        first, last = firsts[i], lasts[i]
        a, b = COMPANY_A[i % len(COMPANY_A)], COMPANY_B[(i * 7) % len(COMPANY_B)]
        company = f"{a} {b}"
        domain = f"{a.lower().replace(' ', '')}{b.lower()}.example"
        months = rng.choice([2, 3, 5, 8, 14, 19, 26, 31, 40, 55])
        changed = months <= 3
        prev = f"{rng.choice(COMPANY_A)} {rng.choice(COMPANY_B)}" if changed or rng.random() < 0.4 else ""
        if prev == company:
            prev = ""
        growth = rng.choice(["", "", "+12%", "+27%", "-4%", "+8%"])
        post = rng.choice(POSTS) if rng.random() < 0.3 else ""
        email = f"{first.lower()}.{last.lower()}@{domain}"
        record = {
            "First Name": first,
            "Last Name": last,
            "Full Name": f"{first} {last}",
            "Current Job": rng.choice(TITLES),
            "Company Name": company,
            "Company Domain": domain,
            "Company Industry": INDUSTRY[b],
            "Company Headcount": rng.choice(HEADCOUNT),
            "Company Headcount Growth (1y)": growth,
            "Location": rng.choice(CITIES),
            "Months in Current Position": months,
            "Changed Jobs (90d)": "Yes" if changed else "No",
            "Previous Company": prev,
            "Recent LinkedIn Post": post,
            "LinkedIn URL": f"https://www.linkedin.com/in/syn-{first.lower()}-{last.lower()}-{i:02d}",
            "Email": email if export_status else "",
            "Email Status": export_status,
        }
        world = {
            "finder_email": email if finder.startswith("found") else None,
            "finder_validity": ("riskier" if finder == "found_riskier" else "safe") if finder.startswith("found") else None,
            # verdict the verifier returns at send time (None = not re-verified in the expected flow)
            "verify_validity": verdict or export_status or ("riskier" if finder == "found_riskier" else None),
        }
        decision, _, reason = gate.partition(":")
        rows.append({"lead_id": f"syn-{i + 1:03d}", "synthetic": True, "record": record, "world": world,
                     "label": {"gate": decision, "reason": reason or "deliverable"}})

    OUT.mkdir(exist_ok=True)
    with open(OUT / "leads.synthetic.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    with open(OUT / "leads.synthetic.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]["record"].keys()))
        w.writeheader()
        for r in rows:
            w.writerow(r["record"])
    counts: dict[str, int] = {}
    for r in rows:
        key = f"{r['label']['gate']}:{r['label']['reason']}"
        counts[key] = counts.get(key, 0) + 1
    print(json.dumps(counts, indent=1))


if __name__ == "__main__":
    main()
