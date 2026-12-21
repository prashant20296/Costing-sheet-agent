"""Read a principal's quotation (package 6 trading) from the inquiry folder: item, qty, unit, unit price, currency.

Quotes come in every layout (cunova PDF with one value per line, supplier Excel sheets, Chinese mill PDFs), so
the reader does not look for a known layout. A price line is accepted only when it proves itself:
    quantity x unit price = line total   (within 1 %)
which a spec sheet, an MTO without prices or a page number never does. The item text is the nearest line with
words next to those numbers. Currency: EUR / USD / AED / GBP named in the file (EUR if '€').
UEM's own files (costing, proposals, our offers) are never read as the principal's quote.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

OURS = re.compile(r"(^|[^a-z])uem([^a-z]|$)|techno[- ]?commercial|costing|estimation", re.I)  # '14006_UEM_ Quote'
_NUM = re.compile(r"^\s*-?\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d+)?\s*$|^\s*-?\d+(?:[.,]\d+)?\s*$")
_CUR = [("EUR", re.compile(r"\beur\b|€|euro", re.I)), ("USD", re.compile(r"\busd\b|us\s*\$|\$", re.I)),
        ("GBP", re.compile(r"\bgbp\b|£", re.I)), ("AED", re.compile(r"\baed\b|dirham", re.I))]
_UNIT = re.compile(r"^(m|mtr|pc|pcs|ea|each|no|nos|kg|set|sets|lot|len|length)\.?$", re.I)
_WORDS = re.compile(r"[A-Za-z]{3,}")
_NOISE = re.compile(r"taric|mtc\b|page\s*\d|total\s*net|net\s*value|^pos\b|quotation\s*no|vat\b", re.I)


@dataclass
class QuoteLine:
    description: str
    qty: float
    uom: str | None
    principal_price: float
    total: float
    currency: str
    source: str


@dataclass
class Quote:
    file: str
    currency: str
    lines: list = field(default_factory=list)
    priced_words: bool = False          # 'unit price', 'total price', 'amount' ... seen in the file


MIN_TOTAL = 500                         # below this a 'quote' is a dimension table, not a price list
PRICE_WORDS = re.compile(r"unit\s*price|price\s*(eur|usd|aed)|total\s*(net\s*)?(price|value|amount)|extended\s*price|"
                         r"\bamount\b|\brate\b|quotation|\boffer\b", re.I)


_CUR_TOKEN = re.compile(r"^(usd|uso|us\$|eur|aed|gbp|€|\$|£)\s*|\s*(usd|uso|eur|aed|gbp|€|\$|£)$", re.I)


def to_number(s: str, comma_decimal: bool) -> float | None:
    s = _CUR_TOKEN.sub("", str(s).strip()).replace(" ", "")     # 'USD 16,784.55' (ERA), '11,40 €'
    if not s:
        return None
    if not _NUM.match(s):
        return None
    if comma_decimal:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def comma_decimal_style(text: str) -> bool:
    """'2.649,00' / '11,40' (European) or '2,649.00' (English)?"""
    eu = len(re.findall(r"\d,\d{2}\b(?!\d)", text))
    en = len(re.findall(r"\d\.\d{2}\b(?!\d)", text))
    return eu > en


def currency_of(text: str) -> str:
    counts = [(len(p.findall(text)), c) for c, p in _CUR]
    n, c = max(counts)
    return c if n else "EUR"


def _triple(nums: list[float]) -> tuple[float, float, float] | None:
    """Three numbers in reading order where a x b = c (qty, unit price, total)."""
    for i in range(len(nums)):
        for j in range(i + 1, len(nums)):
            for k in range(j + 1, len(nums)):
                q, p, t = nums[i], nums[j], nums[k]
                if q > 0 and p > 0 and t > 0 and t >= p and abs(q * p - t) <= 0.01 * t + 0.01:
                    return q, p, t
    return None


def lines_from_text(lines: list[str], source: str) -> list[QuoteLine]:
    text = "\n".join(lines)
    euro, cur = comma_decimal_style(text), currency_of(text)
    lines = [x.strip() for x in lines]
    out, i = [], 0
    while i < len(lines):
        window = lines[i:i + 9]
        nums, idx = [], []
        for k, s in enumerate(window):
            v = to_number(s, euro)
            if v is not None:
                nums.append(v)
                idx.append(k)
            elif len(nums) and _WORDS.search(s) and not _UNIT.match(s.split("/")[-1].strip()):
                break                                   # words end a row of numbers
        tr = _triple(nums) if len(nums) >= 3 else None
        if not tr or not idx or idx[0] > 2:
            i += 1
            continue
        end = i + idx[nums.index(tr[2])]
        unit = next((s.strip(". ") for s in window[:end - i + 1] if _UNIT.match(s.split("/")[-1].strip())), None)
        before = [s for s in lines[max(0, i - 3):i + idx[0]] if _WORDS.search(s) and not _NOISE.search(s)]
        after = [s for s in lines[end + 1:end + 4] if _WORDS.search(s) and not _NOISE.search(s)]
        desc = (after[0] if after else before[-1] if before else "")
        if desc:
            out.append(QuoteLine(desc, tr[0], unit, tr[1], tr[2], cur, source))
        i = end + 1
    return out


def lines_from_rows(rows: list[tuple], source: str) -> list[QuoteLine]:
    flat = " ".join(str(v) for r in rows for v in r if v is not None)
    cur = currency_of(flat)
    out = []
    for r in rows:
        nums = [float(v) for v in r if isinstance(v, (int, float)) and not isinstance(v, bool)]
        tr = _triple(nums)
        if not tr:
            continue
        texts = [str(v) for v in r if isinstance(v, str) and _WORDS.search(v)]
        if not texts:
            continue
        unit = next((t for t in texts if _UNIT.match(t.strip())), None)
        desc = max((t for t in texts if t != unit), key=len, default="")
        if desc:
            out.append(QuoteLine(desc.strip(), tr[0], unit, tr[1], tr[2], cur, source))
    return out


def read_quote(path: Path, rel: str | None = None) -> Quote:
    path = Path(path)
    rel = rel or path.name
    if path.suffix.lower() == ".pdf":
        import pymupdf
        with pymupdf.open(path) as doc:
            lines = [ln for pg in doc for ln in pg.get_text().splitlines()]
        ql = lines_from_text(lines, rel)
        text = "\n".join(lines)
        return Quote(rel, currency_of(text), ql, bool(PRICE_WORDS.search(text)))
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ql, words = [], False
            for ws in wb.worksheets:
                rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
                ql += lines_from_rows(rows, f"{rel} [{ws.title}]")
                words = words or bool(PRICE_WORDS.search(" ".join(str(v) for r in rows[:60] for v in r if v)))
        finally:
            wb.close()
        return Quote(rel, ql[0].currency if ql else "EUR", ql, words)
    return Quote(rel, "EUR")


def find_quotes(folder: Path) -> list[Quote]:
    """Every file in the folder that reads as a priced quote (not ours), best first: most priced lines, then the
    latest revision ('R1' over 'R0')."""
    from .rfq_draft import OUR_FOLDERS
    from .rfq_items import OUR_LETTER
    folder = Path(folder)
    out = []
    for p in sorted(folder.rglob("*")):
        if p.suffix.lower() not in (".pdf", ".xlsx", ".xlsm") or "~$" in p.name or OURS.search(p.name):
            continue
        rel = str(p.relative_to(folder))
        if OUR_FOLDERS.search(str(Path(rel).parent)) or OURS.search(str(Path(rel).parent)):
            continue                                    # PROPOSAL\R0\...: our own price sheets
        try:
            q = read_quote(p, rel)
        except Exception:
            continue
        if not q.lines or sum(l.total for l in q.lines) < MIN_TOTAL or not q.priced_words:
            continue                                    # a drawing's dimension table can pass a x b = c by chance
        if p.suffix.lower() == ".pdf":
            import pymupdf
            with pymupdf.open(p) as doc:
                if OUR_LETTER.search(doc[0].get_text()):
                    continue                            # our own offer to the customer
        out.append(q)
    rev = lambda q: int(m.group(1)) if (m := re.search(r"[_\- ]R(\d)\b", q.file, re.I)) else 0
    return sorted(out, key=lambda q: (rev(q), len(q.lines)), reverse=True)     # the latest revision first
