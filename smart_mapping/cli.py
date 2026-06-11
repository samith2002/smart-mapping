"""CLI entry for Smart Mapping.

Usage:
    python cli.py map --standalone greg --code MSQ-2 --desc "Vehicle Mounted Adulticide Application"
    python cli.py demo                  # runs the canonical demo cases end-to-end
    python cli.py batch path/to/file.csv [--out mapped.csv]
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

from smart_mapping.pipeline import format_result, map_row
from smart_mapping.retrieve import get_retriever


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

    results: list[dict] = []        # flat rows -> BigQuery audit
    review_rows: list[dict] = []    # rich rows (incl. candidates) -> analyst-review xlsx
    n_ok = n_err = n_escalate = 0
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
            try:
                m = map_row(standalone=standalone, source_code=code,
                            source_description=desc, source_class=cls, retriever=r,
                            use_exemplars=not args.no_exemplars)
                out_row = m.to_row()
                w.writerow(out_row); results.append(out_row)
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
        from smart_mapping.gcp.config import get_config
        from smart_mapping.gcp.storage_io import append_mappings
        cfg = get_config()
        if str(final_path).endswith(".xlsx"):
            name = f"{stem}.mapped.xlsx"
            storage.Client(project=cfg.project).bucket(cfg.output_bucket).blob(name)\
                .upload_from_filename(str(final_path), content_type=(
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
            gcs_uri = f"gs://{cfg.output_bucket}/{name}"
            log(f"GCS OUTPUT | {gcs_uri}")
            final_path = gcs_uri
        n_bq = append_mappings(results, run_id)
        log(f"BIGQUERY | appended {n_bq} rows to mappings (run_id={run_id})")

    print(f"\nWrote {n_ok + n_err} rows to {final_path}")
    print(f"  auto-mapped: {n_ok - n_escalate}")
    print(f"  needs review (escalate=True): {n_escalate}")
    print(f"  errors: {n_err}")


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
    b.add_argument("--run-id", default=None,
                   help="Identifier stamped on every BigQuery row for this run")
    b.set_defaults(func=cmd_batch)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
