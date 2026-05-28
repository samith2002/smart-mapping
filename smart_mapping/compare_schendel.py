"""Compare Schendel KB-engine output vs human-filled ground truth -> colored Excel."""
import csv, openpyxl, pandas as pd
from pathlib import Path
from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
from openpyxl.utils import get_column_letter

ROOT = Path("/Users/siddo/Desktop/Smart Mapping")
NEW_CSV = ROOT / "smart_mapping/schendel_mapped.csv"
HUMAN_XLSX = Path("/Users/siddo/Downloads/schendel_devcodes.xlsx")
OUT_XLSX = ROOT / "Schendel_KB_vs_Human.xlsx"

code_to_desc = {}
rtx = pd.read_excel(ROOT/"RTX_TERM_Reference_sheet.xlsx", sheet_name="RTX_Reference_Sheet", header=1)
rtx.columns = [str(c).strip() for c in rtx.columns]
for _, r in rtx.iterrows():
    c = str(r.get("Service_Code","")).strip(); d = str(r.get(rtx.columns[1],"") or "").strip()
    if c: code_to_desc[c] = d
rnapp = pd.read_excel(ROOT/"AssuredServiceCode_RNAPPSC_MAPPED 1.xlsx", sheet_name="RNAPPServiceCodes")
for _, r in rnapp.iterrows():
    c = str(r.get("Service_Code","")).strip(); d = str(r.get("Service_Code_Description","") or "").strip()
    if c and c not in code_to_desc: code_to_desc[c] = d

wb = openpyxl.load_workbook(HUMAN_XLSX, data_only=True); ws = wb["Sheet1"]
hdr = [c for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
human = {}
for row in ws.iter_rows(min_row=2, values_only=True):
    d = dict(zip(hdr, row)); code = d.get("service_code")
    if not code: continue
    human[str(code).strip()] = {
        "description": d.get("description") or "",
        "rtx_code": str(d.get("rtx_service_code") or "").strip(),
        "rtx_desc": str(d.get("service_desc") or "").strip(),
        "rtx_pg": str(d.get("rtx_product_group") or "").strip(),
        "jrp": str(d.get("rtx_service_type") or "").strip(),
    }
new = {}
with NEW_CSV.open() as f:
    for r in csv.DictReader(f): new[r["source_code"]] = r

def classify(hc, ec, hpg, epg):
    if not hc: return "NO_HUMAN_LABEL","Human left blank (true unseen test)."
    if not ec: return "NO_ENGINE_OUTPUT","No engine output."
    if hc==ec: return "EXACT","Exact match."
    dh,de = code_to_desc.get(hc,"").lower(), code_to_desc.get(ec,"").lower()
    if dh and de and dh==de: return "ALIAS",f"Same description, equivalent codes ({hc}/{ec})."
    if hpg and epg and hpg.lower()==epg.lower(): return "NEAR_SAME_PG",f"Right PG ({hpg}), wrong sub-code. Engine {ec} / Human {hc}."
    return "MISS",f"Wrong family. Engine {ec} (PG {epg}) / Human {hc} (PG {hpg})."

FILLS = {"EXACT":PatternFill("solid",fgColor="C6EFCE"),"ALIAS":PatternFill("solid",fgColor="C6EFCE"),
         "NEAR_SAME_PG":PatternFill("solid",fgColor="FFEB9C"),"MISS":PatternFill("solid",fgColor="FFC7CE"),
         "NO_HUMAN_LABEL":PatternFill("solid",fgColor="D9D9D9"),"NO_ENGINE_OUTPUT":PatternFill("solid",fgColor="D9D9D9")}

out = openpyxl.Workbook(); sh = out.active; sh.title = "Schendel KB vs Human"
headers = ["service_code","description","human_rtx_code","human_desc","human_pg","human_jrp",
           "engine_rtx_code","engine_desc","engine_pg","engine_jrp","match","reason",
           "confidence","pattern","escalate","rules_fired","drift_alternative","rationale"]
sh.append(headers)
hf=PatternFill("solid",fgColor="305496"); hfont=Font(color="FFFFFF",bold=True)
for c in range(1,len(headers)+1):
    cell=sh.cell(row=1,column=c); cell.fill=hf; cell.font=hfont
    cell.alignment=Alignment(horizontal="left",vertical="center",wrap_text=True)
thin=Side(border_style="thin",color="CCCCCC"); border=Border(left=thin,right=thin,top=thin,bottom=thin)
counts={k:0 for k in FILLS}
for code,hg in human.items():
    ng=new.get(code,{}); ec=(ng.get("rtx_code") or "").strip(); epg=(ng.get("product_group") or "").strip()
    match,reason=classify(hg["rtx_code"],ec,hg["rtx_pg"],epg); counts[match]+=1
    sh.append([code,hg["description"],hg["rtx_code"],hg["rtx_desc"],hg["rtx_pg"],hg["jrp"],
               ec,code_to_desc.get(ec,ng.get("rtx_description","")),epg,ng.get("jrp",""),
               match,reason,ng.get("confidence",""),ng.get("pattern",""),ng.get("escalate",""),
               ng.get("rules_fired",""),ng.get("drift_alternative",""),ng.get("rationale","")])
    ri=sh.max_row; fill=FILLS.get(match,PatternFill())
    for col in range(1,len(headers)+1):
        cell=sh.cell(row=ri,column=col); cell.fill=fill; cell.border=border
        cell.alignment=Alignment(vertical="top",wrap_text=True)
widths={"service_code":16,"description":34,"human_rtx_code":16,"human_desc":32,"human_pg":18,"human_jrp":8,
        "engine_rtx_code":16,"engine_desc":32,"engine_pg":18,"engine_jrp":8,"match":14,"reason":58,
        "confidence":11,"pattern":18,"escalate":10,"rules_fired":40,"drift_alternative":18,"rationale":58}
for i,h in enumerate(headers,1): sh.column_dimensions[get_column_letter(i)].width=widths.get(h,14)
sh.freeze_panes="A2"; sh.auto_filter.ref=sh.dimensions

sm=out.create_sheet("Summary"); sm["A1"]="Schendel Smart Mapping (with KB) — Accuracy vs Human"
sm["A1"].font=Font(bold=True,size=14); sm.append([])
labeled=sum(v for k,v in counts.items() if k not in ("NO_HUMAN_LABEL","NO_ENGINE_OUTPUT"))
sm.append(["Total rows",len(human)]); sm.append(["Human labeled",labeled]); sm.append(["Human blank (true unseen)",counts["NO_HUMAN_LABEL"]])
sm.append([]); sm.append(["Match","Count","% labeled","Color"])
order=[("EXACT","GREEN"),("ALIAS","GREEN"),("NEAR_SAME_PG","YELLOW"),("MISS","RED")]
for k,color in order:
    pct=(100*counts[k]/labeled) if labeled else 0
    sm.append([k,counts[k],f"{pct:.1f}%",color])
for ri,(k,_) in enumerate(order,start=7): sm.cell(row=ri,column=4).fill=FILLS[k]
green=counts["EXACT"]+counts["ALIAS"]; yellow=counts["NEAR_SAME_PG"]; red=counts["MISS"]
sm.append([]); sm.append(["Strict (green)",f"{green}/{labeled}",f"{100*green/labeled:.1f}%" if labeled else ""])
sm.append(["+Yellow (right family)",f"{green+yellow}/{labeled}",f"{100*(green+yellow)/labeled:.1f}%" if labeled else ""])
sm.append(["Red misses",f"{red}/{labeled}",f"{100*red/labeled:.1f}%" if labeled else ""])
for col,w in [(1,26),(2,12),(3,14),(4,12)]: sm.column_dimensions[get_column_letter(col)].width=w
out.save(OUT_XLSX)
print(f"Saved: {OUT_XLSX}")
for k in ["EXACT","ALIAS","NEAR_SAME_PG","MISS","NO_HUMAN_LABEL"]: print(f"  {k:16s} {counts[k]}")
print(f"\nStrict (green): {green}/{labeled} = {100*green/labeled:.1f}%")
print(f"+Yellow:        {green+yellow}/{labeled} = {100*(green+yellow)/labeled:.1f}%")
