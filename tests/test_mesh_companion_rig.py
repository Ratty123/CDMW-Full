"""Weights in a CDMW companion file are slots of the source model's palette until something names the bones."""

from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pytest

from cdmw.domain.mesh.skin_policy import SkinningChoice
from cdmw.modding.mesh_exporter import export_obj
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.services.mesh_companion_rig import name_companion_rig
from cdmw.services.mesh_replacement_import import (
    compose_import, initial_replacement_state, mesh_with_part_ids, prepare_import,
)
from cdmw.services.mesh_replacement_output import prepare_replacement_output
from cdmw.services.mesh_skinning_preflight import preflight_imported_skin
from cdmw.ui.new_item.model_import import load_model_import_source
from tests.test_mesh_displayed_shape_exchange import PATH, _points, character, opened  # noqa: F401 - fixtures


def _obj(character, folder, *, displayed=True, change=None):
    """The character as an OBJ with its companion, which ``change`` may rewrite."""
    mesh = parse_mesh(character.data, PATH)
    mesh._cdmw_original_data = character.data
    if displayed:
        mesh = character.appearance.to_neutral(mesh)
        mesh._cdmw_original_data = character.data
        mesh._cdmw_neutral_appearance = character.appearance
    path = Path(export_obj(mesh, str(folder), "model")[0])
    companion = Path(f"{path}.meta.json")
    payload = json.loads(companion.read_text(encoding="utf-8"))
    assert payload["source_asset_hash"]
    if change is not None:
        change(payload)
        companion.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _before_shapes_were_recorded(payload):
    """What a Mesh Editor package from an earlier version says: nothing about its shape."""
    del payload["neutral_appearance"]
    payload["export_snapshot"] = {"revision": 1}


def _another_file(payload):
    payload["source_asset_hash"] = "0" * 64


def _read(path):
    source = load_model_import_source(path)
    try:
        return source.raw_import_mesh
    finally:
        source.cleanup()


def _replacement(character, opened, path, *, displayed):
    snapshot = opened.service.capture_export_snapshot(opened.sid)
    state = replace(initial_replacement_state(snapshot), neutral_appearance=character.appearance,
                    neutral_coordinates=displayed)
    mesh = mesh_with_part_ids(snapshot, state)
    if displayed:
        mesh = character.appearance.to_neutral(mesh)
    snapshot = replace(snapshot, mesh=mesh, replacement_state=state)
    pending = prepare_import(snapshot, path)
    composed, state = compose_import(pending, tuple(part.part_id for part in state.parts))
    output = prepare_replacement_output(replace(snapshot, mesh=composed, replacement_state=state)).data
    return pending, parse_mesh(output, PATH)


@pytest.mark.parametrize("session_displayed", [True, False])
@pytest.mark.parametrize("case", ["displayed", "bind", "unrecorded"])
def test_replacement_keeps_place_and_weights(character, opened, tmp_path, case, session_displayed):
    path = _obj(character, tmp_path, displayed=case != "bind",
                change=_before_shapes_were_recorded if case == "unrecorded" else None)
    pending, output = _replacement(character, opened, path, displayed=session_displayed)
    assert pending.skin_policy == "preserve"
    np.testing.assert_allclose(_points(output), _points(character.bind), atol=2e-3)
    for part, source in zip(output.submeshes, character.bind.submeshes):
        for bones, weights, bones2, weights2 in zip(part.bone_indices, part.bone_weights,
                                                    source.bone_indices, source.bone_weights):
            assert dict(zip(bones, weights)) == pytest.approx(dict(zip(bones2, weights2)), abs=2 / 255)


@pytest.mark.parametrize("policy", ["preserve", "transfer"])
@pytest.mark.parametrize("case", ["displayed", "bind", "unrecorded"])
def test_new_item_accepts_the_same_files(character, tmp_path, case, policy):
    path = _obj(character, tmp_path, displayed=case != "bind",
                change=_before_shapes_were_recorded if case == "unrecorded" else None)
    mesh, dropped, notes = name_companion_rig(_read(path), character.data, character.skeleton, character.appearance)
    assert (dropped, notes) == ((), ())
    mapped, _reports = preflight_imported_skin(
        mesh, character.data, character.skeleton, PATH, appearance=character.appearance,
        choices=[SkinningChoice(index, policy) for index in range(len(mesh.submeshes))])
    np.testing.assert_allclose(_points(mapped), _points(character.bind), atol=2e-3)


@pytest.mark.parametrize("known_skeleton", [True, False])
def test_weights_nothing_can_name_are_dropped_with_a_note(character, opened, tmp_path, known_skeleton):
    path = _obj(character, tmp_path, displayed=False, change=_another_file)
    source = _read(path)
    before = [list(part.bone_indices) for part in source.submeshes]
    mesh, dropped, notes = name_companion_rig(
        source, character.data, character.skeleton if known_skeleton else None, character.appearance)
    assert dropped == (0, 1)
    assert "nearest surface" in notes[0]
    assert not any(part.bone_indices or part.bone_weights for part in mesh.submeshes)
    assert [list(part.bone_indices) for part in source.submeshes] == before, "the imported mesh is not changed"

    pending, output = _replacement(character, opened, path, displayed=False)
    assert any("nearest surface" in note for note in pending.skin_notes)
    np.testing.assert_allclose(_points(output), _points(character.bind), atol=2e-3)


def test_a_model_without_a_companion_is_left_alone(character, tmp_path):
    path = _obj(character, tmp_path, displayed=False)
    Path(f"{path}.meta.json").unlink()
    mesh = _read(path)
    assert name_companion_rig(mesh, character.data, character.skeleton, character.appearance) == (mesh, (), ())
