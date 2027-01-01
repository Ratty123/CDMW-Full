"""`gamedata/binary__/client/bin/stringinfo.pabgb`: the game's hash-to-string dictionary.

Game tables refer to model stems, icon names, socket names and similar identifiers
by `hashlittle(text, 0xC5EDE)`; StringInfo is where the runtime turns such a hash
back into its text. Every one of the 31,438 shipped rows keys itself by exactly
that hash, and each row is

    u32 key         hashlittle(text, 0xC5EDE)
    u8[5]           zero
    u32 length      byte length of the text (no terminator)
    utf-8 text

so a row is 13 + length bytes and the `.pabgh` directory row for it is the same
key plus its offset. A brand-new stem the ItemInfo table wants to name therefore
needs one appended row here, which :func:`append_stringinfo_strings` builds.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence, Tuple

from cdmw.core.archive_format import hashlittle
from cdmw.core.structured_binary_editor import (
    PabghTable, _append_parsed_table_rows, next_static_info_index, parse_pabgh_table,
)
from cdmw.domain.cancellation import raise_if_cancelled

STRINGINFO_HASH_INIT = 0xC5EDE
# Compact texture fields use this absent dictionary key for an unset texture.
# The 1.0.0.3446 texture reader resolves it to the invalid u16 texture index.
UNSET_TEXTURE_KEY = 0xEAC5E173
_ROW_HEAD = struct.calcsize("<I5sI")


class StringInfoFormatError(ValueError):
    """Raised when a payload/header pair is not a StringInfo table."""


@dataclass(frozen=True, slots=True)
class StringInfoRow:
    key: int
    text: str


def stringinfo_key(text: str) -> int:
    """The key the game files use for `text`."""

    return int(hashlittle(str(text).encode("utf-8"), STRINGINFO_HASH_INIT)) & 0xFFFFFFFF


def build_stringinfo_row(text: str) -> bytes:
    raw = str(text).encode("utf-8")
    return struct.pack("<I5sI", stringinfo_key(text), b"\x00" * 5, len(raw)) + raw


def parse_stringinfo(
    payload: bytes, header: bytes, *, name: str = "", stop_event: object | None = None,
) -> Tuple[StringInfoRow, ...]:
    """Every row, in payload order, checked against the layout above.

    `stop_event` is asked before each row (a paused background read waits there)."""

    return _read_stringinfo(bytes(payload or b""), bytes(header or b""), name, stop_event)[0]


def _read_stringinfo(
    payload_bytes: bytes, header: bytes, name: str, stop_event: object | None = None,
) -> tuple[tuple[StringInfoRow, ...], PabghTable, int]:
    """Check the directory and rows together, retaining the next available index for planning."""
    where = f" ({name})" if name else ""
    try:
        table = parse_pabgh_table(header, payload=payload_bytes)
    except ValueError as exc:
        raise StringInfoFormatError(f"the .pabgh directory does not parse{where}: {exc}") from exc
    if table.key_width != 4:
        raise StringInfoFormatError(f"StringInfo keys are 4 bytes, this directory has {table.key_width}{where}")
    rows: list[StringInfoRow] = []
    next_index = 0
    for row, start, end in table.row_spans(len(payload_bytes)):
        raise_if_cancelled(stop_event)
        if end - start < _ROW_HEAD:
            raise StringInfoFormatError(f"row {row.index} at 0x{start:X} is shorter than a row head{where}")
        if table.key_layout == "indexed":
            key, static_index, zero, length = struct.unpack_from("<IIBI", payload_bytes, start)
            next_index = max(next_index, static_index + 1)
            zeros = bytes([zero]) + b"\x00" * 4
        else:
            key, zeros, length = struct.unpack_from("<I5sI", payload_bytes, start)
            # October 2026 static tables move the key after four zero bytes.
            if key == 0 and struct.unpack_from("<I", payload_bytes, start + 4)[0] == row.row_id:
                key = row.row_id
                zeros = payload_bytes[start:start + 4] + payload_bytes[start + 8:start + 9]
        if key != row.row_id:
            raise StringInfoFormatError(f"row {row.index} at 0x{start:X} does not repeat its directory key{where}")
        if zeros != b"\x00" * 5:
            raise StringInfoFormatError(f"row {row.index} at 0x{start:X} carries non-zero padding{where}")
        if end - start != _ROW_HEAD + length:
            raise StringInfoFormatError(
                f"row {row.index} at 0x{start:X} spans {end - start} bytes but declares {length}{where}"
            )
        try:
            text = payload_bytes[start + _ROW_HEAD : end].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StringInfoFormatError(f"row {row.index} at 0x{start:X} is not UTF-8{where}: {exc}") from exc
        if stringinfo_key(text) != key:
            raise StringInfoFormatError(f"row {row.index} {text!r} is not keyed by its own hash{where}")
        rows.append(StringInfoRow(key=key, text=text))
    return tuple(rows), table, next_index


def stringinfo_index(rows: Iterable[StringInfoRow]) -> Mapping[int, str]:
    return {row.key: row.text for row in rows}


def append_stringinfo_strings(
    payload: bytes,
    header: bytes,
    texts: Sequence[str],
    *,
    name: str = "",
    extra_pairs: Sequence[Tuple[bytes, bytes]] = (),
) -> Tuple[bytes, bytes, Tuple[int, ...]]:
    """Make every text in `texts` resolvable; return (payload, header, keys).

    Texts the table already holds are left alone and their existing keys are
    returned, so a caller can hand over the full set of names it needs without
    first asking which are new. A hash that already keys a *different* text is a
    collision the game could not tell apart, and is refused. For `indexed`
    (1.0.0.3840) tables, pass any sibling `.dlc_*` pairs in `extra_pairs` so newly
    stamped `_staticInfoIndex` values avoid collisions across layers.
    """

    payload, header = bytes(payload or b""), bytes(header or b"")
    rows, table, next_index = _read_stringinfo(payload, header, name)
    existing = stringinfo_index(rows)
    if table.key_layout == "indexed" and extra_pairs:
        next_index = max(next_index, next_static_info_index(*extra_pairs))
    keys: list[int] = []
    new_rows: list[bytes] = []
    pending: dict[int, str] = {}
    for text in texts:
        text = str(text)
        key = stringinfo_key(text)
        keys.append(key)
        held = existing.get(key)
        if held is not None:
            if held != text:
                raise StringInfoFormatError(f"{text!r} hashes to 0x{key:08X}, which already names {held!r}")
            continue
        queued = pending.get(key)
        if queued is not None:
            if queued != text:
                raise StringInfoFormatError(f"{text!r} and {queued!r} both hash to 0x{key:08X}")
            continue
        pending[key] = text
        row = build_stringinfo_row(text)
        if table.key_layout == "indexed":
            new_rows.append(row[:4] + struct.pack("<I", next_index) + row[8:])
            next_index += 1
        elif table.key_layout == "named":
            new_rows.append(bytes(4) + row[:4] + row[8:])
        else:
            new_rows.append(row)
    if not new_rows:
        return bytes(payload), bytes(header), tuple(keys)
    string_keys = ("",) * len(new_rows) if table.header_format == "indexed_3840" else None
    new_payload, new_header = _append_parsed_table_rows(payload, header, table, new_rows, string_keys=string_keys)
    return new_payload, new_header, tuple(keys)


__all__ = [
    "STRINGINFO_HASH_INIT",
    "StringInfoFormatError",
    "StringInfoRow",
    "append_stringinfo_strings",
    "build_stringinfo_row",
    "parse_stringinfo",
    "stringinfo_index",
    "stringinfo_key",
]
