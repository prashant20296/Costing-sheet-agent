"""'Priced BOQ': the customer's item list with our unit rates filled in (seen in P8: 12783).

    Sr.No | Item Description          | Unit | Quantity | Unit Rate in AED | Total in AED
    1.10  | Galvanized Grating ...    | SQM  | 22       | 1150             | =E9*D9

Rows are items, not cost categories, so they become BOQ lines (qty, unit, rate, amount). Accepted only
when qty x rate = amount holds on most rows. Only used when no other layout reads the sheet.
"""
from __future__ import annotations

import re

from .models import BOQLine, Scenario
from .xlsx_reader import Row

ROLES = [
    ("amount", r"^total\b|^amount|total\s*(price|amount|in\b)"),
    ("unit_price", r"unit\s*(price|rate)|^rate\b"),
    ("qty", r"^qty\.?$|^quantity|^qty\b"),
    ("uom", r"^unit\.?$|^uom$|^u\.?o\.?m"),
    ("description", r"description|^items?$|^particulars"),
    ("item_no", r"^(sr|sl|s)\.?\s*no|^item\s*no|^#$"),
]


def _roles(row: Row) -> dict[str, int]:
    out: dict[str, int] = {}
    for col, c in sorted(row.items()):
        if not c.is_text:
            continue
        t = re.sub(r"\s+", " ", c.text.lower()).strip()
        for role, pat in ROLES:
            if role not in out and re.search(pat, t):
                out[role] = col
                break
    return out


def parse_priced_boq_sheet(sheet: str, rows: list[Row]) -> Scenario:
    sc = Scenario(sheet=sheet, layout="priced_boq")
    for i, row in enumerate(rows[:40]):
        r = _roles(row)
        if {"description", "qty", "unit_price", "amount"} <= set(r):
            break
    else:
        return Scenario(sheet=sheet)
    num = lambda row, k: float(row[r[k]].value) if r.get(k) in row and row[r[k]].is_num else None
    txt = lambda row, k: row[r[k]].text if r.get(k) in row and row[r[k]].is_text else None
    good = 0
    for row in rows[i + 1:]:
        desc, q, p, a = txt(row, "description"), num(row, "qty"), num(row, "unit_price"), num(row, "amount")
        if desc and re.match(r"(grand\s*)?(sub\s*-?\s*)?total\b", desc, re.I):
            if a is not None:
                sc.totals["final_total"] = a
            continue
        if not desc or a is None:
            continue
        item = row.get(r.get("item_no"))
        sc.boq.append(BOQLine(sheet=sheet, row=next(iter(row.values())).row, description=desc,
                              item_no=(f"{item.value:g}" if item is not None and item.is_num else
                                       (item.text if item is not None else None)),
                              qty=q, uom=txt(row, "uom"), unit_price=p, amount=a))
        if q and p and abs(q * p - a) <= 0.01 * max(abs(a), 1):
            good += 1
    if len(sc.boq) < 2 or good < 0.7 * len(sc.boq):
        return Scenario(sheet=sheet)
    sc.totals.setdefault("final_total", sum(b.amount for b in sc.boq))
    kg = [b.qty for b in sc.boq if (b.uom or "").strip().lower() in ("kg", "kgs")]
    sc.total_weight_kg = sum(kg) if kg else None
    return sc
