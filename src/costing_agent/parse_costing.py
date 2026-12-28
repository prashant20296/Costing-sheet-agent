"""Parse a costing workbook into the standard schema.

Two families of layout are supported (v1):
  * list layouts: a BOQ table and/or a cost build-up table, read top to bottom
  * matrix layouts: components (structural, grating...) as columns, cost categories as rows
Layout is detected from header text, never from tab names or fixed cell addresses.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from .categories import (
    TOTAL_KINDS, UNIT_TOKEN, basis_from_uom, classify_label, formula_percents,
    label_percent, qty_formula_literals,
)
from .models import BOQLine, Component, CostLine, Option, ParsedCosting, Scenario
from .xlsx_reader import Cell, Row, read_workbook

HEADER_ROLES = [
    ("total_weight", r"total\s*weight"),
    ("unit_weight", r"unit\s*weight"),
    ("total_area", r"total\s*m2"),
    ("unit_area", r"unit\s*m2"),
    ("amount", r"t[r]?otal\s*price|^total$|total\s*amount"),     # 'Trotal Price' (11790 skid tabs)
    ("unit_price", r"unit\s*price"),
    ("total_qty", r"total\s*qty|^t\.\s*qty"),
    ("qty", r"^qty\.?$"),
    ("sets", r"^sets?\.?$"),
    ("nos", r"^nos\.?$"),
    ("uom", r"^uom$|^unit$"),
    ("material", r"^materials?$"),
    ("part", r"^part"),
    ("length", r"^l$|size/length|^length"),
    ("width", r"^w$|^width"),
    ("description", r"^items?$|description"),
    ("item_no", r"^#$|^sl\.?\s*no"),
]


# extended reading (fallback only): newer template names ('MOC', 'Total Qy.')
EXTENDED_ROLES = [("total_qty", r"total\s*qt?y"), ("material", r"^moc$")]
# items-only pass (extended="items"): tank template (P10) 'Qty | Unit | U.Wt. | Wt.(Kg) | Remarks | Unit cost'.
# Only ever adds items to a sheet whose totals the other readings found (they changed priced lists otherwise).
ITEM_ROLES = [("unit_weight", r"^u\.?\s*wt"), ("total_weight", r"^wt\.?\s*\(?\s*kgs?\)?$|^total\s*wt"),
                  ("unit_price", r"^unit\s*cost"), ("amount", r"^total\s*cost$"), ("remarks", r"^remarks?$")]


def map_header(row: Row, extended: bool = False) -> dict[int, str]:
    roles: dict[int, str] = {}
    for col, c in sorted(row.items()):
        if not c.is_text:
            continue
        t = re.sub(r"\s+", " ", c.text.lower()).strip()
        for role, pat in HEADER_ROLES + (EXTENDED_ROLES if extended else []) + (ITEM_ROLES if extended == "items" else []):
            if re.search(pat, t) and role not in roles.values():
                roles[col] = role
                break
    return roles


def is_header(row: Row, extended: bool = False) -> dict[int, str] | None:
    roles = map_header(row, extended)
    texts = [c for c in row.values() if c.is_text]
    if extended:   # only titles within the table's own width count: a side table further right
        edge = max(roles) + 1 if roles else 0      # (a welding 'Size | Joints | Inch Dia' calc) is not noise
        texts = [c for c in texts if c.col <= edge]
    if len(roles) >= 4 and len(roles) / max(len(texts), 1) >= 0.7:
        return roles
    return None


def _num(row: Row, col: int | None) -> float | None:
    c = row.get(col) if col else None
    return float(c.value) if c is not None and c.is_num else None


def _txt(row: Row, col: int | None) -> str | None:
    c = row.get(col) if col else None
    return c.text if c is not None and c.is_text else None


def _inv(roles: dict[int, str]) -> dict[str, int]:
    return {v: k for k, v in roles.items()}


def _label_cell(row: Row) -> Cell | None:
    """Leftmost text cell that is not just a unit token ('Kgs.', 'Lot.')."""
    for col in sorted(row):
        c = row[col]
        if c.is_text and not UNIT_TOKEN.match(c.text) and len(c.text) >= 3:
            return c
    return None


def _row_formulas(row: Row, cols: set[int]) -> list[str]:
    """Formulas in the table's own columns only; scratch cells off to the side are ignored."""
    return [c.formula for col, c in row.items() if c.formula and col in cols]


# --------------------------------------------------------------------- list layouts
_PART_NO = re.compile(r"\d{6,9}(?:[_-]\d{1,2})?")    # 5600004, or a variant like 5600004_2


def _headerless_part(row: Row, inv: dict[str, int]) -> str | None:
    """Part numbers often sit in an unlabelled column just left of the description."""
    d = inv.get("description")
    c = row.get(d - 1) if d else None
    if c is None:
        return None
    s = str(int(c.value)) if c.is_num else c.text
    return s if _PART_NO.fullmatch(s) else None

_PER_KG_ITEM = re.compile(r"\bplate|\bsheet\b|angle|channel|\bshs\b|\brhs\b|beam|\bflat\b|\bupn|\bipe\b|"
                          r"\bhea\b|\bheb\b|\bpfc\b|lifting\s*lug|grating|round\s*bar", re.I)


def _parse_boq_row(sheet: str, row: Row, inv: dict[str, int], extended: bool = False) -> BOQLine | None:
    tw, amt, tq = _num(row, inv.get("total_weight")), _num(row, inv.get("amount")), _num(row, inv.get("total_qty"))
    if tw is None and amt is None and tq is None:
        up, qty = _num(row, inv.get("unit_price")), _num(row, inv.get("qty"))
        if not (extended and "amount" not in inv and up and qty):
            return None
    if extended and amt is None and "amount" not in inv:
        # no amount column (tank template): steel at 'Unit cost' per kg of its weight, other items per piece
        up, qty = _num(row, inv.get("unit_price")), _num(row, inv.get("qty"))
        desc = _txt(row, inv.get("description")) or " ".join(c.text for c in row.values() if c.is_text)
        if up and tw and _PER_KG_ITEM.search(desc) and up <= 60:
            amt = up * tw
        elif up and qty:
            amt = up * qty
    desc_txt = _txt(row, inv.get("description"))
    if extended and desc_txt is None and inv.get("description"):
        # merged header cells: the words sit left of the 'Item description' title, after the item number
        lo, hi = inv.get("item_no", 0), inv.get("material", inv["description"] + 3)
        desc_txt = next((row[c].text for c in sorted(row) if lo < c < hi and row[c].is_text), None)
    first = next(iter(row.values()))
    item_no = _txt(row, inv.get("item_no"))
    if item_no is None and inv.get("item_no") and row.get(inv["item_no"]) is not None and row[inv["item_no"]].is_num:
        item_no = str(int(row[inv["item_no"]].value))
    return BOQLine(
        sheet=sheet, row=first.row, item_no=item_no,
        part_no=(str(int(_num(row, inv["part"]))) if inv.get("part") and _num(row, inv.get("part")) is not None
                 else _txt(row, inv.get("part"))) or _headerless_part(row, inv),
        description=desc_txt, material=_txt(row, inv.get("material")),
        length=_num(row, inv.get("length")), width=_num(row, inv.get("width")),
        nos=_num(row, inv.get("nos")), qty=_num(row, inv.get("qty")), uom=_txt(row, inv.get("uom")),
        sets=_num(row, inv.get("sets")), total_qty=tq,
        unit_weight=_num(row, inv.get("unit_weight")), total_weight_kg=tw,
        unit_area=_num(row, inv.get("unit_area")), total_area_m2=_num(row, inv.get("total_area")),
        unit_price=_num(row, inv.get("unit_price")), amount=amt,
    )


def _is_boq_end(row: Row) -> bool:
    for c in row.values():
        if c.is_text and re.search(r"\btotal\b|materials?\s+cost", c.text.lower()):
            return True
    return False


def parse_list_sheet(sheet: str, rows: list[Row], extended: bool = False) -> Scenario:
    """extended=False is the original reading. extended=True (a fallback when that finds no cost lines)
    also reads a header-less build-up under the BOQ ('Materials Cost | qty | amount'), newer header names
    and BOQ headers with a side table to their right."""
    sc = Scenario(sheet=sheet, layout="cost_list")
    state: tuple[str, dict[int, str]] | None = None  # ('boq'|'cost', roles)
    title_set = False
    boq_subtotal: dict[str, float] = {}
    last_cost_row = 0
    amount_col = None                 # implicit build-up: the column its proven rows keep amounts in
    for row in rows:
        roles = is_header(row, extended)
        if roles:
            kind = "boq" if ({"material", "total_weight"} & set(roles.values())) else "cost"
            state = (kind, roles)
            if kind == "boq":
                sc.layout = "boq_list"
            title_set = True
            continue
        if state is None:
            if not title_set:
                t = _label_cell(row)
                if t:
                    sc.title, title_set = t.text, True
            continue
        kind, roles = state
        inv = _inv(roles)
        if kind == "boq" and not extended:          # original reading
            if _is_boq_end(row):
                boq_subtotal = {
                    "weight": _num(row, inv.get("total_weight")) or 0.0,
                    "amount": _num(row, inv.get("amount")) or 0.0,
                    "area": _num(row, inv.get("total_area")) or 0.0,
                }
                state = None
                continue
            line = _parse_boq_row(sheet, row, inv)
            if line:
                sc.boq.append(line)
            continue
        if kind == "boq":
            implicit = _implicit_cost_roles(row)
            lab = _label_cell(row)
            if implicit and lab is not None and classify_label(lab.text) == "final_total":
                implicit = None                    # the BOQ's own 'Total' row is not the build-up
            if _is_boq_end(row):
                if not boq_subtotal or _num(row, inv.get("amount")):
                    boq_subtotal = {
                        "weight": _num(row, inv.get("total_weight")) or 0.0,
                        "amount": _num(row, inv.get("amount")) or 0.0,
                        "area": _num(row, inv.get("total_area")) or 0.0,
                    }
                if not implicit:
                    state = ("after_boq", roles)   # the build-up may start a few rows further down
                    continue
            elif not any(c.is_text for c in row.values()) and \
                    any((c.formula or "").upper().startswith("=SUM") for c in row.values()):
                boq_subtotal = {    # unlabelled '=SUM(J3:J15)' row: the BOQ subtotal, not an item
                    "weight": _num(row, inv.get("total_weight")) or 0.0,
                    "amount": _num(row, inv.get("amount")) or 0.0,
                    "area": _num(row, inv.get("total_area")) or 0.0,
                }
                continue
            else:
                line = _parse_boq_row(sheet, row, inv, extended=extended == "items")
                if line:
                    sc.boq.append(line)
                    continue
                if not implicit:
                    continue
                if extended == "items" and not sc.boq and (lab is None or classify_label(lab.text) is None
                                   or not any(c.is_num and c.col in roles for c in row.values())):
                    continue      # 'A) Material', 'ID: 750 D x 1200 H' above the items: headings, not the build-up
            state = ("cost_implicit", implicit)   # build-up right under the items, no header row
            inv = _inv(implicit)
            kind = "cost_implicit"
        if kind == "after_boq":
            implicit = _implicit_cost_roles(row)
            lab = _label_cell(row)
            if not implicit or (lab is not None and classify_label(lab.text) == "final_total"):
                continue
            state, kind, inv = ("cost_implicit", implicit), "cost_implicit", _inv(implicit)
            last_cost_row = next(iter(row.values())).row
        this_row = next(iter(row.values())).row
        if kind == "cost_implicit":
            if "final_total" in sc.totals and this_row - last_cost_row > 2:
                state = None          # a gap after the final price: what follows is a summary or notes
                continue
            lab = _label_cell(row)
            if "final_total" in sc.totals and (lab is None or classify_label(lab.text) is None):
                continue                     # after the final price, unknown labels are notes ('Price agreed')
            last_cost_row = this_row
            r_roles = _implicit_cost_roles(row) or dict(roles)  # columns can differ row to row ...
            amt_col = next((c for c, v in r_roles.items() if v == "amount"), None)
            if "qty" in r_roles.values() and amount_col is None:
                amount_col = amt_col                         # proven by qty x rate or a formula on qty
            elif amount_col and amount_col != amt_col and row.get(amount_col) is not None                     and row[amount_col].is_num:              # ... but the amount column is shared
                r_roles = {c: v for c, v in r_roles.items() if c < amount_col and v != "amount"}
                r_roles[amount_col] = "amount"
            inv = _inv(r_roles)
        _parse_cost_row(sc, row, inv, extended)
    _finish_list(sc, boq_subtotal, extended)
    return sc


def _implicit_cost_roles(row: Row) -> dict[int, str] | None:
    """'Materials Cost | 1260 | 63000': a known cost label followed by numbers -> {amount col, qty col}."""
    lab = _label_cell(row)
    if lab is None or classify_label(lab.text) is None:
        return None
    nums = [c for col, c in sorted(row.items()) if c.is_num and col > lab.col]
    if not nums:
        return None
    for a, b, c in zip(nums, nums[1:], nums[2:]):        # qty x rate = amount (scratch cells further right)
        if c.value and abs(a.value * b.value - c.value) <= 0.01 * abs(c.value):
            return {a.col: "qty", b.col: "unit_price", c.col: "amount"}
    by_coord = {c.coord: c for c in nums}
    for c in nums:                                         # '=C19*50': amount on qty, rate typed in
        refs = re.findall(r"\$?([A-Z]{1,3})\$?(\d+)", c.formula or "")
        same_row = [by_coord[f"{a}{b}"] for a, b in refs if f"{a}{b}" in by_coord]
        if same_row:
            return {same_row[0].col: "qty", c.col: "amount"}
    return {nums[0].col: "amount"}                          # one value: the first number after the label


def _parse_cost_row(sc: Scenario, row: Row, inv: dict[str, int], extended: bool = False) -> None:
    lab = _label_cell(row)
    just_after_total = sc.totals.pop("_last_was_total", None)
    amount_cell = row.get(inv.get("amount")) if inv.get("amount") else None
    amount = float(amount_cell.value) if amount_cell is not None and amount_cell.is_num else None
    if lab is None:
        if amount is not None:
            if just_after_total:
                sc.totals["final_rate_per_kg_reported"] = amount
            else:
                sc.warnings.append(f"{amount_cell.coord}: unlabelled value {amount:,.2f}")
        return
    kind_or_cat = classify_label(lab.text)
    if amount_cell is not None and amount_cell.is_error:
        sc.warnings.append(f"{amount_cell.coord}: error value {amount_cell.value} on '{lab.text}'")
        return
    if amount is None:
        return  # section header or note
    if kind_or_cat in TOTAL_KINDS:
        prev = sc.totals.get("final_total")
        if extended and kind_or_cat == "final_total" and prev and amount > prev and re.search(r"margin|%|\+", lab.text, re.I)                 and not any(l.category == "margin" for l in sc.lines):
            sc.lines.append(CostLine(                # 'TOTAL PRICE + 35% Margin' after 'TOTAL PRICE'
                sheet=sc.sheet, row=lab.row, label=lab.text, category="margin", basis="pct",
                amount=amount - prev, formula_pcts=formula_percents(amount_cell.formula),
                label_pct=label_percent(lab.text)))
        sc.totals[kind_or_cat] = amount
        if kind_or_cat == "final_total":
            sc.totals["_last_was_total"] = 1
        return
    uom = _txt(row, inv.get("uom"))
    forms = _row_formulas(row, set(inv.values()))
    fpcts = sorted({p for f in forms for p in formula_percents(f)})
    lpct = label_percent(lab.text)
    basis = basis_from_uom(uom)
    qty_val = _num(row, inv.get("qty"))
    if basis is None and (lpct is not None or fpcts):
        basis = "pct"
    if basis == "per_lot" and qty_val is not None and 0 < qty_val < 1:
        basis = "pct"          # "Lot" with a fraction (0.08) means 8% of material
    line = CostLine(
        sheet=sc.sheet, row=lab.row, label=lab.text, category=kind_or_cat, basis=basis,
        qty=_num(row, inv.get("qty")), uom=uom, rate=_num(row, inv.get("unit_price")), amount=amount,
        label_pct=lpct, formula_pcts=fpcts,
        qty_literals=qty_formula_literals(row[inv["qty"]].formula) if inv.get("qty") in row else None,
    )
    if lpct is not None and fpcts and all(abs(lpct - p) > 0.01 for p in fpcts):
        line.flags.append(f"label says {lpct:g}% but formula applies {', '.join(f'{p:g}' for p in fpcts)}%")
    if kind_or_cat is None:
        line.flags.append("unmapped label")
    sc.lines.append(line)


def _finish_list(sc: Scenario, boq_subtotal: dict[str, float], extended: bool = False) -> None:
    if sc.boq:
        sc.total_weight_kg = boq_subtotal.get("weight") or sum(b.total_weight_kg or 0 for b in sc.boq)
        sets = Counter(b.sets for b in sc.boq if b.sets)
        sc.sets = sets.most_common(1)[0][0] if sets else None
        ids = [b.item_no for b in sc.boq if b.item_no]
        if len(ids) != len(set(ids)):
            sc.warnings.append("item numbers repeat in the BOQ table")
        mat_cost = sc.totals.get("material_subtotal") if extended else None  # 'Materials Cost' = BOQ x 1.05
        boq_amt = boq_subtotal.get("amount")
        if mat_cost and boq_amt and not 0.95 <= mat_cost / boq_amt <= 1.3:
            mat_cost = None                                    # some other figure (per kg, per set ...)
        if not any(l.category == "material" for l in sc.lines) and (mat_cost or boq_subtotal.get("amount")):
            amt = mat_cost or boq_subtotal["amount"]
            sc.lines.insert(0, CostLine(
                sheet=sc.sheet, row=0, label="Materials cost" if mat_cost else "Materials (BOQ subtotal)",
                category="material", basis="per_kg", qty=sc.total_weight_kg, uom="Kgs.", amount=amt,
                rate=(amt / sc.total_weight_kg) if sc.total_weight_kg else None))
    if sc.total_weight_kg is None:
        mat = next((l for l in sc.lines if l.category == "material" and l.basis == "per_kg" and l.qty), None)
        sc.total_weight_kg = mat.qty if mat else None
    _scope_and_checks(sc)


def _scope_and_checks(sc: Scenario) -> None:
    present = {l.category for l in sc.lines if (l.amount or 0) != 0}
    sc.scope["materials"] = "supplied" if "material" in present else "none"
    sc.scope["galvanizing"] = "included" if "galvanizing" in present else "none"
    sc.scope["painting"] = "included" if "painting" in present else "none"
    direct = sc.direct_cost()
    ref = sc.totals.get("subtotal_cost") or (sc.totals.get("final_total") if not any(
        l.category in ("margin", "contingency") for l in sc.lines) else None)
    if ref and abs(direct - ref) / ref > 0.001:
        sc.warnings.append(f"cost lines sum to {direct:,.2f} but sheet subtotal is {ref:,.2f}")
    sc.totals.pop("_last_was_total", None)
    sc.totals.setdefault("direct_cost_sum", round(direct, 2))
    base = sc.totals.get("subtotal_cost") or direct
    for cat in ("margin", "contingency"):
        amt = sum(l.amount or 0 for l in sc.lines if l.category == cat)
        if amt and base:
            sc.totals[f"{cat}_pct_effective"] = round(amt / base * 100, 2)
    if sc.final_total and direct:
        sc.totals["markup_on_direct_pct"] = round((sc.final_total / direct - 1) * 100, 2)
    if sc.final_total and sc.total_weight_kg:
        sc.totals["final_rate_per_kg"] = round(sc.final_total / sc.total_weight_kg, 2)


# --------------------------------------------------------------------- matrix layout

def _find_matrix_header(rows: list[Row]) -> tuple[int, int, dict[int, str], int | None] | None:
    for i, row in enumerate(rows):
        size = next((c for c in row.values() if c.is_text and re.fullmatch(r"size\s*:?", c.text.lower())), None)
        if not size:
            continue
        comps = {c.col: c.text for c in row.values() if c.is_text and c.col > size.col and c.text.lower() != "m2"
                 and not re.search(r"\btotal\b", c.text.lower())}   # 'Total Weight' column is not a component
        area = next((c.col for c in row.values() if c.is_text and c.text.lower() in ("m2", "m\u00b2")), None)
        if len(comps) >= 2:
            return i, size.col, comps, area
    return None


_REF_TIMES_NUM = re.compile(r"=\s*\(?\s*\$?([A-Z]{1,3})\$?(\d+)\s*\)?\s*\*\s*(\d+(?:\.\d+)?)\s*(%?)\s*")
_NUM_TIMES_REF = re.compile(r"=\s*(\d+(?:\.\d+)?)\s*(%?)\s*\*\s*\(?\s*\$?([A-Z]{1,3})\$?(\d+)\s*\)?\s*")


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def _matrix_basis(line: CostLine, cell: Cell, by_coord: dict, ctx: dict) -> None:
    """Read the basis and rate of one matrix cell from its formula.

    '=E10*2.8'  (E10 = weight row)      -> per_kg, rate 2.8, qty = kg
    '=I10*120'  (I = m2 column)         -> per_m2, rate 120, qty = m2
    '=E14*10%'  (E14 = another cost row) -> pct 10 of that row's category
    '=750*6'                            -> per_unit, rate 750, qty 6
    Anything else stays component_total (amount only)."""
    f = cell.formula
    if not f:
        line.flags.append("typed value, no formula: basis unknown")
        return
    lits = qty_formula_literals(f)
    if lits:
        line.basis, line.rate, line.qty = "per_unit", lits[0], lits[1]
        line.qty_literals = lits
        return
    m = _REF_TIMES_NUM.fullmatch(f)
    if m:
        col, row, num, pct = _col_index(m[1]), int(m[2]), float(m[3]), m[4]
    else:
        m = _NUM_TIMES_REF.fullmatch(f)
        if not m:
            return
        num, pct, col, row = float(m[1]), m[2], _col_index(m[3]), int(m[4])
    ref = by_coord.get((row, col))
    ref_val = float(ref.value) if ref is not None and ref.is_num else None
    if pct or row in ctx["cost_rows"]:
        line.basis = "pct"
        line.formula_pcts = [num if pct else round(num * 100, 4)]
        line.rate = line.formula_pcts[0]
        line.qty = ref_val
        line.uom = f"% of {ctx['cost_rows'].get(row, 'row ' + str(row))}"
        return
    if col == ctx["area_col"]:
        line.basis, line.uom = "per_m2", "m2"
    elif row in (ctx["total_row"], ctx["allowance_row"]):
        line.basis, line.uom = "per_kg", "kg"
        if row == ctx["allowance_row"]:
            line.flags.append(f"weight includes allowance x{ctx.get('allowance', '?')}")
    else:
        return
    line.rate, line.qty = num, ref_val
    if col == ctx["area_col"] and line.component and ctx["comp_col"].get(line.component) != col:
        line.flags.append(f"priced on the total m2 column, not on {line.component.strip()} only")


def parse_matrix_sheet(sheet: str, rows: list[Row], hdr) -> Scenario:
    i0, size_col, comps, area_col = hdr
    sc = Scenario(sheet=sheet, layout="matrix")
    comp_cols = sorted(comps)
    state = "items"
    comp_totals: dict[str, float] = {}
    by_coord = {(c.row, c.col): c for r in rows for c in r.values()}
    ctx = {"area_col": area_col, "total_row": None, "allowance_row": None, "cost_rows": {},
           "comp_col": {name: col for col, name in comps.items()}}
    for row in rows[i0 + 1:]:
        texts = [c for c in row.values() if c.is_text]
        low = [c.text.lower() for c in texts]
        if state == "items":
            if "total" in low:
                tot_cell = next(c for c in texts if c.text.lower() == "total")
                nums = [c for col, c in sorted(row.items()) if c.is_num and col > tot_cell.col]
                comp_totals = {comps[col]: float(row[col].value) for col in comp_cols if col in row and row[col].is_num}
                extra = [c for c in nums if c.col not in comp_cols and c.col != area_col]
                if extra:
                    sc.total_weight_kg = float(extra[0].value)
                ctx["total_row"] = tot_cell.row
                state = "categories"
                continue
            tag = next((c.text for col, c in sorted(row.items()) if c.is_text and col < size_col), None)
            dims = _txt(row, size_col)
            if tag is None and dims is None:
                continue
            comp = Component(tag=tag or "", dims_text=dims)
            m = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", dims or "", re.I)
            if m:
                comp.length_m, comp.width_m = float(m.group(1)), float(m.group(2))
                comp.footprint_m2 = round(comp.length_m * comp.width_m, 2)
            comp.area_m2 = _num(row, area_col)
            for col in comp_cols:
                v = _num(row, col)
                if v is not None:
                    comp.kg_by_component[comps[col]] = v
            sc.components.append(comp)
            continue
        # after the Total row
        lab = next((c for col, c in sorted(row.items()) if c.is_text and col < size_col), None)
        vals = {comps[col]: row[col] for col in comp_cols if col in row}
        if lab is None:
            nums = [c for c in row.values() if c.is_num]
            if vals and all(v.is_num for v in vals.values()) and comp_totals:
                ratios = [vals[k].value / comp_totals[k] for k in vals if comp_totals.get(k)]
                if ratios and max(ratios) - min(ratios) < 0.15 and 1.0 <= ratios[0] <= 1.5:
                    sc.totals["weight_allowance_factor"] = round(ratios[0], 3)
                    ctx["allowance_row"], ctx["allowance"] = next(iter(vals.values())).row, round(ratios[0], 3)
                    continue
            if area_col and area_col in row and row[area_col].is_num and len(vals) >= 2:
                if ctx.get("final_from_unlabelled"):
                    sc.warnings.append(f"{row[area_col].coord}: numeric row after the final total (scratch?)")
                    continue
                if "final_total" in sc.totals:      # labelled total above, this row is total + markup
                    sc.totals["subtotal_cost"] = sc.totals["final_total"]
                ctx["final_from_unlabelled"] = True
                sc.totals["final_total"] = float(row[area_col].value)
                after = [c for col, c in sorted(row.items()) if col > area_col and c.is_num]
                if after:
                    sc.totals["final_rate_per_kg_reported"] = float(after[0].value)
                continue
            if nums:
                sc.warnings.append(f"{nums[0].coord}: unlabelled numeric row")
            continue
        nums = [c for col, c in sorted(row.items()) if c.is_num and col > lab.col]
        if len(nums) >= 3 and all(c.is_num for c in nums[:3]) and nums[2].value and \
                abs(nums[0].value * nums[1].value - nums[2].value) / nums[2].value < 0.01:
            sc.options.append(Option(lab.text, float(nums[0].value), float(nums[1].value), float(nums[2].value), lab.row))
            continue
        cat = classify_label(lab.text)
        if cat in TOTAL_KINDS:               # 'Total price in AED' row: a total, not a cost line
            tot = _num(row, area_col) if area_col else None
            if tot is None:
                tot = sum(float(v.value) for v in vals.values() if v.is_num) or None
            if tot is not None:
                sc.totals[cat] = tot
            continue
        ctx["cost_rows"][lab.row] = cat or lab.text
        for name, cell in vals.items():
            if cell.is_num:
                line = CostLine(sheet=sheet, row=lab.row, label=lab.text, category=cat,
                                basis="component_total", amount=float(cell.value), component=name)
                _matrix_basis(line, cell, by_coord, ctx)
                sc.lines.append(line)
            elif cell.is_text and cell.text.upper() not in ("NA", "N/A", "-"):
                sc.scope[f"{cat or lab.text}:{name}"] = cell.text
    _matrix_checks(sc, comps, comp_totals)
    return sc


def _matrix_checks(sc: Scenario, comps: dict[int, str], comp_totals: dict[str, float]) -> None:
    sc.title = f"{len(sc.components)} units x {len(comps)} components"
    with_mat = sc.direct_cost()
    without_mat = sum(l.amount or 0 for l in sc.lines if l.category not in ("margin", "contingency", "material"))
    ft = sc.totals.get("final_total")
    ref = sc.totals.get("subtotal_cost") or ft
    if ft and sc.totals.get("subtotal_cost"):
        sc.totals["markup_on_direct_pct"] = round((ft / sc.totals["subtotal_cost"] - 1) * 100, 2)
    if ref:
        ft = ref
        if abs(with_mat - ft) / ft < 0.001:
            sc.scope["materials"] = "supplied"
        elif abs(without_mat - ft) / ft < 0.001:
            sc.scope["materials"] = "free_issue (material row shown but not in total)"
        else:
            sc.warnings.append(f"category rows sum to {with_mat:,.2f} (or {without_mat:,.2f} without material), sheet total {ft:,.2f}")
    present = {l.category for l in sc.lines if (l.amount or 0) != 0}
    sc.scope["galvanizing"] = "included" if "galvanizing" in present else "none"
    sc.scope["painting"] = "included" if "painting" in present else "none"
    sc.totals["direct_cost_sum"] = round(with_mat, 2)
    if not sc.total_weight_kg and sc.components:
        sc.total_weight_kg = sum(sum(c.kg_by_component.values()) for c in sc.components)
    if ft and sc.total_weight_kg:
        sc.totals["final_rate_per_kg"] = round(ft / sc.total_weight_kg, 2)

# --------------------------------------------------------------------- band matrix layout

def _find_band_header(rows: list[Row]):
    """Header row where 'Qty.' repeats: one Qty / Unit Price / Total group per band (Light, Medium, Heavy)."""
    for i in range(1, len(rows)):
        low = {col: re.sub(r"\s+", " ", c.text.lower()) for col, c in rows[i].items() if c.is_text}
        qty_cols = sorted(col for col, t in low.items() if re.fullmatch(r"qty\.?", t))
        if len(qty_cols) < 2 or sum("unit price" in t for t in low.values()) < 2:
            continue
        above = {col: c.text for col, c in rows[i - 1].items() if c.is_text}
        ends = qty_cols[1:] + [max(low) + 1]
        bands = []
        for n, (start, end) in enumerate(zip(qty_cols, ends), start=1):
            group = {t: col for col, t in low.items() if start <= col < end}
            bands.append({
                "name": next((above[c] for c in sorted(above) if start <= c < end), f"band {n}"),
                "qty": start,
                "uom": next((col for t, col in group.items() if t in ("uom", "unit")), None),
                "rate": next((col for t, col in group.items() if "unit price" in t), None),
                "total": next((col for t, col in group.items() if "total" in t), None),
            })
        desc = next((col for col, t in low.items() if "description" in t), None)
        return i, desc, bands
    return None


def parse_band_sheet(sheet: str, rows: list[Row], hdr) -> Scenario:
    i0, desc_col, bands = hdr
    sc = Scenario(sheet=sheet, layout="band_matrix")
    first_uom = bands[0]["uom"]                     # only the first band has a UOM column
    for row in rows[i0 + 1:]:
        label = _txt(row, desc_col)
        if not label:
            continue
        kind = classify_label(label)
        if kind in TOTAL_KINDS:                     # 'Total Price in AED' row: band totals, then stop
            for b in bands:
                v = _num(row, b["total"])
                if v is not None:
                    sc.totals[f"band_total:{b['name']}"] = v
            right = [c for col, c in sorted(row.items()) if c.is_num and col > bands[-1]["total"]]
            sc.totals["final_total"] = float(right[0].value) if right else sum(
                v for k, v in sc.totals.items() if k.startswith("band_total:"))
            break
        for b in bands:
            qty, rate, amount = _num(row, b["qty"]), _num(row, b["rate"]), _num(row, b["total"])
            if qty is None and rate is None and amount is None:
                continue
            uom = _txt(row, b["uom"] or first_uom)
            line = CostLine(sheet=sheet, row=row[desc_col].row, label=label, category=kind,
                            basis=basis_from_uom(uom), qty=qty, uom=uom, rate=rate, amount=amount,
                            component=b["name"])
            amt_cell, qty_cell = row.get(b["total"]), row.get(b["qty"])
            line.formula_pcts = formula_percents(amt_cell.formula if amt_cell else None)
            if line.formula_pcts and qty is None and rate is None:
                line.basis = "pct"                  # e.g. welding = 8% of material + cutting cost
            qty_pcts = formula_percents(qty_cell.formula if qty_cell else None)
            if qty_pcts:
                line.flags.append(f"qty is {qty_pcts[0]:g}% of another row ({qty_cell.formula})")
            sc.lines.append(line)
    sc.total_weight_kg = sum(l.qty or 0 for l in sc.lines if l.category == "material") or None
    for b in bands:
        want = sc.totals.get(f"band_total:{b['name']}")
        got = sum(l.amount or 0 for l in sc.lines if l.component == b["name"])
        if want is not None and abs(got - want) > 1:
            sc.warnings.append(f"{b['name']}: lines sum to {got:,.2f} but band total is {want:,.2f}")
    return sc
# --------------------------------------------------------------------- entry points

def parse_sheet(sheet: str, rows: list[Row]) -> Scenario:
    errors = [c for r in rows for c in r.values() if c.is_error]
    hdr = _find_matrix_header(rows)
    band = None if hdr else _find_band_header(rows)
    if hdr:
        sc = parse_matrix_sheet(sheet, rows, hdr)
    elif band:
        sc = parse_band_sheet(sheet, rows, band)
    else:
        sc = parse_list_sheet(sheet, rows)
    if not [l for l in sc.lines if l.row]:      # no real cost lines (row 0 = material line added by us)
        ext = parse_list_sheet(sheet, rows, extended=True)
        if [l for l in ext.lines if l.row]:
            sc = ext
    if not sc.boq and sc.final_total:              # cost build-up read but no item list (P10 tank template):
        ext = parse_list_sheet(sheet, rows, extended="items")   # take the items only, totals stay as read
        if ext.boq and ext.final_total and abs(ext.final_total / sc.final_total - 1) < 0.005:
            sc.boq = ext.boq
            sc.warnings.append("item list read with the extended header names (totals from the original reading)")
    if not sc.lines and not sc.boq:
        from .parse_buildup import parse_buildup_sheet     # last resort: the estimator's own working
        sc = parse_buildup_sheet(sheet, rows)
    if not sc.lines and not sc.boq:
        from .parse_trading import parse_trading_sheet     # supplier -> landed -> quoted (package 6)
        sc = parse_trading_sheet(sheet, rows)
    if not sc.lines and not sc.boq:
        from .parse_priced_boq import parse_priced_boq_sheet
        sc = parse_priced_boq_sheet(sheet, rows)
        if not sc.boq:                   # price columns named by currency ('AED/total', 'USD/UOM', 'U.P | T.P')
            sc = parse_priced_boq_sheet(sheet, rows, extended=True)
    for c in errors:
        sc.warnings.append(f"{c.coord}: error value {c.value}")
    if not sc.lines and not sc.boq:
        sc.layout = "other"
    if not sc.totals.get("final_total"):
        gt = _grand_total_by_label(rows)
        if gt:
            # the estimator's price for this tab, though its columns were not read ('U.P | T.P', 'Price AED'):
            # 13734 Sheet1 102,220 and 13958 R0 91,923 = the offers (estimator, 26 Dec)
            coord, value = gt
            sc.totals["final_total"] = value
            sc.warnings.append(f"{coord}: final total taken from its 'Grand total' label only; build-up not read")
            if sc.layout == "other":
                sc.layout = "total_only"
    return sc


def _grand_total_by_label(rows: list[Row]) -> tuple[str, float] | None:
    """The last 'Grand total' row of a tab and the first number to the right of its label."""
    found = None
    for row in rows:
        for c in row.values():
            if c.is_text and re.search(r"\bgrand\s*total\b", c.text, re.I):
                nums = [x for col, x in sorted(row.items()) if col > c.col and x.is_num and x.value and x.value > 0]
                if nums:
                    found = (nums[0].coord, float(nums[0].value))
                break
    return found


def inquiry_id_from_name(name: str) -> str | None:
    m = re.search(r"UEM[_\- ]?(\d{4,6})", name, re.I)
    return m.group(1) if m else None


def parse_workbook(path: str | Path) -> ParsedCosting:
    path = Path(path)
    parsed = ParsedCosting(file=path.name, inquiry_id=inquiry_id_from_name(path.name))
    for sheet, rows in read_workbook(path).items():
        parsed.scenarios.append(parse_sheet(sheet, rows))
    return parsed
