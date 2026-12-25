"""A line of short facts: each one stays whole, and a coloured dot says how it is."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy, QWidget

GOOD, PARTLY, BAD, PLAIN, QUIET = "good", "partly", "bad", "plain", "quiet"
SEPARATOR = "  |  "

_DOT = 6
_DOT_GAP = 6
_FACT_GAP = 14
_ROW_GAP = 3


def fact_color(tone: str) -> QColor:
    """The active theme's colour for a dot, or for the text of a ``plain`` or ``quiet`` fact."""

    from cdmw.ui.themes import get_theme
    from cdmw.ui.unified_style import good_color

    app = QApplication.instance()
    theme = get_theme(str((app.property("_cdmw_theme_key") if app is not None else "") or ""))
    if tone == GOOD:
        return QColor(good_color(theme))
    return QColor(theme[{PARTLY: "warning_text", BAD: "error", PLAIN: "text"}.get(tone, "text_muted")])


class FactsLabel(QLabel):
    """A label whose text is facts parted by ``|``.

    ``text()`` stays the plain line, for translation, copying and AI tools. Without tones the
    first facts are in the normal text colour and the rest are quiet. A line without ``|``, and
    one marked ``attention`` or ``working``, is an ordinary label.
    """

    def __init__(self, *, plain_first: int = 2, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self._tones: tuple[str, ...] = ()
        self._plain_first = plain_first
        self.setWordWrap(True)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def set_facts(self, facts: Sequence[tuple[str, str]]) -> None:
        """Show ``(text, tone)`` pairs."""

        self._tones = tuple(tone for _text, tone in facts)
        self.setText(SEPARATOR.join(text for text, _tone in facts))
        self.update()

    def set_message(self, text: str) -> None:
        """Show an ordinary sentence."""

        self._tones = ()
        self.setText(text)

    def facts(self) -> list[tuple[str, str]]:
        """What the label draws, or nothing when it is an ordinary label now."""

        if self.property("attention") or self.property("working"):
            return []
        texts = [part.strip() for part in self.text().split("|") if part.strip()]
        if len(texts) == len(self._tones):
            return list(zip(texts, self._tones))
        if len(texts) < 2:
            return []
        return [(text, PLAIN if at < self._plain_first else QUIET) for at, text in enumerate(texts)]

    def _places(self, width: int) -> list[tuple[QRect, str, str]]:
        metrics = self.fontMetrics()
        height = metrics.height()
        x = y = 0
        places = []
        for text, tone in self.facts():
            needed = metrics.horizontalAdvance(text) + (0 if tone in (PLAIN, QUIET) else _DOT + _DOT_GAP)
            if x and x + needed > width:
                x, y = 0, y + height + _ROW_GAP
            places.append((QRect(x, y, min(needed, max(1, width)), height), text, tone))
            x += needed + _FACT_GAP
        return places

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt override
        if not self.text():
            return 0
        places = self._places(width)
        return places[-1][0].bottom() + 1 if places else super().heightForWidth(width)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        if not self.text():
            return QSize(0, 0)
        places = self._places(1 << 20)
        return QSize(places[-1][0].right() + 1, places[-1][0].height()) if places else super().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        if not self.text():
            return QSize(0, 0)
        return QSize(60, self.fontMetrics().height()) if self.facts() else super().minimumSizeHint()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        places = self._places(self.width())
        if not places:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            metrics = self.fontMetrics()
            for rect, text, tone in places:
                if tone not in (PLAIN, QUIET):
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(fact_color(tone))
                    painter.drawEllipse(QPointF(rect.x() + _DOT / 2, rect.center().y() + 0.5), _DOT / 2, _DOT / 2)
                    rect = rect.adjusted(_DOT + _DOT_GAP, 0, 0, 0)
                painter.setPen(fact_color(QUIET if tone == QUIET else PLAIN))
                shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width() + 1)
                painter.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), shown)
        finally:
            painter.end()


__all__ = ["BAD", "FactsLabel", "GOOD", "PARTLY", "PLAIN", "QUIET", "SEPARATOR", "fact_color"]
