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
import re
from collections import Counter
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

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
from cdmw.ui.wrapping_layout import WrappingLayout

GRAPH_NOTE = ("{edges} branch leads reach nodes of this chart and are drawn for the selected node. {outside} "
              "lead to a node of another chart or through a branch set shared from one; the game resolves "
              "those by name hash among the charts it loads together, so they are counted, not drawn. "
              "{skipped} are of kinds the game's target lookup skips, which name no target node, and "
              "{none} name no target otherwise.")
NO_GRAPH = "Branches are not drawn: {reason}"
_CLIP_PREFIX_RE = re.compile(r"^(?:cd_(?:phm|phw|pom|[a-z0-9]+)_)?(?:basic_)?(?:00_00_|00_01_|00_|01_)*", re.I)
_MAX_GRID_EDGES = 24
_FOCUS_LINK_LIMIT = 14


def _node_accent(label: str) -> QColor:
    text = str(label or "").lower()
    if any(tok in text for tok in ("att", "atk", "slash", "smash", "combo", "strike", "kick", "blow", "shot")):
        return QColor(230, 105, 85)
    if any(tok in text for tok in ("guard", "parry", "def", "block", "counter")):
        return QColor(95, 195, 125)
    if any(tok in text for tok in ("dodge", "evade", "roll", "step", "dash", "jump")):
        return QColor(80, 190, 225)
    if any(tok in text for tok in ("draw", "put", "sheathe", "stance", "equip")):
        return QColor(225, 170, 75)
    return QColor(135, 145, 165)


def friendly_node_label(raw_label: str) -> str:
    """Shorten raw ``<idx>: cd_phm_basic_00_00_<slug> (+N)`` names for readable graph boxes."""
    text = str(raw_label or "").strip()
    prefix = ""
    if ": " in text:
        head, text = text.split(": ", 1)
        prefix = f"{head} · "
    suffix = ""
    match = re.search(r"\s+(\(\+\d+\))$", text)
    if match:
        suffix = f" {match.group(1)}"
        text = text[:match.start()].strip()
    cleaned = _CLIP_PREFIX_RE.sub("", text).strip("_ ") or text
    cleaned = re.sub(r"_(\d{2})$", "", cleaned)
    words = [part.upper() if re.fullmatch(r"lv\d+|l|r", part, re.I) else part.capitalize()
             for part in cleaned.split("_") if part]
    readable = " ".join(words) if words else text
    return f"{prefix}{readable}{suffix}"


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
    #: Editable branchInstanceArray indices paired with whether each uses second_target (+0x18).
    branches: tuple[tuple[int, bool], ...] = ()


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
    edge_branches: dict[tuple[int, int], list[tuple[int, bool]]] = {}
    undrawn = []
    drawn = 0
    for node in chart.nodes:
        missing = Counter()
        for lead in graph.leads(node.index):
            if lead.target_node >= 0:
                key = (node.index, lead.target_node)
                edges.setdefault(key, []).append(lead.record)
                if lead.branch >= 0:
                    edge_branches.setdefault(key, []).append((lead.branch, bool(lead.second)))
                drawn += 1
            else:
                missing[lead.reason] += 1
        if missing:
            undrawn.append((node.index, tuple(sorted(missing.items()))))
    return ComboGraphModel(
        tuple(nodes),
        branches,
        windows,
        tuple(
            GraphEdge(
                source,
                target,
                tuple(dict.fromkeys(records)),
                tuple(dict.fromkeys(edge_branches.get((source, target), ()))),
            )
            for (source, target), records in sorted(edges.items())
        ),
        drawn,
        tuple(undrawn),
    )


class ComboGraph(QWidget):
    node_selected = Signal(object)
    selection_moved = Signal(object)
    wire_selected = Signal(object)
    branch_retarget_requested = Signal(int, int, int)
    zoom_changed = Signal(float)
    model_changed = Signal(bool)

    BOX_W, BOX_H, GAP = 200, 32, 16
    #: A focused move's three columns: how narrow a card and a gap for wires get, and how wide a gap.
    FOCUS_BOX_MIN, FOCUS_WIRES, FOCUS_WIRES_MAX = 140, 36, 200
    HEADER = 36
    PIN_RADIUS = 5.0
    PIN_HIT_RADIUS = 10.0
    MIN_ZOOM = 0.45
    MAX_ZOOM = 2.20

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("comboGraph")
        self.setMouseTracking(True)
        self._model: Optional[ComboGraphModel] = None
        self._selected: Optional[int] = None
        self._view_mode = "grid"
        self._show_all_focus = False
        self._filter_text = ""
        self._summary_changed: list = []
        self._rects: dict[int, QRectF] = {}
        self._in_rects: dict[int, QRectF] = {}
        self._out_rects: dict[int, QRectF] = {}
        self._mid_rect: Optional[QRectF] = None
        self._bidirectional: set[int] = set()
        self._hidden_counts: tuple[int, int] = (0, 0)
        self._drawn_order: list[int] = []
        self._box_w = float(self.BOX_W)
        self._focus_columns_xs: tuple[float, float, float] = (16.0, 300.0, 584.0)
        self._layout_columns: int = -1
        self._layout_room = -1
        self._zoom: float = 1.0
        self._pan: QPointF = QPointF(0.0, 0.0)
        self._canvas_size: tuple[float, float] = (240.0, 160.0)
        self._wires: list[tuple[GraphEdge, bool, QPainterPath, QPointF]] = []
        self._hovered_wire: Optional[tuple[int, int]] = None
        self._selected_wire: Optional[tuple[int, int]] = None
        self._hovered_pin: Optional[tuple[int, str]] = None
        self._drag_wire: Optional[tuple[int, int, Optional[bool], QPointF, Optional[int]]] = None
        self._pending_retarget_second: Optional[bool] = None
        self._panning: Optional[tuple[QPointF, QPointF]] = None
        self._press_pos: Optional[QPointF] = None
        self.setMinimumSize(240, 160)
        self.setToolTip(translate_active_ui_text(
            "Blueprint combo canvas: click a move to inspect links, wheel to zoom, drag empty space to pan, "
            "or drag a move's right output pin onto another move's left input pin to retarget a branch."))

    def zoom(self) -> float:
        return self._zoom

    def pan_offset(self) -> QPointF:
        return QPointF(self._pan)

    def set_zoom(self, factor: float, anchor: Optional[QPointF] = None) -> None:
        clamped = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(factor)))
        if abs(clamped - self._zoom) < 1e-4:
            return
        old = self._zoom
        if anchor is None:
            anchor = QPointF(self.width() * 0.5, self.height() * 0.5)
        self._pan = QPointF(
            anchor.x() - (anchor.x() - self._pan.x()) * (clamped / old),
            anchor.y() - (anchor.y() - self._pan.y()) * (clamped / old),
        )
        self._zoom = clamped
        self._sync_minimum_size()
        self.zoom_changed.emit(self._zoom)
        self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._rebuild_layout()
        self.zoom_changed.emit(self._zoom)
        self.update()

    def selected_wire(self) -> Optional[GraphEdge]:
        if self._selected_wire is None or self._model is None:
            return None
        src, tgt = self._selected_wire
        return next((e for e in self._model.edges if e.source == src and e.target == tgt), None)

    def _widget_to_canvas(self, point: QPointF) -> QPointF:
        return QPointF((point.x() - self._pan.x()) / self._zoom, (point.y() - self._pan.y()) / self._zoom)

    def _canvas_to_widget(self, point: QPointF) -> QPointF:
        return QPointF(point.x() * self._zoom + self._pan.x(), point.y() * self._zoom + self._pan.y())

    def _canvas_rect_to_widget(self, rect: QRectF) -> QRectF:
        return QRectF(
            rect.x() * self._zoom + self._pan.x(),
            rect.y() * self._zoom + self._pan.y(),
            rect.width() * self._zoom,
            rect.height() * self._zoom,
        )

    def _sync_minimum_size(self) -> None:
        w, h = self._canvas_size
        self.setMinimumSize(max(240, int(w * self._zoom)), max(160, int(h * self._zoom)))

    def set_model(self, model: Optional[ComboGraphModel]) -> None:
        same_chart = (
            model is not None
            and self._model is not None
            and len(model.nodes) == len(self._model.nodes)
            and tuple((n.index, n.label) for n in model.nodes) == tuple((n.index, n.label) for n in self._model.nodes)
        )
        self._model = model
        self._selected = None
        self._selected_wire = None
        self._hovered_wire = None
        self._hovered_pin = None
        self._drag_wire = None
        self._wires = []
        if not same_chart:
            self._pan = QPointF(0.0, 0.0)
            self._filter_text = ""
        self._rebuild_layout()
        self.update()
        self.model_changed.emit(same_chart)

    def model(self) -> Optional[ComboGraphModel]:
        return self._model

    def set_view_mode(self, mode: str) -> None:
        normalized = "focus" if mode == "focus" else "grid"
        if self._view_mode != normalized:
            self._view_mode = normalized
            self._rebuild_layout()
            self.update()

    def set_show_all_focus(self, show_all: bool) -> None:
        wanted = bool(show_all)
        if self._show_all_focus != wanted:
            self._show_all_focus = wanted
            self._rebuild_layout()
            self.update()

    def view_mode(self) -> str:
        return self._view_mode

    def set_filter(self, text: str) -> None:
        needle = str(text or "").strip().casefold()
        if self._filter_text != needle:
            self._filter_text = needle
            self._rebuild_layout()
            self.update()

    def select_animation(self, animation: int) -> None:
        node = self._model.node_of_animation(animation) if self._model else None
        self._selected = node.index if node else None
        self._rebuild_layout()
        self.update()
        if self._selected is not None and self._selected in self._rects:
            self.selection_moved.emit(self._canvas_rect_to_widget(self._mid_rect or self._rects[self._selected]))

    def select_node_index(self, node_index: int) -> Optional[GraphNode]:
        if self._model is None:
            return None
        node = next((n for n in self._model.nodes if n.index == node_index), None)
        if node is None:
            return None
        self._selected = node.index
        self._rebuild_layout()
        self.update()
        if self._selected in self._rects:
            self.selection_moved.emit(self._canvas_rect_to_widget(self._mid_rect or self._rects[self._selected]))
        return node

    def selected_node(self) -> Optional[int]:
        return self._selected

    def _room(self) -> int:
        parent = self.parentWidget()
        return parent.width() if parent is not None else int(self.width() / max(self._zoom, 1e-3))

    def _columns(self) -> int:
        return max(1, int((self._room() - self.GAP) // (self.BOX_W + self.GAP)))

    def _name_width(self, labels) -> int:
        """The width of a card on which none of these names is cut."""

        metrics = self.fontMetrics()
        return max((metrics.horizontalAdvance(friendly_node_label(label) + " ↔") for label in labels), default=0) + 24

    def _filtered_nodes(self) -> tuple[GraphNode, ...]:
        if self._model is None:
            return ()
        if not self._filter_text:
            return self._model.nodes
        needle = self._filter_text
        return tuple(
            node for node in self._model.nodes
            if needle in node.label.casefold() or needle in friendly_node_label(node.label).casefold()
        )

    def _use_focus(self) -> bool:
        return (
            self._view_mode == "focus"
            and self._selected is not None
            and not self._filter_text
            and self._model is not None
            and any(n.index == self._selected for n in self._model.nodes)
        )

    def _rebuild_layout(self) -> None:
        self._rects = {}
        self._in_rects = {}
        self._out_rects = {}
        self._mid_rect = None
        self._bidirectional = set()
        self._hidden_counts = (0, 0)
        self._drawn_order = []
        self._layout_room = self._room()
        if self._model is None:
            self._layout_columns = -1
            self._canvas_size = (240.0, 160.0)
            self._sync_minimum_size()
            return
        if self._use_focus():
            self._layout_columns = -1
            sel_idx = int(self._selected)
            by_index = {n.index: n for n in self._model.nodes}
            sort_key = lambda nidx: (friendly_node_label(by_index[nidx].label).casefold() if nidx in by_index else "", nidx)
            inc_all = sorted({e.source for e in self._model.edges_to(sel_idx)}, key=sort_key)
            out_all = sorted({e.target for e in self._model.edges_from(sel_idx) if e.target != sel_idx}, key=sort_key)
            self._bidirectional = set(inc_all) & set(out_all)
            if self._show_all_focus:
                inc = inc_all
                out = out_all
            else:
                inc = inc_all[:_FOCUS_LINK_LIMIT]
                out = out_all[:_FOCUS_LINK_LIMIT]
            self._hidden_counts = (len(inc_all) - len(inc), len(out_all) - len(out))
            rows_count = max(1, len(inc), len(out))
            top_y = self.HEADER + 22
            extra_bottom = 26 if (self._hidden_counts[0] or self._hidden_counts[1]) else 0
            needed_h = max(180, top_y + rows_count * (self.BOX_H + self.GAP) + self.GAP + extra_bottom)
            # The three columns take the room there is: whole names first, then longer wires.
            across = self._room() - 2 * self.GAP
            names = self._name_width(by_index[nidx].label for nidx in {*inc, *out, sel_idx} if nidx in by_index)
            most = (across - 2 * self.FOCUS_WIRES) / 3
            self._box_w = float(max(self.FOCUS_BOX_MIN, min(most, max(self.BOX_W, names))))
            col_gap = max(self.FOCUS_WIRES, min(self.FOCUS_WIRES_MAX, (across - 3 * self._box_w) / 2))
            x_in = float(self.GAP)
            x_mid = float(self.GAP + self._box_w + col_gap)
            x_out = float(self.GAP + (self._box_w + col_gap) * 2)
            self._focus_columns_xs = (x_in, x_mid, x_out)
            mid_y = top_y + max(0.0, (rows_count - 1) * (self.BOX_H + self.GAP) * 0.5)
            for row_idx, nidx in enumerate(inc):
                rect = QRectF(x_in, top_y + row_idx * (self.BOX_H + self.GAP), self._box_w, self.BOX_H)
                self._in_rects[nidx] = rect
                self._rects.setdefault(nidx, rect)
                self._drawn_order.append(nidx)
            for row_idx, nidx in enumerate(out):
                rect = QRectF(x_out, top_y + row_idx * (self.BOX_H + self.GAP), self._box_w, self.BOX_H)
                self._out_rects[nidx] = rect
                self._rects[nidx] = rect
                if nidx not in self._in_rects:
                    self._drawn_order.append(nidx)
            self._mid_rect = QRectF(x_mid, mid_y, self._box_w, self.BOX_H)
            self._rects[sel_idx] = self._mid_rect
            self._drawn_order.append(sel_idx)
            needed_w = max(240.0, x_out + self._box_w + self.GAP)
            self._canvas_size = (float(needed_w), float(needed_h))
            self._sync_minimum_size()
        else:
            nodes = self._filtered_nodes()
            columns = self._columns()
            self._layout_columns = columns
            share = (self._room() - self.GAP) / columns - self.GAP
            self._box_w = float(max(self.BOX_W, min(share, self._name_width(node.label for node in nodes))))
            for position, node in enumerate(nodes):
                row, column = divmod(position, columns)
                self._rects[node.index] = QRectF(
                    self.GAP + column * (self._box_w + self.GAP),
                    self.HEADER + row * (self.BOX_H + self.GAP),
                    self._box_w,
                    self.BOX_H,
                )
                self._drawn_order.append(node.index)
            total_rows = max(1, (len(nodes) + columns - 1) // columns)
            used_columns = min(columns, max(1, len(nodes)))
            needed_w = max(240.0, self.GAP + used_columns * (self._box_w + self.GAP))
            needed_h = max(160.0, self.HEADER + total_rows * (self.BOX_H + self.GAP) + self.GAP)
            self._canvas_size = (float(needed_w), float(needed_h))
            self._sync_minimum_size()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if self._model is not None and self._room() != self._layout_room:
            self._rebuild_layout()

    def node_rect(self, position: int) -> QRectF:
        if self._model is not None and 0 <= position < len(self._model.nodes):
            node = self._model.nodes[position]
            if node.index in self._rects:
                return self._canvas_rect_to_widget(self._rects[node.index])
        columns = self._columns()
        row, column = divmod(position, columns)
        return self._canvas_rect_to_widget(QRectF(
            self.GAP + column * (self._box_w + self.GAP),
            self.HEADER + row * (self.BOX_H + self.GAP),
            self._box_w,
            self.BOX_H,
        ))

    def _canvas_node_at(self, point: QPointF) -> Optional[GraphNode]:
        if self._model is None:
            return None
        by_index = {node.index: node for node in self._model.nodes}
        if self._mid_rect is not None and self._selected is not None and self._mid_rect.contains(point):
            return by_index.get(self._selected)
        for mapping in (self._in_rects, self._out_rects):
            for nidx, rect in mapping.items():
                if rect.contains(point):
                    return by_index.get(nidx)
        for nidx in self._drawn_order:
            rect = self._rects.get(nidx)
            if rect is not None and rect.contains(point):
                return by_index.get(nidx)
        return None

    def node_at(self, point: QPointF) -> Optional[GraphNode]:
        return self._canvas_node_at(self._widget_to_canvas(point))

    @staticmethod
    def _in_pin_pos(rect: QRectF) -> QPointF:
        return QPointF(rect.left(), rect.center().y())

    @staticmethod
    def _out_pin_pos(rect: QRectF) -> QPointF:
        return QPointF(rect.right(), rect.center().y())

    def _visible_card_entries(self) -> list[tuple[int, QRectF]]:
        entries: list[tuple[int, QRectF]] = []
        if self._use_focus():
            if self._mid_rect is not None and self._selected is not None:
                entries.append((self._selected, self._mid_rect))
            for nidx, rect in self._out_rects.items():
                entries.append((nidx, rect))
            for nidx, rect in self._in_rects.items():
                entries.append((nidx, rect))
        else:
            for nidx in reversed(self._drawn_order):
                rect = self._rects.get(nidx)
                if rect is not None:
                    entries.append((nidx, rect))
        return entries

    def _pin_at(self, canvas_pt: QPointF) -> Optional[tuple[int, str]]:
        threshold = max(self.PIN_HIT_RADIUS, self.PIN_HIT_RADIUS / self._zoom)
        for nidx, rect in self._visible_card_entries():
            out_pt = self._out_pin_pos(rect)
            if math.hypot(canvas_pt.x() - out_pt.x(), canvas_pt.y() - out_pt.y()) <= threshold:
                return (nidx, "out")
            in_pt = self._in_pin_pos(rect)
            if math.hypot(canvas_pt.x() - in_pt.x(), canvas_pt.y() - in_pt.y()) <= threshold:
                return (nidx, "in")
        return None

    def _snap_target_at(self, canvas_pt: QPointF) -> Optional[int]:
        node = self._canvas_node_at(canvas_pt)
        if node is not None:
            return node.index
        pin = self._pin_at(canvas_pt)
        if pin is not None:
            return pin[0]
        return None

    def wire_at(self, canvas_pt: QPointF) -> Optional[tuple[GraphEdge, bool, QPointF]]:
        if not self._wires:
            return None
        from PySide6.QtGui import QPainterPathStroker

        stroker = QPainterPathStroker()
        stroker.setWidth(max(10.0, 12.0 / self._zoom))
        for edge, incoming, path, tip in reversed(self._wires):
            if stroker.createStroke(path).contains(canvas_pt):
                return (edge, incoming, tip)
        return None

    def _default_branch_spec_for_wire_drag(
        self, source_node: int, target_hint: Optional[int] = None
    ) -> tuple[int, Optional[bool]]:
        if self._model is None:
            return -1, None
        edges = self._model.edges_from(source_node)
        if target_hint is not None:
            for edge in edges:
                if edge.target == target_hint and edge.branches:
                    return int(edge.branches[0][0]), bool(edge.branches[0][1])
        if self._selected_wire is not None and self._selected_wire[0] == source_node:
            for edge in edges:
                if edge.target == self._selected_wire[1] and edge.branches:
                    return int(edge.branches[0][0]), bool(edge.branches[0][1])
        editable = [(int(b[0]), bool(b[1])) for edge in edges for b in edge.branches]
        if len(set(editable)) == 1 and editable:
            return editable[0]
        return -1, None

    def _default_branch_for_wire_drag(self, source_node: int, target_hint: Optional[int] = None) -> int:
        return self._default_branch_spec_for_wire_drag(source_node, target_hint=target_hint)[0]

    def retarget_drop(
        self,
        source_node: int,
        target_node: int,
        branch_index: int = -1,
        is_second: Optional[bool] = None,
    ) -> None:
        """Emit branch retarget request cleanly (used by wire/pin drop and tests)."""

        if source_node == target_node:
            return
        if branch_index < 0:
            branch_index, auto_second = self._default_branch_spec_for_wire_drag(source_node)
            if is_second is None:
                is_second = auto_second
        self._pending_retarget_second = is_second
        try:
            self.branch_retarget_requested.emit(int(source_node), int(branch_index), int(target_node))
        finally:
            self._pending_retarget_second = None

    def _wire_path(
        self,
        source: QRectF,
        target: QRectF,
        *,
        incoming: bool,
        focus_columns: bool,
    ) -> tuple[QPainterPath, QPointF, QPointF, QPointF]:
        p1 = self._out_pin_pos(source)
        p2 = self._in_pin_pos(target)
        if source == target:
            path = QPainterPath(p1)
            c1 = QPointF(p1.x() + 26.0, p1.y() - 28.0)
            c2 = QPointF(p2.x() - 26.0, p2.y() - 28.0)
            path.cubicTo(c1, c2, p2)
            return path, p1, c2, p2
        if focus_columns or p2.x() >= p1.x() + 12.0:
            dx = max(36.0, abs(p2.x() - p1.x()) * 0.48)
            c1 = QPointF(p1.x() + dx, p1.y())
            c2 = QPointF(p2.x() - dx, p2.y())
        else:
            y_shift = -28.0 if (p2.y() < p1.y() - 4.0 or (abs(p2.y() - p1.y()) <= 4.0 and not incoming)) else 28.0
            c1 = QPointF(p1.x() + 48.0, p1.y() + y_shift)
            c2 = QPointF(p2.x() - 48.0, p2.y() + y_shift)
        path = QPainterPath(p1)
        path.cubicTo(c1, c2, p2)
        return path, p1, c2, p2

    def _draw_wire_path(
        self,
        painter: QPainter,
        path: QPainterPath,
        c2: QPointF,
        p2: QPointF,
        color: QColor,
        *,
        dashed: bool = False,
        width: float = 2.0,
        casing_color: Optional[QColor] = None,
    ) -> None:
        tx, ty = p2.x() - c2.x(), p2.y() - c2.y()
        tlen = math.hypot(tx, ty) or 1.0
        ux, uy = tx / tlen, ty / tlen
        painter.setBrush(Qt.NoBrush)
        if casing_color is not None:
            halo = QPen(casing_color, width + 2.2)
            halo.setStyle(Qt.SolidLine)
            halo.setCapStyle(Qt.RoundCap)
            painter.setPen(halo)
            painter.drawPath(path)
        pen = QPen(color, width)
        pen.setStyle(Qt.DashLine if dashed else Qt.SolidLine)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawPath(path)
        painter.setBrush(color)
        painter.setPen(QPen(color, 1.0))
        head = QPolygonF([
            p2,
            QPointF(p2.x() - ux * 8.0 - uy * 4.0, p2.y() - uy * 8.0 + ux * 4.0),
            QPointF(p2.x() - ux * 8.0 + uy * 4.0, p2.y() - uy * 8.0 - ux * 4.0),
        ])
        painter.drawPolygon(head)

    def _draw_blueprint_grid(self, painter: QPainter, base: QColor) -> None:
        step = 32.0 * self._zoom
        if step < 12.0:
            return
        dot_color = QColor(base.lighter(135) if base.lightness() < 128 else base.darker(115))
        dot_color.setAlpha(75)
        painter.setPen(dot_color)
        ox = self._pan.x() % step
        oy = self._pan.y() % step
        w, h = self.width(), self.height()
        x = ox
        while x < w:
            y = oy
            while y < h:
                painter.drawPoint(QPointF(x, y))
                y += step
            x += step

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        palette = self.palette()
        base_color = palette.color(QPalette.Base)
        if not base_color.alpha():  # The style sheet lets the panel show through; the wires need a colour.
            base_color = QApplication.palette().color(QPalette.Base)
        painter.fillRect(self.rect(), base_color)
        self._draw_blueprint_grid(painter, base_color)
        painter.setPen(palette.color(QPalette.Text))
        if self._model is None:
            painter.drawText(self.rect(), Qt.AlignCenter, translate_active_ui_text("Open a set to see its nodes."))
            self._wires = []
            return
        use_focus = self._use_focus()
        connected: set[int] = set()
        if self._selected is not None:
            connected.add(self._selected)
            connected.update(edge.target for edge in self._model.edges_from(self._selected))
            connected.update(edge.source for edge in self._model.edges_to(self._selected))

        by_index = {node.index: node for node in self._model.nodes}
        muted = QColor(palette.color(QPalette.PlaceholderText))
        casing = QColor(base_color)
        casing.setAlpha(215)
        gold = QColor(255, 198, 72)
        out_color = QColor(palette.color(QPalette.Highlight))
        in_color = QColor(110, 190, 215)
        wires_to_draw: list[tuple[GraphEdge, bool, QPainterPath, QPointF, QPointF]] = []

        def _paint_card(nidx: int, rect: QRectF, *, selected: bool = False, bidir: bool = False,
                        dimmed: bool = False) -> None:
            node = by_index.get(nidx)
            if node is None:
                return
            fill = QColor(palette.color(QPalette.Highlight if selected else QPalette.AlternateBase))
            border = QColor(palette.color(QPalette.Highlight if selected else QPalette.Mid))
            text_color = QColor(palette.color(QPalette.HighlightedText if selected else QPalette.Text))
            accent = _node_accent(node.label)
            if dimmed:
                fill.setAlpha(105)
                border.setAlpha(95)
                text_color.setAlpha(115)
                accent.setAlpha(135)
            painter.fillRect(rect, fill)
            painter.fillRect(QRectF(rect.left(), rect.top() + 2, 4, rect.height() - 4), accent)
            snap_in = self._drag_wire is not None and self._drag_wire[4] == nidx
            if snap_in:
                painter.setPen(QPen(gold, 2.2))
            else:
                painter.setPen(QPen(border, 1.8 if selected else 1.0))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(text_color)
            display = friendly_node_label(node.label) + (" ↔" if bidir else "")
            painter.drawText(rect.adjusted(10, 0, -10, 0), Qt.AlignVCenter | Qt.AlignLeft,
                             painter.fontMetrics().elidedText(display, Qt.ElideRight, max(12, int(rect.width()) - 20)))

            # Input (left) and Output (right) Blueprint pins
            for kind, pt in (("in", self._in_pin_pos(rect)), ("out", self._out_pin_pos(rect))):
                hot = (
                    (self._hovered_pin == (nidx, kind))
                    or (kind == "in" and snap_in)
                    or (kind == "out" and self._drag_wire is not None and self._drag_wire[0] == nidx)
                )
                r = self.PIN_RADIUS * (1.2 if hot else 0.78)
                pin_fill = gold if hot else (fill if dimmed else palette.color(QPalette.Button))
                pin_edge = gold if hot else (border if not selected else palette.color(QPalette.HighlightedText))
                painter.setBrush(pin_fill)
                painter.setPen(QPen(pin_edge, 1.5 if hot else 1.0))
                painter.drawEllipse(pt, r, r)

        painter.save()
        painter.translate(self._pan)
        painter.scale(self._zoom, self._zoom)

        if use_focus and self._selected is not None:
            x_in, x_mid, x_out = self._focus_columns_xs
            inc_total = len({e.source for e in self._model.edges_to(self._selected)})
            out_total = len({e.target for e in self._model.edges_from(self._selected) if e.target != self._selected})
            painter.setPen(muted)
            painter.drawText(QRectF(x_in, self.HEADER - 2, self._box_w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                             f"Incoming ({inc_total})")
            painter.drawText(QRectF(x_mid, self.HEADER - 2, self._box_w, 18), Qt.AlignCenter,
                             "Selected Move")
            painter.drawText(QRectF(x_out, self.HEADER - 2, self._box_w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                             f"Outgoing ({out_total})")

            for nidx, rect in self._in_rects.items():
                _paint_card(nidx, rect, bidir=(nidx in self._bidirectional))
            for nidx, rect in self._out_rects.items():
                _paint_card(nidx, rect, bidir=(nidx in self._bidirectional))
            if self._mid_rect is not None:
                _paint_card(self._selected, self._mid_rect, selected=True)

            source_rect = self._mid_rect
            if source_rect is not None:
                edge_by_in = {e.source: e for e in self._model.edges_to(self._selected)}
                edge_by_out = {e.target: e for e in self._model.edges_from(self._selected)}
                for nidx, origin_rect in self._in_rects.items():
                    edge = edge_by_in.get(nidx) or GraphEdge(nidx, self._selected, ())
                    path, _p1, c2, p2 = self._wire_path(origin_rect, source_rect, incoming=True, focus_columns=True)
                    wires_to_draw.append((edge, True, path, c2, p2))
                for nidx, target_rect in self._out_rects.items():
                    edge = edge_by_out.get(nidx) or GraphEdge(self._selected, nidx, ())
                    path, _p1, c2, p2 = self._wire_path(source_rect, target_rect, incoming=False, focus_columns=True)
                    wires_to_draw.append((edge, False, path, c2, p2))
                self_edge = edge_by_out.get(self._selected)
                if self_edge is not None:
                    path, _p1, c2, p2 = self._wire_path(source_rect, source_rect, incoming=False, focus_columns=True)
                    wires_to_draw.append((self_edge, False, path, c2, p2))

            hide_in, hide_out = self._hidden_counts
            if hide_in or hide_out:
                y_note = max(
                    [r.bottom() for r in (*self._in_rects.values(), *self._out_rects.values())] or [self.HEADER + 40]
                ) + 6
                painter.setPen(muted)
                if hide_in:
                    painter.drawText(QRectF(x_in, y_note, self._box_w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                                     f"+{hide_in} more (toggle 'Show all')")
                if hide_out:
                    painter.drawText(QRectF(x_out, y_note, self._box_w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                                     f"+{hide_out} more (toggle 'Show all')")
        else:
            for nidx in self._drawn_order:
                node = by_index.get(nidx)
                rect = self._rects.get(nidx)
                if node is None or rect is None:
                    continue
                selected = node.index == self._selected
                dimmed = (self._selected is not None) and (node.index not in connected)
                _paint_card(nidx, rect, selected=selected, dimmed=dimmed)

            if self._selected is not None and self._selected in self._rects:
                source_rect = self._rects[self._selected]
                for edge in self._model.edges_to(self._selected)[:_MAX_GRID_EDGES]:
                    origin_rect = self._rects.get(edge.source)
                    if origin_rect is not None:
                        path, _p1, c2, p2 = self._wire_path(origin_rect, source_rect, incoming=True, focus_columns=False)
                        wires_to_draw.append((edge, True, path, c2, p2))
                for edge in self._model.edges_from(self._selected)[:_MAX_GRID_EDGES]:
                    target_rect = self._rects.get(edge.target)
                    if target_rect is not None:
                        path, _p1, c2, p2 = self._wire_path(source_rect, target_rect, incoming=False, focus_columns=False)
                        wires_to_draw.append((edge, False, path, c2, p2))

        # Paint Blueprint wires AFTER cards so active links stay clearly visible over dimmed neighbors.
        self._wires = []
        wires_sorted = sorted(
            wires_to_draw,
            key=lambda item: (
                (item[0].source, item[0].target) == self._selected_wire,
                (item[0].source, item[0].target) == self._hovered_wire,
                not item[1],
            ),
        )
        for edge, incoming, path, c2, p2 in wires_sorted:
            key = (edge.source, edge.target)
            is_selected_wire = key == self._selected_wire
            is_hovered_wire = key == self._hovered_wire
            if is_selected_wire or is_hovered_wire:
                color = gold
                w = 2.8 if is_selected_wire else 2.5
                dashed = False
            elif incoming:
                color = in_color
                w = 1.6
                dashed = True
            else:
                color = out_color
                w = 2.0
                dashed = False
            self._draw_wire_path(painter, path, c2, p2, color, dashed=dashed, width=w, casing_color=casing)
            self._wires.append((edge, incoming, path, p2))

        # Paint live wire being dragged from output pin
        if self._drag_wire is not None:
            src_node, _bidx, _sec, cursor_pt, snap_target = self._drag_wire
            src_rect = self._mid_rect if (use_focus and src_node == self._selected and self._mid_rect is not None) else self._rects.get(src_node)
            if src_rect is not None:
                p1 = self._out_pin_pos(src_rect)
                end_rect = self._rects.get(snap_target) if snap_target is not None else None
                p2 = self._in_pin_pos(end_rect) if end_rect is not None else cursor_pt
                dx = max(40.0, abs(p2.x() - p1.x()) * 0.45)
                c1 = QPointF(p1.x() + dx, p1.y())
                c2 = QPointF(p2.x() - dx, p2.y())
                drag_path = QPainterPath(p1)
                drag_path.cubicTo(c1, c2, p2)
                self._draw_wire_path(painter, drag_path, c2, p2, gold, dashed=False, width=2.8, casing_color=casing)
                if end_rect is not None:
                    painter.setBrush(Qt.NoBrush)
                    painter.setPen(QPen(gold, 2.0))
                    painter.drawEllipse(p2, self.PIN_RADIUS * 1.9, self.PIN_RADIUS * 1.9)

        painter.restore()

        # Screen-space Blueprint header banner
        header_bg = QColor(base_color)
        header_bg.setAlpha(235)
        painter.fillRect(QRectF(0, 0, self.width(), self.HEADER - 4), header_bg)
        active_edge = self.selected_wire()
        if self._model.problem:
            summary = self._model.translated_note()
        elif active_edge is not None:
            src_lbl = friendly_node_label(by_index[active_edge.source].label) if active_edge.source in by_index else str(active_edge.source)
            tgt_lbl = friendly_node_label(by_index[active_edge.target].label) if active_edge.target in by_index else str(active_edge.target)
            branch_info = (
                ", ".join(f"#{b}{' alt' if sec else ''}" for b, sec in active_edge.branches)
                if active_edge.branches else "set/external"
            )
            summary = f"Wire: {src_lbl} → {tgt_lbl} ({branch_info}) — drag output ● to retarget"
        elif self._selected is not None:
            inc_count = len({e.source for e in self._model.edges_to(self._selected)})
            out_count = len({e.target for e in self._model.edges_from(self._selected) if e.target != self._selected})
            rows = self._model.undrawn_of(self._selected)
            ext = sum(count for _reason, count in rows)
            summary = translate_active_ui_text(
                "{nodes} moves · Selected: {incoming} in, {outgoing} out"
                + (" ({external} external/skipped)" if ext else "")
            ).format(nodes=len(self._model.nodes), incoming=inc_count, outgoing=out_count, external=ext)
        else:
            summary = translate_active_ui_text(
                "{nodes} moves · {edges} links · Click a move or drag right ● to left ● to rewire"
            ).format(nodes=len(self._model.nodes), edges=self._model.drawn_leads)
        painter.setPen(palette.color(QPalette.Text))
        painter.drawText(QRectF(10, 4, max(40, self.width() - 20), 24),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(summary, Qt.ElideRight, max(40, self.width() - 20)))
        if self.width() >= 340 and self.height() >= 140:
            hint_rect = QRectF(8, self.height() - 20, self.width() - 16, 16)
            painter.setPen(muted)
            painter.drawText(
                hint_rect,
                Qt.AlignRight | Qt.AlignVCenter,
                translate_active_ui_text("Drag ● → ● to rewire · Wheel: zoom · Drag bg: pan"),
            )

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt override
        delta = event.angleDelta().y()
        if delta:
            step = 1.12 if delta > 0 else 1.0 / 1.12
            self.set_zoom(self._zoom * step, event.position())
            event.accept()
            return
        super().wheelEvent(event)

    def leaveEvent(self, _event) -> None:  # noqa: N802 - Qt override
        changed = self._hovered_pin is not None or self._hovered_wire is not None
        self._hovered_pin = None
        self._hovered_wire = None
        if changed:
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._panning is not None:
            press_pos, orig_pan = self._panning
            self._pan = QPointF(orig_pan.x() + (event.position().x() - press_pos.x()),
                                orig_pan.y() + (event.position().y() - press_pos.y()))
            self.update()
            return
        canvas_pt = self._widget_to_canvas(event.position())
        if self._drag_wire is not None:
            src_node, branch_idx, is_second, _old_pt, _old_snap = self._drag_wire
            snap = self._snap_target_at(canvas_pt)
            if snap == src_node:
                snap = None
            self._drag_wire = (src_node, branch_idx, is_second, canvas_pt, snap)
            self.update()
            return

        pin = self._pin_at(canvas_pt)
        wire = None if pin is not None else self.wire_at(canvas_pt)
        new_pin = pin
        new_wire = (wire[0].source, wire[0].target) if wire is not None else None
        if new_pin != self._hovered_pin or new_wire != self._hovered_wire:
            self._hovered_pin = new_pin
            self._hovered_wire = new_wire
            self.update()
        if pin is not None and self._model is not None:
            self.setToolTip(translate_active_ui_text(
                "Drag from output ● onto another move's input ● to retarget an outgoing branch."
                if pin[1] == "out" else
                "Target input ● (drop a dragged branch wire here)."
            ))
            return
        if wire is not None and self._model is not None:
            edge = wire[0]
            branches_txt = ", ".join(f"#{b}{' (alt)' if sec else ''}" for b, sec in edge.branches) or "external/set"
            self.setToolTip(f"Branch link ({branches_txt}) — click to inspect, or drag near arrowhead to rewire")
            return
        node = self._canvas_node_at(canvas_pt)
        if node is None or self._model is None:
            self.setToolTip(self._model.translated_note() if self._model is not None else "")
            return
        in_c = len(self._model.edges_to(node.index))
        out_c = len(self._model.edges_from(node.index))
        self.setToolTip(f"{node.label}\nIncoming: {in_c} · Outgoing: {out_c} · Drag right ● to rewire")

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if event.button() in (Qt.MiddleButton, Qt.RightButton):
            self._panning = (event.position(), QPointF(self._pan))
            self.setCursor(Qt.ClosedHandCursor)
            return
        if event.button() != Qt.LeftButton:
            return
        canvas_pt = self._widget_to_canvas(event.position())
        pin = self._pin_at(canvas_pt)
        if pin is not None and pin[1] == "out" and self._model is not None:
            bidx, is_second = self._default_branch_spec_for_wire_drag(pin[0])
            self._drag_wire = (pin[0], bidx, is_second, canvas_pt, None)
            self.setCursor(Qt.CrossCursor)
            self.update()
            return
        wire = self.wire_at(canvas_pt)
        if wire is not None:
            edge, _incoming, tip = wire
            self._selected_wire = (edge.source, edge.target)
            self.wire_selected.emit(edge)
            if edge.branches and math.hypot(canvas_pt.x() - tip.x(), canvas_pt.y() - tip.y()) <= 24.0:
                self._drag_wire = (
                    edge.source, int(edge.branches[0][0]), bool(edge.branches[0][1]), canvas_pt, None
                )
                self.setCursor(Qt.CrossCursor)
            self.update()
            return
        node = self._canvas_node_at(canvas_pt)
        if node is not None:
            self._selected = node.index
            self._selected_wire = None
            self._rebuild_layout()
            self.update()
            if self._selected in self._rects:
                self.selection_moved.emit(self._canvas_rect_to_widget(self._mid_rect or self._rects[self._selected]))
            self.node_selected.emit(node)
            return
        self._selected_wire = None
        self._panning = (event.position(), QPointF(self._pan))
        self.setCursor(Qt.ClosedHandCursor)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._drag_wire is not None:
            src_node, branch_idx, is_second, _cursor_pt, snap_target = self._drag_wire
            canvas_pt = self._widget_to_canvas(event.position())
            target = snap_target if snap_target is not None else self._snap_target_at(canvas_pt)
            self._drag_wire = None
            self.setCursor(Qt.ArrowCursor)
            self.update()
            if target is not None and target != src_node:
                self.retarget_drop(src_node, int(target), branch_index=branch_idx, is_second=is_second)
            return
        if self._panning is not None:
            self._panning = None
            self.setCursor(Qt.ArrowCursor)
            return
        super().mouseReleaseEvent(event)


class ComboGraphPanel(QWidget):
    """Scrollable toolbar wrapper around ``ComboGraph`` with search, history, and Focus Links vs Full Chart."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("comboGraphPanel")
        self._history: list[int] = []
        self._history_pos = -1
        self._navigating_history = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        bar = WrappingLayout()
        bar.setContentsMargins(6, 4, 6, 0)
        self.back_button = QPushButton("◀")
        self.back_button.setObjectName("comboGraphBack")
        self.back_button.setToolTip("Previous visited move")
        self.back_button.setMaximumWidth(28)
        self.back_button.setEnabled(False)
        self.forward_button = QPushButton("▶")
        self.forward_button.setObjectName("comboGraphForward")
        self.forward_button.setToolTip("Next visited move")
        self.forward_button.setMaximumWidth(28)
        self.forward_button.setEnabled(False)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("comboGraphSearch")
        self.search_edit.setPlaceholderText("Filter moves...")
        self.mode_combo = QComboBox()
        self.mode_combo.setObjectName("comboGraphMode")
        self.mode_combo.addItem("Focus Links (Selected)", "focus")
        self.mode_combo.addItem("Full Chart", "grid")
        self.mode_combo.setToolTip(
            "Focus Links cleanly shows only incoming & outgoing branches of the selected move; Full Chart shows every move."
        )
        self.show_all_button = QPushButton("Show all links")
        self.show_all_button.setObjectName("comboGraphShowAll")
        self.show_all_button.setCheckable(True)
        self.show_all_button.setToolTip("Show every incoming & outgoing link instead of the top 14 per side.")
        self.zoom_out_button = QPushButton("-")
        self.zoom_out_button.setObjectName("comboGraphZoomOut")
        self.zoom_out_button.setToolTip("Zoom out Blueprint canvas")
        self.zoom_out_button.setMaximumWidth(24)
        self.reset_view_button = QPushButton("100%")
        self.reset_view_button.setObjectName("comboGraphZoomReset")
        self.reset_view_button.setToolTip("Reset Blueprint zoom & pan")
        self.reset_view_button.setMaximumWidth(46)
        self.zoom_in_button = QPushButton("+")
        self.zoom_in_button.setObjectName("comboGraphZoomIn")
        self.zoom_in_button.setToolTip("Zoom in Blueprint canvas")
        self.zoom_in_button.setMaximumWidth(24)
        self.info_label = QLabel("")
        self.info_label.setObjectName("HintLabel")
        bar.addWidget(self.back_button)
        bar.addWidget(self.forward_button)
        self.search_edit.setMinimumWidth(140)
        bar.addWidget(self.search_edit)
        bar.addWidget(self.mode_combo)
        bar.addWidget(self.show_all_button)
        zoom = QWidget()  # One group: a narrow bar never parts the three.
        zoom_row = QHBoxLayout(zoom)
        zoom_row.setContentsMargins(0, 0, 0, 0)
        zoom_row.setSpacing(4)
        for button in (self.zoom_out_button, self.reset_view_button, self.zoom_in_button):
            zoom_row.addWidget(button)
        bar.addWidget(zoom)
        bar.addWidget(self.info_label)
        layout.addLayout(bar)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.graph = ComboGraph(self.scroll)
        self.graph.set_view_mode("focus")
        self.scroll.setWidget(self.graph)
        layout.addWidget(self.scroll, 1)

        self.search_edit.textChanged.connect(self._on_search_changed)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.show_all_button.toggled.connect(self.graph.set_show_all_focus)
        self.zoom_out_button.clicked.connect(lambda: self.graph.set_zoom(self.graph.zoom() / 1.15))
        self.reset_view_button.clicked.connect(self.graph.reset_view)
        self.zoom_in_button.clicked.connect(lambda: self.graph.set_zoom(self.graph.zoom() * 1.15))
        self.graph.zoom_changed.connect(lambda z: self.reset_view_button.setText(f"{int(round(z * 100))}%"))
        self.graph.selection_moved.connect(self._scroll_to_rect)
        self.graph.node_selected.connect(self._record_history)
        self.graph.model_changed.connect(self._on_model_changed)
        self.back_button.clicked.connect(lambda: self._step_history(-1))
        self.forward_button.clicked.connect(lambda: self._step_history(1))

    def _on_model_changed(self, same_chart: bool) -> None:
        if same_chart:
            return
        self._history.clear()
        self._history_pos = -1
        self._sync_history_buttons()
        if self.search_edit.text():
            self.search_edit.blockSignals(True)
            self.search_edit.clear()
            self.search_edit.blockSignals(False)
            self.graph.set_view_mode(str(self.mode_combo.currentData() or "focus"))

    def _scroll_to_rect(self, rect) -> None:
        if rect is None:
            return
        vp = self.scroll.viewport()
        target_y = max(0, int(rect.center().y() - vp.height() * 0.5))
        target_x = max(0, int(rect.center().x() - vp.width() * 0.5))
        self.scroll.verticalScrollBar().setValue(target_y)
        if self.graph.view_mode() == "focus":
            self.scroll.horizontalScrollBar().setValue(target_x)

    def _record_history(self, node) -> None:
        if node is None or self._navigating_history:
            return
        idx = int(node.index)
        if 0 <= self._history_pos < len(self._history) and self._history[self._history_pos] == idx:
            return
        self._history = self._history[:self._history_pos + 1]
        self._history.append(idx)
        self._history_pos = len(self._history) - 1
        self._sync_history_buttons()

    def _step_history(self, delta: int) -> None:
        nxt = self._history_pos + delta
        if not 0 <= nxt < len(self._history):
            return
        self._history_pos = nxt
        self._sync_history_buttons()
        self._navigating_history = True
        try:
            node = self.graph.select_node_index(self._history[nxt])
            if node is not None:
                self.graph.node_selected.emit(node)
        finally:
            self._navigating_history = False

    def _sync_history_buttons(self) -> None:
        self.back_button.setEnabled(self._history_pos > 0)
        self.forward_button.setEnabled(0 <= self._history_pos < len(self._history) - 1)

    def _on_search_changed(self, text: str) -> None:
        self.graph.set_filter(text)
        if str(text).strip() and self.mode_combo.currentData() != "grid":
            # Searching lets users pick any move across the chart without losing focus preference.
            self.graph.set_view_mode("grid")
        elif not str(text).strip():
            self.graph.set_view_mode(str(self.mode_combo.currentData() or "focus"))

    def _on_mode_changed(self, _index: int) -> None:
        mode = str(self.mode_combo.currentData() or "focus")
        self.show_all_button.setVisible(mode == "focus")
        self.graph.set_view_mode(mode)


__all__ = [
    "ComboGraph",
    "ComboGraphModel",
    "ComboGraphPanel",
    "GRAPH_NOTE",
    "GraphEdge",
    "GraphNode",
    "NO_GRAPH",
    "friendly_node_label",
    "graph_model",
]
