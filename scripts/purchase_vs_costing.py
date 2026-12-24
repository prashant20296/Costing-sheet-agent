"""What we paid suppliers against what the costings priced.

Steel (plate, sheet, sections): AED/kg from our purchase orders, kg worked out
from the size in the PO line (L x W x t for plate and sheet; standard tables for
UPN / HEA / pipe; angle and box section formulas), against the costings'
AED/kg for the same kind and material in the same year.
Fittings, flanges, bolts: unit price per (kind, material, size) against the
costings' unit price for the same key.

Lines above AED 100,000 or with AED/kg outside 1-120 are left out and listed
as misreads to check.

Output (local only): data/interim/purchase_vs_costing.csv, and a "vs costing"
sheet added to outputs/purchase_price_list.xlsx.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from costing_agent.item_rates import load_library  # noqa: E402
from costing_agent.steel_tables import standard_kg_per_m  # noqa: E402

NUMS = re.compile(r"(\d+(?:\.\d+)?)")


def mm(v: float, text: str) -> float:
    return v * 1000 if v < 20 and re.search(r"mtr|\bm\b|'", text, re.I) else v


def po_kg(desc: str, kind: str, material: str) -> float | None:
    d = str(desc)
    dens = 7.95 if material == "stainless" else 7.85
    if kind == "plate":
        feet = re.search(r"(\d+)\s*'\s*x\s*(\d+)\s*'", d, re.I)
        thick = re.search(r"(\d+(?:\.\d+)?)\s*mm", d, re.I)
        if feet and thick:
            return int(feet.group(1)) * 304.8 * int(feet.group(2)) * 304.8 * float(thick.group(1)) * dens * 1e-6
        n = [float(x) for x in NUMS.findall(re.sub(r"(?i)\b(?:SS|S|A|GR\.?)\s*\d{3}\w*|316L?|304L?", " ", d))]
        if len(n) >= 3:
            L, W, t = sorted(n[:3], reverse=True)[:3]
            L, W = mm(L, d), mm(W, d)
            return L * W * t * dens * 1e-6
        return None
    if kind == "section":
        std = standard_kg_per_m(d)
        length = re.search(r"(\d+(?:\.\d+)?)\s*m(?:tr|trs)?(?![a-z])", d, re.I)
        L = float(length.group(1)) if length else 6.0
        if std:
            return std[0] * L
        n = [float(x) for x in NUMS.findall(d)]
        if re.search(r"angle", d, re.I) and len(n) >= 3:
            a, b, t = n[:3]
            return (a + b - t) * t * 7.85e-3 * L
    return None


def main() -> None:
    po = pd.read_csv("data/interim/supplier_po_lines.csv", dtype={"so": str})
    po = po[po["currency"].fillna("AED") == "AED"].copy()
    po = po.drop_duplicates(["so", "description", "qty", "unit_price"])   # a PO and its revision
    po["year"] = pd.to_datetime(po["date"], errors="coerce").dt.year
    po["misread"] = po["total"] > 100_000
    po["kg"] = [po_kg(d, k, m) if u and str(u).lower().startswith("no") else None
                for d, k, m, u in zip(po.description, po.kind, po.material, po.uom)]
    po["per_kg"] = po["unit_price"] / po["kg"]
    po.loc[~po["per_kg"].between(1, 120), "per_kg"] = None

    lib = load_library(sorted(Path("data/interim/packages").glob("pkg*/batch")))
    meta = []
    for d in sorted(Path("data/interim/packages").glob("pkg*/manifest/manifest_inquiries.csv")):
        meta.append(pd.read_csv(d, dtype=str, usecols=["inquiry_id", "year"]))
    years = pd.concat(meta).drop_duplicates("inquiry_id").set_index("inquiry_id")["year"]
    lib["year"] = pd.to_numeric(lib["job"].map(years), errors="coerce")

    out = []
    steel = po[po["per_kg"].notna() & ~po["misread"]]
    for (kind, mat), g in steel.groupby(["kind", "material"]):
        c = lib[(lib["kind"] == kind) & (lib["mat"] == mat) & lib["per_kg"].notna()]
        c_recent = c[c["year"] >= 2024]
        out.append({"what": f"{kind} {mat} AED/kg", "po_lines": len(g), "po_median": round(g["per_kg"].median(), 2),
                    "po_range": f"{g['per_kg'].min():.1f}-{g['per_kg'].max():.1f}",
                    "costing_lines": len(c_recent), "costing_median": round(c_recent["per_kg"].median(), 2) if len(c_recent) else None,
                    "costing_median_all_years": round(c["per_kg"].median(), 2) if len(c) else None})
    fit = po[po["kind"].isin(["flange", "elbow", "tee", "reducer", "coupling", "bolt", "pipe", "cap", "valve"])
             & ~po["misread"] & po["unit_price"].notna()].copy()
    for (kind, mat, size), g in fit.groupby(["kind", "material", "size_in"], dropna=False):
        if pd.isna(size):
            continue
        c = lib[(lib["kind"] == kind) & (lib["mat"] == mat) & (lib["size_in"] == size) & lib["unit_price"].notna()]
        c = c[c["year"] >= 2023]
        if len(c) < 2:
            continue
        out.append({"what": f'{kind} {mat} {size:g}" each', "po_lines": len(g), "po_median": round(g["unit_price"].median(), 2),
                    "po_range": f"{g['unit_price'].min():.0f}-{g['unit_price'].max():.0f}",
                    "costing_lines": len(c), "costing_median": round(c["unit_price"].median(), 2),
                    "costing_median_all_years": None})
    res = pd.DataFrame(out)
    res["costing_over_po"] = (res["costing_median"] / res["po_median"]).round(2)
    res.to_csv("data/interim/purchase_vs_costing.csv", index=False)
    mis = po[po["misread"]][["so", "po_file", "description", "uom", "qty", "unit_price", "total"]]
    xl = Path("outputs/purchase_price_list.xlsx")
    if xl.exists():
        with pd.ExcelWriter(xl, engine="openpyxl", mode="a", if_sheet_exists="replace") as xw:
            res.to_excel(xw, sheet_name="vs costing", index=False)
            mis.to_excel(xw, sheet_name="check - misread", index=False)
            po.to_excel(xw, sheet_name="PO lines", index=False)
    pd.set_option("display.width", 250)
    print(res.to_string(index=False))
    print(f"\n{len(mis)} lines over AED 100k left out to check; steel lines with AED/kg: {len(steel)}")


if __name__ == "__main__":
    main()
