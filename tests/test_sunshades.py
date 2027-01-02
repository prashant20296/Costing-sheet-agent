import pandas as pd
import pytest

from costing_agent.sunshades import P9Item, kind_of, price_grp, scope_of


def test_kind():
    assert kind_of("For LT_400W x 300D x 100H mm") == "grp"            # sized, no steel product: GRP
    assert kind_of("GRP Analyzer House 4500 x 3000 x 2800") == "grp"
    assert kind_of("Supply of rack with canopy 1820 x 800 x 2100") == "steel"
    assert kind_of("3-Sided Shed (1850 mm L x 1500 mm W x 2100 mm H)") == "steel"
    assert kind_of("100% PMI without carbon content") == "service"


def _grp():
    rows = [("a", "Typical 1_400(W) x 400(D) x 150(H) mm", 0.56, 170, 2.2),
            ("b", "Typical 2_350(W) x 350(D) x 150(H) mm", 0.46, 180, 4.0),
            ("c", "GDF sunshades_320(W) x 300(D) x 100(H) mm", 0.32, 240, 1.6),
            ("d", "Typical 1_550(W) x 400(D) x 200(H) mm", 0.82, 175, 3.0)]
    return pd.DataFrame([{"job": j, "sheet": "T", "text": t, "area_m2": a, "moulder_m2": m, "moulder_unit": m * a,
                          "sell_unit": m * a * x, "markup": x} for j, t, a, m, x in rows])


def _item(area, label="GRP sunshade 400 x 400 x 150 mm"):
    return P9Item(label=label, qty=10, kind="grp", area_m2=area)


def test_moulder_price_times_markup_of_nearest_sizes():
    it = price_grp(_item(0.5), _grp())
    # nearest by size: 0.46 (b), 0.56 (a), 0.32 (c) -> moulder 180/m2, markup 2.2
    assert it.moulder_unit == pytest.approx(90) and it.markup == pytest.approx(2.2)
    assert it.unit_price == pytest.approx(198)
    assert sum(c[4] for c in it.costs) == pytest.approx(1980)


def test_grp_only_scope_and_too_large():
    it = price_grp(_item(0.5, "GRP sunshade 400 x 400 x 150 mm (Only GRP portion)"), _grp())
    assert it.markup == pytest.approx(1.6)
    big = price_grp(_item(5.0), _grp())
    assert big.unit_price is None and any("not priced" in f for f in big.flags)


def _offers():
    rows = [("e", "GRP sunshade 800W x 400D x 300H", 1.4, "plain", 500), ("f", "GRP sunshade 2200W x 400D", 3.3, "plain", 1100),
            ("g", "GRP cabinet self-standing steel support", 2.0, "mount", 650),
            ("h", "GRP cabinet steel leg support", 2.6, "mount", 750),
            ("i", "Supply of material of FRP sunshade cover", 7.0, "only", 1150),
            ("j", "GRP sunshade cover 1115 x 700", 7.4, "plain", 4500)]
    return pd.DataFrame([{"job": j, "text": t, "area_m2": a, "scope": sc, "sell_unit": u} for j, t, a, sc, u in rows])


def test_large_grp_priced_from_offer_lines_and_far_too_large_left_out():
    it = price_grp(_item(5.0), _grp(), offers=_offers())
    assert it.unit_price and it.unit_price > 0 and it.costs[0][0] == "grp_item_from_past_offers"
    assert any("past offer lines" in f for f in it.flags)
    huge = price_grp(_item(69.0, "GRP Analyzer House 4500 x 3000 x 2800"), _grp(), offers=_offers())
    assert huge.unit_price is None and any("not priced" in f for f in huge.flags)
    # without offer lines the old rule stands: not priced
    assert price_grp(_item(5.0), _grp()).unit_price is None


def test_scope_and_steel_shelter():
    assert scope_of("MCP sunshades 260 x 250 x 100 (Only GRP portion)") == "only"
    assert scope_of("Junction Box 350 x 350 x 150 Sunshade GRP Mounting accessories") == "mount"
    assert scope_of("For LT_400W x 300D x 100H mm") == "plain"
    assert kind_of("3-Sided shelter 1600 x 1900 x 2200 with sunshade") == "steel"
    assert kind_of("3-Sided shelter 1600 x 1900 x 2200, shelter wall GRP 4mm") == "grp"
