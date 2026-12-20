"""Advisory text shared by the chart editor, combat timeline and blend space editor."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from cdmw.services.action_chart_timing import BlendWindow, phase_end
from cdmw.services.active_ui_translation import translate_active_ui_text

from .background import LatestTask


def timing_advice(window: BlendWindow, mapped: float | None) -> str:
    lines = []
    for issue in window.mismatches(mapped):
        if issue == "stall":
            text = translate_active_ui_text("Chart end exceeds clip 0’s final phase. The move may stall.")
        elif issue == "cutoff":
            text = translate_active_ui_text("Chart end precedes clip 0’s final phase. The move may end early.")
        else:
            text = translate_active_ui_text("Speed windows end before the chart. The tail may play at normal speed.")
        limit = window.speed_end if issue == "speed" else mapped
        lines.append(f"{text} ({window.end:.4f} s / {limit:.4f} s)")
    return "\n".join(lines)


class BlendTimingLabel(QLabel):
    """Read only the selected blend. Re-evaluate pending edits without repeating archive reads."""

    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setObjectName("HintLabel")
        self.setWordWrap(True)
        self.hide()
        self._task = LatestTask(self)
        self._task.setObjectName("blend_timing")
        self._task.ready.connect(self._loaded)
        self._window = None
        self._marks = ()
        self._edits = ()
        self._unavailable = False

    def shutdown(self):
        self._task.shutdown()

    def set_window(self, window: BlendWindow | None, reader=None, edits=()):
        """The host captures its archive state on the GUI thread and hands back a worker job."""
        previous = self._window
        self._window = window
        self._edits = edits
        if window is None or previous is None or window.path != previous.path:
            self._task.cancel()
            self._marks = ()
            self._unavailable = False
            if window is not None and callable(reader):
                job = reader(window.path)

                def work(cancelled, _progress):
                    from .motionblending import decode

                    data = job()
                    if not data or cancelled():
                        return ()
                    space = decode(data, path=window.path)
                    return space.phases[0] if space.phases and space.clips else ()

                self._task.submit(work)
        self._refresh()

    def _loaded(self, marks, error):
        self._marks = () if error else (marks or ())
        self._unavailable = len(self._marks) < 2
        self._refresh()

    def _refresh(self):
        text = ""
        if self._window is not None:
            mapped = phase_end(self._marks, self._edits)
            text = timing_advice(self._window, mapped)
            if self._unavailable:
                text = "\n".join(filter(None, (text, translate_active_ui_text("Could not check blend phases."))))
        self.setText(text)
        self.setVisible(bool(text))
