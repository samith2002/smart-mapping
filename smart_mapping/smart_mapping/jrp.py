"""Step 5 — apply J/R/P (Job / Recurring / Product / Discount) classification.

We combine three signals:
  1. Keyword rules from the HowTo glossary (Maintenance -> R, One Time -> J, etc.)
  2. Family override: if the chosen RTX code's class is R, trust it even when
     the description says "Application" (the MSQ-2 case).
  3. Cross-check: compare the rule-derived class with the chosen RTX code's
     class. If they conflict, lower confidence and flag.
"""

from __future__ import annotations

from dataclasses import dataclass

from .kb import RuleHit
from .normalize import NormalizedInput


# Order matters: most specific cues first.
_RECURRING_CUES = (
    "maintenance", "renewal", "recurring", "monthly", "quarterly",
    "sequential service", "ongoing", "contract",
)
_JOB_CUES = (
    "one time", "1 time", "1x", "one shot", "special", "corrective",
    "callback", "call back", "extra service", "esr", "initial", "first run",
    "cleanout", "clean out", "fumigation", "fume", "treatment",
    "inspection", "evaluation", "estimate",
)
_PRODUCT_CUES = (
    "merchandise", "product sale", "products", "monitor sale",
    "equipment sale", "supplies",
)
_DISCOUNT_CUES = (
    "discount", "coupon", "refund", "credit",
)


def _rule_class(text: str) -> tuple[str, str]:
    """Return (jrp_letter, matched_cue). Returns ('', '') if no match."""
    t = text.lower()
    for cue in _RECURRING_CUES:
        if cue in t:
            return ("R", cue)
    for cue in _PRODUCT_CUES:
        if cue in t:
            return ("P", cue)
    for cue in _DISCOUNT_CUES:
        if cue in t:
            return ("D", cue)
    for cue in _JOB_CUES:
        if cue in t:
            return ("J", cue)
    return ("", "")


def _normalize_rtx_class(rtx_class: str) -> str:
    """RTX classes look like 395R / 395J / 395P / 395D / 395F. Return single letter or ''."""
    if not rtx_class:
        return ""
    c = rtx_class.strip().upper()
    if c.endswith("R"):
        return "R"
    if c.endswith("J"):
        return "J"
    if c.endswith("P"):
        return "P"
    if c.endswith("D"):
        return "D"
    if c.endswith("F"):
        return "F"
    return ""


@dataclass
class JrpResult:
    jrp: str            # final answer: R/J/P/D/F or ''
    rule_jrp: str       # what keyword rules said
    rtx_jrp: str        # what the chosen RTX code says
    kb_jrp: str         # what the KB rule hints suggested (if any)
    matched_cue: str
    conflict: bool
    rationale: str


def _kb_suggested_jrp(rule_hits: list[RuleHit] | None) -> str:
    """If any matching KB rule suggested a J/R/P, return it (first wins)."""
    if not rule_hits:
        return ""
    for h in rule_hits:
        if h.suggested_jrp:
            return h.suggested_jrp.strip().upper()
    return ""


def classify_jrp(
    norm: NormalizedInput,
    rtx_class: str,
    rule_hits: list[RuleHit] | None = None,
) -> JrpResult:
    text = (norm.normalized_text + " " + (norm.source_class or "")).lower()
    rule_letter, cue = _rule_class(text)
    rtx_letter = _normalize_rtx_class(rtx_class)
    kb_letter = _kb_suggested_jrp(rule_hits)

    # Phase-3 rate prior: a STRONG 12-month split (or a forced "initial") is a
    # data-backed prior on the service type. Empty when the row carries no rate
    # signal, so other standalones are unaffected. (Initial is J-class.)
    rate = norm.rate
    rate_letter = ""
    if rate is not None:
        if rate.force_initial:
            rate_letter = "J"
        elif rate.is_strong:
            rate_letter = rate.lob_suffix or ""

    # A strong rate that disagrees with the chosen code's class is a genuine
    # conflict (real history vs the code we landed on) -> keep the code's class
    # but flag for review.
    if rate_letter and rtx_letter and rate_letter != rtx_letter:
        return JrpResult(
            jrp=rtx_letter, rule_jrp=rule_letter, rtx_jrp=rtx_letter,
            kb_jrp=kb_letter, matched_cue=cue, conflict=True,
            rationale=(f"12-month history implies service type {rate_letter}, but the "
                       f"chosen RTX code is {rtx_letter}-class ({rtx_class}). Using the "
                       f"code's class; flagged for review."),
        )

    # Priority: RTX class > KB suggestion > keyword rule.
    # RTX class is the canonical answer when present; KB suggestion is a
    # tenant-aware refinement; keyword rules are the last-resort heuristic.
    if rule_letter and rtx_letter and rule_letter != rtx_letter:
        return JrpResult(
            jrp=rtx_letter,
            rule_jrp=rule_letter,
            rtx_jrp=rtx_letter,
            kb_jrp=kb_letter,
            matched_cue=cue,
            conflict=True,
            rationale=(f"Rule says {rule_letter} (cue '{cue}'), but RTX class "
                       f"is {rtx_letter}. Using RTX class. Possible J/R override "
                       f"(e.g. MSQ-2 'Application' but family is Recurring)."),
        )

    final = rtx_letter or rate_letter or kb_letter or rule_letter or ""
    if final == "":
        return JrpResult("", rule_letter, rtx_letter, kb_letter, cue, False,
                         "No J/R/P signal from rules, KB, or RTX class.")

    if rtx_letter:
        rationale = f"From RTX class {rtx_class} -> {rtx_letter}"
    elif kb_letter:
        rationale = f"KB rule suggested {kb_letter}"
    else:
        rationale = f"Rule cue '{cue}' -> {rule_letter}"
    if rtx_letter and rule_letter and rtx_letter == rule_letter:
        rationale += " (rule and RTX agree)"
    return JrpResult(final, rule_letter, rtx_letter, kb_letter, cue, False, rationale)


if __name__ == "__main__":
    from .normalize import normalize

    cases = [
        # (code, desc, rtx_class, expected)
        ("MSQ-2", "Vehicle Mounted Adulticide Application", "395R", "R"),
        ("INM-2", "Initial Vehicle Mounted Adulticide", "395J", "J"),
        ("CLEAN", "Clean Out", "395J", "J"),
        ("MAINT", "Quarterly Maintenance Service", "395R", "R"),
        ("MISC", "Bug Spray Merchandise", "395P", "P"),
        ("NSF1", "Bank Charges for NSF Check", "395J", "J"),
        ("ADJ", "Account Adjustment", "395J", "J"),
        ("WAT", "Whatever", "", ""),
    ]
    for code, desc, rtx_class, exp in cases:
        n = normalize(standalone="test", source_code=code, source_description=desc)
        r = classify_jrp(n, rtx_class)
        flag = "OK" if r.jrp == exp else "!!"
        print(f"  {flag} {code:8s} {desc:42s} rule={r.rule_jrp or '-'} "
              f"kb={r.kb_jrp or '-'} rtx={r.rtx_jrp or '-'} → {r.jrp or '-'}  "
              f"{'[conflict]' if r.conflict else ''}")
