"""Rate table for the P2 budget check: past jobs with a weighed costing, their skid kind and AED/kg.

usage: python scripts/build_skid_kind_rates.py
Kind comes from each job's own proposal profile (data/interim/skid_profiles_pkg2_proposals.pkl, written by
scripts/trial_skid_analogue.py read). Writes data/interim/skid_kind_rates_pkg2.csv (read by draft-rfq --package 2).
"""
import pickle
import sys
from pathlib import Path

sys.path.insert(0, "src")
from costing_agent.skid_profile import KIND_RATES, build_kind_rates  # noqa: E402

P = Path("data/interim/skid_profiles_pkg2_proposals.pkl")
proposals = pickle.loads(P.read_bytes()) if P.is_file() else {}
t = build_kind_rates(Path("data/interim/packages/pkg2/batch"), proposals)
print(t.groupby("kind")["rate_per_kg"].agg(["count", "median"]).round(1).to_string())
print(f"\n{len(t)} jobs -> {KIND_RATES}")
