"""Trial: bill-of-material tables drawn as lines on vector drawings, read by Azure Document Intelligence.

Skid fabrication drawings (SFD) carry a BOM table (item, description, size, material, length, qty, weight) whose
text is drawn as outlines, so the PDF text layer and the plain RFQ reader see nothing. Each page is rendered at
300 dpi and read with Layout (USD 0.016 a page, booked in data/interim/azure_spend.csv before each call, cached).

usage: python scripts/trial_di_drawings.py <folder> <inquiry> [file-name regex]
Output (local): data/interim/di_drawing_bom_<inquiry>.csv
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from costing_agent.azure_di import analyze, table_rows  # noqa: E402

PNG = Path("data/interim/drawing_png")
HEAD = {"item": r"^item|^s\.?\s*no|^sr", "desc": r"desc", "size": r"^size|section|profile", "mat": r"mat|moc|grade",
        "length": r"leng|^l\b", "qty": r"^qty|quant|nos", "weight": r"weight|wt|kg"}


def num(v):
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?", str(v or "").replace(",", ""))
    return float(m.group()) if m else None


def bom_rows(rows: list[tuple]) -> list[dict]:
    """Rows under a header that names description and qty."""
    out, cols = [], None
    for r in rows:
        cells = [str(c or "").strip().lower().replace(" ", "") for c in r]
        if cols is None:
            if any(re.search(HEAD["desc"], c) for c in cells) and any(re.search(HEAD["qty"], c) for c in cells):
                cols = {k: next((i for i, c in enumerate(cells) if re.search(rx, c)), None) for k, rx in HEAD.items()}
            continue
        get = lambda k: r[cols[k]] if cols.get(k) is not None and cols[k] < len(r) else None  # noqa: E731
        desc, qty = get("desc"), num(get("qty"))
        if not desc or qty is None or str(desc).strip().upper().startswith(("ITEM", "BILL OF")):
            continue
        out.append({"item": get("item"), "description": str(desc), "size": get("size"), "material": get("mat"),
                    "length_mm": num(get("length")), "qty": qty, "weight_kg": num(get("weight"))})
    return out


def main(folder: str, inquiry: str, pattern: str = r"SFD|GAD|tank") -> None:
    files = sorted(p for p in Path(folder).rglob("*.pdf") if re.search(pattern, p.name, re.I))
    rows, pages, paid = [], 0, 0
    for f in files:
        with pymupdf.open(f) as d:
            for i, page in enumerate(d):
                png = PNG / inquiry / f"{f.stem[:60]}_p{i + 1}.png"
                png.parent.mkdir(parents=True, exist_ok=True)
                if not png.exists():
                    page.get_pixmap(dpi=300).save(str(png))
                data, cached = analyze(png)
                pages += 1
                paid += not cached
                for _pg, t in table_rows(data):
                    for b in bom_rows(t):
                        rows.append({"file": f.name, "page": i + 1, **b})
        print(f"{f.name}: {sum(r['file'] == f.name for r in rows)} BOM rows")
    d = pd.DataFrame(rows).drop_duplicates()
    out = Path(f"data/interim/di_drawing_bom_{inquiry}.csv")
    d.to_csv(out, index=False)
    print(f"\n{pages} pages ({paid} paid, USD {paid * 0.016:.2f}); {len(d)} BOM rows, weight given on "
          f"{d['weight_kg'].notna().sum()}; total {d['weight_kg'].sum():,.0f} kg")
    print(d.groupby("file")["weight_kg"].agg(["count", "sum"]).round(0).to_string())
    print(out)


if __name__ == "__main__":
    main(*sys.argv[1:])
