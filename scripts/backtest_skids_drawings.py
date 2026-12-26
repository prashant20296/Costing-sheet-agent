"""Back-test draft-rfq on package 2 RFQs whose drawings hold BOM tables drawn as lines (read from page images).

usage: python scripts/backtest_skids_drawings.py <label> <azure-max-pages> [inquiry ...]
  label: name of this run (before / after); azure-max-pages: pages each inquiry may spend (0 = cached only)
Inquiries default to data/interim/p2_outlined_pages.csv (pages > 0). Yardsticks: the job's headline costing tab,
the sum of its item tabs (summary / revision tabs left out) and the offer.
Output (local): data/interim/backtest_p2_drawings_<label>.csv
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from statistics import median

import pandas as pd

OUT = Path("C:/Users/mishr/AppData/Local/Temp/costing_bt_drawings")
SUMMARY_TAB = re.compile(r"summary|sheet\d|price|old|\(\d\)|\br\d\b|rev", re.I)


def tabs_total(job: str) -> float | None:
    f = Path(f"data/interim/packages/pkg2/batch/{job}/{job}_cost_lines.csv")
    if not f.is_file():
        return None
    c = pd.read_csv(f)
    c = c[~c["sheet"].astype(str).str.contains(SUMMARY_TAB)]
    t = c[c["category"].astype(str) == "final_total"].groupby("sheet")["amount"].max()
    if t.empty:
        t = c.groupby("sheet")["amount"].sum()
    return float(t.sum()) if len(t) else None


def main(label: str, max_pages: str, *ids: str) -> None:
    if not ids:
        d = pd.read_csv("data/interim/p2_outlined_pages.csv", dtype={"inq": str})
        ids = tuple(d.loc[d["pages"] > 0, "inq"])
    summ = pd.read_csv("data/interim/packages/pkg2/batch/batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
    rows = []
    for inq in ids:
        cmd = [sys.executable, "-m", "costing_agent.cli", "draft-rfq", inq, "--package", "2", "--azure",
               "--azure-max-pages", max_pages, "--as-new", "--out", str(OUT / label)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, env={**__import__("os").environ,
                                                                                    "OPENBLAS_NUM_THREADS": "1"})
        out = r.stdout + r.stderr
        tot = re.search(r"draft total AED ([\d,]+)", out)
        mat = re.findall(r"priced\), material AED ([\d,]+)", out)      # not the similar past jobs' lines
        lines = re.search(r"(\d+) lines \((\d+) priced\)", out)
        drawn = len(re.findall(r"parts list drawn as lines", out))
        pages = re.search(r"Azure pages used now: (\d+)", out)
        s = summ.loc[inq] if inq in summ.index else None
        rows.append({"inquiry_id": inq, "draft": float(tot.group(1).replace(",", "")) if tot else 0.0,
                     "material": float(mat[-1].replace(",", "")) if mat else 0.0,
                     "lines": int(lines.group(1)) if lines else 0, "priced": int(lines.group(2)) if lines else 0,
                     "drawn_files": drawn, "azure_pages": int(pages.group(1)) if pages else 0,
                     "headline": float(s["final_total"]) if s is not None and s["final_total"] == s["final_total"] else None,
                     "tabs": tabs_total(inq),
                     "offer": float(s["offer_total"]) if s is not None and "offer_total" in s and s["offer_total"] == s["offer_total"] else None})
        print(inq, rows[-1]["draft"], "drawn files", drawn, "pages", rows[-1]["azure_pages"], flush=True)
    d = pd.DataFrame(rows)
    for y in ("headline", "tabs", "offer"):
        d[f"vs_{y}_pct"] = (100 * (d["draft"] / d[y] - 1)).round(1)
    d.to_csv(f"data/interim/backtest_p2_drawings_{label}.csv", index=False)
    pd.set_option("display.width", 220)
    print(d.to_string(index=False))
    for y in ("headline", "tabs", "offer"):
        g = d[(d["draft"] > 0) & d[y].notna()][f"vs_{y}_pct"].abs()
        print(f"vs {y}: {len(g)} drafted, median |gap| {median(g) if len(g) else float('nan'):.1f} %, "
              f"within 25 %: {(g <= 25).sum()}")
    print("pages spent:", int(d["azure_pages"].sum()))


if __name__ == "__main__":
    main(*sys.argv[1:])
