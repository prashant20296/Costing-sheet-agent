"""Inventory of order (job) folders: which files each won job has, focused on RFQ and costing.

Order folders are named by sales-order number (the 'Title' column of the Sales Order List), and the
list's 'Inquiry Ref.' column links each order to its inquiry. Newer orders follow a numbered template
("01. Contract/01. RFQ from Client", "02. Estimation Sheets", "05. Project BOM" ...); older ones have
free folder names ("Offer", "BOM", "DRAWINGS"). Many template folders are empty.

Each file gets one role, from folder path and name. Roles that matter for costing:
  rfq            what the customer sent
  uem_costing    UEM's estimate (costing / estimation sheet)
  uem_offer      UEM's offer
  project_bom    the BOM used to build the job      } "actual": standard sizes,
  cutting_plan   nesting / cutting plan              } real quantities and weights
  supplier_po    what was bought (purchase orders)   }
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .manifest import id_from_name

CAD = {".dwg", ".dxf", ".step", ".stp", ".igs", ".dgn", ".bak", ".sldprt", ".sldasm"}
XL = {".xlsx", ".xlsm", ".xls", ".csv"}

# (role, regex on the lower-case relative path incl. file name, allowed extensions or None); first match wins
RULES = [
    ("uem_costing", r"costing|estimation\s*sheet|cost\s*sheet|price\s*(sheet|summary)", XL),
    ("cutting_plan", r"cutting\s*plan|nesting|cutting\s*list", None),
    ("project_bom", r"project\s*bom|(?<![a-z])(bom|mto|boq)(?![a-z])|bill\s*of\s*material|material\s*take", None),
    ("supplier_po", r"purchase\s*order|(?<![a-z])lpo(?![a-z])|supplier\s*quot", None),
    ("weight", r"weight", XL),
    ("rfq", r"rfq|enquiry|inquiry|client\s*drawings|tender", None),
    ("uem_offer", r"offer|proposal|quotation", {".pdf", ".docx", ".doc"}),
    ("uem_costing", r"estimation", XL),
    ("client_po", r"(^|/)(po|client\s*po|sales\s*order[^/]*)/|(?<![a-z])po(?![a-z])", None),
    ("drawing", r"drawing|(?<![a-z])(ifc|gad|ga|drg|dwg)(?![a-z])", {".pdf"}),
    ("delivery", r"deliver|(?<![a-z])do(?![a-z])|gate\s*pass|packing|invoice|customs", None),
    ("quality", r"quality|inspection|itp|mrb|mtc|wps|pqr|ndt|nde|paint|galvani|certificate|fat", None),
]
COSTING_ROLES = ("rfq", "uem_costing", "uem_offer", "project_bom", "cutting_plan", "supplier_po", "weight")


def role_of(rel_path: str) -> str:
    low = rel_path.replace("\\", "/").lower()
    ext = Path(low).suffix
    if ext in CAD:
        return "cad"
    for role, pat, exts in RULES:
        if (exts is None or ext in exts) and re.search(pat, low):
            return role
    if ext in {".jpg", ".jpeg", ".png", ".heic"}:
        return "photo"
    return "other"


@dataclass
class OrderFile:
    order: str
    rel_path: str
    ext: str
    size_kb: float
    role: str
    id_in_name: str | None


def scan_order(order: str, folder: Path) -> tuple[list[OrderFile], int]:
    """Files of one order folder, plus the number of empty sub-folders."""
    files, empty = [], 0
    for p in sorted(folder.rglob("*")):
        if p.is_dir():
            if not any(p.iterdir()):
                empty += 1
            continue
        if p.name.startswith(("~$", ".")):
            continue
        rel = str(p.relative_to(folder))
        files.append(OrderFile(order, rel, p.suffix.lower(), round(p.stat().st_size / 1024, 1),
                               role_of(rel), id_from_name(p.name)))
    return files, empty


_MM = re.compile(r"\((\d+(?:\.\d+)?)\s*mm\)", re.I)


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def bom_values(row_values: str, part_no: str) -> tuple[float | None, tuple[float, float] | None]:
    """Thickness (mm) and net size (m, long side first) from one order-BOM row joined with ' | '.

    Two row shapes are known:
      'Vertical stand low (6 mm) | 58000002 | 24 ...'                    -> thickness only
      '1 | 58000001 | 58000001 | Anchor plate | 0.3 | 0.45 | 20 | ...'  -> L, W (m), thickness (mm):
                                                                            the 3 numbers after the name
    """
    t = _MM.search(row_values)
    if t:
        return float(t.group(1)), None
    cells = [c.strip() for c in row_values.split(" | ")]
    idx = [i for i, c in enumerate(cells) if _num(c) is None and part_no not in c]
    if idx:
        nums = [_num(c) for c in cells[idx[-1] + 1: idx[-1] + 4]]
        if len(nums) == 3 and None not in nums and nums[0] < 15 and nums[1] < 15 and 0 < nums[2] <= 50:
            return nums[2], (max(nums[:2]), min(nums[:2]))
    return None, None


def inquiry_ids(text) -> list[str]:
    """5-digit inquiry numbers (10000-14999) in an 'Inquiry Ref.' cell; it may hold several."""
    return re.findall(r"(?<!\d)(1[0-4]\d{3})(?!\d)", str(text or ""))
