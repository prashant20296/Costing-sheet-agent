"""Steel bought for a won job (project BOM) against the estimator's take-off.

Project BOMs sit in "02. Project/05. Project BOM" of the order folder.  Each row is
an item with a size and a quantity in Nos or Mtr.  We work out kg for the
structural items (UPN / HEA / IPE sections, angles, box and square tube, flat bar,
plates and sheets, pipe) and add up per order; tubing, E&I and fastener BOMs
are counted as lines only.  The estimate is the costing's BOQ lines
(data/interim/packages/pkg2/batch/<inq>/<inq>_boq_lines.csv), total_weight_kg.

Output (local only): data/interim/orders/order_bom_vs_estimate.csv and _lines.csv
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from costing_agent.steel_tables import standard_kg_per_m  # noqa: E402

ROOT = Path("D:/Costing_sheet/sharepoint/Orders")
OUT = Path("data/interim/orders")
BATCH = Path("data/interim/packages/pkg2/batch")
ORDERS = {"2317": 13735, "2235": 12857, "2051": 11722, "1890": 11735, "1853": 11911, "1852": 11911,
          "1845": 11856, "1839": 11840}
NUMS = re.compile(r"(\d+(?:\.\d+)?)")
LEN_M = re.compile(r"(\d+(?:\.\d+)?)\s*m(?:tr|trs|eter|etre)?s?\b", re.I)


def dens(spec: str) -> float:
    return 7.95 if re.search(r"\bss\b|316|304|stainless", spec, re.I) else 7.85


def kg_per_m(desc: str, size: str) -> float | None:
    text = f"{desc} {size}"
    std = standard_kg_per_m(text if "pipe" in desc.lower() else size) or standard_kg_per_m(text)
    if std:
        return std[0]
    n = [float(x) for x in NUMS.findall(re.sub(LEN_M, " ", size))]
    d = desc.lower()
    if "angle" in d and len(n) >= 3:
        a, b, t = n[:3]
        return (a + b - t) * t * 7.85e-3
    if re.search(r"tube|rhs|shs|box", d) and len(n) >= 3:
        a, b, t = n[:3]
        return (2 * a + 2 * b - 4 * t) * t * 7.85e-3
    if "flat" in d and len(n) >= 2:
        return n[0] * n[1] * 7.85e-3
    return None


def row_kg(desc: str, spec: str, size: str, unit: str, qty: float) -> tuple[float | None, str]:
    d = desc.lower()
    if re.search(r"cpvc|upvc|\bpvc\b|\bpe\b|hdpe|\bpp\b|grp|frp|ptfe|polycarbonate|acrylic", f"{spec} {desc}", re.I):
        return None, "non-metal"
    if re.search(r"plate|sheet", d) and "grat" not in d:
        n = [float(x) for x in NUMS.findall(size)]
        if len(n) >= 3:
            L, W, t = n[:3]
            if re.search(r"\d\s*mtr", size, re.I):        # "2 Mtr X 6 Mtr X 3 mm"
                L, W = (v * 1000 if v < 20 else v for v in (L, W))
            return L * W * t * dens(spec) * 1e-6 * qty, "plate"
        return None, "plate"
    k = kg_per_m(desc, size)
    if k is None:
        return None, "other"
    if re.search(r"^m", unit.strip(), re.I):          # Mtr
        length = qty
    else:                                             # Nos of bars: length from the size text, else 6 m
        m = LEN_M.search(size)
        length = qty * (float(m.group(1)) if m else 6.0)
    return k * length * dens(spec) / 7.85, "section"


def read_bom(path: Path) -> list[dict]:
    """The BOM table of the file: of several sheets (revisions, copies) the one
    with the most lines that have a weight."""
    try:
        sheets = pd.read_excel(path, sheet_name=None, header=None)
    except Exception:  # noqa: BLE001
        return []
    best: list[dict] = []
    for name, df in sheets.items():
        rows = read_sheet(name, df, path)
        if sum(r["kg"] is not None for r in rows) > sum(r["kg"] is not None for r in best) or not best:
            best = rows
    return best


def read_sheet(name, df, path: Path) -> list[dict]:
    rows: list[dict] = []
    if True:
        hdr = None
        for i in range(min(15, len(df))):
            vals = [str(v).strip().lower() for v in df.iloc[i].tolist()]
            if any("description" in v for v in vals) and any(v.startswith("size") for v in vals):
                hdr = i
                break
        if hdr is None:
            return rows
        cols = [str(v).strip().lower() for v in df.iloc[hdr].tolist()]

        def col(*keys):
            for k in keys:
                for j, c in enumerate(cols):
                    if c.startswith(k):
                        return j
            return None
        cd, cs, cz, cu, cq = col("item desc", "description"), col("spec", "material"), col("size"), col("unit", "uom"), col("total qty", "qty")
        for r in df.iloc[hdr + 1:].itertuples(index=False):
            desc = str(r[cd]) if cd is not None and pd.notna(r[cd]) else ""
            q = pd.to_numeric(r[cq], errors="coerce") if cq is not None else None
            if (q is None or pd.isna(q)) and cu is not None and cq is not None and cq > cu + 1:
                q = pd.to_numeric(r[cu + 1], errors="coerce")   # qty in a column before "Total Qty"
            if not desc or desc.lower().startswith(("prepared", "notes", "designation")) or pd.isna(q):
                continue
            spec = str(r[cs]) if cs is not None and pd.notna(r[cs]) else ""
            size = str(r[cz]) if cz is not None and pd.notna(r[cz]) else ""
            unit = str(r[cu]) if cu is not None and pd.notna(r[cu]) else ""
            kg, kind = row_kg(desc, spec, size, unit, float(q))
            rows.append({"file": path.name, "sheet": name, "description": desc, "spec": spec, "size": size,
                         "unit": unit, "qty": float(q), "kind": kind, "kg": kg})
    return rows


def latest(files: list[Path]) -> list[Path]:
    """One file per BOM number (…-01, -02): highest rev, skip copies."""
    best: dict[str, tuple[int, Path]] = {}
    for f in sorted(files, key=lambda f: "copy" in f.stem.lower()):   # copies only as a fallback
        m = re.search(r"BOM[-_ ]*(?:UEM[-_ ]*)?\d{4}[-_ ]*(\d{2})", f.stem, re.I)
        key = m.group(1) if m else f.stem
        rev = re.search(r"rev\.?\s*0*(\d+)", f.stem, re.I)
        r = (int(rev.group(1)) if rev else 0) - (100 if "copy" in f.stem.lower() else 0)
        if key not in best or r >= best[key][0]:
            best[key] = (r, f)
    return [v[1] for v in best.values()]


def estimate(inq: int) -> tuple[float, int]:
    f = BATCH / str(inq) / f"{inq}_boq_lines.csv"
    if not f.exists():
        return float("nan"), 0
    b = pd.read_csv(f)
    b = b[~b["sheet"].astype(str).str.contains(r"sheet\d|summary|old|\(2\)", case=False, regex=True)]
    return float(pd.to_numeric(b["total_weight_kg"], errors="coerce").sum()), len(b)


def main() -> None:
    lines, out = [], []
    for so, inq in ORDERS.items():
        files = [p for p in (ROOT / so).rglob("*.xls*") if "bom" in str(p).lower() and "06. Purchase" not in str(p)]
        files = latest(files)
        rows = [dict(r, so=so) for f in files for r in read_bom(f)]
        lines += rows
        d = pd.DataFrame(rows)
        bom_kg = d["kg"].sum() if len(d) else 0.0
        est_kg, est_lines = estimate(inq)
        out.append({"so": so, "inq": inq, "bom_files": len(files), "bom_lines": len(d),
                    "bom_lines_with_kg": int(d["kg"].notna().sum()) if len(d) else 0,
                    "bom_steel_kg": round(bom_kg), "est_lines": est_lines, "est_steel_kg": round(est_kg) if est_kg == est_kg else None,
                    "bom_over_est": round(bom_kg / est_kg, 2) if est_kg and est_kg == est_kg else None})
    pd.DataFrame(lines).to_csv(OUT / "order_bom_vs_estimate_lines.csv", index=False)
    res = pd.DataFrame(out)
    res.to_csv(OUT / "order_bom_vs_estimate.csv", index=False)
    print(res.to_string(index=False))


if __name__ == "__main__":
    main()
