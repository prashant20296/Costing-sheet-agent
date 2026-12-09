"""Package 6 (trading: CuNi pipes and fittings from principals): principal's quote -> our quoted price.

A P6 costing sheet takes the principal's price per item (mostly EUR), lands it (freight, duty) and adds a
markup; few sheets write the landing factor and markup separately, so the draft uses the overall uplift of
past trading tabs:
    our price (AED) = principal price x FX to AED x uplift
    uplift          = median over past jobs with the same principal currency of
                      (quoted price in AED / principal price) / FX used here
The FX rates below are defaults for the estimator to set to the day's rate (cells in the draft workbook).
Without the principal's quote there is no reliable price: past price lists mix EUR / USD / AED and
per-metre / per-length units (back-test of pricing from past quoted lines: 65-83 % off), so lines without
a principal price are left for the estimator.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

FX_TO_AED = {"AED": 1.0, "USD": 3.6725, "EUR": 4.0, "GBP": 4.65}     # USD is pegged; EUR/GBP: set today's rate


def load_uplifts(batch_dir: Path) -> pd.DataFrame:
    """Per past trading job: principal currency, quoted currency, uplift over principal price x FX."""
    rows = []
    for f in sorted(Path(batch_dir).glob("*/*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        vals: dict[str, list] = {}
        quoted_cur = None
        for s in (d.get("costing") or {}).get("scenarios", []):
            for b in s.get("boq", []):
                sup, q, cur = b.get("supplier_unit_cost"), b.get("unit_price"), b.get("currency")
                qcur = b.get("quoted_currency") or cur      # no quoted currency: quoted in the principal's
                if not (sup and q and cur in FX_TO_AED and qcur in FX_TO_AED) or sup <= 0:
                    continue
                uplift = q * FX_TO_AED[qcur] / (sup * FX_TO_AED[cur])
                if 0.8 <= uplift <= 4:          # outside: a unit or currency mix-up, not a markup
                    vals.setdefault(cur, []).append(uplift)
                    quoted_cur = qcur
        for cur, v in vals.items():
            rows.append({"job": f.parent.name, "currency": cur, "quoted_currency": quoted_cur, "lines": len(v),
                         "uplift": round(float(median(v)), 4)})
    return pd.DataFrame(rows)


@dataclass
class TradeLine:
    description: str
    qty: float
    uom: str | None
    principal_price: float | None
    currency: str
    uplift: float | None = None
    unit_price_aed: float | None = None
    flags: list = field(default_factory=list)


@dataclass
class TradeDraft:
    inquiry_id: str
    lines: list
    quote_currency: str
    fx: dict
    total_aed: float
    flags: list


def make_trade_draft(inquiry_id: str, lines: list[dict], uplifts: pd.DataFrame, quote_currency: str = "AED",
                     fx: dict | None = None, exclude_job: str | None = None) -> TradeDraft:
    fx = {**FX_TO_AED, **(fx or {})}
    pool = uplifts[uplifts["job"] != exclude_job] if exclude_job else uplifts
    out, flags = [], []
    for n in lines:
        cur = str(n.get("currency") or "EUR").upper()
        tl = TradeLine(str(n.get("description") or ""), float(n.get("qty") or 0), n.get("uom"),
                       n.get("principal_price"), cur)
        same = pool[pool["currency"] == cur]
        if same.empty:
            same = pool
            tl.flags.append(f"no past trading job in {cur}: uplift of all past jobs used")
        if tl.principal_price is None:
            tl.flags.append("no principal price: ask the principal for a quote")
        elif cur not in fx:
            tl.flags.append(f"no FX rate for {cur}: give one")
        elif len(same):
            tl.uplift = round(float(median(same["uplift"])), 4)
            tl.unit_price_aed = round(tl.principal_price * fx[cur] * tl.uplift, 4)
        out.append(tl)
    if any(l.currency in ("EUR", "GBP") for l in out):
        flags.append("EUR/GBP rates are defaults (EUR 4.00, GBP 4.65 AED): set the day's rate in the workbook")
    if len(pool):
        flags.append(f"uplift = median of {len(pool)} past trading jobs ({', '.join(sorted(set(pool['job'])))}); "
                     "it includes landing and markup")
    flags += [f"{l.description[:60]}: {f}" for l in out for f in l.flags]
    total = round(sum((l.unit_price_aed or 0) * l.qty for l in out), 2)
    return TradeDraft(inquiry_id, out, quote_currency.upper(), fx, total, flags)
