"""Trial: package 1 enclosures read from the RFQ folder by the language model -> draft, against the offer we sent.

usage: python scripts/trial_rfq_ai_p1.py [FROM=0] [TO=20]   (positions in a fixed random order of the P1 jobs)
Tune on 0-20; judge on the jobs after that (not tuned on).
The job's own costing never prices its draft (exclude_job), and any document that shows the offer's own prices is
not sent: our quotations / estimation sheets filed in customer folders are dropped by rfq_files and OUR_LETTER, and
here also by price figures (two or more offer figures, or the offer total, in one document).
Compares, on the same jobs: the model, the line-by-line rules (rfq_items) and the offer wording as input.
Writes data/interim/trial_rfq_ai_p1_<FROM>-<TO>.csv and _items.csv. Spending: foundry.py / azure_di.py monthly caps.
"""
import json
import math
import random
import re
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.azure_di import LEDGER as DI_LEDGER, spent_this_month  # noqa: E402
from costing_agent.enclosure import box_area_m2, item_from_text, load_tabs, make_enclosure_draft, parse_dims  # noqa: E402
from costing_agent.foundry import LEDGER, SpendingCapReached  # noqa: E402
from costing_agent.rules import to_job_date  # noqa: E402
from costing_agent.skids import load_offer_extras  # noqa: E402
from costing_agent.enclosure import customer_extras, extra_cause, extras_from_documents  # noqa: E402
from costing_agent.rfq_ai import rfq_documents  # noqa: E402
from costing_agent.rfq_ai import item_text, other_package, p1_item, read_rfq, sizes_from_drawings  # noqa: E402

warnings.filterwarnings("ignore")
A, N = (int(sys.argv[1]), int(sys.argv[2])) if len(sys.argv) > 2 else (0, 20)
VISION = len(sys.argv) > 3 and sys.argv[3] == "vision"   # missing box sizes read from the drawing images
TAG = f"{A}-{N}" + ("_vision" if VISION else "")
B = Path("data/interim/packages/pkg1/batch")
PRICED = {"enclosure", "shelter", "sunshade", "other"}
inq = pd.read_csv("data/interim/packages/pkg1/manifest/manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
jobs = pd.read_csv("data/interim/backtest_pkg1_jobs.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
rules = pd.read_csv("data/interim/backtest_rfq_items_jobs.csv", dtype={"inquiry_id": str}).query("pkg == 'pkg1'")
rules = rules.set_index("inquiry_id")["gap_pct"]
tabs = load_tabs(B)
SHARES = load_offer_extras([1])
order = sorted(j for j in jobs.index if j in inq.index and jobs.loc[j, "offer_total"] > 0)
random.Random(1).shuffle(order)
PAT = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,}(?:\.\d+)?")
out, items_out, units = [], [], []
di_before, ai_before = spent_this_month(DI_LEDGER), spent_this_month(LEDGER)
for j in order[A:N]:
    f = next(iter(sorted((B / j).glob("*.json"))), None)
    offer = (json.loads(f.read_text(encoding="utf-8")).get("offer") or {}) if f else {}
    lines = offer.get("items") or []
    total = float(jobs.loc[j, "offer_total"])
    figures = {float(v) for ln in lines for v in ln.values() if isinstance(v, (int, float)) and v >= 1000}
    dropped = []

    def shows_our_price(t):
        # dimensions like 1600 / 2250 also look like prices: one shared figure is not enough on its own
        hits = {float(m.replace(",", "")) for m in PAT.findall(t)} & figures
        hit = total in hits or len(hits) >= 2
        dropped.append(1) if hit else None
        return hit
    row = {"inquiry_id": j, "offer_total": total, "rules_gap_pct": rules.get(j),
           "offer_wording_gap_pct": jobs.loc[j, "gap_pct"]}
    try:
        r = read_rfq(Path(inq.loc[j, "local_path"]), j, "Enclosures & Shelters", leave_out=shows_our_price, scans=True)
    except SpendingCapReached as e:
        print(e)
        break
    except Exception as e:
        out.append({**row, "status": f"error: {str(e)[:100]}"})
        continue
    if VISION and r.documents:
        try:
            r.items, vi = sizes_from_drawings(Path(inq.loc[j, "local_path"]), j, r.items, leave_out=shows_our_price)
        except SpendingCapReached as e:
            print(e)
            break
        r.usd += vi["usd"]
        row.update(vision_pages=vi["pages"], vision_filled=vi["filled"])
    row.update(docs=len(r.documents), chars=r.chars, docs_with_our_price=len(dropped), usd=round(r.usd, 5),
               flags="; ".join(r.flags)[:300], unclear="; ".join(r.unclear)[:300],
               roles=" | ".join(f"{a[-45:]}={b}" for a, b in r.documents))
    items, unsized, others = [], [], []
    for i in r.items:
        if i["kind"] not in PRICED:
            continue
        if other_package(i):                   # a skid, tank, spreader bar ... filed under P1: flagged, still priced
            others.append(f"P{other_package(i)}: {i['description'][:60]}")
        it = p1_item(i, tabs[tabs["job"] != j])          # never the job's own sizes
        (items if it else unsized).append(it or i)
        items_out.append({"inquiry_id": j, "text": item_text(i, 1), "kind": i["kind"], "qty": i["quantity"],
                          "qty_stated": i["quantity_stated"], "sized": bool(it), "quote": i["quote"],
                          "source": i["source"]})
    for ln in lines:
        items_out.append({"inquiry_id": j, "text": "OFFER: " + str(ln.get("description"))[:160], "qty": ln.get("qty"),
                          "unit_price": ln.get("rate")})
    if not r.documents:
        out.append({**row, "status": "no documents"})
        continue
    row["other_package"] = "; ".join(others)[:200]
    if not items:
        out.append({**row, "status": "items without size" if unsized else "no items",
                    "unsized": len(unsized)})
        continue
    # extras asked in the customer's documents (the model leaves spec clauses out of its items)
    doc_texts = [t for _l, t in rfq_documents(Path(inq.loc[j, "local_path"]), leave_out=shows_our_price)]
    services = [f"{i['description']} {i['quote']}" for i in r.items if i["kind"] == "service"] \
        + extras_from_documents(doc_texts) + customer_extras(inq.loc[j, "customer"], exclude=j)
    row["asked"] = "|".join(sorted({extra_cause(x) or "" for x in services} - {""}))
    d = make_enclosure_draft(j, items, tabs, exclude_job=j, services=services, shares=SHARES)
    k = to_job_date(d, j)                                                 # today's money -> the offer's date
    boxes = d.final_total - k * sum(a or 0 for _l, a, _n in d.extras)     # boxes only (before 31 Dec)
    row["gap_boxes_only_pct"] = round(100 * (boxes / total - 1), 1)
    row["extras"] = "; ".join(f"{lb}={a or 0:,.0f}" for lb, a, _n in d.extras)
    k = 0
    for rec in items_out:
        if rec["inquiry_id"] == j and rec.get("sized") and k < len(d.items):
            rec["unit_price"] = d.items[k].unit_price
            k += 1
    # unit price per item against the offer line of the nearest box size (area within 30 %): the price model
    # judged on what was read, apart from quantities, options and extras (testing, painting, pallets)
    olines = []
    for ln in lines:
        dims, rate = parse_dims(ln.get("description")), ln.get("rate") or (
            ln["total"] / ln["qty"] if ln.get("total") and ln.get("qty") else None)
        if dims and dims[2] and rate:
            olines.append((box_area_m2(dims), rate))
    for it in d.items:
        if it.unit_price and olines and it.dims[2]:
            a = box_area_m2(it.dims)
            oa, rate = min(olines, key=lambda x: abs(math.log(x[0] / a)))   # first line wins a tie (option 1)
            if abs(math.log(oa / a)) <= math.log(1.3):
                units.append({"inquiry_id": j, "read": it.label[:90], "unit": it.unit_price, "offer_unit": rate,
                              "unit_gap_pct": round(100 * (it.unit_price / rate - 1), 1)})
    cov = jobs.loc[j, "covered_offer"]
    row["covered_offer"] = cov
    if cov == cov and cov:
        row["gap_sized_pct"] = round(100 * (d.final_total / cov - 1), 1)
    out.append({**row, "status": "drafted", "items": len(items), "unsized": len(unsized),
                "qty_missing": sum(i["quantity"] is None for i in r.items if i["kind"] in PRICED),
                "draft": d.final_total, "gap_pct": round(100 * (d.final_total / total - 1), 1)})
T = pd.DataFrame(out)
T.to_csv(f"data/interim/trial_rfq_ai_p1_{TAG}.csv", index=False)
pd.DataFrame(items_out).to_csv(f"data/interim/trial_rfq_ai_p1_{TAG}_items.csv", index=False)
pd.DataFrame(units).to_csv(f"data/interim/trial_rfq_ai_p1_{TAG}_units.csv", index=False)
print(T["status"].value_counts().to_string())
D = T[T["status"] == "drafted"]
groups = [("all drafted", D), ("every size and quantity found", D[(D["unsized"] == 0) & (D["qty_missing"] == 0)])]
if "other_package" in D:
    groups.append(("no skid / tank / other-package item", D[D["other_package"].fillna("") == ""]))
for name, g in groups:
    if len(g):
        print(f"{name}: boxes only {g['gap_boxes_only_pct'].abs().median():.0f} % "
              f"(within 20 %: {(g['gap_boxes_only_pct'].abs() <= 20).sum()}) -> with asked extras:")
        print(f"{name}: {len(g)} jobs | model median |gap| {g['gap_pct'].abs().median():.0f} %, within 20 %: "
              f"{(g['gap_pct'].abs() <= 20).sum()} | rules {g['rules_gap_pct'].abs().median():.0f} % "
              f"({g['rules_gap_pct'].notna().sum()} jobs) | offer wording {g['offer_wording_gap_pct'].abs().median():.0f} %")
if "gap_sized_pct" in T:
    g = T["gap_sized_pct"].dropna().abs()
    print(f"vs the offer's sized lines (yardstick of the offer-wording column): {len(g)} jobs, median |gap| "
          f"{g.median():.0f} %, within 20 %: {(g <= 20).sum()}")
if units:
    u = pd.DataFrame(units)["unit_gap_pct"].abs()
    print(f"unit price of items matched to an offer line by size: {len(u)} items, median |gap| {u.median():.0f} %, "
          f"within 20 %: {(u <= 20).sum()}")
print(f"cost of this run: AI USD {spent_this_month(LEDGER) - ai_before:.3f}, Azure pages USD "
      f"{spent_this_month(DI_LEDGER) - di_before:.3f}; this month AI {spent_this_month(LEDGER):.3f}, "
      f"pages {spent_this_month(DI_LEDGER):.3f}")
print(T.drop(columns=["flags", "unclear", "roles"], errors="ignore").to_string(index=False))
