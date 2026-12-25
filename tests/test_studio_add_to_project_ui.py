"""Headless checks for the studios' "Add to Active Project (.cdmwproj)" buttons (plan #6).

UI & HUD Studio's Export page, Atmosphere & Weather's header and Audio & Voiceover's Bus
Mixer each add their edits off the UI thread; an open Drafts & Mods workspace reloads the
project, and a copy it held from before is never saved over the studio's component.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.services import cdmwproj_service as svc
from tests.test_audio_studio_workspace import archives, studio as audio_studio  # noqa: F401  (fixtures)


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def pump(app, condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return condition()


@pytest.fixture
def drafts(tmp_path):
    return tmp_path / "drafts"


@pytest.fixture
def project(tmp_path, drafts):
    folder = tmp_path / "projects" / "outfit"
    svc.create_project(folder, "Outfit", draft_root=drafts)
    return folder


@pytest.fixture
def named(monkeypatch):
    from cdmw.ui.saved_work import add_to_project

    names = []

    def answer(*_args, text="", **_kwargs):
        names.append(text)
        return (text + " (mine)" if text else "Mine"), True

    monkeypatch.setattr(add_to_project.QInputDialog, "getText", staticmethod(answer))
    return names


def _components(project: Path):
    return svc.open_project(project).components


def _wire(action, drafts):
    statuses = []
    action._draft_root = lambda: drafts
    action.status.connect(lambda text, error: statuses.append((text, error)))
    return statuses


def test_a_workspace_copy_from_before_a_studio_add_is_read_again_not_saved(app, tmp_path, drafts, project):
    from cdmw.domain.projects.project_schema import set_preset
    from cdmw.services import studio_project_components as studio
    from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel
    from tests.test_studio_project_components import _edits

    panel = ProjectWorkspacePanel(draft_root=lambda: drafts)
    try:
        panel.open_project(project)
        assert pump(app, lambda: panel.project is not None and not panel.jobs.busy)
        held = panel.project
        studio.add_to_active_project(drafts, "atmosphere_edit", "Sky", studio.atmosphere_component(_edits()),
                                     studio=studio.STUDIO_ATMOSPHERE)
        # No event reached the panel; it still holds its earlier copy and saves a preset from it.
        assert panel.project is held and panel.table.rowCount() == 0
        panel._save(set_preset(held, "Light", []))
        assert pump(app, lambda: not panel.jobs.busy and panel.table.rowCount() == 1)
        assert "read again" in panel.status.text()
        assert [item.title for item in _components(project)] == ["Sky"], "the studio's component was kept"
        assert "Light" not in {preset.name for preset in svc.open_project(project).presets}
        panel._save(set_preset(panel.project, "Light", []))
        assert pump(app, lambda: not panel.jobs.busy and "Light" in {p.name for p in panel.project.presets})
        assert [item.title for item in _components(project)] == ["Sky"]
    finally:
        panel.request_shutdown()
        panel.jobs.wait(5.0)
        panel.deleteLater()
        app.processEvents()


def test_bus_mixer_adds_its_plan_with_the_init_banks_digest(app, audio_studio, drafts, project, named):  # noqa: F811
    import hashlib

    from cdmw.domain.audio.audio_edit import component_from_document
    from cdmw.domain.audio.bus_mixer import INIT_BANK_PATH
    from cdmw.ui.audio_studio.workspace import TAB_MIXER
    from tests.test_audio_studio_domain import SFX, init_bank

    audio_studio.tabs.setCurrentIndex(TAB_MIXER)
    page = audio_studio.mixer_page
    assert pump(app, lambda: page.view is not None)
    tray = audio_studio.replacements
    statuses = _wire(tray.project_action, drafts)
    assert tray.project_action.button.isHidden()
    tray.project_action.trigger()
    assert "Nothing has been changed" in tray.status_label.text() and not named
    row = next(index for index, bus in enumerate(page.view.rows) if bus.object_id == SFX)
    page.table.item(row, 4).setText("-12")
    tray.project_action.button.click()
    assert pump(app, lambda: statuses and statuses[-1][0].startswith("Added")), statuses
    (component,) = _components(project)
    audio = component_from_document(component.document)
    (bank,) = audio.banks
    assert bank.path == INIT_BANK_PATH and bank.base_sha256 == hashlib.sha256(init_bank()).hexdigest()
    assert [(edit.object_id, edit.value) for edit in bank.plan.values] == [(SFX, -12.0)]
    assert not audio_studio.writes, "adding to the project writes no loose mod"
    tray.project_action.wait(5.0)


def test_with_no_active_project_the_studio_asks_for_a_project_folder(app, tmp_path, project, named, monkeypatch):
    from cdmw.services import studio_project_components as studio
    from cdmw.ui.saved_work import add_to_project
    from tests.test_studio_project_components import _edits

    asked = []
    monkeypatch.setattr(add_to_project.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *args, **kwargs: asked.append(args) or str(project)))
    owner = add_to_project.QWidget()
    fresh = tmp_path / "fresh-drafts"
    edits = _edits()
    action = add_to_project.AddToProjectAction(
        owner, kind="atmosphere_edit", studio="atmosphere",
        collect=lambda: ("Sky", lambda _stop, _title: studio.atmosphere_component(edits)),
        draft_root=lambda: fresh)
    statuses = []
    action.status.connect(lambda text, error: statuses.append((text, error)))
    added = []
    action.added.connect(added.append)
    try:
        action.trigger()
        assert pump(app, lambda: added)
        assert len(asked) == 1 and svc.active_workspace(fresh) == project.resolve()
        assert [item.title for item in _components(project)] == ["Sky (mine)"]
        monkeypatch.setattr(add_to_project.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))
        svc.forget_workspace(fresh, project)
        action.trigger()
        assert pump(app, lambda: statuses[-1][1] and "Nothing was added" in statuses[-1][0])
    finally:
        action.request_shutdown()
        action.wait(5.0)
        owner.deleteLater()
        app.processEvents()


def test_the_main_window_names_the_drafts_root_the_active_project_is_read_from(app, tmp_path, drafts, project,
                                                                               named):
    from PySide6.QtWidgets import QMainWindow, QWidget

    from cdmw.services import studio_project_components as studio
    from cdmw.ui.saved_work import add_to_project
    from tests.test_studio_project_components import _edits

    class Window(QMainWindow):
        def _mesh_saved_work_root(self):
            return drafts

    window = Window()
    owner = QWidget()
    window.setCentralWidget(owner)
    action = add_to_project.AddToProjectAction(
        owner, kind="atmosphere_edit", studio="atmosphere",
        collect=lambda: ("Sky", lambda _stop, _title: studio.atmosphere_component(_edits())))
    try:
        statuses = []
        action.status.connect(lambda text, error: statuses.append((text, error)))
        action.button.click()
        assert pump(app, lambda: statuses and statuses[-1][0].startswith("Added")), statuses
        assert [item.kind for item in _components(project)] == ["atmosphere_edit"]
    finally:
        action.request_shutdown()
        action.wait(5.0)
        window.deleteLater()
        app.processEvents()


def test_batch_replace_adds_the_checked_batch_as_finished_media(app, tmp_path, drafts, project, named, monkeypatch):
    from cdmw.domain.audio.audio_batch_plan import TARGET_NAMED_VOICE, ReplacementInput, plan_batch
    from cdmw.domain.audio.audio_edit import component_from_document
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace
    from tests.test_archive_wwise_bank_structure import vorbis
    from tests.test_audio_studio_domain import _Entry
    from tests.test_audio_voiceover import NAMED

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, **_kw: (entry.data, False, ""))
    entry = _Entry(NAMED, vorbis(8, 32))
    mapping = {NAMED.casefold(): (entry,)}
    workspace = AudioStudioWorkspace(AudioStudioHost(entries_by_normalized_path=lambda: mapping,
                                                     archive_entries=lambda: (entry,), cache_dir=tmp_path / "cache"))
    try:
        page = workspace.replacements
        statuses = _wire(page.project_action, drafts)
        page.add_targets([NAMED])
        page.project_action.button.click()
        assert "needs a file" in page.status_label.text() and not named
        user_wem = tmp_path / "mine.wem"
        user_wem.write_bytes(vorbis(4, 16))
        page.set_source(NAMED, str(user_wem))
        page.plan = plan_batch([ReplacementInput(NAMED, str(user_wem), TARGET_NAMED_VOICE)], wwise_available=False)
        page.project_action.button.click()
        assert pump(app, lambda: statuses and statuses[-1][0].startswith("Added")), statuses
        (component,) = _components(project)
        (media,) = component_from_document(component.document).media
        assert media.target.casefold() == NAMED.casefold()
        assert (project / media.asset).read_bytes() == user_wem.read_bytes()
    finally:
        workspace.shutdown()
        workspace.replacements.project_action.wait(5.0)
        workspace.runner.wait_for_done(5000)
        workspace.deleteLater()
        app.processEvents()


def test_the_studios_stop_their_add_jobs_on_shutdown(app, tmp_path):
    from PySide6.QtWidgets import QWidget

    from cdmw.ui.saved_work import add_to_project

    owner = QWidget()
    action = add_to_project.AddToProjectAction(
        owner, kind="atmosphere_edit", studio="atmosphere", collect=lambda: ("", None))
    action.request_shutdown()
    assert action.jobs.stopping or not action.jobs.busy
    action.jobs.start("late", lambda _stop, _log: ("added", None))
    assert not action.jobs.busy, "no job starts after shutdown"
    owner.deleteLater()
    app.processEvents()
