"""Every readable customer file of an RFQ folder, whatever it is packed in.

    .pdf .xlsx .xlsm .docx   as they are
    .xls .doc                converted with LibreOffice
    .msg .eml                the mail text as a .txt, and its attachments
    .zip .rar .7z            unpacked (7-Zip for all but .zip)

Copies are kept in data/interim/converted/<sha256 of the original>, so each file is converted once.
UEM's own files are left out by name, by folder AND by content: estimation sheets and our quotations are often
filed in the customer's folder (12521's .xls holds our estimate and the price we offered), and reading them as the
RFQ would copy our own answer.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import zipfile
from email import policy
from email.parser import BytesParser
from pathlib import Path

CONVERTED = Path("data/interim/converted")
DIRECT = {".pdf", ".xlsx", ".xlsm", ".docx"}
OFFICE = {".xls": ".xlsx", ".doc": ".docx"}
MAIL = {".msg", ".eml"}
ARCHIVE = {".zip", ".rar", ".7z"}
MAX_FILES, MAX_BYTES = 300, 500 * 1024 * 1024       # per archive: a bomb or a data dump is not an RFQ

# our estimation sheet / price build-up: two of these on a workbook's first rows
OUR_SHEET = [re.compile(p, re.I) for p in (
    r"estimation\s*sheet|costing\s*sheet", r"enq\.?\s*due\s*date", r"estimated\s*date", r"material\s*cost",
    r"man\s*-?\s*hours?\b", r"profit|overheads?", r"consumables?", r"water\s*jet|she[ar]+ing|bending", r"selling\s*price")]


def _seven_zip() -> str | None:
    found = shutil.which("7z")
    p = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe"
    return found or (str(p) if p.is_file() else None)


def _dir_for(p: Path) -> Path:
    return CONVERTED / hashlib.sha256(p.read_bytes()).hexdigest()[:24]


def _unpack_7z(p: Path, out: Path) -> None:
    exe = _seven_zip()
    if not exe:
        raise RuntimeError(f"7-Zip is needed to read {p.suffix} files")
    listed = subprocess.run([exe, "l", "-ba", "-slt", "-sccUTF-8", str(p)], capture_output=True, timeout=60,
                            stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    sizes = [int(x) for x in re.findall(r"^Size = (\d+)", listed, re.M)]
    if p.suffix.lower() != ".msg" and (len(sizes) > MAX_FILES or sum(sizes) > MAX_BYTES):
        raise RuntimeError(f"archive too large ({len(sizes)} files, {sum(sizes) / 1e6:.0f} MB)")
    subprocess.run([exe, "x", "-y", "-p", f"-o{out}", str(p)], capture_output=True, timeout=180,
                   stdin=subprocess.DEVNULL)


def _unpack_zip(p: Path, out: Path) -> None:
    with zipfile.ZipFile(p) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_BYTES:
            raise RuntimeError(f"archive too large ({len(infos)} files)")
        for k, i in enumerate(infos):
            name = Path(i.filename.replace("\\", "/")).name
            if Path(name).suffix.lower() in DIRECT | set(OFFICE) | MAIL | ARCHIVE:
                (out / f"{k:03d}").mkdir(parents=True, exist_ok=True)       # short path; same names stay apart
                (out / f"{k:03d}" / name[-90:]).write_bytes(z.read(i))


def _prop(folder: Path, tag: str) -> str | None:
    """A text property of an Outlook .msg unpacked by 7-Zip (001F = UTF-16, 001E = 8-bit)."""
    for suffix, enc in (("001F", "utf-16-le"), ("001E", "cp1252")):
        f = folder / f"__substg1.0_{tag}{suffix}"
        if f.is_file():
            return f.read_bytes().decode(enc, "replace").strip("\x00").strip()
    return None


def _strip_html(h: str) -> str:
    import html
    h = re.sub(r"(?is)<(style|script|head).*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", h)
    h = re.sub(r"(?i)</t[dh]>", " | ", h)                         # keep an item table's columns apart
    return html.unescape(re.sub(r"<[^>]+>", " ", h))


def _safe(name: str | None, k: int) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or f"attachment{k}")[-90:]


def _unpack_msg(p: Path, out: Path) -> None:
    raw = out / "_raw"
    _unpack_7z(p, raw)
    body = _prop(raw, "1000")
    if not body:
        f = raw / "__substg1.0_10130102"
        body = _strip_html(f.read_bytes().decode("utf-8", "replace")) if f.is_file() else (
            _strip_html(_prop(raw, "1013") or ""))
    (out / "mail.txt").write_text(f"Subject: {_prop(raw, '0037') or ''}\n{body}", encoding="utf-8")
    for k, a in enumerate(sorted(raw.glob("__attach_version1.0_*"))):
        data = a / "__substg1.0_37010102"
        if data.is_file():
            (out / f"{k:03d}").mkdir(exist_ok=True)
            shutil.copyfile(data, out / f"{k:03d}" / _safe(_prop(a, "3707") or _prop(a, "3704"), k))
    shutil.rmtree(raw, ignore_errors=True)


def _unpack_eml(p: Path, out: Path) -> None:
    m = BytesParser(policy=policy.default).parsebytes(p.read_bytes())
    b = m.get_body(preferencelist=("plain", "html"))
    text = b.get_content() if b else ""
    if b is not None and b.get_content_type() == "text/html":
        text = _strip_html(text)
    (out / "mail.txt").write_text(f"Subject: {m['subject'] or ''}\n{text}", encoding="utf-8")
    for k, a in enumerate(m.iter_attachments()):
        data = a.get_payload(decode=True)
        if data:
            (out / f"{k:03d}").mkdir(exist_ok=True)
            (out / f"{k:03d}" / _safe(a.get_filename(), k)).write_bytes(data)


def expand(p: Path) -> list[Path]:
    """The readable files inside / behind one file. Raises RuntimeError when it cannot be opened."""
    ext = p.suffix.lower()
    if ext in DIRECT:
        return [p]
    out = _dir_for(p)
    done = out / "_done"
    if not done.is_file():
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        if ext in OFFICE:
            from .offer_reader import soffice_convert
            filt = "Calc MS Excel 2007 XML" if ext == ".xls" else "MS Word 2007 XML"
            tmp = soffice_convert(p, ext, OFFICE[ext], filt)
            shutil.move(tmp, out / f"file{OFFICE[ext]}")
            shutil.rmtree(tmp.parent, ignore_errors=True)
        elif ext == ".msg":
            _unpack_msg(p, out)
        elif ext == ".eml":
            _unpack_eml(p, out)
        elif ext == ".zip":
            _unpack_zip(p, out)
        else:
            _unpack_7z(p, out)
        done.write_text("ok", encoding="utf-8")
    return sorted(f for f in out.rglob("*") if f.is_file() and f.name != "_done")


def is_our_sheet(p: Path) -> bool:
    """Our estimation sheet or quotation, whatever it is called (12521_Tyco - Windsock Illuminated.xls)."""
    if p.suffix.lower() not in (".xlsx", ".xlsm"):
        return False
    import openpyxl
    try:
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    except Exception:
        return False
    try:
        for ws in wb.worksheets[:6]:
            words = " ".join(str(v) for row in ws.iter_rows(max_row=60, values_only=True) for v in row
                             if isinstance(v, str))
            if sum(bool(r.search(words)) for r in OUR_SHEET) >= 3:
                return True
    finally:
        wb.close()
    return False


def rfq_files(folder: Path, problems: list | None = None) -> list[tuple[Path, str]]:
    """(readable file, label for the report) for every customer file; .txt = the text of an e-mail."""
    from .rfq_bom import is_uem_file
    from .rfq_draft import OUR_FOLDERS
    folder = Path(folder)
    out, seen = [], set()

    def ours(rel: str) -> bool:
        return is_uem_file(rel) or bool(OUR_FOLDERS.search(str(Path(rel).parent)))

    def add(p: Path, label: str, depth: int) -> None:
        ext = p.suffix.lower()
        if p.name.startswith("~$"):
            return
        if ext == ".txt" and depth:                     # only our own mail.txt; loose .txt files are not RFQs
            out.append((p, label))
            return
        if ext not in DIRECT | set(OFFICE) | MAIL | ARCHIVE or depth > 3:
            return
        if ext in DIRECT:
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            if h in seen:                               # the same attachment, mailed and saved
                return
            seen.add(h)
            if not is_our_sheet(p):
                out.append((p, label))
            return
        try:
            inside = expand(p)
        except Exception as e:                          # damaged, password, no converter: report, go on
            if problems is not None:
                problems.append(f"{label}: not read ({e or type(e).__name__})")
            return
        for f in inside:
            name = "" if ext in OFFICE else f" > {f.name}"
            if ext in OFFICE or not ours(f.name):
                add(f, label + name, depth + 1)

    for p in sorted(folder.rglob("*")):
        if p.is_file() and not ours(str(p.relative_to(folder))):
            add(p, str(p.relative_to(folder)), 0)
    return out
