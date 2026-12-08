import json

from costing_agent.manifest import build_manifest, find_inquiry_folders
from costing_agent.packages import layout_stats, load_packages, write_layout_report


def _mk(root, *parts):
    d = root.joinpath(*parts)
    d.mkdir(parents=True)
    return d


def test_find_inquiry_folders_any_depth(tmp_path):
    _mk(tmp_path, "11635")                                   # flat, like D:\...\Structural
    _mk(tmp_path, "2024", "UEM_12686_2025 Client X")         # year folder, UEM_ prefix
    _mk(tmp_path, "2025", "Customer A", "13001 - towers")    # year / customer
    _mk(tmp_path, "2025", "13001 copy")                      # same inquiry twice
    _mk(tmp_path, "11635", "12000 old ref")                  # inside an inquiry folder: not searched
    _mk(tmp_path, "a", "b", "c", "14000")                    # deeper than max_depth=3
    found = find_inquiry_folders(tmp_path, max_depth=3)
    assert set(found) == {"11635", "12686", "13001"}
    assert len(found["13001"]) == 2
    assert "14000" in find_inquiry_folders(tmp_path, max_depth=4)


def test_build_manifest_flags_second_folder(tmp_path):
    (_mk(tmp_path, "2024", "13001 a") / "UEM_13001_R0 - Costing Sheet.xlsx").write_bytes(b"x")
    _mk(tmp_path, "2025", "13001 b")
    rows, files = build_manifest({}, [tmp_path])
    assert len(rows) == 1 and rows[0].parse_ready
    assert any("second folder" in f for f in rows[0].flags)


def test_costing_from_inventory_name_then_xls(tmp_path):
    from costing_agent.manifest import InquiryRow
    d = _mk(tmp_path, "13160")
    (d / "13160_R0.xlsx").write_bytes(b"x")                    # name says nothing about costing
    (d / "customer BOQ.xlsx").write_bytes(b"x")
    inv = {"13160": InquiryRow(inquiry_id="13160", inv_costing_files="13160_R0.xlsx")}
    rows, _ = build_manifest(inv, [tmp_path])
    assert rows[0].parse_ready and rows[0].primary_costing == "13160_R0.xlsx"
    assert "costing taken from inventory file name" in rows[0].flags
    e = _mk(tmp_path, "13048")
    (e / "UEM_13048_2025_R0_Costing_10M pole.xls").write_bytes(b"x")
    rows, _ = build_manifest({}, [e.parent])
    r = next(r for r in rows if r.inquiry_id == "13048")
    assert r.parse_ready and r.primary_costing.endswith(".xls")


def test_load_packages_relative_paths(tmp_path):
    cfg = tmp_path / "packages.toml"
    cfg.write_text('inventory = "inv.xlsx"\n[[package]]\nnumber = 1\nname = "Enclosures"\nroots = ["p1"]\n',
                   encoding="utf-8")
    inv, pkgs = load_packages(cfg)
    assert inv == tmp_path.resolve() / "inv.xlsx"
    assert pkgs[0].number == "1" and pkgs[0].slug == "pkg1" and not pkgs[0].synced()
    (tmp_path / "p1").mkdir()
    assert load_packages(cfg)[1][0].synced()


def test_layout_stats_and_report(tmp_path):
    batch = tmp_path / "batch"
    for inq, layouts in {"1": ["cost_list", "other"], "2": ["other"], "3": ["matrix", "cost_list"]}.items():
        d = _mk(batch, inq)
        (d / f"{inq}.json").write_text(json.dumps({"costing": {"scenarios": [{"layout": l} for l in layouts]}}))
    (batch / "batch_summary.csv").write_text("inquiry_id,status\n1,ok\n2,ok\n3,ok\n4,error\n", encoding="utf-8")
    st = layout_stats(batch)
    assert st["parsed"] == 3 and st["errors"] == ["4"] and st["no_readable_tab"] == ["2"]
    assert st["inquiries_by_layout"] == {"cost_list": 2, "matrix": 1}
    rows = [{"package": "1", "name": "Enclosures", "status": "ok", "folders": 4, "parse_ready": 4, **st},
            {"package": "9", "name": "GRP", "status": "not synced: X"}]
    csv_path, md_path = write_layout_report(rows, tmp_path / "out")
    text = csv_path.read_text(encoding="utf-8-sig")
    assert "inq_cost_list" in text and "not synced" in text
    assert "P1: no readable tab ['2']; errors ['4']" in md_path.read_text(encoding="utf-8")


def test_shared_root_keeps_only_package_inquiries(tmp_path, monkeypatch):
    from costing_agent import packages
    from costing_agent.manifest import InquiryRow
    root = tmp_path / "Inquiries"
    for i in ("11001", "11002", "12001"):
        (root / i).mkdir(parents=True)
        (root / i / f"UEM_{i}_R0 - Costing Sheet.xlsx").write_bytes(b"x")
    cfg = tmp_path / "packages.toml"
    cfg.write_text('inventory = "inv.xlsx"\n'
                   '[[package]]\nnumber = 1\nname = "A"\nroots = ["Inquiries"]\n'
                   '[[package]]\nnumber = 8\nname = "B"\nroots = ["Inquiries"]\n', encoding="utf-8")
    inv = {"11001": InquiryRow("11001", package="1 A"), "11002": InquiryRow("11002", package="1 A"),
           "12001": InquiryRow("12001", package="8 B")}
    monkeypatch.setattr("costing_agent.manifest.read_inventory", lambda path, prefix=None: inv)
    csv_path, _ = packages.run_all(cfg, tmp_path / "out", parse=False)
    text = csv_path.read_text(encoding="utf-8-sig").splitlines()
    assert text[1].startswith("1,A,ok,2,2") and text[2].startswith("8,B,ok,1,1")
