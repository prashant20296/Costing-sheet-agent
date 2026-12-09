"""Packages 2-5 (process skids, fire skids, headers/spools, complete packages): item list -> draft costing.

  1. every need line priced from the past BOQ-line library (item_rates.price_one)
  2. material total = sum of the lines
  3. every other cost category (fabrication, NDT, painting, FAT, transport ...) and the margin as a ratio
     to the material total: median of the k past jobs (packages 2-5) whose item list reads most alike.
     The total is 3-5x the BOQ material, so this choice weighs most.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

from .enclosure import text_similarity
from .item_rates import PricedLine, price_one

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
            boq_f = next(iter((bdir / r.inquiry_id).glob("*_boq_lines.csv")), None)
            cl_f = next(iter((bdir / r.inquiry_id).glob("*_cost_lines.csv")), None)
            if boq_f is None or cl_f is None:
                continue
            b, c = pd.read_csv(boq_f), pd.read_csv(cl_f)
            b, c = b[b["sheet"] == r.best_tab], c[c["sheet"] == r.best_tab]
            boq = b["amount"].clip(lower=0).sum()
            if boq <= 0 or not 1.05 <= r.final_total / boq <= 8:      # BOQ is not the material, or misread
                continue
            c = c[c["amount"] > 0].assign(category=c["category"].astype(object).fillna("other"))
            ratio = (c[c["category"] != "material"].groupby("category")["amount"].sum() / boq).to_dict()
            rows.append({"job": r.inquiry_id, "pkg": bdir.parent.name, "customer": r.customer,
                         "text": " ".join(b["description"].dropna().astype(str)),
                         "material": round(boq, 2), "final_total": r.final_total,
                         "ratio_total": round(r.final_total / boq, 4),
                         "offer_total": getattr(r, "offer_total", None),
                         **{f"r:{k}": round(v, 4) for k, v in ratio.items()}})
    return pd.DataFrame(rows)


@dataclass
class SkidDraft:
    inquiry_id: str
    lines: list
    material: float
    costs: list                     # (category, ratio, amount, source)
    final_total: float
    flags: list = field(default_factory=list)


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
    if material > 0 and len(pool):
        query = " ".join(str(n.get("description") or "") for n in need)
        sim = pd.Series(text_similarity(query, list(pool["text"])), index=pool.index)
        near = pool.assign(sim=sim.round(3)).nlargest(K_JOBS, "sim")
        names = ", ".join(f"{r.job} ({r.pkg[3:]})" for r in near.itertuples())
        if near["sim"].max() < 0.3:
            flags.append("no past job with a similar item list: add-on costs are rough")
        for col in [c for c in near.columns if c.startswith("r:")]:
            v = float(median(near[col].fillna(0)))
            if v > 0:
                costs.append((col[2:], round(v, 4), round(material * v, 2),
                              f"median ratio to material of the {len(near)} past jobs with the most similar "
                              f"item list ({names})"))
        target = material * float(median(near["ratio_total"]))
        built = material + sum(c[2] for c in costs)
        if built > 0 and abs(built / target - 1) > 0.02:   # category medians do not add up to the median total
            f = (target - material) / (built - material) if built > material else 1.0
            costs = [(c, round(r * f, 4), round(a * f, 2), s + f"; scaled x{f:.2f} to their median total/material")
                     for c, r, a, s in costs]
    else:
        flags.append("no material total or no past jobs: only the item prices are given")
    total = round(material + sum(c[2] for c in costs), 2)
    return SkidDraft(inquiry_id, lines, material, costs, total, flags)
