"""Triage costing workbooks that no reader accepts: per package, largest first.

usage: python scripts/unread_triage.py [PACKAGES_ROOT]   (run from the repo root, after `costing-agent batch`)
Writes data/interim/packages/unread_triage.csv (one row per tab) and unread_triage.md (one row per inquiry):
reason (no costing / no readable tab / error), tab names and sizes, the first header-like row of each tab,
and a rough layout guess so the most common unread shapes can be fixed first.
"""
import re
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.offer_reader import convert_xls  # noqa: E402
from costing_agent.cli import _is_old_xls  # noqa: E402

warnings.filterwarnings("ignore")
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages")
KEYS = ("desc", "qty", "quantity", "unit", "rate", "amount", "total", "weight", "price", "cost", "item",
        "size", "material", "moc", "supplier", "uom", "nos", "kg")


def header_row(ws, max_rows=40):
    best, best_n = None, 1
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=max_rows, values_only=True), 1):
        cells = [str(c).strip() for c in row if isinstance(c, str) and c.strip()]
        n = sum(any(k in c.lower() for k in KEYS) for c in cells)
        if n > best_n:
            best, best_n = (i, " | ".join(c[:25] for c in cells[:12])), n
    return best


def guess(tabs):
    text = " ".join((t["header"] or "") + " " + t["sheet"] for t in tabs).lower()
    nums = sum(t["n_numbers"] for t in tabs)
    if nums < 5:
        return "empty / no numbers"
    if re.search(r"supplier|landed|principal|ex-?works|fob|cif", text):
        return "trading / supplier quote"
    if not any(t["header"] for t in tabs):
        return "no header (build-up or summary)"
    if re.search(r"amount|total", text) and re.search(r"rate|price|unit", text):
        return "priced list (header found, not accepted)"
    if re.search(r"weight|kg", text):
        return "weight list without prices"
    return "other header"


def main():
    import openpyxl
    rows, per_inq = [], []
    for pkg_dir in sorted(ROOT.glob("pkg*")):
        man = pd.read_csv(pkg_dir / "manifest" / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
        summ = pd.read_csv(pkg_dir / "batch" / "batch_summary.csv", dtype=str).set_index("inquiry_id")
        for inq, m in man.iterrows():
            if m.get("local_path") is None or not isinstance(m.get("local_path"), str):
                continue
            if inq in summ.index:
                s = summ.loc[inq]
                if s["status"] == "error":
                    reason = "error: " + str(s.get("error"))[:80]
                elif str(s.get("costed_tabs")) in ("0", "nan", ""):
                    reason = "no readable tab"
                else:
                    continue
            else:
                reason = "no costing file"
            tabs = []
            if isinstance(m.get("primary_costing"), str):
                path = Path(m["local_path"]) / m["primary_costing"]
                try:
                    src = convert_xls(path) if path.suffix.lower() == ".xls" or _is_old_xls(path) else path
                    wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
                    for ws in wb.worksheets:
                        n_num = 0
                        for row in ws.iter_rows(min_row=1, max_row=300, values_only=True):
                            n_num += sum(isinstance(c, (int, float)) for c in row)
                        h = header_row(ws)
                        tabs.append({"sheet": ws.title, "n_numbers": n_num, "header_row": h[0] if h else None,
                                     "header": h[1] if h else None})
                    wb.close()
                except Exception as e:
                    tabs.append({"sheet": "_open_error", "n_numbers": 0, "header_row": None,
                                 "header": f"{type(e).__name__}: {e}"[:120]})
            for t in tabs:
                rows.append({"package": pkg_dir.name, "inquiry_id": inq, "reason": reason, **t})
            per_inq.append({"package": pkg_dir.name, "inquiry_id": inq, "reason": reason,
                            "costing": m.get("primary_costing"), "tabs": len(tabs),
                            "guess": guess(tabs) if tabs else "no costing file",
                            "tab_names": "; ".join(t["sheet"] for t in tabs)[:120]})
    pd.DataFrame(rows).to_csv(ROOT / "unread_triage.csv", index=False, encoding="utf-8-sig")
    d = pd.DataFrame(per_inq)
    d["n"] = d.groupby("package")["inquiry_id"].transform("count")
    d = d.sort_values(["n", "package", "guess", "inquiry_id"], ascending=[False, True, True, True]).drop(columns="n")
    lines = ["# Unread costing workbooks", "", f"{len(d)} inquiries. Layout guess counts:", "",
             d.groupby(["package", "guess"]).size().unstack(fill_value=0).to_markdown(), "",
             d.to_markdown(index=False)]
    (ROOT / "unread_triage.md").write_text("\n".join(lines), encoding="utf-8")
    print(d.groupby("guess").size().sort_values(ascending=False).to_string())
    print(d.groupby("package").size().sort_values(ascending=False).to_string())


if __name__ == "__main__":
    main()
