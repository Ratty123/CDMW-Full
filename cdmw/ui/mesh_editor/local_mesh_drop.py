"""Centralized drag-and-drop classification and routing for Mesh Editor."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QObject, QThreadPool, QUrl, Signal, Slot
from PySide6.QtWidgets import QDialog, QWidget

from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.modding.mesh_obj_importer import roundtrip_companion_path
from cdmw.services.mesh_export_support import editable_package_mesh_in_folder
from cdmw.services.mesh_saved_work_service import folder_model_files
from cdmw.ui.mesh_editor.documents import MAX_OPEN_DOCUMENTS
from cdmw.ui.mesh_editor.local_mesh_open import (
    cancel_folder_scan,
    cancel_pending_local_mesh_open,
    open_local_mesh_file,
)

NATIVE_MESH_SUFFIXES = frozenset(ARCHIVE_MESH_EXTENSIONS)
INTERCHANGE_MESH_SUFFIXES = frozenset({".glb", ".gltf", ".fbx", ".obj", ".dae"})
ANIMATION_SUFFIXES = frozenset({".paa"})
TEXTURE_SUFFIXES = frozenset({".dds", ".png", ".tga", ".jpg", ".jpeg", ".bmp", ".webp"})
_ROUNDTRIP_COMPANION_SUFFIXES = frozenset({".glb", ".fbx", ".obj"})


def drop_urls_to_paths(urls: Sequence[QUrl] | None) -> tuple[Path, ...]:
    """Extract existing local filesystem paths from dropped Qt ``QUrl`` items."""

    resolved: list[Path] = []
    seen: set[str] = set()
    for url in urls or ():
        if not isinstance(url, QUrl) or not url.isLocalFile():
            continue
        raw = str(url.toLocalFile() or "").strip()
        if not raw:
            continue
        candidate = Path(raw)
        if candidate.is_symlink() or not candidate.exists():
            continue
        key = str(candidate).casefold()
        if key in seen:
            continue
        seen.add(key)
        resolved.append(candidate)
    return tuple(resolved)


def can_accept_drop_urls(urls: Sequence[QUrl] | None) -> bool:
    """True when at least one dropped URL points to an existing local file or folder."""

    return bool(drop_urls_to_paths(urls))


def _set_status(shell: object, tab: object, message: str, *, error: bool = False) -> None:
    shell_status = getattr(shell, "set_status_message", None)
    if callable(shell_status):
        shell_status(message, error=error, tool_key="mesh_editor")
        return
    signal = getattr(tab, "status_message_requested", None)
    if signal is not None and hasattr(signal, "emit"):
        signal.emit(message, error)


def _active_document(tab: object):
    return getattr(tab, "active", tab)


def _has_active_rust_session(doc: object) -> bool:
    return bool(
        getattr(doc, "standalone_rust_ready", False)
        and getattr(doc, "standalone_rust_authoring_session", None) is not None
    )


def _send_rust_cdmw_command(doc: object, command: str, arguments: dict[str, object]) -> bool:
    builder = getattr(doc, "_rust_host_message", None)
    sender = getattr(doc, "_send_rust_message", None)
    if not callable(builder) or not callable(sender):
        return False
    message = builder("cdmw_command", request_id=0, extra={"command": command, "arguments": dict(arguments)})
    return bool(sender(message))


class _FolderScan(QObject):
    finished = Signal(object, str)

    def __init__(self, shell, tab, doc, folder):
        super().__init__(shell if isinstance(shell, QObject) else None)
        self.shell, self.tab, self.doc, self.folder = shell, tab, doc, folder
        self.stop = threading.Event()
        self.finished.connect(self._publish)

    def run(self):
        try:
            mesh = editable_package_mesh_in_folder(self.folder)
            package = mesh is not None and roundtrip_companion_path(mesh) is not None
            paths = None if package else folder_model_files(self.folder, stop_event=self.stop)
            error = ""
        except Exception as exc:
            paths, error = {}, str(exc) or type(exc).__name__
        if not self.stop.is_set():
            try:
                self.finished.emit(paths, error)
            except RuntimeError:
                pass  # The shell was destroyed.

    @Slot(object, str)
    def _publish(self, paths, error):
        try:
            if (self.stop.is_set() or getattr(self.shell, "_mesh_folder_scan", None) is not self
                    or getattr(self.shell, "_shutting_down", False) or _active_document(self.tab) is not self.doc):
                return
            if error:
                _set_status(self.shell, self.tab, error, error=True)
                return
            _open_folder_selection(self.shell, self.tab, self.doc, self.folder, paths, self.stop)
        finally:
            if getattr(self.shell, "_mesh_folder_scan", None) is self:
                self.shell._mesh_folder_scan = None
                self.deleteLater()


def _handle_dropped_folder(shell, tab, doc, folder: Path) -> bool:
    cancel_pending_local_mesh_open(shell)
    scan = _FolderScan(shell, tab, doc, folder)
    shell._mesh_folder_scan = scan
    _set_status(shell, tab, f"Scanning {folder.name} for meshes...")
    QThreadPool.globalInstance().start(scan.run)
    return True


def _open_folder_selection(shell, tab, doc, folder, paths, stop) -> bool:
    if paths is None:
        if _has_active_rust_session(doc):
            if _send_rust_cdmw_command(doc, "import_editable_package", {"path": str(folder)}):
                _set_status(shell, tab, f"Importing edited package from {folder.name}...")
                return True
        elif getattr(doc, "standalone_controller", None) is not None:
            importer = getattr(doc, "_start_standalone_edited_package_import", None)
            if callable(importer):
                return bool(importer(folder))
        _set_status(shell, tab, f"Open the target mesh first before dropping edited package '{folder.name}'.", error=True)
        return False

    model_rel_paths = tuple(paths)
    if not model_rel_paths:
        _set_status(
            shell,
            tab,
            f"Folder '{folder.name}' contains no .pac, .pam, .pamlod, or editable package files.",
            error=True,
        )
        return False
    if len(model_rel_paths) == 1:
        target_file = paths[model_rel_paths[0]]
        if target_file is not None:
            open_local_mesh_file(shell, target_file, mod_root=folder)
            return True
    parent_widget = tab if isinstance(tab, QWidget) else (shell if isinstance(shell, QWidget) else None)
    from cdmw.ui.mesh_editor.folder_model_picker import FolderModelPicker

    picker = FolderModelPicker(model_rel_paths, parent=parent_widget)
    try:
        if picker.exec() != QDialog.DialogCode.Accepted:
            return False
        chosen = picker.selected_paths()
    finally:
        picker.deleteLater()
    if stop.is_set() or _active_document(tab) is not doc:
        return False
    opened_any = False
    for index, rel_path in enumerate(chosen[:MAX_OPEN_DOCUMENTS]):
        candidate = paths.get(rel_path)
        if candidate is not None:
            open_local_mesh_file(
                shell,
                candidate,
                mod_root=folder,
                open_in_new_tab=index > 0,
                supersede_pending=(index == 0),
            )
            opened_any = True
    return opened_any


def _resolve_folder_model(folder: Path, virtual_rel: str) -> Path | None:
    """Compatibility lookup for a virtual path, never a basename guess."""
    key = virtual_rel.replace("\\", "/").strip("/").casefold()
    try:
        return next((file for path, file in folder_model_files(folder).items() if path.casefold() == key), None)
    except ValueError:
        return None


def _handle_dropped_interchange_mesh(shell: object, tab: object, doc: object, path: Path) -> bool:
    if path.suffix.casefold() in _ROUNDTRIP_COMPANION_SUFFIXES:
        try:
            companion = roundtrip_companion_path(path)
        except ValueError as exc:
            _set_status(shell, tab, str(exc), error=True)
            return False
        if companion is not None:
            if _has_active_rust_session(doc):
                if _send_rust_cdmw_command(doc, "import_editable_package", {"path": str(path)}):
                    _set_status(shell, tab, f"Importing round-trip package for {path.name}...")
                    return True
            elif getattr(doc, "standalone_controller", None) is not None:
                importer = getattr(doc, "_start_standalone_edited_package_import", None)
                if callable(importer):
                    return bool(importer(path))
            _set_status(
                shell,
                tab,
                f"Open the target mesh first before returning edited package '{path.name}'.",
                error=True,
            )
            return False

    if _has_active_rust_session(doc):
        from cdmw.ui.mesh_editor import replacement_flow

        replacement_flow.source_path_override = str(path)
        sent = False
        try:
            sent = bool(_send_rust_cdmw_command(doc, "replacement_choose", {"scope": "entire", "part_ids": []}))
            if sent:
                _set_status(shell, tab, f"Preparing replacement import for {path.name}...")
                return True
        finally:
            if not sent:
                replacement_flow.source_path_override = None

    _set_status(
        shell,
        tab,
        f"Open a target .pac, .pam, or .pamlod mesh first to import '{path.name}' as a replacement, "
        "or use Create New Item to make a new item from it.",
        error=True,
    )
    return False


def _handle_dropped_animation(shell: object, tab: object, doc: object, path: Path) -> bool:
    if _has_active_rust_session(doc) and getattr(doc, "standalone_source_skeleton", None) is not None:
        if _send_rust_cdmw_command(doc, "rig_clip_load", {"path": str(path)}):
            _set_status(shell, tab, f"Loading animation clip {path.name} on rig...")
            return True
    _set_status(
        shell,
        tab,
        f"Open a rigged .pac mesh with a resolved skeleton first before dropping '{path.name}' to preview it.",
        error=True,
    )
    return False


def _handle_dropped_texture(shell: object, tab: object, path: Path) -> bool:
    texture_tab = getattr(shell, "texture_editor_tab", None)
    opener = getattr(texture_tab, "open_source_path", None)
    if callable(opener):
        opener(path)
        activate = getattr(shell, "_activate_tool_widget", None)
        if callable(activate):
            activate(texture_tab)
        _set_status(shell, tab, f"Opened {path.name} in Textures > Edit.")
        return True
    _set_status(
        shell,
        tab,
        f"Open a texture from the Mesh Editor Textures panel (or Textures > Edit) to edit '{path.name}'.",
        error=True,
    )
    return False


def handle_mesh_editor_dropped_paths(
    shell: object,
    tab: object,
    raw_paths: Sequence[str | Path],
) -> bool:
    """Route dropped files or folders onto Mesh Editor to the right CDMW workflow."""

    paths: list[Path] = []
    seen: set[str] = set()
    for item in raw_paths or ():
        candidate = Path(item)
        if candidate.is_symlink() or not candidate.exists():
            continue
        key = str(candidate).casefold()
        if key not in seen:
            seen.add(key)
            paths.append(candidate)
    if not paths:
        return False

    cancel_folder_scan(shell)
    doc = _active_document(tab)
    native_meshes = [path for path in paths if path.is_file() and path.suffix.casefold() in NATIVE_MESH_SUFFIXES]
    if native_meshes:
        view = getattr(shell, "_mesh_documents", lambda: None)()
        existing_count = len(getattr(view, "documents", ()) or ()) if view is not None else 0
        available_slots = max(1, MAX_OPEN_DOCUMENTS - max(0, existing_count - 1))
        for index, mesh_file in enumerate(native_meshes[:available_slots]):
            open_local_mesh_file(
                shell,
                mesh_file,
                open_in_new_tab=index > 0,
                supersede_pending=index == 0,
            )
        if len(native_meshes) > available_slots:
            _set_status(
                shell,
                tab,
                f"Opened the first {available_slots} mesh files (maximum {MAX_OPEN_DOCUMENTS} tabs open at once).",
            )
        return True

    first = paths[0]
    if first.is_dir():
        return _handle_dropped_folder(shell, tab, doc, first)
    suffix = first.suffix.casefold()
    if suffix in INTERCHANGE_MESH_SUFFIXES:
        return _handle_dropped_interchange_mesh(shell, tab, doc, first)
    if suffix in ANIMATION_SUFFIXES:
        return _handle_dropped_animation(shell, tab, doc, first)
    if suffix in TEXTURE_SUFFIXES:
        return _handle_dropped_texture(shell, tab, first)

    _set_status(
        shell,
        tab,
        f"Unsupported dropped file '{first.name}'. Drop .pac, .pam, .pamlod, .glb, .gltf, .fbx, .obj, .dae, .paa, textures, or a mod folder.",
        error=True,
    )
    return False


__all__ = [
    "ANIMATION_SUFFIXES",
    "INTERCHANGE_MESH_SUFFIXES",
    "NATIVE_MESH_SUFFIXES",
    "TEXTURE_SUFFIXES",
    "can_accept_drop_urls",
    "drop_urls_to_paths",
    "handle_mesh_editor_dropped_paths",
]
