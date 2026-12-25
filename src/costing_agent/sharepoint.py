"""SharePoint via Microsoft Graph, stage A: delegated sign-in (device code), read-only.

How sign-in works
  * The app registration "UEM Costing Agent (dev)" is a public client: no secret, nothing to steal in the repo.
  * TENANT_ID and CLIENT_ID come from a git-ignored .env (they are identifiers, not secrets, but they
    still name the company tenant, so they stay out of GitHub).
  * First run prints a short code. Prashant opens https://microsoft.com/devicelogin, types the code and
    signs in himself. This code never sees a password; it only receives a token.
  * The token cache is kept outside the repo (%LOCALAPPDATA%\\costing-agent\\msal_cache.json), so later
    runs sign in silently until the refresh token expires.

Read-only by design: only GET requests exist in this module, and the scopes are *.Read.*.
The token can read only what Prashant himself can open in SharePoint.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from urllib.parse import quote, urlparse

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ["User.Read", "Sites.Read.All", "Files.Read.All"]


def _cache_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "costing-agent" / "msal_cache.json"


def load_env(path: Path | None = None) -> dict[str, str]:
    """Minimal .env reader (KEY=VALUE lines); real environment variables win."""
    path = path or Path(".env")
    vals: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("TENANT_ID", "CLIENT_ID"):
        if os.environ.get(k):
            vals[k] = os.environ[k]
    missing = [k for k in ("TENANT_ID", "CLIENT_ID") if not vals.get(k)]
    if missing:
        raise SystemExit(f"missing {', '.join(missing)}: copy .env.example to .env and fill in the IDs "
                         "from Entra admin center > App registrations > UEM Costing Agent (dev) > Overview")
    return vals


@dataclass
class Auth:
    tenant_id: str
    client_id: str
    cache_file: Path

    def token(self, force: bool = False) -> str:
        """force=True: ask for a new access token (the cached one may expire within minutes)."""
        import msal  # imported here so the rest of the package works without msal installed

        cache = msal.SerializableTokenCache()
        if self.cache_file.is_file():
            cache.deserialize(self.cache_file.read_text(encoding="utf-8"))
        app = msal.PublicClientApplication(
            self.client_id, authority=f"https://login.microsoftonline.com/{self.tenant_id}", token_cache=cache)
        result = None
        accounts = app.get_accounts()
        if accounts:
            result = app.acquire_token_silent(SCOPES, account=accounts[0], force_refresh=force)
        if not result:
            flow = app.initiate_device_flow(scopes=SCOPES)
            if "user_code" not in flow:
                raise RuntimeError(f"device flow failed: {flow.get('error_description', flow)}")
            print(flow["message"], flush=True)       # "To sign in, open ... and enter the code ..."
            result = app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise RuntimeError(f"sign-in failed: {result.get('error')}: {result.get('error_description')}")
        if cache.has_state_changed:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(cache.serialize(), encoding="utf-8")
        return result["access_token"]


class Graph:
    """Thin read-only Graph client. `session` is a requests.Session (or a fake in tests)."""

    def __init__(self, token_fn, session=None, refresh_fn=None):
        if session is None:
            import requests
            session = requests.Session()
        self._token_fn = token_fn
        self._refresh_fn = refresh_fn      # called once on 401 (expired token), then the request is retried
        self._s = session

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token_fn()}"}

    RETRY_STATUS = {429, 500, 502, 503, 504}
    NETWORK_ERRORS = {"ConnectionError", "Timeout", "ReadTimeout", "ConnectTimeout", "ChunkedEncodingError",
                      "RemoteDisconnected", "ConnectionResetError"}

    def _send(self, url: str, params=None, timeout: int = 60, tries: int = 6, sleep=None):
        """GET with retries: dropped connections and throttling (429/503, honours Retry-After)."""
        import time
        sleep = sleep or time.sleep
        refreshed = False
        for attempt in range(tries):
            try:
                r = self._s.get(url, headers=self._headers(), params=params or None, timeout=timeout)
            except Exception as e:                  # network trouble only; anything else is a real error
                if type(e).__name__ not in self.NETWORK_ERRORS or attempt == tries - 1:
                    raise
                sleep(min(2 ** attempt * 2, 60))
                continue
            if r.status_code == 401 and self._refresh_fn and not refreshed:
                self._refresh_fn()
                refreshed = True
                continue
            if r.status_code in self.RETRY_STATUS and attempt < tries - 1:
                wait = r.headers.get("Retry-After") if hasattr(r, "headers") else None
                sleep(float(wait) if wait and str(wait).isdigit() else min(2 ** attempt * 2, 60))
                continue
            return r
        return r

    def get(self, path: str, **params) -> dict:
        url = path if path.startswith("http") else GRAPH + path
        r = self._send(url, params)
        if r.status_code >= 400:
            raise RuntimeError(f"GET {url} -> {r.status_code}: {r.text[:300]}")
        return r.json()

    def get_all(self, path: str, **params) -> Iterator[dict]:
        """Follow @odata.nextLink paging."""
        page = self.get(path, **params)
        while True:
            yield from page.get("value", [])
            nxt = page.get("@odata.nextLink")
            if not nxt:
                return
            page = self.get(nxt)

    # --- sites, drives, folders -------------------------------------------------------------
    def me(self) -> dict:
        return self.get("/me", **{"$select": "displayName,userPrincipalName"})

    def search_sites(self, text: str) -> list[dict]:
        return list(self.get_all("/sites", search=text))

    def site_by_url(self, url: str) -> dict:
        """https://tenant.sharepoint.com/sites/Name[/...] -> site object."""
        u = urlparse(url)
        parts = [p for p in u.path.split("/") if p]
        site_path = "/".join(parts[:2]) if parts and parts[0] in ("sites", "teams") else ""
        return self.get(f"/sites/{u.hostname}:/{site_path}" if site_path else f"/sites/{u.hostname}")

    def drives(self, site_id: str) -> list[dict]:
        return list(self.get_all(f"/sites/{site_id}/drives"))

    def children(self, drive_id: str, folder_path: str = "") -> list[dict]:
        p = folder_path.strip("/")
        path = (f"/drives/{drive_id}/root:/{quote(p)}:/children" if p else f"/drives/{drive_id}/root/children")
        return list(self.get_all(path, **{"$top": "200"}))

    def walk(self, drive_id: str, folder_path: str = "", max_depth: int = 3) -> Iterator[tuple[str, dict]]:
        """(relative path, item) for every file and folder, depth-first, up to max_depth folder levels."""
        def rec(path: str, depth: int):
            for it in self.children(drive_id, path):
                rel = f"{path}/{it['name']}" if path else it["name"]
                yield rel, it
                if "folder" in it and depth < max_depth:
                    yield from rec(rel, depth + 1)
        yield from rec(folder_path.strip("/"), 1)

    def download(self, drive_id: str, item: dict, dest: Path) -> bool:
        """Download a file unless dest already has the same size and is not older. Returns True if fetched."""
        dest = Path(dest)
        if dest.is_file() and dest.stat().st_size == item.get("size") and \
                dest.stat().st_mtime >= _ts(item.get("lastModifiedDateTime")):
            return False
        # (connect, read) timeout: a connection that goes silent for 60 s fails and is retried
        r = self._send(f"{GRAPH}/drives/{drive_id}/items/{item['id']}/content", timeout=(15, 60))
        if r.status_code >= 400:
            raise RuntimeError(f"download {item.get('name')} -> {r.status_code}")
        if not r.content and item.get("size"):
            raise RuntimeError(f"download {item.get('name')}: 0 bytes received, {item['size']} expected")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")     # never leave a half-written file under the real name
        tmp.write_bytes(r.content)
        tmp.replace(dest)
        return True

    # --- lists (Sales Order List) ----------------------------------------------------------
    def lists(self, site_id: str) -> list[dict]:
        return list(self.get_all(f"/sites/{site_id}/lists", **{"$select": "id,displayName,webUrl"}))

    def list_items(self, site_id: str, list_id: str) -> Iterator[dict]:
        yield from (it.get("fields", {}) for it in
                    self.get_all(f"/sites/{site_id}/lists/{list_id}/items", expand="fields", **{"$top": "500"}))


SKIP_EXT = {".dwg", ".dxf", ".dgn", ".stp", ".step", ".igs", ".bak", ".sldprt", ".sldasm", ".jpg", ".jpeg",
            ".png", ".heic", ".mp4", ".mov", ".log"}


def plan_pull(g: Graph, drive_id: str, folder: str = "", max_depth: int = 3, max_mb: float = 50,
              digits: int = 5, only: set[str] | None = None, progress=None) -> list[tuple[str, dict]]:
    """Files worth downloading for costing, inside the job folders of one library folder.

    A job folder is named by a number of `digits` digits: 5 = inquiry ('12686 ...', 'UEM_12686'),
    4 = sales order ('1706'). With `only`, other job folders are not even opened.
    CAD, photos and files above max_mb are left out (RFQ and costing are PDF / Excel / Word / zip).
    Returns (relative path, item) pairs; nothing is downloaded here.
    """
    import re
    job = re.compile(r"(?:UEM[_\- ]?)?(\d{%d})(?!\d)" % digits, re.I)
    todo = []

    def rec(path: str, depth: int, inside: bool):
        for it in g.children(drive_id, path):
            rel = f"{path}/{it['name']}" if path else it["name"]
            if "folder" in it:
                m = None if inside else job.match(it["name"])
                if m and only is not None and m.group(1) not in only:
                    continue
                if not inside and not m and re.match(r"\d{4,6}(?!\d)", it["name"]) \
                        and not re.fullmatch(r"(19|20)\d\d", it["name"].strip()):
                    continue                     # numbered, but another kind of job (e.g. inquiry vs order)
                if m and progress:
                    progress(m.group(1))
                if inside or m:
                    rec(rel, depth + 1, True)
                elif depth < max_depth:
                    rec(rel, depth + 1, False)
            elif inside and Path(it["name"]).suffix.lower() not in SKIP_EXT \
                    and it.get("size", 0) <= max_mb * 1024 * 1024 and not it["name"].startswith("~$"):
                todo.append((rel, it))
    rec(folder.strip("/"), 1, False)
    return todo


def pull(g: Graph, drive_id: str, folder: str, dest: Path, dry_run: bool = False,
         plan_csv: Path | None = None, reuse_list: bool = False, include: str | None = None, **kw) -> dict:
    """Mirror the costing-relevant files of a library folder into dest (unchanged files are skipped).

    plan_csv: also write the list of files (path, size, modified) - useful after a dry run.
    """
    import csv
    import sys
    jobs: list[str] = []

    def seen(job: str) -> None:
        jobs.append(job)
        if len(jobs) % 50 == 0:
            print(f"  ... {len(jobs)} job folders listed", file=sys.stderr, flush=True)
    import json
    saved = Path(dest) / ".sp_file_list.json"      # the listing, so a resumed run skips re-listing
    # the listing is only reused for the same library folder and job selection (24 Dec: a dry run for one id
    # list followed by --reuse-list fetched the files of the run before, for other jobs)
    key = json.dumps([drive_id, folder, {k: sorted(v) if isinstance(v, (set, list, tuple)) else v
                                         for k, v in sorted(kw.items())}], default=str)
    stored = json.loads(saved.read_text(encoding="utf-8")) if reuse_list and saved.is_file() else None
    if isinstance(stored, dict) and stored.get("key") == key:
        todo = [(rel, it) for rel, it in stored["files"]]
        jobs = sorted({rel.split("/")[1 if folder else 0][:5] for rel, _ in todo})
        print(f"  reusing saved file list: {len(todo)} files", file=sys.stderr, flush=True)
    else:
        if reuse_list:
            print("  saved file list is for another folder or job selection: listing again", file=sys.stderr, flush=True)
        todo = plan_pull(g, drive_id, folder, progress=seen, **kw)
        saved.parent.mkdir(parents=True, exist_ok=True)
        keep = ("id", "name", "size", "lastModifiedDateTime")
        saved.write_text(json.dumps({"key": key, "files": [(rel, {k: it.get(k) for k in keep}) for rel, it in todo]}),
                         encoding="utf-8")
    if include:                        # e.g. an order folder's contract / project documents only
        import re
        pat = re.compile(include, re.I)
        todo = [(rel, it) for rel, it in todo if pat.search(rel)]
    n = {"job_folders": len(jobs), "files": len(todo),
         "mb": round(sum(it.get("size", 0) for _, it in todo) / 2**20, 1), "downloaded": 0, "unchanged": 0}
    if plan_csv:
        Path(plan_csv).parent.mkdir(parents=True, exist_ok=True)
        with open(plan_csv, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["path", "size_kb", "modified"])
            w.writerows((rel, round(it.get("size", 0) / 1024, 1), it.get("lastModifiedDateTime", ""))
                        for rel, it in todo)
    if dry_run:
        return n
    base = folder.strip("/")
    n["failed"], failed = 0, []
    for k, (rel, it) in enumerate(todo, 1):
        local = Path(dest) / (rel[len(base):].lstrip("/") if base and rel.startswith(base) else rel)
        try:
            if g.download(drive_id, it, local):
                n["downloaded"] += 1
            else:
                n["unchanged"] += 1
        except Exception as e:             # one bad file must not stop a 10 000-file run
            n["failed"] += 1
            failed.append(f"{rel}: {e}"[:300])
        if k % 500 == 0:
            print(f"  ... {k}/{len(todo)} files ({n['downloaded']} new, {n['failed']} failed)", file=sys.stderr, flush=True)
    if failed:
        print("failed files:", *failed[:50], sep="\n  ", file=sys.stderr)
    return n


def _ts(iso: str | None) -> float:
    from datetime import datetime
    if not iso:
        return 0.0
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def connect(env_file: Path | None = None) -> Graph:
    env = load_env(env_file)
    auth = Auth(env["TENANT_ID"], env["CLIENT_ID"], _cache_path())
    tok: dict = {}

    def token():  # tokens last ~1 h; a 401 forces a new one (refresh), no new sign-in needed
        if "t" not in tok:
            tok["t"] = auth.token()
        return tok["t"]

    def refresh():
        tok["t"] = auth.token(force=True)
    return Graph(token, refresh_fn=refresh)


def cli_main(action: str, target: str | None, path: str = "", dest: Path | None = None,
             dry_run: bool = False, digits: int = 5, ids: Path | None = None, plan_csv: Path | None = None,
             max_mb: float = 50, reuse_list: bool = False, include: str | None = None) -> None:
    g = connect()
    if action == "pull":
        if not (target and dest):
            raise SystemExit("usage: costing-agent sp pull <drive id> <folder> --dest <local folder> [--dry-run]")
        only = None
        if ids:
            import re
            only = set(re.findall(r"\d+", Path(ids).read_text(encoding="utf-8")))
        print(pull(g, target, path, dest, dry_run, plan_csv=plan_csv, reuse_list=reuse_list, include=include,
                   digits=digits, only=only, max_mb=max_mb))
        return
    if action == "whoami":
        me = g.me()
        print(me.get("displayName"), me.get("userPrincipalName"))
    elif action == "sites":
        for s in g.search_sites(target or "*"):
            print(s.get("displayName"), s.get("webUrl"), s.get("id"), sep=" | ")
    elif action == "drives":
        if not target:
            raise SystemExit("usage: costing-agent sp drives <site url>")
        site = g.site_by_url(target)
        print("site:", site.get("displayName"), site["id"])
        for d in g.drives(site["id"]):
            print(d.get("name"), d.get("webUrl"), d["id"], sep=" | ")
    elif action == "ls":
        if not target:
            raise SystemExit("usage: costing-agent sp ls <drive id> [folder path]")
        for it in g.children(target, path):
            kind = "dir " if "folder" in it else "file"
            print(kind, it["name"], it.get("size", ""), it.get("lastModifiedDateTime", ""), sep=" | ")
