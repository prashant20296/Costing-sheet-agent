"""Back-test packages 1, 7, 9 from the customer's RFQ folder (not from our offer wording), leave-one-job-out.

usage: python scripts/backtest_rfq_items.py [PACKAGES]   e.g. 1,7,9 (default)
Per past job of the offer-wording back-test: read the RFQ items (rfq_items), draft, compare with the offer sent.
Writes data/interim/backtest_rfq_items_jobs.csv.
"""
import sys
import warnings
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.enclosure import load_tabs, make_enclosure_draft  # noqa: E402
from costing_agent.generator import material_hint  # noqa: E402
from costing_agent.poles import load_refs, make_pole_draft  # noqa: E402
from costing_agent.rfq_items import p1_items, p7_items, p9_lines, rfq_lines  # noqa: E402
from costing_agent.sunshades import load_grp_tabs, make_p9_draft  # noqa: E402

warnings.filterwarnings("ignore")
ROOT = Path("data/interim/packages")
out = []
for p in (sys.argv[1] if len(sys.argv) > 1 else "1,7,9").split(","):
    bdir = ROOT / f"pkg{p}" / "batch"
    summ = pd.read_csv(bdir / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
    inq = pd.read_csv(ROOT / f"pkg{p}" / "manifest" / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
    old = pd.read_csv(f"data/interim/backtest_pkg{p}_jobs.csv", dtype={"inquiry_id": str})
    tabs = load_tabs(bdir) if p == "1" else None
    refs = load_refs(bdir) if p == "7" else None
    grp, p1t = (load_grp_tabs(bdir), load_tabs(ROOT / "pkg1" / "batch")) if p == "9" else (None, None)
    for j in old.itertuples():
        offer = summ.loc[j.inquiry_id, "offer_total"] if j.inquiry_id in summ.index else None
        row = {"inquiry_id": j.inquiry_id, "pkg": f"pkg{p}", "offer_total": offer, "offer_wording_gap_pct": j.gap_pct}
        try:
            lines = rfq_lines(Path(inq.loc[j.inquiry_id, "local_path"]))
        except Exception as e:
            out.append({**row, "status": f"error {type(e).__name__}"})
            continue
        if p == "1":
            fam = next((material_hint(t) for t, _q, _f in lines if material_hint(t)), None)
            items = p1_items(lines, family=fam)
            d = make_enclosure_draft(j.inquiry_id, items, tabs, exclude_job=j.inquiry_id) if items else None
        elif p == "7":
            items = p7_items(lines)
            d = make_pole_draft(j.inquiry_id, items, refs, exclude_job=j.inquiry_id) if items else None
        else:
            items = p9_lines(lines)
            d = make_p9_draft(j.inquiry_id, items, grp, p1t, exclude_job=j.inquiry_id) if items else None
        if d is None:
            out.append({**row, "status": "no items in RFQ", "rfq_lines": len(lines)})
            continue
        ok = offer and offer == offer and offer > 0
        out.append({**row, "status": "drafted", "rfq_lines": len(lines), "items": len(items),
                    "draft_total": round(d.final_total, 2),
                    "gap_pct": round(100 * (d.final_total / offer - 1), 1) if ok else None})
J = pd.DataFrame(out)
J.to_csv("data/interim/backtest_rfq_items_jobs.csv", index=False)
for pkg, g in J.groupby("pkg"):
    D = g[g["status"] == "drafted"].dropna(subset=["gap_pct"])
    if D.empty:
        print(f"{pkg}: 0 of {len(g)} jobs drafted from the RFQ")
        continue
    print(f"{pkg}: {len(D)} of {len(g)} jobs drafted from the RFQ | median |gap| vs offer {D['gap_pct'].abs().median():.1f} % "
          f"(same jobs from offer wording: {D['offer_wording_gap_pct'].abs().median():.1f} %) | "
          f"within 20 %: {(D['gap_pct'].abs() <= 20).mean():.0%}")
