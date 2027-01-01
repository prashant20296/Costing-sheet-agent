"""Measure the real monthly price rise from our own supplier purchase orders.

The same item (kind, material, size, schedule, rating, unit, and the same cleaned description) bought more than
once at different dates gives a price change over time.  log(unit price) is regressed on the months since the
first purchase of that item, after removing each item's own mean (a within-item fit), so the slope is the
typical monthly rise of the same thing.  Also a median of pairwise monthly rates for items bought twice or more.

Input: data/interim/supplier_po_lines.csv (scripts/supplier_po_prices.py).
Output (local only): data/interim/orders/escalation_from_pos.csv (one row per repeated item).
"""
from __future__ import annotations

import re
import sys

import numpy as np
import pandas as pd

LINES = sys.argv[1] if len(sys.argv) > 1 else "data/interim/supplier_po_lines.csv"
OUT = "data/interim/orders/escalation_from_pos.csv"


def clean(d: str) -> str:
    d = re.sub(r"\b(uem|factory|iml|make|brand|bothwell)\b.*$", "", str(d).lower())
    return re.sub(r"[^a-z0-9./\"]+", " ", d).strip()[:60]


def pick_dates(df: pd.DataFrame) -> pd.Series:
    """PO dates are written month-first or day-first; take the reading nearest the sales order's own date."""
    so = pd.read_csv("data/interim/orders/sales_orders_with_pkg.csv", dtype={"Title": str})
    od = pd.to_datetime(df["so"].astype(str).map(so.drop_duplicates("Title").set_index("Title")["Order Date"]),
                        errors="coerce")
    d = df["date"].astype(str).str.replace("/", "-")
    mf = pd.to_datetime(d, format="%m-%d-%Y", errors="coerce")
    dfirst = pd.to_datetime(d, format="%d-%m-%Y", errors="coerce")
    near_mf = (mf - od).abs() <= (dfirst - od).abs()
    out = mf.where(dfirst.isna() | (mf.notna() & (near_mf | od.isna())), dfirst)
    return out


PLATE = re.compile(r"(\d{3,4})\s*x\s*(\d{3,4})\s*x\s*(\d+(?:\.\d+)?)\s*mm", re.I)
KGM = re.compile(r"(\d+(?:\.\d+)?)\s*kg\s*/\s*m\b.*?(\d+(?:\.\d+)?)\s*m(?:tr|trs)?\b", re.I)


def steel_kg(desc: str, kind: str) -> float | None:
    """Weight of one piece of carbon steel plate (L x W x T mm) or section (kg/m x length)."""
    d = str(desc)
    if re.search(r"\b(ss|stainless|304|316|galv|gi\b|alumin|cpvc|pvc|hdpe|grp)", d, re.I):
        return None
    if kind == "plate":
        m = PLATE.search(d)
        if m:
            a, b, t = map(float, m.groups())
            return a / 1000 * b / 1000 * t * 7.85
    if kind == "section":
        m = KGM.search(d)
        if m:
            return float(m.group(1)) * float(m.group(2))
    return None


def steel_trend(df: pd.DataFrame) -> None:
    """AED per kg of carbon-steel plate and sections bought by the piece, by half year, and a fitted monthly rate."""
    s = df[df.kind.isin(["plate", "section"]) & df.uom.str.match(r"(?i)no|nos|pcs|each", na=False)].copy()
    s["kg"] = [steel_kg(d, k) for d, k in zip(s.description, s.kind)]
    s = s[s.kg.notna() & (s.kg > 1)]
    s["aed_kg"] = s.unit_price / s.kg
    s = s[(s.aed_kg > 1) & (s.aed_kg < 15)]
    if len(s) < 10:
        print("steel per kg: too few lines", len(s))
        return
    s["half"] = s.when.dt.year.astype(str) + "-H" + ((s.when.dt.month > 6) + 1).astype(str)
    t = s.groupby(["kind", "half"]).agg(lines=("aed_kg", "size"), aed_kg=("aed_kg", "median")).round(2)
    print("carbon steel AED/kg by half year (median of PO lines):")
    print(t.to_string())
    s["m"] = (s.when.dt.year - 2020) * 12 + s.when.dt.month
    s["thk"] = s.description.str.extract(PLATE)[2].astype(float).fillna(0).round(0)
    s["grp"] = s.kind + "|" + s.thk.astype(str)
    s["lp"] = np.log(s.aed_kg)
    s["lp_c"] = s.lp - s.groupby("grp").lp.transform("mean")
    s["m_c"] = s.m - s.groupby("grp").m.transform("mean")
    b = (s.lp_c * s.m_c).sum() / (s.m_c ** 2).sum()
    rng, boot = np.random.default_rng(0), []
    for _ in range(500):
        x = s.sample(len(s), replace=True, random_state=int(rng.integers(1e9)))
        boot.append((x.lp_c * x.m_c).sum() / (x.m_c ** 2).sum())
    lo, hi = np.percentile(boot, [5, 95])
    print(f"steel within plate-thickness / section fit: {100 * (np.exp(b) - 1):.2f} %/month "
          f"(90 % range {100 * (np.exp(lo) - 1):.2f} .. {100 * (np.exp(hi) - 1):.2f}), {len(s)} lines, "
          f"{s.so.nunique()} orders")
    s.to_csv("data/interim/orders/steel_aed_per_kg.csv", index=False)


def main() -> None:
    df = pd.read_csv(LINES)
    df = df[(df.currency == "AED") & (df.unit_price > 0)].copy()
    df["when"] = pick_dates(df)
    df = df[df["when"].notna()]
    steel_trend(df)
    df["m"] = (df["when"].dt.year - 2020) * 12 + df["when"].dt.month
    df["key"] = (df[["kind", "material", "size_in", "schedule", "rating", "uom"]].astype(object).fillna("").astype(str).agg("|".join, axis=1)
                 + "|" + df["description"].map(clean))
    # one price per item and month (median), then items seen in at least two months a quarter or more apart
    g = df.groupby(["key", "m"]).agg(p=("unit_price", "median"), kind=("kind", "first"), n=("so", "size")).reset_index()
    span = g.groupby("key")["m"].agg(lambda s: s.max() - s.min())
    keep = span[span >= 3].index
    g = g[g.key.isin(keep)].copy()
    g["lp"] = np.log(g["p"])
    g["lp_c"] = g["lp"] - g.groupby("key")["lp"].transform("mean")
    g["m_c"] = g["m"] - g.groupby("key")["m"].transform("mean")
    # drop wild jumps (a different item under the same words): more than x3 from the item's own median
    g = g[g["lp_c"].abs() < np.log(3)]
    slope = (g["lp_c"] * g["m_c"]).sum() / (g["m_c"] ** 2).sum()
    # pairwise first -> last per item
    fl = g.sort_values("m").groupby("key").agg(m0=("m", "first"), m1=("m", "last"), p0=("p", "first"),
                                                p1=("p", "last"), kind=("kind", "first"))
    fl["rate"] = (fl.p1 / fl.p0) ** (1 / (fl.m1 - fl.m0)) - 1
    fl.reset_index().to_csv(OUT, index=False)
    # bootstrap the slope over items
    keys = g.key.unique()
    rng, boot = np.random.default_rng(0), []
    by = {k: v for k, v in g.groupby("key")}
    for _ in range(500):
        s = pd.concat([by[k] for k in rng.choice(keys, len(keys))])
        boot.append((s.lp_c * s.m_c).sum() / (s.m_c ** 2).sum())
    lo, hi = np.percentile(boot, [5, 95])
    print(f"{len(df)} AED PO lines with a date, {df.so.nunique()} orders, "
          f"{df.when.min():%b %Y} .. {df.when.max():%b %Y}")
    print(f"{len(keys)} items bought in months at least a quarter apart ({len(g)} item-months)")
    print(f"within-item fit: {100 * (np.exp(slope) - 1):.2f} %/month "
          f"(90 % range {100 * (np.exp(lo) - 1):.2f} .. {100 * (np.exp(hi) - 1):.2f})")
    print(f"first->last per item: median {100 * fl.rate.median():.2f} %/month, "
          f"quartiles {100 * fl.rate.quantile(.25):.2f} .. {100 * fl.rate.quantile(.75):.2f}")
    k = fl.groupby("kind").rate.agg(["size", "median"]).sort_values("size", ascending=False).head(12)
    k["median"] = (100 * k["median"]).round(2)
    print("by kind (items, median %/month):")
    print(k.to_string())
    yr = df.assign(y=df.when.dt.year).groupby("y").size()
    print("PO lines per year:", yr.to_dict())


if __name__ == "__main__":
    main()
