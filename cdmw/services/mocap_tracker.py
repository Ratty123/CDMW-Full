"""ONNX Runtime 3D pose tracking and OpenCV video/camera helpers for motion capture."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from .mocap_models import get_model_spec

cv2 = None


def _cv2():
    global cv2
    if cv2 is None:
        import cv2 as _mod

        cv2 = _mod
    return cv2


class MocapTrackerError(RuntimeError):
    """Raised when video capture or ONNX pose inference fails."""


@dataclass(frozen=True)
class PoseFrame:
    timestamp_s: float
    keypoints_3d: Dict[str, Tuple[float, float, float]]
    keypoints_2d: Dict[str, Tuple[float, float]]
    confidences: Dict[str, float]


@dataclass(frozen=True)
class PoseSequence:
    fps: float
    frames: Tuple[PoseFrame, ...]
    tier_id: str
    has_hands: bool
    preview_jpegs: Tuple[bytes, ...] = ()


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    fps: float
    frame_count: int
    duration_s: float


@dataclass(frozen=True)
class CameraInfo:
    index: int
    label: str
    width: int
    height: int


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-min(40.0, x))
        return 1.0 / (1.0 + z)
    z = math.exp(max(-40.0, x))
    return z / (1.0 + z)


def _mid(a: Tuple[float, ...], b: Tuple[float, ...]) -> Tuple[float, ...]:
    return tuple((x + y) * 0.5 for x, y in zip(a, b))


def _lerp_pt(a: Tuple[float, ...], b: Tuple[float, ...], t: float) -> Tuple[float, ...]:
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def _letterbox(rgb: np.ndarray, dst_w: int, dst_h: int) -> Tuple[np.ndarray, float, float, float]:
    src_h, src_w = rgb.shape[:2]
    scale = min(dst_w / max(1, src_w), dst_h / max(1, src_h))
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    resized = _cv2().resize(rgb, (new_w, new_h), interpolation=_cv2().INTER_LINEAR)
    canvas = np.zeros((dst_h, dst_w, 3), dtype=np.uint8)
    pad_x = (dst_w - new_w) // 2
    pad_y = (dst_h - new_h) // 2
    canvas[pad_y:pad_y + new_h, pad_x:pad_x + new_w] = resized
    return canvas, scale, float(pad_x), float(pad_y)


# BlazePose 33 landmarks -> canonical body keys.
_BLAZE_BODY = {
    0: "nose",
    7: "left_ear",
    8: "right_ear",
    11: "left_upper_arm",
    12: "right_upper_arm",
    13: "left_forearm",
    14: "right_forearm",
    15: "left_hand",
    16: "right_hand",
    23: "left_thigh",
    24: "right_thigh",
    25: "left_shin",
    26: "right_shin",
    27: "left_foot",
    28: "right_foot",
    31: "left_toe",
    32: "right_toe",
}

# COCO-WholeBody 133 landmarks -> canonical body + finger keys.
_RTMW_BODY = {
    0: "nose",
    3: "left_ear",
    4: "right_ear",
    5: "left_upper_arm",
    6: "right_upper_arm",
    7: "left_forearm",
    8: "right_forearm",
    9: "left_hand",
    10: "right_hand",
    11: "left_thigh",
    12: "right_thigh",
    13: "left_shin",
    14: "right_shin",
    15: "left_foot",
    16: "right_foot",
    17: "left_toe",
    20: "right_toe",
    # Hands (wrist root 91/112 + finger MCP/PIP indices)
    92: "left_thumb1",
    93: "left_thumb2",
    96: "left_index1",
    97: "left_index2",
    100: "left_middle1",
    101: "left_middle2",
    104: "left_ring1",
    105: "left_ring2",
    108: "left_pinky1",
    109: "left_pinky2",
    113: "right_thumb1",
    114: "right_thumb2",
    117: "right_index1",
    118: "right_index2",
    121: "right_middle1",
    122: "right_middle2",
    125: "right_ring1",
    126: "right_ring2",
    129: "right_pinky1",
    130: "right_pinky2",
}


class OnnxPoseTracker:
    """Runs BlazePose or RTMW3D-L ONNX pose inference on BGR video/webcam frames."""

    def __init__(
        self,
        model_path: Path | str,
        *,
        tier_id: str = "fast_webcam",
        session_factory: Optional[Callable[[str], object]] = None,
    ) -> None:
        self.spec = get_model_spec(tier_id)
        self.model_path = Path(model_path)
        if session_factory is not None:
            self._session = session_factory(str(self.model_path))
        else:
            try:
                import onnxruntime as ort
            except ImportError as exc:  # pragma: no cover - verified by dependency tests
                raise MocapTrackerError(f"onnxruntime is not installed: {exc}") from exc
            self._session = ort.InferenceSession(
                str(self.model_path),
                providers=["CPUExecutionProvider"],
            )
        inp = self._session.get_inputs()[0]
        self._input_name = inp.name
        shape = list(getattr(inp, "shape", ()) or ())
        self._nhwc = len(shape) == 4 and (shape[-1] == 3 or shape[-1] == "3")
        if self.spec.backend_kind == "rtmw3d":
            self._dst_h, self._dst_w = 384, 288
        else:
            self._dst_h, self._dst_w = 256, 256

    def estimate_frame(self, bgr_frame: np.ndarray, timestamp_s: float = 0.0) -> Optional[PoseFrame]:
        if bgr_frame is None or bgr_frame.size == 0:
            return None
        src_h, src_w = bgr_frame.shape[:2]
        rgb = _cv2().cvtColor(bgr_frame, _cv2().COLOR_BGR2RGB)
        crop, scale, pad_x, pad_y = _letterbox(rgb, self._dst_w, self._dst_h)
        arr = crop.astype(np.float32)

        if self.spec.backend_kind == "rtmw3d":
            mean = np.array([123.675, 116.28, 103.53], dtype=np.float32)
            std = np.array([58.395, 57.12, 57.375], dtype=np.float32)
            arr = (arr - mean) / std
        else:
            arr = arr / 255.0

        tensor = arr[None, ...] if self._nhwc else np.transpose(arr, (2, 0, 1))[None, ...]
        outputs = self._session.run(None, {self._input_name: tensor})
        if self.spec.backend_kind == "rtmw3d":
            return self._parse_rtmw3d(outputs, timestamp_s, src_w, src_h, scale, pad_x, pad_y)
        return self._parse_blazepose(outputs, timestamp_s, src_w, src_h, scale, pad_x, pad_y)

    def _parse_blazepose(
        self,
        outputs,
        timestamp_s: float,
        src_w: int,
        src_h: int,
        scale: float,
        pad_x: float,
        pad_y: float,
    ) -> Optional[PoseFrame]:
        lm_2d = None
        lm_3d = None
        presence_score = 1.0
        for out in outputs:
            flat = np.asarray(out, dtype=np.float32).reshape(-1)
            if flat.size == 1:
                v = float(flat[0])
                presence_score = _sigmoid(v) if (v < 0.0 or v > 1.0) else v
            elif flat.size == 195 and lm_2d is None:
                lm_2d = flat.reshape(39, 5)
            elif flat.size == 117 and lm_3d is None:
                lm_3d = flat.reshape(39, 3)

        if presence_score < 0.15 or (lm_2d is None and lm_3d is None):
            return None

        pts_2d: Dict[str, Tuple[float, float]] = {}
        pts_3d: Dict[str, Tuple[float, float, float]] = {}
        confs: Dict[str, float] = {}

        norm_2d_scale = 256.0 if (lm_2d is not None and np.max(np.abs(lm_2d[:33, :2])) <= 1.5) else 1.0
        for idx, can in _BLAZE_BODY.items():
            vis = 1.0
            if lm_2d is not None:
                cx = float(lm_2d[idx, 0]) * norm_2d_scale
                cy = float(lm_2d[idx, 1]) * norm_2d_scale
                vis = _sigmoid(float(lm_2d[idx, 3]))
                pres = float(lm_2d[idx, 4])
                if abs(pres) > 1e-6:
                    vis = min(vis, _sigmoid(pres))
                ox = (cx - pad_x) / max(scale, 1e-6)
                oy = (cy - pad_y) / max(scale, 1e-6)
                nx, ny = ox / max(1, src_w), oy / max(1, src_h)
                pts_2d[can] = (nx, ny)
                if nx < -0.03 or nx > 1.03 or ny < -0.03 or ny > 1.03:
                    vis = min(vis, 0.15)
            if lm_3d is not None:
                # BlazePose world coords: +X = subject's left, +Y = down, +Z = away from camera (-Z = forward).
                pts_3d[can] = (float(lm_3d[idx, 0]), -float(lm_3d[idx, 1]), float(lm_3d[idx, 2]))
            elif can in pts_2d:
                pts_3d[can] = (pts_2d[can][0] - 0.5, 1.0 - pts_2d[can][1], float(lm_2d[idx, 2]) / 256.0)  # type: ignore[index]
            confs[can] = vis

        self._synthesize_spine(pts_3d, pts_2d, confs)
        return PoseFrame(timestamp_s=timestamp_s, keypoints_3d=pts_3d, keypoints_2d=pts_2d, confidences=confs)

    def _parse_rtmw3d(
        self,
        outputs,
        timestamp_s: float,
        src_w: int,
        src_h: int,
        scale: float,
        pad_x: float,
        pad_y: float,
    ) -> Optional[PoseFrame]:
        kpts = None
        scores = None
        for out in outputs:
            arr = np.asarray(out, dtype=np.float32)
            if arr.ndim == 3 and arr.shape[-2:] == (133, 3):
                kpts = arr[0]
            elif arr.ndim == 2 and arr.shape[-1] == 133:
                scores = arr[0]
        if kpts is None:
            return None
        if scores is None:
            scores = np.ones((133,), dtype=np.float32)

        pts_2d: Dict[str, Tuple[float, float]] = {}
        raw_xy: Dict[str, Tuple[float, float, float]] = {}
        confs: Dict[str, float] = {}
        for idx, can in _RTMW_BODY.items():
            x_c, y_c, z_m = float(kpts[idx, 0]), float(kpts[idx, 1]), float(kpts[idx, 2])
            ox = (x_c - pad_x) / max(scale, 1e-6)
            oy = (y_c - pad_y) / max(scale, 1e-6)
            nx, ny = ox / max(1, src_w), oy / max(1, src_h)
            pts_2d[can] = (nx, ny)
            raw_xy[can] = (ox, oy, z_m)
            conf = float(max(0.0, min(1.0, scores[idx])))
            if nx < -0.03 or nx > 1.03 or ny < -0.03 or ny > 1.03:
                conf = min(conf, 0.15)
            confs[can] = conf

        # Scale image pixels to metric X/Y around hip center (~0.50m shoulder-to-hip reference).
        hips_xy = _mid(raw_xy["left_thigh"][:2], raw_xy["right_thigh"][:2])
        shld_xy = _mid(raw_xy["left_upper_arm"][:2], raw_xy["right_upper_arm"][:2])
        torso_px = max(20.0, math.hypot(shld_xy[0] - hips_xy[0], shld_xy[1] - hips_xy[1]))
        px_to_m = 0.50 / torso_px

        pts_3d: Dict[str, Tuple[float, float, float]] = {}
        for can, (ox, oy, z_m) in raw_xy.items():
            pts_3d[can] = ((ox - hips_xy[0]) * px_to_m, -(oy - hips_xy[1]) * px_to_m, z_m)

        self._synthesize_spine(pts_3d, pts_2d, confs)
        return PoseFrame(timestamp_s=timestamp_s, keypoints_3d=pts_3d, keypoints_2d=pts_2d, confidences=confs)

    @staticmethod
    def _synthesize_spine(
        pts_3d: Dict[str, Tuple[float, float, float]],
        pts_2d: Dict[str, Tuple[float, float]],
        confs: Dict[str, float],
    ) -> None:
        if "head" not in pts_3d:
            if (
                "left_ear" in pts_3d
                and "right_ear" in pts_3d
                and min(confs.get("left_ear", 1.0), confs.get("right_ear", 1.0)) >= 0.2
            ):
                pts_3d["head"] = _mid(pts_3d["left_ear"], pts_3d["right_ear"])  # type: ignore[assignment]
                if "left_ear" in pts_2d and "right_ear" in pts_2d:
                    pts_2d["head"] = _mid(pts_2d["left_ear"], pts_2d["right_ear"])  # type: ignore[assignment]
                confs["head"] = min(confs.get("left_ear", 1.0), confs.get("right_ear", 1.0))
            elif "nose" in pts_3d:
                nx, ny, nz = pts_3d["nose"]
                pts_3d["head"] = (nx, ny, nz + 0.06)
                if "nose" in pts_2d:
                    pts_2d["head"] = pts_2d["nose"]
                confs["head"] = confs.get("nose", 1.0)
        if "left_thigh" in pts_3d and "right_thigh" in pts_3d:
            hips = _mid(pts_3d["left_thigh"], pts_3d["right_thigh"])
            pts_3d["hips"] = hips  # type: ignore[assignment]
            if "left_thigh" in pts_2d and "right_thigh" in pts_2d:
                pts_2d["hips"] = _mid(pts_2d["left_thigh"], pts_2d["right_thigh"])  # type: ignore[assignment]
            confs["hips"] = min(confs.get("left_thigh", 1.0), confs.get("right_thigh", 1.0))
        if "left_upper_arm" in pts_3d and "right_upper_arm" in pts_3d:
            chest = _mid(pts_3d["left_upper_arm"], pts_3d["right_upper_arm"])
            chest_2d = (
                _mid(pts_2d["left_upper_arm"], pts_2d["right_upper_arm"])
                if ("left_upper_arm" in pts_2d and "right_upper_arm" in pts_2d)
                else None
            )
            chest_c = min(confs.get("left_upper_arm", 1.0), confs.get("right_upper_arm", 1.0))
            pts_3d["spine2"] = chest  # type: ignore[assignment]
            if chest_2d is not None:
                pts_2d["spine2"] = chest_2d  # type: ignore[assignment]
            confs["spine2"] = chest_c
            pts_3d["left_shoulder"] = _lerp_pt(chest, pts_3d["left_upper_arm"], 0.65)  # type: ignore[assignment]
            pts_3d["right_shoulder"] = _lerp_pt(chest, pts_3d["right_upper_arm"], 0.65)  # type: ignore[assignment]
            confs["left_shoulder"] = chest_c
            confs["right_shoulder"] = chest_c
            if "hips" in pts_3d:
                pts_3d["spine"] = _lerp_pt(pts_3d["hips"], chest, 0.33)  # type: ignore[assignment]
                pts_3d["spine1"] = _lerp_pt(pts_3d["hips"], chest, 0.67)  # type: ignore[assignment]
                confs["spine"] = min(confs["hips"], chest_c)
                confs["spine1"] = confs["spine"]
            if "head" in pts_3d:
                pts_3d["neck"] = _lerp_pt(chest, pts_3d["head"], 0.35)  # type: ignore[assignment]
                if chest_2d is not None and "head" in pts_2d:
                    pts_2d["neck"] = _lerp_pt(chest_2d, pts_2d["head"], 0.35)  # type: ignore[assignment]
                confs["neck"] = min(chest_c, confs.get("head", 1.0))


_OVERLAY_LINKS = (
    ("hips", "spine2"),
    ("spine2", "neck"),
    ("neck", "head"),
    ("spine2", "left_upper_arm"),
    ("left_upper_arm", "left_forearm"),
    ("left_forearm", "left_hand"),
    ("spine2", "right_upper_arm"),
    ("right_upper_arm", "right_forearm"),
    ("right_forearm", "right_hand"),
    ("hips", "left_thigh"),
    ("left_thigh", "left_shin"),
    ("left_shin", "left_foot"),
    ("hips", "right_thigh"),
    ("right_thigh", "right_shin"),
    ("right_shin", "right_foot"),
)


def draw_pose_overlay(bgr_frame: np.ndarray, pose: Optional[PoseFrame]) -> np.ndarray:
    """Draw a clean RGB preview frame with overlaid skeleton bones and joint markers."""

    cv = _cv2()
    canvas = cv.cvtColor(bgr_frame, cv.COLOR_BGR2RGB).copy()
    if pose is None:
        return canvas
    h, w = canvas.shape[:2]
    for a, b in _OVERLAY_LINKS:
        if a in pose.keypoints_2d and b in pose.keypoints_2d:
            if pose.confidences.get(a, 1.0) < 0.2 or pose.confidences.get(b, 1.0) < 0.2:
                continue
            pa = (int(pose.keypoints_2d[a][0] * w), int(pose.keypoints_2d[a][1] * h))
            pb = (int(pose.keypoints_2d[b][0] * w), int(pose.keypoints_2d[b][1] * h))
            cv.line(canvas, pa, pb, (80, 210, 255), 2, cv.LINE_AA)
    for key, (nx, ny) in pose.keypoints_2d.items():
        if pose.confidences.get(key, 1.0) < 0.2:
            continue
        pt = (int(nx * w), int(ny * h))
        cv.circle(canvas, pt, 3, (255, 190, 60), -1, cv.LINE_AA)
    return canvas


def probe_video_info(path: Path | str) -> VideoInfo:
    cv = _cv2()
    cap = cv.VideoCapture(str(path))
    if not cap.isOpened():
        raise MocapTrackerError(f"Could not open video file: {path}")
    try:
        w = int(cap.get(cv.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv.CAP_PROP_FRAME_HEIGHT) or 0)
        fps = float(cap.get(cv.CAP_PROP_FPS) or 30.0)
        count = int(cap.get(cv.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 1e-3:
            fps = 30.0
        dur = count / fps if count > 0 else 0.0
        return VideoInfo(width=w, height=h, fps=fps, frame_count=count, duration_s=dur)
    finally:
        cap.release()


def read_video_preview_frame(path: Path | str, timestamp_s: float = 0.0) -> Optional[np.ndarray]:
    cv = _cv2()
    cap = cv.VideoCapture(str(path))
    if not cap.isOpened():
        return None
    try:
        fps = float(cap.get(cv.CAP_PROP_FPS) or 30.0) or 30.0
        idx = max(0, int(round(max(0.0, timestamp_s) * fps)))
        cap.set(cv.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        return frame if ok else None
    finally:
        cap.release()


def track_video_file(
    path: Path | str,
    tracker: OnnxPoseTracker,
    *,
    start_s: float = 0.0,
    end_s: Optional[float] = None,
    target_fps: float = 30.0,
    on_progress: Optional[Callable[[int, int, Optional[np.ndarray]], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> PoseSequence:
    """Decode and pose-track a video range at up to `target_fps` with cooperative cancellation."""

    cv = _cv2()
    cap = cv.VideoCapture(str(path))
    if not cap.isOpened():
        raise MocapTrackerError(f"Could not open video file: {path}")
    try:
        src_fps = float(cap.get(cv.CAP_PROP_FPS) or 30.0) or 30.0
        total_frames = int(cap.get(cv.CAP_PROP_FRAME_COUNT) or 0)
        start_f = max(0, int(round(max(0.0, start_s) * src_fps)))
        if end_s is None:
            end_f = total_frames if total_frames > 0 else 10_000_000
        else:
            end_f = min(total_frames or 10_000_000, max(start_f + 1, int(round(end_s * src_fps))))
        if start_f > 0:
            cap.set(cv.CAP_PROP_POS_FRAMES, start_f)

        step = max(1, int(round(src_fps / max(1.0, target_fps))))
        frames: List[PoseFrame] = []
        span = max(1, end_f - start_f)
        cur_f = start_f
        while cur_f < end_f:
            if should_stop is not None and should_stop():
                raise MocapTrackerError("Video tracking cancelled.")
            ok, bgr = cap.read()
            if not ok:
                break
            if (cur_f - start_f) % step == 0:
                ts = (cur_f - start_f) / src_fps
                pose = tracker.estimate_frame(bgr, timestamp_s=ts)
                if pose is not None:
                    frames.append(pose)
                if on_progress is not None:
                    preview_rgb = draw_pose_overlay(bgr, pose) if len(frames) % 4 == 1 else None
                    on_progress(cur_f - start_f + 1, span, preview_rgb)
            cur_f += 1

        if not frames:
            raise MocapTrackerError("No human pose could be detected in the selected video range.")
        return PoseSequence(
            fps=src_fps / step,
            frames=tuple(frames),
            tier_id=tracker.spec.tier_id,
            has_hands=tracker.spec.has_hands,
        )
    finally:
        cap.release()


def open_camera(index: int):
    """Open webcam `index`, preferring DirectShow on Windows to avoid MSMF stalls."""

    cv = _cv2()
    if sys.platform == "win32":
        cap_dshow = getattr(cv, "CAP_DSHOW", None)
        if cap_dshow is not None:
            try:
                cap = cv.VideoCapture(index, cap_dshow)
                if cap.isOpened():
                    return cap
                cap.release()
            except TypeError:
                pass
    return cv.VideoCapture(index)


def enumerate_cameras(max_index: int = 4) -> Tuple[CameraInfo, ...]:
    cv = _cv2()
    found: List[CameraInfo] = []
    for idx in range(max_index):
        cap = open_camera(idx)
        try:
            if cap.isOpened():
                w = int(cap.get(cv.CAP_PROP_FRAME_WIDTH) or 640)
                h = int(cap.get(cv.CAP_PROP_FRAME_HEIGHT) or 480)
                found.append(CameraInfo(index=idx, label=f"Camera {idx} ({w}×{h})", width=w, height=h))
        finally:
            cap.release()
    return tuple(found)


__all__ = [
    "CameraInfo",
    "MocapTrackerError",
    "OnnxPoseTracker",
    "PoseFrame",
    "PoseSequence",
    "VideoInfo",
    "draw_pose_overlay",
    "enumerate_cameras",
    "open_camera",
    "probe_video_info",
    "read_video_preview_frame",
    "track_video_file",
]
