"""What won orders' BOMs say about each part (net size, thickness), and how the old estimates differ.

reads  data/interim/orders/order_part_hits.csv   (scripts/order_parts.py)
writes data/interim/orders/order_bom_parts.csv   one row per part: BOM thickness / net size  -> used by part_library.py
       data/interim/orders/order_vs_library.csv  comparison with the estimate-based library
Pipeline: part_library.py -> order_parts.py -> order_vs_library.py -> part_library.py (now BOM first)
"""
from collections import Counter

import pandas as pd

from costing_agent.orders import bom_values
from costing_agent.rules import fmt_size, parse_size

hits = pd.read_csv("data/interim/orders/order_part_hits.csv", dtype=str)
hits = hits[hits["role"] != "uem_costing"]                      # estimates are not BOM data

recs = []
for _, r in hits.iterrows():
    t, size = bom_values(r["row_values"], r["part_no"])
    if t is not None:
        recs.append({"part_no": r["part_no"], "order": r["order"], "t": t, "size": fmt_size(size) if size else None})
got = pd.DataFrame(recs)


def most_common(s):
    c = Counter(v for v in s.dropna())
    return c.most_common(1)[0][0] if c else None


bom = got.groupby("part_no").agg(
    bom_thick_mm=("t", most_common),
    bom_thick_all=("t", lambda s: " | ".join(sorted({f"{v:g}" for v in s}))),
    bom_net_size=("size", most_common),
    bom_size_all=("size", lambda s: " | ".join(sorted({v for v in s.dropna()}))),
    bom_orders=("order", lambda s: " ".join(sorted(set(s)))),
).reset_index()
bom.to_csv("data/interim/orders/order_bom_parts.csv", index=False)
print(len(bom), "parts with BOM data;", bom["bom_net_size"].notna().sum(), "with a net size;",
      (bom["bom_thick_all"].str.contains("|", regex=False)).sum(), "with more than one BOM thickness")

# comparison with what the old estimates said (estimate columns of the library)
lib = pd.read_csv("data/interim/part_library_pkg8.csv", dtype=str)
c = lib[["part_no", "description", "thick_mm", "best_size"]].merge(bom, on="part_no")
c["thick_differs"] = [f"{float(b):g}" not in {f"{float(x):g}" for x in str(e).split(" | ") if x not in ("", "nan")}
                      for b, e in zip(c["bom_thick_mm"], c["thick_mm"])]
dl, dw = [], []
for e, b in zip(c["best_size"], c["bom_net_size"]):
    e, b = parse_size(e), parse_size(b)
    dl.append(round((e[0] - b[0]) * 1000) if e and b else None)
    dw.append(round((e[1] - b[1]) * 1000) if e and b else None)
c["est_minus_bom_L_mm"], c["est_minus_bom_W_mm"] = dl, dw
c.to_csv("data/interim/orders/order_vs_library.csv", index=False)
print("thickness differs from estimate:", c["thick_differs"].sum(), "parts:",
      " ".join(c.loc[c["thick_differs"], "part_no"]))
s = c.dropna(subset=["est_minus_bom_L_mm"])
print(f"size: {len(s)} parts; estimate minus BOM, median L +{s['est_minus_bom_L_mm'].median():g} mm, "
      f"W +{s['est_minus_bom_W_mm'].median():g} mm")
