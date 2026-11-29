"""Motion Capture Studio dialog: record webcam or track a video file onto `Bip01`."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.mocap_models import (
    MOCAP_MODEL_SPECS,
    register_local_model,
    resolve_model_path,
)
from tools.paa_motion.mocap_cleanup import MocapCleanupOptions
from tools.paa_motion.mocap_cleanup import apply_mocap_cleanup
from tools.paa_motion.retarget import retarget_landmarks_to_clip

from . import ui_kit as kit


class MocapStudioDialog(QDialog):
    """Capture from a video file or live webcam, clean up the tracking, and apply to the character."""

    def __init__(
        self,
        skeleton,
        *,
        template=None,
        base_clip=None,
        tracker_factory: Optional[Callable[[str, str], object]] = None,
        cache_dir: Optional[Path] = None,
        camera_probe=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(translate_active_ui_text("Motion Capture Studio (Experimental)"))
        self.resize(980, 660)
        from cdmw.workers.mocap_worker import MocapWorkerOwner

        self._skeleton = skeleton
        self._template = template
        self._base_clip = base_clip
        self._tracker_factory = tracker_factory
        self._cache_dir = cache_dir
        self._camera_probe = camera_probe
        self._owner = MocapWorkerOwner(self)
        self._local_model_overrides: dict[str, Path] = {}
        self._video_path: Optional[Path] = None
        self._video_duration = 0.0
        self._pose_sequence = None
        self._recording_active = False
        self._webcam_preview_active = False
        self._webcam_review_jpegs: tuple[bytes, ...] = ()

        self.result_clip = None
        self.result_raw_clip = None
        self.result_label = ""
        self.result_cleanup: Optional[MocapCleanupOptions] = None

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        # Left column: Live Video / Webcam preview + source controls.
        left = QVBoxLayout()
        left.setSpacing(8)
        self._source_switch = kit.Segmented((
            ("video", translate_active_ui_text("Video file"), translate_active_ui_text("Load an .mp4, .mov, .mkv, or .avi recording.")),
            ("webcam", translate_active_ui_text("Webcam"), translate_active_ui_text("Record directly from your webcam with a countdown.")),
        ), value="video")
        self._source_switch.changed.connect(self._on_source_changed)
        left.addWidget(self._source_switch)

        self._preview_label = QLabel(translate_active_ui_text("Load a video or start your webcam to preview tracking."))
        self._preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_label.setMinimumSize(460, 320)
        self._preview_label.setStyleSheet("background-color: #111317; border: 1px solid #2b303a; border-radius: 6px;")
        self._preview_label.setWordWrap(True)
        left.addWidget(self._preview_label, 1)

        # Video source row + In/Out trimmer.
        self._video_controls = QWidget()
        v_lay = QVBoxLayout(self._video_controls)
        v_lay.setContentsMargins(0, 0, 0, 0)
        v_lay.setSpacing(6)
        self._video_pick_button = QPushButton(translate_active_ui_text("Choose video (.mp4 / .mov)…"))
        self._video_pick_button.clicked.connect(self._pick_video)
        self._video_name_label = QLabel(translate_active_ui_text("No video chosen"))
        self._video_name_label.setObjectName("HintLabel")
        v_lay.addWidget(kit.row(self._video_pick_button, self._video_name_label, stretch=False))

        trim_row = QHBoxLayout()
        trim_row.setContentsMargins(0, 0, 0, 0)
        trim_row.setSpacing(6)
        self._trim_start_spin = QDoubleSpinBox()
        self._trim_start_spin.setRange(0.0, 600.0)
        self._trim_start_spin.setSuffix(" s")
        self._trim_end_spin = QDoubleSpinBox()
        self._trim_end_spin.setRange(0.0, 600.0)
        self._trim_end_spin.setSuffix(" s")
        self._scrub_slider = QSlider(Qt.Orientation.Horizontal)
        self._scrub_slider.setRange(0, 0)
        self._scrub_slider.valueChanged.connect(self._on_scrub_video)
        trim_row.addWidget(kit.caption(translate_active_ui_text("In")))
        trim_row.addWidget(self._trim_start_spin)
        trim_row.addWidget(kit.caption(translate_active_ui_text("Out")))
        trim_row.addWidget(self._trim_end_spin)
        trim_row.addWidget(self._scrub_slider, 1)
        v_lay.addLayout(trim_row)
        left.addWidget(self._video_controls)

        # Webcam controls.
        self._webcam_controls = QWidget()
        w_outer = QVBoxLayout(self._webcam_controls)
        w_outer.setContentsMargins(0, 0, 0, 0)
        w_outer.setSpacing(6)

        w_lay = QHBoxLayout()
        w_lay.setContentsMargins(0, 0, 0, 0)
        w_lay.setSpacing(6)
        self._camera_combo = QComboBox()
        self._camera_combo.currentIndexChanged.connect(self._on_camera_changed)
        self._countdown_combo = QComboBox()
        self._countdown_combo.addItem(translate_active_ui_text("No countdown"), 0)
        self._countdown_combo.addItem("3 s", 3)
        self._countdown_combo.addItem("5 s", 5)
        self._countdown_combo.setCurrentIndex(1)
        self._record_button = QPushButton(translate_active_ui_text("Start recording"))
        self._record_button.setObjectName("EditorPrimaryButton")
        self._record_button.clicked.connect(self._toggle_webcam_recording)
        w_lay.addWidget(self._camera_combo, 1)
        w_lay.addWidget(self._countdown_combo)
        w_lay.addWidget(self._record_button)
        w_outer.addLayout(w_lay)

        # Post-recording webcam review & In/Out trimmer (shown after Stop recording).
        self._webcam_trim_widget = QWidget()
        wt_lay = QVBoxLayout(self._webcam_trim_widget)
        wt_lay.setContentsMargins(0, 0, 0, 0)
        wt_lay.setSpacing(4)

        wb_scrub_row = QHBoxLayout()
        wb_scrub_row.setContentsMargins(0, 0, 0, 0)
        wb_scrub_row.setSpacing(6)
        self._wb_scrub_slider = QSlider(Qt.Orientation.Horizontal)
        self._wb_scrub_slider.setRange(0, 0)
        self._wb_scrub_slider.valueChanged.connect(self._on_wb_scrub)
        self._wb_trim_summary = QLabel("")
        self._wb_trim_summary.setObjectName("HintLabel")
        wb_scrub_row.addWidget(self._wb_scrub_slider, 1)
        wb_scrub_row.addWidget(self._wb_trim_summary)
        wt_lay.addLayout(wb_scrub_row)

        wb_trim_row = QHBoxLayout()
        wb_trim_row.setContentsMargins(0, 0, 0, 0)
        wb_trim_row.setSpacing(6)
        self._wb_trim_in_spin = QDoubleSpinBox()
        self._wb_trim_in_spin.setRange(0.0, 600.0)
        self._wb_trim_in_spin.setSingleStep(0.1)
        self._wb_trim_in_spin.setDecimals(2)
        self._wb_trim_in_spin.setSuffix(" s")
        self._wb_trim_in_spin.valueChanged.connect(self._sync_wb_trim_summary)
        self._wb_set_in_button = QPushButton(translate_active_ui_text("Set In"))
        self._wb_set_in_button.clicked.connect(self._set_wb_trim_in_here)

        self._wb_trim_out_spin = QDoubleSpinBox()
        self._wb_trim_out_spin.setRange(0.0, 600.0)
        self._wb_trim_out_spin.setSingleStep(0.1)
        self._wb_trim_out_spin.setDecimals(2)
        self._wb_trim_out_spin.setSuffix(" s")
        self._wb_trim_out_spin.valueChanged.connect(self._sync_wb_trim_summary)
        self._wb_set_out_button = QPushButton(translate_active_ui_text("Set Out"))
        self._wb_set_out_button.clicked.connect(self._set_wb_trim_out_here)

        wb_trim_row.addWidget(kit.caption(translate_active_ui_text("In")))
        wb_trim_row.addWidget(self._wb_trim_in_spin)
        wb_trim_row.addWidget(self._wb_set_in_button)
        wb_trim_row.addWidget(kit.caption(translate_active_ui_text("Out")))
        wb_trim_row.addWidget(self._wb_trim_out_spin)
        wb_trim_row.addWidget(self._wb_set_out_button)
        wb_trim_row.addStretch(1)
        wt_lay.addLayout(wb_trim_row)
        self._webcam_trim_widget.setVisible(False)
        w_outer.addWidget(self._webcam_trim_widget)

        self._webcam_controls.setVisible(False)
        left.addWidget(self._webcam_controls)

        self._track_progress = QProgressBar()
        self._track_progress.setRange(0, 100)
        self._track_progress.setVisible(False)
        left.addWidget(self._track_progress)

        self._status_label = QLabel("")
        self._status_label.setObjectName("HintLabel")
        self._status_label.setWordWrap(True)
        left.addWidget(self._status_label)

        root.addLayout(left, 3)

        # Right column: Pose AI model + Motion Cleanup + Actions.
        right = QVBoxLayout()
        right.setSpacing(8)

        model_form = kit.Form()
        self._tier_combo = QComboBox()
        for spec in MOCAP_MODEL_SPECS:
            self._tier_combo.addItem(translate_active_ui_text(spec.label), spec.tier_id)
        self._tier_combo.currentIndexChanged.connect(self._sync_model_status)
        model_form.add(translate_active_ui_text("Tracking quality"), self._tier_combo)

        self._model_status_label = QLabel("")
        self._model_status_label.setObjectName("HintLabel")
        self._model_status_label.setWordWrap(True)
        model_form.add_wide(self._model_status_label)

        self._download_model_button = QPushButton(translate_active_ui_text("Download model"))
        self._download_model_button.clicked.connect(self._start_model_download)
        self._local_model_button = QPushButton(translate_active_ui_text("Use local .onnx…"))
        self._local_model_button.clicked.connect(self._choose_local_model)
        model_form.add(translate_active_ui_text("Weights"), kit.row(self._download_model_button, self._local_model_button))
        right.addWidget(kit.Section(translate_active_ui_text("Pose AI Model"), model_form, expanded=True))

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

        self._upper_body_box = QCheckBox(translate_active_ui_text("Upper body only (keep game legs)"))
        self._preserve_grip_box = QCheckBox(translate_active_ui_text("Preserve weapon hand && finger grip"))
        self._preserve_grip_box.setChecked(True)
        self._foot_lock_box = QCheckBox(translate_active_ui_text("Lock feet to floor"))
        self._foot_lock_box.setChecked(True)
        self._in_place_box = QCheckBox(translate_active_ui_text("Lock in place (no ground drift)"))
        self._mirror_box = QCheckBox(translate_active_ui_text("Mirror left && right"))
        cleanup_form.add_wide(self._upper_body_box)
        cleanup_form.add_wide(self._preserve_grip_box)
        cleanup_form.add_wide(self._foot_lock_box)
        cleanup_form.add_wide(self._in_place_box)
        cleanup_form.add_wide(self._mirror_box)

        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(0.2, 4.0)
        self._speed_spin.setSingleStep(0.1)
        self._speed_spin.setValue(1.0)
        self._speed_spin.setSuffix("×")
        self._loop_spin = QSpinBox()
        self._loop_spin.setRange(0, 30)
        self._loop_spin.setValue(0)
        self._loop_spin.setSuffix(" f")
        cleanup_form.add(translate_active_ui_text("Speed"), self._speed_spin)
        cleanup_form.add(translate_active_ui_text("Loop blend"), self._loop_spin)
        right.addWidget(kit.Section(translate_active_ui_text("Motion Cleanup"), cleanup_form, expanded=True))

        right.addStretch(1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self._cancel_button = QPushButton(translate_active_ui_text("Cancel"))
        self._cancel_button.clicked.connect(self.reject)
        self._track_button = QPushButton(translate_active_ui_text("Track Video"))
        self._track_button.setEnabled(False)
        self._track_button.clicked.connect(self._start_video_track)
        self._apply_button = QPushButton(translate_active_ui_text("Apply to Character"))
        self._apply_button.setObjectName("EditorPrimaryButton")
        self._apply_button.setEnabled(False)
        self._apply_button.clicked.connect(self._apply_sequence)
        actions.addWidget(self._cancel_button)
        actions.addStretch(1)
        actions.addWidget(self._track_button)
        actions.addWidget(self._apply_button)
        right.addLayout(actions)

        root.addLayout(right, 2)
        self._sync_model_status()

    def _current_tier(self) -> str:
        return str(self._tier_combo.currentData() or "fast_webcam")

    def _active_model_path(self) -> Optional[Path]:
        tier = self._current_tier()
        return resolve_model_path(
            tier,
            cache_dir=self._cache_dir,
            local_override=self._local_model_overrides.get(tier),
        )

    def _sync_model_status(self) -> None:
        path = self._active_model_path()
        if path is not None:
            self._model_status_label.setText(translate_active_ui_text(f"Ready: {path.name}"))
            self._download_model_button.setEnabled(False)
        else:
            from cdmw.services.mocap_models import get_model_spec

            spec = get_model_spec(self._current_tier())
            mb = spec.size_bytes / (1024 * 1024)
            self._model_status_label.setText(translate_active_ui_text(
                f"{spec.description} Download needed (~{mb:.0f} MB) or choose a local .onnx file."
            ))
            self._download_model_button.setEnabled(True)
        self._sync_action_buttons()
        if (
            self._source_switch.value() == "webcam"
            and not self._recording_active
            and self._pose_sequence is None
            and self._camera_combo.count() > 0
        ):
            self._start_webcam_live_preview()

    def _sync_action_buttons(self) -> None:
        has_model = self._active_model_path() is not None
        on_video = self._source_switch.value() == "video"
        self._track_button.setVisible(on_video)
        self._track_button.setEnabled(on_video and has_model and self._video_path is not None)
        self._record_button.setEnabled((not on_video) and (has_model or self._recording_active) and self._camera_combo.count() > 0)
        self._apply_button.setEnabled(self._pose_sequence is not None)

    def _on_source_changed(self, value: str) -> None:
        on_video = value == "video"
        self._video_controls.setVisible(on_video)
        self._webcam_controls.setVisible(not on_video)
        if not on_video:
            if self._camera_combo.count() == 0:
                self._refresh_cameras()
            if self._tier_combo.currentIndex() != 0:
                self._tier_combo.blockSignals(True)
                self._tier_combo.setCurrentIndex(0)  # Default webcam to Fast / BlazePose.
                self._tier_combo.blockSignals(False)
                sync_model = getattr(self, "_sync_model_status", None)
                if callable(sync_model):
                    sync_model()
            if self._camera_combo.count() > 0 and self._pose_sequence is None and not self._recording_active:
                self._start_webcam_live_preview()
        else:
            self._stop_webcam_preview()
            self._webcam_trim_widget.setVisible(False)
        self._sync_action_buttons()

    def _refresh_cameras(self) -> None:
        self._camera_combo.blockSignals(True)
        try:
            self._camera_combo.clear()
            probe = self._camera_probe
            if probe is None:
                from cdmw.services.mocap_tracker import enumerate_cameras

                probe = enumerate_cameras
            cams = probe()
            for cam in cams:
                self._camera_combo.addItem(cam.label, cam.index)
        finally:
            self._camera_combo.blockSignals(False)
        if not cams:
            self._status_label.setText(translate_active_ui_text("No webcam detected on this PC."))

    def _on_camera_changed(self, _index: int) -> None:
        if (
            self._source_switch.value() == "webcam"
            and not self._recording_active
            and self._pose_sequence is None
            and self._camera_combo.count() > 0
        ):
            self._start_webcam_live_preview()

    def _stop_webcam_preview(self) -> None:
        if self._webcam_preview_active or self._recording_active:
            self._webcam_preview_active = False
            self._recording_active = False
            self._record_button.setText(translate_active_ui_text("Start recording"))
            self._owner.stop_active()

    def _start_webcam_live_preview(self) -> None:
        if self._camera_combo.count() == 0:
            return
        cam_idx = int(self._camera_combo.currentData() or 0)
        model_path = self._active_model_path()
        self._recording_active = False
        self._webcam_preview_active = True
        self._webcam_trim_widget.setVisible(False)
        self._record_button.setText(translate_active_ui_text("Start recording"))
        self._owner.start_webcam(
            cam_idx,
            str(model_path) if model_path is not None else None,
            self._current_tier(),
            auto_record=False,
            mirror_preview=True,
            tracker_factory=self._tracker_factory,  # type: ignore[arg-type]
            on_frame=self._on_webcam_frame,
            on_countdown=self._on_webcam_countdown,
            on_finished=self._on_track_finished,
        )
        if model_path is None:
            self._status_label.setText(translate_active_ui_text(
                "Live webcam preview — download the Pose AI model on the right to enable recording."
            ))
        else:
            self._status_label.setText(translate_active_ui_text(
                "Live webcam preview ready. Press Start recording when you are in frame."
            ))

    def _pick_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            translate_active_ui_text("Choose a video recording"),
            "",
            "Video files (*.mp4 *.mov *.mkv *.avi *.webm)",
        )
        if path:
            self.load_video(Path(path))

    def load_video(self, path: Path | str) -> None:
        from cdmw.services.mocap_tracker import probe_video_info, read_video_preview_frame

        p = Path(path)
        try:
            info = probe_video_info(p)
        except Exception as exc:
            self._status_label.setText(str(exc))
            QMessageBox.warning(self, translate_active_ui_text("Motion Capture Studio"), str(exc))
            self._sync_action_buttons()
            return
        self._video_path = p
        self._video_duration = max(0.1, info.duration_s)
        self._pose_sequence = None
        self._video_name_label.setText(f"{p.name} ({info.width}×{info.height}, {info.duration_s:.1f} s)")
        self._trim_start_spin.setRange(0.0, self._video_duration)
        self._trim_end_spin.setRange(0.0, self._video_duration)
        self._trim_start_spin.setValue(0.0)
        self._trim_end_spin.setValue(self._video_duration)
        self._scrub_slider.setRange(0, max(1, int(round(self._video_duration * 30))))
        self._scrub_slider.setValue(0)
        try:
            bgr = read_video_preview_frame(p, 0.0)
            if bgr is not None:
                import cv2

                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                self._set_preview_rgb(rgb.tobytes(), rgb.shape[1], rgb.shape[0])
        except Exception as exc:
            self._status_label.setText(str(exc))
        self._sync_action_buttons()

    def _on_scrub_video(self, frame_idx: int) -> None:
        if self._video_path is None:
            return
        from cdmw.services.mocap_tracker import read_video_preview_frame

        try:
            bgr = read_video_preview_frame(self._video_path, frame_idx / 30.0)
            if bgr is not None:
                import cv2

                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                self._set_preview_rgb(rgb.tobytes(), rgb.shape[1], rgb.shape[0])
        except Exception as exc:
            self._status_label.setText(str(exc))

    def _set_preview_rgb(self, data: bytes, width: int, height: int) -> None:
        if not data or width <= 0 or height <= 0:
            return
        img = QImage(data, width, height, width * 3, QImage.Format.Format_RGB888)
        pix = QPixmap.fromImage(img).scaled(
            self._preview_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._preview_label.setPixmap(pix)

    def _start_model_download(self) -> None:
        self._stop_webcam_preview()
        self._track_progress.setRange(0, 100)
        self._track_progress.setValue(0)
        self._track_progress.setVisible(True)
        self._download_model_button.setEnabled(False)
        self._status_label.setText(translate_active_ui_text("Downloading ONNX pose weights…"))
        self._owner.start_download(
            self._current_tier(),
            cache_dir=self._cache_dir,
            on_progress=self._on_download_progress,
            on_finished=self._on_download_finished,
        )

    @Slot(int, int, int)
    def _on_download_progress(self, req_id: int, rec: int, total: int) -> None:
        if req_id != self._owner.current_request_id():
            return
        if total > 0:
            self._track_progress.setValue(min(100, int(rec * 100 / total)))

    @Slot(int, str, str)
    def _on_download_finished(self, req_id: int, path: str, error: str) -> None:
        if req_id != self._owner.current_request_id():
            return
        self._track_progress.setVisible(False)
        if error:
            self._status_label.setText(error)
            QMessageBox.warning(self, translate_active_ui_text("Download Pose Model"), error)
        else:
            self._status_label.setText(translate_active_ui_text(f"Downloaded {Path(path).name}."))
        self._sync_model_status()

    def _choose_local_model(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            translate_active_ui_text("Choose local ONNX pose model"),
            "",
            "ONNX models (*.onnx)",
        )
        if not path:
            return
        try:
            dest = register_local_model(self._current_tier(), path, cache_dir=self._cache_dir)
            self._local_model_overrides[self._current_tier()] = dest
            self._status_label.setText(translate_active_ui_text(f"Loaded local model {dest.name}."))
            self._sync_model_status()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, translate_active_ui_text("Load Local Model"), str(exc))

    def _start_video_track(self) -> None:
        model_path = self._active_model_path()
        if self._video_path is None or model_path is None:
            return
        self._pose_sequence = None
        self._track_button.setEnabled(False)
        self._apply_button.setEnabled(False)
        self._track_progress.setRange(0, 100)
        self._track_progress.setValue(0)
        self._track_progress.setVisible(True)
        self._status_label.setText(translate_active_ui_text("Tracking body pose from video…"))
        self._owner.start_video_track(
            str(self._video_path),
            str(model_path),
            self._current_tier(),
            start_s=self._trim_start_spin.value(),
            end_s=self._trim_end_spin.value() if self._trim_end_spin.value() > self._trim_start_spin.value() else None,
            tracker_factory=self._tracker_factory,  # type: ignore[arg-type]
            on_progress=self._on_track_progress,
            on_finished=self._on_track_finished,
        )

    @Slot(int, int, int, bytes, int, int)
    def _on_track_progress(self, req_id: int, cur: int, total: int, rgb: bytes, w: int, h: int) -> None:
        if req_id != self._owner.current_request_id():
            return
        self._track_progress.setValue(min(100, int(cur * 100 / max(1, total))))
        if rgb:
            self._set_preview_rgb(rgb, w, h)

    @Slot(int, object, str)
    def _on_track_finished(self, req_id: int, seq, error: str) -> None:
        if req_id != self._owner.current_request_id():
            return
        self._track_progress.setVisible(False)
        self._track_button.setEnabled(True)
        self._recording_active = False
        self._webcam_preview_active = False
        self._record_button.setText(translate_active_ui_text("Start recording"))
        if error:
            self._status_label.setText(error)
            QMessageBox.warning(self, translate_active_ui_text("Track Video"), error)
            self._sync_action_buttons()
            return
        if seq is None or not seq.frames:
            self._pose_sequence = None
            self._webcam_review_jpegs = ()
            self._webcam_trim_widget.setVisible(False)
            self._status_label.setText(translate_active_ui_text(
                "No human pose was detected in the captured take."
            ))
            self._sync_action_buttons()
            return
        self._pose_sequence = seq
        count = len(seq.frames)
        if self._source_switch.value() == "webcam":
            self._video_path = None
            self._setup_webcam_review(seq)
            self._status_label.setText(translate_active_ui_text(
                f"Recorded {count} frame(s). Scrub and set In / Out to cut out setup or exit movement, then click Apply to Character."
            ))
        else:
            self._status_label.setText(translate_active_ui_text(
                f"Tracked {count} frame(s). Adjust Motion Cleanup on the right, then click Apply to Character."
            ))
        self._sync_action_buttons()

    def _toggle_webcam_recording(self) -> None:
        if self._recording_active:
            self._recording_active = False
            self._webcam_preview_active = False
            self._record_button.setText(translate_active_ui_text("Start recording"))
            self._status_label.setText(translate_active_ui_text("Finalizing webcam capture…"))
            self._owner.stop_webcam_and_collect()
            return
        model_path = self._active_model_path()
        if model_path is None or self._camera_combo.count() == 0:
            return
        cam_idx = int(self._camera_combo.currentData() or 0)
        countdown = int(self._countdown_combo.currentData() or 0)
        self._video_path = None
        self._pose_sequence = None
        self._webcam_review_jpegs = ()
        self._webcam_trim_widget.setVisible(False)
        self._recording_active = True
        self._record_button.setText(translate_active_ui_text("Stop recording"))
        self._apply_button.setEnabled(False)
        if self._webcam_preview_active and self._owner.begin_webcam_recording(countdown):
            self._on_webcam_countdown(self._owner.current_request_id(), countdown)
            return
        self._webcam_preview_active = True
        self._owner.start_webcam(
            cam_idx,
            str(model_path),
            self._current_tier(),
            countdown_seconds=countdown,
            auto_record=True,
            mirror_preview=True,
            tracker_factory=self._tracker_factory,  # type: ignore[arg-type]
            on_frame=self._on_webcam_frame,
            on_countdown=self._on_webcam_countdown,
            on_finished=self._on_track_finished,
        )

    def _setup_webcam_review(self, seq: PoseSequence) -> None:
        frames = seq.frames
        if not frames:
            self._webcam_trim_widget.setVisible(False)
            return
        t0 = frames[0].timestamp_s
        dur = max(0.05, frames[-1].timestamp_s - t0)
        self._webcam_review_jpegs = tuple(getattr(seq, "preview_jpegs", ()) or ())
        self._wb_trim_in_spin.blockSignals(True)
        self._wb_trim_out_spin.blockSignals(True)
        self._wb_scrub_slider.blockSignals(True)
        try:
            self._wb_trim_in_spin.setRange(0.0, dur)
            self._wb_trim_out_spin.setRange(0.0, dur)
            self._wb_trim_in_spin.setValue(0.0)
            self._wb_trim_out_spin.setValue(dur)
            self._wb_scrub_slider.setRange(0, max(0, len(frames) - 1))
            self._wb_scrub_slider.setValue(0)
        finally:
            self._wb_trim_in_spin.blockSignals(False)
            self._wb_trim_out_spin.blockSignals(False)
            self._wb_scrub_slider.blockSignals(False)
        self._webcam_trim_widget.setVisible(True)
        self._on_wb_scrub(0)
        self._sync_wb_trim_summary()

    def _on_wb_scrub(self, frame_idx: int) -> None:
        self._sync_wb_trim_summary()
        if 0 <= frame_idx < len(self._webcam_review_jpegs):
            jpg = self._webcam_review_jpegs[frame_idx]
            if jpg:
                img = QImage.fromData(jpg, "JPG")
                if not img.isNull():
                    pix = QPixmap.fromImage(img).scaled(
                        self._preview_label.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self._preview_label.setPixmap(pix)

    def _set_wb_trim_in_here(self) -> None:
        if self._pose_sequence is None or not self._pose_sequence.frames:
            return
        idx = max(0, min(len(self._pose_sequence.frames) - 1, self._wb_scrub_slider.value()))
        t0 = self._pose_sequence.frames[0].timestamp_s
        t_here = max(0.0, self._pose_sequence.frames[idx].timestamp_s - t0)
        max_in = max(0.0, self._wb_trim_out_spin.value() - 0.1)
        self._wb_trim_in_spin.setValue(min(t_here, max_in))

    def _set_wb_trim_out_here(self) -> None:
        if self._pose_sequence is None or not self._pose_sequence.frames:
            return
        idx = max(0, min(len(self._pose_sequence.frames) - 1, self._wb_scrub_slider.value()))
        t0 = self._pose_sequence.frames[0].timestamp_s
        t_here = max(0.0, self._pose_sequence.frames[idx].timestamp_s - t0)
        min_out = self._wb_trim_in_spin.value() + 0.1
        self._wb_trim_out_spin.setValue(max(t_here, min_out))

    def _sync_wb_trim_summary(self) -> None:
        if self._pose_sequence is None or not self._pose_sequence.frames:
            self._wb_trim_summary.setText("")
            return
        frames = self._pose_sequence.frames
        t0 = frames[0].timestamp_s
        idx = max(0, min(len(frames) - 1, self._wb_scrub_slider.value()))
        cur_s = max(0.0, frames[idx].timestamp_s - t0)
        span = max(0.0, self._wb_trim_out_spin.value() - self._wb_trim_in_spin.value())
        self._wb_trim_summary.setText(f"{cur_s:.2f} s  ({span:.2f} s kept)")

    @Slot(int, bytes, int, int)
    def _on_webcam_frame(self, req_id: int, rgb: bytes, w: int, h: int) -> None:
        if req_id == self._owner.current_request_id():
            self._set_preview_rgb(rgb, w, h)

    @Slot(int, int)
    def _on_webcam_countdown(self, req_id: int, seconds_left: int) -> None:
        if req_id != self._owner.current_request_id():
            return
        if seconds_left > 0:
            self._status_label.setText(translate_active_ui_text(f"Get in frame… recording starts in {seconds_left} s"))
        else:
            self._status_label.setText(translate_active_ui_text("Recording… perform your move, then press Stop recording."))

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
        )

    def _apply_sequence(self) -> None:
        if self._pose_sequence is None:
            return
        frames = list(self._pose_sequence.frames)
        if self._webcam_trim_widget.isVisible() and frames:
            t0 = frames[0].timestamp_s
            in_s = self._wb_trim_in_spin.value()
            out_s = self._wb_trim_out_spin.value()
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
            frames = [replace(f, timestamp_s=f.timestamp_s - base_t) for f in sliced]
        opts = self.cleanup_options()
        try:
            rep = retarget_landmarks_to_clip(
                frames,
                self._pose_sequence.fps,
                self._skeleton,
                self._template,
            )
            cleaned = apply_mocap_cleanup(
                rep.clip,
                self._skeleton,
                opts,
                base_clip=self._base_clip or self._template,
            )
        except Exception as exc:  # noqa: BLE001
            self._status_label.setText(str(exc))
            QMessageBox.warning(self, translate_active_ui_text("Motion Capture Studio"), str(exc))
            return
        self._stop_webcam_preview()
        self._owner.stop_active()
        self.result_raw_clip = rep.clip
        self.result_clip = cleaned
        self.result_cleanup = opts
        self.result_label = (
            self._video_path.stem if self._video_path is not None else "webcam_capture"
        )
        self.accept()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._recording_active = False
        self._webcam_preview_active = False
        self._owner.stop_active()
        super().closeEvent(event)

    def reject(self) -> None:
        self._recording_active = False
        self._webcam_preview_active = False
        self._owner.stop_active()
        super().reject()


__all__ = ["MocapStudioDialog"]
