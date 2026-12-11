"""Use the Finish screen to opt into lower-level movement on an edited PAC."""

import time

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.papgt_format import PAPGT_DEFAULT_FLAGS, PapgtDirectory, serialize_papgt
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog
from tests.test_mesh_mod_finish_export import accepted_cloth_edit, cloth_session
from tests.test_mesh_pac_finish_export import export_button, finished_pac, wait_for_export
from tests.test_mesh_rust_authoring_exact_output import _candidate_reference, _request


@pytest.fixture
def reshape(cloth_session):
    _, _, session = cloth_session
    ref = _candidate_reference(session, request_id=5, first_x=.15)
    session.apply_candidate({**_request(session, "transaction_request", 5), "candidate": ref})


def _check_transfer(service, session, output):
    snapshot = service.capture_export_snapshot(session.authoritative_session_id)
    default, _ = service.rebuild_result_from_snapshot(snapshot)
    transferred, report = service.rebuild_result_from_snapshot(snapshot, transfer_pac_shape=True)
    assert output == transferred.data != default.data
    assert report.export_snapshot["pac_shape_transfer_lods"] == [1, 2, 3]
    assert service.rebuild_result_from_snapshot(snapshot)[0].data == default.data
    for level in pac_cloth_lods(output):
        assert level.submeshes[0].vertices[0][0] == pytest.approx(.15, abs=.0001)


def test_pac_filter_is_optional_and_cannot_change_cached_output(reshape, finished_pac, monkeypatch, tmp_path):
    tab, service, session, entry, source, warnings = finished_pac
    output = tmp_path / "sculpt.pac"

    def choose(_parent, _title, _default, filters):
        normal, lod = filters.split(";;")
        assert normal == "PAC files (*.pac)" and "all LODs" in lod
        return str(output), lod

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    export_button(tab).click()
    assert tab.standalone_rebuild_report_worker.transfer_pac_shape
    wait_for_export(tab)
    assert not warnings
    assert entry.paz_file.read_bytes() == source
    _check_transfer(service, session, output.read_bytes())


@pytest.mark.parametrize("choice", ["dmm_loose", "dmm_archive"])
def test_build_mod_uses_transferred_pac(reshape, finished_pac, monkeypatch, tmp_path, choice):
    tab, service, session, entry, source, warnings = finished_pac
    if choice == "dmm_archive":
        (tmp_path / "meta").mkdir()
        (tmp_path / "meta/0.papgt").write_bytes(serialize_papgt([PapgtDirectory("0009", PAPGT_DEFAULT_FLAGS, 0)]))
    folders = []

    def choose(dialog):
        assert not dialog.transfer_pac_shape.isHidden()
        assert not dialog.transfer_pac_shape.isChecked()
        dialog.transfer_pac_shape.setChecked(True)
        dialog.manager.setCurrentIndex(next(i for i in range(dialog.manager.count())
                                            if dialog.manager.itemData(i)[0] == choice))
        dialog.mod_name.setText("Distance test")
        dialog.output_parent.setText(str(tmp_path / "exports"))
        folders.append(dialog.output_path())
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(MeshModExportDialog, "exec", choose)
    tab._start_mesh_mod_build_requested()
    assert tab.standalone_output_worker.transfer_pac_shape
    deadline = time.monotonic() + 15
    while tab.standalone_output_thread is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.005)
    assert tab.standalone_output_thread is None and not warnings
    assert entry.paz_file.read_bytes() == source
    if choice == "dmm_archive":
        archived = next(e for e in parse_archive_pamt(folders[0] / "0036/0.pamt") if e.path == entry.path)
        content = read_archive_entry_data(archived)[0]
    else:
        content = (folders[0] / entry.path).read_bytes()
    _check_transfer(service, session, content)
