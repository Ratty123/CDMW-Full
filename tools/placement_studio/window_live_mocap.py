"""Live Webcam Puppet panel mixed into `PlacementStudioWindow` under Moves & Animation > Animate."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.mocap_models import resolve_model_path

if TYPE_CHECKING:
    from cdmw.workers.mocap_worker import MocapWorkerOwner


class LiveMocapMixin:
    """Real-time webcam skeleton puppeteering, tuning, recording, and 3D scrub-trimming."""

    def _init_live_mocap_state(self) -> None:
        self._live_mocap_owner: Optional[MocapWorkerOwner] = None
        self._live_mocap_active = False
        self._live_mocap_recording = False
        self._live_mocap_retargeter = None
        self._live_mocap_scrub_solver = None
        self._live_mocap_paint_pending = False
        self._live_mocap_pose_dirty = False
        self._live_mocap_latest_pose = None
        self._live_mocap_last_pose_time = 0.0
        self._live_mocap_sequence = None
        self._live_mocap_review_jpegs: tuple[bytes, ...] = ()
        self._live_mocap_camera_probe = None
        self._live_mocap_tracker_factory = None
        self._live_mocap_cache_dir: Optional[Path] = None
        self._live_mocap_local_override: Optional[Path] = None
        self._live_mocap_painted_connected = False
        self._live_mocap_weapon_syncing = False

    def _build_live_mocap_section(self) -> QWidget:
        from . import ui_kit as kit

        panel = QWidget()
        self._live_mocap_panel = panel
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 2)
        outer.setSpacing(3)

        form = kit.Form()

        # Compact webcam monitor (3D viewport remains full-size on the left!).
        self._live_mocap_preview = QLabel(translate_active_ui_text(
            "Starting live webcam monitor…"
        ))
        self._live_mocap_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._live_mocap_preview.setFixedHeight(115)
        self._live_mocap_preview.setStyleSheet(
            "background-color: #111317; color: #c8d0dc; padding: 6px; border: 1px solid #2b303a; border-radius: 6px;"
        )
        self._live_mocap_preview.setWordWrap(True)
        form.add_wide(self._live_mocap_preview)

        # Camera + Countdown row.
        self._live_mocap_camera_combo = QComboBox()
        self._live_mocap_camera_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._live_mocap_camera_combo.setMinimumContentsLength(14)
        self._live_mocap_camera_combo.currentIndexChanged.connect(self._on_live_mocap_camera_changed)
        self._live_mocap_countdown_combo = QComboBox()
        self._live_mocap_countdown_combo.addItem(translate_active_ui_text("No countdown"), 0)
        self._live_mocap_countdown_combo.addItem("3 s", 3)
        self._live_mocap_countdown_combo.addItem("5 s", 5)
        self._live_mocap_countdown_combo.setCurrentIndex(1)
        form.add("Camera", kit.row(self._live_mocap_camera_combo, self._live_mocap_countdown_combo))

        # On-demand BlazePose 3D model prompt (auto-hidden when cached).
        self._live_mocap_model_bar = QWidget()
        mb_lay = QVBoxLayout(self._live_mocap_model_bar)
        mb_lay.setContentsMargins(0, 0, 0, 0)
        mb_lay.setSpacing(4)
        self._live_mocap_model_status = QLabel(translate_active_ui_text(
            "Pose AI weights (~12 MB) needed for live tracking."
        ))
        self._live_mocap_model_status.setObjectName("HintLabel")
        self._live_mocap_model_status.setWordWrap(True)
        self._live_mocap_download_button = QPushButton(translate_active_ui_text("Download model (~12 MB)"))
        self._live_mocap_download_button.clicked.connect(self._start_live_mocap_download)
        self._live_mocap_progress = QProgressBar()
        self._live_mocap_progress.setRange(0, 100)
        self._live_mocap_progress.setVisible(False)
        mb_lay.addWidget(self._live_mocap_model_status)
        mb_lay.addWidget(kit.row(self._live_mocap_download_button))
        mb_lay.addWidget(self._live_mocap_progress)
        self._live_mocap_model_bar.setVisible(False)
        form.add_wide(self._live_mocap_model_bar)

        # Primary live controls row.
        self._live_mocap_record_button = QPushButton(translate_active_ui_text("Record"))
        self._live_mocap_record_button.setObjectName("EditorPrimaryButton")
        self._live_mocap_record_button.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._live_mocap_record_button.clicked.connect(self._toggle_live_mocap_recording)
        self._live_mocap_calibrate_button = QPushButton(translate_active_ui_text("Calibrate neutral"))
        self._live_mocap_calibrate_button.setToolTip(translate_active_ui_text(
            "Align your current facing angle straight forward on the 3D character."
        ))
        self._live_mocap_calibrate_button.clicked.connect(self._calibrate_live_mocap_neutral)
        self._live_mocap_detach_button = QPushButton(translate_active_ui_text("Stop live"))
        self._live_mocap_detach_button.clicked.connect(lambda: self._stop_live_mocap(hide_panel=True))
        form.add_wide(kit.row(
            self._live_mocap_record_button,
            self._live_mocap_calibrate_button,
            self._live_mocap_detach_button,
        ))

        # Weapon attach point preview toggle (hip/back sheath vs in hand) + active socket hint.
        self._live_mocap_weapon_combo = QComboBox()
        self._live_mocap_weapon_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._live_mocap_weapon_combo.setMinimumContentsLength(14)
        self._live_mocap_weapon_combo.addItem(translate_active_ui_text("in hand (held)"), "held")
        self._live_mocap_weapon_combo.addItem(translate_active_ui_text("put away (stowed)"), "stowed")
        self._live_mocap_weapon_combo.currentIndexChanged.connect(self._on_live_mocap_weapon_changed)
        self._live_mocap_socket_hint = kit.AutoHideHint("")
        form.add("Weapon", kit.row(self._live_mocap_weapon_combo))
        form.add_wide(self._live_mocap_socket_hint)

        # Live tuning controls.
        smooth_row = QHBoxLayout()
        smooth_row.setContentsMargins(0, 0, 0, 0)
        smooth_row.setSpacing(6)
        self._live_mocap_smooth_slider = QSlider(Qt.Orientation.Horizontal)
        self._live_mocap_smooth_slider.setRange(0, 100)
        self._live_mocap_smooth_slider.setValue(35)
        self._live_mocap_smooth_label = QLabel("35%")
        self._live_mocap_smooth_slider.valueChanged.connect(self._on_live_mocap_tuning_changed)
        smooth_row.addWidget(self._live_mocap_smooth_slider, 1)
        smooth_row.addWidget(self._live_mocap_smooth_label)
        form.add("Smoothing", smooth_row)

        self._live_mocap_upper_box = QCheckBox(translate_active_ui_text("Upper body only"))
        self._live_mocap_grip_box = QCheckBox(translate_active_ui_text("Keep weapon grip"))
        self._live_mocap_grip_box.setChecked(True)
        self._live_mocap_mirror_box = QCheckBox(translate_active_ui_text("Mirror L↔R"))
        self._live_mocap_foot_lock_box = QCheckBox(translate_active_ui_text("Lock feet to floor"))
        self._live_mocap_foot_lock_box.setChecked(True)
        for box in (
            self._live_mocap_upper_box,
            self._live_mocap_grip_box,
            self._live_mocap_mirror_box,
        ):
            box.toggled.connect(self._on_live_mocap_tuning_changed)
        form.add("Live tuning", kit.row(self._live_mocap_upper_box, self._live_mocap_grip_box))
        form.add("", kit.row(self._live_mocap_mirror_box, self._live_mocap_foot_lock_box))

        # Post-recording Review & Trim directly on the 3D rig.
        self._live_mocap_trim_widget = QWidget()
        tw_lay = QVBoxLayout(self._live_mocap_trim_widget)
        tw_lay.setContentsMargins(0, 4, 0, 0)
        tw_lay.setSpacing(4)

        scrub_row = QHBoxLayout()
        scrub_row.setContentsMargins(0, 0, 0, 0)
        scrub_row.setSpacing(6)
        self._live_mocap_scrub_slider = QSlider(Qt.Orientation.Horizontal)
        self._live_mocap_scrub_slider.setRange(0, 0)
        self._live_mocap_scrub_slider.valueChanged.connect(self._on_live_mocap_scrub)
        self._live_mocap_trim_summary = QLabel("")
        self._live_mocap_trim_summary.setObjectName("HintLabel")
        scrub_row.addWidget(self._live_mocap_scrub_slider, 1)
        scrub_row.addWidget(self._live_mocap_trim_summary)
        tw_lay.addLayout(scrub_row)

        io_row = QHBoxLayout()
        io_row.setContentsMargins(0, 0, 0, 0)
        io_row.setSpacing(4)
        self._live_mocap_in_spin = QDoubleSpinBox()
        self._live_mocap_in_spin.setRange(0.0, 600.0)
        self._live_mocap_in_spin.setSingleStep(0.1)
        self._live_mocap_in_spin.setDecimals(2)
        self._live_mocap_in_spin.setSuffix(" s")
        self._live_mocap_in_spin.valueChanged.connect(self._sync_live_mocap_trim_summary)
        self._live_mocap_set_in_button = QPushButton(translate_active_ui_text("Set In"))
        self._live_mocap_set_in_button.clicked.connect(self._set_live_mocap_in_here)

        self._live_mocap_out_spin = QDoubleSpinBox()
        self._live_mocap_out_spin.setRange(0.0, 600.0)
        self._live_mocap_out_spin.setSingleStep(0.1)
        self._live_mocap_out_spin.setDecimals(2)
        self._live_mocap_out_spin.setSuffix(" s")
        self._live_mocap_out_spin.valueChanged.connect(self._sync_live_mocap_trim_summary)
        self._live_mocap_set_out_button = QPushButton(translate_active_ui_text("Set Out"))
        self._live_mocap_set_out_button.clicked.connect(self._set_live_mocap_out_here)

        io_row.addWidget(kit.caption(translate_active_ui_text("In")))
        io_row.addWidget(self._live_mocap_in_spin)
        io_row.addWidget(self._live_mocap_set_in_button)
        io_row.addWidget(kit.caption(translate_active_ui_text("Out")))
        io_row.addWidget(self._live_mocap_out_spin)
        io_row.addWidget(self._live_mocap_set_out_button)
        tw_lay.addLayout(io_row)

        self._live_mocap_apply_button = QPushButton(translate_active_ui_text("Apply to Timeline"))
        self._live_mocap_apply_button.setObjectName("EditorPrimaryButton")
        self._live_mocap_apply_button.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._live_mocap_apply_button.clicked.connect(self._apply_live_mocap_to_timeline)
        self._live_mocap_retake_button = QPushButton(translate_active_ui_text("Retake"))
        self._live_mocap_retake_button.clicked.connect(self._retake_live_mocap)
        tw_lay.addWidget(kit.row(self._live_mocap_apply_button, self._live_mocap_retake_button))

        self._live_mocap_trim_widget.setVisible(False)
        form.add_wide(self._live_mocap_trim_widget)

        self._live_mocap_status = kit.AutoHideHint("")
        form.add_wide(self._live_mocap_status)

        outer.addWidget(kit.Section(translate_active_ui_text("Live Webcam Puppet (Experimental)"), form, expanded=True))
        panel.setVisible(False)
        return panel

    def _ensure_live_mocap_owner(self) -> MocapWorkerOwner:
        if self._live_mocap_owner is None:
            from cdmw.workers.mocap_worker import MocapWorkerOwner

            self._live_mocap_owner = MocapWorkerOwner(self)
        return self._live_mocap_owner

    def _active_live_model_path(self) -> Optional[Path]:
        return resolve_model_path(
            "fast_webcam",
            cache_dir=self._live_mocap_cache_dir,
            local_override=self._live_mocap_local_override,
        )

    def _sync_live_weapon_hint(self) -> None:
        if not self._tab_built("edit"):
            return
        mesh_role = getattr(self, "_mesh_role_box", None)
        if mesh_role is not None:
            role_data = mesh_role.currentData()
            self._live_mocap_weapon_syncing = True
            try:
                idx = self._live_mocap_weapon_combo.findData(role_data)
                if idx >= 0:
                    self._live_mocap_weapon_combo.setCurrentIndex(idx)
            finally:
                self._live_mocap_weapon_syncing = False

        session = getattr(self, "_session", None)
        part_name = getattr(self, "_selected_part", "")
        binding = session.binding(part_name) if (session is not None and hasattr(session, "binding") and part_name) else None
        if binding is not None and getattr(binding, "part", None) is not None:
            p = binding.part
            stowed = p.in_socket or "-"
            held = p.out_socket or "-"
            self._live_mocap_socket_hint.setText(translate_active_ui_text(
                f"Active sockets — Stowed: {stowed} · Held: {held}"
            ))
        else:
            self._live_mocap_socket_hint.setText(translate_active_ui_text(
                "Tip: choose a move in Moves and pick a Target clip below before recording."
            ))

    def _on_live_mocap_weapon_changed(self, _index: int) -> None:
        if self._live_mocap_weapon_syncing:
            return
        role = self._live_mocap_weapon_combo.currentData()
        mesh_role = getattr(self, "_mesh_role_box", None)
        if mesh_role is not None:
            idx = mesh_role.findData(role)
            if idx >= 0 and mesh_role.currentIndex() != idx:
                mesh_role.setCurrentIndex(idx)
        self._sync_live_weapon_hint()

    def _refresh_live_cameras(self) -> None:
        probe = self._live_mocap_camera_probe
        if probe is None:
            from cdmw.services.mocap_tracker import enumerate_cameras

            probe = enumerate_cameras
        cams = probe()
        self._live_mocap_camera_combo.blockSignals(True)
        try:
            self._live_mocap_camera_combo.clear()
            for cam in cams:
                self._live_mocap_camera_combo.addItem(cam.label, cam.index)
        finally:
            self._live_mocap_camera_combo.blockSignals(False)
        if not cams:
            self._live_mocap_status.setText(translate_active_ui_text("No webcam detected on this PC."))
            # The picture area said "Starting live webcam monitor…" for as long as the panel was open.
            self._live_mocap_preview.setText(translate_active_ui_text("No webcam detected on this PC."))

    def _on_live_mocap_camera_changed(self, _index: int) -> None:
        if self._live_mocap_active and not self._live_mocap_recording and self._live_mocap_camera_combo.count() > 0:
            self._start_live_mocap_stream()

    def _toggle_live_mocap_panel(self) -> None:
        if not self._tab_built("edit"):
            return
        if not self._live_mocap_panel.isHidden():
            self._stop_live_mocap(hide_panel=True)
            return

        from tools.paa_motion.retarget import is_humanoid_skeleton

        skeleton = self._editor_skeleton()
        ok, reason = is_humanoid_skeleton(skeleton)
        if not ok:
            QMessageBox.warning(self, translate_active_ui_text("Live Webcam Puppet (Experimental)"), reason)
            return

        stop_pb = getattr(self, "_stop_playback", None)
        if callable(stop_pb):
            stop_pb()

        self._live_mocap_panel.setVisible(True)
        self._live_mocap_toggle_button.setText(translate_active_ui_text("Close Live Puppet"))
        self._sync_live_weapon_hint()
        self._refresh_live_cameras()
        self._build_live_retargeter(skeleton)
        from PySide6.QtWidgets import QScrollArea
        parent = self._live_mocap_panel.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(self._live_mocap_panel, 0, 12)
                break
            parent = parent.parentWidget()

        if self._live_mocap_camera_combo.count() > 0:
            self._start_live_mocap_stream()
        else:
            self._live_mocap_record_button.setEnabled(False)

    def _build_live_retargeter(self, skeleton) -> None:
        from tools.paa_motion.retarget import LiveLandmarkRetargeter

        base_clip = None
        if getattr(self, "_clip_edit", None) is not None:
            base_clip = self._clip_edit.base
        elif getattr(self, "_playback", None) is not None and self._playback.loaded:
            base_clip = self._playback.clip
        base_frame = float(self._playback.frame) if getattr(self, "_playback", None) is not None else 0.0
        self._live_mocap_retargeter = LiveLandmarkRetargeter(skeleton, base_clip=base_clip, base_frame=base_frame)
        self._live_mocap_scrub_solver = LiveLandmarkRetargeter(skeleton, base_clip=base_clip, base_frame=base_frame)

    def _start_live_mocap_stream(self, *, auto_record: bool = False, countdown_seconds: int = 0) -> None:
        if self._live_mocap_camera_combo.count() == 0:
            return
        model_path = self._active_live_model_path()
        has_model = model_path is not None
        self._live_mocap_model_bar.setVisible(not has_model)
        self._live_mocap_record_button.setEnabled(has_model)
        self._live_mocap_calibrate_button.setEnabled(has_model)
        self._live_mocap_trim_widget.setVisible(False)
        self._live_mocap_sequence = None
        self._live_mocap_review_jpegs = ()
        self._live_mocap_latest_pose = None
        self._live_mocap_paint_pending = False
        self._live_mocap_last_pose_time = 0.0
        self._live_mocap_active = True
        self._live_mocap_recording = bool(auto_record)
        self._live_mocap_record_button.setText(translate_active_ui_text("Stop" if auto_record else "Record"))

        viewport = getattr(self, "_viewport", None)
        if viewport is not None:
            if not self._live_mocap_painted_connected:
                viewport.frame_painted.connect(self._on_live_mocap_painted)
                self._live_mocap_painted_connected = True
            if hasattr(viewport, "set_moving"):
                viewport.set_moving(True)

        cam_idx = int(self._live_mocap_camera_combo.currentData() or 0)
        owner = self._ensure_live_mocap_owner()
        owner.start_webcam(
            cam_idx,
            str(model_path) if model_path is not None else None,
            "fast_webcam",
            countdown_seconds=countdown_seconds,
            auto_record=auto_record,
            mirror_preview=True,
            tracker_factory=self._live_mocap_tracker_factory,
            on_frame=self._on_live_mocap_frame,
            on_pose=self._on_live_mocap_pose,
            on_countdown=self._on_live_mocap_countdown,
            on_finished=self._on_live_mocap_finished,
        )
        if not has_model:
            self._live_mocap_status.setText(translate_active_ui_text(
                "Webcam preview active — download BlazePose 3D (~12 MB) above to drive the skeleton live."
            ))
        elif not auto_record:
            self._live_mocap_status.setText(translate_active_ui_text(
                "Live attached to skeleton! Move in front of your camera, tweak filters or Weapon stowed/held, then press Record."
            ))

    def _start_live_mocap_download(self) -> None:
        self._stop_live_mocap(hide_panel=False, restore_pose=False)
        self._live_mocap_download_button.setEnabled(False)
        self._live_mocap_progress.setRange(0, 100)
        self._live_mocap_progress.setValue(0)
        self._live_mocap_progress.setVisible(True)
        self._live_mocap_status.setText(translate_active_ui_text("Downloading BlazePose 3D pose model…"))
        owner = self._ensure_live_mocap_owner()
        owner.start_download(
            "fast_webcam",
            cache_dir=self._live_mocap_cache_dir,
            on_progress=self._on_live_mocap_download_progress,
            on_finished=self._on_live_mocap_download_finished,
        )

    @Slot(int, int, int)
    def _on_live_mocap_download_progress(self, req_id: int, rec: int, total: int) -> None:
        if self._live_mocap_owner is None or req_id != self._live_mocap_owner.current_request_id():
            return
        if total > 0:
            self._live_mocap_progress.setValue(min(100, int(rec * 100 / total)))

    @Slot(int, str, str)
    def _on_live_mocap_download_finished(self, req_id: int, _path: str, error: str) -> None:
        if self._live_mocap_owner is None or req_id != self._live_mocap_owner.current_request_id():
            return
        self._live_mocap_progress.setVisible(False)
        self._live_mocap_download_button.setEnabled(True)
        if error:
            self._live_mocap_status.setText(error)
            QMessageBox.warning(self, translate_active_ui_text("Download Pose Model"), error)
            return
        if self._live_mocap_panel.isVisible() and self._live_mocap_camera_combo.count() > 0:
            self._start_live_mocap_stream()

    @Slot(int, bytes, int, int)
    def _on_live_mocap_frame(self, req_id: int, rgb: bytes, w: int, h: int) -> None:
        if self._live_mocap_owner is None or req_id != self._live_mocap_owner.current_request_id():
            return
        if not rgb or w <= 0 or h <= 0 or not self._live_mocap_panel.isVisible():
            return
        img = QImage(rgb, w, h, w * 3, QImage.Format.Format_RGB888)
        pix = QPixmap.fromImage(img).scaled(
            self._live_mocap_preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._live_mocap_preview.setPixmap(pix)

    @Slot(int, object)
    def _on_live_mocap_pose(self, req_id: int, pose_frame) -> None:
        if (
            self._live_mocap_owner is None
            or req_id != self._live_mocap_owner.current_request_id()
            or not self._live_mocap_active
            or pose_frame is None
        ):
            return
        self._live_mocap_latest_pose = pose_frame
        if self._live_mocap_paint_pending:
            self._live_mocap_pose_dirty = True
            return
        self._live_mocap_pose_dirty = False
        self._apply_live_pose_to_viewport(pose_frame)

    def _on_live_mocap_painted(self, _seconds: float) -> None:
        if not self._live_mocap_active:
            self._live_mocap_paint_pending = False
            self._live_mocap_pose_dirty = False
            return
        self._live_mocap_paint_pending = False
        if self._live_mocap_pose_dirty and self._live_mocap_latest_pose is not None:
            self._live_mocap_pose_dirty = False
            self._apply_live_pose_to_viewport(self._live_mocap_latest_pose)

    def _apply_live_pose_to_viewport(self, pose_frame, *, solver=None) -> None:
        session = getattr(self, "_session", None)
        retargeter = solver or self._live_mocap_retargeter
        if session is None or retargeter is None or pose_frame is None:
            return
        now = time.monotonic()
        dt = (now - self._live_mocap_last_pose_time) if self._live_mocap_last_pose_time > 0 else (1.0 / 30.0)
        self._live_mocap_last_pose_time = now
        matrices, _legs = retargeter.solve_frame(
            pose_frame,
            dt=max(1.0 / 120.0, min(0.2, dt)),
            smoothing=self._live_mocap_smooth_slider.value() / 100.0,
            upper_body_only=self._live_mocap_upper_box.isChecked(),
            preserve_weapon_grip=self._live_mocap_grip_box.isChecked(),
            mirror=self._live_mocap_mirror_box.isChecked(),
        )
        session.apply_pose_matrices(matrices)
        if self._live_mocap_active:
            self._live_mocap_paint_pending = True
        self._refresh_scene()

    def _calibrate_live_mocap_neutral(self) -> None:
        if self._live_mocap_retargeter is not None:
            self._live_mocap_retargeter.calibrate_neutral()
            if self._live_mocap_scrub_solver is not None:
                self._live_mocap_scrub_solver.set_neutral_yaw_inv(self._live_mocap_retargeter.neutral_yaw_inv)
            self._live_mocap_status.setText(translate_active_ui_text(
                "Calibrated neutral facing direction to your current stance."
            ))

    def _on_live_mocap_tuning_changed(self, *_args) -> None:
        self._live_mocap_smooth_label.setText(f"{self._live_mocap_smooth_slider.value()}%")
        if self._live_mocap_active and self._live_mocap_latest_pose is not None and not self._live_mocap_paint_pending:
            self._apply_live_pose_to_viewport(self._live_mocap_latest_pose)
        elif self._live_mocap_sequence is not None and self._live_mocap_trim_widget.isVisible():
            self._on_live_mocap_scrub(self._live_mocap_scrub_slider.value())

    def _toggle_live_mocap_recording(self) -> None:
        if self._live_mocap_recording:
            self._live_mocap_recording = False
            self._live_mocap_record_button.setText(translate_active_ui_text("Record"))
            self._live_mocap_status.setText(translate_active_ui_text("Finalizing recorded take…"))
            if self._live_mocap_owner is not None:
                self._live_mocap_owner.stop_webcam_and_collect()
            return
        if self._active_live_model_path() is None or self._live_mocap_camera_combo.count() == 0:
            return
        countdown = int(self._live_mocap_countdown_combo.currentData() or 0)
        self._live_mocap_trim_widget.setVisible(False)
        self._live_mocap_sequence = None
        self._live_mocap_review_jpegs = ()
        self._live_mocap_recording = True
        self._live_mocap_record_button.setText(translate_active_ui_text("Stop"))
        owner = self._ensure_live_mocap_owner()
        if self._live_mocap_active and owner.begin_webcam_recording(countdown):
            self._on_live_mocap_countdown(owner.current_request_id(), countdown)
            return
        self._start_live_mocap_stream(auto_record=True, countdown_seconds=countdown)

    @Slot(int, int)
    def _on_live_mocap_countdown(self, req_id: int, seconds_left: int) -> None:
        if self._live_mocap_owner is None or req_id != self._live_mocap_owner.current_request_id():
            return
        if seconds_left > 0:
            self._live_mocap_status.setText(translate_active_ui_text(
                f"Get ready… recording starts in {seconds_left} s"
            ))
        else:
            self._live_mocap_status.setText(translate_active_ui_text(
                "Recording live onto the 3D character… press Stop when done."
            ))

    @Slot(int, object, str)
    def _on_live_mocap_finished(self, req_id: int, seq, error: str) -> None:
        if self._live_mocap_owner is None or req_id != self._live_mocap_owner.current_request_id():
            return
        self._live_mocap_active = False
        self._live_mocap_recording = False
        self._live_mocap_paint_pending = False
        self._live_mocap_record_button.setText(translate_active_ui_text("Record"))
        viewport = getattr(self, "_viewport", None)
        if viewport is not None and hasattr(viewport, "set_moving"):
            viewport.set_moving(False)
        if error:
            self._live_mocap_status.setText(error)
            QMessageBox.warning(self, translate_active_ui_text("Live Webcam Puppet (Experimental)"), error)
            return
        if seq is None or not seq.frames:
            self._live_mocap_sequence = None
            self._live_mocap_review_jpegs = ()
            self._live_mocap_trim_widget.setVisible(False)
            self._live_mocap_status.setText(translate_active_ui_text(
                "No human pose was detected in the captured take."
            ))
            return
        self._live_mocap_sequence = seq
        self._live_mocap_review_jpegs = tuple(getattr(seq, "preview_jpegs", ()) or ())
        t0 = seq.frames[0].timestamp_s
        dur = max(0.05, seq.frames[-1].timestamp_s - t0)
        self._live_mocap_in_spin.blockSignals(True)
        self._live_mocap_out_spin.blockSignals(True)
        self._live_mocap_scrub_slider.blockSignals(True)
        try:
            self._live_mocap_in_spin.setRange(0.0, dur)
            self._live_mocap_out_spin.setRange(0.0, dur)
            self._live_mocap_in_spin.setValue(0.0)
            self._live_mocap_out_spin.setValue(dur)
            self._live_mocap_scrub_slider.setRange(0, max(0, len(seq.frames) - 1))
            self._live_mocap_scrub_slider.setValue(0)
        finally:
            self._live_mocap_in_spin.blockSignals(False)
            self._live_mocap_out_spin.blockSignals(False)
            self._live_mocap_scrub_slider.blockSignals(False)
        self._live_mocap_trim_widget.setVisible(True)
        self._on_live_mocap_scrub(0)
        self._live_mocap_status.setText(translate_active_ui_text(
            f"Recorded {len(seq.frames)} frame(s). Scrub on the 3D character, set In / Out, then click Apply to Timeline."
        ))

    def _on_live_mocap_scrub(self, frame_idx: int) -> None:
        self._sync_live_mocap_trim_summary()
        if self._live_mocap_sequence is None or not self._live_mocap_sequence.frames:
            return
        idx = max(0, min(len(self._live_mocap_sequence.frames) - 1, frame_idx))
        if idx < len(self._live_mocap_review_jpegs):
            jpg = self._live_mocap_review_jpegs[idx]
            if jpg:
                img = QImage.fromData(jpg, "JPG")
                if not img.isNull():
                    pix = QPixmap.fromImage(img).scaled(
                        self._live_mocap_preview.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self._live_mocap_preview.setPixmap(pix)
        # Also pose the 3D character right in the main viewport!
        if self._live_mocap_scrub_solver is not None:
            self._live_mocap_scrub_solver.reset(keep_calibration=True)
            self._apply_live_pose_to_viewport(
                self._live_mocap_sequence.frames[idx],
                solver=self._live_mocap_scrub_solver,
            )

    def _set_live_mocap_in_here(self) -> None:
        if self._live_mocap_sequence is None or not self._live_mocap_sequence.frames:
            return
        frames = self._live_mocap_sequence.frames
        idx = max(0, min(len(frames) - 1, self._live_mocap_scrub_slider.value()))
        t_here = max(0.0, frames[idx].timestamp_s - frames[0].timestamp_s)
        self._live_mocap_in_spin.setValue(min(t_here, max(0.0, self._live_mocap_out_spin.value() - 0.1)))

    def _set_live_mocap_out_here(self) -> None:
        if self._live_mocap_sequence is None or not self._live_mocap_sequence.frames:
            return
        frames = self._live_mocap_sequence.frames
        idx = max(0, min(len(frames) - 1, self._live_mocap_scrub_slider.value()))
        t_here = max(0.0, frames[idx].timestamp_s - frames[0].timestamp_s)
        self._live_mocap_out_spin.setValue(max(t_here, self._live_mocap_in_spin.value() + 0.1))

    def _sync_live_mocap_trim_summary(self) -> None:
        if self._live_mocap_sequence is None or not self._live_mocap_sequence.frames:
            self._live_mocap_trim_summary.setText("")
            return
        frames = self._live_mocap_sequence.frames
        idx = max(0, min(len(frames) - 1, self._live_mocap_scrub_slider.value()))
        cur_s = max(0.0, frames[idx].timestamp_s - frames[0].timestamp_s)
        span = max(0.0, self._live_mocap_out_spin.value() - self._live_mocap_in_spin.value())
        self._live_mocap_trim_summary.setText(translate_active_ui_text(f"{cur_s:.2f} s  ({span:.2f} s kept)"))

    def _retake_live_mocap(self) -> None:
        self._live_mocap_sequence = None
        self._live_mocap_review_jpegs = ()
        self._live_mocap_trim_widget.setVisible(False)
        if self._live_mocap_camera_combo.count() > 0:
            self._start_live_mocap_stream()

    def _apply_live_mocap_to_timeline(self) -> None:
        if self._live_mocap_sequence is None or not self._live_mocap_sequence.frames:
            return
        skeleton = self._editor_skeleton()
        if skeleton is None:
            return
        frames = list(self._live_mocap_sequence.frames)
        t0 = frames[0].timestamp_s
        in_s = self._live_mocap_in_spin.value()
        out_s = self._live_mocap_out_spin.value()
        sliced = [
            f for f in frames
            if (t0 + in_s - 1e-4) <= f.timestamp_s <= (t0 + out_s + 1e-4)
        ]
        if len(sliced) < 2:
            QMessageBox.warning(
                self,
                translate_active_ui_text("Trim Recording"),
                translate_active_ui_text("Keep at least 2 frames between In and Out before applying."),
            )
            return
        base_t = sliced[0].timestamp_s
        rebased = [replace(f, timestamp_s=f.timestamp_s - base_t) for f in sliced]

        from tools.paa_motion.mocap_cleanup import MocapCleanupOptions, apply_mocap_cleanup
        from tools.paa_motion.pose import IDENTITY_QUAT
        from tools.paa_motion.retarget import retarget_landmarks_to_clip

        template = self._clip_edit.base if self._clip_edit is not None else (
            self._playback.clip if self._playback.loaded else None
        )
        opts = MocapCleanupOptions(
            smoothing=self._live_mocap_smooth_slider.value() / 100.0,
            upper_body_only=self._live_mocap_upper_box.isChecked(),
            preserve_weapon_grip=self._live_mocap_grip_box.isChecked(),
            foot_ground_lock=self._live_mocap_foot_lock_box.isChecked(),
            mirror=self._live_mocap_mirror_box.isChecked(),
        )
        cal_rot = (
            self._live_mocap_retargeter.neutral_yaw_inv
            if self._live_mocap_retargeter is not None
            else IDENTITY_QUAT
        )
        try:
            rep = retarget_landmarks_to_clip(
                rebased,
                self._live_mocap_sequence.fps,
                skeleton,
                template,
                extra_rotation=cal_rot,
            )
            cleaned = apply_mocap_cleanup(rep.clip, skeleton, opts, base_clip=template)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, translate_active_ui_text("Live Webcam Puppet (Experimental)"), str(exc))
            return
        self._stop_live_mocap(hide_panel=True, restore_pose=False)
        self._apply_mocap_result(cleaned, "live_webcam", opts, raw_clip=rep.clip)

    def _stop_live_mocap(self, *, hide_panel: bool = False, restore_pose: bool = True) -> None:
        self._live_mocap_active = False
        self._live_mocap_recording = False
        self._live_mocap_paint_pending = False
        self._live_mocap_pose_dirty = False
        self._live_mocap_latest_pose = None
        if self._live_mocap_owner is not None:
            self._live_mocap_owner.stop_active()
        viewport = getattr(self, "_viewport", None)
        if viewport is not None and hasattr(viewport, "set_moving"):
            viewport.set_moving(False)
        if self._tab_built("edit"):
            self._live_mocap_record_button.setText(translate_active_ui_text("Record"))
            if hide_panel:
                self._live_mocap_panel.setVisible(False)
                self._live_mocap_toggle_button.setText(translate_active_ui_text("Live Webcam Puppet (Experimental)"))
        if restore_pose:
            if getattr(self, "_playback", None) is not None and self._playback.loaded:
                apply_fn = getattr(self, "_apply_playback_frame", None)
                if callable(apply_fn):
                    apply_fn()
            elif getattr(self, "_session", None) is not None:
                self._session.clear_pose()
                self._refresh_scene()


__all__ = ["LiveMocapMixin"]
