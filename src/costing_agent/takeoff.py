"""Take-off sheet for packages 2-5, 10, 11: the estimator's item list, which the tool then prices.

`costing-agent takeoff <inquiry>` writes outputs/takeoff/<inquiry>_takeoff.xlsx with
  1. any lines the RFQ itself lists (valves, instruments, an MTO), marked 'RFQ: <file>'
  2. the item list of the most similar past job, marked 'past job <id>: adjust or delete' - a starting point
The estimator edits it (sizes, quantities, weights), then `costing-agent draft-rfq <inquiry> --takeoff <file>`
prices it. The columns are the ones the BOM reader knows, so nothing is lost on the way back.

With the price library (lib, jobs) the sheet is also a live estimate, so the estimator sees the total move:
  - each line carries the library rate (per unit, or per kg for weighed steel) and Amount = qty or kg x rate
  - above the table: material of the priced lines, the total/material multiplier of the similar past jobs, and
    the estimated total; all Excel formulas (new lines: enter a rate, or re-run with --takeoff to price them)
  - a Checklist tab per group (steel, pipe, fittings, valves, equipment, instruments/electrical). The RFQ
    take-off trial (1 Jan) found 76 % of the BOQ money but missed fittings, steel and pipe most: with
    fill_missing, a fabrication group the RFQ lines lack is filled from the closest past job (yellow rows)
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .item_rates import STEEL_KINDS, item_key, kind_of, per_set_weight

# the reader maps Rate / Amount titles to 'price' and ignores them; Group and 'Rate per' are not read either
COLS = ["Item", "Description", "Size (inch)", "Sch", "Rating", "Material", "Qty", "Unit", "Total weight (kg)",
        "Source", "Group", "Rate (AED)", "Rate per", "Amount (AED)"]
HEADER_ROW = 8
HEAD = PatternFill("solid", fgColor="DDEBF7")
PAST = PatternFill("solid", fgColor="FFF2CC")
TOTAL = PatternFill("solid", fgColor="E2EFDA")
GROUPS = [   # (group, item kinds, what the estimator gives)
    ("steel", STEEL_KINDS | {"support", "structural_steel"},
     "base frame, supports, lifting lugs, grating: total kg per profile and material"),
    ("pipe", {"pipe"}, "metres per size, schedule and material, in stock lengths"),
    ("fittings", {"elbow", "tee", "reducer", "cap", "olet", "coupling", "flange", "blind", "bolt", "gasket",
                  "fitting"}, "elbows, tees, reducers, flanges, bolts and gaskets per size and rating"),
    ("valves", {"valve"}, "valves per type, size and rating"),
    ("equipment", {"pump", "tank_or_vessel", "filter_or_strainer", "strainer", "equipment_other"},
     "pumps, tanks, filters: supplier quote or free issue?"),
    ("instr_elec", {"instrument", "electrical"}, "instruments, JBs, cabling: supplier quote or free issue?"),
]
FABRICATION = ("steel", "pipe", "fittings", "valves")     # quantities the RFQ rarely gives: filled from a past job


def group_of(desc, weight_kg=None) -> str | None:
    k = item_key(str(desc or ""), None).get("kind")
    for g, kinds, _ in GROUPS:
        if k in kinds:
            return g
    return "steel" if k in ("other", None) and weight_kg else None


def past_job_lines(job: str, pkg: str, root: Path = Path("data/interim/packages")) -> list[dict]:
    """The priced item list of a past job's headline costing tab (cost rows left out)."""
    bdir = root / pkg / "batch"
    s = pd.read_csv(bdir / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id").loc[job]
    f = next((bdir / job).glob("*_boq_lines.csv"), None)
    if f is None:
        return []
    b = pd.read_csv(f)
    b = b[(b["sheet"] == s["best_tab"]) & (b["amount"] > 0)]
    out = []
    for r in b.itertuples():
        d = r.description if isinstance(r.description, str) else ""
        if not d or kind_of(d) == "service":
            continue
        kg = per_set_weight(r.amount, r.total_weight_kg if r.total_weight_kg == r.total_weight_kg else None,
                            r.sets if r.sets == r.sets else None)
        out.append({"description": d, "material": r.material if isinstance(r.material, str) else None,
                    "qty": r.qty if r.qty == r.qty else None, "unit": r.uom if isinstance(r.uom, str) else None,
                    "weight_kg": round(kg, 1) if kg else None})
    return out


def _need(n: dict) -> dict:
    return {"description": n.get("description") or "", "qty": n.get("qty") or (1 if n.get("weight_kg") else 0),
            "uom": n.get("uom") or n.get("unit"), "material": n.get("material"), "weight_kg": n.get("weight_kg")}


def write_takeoff(path: Path, inquiry_id: str, rfq_lines: list[dict], rfq_source: str,
                  past: list[dict], past_job: str | None, note: str = "", lib: pd.DataFrame | None = None,
                  jobs: pd.DataFrame | None = None, pkg: str | None = None, exclude: str | None = None,
                  fill_missing: bool = False) -> Path:
    """rfq_lines: what the RFQ (or the AI) lists; past: the closest past job's item list.
    fill_missing: copy only the past lines of fabrication groups the RFQ lines lack (else all past lines).
    lib + jobs: price every line and add the live estimate (see the module note)."""
    found = {group_of(n.get("description"), n.get("weight_kg")) for n in rfq_lines}
    if fill_missing:
        past = [n for n in past if (g := group_of(n["description"], n.get("weight_kg"))) in FABRICATION
                and g not in found]
    rows = [(n, f"RFQ: {n.get('source') or rfq_source}", None) for n in rfq_lines] + \
           [(n, f"past job {past_job}: adjust or delete", PAST) for n in past]
    priced, multiplier = [None] * len(rows), None
    if lib is not None and jobs is not None and rows:
        from .skids import make_skid_draft
        d = make_skid_draft(inquiry_id, [_need(n) for n, _, _ in rows], lib, jobs, pkg=pkg, exclude_job=exclude)
        priced = d.lines
        multiplier = d.final_total / d.material if d.material > 0 and d.costs else None

    wb = Workbook()
    ws = wb.active
    ws.title = "Take-off"
    ws["A1"] = f"Take-off - inquiry {inquiry_id}"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = ("Fill in what this RFQ needs. Yellow rows are copied from a similar past job as a starting point: "
                "change, add or delete. Steel: give the total weight; piping: size, schedule, rating. "
                "Fabrication, NDT, painting, FAT and transport come from the multiplier: do not list them. " + note)
    h = HEADER_ROW
    for c, t in enumerate(COLS, 1):
        cell = ws.cell(h, c, t)
        cell.font, cell.fill = Font(bold=True), HEAD
    r = h
    for (n, src, fill), pl in zip(rows, priced):
        r += 1
        qty = n.get("qty") if n.get("qty") else (1 if n.get("weight_kg") else None)  # read back needs a qty
        rate, per = None, None
        if pl is not None and pl.unit_price is not None:
            if pl.how == "AED/kg":
                rate, per = round(pl.unit_price, 2), "kg"       # priced by weight: the amount follows the kg
            else:
                rate, per = round(pl.unit_price, 2), "unit"
        elif pl is not None:
            per = "not priced"
        vals = [r - h, n.get("description"), None, None, None, n.get("material"), qty, n.get("uom") or n.get("unit"),
                n.get("weight_kg"), src, group_of(n.get("description"), n.get("weight_kg")), rate, per]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(r, c, v)
            if fill:
                cell.fill = fill
        ws.cell(r, 14, f'=IF(L{r}="","",IF(M{r}="kg",I{r},G{r})*L{r})')
    if lib is not None:
        last = max(r, h) + 300                      # room for lines the estimator adds
        rng = lambda col: f"{col}{h + 1}:{col}{last}"
        summary = [("Material of the priced lines (AED)", f"=SUM({rng('N')})"),
                   ("Multiplier: total / material of the similar past jobs", round(multiplier, 3) if multiplier else None),
                   ("Estimated total (AED) - rough; re-run with --takeoff for the draft", "=IF(N5=\"\",\"\",N4*N5)"),
                   ("Lines without a rate: enter one, or re-run with --takeoff",
                    f'=COUNTIFS({rng("B")},"<>",{rng("L")},"")')]
        for i, (label, v) in enumerate(summary):
            ws.cell(4 + i, 2, label).font = Font(bold=True)
            c = ws.cell(4 + i, 14, v)
            c.fill, c.number_format = TOTAL, "#,##0" if i != 1 else "0.00"
        _checklist(wb, rfq_lines, past, past_job)
    for col, w in zip("ABCDEFGHIJKLMN", (6, 60, 11, 8, 8, 22, 9, 7, 15, 34, 11, 11, 10, 14)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = f"A{h + 1}"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def _checklist(wb, rfq_lines: list[dict], past: list[dict], past_job: str | None) -> None:
    """One row per group: lines from the RFQ, lines copied from the past job, what to give. Not a BOM table, so the
    take-off reader skips it."""
    ws = wb.create_sheet("Checklist")
    ws["A1"] = "Checklist - is every group in the take-off?"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = ("The RFQ reading misses fittings, steel and pipe most often (trial on 60 past jobs). "
                "A group with no lines: add it, or write why it is not needed.")
    for c, t in enumerate(["Group", "Lines read from the RFQ", f"Lines copied from past job {past_job or '-'}",
                           "What to give", "Status"], 1):
        cell = ws.cell(4, c, t)
        cell.font, cell.fill = Font(bold=True), HEAD
    cnt = lambda lines, g: sum(group_of(n.get("description"), n.get("weight_kg")) == g for n in lines)
    for i, (g, _, hint) in enumerate(GROUPS, 5):
        a, b = cnt(rfq_lines, g), cnt(past, g)
        status = ("from the RFQ: check quantities" if a else
                  "copied from the past job: adjust to this RFQ" if b else
                  "MISSING: add, or confirm not needed" if g in FABRICATION else "none: confirm not needed")
        for c, v in enumerate([g, a, b, hint, status], 1):
            ws.cell(i, c, v)
        if status.startswith("MISSING"):
            ws.cell(i, 5).font = Font(bold=True, color="C00000")
    for col, w in zip("ABCDE", (12, 22, 28, 70, 40)):
        ws.column_dimensions[col].width = w
