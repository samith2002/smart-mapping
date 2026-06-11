"""Incremental refresh of the BigQuery code_vectors table.

Triggered whenever the RTX master (the catalog) changes: embed only the NEW and
CHANGED codes and upsert them, and drop codes that were removed. When the table
is empty (first run) every code is new, so it behaves like a full build.

Source-agnostic by design. Today the master is the RTX reference *sheet* (an
Excel file synced from the data bucket); in the client environment it will be a
*BigQuery table*. Only `_load_records()` changes for that swap — the diff,
embed, and upsert logic below stays identical.

    python -m smart_mapping.gcp.refresh_vectors [--cloud]

`--cloud` first syncs the latest catalog from the data bucket (so the job sees
the freshly-uploaded sheet) before refreshing.
"""
from __future__ import annotations

import sys

from ..data import load_all
from .bq_vectors import (delete_codes, fetch_existing_descriptions,
                         upsert_code_vectors)
from .vertex_embeddings import embed_texts


def _load_records() -> list[dict]:
    """Return the current master records.

    SWAP POINT for the client environment: read the catalog from their BigQuery
    table here instead of the sheet. Everything downstream is unchanged.
    """
    df = load_all().rtx
    return [
        {
            "rtx_code": str(r["rtx_code"]).strip(),
            "rtx_description": str(r.get("rtx_description") or ""),
            "category": str(r.get("category") or ""),
            "product_group": str(r.get("product_group") or ""),
            "service_line": str(r.get("service_line") or ""),
            "rtx_class": str(r.get("rtx_class") or ""),
            "source": "rtx_catalog",
        }
        for _, r in df.iterrows()
        if str(r["rtx_code"]).strip()
    ]


def refresh() -> dict:
    """Embed only new/changed codes, upsert them, drop removed ones."""
    records = _load_records()
    by_code = {r["rtx_code"]: r for r in records}
    existing = fetch_existing_descriptions()        # {rtx_code: rtx_description}

    new = [c for c in by_code if c not in existing]
    changed = [c for c in by_code
               if c in existing and by_code[c]["rtx_description"] != existing[c]]
    removed = [c for c in existing if c not in by_code]

    to_embed = new + changed
    if to_embed:
        rows = [by_code[c] for c in to_embed]
        texts = [f"{r['rtx_code']} {r['rtx_description']}" for r in rows]
        print(f"Embedding {len(texts)} new/changed codes via Vertex AI…")
        vectors = embed_texts(texts, task_type="RETRIEVAL_DOCUMENT")
        for row, vec in zip(rows, vectors):
            row["embedding"] = [float(x) for x in vec]
        upsert_code_vectors(rows)
    if removed:
        delete_codes(removed)

    summary = {
        "added": len(new),
        "updated": len(changed),
        "removed": len(removed),
        "unchanged": len(by_code) - len(to_embed),
        "total_master": len(by_code),
    }
    print(f"code_vectors refresh complete: {summary}")
    return summary


if __name__ == "__main__":
    if "--cloud" in sys.argv[1:]:
        import os

        from .storage_io import sync_input_from_gcs
        d = sync_input_from_gcs()
        if d:
            os.environ["SMART_MAPPING_DATA_DIR"] = d
    refresh()
