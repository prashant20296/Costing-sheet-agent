"""Print every non-empty cell of one tab: address=value [formula]."""
import sys

import openpyxl

path, tab = sys.argv[1], sys.argv[2]
first = int(sys.argv[3]) if len(sys.argv) > 3 else 1
last = int(sys.argv[4]) if len(sys.argv) > 4 else 60

values = openpyxl.load_workbook(path, data_only=True)[tab]    # results Excel last calculated
formulas = openpyxl.load_workbook(path)[tab]                  # the formulas themselves
for r in range(first, last + 1):
    out = []
    for c in values[r]:
        if c.value in (None, ""):
            continue
        txt = f"{c.value:,.2f}" if isinstance(c.value, float) else str(c.value)[:18]
        f = formulas[c.coordinate].value
        if isinstance(f, str) and f.startswith("="):
            txt += f" [{f[:25]}]"
        out.append(f"{c.coordinate}={txt}")
    if out:
        print("  ".join(out))