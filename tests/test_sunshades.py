import pandas as pd
import pytest

from costing_agent.sunshades import P9Item, kind_of, price_grp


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
