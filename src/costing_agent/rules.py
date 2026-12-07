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
