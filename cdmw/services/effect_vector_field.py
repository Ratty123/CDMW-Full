"""Decode shipped 3D RGBA8/float DDS vector fields (`effect/vectorfield/*.dds`)."""

from __future__ import annotations

from dataclasses import dataclass
import math
import struct

_DDS_MAGIC = b"DDS "
_HEADER_SIZE = 124
_PF_SIZE = 32
_DX10_SIZE = 20

# DXGI formats observed / supported in 3D vector fields.
_DXGI_R32G32B32A32_FLOAT = 2
_DXGI_R16G16B16A16_FLOAT = 10
_DXGI_R8G8B8A8_UNORM = 28
_DXGI_B8G8R8A8_UNORM = 87
_DXGI_B8G8R8X8_UNORM = 88

_D3D10_RESOURCE_DIMENSION_TEXTURE3D = 4
_MAX_AXIS_EXTENT = 64
_MAX_PAYLOAD_BYTES = 2 * 1024 * 1024


class VectorFieldDecodeError(ValueError):
    """Raised when a vector-field DDS payload cannot be decoded safely."""


@dataclass(frozen=True, slots=True)
class DecodedVectorField:
    """Decoded 3D velocity grid stored in row-major `[z][y][x]` order."""

    dimensions: tuple[int, int, int]
    vectors: tuple[float, ...]
    path: str = ""

    def to_dict(self) -> dict[str, object]:
        nx, ny, nz = self.dimensions
        return {
            "path": self.path,
            "dimensions": [nx, ny, nz],
            "vectors": list(self.vectors),
        }


def _decode_signed_unorm8(raw: int) -> float:
    return round((raw / 255.0) * 2.0 - 1.0, 5)


def decode_vector_field_dds(raw: bytes, *, path: str = "") -> DecodedVectorField:
    """Decode an uncompressed 3D DDS volume texture into normalized `[-1, 1]` XYZ velocities."""
    if len(raw) < 4 + _HEADER_SIZE:
        raise VectorFieldDecodeError("vector-field DDS is shorter than the 128-byte header")
    if raw[:4] != _DDS_MAGIC:
        raise VectorFieldDecodeError("vector-field DDS is missing the DDS magic bytes")
    size, flags, height, width, _pitch, depth, _mip_count = struct.unpack_from("<7I", raw, 4)
    if size != _HEADER_SIZE:
        raise VectorFieldDecodeError(f"unexpected DDS header size {size}")
    depth = max(depth, 1)
    if (
        width <= 0
        or height <= 0
        or depth <= 0
        or width > _MAX_AXIS_EXTENT
        or height > _MAX_AXIS_EXTENT
        or depth > _MAX_AXIS_EXTENT
    ):
        raise VectorFieldDecodeError(f"invalid 3D vector-field dimensions {(width, height, depth)}")

    pf_size, pf_flags, fourcc, bpp, r_mask, g_mask, b_mask, _a_mask = struct.unpack_from(
        "<2I4s5I", raw, 4 + 72
    )
    if pf_size != _PF_SIZE:
        raise VectorFieldDecodeError(f"unexpected DDS pixel-format size {pf_size}")

    offset = 4 + _HEADER_SIZE
    fmt = "rgba8"
    if fourcc == b"DX10":
        if len(raw) < offset + _DX10_SIZE:
            raise VectorFieldDecodeError("truncated DX10 DDS header")
        dxgi_format, resource_dim, _misc, array_size, _misc2 = struct.unpack_from("<5I", raw, offset)
        offset += _DX10_SIZE
        if resource_dim != _D3D10_RESOURCE_DIMENSION_TEXTURE3D and depth <= 1:
            raise VectorFieldDecodeError(f"expected 3D DDS volume, got resourceDimension={resource_dim}")
        if array_size > 1:
            raise VectorFieldDecodeError(f"unsupported 3D DDS arraySize={array_size}")
        if dxgi_format == _DXGI_R8G8B8A8_UNORM:
            fmt = "rgba8"
        elif dxgi_format in (_DXGI_B8G8R8A8_UNORM, _DXGI_B8G8R8X8_UNORM):
            fmt = "bgra8"
        elif dxgi_format == _DXGI_R16G16B16A16_FLOAT:
            fmt = "rgba16f"
        elif dxgi_format == _DXGI_R32G32B32A32_FLOAT:
            fmt = "rgba32f"
        else:
            raise VectorFieldDecodeError(f"unsupported 3D vector-field DXGI format {dxgi_format}")
    else:
        # Legacy uncompressed 32-bpp RGBA/BGRA 3D DDS.
        if (pf_flags & 0x4) != 0:
            raise VectorFieldDecodeError(f"unsupported FourCC 3D vector-field format {fourcc!r}")
        if bpp != 32:
            raise VectorFieldDecodeError(f"unsupported legacy vector-field bit depth {bpp}")
        fmt = "bgra8" if b_mask == 0x000000FF and r_mask == 0x00FF0000 else "rgba8"
        if g_mask == 0 and r_mask == 0 and b_mask == 0:
            fmt = "rgba8"

    voxel_count = width * height * depth
    stride = {"rgba8": 4, "bgra8": 4, "rgba16f": 8, "rgba32f": 16}[fmt]
    payload_bytes = voxel_count * stride
    if payload_bytes > _MAX_PAYLOAD_BYTES:
        raise VectorFieldDecodeError("vector-field payload exceeds decode safety budget")
    if len(raw) < offset + payload_bytes:
        raise VectorFieldDecodeError("truncated 3D vector-field pixel payload")

    vectors: list[float] = []
    vectors_extend = vectors.extend
    view = memoryview(raw)[offset : offset + payload_bytes]
    if fmt == "rgba8":
        for idx in range(0, payload_bytes, 4):
            vectors_extend((
                _decode_signed_unorm8(view[idx]),
                _decode_signed_unorm8(view[idx + 1]),
                _decode_signed_unorm8(view[idx + 2]),
            ))
    elif fmt == "bgra8":
        for idx in range(0, payload_bytes, 4):
            vectors_extend((
                _decode_signed_unorm8(view[idx + 2]),
                _decode_signed_unorm8(view[idx + 1]),
                _decode_signed_unorm8(view[idx]),
            ))
    elif fmt == "rgba16f":
        for idx in range(0, payload_bytes, 8):
            vx, vy, vz, _vw = struct.unpack_from("<4e", view, idx)
            if not (math.isfinite(vx) and math.isfinite(vy) and math.isfinite(vz)):
                raise VectorFieldDecodeError("non-finite f16 vector-field sample")
            vectors_extend((round(vx, 5), round(vy, 5), round(vz, 5)))
    else:
        for idx in range(0, payload_bytes, 16):
            vx, vy, vz, _vw = struct.unpack_from("<4f", view, idx)
            if not (math.isfinite(vx) and math.isfinite(vy) and math.isfinite(vz)):
                raise VectorFieldDecodeError("non-finite f32 vector-field sample")
            vectors_extend((round(vx, 5), round(vy, 5), round(vz, 5)))

    return DecodedVectorField(dimensions=(width, height, depth), vectors=tuple(vectors), path=path)


def trilinear_sample(field: DecodedVectorField, uvw: tuple[float, float, float]) -> tuple[float, float, float]:
    """Trilinearly sample normalized `[0, 1]^3` coordinates against a decoded 3D vector field."""
    nx, ny, nz = field.dimensions
    u = min(max(uvw[0], 0.0), 1.0) * max(nx - 1, 0)
    v = min(max(uvw[1], 0.0), 1.0) * max(ny - 1, 0)
    w = min(max(uvw[2], 0.0), 1.0) * max(nz - 1, 0)
    x0 = min(int(math.floor(u)), nx - 1)
    y0 = min(int(math.floor(v)), ny - 1)
    z0 = min(int(math.floor(w)), nz - 1)
    x1 = min(x0 + 1, nx - 1)
    y1 = min(y0 + 1, ny - 1)
    z1 = min(z0 + 1, nz - 1)
    fx = u - x0
    fy = v - y0
    fz = w - z0

    def at(ix: int, iy: int, iz: int) -> tuple[float, float, float]:
        base = ((iz * ny + iy) * nx + ix) * 3
        return field.vectors[base], field.vectors[base + 1], field.vectors[base + 2]

    def lerp3(a: tuple[float, float, float], b: tuple[float, float, float], t: float) -> tuple[float, float, float]:
        return (
            a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t,
        )

    c00 = lerp3(at(x0, y0, z0), at(x1, y0, z0), fx)
    c10 = lerp3(at(x0, y1, z0), at(x1, y1, z0), fx)
    c01 = lerp3(at(x0, y0, z1), at(x1, y0, z1), fx)
    c11 = lerp3(at(x0, y1, z1), at(x1, y1, z1), fx)
    c0 = lerp3(c00, c10, fy)
    c1 = lerp3(c01, c11, fy)
    return lerp3(c0, c1, fz)
