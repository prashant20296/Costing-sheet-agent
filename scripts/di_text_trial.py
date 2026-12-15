"""Azure Document Intelligence on the text-layer drawing PDFs of package 8: does it read more parts lists
than the text-layer reader (pdf_drawing.read_drawing)?

usage: python scripts/di_text_trial.py [DRAWINGS_CSV] [MANIFEST_DIR]   (run from the repo root)
Only pages whose own text hints at a parts list are sent, one page each (azure_di.parts_list_pages);
copies of a file are read once. Spends about one free-tier page per selected page; answers are cached.
Writes data/interim/azure_di_pkg8_text_trial.csv (per file) and _text_lines.csv (the rows Azure read).
"""
import hashlib
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.azure_di import parts_list_pages  # noqa: E402
from costing_agent.pdf_drawing import read_drawing, read_drawing_di_pages  # noqa: E402
from costing_agent.rfq_bom import to_rows  # noqa: E402

DRW = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/rfq_drawings_pkg8_drawings.csv")
MAN = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/manifest_pkg8")
BATCH = Path("data/interim/packages/pkg8/batch")
NEED = Path("data/interim/rfq_need_pkg8_need.csv")


def costing_parts(inq: str) -> set[str]:
    f = next(iter((BATCH / inq).glob("*_boq_lines.csv")), None)
    if f is None:
        return set()
    b = pd.read_csv(f, dtype={"part_no": str})
    return set(b["part_no"].dropna().str.replace(r"[_-]\d{1,2}$", "", regex=True))


def main():
    d = pd.read_csv(DRW, dtype={"inquiry_id": str})
    d = d[d["text_pages"] > 0]
    man = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
    excel = set(pd.read_csv(NEED, dtype={"inquiry_id": str})["inquiry_id"]) if NEED.is_file() else set()
    seen, rows, all_lines = set(), [], []
    for r in d.itertuples():
        path = Path(man.loc[r.inquiry_id, "local_path"]) / r.file
        h = hashlib.sha256(path.read_bytes()).hexdigest()
        if h in seen:
            continue
        seen.add(h)
        _, text_lines = read_drawing(path, r.file)
        pages = parts_list_pages(path, loose=not text_lines)     # loose only where the text layer read nothing
        info, di_lines = read_drawing_di_pages(path, r.file, pages) if pages else (None, [])
        L = pd.DataFrame(to_rows(di_lines)) if di_lines else pd.DataFrame()
        cost = costing_parts(r.inquiry_id)
        parts = set(L["part_no"].dropna().astype(str).str.replace(r"\.0$", "", regex=True)) if len(L) else set()
        rows.append({"inquiry_id": r.inquiry_id, "file": r.file[-70:], "pdf_pages": r.pages,
                     "pages_sent": len(pages), "pages_spent": info.di_pages if info else 0,
                     "excel_bom_for_inquiry": r.inquiry_id in excel,
                     "text_layer_rows": len(text_lines), "azure_rows": len(di_lines),
                     "azure_rows_with_qty": int(L["qty"].notna().sum()) if len(L) else 0,
                     "azure_rows_with_size": int(L["size_text"].notna().sum()) if len(L) and "size_text" in L else 0,
                     "azure_part_nos": len(parts), "part_nos_in_costing": len(parts & cost), "costing_parts": len(cost),
                     "grades": info.grades if info else ""})
        if len(L):
            all_lines.append(L.assign(inquiry_id=r.inquiry_id))
        print(r.inquiry_id, f"pages {len(pages)}", f"text-layer {len(text_lines)}", f"azure {len(di_lines)}", flush=True)
    T = pd.DataFrame(rows)
    T.to_csv("data/interim/azure_di_pkg8_text_trial.csv", index=False)
    if all_lines:
        pd.concat(all_lines, ignore_index=True).to_csv("data/interim/azure_di_pkg8_text_lines.csv", index=False)
    print("free pages spent:", int(T["pages_spent"].sum()))
    print(T.drop(columns=["file", "grades"]).to_string(index=False))


if __name__ == "__main__":
    main()
