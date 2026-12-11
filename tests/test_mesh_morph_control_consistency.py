"""Morph control edits against an owned mesh, temporary settings and the native evaluator."""

import json
from dataclasses import replace

import pytest

from cdmw.services.mesh_morph_draft import capture_morph_draft, load_morph_draft, persist_morph_draft
from cdmw.services.mesh_morph_profiles import list_mesh_morph_presets
from tests.test_mesh_morph_authoring_native import _positions, _sculpt, resident
from tests.test_mesh_morph_service import _author_command


def _add_head_slider(service, session_id):
    source = _author_command()
    assert service.apply_command(session_id, replace(
        source, params={**source.params, "definition_id": "head", "label": "Head"},
    )).ok


def test_unsaved_first_capture_cannot_become_a_plain_geometry_draft(resident):
    service, opener = resident
    sid = opener()
    session = service._session(sid)
    assert capture_morph_draft(service, session) is None
    assert service.capture_morph_baseline(sid, (0,))[0].ok
    assert _sculpt(service, sid, {0: (0, 1, 2)}, (0., 0., .3)).ok
    with pytest.raises(ValueError, match="Finish or cancel slider capture"):
        capture_morph_draft(service, session)
    assert service.cached_morph_state(sid).authoring_baseline_ready
    assert service.capture_authored_morph_definition(
        sid, profile_id="body", profile_name="Body", definition_id="chest", label="Chest",
    )[0].ok
    assert capture_morph_draft(service, session)["profile"]["profile_id"] == "body"


def test_save_selects_new_preset_and_slider_changes_clear_it(resident):
    service, opener = resident
    sid = opener()
    assert service.apply_command(sid, _author_command()).ok
    assert service.set_morph_value(sid, "volume", 32.)[0].ok
    service.save_morph_preset(sid, "original", "Original")
    assert service.cached_morph_state(sid).preset_id == "original"
    assert service.apply_cached_morph_preset(sid, "original")[0].ok
    service.save_morph_preset(sid, "copy", "Copy")
    assert service.cached_morph_state_from_runtime(sid).preset_id == "copy"
    assert service.apply_cached_morph_preset(sid, "original")[1].preset_id == "original"
    assert service.set_morph_value(sid, "volume", 37.)[1].preset_id == ""


def test_disk_refresh_does_not_resurrect_a_rejected_preset(resident):
    service, opener = resident
    sid = opener()
    assert service.apply_command(sid, _author_command()).ok
    service.save_morph_preset(sid, "saved", "Saved")
    path = service._profile_root() / "presets/resident-body/saved.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["values"]["volume"] = True
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert not service.morph_state(sid).available_presets
    assert not service.cached_morph_state_from_runtime(sid).available_presets
    with pytest.raises(ValueError, match="Unknown cached"):
        service.apply_cached_morph_preset(sid, "saved")


def test_legacy_preset_does_not_zero_a_new_slider_after_profile_edit(resident):
    service, opener = resident
    sid = opener()
    assert service.apply_command(sid, _author_command()).ok
    service.save_morph_preset(sid, "old", "Old")
    service.prime_morph_profile_cache(sid, freeze=True)
    _add_head_slider(service, sid)
    assert service.set_morph_value(sid, "head", 62.)[0].ok
    state = service.cached_morph_state_from_runtime(sid)
    assert state.available_presets == ()
    before = _positions(service, sid, 0)
    history = service.history_usage(sid)["undo_count"]
    with pytest.raises(ValueError, match="value for every slider"):
        service.apply_cached_morph_preset(sid, "old")
    assert service.history_usage(sid)["undo_count"] == history
    assert _positions(service, sid, 0) == before
    assert dict(service.cached_morph_state(sid).values)["head"] == 62.
    presets, diagnostics = list_mesh_morph_presets(
        service._profile_root(), service._morph_sessions[sid].profile,
    )
    assert not presets and any("value for every slider" in msg for msg in diagnostics)


def test_renaming_a_slider_cannot_replace_another_slider(resident):
    service, opener = resident
    sid = opener()
    assert service.apply_command(sid, _author_command()).ok
    _add_head_slider(service, sid)
    prior = service.cached_morph_state(sid)
    history = service.history_usage(sid)["undo_count"]
    source = _author_command()
    with pytest.raises(ValueError, match="Another slider"):
        service.apply_command(sid, replace(source, params={
            **source.params, "definition_id": "head", "label": "Head",
            "source_definition_id": "volume", "preserve_selection": True,
        }))
    assert service.cached_morph_state(sid).definitions == prior.definitions
    assert service.history_usage(sid)["undo_count"] == history


@pytest.mark.parametrize("damage", ["profile", "range", "macro", "manual", "effective"])
def test_draft_rejects_mismatched_runtime_before_installation(resident, tmp_path, damage):
    service, opener = resident
    sid = opener()
    assert service.apply_command(sid, _author_command()).ok
    assert service.set_morph_value(sid, "volume", 32.)[0].ok
    session = service._session(sid)
    capture = capture_morph_draft(service, session)
    descriptor = persist_morph_draft(capture, tmp_path, tmp_path)
    assert load_morph_draft(descriptor, tmp_path)["profile"]["profile_id"] == "resident-body"
    capture = capture_morph_draft(service, session)
    native = json.loads(capture["native"])
    runtime = native["runtime"]
    if damage == "profile":
        runtime["profile"]["topology_fingerprint"] = "0" * 64
    elif damage == "range":
        runtime["profile"]["definitions"][0]["max_percent"] = 110
    elif damage == "macro":
        capture["macro_values"] = {"unrecognized": 23.}
    elif damage == "manual":
        capture["manual_values"] = {"volume": 30.}
    else:
        runtime["values"].clear()
    capture["native"] = json.dumps(native)
    descriptor = persist_morph_draft(capture, tmp_path, tmp_path)
    with pytest.raises(ValueError, match="draft"):
        load_morph_draft(descriptor, tmp_path)
