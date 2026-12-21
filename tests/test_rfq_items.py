from costing_agent.rfq_items import OUR_LETTER, _NEXT_QTY, p7_items, p9_lines, write_item_sheet


def test_our_own_quotation_is_recognised():
    assert OUR_LETTER.search("This with reference to your Enquiry dated 16th July 2024 for the subject")
    assert OUR_LETTER.search("Please find the below as our prices for illuminated windsocks")
    assert not OUR_LETTER.search("Request for quotation: windsock poles for ADNOC site")


def test_quantity_on_the_next_line():
    assert _NEXT_QTY.match("2 Nos").group(1) == "2"
    assert _NEXT_QTY.match("12") is not None
    assert _NEXT_QTY.match("10 m height") is None


def test_p7_spec_sentences_are_not_items():
    lines = [("Windsock pole 6 m SS316 illuminated", 2.0, "rfq.pdf"),
             ("The height of windsock pole shall be minimum 10m", None, "spec.pdf"),
             ("Windsock", None, "rfq.pdf")]
    items = p7_items(lines)
    assert [(i.height_m, i.qty, i.lit) for i in items] == [(6.0, 2.0, True)]


def test_p9_needs_grp_and_a_size():
    lines = [("GRP sunshade 450 (W) x 400 (D) x 300 (H)", 50.0, "a"), ("GRP as per spec", None, "a"),
             ("Steel frame 450 x 400 x 300", 1.0, "a")]
    assert p9_lines(lines) == [("GRP sunshade 450 (W) x 400 (D) x 300 (H)", 50.0)]


def test_item_sheet_reads_back(tmp_path):
    from costing_agent.rfq_bom import read_bom
    p = write_item_sheet(tmp_path / "i.xlsx", "1", 7, [("Windsock pole 6 m", 2.0, "RFQ"), ("Windsock pole 10 m", None, "RFQ")])
    got = [(ln.description, ln.qty) for ln in read_bom(p, "i.xlsx")]
    assert got == [("Windsock pole 6 m", 2.0), ("Windsock pole 10 m", 1.0)]
