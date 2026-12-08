"""Standard steel sections: kg per metre from published tables (no customer data).

Beams and channels: EN 10365 (HEA, HEB, IPE, UPN), nominal mass per metre.
Pipes: ASME B36.10M nominal pipe sizes, Sch 40 and Sch 80 (Sch 40S / 80S taken equal up to 8").
Round bars: pi x d^2 / 4 x 7.85.
"""
from __future__ import annotations

import math
import re

BEAMS = {
    "HEA": {100: 16.7, 120: 19.9, 140: 24.7, 160: 30.4, 180: 35.5, 200: 42.3, 220: 50.5, 240: 60.3, 260: 68.2,
            280: 76.4, 300: 88.3, 320: 97.6, 340: 105.0, 360: 112.0, 400: 125.0},
    "HEB": {100: 20.4, 120: 26.7, 140: 33.7, 160: 42.6, 180: 51.2, 200: 61.3, 220: 71.5, 240: 83.2, 260: 93.0,
            280: 103.0, 300: 117.0, 320: 127.0, 340: 134.0, 360: 142.0, 400: 155.0},
    "IPE": {80: 6.0, 100: 8.1, 120: 10.4, 140: 12.9, 160: 15.8, 180: 18.8, 200: 22.4, 220: 26.2, 240: 30.7,
            270: 36.1, 300: 42.2, 330: 49.1, 360: 57.1, 400: 66.3},
    "UPN": {50: 5.59, 65: 7.09, 80: 8.64, 100: 10.6, 120: 13.4, 140: 16.0, 160: 18.8, 180: 22.0, 200: 25.3,
            220: 29.4, 240: 33.2, 260: 37.9, 280: 41.8, 300: 46.2},
}
# nominal pipe size (inch) -> kg/m
PIPE = {
    "40": {0.5: 1.27, 0.75: 1.69, 1.0: 2.50, 1.25: 3.39, 1.5: 4.05, 2.0: 5.44, 2.5: 8.63, 3.0: 11.29, 4.0: 16.07,
           5.0: 21.77, 6.0: 28.26, 8.0: 42.55},
    "80": {0.5: 1.62, 0.75: 2.20, 1.0: 3.24, 1.25: 4.47, 1.5: 5.41, 2.0: 7.48, 2.5: 11.41, 3.0: 15.27, 4.0: 22.32,
           5.0: 30.94, 6.0: 42.56, 8.0: 64.64},
}


def _inch(text: str) -> float | None:
    """2", 1.5", 1-1/4", 1 1/2 in, 1/2" -> inches."""
    m = re.search(r"(\d+)\s*[- ]\s*(\d)/(\d)\s*(?:\"|''|in\b|inch)", text)
    if m:
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3))
    m = re.search(r"(?<![\d.])(\d)/(\d)\s*(?:\"|''|in\b|inch)", text)
    if m:
        return int(m.group(1)) / int(m.group(2))
    m = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:\"|''|in\b|inch|nb\b)", text, re.I)
    return float(m.group(1)) if m else None


def standard_kg_per_m(text) -> tuple[float, str] | None:
    """(kg/m, what was recognised) for a standard section named in a text, else None."""
    t = str(text or "")
    m = re.search(r"\b(HEA|HEB|IPE|UPN)\s*-?\s*(\d{2,3})\b", t, re.I)
    if m:
        kg = BEAMS[m.group(1).upper()].get(int(m.group(2)))
        if kg:
            return kg, f"{m.group(1).upper()} {m.group(2)}"
    if re.search(r"\bpipe\b", t, re.I):
        size = _inch(t)
        sch = re.search(r"sch(?:edule)?\.?\s*(\d{2})\s*s?\b", t, re.I)
        table = PIPE.get(sch.group(1) if sch else "40")
        if size and table and size in table:
            return table[size], f'pipe {size:g}" Sch {sch.group(1) if sch else "40 (assumed)"}'
    m = re.search(r"\b(?:rod|round\s*bar|rb)\b.*?(?:dia\.?|ø|Ø|⌀)\s*(\d{1,3})|(?:ø|Ø|⌀)\s*(\d{1,3})\s*(?:mm)?\s*(?:rod|bar)", t, re.I)
    if m:
        d = float(m.group(1) or m.group(2))
        return round(math.pi * d * d / 4 * 7.85e-3, 3), f"round bar d{d:g}"
    return None
