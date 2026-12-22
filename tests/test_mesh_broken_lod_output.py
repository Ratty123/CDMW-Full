"""Opening a PAC with broken LODs warns, and Build Mod and Export PAC As rebuild them, also without an edit."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog

from cdmw.mcp import mesh_tools
from cdmw.mcp.errors import ToolError
from cdmw.modding.pac_lod_repair import _layout, broken_pac_lods
from cdmw.services.mesh_lod_output import broken_lod_parts
from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog
from tests.broken_lod_fixtures import broken_pac, intact_pac
from tests.test_mesh_mod_finish_export import ARCHIVE_PATH, accepted_cloth_edit, cloth_session  # noqa: F401
from tests.test_mesh_pac_finish_export import export_button, finished_pac, wait_for_export  # noqa: F401


@pytest.fixture
def source_pac():
    return broken_pac()


@pytest.fixture(autouse=True)
def opened_file(source_pac, monkeypatch):
    # The shared Finish fixture opens this file, and finishes without changing anything.
    monkeypatch.setattr("tests.test_mesh_mod_finish_export.cloth_fixture", lambda: source_pac)
    monkeypatch.setattr("tests.test_mesh_mod_finish_export.apply_rule", lambda *args, **kwargs: None)


def _build(tab, monkeypatch, tmp_path, use):
    folders = []

    def choose(dialog):
        use(dialog)
        dialog.mod_name.setText("Distance test")
        dialog.output_parent.setText(str(tmp_path / "exports"))
        folders.append(dialog.output_path())
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(MeshModExportDialog, "exec", choose)
    tab._start_mesh_mod_build_requested()
    _wait(tab)
    return folders[0]


def _wait(tab):
    deadline = time.monotonic() + 15
    while tab.standalone_output_thread is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.005)
    assert tab.standalone_output_thread is None


@pytest.mark.parametrize("rebuild", [True, False])
def test_build_mod_offers_the_repair_and_follows_the_choice(finished_pac, monkeypatch, tmp_path, source_pac, rebuild):
    tab, _service, _session, entry, _source, warnings = finished_pac
    said = []
    tab.status_message_requested.connect(lambda text, error: said.append(text))

    def use(dialog):
        assert not dialog.repair_lods.isHidden() and dialog.repair_lods.isChecked()
        assert "guide0" in dialog.repair_lods.toolTip() and "guide1" not in dialog.repair_lods.toolTip()
        dialog.repair_lods.setChecked(rebuild)

    folder = _build(tab, monkeypatch, tmp_path, use)
    assert not warnings
    output = (folder / entry.path).read_bytes()
    assert bool(broken_pac_lods(output)) != rebuild
    assert any("Rebuilt the broken LODs of 1 part" in text for text in said) == rebuild
    if rebuild:
        stored = _layout(source_pac).records
        assert _layout(output).records == {0: [stored[0][0]] * 4, 1: stored[1]}
    assert entry.paz_file.read_bytes() == source_pac


def test_export_pac_rebuilds_and_says_so(finished_pac, monkeypatch, tmp_path):
    tab, _service, _session, _entry, _source, warnings = finished_pac
    output = tmp_path / "fixed.pac"
    said = []
    tab.status_message_requested.connect(lambda text, error: said.append(text))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), "PAC files (*.pac)"))
    export_button(tab).click()
    wait_for_export(tab)
    assert not warnings and not broken_pac_lods(output.read_bytes())
    assert "Rebuilt the broken LODs of 1 part" in said[-1]
    assert tab.standalone_last_rebuild_report.export_snapshot["pac_repaired_lods"] == {"0": [1, 2, 3]}


def _ready_status(session, tmp_path):
    from tests.test_mesh_rust_editor_selection import MESH_EDITOR_BACKEND_RUST, _dispose, _tab

    tab = _tab(tmp_path, backend=MESH_EDITOR_BACKEND_RUST)
    tab.standalone_rust_hello_received = True
    tab.standalone_rust_authoring_session = SimpleNamespace(
        closed=True, session_id="ready", shadow_service=session.shadow_service,
        shadow_session_id=session.shadow_session_id)
    try:
        tab._handle_rust_ready({})
        return tab.standalone_status_label.text()
    finally:
        tab.standalone_rust_authoring_session = None
        _dispose(tab)


def test_opening_names_the_broken_parts(cloth_session, tmp_path):
    text = _ready_status(cloth_session[2], tmp_path)
    assert "guide0. Finish Edit Mesh" in text and "guide1" not in text


def test_blender_direct_export_rebuilds_and_says_so(tmp_path, source_pac):
    from cdmw.modding.mesh_parser import parse_pac
    from tests.test_blender_bridge_untouched_models import _direct, export_glb

    path = Path(export_glb(parse_pac(source_pac, "target.pac"), tmp_path, "model")[0])
    output, _route, warnings = _direct(path, source_pac)
    assert not broken_pac_lods(output)
    assert any("broke the simpler models of 1 part" in text for text in warnings)


def test_every_file_of_a_set_is_checked_and_numbered_by_its_parts(ai, source_pac):
    session = ai.shadow_service._session(ai.shadow_session_id)
    asset = lambda path, data, parts: SimpleNamespace(
        entry=SimpleNamespace(path=path), source=SimpleNamespace(original_data=data), part_indices=parts)
    context = SimpleNamespace(assets=(asset("a.pac", intact_pac(), (0, 1)), asset("b.pac", source_pac, (2, 3))))
    owned = session.archive_refit_context
    session.archive_refit_context = context
    try:
        assert broken_lod_parts(session) == ("guide0",)
        parts = mesh_tools._lods(_call(ai))["parts"]
        assert [(row["file"], row["index_in_file"], row["broken"]) for row in parts] == [
            ("a.pac", 0, False), ("a.pac", 1, False), ("b.pac", 0, True), ("b.pac", 1, False)]
        assert [len(part.faces) for part in mesh_tools._pac_file_lod(ai.shadow_service, ai.shadow_session_id, 1)] == [
            128, 128, 64, 128]
    finally:
        session.archive_refit_context = owned


def _call(session, **arguments):
    return SimpleNamespace(arguments=arguments, session=session)


@pytest.fixture
def ai(cloth_session, monkeypatch):
    _source, _service, session = cloth_session
    monkeypatch.setattr(mesh_tools, "_session_of", lambda call: ({}, call.session))
    return session


def test_ai_tools_list_the_lods_and_read_a_lower_one(ai):
    result = mesh_tools._lods(_call(ai))
    json.dumps(result)
    assert result["broken_parts"] == 1 and "mesh_build_mod" in result["message"]
    assert [part["broken"] for part in result["parts"]] == [True, False]
    assert [(row["triangles"], row["broken"]) for row in result["parts"][0]["lods"]] == [
        (128, False), (64, True), (32, True), (1, True)]
    lower = mesh_tools._geometry(_call(ai, part=0, lod=1))
    assert lower["triangles"] == 64 and lower["source"] == "file"
    rows = mesh_tools._geometry(_call(ai, part=0, lod=3, what="triangles"))["rows"]
    assert rows == [[0, 1, 2]]
    with pytest.raises(ToolError, match="no LOD 7"):
        mesh_tools._geometry(_call(ai, part=0, lod=7))


@pytest.mark.parametrize("asked,rebuilds", [({}, True), ({"repair_lods": False}, False)])
def test_ai_build_mod_repairs_unless_told_not_to(finished_pac, monkeypatch, tmp_path, asked, rebuilds):
    tab, _service, _session, entry, _source, warnings = finished_pac
    monkeypatch.setattr(mesh_tools, "shown_document", lambda context: tab)
    monkeypatch.setattr(mesh_tools, "_act", lambda call, function: function())
    answer = mesh_tools._build_mod(SimpleNamespace(context=SimpleNamespace(), arguments={
        "output_folder": str(tmp_path), "mod_name": "Old cloak", **asked}))
    assert answer["started"] and answer["rebuilds_broken_lods"] is rebuilds
    _wait(tab)
    assert not warnings
    assert bool(broken_pac_lods((Path(answer["destination"]) / entry.path).read_bytes())) != rebuilds


class TestIntactFile:
    @pytest.fixture
    def source_pac(self):
        return intact_pac()

    def test_nothing_is_offered_or_said(self, finished_pac, monkeypatch, tmp_path, source_pac):
        tab, service, session, entry, _source, _warnings = finished_pac
        assert broken_lod_parts(service._session(session.authoritative_session_id)) == ()
        folder = _build(tab, monkeypatch, tmp_path, lambda dialog: _hidden(dialog.repair_lods))
        assert (folder / entry.path).read_bytes() == source_pac

    def test_opening_says_nothing(self, cloth_session, tmp_path):
        assert _ready_status(cloth_session[2], tmp_path) == (
            "Mesh Editor is ready. Changes remain isolated until Finish Edit Mesh.")

    def test_ai_tool_says_none_are_broken(self, ai):
        result = mesh_tools._lods(_call(ai))
        assert result["broken_parts"] == 0 and result["message"] == "No broken LODs were found."


def _hidden(box):
    assert box.isHidden()
