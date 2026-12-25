"""The New Item Studio's inline item preview: what it builds a package from, and when."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class ItemPreviewPackageTests(unittest.TestCase):
    def test_preview_model_adapter_keeps_complete_canonical_material_bindings(self) -> None:
        from cdmw.models import ModelPreviewData, ModelPreviewMesh
        from cdmw.modding.mesh_deformer import _EXTRA_SUBMESH_ATTRS
        from cdmw.services.mesh_dotnet_material_bindings import _DOTNET_PREVIEW_MATERIAL_ATTRS
        from cdmw.services.mesh_rust_preview_cache import parsed_mesh_from_model_preview

        self.assertEqual(set(_DOTNET_PREVIEW_MATERIAL_ATTRS) - set(_EXTRA_SUBMESH_ATTRS), set())

        source = ModelPreviewMesh(
            material_name="handle",
            texture_name="handle_base",
            positions=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
            texture_coordinates=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
            normals=[(0.0, 0.0, 1.0)] * 3,
            indices=[0, 1, 2],
            source_submesh_index=0,
            preview_texture_path="handle_base.png",
            preview_texture_dds_path="handle_base.dds",
            preview_normal_texture_default_path="handle_normal.dds",
            preview_normal_texture_default_name="handle_normal.dds",
            preview_normal_texture_default_strength=0.8,
            preview_material_texture_default_path="handle_material.dds",
            preview_material_texture_default_name="handle_material.dds",
            preview_material_texture_default_type="material",
            preview_material_texture_default_subtype="standard_v2_material",
            preview_material_texture_default_packed_channels=("ao", "roughness", "metalness"),
            preview_height_texture_default_path="handle_height.dds",
            preview_height_texture_default_name="handle_height.dds",
            preview_emissive_texture_default_path="handle_emissive.dds",
            preview_emissive_texture_default_name="handle_emissive.dds",
        )
        model = ModelPreviewData(path="character/weapon/handle.pac", format="pac", meshes=[source])

        converted = parsed_mesh_from_model_preview(model).submeshes[0]

        self.assertEqual(converted.preview_normal_texture_default_path, "handle_normal.dds")
        self.assertEqual(converted.preview_normal_texture_default_strength, 0.8)
        self.assertEqual(converted.preview_material_texture_default_subtype, "standard_v2_material")
        self.assertEqual(
            converted.preview_material_texture_default_packed_channels,
            ("ao", "roughness", "metalness"),
        )
        self.assertEqual(converted.preview_height_texture_default_path, "handle_height.dds")
        self.assertEqual(converted.preview_emissive_texture_default_path, "handle_emissive.dds")
        self.assertEqual(converted.preview_source_asset_path, "character/weapon/handle.pac")


class ItemPreviewFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self) -> None:
        from PySide6.QtCore import QEventLoop
        from cdmw.ui.new_item.item_preview import ItemPreviewFrame

        frames = [widget for widget in self.app.allWidgets() if isinstance(widget, ItemPreviewFrame)]
        for frame in frames:
            frame.request_shutdown()
        deadline = time.monotonic() + 3
        while any(frame.iter_shutdown_workers() for frame in frames) and time.monotonic() < deadline:
            self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        self.assertFalse(any(frame.iter_shutdown_workers() for frame in frames))

    @staticmethod
    def _fake_host_class():
        from PySide6.QtCore import QObject, Signal
        from PySide6.QtWidgets import QWidget

        class Signals(QObject):
            state_changed = Signal(str, str)
            capture_completed = Signal(object)

        class FakeController:
            def __init__(self):
                self._signals = Signals()
                self.state_changed = self._signals.state_changed
                self.capture_completed = self._signals.capture_completed

            def shutdown(self):
                pass

        class FakeHost(QWidget):
            alignment_drag_started = Signal()
            alignment_drag_changed = Signal(float, float, float)
            alignment_drag_finished = Signal(float, float, float)
            alignment_rotation_changed = Signal(float, float, float)
            alignment_rotation_finished = Signal(float, float, float)
            alignment_scale_changed = Signal(float, float, float)
            alignment_scale_finished = Signal(float, float, float)

            def __init__(self, parent):
                super().__init__(parent)
                self.controller = FakeController()
                self.calls = []

            def __getattr__(self, name):
                if name.startswith("set_") or name in {"load_package", "capture_replacement_icon", "reset_view", "remember_editable_local_bounds"}:
                    def record(*args, **kwargs):
                        self.calls.append((name, args, kwargs))
                        return True

                    return record
                raise AttributeError(name)

        return FakeHost

    def test_the_frame_says_when_it_cannot_show_what_it_was_asked_for(self) -> None:
        """There was no failure signal: a caller waiting for `ready` waited for good when
        there was no viewport, the build failed, or the viewport refused the package."""

        from PySide6.QtCore import QEventLoop
        from PySide6.QtWidgets import QWidget
        from cdmw.ui.new_item.item_preview import ItemPreviewFrame

        workspace = tempfile.TemporaryDirectory(prefix="cdmw-item-preview-failed-")
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)

        def no_host(_parent):
            raise RuntimeError("no GPU")

        frame = ItemPreviewFrame(output_root=root / "output", host_factory=no_host)
        failures = []
        frame.failed.connect(failures.append)
        QWidget.show(frame)
        frame.show(lambda _stop: None, token="a")
        self.assertTrue(failures and "not available here" in failures[0])
        frame.request_shutdown()

        built = ItemPreviewFrame(output_root=root / "output", host_factory=self._fake_host_class())
        built.failed.connect(failures.append)
        built.show(lambda _stop: None, token="b")  # nothing to show: the build fails
        deadline = time.monotonic() + 5
        while len(failures) < 2 and time.monotonic() < deadline:
            self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        self.assertIn("could not be built", failures[-1])

        self.assertTrue(built._ensure_host())
        built.host.controller.state_changed.emit("ready", "")
        self.assertFalse(built.showing("b"))
        built._pending = ("c", object())
        built._package_ready(root / "elsewhere" / "package_c", token="c")
        built.host.controller.state_changed.emit("error", "The device was lost.")
        self.assertEqual(failures[-1], "The device was lost.")

    def test_an_icon_capture_renders_the_viewport_shape_at_full_resolution(self) -> None:
        """A pane-sized frame left the icon selection to be upscaled and blurry."""

        from cdmw.ui.new_item.item_preview import ItemPreviewFrame

        workspace = tempfile.TemporaryDirectory(prefix="cdmw-item-preview-capture-")
        self.addCleanup(workspace.cleanup)
        frame = ItemPreviewFrame(output_root=Path(workspace.name) / "output", host_factory=self._fake_host_class())
        self.assertTrue(frame._ensure_host())
        frame.host.resize(450, 300)
        frame.is_ready = True
        self.assertTrue(frame.capture())
        captures = [kwargs for name, _args, kwargs in frame.host.calls if name == "capture_replacement_icon"]
        self.assertEqual(captures, [{"width": 2048, "height": 1365}])

    def test_a_borrowed_view_hides_the_gizmo_and_ignores_drags(self) -> None:
        from cdmw.ui.new_item.item_preview import ItemPreviewFrame
        from cdmw.ui.new_item.model_import import ModelPlacement

        workspace = tempfile.TemporaryDirectory(prefix="cdmw-item-preview-editable-")
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        frame = ItemPreviewFrame(output_root=root / "output", host_factory=self._fake_host_class())
        frame.gizmo_visible.blockSignals(True)
        frame.gizmo_visible.setChecked(True)
        frame.gizmo_visible.blockSignals(False)
        moved = []
        frame.placement_changed.connect(lambda placement, finished: moved.append((placement, finished)))
        self.assertTrue(frame._ensure_host())
        host = frame.host
        with patch.object(ItemPreviewFrame, "_start_package", lambda *_args, **_kwargs: None):
            frame.show_placement(object(), token="scene", placement=ModelPlacement())
        # outside the preview workspace, so the frame never tries to delete it
        frame._package_ready(root / "elsewhere" / "package_scene", token="scene", is_placement=True)
        host.controller.state_changed.emit("ready", "")
        self.assertTrue(frame.showing_placement)

        def gizmo_shown() -> bool:
            states = [kwargs for name, _args, kwargs in host.calls if name == "set_alignment_state"]
            return bool(states[-1]["enabled"])

        self.assertTrue(gizmo_shown())
        frame.set_placement_editable(False)
        self.assertFalse(gizmo_shown())
        host.alignment_drag_started.emit()
        host.alignment_drag_finished.emit(1.0, 0.0, 0.0)
        self.assertEqual(moved, [], "a drag on a view that only shows the item moves nothing")
        self.assertEqual(frame.placement, ModelPlacement())

        frame.set_placement_editable(True)
        self.assertTrue(gizmo_shown())
        host.alignment_drag_started.emit()
        host.alignment_drag_finished.emit(1.0, 0.0, 0.0)
        self.assertEqual(moved, [(ModelPlacement(offset=(1.0, 0.0, 0.0)), True)])
        self.assertEqual(frame.placement.offset, (1.0, 0.0, 0.0))

    def _placement_frame(self, name: str):
        from cdmw.ui.new_item.item_preview import ItemPreviewFrame
        from cdmw.ui.new_item.model_import import ModelPlacement

        workspace = tempfile.TemporaryDirectory(prefix=name)
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        frame = ItemPreviewFrame(output_root=root / "output", host_factory=self._fake_host_class())
        self.addCleanup(frame.deleteLater)
        self.assertTrue(frame._ensure_host())
        with patch.object(ItemPreviewFrame, "_start_package", lambda *_args, **_kwargs: None):
            frame.show_placement(object(), token="scene", placement=ModelPlacement())
        frame._package_ready(root / "elsewhere" / "package_scene", token="scene", is_placement=True)
        frame.host.controller.state_changed.emit("ready", "")
        return frame

    def test_a_drag_counts_every_step_from_where_it_began(self) -> None:
        """Numbers written back in the middle of a drag forgot its start. Each step was then
        added to the one before, and the model ended many times too far away."""

        from cdmw.ui.new_item.model_import import ModelPlacement

        frame = self._placement_frame("cdmw-item-preview-drag-")
        host = frame.host
        pushed = lambda: len([name for name, _args, _kwargs in host.calls if name == "set_alignment_preview_transform"])
        before = pushed()
        host.alignment_drag_started.emit()
        for step in range(1, 5):
            host.alignment_drag_changed.emit(0.1 * step, 0.0, 0.0)
            frame.set_placement(frame.placement)
        self.assertEqual(pushed(), before, "the view already draws the drag")
        host.alignment_drag_finished.emit(0.5, 0.0, 0.0)
        self.assertEqual(frame.placement, ModelPlacement(offset=(0.5, 0.0, 0.0)))
        self.assertEqual(pushed(), before + 1)
        frame.set_placement(ModelPlacement())
        self.assertEqual(pushed(), before + 2, "after the drag a number moves the model at once")
        # A drag whose start was never told counts from its first step on.
        host.alignment_drag_changed.emit(0.2, 0.0, 0.0)
        host.alignment_drag_changed.emit(0.3, 0.0, 0.0)
        self.assertEqual(frame.placement.offset, (0.3, 0.0, 0.0))
        host.controller.state_changed.emit("retrying", "")
        frame.set_placement(ModelPlacement(offset=(2.0, 0.0, 0.0)))
        self.assertEqual(pushed(), before + 3, "a drag ends with the viewport it ran in")

    def test_nothing_to_show_takes_the_last_model_away(self) -> None:
        frame = self._placement_frame("cdmw-item-preview-empty-")
        said = []
        frame.status_changed.connect(said.append)
        frame.show(None)
        self.assertTrue(frame.host.isHidden() or frame._host_slot.isHidden())
        self.assertFalse(frame.placeholder.isHidden())
        self.assertEqual(said[-1], "")
        with patch.object(type(frame), "_start_package", lambda *_args, **_kwargs: None):
            frame.show(object(), token="next")
        self.assertFalse(frame._host_slot.isHidden())
        self.assertTrue(frame.placeholder.isHidden())

    def test_models_that_move_beside_each_other_are_framed_again(self) -> None:
        frame = self._placement_frame("cdmw-item-preview-beside-")
        host = frame.host

        def framed(mode: str) -> list:
            host.calls.clear()
            frame.set_view_mode(mode)
            return [name for name, _args, _kwargs in host.calls if name in {"set_display_mode", "reset_view"}]

        self.assertEqual(framed("replacement_only"), ["set_display_mode"], "nothing moves: the camera stays")
        self.assertEqual(framed("side_by_side"), ["set_display_mode", "reset_view"])
        self.assertEqual(framed("side_by_side"), ["set_display_mode"])
        self.assertEqual(framed("overlay"), ["set_display_mode", "reset_view"])

    def test_an_icon_leaves_the_floor_of_the_scene_out(self) -> None:
        frame = self._placement_frame("cdmw-item-preview-icon-")
        frame.host.calls.clear()
        frame.capture()
        modes = [(name, args) for name, args, _kwargs in frame.host.calls
                 if name in {"set_icon_capture_mode", "capture_replacement_icon"}]
        self.assertEqual(modes[0], ("set_icon_capture_mode", (True,)))
        self.assertEqual(modes[1][0], "capture_replacement_icon")

    def test_reselecting_a_cached_template_frames_it_with_a_grounded_package(self) -> None:
        """Template A, template B, back to A: the warm cache loaded A's Preview Core
        package first with a camera reset. It has bounds but no grounded initial
        view, and the viewport said "Full textures loaded" over an empty scene."""

        from PySide6.QtCore import QEventLoop
        from cdmw.ui.new_item.item_preview import ItemPreviewFrame, ProgressivePreviewSource

        workspace = tempfile.TemporaryDirectory(prefix="cdmw-item-preview-reselect-")
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        native_root = root / "native"

        def write_package(path: Path, *, grounded: bool) -> Path:
            path.mkdir(parents=True, exist_ok=True)
            framing = {"bounds": {"min": [0, 0, 0], "max": [1, 1, 1]}}
            if grounded:
                framing["initial_view"] = {"view_direction": [0, 0, -1], "screen_up_direction": [0, 1, 0]}
            (path / "manifest.json").write_text(
                json.dumps({"state": {"preview_scene": {"framing": framing}}}), encoding="utf-8")
            return path

        counter = iter(range(1000))

        def fake_python_package(source, **_kwargs):
            # Geometry packages are built by the Python writer with a grounded view.
            return write_package(root / "output" / f"geometry_{next(counter)}" / "package", grounded=True)

        geometry_calls = []

        def template_source(key):
            native = write_package(root / "output" / "rust_wgpu_v1" / "packages" / f"t{key}" / "package",
                                   grounded=False)

            def geometry(_stop):
                geometry_calls.append(key)
                return object()

            def materials(_stop, **_context):
                return native

            def cached(_stop, **_context):
                return native

            return ProgressivePreviewSource(geometry, materials, supports_fast_material_package=True,
                                            cached_materials=cached, geometry_token=("template-scene", key))

        frame = ItemPreviewFrame(output_root=root / "output", native_preview_core_cache_root=native_root,
                                 host_factory=self._fake_host_class())
        frame.set_cache_mode("balanced")
        self.assertTrue(frame._ensure_host())
        host = frame.host
        loads = []

        def load_package(package, *_args, reset_view=False, **_kwargs):
            # Retired transient packages are removed later; read the framing now.
            manifest = json.loads((Path(package) / "manifest.json").read_text(encoding="utf-8"))
            framing = manifest["state"]["preview_scene"]["framing"]
            loads.append((Path(package), bool(reset_view), "initial_view" in framing))
            return True

        host.load_package = load_package

        def settle():
            deadline = time.monotonic() + 5
            while (frame._thread is not None or frame._upgrade_request is not None) and time.monotonic() < deadline:
                self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
            self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
            host.controller.state_changed.emit("ready", "")

        with patch("cdmw.ui.new_item.item_preview.build_item_preview_package", fake_python_package):
            for key in (1, 2, 1):
                frame.show(template_source(key), token=("template", key), framing_key=key)
                settle()
            loads_before_same_frame = len(geometry_calls)
            # Same template framed already (another token for it): the cached
            # material package may land directly, without re-reading geometry.
            frame.show(template_source(1), token=("template", 1, "glow"), framing_key=1)
            settle()

        self.assertTrue(loads)
        for package, reset_view, grounded in loads:
            if reset_view:
                self.assertTrue(grounded, f"{package} took a camera reset without a grounded view")
        self.assertEqual(geometry_calls[:3], [1, 2, 1], "a newly framed template builds its geometry stage")
        self.assertEqual(len(geometry_calls), loads_before_same_frame, "an already framed template reuses the cache")
        self.assertEqual(loads[-1][0].parent.name, "t1")

    def test_default_output_root_uses_workspace_models_cache_and_captures_use_temp(self) -> None:
        from cdmw.app.app_folder import cdmw_folder
        from cdmw.domain.workspace import workspace_paths
        from cdmw.services.cache_layout import runtime_cache_layout
        from cdmw.ui.new_item.item_preview import ItemPreviewFrame

        workspace = tempfile.TemporaryDirectory(prefix="cdmw-item-preview-default-")
        self.addCleanup(workspace.cleanup)
        native_root = Path(workspace.name) / "cache" / "preview" / "native"

        with patch.dict(os.environ, {"CDMW_ARCHIVE_CACHE_ROOT": ""}):
            frame_default = ItemPreviewFrame(host_factory=self._fake_host_class())
        expected_default = runtime_cache_layout(workspace_paths(cdmw_folder())["archive_cache_root"]).model_preview_root
        self.assertEqual(frame_default._output_root, expected_default)
        self.assertEqual(frame_default._capture_root, Path(tempfile.gettempdir()) / "cdmw_new_item_captures")

        frame_native = ItemPreviewFrame(native_preview_core_cache_root=native_root, host_factory=self._fake_host_class())
        self.assertEqual(frame_native._output_root, native_root.parent / "models")
        self.assertTrue(frame_native._ensure_host())
        frame_native.host.resize(256, 256)
        frame_native.is_ready = True
        self.assertTrue(frame_native.capture())
        captures = [args[0] for name, args, _kwargs in frame_native.host.calls if name == "capture_replacement_icon"]
        self.assertEqual(len(captures), 1)
        self.assertEqual(Path(captures[0]).parent, frame_native._capture_root)


if __name__ == "__main__":
    unittest.main()
