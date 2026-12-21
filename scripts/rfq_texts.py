"""Cache the RFQ words of every inquiry of the given packages (data/interim/rfq_text/<id>.txt).

usage: python scripts/rfq_texts.py [PACKAGES]   e.g. 2,3,4,5,10,11 (default)
No Azure pages are spent: scanned files use cached answers only.
"""
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.rfq_text import cached_rfq_text  # noqa: E402

warnings.filterwarnings("ignore")
for p in (sys.argv[1] if len(sys.argv) > 1 else "2,3,4,5,10,11").split(","):
    inq = pd.read_csv(f"data/interim/packages/pkg{p}/manifest/manifest_inquiries.csv", dtype=str)
    n = empty = 0
    for r in inq.itertuples():
        t = cached_rfq_text(r.inquiry_id, Path(r.local_path), refresh=True)
        n += 1
        empty += not t.strip()
    print(f"pkg{p}: {n} inquiries, {empty} with no customer words")
