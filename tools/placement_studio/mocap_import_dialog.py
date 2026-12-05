"""Universal mocap file importer dialog (`.bvh`, `.glb`, `.gltf`, `.fbx`) for Motion & Combat."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Dict, Optional

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.workers.thread_lifetime import release_worker_after_thread
from tools.paa_motion.mocap_cleanup import MocapCleanupOptions

from . import ui_kit as kit


class _MocapImportWorker(QObject):
    finished = Signal(int, object, object, str)  # request_id, report, raw_clip, error

    def __init__(
        self,
        request_id: int,
        path: str,
        skeleton,
        template,
        custom_mapping: Optional[Dict[str, str]],
        cleanup: MocapCleanupOptions,
        base_clip,
        blender_exe: str,
        stop_event: threading.Event,
        *,
        animation: int = 0,
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._path = path
        self._skeleton = skeleton
        self._template = template
        self._custom_mapping = custom_mapping
        self._cleanup = cleanup
        self._base_clip = base_clip
        self._blender_exe = blender_exe
        self._stop = stop_event
        self._animation = int(animation)

    @Slot()
    def run(self) -> None:
        from tools.paa_motion.gltf_import import import_mocap_file

        try:
            report, raw_clip = import_mocap_file(
                self._path,
                self._skeleton,
                self._template,
                animation=self._animation,
                custom_mapping=self._custom_mapping,
                cleanup=self._cleanup,
                base_clip=self._base_clip,
                blender_exe=self._blender_exe,
                should_stop=self._stop.is_set,
            )
            self.finished.emit(self._request_id, report, raw_clip, "")
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(self._request_id, None, None, str(exc))


class MocapImportDialog(QDialog):
    """Browse a `.bvh`, `.glb`, `.gltf`, or `.fbx` file, review bone mapping & cleanup, and import."""

    def __init__(
        self,
        skeleton,
        *,
        template=None,
        base_clip=None,
        blender_provider: Optional[Callable[[], str]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(translate_active_ui_text("Import Mocap Animation (Experimental)"))
        self.resize(740, 480)
        self._skeleton = skeleton
        self._template = template
        self._base_clip = base_clip
        self._blender_provider = blender_provider
        self._request_id = 0
        self._active_thread: Optional[QThread] = None
        self._active_worker: Optional[_MocapImportWorker] = None
        self._stopping_threads: list[tuple[QThread, object]] = []
        self._stop_event = threading.Event()
        self._source_joints: tuple[str, ...] = ()
        self._custom_mapping: Dict[str, str] = {}

        self.result_clip = None
        self.result_raw_clip = None
        self.result_label = ""
        self.result_cleanup: Optional[MocapCleanupOptions] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        intro = QLabel(translate_active_ui_text(
            "Load a .bvh, Mixamo/SMPL/Rokoko .glb/.gltf, .fbx, or Motion Pack (.fapspack/.motion) clip. "
            "Standard humanoid rigs map automatically onto Bip01."
        ))
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        root.addWidget(intro)

        file_row = QHBoxLayout()
        file_row.setContentsMargins(0, 0, 0, 0)
        file_row.setSpacing(6)
        self._path_edit = QLineEdit()
        self._path_edit.setPlaceholderText(translate_active_ui_text(
            "Choose a .bvh, .glb, .gltf, .fbx, .fapspack, or .motion file…"
        ))
        self._browse_button = QPushButton(translate_active_ui_text("Browse…"))
        self._browse_button.clicked.connect(self._browse_file)
        file_row.addWidget(self._path_edit, 1)
        file_row.addWidget(self._browse_button)
        root.addLayout(file_row)

        take_row = QHBoxLayout()
        take_row.setContentsMargins(0, 0, 0, 0)
        take_row.setSpacing(6)
        self._take_label = QLabel(translate_active_ui_text("Animation take"))
        self._take_combo = QComboBox()
        self._take_combo.currentIndexChanged.connect(self._on_take_changed)
        self._take_label.setVisible(False)
        self._take_combo.setVisible(False)
        take_row.addWidget(self._take_label)
        take_row.addWidget(self._take_combo, 1)
        root.addLayout(take_row)

        self._summary_label = QLabel(translate_active_ui_text("No file inspected yet."))
        self._summary_label.setObjectName("HintLabel")
        self._summary_label.setWordWrap(True)
        root.addWidget(self._summary_label)

        # Collapsible bone-mapping table for custom rigs.
        self._mapping_table = QTableWidget(0, 2)
        self._mapping_table.setHorizontalHeaderLabels([
            translate_active_ui_text("Source joint"),
            translate_active_ui_text("Target Bip01 bone"),
        ])
        self._mapping_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._mapping_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._mapping_table.setMinimumHeight(140)
        self._mapping_section = kit.Section(
            translate_active_ui_text("Bone mapping"),
            self._mapping_table,
            expanded=False,
        )
        root.addWidget(self._mapping_section)

        # Cleanup options.
        cleanup_form = kit.Form()
        smooth_row = QHBoxLayout()
        smooth_row.setContentsMargins(0, 0, 0, 0)
        smooth_row.setSpacing(6)
        self._smooth_slider = QSlider(Qt.Orientation.Horizontal)
        self._smooth_slider.setRange(0, 100)
        self._smooth_slider.setValue(35)
        self._smooth_value_label = QLabel("35%")
        self._smooth_slider.valueChanged.connect(lambda v: self._smooth_value_label.setText(f"{v}%"))
        smooth_row.addWidget(self._smooth_slider, 1)
        smooth_row.addWidget(self._smooth_value_label)
        cleanup_form.add(translate_active_ui_text("Smoothing"), smooth_row)

        self._in_place_box = QCheckBox(translate_active_ui_text("Lock in place (strip horizontal travel)"))
        self._upper_body_box = QCheckBox(translate_active_ui_text("Upper body only (keep game legs)"))
        self._preserve_grip_box = QCheckBox(translate_active_ui_text("Preserve weapon hand && finger grip"))
        self._preserve_grip_box.setChecked(True)
        self._foot_lock_box = QCheckBox(translate_active_ui_text("Lock feet to floor"))
        self._foot_lock_box.setChecked(True)
        self._mirror_box = QCheckBox(translate_active_ui_text("Mirror left && right"))
        self._fit_contacts_box = QCheckBox(translate_active_ui_text("Fit contacts && clearance"))
        self._joint_limits_box = QCheckBox(translate_active_ui_text("Anatomical joint limits"))
        cleanup_form.add(
            translate_active_ui_text("Cleanup"),
            kit.row(self._in_place_box, self._upper_body_box, spacing=12),
        )
        cleanup_form.add(
            "",
            kit.row(self._preserve_grip_box, self._foot_lock_box, spacing=12),
        )
        cleanup_form.add(
            "",
            kit.row(self._mirror_box, self._fit_contacts_box, self._joint_limits_box, spacing=12),
        )

        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(0.2, 4.0)
        self._speed_spin.setSingleStep(0.1)
        self._speed_spin.setValue(1.0)
        self._speed_spin.setSuffix("×")
        self._loop_spin = QSpinBox()
        self._loop_spin.setRange(0, 30)
        self._loop_spin.setValue(0)
        self._loop_spin.setSuffix(" f")
        cleanup_form.add(
            translate_active_ui_text("Speed / Loop"),
            kit.row(
                kit.caption(translate_active_ui_text("Speed")),
                self._speed_spin,
                kit.caption(translate_active_ui_text("Loop blend")),
                self._loop_spin,
            ),
        )
        root.addWidget(kit.Section(translate_active_ui_text("Motion Cleanup"), cleanup_form, expanded=True))
        root.addStretch(1)

        self._status_label = QLabel("")
        self._status_label.setObjectName("HintLabel")
        self._status_label.setWordWrap(True)
        self._status_label.setVisible(False)
        root.addWidget(self._status_label)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 4, 0, 0)
        buttons.addStretch(1)
        self._cancel_button = QPushButton(translate_active_ui_text("Cancel"))
        self._cancel_button.clicked.connect(self.reject)
        self._apply_button = QPushButton(translate_active_ui_text("Apply to Character"))
        self._apply_button.setObjectName("EditorPrimaryButton")
        self._apply_button.setEnabled(False)
        self._apply_button.clicked.connect(self._start_import)
        buttons.addWidget(self._cancel_button)
        buttons.addWidget(self._apply_button)
        root.addLayout(buttons)

        self._path_edit.textChanged.connect(self._on_path_changed)

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            translate_active_ui_text("Choose a mocap file"),
            "",
            "Motion Capture & Packs (*.bvh *.glb *.gltf *.fbx *.fapspack *.motion)",
        )
        if path:
            self._path_edit.setText(path)

    def _on_path_changed(self, text: str) -> None:
        p = Path(text.strip()) if text.strip() else None
        if p is None or (not p.is_file() and not (p.is_dir() and list(p.glob("*.motion")))):
            self._apply_button.setEnabled(False)
            self._summary_label.setText(translate_active_ui_text(
                "Choose a valid .bvh, .glb, .gltf, .fbx, .fapspack, or .motion file."
            ))
            return
        self.load_file(p)

    def load_file(self, path: Path | str, *, animation: int = 0) -> None:
        """Inspect `path` cleanly and populate preset, take selector & editable bone-mapping table."""

        from cdmw.modding.mesh_native_fbx_motion import native_fbx_motion_available
        from tools.paa_motion.gltf_import import inspect_mocap_file

        p = Path(path)
        if self._path_edit.text().strip() != str(p):
            self._path_edit.blockSignals(True)
            self._path_edit.setText(str(p))
            self._path_edit.blockSignals(False)

        if p.suffix.lower() == ".fbx" and not native_fbx_motion_available():
            self._source_joints = ()
            self._mapping_table.setRowCount(0)
            self._mapping_section.set_expanded(False)
            self._set_takes(())
            self._summary_label.setText(translate_active_ui_text(
                "{name}: FBX file (converts via Blender and maps onto Bip01 on Apply)."
            ).format(name=p.name))
            self._apply_button.setEnabled(True)
            return

        try:
            info = inspect_mocap_file(p, self._skeleton, animation=animation)
        except Exception as exc:  # noqa: BLE001
            self._set_takes(())
            self._summary_label.setText(str(exc))
            self._apply_button.setEnabled(False)
            return

        self._set_takes(info.takes, selected=animation)
        self._source_joints = info.source_joints
        self._custom_mapping = dict(info.mapping)
        self._populate_mapping_table(info.source_joints, info.mapping)
        pct = int(round(info.coverage * 100))
        self._summary_label.setText(translate_active_ui_text(
            "Detected rig: {preset} · {matched} matched bone(s) · {pct}% core coverage · {dur:.2f} s ({frames} frames)."
        ).format(
            preset=info.preset,
            matched=len(info.mapping),
            pct=pct,
            dur=info.duration_s,
            frames=info.frame_count,
        ))
        self._mapping_section.set_expanded(info.preset == "unknown" or info.coverage < 0.5)
        self._apply_button.setEnabled(True)

    def _set_takes(self, takes: tuple[str, ...], *, selected: int = 0) -> None:
        self._take_combo.blockSignals(True)
        self._take_combo.clear()
        for name in takes:
            self._take_combo.addItem(name)
        visible = len(takes) > 1
        self._take_label.setVisible(visible)
        self._take_combo.setVisible(visible)
        if takes:
            self._take_combo.setCurrentIndex(min(max(0, selected), len(takes) - 1))
        self._take_combo.blockSignals(False)

    def _on_take_changed(self, index: int) -> None:
        if index < 0:
            return
        text = self._path_edit.text().strip()
        if text and Path(text).is_file():
            self.load_file(Path(text), animation=index)

    def _populate_mapping_table(self, source_joints: tuple[str, ...], mapping: Dict[str, str]) -> None:
        target_names = [""] + [b.name for b in getattr(self._skeleton, "bones", ()) or ()]
        self._mapping_table.setRowCount(len(source_joints))
        for row_idx, src in enumerate(source_joints):
            item = QTableWidgetItem(src)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._mapping_table.setItem(row_idx, 0, item)
            combo = QComboBox()
            combo.addItem("(unmapped)", "")
            for name in target_names[1:]:
                combo.addItem(name, name)
            chosen = mapping.get(src, "")
            idx = combo.findData(chosen)
            combo.setCurrentIndex(max(0, idx))
            combo.currentIndexChanged.connect(lambda _i, s=src, c=combo: self._on_map_changed(s, c))
            self._mapping_table.setCellWidget(row_idx, 1, combo)

    def _on_map_changed(self, source_joint: str, combo: QComboBox) -> None:
        target = str(combo.currentData() or "")
        self._custom_mapping[source_joint] = target

    def cleanup_options(self) -> MocapCleanupOptions:
        return MocapCleanupOptions(
            smoothing=self._smooth_slider.value() / 100.0,
            in_place=self._in_place_box.isChecked(),
            upper_body_only=self._upper_body_box.isChecked(),
            preserve_weapon_grip=self._preserve_grip_box.isChecked(),
            foot_ground_lock=self._foot_lock_box.isChecked(),
            loop_blend_frames=self._loop_spin.value(),
            mirror=self._mirror_box.isChecked(),
            speed=self._speed_spin.value(),
            fit_contacts=self._fit_contacts_box.isChecked(),
            body_clearance=self._fit_contacts_box.isChecked(),
            enforce_joint_limits=self._joint_limits_box.isChecked(),
        )

    def _start_import(self) -> None:
        from cdmw.modding.mesh_native_fbx_motion import native_fbx_motion_available

        path_text = self._path_edit.text().strip()
        if not path_text or not Path(path_text).is_file():
            return
        blender_exe = ""
        if Path(path_text).suffix.lower() == ".fbx" and not native_fbx_motion_available():
            blender_exe = self._blender_provider() if callable(self._blender_provider) else ""
            if not blender_exe:
                from cdmw.ui.new_item.blender_setting import blender_for_fbx, prompt_for_blender_executable

                blender_exe = blender_for_fbx() or prompt_for_blender_executable(self)
                if not blender_exe:
                    return

        self._cancel_worker()
        self._request_id += 1
        req_id = self._request_id
        self._stop_event = threading.Event()
        self._apply_button.setEnabled(False)
        self._browse_button.setEnabled(False)
        self._status_label.setText(translate_active_ui_text("Retargeting and cleaning up motion…"))
        self._status_label.setVisible(True)

        custom_map = dict(self._custom_mapping) if self._source_joints else None
        animation_idx = max(0, self._take_combo.currentIndex()) if self._take_combo.count() > 0 else 0
        thread = QThread()
        worker = _MocapImportWorker(
            req_id,
            path_text,
            self._skeleton,
            self._template,
            custom_map,
            self.cleanup_options(),
            self._base_clip,
            blender_exe,
            self._stop_event,
            animation=animation_idx,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_import_finished, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        from .background import schedule_release
        schedule_release(thread)
        release_worker_after_thread(thread, worker)
        self._active_thread = thread
        self._active_worker = worker
        thread.start()

    def _prune_stopping_threads(self) -> None:
        from shiboken6 import isValid

        kept: list[tuple[QThread, object]] = []
        for thread, worker in self._stopping_threads:
            try:
                if isValid(thread) and thread.isRunning():
                    kept.append((thread, worker))
            except RuntimeError:
                continue
        self._stopping_threads = kept

    def iter_shutdown_workers(self):
        from shiboken6 import isValid

        self._prune_stopping_threads()
        rows: list[tuple[str, QThread, object]] = []
        t = self._active_thread
        if t is not None:
            try:
                if isValid(t):
                    rows.append(("mocap_import", t, self._active_worker))
            except RuntimeError:
                pass
        for st, sw in self._stopping_threads:
            if all(st is not row[1] for row in rows):
                rows.append(("mocap_import", st, sw))
        return tuple(rows)

    def request_shutdown(self) -> None:
        from shiboken6 import isValid

        self._request_id += 1
        self._stop_event.set()
        for _name, t, _worker in self.iter_shutdown_workers():
            try:
                if isValid(t) and t.isRunning():
                    t.requestInterruption()
                    t.quit()
            except RuntimeError:
                continue

    @Slot(int, object, object, str)
    def _on_import_finished(self, request_id: int, report, raw_clip, error: str) -> None:
        if request_id != self._request_id:
            return
        self._active_thread = None
        self._active_worker = None
        self._apply_button.setEnabled(True)
        self._browse_button.setEnabled(True)
        if error:
            self._status_label.setText(error)
            QMessageBox.warning(self, translate_active_ui_text("Import Mocap Animation (Experimental)"), error)
            return
        self.result_clip = report.clip
        self.result_raw_clip = raw_clip
        self.result_label = Path(self._path_edit.text().strip()).stem or "mocap_clip"
        self.result_cleanup = self.cleanup_options()
        self.accept()

    def _cancel_worker(self) -> None:
        from shiboken6 import isValid

        self._request_id += 1
        self._stop_event.set()
        thread = self._active_thread
        worker = self._active_worker
        if thread is not None:
            try:
                if isValid(thread) and thread.isRunning():
                    thread.requestInterruption()
                    thread.quit()
                    self._stopping_threads.append((thread, worker))
            except RuntimeError:
                pass
        self._active_thread = None
        self._active_worker = None

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._cancel_worker()
        super().closeEvent(event)

    def reject(self) -> None:
        self._cancel_worker()
        super().reject()


__all__ = ["MocapImportDialog"]
