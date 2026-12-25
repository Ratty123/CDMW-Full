"""Integration tests for Creator-first Animate redesign, MocapImportDialog, and MocapStudioDialog."""

from __future__ import annotations

import math
import time
from types import SimpleNamespace

import cv2
import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from cdmw.modding.skeleton_parser import Bone, Skeleton
from cdmw.services.chart_rig_service import ChartCatalogEntry
from cdmw.services.mocap_tracker import PoseFrame
from cdmw.services.motion_mod_draft import MotionModDraft
from tests import test_action_chart_binary as fixtures
from tests.test_motion_combat_hosting import _window as _combat_window
from tests.test_paa_motion_retarget import _mixamo_bvh, humanoid_skeleton
from tools.paa_motion.encode import encode_paa
from tools.paa_motion.format import parse_paa
from tools.placement_studio import corpus
from tools.placement_studio.clips import ClipEntry
from tools.placement_studio.mocap_import_dialog import MocapImportDialog
from tools.placement_studio.mocap_studio_dialog import MocapStudioDialog
from tools.placement_studio.motion_services import MotionServices


def _wait(predicate, seconds: float = 5.0) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def test_animate_creator_layout_and_advanced_collapsed_by_default(monkeypatch, tmp_path) -> None:
    QApplication.instance() or QApplication([])
    from tools.placement_studio.window import PlacementStudioWindow
    from tests.test_placement_studio_operations import FILES

    monkeypatch.setattr(PlacementStudioWindow, "_start_armour_index", lambda self: None)
    monkeypatch.setattr(PlacementStudioWindow, "_start_archive_content_load", lambda *a, **k: None)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(PlacementStudioWindow, "_mod_settings", lambda self: settings)
    skel = humanoid_skeleton()
    monkeypatch.setattr(PlacementStudioWindow, "_editor_skeleton", lambda self: skel)
    base = tmp_path / "vanilla"
    records = {path: corpus._pin(base, path, data, "0009") for path, data in FILES.items()}
    studio = PlacementStudioWindow(corpus.Baseline(base, records), background_loading=False)
    try:
        studio.show_animate_page()
        actions = studio._get_animation_actions
        assert studio._get_animation_button.menu().actions()
        assert actions["video"].isEnabled() and actions["mocap"].isEnabled()
        assert studio._live_mocap_toggle_button.isHidden()  # only while the puppet runs
        assert not studio._advanced_edit_section.expanded()
        assert not studio._mocap_cleanup_widget.isVisible()
    finally:
        studio.close()
        studio.deleteLater()


def test_humanoid_guardrail_blocks_creature_rig_video_capture(monkeypatch, tmp_path) -> None:
    QApplication.instance() or QApplication([])
    from tools.placement_studio.window import PlacementStudioWindow
    from tests.test_placement_studio_operations import FILES

    monkeypatch.setattr(PlacementStudioWindow, "_start_armour_index", lambda self: None)
    monkeypatch.setattr(PlacementStudioWindow, "_start_archive_content_load", lambda *a, **k: None)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(PlacementStudioWindow, "_mod_settings", lambda self: settings)
    wolf = Skeleton(
        path="wolf.pab",
        bones=[Bone(index=0, name="WolfRoot", name_hash=1, parent_index=-1)],
        bone_count=1,
    )
    monkeypatch.setattr(PlacementStudioWindow, "_editor_skeleton", lambda self: wolf)
    base = tmp_path / "vanilla"
    records = {path: corpus._pin(base, path, data, "0009") for path, data in FILES.items()}
    studio = PlacementStudioWindow(corpus.Baseline(base, records), background_loading=False)
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, msg: warnings.append(msg))
    try:
        studio.show_animate_page()
        studio._open_mocap_studio()
        assert warnings and "humanoid" in warnings[0].lower()
    finally:
        studio.close()
        studio.deleteLater()


def test_mocap_import_dialog_imports_bvh_cleanly(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    skel = humanoid_skeleton()
    bvh_path = tmp_path / "slash.bvh"
    bvh_path.write_text(_mixamo_bvh(), encoding="utf-8")

    dlg = MocapImportDialog(skel)
    try:
        dlg.load_file(bvh_path)
        assert dlg._apply_button.isEnabled()
        assert "mixamo" in dlg._summary_label.text().lower()
        assert not dlg._mapping_section.expanded()
        dlg._start_import()
        _wait(lambda: dlg.result_clip is not None)
        encoded = encode_paa(dlg.result_clip)
        assert parse_paa(encoded).duration > 0.2
        assert dlg.result_label == "slash"
    finally:
        dlg.close()
        dlg.deleteLater()


def test_mocap_studio_dialog_tracks_video_and_triggers_move_only_and_duration_sync(monkeypatch, tmp_path) -> None:
    QApplication.instance() or QApplication([])
    skel = humanoid_skeleton()

    video = tmp_path / "swing.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 30.0, (128, 96))
    for _ in range(15):
        writer.write(np.full((96, 128, 3), 80, dtype=np.uint8))
    writer.release()

    model_file = tmp_path / "fake.onnx"
    model_file.write_bytes(b"fake-onnx")
    monkeypatch.setattr("tools.placement_studio.mocap_studio_dialog.resolve_model_path", lambda *_a, **_k: model_file)

    class _FakeTracker:
        spec = SimpleNamespace(tier_id="fast_webcam", has_hands=False)

        def estimate_frame(self, _bgr, timestamp_s: float = 0.0):
            raise_y = min(0.35, timestamp_s * 0.6)
            pts = {
                "hips": (0.0, 0.95, 0.0),
                "spine": (0.0, 1.08, 0.0),
                "spine1": (0.0, 1.22, 0.0),
                "spine2": (0.0, 1.38, 0.0),
                "neck": (0.0, 1.52, 0.0),
                "head": (0.0, 1.66, 0.0),
                "left_shoulder": (0.08, 1.46, 0.0),
                "left_upper_arm": (0.18, 1.44, 0.0),
                "left_forearm": (0.44, 1.44, 0.0),
                "left_hand": (0.68, 1.44, 0.0),
                "right_shoulder": (-0.08, 1.46, 0.0),
                "right_upper_arm": (-0.18, 1.44, 0.0),
                "right_forearm": (-0.38, 1.44 + raise_y, 0.1),
                "right_hand": (-0.52, 1.44 + raise_y * 1.4, 0.2),
                "left_thigh": (0.10, 0.90, 0.0),
                "left_shin": (0.10, 0.48, 0.0),
                "left_foot": (0.10, 0.08, 0.0),
                "left_toe": (0.10, 0.02, 0.12),
                "right_thigh": (-0.10, 0.90, 0.0),
                "right_shin": (-0.10, 0.48, 0.0),
                "right_foot": (-0.10, 0.08, 0.0),
                "right_toe": (-0.10, 0.02, 0.12),
            }
            return PoseFrame(
                timestamp_s=timestamp_s,
                keypoints_3d=pts,
                keypoints_2d={k: (0.5, 0.5) for k in pts},
                confidences={k: 0.95 for k in pts},
            )

    dlg = MocapStudioDialog(skel, tracker_factory=lambda _m, _t: _FakeTracker())
    try:
        dlg.load_video(video)
        assert dlg._track_button.isEnabled()
        dlg._start_video_track()
        _wait(lambda: dlg._pose_sequence is not None)
        dlg._upper_body_box.setChecked(True)
        dlg._apply_sequence()
        assert dlg.result_clip is not None
        assert dlg.result_label == "swing"
    finally:
        dlg.close()
        dlg.deleteLater()

    # Now wire result into PlacementStudioWindow with an active chart move & check move_only + duration sync.
    chart_bytes = fixtures.chart_bytes()
    path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    draft = MotionModDraft.load(tmp_path / "draft.json")
    entries = (
        ChartCatalogEntry(path, "Sword Upper", "1_pc/1_phm", "character/model/1_pc/1_phm/phm_01.pab", "clips", "Kliff", ("Kliff",)),
    )
    services = MotionServices(
        draft=lambda: draft,
        read_file=lambda p: (lambda: chart_bytes if p == path else None),
        chart_catalog=lambda: (lambda _cancelled: entries),
    )

    class _MP:
        def setattr(self, *args):
            if len(args) == 3:
                setattr(args[0], args[1], args[2])

    studio = _combat_window(_MP(), tmp_path, services)
    monkeypatch.setattr(studio, "_editor_skeleton", lambda: skel)
    studio._run_combat_job = lambda attr, name, work, ready: ready(work(lambda: False, None), "")
    try:
        studio._lower.setCurrentWidget(studio._tab_page("animations"))
        studio.load_combat_chart(path)
        studio.show_animate_page()
        studio._playback_entry = ClipEntry("character/motion/1_pc/1_phm/test.paa", "1_phm", "attack", False, None)
        studio._apply_mocap_result(dlg.result_clip, "swing", dlg.result_cleanup, raw_clip=dlg.result_raw_clip)
        assert studio._clip_edit_scope_combo.currentData() == "move_only"
        assert not studio._mocap_cleanup_widget.isHidden()
        assert math.isclose(studio._clip_edit.duration, dlg.result_clip.duration, abs_tol=0.05)
        if studio._duration_sync_context() is not None:
            assert not studio._duration_sync_bar.isHidden()
    finally:
        studio._close_speed_draft()
        studio.close()
        studio.deleteLater()


def test_webcam_live_preview_and_post_recording_trim(monkeypatch, tmp_path) -> None:
    QApplication.instance() or QApplication([])
    skel = humanoid_skeleton()
    model_file = tmp_path / "fake.onnx"
    model_file.write_bytes(b"fake-onnx")
    monkeypatch.setattr("tools.placement_studio.mocap_studio_dialog.resolve_model_path", lambda *_a, **_k: model_file)

    class _FakeCap:
        def isOpened(self) -> bool:
            return True

        def read(self):
            return True, np.full((120, 160, 3), 90, dtype=np.uint8)

        def release(self) -> None:
            pass

    monkeypatch.setattr("cdmw.services.mocap_tracker.open_camera", lambda _idx: _FakeCap())
    monkeypatch.setattr("cdmw.workers.mocap_worker.open_camera", lambda _idx: _FakeCap())

    class _FakeTracker:
        spec = SimpleNamespace(tier_id="fast_webcam", has_hands=False)

        def estimate_frame(self, _bgr, timestamp_s: float = 0.0):
            pts = {
                "hips": (0.0, 0.0, 0.0),
                "spine2": (0.0, 0.50, 0.0),
                "neck": (0.0, 0.58, 0.0),
                "nose": (0.0, 0.68, -0.10),
                "left_ear": (0.07, 0.68, 0.0),
                "right_ear": (-0.07, 0.68, 0.0),
                "head": (0.0, 0.68, 0.0),
                "left_upper_arm": (0.18, 0.48, 0.0),
                "left_forearm": (0.35, 0.45, -0.15),
                "left_hand": (0.45, 0.45 + min(0.3, timestamp_s), -0.30),
                "right_upper_arm": (-0.18, 0.48, 0.0),
                "right_forearm": (-0.35, 0.45, -0.15),
                "right_hand": (-0.45, 0.45, -0.30),
                "left_thigh": (0.10, 0.0, 0.0),
                "right_thigh": (-0.10, 0.0, 0.0),
            }
            return PoseFrame(
                timestamp_s=timestamp_s,
                keypoints_3d=pts,
                keypoints_2d={k: (0.5, 0.5) for k in pts},
                confidences={k: 0.95 for k in pts},
            )

    dlg = MocapStudioDialog(
        skel,
        tracker_factory=lambda _m, _t: _FakeTracker(),
        camera_probe=lambda: (SimpleNamespace(index=0, label="Cam 0 (160×120)", width=160, height=120),),
    )
    try:
        # Switching to Webcam opens live mirrored preview immediately.
        dlg._source_switch.buttons["webcam"].click()
        _wait(lambda: dlg._preview_label.pixmap() is not None and not dlg._preview_label.pixmap().isNull())
        assert dlg._webcam_preview_active

        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"unexpected warning: {a}")))
        # Start recording (no countdown) seamlessly, record several frames, then stop.
        dlg._countdown_combo.setCurrentIndex(0)
        dlg._toggle_webcam_recording()
        assert dlg._recording_active
        _wait(
            lambda: getattr(dlg._owner._worker, "_recorded", None)
            and len(dlg._owner._worker._recorded) >= 12
            and (dlg._owner._worker._recorded[-1].timestamp_s - dlg._owner._worker._recorded[0].timestamp_s) >= 0.15
        )
        dlg._toggle_webcam_recording()
        _wait(lambda: dlg._pose_sequence is not None)

        assert not dlg._webcam_trim_widget.isHidden()
        assert len(dlg._webcam_review_jpegs) == len(dlg._pose_sequence.frames)
        frames = dlg._pose_sequence.frames
        total_dur = frames[-1].timestamp_s - frames[0].timestamp_s
        if len(frames) >= 6 and total_dur > 0.10:
            t0 = frames[0].timestamp_s
            dlg._wb_trim_in_spin.setValue(round(frames[1].timestamp_s - t0, 2))
            dlg._wb_trim_out_spin.setValue(round(frames[-2].timestamp_s - t0, 2))
        dlg._apply_sequence()
        assert dlg.result_clip is not None
        assert dlg.result_label == "webcam_capture"
        if total_dur > 0.20:
            assert dlg.result_raw_clip.duration < total_dur
    finally:
        dlg.close()
        dlg.deleteLater()


def test_live_webcam_puppet_drives_3d_session_scrub_trims_and_applies_custom_paa(monkeypatch, tmp_path) -> None:
    QApplication.instance() or QApplication([])
    skel = humanoid_skeleton()
    model_file = tmp_path / "fake.onnx"
    model_file.write_bytes(b"fake-onnx")
    monkeypatch.setattr("tools.placement_studio.window_live_mocap.resolve_model_path", lambda *_a, **_k: model_file)

    class _FakeCap:
        def isOpened(self) -> bool:
            return True

        def read(self):
            return True, np.full((120, 160, 3), 95, dtype=np.uint8)

        def release(self) -> None:
            pass

    monkeypatch.setattr("cdmw.services.mocap_tracker.open_camera", lambda _idx: _FakeCap())
    monkeypatch.setattr("cdmw.workers.mocap_worker.open_camera", lambda _idx: _FakeCap())

    class _FakeTracker:
        spec = SimpleNamespace(tier_id="fast_webcam", has_hands=False)

        def estimate_frame(self, _bgr, timestamp_s: float = 0.0):
            pts = {
                "hips": (0.0, 0.0, 0.0),
                "spine2": (0.0, 0.50, 0.0),
                "neck": (0.0, 0.58, 0.0),
                "nose": (0.0, 0.68, -0.10),
                "left_ear": (0.07, 0.68, 0.0),
                "right_ear": (-0.07, 0.68, 0.0),
                "head": (0.0, 0.68, 0.0),
                "left_upper_arm": (0.18, 0.48, 0.0),
                "left_forearm": (0.35, 0.45, -0.20),
                "left_hand": (0.45, 0.50 + min(0.35, timestamp_s), -0.35),
                "right_upper_arm": (-0.18, 0.48, 0.0),
                "right_forearm": (-0.35, 0.45, -0.15),
                "right_hand": (-0.45, 0.45, -0.30),
                "left_thigh": (0.10, 0.0, 0.0),
                "right_thigh": (-0.10, 0.0, 0.0),
            }
            return PoseFrame(
                timestamp_s=timestamp_s,
                keypoints_3d=pts,
                keypoints_2d={k: (0.5, 0.5) for k in pts},
                confidences={k: 0.95 for k in pts},
            )

    chart_bytes = fixtures.chart_bytes()
    path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    draft = MotionModDraft.load(tmp_path / "draft.json")
    entries = (
        ChartCatalogEntry(path, "Sword Upper", "1_pc/1_phm", "character/model/1_pc/1_phm/phm_01.pab", "clips", "Kliff", ("Kliff",)),
    )
    services = MotionServices(
        draft=lambda: draft,
        read_file=lambda p: (lambda: chart_bytes if p == path else None),
        chart_catalog=lambda: (lambda _cancelled: entries),
    )

    class _MP:
        def setattr(self, *args):
            if len(args) == 3:
                setattr(args[0], args[1], args[2])

    studio = _combat_window(_MP(), tmp_path, services)
    monkeypatch.setattr(studio, "_editor_skeleton", lambda: skel)
    studio._run_combat_job = lambda attr, name, work, ready: ready(work(lambda: False, None), "")
    try:
        studio._lower.setCurrentWidget(studio._tab_page("animations"))
        studio.load_combat_chart(path)
        studio.show_animate_page()
        studio._playback_entry = ClipEntry("character/motion/1_pc/1_phm/test.paa", "1_phm", "attack", False, None)
        studio._live_mocap_camera_probe = lambda: (SimpleNamespace(index=0, label="Cam 0 (160×120)", width=160, height=120),)
        studio._live_mocap_tracker_factory = lambda _m, _t: _FakeTracker()

        # Attach live webcam straight onto the 3D skeleton!
        studio._get_animation_actions["webcam"].trigger()
        assert studio._live_mocap_active
        assert not studio._live_mocap_toggle_button.isHidden()
        assert not studio._live_mocap_panel.isHidden()
        _wait(lambda: studio._session.pose_matrices is not None)

        # Switching weapon stow/held in live panel updates main viewport role combo.
        stowed_idx = studio._live_mocap_weapon_combo.findData("stowed")
        studio._live_mocap_weapon_combo.setCurrentIndex(stowed_idx)
        assert studio._mesh_role_box.currentData() == "stowed"

        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"unexpected warning: {a}")))
        # Record live -> stop -> Review & Trim right on the 3D rig.
        studio._live_mocap_countdown_combo.setCurrentIndex(0)
        studio._toggle_live_mocap_recording()
        assert studio._live_mocap_recording
        _wait(
            lambda: getattr(studio._live_mocap_owner._worker, "_recorded", None)
            and len(studio._live_mocap_owner._worker._recorded) >= 12
            and (studio._live_mocap_owner._worker._recorded[-1].timestamp_s - studio._live_mocap_owner._worker._recorded[0].timestamp_s) >= 0.15
        )
        studio._toggle_live_mocap_recording()
        _wait(lambda: studio._live_mocap_sequence is not None)
        assert not studio._live_mocap_trim_widget.isHidden()

        # Scrubbing moves 3D session pose directly.
        studio._live_mocap_paint_pending = False
        studio._live_mocap_scrub_slider.setValue(min(3, len(studio._live_mocap_sequence.frames) - 1))
        assert studio._session.pose_matrices is not None

        # Trim & Apply to Timeline defaults cleanly to custom .paa (move_only).
        frames = studio._live_mocap_sequence.frames
        total_dur = frames[-1].timestamp_s - frames[0].timestamp_s
        if len(frames) >= 6 and total_dur > 0.10:
            t0 = frames[0].timestamp_s
            studio._live_mocap_in_spin.setValue(round(frames[1].timestamp_s - t0, 2))
            studio._live_mocap_out_spin.setValue(round(frames[-2].timestamp_s - t0, 2))
        studio._apply_live_mocap_to_timeline()
        assert studio._clip_edit is not None
        assert studio._clip_edit_scope_combo.currentData() == "move_only"
        assert studio._live_mocap_panel.isHidden()

        # When recording without selecting in Raw .paa clips, "Use the selected animation" falls back to _playback_entry.
        studio._clip_edit_target = ""
        studio._choose_clip_edit_target()
        assert studio._clip_edit_target == "character/motion/1_pc/1_phm/test.paa"
    finally:
        studio._stop_live_mocap(hide_panel=True, restore_pose=False)
        studio._close_speed_draft()
        studio.close()
        studio.deleteLater()


def test_mocap_worker_owner_and_placement_tab_track_shutdown_without_blocking(tmp_path) -> None:
    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QWidget
    from cdmw.workers.mocap_worker import MocapWorkerOwner
    from tools.placement_studio.mocap_import_dialog import MocapImportDialog
    from tools.placement_studio.tab import PlacementStudioTab

    QApplication.instance() or QApplication([])
    parent = QWidget()
    owner = MocapWorkerOwner(parent)
    fake_thread = QThread(parent)
    fake_worker = object()
    owner._thread = fake_thread
    owner._worker = fake_worker

    dlg = MocapImportDialog(humanoid_skeleton(), parent=parent)
    imp_thread = QThread(dlg)
    imp_worker = object()
    dlg._active_thread = imp_thread
    dlg._active_worker = imp_worker

    class _TabStub:
        _studio = parent
        _thread = None
        _worker = None
        iter_shutdown_workers = PlacementStudioTab.iter_shutdown_workers

        def findChildren(self, cls):
            return []

    tracked = PlacementStudioTab.iter_shutdown_workers(_TabStub())
    threads = [row[1] for row in tracked]
    assert fake_thread in threads and imp_thread in threads
    PlacementStudioTab.request_shutdown(_TabStub())
    assert owner.current_request_id() >= 1
    parent.close()
    parent.deleteLater()


def test_webcam_capture_worker_emits_finished_on_error(monkeypatch) -> None:
    import threading
    from cdmw.workers import mocap_worker

    monkeypatch.setattr(mocap_worker, "open_camera", lambda _idx: (_ for _ in ()).throw(RuntimeError("cam boom")))
    worker = mocap_worker._WebcamCaptureWorker(
        request_id=1,
        camera_index=0,
        model_path=None,
        tier_id="fast_webcam",
        countdown_seconds=0,
        stop_event=threading.Event(),
    )
    finished = []
    worker.finished.connect(lambda req_id, seq, err: finished.append((req_id, seq, err)))
    worker.run()
    assert len(finished) == 1
    assert finished[0][0] == 1 and finished[0][1] is None and "cam boom" in finished[0][2]


def test_toggle_live_mocap_panel_closes_when_visible(monkeypatch, tmp_path) -> None:
    QApplication.instance() or QApplication([])
    from tools.placement_studio.window import PlacementStudioWindow
    from tests.test_placement_studio_operations import FILES

    monkeypatch.setattr(PlacementStudioWindow, "_start_armour_index", lambda self: None)
    monkeypatch.setattr(PlacementStudioWindow, "_start_archive_content_load", lambda *a, **k: None)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(PlacementStudioWindow, "_mod_settings", lambda self: settings)
    skel = humanoid_skeleton()
    monkeypatch.setattr(PlacementStudioWindow, "_editor_skeleton", lambda self: skel)
    base = tmp_path / "vanilla"
    records = {path: corpus._pin(base, path, data, "0009") for path, data in FILES.items()}
    studio = PlacementStudioWindow(corpus.Baseline(base, records), background_loading=False)
    try:
        studio.show_animate_page()
        assert not studio._live_mocap_panel.isVisible()
        studio._toggle_live_mocap_panel()
        assert not studio._live_mocap_panel.isHidden()
        studio._toggle_live_mocap_panel()
        assert studio._live_mocap_panel.isHidden()
    finally:
        studio.close()
        studio.deleteLater()
