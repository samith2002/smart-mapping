"""Eventarc → Cloud Run Job triggers (Cloud Functions, 2nd gen).

  * on_file (autotrigger): a `<standalone>_unmapped.xlsx` lands under `unmapped/`
    → launch `smart-mapping-job` for that standalone. The standalone name in the
    filename selects the KB, so it must be present and recognized. All decision
    logic lives in `autotrigger.py` (pure + unit-tested); this handler only
    orchestrates: gate → resolve standalone → idempotency claim → launch.
  * on_rules_doc / on_catalog_update: see their sections below.
"""
import os
import re
import uuid

import functions_framework
from google.cloud import run_v2, storage

from autotrigger import (claim_once, is_target_object, known_standalones,
                         launch_job, resolve_standalone, run_args)

PROJECT = os.environ["GCP_PROJECT"]
REGION = os.environ.get("REGION", "us-central1")
JOB = os.environ.get("JOB_NAME", "smart-mapping-job")
ENABLED = os.environ.get("AUTO_TRIGGER_ENABLED", "true").lower() == "true"
UNMAPPED_PREFIX = os.environ.get("UNMAPPED_PREFIX", "unmapped/")

_run = run_v2.JobsClient()
_gcs = storage.Client()


@functions_framework.cloud_event
def on_file(event):
    """Map a newly-uploaded `unmapped/<standalone>_unmapped.xlsx`."""
    data = event.data or {}
    bucket = data.get("bucket")
    name = data.get("name", "")
    generation = data.get("generation")

    if not ENABLED:
        print(f"SKIP (disabled): {name}"); return
    if not is_target_object(name, prefix=UNMAPPED_PREFIX):
        print(f"SKIP (not {UNMAPPED_PREFIX}*.xlsx): {name}"); return

    standalone = resolve_standalone(name, known_standalones(_gcs, bucket))
    if not standalone:
        print(f"SKIP (unrecognized standalone — name must be "
              f"<standalone>_unmapped.xlsx with a known KB): {name}"); return
    if not claim_once(_gcs, bucket, name, generation):
        print(f"SKIP (duplicate Eventarc delivery): {name}#{generation}"); return

    run_id = f"{standalone}-{uuid.uuid4().hex[:8]}"
    gcs_uri = f"gs://{bucket}/{name}"
    exec_name = launch_job(_run, PROJECT, REGION, JOB, run_args(gcs_uri, standalone, run_id))
    print(f"TRIGGERED {JOB} | file={gcs_uri} standalone={standalone} "
          f"run_id={run_id} execution={exec_name}")


# --- rule-doc -> KB compiler trigger (analyst-inbox/rules/*.docx) -----------
COMPILE_JOB = os.environ.get("COMPILE_JOB", "smart-mapping-compile-job")

def _tenant_from_doc(name: str) -> str:
    base = os.path.splitext(os.path.basename(name))[0].lower()
    for t in ("rules", "rule", "_rules", "kb"):
        base = base.replace(t, " ")
    parts = re.sub(r"[^a-z0-9]+", " ", base).split()
    return parts[0] if parts else "unknown"

@functions_framework.cloud_event
def on_rules_doc(event):
    data = event.data or {}
    bucket = data.get("bucket"); name = data.get("name", "")
    low = name.lower()
    if not low.startswith("rules/"):
        print(f"SKIP (not rules/ prefix): {name}"); return
    if not low.endswith((".docx", ".md", ".txt")):
        print(f"SKIP (not a doc): {name}"); return
    tenant = _tenant_from_doc(name)
    gcs_uri = f"gs://{bucket}/{name}"
    job_path = f"projects/{PROJECT}/locations/{REGION}/jobs/{COMPILE_JOB}"
    overrides = run_v2.RunJobRequest.Overrides(
        container_overrides=[run_v2.RunJobRequest.Overrides.ContainerOverride(
            args=[gcs_uri, tenant, "--cloud"]   # staged to gs://…-data/kb_staging/<tenant>/
        )]
    )
    op = _run.run_job(request=run_v2.RunJobRequest(name=job_path, overrides=overrides))
    print(f"COMPILE {tenant} | doc={gcs_uri} execution={op.metadata.name if op.metadata else '?'}")


# --- RTX master change -> refresh code_vectors embeddings -------------------
# When the RTX reference sheet is re-uploaded, re-embed the new/changed codes
# and upsert them into BigQuery code_vectors. (Later, when the client provides
# the catalog as a BigQuery table, this trigger is replaced by a scheduled /
# table-event refresh — the refresh_vectors job itself stays the same.)
VECTORS_JOB = os.environ.get("VECTORS_JOB", "smart-mapping-vectors-job")
CATALOG_FILE = os.environ.get("CATALOG_FILE", "RTX_TERM_Reference_sheet.xlsx")

@functions_framework.cloud_event
def on_catalog_update(event):
    data = event.data or {}
    bucket = data.get("bucket"); name = data.get("name", "")
    if not name.endswith(CATALOG_FILE):
        print(f"SKIP (not the RTX master '{CATALOG_FILE}'): {name}"); return
    job_path = f"projects/{PROJECT}/locations/{REGION}/jobs/{VECTORS_JOB}"
    overrides = run_v2.RunJobRequest.Overrides(
        container_overrides=[run_v2.RunJobRequest.Overrides.ContainerOverride(
            args=["--cloud"]      # refresh_vectors syncs the latest sheet first
        )]
    )
    op = _run.run_job(request=run_v2.RunJobRequest(name=job_path, overrides=overrides))
    print(f"VECTORS REFRESH | catalog=gs://{bucket}/{name} "
          f"execution={op.metadata.name if op.metadata else '?'}")
