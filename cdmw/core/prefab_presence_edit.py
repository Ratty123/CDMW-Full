"""Add or remove one fixed-width member of a stated pointee (presence-mask authoring).

A pointee read by its stated type serialises only the members its presence
mask selects (see :class:`cdmw.core.prefab_binary.PrefabPointeeLayout`). An
environment preset that omits ``WeatherConstant._precipitation`` inherits it;
adding it means:

* setting the member's bit in the pointee's mask (the mask width is fixed by
  the type, so the header never changes size);
* splicing the member's ``value_size`` bytes in exactly where declaration
  order puts them -- the empty span the walk recorded for the unselected
  member;
* moving everything after: every pointer is recomputed from its own new
  position (a pointer stores ``its offset + 4``), the trailing length field of
  every pointee that encloses the splice grows by the same count (including a
  group's closing length, which is its name pointee's field), and the data
  header's file size and blob length follow.

Removing is the inverse. Only inline members with a fixed width qualify
(``bool``, ``int``, ``float``, ``float2/3/4``); a pointer, string or
collection member is refused. So is any file the walk does not read
completely and unambiguously, any pointee whose length field the file does not
pin down, and a ``Color`` member no shipped preset stores.

Override (``True``) also removes a stored ``_check__<member>``. Every check
serialised in the 32 shipped presets stores ``00``, and the values that carry
one are generic defaults while the values a preset is evidently for carry none
(see :mod:`cdmw.core.environment_prefab`), so a stored ``00`` most likely
switches the value off. Override therefore writes the value-only shape, which
92 shipped values have; it never writes a check of ``01``. Inherited
(``False``) removes only the value, leaving a check-only or empty shape, both
of which ship. The reading is corpus-inferred and unproven in game.

The result is decoded again and checked by key: the member reads back
selected (or not) with the bytes given, every other value is unchanged, the
pointer count and the walk's reading are the same.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Mapping, Optional

from cdmw.core.environment_prefab import (
    CHECK_PREFIX,
    CHECK_STORED,
    PRESENCE_TYPES,
    EnvironmentPrefabError,
    EnvironmentPreset,
    check_value,
    read_environment_prefab,
    verify_environment,
)
from cdmw.core.prefab_binary import (
    INLINE_KINDS,
    READING_GROUP_LISTS,
    PrefabBinaryError,
    PrefabDocument,
    PrefabPointeeLayout,
    decode_prefab_binary,
    pointer_sites,
    walk_is_determined,
)
from cdmw.core.prefab_binary_edit import PrefabEditError, _patch_data_header, affected_length_fields
from cdmw.domain.archives.prefab_values import encode_value

#: Colour members of these types that some shipped preset stores. None does
#: (2026-11-24): their stored byte order is proven for Color as a type, but no
#: shipped preset shows one set, so adding one is refused rather than guessed.
SHIPPED_COLOR_MEMBERS: frozenset[tuple[str, str]] = frozenset()


class PrefabPresenceError(EnvironmentPrefabError):
    """A presence edit that cannot be made; the message is for the user."""


@dataclass(frozen=True, slots=True)
class PresenceChange:
    type_name: str
    member: str
    present: bool
    offset: int
    size: int


def _readable(data: bytes) -> PrefabDocument:
    try:
        document = decode_prefab_binary(data)
    except (PrefabBinaryError, ValueError, IndexError) as exc:
        raise PrefabPresenceError(f"The preset could not be read: {exc}") from exc
    if not document.walk_complete:
        raise PrefabPresenceError("This preset is only partly read, so nothing in it is added or removed.")
    if document.reading != READING_GROUP_LISTS:
        raise PrefabPresenceError("This preset was read by an older set of rules; values are not added to it.")
    if not walk_is_determined(data):
        raise PrefabPresenceError("This preset's layout cannot be decided from the file; nothing is added to it.")
    return document


def _layout(document: PrefabDocument, type_name: str, occurrence: int) -> PrefabPointeeLayout:
    layouts = sorted((item for item in document.pointee_layouts if item.type_name == type_name),
                     key=lambda item: item.start)
    if not 0 <= occurrence < len(layouts):
        raise PrefabPresenceError(f"This preset holds no {type_name}.")
    return layouts[occurrence]


def _splice(data: bytes, document: PrefabDocument, at: int, removed: int, inserted: bytes,
            mask_offset: int, mask: bytes) -> bytes:
    """``data`` with ``removed`` bytes at ``at`` replaced by ``inserted``, everything relocated."""

    delta = len(inserted) - removed
    end = at + removed
    sites = pointer_sites(data, document.blob_offset, document.blob_length)
    if any(at <= site < end for site in sites):
        raise PrefabPresenceError("A pointer lies inside the bytes being removed; refusing to splice.")
    if not mask_offset + len(mask) <= at:
        raise PrefabPresenceError("The pointee's mask does not precede its members; refusing to splice.")
    try:
        # A pointee encloses the splice when it starts before it and its length field is at or
        # after its end (a member added last sits right before its pointee's length field).
        enclosing = affected_length_fields(data, document, sites,
                                           lambda target, field_at: target <= at and field_at >= end)
    except PrefabEditError as exc:
        raise PrefabPresenceError(f"Refusing to add or remove a value here: {exc}") from exc
    for site, field_at in enclosing.items():
        if not (site + 4 <= at and field_at >= end):
            raise PrefabPresenceError(f"The pointee at 0x{site + 4:x} straddles the change; refusing to splice.")
    rebuilt = bytearray(data[:at] + inserted + data[end:])
    rebuilt[mask_offset:mask_offset + len(mask)] = mask
    for site in sites:
        moved = site + delta if site >= end else site
        struct.pack_into("<I", rebuilt, moved, moved + 4)
    for site, field_at in enclosing.items():
        moved_field = field_at + delta
        struct.pack_into("<I", rebuilt, moved_field, moved_field - (site + 4))
    try:
        _patch_data_header(rebuilt, document, delta)
    except PrefabEditError as exc:
        raise PrefabPresenceError(str(exc)) from exc
    return bytes(rebuilt)


def set_member_presence(
    data: bytes,
    type_name: str,
    member: str,
    raw: Optional[bytes],
    *,
    occurrence: int = 0,
) -> bytes:
    """Add ``member`` with the stored bytes ``raw`` (or remove it with ``raw=None``).

    Low level: ``raw`` is exactly the bytes to store. Refused unless the
    member is a fixed-width inline member of a stated pointee of ``type_name``
    and the file reads completely and unambiguously.
    """

    data = bytes(data)
    document = _readable(data)
    layout = _layout(document, type_name, occurrence)
    declared = next((item for item in document.types if item.type_name == type_name), None)
    if declared is None:
        raise PrefabPresenceError(f"This preset declares no {type_name}.")
    index = next((number for number, item in enumerate(declared.members) if item.name == member), -1)
    if index < 0:
        raise PrefabPresenceError(f"{type_name} has no member {member}.")
    spec = declared.members[index]
    if spec.flags not in INLINE_KINDS or spec.value_size <= 0:
        raise PrefabPresenceError(f"{member} is not a fixed-width value, so it is not added or removed here.")
    span = layout.members[index]
    if span.name != member:
        raise PrefabPresenceError(f"The walk recorded {span.name} where {member} was expected; refusing.")
    width = layout.mask_width
    mask_bytes = data[layout.mask_offset:layout.mask_offset + width]
    if int.from_bytes(mask_bytes, "little") != layout.mask:
        raise PrefabPresenceError("The pointee's mask is not where the walk read it; refusing.")
    if index >= 8 * width:
        raise PrefabPresenceError(f"{member} has no bit in this pointee's mask.")
    adding = raw is not None
    if adding == span.selected:
        return data
    if adding:
        raw = bytes(raw)
        if len(raw) != spec.value_size:
            raise PrefabPresenceError(f"{member} stores {spec.value_size} bytes, not {len(raw)}.")
        if span.start != span.end:
            raise PrefabPresenceError(f"The omitted {member} still has bytes in the file; refusing.")
        mask = (layout.mask | (1 << index)).to_bytes(width, "little")
        result = _splice(data, document, span.start, 0, raw, layout.mask_offset, mask)
    else:
        if span.end - span.start != spec.value_size:
            raise PrefabPresenceError(f"{member} does not hold {spec.value_size} bytes here; refusing.")
        mask = (layout.mask & ~(1 << index)).to_bytes(width, "little")
        result = _splice(data, document, span.start, spec.value_size, b"", layout.mask_offset, mask)
    _verify(result, data, document, type_name, occurrence, index, raw)
    return result


def _verify(result: bytes, original: bytes, before: PrefabDocument, type_name: str, occurrence: int,
            index: int, raw: Optional[bytes]) -> None:
    try:
        after = decode_prefab_binary(result)
    except PrefabBinaryError as exc:
        raise PrefabPresenceError(f"The edited preset does not read back: {exc}") from exc
    if not after.walk_complete or after.reading != READING_GROUP_LISTS:
        raise PrefabPresenceError("The edited preset no longer reads all the way through.")
    if not walk_is_determined(result):
        raise PrefabPresenceError("The edited preset's layout is no longer determined.")
    if len(after.pointers) != len(before.pointers):
        raise PrefabPresenceError("The edit changed how many pointers the preset holds.")
    if len(after.pointee_layouts) != len(before.pointee_layouts):
        raise PrefabPresenceError("The edit changed how many pointees the preset holds.")
    stated = struct.unpack_from("<I", result, after.blob_offset - 24)[0]
    if stated != len(result):
        raise PrefabPresenceError(f"The edited preset declares {stated} bytes but is {len(result)}.")
    layout = _layout(after, type_name, occurrence)
    span = layout.members[index]
    if raw is None:
        if span.selected or span.start != span.end:
            raise PrefabPresenceError("The removed value still reads back.")
        if len(result) >= len(original):
            raise PrefabPresenceError("Removing the value did not shorten the preset.")
    elif not span.selected or result[span.start:span.end] != raw:
        raise PrefabPresenceError("The added value does not read back as given.")


def _occurrence(key: str) -> tuple[str, int]:
    base, _, number = key.partition("#")
    return base, (int(number) - 1 if number.isdigit() else 0)


def apply_presence_changes(data: bytes, presence: Mapping[str, bool], values: Mapping[str, object]) -> bytes:
    """Override (``True``) or inherit (``False``) environment values by key; an added one takes ``values[key]``.

    Override adds the value when the preset omits it and removes a stored
    ``_check__`` companion, giving the value-only shape. Inherited removes the
    value. Each change is made and verified on its own, then the whole result
    is read again by key: added values read back as given, removed ones are
    inherited, switched-on ones carry no stored check, and every other value
    is unchanged.
    """

    data = bytes(data)
    before = read_environment_prefab(data)
    if before.state:
        raise PrefabPresenceError(f"This preset cannot be changed: {before.state}.")
    added: dict[str, object] = {}
    removed: set[str] = set()
    switched_on: set[str] = set()
    current = data
    for key, present in presence.items():
        field = before.field(str(key))
        if field is None:
            raise PrefabPresenceError(f"{key} is not a value this preset's types declare.")
        if field.owner_type not in PRESENCE_TYPES or not field.presence_editable:
            raise PrefabPresenceError(f"{key} cannot be added or removed (only {', '.join(sorted(PRESENCE_TYPES))}).")
        base, occurrence = _occurrence(field.key)
        if present and not field.present:
            if key not in values:
                raise PrefabPresenceError(f"Give {key} a value to add it.")
            if field.kind == "color" and (field.owner_type, field.member) not in SHIPPED_COLOR_MEMBERS:
                raise PrefabPresenceError(
                    f"No shipped preset stores {field.member}, so adding this colour is refused.")
            value = check_value(field.kind, values[key], field.key)
            try:
                raw = encode_value(field.value_type, b"\0" * field.size, value)
            except (TypeError, ValueError, OverflowError, struct.error) as exc:
                raise PrefabPresenceError(f"{key}: {exc}") from None
            current = set_member_presence(current, field.owner_type, field.member, raw, occurrence=occurrence)
            added[field.key] = value
        if present and field.check == CHECK_STORED:
            check = CHECK_PREFIX + field.member.lstrip("_")
            current = set_member_presence(current, field.owner_type, check, None, occurrence=occurrence)
            switched_on.add(field.key)
        elif not present and field.present:
            current = set_member_presence(current, field.owner_type, field.member, None, occurrence=occurrence)
            removed.add(field.key)
    if current == data:
        return data
    after = verify_environment(current, before, values=added, added=added, removed=removed)
    for key in switched_on | set(added):
        if after.field(key).check == CHECK_STORED:
            raise PrefabPresenceError(f"{key} still carries a stored check flag.")
    return current


def presence_preview(preset: EnvironmentPreset, presence: Mapping[str, bool]) -> tuple[str, ...]:
    """Why each requested presence change cannot be made (empty when all can), without writing."""

    problems = []
    for key, present in presence.items():
        field = preset.field(key)
        if field is None:
            problems.append(f"{key}: not declared")
        elif not field.presence_editable:
            problems.append(f"{key}: cannot be added or removed")
        elif present and not field.present and field.kind == "color" \
                and (field.owner_type, field.member) not in SHIPPED_COLOR_MEMBERS:
            problems.append(f"{key}: no shipped preset stores this colour")
    return tuple(problems)


__all__ = [
    "PrefabPresenceError",
    "PresenceChange",
    "SHIPPED_COLOR_MEMBERS",
    "apply_presence_changes",
    "presence_preview",
    "set_member_presence",
]
