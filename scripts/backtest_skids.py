"""Back-test the package 2-5 draft (item price library + ratios), leave-one-job-out.

usage: python scripts/backtest_skids.py   (run from the repo root)
Input per job = the item list of its headline costing tab (description, material, count, weight of steel
lines): the closest stand-in for the customer's BOM. Prices and ratios come from the other jobs only.
Yardsticks: the tab's own BOQ material total, and the offer total sent.
Writes data/interim/backtest_pkg2-5_jobs.csv.
"""
import sys
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.cli import SKID_LIBRARY  # noqa: E402
from costing_agent.item_rates import kind_of, load_library, per_set_weight  # noqa: E402
from costing_agent.skids import load_job_ratios, make_skid_draft  # noqa: E402

# usage: python scripts/backtest_skids.py [TEST_PACKAGES] [LIBRARY_PACKAGES] [ADD_ON_JOB_PACKAGES]
#        e.g. 10,11 2,3,4,5,10,11 10,11
TEST = [int(x) for x in (sys.argv[1] if len(sys.argv) > 1 else "2,3,4,5").split(",")]
# default library = what the tool itself prices these packages from (cli.SKID_LIBRARY); another one is an experiment
LIBP = ([int(x) for x in sys.argv[2].split(",")] if len(sys.argv) > 2
        else sorted({q for p in TEST for q in SKID_LIBRARY[p]}))
JOBP = [int(x) for x in (sys.argv[3] if len(sys.argv) > 3 else ",".join(map(str, LIBP))).split(",")]  # add-on jobs
DIRS = [Path(f"data/interim/packages/pkg{p}/batch") for p in LIBP]
lib, jobs = load_library(DIRS), load_job_ratios([Path(f"data/interim/packages/pkg{p}/batch") for p in JOBP])
print(len(lib), "library lines;", len(jobs), "jobs with a usable BOQ + total")
out = []
for j in jobs[jobs["pkg"].isin([f"pkg{p}" for p in TEST])].itertuples():
    bdir = Path(f"data/interim/packages/{j.pkg}/batch")
    s = pd.read_csv(bdir / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id").loc[j.job]
    b = pd.read_csv(next((bdir / j.job).glob("*_boq_lines.csv")))
    b = b[(b["sheet"] == s["best_tab"]) & (b["amount"] > 0)]
    if b["description"].isna().mean() > 0.5:       # descriptions not read (13845): nothing to price from
        continue
    need = []
    for r in b.itertuples():
        if kind_of(r.description) == "service":
            continue                                   # cost item in the BOQ: part of the add-on costs
        kg = per_set_weight(r.amount, r.total_weight_kg if r.total_weight_kg == r.total_weight_kg else None,
                            r.sets if r.sets == r.sets else None)
        up = r.unit_price if r.unit_price == r.unit_price and r.unit_price > 0 else None
        count = r.amount / up if up and not kg else (r.qty if r.qty == r.qty else 1)
        need.append({"description": r.description if isinstance(r.description, str) else "", "qty": count,
                     "uom": r.uom, "material": r.material if isinstance(r.material, str) else None, "weight_kg": kg})
    d = make_skid_draft(j.job, need, lib, jobs, pkg=j.pkg, exclude_job=j.job)
    priced = sum(pl.unit_price is not None for pl in d.lines)
    offer = j.offer_total if isinstance(j.offer_total, (int, float)) and j.offer_total == j.offer_total else None
    out.append({"inquiry_id": j.job, "pkg": j.pkg, "lines": len(d.lines), "priced_pct": round(100 * priced / max(len(d.lines), 1)),
                "material_actual": j.material, "material_draft": d.material,
                "material_gap_pct": round(100 * (d.material / j.material - 1), 1),
                "costing_total": j.final_total, "draft_total": d.final_total,
                "vs_costing_pct": round(100 * (d.final_total / j.final_total - 1), 1),
                "offer_total": offer,
                "vs_offer_pct": round(100 * (d.final_total / offer - 1), 1) if offer else None})
J = pd.DataFrame(out)
J.to_csv(f"data/interim/backtest_pkg{'-'.join(map(str, TEST)) if TEST != [2, 3, 4, 5] else '2-5'}_jobs.csv", index=False)
for pkg, g in list(J.groupby("pkg")) + [("all", J)]:
    m, c = g["material_gap_pct"].abs(), g["vs_costing_pct"].abs()
    o = g["vs_offer_pct"].dropna().abs()
    print(f"{pkg}: {len(g)} jobs | material median |gap| {median(m):.1f} % | total vs costing {median(c):.1f} % "
          f"(within 20 %: {(c <= 20).mean():.0%}) | vs offer {median(o) if len(o) else float('nan'):.1f} % ({len(o)} jobs)")
