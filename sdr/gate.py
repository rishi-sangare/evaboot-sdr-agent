"""Deliverability gate. Plain code, not a prompt: no model output can move a lead past it.

Evaboot verdicts (docs.evaboot.com/api/email-verifier): safe, riskier, suspect, invalid,
unable_to_check, or null. Evaboot's help center says catch-all servers show up as "riskier",
so "riskier" is treated as catch-all. Only "safe" gets a draft.
"""

SENDABLE = {"safe"}
REASONS = {"riskier": "catch_all", "suspect": "suspect", "invalid": "invalid",
           "unable_to_check": "unverified", None: "unverified", "": "unverified", "not_found": "no_email"}


class RefusedToDraft(Exception):
    """Raised if anything tries to draft for an address the gate did not clear."""


def decide(email: str | None, verdict: str | None) -> tuple[bool, str]:
    if not email:
        return False, "no_email"
    if verdict in SENDABLE:
        return True, "deliverable"
    return False, REASONS.get(verdict, "unverified")


def assert_sendable(email: str | None, verdict: str | None) -> None:
    ok, reason = decide(email, verdict)
    if not ok:
        raise RefusedToDraft(f"refusing to draft for {email or '<no email>'}: {reason}")
