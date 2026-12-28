from costing_agent.parse_costing import parse_sheet
from tests.test_parse_buildup import _rows

# 11790 'Skid 3.5 x 2.5 mtr': weight list, then a build-up under a 'Trotal Price' header
SKID = {
    3: {"B": "#", "C": "Item Description", "D": "Materials", "I": "Total Qty.", "J": "Unit", "K": "Unit Weight in Kgs",
        "L": "Total Weight in Kg"},
    4: {"B": 1, "C": "UPN 240", "D": "S275JR", "I": 108.8, "J": "Mtr.", "K": 33.2, "L": (3612.16, "=I4*K4")},
    5: {"B": "TOTAL MATERIAL WEIGHT", "L": (3612.16, "=SUM(L4:L4)")},
    7: {"B": "#", "C": "Description", "I": "Unit", "J": "Qty", "K": "Unit price", "L": "Trotal Price"},
    8: {"B": 1, "C": "Materail", "I": "Kg", "J": 3612.16, "K": 3.3, "L": (11920.13, "=J8*K8")},
    9: {"B": 2, "C": "Manhour", "I": "hrs", "J": 100, "K": 40, "L": (4000, "=J9*K9")},
    10: {"K": "Total", "L": (15920.13, "=SUM(L8:L9)")},
    11: {"K": "Grand total with Margin", "L": (16716.14, "=L10*1.05")},
}

# 13734 'Sheet1': abbreviated price columns the parser does not map, a 'Grand total' row at the end
ABBREV = {
    3: {"B": "ITEM NO.", "C": "DESCRIPTION", "G": "Weight in KGS", "J": "Price AED", "L": "U.P", "M": "T.P"},
    4: {"B": "S-16", "C": "L 40 x 40 x 5", "G": 6.15, "J": 48.71, "L": 3.5, "M": 47.36},
    40: {"C": "Total price in AED", "G": 92927.16},
    41: {"C": "Margin 10%", "G": 9292.72},
    42: {"C": "Grand total ", "G": (102219.87, "=G40+G41")},
}


def test_trotal_price_header_reads_the_build_up():
    sc = parse_sheet("Skid 3.5 x 2.5 mtr", _rows(SKID))
    assert round(sc.final_total, 2) == 16716.14


def test_grand_total_label_when_columns_are_not_read():
    sc = parse_sheet("Sheet1", _rows(ABBREV))
    assert round(sc.final_total, 2) == 102219.87
    assert any("Grand total" in w for w in sc.warnings)
