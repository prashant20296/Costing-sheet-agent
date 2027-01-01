"""Carbon-steel price index (AED per kg) from our own supplier purchase orders, for rules.steel_index.

Input: data/interim/orders/steel_aed_per_kg.csv (scripts/escalation_from_pos.py: plate and sections bought by the
piece, weight from the size).  One point per half year at its middle (1 Apr / 1 Oct): the median AED/kg of the
lines in it, 1.5-6 AED/kg only (cut pieces and mis-read sizes fall outside).  A half year with lines from fewer than
three orders is pooled with the half year before it.
Output: data/interim/steel_index.csv (date, aed_kg, lines, orders) - kept in the production library pack.
"""
from __future__ import annotations

import sys

import pandas as pd

SRC = sys.argv[1] if len(sys.argv) > 1 else "data/interim/orders/steel_aed_per_kg.csv"
OUT = "data/interim/steel_index.csv"
MIN_ORDERS = 3


def main() -> None:
    s = pd.read_csv(SRC, parse_dates=["when"])
    s = s[(s.aed_kg > 1.5) & (s.aed_kg < 6)].copy()
    s["half"] = s.when.dt.year * 2 + (s.when.dt.month > 6)
    groups: list[list[int]] = []
    for h in sorted(s.half.unique()):
        if groups and s[s.half == h].so.nunique() < MIN_ORDERS:
            groups[-1].append(h)
        else:
            groups.append([h])
    rows = []
    for g in groups:
        x = s[s.half.isin(g)]
        mid = pd.Timestamp(year=int(g[0] // 2), month=4 if g[0] % 2 == 0 else 10, day=1)
        if len(g) > 1:                       # pooled: the middle of the pooled span
            end = pd.Timestamp(year=int(g[-1] // 2), month=4 if g[-1] % 2 == 0 else 10, day=1)
            mid = mid + (end - mid) / 2
        rows.append({"date": mid.date().isoformat(), "aed_kg": round(float(x.aed_kg.median()), 3),
                     "lines": len(x), "orders": x.so.nunique()})
    # a first half year with too few orders stays as it is (nothing before it to pool with)
    t = pd.DataFrame(rows)
    t.to_csv(OUT, index=False)
    print(t.to_string(index=False))


if __name__ == "__main__":
    main()
