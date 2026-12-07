"""Inventory the order folders and link them to inquiries.

usage: python scripts/order_inventory.py [ORDERS_DIR] [SALES_ORDER_LIST.xlsx]
writes data/interim/orders/order_files.csv and order_summary.csv (git-ignored: customer data)
"""
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from costing_agent.orders import COSTING_ROLES, inquiry_ids, scan_order

ORDERS = Path(sys.argv[1] if len(sys.argv) > 1 else r"D:\Costing_sheet\docs\Structural\Actual_orders")
SO = Path(sys.argv[2] if len(sys.argv) > 2 else r"D:\Costing_sheet\docs\Structural\Sales Order List.xlsx")
OUT = Path("data/interim/orders")
OUT.mkdir(parents=True, exist_ok=True)

so = pd.read_excel(SO, usecols=["Title", "Customer", "Order Date", "SO Status", "Inquiry Ref.", "Job Categories"])
so["order"] = so["Title"].astype(str).str.extract(r"^(\d+)")[0]
so = so.dropna(subset=["order"]).drop_duplicates("order").set_index("order")

pkg8 = set(pd.read_csv("data/interim/manifest_pkg8/manifest_inquiries.csv", dtype={"inquiry_id": str})["inquiry_id"])

all_files, rows = [], []
for d in sorted(p for p in ORDERS.iterdir() if p.is_dir()):
    files, empty = scan_order(d.name, d)
    all_files += files
    roles = Counter(f.role for f in files)
    so_row = so.loc[d.name] if d.name in so.index else None
    inq_so = inquiry_ids(so_row["Inquiry Ref."]) if so_row is not None else []
    inq_files = sorted({f.id_in_name for f in files if f.role in ("uem_costing", "uem_offer")
                        and f.id_in_name and len(f.id_in_name) == 5})
    inq = inq_so or inq_files
    actual_xl = [f for f in files if f.role in ("project_bom", "cutting_plan", "weight") and f.ext in (".xlsx", ".xlsm", ".xls")]
    flags = []
    if so_row is None:
        flags.append("order not in Sales Order List")
    if inq_so and inq_files and not set(inq_so) & set(inq_files):
        flags.append(f"SO list says {inq_so}, costing/offer files say {inq_files}")
    rows.append({
        "order": d.name,
        "inquiry_ids": " ".join(inq),
        "inquiry_from": "so_list" if inq_so else ("file_name" if inq_files else ""),
        "in_pkg8_manifest": any(i in pkg8 for i in inq),
        "customer": so_row["Customer"] if so_row is not None else "",
        "order_date": so_row["Order Date"] if so_row is not None else "",
        "so_status": so_row["SO Status"] if so_row is not None else "",
        "job_category": so_row["Job Categories"] if so_row is not None else "",
        "n_files": len(files), "empty_folders": empty,
        **{f"n_{r}": roles.get(r, 0) for r in COSTING_ROLES},
        "n_cad": roles.get("cad", 0),
        "actual_excel": len(actual_xl),
        "has_rfq_and_costing": bool(roles["rfq"] and roles["uem_costing"]),
        "flags": "; ".join(flags),
    })

pd.DataFrame([asdict(f) for f in all_files]).to_csv(OUT / "order_files.csv", index=False)
summary = pd.DataFrame(rows)
summary.to_csv(OUT / "order_summary.csv", index=False)

print(len(summary), "orders,", len(all_files), "files")
print("roles:", dict(Counter(f.role for f in all_files).most_common()))
print("linked to an inquiry:", (summary["inquiry_ids"] != "").sum(),
      "| of those in the pkg8 manifest:", summary["in_pkg8_manifest"].sum())
for r in COSTING_ROLES:
    print(f"orders with {r}: {(summary[f'n_{r}'] > 0).sum()}")
print("orders with actual Excel (BOM / cutting plan / weights):", (summary["actual_excel"] > 0).sum())
print("orders with RFQ and costing:", summary["has_rfq_and_costing"].sum())
print("written:", OUT / "order_summary.csv", OUT / "order_files.csv")
