"""What the Mesh Editor is opening, shown from the click until the mesh itself loads.

Finding a model's files and closing the mesh before it both come before the page that
says a mesh is loading. Beside the entry bar's buttons this shows them; while no mesh is
open the page itself does too.
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtWidgets import QLabel, QProgressBar, QWidget


class EntryProgress:
    """The entry bar's progress bar, with the status text beside it."""

    def __init__(self, tab, label: QLabel, parent: QWidget) -> None:
        self._tab = tab
        self._label = label
        self._covers_empty_state = False
        self.bar = QProgressBar(parent)
        self.bar.setObjectName("MeshEditorEntryProgress")
        self.bar.setTextVisible(False)
        self.bar.setFixedWidth(140)
        self.bar.setMaximumHeight(10)
        self.bar.setVisible(False)

    def show_step(self, text: str, done: int = 0, total: int = 0) -> None:
        """Say ``text``; with ``total`` the bar fills up, without it the bar keeps moving."""

        from cdmw.ui.mesh_editor.hair_flow import cancel_hair_entry_status_auto_clear

        cancel_hair_entry_status_auto_clear(self._tab)
        self._label.setText(text)
        self._label.setToolTip(text)
        self.bar.setRange(0, max(0, int(total)))
        self.bar.setValue(min(int(done), int(total)))
        self.bar.setVisible(True)
        empty_state = self._tab.empty_state
        if not empty_state.isHidden():
            self._covers_empty_state = True
            empty_state.setVisible(False)
        # The mesh before it has closed, and only its editor is still shutting down.
        waiting = isinstance(self._tab.archive_session_open_pending, Mapping) and self._tab.standalone_controller is None
        if self._covers_empty_state or waiting:
            self._tab.workspace_stack.setCurrentWidget(self._tab.standalone_workspace)
            self._tab.standalone_native_host_frame.show_loading(text)

    def clear(self) -> None:
        """The mesh is loading now, or is not opened after all."""

        self._covers_empty_state = False
        self.bar.setVisible(False)
        self._label.setToolTip("")

    def end(self, error: str = "") -> None:
        """Nothing opened here: show again what was shown before, and why."""

        if not error and self.bar.isHidden():
            return
        was_empty = self._covers_empty_state
        self.clear()
        if was_empty:
            self._tab.show_empty_state()
            if error:
                self._tab.empty_status_label.setText(error)
        else:
            self._label.setText(error)
            self._label.setToolTip(error)


def entry_progress(tab) -> EntryProgress | None:
    return getattr(tab, "entry_progress", None)


__all__ = ["EntryProgress", "entry_progress"]
