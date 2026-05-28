"""Domain glossary seeded from the HowTo tab; extendable per-standalone."""

# Map abbreviation/short-form -> expansion. Lowercase keys, applied as
# whole-word substitution. Per-standalone overrides can be layered on top.
GLOSSARY: dict[str, str] = {
    # Pests / categories
    "bb": "bed bug",
    "pc": "pest control",
    "tc": "termite control",
    "msq": "mosquito",
    "msq.": "mosquito",
    "mq": "mosquito",
    "ant": "ant",
    "carp": "carpenter",
    "rdt": "rodent",
    "rod": "rodent",
    "sub": "subterranean",
    "term": "termite",
    "termi": "termite",
    "sent": "sentricon",

    # Modalities
    "ulv": "ultra low volume",
    "fog": "fogging",
    "fum": "fumigation",
    "fume": "fumigation",
    "larv": "larvicide",
    "adultic": "adulticide",
    "bp": "backpack",
    "vm": "vehicle mounted",

    # Operational
    "1x": "one time",
    "1 time": "one time",
    "1-time": "one time",
    "ot": "one time",
    "init": "initial",
    "in": "initial",
    "renew": "renewal",
    "maint": "maintenance",
    "main": "maintenance",
    "spec": "special",
    "corr": "corrective",
    "cb": "callback",
    "callback": "callback",
    "co": "cleanout",
    "cleanout": "cleanout",
    "clean out": "cleanout",
    "se": "sequential",
    "od": "on demand",
    "pp": "payment plan",
    "esr": "extra service request",

    # Money / accounting
    "nsf": "non sufficient funds",
    "etf": "early termination fee",
    "cf": "cancellation fee",
    "fc": "finance charge",
    "adj": "adjustment",
    "disc": "discount",

    # Business class
    "comm": "commercial",
    "res": "residential",
    "mf": "multi family",
}


# Source-code prefix patterns that change mapping logic (Greg-derived but
# generally portable). Detected against the raw source_code, not description.
PREFIX_PATTERNS: dict[str, str] = {
    "IN": "initial",        # INM, INM-2, INMSQ-ULV
    "OS": "one_shot",       # OSMSQ, OSFOG
    "ESR": "extra_request", # ESR30, ESR-CO
    "PP": "payment_plan",   # PPCO, PPMQP
    "A-": "accounting",     # A-CUST REFUND
}


# Suffix patterns
SUFFIX_PATTERNS: dict[str, str] = {
    "CB": "callback",
    "CO": "cleanout",
    "SE": "sequential",
    "OD": "on_demand",
    "QUOTE": "quote",
}
