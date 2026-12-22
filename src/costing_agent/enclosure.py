"""Package 1 (enclosures, panels, cabinets, shelters, frames): size-based draft costing.

A P1 costing tab costs one enclosure type ('WHCP Panel 1600 (L) x 1000 (W) x 1800+200 mm (H) - 24 Nos.').
The RFQ gives type, outside size, quantity and material, rarely a BOM. So the draft works from size:
  weight per unit = surface area of the box x kg/m2 of similar past tabs (same type and material, nearest size)
  costs           = AED/kg per category of those same tabs (material, labour, painting, accessories ...)
  contingency and margin = their median %.
A second, independent check is the price per m2 of the same tabs.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

from .generator import material_hint

_NUM = r"(\d{2,5}(?:\.\d+)?(?:\s*\+\s*\d{2,4})?)"
_TAG = r"\s*(?:mm)?\s*(?:\(?\s*(?:length|width|height|depth|[LWHD](?![a-wyz]))\s*\)?)?\s*(?:mm)?\s*"
_DIMS = re.compile(_NUM + _TAG + r"[x×X\*]\s*" + _NUM + _TAG + r"(?:[x×X\*]\s*" + _NUM + _TAG + r")?", re.I)
_QTY = re.compile(r"[-–:]\s*(\d{1,4})\s*(?:nos|no\.|units?|sets?|pcs)\b", re.I)

TYPES = [
    ("frame", r"\bframe|\brack\b|stand\b|skid|support|structure"),
    ("shelter", r"shelter|\bshed\b|canopy|sunshade|kiosk|house|cabin\b|container"),
    ("tank", r"\btank|drip\s*tray|\btray\b|vessel"),
    ("panel", r"panel|enclosure|cabinet|\bbox\b|\bjb\b|junction|cubicle|console|housing|cabin"),
]


def _mm(s: str) -> float:
    return sum(float(p) for p in re.split(r"\s*\+\s*", s))      # '1800+200' = body + canopy/plinth


def parse_dims(text) -> tuple[float, float, float | None] | None:
    """Outside size in mm from a title or offer line: 'L x W x H' (the order the text gives)."""
    m = _DIMS.search(str(text or ""))
    if not m:
        return None
    a, b, c = m.group(1), m.group(2), m.group(3)
    vals = [_mm(a), _mm(b)] + ([_mm(c)] if c else [])
    if any(v < 20 or v > 20000 for v in vals):
        return None
    return (vals[0], vals[1], vals[2] if len(vals) == 3 else None)


def parse_qty(text) -> float | None:
    m = _QTY.search(str(text or ""))
    return float(m.group(1)) if m else None


def object_type(text) -> str:
    """The type word that comes first: 'Panel enclosure including accumulator rack' is a panel,
    'Accumulator rack for panel' a frame, 'panel with canopy' a panel."""
    t = str(text or "").lower()
    hits = [(m.start(), name) for name, pat in TYPES for m in [re.search(pat, t)] if m]
    return min(hits)[1] if hits else "other"


def box_area_m2(dims) -> float | None:
    """Surface area of the closed box; a 2-dimension size (frame W x H) counts one face."""
    if not dims:
        return None
    a, b, c = (d / 1000 if d else None for d in dims)
    if c is None:
        return round(a * b, 4)
    return round(2 * (a * b + a * c + b * c), 4)


# ----------------------------------------------------------------------------- history of P1 tabs
def _tab_family(boq: list[dict], title: str) -> str:
    hint = material_hint(title)
    if hint:
        return hint
    kg: dict[str, float] = {}
    for b in boq:
        fam = material_hint(b.get("material")) or material_hint(b.get("description"))
        if fam and (b.get("total_weight_kg") or 0) > 0:
            kg[fam] = kg.get(fam, 0) + b["total_weight_kg"]
    return max(kg, key=kg.get) if kg else "steel"


def _rate(item: dict) -> float | None:
    if (item.get("rate") or 0) > 1:
        return item["rate"]
    if (item.get("total") or 0) > 0 and (item.get("qty") or 0) > 0:
        return item["total"] / item["qty"]
    return None


def load_tabs(batch_dir: Path) -> pd.DataFrame:
    """One row per past costing tab that names a size: type, size, material, kg/unit and costs per kg."""
    rows = []
    for f in sorted(Path(batch_dir).glob("*/*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cust = (d.get("offer") or {}).get("customer") or ""
        for s in (d.get("costing") or {}).get("scenarios", []):
            if s.get("layout") in (None, "other", "trading", "priced_boq"):
                continue
            title = s.get("title") or s.get("sheet") or ""
            dims = parse_dims(title)
            sets, kg = s.get("sets") or 0, s.get("total_weight_kg") or 0
            total = (s.get("totals") or {}).get("final_total") or 0
            if not dims or sets <= 0 or kg <= 0 or total <= 0:
                continue
            area = box_area_m2(dims)
            kg_unit = kg / sets
            if not area or not 2 <= kg_unit / area <= 250 or not 4 <= total / kg <= 400:
                continue          # weight, sets or total mis-read: not a usable reference
            per_kg: dict[str, float] = {}
            for ln in s.get("lines", []):
                cat = ln.get("category") or "other"
                if cat in ("margin", "contingency") or not ln.get("amount"):
                    continue
                per_kg[cat] = per_kg.get(cat, 0) + ln["amount"] / kg
            t = s.get("totals") or {}
            # the offer line this tab was quoted as (unit rate within 10 %): its wording is the customer's,
            # the same kind of text a new RFQ gives, so neighbours are searched on it
            unit = total / sets
            offer_txt = next((it.get("description") for it in (d.get("offer") or {}).get("items") or []
                              if it.get("description") and _rate(it) and abs(_rate(it) / unit - 1) <= 0.10), None)
            rows.append({"job": f.parent.name, "sheet": s.get("sheet"), "title": title, "customer": cust,
                         "text": f"{title} {offer_txt or ''}".strip(), "offer_matched": bool(offer_txt),
                         "type": object_type(f"{title} {offer_txt or ''}"),
                         "family": _tab_family(s.get("boq", []), title),
                         "L": dims[0], "W": dims[1], "H": dims[2], "area_m2": area, "sets": sets,
                         "kg_unit": round(kg_unit, 2), "kg_m2": round(kg_unit / area, 3),
                         "price_unit": round(total / sets, 2), "price_m2": round(total / sets / area, 2),
                         "margin_pct": t.get("margin_pct_effective"),
                         "contingency_pct": t.get("contingency_pct_effective"),
                         **{f"kg:{c}": round(v, 4) for c, v in per_kg.items()}})
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- draft
@dataclass
class EncItem:
    label: str
    type: str
    family: str
    dims: tuple
    qty: float
    area_m2: float | None = None
    kg_m2: float | None = None
    kg_unit: float | None = None
    refs: list = field(default_factory=list)       # past tabs used: 'job/sheet'
    why: str = ""
    costs: list = field(default_factory=list)      # (category, basis, base, rate, amount, source)
    unit_price: float | None = None
    check_price_m2: float | None = None            # median price per m2 of the refs: sets the price level
    flags: list = field(default_factory=list)


_WORD = re.compile(r"[a-z][a-z0-9]+")


def _tokens(text) -> list[str]:
    """Words without numbers (sizes are compared separately) plus word pairs ('double wall')."""
    w = _WORD.findall(re.sub(r"\d+", " ", str(text or "").lower()))
    return w + [f"{a} {b}" for a, b in zip(w, w[1:])]


def _vector(tokens: list[str], idf: dict) -> dict:
    v: dict[str, float] = {}
    for t in tokens:
        if t in idf:
            v[t] = v.get(t, 0) + idf[t]
    n = math.sqrt(sum(x * x for x in v.values())) or 1.0
    return {t: x / n for t, x in v.items()}


def text_similarity(query: str, texts: list[str]) -> list[float]:
    """TF-IDF cosine of the query against each text (idf from the texts; words seen once are ignored)."""
    docs = [_tokens(t) for t in texts]
    df: dict[str, int] = {}
    for d in docs:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    n = len(docs)
    idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items() if c >= 2}
    q = _vector(_tokens(query), idf)
    return [sum(q.get(t, 0) * x for t, x in _vector(d, idf).items()) for d in docs]


def similarity_matrix(texts: list[str]):
    """All-pairs TF-IDF cosine in one pass (same rules as text_similarity); a numpy array n x n."""
    import numpy as np
    docs = [_tokens(t) for t in texts]
    df: dict[str, int] = {}
    for d in docs:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    n = len(docs)
    idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items() if c >= 2}
    vocab = {t: i for i, t in enumerate(idf)}
    m = np.zeros((n, len(vocab)), dtype=np.float32)
    for r, d in enumerate(docs):
        for t, x in _vector(d, idf).items():
            m[r, vocab[t]] = x
    return m @ m.T


# distance = |log area ratio| + W_TEXT x (1 - text similarity) + W_FAMILY x (other material) + W_TYPE x (other type)
# W_TEXT 2 and k 5 were the best of a small grid in the leave-one-out back-test (scripts/backtest_p1.py)
W_TEXT, W_FAMILY, W_TYPE, K = 2.0, 1.0, 0.5, 5


def neighbours(tabs: pd.DataFrame, item: "EncItem", exclude: str | None, k: int = K):
    pool = tabs[tabs["job"] != exclude] if exclude else tabs
    if pool.empty:
        return pool, "no past tabs"
    sim = pd.Series(text_similarity(item.label, list(pool["text"])), index=pool.index)
    dist = ((pool["area_m2"].map(math.log) - math.log(item.area_m2)).abs() + W_TEXT * (1 - sim)
            + W_FAMILY * pool["family"].ne(item.family) + W_TYPE * pool["type"].ne(item.type))
    nb = pool.assign(dist=dist.round(3), sim=sim.round(3)).nsmallest(k, "dist")
    same = int((nb["family"].eq(item.family) & nb["type"].eq(item.type)).sum())
    return nb, f"{same} of {len(nb)} same type and material; nearest by size and wording"


def price_item(item: EncItem, tabs: pd.DataFrame, exclude: str | None = None) -> EncItem:
    """Price level: median price per m2 of the nearest past tabs x this box's area.
    Build-up: weight from their kg/m2, each cost category from their AED/kg, then scaled together so the
    build-up adds up to that price level (the scale factor is shown; far from 1 = references disagree)."""
    item.area_m2 = box_area_m2(item.dims)
    if not item.area_m2:
        item.flags.append("no size: estimator to price")
        return item
    nb, why = neighbours(tabs, item, exclude)
    if nb.empty:
        item.flags.append("no comparable past tab")
        return item
    item.refs = [f"{r.job}/{r.sheet}" for r in nb.itertuples()]
    item.why = why
    item.kg_m2 = round(float(median(nb["kg_m2"])), 3)
    item.kg_unit = round(item.kg_m2 * item.area_m2, 2)
    item.check_price_m2 = round(float(median(nb["price_m2"])), 2)
    target = item.check_price_m2 * item.area_m2 * item.qty
    kg = item.kg_unit * item.qty
    names = ", ".join(item.refs)
    raw = []
    for c in [c for c in nb.columns if c.startswith("kg:")]:
        vals = nb[c].fillna(0.0)
        m = float(median(vals))
        if m > 0:
            raw.append((c[3:], m, int((vals > 0).sum())))
    pcts = []
    for cat, col in (("contingency", "contingency_pct"), ("margin", "margin_pct")):
        vals = [v for v in nb[col] if v is not None and not pd.isna(v) and 0 < v < 60]
        if vals:
            pcts.append((cat, round(float(median(vals)), 2), len(vals)))
    direct = sum(kg * m for _, m, _ in raw)
    gross = direct
    for _, pct, _ in pcts:
        gross *= 1 + pct / 100
    scale = target / gross if gross > 0 else 1.0
    for cat, m, used in raw:
        rate = round(m * scale, 4)
        item.costs.append((cat, "per_kg", round(kg, 2), rate, round(kg * rate, 2),
                           f"median AED/kg of past tabs {names} (used in {used}), x{scale:.2f} to their price/m2"))
    base = sum(c[4] for c in item.costs)
    for cat, pct, n in pcts:
        amt = round(base * pct / 100, 2)
        item.costs.append((cat, "pct", round(base, 2), pct, amt, f"median % of {n} of the past tabs"))
        base += amt
    total = sum(c[4] for c in item.costs)
    item.unit_price = round(total / item.qty, 2) if item.qty else None
    if not 0.65 <= scale <= 1.5:
        item.flags.append(f"references disagree: weight x AED/kg gives {gross / item.qty:,.0f} per unit, "
                          f"price/m2 gives {target / item.qty:,.0f}: check")
    if nb["sim"].max() < 0.2:
        item.flags.append("no past tab with similar wording: check type/scope")
    return item


def complete_size(dims: list, kind_text: str, tabs: pd.DataFrame, k: int = 5) -> tuple[list, str | None]:
    """A box with one of L, W, H missing: the missing one = median of the k past boxes of the same type whose two
    known sizes are closest. Returns (dims, note) - note None when nothing was assumed."""
    miss = [i for i, d in enumerate(dims) if not d]
    if len(miss) != 1 or tabs is None or tabs.empty:
        return dims, None
    cols = ["L", "W", "H"]
    known = [i for i in range(3) if i != miss[0]]
    typ = object_type(kind_text)
    pool = tabs.dropna(subset=cols)
    pool = pool[(pool[cols] > 0).all(axis=1)]
    if typ != "other" and (pool["type"] == typ).sum() >= k:
        pool = pool[pool["type"] == typ]
    if pool.empty:
        return dims, None
    dist = sum((pool[cols[i]].map(math.log) - math.log(dims[i])).abs() for i in known)
    near = pool.assign(d=dist).nsmallest(k, "d")
    val = float(median(near[cols[miss[0]]]))
    out = list(dims)
    out[miss[0]] = round(val, -1)
    return out, (f"{['length', 'width', 'height'][miss[0]]} {out[miss[0]]:g} mm assumed from {len(near)} similar "
                 f"past boxes: check")


def item_from_text(text: str, qty: float | None = None, family: str | None = None) -> EncItem | None:
    dims = parse_dims(text)
    if not dims:
        return None
    fam = family or material_hint(text)
    it = EncItem(label=str(text), type=object_type(text), family=fam or "steel", dims=dims,
                 qty=qty or parse_qty(text) or 1.0)
    if not fam:
        it.flags.append("material not stated: priced as carbon steel")
    return it


_MEMBER = re.compile(r"channel|angle|\bshs\b|\brhs\b|\bflat\b|plate|\bthk\b|thick|beam|\bpipe\b|\bsch\b|"
                     r"\bupn|\bipe|\bhea|\bheb|tube|sheet|gland|hinge|bolt|cable|label", re.I)
_SIZE_WORD = re.compile(r"dimension|size|overall|enclosure|panel|cabinet|frame|shelter|rack|\bbox\b|kiosk|cubicle",
                        re.I)


_TAGGED = re.compile(r"\d\s*(?:mm)?\s*\(?\s*(?:length|width|height|depth|[LWHD])(?![a-wyz])", re.I)


def items_from_rfq_text(lines, family: str | None = None) -> list[EncItem]:
    """Enclosure sizes stated in the customer's text ('PANEL DIMENSIONS :- 4600MM (W) x 1450MM (D) x 2250MM (H)').
    Member sizes ('channel 100 x 50 x 5 mm thick') are not boxes; the same size given twice counts once.
    Quantity is rarely on the same line: it defaults to 1 and is flagged."""
    out, seen = [], set()
    for ln in lines:
        s = str(ln or "").strip()
        dims = parse_dims(s)
        if not dims or _MEMBER.search(s) or dims[2] is None:
            continue
        # a size word on the line ('PANEL SIZE ...'), or all three numbers tagged ('1600L X 1300W X 2250H',
        # how GA drawings state the overall size)
        if not _SIZE_WORD.search(s) and len(_TAGGED.findall(s)) < 3:
            continue
        if min(dims) < 150:                   # smaller than a junction box: a detail, not an enclosure
            continue
        key = tuple(sorted(dims))
        if key in seen:
            continue
        seen.add(key)
        it = item_from_text(s, family=family)
        if it:
            if not parse_qty(s):
                it.flags.append("quantity not stated next to the size: 1 assumed, check the RFQ")
            it.flags.append("size read from the customer's text: check against the GA drawing")
            out.append(it)
    return out


def rfq_text_lines(paths, max_pages: int = 3) -> list[str]:
    """Text lines of customer PDFs (text layer, first pages) and Word files."""
    lines = []
    for p in paths:
        p = Path(p)
        try:
            if p.suffix.lower() == ".pdf":
                import pymupdf
                with pymupdf.open(p) as doc:
                    for i in range(min(max_pages, doc.page_count)):
                        lines += doc[i].get_text().splitlines()
            elif p.suffix.lower() == ".docx":
                import docx
                d = docx.Document(p)
                lines += [x.text for x in d.paragraphs]
                lines += [" ".join(c.text for c in r.cells) for t in d.tables for r in t.rows]
        except Exception:          # an unreadable customer file must not stop the draft
            continue
    return lines


@dataclass
class EncDraft:
    inquiry_id: str
    items: list
    final_total: float
    flags: list


def make_enclosure_draft(inquiry_id: str, items: list[EncItem], tabs: pd.DataFrame,
                         exclude_job: str | None = None) -> EncDraft:
    for it in items:
        price_item(it, tabs, exclude_job)
    total = sum(sum(c[4] for c in it.costs) for it in items)
    flags = [f"{it.label[:60]}: {f}" for it in items for f in it.flags]
    return EncDraft(inquiry_id, items, round(total, 2), flags)
