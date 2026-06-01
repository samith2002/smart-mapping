"""GCS + BigQuery IO helpers for batch runs.

  * read_input(path)      — load an input xlsx/csv from a local path or gs:// URI
  * write_output(df, name)— write the mapped xlsx to the output bucket (gs://) or local
  * append_mappings(rows, run_id) — append result rows to the BigQuery audit table
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pandas as pd

from .config import get_config


def _split_gs(uri: str) -> tuple[str, str]:
    bucket, _, blob = uri[len("gs://"):].partition("/")
    return bucket, blob


def _sync_prefix(prefix: str, local_dir: str) -> str | None:
    """Download every object under the data bucket's `prefix` to local_dir
    (mirroring sub-paths). Returns local_dir, or None if nothing matched."""
    import os

    from google.cloud import storage

    cfg = get_config()
    client = storage.Client(project=cfg.project)
    blobs = [b for b in client.list_blobs(cfg.data_bucket, prefix=prefix)
             if not b.name.endswith("/")]
    if not blobs:
        return None
    for b in blobs:
        dest = os.path.join(local_dir, b.name[len(prefix):])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        b.download_to_filename(dest)
    return local_dir


def sync_kb_from_gcs(local_dir: str = "/tmp/kb", prefix: str = "kb/") -> str | None:
    """Sync the bucket's kb/ tree so rules update without rebuilding the image."""
    return _sync_prefix(prefix, local_dir)


def sync_input_from_gcs(local_dir: str = "/tmp/input", prefix: str = "input/") -> str | None:
    """Sync the bucket's input/ reference data (catalog + exemplars) so they
    update without rebuilding the image."""
    return _sync_prefix(prefix, local_dir)


def read_input(path: str) -> list[dict]:
    """Read an input file (xlsx/csv) from local disk or a gs:// URI -> list of dict rows."""
    if path.startswith("gs://"):
        from google.cloud import storage
        bucket, blob = _split_gs(path)
        data = storage.Client(project=get_config().project).bucket(bucket).blob(blob).download_as_bytes()
        buf = io.BytesIO(data)
        df = pd.read_excel(buf, dtype=str) if path.lower().endswith((".xlsx", ".xls")) \
            else pd.read_csv(buf, dtype=str)
    else:
        df = pd.read_excel(path, dtype=str) if path.lower().endswith((".xlsx", ".xls")) \
            else pd.read_csv(path, dtype=str)
    return df.fillna("").to_dict("records")


def write_output(df: pd.DataFrame, name: str, to_gcs: bool = True) -> str:
    """Write a DataFrame as xlsx. Returns the destination path/URI."""
    if to_gcs:
        from google.cloud import storage
        cfg = get_config()
        buf = io.BytesIO()
        df.to_excel(buf, index=False)
        buf.seek(0)
        blob = storage.Client(project=cfg.project).bucket(cfg.output_bucket).blob(name)
        blob.upload_from_file(buf, content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        return f"gs://{cfg.output_bucket}/{name}"
    df.to_excel(name, index=False)
    return name


def append_mappings(result_rows: list[dict], run_id: str) -> int:
    """Append mapping results to the BigQuery `mappings` audit table."""
    from google.cloud import bigquery

    cfg = get_config()
    ts = datetime.now(timezone.utc).isoformat()
    payload = []
    for r in result_rows:
        payload.append({
            "run_id": run_id,
            "standalone": r.get("standalone", ""),
            "source_code": r.get("source_code", ""),
            "source_description": r.get("source_description", ""),
            "rtx_code": r.get("rtx_code", ""),
            "rtx_description": r.get("rtx_description", ""),
            "category": r.get("category", ""),
            "product_group": r.get("product_group", ""),
            "service_line": r.get("service_line", ""),
            "jrp": r.get("jrp", ""),
            "confidence": float(r["confidence"]) if r.get("confidence") not in (None, "") else None,
            "pattern": r.get("pattern", ""),
            "escalate": str(r.get("escalate", "")).upper() == "TRUE" or r.get("escalate") is True,
            "rules_fired": r.get("rules_fired", ""),
            "rationale": r.get("rationale", ""),
            "mapped_at": ts,
        })
    client = bigquery.Client(project=cfg.project)
    errors = client.insert_rows_json(cfg.mappings_fqn, payload)
    if errors:
        raise RuntimeError(f"BigQuery insert errors: {errors[:3]}")
    return len(payload)
