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


def escalation(job: str, to=None, rate: float | None = None) -> float:
    """Factor that brings a price of inquiry `job` to the date `to` (default today); 1.0 if its date is unknown."""
    from datetime import date
    d = job_dates().get(str(job))
    if d is None:
        return 1.0
    r = escalation_rate() if rate is None else rate
    return (1 + r) ** max(months_between(d, to or date.today()), 0.0)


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
