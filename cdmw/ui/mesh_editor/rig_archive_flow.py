"""GUI-thread choice of a game archive file for the Rig page: a .paa clip or a donor PAC.

The Rig page's "From Game Archives..." buttons send their command with ``source: "archive"``.
Before the worker runs, CDMW asks here, with the same archive picker Cloth's collision input
uses, and hands the worker only the picker's own catalogue entry and prepared copy
(``_archive_entry``, ``_archive_prepared``). The helper never names an archive path. An AI
connection names the file instead (``cdmw.mcp.mesh_archive_choice``); its prepared choice is
taken here in place of the picker.
"""

from __future__ import annotations

from PySide6.QtWidgets import QDialog

from cdmw.ui.shell.tab_registry import DetachedToolWindow

#: command -> (extension, size limit, picker title, picker hint)
RIG_ARCHIVE_PICKS = {
    "rig_clip_load": (".paa", 64 * 1024 * 1024, "Choose a .paa clip from the game archives",
                      "Search the game archives by name or path. The clip plays on this rig to test its "
                      "weights; nothing is saved."),
    "rig_transfer_reference_weights": (".pac", 64 * 1024 * 1024, "Choose a donor PAC from the game archives",
                                       "Search the game archives by name or path. Its skin weights are copied "
                                       "onto the selection from its nearest surface; it must use this mesh's "
                                       "skeleton."),
}


def picks_rig_archive_file(event) -> bool:
    return (str(event.get("command", "")) in RIG_ARCHIVE_PICKS
            and dict(event.get("arguments") or {}).get("source") == "archive")


def prepare_rig_archive_event(tab, session, event):
    """The event with the chosen archive file's entry and prepared copy, or a refusal (cancel included)."""

    command = str(event.get("command", ""))
    args = dict(event.get("arguments") or {})
    extension, limit, title, hint = RIG_ARCHIVE_PICKS[command]
    owner = tab.window()
    if isinstance(owner, DetachedToolWindow):
        owner = owner.owner
    service = getattr(getattr(owner, "archive", None), "archive_catalogue_service", None)
    catalogue_session = getattr(service, "current_session", None)
    from cdmw.ui.mesh_editor.host_archive_choice import take

    offered = take(tab, command)
    if offered is not None:
        return {**event, "arguments": {**args, **offered.arguments_for(tab, offered.role)}}
    if catalogue_session is None:
        raise ValueError("Load the game archives in Browse Archives first.")
    from cdmw.ui.replace_assistant.archive_picker import RemoteArchiveOriginalDialog

    target = tab._current_target_entry()
    picker = RemoteArchiveOriginalDialog(
        service, catalogue_session, initial_filter="", parent=owner, extensions=(extension,), title=title,
        hint=hint, prepare_selection=True, maximum_bytes=limit,
    )
    tab._rig_archive_picker = picker
    try:
        if picker.exec() != QDialog.Accepted or picker.selected_entry is None or picker.selected_prepared is None:
            raise ValueError("Archive selection cancelled; nothing changed.")
        if (tab.standalone_rust_authoring_session is not session or tab.standalone_rust_closing
                or service.current_session is not catalogue_session
                or getattr(tab._current_target_entry(), "identity", None) != getattr(target, "identity", None)):
            raise ValueError("The edit session or game archives changed during the archive selection.")
        return {**event, "arguments": {**args, "source": "archive", "_archive_entry": picker.selected_entry,
                                        "_archive_prepared": picker.selected_prepared}}
    finally:
        tab._rig_archive_picker = None
        picker.reject()
        picker.deleteLater()


__all__ = ["RIG_ARCHIVE_PICKS", "picks_rig_archive_file", "prepare_rig_archive_event"]
