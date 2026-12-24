"""Why the offer differs from "the costing": split each offer into what the costing tabs explain and what not.

usage: python scripts/offer_costing_gap.py [PACKAGE ...]      (default 2; run from the repo root)
Writes data/interim/offer_costing_gap_pkg<N>.csv (one row per job) and _items.csv (one row per offer line).

Found on package 2 (24 Dec): the back-tests compared the offer with ONE costing tab, but
  - a tab usually prices one unit and the offer line multiplies it by the quantity;
  - a workbook has one tab per offer item, plus a summary tab ("Sheet2", "Price Summary") equal to the offer and
    old revisions (R1, R2, "(2)", "old") that must not be added;
  - offers add lines priced without any costing tab: testing / certification / SMR, FAT assist, design review,
    cable installation, tubing supply.
So each offer line is matched to a tab BY VALUE: the line's unit rate or its total within 10 % of a tab's final
total (summary tabs left out). Lines with no such tab are "priced in the offer only", with a cause by keyword.
"""
import json
import re
import sys
from pathlib import Path

import pandas as pd

TOL = 0.10
CAUSE = [("main item, no tab at this price", r"fabricat|manufactur|material(s)? suppl|supply of material|supply and fab"),
         ("testing / certification", r"test|certif|inspection|tpi|third.?party|smr\b|witness|dossier|mdr\b"),
         ("FAT / commissioning assist", r"\bfat\b|\bsat\b|commission|assist|supervision"),
         ("design / engineering", r"design|engineer|calculation|drawing prep|review|analysis"),
         ("electrical / cabling", r"cable|electrical|e&i|junction|lighting"),
         ("tubing / piping supply", r"tub(e|ing)|fitting|pipe|piping|spool"),
         ("transport / packing", r"transport|delivery|packing|crate|freight"),
         ("painting / coating", r"paint|coating|galvani"),
         ("bought-out item", r"pump|motor|valve|actuator|instrument|gauge|filter|strainer|sling|shackle|hose|"
          r"regulator|meter|cylinder|accumulator")]


def cause_of(text):
    t = str(text).lower()
    return next((name for name, rx in CAUSE if re.search(rx, t)), "other")


def near(a, b):
    return a and b and abs(a / b - 1) <= TOL


def job_rows(pkg: str):
    bdir = Path(f"data/interim/packages/{pkg}/batch")
    summ = pd.read_csv(bdir / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
    jobs, items = [], []
    for jf in sorted(bdir.glob("*/*.json")):
        inq = jf.parent.name
        try:
            d = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            continue
        offer = d.get("offer") or {}
        lines = []
        for i in offer.get("items") or []:
            tot = i.get("total") or i.get("amount")
            if tot and tot > 0:
                qty = i.get("qty") or 1
                lines.append({"desc": str(i.get("description") or ""), "qty": qty, "total": tot,
                              "rate": i.get("rate") or tot / qty})
        # one figure repeated on every line = the grand total pasted per line, not line prices
        if len(lines) > 1 and len({round(x["total"]) for x in lines}) == 1:
            lines = []
        gt = [g for g in offer.get("grand_totals") or [] if g]
        offer_total = gt[0] if gt else (sum(x["total"] for x in lines) or None)
        tabs = []
        for s in (d.get("costing") or {}).get("scenarios") or []:
            ft = (s.get("totals") or {}).get("final_total")
            if ft and 1 < ft < 1e9:
                tabs.append({"sheet": s["sheet"], "final": ft})
        summary_tabs = [t for t in tabs if offer_total and near(t["final"], offer_total) and len(tabs) > 1]
        work = [t for t in tabs if t not in summary_tabs]
        r = summ.loc[inq] if inq in summ.index else None
        headline = float(r["final_total"]) if r is not None and r["final_total"] == r["final_total"] else None
        costed = offer_only = 0.0
        by_cause, markups = {}, []
        for x in lines:
            hit = next(((t, "per unit") for t in work if near(x["rate"], t["final"])), None) or \
                next(((t, "all units") for t in work if near(x["total"], t["final"])), None)
            row = {"package": pkg, "inquiry_id": inq, "offer_line": x["desc"][:120], "qty": x["qty"],
                   "rate": round(x["rate"], 2), "total": x["total"]}
            if hit:
                t, how = hit
                base = t["final"] * (x["qty"] if how == "per unit" else 1)
                markups.append(x["total"] / base)
                row.update(tab=t["sheet"], tab_final=round(t["final"], 2), tab_is=how, cause="costed in a tab")
                costed += x["total"]
            else:
                c = cause_of(x["desc"])
                # nearest tab outside the 10 %: offer price / costing for that item (revised or marked up?)
                cands = [(x["rate"] / t["final"], t["sheet"]) for t in work] + \
                        [(x["total"] / t["final"], t["sheet"]) for t in work]
                cands = [cd for cd in cands if 0.5 <= cd[0] <= 2.0]
                best = min(cands, key=lambda cd: abs(cd[0] - 1)) if cands else (None, None)
                row.update(tab=None, tab_final=None, tab_is=None, cause=c,
                           nearest_tab=best[1], nearest_ratio=round(best[0], 3) if best[0] else None)
                offer_only += x["total"]
                by_cause[c] = by_cause.get(c, 0) + x["total"]
            items.append(row)
        lt = sum(x["total"] for x in lines)
        whole = any(near(t["final"], offer_total) for t in tabs) if offer_total else False
        share = 100 * costed / lt if lt else None
        extras = {k: v for k, v in by_cause.items() if k != "main item, no tab at this price"}
        if not tabs or not offer_total:
            why = "no costing tab or no offer total read"
        elif whole and (share is None or share < 90):
            why = "one tab prices the whole offer"
        elif share is not None and share >= 90:
            why = "offer = item tabs x quantity"
        elif share is not None and by_cause.get("main item, no tab at this price", 0) < 0.1 * lt and extras:
            why = "items costed; extras priced in the offer only"
        elif share is not None:
            why = "main items priced differently from every tab (revised, marked up or costed elsewhere)"
        else:
            why = "offer has no line prices"
        jobs.append({"package": pkg, "inquiry_id": inq, "customer": offer.get("customer"), "offer_total": offer_total,
                     "offer_lines": len(lines), "headline_tab": r["best_tab"] if r is not None else None,
                     "headline_total": headline, "tabs": len(tabs), "summary_tabs": len(summary_tabs),
                     "offer_over_headline": round(offer_total / headline, 2) if offer_total and headline else None,
                     "costed_share_pct": round(100 * costed / lt, 1) if lt else None,
                     "offer_only_share_pct": round(100 * offer_only / lt, 1) if lt else None,
                     "offer_only_lines": "; ".join(f"{k} {v:,.0f}" for k, v in sorted(by_cause.items(), key=lambda kv: -kv[1])),
                     "markup_offer_over_tab": round(pd.Series(markups).median(), 3) if markups else None,
                     "explanation": why})
    return pd.DataFrame(jobs), pd.DataFrame(items)


def main(pkgs):
    for p in pkgs:
        j, i = job_rows(f"pkg{p}")
        j.to_csv(f"data/interim/offer_costing_gap_pkg{p}.csv", index=False)
        i.to_csv(f"data/interim/offer_costing_gap_pkg{p}_items.csv", index=False)
        k = j.dropna(subset=["costed_share_pct"])
        print(f"pkg{p}: {len(j)} jobs, {len(k)} with priced offer lines; offer/headline tab median "
              f"{j.offer_over_headline.median():.2f}; share of offer value found in a costing tab: median "
              f"{k.costed_share_pct.median():.0f} %, jobs fully costed (>=90 %) {int((k.costed_share_pct >= 90).sum())}, "
              f"none costed {int((k.costed_share_pct == 0).sum())}; offer/tab on costed lines median "
              f"{j.markup_offer_over_tab.median():.3f}")
        if len(i):
            g = i[i.cause != "costed in a tab"].groupby("cause")["total"].agg(["count", "sum"])
            print(g.sort_values("sum", ascending=False).to_string())


if __name__ == "__main__":
    main(sys.argv[1:] or ["2"])
