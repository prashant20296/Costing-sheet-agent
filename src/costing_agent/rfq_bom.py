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
    # piping MTO columns (packages 2-5, 10, 11): kept as text next to the description, not as plate sizes
    ("schedule", r"^sch\b|^sch\.|schedule"),
    ("rating", r"rating|^class$|pressure\s*class"),
    ("nps", r"^(nps|nb|dn)\b|nominal\s*(pipe\s*)?(size|dia|bore)|pipe\s*size|^size\s*[\(\[]?\s*(in\b|inch|nps|nb|dn|\")|"
            r"^dia\w*\s*[\(\[]?\s*(in\b|inch|\")"),
    ("end", r"^ends?$|end\s*(type|conn|prep)|facing"),
    ("thickness", r"thick|^thk|^t\.?$|^t\s*\(mm\)"),
    ("width", r"^width|^w\.?$|^w\s*\(mm\)"),
    ("length", r"length|^l\.?$|^lg\.?$|^l\s*\(mm\)"),
    ("part_no", r"part\s*(no|number|nr)|item\s*code|^code$|drawing\s*number|^drawing\b|^mark$|article"),
    ("qty_total", r"total\s*qty|total\s*quantit|^t\.?\s*qty|qty\s*total|^total$"),
    ("qty", r"qty|quantit|^nos?\.?$|no\.?\s*of"),
    ("unit", r"^(unit|uom|u\.?o\.?m\.?|unit\s*of\s*measure|unite)$"),
    ("material", r"material|grade|\bmoc\b"),
    ("profile", r"profil|section|^size"),
    ("item", r"^(#|item\s*no\.?|sl\.?\s*no\.?|s\.?\s*nos?\.?|sr\.?\s*no\.?|line\s*item|item|no\.?)$"),
    ("description", r"desc|major\s*items|^items$|^part\s*name|^name$|\btype$"),
]
CORE = {"description", "part_no", "profile"}
MEASURE = {"qty", "qty_total", "length", "width", "thickness", "unit_weight", "profile"}
PIPING = ("nps", "schedule", "rating", "end")


def piping_text(field: str, title: str, v) -> str | None:
    """A piping column's value as words the item price library reads: 2 -> 2", 40 -> SCH 40, 150 -> 150#."""
    s = _txt(v)
    if not s:
        return None
    n = _num(v)
    if field == "nps" and n is not None:
        if re.match(r"\s*dn", title, re.I):
            return f"DN{n:g}"
        return f'{n:g}"'
    if field == "schedule" and not re.search(r"sch|#|lb|class", s, re.I):
        return f"SCH {s}"
    if field == "rating" and n is not None:
        return f"{n:g}#"
    return s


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
    ("beam", r"\b(UB|UC|IPE|HEA|HEB|HEM|ISMB|NPB)\s*-?\s*\d|\bW\s*\d+\s*[xX×]\s*\d"),   # W8x31, not 'W 50mm'
    ("channel", r"\b(UPN|PFC|UPE|ISMC|CHANNEL|CH|C)\s*-?\s*\d|\bC\s*channel|\bchannel\b"),   # CH150X75x18 (12481)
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
    block: str | None = None    # support type / tag the item belongs to ('I-152-A/B-1')
    sets: float | None = None   # how many of that block are ordered (qty is per one block)
    spec_material: str | None = None   # stated once in the BOM header: 'Material: S275'
    spec_finish: str | None = None     # 'Coating: HDG only'
    piping: str | None = None   # piping MTO columns as words: '2" SCH 40 150# RF'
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


BLOCK_HDR = re.compile(r"typical\s*(no|number)|tag\s*(no|number)|support\s*type", re.I)
SPEC_LABELS = {"material": re.compile(r"^(material|moc|grade)\s*:?$", re.I),
               "finish": re.compile(r"^(coating|finish|surface\s*(treatment|protection)|painting)\s*:?$", re.I)}


def sheet_specs(rows: list[tuple]) -> dict[str, str]:
    """'Material | S275', 'Coating | HDG only' stated once in a BOM's header area (first 25 rows)."""
    out: dict[str, str] = {}
    for row in rows[:25]:
        cells = [_txt(v) for v in row]
        if sum(1 for c in cells if c and _num(c) is None) > 4:
            continue                  # a table header row ('MATERIAL | finish | thickness'), not 'Material: S275'
        for i, c in enumerate(cells):
            for key, pat in SPEC_LABELS.items():
                if c and pat.match(c) and key not in out:
                    val = next((v for v in cells[i + 1:i + 4] if v and _num(v) is None), None)
                    if val and len(val) < 60 and not re.fullmatch(r"(m2|m|kgs?|nos?|lots?|sqm|mtr|pcs)\.?", val, re.I):
                        out[key] = val
    return out


def _row_header(row: tuple) -> dict[int, str] | None:
    """Columns of a header row ({col: field}), side table to the right dropped; None if not a header."""
    h = find_header([row], max_scan=1)
    if not h:
        return None
    cols = h[2]
    seen, side = set(), None
    for c in sorted(cols):                 # a second ITEM / description / size column starts a side table
        f = cols[c]
        if f in ("item", "description", "profile", "part_no") and f in seen:
            side = c
            break
        seen.add(f)
    return {c: f for c, f in cols.items() if side is None or c < side}


def block_counts(rows: list[tuple]) -> dict[int, tuple[str, float]]:
    """{row index: (block tag, count)} for blocks headed 'TYPICAL NO | Qty' / 'Tag No | Qty' + 'I-016 | 343'.
    The count applies to the rows after the tag row, until the next block."""
    marks = []
    for i, row in enumerate(rows[:-1]):
        cells = [_txt(v) for v in row]
        if any(c and BLOCK_HDR.search(c) for c in cells) and any(c and re.match(r"^qty|^quantity|^nos", c, re.I) for c in cells):
            nxt = rows[i + 1]
            tag = next((_txt(v) for v in nxt if _txt(v) and _num(v) is None), None)
            cnt = next((_num(v) for v in nxt if _num(v) is not None), None)
            if tag and cnt is not None:          # a count of 0 means: this support type is not ordered
                marks.append((i + 1, tag, cnt))
    # 'I-111 | 6' right above a header row, without a 'TYPICAL NO | Qty' line
    known = {m[0] for m in marks}
    for i, row in enumerate(rows[:-1]):
        if i in known or _row_header(rows[i + 1]) is None or _row_header(row) is not None:
            continue
        texts = [_txt(v) for v in row if _txt(v) and _num(v) is None]
        cnt = next((_num(v) for v in row if _num(v) is not None), None)
        if texts and cnt is not None and re.match(r"^[A-Z]{1,4}-?\d", texts[0]):
            marks.append((i, texts[0], cnt))
    marks.sort()
    out: dict[int, tuple[str, float]] = {}
    for k, (start, tag, cnt) in enumerate(marks):
        end = marks[k + 1][0] - 1 if k + 1 < len(marks) else len(rows)
        for r in range(start + 1, end):
            out[r] = (tag, cnt)
    return out


def read_rows(rows: list[tuple], file_label: str, sheet: str) -> list[NeedLine]:
    """Any table as rows of cells (Excel sheet, PDF table ...) -> need lines."""
    h = find_header(rows)
    if not h:
        return []
    start, span, cols = h
    if span == 1:
        cols = _row_header(rows[start]) or cols

    def fields(cols):
        by: dict[str, list[int]] = {}
        for c, f in cols.items():
            by.setdefault(f, []).append(c)
        return by
    by_field = fields(cols)
    titles = {c: " ".join(_txt(rows[k][c]) or "" for k in range(start, start + span) if c < len(rows[k]))
              for c in cols}
    out, blanks = [], 0
    blocks, specs = block_counts(rows), sheet_specs(rows)
    for r_i in range(start + span, len(rows)):
        row = rows[r_i]
        again = _row_header(row)
        if again and set(again.values()) >= {"description"} and len(again) >= 3:
            by_field = fields(again)       # a repeated header: columns may move block by block
            continue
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
        elif "qty" in by_field and len(by_field["qty"]) == 1 and isinstance(get("qty"), str) and \
                re.fullmatch(r"\s*" + _N + r"\s*(mm|m)\.?\s*", get("qty"), re.I):
            # 'QTY: 1400mm' / '25.70 M' (12599, 13846 drawings): the quantity is a stock length, one piece of it
            m = re.fullmatch(r"\s*" + _N + r"\s*(mm|m)\.?\s*", get("qty"), re.I)
            v = _f(m.group(1))
            ln.qty, ln.length_mm = 1.0, (v if m.group(2).lower() == "mm" else v * 1000)
            src.append("qty col holds a length")
            ln.flags.append(f"quantity column says '{get('qty').strip()}': read as one piece of that length")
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
        if d.get("kind") in SECTION_KINDS and p.get("kind") != "fastener":
            ln.kind = d["kind"]           # 'ANGLE' + '50mm x 50mm x 6mm': the description names the section
        section = ln.kind in SECTION_KINDS
        for key, attr in (("t_mm", "thickness_mm"), ("w_mm", "width_mm"), ("l_mm", "length_mm")):
            if section and key != "t_mm":
                continue                  # a section's 50 x 50 is its shape, not a plate's length x width
            for name, parsed in (("profile", p), ("desc", d)):
                if getattr(ln, attr) is None and parsed.get(key) is not None:
                    setattr(ln, attr, parsed[key])
                    src.append(f"{attr}:parsed({name})")
        if r_i in blocks:
            ln.block, ln.sets = blocks[r_i]
            src.append("sets:block count")
        ln.spec_material, ln.spec_finish = specs.get("material"), specs.get("finish")
        pip = [piping_text(f, titles.get(by_field[f][0], ""), get(f)) for f in PIPING if f in by_field]
        if any(pip):
            ln.piping = " ".join(p for p in pip if p)
            src.append("piping:cols")
        ln.sources = "; ".join(src)
        out.append(ln)
    return _weights_per_line_or_unit(out)


def _weights_per_line_or_unit(lines: list[NeedLine]) -> list[NeedLine]:
    """A weight column can mean one piece or the whole line ('APPROX. WT = qty x 1.18'). Decide per sheet
    from its own plates (L x W x t x 7.85 per piece): if most stated weights are qty x piece, the column
    holds line totals; then unit weight = line weight / qty."""
    votes_line = votes_unit = 0
    for ln in lines:
        if ln.kind == "plate" and ln.length_mm and ln.width_mm and ln.thickness_mm and ln.qty and ln.qty > 1 \
                and ln.unit_weight_kg:
            piece = ln.length_mm * ln.width_mm * ln.thickness_mm * 7.85e-6
            if abs(ln.unit_weight_kg / (ln.qty * piece) - 1) < 0.2:
                votes_line += 1
            elif abs(ln.unit_weight_kg / piece - 1) < 0.2:
                votes_unit += 1
    if votes_line > votes_unit:
        for ln in lines:
            if ln.unit_weight_kg is not None and ln.qty:
                ln.total_weight_kg = ln.total_weight_kg or ln.unit_weight_kg
                ln.unit_weight_kg = round(ln.unit_weight_kg / ln.qty, 4)
                ln.sources += "; weight column = line total (per sheet check), unit = line / qty"
    return lines


# 'UEM Offer 11706 R0 ....docx', 'UEM-12049-R0_Offer.xlsx', '11725- Pricing.xlsx', '110314-TECHNO COMMERCIAL
# COMPLIANCE.xlsx' were read as customer files (22 Dec). A supplier's 'Unifab_OFFER_...' stays: P6 needs it.
UEM_PATH = re.compile(r"(^|[\\/])(R\d+|proposals?|offer[^\\/]*|costing|estimation)([\\/]|$)|^UEM[\s_-]|price|pricing|"
                      r"priced|costing|techno[\s_-]*commercial", re.I)


def is_uem_file(rel_path: str) -> bool:
    """Our own priced BOQ / proposal annexure, not the customer's input."""
    return bool(UEM_PATH.search(rel_path.replace("\\", "/")) or UEM_PATH.search(Path(rel_path).name))


def read_bom(path: Path, file_label: str | None = None) -> list[NeedLine]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        lines, specs = [], {}
        sheets = wb.worksheets
        lot = re.search(r"\blot[\s_-]*(\d+)", Path(path).name, re.I)
        if lot:                    # 'LOT-4 ... weightage.xlsx' with sheets LOT-1, LOT-4, Sheet1: read LOT-4 only
            same = [ws for ws in sheets if re.fullmatch(rf"\s*lot[\s_-]*{lot.group(1)}\s*", ws.title, re.I)]
            if same:
                sheets = same
        for ws in sheets:
            lines += read_sheet(ws, file_label or Path(path).name)
            for k, v in sheet_specs([tuple(r) for r in ws.iter_rows(max_row=25, values_only=True)]).items():
                specs.setdefault(k, v)
        for ln in lines:              # 'Material' / 'Coating' stated once apply to the whole file
            ln.spec_material = ln.spec_material or specs.get("material")
            ln.spec_finish = ln.spec_finish or specs.get("finish")
        return lines
    finally:
        wb.close()


def to_rows(lines: list[NeedLine]) -> list[dict]:
    return [{**asdict(l), "flags": "; ".join(l.flags)} for l in lines]


NEED_VALS = ["description", "profile", "material", "qty", "unit", "length_mm", "width_mm", "thickness_mm",
             "unit_weight_kg", "total_weight_kg", "kind", "size_text", "block", "sets", "spec_material", "spec_finish",
             "piping"]


def need_from_lines(L):
    """Customer need: one row per inquiry + item (part no, else description + size); the same item shows up
    on several sheets, drawings and copies of a file. Keep the line with the most filled fields.
    L: a DataFrame of to_rows() lines with an inquiry_id column."""
    L = L.copy()
    for c in ("block", "sets", "spec_material", "spec_finish", "sources", "piping"):
        if c not in L.columns:
            L[c] = None
    # an item is the same item only within the same block (support type): the angle of type A/B-1 is not B-2's
    # piping MTO: 'Elbow 90' comes in many sizes; the size sits in its own column (profile) or the piping words
    size = L["size_text"].fillna(L["profile"].where(L["size_text"].isna() & L["piping"].notna()).fillna(""))
    # two members of one section and different lengths on one drawing are two items (skid frame BOM: 'MAIN FRAME
    # UPN 200' 3400 and 1951 long); copies of the same row (same length) still fold into one
    dims = L[["length_mm", "width_mm", "thickness_mm"]].apply(
        lambda r: "x".join("" if v != v or v is None else f"{v:g}" for v in r), axis=1) if len(L) else ""
    # (a part number stays the key on its own: the same part on two sheets is one item)
    L["key"] = (L["part_no"].fillna(L["description"].fillna("") + " | " + size + " | " + L["piping"].fillna("")
                                    + " | " + dims) + " @ " + L["block"].fillna(""))
    L["filled"] = L[NEED_VALS].notna().sum(axis=1)
    L["total_qty"] = L["sources"].fillna("").str.contains("qty:total col")   # an order total beats per-system lines
    L = L.sort_values(["inquiry_id", "key", "total_qty", "filled"], ascending=[True, True, False, False])
    return L.groupby(["inquiry_id", "key"], sort=False).agg(
        part_no=("part_no", "first"), **{c: (c, "first") for c in NEED_VALS},
        seen_in=("file", lambda s: len(set(s))), source=("file", "first"), sheet=("sheet", "first"),
        row=("row", "first"),
    ).reset_index().drop(columns="key")


def mark_template_sheets(L):
    """Adds L["template_sheet"] (True = leave out) and returns (L, messages)."""
    L = L.copy()
    msgs = []
    # a sheet found identically in 2+ different files of one RFQ (same name, same support tags) is a shared
    # template or an earlier lot copied along, not this RFQ's scope ('LOT-1' / 'Sheet1' in 12599's three files)
    L["template_sheet"] = False
    if "block" in L.columns:
        sig = (L.dropna(subset=["block"]).groupby(["inquiry_id", "file", "sheet"])["block"]
               .apply(lambda b: "|".join(sorted(set(b)))).reset_index(name="tags"))
        dup = sig.groupby(["inquiry_id", "sheet", "tags"])["file"].transform("nunique") >= 2
        copies = sig[dup & sig["file"].map(lambda f: "copy" not in str(f).lower())]
        if copies.empty:                          # one RFQ folder with no repeated sheet: nothing to leave out
            return L, msgs
        # copies of the same file (a 'wetransfer' re-send) are not templates: they hold the same scope
        keep_one = copies.groupby(["inquiry_id", "sheet", "tags"])["file"].transform(
            lambda f: f.str.replace(r"^.*[\/]", "", regex=True).nunique() >= 2)
        tmpl = copies[keep_one][["inquiry_id", "file", "sheet"]]
        if len(tmpl):
            mark = L.set_index(["inquiry_id", "file", "sheet"]).index.isin(tmpl.set_index(["inquiry_id", "file", "sheet"]).index)
            L.loc[mark, "template_sheet"] = True
            for (inq, sh), g in tmpl.groupby(["inquiry_id", "sheet"]):
                msgs.append(f"{inq}: sheet '{sh}' is identical in {g['file'].nunique()} files: treated as template, left out")
    return L, msgs
