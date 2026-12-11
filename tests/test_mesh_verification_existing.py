"""Verify the original 0022 hair trim without launching or mounting anything."""
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from scripts.mesh_verification import existing


def test_tip_lift_is_monotone_and_stops_before_the_crown():
    f = existing._trim_y
    assert f(1.59) == pytest.approx(1.602)
    assert f(1.64) == pytest.approx(1.646)
    assert f(1.69) == 1.69 and f(1.84) == 1.84
    heights = [f(i / 1000) for i in range(1580, 1876)]
    assert all(a < b for a, b in zip(heights, heights[1:]))


def test_existing_hair_rejects_unsafe_destinations_and_wrong_donor(tmp_path, monkeypatch):
    game = tmp_path / "game"
    keep = tmp_path / "existing" / "keep"
    keep.parent.mkdir()
    keep.write_bytes(b"saved")
    monkeypatch.setattr(existing, "_entries", lambda *_: pytest.fail("opened game before checking output"))
    for path in (game, game / "mods", tmp_path, keep.parent):
        with pytest.raises(ValueError, match="output|Output"):
            existing.run(game, path)
    assert keep.read_bytes() == b"saved" and not game.exists()
    monkeypatch.setattr(existing, "pac_cloth_lods", lambda _: ())
    with pytest.raises(ValueError, match="Wrong donor"):
        existing._trim(b"")


@pytest.mark.real_game
def test_original_0022_changes_only_card_heights_and_preserves_every_binding(tmp_path):
    root = os.getenv("CDMW_GAME_ROOT")
    if not root:
        pytest.skip("Set CDMW_GAME_ROOT to the installed game directory")
    game = Path(root)
    report = existing.run(game, tmp_path)
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    target = tmp_path / "0009" / existing.PAC
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [target]
    edited = target.read_bytes()
    assert sha256(edited).hexdigest() == report["output_sha256"] != report["source_sha256"]
    assert report["non_height_bytes_identical"] and report["guides"] == 279 and report["bindings"] == 38543
    assert [row["lifted"] for row in report["lods"]] == [6617, 2702, 1386, 215]
    original = existing.read_archive_entry_data(existing._entries(game, (existing.PAC,))[existing.PAC])[0]
    levels = existing.pac_cloth_lods(original)
    # Inject a change into the scalp's jiggle byte, outside the height words.
    corrupt = bytearray(edited)
    corrupt[levels[0].submeshes[0].source_vertex_offsets[0] + 38] ^= 1
    with pytest.raises(ValueError, match="outside"):
        existing._verify(original, bytes(corrupt), levels)
