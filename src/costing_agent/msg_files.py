"""Outlook .msg files (saved e-mails in SharePoint folders): the text and the attachments, on disk.

Estimators and project engineers save the client's enquiry e-mail into the inquiry or order folder; its
attachments (drawings, data sheets, scope) are the RFQ.  unpack() writes message.txt and every attachment
next to it, embedded e-mails (a forwarded RFQ) recursively.  Small images (signatures, logos) are skipped.
Needs the optional package extract-msg.
"""
from __future__ import annotations

import re
from pathlib import Path

SKIP_IMAGE_BYTES = 25_000
IMAGE = re.compile(r"\.(png|jpe?g|gif|bmp)$", re.I)
UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str, limit: int = 120) -> str:
    name = UNSAFE.sub("_", name).strip(" .") or "attachment"
    stem, dot, ext = name.rpartition(".")
    return (stem[: limit - len(ext) - 1] + dot + ext) if dot and len(name) > limit else name[:limit]


def unpack(msg_path: str | Path, out_dir: str | Path, depth: int = 0) -> dict:
    """-> {'subject', 'sender', 'date', 'files': [paths written], 'skipped': n}."""
    import extract_msg
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    msg = extract_msg.openMsg(str(msg_path))
    files, skipped = [], 0
    try:
        body = msg.body or ""
        head = f"Subject: {msg.subject}\nFrom: {msg.sender}\nDate: {msg.date}\nTo: {msg.to}\n\n"
        (out / "message.txt").write_text(head + body, encoding="utf-8", errors="replace")
        files.append(out / "message.txt")
        for att in msg.attachments:
            data = getattr(att, "data", None)
            name = safe_name(att.getFilename() if hasattr(att, "getFilename") else (att.longFilename or "attachment"))
            if hasattr(data, "attachments") and depth < 3:          # embedded e-mail
                sub = unpack_embedded(data, out / safe_name(Path(name).stem or "embedded"), depth + 1)
                files += sub["files"]
                skipped += sub["skipped"]
                continue
            if not isinstance(data, (bytes, bytearray)):
                skipped += 1
                continue
            if IMAGE.search(name) and len(data) < SKIP_IMAGE_BYTES:
                skipped += 1
                continue
            p = out / name
            p.write_bytes(bytes(data))
            files.append(p)
        return {"subject": msg.subject, "sender": msg.sender, "date": str(msg.date), "files": files,
                "skipped": skipped}
    finally:
        msg.close()


def unpack_embedded(msg, out: Path, depth: int) -> dict:
    """An e-mail attached to an e-mail: same as unpack, from the open message object."""
    out.mkdir(parents=True, exist_ok=True)
    files, skipped = [], 0
    (out / "message.txt").write_text(f"Subject: {msg.subject}\nFrom: {msg.sender}\nDate: {msg.date}\n\n"
                                     + (msg.body or ""), encoding="utf-8", errors="replace")
    files.append(out / "message.txt")
    for att in msg.attachments:
        data = getattr(att, "data", None)
        name = safe_name(att.getFilename() if hasattr(att, "getFilename") else "attachment")
        if hasattr(data, "attachments") and depth < 3:
            sub = unpack_embedded(data, out / safe_name(Path(name).stem or "embedded"), depth + 1)
            files += sub["files"]
            skipped += sub["skipped"]
        elif isinstance(data, (bytes, bytearray)) and not (IMAGE.search(name) and len(data) < SKIP_IMAGE_BYTES):
            (out / name).write_bytes(bytes(data))
            files.append(out / name)
        else:
            skipped += 1
    return {"files": files, "skipped": skipped}
