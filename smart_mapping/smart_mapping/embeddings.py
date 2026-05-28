"""Gemini embeddings + local FAISS index for semantic retrieval.

This is a *separate* retrieval backend from the TF-IDF one in retrieve.py.
It is built and evaluated independently so we can A/B it without disturbing
the live pipeline.

Embeddings are cached to disk (.embcache/) keyed by model so we only pay the
embedding cost once per corpus.
"""

from __future__ import annotations

import hashlib
import os
import pickle
import time
from dataclasses import dataclass
from pathlib import Path

import faiss
import numpy as np
from dotenv import load_dotenv

from .data import Dataset, load_all

load_dotenv()

CACHE_DIR = Path(__file__).resolve().parents[1] / ".embcache"
DEFAULT_MODEL = os.environ.get("GEMINI_EMBED_MODEL", "models/gemini-embedding-001")


# ---------------------------------------------------------------------------
# Gemini embedding calls (batched, with retry/backoff)
# ---------------------------------------------------------------------------


def _genai():
    import google.generativeai as genai
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY not set. Add it to .env.")
    genai.configure(api_key=key)
    return genai


def embed_texts(
    texts: list[str],
    task_type: str,
    model: str = DEFAULT_MODEL,
    batch_size: int = 64,
) -> np.ndarray:
    """Embed a list of texts. Returns an L2-normalized float32 matrix
    (so inner product == cosine similarity)."""
    genai = _genai()
    vectors: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        chunk = [t if t else " " for t in texts[i:i + batch_size]]
        for attempt in range(5):
            try:
                resp = genai.embed_content(
                    model=model, content=chunk, task_type=task_type
                )
                emb = resp["embedding"]
                # single string returns a flat list; a batch returns list-of-lists
                if emb and isinstance(emb[0], (int, float)):
                    emb = [emb]
                vectors.extend(emb)
                break
            except Exception as exc:  # noqa: BLE001 - retry transient API errors
                if attempt == 4:
                    raise
                time.sleep(2 ** attempt)
    arr = np.asarray(vectors, dtype="float32")
    faiss.normalize_L2(arr)
    return arr


# ---------------------------------------------------------------------------
# FAISS index wrapper
# ---------------------------------------------------------------------------


@dataclass
class Hit:
    metadata: dict
    score: float


class EmbeddingIndex:
    """Thin wrapper over a FAISS inner-product index + aligned metadata."""

    def __init__(self, vectors: np.ndarray, metadata: list[dict]):
        self.dim = int(vectors.shape[1])
        self.index = faiss.IndexFlatIP(self.dim)
        self.index.add(vectors)
        self.metadata = metadata

    def search_vec(self, query_vec: np.ndarray, k: int) -> list[Hit]:
        q = query_vec.reshape(1, -1).astype("float32")
        scores, idxs = self.index.search(q, k)
        return [
            Hit(self.metadata[i], float(s))
            for i, s in zip(idxs[0], scores[0])
            if i >= 0
        ]


# ---------------------------------------------------------------------------
# Corpus index builders (with disk cache)
# ---------------------------------------------------------------------------


def _cache_path(name: str, model: str) -> Path:
    tag = hashlib.md5(model.encode()).hexdigest()[:8]
    return CACHE_DIR / f"{name}_{tag}.pkl"


def _build_or_load(
    name: str,
    texts: list[str],
    metadata: list[dict],
    model: str,
) -> EmbeddingIndex:
    cache = _cache_path(name, model)
    if cache.exists():
        with cache.open("rb") as f:
            data = pickle.load(f)
        return EmbeddingIndex(data["vectors"], data["metadata"])
    vectors = embed_texts(texts, task_type="retrieval_document", model=model)
    CACHE_DIR.mkdir(exist_ok=True)
    with cache.open("wb") as f:
        pickle.dump({"vectors": vectors, "metadata": metadata}, f)
    return EmbeddingIndex(vectors, metadata)


def build_rtx_index(ds: Dataset | None = None, model: str = DEFAULT_MODEL) -> EmbeddingIndex:
    ds = ds or load_all()
    df = ds.rtx
    texts = (
        df["rtx_code"].fillna("").astype(str) + " " +
        df["rtx_description"].fillna("").astype(str)
    ).tolist()
    return _build_or_load("rtx", texts, df.to_dict("records"), model)


def build_exemplar_index(ds: Dataset | None = None, model: str = DEFAULT_MODEL) -> EmbeddingIndex:
    ds = ds or load_all()
    df = ds.mappings
    texts = (
        df["source_code"].fillna("").astype(str) + " " +
        df["source_description"].fillna("").astype(str)
    ).tolist()
    return _build_or_load("exemplars", texts, df.to_dict("records"), model)


def embed_query(text: str, model: str = DEFAULT_MODEL) -> np.ndarray:
    return embed_texts([text], task_type="retrieval_query", model=model)[0]


def load_rtx_vectors(
    ds: Dataset | None = None, model: str = DEFAULT_MODEL
) -> tuple[np.ndarray, list[str]]:
    """Return (normalized doc vectors, aligned rtx_codes), building+caching if
    the index doesn't exist yet. Used by the hybrid retriever."""
    ds = ds or load_all()
    cache = _cache_path("rtx", model)
    if cache.exists():
        with cache.open("rb") as f:
            data = pickle.load(f)
        vectors = data["vectors"]
        codes = [str(m["rtx_code"]).strip() for m in data["metadata"]]
        return vectors, codes
    # Not cached yet — build it (one-time embedding cost).
    build_rtx_index(ds, model)
    return load_rtx_vectors(ds, model)


if __name__ == "__main__":
    print(f"Building RTX embedding index with {DEFAULT_MODEL} ...")
    idx = build_rtx_index()
    print(f"Indexed {idx.index.ntotal} RTX codes, dim={idx.dim}")
    q = embed_query("copesan call back service")
    print("\nTop 5 for 'copesan call back service':")
    for h in idx.search_vec(q, 5):
        print(f"  {h.score:.3f}  {h.metadata['rtx_code']:16s} {h.metadata.get('rtx_description','')[:50]}")
