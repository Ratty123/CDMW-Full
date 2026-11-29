"""Rewrite resource paths in a ``.prefab`` binary, relocating pointers exactly.

The blob stores absolute file offsets, so changing a string's byte length moves
every following byte and invalidates them. :mod:`cdmw.core.crimson_formats`
avoids the problem by refusing anything but same-length edits, and its
experimental resize path scans preserved bytes for u32s that happen to equal a
known string offset -- which guesses at pointers and rewrites any coincidental
match.

Here the pointers are *identified* rather than guessed. A u32 at blob-relative
``k`` is a pointer if and only if it stores ``blobOffset + k + 4``: it addresses
the byte immediately after itself. That identity also survives relocation --
after the edit a pointer's value is simply its own new offset plus four -- so
the fixups are arithmetic, not inference.

Three things need adjusting after a length change:

* each pointer field, recomputed from its own new position;
* each pointee's trailing length field, which records the pointee's byte count;
* the data header's file size and blob length.
"""

from __future__ import annotations

import hashlib
import struct
from bisect import bisect_right
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from cdmw.core.prefab_recovery import recover_pointee_strings
from cdmw.core.prefab_binary import (
    PrefabBinaryError,
    PrefabDocument,
    decode_prefab_binary,
    pointer_sites,
    walk_is_determined,
)

_POINTEE_SCAN = 8192


class PrefabEditError(PrefabBinaryError):
    """Raised when an edit cannot be applied safely."""


@dataclass(frozen=True, slots=True)
class PrefabPathEdit:
    """One resource path replacement, addressed by its byte offset."""

    offset: int
    old_text: str
    new_text: str


@dataclass(frozen=True, slots=True)
class PrefabRewriteResult:
    data: bytes
    edits: tuple[PrefabPathEdit, ...]
    byte_delta: int
    relocated_pointers: int
    proof_lines: tuple[str, ...]


def _length_field_candidates(
    data: bytes, target: int, limit: int, in_string: bytes
) -> list[int]:
    """Every position that could be this pointee's trailing length field."""
    end = min(len(data) - 4, target + limit)
    return [
        probe
        for probe in range(target + 4, end + 1)
        if struct.unpack_from("<I", data, probe)[0] == probe - target
        and not in_string[probe]
    ]


def _length_field_for(
    data: bytes, target: int, limit: int, in_string: bytes | None = None
) -> int:
    """Offset of the trailing length field for the pointee starting at ``target``.

    The field stores the pointee's byte count, so it is the position ``q``
    where the stored u32 equals ``q - target``.

    That test alone is not enough. Pointees nest, so the scan crosses string
    data on its way to the outer pointee's field, and a string's own u32 length
    prefix matches whenever the string happens to sit ``len(text)`` bytes from
    the pointee start. Taking the first match then patches the *string's* length
    prefix and leaves the real field stale -- corrupting the file. Measured on
    the shipped archives, that hit 63 of 1,371 prefabs.

    ``in_string`` marks every byte covered by a decoded string, prefix included.
    A length field cannot live inside string data, so those candidates are
    skipped and the scan continues to the genuine one.
    """
    # Start past the pointee's 4-byte head: it stores zero, which would match
    # the `q - target` test trivially at `q == target`.
    end = min(len(data) - 4, target + limit)
    for probe in range(target + 4, end + 1):
        if struct.unpack_from("<I", data, probe)[0] != probe - target:
            continue
        if in_string is not None and in_string[probe]:
            continue
        return probe
    raise PrefabEditError(f"no pointee length field after 0x{target:x}")


def _string_byte_mask(data: bytes, document: PrefabDocument) -> bytes:
    """One flag per byte: is this byte part of a decoded string?"""
    mask = bytearray(len(data))
    for item in document.all_strings():
        start = item.offset
        stop = min(len(data), start + 4 + len(item.text.encode("utf-8")))
        if 0 <= start < stop:
            mask[start:stop] = b"\x01" * (stop - start)
    return bytes(mask)


def _value_byte_mask(data: bytes, document: PrefabDocument) -> bytes:
    """One flag per byte: is this byte inside a decoded string or numeric/struct value?"""
    mask = bytearray(_string_byte_mask(data, document))
    for number in (*document.root_numbers, *(n for obj in document.objects for n in obj.numbers)):
        start = number.offset
        stop = min(len(data), start + len(number.raw))
        if 0 <= start < stop:
            mask[start:stop] = b"\x01" * (stop - start)
    return bytes(mask)


def _blob_pointer_sites(data: bytes, document: PrefabDocument) -> tuple[int, ...]:
    """Pointer sites in the blob, excluding coincidental matches inside decoded values."""
    if document.walk_complete:
        return tuple(pointer.site for pointer in document.pointers)
    in_value = _value_byte_mask(data, document)
    known = {site for site, _field in document.pointee_length_fields}
    return tuple(
        site
        for site in pointer_sites(data, document.blob_offset, document.blob_length)
        if site in known or not any(in_value[site : site + 4])
    )


def affected_length_fields(
    payload: bytes,
    document: PrefabDocument,
    sites: Sequence[int],
    affects: Callable[[int, int], bool],
) -> dict[int, int]:
    """``{pointer site: length field offset}`` for every pointee an edit affects.

    ``affects(target, field_at)`` says whether a pointee starting at ``target``
    whose length field sits at ``field_at`` is touched by the edit. It must only
    ever answer yes for a *larger* ``field_at``, never a smaller one, because a
    pointee whose field is not known is judged by its widest possible extent.

    A pointee's stored length is a distance, so it only needs rewriting when an
    edit lands *inside* that pointee. Every other field keeps its value: both of
    its endpoints shift by the same amount. Touching only what must change keeps
    the ambiguous ones (6.5% of pointees have more than one position satisfying
    the length test, and nothing in the file resolves which) out of the blast
    radius entirely.
    """
    # The walk read and validated each pointee's trailing length field, so its
    # position is known rather than searched for. Searching is what landed on a
    # nested string's own length prefix and corrupted files.
    known_fields = dict(document.pointee_length_fields)
    in_string = _string_byte_mask(payload, document)
    string_at = {item.offset: item for item in document.all_strings()}
    length_fields: dict[int, int] = {}
    for site in sites:
        target = site + 4
        derived_by_walk = known_fields.get(site)
        if derived_by_walk is not None:
            if affects(target, derived_by_walk):
                length_fields[site] = derived_by_walk
            continue
        # A pointee that opens with a decoded string has a *computable* field:
        # 4 bytes of head, then the string, then the length. No scan, so no
        # ambiguity -- and this is the shape every resource-path pointee takes,
        # which is exactly where edits land.
        held = string_at.get(target + 4)
        if held is not None:
            derived = target + 8 + len(held.text.encode("utf-8"))
            if (
                derived + 4 <= len(payload)
                and struct.unpack_from("<I", payload, derived)[0] == derived - target
            ):
                if affects(target, derived):
                    length_fields[site] = derived
                continue
        candidates = _length_field_candidates(payload, target, _POINTEE_SCAN, in_string)
        if not candidates:
            raise PrefabEditError(f"no pointee length field after 0x{target:x}")
        # Widest possible extent, so "unaffected" is never claimed too eagerly.
        if not affects(target, candidates[-1]):
            continue
        if len(candidates) > 1:
            raise PrefabEditError(
                f"The pointee at 0x{target:x} has {len(candidates)} possible length "
                "fields and the file does not say which; refusing to guess on an "
                "edit inside it."
            )
        length_fields[site] = candidates[0]
    return length_fields


def _shift_for(boundaries: Sequence[int], deltas: Sequence[int], offset: int) -> int:
    """Cumulative byte shift applied to everything at or before ``offset``."""
    index = bisect_right(boundaries, offset)
    return deltas[index - 1] if index else 0


def prefab_source_digest(data: bytes) -> str:
    """Fingerprint of the payload a caller decoded, for staleness checks."""
    return hashlib.sha256(bytes(data or b"")).hexdigest()


def plan_prefab_path_edits(
    document: PrefabDocument,
    replacements: Mapping[str, str] | Sequence[PrefabPathEdit],
) -> tuple[PrefabPathEdit, ...]:
    """Work out which bytes to replace.

    Two forms, and the difference matters:

    * a **sequence of** :class:`PrefabPathEdit` names one occurrence each, by
      byte offset, and every offset is checked against the decoded string that
      sits there. Use this when the caller is acting on specific rows. An
      empty ``new_text`` clears that string;
    * a **mapping** of old path to new path replaces *every* occurrence of that
      path in the file. That is the right default for retargeting a mesh, but
      it cannot express two different replacements for the same path, and it
      will change occurrences the caller never looked at. An empty value there
      means "leave it", never "clear it".
    """
    if not isinstance(replacements, Mapping):
        return _plan_from_occurrences(document, replacements)
    wanted = {
        str(old or "").replace("\\", "/").strip(): str(new or "").replace("\\", "/").strip()
        for old, new in dict(replacements or {}).items()
        if str(old or "").strip() and str(new or "").strip()
    }
    edits: list[PrefabPathEdit] = []
    for item in document.all_strings():
        current = item.text.replace("\\", "/").strip()
        replacement = wanted.get(current) or wanted.get(current.lstrip("/"))
        if not replacement or replacement == current:
            continue
        edits.append(PrefabPathEdit(offset=item.offset, old_text=item.text, new_text=replacement))
    edits.sort(key=lambda item: item.offset)
    return tuple(edits)


def _plan_from_occurrences(
    document: PrefabDocument, requested: Sequence[PrefabPathEdit]
) -> tuple[PrefabPathEdit, ...]:
    """Validate offset-addressed edits against what actually decoded there."""
    decoded = {item.offset: item.text for item in document.all_strings()}
    # A string that opens a pointee (every resource path does: 4 bytes of head,
    # then the string) cannot be emptied. A zero-length prefix there reads back
    # as "no string" followed by the pointee's length, so the rewrite would
    # fail its own read-back; the game's form for an empty reference is not
    # established, so the edit is refused before anything is written.
    pointee_openers = {pointer.target + 4 for pointer in document.pointers}
    edits: list[PrefabPathEdit] = []
    for edit in requested:
        found = decoded.get(edit.offset)
        if found is None:
            raise PrefabEditError(f"No decoded string sits at 0x{edit.offset:x}")
        if found != edit.old_text:
            raise PrefabEditError(
                f"String at 0x{edit.offset:x} is {found!r}, not {edit.old_text!r}; "
                "refusing to write over something the caller has not seen"
            )
        # An empty replacement clears the string: this form names each row the
        # caller acted on, so an empty one is a choice. The mapping form keeps
        # treating an empty value as "leave it".
        if not edit.new_text and found and edit.offset in pointee_openers:
            raise PrefabEditError(
                f"{found!r} is the path a reference points at, and a reference cannot be left "
                "without one. Type another path, or undo the row."
            )
        if edit.new_text != found:
            edits.append(edit)
    edits.sort(key=lambda item: item.offset)
    return tuple(edits)


def rewrite_prefab_paths_same_length(
    data: bytes,
    edits: Sequence[PrefabPathEdit],
) -> PrefabRewriteResult:
    """Replace paths with equal-length ones, without needing a complete walk.

    :func:`rewrite_prefab_paths` refuses a prefab the walk cannot finish,
    because relocating pointers needs the structure. A replacement of exactly
    the same byte length relocates nothing: no pointer moves, no pointee length
    changes, the data header's sizes are untouched, and every byte outside the
    replaced text keeps its offset. That is safe on any prefab whose pointer
    records can be read at all -- which is what
    :func:`recover_pointee_strings` establishes.

    Each edit is still checked against the text actually at its offset, and a
    different-length replacement is refused rather than quietly padded.
    """
    payload = bytearray(data or b"")
    document = decode_prefab_binary(bytes(payload))
    at_offset = {
        item.offset: item.text
        for item in recover_pointee_strings(
            bytes(payload), document.blob_offset, document.blob_length
        )
    }
    at_offset.update({item.offset: item.text for item in document.all_strings()})

    applied: list[PrefabPathEdit] = []
    for edit in edits:
        found = at_offset.get(edit.offset)
        if found is None:
            raise PrefabEditError(f"No string sits at 0x{edit.offset:x}")
        if found != edit.old_text:
            raise PrefabEditError(
                f"String at 0x{edit.offset:x} is {found!r}, not {edit.old_text!r}; "
                "refusing to write over something the caller has not seen"
            )
        old_bytes = edit.old_text.encode("utf-8")
        new_bytes = edit.new_text.encode("utf-8")
        if len(new_bytes) != len(old_bytes):
            raise PrefabEditError(
                f"This prefab is only partly readable, so a replacement has to be the "
                f"same length: {edit.old_text!r} is {len(old_bytes)} bytes and "
                f"{edit.new_text!r} is {len(new_bytes)}."
            )
        if new_bytes == old_bytes:
            continue
        text_at = edit.offset + 4
        if bytes(payload[text_at : text_at + len(old_bytes)]) != old_bytes:
            raise PrefabEditError(f"Bytes at 0x{text_at:x} are not what was read there")
        payload[text_at : text_at + len(new_bytes)] = new_bytes
        applied.append(edit)

    proof = [
        "Same-length replacement: no pointer, pointee length or header size changed, "
        "so nothing outside the replaced text moved.",
    ]
    proof.extend(f"{edit.old_text} -> {edit.new_text}" for edit in applied)
    return PrefabRewriteResult(
        data=bytes(payload),
        edits=tuple(applied),
        byte_delta=0,
        relocated_pointers=0,
        proof_lines=tuple(proof),
    )


def rewrite_prefab_paths(
    data: bytes,
    replacements: Mapping[str, str],
) -> PrefabRewriteResult:
    """Replace resource paths, relocating every pointer and length field.

    Unlike the same-length-only path, the replacement may be longer or shorter
    than the original.
    """
    payload = bytes(data or b"")
    document = decode_prefab_binary(payload)
    if not document.walk_complete:
        raise PrefabEditError(
            "Prefab did not decode completely, so edits would be unsafe: " + (document.walk_note or "unknown")
        )
    edits = plan_prefab_path_edits(document, replacements)
    if not edits:
        return PrefabRewriteResult(
            data=payload,
            edits=(),
            byte_delta=0,
            relocated_pointers=0,
            proof_lines=("No matching resource paths; payload returned unchanged.",),
        )

    sites = _blob_pointer_sites(payload, document)
    edit_positions = [edit.offset for edit in edits]
    length_fields = affected_length_fields(
        payload,
        document,
        sites,
        lambda target, field_at: any(
            target <= position < field_at + 4 for position in edit_positions
        ),
    )

    # Build the edited bytes and record where each edit shifts what follows.
    out = bytearray()
    cursor = 0
    boundaries: list[int] = []
    running: list[int] = []
    total = 0
    for edit in edits:
        encoded_old = edit.old_text.encode("utf-8")
        encoded_new = edit.new_text.encode("utf-8")
        # PrefabString.offset addresses the u32 length prefix, not the text.
        prefix_at = edit.offset
        if prefix_at < 0 or prefix_at + 4 + len(encoded_old) > len(payload):
            raise PrefabEditError(f"edit at 0x{edit.offset:x} lies outside the payload")
        stored = struct.unpack_from("<I", payload, prefix_at)[0]
        if stored != len(encoded_old):
            raise PrefabEditError(
                f"length prefix at 0x{prefix_at:x} is {stored}, expected {len(encoded_old)}"
            )
        out += payload[cursor:prefix_at]
        out += struct.pack("<I", len(encoded_new))
        out += encoded_new
        cursor = prefix_at + 4 + len(encoded_old)
        total += len(encoded_new) - len(encoded_old)
        boundaries.append(cursor)
        running.append(total)
    out += payload[cursor:]
    rebuilt = bytearray(out)

    # Pointers address the byte just past themselves, so each one is simply
    # recomputed from its relocated position.
    for site in sites:
        moved = site + _shift_for(boundaries, running, site)
        struct.pack_into("<I", rebuilt, moved, moved + 4)
    # Each pointee's trailing length field records its own distance from the
    # pointee start; both ends may have moved independently.
    for site, field_at in length_fields.items():
        target = site + 4
        moved_target = target + _shift_for(boundaries, running, target)
        moved_field = field_at + _shift_for(boundaries, running, field_at)
        struct.pack_into("<I", rebuilt, moved_field, moved_field - moved_target)

    _patch_data_header(rebuilt, document, total)
    _verify_rewrite(bytes(rebuilt), payload, document, edits, len(sites))

    proof = [
        "Pointers are identified by the exact test value == offset + 4, not by scanning for "
        "u32s that happen to match a string offset.",
        f"Relocated {len(sites)} pointer(s) and {len(length_fields)} pointee length field(s).",
    ]
    proof.extend(f"{edit.old_text} -> {edit.new_text}" for edit in edits)
    return PrefabRewriteResult(
        data=bytes(rebuilt),
        edits=edits,
        byte_delta=total,
        relocated_pointers=len(sites),
        proof_lines=tuple(proof),
    )


def _every_replacement_is_the_same_length(replacements: Mapping[str, str]) -> bool:
    """Whether every path swap keeps its byte count, so nothing after it moves."""

    for old, new in dict(replacements or {}).items():
        if len(str(old or "").encode("utf-8")) != len(str(new or "").encode("utf-8")):
            return False
    return True


def rewrite_prefab_paths_any_length(
    data: bytes,
    replacements: Mapping[str, str],
) -> PrefabRewriteResult:
    """Retarget resource paths, choosing the rewriter the prefab can bear.

    A prefab whose walk completes and is determined takes the full rewriter, so the
    new path may be any length. One the walk cannot finish, or cannot finish
    unambiguously, still accepts a replacement of exactly the same byte length
    through the same-length path, which relocates nothing. A different-length
    replacement on such a prefab is refused with a message that says which of the
    two conditions failed, rather than being padded or truncated to fit.

    This is what a cloned model family needs: the two Wolf's Fang prefabs decode
    completely, so a longer or shorter stem is fine there, and a prefab that does
    not decode still gets a same-length stem when the caller can supply one.
    """
    payload = bytes(data or b"")
    document = decode_prefab_binary(payload)
    if document.walk_complete and walk_is_determined(payload):
        try:
            return rewrite_prefab_paths(payload, replacements)
        except PrefabEditError:
            # The relocating path refuses rather than guess at a pointee whose length
            # field the file does not pin down. A replacement of exactly the same byte
            # length moves nothing, so no length field is the answer to anything and the
            # refusal does not apply: the same-length path below writes the text in place.
            # This is what a cloned stem looks like (`cd_phm_01_sword_0054_04` becomes
            # `..._9054_04`), and it is how the Cigar family's sheathed prefabs, whose
            # root pointee has two candidate length fields, get retargeted at all.
            if not _every_replacement_is_the_same_length(replacements):
                raise

    same_length: list[PrefabPathEdit] = []
    strings = {
        item.offset: item.text
        for item in recover_pointee_strings(payload, document.blob_offset, document.blob_length)
    }
    strings.update({item.offset: item.text for item in document.all_strings()})
    wanted = {
        str(old or "").replace("\\", "/").strip(): str(new or "").replace("\\", "/").strip()
        for old, new in dict(replacements or {}).items()
        if str(old or "").strip() and str(new or "").strip()
    }
    for offset in sorted(strings):
        text = strings[offset]
        current = text.replace("\\", "/").strip()
        replacement = wanted.get(current) or wanted.get(current.lstrip("/"))
        if not replacement or replacement == current:
            continue
        if len(replacement.encode("utf-8")) != len(text.encode("utf-8")):
            reason = (
                "its walk does not complete" if not document.walk_complete else "its walk is not determined"
            )
            raise PrefabEditError(
                f"{text!r} -> {replacement!r} changes the byte length, and this prefab only takes "
                f"same-length replacements because {reason}"
                + (f" ({document.walk_note})" if document.walk_note else "")
            )
        same_length.append(PrefabPathEdit(offset=offset, old_text=text, new_text=replacement))
    if not same_length:
        return PrefabRewriteResult(
            data=payload,
            edits=(),
            byte_delta=0,
            relocated_pointers=0,
            proof_lines=("No matching resource paths; payload returned unchanged.",),
        )
    return rewrite_prefab_paths_same_length(payload, same_length)


def _verify_rewrite(
    rebuilt: bytes,
    original: bytes,
    before: PrefabDocument,
    edits: Sequence[PrefabPathEdit],
    pointer_count: int,
) -> None:
    """Read the rewritten file back and refuse it if anything is off.

    These checks lived only in the fuzz harness, which is the wrong place: a
    harness proves the cases it runs, while this refuses the case in front of
    the user. The 63 corruptions an earlier length-field bug produced all
    re-decoded as garbage, so this would have stopped every one of them before
    a mod was written.

    Deliberately shares no arithmetic with the rewrite. A first attempt located
    the expected strings with ``_shift_for`` -- the writer's own shift table --
    and consequently agreed with the writer even when the writer was wrong:
    zeroing that table produced a broken file the check happily passed. Nothing
    here computes a position. The strings are compared as an ordered sequence
    of text, which is a property of the result alone.
    """
    try:
        after = decode_prefab_binary(rebuilt)
    except PrefabBinaryError as exc:
        raise PrefabEditError(f"The rewritten prefab does not read back: {exc}") from exc
    if not after.walk_complete:
        raise PrefabEditError(
            f"The rewritten prefab no longer reads all the way through: {after.walk_note}"
        )

    replaced = {edit.offset: edit.new_text for edit in edits}
    expected = [replaced.get(item.offset, item.text) for item in before.all_strings()]
    found = [item.text for item in after.all_strings()]
    if found != expected:
        differing = next(
            (a, b) for a, b in zip(expected + [None], found + [None]) if a != b
        )
        raise PrefabEditError(
            f"The rewritten prefab reads back {differing[1]!r} where {differing[0]!r} was expected"
        )

    if len(_blob_pointer_sites(rebuilt, after)) != pointer_count:
        raise PrefabEditError("Rewriting changed how many pointers the file contains")
    stated = struct.unpack_from("<I", rebuilt, after.blob_offset - 24)[0]
    if stated != len(rebuilt):
        raise PrefabEditError(
            f"The rewritten prefab declares {stated} bytes but is {len(rebuilt)}"
        )
    if len(rebuilt) != len(original) + sum(
        len(edit.new_text.encode("utf-8")) - len(edit.old_text.encode("utf-8"))
        for edit in edits
    ):
        raise PrefabEditError("The rewritten prefab is not the size the edits imply")


def _split_placement_request(request: object) -> tuple[bytes | None, bytes]:
    """Accept either ``new`` alone or ``(expected_old, new)``.

    Bare bytes are the older, unverified form: nothing is checked beyond the
    offset existing and the size matching.
    """
    if isinstance(request, (bytes, bytearray, memoryview)):
        return None, bytes(request)
    if isinstance(request, Sequence) and len(request) == 2:
        expected_old, new_raw = request
        return bytes(expected_old), bytes(new_raw)
    raise PrefabEditError(
        "A placement replacement must be bytes, or an (expected_old, new) pair"
    )


@dataclass(frozen=True, slots=True)
class PrefabPlacementEdit:
    """One transform replacement, addressed by its byte offset."""

    offset: int
    old_raw: bytes
    new_raw: bytes


def rewrite_prefab_placements(
    data: bytes,
    replacements: Mapping[int, bytes] | Mapping[int, tuple[bytes, bytes]],
    *,
    source_digest: str | None = None,
) -> PrefabRewriteResult:
    """Write transforms back in place, keyed by byte offset.

    Transforms are fixed size, so nothing moves and no pointer needs
    relocating -- this is strictly safer than a path edit.

    Each value may be either the replacement bytes alone, or a
    ``(expected_old, new)`` pair. Pass the pair: it is the only form that can
    detect a stale offset. An earlier version claimed to check "the bytes
    currently at that offset", but it decoded the very payload it then compared
    against, so the comparison could never fail. Only the caller knows what it
    read, so only the caller can say what it expects to still be there.

    ``source_digest`` is :func:`prefab_source_digest` of the payload the caller
    decoded. Supplying it rejects the whole batch if the file has changed
    underneath, rather than catching it one offset at a time.
    """
    payload = bytearray(data or b"")
    if source_digest is not None and prefab_source_digest(bytes(payload)) != source_digest:
        raise PrefabEditError(
            "This prefab has changed since it was read; reopen it before saving."
        )
    document = decode_prefab_binary(bytes(payload))
    if not document.walk_complete:
        raise PrefabEditError(
            "Prefab did not decode completely, so edits would be unsafe: "
            + (document.walk_note or "unknown")
        )
    known = {
        number.offset: number
        for source in (document.root_numbers, *(obj.numbers for obj in document.objects))
        for number in source
    }
    edits: list[PrefabPlacementEdit] = []
    for offset, request in dict(replacements or {}).items():
        expected_old, new_raw = _split_placement_request(request)
        at = int(offset)
        number = known.get(at)
        if number is not None and len(new_raw) == len(number.raw):
            current = number.raw
        else:
            # One element of a fixed-size array, such as a Transform[]: the
            # array is a decoded value, and the element sits whole inside it.
            # Its first element shares the array's offset, so width decides.
            current = _array_element_at(known.values(), at, len(new_raw))
            if current is None and number is not None:
                current = number.raw  # reported below as a width mismatch
            if current is None:
                raise PrefabEditError(f"No decoded value sits at 0x{at:x}")
        if len(new_raw) != len(current):
            raise PrefabEditError(
                f"Value at 0x{at:x} is {len(current)} byte(s); replacement is {len(new_raw)}"
            )
        if expected_old is not None and bytes(expected_old) != current:
            raise PrefabEditError(
                f"Value at 0x{at:x} is not what was read there; refusing to write"
            )
        if bytes(new_raw) == current:
            continue
        edits.append(PrefabPlacementEdit(offset=at, old_raw=current, new_raw=bytes(new_raw)))
    for edit in edits:
        payload[edit.offset : edit.offset + len(edit.new_raw)] = edit.new_raw
    proof = [
        "Transforms are fixed size, so nothing moved and no pointer needed relocating.",
        f"Rewrote {len(edits)} value(s) in place.",
    ]
    return PrefabRewriteResult(
        data=bytes(payload),
        edits=(),
        byte_delta=0,
        relocated_pointers=0,
        proof_lines=tuple(proof),
    )


def _array_element_at(numbers, offset: int, size: int) -> bytes | None:
    """The ``size`` bytes at ``offset`` when they are one whole element of an array value.

    Only a member declared as an array (``X[]``) qualifies, and only at a
    multiple of ``size`` from its start, so a write can never straddle two
    elements or land in a scalar.
    """
    if size <= 0:
        return None
    for number in numbers:
        if not str(number.type_name).endswith("[]") or len(number.raw) % size:
            continue
        start = offset - number.offset
        if 0 <= start and start + size <= len(number.raw) and start % size == 0:
            return bytes(number.raw[start : start + size])
    return None


def _patch_data_header(rebuilt: bytearray, document: PrefabDocument, delta: int) -> None:
    """Update the declared file size and blob length after a resize."""
    header_at = document.blob_offset - 28
    if header_at < 0 or document.blob_offset > len(rebuilt):
        raise PrefabEditError("data header lies outside the payload")
    struct.pack_into("<I", rebuilt, header_at + 4, len(rebuilt))
    struct.pack_into("<I", rebuilt, header_at + 20, document.blob_offset)
    struct.pack_into("<I", rebuilt, header_at + 24, document.blob_length + delta)


def rename_nested_prefab_types(data: bytes, replacements: Mapping[str, str]) -> bytes:
    """Point child prefab instances at other prefab files of the same path length.

    A child prefab is a *type* named by its path in the type table, not a resource
    string, so the path rewriters above do not reach it. Each typedef's name is
    replaced in place; a replacement of another byte length would move the blob and
    every absolute pointer in it, so it is refused. Every occurrence of the name's
    length-prefixed text before the blob (the typedef and any string-pool copy) is
    replaced, and the result must decode with the same objects and walk.
    """
    payload = bytes(data or b"")
    document = decode_prefab_binary(payload)
    wanted: dict[str, str] = {}
    for old, new in dict(replacements or {}).items():
        old_text, new_text = str(old or ""), str(new or "")
        if not old_text or not new_text or old_text == new_text:
            continue
        if len(old_text.encode("utf-8")) != len(new_text.encode("utf-8")):
            raise PrefabEditError(f"{old_text!r} -> {new_text!r} changes the type name's length.")
        wanted[old_text] = new_text
    if not wanted:
        return payload
    names = {item.type_name for item in document.types if item.is_nested_prefab}
    lowered = {name.lower(): name for name in names}
    rebuilt = bytearray(payload)
    renamed: dict[str, str] = {}
    for old, new in wanted.items():
        actual = old if old in names else lowered.get(old.lower())
        if actual is None:
            raise PrefabEditError(f"The prefab has no child prefab {old!r}.")
        renamed[actual] = new
        pattern = struct.pack("<I", len(actual.encode("utf-8"))) + actual.encode("utf-8")
        replacement = pattern[:4] + new.encode("utf-8")
        start, hits = 0, 0
        while True:
            at = payload.find(pattern, start, document.blob_offset)
            if at < 0:
                break
            rebuilt[at:at + len(pattern)] = replacement
            hits += 1
            start = at + len(pattern)
        if not hits:
            raise PrefabEditError(f"{actual!r} is not stored where its typedef says.")
    result = bytes(rebuilt)
    check = decode_prefab_binary(result)
    expected = sorted(renamed.get(name, name) for name in names)
    if (len(check.objects) != len(document.objects) or check.walk_complete != document.walk_complete
            or sorted(item.type_name for item in check.types if item.is_nested_prefab) != expected):
        raise PrefabEditError("The renamed prefab does not decode like the original.")
    return result


__all__ = [
    "PrefabEditError",
    "PrefabPlacementEdit",
    "rewrite_prefab_placements",
    "PrefabPathEdit",
    "PrefabRewriteResult",
    "plan_prefab_path_edits",
    "rewrite_prefab_paths",
    "rename_nested_prefab_types",
]
