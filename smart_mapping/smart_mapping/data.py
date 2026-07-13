"""Load RTX catalog and standalone labeled mappings into unified DataFrames."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

# Reference data lives under <repo root>/input/ on a local checkout. In a
# container (or any custom layout) set SMART_MAPPING_DATA_DIR to point at it.
# Resolved at CALL time (not import) so a runtime env change is honored.
_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "input"


def _data_dir() -> Path:
    return Path(os.environ.get("SMART_MAPPING_DATA_DIR", _DEFAULT_DATA_DIR))


def _rtx_file() -> Path:
    return _data_dir() / "RTX_TERM_Reference_sheet.xlsx"


def _prod_file() -> Path:
    return _data_dir() / "prod_mappings.xlsx"


@dataclass
class Dataset:
    rtx: pd.DataFrame          # canonical catalog (single source of truth)
    mappings: pd.DataFrame     # labeled standalone → RTX rows (verified exemplars)


def load_rtx() -> pd.DataFrame:
    """RTX reference sheet = source of truth for valid codes + hierarchy.

    Header row is row 2 in the source workbook; row 1 has section labels.
    """
    df = pd.read_excel(_rtx_file(), sheet_name="RTX_Reference_Sheet", header=1)
    df = df.rename(columns={
        "Service_Code": "rtx_code",
        "Service_Code_Description - Updated 1/2/25 from latest list": "rtx_description",
        "Type": "type",
        "Category": "category",
        "Product Group": "product_group",
        "Service Line": "service_line",
        "LOB": "lob",
        "LOB_Description": "lob_description",
        "Class": "rtx_class",
        "Innovation": "innovation",
    })
    # Some descriptions have slightly different header text across exports — be tolerant.
    desc_cols = [c for c in df.columns if str(c).lower().startswith("service_code_description")]
    if desc_cols and "rtx_description" not in df.columns:
        df = df.rename(columns={desc_cols[0]: "rtx_description"})
    df = df.dropna(subset=["rtx_code"]).reset_index(drop=True)
    df["rtx_code"] = df["rtx_code"].astype(str).str.strip()
    return df


def _load_greg_mappings() -> pd.DataFrame:
    df = pd.read_excel(_prod_file(), sheet_name="greg_prod_mappings")
    df = df.rename(columns={
        "Service Code": "source_code",
        "Description": "source_description",
        "Active": "active",
        "RTX Service Code": "rtx_code",
        "RTX Service Description": "rtx_description",
        "RTX Type": "rtx_type",
        "RTX Class": "rtx_class",
        "RTX Category": "category",
        "RTX Product Group": "product_group",
        "RTX Service Line": "service_line",
        "RTX LOB": "lob",
        "RTX LOB Description": "lob_description",
    })
    df["standalone"] = "greg"
    df = df.dropna(subset=["source_code"]).reset_index(drop=True)
    return df


def _load_cooper_mappings() -> pd.DataFrame:
    df = pd.read_excel(_prod_file(), sheet_name="coop_prod_mappings")
    df = df.rename(columns={
        "Service Code": "source_code",
        "Description": "source_description",
        "Active": "active",
        "Cooper Service Class": "source_class",
        "RTX Service Code": "rtx_code",
        "RTX Service Description": "rtx_description",
        "RTX Type": "rtx_type",
        "RTX Class": "rtx_class",
        "RTX Category": "category",
        "RTX Product Group": "product_group",
        "RTX Service Line": "service_line",
        "RTX LOB": "lob",
        "RTX LOB Description": "lob_description",
    })
    df["standalone"] = "cooper"
    df = df.dropna(subset=["source_code"]).reset_index(drop=True)
    return df


def _load_reviewed_mappings() -> pd.DataFrame:
    """Analyst-approved corrections promoted into the exemplar corpus (the
    compounding loop). Same schema as the prod sheets, plus a ``source`` tag so
    these human-verified rows are auditable/reversible and can be weighted above
    lazy historical mappings. Graceful no-op if the file isn't present."""
    path = _data_dir() / "reviewed_mappings.xlsx"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_excel(path, sheet_name="reviewed_mappings")
    if "source" not in df.columns:
        df["source"] = "analyst_approved"
    return df.dropna(subset=["source_code", "rtx_code"]).reset_index(drop=True)


def load_mappings() -> pd.DataFrame:
    """Unified labeled (standalone → RTX) corpus of VERIFIED standalones only.

    Greg + Cooper are signed off. Assured was excluded while under review and
    its workbook has been dropped from the project; add a new ``_load_*`` here
    to bring another verified standalone into the exemplar corpus.

    Analyst-approved corrections (``reviewed_mappings.xlsx``) are unioned in via
    ``_load_reviewed_mappings`` — the compounding loop that lets a human fix stop
    the same mistake from recurring.
    """
    parts = [_load_greg_mappings(), _load_cooper_mappings(), _load_reviewed_mappings()]
    parts = [p for p in parts if not p.empty]
    cols = ["standalone", "source_code", "source_description",
            "rtx_code", "rtx_description", "category", "product_group",
            "service_line", "rtx_class"]
    unified = pd.concat([p.reindex(columns=p.columns.union(cols)) for p in parts], ignore_index=True)
    # Light cleanup
    for c in ("source_code", "rtx_code"):
        if c in unified.columns:
            unified[c] = unified[c].astype(str).str.strip()
    return unified


def load_all() -> Dataset:
    return Dataset(rtx=load_rtx(), mappings=load_mappings())


if __name__ == "__main__":
    ds = load_all()
    print(f"RTX codes:        {len(ds.rtx)}")
    print(f"Labeled mappings: {len(ds.mappings)}")
    print(f"  by standalone:")
    print(ds.mappings.groupby("standalone").size().to_string())
    print()
    print("RTX columns:", list(ds.rtx.columns))
    print("Mapping columns:", list(ds.mappings.columns))
