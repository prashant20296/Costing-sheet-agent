"""How many tabs per layout, and which inquiries still have no readable tab?"""
import json
from collections import Counter
from pathlib import Path

BATCH = Path("data/interim/batch_pkg8")
tabs, unread = Counter(), []
for f in sorted(BATCH.glob("*/*.json")):
    scenarios = json.loads(f.read_text(encoding="utf-8"))["costing"]["scenarios"]
    tabs.update(s["layout"] for s in scenarios)
    if all(s["layout"] == "other" for s in scenarios):
        unread.append(f.parent.name)
print(tabs)
print(len(unread), "inquiries with no readable tab:", unread)