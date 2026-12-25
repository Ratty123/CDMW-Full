"""Two windows of Browse Archives, opened from its real workspace."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget

from cdmw.models import ArchiveEntry, ModPackageInfo


@pytest.fixture
def opened(monkeypatch):
    """What a dialog shows when it opens; it is then cancelled."""

    app = QApplication.instance() or QApplication([])
    seen: list[tuple[str, list[str]]] = []

    def run(dialog):
        labels = [label.text() for label in dialog.findChildren(QLabel) if label.isVisibleTo(dialog)]
        seen.append((dialog.windowTitle(), labels))
        return QDialog.Rejected

    monkeypatch.setattr(QDialog, "exec", run)
    yield seen
    app.processEvents()


@pytest.mark.parametrize("mesh", [False, True])
def test_the_export_window_warns_about_meshes_only_for_a_mesh(opened, tmp_path, mesh):
    from cdmw.ui.archive_browser.mod_ready_export import ArchiveModReadyExportMixin

    class Host(QWidget, ArchiveModReadyExportMixin):
        pass

    host = Host()
    try:
        host._prompt_archive_mod_ready_export_target(
            browse_title="Export", initial_export_root=tmp_path, initial_package_info=ModPackageInfo(),
            initial_create_no_encrypt=False, show_include_related_files_option=mesh, parent=host)
        ((_title, labels),) = opened
        assert any("mesh" in text.casefold() for text in labels) is mesh, labels
    finally:
        host.deleteLater()


def test_edit_hkx_as_text_opens_from_browse_archives(opened, tmp_path, monkeypatch):
    from cdmw.core.archive_hkx import build_hkx_editable_geometry_xml
    from cdmw.services.settings_service import create_settings
    from cdmw.ui.main_window import MainWindow
    from cdmw.ui.shell.app_context import AppContext
    from tests.test_hkx_preview import HkxPreviewTests

    data = HkxPreviewTests("_modern_hkx_bytes")._modern_hkx_bytes()
    entry = ArchiveEntry("object/a.hkx", Path("0.pamt"), Path("0.paz"), 0, len(data), len(data), 0, 0)
    monkeypatch.setenv("CDMW_GUI_STARTUP_SMOKE", "1")
    settings = create_settings(settings_file_path=tmp_path / "hkx.cfg")
    window = MainWindow(app_context=AppContext.from_settings(settings))
    try:
        window.archive._open_archive_hkx_editor_dialog(entry, build_hkx_editable_geometry_xml(data, entry.path, ()))
        assert any("a.hkx" in title for title, _labels in opened), opened
    finally:
        window._close_force_accept = True
        window.close()
        window.deleteLater()
        QApplication.processEvents()
