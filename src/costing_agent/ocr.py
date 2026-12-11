"""Local OCR for scanned drawing pages (free, no cloud): RapidOCR (Apache-2.0, ONNX runtime, pip only).

A scanned page is rendered with PyMuPDF (200 dpi by default), read by RapidOCR one page at a time (the PC
has little free memory), and its text boxes are turned into the word dicts pdf_drawing uses
({'text', 'x0', 'x1', 'top', 'bottom'} in PDF points), so the parts-list logic runs unchanged.
RapidOCR returns a box per text run ('PART NO.', '5690017'): runs are split into words with positions
shared out by character count, so header words land in their own columns.
"""
from __future__ import annotations

_ENGINE = None


def engine():
    """One RapidOCR instance per process (model load ~2 s); single-threaded to keep memory low."""
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _ENGINE = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
    return _ENGINE


def page_words(page, dpi: int = 200, min_score: float = 0.5) -> tuple[list[dict], float | None]:
    """OCR one PyMuPDF page -> (words in PDF points, mean confidence)."""
    import numpy as np
    pix = page.get_pixmap(dpi=dpi, colorspace="rgb")
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    result, _ = engine()(img)
    del pix, img
    scale = 72.0 / dpi
    words, scores = [], []
    for box, text, score in result or []:
        if score < min_score or not str(text).strip():
            continue
        scores.append(score)
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        x0, x1, top, bottom = min(xs) * scale, max(xs) * scale, min(ys) * scale, max(ys) * scale
        parts = str(text).split()
        total = sum(len(p) for p in parts) + len(parts) - 1
        pos = 0
        for p in parts:
            a = x0 + (x1 - x0) * pos / max(total, 1)
            b = x0 + (x1 - x0) * (pos + len(p)) / max(total, 1)
            words.append({"text": p, "x0": a, "x1": b, "top": top, "bottom": bottom, "score": score})
            pos += len(p) + 1
    return words, (sum(scores) / len(scores) if scores else None)
