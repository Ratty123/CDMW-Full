"""Ask before closing CDMW would lose texture work that is not on disk."""

from __future__ import annotations

from PySide6.QtWidgets import QMessageBox

from cdmw.ui.shell.lazy_tool_tab import created_tool_widget
from cdmw.ui.texture_workflow.replacement_sources import unsaved_textures_question


def unsaved_texture_names(workspace: object) -> list[str]:
    names: list[str] = []
    editor = created_tool_widget(getattr(workspace, "editor_container", None))
    unsaved = getattr(editor, "unsaved_sessions", None)
    if callable(unsaved):
        names.extend(str(session.label) for session in unsaved())
    state = getattr(getattr(workspace, "_pbr_studio_widget", None), "state", None)
    if state is not None and state.has_unsaved_edits():
        paths = [path.name for path in state.source_paths.values()]
        names.append(f"PBR Studio: {paths[0]}" if paths else "PBR Studio")
    return names


def texture_edits_allow_close(window: object) -> bool:
    names = unsaved_texture_names(getattr(window, "textures", None))
    if not names:
        return True
    return QMessageBox.question(
        window, "Unsaved texture changes", unsaved_textures_question(names, "Close CDMW"),
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
    ) == QMessageBox.Yes
