from costing_agent.principal_quote import OURS, comma_decimal_style, lines_from_rows, lines_from_text, to_number


def test_numbers_both_styles_and_currency_tokens():
    assert to_number("2.649,00", True) == 2649.0
    assert to_number("11,40", True) == 11.4
    assert to_number("2,649.00", False) == 2649.0
    assert to_number("USO 16,784.55", False) == 16784.55
    assert to_number("PIPES", False) is None


def test_cunova_layout_one_value_per_line():
    lines = ["Pos.", "Material", "0010", "7129430", "6,00", "M", "11,40", "/ 1 M", "68,40",
             "PIPES CuNi 90/10 16,0x2,0", "European TARIC No.:", "74112200",
             "0020", "7148532", "18,00", "M", "27,70", "/ 1 M", "498,60", "PIPES CuNi 90/10 30,0x2,5 EEMUA", "Price EUR"]
    assert comma_decimal_style("\n".join(lines))
    got = [(l.description, l.qty, l.principal_price, l.currency) for l in lines_from_text(lines, "q.pdf")]
    assert got == [("PIPES CuNi 90/10 16,0x2,0", 6.0, 11.4, "EUR"), ("PIPES CuNi 90/10 30,0x2,5 EEMUA", 18.0, 27.7, "EUR")]


def test_excel_rows_need_qty_times_price_equal_total():
    rows = [("Item", "Description", "Qty", "Unit", "Unit price USD", "Total USD"),
            (1, "Pipe 6in CuNi 90/10", 6, "M", 485.875, 2915.25),
            (2, "Elbow 6in 45 deg", 4, "PC", 331.89, 999.0)]       # 4 x 331.89 != 999: not a price line
    got = [(l.description, l.qty, l.currency) for l in lines_from_rows(rows, "q.xlsx")]
    assert got == [("Pipe 6in CuNi 90/10", 6.0, "USD")]


def test_our_own_files_are_not_principal_quotes():
    assert OURS.search("14006_UEM_ Quote for SIBCA.xlsx") and OURS.search("UEM PROPOSAL_13086.xlsx")
    assert not OURS.search("Unifab - cunova offer 20005499_R1.pdf")
