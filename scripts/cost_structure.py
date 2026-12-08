"""How are the costing sheets of each package built? Median share of the price per cost category.

usage: python scripts/cost_structure.py [PACKAGES_ROOT]   (run from the repo root, after `costing-agent batch`)
Per readable inquiry: the headline tab's cost lines, share of the tab's total per category (lines the
parser could not name count as 'unnamed', mostly bought-out items in skids and packages).
Also: share of BOQ value that has a weight (weight-driven) vs per-piece items (bought out).
Writes cost_structure.csv / .md in PACKAGES_ROOT.
"""
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages")
rows = []
for pkg in sorted(ROOT.glob("pkg*"), key=lambda p: int(p.name[3:])):
    s = pd.read_csv(pkg / "batch" / "batch_summary.csv", dtype={"inquiry_id": str})
    s = s[(s["status"] == "ok") & s["best_tab"].notna()]
    for r in s.itertuples(index=False):
        folder = pkg / "batch" / r.inquiry_id
        cl = next(iter(folder.glob("*_cost_lines.csv")), None)
        if cl is None:
            continue
        c = pd.read_csv(cl)
        c = c[(c["sheet"] == r.best_tab) & (c["amount"] > 0)]
        total = c["amount"].sum()
        if total <= 0:
            continue
        c = c.assign(category=c["category"].astype(object).fillna("unnamed"))
        share = (c.groupby("category")["amount"].sum() / total * 100).to_dict()
        boq = next(iter(folder.glob("*_boq_lines.csv")), None)
        wshare = None
        if boq is not None:
            b = pd.read_csv(boq)
            b = b[(b["sheet"] == r.best_tab) & (b["amount"] > 0)]
            if b["amount"].sum() > 0:
                wshare = round(100 * b.loc[b["total_weight_kg"] > 0, "amount"].sum() / b["amount"].sum(), 1)
        rows.append({"package": pkg.name, "inquiry_id": r.inquiry_id, "layout": r.layouts,
                     "boq_value_with_weight_pct": wshare, **{f"s:{k}": v for k, v in share.items()}})
D = pd.DataFrame(rows)
cats = [c for c in D.columns if c.startswith("s:")]
D[cats] = D[cats].fillna(0)
med = D.groupby("package")[cats].median().round(1)
use = (D.groupby("package")[cats].apply(lambda g: (g > 0).mean() * 100)).round(0)
top = [c for c in med.max().sort_values(ascending=False).index if med[c].max() >= 2][:12]
out = med[top].rename(columns=lambda c: c[2:])
out.insert(0, "jobs", D.groupby("package").size())
out.insert(1, "boq_value_with_weight_pct", D.groupby("package")["boq_value_with_weight_pct"].median())
out = out.loc[sorted(out.index, key=lambda p: -out.loc[p, "jobs"])]
out.to_csv(ROOT / "cost_structure.csv")
u = use[top].rename(columns=lambda c: c[2:]).loc[out.index]
(ROOT / "cost_structure.md").write_text(
    "# Cost structure per package\n\nMedian share of the headline tab's price per category (%):\n\n"
    + out.to_markdown() + "\n\nShare of jobs that use the category (%):\n\n" + u.to_markdown() + "\n",
    encoding="utf-8")
print(out.to_string())
print()
print(u.to_string())
