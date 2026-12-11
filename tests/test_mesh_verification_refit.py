"""Owned geometry checks and optional installed-archive replay for the PHM outfit."""
import hashlib
import json
from pathlib import Path
import struct
from types import SimpleNamespace

import numpy as np
import pytest

from cdmw.modding.mesh_pac_builder import build_pac
from cdmw.modding.mesh_parser import parse_pac
from cdmw.modding.pac_cloth import pac_cloth_lods
from scripts.mesh_verification import refit
from tests.test_pac_cloth_guide_builder import guide_free_pac


def test_crossing_count_distinguishes_touch_from_penetration_in_both_directions():
    base = np.array([[(0., 0., 0.), (3., 0., 0.), (0., 3., 0.)]])
    piercing = np.array([[(1., 1., -1.), (1., 1., 1.), (1.5, 1., 1.)]])
    touching = piercing + (0., 0., 1.)
    # One crossing beyond the first block and one in the first block.
    other = np.vstack([piercing, np.repeat(base, 130, axis=0), touching, piercing, piercing + 4.])
    assert refit._crossings(base, other) == refit._crossings(other, base) == 2


@pytest.mark.parametrize("transfer", [True, False])
def test_readback_covers_each_lod_and_exposes_a_changed_jiggle_lane(transfer):
    original = guide_free_pac(lods=4)
    mesh = parse_pac(original, "trial.pac")
    mesh.submeshes[0].vertices[0] = (.25, 0., 0.)
    rebuilt = bytearray(build_pac(mesh, original))
    # Reproduce the same position in the reduced levels without depending on
    # the optional shape transfer module in the checkout running this test.
    for lod in pac_cloth_lods(original)[1:]:
        offset = lod.submeshes[0].source_vertex_offsets[0]
        if transfer:
            struct.pack_into("<H", rebuilt, offset, round(.25 * 32767))
    levels = refit._verify_lods(original, bytes(rebuilt), mesh, transfer)
    assert [level["parts"][0]["moved_vertices"] for level in levels] == [1, *([int(transfer)] * 3)]
    with pytest.raises(ValueError, match="unexpected shape transfer"):
        refit._verify_lods(original, bytes(rebuilt), mesh, not transfer)
    rebuilt[offset + 38] ^= 1
    with pytest.raises(ValueError, match="LOD 3 Part 0 changed protected vertex data"):
        refit._verify_lods(original, bytes(rebuilt), mesh, transfer)


def test_refit_requires_fresh_output_and_never_stages_in_game(tmp_path):
    game, output = tmp_path / "game", tmp_path / "case"
    game.mkdir()
    output.mkdir()
    (output / "saved.txt").write_text("unchanged")
    with pytest.raises(ValueError, match="outside"):
        refit.run(game, game / "0009")
    with pytest.raises(ValueError, match="fresh"):
        refit.run(game, output)
    assert (output / "saved.txt").read_text() == "unchanged"
    assert not list(game.iterdir())


def test_verified_bytes_are_only_written_to_the_equipped_garment_path(monkeypatch, tmp_path):
    game, output = tmp_path / "game", tmp_path / "case"
    entry = SimpleNamespace(pamt_path=game / "0009" / "0.pamt")
    monkeypatch.setattr(refit, "mounted_entries", lambda *_: {refit.TOP: entry, refit.BODY: entry})
    monkeypatch.setattr(refit, "_build", lambda *_: (b"verified", {"validation": "passed"}))
    assert refit.run(game, output)["validation"] == "passed"
    assert [p for p in output.rglob("*") if p.is_file()] == [output / "0009" / refit.TOP]
    assert (output / "0009" / refit.TOP).read_bytes() == b"verified"
    assert not game.exists()


@pytest.mark.real_game
def test_installed_phm_native_refit_roundtrip(tmp_path):
    from tools.placement_studio.corpus import game_root

    game = Path(game_root())
    if not (game / "meta/0.papgt").is_file():
        pytest.skip("needs the installed game")
    output = tmp_path / "refit"
    result = refit.run(game, output)
    json.dumps(result, allow_nan=False)
    assert result["validation"] == "passed"
    counts = result["static_lod0_crossing_pairs"]
    assert counts["after"]["outfit_body"] == 0
    assert all(counts["after"][key] < old for key, old in counts["before"].items())
    assert result["morph_and_fit"]["after"]["layer_spacing"]["minimum_current_gap"] > 0
    assert result["morph_and_fit"]["undo_redo_bake"] == "verified"
    assert len(result["lods"]) == 4
    path = output / "0009" / refit.TOP
    assert hashlib.sha256(path.read_bytes()).hexdigest() == result["output_sha256"]
    assert [p for p in output.rglob("*") if p.is_file()] == [path]
