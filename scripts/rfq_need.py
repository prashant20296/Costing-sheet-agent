"""Read every customer Excel BOM/MTO of a package into need lines, and check them against our costing.

usage: python scripts/rfq_need.py [MANIFEST_DIR] [BATCH_DIR] [OUT_PREFIX]
writes <OUT_PREFIX>_lines.csv (one row per need line), _files.csv (per file), _check.csv (vs costing BOQ)
"""
import sys
from pathlib import Path

import pandas as pd

from costing_agent.rfq_bom import is_uem_file, read_bom, to_rows

# defaults = the SharePoint copy (all packages); data/interim/manifest_pkg8 is the older D: copy, where the
# 12686 weightage workbook is 'check', not customer input, so 12686 loses its need lines (seen 15 Dec)
MAN = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages/pkg8/manifest")
BATCH = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/packages/pkg8/batch")
OUT = sys.argv[3] if len(sys.argv) > 3 else "data/interim/rfq_need_pkg8"

inq = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
files = pd.read_csv(MAN / "manifest_files.csv", dtype=str)
xl = files[(files["role"] == "customer_input") & files["ext"].isin([".xlsx", ".xlsm"])]

lines, per_file = [], []
for _, f in xl.iterrows():
    uem = is_uem_file(f["rel_path"])
    rec = {"inquiry_id": f["inquiry_id"], "file": f["rel_path"], "label": f["label"], "uem_file": uem}
    if uem:
        per_file.append({**rec, "status": "skipped: UEM's own file"})
        continue
    try:
        got = read_bom(Path(inq.loc[f["inquiry_id"], "local_path"]) / f["rel_path"], f["rel_path"])
    except Exception as e:
        per_file.append({**rec, "status": f"error: {type(e).__name__}"})
        continue
    rows = [{"inquiry_id": f["inquiry_id"], **r} for r in to_rows(got)]
    lines += rows
    df = pd.DataFrame(rows)
    per_file.append({**rec, "status": "read" if rows else "no BOM table found", "lines": len(rows),
                     "sheets": df["sheet"].nunique() if rows else 0,
                     **({f"with_{c}": int(df[c].notna().sum()) for c in
                         ("qty", "thickness_mm", "length_mm", "part_no", "kind")} if rows else {})})

L = pd.DataFrame(lines)
F = pd.DataFrame(per_file)
# a sheet found identically in 2+ different files of one RFQ (same name, same support tags) is a shared
# template or an earlier lot copied along, not this RFQ's scope ('LOT-1' / 'Sheet1' in 12599's three files)
L["template_sheet"] = False
if "block" in L.columns:
    sig = (L.dropna(subset=["block"]).groupby(["inquiry_id", "file", "sheet"])["block"]
           .apply(lambda b: "|".join(sorted(set(b)))).reset_index(name="tags"))
    dup = sig.groupby(["inquiry_id", "sheet", "tags"])["file"].transform("nunique") >= 2
    copies = sig[dup & sig["file"].map(lambda f: "copy" not in str(f).lower())]
    # copies of the same file (a 'wetransfer' re-send) are not templates: they hold the same scope
    keep_one = copies.groupby(["inquiry_id", "sheet", "tags"])["file"].transform(
        lambda f: f.str.replace(r"^.*[\/]", "", regex=True).nunique() >= 2)
    tmpl = copies[keep_one][["inquiry_id", "file", "sheet"]]
    if len(tmpl):
        mark = L.set_index(["inquiry_id", "file", "sheet"]).index.isin(tmpl.set_index(["inquiry_id", "file", "sheet"]).index)
        L.loc[mark, "template_sheet"] = True
        for (inq, sh), g in tmpl.groupby(["inquiry_id", "sheet"]):
            print(f"{inq}: sheet '{sh}' is identical in {g['file'].nunique()} files: treated as template, left out")
L.to_csv(f"{OUT}_lines.csv", index=False)
L = L[~L["template_sheet"]]
F.to_csv(f"{OUT}_files.csv", index=False)
print(F["status"].str.split(":").str[0].value_counts().to_string(), "\n")
print(len(L), "need lines from", L["inquiry_id"].nunique(), "inquiries")
for c in ("qty", "thickness_mm", "length_mm", "part_no", "kind"):
    print(f"  with {c}: {L[c].notna().sum()} ({L[c].notna().mean():.0%})")
print(L["kind"].value_counts(dropna=False).to_string())

# customer need: one row per inquiry + item (part no, else description + size); the same item shows up on
# several sheets and in copies of a file. Keep the line with the most filled fields, fill gaps from the others.
VALS = ["description", "profile", "material", "qty", "unit", "length_mm", "width_mm", "thickness_mm",
        "unit_weight_kg", "total_weight_kg", "kind", "size_text", "block", "sets", "spec_material", "spec_finish"]
for c in ("block", "sets", "spec_material", "spec_finish"):
    if c not in L.columns:
        L[c] = None
# an item is the same item only within the same block (support type): the angle of type A/B-1 is not B-2's
L["key"] = L["part_no"].fillna(L["description"].fillna("") + " | " + L["size_text"].fillna(""))     + " @ " + L["block"].fillna("")
L["filled"] = L[VALS].notna().sum(axis=1)
L["total_qty"] = L["sources"].fillna("").str.contains("qty:total col")   # an order total beats per-system lines
L = L.sort_values(["inquiry_id", "key", "total_qty", "filled"], ascending=[True, True, False, False])
need = L.groupby(["inquiry_id", "key"], sort=False).agg(
    part_no=("part_no", "first"), **{c: (c, "first") for c in VALS},
    seen_in=("file", lambda s: len(set(s))), source=("file", "first"), sheet=("sheet", "first"), row=("row", "first"),
).reset_index().drop(columns="key")
need.to_csv(f"{OUT}_need.csv", index=False)
print(f"\ncustomer need: {len(need)} distinct items in {need['inquiry_id'].nunique()} inquiries "
      f"(from {len(L)} lines); with thickness {need['thickness_mm'].notna().mean():.0%}, qty {need['qty'].notna().mean():.0%}")

# check against what the estimator priced: same part no -> same thickness?
boq = []
for p in BATCH.glob("*/*_boq_lines.csv"):
    b = pd.read_csv(p, dtype={"part_no": str})
    boq.append(b.assign(inquiry_id=p.parent.name))
boq = pd.concat(boq, ignore_index=True)
DENS = 7.85
boq = boq[boq["part_no"].notna()].copy()
is_m2 = boq["uom"].fillna("").str.upper().str.strip(". ").eq("M2")
boq.loc[is_m2, "est_thick"] = (boq["unit_weight"] / DENS).round(1)
need = L[L["part_no"].notna()].copy()
need["part_key"] = need["part_no"].astype(str).str.replace(r"[LMS]$", "", regex=True)
chk = need.merge(boq[["inquiry_id", "part_no", "est_thick", "length", "width"]].rename(columns={"part_no": "part_key"}),
                 on=["inquiry_id", "part_key"], how="inner")
chk["thick_agrees"] = (chk["thickness_mm"] - chk["est_thick"]).abs() < 0.6
chk.to_csv(f"{OUT}_check.csv", index=False)
both = chk.dropna(subset=["thickness_mm", "est_thick"])
print(f"\nneed lines matched to a costed part (same inquiry, same part no): {len(chk)}")
print(f"thickness from RFQ vs estimate: {both['thick_agrees'].sum()} agree, {(~both['thick_agrees']).sum()} differ")
