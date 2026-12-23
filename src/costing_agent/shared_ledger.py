"""One spending ledger for laptop and cloud runs together, kept in private Blob storage.

Without COSTING_LEDGER_ACCOUNT (environment or .env) nothing changes: the local CSV ledgers are the only ones.
With it, a run first takes a lease on the blob `ledger/lock` (one paid run at a time, laptop or Azure Function),
merges the cloud copy of each ledger into the local one, runs, and writes the merged ledger back. Both sides only
ever append rows, so the merge keeps every row that either side has (a row seen n times on one side and m times
on the other is kept max(n, m) times): no booking is lost, none is counted twice.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

CONTAINER = "ledger"
LOCK = "lock"
LEDGERS = (Path("data/interim/azure_spend.csv"), Path("data/interim/foundry_spend.csv"))


def ledger_account(env_file: Path | None = None) -> str | None:
    v = os.environ.get("COSTING_LEDGER_ACCOUNT")
    path = env_file or Path(".env")
    if not v and path.is_file():
        m = re.search(r"^\s*COSTING_LEDGER_ACCOUNT\s*=\s*[\"']?([a-z0-9]+)", path.read_text(encoding="utf-8"), re.M)
        v = m.group(1) if m else None
    return v or None


def merge(local: str, cloud: str) -> str:
    """Union of two append-only CSV ledgers with the same header (see module note)."""
    lo = [x for x in local.splitlines() if x.strip()]
    cl = [x for x in cloud.splitlines() if x.strip()]
    header = (cl or lo or [""])[0]
    lo_rows, cl_rows = lo[1:] if lo else [], cl[1:] if cl else []
    if lo and cl and lo[0] != cl[0]:
        raise RuntimeError(f"ledger headers differ: {lo[0]!r} vs {cl[0]!r}")
    need = Counter(lo_rows)
    out = list(cl_rows)
    need.subtract(Counter(cl_rows))
    for row in lo_rows:                     # local rows the cloud does not have yet, in local order
        if need[row] > 0:
            out.append(row)
            need[row] -= 1
    return "\n".join([header] + out) + "\n"


def _container(account: str):
    from azure.storage.blob import BlobServiceClient
    from .cloud_auth import credential
    return BlobServiceClient(f"https://{account}.blob.core.windows.net", credential()).get_container_client(CONTAINER)


@contextmanager
def shared_ledgers(account: str | None = None, container=None, wait_s: float = 900, ledgers=LEDGERS,
                   sleep=time.sleep):
    """Hold the ledger lease for the whole run. Yields True when the shared ledger is in use."""
    if os.environ.get("COSTING_LEDGER_HELD") == "1":     # an outer run (cloud_job) already holds the lease
        yield True
        return
    account = account or ledger_account()
    if container is None and not account:
        yield False
        return
    from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
    c = container or _container(account)
    lock = c.get_blob_client(LOCK)
    try:
        lock.upload_blob(b"", overwrite=False)
    except ResourceExistsError:
        pass
    t0, lease = time.monotonic(), None
    while lease is None:
        try:
            lease = lock.acquire_lease(lease_duration=60)
        except HttpResponseError:
            if time.monotonic() - t0 > wait_s:
                raise RuntimeError("another run holds the spending ledger: try again in a few minutes") from None
            sleep(10)
    stop = threading.Event()

    def keep():
        while not stop.wait(40):
            try:
                lease.renew()
            except Exception:
                return
    threading.Thread(target=keep, daemon=True).start()
    try:
        for p in ledgers:
            try:
                cloud = c.get_blob_client(p.name).download_blob().readall().decode("utf-8")
            except ResourceNotFoundError:
                cloud = ""
            local = p.read_text(encoding="utf-8") if p.is_file() else ""
            if cloud or local:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(merge(local, cloud), encoding="utf-8", newline="")
        yield True
    finally:
        try:
            for p in ledgers:
                if p.is_file():
                    c.get_blob_client(p.name).upload_blob(p.read_bytes(), overwrite=True)
        finally:
            stop.set()
            try:
                lease.release()
            except Exception:
                pass
