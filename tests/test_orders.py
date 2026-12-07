import pytest

from costing_agent.orders import inquiry_ids, role_of, scan_order


@pytest.mark.parametrize("path,role", [
    ("1706/Offer/UEM_10967_2022_R1 - Costing Sheet.xlsx", "uem_costing"),
    ("1706/Offer/UEM_10967_2022_R1 - Techno Commercial Proposal..pdf", "uem_offer"),
    ("01. Contract/01. RFQ from Client/spec.pdf", "rfq"),
    ("02. Engineering/02. Estimation Sheets/sheet.xlsx", "uem_costing"),
    ("1708/BOM/FOR 1 PANEL MODULE.xlsx", "project_bom"),
    ("03. Production/05. Project BOM/bom rev1.xlsx", "project_bom"),
    ("03. Production/04. Cutting Plan Drawing/plate.pdf", "cutting_plan"),
    ("04. Procurement/02. Purchase Orders (PO)/LPO 123.pdf", "supplier_po"),
    ("1706/PO/customer po.pdf", "client_po"),
    ("1706/Drawings/frame.dwg", "cad"),
    ("1706/Signed DO/do 1.pdf", "delivery"),
    ("1706/Painting/report.pdf", "quality"),
    ("1706/site/IMG_001.jpeg", "photo"),
])
def test_role_of(path, role):
    assert role_of(path) == role


def test_inquiry_ids():
    assert inquiry_ids("14117") == ["14117"]
    assert inquiry_ids("12408 / 12667 R2") == ["12408", "12667"]
    assert inquiry_ids(None) == [] and inquiry_ids(float("nan")) == []
    assert inquiry_ids("PO 2212345") == []


def test_scan_order_counts_empty_folders(tmp_path):
    (tmp_path / "BOM").mkdir()
    (tmp_path / "BOM" / "b.xlsx").write_bytes(b"x")
    (tmp_path / "Gate Pass").mkdir()
    (tmp_path / "~$b.xlsx").write_bytes(b"x")
    files, empty = scan_order("1708", tmp_path)
    assert [f.role for f in files] == ["project_bom"] and empty == 1
