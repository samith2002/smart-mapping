"""Step 3 — retrieve candidate RTX codes and labeled exemplars.

Two retrievers:
  * RTX catalog retriever: top-K codes within the locked Category.
  * Exemplar retriever: top-K labeled (standalone_code -> RTX) rows,
    weighted higher for the same standalone.

TF-IDF over normalized text. Cheap, deterministic, no API needed.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .data import Dataset, load_all
from .kb import RuleHit, StandaloneKB, get_kb
from .normalize import NormalizedInput


@dataclass
class RtxCandidate:
    rtx_code: str
    rtx_description: str
    category: str
    product_group: str
    service_line: str
    rtx_class: str
    score: float
    boosts: list[str] = None    # rule names that boosted this candidate

    def __post_init__(self):
        if self.boosts is None:
            self.boosts = []


@dataclass
class Exemplar:
    standalone: str
    source_code: str
    source_description: str
    rtx_code: str
    rtx_description: str
    product_group: str
    service_line: str
    rtx_class: str
    score: float        # raw cosine
    weighted_score: float  # adjusted for same-standalone preference


def _expand(text: str, kb: StandaloneKB | None = None) -> str:
    """Expand abbreviations using the KB glossary (or a no-op if no kb)."""
    if not isinstance(text, str):
        return ""
    if kb is None:
        return text.lower()
    return kb.expand_text(text)


class Retriever:
    """Holds the corpora + vectorizers. Build once, query many times."""

    # Boost magnitudes — adjustable; keep them small enough that retrieval
    # quality still matters more than rule pinning.
    SUGGEST_BOOST = 0.40        # rule explicitly suggests this rtx_code
    PREFIX_BOOST = 0.20         # rule says "boost candidates starting with X"
    KEYWORD_BOOST = 0.10        # rule says "prefer rtx desc containing X"
    PG_PRIORITY_BOOST = 0.08    # rule says "prefer this product group"

    def __init__(self, dataset: Dataset, kb: StandaloneKB | None = None):
        self.ds = dataset
        # Use universal kb for the corpus expansion so the index is consistent
        # across standalones; per-call standalone kb is used for query expansion.
        corpus_kb = kb or get_kb().for_standalone("")

        self.rtx_docs = (self.ds.rtx["rtx_code"].fillna("").astype(str) + " " +
                          self.ds.rtx["rtx_description"].fillna("").astype(str)
                          ).map(lambda t: _expand(t, corpus_kb))
        self.rtx_vec = TfidfVectorizer(ngram_range=(1, 2), min_df=1)
        self.rtx_matrix = self.rtx_vec.fit_transform(self.rtx_docs)

        m = self.ds.mappings
        self.ex_docs = (m["source_code"].fillna("").astype(str) + " " +
                        m["source_description"].fillna("").astype(str)
                        ).map(lambda t: _expand(t, corpus_kb))
        self.ex_vec = TfidfVectorizer(ngram_range=(1, 2), min_df=1)
        self.ex_matrix = self.ex_vec.fit_transform(self.ex_docs)

    # ------------------------------------------------------------------
    # RTX catalog retrieval

    def rtx_top_k(
        self,
        norm: NormalizedInput,
        category: str | None,
        k: int = 8,
        kb: StandaloneKB | None = None,
        rule_hits: list[RuleHit] | None = None,
    ) -> list[RtxCandidate]:
        query = _expand(norm.normalized_text + " " + (norm.source_code or ""), kb)
        qv = self.rtx_vec.transform([query])
        sims = cosine_similarity(qv, self.rtx_matrix)[0]

        df = self.ds.rtx.copy()
        df["score"] = sims
        df["boosts"] = [[] for _ in range(len(df))]

        # Apply KB-driven boosts BEFORE category filter, so a hint can rescue a
        # candidate the category lock might miss.
        if rule_hits:
            df = self._apply_rule_boosts(df, rule_hits)

        # Codes a KB rule explicitly suggested must survive the category lock —
        # a rule may point to a code in a different Category (e.g. a Hygiene
        # code while the row looked like Pest). Without this, the pin is
        # silently filtered out before the LLM ever sees it.
        pinned_codes = {
            h.suggested_rtx_code.strip()
            for h in (rule_hits or [])
            if h.suggested_rtx_code
        }

        if category:
            mask = df["category"].fillna("").str.lower() == category.lower()
            if pinned_codes:
                mask = mask | df["rtx_code"].astype(str).str.strip().isin(pinned_codes)
            in_cat = df[mask]
            if len(in_cat) >= min(k, 1):
                df = in_cat

        df = df.sort_values("score", ascending=False).head(k)
        # Guarantee pinned codes are present even if they fell outside top-k.
        if pinned_codes:
            present = set(df["rtx_code"].astype(str).str.strip())
            missing = pinned_codes - present
            if missing:
                extra = self.ds.rtx[
                    self.ds.rtx["rtx_code"].astype(str).str.strip().isin(missing)
                ].copy()
                if len(extra):
                    extra["score"] = self.SUGGEST_BOOST
                    extra["boosts"] = [["suggest:pinned"] for _ in range(len(extra))]
                    df = pd.concat([df, extra], ignore_index=True)
        return [
            RtxCandidate(
                rtx_code=str(r["rtx_code"]),
                rtx_description=str(r.get("rtx_description") or ""),
                category=str(r.get("category") or ""),
                product_group=str(r.get("product_group") or ""),
                service_line=str(r.get("service_line") or ""),
                rtx_class=str(r.get("rtx_class") or ""),
                score=float(r["score"]),
                boosts=list(r.get("boosts") or []),
            )
            for _, r in df.iterrows()
        ]

    # ------------------------------------------------------------------
    # KB boost application — separated for testability

    def _apply_rule_boosts(
        self, df: pd.DataFrame, hits: list[RuleHit]
    ) -> pd.DataFrame:
        boosts = df["boosts"].tolist()
        scores = df["score"].values.copy()
        codes = df["rtx_code"].astype(str).str.strip().values
        descs = df["rtx_description"].fillna("").astype(str).str.lower().values
        pgs = df["product_group"].fillna("").astype(str).values

        for hit in hits:
            if hit.suggested_rtx_code:
                mask = codes == hit.suggested_rtx_code.strip()
                scores = np.where(mask, scores + self.SUGGEST_BOOST, scores)
                for i in np.where(mask)[0]:
                    boosts[i].append(f"suggest:{hit.name}")
            if hit.boost_rtx_code_prefix:
                mask = np.array([c.startswith(hit.boost_rtx_code_prefix) for c in codes])
                scores = np.where(mask, scores + self.PREFIX_BOOST, scores)
                for i in np.where(mask)[0]:
                    boosts[i].append(f"prefix:{hit.name}")
            for kw in hit.boost_rtx_keywords:
                kw_lc = kw.lower()
                mask = np.array([kw_lc in d for d in descs])
                scores = np.where(mask, scores + self.KEYWORD_BOOST, scores)
                for i in np.where(mask)[0]:
                    boosts[i].append(f"kw:{kw}")
            for rank, pg in enumerate(hit.boost_pg_priority):
                pg_lc = pg.lower()
                mask = np.array([p.lower() == pg_lc for p in pgs])
                boost = self.PG_PRIORITY_BOOST * (1.0 - 0.1 * rank)
                scores = np.where(mask, scores + boost, scores)

        df = df.copy()
        df["score"] = scores
        df["boosts"] = boosts
        return df

    # ------------------------------------------------------------------
    # Labeled exemplar retrieval

    def exemplars_top_k(
        self,
        norm: NormalizedInput,
        k: int = 6,
        same_standalone_boost: float = 0.25,
        family_boost: float = 0.30,
        kb: StandaloneKB | None = None,
    ) -> list[Exemplar]:
        query = _expand(norm.normalized_text + " " + (norm.source_code or ""), kb)
        qv = self.ex_vec.transform([query])
        sims = cosine_similarity(qv, self.ex_matrix)[0]

        df = self.ds.mappings.copy()
        df["score"] = sims

        # Weighting: prefer same-standalone, and big bonus for same family stem
        weights = sims.copy()
        if norm.standalone:
            same = (df["standalone"].astype(str).str.lower() ==
                    norm.standalone.lower()).values
            weights = weights + np.where(same, same_standalone_boost, 0.0)
        if norm.family_stem:
            same_family = df["source_code"].astype(str).str.upper().str.startswith(
                norm.family_stem.upper()).values
            weights = weights + np.where(same_family, family_boost, 0.0)
        df["weighted_score"] = weights

        df = df.sort_values("weighted_score", ascending=False).head(k)
        return [
            Exemplar(
                standalone=str(r.get("standalone") or ""),
                source_code=str(r.get("source_code") or ""),
                source_description=str(r.get("source_description") or ""),
                rtx_code=str(r.get("rtx_code") or ""),
                rtx_description=str(r.get("rtx_description") or ""),
                product_group=str(r.get("product_group") or ""),
                service_line=str(r.get("service_line") or ""),
                rtx_class=str(r.get("rtx_class") or ""),
                score=float(r["score"]),
                weighted_score=float(r["weighted_score"]),
            )
            for _, r in df.iterrows()
        ]


@lru_cache(maxsize=1)
def get_retriever() -> Retriever:
    return Retriever(load_all())


if __name__ == "__main__":
    from .category import pin_category
    from .normalize import normalize

    r = get_retriever()
    samples = [
        ("greg", "MSQ-2", "Vehicle Mounted Adulticide Application", None),
        ("greg", "INM-2", "Initial Vehicle Mounted Adulticide Application", None),
        ("greg", "NSF1", "Bank Charges for NSF Check - First Run", None),
        ("greg", "CLEAN", "Clean Out", None),
        ("assured", "BBCRYO", "Cryo BB Treatment", "SPECIAL SERVICE - BED BUGS"),
    ]
    for standalone, code, desc, klass in samples:
        n = normalize(standalone=standalone, source_code=code,
                      source_description=desc, source_class=klass)
        cp = pin_category(n)
        print(f"\n=== {code} | {desc} | Category={cp.category} ===")
        print("RTX candidates:")
        for c in r.rtx_top_k(n, cp.category, k=5):
            print(f"  {c.score:.3f}  {c.rtx_code:18s} {c.rtx_description[:50]:50s} "
                  f"| {c.product_group} / {c.service_line} / {c.rtx_class}")
        print("Exemplars:")
        for e in r.exemplars_top_k(n, k=4):
            print(f"  {e.weighted_score:.3f}  [{e.standalone}] {e.source_code:14s} "
                  f"{e.source_description[:40]:40s} → {e.rtx_code} {e.rtx_description[:40]}")
