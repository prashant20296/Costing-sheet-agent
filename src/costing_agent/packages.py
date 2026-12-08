"""Run manifest + parser for every package, and report which costing layouts each package uses.

The package list lives in a local TOML file (packages.toml, git-ignored: it holds local paths).
See packages.example.toml for the format. A package whose roots do not exist yet is reported as
'not synced' instead of failing the run.
"""
from __future__ import annotations

import csv
import json
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Package:
    number: str                     # "1" .. "11"; also the inventory tab prefix ("1 Enclosures ...")
    name: str
    roots: list[Path] = field(default_factory=list)
    max_depth: int = 3

    @property
    def slug(self) -> str:
        return f"pkg{self.number}"

    def synced(self) -> bool:
        return bool(self.roots) and all(r.is_dir() for r in self.roots)


def load_packages(path: Path) -> tuple[Path | None, list[Package]]:
    """Returns (inventory workbook, packages). Relative paths are taken from the TOML file's folder."""
    cfg = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    base = Path(path).resolve().parent
    fix = lambda p: (base / p) if not Path(p).is_absolute() else Path(p)
    inv = fix(cfg["inventory"]) if cfg.get("inventory") else None
    pkgs = [Package(number=str(p["number"]), name=p.get("name", ""),
                    roots=[fix(r) for r in p.get("roots", [])], max_depth=int(p.get("max_depth", 3)))
            for p in cfg.get("package", [])]
    return inv, pkgs


def layout_stats(batch_dir: Path) -> dict:
    """Read one package's batch output: layouts per tab, inquiries with no readable tab, errors."""
    tabs: Counter = Counter()
    inq_layouts: Counter = Counter()        # an inquiry counts once per layout it uses
    unread, errors, parsed = [], [], 0
    summary = Path(batch_dir) / "batch_summary.csv"
    status = {}
    if summary.is_file():
        with open(summary, encoding="utf-8-sig") as fh:
            status = {r["inquiry_id"]: r["status"] for r in csv.DictReader(fh)}
    errors = sorted(i for i, s in status.items() if s == "error")
    for f in sorted(Path(batch_dir).glob("*/*.json")):
        try:
            scen = json.loads(f.read_text(encoding="utf-8"))["costing"]["scenarios"]
        except (KeyError, ValueError):
            continue
        parsed += 1
        tabs.update(s["layout"] for s in scen)
        inq_layouts.update({s["layout"] for s in scen if s["layout"] != "other"})
        if all(s["layout"] == "other" for s in scen):
            unread.append(f.parent.name)
    return {"parsed": parsed, "errors": errors, "no_readable_tab": sorted(unread),
            "tabs_by_layout": dict(tabs), "inquiries_by_layout": dict(inq_layouts)}


def write_layout_report(rows: list[dict], out: Path) -> tuple[Path, Path]:
    """rows: one dict per package (see run_all). Writes a CSV and a short Markdown table."""
    out.mkdir(parents=True, exist_ok=True)
    layouts = sorted({k for r in rows for k in r.get("inquiries_by_layout", {})})
    pc, pm = out / "layout_report.csv", out / "layout_report.md"
    cols = ["package", "name", "status", "folders", "parse_ready", "inventory_not_local", "parsed", "errors",
            "no_readable_tab", "readable"] + [f"inq_{l}" for l in layouts]
    flat = []
    for r in rows:
        d = {k: r.get(k, "") for k in cols[:6]}
        d["parsed"] = r.get("parsed", "")
        d["errors"] = len(r.get("errors", [])) if "errors" in r else ""
        d["no_readable_tab"] = len(r.get("no_readable_tab", [])) if "no_readable_tab" in r else ""
        d["readable"] = (r["parsed"] - d["no_readable_tab"]) if "parsed" in r else ""
        for l in layouts:
            d[f"inq_{l}"] = r.get("inquiries_by_layout", {}).get(l, "")
        flat.append(d)
    with open(pc, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(flat)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(str(d[c]) for c in cols) + " |" for d in flat]
    lines += ["", "Unreadable / error inquiries per package:"]
    for r in rows:
        if r.get("no_readable_tab") or r.get("errors"):
            lines.append(f"- P{r['package']}: no readable tab {r.get('no_readable_tab', [])}; errors {r.get('errors', [])}")
    pm.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return pc, pm


def run_all(config: Path, out: Path, only: set[str] | None = None, parse: bool = True) -> tuple[Path, Path]:
    """Manifest + parse for each synced package, largest first (by local inquiry folders)."""
    from .cli import parse_manifest
    from .manifest import build_manifest, find_inquiry_folders, read_inventory, write_manifest

    inv_path, pkgs = load_packages(config)
    if only:
        pkgs = [p for p in pkgs if p.number in only]
    inventory_all = read_inventory(inv_path) if inv_path else {}
    pkg_inv = {p.number: {k: v for k, v in inventory_all.items() if (v.package or "").startswith(f"{p.number} ")}
               for p in pkgs}
    # largest first: by inventory size (roots may be shared by all packages, as on SharePoint)
    sizes = {p.number: (len(pkg_inv[p.number]) or sum(len(find_inquiry_folders(r, p.max_depth)) for r in p.roots))
             if p.synced() else -1 for p in pkgs}
    rows = []
    for p in sorted(pkgs, key=lambda p: -sizes[p.number]):
        base = {"package": p.number, "name": p.name}
        if not p.synced():
            missing = [str(r) for r in p.roots if not r.is_dir()] or ["no roots configured"]
            rows.append({**base, "status": "not synced: " + "; ".join(missing)})
            print(f"P{p.number}: not synced")
            continue
        inv = pkg_inv[p.number]
        mrows, files = build_manifest(inv, p.roots, p.max_depth)
        if inv:   # shared root: folders of other packages are not this package's business
            mrows = [r for r in mrows if r.inquiry_id in inv]
            files = [f for f in files if f.inquiry_id in inv]
        mdir = out / p.slug / "manifest"
        pi, _ = write_manifest(mrows, files, mdir)
        local = [r for r in mrows if r.source == "local"]
        row = {**base, "status": "ok", "folders": len(local), "parse_ready": sum(r.parse_ready for r in local),
               "inventory_not_local": sum(r.source != "local" for r in mrows)}
        print(f"P{p.number}: {row['folders']} folders, {row['parse_ready']} parse-ready, "
              f"{row['inventory_not_local']} in inventory but not on disk")
        bdir = out / p.slug / "batch"
        if parse and row["parse_ready"]:
            parse_manifest(pi, bdir)
        if (bdir / "batch_summary.csv").is_file():      # --no-parse: report the last parse of this package
            row.update(layout_stats(bdir))
        rows.append(row)
    return write_layout_report(rows, out)
