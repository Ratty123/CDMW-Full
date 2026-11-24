"""Slice 1 end-to-end seams: a staged DMM/local body through the real loader and Build Mod."""

from __future__ import annotations

from pathlib import Path
import threading
from types import MappingProxyType, SimpleNamespace

import pytest

from cdmw.domain.mesh.body_hiding import BodyHidingChoice
from cdmw.domain.mesh.jiggle_transfer import JiggleTransferReport, JiggleTransferSettings
from cdmw.services.mesh_archive_refit import load_archive_refit_context, save_archive_refit_context
from cdmw.services.mesh_refit_body_sources import (
    is_reference_body_entry, local_body_candidate, stage_refit_body,
)
from cdmw.services.mesh_service import MeshService
from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker
from tests.test_mesh_archive_refit import _entry
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request, _rig_command

BODY = "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001.pac"


def _staged(tmp_path, source):
    file = tmp_path / "local" / "body.pac"
    file.parent.mkdir(parents=True)
    file.write_bytes(source)
    return stage_refit_body(local_body_candidate(file, BODY), tmp_path / "staging")


def _context(*entries):
    by_path, by_name = {}, {}
    for entry in entries:
        by_path.setdefault(entry.path.casefold(), []).append(entry)
        by_name.setdefault(entry.basename.casefold(), []).append(entry)
    return SimpleNamespace(entries=tuple(entries),
                           entries_by_normalized_path=MappingProxyType({k: tuple(v) for k, v in by_path.items()}),
                           entries_by_basename=MappingProxyType({k: tuple(v) for k, v in by_name.items()}),
                           remote=True)


def test_a_staged_body_loads_through_the_real_loader(tmp_path):
    from cdmw.ui.mesh_editor.archive_refit_flow import merged_body_dependencies
    from cdmw.workers.mesh_archive_refit_worker import prepare_archive_refit_source

    source, authority, session = _open_exact_session(tmp_path / "session")
    try:
        staged = _staged(tmp_path, source)
        merged = merged_body_dependencies(_context(), staged)
        prepared = prepare_archive_refit_source(
            {"_archive_entry": staged.entry, "_archive_dependencies": merged, "_skip_materials": True,
             "role": "body"}, threading.Event())
        snapshot = prepared["_archive_snapshot"]
        assert snapshot.original_data == source and snapshot.mesh.submeshes
    finally:
        session.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def _staged_pair(tmp_path):
    source, authority, session = _open_exact_session(tmp_path / "session")
    outfit = _entry(tmp_path, "owned-rust-exact.pac", source, "game/0009")
    staged = _staged(tmp_path, source)
    other = MeshService()
    mesh = other.load_mesh_bytes(source, staged.entry.path, run_roundtrip=True)
    other_id = other.open_edit_session(mesh, mode="edit").session_id
    try:
        incoming = other.capture_export_snapshot(other_id)
    finally:
        other.close_edit_session(other_id, force_without_saving=True)
    loaded = _rig_command(session, 2, "refit_choose_archive", {
        "role": "body", "_primary_entry": outfit, "_archive_entry": staged.entry, "_archive_snapshot": incoming,
    })
    return source, authority, session, outfit, staged, loaded


def test_a_staged_body_joins_another_install_only_as_the_body_and_is_never_shipped(tmp_path):
    source, authority, editor, outfit, staged, loaded = _staged_pair(tmp_path)
    try:
        assert len(loaded["state"]["archive_refit_assets"]) == 2
        _rig_command(editor, 3, "refit_bind", {"submesh_indices": [0]})
        editor.finish(_request(editor, "finish_request", 4))
        errors, completed = [], []
        worker = MeshDirectOutputWorker(1, authority, editor.authoritative_session_id, outfit, kind="loose_mod",
                                        output_path=tmp_path / "mod", manager_profile="dmm",
                                        include_refit_body=True)
        worker.error.connect(lambda _id, message: errors.append(message))
        worker.completed.connect(lambda _id, result: completed.append(result))
        worker.run()
        assert not errors and completed
        # Include the body never ships a DMM or local body.
        assert not (tmp_path / "mod" / BODY).exists()
    finally:
        editor.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_drafts_keep_the_reference_note_and_refit_settings(tmp_path):
    source, authority, editor, outfit, staged, _loaded = _staged_pair(tmp_path)
    try:
        session = editor.shadow_service._session(editor.shadow_session_id)
        context = session.archive_refit_context.with_refit_extension(
            "jiggle_transfer", JiggleTransferSettings(0.5).to_dict()).with_refit_extension(
            "body_hiding", BodyHidingChoice("Hand").to_dict())
        root = tmp_path / "draft"
        payload = save_archive_refit_context(context, root, None)
        reopened = load_archive_refit_context(payload, root)
        assert dict(reopened.refit_extensions) == dict(context.refit_extensions)
        assert [is_reference_body_entry(asset.entry) for asset in reopened.assets] == [
            is_reference_body_entry(asset.entry) for asset in context.assets] == [False, True]
        older = {key: value for key, value in payload.items() if key != "refit_extensions"}
        assert load_archive_refit_context(older, root).refit_extensions == ()
        tampered = {**payload, "assets": [dict(row) for row in payload["assets"]]}
        tampered["assets"][1] = {**tampered["assets"][1], "entry": {**tampered["assets"][1]["entry"],
                                                                     "prepared_note": "something else"}}
        with pytest.raises(ValueError, match="unknown source note"):
            load_archive_refit_context(tampered, root)
    finally:
        editor.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_build_mod_runs_the_jiggle_and_body_hiding_steps(tmp_path, monkeypatch):
    from tests.test_keep_layers_underneath import mesh_entries
    from tests.test_new_item_body_visibility import SHRINK, prefab
    from cdmw.core.equipment_visibility import SHRINK_PATH

    source, authority, editor, outfit, staged, _loaded = _staged_pair(tmp_path)
    calls = []

    def fake_transfer(snapshot, morph, settings, requests, *, body_current=None, stop_event=None, name_key=None):
        calls.append((settings, body_current is not None, [r.entry.path for r in requests]))
        return requests, JiggleTransferReport()

    prefab_path = "character/bin__/prefab/1_pc/test/outfit.prefab"
    files = {SHRINK_PATH: SHRINK, prefab_path: prefab(((outfit.path, "Hand"),))}
    entries, read = mesh_entries(files)
    monkeypatch.setattr("cdmw.services.mesh_service_morph_jiggle.transfer_jiggle_for_build", fake_transfer)
    monkeypatch.setattr("cdmw.services.mesh_layer_visibility.mounted_entries", lambda *_a, **_k: entries)
    import cdmw.core.archive_extraction as extraction

    real_read = extraction.read_archive_entry_data
    monkeypatch.setattr(extraction, "read_archive_entry_data",
                        lambda entry, stop_event=None, **kw: (read(entry), None) if entry.path in files
                        else real_read(entry, stop_event, **kw))
    try:
        _rig_command(editor, 3, "refit_bind", {"submesh_indices": [0]})
        editor.finish(_request(editor, "finish_request", 4))
        errors, completed = [], []
        worker = MeshDirectOutputWorker(1, authority, editor.authoritative_session_id, outfit, kind="loose_mod",
                                        output_path=tmp_path / "mod", manager_profile="dmm",
                                        jiggle_transfer=JiggleTransferSettings(0.5),
                                        body_hiding=BodyHidingChoice("Shoulder"))
        worker.error.connect(lambda _id, message: errors.append(message))
        worker.completed.connect(lambda _id, result: completed.append(result))
        worker.run()
        assert not errors, errors
        assert calls == [(JiggleTransferSettings(0.5), True, [outfit.path])]
        written = tmp_path / "mod" / prefab_path
        assert written.is_file() and b"Shoulder" in written.read_bytes()
        assert not (tmp_path / "mod" / SHRINK_PATH).exists()
        assert any("Body hiding is experimental" in note for note in completed[0].notes)
    finally:
        editor.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_body_hiding_and_keep_layers_are_exclusive(tmp_path):
    with pytest.raises(ValueError, match="either Keep layers"):
        MeshDirectOutputWorker(1, MeshService(), "x", SimpleNamespace(path="a.pac"), kind="loose_mod",
                               output_path=tmp_path, keep_layers=("Nude",), body_hiding=BodyHidingChoice("Hand"))
