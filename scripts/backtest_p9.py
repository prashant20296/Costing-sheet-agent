"""Back-test the P9 (GRP / sunshade) draft against the offers sent, leave-one-inquiry-out.

usage: python scripts/backtest_p9.py   (run from the repo root)
Input per inquiry = its offer lines (wording, size, quantity); its own tabs are left out of the references.
Lines priced under 10 AED are misread and skipped (13399 is a chemical skid filed under P9 with rates of 1).
Writes data/interim/backtest_pkg9_items.csv and _jobs.csv.
"""
import json
import sys
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.enclosure import load_tabs  # noqa: E402
from costing_agent.sunshades import load_grp_offers, load_grp_tabs, make_p9_draft  # noqa: E402
from costing_agent.rules import job_dates, set_price_date, to_job_date  # noqa: E402

B9, B1 = Path("data/interim/packages/pkg9/batch"), Path("data/interim/packages/pkg1/batch")
grp, p1 = load_grp_tabs(B9), load_tabs(B1)
print(len(grp), "past GRP tabs from", grp["job"].nunique(), "jobs;", len(p1), "P1 tabs")
OFFERS = load_grp_offers([B9, B1])
USE_OFFERS = "--no-offers" not in sys.argv     # compare with the tab-only draft
print(len(OFFERS), "past GRP offer lines")
items_out, jobs_out = [], []
for f in sorted(B9.glob("*/*.json")):
    offer = json.loads(f.read_text(encoding="utf-8")).get("offer") or {}
    lines = []
    for it in offer.get("items") or []:
        rate = it.get("rate") if (it.get("rate") or 0) > 1 else (
            it["total"] / it["qty"] if it.get("total") and it.get("qty") else None)
        if rate and rate >= 10 and (it.get("description") or "").strip():
            lines.append((it["description"], it.get("qty"), rate))
    if not lines:
        continue
    set_price_date(job_dates().get(f.parent.name))   # steel items follow the steel index: price at this job's date
    grp, p1 = load_grp_tabs(B9), load_tabs(B1)
    # offer lines of a re-issued inquiry (same wording under another number) would leak this job's own prices
    offers = OFFERS[~OFFERS["text"].isin({t for t, _, _ in lines})]
    d = make_p9_draft(f.parent.name, [(t, q) for t, q, _ in lines], grp, p1, exclude_job=f.parent.name,
                      offers=offers if USE_OFFERS else None)
    to_job_date(d, f.parent.name)            # today's money -> money of the offer's date
    for it, (t, q, rate) in zip(d.items, lines):
        items_out.append({"inquiry_id": f.parent.name, "description": t[:100], "kind": it.kind,
                          "area_m2": it.area_m2, "qty": it.qty, "moulder_unit": it.moulder_unit, "markup": it.markup,
                          "draft_unit": it.unit_price, "offer_unit": round(rate, 2),
                          "gap_pct": round(100 * (it.unit_price / rate - 1), 1) if it.unit_price else None,
                          "flags": "; ".join(it.flags)})
    priced = [(it, r) for it, (_, _, r) in zip(d.items, lines) if it.unit_price]
    if priced:
        o = sum(r * it.qty for it, r in priced)
        dr = sum(it.unit_price * it.qty for it, _ in priced)
        jobs_out.append({"inquiry_id": f.parent.name, "lines": len(lines), "priced": len(priced),
                         "offer_priced_lines": round(o, 2), "draft": round(dr, 2), "gap_pct": round(100 * (dr / o - 1), 1)})
I, J = pd.DataFrame(items_out), pd.DataFrame(jobs_out)
I.to_csv("data/interim/backtest_pkg9_items.csv", index=False)
J.to_csv("data/interim/backtest_pkg9_jobs.csv", index=False)
for k, g in I.groupby("kind"):
    s = g["gap_pct"].dropna()
    print(f"{k}: {len(g)} lines, priced {len(s)}" + (f", median |gap| {median(s.abs()):.1f} %, within 20 %: "
                                                     f"{(s.abs() <= 20).mean():.0%}" if len(s) else ""))
s = I["gap_pct"].dropna()
print(f"all priced lines: {len(s)}, median |gap| {median(s.abs()):.1f} %, within 20 %: {(s.abs() <= 20).mean():.0%}")
jg = J["gap_pct"].dropna()
print(f"inquiries: {len(jg)}, median |gap| of priced lines' total {median(jg.abs()):.1f} %")
pd.set_option("display.width", 200)
print(I[["inquiry_id", "kind", "area_m2", "moulder_unit", "markup", "draft_unit", "offer_unit", "gap_pct"]].to_string(index=False))
