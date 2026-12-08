import pandas as pd
import pytest

from costing_agent.generator import build_items
from costing_agent.rules import DEFAULTS
from costing_agent.steel_tables import standard_kg_per_m

LIB = pd.DataFrame(columns=["part_no"])


@pytest.mark.parametrize("text,kg", [
    ("BEAM, HEB 100, EN 10025-1/2, S275JR", 20.4),
    ("CHANNEL, UPN 140, EN 10025-1/2, S275JR", 16.0),
    ("IPE200", 22.4),
    ('2", PIPE, SMLS, SCH. 40, BEVEL END, ASTM A106 GR. B', 5.44),
    ('1.5", PIPE, SMLS, SCH. 40, PLAIN END', 4.05),
    ('1-1/4" PIPE SCH 80', 4.47),
    ("ROD, DIA. 20, EN 10025-1/2, S275JR", 2.466),
])
def test_standard_sections(text, kg):
    assert standard_kg_per_m(text)[0] == pytest.approx(kg, abs=0.01)


def test_not_standard():
    assert standard_kg_per_m("Anchor plate (16 mm)") is None
    assert standard_kg_per_m("PIPE 7 inch SCH 160") is None          # not in the tables: no guess


def _need(rows):
    cols = ["part_no", "description", "material", "qty", "unit", "thickness_mm", "length_mm", "width_mm",
            "unit_weight_kg", "kind", "size_text"]
    return pd.DataFrame([dict(zip(cols, r)) for r in rows])


def test_items_from_tables_area_sets_and_notes():
    need = _need([
        ("085435.1090", "BEAM, HEB 100, EN 10025-1/2, S275JR", None, 355, "Mtr.", None, None, None, None, "beam", "HEB 100,"),
        ("085569.1087", "PLATE 3 THK, ASTM A240 GR. 316/316L", None, 109.8, "sqm", None, None, None, None, "plate", None),
        ("5600023", "Strut profile 41x41x1.5mm L=1200mm", None, 332, None, 1.5, None, None, None, "plate", "41x41x1.5"),
        ("5690700", "Junction box set (Spelsberg Abox-i-160-16)", None, 4, None, None, None, None, None, None, None),
        ("071392.1085", '2", FLG, WNRF 150LB SCH.40S, ASTM A182', None, 66, "Nos.", None, None, None, None, None, None),
        ("DOC0100", "Material Certificate EN 10204-3.1", None, None, None, None, None, None, None, None, None),
    ])
    beam, plate, strut, box, flange, doc = build_items(need, LIB, DEFAULTS)
    assert (beam.uom, beam.unit_kg, beam.total_kg) == ("m", 20.4, pytest.approx(355 * 20.4))
    assert plate.family == "stainless" and plate.uom == "m2" and plate.unit_kg == pytest.approx(3 * 7.95)
    assert strut.unit_kg == pytest.approx(1.2 * (41 + 82 + 18) * 1.5 * 7.85 / 1000, rel=1e-3) and strut.flags
    assert box.bought_out and flange.bought_out
    assert doc.info and doc.unit_kg is None
