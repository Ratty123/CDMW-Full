"""Background QThread workers for ONNX model downloads, video/webcam pose tracking, and retargeting."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, List, Optional

import cv2

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

from cdmw.services.mocap_models import download_model
from cdmw.services.mocap_tracker import (
    OnnxPoseTracker,
    PoseFrame,
    PoseSequence,
    draw_pose_overlay,
    open_camera,
    track_video_file,
)
from cdmw.workers.thread_lifetime import release_worker_after_thread


class _ModelDownloadWorker(QObject):
    progress = Signal(int, int, int)  # request_id, received_bytes, total_bytes
    finished = Signal(int, str, str)  # request_id, model_path, error

    def __init__(self, request_id: int, tier_id: str, cache_dir: Optional[Path], stop_event: threading.Event) -> None:
        super().__init__()
        self._request_id = request_id
        self._tier_id = tier_id
        self._cache_dir = cache_dir
        self._stop = stop_event

    @Slot()
    def run(self) -> None:
        try:
            path = download_model(
                self._tier_id,
                cache_dir=self._cache_dir,
                on_progress=lambda r, t: self.progress.emit(self._request_id, r, t),
                should_stop=self._stop.is_set,
            )
            self.finished.emit(self._request_id, str(path), "")
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(self._request_id, "", str(exc))


class _VideoTrackWorker(QObject):
    progress = Signal(int, int, int, bytes, int, int)  # req_id, cur, total, rgb_bytes, w, h
    finished = Signal(int, object, str)  # req_id, PoseSequence | None, error

    def __init__(
        self,
        request_id: int,
        video_path: str,
        model_path: str,
        tier_id: str,
        start_s: float,
        end_s: Optional[float],
        stop_event: threading.Event,
        tracker_factory: Optional[Callable[[str, str], OnnxPoseTracker]] = None,
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._video_path = video_path
        self._model_path = model_path
        self._tier_id = tier_id
        self._start_s = start_s
        self._end_s = end_s
        self._stop = stop_event
        self._tracker_factory = tracker_factory

    @Slot()
    def run(self) -> None:
        try:
            tracker = (
                self._tracker_factory(self._model_path, self._tier_id)
                if self._tracker_factory is not None
                else OnnxPoseTracker(self._model_path, tier_id=self._tier_id)
            )

            def on_prog(cur: int, total: int, preview_rgb) -> None:
                if preview_rgb is not None:
                    h, w = preview_rgb.shape[:2]
                    self.progress.emit(self._request_id, cur, total, preview_rgb.tobytes(), w, h)
                else:
                    self.progress.emit(self._request_id, cur, total, b"", 0, 0)

            seq = track_video_file(
                self._video_path,
                tracker,
                start_s=self._start_s,
                end_s=self._end_s,
                target_fps=30.0,
                on_progress=on_prog,
                should_stop=self._stop.is_set,
            )
            self.finished.emit(self._request_id, seq, "")
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(self._request_id, None, str(exc))


_MAX_REVIEW_FRAMES = 1800


def _encode_preview_jpeg(rgb) -> bytes:
    """Compact mirrored RGB preview JPEG (max 480 px wide) for post-capture In/Out scrubbing."""

    h, w = rgb.shape[:2]
    if w > 480:
        nh = max(1, int(round(h * (480.0 / w))))
        rgb = cv2.resize(rgb, (480, nh), interpolation=cv2.INTER_AREA)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return bytes(buf) if ok else b""


class _WebcamCaptureWorker(QObject):
    frame_ready = Signal(int, bytes, int, int)  # req_id, rgb_bytes, w, h
    pose_ready = Signal(int, object)  # req_id, PoseFrame
    countdown = Signal(int, int)  # req_id, seconds_remaining
    finished = Signal(int, object, str)  # req_id, PoseSequence | None, error

    def __init__(
        self,
        request_id: int,
        camera_index: int,
        model_path: Optional[str],
        tier_id: str,
        countdown_seconds: int,
        stop_event: threading.Event,
        tracker_factory: Optional[Callable[[str, str], OnnxPoseTracker]] = None,
        mirror_preview: bool = True,
        auto_record: bool = False,
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._camera_index = camera_index
        self._model_path = model_path or ""
        self._tier_id = tier_id
        self._countdown_seconds = max(0, int(countdown_seconds))
        self._stop = stop_event
        self._mirror_preview = bool(mirror_preview)
        self._phase_lock = threading.Lock()
        self._phase = ("countdown" if self._countdown_seconds > 0 else "recording") if auto_record else "preview"
        self._deadline = (time.monotonic() + float(self._countdown_seconds)) if auto_record else 0.0
        self._record_start: Optional[float] = time.monotonic() if (auto_record and self._countdown_seconds <= 0) else None
        self._recorded: List[PoseFrame] = []
        self._preview_jpegs: List[bytes] = []
        self._last_rem = -1
        self._tracker_factory = tracker_factory

    def begin_recording(self, countdown_seconds: int = 3) -> None:
        sec = max(0, int(countdown_seconds))
        with self._phase_lock:
            self._recorded.clear()
            self._preview_jpegs.clear()
            self._countdown_seconds = sec
            self._last_rem = -1
            if sec > 0:
                self._phase = "countdown"
                self._deadline = time.monotonic() + float(sec)
                self._record_start = None
            else:
                self._phase = "recording"
                self._deadline = 0.0
                self._record_start = time.monotonic()

    @Slot()
    def run(self) -> None:
        cap = open_camera(self._camera_index)
        if not cap.isOpened():
            self.finished.emit(self._request_id, None, f"Could not open webcam {self._camera_index}.")
            return
        try:
            tracker: Optional[OnnxPoseTracker] = None
            if self._model_path:
                tracker = (
                    self._tracker_factory(self._model_path, self._tier_id)
                    if self._tracker_factory is not None
                    else OnnxPoseTracker(self._model_path, tier_id=self._tier_id)
                )

            while not self._stop.is_set():
                ok, bgr = cap.read()
                if not ok:
                    time.sleep(0.015)
                    continue
                now = time.monotonic()
                emitted_cd: Optional[int] = None
                with self._phase_lock:
                    phase = self._phase
                    if phase == "countdown":
                        rem = max(0, int(math.ceil(self._deadline - now)))
                        if rem != self._last_rem:
                            self._last_rem = rem
                            emitted_cd = rem
                        if rem <= 0:
                            self._phase = "recording"
                            self._record_start = now
                            phase = "recording"
                    rec_start = self._record_start

                if emitted_cd is not None:
                    self.countdown.emit(self._request_id, emitted_cd)

                ts = (now - rec_start) if (phase == "recording" and rec_start is not None) else 0.0
                pose = tracker.estimate_frame(bgr, timestamp_s=ts) if tracker is not None else None
                if pose is not None:
                    self.pose_ready.emit(self._request_id, pose)
                rgb = draw_pose_overlay(bgr, pose)
                if self._mirror_preview:
                    rgb = cv2.flip(rgb, 1)

                if phase == "countdown":
                    h, w = rgb.shape[:2]
                    txt = str(max(1, self._last_rem))
                    cv2.putText(
                        rgb,
                        txt,
                        (max(10, w // 2 - 28), max(40, h // 2 + 24)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        2.6,
                        (255, 220, 80),
                        5,
                        cv2.LINE_AA,
                    )
                elif phase == "recording":
                    with self._phase_lock:
                        if pose is not None and len(self._recorded) < _MAX_REVIEW_FRAMES:
                            self._recorded.append(pose)
                            self._preview_jpegs.append(_encode_preview_jpeg(rgb))
                    cv2.circle(rgb, (22, 24), 7, (235, 65, 65), -1, cv2.LINE_AA)
                    cv2.putText(
                        rgb,
                        f"REC {ts:.1f}s",
                        (36, 30),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.65,
                        (255, 255, 255),
                        2,
                        cv2.LINE_AA,
                    )

                h, w = rgb.shape[:2]
                self.frame_ready.emit(self._request_id, rgb.tobytes(), w, h)
                time.sleep(0.01)

            with self._phase_lock:
                recorded = tuple(self._recorded)
                jpegs = tuple(self._preview_jpegs)

            if recorded and tracker is not None:
                dur = recorded[-1].timestamp_s - recorded[0].timestamp_s
                measured_fps = (
                    max(5.0, min(60.0, len(recorded) / dur))
                    if dur > 0.1 and len(recorded) >= 2
                    else 30.0
                )
                seq = PoseSequence(
                    fps=measured_fps,
                    frames=recorded,
                    tier_id=tracker.spec.tier_id,
                    has_hands=tracker.spec.has_hands,
                    preview_jpegs=jpegs,
                )
                self.finished.emit(self._request_id, seq, "")
            else:
                self.finished.emit(self._request_id, None, "")
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(self._request_id, None, str(exc))
        finally:
            cap.release()


import math  # noqa: E402


class MocapWorkerOwner(QObject):
    """Manages one active mocap QThread at a time with monotonic staleness & clean shutdown."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._parent = parent
        self._request_id = 0
        self._thread: Optional[QThread] = None
        self._worker: Optional[QObject] = None
        self._stop = threading.Event()
        self._cb_dl_progress: Optional[Callable[[int, int, int], None]] = None
        self._cb_dl_finished: Optional[Callable[[int, str, str], None]] = None
        self._cb_vid_progress: Optional[Callable[[int, int, int, bytes, int, int], None]] = None
        self._cb_frame: Optional[Callable[[int, bytes, int, int], None]] = None
        self._cb_pose: Optional[Callable[[int, object], None]] = None
        self._cb_countdown: Optional[Callable[[int, int], None]] = None
        self._cb_seq_finished: Optional[Callable[[int, object, str], None]] = None

    @Slot(int, int, int)
    def _relay_dl_progress(self, req_id: int, rec: int, total: int) -> None:
        if req_id == self._request_id and self._cb_dl_progress is not None:
            self._cb_dl_progress(req_id, rec, total)

    @Slot(int, str, str)
    def _relay_dl_finished(self, req_id: int, path: str, error: str) -> None:
        if req_id == self._request_id and self._cb_dl_finished is not None:
            self._cb_dl_finished(req_id, path, error)

    @Slot(int, int, int, bytes, int, int)
    def _relay_vid_progress(self, req_id: int, cur: int, total: int, rgb: bytes, w: int, h: int) -> None:
        if req_id == self._request_id and self._cb_vid_progress is not None:
            self._cb_vid_progress(req_id, cur, total, rgb, w, h)

    @Slot(int, bytes, int, int)
    def _relay_frame(self, req_id: int, rgb: bytes, w: int, h: int) -> None:
        if req_id == self._request_id and self._cb_frame is not None:
            self._cb_frame(req_id, rgb, w, h)

    @Slot(int, object)
    def _relay_pose(self, req_id: int, pose: object) -> None:
        if req_id == self._request_id and self._cb_pose is not None:
            self._cb_pose(req_id, pose)

    @Slot(int, int)
    def _relay_countdown(self, req_id: int, rem: int) -> None:
        if req_id == self._request_id and self._cb_countdown is not None:
            self._cb_countdown(req_id, rem)

    @Slot(int, object, str)
    def _relay_seq_finished(self, req_id: int, seq: object, error: str) -> None:
        if req_id == self._request_id and self._cb_seq_finished is not None:
            self._cb_seq_finished(req_id, seq, error)

    def current_request_id(self) -> int:
        return self._request_id

    def stop_active(self, *, wait_ms: int = 1500) -> None:
        self._request_id += 1
        self._stop.set()
        t = self._thread
        if t is not None and t.isRunning():
            t.quit()
            t.wait(wait_ms)
        self._thread = None
        self._worker = None

    def start_download(
        self,
        tier_id: str,
        *,
        cache_dir: Optional[Path] = None,
        on_progress: Callable[[int, int, int], None],
        on_finished: Callable[[int, str, str], None],
    ) -> int:
        self.stop_active()
        self._request_id += 1
        req_id = self._request_id
        self._cb_dl_progress = on_progress
        self._cb_dl_finished = on_finished
        self._stop = threading.Event()
        thread = QThread(self._parent)
        worker = _ModelDownloadWorker(req_id, tier_id, cache_dir, self._stop)
        self._launch(thread, worker)
        worker.progress.connect(self._relay_dl_progress, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._relay_dl_finished, Qt.ConnectionType.QueuedConnection)
        thread.start()
        return req_id

    def start_video_track(
        self,
        video_path: str,
        model_path: str,
        tier_id: str,
        *,
        start_s: float = 0.0,
        end_s: Optional[float] = None,
        tracker_factory: Optional[Callable[[str, str], OnnxPoseTracker]] = None,
        on_progress: Callable[[int, int, int, bytes, int, int], None],
        on_finished: Callable[[int, object, str], None],
    ) -> int:
        self.stop_active()
        self._request_id += 1
        req_id = self._request_id
        self._cb_vid_progress = on_progress
        self._cb_seq_finished = on_finished
        self._stop = threading.Event()
        thread = QThread(self._parent)
        worker = _VideoTrackWorker(
            req_id, video_path, model_path, tier_id, start_s, end_s, self._stop, tracker_factory
        )
        self._launch(thread, worker)
        worker.progress.connect(self._relay_vid_progress, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._relay_seq_finished, Qt.ConnectionType.QueuedConnection)
        thread.start()
        return req_id

    def start_webcam(
        self,
        camera_index: int,
        model_path: Optional[str],
        tier_id: str,
        *,
        countdown_seconds: int = 3,
        tracker_factory: Optional[Callable[[str, str], OnnxPoseTracker]] = None,
        mirror_preview: bool = True,
        auto_record: bool = False,
        on_frame: Callable[[int, bytes, int, int], None],
        on_countdown: Callable[[int, int], None],
        on_finished: Callable[[int, object, str], None],
        on_pose: Optional[Callable[[int, object], None]] = None,
    ) -> int:
        self.stop_active()
        self._request_id += 1
        req_id = self._request_id
        self._cb_frame = on_frame
        self._cb_pose = on_pose
        self._cb_countdown = on_countdown
        self._cb_seq_finished = on_finished
        self._stop = threading.Event()
        thread = QThread(self._parent)
        worker = _WebcamCaptureWorker(
            req_id,
            camera_index,
            model_path,
            tier_id,
            countdown_seconds,
            self._stop,
            tracker_factory,
            mirror_preview=mirror_preview,
            auto_record=auto_record,
        )
        self._launch(thread, worker)
        worker.frame_ready.connect(self._relay_frame, Qt.ConnectionType.QueuedConnection)
        if on_pose is not None:
            worker.pose_ready.connect(self._relay_pose, Qt.ConnectionType.QueuedConnection)
        worker.countdown.connect(self._relay_countdown, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._relay_seq_finished, Qt.ConnectionType.QueuedConnection)
        thread.start()
        return req_id

    def begin_webcam_recording(self, countdown_seconds: int = 3) -> bool:
        if isinstance(self._worker, _WebcamCaptureWorker) and self._thread is not None and self._thread.isRunning():
            self._worker.begin_recording(countdown_seconds)
            return True
        return False

    def stop_webcam_and_collect(self) -> None:
        self._stop.set()

    def _launch(self, thread: QThread, worker: QObject) -> None:
        worker.moveToThread(thread)
        thread.started.connect(worker.run)  # type: ignore[attr-defined]
        worker.finished.connect(thread.quit)  # type: ignore[attr-defined]
        thread.finished.connect(lambda t=thread, w=worker: release_worker_after_thread(t, w))
        self._thread = thread
        self._worker = worker


__all__ = ["MocapWorkerOwner"]
