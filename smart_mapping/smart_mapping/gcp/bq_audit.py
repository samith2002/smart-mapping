"""Audit writers for the normalized mapping tables.

Two write paths, replacing the old flat `mappings` table:

  * append_results(rows, run_id)  -> one row per mapped code in `mapping_results`
  * write_run(meta)               -> one summary row per batch in `mapping_runs`
                                     (counts, token usage, estimated cost, timing)

The human layer (`mapping_adjudications`) is written by the reviewed-mappings
sync, not here — engine output stays write-once so the audit is immutable.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .config import get_config


def _client():
    from google.cloud import bigquery
    return bigquery.Client(project=get_config().project)


def append_results(result_rows: list[dict], run_id: str) -> int:
    """Append one row per mapped code to `mapping_results`."""
    cfg = get_config()
    ts = datetime.now(timezone.utc).isoformat()
    payload = []
    for r in result_rows:
        rules = r.get("rules_fired", "")
        rules_arr = (
            rules if isinstance(rules, list)
            else [s.strip() for s in str(rules).split(",") if s.strip()]
        )
        conf = r.get("confidence")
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
            "confidence": float(conf) if conf not in (None, "") else None,
            "pattern": r.get("pattern", ""),
            "escalate": r.get("escalate") is True
                        or str(r.get("escalate", "")).upper() == "TRUE",
            "rules_fired": rules_arr,
            "rationale": r.get("rationale", ""),
            "prompt_tokens": int(r.get("prompt_tokens") or 0),
            "output_tokens": int(r.get("output_tokens") or 0),
            "total_tokens": int(r.get("total_tokens") or 0),
            "mapped_at": ts,
        })
    errors = _client().insert_rows_json(cfg.results_fqn, payload)
    if errors:
        raise RuntimeError(f"BigQuery mapping_results insert errors: {errors[:3]}")
    return len(payload)


def write_run(meta: dict) -> None:
    """Write one summary row to `mapping_runs`. `meta` carries the run-level
    counts, token totals and timing; cost is derived from the token counts."""
    cfg = get_config()
    in_tok = int(meta.get("prompt_tokens") or 0)
    out_tok = int(meta.get("output_tokens") or 0)
    embed_tok = int(meta.get("embed_tokens") or 0)
    row = {
        "run_id": meta["run_id"],
        "standalone": meta.get("standalone", ""),
        "status": meta.get("status", "completed"),
        "source_uri": meta.get("source_uri", ""),
        "engine_sha": meta.get("engine_sha", ""),
        "gemini_model": cfg.gemini_model,
        "embed_model": cfg.embed_model,
        "n_rows": int(meta.get("n_rows") or 0),
        "n_auto_accepted": int(meta.get("n_auto_accepted") or 0),
        "n_escalated": int(meta.get("n_escalated") or 0),
        "n_errors": int(meta.get("n_errors") or 0),
        "avg_confidence": meta.get("avg_confidence"),
        "prompt_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": int(meta.get("total_tokens") or (in_tok + out_tok)),
        "embed_tokens": embed_tok,
        "est_cost_usd": cfg.estimate_cost(in_tok, out_tok, embed_tok),
        "duration_secs": meta.get("duration_secs"),
        "started_at": meta.get("started_at"),
        "finished_at": meta.get("finished_at")
                       or datetime.now(timezone.utc).isoformat(),
    }
    errors = _client().insert_rows_json(cfg.runs_fqn, [row])
    if errors:
        raise RuntimeError(f"BigQuery mapping_runs insert errors: {errors[:3]}")
