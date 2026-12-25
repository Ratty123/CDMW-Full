"""What the empty file list of Browse Archives says, and the button for the next step."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QTimer
from shiboken6 import isValid

from cdmw.ui.empty_states import ActionEmptyState

ARCHIVE_NOT_SCANNED_TEXT = "Scan the game to list its files here."
ARCHIVE_NO_MATCH_TEXT = "No file matches the search and the filters."


class ArchiveListEmptyState(QObject):
    """Stands over the list while it has no rows; the list itself stays as it is.

    The rows arrive from another process, so the state is read again a moment
    after every repaint of the list rather than from one of its many signals.
    """

    def __init__(self, archive) -> None:
        self._archive = archive
        self._tree = archive.archive_tree
        super().__init__(self._tree)
        self._shown = ""
        self.panel = ActionEmptyState(ARCHIVE_NOT_SCANNED_TEXT, "Scan", run=archive.scan_archives,
                                      parent=self._tree.viewport())
        self.panel.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.refresh)
        self._tree.viewport().installEventFilter(self)

    def state(self) -> str:
        """"scan", "no match", or "" while there are rows or the files are being read."""

        archive = self._archive
        if archive.archive_remote_query_pending or self._tree.topLevelItemCount() > 0:
            return ""
        bridge = archive.archive_remote_bridge
        loaded = bool(archive.archive_entries) or (bridge is not None and bridge.current_session is not None)
        if not loaded:
            return "scan"
        return "" if archive.archive_remote_total_matches or archive.archive_filtered_entries else "no match"

    def refresh(self) -> None:
        if not isValid(self._tree):
            return
        state = self.state()
        if state != self._shown:
            self._shown = state
            if state == "scan":
                self.panel.set_state(ARCHIVE_NOT_SCANNED_TEXT, "Scan", run=self._archive.scan_archives)
            elif state:
                self.panel.set_state(ARCHIVE_NO_MATCH_TEXT, "Clear Filters", run=self._archive._clear_archive_filters)
        self._fill()
        self.panel.setVisible(bool(state))

    def _fill(self) -> None:
        area = self._tree.viewport().rect()
        if self.panel.geometry() != area:
            self.panel.setGeometry(area)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        kind = event.type()
        if kind == QEvent.Type.Resize:
            self._fill()
        if kind in (QEvent.Type.Resize, QEvent.Type.Paint, QEvent.Type.Show) and not self._timer.isActive():
            self._timer.start()
        return False


__all__ = ["ARCHIVE_NOT_SCANNED_TEXT", "ARCHIVE_NO_MATCH_TEXT", "ArchiveListEmptyState"]
