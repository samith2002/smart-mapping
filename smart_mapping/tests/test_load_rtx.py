"""load_rtx must read BOTH the legacy and the current RTX catalog exports.

The client re-sends the catalog and its shape drifts between exports (sheet
renamed — with a trailing space — header row moved, columns went from spaced to
underscored, 6 categories collapsed to 3, and some descriptions arrived HTML-
escaped). load_rtx adapts to their file rather than us editing it, so both
shapes must round-trip through one code path.
"""
import os

import pandas as pd
import pytest

from smart_mapping import data


def _rows(n: int) -> list[dict]:
    # Enough synthetic codes to clear the sanity floor (700), plus real values.
    return [{"code": f"PEST-1-5-{i}", "desc": f"service {i}",
             "cat": "Pest", "pg": "General Pest", "sl": "GPC", "cls": "395R"}
            for i in range(n)]


def _write_new_format(path, extra=None):
    """Current export: sheet name with a trailing space, header on row 0,
    underscored column names, exactly 3 categories, an &amp; description."""
    rows = _rows(800)
    rows.append({"code": "TERM-2-2-38", "desc": "SENTRICON &amp; BAIT",
                 "cat": "Termite", "pg": "Subterranean", "sl": "Sub", "cls": "372R"})
    rows.append({"code": "HB-1", "desc": "gutter", "cat": "Home & Bldg Services",
                 "pg": "Wildlife", "sl": "Excl", "cls": "395J"})
    if extra:
        rows.extend(extra)
    df = pd.DataFrame([{
        "Service_Code": r["code"], "Service_Code_Description": r["desc"],
        "Type": "Service", "Category": r["cat"], "Product_Group": r["pg"],
        "Service_Line": r["sl"], "Level4": None, "Level5": None,
        "LOB": 395, "LOB_Description": "x", "Service_Class_Code": r["cls"],
    } for r in rows])
    with pd.ExcelWriter(path) as w:
        df.to_excel(w, sheet_name="RNA PP Service Code to Product ", index=False)


def _write_old_format(path):
    """Legacy export: 'RTX_Reference_Sheet', a section-label row above the header
    (header on row 1), spaced column names, an Innovation column, 6 categories."""
    cats = ["Pest", "Termite", "Lawn", "Home & Bldg Services", "Hygiene & Odor", "Other"]
    rows = _rows(800)
    for i, r in enumerate(rows):
        r["cat"] = cats[i % len(cats)]
    df = pd.DataFrame([{
        "Service_Code": r["code"],
        "Service_Code_Description - Updated 1/2/25 from latest list": r["desc"],
        "Type": "Service", "Category": r["cat"], "Product Group": r["pg"],
        "Service Line": r["sl"], "LOB": 395, "LOB_Description": "x",
        "Class": r["cls"], "Innovation": "",
    } for r in rows])
    # startrow=1 leaves row 0 empty so the header lands on row 1, as in the export.
    with pd.ExcelWriter(path) as w:
        df.to_excel(w, sheet_name="RTX_Reference_Sheet", index=False, startrow=1)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_MAPPING_DATA_DIR", str(tmp_path))
    return tmp_path


def test_new_format_loads_and_normalizes(data_dir):
    _write_new_format(data_dir / "RTX_TERM_Reference_sheet.xlsx")
    df = data.load_rtx()
    # internal column names regardless of the underscored source headers
    assert {"rtx_code", "rtx_description", "category",
            "product_group", "service_line", "rtx_class"} <= set(df.columns)
    assert sorted(df["category"].unique()) == ["Home & Bldg Services", "Pest", "Termite"]
    # &amp; was unescaped
    desc = df.loc[df.rtx_code == "TERM-2-2-38", "rtx_description"].iloc[0]
    assert desc == "SENTRICON & BAIT"
    assert not df["rtx_description"].str.contains("&amp;").any()
    # Innovation / Level4 / Level5 dropped, not carried
    assert "innovation" not in df.columns and "level4" not in df.columns


def test_legacy_format_still_loads(data_dir):
    _write_old_format(data_dir / "RTX_TERM_Reference_sheet.xlsx")
    df = data.load_rtx()
    assert {"rtx_code", "product_group", "service_line", "rtx_class"} <= set(df.columns)
    assert len(df) == 800
    # header row correctly detected below the section-label row
    assert df["rtx_code"].iloc[0] == "PEST-1-5-0"


def test_trailing_space_sheet_name_is_matched(data_dir):
    _write_new_format(data_dir / "RTX_TERM_Reference_sheet.xlsx")
    # would raise if the trailing-space tab weren't matched
    assert len(data.load_rtx()) >= 800


def test_mis_parsed_sheet_fails_loudly(data_dir):
    # A tiny/garbage sheet must raise, not silently return a broken catalog.
    pd.DataFrame({"Service_Code": ["A"], "Category": ["Pest"]}).to_excel(
        data_dir / "RTX_TERM_Reference_sheet.xlsx",
        sheet_name="RNA PP Service Code to Product ", index=False)
    with pytest.raises(ValueError):
        data.load_rtx()
