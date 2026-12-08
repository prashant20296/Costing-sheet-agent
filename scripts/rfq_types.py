"""What form does the customer need take, per package? Excel BOM / text PDF / scanned PDF / other.

usage: python scripts/rfq_types.py [PACKAGES_ROOT] [--no-xls]   (run from the repo root, after `costing-agent batch`)
Per customer file: Excel -> BOM reader (need lines found?); PDF -> text layer on the first pages (scanned or not).
Per inquiry the best available form wins: excel_bom > text_pdf > scanned_pdf > excel_no_bom > other > none.
Writes rfq_types_files.csv, rfq_types_inquiries.csv and rfq_types.md in PACKAGES_ROOT.
"""
import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.insert(0, "src")
from costing_agent.rfq_bom import is_uem_file, read_bom  # noqa: E402
from costing_agent.offer_reader import convert_xls  # noqa: E402

warnings.filterwarnings("ignore")
args = [a for a in sys.argv[1:] if not a.startswith("--")]
ROOT = Path(args[0] if args else "data/interim/packages")
DO_XLS = "--no-xls" not in sys.argv
ORDER = ["excel_bom", "text_pdf", "scanned_pdf", "excel_no_bom", "other", "none"]


def pdf_kind(path: Path, pages: int = 3) -> tuple[str, int, int]:
    import fitz
    try:
        with fitz.open(path) as doc:
            n = doc.page_count
            if n == 0:
                return "empty", 0, 0
            chars = sum(len(doc[i].get_text("text").strip()) for i in range(min(pages, n)))
            return ("text_pdf" if chars / min(pages, n) >= 80 else "scanned_pdf"), n, chars
    except Exception:
        return "pdf_error", 0, 0


def main():
    files_out, inq_out = [], []
    for pkg_dir in sorted(ROOT.glob("pkg*"), key=lambda p: int(p.name[3:])):
        man = pd.read_csv(pkg_dir / "manifest" / "manifest_inquiries.csv", dtype=str)
        man = man[man["local_path"].notna()].set_index("inquiry_id")
        files = pd.read_csv(pkg_dir / "manifest" / "manifest_files.csv", dtype=str)
        cust = files[(files["role"] == "customer_input") & files["inquiry_id"].isin(man.index)]
        print(pkg_dir.name, len(man), "inquiries,", len(cust), "customer files", flush=True)
        for _, f in cust.iterrows():
            path = Path(man.loc[f["inquiry_id"], "local_path"]) / f["rel_path"]
            ext, kind, extra = f["ext"].lower(), "other", {}
            if ext in (".xlsx", ".xlsm", ".xls") and not is_uem_file(f["rel_path"]):
                try:
                    src = path
                    if ext == ".xls":
                        if not DO_XLS:
                            raise RuntimeError("xls skipped")
                        src = convert_xls(path)
                    lines = read_bom(src, f["rel_path"])
                    kind = "excel_bom" if lines else "excel_no_bom"
                    extra = {"lines": len(lines), "with_qty": sum(ln.qty is not None for ln in lines)}
                except Exception as e:
                    kind, extra = "excel_no_bom", {"error": f"{type(e).__name__}: {e}"[:100]}
            elif ext == ".pdf":
                k, pages, chars = pdf_kind(path)
                kind = k if k in ("text_pdf", "scanned_pdf") else "other"
                extra = {"pages": pages, "chars_first_pages": chars}
            files_out.append({"package": pkg_dir.name, "inquiry_id": f["inquiry_id"], "file": f["rel_path"],
                              "label": f["label"], "kind": kind, **extra})
        got = pd.DataFrame([r for r in files_out if r["package"] == pkg_dir.name])
        for inq in man.index:
            kinds = set(got.loc[got["inquiry_id"] == inq, "kind"]) if len(got) else set()
            best = next((k for k in ORDER if k in kinds), "none")
            drw = got[(got["inquiry_id"] == inq) & got["label"].isin(["drawing", "typicals_drawing"])] if len(got) else got
            inq_out.append({"package": pkg_dir.name, "inquiry_id": inq, "best_form": best,
                            **{f"has_{k}": k in kinds for k in ORDER[:5]},
                            "drawing_pdfs": int((drw["kind"].isin(["text_pdf", "scanned_pdf"])).sum()) if len(drw) else 0,
                            "scanned_drawing_pdfs": int((drw["kind"] == "scanned_pdf").sum()) if len(drw) else 0})
    F, I = pd.DataFrame(files_out), pd.DataFrame(inq_out)
    F.to_csv(ROOT / "rfq_types_files.csv", index=False, encoding="utf-8-sig")
    I.to_csv(ROOT / "rfq_types_inquiries.csv", index=False, encoding="utf-8-sig")
    t = I.pivot_table(index="package", columns="best_form", values="inquiry_id", aggfunc="count", fill_value=0)
    t = t.reindex(columns=[c for c in ORDER if c in t.columns])
    t["inquiries"] = t.sum(axis=1)
    t["any_scanned_pdf"] = I.groupby("package")["has_scanned_pdf"].sum()
    t = t.sort_values("inquiries", ascending=False)
    md = ["# Customer need form per package", "",
          "best_form: the most machine-readable form an inquiry has (excel_bom > text_pdf > scanned_pdf > "
          "excel_no_bom > other > none). any_scanned_pdf: inquiries holding at least one scanned PDF.", "",
          t.to_markdown(), ""]
    (ROOT / "rfq_types.md").write_text("\n".join(md), encoding="utf-8")
    print(t.to_string())


if __name__ == "__main__":
    main()
