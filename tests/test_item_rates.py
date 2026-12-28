import pandas as pd
import pytest

from costing_agent.item_rates import item_key, material_family, price_one, size_in
from costing_agent.skids import make_skid_draft


@pytest.mark.parametrize("desc,size", [("Flange 3'' sch 40 #150 WNRF", 3), ('Pipe 1-1/2" sch80', 1.5),
                                       ("Ball valve 1/2\" 300#", 0.5), ("Stud bolt M24 x 140", None)])
def test_size(desc, size):
    assert size_in(desc) == size


def test_keys():
    k = item_key("Flange 3'' sch 40 #150 WNRF")
    assert (k["kind"], k["sch"], k["rating"], k["mat"]) == ("flange", "40", "150", "carbon")
    assert item_key("Ball valve 2\" 150# SS316")["sub"] == "ball"
    assert item_key("Plate 10 mm thick")["sub"] == "10mm"
    assert item_key("Blind Flange 6'' #150 RF")["kind"] == "blind"
    assert material_family("ASTM B466, UNS 70600") == "cuni"
    assert material_family("SS316/316L") == "stainless"


def _lib():
    rows = [("a", "Flange 3'' sch 40 #150 WNRF", "flange", 3.0, "40", "150", "carbon", 80.0, None),
            ("b", "Flange 3'' sch 40 #150 WNRF", "flange", 3.0, "40", "150", "carbon", 90.0, None),
            ("c", "Flange 6'' sch 40 #150 WNRF", "flange", 6.0, "40", "150", "carbon", 200.0, None),
            ("a", "Plate 6 mm thick", "plate", None, None, None, "carbon", None, 3.0),
            ("b", "Plate 8 mm thick", "plate", None, None, None, "carbon", None, 3.2)]
    return pd.DataFrame([{"job": j, "pkg": "pkg4", "description": d, "material": None, "uom": "pc", "kind": k,
                          "sub": None, "size_in": s, "sch": sc, "rating": ra, "mat": m, "unit_price": up,
                          "per_kg": pk} for j, d, k, s, sc, ra, m, up, pk in rows])


def test_price_same_key_nearest_size_and_steel():
    lib = _lib()
    p = price_one("Flange 3'' sch40 #150 WNRF", 4, "Nos.", lib)
    assert p.how == "same key" and p.unit_price == 85 and p.amount == 340
    q = price_one("Flange 4'' sch40 #150 WNRF", 1, "Nos.", lib)
    assert q.how == "nearest size" and q.flags
    s = price_one("Plate 10 mm thick", 1, "M2", lib, weight_kg=100)
    assert s.how == "AED/kg" and s.amount == pytest.approx(310)
    assert price_one("Flange 3'' sch40 #150 WNRF", 1, "Nos.", lib, exclude="a").unit_price == 90


def test_skid_draft_adds_ratios_from_similar_jobs():
    jobs = pd.DataFrame([{"job": "a", "pkg": "pkg4", "text": "Flange 3'' Plate", "material": 1000, "final_total": 4000,
                          "ratio_total": 4.0, "r:fabrication_labour": 2.0, "r:margin": 1.0},
                         {"job": "b", "pkg": "pkg4", "text": "Flange 3'' Plate", "material": 900, "final_total": 3600,
                          "ratio_total": 4.0, "r:fabrication_labour": 2.0, "r:margin": 1.0}])
    d = make_skid_draft("x", [{"description": "Flange 3'' sch40 #150 WNRF", "qty": 10, "uom": "Nos."}], _lib(), jobs)
    assert d.material == 850 and d.final_total == pytest.approx(3400)
    assert {c[0] for c in d.costs} == {"fabrication_labour", "margin"}


def test_services_and_per_set_weight():
    from costing_agent.item_rates import kind_of, per_set_weight
    assert kind_of("NDT") == "service" and kind_of("10% DPT") == "service" and kind_of("Painting") == "service"
    assert kind_of("Paint brush holder") != "service" and kind_of("Pipe 2'' sch40") == "pipe"
    assert per_set_weight(76608, 161.28, 20) == pytest.approx(3225.6)      # weight of one set, amount of 20
    assert per_set_weight(3000, 1000, 20) == 1000                           # already the total
    p = price_one("NDT", 3500, None, _lib())
    assert p.unit_price is None and "add-on" in p.flags[0]


def test_skid_add_ons_per_kg_for_steel_item_lists():
    lib = _lib()
    jobs = pd.DataFrame([{"job": j, "pkg": "pkg2", "text": "Plate 6 mm thick", "material": 3000, "final_total": 12000,
                          "ratio_total": 4.0, "kg": 1000, "weighed_share": 1.0, "addon_per_kg": 9.0,
                          "r:fabrication_labour": 3.0, "k:fabrication_labour": 9.0} for j in ("a", "b")])
    d = make_skid_draft("x", [{"description": "Plate 6 mm thick", "qty": 1, "uom": "M2", "weight_kg": 500}], lib, jobs)
    assert d.material == pytest.approx(500 * 3.1) and d.kg == 500
    assert d.costs[0][4] == "per kg" and d.costs[0][2] == pytest.approx(500 * 9.0)


def test_skid_draft_client_equipment_stock_allowance_and_options(tmp_path):
    from costing_agent.draft_xlsx import write_skid_draft
    from costing_agent.skids import is_equipment, load_offer_extras
    assert is_equipment("Dosing pump 2 m3/h") and is_equipment("Pressure gauge 0-10 bar")
    assert not is_equipment("Plate 6 mm thick")
    lib = _lib()
    jobs = pd.DataFrame([{"job": j, "pkg": "pkg2", "text": "Plate 6 mm thick", "material": 3000, "final_total": 12000,
                          "ratio_total": 4.0, "kg": 1000, "weighed_share": 1.0, "addon_per_kg": 9.0,
                          "k:fabrication_labour": 6.0, "k:margin": 3.0} for j in ("a", "b")])
    items = pd.DataFrame([
        {"inquiry_id": j, "total": t, "cause": c}
        for j in ("1", "2", "3") for t, c in ((1000, "costed in a tab"), (100, "testing / certification"))])
    items.to_csv(tmp_path / "offer_costing_gap_pkg2_items.csv", index=False)
    extras = load_offer_extras([2], root=tmp_path)
    assert extras.iloc[0]["pct_median"] == pytest.approx(0.1) and extras.iloc[0]["jobs"] == 3
    need = [{"description": "Plate 6 mm thick", "qty": 1, "uom": "M2", "weight_kg": 500},
            {"description": "Dosing pump 2 m3/h", "qty": 2, "uom": "Nos"}]
    d = make_skid_draft("x", need, lib, jobs, client_equipment=True, stock_allowance=0.1, extras=extras)
    assert len(d.lines) == 1 and len(d.excluded) == 1 and d.kg == pytest.approx(550)
    assert any("client-supplied" in f for f in d.flags)
    # testing: the estimator's rates (26 Dec) per unit, the certification from a vendor quote
    assert [o[1] for o in d.options] == [9500.0, None]
    d3 = make_skid_draft("x", need, lib, jobs, client_equipment=True, extras=extras, units=3)
    assert d3.options[0][1] == 28500.0
    write_skid_draft(d, tmp_path / "x.xlsx")
    plain = make_skid_draft("x", need, lib, jobs)
    assert len(plain.lines) == 2 and not plain.excluded and not plain.options


def test_options_without_estimator_rate_keep_past_offer_share(tmp_path):
    from costing_agent.skids import load_offer_extras
    items = pd.DataFrame([{"inquiry_id": j, "total": t, "cause": c} for j in ("1", "2", "3")
                          for t, c in ((1000, "costed in a tab"), (100, "tubing / piping supply"))])
    items.to_csv(tmp_path / "offer_costing_gap_pkg2_items.csv", index=False)
    jobs = pd.DataFrame([{"job": j, "pkg": "pkg2", "text": "Plate 6 mm thick", "material": 3000, "final_total": 12000,
                          "ratio_total": 4.0, "kg": 1000, "weighed_share": 1.0, "addon_per_kg": 9.0,
                          "k:fabrication_labour": 9.0} for j in ("a", "b")])
    d = make_skid_draft("x", [{"description": "Plate 6 mm thick", "qty": 1, "uom": "M2", "weight_kg": 500}], _lib(),
                        jobs, extras=load_offer_extras([2], root=tmp_path))
    assert d.options[0][3] == pytest.approx(0.1) and d.options[0][1] == pytest.approx(0.1 * d.final_total, abs=1)
