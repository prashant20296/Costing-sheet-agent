"""Equipment price list (bought-out items) from every past costing sheet, all packages.

usage: python scripts/equipment_prices.py      (run from the repo root, after `costing-agent batch`)
Writes data/interim/equipment_prices_lines.csv (one row per past costing line) and
outputs/equipment_price_list.xlsx (Summary: one row per kind / type / size / rating / material, with the
number of past prices, median, range and the latest year; Lines: every price with its job and sheet).

What counts as equipment: pumps, valves, instruments, strainers / filters, tanks / vessels, motors, actuators,
hoses, accumulators, panels, compressors, regulators, flow meters, heaters, lifting gear. Pipe, fittings,
flanges and steel are the fabricated scope and stay in the item library (item_rates.py).
Prices are what our estimators wrote in the costing sheet (normally the supplier's price to us), not quotes.
"""
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.item_rates import load_library, rating, size_in, subtype  # noqa: E402

EQUIP = [("pump", r"\bpump"), ("actuator", r"actuat|gear\s*box|gearbox"),
         ("valve", r"valve|\bdbb\b|\bnrv\b"), ("strainer / filter", r"strainer|filter"),
         ("flow meter", r"flow\s*meter|flowmeter|rotameter|coriolis|turbine meter|ultrasonic meter"),
         ("instrument", r"gauge|transmitter|switch|indicator|sensor|thermowell|analy[sz]er|thermometer|manometer"),
         ("regulator", r"regulator|prv\b|pressure reducing"),
         ("tank / vessel", r"\btank\b|vessel|receiver|separator|pulsation|dampener|calibration pot|accumulator"),
         ("motor / drive", r"\bmotor\b|\bvfd\b|variable frequency|drive\b"),
         ("hose", r"\bhose"), ("compressor / blower", r"compressor|blower|fan\b"), ("heater", r"heater"),
         ("panel / electrical", r"\bpanel\b|junction box|\bjb\b|cabinet|enclosure|\bplc\b|light fitting|luminaire"),
         ("lifting gear", r"shackle|sling|hoist|chain block|turnbuckle|pad\s*eye")]
EXCLUDE = re.compile(r"\bpipe\b(?!.*valve)|fabricat|frame|support|plate|bracket|labou?r|testing|painting", re.I)


def equip_kind(desc: str) -> str | None:
    t = str(desc).lower()
    if EXCLUDE.search(t) and not re.search(r"valve|pump|gauge|transmitter|actuat", t):
        return None
    return next((k for k, rx in EQUIP if re.search(rx, t)), None)


def main():
    dirs = sorted(Path("data/interim/packages").glob("pkg*/batch"))
    lib = load_library(dirs)
    lib = lib[lib["unit_price"].notna()].copy()
    lib["equipment"] = lib["description"].map(equip_kind)
    eq = lib[lib["equipment"].notna()].copy()
    eq["type"] = [subtype(d, "valve") if k == "valve" else None for d, k in zip(eq.description, eq.equipment)]
    eq["size_in"] = eq["description"].map(size_in)
    eq["rating"] = eq["description"].map(rating)
    meta = []
    for d in dirs:
        m = d.parent / "manifest" / "manifest_inquiries.csv"
        if m.is_file():
            meta.append(pd.read_csv(m, dtype=str, usecols=["inquiry_id", "year", "customer"]))
    meta = pd.concat(meta).drop_duplicates("inquiry_id").set_index("inquiry_id")
    eq["year"] = eq["job"].map(meta["year"])
    eq["customer"] = eq["job"].map(meta["customer"])
    eq = eq.drop_duplicates(["job", "description", "unit_price"])
    key = ["equipment", "type", "size_in", "rating", "mat"]
    g = eq.fillna({k: "" for k in key}).groupby(key, dropna=False)
    summ = g.agg(prices=("unit_price", "size"), median_aed=("unit_price", "median"), min_aed=("unit_price", "min"),
                 max_aed=("unit_price", "max"), latest_year=("year", "max"), jobs=("job", lambda s: ", ".join(sorted(set(s))[:6])),
                 example=("description", lambda s: s.iloc[-1][:110])).reset_index()
    summ["spread"] = (summ["max_aed"] / summ["min_aed"]).round(1)
    summ["use"] = ["guide" if n >= 3 and sp <= 3 else ("one past price: check" if n == 1 else
                   ("wide spread: quote needed" if sp > 3 else "few prices: check")) for n, sp in zip(summ.prices, summ.spread)]
    summ = summ.sort_values(["equipment", "type", "size_in", "rating"])
    cols = ["equipment", "type", "size_in", "rating", "mat", "description", "qty", "uom", "unit_price", "job", "pkg",
            "year", "customer"]
    eq[cols].to_csv("data/interim/equipment_prices_lines.csv", index=False)
    out = Path("outputs/equipment_price_list.xlsx")
    out.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        summ.to_excel(xw, sheet_name="Summary", index=False)
        eq[cols].sort_values(["equipment", "type", "size_in"]).to_excel(xw, sheet_name="Lines", index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = min(60, max(10, max(len(str(c.value or "")) for c in col[:200]) + 2))
    print(f"{len(eq)} equipment prices from {eq.job.nunique()} jobs -> {len(summ)} price groups "
          f"({(summ.use == 'guide').sum()} usable as a guide)")
    print(eq.groupby("equipment").agg(prices=("unit_price", "size"), jobs=("job", "nunique")).sort_values("prices", ascending=False).to_string())
    print(summ.use.value_counts().to_string())


if __name__ == "__main__":
    main()
