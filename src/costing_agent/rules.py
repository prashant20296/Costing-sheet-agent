"""Estimating rules decided with Prashant (no customer data): kept in estimating_rules.toml.

Plate cutting allowance (7 Dec 2026): the estimate prices the plate blank that is bought and cut,
the BOM gives the net part. blank = (net length + allow_length_mm) x (net width + allow_width_mm).
Measured on Package 8 solar-structure plates (13369/13685/13786 vs orders 2250/2251/2340):
median +5 mm on length, +29 mm on width (area +13 % median); a % rule fits small plates badly.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

DEFAULTS = {"plate": {"allow_length_mm": 10.0, "allow_width_mm": 30.0}}


def load_rules(path: str | Path = "estimating_rules.toml") -> dict:
    p = Path(path)
    if not p.is_file():
        return DEFAULTS
    with open(p, "rb") as fh:
        data = tomllib.load(fh)
    return {**DEFAULTS, **data}


def parse_size(s) -> tuple[float, float] | None:
    """'2.54 x 0.41' -> (2.54, 0.41), long side first; anything else -> None."""
    try:
        a, b = (float(x) for x in str(s).split(" x "))
    except (TypeError, ValueError):
        return None
    return (max(a, b), min(a, b))


def fmt_size(lw: tuple[float, float] | None) -> str:
    return "" if lw is None else f"{round(lw[0], 3):g} x {round(lw[1], 3):g}"


def blank_from_net(net: tuple[float, float], rules: dict) -> tuple[float, float]:
    r = rules["plate"]
    return (net[0] + r["allow_length_mm"] / 1000, net[1] + r["allow_width_mm"] / 1000)


def net_from_blank(blank: tuple[float, float], rules: dict) -> tuple[float, float]:
    r = rules["plate"]
    return (max(blank[0] - r["allow_length_mm"] / 1000, 0.0), max(blank[1] - r["allow_width_mm"] / 1000, 0.0))


# ----------------------------------------------------------------------------- price escalation (31 Dec 2026)
# Prashant: past part prices rise 0.25-0.5 % a month. Every past price the generators reuse is brought to today's
# money: price x (1 + rate) ^ months since the inquiry date. Back-tests divide the draft by the same factor of the
# job under test, which is the same as escalating each past price from its own date to that job's date.
# The rate: [prices] escalation_per_month in estimating_rules.toml; env COSTING_ESCALATION overrides (back-tests).
ESCALATION_DEFAULT = 0.00375
_DATES: dict[str, "date"] | None = None


def escalation_rate() -> float:
    import os
    if os.environ.get("COSTING_ESCALATION") not in (None, ""):
        return float(os.environ["COSTING_ESCALATION"])
    return float(load_rules().get("prices", {}).get("escalation_per_month", ESCALATION_DEFAULT))


def job_dates(root: str | Path = "data/interim/packages") -> dict:
    """inquiry id -> inquiry date, from every package manifest (dd/mm/yyyy; else 1 July of its year)."""
    global _DATES
    if _DATES is None:
        import csv
        from datetime import date, datetime
        _DATES = {}
        for f in Path(root).glob("pkg*/manifest/manifest_inquiries.csv"):
            with open(f, encoding="utf-8-sig", newline="") as fh:
                for r in csv.DictReader(fh):
                    d = None
                    try:
                        d = datetime.strptime((r.get("date") or "").strip(), "%d/%m/%Y").date()
                    except ValueError:
                        y = (r.get("year") or "").strip()
                        d = date(int(y), 7, 1) if y.isdigit() else None
                    if d:
                        _DATES[str(r["inquiry_id"]).strip()] = d
    return _DATES


def months_between(a, b) -> float:
    return (b - a).days / 30.4375


_PRICE_DATE = None
STEEL_INDEX = Path("data/interim/steel_index.csv")
_STEEL: list | None = None


def price_date():
    """The date drafts are priced at: today, unless a back-test set the date of the job under test."""
    from datetime import date
    return _PRICE_DATE or date.today()


def set_price_date(d=None) -> None:
    """Price drafts at date `d` (None = today again).  Back-tests set the tested job's date before loading the
    library, so every past price is brought to that date and no conversion afterwards is needed."""
    global _PRICE_DATE
    _PRICE_DATE = d


def escalation(job: str, to=None, rate: float | None = None) -> float:
    """Factor that brings a price of inquiry `job` to the date `to` (default the price date, normally today);
    1.0 if its date is unknown."""
    d = job_dates().get(str(job))
    if d is None:
        return 1.0
    r = escalation_rate() if rate is None else rate
    # a price newer than the target date is brought back (a back-test priced at an older job's date)
    return (1 + r) ** months_between(d, to or price_date())


def steel_on() -> bool:
    import os
    v = os.environ.get("COSTING_STEEL_INDEX")
    if v not in (None, ""):
        return v not in ("0", "false", "no")
    return bool(load_rules().get("prices", {}).get("steel_index", False))


def steel_index(d) -> float | None:
    """Carbon-steel AED/kg at date d from our supplier POs (data/interim/steel_index.csv, scripts/build_steel_index.py):
    straight line between the half-year points; before the first / after the last point the flat monthly rate."""
    global _STEEL
    if _STEEL is None:
        import csv
        from datetime import date
        _STEEL = []
        if STEEL_INDEX.is_file():
            with open(STEEL_INDEX, encoding="utf-8", newline="") as fh:
                _STEEL = sorted((date.fromisoformat(r["date"]), float(r["aed_kg"])) for r in csv.DictReader(fh))
    if not _STEEL:
        return None
    r = escalation_rate()
    (d0, v0), (d1, v1) = _STEEL[0], _STEEL[-1]
    if d <= d0:
        return v0 / (1 + r) ** months_between(d, d0)
    if d >= d1:
        return v1 * (1 + r) ** months_between(d1, d)
    for (a, va), (b, vb) in zip(_STEEL, _STEEL[1:]):
        if a <= d <= b:
            return va + (vb - va) * (d - a).days / max((b - a).days, 1)
    return None


def steel_escalation(job: str, to=None) -> float:
    """Factor for the carbon-steel material of inquiry `job`: the steel index at the price date over the index at
    the job's date (when [prices] steel_index is on), else the flat escalation."""
    d = job_dates().get(str(job))
    if d is None or not steel_on():
        return escalation(job, to)
    a, b = steel_index(d), steel_index(to or price_date())
    return b / a if a and b else escalation(job, to)


def to_job_date(d, job: str):
    """Back-tests: a draft priced in today's money -> money of the date of inquiry `job` (its yardstick's date).
    Scales the draft's totals and the unit prices of its items / lines in place; returns the factor used."""
    k = 1 / escalation(job)
    for attr in ("final_total", "material"):
        if isinstance(getattr(d, attr, None), (int, float)):
            setattr(d, attr, getattr(d, attr) * k)
    for it in list(getattr(d, "items", []) or []) + list(getattr(d, "lines", []) or []):
        if isinstance(getattr(it, "unit_price", None), (int, float)):
            it.unit_price = it.unit_price * k
    return k
