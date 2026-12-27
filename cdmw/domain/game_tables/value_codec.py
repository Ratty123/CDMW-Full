"""Raw scalar interpretation and inline bulk edit computation for static game tables.

Pure domain logic: no Qt, archive I/O, or service dependencies.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Mapping, Sequence

from cdmw.core.static_table_records import FieldRule, TableFieldEdit

RAW_MODES_BY_WIDTH: Mapping[int, tuple[str, ...]] = {
    1: ("uint",),
    2: ("uint", "int"),
    4: ("uint", "int", "float32"),
    8: ("uint", "int", "float64"),
}

RAW_MODE_LABELS: Mapping[str, str] = {
    "uint": "Unsigned int",
    "int": "Signed int",
    "float32": "Float (32-bit)",
    "float64": "Float (64-bit)",
}

BULK_OPS: tuple[tuple[str, str], ...] = (
    ("set", "Set"),
    ("multiply", "Multiply"),
    ("add", "Add"),
)

_FLOAT32_MAX = 3.4028234663852886e38
_MAX_SAMPLE_COUNT = 5


def _validate_width_mode(width: int, mode: str) -> None:
    modes = RAW_MODES_BY_WIDTH.get(int(width))
    if modes is None:
        raise ValueError(f"Unsupported scalar width: {width} bytes.")
    if mode not in modes:
        raise ValueError(f"Mode {mode!r} is not supported for {width}-byte values.")


def interpret_raw(raw: int, width: int, mode: str) -> int | float:
    """Decode an unsigned little-endian `raw` integer of `width` bytes under `mode`."""

    _validate_width_mode(width, mode)
    value = int(raw)
    ceiling = 1 << (8 * width)
    if not 0 <= value < ceiling:
        raise ValueError(f"0 to {ceiling - 1:,}")
    data = value.to_bytes(width, "little", signed=False)
    if mode == "uint":
        return value
    if mode == "int":
        return int.from_bytes(data, "little", signed=True)
    if mode == "float32":
        return struct.unpack("<f", data)[0]
    return struct.unpack("<d", data)[0]


def _parse_int_text(text: str, lo: int, hi: int) -> int:
    cleaned = str(text).strip().replace("\u00a0", "").replace(",", "")
    if not cleaned:
        raise ValueError(f"{lo:,} to {hi:,}")
    check = cleaned[1:] if cleaned[0] in "+-" else cleaned
    if not check.isdigit():
        raise ValueError(f"{lo:,} to {hi:,}")
    value = int(cleaned)
    if not lo <= value <= hi:
        raise ValueError(f"{lo:,} to {hi:,}")
    return value


def _parse_float_text(text: str, *, allow_float32_only: bool = False) -> float:
    cleaned = str(text).strip().replace("\u00a0", "").replace(",", ".")
    if not cleaned:
        raise ValueError("a finite float")
    try:
        value = float(cleaned)
    except ValueError as exc:
        raise ValueError("a finite float") from exc
    if not math.isfinite(value):
        raise ValueError("a finite float")
    if allow_float32_only:
        try:
            packed = struct.pack("<f", value)
        except OverflowError as exc:
            raise ValueError("a finite 32-bit float") from exc
        if not math.isfinite(struct.unpack("<f", packed)[0]):
            raise ValueError("a finite 32-bit float")
    return value


def encode_raw(text: str, width: int, mode: str) -> int:
    """Parse user `text` under `mode` and pack it into an unsigned little-endian integer."""

    _validate_width_mode(width, mode)
    if mode == "uint":
        return _parse_int_text(text, 0, (1 << (8 * width)) - 1)
    if mode == "int":
        lo = -(1 << (8 * width - 1))
        hi = (1 << (8 * width - 1)) - 1
        val = _parse_int_text(text, lo, hi)
        return int.from_bytes(val.to_bytes(width, "little", signed=True), "little", signed=False)
    if mode == "float32":
        val = _parse_float_text(text, allow_float32_only=True)
        return int.from_bytes(struct.pack("<f", val), "little", signed=False)
    val = _parse_float_text(text, allow_float32_only=False)
    try:
        packed = struct.pack("<d", val)
    except OverflowError as exc:
        raise ValueError("a finite 64-bit float") from exc
    return int.from_bytes(packed, "little", signed=False)


def format_number(value: int | float) -> str:
    """Readable formatting for integers and floats without trailing zero noise."""

    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if not math.isfinite(number):
        return str(number)
    if number == 0.0:
        return "0"
    abs_val = abs(number)
    if 1e-6 <= abs_val < 1e9:
        rounded = round(number, 6)
        if rounded == 0.0:
            return f"{number:g}"
        formatted = f"{rounded:.6f}".rstrip("0").rstrip(".")
        return "0" if formatted == "-0" else formatted
    return f"{number:g}"


def format_raw_value(raw: int, width: int, *, mode: str = "uint") -> str:
    """Display an untyped raw scalar with its current mode or plausible signed/float hints."""

    value = int(raw)
    modes = RAW_MODES_BY_WIDTH.get(int(width))
    if modes is None or mode not in modes:
        return str(value)
    if mode != "uint":
        interpreted = interpret_raw(value, width, mode)
        return f"{format_number(interpreted)} (raw: {value})"
    hints: list[str] = []
    if width in (2, 4, 8):
        signed = int.from_bytes(value.to_bytes(width, "little", signed=False), "little", signed=True)
        if signed < 0:
            hints.append(f"signed: {signed}")
    if width == 4 and value >= 65536:
        f32 = struct.unpack("<f", value.to_bytes(4, "little", signed=False))[0]
        if math.isfinite(f32) and 1e-5 <= abs(f32) <= 1e7:
            hints.append(f"float: {format_number(f32)}")
    elif width == 8 and value >= 0x100000000:
        f64 = struct.unpack("<d", value.to_bytes(8, "little", signed=False))[0]
        if math.isfinite(f64) and 1e-5 <= abs(f64) <= 1e7:
            hints.append(f"float: {format_number(f64)}")
    return f"{value} ({', '.join(hints)})" if hints else str(value)


@dataclass(frozen=True, slots=True)
class BulkFieldChoice:
    """One editable field or nested member group offered in the inline bulk edit bar."""

    key: str
    label: str
    target_kind: str  # "field" or "member"
    field_name: str
    owner: str
    rule: FieldRule


@dataclass(frozen=True, slots=True)
class BulkEditResult:
    """Preview and computed changes for one inline bulk operation."""

    edits: tuple[TableFieldEdit, ...]
    restore: tuple[tuple, ...]
    labels: Mapping[tuple, str]
    owners: Mapping[tuple, str]
    matched_rows: int
    changed_values: int
    restored_values: int
    skipped_dlc: int
    skipped_sentinel: int
    skipped_invalid: int
    clamped: int
    samples: tuple[tuple[str, str, str], ...]


def _member_group_label(owner: str, field_name: str, sample_label: str) -> str:
    if ": " in sample_label:
        prefix, suffix = sample_label.split(": ", 1)
        parts = prefix.split()
        while parts and parts[-1].isdigit():
            parts.pop()
        group = " ".join(parts) or owner or "Entry"
        return f"{group}: {suffix} (all entries)"
    return f"{owner}: {field_name} (all entries)" if owner else field_name


def bulk_field_choices(index) -> tuple[BulkFieldChoice, ...]:
    """Distinct editable fields and nested member groups present in `index.rows`."""

    if index is None:
        return ()
    seen: dict[str, BulkFieldChoice] = {}
    for row in index.rows:
        for val in row.values:
            if val.rule.kind == "dye_tag":
                continue  # An exact part/channel choice never participates in numeric bulk edits.
            if isinstance(val.target, str):
                key = f"field:{val.target}"
                if key not in seen:
                    seen[key] = BulkFieldChoice(
                        key=key,
                        label=str(val.label or val.target),
                        target_kind="field",
                        field_name=val.target,
                        owner="",
                        rule=val.rule,
                    )
            else:
                owner = str(getattr(val, "owner", "") or "")
                field_name = str(val.target[-1])
                key = f"member:{owner}:{field_name}"
                if key not in seen:
                    seen[key] = BulkFieldChoice(
                        key=key,
                        label=_member_group_label(owner, field_name, str(val.label or "")),
                        target_kind="member",
                        field_name=field_name,
                        owner=owner,
                        rule=val.rule,
                    )
    return tuple(sorted(seen.values(), key=lambda item: (item.label.casefold(), item.key)))


def _parse_bool_text(text: str) -> int:
    lowered = str(text).strip().lower()
    if lowered in ("1", "yes", "true", "on"):
        return 1
    if lowered in ("0", "no", "false", "off"):
        return 0
    raise ValueError("0 or 1")


def _parse_bound(text: str, rule: FieldRule, raw_mode: str) -> int | float | None:
    stripped = str(text or "").strip()
    if not stripped:
        return None
    if rule.kind == "raw":
        if raw_mode in ("float32", "float64"):
            return _parse_float_text(stripped, allow_float32_only=(raw_mode == "float32"))
        if raw_mode == "int":
            lo = -(1 << (8 * rule.width - 1))
            hi = (1 << (8 * rule.width - 1)) - 1
            return _parse_int_text(stripped, lo, hi)
        return _parse_int_text(stripped, 0, (1 << (8 * rule.width)) - 1)
    if rule.kind == "float32":
        return _parse_float_text(stripped, allow_float32_only=True)
    return _parse_int_text(stripped, int(rule.minimum), int(rule.maximum))


def _clamp_number(
    value: int | float,
    *,
    user_min: int | float | None,
    user_max: int | float | None,
    hard_min: int | float,
    hard_max: int | float,
) -> tuple[int | float, bool]:
    clamped = False
    out = value
    if user_min is not None and out < user_min:
        out = user_min
        clamped = True
    if user_max is not None and out > user_max:
        out = user_max
        clamped = True
    if out < hard_min:
        out = hard_min
        clamped = True
    if out > hard_max:
        out = hard_max
        clamped = True
    return out, clamped


def _raw_bounds(width: int, raw_mode: str) -> tuple[int | float, int | float]:
    if raw_mode == "uint":
        return 0, (1 << (8 * width)) - 1
    if raw_mode == "int":
        return -(1 << (8 * width - 1)), (1 << (8 * width - 1)) - 1
    if raw_mode == "float32":
        return -_FLOAT32_MAX, _FLOAT32_MAX
    return -1.7976931348623157e308, 1.7976931348623157e308


def _pack_raw_number(value: int | float, width: int, raw_mode: str) -> int:
    if raw_mode == "uint":
        return int(round(value))
    if raw_mode == "int":
        signed = int(round(value))
        return int.from_bytes(signed.to_bytes(width, "little", signed=True), "little", signed=False)
    if raw_mode == "float32":
        return int.from_bytes(struct.pack("<f", float(value)), "little", signed=False)
    return int.from_bytes(struct.pack("<d", float(value)), "little", signed=False)


def _format_value_for_sample(value: object, rule: FieldRule, raw_mode: str) -> str:
    if rule.kind == "raw":
        return format_raw_value(int(value), rule.width, mode=raw_mode)
    if rule.kind == "bool":
        return "1" if int(value) else "0"
    return format_number(value)


def compute_bulk_edits(
    index,
    *,
    choice: BulkFieldChoice,
    op: str,
    value_text: str,
    raw_mode: str = "uint",
    min_text: str = "",
    max_text: str = "",
    rows: Sequence | None = None,
) -> BulkEditResult:
    """Compute bulk `TableFieldEdit`s for `choice` across `rows` (default: all `index.rows`)."""

    if index is None:
        raise ValueError("Load a table first.")
    if op not in ("set", "multiply", "add"):
        raise ValueError(f"Unsupported bulk operation: {op!r}.")

    rule = choice.rule
    if rule.kind == "bool":
        if op != "set":
            raise ValueError("Boolean fields only support Set.")
        set_bool = _parse_bool_text(value_text)
        user_min = user_max = None
        set_raw = 0
        set_num: int | float = set_bool
        operand = 0.0
    else:
        if rule.kind == "raw":
            _validate_width_mode(rule.width, raw_mode)
        user_min = _parse_bound(min_text, rule, raw_mode)
        user_max = _parse_bound(max_text, rule, raw_mode)
        if user_min is not None and user_max is not None and user_min > user_max:
            raise ValueError("Min cannot exceed Max.")
        if op == "set":
            if rule.kind == "raw":
                set_raw = encode_raw(value_text, rule.width, raw_mode)
                set_num = interpret_raw(set_raw, rule.width, raw_mode)
            elif rule.kind == "float32":
                set_num = _parse_float_text(value_text, allow_float32_only=True)
                if not rule.minimum <= set_num <= rule.maximum:
                    raise ValueError(f"{rule.minimum:g} to {rule.maximum:g}")
                set_raw = 0
            else:
                set_num = _parse_int_text(value_text, int(rule.minimum), int(rule.maximum))
                set_raw = 0
            operand = 0.0
        else:
            operand = _parse_float_text(value_text, allow_float32_only=False)
            set_raw = 0
            set_num = 0

    edits: list[TableFieldEdit] = []
    restore: list[tuple] = []
    labels: dict[tuple, str] = {}
    owners: dict[tuple, str] = {}
    samples: list[tuple[str, str, str]] = []
    matched_rows = 0
    changed_values = 0
    restored_values = 0
    skipped_dlc = 0
    skipped_sentinel = 0
    skipped_invalid = 0
    clamped_count = 0

    target_rows = index.rows if rows is None else rows
    for row in target_rows:
        matched_rows += 1
        if not row.editable:
            skipped_dlc += 1
            continue
        for val in row.values:
            if choice.target_kind == "field":
                if not isinstance(val.target, str) or val.target != choice.field_name:
                    continue
            else:
                val_owner = str(getattr(val, "owner", "") or "")
                if not isinstance(val.target, tuple) or val_owner != choice.owner or val.target[-1] != choice.field_name:
                    continue

            val_rule = val.rule
            if val_rule.kind == "bool":
                if op != "set":
                    skipped_invalid += 1
                    continue
                new_stored: int | float = set_bool
            elif val_rule.kind == "raw":
                cur_raw = int(val.value)
                cur_num = interpret_raw(cur_raw, val_rule.width, raw_mode)
                if op != "set":
                    if cur_raw in val_rule.sentinels or cur_num in val_rule.sentinels:
                        skipped_sentinel += 1
                        continue
                    if isinstance(cur_num, float) and not math.isfinite(cur_num):
                        skipped_invalid += 1
                        continue
                    cand = cur_num * operand if op == "multiply" else cur_num + operand
                    if not math.isfinite(cand):
                        skipped_invalid += 1
                        continue
                else:
                    cand = set_num
                hard_min, hard_max = _raw_bounds(val_rule.width, raw_mode)
                if raw_mode in ("uint", "int"):
                    cand = int(round(cand))
                bounded, was_clamped = _clamp_number(
                    cand,
                    user_min=user_min,
                    user_max=user_max,
                    hard_min=hard_min,
                    hard_max=hard_max,
                )
                if was_clamped:
                    clamped_count += 1
                try:
                    if op == "set" and not was_clamped:
                        new_stored = set_raw
                    else:
                        new_stored = _pack_raw_number(bounded, val_rule.width, raw_mode)
                except OverflowError:
                    skipped_invalid += 1
                    continue
            else:
                if op != "set":
                    if val.value in val_rule.sentinels:
                        skipped_sentinel += 1
                        continue
                    cand = float(val.value) * operand if op == "multiply" else float(val.value) + operand
                    if not math.isfinite(cand):
                        skipped_invalid += 1
                        continue
                else:
                    cand = set_num
                if val_rule.kind in ("uint", "int"):
                    cand = int(round(cand))
                bounded, was_clamped = _clamp_number(
                    cand,
                    user_min=user_min,
                    user_max=user_max,
                    hard_min=val_rule.minimum,
                    hard_max=val_rule.maximum,
                )
                if was_clamped:
                    clamped_count += 1
                if val_rule.kind == "float32":
                    try:
                        packed = struct.pack("<f", float(bounded))
                    except OverflowError:
                        skipped_invalid += 1
                        continue
                    unpacked = struct.unpack("<f", packed)[0]
                    if not math.isfinite(unpacked):
                        skipped_invalid += 1
                        continue
                    new_stored = round(unpacked, 6)
                else:
                    new_stored = int(round(bounded))
                    new_stored = max(int(val_rule.minimum), min(int(val_rule.maximum), new_stored))

            key = (index.table, row.key, val.target)
            if new_stored == val.value:
                restore.append(key)
                restored_values += 1
            else:
                edits.append(TableFieldEdit(index.table, row.key, val.target, new_stored))
                labels[key] = f"{row.name} ({row.key})"
                owners[key] = str(getattr(val, "owner", "") or "")
                changed_values += 1
                if len(samples) < _MAX_SAMPLE_COUNT:
                    row_label = getattr(row, "display_name", "") or row.name or str(row.key)
                    samples.append((
                        row_label,
                        _format_value_for_sample(val.value, val_rule, raw_mode),
                        _format_value_for_sample(new_stored, val_rule, raw_mode),
                    ))

    return BulkEditResult(
        edits=tuple(edits),
        restore=tuple(restore),
        labels=labels,
        owners=owners,
        matched_rows=matched_rows,
        changed_values=changed_values,
        restored_values=restored_values,
        skipped_dlc=skipped_dlc,
        skipped_sentinel=skipped_sentinel,
        skipped_invalid=skipped_invalid,
        clamped=clamped_count,
        samples=tuple(samples),
    )


__all__ = [
    "BULK_OPS",
    "BulkEditResult",
    "BulkFieldChoice",
    "RAW_MODES_BY_WIDTH",
    "RAW_MODE_LABELS",
    "bulk_field_choices",
    "compute_bulk_edits",
    "encode_raw",
    "format_number",
    "format_raw_value",
    "interpret_raw",
]
