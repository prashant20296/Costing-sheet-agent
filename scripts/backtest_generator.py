"""Back-test the draft generator on past jobs of a package, each job left out of the library and the rates.

usage: python scripts/backtest_generator.py [PKG_BATCH_DIR] [NEED_CSV] [LIBRARY_CSV]
writes outputs/drafts/<inquiry>_draft.xlsx per job and data/interim/backtest_pkg8_parts.csv / _jobs.csv
"""
import sys
from pathlib import Path

import pandas as pd

from costing_agent.curation import load_curation, no_offer_yardstick
from costing_agent.draft_xlsx import write_draft
from costing_agent.generator import _one, material_by_job, load_history, load_job_profiles, make_draft
from costing_agent.rules import job_dates, set_price_date, to_job_date  # noqa: E402

BATCH = Path(sys.argv[1] if len(sys.argv) > 1 else "data/interim/packages/pkg8/batch")
_DRW_NEED = Path("data/interim/rfq_need_pkg8_with_drawings_need.csv")      # Excel BOMs + drawing parts lists
NEED = Path(sys.argv[2] if len(sys.argv) > 2 else
            _DRW_NEED if _DRW_NEED.is_file() else "data/interim/rfq_need_pkg8_need.csv")
LIB = Path(sys.argv[3] if len(sys.argv) > 3 else "data/interim/part_library_pkg8.csv")

need = pd.read_csv(NEED, dtype={"part_no": str, "inquiry_id": str})
library = pd.read_csv(LIB, dtype={"part_no": str})
summary = pd.read_csv(BATCH / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id")
NO_OFFER = no_offer_yardstick(load_curation())      # offer is not this job's measure: compare with the costing
profiles = load_job_profiles(BATCH)
MAT = material_by_job(BATCH)              # past job -> (customer, material priced?)
DRW = Path("data/interim/rfq_drawings_pkg8_drawings.csv")
drawings = pd.read_csv(DRW, dtype={"inquiry_id": str}) if DRW.is_file() else pd.DataFrame(columns=["inquiry_id"])
SPEC = Path("data/interim/rfq_spec_finish_pkg8.csv")       # finish sentences of the customer's text PDFs
spec = pd.read_csv(SPEC, dtype={"inquiry_id": str}) if SPEC.is_file() else pd.DataFrame(columns=["inquiry_id", "sentence"])


def piece_kg(b) -> float | None:
    """Weight of one piece as the estimator priced it."""
    uom = str(b.uom or "").upper().strip(". ")
    if pd.isna(b.unit_weight):
        return None
    if uom == "M2" and b.length > 0 and b.width > 0:
        return b.length * b.width * b.unit_weight
    if uom in ("M", "MTR") and b.length > 0:
        return b.length * b.unit_weight
    return None


parts, jobs = [], []
for inq, g in need.groupby("inquiry_id"):
    if inq not in summary.index or summary.loc[inq, "status"] != "ok":
        continue
    set_price_date(job_dates().get(inq))     # every past price brought to this job's date (rules.py)
    hist = load_history(BATCH, exclude={inq})
    profiles = load_job_profiles(BATCH)      # their AED/kg at this job's date too
    d = make_draft(inq, g, library, hist, exclude_job=inq, profiles=profiles,
                   customer=str(summary.loc[inq, "customer"]),
                   rfq_texts=list(drawings.loc[drawings["inquiry_id"] == inq, "finishes"].dropna())
                   + list(spec.loc[spec["inquiry_id"] == inq, "sentence"].dropna()),
                   material_jobs=MAT)
    to_job_date(d, inq)                      # today's money -> money of the offer's date
    write_draft(d, Path("outputs/drafts") / f"{inq}_draft.xlsx")
    boq_f = _one(BATCH / inq, "*_boq_lines.csv")
    actual = pd.read_csv(boq_f, dtype={"part_no": str}) if boq_f is not None else pd.DataFrame()
    if len(actual):
        actual = actual.assign(pkg=actual.apply(piece_kg, axis=1)).dropna(subset=["part_no", "pkg"])
        act_kg = actual.groupby("part_no")["pkg"].median()
        for it in d.items:
            if it.part_no in act_kg.index and it.unit_kg:
                parts.append({"inquiry_id": inq, "part_no": it.part_no, "draft_kg": it.unit_kg,
                              "actual_kg": round(act_kg[it.part_no], 3), "source": it.source.split(" (")[0],
                              "err_pct": round((it.unit_kg / act_kg[it.part_no] - 1) * 100, 1)})
    s = summary.loc[inq]
    rate_act = (s["final_total"] / s["weight_kg"]) if s["weight_kg"] and s["final_total"] else None
    if rate_act and not 2 <= rate_act <= 80:
        rate_act = None                              # weight or total mis-read in the past sheet
    rate_draft = d.final_total / d.total_kg if d.total_kg else None
    jobs.append({"inquiry_id": inq, "lines": len(d.items), "with_weight": sum(1 for i in d.items if i.unit_kg),
                 "draft_kg": d.total_kg, "draft_total": d.final_total,
                 "draft_rate_kg": round(rate_draft, 2) if rate_draft else None,
                 "actual_rate_kg": round(rate_act, 2) if rate_act else None,
                 "rate_err_pct": round((rate_draft / rate_act - 1) * 100, 1) if rate_draft and rate_act else None,
                 "actual_kg": s["weight_kg"], "actual_total": s["final_total"],
                 "kg_err_pct": round((d.total_kg / s["weight_kg"] - 1) * 100, 1) if rate_act and d.total_kg else None,
                 "offer_total": s["offer_total"],
                 "vs_offer_pct": round((d.final_total / s["offer_total"] - 1) * 100, 1)
                 if s["offer_total"] and s["offer_total"] > 0 and d.final_total and inq not in NO_OFFER else None,
                 "vs_costing_pct": round((d.final_total / s["final_total"] - 1) * 100, 1)
                 if s["final_total"] and s["final_total"] > 0 and d.final_total else None,
                 "weight_cover_pct": round(100 * sum(1 for i in d.items if i.unit_kg or i.bought_out or i.info) / max(len(d.items), 1)),
                 "flags": len(d.flags),
                 "material_flag": any("customer-supplied" in f for f in d.flags), "costing_no_material": inq in MAT and not MAT[inq][1], "compared_with": next((f for f in d.flags if f.startswith("cost profile")), "")[34:90]})

P, J = pd.DataFrame(parts), pd.DataFrame(jobs)
P.to_csv("data/interim/backtest_pkg8_parts.csv", index=False)
J.to_csv("data/interim/backtest_pkg8_jobs.csv", index=False)
pd.set_option("display.width", 200)
print(J[["inquiry_id", "lines", "weight_cover_pct", "draft_kg", "draft_rate_kg", "actual_rate_kg", "rate_err_pct",
         "draft_total", "offer_total", "vs_offer_pct"]].to_string(index=False))
if len(P):
    print(f"\nparts compared: {len(P)} in {P['inquiry_id'].nunique()} jobs")
    for src, g in P.groupby("source"):
        a = g["err_pct"].abs()
        print(f"  {src}: {len(g)} parts, median |error| {a.median():.1f}%, within 10%: {(a <= 10).mean():.0%}")
r = J.dropna(subset=["rate_err_pct"])
if len(r):
    print(f"\nprice per kg: {len(r)} jobs, median |error| {r['rate_err_pct'].abs().median():.1f}%")
o = J.dropna(subset=["vs_offer_pct"])
o = o[o["weight_cover_pct"] >= 90]
if len(o):
    print(f"draft total vs offer sent, jobs with >=90% of lines weighed: {len(o)} jobs, "
          f"median |error| {o['vs_offer_pct'].abs().median():.1f}%")
