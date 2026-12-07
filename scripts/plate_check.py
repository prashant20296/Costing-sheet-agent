"""Plate lines in every parsed BOQ: does the thickness in the text match the unit weight?"""
import re
from pathlib import Path

import pandas as pd

BATCH = Path("data/interim/batch_pkg8")
DENSITY = {"steel": 7.85, "aluminium": 2.70}      # kg per m2 for each mm of thickness

boq = pd.concat([pd.read_csv(f).assign(inquiry_id=f.parent.name) for f in BATCH.glob("*/*_boq_lines.csv")],
                ignore_index=True)
boq["uom"] = boq["uom"].fillna("").str.upper().str.strip(". ")
plates = boq[boq["uom"].eq("M2") & boq["description"].str.contains(r"\bpl", case=False, na=False)].copy()

plates["text_mm"] = plates["description"].str.extract(r"(\d+(?:\.\d+)?)\s*mm", flags=re.I)[0].astype(float)
plates["metal"] = plates["material"].fillna("").str.contains(r"al|6061|6063|6082", case=False).map(
    {True: "aluminium", False: "steel"})
plates["weight_mm"] = (plates["unit_weight"] / plates["metal"].map(DENSITY)).round(1)
plates["agrees"] = (plates["weight_mm"] - plates["text_mm"]).abs() <= 0.25

print(len(plates), "plate lines;", plates["agrees"].sum(), "agree;", (~plates["agrees"]).sum(), "disagree\n")
bad = plates[~plates["agrees"]]
print(bad.groupby(["inquiry_id", "metal", "text_mm", "weight_mm"]).size().rename("lines").to_string())