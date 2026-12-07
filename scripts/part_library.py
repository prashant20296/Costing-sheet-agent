"""Part library: one row per part number, with what earlier jobs used for it."""
import sys
from pathlib import Path

import pandas as pd

from costing_agent.curation import excluded, load_curation, part_overrides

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

# 5. a person's decision overrides the data, but stays flagged so nobody mistakes it for a clean value
lib["best_thick_mm"] = lib["thick_mm"].where(lib["thick_ok"])
lib["flag"] = ""
for part, o in part_overrides().items():
    m = lib["part_no"] == part
    if "thick_mm" in o:
        lib.loc[m, "best_thick_mm"] = str(o["thick_mm"])
    lib.loc[m, "flag"] = "manual: " + o["note"]
lib.to_csv(OUT, index=False)

seen_twice = lib[lib["lines"] > 1]
print(len(boq), "lines with a part no;", len(lib), "parts;", len(seen_twice), "seen more than once")
print("thickness agrees:", seen_twice["thick_ok"].sum(), "| size agrees:", seen_twice["size_ok"].sum())
print("\nParts that disagree:")
print(seen_twice[~seen_twice["thick_ok"] | ~seen_twice["size_ok"]]
      [["part_no", "thick_mm", "size_lxw", "best_size", "size_from", "size_from_won"]].to_string(index=False))
print("\nbest size from a won job:", lib["size_from_won"].sum(), "of", len(lib), "parts")
print("\nwritten:", OUT)