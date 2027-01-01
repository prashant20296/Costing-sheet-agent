"""Pack the price library (parsed past jobs) for the Azure Function: data/interim -> outputs/library.zip.

usage: python scripts/pack_library.py      (then deploy/upload_library.ps1 puts it in private Blob storage)
Holds customer names, rates and totals: it goes only to UEM's own storage account, never to GitHub.
Left out: the Azure answer caches (the Function keeps its own), our offers' raw files, order folders.
"""
import sys
import zipfile
from pathlib import Path

ROOT = Path("data/interim")
KEEP_DIRS = [p for p in sorted((ROOT / "packages").glob("pkg*")) if p.is_dir()]
SUBDIRS = ("batch", "manifest")
KEEP_FILES = ["part_library_*.csv", "rfq_need_*_need.csv", "rfq_need_*_with_drawings_need.csv",
              "rfq_spec_finish_*.csv", "rfq_drawings_*_drawings.csv",
              "offer_costing_gap_pkg*_items.csv",          # offer-only extras shown as options (skids.py)
              "skid_kind_rates_pkg*.csv",                  # P2 budget check by weight (skid_profile.py)
              "steel_index.csv"]                           # carbon-steel AED/kg from our POs (rules.py)


def files():
    for pkg in KEEP_DIRS:
        for s in SUBDIRS:
            yield from (f for f in (pkg / s).rglob("*") if f.is_file())
    for f in (ROOT / "packages").glob("*.csv"):
        yield f
    for pat in KEEP_FILES:
        yield from ROOT.glob(pat)
    yield from (f for f in (ROOT / "rfq_text").rglob("*") if f.is_file())


def main(out: Path = Path("outputs/library.zip")) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(set(files())):
            z.write(f, f.as_posix())
            n += 1
    print(f"{out}: {n} files, {out.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("outputs/library.zip"))
