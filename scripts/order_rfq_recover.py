"""Recover RFQ files for inquiries whose inquiry folder has none, from the order folders they turned into.

For every inquiry in data/interim/no_rfq_inquiries.csv with a sales order (sales_orders_with_pkg.csv) whose
folder is downloaded (D:/Costing_sheet/sharepoint/Orders/<SO>):
  * saved e-mails (.msg) anywhere in the contract folder are unpacked: text + attachments
  * client documents in "RFQ from Client" and "Technical Queries" (drawings, data sheets, scope) are copied
Into D:/Costing_sheet/mail_rfqs/<inquiry>/order_<SO>/ - the same place the Gmail export goes - so the RFQ
reader can be pointed at it.  Our own documents (UEM costing / offer / PO acknowledgement) are left out.

Output (local only): data/interim/orders/order_rfq_recovered.csv
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from costing_agent.msg_files import unpack  # noqa: E402

ORDERS = Path("D:/Costing_sheet/sharepoint/Orders")
DEST = Path("D:/Costing_sheet/mail_rfqs")
CLIENT_DIRS = re.compile(r"rfq from client|technical quer|\b01\.\s*rfq", re.I)
OURS = re.compile(r"\bUEM[_ -]|costing|proposal|techno commercial|\bPCS\b|\bOAF\b|\bKOM\b|invoice|delivery note", re.I)
DOC = re.compile(r"\.(pdf|dwg|dxf|xlsx?|docx?|zip|step|stp|png|jpe?g|tif{1,2})$", re.I)
DRAWING = re.compile(r"\b(gad|ga|sfd|p\s*&\s*id|pid|isometric|iso|drawing|drg|dwg|layout|detail|fd)\b|\.dwg$|\.dxf$",
                     re.I)
DATE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")


def main() -> None:
    no_rfq = pd.read_csv("data/interim/no_rfq_inquiries.csv")
    so = pd.read_csv("data/interim/orders/sales_orders_with_pkg.csv")
    m = no_rfq.merge(so[["Title", "inq", "Order Date"]].rename(columns={"Order Date": "order_date"}),
                    left_on="inquiry_id", right_on="inq")
    m["inq_date"] = pd.to_datetime(m["date"], dayfirst=True, errors="coerce")
    rows = []
    for r in m.itertuples():
        base = ORDERS / str(r.Title)
        if not base.exists():
            rows.append({"package": r.package, "inquiry_id": r.inquiry_id, "so": r.Title, "status": "order folder not downloaded"})
            continue
        out = DEST / str(r.inquiry_id) / f"order_{r.Title}"
        files, mails, subjects, later = [], 0, [], 0
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            rel = str(p.relative_to(base))
            if p.suffix.lower() == ".msg" and not re.search(r"0[2-9]\.\s*(project|quality|engineering|purchase|"
                                                             r"logistics|accounts)", rel, re.I):
                try:
                    u = unpack(p, out / ("mail_" + p.stem[:60].strip()))
                except Exception as exc:  # noqa: BLE001
                    print("cannot read", p, exc, file=sys.stderr)
                    continue
                mails += 1
                subjects.append(str(u["subject"])[:90])
                files += [f for f in u["files"] if f.name != "message.txt"]
                d = DATE.search(u["date"] or "")
                # an e-mail well after the inquiry is a PO / TQ mail: its drawings may be later revisions
                if d and pd.notna(r.inq_date) and \
                        pd.Timestamp(f"{d.group(1)}-{d.group(2)}-{d.group(3)}") > r.inq_date + pd.Timedelta(days=45):
                    later += 1
            elif CLIENT_DIRS.search(rel) and DOC.search(p.name) and not OURS.search(p.name):
                q = out / "client_docs" / p.name
                q.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, q)
                files.append(q)
        # e-mail pictures (signatures, screenshots) are not RFQ documents
        docs = [f for f in files if not OURS.search(f.name) and not re.search(r"\.(png|jpe?g|gif|bmp)$", f.name, re.I)]
        rows.append({"package": r.package, "inquiry_id": r.inquiry_id, "so": r.Title, "order_date": str(r.order_date)[:10],
                     "status": "found" if docs else "nothing usable",
                     "mails": mails, "mails_after_inquiry": later, "files": len(docs),
                     "drawings": sum(bool(DRAWING.search(f.name)) for f in docs),
                     "pdf": sum(f.suffix.lower() == ".pdf" for f in docs),
                     "excel": sum(f.suffix.lower() in (".xls", ".xlsx") for f in docs),
                     "subjects": " | ".join(subjects)[:300], "folder": str(out) if docs else ""})
    res = pd.DataFrame(rows)
    res.to_csv("data/interim/orders/order_rfq_recovered.csv", index=False)
    pd.set_option("display.width", 250)
    print(res.drop(columns=["subjects", "folder"], errors="ignore").to_string(index=False))
    f = res[res["status"] == "found"]
    print(f"\n{f['inquiry_id'].nunique()} of {res['inquiry_id'].nunique()} inquiries without an RFQ now have client "
          f"files from their order folder ({int(f['drawings'].sum())} drawings)")


if __name__ == "__main__":
    main()
