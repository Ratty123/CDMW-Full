from __future__ import annotations

import mmap
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace as _dc_replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PySide6.QtCore import QCoreApplication, QObject, QSettings, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QListWidget,
    QMainWindow,
    QMenu,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QWidget,
)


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
    fake_state = flow._Hub()
    fake_state.hub, fake_state.bodies = fake_hub, fake_bodies
    fake_state.thread = SimpleNamespace(isRunning=lambda: True)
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

    unmounted_bin64 = tmp_path / "bin64" / "CrimsonFastLoad" / "0041"
    unmounted_bin64.mkdir(parents=True)
    (unmounted_bin64 / "0.pamt").write_bytes(b"unmounted-v1")
    (unmounted_bin64 / "0.paz").write_bytes(b"unmounted-paz-v1")

    unmounted_other = tmp_path / "0041"
    unmounted_other.mkdir(parents=True)
    (unmounted_other / "0.pamt").write_bytes(b"other-v1")
    (unmounted_other / "0.paz").write_bytes(b"other-paz-v1")

    sig_before = corpus.package_signature(tmp_path)
    (unmounted_bin64 / "0.pamt").write_bytes(b"unmounted-v2-changed-size")
    (unmounted_other / "0.pamt").write_bytes(b"other-v2-changed-size")
    sig_after_unmounted = corpus.package_signature(tmp_path)
    assert sig_after_unmounted == sig_before

    pamt_0000.write_bytes(b"pamt0-updated")
    sig_after_mounted = corpus.package_signature(tmp_path)
    assert sig_after_mounted != sig_before

    (tmp_path / "meta" / "0.papgt").unlink()
    fallback_sig = corpus.package_signature(tmp_path)
    normalized = [item[0].replace("\\", "/").lower() for item in fallback_sig]
    assert any(path.endswith("/0041/0.pamt") and "/bin64/" not in path for path in normalized)
    assert not any("/bin64/" in path for path in normalized)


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
    from tools.placement_studio.window_combat import MotionCombatMixin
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

    class _DummyStudio(StudioLoadingMixin, MotionCombatMixin, QWidget):
        loading_changed = Signal(bool)

        def __init__(self, parent: QWidget) -> None:
            super().__init__(parent)
            self._closing = False
            self._model_task = SimpleNamespace(busy=False)
            self._mesh_task = SimpleNamespace(busy=False)
            self._archive_task = SimpleNamespace(busy=False)
            self._armour_task = SimpleNamespace(busy=False)
            self._catalog_task = SimpleNamespace(busy=False)
            self._combat_task = SimpleNamespace(busy=False)
            self._pending_model_result = None
            self._pending_armour_result = None
            self._pending_archive_result = None
            self._pending_mesh_result = None
            self._pending_catalog_result = None
            self._flush_pending_scheduled = False
            self._loading_emitted = False
            self._catalog = ()
            self._charts_list = QListWidget(self)
            self._charts_status = QLabel(self)
            self._pending_chart = ""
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

    for attr in ("_archive_task", "_catalog_task", "_combat_task"):
        getattr(dummy, attr).busy = True
        assert dummy.is_loading() is True
        getattr(dummy, attr).busy = False

    dummy._model_prepared("model-payload", "")
    dummy._catalog_ready((), "")
    assert dummy.applied_models == []
    assert dummy._pending_catalog_result == ((), "")
    assert dummy.is_loading() is False

    stack.setCurrentWidget(dummy)
    dummy._schedule_pending_ui_flush()
    for _ in range(10):
        app.processEvents()
    assert dummy.applied_models == ["model-payload"]
    assert dummy._pending_catalog_result is None
    assert dummy._charts_status.text() == "No action charts found in the current archives."
    host.close()


def test_lazy_tool_tab_forwarding_and_universal_bottom_strip_indicator(tmp_path: Path) -> None:
    from cdmw.ui.shell.compact.rail import CompactWorkspaceRail
    from cdmw.ui.shell.compact.status_strip import CompactBottomStatusStrip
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
    assert not hasattr(rail, "set_tool_loading")
    assert not hasattr(rail, "_loading_tools")

    strip = CompactBottomStatusStrip(QLabel("Ready"), QProgressBar(), QLabel("Cache: Healthy"))
    assert strip.is_background_loading() is False
    assert strip.background_loading_widget.isHidden() is True

    tool_host = strip.tool_status_host("mod_management")
    layout = strip.layout()
    assert layout.indexOf(strip.background_loading_widget) == layout.indexOf(strip.cache_label) + 1
    assert layout.indexOf(tool_host) == layout.indexOf(strip.background_loading_widget) + 1

    strip.set_tool_loading("placement_studio", True)
    assert strip.is_background_loading() is True
    assert strip.background_loading_widget.isHidden() is False
    assert "Motion & Combat" in strip.background_loading_label.text()
    assert strip._spinner_timer.isActive()
    assert not strip.background_loading_spinner.pixmap().isNull()

    strip.refresh_palette()
    strip._advance_spinner()
    strip.set_tool_loading("new_item_studio", True)
    assert "Loading (2)" in strip.background_loading_label.text()

    strip.set_tool_loading("placement_studio", False)
    assert "Create New Item" in strip.background_loading_label.text()
    strip.set_tool_loading("new_item_studio", False)
    assert strip.is_background_loading() is False
    assert strip.background_loading_widget.isHidden() is True
    assert not strip._spinner_timer.isActive()
    app.processEvents()
    tab.request_shutdown()


def test_resident_unicode_scan_chunked_boundary(tmp_path: Path) -> None:
    from cdmw.core.archive_resident_index import ResidentArchiveIndex

    blob_path = tmp_path / "pool.bin"
    size = (3 * 1024 * 1024) + 64
    data = bytearray(b"a" * size)
    # Place Kelvin sign UTF-8 sequence (b"\xe2\x84\xaa") right across the 2 MiB chunk boundary.
    boundary = 16 + (2 * 1024 * 1024) - 1
    data[boundary:boundary + 3] = b"\xe2\x84\xaa"
    blob_path.write_bytes(data)

    idx = object.__new__(ResidentArchiveIndex)
    idx._lookup_lock = threading.Lock()
    idx._ascii_case_alias = None
    idx._strings = 16
    idx._strings_size = size - 32
    with blob_path.open("rb") as handle:
        idx._mapping = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            assert idx._needs_unicode_scan("sword") is False
            assert idx._ascii_case_alias is None
            assert idx._needs_unicode_scan("kliff") is True
            assert idx._ascii_case_alias is True

            # Verify miss case too
            idx._ascii_case_alias = None
            idx._strings_size = 1024 * 1024
            assert idx._needs_unicode_scan("kliff") is False
        finally:
            idx._mapping.close()


def test_action_chart_and_audio_services_prefer_resident_source(monkeypatch, tmp_path: Path) -> None:
    from cdmw.core import archive_scan_cache
    from cdmw.models import ArchiveEntry
    from cdmw.services import action_chart_edit_service, combat_sound_service

    monkeypatch.setattr(
        archive_scan_cache,
        "scan_archive_entries",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not fall back to full PAMT scan")),
    )
    import cdmw.core.archive_format as archive_format_mod

    monkeypatch.setattr(
        archive_format_mod,
        "parse_archive_pamt",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not parse raw PAMT files")),
    )

    chart_entry = ArchiveEntry(
        path="actionchart/bin__/upperaction/1_pc/1_phm/test.paac",
        pamt_path=tmp_path / "0000" / "0.pamt",
        paz_file=tmp_path / "0000" / "0.paz",
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )
    audio_entry = ArchiveEntry(
        path="sound/bin__/windows/soundbanksinfo_english(us).pasound",
        pamt_path=tmp_path / "0000" / "0.pamt",
        paz_file=tmp_path / "0000" / "0.paz",
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )

    class _FakeCatalogue:
        def __init__(self) -> None:
            self.validated = 0

        def matching(self, extensions, *, active_only=True, stop_event=None):
            if ".paac" in extensions:
                return [chart_entry]
            if ".pasound" in extensions:
                return [audio_entry]
            return []

        def validate_sources(self, stop_event=None) -> None:
            self.validated += 1

    catalogue = _FakeCatalogue()
    source = SimpleNamespace(open=lambda stop_event=None, package_root=None: catalogue)

    idx = action_chart_edit_service.chart_archive_index(tmp_path, resident_source=source)
    assert idx.entry_for_path(chart_entry.path) == chart_entry
    assert catalogue.validated == 1

    mapping = combat_sound_service.audio_mapping_with_fallback(tmp_path, resident_source=source)
    assert audio_entry.path in mapping
    assert catalogue.validated == 2


def test_motion_worker_subprocess_chart_catalog_and_cache_roundtrip(monkeypatch, tmp_path: Path) -> None:
    import struct
    from cdmw.core.papgt_format import PAPGT_DEFAULT_FLAGS, PapgtDirectory, serialize_papgt
    from cdmw.services import motion_worker_process as mwp
    from cdmw.services.chart_rig_service import ChartCatalogEntry
    from tools.placement_studio.corpus import package_signature

    game_root = tmp_path / "game"
    (game_root / "0000").mkdir(parents=True)
    (game_root / "meta").mkdir(parents=True)
    (game_root / "0000" / "48.paz").write_bytes(b"hello")
    name = b"\x00\x04test"
    extensions = b"\x00.txt\x00"
    pamt_bytes = b"".join([
        struct.pack("<III", 0, 1, 0x610E0232),
        struct.pack("<III", 48, 0, 5),
        struct.pack("<I", 0),
        struct.pack("<I", len(name)) + name,
        struct.pack("<II", 0, 1),
        struct.pack("<IIIIHH", 0, 0, 5, 5, 48, 0x100),
        struct.pack("<I", len(extensions)) + extensions,
    ])
    (game_root / "0000" / "0.pamt").write_bytes(pamt_bytes)
    (game_root / "meta" / "0.papgt").write_bytes(
        serialize_papgt([PapgtDirectory(name="0000", flags=PAPGT_DEFAULT_FLAGS, pamt_checksum=0)])
    )
    cache_path = tmp_path / "work" / "chart-catalog.json"

    monkeypatch.setenv("CDMW_PS_WORK_ROOT", str(tmp_path / "work"))
    entries = mwp.read_chart_catalog_cached_or_subprocess(game_root, cache_path=cache_path)
    assert entries == ()
    assert cache_path.is_file()

    # Now store a sample entry and confirm cache hit bypasses subprocess entirely.
    sample = (
        ChartCatalogEntry(
            path="actionchart/bin__/upperaction/1_pc/1_phm/basic.paac",
            label="basic",
            group="1_pc/1_phm",
            skeleton="character/model/1_pc/1_phm/phm_01.pab",
            rule="clips",
            playable="Kliff",
            characters=("Kliff",),
        ),
    )
    mwp.save_chart_catalog_cache(cache_path, package_signature(game_root), sample)
    monkeypatch.setattr(
        mwp,
        "_run_motion_subprocess",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("cache hit should not spawn subprocess")),
    )
    loaded = mwp.read_chart_catalog_cached_or_subprocess(game_root, cache_path=cache_path)
    assert loaded == sample


def test_shipped_chart_reader_and_sound_names_use_direct_resident_lookup(monkeypatch, tmp_path: Path) -> None:
    from types import SimpleNamespace
    from cdmw.models import ArchiveEntry
    from cdmw.services import action_chart_edit_service, archive_read_service, audio_studio_service, combat_sound_service
    from cdmw.services.motion_mod_compose import shipped_chart_reader

    chart_path = "actionchart/bin__/upperaction/1_pc/1_phm/basic.paac"
    chart_entry = ArchiveEntry(
        path=chart_path,
        pamt_path=tmp_path / "0000" / "0.pamt",
        paz_file=tmp_path / "0000" / "0.paz",
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )
    pasound_path = "sound/bin__/windows/soundbanksinfo_english(us).pasound"
    pasound_entry = ArchiveEntry(
        path=pasound_path,
        pamt_path=tmp_path / "0000" / "0.pamt",
        paz_file=tmp_path / "0000" / "0.paz",
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )

    active_lookups: list[str] = []
    by_path_lookups: list[str] = []

    class _FakeByPath(dict):
        def get(self, key, default=None):
            by_path_lookups.append(key)
            return super().get(key, default)

    class _FakeCatalogue:
        def __init__(self) -> None:
            self.by_path = _FakeByPath({pasound_path: (pasound_entry,)})

        def active_entry(self, path: str):
            active_lookups.append(path)
            return chart_entry if path.lower() == chart_path else None

        def matching(self, *_a, **_kw):
            raise AssertionError("direct lookup must not enumerate extensions via matching()")

    monkeypatch.setattr(
        action_chart_edit_service,
        "chart_archive_index",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not call chart_archive_index")),
    )
    monkeypatch.setattr(
        audio_studio_service,
        "scan_audio_archive_entries",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not call scan_audio_archive_entries")),
    )
    monkeypatch.setattr(
        archive_read_service,
        "read_archive_entry_data",
        lambda entry: (b"PAAC-TEST", 0) if entry == chart_entry else (b"", 0),
    )

    source = SimpleNamespace(open=lambda stop_event=None, package_root=None: _FakeCatalogue())
    reader = shipped_chart_reader(str(tmp_path), resident_source=source)
    assert reader(f"/{chart_path}/") == b"PAAC-TEST"
    assert active_lookups == [chart_path]
    assert reader("actionchart/bin__/missing.paac") is None

    seen_lookup_results: list[tuple[object, ...]] = []

    def _fake_sound_names_for_lookup(lookup):
        seen_lookup_results.append(tuple(lookup(pasound_path)))
        return None

    monkeypatch.setattr(combat_sound_service, "sound_names_for_lookup", _fake_sound_names_for_lookup)
    monkeypatch.setattr(combat_sound_service, "current_wwise_name_index", lambda: None)

    combat_sound_service.sound_names_with_fallback(tmp_path, {}, resident_source=source)
    assert pasound_path in by_path_lookups
    assert seen_lookup_results == [(pasound_entry,)]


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
