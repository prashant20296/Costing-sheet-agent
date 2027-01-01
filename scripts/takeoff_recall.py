"""How much of the estimator's item list can the AI take-off pre-fill from the RFQ folder alone?

For each job of a take-off trial (scripts/trial_takeoff_ai.py) the AI lines are compared with the job's own costing
BOQ (the estimator's take-off, item_rates.load_library), in coarse groups: steel, pipe, fittings & flanges, valves,
equipment, instruments & electrical.  Per job:
  recall     = share of the BOQ's groups the AI also lists
  amount_recall = the same weighted by the BOQ amount of each group (what share of the money the AI pre-fills)
  precision  = share of the AI's groups that the BOQ has (the rest: not ours to supply, or read wrongly)
and F1 of recall and precision.  Sizes: for pipe, valves and fittings, the share of BOQ sizes the AI also gives.

usage: python scripts/takeoff_recall.py [TRIAL_TAG=20-80]
Writes data/interim/takeoff_recall_<TAG>.csv (local only).
"""
from __future__ import annotations

import re
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.item_rates import kind_of, load_library  # noqa: E402

warnings.filterwarnings("ignore")
TAG = sys.argv[1] if len(sys.argv) > 1 else "20-80"
GROUP = {"plate": "steel", "section": "steel", "structural_steel": "steel", "grating": "steel", "support": "steel",
         "pipe": "pipe",
         "fitting": "fittings", "elbow": "fittings", "tee": "fittings", "reducer": "fittings", "cap": "fittings",
         "olet": "fittings", "coupling": "fittings", "flange": "fittings", "blind": "fittings", "bolt": "fittings",
         "gasket": "fittings",
         "valve": "valves",
         "pump": "equipment", "tank_or_vessel": "equipment", "filter_or_strainer": "equipment", "strainer": "equipment",
         "equipment_other": "equipment",
         "instrument": "instr_elec", "electrical": "instr_elec"}
SIZED = {"pipe", "valves", "fittings"}
SIZE = re.compile(r'(\d+(?:\.\d+)?|\d\s*\d/\d|\d/\d)\s*(?:"|”|inch|in\b|nb\b)', re.I)


def size_of(t: str) -> float | None:
    m = SIZE.search(str(t))
    if not m:
        return None
    s = m.group(1).replace(" ", "+")
    try:
        if "/" in s:
            whole, _, frac = s.rpartition("+")
            a, b = frac.split("/")
            return (float(whole) if whole else 0.0) + float(a) / float(b)
        return float(s)
    except ValueError:
        return None


def main() -> None:
    lines = pd.read_csv(f"data/interim/trial_takeoff_ai_{TAG}_lines.csv", dtype={"inquiry_id": str})
    trial = pd.read_csv(f"data/interim/trial_takeoff_ai_{TAG}.csv", dtype={"inquiry_id": str})
    lib = load_library([Path(f"data/interim/packages/pkg{p}/batch") for p in (2, 3, 4, 5, 10, 11)])
    lib["job"] = lib["job"].astype(str)
    rows = []
    for r in trial[trial["status"].isin(["drafted", "only bought-out items"])].itertuples():
        ai = lines[lines["inquiry_id"] == r.inquiry_id].copy()
        boq = lib[lib["job"] == r.inquiry_id].copy()
        if ai.empty or boq.empty:
            continue
        ai["g"] = [GROUP.get(k) or GROUP.get(kind_of(t)) for k, t in zip(ai["kind"], ai["text"])]
        boq["g"] = boq["kind"].map(GROUP)
        a_g, b_g = set(ai["g"].dropna()), set(boq["g"].dropna())
        if not b_g:
            continue
        money = boq.groupby("g")["amount"].sum()
        rec = len(a_g & b_g) / len(b_g)
        prec = len(a_g & b_g) / len(a_g) if a_g else 0.0
        sizes_b = {(g, size_of(d) or s) for g, d, s in zip(boq["g"], boq["description"], boq["size_in"]) if g in SIZED}
        sizes_b = {x for x in sizes_b if x[1] == x[1] and x[1]}
        sizes_a = {(g, size_of(t)) for g, t in zip(ai["g"], ai["text"]) if g in SIZED and size_of(t)}
        rows.append({"inquiry_id": r.inquiry_id, "pkg": r.pkg, "boq_groups": len(b_g), "ai_groups": len(a_g),
                     "recall": round(rec, 2), "precision": round(prec, 2),
                     "f1": round(2 * rec * prec / (rec + prec), 2) if rec + prec else 0.0,
                     "amount_recall": round(money[list(a_g & b_g)].sum() / money.sum(), 2) if money.sum() else None,
                     "size_recall": round(len(sizes_a & sizes_b) / len(sizes_b), 2) if sizes_b else None,
                     "missed": ", ".join(sorted(b_g - a_g)), "extra": ", ".join(sorted(a_g - b_g))})
    R = pd.DataFrame(rows)
    R.to_csv(f"data/interim/takeoff_recall_{TAG}.csv", index=False)
    pd.set_option("display.width", 220)
    print(R.to_string(index=False))
    print(f"\n{len(R)} jobs with an AI take-off and an own BOQ")
    print(R.groupby("pkg")[["recall", "precision", "f1", "amount_recall", "size_recall"]].median().round(2).to_string())
    print("all (median):", R[["recall", "precision", "f1", "amount_recall", "size_recall"]].median().round(2).to_dict())
    miss = pd.Series([m for s in R["missed"] for m in s.split(", ") if m]).value_counts()
    print("groups most often missed:", miss.to_dict())


if __name__ == "__main__":
    main()
