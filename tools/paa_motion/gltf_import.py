"""Read an animation back from a `.glb` or `.gltf`, as a `.paa` clip.

The other half of `gltf.py`. That module writes the skeleton as a node hierarchy named
after the bones, with each node's bind transform and the clip's animated local transforms;
an animator opens it in Blender, changes the motion, and exports glTF again. This reads
that file and turns each animated node back into a track:

    delta = decompose(bind, local)      the inverse of pose.compose

Nodes are matched to bones by name, so Blender's own additions -- an armature object, a
renamed duplicate such as `Bip01 L Hand.001` -- are tolerated; a node that matches no bone
is reported, never guessed at. Samples land on the 30 Hz frame grid the game plays.

The new clip takes everything the file format needs but glTF does not carry (flags, tag,
unit scale, skeleton path, the bounds frames) from a template clip: the one the motion
was exported from. A bone the file does not animate keeps the template's track.
"""

from __future__ import annotations

import json
import re
import struct
from bisect import bisect_left, bisect_right
from urllib.parse import unquote
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from .edit import _rebuild, decompose
from .format import FLAG_PACKED, FPS, BoneTrack, MotionClip
from .pose import Transform, bind_transform, quat_normalize, quat_slerp

_COMPONENT = {5120: ("b", 127.0), 5121: ("B", 255.0), 5122: ("h", 32767.0),
              5123: ("H", 65535.0), 5125: ("I", None), 5126: ("f", None)}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


class GltfImportError(ValueError):
    """Raised when a file holds no animation this module can read onto the skeleton."""


@dataclass(frozen=True)
class ImportReport:
    clip: MotionClip
    matched: Tuple[str, ...]
    unmatched: Tuple[str, ...]
    seconds: float
    animation: str


def _load(path: Path) -> Tuple[dict, bytes]:
    try:
        document, blob = _read_document(path)
    except (struct.error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GltfImportError("The file is damaged or cut short. Export it again.") from exc
    if not isinstance(document, dict):
        raise GltfImportError("The file is not glTF")
    return document, blob


def _read_document(path: Path) -> Tuple[dict, bytes]:
    data = path.read_bytes()
    if data[:4] == b"glTF":
        _magic, _version, length = struct.unpack_from("<4sII", data, 0)
        offset, document, blob = 12, None, b""
        while offset < min(length, len(data)):
            size, kind = struct.unpack_from("<II", data, offset)
            chunk = data[offset + 8: offset + 8 + size]
            if kind == 0x4E4F534A:
                document = json.loads(chunk.decode("utf-8"))
            elif kind == 0x004E4942:
                blob = chunk
            offset += 8 + size
        if document is None:
            raise GltfImportError("The .glb has no JSON chunk")
        return document, blob
    document = json.loads(data.decode("utf-8"))
    buffers = document.get("buffers") or []
    blob = b""
    if buffers:
        uri = buffers[0].get("uri", "")
        if uri.startswith("data:"):
            import base64

            blob = base64.b64decode(uri.split(",", 1)[1])
        elif uri:
            # Exporters percent-encode buffer names: `my%20walk.bin`.
            external = (path.parent / unquote(uri)).resolve()
            if path.parent.resolve() not in external.parents:
                raise GltfImportError("The .gltf points at a buffer outside its own folder")
            blob = external.read_bytes()
    return document, blob


def _accessor(document: dict, blob: bytes, index: int) -> List[Tuple[float, ...]]:
    accessor = document["accessors"][index]
    if accessor.get("sparse"):
        raise GltfImportError("The file stores its keys as sparse data. Export it again without that option.")
    fmt, norm = _COMPONENT[accessor["componentType"]]
    width = _WIDTH[accessor["type"]]
    if "bufferView" not in accessor:
        # glTF 2.0: an accessor without data reads as zeros.
        return [(0.0,) * width for _ in range(accessor["count"])]
    view = document["bufferViews"][accessor["bufferView"]]
    size = struct.calcsize("<" + fmt)
    stride = view.get("byteStride") or size * width
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    rows = []
    if start < 0 or (accessor["count"] and start + (accessor["count"] - 1) * stride + size * width > len(blob)):
        raise GltfImportError("The file is damaged or cut short. Export it again.")
    for row in range(accessor["count"]):
        values = struct.unpack_from("<" + fmt * width, blob, start + row * stride)
        if norm:
            # Integer outputs are only valid normalized (glTF 2.0, animation samplers).
            values = tuple(max(-1.0, v / norm) for v in values)
        rows.append(tuple(float(v) for v in values))
    return rows


#: Key times are float32 in the file; a key meant for frame 12 can land a hair either side.
_TIME_EPSILON = 1e-4


def _sample(times: Sequence[float], values: Sequence[Tuple[float, ...]], at: float,
            rotation: bool, step: bool, cubic: bool = False) -> Tuple[float, ...]:
    if cubic and len(values) == len(times) * 3:
        if at <= times[0]:
            val = values[1]
            return quat_normalize(val) if rotation else val
        if at >= times[-1]:
            val = values[-2]
            return quat_normalize(val) if rotation else val
        index = min(max(1, bisect_left(times, at)), len(times) - 1)
        left, right = times[index - 1], times[index]
        dt = right - left
        if dt <= 0.0:
            val = values[(index - 1) * 3 + 1]
            return quat_normalize(val) if rotation else val
        t = (at - left) / dt
        t2 = t * t
        t3 = t2 * t
        h00 = 2.0 * t3 - 3.0 * t2 + 1.0
        h10 = t3 - 2.0 * t2 + t
        h01 = -2.0 * t3 + 3.0 * t2
        h11 = t3 - t2
        v0 = values[(index - 1) * 3 + 1]
        b0 = values[(index - 1) * 3 + 2]
        a1 = values[index * 3]
        v1 = values[index * 3 + 1]
        out = tuple(
            h00 * p0 + h10 * (dt * m0) + h01 * p1 + h11 * (dt * m1)
            for p0, m0, p1, m1 in zip(v0, b0, v1, a1)
        )
        return quat_normalize(out) if rotation else out
    if at <= times[0]:
        return values[0]
    if at >= times[-1]:
        return values[-1]
    if step:
        # The key at or just before `at`, with float32 times allowed to fall a hair late.
        return values[max(0, bisect_right(times, at + _TIME_EPSILON) - 1)]
    index = min(max(1, bisect_left(times, at)), len(times) - 1)
    left, right = times[index - 1], times[index]
    t = (at - left) / (right - left) if right > left else 0.0
    a, b = values[index - 1], values[index]
    if rotation:
        return quat_slerp(quat_normalize(a), quat_normalize(b), t)
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def _bone_for(node_name: str, by_name: Dict[str, object]):
    if node_name in by_name:
        return by_name[node_name]
    trimmed = re.sub(r"\.\d{3}$", "", node_name)
    return by_name.get(trimmed) or by_name.get(trimmed.replace("_", " "))


def import_animation(path, skeleton, template: MotionClip, *, animation: int = 0,
                     should_stop=None) -> ImportReport:
    """Read one animation from `path` as a clip shaped like `template`."""

    def check() -> None:
        if should_stop is not None and should_stop():
            raise GltfImportError("The import was cancelled")

    if template.flags & FLAG_PACKED:
        raise GltfImportError("Use a full animation as the template, not a distance (LOD) copy")
    document, blob = _load(Path(path))
    animations = document.get("animations") or []
    if not animations:
        raise GltfImportError("The file has no animation in it")
    if not 0 <= animation < len(animations):
        raise GltfImportError(f"The file has {len(animations)} animation(s)")
    chosen = animations[animation]
    nodes = document.get("nodes") or []
    by_name = {bone.name: bone for bone in skeleton.bones}

    channels: Dict[int, Dict[str, Tuple[List[float], List[Tuple[float, ...]], bool, bool]]] = {}
    end = 0.0
    for channel in chosen.get("channels", []):
        target = channel.get("target", {})
        node, path_name = target.get("node"), target.get("path")
        if node is None or path_name not in {"translation", "rotation", "scale"}:
            continue
        sampler = chosen["samplers"][channel["sampler"]]
        times = [row[0] for row in _accessor(document, blob, sampler["input"])]
        values = _accessor(document, blob, sampler["output"])
        interpolation = sampler.get("interpolation", "LINEAR")
        is_cubic = interpolation == "CUBICSPLINE"
        expected_len = len(times) * (3 if is_cubic else 1)
        if not times or len(values) != expected_len:
            continue
        channels.setdefault(node, {})[path_name] = (times, values, interpolation == "STEP", is_cubic)
        end = max(end, times[-1])

    matched: List[str] = []
    unmatched: List[str] = []
    bones_animated = {}
    moved_before = {track.name_hash for track in template.tracks if track.animated}
    for node, data in channels.items():
        name = nodes[node].get("name", f"node {node}") if node < len(nodes) else f"node {node}"
        bone = _bone_for(name, by_name)
        if bone is None:
            unmatched.append(name)
            continue
        if bone.name_hash not in moved_before and _rests_throughout(bone, data):
            # Blender writes a track for every bone of an armature, moving or not. One that only
            # holds the bind pose would pin a bone the game moves by other means.
            continue
        matched.append(bone.name)
        bones_animated[bone.name_hash] = (bone, data)
    if not bones_animated:
        raise GltfImportError(
            "No animated node in the file matches a bone of this character. Export from the "
            "file Placement & Animations wrote, and keep the bone names."
        )

    last = max(1, int(round(end * FPS)))
    template_tracks = {t.name_hash: t for t in template.tracks}
    tracks: List[BoneTrack] = []
    for track in template.tracks:
        check()
        if track.name_hash in bones_animated:
            bone, data = bones_animated.pop(track.name_hash)
            tracks.append(_track(bone, data, last, track))
        else:
            tracks.append(_stretch(track, last, template))
    skeletal = [t for t in tracks if not t.root_motion]
    root = [t for t in tracks if t.root_motion]
    for name_hash, (bone, data) in sorted(bones_animated.items(), key=lambda kv: kv[1][0].index):
        skeletal.append(_track(bone, data, last, BoneTrack(name_hash)))
    del template_tracks

    clip = replace(
        template,
        duration=last / FPS,
        tracks=tuple(skeletal + root),
        skeletal_bone_count=len(skeletal),
        root_bone_count=len(root),
        key_bytes=0,
        passthrough=replace(template.passthrough, trailing=b""),
    )
    return ImportReport(clip, tuple(sorted(matched)), tuple(sorted(unmatched)), last / FPS,
                        str(chosen.get("name", "")))


def _rests_throughout(bone, data) -> bool:
    """True when every key of a bone is its bind pose, give or take the file's rounding."""

    bind = bind_transform(bone)
    for path_name, (times, values, _step, is_cubic) in data.items():
        keys = values[1::3] if is_cubic else values
        rest = getattr(bind, path_name)
        for key in keys:
            if path_name == "rotation":
                if abs(sum(a * b for a, b in zip(quat_normalize(key), rest))) < 1.0 - 1e-6:
                    return False
            elif any(abs(a - b) > 1e-4 for a, b in zip(key, rest)):
                return False
    return True


def _track(bone, data, last: int, template: BoneTrack) -> BoneTrack:
    bind = bind_transform(bone)
    series: List[Transform] = []
    for frame in range(last + 1):
        at = frame / FPS
        parts = {}
        for name, default in (("translation", bind.translation), ("rotation", bind.rotation),
                              ("scale", bind.scale)):
            if name in data:
                times, values, step, is_cubic = data[name]
                parts[name] = _sample(times, values, at, name == "rotation", step, is_cubic)
            else:
                parts[name] = default
        local = Transform(translation=tuple(parts["translation"])[:3],  # type: ignore[arg-type]
                          rotation=quat_normalize(tuple(parts["rotation"])[:4]),  # type: ignore[arg-type]
                          scale=tuple(parts["scale"])[:3])  # type: ignore[arg-type]
        series.append(decompose(bind, local))
    return _rebuild(template, series)


def _stretch(track: BoneTrack, last: int, template: MotionClip) -> BoneTrack:
    """A bone the file left alone keeps its template keys, cut to the new length."""

    if not track.animated or last >= template.last_frame:
        return track
    from .pose import sample_delta_channel

    keep = {}
    for channel in ("scale", "rotation", "translation"):
        keys = getattr(track, channel)
        kept = tuple(k for k in keys if k[0] <= last) or keys[:1]
        if keys and kept[-1][0] < last and keys[-1][0] > last:
            # End on where the motion is at the new last frame, not on an earlier key.
            value = getattr(sample_delta_channel(track, channel, float(last)), channel)
            kept += ((last, tuple(float(v) for v in value)),)
        keep[channel] = kept
    return replace(track, **keep)


@dataclass(frozen=True)
class MocapInspectResult:
    source_format: str
    preset: str
    source_joints: Tuple[str, ...]
    mapping: Dict[str, str]
    unmatched: Tuple[str, ...]
    coverage: float
    duration_s: float
    frame_count: int
    takes: Tuple[str, ...] = ()
    native_backend: str = ""


def inspect_mocap_file(path, skeleton, *, animation: int = 0) -> MocapInspectResult:
    """Inspect a `.bvh`, `.glb`, `.gltf`, `.fbx`, `.fapspack`, or `.motion` clip."""

    from cdmw.modding.mesh_native_fbx_motion import inspect_native_fbx_motion, native_fbx_motion_available
    from .bvh import parse_bvh
    from .motion_pack import inspect_motion_pack
    from .retarget import detect_rig_mapping

    src = Path(path)
    ext = src.suffix.lower()
    if src.is_dir() or ext in {".fapspack", ".motion"}:
        pack = inspect_motion_pack(src, take_index=animation)
        res = detect_rig_mapping(pack.slot_names, skeleton)
        return MocapInspectResult(
            source_format=pack.format,
            preset="motion_pack",
            source_joints=pack.slot_names,
            mapping=dict(res.mapping),
            unmatched=res.unmatched_sources,
            coverage=res.coverage,
            duration_s=pack.duration_s,
            frame_count=pack.frame_count,
            takes=pack.takes,
            native_backend="motion_pack",
        )
    if ext == ".bvh":
        motion = parse_bvh(src)
        names = [j.name for j in motion.joints]
        res = detect_rig_mapping(names, skeleton)
        return MocapInspectResult(
            source_format="bvh",
            preset=res.preset,
            source_joints=tuple(names),
            mapping=dict(res.mapping),
            unmatched=res.unmatched_sources,
            coverage=res.coverage,
            duration_s=motion.duration,
            frame_count=motion.frame_count,
        )
    if ext == ".fbx":
        if not native_fbx_motion_available():
            raise GltfImportError(
                "Native FBX helper is unavailable or disabled; FBX files require Blender fallback on import."
            )
        fbx = inspect_native_fbx_motion(src)
        takes = fbx.takes
        take = takes[min(max(0, animation), len(takes) - 1)] if takes else None
        anim_ids = set(take.animated_node_ids) if take is not None else set()
        joint_priorities: Dict[str, int] = {}
        relevant: List[str] = []
        for idx, node in enumerate(fbx.nodes):
            prio = 3 if node.is_skinned else (2 if node.is_bone else (1 if idx in anim_ids else 0))
            if prio > joint_priorities.get(node.name, -1):
                joint_priorities[node.name] = prio
            if node.is_skinned or node.is_bone or idx in anim_ids:
                relevant.append(node.name)
        names = relevant if relevant else [n.name for n in fbx.nodes]
        res = detect_rig_mapping(names, skeleton, joint_priorities=joint_priorities)
        dur = take.duration if take is not None else 0.0
        return MocapInspectResult(
            source_format="fbx",
            preset=res.preset,
            source_joints=tuple(names),
            mapping=dict(res.mapping),
            unmatched=res.unmatched_sources,
            coverage=res.coverage,
            duration_s=dur,
            frame_count=max(1, int(round(dur * FPS)) + 1),
            takes=tuple(t.name for t in takes),
            native_backend=fbx.backend or "cdmw_mesh_core_ufbx",
        )
    if ext in {".glb", ".gltf"}:
        document, blob = _load(src)
        animations = document.get("animations") or []
        if not animations:
            raise GltfImportError("The file has no animation in it")
        chosen = animations[min(max(0, animation), len(animations) - 1)]
        nodes = document.get("nodes") or []
        indices = sorted({
            ch.get("target", {}).get("node")
            for ch in chosen.get("channels", [])
            if ch.get("target", {}).get("node") is not None
        })
        names = [
            str(nodes[i].get("name", f"node {i}")) if i < len(nodes) else f"node {i}"
            for i in indices
        ]
        end = 0.0
        for ch in chosen.get("channels", []):
            sampler = chosen["samplers"][ch["sampler"]]
            times = [row[0] for row in _accessor(document, blob, sampler["input"])]
            if times:
                end = max(end, times[-1])
        res = detect_rig_mapping(names, skeleton)
        take_names = tuple(
            str(anim.get("name") or f"Take {idx + 1}")
            for idx, anim in enumerate(animations)
        )
        return MocapInspectResult(
            source_format=ext.lstrip("."),
            preset=res.preset,
            source_joints=tuple(names),
            mapping=dict(res.mapping),
            unmatched=res.unmatched_sources,
            coverage=res.coverage,
            duration_s=end,
            frame_count=max(1, int(round(end * FPS)) + 1),
            takes=take_names,
        )
    raise GltfImportError(f"Unsupported mocap format for direct inspection: {src.suffix}")


def import_mocap_file(
    path,
    skeleton,
    template: MotionClip | None = None,
    *,
    animation: int = 0,
    custom_mapping=None,
    cleanup=None,
    base_clip: MotionClip | None = None,
    blender_exe: str = "",
    should_stop=None,
):
    """Import `.bvh`, `.glb`, `.gltf`, or `.fbx` onto `skeleton` and optionally apply mocap cleanup."""

    import tempfile
    from cdmw.modding.mesh_native_fbx_motion import native_fbx_motion_available
    from .bvh import parse_bvh
    from .mocap_cleanup import apply_mocap_cleanup
    from .retarget import RetargetReport, retarget_bvh_to_clip, retarget_fbx_to_clip, retarget_gltf_to_clip

    fit_options = None
    if cleanup is not None and (getattr(cleanup, "fit_contacts", False) or getattr(cleanup, "body_clearance", False)):
        from .fit import FitOptions

        fit_options = FitOptions(
            floor=True,
            contacts=bool(getattr(cleanup, "fit_contacts", False)),
            clearance=bool(getattr(cleanup, "body_clearance", False)),
        )

    src = Path(path)
    ext = src.suffix.lower()
    raw_report: RetargetReport
    if ext == ".bvh":
        motion = parse_bvh(src)
        raw_report = retarget_bvh_to_clip(
            motion,
            skeleton,
            template,
            custom_mapping=custom_mapping,
            fit_options=fit_options,
            should_stop=should_stop,
        )
    elif ext in {".glb", ".gltf"}:
        raw_report = retarget_gltf_to_clip(
            src,
            skeleton,
            template,
            animation=animation,
            custom_mapping=custom_mapping,
            fit_options=fit_options,
            should_stop=should_stop,
        )
    elif src.is_dir() or ext in {".fapspack", ".motion"}:
        from .motion_pack import import_motion_pack

        raw_report = import_motion_pack(
            src,
            skeleton,
            take_index=animation,
            template=template,
            fit_options=fit_options,
            should_stop=should_stop,
        )
    elif ext == ".fbx":
        if native_fbx_motion_available():
            raw_report = retarget_fbx_to_clip(
                src,
                skeleton,
                template,
                animation=animation,
                custom_mapping=custom_mapping,
                fit_options=fit_options,
                should_stop=should_stop,
            )
        else:
            import threading
            from cdmw.services.fbx_blender_conversion import convert_fbx_to_glb

            blender = str(blender_exe or "").strip()
            if not blender:
                from cdmw.ui.new_item.blender_setting import blender_for_fbx

                blender = blender_for_fbx()
            bound = getattr(should_stop, "__self__", None)
            if isinstance(bound, threading.Event):
                stop_ev = bound
                watcher_done = None
            else:
                stop_ev = threading.Event()
                watcher_done = threading.Event()
                if should_stop is not None:
                    def _watch_cancel() -> None:
                        while not watcher_done.wait(0.05):
                            if should_stop():
                                stop_ev.set()
                                return

                    threading.Thread(target=_watch_cancel, daemon=True).start()
            try:
                with tempfile.TemporaryDirectory(prefix="cdmw_mocap_fbx_") as tmp_dir:
                    converted = convert_fbx_to_glb(src, blender, output_dir=Path(tmp_dir), stop_event=stop_ev)
                    raw_report = retarget_gltf_to_clip(
                        converted.glb,
                        skeleton,
                        template,
                        animation=animation,
                        custom_mapping=custom_mapping,
                        fit_options=fit_options,
                        should_stop=should_stop,
                    )
            finally:
                if watcher_done is not None:
                    watcher_done.set()
    else:
        raise GltfImportError(f"Unsupported mocap file extension: {src.suffix}")

    final_clip = raw_report.clip
    if cleanup is not None:
        final_clip = apply_mocap_cleanup(
            raw_report.clip,
            skeleton,
            cleanup,
            base_clip=base_clip or template,
            should_stop=should_stop,
            _skip_body_fit=fit_options is not None,
        )
    return RetargetReport(
        clip=final_clip,
        preset=raw_report.preset,
        matched=raw_report.matched,
        unmatched=raw_report.unmatched,
        seconds=final_clip.duration,
        animation=raw_report.animation,
    ), raw_report.clip


__all__ = [
    "GltfImportError",
    "ImportReport",
    "MocapInspectResult",
    "import_animation",
    "import_mocap_file",
    "inspect_mocap_file",
]
