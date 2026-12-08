from costing_agent.parse_trading import parse_trading_sheet
from test_parse_buildup import _rows


def _sheet(landed=True, quoted_hdr="QUOTED($)"):
    hdr = {"A": "cunova Material Description", "C": "Qty. / mtr. / pcs.", "D": "EURO / mtr. / pc.",
           "E": "EURO total", "H": quoted_hdr, "I": "AMT.($)"}
    if landed:
        hdr.update({"F": "LANDED(USD)", "G": "LANDED AMOUNT"})
    spec = {1: hdr}
    for r, (q, eur) in enumerate([(18009, 39.97), (3437, 51.60), (1522, 61.04)], start=2):
        land = round(eur * 1.15, 4)
        quote = round((land if landed else eur) * 1.12, 4)
        row = {"A": f"pipe {r}", "C": q, "D": eur, "E": q * eur, "H": quote, "I": q * quote}
        if landed:
            row.update({"F": land, "G": q * land})
        spec[r] = row
    return _rows(spec)


def test_trading_chain_factors_and_currencies():
    sc = parse_trading_sheet("COSTING", _sheet())
    assert sc.layout == "trading" and len(sc.boq) == 3
    b = sc.boq[0]
    assert (b.currency, b.quoted_currency, b.supplier_unit_cost) == ("EUR", "USD", 39.97)
    assert sc.totals["landing_factor"] == 1.15 and sc.totals["markup_pct"] == 12.0
    assert sc.final_total == sum(x.amount for x in sc.boq)


def test_mixed_currency_without_landed_is_not_a_markup():
    sc = parse_trading_sheet("COSTING", _sheet(landed=False))
    assert "markup_pct" not in sc.totals and sc.totals["price_factor_incl_fx"] == 1.12


def test_not_trading_without_price_columns():
    spec = {1: {"A": "Description", "B": "Qty"}, 2: {"A": "x", "B": 1}, 3: {"A": "y", "B": 2}}
    assert parse_trading_sheet("S", _rows(spec)).layout == "other"
