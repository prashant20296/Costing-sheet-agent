import pytest

from costing_agent.orders import bom_values
from costing_agent.rules import DEFAULTS, blank_from_net, fmt_size, load_rules, net_from_blank, parse_size


def test_parse_and_format_size():
    assert parse_size("0.41 x 2.54") == (2.54, 0.41)
    assert parse_size("1.0 | 6.0") is None and parse_size(None) is None
    assert fmt_size((2.54, 0.41)) == "2.54 x 0.41" and fmt_size(None) == ""


def test_allowance_round_trip():
    r = DEFAULTS
    b = blank_from_net((0.45, 0.30), r)
    assert b == pytest.approx((0.46, 0.33))
    assert net_from_blank(b, r) == pytest.approx((0.45, 0.30))
    assert net_from_blank((0.005, 0.01), r) == (0.0, 0.0)        # never negative


def test_rules_file_overrides_defaults(tmp_path):
    f = tmp_path / "r.toml"
    f.write_text("[plate]\nallow_length_mm = 5\nallow_width_mm = 25\n", encoding="utf-8")
    assert load_rules(f)["plate"]["allow_width_mm"] == 25
    assert load_rules(tmp_path / "none.toml") == DEFAULTS


@pytest.mark.parametrize("row,part,thick,size", [
    ("2 | Vertical stand low (6 mm) | 58000002 | 24 | 0 | 24", "58000002", 6.0, None),
    ("20 | Shim plate 2x Ø 22 mm (6mm), SS AiSi 316 | 58000020 | 78", "58000020", 6.0, None),
    ("1 | 58000001 | 58000001 | Anchor plate | 0.3 | 0.45 | 20 | 4 | 4", "58000001", 20.0, (0.45, 0.3)),
    ("17 | Module Mounting Profile | 58000028 | 5 | 0 | 0", "58000028", None, None),
])
def test_bom_values(row, part, thick, size):
    assert bom_values(row, part) == (thick, size)
