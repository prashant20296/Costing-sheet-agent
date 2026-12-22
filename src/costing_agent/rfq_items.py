"""Items a customer asks for, read from the RFQ folder, for the line-priced packages 1, 7 and 9.

    P1 enclosures   'PANEL DIMENSIONS 4600 (W) x 1450 (D) x 2250 (H)'   -> enclosure.items_from_rfq_text
    P7 windsocks    'Windsock pole 6 m illuminated, HDG - 2 Nos'          -> poles.item_from_text
    P9 sunshades    'GRP sunshade 450 W x 400 D x 300 H - 50 Nos'         -> sunshades (GRP needs a size)

Lines come from the customer's Excel item lists (description + qty columns), the text of PDFs and Word files
(first pages), and cached Azure answers of scanned PDFs (no page is spent here). UEM's own files are left out.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .enclosure import _QTY, items_from_rfq_text, parse_dims, rfq_text_lines
from .rfq_files import rfq_files

MAX_PAGES = 5


def rfq_lines(folder: Path) -> list[tuple[str, float | None, str]]:
    """(text, qty or None, file) for every candidate line of an RFQ folder."""
    from .rfq_bom import read_bom
    folder = Path(folder)
    out = []
    for p, rel in rfq_files(folder):                  # mails, old Office files and archives included
        if p.suffix.lower() in (".xlsx", ".xlsm"):
            try:
                for ln in read_bom(p, rel):
                    text = " ".join(x for x in (ln.description, ln.profile, ln.material) if x)
                    if text:
                        out.append((text, ln.qty, rel))
            except Exception:
                pass
            continue
        lines = (p.read_text(encoding="utf-8", errors="replace").splitlines() if p.suffix == ".txt"
                 else rfq_text_lines([p], max_pages=MAX_PAGES))
        if p.suffix.lower() == ".pdf" and sum(len(x.strip()) for x in lines) < 200:
            lines += _azure_lines(p)
        if OUR_LETTER.search(" ".join(lines[:200])):
            continue                     # a copy of our own quotation filed with the RFQ: never customer input
        lines = [x.strip() for x in lines if x and x.strip()]
        for i, s in enumerate(lines):
            q = _qty(s)
            if q is None:                # a table row split over lines: 'Windsock pole 6 m' / '2' / 'Nos'
                nxt = " ".join(lines[i + 1:i + 4])
                m = _NEXT_QTY.match(nxt)
                q = float(m.group(1)) if m else None
            out.append((s, q, rel))
    return out


OUR_LETTER = re.compile(r"with\s+reference\s+to\s+your\s+(enquiry|inquiry)|we\s+are\s+pleased\s+to\s+(quote|offer|submit)|"
                        r"our\s+(best\s+)?(prices?|offer|quotation)\s+(for|as)|techno[- ]?commercial\s+(proposal|offer)",
                        re.I)
_NEXT_QTY = re.compile(r"^\s*(\d{1,4})\s*(?:nos?\.?|units?|sets?|pcs|each|ea)?\b(?!\s*(?:m\b|mm|mtr|kg|%))", re.I)
SPEC = re.compile(r"\b(shall|should|must|will|please|refer|reference|minimum|maximum|generally|as per)\b", re.I)


def _azure_lines(p: Path) -> list[str]:
    from .azure_di import CACHE, file_key
    f = CACHE / f"{file_key(p)}.json"
    if not f.is_file():
        return []
    data = json.loads(f.read_text(encoding="utf-8"))
    return [ln.get("content", "") for pg in data.get("pages") or [] for ln in pg.get("lines") or []]


def _qty(s: str) -> float | None:
    m = _QTY.search(s)
    return float(m.group(1)) if m else None


def p1_items(lines, family: str | None = None):
    return items_from_rfq_text([t for t, _q, _f in lines], family=family)


def p7_items(lines) -> list:
    """Windsock / pole lines with a height (or a windsock named); one per kind + height + lit + material."""
    from .poles import item_from_text, kind_of, parse_height
    out, seen = [], set()
    for text, qty, f in lines:
        if len(text) > 300:
            continue
        k = kind_of(text)
        if k not in ("windsock", "pole") or SPEC.search(text):
            continue                                  # spec sentences describe an item, they do not order one
        it = item_from_text(text, qty)
        if it.height_m is None and k != "windsock":
            continue                                  # 'pole' with no height is a word in a spec, not an item
        key = (it.kind, it.height_m, it.lit, it.family)
        if key in seen:
            continue
        seen.add(key)
        if qty is None:
            it.flags.append("quantity not stated on the line: 1 assumed, check the RFQ")
        it.flags.append(f"read from the customer's file {f}: check the wording")
        out.append(it)
    if any(i.height_m for i in out):                  # 'Windsock' as a heading next to 'Windsock pole 6 m'
        out = [i for i in out if i.height_m]
    return out


_GRP = re.compile(r"\bgrp\b|\bfrp\b|fib(re|er)\s*glass|sun\s*shade|canopy", re.I)


def p9_lines(lines) -> list[tuple[str, float | None]]:
    """GRP / sunshade lines with a size (a GRP item is priced by its box area)."""
    out, seen = [], set()
    for text, qty, _f in lines:
        if len(text) > 300 or not _GRP.search(text) or SPEC.search(text):
            continue
        dims = parse_dims(text)
        if not dims:
            continue
        key = tuple(sorted(d for d in dims if d))
        if key in seen:
            continue
        seen.add(key)
        out.append((text, qty))
    return out


def write_item_sheet(path: Path, inquiry_id: str, pkg: int, items: list[tuple[str, float | None, str]]) -> Path:
    """The items the tool read (text, qty, source), for the estimator to correct; draft-rfq --takeoff reads it back."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    example = {1: "SS316L insulated panel 1500 x 800 x 1800 mm", 7: "Windsock pole 6 m SS316 illuminated",
               9: "GRP sunshade 450 (W) x 400 (D) x 300 (H)"}[pkg]
    wb = Workbook()
    ws = wb.active
    ws.title = "Items"
    ws["A1"] = f"Items - inquiry {inquiry_id} (package {pkg})"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = (f"One line per item the customer wants, with size / height, material and quantity, e.g. '{example}'. "
                "Lines below were read from the RFQ: correct, add or delete.")
    for c, h in enumerate(["Item", "Description", "Qty", "Source"], 1):
        cell = ws.cell(4, c, h)
        cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="DDEBF7")
    for k, (t, q, f) in enumerate(items, 1):
        src = f if q else f"{f}; quantity not found: 1 assumed, check"     # a row needs a qty to be read back
        for c, v in enumerate([k, t, q or 1, src], 1):
            ws.cell(4 + k, c, v)
    for col, w in zip("ABCD", (6, 90, 8, 40)):
        ws.column_dimensions[col].width = w
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
