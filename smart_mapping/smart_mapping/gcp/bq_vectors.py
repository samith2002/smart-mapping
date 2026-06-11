"""BigQuery vector store — replaces FAISS.

Two operations:
  * load_code_vectors(rows)  — one-time/refresh: write embeddings into the
    code_vectors table.
  * vector_search(query_vec, category, k) — per-row: BigQuery VECTOR_SEARCH
    returns the nearest RTX codes (the embedding half of Step 4 retrieval).
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import get_config


@dataclass
class VectorHit:
    rtx_code: str
    rtx_description: str
    category: str
    product_group: str
    service_line: str
    rtx_class: str
    distance: float          # cosine distance (0 = identical)

    @property
    def match(self) -> float:
        """Convert cosine distance → 0..1 similarity for display/fusion."""
        return max(0.0, 1.0 - self.distance)


def _client():
    from google.cloud import bigquery
    return bigquery.Client(project=get_config().project)


def load_code_vectors(rows: list[dict]) -> int:
    """Replace the code_vectors table contents with `rows`.

    Each row: {rtx_code, rtx_description, category, product_group,
    service_line, rtx_class, source, embedding: list[float]}.
    """
    from google.cloud import bigquery

    cfg = get_config()
    client = _client()
    client.query(f"TRUNCATE TABLE `{cfg.vectors_fqn}`").result()
    job = client.load_table_from_json(
        rows,
        cfg.vectors_fqn,
        job_config=bigquery.LoadJobConfig(
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND
        ),
    )
    job.result()
    return client.get_table(cfg.vectors_fqn).num_rows


def fetch_existing_descriptions() -> dict[str, str]:
    """Map rtx_code -> rtx_description for everything currently in code_vectors,
    so a refresh can tell which codes are new, changed, or removed."""
    cfg = get_config()
    sql = f"SELECT rtx_code, rtx_description FROM `{cfg.vectors_fqn}`"
    return {r["rtx_code"]: (r["rtx_description"] or "") for r in _client().query(sql).result()}


def upsert_code_vectors(rows: list[dict]) -> int:
    """Insert-or-replace `rows` keyed on rtx_code (delete those codes, then
    append). Used for incremental refreshes — unlike load_code_vectors, it does
    NOT touch any other rows."""
    if not rows:
        return 0
    from google.cloud import bigquery

    cfg = get_config()
    client = _client()
    codes = [r["rtx_code"] for r in rows]
    client.query(
        f"DELETE FROM `{cfg.vectors_fqn}` WHERE rtx_code IN UNNEST(@codes)",
        job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ArrayQueryParameter("codes", "STRING", codes)]),
    ).result()
    client.load_table_from_json(
        rows, cfg.vectors_fqn,
        job_config=bigquery.LoadJobConfig(
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND),
    ).result()
    return len(rows)


def delete_codes(codes: list[str]) -> int:
    """Remove embeddings for codes that no longer exist in the master."""
    if not codes:
        return 0
    from google.cloud import bigquery

    cfg = get_config()
    _client().query(
        f"DELETE FROM `{cfg.vectors_fqn}` WHERE rtx_code IN UNNEST(@codes)",
        job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ArrayQueryParameter("codes", "STRING", codes)]),
    ).result()
    return len(codes)


def vector_search(query_vec, category: str | None, k: int = 6) -> list[VectorHit]:
    """Return the k nearest RTX codes to query_vec via BigQuery VECTOR_SEARCH.

    A soft category filter is applied in SQL when provided. The query vector is
    passed as an ARRAY<FLOAT64> parameter (no giant inline literal).
    """
    from google.cloud import bigquery

    cfg = get_config()
    params = [bigquery.ArrayQueryParameter("qvec", "FLOAT64", [float(x) for x in query_vec])]
    base = f"TABLE `{cfg.vectors_fqn}`"
    if category:
        base = f"(SELECT * FROM `{cfg.vectors_fqn}` WHERE category = @cat)"
        params.append(bigquery.ScalarQueryParameter("cat", "STRING", category))

    sql = f"""
    SELECT base.rtx_code, base.rtx_description, base.category,
           base.product_group, base.service_line, base.rtx_class, distance
    FROM VECTOR_SEARCH(
           {base}, 'embedding',
           (SELECT @qvec AS embedding),
           top_k => {int(k)}, distance_type => 'COSINE')
    ORDER BY distance
    """
    job = _client().query(
        sql, job_config=bigquery.QueryJobConfig(query_parameters=params)
    ).result()
    return [
        VectorHit(
            rtx_code=r["rtx_code"], rtx_description=r["rtx_description"] or "",
            category=r["category"] or "", product_group=r["product_group"] or "",
            service_line=r["service_line"] or "", rtx_class=r["rtx_class"] or "",
            distance=float(r["distance"]),
        )
        for r in job
    ]
