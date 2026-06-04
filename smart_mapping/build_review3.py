"""Generate 3-sheet analyst-review workbooks (Mapped / Needs Review / Candidates top-8)
for one or more standalones. Mirrors the agreed structure."""
import sys, warnings
from pathlib import Path
import pandas as pd
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from smart_mapping.pipeline import map_row
from smart_mapping.retrieve import get_retriever

REPO=Path(__file__).resolve().parent.parent
CONFIG=[
 ('schendel', REPO/'input/schendel_devcodes.xlsx', REPO/'observations/Schendel_analyst_review.xlsx'),
 ('oconnor',  REPO/'input/oconnor_devcodes.xlsx',  REPO/'observations/Oconnor_analyst_review.xlsx'),
 ('holders',  REPO/'input/HoldersDevCodes.xlsx',   REPO/'observations/Holders_analyst_review.xlsx'),
]
NAVY='1F355E'; YEL='FFF2CC'; AMB='7F5F00'; GREEN=PatternFill('solid',fgColor='C6EFCE')
thin=Side(border_style='thin',color='CCCCCC'); BORDER=Border(left=thin,right=thin,top=thin,bottom=thin)
MH=['standalone','source_code','source_description','rtx_code','rtx_description','category','product_group','service_line','jrp','confidence','needs_review','rationale (plain English)']
MW=[10,16,30,15,30,12,20,14,6,11,18,55]
CH=['source_code','source_description','chosen_rtx','confidence']+[f'candidate_{i}' for i in range(1,9)]
CW=[16,30,16,11]+[26]*8
DGREEN='1B5E20'

def style_mapped(ws,rows):
    ws.append(MH)
    for c in range(1,len(MH)+1):
        cell=ws.cell(row=1,column=c); cell.fill=PatternFill('solid',fgColor=NAVY); cell.font=Font(color='FFFFFF',bold=True); cell.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True)
    for row in rows:
        ws.append(row); ri=ws.max_row
        for c in range(1,len(MH)+1):
            cell=ws.cell(row=ri,column=c); cell.border=BORDER; cell.alignment=Alignment(vertical='top',wrap_text=True)
    for i,w in enumerate(MW,1): ws.column_dimensions[get_column_letter(i)].width=w
    ws.freeze_panes='D2'; ws.auto_filter.ref=ws.dimensions

r=get_retriever()
for standalone,inp,out in CONFIG:
    rows=pd.read_excel(inp,dtype=str).fillna('').to_dict('records')
    mapped=[]; review=[]; cand=[]
    n=len(rows)
    for i,row in enumerate(rows,1):
        code=str(row.get('service_code','')).strip(); desc=str(row.get('description','')).strip()
        if not code: continue
        try:
            m=map_row(standalone=standalone,source_code=code,source_description=desc,retriever=r)
            nr='YES — please review' if m.escalate else 'no'
            rec=[standalone,code,desc,m.rtx_code,m.rtx_description,m.category,m.product_group,m.service_line,m.jrp,round(m.confidence,3),nr,m.rationale]
            mapped.append(rec)
            if m.escalate: review.append(rec)
            cells=[]
            for c in (m.rtx_candidates or [])[:8]:
                star='★ ' if c.rtx_code==m.rtx_code else ''
                cells.append(f"{star}{c.rtx_code} · {c.rtx_description} · {c.score:.2f}")
            cells+=['']*(8-len(cells))
            cand.append([code,desc,m.rtx_code,round(m.confidence,3)]+cells)
            sys.stderr.write(f"[{standalone} {i}/{n}] {code} -> {m.rtx_code} {m.confidence:.2f}{' ESC' if m.escalate else ''}\n"); sys.stderr.flush()
        except Exception as e:
            sys.stderr.write(f"[{standalone} {i}/{n}] {code} ERROR {e}\n"); sys.stderr.flush()
            rec=[standalone,code,desc,'','','','','','','','ERROR',str(e)]; mapped.append(rec); cand.append([code,desc,'ERROR','']+['']*8)
    wb=openpyxl.Workbook()
    style_mapped(wb.active,mapped); wb.active.title='Mapped'
    style_mapped(wb.create_sheet('Needs Review'),review)
    cs=wb.create_sheet('Candidates')
    cs.append(['LEGEND — candidate_1…8 are the retrieved shortlist (CODE · DESCRIPTION · score); ★ (green) = the code the LLM chose.']); cs.append([]); cs.append(CH)
    for c in range(1,len(CH)+1):
        cell=cs.cell(row=3,column=c); cell.fill=PatternFill('solid',fgColor=YEL); cell.font=Font(color=AMB,bold=True); cell.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True)
    for row in cand:
        cs.append(row); ri=cs.max_row
        for c in range(1,len(CH)+1):
            cell=cs.cell(row=ri,column=c); cell.border=BORDER; cell.alignment=Alignment(vertical='top',wrap_text=True)
            if c>=5 and cell.value and '★' in str(cell.value):
                cell.fill=GREEN; cell.font=Font(bold=True,color=DGREEN)
    for i,w in enumerate(CW,1): cs.column_dimensions[get_column_letter(i)].width=w
    cs.freeze_panes='E4'; cs.auto_filter.ref='A3:%s%d'%(get_column_letter(len(CH)),cs.max_row)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore'); wb.save(out)
    sys.stderr.write(f"=== SAVED {out.name}: mapped={len(mapped)} review={len(review)} ===\n"); sys.stderr.flush()
print("ALL DONE")
