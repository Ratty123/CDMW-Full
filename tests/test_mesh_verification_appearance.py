"""Outfit verification is offline. Real-asset runs are opt-in and never mount a mod."""
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.core.pac_xml_standard_material import PlainMaterial, plain_material_xml
from cdmw.modding import pac_jiggle
from scripts.mesh_verification import appearance as trial


def test_refuse_unsafe_or_incomplete_trials_before_reading_game(tmp_path, monkeypatch):
    game = tmp_path / "game"
    output = tmp_path / "out"
    output.mkdir()
    sentinel = output / "keep"
    sentinel.write_bytes(b"existing")
    monkeypatch.setattr(trial, "_entries", lambda *_: pytest.fail("opened game before validating request"))
    for path in (game, game / "mods", tmp_path, output):
        with pytest.raises(ValueError, match="Output"):
            trial.run(game, path, "shader")
    with pytest.raises(ValueError, match="Unknown case"):
        trial.run(game, tmp_path / "new", "unlisted")
    with pytest.raises(ValueError, match="executable"):
        trial.run(game, tmp_path / "new", "blender")
    assert sentinel.read_bytes() == b"existing" and not game.exists()


def test_shader_requires_both_belts_and_keeps_unrelated_material():
    material = plain_material_xml(PlainMaterial(base="texture/base.dds", normal="texture/normal.dds"))

    def source(*names):
        return "".join(f'<SkinnedMeshMaterialWrapper _subMeshName="{n}">{material}</SkinnedMeshMaterialWrapper>'
                       for n in names).encode()

    with pytest.raises(ValueError, match="Both equipment"):
        trial._shader(source(trial.BELTS[0], trial.TUNIC))
    data = source(*trial.BELTS, trial.TUNIC)
    files, metrics = trial._shader(data)
    assert list(files) == [trial.UPPER_XML]
    edited = trial.control_material_sources(files[trial.UPPER_XML].decode())
    assert all(edited[name][1]["_glassColor"].upper() == metrics["glass_rgba"] for name in trial.BELTS)
    assert edited[trial.TUNIC] == trial.control_material_sources(data.decode())[trial.TUNIC]


def test_jiggle_only_changes_active_tunic_nibbles_at_each_lod(monkeypatch):
    levels = [SimpleNamespace(submeshes=[
        SimpleNamespace(name=name, vertices=[(0, 0, 0)], source_vertex_offsets=[40 * (3 * lod + i)])
        for i, name in enumerate((*trial.BELTS, trial.TUNIC))]) for lod in range(4)]
    monkeypatch.setattr(trial, "pac_cloth_lods", lambda _: levels)
    monkeypatch.setattr(pac_jiggle, "pac_cloth_lods", lambda _: levels)
    data = bytearray([0xA1] * (40 * 12))
    data[-2] = 0xAF
    files, metrics = trial._jiggle(bytes(data))
    expected = bytearray(data)
    expected[118::120] = b"\xAF" * 4
    assert files == {trial.UPPER: bytes(expected)}
    assert metrics["changed_vertices_by_lod"] == [1, 1, 1, 0]
    with pytest.raises(ValueError, match="active low nibbles"):
        trial._jiggle(bytes(expected))
    expected[118] = 0xBF
    monkeypatch.setattr(trial, "apply_pac_jiggle_rules", lambda *_: bytes(expected))
    with pytest.raises(ValueError, match="active low nibbles"):
        trial._jiggle(bytes(data))
    levels[1].submeshes[0].name = "unexpected"
    with pytest.raises(ValueError, match="parts or LODs"):
        trial._jiggle(bytes(data))


def test_belt_validation_rejects_unrelated_or_missing_changes(monkeypatch):
    from copy import deepcopy

    base = [SimpleNamespace(submeshes=[
        SimpleNamespace(name=name, vertices=[(-1, -1, -1), (1, 1, 1)], source_vertex_offsets=[0, 40],
                        faces=[], bone_weights=[], bone_indices=[]) for name in (*trial.BELTS, trial.TUNIC)])
        for _ in range(4)]
    original = bytes([255] * 80)
    edited = deepcopy(base)
    monkeypatch.setattr(trial, "pac_cloth_lods", lambda data: base if data is original else edited)
    result = bytearray(original)
    with pytest.raises(ValueError, match="displacement"):
        trial._check_belt(original, result)
    edited[0].submeshes[0].vertices = [(-0.99, -0.90, -0.99), (0.99, 0.90, 0.99)]
    assert trial._check_belt(original, result)["max_coordinate_error"] == 0
    result[38] = 0
    with pytest.raises(ValueError, match="Cloth or jiggle"):
        trial._check_belt(original, result)
    result[38] = 255
    edited[2].submeshes[2].bone_weights = [[0.5]]
    with pytest.raises(ValueError, match="Topology or skinning"):
        trial._check_belt(original, result)


@pytest.mark.real_game
@pytest.mark.parametrize("case, paths", [("shader", [trial.UPPER_XML]), ("cloth", [trial.LOWER, trial.LOWER_XML]),
                                        ("jiggle", [trial.UPPER]), ("blender", [trial.UPPER])])
def test_installed_outfit_roundtrip(tmp_path, case, paths):
    game = os.getenv("CDMW_GAME_ROOT")
    blender = os.getenv("CDMW_TEST_BLENDER_EXE")
    if not game or (case == "blender" and not blender):
        pytest.skip("Set CDMW_GAME_ROOT and, for Blender, CDMW_TEST_BLENDER_EXE")
    output = tmp_path / case
    report = trial.run(Path(game), output, case, Path(blender) if blender else None)
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert report["files"] == [f"0009/{path}" for path in paths]
    assert sorted(p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()) == report["files"]
    for path in paths:
        digest = sha256((output / "0009" / path).read_bytes()).hexdigest()
        assert report["source_sha256"][path] != digest == report["output_sha256"][path]
    if case == "cloth":
        assert report["guide_count"] == report["free"] + report["pinned"]
        assert report["guide_triangles"] > 0 and report["profile"] == "Lower_Fabric"
    elif case == "blender":
        assert report["route"] == "edit" and report["cloth_bindings_preserved"] > 0
        assert report["geometry_only"] and report["belt_vertices"] > 0
        fit = report["fit"]
        assert fit["after"]["p95"] <= fit["before"]["p95"]
        assert fit["after"]["tunic_crossings"] <= fit["before"]["tunic_crossings"]
        assert fit["after"]["strap_crossings"] <= fit["before"]["strap_crossings"]
    elif case == "shader":
        assert report["materials"] == list(trial.BELTS)
    else:
        assert report["retained"] == 0 and report["changed_vertices"] > 0


@pytest.mark.real_game
def test_installed_skinned_blender_edit_preserves_the_tunic_and_its_mixed_bindings():
    game = os.getenv("CDMW_GAME_ROOT")
    blender = os.getenv("CDMW_TEST_BLENDER_EXE")
    if not game or not blender:
        pytest.skip("Set CDMW_GAME_ROOT and CDMW_TEST_BLENDER_EXE")
    entries = trial._entries(Path(game), (*trial.INPUTS["blender"], trial.SKELETON))
    inputs = {path: trial.read_archive_entry_data(entry)[0] for path, entry in entries.items()}
    _, report = trial._blender(inputs, entries, Path(blender), load_skeleton=True)
    assert not report["geometry_only"] and report["cloth_bindings_preserved"] > 0
    assert report["max_coordinate_error"] < 0.0001


@pytest.mark.real_game
def test_original_oversized_belt_fails_fit_even_when_it_clears_the_body():
    from copy import deepcopy

    game = os.getenv("CDMW_GAME_ROOT")
    if not game:
        pytest.skip("Set CDMW_GAME_ROOT to the installed game directory")
    entry = trial._entries(Path(game), trial.INPUTS["blender"])[trial.UPPER]
    original = trial.pac_cloth_lods(trial.read_archive_entry_data(entry)[0])[0]
    edited = deepcopy(original)
    belt = edited.submeshes[0]
    center = [(max(axis) + min(axis)) / 2 for axis in zip(*belt.vertices)]
    belt.vertices[:] = [tuple(m + (v - m) * s for m, v, s in zip(center, vertex, (1.28, 1.5, 1.28)))
                        for vertex in belt.vertices]
    with pytest.raises(ValueError, match="pulls away"):
        trial._belt_fit(original, edited)
