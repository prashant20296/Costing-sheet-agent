from costing_agent.parse_buildup import parse_buildup_sheet
from costing_agent.parse_costing import parse_sheet
from costing_agent.xlsx_reader import Cell


def _rows(spec):
    """spec: {row: {'C': value or (value, formula)}} -> parser rows."""
    out = []
    for r in sorted(spec):
        row = {}
        for letter, v in spec[r].items():
            col = ord(letter) - 64
            val, f = v if isinstance(v, tuple) else (v, None)
            row[col] = Cell(f"{letter}{r}", r, col, val, f)
        out.append(row)
    return out


SHEET_12954_LIKE = {
    2: {"C": "UB 254 X 146 X 43", "D": 36, "E": 43, "F": (1548, "=D2*E2"), "H": 1.05, "I": (37.8, "=H2*D2")},
    3: {"C": "Angle 75 x 75 8 mm", "D": 25.5, "E": 9, "F": (229.5, "=D3*E3"), "H": 0.3, "I": (7.65, "=H3*D3")},
    4: {"I": (45.45, "=SUM(I2:I3)")},
    5: {"F": (1777.5, "=SUM(F2:F3)"), "I": (52.27, "=I4*1.15")},
    6: {"F": (2133.0, "=F5*1.2")},
    8: {"C": "Materials", "F": (7465.5, "=F6*3.5")},
    9: {"C": "Welding consumable", "F": (746.55, "=F8*10%")},
    10: {"C": "Painting", "F": (6272.4, "=I5*120")},
    11: {"C": "HDG", "F": (5332.5, "=F6*2.5")},
    12: {"C": "Manhour", "F": (6912, "=10.8*16*40"), "G": (3.24, "=F12/F6")},
    13: {"F": (26728.95, "=SUM(F8:F12)")},
    14: {"F": (32074.74, "=F13*1.2")},
    15: {"F": (15.04, "=F14/F6")},
}


def test_buildup_reads_members_weights_bases_and_margin():
    sc = parse_buildup_sheet("R1", _rows(SHEET_12954_LIKE))
    assert sc.layout == "buildup" and len(sc.boq) == 2
    assert sc.boq[0].total_weight_kg == 1548 and sc.boq[0].unit_area == 1.05
    assert sc.total_weight_kg == 2133.0 and sc.totals["weight_allowance_pct"] == 20
    by = {l.label: l for l in sc.lines}
    assert (by["Materials"].basis, by["Materials"].rate, by["Materials"].qty) == ("per_kg", 3.5, 2133.0)
    assert by["Welding consumable"].basis == "pct" and by["Welding consumable"].formula_pcts == [10.0]
    assert (by["Painting"].basis, by["Painting"].rate) == ("per_m2", 120.0)      # area total, not a margin
    assert by["HDG"].basis == "per_kg" and by["Manhour"].amount == 6912        # ratio note G12 ignored
    margin = [l for l in sc.lines if l.category == "margin"]
    assert len(margin) == 1 and margin[0].formula_pcts == [20.0]               # area x1.15 is not a margin
    assert sc.totals["final_total"] == 32074.74 and sc.totals["final_rate_per_kg_reported"] == 15.04


def test_gate_rejects_tables_that_do_not_add_up():
    # labels and numbers, but the 'subtotal' is not the sum of the lines and the x37 is a quantity
    junk = {
        2: {"B": "Fabrication cost - Spool", "C": 2, "D": (120, "=C2*60")},
        3: {"B": "NDT Cost", "C": (6, "=C2*3")},
        4: {"B": "Material", "C": 999},
        5: {"C": (12, "=SUM(C2:C3)")},
        6: {"C": (444, "=C5*37")},
    }
    assert parse_buildup_sheet("T2", _rows(junk)).layout == "other"


def test_line_outside_every_subtotal_is_flagged():
    spec = dict(SHEET_12954_LIKE)
    spec[7] = {"C": "Transportation", "F": 3000}            # above the SUM range F8:F12
    sc = parse_buildup_sheet("R1", _rows(spec))
    assert sc.layout == "buildup" and any("Transportation" in w for w in sc.warnings)


def test_parse_sheet_uses_buildup_only_as_last_resort():
    assert parse_sheet("R1", _rows(SHEET_12954_LIKE)).layout == "buildup"
    notes = {1: {"A": "Remarks only"}, 2: {"A": "Delivery 4 weeks", "B": 4}}
    assert parse_sheet("Notes", _rows(notes)).layout == "other"


def test_priced_boq_items_become_boq_lines():
    from costing_agent.parse_priced_boq import parse_priced_boq_sheet
    spec = {6: {"A": "Sr.No.", "B": "Item Description", "C": "Unit ", "D": "Quantity ",
                "E": "Unit Rate in AED", "F": "Total in AED", "G": "Remark "},
            8: {"A": 1, "B": "Supply Underground pits steel"},
            9: {"A": 1.1, "B": "Galvanized Grating", "C": "SQM ", "D": 22, "E": 1150, "F": (25300, "=E9*D9")},
            10: {"A": 1.4, "B": "Galvanized and painted steel", "C": "KG", "D": 27085.25, "E": 14.85,
                 "F": (402215.96, "=E10*D10")}}
    sc = parse_priced_boq_sheet("UG", _rows(spec))
    assert sc.layout == "priced_boq" and len(sc.boq) == 2
    assert sc.boq[0].item_no == "1.1" and sc.boq[1].uom == "KG" and sc.total_weight_kg == 27085.25
    assert sc.final_total == 25300 + 402215.96
    assert parse_sheet("UG", _rows(spec)).layout == "priced_boq"


def test_priced_list_with_currency_columns_only_as_second_attempt():
    from costing_agent.parse_priced_boq import parse_priced_boq_sheet
    spec = {1: {"A": "S No.", "B": "Item", "C": "Description", "D": "Qty", "E": "Unit",
                "F": "AED/mtr/pc.", "G": "AED/total", "H": "availability"},
            2: {"A": 1, "B": 10, "C": "CuNi pipe 2 in", "D": 12, "E": "m", "F": 150, "G": 1800},
            3: {"A": 2, "B": 20, "C": "CuNi elbow 2 in", "D": 4, "E": "pc", "F": 95.5, "G": 382},
            4: {"C": "Total", "G": 2182}}
    assert parse_priced_boq_sheet("Offer", _rows(spec)).boq == []          # original names: not a header
    sc = parse_priced_boq_sheet("Offer", _rows(spec), extended=True)
    assert [b.description for b in sc.boq] == ["CuNi pipe 2 in", "CuNi elbow 2 in"]
    assert sc.final_total == 2182 and sc.boq[1].unit_price == 95.5
    assert parse_sheet("Offer", _rows(spec)).layout == "priced_boq"


def test_tank_template_items_without_amount_column():
    """P10 tank sheets: 'U.Wt. | Wt.(Kg) | Remarks | Unit cost', no amount; steel per kg, the rest per piece;
    descriptions left of their (merged) header; a section heading above the items."""
    spec = {1: {"A": "Sl.No", "D": "Item description", "F": "Materials", "G": "Qty", "H": "Unit", "I": "U.Wt.",
                "J": "Wt.(Kg)", "K": "Remarks", "L": "Unit cost"},
            2: {"A": "A)", "B": "Material ", "L": "(AED)", "Q": 3299.1},
            3: {"A": 1, "B": "Plate 1220 x 2440 x 6 mm", "F": "S275JR", "G": 3, "H": "Nos.", "I": 140.5, "J": 421.5,
                "K": "Purchase", "L": 3},
            4: {"A": 2, "B": "Flange 2'' sch160 #150", "F": "S275JR", "G": 20, "H": "Nos", "I": 2, "J": 40,
                "K": "Purchase", "L": 65},
            5: {"B": "Material cost", "L": 2564.5},
            6: {"B": "Manhours", "G": 120, "H": "Hrs", "L": 40, "M": 4800},
            7: {"B": "Total price", "M": 7364.5}}
    sc = parse_sheet("Tank", _rows(spec))
    assert [b.description for b in sc.boq] == ["Plate 1220 x 2440 x 6 mm", "Flange 2'' sch160 #150"]
    assert sc.boq[0].amount == 3 * 421.5 and sc.boq[1].amount == 20 * 65
