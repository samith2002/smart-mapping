"""Eventarc → Cloud Run Job auto-trigger.

Deployed as a Cloud Function (2nd gen) on the input bucket's
`object.finalized` event. When a file lands, it runs the gates below; only if
ALL pass does it execute the Cloud Run Job `smart-mapping-job`.

Gates (in order):
  1. AUTO_TRIGGER_ENABLED env is true            (global kill-switch)
  2. file ends with .xlsx
  3. file name contains a trigger token          (NAME_TOKENS, e.g. unmapped/new)
  4. object metadata  autorun=true               (per-file opt-in; REQUIRE_AUTORUN)

Standalone name is derived from the file name (tokens + extension stripped):
  holders_unmapped.xlsx -> holders ·  new_hometown.xlsx -> hometown
"""
import os
import re
import uuid

import functions_framework
from google.cloud import run_v2, storage

PROJECT = os.environ["GCP_PROJECT"]
REGION = os.environ.get("REGION", "us-central1")
JOB = os.environ.get("JOB_NAME", "smart-mapping-job")
ENABLED = os.environ.get("AUTO_TRIGGER_ENABLED", "true").lower() == "true"
TOKENS = [t.strip().lower()
          for t in os.environ.get("NAME_TOKENS", "unmapped,new").replace("|", ",").split(",")
          if t.strip()]
REQUIRE_AUTORUN = os.environ.get("REQUIRE_AUTORUN", "true").lower() == "true"

_run = run_v2.JobsClient()
_gcs = storage.Client()


def _standalone_from(name: str) -> str:
    base = os.path.splitext(os.path.basename(name))[0].lower()
    for t in TOKENS + ["mapped"]:
        base = base.replace(t, " ")
    base = re.sub(r"[^a-z0-9]+", " ", base).strip()
    parts = base.split()
    return parts[0] if parts else "unknown"


@functions_framework.cloud_event
def on_file(event):
    data = event.data or {}
    bucket = data.get("bucket")
    name = data.get("name", "")
    low = name.lower()

    if not ENABLED:
        print(f"SKIP (auto-trigger disabled): {name}"); return
    if not low.endswith(".xlsx"):
        print(f"SKIP (not .xlsx): {name}"); return
    if not any(t in low for t in TOKENS):
        print(f"SKIP (no trigger token {TOKENS}): {name}"); return
    if REQUIRE_AUTORUN:
        blob = _gcs.bucket(bucket).get_blob(name)
        md = (blob.metadata or {}) if blob else {}
        if str(md.get("autorun", "")).lower() != "true":
            print(f"SKIP (autorun!=true): {name} meta={md}"); return

    standalone = _standalone_from(name)
    run_id = f"{standalone}-{uuid.uuid4().hex[:8]}"
    gcs_uri = f"gs://{bucket}/{name}"
    job_path = f"projects/{PROJECT}/locations/{REGION}/jobs/{JOB}"

    overrides = run_v2.RunJobRequest.Overrides(
        container_overrides=[run_v2.RunJobRequest.Overrides.ContainerOverride(
            args=["batch", gcs_uri, "--standalone", standalone, "--cloud", "--run-id", run_id]
        )]
    )
    op = _run.run_job(request=run_v2.RunJobRequest(name=job_path, overrides=overrides))
    exec_name = op.metadata.name if op.metadata else "?"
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
