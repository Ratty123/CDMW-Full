"""The Atmosphere & Weather studio's Approximate preview: a tone curve and a graded image.

Both are explicitly approximate (see :mod:`cdmw.domain.atmosphere.tone_curves`):
the shipped and the edited settings go through the same published curves side
by side, so the preview shows the direction of an edit, never the game's look.

The graded images are computed on a one-thread pool owned by the widget. Each
request carries an id; a newer request clears queued work first and a late
result whose id is stale is dropped. ``QImage`` is built on the worker, the
``QPixmap`` only here on the UI thread. Closing the widget clears the queue and
waits briefly for the one job that may be running (each takes milliseconds).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QPointF, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.atmosphere import tone_curves

APPROXIMATE_NOTE = ("Approximate: published ACES, Hable and GT curves and a simple grade, applied to a "
                    "gradient or a screenshot. It shows the direction of a change only; it does not show "
                    "sky, fog, clouds, ocean or the game's own pipeline.")
_MAX_WIDTH = 480


def gradient_ramp(width: int = 384, height: int = 96):
    """A built-in test image: a grey ramp over colour ramps (numpy array, uint8 RGB)."""

    import numpy as np

    x = np.linspace(0.0, 1.0, width, dtype=np.float32)
    rows = []
    for tint in ((1, 1, 1), (1, 0.35, 0.25), (0.3, 0.8, 0.35), (0.3, 0.45, 1.0), (1.0, 0.85, 0.45)):
        band = np.stack([x * tint[0], x * tint[1], x * tint[2]], axis=-1)
        rows.append(np.repeat(band[None, :, :], max(1, height // 5), axis=0))
    image = np.concatenate(rows, axis=0)
    return (np.clip(image, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


def grade_array(grade: tone_curves.Grade, rgb):
    """Apply the approximate grade to an RGB uint8 array (numpy), returning uint8."""

    import numpy as np

    luts = [np.asarray(tone_curves.channel_lut(grade, channel), dtype=np.float32) for channel in range(3)]
    out = np.stack([luts[channel][rgb[..., channel]] for channel in range(3)], axis=-1)
    if grade.saturation != 1.0:
        luma = out @ np.asarray((0.2126, 0.7152, 0.0722), dtype=np.float32)
        out = luma[..., None] + (out - luma[..., None]) * float(grade.saturation)
    return (np.clip(out, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


def array_to_image(rgb) -> QImage:
    import numpy as np

    data = np.ascontiguousarray(rgb)
    height, width = data.shape[:2]
    return QImage(data.data, width, height, 3 * width, QImage.Format.Format_RGB888).copy()


def image_to_array(image: QImage):
    import numpy as np

    converted = image.convertToFormat(QImage.Format.Format_RGB888)
    width, height = converted.width(), converted.height()
    stride = converted.bytesPerLine()
    buffer = np.frombuffer(converted.constBits(), dtype=np.uint8, count=stride * height)
    return buffer.reshape(height, stride)[:, : width * 3].reshape(height, width, 3).copy()


@dataclass(frozen=True)
class PreviewRequest:
    request_id: int
    source: object  # numpy RGB array, or a screenshot path to load
    shipped: tone_curves.Grade
    edited: tone_curves.Grade


class _Signals(QObject):
    done = Signal(int, object, object, object, str)  # id, shipped QImage, edited QImage, source array, error


class _PreviewJob(QRunnable):
    def __init__(self, request: PreviewRequest, signals: _Signals) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._request = request
        self._signals = signals

    def run(self) -> None:  # noqa: D401 - worker thread
        request = self._request
        try:
            source = request.source
            if isinstance(source, str):
                image = QImage(source)
                if image.isNull():
                    raise ValueError(f"{Path(source).name} could not be read as an image.")
                if image.width() > _MAX_WIDTH:
                    image = image.scaledToWidth(_MAX_WIDTH, Qt.TransformationMode.SmoothTransformation)
                source = image_to_array(image)
            shipped = array_to_image(grade_array(request.shipped, source))
            edited = array_to_image(grade_array(request.edited, source))
            self._signals.done.emit(request.request_id, shipped, edited, source, "")
        except Exception as exc:  # noqa: BLE001 - reported to the page, never raised into Qt
            self._signals.done.emit(request.request_id, None, None, None, str(exc))


class CurvePlot(QWidget):
    """The shipped and the edited curve, scene value 0-8 against display value 0-1."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("atmosphereCurvePlot")
        self.setMinimumSize(QSize(220, 140))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.shipped: tuple[tuple[float, float], ...] = ()
        self.edited: tuple[tuple[float, float], ...] = ()

    def set_curves(self, shipped, edited) -> None:
        self.shipped, self.edited = tuple(shipped), tuple(edited)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(28, 8, -8, -20)
        text = self.palette().color(self.foregroundRole())
        grid = QColor(text)
        grid.setAlpha(50)
        painter.setPen(QPen(grid, 1))
        for step in range(5):
            y = rect.bottom() - rect.height() * step / 4
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        painter.setPen(QPen(text, 1))
        painter.drawRect(rect)
        painter.drawText(2, rect.top() + 10, "1")
        painter.drawText(2, rect.bottom(), "0")
        painter.drawText(rect.right() - 8, rect.bottom() + 16, "8")

        def _path(points):
            path = QPainterPath()
            for index, (x, y) in enumerate(points):
                point = QPointF(rect.left() + rect.width() * x / 8.0, rect.bottom() - rect.height() * y)
                path.moveTo(point) if index == 0 else path.lineTo(point)
            return path

        if self.shipped:
            pen = QPen(grid.lighter(160), 2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawPath(_path(self.shipped))
        if self.edited:
            painter.setPen(QPen(QColor(230, 150, 60), 2))
            painter.drawPath(_path(self.edited))
        painter.end()


class TonePreview(QWidget):
    """Curve plot plus shipped/edited images; call :meth:`set_grades` when values change."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("atmospherePreview")
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        # Parentless on purpose: a job may still hold it while the widget is being deleted, and
        # emitting on a deleted child would crash. The pool (a child) waits for its job on deletion.
        self._signals = _Signals()
        self._signals.done.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._request_id = 0
        self._source: object = None  # numpy array once known
        self._screenshot = ""
        self._shipped_values: dict = {}
        self._edited_values: dict = {}
        self.last_error = ""
        self.completed_requests = 0

        badge = QLabel("Approximate preview")
        badge.setObjectName("atmospherePreviewBadge")
        badge.setStyleSheet("QLabel { font-weight: 600; color: #d08a2a; }")
        note = QLabel(APPROXIMATE_NOTE)
        note.setWordWrap(True)
        self.curve_choice = QComboBox()
        self.curve_choice.setObjectName("atmosphereCurveChoice")
        for key, label in tone_curves.CURVES:
            self.curve_choice.addItem(label, key)
        self.curve_choice.currentIndexChanged.connect(lambda _index: self.refresh())
        self.plot = CurvePlot()
        self.shipped_label = QLabel()
        self.shipped_label.setObjectName("atmospherePreviewShipped")
        self.edited_label = QLabel()
        self.edited_label.setObjectName("atmospherePreviewEdited")
        for label in (self.shipped_label, self.edited_label):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumHeight(96)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        load = QPushButton("Load Screenshot...")
        load.setObjectName("atmosphereLoadScreenshot")
        load.setToolTip("Grade an in-game screenshot instead of the built-in gradient. It is only read.")
        load.clicked.connect(self._choose_screenshot)
        ramp = QPushButton("Use Gradient")
        ramp.clicked.connect(self.use_gradient)

        top = QHBoxLayout()
        top.addWidget(badge)
        top.addStretch(1)
        top.addWidget(QLabel("Curve:"))
        top.addWidget(self.curve_choice)
        buttons = QHBoxLayout()
        buttons.addWidget(load)
        buttons.addWidget(ramp)
        buttons.addStretch(1)
        images = QHBoxLayout()
        for title, label in (("Shipped", self.shipped_label), ("Edited", self.edited_label)):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            column.addWidget(label, 1)
            images.addLayout(column, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(note)
        layout.addWidget(self.plot, 1)
        layout.addLayout(images, 1)
        layout.addLayout(buttons)
        layout.addWidget(self.status)

    @property
    def curve(self) -> str:
        return str(self.curve_choice.currentData() or tone_curves.ACES)

    def set_values(self, shipped: dict, edited: dict) -> None:
        """The selected preset's values, shipped and with edits (``key -> value``)."""

        self._shipped_values = dict(shipped)
        self._edited_values = dict(edited)
        self.refresh()

    def grades(self) -> tuple[tone_curves.Grade, tone_curves.Grade]:
        return (tone_curves.grade_from_values(self._shipped_values, self.curve),
                tone_curves.grade_from_values(self._edited_values, self.curve))

    def refresh(self) -> None:
        shipped, edited = self.grades()
        self.plot.set_curves(tone_curves.curve_points(shipped.curve, shipped.params, count=96),
                             tone_curves.curve_points(edited.curve, edited.params, count=96))
        source = self._screenshot or self._source
        if source is None:
            source = gradient_ramp()
            self._source = source
        self._submit(source, shipped, edited)

    def use_gradient(self) -> None:
        self._screenshot = ""
        self._source = gradient_ramp()
        self.status.setText("")
        self.refresh()

    def load_screenshot(self, path: str) -> None:
        self._screenshot = str(path)
        self.status.setText("Reading the screenshot…")
        self.refresh()

    def _choose_screenshot(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Load Screenshot", "",
                                                    "Images (*.png *.jpg *.jpeg *.bmp)")
        if path:
            self.load_screenshot(path)

    def _submit(self, source, shipped, edited) -> None:
        self._request_id += 1
        self._pool.clear()  # queued, not yet started: obsolete now
        self._pool.start(_PreviewJob(PreviewRequest(self._request_id, source, shipped, edited), self._signals))

    def _finished(self, request_id: int, shipped, edited, source, error: str) -> None:
        if request_id != self._request_id:
            return  # a newer request superseded this one
        self.completed_requests += 1
        if error:
            self.last_error = error
            self.status.setText(error)
            if self._screenshot:
                self._screenshot = ""
            return
        if self._screenshot and source is not None:
            # Keep the decoded screenshot so later edits skip reading the file again.
            self._source = source
            self._screenshot = ""
            self.status.setText("")
        self.last_error = ""
        self.shipped_label.setPixmap(QPixmap.fromImage(shipped))
        self.edited_label.setPixmap(QPixmap.fromImage(edited))

    def wait_idle(self, msecs: int = 2000) -> bool:
        return self._pool.waitForDone(msecs)

    def shutdown(self) -> None:
        """Drop queued work and wait for the running job (milliseconds); late results are ignored."""
        self._request_id += 1
        self._pool.clear()
        self._pool.waitForDone(2000)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt
        self.shutdown()
        super().closeEvent(event)


__all__ = ["APPROXIMATE_NOTE", "CurvePlot", "TonePreview", "array_to_image", "grade_array", "gradient_ramp",
           "image_to_array"]
