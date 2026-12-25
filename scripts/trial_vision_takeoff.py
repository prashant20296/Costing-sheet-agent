"""Trial: steel take-off from drawing images (skid frames, tanks) with the language model on our Azure Foundry.

Fabrication drawings (SFD) and tank GA drawings draw the members as lines: their text is a title block only, so
the text take-off finds nothing to weigh. Here each drawing's pages go to the model as images and it lists the
members it sees (section, length, count); kg comes from the standard tables, not from the model.

usage: python scripts/trial_vision_takeoff.py <folder> <inquiry> [file-name regex] [dpi]
Costs about USD 0.01-0.03 per drawing; booked in data/interim/foundry_spend.csv before each call, monthly cap.
Output (local): data/interim/vision_takeoff_<inquiry>.csv
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pandas as pd
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from costing_agent.foundry import ask  # noqa: E402
from costing_agent.steel_tables import standard_kg_per_m  # noqa: E402

SYSTEM = """You read fabrication drawings for Unique Engineering & Manufacturing (Dubai), a steel fabricator that \
builds skid base frames, sunshades, supports and tanks. From the drawing pages (images) list every steel member and \
plate that UEM must cut and weld, as a bill of material:
- section: as drawn or called out, e.g. "UPN 100", "HEA 120", "ANGLE 50x50x5", "SHS 100x100x6", "FLAT 50x6",
  "PLATE 10 THK", "PIPE 2 SCH40", "GRATING 25x3", "CHEQUERED PLATE 6 THK".
- length_mm of one piece (for plates the longer side), width_mm for plates, qty = number of identical pieces on
  ONE skid / unit as drawn, units = how many identical skids or units the drawing says (title, notes, "QTY 2").
- material: e.g. S275JR, SS316L, as noted; empty if not noted.
- Read dimensions from dimension lines; when a member has no own dimension, derive it from the overall frame
  dimensions and say so in note. Never invent members you cannot see.
- Leave out bought-out equipment (pumps, valves, instruments, tanks drawn as equipment by others).
- For a tank: shell plates (length = circumference or panel length), bottom, roof, nozzles' necks as pipe.
- Put anything uncertain (unreadable dimension, member count you inferred) in unclear."""

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["items", "units", "unclear"],
          "properties": {
              "units": {"type": "integer"},
              "items": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": ["page", "assembly", "section", "material", "length_mm", "width_mm", "qty", "note"],
                  "properties": {"page": {"type": "integer"}, "assembly": {"type": "string"},
                                 "section": {"type": "string"}, "material": {"type": "string"},
                                 "length_mm": {"type": "number"}, "width_mm": {"type": "number"},
                                 "qty": {"type": "number"}, "note": {"type": "string"}}}},
              "unclear": {"type": "array", "items": {"type": "string"}}}}

NUMS = re.compile(r"(\d+(?:\.\d+)?)")


def kg(section: str, material: str, length_mm: float, width_mm: float, qty: float) -> float | None:
    s = section.upper()
    dens = 7.95 if re.search(r"SS|316|304|STAINLESS", f"{s} {material.upper()}") else 7.85
    L = (length_mm or 0) / 1000
    if re.search(r"PLATE|SHEET|CHEQUER", s):
        t = NUMS.findall(s)
        if t and width_mm:
            return float(t[-1]) * length_mm * width_mm * dens * 1e-6 * qty
        return None
    if "GRATING" in s:
        return 40 * L * (width_mm or 0) / 1000 * qty if width_mm else None      # ~40 kg/m2 for 25x3 grating
    std = standard_kg_per_m(s if "PIPE" not in s else s.replace("SCH", '" SCH').replace("PIPE ", 'PIPE '))
    if std:
        return std[0] * L * qty * dens / 7.85
    n = [float(x) for x in NUMS.findall(s)]
    if re.search(r"ANGLE|^L\s*\d", s) and len(n) >= 3:
        a, b, t = n[:3]
        return (a + b - t) * t * 7.85e-3 * L * qty * dens / 7.85
    if re.search(r"SHS|RHS|TUBE|BOX", s) and len(n) >= 3:
        a, b, t = n[:3]
        return (2 * a + 2 * b - 4 * t) * t * 7.85e-3 * L * qty * dens / 7.85
    if "FLAT" in s and len(n) >= 2:
        return n[0] * n[1] * 7.85e-3 * L * qty * dens / 7.85
    return None


def pages(pdf: Path, dpi: int) -> list[bytes]:
    with pymupdf.open(pdf) as d:
        return [p.get_pixmap(dpi=dpi).tobytes("png") for p in d]


def main(folder: str, inquiry: str, pattern: str = r"SFD|GAD|tank", dpi: str = "110") -> None:
    files = sorted(p for p in Path(folder).rglob("*.pdf") if re.search(pattern, p.name, re.I))
    rows, usd, notes = [], 0.0, []
    for f in files:
        imgs = pages(f, int(dpi))[:10]
        ans, info = ask(SYSTEM, f"Drawing file: {f.name} ({len(imgs)} pages). List the steel bill of material.",
                        SCHEMA, f"vision takeoff {inquiry} {f.name[:40]}", max_output=32000, images=imgs,
                        effort="medium")
        usd += info["usd"]
        notes += [f"{f.name}: {u}" for u in ans["unclear"]]
        units = max(int(ans.get("units") or 1), 1)
        for it in ans["items"]:
            w = kg(it["section"], it["material"], it["length_mm"], it["width_mm"], it["qty"])
            rows.append({"file": f.name, "units": units, **it, "kg_one_unit": round(w, 1) if w else None,
                         "kg_all_units": round(w * units, 1) if w else None})
        print(f"{f.name}: {len(ans['items'])} members, units {units}, USD {info['usd']:.4f}"
              f"{' (cached)' if info.get('cached') else ''}")
    d = pd.DataFrame(rows)
    out = Path(f"data/interim/vision_takeoff_{inquiry}.csv")
    d.to_csv(out, index=False)
    print(f"\n{len(d)} members, {d['kg_one_unit'].notna().sum()} weighed; steel one unit each "
          f"{d['kg_one_unit'].sum():,.0f} kg, all units {d['kg_all_units'].sum():,.0f} kg; AI USD {usd:.4f}")
    for n in notes[:15]:
        print("  unclear:", n)
    print(out)


if __name__ == "__main__":
    main(*sys.argv[1:])
