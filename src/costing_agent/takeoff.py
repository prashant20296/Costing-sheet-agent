"""Take-off sheet for packages 2-5, 10, 11: the estimator's item list, which the tool then prices.

`costing-agent takeoff <inquiry>` writes outputs/takeoff/<inquiry>_takeoff.xlsx with
  1. any lines the RFQ itself lists (valves, instruments, an MTO), marked 'RFQ: <file>'
  2. the item list of the most similar past job, marked 'past job <id>: adjust or delete' - a starting point
The estimator edits it (sizes, quantities, weights), then `costing-agent draft-rfq <inquiry> --takeoff <file>`
prices it. The columns are the ones the BOM reader knows, so nothing is lost on the way back.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .item_rates import kind_of, per_set_weight

COLS = ["Item", "Description", "Size (inch)", "Sch", "Rating", "Material", "Qty", "Unit", "Total weight (kg)",
        "Source"]
HEAD = PatternFill("solid", fgColor="DDEBF7")
PAST = PatternFill("solid", fgColor="FFF2CC")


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


def write_takeoff(path: Path, inquiry_id: str, rfq_lines: list[dict], rfq_source: str,
                  past: list[dict], past_job: str | None, note: str = "") -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "Take-off"
    ws["A1"] = f"Take-off - inquiry {inquiry_id}"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = ("Fill in what this RFQ needs. Yellow rows are copied from a similar past job as a starting point: "
                "change, add or delete. Steel: give the total weight; piping: size, schedule, rating. " + note)
    for c, h in enumerate(COLS, 1):
        cell = ws.cell(4, c, h)
        cell.font, cell.fill = Font(bold=True), HEAD
    r = 4
    for n in rfq_lines:
        r += 1
        vals = [r - 4, n.get("description"), None, None, None, n.get("material"), n.get("qty"), n.get("uom"),
                n.get("weight_kg"), f"RFQ: {n.get('source') or rfq_source}"]
        for c, v in enumerate(vals, 1):
            ws.cell(r, c, v)
    for n in past:
        r += 1
        qty = n["qty"] if n["qty"] else (1 if n["weight_kg"] else None)     # a line needs a qty to be read back
        vals = [r - 4, n["description"], None, None, None, n["material"], qty, n["unit"], n["weight_kg"],
                f"past job {past_job}: adjust or delete"]
        for c, v in enumerate(vals, 1):
            ws.cell(r, c, v).fill = PAST
    for col, w in zip("ABCDEFGHIJ", (6, 60, 11, 8, 8, 22, 9, 7, 15, 34)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A5"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
