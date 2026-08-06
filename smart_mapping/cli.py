"""CLI entry for Smart Mapping.

Usage:
    python cli.py map --standalone greg --code MSQ-2 --desc "Vehicle Mounted Adulticide Application"
    python cli.py demo                  # runs the canonical demo cases end-to-end
    python cli.py batch path/to/file.csv [--out mapped.csv]
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from smart_mapping.pipeline import format_result, format_trace, map_row
from smart_mapping.rate import parse_rate
from smart_mapping.retrieve import get_retriever


# Phase-3 rate columns are OPTIONAL — only the Phase-3 inputs carry them. When
# absent, `_rate_from_row` returns None and the pipeline runs exactly as before.
_RATE_COLS = {
    "job": ("Job_Rate", "job_rate"),
    "initial": ("Initial_Rate", "initial_rate"),
    "contract": ("Contract_Rate", "contract_rate"),
    "count": ("Total_records_over_12_months", "records_12mo", "records"),
}


def _rate_from_row(row: dict, desc: str):
    if not any(k in row for names in _RATE_COLS.values() for k in names):
        return None
    def pick(field):
        for k in _RATE_COLS[field]:
            v = row.get(k)
            if v is not None and str(v).strip() != "":
                return v
        return 0
    return parse_rate(description=desc, job=pick("job"), initial=pick("initial"),
                      contract=pick("contract"), count=pick("count"))


# Phase-3 SERVICE_TYPE (S/P) is OPTIONAL too — only the Phase-3 inputs carry it.
# Absent -> None -> the product path is a full no-op for that row.
_SERVICE_TYPE_COLS = ("SERVICE_TYPE", "Service_Type", "service_type", "Service Type")


def _service_type_from_row(row: dict):
    for k in _SERVICE_TYPE_COLS:
        if k in row:
            v = row.get(k)
            if v is not None and str(v).strip() != "":
                return v
    return None


DEMO_CASES = [
    ("greg",    "MSQ-2", "Vehicle Mounted Adulticide Application", None),
    ("greg",    "INM-2", "Initial Vehicle Mounted Adulticide Application", None),
    ("greg",    "NSF1", "Bank Charges for NSF Check - First Run", None),
    ("greg",    "CLEAN", "Clean Out", None),
    ("assured", "BBCRYO", "Cryo BB Treatment", "SPECIAL SERVICE - BED BUGS"),
    ("assured", "ANRENEWLIQUID", "Liquid Termite Renewal", None),
    ("greg",    "ADJC", "ADJUSTMENT/CONVERSION", None),
    # Holders KB demos
    ("holders", "CIIC", "COPESAN - INT INSECT CONTROL", None),
    ("holders", "ESS5", "Environmental and Safety Surcharge $5.00", None),
    ("holders", "AARC", "Always Active Sentricon Renewal - Commercial", None),
]


def cmd_map(args):
    m = map_row(
        standalone=args.standalone,
        source_code=args.code,
        source_description=args.desc,
        source_class=args.cls,
    )
    print(format_result(m, verbose=args.verbose))


def cmd_demo(args):
    r = get_retriever()
    for standalone, code, desc, klass in DEMO_CASES:
        m = map_row(standalone=standalone, source_code=code,
                    source_description=desc, source_class=klass, retriever=r)
        print(format_result(m, verbose=args.verbose))
        print("-" * 80)


def cmd_batch(args):
    is_gcs_in = str(args.input).startswith("gs://")
    stem = Path(args.input.rstrip("/")).stem
    out_path = Path(args.out) if args.out else Path(f"{stem}.mapped.csv")
    progress_path = out_path.with_suffix(".progress.log")
    run_id = args.run_id or f"{args.standalone or stem}-{int(time.time())}"

    # In cloud mode, pull the live KB + reference data (catalog + exemplars)
    # from the data bucket so they update without rebuilding the image. Must
    # happen before the KB / dataset are loaded.
    if args.cloud:
        import os
        from smart_mapping.gcp.storage_io import sync_input_from_gcs, sync_kb_from_gcs
        kb_dir = sync_kb_from_gcs()
        if kb_dir:
            os.environ["KB_DIR"] = kb_dir
        in_dir = sync_input_from_gcs()
        if in_dir:
            os.environ["SMART_MAPPING_DATA_DIR"] = in_dir

    r = get_retriever()
    # Read input from a local path OR a gs:// URI (xlsx/csv both supported).
    if is_gcs_in or args.cloud:
        from smart_mapping.gcp.storage_io import read_input
        rows = read_input(args.input)
    elif Path(args.input).suffix.lower() in (".xlsx", ".xls"):
        import pandas as pd
        rows = pd.read_excel(args.input, dtype=str).fillna("").to_dict("records")
    else:
        with open(args.input) as f:
            rows = list(csv.DictReader(f))

    fieldnames = [
        "standalone", "source_code", "source_description",
        "rtx_code", "rtx_description", "category", "product_group",
        "service_line", "jrp", "confidence", "pattern", "escalate",
        "rationale", "notes", "rules_fired", "drift_alternative", "error",
    ]

    def log(msg: str):
        # Write to stderr (line-buffered) AND append to progress file.
        sys.stderr.write(msg + "\n")
        sys.stderr.flush()
        with progress_path.open("a") as plog:
            plog.write(msg + "\n")

    # Truncate progress file at start
    progress_path.write_text("")

    log(f"BATCH START | input={args.input} | rows={len(rows)} | run_id={run_id}")

    # Reset the embedding token counter so get_embed_tokens() reflects only this
    # run. Best-effort: the module is only present when GCP deps are installed.
    started_at = datetime.now(timezone.utc)
    try:
        from smart_mapping.gcp.vertex_embeddings import reset_embed_tokens
        reset_embed_tokens()
    except Exception:
        pass

    results: list[dict] = []        # flat rows -> BigQuery audit
    review_rows: list[dict] = []    # rich rows (incl. candidates) -> analyst-review xlsx
    n_ok = n_err = n_escalate = 0
    sum_prompt_tok = sum_output_tok = sum_total_tok = 0
    sum_conf = 0.0
    with out_path.open("w", newline="") as fout:
        w = csv.DictWriter(fout, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        fout.flush()
        for i, row in enumerate(rows, 1):
            standalone = row.get("standalone") or args.standalone or "unknown"
            code = (row.get("source_code") or row.get("service_code")
                    or row.get("code") or row.get("Service Code")
                    or row.get("Service") or "")
            desc = (row.get("source_description") or row.get("description")
                    or row.get("Description") or "")
            cls = (row.get("source_class") or row.get("class")
                   or row.get("Class") or None)
            rate = _rate_from_row(row, desc)
            service_type = _service_type_from_row(row)
            try:
                m = map_row(standalone=standalone, source_code=code,
                            source_description=desc, source_class=cls, rate=rate,
                            service_type=service_type,
                            retriever=r, use_exemplars=not args.no_exemplars)
                out_row = m.to_row()
                # Carry per-row token usage for the audit (not written to the
                # CSV/xlsx, only to BigQuery mapping_results).
                out_row["prompt_tokens"] = m.prompt_tokens
                out_row["output_tokens"] = m.output_tokens
                out_row["total_tokens"] = m.total_tokens
                w.writerow(out_row); results.append(out_row)
                sum_prompt_tok += m.prompt_tokens
                sum_output_tok += m.output_tokens
                sum_total_tok += m.total_tokens
                sum_conf += float(m.confidence or 0.0)
                review_rows.append({
                    "standalone": m.standalone, "source_code": m.source_code,
                    "source_description": m.source_description, "rtx_code": m.rtx_code,
                    "rtx_description": m.rtx_description, "category": m.category,
                    "product_group": m.product_group, "service_line": m.service_line,
                    "jrp": m.jrp, "confidence": m.confidence, "escalate": m.escalate,
                    "rationale": m.rationale,
                    "candidates": [{"code": c.rtx_code, "desc": c.rtx_description,
                                    "score": c.score} for c in m.rtx_candidates],
                })
                fout.flush()
                n_ok += 1
                if m.escalate:
                    n_escalate += 1
                log(f"[{i:3d}/{len(rows)}] {code:20s} -> {m.rtx_code:18s} "
                    f"conf={m.confidence:.2f} {m.pattern}"
                    f"{' ESCALATE' if m.escalate else ''}")
                if args.trace:
                    for tl in format_trace(m):
                        log(tl)
            except Exception as exc:
                n_err += 1
                err_row = {
                    "standalone": standalone, "source_code": code,
                    "source_description": desc, "error": str(exc),
                }
                w.writerow(err_row)
                review_rows.append({
                    "standalone": standalone, "source_code": code,
                    "source_description": desc, "rtx_code": "", "rtx_description": "",
                    "category": "", "product_group": "", "service_line": "", "jrp": "",
                    "confidence": 0.0, "escalate": True,
                    "rationale": f"ERROR: {exc}", "candidates": [],
                })
                fout.flush()
                log(f"[{i:3d}/{len(rows)}] {code:20s} -> ERROR: {exc}")

    log(f"BATCH DONE | ok={n_ok} err={n_err} escalate={n_escalate} | "
        f"out={out_path}")

    # The deliverable is the 3-sheet analyst-review workbook (Mapped / Needs
    # Review / Candidates). The CSV is only the live incremental log; convert,
    # then drop it.
    final_path = out_path
    try:
        from smart_mapping.analyst_review import write_analyst_review
        outputs_dir = Path(__file__).resolve().parent / "outputs"
        outputs_dir.mkdir(exist_ok=True)
        xlsx_path = outputs_dir / (out_path.stem + ".xlsx")
        write_analyst_review(review_rows, str(xlsx_path))
        out_path.unlink()  # remove the intermediate CSV
        final_path = xlsx_path
    except Exception as exc:
        log(f"NOTE: could not write analyst-review xlsx ({exc}); CSV kept at {out_path}")

    # Cloud outputs: analyst-review xlsx -> GCS output bucket, rows -> BigQuery audit.
    if args.cloud and results:
        from google.cloud import storage
        from smart_mapping.gcp.bq_audit import append_results, write_run
        from smart_mapping.gcp.config import get_config
        cfg = get_config()
        source_uri = args.input if str(args.input).startswith("gs://") else ""
        if str(final_path).endswith(".xlsx"):
            XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            bucket = storage.Client(project=cfg.project).bucket(cfg.output_bucket)

            # The friendly name is derived from the INPUT filename, so re-running a
            # standalone overwrites its previous deliverable — and with bucket
            # versioning off, that copy is simply gone. (Re-running assured did
            # exactly this.) Keep writing the friendly name so nothing downstream
            # breaks, but ALSO archive an immutable copy keyed by run_id, matching
            # how BigQuery already keys the audit rows.
            name = f"{cfg.output_prefix}{stem}.mapped.xlsx"
            bucket.blob(name).upload_from_filename(str(final_path), content_type=XLSX)
            gcs_uri = f"gs://{cfg.output_bucket}/{name}"
            log(f"GCS OUTPUT | {gcs_uri}  (latest)")

            archive = f"{cfg.output_prefix}runs/{run_id}.mapped.xlsx"
            bucket.blob(archive).upload_from_filename(str(final_path), content_type=XLSX)
            log(f"GCS ARCHIVE | gs://{cfg.output_bucket}/{archive}  (immutable, per run_id)")
            final_path = gcs_uri

        # Row-level results.
        n_bq = append_results(results, run_id)
        log(f"BIGQUERY | appended {n_bq} rows to mapping_results (run_id={run_id})")

        # Run-level summary with token usage + estimated cost.
        try:
            from smart_mapping.gcp.vertex_embeddings import get_embed_tokens
            embed_tok = get_embed_tokens()
        except Exception:
            embed_tok = 0
        finished_at = datetime.now(timezone.utc)
        write_run({
            "run_id": run_id,
            "standalone": args.standalone or stem,
            "status": "completed",
            "source_uri": source_uri,
            "engine_sha": os.environ.get("GIT_SHA", ""),
            "n_rows": n_ok + n_err,
            "n_auto_accepted": n_ok - n_escalate,
            "n_escalated": n_escalate,
            "n_errors": n_err,
            "avg_confidence": round(sum_conf / n_ok, 4) if n_ok else None,
            "prompt_tokens": sum_prompt_tok,
            "output_tokens": sum_output_tok,
            "total_tokens": sum_total_tok,
            "embed_tokens": embed_tok,
            "duration_secs": round((finished_at - started_at).total_seconds(), 2),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
        })
        est = cfg.estimate_cost(sum_prompt_tok, sum_output_tok, embed_tok)
        log(f"BIGQUERY | mapping_runs row written | tokens: "
            f"in={sum_prompt_tok} out={sum_output_tok} embed={embed_tok} "
            f"| est_cost=${est:.4f}")

    print(f"\nWrote {n_ok + n_err} rows to {final_path}")
    print(f"  auto-mapped: {n_ok - n_escalate}")
    print(f"  needs review (escalate=True): {n_escalate}")
    print(f"  errors: {n_err}")


def cmd_compile(args):
    """Compile an analyst rule-doc into tenant KB YAML.

    Exposed here (not just as `python -m ...gcp.compile_rules`) so the deployed
    container image — whose entrypoint is this CLI — can run the compiler as a
    Cloud Run Job without a second image.
    """
    from smart_mapping.gcp.compile_rules import run_compile

    # Pull the live catalog from the bucket first. validate() checks every
    # compiled pin_pg against the catalog's product groups, so compiling against
    # the catalog baked into the image would validate rules using a stale PG list
    # (and silently flag good rules, or pass bad ones) the moment the client
    # updates the reference sheet.
    if args.cloud:
        from smart_mapping.gcp.storage_io import sync_input_from_gcs
        in_dir = sync_input_from_gcs()
        if in_dir:
            os.environ["SMART_MAPPING_DATA_DIR"] = in_dir

    run_compile(args.doc, args.tenant, apply=args.apply, force=args.force,
                cloud=args.cloud, backtest_path=args.backtest_path,
                model_name=args.model_name)


def main():
    p = argparse.ArgumentParser(prog="smap")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("map", help="Map a single row")
    m.add_argument("--standalone", required=True)
    m.add_argument("--code", required=True)
    m.add_argument("--desc", required=True)
    m.add_argument("--cls", default=None)
    m.add_argument("-v", "--verbose", action="store_true")
    m.set_defaults(func=cmd_map)

    d = sub.add_parser("demo", help="Run canonical demo cases")
    d.add_argument("-v", "--verbose", action="store_true")
    d.set_defaults(func=cmd_demo)

    b = sub.add_parser("batch", help="Map a CSV of rows")
    b.add_argument("input")
    b.add_argument("--out", default=None)
    b.add_argument("--no-exemplars", action="store_true",
                   help="Disable exemplar retrieval (fair test for tenants whose "
                        "own mappings are the exemplar corpus, e.g. Greg/Cooper)")
    b.add_argument("--standalone", default=None,
                   help="Default standalone if not in CSV")
    b.add_argument("--cloud", action="store_true",
                   help="Read/write via GCS and append results to BigQuery "
                        "(input may be a gs:// URI)")
    b.add_argument("--trace", action="store_true",
                   help="Log each pipeline step (normalize→category→retrieve→"
                        "rerank→jrp→confidence) per row, not just the result")
    b.add_argument("--run-id", default=None,
                   help="Identifier stamped on every BigQuery row for this run")
    b.set_defaults(func=cmd_batch)

    c = sub.add_parser("compile", help="Compile an analyst rule-doc into tenant KB YAML")
    c.add_argument("doc", help="Rule doc (.docx/.md/.txt), local path or gs:// URI")
    c.add_argument("tenant", help="Standalone slug, e.g. schendel (need not exist yet)")
    c.add_argument("--apply", action="store_true",
                   help="Write to the LIVE KB instead of staging (refuses to clobber an "
                        "existing KB unless --force). The autotrigger never passes this.")
    c.add_argument("--force", action="store_true",
                   help="With --apply, overwrite an existing KB (deletes its code pins)")
    c.add_argument("--backtest", dest="backtest_path", default=None, metavar="codes.xlsx",
                   help="Fire the compiled rules against this tenant's real service codes "
                        "and report per-rule hit counts")
    c.add_argument("--cloud", action="store_true", help="Read/write via GCS")
    c.add_argument("--model", dest="model_name", default=None,
                   help="Override the Gemini model id")
    c.set_defaults(func=cmd_compile)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
