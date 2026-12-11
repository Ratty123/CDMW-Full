"""Headless Qt wiring for Morph & Refit Slice 1: Load body sources, jiggle and body-hiding panels."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.core.equipment_visibility import shrink_rules
from cdmw.domain.archives.mutation import ArchivePatchRequest
from cdmw.domain.mesh.body_hiding import BodyHidingChoice
from cdmw.domain.mesh.jiggle_transfer import JiggleTransferSettings
from cdmw.models import ArchiveEntry
from cdmw.services.mesh_service_morph_jiggle import JiggleTransferHistory
from tests.test_mesh_refit_body_sources import BODY, _dmm
from tests.test_mesh_refit_jiggle_transfer import BODY_NAMES, GARMENT_NAMES, _fixture
from tests.test_new_item_body_visibility import SHRINK


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _pump(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# -- Load body source dialog ----------------------------------------------------------------------


def test_archive_choice_accepts_without_work(app):
    from cdmw.ui.mesh_editor.refit_body_source_dialog import RefitBodySourceDialog

    dialog = RefitBodySourceDialog(None)
    assert dialog.load_button.isEnabled() and dialog.source() == "archive"
    dialog.load_button.click()
    assert dialog.choice.kind == "archive" and dialog.result() == dialog.DialogCode.Accepted


def test_dmm_scan_then_stage_off_the_ui_thread(app, tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor import refit_body_source_dialog as module

    monkeypatch.setattr(module, "refit_body_staging_root", lambda: tmp_path / "staging")
    install = _dmm(tmp_path)
    dialog = module.RefitBodySourceDialog(None, dmm_folder=str(install))
    dialog.dmm_option.setChecked(True)
    assert _pump(lambda: dialog.dmm_list.count() == 2)
    assert not dialog._runner.busy or _pump(lambda: not dialog._runner.busy)
    row = next(i for i in range(dialog.dmm_list.count()) if "Heroine" in dialog.dmm_list.item(i).text())
    dialog.dmm_list.setCurrentRow(row)
    assert dialog.load_button.isEnabled()
    dialog.load_button.click()
    assert _pump(lambda: dialog.choice is not None)
    assert dialog.choice.kind == "staged" and dialog.choice.staged.entry.path == BODY
    assert "Parts" in dialog.choice.readout


def test_closing_the_dialog_drops_a_late_result(app, tmp_path, monkeypatch):
    import threading

    from cdmw.ui.mesh_editor import refit_body_source_dialog as module

    release = threading.Event()

    def slow_scan(_folder, *, stop_event=None):
        release.wait(5)
        return ()

    monkeypatch.setattr("cdmw.services.mesh_refit_body_sources.scan_dmm_body_mods", slow_scan)
    dialog = module.RefitBodySourceDialog(None, dmm_folder=str(tmp_path))
    dialog.dmm_option.setChecked(True)
    assert dialog._runner.busy
    shown = []
    dialog._show_candidates = lambda rows: shown.append(rows)
    dialog.reject()  # returns at once; the scan is still running
    release.set()
    assert _pump(lambda: not dialog._runner.busy)
    assert shown == []


def test_local_body_needs_a_rig_when_its_path_names_none(app, tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor import refit_body_source_dialog as module

    monkeypatch.setattr(module, "refit_body_staging_root", lambda: tmp_path / "staging")
    loose = tmp_path / "loose.pac"
    loose.write_bytes(_fixture(jiggle_low=0))
    dialog = module.RefitBodySourceDialog(None)
    dialog.local_option.setChecked(True)
    dialog.local_path.setText(str(loose))
    dialog.load_button.click()
    assert _pump(lambda: "rig" in dialog.status.text().casefold())
    assert dialog.choice is None
    assert _pump(lambda: dialog.load_button.isEnabled())
    dialog.rig.setCurrentIndex(dialog.rig.findData("character/model/1_pc/2_phw"))
    dialog.load_button.click()
    assert _pump(lambda: dialog.choice is not None), dialog.status.text()
    assert dialog.choice.staged.entry.path == "character/model/1_pc/2_phw/nude/loose.pac"


def test_load_body_hook_merges_a_staged_body(app, tmp_path, monkeypatch):
    from cdmw.services.mesh_refit_body_sources import local_body_candidate, stage_refit_body
    from cdmw.ui.mesh_editor import archive_refit_flow
    from cdmw.ui.mesh_editor.refit_body_source_dialog import RefitBodyChoice

    loose = tmp_path / "body.pac"
    loose.write_bytes(_fixture(jiggle_low=0))
    staged = stage_refit_body(local_body_candidate(loose, BODY), tmp_path / "staging")
    target = ArchiveEntry("character/model/1_pc/2_phw/armor/x.pac", Path("0009/0.pamt"), Path("0009/0.paz"), 0, 1, 1, 0, 0)
    dependencies = SimpleNamespace(selected_entry=target, entries=(target,),
                                   entries_by_normalized_path=MappingProxyType({}),
                                   entries_by_basename=MappingProxyType({}), remote=False)
    controller = archive_refit_flow.ArchiveRefitPickerController(QWidget())
    monkeypatch.setattr(controller, "target_dependencies", lambda _entry: dependencies)
    monkeypatch.setattr("cdmw.ui.mesh_editor.refit_body_source_dialog.choose_refit_body_source",
                        lambda *a, **k: RefitBodyChoice("staged", staged))
    entry, merged = controller.choose_body_source(target)
    assert entry is staged.entry and merged.entry_matching(entry) is entry
    monkeypatch.setattr("cdmw.ui.mesh_editor.refit_body_source_dialog.choose_refit_body_source",
                        lambda *a, **k: RefitBodyChoice("archive"))
    assert controller.choose_body_source(target) is None


# -- panels ---------------------------------------------------------------------------------------


def test_jiggle_panel_undo_redo_restore(app):
    from cdmw.ui.mesh_editor.refit_jiggle_panel import RefitJiggleTransferPanel

    panel = RefitJiggleTransferPanel(None, part_names=("Cape", "Shirt"))
    assert panel.settings() is None and not panel.restore_button.isEnabled()
    panel.enabled_box.setChecked(True)
    assert panel.settings() == JiggleTransferSettings()
    panel.strength.setValue(40)
    assert panel.settings().strength == pytest.approx(0.4)
    panel.undo_button.click()
    assert panel.settings() == JiggleTransferSettings() and panel.strength.value() == 100
    panel.redo_button.click()
    assert panel.settings().strength == pytest.approx(0.4)
    panel.restore_button.click()
    assert panel.settings() is None and not panel.enabled_box.isChecked()
    panel.undo_button.click()
    assert panel.settings().strength == pytest.approx(0.4)


def test_jiggle_panel_selected_parts_needs_a_part(app):
    from cdmw.ui.mesh_editor.refit_jiggle_panel import RefitJiggleTransferPanel

    panel = RefitJiggleTransferPanel(None, part_names=("Cape", "Shirt"))
    panel.enabled_box.setChecked(True)
    panel.region.setCurrentIndex(panel.region.findData("selected"))
    assert not panel.valid()
    panel.parts.item(1).setCheckState(Qt.CheckState.Checked)
    assert panel.valid() and panel.settings().selected_parts == ("Shirt",)


def test_jiggle_panel_starts_from_the_session_history(app):
    from cdmw.ui.mesh_editor.refit_jiggle_panel import RefitJiggleTransferPanel

    history = JiggleTransferHistory()
    history.apply(JiggleTransferSettings(0.25, 0.05))
    panel = RefitJiggleTransferPanel(None, history=history)
    assert panel.enabled_box.isChecked() and panel.strength.value() == 25 and panel.distance.value() == 50


def test_body_hiding_panel_groups_tags_and_builds_choices(app):
    from cdmw.ui.mesh_editor.body_hiding_panel import BodyHidingPanel

    panel = BodyHidingPanel(None)
    panel.set_rules(shrink_rules(SHRINK))
    assert panel.choice() is None
    panel.enabled_box.setChecked(True)
    panel.select_tag("Hand")
    assert panel.choice() == BodyHidingChoice("Hand")
    assert "Nude, Underwear" in panel.readout.text() and "approximate" in panel.readout.text()
    panel.custom.setChecked(True)
    assert not panel.conflict.isHidden()
    with pytest.raises(ValueError):
        panel.choice()  # a custom rule must change something
    panel.remove_list.item(1).setCheckState(Qt.CheckState.Checked)
    assert panel.choice() == BodyHidingChoice("Hand", True, (), ("Underwear",))
    model = panel.tags.model()
    headers = [model.item(r).text() for r in range(model.rowCount()) if not model.item(r).data(Qt.ItemDataRole.UserRole)]
    assert headers == ["Head", "Shoulders and cloak", "Hands"]


def test_body_hiding_panel_reads_the_descriptor_off_the_ui_thread(app):
    from cdmw.ui.mesh_editor.body_hiding_panel import BodyHidingPanel

    panel = BodyHidingPanel(None, load_descriptor=lambda _stop: SHRINK, choice=BodyHidingChoice("Shoulder"))
    assert _pump(lambda: panel.current_rule() is not None)
    assert panel.enabled_box.isChecked() and panel.choice() == BodyHidingChoice("Shoulder")


def test_build_mod_explains_blockers_and_recovers_after_jiggle_restore(app, tmp_path):
    from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog

    owner = QWidget()
    dialog = MeshModExportDialog(owner, title="Coat", description="D", output_parent=str(tmp_path),
                                 output_choice="", manager_profile="dmm", body_files=("body.pac",),
                                 refit_panels={"part_names": ("Shirt",)})
    panel = dialog.jiggle_panel
    panel.enabled_box.setChecked(True)
    panel.region.setCurrentIndex(panel.region.findData("selected"))
    assert not panel.valid() and not dialog.build_button.isEnabled()
    panel.restore_button.click()
    assert panel.valid() and panel.settings() is None
    assert dialog.build_button.isEnabled()
    assert dialog.destination.text() == str(dialog.output_path())
    dialog.mod_name.clear()
    assert not dialog.build_button.isEnabled() and "name" in dialog.destination.text().lower()
    dialog.mod_name.setText("Coat")
    dialog.output_parent.setText("relative")
    assert not dialog.build_button.isEnabled() and "folder" in dialog.destination.text().lower()
    dialog.output_parent.setText(str(tmp_path))
    dialog.keep_layers.setChecked(True)
    assert not dialog.build_button.isEnabled() and "layer" in dialog.destination.text().lower()
    dialog.keep_layers.setChecked(False)
    assert dialog.build_button.isEnabled() and dialog.destination.text() == str(dialog.output_path())


def test_export_dialog_shows_refit_panels_and_excludes_keep_layers(app):
    from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog

    owner = QWidget()
    dialog = MeshModExportDialog(owner, title="T", description="D", output_parent=str(Path.cwd()),
                                 output_choice="", manager_profile="dmm", body_files=("body.pac",),
                                 refit_panels={"part_names": ("Shirt",)})
    assert dialog.jiggle_panel is not None and dialog.body_hiding_panel is not None
    dialog.body_hiding_panel.set_rules(shrink_rules(SHRINK))
    dialog.body_hiding_panel.enabled_box.setChecked(True)
    assert not dialog.keep_layers.isEnabled()
    dialog.body_hiding_panel.enabled_box.setChecked(False)
    dialog.keep_layers.setChecked(True)
    assert not dialog.body_hiding_panel.enabled_box.isEnabled()
    plain = MeshModExportDialog(owner, title="T", description="D", output_parent=str(Path.cwd()),
                                output_choice="", manager_profile="dmm")
    assert plain.jiggle_panel is None and plain.jiggle_transfer_settings() is None


# -- Build Mod step -------------------------------------------------------------------------------


def test_build_step_transfers_into_written_garments_only(monkeypatch):
    from cdmw.services import mesh_service_morph_jiggle as module

    body_data, garment_data = _fixture(jiggle_low=0), _fixture(jiggle_low=15, z=655)
    body_entry = ArchiveEntry(BODY, Path("b"), Path("b"), 0, 1, 1, 0, 0)
    garment_entry = ArchiveEntry("character/model/1_pc/2_phw/armor/g.pac", Path("g"), Path("g"), 0, 1, 1, 0, 0)
    assets = (SimpleNamespace(entry=body_entry, source=SimpleNamespace(original_data=body_data), part_indices=(0,), role="body"),
              SimpleNamespace(entry=garment_entry, source=SimpleNamespace(original_data=garment_data), part_indices=(1,), role="armor"))
    context = SimpleNamespace(assets=assets)
    state = SimpleNamespace(driver_submesh_indices=(0,), refit=SimpleNamespace(garment_submesh_indices=(1,), garment_settings=()))
    monkeypatch.setattr("cdmw.services.mesh_archive_refit.archive_refit_body_assets", lambda _c, _s: (assets[0],))
    monkeypatch.setattr(module, "palette_names", lambda data, _sk: BODY_NAMES if data == body_data else GARMENT_NAMES)
    plan = module.plan_jiggle_transfer(context, state, SimpleNamespace(submeshes=[]), JiggleTransferSettings(),
                                       lambda _asset: object())
    requests = [ArchivePatchRequest(garment_entry, garment_data),
                ArchivePatchRequest(ArchiveEntry("character/x.pac_xml", Path("x"), Path("x"), 0, 1, 1, 0, 0), b"<x/>")]
    result, report = module.apply_jiggle_transfer(plan, requests, replace_request=lambda r, d: ArchivePatchRequest(r.entry, d))
    assert result[0].payload_data != garment_data and result[1] is requests[1]
    assert report.raised > 0 and "Experimental" in report.summary()


def test_a_stored_body_hiding_choice_stands_until_the_tags_load(app):
    import threading

    from cdmw.ui.mesh_editor.body_hiding_panel import BodyHidingPanel

    release = threading.Event()

    def slow(_stop):
        release.wait(5)
        return SHRINK

    panel = BodyHidingPanel(None, load_descriptor=slow, choice=BodyHidingChoice("Shoulder"))
    assert panel.choice() == BodyHidingChoice("Shoulder")  # a quick Build keeps it
    release.set()
    assert _pump(lambda: panel.current_rule() is not None)
    assert panel.choice() == BodyHidingChoice("Shoulder")
    panel.close_panel()


def test_the_chooser_opens_on_the_dropdowns_source_without_the_archive_option(app):
    from cdmw.ui.mesh_editor.refit_body_source_dialog import RefitBodySourceDialog

    dialog = RefitBodySourceDialog(None, initial_source="local", allow_archive=False)
    assert dialog.source() == "local" and dialog.archive_option.isHidden()
    plain = RefitBodySourceDialog(None)
    assert plain.source() == "archive" and not plain.archive_option.isHidden()
