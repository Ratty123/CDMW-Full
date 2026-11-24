"""Read the numeric values a prefab stores, and render them for people.

The decoder recovers each inline member's raw bytes; this turns them into
something a modder can act on. The interesting one is ``Transform``: 40 bytes
holding ten floats, laid out as

    floats[0:3]  scale
    floats[3:7]  rotation, as a quaternion (x, y, z, w)
    floats[7:10] position

``TiledTransform`` is the same 40 bytes plus a trailing tile index.

``Color`` is four bytes stored **B, G, R, A** (a little-endian ``ARGB`` u32),
while the reflection system's XML form writes the same value as
``#RRGGBBAA``. Measured on the shipped environment presets (2026-11-24):
eight ``MaterialParameterColor._value`` members of
``preset_boss_rematch_01.prefab`` read against the same parameters in
``miscellaneous/postprocess/default.xml`` agree under exactly that order, on
values whose channels all differ (``1924ffff`` is ``#ff2419ff``, ``2a2a6f7f``
is ``#6f2a2a7f``). Both conversions live here and nowhere else.

That layout was measured, not assumed: the slice at ``floats[3:7]`` is
unit-length in 74,190 of 74,225 transforms sampled from the shipped archives,
scale slots sit at exactly 1.0 about half the time, and a prefab's
``_worldTransform`` and ``_tiledTransform`` agree value for value.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

_TRANSFORM_TYPES = frozenset({"Transform", "TiledTransform"})
# ``int`` is how the reflection data names a plain 32-bit integer (``_type`` and
# similar), and ``ItemKey`` is an item's 32-bit key: both are only offered where
# the stored width agrees.
_SIGNED = {"int8": "b", "int16": "h", "int32": "i", "int64": "q", "int": "i"}
_UNSIGNED = {"uint8": "B", "uint16": "H", "uint32": "I", "uint64": "Q", "ItemKey": "I"}
#: Float vectors and how many components each holds.
_VECTORS = {"float2": 2, "float3": 3, "float4": 4}
#: Byte width of an element a fixed-size array can be split into. A
#: ``Transform[]`` is laid out as whole 40-byte transforms end to end.
_ELEMENT_SIZES = {"Transform": 40, "float": 4, "float2": 8, "float3": 12, "float4": 16}


@dataclass(frozen=True, slots=True)
class Placement:
    """A decoded transform."""

    scale: tuple[float, float, float]
    rotation: tuple[float, float, float, float]
    position: tuple[float, float, float]
    tile: int | None = None

    @property
    def is_identity_rotation(self) -> bool:
        return abs(self.rotation[3] - 1.0) < 1e-6 and all(abs(v) < 1e-6 for v in self.rotation[:3])

    @property
    def is_uniform_scale(self) -> bool:
        return abs(self.scale[0] - self.scale[1]) < 1e-6 and abs(self.scale[1] - self.scale[2]) < 1e-6


def read_placement(raw: bytes) -> Placement | None:
    """Decode a 40- or 44-byte transform, or ``None`` if it is neither."""
    data = bytes(raw or b"")
    if len(data) not in (40, 44):
        return None
    values = struct.unpack_from("<10f", data, 0)
    if any(math.isnan(v) or math.isinf(v) for v in values):
        return None
    tile = struct.unpack_from("<i", data, 40)[0] if len(data) == 44 else None
    return Placement(
        scale=(values[0], values[1], values[2]),
        rotation=(values[3], values[4], values[5], values[6]),
        position=(values[7], values[8], values[9]),
        tile=tile,
    )


def write_placement(placement: Placement) -> bytes:
    """Encode a placement back to its 40- or 44-byte form.

    The inverse of :func:`read_placement`. Fixed size, so a caller can splice
    the result over the original without moving anything around it.
    """
    raw = struct.pack(
        "<10f",
        *placement.scale,
        *placement.rotation,
        *placement.position,
    )
    if placement.tile is None:
        return raw
    return raw + struct.pack("<i", placement.tile)


def degrees_to_rotation(yaw: float, pitch: float, roll: float) -> tuple[float, float, float, float]:
    """Yaw/pitch/roll degrees back to a quaternion (x, y, z, w).

    The inverse of :func:`rotation_degrees` for the same convention. Euler
    angles are ambiguous, so this is for turning user input into a quaternion,
    not for round-tripping one.
    """
    # rotation_degrees extracts pitch about X, yaw about Y and roll about Z;
    # its inverse composes them in the order yaw, then pitch, then roll.
    def axis(index: int, degrees: float) -> tuple[float, float, float, float]:
        half = math.radians(degrees) / 2.0
        parts = [0.0, 0.0, 0.0, math.cos(half)]
        parts[index] = math.sin(half)
        return (parts[0], parts[1], parts[2], parts[3])

    def multiply(
        left: tuple[float, float, float, float], right: tuple[float, float, float, float]
    ) -> tuple[float, float, float, float]:
        ax, ay, az, aw = left
        bx, by, bz, bw = right
        return (
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz,
        )

    return multiply(multiply(axis(1, yaw), axis(0, pitch)), axis(2, roll))


def rotation_degrees(
    rotation: tuple[float, float, float, float], *, digits: int = 2
) -> tuple[float, float, float]:
    """Quaternion (x, y, z, w) as yaw/pitch/roll degrees, for reading.

    Euler angles are ambiguous and degenerate at the poles, so a value that
    came from here must never be converted back and written unless the user
    actually edited it -- see :data:`POLE_PITCH_DEGREES`.

    ``digits`` defaults to 2 because that is a readable rendering. An editor
    seeding input boxes wants more, or it quantises a rotation nobody touched.
    """
    x, y, z, w = rotation
    sin_pitch = max(-1.0, min(1.0, 2.0 * (w * x - y * z)))
    pitch = math.asin(sin_pitch)
    yaw = math.atan2(2.0 * (w * y + z * x), 1.0 - 2.0 * (x * x + y * y))
    roll = math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (x * x + z * z))
    return tuple(round(math.degrees(v), digits) for v in (yaw, pitch, roll))  # type: ignore[return-value]


# Beyond this pitch, yaw and roll rotate about nearly the same axis and cannot
# be recovered separately: an edit entered in degrees will not come back as the
# angles that were typed. Weapon child sockets sit at exactly pitch 90.
POLE_PITCH_DEGREES = 89.5


def is_near_pole(rotation: tuple[float, float, float, float]) -> bool:
    """Is this orientation one where yaw and roll are not separable?"""
    return abs(rotation_degrees(rotation, digits=6)[1]) > POLE_PITCH_DEGREES


#: What a transform member's numbers are measured against. Established from
#: the shipped archives: ``_worldTransform`` and ``_tiledTransform`` occur only
#: on world objects, 5,228 of each, with a median absolute position component
#: of 61 units and 81.6% above 10 -- world coordinates, not local offsets.
#: ``_offsetTransform`` is rare (26) and named for what it is. Character
#: prefabs carry no transforms at all.
_PLACEMENT_SPACES = {
    "_worldTransform": "world",
    "_tiledTransform": "world",
    "_offsetTransform": "offset",
}


def placement_space(member_name: str) -> str:
    """``"world"``, ``"offset"`` or ``"unknown"`` for a transform member.

    Telling a modder the wrong basis makes every nudge wrong, so an
    unrecognised member says so rather than assuming world.
    """
    return _PLACEMENT_SPACES.get(str(member_name or ""), "unknown")


#: Which inline values a modder can be offered an editor for. Transforms have
#: their own editor; anything whose declared type and byte width do not agree
#: is left read-only rather than guessed at.
def editable_kind(type_name: str, raw: bytes, *, colors: bool = False) -> str:
    """``"bool"``, ``"float"``, ``"int"``, ``"float2"``, ``"float3"``, ``"float4"`` or ``""``.

    Empty means "do not offer an editor". Writing a value whose type we have
    not confirmed is how a tool turns a readable file into a broken one.

    With ``colors``, a 4-byte ``Color`` is ``"color"`` (see the module
    docstring for its byte order). Off by default, so an editor that has no
    colour control does not offer one it cannot draw.
    """
    name = str(type_name or "")
    size = len(bytes(raw or b""))
    if name in _TRANSFORM_TYPES:
        return ""
    if name == COLOR_TYPE:
        return "color" if colors and size == 4 else ""
    if name == "bool" and size == 1:
        return "bool"
    if name == "float" and size == 4:
        return "float"
    if name == "double" and size == 8:
        return "float"
    if name in _VECTORS and size == 4 * _VECTORS[name]:
        return name
    code = _UNSIGNED.get(name) or _SIGNED.get(name)
    if code and size == struct.calcsize(f"<{code}"):
        return "int"
    return ""


COLOR_TYPE = "Color"


def color_from_bgra(raw: bytes) -> tuple[int, int, int, int]:
    """A stored ``Color`` as ``(r, g, b, a)``, each 0-255."""
    data = bytes(raw or b"")
    if len(data) != 4:
        raise ValueError(f"a Color is 4 bytes, not {len(data)}")
    blue, green, red, alpha = data
    return red, green, blue, alpha


def color_to_bgra(rgba: object) -> bytes:
    """``(r, g, b, a)`` or ``"#RRGGBBAA"`` as the 4 bytes a prefab stores."""
    red, green, blue, alpha = _rgba(rgba)
    return bytes((blue, green, red, alpha))


def color_from_xml(text: str) -> tuple[int, int, int, int]:
    """The XML form ``#RRGGBBAA`` (``#RRGGBB`` means opaque) as ``(r, g, b, a)``."""
    value = str(text or "").strip()
    digits = value[1:] if value.startswith("#") else ""
    if len(digits) not in (6, 8) or any(c not in "0123456789abcdefABCDEF" for c in digits):
        raise ValueError(f"{value!r} is not a #RRGGBBAA colour")
    if len(digits) == 6:
        digits += "ff"
    return tuple(int(digits[i:i + 2], 16) for i in range(0, 8, 2))  # type: ignore[return-value]


def color_to_xml(rgba: object) -> str:
    """``(r, g, b, a)`` as the XML form, ``#rrggbbaa`` (lower case, as the game writes it)."""
    return "#" + "".join(f"{channel:02x}" for channel in _rgba(rgba))


def _rgba(value: object) -> tuple[int, int, int, int]:
    if isinstance(value, str):
        return color_from_xml(value)
    items = tuple(value)  # type: ignore[arg-type]
    if len(items) != 4:
        raise ValueError("a colour needs exactly 4 channels (red, green, blue, alpha)")
    channels = []
    for item in items:
        if isinstance(item, bool) or not isinstance(item, int) or not 0 <= item <= 255:
            raise ValueError("colour channels are whole numbers from 0 to 255")
        channels.append(int(item))
    return channels[0], channels[1], channels[2], channels[3]


def value_limits(type_name: str) -> tuple[int, int] | None:
    """Inclusive range for an integer member, or ``None`` if not an integer."""
    name = str(type_name or "")
    code = _UNSIGNED.get(name)
    if code:
        return 0, (1 << (8 * struct.calcsize(f"<{code}"))) - 1
    code = _SIGNED.get(name)
    if code:
        bits = 8 * struct.calcsize(f"<{code}")
        return -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    return None


def encode_value(type_name: str, raw: bytes, value: object) -> bytes:
    """Encode ``value`` back into the same byte width the member already uses.

    Raises :class:`ValueError` rather than silently truncating: a value that
    does not fit is a mistake worth stopping, not rounding.
    """
    name = str(type_name or "")
    data = bytes(raw or b"")
    kind = editable_kind(name, data, colors=True)
    if not kind:
        raise ValueError(f"{name or 'value'} is not editable")
    if kind == "color":
        return color_to_bgra(value)
    if kind == "bool":
        return bytes([1 if value else 0])
    if kind == "float":
        return struct.pack("<f" if len(data) == 4 else "<d", float(value))  # type: ignore[arg-type]
    if kind in _VECTORS:
        count = _VECTORS[kind]
        values = tuple(float(item) for item in value)  # type: ignore[union-attr]
        if len(values) != count:
            raise ValueError(f"{kind} needs exactly {count} numbers")
        return struct.pack(f"<{count}f", *values)
    limits = value_limits(name)
    number = int(value)  # type: ignore[arg-type]
    if limits and not (limits[0] <= number <= limits[1]):
        raise ValueError(f"{name} holds {limits[0]} to {limits[1]}; {number} does not fit")
    code = _UNSIGNED.get(name) or _SIGNED.get(name)
    return struct.pack(f"<{code}", number)


def decode_value(type_name: str, raw: bytes) -> object:
    """The current value of an editable member, in the shape its editor wants."""
    name = str(type_name or "")
    data = bytes(raw or b"")
    kind = editable_kind(name, data, colors=True)
    if kind == "color":
        return color_from_bgra(data)
    if kind == "bool":
        return bool(data[0])
    if kind == "float":
        return struct.unpack("<f" if len(data) == 4 else "<d", data)[0]
    if kind in _VECTORS:
        return struct.unpack(f"<{_VECTORS[kind]}f", data)
    if kind == "int":
        code = _UNSIGNED.get(name) or _SIGNED.get(name)
        return struct.unpack(f"<{code}", data)[0]
    raise ValueError(f"{name or 'value'} is not editable")


def _round(values: tuple[float, ...], places: int = 3) -> str:
    return ", ".join(f"{value:g}" for value in (round(v, places) for v in values))


def array_elements(type_name: str, raw: bytes) -> tuple[tuple[str, int, bytes], ...]:
    """``(element type, byte offset within raw, element bytes)`` for a fixed array.

    Empty unless the type is ``X[]`` with ``X`` of a known width that divides
    the stored bytes exactly. Each element is then a value of its own, written
    in place without moving anything.
    """
    name = str(type_name or "")
    data = bytes(raw or b"")
    if not name.endswith("[]"):
        return ()
    element = name[:-2]
    size = _ELEMENT_SIZES.get(element)
    if not size or not data or len(data) % size:
        return ()
    return tuple((element, start, data[start : start + size]) for start in range(0, len(data), size))


def describe_value(type_name: str, raw: bytes) -> str:
    """A readable rendering of one inline member value."""
    data = bytes(raw or b"")
    name = str(type_name or "")
    if not data:
        return ""
    if name in _TRANSFORM_TYPES:
        placement = read_placement(data)
        if placement is None:
            return data.hex(" ")
        parts = [f"position ({_round(placement.position, 2)})"]
        if not placement.is_identity_rotation:
            parts.append(f"rotation ({_round(rotation_degrees(placement.rotation), 1)})°")
        if placement.scale != (1.0, 1.0, 1.0):
            scale = f"{placement.scale[0]:g}" if placement.is_uniform_scale else _round(placement.scale)
            parts.append(f"scale {scale}")
        if placement.tile:
            parts.append(f"tile {placement.tile}")
        return ", ".join(parts)
    if name == COLOR_TYPE and len(data) == 4:
        return color_to_xml(color_from_bgra(data))
    if name == "bool" and len(data) == 1:
        return "yes" if data[0] else "no"
    if name == "float" and len(data) == 4:
        return f"{struct.unpack('<f', data)[0]:g}"
    if name == "double" and len(data) == 8:
        return f"{struct.unpack('<d', data)[0]:g}"
    if name in _VECTORS and len(data) == 4 * _VECTORS[name]:
        return f"({_round(struct.unpack(f'<{_VECTORS[name]}f', data))})"
    code = _UNSIGNED.get(name) or _SIGNED.get(name)
    if code and len(data) == struct.calcsize(f"<{code}"):
        return str(struct.unpack(f"<{code}", data)[0])
    if len(data) == 16:
        return data.hex()
    return data.hex(" ")


__all__ = [
    "COLOR_TYPE",
    "POLE_PITCH_DEGREES",
    "color_from_bgra",
    "color_from_xml",
    "color_to_bgra",
    "color_to_xml",
    "Placement",
    "array_elements",
    "decode_value",
    "degrees_to_rotation",
    "describe_value",
    "editable_kind",
    "encode_value",
    "is_near_pole",
    "placement_space",
    "read_placement",
    "rotation_degrees",
    "value_limits",
    "write_placement",
]
