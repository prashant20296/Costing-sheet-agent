"""Read no-text customer PDFs of chosen inquiries with Azure Layout, within a page budget.

usage: python scripts/azure_read_files.py INVENTORY_CSV MANIFEST_DIR MAX_PAGES INQUIRY [INQUIRY ...]
INVENTORY_CSV: from the P1 inventory (columns inq, name, pages, notext_first2). Files already answered are free.
Stops before a file that would go over MAX_PAGES. Free tier: whole documents cost at most 2 pages.
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.azure_di import CACHE, analyze, file_key  # noqa: E402

inv = pd.read_csv(sys.argv[1], dtype={"inq": str})
man = Path(sys.argv[2])
budget = int(sys.argv[3])
wanted = sys.argv[4:]
files = pd.read_csv(man / "manifest_files.csv", dtype=str)
inq = pd.read_csv(man / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
spent = 0
for j in wanted:
    for r in inv[(inv["inq"] == j) & (inv["notext_first2"] > 0)].itertuples():
        rel = files[(files["inquiry_id"] == j) & (files["name"] == r.name)]["rel_path"]
        if rel.empty:
            continue
        p = Path(inq.loc[j, "local_path"]) / rel.iloc[0]
        if (CACHE / f"{file_key(p)}.json").is_file():
            continue
        cost = min(2, int(r.pages))
        if spent + cost > budget:
            print(f"stop: {j} {r.name} would go over {budget} pages")
            sys.exit(0)
        if p.stat().st_size > 4 * 1024 * 1024:                # free tier refuses files over 4 MB
            print(f"{j} {r.name}: skipped, {p.stat().st_size / 1e6:.1f} MB is over the free-tier 4 MB limit")
            continue
        try:
            data, cached = analyze(p)
        except Exception as e:                                # network / service error: report, go on
            print(f"{j} {r.name}: not read ({type(e).__name__}: {str(e)[:80]})")
            continue
        spent += 0 if cached else len(data.get("pages") or [])
        print(f"{j} {r.name}: {len(data.get('pages') or [])} pages, {len(data.get('tables') or [])} tables")
print(f"pages spent: {spent}")
