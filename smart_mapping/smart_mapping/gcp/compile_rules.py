"""Compile an analyst rule-doc (.docx, plain English) into tenant KB YAML.

Hybrid: deterministic extraction for the structured bits (recurring/one-time,
product group, exclusions, abbreviation->prefix), with an optional Gemini pass
to refine fuzzy lines. Output is written to a STAGING dir for human review by
default; `--apply` writes straight into kb/<tenant>/.

  python -m smart_mapping.gcp.compile_rules <doc.docx> <tenant> [--apply]

Guardrails: nothing here auto-updates the live KB. The flow is
  draft (deterministic + Gemini) -> validate -> (back-test) -> human approve -> apply.
"""
from __future__ import annotations

import os
import re
import sys
import zipfile
from pathlib import Path

import yaml

# ---- doc reading (lightweight; no python-docx dependency) ------------------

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
    out = []
    for para in re.split(r"</w:p>", xml):
        txt = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.DOTALL))
        txt = re.sub(r"<[^>]+>", "", txt)
        import html
        txt = html.unescape(txt).strip().lstrip("•").strip()
        if txt:
            out.append(txt)
    return out


# ---- sectioning ------------------------------------------------------------

def split_sections(lines: list[str]) -> dict:
    sec = {"abbrev": [], "rules": [], "defaults": []}
    cur = None
    for l in lines:
        low = l.lower()
        if low.startswith("company-specific abbreviation"):
            cur = "abbrev"; continue
        if low.startswith("mapping rules"):
            cur = "rules"; continue
        if low.startswith(("accounting", "non-service")):
            cur = "defaults"; continue
        if low.startswith(("company profile", "standalone-specific", "plain-english")) or "—" in l and low.endswith(")"):
            cur = None; continue
        if cur:
            sec[cur].append(l)
    return sec


def parse_abbrevs(lines: list[str]) -> dict:
    g = {}
    for l in lines:
        if "=" not in l:
            continue
        left, right = l.split("=", 1)
        # "AAR / AARC = always-active …" -> map each key on the left
        for key in re.split(r"[/,]", left):
            key = key.strip()
            if key and not key.lower().startswith("none"):
                g[key.lower()] = right.strip().lower()
    return g


# ---- deterministic field extraction ---------------------------------------

PG_HINTS = {
    "general pest": "General Pest", "subterranean": "Subterranean", "bed bug": "Bed Bug",
    "lawn": "Lawn Care", "home & bldg": "Home & Bldg Solutions", "moisture": "Home & Bldg Solutions",
    "fly": "Fly", "wildlife": "Wildlife", "bird & bat": "Bird & Bat", "hygiene": "Hygiene",
    "other termite": "Other Termite Services", "accounting": "Accounting Adjustments",
    "finance": "Accounting Adjustments", "specialty pest": "Specialty Pest",
    "stored-product": "Stored Product Pest", "mosquito": "Mosquito&Tick",
}
MODALITY = ["curative", "preventative", "preventive", "inspection", "renewal", "follow-up",
            "follow up", "heat", "reheat", "containment", "bait", "liquid", "sentricon",
            "trelona", "pretreat", "rodent", "weed", "fertilization", "monthly", "weekly",
            "quarterly", "annual", "fumigation", "exclusion", "disinfecting"]

def jrp_of(t: str) -> str | None:
    t = t.lower()
    if "finance" in t or "accounting (finance)" in t: return "F"
    if "one-time" in t or "one time" in t: return "J"
    if "recurring" in t: return "R"
    if "product" in t: return "P"
    if "discount" in t: return "D"
    return None

def pg_of(t: str) -> str | None:
    m = re.search(r"\(([^)]+)\)", t)              # explicit "(Subterranean)"
    if m and m.group(1).strip().title() not in ("Bed Bug Family",):
        cand = m.group(1).strip()
        for k, v in PG_HINTS.items():
            if k in cand.lower(): return v
    for k, v in PG_HINTS.items():
        if k in t.lower(): return v
    return None

def exclusions_of(t: str) -> list[str]:
    m = re.search(r"(?:unless|skip if|not when|does not apply if)[^.]*?[“\"']?([a-z][a-z &/-]+)", t, re.I)
    return [m.group(1).strip().strip("”\"'")] if m else []

def keywords_of(t: str) -> list[str]:
    low = t.lower()
    return [w for w in MODALITY if w in low]

def prefix_from_glossary(t: str, glossary: dict) -> str | None:
    """Reverse-glossary: if the rule phrase contains an abbreviation's meaning,
    use that abbreviation as the source-code prefix (e.g. 'trelona bait' -> TT)."""
    best = None
    for abbr, meaning in glossary.items():
        words = [w for w in re.split(r"[ /]+", meaning) if len(w) > 2]
        if words and sum(w in t.lower() for w in words) >= max(1, len(words) - 1):
            if best is None or len(abbr) > len(best):
                best = abbr
    return best.upper() if best else None


def draft_rule(line: str, glossary: dict, idx: int, is_default: bool) -> dict:
    """Deterministic draft of one rule line -> KB-rule dict (best effort)."""
    line = re.sub(r"^\[[^\]]+\]\s*", "", line)     # strip "[Accounting]" tag
    jrp = jrp_of(line); pg = pg_of(line); excl = exclusions_of(line); kws = keywords_of(line)
    prefix = prefix_from_glossary(line, glossary)
    # An exclusion term must not also sit in the include list — a rule that both
    # requires and forbids the same word can never fire. Drop the overlap.
    if excl:
        excl_low = [e.lower() for e in excl]
        kws = [w for w in kws if not any(w in e or e in w for e in excl_low)]
    matches: dict = {}
    if prefix:
        matches["source_code_prefix"] = prefix
    if kws:
        key = "and_desc_contains_all" if (prefix or len(kws) > 1) else "desc_contains"
        matches[key] = kws if key.endswith("all") else kws[0]
    if excl:
        matches["and_exclude_if_desc_contains"] = excl
    rule = {"name": f"rule_{idx}", "description": line, "matches": matches or {"desc_contains": "TODO"}}
    if pg: rule["pin_pg"] = pg
    if jrp: rule["pin_jrp"] = jrp
    if kws: rule["prefer_rtx_with_keyword"] = kws[:3]
    # Flag for LLM/human review when the draft is low-info, OR when the
    # source_code_prefix was merely *inferred* from a glossary meaning appearing
    # in the rule text — text describing a service doesn't prove the code starts
    # with that abbreviation, so that guess needs confirmation.
    rule["_needs_review"] = bool(prefix) or not (matches and (pg or jrp))
    return rule


# ---- optional Gemini refinement (graceful no-op if Vertex unavailable) -----

def gemini_refine(line: str, glossary: dict, valid_pgs: list[str]) -> dict | None:
    try:
        from .config import get_config             # deployed Vertex config
        import vertexai
        from vertexai.generative_models import GenerativeModel
    except Exception:
        return None
    try:
        s = get_config()
        vertexai.init(project=s.project, location=s.region)
        model = GenerativeModel(s.gemini_model)
        prompt = (
            "Convert this analyst rule to a KB YAML rule. Output ONLY YAML.\n"
            f"Allowed predicates: source_code_prefix, source_code_suffix, source_code_regex, "
            f"desc_contains, desc_contains_all, desc_contains_any, exclude_if_desc_contains.\n"
            f"Allowed actions: pin_pg (one of {valid_pgs}), pin_jrp (R/J/P/D/F), "
            f"prefer_rtx_with_keyword, pin_rtx_code (only if a code is explicitly named).\n"
            f"Company abbreviations: {glossary}\n"
            f"Rule: {line}\n"
        )
        txt = model.generate_content(prompt).text
        m = re.search(r"```(?:yaml)?(.*?)```", txt, re.DOTALL)
        return yaml.safe_load(m.group(1) if m else txt)
    except Exception as e:
        print(f"  (gemini refine skipped: {e})")
        return None


# ---- validation ------------------------------------------------------------

VALID_PREDICATES = {"source_code_prefix", "source_code_suffix", "source_code_regex",
                    "desc_contains", "desc_contains_all", "desc_contains_any",
                    "exclude_if_desc_contains"}

def validate(rule: dict, valid_pgs: set, valid_codes: set) -> list[str]:
    issues = []
    for k in (rule.get("matches") or {}):
        if k[4:] if k.startswith("and_") else k not in VALID_PREDICATES:
            kk = k[4:] if k.startswith("and_") else k
            if kk not in VALID_PREDICATES:
                issues.append(f"unknown predicate '{k}'")
    pg = rule.get("pin_pg")
    if pg and valid_pgs and pg not in valid_pgs:
        issues.append(f"product group '{pg}' not in RTX catalog")
    code = rule.get("pin_rtx_code")
    if code and valid_codes and code not in valid_codes:
        issues.append(f"rtx_code '{code}' does not exist")
    if rule.get("matches") == {"desc_contains": "TODO"}:
        issues.append("could not derive a match condition — needs LLM/human")
    return issues


def load_catalog():
    try:
        from ..data import load_rtx
        df = load_rtx()
        pgs = set(df["product_group"].dropna().astype(str).str.strip())
        codes = set(df["rtx_code"].astype(str).str.strip())
        return pgs, codes
    except Exception:
        return set(), set()


# ---- main ------------------------------------------------------------------

def main():
    args = sys.argv[1:]
    apply = "--apply" in args
    use_llm = "--no-llm" not in args
    cloud = "--cloud" in args
    args = [a for a in args if not a.startswith("--")]
    if len(args) < 2:
        print("usage: python -m smart_mapping.gcp.compile_rules <doc> <tenant> [--apply] [--no-llm]")
        sys.exit(1)
    doc, tenant = args[0], args[1]

    lines = read_doc(doc)
    sec = split_sections(lines)
    glossary = parse_abbrevs(sec["abbrev"])
    valid_pgs, valid_codes = load_catalog()

    patterns, defaults = [], []
    for i, line in enumerate(sec["rules"], 1):
        if not line.lower().startswith("when"):
            continue
        r = draft_rule(line, glossary, i, is_default=False)
        if use_llm and r.pop("_needs_review", False):
            ref = gemini_refine(line, glossary, sorted(valid_pgs)[:60])
            if ref: r = {"name": r["name"], "description": line, **ref}
        else:
            r.pop("_needs_review", None)
        patterns.append(r)
    for i, line in enumerate(sec["defaults"], 1):
        if not line.lower().startswith("when"):
            continue
        d = draft_rule(line, glossary, i, is_default=True); d.pop("_needs_review", None)
        defaults.append(d)

    # validate
    flagged = 0
    for r in patterns + defaults:
        issues = validate(r, valid_pgs, valid_codes)
        if issues:
            r["_issues"] = issues; flagged += 1

    # emit
    files = {}
    if glossary:
        files["glossary.yaml"] = yaml.safe_dump({"abbreviations": glossary}, sort_keys=False, allow_unicode=True)
    if patterns:
        files["code_patterns.yaml"] = yaml.safe_dump({"patterns": patterns}, sort_keys=False, allow_unicode=True)
    if defaults:
        files["defaults.yaml"] = yaml.safe_dump({"defaults": defaults}, sort_keys=False, allow_unicode=True)

    if cloud:
        from google.cloud import storage
        bucket = os.environ.get("DATA_BUCKET") or f"{os.environ.get('GCP_PROJECT','')}-data"
        sub = "kb" if apply else "kb_staging"      # staging by default; --apply -> live KB
        cl = storage.Client()
        for fn, content in files.items():
            cl.bucket(bucket).blob(f"{sub}/{tenant}/{fn}").upload_from_string(content)
        dest = f"gs://{bucket}/{sub}/{tenant}/"
    else:
        out_dir = (Path("smart_mapping/kb") / tenant) if apply else (Path("staging_kb") / tenant)
        out_dir.mkdir(parents=True, exist_ok=True)
        for fn, content in files.items():
            (out_dir / fn).write_text(content)
        dest = str(out_dir) + "/"

    print(f"tenant={tenant}  glossary={len(glossary)}  patterns={len(patterns)}  defaults={len(defaults)}  flagged={flagged}")
    print(f"written to {dest}  ({'APPLIED to live KB' if apply else 'STAGED — review then re-run with --apply'})")
    print("Next: review the YAML + _issues, back-test, then apply and `gsutil rsync` to the data bucket.")


if __name__ == "__main__":
    main()
