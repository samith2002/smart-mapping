"""Step 4 — re-rank with Gemini and produce a structured decision.

The model sees:
  - source row (standalone, code, description, class)
  - the likely Category (a prior — a soft ranking boost, NOT a filter)
  - top RTX candidates (ranked over the FULL catalog)
  - nearest labeled exemplars (same standalone weighted higher)
  - glossary excerpt + HowTo rules

It returns a single JSON object: rtx_code, pattern tag, rationale,
self-rated confidence.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

from dotenv import load_dotenv
from google.genai.errors import APIError

from .kb import RuleHit
from .normalize import NormalizedInput
from .retrieve import Exemplar, RtxCandidate

load_dotenv()

# Retry policy for transient Vertex AI errors (429 quota / 503) AND hung calls.
_MAX_RETRIES = 5
_BACKOFF_BASE = 2.0        # seconds: 2, 4, 8, 16 between attempts
# Per-request timeout (ms). Without it, a Gemini call that hangs (connection
# open, no response) blocks the whole sequential batch forever — this actually
# stalled a run for ~50 min on a single row. A rerank call normally finishes in
# seconds; 120s is a generous ceiling before we treat it as hung and retry.
_REQUEST_TIMEOUT_MS = 120_000

# Timeout exceptions raised under google-genai's httpx transport. Imported
# defensively so a missing httpx never breaks the import.
try:
    import httpx as _httpx
    _TIMEOUT_ERRORS: tuple = (_httpx.TimeoutException,)
except Exception:
    _TIMEOUT_ERRORS = ()


PATTERN_TAGS = (
    "direct_match",
    "family_inheritance",
    "default_bucket",
    "branch_inconsistent",
    "analyst_drift",
    "gap",
)


@dataclass
class RerankResult:
    rtx_code: str
    pattern: str
    model_confidence: float       # 0..1 self-rated by LLM
    rationale: str
    raw_response: str
    # Token usage from the Gemini response's usage_metadata (counts only — the
    # API never returns cost). output_tokens already folds in thought tokens
    # (Gemini-3 Flash is a thinking model; thoughts bill at the output rate).
    prompt_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    total_tokens: int = 0


SYSTEM_INSTRUCTIONS = """You are a domain expert in pest-control service-code mapping for RTX.

RTX is a parent company acquiring standalone pest companies (Greg, Cooper, Assured, etc.).
Each standalone has its own service codes that must be normalized to RTX codes.

Your job: pick the single best RTX Service Code for the input row, given the
retrieved candidates and exemplars. Output strict JSON only.

How analysts think (essential rules):
- RTX is intentionally coarser than standalone codes. Source rows with
  modality detail (vehicle-mounted, backpack, larvicide vs adulticide) usually
  collapse to a single parent RTX code. This is INTENTIONAL — not a fallback.
- Codes with -1, -2, -3 suffixes from the same stem are a FAMILY. All siblings
  should usually map to the same RTX code. Look at exemplars from the same
  family before deciding.
- "Initial" prefixed codes (IN*, INM*) often map differently from recurring
  siblings. "Initial + modality" often maps to PEST INITIAL SERVICE,
  but "Initial + program identity" (Plus, Premium) often keeps the pest type.
- HowTo rules of thumb (apply with caution — exemplars override):
    * "Maintenance" -> Recurring class
    * "One Time", "1x", "1 Time", "Special" -> Job class
    * "Merchandise" / product -> Product class
    * Application/Treatment is ambiguous — check exemplars.
- Bank fees, NSF charges, adjustments without a real RTX code map to that
  standalone's default bucket (often General Pest Corrective) — emit
  pattern=default_bucket with low confidence.

Pattern tags (pick exactly one):
- direct_match: RTX has a code that semantically matches.
- family_inheritance: matched because siblings in the source family map here.
- default_bucket: no real RTX fit; using standalone's fallback bucket.
- branch_inconsistent: similar concepts mapped differently across standalones;
  flag for review.
- analyst_drift: a more specific RTX code exists but historical mappings used
  a generic one; recommend the better code but note the historical choice.
- gap: no RTX code fits well; needs new RTX code or stakeholder review.

Return STRICT JSON in this shape:
{
  "rtx_code": "string (must be one of the candidate codes or from exemplars)",
  "pattern": "one of: direct_match|family_inheritance|default_bucket|branch_inconsistent|analyst_drift|gap",
  "model_confidence": 0.0,
  "rationale": "1-3 sentences explaining the choice in plain English"
}
No prose outside the JSON.
"""


def _candidate_block(cands: list[RtxCandidate]) -> str:
    if not cands:
        return "(none)"
    return "\n".join(
        f"- {c.rtx_code} | {c.rtx_description} | "
        f"{c.category} / {c.product_group} / {c.service_line} | class {c.rtx_class}"
        for c in cands
    )


def _exemplar_block(exs: list[Exemplar]) -> str:
    if not exs:
        return "(none)"
    return "\n".join(
        f"- [{e.standalone}] {e.source_code} \"{e.source_description}\" "
        f"-> {e.rtx_code} ({e.rtx_description}) | "
        f"{e.product_group} / {e.service_line} / {e.rtx_class}"
        for e in exs
    )


def _kb_rules_block(hits: list[RuleHit]) -> str:
    if not hits:
        return "(no domain rules matched this row)"
    lines = []
    for h in hits:
        bits = [f"- [{h.source}] {h.name}: {h.description.strip()[:140]}"]
        if h.suggested_rtx_code:
            bits.append(f"    suggested RTX code: {h.suggested_rtx_code}")
        if h.suggested_pg:
            bits.append(f"    suggested Product Group: {h.suggested_pg}")
        if h.suggested_jrp:
            bits.append(f"    suggested J/R/P: {h.suggested_jrp}")
        if h.drift_alternative:
            bits.append(
                f"    drift alternative: '{h.drift_alternative}' — "
                f"{h.drift_note or 'a more specific RTX code is available'}"
            )
        lines.append("\n".join(bits))
    return "\n".join(lines)


def _rate_block(rate) -> str:
    """Amy's 12-month Job/Contract split as a service-type (J/R) constraint plus
    the hard 'initial' rule. Returns '' when the row carries no rate signal, so
    the prompt is byte-identical for non-Phase-3 rows."""
    if rate is None:
        return ""
    parts: list[str] = []
    if rate.has_data:
        lob = "Recurring (R)" if rate.lob_suffix == "R" else "Job / one-time (J)"
        strength = ("STRONG — treat the class as a REQUIREMENT unless the description clearly contradicts it"
                    if rate.is_strong else "weak — use only as a tie-breaker")
        parts.append(
            f"Over the last 12 months ({rate.count} records) this code booked as "
            f"Job {rate.job*100:.1f}% / Initial {rate.initial*100:.1f}% / Contract {rate.contract*100:.1f}%. "
            f"Dominant = {rate.dominant} -> the chosen RTX code's class should end in "
            f"'{rate.lob_suffix}' [{lob}]. This split is {strength}."
        )
    if rate.force_initial:
        parts.append(
            "The description contains the word 'initial' -> the chosen code MUST be an Initial "
            "code (a first-service / 'Initial' code, which is J-class), REGARDLESS of the split "
            "above. If there is no pest-specific Initial code, use a generic Initial code; NEVER "
            "map it to a Maintenance/Recurring (R) code, and never map a termite service to a pest code."
        )
    if not parts:
        return ""
    return ("\nSERVICE-TYPE HISTORY (12-month split — Amy's rule):\n"
            + "\n".join("- " + p for p in parts) + "\n")


def build_prompt(
    norm: NormalizedInput,
    category: str,
    rtx_candidates: list[RtxCandidate],
    exemplars: list[Exemplar],
    rule_hits: list[RuleHit] | None = None,
) -> str:
    rule_hits = rule_hits or []
    return f"""INPUT ROW
- standalone: {norm.standalone}
- source_code: {norm.source_code}
- source_description: {norm.source_description}
- source_class: {norm.source_class or '(none)'}
- prefix_tag: {norm.prefix_tag or '(none)'}
- suffix_tag: {norm.suffix_tag or '(none)'}
- family_stem: {norm.family_stem or '(none)'}
- normalized_text: {norm.normalized_text}
{_rate_block(norm.rate)}
LIKELY CATEGORY (a prior, not a filter — candidates may fall outside it): {category}

DOMAIN RULES THAT MATCHED THIS ROW (written by analysts who know this standalone):
{_kb_rules_block(rule_hits)}

RTX CANDIDATES (top matches over the full catalog; category + KB boosts already applied to ranking):
{_candidate_block(rtx_candidates)}

LABELED EXEMPLARS (previous mappings; same-standalone weighted higher):
{_exemplar_block(exemplars)}

How to combine these signals (in priority order):
1. STRONGEST SIGNAL — a domain rule with an explicit "suggested RTX code".
   These are precise mappings written by an analyst who knows how this
   standalone codes its services. When such a rule fires, you MUST choose its
   suggested code UNLESS the source description clearly describes a DIFFERENT
   service than the rule assumes (e.g. the rule is for "heat" but the row is
   "chemical"). Do NOT override it merely because another catalog candidate
   looks textually similar or is a sibling code — the analyst already
   considered those. If you do follow the rule, set pattern=direct_match (or
   family_inheritance) and high model_confidence.
2. If a rule has a drift_alternative, the analyst convention may have used a
   generic code when a more specific one exists. Pick the convention if
   exemplars agree, but tag pattern=analyst_drift and mention the alternative.
3. Same-standalone exemplars are stronger evidence than cross-tenant ones.
4. Rules that only suggest a Product Group / J-R-P (no specific code) are
   guidance for narrowing, not a final answer — use them to pick among the
   RTX candidates.
5. If no signal converges, pick the closest candidate, set pattern=gap and a
   low model_confidence so the row is flagged for review.

Pick the best RTX code and return the JSON object specified."""


def _parse_json(text: str) -> dict:
    """Pull the answer object out of the model's reply.

    The model does NOT reliably return exactly one bare object, even with
    response_mime_type=json: it can wrap the reply in a ```json fence, or emit a
    second object after the first. The old matcher was a GREEDY `\\{.*\\}`, which
    spans the first `{` to the LAST `}` — so on two objects it handed json.loads
    both at once and died with "Extra data: line N". That silently errored
    **20 of 81 rows** on the assured-run1-cold tenant run (every other row cost a
    full LLM call and was then thrown away).

    So decode objects one at a time and take the first that actually carries an
    answer, rather than assuming the reply is well-formed.
    """
    s = text.strip()
    if s.startswith("```"):                       # ```json … ```
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```\s*$", "", s)

    dec = json.JSONDecoder()
    first: dict | None = None
    i = s.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(s, i)       # parses ONE value, ignores the rest
        except ValueError:
            break
        if isinstance(obj, dict):
            if "rtx_code" in obj:
                # We recovered, but say so: we never captured WHY the model emits
                # a malformed reply (the raw text was lost on the rows that
                # errored). Surfacing it means the next run answers the question
                # instead of us guessing.
                if s[end:].strip():
                    print(f"  NOTE: model reply had trailing content after the "
                          f"answer ({len(s) - end} chars) — recovered. "
                          f"Trailing starts: {s[end:].strip()[:120]!r}")
                return obj
            if first is None:
                first = obj
        i = s.find("{", max(end, i + 1))

    if first is not None:                         # no rtx_code anywhere; let the
        return first                              # caller's .get() defaults apply
    raise ValueError(f"No JSON object found in response: {text[:200]}")


def rerank(
    norm: NormalizedInput,
    category: str,
    rtx_candidates: list[RtxCandidate],
    exemplars: list[Exemplar],
    rule_hits: list[RuleHit] | None = None,
    *,
    model_name: str | None = None,
) -> RerankResult:
    # Vertex AI Gemini via the google-genai SDK — auth is IAM (ADC / runtime
    # service account), no API key. (Replaces the deprecated vertexai SDK.)
    from google import genai
    from google.genai import types

    from .gcp.config import get_config

    cfg = get_config()
    # Gemini 3 is served from the global endpoint (not regional us-central1 yet).
    # http_options carries the per-request timeout so a hung call aborts instead
    # of blocking the batch.
    client = genai.Client(
        vertexai=True, project=cfg.project, location=cfg.gemini_location,
        http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
    )

    prompt = build_prompt(norm, category, rtx_candidates, exemplars, rule_hits)
    gen_config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTIONS,
        temperature=0.1,
        response_mime_type="application/json",
    )
    # Retry transient failures — 429 rate-limit / quota, 503, AND a timed-out
    # (hung) call — with exponential backoff, so neither a momentary spike nor a
    # single stuck request fails or freezes the whole batch. Anything else raises.
    resp = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = client.models.generate_content(
                model=model_name or cfg.gemini_model,
                contents=prompt,
                config=gen_config,
            )
            break
        except Exception as e:
            code = getattr(e, "code", None)
            is_timeout = isinstance(e, _TIMEOUT_ERRORS) or "timeout" in type(e).__name__.lower()
            # 429 quota, 503 unavailable, 504 server deadline, or a client-side
            # timeout — all transient; retry with backoff. Anything else raises.
            if not (code in (429, 503, 504) or is_timeout) or attempt == _MAX_RETRIES - 1:
                raise
            time.sleep(_BACKOFF_BASE * (2 ** attempt))
    raw = (resp.text if resp else "") or ""
    data = _parse_json(raw)

    # Token usage — straight from the response, no extra call. Thought tokens
    # (Gemini-3 Flash thinking) are separate and bill at the output rate, so
    # fold them into output_tokens for cost; total stays the API's own total.
    um = getattr(resp, "usage_metadata", None)
    prompt_tokens = int(getattr(um, "prompt_token_count", 0) or 0)
    cand_tokens = int(getattr(um, "candidates_token_count", 0) or 0)
    thought_tokens = int(getattr(um, "thoughts_token_count", 0) or 0)
    total_tokens = int(getattr(um, "total_token_count", 0) or 0)

    return RerankResult(
        rtx_code=str(data.get("rtx_code", "")).strip(),
        pattern=str(data.get("pattern", "direct_match")).strip(),
        model_confidence=float(data.get("model_confidence", 0.0)),
        rationale=str(data.get("rationale", "")).strip(),
        raw_response=raw,
        prompt_tokens=prompt_tokens,
        output_tokens=cand_tokens + thought_tokens,
        thought_tokens=thought_tokens,
        total_tokens=total_tokens,
    )


if __name__ == "__main__":
    from .category import pin_category
    from .normalize import normalize
    from .retrieve import get_retriever

    r = get_retriever()
    samples = [
        ("greg", "MSQ-2", "Vehicle Mounted Adulticide Application", None),
        ("greg", "NSF1", "Bank Charges for NSF Check - First Run", None),
        ("greg", "CLEAN", "Clean Out", None),
        ("assured", "BBCRYO", "Cryo BB Treatment", "SPECIAL SERVICE - BED BUGS"),
    ]
    for standalone, code, desc, klass in samples:
        n = normalize(standalone=standalone, source_code=code,
                      source_description=desc, source_class=klass)
        cp = pin_category(n)
        cands = r.rtx_top_k(n, cp.category, k=8)
        exs = r.exemplars_top_k(n, k=6)
        result = rerank(n, cp.category, cands, exs)
        print(f"\n{code}: {desc}")
        print(f"  → {result.rtx_code}  [{result.pattern}, conf {result.model_confidence:.2f}]")
        print(f"  rationale: {result.rationale}")
