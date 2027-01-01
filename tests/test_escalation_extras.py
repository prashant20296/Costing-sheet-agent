from datetime import date

import pandas as pd

from costing_agent import rules
from costing_agent.enclosure import customer_extras, extras_from_documents, price_extras


def test_escalation_compounds_monthly_and_unknown_job_is_one(monkeypatch):
    monkeypatch.setattr(rules, "_DATES", {"A": date(2025, 1, 1)})
    f = rules.escalation("A", to=date(2026, 1, 1), rate=0.005)
    assert abs(f - 1.005 ** (365 / 30.4375)) < 1e-9
    assert rules.escalation("unknown job", to=date(2026, 1, 1), rate=0.005) == 1.0
    f_back = rules.escalation("A", to=date(2024, 1, 1), rate=0.005)         # a newer price brought back
    assert abs(f_back - 1.005 ** (-366 / 30.4375)) < 1e-9


def test_rate_from_env_overrides(monkeypatch):
    monkeypatch.setenv("COSTING_ESCALATION", "0.0025")
    assert rules.escalation_rate() == 0.0025


def test_to_job_date_scales_totals_and_unit_prices(monkeypatch):
    monkeypatch.setattr(rules, "_DATES", {"J": date(2000, 1, 1)})
    monkeypatch.setenv("COSTING_ESCALATION", "0.01")

    class It:
        unit_price = 100.0

    class D:
        final_total, material, items, lines = 1000.0, 400.0, [It()], []
    d = D()
    k = rules.to_job_date(d, "J")
    assert k < 1 and abs(d.final_total - 1000 * k) < 1e-6 and abs(d.items[0].unit_price - 100 * k) < 1e-6


def test_extras_rate_share_and_option():
    shares = pd.DataFrame({"cause": ["testing / certification", "painting / coating"],
                           "pct_median": [0.05, 0.13]})
    ex, opt = price_extras(["Load test as per DNV 2.7-1", "IP66 test witnessed", "Painting system per spec"],
                           100_000, shares)
    assert ("Load testing", 9500.0) in [(e[0], e[1]) for e in ex]
    assert any(e[0].startswith("Ingress") and e[1] == 5000 for e in ex)
    assert opt and opt[0][0].startswith("Painting") and opt[0][1] == 13000


def test_documents_need_test_words_not_just_a_rating():
    assert extras_from_documents(["Enclosure rated IP66, SS316L"]) == []
    hits = extras_from_documents(["Enclosure rated IP66; IP66 type test by third party required"])
    assert hits and hits[0].startswith("Ingress")


def test_customer_habit(tmp_path):
    gap = tmp_path / "gap.csv"
    man = tmp_path / "man.csv"
    pd.DataFrame({"inquiry_id": ["1", "1", "2", "3"],
                  "cause": ["testing / certification", "other", "testing / certification", "other"]}).to_csv(gap, index=False)
    pd.DataFrame({"inquiry_id": ["1", "2", "3", "4"], "customer": ["ACME LLC", "Acme L.L.C.", "ACME", "Other"]}
                 ).to_csv(man, index=False)
    assert customer_extras("ACME", exclude="4", gap_items=gap, manifest=man)            # 2 of 3 jobs tested
    assert customer_extras("ACME", exclude="1", gap_items=gap, manifest=man)            # 1 of 2 = half: yes
    assert customer_extras("ACME", exclude="1", gap_items=gap, manifest=man, share=0.6) == []
    assert customer_extras("Other", gap_items=gap, manifest=man) == []                 # no past jobs


def test_blank_quantity_is_flagged_not_hidden():
    from costing_agent.rfq_ai import QTY_CHECK, QTY_MISSING, p1_item, qty_flags
    base = {"description": "panel SS316 800 x 600 x 300 mm", "kind": "enclosure", "material": "SS316",
            "illuminated": None, "height_m": None, "length_mm": 800, "width_mm": 600, "height_mm": 300}
    assert qty_flags({**base, "quantity": None, "quantity_stated": False}) == [QTY_MISSING]
    assert qty_flags({**base, "quantity": 4, "quantity_stated": False}) == [QTY_CHECK]
    assert qty_flags({**base, "quantity": 4, "quantity_stated": True}) == []
    e = p1_item({**base, "quantity": None, "quantity_stated": False})
    assert e.qty == 1 and QTY_MISSING in e.flags


def test_steel_index_interpolates_and_is_flat_outside(monkeypatch):
    monkeypatch.setenv("COSTING_ESCALATION", "0.01")
    monkeypatch.setattr(rules, "_STEEL", [(date(2024, 1, 1), 2.0), (date(2024, 7, 1), 3.0)])
    assert abs(rules.steel_index(date(2024, 4, 1)) - 2.0 - 91 / 182) < 1e-9
    after = rules.steel_index(date(2025, 7, 1))
    assert abs(after - 3.0 * 1.01 ** rules.months_between(date(2024, 7, 1), date(2025, 7, 1))) < 1e-9
    assert rules.steel_index(date(2023, 1, 1)) < 2.0


def test_steel_escalation_only_when_on_and_price_date(monkeypatch):
    monkeypatch.setenv("COSTING_ESCALATION", "0.01")
    monkeypatch.setattr(rules, "_DATES", {"J": date(2024, 1, 1)})
    monkeypatch.setattr(rules, "_STEEL", [(date(2024, 1, 1), 2.0), (date(2024, 7, 1), 3.0)])
    monkeypatch.setenv("COSTING_STEEL_INDEX", "0")
    rules.set_price_date(date(2024, 7, 1))
    try:
        assert rules.steel_escalation("J") == rules.escalation("J")
        monkeypatch.setenv("COSTING_STEEL_INDEX", "1")
        assert abs(rules.steel_escalation("J") - 1.5) < 1e-9
        rules.set_price_date(date(2024, 1, 1))
        assert rules.escalation("J") == 1.0
    finally:
        rules.set_price_date(None)
