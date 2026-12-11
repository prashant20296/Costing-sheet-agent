"""Read every customer PDF drawing of a package: parts lists, grades, finish, thickness notes.

usage: python scripts/rfq_drawings.py [MANIFEST_DIR] [OUT_PREFIX] [--ocr]
--ocr: read scanned pages with local OCR (ocr.py, RapidOCR; slow: ~15 s per page)
writes <OUT_PREFIX>_drawings.csv (one row per PDF) and <OUT_PREFIX>_lines.csv (parts-list lines),
and checks drawing lines against the Excel need lines (rfq_need.py) where both exist.
"""
import sys
import time
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from costing_agent.pdf_drawing import read_drawing
from costing_agent.rfq_bom import is_uem_file, to_rows

OCR = "--ocr" in sys.argv
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
MAN = Path(ARGS[0] if len(ARGS) > 0 else "data/interim/manifest_pkg8")
OUT = ARGS[1] if len(ARGS) > 1 else "data/interim/rfq_drawings_pkg8"

inq = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
files = pd.read_csv(MAN / "manifest_files.csv", dtype=str)
pdfs = files[(files["role"] == "customer_input") & (files["ext"] == ".pdf")
             & files["label"].isin(["drawing", "typicals_drawing"]) & ~files["rel_path"].map(is_uem_file)]

infos, lines = [], []
t0 = time.time()
for _, f in pdfs.iterrows():
    path = Path(inq.loc[f["inquiry_id"], "local_path"]) / f["rel_path"]
    try:
        info, got = read_drawing(path, f["rel_path"], ocr=OCR)
        row = {k: v for k, v in asdict(info).items() if k != "ocr_text"}      # OCR text is kept elsewhere
        infos.append({"inquiry_id": f["inquiry_id"], **row, "flags": "; ".join(info.flags)})
        lines += [{"inquiry_id": f["inquiry_id"], **r} for r in to_rows(got)]
    except Exception as e:
        why = "empty file (0 bytes)" if path.is_file() and path.stat().st_size == 0 else f"error: {type(e).__name__}"
        infos.append({"inquiry_id": f["inquiry_id"], "file": f["rel_path"], "flags": why})
    print(f"{f['inquiry_id']} {Path(f['rel_path']).name[:60]}: {infos[-1].get('lines', 0)} lines", flush=True)

I, L = pd.DataFrame(infos), pd.DataFrame(lines)
I.to_csv(f"{OUT}_drawings.csv", index=False)
L.to_csv(f"{OUT}_lines.csv", index=False)
print(f"\n{len(I)} PDFs, {I['inquiry_id'].nunique()} inquiries, {time.time() - t0:.0f} s")
kind = pd.Series("text, no parts list", index=I.index)
kind[I["lines"].fillna(0) > 0] = "text + parts list read"
kind[(I["text_pages"].fillna(0) == 0) & (I["scan_pages"].fillna(0) > 0)] = "scanned (needs OCR / AI)"
kind[I["flags"].fillna("").str.startswith("error")] = "error"
kind[I["flags"].fillna("").str.startswith("empty")] = "empty file (0 bytes)"
print(kind.value_counts().to_string())
print("inquiries with a parts list read from PDF:", I.loc[I["lines"].fillna(0) > 0, "inquiry_id"].nunique())
print("PDFs with a material grade found:", (I["grades"].fillna("") != "").sum(),
      "| finish found:", (I["finishes"].fillna("") != "").sum(), "| thickness note:", (I["thk_notes"].fillna("") != "").sum())
if len(L):
    for c in ("part_no", "qty", "thickness_mm", "material"):
        print(f"  lines with {c}: {L[c].notna().mean():.0%}")

# where the same inquiry also has an Excel BOM: do drawing and Excel agree?
need = Path("data/interim/rfq_need_pkg8_need.csv")
if len(L) and need.is_file():
    N = pd.read_csv(need, dtype=str)
    D = L.dropna(subset=["part_no"]).drop_duplicates(["inquiry_id", "part_no"])
    m = D.merge(N, on=["inquiry_id", "part_no"], suffixes=("_pdf", "_xl"))
    for c in ("thickness_mm",):
        both = m.dropna(subset=[f"{c}_pdf", f"{c}_xl"])
        agree = (both[f"{c}_pdf"].astype(float) - both[f"{c}_xl"].astype(float)).abs() < 0.6
        print(f"PDF vs Excel BOM, same part: {len(m)} parts; thickness agrees {agree.sum()} of {len(both)}")
    m.to_csv(f"{OUT}_vs_excel.csv", index=False)
