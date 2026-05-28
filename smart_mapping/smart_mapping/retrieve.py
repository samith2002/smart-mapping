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
    CATEGORY_BONUS = 0.20       # soft preference for the locked Category
                                # (a bonus, not a hard filter — lets strong
                                # cross-category semantic matches surface)

    def __init__(
        self,
        dataset: Dataset,
        kb: StandaloneKB | None = None,
        enable_embeddings: bool = True,
    ):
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

        # --- Embedding backend (hybrid retrieval). Optional + lazy: if the
        # index can't be loaded (no key / offline), we silently fall back to
        # TF-IDF-only so the pipeline still runs. -----------------------------
        self.rtx_emb_matrix = None   # (N_rtx, dim), aligned to self.ds.rtx order
        self._embed_query_fn = None
        self._query_emb_cache: dict[str, np.ndarray] = {}
        if enable_embeddings:
            self._init_embeddings()

    def _init_embeddings(self) -> None:
        try:
            from .embeddings import embed_query, load_rtx_vectors
            vectors, codes = load_rtx_vectors(self.ds)
            code_to_vec = {c: vectors[i] for i, c in enumerate(codes)}
            dim = vectors.shape[1]
            aligned = np.vstack([
                code_to_vec.get(str(c).strip(), np.zeros(dim, dtype="float32"))
                for c in self.ds.rtx["rtx_code"]
            ]).astype("float32")
            self.rtx_emb_matrix = aligned
            self._embed_query_fn = embed_query
        except Exception:
            # Graceful degradation — TF-IDF only.
            self.rtx_emb_matrix = None
            self._embed_query_fn = None

    @property
    def embeddings_enabled(self) -> bool:
        return self.rtx_emb_matrix is not None and self._embed_query_fn is not None

    def _rtx_emb_sims(self, query: str) -> np.ndarray | None:
        """Cosine similarity of the query against every RTX doc vector."""
        if not self.embeddings_enabled:
            return None
        qe = self._query_emb_cache.get(query)
        if qe is None:
            qe = self._embed_query_fn(query)
            self._query_emb_cache[query] = qe
        return self.rtx_emb_matrix @ qe  # both normalized -> cosine

    @staticmethod
    def _norm(x: np.ndarray) -> np.ndarray:
        """Min-max normalize scores to [0,1] so TF-IDF and embedding cosines
        (which sit on different scales) become comparable."""
        lo, hi = float(x.min()), float(x.max())
        return (x - lo) / (hi - lo) if hi > lo else np.zeros_like(x)

    # ------------------------------------------------------------------
    # RTX catalog retrieval

    def rtx_top_k(
        self,
        norm: NormalizedInput,
        category: str | None,
        k: int = 8,
        kb: StandaloneKB | None = None,
        rule_hits: list[RuleHit] | None = None,
        k_emb: int = 6,
    ) -> list[RtxCandidate]:
        """Hybrid retrieval via UNION (not score-max).

        We take the top-k by TF-IDF and the top-k_emb by embeddings, then union
        them. This guarantees we never *lose* a TF-IDF hit to make room for an
        embedding hit — we only ever *add* candidates. KB boosts + the soft
        category bonus apply to both rankings; KB-pinned codes are force-added.
        """
        query = _expand(norm.normalized_text + " " + (norm.source_code or ""), kb)
        qv = self.rtx_vec.transform([query])
        tfidf_sims = cosine_similarity(qv, self.rtx_matrix)[0]
        emb_sims = self._rtx_emb_sims(query)  # may be None

        rtx = self.ds.rtx
        codes = rtx["rtx_code"].astype(str).str.strip().values
        descs = rtx["rtx_description"].fillna("").astype(str).str.lower().values
        pgs = rtx["product_group"].fillna("").astype(str).values
        cats = rtx["category"].fillna("").astype(str).str.lower().values

        # Additive component shared by both rankings: KB boosts + category bonus.
        boost_amt, boost_labels = self._boost_array(rule_hits, codes, descs, pgs)
        if category:
            boost_amt = boost_amt + np.where(cats == category.lower(),
                                             self.CATEGORY_BONUS, 0.0)

        tfidf_score = self._norm(tfidf_sims) + boost_amt
        emb_score = (self._norm(emb_sims) + boost_amt) if emb_sims is not None else None

        # Union: top-k by TF-IDF, then add top-k_emb by embeddings.
        chosen: list[int] = []
        seen: set[int] = set()
        for i in np.argsort(-tfidf_score)[:k]:
            i = int(i)
            if i not in seen:
                seen.add(i); chosen.append(i)
        if emb_score is not None:
            for i in np.argsort(-emb_score)[:k_emb]:
                i = int(i)
                if i not in seen:
                    seen.add(i); chosen.append(i)

        # Force-add KB-pinned codes that escaped both top-k lists.
        pinned = {h.suggested_rtx_code.strip()
                  for h in (rule_hits or []) if h.suggested_rtx_code}
        for pc in pinned:
            for i in np.where(codes == pc)[0]:
                i = int(i)
                if i not in seen:
                    seen.add(i); chosen.append(i)

        out: list[RtxCandidate] = []
        for i in chosen:
            ts = float(tfidf_score[i])
            es = float(emb_score[i]) if emb_score is not None else ts
            r = rtx.iloc[i]
            out.append(RtxCandidate(
                rtx_code=str(r["rtx_code"]),
                rtx_description=str(r.get("rtx_description") or ""),
                category=str(r.get("category") or ""),
                product_group=str(r.get("product_group") or ""),
                service_line=str(r.get("service_line") or ""),
                rtx_class=str(r.get("rtx_class") or ""),
                score=max(ts, es),
                boosts=list(boost_labels[i]),
            ))
        out.sort(key=lambda c: -c.score)
        return out

    # ------------------------------------------------------------------
    # KB boost computation — returns an additive array + per-row labels, so the
    # same boosts can be applied to both the TF-IDF and embedding rankings.

    def _boost_array(
        self,
        hits: list[RuleHit] | None,
        codes: np.ndarray,
        descs: np.ndarray,
        pgs: np.ndarray,
    ) -> tuple[np.ndarray, list[list[str]]]:
        n = len(codes)
        amt = np.zeros(n, dtype="float64")
        labels: list[list[str]] = [[] for _ in range(n)]
        for hit in (hits or []):
            if hit.suggested_rtx_code:
                mask = codes == hit.suggested_rtx_code.strip()
                amt = np.where(mask, amt + self.SUGGEST_BOOST, amt)
                for i in np.where(mask)[0]:
                    labels[i].append(f"suggest:{hit.name}")
            if hit.boost_rtx_code_prefix:
                mask = np.array([c.startswith(hit.boost_rtx_code_prefix) for c in codes])
                amt = np.where(mask, amt + self.PREFIX_BOOST, amt)
                for i in np.where(mask)[0]:
                    labels[i].append(f"prefix:{hit.name}")
            for kw in hit.boost_rtx_keywords:
                kw_lc = kw.lower()
                mask = np.array([kw_lc in d for d in descs])
                amt = np.where(mask, amt + self.KEYWORD_BOOST, amt)
                for i in np.where(mask)[0]:
                    labels[i].append(f"kw:{kw}")
            for rank, pg in enumerate(hit.boost_pg_priority):
                pg_lc = pg.lower()
                mask = np.array([p.lower() == pg_lc for p in pgs])
                amt = np.where(mask, amt + self.PG_PRIORITY_BOOST * (1.0 - 0.1 * rank), amt)
        return amt, labels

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
