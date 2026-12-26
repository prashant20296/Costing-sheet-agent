"""Read customer PDF drawings that have a text layer (exported from CAD): parts lists and title-block notes.

Why not a PDF table extractor: on drawings the table borders mix with the drawing lines, so ruled-table
extraction merges whole lists into one cell. Instead the table is rebuilt from word positions:
  1. group words into text lines (same height on the page)
  2. find a header line by meaning (Item / Part number / Description / Material / Qty / Thk ...)
  3. columns = header word groups; a word belongs to the column whose centre is nearest
  4. rows are the text lines directly above or below the header (CAD parts lists often grow upward)
  5. the rebuilt rows go through the same reader as the Excel BOMs (rfq_bom.read_rows)
Scanned pages (images, no text) are only reported: they need OCR / AI vision (Azure, later).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .rfq_bom import CORE, NeedLine, field_of, read_rows

GRADE = re.compile(r"\b(S235\w*|S275\w*|S355\w*|1\.00\d\d|SS\s?3(?:04|16)L?|A(?:ISI)?\s?3(?:04|16)L?|A36|A572\w*|"
                   r"A106\w*|A53\w*|60[68]\d[- ]?T\d|GRP|HDPE)\b", re.I)
FINISH = re.compile(r"hot[- ]?dip(ped)?\s*galvani[sz]\w*|\bHDG\b|galvani[sz]\w*|powder\s*coat\w*|paint\w*|"
                    r"zinc\s*(rich|plated)|epoxy", re.I)
# material the customer supplies (UEM fabricates only): 'free issue', 'supplied by client', 'fabrication only'
# (the sentence must be about material: 'information supplied by the COMPANY' is not)
_NOT_US = r"(?!(the\s+)?(vendor|contractor|supplier|subcontractor|manufacturer|fabricator|bidder|seller|same|us\b|uem))"
SUPPLY = re.compile(r"material[^.;]{0,60}?(free[- ]?issued?|(supplied|provided|furnished|issued)\s+by\s+"
                    + _NOT_US + r"(the\s+)?[a-z]{2,12}\b)|free[- ]?issued?\s+(\w+\s+){0,2}material|"
                    r"(client|customer|owner|purchaser)[- ](supplied|provided|furnished)\s+(\w+\s+){0,2}material|"
                    r"labou?r\s+only|fabrication\s+only|without\s+material|excluding\s+(raw\s+)?material", re.I)
TITLE = re.compile(r"bill\s*of\s*material|parts?\s*list|material\s*list|cutting\s*list|schedule|^bom$", re.I)
NOTE_THK = re.compile(r"(all|unless[^.]{0,40}?)[^.\n]{0,60}?\b(\d{1,2}(?:\.\d)?)\s*mm\s*(thk|thick)", re.I)


@dataclass
class DrawingInfo:
    file: str
    pages: int = 0
    text_pages: int = 0
    scan_pages: int = 0
    tables: int = 0
    lines: int = 0
    grades: str = ""
    finishes: str = ""
    thk_notes: str = ""
    flags: list = field(default_factory=list)
    ocr_pages: int = 0             # scanned pages read with local OCR
    ocr_words: int = 0
    ocr_conf: float | None = None  # mean OCR confidence (last page)
    ocr_text: list = field(default_factory=list)
    di_pages: int = 0              # pages Azure Document Intelligence read (counts against the free 500)
    di_cached: bool | None = None  # True: answer reused from data/interim/azure_di, no page spent


def _text_lines(words: list[dict], tol: float = 2.5) -> list[list[dict]]:
    out: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if out and abs(out[-1][0]["top"] - w["top"]) <= tol:
            out[-1].append(w)
        else:
            out.append([w])
    return [sorted(l, key=lambda w: w["x0"]) for l in out]


def _groups(line: list[dict], gap: float) -> list[dict]:
    """Merge words closer than `gap` into one cell: {'text', 'x0', 'x1'}."""
    cells: list[dict] = []
    for w in line:
        if cells and w["x0"] - cells[-1]["x1"] <= gap:
            cells[-1]["text"] += " " + w["text"]
            cells[-1]["x1"] = w["x1"]
        else:
            cells.append({"text": w["text"], "x0": w["x0"], "x1": w["x1"]})
    return cells


def _cells(words: list[dict], gap: float) -> list[dict]:
    """Cluster words into header cells: neighbours on a line (gap < `gap`) and words stacked in x merge."""
    cells: list[dict] = []
    for w in sorted(words, key=lambda w: (w["x0"], w["top"])):
        for c in cells:
            if w["x0"] <= c["x1"] + gap and w["x1"] >= c["x0"] - gap:
                c["parts"].append(w)
                c["x0"], c["x1"] = min(c["x0"], w["x0"]), max(c["x1"], w["x1"])
                break
        else:
            cells.append({"parts": [w], "x0": w["x0"], "x1": w["x1"]})
    for c in cells:
        c["text"] = " ".join(x["text"] for x in sorted(c["parts"], key=lambda x: (round(x["top"]), x["x0"])))
    return sorted(cells, key=lambda c: c["x0"])


def _titles(line: list[dict]) -> set[str]:
    """Column-title fields named on one text line (single words and word pairs, e.g. 'Part number')."""
    got = {field_of(w["text"]) for w in line} | {field_of(a["text"] + " " + b["text"]) for a, b in zip(line, line[1:])}
    return got - {None, "price"}


def _header_block(lines: list[list[dict]], i: int):
    """A header starting at text line i, possibly spread over several staggered lines.

    Returns (cells, lines used, x from, x to, text height, top of header, top of its last line) or None. Words of the drawing that share the
    header's lines (balloon numbers, dimensions) are dropped: only cells between the outermost
    recognised column titles are kept.
    """
    h = sorted(w["bottom"] - w["top"] for w in lines[i])[len(lines[i]) // 2]
    if not _titles(lines[i]):
        return None
    best = None
    n_max = 1
    while i + n_max < len(lines) and n_max < 10 and lines[i + n_max][0]["top"] - lines[i][0]["top"] <= 4.5 * h:
        n_max += 1
    for n in range(1, n_max + 1):
        cells = _cells([w for l in lines[i:i + n] for w in l], gap=0.8 * h)
        mapped = [c for c in cells if field_of(c["text"])]
        fields = {field_of(c["text"]) for c in mapped} - {"price"}
        if len(fields) < 3 or not fields & CORE:
            continue
        lo, hi = min(c["x0"] for c in mapped), max(c["x1"] for c in mapped)
        if any(re.fullmatch(r"[\d.,]+", w["text"]) and lo <= (w["x0"] + w["x1"]) / 2 <= hi
               for l in lines[i:i + n] for w in l):
            break                                          # a number inside the table: data has started
        if best is None or len(fields) >= best[0]:         # a tie takes the bigger block (wrapped titles)
            best = (len(fields), cells, n)
    if best is None:
        return None
    _, cells, n = best
    # drop titles ("BILL OF MATERIAL"): words much taller than the column titles
    hs = sorted(w["bottom"] - w["top"] for c in cells if field_of(c["text"]) for w in c["parts"])
    hh = hs[len(hs) // 2]
    cells = [c for c in cells if max(w["bottom"] - w["top"] for w in c["parts"]) <= 1.5 * hh
             and not TITLE.search(c["text"])]
    mapped = [c for c in cells if field_of(c["text"])]
    fields = {field_of(c["text"]) for c in mapped} - {"price"}
    if len(fields) < 3 or not fields & CORE:
        return None
    lo, hi = min(c["x0"] for c in mapped), max(c["x1"] for c in mapped)
    keep = [c for c in cells if lo <= (c["x0"] + c["x1"]) / 2 <= hi]
    tops = [w["top"] for c in keep for w in c["parts"]]
    return keep, n, lo, hi, hh, min(tops), max(tops)


def _assign(line: list[dict], centres: list[float], lo: float, hi: float) -> list[str | None]:
    row: list[list[str]] = [[] for _ in centres]
    for w in line:
        mid = (w["x0"] + w["x1"]) / 2
        if lo <= mid <= hi:
            i = min(range(len(centres)), key=lambda k: abs(centres[k] - mid))
            row[i].append(w["text"])
    return [" ".join(c) if c else None for c in row]


def tables_from_words(words: list[dict]) -> list[list[tuple]]:
    """Rebuilt tables (header row first) from one page's words."""
    # cheap filters first: dense drawings have thousands of words, most lines are not table headers
    if len({field_of(w["text"]) for w in words if len(w["text"]) > 1} - {None, "price"}) < 3:
        return []
    lines = _text_lines(words)
    tables = []
    i = 0
    while i < len(lines):
        near = set().union(*(_titles(l) for l in lines[i:i + 4]))
        found = _header_block(lines, i) if len(near) >= 3 and near & CORE and _titles(lines[i]) else None
        if not found:
            i += 1
            continue
        hdr, n_hdr, lo, hi, h, top_edge, bottom_edge = found
        centres = [(c["x0"] + c["x1"]) / 2 for c in hdr]
        pad = 0.05 * (hi - lo)
        lo, hi = lo - pad, hi + pad
        best: list[tuple] = []
        for step in (1, -1):                       # rows below, then rows above the header
            rows, last, gaps = [], (bottom_edge if step == 1 else top_edge), []
            j = i if step == 1 else i - 1
            while 0 <= j < len(lines):
                if step == 1 and lines[j][0]["top"] <= bottom_edge + 0.8 * h:
                    j += 1
                    continue
                inside = [w for w in lines[j] if lo <= (w["x0"] + w["x1"]) / 2 <= hi]
                gap = abs(lines[j][0]["top"] - last)
                limit = 8 * h if not gaps else max(3 * h, 1.6 * sorted(gaps)[len(gaps) // 2])
                if gap > limit:
                    break
                if inside:
                    rows.append(tuple(_assign(inside, centres, lo, hi)))
                    gaps.append(gap)
                    last = lines[j][0]["top"]
                j += step
            if step == -1:
                rows.reverse()
            if len(rows) > len(best):
                best = rows
        if best:
            tables.append([tuple(c["text"] for c in hdr)] + best)
        i += n_hdr
    return tables


_DRAWN_HEAD = {"item": r"^item|^s\.?\s*no|^sr", "desc": r"desc", "size": r"^size|section|profile",
               "mat": r"mat|moc|grade", "length": r"leng|^l$", "qty": r"^qty|quant|^nos", "weight": r"weight|wt|kg"}


def _cell_num(v) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?", str(v or "").replace(",", ""))
    return float(m.group()) if m else None


def drawn_bom_lines(rows: list[tuple], file_label: str, sheet: str) -> list[NeedLine]:
    """A fabrication drawing's BOM table read from a page image: ITEM | DESCRIPTION | SIZE | MATERIAL | LENGTH |
    QTY | WEIGHT (total of the row). One line per row; the weight is the drawing's own, so no section table."""
    out, cols = [], None
    for i, r in enumerate(rows):
        cells = [str(c or "").strip().lower().replace(" ", "") for c in r]
        if cols is None:
            if any(re.search(_DRAWN_HEAD["desc"], c) for c in cells) and \
                    any(re.search(_DRAWN_HEAD["qty"], c) for c in cells):
                cols = {k: next((j for j, c in enumerate(cells) if re.search(rx, c)), None)
                        for k, rx in _DRAWN_HEAD.items()}
            continue
        get = lambda k: r[cols[k]] if cols.get(k) is not None and cols[k] < len(r) else None  # noqa: E731
        desc, qty = get("desc"), _cell_num(get("qty"))
        if not desc or qty is None or not qty > 0 or str(desc).strip().upper().startswith(("ITEM", "BILL OF")):
            continue
        size = str(get("size") or "").strip()
        size = re.sub(r"\s*\d+(?:\.\d+)?\s*kg\s*/\s*m\s*$", "", size, flags=re.I)   # 'UPN 200 25.3 Kg/m'
        w = _cell_num(get("weight"))
        mat = get("mat")
        out.append(NeedLine(file=file_label, sheet=sheet, row=i, item=str(get("item") or "") or None,
                            description=f"{str(desc).strip()} {size}".strip(), profile=size or None,
                            material=str(mat).replace(" ", "") if mat and str(mat).strip() not in ("-", "") else None,
                            qty=qty, unit="nos", length_mm=_cell_num(get("length")),
                            total_weight_kg=w if w and w > 0 else None,
                            sources="drawn BOM table (page image)"))
    return out


def read_drawing_di_pages(path: Path, file_label: str | None = None,
                          pages: list[int] | None = None, render: bool = False) -> tuple[DrawingInfo, list[NeedLine]]:
    """Text PDFs with Azure Document Intelligence, page by page: only the pages that hint at a parts list
    (azure_di.parts_list_pages) unless pages are given. Their tables go through rfq_bom.read_rows.
    render=True: each page goes as a 300-dpi image (outlined CAD text, azure_di.outlined_pages)."""
    from .azure_di import analyze_page, analyze_page_render, page_text, parts_list_pages, table_rows
    label = file_label or Path(path).name
    info, lines = DrawingInfo(file=label), []
    pages = pages if pages is not None else parts_list_pages(Path(path))
    grades, finishes = {}, {}
    for pg in pages:
        data, cached = (analyze_page_render if render else analyze_page)(Path(path), pg)
        info.di_pages += 0 if cached else 1
        text = page_text(data)
        info.ocr_text.append(text)
        for m in GRADE.finditer(text):
            k = re.sub(r"\s+", "", m.group(0)).upper()
            grades[k] = grades.get(k, 0) + 1
        for m in FINISH.finditer(text):
            finishes[m.group(0).lower()] = finishes.get(m.group(0).lower(), 0) + 1
        for t_i, (_, rows) in enumerate(table_rows(data), 1):
            got = (drawn_bom_lines(rows, label, f"p{pg} di-table{t_i}") if render else []) or \
                read_rows(rows, label, f"p{pg} di-table{t_i}")
            if got:
                info.tables += 1
                lines += got
    info.pages, info.lines = len(pages), len(lines)
    top = lambda d: " | ".join(k for k, _ in sorted(d.items(), key=lambda kv: -kv[1])[:4])
    info.grades, info.finishes = top(grades), top(finishes)
    return info, lines


def read_drawing(path: Path, file_label: str | None = None, max_pages: int = 60,
                 ocr: bool = False, azure_di: bool = False) -> tuple[DrawingInfo, list[NeedLine]]:
    """ocr=True: scanned pages are read with local OCR (ocr.py) instead of only being counted.
    azure_di=True: a PDF with scanned pages is read once by Azure Document Intelligence Layout (azure_di.py):
    its tables become parts-list rows, its text gives grades and finish."""
    import pymupdf          # ~50x faster than pdfplumber at word extraction on dense CAD drawings
    label = file_label or Path(path).name
    info, lines = DrawingInfo(file=label), []
    grades, finishes, notes = {}, {}, set()
    with pymupdf.open(path) as pdf:
        info.pages = pdf.page_count
        if info.pages > max_pages:
            info.flags.append(f"only first {max_pages} of {info.pages} pages read")
        for n, page in enumerate(pdf.pages(0, min(max_pages, info.pages)), 1):
            words = [{"text": t, "x0": x0, "x1": x1, "top": y0, "bottom": y1}
                     for x0, y0, x1, y1, t, *_ in page.get_text("words")]
            if len(words) < 20:
                # no text layer: a scan (image), or a CAD export with the text drawn as lines (vector paths);
                # both need OCR / Azure to be read. A page with neither is empty.
                if not page.get_images() and len(page.get_drawings()) < 200:
                    continue
                info.scan_pages += 1
                if not ocr or azure_di:
                    continue
                from .ocr import page_words
                words, conf = page_words(page)
                info.ocr_pages += 1
                info.ocr_words += len(words)
                if conf:
                    info.ocr_conf = round(conf, 3)
                if len(words) < 20:
                    continue
                info.ocr_text.append(" ".join(w["text"] for w in words))
            else:
                info.text_pages += 1
            text = " ".join(w["text"] for w in words)
            for m in GRADE.finditer(text):
                k = re.sub(r"\s+", "", m.group(0)).upper()
                grades[k] = grades.get(k, 0) + 1
            for m in FINISH.finditer(text):
                k = m.group(0).lower()
                finishes[k] = finishes.get(k, 0) + 1
            for m in NOTE_THK.finditer(text if info.ocr_text and text == info.ocr_text[-1] else page.get_text() or ""):
                notes.add(re.sub(r"\s+", " ", m.group(0)).strip()[:120])
            for t_i, table in enumerate(tables_from_words(words), 1):
                got = read_rows(table, label, f"p{n} table{t_i}")
                if got:
                    info.tables += 1
                    lines += got
    if azure_di and info.scan_pages:
        from .azure_di import analyze, page_text, table_rows
        data, cached = analyze(Path(path))
        info.di_pages = len(data.get("pages") or [])
        info.di_cached = cached
        text = page_text(data)
        info.ocr_text.append(text)
        for m in GRADE.finditer(text):
            k = re.sub(r"\s+", "", m.group(0)).upper()
            grades[k] = grades.get(k, 0) + 1
        for m in FINISH.finditer(text):
            k = m.group(0).lower()
            finishes[k] = finishes.get(k, 0) + 1
        for m in NOTE_THK.finditer(text):
            notes.add(re.sub(r"\s+", " ", m.group(0)).strip()[:120])
        for t_i, (page_no, rows) in enumerate(table_rows(data), 1):
            got = read_rows(rows, label, f"p{page_no} di-table{t_i}")
            if got:
                info.tables += 1
                lines += got
    info.lines = len(lines)
    top = lambda d: " | ".join(k for k, _ in sorted(d.items(), key=lambda kv: -kv[1])[:4])
    info.grades, info.finishes, info.thk_notes = top(grades), top(finishes), " | ".join(sorted(notes)[:4])
    if info.scan_pages and not info.text_pages and not info.ocr_pages and not info.di_pages:
        info.flags.append("scanned: needs OCR / AI vision")
    return info, lines


def spec_finish_lines(path: Path, max_pages: int = 80) -> list[str]:
    """Sentences of a customer text PDF (spec, data sheet, RFQ letter) that name a finish
    ('The support structure shall be hot dipped galvanized according to ... Painting and Coating ...'),
    or say the customer supplies the material ('free issue material'). Only the text layer: scans give nothing."""
    import pymupdf
    out = []
    with pymupdf.open(path) as doc:
        for page in list(doc)[:max_pages]:
            text = re.sub(r"\s+", " ", page.get_text())
            for sent in re.split(r"(?<=[.;:])\s+(?=[A-Z0-9])", text):
                if FINISH.search(sent) or SUPPLY.search(sent):
                    out.append(sent.strip()[:300])
    return out
