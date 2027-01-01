"""Back-test the P7 (windsock / pole) draft against the offers sent, leave-one-inquiry-out.

usage: python scripts/backtest_p7.py [BATCH_DIR]   (run from the repo root)
Input per inquiry = its offer lines' wording and quantities; its own lines are left out of the references.
Writes data/interim/backtest_pkg7_items.csv and _jobs.csv.
"""
import sys
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.poles import item_from_text, load_refs, make_pole_draft  # noqa: E402
from costing_agent.rules import to_job_date  # noqa: E402

BATCH = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages/pkg7/batch")
OUT = "data/interim/backtest_pkg7"
refs = load_refs(BATCH)
print(len(refs), "past offer lines from", refs["job"].nunique(), "inquiries;",
      refs["kind"].value_counts().to_dict(), "; with costing split:", int(refs["tab"].notna().sum()))
items_out, jobs_out = [], []
for job, g in refs.groupby("job"):
    its = [item_from_text(r.text, r.qty) for r in g.itertuples()]
    d = make_pole_draft(job, its, refs, exclude_job=job)
    to_job_date(d, job)                      # today's money -> money of the offer's date
    for it, r in zip(d.items, g.itertuples()):
        items_out.append({"inquiry_id": job, "description": r.text[:100], "kind": it.kind, "family": it.family,
                          "lit": it.lit, "height_m": it.height_m, "qty": it.qty, "draft_unit": it.unit_price,
                          "offer_unit": r.rate,
                          "gap_pct": round(100 * (it.unit_price / r.rate - 1), 1) if it.unit_price else None,
                          "refs": " | ".join(it.refs), "flags": "; ".join(it.flags)})
    offer_total = sum((r.qty or 1) * r.rate for r in g.itertuples())
    jobs_out.append({"inquiry_id": job, "lines": len(g), "offer_total": round(offer_total, 2),
                     "draft_total": d.final_total, "gap_pct": round(100 * (d.final_total / offer_total - 1), 1)})
I, J = pd.DataFrame(items_out), pd.DataFrame(jobs_out)
I.to_csv(f"{OUT}_items.csv", index=False)
J.to_csv(f"{OUT}_jobs.csv", index=False)
for name, sel in (("all lines", I), ("windsock/pole lines", I[I["kind"].isin(["windsock", "windsock_assembly", "pole"])])):
    g = sel["gap_pct"].dropna()
    print(f"{name}: {len(g)}; median |gap| {median(g.abs()):.1f} %, within 20 %: {(g.abs() <= 20).mean():.0%},"
          f" median signed {median(g):+.1f} %")
jg = J["gap_pct"].dropna()
print(f"inquiries: {len(jg)}; median |gap| of offer total {median(jg.abs()):.1f} %, within 20 %: {(jg.abs() <= 20).mean():.0%}")
print(I.groupby("kind")["gap_pct"].agg(lambda s: round(median(s.dropna().abs()), 1)).to_string())
