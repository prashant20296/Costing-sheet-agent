"""Trial: packages 2-5, 11 - first take-off read from the RFQ folder by the language model -> priced draft.

usage: python scripts/trial_takeoff_ai.py [FROM=0] [TO=20]   (positions in a fixed random order of the jobs)
Tune on 0-20; judge on the jobs after that. Yardstick: the job's own costing total (as the other P2-P5 columns).
The job's own lines never price its draft (exclude_job), and any document showing our offer or costing figures is not
sent (our quotations and estimation sheets filed in customer folders: rfq_files / OUR_LETTER, and figures here).
Compares, on the same jobs: the model, the RFQ rules (backtest_skids_rfq) and our own BOQ as input.
Writes data/interim/trial_takeoff_ai_<FROM>-<TO>.csv and _lines.csv. Spending: foundry.py / azure_di.py caps.
"""
import json
import random
import re
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.azure_di import LEDGER as DI_LEDGER, spent_this_month  # noqa: E402
from costing_agent.foundry import LEDGER, SpendingCapReached  # noqa: E402
from costing_agent.item_rates import load_library, price_one  # noqa: E402
from costing_agent.rfq_ai import read_takeoff, takeoff_need  # noqa: E402
from costing_agent.skids import load_job_ratios, make_skid_draft  # noqa: E402

warnings.filterwarnings("ignore")
A, N = (int(sys.argv[1]), int(sys.argv[2])) if len(sys.argv) > 2 else (0, 20)
NAMES = {"pkg2": "Process Skids", "pkg3": "Fire Skids", "pkg4": "Headers, Hydrants & CuNi Spools",
         "pkg5": "Complete Packages (metering, dosing ...)", "pkg11": "Other / one-off fabrication"}
jobs = pd.concat([pd.read_csv("data/interim/backtest_pkg2-5_jobs.csv", dtype={"inquiry_id": str}),
                  pd.read_csv("data/interim/backtest_pkg10-11_jobs.csv", dtype={"inquiry_id": str})])
jobs = jobs[jobs["pkg"].isin(NAMES)].set_index("inquiry_id")
rules = pd.read_csv("data/interim/backtest_skids_rfq_jobs.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
LIB = {}


def library(pkg):
    group = (2, 3, 4, 5) if pkg != "pkg11" else (10, 11)
    if group not in LIB:
        dirs = [Path(f"data/interim/packages/pkg{p}/batch") for p in group]
        LIB[group] = load_library(dirs), load_job_ratios(dirs)
    return LIB[group]


order = sorted(jobs.index)
random.Random(1).shuffle(order)
PAT = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,}(?:\.\d+)?")
out, lines_out = [], []
di_before, ai_before = spent_this_month(DI_LEDGER), spent_this_month(LEDGER)
for j in order[A:N]:
    pkg = jobs.loc[j, "pkg"]
    man = pd.read_csv(f"data/interim/packages/{pkg}/manifest/manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
    f = next(iter(sorted(Path(f"data/interim/packages/{pkg}/batch/{j}").glob("*.json"))), None)
    offer = (json.loads(f.read_text(encoding="utf-8")).get("offer") or {}) if f else {}
    figures = {float(v) for ln in offer.get("items") or [] for v in ln.values() if isinstance(v, (int, float)) and v >= 1000}
    totals = {round(float(x)) for x in (jobs.loc[j, "costing_total"], jobs.loc[j, "offer_total"]) if x == x and x}
    dropped = []

    def shows_our_price(t):
        found = {float(m.replace(",", "")) for m in PAT.findall(t)}
        hit = bool({round(x) for x in found} & totals) or len(found & figures) >= 2
        dropped.append(1) if hit else None
        return hit
    cost = float(jobs.loc[j, "costing_total"])
    row = {"inquiry_id": j, "pkg": pkg, "costing_total": cost, "own_boq_gap_pct": jobs.loc[j, "vs_costing_pct"],
           "rules_gap_pct": rules["vs_costing_pct"].get(j)}
    try:
        r = read_takeoff(Path(man.loc[j, "local_path"]), j, NAMES[pkg], leave_out=shows_our_price, scans=True)
    except SpendingCapReached as e:
        print(e)
        break
    except Exception as e:
        out.append({**row, "status": f"error: {str(e)[:100]}"})
        continue
    row.update(docs=len(r.documents), chars=r.chars, docs_with_our_price=len(dropped), usd=round(r.usd, 5),
               unclear="; ".join(r.unclear)[:300], flags="; ".join(r.flags)[:300])
    if not r.documents:
        out.append({**row, "status": "no documents"})
        continue
    if not r.items:
        out.append({**row, "status": "no items"})
        continue
    lib, ratios = library(pkg)
    need = takeoff_need(r.items)
    fab = [n for n in need if not n["bought_out"]]
    bo = [price_one(n["description"], n["qty"], n["uom"], lib, material=n["material"], exclude=j)
          for n in need if n["bought_out"]]
    bought = round(sum(pl.amount or 0 for pl in bo if pl.how == "same key"), 2)   # option: only close matches
    for n, pl in zip([n for n in need if n["bought_out"]], bo):
        lines_out.append({"inquiry_id": j, "kind": n["kind"], "text": "BOUGHT-OUT " + n["description"][:110],
                          "qty": n["qty"], "uom": n["uom"], "unit_price": pl.unit_price, "amount": pl.amount,
                          "how": pl.how})
    if not fab:
        out.append({**row, "status": "only bought-out items", "bought_out": bought, "lines": len(need)})
        continue
    d = make_skid_draft(j, fab, lib, ratios, pkg=pkg, exclude_job=j)
    for n, pl in zip(fab, d.lines):
        lines_out.append({"inquiry_id": j, "kind": n["kind"], "text": pl.description[:120], "qty": n["qty"],
                          "uom": n["uom"], "kg": n["weight_kg"], "unit_price": pl.unit_price, "amount": pl.amount,
                          "how": pl.how, "note": n["note"]})
    priced = sum(pl.unit_price is not None for pl in d.lines)
    out.append({**row, "status": "drafted", "lines": len(d.lines), "priced_pct": round(100 * priced / len(d.lines)),
                "bought_out_lines": len(bo), "bought_out": bought,
                "qty_missing": sum(i["quantity"] is None for i in r.items), "material": d.material,
                "draft": d.final_total, "gap_pct": round(100 * (d.final_total / cost - 1), 1),
                "gap_with_bought_out_pct": round(100 * ((d.final_total + bought) / cost - 1), 1)})
T = pd.DataFrame(out)
T.to_csv(f"data/interim/trial_takeoff_ai_{A}-{N}.csv", index=False)
pd.DataFrame(lines_out).to_csv(f"data/interim/trial_takeoff_ai_{A}-{N}_lines.csv", index=False)
print(T["status"].value_counts().to_string())
D = T[T["status"] == "drafted"]
for name, g in list(D.groupby("pkg")) + [("all", D)]:
    print(f"{name}: {len(g)} jobs | model median |gap| vs own costing {g['gap_pct'].abs().median():.0f} %, within 20 %: "
          f"{(g['gap_pct'].abs() <= 20).sum()} | RFQ rules {g['rules_gap_pct'].abs().median():.0f} % "
          f"({g['rules_gap_pct'].notna().sum()} jobs) | own BOQ {g['own_boq_gap_pct'].abs().median():.0f} % | "
          f"with bought-out option {g['gap_with_bought_out_pct'].abs().median():.0f} %")
print(f"cost of this run: AI USD {spent_this_month(LEDGER) - ai_before:.3f}, Azure pages USD "
      f"{spent_this_month(DI_LEDGER) - di_before:.3f}; this month AI {spent_this_month(LEDGER):.3f}, "
      f"pages {spent_this_month(DI_LEDGER):.3f}")
print(T.drop(columns=["flags", "unclear"], errors="ignore").to_string(index=False))
