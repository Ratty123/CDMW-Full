"""Cloth and jiggle of an open item set: read per file, kept in the set, written per file."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.cloth import PacClothRule
from cdmw.domain.mesh.jiggle import PacJiggleRule
from cdmw.modding.pac_cloth import apply_pac_cloth_rules
from cdmw.modding.pac_jiggle import apply_pac_jiggle_rules
from cdmw.services.mesh_archive_refit import (
    archive_refit_snapshots, load_archive_refit_context, save_archive_refit_context)
from cdmw.services.mesh_asset_context import ITEM_SET_REASON
from cdmw.services.mesh_item_set_editing import set_item_set_inclusion
from cdmw.services.mesh_rust_cloth import cloth_ui_state, physics_detection_ui_state
from cdmw.services.mesh_rust_cloth_paint import cloth_paint_state
from cdmw.services.mesh_rust_jiggle import jiggle_ui_state
from cdmw.services.mesh_rust_physics_profiles import physics_profiles_ui_state
from cdmw.services.mesh_rust_replacement import replacement_ui_state, run_replacement_command
from tests.test_mesh_item_set_editing import _set, _set_editors
from tests.test_mesh_jiggle import jiggle_fixture
from tests.test_mesh_rust_authoring import _request


@pytest.fixture
def editor(tmp_path, monkeypatch):
    """A real editor on an open set of two files that both have cloth and jiggle."""
    monkeypatch.setattr("tests.test_mesh_rust_authoring_exact_output._pac_fixture", lambda **_kw: jiggle_fixture())
    with _set_editors(tmp_path, monkeypatch) as (_authority, _key, open_editor):
        yield open_editor()


def _state(editor):
    replacement = replacement_ui_state(editor)
    cloth, jiggle = cloth_ui_state(editor, replacement), jiggle_ui_state(editor, replacement)
    profiles = physics_profiles_ui_state(editor, replacement)
    return SimpleNamespace(replacement=replacement, cloth=cloth, jiggle=jiggle, profiles=profiles,
                           physics=physics_detection_ui_state(replacement, cloth, jiggle, profiles)["parts"])


def _context(editor):
    return editor.shadow_service._session(editor.shadow_session_id).archive_refit_context


def _built(editor):
    snapshot = editor.shadow_service.capture_export_snapshot(editor.shadow_session_id)
    return [(component.original_data, *editor.shadow_service.rebuild_result_from_snapshot(component))
            for _entry, component in archive_refit_snapshots(snapshot)]


def _edit(editor, command, part, **args):
    return run_replacement_command(editor, command, {"part_ids": [part["id"]], **args}, None)


def test_each_part_of_a_set_shows_the_physics_of_its_own_file(editor):
    state = _state(editor)
    assert len(state.physics) == 2
    for row in state.physics:
        # The fixture binds its vertices to guides, but has no guide mesh to read them from.
        assert row["kind"] == "guide" and "3/9 header" in row["reason"]
        assert any(row["guide_counts"]) and any(row["jiggle_counts"])
    assert state.cloth["available"] and state.jiggle["available"]
    assert len({part["id"] for part in state.cloth["parts"]}) == 2


def test_a_part_is_matched_with_the_guides_and_profiles_of_its_file_only(editor):
    state = _state(editor)
    top = max(part["max_guide_index"] for part in state.cloth["inspected_parts"])
    guides = {"status": "available", "guide_count": top + 1, "fixed_count": 1, "default_profile_mode": "spline"}
    first, second = state.cloth["inspected_parts"]
    first["guides"], second["guides"] = guides, {**guides, "guide_count": top}
    state.profiles["profiles"] = [{"path": "cloak.xml", "authored": {"simulationmode": "cloth"}}]
    state.profiles["parts"][0]["bindings"] = [
        {"variant": "0", "profile": "Cloak", "path": "cloak.xml", "material": "", "reason": ""}]
    rows = physics_detection_ui_state(state.replacement, state.cloth, state.jiggle, state.profiles)["parts"]
    assert [row["kind"] for row in rows] == ["cloth", "guide"]
    assert rows[1]["reason"] == "guide_indices_out_of_range"


def test_the_tools_that_need_one_file_say_so(editor):
    state = _state(editor)
    assert state.cloth["one_piece_reason"] == state.jiggle["one_piece_reason"] == ITEM_SET_REASON
    assert not state.profiles["available"] and state.profiles["reason"] == ITEM_SET_REASON
    decoded = state.jiggle["decoded"]
    assert not decoded["available"] and decoded["cloth"]["reason"] == ITEM_SET_REASON
    paint = cloth_paint_state(editor.shadow_service._session(editor.shadow_session_id))
    assert not paint["pins_supported"] and paint["reason"] == ITEM_SET_REASON
    from cdmw.services.mesh_collision_volumes import collision_volume_ui_state
    assert collision_volume_ui_state(editor, state.replacement)["sources"] == []
    for command in ("replacement_guides", "replacement_physics_profile", "replacement_weapon_collisions"):
        with pytest.raises(ValueError, match="Open one piece on its own"):
            _edit(editor, command, state.cloth["parts"][0])
    with pytest.raises(ValueError, match="Open one piece on its own"):
        _edit(editor, "replacement_jiggle", state.jiggle["parts"][0], bone_slots=[0], reset=True)


def test_an_edit_reaches_only_its_own_file_and_undoes_in_one_step(editor):
    service, key = editor.shadow_service, editor.shadow_session_id
    cloth, jiggle = PacClothRule(.5), PacJiggleRule(None, .25)
    first, second = _state(editor).cloth["parts"]
    _edit(editor, "replacement_cloth", second, rule=cloth.to_dict())
    _edit(editor, "replacement_jiggle", second, rule=jiggle.to_dict())
    state = _state(editor)
    assert [part["rule"] for part in state.cloth["parts"]] == [None, cloth.to_dict()]
    assert [part["rule"] for part in state.jiggle["parts"]] == [None, jiggle.to_dict()]

    (source, untouched, _), (_, edited, report) = _built(editor)
    assert untouched.data == source
    assert edited.data == apply_pac_jiggle_rules(apply_pac_cloth_rules(source, {0: cloth}), {0: jiggle})
    assert edited.data != source and not report.byte_identical and report.changed_byte_ranges
    assert report.rebuilt_asset_hash.lower() == hashlib.sha256(edited.data).hexdigest()

    service.undo(key)
    assert _context(editor).physics_rules[0][1:] == (cloth, None)
    service.redo(key)
    assert _context(editor).physics_rules[0][1:] == (cloth, jiggle)
    _edit(editor, "replacement_cloth", second, reset=True)
    _edit(editor, "replacement_jiggle", second, reset=True)
    assert _context(editor).physics_rules == ()


def test_the_same_edit_again_adds_no_undo_step(editor):
    part = _state(editor).cloth["parts"][0]
    session = editor.shadow_service._session(editor.shadow_session_id)
    _edit(editor, "replacement_cloth", part, rule=PacClothRule(.5).to_dict())
    steps, revision = len(session.undo_stack), session.revision
    _edit(editor, "replacement_cloth", part, rule=PacClothRule(.5).to_dict())
    assert (len(session.undo_stack), session.revision) == (steps, revision)


def test_finish_keeps_the_edits(editor):
    part = _state(editor).cloth["parts"][1]
    _edit(editor, "replacement_cloth", part, rule=PacClothRule(.5).to_dict())
    editor.finish(_request(editor, "finish_request", 2))
    authority = editor.authoritative_service._session(editor.authoritative_session_id)
    assert [row[1] for row in authority.archive_refit_context.physics_rules] == [PacClothRule(.5)]


def test_a_part_left_out_of_the_mod_takes_no_physics_edit(editor):
    part = _state(editor).cloth["parts"][1]
    _edit(editor, "replacement_cloth", part, rule=PacClothRule(.5).to_dict())
    set_item_set_inclusion(editor.shadow_service, editor.shadow_session_id, [part["id"]], False)
    with pytest.raises(ValueError, match="Choose included parts"):
        _edit(editor, "replacement_cloth", part, rule=PacClothRule(.1).to_dict())
    snapshot = editor.shadow_service.capture_export_snapshot(editor.shadow_session_id)
    assert [component.asset_physics_rules for _entry, component in archive_refit_snapshots(snapshot)] == [(), ()]


@pytest.mark.parametrize("args", [
    {"part_ids": ["nobody"], "rule": PacClothRule(.5).to_dict()}, {"part_ids": [], "reset": True},
    {"reset": "yes"}, {"rule": {"amount": 2, "fixed_above": None, "fade": 0}}, {},
])
def test_invalid_edits_change_nothing(editor, args):
    part = _state(editor).cloth["parts"][0]
    with pytest.raises(ValueError):
        run_replacement_command(editor, "replacement_cloth", {"part_ids": [part["id"]], **args}, None)
    assert _context(editor).physics_rules == ()


def test_a_draft_keeps_the_edits_and_refuses_parts_it_does_not_hold(editor, tmp_path):
    first, second = _state(editor).cloth["parts"]
    _edit(editor, "replacement_cloth", first, rule=PacClothRule(.5, 1.0, .2).to_dict())
    _edit(editor, "replacement_jiggle", second, rule=PacJiggleRule(.5, .25).to_dict())
    context = _context(editor)
    payload = json.loads(json.dumps(save_archive_refit_context(context, tmp_path / "draft", None)))
    assert load_archive_refit_context(payload, tmp_path / "draft").physics_rules == context.physics_rules
    payload["physics_rules"][0]["part"] = "nobody:0"
    with pytest.raises(ValueError, match="not in the set"):
        load_archive_refit_context(payload, tmp_path / "draft")


def test_a_draft_without_physics_edits_is_written_as_before(tmp_path):
    _source, service, key, context = _set(tmp_path)
    try:
        assert "physics_rules" not in save_archive_refit_context(context, tmp_path / "draft", None)
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_a_jiggle_transfer_owns_the_set_s_jiggle(editor):
    from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY

    session = editor.shadow_service._session(editor.shadow_session_id)
    session.archive_refit_context = session.archive_refit_context.with_refit_extension(
        JIGGLE_TRANSFER_KEY, {"strength": 1.0})
    state = _state(editor)
    assert not state.jiggle["available"] and "Morph & Refit" in state.jiggle["reason"]
    assert state.cloth["available"]
