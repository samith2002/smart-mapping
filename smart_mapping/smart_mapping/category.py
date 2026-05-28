"""Step 2 — pin the top-level RTX Category.

Rule-based first cut. Categories in RTX (canonical):
    Pest, Termite, Lawn, Home & Bldg Services, Hygiene & Odor, Other

Note: Bed Bug, Mosquito, Bird, Fly, Rodent, etc. are *Product Groups*
under Pest — they don't have their own top-level Category.
"""

from __future__ import annotations

from dataclasses import dataclass

from .normalize import NormalizedInput


CATEGORIES = ("Pest", "Termite", "Lawn", "Home & Bldg Services", "Hygiene & Odor", "Other")


# Keyword cues per category. First match wins (order matters for overlap cases).
_CATEGORY_CUES: list[tuple[str, list[str]]] = [
    # Termite first — "termite" must not be misread as Pest
    ("Termite", [
        "termite", "subterranean", "drywood", "sentricon", "formosan",
        "wood destroying", "wdo", "borate",
    ]),
    # Lawn — turf and outdoor
    ("Lawn", [
        "lawn", "turf", "weed", "fertiliz", "aeration", "seed", "grub",
        "mosquito free yard",  # edge case where lawn-style program named mosquito
        "tree", "shrub", "ornamental",
    ]),
    # Hygiene & Odor
    ("Hygiene & Odor", [
        "hygiene", "odor", "deodor", "drain", "air hygiene", "restroom",
        "soap", "sanitiz", "disinfect",
    ]),
    # Home & Bldg Services
    ("Home & Bldg Services", [
        "insulation", "tap pro", "tap insulation", "tap installation",
        "crawl", "moisture", "vapor barrier",
        "exclusion", "attic", "weather strip", "construction", "irrigation",
    ]),
    # Pest catches most fall-through pest content
    ("Pest", [
        "pest", "general pest", "gpc", "bed bug", "bedbug", "bb ",
        "mosquito", "tick", "fly", "ant", "roach", "cockroach",
        "spider", "wasp", "stinging", "rodent", "rat", "mouse",
        "bird", "bat", "wildlife", "stored product", "spp",
        "fumigation", "fogging", "ulv", "adulticide", "larvicide",
        "trap", "bait", "ilt", "pheromone",
    ]),
]


@dataclass
class CategoryPick:
    category: str
    confidence: float  # 0..1
    rationale: str


def pin_category(norm: NormalizedInput) -> CategoryPick:
    text = norm.normalized_text + " " + (norm.source_code or "").lower()

    matches: list[tuple[str, list[str]]] = []
    for cat, cues in _CATEGORY_CUES:
        hits = [c for c in cues if c in text]
        if hits:
            matches.append((cat, hits))

    if not matches:
        # Pure accounting/financial rows usually have no service cue
        money_cues = ("nsf", "non sufficient funds", "adjustment", "refund",
                       "finance charge", "discount", "fee", "credit", "transfer")
        if any(m in text for m in money_cues):
            return CategoryPick("Other", 0.70,
                                "No service cues; financial/accounting language → Other")
        return CategoryPick("Pest", 0.30,
                            "No category cues matched; defaulting to Pest (largest catalog)")

    # If only one category matched, take it
    if len(matches) == 1:
        cat, hits = matches[0]
        return CategoryPick(cat, 0.95, f"Single category cue match: {hits}")

    # Multiple matched. Prefer the most specific by cue count, with priority
    # tiebreaker = the order in _CATEGORY_CUES (Termite/Lawn/Hygiene over Pest).
    matches.sort(key=lambda m: (-len(m[1]), [c[0] for c in _CATEGORY_CUES].index(m[0])))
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
