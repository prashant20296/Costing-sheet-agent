import openpyxl
import pytest

from costing_agent.rfq_bom import field_of, is_uem_file, parse_profile, read_bom


@pytest.mark.parametrize("text,kind,t,w,l", [
    ("PL30*210", "plate", 30, 210, None),
    ("PL 10x200x300", "plate", 10, 200, 300),
    ("Anchor plate (16 mm)", "plate", 16, None, None),
    ("Shim plate 2x Ø 22 mm (6mm), SS AiSi 316", "plate", 6, None, None),
    ("250mm x 250mm x 10mm", "plate", 10, 250, 250),
    ("FLOOR STAND BASE PLATE 250mm x 250mm x 10mm", "plate", 10, 250, 250),
    ("50mm x 50mm x 6mm Angle", "angle", 6, None, None),
    ("L50X50X6", "angle", 6, None, None),
    ("FLAT BAR50X5", "flat", 5, 50, None),
    ("CHANNEL50X50X3.0", "channel", 3, None, None),
    ("SHS 100x100x5", "hollow", 5, None, None),
    ("UB 203x133x25", "beam", None, None, None),     # last number of a UB is kg/m, not a thickness
    ("M20 EYE BOLT", "fastener", None, None, None),
    ("Gusset plate 8 mm thk", "plate", 8, None, None),
])
def test_parse_profile(text, kind, t, w, l):
    p = parse_profile(text)
    assert p["kind"] == kind
    assert p["t_mm"] == t
    assert p["w_mm"] == w and p["l_mm"] == l


@pytest.mark.parametrize("title,field", [
    ("Qty.", "qty"), ("QUANTITY", "qty"), ("Total Qty.", "qty_total"), ("T. QTY.", "qty_total"),
    ("Item Description", "description"), ("DESCRIPTON", "description"), ("Profil", "profile"),
    ("SIZE", "profile"), ("thickness(mm)", "thickness"), ("PART NUMBER", "part_no"), ("Mark", "part_no"),
    ("Tot. Wgt.", "total_weight"), ("APPROX. WT", "unit_weight"), ("Unit Price in AED", "price"),
    ("UOM", "unit"), ("ITEM NO.", "item"), ("Sl. No.", "item"), ("L", "length"), ("Materials", "material"),
])
def test_field_of(title, field):
    assert field_of(title) == field


def _wb(tmp_path, rows, name="b.xlsx"):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    p = tmp_path / name
    wb.save(p)
    return p


def test_tekla_list(tmp_path):
    p = _wb(tmp_path, [["BOQ CABLE TRAY RACK"], ["Mark", "Qty.", "Profil", "Material", "Length", "Weight", "Tot. Wgt."],
                       [None, None, None, None, "mm", "kg", "kg"],
                       ["1114", 32, "PL30*210", "S355JR", 350, 17.3, 553.9],
                       ["Total", None, " PL30", " S355JR", 27200, None, 2437.9]])
    lines = read_bom(p)
    assert len(lines) == 1
    l = lines[0]
    assert (l.part_no, l.qty, l.kind, l.thickness_mm, l.width_mm, l.length_mm) == ("1114", 32, "plate", 30, 210, 350)
    assert "thickness_mm:parsed(profile)" in l.sources


def test_two_row_header_and_metres(tmp_path):
    p = _wb(tmp_path, [["Items", "Materials", "L", "W", "Nos."], [None, None, None, None, None],
                       ["Anchor plate (20 mm)", "S275JR", 0.45, 0.3, 4]])
    l = read_bom(p)[0]
    assert (l.length_mm, l.width_mm, l.thickness_mm, l.qty) == (450, 300, 20, 4)


def test_multi_row_header_qty_columns(tmp_path):
    p = _wb(tmp_path, [[None, "Drawing", "Quantity", "Quantity"], ["Description", "number", "per system", "per system"],
                       ["Vertical stand low (6 mm)", "57000002", 8, 2], ["Note: all HDG", None, None, None]])
    lines = read_bom(p)
    assert len(lines) == 1 and lines[0].qty == 10 and lines[0].part_no == "57000002"
    assert lines[0].flags


def test_uem_files_are_recognised():
    assert is_uem_file(r"R0\12215_R0 BOQ of support.xlsx")
    assert is_uem_file(r"13107\Proposal\R1\13107_R1 Price Annexure.xlsx")
    assert is_uem_file("UEM_13369_2025_R0 -BOM.xlsx")
    assert not is_uem_file(r"RFQ\Structural_BOM.xlsx")
    assert not is_uem_file("BOM.xlsx")


def test_sections_bolts_and_total_rows(tmp_path):
    p = _wb(tmp_path, [["ITEM", "QTY", "UOM", "SIZE", "DESCRIPTON", "APPROX. WT"],
                       ["001", 500, "mm", "50mm x 50mm x 6mm", "Angle", 2.25],
                       ["002", 2, "No", "100mm x 50mm x 6mm", "CHANNEL", 3.18],
                       ["003", 4, "No", "12 X 100", "HDG - ANCHOR BOLT WITH 2 FLAT WASHER", 0.2],
                       ["004", 1, "No", "250mm x 250mm x 10mm", "COUNTER PLATE", 4.9],
                       [None, 56, None, None, "Weight/Pc.", 14.5]])
    a, c, b, pl = read_bom(p)                       # the 'Weight/Pc.' row is not an item
    assert (a.kind, a.thickness_mm, a.length_mm, a.width_mm) == ("angle", 6, None, None)
    assert c.kind == "channel" and c.length_mm is None
    assert b.kind == "fastener"
    assert (pl.kind, pl.length_mm, pl.width_mm, pl.thickness_mm) == ("plate", 250, 250, 10)


def test_blocks_side_tables_and_specs(tmp_path):
    p = _wb(tmp_path, [["Material", "S275"], ["Coating", "HDG only"],
                       [None, "TYPICAL NO", "Qty"], [None, "I-152-A/B-1", 15, None, None, None, None, "Anchor Bolts"],
                       [None, "ITEM", "QTY", "UOM", "SIZE", "DESCRIPTON", "APPROX. WT", "ITEM", "SIZE", "QTY"],
                       [None, "006", 1, "No", "250mm x 250mm x 10mm", "FLOOR STAND BASE PLATE", 4.91, "061", "M12 x 140", 4],
                       [None, "001", 500, "mm", "50mm x 50mm x 6mm", "Angle", 2.25],
                       [None, None, None, None, None, "Weight/Pc.", 7.16],
                       [None, "TYPICAL NO", "Qty"], [None, "I-152-A/B-2", 25],
                       [None, "ITEM", "QTY", "UOM", "SIZE", "DESCRIPTON", "APPROX. WT"],
                       [None, "001", 1000, "mm", "50mm x 50mm x 6mm", "Angle", 4.5]])
    a, b, c = read_bom(p)
    assert (a.block, a.sets, a.qty) == ("I-152-A/B-1", 15, 1)      # the bolts' QTY to the right is not added
    assert (b.block, b.sets) == ("I-152-A/B-1", 15) and (c.block, c.sets, c.qty) == ("I-152-A/B-2", 25, 1000)
    assert (a.spec_material, a.spec_finish) == ("S275", "HDG only")


def test_total_quantity_column_wins_over_system_columns(tmp_path):
    p = _wb(tmp_path, [["Item no.", "Description", "Drawing number", "Quantity", "Quantity", "Quantity", "Total"],
                       [None, None, None, "per item", "System 1", "System 2", "Quantity"],
                       ["1.1", "Anchor plate (16 mm)", "57000001", 4, 720, 16, 736]])
    (l,) = read_bom(p)
    assert l.qty == 736 and "total col" in l.sources


def test_weight_column_is_line_total_when_plates_say_so(tmp_path):
    p = _wb(tmp_path, [["ITEM", "QTY", "UOM", "SIZE", "DESCRIPTON", "APPROX. WT"],
                       ["005", 4, "No", "75mm x 200mm x 10mm", "PLATE CS 10mm THK", 4.71],     # 4 x 1.18
                       ["007", 2, "No", "250mm x 250mm x 10mm", "COUNTER PLATE", 9.81],      # 2 x 4.91
                       ["041", 3.55, "m", "2 in.", "LINE PIPE SCHEDULE 40", 19.52]])         # 3.55 x 5.5
    a, b, pipe = read_bom(p)
    assert a.unit_weight_kg == pytest.approx(1.1775, abs=0.001) and a.total_weight_kg == 4.71
    assert pipe.unit_weight_kg == pytest.approx(5.5, abs=0.01)
