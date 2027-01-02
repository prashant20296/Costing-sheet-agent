"""Per-package accuracy table: readable costing sheets, customer-need form, and draft vs offer sent.

usage: python scripts/accuracy_table.py   (run from the repo root after the batch, rfq_types and back-tests)
Reads data/interim/packages/layout_report.csv, rfq_types_inquiries.csv (if present),
data/interim/backtest_pkg8_jobs.csv and backtest_pkg1_jobs/_items.csv.
Writes data/interim/accuracy_by_package.csv and .md (git-ignored: business figures).
"""
from datetime import date
from pathlib import Path

import pandas as pd

IN = Path("data/interim")
lay = pd.read_csv(IN / "packages" / "layout_report.csv", dtype={"package": int}).set_index("package")
rows = {p: {"package": p, "name": str(lay.loc[p, "name"]).strip(), "inquiries": int(lay.loc[p, "folders"]),
            "readable_costing": int(lay.loc[p, "readable"])} for p in lay.index}
prev = IN / "accuracy_by_package.csv"           # a single-package batch rewrites layout_report: keep the others
if prev.is_file():
    for r in pd.read_csv(prev).itertuples():
        if int(r.package) not in rows:
            rows[int(r.package)] = {"package": int(r.package), "name": r.name, "inquiries": int(r.inquiries),
                                    "readable_costing": int(r.readable_costing)}
for p in rows:
    rows[p]["readable_pct"] = round(100 * rows[p]["readable_costing"] / rows[p]["inquiries"])
    rows[p].update(generator="none yet", jobs_tested=0, median_gap_job_pct=None, within_20_job=None,
                   items_tested=None, median_gap_item_pct=None, note="")

types = IN / "packages" / "rfq_types_inquiries.csv"
if types.is_file():
    t = pd.read_csv(types, dtype=str)
    t["package"] = t["package"].str[3:].astype(int)
    for p, g in t.groupby("package"):
        vc = g["best_form"].value_counts()
        rows[p]["rfq_excel_bom"] = int(vc.get("excel_bom", 0))
        rows[p]["rfq_text_pdf"] = int(vc.get("text_pdf", 0))
        rows[p]["rfq_scanned_pdf"] = int(vc.get("scanned_pdf", 0))

j8 = IN / "backtest_pkg8_jobs.csv"
if j8.is_file():
    j = pd.read_csv(j8, dtype={"inquiry_id": str})
    o = j[(j["weight_cover_pct"] >= 90) & j["vs_offer_pct"].notna()]
    dn = IN / "rfq_need_pkg8_with_drawings_need.csv"
    drw = set()
    if dn.is_file():
        need = pd.read_csv(dn, dtype={"inquiry_id": str})
        drw = set(need.loc[need["source"].astype(str).str.startswith("drawing"), "inquiry_id"])
    xl, dw = o[~o["inquiry_id"].isin(drw)], o[o["inquiry_id"].isin(drw)]
    g = xl["vs_offer_pct"].abs()
    rows[8].update(generator="BOM -> weight -> AED/kg of comparable jobs", jobs_tested=len(xl),
                   median_gap_job_pct=round(g.median(), 1), within_20_job=f"{(g <= 20).mean():.0%}",
                   note="jobs with >=90 % of lines weighed, input = customer Excel BOM; drawing parts lists "
                        "(Azure Layout): " + (", ".join(f"{r.inquiry_id} {r.vs_offer_pct:+.0f} %"
                                                       for r in dw.itertuples()) or "none yet"))
j1, i1 = IN / "backtest_pkg1_jobs.csv", IN / "backtest_pkg1_items.csv"
if j1.is_file() and i1.is_file():
    j, i = pd.read_csv(j1, dtype={"inquiry_id": str}), pd.read_csv(i1, dtype={"inquiry_id": str})
    g = j["gap_pct"].dropna().abs()
    ic = i.loc[i["clean"], "gap_pct"].dropna().abs() if "clean" in i.columns else i["gap_pct"].dropna().abs()
    rows[1].update(generator="size (L x W x H) + wording -> nearest past tabs, price/m2 with build-up",
                   jobs_tested=len(g), median_gap_job_pct=round(g.median(), 1),
                   within_20_job=f"{(g <= 20).mean():.0%}", items_tested=len(ic),
                   median_gap_item_pct=round(ic.median(), 1),
                   note="input = offer item wording/size (customer's words); items = offer lines that match "
                        "their own costing tab")
j7, i7 = IN / "backtest_pkg7_jobs.csv", IN / "backtest_pkg7_items.csv"
if j7.is_file() and i7.is_file():
    j, i = pd.read_csv(j7, dtype={"inquiry_id": str}), pd.read_csv(i7, dtype={"inquiry_id": str})
    g = j["gap_pct"].dropna().abs()
    ip = i.loc[i["kind"].isin(["windsock", "pole"]), "gap_pct"].dropna().abs()
    rows[7].update(generator="closest past offer lines (kind, material, lit, height, wording); split from their tabs",
                   jobs_tested=len(g), median_gap_job_pct=round(g.median(), 1),
                   within_20_job=f"{(g <= 20).mean():.0%}", items_tested=len(ip),
                   median_gap_item_pct=round(ip.median(), 1),
                   note="input = offer wording; items = windsock/pole lines (services, boards are worse)")
j9, i9 = IN / "backtest_pkg9_jobs.csv", IN / "backtest_pkg9_items.csv"
if j9.is_file() and i9.is_file():
    j, i = pd.read_csv(j9, dtype={"inquiry_id": str}), pd.read_csv(i9, dtype={"inquiry_id": str})
    g = j["gap_pct"].dropna().abs()
    ig = i["gap_pct"].dropna().abs()
    rows[9].update(generator="GRP: moulder price/m2 x markup of nearest past tabs; larger items from past offer "
                             "lines by size and scope; steel items via P1 model",
                   jobs_tested=len(g), median_gap_job_pct=round(g.median(), 1),
                   within_20_job=f"{(g <= 20).mean():.0%}", items_tested=len(ig),
                   median_gap_item_pct=round(ig.median(), 1),
                   note=f"{len(ig)} of {len(i)} offer lines priced; services and GRP items over twice the largest "
                        "past size are left to the estimator / moulder quote")
for js in (IN / "backtest_pkg2-5_jobs.csv", IN / "backtest_pkg10-11_jobs.csv"):
    if not js.is_file():
        continue
    j = pd.read_csv(js, dtype={"inquiry_id": str})
    j["tab_is_offer"] = (j["costing_total"] / j["offer_total"] - 1).abs() <= 0.10
    for p, g in j.groupby("pkg"):
        c = g["vs_costing_pct"].abs()
        o = g.loc[g["tab_is_offer"], "vs_offer_pct"].abs()
        rows[int(p[3:])].update(
            generator="item list priced from past BOQ lines + add-on ratios of jobs with similar item lists",
            jobs_tested=len(g), median_gap_job_pct=round(c.median(), 1), within_20_job=f"{(c <= 20).mean():.0%}",
            items_tested=None, median_gap_item_pct=round(g["material_gap_pct"].abs().median(), 1),
            note=f"job gap = draft vs our own costing total (input = its BOQ); item column = material total gap; "
                 f"vs offer on the {len(o)} jobs whose tab is the offer: "
                 + (f"{o.median():.1f} %" if len(o) else "n/a"))
j6 = IN / "backtest_pkg6_jobs.csv"
if j6.is_file():
    j = pd.read_csv(j6, dtype={"inquiry_id": str})
    g = j["gap_pct"].abs()
    rows[6].update(generator="principal's quote x FX x uplift (landing + markup) of past trading jobs",
                   jobs_tested=len(g), median_gap_job_pct=round(g.median(), 1),
                   within_20_job=f"{(g <= 20).mean():.0%}",
                   note="input = principal prices on the past sheet; yardstick = that sheet's quoted prices; "
                        "without a principal quote P6 is not priced (past lists mix currencies and units)")
# the same jobs drafted from the customer's RFQ folder alone (no take-off, no offer wording): what a new inquiry gets
for f, gap in ((IN / "backtest_skids_rfq_jobs.csv", "vs_costing_pct"), (IN / "backtest_rfq_items_jobs.csv", "gap_pct")):
    if not f.is_file():
        continue
    j = pd.read_csv(f, dtype={"inquiry_id": str})
    for p, g in j.groupby("pkg"):
        d = g.loc[g["status"] == "drafted", gap].dropna().abs() if gap in g else pd.Series(dtype=float)
        rows[int(p[3:])].update(rfq_only_drafted=f"{len(d)} of {len(g)}",
                                rfq_only_gap_pct=round(d.median(), 1) if len(d) else None,
                                rfq_only_within_20=int((d <= 20).sum()))
# the language-model RFQ reader (rfq_ai), judged only on the jobs its prompt was NOT tuned on
for p, f in ((1, "trial_rfq_ai_p1_20-120_vision.csv"), (1, "trial_rfq_ai_p1_20-120.csv"),
             (7, "trial_rfq_ai_p7_20-46.csv")):
    if (IN / f).is_file() and "rfq_ai_drafted" not in rows[p]:     # the first file found: the latest trial
        t = pd.read_csv(IN / f, dtype={"inquiry_id": str})
        d = t.loc[t["status"] == "drafted", "gap_pct"].dropna().abs()
        rows[p].update(rfq_ai_drafted=f"{len(d)} of {len(t)} unseen", rfq_ai_gap_pct=round(d.median(), 1),
                       rfq_ai_within_20=int((d <= 20).sum()))
# AI take-off from the RFQ folder (packages 2-5, 11), unseen jobs; yardstick = the job's own costing total
tk = IN / "trial_takeoff_ai_20-80.csv"
if tk.is_file():
    t = pd.read_csv(tk, dtype={"inquiry_id": str})
    for pk, g in t.groupby("pkg"):
        d = g.loc[g["status"] == "drafted", "gap_pct"].dropna().abs()
        rows[int(pk[3:])].update(rfq_ai_drafted=f"{len(d)} of {len(g)} unseen (take-off)",
                                 rfq_ai_gap_pct=round(d.median(), 1) if len(d) else None,
                                 rfq_ai_within_20=int((d <= 20).sum()))
q6 = IN / "backtest_p6_quotes.csv"
if q6.is_file() and j6.is_file():
    q = pd.read_csv(q6, dtype={"inquiry_id": str})
    m = q[q["status"] == "drafted"].merge(pd.read_csv(j6, dtype={"inquiry_id": str})[["inquiry_id", "quoted_aed"]],
                                          on="inquiry_id")
    d = (100 * (m["draft_aed"] / m["quoted_aed"] - 1)).abs()
    rows[6].update(rfq_only_drafted=f"{(q['status'] == 'drafted').sum()} of {len(q)}",
                   rfq_only_gap_pct=round(d.median(), 1) if len(d) else None, rfq_only_within_20=int((d <= 20).sum()))
    rows[6]["note"] += (f"; from the quote file in the folder: only {len(d)} jobs have a quoted total to compare with "
                        f"({', '.join(m['inquiry_id'])})")
T = pd.DataFrame(rows.values()).sort_values("inquiries", ascending=False)
T["updated"] = date.today().isoformat()
T.to_csv(IN / "accuracy_by_package.csv", index=False)
# short weekly view: the two inputs side by side, and a dated history to follow the trend
S = pd.DataFrame({
    "package": T["package"], "name": T["name"].str[:28],
    "items known: jobs": T["jobs_tested"], "items known: median gap %": T["median_gap_job_pct"],
    "items known: within 20 %": T["within_20_job"],
    "RFQ only (AI): drafted": T.get("rfq_ai_drafted"), "RFQ only (AI): median gap %": T.get("rfq_ai_gap_pct"),
    "RFQ only (AI): within 20 %": T.get("rfq_ai_within_20")}).sort_values("package")
H = IN / "accuracy_history.csv"
hist = pd.read_csv(H) if H.is_file() else pd.DataFrame()
now = S.assign(date=date.today().isoformat())[["date", "package", "items known: median gap %",
                                                "RFQ only (AI): median gap %"]]
hist = pd.concat([hist[hist["date"] != date.today().isoformat()] if len(hist) else hist, now], ignore_index=True)
hist.to_csv(H, index=False)
trend = hist.pivot_table(index="package", columns="date", values="items known: median gap %").round(1)
(IN / "accuracy_by_package.md").write_text("# Accuracy per package\n\n"
    f"Updated {date.today().isoformat()}. Median gap of the draft total against the yardstick (offer sent, or our own "
    "costing where the note says so), each job left out of its own library. 'Items known' = the item list or "
    "wording is given (BOQ, offer wording, customer BOM); 'RFQ only (AI)' = drafted from the customer's RFQ folder "
    "with the language-model reader, on jobs it was not tuned on.\n\n" + S.to_markdown(index=False)
    + "\n\n## Trend: items known, median gap % by date\n\n" + trend.to_markdown()
    + "\n\n## Full table\n\n"
    "median_gap_job_pct: item list / wording given (past BOQ, offer wording, customer BOM; see note). "
    "rfq_only_*: drafted from the RFQ folder alone, line rules. rfq_ai_*: the same with the language-model reader, "
    "on jobs it was not tuned on (gap vs offer total).\n\n" + T.to_markdown(index=False),
                                          encoding="utf-8")
print(T.drop(columns=["note", "updated"]).to_string(index=False))
