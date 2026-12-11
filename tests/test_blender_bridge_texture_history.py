"""Exercise the same mesh request, shared history and Qt publication path as the Rust editor."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QImage

from cdmw.ui.mesh_editor import blender_bridge_flow as flow
from cdmw.ui.mesh_editor.live_texture_updates import LiveTextureUpdates, image_rgba8
from cdmw.ui.mesh_editor.shared_history_routing import attach_shared_history, route_history_step
from tests.blender_bridge_helpers import move_glb_vertex
from tests.test_blender_bridge_link import run
from tests.test_blender_bridge_returns import _working
from tests.test_blender_bridge_textures import _send_with_texture, _texture_context, linked  # noqa: F401


@pytest.fixture
def document(linked, tmp_path, monkeypatch):
    session, controller, peer = linked
    live = LiveTextureUpdates(lambda: None, lambda message: True)
    _, groups, _ = _texture_context(tmp_path)
    sha = groups[0].rows[0].source_sha256
    panel = SimpleNamespace(groups=list(groups.values()))
    keeper = Mock()
    tab = SimpleNamespace(
        standalone_rust_authoring_session=session, blender_bridge_workspace=tmp_path,
        _live_textures=lambda: live, _texture_tools_panel=lambda: None, _live_texture_keeper=lambda: keeper,
        _live_texture_session_id=lambda: "document", _textures_panel=lambda: panel,
    )
    for func in ("push_state", "start_polling", "forward_texture_edit"):
        monkeypatch.setattr(flow, func, Mock())
    attach_shared_history(tab, session)
    glb = move_glb_vertex(peer.original_glb(), peer.package["parts"][0]["mesh"], 1, (0.0, 0.0, 0.02))
    _send_with_texture(peer, tmp_path, glb_data=glb)
    controller.poll()
    token = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]["token"]

    def request(command):
        event = {"event": "command_request", "command": command}
        if command == "blender_bridge_apply":
            event["arguments"] = {"token": token}
        event = flow.prepare_blender_bridge_event(tab, session, route_history_step(tab, event))
        assert event["command"] == command
        response = run(session, command, event.get("arguments"))
        flow.after_command(tab, event, response)

    return tab, sha, request


@pytest.mark.parametrize("existing", [False, True])
def test_one_history_entry_with_closed_texture_editor(document, existing):
    tab, sha, request = document
    session = tab.standalone_rust_authoring_session
    live = tab._live_textures()
    history = tab._shared_edit_history
    if existing:
        previous = QImage(2, 2, QImage.Format.Format_RGBA8888)
        previous.fill(0xFF112233)
        live.push(sha, previous, send_to_renderer=False)
    before = _working(session).vertices
    request("blender_bridge_apply")
    after = _working(session).vertices
    assert after[1] != before[1]
    expected = bytes((200, 10, 20, 255)) * 4
    assert image_rgba8(live.edited_textures()[sha])[2] == expected
    assert history.next_undo().kind == "mesh"
    request("undo")
    assert _working(session).vertices == before
    if existing:
        assert image_rgba8(live.edited_textures()[sha]) == image_rgba8(previous)
    else:
        assert not live.edited_textures()
    assert history.next_undo() is None
    assert history.next_redo().kind == "mesh"
    request("redo")
    assert _working(session).vertices == after
    assert image_rgba8(live.edited_textures()[sha])[2] == expected
    assert tab._live_texture_keeper().edited.call_count == 3
    assert flow.forward_texture_edit.call_count == 2


def test_bad_texture_leaves_geometry_and_review_intact_for_retry(document):
    tab, sha, request = document
    session = tab.standalone_rust_authoring_session
    before = _working(session).vertices
    panel = tab._textures_panel()
    groups, panel.groups = panel.groups, []
    with pytest.raises(Exception, match="needs one albedo texture"):
        request("blender_bridge_apply")
    assert _working(session).vertices == before
    assert tab._shared_edit_history.next_undo() is None
    assert not tab._live_textures().edited_textures()
    panel.groups = groups
    request("blender_bridge_apply")
    assert sha in tab._live_textures().edited_textures()


def test_history_budget_cannot_silently_discard_texture_undo(document):
    tab, _, request = document
    session = tab.standalone_rust_authoring_session
    session.shadow_service.max_history_bytes = 1
    before = _working(session).vertices
    with pytest.raises(Exception, match="reversible history"):
        request("blender_bridge_apply")
    assert _working(session).vertices == before
    assert not tab._live_textures().edited_textures()
    assert not session.shadow_service._session(session.shadow_session_id).pending_bridge_textures


def test_source_changed_after_loading_is_refused_before_commit(document):
    from pathlib import Path

    tab, _, request = document
    session = tab.standalone_rust_authoring_session
    before = _working(session).vertices
    Path(tab._textures_panel().groups[0].rows[0].decoded_path).write_bytes(b"changed")
    with pytest.raises(Exception, match="changed since the mesh loaded"):
        request("blender_bridge_apply")
    assert _working(session).vertices == before
    assert not tab._live_textures().edited_textures()


def test_shared_texture_coalesces_identical_returns_and_rejects_conflicts(tmp_path):
    from dataclasses import replace
    from PIL import Image
    from cdmw.services.blender_bridge.texture_batch import prepare_texture_batch

    context = _texture_context(tmp_path)
    groups = context[1]
    groups[1] = replace(groups[0], part_index=1, part_name="Back")
    rows = []
    for i in range(2):
        image = tmp_path / f"part{i}.png"
        Image.new("RGBA", (2, 2), (125, 219, 42, 255)).save(image)
        rows.append({"key": f"asset:{i}:albedo", "path": str(image), "source_part_index": i})
    change, = prepare_texture_batch(rows, context)
    assert len(change.source.users) == 2
    Image.new("RGBA", (2, 2), (0, 0, 42, 255)).save(image)
    with pytest.raises(ValueError, match="Conflicting"):
        prepare_texture_batch(rows, context)


def test_open_dock_tracks_same_mesh_step_and_can_still_paint(document, tmp_path):
    import time
    import numpy as np
    from PIL import Image
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    from cdmw.ui.mesh_editor.texture_tools_dock import LiveTextureTarget, MeshEditorTextureTools
    from cdmw.ui.texture_editor_tab import TextureEditorTab

    app = QApplication.instance() or QApplication([])
    tab, sha, request = document
    source = tmp_path / "preview.png"
    Image.new("RGBA", (2, 2), (15, 25, 35, 255)).save(source)
    parent = QWidget()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    dock = MeshEditorTextureTools(parent, settings=settings, base_dir=tmp_path, editor_factory=lambda d: TextureEditorTab(
        settings=settings, base_dir=tmp_path, get_png_root=lambda: "", parent=d))
    tab._texture_tools_panel = lambda: dock
    history = attach_shared_history(tab, tab.standalone_rust_authoring_session)
    try:
        dock.open_target(LiveTextureTarget(session_id="document", source_path=str(source), source_sha256=sha,
                                           channel="BaseColor", display_name="coat.dds", game_path="character/coat.dds"))
        deadline = time.monotonic() + 10
        while (dock.editor.document is None or not dock.editor.history_snapshots) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        editor = dock.editor
        before = editor._current_composite_rgba().copy()
        state = flow._state(tab)
        state.texture_timer = QTimer(parent)
        state.texture_timer.start(5000)
        state.texture_pending = {sha: "earlier stroke", "other": "keep"}
        release = flow.hold_texture_edits(tab)
        try:
            assert not state.texture_timer.isActive() and not dock.isEnabled()
            request("blender_bridge_apply")
        finally:
            release()
        assert state.texture_pending == {"other": "keep"}
        assert state.texture_timer.isActive() and dock.isEnabled()
        state.texture_timer.stop()
        app.processEvents()
        assert history.next_undo().kind == "mesh"
        assert tuple(editor._current_composite_rgba()[0, 0]) == (200, 10, 20, 255)
        request("undo")
        app.processEvents()
        assert history.next_undo() is None
        assert editor.history_index == 0
        assert np.array_equal(editor._current_composite_rgba(), before)
        request("redo")
        app.processEvents()
        assert editor.history_index == 1
        assert tuple(editor._current_composite_rgba()[0, 0]) == (200, 10, 20, 255)
        assert history.next_undo().kind == "mesh"
        assert dock.sync_external_texture_edit("document", sha, before, label="Paint")
        assert history.next_undo().kind == "texture"
    finally:
        if dock.editor is not None:
            dock.editor.shutdown()
        parent.close()
