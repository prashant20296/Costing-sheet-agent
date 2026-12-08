"""Compare two batch runs per inquiry: what became readable, and did any readable result change?

usage: python scripts/compare_batches.py BEFORE_DIR [AFTER_ROOT]
BEFORE_DIR holds pkgN.csv copies of batch_summary.csv; AFTER_ROOT is data/interim/packages.
"""
import sys
from pathlib import Path

import pandas as pd

BEFORE = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/before_buildup")
AFTER = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/packages")

rows = []
for f in sorted(BEFORE.glob("pkg*.csv")):
    b = pd.read_csv(f, dtype=str).set_index("inquiry_id")
    a = pd.read_csv(AFTER / f.stem / "batch" / "batch_summary.csv", dtype=str).set_index("inquiry_id")
    for inq in sorted(set(a.index) | set(b.index)):
        rb = b.loc[inq] if inq in b.index else None
        ra = a.loc[inq] if inq in a.index else None
        lb = (rb["layouts"] if rb is not None and isinstance(rb.get("layouts"), str) else "") or ""
        la = (ra["layouts"] if ra is not None and isinstance(ra.get("layouts"), str) else "") or ""
        tb = rb.get("final_total") if rb is not None else None
        ta = ra.get("final_total") if ra is not None else None
        if lb == la and str(tb) == str(ta):
            change = "same"
        elif not lb and la:
            change = "newly readable"
        elif lb and not la:
            change = "LOST"
        else:
            change = "changed"
        rows.append({"package": f.stem, "inquiry_id": inq, "change": change, "layouts_before": lb,
                     "layouts_after": la, "total_before": tb, "total_after": ta})
d = pd.DataFrame(rows)
d.to_csv(AFTER / "compare_runs.csv", index=False)
print(pd.crosstab(d["package"], d["change"]).to_string())
pd.set_option("display.width", 220)
print(d[d["change"].isin(["changed", "LOST"])].to_string(index=False))
