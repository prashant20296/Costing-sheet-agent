"""Back-test the P6 (trading) draft, leave-one-job-out: principal prices of a past job -> our quoted total.

usage: python scripts/backtest_p6.py   (run from the repo root)
Input per job = its principal prices (supplier unit cost, currency, qty) as the costing sheet holds them;
yardstick = the quoted prices on the same sheet (in AED), and the offer total where it covers the same lines.
Writes data/interim/backtest_pkg6_jobs.csv.
"""
import json
import sys
from pathlib import Path
from statistics import median

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.trading import FX_TO_AED, load_uplifts, make_trade_draft  # noqa: E402

B = Path("data/interim/packages/pkg6/batch")
up = load_uplifts(B)
print(len(up), "past trading jobs/currencies:", up.to_dict("records"))
out = []
for f in sorted(B.glob("*/*.json")):
    d = json.loads(f.read_text(encoding="utf-8"))
    lines, quoted = [], 0.0
    for s in (d.get("costing") or {}).get("scenarios", []):
        for b in s.get("boq", []):
            sup, q, cur = b.get("supplier_unit_cost"), b.get("unit_price"), b.get("currency")
            qcur = b.get("quoted_currency") or cur
            ok = sup and q and cur in FX_TO_AED and qcur in FX_TO_AED and b.get("qty")
            if ok and 0.8 <= q * FX_TO_AED[qcur] / (sup * FX_TO_AED[cur]) <= 4:    # else a misread line (13625)
                lines.append({"description": b.get("description"), "qty": b["qty"], "uom": b.get("uom"),
                              "principal_price": sup, "currency": cur})
                quoted += q * b["qty"] * FX_TO_AED[qcur]
        if lines:
            break                     # one tab per job (the first trading tab)
    if not lines:
        continue
    dr = make_trade_draft(f.parent.name, lines, up, exclude_job=f.parent.name)
    if not dr.total_aed:
        continue
    out.append({"inquiry_id": f.parent.name, "lines": len(lines), "quoted_aed": round(quoted, 2),
                "draft_aed": dr.total_aed, "gap_pct": round(100 * (dr.total_aed / quoted - 1), 1)})
J = pd.DataFrame(out)
J.to_csv("data/interim/backtest_pkg6_jobs.csv", index=False)
print(J.to_string(index=False))
g = J["gap_pct"].abs()
print(f"P6 trading: {len(J)} jobs, median |gap| {median(g):.1f} %, within 20 %: {(g <= 20).mean():.0%}")
