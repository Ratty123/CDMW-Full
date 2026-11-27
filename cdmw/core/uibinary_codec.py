"""Fail-closed codec for the game's compiled UI layouts (`ui/bin__/*.uibinary`).

A `.uibinary` is the engine's own serialisation of a parsed `.html`/`.thtml` layout:
the element tree with classes, attributes, text and override records; every
component definition; and the compiled `<Event>` handlers, whose actions carry
`$...$` templates and expression token trees. The files are little endian,
unencrypted and uncompressed. Primitives: ``str`` is a u32 byte length plus strict
UTF-8, ``list<T>`` is a u32 count plus items, ``opt<T>`` is a u8 presence flag (0 or 1)
plus the item when set.

The grammar is written once, as combinators that both read and write, so a decoded
document re-encodes from the same definition. `round_trip_identical` is the proof the
corpus tests run on every shipped file.

Fail-closed rules: unknown enum values (node kinds, action kinds, literal and value
kinds, token shapes, override types), counts or lengths past the remaining bytes,
invalid UTF-8, nesting deeper than `MAX_DEPTH`, a non-zero reserved trailer and trailing
bytes are all refused with `UiBinaryError`. Nothing is guessed or skipped.

Override dialect: an override record is ``str selector, u8 type`` followed by one more
u8 in most files (dialect ``"N"``, 342 shipped files) and not in others (``"O"``, 14
``_game`` files: 13 compiled from templates and ``bossrushpanel_game``). Nothing in a
file announces which, and no package or file
family separates them. With the reserved node byte held at zero, every shipped file
that has an override record parses under exactly one dialect; files without one read
the same either way. The decoder tries ``"N"`` first and records the dialect that
parsed, and the encoder honours it. Override records are preserved as they are: editing
code must not create, remove or reinterpret them.

Evidence scope: decoding and byte-identical re-encoding of the shipped corpus. Field
names are working labels from source twins; several (node tail bytes, the component
flag, an expression's trailing u32) are unexplained and are kept verbatim.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

__all__ = [
    "ACTION_KINDS",
    "MAX_DEPTH",
    "NODE_KINDS",
    "UiBinaryDocument",
    "UiBinaryError",
    "decode_uibinary",
    "encode_uibinary",
    "iter_nodes",
    "round_trip_identical",
]

MAX_DEPTH = 200

#: Action kinds seen in the shipped corpus, by the source element they compile from.
ACTION_KINDS = {
    0: "Texture",
    1: "StyleClass",
    2: "Text",
    3: "Show",
    5: "Sound",
    6: "LocalString",
    7: "CssPropertyOnlyTextureLayer",
    9: "SendGameEvent",
}
#: Node kinds by the trailing byte: 1 element, 2 body, 3 template root, 4 widget, 9 override.
NODE_KINDS = {1: "element", 2: "body", 3: "template", 4: "widget", 9: "override"}
_NODE_TAIL_B1 = {0, 1}
_NODE_TAIL_B2 = {0, 1, 4, 6}
_OVERRIDE_TYPES = {0, 1, 2}
_VALUE_KINDS = {1, 2, 3}
_LITERAL_KINDS = {0, 1, 2, 3}
_TOKEN_SHAPES = {0, 1, 2}
#: (shape, operator code) pairs seen in the corpus: 0 operators and literals, 1 calls, 2 variables.
_TOKEN_CODES = {(0, 0), (0, 1), (0, 2), (0, 3), (0, 6), (0, 7), (0, 14), (0, 16), (1, 17), (2, 16)}
_BOOL = {0, 1}
_DIALECTS = ("N", "O", "N3840", "O3840")


def _is_3840(dialect: str) -> bool:
    return dialect.endswith("3840")


def _has_override_byte(dialect: str) -> bool:
    return dialect.startswith("N")


class UiBinaryError(ValueError):
    """The bytes are not a `.uibinary` this codec understands; nothing was guessed."""


# --------------------------------------------------------------------------- io


class _Reader:
    __slots__ = ("data", "pos", "dialect", "depth")

    def __init__(self, data: bytes, dialect: str) -> None:
        self.data = data
        self.pos = 0
        self.dialect = dialect
        self.depth = 0

    def take(self, n: int) -> bytes:
        end = self.pos + n
        if n < 0 or end > len(self.data):
            raise UiBinaryError(f"the file ends early at byte {self.pos}")
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk

    def u8(self) -> int:
        if self.pos >= len(self.data):
            raise UiBinaryError(f"the file ends early at byte {self.pos}")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def remaining(self) -> int:
        return len(self.data) - self.pos


class _Writer:
    __slots__ = ("out", "dialect")

    def __init__(self, dialect: str) -> None:
        self.out = bytearray()
        self.dialect = dialect


# ------------------------------------------------------------------- combinators


class _Codec:
    def read(self, r: _Reader) -> Any:  # pragma: no cover - interface
        raise NotImplementedError

    def write(self, w: _Writer, value: Any) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class _U8(_Codec):
    def read(self, r):
        return r.u8()

    def write(self, w, value):
        if not isinstance(value, int) or not 0 <= value <= 0xFF:
            raise UiBinaryError(f"{value!r} is not a byte")
        w.out.append(value)


class _U32(_Codec):
    def read(self, r):
        return r.u32()

    def write(self, w, value):
        if not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
            raise UiBinaryError(f"{value!r} is not a u32")
        w.out += struct.pack("<I", value)


class _I32(_Codec):
    def read(self, r):
        return struct.unpack("<i", r.take(4))[0]

    def write(self, w, value):
        if not isinstance(value, int) or not -0x80000000 <= value <= 0x7FFFFFFF:
            raise UiBinaryError(f"{value!r} is not an i32")
        w.out += struct.pack("<i", value)


class _Raw(_Codec):
    def __init__(self, size: int) -> None:
        self.size = size

    def read(self, r):
        return bytes(r.take(self.size))

    def write(self, w, value):
        if not isinstance(value, (bytes, bytearray)) or len(value) != self.size:
            raise UiBinaryError(f"expected {self.size} raw bytes")
        w.out += value


class _Str(_Codec):
    def read(self, r):
        size = r.u32()
        if size > r.remaining():
            raise UiBinaryError(f"a string at byte {r.pos - 4} runs past the end of the file")
        start = r.pos
        try:
            return r.take(size).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UiBinaryError(f"the string at byte {start - 4} is not UTF-8") from exc

    def write(self, w, value):
        if not isinstance(value, str):
            raise UiBinaryError(f"{value!r} is not text")
        data = value.encode("utf-8")
        w.out += struct.pack("<I", len(data))
        w.out += data


class _Enum(_Codec):
    def __init__(self, inner: _Codec, allowed: Iterable[int], what: str) -> None:
        self.inner = inner
        self.allowed = frozenset(allowed)
        self.what = what

    def read(self, r):
        at = r.pos
        value = self.inner.read(r)
        if value not in self.allowed:
            raise UiBinaryError(f"unknown {self.what} {value} at byte {at}")
        return value

    def write(self, w, value):
        if value not in self.allowed:
            raise UiBinaryError(f"unknown {self.what} {value!r}")
        self.inner.write(w, value)


class _Opt(_Codec):
    def __init__(self, inner: _Codec) -> None:
        self.inner = inner

    def read(self, r):
        at = r.pos
        flag = r.u8()
        if flag == 0:
            return None
        if flag != 1:
            raise UiBinaryError(f"presence flag {flag} at byte {at} is neither 0 nor 1")
        return self.inner.read(r)

    def write(self, w, value):
        if value is None:
            w.out.append(0)
        else:
            w.out.append(1)
            self.inner.write(w, value)


class _List(_Codec):
    def __init__(self, inner: _Codec) -> None:
        self.inner = inner

    def read(self, r):
        at = r.pos
        count = r.u32()
        # Every item takes at least one byte, so a count past the remaining bytes is corrupt.
        if count > r.remaining():
            raise UiBinaryError(f"a list at byte {at} claims {count} items, more than the file holds")
        return [self.inner.read(r) for _ in range(count)]

    def write(self, w, value):
        if not isinstance(value, (list, tuple)):
            raise UiBinaryError(f"{value!r} is not a list")
        w.out += struct.pack("<I", len(value))
        for item in value:
            self.inner.write(w, item)


class _Fixed(_Codec):
    def __init__(self, count: int, inner: _Codec) -> None:
        self.count = count
        self.inner = inner

    def read(self, r):
        return [self.inner.read(r) for _ in range(self.count)]

    def write(self, w, value):
        if not isinstance(value, (list, tuple)) or len(value) != self.count:
            raise UiBinaryError(f"expected exactly {self.count} items")
        for item in value:
            self.inner.write(w, item)


class _Pair(_Codec):
    def read(self, r):
        return (_STR.read(r), _STR.read(r))

    def write(self, w, value):
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise UiBinaryError(f"{value!r} is not a name/value pair")
        _STR.write(w, value[0])
        _STR.write(w, value[1])


FieldSpec = Any  # a _Codec, or a callable (values, dialect) -> Optional[_Codec]


class _Struct(_Codec):
    """Named fields in order. A field spec may be a callable deciding the codec from
    the fields read so far (and the dialect); it returns None to skip the field."""

    def __init__(self, name: str, fields: list[tuple[str, FieldSpec]]) -> None:
        self.name = name
        self.fields = fields

    def read(self, r):
        values: dict = {}
        for key, spec in self.fields:
            codec = spec(values, r.dialect) if callable(spec) and not isinstance(spec, _Codec) else spec
            if codec is None:
                continue
            values[key] = codec.read(r)
        return values

    def write(self, w, value):
        if not isinstance(value, Mapping):
            raise UiBinaryError(f"a {self.name} must be a mapping")
        for key, spec in self.fields:
            codec = spec(value, w.dialect) if callable(spec) and not isinstance(spec, _Codec) else spec
            if codec is None:
                continue
            if key not in value:
                raise UiBinaryError(f"a {self.name} is missing {key!r}")
            codec.write(w, value[key])


class _Lazy(_Codec):
    """A forward reference for recursive grammar, with the depth guard."""

    def __init__(self, getter: Callable[[], _Codec]) -> None:
        self.getter = getter

    def read(self, r):
        r.depth += 1
        if r.depth > MAX_DEPTH:
            raise UiBinaryError(f"the layout nests deeper than {MAX_DEPTH} levels")
        try:
            return self.getter().read(r)
        finally:
            r.depth -= 1

    def write(self, w, value):
        self.getter().write(w, value)


# ---------------------------------------------------------------------- grammar

_U8C = _U8()
_U32C = _U32()
_I32C = _I32()
_STR = _Str()
_FLAG_BYTE = _U8C


def _literal_codec(values, _dialect):
    return {0: _U8C, 1: _U32C, 2: _Raw(4), 3: _STR}[values["literal_kind"]]


_VALUE = _Struct("value", [
    ("kind", _Enum(_U32C, _VALUE_KINDS, "value kind")),
    ("literal_kind", lambda v, d: _Enum(_U8C, _LITERAL_KINDS, "literal kind") if v["kind"] == 1 else None),
    ("literal", lambda v, d: _literal_codec(v, d) if v["kind"] == 1 else None),
    ("enum_type", lambda v, d: _STR if v["kind"] == 2 else None),
    ("enum_value", lambda v, d: _STR if v["kind"] == 2 else None),
])

_VARIABLE_TAIL = _Struct("variable", [("name", _STR), ("owner", _STR)])
_CALL_TAIL = _Struct("call", [
    ("this", _U32C), ("owner", _STR), ("unknown", _U32C), ("owner2", _STR), ("arguments", _List(_U32C)),
])

_TOKEN = _Struct("token", [
    ("shape", _Enum(_U8C, _TOKEN_SHAPES, "expression token shape")),  # 0 operator/literal, 1 call, 2 variable
    ("op", lambda v, d: _Enum(_U8C, {op for shape, op in _TOKEN_CODES if shape == v["shape"]},
                              "expression operator code")),
    ("index", _U32C),
    ("left", _I32C),
    ("right", _I32C),
    ("value", _VALUE),
    ("value2", _VALUE),
    ("value_type", _STR),
    ("flag", _Enum(_U8C, _BOOL, "token flag")),
    ("variable", lambda v, d: _VARIABLE_TAIL if v["shape"] == 2 else None),
    ("call", lambda v, d: _CALL_TAIL if v["shape"] == 1 else None),
])

_EXPR = _Struct("expression", [("tokens", _List(_Opt(_TOKEN))), ("result", _U32C)])
_SEGMENTS = _List(_Struct("segment", [("text", _STR), ("is_expression", _Enum(_U8C, _BOOL, "segment flag"))]))
_EXPR_LIST = _List(_Opt(_EXPR))
_TEMPLATE = _Struct("template", [("segments", _SEGMENTS), ("expressions", _EXPR_LIST)])

_PAYLOADS = {
    0: _Struct("Texture", [("path", _TEMPLATE), ("resource_type", _Enum(_U8C, {1, 2}, "texture resource type"))]),
    1: _Struct("StyleClass", [("remove", _TEMPLATE), ("add", _TEMPLATE)]),
    2: _Struct("Text", [("text", _TEMPLATE)]),
    3: _Struct("Show", [("show", _Enum(_U8C, _BOOL, "Show flag"))]),
    5: _Struct("Sound", [("sound", _STR), ("fade_time", _U32C), ("play", _Enum(_U8C, _BOOL, "Sound play flag"))]),
    6: _Struct("LocalString", [
        ("key_hash", _U32C), ("used", _U32C),
        ("segments", _Fixed(3, _SEGMENTS)), ("expressions", _Fixed(3, _EXPR_LIST)),
    ]),
    7: _Struct("CssPropertyOnlyTextureLayer", [
        ("property", _U8C), ("layer", _U8C), ("segments", _SEGMENTS), ("specifiers", _List(_STR)),
        ("unknown", _U32C), ("literal", _U8C), ("expressions", _EXPR_LIST), ("expressions2", _EXPR_LIST),
        ("unknown2", _U32C),
    ]),
    9: _Struct("SendGameEvent", [("string_hash", _U32C)]),
}

_ACTION: _Struct
_ACTION = _Struct("action", [
    ("kind", _Enum(_U8C, ACTION_KINDS, "action kind")),
    ("panel", _STR),
    ("target", _STR),
    ("condition", _Opt(_EXPR)),
    ("children", _List(_Opt(_Lazy(lambda: _ACTION)))),
    ("payload", lambda v, d: _PAYLOADS[v["kind"]]),
])

_PROP_COND_3840 = _List(_Struct("property_condition", [
    ("name", _STR),
    ("flag", _Enum(_U8C, _BOOL, "property condition flag")),
]))

_EVENT = _Struct("event", [
    ("type", _STR),
    ("keyguide_types", _List(_U8C)),
    ("animation_ruleset", _STR),
    ("condition", _Opt(_EXPR)),
    ("execute", _Opt(_EXPR)),
    ("actions", _List(_Opt(_ACTION))),
    ("property_condition", lambda v, d: _PROP_COND_3840 if _is_3840(d) else _STR),
])

_OVERRIDE = _Struct("override", [
    ("selector", _STR),
    ("type", _Enum(_U8C, _OVERRIDE_TYPES, "override type")),
    ("dialect_byte", lambda v, d: _U8C if _has_override_byte(d) else None),
])

_NODE: _Struct
_NODE = _Struct("node", [
    ("classes", _List(_STR)),
    ("children", _Opt(_List(_Opt(_Lazy(lambda: _NODE))))),
    ("attributes", _Opt(_List(_Pair()))),
    ("properties", _Opt(_List(_STR))),
    ("events", _Opt(_List(_Opt(_EVENT)))),
    ("texts", _Opt(_List(_STR))),
    ("override", _Opt(_OVERRIDE)),
    ("reserved", _Enum(_U8C, {0}, "reserved node byte")),  # an opt<> slot never set in the corpus
    ("reserved2", lambda v, d: _Enum(_U8C, {0}, "reserved2 node byte") if _is_3840(d) else None),
    ("id", _STR),
    ("localstring", _STR),
    ("component", _STR),
    ("name", _STR),
    ("script", _STR),
    ("property_condition", lambda v, d: _PROP_COND_3840 if _is_3840(d) else _STR),
    ("kind", _Enum(_U8C, NODE_KINDS, "node kind")),
    ("tail1", _Enum(_U8C, _NODE_TAIL_B1, "node tail byte")),
    ("tail2", _Enum(_U8C, _NODE_TAIL_B2, "node tail byte")),
])

_COMP_SCRIPT_3840 = _Struct("component_script", [
    ("name", _STR),
    ("attributes", _Opt(_List(_Pair()))),
    ("property_condition", _PROP_COND_3840),
])

_COMPONENT = _Struct("component", [
    ("children", _List(_Opt(_NODE))),
    ("events", _List(_Opt(_EVENT))),
    ("name", _STR),
    ("classes", _List(_STR)),
    ("script", _STR),
    ("flag", _U8C),
    ("attributes", lambda v, d: _Opt(_List(_Pair())) if _is_3840(d) else _List(_Pair())),
    ("scripts", lambda v, d: _Opt(_List(_COMP_SCRIPT_3840)) if _is_3840(d) else None),
])

_FILE = _Struct("file", [
    ("root", _Opt(_NODE)),
    ("stylesheets", _List(_STR)),
    ("includes", _List(_STR)),
    ("inline_style", lambda v, d: _STR if _is_3840(d) else None),
    ("components", _List(_COMPONENT)),
    ("source_path", _STR),
    ("reserved", _Enum(_U32C, {0}, "reserved trailer count")),
    ("end", _Enum(_U8C, {0}, "end byte")),
])


# --------------------------------------------------------------------------- api


@dataclass
class UiBinaryDocument:
    """A decoded layout. `data` is the plain mapping tree the grammar reads and writes."""

    data: dict
    dialect: str = "N"
    size: int = 0
    notes: list = field(default_factory=list)

    @property
    def source_path(self) -> str:
        return str(self.data.get("source_path") or "")

    @property
    def root(self) -> Optional[dict]:
        return self.data.get("root")

    @property
    def components(self) -> list:
        return self.data.get("components") or []


def _decode_with(data: bytes, dialect: str) -> dict:
    reader = _Reader(data, dialect)
    try:
        tree = _FILE.read(reader)
    except RecursionError as exc:
        raise UiBinaryError("the layout nests too deeply to read") from exc
    if reader.pos != len(data):
        raise UiBinaryError(f"{len(data) - reader.pos} unread bytes after the layout at byte {reader.pos}")
    return tree


def decode_uibinary(data: bytes) -> UiBinaryDocument:
    """Decode a whole `.uibinary`, refusing anything this grammar does not cover."""

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise UiBinaryError("a .uibinary is bytes")
    data = bytes(data)
    if not data:
        raise UiBinaryError("the file is empty")
    errors = []
    for dialect in _DIALECTS:
        try:
            tree = _decode_with(data, dialect)
        except UiBinaryError as exc:
            errors.append(f"{dialect}: {exc}")
            continue
        return UiBinaryDocument(tree, dialect, len(data))
    raise UiBinaryError("not a .uibinary this CDMW can read (" + "; ".join(errors) + ")")


def encode_uibinary(document: UiBinaryDocument) -> bytes:
    if document.dialect not in _DIALECTS:
        raise UiBinaryError(f"unknown override dialect {document.dialect!r}")
    writer = _Writer(document.dialect)
    try:
        _FILE.write(writer, document.data)
    except RecursionError as exc:
        raise UiBinaryError("the layout nests too deeply to write") from exc
    return bytes(writer.out)


def round_trip_identical(data: bytes) -> bool:
    return encode_uibinary(decode_uibinary(data)) == bytes(data)


def iter_nodes(document: UiBinaryDocument) -> Iterator[tuple[tuple, dict]]:
    """Every element node with its path: ``("root", i, j, ...)`` or ``("component", c, i, ...)``."""

    def walk(node, path):
        yield path, node
        for index, child in enumerate(node.get("children") or ()):
            if child is not None:
                yield from walk(child, path + (index,))

    root = document.root
    if root is not None:
        yield from walk(root, ("root",))
    for ci, component in enumerate(document.components):
        for index, child in enumerate(component.get("children") or ()):
            if child is not None:
                yield from walk(child, ("component", ci, index))
