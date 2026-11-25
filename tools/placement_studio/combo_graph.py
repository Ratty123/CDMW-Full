"""The Combo Branch Graph (centre view: Viewport / Combo Graph / Split).

What is decoded: a chart's nodes, each owning a run of animations (node +0x54 first, +0xEE
count; they partition the animation list in every shipped chart), and the chart-wide
branchInstanceArray records. What is not: which node owns a branch record, and where a
branch leads. A search of every (first, count) slot pair of the node and 0x38 records found
none that partitions or covers the branch records in any shipped chart (2026-11-25). So the
graph draws nodes, no edges, and says how many branch records it cannot attribute. Choosing
a node selects its first move.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import QWidget

from cdmw.core.action_chart_binary import ActionChart, chart_record_count
from cdmw.services.active_ui_translation import translate_active_ui_text

NO_EDGES = ("Branches are not drawn: which node owns each of the chart's {count} branch records, and where "
            "it leads, is not decoded yet.")


@dataclass(frozen=True)
class GraphNode:
    index: int
    first_animation: int
    animation_count: int
    label: str


@dataclass(frozen=True)
class ComboGraphModel:
    nodes: tuple[GraphNode, ...]
    branch_records: int
    window_records: int

    @property
    def note(self) -> str:
        return NO_EDGES.format(count=self.branch_records)

    def node_of_animation(self, animation: int) -> Optional[GraphNode]:
        return next((node for node in self.nodes
                     if node.first_animation <= animation < node.first_animation + node.animation_count), None)


def graph_model(chart: ActionChart) -> ComboGraphModel:
    nodes = []
    for node in chart.nodes:
        label = f"Node {node.index}"
        if node.animation_count:
            clip = chart.clip_name(chart.animations[node.first_animation]).rsplit("/", 1)[-1].removesuffix(".paa")
            label = f"{node.index}: {clip}" + (f" (+{node.animation_count - 1})" if node.animation_count > 1 else "")
        nodes.append(GraphNode(node.index, node.first_animation, node.animation_count, label))
    return ComboGraphModel(tuple(nodes), chart_record_count(chart, "branchInstanceArray"),
                           chart_record_count(chart, "branchInstanceArray records (32 bytes)"))


class ComboGraph(QWidget):
    node_selected = Signal(object)

    BOX_W, BOX_H, GAP = 190, 26, 10

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("comboGraph")
        self._model: Optional[ComboGraphModel] = None
        self._selected: Optional[int] = None
        self.setMinimumSize(240, 160)

    def set_model(self, model: Optional[ComboGraphModel]) -> None:
        self._model = model
        self._selected = None
        self.update()

    def model(self) -> Optional[ComboGraphModel]:
        return self._model

    def select_animation(self, animation: int) -> None:
        node = self._model.node_of_animation(animation) if self._model else None
        self._selected = node.index if node else None
        self.update()

    def selected_node(self) -> Optional[int]:
        return self._selected

    def _columns(self) -> int:
        return max(1, int((self.width() - self.GAP) // (self.BOX_W + self.GAP)))

    def node_rect(self, position: int) -> QRectF:
        columns = self._columns()
        row, column = divmod(position, columns)
        return QRectF(self.GAP + column * (self.BOX_W + self.GAP), 34 + row * (self.BOX_H + self.GAP),
                      self.BOX_W, self.BOX_H)

    def node_at(self, point: QPointF) -> Optional[GraphNode]:
        if self._model is None:
            return None
        for position, node in enumerate(self._model.nodes):
            if self.node_rect(position).contains(point):
                return node
        return None

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        palette = self.palette()
        painter.fillRect(self.rect(), palette.color(QPalette.Base))
        painter.setPen(palette.color(QPalette.Text))
        if self._model is None:
            painter.drawText(self.rect(), Qt.AlignCenter, translate_active_ui_text("Open a set to see its nodes."))
            return
        painter.drawText(QRectF(8, 4, self.width() - 16, 26), Qt.AlignLeft | Qt.TextWordWrap,
                         translate_active_ui_text(self._model.note))
        for position, node in enumerate(self._model.nodes):
            rect = self.node_rect(position)
            if rect.top() > self.height():
                break
            selected = node.index == self._selected
            painter.fillRect(rect, palette.color(QPalette.Highlight if selected else QPalette.AlternateBase))
            painter.setPen(QPen(palette.color(QPalette.Mid), 1))
            painter.drawRect(rect)
            painter.setPen(palette.color(QPalette.HighlightedText if selected else QPalette.Text))
            painter.drawText(rect.adjusted(4, 0, -4, 0), Qt.AlignVCenter | Qt.AlignLeft,
                             painter.fontMetrics().elidedText(node.label, Qt.ElideRight, int(rect.width()) - 8))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        node = self.node_at(event.position())
        if node is not None:
            self._selected = node.index
            self.update()
            self.node_selected.emit(node)


__all__ = ["ComboGraph", "ComboGraphModel", "GraphNode", "NO_EDGES", "graph_model"]
