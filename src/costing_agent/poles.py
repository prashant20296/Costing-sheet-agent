"""Package 7 (windsocks, poles, masts): draft from the closest past offer lines.

P7 jobs repeat the same few products (windsock pole 5/6/10 m, CCTV / speaker / radio poles; SS316,
aluminium or HDG steel; illuminated or not; winch, tilt-down or collapsible). Costing-tab titles are often
copied from older jobs, so the offer lines (the customer's wording with our price) are the references:
  price per unit  = median of the k nearest past lines, each scaled by (height / its height) ** 0.5
  distance        = |log height ratio| + W_TEXT x (1 - wording similarity)
                    + 3 x other kind + 1 x other material + 1 x lit vs unlit
  cost build-up   = median category shares of the costing tabs those lines were quoted from
                    (a tab whose unit price is within 10 % of the line's rate), applied to the price.
k, the weights and the exponent were the best of a small grid in the leave-one-out back-test
(scripts/backtest_p7.py); with ~100 past lines they are rough.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

from .rules import escalation
from .enclosure import text_similarity

K, W_TEXT, W_KIND, W_FAMILY, W_LIT, HEIGHT_EXP = 3, 1.0, 3.0, 1.0, 1.0, 0.5

_HEIGHT = re.compile(r"(\d{1,2}(?:\.\d)?)\s*-?\s*(?:m|mtr|mtrs|meter|metre)s?\b(?!\s*m)|(\d{1,2})\s*-\s*meter", re.I)
KINDS = [("service", r"calculation|design\s*and\s*engineering|engineering|certification|testing|delivery|\bddp\b"),
         ("hydrant", r"hydrant"),
         ("shelter", r"shelter|cabinet|panel"),
         ("board", r"notice|board|signage|\bsign\b"),
         ("windsock", r"windsock|wind\s*sock"),
         ("pole", r"pole|mast")]


def parse_height(text) -> float | None:
    m = _HEIGHT.search(str(text or ""))
    if not m:
        return None
    h = float(m.group(1) or m.group(2))
    return h if 1 <= h <= 40 else None


def kind_of(text) -> str:
    # tried: 'windsock assembly' (no pole word) as its own kind -> back-test worse (20 % -> 31 %), so one kind
    for k, pat in KINDS:
        if re.search(pat, str(text or ""), re.I):
            return k
    return "other"


def family_of(text) -> str:
    t = str(text or "")
    if re.search(r"ss\s*316|ss\s*304|stainless|\bss\b", t, re.I):
        return "stainless"
    if re.search(r"alumin|\ballu", t, re.I):
        return "aluminium"
    return "steel"


def lit_of(text) -> bool:
    t = str(text or "").lower()
    if re.search(r"non\s*-?\s*illum|without\s*(any\s*)?light|non\s*-?\s*light", t):     # 'Non- Illuminated'
        return False
    return bool(re.search(r"illuminat|lighting|\blights?\b", t))


def _rate(it: dict) -> float | None:
    if (it.get("rate") or 0) > 1:
        return float(it["rate"])
    if (it.get("total") or 0) > 0 and (it.get("qty") or 0) > 0:
        return it["total"] / it["qty"]
    return None


def load_refs(batch_dir: Path) -> pd.DataFrame:
    """One row per past offer line with a price; with the cost split of the tab it was quoted from."""
    rows = []
    for f in sorted(Path(batch_dir).glob("*/*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tabs = []
        for s in (d.get("costing") or {}).get("scenarios", []):
            total, sets = (s.get("totals") or {}).get("final_total") or 0, s.get("sets") or 0
            if s.get("layout") in (None, "other") or total <= 0:
                continue
            amt: dict[str, float] = {}
            for ln in s.get("lines", []):
                if ln.get("amount"):
                    cat = ln.get("category") or "other"
                    amt[cat] = amt.get(cat, 0) + ln["amount"]
            tot = sum(amt.values())
            if tot > 0:
                units = [sets] if sets > 0 else [1.0]
                tabs.append((s.get("sheet"), [total / u for u in units], {c: v / tot for c, v in amt.items()},
                             (s.get("total_weight_kg") or 0) / sets if sets > 0 else None))
        offer = d.get("offer") or {}
        for it in offer.get("items") or []:
            rate, desc = _rate(it), it.get("description") or ""
            if not rate or not desc.strip():
                continue
            match = next((t for t in tabs if any(abs(u / rate - 1) <= 0.10 for u in t[1])), None)
            rows.append({"job": f.parent.name, "customer": offer.get("customer") or "", "text": desc,
                         "height_m": parse_height(desc), "kind": kind_of(desc), "family": family_of(desc),
                         "lit": lit_of(desc), "qty": it.get("qty"), "rate": round(rate * escalation(f.parent.name), 2),
                         "tab": match[0] if match else None, "kg_unit": match[3] if match else None,
                         **({f"share:{c}": round(v, 4) for c, v in match[2].items()} if match else {})})
    return pd.DataFrame(rows)


@dataclass
class PoleItem:
    label: str
    qty: float
    kind: str = ""
    family: str = ""
    lit: bool = False
    height_m: float | None = None
    unit_price: float | None = None
    refs: list = field(default_factory=list)     # 'job: wording (rate)'
    costs: list = field(default_factory=list)    # (category, share, amount, source)
    kg_unit: float | None = None
    flags: list = field(default_factory=list)


def item_from_text(text: str, qty: float | None = None) -> PoleItem:
    it = PoleItem(label=str(text), qty=qty or 1.0, kind=kind_of(text), family=family_of(text), lit=lit_of(text),
                  height_m=parse_height(text))
    if it.height_m is None and it.kind in ("windsock", "pole"):
        it.flags.append("no height in the wording: references not matched on height")
    if not re.search(r"ss\s*3|stainless|alumin|\ballu|galvani|hdg|carbon|\bms\b|\bcs\b", text, re.I):
        it.flags.append("material not stated: priced as steel")
    return it


def neighbours(refs: pd.DataFrame, it: PoleItem, exclude: str | None, k: int = K) -> pd.DataFrame:
    pool = refs[refs["job"] != exclude] if exclude else refs
    if pool.empty:
        return pool
    sim = pd.Series(text_similarity(it.label, list(pool["text"])), index=pool.index)
    if it.height_m:
        dh = pool["height_m"].map(lambda h: abs(math.log(h / it.height_m)) if h and h == h else 0.5)
    else:
        dh = pd.Series(0.5, index=pool.index)
    dist = (dh + W_TEXT * (1 - sim) + W_KIND * pool["kind"].ne(it.kind) + W_FAMILY * pool["family"].ne(it.family)
            + W_LIT * pool["lit"].ne(it.lit))
    return pool.assign(dist=dist.round(3), sim=sim.round(3)).nsmallest(k, "dist")


def price_line(it: PoleItem, refs: pd.DataFrame, exclude: str | None = None) -> PoleItem:
    nb = neighbours(refs, it, exclude)
    if nb.empty:
        it.flags.append("no past line to compare: estimator to price")
        return it
    scaled = []
    for r in nb.itertuples():
        f = (it.height_m / r.height_m) ** HEIGHT_EXP if it.height_m and r.height_m and r.height_m == r.height_m else 1.0
        scaled.append(r.rate * f)
        it.refs.append(f"{r.job}: {r.text[:60]} ({r.rate:,.0f}" + (f" x{f:.2f})" if f != 1 else ")"))
    it.unit_price = round(float(median(scaled)), 2)
    if max(scaled) > 1.6 * min(scaled):
        it.flags.append(f"references spread {min(scaled):,.0f}-{max(scaled):,.0f} per unit: check scope")
    if (nb["kind"] != it.kind).any():
        it.flags.append("some references are another kind of item")
    shares = [c for c in nb.columns if c.startswith("share:")]
    built = nb[nb["tab"].notna()]
    total = it.unit_price * it.qty
    if len(built):
        sh = {c[6:]: float(median(built[c].fillna(0))) for c in shares}
        norm = sum(sh.values()) or 1.0
        src = ", ".join(f"{r.job}/{r.tab}" for r in built.itertuples())
        for cat, v in sorted(sh.items(), key=lambda x: -x[1]):
            if v > 0:
                it.costs.append((cat, round(v / norm, 4), round(total * v / norm, 2),
                                 f"median share in costing tabs {src}"))
        kg = [x for x in built["kg_unit"] if x and x == x]
        it.kg_unit = round(float(median(kg)) * ((it.height_m / median(built["height_m"].dropna())) if
                                                 it.height_m and built["height_m"].notna().any() else 1), 1) if kg else None
    else:
        it.costs.append(("price (no breakdown)", 1.0, round(total, 2), "past offer lines; no costing tab matched"))
        it.flags.append("no costing breakdown behind the references: estimator to split")
    return it


@dataclass
class PoleDraft:
    inquiry_id: str
    items: list
    final_total: float
    flags: list


def make_pole_draft(inquiry_id: str, items: list[PoleItem], refs: pd.DataFrame,
                    exclude_job: str | None = None) -> PoleDraft:
    for it in items:
        price_line(it, refs, exclude_job)
    total = sum((it.unit_price or 0) * it.qty for it in items)
    flags = [f"{it.label[:60]}: {f}" for it in items for f in it.flags]
    return PoleDraft(inquiry_id, items, round(total, 2), flags)
