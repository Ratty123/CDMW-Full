"""The HKX editor's own 3D view: a model with the collision shapes of the open file."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QTimer

from cdmw.ui.preview.profile import DotNetPreviewProfile
from cdmw.models import ModelPreviewData
from cdmw.services.hkx_preview_shapes import HkxPreviewShapeParts
from cdmw.ui.native_preview_panel import NativePreviewPanel
from cdmw.ui.preview.rust_host import RustPreviewHostFrame


class HkxPreviewPanel(NativePreviewPanel):
    """Keeps the decoded model for the editor's lists and draws it in the shared 3D view.

    The view is created with the first model, so opening the editor starts nothing.
    """

    def __init__(self, title: str, *, theme_key: str) -> None:
        super().__init__(title, theme_key=theme_key)
        self._view: RustPreviewHostFrame | None = None
        self._shape_parts: tuple[HkxPreviewShapeParts, ...] = ()

    def current_model_preview(self) -> ModelPreviewData | None:
        return self._current_model if isinstance(self._current_model, ModelPreviewData) else None

    def show_package(
        self,
        model: ModelPreviewData,
        package_path: str,
        shape_parts: Sequence[HkxPreviewShapeParts] = (),
    ) -> bool:
        """Draw a prepared package. ``model`` stays the source for shape and skeleton lookups."""

        self.set_prepared_model(model)
        self._shape_parts = tuple(shape_parts)
        if self._view is None:
            self._view = RustPreviewHostFrame(self, profile=DotNetPreviewProfile.PREVIEW, terminate_on_close=True)
            self.layout().addWidget(self._view, stretch=1)
        self._status_label.setVisible(False)
        self._view.setVisible(True)
        if not self._view.load_package(Path(package_path), reset_view=True):
            self._hide_view()
            self._set_message("The 3D view could not open this model.")
            return False
        self._view.set_render_tuning(self.render_settings())
        self._draw_selected_shape()
        return True

    def clear_model(self, message: str, **kwargs: object) -> None:
        self._shape_parts = ()
        self._hide_view()
        super().clear_model(message, **kwargs)
        if kwargs.get("release_gl"):
            self.release_view()

    def release_view(self) -> None:
        view, self._view = self._view, None
        if view is not None:
            view.controller.shutdown()
            QTimer.singleShot(0, view.deleteLater)

    def select_physics_overlay_target(
        self, viewer_id: object, *, label_hint: object = "", source_path_hint: object = ""
    ) -> bool:
        selected = super().select_physics_overlay_target(
            viewer_id, label_hint=label_hint, source_path_hint=source_path_hint
        )
        if selected:
            self._draw_selected_shape()
        return selected

    def _hide_view(self) -> None:
        if self._view is not None:
            self._view.clear_preview()
            self._view.setVisible(False)
        self._status_label.setVisible(True)

    def _draw_selected_shape(self) -> None:
        if self._view is not None:
            selected = self._selected_physics_overlay_target
            self._view.set_hidden_source_submeshes(
                [part.outline_part if part.target == selected else part.selected_part for part in self._shape_parts]
            )


__all__ = ["HkxPreviewPanel"]
