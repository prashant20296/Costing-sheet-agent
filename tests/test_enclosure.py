import pandas as pd
import pytest

from costing_agent.enclosure import (EncItem, box_area_m2, item_from_text, items_from_rfq_text, object_type,
                                     parse_dims, parse_qty, price_item, text_similarity)


@pytest.mark.parametrize("text,dims", [
    ("WHCP Panel 1600 (L) x 1000 (W) x 1800+200 mm (H)- 24 Nos.", (1600, 1000, 2000)),
    ("Rack 2200 mm L x 800 mm W x 2200 mm H)- 1 Nos.", (2200, 800, 2200)),
    ("Panel Size: 1000 (L) x 400 (D) x 1800 (H) mm", (1000, 400, 1800)),
    ("LGP Frame: 2000 mm W x 2000 H - 33 Nos.", (2000, 2000, None)),
    ("Size: 650mm(L) x 600mm(D) x 1500mm(H)", (650, 600, 1500)),
    ("Panel 1200 Length x 300 Width x 1000 Height", (1200, 300, 1000)),
    ("Supply of IP65 testing and certification", None),
    ("Channel 5 x 3", None),
])
def test_parse_dims(text, dims):
    assert parse_dims(text) == dims


def test_qty_type_area():
    assert parse_qty("Frame 1210 x 300 x 2100 mm - 11 Nos.") == 11
    assert object_type("3-Sided Shed (2850 mm L)") == "shelter"
    assert object_type("Sampling System Frame") == "frame"
    assert object_type("WHCP Panel Enclosure") == "panel"
    assert object_type("SS316L insulated panel enclosure with canopy") == "panel"
    assert object_type("Panel Enclosure including Accumulator rack") == "panel"
    assert object_type("Accumulator Rack: Size 700 x 700") == "frame"
    assert box_area_m2((1000, 1000, 1000)) == 6.0
    assert box_area_m2((2000, 1000, None)) == 2.0


def _tabs():
    rows = []
    for i, (area, kgm2, pm2, txt) in enumerate([(4, 30, 1500, "panel enclosure insulated"),
                                                 (6, 32, 1400, "panel enclosure insulated"),
                                                 (8, 28, 1300, "panel enclosure insulated"),
                                                 (6, 60, 900, "sampling frame open"),
                                                 (30, 60, 900, "panel enclosure insulated")]):
        rows.append({"job": f"j{i}", "sheet": "R0", "type": "panel" if "panel" in txt else "frame",
                     "family": "stainless", "area_m2": area, "text": txt,
                     "kg_m2": kgm2, "price_m2": pm2, "margin_pct": 10.0, "contingency_pct": None,
                     "kg:material": 20.0, "kg:fabrication_labour": 15.0, "kg:painting": None})
    return pd.DataFrame(rows)


def test_text_similarity():
    s = text_similarity("insulated panel enclosure", ["panel enclosure insulated", "sampling frame open",
                                                      "panel enclosure insulated", "sampling frame open"])
    assert s[0] > 0.8 and s[1] == 0          # same words, other order (word pairs differ)


def test_price_item_nearest_by_size_and_wording():
    it = item_from_text("SS316L insulated Panel enclosure 1000 (L) x 1000 (W) x 1000 (H)", qty=2)
    assert it.family == "stainless" and it.type == "panel"
    price_item(it, _tabs(), exclude="j4")
    assert set(it.refs) == {"j0/R0", "j1/R0", "j2/R0", "j3/R0"}
    # price level: median price/m2 of the 4 refs (1350) x 6 m2 x 2 units
    assert it.check_price_m2 == 1350 and it.unit_price == pytest.approx(1350 * 6, rel=1e-3)
    assert it.kg_m2 == 31 and it.kg_unit == 186
    cats = {c[0]: c for c in it.costs}
    assert "painting" not in cats                         # no past tab had it
    assert cats["margin"][3] == 10.0
    assert cats["material"][4] / cats["fabrication_labour"][4] == pytest.approx(20 / 15, rel=1e-3)


def test_items_from_rfq_text():
    lines = ["Base frame shall be fabricated from folded channel 100 x 50 x 5 mm thick S275JR/A36.",
             "PANEL DIMENSIONS :- 4600MM (W) x 1450MM (D) x 2250MM (H)",
             "Panel dimensions 4600 (W) x 1450 (D) x 2250 (H) mm",          # same size again
             "SRS DIMENSION: 1200 MM (W) x 1700 MM (H) x 900 MM (D)",
             "Dimension 2600x1600",                                        # two sizes only: not a box
             "Drawing no 1234 x 5678 rev 2"]                               # no size word
    its = items_from_rfq_text(lines, family="stainless")
    assert [i.dims for i in its] == [(4600, 1450, 2250), (1200, 1700, 900)]
    assert its[0].qty == 1 and any("quantity not stated" in f for f in its[0].flags)


def test_no_size_is_flagged():
    assert item_from_text("Third party inspection") is None
    it = EncItem("x", "panel", "steel", (None, None, None), 1)
    it.dims = None
    price_item(it, _tabs())
    assert it.flags == ["no size: estimator to price"]


def test_tagged_overall_size_from_drawing_text():
    from costing_agent.enclosure import items_from_rfq_text, parse_dims
    assert parse_dims("500Lx750Wx800H") == (500.0, 750.0, 800.0)
    assert len(items_from_rfq_text(["1600L X 1300W X 2250H"])) == 1        # GA title: no size word needed
    assert items_from_rfq_text(["1200 x 800 x 600"]) == []                  # untagged, no size word: not a box
    assert items_from_rfq_text(["channel 100 x 50 x 5 mm thick"]) == []
