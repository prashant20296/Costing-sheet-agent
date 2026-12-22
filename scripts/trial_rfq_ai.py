"""Trial: package 7 items read from the RFQ folder by the language model -> draft, against the offer we sent.

usage: python scripts/trial_rfq_ai.py [FROM=0] [TO=20]   (positions in a fixed random order of the P7 jobs)
The prompt was tuned on 0-20 (22 Dec); 20-46 are the jobs it was not tuned on: judge it on those.
The job's own offer lines are left out of the prices, and any document that shows our offered prices is not sent.
Compares, on the same jobs: the model, the line-by-line rules (rfq_items) and the offer wording as input.
Writes data/interim/trial_rfq_ai_p7.csv and _items.csv. Spending: foundry.py's monthly cap.
"""
import json
import random
import re
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.foundry import LEDGER, SpendingCapReached  # noqa: E402
from costing_agent.azure_di import spent_this_month  # noqa: E402
from costing_agent.poles import item_from_text, kind_of, load_refs, make_pole_draft  # noqa: E402
from costing_agent.rfq_ai import pole_text, read_rfq  # noqa: E402

warnings.filterwarnings("ignore")
A, N = (int(sys.argv[1]), int(sys.argv[2])) if len(sys.argv) > 2 else (0, 20)
B = Path("data/interim/packages/pkg7/batch")
inq = pd.read_csv("data/interim/packages/pkg7/manifest/manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
jobs = pd.read_csv("data/interim/backtest_pkg7_jobs.csv", dtype={"inquiry_id": str})
rules = pd.read_csv("data/interim/backtest_rfq_items_jobs.csv", dtype={"inquiry_id": str}).query("pkg == 'pkg7'")
rules = rules.set_index("inquiry_id")["gap_pct"]
refs = load_refs(B)
order = sorted(jobs["inquiry_id"])
random.Random(1).shuffle(order)
out, items_out = [], []
for j in order[A:N]:
    f = next(iter(sorted((B / j).glob("*.json"))))
    offer = json.loads(f.read_text(encoding="utf-8")).get("offer") or {}
    lines = offer.get("items") or []
    figures = {float(v) for ln in lines for k, v in ln.items() if isinstance(v, (int, float)) and v >= 1000}
    pat = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,}(?:\.\d+)?")
    dropped = []

    def shows_our_price(t):
        hit = any(float(m.replace(",", "")) in figures for m in pat.findall(t))
        dropped.append(1) if hit else None
        return hit
    total = float(jobs.set_index("inquiry_id").loc[j, "offer_total"])
    row = {"inquiry_id": j, "offer_total": total, "rules_gap_pct": rules.get(j),
           "offer_wording_gap_pct": jobs.set_index("inquiry_id").loc[j, "gap_pct"]}
    try:
        r = read_rfq(Path(inq.loc[j, "local_path"]), j, "Windsocks & Poles", leave_out=shows_our_price, scans=True)
    except SpendingCapReached as e:
        print(e)
        break
    except Exception as e:
        out.append({**row, "status": f"error: {str(e)[:100]}"})
        continue
    row.update(docs=len(r.documents), chars=r.chars, docs_with_our_price=len(dropped), usd=round(r.usd, 5),
               flags="; ".join(r.flags)[:300], unclear="; ".join(r.unclear)[:300],
               roles=" | ".join(f"{a[-45:]}={b}" for a, b in r.documents))
    if not r.items:
        out.append({**row, "status": "no documents" if not r.documents else "no items"})
        continue
    d = make_pole_draft(j, [item_from_text(pole_text(i), i["quantity"]) for i in r.items], refs, exclude_job=j)
    for i, p in zip(r.items, d.items):
        items_out.append({"inquiry_id": j, "text": pole_text(i), "kind": i["kind"], "qty": i["quantity"],
                          "unit_price": p.unit_price, "quote": i["quote"], "source": i["source"]})
    # price of the main item on its own: offered amount / offered quantity of the windsock and pole lines
    ol = [ln for ln in lines if kind_of(ln.get("description")) in ("windsock", "pole") and ln.get("qty") and ln.get("total")]
    if ol:
        main = max(ol, key=lambda ln: ln["total"])
        near = [(p.unit_price, i["quantity"]) for i, p in zip(r.items, d.items) if p.unit_price]
        unit = main["total"] / main["qty"]
        if near:
            best = max(near)                                # the pole, not a loose sock
            row.update(offer_qty=main["qty"], read_qty=best[1], offer_unit=round(unit), read_unit=best[0],
                       unit_gap_pct=round(100 * (best[0] / unit - 1), 1))
    for ln in lines:
        items_out.append({"inquiry_id": j, "text": "OFFER: " + str(ln.get("description"))[:160], "qty": ln.get("qty"),
                          "unit_price": ln.get("rate")})
    out.append({**row, "status": "drafted", "items": len(r.items), "qty_missing": sum(i["quantity"] is None for i in r.items),
                "draft": d.final_total, "gap_pct": round(100 * (d.final_total / total - 1), 1)})
T = pd.DataFrame(out)
T.to_csv(f"data/interim/trial_rfq_ai_p7_{A}-{N}.csv", index=False)
pd.DataFrame(items_out).to_csv(f"data/interim/trial_rfq_ai_p7_{A}-{N}_items.csv", index=False)
print(T["status"].value_counts().to_string())
D = T[T["status"] == "drafted"]
full = D[D["qty_missing"] == 0]
for name, g in (("all drafted", D), ("every quantity found", full)):
    if len(g):
        print(f"{name}: {len(g)} jobs | model median |gap| {g['gap_pct'].abs().median():.0f} %, within 20 %: "
              f"{(g['gap_pct'].abs() <= 20).sum()} | rules {g['rules_gap_pct'].abs().median():.0f} % "
              f"({g['rules_gap_pct'].notna().sum()} jobs) | offer wording {g['offer_wording_gap_pct'].abs().median():.0f} %")
if "unit_gap_pct" in T:
    u = T["unit_gap_pct"].dropna().abs()
    print(f"unit price of the main item, {len(u)} jobs: median |gap| {u.median():.0f} %, within 20 %: {(u <= 20).sum()}; "
          f"quantity found in {T['read_qty'].notna().sum()}, equal to the offer in {(T['read_qty'] == T['offer_qty']).sum()}")
print(f"cost of this run USD {T.get('usd', pd.Series(dtype=float)).sum():.3f}; this month USD {spent_this_month(LEDGER):.3f}")
print(T.drop(columns=["flags", "unclear", "roles"], errors="ignore").to_string(index=False))
