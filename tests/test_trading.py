import pandas as pd
import pytest

from costing_agent.trading import make_trade_draft


def _uplifts():
    return pd.DataFrame([{"job": "a", "currency": "EUR", "quoted_currency": "AED", "lines": 5, "uplift": 1.2},
                         {"job": "b", "currency": "EUR", "quoted_currency": "USD", "lines": 5, "uplift": 1.4},
                         {"job": "c", "currency": "USD", "quoted_currency": "USD", "lines": 5, "uplift": 1.21}])


def test_principal_price_times_fx_and_uplift():
    d = make_trade_draft("x", [{"description": "Pipe 4in CuNi", "qty": 10, "principal_price": 100, "currency": "EUR"}],
                         _uplifts(), fx={"EUR": 4.05})
    line = d.lines[0]
    assert line.uplift == pytest.approx(1.3) and line.unit_price_aed == pytest.approx(100 * 4.05 * 1.3)
    assert d.total_aed == pytest.approx(10 * 100 * 4.05 * 1.3)
    assert any("day's rate" in f for f in d.flags)


def test_own_job_excluded_missing_price_flagged():
    d = make_trade_draft("c", [{"description": "Valve", "qty": 1, "principal_price": 50, "currency": "USD"},
                               {"description": "Tee", "qty": 2, "principal_price": None, "currency": "EUR"}],
                         _uplifts(), exclude_job="c")
    assert any("no past trading job in USD" in f for f in d.lines[0].flags)       # c was the only USD job
    assert d.lines[1].unit_price_aed is None and "ask the principal" in d.lines[1].flags[0]
