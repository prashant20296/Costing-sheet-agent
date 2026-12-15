"""Free OCR trial on the scanned customer drawings of package 8 (no cloud): what does local OCR read?

usage: python scripts/ocr_trial.py [DRAWINGS_CSV] [MANIFEST_DIR] [--azure-di]   (repo root, OPENBLAS_NUM_THREADS=1)
--azure-di: read with Azure Document Intelligence Layout instead of local OCR (spends free-tier pages;
            a file already read, or a copy of it, is answered from data/interim/azure_di)
Takes the PDFs that scripts/rfq_drawings.py marked as scanned, reads them with read_drawing(..., ocr=True)
one page at a time, and records per PDF:
  title block   drawing number / revision / material / scale ... found as text
  parts list    rows read by the same table logic as the text-layer drawings
  part numbers  found anywhere on the drawing, and how many are parts of this inquiry's costing sheet
  quantities    for a part number found with a 'Quantity' next to it: same as the costing's count?
  dimensions    numbers that look like dimensions (692,2 / R10 / 2x 22)
Writes the OCR text to data/interim/ocr_pkg8/<inquiry>/<file>.txt and the table to
data/interim/ocr_pkg8_trial.csv.
"""
import re
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.pdf_drawing import GRADE, read_drawing  # noqa: E402

DI = "--azure-di" in sys.argv
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
DRW = Path(ARGS[0] if len(ARGS) > 0 else "data/interim/rfq_drawings_pkg8_drawings.csv")
MAN = Path(ARGS[1] if len(ARGS) > 1 else "data/interim/manifest_pkg8")
OUT = Path("data/interim/azure_di_pkg8" if DI else "data/interim/ocr_pkg8")
RESULT = "data/interim/azure_di_pkg8_trial.csv" if DI else "data/interim/ocr_pkg8_trial.csv"
BATCH = Path("data/interim/packages/pkg8/batch")

TITLE_WORDS = {"drawing": r"drawing\s*(no|number)|dwg\.?\s*no|doc(ument)?\s*no", "revision": r"\brev(ision)?\b",
               "scale": r"\bscale\b", "material": r"materi?a?l", "sheet": r"\bsheet\b", "drawn": r"drawn|checked|approved",
               "title": r"\btitle\b|description"}
PART_NO = re.compile(r"\b(5[0-9]{6,8})\b")                       # TSS4U style 5690017 / 57000018
DOC_NO = re.compile(r"\b[A-Z0-9]{2,}(?:-[A-Z0-9]{1,}){2,}\b")      # 24243-SS-GA-001, PI-100-A1P-0-00618-0001
DIM = re.compile(r"(?<![\w.,])(?:R|Ø|DIA\s?)?\d{2,5}(?:[.,]\d)?(?:\s?\(\d+x\))?(?![\w])")


def costing_parts(inq: str) -> dict[str, float]:
    f = next(iter((BATCH / inq).glob("*_boq_lines.csv")), None)
    if f is None:
        return {}
    b = pd.read_csv(f, dtype={"part_no": str})
    b = b[b["part_no"].notna()]
    b["base"] = b["part_no"].str.replace(r"[_-]\d{1,2}$", "", regex=True)
    return b.groupby("base")["nos"].max().to_dict()


def main():
    d = pd.read_csv(DRW, dtype={"inquiry_id": str})
    d = d[d["flags"].astype(str).str.contains("scanned")]
    man = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
    rows = []
    for r in d.itertuples():
        path = Path(man.loc[r.inquiry_id, "local_path"]) / r.file
        t0 = time.time()
        info, lines = read_drawing(path, r.file, ocr=not DI, azure_di=DI)
        text = "\n".join(info.ocr_text)
        out = OUT / r.inquiry_id / (re.sub(r"[\\/:]", "_", r.file) + ".txt")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        title = [k for k, pat in TITLE_WORDS.items() if re.search(pat, text, re.I)]
        parts = sorted(set(PART_NO.findall(text)))
        docs = sorted(set(DOC_NO.findall(text)))
        cost = costing_parts(r.inquiry_id)
        in_cost = [p for p in parts if p in cost]
        # 'Quantity: 80' style title-block quantity (TSS4U part drawings): compare with the costing count
        qty = re.search(r"quantity\s*:?\s*(\d{1,5})\b", text, re.I)
        dims = DIM.findall(text)
        n_lines = len(lines)
        if n_lines:
            verdict = "readable parts list"
        elif len(title) >= 3 or (parts and len(title) >= 2):
            verdict = "title block only"
        else:
            verdict = "nothing useful"
        rows.append({"inquiry_id": r.inquiry_id, "file": r.file[-70:], "pages": info.pages, "ocr_pages": info.ocr_pages,
                     "seconds": round(time.time() - t0, 1), "ocr_words": info.ocr_words, "ocr_conf": info.ocr_conf,
                     "title_fields": ", ".join(title), "doc_numbers": "; ".join(docs[:3]),
                     "part_numbers": "; ".join(parts[:6]), "parts_in_costing": f"{len(in_cost)}/{len(parts)}",
                     "costing_parts": len(cost), "title_qty": qty.group(1) if qty else None,
                     "costing_qty": ", ".join(f"{p}:{cost[p]:g}" for p in in_cost[:3] if cost.get(p) == cost.get(p)),
                     "grades": "; ".join(sorted({re.sub(r'\s+', '', m.group(0)).upper() for m in GRADE.finditer(text)})),
                     "parts_list_rows": n_lines, "dims_found": len(dims), "verdict": verdict,
                     "di_pages": info.di_pages, "di_cached": info.di_cached,
                     "parts_list_part_nos": "; ".join(sorted({str(ln.part_no) for ln in lines if ln.part_no})[:8])})
        print(r.inquiry_id, verdict, f"{rows[-1]['seconds']} s", rows[-1]["part_numbers"], flush=True)
    T = pd.DataFrame(rows)
    T.to_csv(RESULT, index=False)
    if DI:
        print("Azure pages spent this run:", int(T.loc[T["di_cached"] == False, "di_pages"].sum()))  # noqa: E712
    print(T["verdict"].value_counts().to_string())


if __name__ == "__main__":
    main()
