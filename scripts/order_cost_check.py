"""Estimated job cost against what was actually bought, per order.

Estimated: the job costing sheet (PCS) read into data/interim/orders/p2_orders_pcs.csv
(material, labour, outsource, margin, PO price).
Actual: our purchase orders in "06. Purchase" of the order folder.  For each PO
PDF we read the PO number and the Sub Total (before VAT); revisions of one PO
are counted once (the last one).  A PO that names more than one job is shared
and flagged, its value is counted in full for each job.

Also adds the inquiry costing (headline tab and offer) from the offer-vs-costing
analysis, so one row shows inquiry costing -> offer -> PO -> job costing -> bought.

Outputs (local only): data/interim/orders/order_cost_check.csv,
data/interim/orders/order_supplier_pos.csv
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd
import pymupdf

ROOT = Path("D:/Costing_sheet/sharepoint/Orders")
OUT = Path("data/interim/orders")
PO_NO = re.compile(r"UEM/0*(\d{3,5})/(\d{4})")
SUB = re.compile(r"sub\s*total\s*\n?\s*(?:AED|USD|EUR)?\s*([\d,]+\.?\d*)", re.I)
TOTAL = re.compile(r"total\s*price\s*\n?\s*(?:AED|USD|EUR)?\s*([\d,]+\.?\d*)", re.I)
CUR = re.compile(r"\b(USD|EUR|GBP)\b")
JOBS = re.compile(r"\b(?:UEM[-\s]?)?(1[6-9]\d{2}|2[0-4]\d{2})\b")
REV = re.compile(r"rev\.?\s*-?\s*(\d)", re.I)


def read_po(path: Path, so: str) -> dict | None:
    try:
        text = "\n".join(p.get_text() for p in pymupdf.open(path))
    except Exception:  # noqa: BLE001
        return None
    if "Purchase Order" not in text:
        return None
    m = PO_NO.search(text)
    if not m:
        return None
    sub = SUB.search(text)
    tot = TOTAL.search(text)
    value = float(sub.group(1).replace(",", "")) if sub else (
        float(tot.group(1).replace(",", "")) / 1.05 if tot else None)
    cur = CUR.search(text)
    jobs = sorted(set(JOBS.findall(path.stem)) | {so})
    rev = REV.search(path.stem)
    supplier = path.stem.split("_")[1] if path.stem.count("_") >= 2 else ""
    return {"so": so, "po_no": m.group(1), "year": m.group(2), "file": path.name, "supplier": supplier,
            "net": value, "currency": cur.group(1) if cur else "AED",
            "rev": int(rev.group(1)) if rev else 0, "jobs": " ".join(jobs), "shared": len(jobs) > 1}


def main(ids_file: str = "data/interim/orders/p2_order_ids.txt",
         pcs_file: str = "data/interim/orders/p2_orders_pcs.csv") -> None:
    ids = [s.strip() for s in Path(ids_file).read_text().split() if s.strip()]
    rows = []
    for so in ids:
        base = ROOT / so
        if not base.exists():
            continue
        for p in base.rglob("*.pdf"):
            if "06. Purchase" in str(p):
                r = read_po(p, so)
                if r:
                    rows.append(r)
    pos = pd.DataFrame(rows).sort_values(["so", "po_no", "rev"]).drop_duplicates(["so", "po_no"], keep="last")
    pos.to_csv(OUT / "order_supplier_pos.csv", index=False)
    bought = pos[pos["currency"] == "AED"].groupby("so").agg(
        pos=("po_no", "nunique"), bought=("net", "sum"), shared_pos=("shared", "sum")).reset_index()

    pcs = pd.read_csv(pcs_file, dtype={"so": str})
    pcs = pcs[pcs["file"].notna()].sort_values("total_cost").drop_duplicates("so", keep="last")
    if "inq" not in pcs.columns:                 # an all-orders PCS read: add order details from the sales order list
        so = pd.read_csv(OUT / "sales_orders_with_pkg.csv", dtype={"Title": str})
        so = so.rename(columns={"Title": "so", "Amount": "amt", "pkg": "group"})[["so", "inq", "Customer", "amt", "group"]]
        pcs = pcs.merge(so.drop_duplicates("so"), on="so", how="left")
    m = pcs.merge(bought, on="so", how="left")
    m["est_buy"] = m[["material", "outsource"]].fillna(0).sum(axis=1)
    m["bought_over_est"] = (m["bought"] / m["est_buy"]).where(m["est_buy"] > 0).round(2)
    m["margin_pct"] = ((m["po_price"] - m["total_cost"]) / m["po_price"] * 100).round(1)
    m["labour_share"] = (m["labour"] / m["total_cost"] * 100).round(0)
    m["material_share"] = (m["material"] / m["total_cost"] * 100).round(0)
    m["outsource_share"] = (m["outsource"] / m["total_cost"] * 100).round(0)

    gap = pd.concat([pd.read_csv(f) for f in sorted(Path("data/interim").glob("offer_costing_gap_pkg*.csv"))
                     if not re.search(r"_(items|classes)\.csv$", f.name)], ignore_index=True)
    gap = gap.drop_duplicates("inquiry_id")
    gap["inq"] = gap["inquiry_id"].astype(float)
    m = m.merge(gap[["inq", "offer_total", "headline_total", "explanation"]], on="inq", how="left")
    m["po_over_offer"] = (m["amt"] / m["offer_total"]).round(3)
    m["pcs_cost_over_inq_costing"] = (m["total_cost"] / m["headline_total"]).round(2)
    cols = ["so", "inq", "Customer", "group", "headline_total", "offer_total", "amt", "po_over_offer",
            "material", "labour", "outsource", "total_cost", "margin_pct", "pcs_cost_over_inq_costing",
            "material_share", "labour_share", "outsource_share", "pos", "bought", "est_buy",
            "bought_over_est", "shared_pos"]
    m[cols].sort_values("so").to_csv(OUT / "order_cost_check.csv", index=False)
    pd.set_option("display.width", 300)
    print(f"{len(pos)} supplier POs from {pos['so'].nunique()} orders "
          f"({(pos['currency'] != 'AED').sum()} not in AED, {pos['net'].isna().sum()} without total)")
    print(m[cols].sort_values("so").to_string(index=False))
    ok = m[m["total_cost"] > 0]
    print("\nmedian margin %", ok["margin_pct"].median(), " material/labour/outsource share",
          ok["material_share"].median(), ok["labour_share"].median(), ok["outsource_share"].median())
    print("median bought/estimated buy", m["bought_over_est"].median(), "n", m["bought_over_est"].notna().sum())


if __name__ == "__main__":
    main(*sys.argv[1:])
