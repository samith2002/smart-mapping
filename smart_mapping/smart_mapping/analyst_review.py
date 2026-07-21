"""Analyst-review workbook writer.

Produces the 3-sheet deliverable analysts work from:

  * Mapped       — every input row, with the chosen RTX code + plain-English rationale.
  * Needs Review — only the rows the engine flagged (escalate) — same columns.
  * Candidates   — for the flagged rows only: the retrieved shortlist (top-8),
                   each as "CODE · DESCRIPTION · score"; the chosen code is
                   marked with a ★ and a green cell.

`rows` is a list of dicts, one per mapped row, with keys:
    standalone, source_code, source_description, rtx_code, rtx_description,
    category, product_group, service_line, jrp, confidence (float),
    escalate (bool), rationale (str),
    candidates: list[{"code": str, "desc": str, "score": float}]  (best-first)
"""
from __future__ import annotations

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

NAVY = PatternFill("solid", fgColor="1F355E")
AMBER = PatternFill("solid", fgColor="FFF2CC")
GREEN = PatternFill("solid", fgColor="C6EFCE")
HDR_WHITE = Font(bold=True, color="FFFFFF")
HDR_DARK = Font(bold=True, color="1F355E")
BOLD = Font(bold=True)

MAPPED_COLS = [
    "standalone", "source_code", "source_description", "rtx_code",
    "rtx_description", "category", "product_group", "service_line", "jrp",
    "confidence", "needs_review", "rationale (plain English)",
]
CAND_COLS = ["source_code", "source_description", "chosen_rtx", "confidence"] + \
            [f"candidate_{i}" for i in range(1, 9)]
LEGEND = ("LEGEND — candidate_1…8 are the retrieved shortlist "
          "(CODE · DESCRIPTION · score); ★ (green) = the code the LLM chose.  "
          "(Only codes flagged for review are listed.)")
_WIDTHS = {"source_description": 34, "rtx_description": 32,
           "rationale (plain English)": 60}
_CAND_WIDTH = 30


def _mapped_row(r: dict) -> list:
    return [
        r.get("standalone", ""), r.get("source_code", ""),
        r.get("source_description", ""), r.get("rtx_code", ""),
        r.get("rtx_description", ""), r.get("category", ""),
        r.get("product_group", ""), r.get("service_line", ""), r.get("jrp", ""),
        round(float(r.get("confidence") or 0.0), 3),
        "YES — please review" if r.get("escalate") else "no",
        r.get("rationale", ""),
    ]


def _write_grid(ws, headers, data_rows, header_font, header_fill, start_row=1):
    for j, h in enumerate(headers, 1):
        c = ws.cell(start_row, j, h)
        c.font = header_font
        c.fill = header_fill
        if h in _WIDTHS:
            ws.column_dimensions[c.column_letter].width = _WIDTHS[h]
    for i, vals in enumerate(data_rows, start_row + 1):
        for j, v in enumerate(vals, 1):
            ws.cell(i, j, v)


def _candidate_cells(r: dict):
    """Top-8 candidates as display strings; ensure the chosen code is shown."""
    chosen = str(r.get("rtx_code") or "").strip()
    cands = list(r.get("candidates") or [])
    if chosen and not any(str(c["code"]).strip() == chosen for c in cands):
        # chosen came from a KB pin / fallback and isn't in the shortlist — show it first
        cands = [{"code": chosen, "desc": r.get("rtx_description", ""), "score": None}] + cands
    out = []
    for c in cands[:8]:
        score = c.get("score")
        score_txt = f"{float(score):.2f}" if score is not None else "(chosen)"
        text = f"{c['code']} · {c.get('desc', '')} · {score_txt}"
        out.append((text, str(c["code"]).strip() == chosen))
    return out


def write_analyst_review(rows: list[dict], path: str) -> str:
    """Write the 3-sheet analyst-review workbook to `path`."""
    review = [r for r in rows if r.get("escalate")]
    wb = Workbook()

    # --- Sheet 1: Mapped (all rows) ---
    ws = wb.active
    ws.title = "Mapped"
    _write_grid(ws, MAPPED_COLS, [_mapped_row(r) for r in rows], HDR_WHITE, NAVY)

    # --- Sheet 2: Needs Review (escalated only) ---
    nr = wb.create_sheet("Needs Review")
    _write_grid(nr, MAPPED_COLS, [_mapped_row(r) for r in review], HDR_WHITE, NAVY)

    # --- Sheet 3: Candidates (escalated only) ---
    cs = wb.create_sheet("Candidates")
    # Legend as a full-width banner MERGED across all candidate columns — so it
    # reads as one line instead of stacking vertically in the narrow column A
    # (which distorted the whole sheet).
    cs.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(CAND_COLS))
    lc = cs.cell(1, 1, LEGEND)
    lc.alignment = Alignment(wrap_text=True, vertical="center", horizontal="left")
    lc.font = Font(italic=True, color="1F355E")
    cs.row_dimensions[1].height = 28
    for j, h in enumerate(CAND_COLS, 1):
        c = cs.cell(3, j, h)
        c.font = HDR_DARK
        c.fill = AMBER
        if j >= 5:
            cs.column_dimensions[c.column_letter].width = _CAND_WIDTH
    cs.column_dimensions["A"].width = 16
    cs.column_dimensions["B"].width = _WIDTHS["source_description"]
    cs.column_dimensions["C"].width = 16
    cs.column_dimensions["D"].width = 10
    for i, r in enumerate(review, 4):
        cs.cell(i, 1, r.get("source_code", ""))
        cs.cell(i, 2, r.get("source_description", ""))
        cs.cell(i, 3, r.get("rtx_code", ""))
        cs.cell(i, 4, round(float(r.get("confidence") or 0.0), 3))
        for k, (text, is_chosen) in enumerate(_candidate_cells(r)):
            cell = cs.cell(i, 5 + k, ("★ " + text) if is_chosen else text)
            if is_chosen:
                cell.font = BOLD
                cell.fill = GREEN

    wb.save(path)
    return path
