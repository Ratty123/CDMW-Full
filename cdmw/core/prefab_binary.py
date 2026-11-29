"""Structural decoder for Crimson Desert ``.prefab`` binaries.

Unlike :mod:`cdmw.core.crimson_formats`, which recovers length-prefixed strings
and preserves every other byte opaquely, this module parses the format's own
grammar. A ``.prefab`` is self-describing: it carries a type table naming every
member and its byte size, followed by a heap of pointer-addressed object
records.

::

    file    := header typedef*N pool datahdr(28) blob
    header  := u16 magic=0xFFFF, u16 version, u16 ?, [u32 id, u32 id if v4],
               u32 revision, u16 N
    typedef := u32 len, TypeName, u16 memberCount, member*memberCount
    member  := u32 len, _name, u32 len, TypeName,
               u16 flags, u16 valueSize, u16 attrFlags, u16 extra
    pool    := u32 count, (u32 len, string)*count        -- revision >= 14
    datahdr := u32 instanceCount, u32 fileSize, u32 ?, u64 ffff..,
               u32 blobOffset, u32 blobLength

    blob    := u16 tag(=2), u48 rootPresenceMask, rootMembers   -- ends exactly
    group   := elementHeader nameRecord componentMembers u32 closeLength
               -- closeLength: bytes since the name pointer, the whole object;
               -- an unselected list member is the byte 01 (or, in a nested
               -- prefab instance, a full collection: u8 0, u32 count, ...)
    header  := u16 maskWidth, mask (maskWidth bytes, little-endian),
               u16 componentTypeIndex, u8 override
               -- width 0: a memberless type; width is the stated type's
               -- member count in bytes, up to 13 (ScenePostProcessing, 103);
               -- the index passes 255 in files declaring more types
    pointer := [u8 1 for kind 5] header, u64 owner, u32 selfOffset,
               pointee(N), u32 N
    pointee := u16 z (0|1), u16 0, the stated type's members by the
               header's mask (a path type: [u32 len, string])
    array   := u8 0, u32 count, values | u8 1    -- numeric, attr 0x1000
    name    := pointer -> (u16 z (0|1), u16 count, [u16 0, u32 len, name])
    objects := u8 0, u32 count, preamble, element*count | u8 1
               -- kind 7 by pointer and kind 6 by value read alike; an
               -- element is a group; revisions 13 and 14 write no kind
               -- byte or empty byte, only the count
    preamble:= u8 withIds (not in revision 13), u32, u32, u32 n
               (-1 for none), n*u64 keys, [n*u32 if withIds]
               -- usually n is 0 (13 bytes); withIds puts a u32 index
               -- after each element's owner field

``override`` and ``z`` are the fields :mod:`cdmw.core.effect_binary` names the
same way. Over the shipped prefabs they are set only inside a nested prefab
instance's overrides: a ``CustomAttributeSplineComponent`` header says
``override`` 1, and its ``SplineObject3D`` pointee, ``SplineDecalPointData``
and ``SplineDecalVolumeData`` elements and ``CustomAttributeLayoutContainer``
pointees carry ``z`` 1 (791 records in 46 files, 2026-11-21). Read as a fixed
0 they stopped all 46 walks. An overridden pointee's header ends with
``override`` 1 too (a ``DecalComponent._decalInfo`` with only ``_tintColor``
set), which stopped 58 more.

Measured over the installed game's 51,178 prefabs (2026-11-21), these rules
read 51,178 to the end, against 50,910 before them.

The type table is flat -- nested types are appended after the referencing
type's complete member list, not inlined -- and the string pool is
variable-length, so the data header is not at a fixed offset.

``selfOffset`` values are absolute file offsets. A u32 at blob-relative ``k``
is a pointer if and only if it equals ``blobOffset + k + 4``, which makes
pointer relocation exact rather than heuristic.

Other formats use this same container: ``.parg``, ``.pasg`` and ``.pcg`` all
decode their header, type table and string pool here without modification.

## Cross-checking the schema against the XML form

The reflection system has a second serialisation, written by files carrying
``ReflectObjectXMLData``: ``.spline``, ``.spline2d``, ``.pas``, ``.mi``, ``.pma``.
Six types appear on both sides -- ``SplinePoint``, ``SplinePoint3D``,
``SplineObject3D``, ``SplineDataInstance``, ``SplineData`` and
``ResourceReferencePath_ITexture`` -- and 177 shipped ``.prefab`` files carry the
3D spline types, so the two forms can be read against each other.

Each side supplies what the other lacks. The XML gives semantics and values
(``_position="1.000000 0.000000 0.000000"``, ``_thickness="0.050000"``) and no
layout; the binary type table gives declaration order, declared type and byte
size and no meaning. Together they establish, for instance, that
``SplinePoint3D._position`` is a ``float3`` of 12 bytes while ``_scale`` is a
single ``float`` -- which the XML alone would have got wrong, since it omits
``_scale`` entirely, and the binary alone would not have explained.

``.technique`` cannot be used for this. It is a shader-pipeline declaration
(``Category``, ``Technique``, ``PipelineBinding``) sharing no type with any
binary; it pairs with the ``.padxil`` shader cache instead.
"""

from __future__ import annotations

import struct
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Iterator, Mapping, Sequence

# Re-exported: callers have always imported PrefabCollection from here, and the
# split is about file size rather than about the interface.
from cdmw.core.prefab_collection_spans import PrefabCollection, over_declared
from cdmw.core.prefab_blob_tail import closes_blob as _closes_blob
from cdmw.core.prefab_blob_tail import pointee_starts as _pointee_starts

MAGIC = 0xFFFF
SUPPORTED_VERSIONS = (3, 4)
STRING_POOL_MIN_REVISION = 14

# Member ``flags`` values, i.e. how a member's value is serialised.
#
# Surveyed over 1,482 reflection files (600 .prefab, 750 .parg, 92 .pcg, 40 .pasg).
# The counts and the declared types below are what the corpus actually contains, and
# the pairing 4:5 :: 6:7 -- singular then collection, by value then by pointer -- is
# what makes the two unhandled kinds legible:
#
#   kind  count   value_size   declared types                       handled here
#      0  49,538  4/1/16/12    bool, float, uint, uint32            yes, inline
#      1  12,451  1            staticstringA, IndexedStringA, ...    yes, string
#      2  10,114  1/4          enums (SplineDataType, ...)           yes, inline
#      3   1,313  2/12/1/16    uint16, float3, uint8                 yes, inline
#      4   2,628  8            ReflectObject                         yes, pointer-ish
#      5   1,998  8            ReflectObjectPtr                      yes, pointer
#      6      94  0            ReflectObject      <- by-value collection, prefabs only
#      7   6,193  0            ReflectObjectPtr                      yes, collection
#      8       4  32           OnTriggerBreak                        no
#     10       6  1            staticstringA                         no
#
# Kind 6 is the only thing standing between this decoder and all 92 shipped ``.pcg``
# convex-hull files. Treating it exactly like kind 7 clears the "unsupported member
# kind" error but then leaves the walk short by 255-10,848 bytes, so its elements are
# laid out differently from a pointer collection's -- which is the next thing to work
# out, and is a smaller question than it was before the survey. In a ``.prefab`` the
# group-list reading does read it as kind 7 (``SplineDecalComponent._pointDatas``):
# there every element is a group closing on its own length field, which checks it.
KIND_INLINE = 0x0000
KIND_STRING = 0x0001
KIND_ENUM = 0x0002
KIND_INLINE_12 = 0x0003
KIND_OBJECT = 0x0004
KIND_POINTER = 0x0005
#: By-value object collection. Read as a pointer collection by the group-list
#: reading of a prefab; the other readings refuse it.
KIND_OBJECT_COLLECTION = 0x0006
KIND_COLLECTION = 0x0007
KIND_STRING_COLLECTION = 0x000A

POINTER_KINDS = frozenset({KIND_OBJECT, KIND_POINTER})
INLINE_KINDS = frozenset({KIND_INLINE, KIND_ENUM, KIND_INLINE_12})
COLLECTION_KINDS = frozenset({KIND_OBJECT_COLLECTION, KIND_COLLECTION})

NULL_OWNER = 0xFFFFFFFFFFFFFFFF
_MAX_STRING = 4096
_MAX_MEMBERS = 1024
_MAX_TYPES = 4096
_MAX_COUNT = 4096
_FOOTER_SEARCH = 17
#: Member ``extra`` bit of an indexed object list (``SocketComponent._socketList``):
#: after a non-zero count comes a 13-byte reference (``01``, u32, eight zero bytes),
#: and each element carries an authored u32 index after its owner field (a prop
#: may number its socket lists 0, 1, 2 or restart each at 0). Measured on the
#: shipped revision-15 prefabs, 2026-10-31.
_INDEXED_OBJECT_LIST = 0x100
_MAX_NAMES = 8
#: The u16 opening a pointee or name record: 0, or 1 on an object a nested
#: prefab instance overrides (see the module docstring).
_RECORD_Z = (0, 1)
#: Element header widths read without further proof. Wider ones are read only
#: when the stated type needs exactly that many mask bytes: 6 for a 43-member
#: SplineDecalComponent, 13 for the 103 members of ScenePostProcessing.
_HEADER_WIDTHS = (1, 2, 3, 4)
_MAX_MASK_BYTES = 32
_MAX_PREAMBLE_KEYS = 100_000
_MAX_DEPTH = 32
_MAX_GROUPS = 100_000
_MARKER_SEARCH = 512

#: The readings decode_prefab_binary can return, newest first. Element spans
#: and object offsets differ between the first and the other two: a group's
#: unselected lists and closing length field belong to its own element in the
#: first, and open the next element in the others.
READING_GROUP_LISTS = "group-lists"
READING_STATED_LAYOUTS = "stated-layouts"
READING_EARLIER = "earlier"


class PrefabBinaryError(ValueError):
    """Raised when a payload does not match the known prefab grammar."""


@dataclass(frozen=True, slots=True)
class PrefabMember:
    """One declared member of a prefab type."""

    name: str
    type_name: str
    flags: int
    value_size: int
    attr_flags: int
    extra: int

    @property
    def is_pointer(self) -> bool:
        return self.flags in POINTER_KINDS

    @property
    def is_string(self) -> bool:
        return self.flags == KIND_STRING

    @property
    def is_collection(self) -> bool:
        return self.flags == KIND_COLLECTION

    @property
    def kind_label(self) -> str:
        if self.flags == KIND_STRING:
            return "text"
        if self.flags in POINTER_KINDS:
            return "reference"
        if self.flags == KIND_COLLECTION:
            return "list"
        if self.flags == KIND_ENUM:
            return "enum"
        return "value"


@dataclass(frozen=True, slots=True)
class PrefabType:
    """A declared type and its members, in serialisation order."""

    type_name: str
    members: tuple[PrefabMember, ...]
    offset: int

    @property
    def is_nested_prefab(self) -> bool:
        """True when this "type" is really a reference to another prefab."""
        return self.type_name.startswith("/")


@dataclass(frozen=True, slots=True)
class PrefabString:
    """A string stored in the blob, with the byte span that holds it."""

    text: str
    offset: int
    length: int

    @property
    def end(self) -> int:
        return self.offset + self.length


@dataclass(frozen=True, slots=True)
class PrefabNumber:
    """One inline numeric value, with the byte span that holds it.

    ``offset`` is absolute, so a fixed-size value can be written straight back
    without moving anything around it.
    """

    name: str
    type_name: str
    raw: bytes
    offset: int

    @property
    def end(self) -> int:
        return self.offset + len(self.raw)


@dataclass(frozen=True, slots=True)
class PrefabObject:
    """One scene object recovered from the heap."""

    index: int
    name: str
    component_type: str
    member_names: tuple[str, ...]
    resources: tuple[PrefabString, ...]
    texts: tuple[PrefabString, ...]
    values: tuple[tuple[str, PrefabString], ...]
    numbers: tuple[PrefabNumber, ...]
    parent: int
    #: ``"stated"`` when the file named this object's component type, and
    #: ``"inferred"`` when the walk had to work it out from declaration order.
    #: An inferred object can be entirely wrong while still looking complete.
    type_source: str = "stated"
    #: Absolute file offset where this object's group starts, or ``-1`` for one
    #: recovered without a span. It matches the ``start`` of the collection
    #: element that holds it, which is what lets a caller point at a *row* and
    #: have the resizer find the element behind it.
    offset: int = -1

    @property
    def type_is_inferred(self) -> bool:
        return self.type_source != "stated"


@dataclass(frozen=True, slots=True)
class PrefabPointer:
    """A pointer record. ``site`` is the absolute offset of the offset field."""

    site: int
    owner: int
    target: int


@dataclass(frozen=True, slots=True)
class PrefabPointeeMember:
    """One member of a pointee read by its stated type, with the bytes it took.

    ``start`` and ``end`` are absolute. A selected member's span holds its
    value (an inline number, a string, or a nested pointer record with its
    pointee); an unselected one is usually empty, or the single empty-list
    byte an unselected list leaves.
    """

    index: int
    name: str
    selected: bool
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class PrefabPointeeLayout:
    """A pointee the walk read by its stated type, and where its parts are.

    Everything an editor needs to set or clear one member's presence bit and
    splice that member's bytes: the header (``u16 width`` at
    ``header_offset``, the mask at ``mask_offset``), the pointee's first byte
    after the pointer record (``start``, the ``u16 z`` field), each member's
    span in declaration order, and the trailing length field. All offsets are
    absolute. Recorded by the walk, not searched for.
    """

    site: int
    type_name: str
    type_index: int
    header_offset: int
    mask_width: int
    mask_offset: int
    mask: int
    start: int
    length_field: int
    members: tuple[PrefabPointeeMember, ...]

    def member(self, name: str) -> PrefabPointeeMember | None:
        for item in self.members:
            if item.name == name:
                return item
        return None


@dataclass(frozen=True, slots=True)
class PrefabDocument:
    """A decoded prefab."""

    version: int
    revision: int
    types: tuple[PrefabType, ...]
    string_pool: tuple[str, ...]
    blob_offset: int
    blob_length: int
    root_type: str
    root_members: tuple[str, ...]
    objects: tuple[PrefabObject, ...]
    root_resources: tuple[PrefabString, ...]
    root_texts: tuple[PrefabString, ...]
    root_values: tuple[tuple[str, PrefabString], ...]
    root_numbers: tuple[PrefabNumber, ...]
    pointers: tuple[PrefabPointer, ...]
    walk_complete: bool
    walk_note: str
    byte_length: int
    #: ``(pointer site, offset of that pointee's trailing length field)``, as
    #: read by the walk rather than searched for. The field records the
    #: pointee's byte count, and a search for "a u32 equal to its own distance
    #: from the pointee start" can land on a nested string's length prefix
    #: instead -- which corrupted 63 of 1,371 shipped prefabs before this
    #: existed. The walk consumes and validates the real one, so it knows.
    pointee_length_fields: tuple[tuple[int, int], ...] = ()
    #: Absolute file offset where the walk stopped, or ``-1`` when it finished.
    #: "Cannot follow this structure" is not a report anyone can act on; where
    #: it happened, and how far in, is.
    walk_stop_offset: int = -1
    #: Every collection the walk read, outermost first. Empty on a walk that
    #: failed before reaching one.
    collections: tuple[PrefabCollection, ...] = ()
    #: Which reading produced this document (``READING_*``). Object offsets and
    #: element spans depend on it; string and value offsets do not.
    reading: str = ""
    #: Every pointee read by its stated type, in the order the walk finished
    #: them (inner pointees before the pointee that holds them).
    pointee_layouts: tuple[PrefabPointeeLayout, ...] = ()

    def owner_layout(self, offset: int) -> PrefabPointeeLayout | None:
        """The innermost stated pointee whose bytes hold ``offset``, if any."""
        best: PrefabPointeeLayout | None = None
        for layout in self.pointee_layouts:
            if layout.start <= offset < layout.length_field and (
                best is None or layout.start >= best.start
            ):
                best = layout
        return best

    @property
    def walk_progress(self) -> float:
        """How much of the data section the walk got through, 0.0 to 1.0."""
        if self.walk_complete:
            return 1.0
        if self.walk_stop_offset < 0 or self.blob_length <= 0:
            return 0.0
        return max(0.0, min(1.0, (self.walk_stop_offset - self.blob_offset) / self.blob_length))

    @property
    def inferred_objects(self) -> tuple[PrefabObject, ...]:
        """Objects whose component type was worked out rather than read.

        A completed walk is not the same as a correct one: these decoded
        cleanly but their identity is a guess, so nothing should present them
        with the same confidence as the rest.
        """
        return tuple(item for item in self.objects if item.type_is_inferred)

    @property
    def component_types(self) -> tuple[PrefabType, ...]:
        return tuple(
            item
            for item in self.types
            if item.type_name != self.root_type
            and not item.type_name.startswith("ResourceReferencePath")
            and not item.is_nested_prefab
        )

    def resource_strings(self) -> tuple[PrefabString, ...]:
        """Every resource path in the file, root-level ones included."""
        seen: dict[int, PrefabString] = {item.offset: item for item in self.root_resources}
        for obj in self.objects:
            for item in obj.resources:
                seen[item.offset] = item
        return tuple(seen[key] for key in sorted(seen))

    def all_strings(self) -> tuple[PrefabString, ...]:
        """Resource paths plus free text (socket names, tags)."""
        seen: dict[int, PrefabString] = {
            item.offset: item for item in self.root_resources + self.root_texts
        }
        for obj in self.objects:
            for item in tuple(obj.resources) + tuple(obj.texts):
                seen[item.offset] = item
        return tuple(seen[key] for key in sorted(seen))


class _Reader:
    __slots__ = ("data", "pos")

    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.data = data
        self.pos = pos

    def u16(self) -> int:
        if self.pos + 2 > len(self.data):
            raise PrefabBinaryError(f"u16 past end at 0x{self.pos:x}")
        value = struct.unpack_from("<H", self.data, self.pos)[0]
        self.pos += 2
        return value

    def u32(self) -> int:
        if self.pos + 4 > len(self.data):
            raise PrefabBinaryError(f"u32 past end at 0x{self.pos:x}")
        value = struct.unpack_from("<I", self.data, self.pos)[0]
        self.pos += 4
        return value

    def text(self, limit: int = _MAX_STRING) -> str:
        start = self.pos
        length = self.u32()
        if length > limit or self.pos + length > len(self.data):
            raise PrefabBinaryError(f"bad string length {length} at 0x{start:x}")
        raw = self.data[self.pos : self.pos + length]
        self.pos += length
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PrefabBinaryError(f"non-utf8 string at 0x{start:x}") from exc


def _read_types(reader: _Reader, count: int) -> tuple[PrefabType, ...]:
    types: list[PrefabType] = []
    for _ in range(count):
        offset = reader.pos
        type_name = reader.text(limit=256)
        if not type_name or type_name.startswith("_"):
            raise PrefabBinaryError(f"bad type name {type_name!r} at 0x{offset:x}")
        member_count = reader.u16()
        if member_count > _MAX_MEMBERS:
            raise PrefabBinaryError(f"implausible member count {member_count} for {type_name}")
        members: list[PrefabMember] = []
        for _index in range(member_count):
            member_offset = reader.pos
            name = reader.text(limit=256)
            if not name.startswith("_"):
                raise PrefabBinaryError(f"member {name!r} at 0x{member_offset:x} lacks leading underscore")
            member_type = reader.text(limit=256)
            if not member_type or member_type.startswith("_"):
                raise PrefabBinaryError(f"bad member type {member_type!r} at 0x{member_offset:x}")
            members.append(
                PrefabMember(
                    name=name,
                    type_name=member_type,
                    flags=reader.u16(),
                    value_size=reader.u16(),
                    attr_flags=reader.u16(),
                    extra=reader.u16(),
                )
            )
        types.append(PrefabType(type_name=type_name, members=tuple(members), offset=offset))
    return tuple(types)


_TYPE_CACHE = OrderedDict()
_TYPE_CACHE_LOCK = threading.Lock()
_TYPE_CACHE_LIMIT = 32
_TYPE_CACHE_SCHEMA_BYTES = 256 * 1024


def _read_cached_types(reader: _Reader, count: int) -> tuple[PrefabType, ...]:
    """Reuse immutable descriptors only when the complete schema bytes match."""
    start = reader.pos
    scan = _Reader(reader.data, start)
    try:
        for _ in range(count):
            length = scan.u32()
            if length > 256 or scan.pos + length > len(scan.data):
                raise PrefabBinaryError("invalid schema span")
            scan.pos += length
            members = scan.u16()
            if members > _MAX_MEMBERS:
                raise PrefabBinaryError("invalid member count")
            for _ in range(members):
                for _ in range(2):
                    length = scan.u32()
                    if length > 256 or scan.pos + length > len(scan.data):
                        raise PrefabBinaryError("invalid schema span")
                    scan.pos += length
                if scan.pos + 8 > len(scan.data):
                    raise PrefabBinaryError("invalid member span")
                scan.pos += 8
    except PrefabBinaryError:
        return _read_types(reader, count)
    if scan.pos - start > _TYPE_CACHE_SCHEMA_BYTES:
        return _read_types(reader, count)
    key = (start, count, reader.data[start:scan.pos])
    with _TYPE_CACHE_LOCK:
        cached = _TYPE_CACHE.get(key)
        if cached is not None:
            _TYPE_CACHE.move_to_end(key)
            reader.pos = scan.pos
            return cached
    types = _read_types(reader, count)
    with _TYPE_CACHE_LOCK:
        _TYPE_CACHE[key] = types
        _TYPE_CACHE.move_to_end(key)
        while len(_TYPE_CACHE) > _TYPE_CACHE_LIMIT:
            _TYPE_CACHE.popitem(last=False)
    return types


@dataclass(slots=True)
class _Header:
    version: int
    revision: int
    types: tuple[PrefabType, ...]
    string_pool: tuple[str, ...]
    blob_offset: int
    blob_length: int
    declared_size: int


def _read_header(data: bytes) -> _Header:
    reader = _Reader(data)
    magic = reader.u16()
    if magic != MAGIC:
        raise PrefabBinaryError(f"unexpected magic 0x{magic:04x}")
    version = reader.u16()
    if version not in SUPPORTED_VERSIONS:
        raise PrefabBinaryError(f"unsupported prefab version {version}")
    reader.u16()
    if version == 4:
        # Version 4 inserts 8 bytes before the revision field. Two independent
        # u32s, not one value, and measurably *not* a checksum of the file: six
        # bodies in the corpus are byte-identical yet carry different values
        # here. No byte-range or string hash tried reproduces either half, and
        # no prefab body references another's value, so it reads as an
        # authoring-time identifier. Both rewriters preserve it untouched,
        # which this evidence says is right -- the engine cannot be validating
        # it against content that does not determine it.
        reader.pos = 14
    revision = reader.u32()
    type_count = reader.u16()
    if not 0 < type_count <= _MAX_TYPES:
        raise PrefabBinaryError(f"implausible type count {type_count}")

    types = _read_cached_types(reader, type_count)

    pool: list[str] = []
    if revision >= STRING_POOL_MIN_REVISION:
        pool_count = reader.u32()
        if pool_count > 100_000:
            raise PrefabBinaryError(f"implausible string pool count {pool_count}")
        pool = [reader.text(limit=1024) for _ in range(pool_count)]

    if reader.pos + 28 > len(data):
        raise PrefabBinaryError("truncated data header")
    _instances, declared_size, _unknown = struct.unpack_from("<III", data, reader.pos)
    blob_offset, blob_length = struct.unpack_from("<II", data, reader.pos + 20)
    return _Header(
        version=version,
        revision=revision,
        types=types,
        string_pool=tuple(pool),
        blob_offset=blob_offset,
        blob_length=blob_length,
        declared_size=declared_size,
    )


def read_reflect_header(data: bytes) -> _Header:
    """The container's header: version, type table, string pool and blob span.

    For the other formats that share this reflection serialisation and walk their
    blob by their own grammar; :mod:`cdmw.core.effect_binary` reads ``.pae`` and
    ``.paem`` this way after stripping their ``PARC`` wrapper.
    """

    return _read_header(data)


def pointer_sites(data: bytes, blob_offset: int, blob_length: int) -> tuple[int, ...]:
    """Absolute offsets of every pointer field in the blob.

    A u32 at blob-relative ``k`` is a pointer exactly when it stores
    ``blob_offset + k + 4`` -- it addresses the byte just past itself. This is
    an identity, not a heuristic, so relocation never has to guess.
    """
    sites: list[int] = []
    for local in range(max(0, blob_length - 3)):
        absolute = blob_offset + local
        if struct.unpack_from("<I", data, absolute)[0] == absolute + 4:
            sites.append(absolute)
    return tuple(sites)


class _BlobCursor:
    """Cursor over the data blob, in blob-relative coordinates."""

    __slots__ = (
        "blob", "base", "pos", "type_table", "used_types", "pointee_fields",
        "stopped_at", "collections", "wide_on_multiples", "_starts",
        "plain_counts",
        "revision",
        "indexed_element",
        "stated_layouts",
        "group_lists",
        "name_start",
        "departed",
        "pointee_layouts",
        "header_span",
        "walked_pointers",
    )

    def __init__(
        self,
        blob: bytes,
        base: int,
        type_table: Sequence[PrefabType] = (),
        wide_on_multiples: bool = False,
        revision: int = 14,
        stated_layouts: bool = True,
        group_lists: bool = False,
    ) -> None:
        self.blob = blob
        # Read a group's unselected lists by their kind byte and consume the
        # length field that closes its name pointee, so an element ends where
        # its own bytes do (see _walk_group). Only with stated_layouts; the
        # fallback in decode_prefab_binary reads without it when it fails.
        self.group_lists = group_lists
        # Where the name pointee of the group being read starts; set by
        # _read_name_record.
        self.name_start = -1
        # Read pointees by their stated type, numeric arrays by their kind
        # byte, and memberless or narrower element headers. Cleared only by the
        # fallback in decode_prefab_binary, which keeps the reading this
        # decoder gave before those rules for a file they do not complete.
        self.stated_layouts = stated_layouts
        # Set when one of those rules read something the earlier reading would
        # have read differently, so the fallback knows a second reading could
        # differ at all.
        self.departed = False
        # See _read_collection_count: read a count that is a multiple of 256 as
        # the wide form. Set by the retry in decode_prefab_binary, never here.
        self.wide_on_multiples = wide_on_multiples
        self.base = base
        self.pos = 0
        self.plain_counts = bool(type_table and type_table[0].type_name == "ParameterizedMotionSpace")
        self.revision = revision
        self.type_table = tuple(type_table)
        # site -> offset of that pointee's trailing length field. The walk
        # reads and validates that field, so its position is known exactly;
        # an editor that has to search for it instead can land on a string's
        # own length prefix by coincidence.
        self.pointee_fields: dict[int, int] = {}
        # Stated pointees as read (PrefabPointeeLayout), and the header of the
        # last one _pointee_header accepted: (absolute width offset, width).
        self.pointee_layouts: list[PrefabPointeeLayout] = []
        self.header_span: tuple[int, int] = (-1, 0)
        self.walked_pointers: list[int] = []
        self.stopped_at = -1
        # Collections in the order they were read, with their element spans.
        self.collections: list[PrefabCollection] = []
        self._starts: frozenset[int] | None = None
        # Types already claimed by a group, so an unstated one can take the
        # next declared type instead of guessing by size.
        self.used_types: set[str] = set()
        # Set by an indexed object list for the element about to be read: its
        # owner field is followed by a u32 index before the name pointer.
        self.indexed_element = False

    def take(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.blob):
            raise PrefabBinaryError(f"blob read of {count} past end at 0x{self.pos:x}")
        raw = self.blob[self.pos : self.pos + count]
        self.pos += count
        return raw

    def u16(self) -> int:
        return struct.unpack("<H", self.take(2))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def text(self) -> PrefabString:
        offset = self.pos
        length = self.u32()
        if length > _MAX_STRING:
            raise PrefabBinaryError(f"blob string length {length} at 0x{offset:x}")
        raw = self.take(length)
        return PrefabString(
            text=raw.decode("utf-8", "replace"),
            offset=self.base + offset,
            length=length,
        )

    def at_length_field(self) -> bool:
        """Is the u32 at the cursor a pointee length field (see prefab_blob_tail)?

        A group's pointee closes with one, which the walk leaves unread; before
        a collection header that is read in place, they have to be consumed.
        """
        if self.pos + 4 > len(self.blob):
            return False
        if self._starts is None:
            self._starts = _pointee_starts(self.blob, self.base)
        value = struct.unpack_from("<I", self.blob, self.pos)[0]
        return 0 < value <= self.pos and (self.pos - value) in self._starts

    def closes_here(self, at: int) -> bool:
        """Is the rest of the blob an unread close rather than data?"""
        if self._starts is None:
            self._starts = _pointee_starts(self.blob, self.base)
        return _closes_blob(self.blob, at, self._starts)

    def at_pointer(self) -> bool:
        """True when the cursor sits on a pointer record's owner field."""
        if self.pos + 12 > len(self.blob):
            return False
        return struct.unpack_from("<I", self.blob, self.pos + 8)[0] == self.base + self.pos + 12


@dataclass(slots=True)
class _Collected:
    resources: list[PrefabString] = field(default_factory=list)
    texts: list[PrefabString] = field(default_factory=list)
    # Each recovered string paired with the member it came from, in order.
    ordered: list[tuple[str, PrefabString]] = field(default_factory=list)
    numbers: list[PrefabNumber] = field(default_factory=list)


def _header_tail(blob: bytes, owner_at: int) -> bool:
    """Is the byte before ``owner_at`` a header's ``override`` (0 or 1)?

    ``override`` is 1 on an object a nested prefab instance overrides (a
    ``DecalComponent``'s ``_decalInfo`` with only ``_tintColor`` set, say), 0
    everywhere else. The u16 type index before it is checked by its caller.
    """
    return blob[owner_at - 1] in (0, 1)


def _type_at(blob: bytes, at: int) -> int:
    """The u16 type index of a header whose mask ends at ``at``.

    Read as one byte it was right only while a file declared at most 256
    types; ``cd_spot_desert_tradevillage_01_04.prefab`` declares more, and
    its elements of type 258 and up read as type 2, 3, ... with a stray byte.
    """
    return struct.unpack_from("<H", blob, at)[0]


def _pointee_header(cursor: _BlobCursor, flags: int) -> tuple[int, int] | None:
    """Read a pointer member's stated header, when the cursor is on one.

    The pointee opens with the element header a group carries -- ``u16 width,
    mask, u16 typeIndex, u8 override`` -- then the owner field. A ``ReflectObjectPtr``
    (kind 5) puts a presence byte of 1 before it; a by-value ``ReflectObject``
    (kind 4) does not. Over the completed walks every resource pointee is
    ``01 00 01 03 00 00`` or its empty form ``01 00 00 02 00 00``, a one-member
    path type with its one bit set or clear; the ``01`` that often precedes it
    is the component's ``_isEnable``. Returns ``(mask, type_index)`` and leaves
    the cursor on the owner field, or ``None`` and leaves it where it was.
    """
    at = cursor.pos
    blob = cursor.blob
    if flags == KIND_POINTER:
        if at >= len(blob) or blob[at] != 1:
            return None
        at += 1
    if at + 2 > len(blob):
        return None
    width = struct.unpack_from("<H", blob, at)[0]
    if (
        width not in _HEADER_WIDTHS
        and not (width == 0 and _memberless(cursor, at))
        and not _wide_header(cursor, at, width)
    ):
        return None
    owner_at = at + 2 + width + 3
    if owner_at + 12 > len(blob) or not _header_tail(blob, owner_at):
        return None
    if struct.unpack_from("<I", blob, owner_at + 8)[0] != cursor.base + owner_at + 12:
        return None
    mask = int.from_bytes(blob[at + 2 : at + 2 + width], "little")
    type_index = _type_at(blob, at + 2 + width)
    cursor.pos = owner_at
    cursor.header_span = (cursor.base + at, width)
    return mask, type_index


#: Declared type of the text member that holds an asset path.
_PATH_TEXT = "NormalizedPathA"


def _is_path_type(item: PrefabType) -> bool:
    """A pointee type the walk reads as a recovered path: one text member."""
    return len(item.members) == 1 and item.members[0].flags == KIND_STRING


def _read_pointer(
    cursor: _BlobCursor,
    into: _Collected,
    member_name: str = "",
    group_reader=None,
    flags: int = KIND_OBJECT,
) -> None:
    """Consume a pointer record and its inline pointee.

    Records are closed by a short footer whose width follows the component
    family (7 bytes for SkinnedMeshComponent, 6 for MeshComponent), so the
    cursor resynchronises onto the next pointer rather than assuming a width.

    When the header states a pointee type that is not a path (a spline
    component's ``_splineObject`` is a whole ``SplineObject3D``), its members
    are read by that type's mask, exactly as a group's are. The pointee's
    closing length field then checks the reading: a wrong layout cannot land
    on a u32 equal to its own distance from the pointee start except by
    coincidence.
    """
    stated = _pointee_header(cursor, flags) if cursor.stated_layouts else None
    # The closing length fields of the objects just read come first, as they
    # do before a collection header; three deep they outrun the footer search.
    # So do the owner's unselected lists, each the single byte 01 (see
    # _skip_unselected): an AudioComponent reaches _audioEvent past three.
    mark = cursor.pos
    for _ in range(_FOOTER_SEARCH * 4 if cursor.stated_layouts else 0):
        if stated is not None:
            break
        if cursor.at_length_field():
            cursor.take(4)
        elif cursor.blob[cursor.pos:cursor.pos + 1] == b"\x01":
            cursor.take(1)
        else:
            break
        stated = _pointee_header(cursor, flags)
    if stated is None:
        cursor.pos = mark
    elif cursor.pos - mark >= _FOOTER_SEARCH:
        # An owner field further than the earlier reading's search reaches.
        cursor.departed = True
    pointee_type: PrefabType | None = None
    if stated is not None:
        mask, type_index = stated
        declared_types = cursor.type_table
        if 0 <= type_index < len(declared_types):
            candidate = declared_types[type_index]
            if not _is_path_type(candidate) and mask.bit_length() <= len(candidate.members):
                pointee_type = candidate
                cursor.departed = True
    else:
        for _ in range(_FOOTER_SEARCH):
            if cursor.at_pointer():
                break
            cursor.take(1)
        else:
            raise PrefabBinaryError(f"no pointer record near 0x{cursor.pos:x}")
    cursor.take(8)  # owner
    site = cursor.base + cursor.pos
    target = cursor.u32()
    if target != cursor.base + cursor.pos:
        raise PrefabBinaryError(f"pointer at 0x{cursor.pos:x} is not self-relative")
    cursor.walked_pointers.append(site)
    start = cursor.pos
    if cursor.u16() not in _RECORD_Z or cursor.u16() != 0:
        raise PrefabBinaryError(f"unexpected pointee header at 0x{start:x}")
    if pointee_type is not None:
        mask = stated[0]
        header_at, header_width = cursor.header_span
        spans: list[PrefabPointeeMember] = []
        # A pointee holding nothing but one string is what the path reading
        # took for a path, and recorded as a resource (a DecalComponent's
        # _decalInfo with only _textureFilename set, a .dds). Keep it one.
        lone_string = mask.bit_count() == 1 and pointee_type.members[mask.bit_length() - 1].flags == KIND_STRING
        for index, member in enumerate(pointee_type.members):
            member_at = cursor.base + cursor.pos
            if not (mask >> index) & 1:
                _skip_unselected(cursor, member)
                spans.append(PrefabPointeeMember(index, member.name, False, member_at, cursor.base + cursor.pos))
                continue
            elif member.flags == KIND_STRING and (member.type_name == _PATH_TEXT or lone_string):
                # A path, recorded as the path reading records one: a
                # ResourceReferencePath_SkinnedMesh carries _isFacialBlendShape
                # after its _path, so it reads here, and its path must stay a
                # resource the rewriter and the asset checks can see.
                recovered = cursor.text()
                into.resources.append(recovered)
                into.ordered.append((member_name, recovered))
            else:
                _read_member(cursor, member, into, group_reader, pointee_type.type_name)
            spans.append(PrefabPointeeMember(index, member.name, True, member_at, cursor.base + cursor.pos))
        # Groups nested inside close with their own length fields, which the
        # walk leaves unread. Each names its own pointee, so none can be
        # mistaken for this one's.
        while (
            cursor.pos + 4 <= len(cursor.blob)
            and struct.unpack_from("<I", cursor.blob, cursor.pos)[0] != cursor.pos - start
            and cursor.at_length_field()
        ):
            cursor.take(4)
        field_at = cursor.base + cursor.pos
        declared = cursor.u32()
        actual = cursor.pos - start - 4
        if declared != actual:
            raise PrefabBinaryError(
                f"{pointee_type.type_name} pointee length {declared} != {actual}"
            )
        cursor.pointee_fields[site] = field_at
        cursor.pointee_layouts.append(PrefabPointeeLayout(
            site=site,
            type_name=pointee_type.type_name,
            type_index=stated[1],
            header_offset=header_at,
            mask_width=header_width,
            mask_offset=header_at + 2,
            mask=mask,
            start=cursor.base + start,
            length_field=field_at,
            members=tuple(spans),
        ))
        return
    # A populated pointee carries a length-prefixed path. The trailing length
    # equals the bytes consumed since ``start``, which disambiguates an empty
    # pointee from a path whose length happens to match.
    if cursor.pos + 4 <= len(cursor.blob):
        probe = struct.unpack_from("<I", cursor.blob, cursor.pos)[0]
        consumed = cursor.pos - start
        if probe != consumed and 0 < probe <= _MAX_STRING and cursor.pos + 4 + probe <= len(cursor.blob):
            recovered = cursor.text()
            into.resources.append(recovered)
            into.ordered.append((member_name, recovered))
    field_at = cursor.base + cursor.pos
    declared = cursor.u32()
    actual = cursor.pos - start - 4
    if declared != actual:
        raise PrefabBinaryError(f"pointee length {declared} != {actual}")
    cursor.pointee_fields[site] = field_at


def _describe_cursor(cursor: _BlobCursor) -> str:
    """What is actually at the cursor, for an error a reader can act on.

    Chasing "collection count 1867710464 (kind 98)" leads to enumerating kind
    bytes, and there is no enumeration: the rejected kinds are scattered and
    the bytes are usually a length-prefixed string. The walk is misaligned, and
    the message should say so rather than describe a field that is not there.
    """
    blob = cursor.blob
    if cursor.pos + 4 > len(blob):
        return "the end of the data"
    # Probe a small window: the cursor is usually a byte or two short of a real
    # record, and saying by how much is the part worth reporting.
    for skew in range(0, 8):
        at = cursor.pos + skew
        if at + 8 > len(blob):
            break
        if int.from_bytes(blob[at : at + 8], "little") == NULL_OWNER:
            return f"an owner field {skew} byte(s) further on" if skew else "an owner field"
        length = struct.unpack_from("<I", blob, at)[0]
        if not 0 < length <= _MAX_STRING or at + 4 + length > len(blob):
            continue
        try:
            text = blob[at + 4 : at + 4 + length].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if not text.isprintable():
            continue
        where = f" starting {skew} byte(s) further on" if skew else ""
        return f"a {length}-byte string ({text[:28]!r}){where}"
    return "bytes " + blob[cursor.pos : cursor.pos + 6].hex(" ")


#: The collection-count reader ``walk_is_determined`` substitutes while it probes a
#: file, visible only to the probing thread. It used to replace the module
#: function itself, which any other thread decoding a prefab at the same time
#: (New Item planning runs on a worker) would have picked up.
_COUNT_READER = threading.local()


def _count_for(cursor: _BlobCursor) -> int:
    reader = getattr(_COUNT_READER, "reader", None)
    return reader(cursor) if reader is not None else _read_collection_count(cursor)


def _read_collection_count(cursor: _BlobCursor) -> int:
    """Read a collection's element count.

    The header is a one-byte kind followed by a u32 count, except that some
    collections (``_childSceneObjects`` and friends) carry an extra byte
    between the two. The count is small, so an implausible read means the
    wider form.

    That test misses the wide headers whose extra byte is zero: reading four
    bytes one early then yields the true count shifted up a byte, which is still
    under the plausibility ceiling and is taken. The tell is that it is a
    *multiple of 256*, and over 1,949 collections in completed walks no correct
    narrow count was ever a multiple of 256 -- so the signal is unambiguous
    where it appears. It is not sufficient on its own, though: one file carries
    the signal at a header where neither reading matches the elements that
    follow, and forcing the wide form there costs the whole walk. So this only
    obeys ``wide_on_multiples`` when the caller asks, and
    :func:`decode_prefab_binary` asks only as a retry it keeps if it comes out
    better.
    """
    if cursor.plain_counts:
        count = _motion_array_count(cursor)
        if count > _MAX_COUNT:
            raise PrefabBinaryError(f"motion collection count {count} exceeds {_MAX_COUNT}")
        return count
    if cursor.group_lists and cursor.revision < 15:
        # Revision 13 and 14 write no kind byte, only the count (as the
        # revision-14 .pcg files do).
        count = cursor.u32()
        if count > _MAX_COUNT:
            raise PrefabBinaryError(f"expected a collection here but found count {count}")
        return count
    kind = cursor.take(1)[0]
    if cursor.pos + 4 > len(cursor.blob):
        raise PrefabBinaryError("truncated collection header")
    count = struct.unpack_from("<I", cursor.blob, cursor.pos)[0]
    if cursor.group_lists:
        # The wide header was the empty list before it: once a group reads its
        # unselected lists, every one of the 503,518 headers in the completed
        # walks is the kind byte 00 and a u32 count, so there is no width to
        # choose and nothing for the retry below or walk_is_determined to flip.
        if kind != 0 or count > _MAX_COUNT:
            raise PrefabBinaryError(
                f"expected a collection here but found {_describe_cursor(cursor)} "
                f"(read count {count}, kind {kind})"
            )
        cursor.take(4)
        return count
    if (
        cursor.wide_on_multiples
        and count
        and count % 256 == 0
        and cursor.pos + 5 <= len(cursor.blob)
        and struct.unpack_from("<I", cursor.blob, cursor.pos + 1)[0] == count >> 8
    ):
        cursor.take(5)
        return count >> 8
    if count > _MAX_COUNT and cursor.pos + 5 <= len(cursor.blob):
        wider = struct.unpack_from("<I", cursor.blob, cursor.pos + 1)[0]
        if wider <= _MAX_COUNT:
            cursor.take(5)
            return wider
    if count > _MAX_COUNT:
        # Naming the kind byte invites an enumeration that does not exist. The
        # real fault is that the cursor is not where a collection header is.
        raise PrefabBinaryError(
            f"expected a collection here but found {_describe_cursor(cursor)} "
            f"(read count {count}, kind {kind})"
        )
    cursor.take(4)
    return count


def _string_list_count(cursor: _BlobCursor, member: PrefabMember) -> int:
    """A selected string list's count, read like a numeric array's: kind byte, then u32.

    ``00`` and a count, or ``01`` alone for an empty list. Read as a bare u32,
    ``00 02 00 00 00`` came out as 512 strings, and the first "string length"
    was the real count's second byte onward; that stopped 165 trigger prefabs
    (``TriggerEventHandler_GamePlayTriggerInfo``, ``TriggerEventItem``).
    """
    kind = cursor.take(1)[0]
    if kind == 1:
        return 0
    if kind != 0:
        raise PrefabBinaryError(f"string array {member.name} opens with kind {kind}, not 0 or 1")
    return cursor.u32()


def _motion_array_count(cursor: _BlobCursor) -> int:
    if cursor.revision >= 15:
        kind = cursor.take(1)[0]
        if kind == 1:
            return 0
        if kind != 0:
            raise PrefabBinaryError(f"unsupported motion array header {kind}")
    return cursor.u32()


def _read_member(
    cursor: _BlobCursor,
    member: PrefabMember,
    into: _Collected,
    group_reader,
    owner_type: str = "",
) -> None:
    flags = member.flags
    if flags == KIND_ENUM and member.extra == 4:
        recovered = cursor.text()
        into.texts.append(recovered)
        into.ordered.append((member.name, recovered))
        return
    if flags == KIND_STRING_COLLECTION:
        if cursor.plain_counts:
            count = _motion_array_count(cursor)
        elif cursor.group_lists:
            count = _string_list_count(cursor, member)
        else:
            count = cursor.u32()
        if count > _MAX_COUNT:
            raise PrefabBinaryError(f"string array {member.name} has {count} elements")
        for _ in range(count):
            recovered = cursor.text()
            into.texts.append(recovered)
            into.ordered.append((member.name, recovered))
        return
    if flags == KIND_INLINE_12 and member.attr_flags & 0x1000:
        if cursor.plain_counts:
            count = _motion_array_count(cursor)
        elif not cursor.stated_layouts:
            count = cursor.u32()
        else:
            cursor.departed = True
            # Laid out like an object collection's header: the closing length
            # fields of whatever group came before, then a kind byte -- 0 and
            # a u32 count, or 1 alone for an empty array, as in a motion file.
            # ``MeshGroupInfo._transforms`` reads 199 transforms where a bare
            # u32 read 50,944, and an empty ``SplineObject3D._linkPosition``
            # is the single byte 01 before its object's length field.
            while cursor.blob[cursor.pos:cursor.pos + 1] not in (b"\x00", b"\x01") and cursor.at_length_field():
                cursor.take(4)
            kind = cursor.take(1)[0]
            if kind == 1:
                return
            if kind != 0:
                raise PrefabBinaryError(
                    f"numeric array {member.name} opens with kind {kind}, not 0 or 1"
                )
            count = cursor.u32()
        if count > _MAX_COUNT or member.value_size <= 0:
            raise PrefabBinaryError(f"invalid numeric array {member.name}: {count} elements")
        start = cursor.pos
        raw = cursor.take(count * member.value_size)
        into.numbers.append(PrefabNumber(member.name, member.type_name + "[]", raw, cursor.base + start))
        return
    if flags in INLINE_KINDS:
        start = cursor.pos
        raw = cursor.take(member.value_size)
        if member.value_size:
            into.numbers.append(
                PrefabNumber(
                    name=member.name,
                    type_name=member.type_name,
                    raw=bytes(raw),
                    offset=cursor.base + start,
                )
            )
        return
    if flags == KIND_STRING:
        recovered = cursor.text()
        into.texts.append(recovered)
        into.ordered.append((member.name, recovered))
        return
    if flags in POINTER_KINDS:
        _read_pointer(cursor, into, member.name, group_reader, flags)
        return
    if flags == KIND_COLLECTION or (flags == KIND_OBJECT_COLLECTION and cursor.group_lists):
        # A by-value object list (kind 6, a SplineDecalComponent's _pointDatas
        # and _volumeDatas) is laid out as a pointer list is under the
        # group-list rules: kind byte, count, the 13-byte preamble, then each
        # element as a group with its own header, record and closing length
        # field. Measured over the shipped prefabs, 2026-11-21. The earlier
        # readings still refuse it: they are the fallback, and a .pcg's kind 6
        # members do not read this way.
        # The closing length fields of the group just read (a socket list's last
        # element and its SocketComponent, say). A header's kind byte is 0.
        while not cursor.plain_counts and cursor.blob[cursor.pos:cursor.pos + 1] != b"\x00" and cursor.at_length_field():
            cursor.take(4)
        header_at = cursor.pos
        count = _count_for(cursor)
        header_width = cursor.pos - header_at
        if cursor.plain_counts and (count or cursor.revision < 15):
            # Object-list serialization retains its reference header even when empty.
            reference = cursor.take(13)
            if reference[0] != 0:
                raise PrefabBinaryError(f"invalid motion object-list reference on {member.name}")
        indexed = bool(member.extra & _INDEXED_OBJECT_LIST) and not cursor.plain_counts
        preamble_keys = 0
        if cursor.group_lists and not cursor.plain_counts:
            # Even an empty list has one when it was written with the kind
            # byte 00: a nested instance's _childSceneObjects holding no
            # children can still list 78 keys.
            indexed, preamble_keys = _read_list_preamble(cursor, member)
        elif indexed and count:
            reference = cursor.take(13)
            if reference[0] != 1 or any(reference[5:]):
                raise PrefabBinaryError(f"invalid indexed object-list reference on {member.name}")
        # Reserve the slot before reading the elements, so nested collections
        # land after their parent rather than before it. Ordering matters to a
        # caller resolving "which collection contains this offset".
        slot = len(cursor.collections)
        cursor.collections.append(
            PrefabCollection(
                member_name=member.name,
                owner_type=owner_type,
                header_offset=cursor.base + header_at,
                header_width=header_width,
                count=count,
            )
        )
        spans: list[tuple[int, int]] = []
        for _ in range(count):
            mark = cursor.pos
            cursor.indexed_element = indexed
            try:
                group_reader(cursor)
            except PrefabBinaryError:
                # The declared count outruns the data on files that are
                # otherwise complete. When what is left is only the trailer
                # run, the collection has ended rather than broken. Not under
                # the group-list rules: 6,519 completed walks over-declared
                # before them and none of the 52,947 they complete does, so a
                # count they cannot fill is a misreading, and the file goes to
                # the previous reading instead.
                if not cursor.plain_counts and not cursor.group_lists and cursor.closes_here(mark):
                    cursor.pos = mark
                    break
                raise
            spans.append((cursor.base + mark, cursor.base + cursor.pos))
        cursor.collections[slot] = PrefabCollection(
            member_name=member.name,
            owner_type=owner_type,
            header_offset=cursor.base + header_at,
            header_width=header_width,
            count=count,
            elements=tuple(spans),
            preamble_keys=preamble_keys,
            preamble_with_ids=indexed and cursor.group_lists and not cursor.plain_counts,
        )
        return
    raise PrefabBinaryError(f"unsupported member kind 0x{flags:04x} on {member.name}")


def _read_list_preamble(cursor: _BlobCursor, member: PrefabMember) -> tuple[bool, int]:
    """Read the preamble between an object list's count and its first element.

    It is the one :mod:`cdmw.core.effect_binary` reads: ``u8 withIds, u32 a,
    u32 b, u32 n``, then ``n`` u64 keys and, when ``withIds`` is 1, ``n`` u32
    indexes. Almost every prefab list has ``n`` 0, the 13 bytes the header
    search used to step over, but a nested prefab instance's
    ``_childSceneObjects`` can list 69 keys (552 bytes, past the search) and a
    ``_socketList`` can carry keys and indexes. Returns whether the elements
    carry a u32 index after their owner field, which ``withIds`` says, and
    how many keys it lists.
    """
    at = cursor.pos
    # Revision 13 has no withIds byte: its preamble is the three u32s alone.
    with_ids = cursor.take(1)[0] if cursor.revision >= 14 else 0
    if with_ids not in (0, 1):
        raise PrefabBinaryError(f"invalid object-list preamble on {member.name} at 0x{at:x}")
    cursor.take(8)  # a, b
    keys = cursor.u32()
    if keys == 0xFFFFFFFF:
        # Written by some overridden MeshGroupComponent and spline lists in
        # place of 0; nothing follows it.
        keys = 0
    if keys > _MAX_PREAMBLE_KEYS:
        raise PrefabBinaryError(f"object-list preamble on {member.name} lists {keys} keys")
    cursor.take(keys * (12 if with_ids else 8))
    return with_ids == 1, keys


#: Members serialised even when their mask bit is clear: a list kind with the
#: list attribute and without attribute bit 0x2. Unselected, each is the single
#: byte 01, the empty form a motion file's arrays use.
_LIST_KINDS = frozenset({KIND_COLLECTION, KIND_INLINE_12, KIND_STRING_COLLECTION, KIND_OBJECT_COLLECTION})


def _skip_unselected(cursor: _BlobCursor, member: PrefabMember, owner_type: str = "", *, in_group: bool = False) -> bool:
    """Consume the empty marker an unselected list member leaves.

    A pointee's member loop has to account for every byte up to its closing
    length field, so an unselected ``_linkPosition`` or ``_audioSwitchList``
    cannot be left for a header search to skip. Measured on the shipped
    prefabs: every unselected member with attribute 0x1000, a list kind and no
    attribute 0x2 is the byte 01 once the closing length fields of the previous
    member's objects are consumed.

    In a group (``in_group``) the same holds, with one addition: a nested
    prefab instance writes an unselected ``_components`` or
    ``_childSceneObjects`` in full when it holds anything -- the kind byte 00
    and a count -- whatever its mask says. Returns ``True`` when the member is
    there to be read as a collection, ``False`` when it was the empty byte or
    is not serialised when unselected at all.
    """
    if cursor.plain_counts or not member.attr_flags & 0x1000:
        return False
    if member.flags not in _LIST_KINDS or member.attr_flags & 0x2:
        return False
    if in_group and cursor.revision < 15:
        # No empty byte before revision 15: a list is always its count.
        if member.flags in COLLECTION_KINDS:
            return True
        if cursor.u32() != 0:
            where = f" of {owner_type}" if owner_type else ""
            raise PrefabBinaryError(f"unselected {member.name}{where} is not empty at 0x{cursor.pos - 4:x}")
        return False
    stops = (b"\x01", b"\x00") if in_group else (b"\x01",)
    while cursor.blob[cursor.pos:cursor.pos + 1] not in stops and cursor.at_length_field():
        cursor.take(4)
    head = cursor.blob[cursor.pos:cursor.pos + 1]
    if in_group and member.flags == KIND_COLLECTION and head == b"\x00":
        return True
    if head != b"\x01":
        where = f" of {owner_type}" if owner_type else ""
        raise PrefabBinaryError(f"unselected {member.name}{where} is not empty at 0x{cursor.pos:x}")
    cursor.take(1)
    return False


def _memberless(cursor: _BlobCursor, probe: int) -> bool:
    """Is ``probe`` a width-0 header (``00 00 type 00 00``) naming a memberless type?

    ``SceneObjectActorInfoContainer`` declares no members, so its mask has no
    bytes: a ``GameDataComponent._customGameData`` element opens
    ``00 00 08 00 00`` and then its owner field.
    """
    if probe + 5 > len(cursor.blob):
        return False
    type_index = _type_at(cursor.blob, probe + 2)
    table = cursor.type_table
    return 0 <= type_index < len(table) and not table[type_index].members


def _wide_header(cursor: _BlobCursor, probe: int, width: int) -> bool:
    """Is ``probe`` a header with 5 or more mask bytes, whose stated type needs exactly that width?

    A ``SplineDecalComponent`` declares 43 members, so its mask takes six bytes
    (``06 00 02 ff 92 00 40 00 21 00 00``). Only widths 1 to 4 used to be
    searched for, so the header search stepped over it and resumed inside the
    component's own data. A wider width is believed only when the type it
    states has between ``8 * (width - 1) + 1`` and ``8 * width`` members, which
    a stray small u16 followed by an arbitrary type index rarely satisfies.
    ``ScenePostProcessing`` (103 members) takes 13 bytes, in every weather and
    post-process preset.
    """
    if not 5 <= width <= _MAX_MASK_BYTES or probe + 2 + width + 3 > len(cursor.blob):
        return False
    type_index = _type_at(cursor.blob, probe + 2 + width)
    table = cursor.type_table
    if not 0 <= type_index < len(table):
        return False
    return (len(table[type_index].members) + 7) // 8 == width


def _header_fits(cursor: _BlobCursor, probe: int, width: int) -> bool:
    """Does the header at ``probe`` state a declared type wide enough for its mask?"""
    mask = int.from_bytes(cursor.blob[probe + 2 : probe + 2 + width], "little")
    type_index = _type_at(cursor.blob, probe + 2 + width)
    table = cursor.type_table
    return 0 <= type_index < len(table) and mask.bit_length() <= len(table[type_index].members)


def _narrower_header(cursor: _BlobCursor, probe: int, width: int, owner_at: int) -> tuple[int, int]:
    """Prefer a narrower header that ends at the same owner field, if only it fits.

    Scanning forward, a wide reading can start inside the length field that
    closes the previous element: ``65 04 00 00 01 00 07 03 00 00`` reads as
    width 4 (``04 00``) with mask 0x07000100 before the real width-1 header
    (``01 00``, mask 0x07, type 3) three bytes on. Both reach the same owner,
    so the pointer check cannot choose; the stated type can. Only when the
    first reading does not fit its own stated type and a narrower one does is
    the narrower one taken, so a header that already fits is never moved.
    """
    if _header_fits(cursor, probe, width):
        return probe, width
    for narrower in range(width - 1, 0, -1):
        candidate = owner_at - 5 - narrower
        if candidate < cursor.pos:
            break
        if struct.unpack_from("<H", cursor.blob, candidate)[0] != narrower:
            continue
        if not _header_tail(cursor.blob, owner_at):
            continue
        if _header_fits(cursor, candidate, narrower):
            return candidate, narrower
    return probe, width


def _find_element_header(cursor: _BlobCursor, indexed: bool = False) -> tuple[int, int]:
    """Locate the element header and return ``(mask, componentTypeIndex)``.

    The header is ``u16 width, mask (width bytes, little-endian), u16 typeIndex,
    u8 override`` followed by the name record's pointer. The leading u16 is the mask's
    own byte width: one byte for a component with up to eight members, two for
    up to sixteen, three for up to twenty-four. It was long read as a "marker"
    with a fixed u16 mask and an opaque tail, which is the same bytes for widths
    one and two but loses the third mask byte for width three: an
    ``EffectComponent`` (22 members) with ``_effectTarget`` (member 18) selected
    then walked 33 bytes short. Reading the mask at its stated width completes
    14 more of the 15,557 shipped character prefabs and loses none (2026-08-17).

    The type index matched the resolved component in 6,940 of 6,940 sampled
    groups. Reading it beats inferring the type from the mask, which cannot
    distinguish two components whose member counts both accommodate it.
    """
    base = cursor.pos
    for skip in range(1 if cursor.plain_counts else _MARKER_SEARCH):
        probe = base + skip
        if probe + 24 > len(cursor.blob):
            break
        width = struct.unpack_from("<H", cursor.blob, probe)[0]
        # Widths 1 to 4 are searched for as they are. A wider one is a type
        # with more than 32 members (SplineDecalComponent has 43) and is only
        # believed when the type it states needs exactly that width; width 0
        # is a type with no members at all, and is only believed when the type
        # it states has none.
        if width not in _HEADER_WIDTHS and not (
            cursor.stated_layouts
            and ((width == 0 and _memberless(cursor, probe)) or _wide_header(cursor, probe, width))
        ):
            continue
        owner_at = probe + 2 + width + 3
        # An indexed list element carries its u32 index between the owner
        # and the name pointer.
        skip_index = 4 if indexed else 0
        if owner_at + 12 + skip_index > len(cursor.blob):
            continue
        # The index is authored, not positional: one prop numbers its socket
        # lists 0, 1, 2, another restarts each list at 0. The self-relative
        # name pointer after it is what anchors the header.
        if skip_index and struct.unpack_from("<I", cursor.blob, owner_at + 8)[0] > _MAX_COUNT:
            continue
        if struct.unpack_from("<I", cursor.blob, owner_at + 8 + skip_index)[0] != cursor.base + owner_at + 12 + skip_index:
            continue
        if cursor.stated_layouts:
            moved = _narrower_header(cursor, probe, width, owner_at)
            if moved != (probe, width) or width == 0:
                cursor.departed = True
            probe, width = moved
        cursor.pos = probe
        cursor.u16()
        mask = int.from_bytes(cursor.take(width), "little")
        type_index = cursor.u16()
        cursor.take(1)  # override
        return mask, type_index
    raise PrefabBinaryError(f"no element header near 0x{base:x}")


def _read_name_record(cursor: _BlobCursor, *, indexed: bool = False) -> str:
    """Consume the name record. ``count`` of 0 means the object is unnamed."""
    if indexed:
        # _find_element_header placed the cursor on the owner field.
        cursor.take(12)  # owner, element index
    else:
        for _ in range(_FOOTER_SEARCH):
            if cursor.at_pointer():
                break
            cursor.take(1)
        else:
            raise PrefabBinaryError(f"no name record near 0x{cursor.pos:x}")
        cursor.take(8)  # owner
    site = cursor.base + cursor.pos
    target = cursor.u32()
    if target != cursor.base + cursor.pos:
        raise PrefabBinaryError("name pointer is not self-relative")
    cursor.walked_pointers.append(site)
    cursor.name_start = cursor.pos
    if cursor.u16() not in _RECORD_Z:
        raise PrefabBinaryError("unexpected name record header")
    count = cursor.u16()
    if count == 0:
        return ""
    if count == 1:
        cursor.u16()
        return cursor.text().text
    if count > _MAX_NAMES:
        raise PrefabBinaryError(f"unsupported name count {count}")
    # Several names (`Tool_FishingRod`, then `fishingrod`), each after its own
    # index. The first is the object's name.
    names = []
    for index in range(count):
        if cursor.u16() != index:
            raise PrefabBinaryError("name record entries are out of order")
        names.append(cursor.text().text)
    return names[0]


def _close_group(cursor: _BlobCursor, name_start: int) -> None:
    """Consume the length field that closes a group's name pointee, if it is here.

    The name record's pointee is not just the name: it encloses the whole
    object, and once the group's unselected lists are read the field that
    closes it follows the last member directly -- the same field a motion
    file's objects carry and the walk checks there. Measured over the
    completed walks of the 53,429 shipped prefabs: 1,424,871 exact, never
    after a stray byte. The 137 misses are nested prefab instances that write
    data past their last declared member; they are left for the next header
    search to step over, as every group was before.

    Recording the field matters beyond the walk: it is the one the rewriter
    used to have to search for (``prefab_binary_edit``), and an element span
    that ends after it holds the whole object.
    """
    blob = cursor.blob
    if cursor.pos + 4 > len(blob):
        return
    if struct.unpack_from("<I", blob, cursor.pos)[0] != cursor.pos - name_start:
        return
    cursor.pointee_fields[cursor.base + name_start - 4] = cursor.base + cursor.pos
    cursor.take(4)


def _component_for(
    cursor: _BlobCursor,
    type_index: int,
    mask: int,
    components: Sequence[PrefabType],
    highest: int,
) -> tuple[PrefabType, bool]:
    """Resolve a group's component type, and say whether the file stated it.

    The element header states the type's index after the mask. When that index
    is out of range or names a type too small for the mask, fall back to
    declaration order: nested types appear in the schema in the order they are
    first referenced, which held for 301 of 304 completed walks.

    The second element is ``True`` only when the index came out of the file.
    Everything else is inference, and the caller has to be able to tell the
    difference -- a wrong guess still produces a tidy, complete-looking object.
    """
    used = getattr(cursor, "used_types", None)
    declared = getattr(cursor, "type_table", ())
    if 0 <= type_index < len(declared):
        named = declared[type_index]
        if highest <= len(named.members):
            if used is not None:
                used.add(named.type_name)
            return named, True
    if cursor.plain_counts:
        raise PrefabBinaryError(f"invalid stated motion component {type_index} for mask 0x{mask:x}")
    candidates = [item for item in components if highest <= len(item.members)]
    if not candidates:
        raise PrefabBinaryError(f"mask 0x{mask:04x} exceeds every candidate component")
    if used is not None:
        for item in candidates:
            if item.type_name not in used:
                used.add(item.type_name)
                return item, False
    # Every declared type is spoken for: guess deterministically. Backtracking
    # over candidates is exponential in nesting depth, and a wrong guess is
    # reported as a partial walk rather than hanging the caller.
    chosen = min(candidates, key=lambda item: (len(item.members), item.type_name))
    if used is not None:
        used.add(chosen.type_name)
    return chosen, False


def _walk_group(
    cursor: _BlobCursor,
    components: Sequence[PrefabType],
    sink: list[PrefabObject],
    depth: int = 0,
) -> None:
    """Walk one object group.

    A prefab may declare several component types and the group header does not
    name which one it uses, so each candidate whose mask bits are all valid
    member indices is attempted in turn and the first that parses is taken.
    """
    if depth > _MAX_DEPTH:
        raise PrefabBinaryError(f"group nesting deeper than {_MAX_DEPTH}")
    if len(sink) > _MAX_GROUPS:
        raise PrefabBinaryError(f"more than {_MAX_GROUPS} groups")
    # Before the header search moves the cursor: this is where the enclosing
    # collection considers the element to begin.
    started_at = cursor.base + cursor.pos
    indexed, cursor.indexed_element = cursor.indexed_element, False
    mask, type_index = _find_element_header(cursor, indexed)
    owner_before = cursor.pos
    parent = int.from_bytes(cursor.blob[max(0, owner_before) : owner_before + 8], "little")
    name = _read_name_record(cursor, indexed=indexed)
    name_start = cursor.name_start
    if not components:
        raise PrefabBinaryError("no component type for group")
    highest = mask.bit_length()
    component, type_stated = _component_for(cursor, type_index, mask, components, highest)
    collected = _Collected()
    selected: list[str] = []
    depth_index = len(sink)

    def nested(inner: _BlobCursor) -> None:
        _walk_group(inner, components, sink, depth + 1)

    for index, member in enumerate(component.members):
        if not (mask >> index) & 1 and not (cursor.plain_counts and member.attr_flags & 0x1000):
            # An unselected list is still written, as the byte 01 (or in full,
            # see _skip_unselected). Left unread, it went to the next element's
            # header search, so this element's span stopped short of its own
            # bytes and the next one started inside them.
            if not (cursor.group_lists and _skip_unselected(cursor, member, component.type_name, in_group=True)):
                continue
        selected.append(member.name)
        _read_member(cursor, member, collected, nested, component.type_name)
    if cursor.group_lists and not cursor.plain_counts:
        _close_group(cursor, name_start)
    if cursor.plain_counts:
        consumed = cursor.pos - owner_before - 12
        declared = cursor.u32()
        if declared != consumed:
            raise PrefabBinaryError(f"motion object length {declared} != {consumed}")
    sink.insert(
        depth_index,
        PrefabObject(
            index=depth_index,
            name=name,
            component_type=component.type_name,
            member_names=tuple(selected),
            resources=tuple(collected.resources),
            texts=tuple(collected.texts),
            values=tuple(collected.ordered),
            numbers=tuple(collected.numbers),
            parent=parent if parent != NULL_OWNER else -1,
            type_source="stated" if type_stated else "inferred",
            offset=started_at,
        ),
    )


def _walk_blob(
    blob: bytes,
    base: int,
    root: PrefabType,
    components: Sequence[PrefabType],
    all_types: Sequence[PrefabType] = (),
    wide_on_multiples: bool = False,
    revision: int = 14,
    stated_layouts: bool = True,
    group_lists: bool = False,
) -> tuple[tuple[str, ...], list[PrefabObject], bool, str, _Collected, "_BlobCursor"]:
    """Walk the heap. The cursor comes back too: it carries the pointee length
    fields, the stop offset and the collection spans, and returning it beats
    growing the tuple a field at a time."""
    cursor = _BlobCursor(blob, base, all_types, wide_on_multiples, revision, stated_layouts, group_lists)
    objects: list[PrefabObject] = []
    if cursor.plain_counts:
        width = cursor.u16()
        if not 1 <= width <= 8:
            raise PrefabBinaryError(f"invalid motion root mask width {width}")
        mask = int.from_bytes(cursor.take(width), "little")
        if cursor.u32() != 0:
            raise PrefabBinaryError("motion root type is not the first declared type")
    else:
        cursor.take(2)
        mask = int.from_bytes(cursor.take(6), "little")
    selected = tuple(
        member.name for index, member in enumerate(root.members) if (mask >> index) & 1
    )
    collected = _Collected()

    def nested(inner: _BlobCursor) -> None:
        _walk_group(inner, components, objects, 1)

    try:
        for index, member in enumerate(root.members):
            if not (mask >> index) & 1 and not (cursor.plain_counts and member.attr_flags & 0x1000):
                if not (cursor.group_lists and _skip_unselected(cursor, member, root.type_name, in_group=True)):
                    continue
            # Collections at the root read exactly as they do anywhere else, so
            # let _read_member own that in one place.
            _read_member(cursor, member, collected, nested, root.type_name)
    except PrefabBinaryError as exc:
        cursor.stopped_at = cursor.base + cursor.pos
        return selected, objects, False, str(exc), collected, cursor
    # The blob closes with the final record's footer plus a terminator; its
    # width follows the component family.
    remaining = len(blob) - cursor.pos
    # Two rules, and the difference between them matters.
    #
    # `closes_here` *validates*: every residual byte is a terminator or a
    # pointee length field that names a real pointee. That is the one to trust.
    #
    # The 5-or-6 byte allowance below is the original *tolerance*, kept because
    # it still earns 23 files the validated rule cannot explain. On real files
    # the five-byte tail is a length field plus the terminator and validation
    # covers it; where it does not, this is admitting the walk stopped early
    # without knowing why. Anything that shrinks it is an improvement.
    #
    # A walk that consumed the blob exactly needs no tail at all.
    #
    # Under the group-list rules none needs one: all 52,947 walks they
    # complete end on the blob's last byte, because the "tail" was the last
    # objects' empty lists and closing length fields. So they get neither rule.
    if remaining and not cursor.plain_counts and not cursor.group_lists and (cursor.closes_here(cursor.pos) or 5 <= remaining <= 6):
        cursor.pos += remaining
        remaining = 0
    if remaining:
        cursor.stopped_at = cursor.base + cursor.pos
        return selected, objects, False, f"walk ended {remaining} bytes short", collected, cursor
    return selected, objects, True, "", collected, cursor


def walk_is_determined(data: bytes, *, document: Optional[PrefabDocument] = None) -> bool:
    """Does only one reading of this file's ambiguous collections close the blob?

    Most collection headers are locally ambiguous: both the narrow and the wide
    form yield a plausible element count, and the reader simply prefers the
    narrow one. That is safe because a wrong width desynchronises everything
    after it, so the blob fails to close and the walk is reported as partial --
    measured over 1,500 prefabs, forcing the wide reading dropped completions
    from 916 to 11.

    Those eleven are the exception, and this finds them. When both readings
    complete, the file's own structure does not choose between them, so the
    offsets a caller would edit at cannot be trusted even though the walk looks
    clean. Callers should refuse to edit such a file rather than warn about it:
    the failure would be a byte written to a plausible wrong place.

    The wide form was the empty-list byte of the member before the collection.
    Read by the group-list rules (``READING_GROUP_LISTS``), that byte belongs to
    its member and every header is narrow; forcing the wide form there
    completes none of the 52,947 files that reading completes, against 366
    undetermined files under the previous reading. The probe still runs, on the
    reading the document came from, so a file read by the fallback is tested
    exactly as it was before.
    """

    if document is None:
        try:
            document = decode_prefab_binary(data)
        except PrefabBinaryError:
            return True
    if not document.walk_complete:
        return True          # partial walks are already refused elsewhere
    if document.reading == READING_GROUP_LISTS:
        def reread() -> PrefabDocument:
            return _read_prefab(data, group_lists=True)[0]
    else:
        def reread() -> PrefabDocument:
            return _decode_previous(data)

    shipped = _read_collection_count

    flipped = False

    def prefer_wide(cursor: _BlobCursor) -> int:
        nonlocal flipped
        at, blob = cursor.pos, cursor.blob
        narrow = struct.unpack_from("<I", blob, at + 1)[0] if at + 5 <= len(blob) else None
        wide = struct.unpack_from("<I", blob, at + 2)[0] if at + 6 <= len(blob) else None
        if (narrow is not None and narrow <= _MAX_COUNT
                and wide is not None and wide <= _MAX_COUNT):
            flipped = True
            cursor.take(6)
            return wide
        return shipped(cursor)

    _COUNT_READER.reader = prefer_wide
    try:
        alternate = reread().walk_complete
    except PrefabBinaryError:
        alternate = False
    finally:
        _COUNT_READER.reader = None
    # A file with no ambiguous site decodes identically both ways. That is not
    # two valid readings, it is one reading run twice, and calling it
    # undetermined would refuse editing on almost every prefab.
    return not (alternate and flipped)


def decode_prefab_binary(data: bytes) -> PrefabDocument:
    """Decode a ``.prefab`` payload.

    The file is read first with the group-list rules (see :func:`_walk_group`):
    a group reads its unselected lists and closes on its own length field, so
    each element span holds exactly its object's bytes. That completes 52,947
    of the 53,429 shipped prefabs against 51,451 before. Where it does not
    complete, the file is read as the decoder read it before those rules
    (:func:`_decode_previous`), which keeps the 17 files only that reading
    completes. Where both complete, the group-list reading is kept: measured
    over the 51,434 such files it records every pointer site the previous
    reading did (5 at a different field, where the previous one had taken a
    string's length prefix for it), every string, never fewer objects and
    never more collections over-declared. ``reading`` on the result says which
    one was used. With the override, wide-mask, preamble, u16 type index and
    revision 13/14 rules (see the module docstring), the group-list reading
    completes all 51,178 prefabs of the installed game (2026-11-21).
    """
    document = _read_prefab(data, group_lists=True)[0]
    if document.walk_complete:
        return document
    previous = _decode_previous(data)
    if previous.walk_complete or previous.walk_progress > document.walk_progress:
        return previous
    return document


def _decode_previous(data: bytes) -> PrefabDocument:
    """The reading before the group-list rules, retrying the collection width if it helps.

    The first read takes every collection header as narrow unless the count is
    implausible. When that leaves a collection over-declaring its elements
    *and* the count is a multiple of 256 -- the tell for a wide header whose
    extra byte is zero -- the file is read again with those headers taken wide,
    and the second reading is kept only if it both completes and leaves fewer
    collections over-declared.

    Judging the retry on the result rather than on the header is what makes it
    safe. Per header the two readings are indistinguishable; measured over the
    whole file they are not, and one file in 1,500 carries the signal at a
    header where the wide form costs 5,234 bytes of walk. It keeps its narrow
    reading because the retry is worse, not because the rule was weakened.
    """
    document, departed = _decode_with_width_retry(data, stated_layouts=True)
    if not departed:
        return document
    # The stated-layout rules (pointees read by their stated type, numeric
    # arrays by their kind byte, memberless and narrower element headers)
    # complete about 10,800 more of the 53,429 shipped prefabs. Where they
    # changed anything, the earlier reading is taken as well and kept when it
    # is the better of the two: when only it completes (21 files, nested
    # prefab instances whose memberless SceneObjectActorInfoContainer elements
    # leave a child outside the collection count once read), or when both
    # complete and the new one leaves more collections over-declared or drops
    # a pointee length field the earlier one recorded (15 files). A file this
    # decoder could edit before keeps the reading it was edited by unless the
    # new one is at least as consistent.
    earlier, _ = _decode_with_width_retry(data, stated_layouts=False)
    if not earlier.walk_complete:
        return document
    if not document.walk_complete:
        return earlier
    if over_declared(document) > over_declared(earlier):
        return earlier
    if not set(earlier.pointee_length_fields) <= set(document.pointee_length_fields):
        return earlier
    return document


def _decode_with_width_retry(data: bytes, *, stated_layouts: bool) -> tuple[PrefabDocument, bool]:
    """One layout policy, with the wide collection-header retry described above.

    Also says whether a stated-layout rule changed what was read.
    """
    document, departed = _read_prefab(data, wide_on_multiples=False, stated_layouts=stated_layouts)
    if not over_declared(document):
        return document, departed
    if not any(
        item.count and item.count % 256 == 0
        for item in document.collections
        if len(item.elements) != item.count
    ):
        return document, departed
    try:
        alternate, wide_departed = _read_prefab(data, wide_on_multiples=True, stated_layouts=stated_layouts)
    except PrefabBinaryError:
        return document, departed
    if alternate.walk_complete and over_declared(alternate) < over_declared(document):
        return alternate, departed or wide_departed
    return document, departed or wide_departed


def _decode_prefab(
    data: bytes, *, wide_on_multiples: bool = False, stated_layouts: bool = True
) -> PrefabDocument:
    """One reading of a payload; see :func:`_read_prefab`."""
    return _read_prefab(data, wide_on_multiples=wide_on_multiples, stated_layouts=stated_layouts)[0]


def _read_prefab(
    data: bytes, *, wide_on_multiples: bool = False, stated_layouts: bool = True, group_lists: bool = False
) -> tuple[PrefabDocument, bool]:
    """One reading of a payload, at a fixed collection-header width policy.

    ``group_lists`` adds the group-list rules to the stated layouts.

    The type table, string pool and data header are always parsed; a failure
    there raises :class:`PrefabBinaryError`. The heap walk is best-effort:
    when it cannot complete, ``walk_complete`` is ``False`` and ``walk_note``
    explains why, while the objects recovered so far are still returned.
    """
    payload = bytes(data or b"")
    header = _read_header(payload)
    blob_end = header.blob_offset + header.blob_length
    if header.blob_offset < 0 or blob_end > len(payload):
        raise PrefabBinaryError(
            f"blob {header.blob_offset}+{header.blob_length} outside a {len(payload)}-byte payload"
        )
    blob = payload[header.blob_offset : blob_end]
    root = header.types[0]
    components = [
        item
        for item in header.types
        if item.type_name != root.type_name
        and not item.type_name.startswith("ResourceReferencePath")
        and not item.is_nested_prefab
    ]
    selected, objects, complete, note, root_values, cursor = _walk_blob(
        blob,
        header.blob_offset,
        root,
        tuple(components),
        header.types,
        wide_on_multiples,
        header.revision,
        stated_layouts or group_lists,
        group_lists,
    )
    pointer_offsets = (
        tuple(sorted(cursor.walked_pointers))
        if complete
        else pointer_sites(payload, header.blob_offset, header.blob_length)
    )
    pointers = tuple(
        PrefabPointer(
            site=site,
            owner=int.from_bytes(payload[max(0, site - 8) : site], "little"),
            target=site + 4,
        )
        for site in pointer_offsets
    )
    return PrefabDocument(
        version=header.version,
        revision=header.revision,
        types=header.types,
        string_pool=header.string_pool,
        blob_offset=header.blob_offset,
        blob_length=header.blob_length,
        root_type=root.type_name,
        root_members=selected,
        objects=tuple(objects),
        root_resources=tuple(root_values.resources),
        root_texts=tuple(root_values.texts),
        root_values=tuple(root_values.ordered),
        root_numbers=tuple(root_values.numbers),
        pointers=pointers,
        walk_complete=complete,
        walk_note=note,
        byte_length=len(payload),
        pointee_length_fields=tuple(sorted(cursor.pointee_fields.items())),
        walk_stop_offset=cursor.stopped_at,
        collections=tuple(cursor.collections),
        reading=(
            READING_GROUP_LISTS if group_lists
            else READING_STATED_LAYOUTS if stated_layouts
            else READING_EARLIER
        ),
        pointee_layouts=tuple(cursor.pointee_layouts),
    ), cursor.departed
