"""Back-test packages 2-5, 10, 11 from the customer's RFQ folder (not from our own BOQ), leave-one-job-out.

usage: python scripts/backtest_skids_rfq.py   (run from the repo root)
Per past job: read the RFQ folder like a new inquiry (Excel MTO/BOQ, PDF tables; Azure answers from the cache
only, no pages spent), price the item list, and compare with the job's own costing total and the offer sent.
A job whose RFQ holds no item list cannot be drafted from the RFQ: the estimator does the take-off.
Writes data/interim/backtest_skids_rfq_jobs.csv.
"""
import sys
import warnings
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.item_rates import load_library  # noqa: E402
from costing_agent.rfq_draft import read_rfq_folder, skid_need  # noqa: E402
from costing_agent.skids import load_job_ratios, make_skid_draft  # noqa: E402

warnings.filterwarnings("ignore")
GROUPS = {(2, 3, 4, 5): "data/interim/backtest_pkg2-5_jobs.csv", (10, 11): "data/interim/backtest_pkg10-11_jobs.csv"}
out = []
for pk, path in GROUPS.items():
    dirs = [Path(f"data/interim/packages/pkg{p}/batch") for p in pk]
    lib, jobs = load_library(dirs), load_job_ratios(dirs)
    for j in pd.read_csv(path, dtype={"inquiry_id": str}).itertuples():
        man = Path(f"data/interim/packages/{j.pkg}/manifest")
        folder = Path(pd.read_csv(man / "manifest_inquiries.csv", dtype=str)
                      .set_index("inquiry_id").loc[j.inquiry_id, "local_path"])
        row = {"inquiry_id": j.inquiry_id, "pkg": j.pkg, "costing_total": j.costing_total,
               "offer_total": j.offer_total, "from_own_boq_vs_costing_pct": j.vs_costing_pct}
        try:
            r = read_rfq_folder(folder, j.inquiry_id, azure=True, azure_max_pages=0, per_set=False)
        except Exception as e:
            out.append({**row, "status": f"error {type(e).__name__}"})
            continue
        need = skid_need(r.need) if not r.need.empty else []
        if not need:
            out.append({**row, "status": "no item list in RFQ"})
            continue
        d = make_skid_draft(j.inquiry_id, need, lib, jobs, pkg=j.pkg, exclude_job=j.inquiry_id)
        priced = sum(pl.unit_price is not None for pl in d.lines)
        offer = j.offer_total if j.offer_total == j.offer_total and j.offer_total else None
        out.append({**row, "status": "drafted", "lines": len(d.lines), "priced_pct": round(100 * priced / len(d.lines)),
                    "draft_total": d.final_total,
                    "vs_costing_pct": round(100 * (d.final_total / j.costing_total - 1), 1),
                    "vs_offer_pct": round(100 * (d.final_total / offer - 1), 1) if offer else None})
J = pd.DataFrame(out)
J.to_csv("data/interim/backtest_skids_rfq_jobs.csv", index=False)
print(J["status"].value_counts().to_string(), "\n")
D = J[J["status"] == "drafted"]
for pkg, g in list(D.groupby("pkg")) + [("all", D)]:
    c = g["vs_costing_pct"].abs()
    w = (c <= 20).mean()
    print(f"{pkg}: {len(g)} of {(J['pkg'] == pkg).sum() if pkg != 'all' else len(J)} jobs drafted from the RFQ | "
          f"median |gap| vs own costing {median(c):.1f} % (own-BOQ input: "
          f"{median(g['from_own_boq_vs_costing_pct'].abs()):.1f} %) | within 20 %: {w:.0%}")
