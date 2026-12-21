"""Back-test P6 from the folder: the principal's quote found in the inquiry folder -> our price, vs the offer sent.

usage: python scripts/backtest_p6_quotes.py
Per P6 inquiry: find_quotes() picks the principal's quote (latest revision); the draft prices it with the
uplift of the other past trading jobs. Checks: quote total vs the principal cost on our costing sheet (same
currency), and the draft total vs the offer total. Writes data/interim/backtest_p6_quotes.csv.
"""
import json
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.principal_quote import find_quotes  # noqa: E402
from costing_agent.trading import FX_TO_AED, load_uplifts, make_trade_draft  # noqa: E402

warnings.filterwarnings("ignore")
B = Path("data/interim/packages/pkg6/batch")
up = load_uplifts(B)
inq = pd.read_csv("data/interim/packages/pkg6/manifest/manifest_inquiries.csv", dtype=str)
summ = pd.read_csv(B / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
out = []
for r in inq.itertuples():
    qs = find_quotes(Path(r.local_path))
    sup, cur_c = 0.0, None
    f = next(iter(sorted((B / r.inquiry_id).glob("*.json"))), None)
    if f:
        d = json.loads(f.read_text(encoding="utf-8"))
        for s in (d.get("costing") or {}).get("scenarios", []):
            for b in s.get("boq", []):
                if b.get("supplier_unit_cost") and b.get("qty"):
                    sup += b["supplier_unit_cost"] * b["qty"]
                    cur_c = b.get("currency")
            if sup:
                break
    offer = summ.loc[r.inquiry_id, "offer_total"] if r.inquiry_id in summ.index else None
    row = {"inquiry_id": r.inquiry_id, "quotes_found": len(qs), "costing_principal_total": round(sup, 2) or None,
           "costing_currency": cur_c, "offer_total": offer}
    if not qs:
        out.append({**row, "status": "no principal quote in folder"})
        continue
    q = qs[0]
    lines = [{"description": l.description, "qty": l.qty, "uom": l.uom, "principal_price": l.principal_price,
              "currency": l.currency} for l in q.lines]
    dr = make_trade_draft(r.inquiry_id, lines, up, exclude_job=r.inquiry_id)
    qt = sum(l.total for l in q.lines)
    ok = offer == offer and offer
    out.append({**row, "status": "drafted", "quote_file": q.file, "quote_currency": q.currency, "quote_lines": len(q.lines),
                "quote_total": round(qt, 2),
                "quote_vs_costing_pct": round(100 * (qt / sup - 1), 1) if sup and cur_c == q.currency else None,
                "draft_aed": dr.total_aed,
                "draft_vs_offer_pct": round(100 * (dr.total_aed / offer - 1), 1) if ok else None})
J = pd.DataFrame(out)
J.to_csv("data/interim/backtest_p6_quotes.csv", index=False)
print(J["status"].value_counts().to_string())
D = J[J["status"] == "drafted"]
c = D["quote_vs_costing_pct"].dropna()
o = D["draft_vs_offer_pct"].dropna()
print(f"quote total = costing's principal cost (within 2 %): {(c.abs() <= 2).sum()} of {len(c)} comparable")
print(f"draft vs offer: {len(o)} jobs, median |gap| {o.abs().median():.1f} %, within 20 %: {(o.abs() <= 20).mean():.0%}")
pd.set_option("display.width", 220)
print(D[["inquiry_id", "quote_file", "quote_currency", "quote_lines", "quote_total", "costing_principal_total",
         "quote_vs_costing_pct", "draft_aed", "offer_total", "draft_vs_offer_pct"]].to_string())
