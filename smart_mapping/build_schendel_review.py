"""Generate Schendel analyst-review workbook (Mapped + Candidates), mirroring
the O'Connor analyst-review format. Runs the full pipeline per row to capture
the candidate shortlist."""
import sys, warnings
from pathlib import Path
import pandas as pd
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from smart_mapping.pipeline import map_row
from smart_mapping.retrieve import get_retriever

REPO=Path(__file__).resolve().parent.parent
IN=REPO/'input/schendel_devcodes.xlsx'
OUT=REPO/'observations/Schendel_analyst_review.xlsx'
STANDALONE='schendel'

rows=pd.read_excel(IN,dtype=str).fillna('').to_dict('records')
r=get_retriever()
mapped=[]; cand=[]
n=len(rows)
for i,row in enumerate(rows,1):
    code=str(row.get('service_code','')).strip()
    desc=str(row.get('description','')).strip()
    if not code: continue
    try:
        m=map_row(standalone=STANDALONE,source_code=code,source_description=desc,retriever=r)
        nr='YES — please review' if m.escalate else 'no'
        mapped.append([STANDALONE,code,desc,m.rtx_code,m.rtx_description,m.category,
                       m.product_group,m.service_line,m.jrp,round(m.confidence,3),nr,m.rationale])
        cells=[]
        for c in (m.rtx_candidates or [])[:6]:
            star='★ ' if c.rtx_code==m.rtx_code else ''
            cells.append(f"{star}{c.rtx_code} · {c.rtx_description} · {c.score:.2f}")
        cells+=['']*(6-len(cells))
        cand.append([code,desc,m.rtx_code,round(m.confidence,3)]+cells)
        sys.stderr.write(f"[{i}/{n}] {code} -> {m.rtx_code} conf={m.confidence:.2f}{' ESC' if m.escalate else ''}\n"); sys.stderr.flush()
    except Exception as e:
        sys.stderr.write(f"[{i}/{n}] {code} ERROR {e}\n"); sys.stderr.flush()
        mapped.append([STANDALONE,code,desc,'','','','','','','','ERROR',str(e)])
        cand.append([code,desc,'ERROR',''] + ['']*6)

NAVY='1F355E'; YEL='FFF2CC'; AMB='7F5F00'
thin=Side(border_style='thin',color='CCCCCC'); BORDER=Border(left=thin,right=thin,top=thin,bottom=thin)
wb=openpyxl.Workbook()
# Mapped
ws=wb.active; ws.title='Mapped'
mh=['standalone','source_code','source_description','rtx_code','rtx_description','category','product_group','service_line','jrp','confidence','needs_review','rationale (plain English)']
ws.append(mh)
for c in range(1,len(mh)+1):
    cell=ws.cell(row=1,column=c); cell.fill=PatternFill('solid',fgColor=NAVY); cell.font=Font(color='FFFFFF',bold=True)
    cell.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True)
for rrow in mapped:
    ws.append(rrow); ri=ws.max_row
    for c in range(1,len(mh)+1):
        cell=ws.cell(row=ri,column=c); cell.border=BORDER; cell.alignment=Alignment(vertical='top',wrap_text=True)
for i,w in enumerate([10,16,30,15,30,12,20,14,6,11,18,55],1): ws.column_dimensions[get_column_letter(i)].width=w
ws.freeze_panes='D2'; ws.auto_filter.ref=ws.dimensions
# Candidates
cs=wb.create_sheet('Candidates')
cs.append(['LEGEND — candidate_1…6 are the retrieved shortlist (CODE · DESCRIPTION · score); ★ = the code the LLM chose.'])
cs.append([])
ch=['source_code','source_description','chosen_rtx','confidence','candidate_1','candidate_2','candidate_3','candidate_4','candidate_5','candidate_6']
cs.append(ch)
for c in range(1,len(ch)+1):
    cell=cs.cell(row=3,column=c); cell.fill=PatternFill('solid',fgColor=YEL); cell.font=Font(color=AMB,bold=True)
    cell.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True)
for rrow in cand:
    cs.append(rrow); ri=cs.max_row
    for c in range(1,len(ch)+1):
        cell=cs.cell(row=ri,column=c); cell.border=BORDER; cell.alignment=Alignment(vertical='top',wrap_text=True)
for i,w in enumerate([16,30,16,11,26,26,26,26,26,26],1): cs.column_dimensions[get_column_letter(i)].width=w
cs.freeze_panes='E4'; cs.auto_filter.ref='A3:%s%d'%(get_column_letter(len(ch)),cs.max_row)
with warnings.catch_warnings():
    warnings.simplefilter('ignore'); wb.save(OUT)
print(f"DONE -> {OUT} | rows={len(mapped)} escalate={sum(1 for x in mapped if x[10]=='YES — please review')}")
