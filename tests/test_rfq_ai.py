import json

import openpyxl
import pytest

from costing_agent import foundry, rfq_ai, rfq_files
from costing_agent.azure_di import SpendingCapReached, spent_this_month


def _env(monkeypatch, cap="25"):
    for k, v in {"ENDPOINT": "https://x.services.ai.azure.com/api/projects/p", "KEY": "k",
                 "DEPLOYMENT": "gpt-5.4-mini", "MONTHLY_CAP_USD": cap}.items():
        monkeypatch.setenv(f"AZURE_FOUNDRY_{k}", v)


class _Reply:
    headers: dict = {}

    def __init__(self, code=200):
        self.status_code, self.text = code, "error text"

    def json(self):
        return {"usage": {"prompt_tokens": 1000, "completion_tokens": 100},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"ok": 1})}}]}


def test_cap_refuses_before_the_call(tmp_path, monkeypatch):
    import requests
    _env(monkeypatch, cap="0.001")
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("was sent"))
    with pytest.raises(SpendingCapReached):
        foundry.ask("s", "u", {}, "t", cache=tmp_path, ledger=tmp_path / "l.csv")


def test_real_cost_replaces_the_reservation_and_a_repeat_is_free(tmp_path, monkeypatch):
    import requests
    _env(monkeypatch)
    calls = []
    monkeypatch.setattr(requests, "post", lambda url, **k: calls.append(url) or _Reply())
    led = tmp_path / "l.csv"
    assert foundry.ask("s", "u", {}, "t", cache=tmp_path, ledger=led)[0] == {"ok": 1}
    assert spent_this_month(led) == pytest.approx((1000 * .75 + 100 * 4.5) / 1e6, abs=1e-5)
    assert foundry.ask("s", "u", {}, "t", cache=tmp_path, ledger=led)[1]["cached"]
    assert calls == ["https://x.services.ai.azure.com/openai/v1/chat/completions"]


def test_refused_call_is_not_charged(tmp_path, monkeypatch):
    import requests
    _env(monkeypatch)
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Reply(400))
    with pytest.raises(RuntimeError):
        foundry.ask("s", "u", {}, "t", cache=tmp_path, ledger=tmp_path / "l.csv")
    assert spent_this_month(tmp_path / "l.csv") == pytest.approx(0, abs=1e-9)


def _item(**k):
    return {"description": "pole", "kind": "pole", "material": None, "illuminated": None, "height_m": 6,
            "length_mm": None, "width_mm": None, "height_mm": None, "quantity": 2, "quantity_stated": True,
            "document": 1, "quote": "2 nos pole 6 m", **k}


def test_items_need_a_real_quote_from_a_customer_document():
    docs = [("mail.txt", "Please quote 2 Nos. pole 6 m"), ("offer.pdf", "We offer pole 9 m")]
    r = rfq_ai.check({"documents": [{"document": 1, "role": "customer_request"},
                                    {"document": 2, "role": "written_by_unique_engineering"}], "unclear": [],
                      "items": [_item(), _item(quote="5 nos pole 12 m"), _item(document=2, quote="pole 9 m")]}, docs)
    assert len(r.items) == 1 and len(r.flags) == 2


def test_our_estimation_sheet_is_not_customer_input(tmp_path, monkeypatch):
    monkeypatch.setattr(rfq_files, "CONVERTED", tmp_path / "conv")
    d = tmp_path / "12345"
    d.mkdir()
    for name, rows in (("Tyco - Windsock.xlsx", ["ESTIMATION SHEET", "Enq.Due Date : 1", "MATERIAL COST"]),
                       ("Item list.xlsx", ["Description", "Qty", "Windsock 6 m"])):
        wb = openpyxl.Workbook()
        for r in rows:
            wb.active.append([r])
        wb.save(d / name)
    assert [l for _, l in rfq_files.rfq_files(d)] == ["Item list.xlsx"]


def test_mail_and_zip_are_opened(tmp_path, monkeypatch):
    import zipfile
    from email.message import EmailMessage
    monkeypatch.setattr(rfq_files, "CONVERTED", tmp_path / "conv")
    d = tmp_path / "12345"
    d.mkdir()
    m = EmailMessage()
    m["Subject"] = "RFQ"
    m.set_content("6 nos windsock")
    (d / "a.eml").write_bytes(m.as_bytes())
    wb = openpyxl.Workbook()
    wb.active.append(["Windsock 6 m"])
    wb.save(tmp_path / "list.xlsx")
    with zipfile.ZipFile(d / "b.zip", "w") as z:
        z.write(tmp_path / "list.xlsx", "../../evil/list.xlsx")       # a path that tries to climb out
    got = rfq_files.rfq_files(d)
    assert [l for _, l in got] == ["a.eml > mail.txt", "b.zip > list.xlsx"]
    assert "6 nos windsock" in got[0][0].read_text(encoding="utf-8")
    assert all((tmp_path / "conv") in p.parents for p, _ in got)


def test_dropped_connection_is_retried_and_stays_booked(tmp_path, monkeypatch):
    import requests
    _env(monkeypatch)
    monkeypatch.setattr(foundry.time, "sleep", lambda s: None)
    replies = iter([requests.exceptions.ConnectionError("reset"), _Reply()])

    def post(*a, **k):
        r = next(replies)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(requests, "post", post)
    led = tmp_path / "l.csv"
    assert foundry.ask("s", "u", {}, "t", cache=tmp_path, ledger=led)[0] == {"ok": 1}
    assert spent_this_month(led) > (1000 * .75 + 100 * 4.5) / 1e6     # the lost call is still counted


def test_enclosure_needs_three_sizes_and_reads_the_checked_ones():
    from costing_agent.enclosure import item_from_text, parse_dims
    box = _item(kind="enclosure", description="WHCP - 2100 (H) X 1750 (W) X 800 (D)", material="SS316",
                length_mm=1750, width_mm=800, height_mm=None)
    assert item_from_text(rfq_ai.item_text(box, 1)) is None          # one face only would price far too low
    full = {**box, "height_mm": 2100, "description": "Shelter 2000X2000X2500"}
    assert parse_dims(rfq_ai.item_text(full, 1)) == (1750, 800, 2100)
    frame = _item(kind="other", description="frame", length_mm=1200, width_mm=900)
    assert parse_dims(rfq_ai.item_text(frame, 1))[:2] == (1200, 900)


def _to(**k):
    return {"description": "x", "kind": "fitting", "size_in": None, "schedule": None, "rating": None, "material": None,
            "weight_kg": None, "length_m": None, "quantity": 2, "uom": "nos", "quantity_stated": True, "document": 1,
            "quote": "x", **k}


def test_takeoff_weighs_steel_and_keeps_equipment_apart():
    need = rfq_ai.takeoff_need([
        _to(description="SHS 100 x 100 x 5", kind="structural_steel", length_m=10),
        _to(description="Skid enclosure", kind="structural_steel"),
        _to(description="Pipe SS316", kind="pipe", size_in=2, schedule="40", length_m=12),
        _to(description="Chemical injection pump", kind="pump")])
    assert 140 < need[0]["weight_kg"] < 150                      # 14.7 kg/m x 10 m
    assert need[1]["qty"] == 0 and need[1]["description"].startswith("[weight needed]")
    assert (need[2]["qty"], need[2]["uom"]) == (12, "m") and '2"' in need[2]["description"]
    assert need[3]["bought_out"] and not need[0]["bought_out"]


def test_valve_of_another_type_is_no_price_guide():
    import pandas as pd
    from costing_agent.item_rates import item_key, price_one
    rows = [{"job": "1", "description": '6" #900 actuated ball valve', "uom": "pc", "unit_price": 405000.0,
             "per_kg": None, **item_key('6" #900 actuated ball valve')}] * 3
    pl = price_one('6" butterfly valve', 4, "nos", pd.DataFrame(rows))
    assert pl.unit_price is None and any("butterfly" in f for f in pl.flags)
