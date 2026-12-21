"""Back-test 'similar past jobs from the RFQ words' for packages 2-5, 10, 11, leave-one-job-out.

usage: python scripts/backtest_similar_jobs.py   (after scripts/rfq_texts.py)
Per past job with customer words: the 5 past jobs whose RFQ reads most alike. Is our own costing total inside
the range of the top 3? How far is their median? Baseline: the median total of the whole package group.
Writes data/interim/backtest_similar_jobs.csv.
"""
import sys
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.rfq_text import TEXT_CACHE, similar_jobs  # noqa: E402
from costing_agent.skids import load_job_ratios  # noqa: E402

out = []
for group in ((2, 3, 4, 5), (10, 11)):
    jobs = load_job_ratios([Path(f"data/interim/packages/pkg{p}/batch") for p in group])
    texts = {j: (TEXT_CACHE / f"{j}.txt").read_text(encoding="utf-8") if (TEXT_CACHE / f"{j}.txt").is_file() else ""
             for j in jobs["job"]}
    base = median(jobs["final_total"])
    for j in jobs.itertuples():
        q = texts.get(j.job, "")
        if len(q) < 300:
            continue
        near = similar_jobs(q, jobs, texts, k=5, customer=j.customer, exclude=j.job)
        if near.empty:
            continue
        top3 = near.head(3)["final_total"]
        mid = median(top3)
        out.append({"job": j.job, "pkg": j.pkg, "customer": j.customer, "total": j.final_total,
                    "best_sim": round(near["sim"].iloc[0], 3), "nearest": near["job"].iloc[0],
                    "nearest_total": near["final_total"].iloc[0], "top3_low": top3.min(), "top3_high": top3.max(),
                    "in_top3_range": top3.min() <= j.final_total <= top3.max(),
                    "top3_median_gap_pct": round(100 * (mid / j.final_total - 1), 1),
                    "nearest_gap_pct": round(100 * (near["final_total"].iloc[0] / j.final_total - 1), 1),
                    "package_median_gap_pct": round(100 * (base / j.final_total - 1), 1)})
J = pd.DataFrame(out)
J.to_csv("data/interim/backtest_similar_jobs.csv", index=False)
for pkg, g in list(J.groupby("pkg")) + [("all", J)]:
    print(f"{pkg}: {len(g)} jobs | total inside top-3 range {g['in_top3_range'].mean():.0%} | median |gap|: "
          f"top-3 median {g['top3_median_gap_pct'].abs().median():.0f} %, nearest {g['nearest_gap_pct'].abs().median():.0f} %, "
          f"package median (baseline) {g['package_median_gap_pct'].abs().median():.0f} %")
hi = J[J["best_sim"] >= J["best_sim"].quantile(0.5)]
print(f"closer half (best sim >= {J['best_sim'].quantile(0.5):.2f}): inside range {hi['in_top3_range'].mean():.0%}, "
      f"top-3 median |gap| {hi['top3_median_gap_pct'].abs().median():.0f} %")
