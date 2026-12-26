from costing_agent import rfq_ai


def _item(desc, l=None, w=None, h=None, kind="enclosure"):
    return {"description": desc, "kind": kind, "length_mm": l, "width_mm": w, "height_mm": h, "quantity": 2,
            "material": None, "quantity_stated": True, "document": 1, "quote": desc, "illuminated": None,
            "height_m": None}


def test_sizes_from_drawings_fills_only_gaps(monkeypatch, tmp_path):
    monkeypatch.setattr(rfq_ai, "drawing_pages", lambda *a, **k: [("GA.pdf p1", b"png")])
    sent = {}

    def fake_ask(system, user, schema, what, **kw):
        sent["user"], sent["images"] = user, kw.get("images")
        return {"sizes": [{"item": 1, "length_mm": 800, "width_mm": 400, "height_mm": 1200, "drawing": "GA.pdf p1",
                           "quote": "TYPE-4"},
                          {"item": 9, "length_mm": 1, "width_mm": 1, "height_mm": 1, "drawing": "x", "quote": ""}],
                "unclear": []}, {"usd": 0.01}
    monkeypatch.setattr(rfq_ai, "ask", fake_ask)
    items = [_item("Panel Type-1", 2000, 1200, 2100), _item("Panel Type-4", 600)]
    out, info = rfq_ai.sizes_from_drawings(tmp_path, "1", items)
    assert "Panel Type-4" in sent["user"] and "Panel Type-1" not in sent["user"] and sent["images"] == [b"png"]
    assert (out[1]["length_mm"], out[1]["width_mm"], out[1]["height_mm"]) == (600, 400, 1200)   # read size kept
    assert out[0] == items[0] and info["filled"] == 1 and "drawing image" in out[1]["size_source"]


def test_no_call_when_every_item_is_sized(monkeypatch, tmp_path):
    monkeypatch.setattr(rfq_ai, "ask", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call expected")))
    items = [_item("Box", 1, 2, 3)]
    assert rfq_ai.sizes_from_drawings(tmp_path, "1", items)[1]["filled"] == 0


def test_quantity_from_drawing_and_other_package(monkeypatch, tmp_path):
    monkeypatch.setattr(rfq_ai, "drawing_pages", lambda *a, **k: [("GA.pdf p1", b"png")])
    monkeypatch.setattr(rfq_ai, "ask", lambda *a, **k: ({"sizes": [
        {"item": 1, "length_mm": None, "width_mm": None, "height_mm": None, "quantity": 50, "drawing": "GA.pdf p1",
         "quote": "QTY 50 NOS"}], "unclear": []}, {"usd": 0.0}))
    it = _item("Fire extinguisher cabinet", 500, 300, 700)
    it["quantity"] = None
    out, info = rfq_ai.sizes_from_drawings(tmp_path, "1", [it])
    assert out[0]["quantity"] == 50 and "drawing image" in out[0]["qty_source"]
    assert rfq_ai.other_package({"description": "E64299 DELUGE SKID-10''"}) == "2"
    assert rfq_ai.other_package({"description": "Storage Tank SS316L"}) == "10"
    assert rfq_ai.other_package({"description": "Fire extinguisher cabinet"}) is None
    assert rfq_ai.other_package({"description": "HPU panel enclosure"}) is None
