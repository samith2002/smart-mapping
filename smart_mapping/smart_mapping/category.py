"""Step 2 — pin the top-level RTX Category.

Rule-based first cut. Categories in RTX (canonical, as of the 2026-06 hierarchy):
    Pest, Termite, Home & Bldg Services

The hierarchy collapsed from 6 categories to 3: 'Lawn', 'Hygiene & Odor' and
'Other' were folded into Pest, and 'Bird & Bat' + 'Exclusion/Wildlife' moved
from Pest to Home & Bldg Services. The cue lists below are derived from the new
catalog (which category each keyword's codes actually land in), not from the old
labels — e.g. lawn/turf/hygiene keywords now cue Pest, while bird/bat/wildlife
now cue Home & Bldg Services.

Reminder on what this step IS: the pinned category is a soft +0.20 retrieval
bonus and a prompt hint, NOT a filter — retrieval ranks the whole catalog and
the LLM chooses. With only 3 categories (Pest alone is 63% of the catalog) the
bonus is weak for Pest rows and still useful for Termite / Home & Bldg.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .normalize import NormalizedInput


CATEGORIES = ("Pest", "Termite", "Home & Bldg Services")


# Keyword cues per category, derived from the new catalog's keyword→category
# split. Order = priority on ties (Termite > Home & Bldg > Pest): a row naming
# both "termite" and a pest term is Termite; "exclusion"/"bird" beats a pest term.
_CATEGORY_CUES: list[tuple[str, list[str]]] = [
    # Termite — checked first so "termite" is never misread as Pest.
    ("Termite", [
        "termite", "subterranean", "drywood", "sentricon", "formosan",
        "wood destroying", "wdo", "borate",
    ]),
    # Home & Bldg Services — structural work PLUS wildlife/bird/bat, which moved
    # here from Pest. ("moisture"/"crawl"/"vapor barrier" are H&B, not Termite.)
    ("Home & Bldg Services", [
        "insulation", "tap pro", "tap insulation", "tap installation",
        "crawl", "moisture", "vapor barrier", "attic", "weather strip",
        "exclusion", "bird", "bat", "wildlife",
    ]),
    # Pest — the catch-all, and now also absorbs lawn/turf (Lawn & Irrigation)
    # and hygiene/odor (Hygiene & Odor), which are Pest product groups now.
    ("Pest", [
        "pest", "general pest", "gpc", "bed bug", "bedbug", "bb",
        "mosquito", "tick", "fly", "ant", "roach", "cockroach",
        "spider", "wasp", "stinging", "rodent", "rat", "mouse",
        "stored product", "spp", "fumigation", "fogging", "ulv",
        "adulticide", "larvicide", "trap", "bait", "ilt", "pheromone",
        # lawn / turf — Lawn & Irrigation now sits under Pest
        "lawn", "turf", "weed", "fertiliz", "aeration", "seed", "grub",
        "tree", "shrub", "ornamental", "irrigation",
        # hygiene / odor — Hygiene & Odor now sits under Pest
        "hygiene", "odor", "deodor", "drain", "air hygiene", "restroom",
        "soap", "sanitiz", "disinfect",
    ]),
]


# Match cues with a LEADING word boundary (\bcue), not a bare substring. A bare
# `cue in text` fired "bat" inside "mosquito aBATement" — and once "bat" moved to
# Home & Bldg, abatement rows got a wrong H&B prior + boost. Leading-\b keeps the
# prefix cues that need it (\bfertiliz -> "fertilizer", \bdisinfect ->
# "disinfectant"). Short animal/abbreviation cues get a TRAILING \b too, because
# they collide with the START of common words (bat->"battery", rat->"rate") where
# leading-\b alone doesn't help. Compiled once at import.
_EXACT_CUES = {"bat", "rat", "bb", "wdo", "spp", "ilt", "ulv", "pc"}


def _cue_pattern(cue: str) -> re.Pattern:
    c = cue.strip()
    tail = r"\b" if c in _EXACT_CUES else ""
    return re.compile(r"\b" + re.escape(c) + tail)


_CATEGORY_PATTERNS: list[tuple[str, list[tuple[str, re.Pattern]]]] = [
    (cat, [(c, _cue_pattern(c)) for c in cues]) for cat, cues in _CATEGORY_CUES
]
_CATEGORY_ORDER = [cat for cat, _ in _CATEGORY_CUES]


@dataclass
class CategoryPick:
    category: str
    confidence: float  # 0..1
    rationale: str


def pin_category(norm: NormalizedInput) -> CategoryPick:
    text = norm.normalized_text + " " + (norm.source_code or "").lower()

    matches: list[tuple[str, list[str]]] = []
    for cat, pats in _CATEGORY_PATTERNS:
        hits = [c for c, pat in pats if pat.search(text)]
        if hits:
            matches.append((cat, hits))

    if not matches:
        # Pure accounting/financial rows usually have no service cue. The old
        # 'Other' category is gone — Accounting Adjustments is a Pest product
        # group now — so these pin to Pest, just with a distinct rationale and
        # higher confidence than a blind default.
        money_cues = ("nsf", "non sufficient funds", "adjustment", "refund",
                       "finance charge", "discount", "fee", "credit", "transfer")
        if any(m in text for m in money_cues):
            return CategoryPick("Pest", 0.70,
                                "No service cues; financial/accounting language "
                                "(Accounting Adjustments is under Pest)")
        return CategoryPick("Pest", 0.30,
                            "No category cues matched; defaulting to Pest (largest category)")

    # If only one category matched, take it
    if len(matches) == 1:
        cat, hits = matches[0]
        return CategoryPick(cat, 0.95, f"Single category cue match: {hits}")

    # Multiple matched. Prefer the most specific by cue count, with priority
    # tiebreaker = the order in _CATEGORY_CUES (Termite/Lawn/Hygiene over Pest).
    matches.sort(key=lambda m: (-len(m[1]), _CATEGORY_ORDER.index(m[0])))
    cat, hits = matches[0]
    others = [m[0] for m in matches[1:]]
    return CategoryPick(cat, 0.80,
                        f"Picked {cat} from cues {hits}; also matched: {others}")


if __name__ == "__main__":
    from .normalize import normalize

    samples = [
        ("greg", "MSQ-2", "Vehicle Mounted Adulticide Application", None),
        ("greg", "INM-2", "Initial Vehicle Mounted Adulticide Application", None),
        ("greg", "NSF1", "Bank Charges for NSF Check - First Run", None),
        ("greg", "CLEAN", "Clean Out", None),
        ("assured", "BBCRYO", "Cryo BB Treatment", "SPECIAL SERVICE - BED BUGS"),
        ("assured", "ANRENEWLIQUID", "Liquid Termite Renewal", None),
        ("assured", "TAPINSUL", "TAP Insulation Install", None),
        ("greg", "ADJC", "ADJUSTMENT/CONVERSION", None),
    ]
    for standalone, code, desc, klass in samples:
        n = normalize(standalone=standalone, source_code=code,
                      source_description=desc, source_class=klass)
        cp = pin_category(n)
        print(f"{code:18s} {desc:50s} → {cp.category:20s} ({cp.confidence:.2f}) {cp.rationale}")
