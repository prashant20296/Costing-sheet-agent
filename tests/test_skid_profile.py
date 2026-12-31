from costing_agent.skid_profile import Profile, analogue_price, distance, main_skid, spread


def skid(kind="chemical_injection_or_dosing", pumps=2, material="stainless_steel", L=None, W=None, qty=1,
         equipment="client", line=1.0):
    return {"name": "skid", "quantity": qty, "kind": kind, "pumps_per_skid": pumps, "material": material,
            "max_line_size_inch": line, "length_m": L, "width_m": W, "height_m": None, "has_tank": False,
            "tank_volume_m3": None, "equipment_by": equipment, "quote": "skid"}


def test_alike_skids_are_closer():
    a = skid()
    assert distance(a, skid()) < distance(a, skid(kind="metering_or_analyser"))
    assert distance(a, skid(pumps=3)) < distance(a, skid(pumps=8))
    assert distance(a, skid()) < distance(a, skid(equipment="uem"))


def test_main_skid_is_the_one_with_most_pumps():
    p = Profile("1", skids=[skid(pumps=1), skid(pumps=4)])
    assert main_skid(p)["pumps_per_skid"] == 4


def test_price_per_skid_times_count_and_own_job_left_out():
    past = [(Profile("A", skids=[skid(qty=2)]), 200_000.0),       # 100k a skid
            (Profile("B", skids=[skid()]), 100_000.0),
            (Profile("C", skids=[skid()]), 120_000.0),
            (Profile("ME", skids=[skid()]), 9_999_999.0)]         # its own offer must never count
    me = Profile("ME", skids=[skid(qty=3)])
    a = analogue_price(me, past, exclude="ME")
    assert a.per_skid == 100_000.0
    assert a.total == 300_000.0
    assert "ME" not in [n[0] for n in a.neighbours]


def test_bigger_skid_scales_by_six_tenths_rule():
    past = [(Profile("A", skids=[skid(L=2, W=1)]), 100_000.0)]
    a = analogue_price(Profile("X", skids=[skid(L=4, W=2)]), past, k=1)
    assert round(a.per_skid) == round(100_000 * 4 ** 0.6)


def test_no_skid_read_gives_no_price():
    a = analogue_price(Profile("X"), [(Profile("A", skids=[skid()]), 1.0)])
    assert a.total is None and spread(a) is None


def _rates():
    import pandas as pd
    return pd.DataFrame({"inquiry_id": ["1", "2", "3", "4"],
                         "kind": ["hydraulic_power_unit", "hydraulic_power_unit", "other", "other"],
                         "weight_kg": [1000, 1000, 1000, 1000], "final_total": [30000, 40000, 10000, 20000],
                         "rate_per_kg": [30.0, 40.0, 10.0, 20.0]})


def test_budget_uses_same_kind_rates():
    from costing_agent.skid_profile import budget_by_weight
    b = budget_by_weight(2000, "hydraulic_power_unit", rates=_rates())
    assert b.rate == 35.0 and b.total == 70000 and b.low < b.total < b.high
    assert "2 past hydraulic power unit jobs" in b.basis


def test_budget_falls_back_to_all_jobs_and_leaves_own_job_out():
    from costing_agent.skid_profile import budget_by_weight
    b = budget_by_weight(1000, "metering_or_analyser", rates=_rates())
    assert b.rate == 25.0 and "all 4" in b.basis
    b = budget_by_weight(1000, "hydraulic_power_unit", rates=_rates(), exclude="1")   # 1 left of the kind
    assert "all 3" in b.basis


def test_no_weight_no_budget_and_says_so():
    from costing_agent.skid_profile import budget_by_weight, budget_lines
    assert budget_by_weight(0, "other", rates=_rates()) is None
    assert "no skid weight" in budget_lines(None, None, "")[0]
