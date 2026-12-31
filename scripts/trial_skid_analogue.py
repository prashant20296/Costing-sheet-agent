"""Trial: package 2 skids priced from the RFQ by analogy (skid profile -> most alike past skids), leave-one-out.

usage: python scripts/trial_skid_analogue.py [read]   ('read' calls the model for profiles not cached yet)
Per P2 job with an offer: the model reads the skid profile from the customer's documents (any document showing the
offer's own prices is not sent), then the job is priced from the OTHER jobs' offers (its own never counts).
Yardstick = the offer sent. Compared with the line-by-line RFQ draft (backtest_skids_rfq_jobs.csv).
Writes data/interim/trial_skid_analogue.csv. Spending: foundry.py monthly cap, booked before each call.
"""
import json
import pickle
import re
import sys
import warnings
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.curation import load_curation, no_offer_yardstick  # noqa: E402
from costing_agent.foundry import LEDGER, SpendingCapReached, spent_this_month  # noqa: E402
from costing_agent.skid_profile import (Profile, analogue_price, main_skid, read_profile,  # noqa: E402
                                       read_profile_from_proposal, spread)

warnings.filterwarnings("ignore")
READ = len(sys.argv) > 1 and sys.argv[1] == "read"
B = Path("data/interim/packages/pkg2/batch")
CACHE = Path("data/interim/skid_profiles_pkg2.pkl")
inq = pd.read_csv("data/interim/packages/pkg2/manifest/manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
summ = pd.read_csv(B / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
rules = pd.read_csv("data/interim/backtest_skids_rfq_jobs.csv", dtype={"inquiry_id": str}).query("pkg == 'pkg2'")
rules = rules.set_index("inquiry_id")
NO_OFFER = no_offer_yardstick(load_curation())
PAT = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,}(?:\.\d+)?")
profiles: dict[str, Profile] = pickle.loads(CACHE.read_bytes()) if CACHE.is_file() else {}
ai_before = spent_this_month(LEDGER)

jobs = [j for j in summ.index if summ.loc[j, "offer_total"] > 0 and j in inq.index and j not in NO_OFFER]
for j in jobs:
    if j in profiles or not READ:
        continue
    f = next(iter(sorted((B / j).glob("*.json"))), None)
    offer = (json.loads(f.read_text(encoding="utf-8")).get("offer") or {}) if f else {}
    total = float(summ.loc[j, "offer_total"])
    figures = {float(v) for ln in offer.get("items") or [] for v in ln.values()
               if isinstance(v, (int, float)) and v >= 1000}

    def shows_our_price(t):
        hits = {float(m.replace(",", "")) for m in PAT.findall(t)} & figures
        return total in hits or len(hits) >= 2
    try:
        profiles[j] = read_profile(Path(inq.loc[j, "local_path"]), j, leave_out=shows_our_price, scans=False)
    except SpendingCapReached as e:
        print("stopped:", e)
        break
    except Exception as e:
        profiles[j] = Profile(j, flags=[f"error {type(e).__name__}: {str(e)[:120]}"])
    CACHE.write_bytes(pickle.dumps(profiles))

# the library of past skids: every past job as UEM's own proposal describes it (most P2 folders hold no RFQ)
PCACHE = Path("data/interim/skid_profiles_pkg2_proposals.pkl")
proposals: dict[str, Profile] = pickle.loads(PCACHE.read_bytes()) if PCACHE.is_file() else {}
for j in jobs:
    if j in proposals or not READ or not isinstance(inq.loc[j, "primary_offer"], str):
        continue
    try:
        proposals[j] = read_profile_from_proposal(Path(inq.loc[j, "local_path"]) / inq.loc[j, "primary_offer"], j)
    except SpendingCapReached as e:
        print("stopped:", e)
        break
    except Exception as e:
        proposals[j] = Profile(j, flags=[f"error {type(e).__name__}: {str(e)[:120]}"])
    PCACHE.write_bytes(pickle.dumps(proposals))
past = [(proposals[j], float(summ.loc[j, "offer_total"])) for j in jobs if j in proposals and proposals[j].skids]
print(f"library: {len(past)} past jobs described from their proposals")
out = []
for j in jobs:
    p = profiles.get(j)
    offer = float(summ.loc[j, "offer_total"])
    # upper bound: if the reading were perfect (input = what UEM itself understood the job to be)
    q = proposals.get(j)
    ub = analogue_price(q, past, exclude=j) if q is not None and q.skids else None
    row = {"inquiry_id": j, "offer_total": offer, "costing_total": summ.loc[j, "final_total"],
           "rules_status": rules["status"].get(j), "rules_vs_offer_pct": rules["vs_offer_pct"].get(j),
           "perfect_read_vs_offer_pct": round(100 * (ub.total / offer - 1), 1) if ub and ub.total else None}
    if p is None or not p.skids:
        out.append({**row, "status": "no skid read" if p else "not read", "flags": "; ".join(p.flags) if p else ""})
        continue
    m = main_skid(p)
    a = analogue_price(p, past, exclude=j)
    out.append({**row, "status": "priced" if a.total else a.note, "skids": p.n_skids, "kind": m["kind"],
                "material": m["material"], "pumps": m.get("pumps_per_skid"), "equipment_by": m["equipment_by"],
                "footprint_m2": round(m["length_m"] * m["width_m"], 1) if m.get("length_m") and m.get("width_m") else None,
                "analogue_total": round(a.total) if a.total else None,
                "vs_offer_pct": round(100 * (a.total / offer - 1), 1) if a.total else None,
                "spread": spread(a), "neighbours": " ".join(f"{n[0]}({n[1]:.1f})" for n in a.neighbours),
                "flags": "; ".join(p.flags)})
T = pd.DataFrame(out)
T.to_csv("data/interim/trial_skid_analogue.csv", index=False)

pr = T[T["status"] == "priced"]
g = pr["vs_offer_pct"].abs()
print(T[["inquiry_id", "status", "perfect_read_vs_offer_pct", "skids", "kind", "material", "pumps", "equipment_by", "footprint_m2", "offer_total",
         "analogue_total", "vs_offer_pct", "spread", "rules_vs_offer_pct"]].to_string(index=False))
print(f"\njobs with an offer: {len(T)}; priced by analogy: {len(pr)}; median |gap| vs offer {median(g):.1f} %; "
      f"within 20 %: {(g <= 20).sum()}; within 30 %: {(g <= 30).sum()}" if len(pr) else "nothing priced")
both = pr[pr["rules_vs_offer_pct"].notna()]
if len(both):
    print(f"same jobs, line-by-line RFQ draft: {len(both)} jobs, median |gap| {both['rules_vs_offer_pct'].abs().median():.1f} % "
          f"vs analogy {both['vs_offer_pct'].abs().median():.1f} %")
u = T["perfect_read_vs_offer_pct"].dropna().abs()
print(f"perfect reading (proposal profile as input): {len(u)} jobs, median |gap| {u.median():.1f} %, "
      f"within 20 %: {(u <= 20).sum()}, within 30 %: {(u <= 30).sum()}")
print(f"model spend this run: USD {spent_this_month(LEDGER) - ai_before:.2f}")
