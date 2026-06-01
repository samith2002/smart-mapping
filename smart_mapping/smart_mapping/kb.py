"""Knowledge Base — load YAML rules and apply them as boosts/hints.

Hybrid principle:
  * KB encodes *patterns and semantics*, not specific mappings.
  * Rules BOOST retrieval and HINT the LLM. They never hard-pin the answer.
  * The LLM + exemplars remain the decision authority.

Layout under ``kb/``:
    universal/<name>.yaml        applies to every standalone
    <standalone>/<name>.yaml     overrides + extends universal
"""

from __future__ import annotations

import re
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

# Default = the repo's kb/ dir. In the cloud, point KB_DIR at a synced copy of
# the bucket's kb/ so rules can be updated without rebuilding the image.
_DEFAULT_KB_DIR = Path(__file__).resolve().parents[1] / "kb"


def _kb_dir() -> Path:
    return Path(os.environ.get("KB_DIR", _DEFAULT_KB_DIR))


KB_DIR = _kb_dir()  # kept for back-compat; get_kb() re-reads the env at call time


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class AliasGroup:
    name: str
    codes: list[str]
    shared_description: str
    pg: str = ""
    klass: str = ""


@dataclass
class RuleHit:
    """A single rule that matched the input. Downstream stages consume these."""
    name: str
    source: str                          # e.g. "holders/code_patterns"
    description: str
    suggested_rtx_code: str | None = None # soft suggestion (used as boost, not pin)
    suggested_pg: str | None = None
    suggested_jrp: str | None = None
    boost_rtx_code_prefix: str | None = None
    boost_rtx_keywords: list[str] = field(default_factory=list)
    boost_pg_priority: list[str] = field(default_factory=list)
    confidence_boost: float = 0.0
    drift_alternative: str | None = None
    drift_note: str | None = None


# ---------------------------------------------------------------------------
# Matcher — interprets the YAML "matches" block
# ---------------------------------------------------------------------------


class _Matcher:
    """Stateless rule matcher. Public surface: ``matches(rule, ctx)``."""

    @classmethod
    def matches(cls, rule: dict, ctx: dict) -> bool:
        """ctx keys: source_code (str), description (str, lowercase)."""
        block = rule.get("matches") or {}
        if "matches_any" in rule:
            return any(cls._eval(b, ctx) for b in rule["matches_any"])
        if "matches_all" in rule:
            return all(cls._eval(b, ctx) for b in rule["matches_all"])
        return cls._eval(block, ctx)

    # ---- predicates -------------------------------------------------------

    @classmethod
    def _eval(cls, block: dict, ctx: dict) -> bool:
        if not isinstance(block, dict):
            return False
        # Every condition in the block must hold (AND semantics).
        for key, val in block.items():
            if not cls._check(key, val, ctx):
                return False
        return True

    @classmethod
    def _check(cls, key: str, val: Any, ctx: dict) -> bool:
        code = ctx["source_code"]
        desc = ctx["description"]

        # "and_" is just sugar for chaining conditions in YAML — strip it so
        # "and_desc_contains_all" behaves exactly like "desc_contains_all".
        if key.startswith("and_"):
            key = key[len("and_"):]

        if key == "source_code_prefix":
            return code.upper().startswith(str(val).upper())
        if key == "source_code_suffix":
            return code.upper().endswith(str(val).upper())
        if key == "source_code_regex":
            return bool(re.search(val, code, re.IGNORECASE))
        if key == "desc_contains":
            return str(val).lower() in desc
        if key == "desc_contains_any":
            return any(str(v).lower() in desc for v in val)
        if key == "desc_contains_all":
            return all(str(v).lower() in desc for v in val)
        if key == "exclude_if_desc_contains":
            # Guard: the rule must NOT fire if the description contains any of
            # these (e.g. a generic frequency rule shouldn't hijack "Mosquito
            # Monthly"). Returns True only when none are present.
            return not any(str(v).lower() in desc for v in val)
        if key == "exclude_if_source_code_prefix":
            return not any(code.upper().startswith(str(v).upper()) for v in val)

        # Unknown predicate — fail closed so a typo can't silently over-match.
        return False


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open() as f:
        return yaml.safe_load(f) or {}


def _load_dir(d: Path) -> dict[str, dict]:
    if not d.exists():
        return {}
    out: dict[str, dict] = {}
    for p in sorted(d.glob("*.yaml")):
        out[p.stem] = _load_yaml(p)
    return out


# ---------------------------------------------------------------------------
# StandaloneKB — the per-tenant view a pipeline call uses
# ---------------------------------------------------------------------------


class StandaloneKB:
    """Read-only per-standalone knowledge view. Build via ``KnowledgeBase.for_standalone``."""

    def __init__(
        self,
        standalone: str,
        universal: dict[str, dict],
        tenant: dict[str, dict],
        aliases: list[AliasGroup],
    ):
        self.standalone = standalone
        self._universal = universal
        self._tenant = tenant
        self._aliases = aliases

        self.glossary: dict[str, str] = self._merge_glossary()
        self.class_rules: list[dict] = (
            universal.get("how_to", {}).get("class_rules", []) or []
        )
        self._all_rules: list[tuple[str, dict]] = self._collect_rules()

    # ---- glossary ---------------------------------------------------------

    def _merge_glossary(self) -> dict[str, str]:
        merged: dict[str, str] = {}
        u = self._universal.get("how_to", {})
        for k, v in (u.get("glossary") or {}).items():
            merged[str(k).lower()] = str(v).lower()
        for k, v in (u.get("abbreviations") or {}).items():
            merged[str(k).lower()] = str(v).lower()
        t = self._tenant.get("glossary", {})
        for k, v in (t.get("abbreviations") or {}).items():
            merged[str(k).lower()] = str(v).lower()
        return merged

    def expand_text(self, text: str) -> str:
        """Apply glossary substitutions, longest key first to avoid partial overlap."""
        if not text:
            return text
        out = text.lower()
        for key in sorted(self.glossary.keys(), key=len, reverse=True):
            if not key:
                continue
            pattern = r"\b" + re.escape(key) + r"\b"
            out = re.sub(pattern, self.glossary[key], out)
        return out

    # ---- rules ------------------------------------------------------------

    def _collect_rules(self) -> list[tuple[str, dict]]:
        rules: list[tuple[str, dict]] = []
        for name, doc in self._universal.items():
            if name == "how_to":
                continue
            for rule in (doc.get("rules") or doc.get("patterns") or []):
                rules.append((f"universal/{name}", rule))
        for name, doc in self._tenant.items():
            if name == "glossary":
                continue
            block = doc.get("patterns") or doc.get("defaults") or doc.get("rules") or []
            for rule in block:
                rules.append((f"{self.standalone}/{name}", rule))
        return rules

    def evaluate(self, source_code: str, description: str) -> list[RuleHit]:
        """Find every rule that matches this input. Order-preserving."""
        ctx = {"source_code": source_code or "", "description": (description or "").lower()}
        hits: list[RuleHit] = []
        for source, rule in self._all_rules:
            try:
                if _Matcher.matches(rule, ctx):
                    hits.append(self._to_hit(source, rule))
                # Sub-rules: only fire if outer matches AND sub-condition holds
                for sub in (rule.get("sub_rules") or []):
                    sub_match = self._sub_matches(sub, ctx)
                    if sub_match and _Matcher.matches(rule, ctx):
                        hits.append(self._to_hit(source, {**rule, **sub, "name": f"{rule.get('name','rule')}.{sub.get('if_desc_contains','sub')}"}))
            except Exception:
                # Never let a malformed rule break the pipeline.
                continue
        return hits

    @staticmethod
    def _sub_matches(sub: dict, ctx: dict) -> bool:
        d = ctx["description"]
        if "if_desc_contains" in sub:
            return str(sub["if_desc_contains"]).lower() in d
        if "if_desc_contains_any" in sub:
            return any(str(v).lower() in d for v in sub["if_desc_contains_any"])
        return False

    @staticmethod
    def _to_hit(source: str, rule: dict) -> RuleHit:
        return RuleHit(
            name=str(rule.get("name") or "unnamed"),
            source=source,
            description=str(rule.get("description") or "").strip(),
            suggested_rtx_code=rule.get("pin_rtx_code") or rule.get("suggested_rtx_code"),
            suggested_pg=rule.get("pin_pg"),
            suggested_jrp=rule.get("pin_jrp"),
            boost_rtx_code_prefix=(
                (rule.get("boost_rtx") or {}).get("code_prefix")
                if isinstance(rule.get("boost_rtx"), dict) else None
            ),
            boost_rtx_keywords=list(rule.get("prefer_rtx_with_keyword") or []),
            boost_pg_priority=list(rule.get("boost_pg_priority") or []),
            confidence_boost=float(rule.get("confidence_boost") or 0.0),
            drift_alternative=rule.get("drift_alternative"),
            drift_note=rule.get("drift_note"),
        )

    # ---- aliases ----------------------------------------------------------

    def are_aliases(self, code_a: str, code_b: str) -> bool:
        if not code_a or not code_b:
            return False
        a, b = code_a.strip(), code_b.strip()
        if a == b:
            return True
        for grp in self._aliases:
            cs = {c.strip() for c in grp.codes}
            if a in cs and b in cs:
                return True
        return False

    def canonical_code(self, code: str) -> str:
        """Map an alias to its group's first code (canonical form)."""
        for grp in self._aliases:
            cs = [c.strip() for c in grp.codes]
            if code in cs:
                return cs[0]
        return code


# ---------------------------------------------------------------------------
# KnowledgeBase — top-level loader
# ---------------------------------------------------------------------------


class KnowledgeBase:
    def __init__(self, kb_dir: Path | None = None):
        self.kb_dir = kb_dir or _kb_dir()
        self._universal = _load_dir(self.kb_dir / "universal")
        self._aliases = self._build_aliases()
        self._tenant_cache: dict[str, dict[str, dict]] = {}

    def _build_aliases(self) -> list[AliasGroup]:
        doc = self._universal.get("aliases", {})
        out: list[AliasGroup] = []
        for grp in (doc.get("aliases") or []):
            out.append(AliasGroup(
                name=str(grp.get("group", "")),
                codes=list(grp.get("equivalent_codes") or []),
                shared_description=str(grp.get("shared_description", "")),
                pg=str(grp.get("pg", "")),
                klass=str(grp.get("class", "")),
            ))
        return out

    def for_standalone(self, name: str) -> StandaloneKB:
        name_lc = (name or "").lower()
        if name_lc not in self._tenant_cache:
            self._tenant_cache[name_lc] = _load_dir(self.kb_dir / name_lc)
        return StandaloneKB(
            standalone=name_lc,
            universal=self._universal,
            tenant=self._tenant_cache[name_lc],
            aliases=self._aliases,
        )

    @property
    def aliases(self) -> list[AliasGroup]:
        return list(self._aliases)


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def get_kb() -> KnowledgeBase:
    return KnowledgeBase()


if __name__ == "__main__":
    kb = get_kb()
    print(f"Loaded universal sections: {list(kb._universal.keys())}")
    print(f"Alias groups: {len(kb.aliases)}")

    holders = kb.for_standalone("holders")
    print(f"\nHolders glossary size: {len(holders.glossary)}")
    print(f"Holders + universal rules: {len(holders._all_rules)}")

    cases = [
        ("CIIC", "COPESAN - INT INSECT CONTROL"),
        ("CROD", "COPESAN - RODENT CONTROL"),
        ("BBC", "Bed Bug Service - Contract"),
        ("BBS", "Bed Bug Service - Special"),
        ("MOS-CC", "MOSQUITO CONTRACT - COMMERCIAL"),
        ("ESS5", "Environmental and Safety Surcharge $5.00"),
        ("AARC", "Always Active Sentricon Renewal - Commercial"),
        ("RTRAP", "Residential Animal Trapping Special"),
    ]
    for code, desc in cases:
        hits = holders.evaluate(code, desc)
        print(f"\n{code} -- '{desc}'")
        for h in hits:
            extras = []
            if h.suggested_rtx_code:    extras.append(f"suggest={h.suggested_rtx_code}")
            if h.suggested_pg:          extras.append(f"pg={h.suggested_pg}")
            if h.suggested_jrp:         extras.append(f"jrp={h.suggested_jrp}")
            if h.boost_rtx_keywords:    extras.append(f"kw={h.boost_rtx_keywords}")
            if h.drift_alternative:     extras.append(f"drift_alt={h.drift_alternative}")
            print(f"   [{h.source:35s}] {h.name:35s} {' '.join(extras)}")

    # Alias check
    print(f"\nAlias check: SENT RENEWAL == TERM-2-6-97 -> {holders.are_aliases('SENT RENEWAL', 'TERM-2-6-97')}")
    print(f"Glossary expand 'BB Service Contract' -> '{holders.expand_text('BB Service Contract')}'")
