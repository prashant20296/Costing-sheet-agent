"""Find customer RFQ mails for inquiries in a mail export (Google Takeout .mbox) and save them locally.

Customer data stays on this PC: the mbox is read locally and matches are written under --out (default
D:/Costing_sheet/mail_rfqs/<inquiry>/...). Nothing is sent anywhere and nothing is written to SharePoint.

A mail thread belongs to an inquiry when one of its messages
  1. names the inquiry number next to a reference word ("inquiry 13605", "UEM-13605", "Ref: 13605"),
     or as a bare number in the subject, within a year of the inquiry date; or
  2. carries a customer reference that also appears in the inquiry's register subject ("SQ-105-000960"); or
  3. has the same subject as the register (after RE:/FW: are removed), within 90 days of the inquiry date.
Gmail's thread id (X-GM-THRID) joins replies to the customer's first mail; without it, the subject is used.
"""
from __future__ import annotations

import csv
import email
import email.parser
import email.policy
import mailbox
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

OWN_DOMAINS = ("uniqueme.ae",)
NUM_CONTEXT = re.compile(
    r"(?:inq\w*|enq\w*|uem|ref\w*|rfq|quot\w*)[\s:#._/-]{0,12}(?:no\.?|number)?[\s:#._/-]{0,4}(1[0-4]\d{3})\b", re.I)
BARE_NUM = re.compile(r"(?<![\d/.,-])(1[0-4]\d{3})(?![\d/.,])")
PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|wg|tr|reg|ref)\s*[:.]\s*|\[[^\]]*\]\s*)+", re.I)
REF_TOKEN = re.compile(r"\b(?=[A-Z0-9./-]*\d)(?=[A-Z0-9./-]*[A-Z])[A-Z0-9]+(?:[./-][A-Z0-9]+)+\b|\b[A-Z]{1,5}\d{5,}\b", re.I)
SMALL_INLINE = 25_000      # bytes: logos and signature images are left out


def norm_subject(s: str) -> str:
    s = PREFIX.sub("", s or "")
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def ref_tokens(s: str) -> set[str]:
    out = set()
    for t in REF_TOKEN.findall(s or ""):
        t = t.upper().strip("./-")
        if len(re.sub(r"\D", "", t)) >= 4 and len(t) >= 6:
            out.add(t)
    return out


@dataclass
class Inquiry:
    inquiry_id: str
    date: datetime | None
    customer: str
    subject: str
    nsub: str = ""
    refs: set = field(default_factory=set)


def load_inquiries(path: Path) -> dict[str, Inquiry]:
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                d = datetime.strptime(r.get("date", ""), "%d/%m/%Y")
            except ValueError:
                d = None
            q = Inquiry(str(r["inquiry_id"]).strip(), d, r.get("customer", "") or "", r.get("subject", "") or "")
            q.nsub = norm_subject(q.subject)
            q.refs = ref_tokens(q.subject) - {q.inquiry_id}
            out[q.inquiry_id] = q
    return out


def _text(msg) -> str:
    parts = []
    for p in msg.walk():
        if p.get_content_maintype() == "multipart" or p.get_filename():
            continue
        if p.get_content_type() in ("text/plain", "text/html"):
            try:
                t = p.get_content()
            except Exception:
                t = (p.get_payload(decode=True) or b"").decode("utf-8", "replace")
            if p.get_content_type() == "text/html":
                t = re.sub(r"<[^>]+>", " ", t)
            parts.append(t)
    return "\n".join(parts)[:200_000]


def _date(msg) -> datetime | None:
    try:
        d = parsedate_to_datetime(msg.get("Date", ""))
        return d.replace(tzinfo=None) if d else None
    except Exception:
        return None


def _near(d: datetime | None, q: Inquiry, before: int, after: int) -> bool:
    if d is None or q.date is None:
        return True
    return q.date - timedelta(days=before) <= d <= q.date + timedelta(days=after)


def match_message(subject: str, body: str, d: datetime | None, inqs: dict[str, Inquiry]) -> dict[str, str]:
    """inquiry id -> how it matched, for one message."""
    hits = {}
    for n in NUM_CONTEXT.findall(subject + "\n" + body):
        if n in inqs and _near(d, inqs[n], 400, 400):
            hits[n] = "inquiry number"
    for n in BARE_NUM.findall(subject):
        if n in inqs and n not in hits and _near(d, inqs[n], 120, 365):
            hits[n] = "number in subject"
    toks = ref_tokens(subject + "\n" + body[:20_000])
    nsub = norm_subject(subject)
    for q in inqs.values():
        if q.inquiry_id in hits:
            continue
        if q.refs and q.refs & toks and _near(d, q, 180, 180):
            hits[q.inquiry_id] = "customer reference " + ", ".join(sorted(q.refs & toks))
        elif len(q.nsub) >= 18 and nsub and (q.nsub == nsub or (len(nsub) >= 18 and (q.nsub in nsub or nsub in q.nsub))) \
                and _near(d, q, 90, 30):
            hits[q.inquiry_id] = "same subject"
    return hits


def _safe(s: str, n: int = 60) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", s or "").strip(" ._")
    return (s[:n] or "untitled").rstrip(" ._")


def _sender(msg) -> str:
    return parseaddr(str(msg.get("From", "")))[1].lower()


def is_own(addr: str) -> bool:
    return any(addr.endswith("@" + d) or addr.endswith("." + d) for d in OWN_DOMAINS)


def save_message(msg, raw: bytes, folder: Path) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "message.eml").write_bytes(raw)
    n = 0
    for p in msg.walk():
        fn = p.get_filename()
        if not fn or p.get_content_maintype() == "multipart":
            continue
        data = p.get_payload(decode=True) or b""
        if p.get_content_maintype() == "image" and len(data) < SMALL_INLINE:
            continue
        name = _safe(str(fn), 120)
        target = folder / name
        i = 1
        while target.exists():
            target = folder / f"{target.stem}_{i}{target.suffix}"
            i += 1
        target.write_bytes(data)
        n += 1
    return n


def scan(mbox_path: Path, inquiries_csv: Path, out: Path, report: Path, progress=print) -> list[dict]:
    inqs = load_inquiries(inquiries_csv)
    box = mailbox.mbox(str(mbox_path), create=False)
    parse = email.parser.BytesParser(policy=email.policy.default)
    info = {}                     # key -> (thread, subject, date, sender)
    thread_hits: dict[str, dict[str, str]] = {}
    for i, key in enumerate(box.iterkeys(), 1):
        raw = box.get_bytes(key)
        try:
            msg = parse.parsebytes(raw)
        except Exception:
            continue
        subject = str(msg.get("Subject", "") or "")
        d = _date(msg)
        thread = str(msg.get("X-GM-THRID", "") or "") or "s:" + norm_subject(subject)
        info[key] = (thread, subject, d, _sender(msg))
        for q, how in match_message(subject, _text(msg), d, inqs).items():
            thread_hits.setdefault(thread, {}).setdefault(q, how)
        if i % 5000 == 0:
            progress(f"  {i:,} mails read, {len(thread_hits)} threads matched")
    rows = []
    for key, (thread, subject, d, sender) in info.items():
        for q, how in thread_hits.get(thread, {}).items():
            raw = box.get_bytes(key)
            msg = parse.parsebytes(raw)
            stamp = d.strftime("%Y-%m-%d_%H%M") if d else "undated"
            who = "UEM" if is_own(sender) else (sender.split("@")[-1] or "unknown")
            folder = out / q / _safe(f"{stamp}_{who}_{subject}", 90)
            n_att = save_message(msg, raw, folder)
            rows.append({"inquiry_id": q, "match": how, "thread": thread, "date": stamp, "from_domain": who,
                         "customer_mail": not is_own(sender), "subject": subject[:150], "attachments": n_att,
                         "folder": str(folder)})
    report.parent.mkdir(parents=True, exist_ok=True)
    cols = ["inquiry_id", "match", "thread", "date", "from_domain", "customer_mail", "subject", "attachments", "folder"]
    with open(report, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["inquiry_id"], r["date"])))
    found = {r["inquiry_id"] for r in rows if r["customer_mail"]}
    progress(f"{len(info):,} mails read; {len({r['inquiry_id'] for r in rows})} of {len(inqs)} inquiries have mail, "
             f"{len(found)} with a customer mail; {sum(r['attachments'] for r in rows)} attachments saved under {out}")
    return rows
