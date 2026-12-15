"""Customer need from drawings (Azure Document Intelligence parts lists) for inquiries without an Excel BOM.

usage: python scripts/drawing_need.py [DRAWINGS_CSV] [MANIFEST_DIR]   (run from the repo root)
Uses only answers already in data/interim/azure_di (never spends free-tier pages): scanned PDFs read whole
(scripts/ocr_trial.py --azure-di), text PDFs page by page (scripts/di_text_trial.py). Rows are merged into
one line per item with the same rule as the Excel BOMs (rfq_bom.need_from_lines).
Writes data/interim/rfq_need_pkg8_drawings_need.csv (drawing need, all inquiries read) and
data/interim/rfq_need_pkg8_with_drawings_need.csv (the Excel need, plus drawing need where an inquiry has
no Excel need lines): the input for scripts/backtest_generator.py.
"""
import hashlib
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.azure_di import CACHE  # noqa: E402
from costing_agent.pdf_drawing import read_drawing, read_drawing_di_pages  # noqa: E402
from costing_agent.rfq_bom import need_from_lines, to_rows  # noqa: E402

DRW = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/rfq_drawings_pkg8_drawings.csv")
MAN = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/manifest_pkg8")
NEED = Path("data/interim/rfq_need_pkg8_need.csv")
SETS_IN_NAME = re.compile(r"(?:frame|support|structure|stand)s?\s+(\d{1,4})\s*(?:sets?|nos?\.?)\b", re.I)


def main():
    d = pd.read_csv(DRW, dtype={"inquiry_id": str})
    man = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
    seen, lines = set(), []
    for r in d.itertuples():
        path = Path(man.loc[r.inquiry_id, "local_path"]) / r.file
        h = hashlib.sha256(path.read_bytes()).hexdigest()
        if (r.inquiry_id, h) in seen:
            continue
        seen.add((r.inquiry_id, h))
        got = []
        if (CACHE / f"{h}.json").is_file():                      # scanned PDF read whole
            _, got = read_drawing(path, r.file, azure_di=True)
        pages = sorted(int(p.stem.split("_p")[1]) for p in CACHE.glob(f"{h}_p*.json"))
        if pages:                                                 # text PDF, parts-list pages only
            _, more = read_drawing_di_pages(path, r.file, pages)
            got += more
        lines += [{**row, "inquiry_id": r.inquiry_id} for row in to_rows(got)]
    L = pd.DataFrame(lines)
    # an item number in the 'PART NUMBER' column (1, 2 ... 13) is not a part number; it stays in the
    # description so two rows of the same section (CH150X75, 1500 and 1200 long) remain two items
    small = L["part_no"].astype(str).str.fullmatch(r"\d{1,3}(\.0)?")
    L.loc[small, "description"] = (L.loc[small, "description"].fillna("") + " [item "
                                   + L.loc[small, "part_no"].astype(str).str.replace(".0", "", regex=False) + "]")
    L.loc[small, "part_no"] = None
    L = L[L["part_no"].notna() | L["description"].notna() | L["profile"].notna()]
    # sets: drawing parts lists are per frame / support; the RFQ files' folder name may state how many
    # ('12481_MICHA SOLAR_Solar frame 200 Set', '12850_TSS4U_Solar frame 185 Nos')
    sets = {}
    for f, inq in zip(L["file"], L["inquiry_id"]):
        m = SETS_IN_NAME.search(str(f))
        if m and inq not in sets:
            sets[inq] = float(m.group(1))
    L["sets"] = L["inquiry_id"].map(sets)
    L["block"] = L["sets"].map(lambda v: f"set (folder name: {v:g})" if v == v else None)
    dn = need_from_lines(L)
    dn["source"] = "drawing (Azure): " + dn["source"].astype(str)
    dn.to_csv("data/interim/rfq_need_pkg8_drawings_need.csv", index=False)
    excel = pd.read_csv(NEED, dtype={"part_no": str, "inquiry_id": str})
    add = dn[~dn["inquiry_id"].isin(set(excel["inquiry_id"]))]
    both = pd.concat([excel, add], ignore_index=True)
    both.to_csv("data/interim/rfq_need_pkg8_with_drawings_need.csv", index=False)
    print(f"drawing need: {len(dn)} items in {dn['inquiry_id'].nunique()} inquiries;"
          f" added for inquiries without Excel need: {add['inquiry_id'].nunique()} ({len(add)} items):",
          ", ".join(sorted(add["inquiry_id"].unique())))
    print(dn.groupby("inquiry_id").agg(items=("description", "size"), with_qty=("qty", "count"),
                                       with_part_no=("part_no", "count")).to_string())


if __name__ == "__main__":
    main()
