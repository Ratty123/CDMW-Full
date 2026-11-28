"""Bake shipped `SplineObject3D` (`.spline` / `.xml`) and `.spline2d` tracks to 128 samples."""

from __future__ import annotations

from dataclasses import dataclass
import math
import xml.etree.ElementTree as ET

SPLINE_SAMPLE_COUNT = 128


@dataclass(frozen=True, slots=True)
class _ControlPoint3D:
    key: float | None
    position: tuple[float, float, float]
    in_tangent: tuple[float, float, float]
    out_tangent: tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class BakedSplineTrack:
    """128 uniformly parameterized `[x, y, z]` samples matching native lookup tables."""

    name: str
    samples: tuple[tuple[float, float, float], ...]
    path: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "path": self.path,
            "samples": [[round(p[0], 5), round(p[1], 5), round(p[2], 5)] for p in self.samples],
        }


def _parse_float3(text: str | None) -> tuple[float, float, float]:
    if not text:
        return (0.0, 0.0, 0.0)
    parts = [p for p in text.replace(",", " ").split() if p]
    if len(parts) < 3:
        return (0.0, 0.0, 0.0)
    values = tuple(float(parts[i]) for i in range(3))
    if not all(math.isfinite(v) for v in values):
        return (0.0, 0.0, 0.0)
    return values  # type: ignore[return-value]


def _cubic_bezier(
    p0: tuple[float, float, float],
    c0: tuple[float, float, float],
    c1: tuple[float, float, float],
    p1: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    u = 1.0 - t
    b0 = u * u * u
    b1 = 3.0 * u * u * t
    b2 = 3.0 * u * t * t
    b3 = t * t * t
    return (
        b0 * p0[0] + b1 * c0[0] + b2 * c1[0] + b3 * p1[0],
        b0 * p0[1] + b1 * c0[1] + b2 * c1[1] + b3 * p1[1],
        b0 * p0[2] + b1 * c0[2] + b2 * c1[2] + b3 * p1[2],
    )


def _bake_points(points: list[_ControlPoint3D]) -> tuple[tuple[float, float, float], ...]:
    if not points:
        return tuple((0.0, 0.0, 0.0) for _ in range(SPLINE_SAMPLE_COUNT))
    if len(points) == 1:
        only = points[0].position
        return tuple(only for _ in range(SPLINE_SAMPLE_COUNT))

    # Normalize custom keys monotonically into [0, 1]; default omitted first key to 0.0 when others exist.
    raw_keys: list[float | None] = [p.key if (p.key is not None and math.isfinite(p.key)) else None for p in points]
    if any(k is not None for k in raw_keys):
        if raw_keys[0] is None:
            raw_keys[0] = 0.0
        for idx in range(1, len(raw_keys)):
            if raw_keys[idx] is None:
                raw_keys[idx] = float(idx) / float(len(raw_keys) - 1)
        concrete = [float(k) for k in raw_keys]  # type: ignore[arg-type]
        if concrete[-1] > concrete[0]:
            k0 = concrete[0]
            span = concrete[-1] - k0
            keys = [(k - k0) / span for k in concrete]
        else:
            denom = float(len(points) - 1)
            keys = [index / denom for index in range(len(points))]
    else:
        denom = float(len(points) - 1)
        keys = [index / denom for index in range(len(points))]

    samples: list[tuple[float, float, float]] = []
    seg = 0
    for idx in range(SPLINE_SAMPLE_COUNT):
        u = idx / float(SPLINE_SAMPLE_COUNT - 1)
        while seg + 1 < len(points) - 1 and u > keys[seg + 1]:
            seg += 1
        k0 = keys[seg]
        k1 = keys[seg + 1]
        local_t = 0.0 if k1 <= k0 else min(max((u - k0) / (k1 - k0), 0.0), 1.0)
        a = points[seg]
        b = points[seg + 1]
        c0 = (
            a.position[0] + a.out_tangent[0],
            a.position[1] + a.out_tangent[1],
            a.position[2] + a.out_tangent[2],
        )
        c1 = (
            b.position[0] + b.in_tangent[0],
            b.position[1] + b.in_tangent[1],
            b.position[2] + b.in_tangent[2],
        )
        samples.append(_cubic_bezier(a.position, c0, c1, b.position, local_t))
    return tuple(samples)


def bake_spline_xml(raw: bytes | str, *, path: str = "", target_name: str = "") -> BakedSplineTrack | None:
    """Parse `<SplineDataGroup>` (`SplineObject3D`) or `<SplinePresetData>` and bake 128 samples."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    text = text.lstrip("\ufeff \t\r\n")
    if not text.startswith("<"):
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None

    # 1. Shipped 3D SplineObject3D format (`miscellaneous/splinedata/*.spline`).
    candidates = root.findall(".//SplineObject3D")
    chosen = None
    target_norm = target_name.strip().lower().replace("\\", "/")
    for obj in candidates:
        name = (obj.findtext("_splineName") or "").strip()
        if not target_norm or name.lower() == target_norm or target_norm in name.lower():
            chosen = obj
            break
    if chosen is not None:
        name = (chosen.findtext("_splineName") or path).strip()
        points: list[_ControlPoint3D] = []
        for sp in chosen.findall(".//SplinePoint3D"):
            key_text = sp.findtext("_customkey")
            key = float(key_text) if key_text is not None else None
            points.append(
                _ControlPoint3D(
                    key=key,
                    position=_parse_float3(sp.findtext("_position")),
                    in_tangent=_parse_float3(sp.findtext("_innerTangent")),
                    out_tangent=_parse_float3(sp.findtext("_outterTangent")),
                )
            )
        return BakedSplineTrack(name=name, samples=_bake_points(points), path=path)

    # 2. Blender/exporter <SplineObjects><SplineObject><Spline>... (.pas / XML).
    spline_el = root.find(".//Spline")
    if spline_el is not None:
        points = []
        for kp in spline_el.findall(".//Keyframe"):
            pos = _parse_float3(kp.attrib.get("Handle_Point"))
            hin = _parse_float3(kp.attrib.get("Handle_In"))
            hout = _parse_float3(kp.attrib.get("Handle_Out"))
            points.append(
                _ControlPoint3D(
                    key=None,
                    position=pos,
                    in_tangent=(hin[0] - pos[0], hin[1] - pos[1], hin[2] - pos[2]),
                    out_tangent=(hout[0] - pos[0], hout[1] - pos[1], hout[2] - pos[2]),
                )
            )
        obj_name = spline_el.attrib.get("Name") or path
        if points:
            return BakedSplineTrack(name=obj_name, samples=_bake_points(points), path=path)

    # 3. 2D preset <SplinePresetData> (.spline2d) mapped into XYZ channels where present.
    inst = root.find(".//SplineDataInstance")
    if inst is not None:
        name = inst.attrib.get("_presetName") or path
        channels = inst.findall(".//SplineData")
        series: list[list[float]] = []
        for ch in channels[:3]:
            pts_2d: list[tuple[float, float]] = []
            for pt in ch.findall(".//SplinePoint"):
                raw_pos = pt.attrib.get("_position")
                if raw_pos is None:
                    pts_2d.append((0.0, 0.0))
                else:
                    nums = [float(v) for v in raw_pos.replace(",", " ").split()[:2]]
                    pts_2d.append((nums[0], nums[1] if len(nums) > 1 else 0.0))
            if not pts_2d:
                series.append([0.0] * SPLINE_SAMPLE_COUNT)
                continue
            pts_2d.sort(key=lambda pair: pair[0])
            xs: list[float] = []
            seg = 0
            for idx in range(SPLINE_SAMPLE_COUNT):
                u = idx / float(SPLINE_SAMPLE_COUNT - 1)
                while seg + 1 < len(pts_2d) - 1 and u > pts_2d[seg + 1][0]:
                    seg += 1
                if len(pts_2d) == 1:
                    xs.append(pts_2d[0][1])
                else:
                    x0, y0 = pts_2d[seg]
                    x1, y1 = pts_2d[seg + 1]
                    t = 0.0 if x1 <= x0 else min(max((u - x0) / (x1 - x0), 0.0), 1.0)
                    xs.append(y0 + (y1 - y0) * t)
            series.append(xs)
        while len(series) < 3:
            series.append([0.0] * SPLINE_SAMPLE_COUNT)
        samples = tuple((series[0][i], series[1][i], series[2][i]) for i in range(SPLINE_SAMPLE_COUNT))
        return BakedSplineTrack(name=name, samples=samples, path=path)

    return None
