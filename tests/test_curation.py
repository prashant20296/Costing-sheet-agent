from pathlib import Path

import pytest

from costing_agent.curation import excluded, load_curation

REPO = Path(__file__).resolve().parent.parent


def test_real_curation_file_loads():
    cur = load_curation(REPO / "curation.toml")
    assert "13269" in excluded(cur)
    assert cur["13846"][0]["target"] == "Heavy Steel"


def test_unknown_action_is_an_error(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[[issue]]\ninquiry = "1"\naction = "exlcude"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="exlcude"):
        load_curation(f)