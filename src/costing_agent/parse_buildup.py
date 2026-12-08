"""'Build-up' costing sheets: no header row, the estimator's own working (seen in P8: 12601, 12954, 13107).

    UB 254 X 146 X 43 | 36 | 43 | 1548          <- member line: length x kg/m = kg   (optional)
    (unlabelled)      |    |    | =SUM(F2:F18) <- weight subtotal; =F19*1.2 -> weight with allowance
    Materials         |    |    | =F20*3.5     <- 3.5 per kg on the weight
    Welding           |    |    | =F22*10%     <- 10 % of materials
    Manhours          | 160| 30 | =L13*M13     <- hours x rate
    (unlabelled)      |    |    | =SUM(F22:F28)<- cost subtotal; =F29*1.2 -> final (20 % margin)

What a number means is decided from arithmetic and formulas (a x b = c, '=REF*k', '=SUM(..)'), never from
cell positions. Several priced columns (13107: 'Fabrication + Handling' | 'Painting + Transport') become
components. Only used when no other layout reads the sheet.
"""
from __future__ import annotations

import re

from .categories import TOTAL_KINDS, UNIT_TOKEN, classify_label, formula_percents
from .models import BOQLine, CostLine, Scenario
from .rfq_bom import parse_profile
from .xlsx_reader import Row

_SUM = re.compile(r"^=\s*SUM\(\s*\$?([A-Z]{1,3})\$?(\d+)\s*:\s*\$?([A-Z]{1,3})\$?(\d+)\s*\)\s*$", re.I)
_MULT = re.compile(r"^=\s*\$?([A-Z]{1,3})\$?(\d+)\s*\*\s*(\d+(?:\.\d+)?)\s*(%?)\s*$", re.I)
_DIV = re.compile(r"^=\s*\$?([A-Z]{1,3})\$?(\d+)\s*/\s*\$?([A-Z]{1,3})\$?(\d+)\s*$", re.I)
_WEIGHT_LABEL = re.compile(r"\bweight\b|\btonnage\b", re.I)
_MEMBER_TEXT = re.compile(r"^\s*(dia|rod|bar|round|pipe|tube)\b", re.I)


def _close(a: float, b: float, tol: float = 0.011) -> bool:
    return abs(a - b) <= tol * max(abs(a), abs(b), 1e-9)


def _letters(coord: str) -> str:
    return re.match(r"[A-Z]+", coord).group(0)


def _member_desc(row: Row, first_num_col: int):
    """Rightmost text cell left of the numbers that reads as a steel member ('UB 254x146x43', 'Flat bar 50 x 6')."""
    for col in sorted((c for c in row if c < first_num_col), reverse=True):
        c = row[col]
        if c.is_text:
            p = parse_profile(c.text)
            if (p["kind"] and p["kind"] != "fastener") or _MEMBER_TEXT.match(c.text):
                return c, p
            return None, None
    return None, None


def _triple(nums: list, start: int = 0):
    """First i with nums[i] x nums[i+1] = nums[i+2] (all > 0)."""
    for i in range(start, len(nums) - 2):
        a, b, c = (n.value for n in nums[i:i + 3])
        if a > 0 and b > 0 and c > 0 and _close(a * b, c):
            return i
    return None


def parse_buildup_sheet(sheet: str, rows: list[Row]) -> Scenario:
    sc = Scenario(sheet=sheet, layout="buildup")
    cell_at = {c.coord: c for r in rows for c in r.values()}
    weight_cells: set[str] = set()          # member weights, weight subtotals, weight with allowance
    area_cells: set[str] = set()            # paint-area totals of the member list (and their allowance)
    all_member_rows: set[int] = set()
    amount_cols: set[str] = set()           # columns holding member amounts (kg x rate)
    member_cost_cells: set[str] = set()     # SUM of member amounts = material cost
    member_rows: dict[str, set[int]] = {}   # column letter -> rows holding member weights
    amount_cells: dict[str, CostLine] = {}  # coord of a cost line's amount -> the line
    subtotal_cells: set[str] = set()
    col_header: dict[str, str] = {}         # column letter -> text heading the column (component)
    block = None                            # current block title ('Ladder - 12750 mm')
    finals: dict[str, float] = {}
    sum_checks: list[tuple] = []            # (cell, column, first row, last row) of cost subtotals
    closed: set = set()                     # blocks that reached their final: later rows are notes
    notes_after_final: list[str] = []

    for row in rows:
        nums = [c for col, c in sorted(row.items()) if c.is_num]
        texts = [c for col, c in sorted(row.items()) if c.is_text]
        if not nums:
            if len(texts) == 1 and not classify_label(texts[0].text) and len(texts[0].text) >= 4:
                block = texts[0].text
                closed.discard(block)
            for t in texts:                  # headings over priced columns
                if not classify_label(t.text) or "+" in t.text:
                    col_header.setdefault(_letters(t.coord), t.text)
            continue
        # ---- member line: description + length x kg/m = kg (+ rate/kg = amount)
        desc, prof = _member_desc(row, nums[0].col)
        i = _triple(nums) if desc else None
        if desc is not None and i is not None:
            ln, uw, wt = nums[i:i + 3]
            line = BOQLine(sheet=sheet, row=desc.row, description=desc.text, length=ln.value,
                           uom="m2" if prof and prof["kind"] == "plate" else "m",
                           unit_weight=uw.value, total_weight_kg=wt.value)
            j = _triple(nums, i + 2)
            if j == i + 2:                   # kg x rate = amount on the same row
                line.unit_price, line.amount = nums[j + 1].value, nums[j + 2].value
                amount_cols.add(_letters(nums[j + 2].coord))
            for h, a in zip(nums[i + 3:], nums[i + 4:]):   # paint area: m2/m x length = m2
                if h.value > 0 and _close(h.value * ln.value, a.value) and line.amount is None:
                    line.unit_area, line.total_area_m2 = h.value, a.value
                    break
            left = [t for t in texts if t.col < desc.col]
            line.item_no = left[0].text if left else block
            sc.boq.append(line)
            weight_cells.add(wt.coord)
            member_rows.setdefault(_letters(wt.coord), set()).add(wt.row)
            all_member_rows.add(wt.row)
            continue
        label = next((t for t in texts if t.col < nums[0].col and len(t.text) >= 3
                      and not UNIT_TOKEN.match(t.text)), None)
        # ---- unlabelled numbers: subtotals, allowances, margin, rate per kg
        if label is None:
            for c in nums:
                f = c.formula or ""
                m_sum, m_mult, m_div = _SUM.match(f), _MULT.match(f), _DIV.match(f)
                if m_sum:
                    col, r0, r1 = m_sum.group(1).upper(), int(m_sum.group(2)), int(m_sum.group(4))
                    if any(r0 <= r <= r1 for r in member_rows.get(col, ())):
                        weight_cells.add(c.coord)
                        sc.totals.setdefault("weight_subtotal_kg", c.value)
                    elif col in amount_cols and any(r0 <= r <= r1 for r in all_member_rows):
                        member_cost_cells.add(c.coord)                 # material cost of the member list
                    elif any(r0 <= r <= r1 for r in all_member_rows):
                        area_cells.add(c.coord)                        # another member-list column (area)
                    else:
                        subtotal_cells.add(c.coord)
                        sc.totals.setdefault("subtotal_cost", c.value)
                        sum_checks.append((c, col, r0, r1))
                elif m_mult and f"{m_mult.group(1).upper()}{m_mult.group(2)}" in weight_cells:
                    weight_cells.add(c.coord)                         # weight x 1.2 = allowance
                    sc.totals["weight_allowance_pct"] = round((float(m_mult.group(3)) - 1) * 100, 2)
                    sc.total_weight_kg = c.value
                elif m_mult and f"{m_mult.group(1).upper()}{m_mult.group(2)}" in area_cells:
                    area_cells.add(c.coord)
                elif m_mult and f"{m_mult.group(1).upper()}{m_mult.group(2)}" in subtotal_cells                         and 1.0 < float(m_mult.group(3)) / (100 if m_mult.group(4) else 1) <= 1.5:
                    k = float(m_mult.group(3)) / (100 if m_mult.group(4) else 1)
                    base = cell_at[f"{m_mult.group(1).upper()}{m_mult.group(2)}"].value
                    comp = col_header.get(_letters(c.coord))
                    sc.lines.append(CostLine(sheet=sheet, row=c.row, label=f"margin x{k:g}", category="margin",
                                             basis="pct", amount=c.value - base, component=comp or block,
                                             formula_pcts=[round((k - 1) * 100, 2)]))
                    finals[f"{comp or block or ''}|{c.coord}"] = c.value
                    subtotal_cells.add(c.coord)
                    closed.add(block)
                elif m_div and f"{m_div.group(3).upper()}{m_div.group(4)}" in weight_cells:
                    sc.totals.setdefault("final_rate_per_kg_reported", c.value)
            continue
        if label.text and _WEIGHT_LABEL.search(label.text) and not classify_label(label.text):
            for c in nums:                                          # 'Total Weight' row
                weight_cells.add(c.coord)
                sc.total_weight_kg = sc.total_weight_kg or c.value
            continue
        kind = classify_label(label.text)
        if kind is None:
            continue
        if block in closed:                 # after the final: offered rates, notes
            notes_after_final.append(f"{label.text}: {', '.join(f'{c.value:g}' for c in nums)}")
            continue
        cells = [c for c in nums if not _DIV.match(c.formula or "")]   # '=F28/F20' is a ratio note
        if kind == "margin" and re.search(r"\btotal\b", label.text, re.I):   # 'Total + Margin 15%'
            for c in cells[:1]:
                m = _MULT.match(c.formula or "")
                ref = f"{m.group(1).upper()}{m.group(2)}" if m else None
                if ref in subtotal_cells:
                    sc.lines.append(CostLine(sheet=sheet, row=c.row, label=label.text, category="margin",
                                             basis="pct", amount=c.value - cell_at[ref].value, component=block,
                                             formula_pcts=formula_percents(c.formula)))
                finals[f"{block or ''}|{c.coord}"] = c.value
                subtotal_cells.add(c.coord)
                closed.add(block)
            continue
        if kind in TOTAL_KINDS:
            for c in cells:
                subtotal_cells.add(c.coord)
                m_sum = _SUM.match(c.formula or "")
                if m_sum:
                    sum_checks.append((c, m_sum.group(1).upper(), int(m_sum.group(2)), int(m_sum.group(4))))
                sc.totals.setdefault(kind if kind != "final_total" else "subtotal_cost", c.value)
            continue
        t = _triple(cells)
        groups = [cells[t:t + 3]] if t is not None else [[c] for c in cells]
        for g in groups:
            amt = g[-1]
            line = CostLine(sheet=sheet, row=label.row, label=label.text, category=kind, amount=amt.value,
                            component=col_header.get(_letters(amt.coord)) or block)
            if len(g) == 3:
                line.qty, line.rate = g[0].value, g[1].value
                line.basis = "per_hour" if kind == "fabrication_labour" else "per_unit"
            else:
                m = _MULT.match(amt.formula or "")
                ref = f"{m.group(1).upper()}{m.group(2)}" if m else None
                if m and ref in weight_cells:
                    line.basis, line.rate, line.qty, line.uom = "per_kg", float(m.group(3)), cell_at[ref].value, "Kgs."
                elif m and ref in member_cost_cells:              # 'Materials = member cost x 1.1'
                    line.basis, line.qty = "component_total", cell_at[ref].value
                    line.formula_pcts = formula_percents(amt.formula)
                elif m and ref in area_cells:
                    line.basis, line.rate, line.qty, line.uom = "per_m2", float(m.group(3)), cell_at[ref].value, "m2"
                elif m and ref in amount_cells:
                    line.basis = "pct"
                    line.formula_pcts = formula_percents(amt.formula)
                    if not line.formula_pcts:     # '=F7*4' on materials: a multiplier, keep as rate
                        line.rate = float(m.group(3))
                else:
                    line.formula_pcts = formula_percents(amt.formula)
                    line.basis = "pct" if line.formula_pcts else None
            amount_cells[amt.coord] = line
            sc.lines.append(line)

    if finals:
        sc.totals["final_total"] = sum(finals.values())
        if len(finals) > 1:
            sc.warnings.append(f"{len(finals)} priced columns/blocks summed into final_total: check whether "
                               "they are alternatives or parts of one offer")
    if sc.total_weight_kg is None:
        sc.total_weight_kg = sc.totals.get("weight_subtotal_kg") or (sum(b.total_weight_kg or 0 for b in sc.boq) or None)
    # gate: an estimator's build-up adds up. Accept only if SUM subtotals equal the cost lines they cover
    # (within 2 %) and those checked subtotals cover most of the lines; otherwise it is another table.
    cost = {coord: l for coord, l in amount_cells.items() if l.category != "margin"}
    covered: set[str] = set()
    for cell, col, r0, r1 in sum_checks:
        inside = [k for k in cost if _letters(k) == col and r0 <= int(k[len(col):]) <= r1]
        if inside and _close(sum(cost[k].amount or 0 for k in inside), cell.value, 0.02):
            covered.update(inside)
    if len(cost) < 2 or len(covered) < max(2, 0.7 * len(cost)):
        return Scenario(sheet=sheet)          # not a build-up sheet after all
    sc.totals["lines_checked_by_subtotal_pct"] = round(100 * len(covered) / len(cost))
    if notes_after_final:
        sc.warnings.append("after the final total (kept as notes, not costs): " + "; ".join(notes_after_final[:5]))
    for k in sorted(set(cost) - covered):
        sc.warnings.append(f"{k}: '{cost[k].label}' ({cost[k].amount:,.2f}) is not inside any subtotal: "
                           "left out of the total on purpose?")
    return sc
