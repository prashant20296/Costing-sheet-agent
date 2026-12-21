"""The words of an RFQ, and the past jobs whose RFQs read most alike (packages 2-5, 10, 11).

For skids, spools, tanks and one-off work the customer seldom sends the list we price: the estimator does a
take-off from P&IDs and specs (RFQ back-test, 21 Dec: the RFQ's own list matched our costing in 2 of 154 jobs).
What the tool can do from the RFQ alone is find the past jobs that asked for the same thing, and show what
they cost: a reference range and a starting point for the take-off.

RFQ text = PDF text layer (scanned pages: the cached Azure answer, never a new page spent), Excel cells,
Word paragraphs, and the file names. UEM's own files are left out.
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from .enclosure import text_similarity
from .rfq_draft import customer_files

TEXT_CACHE = Path("data/interim/rfq_text")
MAX_CHARS = 120_000          # per inquiry: specs run to hundreds of pages; the start holds the scope
PDF_PAGES = 25


def _pdf_text(p: Path) -> str:
    import pymupdf
    from .azure_di import CACHE, file_key, page_text
    import json
    out = []
    with pymupdf.open(p) as doc:
        for i in range(min(doc.page_count, PDF_PAGES)):
            out.append(doc[i].get_text())
    t = "\n".join(out)
    if len(t.strip()) < 200:                         # scanned: use an Azure answer if one is cached
        f = CACHE / f"{file_key(p)}.json"
        if f.is_file():
            t += "\n" + page_text(json.loads(f.read_text(encoding="utf-8")))
    return t


def _excel_text(p: Path) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    try:
        cells = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(max_row=400, values_only=True):
                cells += [str(v) for v in row if isinstance(v, str)]
        return " ".join(cells)
    finally:
        wb.close()


def rfq_text(folder: Path) -> str:
    """All readable customer words of one RFQ folder (capped)."""
    folder = Path(folder)
    parts = []
    files = customer_files(folder) + [p for p in sorted(folder.rglob("*.docx"))
                                      if p not in customer_files(folder)]
    for p in files:
        parts.append(p.stem.replace("_", " "))
        try:
            if p.suffix.lower() == ".pdf":
                parts.append(_pdf_text(p))
            elif p.suffix.lower() in (".xlsx", ".xlsm"):
                parts.append(_excel_text(p))
            elif p.suffix.lower() == ".docx":
                import docx
                parts.append(" ".join(par.text for par in docx.Document(p).paragraphs))
        except Exception:
            continue                                  # damaged / protected file: its name still counts
        if sum(map(len, parts)) > MAX_CHARS:
            break
    return re.sub(r"\s+", " ", " ".join(parts))[:MAX_CHARS]


def cached_rfq_text(inquiry_id: str, folder: Path, refresh: bool = False) -> str:
    f = TEXT_CACHE / f"{inquiry_id}.txt"
    if f.is_file() and not refresh:
        return f.read_text(encoding="utf-8")
    t = rfq_text(folder)
    TEXT_CACHE.mkdir(parents=True, exist_ok=True)
    f.write_text(t, encoding="utf-8")
    return t


def similar_jobs(query: str, jobs: pd.DataFrame, texts: dict[str, str], k: int = 5, customer: str | None = None,
                 exclude: str | None = None) -> pd.DataFrame:
    """jobs: skids.load_job_ratios() rows (job, pkg, customer, material, final_total, offer_total ...);
    texts: {job: RFQ text}. Returns the k past jobs whose RFQ reads most alike, with sim (0-1).
    The same customer adds a little: they buy the same kind of skid again."""
    pool = jobs[jobs["job"].isin([j for j, t in texts.items() if t]) & (jobs["job"] != exclude)].copy()
    if pool.empty or not query.strip():
        return pool.iloc[0:0]
    pool["sim"] = text_similarity(query, [texts[j] for j in pool["job"]])
    if customer:
        from .generator import customer_key
        same = pool["customer"].fillna("").map(customer_key) == customer_key(customer)
        pool.loc[same, "sim"] += 0.05
    return pool.nlargest(k, "sim")


def similar_for(inquiry_id: str, folder: Path, jobs: pd.DataFrame, customer: str | None = None,
                exclude: str | None = None, k: int = 5) -> tuple[pd.DataFrame, list[str]]:
    """Past jobs like this RFQ, and one plain line per job for the Summary sheet / console."""
    texts = {j: (TEXT_CACHE / f"{j}.txt").read_text(encoding="utf-8") for j in jobs["job"]
             if (TEXT_CACHE / f"{j}.txt").is_file()}
    q = cached_rfq_text(inquiry_id, folder)
    near = similar_jobs(q, jobs, texts, k=k, customer=customer, exclude=exclude)
    lines = []
    for r in near.itertuples():
        offer = getattr(r, "offer_total", None)
        lines.append(f"{r.job} (P{r.pkg[3:]}, {r.customer}): costing AED {r.final_total:,.0f}"
                     + (f", offer AED {offer:,.0f}" if isinstance(offer, (int, float)) and offer == offer and offer else "")
                     + f", material AED {r.material:,.0f}; RFQ similarity {r.sim:.2f}")
    return near, lines
