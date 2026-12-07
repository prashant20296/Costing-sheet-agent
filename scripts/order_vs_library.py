"""Compare what won orders' BOMs say about a part with what the estimate-based part library says.

Two shapes of order row are read (from order_part_hits.csv):
  * description with thickness:  'Vertical stand low (6 mm) | 58000002 | 24 ...'   -> thickness only
  * UEM area/weight sheet:       '1 | 58000001 | 58000001 | Anchor plate | 0.3 | 0.45 | 20 | ...'
                                  -> length m, width m, thickness mm (the first 3 numbers after the name)
writes data/interim/orders/order_vs_library.csv (git-ignored)
"""
import re

import pandas as pd

hits = pd.read_csv("data/interim/orders/order_part_hits.csv", dtype=str)
hits = hits[hits["role"] != "uem_costing"]                      # estimates are already in the library
lib = pd.read_csv("data/interim/part_library_pkg8.csv", dtype={"part_no": str, "best_thick_mm": str})

MM = re.compile(r"\((\d+(?:\.\d+)?)\s*mm\)", re.I)


def num(s):
    try:
        return float(s)
    except ValueError:
        return None


def read_row(r):
    cells = [c.strip() for c in r["row_values"].split(" | ")]
    t = MM.search(r["row_values"])
    if t:
        return pd.Series({"o_thick": float(t.group(1)), "o_size": None, "shape": "desc_mm"})
    # area/weight sheet: after the last text cell that is not the part number, take 3 numbers
    idx = [i for i, c in enumerate(cells) if num(c) is None and r["part_no"] not in c]
    if idx:
        nums = [num(c) for c in cells[idx[-1] + 1: idx[-1] + 4]]
        if len(nums) == 3 and None not in nums and nums[0] < 15 and nums[1] < 15 and 0 < nums[2] <= 50:
            L, W = max(nums[:2]), min(nums[:2])
            return pd.Series({"o_thick": nums[2], "o_size": f"{round(L, 3)} x {round(W, 3)}", "shape": "lwt"})
    return pd.Series({"o_thick": None, "o_size": None, "shape": ""})


hits[["o_thick", "o_size", "shape"]] = hits.apply(read_row, axis=1)
got = hits[hits["shape"] != ""]
per_part = got.groupby("part_no").agg(
    orders=("order", lambda s: " ".join(sorted(set(s)))),
    order_thick=("o_thick", lambda s: " | ".join(sorted({f"{v:g}" for v in s.dropna()}))),
    order_size=("o_size", lambda s: " | ".join(sorted({v for v in s.dropna()}))),
).reset_index()
cmp_ = lib.merge(per_part, on="part_no", how="inner")
lib_t = cmp_["best_thick_mm"].fillna(cmp_["thick_mm"]).astype(str)
cmp_["thick_match"] = [ (str(t) in {f"{float(x):g}" for x in l.split(" | ") if num(x) is not None}) if t else None
                        for t, l in zip(cmp_["order_thick"], lib_t)]
cmp_["size_match"] = [(b in o.split(" | ")) if o else None for b, o in zip(cmp_["best_size"].astype(str), cmp_["order_size"])]
cols = ["part_no", "description", "thick_mm", "best_thick_mm", "order_thick", "thick_match",
        "best_size", "size_from", "size_from_won", "order_size", "size_match", "orders", "flag"]
cmp_[cols].to_csv("data/interim/orders/order_vs_library.csv", index=False)

print(len(cmp_), "library parts with a readable order row")
print("thickness: order agrees", (cmp_["thick_match"] == True).sum(), "| differs", (cmp_["thick_match"] == False).sum())
s = cmp_[cmp_["order_size"] != ""]
print("size (from area/weight sheets):", len(s), "parts; agrees", (s["size_match"] == True).sum(),
      "| differs", (s["size_match"] == False).sum())
pd.set_option("display.width", 250)
print(cmp_[(cmp_["thick_match"] == False) | (cmp_["size_match"] == False)]
      [["part_no", "thick_mm", "order_thick", "best_size", "size_from_won", "order_size", "orders"]].to_string(index=False))
