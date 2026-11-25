"""The Combo Branch Graph (centre view: Viewport / Combo Graph / Split).

A chart's nodes each own a run of animations (node +0x54 first, +0xEE count) and a run of
branch records (node +0xE4 first, +0xE8 count); `decode_branch_graph` reads where those
records lead, the way the game's branch walker does (see "Branch graph" in
`cdmw/core/action_chart_binary.py`). An edge is drawn only when its target is a node of the
same chart: node hashes are unique within every shipped chart, so the file alone says where
the edge goes. Leads to nodes of other charts, and leads through branch sets found by hash,
depend on which charts the game loads together; they are counted per node, not drawn, as are
leads of the kinds the game's own target lookup skips (record flag 0x10 or 0x20, branch byte
+0x32), whose meaning is not known. A branch's second target (u32 +0x18) is drawn like the
first when it is a node of this chart. All counts are leads: a record that expands a set
leads once per branch it reaches. Choosing a node selects its first move; the selected node's edges are drawn (outgoing solid,
incoming dashed), with a count of the leads that are not drawn.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from cdmw.core.action_chart_binary import (
    LEAD_EXTERNAL_SET,
    LEAD_NO_TARGET,
    LEAD_OTHER_CHART,
    LEAD_SKIPPED_KIND,
    ActionChart,
    ActionChartError,
    chart_record_count,
    decode_branch_graph,
)
from cdmw.services.active_ui_translation import translate_active_ui_text

GRAPH_NOTE = ("{edges} branch leads reach nodes of this chart and are drawn for the selected node. {outside} "
              "lead to a node of another chart or through a branch set shared from one; the game resolves "
              "those by name hash among the charts it loads together, so they are counted, not drawn. "
              "{skipped} are of kinds the game's target lookup skips, which name no target node, and "
              "{none} name no target otherwise.")
NO_GRAPH = "Branches are not drawn: {reason}"


@dataclass(frozen=True)
class GraphNode:
    index: int
    first_animation: int
    animation_count: int
    label: str


@dataclass(frozen=True)
class GraphEdge:
    source: int
    target: int
    #: Branch records of the source that lead there (a record can repeat a target).
    records: tuple[int, ...]


@dataclass(frozen=True)
class ComboGraphModel:
    nodes: tuple[GraphNode, ...]
    branch_records: int
    window_records: int
    edges: tuple[GraphEdge, ...] = ()
    #: Leads drawn as edges (a record that expands a set can lead to several nodes).
    drawn_leads: int = 0
    #: node -> ((reason, count), ...) for leads that are not drawn.
    undrawn: tuple[tuple[int, tuple[tuple[str, int], ...]], ...] = ()
    #: Why no edges could be read (an unreadable branch section), else "".
    problem: str = ""

    def note_values(self) -> dict:
        totals = Counter()
        for _node, rows in self.undrawn:
            for reason, count in rows:
                totals[reason] += count
        return {"edges": self.drawn_leads, "outside": totals[LEAD_OTHER_CHART] + totals[LEAD_EXTERNAL_SET],
                "skipped": totals[LEAD_SKIPPED_KIND], "none": totals[LEAD_NO_TARGET]}

    @property
    def note(self) -> str:
        if self.problem:
            return NO_GRAPH.format(reason=self.problem)
        return GRAPH_NOTE.format(**self.note_values())

    def translated_note(self) -> str:
        if self.problem:
            return translate_active_ui_text(NO_GRAPH).format(reason=self.problem)
        return translate_active_ui_text(GRAPH_NOTE).format(**self.note_values())

    def node_of_animation(self, animation: int) -> Optional[GraphNode]:
        return next((node for node in self.nodes
                     if node.first_animation <= animation < node.first_animation + node.animation_count), None)

    def edges_from(self, node: int) -> tuple[GraphEdge, ...]:
        return tuple(edge for edge in self.edges if edge.source == node)

    def edges_to(self, node: int) -> tuple[GraphEdge, ...]:
        return tuple(edge for edge in self.edges if edge.target == node and edge.source != node)

    def undrawn_of(self, node: int) -> tuple[tuple[str, int], ...]:
        return next((rows for index, rows in self.undrawn if index == node), ())


def graph_model(chart: ActionChart, data: Optional[bytes] = None) -> ComboGraphModel:
    """Nodes, and with the chart's bytes the edges `decode_branch_graph` proves inside it."""

    nodes = []
    for node in chart.nodes:
        label = f"Node {node.index}"
        if node.animation_count:
            clip = chart.clip_name(chart.animations[node.first_animation]).rsplit("/", 1)[-1].removesuffix(".paa")
            label = f"{node.index}: {clip}" + (f" (+{node.animation_count - 1})" if node.animation_count > 1 else "")
        nodes.append(GraphNode(node.index, node.first_animation, node.animation_count, label))
    branches = chart_record_count(chart, "branchInstanceArray")
    windows = chart_record_count(chart, "branchInstanceArray records (32 bytes)")
    if data is None:
        return ComboGraphModel(tuple(nodes), branches, windows, problem="the chart's bytes were not given.")
    try:
        graph = decode_branch_graph(chart, data)
    except ActionChartError as exc:
        return ComboGraphModel(tuple(nodes), branches, windows, problem=f"{exc}.")
    edges: dict[tuple[int, int], list[int]] = {}
    undrawn = []
    drawn = 0
    for node in chart.nodes:
        missing = Counter()
        for lead in graph.leads(node.index):
            if lead.target_node >= 0:
                edges.setdefault((node.index, lead.target_node), []).append(lead.record)
                drawn += 1
            else:
                missing[lead.reason] += 1
        if missing:
            undrawn.append((node.index, tuple(sorted(missing.items()))))
    return ComboGraphModel(tuple(nodes), branches, windows,
                           tuple(GraphEdge(source, target, tuple(dict.fromkeys(records)))
                                 for (source, target), records in sorted(edges.items())),
                           drawn, tuple(undrawn))


class ComboGraph(QWidget):
    node_selected = Signal(object)

    BOX_W, BOX_H, GAP = 190, 26, 10
    HEADER = 48

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("comboGraph")
        self._model: Optional[ComboGraphModel] = None
        self._selected: Optional[int] = None
        self.setMinimumSize(240, 160)
        self.setToolTip(translate_active_ui_text(
            "The chart's nodes and, for the selected node, the branches that lead to other nodes of this "
            "chart (solid: from it, dashed: into it). What triggers a branch in game is not proven."))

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
        return QRectF(self.GAP + column * (self.BOX_W + self.GAP), self.HEADER + row * (self.BOX_H + self.GAP),
                      self.BOX_W, self.BOX_H)

    def node_at(self, point: QPointF) -> Optional[GraphNode]:
        if self._model is None:
            return None
        for position, node in enumerate(self._model.nodes):
            if self.node_rect(position).contains(point):
                return node
        return None

    def _position(self, node: int) -> int:
        return next((i for i, item in enumerate(self._model.nodes) if item.index == node), -1)

    def _arrow(self, painter: QPainter, source: QRectF, target: QRectF, *, incoming: bool) -> None:
        start, end = source.center(), target.center()
        if source == target:
            loop = QRectF(source.right() - 14, source.top() - 10, 18, 14)
            painter.drawArc(loop, 0, 360 * 16)
            return
        dx, dy = end.x() - start.x(), end.y() - start.y()
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        # Stop at the target box's edge, roughly.
        stop = min(abs(target.width() / 2 / ux) if ux else 1e9, abs(target.height() / 2 / uy) if uy else 1e9)
        tip = QPointF(end.x() - ux * stop, end.y() - uy * stop)
        pen = painter.pen()
        pen.setStyle(Qt.DashLine if incoming else Qt.SolidLine)
        painter.setPen(pen)
        painter.drawLine(start, tip)
        head = QPolygonF([tip, QPointF(tip.x() - ux * 8 - uy * 4, tip.y() - uy * 8 + ux * 4),
                          QPointF(tip.x() - ux * 8 + uy * 4, tip.y() - uy * 8 - ux * 4)])
        painter.drawPolygon(head)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        palette = self.palette()
        painter.fillRect(self.rect(), palette.color(QPalette.Base))
        painter.setPen(palette.color(QPalette.Text))
        if self._model is None:
            painter.drawText(self.rect(), Qt.AlignCenter, translate_active_ui_text("Open a set to see its nodes."))
            return
        header = self._model.translated_note()
        if self._selected is not None:
            rows = self._model.undrawn_of(self._selected)
            if rows:
                header += " " + translate_active_ui_text("Selected node: {count} lead(s) not drawn.").format(
                    count=sum(count for _reason, count in rows))
        painter.drawText(QRectF(8, 2, self.width() - 16, self.HEADER - 4), Qt.AlignLeft | Qt.TextWordWrap, header)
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
        if self._selected is None:
            return
        source = self._position(self._selected)
        if source < 0:
            return
        painter.setBrush(palette.color(QPalette.Highlight))
        painter.setPen(QPen(palette.color(QPalette.Highlight), 1.5))
        for edge in self._model.edges_from(self._selected):
            target = self._position(edge.target)
            if target >= 0:
                self._arrow(painter, self.node_rect(source), self.node_rect(target), incoming=False)
        painter.setPen(QPen(palette.color(QPalette.Mid), 1.2))
        painter.setBrush(palette.color(QPalette.Mid))
        for edge in self._model.edges_to(self._selected):
            origin = self._position(edge.source)
            if origin >= 0:
                self._arrow(painter, self.node_rect(origin), self.node_rect(source), incoming=True)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        node = self.node_at(event.position())
        if node is not None:
            self._selected = node.index
            self.update()
            self.node_selected.emit(node)


__all__ = ["ComboGraph", "ComboGraphModel", "GRAPH_NOTE", "GraphEdge", "GraphNode", "NO_GRAPH", "graph_model"]
