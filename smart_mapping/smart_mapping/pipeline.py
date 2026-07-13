"""Step 7 — pipeline driver: wire all 7 steps and emit a final mapping row."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .category import CategoryPick, pin_category
from .confidence import ConfidenceReport, score_confidence
from .jrp import JrpResult, classify_jrp
from .kb import RuleHit, get_kb
from .normalize import NormalizedInput, normalize
from .rerank import RerankResult, rerank
from .retrieve import Exemplar, Retriever, RtxCandidate, get_retriever


@dataclass
class MappingResult:
    standalone: str
    source_code: str
    source_description: str

    rtx_code: str
    rtx_description: str
    category: str
    product_group: str
    service_line: str
    jrp: str

    confidence: float
    pattern: str
    escalate: bool
    rationale: str
    notes: list[str]

    # KB findings — auditable trace of which rules fired
    rule_hits: list[RuleHit]
    drift_alternative: str | None

    # debug bundle (kept for transparency / audit)
    normalized: NormalizedInput
    category_pick: CategoryPick
    rtx_candidates: list[RtxCandidate]
    exemplars: list[Exemplar]
    rerank: RerankResult
    jrp_detail: JrpResult
    confidence_detail: ConfidenceReport

    # Per-row LLM token usage (from the Gemini rerank call). Embedding tokens are
    # tracked at the batch level via the vertex_embeddings counter, not per row.
    prompt_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def to_row(self) -> dict:
        """Compact dict for CSV / spreadsheet output."""
        return {
            "standalone": self.standalone,
            "source_code": self.source_code,
            "source_description": self.source_description,
            "rtx_code": self.rtx_code,
            "rtx_description": self.rtx_description,
            "category": self.category,
            "product_group": self.product_group,
            "service_line": self.service_line,
            "jrp": self.jrp,
            "confidence": round(self.confidence, 3),
            "pattern": self.pattern,
            "escalate": self.escalate,
            "rationale": self.rationale,
            "notes": " | ".join(self.notes),
            "rules_fired": ", ".join(h.name for h in self.rule_hits),
            "drift_alternative": self.drift_alternative or "",
        }


def _rtx_lookup(retriever: Retriever, rtx_code: str) -> dict:
    """Find the chosen RTX row in the catalog so we can echo back hierarchy."""
    df = retriever.ds.rtx
    hit = df[df["rtx_code"].astype(str).str.strip() == str(rtx_code).strip()]
    if len(hit) == 0:
        return {}
    row = hit.iloc[0]
    return {
        "rtx_description": str(row.get("rtx_description", "")),
        "category": str(row.get("category", "")),
        "product_group": str(row.get("product_group", "")),
        "service_line": str(row.get("service_line", "")),
        "rtx_class": str(row.get("rtx_class", "")),
    }


def map_row(
    *,
    standalone: str,
    source_code: str,
    source_description: str,
    source_class: str | None = None,
    retriever: Retriever | None = None,
    k_rtx: int = 8,
    k_exemplars: int = 6,
    use_exemplars: bool = True,
) -> MappingResult:
    r = retriever or get_retriever()
    kb = get_kb().for_standalone(standalone)

    # Step 1 — normalize (KB glossary applied)
    norm = normalize(
        standalone=standalone,
        source_code=source_code,
        source_description=source_description,
        source_class=source_class,
        kb=kb,
    )

    # KB rule evaluation — done once, used by retrieve / rerank / jrp.
    # Match against raw + glossary-expanded text so a rule written for the
    # expanded form (e.g. "every other month") still fires on shorthand
    # ("EOM") after the glossary expands it.
    match_text = f"{norm.source_description} {norm.normalized_text}"
    rule_hits = kb.evaluate(norm.source_code, match_text)

    # Step 2 — pin Category
    cat = pin_category(norm)

    # Step 3 — retrieve (with KB boosts applied)
    cands = r.rtx_top_k(norm, cat.category, k=k_rtx, kb=kb, rule_hits=rule_hits)
    # Exemplars can be turned off — e.g. to fairly test Greg/Cooper, whose own
    # approved mappings ARE the exemplar corpus (otherwise they'd retrieve their
    # own answers).
    exs = r.exemplars_top_k(norm, k=k_exemplars, kb=kb) if use_exemplars else []

    # Step 4 — LLM rerank (with KB rules injected into prompt)
    rr = rerank(norm, cat.category, cands, exs, rule_hits=rule_hits)

    # Look up the chosen RTX code's hierarchy
    rtx_info = _rtx_lookup(r, rr.rtx_code)

    # Step 5 — J/R/P (with KB hints)
    jrp = classify_jrp(norm, rtx_info.get("rtx_class", ""), rule_hits=rule_hits)

    # Step 6 — confidence
    conf = score_confidence(norm, cat, cands, exs, rr, jrp)

    # Surface drift alternative if any rule fired with one
    drift_alt = next((h.drift_alternative for h in rule_hits if h.drift_alternative), None)
    drift_note = next((h.drift_note for h in rule_hits if h.drift_note), None)
    notes = list(conf.notes)
    if rule_hits:
        notes.append(f"KB rules fired: {', '.join(h.name for h in rule_hits)}")
    if drift_alt:
        notes.append(f"drift alternative: {drift_alt}" +
                     (f" ({drift_note})" if drift_note else ""))

    # Step 7 — emit
    return MappingResult(
        standalone=standalone,
        source_code=source_code,
        source_description=source_description,
        rtx_code=rr.rtx_code,
        rtx_description=rtx_info.get("rtx_description", ""),
        category=rtx_info.get("category", cat.category),
        product_group=rtx_info.get("product_group", ""),
        service_line=rtx_info.get("service_line", ""),
        jrp=jrp.jrp,
        confidence=conf.confidence,
        pattern=rr.pattern,
        escalate=conf.escalate,
        rationale=rr.rationale,
        notes=notes,
        rule_hits=rule_hits,
        drift_alternative=drift_alt,
        normalized=norm,
        category_pick=cat,
        rtx_candidates=cands,
        exemplars=exs,
        rerank=rr,
        jrp_detail=jrp,
        confidence_detail=conf,
        prompt_tokens=rr.prompt_tokens,
        output_tokens=rr.output_tokens,
        total_tokens=rr.total_tokens,
    )


def format_result(m: MappingResult, *, verbose: bool = False) -> str:
    lines = [
        f"INPUT:    [{m.standalone}] {m.source_code}  \"{m.source_description}\"",
        f"OUTPUT:   {m.rtx_code}  {m.rtx_description}",
        f"  hierarchy:  {m.category} / {m.product_group} / {m.service_line}  ({m.jrp})",
        f"  confidence: {m.confidence:.2f}   pattern: {m.pattern}   escalate: {m.escalate}",
        f"  rationale:  {m.rationale}",
    ]
    if m.rule_hits:
        lines.append(f"  KB rules:   {', '.join(h.name for h in m.rule_hits)}")
    if m.drift_alternative:
        lines.append(f"  drift alt:  {m.drift_alternative}")
    if verbose:
        lines.append("")
        lines.append(f"  Category pick: {m.category_pick.category} ({m.category_pick.confidence:.2f}) — {m.category_pick.rationale}")
        lines.append(f"  RTX candidates (top 5):")
        for c in m.rtx_candidates[:5]:
            lines.append(f"    {c.score:.2f}  {c.rtx_code:18s} {c.rtx_description[:50]}")
        lines.append(f"  Exemplars (top 5):")
        for e in m.exemplars[:5]:
            lines.append(f"    {e.weighted_score:.2f}  [{e.standalone}] {e.source_code:14s} → {e.rtx_code}  {e.source_description[:40]}")
        lines.append(f"  Confidence components: {m.confidence_detail.components}")
    return "\n".join(lines)


def format_trace(m: MappingResult) -> list[str]:
    """Compact per-step reasoning trace for one mapped row (opt-in `--trace`).

    Surfaces what each of the 8 steps produced. The data already lives on the
    MappingResult; this just renders it as aligned lines under the summary line,
    so analysts can see *how* the engine reached the code, not only the result.
    """
    ind = " " * 9  # align under the "[  i/n] " summary prefix
    cands = " · ".join(f"{c.rtx_code}({c.score:.2f})" for c in m.rtx_candidates[:6])
    more = " …" if len(m.rtx_candidates) > 6 else ""
    rules = ", ".join(h.name for h in m.rule_hits) or "—"
    comps = " ".join(f"{k}={v:.2f}" for k, v in m.confidence_detail.components.items())
    lines = [
        f"{ind}1 normalize : {m.normalized.normalized_text[:72]}",
        f"{ind}2 kb rules  : {rules}",
        f"{ind}3 category  : {m.category_pick.category} ({m.category_pick.confidence:.2f})",
        f"{ind}4 retrieve  : {cands}{more}  | exemplars={len(m.exemplars)}",
        f"{ind}5 rerank    : {m.rerank.rtx_code}  “{m.rerank.rationale[:80]}”",
        f"{ind}6 jrp       : {m.jrp}",
        f"{ind}7 confidence: {m.confidence:.2f}  [{comps}]  -> "
        f"{'ESCALATE' if m.escalate else 'accept'}",
    ]
    if m.drift_alternative:
        lines.append(f"{ind}  drift alt : {m.drift_alternative}")
    return lines
