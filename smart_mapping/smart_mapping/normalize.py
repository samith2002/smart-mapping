"""Step 1 — normalize a source row into a clean text form + keyword set.

Glossary now comes from the KB (universal + standalone-specific layers).
The legacy module-level GLOSSARY dict still lives in ``glossary.py`` and
is used as a fallback when no KB entry is available.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .glossary import PREFIX_PATTERNS, SUFFIX_PATTERNS
from .kb import StandaloneKB, get_kb


from .rate import RateSignal


@dataclass
class NormalizedInput:
    standalone: str
    source_code: str
    source_description: str
    source_class: str | None
    normalized_text: str
    keywords: set[str] = field(default_factory=set)
    prefix_tag: str | None = None
    suffix_tag: str | None = None
    family_stem: str | None = None
    rate: RateSignal | None = None      # Phase-3 12-mo Job/Initial/Contract signal
    service_type: str | None = None     # Phase-3 SERVICE_TYPE flag: 'S'/'P' or None


_NONWORD = re.compile(r"[^a-z0-9\s\-]+")


def _detect_prefix(code: str) -> str | None:
    code_u = code.upper()
    for pre in sorted(PREFIX_PATTERNS, key=len, reverse=True):
        if code_u.startswith(pre):
            return PREFIX_PATTERNS[pre]
    return None


def _detect_suffix(code: str) -> str | None:
    code_u = code.upper()
    for suf in sorted(SUFFIX_PATTERNS, key=len, reverse=True):
        if code_u.endswith(suf) or code_u.endswith("-" + suf):
            return SUFFIX_PATTERNS[suf]
    return None


def _family_stem(code: str) -> str | None:
    m = re.match(r"^([A-Za-z]+)(?:[-_ ]?\d+|\d+)?", code.strip().upper())
    if m:
        stem = m.group(1)
        if len(stem) >= 2:
            return stem
    return None


def normalize(
    *,
    standalone: str,
    source_code: str,
    source_description: str,
    source_class: str | None = None,
    kb: StandaloneKB | None = None,
    rate: RateSignal | None = None,
    service_type: str | None = None,
) -> NormalizedInput:
    standalone_lc = (standalone or "").lower()
    if kb is None:
        kb = get_kb().for_standalone(standalone_lc)

    src = source_code or ""
    desc = (source_description or "").lower()
    klass = (source_class or "").lower()

    combined = f"{desc} {klass}".strip()
    combined = _NONWORD.sub(" ", combined)
    combined = re.sub(r"\s+", " ", combined).strip()
    expanded = kb.expand_text(combined)
    keywords = {w for w in expanded.split() if len(w) > 2}

    return NormalizedInput(
        standalone=standalone_lc,
        source_code=src,
        source_description=source_description or "",
        source_class=source_class,
        normalized_text=expanded,
        keywords=keywords,
        prefix_tag=_detect_prefix(src),
        suffix_tag=_detect_suffix(src),
        family_stem=_family_stem(src),
        rate=rate,
        service_type=service_type,
    )


if __name__ == "__main__":
    samples = [
        ("greg", "MSQ-2", "Vehicle Mounted Adulticide Application", None),
        ("greg", "INM-2", "Initial Vehicle Mounted Adulticide Application", None),
        ("greg", "NSF1", "Bank Charges for NSF Check - First Run", None),
        ("greg", "CLEAN", "Clean Out", None),
        ("holders", "CIIC", "COPESAN - INT INSECT CONTROL", None),
        ("holders", "ESS5", "Environmental and Safety Surcharge $5.00", None),
        ("assured", "BBCRYO", "Cryo BB Treatment", "SPECIAL SERVICE - BED BUGS"),
    ]
    for standalone, code, desc, klass in samples:
        n = normalize(standalone=standalone, source_code=code,
                      source_description=desc, source_class=klass)
        print(f"\n[{standalone}] {code}: {desc}")
        print(f"  normalized: {n.normalized_text}")
        print(f"  prefix:     {n.prefix_tag}")
        print(f"  family:     {n.family_stem}")
