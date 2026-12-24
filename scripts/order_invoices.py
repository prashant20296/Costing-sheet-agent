"""Read client invoices from the downloaded order folders (08. Accounts).

For every PDF that looks like an invoice (not a delivery note or packing list)
take: document type (tax / proforma / shipping invoice), invoice number,
date, PO number, the line items, and the amount payable including VAT.
One row per invoice number (signed copies and revisions are folded together,
the last revision wins).  Then compare the invoiced total of each order with
its PO value in the sales order list.

Outputs (local only, customer data):
  data/interim/orders/order_invoices.csv        one row per invoice
  data/interim/orders/order_invoice_vs_po.csv   one row per order
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd
import pymupdf

ROOT = Path("D:/Costing_sheet/sharepoint/Orders")
OUT = Path("data/interim/orders")
SKIP = re.compile(r"(\bDN\b|delivery|packing|\bPL\b|\bDO\b|duty|sign(ed)? dn)", re.I)
INV_NO = re.compile(r"\bUEM[-_ ]?(\d{4})[-_ ]?(\w{1,4})?\b")
DATE = re.compile(r"\b(\d{1,2}-[A-Za-z]{3}-\d{2,4})\b")
NUM = re.compile(r"^-?\d{1,3}(?:,\d{3})*(?:\.\d+)?$|^-?\d+(?:\.\d+)?$")
PO = re.compile(r"\b(PO[-\w]*\d{4,}[-\w]*|\d{6,})\b")
ADV = re.compile(r"(\d{1,3})\s*%\s*(advance|against)", re.I)


def num(s: str) -> float | None:
    s = s.replace("AED", "").strip()
    return float(s.replace(",", "")) if NUM.match(s) else None


def doc_type(text: str) -> str:
    up = text.upper()
    for k in ("PROFORMA INVOICE", "SHIPPING INVOICE", "COMMERCIAL INVOICE", "TAX INVOICE"):
        if k in up:
            return k.split()[0].lower()
    return "invoice" if "INVOICE" in up else ""


def payable(lines: list[str]) -> float | None:
    """The amount payable: the first number after the bank block, else the
    number after 'TOTAL AMOUNT' / 'Total payable amount including VAT'."""
    for i, ln in enumerate(lines):
        if ln.upper().startswith("BANK ADRESS") or ln.upper().startswith("BANK ADDRESS"):
            for nxt in lines[i + 1:i + 6]:
                v = num(nxt)
                if v is not None and v > 0:
                    return v
    for i, ln in enumerate(lines):
        if re.search(r"total (amount|payable)", ln, re.I):
            for nxt in lines[i + 1:i + 4]:
                v = num(nxt)
                if v is not None and v > 0:
                    return v
    return None


def read_items(lines: list[str]) -> tuple[float, float]:
    """Sum of line totals and VAT: rows of qty, rate, total, vat where
    total == qty*rate and vat == 5 % of total."""
    vals = [num(x) for x in lines]
    net = vat = 0.0
    for i in range(len(vals) - 3):
        q, r, t, v = vals[i:i + 4]
        if None in (q, r, t, v) or t <= 0:
            continue
        if abs(q * r - t) <= max(1, 0.002 * t) and abs(v - 0.05 * t) <= max(1, 0.002 * t):
            net += t
            vat += v
    return net, vat


def parse(path: Path, so: str) -> dict | None:
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # noqa: BLE001
        print("skip", path, exc, file=sys.stderr)
        return None
    text = "\n".join(p.get_text() for p in doc)
    if not text.strip():
        return {"so": so, "file": path.name, "type": "scan", "revision": False,
                "signed": "sign" in path.stem.lower(), "path": str(path)}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    kind = doc_type(text)
    if not kind:
        return None
    no = None
    for m in INV_NO.finditer(text):
        if m.group(1) == so or no is None:
            no = f"UEM-{m.group(1)}-{m.group(2) or ''}".rstrip("-")
            if m.group(1) == so:
                break
    dates = DATE.findall(text)
    net, vat = read_items(lines)
    adv = ADV.search(text)
    return {
        "so": so, "file": path.name, "type": kind, "inv_no": no,
        "date": dates[0] if dates else None,
        "po_date": dates[1] if len(dates) > 1 else None,
        "payable": payable(lines), "items_net": round(net, 2), "items_vat": round(vat, 2),
        "advance_pct": int(adv.group(1)) if adv else None,
        "revision": bool(re.search(r"\bR(ev)?\s?\d\b|_R\d", path.stem, re.I)),
        "signed": "sign" in path.stem.lower(),
        "path": str(path),
    }


def main(ids_file: str = "data/interim/orders/p2_order_ids.txt") -> None:
    ids = [s.strip() for s in Path(ids_file).read_text().split() if s.strip()]
    rows = []
    for so in ids:
        base = ROOT / so
        if not base.exists():
            continue
        for p in base.rglob("*.pdf"):
            if "08. Accounts" not in str(p) or SKIP.search(p.stem):
                continue
            r = parse(p, so)
            if r:
                rows.append(r)
    inv = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    # one per invoice number: prefer unsigned (text) copy, last revision
    inv["rank"] = inv["revision"].astype(int) * 2 + (~inv["signed"]).astype(int)
    inv = inv.sort_values(["so", "inv_no", "rank"])
    keep = inv[inv["type"] != "scan"].drop_duplicates(["so", "inv_no", "type"], keep="last")
    keep = pd.concat([keep, inv[inv["type"] == "scan"]])
    keep.drop(columns="rank").to_csv(OUT / "order_invoices.csv", index=False)

    so_list = pd.read_csv(OUT / "sales_orders_with_pkg.csv")
    so_list["so"] = so_list["Title"].astype(str)
    # count tax invoices; shipping / commercial copies are customs papers and are
    # counted only for an order that has no tax invoice
    bill = keep[keep["type"].isin(["tax", "invoice", "shipping", "commercial"])].copy()
    has_tax = set(bill.loc[bill["type"].isin(["tax", "invoice"]), "so"])
    bill = bill[bill["type"].isin(["tax", "invoice"]) | ~bill["so"].isin(has_tax)]
    bill["net"] = (bill["payable"] / 1.05).where(bill["payable"].notna(), bill["items_net"])
    bill = bill.drop_duplicates(["so", "payable", "date"])
    agg = bill.groupby("so").agg(invoices=("file", "count"), invoiced_net=("net", "sum"),
                                 first=("date", "first")).reset_index()
    prof = keep[keep["type"] == "proforma"].groupby("so").agg(proformas=("inv_no", "nunique"),
                                                              advance_pct=("advance_pct", "max")).reset_index()
    m = so_list.merge(agg, on="so", how="right").merge(prof, on="so", how="left")
    m["inv_over_po"] = (m["invoiced_net"] / m["Amount"]).round(3)
    m["check"] = ~m["inv_over_po"].between(0.97, 1.03)
    m["invoiced_net"] = m["invoiced_net"].round(0)
    cols = ["so", "inq", "Customer", "Order Date", "Amount", "Variation", "invoices", "invoiced_net",
            "inv_over_po", "check", "proformas", "advance_pct", "first"]
    m[cols].sort_values("so").to_csv(OUT / "order_invoice_vs_po.csv", index=False)
    print(f"{len(keep)} invoices from {keep['so'].nunique()} orders; "
          f"{(keep['type'] == 'scan').sum()} scanned")
    print(m[cols].to_string(index=False))


if __name__ == "__main__":
    main(*sys.argv[1:])
