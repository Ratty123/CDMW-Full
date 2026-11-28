from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import replace as _dc_replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PySide6.QtCore import QCoreApplication, QObject, QSettings, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QPushButton, QStackedWidget, QWidget


def _ensure_qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_archive_mesh_catalog_status_and_hub_poll_avoid_ui_block(monkeypatch, tmp_path: Path) -> None:
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.ui.mesh_editor import blender_bridge_flow as flow

    open_calls = 0
    lock_held_during_open = False
    bodies: ArchiveBodies

    class _FakeIndex:
        entry_count = 42

    class _FakeSource:
        entry_count = 42

        def open(self):
            nonlocal open_calls, lock_held_during_open
            open_calls += 1
            lock_held_during_open = bodies._lock.locked()
            return _FakeIndex()

    bodies = ArchiveBodies(source=_FakeSource())
    catalog = ArchiveMeshCatalog(bodies)

    assert bodies.status_summary() == (True, 42)
    assert catalog.status() == {"archives_loaded": True, "archive_entries": 42}
    assert open_calls == 0

    opened = bodies.index()
    assert isinstance(opened, _FakeIndex)
    assert open_calls == 1
    assert lock_held_during_open is False

    hub = BlenderBridgeHub(tmp_path / "hub", catalog=catalog)
    advertised: list[str] = []
    sent_statuses: list[str] = []
    monkeypatch.setattr(hub, "_advertise", lambda: advertised.append("adv"))
    monkeypatch.setattr(hub, "_send_hub_status", lambda: sent_statuses.append("status"))

    hub.mark_archives_changed()
    assert hub._archives_dirty is True
    assert advertised == []
    assert sent_statuses == []

    hub.poll()
    assert hub._archives_dirty is False
    assert advertised == ["adv"]
    assert sent_statuses == []

    hub.link.status = _dc_replace(hub.link.status, state="connected")
    hub.mark_archives_changed()
    hub.poll()
    assert hub._archives_dirty is False
    assert advertised == ["adv", "adv"]
    assert sent_statuses == ["status"]

    calls: list[str] = []
    fake_hub = SimpleNamespace(
        mark_archives_changed=lambda: calls.append("mark"),
        notify_archives_changed=lambda: calls.append("notify"),
        game_root="",
    )
    fake_bodies = SimpleNamespace(
        source="old",
        set_source=lambda s: (setattr(fake_bodies, "source", s), calls.append("bodies_set_source")),
    )
    fake_state = SimpleNamespace(
        hub=fake_hub,
        bodies=fake_bodies,
        thread=SimpleNamespace(isRunning=lambda: True),
        window=None,
    )
    monkeypatch.setattr(flow, "_HUB", fake_state)
    monkeypatch.setattr(flow, "_archive_source_from_window", lambda _w: "new")
    flow.refresh_hub_archive_source(SimpleNamespace(archive=None))
    assert calls == ["bodies_set_source", "mark"]

    calls.clear()
    fake_state.thread = SimpleNamespace(isRunning=lambda: False)
    monkeypatch.setattr(flow, "_archive_source_from_window", lambda _w: "new2")
    flow.refresh_hub_archive_source(SimpleNamespace(archive=None))
    assert calls == ["bodies_set_source", "notify"]


def test_ai_connections_controller_defers_typed_tools_when_disabled(monkeypatch, tmp_path: Path) -> None:
    import cdmw.mcp.catalogue as mcp_catalogue_mod
    from cdmw.ui.ai_connections import controller as ai_ctrl

    app = _ensure_qapp()
    calls = 0

    def _boom():
        nonlocal calls
        calls += 1
        raise AssertionError("typed_tools() should not run while AI connections are disabled")

    monkeypatch.setattr(mcp_catalogue_mod, "typed_tools", _boom)

    settings = QSettings(str(tmp_path / "ai.ini"), QSettings.Format.IniFormat)
    settings.setValue("ai_connections/enabled", False)

    window = QWidget()
    controller = ai_ctrl.AiConnectionsController(settings, window=window)
    controller.apply()
    assert calls == 0
    assert controller._server is None

    setattr(QCoreApplication.instance(), ai_ctrl._ATTRIBUTE, controller)
    ai_ctrl.remove_ai_connections()
    app.processEvents()
    assert calls == 0

    monkeypatch.setattr(mcp_catalogue_mod, "typed_tools", lambda: ())
    controller2 = ai_ctrl.AiConnectionsController(settings, window=window)
    assert controller2.server is not None
    assert controller2.table is not None
    setattr(QCoreApplication.instance(), ai_ctrl._ATTRIBUTE, controller2)
    ai_ctrl.remove_ai_connections()
    app.processEvents()


def test_corpus_package_signature_ignores_unmounted_fastload_folders(tmp_path: Path) -> None:
    from cdmw.core.papgt_format import PAPGT_DEFAULT_FLAGS, PapgtDirectory, serialize_papgt
    from tools.placement_studio import corpus

    (tmp_path / "meta").mkdir()
    (tmp_path / "0000").mkdir()
    pamt_0000 = tmp_path / "0000" / "0.pamt"
    paz_0000 = tmp_path / "0000" / "0.paz"
    pamt_0000.write_bytes(b"pamt0")
    paz_0000.write_bytes(b"paz0")
    (tmp_path / "meta" / "0.papgt").write_bytes(
        serialize_papgt([PapgtDirectory(name="0000", flags=PAPGT_DEFAULT_FLAGS, pamt_checksum=0)])
    )

    unmounted = tmp_path / "bin64" / "CrimsonFastLoad" / "0041"
    unmounted.mkdir(parents=True)
    (unmounted / "0.pamt").write_bytes(b"unmounted-v1")
    (unmounted / "0.paz").write_bytes(b"unmounted-paz-v1")

    sig_before = corpus.package_signature(tmp_path)
    (unmounted / "0.pamt").write_bytes(b"unmounted-v2-changed-size")
    sig_after_unmounted = corpus.package_signature(tmp_path)
    assert sig_after_unmounted == sig_before

    pamt_0000.write_bytes(b"pamt0-updated")
    sig_after_mounted = corpus.package_signature(tmp_path)
    assert sig_after_mounted != sig_before

    (tmp_path / "meta" / "0.papgt").unlink()
    fallback_sig = corpus.package_signature(tmp_path)
    assert any("0041" in item[0] and item[0].endswith("0.pamt") for item in fallback_sig)


def test_placement_studio_tab_waits_for_archive_and_defers_hidden_install(monkeypatch, tmp_path: Path) -> None:
    from tools.placement_studio import tab as tab_mod

    app = _ensure_qapp()

    class _FakeController(QObject):
        queryPublished = Signal()
        requestFailed = Signal()

    controller = _FakeController()
    prepare_calls: list[Path] = []
    installed_baselines: list[object] = []

    def _fake_prepare(root, cancelled, progress, **kwargs):
        prepare_calls.append(Path(root))
        return object()

    monkeypatch.setattr(tab_mod, "_prepare_startup", _fake_prepare)
    monkeypatch.setattr(tab_mod.PlacementStudioTab, "_install", lambda self, baseline: installed_baselines.append(baseline))

    host = QMainWindow()
    stack = QStackedWidget()
    host.setCentralWidget(stack)
    other_page = QWidget()
    settings = QSettings(str(tmp_path / "studio.ini"), QSettings.Format.IniFormat)
    settings.setValue("archive_package_root", str(tmp_path))

    archive_obj = SimpleNamespace(
        archive_remote_bridge=SimpleNamespace(controller=controller),
        archive_remote_query_pending=True,
        archive_catalogue_service=None,
        archive_entries=None,
    )
    fake_window = SimpleNamespace(
        archive=archive_obj,
        worker_thread=None,
        shell=None,
        _startup_archive_autoload_dispatched=True,
    )
    studio_tab = tab_mod.PlacementStudioTab(parent=stack, settings=settings, window=fake_window)
    loading_events: list[bool] = []
    studio_tab.loading_changed.connect(loading_events.append)

    stack.addWidget(studio_tab)
    stack.addWidget(other_page)
    stack.setCurrentWidget(other_page)
    host.show()
    app.processEvents()

    studio_tab._start()
    assert studio_tab.is_loading() is True
    assert studio_tab._waiting_for_archive is True
    assert loading_events[-1] is True
    assert prepare_calls == []

    archive_obj.archive_remote_query_pending = False
    controller.queryPublished.emit()
    for _ in range(100):
        app.processEvents()
        if studio_tab._pending_baseline is not None or installed_baselines:
            break
        time.sleep(0.01)

    assert len(prepare_calls) == 1
    assert installed_baselines == []
    assert studio_tab._pending_baseline is not None
    assert studio_tab.is_loading() is False
    assert loading_events[-1] is False

    stack.setCurrentWidget(studio_tab)
    app.processEvents()
    assert len(installed_baselines) == 1
    assert studio_tab._pending_baseline is None

    assert "tools.placement_studio.mocap_import_dialog" not in sys.modules
    studio_tab.iter_shutdown_workers()
    assert "tools.placement_studio.mocap_import_dialog" not in sys.modules

    studio_tab.request_shutdown()
    host.close()


def test_placement_studio_tab_waits_for_predispatch_autoload_and_falls_back_on_fail(monkeypatch, tmp_path: Path) -> None:
    from tools.placement_studio import tab as tab_mod

    app = _ensure_qapp()

    class _FakeController(QObject):
        queryPublished = Signal()
        requestFailed = Signal()

    controller = _FakeController()
    prepare_calls: list[Path] = []
    installed_baselines: list[object] = []

    monkeypatch.setattr(tab_mod, "_prepare_startup", lambda root, c, p, **kw: prepare_calls.append(Path(root)) or object())
    monkeypatch.setattr(tab_mod.PlacementStudioTab, "_install", lambda self, baseline: installed_baselines.append(baseline))

    settings = QSettings(str(tmp_path / "studio_fail.ini"), QSettings.Format.IniFormat)
    settings.setValue("archive_package_root", str(tmp_path))
    archive_obj = SimpleNamespace(
        archive_remote_bridge=None,
        archive_remote_query_pending=False,
        archive_catalogue_service=None,
        archive_entries=None,
    )
    fake_window = SimpleNamespace(
        archive=archive_obj,
        worker_thread=None,
        shell=None,
        _startup_archive_autoload_dispatched=False,
        _startup_archive_autoload_expected=lambda: True,
    )
    studio_tab = tab_mod.PlacementStudioTab(settings=settings, window=fake_window)
    studio_tab._start()
    assert studio_tab._waiting_for_archive is True
    assert studio_tab._archive_wait_connections == []

    # Simulate autoload dispatching and creating the remote bridge after wait started.
    archive_obj.archive_remote_bridge = SimpleNamespace(controller=controller)
    archive_obj.archive_remote_query_pending = True
    fake_window._startup_archive_autoload_dispatched = True
    studio_tab._poll_archive_wait()
    assert len(studio_tab._archive_wait_connections) == 2

    archive_obj.archive_remote_query_pending = False
    controller.requestFailed.emit()
    for _ in range(100):
        app.processEvents()
        if installed_baselines:
            break
        time.sleep(0.01)

    assert len(prepare_calls) == 1
    assert len(installed_baselines) == 1
    studio_tab.request_shutdown()


def test_numpy_skinned_faces_viewport_and_window_deferral() -> None:
    from tools.placement_studio import loading, meshes as meshes_mod
    from tools.placement_studio.viewport import SkeletonViewport, _same_geometry
    from tools.placement_studio.window import PosedMesh
    from tools.placement_studio.window_loading import StudioLoadingMixin

    app = _ensure_qapp()
    mesh_a = SimpleNamespace(faces=np.array([[0, 1, 2]], dtype=np.int32), vertex_count=3)
    mesh_b = SimpleNamespace(faces=np.array([[0, 1, 2]], dtype=np.int32), vertex_count=3)

    faces, groups = loading.build_skinned_faces((mesh_a, mesh_b), 1)
    assert isinstance(faces, np.ndarray)
    assert faces.dtype == np.int32
    assert np.array_equal(faces, np.array([[0, 1, 2], [3, 4, 5]], dtype=np.int32))
    assert np.array_equal(groups, np.array([0, 1], dtype=np.int32))

    positions = np.array(
        [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
            [1.0, 0.0, 1.0],
            [0.0, 1.0, 1.0],
        ],
        dtype=np.float32,
    )
    posed = PosedMesh(points=positions, triangles=faces, groups=groups)
    assert posed.empty is False
    empty_posed = PosedMesh(points=np.empty((0, 3), dtype=np.float32), triangles=np.empty((0, 3), dtype=np.int32))
    assert empty_posed.empty is True

    tris = meshes_mod._triangle_ray_data(posed)
    assert tris is not None
    assert isinstance(meshes_mod.points_inside(np.array([[0.25, 0.25, 0.5]], dtype=np.float32), posed), list)

    vp = SkeletonViewport()
    vp.set_meshes(posed)
    posed2 = PosedMesh(points=positions.copy(), triangles=faces.copy(), groups=groups.copy())
    vp.set_meshes(posed2)
    assert _same_geometry(posed, posed2) is True

    class _DummyStudio(StudioLoadingMixin, QWidget):
        loading_changed = Signal(bool)

        def __init__(self, parent: QWidget) -> None:
            super().__init__(parent)
            self._closing = False
            self._model_task = SimpleNamespace(busy=False)
            self._mesh_task = SimpleNamespace(busy=False)
            self._archive_task = SimpleNamespace(busy=False)
            self._armour_task = SimpleNamespace(busy=False)
            self._pending_model_result = None
            self._pending_armour_result = None
            self._pending_archive_result = None
            self._pending_mesh_result = None
            self._flush_pending_scheduled = False
            self._loading_emitted = False
            self.applied_models: list[object] = []

        def _model_prepared(self, result, error: str = "") -> None:
            if self._closing:
                return
            if self._should_defer_ui_work():
                self._pending_model_result = (result, error)
                self._sync_loading_state()
                return
            self._pending_model_result = None
            self.applied_models.append(result)
            self._sync_loading_state()

    host = QMainWindow()
    stack = QStackedWidget()
    host.setCentralWidget(stack)
    other = QWidget()
    dummy = _DummyStudio(stack)
    stack.addWidget(dummy)
    stack.addWidget(other)
    stack.setCurrentWidget(other)
    host.show()
    app.processEvents()

    dummy._archive_task.busy = True
    assert dummy.is_loading() is True
    dummy._archive_task.busy = False

    dummy._model_prepared("model-payload", "")
    assert dummy.applied_models == []
    assert dummy.is_loading() is False

    stack.setCurrentWidget(dummy)
    dummy._schedule_pending_ui_flush()
    for _ in range(10):
        app.processEvents()
    assert dummy.applied_models == ["model-payload"]
    host.close()


def test_lazy_tool_tab_forwarding_and_compact_rail_spinner(tmp_path: Path) -> None:
    from cdmw.ui.shell.compact.rail import CompactWorkspaceRail
    from cdmw.ui.shell.compact.registry import COMPACT_TOOL_SPECS
    from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

    app = _ensure_qapp()

    class _ChildTool(QWidget):
        loading_changed = Signal(bool)

        def __init__(self) -> None:
            super().__init__()
            self._busy = False

        def is_loading(self) -> bool:
            return self._busy

        def set_busy(self, busy: bool) -> None:
            self._busy = busy
            self.loading_changed.emit(busy)

    child = _ChildTool()
    tab = LazyToolTab(lambda: child)
    seen: list[bool] = []
    tab.loading_changed.connect(seen.append)

    widget = tab.ensure_widget()
    assert widget is child
    child.set_busy(True)
    assert tab.is_loading() is True
    assert seen[-1] is True

    settings = QSettings(str(tmp_path / "rail.ini"), QSettings.Format.IniFormat)
    fake_owner = SimpleNamespace(
        shell=SimpleNamespace(
            open_settings_action=QAction("Settings"),
            help_menu=QMenu("Help"),
            support_corner_button=QPushButton("Support"),
            report_problem_action=QAction("Report"),
            profile_menu=QMenu("Profile"),
            window_menu=QMenu("Window"),
            export_diagnostics_action=QAction("Diagnostics"),
            open_about_action=QAction("About"),
        )
    )
    rail = CompactWorkspaceRail(fake_owner, settings)
    tool_key = COMPACT_TOOL_SPECS[0].key
    rail.set_tool_loading(tool_key, True)
    assert tool_key in rail._loading_tools
    assert rail._spinner_timer.isActive()
    btn = rail._tool_buttons[tool_key]
    icon_during_load = btn.icon()
    assert not icon_during_load.isNull()

    rail.refresh_palette()
    assert tool_key in rail._loading_tools
    rail._advance_spinner()
    app.processEvents()

    rail.set_tool_loading(tool_key, False)
    assert tool_key not in rail._loading_tools
    assert not rail._spinner_timer.isActive()
    tab.request_shutdown()


def test_lazy_preload_lists_exclude_qt_modules() -> None:
    from cdmw.ui.shell.tool_tabs import _LAZY_TOOL_PRELOAD_MODULES

    modules = list(_LAZY_TOOL_PRELOAD_MODULES["placement_studio"]) + [
        "cdmw.services.dmm_conflict_service",
        "cdmw.services.patch_health_service",
        "cdmw.services.dmm_inventory_service",
    ]
    code = (
        "import importlib, sys\n"
        f"for mod in {modules!r}:\n"
        "    importlib.import_module(mod)\n"
        "assert 'PySide6' not in sys.modules and 'shiboken6' not in sys.modules\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr or result.stdout
