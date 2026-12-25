"""Rig & Charts > Blend spaces: edit the stored values of a `.motionblending` the open chart names.

The blend spaces listed are the ones the chart in the combat timeline names (its blend
table). Values are read on a worker through `MotionServices.read_file`; edits are checked by
the fail-closed writer (`motionblending.apply_blend_edits`) when they are added, and queued in
the Motion & Combat draft, which Your mod writes into the same DMM loose mod as everything else.
"""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.action_chart_timing import TIME_EPSILON, blend_path, clip_durations, phase_end
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.ui.list_columns import ListColumns

_COLUMNS = ("Owner", "#", "Value name", "Element", "Value")


class BlendSpaceMixin:
    def _build_blend_page(self) -> QWidget:
        from . import ui_kit as kit

        page = QWidget()
        page.setObjectName("blendSpacePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        intro = QLabel("Experimental: Blend spaces mix several clips by a parameter (speed, direction). Only values the file "
                       "stores can change here; whether the game honours an edited value is not proven.")
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self._blend_box = QComboBox()
        self._blend_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._blend_box.setMinimumContentsLength(14)
        self._blend_box.activated.connect(self._blend_selection_changed)
        self._blend_box.setToolTip("The blend spaces the chart in the combat timeline names.")
        self._blend_read_button = QPushButton("Read")
        self._blend_read_button.clicked.connect(self._read_blend_space)
        row.addWidget(self._blend_box, 1)
        row.addWidget(self._blend_read_button)
        layout.addLayout(row)
        headers = [*_COLUMNS, translate_active_ui_text("Mapped duration (s)")]
        self._blend_table = QTableWidget(0, len(headers))
        self._blend_table.setHorizontalHeaderLabels(headers)
        self._blend_columns = ListColumns(self._blend_table, "blend_values", (2, 4, 5, 0, 1, 3), least={2: 14, 0: 14},
                                          spare=2)
        self._blend_table.cellChanged.connect(self._blend_cell_changed)
        layout.addWidget(self._blend_table, 1)
        self._blend_advice = QLabel()
        self._blend_advice.setTextFormat(Qt.TextFormat.PlainText)
        self._blend_advice.setWordWrap(True)
        self._blend_advice.hide()
        layout.addWidget(self._blend_advice)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(6)
        self._blend_status = QLabel("Open a set or a chart in Moves & Animation first.")
        self._blend_status.setObjectName("HintLabel")
        self._blend_status.setWordWrap(True)
        self._blend_add_button = kit.primary("Add to Your mod")
        self._blend_add_button.clicked.connect(self._queue_blend_edits)
        footer.addWidget(self._blend_status, 1)
        footer.addWidget(self._blend_add_button)
        layout.addLayout(footer)
        self._blend_rows: tuple = ()
        self._blend_path = ""
        self._blend_data = None
        self._blend_space = None
        self._blend_durations = {}
        self._blend_window = None
        self._fill_blend_choices()
        return page

    def _fill_blend_choices(self) -> None:
        from cdmw.core.action_chart_binary import BLEND_TABLE

        box = self.__dict__.get("_blend_box")
        chart = getattr(self, "_combat_chart", None)
        if box is None:
            return
        previous = box.currentText()
        box.clear()
        if chart is not None:
            box.addItems([blend_path(value) for value in chart.tables[BLEND_TABLE].values])
            if box.findText(previous) >= 0:
                box.setCurrentText(previous)
        if self._blend_path and box.findText(self._blend_path) < 0:
            self._clear_blend_table()
        if "_combat_blend_timing" in self.__dict__:
            self._refresh_combat_blend_timing(self._combat_current_animation())

    def _blend_selection_changed(self) -> None:
        task = self.__dict__.get("_blend_task")
        if task is not None:
            task.cancel()
        if self._blend_path != self._blend_box.currentText():
            self._clear_blend_table()
            self._blend_status.clear()

    def _read_blend_space(self) -> None:
        reader = getattr(getattr(self, "_motion_services", None), "read_file", None)
        path = self._blend_box.currentText()
        if not callable(reader) or not path:
            self._blend_status.setText("Blend spaces need CDMW's game archives.")
            return
        job = reader(path)
        factory = getattr(self._motion_services, "chart_reader_job", None)
        open_reader = factory() if callable(factory) else None
        replacements = self._edits.replacement_clips() if self._edits is not None else {}
        self._blend_status.setText(f"Reading {path}…")

        def work(cancelled, _progress):
            from cdmw.services.motionblending_edit_service import inspect_blend

            data = job()
            if cancelled() or data is None:
                return None
            space, rows = inspect_blend(data, path)
            if cancelled():
                return None
            try:
                archive = open_reader() if open_reader else None
            except (ValueError, RuntimeError, OSError):
                archive = None  # The blend itself is still usable.

            def read_clip(clip):
                if clip in replacements:
                    return replacements[clip]
                return archive(clip) if archive else None

            durations = clip_durations(space.clips, read_clip, cancelled)
            return path, data, rows, space, durations

        self._run_combat_job("_blend_task", "blend_space", work, self._blend_ready)

    def _clear_blend_table(self) -> None:
        self._blend_path = ""
        self._blend_data = self._blend_space = None
        self._blend_rows = ()
        self._blend_shipped = []
        self._blend_table.setRowCount(0)
        self._blend_advice.hide()

    def _blend_ready(self, result, error) -> None:
        from cdmw.services.motionblending_edit_service import MotionBlendEditError, blend_rows

        if error or result is None:
            self._clear_blend_table()
            self._blend_status.setText(f"Could not read it: {error}" if error else "The game holds no such file.")
            return
        path, data, *prepared = result
        if prepared and path != self._blend_box.currentText():
            return
        try:
            rows, self._blend_space, self._blend_durations = prepared or (blend_rows(data, path), None, {})
        except MotionBlendEditError as exc:
            self._blend_status.setText(f"Not editable: {exc}")
            self._clear_blend_table()
            return
        self._populate_blend_table(path, data, rows)
        self._blend_status.setText(f"{len(rows)} stored value(s). Change a value, then Add to Your mod.")

    def _populate_blend_table(self, path: str, data: bytes, rows) -> None:
        self._blend_path, self._blend_data, self._blend_rows = path, data, rows
        with QSignalBlocker(self._blend_table):
            self._fill_blend_cells(path, rows)
        self._refresh_phase_durations(self._blend_window)

    def _fill_blend_cells(self, path: str, rows) -> None:
        self._blend_shipped = [row.value for row in rows]
        draft = self._motion_draft()
        held = draft.blend.get(path.lower()) if draft is not None else None
        queued_map = {
            (str(item["owner"]), str(item["member"]), int(item["index"]), int(item["element"])): item["value"]
            for item in (held.edits if held else ())
        }
        self._blend_table.setRowCount(len(rows))
        for position, row in enumerate(rows):
            self._blend_table.setItem(position, 5, QTableWidgetItem())
            self._blend_table.item(position, 5).setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            for column, text in enumerate((row.owner, str(row.index), row.member, str(row.element))):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._blend_table.setItem(position, column, item)
            value = queued_map.get((row.owner, row.member, int(row.index), int(row.element)), row.value)
            self._blend_table.setItem(position, 4, QTableWidgetItem(
                str(value).lower() if isinstance(value, bool) else (f"{value:.9g}" if isinstance(value, float) else str(value))))

    def _blend_cell_changed(self, row, column):
        if column == 4 and self._blend_rows[row].member == "_phases":
            self._refresh_phase_durations(self._blend_window)

    def _refresh_phase_durations(self, window):
        from .blend_advice import timing_advice

        self._blend_window = window
        # Phase objects are indexed by clip. Examples can share one clip or name alternatives.
        groups = {}
        for pos, row in enumerate(self._blend_rows):
            if row.owner == "MotionPhaseInfo" and row.member == "_phases":
                groups.setdefault(row.index, []).append(pos)
        space = self._blend_space
        lines = []
        ends = {}
        for index, positions in groups.items():
            cell = self._blend_table.item(positions[-1], 5)
            try:
                end = phase_end([int(self._blend_table.item(p, 4).text(), 0) for p in positions])
            except ValueError:
                end = None
            cell.setText("—" if end is None else f"{end:.4f}")
            if end is None:
                continue
            ends[index] = end
            if index == 0 and window and window.path == self._blend_path:
                lines.append(timing_advice(window, end))
            if space is None or index >= len(space.clips):
                continue
            clip = space.clips[index]
            duration = self._blend_durations.get(clip)
            cell.setToolTip(clip)
            if duration is not None and end > duration + TIME_EPSILON:
                text = translate_active_ui_text("The final phase exceeds the clip duration.")
                lines.append(f"{clip.rsplit('/', 1)[-1]} [{index}] · {text} ({end:.4f} s / {duration:.4f} s)")
        if space is not None:
            for pos, row in enumerate(self._blend_rows):
                if row.owner == "ParameterizedMotionExample" and row.member == "_animationDataProbability":
                    clip = space.examples[row.index].clips[row.element]
                    cell = self._blend_table.item(pos, 5)
                    cell.setText(f"{ends[clip]:.4f}" if clip in ends else "—")
                    cell.setToolTip(space.clips[clip])
        lines = list(filter(None, lines))
        self._blend_advice.setText("\n".join(lines[:3]) + (" …" if len(lines) > 3 else ""))
        self._blend_advice.setToolTip("\n".join(lines))
        self._blend_advice.setVisible(bool(lines))

    @staticmethod
    def _values_equal(left: object, right: object) -> bool:
        import struct

        if isinstance(left, bool) or isinstance(right, bool):
            return bool(left) is bool(right)
        if isinstance(left, float) or isinstance(right, float):
            return struct.pack("<f", float(left)) == struct.pack("<f", float(right))
        return left == right

    def _changed_blend_edits(self) -> tuple[list, list]:
        from tools.placement_studio.motionblending import BlendEdit

        edits = []
        reverts = []
        shipped = getattr(self, "_blend_shipped", None) or [row.value for row in self._blend_rows]
        draft = self._motion_draft()
        held = draft.blend.get(self._blend_path.lower()) if (draft is not None and self._blend_path) else None
        queued_keys = {
            (str(item["owner"]), str(item["member"]), int(item["index"]), int(item["element"]))
            for item in (held.edits if held else ())
        }
        for position, row in enumerate(self._blend_rows):
            text = self._blend_table.item(position, 4).text().strip()
            orig = shipped[position]
            if isinstance(orig, bool):
                low = text.lower()
                if low in ("1", "true", "yes", "on"):
                    value: object = True
                elif low in ("0", "false", "no", "off"):
                    value = False
                else:
                    raise ValueError(f"Expected true or false for {row.member}, got {text!r}")
            elif isinstance(orig, float):
                value = float(text)
            else:
                value = int(text, 0)
            key = (row.owner, row.member, int(row.index), int(row.element))
            if self._values_equal(value, orig):
                if key in queued_keys:
                    reverts.append(key)
            else:
                edits.append(BlendEdit(row.owner, row.member, value, row.index, row.element))
        return edits, reverts

    def _queue_blend_edits(self) -> None:
        from cdmw.services.motionblending_edit_service import MotionBlendEditError, edit_motionblending

        draft = self._motion_draft()
        if draft is None or self._blend_data is None:
            self._blend_status.setText("Blend space edits need CDMW's game archives to be saved.")
            return
        try:
            edits, reverts = self._changed_blend_edits()
            held = draft.blend.get(self._blend_path.lower())
            revert_set = set(reverts)
            queued = [
                _blend_edit(item) for item in (held.edits if held else ())
                if (str(item["owner"]), str(item["member"]), int(item["index"]), int(item["element"])) not in revert_set
            ]
            if queued or edits:
                edit_motionblending(self._blend_data, self._blend_path, queued + edits)  # refuse now, not on save
        except (ValueError, OverflowError, MotionBlendEditError) as exc:
            self._blend_status.setText(f"Not added: {exc}")
            return
        if not edits and not reverts:
            self._blend_status.setText("No value was changed.")
            return
        for owner, member, index, element in reverts:
            draft.remove_blend_edit(self._blend_path, owner, member, index, element)
        for edit in edits:
            draft.add_blend_edit(self._blend_path, self._blend_path.rsplit("/", 1)[-1], {
                "owner": edit.owner, "member": edit.member, "value": edit.value, "index": edit.index,
                "element": edit.element})
        if reverts and not edits:
            self._blend_status.setText(f"Reverted {len(reverts)} value(s) to shipped.")
        else:
            self._blend_status.setText(f"{len(edits)} change(s) added to Your mod.")


def _blend_edit(item):
    from tools.placement_studio.motionblending import BlendEdit

    return BlendEdit(item["owner"], item["member"], item["value"], item["index"], item["element"])


__all__ = ["BlendSpaceMixin"]
