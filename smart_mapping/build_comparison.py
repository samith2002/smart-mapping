"""Build a 3-way colored Excel comparison: OLD engine vs NEW (KB) engine vs HUMAN.

Usage:
    python build_comparison.py
"""

from __future__ import annotations

import csv
from pathlib import Path

import openpyxl
import pandas as pd
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent.parent
SMAP = Path(__file__).resolve().parent

OLD_CSV = SMAP / "holders_mapped.csv"        # original (no KB)
NEW_CSV = SMAP / "holders_mapped_kb.csv"     # with KB
HUMAN_XLSX = Path("/Users/siddo/Downloads/HoldersDevCodes (1).xlsx")
OUT_XLSX = ROOT / "Holders_Comparison_KB.xlsx"


# ---------------------------------------------------------------------------
# Load data sources
# ---------------------------------------------------------------------------


def load_rtx_descriptions() -> dict[str, str]:
    """Map RTX code -> description (used for alias detection)."""
    code_to_desc: dict[str, str] = {}
    rtx = pd.read_excel(ROOT / "RTX_TERM_Reference_sheet.xlsx",
                        sheet_name="RTX_Reference_Sheet", header=1)
    rtx.columns = [str(c).strip() for c in rtx.columns]
    desc_col = rtx.columns[1]
    for _, r in rtx.iterrows():
        c = str(r.get("Service_Code", "")).strip()
        d = str(r.get(desc_col, "") or "").strip()
        if c:
            code_to_desc[c] = d
    rnapp = pd.read_excel(ROOT / "AssuredServiceCode_RNAPPSC_MAPPED 1.xlsx",
                          sheet_name="RNAPPServiceCodes")
    for _, r in rnapp.iterrows():
        c = str(r.get("Service_Code", "")).strip()
        d = str(r.get("Service_Code_Description", "") or "").strip()
        if c and c not in code_to_desc:
            code_to_desc[c] = d
    return code_to_desc


def load_human() -> dict[str, dict]:
    wb = openpyxl.load_workbook(HUMAN_XLSX, data_only=True)
    ws = wb["Sheet1"]
    hdr = [c for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
    out: dict[str, dict] = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        d = dict(zip(hdr, row))
        code = d.get("service_code")
        if not code:
            continue
        out[str(code).strip()] = {
            "description": d.get("description") or "",
            "rtx_code": str(d.get("rtx_service_code") or "").strip(),
            "rtx_desc": str(d.get("service_desc") or "").strip(),
            "rtx_pg": str(d.get("rtx_product_group") or "").strip(),
            "jrp": str(d.get("rtx_service_type") or "").strip(),
        }
    return out


def load_engine(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    with path.open() as f:
        return {r["source_code"]: r for r in csv.DictReader(f)}


# ---------------------------------------------------------------------------
# Match classification
# ---------------------------------------------------------------------------


def classify(human_code: str, engine_code: str, human_pg: str, engine_pg: str,
             code_to_desc: dict[str, str]) -> str:
    if not human_code:
        return "NO_HUMAN_LABEL"
    if not engine_code:
        return "NO_ENGINE_OUTPUT"
    h, e = human_code.strip(), engine_code.strip()
    if h == e:
        return "EXACT"
    dh = code_to_desc.get(h, "").lower()
    de = code_to_desc.get(e, "").lower()
    if dh and de and dh == de:
        return "ALIAS"
    if human_pg and engine_pg and human_pg.lower() == engine_pg.lower():
        return "NEAR_SAME_PG"
    return "MISS"


# ---------------------------------------------------------------------------
# Excel builders
# ---------------------------------------------------------------------------


FILLS = {
    "EXACT":            PatternFill("solid", fgColor="C6EFCE"),  # green
    "ALIAS":            PatternFill("solid", fgColor="C6EFCE"),  # green
    "NEAR_SAME_PG":     PatternFill("solid", fgColor="FFEB9C"),  # yellow
    "MISS":             PatternFill("solid", fgColor="FFC7CE"),  # red
    "NO_HUMAN_LABEL":   PatternFill("solid", fgColor="D9D9D9"),  # grey
    "NO_ENGINE_OUTPUT": PatternFill("solid", fgColor="D9D9D9"),
    "IMPROVED":         PatternFill("solid", fgColor="B7DEE8"),  # cyan — old miss, new hit
    "REGRESSED":        PatternFill("solid", fgColor="FFB7B7"),  # darker red — old hit, new miss
    "UNCHANGED":        PatternFill(),
}


def main():
    code_to_desc = load_rtx_descriptions()
    human = load_human()
    old = load_engine(OLD_CSV)
    new = load_engine(NEW_CSV)

    if not new:
        raise SystemExit("No NEW results found — run the KB-enabled batch first.")

    wb = openpyxl.Workbook()
    sh = wb.active
    sh.title = "Old vs New vs Human"

    headers = [
        "service_code", "description", "active",
        "human_rtx_code", "human_desc", "human_pg", "human_jrp",
        "old_rtx_code", "old_desc", "old_pg", "old_jrp",
        "old_match", "old_confidence", "old_pattern", "old_escalate",
        "new_rtx_code", "new_desc", "new_pg", "new_jrp",
        "new_match", "new_confidence", "new_pattern", "new_escalate",
        "delta",                # IMPROVED / REGRESSED / UNCHANGED
        "rules_fired",          # which KB rules contributed
        "drift_alternative",
        "new_rationale",
    ]
    sh.append(headers)

    # Header style
    hfill = PatternFill("solid", fgColor="305496")
    hfont = Font(color="FFFFFF", bold=True)
    for c in range(1, len(headers) + 1):
        cell = sh.cell(row=1, column=c)
        cell.fill = hfill
        cell.font = hfont
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    thin = Side(border_style="thin", color="CCCCCC")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    delta_counts = {"IMPROVED": 0, "REGRESSED": 0, "UNCHANGED": 0}
    old_match_counts = {"EXACT": 0, "ALIAS": 0, "NEAR_SAME_PG": 0, "MISS": 0,
                        "NO_HUMAN_LABEL": 0, "NO_ENGINE_OUTPUT": 0}
    new_match_counts = dict(old_match_counts)

    for code, hg in human.items():
        og = old.get(code, {})
        ng = new.get(code, {})

        old_rtx = (og.get("rtx_code") or "").strip()
        new_rtx = (ng.get("rtx_code") or "").strip()
        old_pg = (og.get("product_group") or "").strip()
        new_pg = (ng.get("product_group") or "").strip()

        old_match = classify(hg["rtx_code"], old_rtx, hg["rtx_pg"], old_pg, code_to_desc)
        new_match = classify(hg["rtx_code"], new_rtx, hg["rtx_pg"], new_pg, code_to_desc)
        old_match_counts[old_match] = old_match_counts.get(old_match, 0) + 1
        new_match_counts[new_match] = new_match_counts.get(new_match, 0) + 1

        # Delta
        old_correct = old_match in ("EXACT", "ALIAS")
        new_correct = new_match in ("EXACT", "ALIAS")
        if old_correct == new_correct:
            # Also count yellow->green as improvement
            old_close = old_match == "NEAR_SAME_PG"
            new_close = new_match == "NEAR_SAME_PG"
            if old_close and new_correct:
                delta = "IMPROVED"
            elif new_close and old_correct:
                delta = "REGRESSED"
            else:
                delta = "UNCHANGED"
        elif new_correct and not old_correct:
            delta = "IMPROVED"
        else:
            delta = "REGRESSED"
        delta_counts[delta] += 1

        sh.append([
            code, hg["description"], "",
            hg["rtx_code"], hg["rtx_desc"], hg["rtx_pg"], hg["jrp"],
            old_rtx, code_to_desc.get(old_rtx, og.get("rtx_description", "")),
            old_pg, og.get("jrp", ""),
            old_match, og.get("confidence", ""), og.get("pattern", ""), og.get("escalate", ""),
            new_rtx, code_to_desc.get(new_rtx, ng.get("rtx_description", "")),
            new_pg, ng.get("jrp", ""),
            new_match, ng.get("confidence", ""), ng.get("pattern", ""), ng.get("escalate", ""),
            delta,
            ng.get("rules_fired", ""),
            ng.get("drift_alternative", ""),
            ng.get("rationale", ""),
        ])

        row_idx = sh.max_row
        delta_fill = FILLS.get(delta, PatternFill())
        old_fill = FILLS.get(old_match, PatternFill())
        new_fill = FILLS.get(new_match, PatternFill())

        for col in range(1, len(headers) + 1):
            cell = sh.cell(row=row_idx, column=col)
            cell.border = border
            cell.alignment = Alignment(vertical="top", wrap_text=True)

        # Column-specific coloring: old_match column, new_match column, delta column
        sh.cell(row=row_idx, column=headers.index("old_match") + 1).fill = old_fill
        sh.cell(row=row_idx, column=headers.index("new_match") + 1).fill = new_fill
        sh.cell(row=row_idx, column=headers.index("delta") + 1).fill = delta_fill

    # Column widths
    widths = {
        "service_code": 14, "description": 32, "active": 8,
        "human_rtx_code": 16, "human_desc": 32, "human_pg": 18, "human_jrp": 8,
        "old_rtx_code": 16, "old_desc": 32, "old_pg": 18, "old_jrp": 8,
        "old_match": 14, "old_confidence": 11, "old_pattern": 18, "old_escalate": 10,
        "new_rtx_code": 16, "new_desc": 32, "new_pg": 18, "new_jrp": 8,
        "new_match": 14, "new_confidence": 11, "new_pattern": 18, "new_escalate": 10,
        "delta": 12, "rules_fired": 38, "drift_alternative": 18, "new_rationale": 60,
    }
    for i, h in enumerate(headers, 1):
        sh.column_dimensions[get_column_letter(i)].width = widths.get(h, 14)
    sh.freeze_panes = "A2"
    sh.auto_filter.ref = sh.dimensions

    # =====================================================================
    # Summary sheet
    # =====================================================================
    summary = wb.create_sheet("Summary")
    summary["A1"] = "Holders Smart Mapping — Old vs New (with KB)"
    summary["A1"].font = Font(bold=True, size=14)

    summary.append([])
    summary.append(["Rows total", len(human)])
    labeled = sum(v for k, v in old_match_counts.items()
                   if k not in ("NO_HUMAN_LABEL", "NO_ENGINE_OUTPUT"))
    summary.append(["Rows human labeled", labeled])

    summary.append([])
    summary.append(["Match category", "OLD count", "OLD %", "NEW count", "NEW %", "Change"])
    for cat in ["EXACT", "ALIAS", "NEAR_SAME_PG", "MISS"]:
        ocnt = old_match_counts.get(cat, 0)
        ncnt = new_match_counts.get(cat, 0)
        opct = (100 * ocnt / labeled) if labeled else 0
        npct = (100 * ncnt / labeled) if labeled else 0
        chg = ncnt - ocnt
        summary.append([cat, ocnt, f"{opct:.1f}%", ncnt, f"{npct:.1f}%",
                        f"{'+' if chg > 0 else ''}{chg}"])

    summary.append([])
    summary.append(["Strict accuracy (EXACT+ALIAS)"])
    o_strict = old_match_counts.get("EXACT", 0) + old_match_counts.get("ALIAS", 0)
    n_strict = new_match_counts.get("EXACT", 0) + new_match_counts.get("ALIAS", 0)
    summary.append(["OLD", f"{o_strict}/{labeled}", f"{100*o_strict/labeled:.1f}%"])
    summary.append(["NEW", f"{n_strict}/{labeled}", f"{100*n_strict/labeled:.1f}%"])
    summary.append(["LIFT", f"+{n_strict - o_strict}", f"+{100*(n_strict-o_strict)/labeled:.1f} pts"])

    summary.append([])
    summary.append(["Soft accuracy (EXACT+ALIAS+NEAR_SAME_PG)"])
    o_soft = o_strict + old_match_counts.get("NEAR_SAME_PG", 0)
    n_soft = n_strict + new_match_counts.get("NEAR_SAME_PG", 0)
    summary.append(["OLD", f"{o_soft}/{labeled}", f"{100*o_soft/labeled:.1f}%"])
    summary.append(["NEW", f"{n_soft}/{labeled}", f"{100*n_soft/labeled:.1f}%"])
    summary.append(["LIFT", f"+{n_soft - o_soft}", f"+{100*(n_soft-o_soft)/labeled:.1f} pts"])

    summary.append([])
    summary.append(["Per-row delta"])
    for k, v in delta_counts.items():
        summary.append([k, v])

    for col, w in [(1, 18), (2, 14), (3, 12), (4, 14), (5, 12), (6, 12)]:
        summary.column_dimensions[get_column_letter(col)].width = w

    wb.save(OUT_XLSX)
    print(f"Saved: {OUT_XLSX}")
    print()
    print(f"OLD strict accuracy:  {o_strict}/{labeled} = {100*o_strict/labeled:.1f}%")
    print(f"NEW strict accuracy:  {n_strict}/{labeled} = {100*n_strict/labeled:.1f}%")
    print(f"LIFT:                 +{n_strict - o_strict} rows  ({100*(n_strict-o_strict)/labeled:+.1f} pts)")
    print()
    print(f"Per-row delta:  IMPROVED={delta_counts['IMPROVED']}  "
          f"REGRESSED={delta_counts['REGRESSED']}  UNCHANGED={delta_counts['UNCHANGED']}")


if __name__ == "__main__":
    main()
