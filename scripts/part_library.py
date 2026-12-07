"""Part library: one row per part number, with what earlier jobs used for it."""
import sys
from pathlib import Path

import pandas as pd

from costing_agent.curation import excluded, load_curation, part_overrides
from costing_agent.rules import blank_from_net, fmt_size, load_rules, net_from_blank, parse_size

BATCH = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/batch_pkg8")
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/part_library_pkg8.csv")
DENSITY = {"steel": 7.85, "aluminium": 2.70}      # kg per m2 for each mm of thickness

# 1. every BOQ line with a part number (read as text, so a leading 0 survives)
boq = pd.concat([pd.read_csv(f, dtype={"part_no": str}).assign(inquiry_id=f.parent.name)
                 for f in BATCH.glob("*/*_boq_lines.csv")], ignore_index=True)
boq = boq[boq["part_no"].notna() & ~boq["inquiry_id"].isin(excluded(load_curation()))]
boq = boq[boq["part_no"].str.fullmatch(r"\d{6,9}(?:[_-]\d{1,2})?")].copy()   # drop drawing marks like M1, PL3

# 2. thickness from weight (plate lines priced per m2); size with the long side first
boq["metal"] = boq["material"].fillna("").str.contains(r"al|6061|6063|6082", case=False).map(
    {True: "aluminium", False: "steel"})
is_m2 = boq["uom"].fillna("").str.upper().str.strip(". ").eq("M2")
boq.loc[is_m2, "thick_mm"] = (boq["unit_weight"] / boq["metal"].map(DENSITY)).round(1)
big = boq[["length", "width"]].max(axis=1).round(3)      # 0.7 x 0.13 and 0.13 x 0.7 are the same blank
small = boq[["length", "width"]].min(axis=1).round(3)
boq["size"] = big.astype(str) + " x " + small.astype(str)
boq["inq_no"] = boq["inquiry_id"].astype(int)

# 3. one row per part
def values(s):
    return " | ".join(sorted({str(v) for v in s.dropna()}))

lib = boq.groupby("part_no").agg(
    description=("description", lambda s: s.mode().iat[0]),
    material=("material", values),
    uom=("uom", values),
    thick_mm=("thick_mm", values),
    size_lxw=("size", values),
    unit_weight=("unit_weight", values),
    lines=("row", "size"),
    jobs=("inquiry_id", "nunique"),
    inquiries=("inquiry_id", values),
).reset_index()

# best size: from a won job (made, so ordered at standard size), else the most recent inquiry
won = pd.read_csv("data/interim/won_pkg8.csv", dtype={"inquiry_id": str})
boq = boq.merge(won, on="inquiry_id", how="left")
boq["won"] = boq["won"].fillna(False).astype(bool)
best = (boq.sort_values(["won", "inq_no"])
           .groupby("part_no")[["size", "inquiry_id", "won"]].last()
           .rename(columns={"size": "best_size", "inquiry_id": "size_from", "won": "size_from_won"}))
lib = lib.merge(best, on="part_no", how="left")

# 4. flags: a part seen more than once must agree with itself
lib["thick_ok"] = ~lib["thick_mm"].str.contains("|", regex=False)
lib["size_ok"] = ~lib["size_lxw"].str.contains("|", regex=False)

# 5. final values, by source priority (estimating_rules.toml):
#    thickness: order BOM > manual override > estimates (only if they agree)
#    size:      order BOM net size (+ allowance = blank) > estimate size (already a blank; net = minus allowance)
rules = load_rules()
lib["best_thick_mm"], lib["thick_source"] = lib["thick_mm"].where(lib["thick_ok"]), "estimate"
lib.loc[~lib["thick_ok"], "thick_source"] = "estimates disagree"
lib["flag"] = ""
for part, o in part_overrides().items():
    m = lib["part_no"] == part
    if "thick_mm" in o:
        lib.loc[m, ["best_thick_mm", "thick_source"]] = [str(o["thick_mm"]), "manual"]
    lib.loc[m, "flag"] = "manual: " + o["note"]

BOM = Path("data/interim/orders/order_bom_parts.csv")
bom = pd.read_csv(BOM, dtype=str) if BOM.is_file() else pd.DataFrame(columns=["part_no"])
lib = lib.merge(bom, on="part_no", how="left")
has_t = lib["bom_thick_mm"].notna() if "bom_thick_mm" in lib else pd.Series(False, index=lib.index)
if has_t.any():
    differs = has_t & (lib["best_thick_mm"].astype(str) != lib["bom_thick_mm"].astype(str))
    lib.loc[differs, "flag"] = (lib.loc[differs, "flag"] + "; estimate said "
                                + lib.loc[differs, "thick_mm"].astype(str) + " mm").str.lstrip("; ")
    lib.loc[has_t, ["best_thick_mm", "thick_source"]] = list(zip(lib.loc[has_t, "bom_thick_mm"],
                                                                ["order BOM"] * has_t.sum()))

net, blank, src = [], [], []
for b, e in zip(lib.get("bom_net_size", pd.Series(index=lib.index)), lib["best_size"]):
    b, e = parse_size(b), parse_size(e)
    if b:
        net.append(b); blank.append(blank_from_net(b, rules)); src.append("order BOM + allowance")
    elif e:
        net.append(net_from_blank(e, rules)); blank.append(e); src.append("estimate")
    else:
        net.append(None); blank.append(None); src.append("")
lib["net_size"], lib["blank_size"], lib["size_source"] = [fmt_size(x) for x in net], [fmt_size(x) for x in blank], src

# blank weight per piece: L x W (m) x t (mm) x density (kg/m2 per mm) -> kg
dens = boq.groupby("part_no")["metal"].agg(lambda s: s.mode().iat[0]).map(DENSITY)
t = pd.to_numeric(lib["best_thick_mm"], errors="coerce")
area = pd.Series([x[0] * x[1] if x else None for x in blank], index=lib.index, dtype=float)
lib["blank_kg"] = (area * t * lib["part_no"].map(dens)).round(2)
lib.to_csv(OUT, index=False)

seen_twice = lib[lib["lines"] > 1]
print(len(boq), "lines with a part no;", len(lib), "parts;", len(seen_twice), "seen more than once")
print("thickness agrees:", seen_twice["thick_ok"].sum(), "| size agrees:", seen_twice["size_ok"].sum())
print("\nParts that disagree:")
print(seen_twice[~seen_twice["thick_ok"] | ~seen_twice["size_ok"]]
      [["part_no", "thick_mm", "size_lxw", "best_size", "size_from", "size_from_won"]].to_string(index=False))
print("\nbest size from a won job:", lib["size_from_won"].sum(), "of", len(lib), "parts")
print("\nwritten:", OUT)