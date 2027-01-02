"""Command line: parse one inquiry folder (or a costing file plus its offer)."""
from __future__ import annotations

import argparse
import csv
import re
import traceback
from pathlib import Path

from .offer_reader import convert_xls, read_offer
from .parse_costing import parse_workbook
from .reconcile import reconcile
from .report import write_outputs
from .skid_profile import KINDS as SKID_KINDS


def _real(p: Path) -> bool:
    """Skip Office lock files ('~$name.xlsx') and other temp files."""
    return p.is_file() and not p.name.startswith(("~$", "."))


def _is_old_xls(path: Path) -> bool:
    """Excel 97-2003 files start with the OLE2 signature, whatever their extension says."""
    try:
        with open(path, "rb") as fh:
            return fh.read(8) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    except OSError:
        return False


def _is_encrypted(path: Path) -> bool:
    """A password-protected .xlsx is an OLE file holding an 'EncryptedPackage' stream."""
    try:
        return "EncryptedPackage".encode("utf-16-le") in path.read_bytes()[:200_000] and _is_old_xls(path)
    except OSError:
        return False


def find_files(folder: Path) -> tuple[list[Path], list[Path]]:
    costing = sorted(p for p in folder.rglob("*") if _real(p) and p.suffix.lower() in (".xlsx", ".xlsm")
                     and "costing" in p.name.lower())
    offers = sorted(p for p in folder.rglob("*") if _real(p) and p.suffix.lower() in (".docx", ".doc", ".pdf")
                    and ("proposal" in p.name.lower() or "offer" in p.name.lower()))
    return costing, offers


def run(costing: Path, offer_path: Path | None, out: Path) -> Path:
    parsed = parse_workbook(costing)
    offer = read_offer(offer_path) if offer_path else None
    rec = reconcile(parsed, offer) if offer else None
    return write_outputs(parsed, offer, rec, out)


def _summary_row(inq: dict, parsed, offer, rec) -> dict:
    costed = [s for s in parsed.scenarios if s.layout != "other"]
    flags = sum(len(l.flags) for s in costed for l in s.lines) + sum(len(s.warnings) for s in costed)
    unmapped = sum(1 for s in costed for l in s.lines if l.category is None)
    # a build-up tab (estimator's side working) or a priced customer BOQ (often an offer annex) is the
    # headline only when no standard layout was read
    # a total read from its 'Grand total' label only (no build-up) is the same: often a summary of the other tabs
    standard = [s for s in costed if s.layout not in ("buildup", "priced_boq", "total_only")]
    pool = standard if any(s.final_total for s in standard) else costed
    best = next((s for s in pool if rec and rec.best_scenario and rec.best_scenario.startswith(s.sheet)), None)
    best = best or next((s for s in pool if s.final_total), None)
    offer_total = (sum(it.total or 0 for it in offer.items) if offer and offer.items else
                   (offer.grand_totals[0] if offer and offer.grand_totals else None))
    all_m = (rec.matches + ([rec.total_match] if rec.total_match else [])) if rec else []
    gaps = [m.gap_pct for m in all_m if m.gap_pct is not None]
    return {
        "inquiry_id": inq["inquiry_id"], "customer": inq.get("customer"), "status": "ok", "error": "",
        "costing": inq["primary_costing"], "offer": inq.get("primary_offer") or "",
        "tabs": len(parsed.scenarios), "costed_tabs": len(costed),
        "layouts": "|".join(sorted({s.layout for s in costed})),
        "best_tab": best.sheet if best else "", "final_total": round(best.final_total, 2) if best and best.final_total else "",
        "weight_kg": round(best.total_weight_kg, 1) if best and best.total_weight_kg else "",
        "rate_per_kg": best.totals.get("final_rate_per_kg", "") if best else "",
        "offer_ref": offer.offer_ref if offer else "", "offer_items": len(offer.items) if offer else "",
        "offer_total": round(offer_total, 2) if offer_total else "",
        "matched_items": sum(1 for m in rec.matches if m.best_source) if rec else "",
        "best_gap_pct": min(gaps) if gaps else "",
        "explained_pct": rec.explained_share_pct if rec and rec.explained_share_pct is not None else "",
        "id_flags": "; ".join(rec.id_flags) if rec else "", "n_flags": flags, "unmapped_labels": unmapped,
    }


def parse_manifest(manifest_csv: Path, out: Path, only: set[str] | None = None) -> Path:
    with open(manifest_csv, encoding="utf-8-sig") as fh:
        rows = [r for r in csv.DictReader(fh) if r["parse_ready"] == "True" and (not only or r["inquiry_id"] in only)]
    summary = []
    for r in rows:
        folder = Path(r["local_path"])
        costing = folder / r["primary_costing"]
        offer_path = folder / r["primary_offer"] if r["primary_offer"] else None
        try:
            src = costing
            if _is_encrypted(costing):
                raise ValueError("password-protected workbook: ask the owner for an unprotected copy")
            if costing.suffix.lower() == ".xls" or _is_old_xls(costing):
                src = convert_xls(costing)       # Excel 97 file (also when saved under an .xlsx name)
            parsed = parse_workbook(src)
            parsed.inquiry_id = parsed.inquiry_id or r["inquiry_id"]
            offer, offer_err = None, ""
            if offer_path:
                try:
                    offer = read_offer(offer_path)
                except Exception as e:          # an unreadable offer must not lose the costing
                    offer_err = f"offer: {type(e).__name__}: {e}"
            rec = reconcile(parsed, offer) if offer else None
            if rec and parsed.inquiry_id != r["inquiry_id"]:
                rec.id_flags.insert(0, f"folder {r['inquiry_id']} holds costing named {parsed.inquiry_id}")
            write_outputs(parsed, offer, rec, out / r["inquiry_id"])
            row = _summary_row(r, parsed, offer, rec)
            if offer_err:
                row["status"], row["error"] = "offer_error", offer_err[:300]
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            if type(e).__name__ == "BadZipFile" and _is_old_xls(costing):
                msg = "old Excel 97 .xls saved with an .xlsx name: open in Excel and save as .xlsx"
            row = {"inquiry_id": r["inquiry_id"], "customer": r.get("customer"), "status": "error",
                   "error": msg[:300], "costing": r["primary_costing"], "offer": r["primary_offer"]}
            (out / r["inquiry_id"]).mkdir(parents=True, exist_ok=True)
            (out / r["inquiry_id"] / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        summary.append(row)
        print(f"{row['inquiry_id']}: {row['status']} {row.get('error', '')[:100]}")
    path = out / "batch_summary.csv"
    out.mkdir(parents=True, exist_ok=True)
    if only and path.is_file():        # partial re-run: keep the other inquiries' rows
        with open(path, encoding="utf-8-sig") as fh:
            done = {r["inquiry_id"] for r in summary}
            summary = [r for r in csv.DictReader(fh) if r["inquiry_id"] not in done] + summary
        summary.sort(key=lambda r: r["inquiry_id"])
    keys = list(dict.fromkeys(k for row in summary for k in row))
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(summary)
    return path


def _draft_p7(a) -> None:
    """Package 7 draft: windsock / pole lines -> closest past offer lines."""
    import json
    from .draft_xlsx import write_pole_draft
    from .poles import item_from_text, load_refs, make_pole_draft
    batch = a.batch if a.batch != Path("data/interim/packages/pkg8/batch") else Path("data/interim/packages/pkg7/batch")
    texts: list[tuple[str, float | None]] = []
    for t in a.item:     # "... - 12 Nos" gives the quantity
        import re as _re
        m = _re.search(r"[-–:]\s*(\d{1,4})\s*(?:nos|no\.|units?|sets?|pcs)\b", t, _re.I)
        texts.append((t, float(m.group(1)) if m else None))
    if a.from_offer:
        f = next(iter(sorted((batch / a.inquiry).glob("*.json"))), None)
        offer = (json.loads(f.read_text(encoding="utf-8")).get("offer") or {}) if f else {}
        texts += [(ln.get("description") or "", ln.get("qty")) for ln in offer.get("items") or []
                  if (ln.get("description") or "").strip()]
    if not texts:
        raise SystemExit("package 7 needs the items: --item \"Windsock pole 10 m HDG illuminated with winch - 12 Nos\" "
                         "(repeat per item), or --from-offer for a back-test")
    d = make_pole_draft(a.inquiry, [item_from_text(t, q) for t, q in texts], load_refs(batch), exclude_job=a.inquiry)
    path = write_pole_draft(d, a.out / f"{a.inquiry}_draft.xlsx")
    print(f"{path}: {len(d.items)} lines, draft total {d.final_total:,.2f}, {len(d.flags)} flags")
    for it in d.items:
        print(f"  {it.kind} {it.family} {it.height_m} m lit={it.lit} x{it.qty:g}: unit price {it.unit_price}")


# which packages' past BOQ lines and jobs price an item list. Back-test vs own costing, P10+P11 jobs:
# library P10+P11 21.0 %; P2-P5 added 22.9 %; P2-P5 lines with P10/P11 add-ons 22.3 %
SKID_LIBRARY = {2: (2, 3, 4, 5), 3: (2, 3, 4, 5), 4: (2, 3, 4, 5), 5: (2, 3, 4, 5), 10: (10, 11), 11: (10, 11)}


def _draft_skid(a) -> None:
    """Packages 2-5 draft: item list (customer BOM need lines, or a past costing for a back-test) ->
    line prices from the past BOQ library + add-on costs from jobs with the most similar item list."""
    import pandas as pd
    from .draft_xlsx import write_skid_draft
    from .item_rates import load_library
    from .skids import load_job_ratios, make_skid_draft
    root = Path("data/interim/packages")
    dirs = [root / f"pkg{p}" / "batch" for p in SKID_LIBRARY[a.package]]
    need: list[dict] = []
    if a.from_costing:
        bdir = root / f"pkg{a.package}" / "batch"
        s = pd.read_csv(bdir / "batch_summary.csv", dtype={"inquiry_id": str}).set_index("inquiry_id").loc[a.inquiry]
        b = pd.read_csv(next((bdir / a.inquiry).glob("*_boq_lines.csv")))
        b = b[(b["sheet"] == s["best_tab"]) & (b["amount"] > 0)]
        for r in b.itertuples():
            kg = r.total_weight_kg if r.total_weight_kg == r.total_weight_kg and r.total_weight_kg > 0 else None
            up = r.unit_price if r.unit_price == r.unit_price and r.unit_price > 0 else None
            need.append({"description": r.description if isinstance(r.description, str) else "",
                         "qty": r.amount / up if up and not kg else (r.qty if r.qty == r.qty else 1), "uom": r.uom,
                         "material": r.material if isinstance(r.material, str) else None, "weight_kg": kg})
    else:
        if not a.need.is_file():
            raise SystemExit(f"no need file {a.need}: run scripts/rfq_need.py for this package, or use --from-costing")
        n = pd.read_csv(a.need, dtype={"inquiry_id": str})
        n = n[n["inquiry_id"] == a.inquiry]
        if n.empty:
            raise SystemExit(f"no customer need lines for {a.inquiry} in {a.need}")
        for r in n.itertuples():
            kg = getattr(r, "total_weight_kg", None)
            need.append({"description": str(r.description or ""), "qty": r.qty if r.qty == r.qty else 1,
                         "uom": getattr(r, "unit", None),
                         "material": r.material if isinstance(r.material, str) else None,
                         "weight_kg": kg if isinstance(kg, float) and kg == kg and kg > 0 else None})
    d = make_skid_draft(a.inquiry, need, load_library(dirs), load_job_ratios(dirs), pkg=f"pkg{a.package}",
                        exclude_job=a.inquiry)
    path = write_skid_draft(d, a.out / f"{a.inquiry}_draft.xlsx")
    priced = sum(pl.unit_price is not None for pl in d.lines)
    print(f"{path}: {len(d.lines)} lines ({priced} priced), material {d.material:,.2f}, "
          f"draft total {d.final_total:,.2f}, {len(d.flags)} flags")


def _draft_p6(a) -> None:
    """Package 6 (trading): the principal's quote -> our price (FX x uplift of past trading jobs)."""
    import json
    import pandas as pd
    from .draft_xlsx import write_trade_draft
    from .trading import load_uplifts, make_trade_draft
    bdir = Path("data/interim/packages/pkg6/batch")
    lines: list[dict] = []
    if a.from_costing:
        f = next(iter(sorted((bdir / a.inquiry).glob("*.json"))), None)
        d = json.loads(f.read_text(encoding="utf-8")) if f else {}
        for s in (d.get("costing") or {}).get("scenarios", []):
            lines = [{"description": b.get("description"), "qty": b.get("qty"), "uom": b.get("uom"),
                      "principal_price": b.get("supplier_unit_cost"), "currency": b.get("currency") or "EUR"}
                     for b in s.get("boq", []) if b.get("supplier_unit_cost")]
            if lines:
                break
    elif a.principal:
        p = pd.read_csv(a.principal)
        cols = {c.lower().strip(): c for c in p.columns}
        price = next((cols[c] for c in ("price", "unit_price", "principal_price", "unit price") if c in cols), None)
        if not price or "description" not in cols:
            raise SystemExit("principal CSV needs columns description, qty, price (and uom, currency)")
        for r in p.to_dict("records"):
            lines.append({"description": r[cols["description"]], "qty": r.get(cols.get("qty", ""), 1),
                          "uom": r.get(cols.get("uom", "")), "principal_price": r[price],
                          "currency": r.get(cols.get("currency", ""), "EUR")})
    if not lines:
        raise SystemExit("package 6 needs the principal's quote: --principal <csv: description, qty, uom, price, "
                         "currency>, or --from-costing for a back-test")
    fx = {k.upper(): float(v) for k, v in (x.split("=") for x in a.fx)}
    d = make_trade_draft(a.inquiry, lines, load_uplifts(bdir), quote_currency=a.quote_currency, fx=fx,
                         exclude_job=a.inquiry)
    path = write_trade_draft(d, a.out / f"{a.inquiry}_draft.xlsx")
    print(f"{path}: {len(d.lines)} lines, total {d.total_aed:,.2f} AED "
          f"({d.total_aed / d.fx[d.quote_currency]:,.2f} {d.quote_currency}), {len(d.flags)} flags")


def _draft_p9(a) -> None:
    """Package 9 draft: GRP items from moulder price x markup, steel items via the package 1 model."""
    import json
    from .draft_xlsx import write_p9_draft
    from .enclosure import load_tabs
    from .sunshades import load_grp_offers, load_grp_tabs, make_p9_draft
    b9 = a.batch if a.batch != Path("data/interim/packages/pkg8/batch") else Path("data/interim/packages/pkg9/batch")
    lines: list[tuple[str, float | None]] = [(t, None) for t in a.item]
    if a.from_offer:
        f = next(iter(sorted((b9 / a.inquiry).glob("*.json"))), None)
        offer = (json.loads(f.read_text(encoding="utf-8")).get("offer") or {}) if f else {}
        lines += [(ln.get("description") or "", ln.get("qty")) for ln in offer.get("items") or []
                  if (ln.get("description") or "").strip()]
    if not lines:
        raise SystemExit("package 9 needs the items: --item \"GRP sunshade 450 (W) x 400 (D) x 300 (H) - 50 Nos\" "
                         "(repeat per item), or --from-offer for a back-test")
    b1 = b9.parent.parent / "pkg1" / "batch"
    d = make_p9_draft(a.inquiry, lines, load_grp_tabs(b9), load_tabs(b1), exclude_job=a.inquiry,
                      offers=load_grp_offers([b9, b1]))
    path = write_p9_draft(d, a.out / f"{a.inquiry}_draft.xlsx")
    print(f"{path}: {len(d.items)} lines, draft total {d.final_total:,.2f}, {len(d.flags)} flags")
    for it in d.items:
        print(f"  {it.kind} {it.area_m2} m2 x{it.qty:g}: unit price {it.unit_price}")


def _draft_rfq(a) -> None:
    """Package 8 in one step: RFQ folder -> need lines -> draft workbook, with a plain-words run report."""
    import pandas as pd
    from .draft_xlsx import write_draft
    from .generator import load_history, load_job_profiles, make_draft, material_by_job
    from .rfq_draft import read_rfq_folder
    folder = Path(a.folder)
    if not folder.is_dir():
        folder = a.inquiries / a.folder
    if not folder.is_dir():
        raise SystemExit(f"no RFQ folder {a.folder} (nor {folder})")
    m = re.match(r"\d{5}", folder.name)
    inq = m.group(0) if m else folder.name
    pkg = a.package or _package_of(inq)
    if pkg in SKID_LIBRARY:
        _draft_rfq_items(a, folder, inq, pkg)
        return
    if pkg in (1, 7, 9):
        _draft_rfq_lines(a, folder, inq, pkg)
        return
    if pkg == 6:
        _draft_rfq_p6(a, folder, inq)
        return
    if pkg not in (None, 8):
        raise SystemExit(f"inquiry {inq} is package {pkg}: one-step RFQ reading for it is not built yet; "
                         f"use `costing-agent draft {inq} --package {pkg}`")
    customer = a.customer
    if not customer and (a.manifest / "manifest_inquiries.csv").is_file():
        man = pd.read_csv(a.manifest / "manifest_inquiries.csv", dtype=str).set_index("inquiry_id")
        if inq in man.index:
            customer = man.loc[inq, "customer"]
    print(f"RFQ {inq} ({customer or 'customer unknown'}): reading {folder}")
    r = read_rfq_folder(folder, inq, a.sets, azure=a.azure, azure_max_pages=a.azure_max_pages)
    if a.takeoff:                                   # the estimator's completed take-off replaces the RFQ reading
        from .rfq_bom import need_from_lines, read_bom, to_rows
        rows = to_rows(read_bom(Path(a.takeoff), Path(a.takeoff).name))
        r.need = need_from_lines(pd.DataFrame(rows).assign(inquiry_id=inq)) if rows else pd.DataFrame()
        r.report = [f"take-off: {Path(a.takeoff).name}, {len(r.need)} lines"] + r.report
        r.flags = [f for f in r.flags if "no parts list" not in f]
    for line in r.report:
        print("  " + line)
    if r.azure_pages:
        print(f"  Azure pages used now: {r.azure_pages}")
    for f in r.flags:
        print("  ! " + f)
    if r.need.empty:
        _p8_no_parts_list(a, folder, inq, customer)
        return
    leave = {inq} if a.as_new else set()
    profiles = {j: p for j, p in load_job_profiles(a.batch).items() if j not in leave}
    mj = {j: v for j, v in material_by_job(a.batch).items() if j not in leave}
    d = make_draft(inq, r.need, pd.read_csv(a.library, dtype={"part_no": str}), load_history(a.batch, exclude=leave),
                   exclude_job=inq if a.as_new else None, profiles=profiles, customer=customer,
                   rfq_texts=r.texts, material_jobs=mj)
    d.flags = r.flags + d.flags
    path = write_draft(d, a.out / f"{inq}_draft.xlsx", summary={"customer": customer, "files": r.report})
    print(f"\n{path}\n  {len(d.items)} items, {d.total_kg:,.0f} kg, draft total AED {d.final_total:,.0f}"
          + (f" ({d.final_total / d.total_kg:,.2f} AED/kg)" if d.total_kg else "") + f", {len(d.flags)} points to check")
    for c in d.costs:
        print(f"    {c.label:<45} " + (f"{c.amount:>14,.0f}" if c.amount is not None else f"{'not priced':>14}"))
    if not d.total_kg:
        print("\n  ! The parts list was read, but no line has a size or weight the tool can weigh "
              "(see the yellow rows in the draft).")
        _p8_no_parts_list(a, folder, inq, customer, read_ok=True)


def _p8_no_parts_list(a, folder: Path, inq: str, customer: str | None, read_ok: bool = False) -> None:
    """No parts list in the RFQ (drawings without a list, or no customer files): show the past P8 jobs that read
    alike with their price per kg, and write a take-off sheet started from the closest one."""
    from .rfq_text import similar_for
    from .skids import load_job_ratios
    import pandas as pd
    from .takeoff import past_job_lines, write_takeoff
    if not read_ok:
        print("\n  No parts list found in the customer's files: the estimator gives the quantities.")
    best, similar = None, []
    try:
        jobs = load_job_ratios([a.batch])
        near, similar = similar_for(inq, folder, jobs, customer=customer, exclude=inq if a.as_new else None)
        best = near.iloc[0]["job"] if len(near) else None
        if not similar and customer:                   # no customer words to compare: the customer's own jobs
            from .generator import customer_key
            own = jobs[(jobs["customer"].map(customer_key) == customer_key(customer)) & (jobs["job"] != inq)]
            own = own.sort_values("job", ascending=False).head(5)
            best = own.iloc[0]["job"] if len(own) else None
            similar = [f"{r.job} (same customer): costing AED {r.final_total:,.0f}"
                       + (f", {r.kg:,.0f} kg = {r.final_total / r.kg:,.2f} AED/kg" if r.kg else "")
                       for r in own.itertuples()]
    except Exception as e:                             # a guide only: never stop on it
        print(f"  (similar past jobs not found: {type(e).__name__})")
    if similar:
        print("  Past package 8 jobs to compare with (price per kg as a guide):")
        for line in similar:
            print("    " + line)
    # start the sheet from a compared job's own customer parts list (P8 costings are weight tables, so their
    # priced lines are few); else from its costing lines
    cands = [s.split(" ")[0] for s in similar]
    past, need_f = [], Path("data/interim/rfq_need_pkg8_with_drawings_need.csv")
    if need_f.is_file() and cands:
        nd = pd.read_csv(need_f, dtype={"inquiry_id": str, "part_no": str})
        pick = next((c for c in cands if c != inq and (nd["inquiry_id"] == c).sum() >= 5), None)
        if pick:
            best = pick
            for r in nd[nd["inquiry_id"] == pick].itertuples():
                g = lambda v: v if isinstance(v, str) else ""
                words = " ".join(x for x in (g(r.part_no), g(r.description), g(r.profile)) if x)
                if r.length_mm == r.length_mm and r.length_mm:
                    words += f" L={r.length_mm:g}mm"
                past.append({"description": words, "material": g(r.material) or None,
                             "qty": r.qty if r.qty == r.qty else None, "unit": g(r.unit) or "pcs",
                             "weight_kg": r.total_weight_kg if r.total_weight_kg == r.total_weight_kg else None})
    if not past and best is not None:
        past = past_job_lines(best, "pkg8")
    t = write_takeoff(a.out.parent / "takeoff" / f"{inq}_takeoff.xlsx", inq, [], "customer files", past, best,
                      note="Package 8: one line per part with profile, material, qty and length or total weight.")
    print(f"\n  Take-off sheet to fill in: {t}" + (f" (started from past job {best})" if best is not None else ""))
    print(f"  Then: costing-agent draft-rfq {inq} --takeoff {t}" + (" --as-new" if a.as_new else ""))


def _package_of(inq: str, root: Path = Path("data/interim/packages")) -> int | None:
    """The package an inquiry was filed under (inventory), from the package manifests; None if not known."""
    import pandas as pd
    for f in sorted(root.glob("pkg*/manifest/manifest_inquiries.csv")):
        ids = pd.read_csv(f, dtype=str, usecols=["inquiry_id"])["inquiry_id"]
        if (ids == inq).any():
            return int(f.parent.parent.name[3:])
    return None


def _skid_budget(a, folder: Path, inq: str, pkg: int, takeoff_kg: float | None = None) -> list[str]:
    """Package 2: budget check = skid weight x AED/kg of past skids of the same kind (back-test 27 %, a check only).
    Weight: --skid-weight, else a weight the RFQ states (--ai), else the weighed lines of the estimator's take-off.
    Kind: --skid-kind, else read from the RFQ (--ai)."""
    if pkg != 2:
        return []
    from .skid_profile import budget_by_weight, budget_lines, main_skid, read_profile
    kind, weight, src = a.skid_kind, a.skid_weight, "given with --skid-weight"
    if a.ai and (kind is None or weight is None):
        p = read_profile(folder, inq, scans=a.azure)
        m = main_skid(p)
        if m is not None:
            kind = kind or m["kind"]
            stated = sum((s.get("weight_kg") or 0) * (s.get("quantity") or 1) for s in p.skids)
            if weight is None and stated:
                weight, src = stated, "stated in the RFQ - may include equipment, check"
    if weight is None and takeoff_kg:
        weight, src = takeoff_kg, "weighed lines of the take-off"
    b = budget_by_weight(weight, kind, exclude=inq if a.as_new else None)
    return budget_lines(b, weight, src) + ([f"  skid kind: {kind.replace('_', ' ')}"] if kind else [])


def _draft_rfq_items(a, folder: Path, inq: str, pkg: int) -> None:
    """Packages 2-5, 10, 11 in one step: item list -> priced draft, with the past jobs whose RFQ reads alike.
    Item list = the estimator's take-off (--takeoff), else what the RFQ itself lists (often partial)."""
    import pandas as pd
    from .draft_xlsx import write_skid_draft
    from .item_rates import load_library
    from .rfq_bom import need_from_lines, read_bom, to_rows
    from .rfq_draft import read_rfq_folder, skid_need
    from .rfq_text import similar_for
    from .skids import STOCK_ALLOWANCE, load_job_ratios, load_offer_extras, make_skid_draft
    from .takeoff import past_job_lines, write_takeoff
    man = Path(f"data/interim/packages/pkg{pkg}/manifest/manifest_inquiries.csv")
    customer = a.customer
    if not customer and man.is_file():
        m = pd.read_csv(man, dtype=str).set_index("inquiry_id")
        customer = m.loc[inq, "customer"] if inq in m.index else None
    dirs = [Path(f"data/interim/packages/pkg{p}/batch") for p in SKID_LIBRARY[pkg]]
    jobs, lib = load_job_ratios(dirs), load_library(dirs)
    excl = inq if a.as_new else None
    print(f"RFQ {inq} (package {pkg}, {customer or 'customer unknown'}): reading {folder}")
    near, similar = similar_for(inq, folder, jobs, customer=customer, exclude=inq if a.as_new else None)
    print("  past jobs whose RFQ reads most alike:")
    for line in similar or ["none found (no readable customer words)"]:
        print("    " + line)
    budget = [] if a.takeoff else _skid_budget(a, folder, inq, pkg)     # with a take-off: from its weights below
    for line in budget:
        print("  " + line)
    flags = []
    if a.takeoff:
        rows = to_rows(read_bom(Path(a.takeoff), Path(a.takeoff).name))
        need = skid_need(need_from_lines(pd.DataFrame(rows).assign(inquiry_id=inq))) if rows else []
        report = [f"take-off: {Path(a.takeoff).name}, {len(need)} items"]
        if not need:
            raise SystemExit(f"no items read from {a.takeoff}: keep the header row of the take-off sheet")
    elif a.ai:
        # the model's first take-off. Trial 22 Dec: RFQs name equipment and spec, not the pipe metres and steel kg our
        # costing is made of, so the total is NOT a price: the sheet is the estimator's head start
        from .rfq_ai import read_takeoff, takeoff_need
        name = {2: "Process Skids", 3: "Fire Skids", 4: "Headers, Hydrants & CuNi Spools", 5: "Complete Packages",
                10: "Tanks & Vessels", 11: "Other / one-off fabrication"}[pkg]
        r = read_takeoff(folder, inq, name, scans=a.azure)
        all_need = takeoff_need(r.items)
        for n, it in zip(all_need, r.items):
            n["source"] = ("bought-out, supplier quote or free issue? " if n["bought_out"] else "") + \
                f"{it['source'][:40]}: \"{it['quote'][:50]}\"" + (f" - {n['note']}" if n["note"] else "")
        need = [n for n in all_need if not n["bought_out"]]
        report = [f"AI take-off: {len(all_need)} lines ({len(all_need) - len(need)} bought-out), "
                  f"AI cost USD {r.usd:.4f}"] + [f"ask / check: {u}" for u in r.unclear]
        flags = ["AI take-off from the RFQ: fabrication quantities (pipe metres, steel kg) are usually not in an RFQ; "
                 "this total is incomplete until the take-off sheet is completed and priced with --takeoff"] + r.flags
        for line in report:
            print("  " + line)
        # the fabrication groups the AI did not find (fittings, steel, pipe most often) from the closest past job
        best = near.iloc[0] if len(near) else None
        past = past_job_lines(best["job"], best["pkg"]) if best is not None else []
        t = write_takeoff(a.out.parent / "takeoff" / f"{inq}_takeoff.xlsx", inq, all_need,
                          "AI take-off", past, best["job"] if best is not None else None,
                          note="Lines marked bought-out are listed for a supplier quote.",
                          lib=lib, jobs=jobs, pkg=f"pkg{pkg}", exclude=excl, fill_missing=True)
        print(f"  take-off sheet to complete (live estimate + checklist tab): {t}")
        if not need:
            raise SystemExit("only bought-out items found: complete the take-off sheet, then "
                             f"`costing-agent draft-rfq {inq} --takeoff {t}`")
    else:
        r = read_rfq_folder(folder, inq, azure=a.azure, azure_max_pages=a.azure_max_pages, per_set=False)
        report, flags = r.report, [f for f in r.flags if "frame" not in f]
        for line in report:
            print("  " + line)
        if r.azure_pages:
            print(f"  Azure pages used now: {r.azure_pages}")
        need = skid_need(r.need) if not r.need.empty else []
        if need:
            flags.insert(0, "item list taken from the RFQ itself: for skids it is usually partial (valves, "
                            "instruments); price the estimator's take-off with --takeoff for a real total")
        # a take-off sheet to start from: the RFQ's own lines + the closest past job's item list
        best = near.iloc[0] if len(near) else None
        past = past_job_lines(best["job"], best["pkg"]) if best is not None else []
        t = write_takeoff(a.out.parent / "takeoff" / f"{inq}_takeoff.xlsx", inq, need,
                          "customer files", past, best["job"] if best is not None else None,
                          lib=lib, jobs=jobs, pkg=f"pkg{pkg}", exclude=excl, fill_missing=bool(need))
        print(f"  take-off sheet to fill in (live estimate + checklist tab): {t}")
        if not need:
            raise SystemExit("no item list in the RFQ: fill in the take-off sheet, then "
                             f"`costing-agent draft-rfq {inq} --takeoff {t}`")
    # an item list read from the RFQ (or by the AI) names the client's equipment and gives net steel weights;
    # an estimator's take-off holds what we supply, in stock lengths
    from_rfq = not a.takeoff
    extras = load_offer_extras([pkg]) if pkg in (2, 3, 4, 5) else None
    d = make_skid_draft(inq, need, lib, jobs, pkg=f"pkg{pkg}",
                        exclude_job=excl, client_equipment=from_rfq,
                        stock_allowance=STOCK_ALLOWANCE if from_rfq else 0.0, extras=extras)
    d.flags = flags + d.flags
    if a.takeoff:
        budget = _skid_budget(a, folder, inq, pkg, takeoff_kg=d.kg)
        for line in budget:
            print("  " + line)
    path = write_skid_draft(d, a.out / f"{inq}_draft.xlsx",
                            summary={"customer": customer, "files": report, "similar": similar, "budget": budget})
    priced = sum(pl.unit_price is not None for pl in d.lines)
    print(f"\n{path}\n  {len(d.lines)} lines ({priced} priced), material AED {d.material:,.0f}, "
          f"draft total AED {d.final_total:,.0f}, {len(d.flags)} points to check")
    for cat, _rate, amount, _src, _basis in d.costs:
        print(f"    {cat.replace('_', ' '):<45} {amount:>14,.0f}")
    for label, amount, *_ in d.options:
        print(f"    option (not in total): {label:<45} " + (f"{amount:>10,.0f}" if amount else "vendor quote"))


def _draft_rfq_p6(a, folder: Path, inq: str) -> None:
    """Package 6 in one step: the principal's quote found in the inquiry folder -> our price."""
    from .draft_xlsx import write_trade_draft
    from .principal_quote import find_quotes
    from .trading import load_uplifts, make_trade_draft
    print(f"RFQ {inq} (package 6, trading): looking for the principal's quote in {folder}")
    qs = find_quotes(folder)
    for q in qs:
        print(f"  {q.file}: {len(q.lines)} priced lines, {q.currency} {sum(l.total for l in q.lines):,.2f}")
    if not qs:
        raise SystemExit("no principal quote (a file with qty x unit price = total lines) in the folder: ask the "
                         f"principal, then `costing-agent draft {inq} --package 6 --principal <csv>`")
    q = qs[0]
    lines = [{"description": l.description, "qty": l.qty, "uom": l.uom, "principal_price": l.principal_price,
              "currency": l.currency} for l in q.lines]
    fx = {k.upper(): float(v) for k, v in (x.split("=") for x in a.fx)}
    d = make_trade_draft(inq, lines, load_uplifts(Path("data/interim/packages/pkg6/batch")),
                         quote_currency=a.quote_currency, fx=fx, exclude_job=inq if a.as_new else None)
    used = f"principal quote used: {q.file} (latest revision)"
    if len(qs) > 1:
        used += "; others found: " + "; ".join(x.file for x in qs[1:])
    d.flags = [used, "lines read where qty x unit price = line total: check against the quote, and that the "
                     "quoted quantities are the customer's"] + d.flags
    path = write_trade_draft(d, a.out / f"{inq}_draft.xlsx")
    print(f"\n{path}\n  {len(d.lines)} lines from {q.file}, total AED {d.total_aed:,.0f} "
          f"({d.total_aed / d.fx[d.quote_currency]:,.0f} {d.quote_currency}), {len(d.flags)} points to check")


def _draft_rfq_lines(a, folder: Path, inq: str, pkg: int) -> None:
    """Packages 1, 7, 9 in one step: items from the RFQ (or the estimator's corrected item sheet) -> draft.
    Always writes outputs/takeoff/<inquiry>_items.xlsx: what was read, for the estimator to correct."""
    import argparse as _ap
    from .rfq_bom import read_bom
    from .rfq_items import p1_items, p7_items, p9_lines, rfq_lines, write_item_sheet
    print(f"RFQ {inq} (package {pkg}): reading {folder}")
    if a.takeoff:
        rows = [(" ".join(x for x in (ln.description, ln.profile) if x), ln.qty) for ln in
                read_bom(Path(a.takeoff), Path(a.takeoff).name) if ln.description]
        print(f"  item sheet {a.takeoff}: {len(rows)} items")
    elif a.ai:
        from .rfq_ai import item_text, read_rfq
        name = {1: "Enclosures & Shelters", 7: "Windsocks & Poles", 9: "GRP & Sunshades"}[pkg]
        r = read_rfq(folder, inq, name, scans=a.azure)
        if pkg == 1:                     # extras asked in the documents (the model leaves spec clauses out)
            from .rfq_ai import rfq_documents
            a.doc_texts = [t for _l, t in rfq_documents(folder)]
        for label, role in r.documents:
            print(f"  {role.replace('_', ' ')}: {label}")
        notes = [None] * len(r.items)
        if pkg == 1:
            from .rfq_ai import other_package
            for i in r.items:
                if other_package(i):
                    r.flags.append(f"may be package {other_package(i)} work, priced here as an enclosure - "
                                   f"check: {i['description'][:70]}")
        if pkg == 1 and r.items:
            # sizes the text does not give, from the drawing images (26 Dec trial: 12766 Type-4 on page 3 of the GA)
            from .rfq_ai import sizes_from_drawings
            r.items, vi = sizes_from_drawings(folder, inq, r.items)
            r.usd += vi["usd"]
            if vi["pages"]:
                print(f"  drawing images: {vi['pages']} page(s) looked at, {vi['filled']} item size(s) read from them")
            r.unclear += vi["unclear"]
        if pkg == 1:                                    # one missing box size from similar past boxes, flagged
            from .enclosure import load_tabs
            from .rfq_ai import p1_completed
            tabs = load_tabs(Path("data/interim/packages/pkg1/batch"))
            done = [p1_completed(i, tabs) for i in r.items]
            r.items, notes = [d[0] for d in done], [d[1] for d in done]
        found = [(item_text(i, pkg), i["quantity"], f"AI, {i['source']}: \"{i['quote'][:80]}\""
                  + ("" if i["quantity_stated"] or not i["quantity"] else " - quantity likely, CHECK")
                  + (f" - size read from {i['size_source']}, CHECK" if i.get("size_source") else "")
                  + (f" - {n.upper()}" if n else "")) for i, n in zip(r.items, notes)]
        for t in r.flags + [f"ask / check: {u}" for u in r.unclear]:
            print("  ! " + t)
        sheet = write_item_sheet(a.out.parent / "takeoff" / f"{inq}_items.xlsx", inq, pkg, found)
        print(f"  {len(found)} items, AI cost USD {r.usd:.4f}; item sheet to check: {sheet}")
        if not found:
            raise SystemExit("the model found no items: fill in the item sheet, then "
                             f"`costing-agent draft-rfq {inq} --takeoff {sheet}`")
        rows = [(t, q) for t, q, _f in found]
    else:
        lines = rfq_lines(folder)
        if pkg == 1:
            from .generator import material_hint
            fam = next((material_hint(t) for t, _q, _f in lines if material_hint(t)), None)
            found = [(it.label, (it.qty if "1 assumed" not in " ".join(it.flags) else None), "RFQ text")
                     for it in p1_items(lines, family=fam)]
        elif pkg == 7:
            found = [(it.label, it.qty if "1 assumed" not in " ".join(it.flags) else None, "RFQ text")
                     for it in p7_items(lines)]
        else:
            found = [(t, q, "RFQ text") for t, q in p9_lines(lines)]
        sheet = write_item_sheet(a.out.parent / "takeoff" / f"{inq}_items.xlsx", inq, pkg, found)
        print(f"  {len(lines)} lines read from the customer files, {len(found)} items found")
        print(f"  item sheet to check: {sheet}")
        if not found:
            raise SystemExit("no items found in the RFQ: fill in the item sheet, then "
                             f"`costing-agent draft-rfq {inq} --takeoff {sheet}`")
        print("  ! items read line by line from the RFQ: quantity, lighting and scope are often on other lines "
              "(RFQ back-test 21 Dec: drafts mostly too low). Correct the item sheet and re-run with --takeoff.")
        rows = [(t, q) for t, q, _f in found]
    texts = [t + (f" - {q:g} Nos" if q else "") for t, q in rows]
    b = _ap.Namespace(**{**vars(a), "inquiry": inq, "item": texts, "from_offer": False, "from_rfq": False,
                         "batch": Path(f"data/interim/packages/pkg{pkg}/batch")})
    {1: _draft_p1, 7: _draft_p7, 9: _draft_p9}[pkg](b)


def _p1_customer(inq: str) -> str | None:
    import csv as _csv
    f = Path("data/interim/packages/pkg1/manifest/manifest_inquiries.csv")
    if not f.is_file():
        return None
    with open(f, encoding="utf-8-sig") as fh:
        return next((r["customer"] for r in _csv.DictReader(fh) if r["inquiry_id"] == inq), None)


def _draft_p1(a) -> None:
    """Package 1 draft: enclosure items (type, size, qty, material) -> size-based costing."""
    import json
    from .draft_xlsx import write_enclosure_draft
    from .enclosure import item_from_text, load_tabs, make_enclosure_draft
    batch = a.batch if a.batch != Path("data/interim/packages/pkg8/batch") else Path("data/interim/packages/pkg1/batch")
    texts: list[tuple[str, float | None]] = [(t, None) for t in a.item]
    if a.from_offer:
        f = next(iter(sorted((batch / a.inquiry).glob("*.json"))), None)
        offer = json.loads(f.read_text(encoding="utf-8")).get("offer") or {} if f else {}
        texts += [(ln.get("description") or "", ln.get("qty")) for ln in offer.get("items") or []]
    items, skipped = [], []
    if a.from_rfq:
        import csv as _csv
        from .enclosure import items_from_rfq_text, rfq_text_lines
        from .generator import material_hint
        man = batch.parent / "manifest"
        with open(man / "manifest_inquiries.csv", encoding="utf-8-sig") as fh:
            inq = next((r for r in _csv.DictReader(fh) if r["inquiry_id"] == a.inquiry), None)
        if inq is None or not inq.get("local_path"):
            raise SystemExit(f"{a.inquiry} is not in {man}")
        with open(man / "manifest_files.csv", encoding="utf-8-sig") as fh:
            paths = [Path(inq["local_path"]) / r["rel_path"] for r in _csv.DictReader(fh)
                     if r["inquiry_id"] == a.inquiry and r["role"] == "customer_input" and r["ext"] in (".pdf", ".docx")]
        lines = rfq_text_lines(paths)
        fam = next((material_hint(x) for x in lines if material_hint(x)), None)
        items += items_from_rfq_text(lines, family=fam)
        print(f"{len(paths)} customer PDF/Word files, {len(lines)} text lines, {len(items)} enclosure sizes found")
    if not texts and not items:
        raise SystemExit("package 1 needs the enclosures: --item \"<type> <material> L x W x H - n Nos\" (repeat per "
                         "type), --from-rfq (sizes in the customer's text), or --from-offer for a back-test")
    for t, q in texts:
        it = item_from_text(t, qty=q)
        (items if it else skipped).append(it or t)
    if not items:
        raise SystemExit("no size (L x W x H) found in the items given")
    # lines without a box size that ask for testing, design, transport or painting are priced as extras
    from .enclosure import extra_cause
    from .skids import load_offer_extras
    services = [t for t in skipped if extra_cause(t)]
    if not getattr(a, "takeoff", None):  # an estimator's item sheet already says which extras are wanted
        from .enclosure import customer_extras, extras_from_documents
        services += customer_extras(getattr(a, "customer", None) or _p1_customer(a.inquiry), exclude=a.inquiry)
        services += extras_from_documents(getattr(a, "doc_texts", None) or [])
    skipped = [t for t in skipped if not extra_cause(t)]
    # the inquiry's own costing (if any: a past job being re-drafted) never feeds its draft
    d = make_enclosure_draft(a.inquiry, items, load_tabs(batch), exclude_job=a.inquiry, services=services,
                             shares=load_offer_extras([1]))
    d.flags += [f"no size in '{t[:80]}': not priced" for t in skipped]
    path = write_enclosure_draft(d, a.out / f"{a.inquiry}_draft.xlsx")
    print(f"{path}: {len(d.items)} enclosure types, draft total {d.final_total:,.2f}, {len(d.flags)} flags")
    for it in d.items:
        print(f"  {it.type} {it.family} {it.dims} x{it.qty:g}: {it.kg_unit} kg/unit, unit price {it.unit_price}")
    for label, amount, note in d.extras:
        print(f"  extra (in total): {label}: " + (f"{amount:,.0f}" if amount else "quote") + f"  [{note}]")
    for label, amount, note in d.options:
        print(f"  option (not in total): {label}: " + (f"{amount:,.0f}" if amount else "quote") + f"  [{note}]")
    from .rfq_ai import QTY_MISSING
    no_qty = [it for it in d.items if QTY_MISSING in it.flags]
    if no_qty:
        print(f"  QUANTITY NOT FOUND for {len(no_qty)} of {len(d.items)} types: the total counts 1 of each; "
              f"enter the quantities in column I of the draft (yellow rows) and the total follows")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="costing-agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("parse", help="parse one costing workbook (+ offer)")
    p1.add_argument("--costing", required=True, type=Path)
    p1.add_argument("--offer", type=Path)
    p1.add_argument("--out", type=Path, default=Path("data/interim"))
    p2 = sub.add_parser("parse-folder", help="find costing + offer inside an inquiry folder")
    p2.add_argument("folder", type=Path)
    p2.add_argument("--out", type=Path, default=Path("data/interim"))
    p3 = sub.add_parser("manifest", help="inventory workbook + local folders -> manifest CSVs")
    p3.add_argument("--inventory", required=True, type=Path)
    p3.add_argument("--roots", required=True, type=Path, nargs="+", help="folders holding one sub-folder per inquiry")
    p3.add_argument("--package", help="package number prefix of the inventory tab, e.g. 8")
    p3.add_argument("--out", type=Path, default=Path("data/interim/manifest"))
    p3.add_argument("--max-depth", type=int, default=3, help="how deep to look for inquiry folders under a root")
    p4 = sub.add_parser("parse-manifest", help="parse every parse-ready inquiry in a manifest")
    p4.add_argument("manifest", type=Path)
    p4.add_argument("--out", type=Path, default=Path("data/interim/batch"))
    p4.add_argument("--only", nargs="*", help="inquiry ids to parse")
    p5 = sub.add_parser("batch", help="manifest + parse for every package in packages.toml; layout report")
    p5.add_argument("--config", type=Path, default=Path("packages.toml"))
    p5.add_argument("--out", type=Path, default=Path("data/interim/packages"))
    p5.add_argument("--only", nargs="*", help="package numbers, e.g. 1 8")
    p5.add_argument("--no-parse", action="store_true", help="manifests only")
    p6 = sub.add_parser("sp", help="SharePoint (read-only, signs in as you): whoami | sites | drives | ls | pull")
    p6.add_argument("action", choices=["whoami", "sites", "drives", "ls", "pull"])
    p6.add_argument("target", nargs="?", help="sites: search text; drives: site URL; ls/pull: drive id")
    p6.add_argument("path", nargs="?", default="", help="ls/pull: folder path inside the drive")
    p6.add_argument("--dest", type=Path, help="pull: local folder to mirror into")
    p6.add_argument("--dry-run", action="store_true", help="pull: only count files and MB")
    p6.add_argument("--digits", type=int, default=5, help="pull: job folder number length (5 inquiry, 4 order)")
    p6.add_argument("--ids", type=Path, help="pull: text file of job numbers to fetch (others skipped)")
    p6.add_argument("--plan-csv", type=Path, help="pull: write the file list here")
    p6.add_argument("--max-mb", type=float, default=50, help="pull: skip files larger than this")
    p6.add_argument("--reuse-list", action="store_true", help="pull: reuse the file list saved by the last run")
    p6.add_argument("--include", help="pull: only paths matching this regular expression (case ignored)")
    sub.add_parser("ledger", help="this month's Azure spend; with COSTING_LEDGER_ACCOUNT also syncs the cloud ledger")
    pm = sub.add_parser("mail-rfqs", help="find customer RFQ mails for inquiries in a Gmail export (.mbox); saves locally")
    pm.add_argument("mbox", type=Path, help="the .mbox file from Google Takeout (unzipped)")
    pm.add_argument("--inquiries", type=Path, default=Path("outputs/stakeholder/Missing_customer_RFQs_list.csv"),
                    help="CSV with inquiry_id, date (dd/mm/yyyy), customer, subject")
    pm.add_argument("--out", type=Path, default=Path("D:/Costing_sheet/mail_rfqs"), help="folder for the saved mails")
    pm.add_argument("--report", type=Path, default=Path("data/interim/mail_rfq_matches.csv"))
    p7 = sub.add_parser("draft", help="draft costing sheet for one inquiry from its customer need lines")
    p7.add_argument("inquiry")
    p7.add_argument("--need", type=Path, default=Path("data/interim/rfq_need_pkg8_need.csv"))
    p7.add_argument("--batch", type=Path, default=Path("data/interim/packages/pkg8/batch"))
    p7.add_argument("--library", type=Path, default=Path("data/interim/part_library_pkg8.csv"))
    p7.add_argument("--drawings", type=Path, default=Path("data/interim/rfq_drawings_pkg8_drawings.csv"))
    p7.add_argument("--spec-finish", type=Path, default=Path("data/interim/rfq_spec_finish_pkg8.csv"),
                    help="finish sentences of the customer's spec PDFs (scripts/rfq_spec_finish.py)")
    p7.add_argument("--customer")
    p7.add_argument("--out", type=Path, default=Path("outputs/drafts"))
    p7.add_argument("--package", type=int, default=8, help="8 = BOM-based (default); 1 = size-based enclosures; 7 = windsocks/poles (closest past lines); 9 = GRP/sunshades; 6 = trading (principal quote); 2-5, 10, 11 = item list")
    p7.add_argument("--item", action="append", default=[],
                    help="package 1: one enclosure per --item, e.g. \"SS316L insulated panel 1500 x 800 x 1800 - 6 Nos\"")
    p7.add_argument("--from-offer", action="store_true",
                    help="package 1: take the items from the offer that was sent (back-test only)")
    p7.add_argument("--principal", type=Path, help="package 6: the principal's quote as CSV "
                    "(description, qty, uom, price, currency)")
    p7.add_argument("--quote-currency", default="AED", help="package 6: currency of our quote (AED, USD)")
    p7.add_argument("--fx", nargs="*", default=[], help="package 6: today's rates to AED, e.g. EUR=4.05")
    p7.add_argument("--from-costing", action="store_true",
                    help="packages 2-5: take the item list from the past costing's BOQ (back-test only)")
    p7.add_argument("--from-rfq", action="store_true",
                    help="package 1: read enclosure sizes from the customer's PDF/Word text (check the result)")
    p8 = sub.add_parser("draft-rfq", help="RFQ folder -> draft costing in one step (all 11 packages; P6 reads the principal's quote)")
    p8.add_argument("folder", help="the RFQ folder, or an inquiry number cached in --inquiries")
    p8.add_argument("--inquiries", type=Path, default=Path(r"D:\Costing_sheet\sharepoint\Inquiries"))
    p8.add_argument("--sets", nargs="*", default=[],
                    help="frames per drawing: 'part of file name=count', e.g. 4-Module=100 5-Module=100")
    p8.add_argument("--azure", action="store_true",
                    help="read scanned / outlined drawings with Azure Layout (free tier; cached answers cost nothing)")
    p8.add_argument("--ai", action="store_true",
                    help="packages 1, 7, 9: read the RFQ (2-5, 10, 11: first take-off sheet) with the language model on our Azure Foundry (about USD 0.01; "
                         "monthly cap AZURE_FOUNDRY_MONTHLY_CAP_USD, default 25)")
    p8.add_argument("--azure-max-pages", type=int, default=10,
                    help="free-tier pages this run may spend on drawings not read before (default 10)")
    p8.add_argument("--as-new", action="store_true",
                    help="leave this inquiry's own past costing out of the rates (demo / back-test on a past job)")
    p8.add_argument("--package", type=int, help="package number (default: the package the inquiry is filed under; "
                    "8 and 2-5, 10, 11 are read in one step)")
    p8.add_argument("--fx", nargs="*", default=[], help="package 6: today's rates to AED, e.g. EUR=4.05")
    p8.add_argument("--quote-currency", default="AED", help="package 6: currency of our quote (AED, USD)")
    p8.add_argument("--takeoff", type=Path, help="packages 2-5, 8, 10, 11: the estimator's take-off sheet to price "
                    "(a first one is written to outputs/takeoff/<inquiry>_takeoff.xlsx)")
    p8.add_argument("--skid-weight", type=float, help="package 2: fabricated skid weight in kg (all skids) for the "
                    "budget check by weight")
    p8.add_argument("--skid-kind", choices=SKID_KINDS, help="package 2: skid kind for the budget check (default: read "
                    "from the RFQ with --ai)")
    p8.add_argument("--customer", help="customer name (default: from the package manifest)")
    p8.add_argument("--manifest", type=Path, default=Path("data/interim/packages/pkg8/manifest"))
    p8.add_argument("--batch", type=Path, default=Path("data/interim/packages/pkg8/batch"))
    p8.add_argument("--library", type=Path, default=Path("data/interim/part_library_pkg8.csv"))
    p8.add_argument("--out", type=Path, default=Path("outputs/drafts"))
    a = ap.parse_args(argv)
    if a.cmd == "draft-rfq":
        from .shared_ledger import shared_ledgers
        with shared_ledgers():                 # no-op unless COSTING_LEDGER_ACCOUNT is set
            _draft_rfq(a)
        return
    if a.cmd == "ledger":
        from .azure_di import monthly_cap, spent_this_month
        from .shared_ledger import LEDGERS, shared_ledgers
        with shared_ledgers() as shared:
            for p in LEDGERS:
                print(f"{p.name}: USD {spent_this_month(p):.2f} this month")
        import os
        from .foundry import DEFAULT_CAP_USD as _fcap
        fcap = float(os.environ.get("AZURE_FOUNDRY_MONTHLY_CAP_USD") or _fcap)
        print(f"caps: reading (Document Intelligence) USD {monthly_cap():.2f}, language model about USD {fcap:.2f}; "
              + ("shared with the cloud" if shared else
              "local only (set COSTING_LEDGER_ACCOUNT to share with the cloud)"))
        return
    if a.cmd == "draft" and a.package == 1:
        _draft_p1(a)
        return
    if a.cmd == "draft" and a.package == 7:
        _draft_p7(a)
        return
    if a.cmd == "draft" and a.package == 6:
        _draft_p6(a)
        return
    if a.cmd == "draft" and a.package == 9:
        _draft_p9(a)
        return
    if a.cmd == "draft" and a.package in SKID_LIBRARY:
        _draft_skid(a)
        return
    if a.cmd == "draft":
        import pandas as pd
        from .draft_xlsx import write_draft
        from .generator import material_by_job, load_history, load_job_profiles, make_draft
        need = pd.read_csv(a.need, dtype={"part_no": str, "inquiry_id": str})
        need = need[need["inquiry_id"] == a.inquiry]
        if need.empty:
            raise SystemExit(f"no customer need lines for {a.inquiry} in {a.need}")
        drw = pd.read_csv(a.drawings, dtype={"inquiry_id": str}) if a.drawings.is_file() else None
        texts = list(drw.loc[drw["inquiry_id"] == a.inquiry, "finishes"].dropna()) if drw is not None else []
        if a.spec_finish.is_file():
            sp = pd.read_csv(a.spec_finish, dtype={"inquiry_id": str})
            texts += list(sp.loc[sp["inquiry_id"] == a.inquiry, "sentence"].dropna())
        d = make_draft(a.inquiry, need, pd.read_csv(a.library, dtype={"part_no": str}), load_history(a.batch),
                       profiles=load_job_profiles(a.batch), customer=a.customer, rfq_texts=texts,
                       material_jobs=material_by_job(a.batch))
        path = write_draft(d, a.out / f"{a.inquiry}_draft.xlsx")
        print(f"{path}: {len(d.items)} lines, {d.total_kg:,.0f} kg, draft total {d.final_total:,.2f}, {len(d.flags)} flags")
        return
    if a.cmd == "batch":
        from .packages import run_all
        print(*run_all(a.config, a.out, set(a.only) if a.only else None, not a.no_parse), sep=chr(10))
        return
    if a.cmd == "sp":
        from .sharepoint import cli_main
        cli_main(a.action, a.target, a.path, a.dest, a.dry_run, a.digits, a.ids, a.plan_csv, a.max_mb, a.reuse_list,
                 a.include)
        return
    if a.cmd == "mail-rfqs":
        from .mbox_rfqs import scan
        scan(a.mbox, a.inquiries, a.out, a.report)
        return
    if a.cmd == "manifest":
        from .manifest import build_manifest, read_inventory, write_manifest
        inv = read_inventory(a.inventory, a.package)
        rows, files = build_manifest(inv, a.roots, a.max_depth)
        if a.package:   # local folders of other packages are not this package's business
            rows = [r for r in rows if r.package or r.source == "local"]
        pi, pf = write_manifest(rows, files, a.out)
        n = {s: sum(r.source == s for r in rows) for s in ("local", "sharepoint_only", "missing")}
        print(f"{len(rows)} inquiries ({n}); {sum(r.parse_ready for r in rows)} parse-ready; {len(files)} files")
        print(pi, pf, sep=chr(10))
        return
    if a.cmd == "parse-manifest":
        print(parse_manifest(a.manifest, a.out, set(a.only) if a.only else None))
        return
    if a.cmd == "parse":
        print(run(a.costing, a.offer, a.out))
        return
    costing, offers = find_files(a.folder)
    if not costing:
        raise SystemExit(f"no costing workbook found in {a.folder}")
    if len(costing) > 1:
        print(f"note: {len(costing)} costing files found, using {costing[0].name}")
    if len(offers) > 1:
        print(f"note: {len(offers)} offer-like files found, using {offers[0].name}")
    print(run(costing[0], offers[0] if offers else None, a.out))


if __name__ == "__main__":
    main()
