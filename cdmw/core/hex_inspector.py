"""Pure-Python binary inspector, span decoder, and fixed-size in-place patcher."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import math
from pathlib import PurePosixPath
import struct
from typing import Optional, Sequence

from cdmw.core.action_chart_binary import (
    ANIMATION_HEADER_SIZE,
    ANIMATION_TABLE,
    BLEND_TABLE,
    LAYOUT_CHART,
    NAME_TABLE,
    NODE_SIZE,
    ActionChart,
    ActionChartError,
    check_chart_invariants,
    decode_action_chart,
    decode_action_package_description,
)

MAX_SPANS_PER_NODE_TABLE = 2000

_TYPED_PACK_FORMATS: dict[str, tuple[str, int, int]] = {
    "u8": ("B", 0, 0xFF),
    "i8": ("b", -0x80, 0x7F),
    "u16": ("H", 0, 0xFFFF),
    "i16": ("h", -0x8000, 0x7FFF),
    "u32": ("I", 0, 0xFFFFFFFF),
    "i32": ("i", -0x80000000, 0x7FFFFFFF),
}


@dataclass(frozen=True, slots=True)
class HexSpan:
    """One named byte range inside an archive file."""

    name: str
    offset: int
    size: int
    category: str = "section"
    detail: str = ""

    @property
    def end(self) -> int:
        return self.offset + self.size


@dataclass(frozen=True, slots=True)
class BytePatch:
    """Contiguous run of modified bytes between original and edited buffers."""

    offset: int
    old_bytes: bytes
    new_bytes: bytes


@dataclass(frozen=True, slots=True)
class FieldNote:
    """Decoded meaning for a known field at an offset."""

    label: str
    offset: int
    size: int
    value_text: str


@dataclass(frozen=True, slots=True)
class OffsetInterpretation:
    """Multi-type view of the bytes starting at one offset."""

    offset: int
    remaining: int
    u8: int
    i8: int
    u16: Optional[int]
    i16: Optional[int]
    u32: Optional[int]
    i32: Optional[int]
    u64: Optional[int]
    f32: Optional[float]
    f64: Optional[float]
    ascii_preview: str
    spans: tuple[HexSpan, ...]
    field_note: Optional[FieldNote] = None


def _file_name(path: str) -> str:
    return PurePosixPath(str(path or "").replace("\\", "/")).name


def _span_category(name: str) -> str:
    lower = name.lower()
    if "animationinfodata" in lower:
        return "animation"
    if "actionchart" in lower:
        return "node"
    if "string table" in lower:
        return "strings"
    if "frameevent" in lower or "eventbuffer" in lower:
        return "events"
    return "section"


def _decode_paac_spans(data: bytes, virtual_path: str) -> tuple[HexSpan, ...]:
    chart = decode_action_chart(data, virtual_path=virtual_path)
    if chart.layout != LAYOUT_CHART:
        return tuple(
            HexSpan(span.name, span.offset, span.size, _span_category(span.name))
            for span in chart.spans
            if span.size > 0
        )

    anim_by_offset = {anim.offset: anim for anim in chart.animations}
    spans: list[HexSpan] = []
    for span in chart.spans:
        if span.size <= 0:
            continue
        if span.name == "AnimationInfoData":
            anim = anim_by_offset.get(span.offset)
            if anim is not None:
                clip = _file_name(chart.clip_name(anim)) or "(no clip)"
                spans.append(HexSpan(
                    f"Animation[{anim.index}] {clip}",
                    span.offset,
                    span.size,
                    "animation",
                    chart.clip_name(anim),
                ))
                continue
        if span.name == "actionChart" and chart.nodes and len(chart.nodes) <= MAX_SPANS_PER_NODE_TABLE:
            for node in chart.nodes:
                node_hash, = struct.unpack_from("<I", data, node.offset + 0x18)
                first_clip = ""
                if node.animation_count > 0 and node.first_animation < len(chart.animations):
                    first_clip = _file_name(chart.clip_name(chart.animations[node.first_animation]))
                detail = f"{node.animation_count} anim(s)" + (f", {first_clip}" if first_clip else "")
                spans.append(HexSpan(
                    f"Node[{node.index}] 0x{node_hash:08X}",
                    node.offset,
                    NODE_SIZE,
                    "node",
                    detail,
                ))
            continue
        spans.append(HexSpan(span.name, span.offset, span.size, _span_category(span.name)))
    return tuple(spans)


def _decode_paacdesc_spans(data: bytes) -> tuple[HexSpan, ...]:
    desc = decode_action_package_description(data)
    if len(data) < 2:
        return ()
    count, = struct.unpack_from("<H", data, 0)
    pos = 2
    for _ in range(count):
        if pos >= len(data):
            return ()
        pos += 1 + data[pos]
    pkg_count, sub_count = struct.unpack_from("<II", data, pos)
    pkg_at = pos + 8
    sub_at = pkg_at + pkg_count * 10
    return (
        HexSpan(f"string table ({len(desc.strings)})", 0, pos, "strings"),
        HexSpan("counts", pos, 8, "header"),
        HexSpan(f"packageDesctionDataArray ({pkg_count})", pkg_at, pkg_count * 10, "table"),
        HexSpan(f"subPackageInstanceArray ({sub_count})", sub_at, sub_count * 4, "table"),
    )


def decode_hex_spans(data: bytes, virtual_path: str) -> tuple[HexSpan, ...]:
    """Decode known structure spans for supported archive files; returns () for unknown or malformed bytes."""

    suffix = PurePosixPath(str(virtual_path or "").replace("\\", "/").lower()).suffix
    raw = bytes(data)
    try:
        if suffix == ".paac":
            return _decode_paac_spans(raw, virtual_path)
        if suffix == ".paacdesc":
            return _decode_paacdesc_spans(raw)
    except (ActionChartError, IndexError, ValueError, struct.error):
        return ()
    return ()


def _find_containing_record(offsets: Sequence[int], width: int, target: int) -> Optional[int]:
    if not offsets:
        return None
    pos = bisect_right(offsets, target) - 1
    if pos >= 0 and offsets[pos] <= target < offsets[pos] + width:
        return pos
    return None


def describe_offset_field(
    data: bytes,
    offset: int,
    virtual_path: str,
    *,
    chart: Optional[ActionChart] = None,
) -> Optional[FieldNote]:
    """Return the decoded field note if `offset` sits inside a known `.paac` animation or node header."""

    suffix = PurePosixPath(str(virtual_path or "").replace("\\", "/").lower()).suffix
    if suffix != ".paac":
        return None
    if chart is None:
        try:
            chart = decode_action_chart(data, virtual_path=virtual_path)
        except (ActionChartError, ValueError, struct.error):
            return None
    if chart.layout != LAYOUT_CHART:
        return None

    anim_offsets = [anim.offset for anim in chart.animations]
    anim_idx = _find_containing_record(anim_offsets, ANIMATION_HEADER_SIZE, offset)
    if anim_idx is not None:
        anim = chart.animations[anim_idx]
        rel = offset - anim.offset
        base = anim.offset
        if 0x00 <= rel < 0x04:
            val, = struct.unpack_from("<f", data, base + 0x00)
            return FieldNote(f"Animation[{anim_idx}] +0x00 start_time (f32)", base + 0x00, 4, f"{val:g}")
        if 0x04 <= rel < 0x08:
            val, = struct.unpack_from("<f", data, base + 0x04)
            return FieldNote(f"Animation[{anim_idx}] +0x04 end_time (f32)", base + 0x04, 4, f"{val:g}")
        if 0x1C <= rel < 0x20:
            val, = struct.unpack_from("<I", data, base + 0x1C)
            return FieldNote(f"Animation[{anim_idx}] +0x1C paired_lower_clip_hash (u32)", base + 0x1C, 4, f"0x{val:08X}")
        if 0x46 <= rel < 0x48:
            idx, = struct.unpack_from("<H", data, base + 0x46)
            name = chart.tables[NAME_TABLE].value(idx) or "(none)"
            return FieldNote(f"Animation[{anim_idx}] +0x46 mask_part_index (u16 -> table[0])", base + 0x46, 2, f"{idx} ({name})")
        if 0x9C <= rel < 0x9E:
            idx, = struct.unpack_from("<H", data, base + 0x9C)
            name = chart.tables[ANIMATION_TABLE].value(idx) or "(none)"
            return FieldNote(f"Animation[{anim_idx}] +0x9C clip_index (u16 -> table[1])", base + 0x9C, 2, f"{idx} ({name})")
        if 0x9E <= rel < 0xA0:
            idx, = struct.unpack_from("<H", data, base + 0x9E)
            name = chart.tables[ANIMATION_TABLE].value(idx) or "(none)"
            return FieldNote(f"Animation[{anim_idx}] +0x9E clip_index_dup (u16 -> table[1])", base + 0x9E, 2, f"{idx} ({name})")
        if 0xA0 <= rel < 0xA2:
            idx, = struct.unpack_from("<H", data, base + 0xA0)
            name = chart.tables[ANIMATION_TABLE].value(idx) or "(none)"
            return FieldNote(f"Animation[{anim_idx}] +0xA0 paired_lower_clip_index (u16 -> table[1])", base + 0xA0, 2, f"{idx} ({name})")
        if 0xA2 <= rel < 0xA4:
            idx, = struct.unpack_from("<H", data, base + 0xA2)
            name = chart.tables[BLEND_TABLE].value(idx) or "(none)"
            return FieldNote(f"Animation[{anim_idx}] +0xA2 blend_index (u16 -> table[5])", base + 0xA2, 2, f"{idx} ({name})")
        return FieldNote(f"Animation[{anim_idx}] +0x{rel:02X}", offset, 1, f"0x{data[offset]:02X}")

    node_offsets = [node.offset for node in chart.nodes]
    node_idx = _find_containing_record(node_offsets, NODE_SIZE, offset)
    if node_idx is not None:
        node = chart.nodes[node_idx]
        rel = offset - node.offset
        base = node.offset
        if 0x00 <= rel < 0x04:
            val, = struct.unpack_from("<I", data, base + 0x00)
            return FieldNote(f"Node[{node_idx}] +0x00 slot_hash (u32)", base + 0x00, 4, f"0x{val:08X}")
        if 0x18 <= rel < 0x1C:
            val, = struct.unpack_from("<I", data, base + 0x18)
            return FieldNote(f"Node[{node_idx}] +0x18 node_name_hash (u32)", base + 0x18, 4, f"0x{val:08X}")
        if 0x54 <= rel < 0x58:
            val, = struct.unpack_from("<I", data, base + 0x54)
            return FieldNote(f"Node[{node_idx}] +0x54 first_animation (u32)", base + 0x54, 4, str(val))
        if 0xE4 <= rel < 0xE6:
            val, = struct.unpack_from("<H", data, base + 0xE4)
            return FieldNote(f"Node[{node_idx}] +0xE4 first_branch_record (u16)", base + 0xE4, 2, str(val))
        if 0xE8 <= rel < 0xEA:
            val, = struct.unpack_from("<H", data, base + 0xE8)
            return FieldNote(f"Node[{node_idx}] +0xE8 branch_record_count (u16)", base + 0xE8, 2, str(val))
        if 0xEE <= rel < 0xF0:
            val, = struct.unpack_from("<H", data, base + 0xEE)
            return FieldNote(f"Node[{node_idx}] +0xEE animation_count (u16)", base + 0xEE, 2, str(val))
        if rel == 0xF0:
            val = data[base + 0xF0]
            return FieldNote(
                f"Node[{node_idx}] +0xF0 node_mode_byte (u8: 0=upper, 1=synced wait, 2=full/lower, 3=idle)",
                base + 0xF0,
                1,
                f"0x{val:02X} ({val})",
            )
        if rel == 0x100:
            val = data[base + 0x100]
            return FieldNote(f"Node[{node_idx}] +0x100 node_flag_byte (u8)", base + 0x100, 1, f"0x{val:02X} ({val})")
        if 0x112 <= rel < 0x114:
            val, = struct.unpack_from("<H", data, base + 0x112)
            return FieldNote(f"Node[{node_idx}] +0x112 contents_group (u16)", base + 0x112, 2, str(val))
        return FieldNote(f"Node[{node_idx}] +0x{rel:03X}", offset, 1, f"0x{data[offset]:02X}")

    return None


def interpret_offset(
    data: bytes,
    offset: int,
    spans: Sequence[HexSpan] = (),
    *,
    virtual_path: str = "",
    chart: Optional[ActionChart] = None,
) -> OffsetInterpretation:
    """Decode little-endian scalar views and matching span/field info at `offset`."""

    if not 0 <= offset < len(data):
        raise ValueError(f"Offset {offset} is outside the 0..{len(data) - 1} range.")
    remaining = len(data) - offset
    u8 = data[offset]
    i8, = struct.unpack_from("<b", data, offset)
    u16 = struct.unpack_from("<H", data, offset)[0] if remaining >= 2 else None
    i16 = struct.unpack_from("<h", data, offset)[0] if remaining >= 2 else None
    u32 = struct.unpack_from("<I", data, offset)[0] if remaining >= 4 else None
    i32 = struct.unpack_from("<i", data, offset)[0] if remaining >= 4 else None
    u64 = struct.unpack_from("<Q", data, offset)[0] if remaining >= 8 else None
    f32 = struct.unpack_from("<f", data, offset)[0] if remaining >= 4 else None
    f64 = struct.unpack_from("<d", data, offset)[0] if remaining >= 8 else None
    chunk = data[offset:offset + 16]
    ascii_preview = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in chunk)
    matching_spans = tuple(span for span in spans if span.offset <= offset < span.end)
    note = describe_offset_field(data, offset, virtual_path, chart=chart)
    return OffsetInterpretation(
        offset=offset,
        remaining=remaining,
        u8=u8,
        i8=i8,
        u16=u16,
        i16=i16,
        u32=u32,
        i32=i32,
        u64=u64,
        f32=f32,
        f64=f64,
        ascii_preview=ascii_preview,
        spans=matching_spans,
        field_note=note,
    )


def parse_offset_text(text: str, length: int) -> int:
    """Parse hex (`1DF`, `0x1DF`, `$1DF`) or decimal (`d:479`, `dec:479`) offset into `[0, length)`."""

    if length <= 0:
        raise ValueError("This file is empty.")
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Enter a byte offset.")
    lower = raw.lower()
    if lower.startswith("d:") or lower.startswith("dec:"):
        number = raw.split(":", 1)[1].strip()
        value = int(number, 10)
    else:
        cleaned = raw[1:] if raw.startswith("$") else raw
        value = int(cleaned, 16)
    if not 0 <= value < length:
        raise ValueError(f"Offset 0x{value:X} is outside 0x0..0x{length - 1:X}.")
    return value


def parse_hex_bytes(text: str) -> bytes:
    """Parse whitespace/comma/0x-separated hex bytes such as `'14 00'` or `'FF,FF'`."""

    raw = str(text or "").replace(",", " ").replace("0x", " ").replace("0X", " ")
    compact = "".join(raw.split())
    if not compact:
        raise ValueError("Enter one or more hex bytes (for example: 14 00).")
    if len(compact) % 2:
        raise ValueError("Hex input must have an even number of hex digits.")
    try:
        return bytes.fromhex(compact)
    except ValueError as exc:
        raise ValueError("Hex input may only contain 0-9 and A-F.") from exc


def encode_typed_value(kind: str, text: str) -> bytes:
    """Encode a user-entered value of `kind` (`hex`, `u8`..`i32`, `f32`) to little-endian bytes."""

    mode = str(kind or "").strip().lower()
    if mode == "hex":
        return parse_hex_bytes(text)
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Enter a value first.")
    if mode == "f32":
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError(f"{raw!r} is not a valid decimal number.") from exc
        if not math.isfinite(value):
            raise ValueError("Float value must be finite.")
        return struct.pack("<f", value)
    if mode in _TYPED_PACK_FORMATS:
        fmt, minimum, maximum = _TYPED_PACK_FORMATS[mode]
        try:
            value = int(raw, 0)
        except ValueError as exc:
            raise ValueError(f"{raw!r} is not a valid integer.") from exc
        if not minimum <= value <= maximum:
            raise ValueError(f"{mode} must be between {minimum} and {maximum}.")
        return struct.pack("<" + fmt, value)
    raise ValueError(f"Unsupported value type: {kind!r}")


def apply_in_place_patch(data: bytes, offset: int, replacement: bytes) -> bytes:
    """Return a copy of `data` with `replacement` written at `offset` without changing length."""

    if not replacement:
        raise ValueError("Replacement bytes cannot be empty.")
    if offset < 0 or offset + len(replacement) > len(data):
        raise ValueError(
            f"{len(replacement)} byte(s) at 0x{offset:X} would pass the end of the file ({len(data)} bytes)."
        )
    out = bytearray(data)
    out[offset:offset + len(replacement)] = replacement
    return bytes(out)


def coalesce_byte_patches(original: bytes, edited: bytes) -> tuple[BytePatch, ...]:
    """Group contiguous differences between equal-length `original` and `edited` into `BytePatch` runs."""

    if len(original) != len(edited):
        raise ValueError("Original and edited byte lengths differ; in-place patching requires equal lengths.")
    patches: list[BytePatch] = []
    index = 0
    total = len(original)
    while index < total:
        if original[index] == edited[index]:
            index += 1
            continue
        start = index
        while index < total and original[index] != edited[index]:
            index += 1
        patches.append(BytePatch(start, bytes(original[start:index]), bytes(edited[start:index])))
    return tuple(patches)


def find_bytes(data: bytes, needle: bytes, *, start: int = 0, backwards: bool = False) -> int:
    """Find `needle` in `data` starting from `start`, or return -1 when not found."""

    if not needle or not data:
        return -1
    if backwards:
        end = min(len(data), max(0, start) + len(needle) - 1)
        return data.rfind(needle, 0, end)
    begin = max(0, min(start, len(data)))
    return data.find(needle, begin)


def validate_patched_file(data: bytes, virtual_path: str) -> tuple[bool, str]:
    """Run known structural checks on `data` when `virtual_path` has a decoded format."""

    suffix = PurePosixPath(str(virtual_path or "").replace("\\", "/").lower()).suffix
    if suffix == ".paac":
        try:
            chart = decode_action_chart(bytes(data), virtual_path=virtual_path)
            if chart.layout == LAYOUT_CHART:
                check_chart_invariants(chart, bytes(data))
            return True, f"Valid .paac structure ({chart.layout})"
        except (ActionChartError, ValueError, struct.error) as exc:
            return False, f"Structural warning: {exc}"
    if suffix == ".paacdesc":
        try:
            desc = decode_action_package_description(bytes(data))
            return True, f"Valid .paacdesc ({len(desc.packages)} packages)"
        except (ActionChartError, ValueError, struct.error) as exc:
            return False, f"Structural warning: {exc}"
    return True, "Raw binary file (no format validator)."


__all__ = [
    "BytePatch",
    "FieldNote",
    "HexSpan",
    "OffsetInterpretation",
    "apply_in_place_patch",
    "coalesce_byte_patches",
    "decode_hex_spans",
    "describe_offset_field",
    "encode_typed_value",
    "find_bytes",
    "interpret_offset",
    "parse_hex_bytes",
    "parse_offset_text",
    "validate_patched_file",
]
