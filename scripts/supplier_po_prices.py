"""Purchase price list from our own supplier purchase orders (order folders, 06. Purchase).

usage: python scripts/supplier_po_prices.py [ORDERS_ROOT=D:/Costing_sheet/sharepoint/Orders]
Writes data/interim/supplier_po_lines.csv (one row per PO line) and outputs/purchase_price_list.xlsx.

Our POs are text PDFs from two templates. Both list per line: item no, description (one or more text lines),
the job (SO) number, unit, quantity, unit price (AED, or the PO currency), [VAT], total. The text comes one cell
per line, so each line item is read as: item no -> description lines until the job number -> unit -> numbers.
Prices are what we paid: material, bought-out items and subcontract services (blasting / painting, NDT, ...).
"""
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.item_rates import kind_of, material_family, rating, schedule, size_in  # noqa: E402

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else "D:/Costing_sheet/sharepoint/Orders")
NUM = re.compile(r"^-?[\d,]+(?:\.\d+)?$")
HEADER_END = re.compile(r"^total\s*price", re.I)
STOP = re.compile(r"^(total|net po value|sub ?total|terms|note|vat 5%$|amount in words|page \d)", re.I)
UOM = re.compile(r"(?i)no'?s\.?|nos\.?|no\.|pcs?\.?|pieces?|each|ea|mtrs?\.?|m|meters?|metres?|rm|lm|kgs?\.?|sets?|lots?|"
                 r"ltrs?|litres?|lengths?|rolls?|box(es)?|pkts?|packets?|sqm|m2|pairs?|drums?|cans?|tins?|bags?|ls|job|trip|days?|hrs?")
JOB = re.compile(r"(?:UEM[-\s]*)?\d{4}(?:\s*[,&/]?\s*(?:UEM[-\s]*)?\d{4})*")
NAME = re.compile(r"^(?:PO[\s_-]*)?(\d{3,5})(?:\s*Rev\s*\d+)?[\s_-]+(.*?)[\s_-]+(?:UEM[\s_-]*)?\d{4}", re.I)


def num(s):
    s = s.replace("AED", "").replace("USD", "").strip()
    return float(s.replace(",", "")) if NUM.match(s) else None


def parse_po(text: str, job: str):
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    start = next((i for i, x in enumerate(lines) if HEADER_END.match(x)), None)
    if start is None:
        return []
    cur = "USD" if re.search(r"\bUSD\b", text) and not re.search(r"Unit Rate AED|AED\s*$", text, re.M) else "AED"
    out, i = [], start + 1
    while i < len(lines):
        if STOP.match(lines[i]):
            break
        if not re.fullmatch(r"\d{1,3}", lines[i]):
            i += 1
            continue
        item = int(lines[i])
        # description lines until the unit; a job-number line in between (template 1) is skipped
        j, desc = i + 1, []
        while j < len(lines) and not UOM.fullmatch(lines[j]) and len(desc) < 10:
            if not JOB.fullmatch(lines[j]):
                desc.append(lines[j])
            j += 1
        if j >= len(lines) or len(desc) >= 10 or not desc:
            i += 1
            continue
        uom = lines[j]
        nums = []
        k = j + 1
        while k < len(lines) and len(nums) < 4:
            v = num(lines[k])
            if v is not None:
                nums.append(v)
            elif lines[k] not in ("AED", "USD"):
                break
            k += 1
        if len(nums) >= 2:
            qty, unit = nums[0], nums[1]
            total = nums[-1] if len(nums) >= 3 else qty * unit
            if len(nums) >= 3 and not any(abs(qty * unit - t) <= max(1.0, 0.02 * t) for t in nums[2:]):
                i = k                         # numbers do not add up: not a line we can trust
                continue
            total = qty * unit
            text_d = re.sub(r"^(?:[\d,]+(?:\.\d+)?\s+)+", "", " ".join(desc))   # previous line's figures leak in
            out.append({"item": item, "description": text_d[:200], "uom": uom[:10], "qty": qty,
                        "unit_price": unit, "total": round(total, 2), "currency": cur})
        i = k
    return out


def main():
    import pymupdf
    rows = []
    files = [f for f in ROOT.glob("*/**/*.pdf") if re.search(r"0?6\.\s*purchase", str(f), re.I)]
    for f in files:
        so = f.relative_to(ROOT).parts[0]
        try:
            with pymupdf.open(f) as d:
                text = "\n".join(p.get_text() for p in d)
        except Exception:
            continue
        if "Purchase Order" not in text and "PO -" not in text and "P.O." not in text:
            continue                                  # mill certificates, supplier invoices, drawings
        m = NAME.match(f.stem)
        date = re.search(r"\b(\d{1,2}[/-]\d{1,2}[/-]20\d{2})\b", text)
        for r in parse_po(text, so):
            d = r["description"]
            rows.append({"so": so, "po_file": f.name, "po_no": m.group(1) if m else None,
                         "supplier": (m.group(2).strip() if m else None), "date": date.group(1) if date else None, **r,
                         "kind": kind_of(d), "size_in": size_in(d), "schedule": schedule(d), "rating": rating(d),
                         "material": material_family(d)})
    df = pd.DataFrame(rows)
    df.to_csv("data/interim/supplier_po_lines.csv", index=False)
    out = Path("outputs/purchase_price_list.xlsx")
    if len(df):
        key = ["kind", "material", "size_in", "schedule", "rating", "uom"]
        s = (df[df.currency == "AED"].fillna({"size_in": -1, "schedule": "", "rating": ""})
             .groupby(key, dropna=False)
             .agg(prices=("unit_price", "size"), median_aed=("unit_price", "median"), min_aed=("unit_price", "min"),
                  max_aed=("unit_price", "max"), orders=("so", lambda x: ", ".join(sorted(set(x))[:6])),
                  example=("description", "last")).reset_index())
        s["size_in"] = s["size_in"].replace(-1, None)
        with pd.ExcelWriter(out, engine="openpyxl") as xw:
            s.to_excel(xw, sheet_name="Summary", index=False)
            df.to_excel(xw, sheet_name="PO lines", index=False)
    print(f"{len(files)} PDFs in purchase folders; {df.po_file.nunique() if len(df) else 0} POs read, "
          f"{len(df)} lines, {df.so.nunique() if len(df) else 0} orders")
    if len(df):
        print(df.groupby("kind").agg(lines=("so", "size"), aed=("total", "sum")).sort_values("aed", ascending=False).round(0).to_string())


if __name__ == "__main__":
    main()
