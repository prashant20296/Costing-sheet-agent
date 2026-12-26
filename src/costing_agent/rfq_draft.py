"""One RFQ folder -> customer need lines, in one step (`costing-agent draft-rfq <folder>`).

    Excel BOM / MTO files      -> rfq_bom.read_bom                     (always preferred when present)
    PDF drawings               -> text layer; scans and CAD exports with outlined text via Azure Layout
                                  (only with azure=True; answers are cached, so a re-run costs no pages)
    customer text PDFs (specs) -> finish and 'free issue material' sentences for the cost build-up

A drawing's parts list is per frame / support. How many frames: --sets 'pattern=count' (matched against the
file name), else a count in the folder name ('Solar frame 200 Set'), else 1 and a flag.
UEM's own files (costings, proposals) are never read as customer input.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .rfq_bom import is_uem_file, mark_template_sheets, need_from_lines, read_bom, to_rows

NOT_A_BOM = re.compile(r"\bitp\b|inspection|procedure|p\s*&\s*id|\bpid\b|data\s*sheet|\bds\b|spec|"
                       r"schedule|datasheet|manual|certificate|guideline|standard|request|painting|coating|"
                       r"procedure|philosophy|requirement", re.I)
SETS_IN_NAME = re.compile(r"(?:frame|support|structure|stand)s?\s+(\d{1,4})\s*(?:sets?|nos?\.?)\b", re.I)
OUR_FOLDERS = re.compile(r"(^|[\\/])(proposal|r\d{1,2}|costing|offer|quotation|uem[ _-]+\d{4,5})([\\/]|$)", re.I)


@dataclass
class RfqRead:
    need: pd.DataFrame
    texts: list = field(default_factory=list)          # finish / supply sentences for the cost build-up
    report: list = field(default_factory=list)         # one line per file: what was read
    flags: list = field(default_factory=list)
    azure_pages: int = 0                               # free-tier pages spent in this run


def parse_sets(spec: list[str] | None) -> list[tuple[str, float]]:
    """['4-Module=100', '5-Module=100'] -> [('4-module', 100.0), ...]"""
    out = []
    for s in spec or []:
        name, _, n = s.rpartition("=")
        if not name or not n.strip().replace(".", "", 1).isdigit():
            raise ValueError(f"--sets wants 'part of file name=count', got {s!r}")
        out.append((name.strip().lower(), float(n)))
    return out


def customer_files(folder: Path) -> list[Path]:
    """Customer input in an inquiry folder: not UEM's costing / proposal files or revision folders."""
    out = []
    for p in sorted(Path(folder).rglob("*")):
        if not p.is_file() or p.suffix.lower() not in (".pdf", ".xlsx", ".xlsm"):
            continue
        rel = str(p.relative_to(folder))
        if is_uem_file(rel) or OUR_FOLDERS.search(str(Path(rel).parent)):
            continue
        out.append(p)
    return out


def _qty_share(lines) -> float:
    """Share of parts-list lines that carry a quantity."""
    rows = to_rows(lines)
    return sum(bool(r.get("qty")) for r in rows) / len(rows) if rows else 0.0


def read_rfq_folder(folder: Path, inquiry_id: str, sets: list[str] | None = None,
                    azure: bool = False, azure_max_pages: int = 10, per_set: bool = True) -> RfqRead:
    """azure_max_pages: free-tier pages this run may spend on files not read before (cached ones are free);
    a file that would go over is skipped and reported.
    per_set: a drawing's parts list is per frame (package 8); False for item lists (MTO / BOQ of a skid)."""
    from .pdf_drawing import read_drawing, read_drawing_di_pages, spec_finish_lines
    folder = Path(folder)
    wanted = parse_sets(sets)
    res = RfqRead(pd.DataFrame())
    excel, drawing = [], []
    from .rfq_files import rfq_files
    for p, rel in rfq_files(folder, res.report):      # old Excel files, mail attachments and archives included
        if p.suffix.lower() not in (".pdf", ".xlsx", ".xlsm"):
            continue
        if p.suffix.lower() in (".xlsx", ".xlsm"):
            try:
                got = to_rows(read_bom(p, rel))
            except Exception as e:                                   # damaged / protected workbook
                res.report.append(f"{rel}: not read ({type(e).__name__})")
                continue
            excel += got
            res.report.append(f"{rel}: Excel BOM, {len(got)} lines")
            continue
        try:
            use = azure and _within_budget(p, None, res, azure_max_pages)
            info, lines = read_drawing(p, rel, azure_di=use)
            res.azure_pages += 0 if info.di_cached else info.di_pages     # cached answers are free
            if azure and not use and info.scan_pages:
                res.report.append(f"{rel}: Azure skipped, over the {azure_max_pages}-page limit of this run")
            if not lines and azure and info.text_pages:              # text PDF: parts-list pages only
                from .azure_di import parts_list_pages
                pages = parts_list_pages(p) or parts_list_pages(p, loose=True)
                if pages and not _within_budget(p, pages, res, azure_max_pages):
                    res.report.append(f"{rel}: Azure skipped, over the {azure_max_pages}-page limit of this run")
                    pages = []
                if pages:
                    di, lines = read_drawing_di_pages(p, rel, pages)
                    res.azure_pages += di.di_pages
                if not lines:
                    # CAD export with its BOM table drawn as lines (skid fabrication drawings): pages as images
                    from .azure_di import outlined_pages
                    # inspection plans, procedures, P&IDs and data sheets hold no parts list worth a page
                    pages = [] if NOT_A_BOM.search(p.name) else outlined_pages(p)
                    if pages and not _within_budget(p, pages, res, azure_max_pages, render=True):
                        res.report.append(f"{rel}: drawn (outlined) pages not read, over the {azure_max_pages}-page "
                                          "limit of this run")
                        pages = []
                    if pages:
                        di, lines = read_drawing_di_pages(p, rel, pages, render=True)
                        res.azure_pages += di.di_pages
                        if lines:
                            res.report.append(f"{rel}: parts list drawn as lines, read from {len(pages)} page "
                                              "image(s) by Azure")
            elif lines and azure and info.text_pages and _qty_share(lines) < 0.5:
                # the text layer found the list but lost its quantity column (13369: thickness read, qty blank,
                # draft AED 0); Azure reads the table as drawn
                from .azure_di import parts_list_pages
                pages = parts_list_pages(p) or parts_list_pages(p, loose=True)
                if pages and _within_budget(p, pages, res, azure_max_pages):
                    di, better = read_drawing_di_pages(p, rel, pages)
                    res.azure_pages += di.di_pages
                    if _qty_share(better) > _qty_share(lines):
                        lines = better
                        res.report.append(f"{rel}: quantities missing in the PDF text, parts list read by Azure")
            said =spec_finish_lines(p) if info.text_pages else []
        except Exception as e:
            res.report.append(f"{rel}: not read ({type(e).__name__})")
            continue
        res.texts += said + ([info.finishes] if info.finishes else [])
        rows = to_rows(lines)
        what = (f"parts list, {len(rows)} lines" if rows else
                "no parts list" + (" (scanned: run with --azure)" if info.scan_pages and not azure else ""))
        res.report.append(f"{rel}: PDF, {what}" + (f"; finish: {info.finishes}" if info.finishes else "")
                          + (f"; {len(said)} spec sentences on finish / material supply" if said else ""))
        if rows:
            n, how = _sets_for(rel, str(folder), wanted) if per_set else (1.0, "item list")
            for r in rows:
                r["sets"], r["block"] = n, f"{Path(rel).stem} ({how})"
            drawing += rows
    rows = excel or drawing                       # an Excel BOM is the customer's own list: it wins
    if excel and len(excel) < 5 and len(drawing) >= 10:
        # a one-line RFQ sheet ('Tank fabrication - 2 Nos', 13957) is not the list: the drawings' parts lists are
        rows = drawing
        res.flags.append(f"Excel file has only {len(excel)} line(s): drawing parts lists used ({len(drawing)} lines)")
    elif excel and drawing:
        res.flags.append("Excel BOM used; drawing parts lists only for cross-checking")
    excel = excel if rows is excel else []
    if not rows:
        res.flags.append("no parts list found in the RFQ: estimator to take off quantities")
        return res
    L = pd.DataFrame(rows).assign(inquiry_id=inquiry_id)
    if excel:                                     # same template sheet in several workbooks: leave out
        L, msgs = mark_template_sheets(L)
        L = L[~L["template_sheet"]]
        res.flags += msgs
    if not excel:
        # an item number in the 'PART NUMBER' column (1, 2 ... 13) is not a part number; it stays in the
        # description so two rows of the same section (1500 and 1200 long) remain two items
        small = L["part_no"].astype(str).str.fullmatch(r"\d{1,3}(\.0)?")
        L.loc[small, "description"] = (L.loc[small, "description"].fillna("") + " [item "
                                       + L.loc[small, "part_no"].astype(str).str.replace(".0", "", regex=False) + "]")
        L.loc[small, "part_no"] = None
        if any("1 frame assumed" in str(b) for b in L["block"]):
            res.flags.append("number of frames not given: quantities are for 1 frame (use --sets)")
    L = L[L["part_no"].notna() | L["description"].notna() | L["profile"].notna()]
    res.need = need_from_lines(L)
    res.need["source"] = ("drawing: " if not excel else "Excel BOM: ") + res.need["source"].astype(str)
    return res


_NUM_SIZE = re.compile(r"\s*\d+(?:\.\d+)?(?:\s*[xX]\s*\d+(?:\.\d+)?)?\s*")


# a cost row in a customer's (or a copied) priced list is not an item to make
COST_ROW = re.compile(r"^\s*(materials?|transport\w*|consumables?|overheads?|margin|profit|contingency|labou?r|"
                      r"fabrication|painting|testing|packing|handling)\b\s*(cost|charges?|nos\.?)?\s*$", re.I)


def skid_need(need: pd.DataFrame) -> list[dict]:
    """Customer need lines -> the item list the skid / spool / package generator prices (packages 2-5, 10, 11):
    one description with the size, schedule, rating and material in words, so the price library can key it."""
    out = []
    for r in need.itertuples(index=False):
        g = lambda c: getattr(r, c, None) if isinstance(getattr(r, c, None), str) else None
        size = g("profile")
        if size and _NUM_SIZE.fullmatch(size):          # a bare '2' or '10 x 8' in a size column = inches
            size = re.sub(r"(\d+(?:\.\d+)?)", r'\1"', size)
        parts = [g("description"), size if size and size not in (g("description") or "") else None,
                 g("piping"), g("material") or g("spec_material")]
        desc = " ".join(p for p in parts if p)
        if not desc or COST_ROW.match(g("description") or ""):
            continue
        qty = getattr(r, "qty", None)
        sets = getattr(r, "sets", None)
        qty = (qty if qty == qty and qty else 1.0) * (sets if sets == sets and sets else 1.0)
        kg = getattr(r, "total_weight_kg", None)
        out.append({"description": desc, "qty": qty, "uom": g("unit"), "material": g("material") or g("spec_material"),
                    "weight_kg": kg if isinstance(kg, float) and kg == kg and kg > 0 else None})
    return out


def _sets_for(rel: str, folder: str, wanted: list[tuple[str, float]]) -> tuple[float, str]:
    name = Path(rel).name.lower()
    for pat, n in wanted:
        if pat in name:
            return n, f"{n:g} frames, given"
    m = SETS_IN_NAME.search(folder + " " + rel)
    if m:
        return float(m.group(1)), f"{m.group(1)} frames, folder name"
    return 1.0, "1 frame assumed"


def _within_budget(p: Path, pages: list | None, res: RfqRead, limit: int, render: bool = False) -> bool:
    """Would reading this file (whole: pages None; else those pages) stay within the run's page limit?
    Whole documents cost at most 2 pages on the free tier; cached answers cost nothing."""
    import pymupdf
    from .azure_di import CACHE, file_key, render_key
    if render:
        return res.azure_pages + sum(1 for n in pages if not (CACHE / f"{render_key(p, n)}.json").is_file()) <= limit
    h = file_key(p)
    if pages is None:
        if (CACHE / f"{h}.json").is_file():
            return True
        with pymupdf.open(p) as doc:
            cost = min(2, doc.page_count)
    else:
        cost = sum(1 for n in pages if not (CACHE / f"{h}_p{n}.json").is_file())
    return res.azure_pages + cost <= limit
