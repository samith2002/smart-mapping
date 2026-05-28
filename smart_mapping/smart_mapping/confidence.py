"""Step 6 — composite confidence score and escalation decision."""

from __future__ import annotations

from dataclasses import dataclass

from .category import CategoryPick
from .jrp import JrpResult
from .normalize import NormalizedInput
from .rerank import RerankResult
from .retrieve import Exemplar, RtxCandidate


# Thresholds — tunable after we have eval data.
AUTO_ACCEPT_THRESHOLD = 0.80
HARD_REVIEW_THRESHOLD = 0.50


@dataclass
class ConfidenceReport:
    confidence: float          # 0..1
    escalate: bool             # True = needs human review
    components: dict[str, float]
    notes: list[str]


def _exemplar_consensus(
    chosen_rtx: str,
    exemplars: list[Exemplar],
    same_standalone: str,
    top_n: int = 4,
) -> tuple[float, str]:
    """Fraction of top-N exemplars that agree with the chosen RTX code,
    weighted toward the same standalone."""
    if not exemplars:
        return 0.0, "no exemplars"
    top = exemplars[:top_n]
    same_std_top = [e for e in top if e.standalone.lower() == (same_standalone or "").lower()]
    pool = same_std_top if same_std_top else top
    agree = sum(1 for e in pool if e.rtx_code == chosen_rtx)
    frac = agree / len(pool)
    label = ("same-standalone " if same_std_top else "") + f"{agree}/{len(pool)} agree"
    return frac, label


def _rtx_retrieval_strength(
    chosen_rtx: str,
    candidates: list[RtxCandidate],
) -> tuple[float, str]:
    """Did the RTX retriever surface the chosen code, and how strongly?"""
    if not candidates:
        return 0.0, "no candidates"
    for i, c in enumerate(candidates):
        if c.rtx_code == chosen_rtx:
            rank_score = max(0.2, 1.0 - 0.1 * i)
            return rank_score * max(c.score, 0.2), f"chosen ranked #{i+1} (score {c.score:.2f})"
    return 0.0, "chosen not in RTX candidates"


def score_confidence(
    norm: NormalizedInput,
    category: CategoryPick,
    candidates: list[RtxCandidate],
    exemplars: list[Exemplar],
    rerank: RerankResult,
    jrp: JrpResult,
) -> ConfidenceReport:
    notes: list[str] = []
    parts: dict[str, float] = {}

    parts["category"] = category.confidence
    if category.confidence < 0.5:
        notes.append(f"low category lock confidence ({category.confidence:.2f})")

    rtx_strength, rtx_label = _rtx_retrieval_strength(rerank.rtx_code, candidates)
    parts["rtx_retrieval"] = rtx_strength
    notes.append(f"RTX retrieval: {rtx_label}")

    exem_frac, exem_label = _exemplar_consensus(
        rerank.rtx_code, exemplars, norm.standalone)
    parts["exemplar_consensus"] = exem_frac
    notes.append(f"exemplar consensus: {exem_label}")

    parts["llm"] = max(0.0, min(1.0, rerank.model_confidence))

    parts["jrp_consistency"] = 0.6 if jrp.conflict else (1.0 if jrp.jrp else 0.5)
    if jrp.conflict:
        notes.append(f"J/R/P conflict: rule={jrp.rule_jrp}, rtx={jrp.rtx_jrp}")

    # Pattern-based modifier
    pattern_modifier = {
        "direct_match": 0.00,
        "family_inheritance": +0.05,   # strong signal when family agrees
        "default_bucket": -0.20,       # this is by definition not a real match
        "branch_inconsistent": -0.15,  # surface for review
        "analyst_drift": -0.05,        # not wrong, but worth noting
        "gap": -0.25,                  # no real RTX fit
    }.get(rerank.pattern, 0.0)

    # Weighted composite. Exemplar consensus is the strongest single signal,
    # because that's what tells us how the analyst actually maps.
    weights = {
        "category": 0.10,
        "rtx_retrieval": 0.15,
        "exemplar_consensus": 0.40,
        "llm": 0.25,
        "jrp_consistency": 0.10,
    }
    base = sum(parts[k] * weights[k] for k in weights)
    final = max(0.0, min(1.0, base + pattern_modifier))

    escalate = (
        final < HARD_REVIEW_THRESHOLD
        or rerank.pattern in ("branch_inconsistent", "gap")
        or jrp.conflict
    )

    parts["pattern_modifier"] = pattern_modifier
    parts["final"] = final

    return ConfidenceReport(
        confidence=final,
        escalate=escalate,
        components=parts,
        notes=notes,
    )
