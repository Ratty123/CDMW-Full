"""Tests for ONNX pose model cache/downloader, BlazePose/RTMW3D tracker, and background workers."""

from __future__ import annotations

import hashlib
import io
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from cdmw.services.mocap_models import (
    MOCAP_MODEL_SPECS,
    MocapModelError,
    download_model,
    register_local_model,
    resolve_model_path,
)
from cdmw.services.mocap_tracker import (
    OnnxPoseTracker,
    draw_pose_overlay,
    probe_video_info,
    track_video_file,
)
from cdmw.workers.mocap_worker import MocapWorkerOwner


def test_mocap_model_cache_atomic_download_hash_check_and_cancel(tmp_path) -> None:
    payload = b"ONNX-MOCK-MODEL-BYTES"
    digest = hashlib.sha256(payload).hexdigest()
    spec = MOCAP_MODEL_SPECS[0]
    from cdmw.services import mocap_models

    # Inject a test tier entry temporarily or test against a patched spec.
    old_specs = dict(mocap_models._SPEC_BY_ID)
    test_spec = SimpleNamespace(
        tier_id="fast_webcam",
        label=spec.label,
        description=spec.description,
        filename="test_model.onnx",
        url="https://example.invalid/test.onnx",
        sha256=digest,
        size_bytes=len(payload),
        backend_kind="blazepose",
        has_hands=False,
    )
    mocap_models._SPEC_BY_ID["fast_webcam"] = test_spec  # type: ignore[assignment]
    try:
        # 1. Cancelled download removes .part file cleanly.
        cancel_calls = 0

        def stop_second():
            nonlocal cancel_calls
            cancel_calls += 1
            return cancel_calls >= 2

        class _ChunkResp:
            headers = {"Content-Length": str(len(payload))}

            def __init__(self, data: bytes) -> None:
                self._buf = io.BytesIO(data)

            def read(self, n: int) -> bytes:
                return self._buf.read(4)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with pytest.raises(MocapModelError, match="cancelled"):
            download_model(
                "fast_webcam",
                cache_dir=tmp_path,
                should_stop=stop_second,
                opener=lambda _r: _ChunkResp(payload),
            )
        assert not (tmp_path / "test_model.onnx.part").exists()
        assert resolve_model_path("fast_webcam", cache_dir=tmp_path) is None

        # 2. Mismatched checksum cleans up .part and fails.
        with pytest.raises(MocapModelError, match="checksum mismatch"):
            download_model(
                "fast_webcam",
                cache_dir=tmp_path,
                opener=lambda _r: _ChunkResp(b"CORRUPT"),
            )
        assert not (tmp_path / "test_model.onnx.part").exists()

        # 3. Valid checksum commits atomically and subsequent resolve hits cache.
        progress = []
        dest = download_model(
            "fast_webcam",
            cache_dir=tmp_path,
            on_progress=lambda r, t: progress.append((r, t)),
            opener=lambda _r: _ChunkResp(payload),
        )
        assert dest.is_file()
        assert dest.read_bytes() == payload
        assert progress[-1] == (len(payload), len(payload))
        assert resolve_model_path("fast_webcam", cache_dir=tmp_path) == dest
    finally:
        mocap_models._SPEC_BY_ID.clear()
        mocap_models._SPEC_BY_ID.update(old_specs)


def test_register_local_model_validates_extension_and_copies(tmp_path) -> None:
    bad = tmp_path / "not_onnx.txt"
    bad.write_text("hi", encoding="utf-8")
    with pytest.raises(MocapModelError):
        register_local_model("fast_webcam", bad, cache_dir=tmp_path / "cache")

    good = tmp_path / "custom.onnx"
    good.write_bytes(b"custom-onnx")
    out = register_local_model("fast_webcam", good, cache_dir=tmp_path / "cache")
    assert out.is_file()
    assert out.read_bytes() == b"custom-onnx"


def _fake_blazepose_outputs() -> list[np.ndarray]:
    lm_2d = np.zeros((1, 195), dtype=np.float32)
    lm_3d = np.zeros((1, 117), dtype=np.float32)
    pts = {
        0: (0.0, -0.7, 0.0),
        11: (0.18, -0.45, 0.0),
        12: (-0.18, -0.45, 0.0),
        13: (0.40, -0.45, 0.0),
        14: (-0.40, -0.45, 0.0),
        15: (0.64, -0.45, 0.0),
        16: (-0.64, -0.45, 0.0),
        23: (0.10, 0.0, 0.0),
        24: (-0.10, 0.0, 0.0),
        25: (0.10, 0.42, 0.0),
        26: (-0.10, 0.42, 0.0),
        27: (0.10, 0.85, 0.0),
        28: (-0.10, 0.85, 0.0),
        31: (0.10, 0.90, -0.12),
        32: (-0.10, 0.90, -0.12),
    }
    for idx, (x, y, z) in pts.items():
        lm_2d[0, idx * 5:(idx + 1) * 5] = [128.0 + x * 80.0, 128.0 + y * 80.0, z * 80.0, 5.0, 5.0]
        lm_3d[0, idx * 3:(idx + 1) * 3] = [x, y, z]
    return [lm_2d, np.array([[0.99]], dtype=np.float32), lm_3d]


def _fake_rtmw_outputs() -> list[np.ndarray]:
    kpts = np.zeros((1, 133, 3), dtype=np.float32)
    scores = np.full((1, 133), 0.95, dtype=np.float32)
    coords = {
        0: (144, 40, 0.0),
        5: (174, 110, 0.0),
        6: (114, 110, 0.0),
        7: (210, 140, 0.0),
        8: (78, 140, 0.0),
        9: (230, 180, -0.1),
        10: (58, 180, -0.1),
        11: (164, 210, 0.0),
        12: (124, 210, 0.0),
        13: (164, 285, 0.0),
        14: (124, 285, 0.0),
        15: (164, 355, 0.0),
        16: (124, 355, 0.0),
        17: (164, 365, -0.1),
        20: (124, 365, -0.1),
        96: (238, 188, -0.1),
        108: (224, 190, -0.1),
        117: (50, 188, -0.1),
        129: (64, 190, -0.1),
    }
    for idx, (x, y, z) in coords.items():
        kpts[0, idx] = [x, y, z]
    return [kpts, scores]


class _FakeSession:
    def __init__(self, shape, out_fn) -> None:
        self._shape = shape
        self._out_fn = out_fn

    def get_inputs(self):
        return [SimpleNamespace(name="input", shape=self._shape)]

    def run(self, _outputs, feed):
        arr = next(iter(feed.values()))
        assert tuple(arr.shape) == tuple(self._shape)
        return self._out_fn()


def test_onnx_pose_tracker_decodes_blazepose_and_rtmw3d_and_draws_overlay(tmp_path) -> None:
    model_file = tmp_path / "m.onnx"
    model_file.write_bytes(b"onnx")
    bgr = np.zeros((240, 320, 3), dtype=np.uint8)

    bp = OnnxPoseTracker(
        model_file,
        tier_id="fast_webcam",
        session_factory=lambda _p: _FakeSession((1, 256, 256, 3), _fake_blazepose_outputs),
    )
    frame_bp = bp.estimate_frame(bgr, timestamp_s=0.1)
    assert frame_bp is not None
    assert "hips" in frame_bp.keypoints_3d and "right_hand" in frame_bp.keypoints_3d
    assert frame_bp.keypoints_3d["head"][1] > frame_bp.keypoints_3d["hips"][1]  # +Y is up

    rtmw = OnnxPoseTracker(
        model_file,
        tier_id="accurate_video",
        session_factory=lambda _p: _FakeSession((1, 3, 384, 288), _fake_rtmw_outputs),
    )
    frame_r = rtmw.estimate_frame(bgr, timestamp_s=0.2)
    assert frame_r is not None
    assert "right_index1" in frame_r.keypoints_3d and "left_hand" in frame_r.keypoints_3d
    rgb = draw_pose_overlay(bgr, frame_r)
    assert rgb.shape == (240, 320, 3) and rgb.dtype == np.uint8


def test_video_probe_track_and_worker_cancellation(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    video = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 30.0, (160, 120))
    assert writer.isOpened()
    for _ in range(12):
        writer.write(np.full((120, 160, 3), 64, dtype=np.uint8))
    writer.release()

    info = probe_video_info(video)
    assert info.width == 160 and info.height == 120 and info.frame_count >= 10

    model_file = tmp_path / "m.onnx"
    model_file.write_bytes(b"onnx")
    tracker = OnnxPoseTracker(
        model_file,
        tier_id="fast_webcam",
        session_factory=lambda _p: _FakeSession((1, 256, 256, 3), _fake_blazepose_outputs),
    )
    seq = track_video_file(video, tracker, start_s=0.0, end_s=0.35, target_fps=30.0)
    assert len(seq.frames) >= 5

    # Worker owner test + clean shutdown.
    from PySide6.QtCore import QObject

    holder = QObject()
    owner = MocapWorkerOwner(holder)
    done = []
    req_id = owner.start_video_track(
        str(video),
        str(model_file),
        "fast_webcam",
        tracker_factory=lambda _m, _t: tracker,
        on_progress=lambda *_a: None,
        on_finished=lambda r, s, e: done.append((r, s, e)),
    )
    app = QApplication.instance()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not done:
        app.processEvents()
        time.sleep(0.01)
    assert done and done[0][0] == req_id and done[0][2] == ""
    owner.stop_active()


def test_tracker_preserves_forward_negative_z_synthesizes_ear_head_and_gates_offscreen(tmp_path) -> None:
    model_file = tmp_path / "m.onnx"
    model_file.write_bytes(b"onnx")
    bgr = np.zeros((240, 320, 3), dtype=np.uint8)

    def _blaze_forward_with_ears():
        lm_2d = np.zeros((1, 195), dtype=np.float32)
        lm_3d = np.zeros((1, 117), dtype=np.float32)
        # Person facing camera: nose in front (-Z = -0.10), left_hand reaching toward camera (-Z = -0.45),
        # left_foot far off-screen below (cy = 400 px -> > 1.03 normalized y).
        pts_2d = {
            0: (128.0, 60.0),
            7: (136.0, 58.0),
            8: (120.0, 58.0),
            11: (148.0, 95.0),
            12: (108.0, 95.0),
            15: (155.0, 110.0),
            27: (140.0, 420.0),
        }
        pts_3d = {
            0: (0.0, -0.68, -0.10),
            7: (0.08, -0.66, 0.0),
            8: (-0.08, -0.66, 0.0),
            11: (0.18, -0.45, 0.0),
            12: (-0.18, -0.45, 0.0),
            15: (0.20, -0.40, -0.45),
            27: (0.12, 0.90, 0.0),
        }
        for idx, (x, y, z) in pts_3d.items():
            px, py = pts_2d[idx]
            lm_2d[0, idx * 5:(idx + 1) * 5] = [px, py, 0.0, 5.0, 5.0]
            lm_3d[0, idx * 3:(idx + 1) * 3] = [x, y, z]
        return [lm_2d, np.array([[0.99]], dtype=np.float32), lm_3d]

    bp = OnnxPoseTracker(
        model_file,
        tier_id="fast_webcam",
        session_factory=lambda _p: _FakeSession((1, 256, 256, 3), _blaze_forward_with_ears),
    )
    frame = bp.estimate_frame(bgr, timestamp_s=0.0)
    assert frame is not None
    # Negative Z toward camera is preserved (not inverted backwards).
    assert frame.keypoints_3d["left_hand"][2] < -0.40
    # Head sits at ear midpoint rather than nose tip.
    assert abs(frame.keypoints_3d["head"][2]) < 0.02
    assert frame.keypoints_3d["nose"][2] < -0.05
    # Off-screen foot below frame gets down-weighted cleanly.
    assert frame.confidences["left_foot"] <= 0.16


def test_synthesize_spine_handles_missing_pts_2d_keys() -> None:
    from cdmw.services.mocap_tracker import OnnxPoseTracker

    pts_3d = {
        "left_upper_arm": (0.2, -0.4, 0.0),
        "right_upper_arm": (-0.2, -0.4, 0.0),
        "left_thigh": (0.1, 0.2, 0.0),
        "right_thigh": (-0.1, 0.2, 0.0),
        "left_ear": (0.08, -0.6, 0.0),
        "right_ear": (-0.08, -0.6, 0.0),
    }
    pts_2d = {"left_upper_arm": (0.6, 0.3)}
    confs = {k: 0.9 for k in pts_3d}
    OnnxPoseTracker._synthesize_spine(pts_3d, pts_2d, confs)
    assert "spine" in pts_3d
    assert "spine2" in pts_3d
    assert "hips" in pts_3d
    assert "head" in pts_3d
