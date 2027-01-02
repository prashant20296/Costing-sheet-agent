"""Packages 2-5 (process skids, fire skids, headers/spools, complete packages): item list -> draft costing.

  1. every need line priced from the past BOQ-line library (item_rates.price_one)
  2. material total = sum of the lines
  3. every other cost category (fabrication, NDT, painting, FAT, transport ...) and the margin as a ratio
     to the material total: median of the k past jobs (packages 2-5) whose item list reads most alike.
     The total is 3-5x the BOQ material, so this choice weighs most.
     When most of the material value carries a weight (steel skids, P2), the add-on costs go per kg of the
     same kind of past jobs instead: labour follows weight, and a ratio to material would make stainless
     jobs look cheap to build (P2 back-test: 15.4 % per kg vs 30.5 % per material AED).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

from .rules import escalation
from .enclosure import text_similarity
from .item_rates import PricedLine, kind_of, per_set_weight, price_one

import re

# Equipment the client supplies in most skid jobs (P2 offers 24 Dec: 40 of 53 exclude pumps, instruments and
# other equipment; our own supplier POs for P2 orders hold one pump line). From an RFQ reading these lines are
# listed as client-supplied and left out of the total unless the draft is asked to supply them.
EQUIPMENT_KINDS = {"pump", "instrument"}
EQUIPMENT_RX = re.compile(r"\bmotor\b|agitator|mixer|compressor|blower|dosing\s*(unit|system)|\bvfd\b|"
                          r"control\s*panel|\bplc\b|analy[sz]er|flow\s*meter|dampener|calibration\s*(pot|column)|"
                          r"accumulator|safety\s*valve|relief\s*valve|\bpsv\b|tote\s*tank", re.I)
# Stock lengths and offcuts: steel bought for won P2 jobs was 1.00-1.26x the estimators' take-off weight
# (project BOMs of 2235, 1890, 1839, 1852, 2051). A net weight read from drawings gets this allowance.
STOCK_ALLOWANCE = 0.10
# Cost split seen in past jobs (PCS of 25 P2 orders: material 48 %, labour 42 %, margin 15 % median): a draft
# far outside these bands is flagged
MATERIAL_SHARE = (0.15, 0.75)      # material / draft total
MARGIN_SHARE = (0.05, 0.40)        # margin / draft total
# Lines priced in the offer only, with no costing tab (offer-vs-costing analysis 24 Dec): shown as options
EXTRA_CAUSES = {"testing / certification": "Testing, inspection & third-party certification",
                "FAT / commissioning assist": "FAT assistance / commissioning",
                "design / engineering": "Design, structural / blast calculation, design review",
                "electrical / cabling": "Cable, cable tray & gland installation",
                "tubing / piping supply": "Tubing / piping supply & hook-up",
                "transport / packing": "Transport / packing",
                "painting / coating": "Painting / coating (if not in the fabrication)"}

# The estimator's reference rates for those extras (26 Dec): no fixed %, per unit / skid / lot by scope.
# cause -> (label, AED per unit or None, range text). None = priced from a vendor quote, not a rate.
ESTIMATOR_RATES = {
    "testing / certification": [
        ("Load testing (per unit or lot)", 9500.0, "AED 7,500 - 12,500 per unit or lot"),
        ("Third-party / DNV certification", None, "vendor quote (or estimate) + 30 % markup; get an updated quote")],
    "FAT / commissioning assist": [("FAT assistance (per skid)", 1500.0,
                                    "AED 1,200 - 1,800 per skid, by manpower, team and scope")],
    "design / engineering": [("Structural / blast calculation (per unit)", 8500.0, "AED 8,500 per unit (11735)")],
    "electrical / cabling": [("Cable & cable tray installation (per skid)", 1800.0,
                              "AED 1,800 per skid when materials are free-issued")],
}

WEIGHED_SHARE = 0.7  # back-test sweep: 0.5 32.6 %, 0.7 32.0 %, 0.85 37.5 %, 0.95 39.0 % (all P2-P5)
SCALE_WARN = 3      # material outside 1/3x .. 3x of the similar past jobs -> flag
MISREAD_TOTAL = 1e9   # no UEM job comes near AED 1 bn: such a total is a misread sheet
# neighbour score = text similarity - weight x |log size difference|, per package. Leave-one-out on the past
# jobs' own material (2 Jan): P5 31.3 -> 16.3 % (w 0.05 19.3, 0.15 19.8); P2 16.5 -> 21.8 %, so P2-4 keep 0
SIZE_WEIGHT = {"pkg5": 0.1}
K_JOBS = 3          # back-test of the total/material ratio: item-list wording k=3 21.6 %, package median 30 %, size 30 %


def load_job_ratios(batch_dirs) -> pd.DataFrame:
    """Per past job (headline tab): BOQ material total, final total, and each category as a ratio to it."""
    rows = []
    for bdir in batch_dirs:
        bdir = Path(bdir)
        s = pd.read_csv(bdir / "batch_summary.csv", dtype={"inquiry_id": str})
        for r in s.itertuples(index=False):
            if r.status != "ok" or not isinstance(r.best_tab, str) or not (r.final_total and r.final_total > 0):
                continue
            if r.final_total > MISREAD_TOTAL:
                continue          # costing misread (13717: unit price column read as amount, AED 10.5 bn)
            boq_f = next(iter((bdir / r.inquiry_id).glob("*_boq_lines.csv")), None)
            cl_f = next(iter((bdir / r.inquiry_id).glob("*_cost_lines.csv")), None)
            if boq_f is None or cl_f is None:
                continue
            b, c = pd.read_csv(boq_f), pd.read_csv(cl_f)
            b, c = b[b["sheet"] == r.best_tab], c[c["sheet"] == r.best_tab]
            svc = b["description"].map(lambda t: kind_of(t) == "service")
            boq = b.loc[~svc, "amount"].clip(lower=0).sum()       # cost items in the BOQ are not material
            kg_lines = [per_set_weight(a, k if k == k else None, st if st == st else None)
                        for a, k, st in zip(b.loc[~svc, "amount"], b.loc[~svc, "total_weight_kg"], b.loc[~svc, "sets"])]
            kg = sum(x for x in kg_lines if x)
            weighed = sum(a for a, x in zip(b.loc[~svc, "amount"], kg_lines) if x and a > 0)
            boq_services = b.loc[svc, "amount"].clip(lower=0).sum()
            if boq <= 0 and b["amount"].fillna(0).le(0).all():
                # a weight list priced as one line in the build-up ('Material | kg | 3.30', 11790 skid tabs, the
                # tab that equals the offer per the estimator): material from that line, every item weighed
                mat_c = c[(c["category"].astype(str) == "material") & (c["amount"] > 0)]["amount"].sum()
                w = pd.to_numeric(b.loc[~svc, "total_weight_kg"], errors="coerce").clip(lower=0).sum()
                if mat_c > 0 and w > 0:
                    boq, kg, weighed = float(mat_c), float(w), float(mat_c)
            if boq <= 0 or not 1.05 <= r.final_total / boq <= 8:      # BOQ is not the material, or misread
                continue
            c = c[c["amount"] > 0].assign(category=c["category"].astype(object).fillna("other"))
            ratio = (c[c["category"] != "material"].groupby("category")["amount"].sum() / boq).to_dict()
            if boq_services > 0:
                ratio["services_in_boq"] = boq_services / boq
            esc = escalation(r.inquiry_id)                       # money per kg -> today's money (rules.py)
            per_kg = {k: v * boq / kg * esc for k, v in ratio.items()} if kg > 0 else {}
            rows.append({"job": r.inquiry_id, "pkg": bdir.parent.name, "customer": r.customer,
                         "text": " ".join(b["description"].dropna().astype(str)),
                         "material": round(boq, 2), "final_total": r.final_total,
                         "ratio_total": round(r.final_total / boq, 4),
                         "kg": round(kg, 2), "weighed_share": round(weighed / boq, 3),
                         "addon_per_kg": round((r.final_total - boq) / kg * esc, 4) if kg > 0 else None,
                         **{f"k:{k}": round(v, 4) for k, v in per_kg.items()},
                         "offer_total": getattr(r, "offer_total", None),
                         **{f"r:{k}": round(v, 4) for k, v in ratio.items()}})
    return pd.DataFrame(rows)


def load_offer_extras(pkgs, root: str | Path = "data/interim", min_jobs: int = 3) -> pd.DataFrame:
    """Per kind of offer-only line (testing, FAT, design, cabling ...): in how many past offers it was priced
    without a costing tab, and its value as a share of the rest of that offer (median, quartiles, AED median).
    From data/interim/offer_costing_gap_pkg<N>_items.csv (scripts/offer_costing_gap.py)."""
    frames = [pd.read_csv(f) for p in pkgs if (f := Path(root) / f"offer_costing_gap_pkg{p}_items.csv").is_file()]
    if not frames:
        return pd.DataFrame(columns=["cause", "jobs", "of_jobs", "pct_median", "pct_p25", "pct_p75", "aed_median"])
    d = pd.concat(frames)
    d = d[d["total"] > 0]
    rows = []
    n_jobs = d["inquiry_id"].nunique()
    for cause, label in EXTRA_CAUSES.items():
        per_job = []
        for _job, g in d.groupby("inquiry_id"):
            extra = g.loc[g["cause"] == cause, "total"].sum()
            rest = g.loc[~g["cause"].isin(list(EXTRA_CAUSES)), "total"].sum()
            if extra > 0 and rest > 0 and extra / rest < 1:
                per_job.append((extra / rest, extra))
        if len(per_job) < min_jobs:
            continue
        pct = pd.Series([x for x, _ in per_job])
        rows.append({"cause": cause, "label": label, "jobs": len(per_job), "of_jobs": n_jobs,
                     "pct_median": round(float(pct.median()), 4), "pct_p25": round(float(pct.quantile(0.25)), 4),
                     "pct_p75": round(float(pct.quantile(0.75)), 4),
                     "aed_median": round(float(median(a for _, a in per_job)), 0)})
    return pd.DataFrame(rows)


def is_equipment(desc, kind: str | None = None) -> bool:
    return (kind or kind_of(desc)) in EQUIPMENT_KINDS or bool(EQUIPMENT_RX.search(str(desc or "")))


@dataclass
class SkidDraft:
    inquiry_id: str
    lines: list
    material: float
    costs: list                     # (category, rate, amount, source, basis 'x material' | 'per kg')
    final_total: float
    flags: list = field(default_factory=list)
    kg: float = 0.0
    excluded: list = field(default_factory=list)    # need lines left out: client-supplied equipment
    options: list = field(default_factory=list)     # (label, amount | None, note, share of total | None): not in total
    stock_allowance: float = 0.0


def make_skid_draft(inquiry_id: str, need: list[dict], lib: pd.DataFrame, jobs: pd.DataFrame, pkg: str | None = None,
                    exclude_job: str | None = None, client_equipment: bool = False, stock_allowance: float = 0.0,
                    extras: pd.DataFrame | None = None, units: float = 1.0) -> SkidDraft:
    """need: dicts with description, qty, uom, material, weight_kg (steel lines; else None).
    client_equipment: list pumps, instruments and other equipment as client-supplied, not priced (RFQ readings;
    an estimator's take-off holds only what we supply). stock_allowance: added to the steel weights (net weights
    from drawings; 0 for an estimator's take-off, which already holds stock lengths).
    extras: load_offer_extras(): offer-only lines shown as options beside the total."""
    excluded = []
    if client_equipment:
        excluded = [n for n in need if is_equipment(n.get("description"))]
        need = [n for n in need if not is_equipment(n.get("description"))]
    if stock_allowance:
        need = [dict(n, weight_kg=round(n["weight_kg"] * (1 + stock_allowance), 3)) if n.get("weight_kg") else n
                for n in need]
    lines: list[PricedLine] = [price_one(n.get("description"), n.get("qty") or 0, n.get("uom"), lib,
                                         material=n.get("material"), weight_kg=n.get("weight_kg"), exclude=exclude_job)
                               for n in need]
    material = round(sum(pl.amount or 0 for pl in lines), 2)
    pool = jobs[jobs["job"] != exclude_job] if exclude_job else jobs
    flags = [f"line {i + 1} {pl.description[:50]}: {f}" for i, pl in enumerate(lines) for f in pl.flags]
    unpriced = sum(pl.unit_price is None for pl in lines)
    if unpriced:
        flags.insert(0, f"{unpriced} of {len(lines)} lines not priced: material total is incomplete")
    costs = []
    kg = round(sum(pl.weight_kg for pl in lines if pl.weight_kg and pl.amount), 2)
    weighed = sum(pl.amount for pl in lines if pl.weight_kg and pl.amount)
    query = " ".join(str(n.get("description") or "") for n in need)
    by_kg = material > 0 and kg > 0 and weighed / material > WEIGHED_SHARE
    if by_kg:   # mostly steel: labour, painting ... follow the weight, not the material price (SS vs CS)
        pool = pool[(pool["weighed_share"] > WEIGHED_SHARE) & (pool["kg"] > 0)]
    if material > 0 and len(pool):
        sim = pd.Series(text_similarity(query, list(pool["text"])), index=pool.index)
        score = sim
        w = SIZE_WEIGHT.get(pkg or "", 0.0)
        base = kg if by_kg else material
        if w and base > 0:
            # complete packages run from AED 1k to 1.5 M; the add-on share falls as the job grows, so the
            # neighbours must also be of a like size (log of kg or of material)
            size = pool["kg"] if by_kg else pool["material"]
            score = sim - w * (size.clip(lower=1e-9).map(math.log) - math.log(base)).abs()
        near = pool.assign(sim=sim.round(3), score=score).nlargest(K_JOBS, "score")
        names = ", ".join(f"{r.job} ({r.pkg[3:]})" for r in near.itertuples())
        typical = float(median(near["material"]))
        if typical > 0 and not 1 / SCALE_WARN <= material / typical <= SCALE_WARN:
            # RFQ back-test (154 jobs): an RFQ list is usually partial (valves, instruments, nozzles) or a
            # drawing's line list, not the take-off the estimator priced; the draft is then far off
            flags.insert(0, f"material AED {material:,.0f} is {material / typical:.1f}x the similar past jobs' "
                            f"(median {typical:,.0f}): the item list may be partial or misread; check it against "
                            "the scope before using this total")
        if near["sim"].max() < 0.3:
            flags.append("no past job with a similar item list: add-on costs are rough")
        prefix, base, basis = ("k:", kg, "per kg") if by_kg else ("r:", material, "x material")
        for col in [c for c in near.columns if c.startswith(prefix)]:
            v = float(median(near[col].fillna(0)))
            if v > 0:
                costs.append((col[2:], round(v, 4), round(base * v, 2),
                              f"median {'AED/kg' if by_kg else 'ratio to material'} of the {len(near)} past jobs "
                              f"with the most similar item list ({names})", basis))
        addon = (kg * float(median(near["addon_per_kg"])) if by_kg
                 else material * (float(median(near["ratio_total"])) - 1))
        built = sum(c[2] for c in costs)
        if built > 0 and addon > 0 and abs(built / addon - 1) > 0.02:   # medians per category do not add up
            f = addon / built
            costs = [(c, round(r * f, 4), round(a * f, 2), s + f"; scaled x{f:.2f} to their median add-on", b)
                     for c, r, a, s, b in costs]
    else:
        flags.append("no material total or no past jobs: only the item prices are given")
    total = round(material + sum(c[2] for c in costs), 2)
    if total > 0 and costs:
        mat_share = material / total
        margin = sum(c[2] for c in costs if c[0] in ("margin", "contingency"))
        if not MATERIAL_SHARE[0] <= mat_share <= MATERIAL_SHARE[1]:
            flags.append(f"material is {mat_share:.0%} of the draft total (past jobs mostly "
                         f"{MATERIAL_SHARE[0]:.0%}-{MATERIAL_SHARE[1]:.0%}): check the item list and the add-on costs")
        if margin and not MARGIN_SHARE[0] <= margin / total <= MARGIN_SHARE[1]:
            flags.append(f"margin is {margin / total:.0%} of the draft total (past jobs mostly "
                         f"{MARGIN_SHARE[0]:.0%}-{MARGIN_SHARE[1]:.0%})")
    if excluded:
        flags.append(f"{len(excluded)} equipment line(s) listed as client-supplied and not priced "
                     "(most skid offers exclude pumps and instruments): confirm with the RFQ")
    options = []
    if extras is not None and len(extras) and total > 0:
        have = {c[0] for c in costs}
        for e in extras.itertuples():
            if (e.cause == "painting / coating" and "painting" in have) or \
                    (e.cause == "transport / packing" and "transport" in have):
                continue                    # the draft already prices it as an add-on cost
            seen = (f"priced in the offer only (no costing tab) in {e.jobs} of {e.of_jobs} past offers, median AED "
                    f"{e.aed_median:,.0f}")
            if e.cause in ESTIMATOR_RATES:            # the estimator's rate per unit, x the number of units
                for label, rate, rng in ESTIMATOR_RATES[e.cause]:
                    options.append((label, round(rate * units, 0) if rate else None,
                                    f"estimator's rate: {rng}" + (f"; x {units:g} unit(s)" if rate else "")
                                    + f". {seen}. Include only if the RFQ asks for it", None))
                continue
            options.append((e.label, round(total * e.pct_median, 0),
                            f"{seen}; median {e.pct_median:.1%} of the rest of the offer (middle half "
                            f"{e.pct_p25:.1%}-{e.pct_p75:.1%}). Include only if the RFQ asks for it; no estimator rate",
                            e.pct_median))
    return SkidDraft(inquiry_id, lines, material, costs, total, flags, kg, excluded, options, stock_allowance)
