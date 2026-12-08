"""Why do draft lines have no weight? One row per job: lines, weighed, bought-out, and the cause of each gap.

usage: python scripts/coverage_report.py [NEED_CSV] [LIBRARY_CSV] [MANIFEST_DIR]
Coverage is measured twice: 'back-test' (the job left out of the part library, as in backtest_generator.py)
and 'live' (full library, as for a real new RFQ). Inquiries with RFQ files but no readable BOM are listed too.
"""
import re
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

from costing_agent.generator import build_items
from costing_agent.rules import load_rules

NEED = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/rfq_need_pkg8_need.csv")
LIB = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/part_library_pkg8.csv")
MAN = Path(sys.argv[3] if len(sys.argv) > 3 else "data/interim/packages/pkg8/manifest")

need = pd.read_csv(NEED, dtype={"part_no": str, "inquiry_id": str})
library = pd.read_csv(LIB, dtype={"part_no": str})
lib_parts = set(library["part_no"].dropna())
rules = load_rules()


def cause(it, row, left_out: bool) -> str:
    """Why this line has no weight."""
    part = it.part_no
    if part and part in lib_parts:
        return "part known only from this job (leave-one-out)" if left_out else "library part without size"
    has_size = any(pd.notna(row.get(c)) for c in ("thickness_mm", "length_mm", "width_mm", "unit_weight_kg"))
    kind = row.get("kind") if isinstance(row.get("kind"), str) else ""
    if kind in ("angle", "channel", "flat", "hollow", "beam"):
        return "section: length or size missing"
    if part and not has_size:
        return "part number, no size in BOM (drawing needed)"
    if pd.isna(row.get("qty")):
        return "no quantity"
    if has_size:
        return "partial size (e.g. thickness only)"
    if re.search(r"set|assy|assembly|kit|clamp|module|bracket", str(it.description or ""), re.I):
        return "assembly / set: price as a unit"
    return "no size, no weight in BOM"


rows, causes = [], {}
for inq, g in need.groupby("inquiry_id"):
    recs = g.to_dict("records")
    out = {"inquiry_id": inq, "lines": len(g)}
    for mode, excl in (("backtest", inq), ("live", None)):
        items = build_items(g, library, rules, exclude_job=excl)
        weighed = sum(1 for i in items if i.unit_kg is not None)
        bought = sum(1 for i in items if i.bought_out or i.info)
        out[f"{mode}_cover_pct"] = round(100 * (weighed + bought) / max(len(items), 1))
        if mode == "backtest":
            c = Counter(cause(i, r, True) for i, r in zip(items, recs)
                        if i.unit_kg is None and not i.bought_out and not i.info)
            out["bought_out"] = bought
            causes[inq] = c
    rows.append(out)

R = pd.DataFrame(rows)
C = pd.DataFrame(causes).T.fillna(0).astype(int)
R = R.set_index("inquiry_id").join(C).reset_index()
pd.set_option("display.width", 250)
print(R.to_string(index=False))
print("\nmissing-weight causes, all jobs (back-test mode):")
print(C.sum().sort_values(ascending=False).to_string())

# RFQs with no readable BOM at all: drawing-only or other formats
man = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str)
files = pd.read_csv(MAN / "manifest_files.csv", dtype=str)
cust = files[files["role"] == "customer_input"]
has_input = set(cust["inquiry_id"])
no_bom = sorted(has_input - set(need["inquiry_id"]))
kinds = cust[cust["inquiry_id"].isin(no_bom)].assign(
    pdf=lambda d: d["ext"].eq(".pdf"), cad=lambda d: d["is_cad"].eq("True"))
k = kinds.groupby("inquiry_id").agg(pdf=("pdf", "sum"), cad=("cad", "sum"), files=("name", "size"))
print(f"\n{len(no_bom)} of {len(has_input)} inquiries with customer files have no readable Excel BOM "
      f"(drawings / CAD / specs only): {int((k['pdf'] > 0).sum())} with PDFs, {int((k['cad'] > 0).sum())} with CAD")
