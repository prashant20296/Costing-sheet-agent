"""Find part-library part numbers inside the 'actual' Excel files of won Package 8 orders.

For each hit we keep the whole row, so we can see what the order BOM / cutting plan says about
size, thickness, quantity and weight, next to what the estimate (part library) says.
writes data/interim/orders/order_part_hits.csv (git-ignored)
"""
import re
import sys
from pathlib import Path

import openpyxl
import pandas as pd


ORDERS = Path(sys.argv[1] if len(sys.argv) > 1 else r"D:\Costing_sheet\docs\Structural\Actual_orders")
OUT = Path("data/interim/orders/order_part_hits.csv")
ROLES = ("project_bom", "cutting_plan", "weight", "uem_costing")

lib = pd.read_csv("data/interim/part_library_pkg8.csv", dtype={"part_no": str})
base = {re.sub(r"[_-]\d{1,2}$", "", p): p for p in lib["part_no"]}       # 5690015_2 -> also match 5690015
summary = pd.read_csv("data/interim/orders/order_summary.csv", dtype=str)
files = pd.read_csv("data/interim/orders/order_files.csv", dtype=str)
orders = set(summary.loc[summary["in_pkg8_manifest"] == "True", "order"])
todo = files[files["order"].isin(orders) & files["role"].isin(ROLES) & files["ext"].isin([".xlsx", ".xlsm"])]

PART = re.compile(r"(?<![\d.])(\d{6,9})(?:[_-](\d{1,2}))?(?![\d.])")
hits = []
for _, f in todo.iterrows():
    path = ORDERS / f["order"] / f["rel_path"]
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as e:
        print("skip", f["order"], f["rel_path"], type(e).__name__)
        continue
    for ws in wb.worksheets:
        for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
            vals = [v for v in row if v not in (None, "")]
            for v in vals:
                s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                m = PART.search(s)
                if not m:
                    continue
                full = m.group(1) + (f"_{m.group(2)}" if m.group(2) else "")
                part = full if full in set(lib["part_no"]) else base.get(m.group(1))
                if part:
                    hits.append({"order": f["order"], "role": f["role"], "file": f["rel_path"], "sheet": ws.title,
                                 "row": i, "part_no": part, "as_written": s,
                                 "row_values": " | ".join(str(x) for x in vals[:20])})
                    break
    wb.close()

df = pd.DataFrame(hits).drop_duplicates(["order", "file", "sheet", "row"])
df.to_csv(OUT, index=False)
print(len(todo), "files read;", len(df), "rows with a library part no;",
      df["part_no"].nunique() if len(df) else 0, "of", len(lib), "library parts found")
if len(df):
    print(df.groupby(["order", "role"]).size().to_string())
print("written:", OUT)
