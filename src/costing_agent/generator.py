"""Draft costing sheet from a customer need (v0, package 8 structural / supports / solar).

    customer need lines (RFQ BOM)  ->  items: thickness, blank size, kg   (part library / BOM + allowance)
                                    ->  cost build-up from past rates     (median of past package jobs)
                                    ->  draft workbook for the estimator  (every number says where it came from)

The draft never goes to a customer: an estimator reviews it. Anything the tool cannot support with data is
left blank and flagged, never guessed silently.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pandas as pd

from .rules import escalation, steel_escalation
from .rules import blank_from_net, fmt_size, load_rules, parse_size
from .steel_tables import standard_kg_per_m

DENSITY = {"steel": 7.85, "stainless": 7.95, "aluminium": 2.70}     # kg per m2 per mm thickness


def material_hint(text) -> str | None:
    """Material family named in a text, or None when the text does not say."""
    t = str(text or "").lower()
    if re.search(r"\bss\b|ss\s?3|stainless|aisi|\b316|\b304", t):
        return "stainless"
    if re.search(r"\balu|allu|aluminium|aluminum|\b50\d\d\b|\b60\d\d\b", t):
        return "aluminium"
    if re.search(r"\bs2[37]5|\bs355|\ba36\b|1\.00\d\d|carbon\s*steel|\bms\b|mild\s*steel|\bcs\b", t):
        return "steel"
    return None


SECTION_KINDS = {"angle", "channel", "flat", "hollow", "beam"}
BOUGHT_OUT = re.compile(r"\bbolt|\bnut\b|washer|\bstud\b|anchor", re.I)


def section_kg_per_m(kind: str, text, density: float = 7.85) -> float | None:
    """kg per metre of a section from its size text (radii ignored, about 1-3 % high or low)."""
    t = str(text or "")
    n = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", t)]
    area = None
    if kind == "angle" and len(n) >= 3:
        area = (n[0] + n[1] - n[2]) * n[2]
    elif kind == "angle" and len(n) == 2:
        area = (2 * n[0] - n[1]) * n[1]
    elif kind == "channel" and len(n) >= 3:
        area = (n[0] + 2 * n[1] - 2 * n[2]) * n[2]
    elif kind == "flat" and len(n) >= 2:
        area = max(n[:3]) * min(n[:3])
    elif kind == "hollow" and len(n) == 2 or (kind == "hollow" and re.search(r"chs|pipe|tube|\bod\b", t, re.I) and len(n) >= 2):
        area = 3.1416 * n[-1] * (n[0] - n[-1])
    elif kind == "hollow" and len(n) >= 3:
        area = 2 * n[2] * (n[0] + n[1] - 2 * n[2])
    elif kind == "beam" and re.search(r"\b(UB|UC)\b", t, re.I) and len(n) >= 3:
        return n[2]                                   # UB 203x133x25: 25 kg/m is in the name
    return round(area * density / 1000, 3) if area and area > 0 else None


def material_family(text) -> str:
    return material_hint(text) or "steel"


def rfq_material(need: pd.DataFrame) -> str | None:
    """The RFQ's overall material: stated in the BOM header ('Material: S275'), else from file names."""
    if "spec_material" in need.columns:
        stated = {material_hint(v) for v in need["spec_material"].dropna()} - {None}
        if len(stated) == 1:
            return stated.pop()
    files = need["source"].dropna() if "source" in need.columns else []
    # a bare 'SS' in a file name is ambiguous ('SS_BOM' = solar structure in 13730): drop it here
    hints = {material_hint(re.sub(r"\bss\b", " ", re.sub(r"[_\-]", " ", str(f)), flags=re.I)) for f in files}
    hints.discard(None)
    return hints.pop() if len(hints) == 1 else None


# ----------------------------------------------------------------------------- history (rates)
@dataclass
class Rate:
    value: float
    n: int
    low: float
    high: float
    jobs: int

    def source(self, what: str) -> str:
        return f"median {what} of {self.n} past lines from {self.jobs} jobs (range {self.low:g}-{self.high:g})"


def _rate(values: pd.Series, jobs: pd.Series) -> Rate | None:
    v = values.dropna()
    if v.empty:
        return None
    return Rate(round(float(median(v)), 4), len(v), round(float(v.min()), 4), round(float(v.max()), 4),
                int(jobs[v.index].nunique()))


@dataclass
class History:
    rates: dict = field(default_factory=dict)            # (category, basis) -> Rate
    material_kg: dict = field(default_factory=dict)      # material family -> Rate (AED per kg)


def load_history(batch_dir: Path, exclude: set[str] | None = None) -> History:
    """Rates from the parsed past costing sheets of one package (one job can be left out: back-test)."""
    exclude = exclude or set()
    snaps = [pd.read_csv(f).assign(job=f.parent.name) for f in Path(batch_dir).glob("*/*_rate_snapshot.csv")
             if f.parent.name not in exclude]
    h = History()
    if snaps:
        r = pd.concat(snaps, ignore_index=True)
        r = r[~((r["basis"] == "pct") & ((r["value"] <= 0) | (r["value"] > 60)))]   # mis-read percentages
        r = r[r["value"] > 0]
        money = r["basis"] != "pct"                        # money rates -> today's money (rules.py)
        r.loc[money, "value"] = r.loc[money, "value"] * r.loc[money, "job"].map(escalation)
        steel = money & (r["category"] == "material")      # package 8 material is mostly carbon steel
        r.loc[steel, "value"] = (r.loc[steel, "value"] / r.loc[steel, "job"].map(escalation)
                                 * r.loc[steel, "job"].map(steel_escalation))
        for (cat, basis), g in r.groupby(["category", "basis"]):
            rate = _rate(g["value"], g["job"])
            if rate:
                h.rates[(cat, basis)] = rate
    boqs = [pd.read_csv(f, dtype={"part_no": str}).assign(job=f.parent.name)
            for f in Path(batch_dir).glob("*/*_boq_lines.csv") if f.parent.name not in exclude]
    if boqs:
        b = pd.concat(boqs, ignore_index=True)
        b = b[(b["total_weight_kg"] > 0) & (b["amount"] > 0)]
        b = b.assign(rkg=b["amount"] / b["total_weight_kg"], fam=b["material"].map(material_family))
        b = b[(b["rkg"] > 0.5) & (b["rkg"] < 100)]          # whole-assembly prices per 'kg' are not rates
        esc = b["job"].map(escalation).where(b["fam"] != "steel", b["job"].map(steel_escalation))
        b = b.assign(rkg=b["rkg"] * esc)
        for fam, g in b.groupby("fam"):
            rate = _rate(g["rkg"], g["job"])
            if rate:
                h.material_kg[fam] = rate
    return h


# ----------------------------------------------------------------------------- items
@dataclass
class Item:
    line: int
    part_no: str | None
    description: str | None
    material: str | None
    family: str
    qty: float | None
    thickness_mm: float | None = None
    blank: tuple | None = None               # (L, W) in m, long side first
    unit_kg: float | None = None             # kg per unit: per piece, or per metre when uom is 'm'
    uom: str = "pcs"
    bought_out: bool = False                 # bolts, nuts ...: priced per piece, not in the steel weight
    info: bool = False                       # not a material line (certificate, note): nothing to weigh
    source: str = ""
    flags: list = field(default_factory=list)

    @property
    def total_kg(self) -> float | None:
        return self.unit_kg * self.qty if self.unit_kg is not None and self.qty else None


def _num(v):
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


NOT_MATERIAL = re.compile(r"certificate|^\s*note\b|\bdocument|^doc\d", re.I)
SETS_FITTINGS = re.compile(r"\bset\b|assembly|\bassy\b|clamp|junction\s*box|sensor|\bkit\b|coupler|flange|\bflg\b|"
                           r"\bell\b|elbow|\btee\b|reducer|\bcap\b|nipple|valve|gasket", re.I)
AREA_UNITS = {"sqm", "m2", "m²", "sq.m", "sq m", "sqmtr"}
LENGTH_UNITS = {"m", "mtr", "mtrs", "meter", "metre", "rm", "lm"}


def _thk_in_text(text) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm)?\s*th(?:ic)?k", str(text or ""), re.I)
    return float(m.group(1)) if m else None


def _piece_length_mm(text) -> float | None:
    """'Strut profile 41x41x1.5mm L=1200mm' -> 1200."""
    m = re.search(r"\bL\s*=\s*(\d+(?:\.\d+)?)\s*mm", str(text or ""))
    return float(m.group(1)) if m else None


def build_items(need: pd.DataFrame, library: pd.DataFrame, rules: dict,
                exclude_job: str | None = None, default_family: str | None = None) -> list[Item]:
    """Material per line: BOM material > material named in the description > the RFQ's overall
    material > the part library (the same part number can be ordered in steel or stainless)."""
    lib = library.set_index("part_no") if "part_no" in library.columns else library
    items = []
    for k, r in enumerate(need.itertuples(index=False), 1):
        part = str(r.part_no) if isinstance(r.part_no, str) and r.part_no.strip() else None
        given = material_hint(r.material) or material_hint(r.description) or default_family
        sets = _num(getattr(r, "sets", None))
        it = Item(line=k, part_no=part, description=r.description, material=r.material,
                  family=given or "steel",
                  qty=_num(r.qty) * sets if _num(r.qty) is not None and sets is not None else _num(r.qty))
        if sets == 0:
            it.flags.append(f"{getattr(r, 'block', None)}: 0 ordered in the BOM")
        elif sets and _num(r.qty):
            it.flags.append(f"qty = {_num(r.qty):g} per {getattr(r, 'block', None) or 'set'} x {sets:g}")
        if it.qty is None:
            it.flags.append("no quantity in the customer BOM")
        row = lib.loc[part] if part and part in lib.index else None
        if row is not None and exclude_job:   # back-test: a part seen only in the job itself is unknown
            jobs = set(str(row.get("inquiries", "")).split(" | ")) | set(str(row.get("bom_orders", "")).split())
            if not (jobs - {exclude_job, "nan", ""}):
                row = None
        bom_t, bom_l, bom_w = _num(r.thickness_mm), _num(r.length_mm), _num(r.width_mm)
        get = lambda name: getattr(r, name, None)
        kind = get("kind") if isinstance(get("kind"), str) else ""
        size_txt = next((x for x in (get("size_text"), get("profile"), r.description)
                         if isinstance(x, str) and re.search(r"\d", x)), "")
        unit = get("unit").strip().lower().rstrip(".") if isinstance(get("unit"), str) else ""
        text = f"{r.description or ''} {size_txt}"
        if NOT_MATERIAL.search(str(r.description or "")) or NOT_MATERIAL.search(str(part or "")):
            it.info, it.source = True, "not a material line (document / note)"
            items.append(it)
            continue
        if kind == "fastener" or (not kind and BOUGHT_OUT.search(str(r.description or ""))):
            it.bought_out, it.source = True, "bought-out item (fastener)"
            it.flags.append("bought-out: price per piece from supplier")
            items.append(it)
            continue
        std = standard_kg_per_m(text) if row is None else None
        strut = re.search(r"\bstrut\b", str(r.description or ""), re.I) and row is None
        if (kind in SECTION_KINDS or std or strut) and row is None:
            if std:
                kgm, how = std[0], f"{std[1]}: {std[0]} kg/m from the standard section table"
            elif strut:
                n = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", size_txt or "")][:3]
                kgm = round((n[0] + 2 * n[1] + 18) * n[2] * DENSITY[it.family] / 1000, 3) if len(n) == 3 else None
                how = f"strut {size_txt}: ~{kgm} kg/m (lipped channel, approximate)"
                if kgm:
                    it.flags.append("strut weight approximate: check the profile catalogue")
            else:
                kgm = section_kg_per_m(kind, size_txt, DENSITY[it.family])
                how = f"{kind} {size_txt}: {kgm} kg/m from the section shape"
            kind = kind or ("strut" if strut else "section")
            bom_l = bom_l or _piece_length_mm(r.description)
            length_m = (it.qty / 1000 if unit == "mm" else it.qty if unit in LENGTH_UNITS else None) \
                if it.qty else None
            bom_w_line = _num(r.unit_weight_kg)
            if kgm and length_m:
                it.qty, it.uom, it.unit_kg = round(length_m, 3), "m", kgm
                it.source = f"{how} x length"
                if bom_w_line and abs(kgm * length_m - bom_w_line) > 0.15 * bom_w_line \
                        and abs(kgm - bom_w_line) > 0.15 * bom_w_line:
                    it.flags.append(f"customer BOM says {bom_w_line:g} kg: check")
            elif kgm and bom_l and it.qty and bom_w_line and abs(kgm * bom_l / 1000 / bom_w_line - 1) > 0.5:
                # shape x length disagrees by more than half with the customer's own piece weight: the length
                # is usually misread ('CH150X75' read as 150 mm long; the drawing says 1500 LONG, 26.55 kg)
                it.unit_kg = bom_w_line
                it.source = "unit weight given in customer BOM"
                it.flags.append(f"{kind}: {kgm:g} kg/m x {bom_l:g} mm = {kgm * bom_l / 1000:.1f} kg, "
                                f"customer list says {bom_w_line:g} kg: customer weight used, check length")
            elif kgm and bom_l and it.qty:
                it.unit_kg = round(kgm * bom_l / 1000, 3)
                it.source = f"{how} x {bom_l:g} mm per piece"
            elif bom_w_line:
                it.unit_kg = bom_w_line
                it.source = "unit weight given in customer BOM"
                it.flags.append(f"{kind}: piece length not in the BOM, BOM weight used")
            else:
                it.source = "-"
                it.flags.append(f"{kind} {size_txt}: length or weight unknown, estimator to fill")
            it.thickness_mm = bom_t
            items.append(it)
            continue
        if row is not None and _num(row.get("best_thick_mm")) and parse_size(row.get("blank_size")):
            it.thickness_mm = bom_t or _num(row["best_thick_mm"])
            it.blank = parse_size(row["blank_size"])
            it.material = it.material or row.get("material")
            it.family = given or material_family(it.material)
            if given and material_hint(row.get("material")) not in (None, given):
                it.flags.append(f"RFQ says {given}, past jobs used {row.get('material')}: priced as {given}")
            it.unit_kg = round(it.blank[0] * it.blank[1] * it.thickness_mm * DENSITY[it.family], 3)
            it.source = (f"part library ({row.get('size_source')}, thickness from {row.get('thick_source')})"
                         + (" ; thickness from customer BOM" if bom_t else ""))
            if isinstance(row.get("flag"), str) and row["flag"]:
                it.flags.append(row["flag"][:120])
        elif unit in AREA_UNITS and (bom_t or _thk_in_text(r.description)) and it.qty:
            t = bom_t or _thk_in_text(r.description)        # 'PLATE 3 THK', 109.8 sqm
            it.thickness_mm, it.uom = t, "m2"
            it.unit_kg = round(t * DENSITY[it.family], 3)
            it.source = f"plate {t:g} mm given by area: {it.unit_kg} kg/m2 x m2"
        elif bom_t and bom_l and bom_w:
            net = (max(bom_l, bom_w) / 1000, min(bom_l, bom_w) / 1000)
            it.thickness_mm, it.blank = bom_t, blank_from_net(net, rules)
            it.unit_kg = round(it.blank[0] * it.blank[1] * bom_t * DENSITY[it.family], 3)
            it.source = "customer BOM size + cutting allowance rule"
        elif _num(r.unit_weight_kg):
            it.unit_kg = _num(r.unit_weight_kg)
            it.thickness_mm = bom_t
            it.source = "unit weight given in customer BOM"
        elif SETS_FITTINGS.search(str(r.description or "")):
            it.bought_out, it.source = True, "bought-out set / fitting"     # junction box set, flange, elbow
            it.flags.append("bought-out set or fitting: price per piece")
        else:
            it.thickness_mm = bom_t
            it.flags.append("size or weight unknown: estimator to fill")
            it.source = "-"
        items.append(it)
    return items


# ----------------------------------------------------------------------------- cost build-up
@dataclass
class CostItem:
    label: str
    category: str
    basis: str
    qty: float | None
    rate: float | None
    amount: float | None
    source: str
    flags: list = field(default_factory=list)


def build_costs(items: list[Item], h: History, finish: str = "HDG") -> list[CostItem]:
    kg_by_fam: dict[str, float] = {}
    for it in items:
        if it.total_kg:
            kg_by_fam[it.family] = kg_by_fam.get(it.family, 0) + it.total_kg
    total_kg = sum(kg_by_fam.values())
    out: list[CostItem] = []
    for fam, kg in sorted(kg_by_fam.items()):
        r = h.material_kg.get(fam)
        out.append(CostItem(f"Materials ({fam})", "material", "per_kg", round(kg, 2), r.value if r else None,
                            round(kg * r.value, 2) if r else None,
                            r.source("AED/kg for " + fam) if r else "no past rate: estimator",
                            [] if r else [f"no past {fam} rate"]))
    material = sum(c.amount or 0 for c in out)

    def per_kg(label, cat, flags=()):
        r = h.rates.get((cat, "per_kg"))
        out.append(CostItem(label, cat, "per_kg", round(total_kg, 2), r.value if r else None,
                            round(total_kg * r.value, 2) if r else None,
                            r.source("AED/kg") if r else "no past rate: estimator", list(flags)))

    def pct_of(label, cat, base, base_name):
        r = h.rates.get((cat, "pct"))
        out.append(CostItem(label, cat, "pct", round(base, 2), r.value if r else None,
                            round(base * r.value / 100, 2) if r else None,
                            (r.source("%") + f" of {base_name}") if r else "no past rate: estimator"))

    pct_of("Welding consumables", "consumables", material, "materials")
    per_kg("Fabrication", "fabrication_labour")
    if finish.upper() == "HDG":
        per_kg("Hot-dip galvanizing", "galvanizing", ["finish assumed HDG: check RFQ / drawing notes"])
    per_kg("NDT", "ndt")
    per_kg("Handling & packing", "handling_packing")
    per_kg("Transportation", "transport")
    direct = sum(c.amount or 0 for c in out)
    pct_of("Contingency", "contingency", direct, "direct cost")
    pct_of("Margin", "margin", direct + (out[-1].amount or 0), "cost incl. contingency")
    return out


@dataclass
class Draft:
    inquiry_id: str
    items: list
    costs: list
    total_kg: float
    final_total: float
    flags: list


def make_draft(inquiry_id: str, need: pd.DataFrame, library: pd.DataFrame, history: History,
               rules: dict | None = None, exclude_job: str | None = None, finish: str = "HDG",
               profiles: dict | None = None, customer: str | None = None,
               rfq_texts: list | None = None, material_jobs: dict | None = None) -> Draft:
    """With past job profiles, costs follow the most comparable jobs; without, package-wide medians."""
    rules = rules or load_rules()
    default_family = rfq_material(need)
    items = build_items(need, library, rules, exclude_job, default_family)
    if profiles:
        jobs, why = comparable_jobs(profiles, need, customer, exclude_job)
        texts = list(rfq_texts or []) + list(need["description"].dropna()) +             (list(need["material"].dropna()) if "material" in need.columns else [])
        finish = rfq_finish(texts)
        stated = list(need["spec_finish"].dropna().unique()) if "spec_finish" in need.columns else []
        if stated:                       # the BOM header outranks drawing notes ('Coating: HDG only')
            finish = rfq_finish(stated)
            if "painting" not in finish:
                finish.pop("painting", None)
        costs = build_costs_from_jobs(items, history, profiles, jobs, why, finish)
        why_free = customer_material_evidence(texts, material_jobs or {}, customer, jobs, exclude_job)
        if why_free:
            mat = [c for c in costs if c.category == "material"]
            amount = sum(c.amount or 0 for c in mat)
            for c in mat:
                c.flags.append("material may be customer-supplied (" + "; ".join(why_free)
                               + f"): if so, remove the material lines (AED {amount:,.0f})")
    else:
        costs = build_costs(items, history, finish)
    flags = [f"line {i.line} {i.part_no or i.description}: {f}" for i in items for f in i.flags]
    flags += [f"{c.label}: {f}" for c in costs for f in c.flags]
    unknown = sum(1 for i in items if i.unit_kg is None and not i.bought_out and not i.info)
    if unknown:
        flags.insert(0, f"{unknown} of {len(items)} lines have no weight: totals are incomplete")
    if default_family:
        flags.append(f"lines without a material priced as {default_family} (from the RFQ file names): check")
    if profiles:
        flags.append(f"cost profile from comparable jobs: {', '.join(jobs[:8])} ({why})")
    return Draft(inquiry_id, items, costs, round(sum(i.total_kg or 0 for i in items), 2),
                 round(sum(c.amount or 0 for c in costs), 2), flags)


# ----------------------------------------------------------------------------- comparable past jobs
@dataclass
class JobProfile:
    """One past job, costs turned into AED per kg of its steel, so jobs of any size compare."""
    job: str
    customer: str
    kg: float
    per_kg: dict                 # category -> AED per kg (material and margin excluded)
    margin_pct: float | None
    contingency_pct: float | None
    final_per_kg: float
    parts: set


def _one(folder: Path, pattern: str) -> Path | None:
    files = sorted(folder.glob(pattern))      # files carry the id written in the workbook, not the folder's
    return files[0] if files else None


def load_job_profiles(batch_dir: Path) -> dict[str, JobProfile]:
    batch_dir = Path(batch_dir)
    s = pd.read_csv(batch_dir / "batch_summary.csv", dtype={"inquiry_id": str})
    out = {}
    for r in s.itertuples(index=False):
        if r.status != "ok" or not (r.weight_kg and r.weight_kg > 0 and r.final_total and r.final_total > 0):
            continue
        fpk = r.final_total / r.weight_kg
        if not 2 <= fpk <= 80:                          # weight or total mis-read: not a usable profile
            continue
        cl_f, boq_f = _one(batch_dir / r.inquiry_id, "*_cost_lines.csv"), _one(batch_dir / r.inquiry_id, "*_boq_lines.csv")
        if cl_f is None:
            continue
        cl = pd.read_csv(cl_f)
        cl = cl[cl["sheet"] == r.best_tab]
        if cl.empty:
            continue
        esc = escalation(r.inquiry_id)                       # money per kg -> the price date's money (rules.py)
        per_kg = (cl[~cl["category"].isin(["material", "margin", "contingency"])]
                  .groupby("category")["amount"].sum() / r.weight_kg * esc).round(4).to_dict()
        cost = cl[~cl["category"].isin(["margin"])]["amount"].sum()
        direct = cl[~cl["category"].isin(["margin", "contingency"])]["amount"].sum()
        marg = cl[cl["category"] == "margin"]["amount"].sum()
        cont = cl[cl["category"] == "contingency"]["amount"].sum()
        parts = set()
        if boq_f is not None:
            b = pd.read_csv(boq_f, dtype={"part_no": str})
            parts = set(b["part_no"].dropna().str.replace(r"[_-]\d{1,2}$", "", regex=True))
        out[r.inquiry_id] = JobProfile(
            r.inquiry_id, str(r.customer or ""), r.weight_kg, per_kg,
            round(100 * marg / cost, 2) if cost > 0 and marg > 0 else None,
            round(100 * cont / direct, 2) if direct > 0 and cont > 0 else None, round(fpk * esc, 3), parts)
    return out


CUSTOMER_SUFFIX = re.compile(r"[\s,.]+(middle\s+east|me|uae|dubai|abu\s+dhabi|fze|fzco|fz\s*llc|llc|l\.?l\.?c|"
                             r"ltd|limited|co|company|corporation|corp|inc|est|establishment|trading|group)\.?$", re.I)


def customer_key(name) -> str:
    """'MICHA SOLAR MIDDLE EAST' and 'MICHA SOLAR' are one customer: drop region / legal-form words at the end."""
    k = re.sub(r"\s+", " ", str(name or "")).strip().lower()
    while True:
        k2 = CUSTOMER_SUFFIX.sub("", k).strip(" ,.")
        if k2 == k or not k2:
            return k
        k = k2


def comparable_jobs(profiles: dict, need: pd.DataFrame, customer: str | None, exclude: str | None,
                    k: int = 5) -> tuple[list, str]:
    """Most similar past jobs: shared part numbers, then same customer, then the whole package."""
    pool = {j: p for j, p in profiles.items() if j != exclude}
    want = set(need["part_no"].dropna().astype(str).str.replace(r"[_-]\d{1,2}$", "", regex=True))
    if want:
        shared = sorted(((len(want & p.parts) / len(want), j) for j, p in pool.items() if want & p.parts), reverse=True)
        if shared and shared[0][0] >= 0.2:
            return [j for _, j in shared[:k]], "share part numbers with this RFQ"
    if customer:
        same = [j for j, p in pool.items() if customer_key(p.customer) == customer_key(customer)]
        if same:
            return same[-k:], f"same customer ({customer})"
    return list(pool), "all past jobs of the package"


FINISH_WORDS = {"galvanizing": r"galvani[sz]|\bhdg\b|hot[- ]?dip",
                "painting": r"paint|coating\s*system|powder\s*coat|epoxy|polyurethane"}


def rfq_finish(texts) -> dict[str, str]:
    """Finish work the RFQ mentions -> evidence ('painting': 'drawing notes: painted')."""
    out = {}
    for t in texts:
        for cat, pat in FINISH_WORDS.items():
            m = re.search(pat, str(t or ""), re.I)
            if m and cat not in out:
                out[cat] = f"'{str(t)[:60]}'"
    return out


def material_by_job(batch_dir: Path) -> dict[str, tuple[str, bool]]:
    """Every readable past job -> (customer, material priced?). Not priced = customer-supplied steel?"""
    batch_dir = Path(batch_dir)
    s = pd.read_csv(batch_dir / "batch_summary.csv", dtype={"inquiry_id": str})
    out = {}
    for r in s.itertuples(index=False):
        if r.status != "ok":
            continue
        cl_f = _one(batch_dir / r.inquiry_id, "*_cost_lines.csv")
        if cl_f is None:
            continue
        cl = pd.read_csv(cl_f)
        cl = cl[cl["sheet"] == r.best_tab]
        if len(cl):
            out[r.inquiry_id] = (str(r.customer or ""), cl.loc[cl["category"] == "material", "amount"].fillna(0).sum() > 0)
    return out


def customer_material_evidence(texts, material_jobs: dict, customer: str | None, jobs: list,
                               exclude: str | None = None) -> list[str]:
    """Reasons to think the customer supplies the material: RFQ wording, the customer's past jobs (2 or more,
    or at least half of them, priced without material), the comparable jobs (at least half).
    Empty list = no sign. The draft keeps material priced; the estimator decides."""
    from .pdf_drawing import SUPPLY
    why = []
    said = next((str(t) for t in texts or [] if SUPPLY.search(str(t))), None)
    if said:
        m = SUPPLY.search(said)
        why.append(f"RFQ says '...{said[max(0, m.start() - 40):m.end() + 20]}...'")
    mj = {j: v for j, v in material_jobs.items() if j != exclude}
    if customer:
        mine = {j: priced for j, (c, priced) in mj.items() if customer_key(c) == customer_key(customer)}
        none = sorted(j for j, priced in mine.items() if not priced)
        if none and (len(none) >= 2 or 2 * len(none) >= len(mine)):
            why.append(f"{len(none)} of {len(mine)} past {customer} jobs priced without material: {', '.join(none[:5])}")
    comp = [j for j in jobs if j in mj and not mj[j][1]]
    if comp and len(jobs) <= 10 and 2 * len(comp) >= len(jobs):
        why.append(f"{len(comp)} of {len(jobs)} comparable jobs priced without material")
    return why


def build_costs_from_jobs(items: list, h: History, profiles: dict, jobs: list, why: str,
                          finish: dict | None = None) -> list:
    """Material from the family rate; every other category as the median AED/kg of the comparable jobs
    (a job without that category counts as 0, so scope follows what similar jobs had)."""
    kg_by_fam: dict[str, float] = {}
    for it in items:
        if it.total_kg:
            kg_by_fam[it.family] = kg_by_fam.get(it.family, 0) + it.total_kg
    total_kg = sum(kg_by_fam.values())
    out: list[CostItem] = []
    for fam, kg in sorted(kg_by_fam.items()):
        r = h.material_kg.get(fam)
        out.append(CostItem(f"Materials ({fam})", "material", "per_kg", round(kg, 2), r.value if r else None,
                            round(kg * r.value, 2) if r else None,
                            r.source("AED/kg for " + fam) if r else "no past rate: estimator",
                            [] if r else [f"no past {fam} rate"]))
    ps = [profiles[j] for j in jobs]
    profiles = profiles or {}
    cats = sorted({c for p in ps for c in p.per_kg})
    names = ", ".join(jobs[:5]) + (" ..." if len(jobs) > 5 else "")
    for cat in cats:
        vals = [p.per_kg.get(cat, 0.0) for p in ps]
        m = round(float(median(vals)), 4)
        used = sum(v > 0 for v in vals)
        if m <= 0:
            if used and cat not in (finish or {}):
                # a minority of the comparable jobs had it (painting on top of HDG ...): show it, unpriced
                when = round(float(median([v for v in vals if v > 0])), 4)
                out.append(CostItem(cat.replace("_", " ").capitalize() + " (not priced)", cat, "per_kg",
                                    round(total_kg, 2), when, None,
                                    f"{used} of {len(ps)} comparable jobs had it ({names}), median {when} AED/kg",
                                    [f"{cat.replace('_', ' ')} in {used} of {len(ps)} comparable jobs: add at "
                                     f"{when} AED/kg (AED {total_kg * when:,.0f}) if this RFQ needs it"]))
            continue
        out.append(CostItem(cat.replace("_", " ").capitalize(), cat, "per_kg", round(total_kg, 2), m,
                            round(total_kg * m, 2),
                            f"median AED/kg of {len(ps)} comparable jobs ({why}: {names}); used in {used} of them"))
    bo = [it for it in items if it.bought_out]
    if bo:
        out.append(CostItem(f"Bought-out items ({len(bo)} lines: bolts, nuts ...)", "bought_out", "per_lot",
                            float(sum(it.qty or 0 for it in bo)), None, None, "supplier price per piece",
                            ["bought-out items: estimator to price"]))
    # finish work the RFQ asks for but the comparable jobs did not have: add it, flagged
    have = {c.category for c in out}
    for cat, evidence in (finish or {}).items():
        if cat in have:
            continue
        done = [p.per_kg[cat] for p in profiles.values() if p.per_kg.get(cat, 0) > 0]
        if not done:
            continue
        m = round(float(median(done)), 4)
        out.append(CostItem(cat.capitalize() + " (RFQ mentions it)", cat, "per_kg", round(total_kg, 2), m,
                            round(total_kg * m, 2), f"median AED/kg of {len(done)} past jobs that had {cat}",
                            [f"RFQ mentions {cat} ({evidence}) but the comparable jobs had none: keep or remove"]))
    direct = sum(c.amount or 0 for c in out)
    for cat, attr in (("contingency", "contingency_pct"), ("margin", "margin_pct")):
        vals = [getattr(p, attr) for p in ps if getattr(p, attr) is not None]
        fallback = False
        if not vals and cat == "margin":   # the comparable jobs show no margin: use the package's
            vals, fallback = [p.margin_pct for p in profiles.values() if p.margin_pct is not None], True
        if not vals:
            continue
        pct = round(float(median(vals)), 2)
        base = direct if cat == "contingency" else sum(c.amount or 0 for c in out)
        out.append(CostItem(cat.capitalize(), cat, "pct", round(base, 2), pct, round(base * pct / 100, 2),
                            f"median % of {len(vals)} " + ("past jobs of the package" if fallback
                                                           else f"comparable jobs ({names})"),
                            ["comparable jobs show no margin: package median used"] if fallback else []))
    return out
