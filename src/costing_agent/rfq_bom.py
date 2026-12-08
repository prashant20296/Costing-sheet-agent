"""Read a customer's Excel BOM / MTO / BOQ into 'need lines' (what the customer wants made).

No fixed layout: each sheet's header row is found by meaning. Every column title is matched to a
field (description, part no, qty, length, thickness ...); headers may span 2-3 rows (merged cells).
Sizes hidden in text ("PL30*210", "L50X50X6", "250mm x 250mm x 10mm", "Anchor plate (16 mm)") are
parsed by parse_profile(). Every value keeps where it came from (file, sheet, row).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import openpyxl

# column title -> field; first match wins, so the order matters
FIELD_RULES: list[tuple[str, str]] = [
    ("price", r"price|rate|amount|cost|\baed\b|\busd\b|value"),
    ("total_weight", r"tot\w*\.?\s*w(gt|eight|t)|total\s*weight|weight\s*total"),
    ("unit_weight", r"unit\s*weight|approx\.?\s*wt|^weight|wt\.?\s*/\s*p|weight\s*in\s*kg"),
    ("thickness", r"thick|^thk|^t\.?$|^t\s*\(mm\)"),
    ("width", r"^width|^w\.?$|^w\s*\(mm\)"),
    ("length", r"length|^l\.?$|^lg\.?$|^l\s*\(mm\)"),
    ("part_no", r"part\s*(no|number|nr)|item\s*code|^code$|drawing\s*number|^drawing\b|^mark$|article"),
    ("qty_total", r"total\s*qty|^t\.?\s*qty|qty\s*total|^total$"),
    ("qty", r"qty|quantit|^nos?\.?$|no\.?\s*of"),
    ("unit", r"^(unit|uom|u\.?o\.?m\.?|unit\s*of\s*measure|unite)$"),
    ("material", r"material|grade|\bmoc\b"),
    ("profile", r"profil|section|^size"),
    ("item", r"^(#|item\s*no\.?|sl\.?\s*no\.?|s\.?\s*nos?\.?|sr\.?\s*no\.?|line\s*item|item|no\.?)$"),
    ("description", r"desc|major\s*items|^items$|^part\s*name|^name$|\btype$"),
]
CORE = {"description", "part_no", "profile"}
MEASURE = {"qty", "qty_total", "length", "width", "thickness", "unit_weight", "profile"}


def field_of(title: str) -> str | None:
    t = re.sub(r"\s+", " ", str(title or "")).strip().lower()
    if not t or len(t) > 60:
        return None
    for name, pat in FIELD_RULES:
        if re.search(pat, t):
            return name
    return None


# ---------------------------------------------------------------- dimensions inside text
_N = r"(\d+(?:[.,]\d+)?)"
_X = r"\s*(?:mm)?\s*[x×*X]\s*"
SECTIONS = [  # (kind, regex) - the size text after the keyword is kept as written
    ("fastener", r"\bbolt|\bnut\b|washer|anchor\s*bolt|\bstud\b"),   # before 'flat': 'flat washer'
    ("beam", r"\b(UB|UC|IPE|HEA|HEB|HEM|W|ISMB|NPB)\s*-?\s*\d"),
    ("channel", r"\b(UPN|PFC|UPE|ISMC|CHANNEL|C)\s*-?\s*\d|\bC\s*channel|\bchannel\b"),
    ("hollow", r"\b(SHS|RHS|CHS|HSS|PIPE|TUBE)\b"),
    ("angle", r"\b(L|ANGLE|EA|UA)\s*-?\s*\d|\bangle\b"),
    ("flat", r"\bFLAT(\s*BAR)?\b|\bFB\s*\d"),
    ("plate", r"\bPL\.?\s*\d|\bplate\b|chequer|grating"),
    ("fastener", r"\bM\d{1,2}\b"),
]
SECTION_KINDS = {"fastener", "beam", "channel", "hollow", "angle", "flat"}
TOTAL_ROW = re.compile(r"^\s*((sub\s*-?\s*|grand\s*)?total\b|(weight|wt\.?)\s*/\s*(pc|piece|set)|weight\s+per\s)", re.I)


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def parse_profile(text) -> dict:
    """{'kind', 'size', 't_mm', 'w_mm', 'l_mm'} from free text; missing values are None."""
    s = str(text or "").strip()
    out = {"kind": None, "size": None, "t_mm": None, "w_mm": None, "l_mm": None}
    if not s:
        return out
    for kind, pat in SECTIONS:
        if re.search(pat, s, re.I):
            out["kind"] = kind
            break
    # PL30*210 / PL 10x200x300 / PL10
    m = re.search(r"\bPL\.?\s*" + _N + r"(?:" + _X + _N + r")?(?:" + _X + _N + r")?", s, re.I)
    if m:
        out["kind"] = "plate"
        out["t_mm"] = _f(m.group(1))
        if m.group(2):
            out["w_mm"] = _f(m.group(2))
        if m.group(3):
            out["l_mm"] = _f(m.group(3))
        out["size"] = m.group(0).strip()
        return out
    # thickness written out: (6 mm), 6mm thk, thk 6, thickness 6, t=6
    m = (re.search(r"\(\s*" + _N + r"\s*mm\s*\)", s, re.I) or re.search(_N + r"\s*mm\s*th(ic)?k", s, re.I)
         or re.search(r"\bth(ic)?k(ness)?\.?\s*[:=]?\s*" + _N, s, re.I) or re.search(r"\bt\s*=\s*" + _N, s, re.I))
    if m:
        out["t_mm"] = _f(m.groups()[-1] if m.re.pattern.startswith(r"\bth") else m.group(1))
    # A x B x C  (angle/channel/hollow: last = wall thickness; plate/flat: smallest = thickness)
    m = re.search(_N + _X + _N + r"(?:" + _X + _N + r")?", s)
    if m:
        nums = [_f(g) for g in m.groups() if g]
        out["size"] = m.group(0).strip()
        if out["kind"] in ("angle", "channel", "hollow") and len(nums) == 3:   # beams: 3rd is kg/m
            out["t_mm"] = out["t_mm"] or nums[2]
        elif out["kind"] in ("plate", "flat", None) and out["kind"] != "fastener":
            if len(nums) == 3:
                big, mid, small = sorted(nums, reverse=True)
                out["t_mm"] = out["t_mm"] or small
                out["l_mm"], out["w_mm"] = big, mid
                out["kind"] = out["kind"] or "plate"
            elif len(nums) == 2 and out["kind"] == "flat":
                out["w_mm"], out["t_mm"] = max(nums), out["t_mm"] or min(nums)
    elif out["kind"] in ("beam", "channel", "hollow", "angle"):
        m = re.search(r"\b[A-Z]{1,5}\s*-?\s*\d[\d.,xX×*/\s]*", s)
        out["size"] = m.group(0).strip() if m else None
    return out


# ---------------------------------------------------------------- sheet reading
@dataclass
class NeedLine:
    file: str
    sheet: str
    row: int
    item: str | None = None
    part_no: str | None = None
    description: str | None = None
    profile: str | None = None
    material: str | None = None
    qty: float | None = None
    unit: str | None = None
    length_mm: float | None = None
    width_mm: float | None = None
    thickness_mm: float | None = None
    unit_weight_kg: float | None = None
    total_weight_kg: float | None = None
    kind: str | None = None
    size_text: str | None = None
    sources: str = ""           # which value came from which column / parse, e.g. "t:parsed(desc)"
    flags: list = field(default_factory=list)


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"\s*" + _N + r"\s*(mm|kg|m|nos?|pcs)?\.?\s*", str(v), re.I)
    return _f(m.group(1)) if m else None


def _txt(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s or None


def find_header(rows: list[tuple], max_scan: int = 40) -> tuple[int, int, dict[int, str]] | None:
    """(first header row index, number of header rows, {column: field}) or None. Rows are 0-based."""
    best = None
    for i in range(min(max_scan, len(rows))):
        for span in (1, 2, 3):
            if i + span > len(rows):
                break
            width = max(len(r) for r in rows[i:i + span])
            cols: dict[int, str] = {}
            for c in range(width):
                parts = [_txt(rows[k][c]) for k in range(i, i + span) if c < len(rows[k])]
                parts = [p for p in parts if p and _num(p) is None]
                f = field_of(" ".join(parts)) if parts else None
                if f:
                    cols[c] = f
            fields = set(cols.values())
            if not fields & CORE or not fields & MEASURE:
                continue
            score = len(fields - {"price"}) - 0.5 * (span - 1)
            if best is None or score > best[0]:
                best = (score, i, span, cols)
    if best is None or best[0] < 2.5:
        return None
    return best[1], best[2], best[3]


def read_sheet(ws, file_label: str) -> list[NeedLine]:
    return read_rows([tuple(r) for r in ws.iter_rows(values_only=True)], file_label, ws.title)


def read_rows(rows: list[tuple], file_label: str, sheet: str) -> list[NeedLine]:
    """Any table as rows of cells (Excel sheet, PDF table ...) -> need lines."""
    h = find_header(rows)
    if not h:
        return []
    start, span, cols = h
    by_field: dict[str, list[int]] = {}
    for c, f in cols.items():
        by_field.setdefault(f, []).append(c)
    out, blanks = [], 0
    for r_i in range(start + span, len(rows)):
        row = rows[r_i]
        get = lambda f, i=0: row[by_field[f][i]] if f in by_field and by_field[f][i] < len(row) else None
        desc, part, prof = _txt(get("description")), _txt(get("part_no")), _txt(get("profile"))
        if not any(_txt(v) for v in row):
            blanks += 1
            if blanks >= 15:
                break
            continue
        blanks = 0
        first = next((_txt(v) for v in row if _txt(v)), "") or ""
        if re.match(r"(sub\s*-?\s*)?total\b", first, re.I) or not (desc or part or prof) \
                or (desc and TOTAL_ROW.match(desc)):
            continue                                   # totals and 'Weight/Pc.' rows are not items
        if all(_num(get(f)) is None for f in ("qty", "qty_total", "length", "thickness", "unit_weight")) \
                and not (prof and parse_profile(prof)["size"]) and not part:
            continue                                   # a section title or note, not a line
        ln = NeedLine(file=file_label, sheet=sheet, row=r_i + 1, item=_txt(get("item")), part_no=part,
                      description=desc, profile=prof, material=_txt(get("material")), unit=_txt(get("unit")))
        src = []
        if "qty_total" in by_field and _num(get("qty_total")) is not None:
            ln.qty, _ = _num(get("qty_total")), src.append("qty:total col")
        elif "qty" in by_field:
            vals = [_num(row[c]) for c in by_field["qty"] if c < len(row)]
            vals = [v for v in vals if v is not None]
            if vals:
                ln.qty = sum(vals) if len(by_field["qty"]) > 1 else vals[0]
                src.append("qty:col" if len(by_field["qty"]) == 1 else f"qty:sum of {len(by_field['qty'])} cols")
                if len(by_field["qty"]) > 1:
                    ln.flags.append("qty summed over several columns (systems/areas): check")
        for f, attr in (("length", "length_mm"), ("width", "width_mm"), ("thickness", "thickness_mm"),
                        ("unit_weight", "unit_weight_kg"), ("total_weight", "total_weight_kg")):
            v = _num(get(f))
            if v is not None:
                setattr(ln, attr, v)
                src.append(f"{attr}:col")
        # metres or millimetres? BOM lengths below 20 are taken as metres
        for attr in ("length_mm", "width_mm"):
            v = getattr(ln, attr)
            if v is not None and 0 < v < 20:
                setattr(ln, attr, round(v * 1000, 1))
                src.append(f"{attr}:m->mm")
        p = parse_profile(prof) if prof else {"kind": None, "size": None}
        d = parse_profile(desc) if desc else {"kind": None, "size": None}
        best = p if p.get("size") or p.get("kind") else d
        ln.kind, ln.size_text = best.get("kind") or d.get("kind"), best.get("size") or d.get("size")
        if d.get("kind") in SECTION_KINDS and p.get("kind") in (None, "plate"):
            ln.kind = d["kind"]           # 'ANGLE' + '50mm x 50mm x 6mm': the description names the section
        section = ln.kind in SECTION_KINDS
        for key, attr in (("t_mm", "thickness_mm"), ("w_mm", "width_mm"), ("l_mm", "length_mm")):
            if section and key != "t_mm":
                continue                  # a section's 50 x 50 is its shape, not a plate's length x width
            for name, parsed in (("profile", p), ("desc", d)):
                if getattr(ln, attr) is None and parsed.get(key) is not None:
                    setattr(ln, attr, parsed[key])
                    src.append(f"{attr}:parsed({name})")
        ln.sources = "; ".join(src)
        out.append(ln)
    return out


UEM_PATH = re.compile(r"(^|[\\/])(R\d+|proposals?|offer[^\\/]*|costing|estimation)([\\/]|$)|^UEM_|price|priced", re.I)


def is_uem_file(rel_path: str) -> bool:
    """Our own priced BOQ / proposal annexure, not the customer's input."""
    return bool(UEM_PATH.search(rel_path.replace("\\", "/")) or UEM_PATH.search(Path(rel_path).name))


def read_bom(path: Path, file_label: str | None = None) -> list[NeedLine]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        lines = []
        for ws in wb.worksheets:
            lines += read_sheet(ws, file_label or Path(path).name)
        return lines
    finally:
        wb.close()


def to_rows(lines: list[NeedLine]) -> list[dict]:
    return [{**asdict(l), "flags": "; ".join(l.flags)} for l in lines]
