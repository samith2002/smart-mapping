"""One-time / refresh job: embed the RTX catalog + exemplars and load them
into the BigQuery code_vectors table.

Run after first deploy and whenever the catalog or exemplar corpus changes:
    python -m smart_mapping.gcp.build_vectors
"""

from __future__ import annotations

from ..data import load_all
from .bq_vectors import load_code_vectors
from .vertex_embeddings import embed_texts


def _catalog_rows(ds) -> list[dict]:
    df = ds.rtx
    return [
        {
            "rtx_code": str(r["rtx_code"]).strip(),
            "rtx_description": str(r.get("rtx_description") or ""),
            "category": str(r.get("category") or ""),
            "product_group": str(r.get("product_group") or ""),
            "service_line": str(r.get("service_line") or ""),
            "rtx_class": str(r.get("rtx_class") or ""),
            "source": "rtx_catalog",
            "_text": f"{r['rtx_code']} {r.get('rtx_description') or ''}",
        }
        for _, r in df.iterrows()
    ]


def build() -> int:
    ds = load_all()
    rows = _catalog_rows(ds)
    texts = [r.pop("_text") for r in rows]
    print(f"Embedding {len(texts)} RTX catalog codes via Vertex AI…")
    vectors = embed_texts(texts, task_type="RETRIEVAL_DOCUMENT")
    for row, vec in zip(rows, vectors):
        row["embedding"] = [float(x) for x in vec]
    print("Loading into BigQuery code_vectors…")
    n = load_code_vectors(rows)
    print(f"Done — code_vectors now holds {n} vectors (dim={vectors.shape[1]}).")
    return n


if __name__ == "__main__":
    build()
