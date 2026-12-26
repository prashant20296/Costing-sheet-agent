"""Azure AI Document Intelligence (Layout model) for drawings: tables as rows and cells.

Free OCR (ocr.py) reads the words but loses the table structure on drawings (12667's parts list came out
column by column). The Layout model returns each table with row and column numbers, so the rows go
straight into the same reader as the Excel BOMs (rfq_bom.read_rows).

Settings: AZURE_DI_ENDPOINT and AZURE_DI_KEY in the git-ignored .env (real environment variables win).
Free tier (F0): 500 pages a month, so every answer is kept in data/interim/azure_di/<sha256 of the file>.json
and a file already read (or a copy of it in another folder) never costs a page again.
The documents go to the company's own Azure resource only.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

CACHE = Path("data/interim/azure_di")
LEDGER = Path("data/interim/azure_spend.csv")
MAX_DOC_PAGES = 2            # the free tier reads 2 pages of a document; S0 would read (and bill) all of them
USD_PER_PAGE = {True: 0.016, False: 0.010}   # S0 list price Dec 2026: Layout $10 + high resolution $6 per 1,000
DEFAULT_CAP_USD = 25.0       # per calendar month; AZURE_DI_MONTHLY_CAP_USD in .env changes it


class SpendingCapReached(RuntimeError):
    pass


def monthly_cap(env_file: Path | None = None) -> float:
    v = os.environ.get("AZURE_DI_MONTHLY_CAP_USD")
    path = env_file or Path(".env")
    if v is None and path.is_file():
        m = re.search(r"^\s*AZURE_DI_MONTHLY_CAP_USD\s*=\s*[\"']?([\d.]+)", path.read_text(encoding="utf-8"), re.M)
        v = m.group(1) if m else None
    return float(v) if v is not None else DEFAULT_CAP_USD


def spent_this_month(ledger: Path = LEDGER, today: date | None = None) -> float:
    if not ledger.is_file():
        return 0.0
    month = (today or date.today()).strftime("%Y-%m")
    with open(ledger, encoding="utf-8", newline="") as fh:
        return sum(float(r["usd"]) for r in csv.DictReader(fh) if r["date"].startswith(month))


def book(pages: int, high_res: bool, name: str, ledger: Path = LEDGER) -> None:
    """Write the cost down BEFORE the call, or refuse it. Azure budgets only send e-mails, hours later: this is
    the only thing that stops spending. Free-tier pages are booked at the paid price too (errs on the safe side)."""
    usd, cap, spent = pages * USD_PER_PAGE[high_res], monthly_cap(), spent_this_month(ledger)
    if spent + usd > cap:
        raise SpendingCapReached(f"Azure cap: USD {spent:.2f} of {cap:.2f} used this month, {pages} more pages "
                                 f"would cost {usd:.2f}; not sent")
    new = not ledger.is_file()
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with open(ledger, "a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["date", "file", "pages", "usd"])
        w.writerow([date.today().isoformat(), name, pages, f"{usd:.4f}"])


def settings(env_file: Path | None = None) -> tuple[str, str]:
    vals: dict[str, str] = {}
    path = env_file or Path(".env")
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY"):
        if os.environ.get(k):
            vals[k] = os.environ[k]
    from .cloud_auth import use_identity
    need = ("AZURE_DI_ENDPOINT",) if use_identity() else ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY")
    missing = [k for k in need if not vals.get(k)]
    if missing:
        raise SystemExit(f"missing {', '.join(missing)} in .env: Azure portal > Document Intelligence resource > "
                         "Keys and Endpoint")
    return vals["AZURE_DI_ENDPOINT"], (None if use_identity() else vals["AZURE_DI_KEY"])


def file_key(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def analyze(path: Path, high_res: bool = True, cache: Path = CACHE) -> tuple[dict, bool]:
    """Layout result as a dict (camelCase keys, as the REST API returns), and whether it came from the cache."""
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{file_key(path)}.json"
    if out.is_file():
        return json.loads(out.read_text(encoding="utf-8")), True
    import pymupdf
    with pymupdf.open(path) as doc:
        n = min(MAX_DOC_PAGES, doc.page_count)
    book(n, high_res, Path(path).name)
    from azure.ai.documentintelligence import DocumentIntelligenceClient
    from azure.ai.documentintelligence.models import DocumentAnalysisFeature, DocumentContentFormat
    from azure.core.credentials import AzureKeyCredential
    from azure.core.exceptions import HttpResponseError
    endpoint, key = settings()
    if key:
        client = DocumentIntelligenceClient(endpoint, AzureKeyCredential(key))
    else:                                  # managed identity / az login (AZURE_USE_IDENTITY=1)
        from .cloud_auth import credential
        client = DocumentIntelligenceClient(endpoint, credential())

    def run(features):
        with open(path, "rb") as fh:
            return client.begin_analyze_document("prebuilt-layout", fh, features=features, pages=f"1-{n}",
                                                 output_content_format=DocumentContentFormat.MARKDOWN).result()
    try:
        result = run([DocumentAnalysisFeature.OCR_HIGH_RESOLUTION] if high_res else None)
    except HttpResponseError as e:
        if not high_res or "feature" not in str(e).lower():
            raise
        result = run(None)                     # the tier does not offer high resolution: plain Layout
    data = result.as_dict()
    out.write_text(json.dumps(data), encoding="utf-8")
    return data, False


RENDER_DPI = 300
# a CAD export whose tables and dimensions are drawn as lines: the text layer is the title block only
OUTLINED_MAX_WORDS = 320
OUTLINED_MIN_PATHS = 400


def outlined_pages(path: Path, max_pages: int = 60) -> list[int]:
    """Pages (1-based) with little text but many drawn paths: the bill of material on such a page (skid
    fabrication drawings, 26 Dec: 110314-SFD sheets) is outlined text, invisible to the text layer. Rendered
    at RENDER_DPI they read clean with Layout; at 110-200 dpi a vision model found them too faint."""
    import pymupdf
    out = []
    with pymupdf.open(path) as doc:
        for i, pg in enumerate(doc.pages(0, min(max_pages, doc.page_count))):
            if len(pg.get_text("words")) <= OUTLINED_MAX_WORDS and len(pg.get_drawings()) >= OUTLINED_MIN_PATHS:
                out.append(i + 1)
    return out


def render_key(path: Path, page: int, dpi: int = RENDER_DPI) -> str:
    return f"{file_key(path)}_p{page}_r{dpi}"


def analyze_page_render(path: Path, page: int, dpi: int = RENDER_DPI, high_res: bool = True,
                        cache: Path = CACHE) -> tuple[dict, bool]:
    """One PDF page rendered as an image at dpi, read with Layout (1 page booked); cached by file, page, dpi."""
    import tempfile
    import pymupdf
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{render_key(path, page, dpi)}.json"
    if out.is_file():
        return json.loads(out.read_text(encoding="utf-8")), True
    tmp = Path(tempfile.mkdtemp(prefix="costing_di_")) / f"page{page}.png"
    with pymupdf.open(path) as doc:
        doc[page - 1].get_pixmap(dpi=dpi).save(str(tmp))
    same = cache / f"{file_key(tmp)}.json"             # the same image read before on its own (trial runs)
    if same.is_file():
        data = json.loads(same.read_text(encoding="utf-8"))
        out.write_text(json.dumps(data), encoding="utf-8")
        return data, True
    data, _ = analyze(tmp, high_res, cache=tmp.parent)
    out.write_text(json.dumps(data), encoding="utf-8")
    return data, False


LIST_HEADING = re.compile(r"bill\s*of\s*material|parts?\s*list|material\s*list|cutting\s*list|\bb\.?o\.?m\b|"
                          r"part\s*(no|number)|item\s*no", re.I)
QTY_WORD = re.compile(r"\bqty\b|quantity", re.I)
DESCRIPTION = re.compile(r"\bdescription\b", re.I)


def parts_list_pages(path: Path, loose: bool = False) -> list[int]:
    """Pages of a text PDF whose own text looks like a parts list, 1-based: a list heading ('Bill of material',
    'Part no' ...) and a quantity word. loose=True also takes 'Description' + quantity: use it only for a
    file whose text layer gave no rows, or every typical-detail sheet is sent (12599: 120 pages).
    The free tier reads only the first 2 pages of a document, and drawing sets run to hundreds of pages, so
    these pages go one at a time (~1 free page each). Trial on P8: specs and QA plans that merely say
    'quantity' and 'material' were a third of the pages sent with a looser rule, and gave no rows."""
    import pymupdf
    out = []
    with pymupdf.open(path) as doc:
        for i, pg in enumerate(doc):
            t = pg.get_text()
            if QTY_WORD.search(t) and (LIST_HEADING.search(t) or (loose and DESCRIPTION.search(t))):
                out.append(i + 1)
    return out


def analyze_page(path: Path, page: int, high_res: bool = True, cache: Path = CACHE) -> tuple[dict, bool]:
    """One page of a PDF on its own (cut out with PyMuPDF, so the 4 MB / 2-page limits do not bite);
    cached under <sha256 of the whole file>_p<page>.json."""
    import tempfile
    import pymupdf
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{file_key(path)}_p{page}.json"
    if out.is_file():
        return json.loads(out.read_text(encoding="utf-8")), True
    with pymupdf.open(path) as src, pymupdf.open() as one:
        one.insert_pdf(src, from_page=page - 1, to_page=page - 1)
        tmp = Path(tempfile.mkdtemp(prefix="costing_di_")) / "page.pdf"
        one.save(tmp, garbage=3, deflate=True)
    data, _ = analyze(tmp, high_res, cache=tmp.parent)       # the temp folder holds the throw-away copy
    out.write_text(json.dumps(data), encoding="utf-8")
    return data, False


def table_rows(data: dict) -> list[tuple[int, list[tuple]]]:
    """Each table as (page number, rows); a cell spanning columns repeats in each, like a merged Excel cell."""
    out = []
    for t in data.get("tables") or []:
        grid = [[None] * t.get("columnCount", 0) for _ in range(t.get("rowCount", 0))]
        for c in t.get("cells") or []:
            for dr in range(c.get("rowSpan", 1) or 1):
                for dc in range(c.get("columnSpan", 1) or 1):
                    r, k = c["rowIndex"] + dr, c["columnIndex"] + dc
                    if r < len(grid) and k < len(grid[r]):
                        txt = (c.get("content") or "").replace(":selected:", "").replace(":unselected:", "").strip()
                        grid[r][k] = _value(txt)
        page = ((t.get("boundingRegions") or [{}])[0]).get("pageNumber", 0)
        out.append((page, [tuple(row) for row in grid]))
    return out


_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")


def _value(txt: str):
    """A plain number becomes a number (like an Excel cell); drawings write decimals as '692,2' or '692.2'."""
    if not txt:
        return None
    s = txt.replace(" ", "")
    return float(s.replace(",", ".")) if _NUMBER.fullmatch(s) else txt


def page_text(data: dict) -> str:
    return "\n".join(ln.get("content", "") for p in data.get("pages") or [] for ln in p.get("lines") or [])
