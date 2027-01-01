"""Back-test the P1 (enclosure) size-based draft against the offers actually sent, leave-one-inquiry-out.

usage: python scripts/backtest_p1.py [BATCH_DIR] [MANIFEST_CSV]   (run from the repo root)
Input per inquiry = the offer's item lines (they restate the customer's type, size, quantity, material);
the inquiry's own costing is left out of the history. Yardstick: offer unit rate per item, offer total.
Writes data/interim/backtest_pkg1_items.csv and _jobs.csv.
"""
import json
import sys
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.enclosure import item_from_text, load_tabs, make_enclosure_draft  # noqa: E402
from costing_agent.generator import material_hint  # noqa: E402
from costing_agent.rules import job_dates, set_price_date, to_job_date  # noqa: E402

BATCH = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages/pkg1/batch")
MAN = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/packages/pkg1/manifest/manifest_inquiries.csv")
OUT = "data/interim/backtest_pkg1"

tabs = load_tabs(BATCH)
print(len(tabs), "usable past tabs;", tabs["type"].value_counts().to_dict(), tabs["family"].value_counts().to_dict())
subject = pd.read_csv(MAN, dtype=str).set_index("inquiry_id")["subject"].to_dict()
items_out, jobs_out = [], []
for f in sorted(BATCH.glob("*/*.json")):
    inq = f.parent.name
    offer = json.loads(f.read_text(encoding="utf-8")).get("offer") or {}
    lines = offer.get("items") or []
    priced = [ln for ln in lines if (ln.get("total") or 0) > 0 and (ln.get("qty") or 0) > 0]
    if not priced:
        continue
    fam_inq = material_hint(subject.get(inq)) or material_hint(offer.get("subject"))
    its, rows = [], []
    for ln in priced:
        it = item_from_text(ln.get("description") or "", qty=ln["qty"],
                            family=material_hint(ln.get("description")) or fam_inq)
        if it:
            its.append(it)
            rows.append(ln)
    offer_total = sum(ln["total"] for ln in priced)
    if not its:
        jobs_out.append({"inquiry_id": inq, "offer_total": offer_total, "items": len(priced), "sized": 0})
        continue
    set_price_date(job_dates().get(inq))     # every past price brought to this job's date (rules.py)
    d = make_enclosure_draft(inq, its, load_tabs(BATCH), exclude_job=inq)
    to_job_date(d, inq)                      # today's money -> money of the offer's date
    for it, ln in zip(d.items, rows):
        rate = ln.get("rate") or ln["total"] / ln["qty"]
        items_out.append({"inquiry_id": inq, "description": (ln.get("description") or "")[:100], "type": it.type,
                          "family": it.family, "L": it.dims[0], "W": it.dims[1], "H": it.dims[2], "qty": it.qty,
                          "area_m2": it.area_m2, "kg_unit": it.kg_unit, "draft_unit": it.unit_price,
                          "offer_unit": round(rate, 2),
                          "gap_pct": round(100 * (it.unit_price / rate - 1), 1) if it.unit_price and rate else None,
                          "check_m2_unit": round(it.check_price_m2 * it.area_m2, 2) if it.check_price_m2 else None,
                          "refs": "; ".join(it.refs), "why": it.why, "flags": "; ".join(it.flags)})
    covered = sum(ln["total"] for ln in rows)
    jobs_out.append({"inquiry_id": inq, "offer_total": offer_total, "items": len(priced), "sized": len(its),
                     "covered_offer": covered, "coverage_pct": round(100 * covered / offer_total, 1),
                     "draft_covered": d.final_total,
                     "gap_pct": round(100 * (d.final_total / covered - 1), 1) if covered else None})
I, J = pd.DataFrame(items_out), pd.DataFrame(jobs_out)
# clean yardstick: the offer line's rate matches a costing tab of its own inquiry within 10 %; other lines
# are often scope the costing does not hold (studies, pallets, wiring, painting-only) or mis-read rates
own = tabs.groupby("job")["price_unit"].apply(list).to_dict()
I["clean"] = [any(abs(p / r - 1) <= 0.10 for p in own.get(j, [])) for j, r in zip(I["inquiry_id"], I["offer_unit"])]
I.to_csv(f"{OUT}_items.csv", index=False)
J.to_csv(f"{OUT}_jobs.csv", index=False)
g = I["gap_pct"].dropna()
jg = J["gap_pct"].dropna()
print(f"items with size: {len(I)} from {I['inquiry_id'].nunique()} inquiries; priced {len(g)}")
print(f"item unit price vs offer rate: median |gap| {median(g.abs()):.1f} %, within 20 %: {(g.abs() <= 20).mean():.0%},"
      f" median signed {median(g):+.1f} %")
gc = I.loc[I["clean"], "gap_pct"].dropna()
print(f"clean offer lines (rate matches own costing tab): {len(gc)}; median |gap| {median(gc.abs()):.1f} %,"
      f" within 20 %: {(gc.abs() <= 20).mean():.0%}, within 30 %: {(gc.abs() <= 30).mean():.0%}")
print(f"inquiries: {len(J)} with priced offer, {len(jg)} with a sized item; median |gap| of covered total"
      f" {median(jg.abs()):.1f} %, within 20 %: {(jg.abs() <= 20).mean():.0%};"
      f" median coverage {J['coverage_pct'].median():.0f} %")
print(I.groupby("type")["gap_pct"].agg(lambda s: median(s.dropna().abs()) if s.notna().any() else None).round(1).to_string())
print(I.groupby("family")["gap_pct"].agg(lambda s: median(s.dropna().abs()) if s.notna().any() else None).round(1).to_string())
