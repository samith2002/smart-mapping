"""Compile an analyst rule-doc (plain English) into tenant KB YAML.

Design (see the architecture review that produced this):
  * The analyst writes rules in a fixed template (Company profile /
    Company-specific abbreviations / Mapping rules) and pins NO RTX codes —
    each rule states only WHAT KIND of service it is (product-group family +
    recurring/one-time). The engine (retrieval + LLM rerank) resolves the code.
  * So compiled rules are **advisory-grade**: they emit `matches`, `pin_pg`,
    `pin_jrp`, `prefer_rtx_with_keyword`, `sub_rules` — but never `pin_rtx_code`.
  * Division of labour: the **LLM does 100% of extraction** (via structured
    output — Gemini can't invent a code because the schema has no code field),
    and **deterministic code does 100% of verification** (coverage of every doc
    bullet, predicate grounding/typing, catalog PG membership, fire-rate).

Flow:
    read_doc -> count_expected (coverage oracle)
             -> compile_with_gemini (ONE structured-output call)
             -> strip_empties -> validate (+ optional backtest)
             -> emit_yaml (hand-rolled, style-matched, inline # REVIEW)
             -> stage | apply

Guardrails: nothing here auto-updates a live KB. Default is STAGING; `--apply`
promotes, and REFUSES to overwrite an existing hand-authored `kb/<tenant>/`
(that would delete its code pins) unless `--force`.

    python -m smart_mapping.gcp.compile_rules <doc.docx> <tenant> \
        [--apply] [--force] [--backtest codes.xlsx] [--cloud] [--model id]
"""
from __future__ import annotations

import html
import os
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# ===========================================================================
# Constants — KB vocabulary the output must conform to (mirrors kb.py matcher)
# ===========================================================================

# Scalar (string-valued) vs list-valued predicates. Load-bearing: a bare string
# where a list is expected iterates CHARACTERS in the matcher and silently
# breaks the rule (landmine — see validate()).
SCALAR_PREDICATES = {"source_code_prefix", "source_code_suffix",
                     "source_code_regex", "desc_contains"}
LIST_PREDICATES = {"desc_contains_any", "desc_contains_all",
                   "exclude_if_desc_contains", "exclude_if_source_code_prefix"}
INCLUDE_PREDICATES = {"desc_contains", "desc_contains_any", "desc_contains_all"}
EXCLUDE_PREDICATES = {"exclude_if_desc_contains", "exclude_if_source_code_prefix"}
VALID_PREDICATES = SCALAR_PREDICATES | LIST_PREDICATES

# Emit order for a `matches` block (source-code signal first, then description,
# then guards) — matches the hand-authored KB style.
MATCH_ORDER = ["source_code_prefix", "source_code_suffix", "source_code_regex",
               "desc_contains", "desc_contains_any", "desc_contains_all",
               "exclude_if_desc_contains", "exclude_if_source_code_prefix"]

# Emit order for a rule's top-level keys.
RULE_KEY_ORDER = ["name", "description", "matches", "sub_rules",
                  "pin_pg", "pin_jrp", "prefer_rtx_with_keyword",
                  "boost_pg_priority", "drift_alternative", "drift_note"]

VALID_JRP = {"R", "J", "P", "D", "F"}

# `pin_pg` is consumed only as prose in the rerank prompt, so hand KBs use a few
# family labels that aren't literal catalog PGs (e.g. "Subterranean"). Allowed
# for pin_pg (warn-only); NOT allowed for boost_pg_priority (exact-matched in
# retrieve.py — a non-catalog value there is silently dead).
PG_LABEL_ALLOWLIST = {"Subterranean"}

# A tenant name is a bare slug. Deliberately does NOT check that kb/<tenant>/
# already exists: the compiler's whole purpose is to build a KB for a standalone
# that has none yet, so requiring an existing folder (as the mapping autotrigger
# does) would reject exactly the case this is for. The check that matters here
# is that the name can't escape its directory — it is interpolated straight into
# a filesystem path and a GCS object prefix.
TENANT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


def validate_tenant(tenant: str) -> str:
    """Return the normalized tenant slug, or raise if it isn't a safe one."""
    t = (tenant or "").strip().lower()
    if not TENANT_RE.fullmatch(t):
        raise SystemExit(
            f"invalid tenant {tenant!r}: expected a slug like 'schendel' "
            f"(lowercase letters/digits, then [a-z0-9_-], max 40 chars). "
            f"Path separators and '..' are rejected.")
    return t


# ===========================================================================
# Doc reading (lightweight; no python-docx dependency)
# ===========================================================================

def _download_if_gcs(path: str) -> str:
    if not path.startswith("gs://"):
        return path
    from google.cloud import storage
    b, _, k = path[5:].partition("/")
    tmp = "/tmp/" + os.path.basename(k)
    storage.Client().bucket(b).blob(k).download_to_filename(tmp)
    return tmp


def read_doc(path: str) -> list[str]:
    """Return the doc's paragraphs as plain-text lines (.docx or .md/.txt)."""
    path = _download_if_gcs(path)
    if path.lower().endswith((".md", ".txt")):
        return [l.rstrip() for l in Path(path).read_text().splitlines()]
    xml = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8", "ignore")
    out: list[str] = []
    for para in re.split(r"</w:p>", xml):
        txt = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.DOTALL))
        txt = re.sub(r"<[^>]+>", "", txt)
        txt = html.unescape(txt).strip().lstrip("•").strip()
        if txt:
            out.append(txt)
    return out


# ===========================================================================
# Deterministic sectioning + coverage oracle
# ===========================================================================

@dataclass
class DocCounts:
    """What the analyst doc actually contains — the oracle every LLM output is
    checked against, so a silently-dropped or fabricated rule is caught."""
    abbrev_lines: list[str] = field(default_factory=list)   # "AAR = ..." raw
    rule_lines: list[str] = field(default_factory=list)     # every mapping bullet, verbatim


def _section_of(line: str) -> str | None:
    """Map a header line to a section key, else None (not a header)."""
    low = line.lower().strip()
    if low.startswith("company-specific abbreviation"):
        return "abbrev"
    if low.startswith("mapping rules"):
        return "rules"
    if low.startswith(("company profile", "standalone-specific",
                       "plain-english", "plain english")):
        return "other"
    # A "Name — Tier (X)" heading also ends the current section.
    if "—" in line and low.endswith(")"):
        return "other"
    return None


def count_expected(lines: list[str]) -> DocCounts:
    """Deterministically extract the abbreviation bullets and every rule bullet.

    Rule bullets are all non-empty lines in the "Mapping rules" section
    (including `[Accounting]` / `[Default]` tagged ones). We keep them verbatim
    so coverage can be checked bidirectionally against each rule's source_line.
    """
    counts = DocCounts()
    cur: str | None = None
    for line in lines:
        sec = _section_of(line)
        if sec is not None:
            cur = sec
            continue
        if cur == "abbrev":
            if "=" in line and not line.lower().startswith("none"):
                counts.abbrev_lines.append(line)
        elif cur == "rules":
            counts.rule_lines.append(line)
    return counts


def _norm_text(s: str) -> str:
    """Normalize for fuzzy provenance matching."""
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _tokens(s: str) -> set[str]:
    return set(_norm_text(s).split())


def _similar(a: str, b: str) -> bool:
    """True if two rule texts are the same bullet (verbatim quote or close)."""
    na, nb = _norm_text(a), _norm_text(b)
    if not na or not nb:
        return False
    if na in nb or nb in na:
        return True
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    jacc = len(ta & tb) / len(ta | tb)
    return jacc >= 0.6


# ===========================================================================
# Catalog (for PG enum + validation of PGs / drift codes)
# ===========================================================================

def load_catalog() -> tuple[list[str], set[str]]:
    """Return (sorted product groups, set of rtx codes). Empty on failure."""
    try:
        from ..data import load_rtx
        df = load_rtx()
        pgs = sorted(set(df["product_group"].dropna().astype(str).str.strip()))
        codes = set(df["rtx_code"].astype(str).str.strip())
        return pgs, codes
    except Exception:
        return [], set()


def _universal_glossary_keys() -> set[str]:
    """Abbreviations already defined universally — so the compiler doesn't
    duplicate them into the tenant glossary. Best-effort."""
    try:
        from ..kb import get_kb
        kb = get_kb()
        u = kb._universal.get("how_to", {})  # noqa: SLF001 (read-only introspection)
        keys = set((u.get("glossary") or {}).keys()) | set((u.get("abbreviations") or {}).keys())
        alias = kb._universal.get("aliases", {})  # noqa: SLF001
        return {str(k).lower() for k in keys}
    except Exception:
        return set()


# ===========================================================================
# Structured-output schema (Pydantic — SDK converts to a response schema)
# ===========================================================================

def _build_compiled_model(pgs: list[str]):
    """Build the CompiledKB Pydantic model with a PG enum from the live catalog.

    Enum-first for pin_pg (generation-time grounding). If the catalog is
    unavailable we fall back to plain str (validate() still enforces membership).
    """
    from enum import Enum
    from pydantic import BaseModel

    class JrpEnum(str, Enum):
        R = "R"; J = "J"; P = "P"; D = "D"; F = "F"

    # pin_pg / boost_pg_priority are plain `str`, NOT a 28-value enum: two large
    # enums plus the nested Rule/Matches/SubRule tree trips Vertex's structured-
    # output complexity ceiling (observed as a multi-minute hang, not a clean
    # 400). The valid-PG list is injected into the prompt for grounding, and
    # validate() enforces catalog membership after the fact. (`pgs` is unused
    # here now but kept in the signature so the schema can be re-tightened if a
    # future SDK/model handles the enum without hanging.)
    pg_type = str

    class Matches(BaseModel):
        source_code_prefix: str | None = None
        source_code_suffix: str | None = None
        source_code_regex: str | None = None
        desc_contains: str | None = None
        desc_contains_any: list[str] | None = None
        desc_contains_all: list[str] | None = None
        exclude_if_desc_contains: list[str] | None = None
        exclude_if_source_code_prefix: list[str] | None = None

    class SubRule(BaseModel):
        # Exactly one of the two discriminators (enforced in validate(), not via
        # schema oneOf which is flaky on Vertex).
        if_desc_contains: str | None = None
        if_desc_contains_any: list[str] | None = None
        pin_jrp: JrpEnum | None = None
        prefer_rtx_with_keyword: list[str] | None = None

    class Rule(BaseModel):
        name: str                       # required (no default)
        source_line: str                # required — verbatim doc bullet (provenance)
        matches: Matches                # required
        family: str | None = None
        description: str | None = None
        sub_rules: list[SubRule] | None = None
        pin_pg: pg_type | None = None
        pin_jrp: JrpEnum | None = None
        prefer_rtx_with_keyword: list[str] | None = None
        boost_pg_priority: list[str] | None = None
        drift_alternative: str | None = None
        drift_note: str | None = None

    class Abbrev(BaseModel):
        abbr: str
        meaning: str

    class CompiledKB(BaseModel):
        glossary: list[Abbrev] | None = None
        patterns: list[Rule] | None = None
        defaults: list[Rule] | None = None

    return CompiledKB


# ===========================================================================
# Prompt
# ===========================================================================

SYSTEM_INSTRUCTION = """You compile an analyst's plain-English service-mapping \
rules for one pest-control company ("standalone") into this pipeline's Knowledge \
Base (KB) format.

PIPELINE PHILOSOPHY: Rules ADVISE -> Retrieval supplies options -> the LLM \
decides -> Confidence gates a human. So your rules are ADVISORY. You NEVER output \
a specific RTX code; you describe the service (product-group family + \
recurring/one-time) and let the engine resolve the exact code.

PREDICATE SEMANTICS (exactly as the engine implements them):
- All predicates in a `matches` block are ANDed. Text matching is case-\
insensitive substring on the (glossary-expanded) description; code predicates \
test the source code.
- source_code_prefix / source_code_suffix (string), source_code_regex (string).
- desc_contains (string); desc_contains_any / desc_contains_all (LIST of strings).
- exclude_if_desc_contains / exclude_if_source_code_prefix (LIST) are GUARDS: the \
rule does NOT fire if any listed term is present. Use for "unless ...".
- sub_rules: a branch under an outer match; each sub-rule has EXACTLY ONE of \
if_desc_contains (string) or if_desc_contains_any (list), plus its own pin_jrp / \
prefer_rtx_with_keyword. Use for one bullet that splits by a discriminator.

HARD RULES:
1. Cover EVERY mapping bullet. Emit >=1 rule per bullet and set `source_line` to \
the bullet's text VERBATIM. Never invent a rule not stated in the doc.
2. If one bullet lists several discriminators (e.g. a frequency list: monthly, \
weekly, quarterly...), FAN IT OUT into one rule per discriminator (see example).
3. Use source_code_prefix ONLY when the bullet or an abbreviation states the \
literal prefix (e.g. "C-prefix", "AAR...", "TQA", "BD-REC"). Do NOT guess a \
prefix from the service description.
4. pin_pg: choose the closest product-group family. pin_jrp: R=recurring, \
J=one-time/job, P=product/merchandise, D=discount, F=finance/accounting.
5. prefer_rtx_with_keyword: words likely to appear in the RTX catalog \
description (modality/frequency/discriminator), so retrieval can pick the code.
5a. KEYWORDS must read like the words in a real service description: use SPACES, \
not hyphens ("one time" not "one-time", "every other month" not \
"every-other-month"), and prefer word STEMS that match variants ("prevent" \
matches preventative/preventive; "fumigat" matches fumigation/fumigate).
5b. When a rule is about a service identified by an abbreviation with a known \
code prefix (from the glossary — e.g. TT=trelona, TQA, BB), match on \
source_code_prefix using that abbreviation rather than requiring the spelled-out \
word in the description (codes often abbreviate, e.g. code "TT-P" described as \
"Termite Bait Preventative" without the word "trelona").
6. `[Accounting]` / `[Default]` tagged bullets go in `defaults`; all other \
"When ..." bullets go in `patterns`.
7. Write only what the doc states. Keep `description` short; omit it when the \
rule is self-evident. rule `name` is short snake_case.

Output ONLY the structured object."""

FEWSHOT = """STYLE EXAMPLES (input bullet -> output rule; note: NO codes, advisory only).

Bullet: "When the code is a Copesan rodent-control service, it's a recurring general-pest rodent service."  (abbrev: CROD/CIER = copesan rodent control)
-> name: copesan_rodent
   source_line: "When the code is a Copesan rodent-control service, it's a recurring general-pest rodent service."
   family: "Copesan family"
   matches: { source_code_prefix: "C", desc_contains: "rodent" }
   pin_pg: "General Pest"
   pin_jrp: "R"
   prefer_rtx_with_keyword: ["rodent"]

Bullet (FAN-OUT): "When the code is a TQA general-pest plan, it's recurring — the frequency word (monthly, weekly, quarterly) just selects the frequency code."  (abbrev: TQA = total quality assurance)
-> one rule per frequency:
   name: tqa_frequency_monthly
   source_line: "<the bullet, verbatim>"
   family: "TQA"
   matches: { source_code_prefix: "TQA", desc_contains: "monthly" }
   pin_pg: "General Pest"
   pin_jrp: "R"
   prefer_rtx_with_keyword: ["monthly"]
   ...(weekly, quarterly identical with their own keyword)

Bullet (EXCLUSION): "When the code is an OnGuard termite plan (any tier), it's a recurring subterranean termite bait service unless it says renewal."
-> name: onguard_termite
   source_line: "<the bullet, verbatim>"
   family: "OnGuard"
   matches: { desc_contains: "onguard", exclude_if_desc_contains: ["renewal"] }
   pin_pg: "Eastern Sub"
   pin_jrp: "R"
   prefer_rtx_with_keyword: ["bait"]

Bullet (SUB_RULES): "When the code is a bed-bug service: a contract is recurring maintenance; a special is a one-time initial."
-> name: bed_bug_contract_vs_special
   source_line: "<the bullet, verbatim>"
   family: "Bed Bug"
   matches: { desc_contains: "bed bug" }
   sub_rules:
     - { if_desc_contains: "contract", pin_jrp: "R", prefer_rtx_with_keyword: ["maintenance"] }
     - { if_desc_contains: "special", pin_jrp: "J", prefer_rtx_with_keyword: ["initial"] }

Bullet (ACCOUNTING -> defaults): "[Accounting] When the code is bad-debt recovery (BD-REC), it's an accounting collection item — not a service."
-> (in defaults) name: bad_debt_recovery
   source_line: "<the bullet, verbatim>"
   family: "Accounting"
   matches: { source_code_prefix: "BD-REC" }
   pin_pg: "Accounting Adjustments"
   pin_jrp: "F"
"""


def build_prompt(doc_text: str, pgs: list[str], universal_keys: set[str]) -> str:
    pg_list = ", ".join(pgs) if pgs else "(catalog unavailable)"
    uni = ", ".join(sorted(universal_keys)) if universal_keys else "(none)"
    return (
        f"{FEWSHOT}\n\n"
        f"OUTPUT JSON SHAPE (return EXACTLY this structure, no prose):\n"
        f"{{\n"
        f'  "glossary": [ {{"abbr": "...", "meaning": "..."}} ],\n'
        f'  "patterns": [ RULE, ... ],   // "When ..." bullets\n'
        f'  "defaults": [ RULE, ... ]    // [Accounting] / [Default] bullets\n'
        f"}}\n"
        f"RULE = {{\n"
        f'  "name": "snake_case", "source_line": "<doc bullet verbatim>",\n'
        f'  "family": "<group label>", "description": "<optional, short>",\n'
        f'  "matches": {{ one or more of: source_code_prefix|source_code_suffix|'
        f'source_code_regex|desc_contains (strings), desc_contains_any|'
        f'desc_contains_all|exclude_if_desc_contains|exclude_if_source_code_prefix (arrays) }},\n'
        f'  "sub_rules": [ {{"if_desc_contains": "..." OR "if_desc_contains_any": [...], '
        f'"pin_jrp": "R", "prefer_rtx_with_keyword": [...]}} ],\n'
        f'  "pin_pg": "<one product group>", "pin_jrp": "R|J|P|D|F",\n'
        f'  "prefer_rtx_with_keyword": [...], "boost_pg_priority": [...]\n'
        f"}}\n"
        f"Omit any field you have no value for. NEVER output an RTX code.\n\n"
        f"VALID PRODUCT GROUPS (pin_pg / boost_pg_priority must be one of these):\n{pg_list}\n\n"
        f"UNIVERSAL ABBREVIATIONS already known to the engine — do NOT duplicate "
        f"these into the tenant glossary:\n{uni}\n\n"
        f"Compile the following analyst rule document. Put each company-specific "
        f"abbreviation into `glossary` (abbr + meaning). Cover every mapping "
        f"bullet.\n\n=== ANALYST RULE DOCUMENT ===\n{doc_text}\n"
    )


# ===========================================================================
# Gemini call (structured output)
# ===========================================================================

def compile_with_gemini(doc_text: str, pgs: list[str],
                        *, model_name: str | None = None) -> dict:
    """One structured-output call -> CompiledKB as a plain dict."""
    import time

    from google import genai
    from google.genai import types
    from google.genai.errors import APIError

    from .config import get_config

    cfg = get_config()
    client = genai.Client(vertexai=True, project=cfg.project, location=cfg.gemini_location)
    # The model is used to PARSE + validate the returned JSON (shape/typing/enum
    # coercion), not as a `response_schema`: attaching a nested response_schema
    # makes the gemini-3-flash preview model hang for minutes. Instead we specify
    # the shape in the prompt (JSON mode) and validate the reply through Pydantic
    # here — same guarantees, ~10s latency.
    model = _build_compiled_model(pgs)

    gen_config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        temperature=0.0,
        response_mime_type="application/json",
        # Deterministic extraction — cap thinking. Unbounded thinking on this
        # preview model produces wildly variable latency (10s..multi-minute
        # hang); "low" makes it a reliable ~30s. The explicit HTTP timeout turns
        # any remaining stall into a retryable error instead of a dead hang.
        thinking_config=types.ThinkingConfig(thinking_level="low"),
        http_options=types.HttpOptions(timeout=120_000),
    )
    prompt = build_prompt(doc_text, pgs, _universal_glossary_keys())

    resp = None
    for attempt in range(5):
        try:
            resp = client.models.generate_content(
                model=model_name or cfg.gemini_model,
                contents=prompt,
                config=gen_config,
            )
            break
        except APIError as e:
            if getattr(e, "code", None) not in (429, 503) or attempt == 4:
                raise
            time.sleep(2.0 * (2 ** attempt))
        except Exception:
            # network / HTTP timeout (not an APIError) — retry a few times.
            if attempt == 4:
                raise
            time.sleep(2.0 * (2 ** attempt))

    # Validate the returned JSON through the Pydantic model (shape/typing/enum
    # coercion). Tolerate stray prose around the object just in case.
    raw = (resp.text if resp else "") or "{}"
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    # mode="json" serializes enum members (JrpEnum.R) to plain strings ("R"),
    # so PyYAML can represent them downstream.
    data = model.model_validate_json(m.group(0) if m else raw).model_dump(mode="json")

    um = getattr(resp, "usage_metadata", None)
    if um is not None:
        pt = int(getattr(um, "prompt_token_count", 0) or 0)
        ct = int(getattr(um, "candidates_token_count", 0) or 0)
        tt = int(getattr(um, "thoughts_token_count", 0) or 0)
        cost = cfg.estimate_cost(pt, ct + tt, 0)
        print(f"  gemini: prompt={pt} output={ct + tt} tokens  est_cost=${cost:.4f}")
    return data


# ===========================================================================
# Normalize — the clean boundary (strip empties; everything downstream assumes
# "present key = meaningful value")
# ===========================================================================

def strip_empties(d):
    """Recursively drop None / "" / [] / {} — Gemini emits these for absent
    optional fields even when they're schema-optional."""
    if isinstance(d, dict):
        out = {}
        for k, v in d.items():
            v = strip_empties(v)
            if v not in (None, "", [], {}):
                out[k] = v
        return out
    if isinstance(d, list):
        return [strip_empties(x) for x in d]
    return d


def _snake(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (name or "rule").lower()).strip("_")
    return s or "rule"


_DESC_KEYS = ("desc_contains", "desc_contains_any", "desc_contains_all",
              "exclude_if_desc_contains")


def _dehyphenate(v):
    """Turn hyphenated multi-word keywords into space-separated form so they
    match real descriptions. The LLM tends to write "every-other-month" /
    "one-time"; actual descriptions read "every other month" / "one time".
    Only hyphens BETWEEN word characters become spaces (keeps tokens like
    "1x" intact; "bd-rec" -> "bd rec")."""
    if isinstance(v, str):
        return re.sub(r"(?<=\w)-(?=\w)", " ", v)
    if isinstance(v, list):
        return [_dehyphenate(x) for x in v]
    return v


def normalize_compiled(data: dict) -> dict:
    """Strip empties, snake_case rule names, and de-hyphenate description
    keywords. Keeps plain predicate keys (the `and_` prefixing + key ordering
    is applied later, in the emitter)."""
    data = strip_empties(data)
    for bucket in ("patterns", "defaults"):
        for rule in data.get(bucket, []) or []:
            rule["name"] = _snake(rule.get("name", "rule"))
            m = rule.get("matches") or {}
            for k in _DESC_KEYS:
                if k in m:
                    m[k] = _dehyphenate(m[k])
            for sub in rule.get("sub_rules") or []:
                for k in ("if_desc_contains", "if_desc_contains_any"):
                    if k in sub:
                        sub[k] = _dehyphenate(sub[k])
    return data


# ===========================================================================
# Validation — annotation only, never mutates. Returns {rule_name: [issues]}
# plus a list of file-level (coverage) issues.
# ===========================================================================

@dataclass
class ValidationReport:
    per_rule: dict[str, list[str]] = field(default_factory=dict)
    file_level: list[str] = field(default_factory=list)

    def add(self, rule_name: str, msg: str) -> None:
        self.per_rule.setdefault(rule_name, []).append(msg)

    @property
    def flagged(self) -> int:
        return len(self.per_rule)


def _all_rules(data: dict) -> list[dict]:
    return (data.get("patterns") or []) + (data.get("defaults") or [])


def validate(data: dict, counts: DocCounts, pgs: list[str],
             codes: set[str]) -> ValidationReport:
    rep = ValidationReport()
    pg_set = set(pgs)
    seen_names: set[str] = set()

    for rule in _all_rules(data):
        name = rule.get("name", "unnamed")
        if name in seen_names:
            rep.add(name, f"duplicate rule name '{name}'")
        seen_names.add(name)

        m = rule.get("matches") or {}
        # empty / only-exclusion matches
        if not m:
            rep.add(name, "empty matches block — rule cannot be grounded")
        elif all(k in EXCLUDE_PREDICATES for k in m):
            rep.add(name, "matches has only exclusion guards — over-broad, fires on almost everything")

        # predicate validity + typing
        for k, v in m.items():
            if k not in VALID_PREDICATES:
                rep.add(name, f"unknown predicate '{k}'")
                continue
            if k in SCALAR_PREDICATES and not isinstance(v, str):
                rep.add(name, f"predicate '{k}' must be a string, got {type(v).__name__}")
            if k in LIST_PREDICATES and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                rep.add(name, f"predicate '{k}' must be a list of strings (a bare string iterates characters and breaks matching)")

        # regex compiles
        rgx = m.get("source_code_regex")
        if isinstance(rgx, str):
            try:
                re.compile(rgx)
            except re.error as e:
                rep.add(name, f"source_code_regex does not compile: {e}")

        # include/exclude contradiction (rule can never fire)
        includes = set()
        for k in INCLUDE_PREDICATES:
            v = m.get(k)
            if isinstance(v, str):
                includes.add(v.lower())
            elif isinstance(v, list):
                includes |= {str(x).lower() for x in v}
        excludes = {str(x).lower() for x in (m.get("exclude_if_desc_contains") or [])}
        overlap = includes & excludes
        if overlap:
            rep.add(name, f"include/exclude contradiction on {sorted(overlap)} — rule can never fire")

        # prefix grounding (must appear in the source_line or a glossary key)
        src = rule.get("source_line", "")
        gloss_keys = {a.get("abbr", "").lower() for a in (data.get("glossary") or [])}
        for pfx_key in ("source_code_prefix", "source_code_suffix"):
            pfx = m.get(pfx_key)
            if isinstance(pfx, str) and pfx:
                if pfx.lower() not in _norm_text(src) and pfx.lower() not in gloss_keys:
                    rep.add(name, f"{pfx_key} '{pfx}' is not stated in the doc line or glossary — verify it isn't inferred")

        # pin_pg: warn if outside catalog + allowlist
        pg = rule.get("pin_pg")
        if pg and pg_set and pg not in pg_set and pg not in PG_LABEL_ALLOWLIST:
            rep.add(name, f"pin_pg '{pg}' is not a catalog product group")
        # boost_pg_priority: STRICT (exact-matched in retrieval; wrong = silently dead)
        for bp in (rule.get("boost_pg_priority") or []):
            if pg_set and bp not in pg_set:
                rep.add(name, f"boost_pg_priority '{bp}' is not a catalog product group (silently ignored by retrieval)")

        # pin_jrp
        jrp = rule.get("pin_jrp")
        if jrp and jrp not in VALID_JRP:
            rep.add(name, f"pin_jrp '{jrp}' invalid (expected one of {sorted(VALID_JRP)})")

        # drift_alternative must be a real code
        drift = rule.get("drift_alternative")
        if drift and codes and drift not in codes:
            rep.add(name, f"drift_alternative '{drift}' is not a catalog RTX code")

        # sub_rules: exactly one discriminator each
        for i, sub in enumerate(rule.get("sub_rules") or []):
            has = [k for k in ("if_desc_contains", "if_desc_contains_any") if sub.get(k)]
            if len(has) != 1:
                rep.add(name, f"sub_rule #{i + 1} must have exactly one of if_desc_contains / if_desc_contains_any (has {len(has)})")

        # provenance: source_line should be a real doc bullet
        if src and counts.rule_lines and not any(_similar(src, rl) for rl in counts.rule_lines):
            rep.add(name, "source_line does not match any doc bullet — possible fabrication")

    # coverage (both directions)
    src_lines = [r.get("source_line", "") for r in _all_rules(data)]
    for rl in counts.rule_lines:
        if not any(_similar(rl, s) for s in src_lines):
            rep.file_level.append(f"UNCOVERED doc rule (no compiled rule claims it): \"{rl[:90]}\"")

    # glossary coverage
    emitted_abbrevs = {a.get("abbr", "").lower() for a in (data.get("glossary") or [])}
    for ab in counts.abbrev_lines:
        key = ab.split("=", 1)[0]
        first = _norm_text(key).split()
        if first and first[0] not in emitted_abbrevs:
            # only warn on the primary key token; multi-key lines (A / B = ...) are lenient
            keys_on_line = {_norm_text(k).replace(" ", "") for k in re.split(r"[/,]", key)}
            if not (keys_on_line & {a.replace(" ", "") for a in emitted_abbrevs}):
                rep.file_level.append(f"glossary bullet not captured: \"{ab[:70]}\"")

    return rep


# ===========================================================================
# Back-test (fire-rate) — optional. Reuses the real matcher via StandaloneKB.
# ===========================================================================

def backtest(data: dict, codes_path: str, tenant: str) -> dict[str, int]:
    """Return {rule_name: rows_it_fired_on} over the tenant's real source codes.
    Empty dict if the sheet can't be read."""
    try:
        import pandas as pd

        from ..kb import StandaloneKB
    except Exception:
        return {}

    path = _download_if_gcs(codes_path)
    try:
        df = pd.read_excel(path)
    except Exception as e:
        print(f"  (backtest skipped — could not read {codes_path}: {e})")
        return {}

    def _col(cands):
        for c in df.columns:
            if str(c).strip().lower() in cands:
                return c
        return None

    code_col = _col({"source_code", "code", "service_code", "item_code"})
    desc_col = _col({"source_description", "description", "desc", "name", "item_description"})
    if code_col is None and desc_col is None:
        print("  (backtest skipped — no code/description columns found)")
        return {}

    tenant_docs = {
        "code_patterns": {"patterns": data.get("patterns") or []},
        "defaults": {"defaults": data.get("defaults") or []},
        "glossary": {"abbreviations": {a["abbr"]: a["meaning"] for a in (data.get("glossary") or [])}},
    }
    kb = StandaloneKB(tenant, universal={}, tenant=tenant_docs, aliases=[])

    fires: dict[str, int] = {}
    for _, row in df.iterrows():
        code = str(row[code_col]) if code_col is not None else ""
        desc = str(row[desc_col]) if desc_col is not None else ""
        match_text = f"{desc} {kb.expand_text(desc)}"
        for hit in kb.evaluate(code, match_text):
            base = hit.name.split(".", 1)[0]   # collapse sub_rule hits to the parent
            fires[base] = fires.get(base, 0) + 1
    fires["__rows__"] = len(df)
    return fires


# ===========================================================================
# Emitter — hand-rolled, style-matched, with inline # REVIEW comments.
# ===========================================================================

def _yaml_val(v) -> str:
    """Serialize a scalar/list VALUE with correct YAML quoting (delegated to
    PyYAML so bool-coercible strings like 'no'/'yes' get quoted).

    Wrap in a list and strip the outer brackets: this avoids the ``...``
    document-end marker PyYAML appends to a bare top-level scalar, and gives
    correct flow-style rendering + quoting for both scalars and lists.
    """
    s = yaml.safe_dump([v], default_flow_style=True, allow_unicode=True,
                       sort_keys=False, width=10_000).strip()
    return s[1:-1].strip()  # drop the wrapping [ ]


def _written_matches(m: dict) -> dict:
    """Canonical stored form of a matches block: ordered, first predicate plain,
    the rest `and_`-prefixed (mirrors hand-authored KB style)."""
    keys = [k for k in MATCH_ORDER if k in m] + [k for k in m if k not in MATCH_ORDER]
    out: dict = {}
    for i, k in enumerate(keys):
        out[k if i == 0 else f"and_{k}"] = m[k]
    return out


def _written_rule(rule: dict) -> dict:
    """The exact dict the emitted YAML for one rule round-trips to (KB fields
    only — drops tooling-only `source_line` / `family`)."""
    out: dict = {}
    for k in RULE_KEY_ORDER:
        if k not in rule:
            continue
        if k == "matches":
            out["matches"] = _written_matches(rule["matches"])
        elif k == "sub_rules":
            out["sub_rules"] = [dict(s) for s in rule["sub_rules"]]
        else:
            out[k] = rule[k]
    return out


def _emit_rule(rule: dict, issues: list[str], fire: int | None, rows: int | None) -> str:
    lines: list[str] = []
    for msg in issues:
        lines.append(f"  # REVIEW: {msg}")
    if fire is not None:
        if fire == 0:
            lines.append(f"  # REVIEW: never fires on {rows} source rows")
        elif rows and fire > 0.6 * rows:
            lines.append(f"  # REVIEW: over-broad — fires on {fire}/{rows} source rows")
        else:
            lines.append(f"  # fires on {fire}/{rows} source rows")

    w = _written_rule(rule)
    lines.append(f"  - name: {_yaml_val(w['name'])}")
    if "description" in w:
        lines.append("    description: >")
        desc = " ".join(str(w["description"]).split())
        for chunk in _wrap(desc, 74):
            lines.append(f"      {chunk}")
    lines.append("    matches:")
    for k, v in w["matches"].items():
        lines.append(f"      {k}: {_yaml_val(v)}")
    if "sub_rules" in w:
        lines.append("    sub_rules:")
        for sub in w["sub_rules"]:
            first = True
            for sk, sv in sub.items():
                prefix = "      - " if first else "        "
                lines.append(f"{prefix}{sk}: {_yaml_val(sv)}")
                first = False
    for k in ("pin_pg", "pin_jrp", "prefer_rtx_with_keyword",
              "boost_pg_priority", "drift_alternative", "drift_note"):
        if k in w:
            lines.append(f"    {k}: {_yaml_val(w[k])}")
    return "\n".join(lines)


def _wrap(text: str, width: int) -> list[str]:
    words, cur, out = text.split(), "", []
    for wd in words:
        if cur and len(cur) + 1 + len(wd) > width:
            out.append(cur); cur = wd
        else:
            cur = f"{cur} {wd}".strip()
    if cur:
        out.append(cur)
    return out or [""]


def _emit_bucket(rules: list[dict], top_key: str, rep: ValidationReport,
                 fires: dict[str, int], header: str) -> str:
    """Emit one file (code_patterns.yaml / defaults.yaml)."""
    ran = bool(fires) and "__rows__" in fires   # did a back-test actually run?
    rows = fires.get("__rows__") if ran else None
    parts = [header, "", f"{top_key}:", ""]

    # group by family, preserving first-appearance order
    order: list[str] = []
    groups: dict[str, list[dict]] = {}
    for r in rules:
        fam = r.get("family") or "Rules"
        if fam not in groups:
            groups[fam] = []; order.append(fam)
        groups[fam].append(r)

    ordered: list[dict] = []
    for fam in order:
        parts.append(f"  # {'=' * 66}")
        parts.append(f"  # {fam}")
        parts.append(f"  # {'=' * 66}")
        for r in groups[fam]:
            # If a back-test ran, a rule absent from `fires` fired on 0 rows.
            fire = fires.get(r["name"], 0) if ran else None
            parts.append(_emit_rule(r, rep.per_rule.get(r["name"], []), fire, rows))
            parts.append("")
            ordered.append(r)
    text = "\n".join(parts).rstrip() + "\n"

    # round-trip correctness net (whitespace-tolerant on folded descriptions).
    # Target uses the SAME family-grouped order the text is emitted in.
    target = {top_key: [_written_rule(r) for r in ordered]}
    _assert_roundtrip(text, target)
    return text


def _canon(x):
    if isinstance(x, dict):
        return {k: _canon(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_canon(v) for v in x]
    if isinstance(x, str):
        return " ".join(x.split())
    return x


def _assert_roundtrip(text: str, target: dict) -> None:
    loaded = yaml.safe_load(text)
    assert _canon(loaded) == _canon(target), (
        "emitter drifted from data — round-trip mismatch")


def emit_yaml(data: dict, rep: ValidationReport, fires: dict[str, int],
              docname: str) -> dict[str, str]:
    """Return {filename: text} for the non-empty buckets."""
    files: dict[str, str] = {}
    banner = (
        f"# Compiled from {docname} by compile_rules "
        f"(ADVISORY-GRADE: no code pins — retrieval + LLM resolve exact codes).\n"
        f"# Review the # REVIEW flags below, then --apply. Not a tuned KB."
    )
    if rep.file_level:
        banner += "\n#\n# COVERAGE / DOC ISSUES:\n" + "\n".join(
            f"#   - {m}" for m in rep.file_level)

    if data.get("patterns"):
        files["code_patterns.yaml"] = _emit_bucket(
            data["patterns"], "patterns", rep, fires, banner)
    if data.get("defaults"):
        files["defaults.yaml"] = _emit_bucket(
            data["defaults"], "defaults", rep, fires, banner)
    if data.get("glossary"):
        gl = {a["abbr"]: str(a["meaning"]).lower() for a in data["glossary"]}
        lines = [f"# Tenant glossary compiled from {docname}.", "", "abbreviations:"]
        for k, v in gl.items():
            lines.append(f"  {_yaml_val(k)}: {_yaml_val(v)}")
        text = "\n".join(lines) + "\n"
        _assert_roundtrip(text, {"abbreviations": gl})
        files["glossary.yaml"] = text
    return files


def emit_report(data: dict, rep: ValidationReport, fires: dict[str, int],
                docname: str, tenant: str) -> str:
    """A human-readable review sheet for the staged KB.

    The reviewer decides whether to promote staging -> live. Without this they'd
    have to read Cloud Run logs to find out what was flagged, which in practice
    means they don't read it at all.
    """
    rules = _all_rules(data)
    n_pat = len(data.get("patterns") or [])
    n_def = len(data.get("defaults") or [])
    n_gl = len(data.get("glossary") or [])

    L = [
        f"# Compiled KB review — {tenant}",
        "",
        f"Source doc: `{docname}`",
        "",
        "**Advisory-grade.** These rules carry no RTX code pins — the doc contains no",
        "codes, so a pin would be a guess, and a wrong pin overrides retrieval AND the",
        "LLM. Rules narrow to a family (`pin_pg`) and billing class (`pin_jrp`); the",
        "engine still resolves the exact code.",
        "",
        "| | |",
        "|---|---|",
        f"| Patterns | {n_pat} |",
        f"| Defaults | {n_def} |",
        f"| Glossary | {n_gl} |",
        f"| Rules flagged for review | **{rep.flagged}** |",
        f"| Coverage / doc issues | **{len(rep.file_level)}** |",
        "",
    ]

    if rep.file_level:
        L += ["## Coverage / doc issues", "",
              "These mean the compiler and the doc disagree about what's in the doc — "
              "read before trusting the rule count.", ""]
        L += [f"- {m}" for m in rep.file_level] + [""]

    if rep.per_rule:
        L += ["## Flagged rules", "",
              "Each of these compiled, but something about it is suspect. Fix or delete "
              "before promoting.", ""]
        for name, msgs in rep.per_rule.items():
            L.append(f"**`{name}`**")
            L += [f"  - {m}" for m in msgs]
            L.append("")

    if fires:
        dead = [r.get("name") for r in rules if fires.get(r.get("name", ""), 0) == 0]
        L += ["## Backtest — how often each rule actually fires", "",
              "Fired against the tenant's real service codes. A rule firing on 0 rows is "
              "dead weight; one firing on a large share of the sheet is probably too broad "
              "and will bulldoze rows retrieval would have gotten right.", "",
              "| Rule | Rows fired |", "|---|---|"]
        for r in sorted(rules, key=lambda x: -fires.get(x.get("name", ""), 0)):
            nm = r.get("name", "unnamed")
            L.append(f"| `{nm}` | {fires.get(nm, 0)} |")
        L.append("")
        if dead:
            L += [f"> **{len(dead)} rule(s) never fire:** " +
                  ", ".join(f"`{d}`" for d in dead) +
                  " — either the matcher is wrong or the doc describes codes this "
                  "standalone doesn't actually use.", ""]
    else:
        L += ["## Backtest", "",
              "_Not run_ — pass `--backtest <codes.xlsx>` to see how often each rule fires "
              "against the tenant's real service codes. Strongly recommended before promoting.",
              ""]

    L += ["## Promoting", "",
          "Promotion is deliberate and manual — nothing here reaches a live KB on its own.",
          "Review the YAML, then copy `kb_staging/<tenant>/` over `kb/<tenant>/`.", ""]
    return "\n".join(L)


# ===========================================================================
# Write out (staging by default; --apply promotes; refuse to clobber a hand KB)
# ===========================================================================

def write_out(files: dict[str, str], tenant: str, *, apply: bool,
              force: bool, cloud: bool) -> str:
    tenant = validate_tenant(tenant)
    if cloud:
        from google.cloud import storage

        from .config import get_config
        # Use the SAME bucket the rest of the pipeline reads the KB from
        # (GCS_DATA_BUCKET via config), not a bespoke DATA_BUCKET env var —
        # otherwise --cloud silently writes to a different (or nonexistent) bucket.
        cfg = get_config()
        cfg_bucket = cfg.data_bucket
        sub = "kb" if apply else "kb_staging"
        cl = storage.Client(project=cfg.project)
        if apply and not force:
            existing = list(cl.list_blobs(cfg_bucket, prefix=f"kb/{tenant}/", max_results=1))
            if existing:
                raise SystemExit(
                    f"REFUSING --apply: gs://{cfg_bucket}/kb/{tenant}/ already exists "
                    f"(overwriting a hand-authored KB deletes its code pins). Use --force to override.")
        for fn, content in files.items():
            cl.bucket(cfg_bucket).blob(f"{sub}/{tenant}/{fn}").upload_from_string(content)
        return f"gs://{cfg_bucket}/{sub}/{tenant}/"

    # Resolve the live KB dir the SAME way the pipeline reads it (honors KB_DIR;
    # cwd-independent) so the overwrite guard can't be dodged by running from a
    # different directory.
    from ..kb import _kb_dir
    live_dir = _kb_dir() / tenant
    out_dir = live_dir if apply else (Path("staging_kb") / tenant)
    if apply and not force and live_dir.exists() and any(live_dir.glob("*.yaml")):
        raise SystemExit(
            f"REFUSING --apply: {live_dir}/ already exists (overwriting a "
            f"hand-authored KB deletes its code pins). Use --force to override.")
    out_dir.mkdir(parents=True, exist_ok=True)
    for fn, content in files.items():
        (out_dir / fn).write_text(content)
    return str(out_dir) + "/"


# ===========================================================================
# Orchestration
# ===========================================================================

def compile_doc(doc: str, tenant: str, *, model_name: str | None = None,
                backtest_path: str | None = None) -> tuple[dict, ValidationReport, dict]:
    """Pure-ish pipeline: doc -> (normalized data, validation report, fire counts).
    Separated from I/O so tests can drive it."""
    lines = read_doc(doc)
    counts = count_expected(lines)
    pgs, codes = load_catalog()

    raw = compile_with_gemini("\n".join(lines), pgs, model_name=model_name)
    data = normalize_compiled(raw)
    rep = validate(data, counts, pgs, codes)
    fires = backtest(data, backtest_path, tenant) if backtest_path else {}
    return data, rep, fires


def discover_backtest(tenant: str) -> str | None:
    """The tenant's own service-code sheet in the bucket, if it's there.

    Without a backtest the review sheet can only say "these rules parsed" — it
    can't say whether any of them actually FIRE. That's the difference between a
    report a reviewer can act on and one they ignore. The tenant's unmapped sheet
    is exactly the right corpus and it's already in the bucket by convention, so
    use it rather than making the analyst supply one.
    """
    try:
        from google.cloud import storage

        from .config import get_config
        cfg = get_config()
        uri = f"unmapped/{tenant}_unmapped.xlsx"
        blob = storage.Client(project=cfg.project).bucket(cfg.data_bucket).blob(uri)
        if blob.exists():
            return f"gs://{cfg.data_bucket}/{uri}"
        print(f"  (no backtest corpus at gs://{cfg.data_bucket}/{uri} — "
              f"report will have no fire counts)")
    except Exception as e:      # never let a missing corpus fail the compile
        print(f"  (backtest discovery skipped: {e})")
    return None


def run_compile(doc: str, tenant: str, *, apply: bool = False, force: bool = False,
                cloud: bool = False, backtest_path: str | None = None,
                model_name: str | None = None) -> str:
    """doc -> validated KB YAML on disk/GCS. Returns the destination.

    The single orchestration entry point, shared by `cli.py compile` and this
    module's __main__, so the deployed Cloud Run Job and a local run take the
    exact same path.
    """
    tenant = validate_tenant(tenant)
    # In the triggered path nobody passes --backtest, so fall back to the tenant's
    # own sheet in the bucket. A report with no fire counts can't tell a reviewer
    # whether a rule is dead or over-broad, which is most of what they need.
    if backtest_path is None and cloud:
        backtest_path = discover_backtest(tenant)
    data, rep, fires = compile_doc(doc, tenant, model_name=model_name,
                                   backtest_path=backtest_path)
    docname = os.path.basename(doc)
    files = emit_yaml(data, rep, fires, docname)
    if not files:
        raise SystemExit(
            f"compiled nothing from {docname}: no patterns, defaults or glossary. "
            f"Check the doc uses the expected section headings.")
    # The review sheet is for whoever decides to promote, so it belongs with the
    # staged copy — not inside a live KB directory.
    if not apply:
        files = {**files, "REPORT.md": emit_report(data, rep, fires, docname, tenant)}
    dest = write_out(files, tenant, apply=apply, force=force, cloud=cloud)

    n_pat = len(data.get("patterns") or [])
    n_def = len(data.get("defaults") or [])
    n_gl = len(data.get("glossary") or [])
    print(f"\ntenant={tenant}  patterns={n_pat}  defaults={n_def}  glossary={n_gl}  "
          f"flagged={rep.flagged}  coverage_issues={len(rep.file_level)}")
    for m in rep.file_level:
        print(f"  ! {m}")
    print(f"written to {dest}  "
          f"({'APPLIED to live KB' if apply else 'STAGED — review REPORT.md, then promote'})")
    return dest


def main() -> None:
    import argparse
    p = argparse.ArgumentParser(
        prog="compile_rules",
        description="Compile an analyst rule-doc into tenant KB YAML (advisory-grade, no code pins).")
    p.add_argument("doc", help="Rule doc (.docx/.md/.txt), local path or gs:// URI")
    p.add_argument("tenant", help="Standalone slug, e.g. schendel (need not exist yet)")
    p.add_argument("--apply", action="store_true",
                   help="Write to the LIVE KB instead of staging (refuses to clobber "
                        "an existing KB unless --force)")
    p.add_argument("--force", action="store_true",
                   help="With --apply, overwrite an existing KB (deletes its code pins)")
    p.add_argument("--backtest", dest="backtest_path", default=None, metavar="codes.xlsx",
                   help="Fire the compiled rules against this tenant's real service "
                        "codes and report per-rule hit counts")
    p.add_argument("--cloud", action="store_true", help="Read/write via GCS")
    p.add_argument("--model", dest="model_name", default=None, help="Override the Gemini model id")
    a = p.parse_args()
    run_compile(a.doc, a.tenant, apply=a.apply, force=a.force, cloud=a.cloud,
                backtest_path=a.backtest_path, model_name=a.model_name)


if __name__ == "__main__":
    main()
