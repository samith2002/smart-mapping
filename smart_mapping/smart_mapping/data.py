"""Load RTX catalog and standalone labeled mappings into unified DataFrames."""

from __future__ import annotations

import html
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


# Header (normalized: lowercased, spaces -> underscores) -> internal column name.
# Normalizing first means "Product Group" and "Product_Group" collapse to one
# key, and "Class" vs "Service_Class_Code" both land on rtx_class — so we adapt
# to either export shape without a brittle per-variant list. Columns not listed
# here (Innovation — gone in the new file; Level4/Level5 — empty) are dropped.
_RTX_COL_MAP = {
    "service_code": "rtx_code",
    "type": "type",
    "category": "category",
    "product_group": "product_group",
    "service_line": "service_line",
    "lob": "lob",
    "lob_description": "lob_description",
    "class": "rtx_class",
    "service_class_code": "rtx_class",
    # description is matched by prefix below (header carries an export date)
}


def _norm_header(h: object) -> str:
    return str(h).strip().lower().replace(" ", "_")


def _find_rtx_sheet(xl: pd.ExcelFile) -> str:
    """Pick the catalog sheet. The client renames the tab between exports (and
    the current one has a trailing space), so match by normalized name, then
    fall back to whichever sheet actually has a Service_Code column."""
    known = {"rtx_reference_sheet", "rna_pp_service_code_to_product"}
    for s in xl.sheet_names:
        if _norm_header(s) in known:
            return s
    for s in xl.sheet_names:
        head = pd.read_excel(xl, sheet_name=s, header=None, nrows=4)
        if any(_norm_header(v) == "service_code"
               for row in head.values for v in row):
            return s
    raise ValueError(f"no RTX catalog sheet found in {xl.io} "
                     f"(need a 'Service_Code' column); sheets={xl.sheet_names}")


def _header_row(xl: pd.ExcelFile, sheet: str) -> int:
    """Row index of the real header. Old export has a section-label row above the
    header (header on row 1); the new one puts the header on row 0."""
    head = pd.read_excel(xl, sheet_name=sheet, header=None, nrows=8)
    for i, row in enumerate(head.values):
        if any(_norm_header(v) == "service_code" for v in row):
            return i
    return 0


def _assert_rtx_sane(df: pd.DataFrame, name: str) -> None:
    """Fail loudly on a mis-parsed sheet rather than silently mapping against a
    broken catalog (the failure mode that would otherwise ship to production)."""
    required = {"rtx_code", "rtx_description", "category",
                "product_group", "service_line", "rtx_class"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"RTX sheet '{name}' missing expected columns "
                         f"{sorted(missing)} — wrong sheet or header row?")
    n = len(df)
    if not (700 <= n <= 1100):
        raise ValueError(f"RTX sheet '{name}' parsed {n} codes, outside the sane "
                         f"range [700,1100] — header row likely mis-detected.")
    ncat = df["category"].astype(str).str.strip().replace("", pd.NA).dropna().nunique()
    if ncat != 3:
        # Warn, don't fail: the legacy sheet has 6 categories and must still
        # load. But a surprising count (e.g. 40) is a header mis-parse tell.
        print(f"NOTE: RTX sheet '{name}' has {ncat} categories "
              f"(the current hierarchy has 3: Pest / Termite / Home & Bldg Services).")


def load_rtx() -> pd.DataFrame:
    """RTX reference sheet = source of truth for valid codes + hierarchy.

    Tolerant of BOTH the legacy 'RTX_Reference_Sheet' (section-label row above a
    header on row 2, spaced column names) and the current 'RNA PP Service Code to
    Product' hierarchy export (header on row 1, underscored names, 3 top-level
    categories). We adapt to the client's file rather than editing it — they
    re-send this sheet and its exact shape drifts between exports.
    """
    path = _rtx_file()
    xl = pd.ExcelFile(path)
    sheet = _find_rtx_sheet(xl)
    df = pd.read_excel(xl, sheet_name=sheet, header=_header_row(xl, sheet))

    rename: dict[object, str] = {}
    for c in df.columns:
        key = _norm_header(c)
        if key.startswith("service_code_description"):
            rename[c] = "rtx_description"
        elif key in _RTX_COL_MAP:
            rename[c] = _RTX_COL_MAP[key]
    df = df.rename(columns=rename)

    df = df.dropna(subset=["rtx_code"]).reset_index(drop=True)
    df["rtx_code"] = df["rtx_code"].astype(str).str.strip()
    # The client's export HTML-escapes '&' in ~16 descriptions ('&amp;'); undo it
    # so retrieval and the LLM see the real text. Idempotent once fixed upstream.
    if "rtx_description" in df.columns:
        df["rtx_description"] = df["rtx_description"].fillna("").astype(str).map(html.unescape)

    _assert_rtx_sane(df, sheet)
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


def _load_extra_prod_mappings() -> list[pd.DataFrame]:
    """Auto-load any additional ``*_prod_mappings`` sheet beyond greg/cooper —
    an approved standalone promoted into the exemplar corpus (JP Pest, and future
    Phase-3 brands as they're signed off). The standalone name is the sheet
    prefix (``jppest_prod_mappings`` -> ``jppest``), so onboarding a verified
    brand is a drop-in: add a sheet, no code change. Only mapped rows (a real
    source_code AND rtx_code) become exemplars."""
    known = {"greg_prod_mappings", "coop_prod_mappings"}
    xls = pd.ExcelFile(_prod_file())
    out: list[pd.DataFrame] = []
    for sheet in xls.sheet_names:
        if not sheet.endswith("_prod_mappings") or sheet in known:
            continue
        df = pd.read_excel(xls, sheet_name=sheet).rename(columns={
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
        df["standalone"] = sheet[: -len("_prod_mappings")]
        df = df.dropna(subset=["source_code", "rtx_code"]).reset_index(drop=True)
        out.append(df)
    return out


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


def _apply_catalog_hierarchy(mappings: pd.DataFrame, catalog: pd.DataFrame) -> pd.DataFrame:
    """Overwrite each exemplar's RTX-side hierarchy (category / product_group /
    service_line / rtx_class / rtx_description) from the LIVE catalog, joined on
    rtx_code.

    Why: the prod workbooks store their own copy of these columns, frozen at
    export time. When the catalog is re-parented (the 2026-06 reorg moved 34% of
    product groups), a stale exemplar shows the LLM a taxonomy that contradicts
    the candidate list — e.g. exemplar says "Eastern Sub" while the candidate for
    the same code says "Subterranean". Deriving from the catalog kills that whole
    bug class permanently.

    The join is CASE-INSENSITIVE: some exemplars stored their code in the wrong
    case (e.g. "Pest-1-5-1"), and a case-sensitive join would drop those to blank
    hierarchy in the prompt. Codes absent from the catalog keep their stored
    values (no data loss).
    """
    lut = (catalog.assign(_k=catalog["rtx_code"].astype(str).str.strip().str.upper())
                  .drop_duplicates("_k").set_index("_k"))
    keys = mappings["rtx_code"].astype(str).str.strip().str.upper()
    out = mappings.copy()
    for f in ("category", "product_group", "service_line", "rtx_class", "rtx_description"):
        if f not in lut.columns:
            continue
        mapped = keys.map(lut[f])
        stored = out[f] if f in out.columns else ""
        out[f] = mapped.where(mapped.notna(), stored)
    # Canonicalize rtx_code to the catalog's casing for resolved rows. Some
    # exemplars stored it wrong-case ("Pest-1-5-1"); downstream comparisons
    # (e.g. exemplar consensus in confidence.py) are case-SENSITIVE, so a
    # wrong-case code silently never counts toward its own family's consensus.
    canon = keys.map(lut["rtx_code"]) if "rtx_code" in lut.columns else pd.Series(index=out.index, dtype=object)
    out["rtx_code"] = canon.where(canon.notna(), out["rtx_code"])
    return out


def load_mappings() -> pd.DataFrame:
    """Unified labeled (standalone → RTX) corpus of VERIFIED standalones only.

    Greg + Cooper are signed off. Assured was excluded while under review and
    its workbook has been dropped from the project; add a new ``_load_*`` here
    to bring another verified standalone into the exemplar corpus.

    Analyst-approved corrections (``reviewed_mappings.xlsx``) are unioned in via
    ``_load_reviewed_mappings`` — the compounding loop that lets a human fix stop
    the same mistake from recurring.

    The RTX-side hierarchy is re-derived from the live catalog (not the stored
    workbook columns) so exemplars never carry a stale taxonomy into the prompt.
    """
    parts = [_load_greg_mappings(), _load_cooper_mappings(),
             *_load_extra_prod_mappings(), _load_reviewed_mappings()]
    parts = [p for p in parts if not p.empty]
    cols = ["standalone", "source_code", "source_description",
            "rtx_code", "rtx_description", "category", "product_group",
            "service_line", "rtx_class"]
    unified = pd.concat([p.reindex(columns=p.columns.union(cols)) for p in parts], ignore_index=True)
    # Light cleanup
    for c in ("source_code", "rtx_code"):
        if c in unified.columns:
            unified[c] = unified[c].astype(str).str.strip()
    return _apply_catalog_hierarchy(unified, load_rtx())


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
