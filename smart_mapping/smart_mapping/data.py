"""Load RTX catalog and standalone labeled mappings into unified DataFrames."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

# Reference data lives under <repo root>/input/ so the project is
# self-contained and runnable on a fresh clone.
DATA_DIR = Path(__file__).resolve().parents[2] / "input"

RTX_FILE = DATA_DIR / "RTX_TERM_Reference_sheet.xlsx"
ASSURED_FILE = DATA_DIR / "AssuredServiceCode_RNAPPSC_MAPPED 1.xlsx"
PROD_FILE = DATA_DIR / "prod_mappings.xlsx"


@dataclass
class Dataset:
    rtx: pd.DataFrame          # canonical catalog
    mappings: pd.DataFrame     # labeled standalone → RTX rows
    rnapp: pd.DataFrame        # secondary catalog from Assured workbook


def load_rtx() -> pd.DataFrame:
    """RTX reference sheet = source of truth for valid codes + hierarchy.

    Header row is row 2 in the source workbook; row 1 has section labels.
    """
    df = pd.read_excel(RTX_FILE, sheet_name="RTX_Reference_Sheet", header=1)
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


def load_rnapp() -> pd.DataFrame:
    """Secondary catalog inside the Assured workbook — older but richer J/R/P info."""
    df = pd.read_excel(ASSURED_FILE, sheet_name="RNAPPServiceCodes")
    df = df.rename(columns={
        "Service_Code": "rtx_code",
        "Service_Code_Description": "rtx_description",
        "Type": "type",
        "Category": "category",
        "Product_Group": "product_group",
        "Service_Line": "service_line",
        "LOB": "lob",
        "Service Class Code": "rtx_class",
        "J/R/P - Job/Recurring/Product/Discount": "jrp",
        "LOB_Description": "lob_description",
    })
    df = df.dropna(subset=["rtx_code"]).reset_index(drop=True)
    df["rtx_code"] = df["rtx_code"].astype(str).str.strip()
    return df


def _load_assured_mappings() -> pd.DataFrame:
    df = pd.read_excel(ASSURED_FILE, sheet_name="AssuredServiceCodes")
    df = df.rename(columns={
        "Service": "source_code",
        "Description": "source_description",
        "Class": "source_class",
        "Class Description": "source_class_description",
        "NeedMapped - RNA PP Service Code (Column A on next tab)": "rtx_code",
        "RNA Service Description": "rtx_description",
        "Product Group": "product_group",
        "Service Line": "service_line",
        "J/R/P": "jrp",
        "Confidence %": "confidence",
        "Notes": "notes",
    })
    df["standalone"] = "assured"
    # Only keep rows that actually have a mapping
    df = df.dropna(subset=["source_code"]).reset_index(drop=True)
    return df[[
        "standalone", "source_code", "source_description", "source_class",
        "source_class_description", "rtx_code", "rtx_description",
        "product_group", "service_line", "jrp", "confidence", "notes",
    ]]


def _load_greg_mappings() -> pd.DataFrame:
    df = pd.read_excel(PROD_FILE, sheet_name="greg_prod_mappings")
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
    df = pd.read_excel(PROD_FILE, sheet_name="coop_prod_mappings")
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


def load_mappings() -> pd.DataFrame:
    """Unified labeled (standalone → RTX) corpus across all standalones.

    Only VERIFIED standalones are used as exemplars — unverified mappings
    could propagate errors. Assured is excluded while still under review;
    re-add ``_load_assured_mappings()`` here once it is signed off.
    """
    parts = [_load_greg_mappings(), _load_cooper_mappings()]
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
    return Dataset(rtx=load_rtx(), mappings=load_mappings(), rnapp=load_rnapp())


if __name__ == "__main__":
    ds = load_all()
    print(f"RTX codes:        {len(ds.rtx)}")
    print(f"Labeled mappings: {len(ds.mappings)}")
    print(f"  by standalone:")
    print(ds.mappings.groupby("standalone").size().to_string())
    print(f"RNAPP catalog:    {len(ds.rnapp)}")
    print()
    print("RTX columns:", list(ds.rtx.columns))
    print("Mapping columns:", list(ds.mappings.columns))
