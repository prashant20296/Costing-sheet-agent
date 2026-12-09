import pandas as pd
import pytest

from costing_agent.poles import family_of, item_from_text, kind_of, lit_of, parse_height, price_line


@pytest.mark.parametrize("text,h", [
    ("Windsock Pole 10-Meter Height", 10), ("Windsock -06 Mtr", 6), ("6 MTR Height Tilt Down Pole", 6),
    ("Windsock assembly 5 -Meter Height", 5), ("3m Tilt-down Pole", 3), ("Size: 347 mm (L)", None),
])
def test_height(text, h):
    assert parse_height(text) == h


def test_features():
    assert lit_of("Windsock Pole: Non- Illuminated type") is False
    assert lit_of("Illuminated type: Collapsible Windsock Pole") is True
    assert lit_of("Option-I Without light arrangement") is False
    assert kind_of("Structural calculation of windsock pole") == "service"
    assert kind_of("HDG CCTV tilt-down pole 6 m") == "pole"
    assert family_of("Windsock assembly SS316 10 m") == "stainless"
    assert family_of("Aluminum Tilting Pole") == "aluminium"


def _refs():
    rows = [("j1", "Windsock pole 10 m HDG non-illuminated", 10, False, 9000, "T1", 0.6, 0.4),
            ("j2", "Windsock pole 10 m HDG non-illuminated", 10, False, 9400, None, None, None),
            ("j3", "Windsock pole 5 m HDG non-illuminated", 5, False, 7000, "T1", 0.5, 0.5),
            ("j4", "Windsock pole 10 m HDG illuminated", 10, True, 25000, None, None, None),
            ("j5", "Structural calculation of windsock pole", None, False, 5000, None, None, None)]
    return pd.DataFrame([{"job": j, "text": t, "height_m": h, "kind": kind_of(t), "family": "steel", "lit": lit,
                          "qty": 1, "rate": r, "tab": tab, "kg_unit": 500.0 if tab else None,
                          "share:fabrication_labour": a, "share:material": b}
                         for j, t, h, lit, r, tab, a, b in rows])


def test_price_from_closest_lines_with_height_scaling():
    it = item_from_text("Windsock pole 10 m HDG non-illuminated - 4 Nos", qty=4)
    price_line(it, _refs())
    # nearest: j1, j2 (10 m) and j3 (5 m scaled by (10/5)**0.5); j4 is lit, j5 a service
    assert it.unit_price == 9400                 # median of 9000, 9400, 7000 x 1.414 = 9899
    shares = {c[0]: c[1] for c in it.costs}
    assert shares == {"fabrication_labour": pytest.approx(0.55), "material": pytest.approx(0.45)}
    assert sum(c[2] for c in it.costs) == pytest.approx(4 * 9400)


def test_own_job_excluded_and_no_breakdown_flagged():
    it = item_from_text("Windsock pole 10 m HDG illuminated", qty=1)
    price_line(it, _refs(), exclude="j4")
    assert it.unit_price is not None and not any("j4" in r for r in it.refs)
    it2 = item_from_text("Windsock pole 10 m HDG illuminated", qty=1)
    price_line(it2, _refs()[lambda d: d["tab"].isna()])
    assert any("no costing breakdown" in f for f in it2.flags)
