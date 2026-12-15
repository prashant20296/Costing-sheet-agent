from costing_agent.pdf_drawing import GRADE, NOTE_THK, tables_from_words
from costing_agent.rfq_bom import read_rows


def W(text, x, top, h=4.0):
    """A pdfplumber-like word; width from text length."""
    return {"text": text, "x0": x, "x1": x + 2.2 * len(text), "top": top, "bottom": top + h}


def _words_staggered_header(upward=False):
    """Like the TSS4U general assembly: title, header over 4 staggered lines, balloon numbers to the left."""
    ws = [W("BILL", 278, 133, 5), W("OF", 290, 133, 5), W("MATERIAL", 297, 133, 5),
          W("Item", 49, 158), W("Thickness", 223, 158), W("20", 5, 158, 5),
          W("Description", 75, 162), W("Qty.", 255, 162), W("5", 8, 162, 5),
          W("Part", 20, 166), W("number", 30, 166), W("Material", 160, 166),
          W("No.", 50, 171), W("(mm)", 228, 171)]
    data = [("1", "57000001", "Anchor plate", "S275JR", "16", "4"),
            ("2", "57000002", "Vertical stand low", "S275JR", "6", "2"),
            ("3", "57000003", "Vertical stand high", "S275JR", "6", "2")]
    xs = [50, 20, 75, 160, 228, 256]
    for k, row in enumerate(data):
        top = 193 + 22 * k if not upward else 120 - 22 * k
        for x, t in zip(xs, row):
            if t == "Anchor plate":
                ws += [W("Anchor", x, top), W("plate", x + 16, top)]
            elif " " in t:
                parts = t.split()
                ws += [W(p, x + 20 * i, top) for i, p in enumerate(parts)]
            else:
                ws.append(W(t, x, top))
        ws.append(W("7", 3, top, 5))                 # a balloon number of the drawing, outside the table
    return ws


def test_rebuild_staggered_header_table():
    tables = tables_from_words(_words_staggered_header())
    assert len(tables) == 1
    lines = read_rows(tables[0], "ga.pdf", "p1")
    assert [(l.part_no, l.thickness_mm, l.qty, l.material) for l in lines] == [
        ("57000001", 16, 4, "S275JR"), ("57000002", 6, 2, "S275JR"), ("57000003", 6, 2, "S275JR")]
    assert lines[1].description == "Vertical stand low"


def test_title_block_patterns():
    assert {m.group(0) for m in GRADE.finditer("PLATE S275JR, bolts A4-70 SS 316, 1.0044, 6063-T6")} >= {
        "S275JR", "SS 316", "1.0044", "6063-T6"}
    assert NOTE_THK.search("ALL PLATES TO BE 10 mm THK UNLESS NOTED")
    assert NOTE_THK.search("Unless otherwise stated gussets are 8 mm thick")


def test_spec_finish_lines_from_text_pdf(tmp_path):
    import pymupdf
    from costing_agent.generator import rfq_finish
    from costing_agent.pdf_drawing import spec_finish_lines
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 80), "7.3.10 Support Structure. The support structure shall be hot dipped galvanized "
                               "according to Painting and Coating of New Equipment.")
    page.insert_text((50, 120), "Panels shall be 550 W mono-crystalline.")
    f = tmp_path / "spec.pdf"
    doc.save(f)
    lines = spec_finish_lines(f)
    assert len(lines) == 1 and "galvanized" in lines[0]
    assert set(rfq_finish(lines)) == {"galvanizing", "painting"}
