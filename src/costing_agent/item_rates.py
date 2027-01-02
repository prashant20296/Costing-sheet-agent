"""Line-item price library for skids, spools and packages (packages 2-5, also 10 and 11).

Their costing BOQs are item lists priced two ways:
  steel (plates, sections, grating)   weight x AED/kg
  piping and bought-out items         qty x unit price  (pipe per metre; flanges, fittings, valves per piece)
A new item list is priced line by line from past BOQ lines:
  1. same key: kind + size (inch) + schedule/rating + material family   -> median past unit price
  2. same kind + material, nearest size                                  -> scaled by (size ratio) ** 1.5
  3. most similar wording (any kind)                                     -> median of the 3 nearest, flagged
Steel lines with a weight use the median AED/kg of past steel lines of the same material family.
The rest of the price (labour, painting, testing, margin ...) is added as a ratio to the material total
from comparable past jobs (see skids.py).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

from .rules import escalation
from .enclosure import text_similarity

KINDS = [
    # cost items that some estimators write into the BOQ: they belong to the add-on costs, not material
    ("service", r"^\s*(\d+\s*%\s*)?(ndt|rt|mpi|dpt|pmi|painting|fabrication|manhours?|labou?r|testing|hydro\s*test|"
                r"fat\b|transport|handling|packing|inspection|tpi|blasting|galvani[sz]ing|engineering|design)\b"),
    ("gasket", r"gasket"),
    ("bolt", r"stud\s*bolt|\bbolt|\bnut\b|washer"),
    ("blind", r"blind|spectacle|spade"),
    ("flange", r"flange|\bflg\b|\bwnrf\b|\bsorf\b|slip[- ]?on"),
    ("olet", r"olet\b|weldolet|sockolet|threadolet|nipolet"),
    ("elbow", r"elbow|\bbend\b|\b90\s*deg|\b45\s*deg|\blr\b"),
    ("tee", r"\btee\b|equal\s*t\b|\be\.?t\b|reducing\s*t|\bred\.?\s*t"),
    ("reducer", r"reducer|\bconc|\becc|swage"),
    ("cap", r"\bcap\b|end\s*cap"),
    ("coupling", r"coupling|union|nipple|plug|bush"),
    ("valve", r"valve|\bdbb\b"),
    ("strainer", r"strainer"),
    ("instrument", r"gauge|transmitter|meter\b|switch|indicator|sensor|thermowell|rotameter"),
    ("pump", r"\bpump"),
    ("pipe", r"\bpipe\b|\btube\b|tubing"),
    ("grating", r"grating"),
    ("plate", r"\bplate\b|\bsheet\b|chequer"),
    ("section", r"\bshs\b|\brhs\b|\bupn|\bupe|\bipe\b|\bhea\b|\bheb\b|\bpfc\b|channel|angle|\bflat\b|beam|\bubc|\bub\b|"
                r"round\s*bar|\bisa\b"),
    ("support", r"u[- ]?bolt|clamp|support|shoe|guide"),
]
STEEL_KINDS = {"plate", "section", "grating"}
# kinds whose price spreads too far to borrow from similar wording (line back-test, 21 Dec, own BOQs P2-5):
# the wording price was off by more than leaving the line out (plates without weight 29x, tees 25x, pumps 2.4x).
# Left unpriced and flagged instead: P2-5 back-test 27.7 -> 24.0 % (P5 33.0 -> 28.1 %), P11 24.7 -> 24.4 %
NO_WORDING_PRICE = {"plate", "tee", "elbow", "strainer", "grating", "pump", "valve", "section"}
WEIGHED_KINDS = STEEL_KINDS | {"other", "support"}     # with a weight, a fabricated item is priced per kg


def per_set_weight(amount, kg, sets) -> float | None:
    """Total weight of a line. Some sheets give the weight of one set while the amount covers all sets
    ('20 Set' tab: 161 kg, 76,608 AED = 20 x 161 kg x 23.75 AED/kg)."""
    if not (isinstance(kg, (int, float)) and kg > 0):
        return None
    if isinstance(sets, (int, float)) and sets > 1 and isinstance(amount, (int, float)):
        if amount / kg > 120 and 0.5 <= amount / (kg * sets) <= 120:
            return kg * sets
    return kg

_FRAC = r"(\d+\s*-\s*\d/\d|\d+\s+\d/\d|\d/\d|\d+(?:\.\d+)?)"
_INCH = re.compile(_FRAC + r"\s*(?:''|\"|”|“|inch|in\b|nb\b|\bnps\b)", re.I)
_SCH = re.compile(r"sch\.?\s*(\d{1,3}s?|xxs|xs|std)", re.I)
_RATING = re.compile(r"(?:#\s*(\d{3,4})|(\d{3,4})\s*#|(\d{3,4})\s*(?:lb|class)|class\s*(\d{3,4}))", re.I)


def _inch(s: str) -> float:
    s = s.replace(" ", "")
    if "-" in s:
        a, b = s.split("-", 1)
        return float(a) + _inch(b)
    if "/" in s:
        n, d = s.split("/")
        m = re.match(r"(\d+)(\d)$", n) if len(n) > 1 and "." not in n else None
        if m and len(s) > 3:            # '11/2' typed for 1 1/2
            return float(m.group(1)) + float(m.group(2)) / float(d)
        return float(n) / float(d)
    return float(s)


def kind_of(desc) -> str:
    t = str(desc or "")
    for k, pat in KINDS:
        if re.search(pat, t, re.I):
            return k
    return "other"


def size_in(desc) -> float | None:
    m = _INCH.search(str(desc or ""))
    if not m:
        return None
    try:
        v = _inch(m.group(1))
    except (ValueError, ZeroDivisionError):
        return None
    return v if 0.1 <= v <= 72 else None


def schedule(desc) -> str | None:
    m = _SCH.search(str(desc or ""))
    return m.group(1).lower() if m else None


def rating(desc) -> str | None:
    m = _RATING.search(str(desc or ""))
    return next((g for g in m.groups() if g), None) if m else None


def material_family(text) -> str:
    t = str(text or "").lower()
    if re.search(r"cu\s*-?\s*ni|90/10|70/30|c?70600|c?71500|7060x|copper\s*nickel|eemua|\bb466\b|\bb151\b|"
                 r"\bb122\b|\bb467\b", t):
        return "cuni"
    if re.search(r"duplex|2205|s31803|s32205|super\s*duplex|s32750", t):
        return "duplex"
    if re.search(r"\bfrp\b|\bgrp\b|\bpvc|\bhdpe|\bcpvc", t):
        return "plastic"
    if re.search(r"titanium|inconel|hastelloy|monel|alloy\s*625|825", t):
        return "special"
    if re.search(r"\bss\b|ss\s?3|stainless|316|304|\btp3|f316|f304|wp316|wp304", t):
        return "stainless"
    if re.search(r"galv|hdg", t):
        return "galvanized"
    return "carbon"


_VTYPE = re.compile(r"\b(ball|gate|globe|check|butterfly|needle|plug|dbb|diaphragm|relief|safety|deluge|"
                    r"control|solenoid|non[- ]?return|nrv)\b", re.I)
_THK = re.compile(r"(\d+(?:\.\d+)?)\s*mm\s*(?:thk|thick)|\bthk\.?\s*(\d+(?:\.\d+)?)", re.I)


def subtype(desc, kind: str) -> str | None:
    """What else sets the price within a kind: valve type, plate thickness."""
    t = str(desc or "")
    if kind == "valve":
        m = _VTYPE.search(t)
        return m.group(1).lower().replace(" ", "") if m else None
    if kind == "plate":
        m = _THK.search(t)
        return f"{float(m.group(1) or m.group(2)):g}mm" if m else None
    return None


def item_key(desc, material=None) -> dict:
    text = f"{desc or ''} {material or ''}"
    kind = kind_of(desc)
    return {"kind": kind, "sub": subtype(desc, kind), "size_in": size_in(desc), "sch": schedule(desc),
            "rating": rating(desc), "mat": material_family(text)}


def _uom(u) -> str:
    u = re.sub(r"[^a-z0-9]", "", str(u or "").lower())
    if u in ("m", "mtr", "mtrs", "mt", "meter", "metre", "rm", "lm", "mr"):
        return "m"
    if u in ("m2", "sqm", "sqmtr", "sqmt"):
        return "m2"
    if u in ("kg", "kgs"):
        return "kg"
    if u in ("set", "sets"):
        return "set"
    if u in ("lot", "ls", "lumpsum"):
        return "lot"
    return "pc"


# ----------------------------------------------------------------------------- library
def load_library(batch_dirs) -> pd.DataFrame:
    """Past BOQ lines with a usable unit price (per piece / metre) or AED/kg (steel with weight)."""
    rows = []
    for bdir in batch_dirs:
        for f in sorted(Path(bdir).glob("*/*_boq_lines.csv")):
            try:
                b = pd.read_csv(f, dtype={"part_no": str})
            except (OSError, ValueError):
                continue
            for r in b.itertuples(index=False):
                amount = getattr(r, "amount", None)
                desc = getattr(r, "description", None)
                if not isinstance(desc, str) or not (isinstance(amount, (int, float)) and amount > 0):
                    continue
                k = item_key(desc, getattr(r, "material", None))
                if k["kind"] == "service":
                    continue                     # cost items, not material
                qty = getattr(r, "qty", None)
                sets = getattr(r, "sets", None)
                kg = per_set_weight(amount, getattr(r, "total_weight_kg", None), sets)
                mat_col = getattr(r, "material", None)
                rec = {"job": f.parent.name, "pkg": Path(bdir).parent.name, "description": desc,
                       "material": mat_col if isinstance(mat_col, str) else None,
                       "qty": qty if isinstance(qty, (int, float)) else None, "kg": kg if isinstance(kg, (int, float)) else None,
                       "amount": amount,
                       "uom": _uom(getattr(r, "uom", None)), **k, "per_kg": None, "unit_price": None}
                if k["kind"] in WEIGHED_KINDS and isinstance(kg, (int, float)) and kg > 0:
                    rate = amount / kg
                    if 0.5 <= rate <= 120:
                        rec["per_kg"] = rate
                elif k["kind"] not in STEEL_KINDS:
                    # the sheet's own rate column; amount / qty is wrong where 'nos x qty x sets' multiply
                    up = getattr(r, "unit_price", None)
                    if not (isinstance(up, (int, float)) and up > 0) and isinstance(qty, (int, float)) and qty > 0:
                        up = amount / qty
                    if isinstance(up, (int, float)) and 0.5 <= up <= 2_000_000:
                        rec["unit_price"] = up
                if rec["per_kg"] is None and rec["unit_price"] is None:
                    continue
                esc = escalation(f.parent.name)          # past price -> today's money (rules.py)
                for c in ("amount", "per_kg", "unit_price"):
                    if rec[c] is not None:
                        rec[c] = rec[c] * esc
                rows.append(rec)
    return pd.DataFrame(rows)


@dataclass
class PricedLine:
    description: str
    qty: float
    uom: str
    key: dict
    weight_kg: float | None = None
    unit_price: float | None = None
    amount: float | None = None
    how: str = ""                    # 'same key', 'nearest size', 'wording', 'AED/kg'
    refs: list = field(default_factory=list)
    flags: list = field(default_factory=list)


def price_one(desc: str, qty: float, uom, lib: pd.DataFrame, material=None, weight_kg: float | None = None,
              exclude: str | None = None) -> PricedLine:
    key = item_key(desc, material)
    if weight_kg is None and _uom(uom) == "kg" and qty:
        weight_kg = float(qty)          # 'SS Plates 1140 Kgs' is 1,140 kg of plate, not 1,140 plates (11639)
    pl = PricedLine(str(desc), qty or 0, _uom(uom), key, weight_kg)
    pool = lib[lib["job"] != exclude] if exclude else lib
    if key["kind"] == "service":
        pl.flags.append("cost item, not material: covered by the add-on costs")
        return pl
    if key["kind"] in WEIGHED_KINDS and weight_kg:
        steel = key["kind"] in STEEL_KINDS            # plain steel vs fabricated items (trays, ladders, lugs)
        same_group = pool["kind"].isin(STEEL_KINDS) if steel else ~pool["kind"].isin(STEEL_KINDS)
        s = pool[pool["per_kg"].notna() & same_group & pool["mat"].eq(key["mat"])]
        if len(s) < 5:
            s = pool[pool["per_kg"].notna() & same_group]
        if len(s) < 5:
            s = pool[pool["per_kg"].notna()]
        if len(s):
            rate = float(median(s["per_kg"]))
            pl.unit_price, pl.amount, pl.how = rate, round(rate * weight_kg, 2), "AED/kg"
            pl.refs = [f"median AED/kg of {len(s)} past {key['mat']} {'steel' if steel else 'fabricated item'} lines"]
            return pl
    p = pool[pool["unit_price"].notna()]
    if key["kind"] in STEEL_KINDS:
        pl.flags.append("steel line without weight: priced per piece/metre from past lines")
    cand = p[(p["kind"] == key["kind"]) & (p["mat"] == key["mat"])] if key["kind"] != "other" else p.iloc[0:0]
    if key["sub"] and len(cand[cand["sub"] == key["sub"]]):
        cand = cand[cand["sub"] == key["sub"]]           # a ball valve is priced from ball valves
    elif key["kind"] == "valve" and key["sub"]:
        # no past valve of this type: another type is no guide (RFQ take-off 22 Dec: 6" butterfly and deluge valves
        # took the 262,500 of two 6" #900 actuated ball valves)
        cand = cand.iloc[0:0]
        pl.flags.append(f"no past {key['sub']} valve: supplier quote needed")
    if key["kind"] == "plate" and key["sub"] and not key["size_in"] and len(cand):
        same = cand[(cand["sub"] == key["sub"]) & (cand["uom"] == pl.uom)]
        if len(same):
            pl.unit_price, pl.how = float(median(same["unit_price"])), "same key"
            pl.refs = [f"median of {len(same)} past {key['sub']} {key['mat']} plate lines per {pl.uom}"]
    if key["rating"] and len(cand):
        # a known other class is no guide: a 6" 150# valve took the 289,000 of 6" #900 actuated ball valves (2 Jan)
        cand = cand[cand["rating"].isna() | (cand["rating"] == key["rating"])]
    if key["size_in"] and len(cand) and pl.unit_price is None:
        same = cand[cand["size_in"] == key["size_in"]]
        for col in ("sch", "rating"):
            if key[col] and len(same[same[col] == key[col]]):
                same = same[same[col] == key[col]]
        same = same[same["uom"] == pl.uom] if len(same[same["uom"] == pl.uom]) else same
        if len(same):
            pl.unit_price = float(median(same["unit_price"]))
            pl.how = "same key"
            pl.refs = [f"median of {len(same)} past lines ({same['job'].nunique()} jobs) {key['kind']} {key['size_in']:g}in"
                       f" {key['mat']}"]
        else:
            sized = cand[cand["size_in"].notna() & (cand["uom"] == pl.uom)]
            if len(sized):
                d = (sized["size_in"].map(math.log) - math.log(key["size_in"])).abs()
                near = sized.assign(d=d).nsmallest(3, "d")
                vals = [r.unit_price * (key["size_in"] / r.size_in) ** 1.5 for r in near.itertuples()]
                pl.unit_price, pl.how = float(median(vals)), "nearest size"
                pl.refs = [f"{r.job}: {r.description[:40]} ({r.unit_price:,.0f})" for r in near.itertuples()]
                pl.flags.append("no past line of this size: scaled from the nearest sizes")
    if pl.unit_price is None and len(p):
        pool2 = cand if len(cand) >= 3 else p
        sim = pd.Series(text_similarity(desc, list(pool2["description"])), index=pool2.index)
        near = pool2.assign(sim=sim).nlargest(3, "sim")
        # an item of unknown kind ('MAIN SKID FRAME #1') needs close wording, or it borrows any price at all
        floor = 0.3 if len(cand) >= 3 else 0.5
        if key["kind"] in NO_WORDING_PRICE:
            floor = 2.0                 # never: see NO_WORDING_PRICE
        if len(near) and near["sim"].max() > floor:
            pl.unit_price, pl.how = float(median(near["unit_price"])), "wording"
            pl.refs = [f"{r.job}: {r.description[:40]} ({r.unit_price:,.0f})" for r in near.itertuples()]
            pl.flags.append("priced from similar wording only: check")
    if pl.unit_price is None:
        pl.flags.append("no comparable past line: estimator to price")
        return pl
    pl.amount = round(pl.unit_price * (pl.qty or 0), 2)
    return pl
