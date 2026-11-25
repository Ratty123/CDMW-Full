"""Rig page sources outside the open document: game archive .paa clips, donor PACs from a file
or the game archives, and Live Link staging that switches the pose preview off first."""

from __future__ import annotations

import hashlib
import random
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.domain.archives.catalogue import ArchiveDurableIdentity, ArchiveEntryDto, ArchiveEntryRef, ArchiveEntryRole
from cdmw.domain.archives.catalogue_operations import PrepareEntryResult
from cdmw.services.mesh_rust_authoring import RustMeshProtocolError, RustMeshValidationError
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _rig_command
from tests.test_mesh_rust_rig_cleanup import _row, _selection, _worn_set


def _clip_bytes(name_hash: int = 0xA2000003) -> bytes:
    """A .paa with one exact-hash rotation track (as tests/test_rigging_binary_parsers.py builds it)."""

    data = bytearray(160)
    data[0:4] = b"PAR "
    struct.pack_into("<I", data, 0x40 - 8, name_hash)
    for frame in range(6):
        struct.pack_into("<H4e", data, 0x40 + frame * 10, frame, 0.0, 0.0, frame / 20.0, 1.0)
    return bytes(data)


def _archive_choice(tmp_path: Path, path: str, data: bytes, *, tamper: bool = False) -> dict:
    """What the host's archive picker hands the worker: its catalogue entry and prepared copy."""

    extension = "." + path.rsplit(".", 1)[-1]
    identity = ArchiveDurableIdentity(path.casefold(), "C:/Game/0009/0.pamt", 0, 100)
    entry = ArchiveEntryDto(session_id="s", entry_id=7, identity=identity, path=path, source_pamt="C:/Game/0009/0.pamt",
                            paz_file="C:/Game/0009/0.paz", paz_index=0, offset=100, stored_size=len(data),
                            original_size=len(data), flags=0, extension=extension, package="0009",
                            role=ArchiveEntryRole.MODEL, category="Animation", is_previewable=True)
    prepared_path = tmp_path / "prepared" / path.rsplit("/", 1)[-1]
    prepared_path.parent.mkdir(parents=True, exist_ok=True)
    prepared_path.write_bytes(data + (b"x" if tamper else b""))
    prepared = PrepareEntryResult(entry=ArchiveEntryRef("s", 7, identity, path), prepared_path=str(prepared_path),
                                  size=len(data), sha256=hashlib.sha256(data).hexdigest())
    return {"source": "archive", "_archive_entry": entry, "_archive_prepared": prepared}


# -- the nearest-surface sampler ----------------------------------------------------------

def test_batched_nearest_surface_matches_brute_force_including_big_triangles() -> None:
    from cdmw.domain.mesh.weight_transfer import nearest_surface_samples, sample_weight_row

    rng = random.Random(5)
    vertices = [(0, 0, 0), (10, 0, 0), (0, 10, 0), (0.1, 0.1, 1), (0.2, 0.1, 1), (0.1, 0.2, 1)]
    vertices += [(rng.random(), rng.random(), 5 + rng.random()) for _ in range(300)]
    faces = [(0, 1, 2), (3, 4, 5)] + [(6 + i, 7 + i, 8 + i) for i in range(0, 297, 3)]
    indices = [(i % 3, (i + 1) % 3) for i in range(len(vertices))]
    weights = [(0.75, 0.25)] * len(vertices)
    targets = [(rng.uniform(-1, 11), rng.uniform(-1, 11), rng.uniform(-1, 6)) for _ in range(400)]
    # Two candidates per target force the bound to find the big triangle's wins.
    assert nearest_surface_samples(targets, vertices, faces, indices, weights, candidates=2, chunk=37) == [
        sample_weight_row(point, vertices, faces, indices, weights) for point in targets]
    with pytest.raises(ValueError, match="not finite"):
        nearest_surface_samples([(float("nan"), 0, 0)], vertices, faces, indices, weights)


# -- .paa clips from the game archives ------------------------------------------------------

def test_a_game_archive_clip_loads_through_the_pickers_prepared_copy(tmp_path: Path) -> None:
    _source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        choice = _archive_choice(tmp_path, "character/motion/1_pc/1_phm/idle.paa", _clip_bytes())
        _rig_command(session, 1, "rig_clip_load", choice)
        shadow = session.shadow_service._session(session.shadow_session_id)
        assert shadow.animation_clip is not None and shadow.pose_preview_enabled
        assert shadow.animation_clip.source == "character/motion/1_pc/1_phm/idle.paa"
        # An extracted file still loads as before.
        extracted = tmp_path / "walk.paa"
        extracted.write_bytes(_clip_bytes())
        _rig_command(session, 2, "rig_clip_load", {"path": str(extracted)})
        assert shadow.animation_clip.source == "walk.paa"
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_archive_clip_choices_are_checked_against_the_prepared_copy(tmp_path: Path) -> None:
    _source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        path = "character/motion/1_pc/1_phm/idle.paa"
        with pytest.raises(RustMeshValidationError, match="changed"):
            _rig_command(session, 1, "rig_clip_load", _archive_choice(tmp_path / "a", path, _clip_bytes(), tamper=True))
        forged = {"source": "archive", "_archive_entry": {"path": path}, "_archive_prepared": {}}
        with pytest.raises(RustMeshValidationError, match="game archive picker"):
            _rig_command(session, 2, "rig_clip_load", forged)
        with pytest.raises(RustMeshProtocolError, match="only from the game archive picker"):
            _rig_command(session, 3, "rig_clip_load", {"path": "x.paa", "_archive_entry": "forged"})
        pac = _archive_choice(tmp_path / "b", "character/model/x.pac", b"PAR ")
        with pytest.raises(RustMeshValidationError, match="game archive picker"):
            _rig_command(session, 4, "rig_clip_load", pac)
        assert session.shadow_service._session(session.shadow_session_id).animation_clip is None
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


# -- donor PACs outside the document ------------------------------------------------------

def test_a_donor_pac_file_or_archive_pac_restores_its_own_weights(tmp_path: Path) -> None:
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        original = _row(session, 0, 0)
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 7})
        _rig_command(session, 2, "rig_set_weight", {"selection": _selection({0: [0]}), "weight": 0.5})
        assert _row(session, 0, 0) != original
        # The game file this mesh was opened from, as a donor: its own rows come back.
        donor = tmp_path / "donor" / "owned-rust-exact.pac"
        donor.parent.mkdir()
        donor.write_bytes(source)
        _rig_command(session, 3, "rig_transfer_reference_weights", {"selection": _selection({0: [0]}),
                                                                     "donor_path": str(donor)})
        assert _row(session, 0, 0) == pytest.approx(original)
        _rig_command(session, 4, "rig_set_weight", {"selection": _selection({0: [0]}), "weight": 0.5})
        choice = _archive_choice(tmp_path, "character/model/owned-rust-exact.pac", source)
        result = _rig_command(session, 5, "rig_transfer_reference_weights", {"selection": _selection({0: [0]}),
                                                                              **choice})
        assert _row(session, 0, 0) == pytest.approx(original)
        assert result["state"]["undo_count"] == 4
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_a_donor_for_another_skeleton_or_an_unchosen_reference_is_refused(tmp_path: Path) -> None:
    from tests.test_mesh_pac_topology_serializer import _pac_fixture

    _source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        foreign = tmp_path / "foreign.pac"
        foreign.write_bytes(_pac_fixture(skinned=True))  # its palette names none of this rig's bones
        one = {"selection": _selection({0: [0]})}
        before = _row(session, 0, 0)
        with pytest.raises(RustMeshValidationError, match="do not match this mesh's rig"):
            _rig_command(session, 1, "rig_transfer_reference_weights", {**one, "donor_path": str(foreign)})
        with pytest.raises(RustMeshValidationError, match="Choose a reference"):
            _rig_command(session, 2, "rig_transfer_reference_weights", one)
        with pytest.raises(RustMeshValidationError, match="Choose one reference"):
            _rig_command(session, 3, "rig_transfer_reference_weights", {**one, "source_part": 0,
                                                                         "donor_path": str(foreign)})
        with pytest.raises(RustMeshValidationError, match=".pac"):
            _rig_command(session, 4, "rig_transfer_reference_weights", {**one, "donor_path": str(tmp_path / "x.paa")})
        assert _row(session, 0, 0) == before
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_a_worn_set_takes_an_outside_donor_through_each_pieces_palette(tmp_path: Path) -> None:
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette

    authority, key, initial, host = _worn_set(tmp_path)
    try:
        service, sid = host.shadow_service, host.shadow_session_id
        skeleton = service._session(sid).skeleton
        # The worn set's second PAC, as a file: the same rows Part 1 donates when it is open.
        donor = tmp_path / "lower.pac"
        donor.write_bytes(_with_resolvable_bone_palette(_pac_fixture(skinned=True),
                                                        tuple(bone.name_hash for bone in reversed(skeleton.bones))))
        _rig_command(host, 1, "rig_transfer_reference_weights", {"source_part": 1,
                                                                    "selection": _selection({0: [0]})})
        from_part = _row(host, 0, 0)
        service.undo(sid)
        _rig_command(host, 2, "rig_transfer_reference_weights", {"donor_path": str(donor),
                                                                    "selection": _selection({0: [0]})})
        assert _row(host, 0, 0) == pytest.approx(from_part)
    finally:
        host.cancel()
        authority.close_edit_session(key, force_without_saving=True)
        authority.close_edit_session(initial.authoritative_session_id, force_without_saving=True)


# -- Live Link: the bind pose on screen too ------------------------------------------------

def test_pose_preview_off_also_stops_a_playing_clip(tmp_path: Path) -> None:
    _source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        clip = tmp_path / "idle.paa"
        clip.write_bytes(_clip_bytes())
        _rig_command(session, 1, "rig_clip_load", {"path": str(clip)})
        _rig_command(session, 2, "rig_clip_playback", {"playing": True})
        shadow = session.shadow_service._session(session.shadow_session_id)
        assert shadow.animation_playback_enabled
        _rig_command(session, 3, "rig_pose_preview", {"enabled": False})
        assert not shadow.animation_playback_enabled and not shadow.pose_preview_enabled
        # The next clip frame would have turned the preview back on; there is none now.
        from cdmw.services.mesh_rust_rig_tools import pose_preview_active

        assert not pose_preview_active(session.shadow_service, session.shadow_session_id)
        assert shadow.animation_clip is not None  # kept, for Pose preview to bring back
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


class _Signal:
    def __init__(self) -> None:
        self.calls = []

    def emit(self, *args) -> None:
        self.calls.append(args)


def _live_link_tab(session, capabilities):
    sent = []
    tab = SimpleNamespace(
        standalone_rust_authoring_session=session, standalone_rust_capabilities=tuple(capabilities),
        status_message_requested=_Signal(),
        _current_target_entry=lambda: SimpleNamespace(path="owned-rust-exact.pac"),
        _rust_host_message=lambda event, request_id, extra: {"event": event, **extra},
        _send_rust_message=lambda message: sent.append(message) or True)
    return tab, sent


def test_live_link_staging_switches_the_rig_pose_preview_off_through_the_helper(tmp_path: Path, monkeypatch) -> None:
    from cdmw.services.mesh_rust_contract import RUST_HOST_RIG_TOOLS_CAPABILITY
    from cdmw.ui.live_link import studio_previews as SP

    _source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        monkeypatch.setattr(SP, "_focused_fence", lambda: ("0123456789abcdef", ""))
        tab, sent = _live_link_tab(session, [RUST_HOST_RIG_TOOLS_CAPABILITY])
        assert SP.mesh_geometry_spec(tab).label == "geometry owned-rust-exact.pac"
        assert sent == []  # no pose: nothing to switch off
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 3})
        _rig_command(session, 2, "rig_pose_set_rotation", {"rotation": [0.0, 0.0, 30.0]})
        spec = SP.mesh_geometry_spec(tab)
        assert spec.label == "geometry owned-rust-exact.pac (bind pose)"
        assert sent == [{"event": "cdmw_command", "command": "rig_pose_preview", "arguments": {"enabled": False}}]
        assert tab.status_message_requested.calls == [(SP.BIND_POSE_NOTE, False)]
        # What the helper then sends back: the preview off, the pose kept for later.
        _rig_command(session, 3, "rig_pose_preview", {"enabled": False})
        shadow = session.shadow_service._session(session.shadow_session_id)
        assert not shadow.pose_preview_enabled and shadow.bone_pose_rotations
        # An older helper is not sent a command it does not know; the staged file is the bind pose anyway.
        _rig_command(session, 4, "rig_pose_preview", {"enabled": True})
        old, old_sent = _live_link_tab(session, [])
        assert SP.mesh_geometry_spec(old).label.endswith("(bind pose)") and old_sent == []
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


# -- the host's picker step and the AI tools ---------------------------------------------

def test_an_offered_archive_choice_answers_the_rig_picker_and_keeps_the_selection(tmp_path: Path) -> None:
    from cdmw.ui.mesh_editor import host_archive_choice as choices
    from cdmw.ui.mesh_editor.rig_archive_flow import picks_rig_archive_file, prepare_rig_archive_event

    target = SimpleNamespace(identity="pac-1")
    service = SimpleNamespace(current_session=object())
    tab = SimpleNamespace(window=lambda: SimpleNamespace(archive=SimpleNamespace(archive_catalogue_service=service)),
                          _current_target_entry=lambda: target)
    arguments = _archive_choice(tmp_path, "character/model/body.pac", b"pac")
    choices.offer(tab, choices.HostArchiveChoice(choices.RIG_DONOR_COMMAND, "donor", "character/model/body.pac",
                                                 service, service.current_session, "pac-1", arguments))
    event = {"command": "rig_transfer_reference_weights",
             "arguments": {"source": "archive", "selection": {"source_indices": [0]}}}
    assert picks_rig_archive_file(event)
    assert not picks_rig_archive_file({"command": "rig_clip_load", "arguments": {"path": "x.paa"}})
    prepared = prepare_rig_archive_event(tab, None, event)["arguments"]
    assert prepared["selection"] == {"source_indices": [0]}
    assert prepared["_archive_entry"] is arguments["_archive_entry"]
    assert choices.take(tab, choices.RIG_DONOR_COMMAND) is None  # used once
    assert choices.rig_role(choices.RIG_CLIP_COMMAND) == "clip"


def test_ai_tools_name_the_archive_file_and_never_wait_on_a_picker(monkeypatch) -> None:
    from cdmw.mcp import mesh_archive_choice as M
    from cdmw.mcp.errors import ToolError
    from cdmw.mcp.mesh_panel_schemas import RIG

    assert M.picks_from_archive("rig_clip_load", {"archive_path": "a.paa"})
    assert M.picks_from_archive("rig_transfer_reference_weights", {"source": "archive"})
    assert not M.picks_from_archive("rig_transfer_reference_weights", {"source_part": 1})
    assert {"archive_path", "donor_path", "source_part"} <= set(RIG["transfer_reference_weights"]["properties"])
    assert "archive_path" in RIG["clip_load"]["properties"]
    with pytest.raises(ToolError, match="archive_path"):
        M.send_with_choice(SimpleNamespace(), "rig_clip_load", {"source": "archive"}, None)
    with pytest.raises(ToolError, match="not both"):
        M.send_with_choice(SimpleNamespace(), "rig_transfer_reference_weights",
                           {"archive_path": "b.pac", "source_part": 1}, None)
    sent = {}
    choice = SimpleNamespace(path="character/model/body.pac")
    monkeypatch.setattr(M, "_resolve", lambda call, command, role, path: choice)
    context = SimpleNamespace(ui_call=lambda fn: fn())
    import cdmw.mcp.mesh_tools as tools
    from cdmw.ui.mesh_editor import host_archive_choice as choices

    monkeypatch.setattr(tools, "shown_document", lambda ctx: SimpleNamespace())
    monkeypatch.setattr(choices, "offer", lambda tab, c: None)
    monkeypatch.setattr(choices, "withdraw", lambda tab, command, c: False)

    def send(call, command, arguments):
        sent.update(command=command, arguments=arguments)
        return {}

    outcome = M.send_with_choice(SimpleNamespace(context=context), "rig_transfer_reference_weights",
                                 {"archive_path": "character/model/body.pac"}, send)
    assert sent == {"command": "rig_transfer_reference_weights", "arguments": {"source": "archive"}}
    assert outcome["archive_path"] == "character/model/body.pac"


def test_an_outside_donor_is_matched_in_game_coordinates_under_a_character_appearance(tmp_path: Path) -> None:
    """The editor shows this mesh on a neutral body; the donor PAC is read as the game stores it."""
    from cdmw.modding.mesh_neutral_appearance import NeutralMeshAppearance
    from cdmw.modding.mesh_parser import parse_pac
    from cdmw.services.mesh_rust_rig_tools import outside_donor_arguments

    matrix = (1., 0., 0., 0., 0., 2., 0., 0., 0., 0., 1., 0., 0., 10., 0., 1.)
    appearance = NeutralMeshAppearance("owned", tuple(range(8)), (matrix,) * 8)
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True,
                                                          neutral_appearance=appearance)
    try:
        game = parse_pac(source, "owned-rust-exact.pac").submeshes[0].vertices
        shown = session.shadow_service.working_mesh(session.shadow_session_id).submeshes[0].vertices
        assert shown[0] != pytest.approx(game[0])  # the editor really shows other coordinates
        donor = tmp_path / "owned-rust-exact.pac"
        donor.write_bytes(source)
        prepared = outside_donor_arguments(session, {"selection": _selection({0: [0]}), "donor_path": str(donor)})
        assert [tuple(v) for v in prepared["_target_positions"].parts[0]] == pytest.approx([tuple(v) for v in game])
        original = _row(session, 0, 0)
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 7})
        _rig_command(session, 2, "rig_set_weight", {"selection": _selection({0: [0]}), "weight": 0.5})
        assert _row(session, 0, 0) != original
        _rig_command(session, 3, "rig_transfer_reference_weights", {"selection": _selection({0: [0]}),
                                                                     "donor_path": str(donor)})
        assert _row(session, 0, 0) == pytest.approx(original)
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


@pytest.mark.parametrize("command,extension", [("rig_clip_load", ".paa"), ("rig_transfer_reference_weights", ".pac")])
@pytest.mark.parametrize("outcome", ["accepted", "cancelled", "archive_changed"])
def test_rig_archive_picker_hands_over_its_choice_or_refuses(tmp_path, command, extension, outcome):
    from dataclasses import replace as dc_replace
    from unittest.mock import patch

    from PySide6.QtWidgets import QApplication, QDialog, QWidget

    from cdmw.ui.mesh_editor.rig_archive_flow import prepare_rig_archive_event
    from cdmw.ui.replace_assistant.archive_picker import RemoteArchiveOriginalDialog
    from tests.test_replace_assistant_archive_catalogue import _CatalogueService, _session
    from tests.test_replace_from_archive_dialog import _entry as _target_entry

    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    service = _CatalogueService(_session(tmp_path))
    service.current_session = service.active_session
    owner.archive = SimpleNamespace(archive_catalogue_service=service)
    tab = QWidget(owner)
    session = object()
    tab.standalone_rust_authoring_session = session
    tab.standalone_rust_closing = False
    tab._current_target_entry = lambda: _target_entry("cloak.pac", 1)
    choice = _archive_choice(tmp_path, f"character/x/file{extension}", b"data")

    def choose(picker):
        assert picker.parent() is owner and picker._extensions == (extension,) and picker._prepare_selection
        picker.selected_entry, picker.selected_prepared = choice["_archive_entry"], choice["_archive_prepared"]
        if outcome == "archive_changed":
            service.current_session = dc_replace(service.current_session, session_id="new-session")
        return QDialog.Rejected if outcome == "cancelled" else QDialog.Accepted

    try:
        with patch.object(RemoteArchiveOriginalDialog, "exec", choose):
            event = {"command": command, "arguments": {"source": "archive", "selection": {"source_indices": [0]}}}
            if outcome == "accepted":
                arguments = prepare_rig_archive_event(tab, session, event)["arguments"]
                assert arguments["_archive_entry"] is choice["_archive_entry"]
                assert arguments["_archive_prepared"] is choice["_archive_prepared"]
                assert arguments["selection"] == {"source_indices": [0]} and arguments["source"] == "archive"
            else:
                # A refusal, so the worker answers with the session's state (never a bare protocol error).
                with pytest.raises(ValueError, match="cancelled|changed"):
                    prepare_rig_archive_event(tab, session, event)
        assert tab._rig_archive_picker is None
    finally:
        owner.deleteLater()
        app.processEvents()
