"""One "Make AI draft" request in the cloud: SharePoint inquiry folder -> draft-rfq -> files in <folder>/AI Draft.

The Power Automate button puts a message on the Storage queue `drafts`:
    {"path": "Inquiries/14085", "package": 8, "customer": "...", "sets": "4-Module=100 5-Module=100",
     "requested_by": "name@uniqueme.ae"}
Only `path` is required. The Azure Function (function_app/) calls handle() with it.

Safety: the job only reads below the BOOKING library's Inquiries folder and only writes inside
`<inquiry folder>/AI Draft/`; customer files are never changed or deleted. Errors never raise out of
handle() (a retried message would only fail again); they are written to the folder's README.txt instead.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import time
import traceback
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

INQUIRY_ROOT = "Inquiries"
DRAFT_FOLDER = "AI Draft"
MAX_MB = 50
KEEP_CACHES = ("azure_di", "foundry", "rfq_text")     # kept between runs on a warm instance


class BadMessage(ValueError):
    pass


def parse_message(text: str) -> dict:
    try:
        m = json.loads(text)
    except json.JSONDecodeError:
        m = {"path": text.strip()}             # a bare path is accepted too
    if not isinstance(m, dict):
        raise BadMessage("message is not a JSON object")
    path = str(m.get("path") or "").replace("\\", "/").strip().strip("/")
    path = re.sub(r"^(Shared Documents|Documents)/", "", path)
    parts = PurePosixPath(path).parts
    if len(parts) != 2 or parts[0] != INQUIRY_ROOT or ".." in parts or not re.match(r"\d{5}\b", parts[1]):
        raise BadMessage(f"not an inquiry folder: {path!r} (expected {INQUIRY_ROOT}/<5-digit inquiry>)")
    out = {"path": path, "inquiry": parts[1][:5]}
    if m.get("package") not in (None, "", 0, "0"):
        try:
            out["package"] = int(m["package"])
        except (TypeError, ValueError):
            raise BadMessage(f"package must be a number 1-11, not {m['package']!r}") from None
        if not 1 <= out["package"] <= 11:
            raise BadMessage(f"package must be 1-11, not {out['package']}")
    for k in ("customer", "sets", "requested_by"):
        if m.get(k):
            out[k] = str(m[k]).strip()[:200]
    return out


def edited_by_person(item: dict) -> bool:
    by = item.get("lastModifiedBy") or {}
    return bool(by.get("user")) and not by.get("application")


def fetch_folder(graph, drive_id: str, path: str, dest: Path, inquiry: str) -> tuple[int, Path | None, list[str]]:
    """Download the inquiry folder (not AI Draft) into dest. Returns (files, corrected take-off or None, skipped)."""
    from .sharepoint import SKIP_EXT
    n, takeoff, skipped = 0, None, []
    for rel, it in graph.walk(drive_id, path, max_depth=6):
        sub = PurePosixPath(rel).relative_to(path).parts if rel.startswith(path + "/") else PurePosixPath(rel).parts
        if not sub:
            continue
        if sub[0] == DRAFT_FOLDER:
            if len(sub) == 2 and sub[1].lower() == f"{inquiry}_takeoff.xlsx" and edited_by_person(it):
                takeoff = dest.parent / f"{inquiry}_takeoff_corrected.xlsx"
                graph.download(drive_id, it, takeoff)
            continue
        if "folder" in it:
            continue
        name = sub[-1]
        if PurePosixPath(name).suffix.lower() in SKIP_EXT:
            skipped.append(f"{rel} (file type not read)")
            continue
        if (it.get("size") or 0) > MAX_MB * 1e6:
            skipped.append(f"{rel} (over {MAX_MB} MB)")
            continue
        graph.download(drive_id, it, dest.joinpath(*sub))
        n += 1
    return n, takeoff, skipped


def upload(graph, drive_id: str, path: str, data: bytes, tries: int = 4, sleep=time.sleep) -> str:
    """Write one file into SharePoint (replaces a file of the same name). A file open in Excel (423) gets a
    time-stamped name instead. Returns the name used."""
    from .sharepoint import GRAPH
    p = PurePosixPath(path)
    for attempt in range(tries):
        url = f"{GRAPH}/drives/{drive_id}/root:/{quote(str(p))}:/content"
        r = graph._s.put(url, data=data, headers={**graph._headers(), "Content-Type": "application/octet-stream"},
                         timeout=(15, 120))
        if r.status_code in (200, 201):
            return p.name
        if r.status_code == 423 and "_" not in p.stem[-5:]:
            p = p.with_name(f"{p.stem}_{datetime.now(timezone.utc):%H%M}{p.suffix}")
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
            sleep(min(2 ** attempt * 5, 60))
            continue
        raise RuntimeError(f"upload {p.name} -> {r.status_code}: {r.text[:200]}")
    raise RuntimeError(f"upload {p.name}: gave up")


def summary_line(inquiry: str, log: str, ok: bool) -> str:
    m = re.search(r"draft total (?:AED )?([\d,]+)", log)
    if ok and m:
        line = next(x for x in log.splitlines() if m.group(0) in x)
        parts = [f"AED {m.group(1)}"]
        k = re.search(r"([\d,]+) kg", line)
        if k:
            parts.insert(0, f"{k.group(1)} kg")
        c = re.search(r"(\d+) (?:points to check|flags)", line)
        if c:
            parts.append(f"{c.group(1)} points to check")
        return f"AI draft for {inquiry} ready: " + ", ".join(parts)
    if ok and "takeoff" in log.lower():
        return f"AI take-off sheet for {inquiry} ready: no complete parts list in the RFQ, past jobs listed"
    last = next((x.strip() for x in reversed(log.splitlines()) if x.strip()), "no output")
    return f"AI draft for {inquiry} not made: {last[:200]}"


def _month_spend() -> float:
    from .azure_di import spent_this_month
    from .shared_ledger import LEDGERS
    return sum(spent_this_month(p) for p in LEDGERS)


def run_job(msg: dict, graph, drive_id: str, lib: Path, work: Path, draft=None) -> dict:
    """Steps 1-3 of the design. `lib` holds data/interim (price library); `draft` is cli.main (tests pass a fake)."""
    from .shared_ledger import shared_ledgers
    if draft is None:
        from .cli import main as draft
    inq, path = msg["inquiry"], msg["path"]
    t0 = time.monotonic()
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    inbox = work / "in" / inq
    inbox.mkdir(parents=True)
    n, takeoff, skipped = fetch_folder(graph, drive_id, path, inbox, inq)
    out = lib / "outputs"
    started = time.time() - 2                     # files this run writes (nothing else is deleted or sent)
    argv = ["draft-rfq", str(inbox), "--azure", "--ai", "--out", "outputs/drafts"]
    if msg.get("package"):
        argv += ["--package", str(msg["package"])]
    if msg.get("customer"):
        argv += ["--customer", msg["customer"]]
    if msg.get("sets"):
        argv += ["--sets", *msg["sets"].split()]
    if takeoff:
        argv += ["--takeoff", str(takeoff)]
    buf, ok = io.StringIO(), False
    cwd = os.getcwd()
    os.chdir(lib)
    try:
        with shared_ledgers():
            os.environ["COSTING_LEDGER_HELD"] = "1"
            before = _month_spend()
            try:
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    if n == 0:
                        print("no customer files in the folder: save the customer's mail and attachments first")
                    else:
                        draft(argv)
                        ok = True
            except SystemExit as e:
                buf.write(f"\n{e}\n")
            except Exception:
                buf.write("\n" + traceback.format_exc(limit=6))
            finally:
                os.environ.pop("COSTING_LEDGER_HELD", None)
            spend = _month_spend() - before
        files = sorted(p for p in out.rglob(f"{inq}_*") if p.is_file() and p.stat().st_mtime >= started)
    finally:
        os.chdir(cwd)
    log = buf.getvalue()
    head = summary_line(inq, log, ok and bool(files))
    readme = "\n".join([
        head, "",
        f"Requested by: {msg.get('requested_by', 'unknown')}   at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC",
        f"Package: {msg.get('package', 'as filed')}   files read: {n}   AI cost of this run: about USD {spend:.3f}",
        ("Priced from the estimator's corrected take-off sheet." if takeoff else
         f"To re-price (packages 2-5, 8, 10, 11): correct {inq}_takeoff.xlsx in this folder and press the button "
         "again. Other packages: correct the draft itself."),
        "This is a draft for the estimator to check. Every number in it says where it came from.", "",
        *(["Files not read:", *[f"  {s}" for s in skipped], ""] if skipped else []),
        "Run log:", log.replace(str(inbox), f"<{inq}>")])
    uploaded = []
    for f in files:
        uploaded.append(upload(graph, drive_id, f"{path}/{DRAFT_FOLDER}/{f.name}", f.read_bytes()))
    uploaded.append(upload(graph, drive_id, f"{path}/{DRAFT_FOLDER}/README.txt", readme.encode("utf-8")))
    return {"inquiry": inq, "ok": ok and bool(files), "summary": head, "files_read": n, "uploaded": uploaded,
            "usd": round(spend, 4), "minutes": round((time.monotonic() - t0) / 60, 1)}


def ensure_library(container, lib: Path, blob: str = "library.zip") -> bool:
    """Unpack the price library from Blob into lib/data/interim when it changed. Returns True if refreshed."""
    b = container.get_blob_client(blob)
    etag = b.get_blob_properties().etag
    mark = lib / ".library_etag"
    if mark.is_file() and mark.read_text() == etag:
        return False
    interim = lib / "data" / "interim"
    keep = lib / "_keep"
    shutil.rmtree(keep, ignore_errors=True)
    for c in KEEP_CACHES:
        if (interim / c).is_dir():
            shutil.move(str(interim / c), str(keep / c))
    shutil.rmtree(lib / "data", ignore_errors=True)
    tmp = Path(tempfile.mkstemp(suffix=".zip")[1])
    try:
        with open(tmp, "wb") as fh:
            b.download_blob().readinto(fh)
        with zipfile.ZipFile(tmp) as z:
            for name in z.namelist():
                if name.startswith("/") or ".." in PurePosixPath(name).parts:
                    raise RuntimeError(f"unsafe path in library: {name}")
            z.extractall(lib)
    finally:
        tmp.unlink(missing_ok=True)
    for c in KEEP_CACHES:
        if (keep / c).is_dir() and not (interim / c).exists():
            shutil.move(str(keep / c), str(interim / c))
    shutil.rmtree(keep, ignore_errors=True)
    mark.write_text(etag)
    return True


def handle(text: str) -> dict:
    """Entry point of the Azure Function. Settings: SP_DRIVE_ID (BOOKING Documents library),
    COSTING_LEDGER_ACCOUNT (storage account: library + ledger), AZURE_USE_IDENTITY=1, AZURE_DI_ENDPOINT,
    AZURE_FOUNDRY_ENDPOINT, AZURE_FOUNDRY_DEPLOYMENT, caps."""
    from azure.storage.blob import BlobServiceClient
    from .cloud_auth import GRAPH, bearer, credential
    from .sharepoint import Graph
    try:
        msg = parse_message(text)
    except BadMessage as e:
        return {"ok": False, "summary": f"ignored: {e}"}
    root = Path(tempfile.gettempdir()) / "costing"
    lib = root / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    account = os.environ["COSTING_LEDGER_ACCOUNT"]
    svc = BlobServiceClient(f"https://{account}.blob.core.windows.net", credential())
    ensure_library(svc.get_container_client("library"), lib)
    graph = Graph(lambda: bearer(GRAPH))
    drive = os.environ["SP_DRIVE_ID"]
    try:
        return run_job(msg, graph, drive, lib, root / "job")
    except Exception as e:                        # e.g. Graph refused: leave a note in the folder if we can
        if "holds the spending ledger" in str(e):
            raise                                 # busy, not broken: the queue delivers the message again later
        note = f"AI draft for {msg['inquiry']} not made: {type(e).__name__}: {e}"
        try:
            upload(graph, drive, f"{msg['path']}/{DRAFT_FOLDER}/README.txt", (note + "\n\n" + traceback.format_exc()).encode())
        except Exception:
            pass
        return {"inquiry": msg["inquiry"], "ok": False, "summary": note}
