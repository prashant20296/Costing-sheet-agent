from datetime import date

import pytest

from costing_agent import azure_di as az


def test_cap_refuses_before_spending(tmp_path, monkeypatch):
    led = tmp_path / "spend.csv"
    monkeypatch.setenv("AZURE_DI_MONTHLY_CAP_USD", "0.05")
    az.book(2, True, "a.pdf", led)                       # 0.032
    with pytest.raises(az.SpendingCapReached):
        az.book(2, True, "b.pdf", led)                   # would be 0.064
    assert az.spent_this_month(led) == pytest.approx(0.032)
    assert az.spent_this_month(led, date(2030, 1, 5)) == 0     # a new month starts at zero


def test_cap_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("AZURE_DI_MONTHLY_CAP_USD", raising=False)
    f = tmp_path / ".env"
    assert az.monthly_cap(f) == az.DEFAULT_CAP_USD
    f.write_text("AZURE_DI_KEY=x\nAZURE_DI_MONTHLY_CAP_USD=10\n", encoding="utf-8")
    assert az.monthly_cap(f) == 10


def test_long_document_sends_only_two_pages(tmp_path, monkeypatch):
    import pymupdf
    import azure.ai.documentintelligence as di
    pdf = tmp_path / "long.pdf"
    with pymupdf.open() as d:
        for _ in range(9):
            d.new_page()
        d.save(pdf)
    sent = []

    class Client:
        def __init__(self, *a): pass
        def begin_analyze_document(self, model, fh, **k):
            sent.append(k["pages"])
            return type("P", (), {"result": lambda s: type("R", (), {"as_dict": lambda s: {"pages": [{}, {}]}})()})()
    monkeypatch.setattr(di, "DocumentIntelligenceClient", Client)
    monkeypatch.setattr(az, "settings", lambda: ("https://x", "k"))
    booked = []
    monkeypatch.setattr(az, "book", lambda n, hr, name: booked.append(n))
    _, cached = az.analyze(pdf, cache=tmp_path / "c")
    assert (sent, booked, cached) == (["1-2"], [2], False)
    assert az.analyze(pdf, cache=tmp_path / "c")[1] and booked == [2]      # cached: nothing sent or booked
