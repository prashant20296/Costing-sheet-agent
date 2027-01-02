import pytest

from costing_agent.generator import customer_key
from costing_agent.rfq_draft import _sets_for, customer_files, parse_sets


def test_parse_sets():
    assert parse_sets(["4-Module=100", "5-Module = 50"]) == [("4-module", 100.0), ("5-module", 50.0)]
    with pytest.raises(ValueError):
        parse_sets(["4-Module"])


def test_sets_given_then_folder_name_then_one():
    want = parse_sets(["4-Module=100"])
    assert _sets_for(r"RFQ\4-Module Structure.pdf", "x", want) == (100.0, "100 frames, given")
    assert _sets_for(r"GAD\sheet 1.pdf", r"D:\12481\12481_MICHA SOLAR_Solar frame 200 Set", []) == (
        200.0, "200 frames, folder name")
    assert _sets_for("a.pdf", "x", []) == (1.0, "1 frame assumed")


def test_customer_key_joins_spellings():
    assert customer_key("MICHA SOLAR") == customer_key("Micha Solar Middle East") == "micha solar"
    assert customer_key("LEWA MIDDLE EAST FZE") == "lewa"
    assert customer_key("Larsen & Toubro Limited") == "larsen & toubro"
    assert customer_key("TSS4U") == "tss4u"


def test_customer_files_skip_our_own(tmp_path):
    for rel in ["RFQ/drawing.pdf", "RFQ/BOM.xlsx", "PROPOSAL/UEM_1_2026_R0- Costing Sheet.xlsx",
                "R1/UEM_1_2026_R1 - Techno Commercial Proposal.pdf", "notes.txt"]:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    got = sorted(p.relative_to(tmp_path).as_posix() for p in customer_files(tmp_path))
    assert got == ["RFQ/BOM.xlsx", "RFQ/drawing.pdf"]


def test_minority_cost_shown_unpriced():
    from costing_agent.generator import Item, JobProfile, History, build_costs_from_jobs
    items = [Item(line=1, part_no=None, description="UPN80", material="S275JR", family="steel", qty=10,
                  unit_kg=10.0)]
    prof = {j: JobProfile(j, "C", 1000, {"fabrication_labour": 4.0, **({"painting": 4.0} if j == "a" else {})},
                          5.0, None, 10.0, set()) for j in ("a", "b", "c")}
    costs = build_costs_from_jobs(items, History(), prof, ["a", "b", "c"], "same customer")
    paint = [c for c in costs if c.category == "painting"]
    assert len(paint) == 1 and paint[0].amount is None and paint[0].rate == 4.0
    assert "1 of 3 comparable jobs" in paint[0].flags[0]


def test_piping_mto_columns_become_words():
    from costing_agent.rfq_bom import read_rows
    rows = [("Item", "Description", "Size (inch)", "Sch", "Rating", "Material", "Qty", "Unit"),
            (1, "Elbow 90 LR", 2, 40, 150, "A234 WPB", 6, "Nos"),
            (2, "Elbow 90 LR", 4, 40, 150, "A234 WPB", 2, "Nos")]
    lines = read_rows(rows, "mto.xlsx", "MTO")
    assert [l.piping for l in lines] == ['2" SCH 40 150#', '4" SCH 40 150#']


def test_skid_need_keeps_sizes_apart_and_reads_inches():
    import pandas as pd
    from costing_agent.rfq_bom import need_from_lines
    from costing_agent.rfq_draft import skid_need
    L = pd.DataFrame([{"inquiry_id": "1", "file": "f", "sheet": "s", "row": i, "part_no": None, "description": "Pipe",
                       "profile": p, "piping": "SCH 40", "qty": 6.0, "unit": "m", "size_text": None, "block": None,
                       **dict.fromkeys(["material", "length_mm", "width_mm", "thickness_mm", "unit_weight_kg",
                                        "total_weight_kg", "kind"])}
                      for i, p in enumerate(["2", "4"])])
    need = skid_need(need_from_lines(L))
    assert sorted(n["description"] for n in need) == ['Pipe 2" SCH 40', 'Pipe 4" SCH 40']


def test_takeoff_sheet_reads_back(tmp_path):
    import pandas as pd
    from costing_agent.rfq_bom import need_from_lines, read_bom, to_rows
    from costing_agent.rfq_draft import skid_need
    from costing_agent.takeoff import write_takeoff
    past = [{"description": "Ball valve 2\" 150# SS316", "material": "SS316", "qty": 4, "unit": "Nos", "weight_kg": None},
            {"description": "Skid base frame UPN 200", "material": "S275", "qty": None, "unit": None, "weight_kg": 850.0}]
    p = write_takeoff(tmp_path / "t.xlsx", "1", [], "", past, "999")
    need = skid_need(need_from_lines(pd.DataFrame(to_rows(read_bom(p, "t.xlsx"))).assign(inquiry_id="1")))
    got = {n["description"].split(" SS316")[0].split(" S275")[0]: (n["qty"], n["weight_kg"]) for n in need}
    assert got == {'Ball valve 2" 150#': (4.0, None), "Skid base frame UPN 200": (1.0, 850.0)}


def test_takeoff_live_estimate_and_checklist(tmp_path, monkeypatch):
    """Rates and amount formulas per line, summary formulas above the table, missing fabrication groups filled
    from the past job, a Checklist tab - and the sheet still reads back as the same item list."""
    from types import SimpleNamespace

    import openpyxl
    import pandas as pd
    import costing_agent.skids as skids
    from costing_agent.item_rates import PricedLine
    from costing_agent.rfq_bom import need_from_lines, read_bom, to_rows
    from costing_agent.rfq_draft import skid_need
    from costing_agent.takeoff import HEADER_ROW, write_takeoff

    def fake_draft(inq, need, lib, jobs, pkg=None, exclude_job=None, **kw):
        lines = []
        for n in need:
            pl = PricedLine(n["description"], n["qty"], "nos", {}, n.get("weight_kg"))
            if n.get("weight_kg"):
                pl.unit_price, pl.amount, pl.how = 10.0, 10.0 * n["weight_kg"], "AED/kg"
            elif "valve" in n["description"].lower():
                pl.unit_price, pl.amount, pl.how = 500.0, 500.0 * n["qty"], "same key"
            lines.append(pl)
        material = sum(pl.amount or 0 for pl in lines)
        return SimpleNamespace(lines=lines, material=material, final_total=3 * material, costs=[("x", 0, 0, "", "")])

    monkeypatch.setattr(skids, "make_skid_draft", fake_draft)
    rfq = [{"description": "Ball valve 2\" 150# SS316", "qty": 4, "uom": "Nos", "material": "SS316"}]
    past = [{"description": "Gate valve 3\" 150#", "material": None, "qty": 2, "unit": "Nos", "weight_kg": None},
            {"description": "Skid base frame UPN 200", "material": "S275", "qty": None, "unit": None, "weight_kg": 850.0},
            {"description": "Pipe 2\" SCH 40 SS316L", "material": "SS316L", "qty": 12, "unit": "m", "weight_kg": None}]
    p = write_takeoff(tmp_path / "t.xlsx", "1", rfq, "AI", past, "999", lib=pd.DataFrame(), jobs=pd.DataFrame(),
                      pkg="pkg2", fill_missing=True)
    wb = openpyxl.load_workbook(p)
    ws, h = wb["Take-off"], HEADER_ROW
    descs = [ws.cell(r, 2).value for r in range(h + 1, ws.max_row + 1)]
    assert descs == ['Ball valve 2" 150# SS316', "Skid base frame UPN 200", 'Pipe 2" SCH 40 SS316L']  # gate valve: valves found
    assert [ws.cell(h + 1, c).value for c in (12, 13)] == [500.0, "unit"]
    assert [ws.cell(h + 2, c).value for c in (12, 13)] == [10.0, "kg"]
    assert ws.cell(h + 3, 13).value == "not priced" and ws.cell(h + 3, 12).value is None
    assert ws.cell(h + 2, 14).value == f'=IF(L{h + 2}="","",IF(M{h + 2}="kg",I{h + 2},G{h + 2})*L{h + 2})'
    assert ws["N4"].value.startswith("=SUM(N") and ws["N5"].value == 3.0 and ws["N6"].value.endswith("N4*N5)")
    status = {wb["Checklist"].cell(r, 1).value: wb["Checklist"].cell(r, 5).value for r in range(5, 11)}
    assert status["valves"].startswith("from the RFQ") and status["steel"].startswith("copied")
    assert status["fittings"].startswith("MISSING")
    need = skid_need(need_from_lines(pd.DataFrame(to_rows(read_bom(p, "t.xlsx"))).assign(inquiry_id="1")))
    assert len(need) == 3 and {n["weight_kg"] for n in need} == {None, 850.0}
