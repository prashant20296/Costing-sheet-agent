import csv
import mailbox
from email.message import EmailMessage

from costing_agent.mbox_rfqs import match_message, norm_subject, ref_tokens, scan, load_inquiries


def _mail(subject, sender, date, body, thread, attach=None):
    m = EmailMessage()
    m["Subject"], m["From"], m["Date"], m["X-GM-THRID"] = subject, sender, date, thread
    m.set_content(body)
    if attach:
        m.add_attachment(attach[1], maintype="application", subtype="pdf", filename=attach[0])
    return m


def _setup(tmp_path):
    inq = tmp_path / "missing.csv"
    with open(inq, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["package", "inquiry_id", "year", "date", "customer", "subject"])
        w.writerow(["pkg1", "13605", "2026", "10/03/2026", "Acme", "Enclosure fabrication"])
        w.writerow(["pkg2", "13700", "2026", "01/04/2026", "Beta", "RFQ SQ-105-000960 skid"])
        w.writerow(["pkg3", "13800", "2026", "01/05/2026", "Gamma", "Fire water pump skid for Ruwais plant"])
        w.writerow(["pkg4", "13900", "2026", "01/06/2026", "Delta", "Nothing in mail"])
    box = mailbox.mbox(str(tmp_path / "all.mbox"))
    box.add(_mail("Request for quotation - shelter", "buyer@acme.com", "Mon, 09 Mar 2026 09:00:00 +0400",
                  "Please quote 15 nos.", "T1", ("GA drawing.pdf", b"%PDF-1.4 drawing" * 2000)))
    box.add(_mail("RE: Request for quotation - shelter", "est@uniqueme.ae", "Tue, 10 Mar 2026 09:00:00 +0400",
                  "Noted. Our inquiry ref: 13605", "T1"))
    box.add(_mail("Your ref SQ-105-000960", "a@beta.com", "Wed, 01 Apr 2026 09:00:00 +0400", "see attached", "T2"))
    box.add(_mail("FW: Fire water pump skid for Ruwais plant", "b@gamma.com", "Thu, 30 Apr 2026 09:00:00 +0400",
                  "pls quote", "T3"))
    box.add(_mail("Invoice 13900 payment", "c@other.com", "Thu, 30 Apr 2020 09:00:00 +0400", "old, unrelated", "T4"))
    box.add(_mail("Lunch", "d@other.com", "Thu, 30 Apr 2026 09:00:00 +0400", "phone 14562 call me", "T5"))
    box.flush()
    return inq, tmp_path / "all.mbox"


def test_subject_and_reference_helpers():
    assert norm_subject("RE: FW: [EXT] Fire water pump skid!") == "fire water pump skid"
    assert "SQ-105-000960" in ref_tokens("RFQ SQ-105-000960 skid")
    assert ref_tokens("Enclosure 2500x2500") == set()


def test_thread_joins_customer_mail_to_our_reply_and_saves_attachments(tmp_path):
    inq, mbox = _setup(tmp_path)
    rows = scan(mbox, inq, tmp_path / "out", tmp_path / "report.csv", progress=lambda *_: None)
    by = {}
    for r in rows:
        by.setdefault(r["inquiry_id"], []).append(r)
    assert set(by) == {"13605", "13700", "13800"}          # 13900: too old; 14562 not an inquiry
    cust = [r for r in by["13605"] if r["customer_mail"]]
    assert len(by["13605"]) == 2 and len(cust) == 1 and cust[0]["attachments"] == 1
    assert (tmp_path / "out" / "13605").is_dir()
    saved = list((tmp_path / "out" / "13605").rglob("GA drawing.pdf"))
    assert saved and saved[0].read_bytes().startswith(b"%PDF")
    assert by["13700"][0]["match"].startswith("customer reference")
    assert by["13800"][0]["match"] == "same subject"


def test_bare_number_in_body_is_not_enough(tmp_path):
    inq, _ = _setup(tmp_path)
    inqs = load_inquiries(inq)
    assert match_message("Hello", "call 13605 now", None, inqs) == {}
    assert match_message("Hello", "UEM-13605 offer", None, inqs) == {"13605": "inquiry number"}
