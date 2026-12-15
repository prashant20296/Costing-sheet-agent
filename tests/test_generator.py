import pandas as pd
import pytest
from openpyxl import load_workbook

from costing_agent.draft_xlsx import write_draft
from costing_agent.generator import (History, JobProfile, Rate, build_costs_from_jobs, build_items,
                                     comparable_jobs, make_draft, material_hint, rfq_finish, rfq_material)
from costing_agent.rules import DEFAULTS

COLS = ["part_no", "description", "material", "qty", "thickness_mm", "length_mm", "width_mm",
        "unit_weight_kg", "kind", "source"]


def _need(rows):
    return pd.DataFrame([dict(zip(COLS, r)) for r in rows])


LIB = pd.DataFrame([{"part_no": "58000001", "material": "S275JR", "best_thick_mm": "20", "blank_size": "0.46 x 0.33",
                     "size_source": "order BOM + allowance", "thick_source": "order BOM", "flag": None,
                     "inquiries": "13369 | 13685", "bom_orders": "2250"}])


def test_items_library_bom_size_and_unknown():
    need = _need([
        ("58000001", "Anchor plate", None, 4, None, None, None, None, "plate", "BOM.xlsx"),
        (None, "Base plate", "S275JR", 2, 10, 300, 200, None, "plate", "BOM.xlsx"),
        (None, "M20 bolt", None, 8, None, None, None, None, "fastener", "BOM.xlsx"),
    ])
    a, b, c = build_items(need, LIB, DEFAULTS)
    assert a.unit_kg == pytest.approx(0.46 * 0.33 * 20 * 7.85, rel=1e-3) and a.source.startswith("part library")
    assert b.blank == pytest.approx((0.31, 0.23)) and b.source.startswith("customer BOM")   # + 10 / 30 mm
    assert c.unit_kg is None and c.bought_out and "bought-out" in c.flags[0]


def test_part_seen_only_in_the_left_out_job_is_unknown():
    lib = LIB.assign(inquiries="13369", bom_orders="")
    need = _need([("58000001", "Anchor plate", None, 4, None, None, None, None, "plate", "x.xlsx")])
    assert build_items(need, lib, DEFAULTS, exclude_job="13369")[0].unit_kg is None


def test_material_precedence_and_ambiguous_ss():
    assert material_hint("Shim plate (6mm), SS AiSi 316") == "stainless"
    assert material_hint("Allu. Solar support") == "aluminium" and material_hint("Anchor plate") is None
    assert rfq_material(_need([(None, "x", None, 1, None, None, None, None, None, "24060 - SS_BOM_47.xlsx")])) is None
    need = _need([("58000001", "Anchor plate", None, 4, None, None, None, None, "plate", "Stainless BOM.xlsx")])
    item = build_items(need, LIB, DEFAULTS, default_family=rfq_material(need))[0]
    assert item.family == "stainless" and any("RFQ says stainless" in f for f in item.flags)


def _profiles():
    mk = lambda j, cust, parts, pk, m: JobProfile(j, cust, 1000, pk, m, None, 10.0, set(parts))
    return {"A": mk("A", "TSS4U", ["58000001"], {"fabrication_labour": 3.0, "galvanizing": 2.0}, 10.0),
            "B": mk("B", "TSS4U", ["58000001"], {"fabrication_labour": 5.0}, 20.0),
            "C": mk("C", "Other", [], {"fabrication_labour": 9.0, "painting": 4.0}, 5.0)}


def test_comparable_jobs_and_costs_per_kg():
    need = _need([("58000001", "Anchor plate", None, 4, None, None, None, None, "plate", "x")])
    jobs, why = comparable_jobs(_profiles(), need, "TSS4U", exclude="A")
    assert jobs == ["B"] and "part numbers" in why
    h = History(material_kg={"steel": Rate(3.0, 10, 2.0, 4.0, 3)})
    items = build_items(need, LIB, DEFAULTS)
    costs = build_costs_from_jobs(items, h, _profiles(), ["A", "B"], why, finish={"painting": "'painted'"})
    by = {c.category: c for c in costs}
    kg = items[0].total_kg
    assert by["material"].amount == pytest.approx(kg * 3.0, rel=1e-3)
    assert by["fabrication_labour"].rate == 4.0 and by["galvanizing"].rate == 1.0   # B had none -> 0 in median
    assert by["painting"].rate == 4.0 and by["painting"].flags                    # RFQ asks, flagged
    assert by["margin"].rate == 15.0


def test_rfq_finish_words():
    assert set(rfq_finish(["galvanising | hdg | painted"])) == {"galvanizing", "painting"}
    assert rfq_finish(["Anchor plate"]) == {}


def test_draft_workbook_has_formulas(tmp_path):
    need = _need([("58000001", "Anchor plate", None, 4, None, None, None, None, "plate", "x"),
                  (None, "M20 bolt", None, 8, None, None, None, None, "fastener", "x")])
    h = History(material_kg={"steel": Rate(3.0, 10, 2.0, 4.0, 3)})
    d = make_draft("99999", need, LIB, h, profiles=_profiles(), customer="TSS4U")
    ws = load_workbook(write_draft(d, tmp_path / "d.xlsx"))["Draft costing"]
    formulas = [c.value for row in ws.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("=")]
    assert any(f.startswith("=SUMIF(") for f in formulas) and any("C" in f and "*D" in f for f in formulas)
    assert "DRAFT" in ws["A1"].value and d.flags


def test_sections_weighed_by_length_and_kg_per_m():
    from costing_agent.generator import section_kg_per_m
    assert section_kg_per_m("angle", "50mm x 50mm x 6mm") == pytest.approx(4.427, abs=0.01)    # (50+50-6)*6
    assert section_kg_per_m("channel", "100mm x 50mm x 6mm") == pytest.approx(8.855, abs=0.01)   # radii ignored: ~5 % low
    assert section_kg_per_m("flat", "50mm x 6mm") == pytest.approx(2.355, abs=0.001)
    assert section_kg_per_m("beam", "UB 203x133x25") == 25
    need = pd.DataFrame([{"part_no": None, "description": "Angle", "material": None, "qty": 500, "unit": "mm",
                          "thickness_mm": 6, "length_mm": None, "width_mm": None, "unit_weight_kg": 2.25,
                          "kind": "angle", "size_text": "50mm x 50mm x 6", "profile": "50mm x 50mm x 6mm"}])
    it = build_items(need, LIB, DEFAULTS)[0]
    assert (it.qty, it.uom) == (0.5, "m") and it.total_kg == pytest.approx(2.21, abs=0.02) and not it.flags


def test_ch_channel_with_misread_length_uses_the_customer_piece_weight():
    from costing_agent.rfq_bom import parse_profile
    assert parse_profile("CH150X75×18")["kind"] == "channel"          # UK channel 150x75, 18 kg/m
    assert parse_profile("CHS 48.3x3.2")["kind"] == "hollow"
    need = _need([(None, "CH150X75×18 [item 1]", "S275JR", 2, None, 150, None, 26.55, "channel", "drawing.pdf")])
    need["size_text"] = "150X75×18"
    (it,) = build_items(need, LIB, DEFAULTS)
    assert it.unit_kg == 26.55 and it.source == "unit weight given in customer BOM"
    assert any("customer weight used" in f for f in it.flags)


def test_customer_material_evidence():
    from costing_agent.generator import customer_material_evidence
    mj = {"100": ("LEWA", False), "101": ("LEWA", False), "102": ("LEWA", True), "103": ("LEWA", True),
          "200": ("TSS4U", False), "201": ("TSS4U", True), "202": ("TSS4U", True), "3": ("X", True), "4": ("X", True)}
    # RFQ wording
    why = customer_material_evidence(["All the Structural Raw materials will be free issued to vendor."], {}, "X", ["1"])
    assert len(why) == 1 and "free issued" in why[0]
    assert customer_material_evidence(["Material shall be supplied by the vendor."], {}, "X", ["1"]) == []
    # customer history: 2 of 3 other LEWA jobs (the job itself left out)
    assert customer_material_evidence([], mj, "lewa", ["3", "4"], exclude="102") == [
        "2 of 3 past lewa jobs priced without material: 100, 101"]
    # one TSS4U job out of three: no sign
    assert customer_material_evidence([], mj, "TSS4U", ["3", "4"]) == []
    # half of the comparable jobs
    assert "2 of 4 comparable jobs" in customer_material_evidence([], mj, None, ["100", "200", "3", "4"])[0]
