"""P1: can the enclosure sizes we priced be found in the customer's RFQ? Text layer alone vs with Azure text.

Yardstick: the sizes in the offer that was sent (offer item lines restate the customer's type and size).
A size counts as found when the RFQ gives the same three dimensions (any order) within 3 %.
Azure: only answers already in data/interim/azure_di are used (never spends pages here).

usage: python scripts/p1_rfq_sizes.py [BATCH_DIR] [MANIFEST_DIR]
writes data/interim/p1_rfq_sizes.csv (one row per inquiry)
"""
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.azure_di import CACHE, file_key, page_text  # noqa: E402
from costing_agent.enclosure import items_from_rfq_text, parse_dims, rfq_text_lines  # noqa: E402

BATCH = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages/pkg1/batch")
MAN = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/packages/pkg1/manifest")


def azure_lines(path: Path) -> list[str] | None:
    """Text lines Azure read from this file (whole-file answer), or None when never read."""
    f = CACHE / f"{file_key(path)}.json"
    if not f.is_file():
        return None
    return page_text(json.loads(f.read_text(encoding="utf-8"))).splitlines()


def same_size(a, b, tol=0.03) -> bool:
    a, b = sorted(x for x in a if x), sorted(x for x in b if x)
    return len(a) == len(b) == 3 and all(abs(x - y) <= tol * max(x, y) for x, y in zip(a, b))


def main():
    inq = pd.read_csv(MAN / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
    files = pd.read_csv(MAN / "manifest_files.csv", dtype=str)
    files = files[(files["role"] == "customer_input") & files["ext"].str.lower().isin([".pdf", ".docx"])]
    rows = []
    for f in sorted(BATCH.glob("*/*.json")):
        j = f.parent.name
        offer = json.loads(f.read_text(encoding="utf-8")).get("offer") or {}
        want = [parse_dims(ln.get("description")) for ln in offer.get("items") or []]
        want = [w for w in want if w and w[2]]
        if not want or j not in inq.index:
            continue
        paths = [Path(inq.loc[j, "local_path"]) / r for r in files.loc[files["inquiry_id"] == j, "rel_path"]]
        text = rfq_text_lines(paths)
        az, az_files = [], 0
        for p in paths:
            if p.suffix.lower() == ".pdf" and p.is_file():
                got = azure_lines(p)
                if got is not None:
                    az += got
                    az_files += 1
        found_text = [it.dims for it in items_from_rfq_text(text)]
        found_all = [it.dims for it in items_from_rfq_text(text + az)]
        hit = lambda found: sum(any(same_size(w, g) for g in found) for w in want)  # noqa: E731
        rows.append({"inquiry_id": j, "offer_sizes": len(want), "customer_files": len(paths), "azure_files": az_files,
                     "found_text": len(found_text), "match_text": hit(found_text),
                     "found_with_azure": len(found_all), "match_with_azure": hit(found_all)})
    d = pd.DataFrame(rows)
    d.to_csv("data/interim/p1_rfq_sizes.csv", index=False)
    n = len(d)
    for col in ("match_text", "match_with_azure"):
        print(f"{col}: inquiries with >=1 offered size found {int((d[col] > 0).sum())}/{n}; "
              f"sizes found {int(d[col].sum())}/{int(d['offer_sizes'].sum())}")
    print(f"inquiries with Azure answers: {int((d['azure_files'] > 0).sum())}")


if __name__ == "__main__":
    main()
