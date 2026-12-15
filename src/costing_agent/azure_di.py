"""Azure AI Document Intelligence (Layout model) for drawings: tables as rows and cells.

Free OCR (ocr.py) reads the words but loses the table structure on drawings (12667's parts list came out
column by column). The Layout model returns each table with row and column numbers, so the rows go
straight into the same reader as the Excel BOMs (rfq_bom.read_rows).

Settings: AZURE_DI_ENDPOINT and AZURE_DI_KEY in the git-ignored .env (real environment variables win).
Free tier (F0): 500 pages a month, so every answer is kept in data/interim/azure_di/<sha256 of the file>.json
and a file already read (or a copy of it in another folder) never costs a page again.
The documents go to the company's own Azure resource only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

CACHE = Path("data/interim/azure_di")


def settings(env_file: Path | None = None) -> tuple[str, str]:
    vals: dict[str, str] = {}
    path = env_file or Path(".env")
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY"):
        if os.environ.get(k):
            vals[k] = os.environ[k]
    missing = [k for k in ("AZURE_DI_ENDPOINT", "AZURE_DI_KEY") if not vals.get(k)]
    if missing:
        raise SystemExit(f"missing {', '.join(missing)} in .env: Azure portal > Document Intelligence resource > "
                         "Keys and Endpoint")
    return vals["AZURE_DI_ENDPOINT"], vals["AZURE_DI_KEY"]


def file_key(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def analyze(path: Path, high_res: bool = True, cache: Path = CACHE) -> tuple[dict, bool]:
    """Layout result as a dict (camelCase keys, as the REST API returns), and whether it came from the cache."""
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{file_key(path)}.json"
    if out.is_file():
        return json.loads(out.read_text(encoding="utf-8")), True
    from azure.ai.documentintelligence import DocumentIntelligenceClient
    from azure.ai.documentintelligence.models import DocumentAnalysisFeature, DocumentContentFormat
    from azure.core.credentials import AzureKeyCredential
    from azure.core.exceptions import HttpResponseError
    endpoint, key = settings()
    client = DocumentIntelligenceClient(endpoint, AzureKeyCredential(key))

    def run(features):
        with open(path, "rb") as fh:
            return client.begin_analyze_document("prebuilt-layout", fh, features=features,
                                                 output_content_format=DocumentContentFormat.MARKDOWN).result()
    try:
        result = run([DocumentAnalysisFeature.OCR_HIGH_RESOLUTION] if high_res else None)
    except HttpResponseError as e:
        if not high_res or "feature" not in str(e).lower():
            raise
        result = run(None)                     # the tier does not offer high resolution: plain Layout
    data = result.as_dict()
    out.write_text(json.dumps(data), encoding="utf-8")
    return data, False


def table_rows(data: dict) -> list[tuple[int, list[tuple]]]:
    """Each table as (page number, rows); a cell spanning columns repeats in each, like a merged Excel cell."""
    out = []
    for t in data.get("tables") or []:
        grid = [[None] * t.get("columnCount", 0) for _ in range(t.get("rowCount", 0))]
        for c in t.get("cells") or []:
            for dr in range(c.get("rowSpan", 1) or 1):
                for dc in range(c.get("columnSpan", 1) or 1):
                    r, k = c["rowIndex"] + dr, c["columnIndex"] + dc
                    if r < len(grid) and k < len(grid[r]):
                        txt = (c.get("content") or "").replace(":selected:", "").replace(":unselected:", "").strip()
                        grid[r][k] = _value(txt)
        page = ((t.get("boundingRegions") or [{}])[0]).get("pageNumber", 0)
        out.append((page, [tuple(row) for row in grid]))
    return out


_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")


def _value(txt: str):
    """A plain number becomes a number (like an Excel cell); drawings write decimals as '692,2' or '692.2'."""
    if not txt:
        return None
    s = txt.replace(" ", "")
    return float(s.replace(",", ".")) if _NUMBER.fullmatch(s) else txt


def page_text(data: dict) -> str:
    return "\n".join(ln.get("content", "") for p in data.get("pages") or [] for ln in p.get("lines") or [])
