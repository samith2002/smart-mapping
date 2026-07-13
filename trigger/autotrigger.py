"""Auto-trigger logic for the unmapped-file → pipeline Cloud Function.

Split out from main.py so the decision logic is pure and unit-testable. The
Cloud Function handler (`on_file`) only orchestrates these helpers.

Design (single-bucket tenant):
  * The `unmapped/` folder IS the opt-in — a file landing there means "map this".
    So we gate on prefix + .xlsx, not on object metadata (no REQUIRE_AUTORUN).
  * **Filename convention is load-bearing**: `unmapped/<standalone>_unmapped.xlsx`.
    The standalone name selects which KB the pipeline loads
    (`get_kb().for_standalone(<standalone>)`), so it MUST be in the filename.
    We derive it and validate against the known standalones; an unrecognized
    name is skipped (not run with the wrong / no KB).
  * Eventarc delivers at-least-once, so we claim each (object, generation) with
    an atomic create-only GCS marker before launching, to avoid double-runs.
"""
from __future__ import annotations

import os
import re

# --------------------------------------------------------------------------
# Pure helpers (no I/O) — unit-tested.
# --------------------------------------------------------------------------

def is_target_object(name: str, *, prefix: str = "unmapped/", suffix: str = ".xlsx") -> bool:
    """True if `name` is an unmapped file we should map: it lives under the
    intent prefix and is a spreadsheet. Case-insensitive on the suffix."""
    if not name:
        return False
    return name.startswith(prefix) and name.lower().endswith(suffix.lower())


def standalone_from_name(
    name: str,
    *,
    strip_tokens: tuple[str, ...] = ("unmapped", "new", "mapped"),
) -> str:
    """Derive the standalone/tenant from the object name (the load-bearing bit).

    `unmapped/holders_unmapped.xlsx` -> `holders`
    `unmapped/new_hometown.xlsx`      -> `hometown`
    Returns `""` if nothing usable remains.
    """
    base = os.path.splitext(os.path.basename(name))[0].lower()
    for t in strip_tokens:
        base = base.replace(t, " ")
    parts = re.sub(r"[^a-z0-9]+", " ", base).split()
    return parts[0] if parts else ""


def resolve_standalone(name: str, known: set[str] | None = None) -> str | None:
    """Derive the standalone from the filename and (if `known` is given)
    validate it against the recognized standalones.

    Returns the standalone, or None when it can't be determined / isn't
    recognized — the caller should then SKIP rather than map with the wrong KB.
    """
    s = standalone_from_name(name)
    if not s:
        return None
    if known and s not in known:
        return None
    return s


def run_args(gcs_uri: str, standalone: str, run_id: str) -> list[str]:
    """Container args for the batch job execution."""
    return ["batch", gcs_uri, "--standalone", standalone, "--cloud", "--run-id", run_id]


# --------------------------------------------------------------------------
# Rule-doc -> KB compiler (rules/<tenant>_rules.docx)
# --------------------------------------------------------------------------
# Mirrors compile_rules.TENANT_RE. Duplicated deliberately: the trigger is a
# separate deployable and does not have the smart_mapping package installed.
TENANT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")

RULES_DOC_SUFFIXES = (".docx", ".md", ".txt")


def is_rules_doc(name: str, *, prefix: str = "rules/",
                 suffixes: tuple[str, ...] = RULES_DOC_SUFFIXES) -> bool:
    """True if `name` is a rule doc we should compile."""
    if not name:
        return False
    return name.startswith(prefix) and name.lower().endswith(suffixes)


def tenant_from_doc(name: str) -> str:
    """Derive the tenant from `rules/<tenant>_rules.docx` -> `<tenant>`.

    The convention is STRICT (and mirrors `<standalone>_unmapped.xlsx` on the
    mapping side) because — unlike the mapping trigger — we cannot sanity-check
    the result against the existing `kb/` folders: the whole point of the
    compiler is to build a KB for a standalone that doesn't have one yet. With
    no safety net, an ambiguous filename would silently compile into the wrong
    tenant, so anything not matching the convention returns "" and is SKIPPED.

    `rules/schendel_rules.docx` -> `schendel`
    `rules/Rules_S_OConnor.docx` -> `""`  (ambiguous: which token is the tenant?)
    """
    base = os.path.splitext(os.path.basename(name))[0].lower()
    m = re.fullmatch(r"(.+?)[_-]rules?", base)
    if not m:
        return ""
    slug = re.sub(r"[^a-z0-9_-]+", "-", m.group(1)).strip("-_")
    return slug


def resolve_tenant(name: str) -> str | None:
    """Tenant slug for a rule doc, or None if the filename can't be trusted."""
    t = tenant_from_doc(name)
    if not t or not TENANT_RE.fullmatch(t):
        return None
    return t


def compile_args(gcs_uri: str, tenant: str) -> list[str]:
    """Container args for the compiler job.

    Deliberately NEVER passes --apply: a doc landing in a bucket must not be able
    to overwrite a live KB (which would delete its hand-authored code pins).
    Output goes to kb_staging/<tenant>/; promotion is a manual human step.
    """
    return ["compile", gcs_uri, tenant, "--cloud"]


def marker_path(name: str, generation, *, prefix: str = "_triggers/") -> str:
    """Object name of the idempotency marker for one (object, generation)."""
    return f"{prefix}{name}#{generation}"


# --------------------------------------------------------------------------
# Thin I/O wrappers — mockable; kept tiny so the logic above stays pure.
# --------------------------------------------------------------------------

def known_standalones(storage_client, bucket: str, *, kb_prefix: str = "kb/") -> set[str]:
    """The set of standalones that have a KB folder in the bucket
    (`kb/<standalone>/...`), excluding `universal`. Self-maintaining: add a KB
    folder and it's recognized, no config change."""
    names: set[str] = set()
    for blob in storage_client.list_blobs(bucket, prefix=kb_prefix):
        rest = blob.name[len(kb_prefix):]
        folder = rest.split("/", 1)[0]
        if folder and folder != "universal":
            names.add(folder.lower())
    return names


def claim_once(storage_client, bucket: str, name: str, generation, *, prefix: str = "_triggers/") -> bool:
    """Atomically claim this (object, generation) so a duplicate Eventarc
    delivery doesn't launch the job twice.

    Returns True if WE won the claim (proceed), False if it was already claimed
    (skip). Implemented as a create-only GCS write (`if_generation_match=0`),
    which is atomic server-side.
    """
    from google.api_core.exceptions import PreconditionFailed

    blob = storage_client.bucket(bucket).blob(marker_path(name, generation, prefix=prefix))
    try:
        blob.upload_from_string(b"", if_generation_match=0)
        return True
    except PreconditionFailed:
        return False


def launch_job(run_client, project: str, region: str, job: str, args: list[str]) -> str:
    """Execute the Cloud Run Job with arg overrides; return the execution name."""
    from google.cloud import run_v2

    job_path = f"projects/{project}/locations/{region}/jobs/{job}"
    overrides = run_v2.RunJobRequest.Overrides(
        container_overrides=[run_v2.RunJobRequest.Overrides.ContainerOverride(args=args)]
    )
    op = run_client.run_job(request=run_v2.RunJobRequest(name=job_path, overrides=overrides))
    return op.metadata.name if op.metadata else "?"
