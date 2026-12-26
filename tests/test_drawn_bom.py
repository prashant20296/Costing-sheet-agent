import pandas as pd

from costing_agent.pdf_drawing import drawn_bom_lines
from costing_agent.rfq_bom import need_from_lines, to_rows


ROWS = [("BILL OF MATERIALS",) * 8,
        ("ITEM NO.", "DESCRIPTION", "SIZE", "MATERIAL", "LENGT H", "QTY.", "WEIGHT(K G.)", "REMARK"),
        (1.0, "MAIN FRAME", "UPN 200 25.3 Kg/m", "S 275 JR", 3400.0, 2.0, 172.04, None),
        (2.0, "MAIN FRAME", "UPN 200 25.3 Kg/m", "S 275 JR", 1951.0, 2.0, 98.72, None),
        (3.0, "PLATFORM PLATE", "1400 X 1200 X 20 THK.", "S 275 JR", "-", 1.0, 268.8, None),
        (4.0, "NUT & BOLT", "M20 NUT & BOLT", "-", "-", 16.0, 5.0, None)]


def test_drawn_bom_lines_keep_each_member_and_its_weight():
    lines = drawn_bom_lines(ROWS, "SFD.pdf", "p2")
    assert [l.description for l in lines[:3]] == ["MAIN FRAME UPN 200", "MAIN FRAME UPN 200",
                                                  "PLATFORM PLATE 1400 X 1200 X 20 THK."]
    assert lines[0].total_weight_kg == 172.04 and lines[0].length_mm == 3400 and lines[0].material == "S275JR"
    assert lines[3].material is None and lines[3].qty == 16


def test_need_lines_keep_two_lengths_of_one_section_apart():
    L = pd.DataFrame(to_rows(drawn_bom_lines(ROWS, "SFD.pdf", "p2"))).assign(inquiry_id="1", block="SFD")
    need = need_from_lines(L)
    assert len(need) == 4 and need["total_weight_kg"].sum() == 172.04 + 98.72 + 268.8 + 5.0
    twice = pd.concat([L, L.assign(file="copy.pdf")])           # the same rows in a copy fold into one
    assert len(need_from_lines(twice)) == 4


def test_outlined_pages(tmp_path):
    import pymupdf
    from costing_agent.azure_di import outlined_pages
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((20, 20), "TITLE BLOCK SFD")
    for i in range(450):
        p.draw_line((10, 10 + i), (200, 10 + i))
    q = doc.new_page()
    q.insert_text((20, 20), " ".join(["word"] * 400))
    f = tmp_path / "d.pdf"
    doc.save(f)
    assert outlined_pages(f) == [1]
