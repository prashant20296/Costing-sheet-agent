"""Read the 'Primary Costing Sheet (PCS)' of sales-order folders: the project's Job Costing Record.

usage: python scripts/order_pcs.py [ORDERS_ROOT=D:/Costing_sheet/sharepoint/Orders] [OUT=data/interim/order_pcs.csv]
The PCS (02. Project / 02. Project Estimation & Costing / 03. Primary Costing Sheet) heads its first sheet with
Material, Labor, OUTSOURCE, Total cost, PO price, Estimated Margin (%), Actual Price, Actual Margin value (%):
cost at order time and, where filled, after execution. 23 Dec: read for 12 of the 23 won inquiries whose inquiry
costing sheet the parser cannot read.
"""
import glob
import re
import sys
from pathlib import Path

import openpyxl
import pandas as pd

ROOT = sys.argv[1] if len(sys.argv) > 1 else "D:/Costing_sheet/sharepoint/Orders"
OUT = sys.argv[2] if len(sys.argv) > 2 else "data/interim/order_pcs.csv"
KEYS = {"material": r"^material$", "labour": r"^labou?r$", "outsource": r"^outsource$", "total_cost": r"^total\s*cost$",
        "po_price": r"^po\s*price$", "est_margin": r"^estimated\s*margin$", "est_margin_pct": r"^estimated\s*margin\s*%",
        "actual_price": r"^actual\s*price$", "actual_margin": r"^actual\s*margin\s*value$",
        "actual_margin_pct": r"^actual\s*margin\s*%"}
rows = []
for f in sorted(glob.glob(f"{ROOT}/*/02. Project/02. Project Estimation & Costing/03. Primary Costing Sheet*/*.xls*")):
    if Path(f).name.startswith("~$"):
        continue
    m = re.search(r"[\\/](\d{4})[^\\/]*[\\/]02\. Project", f)
    got = {"so": m.group(1) if m else None, "file": Path(f).name}
    try:
        wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
    except Exception as e:                      # .xls or damaged: listed, not read
        rows.append({**got, "error": type(e).__name__})
        continue
    ws = wb.worksheets[0]
    got["sheet"] = ws.title
    for row in ws.iter_rows(max_row=12, values_only=True):
        cells = list(row)
        for i, v in enumerate(cells):
            if not isinstance(v, str):
                continue
            for k, pat in KEYS.items():
                if k not in got and re.search(pat, v.strip(), re.I):
                    nxt = next((x for x in cells[i + 1:i + 3] if isinstance(x, (int, float))), None)
                    if nxt is not None:
                        got[k] = round(float(nxt), 2)
    wb.close()
    rows.append(got)
T = pd.DataFrame(rows)
T.to_csv(OUT, index=False)
print(f"{len(T)} PCS files, {T['total_cost'].notna().sum() if 'total_cost' in T else 0} with a total cost -> {OUT}")
