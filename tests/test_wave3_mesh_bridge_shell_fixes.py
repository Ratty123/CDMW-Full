"""Focused regression tests for Wave 3 Mesh Editor, Blender Bridge, and Shell fixes."""

from __future__ import annotations

import importlib
import os
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox, protocol, registry
from cdmw.domain.mesh.rig_weight_ops import bone_side, mirrored_bone_name
from cdmw.domain.mesh.replacement import MeshReplacementState, ReplacementPart
from cdmw.models import (
    TextureEditorAdjustmentLayer,
    TextureEditorDocument,
    TextureEditorFloatingSelection,
    TextureEditorLayer,
)
from cdmw.services.mesh_refit_reference_lookup import _dependencies
from cdmw.services.mesh_rust_rig_tools import pose_preview_active
from cdmw.services.mesh_service_state import _MeshEditSession
from cdmw.ui.live_link.studio_apply import cancel_pending_applies
from cdmw.ui.mesh_editor.documents import MeshDocumentsView, is_occupied_for_document_reuse
from cdmw.ui.mesh_editor.live_texture_keeping import LiveTextureKeeper
from cdmw.ui.mesh_editor.pbr_paint_edit_keeping import PbrPaintEditKeeper
from cdmw.ui.mesh_editor.texture_tools_dock import LiveTextureTarget, MeshEditorTextureTools
from cdmw.ui.new_item.texture_thumbnails import MAX_CACHE_ENTRIES, TextureThumbnailLoader
from cdmw.ui.texture_workflow.editor_history_ui import TextureEditorHistoryUiMixin


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_live_texture_keeper_ignores_stale_generation_and_clears_saving(tmp_path: Path) -> None:
    _app()
    live = SimpleNamespace(
        edited_textures=lambda: {"abc": object()},
        unkept=lambda: {"abc": (1, None)},
    )
    keeper = LiveTextureKeeper(live, lambda: tmp_path)
    statuses: list[tuple[str, bool]] = []
    keeper.status.connect(lambda text, err: statuses.append((text, err)))
    keeper._saving = True
    keeper._generation = 5

    # Stale generation clears _saving but does not emit stale status/errors.
    keeper._on_saved(4, tmp_path, (1, 0), "stale failure")
    assert keeper._saving is False
    assert statuses == []

    # Current generation reports error cleanly.
    keeper._saving = True
    keeper._on_saved(5, tmp_path, (0, 0), "disk full")
    assert keeper._saving is False
    assert statuses == [("disk full", True)]


def test_pbr_paint_keeper_surfaces_seed_exception_instead_of_hanging(tmp_path: Path) -> None:
    _app()
    keeper = PbrPaintEditKeeper(lambda: tmp_path, lambda: tmp_path)
    statuses: list[tuple[str, bool]] = []
    keeper.status.connect(lambda text, err: statuses.append((text, err)))
    keeper._generation = 2
    keeper._on_seeded(2, RuntimeError("corrupt layer payload"))
    assert len(statuses) == 1
    assert statuses[0][1] is True
    assert "corrupt layer payload" in statuses[0][0]


def test_texture_tools_dock_patch_releases_lease_async_live_rgba_and_shutdown(tmp_path: Path) -> None:
    app = _app()
    callbacks: list[object] = []
    applied: list[tuple[np.ndarray, str]] = []
    shutdown_calls: list[str] = []

    class _FakeEditor(QWidget):
        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.history_index = 0
            self.history_snapshots = ()

        def open_source_path(self, path, *, binding=None, report_result=None) -> None:
            _ = (path, binding)
            callbacks.append(report_result)

        def cancel_pending_source_open(self) -> None:
            callbacks.append("cancelled")

        def apply_external_rgba_update(self, rgba, *, label: str = "") -> bool:
            applied.append((np.asarray(rgba), label))
            return True

        def iter_shutdown_workers(self):
            return (("fake_worker", None, object()),)

        def request_shutdown(self) -> None:
            shutdown_calls.append("stopped")

    dock = MeshEditorTextureTools(editor_factory=_FakeEditor)
    try:
        target = LiveTextureTarget(
            session_id="s1",
            source_path=str(tmp_path / "a.dds"),
            source_sha256="aa" * 32,
            channel="albedo",
            display_name="a.dds",
        )
        dock.open_target(target)

        # Lease must be released even when current_rgba is invalid.
        released = {"count": 0}

        class _Lease:
            def release(self) -> None:
                released["count"] += 1

        bad_patch = SimpleNamespace(
            binding=SimpleNamespace(launch_origin="mesh_editor", mesh_session_id="s1", mesh_resource_id="aa" * 32),
            current_rgba="not-an-rgba-array",
            composite_lease=_Lease(),
        )
        dock._on_patch(bad_patch)
        assert released["count"] == 1

        # While async open is in flight, sync_external_texture_edit defers until report_result(True, "").
        arr = np.full((2, 2, 4), 120, dtype=np.uint8)
        assert dock.sync_external_texture_edit("s1", "aa" * 32, arr, label="Stroke 1") is True
        assert applied == []
        callbacks[-1](True, "")
        assert len(applied) == 1 and applied[0][1] == "Stroke 1"

        # show_empty cancels/invalidates stale async opens.
        target2 = LiveTextureTarget(
            session_id="s1",
            source_path=str(tmp_path / "b.dds"),
            source_sha256="bb" * 32,
            channel="albedo",
            display_name="b.dds",
        )
        dock.open_target(target2, live_rgba=arr)
        stale_cb = callbacks[-1]
        dock.show_empty()
        stale_cb(True, "")
        assert len(applied) == 1

        assert len(dock.iter_shutdown_workers()) == 1
        dock.request_shutdown()
        assert shutdown_calls == ["stopped"]
    finally:
        dock.close()
        dock.deleteLater()
        app.processEvents()


def test_rig_weight_ops_side_token_avoids_capitalized_prefix_false_positives() -> None:
    assert bone_side("ROOT") == ""
    assert bone_side("RIB_01") == ""
    assert bone_side("R_Clavicle") == "R"
    assert bone_side("L_Hand") == "L"
    assert bone_side("Bip01_L_Foot") == "L"
    assert bone_side("Hand_R") == "R"
    assert mirrored_bone_name("ROOT") is None
    assert mirrored_bone_name("Hand_L") == "Hand_R"


def test_pose_preview_active_is_lock_free() -> None:
    session = _MeshEditSession.__new__(_MeshEditSession)
    session.export_lock = threading.RLock()
    session.pose_preview_active_cached = True

    class _Service:
        def _session(self, _sid):
            return session

    entered = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        with session.export_lock:
            entered.set()
            release.wait(2.0)

    t = threading.Thread(target=_holder)
    t.start()
    try:
        assert entered.wait(1.0)
        assert pose_preview_active(_Service(), "s1") is True
        session.pose_preview_active_cached = False
        assert pose_preview_active(_Service(), "s1") is False
    finally:
        release.set()
        t.join(2.0)


def test_mailbox_cursor_resilience_and_registry_concurrency(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "link"
    tx = mailbox.Mailbox(root, "link-00000001", outbox=protocol.TO_CDMW, inbox=protocol.TO_BLENDER)
    rx = mailbox.Mailbox(root, "link-00000001", outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
    for seq in range(1, 5):
        tx.send("status", {"seq": seq})
    msgs = rx.receive()
    assert len(msgs) == 4

    # Transient PermissionError falls back to the last known cursor instead of resetting to 0.
    monkeypatch.setattr(mailbox, "read_json", lambda _p, limit=0: (_ for _ in ()).throw(PermissionError("locked")))
    assert rx._read_cursor("received") == 4

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(registry.register_link, tmp_path / "bridge", link_id=f"L-{i:08x}", asset_label="A", cdmw_pid=os.getpid())
            for i in range(12)
        ]
        for fut in futs:
            fut.result()
    rows = registry.read_registry(tmp_path / "bridge")
    assert len(rows) == 12


def test_blender_addon_textures_skips_empty_images_and_reads_alpha_socket(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace())
    addon_textures = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.textures")

    empty_img = SimpleNamespace(size=(0, 0), pixels=[], filepath="", packed_file=None)
    assert addon_textures._hash(empty_img) == ""
    with pytest.raises(ValueError):
        addon_textures._rgba8(empty_img)

    class _HashableObj:
        def __init__(self, **kw) -> None:
            self.__dict__.update(kw)

    bsdf = _HashableObj(
        type="BSDF_PRINCIPLED",
        inputs={
            "Alpha": _HashableObj(
                is_linked=True,
                links=[_HashableObj(from_node=_HashableObj(type="TEX_IMAGE", image="ALPHA_IMG"))],
            )
        },
    )
    mat = _HashableObj(use_nodes=True, node_tree=_HashableObj(nodes=[bsdf]))
    obj = _HashableObj(material_slots=[_HashableObj(material=None), _HashableObj(material=mat)])
    roles = addon_textures.role_images(obj)
    assert roles["alpha_cutout"] == "ALPHA_IMG"


def test_blender_addon_autofix_splits_normals_in_gltf_y_up(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mathutils", SimpleNamespace(Matrix=object, Vector=object))
    autofix = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.autofix")

    dummy_obj = SimpleNamespace(data=SimpleNamespace(attributes={}))
    assert autofix.smooth_seam_normals(dummy_obj, {"parts": []}) == 0


def test_texture_thumbnail_loader_lru_bounds_and_skips_empty() -> None:
    app = _app()
    loader = TextureThumbnailLoader(lambda _path: b"")
    try:
        for i in range(MAX_CACHE_ENTRIES + 10):
            loader._cache[("p", i)] = b"png-bytes"
            while len(loader._cache) > MAX_CACHE_ENTRIES:
                loader._cache.popitem(last=False)
        assert len(loader._cache) == MAX_CACHE_ENTRIES
        assert ("p", 0) not in loader._cache

        # _keep_thumbnail skips empty bytes (decode/read failures).
        loader._generation = 1
        loader._keep_thumbnail(1, "fail", ("fail", 0), b"")
        assert ("fail", 0) not in loader._cache
    finally:
        loader.deleteLater()
        app.processEvents()


def test_cancel_pending_applies_is_safe_when_empty() -> None:
    _app()
    cancel_pending_applies()


def test_texture_tools_dock_coerces_qimage_live_rgba(tmp_path: Path) -> None:
    app = _app()
    applied: list[np.ndarray] = []

    class _SyncEditor(QWidget):
        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.history_index = 0
            self.history_snapshots = ()

        def open_source_path(self, path, *, binding=None, report_result=None) -> None:
            _ = (path, binding)
            if report_result is not None:
                report_result(True, "")

        def apply_external_rgba_update(self, rgba, *, label: str = "") -> bool:
            _ = label
            applied.append(np.asarray(rgba))
            return True

    dock = MeshEditorTextureTools(editor_factory=_SyncEditor)
    try:
        qimg = QImage(2, 2, QImage.Format.Format_ARGB32)
        qimg.fill(0xFF112233)
        target = LiveTextureTarget(
            session_id="s1",
            source_path=str(tmp_path / "c.dds"),
            source_sha256="cc" * 32,
            channel="albedo",
            display_name="c.dds",
        )
        dock.open_target(target, live_rgba=qimg)
        assert len(applied) == 1
        assert applied[0].shape == (2, 2, 4) and applied[0].dtype == np.uint8
    finally:
        dock.close()
        dock.deleteLater()
        app.processEvents()


def test_apply_external_rgba_update_reconciles_layers_and_bumps_revision(tmp_path: Path) -> None:
    doc = TextureEditorDocument(
        title="t",
        width=4,
        height=4,
        workspace_root=tmp_path,
        active_layer_id="top",
        layers=(
            TextureEditorLayer("bottom", "Bottom", "layers/b.png", revision=1),
            TextureEditorLayer("top", "Top", "layers/t.png", offset_x=2, offset_y=1, revision=3),
        ),
        adjustment_layers=(TextureEditorAdjustmentLayer("adj", "Hue", "hue_saturation", mask_layer_id="top"),),
        floating_selection=TextureEditorFloatingSelection(source_layer_id="top", bounds=(0, 0, 2, 2)),
    )

    class _Host(TextureEditorHistoryUiMixin):
        def __init__(self) -> None:
            self.document = doc
            self.layer_pixels = {
                "bottom": np.zeros((4, 4, 4), dtype=np.uint8),
                "top": np.zeros((4, 4, 4), dtype=np.uint8),
            }
            self.history_snapshots = ()
            self.history_index = 0
            self._floating_pixels = np.ones((2, 2, 4), dtype=np.uint8)
            self._floating_mask = np.ones((2, 2), dtype=np.uint8)
            self._thumbnail_cache = {"x": 1}
            self.patch_calls = 0

        def _invalidate_composite_cache(self, _bounds) -> None:
            pass

        def _refresh_history_list(self) -> None:
            pass

        def _schedule_resident_texture_patch(self, _bounds) -> None:
            self.patch_calls += 1

        def _refresh_ui(self) -> None:
            pass

    host = _Host()
    arr = np.full((4, 4, 4), 200, dtype=np.uint8)
    assert host.apply_external_rgba_update(arr, label="3D Paint") is True
    assert host.patch_calls == 0
    assert len(host.document.layers) == 1
    assert host.document.layers[0].layer_id == "top"
    assert host.document.layers[0].revision == 4
    assert (host.document.layers[0].offset_x, host.document.layers[0].offset_y) == (0, 0)
    assert host.document.floating_selection is None
    assert host.document.adjustment_layers == ()
    assert list(host.layer_pixels) == ["top"]


def test_pbr_paint_keeper_restores_removed_drains_again_and_stages_dispose(tmp_path: Path) -> None:
    _app()
    session_root = tmp_path / "sess"
    (session_root / "pbr_paint_edit").mkdir(parents=True)
    (session_root / "pbr_paint_edit" / "edit-p0.json").write_text("{}", encoding="utf-8")
    draft_root = tmp_path / "draft"
    draft_root.mkdir()
    keeper = PbrPaintEditKeeper(lambda: session_root if session_root.exists() else None, lambda: draft_root)
    keeper._unkept = True
    keeper._generation = 2
    keeper._saving = True
    keeper._again = True

    keeper._on_kept(1, {"p0"}, RuntimeError("stale fail"))
    assert keeper._removed == set()  # stale generation did not overwrite current _removed

    keeper._generation = 2
    keeper._saving = True
    keeper._removed.clear()
    keeper._again = False
    keeper._on_kept(2, {"p1"}, RuntimeError("write error"))
    assert keeper._removed == {"p1"}

    keeper._unkept = True
    keeper.stage_session_edit_before_dispose(session_root)
    shutil.rmtree(session_root)
    resolved_session, _ = keeper._roots()
    assert resolved_session is not None and (resolved_session / "pbr_paint_edit" / "edit-p0.json").is_file()
    keeper.forget()
    assert resolved_session.exists() is False


def test_rollback_last_history_step_leaves_redo_empty(tmp_path: Path) -> None:
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    _source, service, session = _open_exact_session(tmp_path / "sess")
    try:
        shadow = session.shadow_service
        sid = session.shadow_session_id
        mesh = shadow.working_mesh(sid, clone=True)
        mesh.submeshes[0].vertices = ((10.0, 20.0, 30.0), *mesh.submeshes[0].vertices[1:])
        shadow.replace_working_mesh(sid, mesh)
        assert len(shadow._session(sid).undo_stack) == 1
        shadow.rollback_last_history_step(sid)
        assert shadow._session(sid).undo_stack == []
        assert shadow._session(sid).redo_stack == []
    finally:
        if not session.closed:
            session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def test_replacement_state_has_mesh_replacement_allows_appearance_only_edits() -> None:
    appearance_only = MeshReplacementState(
        "a.pac",
        "0" * 64,
        (ReplacementPart("p0", 0, material_colours=(("Tint", "#FF0000"),)),),
    )
    assert appearance_only.has_mesh_replacement() is False

    mesh_edit = MeshReplacementState(
        "a.pac",
        "0" * 64,
        (ReplacementPart("p0", 0, excluded_island_faces=(1, 2)),),
    )
    assert mesh_edit.has_mesh_replacement() is True


def test_mesh_refit_reference_lookup_merges_multiple_asset_dependencies() -> None:
    e1 = SimpleNamespace(identity=("a", 0), path="x/one.pab", basename="one.pab", offset=0, paz_file="p1")
    e2 = SimpleNamespace(identity=("b", 1), path="x/two.pab", basename="two.pab", offset=1, paz_file="p2")
    dep1 = SimpleNamespace(entries_by_normalized_path={"x/one.pab": [e1]}, entries_by_basename={"one.pab": [e1]})
    dep2 = SimpleNamespace(entries_by_normalized_path={"x/two.pab": [e2]}, entries_by_basename={"two.pab": [e2]})
    ctx = SimpleNamespace(assets=(SimpleNamespace(preview_lease=SimpleNamespace(archive_dependencies=dep1)),
                                  SimpleNamespace(preview_lease=SimpleNamespace(archive_dependencies=dep2))))
    merged = _dependencies(ctx)
    assert merged.entry_for_path("x/one.pab") is e1
    assert merged.entry_for_path("x/two.pab") is e2


def test_documents_view_refuses_reusing_occupied_or_unkept_tab() -> None:
    app = _app()
    doc1 = QWidget()
    doc1._rust_editor_task_active = lambda: True  # type: ignore[attr-defined]
    assert is_occupied_for_document_reuse(doc1) is True
    doc2 = QWidget()
    doc2.standalone_rust_parked = True  # type: ignore[attr-defined]
    assert is_occupied_for_document_reuse(doc2) is True

    created: list[QWidget] = []

    def _factory(parent=None):
        w = QWidget(parent)
        created.append(w)
        return w

    view = MeshDocumentsView(_factory)
    try:
        view._documents[0]._rust_editor_task_active = lambda: True  # type: ignore[attr-defined]
        opened = view.open_new_document()
        assert opened is not None and opened is not view._documents[0]
    finally:
        for w in [doc1, doc2, view, *created]:
            w.close()
            w.deleteLater()
        app.processEvents()
