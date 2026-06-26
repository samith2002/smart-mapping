"""Vertex AI text embeddings — replaces the public Gemini-API embeddings.

Auth is IAM (Application Default Credentials / the runtime service account) —
no API key. Returns L2-normalized float32 vectors so a plain dot product
equals cosine similarity downstream.
"""

from __future__ import annotations

import time
from functools import lru_cache

import numpy as np

from .config import get_config

# Vertex caps batch embedding requests; stay safely under it.
_BATCH = 50
_MAX_RETRIES = 5

# Per-process token accumulator. embed_query() is called deep inside retrieval
# (cli -> map_row -> retrieve -> vector_search -> embed_query), so threading a
# return value up would touch many signatures; a module counter the batch loop
# resets/reads at run boundaries is the pragmatic seam. Counts come straight
# from each embedding's .statistics.token_count (the API's own count).
_embed_tokens = 0


def reset_embed_tokens() -> None:
    global _embed_tokens
    _embed_tokens = 0


def get_embed_tokens() -> int:
    return _embed_tokens


@lru_cache(maxsize=1)
def _model():
    import vertexai
    from vertexai.language_models import TextEmbeddingModel

    cfg = get_config()
    vertexai.init(project=cfg.project, location=cfg.region)
    return TextEmbeddingModel.from_pretrained(cfg.embed_model)


def _embed_batch(texts: list[str], task_type: str) -> list[list[float]]:
    from vertexai.language_models import TextEmbeddingInput

    inputs = [TextEmbeddingInput(text=t or " ", task_type=task_type) for t in texts]
    for attempt in range(_MAX_RETRIES):
        try:
            embs = _model().get_embeddings(inputs)
            global _embed_tokens
            for e in embs:
                stats = getattr(e, "statistics", None)
                _embed_tokens += int(getattr(stats, "token_count", 0) or 0)
            return [e.values for e in embs]
        except Exception:  # noqa: BLE001 — retry transient Vertex errors
            if attempt == _MAX_RETRIES - 1:
                raise
            time.sleep(2 ** attempt)
    return []


def embed_texts(texts: list[str], task_type: str = "RETRIEVAL_DOCUMENT") -> np.ndarray:
    """Embed many texts → (n, dim) L2-normalized float32 matrix."""
    vectors: list[list[float]] = []
    for i in range(0, len(texts), _BATCH):
        vectors.extend(_embed_batch(texts[i:i + _BATCH], task_type))
    arr = np.asarray(vectors, dtype="float32")
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return arr / norms


def embed_query(text: str) -> np.ndarray:
    """Embed a single query string → 1-D L2-normalized float32 vector."""
    return embed_texts([text], task_type="RETRIEVAL_QUERY")[0]


if __name__ == "__main__":
    v = embed_query("termite trelona bait curative commercial")
    print(f"dim={v.shape[0]}  norm={float(np.linalg.norm(v)):.3f}  head={v[:5]}")
