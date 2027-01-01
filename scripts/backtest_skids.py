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
from costing_agent.rules import to_job_date  # noqa: E402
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
def tab_need(bdir: Path, job: str, sheet: str) -> list[dict] | None:
    """The item list of one costing tab, as the draft's input; None when its descriptions were not read."""
    f = next((bdir / job).glob("*_boq_lines.csv"), None)
    if f is None:
        return None
    b = pd.read_csv(f)
    b = b[b["sheet"] == sheet]
    # a weight list priced in the build-up (11790 skid tabs): its weighed lines are the item list
    b = b[b["total_weight_kg"].fillna(0) > 0] if b["amount"].fillna(0).le(0).all() else b[b["amount"] > 0]
    if b.empty or b["description"].isna().mean() > 0.5:   # descriptions not read (13845): nothing to price from
        return None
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
    return need


out = []
for j in jobs[jobs["pkg"].isin([f"pkg{p}" for p in TEST])].itertuples():
    bdir = Path(f"data/interim/packages/{j.pkg}/batch")
    s = pd.read_csv(bdir / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id").loc[j.job]
    need = tab_need(bdir, j.job, s["best_tab"])
    if need is None:
        continue
    d = make_skid_draft(j.job, need, lib, jobs, pkg=j.pkg, exclude_job=j.job)
    to_job_date(d, j.job)                    # today's money -> money of the costing's date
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

# ---- whole job: every costed tab drafted, x its offer quantity, against the offer lines those tabs price -------
# (offer-vs-costing analysis 24 Dec: a tab prices one unit or all units of an offer line; offers add lines with no
# tab - testing, FAT, design, cabling - which the draft gives as options)
from costing_agent.skids import ESTIMATOR_RATES, load_offer_extras  # noqa: E402

rows = []
for p in TEST:
    f = Path(f"data/interim/offer_costing_gap_pkg{p}_items.csv")
    if not f.is_file():
        continue
    items = pd.read_csv(f, dtype={"inquiry_id": str})
    extras = load_offer_extras([p])
    bdir = Path(f"data/interim/packages/pkg{p}/batch")
    for job, g in items.groupby("inquiry_id"):
        m = g[g["cause"] == "costed in a tab"].copy()
        if m.empty:
            continue
        m["mult"] = [q if how == "per unit" and q == q and q > 0 else 1 for q, how in zip(m["qty"], m["tab_is"])]
        m = m.drop_duplicates(["tab", "mult"])
        draft, ok = 0.0, True
        for t in m.itertuples():
            need = tab_need(bdir, job, t.tab)
            if need is None:
                ok = False
                break
            d = make_skid_draft(job, need, lib, jobs, pkg=f"pkg{p}", exclude_job=job)
            to_job_date(d, job)
            draft += d.final_total * t.mult
        if not ok or draft <= 0:
            continue
        costed = float(m["total"].sum())
        offer = float(g["total"].sum())
        asked = set(g["cause"]) & set(extras["cause"]) if len(extras) else set()
        # extras computed without this job would be fairer; their medians move little with one job left out
        # extras the offer had: the estimator's rate per unit (26 Dec) x units, else the past-offer share
        units = float(m["qty"].fillna(1).clip(lower=1).sum())
        opt = sum(sum(r for _, r, _ in ESTIMATOR_RATES[e.cause] if r) * units if e.cause in ESTIMATOR_RATES
                  else draft * e.pct_median for e in extras.itertuples() if e.cause in asked)
        rows.append({"inquiry_id": job, "pkg": f"pkg{p}", "tabs": len(m), "draft_costed": round(draft),
                     "offer_costed": round(costed), "vs_costed_pct": round(100 * (draft / costed - 1), 1),
                     "offer_total": round(offer), "extras_asked": "; ".join(sorted(asked)),
                     "draft_with_options": round(draft + opt),
                     "vs_offer_pct": round(100 * ((draft + opt) / offer - 1), 1),
                     "costed_share_of_offer": round(costed / offer, 2)})
W = pd.DataFrame(rows)
if len(W):
    W.to_csv(f"data/interim/backtest_jobs_whole_pkg{'-'.join(map(str, TEST))}.csv", index=False)
    print("\nwhole job (every costed tab x quantity):")
    for pkg, g in list(W.groupby("pkg")) + [("all", W)]:
        c, o = g["vs_costed_pct"].abs(), g["vs_offer_pct"].abs()
        print(f"{pkg}: {len(g)} jobs | vs the offer lines the tabs price: median {median(c):.1f} % "
              f"(within 20 %: {(c <= 20).mean():.0%}) | draft + asked options vs whole offer: median {median(o):.1f} % "
              f"(within 20 %: {(o <= 20).mean():.0%})")
