from costing_agent.azure_di import _value, table_rows
from costing_agent.rfq_bom import read_rows


def _table():
    cells = [{"rowIndex": 0, "columnIndex": 0, "content": "BILL OF MATERIAL", "columnSpan": 3},
             {"rowIndex": 1, "columnIndex": 0, "content": "ITEM"}, {"rowIndex": 1, "columnIndex": 1, "content": "QTY"},
             {"rowIndex": 1, "columnIndex": 2, "content": "DESCRIPTION"},
             {"rowIndex": 2, "columnIndex": 0, "content": "1"}, {"rowIndex": 2, "columnIndex": 1, "content": "1400mm"},
             {"rowIndex": 2, "columnIndex": 2, "content": "ANGLE 50x50x6"},
             {"rowIndex": 3, "columnIndex": 0, "content": "2"}, {"rowIndex": 3, "columnIndex": 1, "content": "4"},
             {"rowIndex": 3, "columnIndex": 2, "content": "BASE PLATE 250x250x10"}]
    return {"tables": [{"rowCount": 4, "columnCount": 3, "cells": cells, "boundingRegions": [{"pageNumber": 2}]}]}


def test_table_rows_spans_and_numbers():
    (page, rows), = table_rows(_table())
    assert page == 2
    assert rows[0] == ("BILL OF MATERIAL",) * 3                # a spanning title repeats like a merged cell
    assert rows[2] == (1.0, "1400mm", "ANGLE 50x50x6") and rows[3][1] == 4.0
    assert _value("692,2") == 692.2 and _value("PL 10") == "PL 10" and _value("") is None


def test_qty_column_with_a_length_is_one_piece_of_that_length():
    (_, rows), = table_rows(_table())
    lines = read_rows(rows, "drawing.pdf", "p2")
    angle = next(ln for ln in lines if "ANGLE" in (ln.description or ""))
    assert angle.qty == 1 and angle.length_mm == 1400
    assert any("length" in f for f in angle.flags)
    plate = next(ln for ln in lines if "PLATE" in (ln.description or ""))
    assert plate.qty == 4


def test_parts_list_pages_picks_pages_with_two_hints(tmp_path):
    import pymupdf
    from costing_agent.azure_di import parts_list_pages
    doc = pymupdf.open()
    for text in ("GENERAL NOTES: all dimensions in mm", "BILL OF MATERIAL  ITEM  PART NO  QTY",
                 "Material preservation: quantity as per order", "QTY 4 plates, see parts list",
                 "DESCRIPTION  SIZE  QTY"):
        doc.new_page().insert_text((72, 72), text)
    p = tmp_path / "set.pdf"
    doc.save(p)
    assert parts_list_pages(p) == [2, 4]                     # a spec page saying 'quantity' is not a list
    assert parts_list_pages(p, loose=True) == [2, 4, 5]
