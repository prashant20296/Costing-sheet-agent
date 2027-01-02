"""Package 9 (GRP and sunshades): GRP parts priced from the moulder, steel items as package 1.

How P9 costing sheets are built (seen in 6 jobs): the GRP part is bought from a GRP moulder per piece
('FRP Industries 95/pc'), plus bought-out items, our steel mounting, labour and margin. So:
  GRP items   moulder price = AED per m2 of box area of the nearest past tabs (by size) x this box's area
              selling price = moulder price x markup of the past tabs with the closest wording
                              ('only GRP portion' ~1.6x; with steel mounting 2-7x)
  steel items (racks, shelters, houses, frames without GRP words): enclosure.py (package 1 tabs)
  GRP items larger than any past tab: selling price per piece of the past offer lines nearest in size and scope
              (GRP only / with mounting / plain), scaled by area^0.8 (back-test 2 Jan: 33 % on items > 1.6 m2,
              which were left unpriced before; on small items the tab method stays, 33 % vs 38 %)
  services    (PMI, NDT, documents, packing, calculations): not priced, flagged
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

from .rules import escalation
from .enclosure import box_area_m2, item_from_text as enc_item, parse_dims, parse_qty, price_item, text_similarity

K, W_TEXT = 3, 2.0
MARKUP_BY = "size"   # past tabs giving the markup: nearest by size (back-test: size 39.4 %, wording 39.5 %, all 58.7 %)
SERVICE = re.compile(r"\bpmi\b|\bndt\b|documentation|packing|calculation|certificat|inspection|\bdpt\b", re.I)
GRP = re.compile(r"\bgrp\b|\bfrp\b|fib(re|er)\s*glass|sunshade|sun\s*shade", re.I)
GRP_WORD = re.compile(r"\bgrp\b|\bfrp\b|fib(re|er)\s*glass", re.I)
STAINLESS = re.compile(r"ss\s*316|ss\s*304|stainless", re.I)
# not GRP-priced references: stainless enclosures 'with SS316 sunshade', racks and shelters with a GRP canopy,
# electrical shelters 'with modules'
NOT_GRP_REF = re.compile(r"ss\s*316|ss\s*304|stainless|\brack\b|shelter|\bshed\b|\bmodules?\b", re.I)
# scope of a GRP line, for the offer-line fallback: the same size sells at 124 AED (GRP portion only) and 550 AED
# (with mounting accessories)
ONLY_GRP = re.compile(r"only\s*(the\s*)?grp|grp\s*portion\s*only|only\s*frp|supply\s*of\s*material\s*of", re.I)
MOUNT = re.compile(r"mounting|support|bracket|\bstand|\bleg\b|self[\s-]*standing|canopy|cabinet|enclosure|house", re.I)
K_OFFER, OFFER_EXP, SCOPE_PENALTY = 5, 0.8, 2.0


STEEL = re.compile(r"\brack|\bframe|\bstand\b|shelter|\bshed\b|\bhouse\b|structure|canopy\s*assembly", re.I)


def kind_of(text) -> str:
    """In P9 a sized line is GRP unless it names a steel product and no GRP ('For LT_400W x 300D x 100H mm'
    is a GRP sunshade; 'rack with canopy' is steel; 'GRP analyser house' is GRP)."""
    t = str(text or "")
    if SERVICE.search(t) and not parse_dims(t):
        return "service"
    if GRP.search(t):
        # a steel product with a sunshade is steel; GRP/FRP named keeps it GRP ('shelter wall GRP 4mm')
        return "steel" if STEEL.search(t) and not GRP_WORD.search(t) else "grp"
    return "steel" if STEEL.search(t) else "grp"


def load_grp_tabs(batch_dir: Path) -> pd.DataFrame:
    """Past tabs with a moulder line: size, moulder price per piece, selling price per piece."""
    rows = []
    for f in sorted(Path(batch_dir).glob("*/*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for s in (d.get("costing") or {}).get("scenarios", []):
            sup = [ln for ln in s.get("lines", []) if re.search(r"\bfrp\b|\bgrp\b", str(ln.get("label") or ""), re.I)
                   and (ln.get("rate") or 0) > 0 and (ln.get("amount") or 0) > 0]
            total = (s.get("totals") or {}).get("final_total") or 0
            dims = parse_dims(s.get("title"))
            if not sup or not dims or total <= 0 or kind_of(s.get("title")) != "grp":
                continue      # a steel shed with a GRP roof is not a GRP reference
            ln = sup[0]
            pieces = ln["amount"] / ln["rate"]
            area = box_area_m2(dims)
            if not area or pieces <= 0:
                continue
            esc = escalation(f.parent.name)                    # past price -> today's money (rules.py)
            sell = total / pieces * esc
            ln = {**ln, "rate": ln["rate"] * esc}
            rows.append({"job": f.parent.name, "sheet": s.get("sheet"), "text": s.get("title") or "",
                         "area_m2": area, "moulder_unit": ln["rate"], "moulder_m2": ln["rate"] / area,
                         "sell_unit": round(sell, 2), "markup": round(sell / ln["rate"], 3)})
    return pd.DataFrame(rows)


def scope_of(text) -> str:
    t = str(text or "")
    return "only" if ONLY_GRP.search(t) else "mount" if MOUNT.search(t) else "plain"


def load_grp_offers(batch_dirs) -> pd.DataFrame:
    """Past offer lines of sized GRP items: selling price per piece in today's money, box area and scope.
    Package 9 offers, plus package 1 lines that name GRP/FRP (stainless sunshades and enclosures are left out)."""
    rows = []
    for bdir in batch_dirs:
        bdir = Path(bdir)
        p9 = bdir.parent.name == "pkg9"
        for f in sorted(bdir.glob("*/*.json")):
            try:
                offer = json.loads(f.read_text(encoding="utf-8")).get("offer") or {}
            except (OSError, ValueError):
                continue
            for ln in offer.get("items") or []:
                t = (ln.get("description") or "").strip()
                rate = ln.get("rate") if (ln.get("rate") or 0) > 1 else (
                    ln["total"] / ln["qty"] if ln.get("total") and ln.get("qty") else None)
                if not t or not rate or rate < 10 or kind_of(t) != "grp":
                    continue
                if not (GRP_WORD.search(t) or p9) or NOT_GRP_REF.search(t):
                    continue
                dims = parse_dims(t)
                area = box_area_m2(dims) if dims else None
                if not area:
                    continue
                rows.append({"job": f.parent.name, "text": t, "area_m2": area, "scope": scope_of(t),
                             "sell_unit": round(rate * escalation(f.parent.name), 2)})
    return pd.DataFrame(rows, columns=["job", "text", "area_m2", "scope", "sell_unit"])


def price_from_offers(it: "P9Item", offers: pd.DataFrame, exclude: str | None = None) -> bool:
    """Selling price per piece from the past offer lines nearest in size, same scope preferred."""
    pool = offers[offers["job"] != exclude] if exclude and len(offers) else offers
    if pool is None or len(pool) < K_OFFER or not it.area_m2:
        return False
    scope = scope_of(it.label)
    d = (pool["area_m2"].map(math.log) - math.log(it.area_m2)).abs() + SCOPE_PENALTY * (pool["scope"] != scope)
    if it.area_m2 > 2 * pool["area_m2"].max():
        it.flags.append(f"{it.area_m2:.1f} m2 is far larger than any past GRP tab or offer line "
                        f"({pool['area_m2'].max():.1f} m2): not priced, get the moulder's quote")
        return True          # handled: no number (back-test: the 69 m2 analyser house came out 92 % low)
    near = pool.assign(d=d).nsmallest(K_OFFER, "d")
    unit = float(median(near["sell_unit"] / near["area_m2"] ** OFFER_EXP)) * it.area_m2 ** OFFER_EXP
    it.unit_price = round(unit, 2)
    it.refs = [f"{r.job} offer line {r.area_m2:.1f} m2 ({r.scope}): {r.sell_unit:,.0f}/pc" for r in near.itertuples()]
    it.costs = [("grp_item_from_past_offers", "per_unit", it.qty, it.unit_price, round(it.unit_price * it.qty, 2),
                 f"median selling price of the {len(near)} past offer lines nearest in size and scope, "
                 f"scaled by area^{OFFER_EXP}")]
    it.flags.append(f"{it.area_m2:.1f} m2 is larger than any past GRP costing tab: priced from past offer lines "
                    f"({near['area_m2'].min():.1f}-{near['area_m2'].max():.1f} m2, back-test ~33 % off); "
                    "get the moulder's quote")
    return True


@dataclass
class P9Item:
    label: str
    qty: float
    kind: str
    dims: tuple | None = None
    area_m2: float | None = None
    moulder_unit: float | None = None
    markup: float | None = None
    unit_price: float | None = None
    refs: list = field(default_factory=list)
    costs: list = field(default_factory=list)     # (category, basis, base, rate, amount, source)
    flags: list = field(default_factory=list)


def price_grp(it: P9Item, grp: pd.DataFrame, exclude: str | None = None,
              offers: pd.DataFrame | None = None) -> P9Item:
    pool = grp[grp["job"] != exclude] if exclude else grp
    if not it.area_m2 or pool.empty:
        if it.area_m2 and offers is not None and price_from_offers(it, offers, exclude):
            return it
        it.flags.append("no size or no past GRP tab: estimator to price (moulder quote)")
        return it
    if it.area_m2 > 2 * pool["area_m2"].max():
        if offers is not None and price_from_offers(it, offers, exclude):
            return it
        # back-test: GRP items beyond the past sizes came out a median 110 % off; no number is better
        it.flags.append(f"{it.area_m2:.1f} m2 is far larger than any past GRP tab ({pool['area_m2'].max():.1f} m2): "
                        "not priced, get the moulder's quote")
        return it
    by_size = pool.assign(d=(pool["area_m2"].map(math.log) - math.log(it.area_m2)).abs()).nsmallest(K, "d")
    it.moulder_unit = round(float(median(by_size["moulder_m2"])) * it.area_m2, 2)
    sim = pd.Series(text_similarity(it.label, list(pool["text"])), index=pool.index)
    by_words = pool.assign(d=W_TEXT * (1 - sim) + (pool["area_m2"].map(math.log) - math.log(it.area_m2)).abs()
                           ).nsmallest(K, "d")
    it.markup = round(float(median((by_words if MARKUP_BY == "words" else by_size if MARKUP_BY == "size"
                                    else pool)["markup"])), 3)
    if re.search(r"only\s*(the\s*)?grp|grp\s*portion\s*only|only\s*frp", it.label, re.I):
        low = pool[pool["markup"] < 2]
        if len(low):
            it.markup = round(float(median(low["markup"])), 3)
            it.flags.append("'GRP portion only': markup of past GRP-only tabs used")
    it.unit_price = round(it.moulder_unit * it.markup, 2)
    it.refs = [f"{r.job}/{r.sheet} (moulder {r.moulder_m2:.0f}/m2)" for r in by_size.itertuples()] + \
              [f"{r.job}/{r.sheet} (markup x{r.markup:.2f})" for r in by_words.itertuples()]
    base = it.moulder_unit * it.qty
    it.costs = [("grp_moulder", "per_unit", it.qty, it.moulder_unit, round(base, 2),
                 f"median moulder AED/m2 of nearest past tabs x {it.area_m2:.2f} m2: get the moulder's quote"),
                ("mounting_labour_overheads_margin", "x moulder", round(base, 2), round(it.markup - 1, 3),
                 round(base * (it.markup - 1), 2),
                 "rest of the selling price of the past tabs with the closest wording (steel mounting, "
                 "bought-out, labour, margin)")]
    if by_words["markup"].max() > 2 * by_words["markup"].min():
        it.flags.append(f"past markups differ {by_words['markup'].min():.1f}-{by_words['markup'].max():.1f}x: "
                        "check mounting scope")
    it.flags.append("GRP price is the moulder's: confirm with a quote")
    return it


def price_steel(it: P9Item, tabs: pd.DataFrame, exclude: str | None = None) -> P9Item:
    e = enc_item(it.label, qty=it.qty)
    if e is None:
        it.flags.append("no size: estimator to price")
        return it
    price_item(e, tabs, exclude)
    it.unit_price, it.refs = e.unit_price, e.refs
    it.costs = list(e.costs)
    it.flags += e.flags + ["steel item priced with the package 1 (enclosure) model"]
    return it


@dataclass
class P9Draft:
    inquiry_id: str
    items: list
    final_total: float
    flags: list


def make_p9_draft(inquiry_id: str, lines: list[tuple[str, float | None]], grp: pd.DataFrame,
                  p1_tabs: pd.DataFrame, exclude_job: str | None = None,
                  offers: pd.DataFrame | None = None) -> P9Draft:
    """offers: load_grp_offers(), for GRP items larger than any past tab (None: those are left unpriced)."""
    items = []
    for text, qty in lines:
        dims = parse_dims(text)
        it = P9Item(label=str(text), qty=qty or parse_qty(text) or 1.0, kind=kind_of(text), dims=dims,
                    area_m2=box_area_m2(dims) if dims else None)
        if it.kind == "grp" and STAINLESS.search(it.label) and not GRP_WORD.search(it.label):
            # back-test: priced as GRP -50 %, with the package 1 model +134 %: neither fits, the estimator prices it
            it.flags.append("stainless sunshade priced from GRP references: price the sheet metal")
        if it.kind == "service":
            it.flags.append("service line: estimator to price")
        elif it.kind == "grp":
            price_grp(it, grp, exclude_job, offers)
        else:
            price_steel(it, p1_tabs, exclude_job)
        items.append(it)
    total = sum((it.unit_price or 0) * it.qty for it in items)
    flags = [f"{it.label[:60]}: {f}" for it in items for f in it.flags]
    return P9Draft(inquiry_id, items, round(total, 2), flags)
