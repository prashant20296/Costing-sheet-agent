"""Per-tab regression check: parse the same workbooks with the committed code (OLD_SRC) and the working copy.

usage: python scripts/per_tab_check.py OLD_SRC NEW_SRC  (run from the repo root;
       OLD_SRC from: git archive HEAD src | tar -x -C <folder>)
Every tab that the old code read (layout != other) must keep its layout and final total.
"""
import importlib
import subprocess
import json
import sys
from pathlib import Path

import pandas as pd

OLD, NEW = sys.argv[1], sys.argv[2]
cmp_ = pd.read_csv("data/interim/packages/compare_runs.csv", dtype=str)
todo = cmp_[cmp_["change"] != "same"]
paths = []
for _, r in todo.iterrows():
    man = pd.read_csv(f"data/interim/packages/{r['package']}/manifest/manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
    if r["inquiry_id"] in man.index and isinstance(man.loc[r["inquiry_id"], "primary_costing"], str):
        paths.append((r["package"], r["inquiry_id"],
                      str(Path(man.loc[r["inquiry_id"], "local_path"]) / man.loc[r["inquiry_id"], "primary_costing"])))

CODE = r'''
import json, sys, warnings
warnings.filterwarnings("ignore")
from costing_agent.parse_costing import parse_workbook
out = {}
for p in json.load(sys.stdin):
    try:
        out[p] = {s.sheet: [s.layout, s.final_total] for s in parse_workbook(p).scenarios}
    except Exception as e:
        out[p] = {"_error": [type(e).__name__, None]}
print(json.dumps(out))
'''


def run(src):
    env = {**__import__("os").environ, "PYTHONPATH": src, "OPENBLAS_NUM_THREADS": "1"}
    res = subprocess.run([sys.executable, "-c", CODE], input=json.dumps([p for _, _, p in paths]),
                         capture_output=True, text=True, env=env)
    return json.loads(res.stdout)


old, new = run(OLD), run(NEW)
bad, gained, same = [], 0, 0
for pkg, inq, p in paths:
    for sheet, (lay, tot) in old[p].items():
        nl, nt = new[p].get(sheet, [None, None])
        if lay == "other":
            gained += nl not in (None, "other")
            continue
        if nl != lay or (tot or 0) and abs((nt or 0) - tot) > 0.01 * abs(tot):
            bad.append((pkg, inq, sheet, lay, tot, nl, nt))
        else:
            same += 1
print(f"workbooks {len(paths)} | tabs read before and unchanged: {same} | tabs newly read: {gained} | "
      f"tabs read before that CHANGED: {len(bad)}")
for b in bad:
    print("  ", b)
