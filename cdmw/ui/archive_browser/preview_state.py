"""Archive preview reset and folder-summary display helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import QTreeWidgetItem

from cdmw.services.archive_read_service import format_byte_size
from cdmw.services.json_file_facts import json_file_fact, register_json_file_fact
from cdmw.ui.model_preview_native import ARCHIVE_MODEL_RENDERER_D3D11


_ARCHIVE_OVERHEAD_CAMERA_SEGMENTS = frozenset(
    {
        "weapon",
        "subweapon",
        "shield",
        "onehandweapon",
        "twohandweapon",
        "sword",
        "longsword",
        "greatsword",
        "dagger",
        "axe",
        "spear",
        "lance",
        "staff",
        "mace",
        "hammer",
        "bow",
        "crossbow",
        "musket",
        "cannon",
        "instrument",
    }
)

_ARCHIVE_NON_WEAPON_INITIAL_YAW = 180.0
_ARCHIVE_NON_WEAPON_FIT_RELATIVE_ZOOM = 0.75


def _archive_model_uses_overhead_camera(source_path: object) -> bool:
    normalized = str(source_path or "").replace("\\", "/").strip().casefold()
    if not normalized:
        return False
    segments = tuple(segment for segment in normalized.split("/") if segment)
    path_families = {
        segment.lstrip("0123456789_-").split(".", 1)[0]
        for segment in (segments[:-1] if len(segments) > 1 else ())
    }
    filename_tokens = {
        token
        for token in segments[-1].split(".", 1)[0].replace("-", "_").split("_")
        if token
    }
    return bool(_ARCHIVE_OVERHEAD_CAMERA_SEGMENTS.intersection(path_families | filename_tokens))


def archive_model_manifest_source_path(package_dir: Path | str) -> str:
    try:
        return json_file_fact(Path(package_dir) / "manifest.json", _manifest_source_path, encoding="utf-8-sig")
    except (OSError, TypeError, ValueError):
        return ""


def _manifest_source_path(payload: object) -> str:
    if not isinstance(payload, Mapping):
        return ""
    source = payload.get("source")
    if isinstance(source, Mapping):
        nested_path = str(source.get("path", "") or "").strip()
        if nested_path:
            return nested_path
    return str(payload.get("source_path", "") or "").strip()


def archive_model_manifest_source_identity(
    package_dir: Path | str,
) -> tuple[str, str]:
    """Return a stable source identity across direct/full Rust package tiers."""

    try:
        return json_file_fact(Path(package_dir) / "manifest.json", _manifest_source_identity, encoding="utf-8-sig")
    except (OSError, TypeError, ValueError):
        return "", ""


def _manifest_source_identity(payload: object) -> tuple[str, str]:
    if not isinstance(payload, Mapping):
        return "", ""
    source = payload.get("source")
    if isinstance(source, Mapping):
        source_path = str(source.get("path", "") or "").replace("\\", "/").strip().casefold()
        source_hash = str(source.get("sha256", "") or "").strip().casefold()
    else:
        source_path = str(payload.get("source_path", "") or "").replace("\\", "/").strip().casefold()
        source_hash = str(payload.get("source_sha256", "") or "").strip().casefold()
    return source_path, source_hash


def archive_model_packages_share_source(
    first_package: Path | str | None,
    second_package: Path | str | None,
) -> bool:
    if first_package is None or second_package is None:
        return False
    first = archive_model_manifest_source_identity(first_package)
    second = archive_model_manifest_source_identity(second_package)
    return bool(any(first) and any(second) and first == second)


def _lists_resources(payload: object, resources_key: str) -> bool:
    resources = payload.get(resources_key, ()) if isinstance(payload, Mapping) else ()
    return bool(
        isinstance(resources, Sequence)
        and not isinstance(resources, (str, bytes, bytearray))
        and bool(resources)
    )


def _manifest_lists_textures(payload: object) -> bool:
    return _lists_resources(payload, "textures")


def _manifest_draws_material_layers(payload: object) -> bool:
    graph = payload.get("preview_core_material_graph") if isinstance(payload, Mapping) else None
    if not isinstance(graph, Mapping) or graph.get("resources_included") is not True:
        return False
    count = graph.get("copied_resource_count")
    return type(count) is int and count > 0


def _net_materials_list_resources(payload: object) -> bool:
    return _lists_resources(payload, "resources")


# One parse of a new package's manifest answers every question Browse and
# the Mesh Editor launch ask of it.
register_json_file_fact("manifest.json", _manifest_source_path, encoding="utf-8-sig")
register_json_file_fact("manifest.json", _manifest_source_identity, encoding="utf-8-sig")
register_json_file_fact("manifest.json", _manifest_lists_textures, encoding="utf-8-sig")
register_json_file_fact("manifest.json", _manifest_draws_material_layers, encoding="utf-8-sig")
register_json_file_fact("net_materials.json", _net_materials_list_resources, encoding="utf-8-sig")


def archive_model_package_has_textures(package_dir: Path | str | None) -> bool:
    """Recognize Rust manifest textures and the older net-material resource list.

    Each file is parsed once while it is unchanged: the UI thread asks this on
    every toolbar refresh and Mesh Editor launch, and a manifest is megabytes.
    """

    if package_dir is None:
        return False
    root = Path(package_dir)
    for manifest_name, fact in (
        ("manifest.json", _manifest_lists_textures),
        ("net_materials.json", _net_materials_list_resources),
    ):
        try:
            if json_file_fact(root / manifest_name, fact, encoding="utf-8-sig"):
                return True
        except (OSError, TypeError, ValueError):
            continue
    return False


def archive_model_package_draws_textures(package_dir: Path | str | None) -> bool:
    """Whether the renderer has textures to draw for this package.

    A layered material, as on most world models, draws its textures from the
    material graph and lists none under ``textures``. Such a package is on
    screen textured, so Browse must not report its textures as failed or ask
    for them again. Mesh Editor hand-over keeps the narrower
    :func:`archive_model_package_has_textures`.
    """

    if archive_model_package_has_textures(package_dir):
        return True
    if package_dir is None:
        return False
    try:
        return bool(
            json_file_fact(Path(package_dir) / "manifest.json", _manifest_draws_material_layers, encoding="utf-8-sig")
        )
    except (OSError, TypeError, ValueError):
        return False


def archive_model_initial_view_state(source_path: object = "") -> dict[str, object]:
    """Return a centered fitted camera for a newly selected archive model."""

    overhead = _archive_model_uses_overhead_camera(source_path)
    return {
        "role": "replacement",
        "reason": "archive_model_initial_overhead" if overhead else "archive_model_initial_front",
        "zoom_factor": 1.0 if overhead else _ARCHIVE_NON_WEAPON_FIT_RELATIVE_ZOOM,
        "fit_to_view": True,
        "yaw": 0.0 if overhead else _ARCHIVE_NON_WEAPON_INITIAL_YAW,
        "pitch": -89.0 if overhead else 0.0,
        "pan": (0.0, 0.0, 0.0),
    }


def archive_model_preview_refresh_tooltip() -> str:
    return "Refresh Archive Preview now. Works even while Mesh Replacement Builder is open."


class ArchivePreviewStateMixin:
    """Archive preview state reset and non-file preview summaries."""

    def _clear_archive_preview(self, message: str) -> None:
        self.archive_preview_request_id += 1
        remote_bridge = getattr(self, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2:
            remote_bridge.cancel_preview_dependencies(clear_snapshot=True)
        if hasattr(self, "_shutdown_archive_isolated_renderer_host") and not getattr(self.shell, "_shutting_down", False):
            self._shutdown_archive_isolated_renderer_host()
        self.archive_preview_cache_keys.clear()
        self.archive_preview_request_started_at.clear()
        self.archive_preview_request_phase_timings.clear()
        self.archive_preview_request_sources.clear()
        self.pending_archive_preview_request = None
        self.scheduled_archive_preview_request = None
        self.archive_preview_debounce_timer.stop()
        self._stop_archive_native_preview_prefetch()
        if self.archive_preview_worker is not None:
            self.archive_preview_worker.stop()
        self._stop_archive_preview_loading_indicator(success=None)
        self.archive_preview_texture_upgrade_pending = False
        self.archive_preview_texture_upgrade_package_path = ""
        self.current_archive_preview_result = None
        self.archive_preview_requested_loose = False
        self.archive_preview_showing_loose = False
        self._archive_preview_base_detail_text = str(message or "")
        self.archive_preview_title_label.setText("Select an archive file")
        # The empty preview below says it; a second line of the same words helps nobody.
        self.archive_preview_meta_label.clear()
        self.archive_preview_role_badge.clear()
        self.archive_preview_role_badge.setVisible(False)
        self._set_archive_preview_health_message("", visible=False)
        self._clear_archive_texture_reference_views()
        self.archive_preview_warning_badge.clear()
        self.archive_preview_warning_badge.setVisible(False)
        self.archive_preview_warning_label.clear()
        self.archive_preview_warning_label.setVisible(False)
        self.archive_preview_loose_toggle_button.setVisible(False)
        self.archive_preview_loose_toggle_button.setEnabled(False)
        self.archive_preview_label.clear_preview(message)
        self.archive_media_preview.clear_media(message)
        self._update_archive_model_action_controls(None)
        self.archive_preview_text_edit.clear()
        self.archive_preview_info_edit.setPlainText(message)
        self._refresh_archive_preview_details_text()
        self.archive_preview_stack.setCurrentWidget(self.archive_preview_scroll)
        self.archive_preview_tabs.setCurrentIndex(0)
        self._set_archive_preview_image_controls_enabled(False)

    def _show_archive_folder_preview(self, item: Optional[QTreeWidgetItem]) -> None:
        self.archive_preview_request_id += 1
        remote_bridge = getattr(self, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2:
            remote_bridge.cancel_preview_dependencies(clear_snapshot=True)
        self.archive_preview_cache_keys.clear()
        self.archive_preview_request_started_at.clear()
        self.archive_preview_request_phase_timings.clear()
        self.archive_preview_request_sources.clear()
        self.pending_archive_preview_request = None
        self.scheduled_archive_preview_request = None
        self.archive_preview_debounce_timer.stop()
        if self.archive_preview_worker is not None:
            self.archive_preview_worker.stop()
        self._deactivate_archive_model_renderers_for_non_model_preview()
        self._stop_archive_preview_loading_indicator(success=None)
        self.archive_preview_texture_upgrade_pending = False
        self.archive_preview_texture_upgrade_package_path = ""
        self.current_archive_preview_result = None
        self.archive_preview_requested_loose = False
        self.archive_preview_showing_loose = False
        item_kind = self._archive_tree_item_kind(item)
        item_value = self._archive_tree_item_value(item) if item is not None else ()
        folder_path = item.toolTip(0) if item is not None else ""
        if item_kind == "category":
            category = str(item_value or "")
            folder_entry_count = len(self._archive_category_entry_indexes().get(category, ()))
            total_original = 0
            total_stored = 0
            preview_subject = f"Category: {category or 'Unknown'}"
            preview_meta = f"Category | {folder_entry_count:,} entries"
            preview_role = "Category"
        else:
            folder_key = item_value if isinstance(item_value, tuple) else ()
            folder_entry_count, total_original, total_stored = self.archive_tree_folder_preview_stats.get(
                folder_key,
                (0, 0, 0),
            )
            preview_subject = f"Folder: {folder_path or '(root)'}"
            preview_meta = f"Folder | {folder_entry_count:,} entries"
            preview_role = "Folder"
        preview_text = "\n".join(
            [
                preview_subject,
                f"Entries: {folder_entry_count:,}",
                (
                    f"Total original size: {format_byte_size(total_original)}"
                    if item_kind != "category"
                    else "Rows load on demand through the virtual archive model."
                ),
                (
                    f"Total stored size: {format_byte_size(total_stored)}"
                    if item_kind != "category"
                    else "Use filters to narrow very large categories before expanding."
                ),
                "",
                "Select a file to preview its contents.",
            ]
        )
        self.archive_preview_title_label.setText(item.text(0) if item is not None else "Select an archive file")
        self.archive_preview_meta_label.setText(preview_meta)
        self.archive_preview_role_badge.setText(preview_role)
        self.archive_preview_role_badge.setVisible(True)
        self._set_archive_preview_health_message(
            f"{preview_role} summary | Select a file for asset relationships.",
            visible=True,
        )
        self.archive_preview_warning_badge.clear()
        self.archive_preview_warning_badge.setVisible(False)
        self.archive_preview_warning_label.clear()
        self.archive_preview_warning_label.setVisible(False)
        self.archive_preview_loose_toggle_button.setVisible(False)
        self.archive_preview_loose_toggle_button.setEnabled(False)
        self._populate_archive_texture_reference_list(())
        self.archive_preview_info_edit.setPlainText(preview_text)
        self._set_archive_preview_base_detail_text(preview_text, include_current_model_debug=False)
        self.archive_preview_stack.setCurrentWidget(self.archive_preview_info_edit)
        self.archive_preview_tabs.setCurrentIndex(0)
        self.archive_preview_label.clear_preview("Select a file to preview it here.")
        self.archive_media_preview.clear_media("Select a file to preview it here.")
        if self._archive_model_renderer_backend() == ARCHIVE_MODEL_RENDERER_D3D11:
            self._clear_archive_isolated_renderer_surface_for_request()
        self._update_archive_model_action_controls(None)
        self._set_archive_preview_image_controls_enabled(False)

    def _update_archive_preview_warning_controls(
        self,
        *,
        badge_text: str,
        warning_text: str,
        can_toggle_loose: bool,
    ) -> None:
        self.archive_preview_warning_badge.setText(badge_text)
        self.archive_preview_warning_badge.setVisible(bool(badge_text))
        self.archive_preview_warning_label.setText(warning_text)
        self.archive_preview_warning_label.setVisible(bool(warning_text))
        self.archive_preview_loose_toggle_button.setText(
            "Archive File" if self.archive_preview_showing_loose else "Loose File"
        )
        self.archive_preview_loose_toggle_button.setVisible(bool(can_toggle_loose))
        self.archive_preview_loose_toggle_button.setEnabled(bool(can_toggle_loose and not self.shell._shutting_down))

    def _archive_model_preview_supports_textures(self, preview_model: Optional[object]) -> bool:
        if preview_model is None:
            return False
        meshes = getattr(preview_model, "meshes", None)
        if not meshes:
            return False
        for mesh in meshes:
            positions = list(getattr(mesh, "positions", []) or [])
            texture_coordinates = list(getattr(mesh, "texture_coordinates", []) or [])
            has_texture_reference = bool(
                str(getattr(mesh, "preview_texture_path", "") or "").strip()
                or getattr(mesh, "preview_texture_image", None) is not None
            )
            if positions and len(texture_coordinates) == len(positions) and has_texture_reference:
                return True
        return False
