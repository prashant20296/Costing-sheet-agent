"""Known data problems, kept by hand in curation.toml (inquiry ids and short notes only)."""
from __future__ import annotations

import tomllib
from pathlib import Path

ACTIONS = {"exclude", "drop_band", "manual", "note", "no_offer_yardstick"}
# no_offer_yardstick = the costing is good training data, but the offer in the folder is not this job's
#                      measure (back-tests compare with the costing total instead)


def load_curation(path: str | Path = "curation.toml") -> dict[str, list[dict]]:
    """{inquiry_id: [issue, ...]}; a typo in an action stops with an error instead of being ignored."""
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    out: dict[str, list[dict]] = {}
    for issue in data.get("issue", []):
        if issue.get("action") not in ACTIONS:
            raise ValueError(f"{issue.get('inquiry')}: unknown action {issue.get('action')!r}")
        out.setdefault(str(issue["inquiry"]), []).append(issue)
    return out


def excluded(cur: dict[str, list[dict]]) -> set[str]:
    return {i for i, issues in cur.items() if any(x["action"] == "exclude" for x in issues)}

def part_overrides(path: str | Path = "curation.toml") -> dict[str, dict]:
    """{part_no: {thick_mm: ..., note: ...}} from [[part]] entries: a person's decision, kept flagged."""
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    out = {}
    for p in data.get("part", []):
        if "part_no" not in p or not p.get("note"):
            raise ValueError(f"part override needs part_no and a note: {p}")
        out[str(p["part_no"])] = p
    return out


def no_offer_yardstick(cur: dict[str, list[dict]]) -> set[str]:
    return {i for i, issues in cur.items() if any(x["action"] == "no_offer_yardstick" for x in issues)}
