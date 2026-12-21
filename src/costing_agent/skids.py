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

from .enclosure import text_similarity
from .item_rates import PricedLine, kind_of, per_set_weight, price_one

WEIGHED_SHARE = 0.7   # back-test sweep: 0.5 32.6 %, 0.7 32.0 %, 0.85 37.5 %, 0.95 39.0 % (all P2-P5)
SCALE_WARN = 3      # material outside 1/3x .. 3x of the similar past jobs -> flag
MISREAD_TOTAL = 1e9   # no UEM job comes near AED 1 bn: such a total is a misread sheet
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
            if boq <= 0 or not 1.05 <= r.final_total / boq <= 8:      # BOQ is not the material, or misread
                continue
            c = c[c["amount"] > 0].assign(category=c["category"].astype(object).fillna("other"))
            ratio = (c[c["category"] != "material"].groupby("category")["amount"].sum() / boq).to_dict()
            if boq_services > 0:
                ratio["services_in_boq"] = boq_services / boq
            per_kg = {k: v * boq / kg for k, v in ratio.items()} if kg > 0 else {}
            rows.append({"job": r.inquiry_id, "pkg": bdir.parent.name, "customer": r.customer,
                         "text": " ".join(b["description"].dropna().astype(str)),
                         "material": round(boq, 2), "final_total": r.final_total,
                         "ratio_total": round(r.final_total / boq, 4),
                         "kg": round(kg, 2), "weighed_share": round(weighed / boq, 3),
                         "addon_per_kg": round((r.final_total - boq) / kg, 4) if kg > 0 else None,
                         **{f"k:{k}": round(v, 4) for k, v in per_kg.items()},
                         "offer_total": getattr(r, "offer_total", None),
                         **{f"r:{k}": round(v, 4) for k, v in ratio.items()}})
    return pd.DataFrame(rows)


@dataclass
class SkidDraft:
    inquiry_id: str
    lines: list
    material: float
    costs: list                     # (category, rate, amount, source, basis 'x material' | 'per kg')
    final_total: float
    flags: list = field(default_factory=list)
    kg: float = 0.0


def make_skid_draft(inquiry_id: str, need: list[dict], lib: pd.DataFrame, jobs: pd.DataFrame, pkg: str | None = None,
                    exclude_job: str | None = None) -> SkidDraft:
    """need: dicts with description, qty, uom, material, weight_kg (steel lines; else None)."""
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
        near = pool.assign(sim=sim.round(3)).nlargest(K_JOBS, "sim")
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
    return SkidDraft(inquiry_id, lines, material, costs, total, flags, kg)
