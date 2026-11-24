"""The current Live Link snapshot, for every widget that shows or acts on it.

One :class:`LiveLinkHub` per application, owned by it. The shell's
:class:`~cdmw.ui.live_link.controller.LiveLinkController` publishes into it; the header chip,
the drawer and each studio's "Pick from Game" button listen. A widget built before the
controller exists (a lazy studio) still finds the hub and the last snapshot.
"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QObject, Signal

from cdmw.services.live_link_service import LiveLinkSnapshot


class LiveLinkHub(QObject):
    snapshot_changed = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._snapshot = LiveLinkSnapshot("no_game_folder", "Choose the game folder first.")
        self.controller = None

    @property
    def snapshot(self) -> LiveLinkSnapshot:
        return self._snapshot

    def publish(self, snapshot: LiveLinkSnapshot) -> None:
        self._snapshot = snapshot
        self.snapshot_changed.emit(snapshot)


_hub: LiveLinkHub | None = None


def live_link_hub() -> LiveLinkHub:
    global _hub
    if _hub is None:
        _hub = LiveLinkHub(QCoreApplication.instance())
    return _hub


def _reset_for_tests() -> None:
    global _hub
    if _hub is not None:
        try:
            _hub.deleteLater()
        except RuntimeError:
            pass
    _hub = None
