from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from cdmw.core.archive_format import VfsPathResolver, parse_archive_pamt
from cdmw.domain.cancellation import RunCancelled
from cdmw.services.new_item_provenance import SourceTracker
from cdmw.workers.new_item_lookup import NewItemPreloadGate
from tests.test_new_item_service import build_package


@pytest.mark.parametrize("finish", ["resume", "promote", "cancel"])
def test_index_preload_pauses_mid_parse_and_keeps_its_progress(tmp_path, monkeypatch, finish):
    pamt = build_package(tmp_path, {f"texture/item_{index:05}.dds": b"x" for index in range(6000)})
    expected = parse_archive_pamt(pamt)
    gate, stop = NewItemPreloadGate(), threading.Event()
    paused, finished = threading.Event(), threading.Event()
    resolved, result, failures = [], [], []
    original = VfsPathResolver.get_full_path

    def resolve(self, offset):
        value = original(self, offset)
        resolved.append(value)
        if len(resolved) == 1200:
            gate.pause()
            paused.set()
        return value

    monkeypatch.setattr(VfsPathResolver, "get_full_path", resolve)

    def run():
        try:
            result.extend(SourceTracker(None).parse_index(pamt, stop_event=gate.bind(stop)))
        except Exception as exc:
            failures.append(exc)
        finally:
            finished.set()

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert paused.wait(5)
        assert not finished.wait(0.08)
        # There is a checkpoint inside the large index, not just between files.
        assert 1200 <= len(resolved) < 2300
        if finish == "cancel":
            stop.set()
        else:
            getattr(gate, finish)()
        assert finished.wait(5)
        if finish == "cancel":
            assert len(failures) == 1 and isinstance(failures[0], RunCancelled)
            assert not result
        else:
            assert not failures
            assert result == expected
            assert len(resolved) < 6100  # Resumed work did not start the parse again.
    finally:
        stop.set()
        gate.resume()
        thread.join(5)
        assert not thread.is_alive()


@pytest.mark.parametrize("finish", ["promote", "cancel"])
def test_controller_preload_keeps_qt_responsive_and_retires_its_worker(tmp_path, finish):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from cdmw.services.new_item_service import NewItemService
    from cdmw.ui.new_item.controller import NewItemStudioController
    from tests.test_new_item_service import synthetic_files

    app = QApplication.instance() or QApplication([])
    entries = parse_archive_pamt(build_package(tmp_path, synthetic_files()))
    controller = NewItemStudioController(service=NewItemService())
    gate = NewItemPreloadGate()
    gate.pause()
    ticks = []

    def pump_until(predicate, timeout=5):
        deadline = time.perf_counter() + timeout
        while not predicate() and time.perf_counter() < deadline:
            app.processEvents()
            time.sleep(0.001)
        assert predicate()

    try:
        assert controller.start_snapshot(entries, preload_gate=gate)
        QTimer.singleShot(0, lambda: ticks.append(True))
        pump_until(lambda: bool(ticks))
        assert controller.busy and controller.snapshot is None
        if finish == "cancel":
            controller.request_shutdown()
        else:
            gate.promote()
        pump_until(lambda: not controller.busy)
        if finish == "cancel":
            assert controller.snapshot is None
        else:
            assert controller.snapshot is not None and controller.snapshot.rows
            assert controller.snapshot.provenance.capture().indexes
        pump_until(lambda: controller._thread is None)
    finally:
        controller.request_shutdown()
        pump_until(lambda: controller._thread is None)


@pytest.mark.parametrize("tool,promoted", [("mod_management", False), ("new_item_studio", True)])
def test_only_the_new_item_consumer_promotes_its_preload(tmp_path, monkeypatch, tool, promoted):
    from PySide6.QtCore import Signal
    from PySide6.QtWidgets import QApplication, QLineEdit, QWidget
    from cdmw.ui.shell.tool_tabs import ShellToolTabsMixin

    app = QApplication.instance() or QApplication([])
    gate = NewItemPreloadGate().bind(threading.Event())
    gate.pause()
    promotions = []
    controller = SimpleNamespace(persist_issued_identities=lambda: None,
                                 promote_snapshot=lambda: promotions.append(True))

    class Tab(QWidget):
        status_message_requested = Signal(str, bool)
        open_archive_entry_requested = Signal(str)

        def __init__(self, **kwargs):
            super().__init__()
            self.controller = controller
            self.workflow = kwargs.get("workflow")

    monkeypatch.setattr("cdmw.ui.tools.rust_mod_management.RustModManagementTab", Tab)
    monkeypatch.setattr("cdmw.ui.new_item.rust_ui_tab.RustNewItemStudioTab", Tab)
    monkeypatch.setattr("cdmw.ui.new_item.tab.NewItemStudioTab", Tab)
    shell = SimpleNamespace(
        _new_item_preload_gate=gate, _shared_new_item_controller=lambda: controller,
        set_status_message=lambda *a, **kw: None,
        _current_archive_performance_settings=lambda: SimpleNamespace(native_preview_cache_mode="balanced"),
        textures=SimpleNamespace(_show_archive_browser_from_texture_editor=lambda *a: None),
        archive=SimpleNamespace(archive_cache_root=tmp_path, archive_package_root_edit=QLineEdit(),
                                _current_model_preview_render_settings=lambda: None),
    )
    shell.shell = shell
    tab = getattr(ShellToolTabsMixin, f"_create_{tool}_tab")(shell)
    assert tab.objectName() == tool
    assert gate.process_state() == ("foreground" if promoted else "pause")
    assert promotions == ([True] if promoted else [])
    if tab.workflow is not None:
        tab.workflow.deleteLater()
    tab.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("target", [
    "cdmw.services.new_item_snapshot.parse_iteminfo_row",
    "cdmw.core.storeinfo_table.parse_store_row",
    "cdmw.core.multichangeinfo_table.parse_multichange_row",
])
def test_snapshot_preload_pauses_between_rows_of_a_table(tmp_path, monkeypatch, target):
    """A paused preload (a Browse load or a click holds it) stops at the next
    row, not after the table: on the game's tables a table is seconds of Python
    that keeps the window thread waiting for the interpreter lock."""

    from cdmw.services.new_item_service import NewItemService
    from tests.test_new_item_service import synthetic_files

    entries = parse_archive_pamt(build_package(tmp_path, synthetic_files()))
    module_name, _, name = target.rpartition(".")
    module = __import__(module_name, fromlist=[name])
    original = getattr(module, name)
    gate, stop = NewItemPreloadGate(), threading.Event()
    calls, paused, finished, result, failures = [], threading.Event(), threading.Event(), [], []

    def counted(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            gate.pause()
            paused.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(target, counted)

    def run():
        try:
            result.append(NewItemService().build_snapshot(entries, stop_event=gate.bind(stop)))
        except Exception as exc:
            failures.append(exc)
        finally:
            finished.set()

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert paused.wait(10)
        assert not finished.wait(0.2)
        assert len(calls) == 1
        gate.resume()
        assert finished.wait(10)
        assert not failures
        assert len(calls) > 1 and result[0].rows
    finally:
        stop.set()
        gate.resume()
        thread.join(10)
        assert not thread.is_alive()


def _opened_while_the_preload_is_paused(source, hold, foreground):
    """Pause the preload where ``hold`` says it holds a lock; ``foreground`` needs that lock next."""

    gate, stop = NewItemPreloadGate(), threading.Event()
    paused, failures, results = threading.Event(), [], []

    def run(work, *arguments):
        try:
            results.append(work(*arguments))
        except Exception as exc:  # noqa: BLE001 - shown by the assertion below
            failures.append(exc)

    preload = threading.Thread(target=run, args=(hold, gate, stop, paused), daemon=True)
    preload.start()
    try:
        assert paused.wait(5)
        needed = threading.Thread(target=run, args=(foreground,), daemon=True)
        needed.start()
        needed.join(5)
        assert not needed.is_alive(), "the foreground work waits for a lock that the paused preload keeps"
        assert not failures and results
    finally:
        stop.set()
        gate.resume()
        preload.join(5)
    assert not preload.is_alive()


def test_a_paused_preload_does_not_keep_the_catalogue_from_other_features(tmp_path, monkeypatch):
    from cdmw.core import archive_resident_index as resident
    from tests.archive_resident_index_fixtures import write_resident_index

    entries = parse_archive_pamt(build_package(tmp_path, {f"texture/item_{index}.dds": b"x" for index in range(40)}))
    source = write_resident_index(tmp_path, entries, tmp_path / "paused")
    validate = resident.ResidentArchiveIndex.validate_sources

    def hold(gate, stop, paused):
        def pause_first(self, stop_event=None):
            # The Mesh Editor starts an export just after the preload took the lock.
            if threading.current_thread() is worker:
                gate.pause()
                paused.set()
            return validate(self, stop_event)

        worker = threading.current_thread()
        monkeypatch.setattr(resident.ResidentArchiveIndex, "validate_sources", pause_first)
        return source.open(gate.bind(stop))

    monkeypatch.setattr(resident, "_CACHE", type(resident._CACHE)())
    _opened_while_the_preload_is_paused(source, hold, lambda: len(source.open()))


def test_a_paused_preload_does_not_keep_the_file_kinds_from_other_features(tmp_path, monkeypatch):
    from cdmw.core import archive_resident_index as resident
    from tests.archive_resident_index_fixtures import write_resident_index

    entries = parse_archive_pamt(build_package(tmp_path, {f"texture/item_{index}.dds": b"x" for index in range(40)}))
    source = write_resident_index(tmp_path, entries, tmp_path / "kinds")
    monkeypatch.setattr(resident, "_CACHE", type(resident._CACHE)())
    catalogue = source.open()
    extension_ids = resident.ResidentArchiveIndex._extension_ids

    def hold(gate, stop, paused):
        def pause_first(self, stop_event=None):
            if threading.current_thread() is worker:
                gate.pause()
                paused.set()
            return extension_ids(self, stop_event)

        worker = threading.current_thread()
        monkeypatch.setattr(resident.ResidentArchiveIndex, "_extension_ids", pause_first)
        return len(catalogue._extension_rows(".dds", gate.bind(stop)))

    _opened_while_the_preload_is_paused(source, hold, lambda: len(list(catalogue.matching((".dds",)))))


def test_a_paused_preload_finishes_the_preview_job_that_other_previews_wait_for(tmp_path, monkeypatch):
    from cdmw.services import preview_rendering_service
    from cdmw.workers.new_item_preview_warmup import NewItemPreviewWarmup

    entry = parse_archive_pamt(build_package(tmp_path, {"character/model/1_pc/a.pac": b"x"}))[0]
    entry.comp_size = 40_000
    gate = NewItemPreloadGate().bind(threading.Event())
    checked = threading.Event()

    def job(_entry, *, stop_event, **_options):
        gate.pause()  # the job runs and holds the helper; the Mesh Editor pauses the preload
        assert not stop_event.is_set()
        checked.set()
        return SimpleNamespace(status="ready")

    monkeypatch.setattr(preview_rendering_service, "run_native_preview_core_preview_job", job)
    warmup = NewItemPreviewWarmup(tmp_path, None, gate)
    warmup.offer((entry,))
    try:
        assert checked.wait(5)
    finally:
        gate.resume()
        warmup.finish()
