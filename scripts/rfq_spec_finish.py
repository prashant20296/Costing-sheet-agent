"""Finish wording (galvanizing, painting ...) in the customer's own text PDFs: specs, data sheets, RFQ letters.

Drawing notes alone miss it when the drawings are scans (12481: the spec says 'hot dipped galvanized according to
... Painting and Coating of New Equipment' and the costing priced painting). Only files the manifest marks as
customer input are read, never UEM's own offers or costings.

usage: python scripts/rfq_spec_finish.py [MANIFEST_DIR] [OUT_CSV]
writes one row per sentence: inquiry_id, file, sentence
"""
import sys
from pathlib import Path

import pandas as pd

from costing_agent.pdf_drawing import spec_finish_lines

MAN = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages/pkg8/manifest")
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/rfq_spec_finish_pkg8.csv")

files = pd.read_csv(MAN / "manifest_files.csv", dtype=str)
inqs = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
files = files[(files["role"] == "customer_input") & (files["ext"].str.lower() == ".pdf")]

rows, read, failed = [], 0, 0
for f in files.itertuples(index=False):
    path = Path(inqs.loc[f.inquiry_id, "local_path"]) / f.rel_path
    try:
        lines = spec_finish_lines(path)
        read += 1
    except Exception as e:                                    # damaged / encrypted PDF: skip, count it
        failed += 1
        print(f"skip {f.inquiry_id} {f.name}: {type(e).__name__}")
        continue
    rows += [{"inquiry_id": f.inquiry_id, "file": f.name, "sentence": s} for s in lines]

out = pd.DataFrame(rows, columns=["inquiry_id", "file", "sentence"])
out.to_csv(OUT, index=False)
print(f"{read} customer PDFs read ({failed} failed): {len(out)} finish sentences in "
      f"{out['inquiry_id'].nunique()} inquiries -> {OUT}")
