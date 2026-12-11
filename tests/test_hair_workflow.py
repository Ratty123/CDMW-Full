"""Real Qt construction and resident request lifecycle for the Hair workflow."""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.domain.archives.catalogue import ArchiveSessionHandle
from cdmw.domain.archives.character_catalogue import CharacterCatalogSearchResult
from cdmw.ui.mesh_editor import hair_context_preparation as context_module
from cdmw.ui.mesh_editor import hair_reference_picker as picker_module
from tests.test_character_finder_dialog import Service, Preview, Host, row, detail

_APP = None


class Preparation(QObject):
    ready = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, _service, parent=None):
        super().__init__(parent)
        self.started = []
        self.cancelled = 0

    def start(self, value, token): self.started.append((value, token))
    def cancel(self): self.cancelled += 1


@pytest.fixture
def owner(monkeypatch, tmp_path):
    global _APP
    _APP = QApplication.instance() or QApplication([])
    monkeypatch.setattr(context_module, "CharacterPreviewPreparation", Preparation)
    monkeypatch.setattr(picker_module, "CharacterPreviewPreparation", Preparation)
    monkeypatch.setattr(picker_module, "CharacterFinderPreviewController", Preview)
    monkeypatch.setattr(picker_module, "RustPreviewHostFrame", Host)
    window = QWidget()
    window.archive = window
    window.archive_catalogue_service = Service()
    window.archive_catalogue_service.current_session = ArchiveSessionHandle("session-a", "C:/game", "fp", 10, 3, True)
    window._native_preview_package_cache_root = lambda: tmp_path
    window._current_model_preview_render_settings = lambda: None
    yield window
    for picker in list(getattr(window, "_hair_reference_dialogs", ())):
        picker.reject()
        picker._release()
    window.deleteLater()
    _APP.processEvents()


@pytest.mark.parametrize("role", ["head", "body"])
def test_reference_picker_requests_eligibility_before_pagination_and_defends_selection(owner, role):
    dialog = picker_module.HairReferencePickerDialog(owner, role)
    QApplication.processEvents()
    service = owner.archive_catalogue_service
    token, request, _ = service.calls[-1]
    assert request.selection_purpose == "hair_" + role
    assert request.body_family == "2_phw" and request.role is None
    path = ("character/model/1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pac" if role == "head"
            else "character/model/1_pc/2_phw/nude/cd_phw_00_nude_00_0001_damian.pac")
    good = row(1, role=role if role == "head" else "whole_character", path=path, body_family="2_phw")
    bad = [replace(good, key="armor", path="character/model/1_pc/2_phw/armor/cd_phw_00_ub.pac"),
           replace(good, key="other-family", body_family="1_phm"), replace(good, key="ambiguous", model_count=2)]
    service.result_ready.emit(token, "search_character_catalog", CharacterCatalogSearchResult("session-a", 100, 0, 72, (good, *bad), (), ()))
    assert dialog.grid.count() == 1
    assert dialog._rows == {good.key: good}
    dialog._page(1)
    assert service.calls[-1][1].page_start == 72
    dialog.search.setText("matching")
    dialog._timer.stop()
    dialog._search()
    assert service.calls[-1][1].page_start == 0
    dialog.reject()
    service.result_ready.emit(token, "search_character_catalog", CharacterCatalogSearchResult("session-a", 1, 0, 72, (good,), (), ()))
    assert dialog._closed


def test_automatic_context_selects_matching_roles_cancels_stale_work_and_reuses_generation(owner):
    service = owner.archive_catalogue_service
    resolver = context_module.HairContextPreparation(service)
    emitted, errors = [], []
    resolver.ready.connect(emitted.append)
    resolver.failed.connect(errors.append)
    resolver.start()
    old_request = service.calls[-1][0]
    resolver.start()
    request = service.calls[-1][0]
    assert old_request in service.cancelled
    head = SimpleNamespace(entry_id=1, extension=".pac", path="character/model/1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pac", basename="head.pac")
    body = SimpleNamespace(entry_id=2, extension=".pac", path="character/model/1_pc/2_phw/nude/cd_phw_00_nude_00_0001_damian.pac", basename="body.pac")
    fuzz = SimpleNamespace(entry_id=3, extension=".pac", path="character/model/1_pc/2_phw/nude/cd_phw_00_fuzz.pac", basename="fuzz.pac")
    value = replace(detail(row()), models=(head, body, fuzz), appearance_path=context_module.DAMIANE_APPEARANCE)
    service.result_ready.emit(old_request, "get_character_catalog_detail", value)
    assert not resolver._preparation.started
    service.result_ready.emit(request, "get_character_catalog_detail", value)
    prepared, token = resolver._preparation.started[-1]
    assert prepared.models == (head, body)
    inputs = SimpleNamespace(detail=value, dependencies_complete=True, entries=(head, body), entries_by_id={1: head, 2: body})
    resolver._preparation.ready.emit(token, inputs)
    assert not errors and emitted[-1].head is head and emitted[-1].body is body
    count = len(service.calls)
    resolver.start()
    assert len(service.calls) == count and emitted[-1] is emitted[0]
    service.session_published.emit(service.current_session)
    resolver.start()
    assert len(service.calls) == count + 1


def test_reference_roles_accept_bodies_renamed_by_the_dlc_update():
    from cdmw.domain.hair_characters import hair_character
    damiane, oongka = hair_character("Damiane"), hair_character("Oongka")
    for body in ("character/model/1_pc/2_phw/nude/phw_00_nude_00_0001_damian.pac",
                 "character/model/1_pc/2_phw/nude/cd_phw_00_nude_00_0001_damian.pac"):
        assert damiane.accepts_reference(body, "body")
        assert not damiane.accepts_reference(body, "head")
    assert damiane.accepts_reference("character/model/1_pc/2_phw/head/head/phw_00_head_00_0111.pac", "head")
    assert oongka.accepts_reference("character/model/1_pc/5_pom/nude/pom_00_nude_00_0001.pac", "body")
    assert not damiane.accepts_reference("character/model/1_pc/2_phw/nude/phw_00_fuzz_00_0001.pac", "body")
    assert not damiane.accepts_reference("character/model/1_pc/1_phm/nude/phm_00_nude_00_0001.pac", "body")


def test_hair_button_opens_single_setup(owner, monkeypatch):
    from cdmw.ui.mesh_editor import hair_flow
    calls = []
    monkeypatch.setattr(hair_flow, "start_hair_workflow", lambda *args: calls.append(args))
    bar = hair_flow.build_hair_entry_bar(owner)
    from PySide6.QtWidgets import QPushButton
    button = bar.findChild(QPushButton, "MeshEditorHairMenu")
    assert button.text() == "Hair Tools (Experimental)" and button.menu() is None
    button.click()
    assert calls == [(owner,)]


def test_single_setup_requires_character_and_catalogue_and_rejects_stale_choices(owner, monkeypatch):
    from cdmw.ui.mesh_editor import hair_setup_dialog as setup
    from cdmw.ui.mesh_editor import hair_flow
    from tests.test_hair_registration import XML, STEM
    from cdmw.core import archive_extraction
    tasks = []
    owner._run_utility_task_when_idle = lambda **kwargs: tasks.append(kwargs)
    hair_flow.build_hair_entry_bar(owner)
    dialog = setup.HairSetupDialog(owner)
    from PySide6.QtWidgets import QLabel
    assert dialog.windowTitle() == "Hair Tools (Experimental)"
    assert any(label.text() == "Not tested in game. Hairstyles may not work correctly."
               and not label.isHidden() for label in dialog.findChildren(QLabel))
    assert dialog.character.currentData() is None
    assert dialog.mode.currentData() == "existing"
    assert not hasattr(dialog, "preset")
    assert not dialog.waiting_start.isEnabled()
    assert not owner.archive_catalogue_service.calls
    dialog.character.setCurrentIndex(dialog.character.findData("Oongka"))
    request = owner.archive_catalogue_service.calls[-1][1]
    assert "oongka" in request.key
    context = SimpleNamespace(character="Oongka", dependencies=SimpleNamespace(entry_for_path=lambda path: SimpleNamespace(orig_size=len(XML))))
    dialog._context_ready(context)
    assert len(tasks) == 1
    monkeypatch.setattr(archive_extraction, "read_archive_entry_data", lambda entry: (XML, ""))
    # The real utility callable accepts its logger argument.
    choices = tasks[0]["task"](lambda _: None)
    assert choices.choices[0].prefab_stem == STEM
    assert choices.mod_added == frozenset()
    dialog.character.setCurrentIndex(dialog.character.findData("Kliff"))
    tasks[0]["on_complete"](choices)
    assert dialog._picker is None
    dialog.reject()
    assert dialog._closed
    owner.archive_catalogue_service.current_session = None
    unavailable = setup.HairSetupDialog(owner, character="Damiane")
    assert not unavailable.waiting_start.isEnabled() and "catalogue" in unavailable.status.text()
    unavailable.reject()


@pytest.mark.parametrize("mode", ["generated", "existing"])
@pytest.mark.parametrize("slot_key", [b"Hair", b"hairShape"])
def test_setup_reads_catalogue_and_starts_selected_mode(owner, monkeypatch, mode, slot_key):
    from cdmw.core import archive_extraction
    from cdmw.ui.mesh_editor.hair_setup_dialog import HairSetupDialog
    from tests.test_hair_catalogue_icons import IconService
    from tests.test_hair_registration import XML, MESH

    service = IconService()
    service.current_session = owner.archive_catalogue_service.current_session
    owner.archive_catalogue_service = service
    tasks = []
    owner._run_utility_task_when_idle = lambda **kwargs: tasks.append(kwargs)
    data = XML.replace(b'UIKey="hairShape"', b'UIKey="' + slot_key + b'"')
    monkeypatch.setattr(archive_extraction, "read_archive_entry_data", lambda entry: (data, ""))
    dialog = HairSetupDialog(owner, character="Damiane", mode=mode)
    dialog.show()
    QApplication.processEvents()
    assert dialog.height() <= 300
    context = SimpleNamespace(character="Damiane", arguments=lambda: {"character": "Damiane"},
        dependencies=SimpleNamespace(entry_for_path=lambda _: SimpleNamespace(orig_size=len(data))))
    dialog._context_ready(context)
    loading = tasks.pop()
    loading["on_complete"](loading["task"](lambda _: None))
    picker = dialog._picker
    assert picker is not None
    QApplication.processEvents()
    token, request, _ = next(call for call in reversed(service.calls) if call[0].startswith("detail"))
    selected = row(path=MESH, key=request.key, body_family="2_phw", role="hair")
    target = SimpleNamespace(identity="hair", path=MESH, basename=MESH.rsplit("/", 1)[-1])
    value = replace(detail(selected), models=(SimpleNamespace(entry_id=1),))
    service.result_ready.emit(token, "get_character_catalog_detail", value)
    inputs = SimpleNamespace(detail=value, dependencies_complete=True, entries=(target,), entries_by_id={1: target})
    picker._audit_done(picker._generation, inputs, "")
    assert picker.grid.count() == 1 and picker.choose.isEnabled()
    assert not tasks and dialog.prepared_result is None
    if mode == "generated":
        assert picker.isHidden() and dialog.height() <= 300
        assert dialog.waiting_start.isEnabled()
        dialog.waiting_start.click()
    else:
        assert not picker.isHidden() and dialog.height() > 300
        assert dialog.waiting_start.isHidden()
        picker.choose.click()
    assert dialog.selected_entry is target and len(tasks) == 1
    assert "Preparing the new editor scene" in dialog.status.text()
    assert dialog.height() <= 300
    dialog.reject()


@pytest.mark.parametrize("mode", ["generated", "existing"])
def test_setup_loading_failure_and_retry_keep_controls_compact(owner, mode):
    from PySide6.QtWidgets import QLabel
    from cdmw.ui.mesh_editor.hair_setup_dialog import HairSetupDialog

    dialog = HairSetupDialog(owner, character="Damiane", mode=mode)
    dialog.show()
    QApplication.processEvents()
    assert dialog.height() <= 300
    dialog.resize(1060, 800)
    QApplication.processEvents()
    notice = next(label for label in dialog.findChildren(QLabel) if label.text().startswith("Not tested"))
    assert notice.height() < notice.fontMetrics().lineSpacing() * 3
    assert dialog.character.geometry().top() - notice.geometry().bottom() < 40
    assert dialog.status.geometry().top() - dialog.mode.geometry().bottom() < 40
    assert dialog.waiting_start.geometry().top() == dialog.cancel_button.geometry().top()
    assert dialog.waiting_start.width() < dialog.width() // 2
    dialog._resolver.failed.emit("Unavailable catalogue")
    assert "Unavailable catalogue" in dialog.status.text()
    assert not dialog.waiting_start.isEnabled()
    assert dialog.retry.isEnabled()
    previous = len(owner.archive_catalogue_service.calls)
    dialog.retry.click()
    QApplication.processEvents()
    assert len(owner.archive_catalogue_service.calls) == previous + 1
    assert dialog.height() <= 300 and "Loading" in dialog.status.text()
    dialog.reject()


def test_reference_geometry_cache_is_bounded_generation_scoped_and_returns_isolated_snapshots(monkeypatch):
    import threading
    from cdmw.workers import mesh_archive_refit_worker as worker
    calls=[]
    def prepare(args, stop):
        calls.append(args)
        return {**args,"_archive_snapshot":SimpleNamespace(original_data=b"owned",mesh=SimpleNamespace(submeshes=[SimpleNamespace(vertices=[[0,0,0]],faces=[])])),
            "_archive_preview_lease":None,"_archive_neutral_appearance":None,"_archive_appearance_warning":"","_archive_material_reason":""}
    monkeypatch.setattr(worker,"_prepare_hair_geometry_source",prepare)
    monkeypatch.setattr(worker,"_hair_references",worker.OrderedDict())
    args={"_archive_entry":SimpleNamespace(identity="head"),"_hair_context_identity":("session","generation1")}
    first=worker.prepare_hair_reference_source(args,threading.Event())
    first["_archive_snapshot"].mesh.submeshes[0].vertices[0][0]=99
    second=worker.prepare_hair_reference_source(args,threading.Event())
    assert len(calls)==1 and second["_archive_snapshot"].mesh.submeshes[0].vertices==[[0,0,0]]
    for index in range(6):worker.prepare_hair_reference_source({**args,"_archive_entry":SimpleNamespace(identity=str(index))},threading.Event())
    assert len(worker._hair_references)==4
    worker.prepare_hair_reference_source({**args,"_hair_context_identity":("session","generation2")},threading.Event())
    assert len(worker._hair_references)==1
    stop=threading.Event();stop.set()
    with pytest.raises(RuntimeError):worker.prepare_hair_reference_source(args,stop)


@pytest.mark.parametrize("ending", ["ready", "failure", "cancel", "catalogue_change"])
def test_setup_waits_for_prepared_scene_and_disposes_obsolete_results(owner, ending):
    from PySide6.QtWidgets import QDialog
    from cdmw.ui.mesh_editor.hair_setup_dialog import HairSetupDialog
    tasks, accepted, closed = [], [], []
    owner._run_utility_task_when_idle = lambda **kwargs: tasks.append(kwargs)
    dialog = HairSetupDialog(owner, character="Damiane")
    dialog.context = SimpleNamespace(character="Damiane", arguments=lambda: {"character":"Damiane"})
    picker = QDialog(dialog)
    picker._closed = True
    picker.selected_entry = SimpleNamespace(identity="chosen")
    picker.selected_dependencies = object()
    dialog._picker = picker
    dialog.accepted.connect(lambda: accepted.append(True))
    dialog._selected(picker, QDialog.Accepted)
    assert not accepted and len(tasks) == 1
    assert not dialog.mode.isEnabled() and not dialog.character.isEnabled()
    prepared = SimpleNamespace(service=SimpleNamespace(close_edit_session=lambda *args, **kwargs: closed.append(args)),
                               view=SimpleNamespace(session_id="isolated"))
    if ending == "failure":
        tasks[0]["on_error"]("Failed reference")
        assert dialog.retry.isEnabled() and "Failed reference" in dialog.status.text()
        assert not accepted
    else:
        if ending == "cancel": dialog.reject()
        if ending == "catalogue_change": dialog._session_changed(None)
        tasks[0]["on_complete"](prepared)
        assert bool(accepted) == (ending == "ready")
        assert bool(closed) == (ending != "ready")
    dialog.reject()


def test_same_create_target_starts_empty_without_reopening_archive(owner, monkeypatch):
    from PySide6.QtWidgets import QDialog, QComboBox
    from cdmw.ui.mesh_editor import hair_setup_dialog, hair_flow
    sent, opened = [], []
    target = SimpleNamespace(path="character/model/1_pc/2_phw/head/hair/cd_phw_00_hair_00_0008_01_player.pac", identity="hair")
    state = SimpleNamespace(payload={"template":{"character":"Damiane"}, "groups":[{"mode":"generated"}], "converted":False})
    owner.standalone_rust_authoring_session = SimpleNamespace(closed=False, shadow_service=SimpleNamespace(_session=lambda _: SimpleNamespace(hair_state=state)), shadow_session_id="current")
    owner._current_target_entry = lambda: target
    owner.shell = SimpleNamespace(_activate_tool_widget=lambda _: None, _prepare_mesh_editor_archive_launch=lambda *args, **kwargs: opened.append(args))
    owner._rust_host_message = lambda event, **kwargs: {"event":event, **kwargs}
    owner._send_rust_message = lambda message: sent.append(message) or True
    hair_flow.build_hair_entry_bar(owner)
    class Setup(QDialog):
        def __init__(self, owner, **kwargs):
            super().__init__(owner)
            self._closed = False
            self.selected_entry, self.prepared_result = target, None
            self.context = SimpleNamespace(character="Damiane")
            self.mode = QComboBox()
            self.mode.addItem("Create", "generated")
    monkeypatch.setattr(hair_setup_dialog, "HairSetupDialog", Setup)
    dialog = hair_flow.start_hair_workflow(owner)
    dialog.accept()
    assert not opened and sent == [{"event":"hair_start_empty", "request_id":0}]


def test_context_rejects_stale_preparation_failures_and_reports_catalogue_change(owner):
    resolver=context_module.HairContextPreparation(owner.archive_catalogue_service)
    errors=[];resolver.failed.connect(errors.append)
    resolver.start();old=resolver._token;resolver.start()
    resolver._preparation.failed.emit(old,"stale")
    assert errors==[]
    owner.archive_catalogue_service.session_published.emit(owner.archive_catalogue_service.current_session)
    assert len(errors)==1 and "changed" in errors[0]


def test_picker_selection_owns_preparation_and_can_retry_failure(owner):
    dialog = picker_module.HairReferencePickerDialog(owner, "hair", styles=((0, "first"), (1, "second")))
    QApplication.processEvents()
    first, second = row(1), row(2)
    dialog._details = {item.key: replace(detail(item), models=(SimpleNamespace(entry_id=i),))
                       for i, item in enumerate((first, second))}
    dialog._add(first)
    dialog._add(second)
    dialog.grid.setCurrentRow(0)
    dialog.choose.click()
    first_token = dialog._prepare.started[-1][1]
    dialog.grid.setCurrentRow(1)
    dialog.choose.click()
    second_token = dialog._prepare.started[-1][1]
    before = dialog.status.text()
    dialog._prepare.failed.emit(first_token, "Obsolete failure")
    assert dialog.status.text() == before
    dialog._prepare.failed.emit(second_token, "Try again")
    assert dialog.status.text() == "Try again" and dialog.choose.isEnabled()
    dialog.choose.click()
    retry_token = dialog._prepare.started[-1][1]
    assert len({first_token, second_token, retry_token}) == 3
    dialog._prepare.failed.emit(second_token, "Late retry failure")
    assert dialog.status.text() == "Preparing character materials…"
    dialog._preview.failed.emit(first.key, "Unselected thumbnail failure")
    assert dialog.status.text() == "Preparing character materials…"
    target = SimpleNamespace(path="hair.pac", basename="hair.pac")
    inputs = SimpleNamespace(detail=dialog._details[second.key], dependencies_complete=True,
                             entries=(target,), entries_by_id={1: target})
    dialog._prepare.ready.emit(second_token, inputs)
    assert dialog.selected_entry is None and not dialog._closed
    dialog._prepare.ready.emit(retry_token, inputs)
    assert dialog.selected_entry is target and dialog._closed


def test_unsupported_registered_style_is_inspectable_and_next_verified_base_selected(owner):
    from PySide6.QtCore import Qt
    dialog = picker_module.HairReferencePickerDialog(owner, "hair", styles=((0, "first"), (1, "second")), audit_hair=True)
    QApplication.processEvents()
    first, second = row(1), row(2)
    dialog._details = {item.key: replace(detail(item), models=(SimpleNamespace(entry_id=i),))
                       for i, item in enumerate((first, second))}
    dialog._add(first)
    dialog._add(second)
    dialog._select_row(0)
    dialog._audit_active = first.key
    dialog._audit_done(dialog._generation, None, "This registered hairstyle uses multiple PAC meshes.")
    assert dialog.grid.item(0).flags() & Qt.ItemIsEnabled
    assert "multiple PAC" in dialog.grid.item(0).toolTip() and not dialog.choose.isEnabled()
    inputs = SimpleNamespace(detail=dialog._details[second.key])
    dialog._audit_active = second.key
    dialog._audit_done(dialog._generation, inputs, "")
    assert dialog._key() == second.key and dialog.choose.isEnabled()
    assert dialog.selected_entry is None  # Choices are checked without starting the editor.
    dialog.reject()


def test_finished_checks_do_not_reload_preview_and_selected_style_is_checked_next(owner):
    dialog = picker_module.HairReferencePickerDialog(owner, "hair",
        styles=((0, "first"), (1, "second"), (2, "third")), audit_hair=True)
    QApplication.processEvents()
    first, second, third = row(1), row(2), row(3)
    dialog._details = {item.key: replace(detail(item), models=(SimpleNamespace(entry_id=i),))
                       for i, item in enumerate((first, second, third))}
    for item in (first, second, third):
        dialog._add(item)
    dialog._audit_queue = [dialog._details[k.key] for k in (second, third)]
    dialog._audit_active = first.key
    dialog._select_row(0)
    shown = len(dialog._preview.selected)
    # Each finished check reselects the row; the viewport must not reload.
    dialog._audit_done(dialog._generation, SimpleNamespace(detail=dialog._details[first.key]), "")
    assert len(dialog._preview.selected) == shown and dialog.choose.isEnabled()
    dialog._audit_prepare.started.clear()
    dialog._audit_active = second.key
    dialog._selection_touched = True
    dialog._select_row(2)
    assert dialog._audit_queue[0].row.key == third.key
    dialog._audit_done(dialog._generation, SimpleNamespace(detail=dialog._details[second.key]), "")
    assert dialog._key() == third.key
    assert dialog._audit_prepare.started[-1][0].row.key == third.key
    dialog.reject()


@pytest.mark.parametrize("interaction", ["mouse", "keyboard"])
def test_unavailable_hairstyle_can_show_its_reason_without_starting_or_losing_selection(owner, interaction):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    dialog = picker_module.HairReferencePickerDialog(owner, "hair",
        styles=((0, "first"), (1, "second"), (2, "third")), audit_hair=True)
    QApplication.processEvents()
    first, unavailable, pending = row(1), row(2), row(3)
    for index, item in enumerate((first, unavailable, pending)):
        dialog._details[item.key] = replace(detail(item), models=(SimpleNamespace(entry_id=index),))
        dialog._add(item)
    dialog._verified[first.key] = SimpleNamespace(detail=dialog._details[first.key])
    dialog._select_row(0)
    reason = "This registered hairstyle uses multiple PAC meshes. Choose another base."
    dialog._audit_active = unavailable.key
    dialog._audit_done(dialog._generation, None, reason)
    dialog.show()
    QApplication.processEvents()
    if interaction == "mouse":
        QTest.mouseClick(dialog.grid.viewport(), Qt.LeftButton,
            pos=dialog.grid.visualItemRect(dialog.grid.item(1)).center())
    else:
        QTest.keyClick(dialog.grid, Qt.Key_Right)
    assert dialog._key() == unavailable.key
    assert dialog.status.text() == reason and not dialog.choose.isEnabled()
    dialog._audit_active = pending.key
    dialog._audit_done(dialog._generation, SimpleNamespace(detail=dialog._details[pending.key]), "")
    assert dialog._key() == unavailable.key and dialog.status.text() == reason
    dialog._choose()  # A double click cannot bypass the disabled Start action.
    assert dialog.status.text() == reason and dialog.selected_entry is None and not dialog._closed
    assert dialog._prepare.started == []
    dialog._preparation_failed(dialog._preparation_generation, reason)
    assert not dialog.choose.isEnabled()
    dialog.reject()


@pytest.mark.parametrize("interaction", ["mouse", "keyboard"])
@pytest.mark.parametrize("verified", [False, True])
def test_hairstyle_selection_survives_other_background_checks(owner, interaction, verified):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    dialog = picker_module.HairReferencePickerDialog(owner, "hair",
        styles=((0, "first"), (1, "second"), (2, "third")), audit_hair=True)
    QApplication.processEvents()
    first, second, selected = row(1), row(2), row(3)
    dialog._details = {item.key: replace(detail(item), models=(SimpleNamespace(entry_id=i),))
                       for i, item in enumerate((first, second, selected))}
    for item in (first, second, selected):
        dialog._add(item)
    dialog._verified[first.key] = SimpleNamespace(detail=dialog._details[first.key])
    if verified:
        dialog._verified[selected.key] = SimpleNamespace(detail=dialog._details[selected.key])
    dialog._select_row(0)
    if interaction == "keyboard":
        QTest.keyClick(dialog.grid, Qt.Key_End)
    else:
        dialog.grid.setCurrentRow(2)
        dialog.grid.itemClicked.emit(dialog.grid.item(2))
    assert dialog._key() == selected.key
    dialog._audit_active = second.key
    dialog._audit_done(dialog._generation, SimpleNamespace(detail=dialog._details[second.key]), "")
    assert dialog._key() == selected.key
    assert dialog.choose.isEnabled() is verified
    dialog._audit_active = selected.key
    dialog._audit_done(dialog._generation, SimpleNamespace(detail=dialog._details[selected.key]), "")
    assert dialog._key() == selected.key and dialog.choose.isEnabled()
    dialog.reject()


def test_requested_hairstyle_is_selected_automatically_until_user_intervenes(owner):
    first, preferred = row(1), row(2)
    dialog = picker_module.HairReferencePickerDialog(owner, "hair", styles=((0, "first"), (1, "second")),
        audit_hair=True, preferred_path=preferred.path)
    QApplication.processEvents()
    for request, item in zip(owner.archive_catalogue_service.calls, (first, preferred)):
        value = replace(detail(item), models=(SimpleNamespace(entry_id=item.key),))
        owner.archive_catalogue_service.result_ready.emit(request[0], "get_character_catalog_detail", value)
        dialog._audit_done(dialog._generation, SimpleNamespace(detail=value), "")
    assert dialog._key() == preferred.key and dialog.choose.isEnabled()
    assert not dialog._selection_touched
    dialog.reject()


def test_create_checks_one_base_at_a_time_and_waits_for_start_without_thumbnails(owner):
    dialog = picker_module.HairReferencePickerDialog(owner, "hair",
        styles=((0, "first"), (1, "second"), (2, "third")), audit_hair=True, base_only=True)
    ready = []
    dialog.base_ready.connect(lambda: ready.append(True))
    QApplication.processEvents()
    service = owner.archive_catalogue_service
    assert len(service.calls) == 1
    for index, supported in [(0, False), (1, True)]:
        token = service.calls[-1][0]
        item = row(index + 1)
        value = replace(detail(item), models=(SimpleNamespace(entry_id=index),))
        service.result_ready.emit(token, "get_character_catalog_detail", value)
        target = SimpleNamespace(path=f"hair{index}.pac", basename=f"hair{index}.pac")
        inputs = SimpleNamespace(detail=dialog._details[item.key], dependencies_complete=True,
            entries=(target,), entries_by_id={index:target})
        dialog._audit_done(dialog._generation, inputs if supported else None, "" if supported else "Unsupported multi-PAC style")
    assert len(service.calls) == 2 and ready == [True]
    assert dialog._preview.selected == [] and dialog._preview.visible_rows == []
    assert dialog.choose.isEnabled() and dialog.selected_entry is None
    dialog._choose()
    assert dialog.selected_entry is target and dialog._closed


def test_large_hair_catalogue_deduplicates_pages_and_cancels_stale_searches(owner):
    stems = [f"cd_phw_00_hair_00_{i:04d}" for i in range(180)]
    styles = (*enumerate(stems), (180, stems[0]), (181, stems[0]))
    dialog = picker_module.HairReferencePickerDialog(owner, "hair", styles=styles)
    QApplication.processEvents()
    service = owner.archive_catalogue_service
    assert len(dialog._styles) == 180 and len(service.calls) == 4
    assert dialog.next.isEnabled() and not dialog.previous.isEnabled()
    while dialog._requests:
        token = next(iter(dialog._requests))
        request = next(call[1] for call in service.calls if call[0] == token)
        path = request.key.removeprefix("asset:")
        selected = row(len(service.calls), key=request.key, path=path)
        service.result_ready.emit(token, "get_character_catalog_detail", detail(selected))
        assert len(dialog._requests) <= 4
    assert len(service.calls) == 24 and dialog.grid.count() == 24
    assert len(set(dialog._rows)) == 24
    dialog._page(1)
    old_requests = dict(dialog._requests)
    old_stop = dialog._audit_stop
    assert dialog.previous.isEnabled() and len(old_requests) == 4
    assert stems[24] in service.calls[-4][1].key
    dialog.search.setText("0175")
    dialog._timer.stop()
    dialog._search()
    assert old_stop.is_set() and old_requests.keys() <= set(service.cancelled)
    assert len(dialog._requests) == 1 and stems[175] in service.calls[-1][1].key
    assert not dialog.previous.isEnabled() and not dialog.next.isEnabled()
    for token in old_requests:
        service.result_ready.emit(token, "get_character_catalog_detail", detail(row()))
    assert dialog.grid.count() == 0
    token, request, _ = service.calls[-1]
    selected = row(key=request.key, path=request.key.removeprefix("asset:"))
    service.result_ready.emit(token, "get_character_catalog_detail", detail(selected))
    assert dialog.grid.count() == 1 and dialog.grid.item(0).text() == "Damiane hairstyle 176"
    dialog.reject()
    assert dialog._audit_stop.is_set() and not dialog._style_queue


def test_hair_page_failure_continues_queued_choices_and_preserves_unavailable_reason(owner):
    dialog = picker_module.HairReferencePickerDialog(owner, "hair",
        styles=tuple((i, f"style{i}") for i in range(12)), audit_hair=True)
    QApplication.processEvents()
    service = owner.archive_catalogue_service
    token = service.calls[0][0]
    service.request_failed.emit(token, SimpleNamespace(message="Missing style"))
    assert len(service.calls) == 5 and len(dialog._requests) == 4
    selected = row()
    dialog._details[selected.key] = detail(selected)
    dialog._add(selected)
    dialog._audit_active = selected.key
    dialog._audit_done(dialog._generation, None, "Unsupported PAC layout")
    dialog.grid.setCurrentRow(0)
    dialog._select()
    assert dialog.status.text() == "Unsupported PAC layout" and not dialog.choose.isEnabled()
    dialog.reject()


def test_a_listed_hairstyle_the_game_does_not_ship_is_left_out_without_an_error(owner):
    # Damiane's table names 13 hidden hairstyles with no mesh in her hair folder.
    dialog = picker_module.HairReferencePickerDialog(owner, "hair",
        styles=tuple((i, f"style{i}") for i in range(3)), audit_hair=True)
    QApplication.processEvents()
    service = owner.archive_catalogue_service
    errors = []
    dialog.preparation_failed.connect(errors.append)
    absent = SimpleNamespace(message="Archive backend request failed: Character catalogue result is unavailable. Refresh the finder.")
    service.request_failed.emit(service.calls[0][0], absent)
    assert not errors and len(dialog._requests) == 2
    assert dialog.status.text() == "3 registered hairstyles. Left out on this page (not in the loaded game files): 1."
    # Any other failure is still reported.
    service.request_failed.emit(service.calls[1][0], SimpleNamespace(message="The archive worker stopped."))
    assert errors == ["The archive worker stopped."]
    dialog.reject()


def test_picker_opens_the_page_containing_the_requested_hairstyle(owner):
    styles = tuple((i, f"style{i}") for i in range(180))
    dialog = picker_module.HairReferencePickerDialog(owner, "hair", styles=styles,
        preferred_path="character/model/1_pc/2_phw/head/hair/style175.pac")
    QApplication.processEvents()
    assert dialog._page_start == 168 and dialog.previous.isEnabled() and not dialog.next.isEnabled()
    assert "style168.pac" in owner.archive_catalogue_service.calls[0][1].key
    dialog.reject()


def test_obsolete_hair_audit_stops_before_archive_read(owner, monkeypatch):
    from cdmw.core import archive_extraction
    tasks = []
    owner._run_utility_task_when_idle = lambda **kwargs: tasks.append(kwargs)
    dialog = picker_module.HairReferencePickerDialog(owner, "hair", audit_hair=True)
    QApplication.processEvents()
    selected = row()
    dialog._audit_active = selected.key
    inputs = SimpleNamespace(detail=detail(selected))
    dialog._audit_prepared(dialog._generation, inputs)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Obsolete audit read an archive")
    monkeypatch.setattr(archive_extraction, "read_archive_entry_data", forbidden)
    dialog._search()
    with pytest.raises(RuntimeError, match="cancelled"):
        tasks[0]["task"](lambda _: None)
    tasks[0]["on_error"]("Obsolete error")
    assert "Obsolete" not in dialog.status.text()
    dialog.reject()


def test_create_dialog_loads_scene_only_after_start_and_mode_change_invalidates_base(owner):
    from cdmw.ui.mesh_editor.hair_setup_dialog import HairSetupDialog
    tasks = []
    owner._run_utility_task_when_idle = lambda **kwargs: tasks.append(kwargs)
    dialog = HairSetupDialog(owner, character="Damiane", mode="generated")
    context = SimpleNamespace(character="Damiane", dependencies=SimpleNamespace(entry_for_path=lambda _: object()))
    dialog._context_ready(context)
    from cdmw.domain.hair_registration import HairChoice
    tasks.pop()["on_complete"]([HairChoice(0, "first", "")])
    picker = dialog._picker
    assert picker.isHidden()
    started = []
    picker._choose = lambda: started.append(True)
    picker.base_ready.emit()
    assert not started and dialog.waiting_start.isEnabled()
    dialog.waiting_start.click()
    assert started == [True]
    dialog.mode.setCurrentIndex(dialog.mode.findData("existing"))
    picker.base_ready.emit()
    assert dialog._picker is None and not dialog.waiting_start.isEnabled()
    dialog.reject()


def test_clean_context_keeps_eyes_and_excludes_shader_dependent_facial_layers(owner):
    service = owner.archive_catalogue_service
    resolver = context_module.HairContextPreparation(service)
    resolver.start()
    prefix = "character/model/1_pc/2_phw/"
    models = [SimpleNamespace(entry_id=i, extension=".pac", path=prefix + path)
        for i,path in enumerate(("head/head/cd_phw_00_head_00_0111.pac", "nude/cd_phw_00_nude_00_0001_damian.pac", "head/head_sub/eyeleft.pac",
            "head/head_sub/eyeright.pac", "head/head_sub/eyelash.pac", "head/head_sub/eyebrow.pac",
            "head/head_sub/eyecover.pac", "head/head_sub/tooth.pac"))]
    value = replace(detail(row()), models=tuple(models))
    service.result_ready.emit(service.calls[-1][0], "get_character_catalog_detail", value)
    assert resolver._preparation.started[-1][0].models == tuple(models[:4])


def test_reference_geometry_loader_preserves_authored_transform_without_material_or_editor_work(monkeypatch, tmp_path):
    import threading
    from cdmw.models import ArchiveEntry
    from cdmw.workers import mesh_archive_refit_worker as worker
    from cdmw.services import archive_read_service
    from cdmw.modding import mesh_parser, skeleton_parser
    from cdmw.core import skeleton_resolver, archive_mesh_appearance
    entry = ArchiveEntry("head.pac", tmp_path/"0.pamt", tmp_path/"0.paz", 0, 4, 4, 0, 0)
    skeleton_entry = replace(entry, path="head.pab")
    descriptor = SimpleNamespace(identity="mounted-pabc")
    dependencies = SimpleNamespace(entry_matching=lambda _: entry, entries=(), entries_by_normalized_path={}, entries_by_basename={})
    mesh, skeleton, transform = object(), object(), object()
    calls = []
    monkeypatch.setattr(archive_read_service, "read_archive_entry_data", lambda entry, **_: (b"data", "", ""))
    monkeypatch.setattr(mesh_parser, "parse_mesh", lambda *args: mesh)
    monkeypatch.setattr(skeleton_resolver, "resolve_skeleton_for_model", lambda *args, **kwargs: (skeleton_entry, None))
    monkeypatch.setattr(skeleton_parser, "parse_pab", lambda *args: skeleton)
    def appearance(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(_cdmw_neutral_appearance=transform), ()
    monkeypatch.setattr(archive_mesh_appearance, "apply_archive_mesh_appearance", appearance)
    def forbidden(*args, **kwargs): raise AssertionError("Fitting geometry must not open an editor or decode DDS")
    monkeypatch.setattr(worker, "MeshArchiveSessionLoadWorker", forbidden)
    monkeypatch.setattr(worker, "MeshArchiveMaterialContextWorker", forbidden)
    args = {"_archive_entry":entry, "_archive_dependencies":dependencies, "_hair_authored_descriptors":{"head.pac":descriptor}}
    prepared = worker.prepare_hair_reference_source(args, threading.Event())
    assert prepared["_archive_snapshot"].mesh is mesh
    assert prepared["_archive_neutral_appearance"] is transform
    assert calls[0]["authored_descriptor"] is descriptor and calls[0]["skeleton"] is skeleton
    args["_hair_authored_descriptors"]["head.pac"] = None
    prepared = worker.prepare_hair_reference_source(args, threading.Event())
    assert prepared["_archive_neutral_appearance"] is None and len(calls) == 1


@pytest.mark.parametrize("ending", ["replace", "cancel", "resume", "invalid"])
def test_queued_prepared_hair_scene_has_one_owner_and_releases_obsolete_result(tmp_path, ending, monkeypatch):
    from cdmw.models import ArchiveEntry
    from cdmw.ui.mesh_editor.tab_session_runtime import MeshEditorSessionMixin
    from cdmw.ui.mesh_editor import tab_session_runtime
    monkeypatch.setattr(tab_session_runtime, "_tab", SimpleNamespace(ArchiveEntry=ArchiveEntry))
    disposed, opened, scheduled = [], [], []
    class Queue(MeshEditorSessionMixin):
        _discard_archive_session_result = staticmethod(disposed.append)
        # A queued open resumes from a timer once no previous session is stopping.
        archive_session_load_thread = None
        standalone_file_load_thread = None
        standalone_rust_terminal_close_pending = False
        def __init__(self):
            self.archive_session_open_retry_timer = SimpleNamespace(
                stop=lambda: None, start=lambda delay=0: scheduled.append(delay))
        def _rust_editor_task_active(self): return False
        def open_archive_session(self, entry, **kwargs): opened.append(kwargs["prepared_result"])
    queue = Queue()
    entry = ArchiveEntry("hair.pac", tmp_path / "0.pamt", tmp_path / "0.paz", 0, 4, 4, 0, 0)
    prepared, replacement = object(), object()
    kwargs = dict(resume_manifest_path=None, material_preview_model=None, material_companion_entry=None,
        material_package_path=None, material_package_lease=None, material_context_verified_for_rust=False,
        material_source_identity=None, archive_dependencies=None)
    queue._queue_archive_session_open(entry, prepared_result=prepared, **kwargs)
    assert scheduled == [0]
    if ending == "replace":
        queue._queue_archive_session_open(entry, prepared_result=replacement, **kwargs)
        assert disposed == [prepared]
        queue._resume_queued_archive_session_open()
        assert opened == [replacement]
    elif ending == "cancel":
        queue._discard_queued_archive_session_open()
        queue._discard_queued_archive_session_open()
        assert disposed == [prepared] and not opened
    else:
        if ending == "invalid": queue.archive_session_open_pending["entry"] = None
        queue._resume_queued_archive_session_open()
        assert disposed == ([prepared] if ending == "invalid" else [])
        assert opened == ([] if ending == "invalid" else [prepared])
    assert queue.archive_session_open_pending is None


@pytest.mark.parametrize("failure", ["cancel_after_load", "cancel_after_copy", "copy_failure", "cancel_cached_copy"])
def test_reference_cache_cancellation_releases_unpublished_assets(monkeypatch, failure):
    import threading
    from cdmw.workers import mesh_archive_refit_worker as worker

    stop = threading.Event()
    released = []
    lease = SimpleNamespace(lease=SimpleNamespace(release=lambda: released.append(True)))
    def prepare(args, _stop):
        if failure == "cancel_after_load": stop.set()
        return {**args, "_archive_snapshot": SimpleNamespace(original_data=b"owned", mesh=SimpleNamespace(submeshes=[])),
                "_archive_preview_lease": lease, "_archive_neutral_appearance": None,
                "_archive_appearance_warning": "", "_archive_material_reason": ""}
    monkeypatch.setattr(worker, "_prepare_hair_geometry_source", prepare)
    monkeypatch.setattr(worker, "_hair_references", worker.OrderedDict())
    args = {"_archive_entry": SimpleNamespace(identity="head"), "_hair_context_identity": ("session", "generation")}
    if failure == "cancel_cached_copy":
        worker.prepare_hair_reference_source(args, stop)
    original = worker.copy.deepcopy
    def interrupted(value, *args, **kwargs):
        if failure == "copy_failure": raise ValueError("Copy failed")
        if failure in {"cancel_after_copy", "cancel_cached_copy"}: stop.set()
        return original(value, *args, **kwargs)
    monkeypatch.setattr(worker.copy, "deepcopy", interrupted)
    with pytest.raises((RuntimeError, ValueError)):
        worker.prepare_hair_reference_source(args, stop)
    assert released == ([] if failure == "cancel_cached_copy" else [True])
    assert len(worker._hair_references) == (1 if failure == "cancel_cached_copy" else 0)


def _setup_with_remembered_character(owner, monkeypatch, data, mode="existing"):
    from cdmw.core import archive_extraction
    from cdmw.ui.mesh_editor.hair_setup_dialog import HairSetupDialog
    from tests.test_hair_catalogue_icons import IconService
    service = IconService()
    service.current_session = owner.archive_catalogue_service.current_session
    owner.archive_catalogue_service = service
    tasks = []
    owner._run_utility_task_when_idle = lambda **kwargs: tasks.append(kwargs)
    monkeypatch.setattr(archive_extraction, "read_archive_entry_data", lambda entry: (data, ""))
    dialog = HairSetupDialog(owner, mode=mode)
    context = SimpleNamespace(character="Damiane", session_id="session-a", arguments=lambda: {"character": "Damiane"},
        dependencies=SimpleNamespace(entry_for_path=lambda _: SimpleNamespace(orig_size=len(data))))
    dialog._resolver._cache = context  # the character this dialog already resolved once
    dialog.character.setCurrentIndex(dialog.character.findData("Damiane"))
    return dialog, tasks


def test_setup_lists_the_game_table_with_hidden_iconless_and_mixed_case_hairstyles(owner, monkeypatch):
    from tests.test_hair_registration import OTHER, OTHER_ICON, game_table, hidden, shown
    data = game_table(shown(0), hidden(1, "phw_00_hair_00_0001"), hidden(2, "PHW_00_Hair_00_0521"), hidden(3, OTHER))
    dialog, tasks = _setup_with_remembered_character(owner, monkeypatch, data)
    loading = tasks.pop()
    loading["on_complete"](loading["task"](lambda _: None))
    picker = dialog._picker
    assert picker is not None and "Choose an existing hairstyle" in dialog.status.text()
    assert picker._styles == ((0, OTHER), (1, "phw_00_hair_00_0001"), (2, "phw_00_hair_00_0521"))
    assert picker._icon_paths == {OTHER: OTHER_ICON}
    # A hairstyle the barber hides says so; the copy Build Mod makes of it is offered.
    service = owner.archive_catalogue_service
    QApplication.processEvents()
    for token, request, _ in [call for call in service.calls if call[0].startswith("detail")]:
        chosen = row(len(picker._rows) + 1, key=request.key, path=request.key.removeprefix("asset:"))
        service.result_ready.emit(token, "get_character_catalog_detail", detail(chosen))
    assert [picker.grid.item(i).text() for i in range(picker.grid.count())] == [
        "Damiane hairstyle 1", "Damiane hairstyle 2 (not offered by the barber)",
        "Damiane hairstyle 3 (not offered by the barber)"]
    dialog.reject()


def test_setup_names_an_unreadable_barber_list_and_retry_asks_the_catalogue_again(owner, monkeypatch):
    from tests.test_hair_registration import game_table, shown
    dialog, tasks = _setup_with_remembered_character(owner, monkeypatch, game_table(shown(0), shown(5)))
    service = owner.archive_catalogue_service
    loading = tasks.pop()
    loading["on_complete"](loading["task"](lambda _: None))
    first = dialog.status.text()
    assert dialog._picker is None and dialog.retry.isEnabled()
    assert "Damiane's barber list (character/descriptors/customizationmeta/meshparam_example_damian.xml)" in first
    assert "Hairstyle 2 in the barber list is out of order" in first
    assert "another character" in first and "to try again" not in first
    # Retry used to be handed the remembered character and re-read the same bytes at once.
    asked = len(service.calls)
    dialog.retry.click()
    assert len(service.calls) == asked + 1 and "again" in dialog.status.text()
    assert dialog._resolver._cache is None
    dialog._resolver._cache = SimpleNamespace(character="Damiane", session_id="session-a",
        dependencies=SimpleNamespace(entry_for_path=lambda _: SimpleNamespace(orig_size=100)))
    dialog._context_ready(dialog._resolver._cache)
    loading = tasks.pop()
    loading["on_complete"](loading["task"](lambda _: None))
    assert dialog.status.text() == first + " Retrying gave the same result."
    # A failure that can pass on its own still offers Retry by name.
    dialog._resolver.failed.emit("The archive worker stopped.")
    assert dialog.status.text() == "The archive worker stopped. Use Retry loading choices to try again."
    dialog.reject()


def test_a_hairstyle_opened_without_setup_is_fitted_to_its_own_character():
    from cdmw.ui.mesh_editor.hair_flow import hair_character_for_target
    damiane = SimpleNamespace(path="character/model/1_pc/2_phw/head/hair/phw_00_hair_00_0008_01_player.pac")
    shared = SimpleNamespace(path="character/model/1_pc/1_phm/head/hair/phm_00_hair_00_0022_player.pac")
    # Kliff was the last setup; Character Finder then opens one of Damiane's hairstyles.
    assert hair_character_for_target(SimpleNamespace(_pending_hair_character="Kliff"), damiane) == "Damiane"
    assert hair_character_for_target(SimpleNamespace(_pending_hair_character="Damiane"), shared) == "Kliff"
    # Kliff and Oongka share a hair folder: the remembered one of the two is kept.
    assert hair_character_for_target(SimpleNamespace(_pending_hair_character="Oongka"), shared) == "Oongka"
    assert hair_character_for_target(SimpleNamespace(), damiane) == "Damiane"


def test_setup_says_when_no_listed_hairstyle_can_be_opened(owner, monkeypatch):
    from tests.test_hair_registration import game_table, shown
    dialog, tasks = _setup_with_remembered_character(owner, monkeypatch, game_table(shown(0, "not a file")))
    loading = tasks.pop()
    loading["on_complete"](loading["task"](lambda _: None))
    assert dialog._picker is None
    assert dialog.status.text() == ("None of Damiane's 1 barber hairstyles can be opened in Hair Tools. "
                                    "Choose another character.")
    dialog.reject()


def test_opening_setup_decodes_the_open_hairstyle_once(owner, monkeypatch):
    # .payload decodes the whole hairstyle, bindings included, and this runs on the UI thread.
    from cdmw.ui.mesh_editor import hair_flow, hair_setup_dialog
    reads, opened = [], []

    class State:
        @property
        def payload(self):
            reads.append(1)
            return {"template": {"character": "Kliff"}, "converted": False, "groups": [{"mode": "generated"}]}

    class Setup:
        _closed = False

        def __init__(self, _owner, **options):
            opened.append(options)
            self.finished = SimpleNamespace(connect=lambda _slot: None)

        def open(self):
            pass

    monkeypatch.setattr(hair_setup_dialog, "HairSetupDialog", Setup)
    session = SimpleNamespace(hair_state=State())
    tab = QWidget(owner)
    tab.standalone_rust_authoring_session = SimpleNamespace(closed=False, shadow_session_id="shadow",
        shadow_service=SimpleNamespace(_session=lambda _id: session))
    target = SimpleNamespace(identity="hair", path="character/model/1_pc/1_phm/head/hair/phm_00_hair_00_0022_player.pac")
    tab._current_target_entry = lambda: target
    hair_flow.start_hair_workflow(tab)
    assert len(reads) == 1
    assert opened[0]["character"] == "Kliff" and opened[0]["reuse_target"] == ("Kliff", "hair")
    assert opened[0]["target_path"] == target.path
    assert opened[0]["mode"] == "generated"


@pytest.mark.parametrize("options, mode", [
    ({}, "existing"), ({"mode": "generated"}, "generated"),
    ({"mode": "existing"}, "existing"),
])
def test_hair_entry_preserves_authored_cards_unless_creating(owner, monkeypatch, options, mode):
    from cdmw.ui.mesh_editor import hair_flow, hair_setup_dialog

    choices = []

    def setup(_owner, **kwargs):
        choices.append(kwargs["mode"])
        return SimpleNamespace(finished=SimpleNamespace(connect=lambda _slot: None), open=lambda: None)

    monkeypatch.setattr(hair_setup_dialog, "HairSetupDialog", setup)
    hair_flow.start_hair_workflow(owner, **options)
    assert choices == [mode]


def test_a_character_left_by_an_unstarted_setup_is_not_used_for_another_hairstyle(owner):
    from cdmw.ui.mesh_editor import hair_flow
    started, resumed = [], []
    signal = SimpleNamespace(connect=lambda _slot: None, disconnect=lambda: None)
    session = SimpleNamespace(shadow_session_id="shadow",
        shadow_service=SimpleNamespace(_session=lambda _id: SimpleNamespace(hair_state=None)))
    target = SimpleNamespace(identity="hair", path="character/model/1_pc/2_phw/head/hair/phw_00_hair_00_0008_01_player.pac")
    tab = QWidget(owner)
    tab._current_target_entry = lambda: target
    tab.archive_session_dependencies = object()
    tab.standalone_rust_authoring_session, tab.standalone_rust_closing = session, False
    tab.standalone_rust_protocol_queue = []
    tab._start_next_rust_protocol_worker = lambda: resumed.append(tab.standalone_rust_protocol_queue[0])
    tab._hair_context_preparation = SimpleNamespace(cancel=lambda: None, ready=signal, failed=signal,
                                                    start=started.append)
    # Kliff's setup was confirmed but its scene never opened; Damiane's hairstyle opens next.
    tab._pending_hair_character = "Kliff"
    tab._pending_hair_context = SimpleNamespace(character="Kliff", arguments=lambda: {"character": "Kliff"})
    hair_flow.begin_hair_context(tab, session, {"command": "hair_begin", "arguments": {}})
    assert started == ["Damiane"] and not resumed and tab._pending_hair_context is None
    # The context of the setup that did open this hairstyle is used as it is.
    tab._pending_hair_context = SimpleNamespace(character="Damiane", arguments=lambda: {"character": "Damiane"})
    hair_flow.begin_hair_context(tab, session, {"command": "hair_begin", "arguments": {}})
    assert started == ["Damiane"] and resumed[0]["arguments"]["character"] == "Damiane"


def test_edit_hair_setup_hides_redundant_retry_row_until_failure_and_picker_fills_grid(owner, monkeypatch):
    from tests.test_hair_registration import game_table, shown

    dialog, tasks = _setup_with_remembered_character(owner, monkeypatch, game_table(shown(0)), mode="existing")
    loading = tasks.pop()
    loading["on_complete"](loading["task"](lambda _: None))
    picker = dialog._picker
    assert picker is not None
    assert dialog.retry.isHidden() and dialog._buttons_row.isHidden()
    dialog.show()
    QApplication.processEvents()
    QApplication.processEvents()
    tile_w, _tile_h, _icon_side = picker._tile_metrics
    viewport_w = picker.grid.viewport().width()
    usable = max(240, viewport_w - (0 if picker.grid.verticalScrollBar().isVisible() else 16) - 6)
    columns = max(1, usable // tile_w)
    assert columns >= 3 and (usable - columns * tile_w) < tile_w
    assert picker.splitter.count() == 2

    picker.preparation_failed.emit("Style check stalled.")
    assert not dialog.retry.isHidden() and not dialog._buttons_row.isHidden()
    dialog.reject()


def test_create_hair_setup_options_expand_picker_and_respect_scalp_cap_reuse(owner, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from cdmw.ui.mesh_editor import hair_setup_dialog
    from tests.test_hair_registration import game_table, shown

    monkeypatch.setattr(hair_setup_dialog, "QDialog", QDialog)
    dialog, tasks = _setup_with_remembered_character(owner, monkeypatch, game_table(shown(0)), mode="generated")
    dialog._reuse_target = ("Damiane", "hair")
    dialog._reuse_scalp_cap = True
    assert not dialog.choose_donor_material.isChecked()
    assert dialog.keep_scalp_cap.isChecked()
    loading = tasks.pop()
    loading["on_complete"](loading["task"](lambda _: None))
    assert dialog._picker is not None and dialog._picker.isHidden()
    assert dialog.size().width() < 800 and dialog.size().height() == 220

    # Toggling Keep donor scalp cap away from the active session bypasses fast-reuse.
    prepared_calls = []
    monkeypatch.setattr(
        "cdmw.workers.mesh_archive_refit_worker.prepare_hair_editor_session",
        lambda entry, deps, arguments, draft_root, stop: prepared_calls.append(arguments) or SimpleNamespace(
            service=SimpleNamespace(close_edit_session=lambda *_a, **_k: None),
            view=SimpleNamespace(session_id="s1"),
        ),
    )
    dialog.keep_scalp_cap.setChecked(False)
    dialog._picker.selected_entry = SimpleNamespace(identity="hair")
    dialog._picker.selected_dependencies = ()
    dialog._selected(dialog._picker, QDialog.Accepted)
    assert len(tasks) == 1
    prep = tasks.pop()
    prep["task"](lambda _: None)
    assert prepared_calls and prepared_calls[0]["keep_scalp_cap"] is False

    # Reopening in Create mode with Choose donor material expands the embedded gallery.
    dialog2, tasks2 = _setup_with_remembered_character(owner, monkeypatch, game_table(shown(0)), mode="generated")
    loading2 = tasks2.pop()
    loading2["on_complete"](loading2["task"](lambda _: None))
    dialog2.choose_donor_material.setChecked(True)
    loading_custom = tasks2.pop()
    loading_custom["on_complete"](loading_custom["task"](lambda _: None))
    assert dialog2._picker is not None and not dialog2._picker.isHidden()
    assert dialog2.size().width() == 1060 and dialog2.size().height() == 800
    assert "donor hairstyle material" in dialog2.status.text()

    dialog2.mode.setCurrentIndex(dialog2.mode.findData("existing"))
    assert dialog2.choose_donor_material.isHidden() and dialog2.keep_scalp_cap.isHidden()
    dialog.reject()
    dialog2.reject()
