"""'Trading' sheets (package 6: CuNi pipes, fittings, principals): supplier price -> landed -> quoted.

    Description | Qty | EURO/mtr/pc | EURO total | LANDED(USD) | LANDED AMOUNT | QUOTED($) | AMT.($)
    pipe 30x2.5 | 18009 | 39.97     | =C*D       | =D*1.15     | =C*F          | =F*1.12   | =H*C

Each item keeps the supplier unit cost (and its currency), the landed unit cost and the quoted unit price;
the sheet keeps the median landing factor (landed / supplier, includes freight, duty and exchange rate)
and the median markup (quoted / landed). Column meaning comes from header words; when a stage has no
header word the formula chain decides (a later '=X*k' of a unit price is the next stage).
Accepted only when qty x quoted price = quoted amount on most rows.
"""
from __future__ import annotations

import re
from statistics import median

from .models import BOQLine, Scenario
from .xlsx_reader import Row

DESC = re.compile(r"desc|discription|^items?$|short\s*text|material", re.I)
QTY = re.compile(r"qty|quantit", re.I)
UNIT = re.compile(r"^(unit|uom|measure)\b", re.I)
PRICE = re.compile(r"euro|\beur\b|€|usd|\$|\baed\b|gbp|\buc\b|uc\s*\(|unit\s*(cost|price)|cost|price|landed|quot|"
                   r"amount|\bamt\b|amt\.|total|/\s*mtr|per\s*pc|/pc", re.I)
AMOUNT = re.compile(r"amount|\bamt\b|amt\.|total|\btc\b|t\.?p\.?$|subtotal", re.I)


def _stage(text: str) -> str:
    t = text.lower()
    if "landed" in t:
        return "landed"
    if re.search(r"quot|offer|sell", t):
        return "quoted"
    return "supplier"


def _currency(text: str) -> str | None:
    t = text.lower()
    for ccy, pat in (("EUR", r"euro|\beur\b|€"), ("USD", r"usd|\$"), ("GBP", r"gbp|£"), ("AED", r"\baed\b")):
        if re.search(pat, t):
            return ccy
    return None


def _header(rows: list[Row]):
    for i, row in enumerate(rows[:15]):
        texts = {c.col: c.text for c in row.values() if c.is_text}
        desc = next((c for c, t in sorted(texts.items()) if DESC.search(t) and not QTY.search(t)), None)
        qty = next((c for c, t in sorted(texts.items()) if QTY.search(t)), None)
        prices = {c: t for c, t in texts.items() if PRICE.search(t) and c not in (desc, qty) and not QTY.search(t)}
        if desc and qty and len(prices) >= 2:
            unit = next((c for c, t in texts.items() if UNIT.match(t.strip()) and c not in prices), None)
            return i, desc, qty, unit, prices
    return None


def parse_trading_sheet(sheet: str, rows: list[Row]) -> Scenario:
    sc = Scenario(sheet=sheet, layout="trading")
    h = _header(rows)
    if not h:
        return Scenario(sheet=sheet)
    i, desc_col, qty_col, unit_col, prices = h
    unit_cols = sorted(c for c, t in prices.items() if not AMOUNT.search(t))
    amount_cols = sorted(c for c, t in prices.items() if AMOUNT.search(t))
    stage = {c: _stage(prices[c]) for c in unit_cols}
    # no header word for 'quoted': the last unit column derived by formula from another is the quote
    if "quoted" not in stage.values() and len(unit_cols) >= 2:
        stage[unit_cols[-1]] = "quoted"
    land_f, mark_f, fx_f, good = [], [], [], 0
    for row in rows[i + 1:]:
        d, q = row.get(desc_col), row.get(qty_col)
        if d is None or not d.is_text or q is None or not q.is_num or q.value <= 0:
            continue
        units = {stage[c]: row[c].value for c in unit_cols if c in row and row[c].is_num and row[c].value > 0}
        if "quoted" not in units:
            continue
        ccy = next((_currency(prices[c]) for c in unit_cols if stage[c] == "supplier" and c in row), None)
        quoted_ccy = next((_currency(prices[c]) for c in unit_cols if stage[c] == "quoted"), None)
        amt = None
        for c in amount_cols:                       # the quoted amount: qty x quoted unit
            if c in row and row[c].is_num and abs(row[c].value - q.value * units["quoted"]) <= 0.01 * max(row[c].value, 1):
                amt, good = row[c].value, good + 1
                break
        line = BOQLine(sheet=sheet, row=d.row, description=d.text, qty=q.value,
                       uom=row[unit_col].text if unit_col and unit_col in row and row[unit_col].is_text else None,
                       unit_price=units["quoted"], amount=amt if amt is not None else q.value * units["quoted"])
        line.supplier_unit_cost, line.landed_unit_cost = units.get("supplier"), units.get("landed")
        line.currency, line.quoted_currency = ccy, quoted_ccy
        sc.boq.append(line)
        if units.get("supplier") and units.get("landed"):
            land_f.append(units["landed"] / units["supplier"])
        landed_ccy = next((_currency(prices[c]) for c in unit_cols if stage[c] == "landed"), None)
        base, base_ccy = (units["landed"], landed_ccy) if units.get("landed") else (units.get("supplier"), ccy)
        if base:   # a markup only means something in one currency; otherwise it includes the exchange rate
            same = base_ccy == quoted_ccy or None in (base_ccy, quoted_ccy)
            (mark_f if same else fx_f).append(units["quoted"] / base)
    if len(sc.boq) < 2 or (amount_cols and good < 0.7 * len(sc.boq)):
        return Scenario(sheet=sheet)
    sc.totals["final_total"] = sum(b.amount for b in sc.boq)
    if land_f:
        sc.totals["landing_factor"] = round(median(land_f), 4)
    if mark_f:
        sc.totals["markup_pct"] = round((median(mark_f) - 1) * 100, 2)
    if fx_f:
        sc.totals["price_factor_incl_fx"] = round(median(fx_f), 4)
    ccys = {b.quoted_currency for b in sc.boq if b.quoted_currency}
    sc.scope["quoted_currency"] = ccys.pop() if len(ccys) == 1 else ("mixed" if ccys else None)
    sc.scope["supplier_currency"] = next((b.currency for b in sc.boq if b.currency), None)
    return sc
