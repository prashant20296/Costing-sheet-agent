import pymupdf
import pytest

from costing_agent import ocr


class _FakeEngine:
    """Stands in for RapidOCR: one text run 'PART NO. QTY' and one low-confidence box."""
    def __call__(self, img):
        return [([[0, 0], [200, 0], [200, 20], [0, 20]], "PART NO. QTY", 0.95),
                ([[0, 40], [50, 40], [50, 60], [0, 60]], "noise", 0.2)], None


def test_page_words_split_runs_and_scale(monkeypatch):
    monkeypatch.setattr(ocr, "_ENGINE", _FakeEngine())
    doc = pymupdf.open()
    page = doc.new_page(width=100, height=100)
    words, conf = ocr.page_words(page, dpi=144)          # 144 dpi -> 2 px per point
    assert [w["text"] for w in words] == ["PART", "NO.", "QTY"]
    assert conf == pytest.approx(0.95)
    assert words[0]["x0"] == 0 and words[-1]["x1"] == pytest.approx(100)    # 200 px -> 100 pt
    assert words[0]["x1"] < words[1]["x0"] < words[2]["x0"]               # positions shared by characters
