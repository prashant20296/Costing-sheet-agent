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

def test_part_overrides(tmp_path):
    from costing_agent.curation import part_overrides
    f = tmp_path / "c.toml"
    f.write_text('[[part]]\npart_no = "5690015"\nthick_mm = 6.0\nnote = "check"\n', encoding="utf-8")
    assert part_overrides(f)["5690015"]["thick_mm"] == 6.0
    f.write_text('[[part]]\npart_no = "1"\nthick_mm = 6.0\n', encoding="utf-8")
    import pytest
    with pytest.raises(ValueError):
        part_overrides(f)
