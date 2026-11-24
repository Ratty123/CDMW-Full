"""Read and edit the values an environment preset prefab sets, in place.

An environment preset (``weather.prefab``, ``preset_outdoor_normal_01.prefab``,
...) is a scene object holding a ``WeatherComponent`` and/or a
``ScenePostProcessingComponent``. Their settings live in pointees read by
their stated type -- ``WeatherConstant``, ``AtmosphereConstant``,
``SeaConstant``, ``ScenePostProcessing`` and the three tonemapping parameter
types -- plus ``MaterialParameter*`` elements of the post-processing materials.

Each pointee serialises only the members its presence mask selects. A member
it omits is *inherited*: the game's own default (or a blended preset) decides
it. This module edits only values the file already stores, so nothing moves;
adding or removing a member is :mod:`cdmw.core.prefab_presence_edit`'s job.

Fields are addressed by key, never by offset, because offsets move when
another edit resizes the file and because member names repeat across types
(``_contrast`` is both a ``ScenePostProcessing`` and a ``GTToneMappingParam``
member):

* ``WeatherConstant._cloudiness`` -- a member of a stated pointee;
* ``ScenePostProcessingComponent._priority`` -- a component's own member;
* ``material:PostProcessUber_CD._borderColor`` -- a material parameter;
* ``texture:WeatherConstant._climateTexture1`` or
  ``texture:material:PostProcessSky._moonTexture`` -- a linked texture path.

A key that repeats in one file (no shipped preset has one) takes ``#2``,
``#3``, ... in file order.

``_check__<member>`` companions are reported as a state of their value
field (``check``), never as fields of their own. Every one serialised in the 32
shipped presets stores ``00`` (2026-11-24 survey: 761 check-only, 69 with a
value, 92 values without one). The values that carry a stored check are the
generic ones ``weather.prefab`` also holds (``_cloudiness`` 0.5, ``_windSpeed``
2.0, ``_cloudFadeRange`` 5000, ``_seaBaseline`` 350); the values a preset is
evidently for (Seraphim's wind 60, ``ocean_tornado``'s rain and wind, the
outdoor presets' aerosol values) carry none. So a stored ``00`` check most
likely switches its value off. That is corpus-inferred and unproven in game.

Writes are fail-closed: a file whose walk does not complete, whose layout is
not determined, or that was not read by the group-list rules is refused.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional

from cdmw.core.prefab_binary import (
    INLINE_KINDS,
    READING_GROUP_LISTS,
    PrefabBinaryError,
    PrefabDocument,
    PrefabPointeeLayout,
    decode_prefab_binary,
    walk_is_determined,
)
from cdmw.core.prefab_binary_edit import PrefabEditError, PrefabPathEdit, rewrite_prefab_paths
from cdmw.domain.archives.prefab_values import decode_value, editable_kind, encode_value

#: Stated pointee types whose members are environment values.
VALUE_TYPES = frozenset({
    "WeatherConstant",
    "AtmosphereConstant",
    "SeaConstant",
    "ScenePostProcessing",
    "GTToneMappingParam",
    "HableFilmicToneMappingParam",
    "AcesFilmicToneMappingParam",
})
#: Components whose own inline members are shown too.
COMPONENT_TYPES = frozenset({"WeatherComponent", "ScenePostProcessingComponent"})
#: Pointee types whose omitted members can be added (see prefab_presence_edit).
PRESENCE_TYPES = frozenset({"WeatherConstant", "AtmosphereConstant", "SeaConstant", "ScenePostProcessing"})
EDITABLE_KINDS = frozenset({"bool", "float", "int", "float2", "float3", "float4", "color"})
CHECK_PREFIX = "_check__"

NOT_READ = "could not be read"
PARTLY_READ = "partly read"
UNDECIDED = "its layout cannot be decided from the file"
OLD_READING = "it was read by an older set of rules"
NOT_ENVIRONMENT = "it holds no environment settings"

CHECK_NONE = ""        # the type declares no _check__ companion
CHECK_ABSENT = "absent"
CHECK_STORED = "stored"  # serialised; every shipped one stores 00


class EnvironmentPrefabError(ValueError):
    """An environment preset edit that cannot be made; the message is for the user."""


@dataclass(frozen=True, slots=True)
class EnvironmentField:
    """One value a preset sets, or one it inherits (``present`` false)."""

    key: str
    owner_type: str
    member: str
    #: The member's declared type (``float``, ``Color``, ``int32``, ...).
    value_type: str
    kind: str
    #: The stored value; ``None`` when inherited.
    value: object
    #: Absolute offset of the stored bytes; ``-1`` when inherited.
    offset: int
    size: int
    present: bool = True
    #: The ``_check__`` companion's state (``CHECK_*``); ``stored`` (00) likely switches the value off.
    check: str = CHECK_NONE
    #: ``list/material`` for a material parameter, else ``""``.
    material: str = ""
    #: Whether an omitted value can be added (or a stored one removed).
    presence_editable: bool = False

    def to_data(self) -> dict[str, object]:
        value = list(self.value) if isinstance(self.value, tuple) else self.value
        return {"key": self.key, "type": self.owner_type, "member": self.member, "value_type": self.value_type,
                "kind": self.kind, "value": value, "present": self.present, "check": self.check,
                "material": self.material, "presence_editable": self.presence_editable}


@dataclass(frozen=True, slots=True)
class EnvironmentTexture:
    key: str
    owner_type: str
    member: str
    path: str
    offset: int

    def to_data(self) -> dict[str, object]:
        return {"key": self.key, "type": self.owner_type, "member": self.member, "path": self.path}


@dataclass(frozen=True, slots=True)
class EnvironmentPreset:
    """What one preset file sets."""

    fields: tuple[EnvironmentField, ...]
    textures: tuple[EnvironmentTexture, ...]
    #: '' when the file can be written, else why not (for the user).
    state: str
    types: tuple[str, ...] = ()
    _by_key: dict = field(default_factory=dict, compare=False, repr=False)

    def field(self, key: str) -> Optional[EnvironmentField]:
        if not self._by_key:
            self._by_key.update({item.key: item for item in self.fields})
        return self._by_key.get(key)

    def texture(self, key: str) -> Optional[EnvironmentTexture]:
        return next((item for item in self.textures if item.key == key), None)

    @property
    def present(self) -> tuple[EnvironmentField, ...]:
        return tuple(item for item in self.fields if item.present)

    def values(self) -> dict[str, object]:
        """``key -> value`` of every stored value."""
        return {item.key: item.value for item in self.fields if item.present}

    def to_data(self, *, include_inherited: bool = True) -> dict[str, object]:
        return {"state": self.state, "types": list(self.types),
                "fields": [item.to_data() for item in self.fields if include_inherited or item.present],
                "textures": [item.to_data() for item in self.textures]}


def write_state(data: bytes, document: Optional[PrefabDocument] = None) -> str:
    """'' when the preset may be written, else the reason."""

    data = bytes(data)
    if document is None:
        try:
            document = decode_prefab_binary(data)
        except (PrefabBinaryError, ValueError, IndexError):
            return NOT_READ
    if not document.walk_complete:
        return PARTLY_READ
    if document.reading != READING_GROUP_LISTS:
        return OLD_READING
    return "" if walk_is_determined(data) else UNDECIDED


def _unique(key: str, seen: dict[str, int]) -> str:
    count = seen.get(key, 0) + 1
    seen[key] = count
    return key if count == 1 else f"{key}#{count}"


def _materials(document: PrefabDocument) -> list[tuple[int, int, str]]:
    """``(start, end, 'list/name')`` of every Material element."""

    elements: dict[int, tuple[int, str]] = {}
    for collection in document.collections:
        for start, end in collection.elements:
            elements[start] = (end, collection.member_name)
    found = []
    for obj in document.objects:
        if obj.component_type != "Material" or obj.offset not in elements:
            continue
        end, member = elements[obj.offset]
        name = dict((key, item.text) for key, item in obj.values).get("_materialName", "")
        found.append((obj.offset, end, f"{member.lstrip('_')}/{name}" if member else name))
    return found


def _material_of(materials: list[tuple[int, int, str]], offset: int) -> str:
    best = None
    for start, end, name in materials:
        if start <= offset < end and (best is None or start >= best[0]):
            best = (start, name)
    return best[1] if best else ""


def _material_key_name(material: str) -> str:
    return material.split("/", 1)[-1] if material else ""


def read_environment_prefab(data: bytes) -> EnvironmentPreset:
    """Every environment value the preset stores, and the ones its types declare but it omits."""

    data = bytes(data)
    try:
        document = decode_prefab_binary(data)
    except (PrefabBinaryError, ValueError, IndexError) as exc:
        raise EnvironmentPrefabError(f"The preset could not be read: {exc}") from exc
    return environment_from_document(data, document)


def environment_from_document(data: bytes, document: PrefabDocument) -> EnvironmentPreset:
    state = write_state(data, document)
    types = {item.type_name: item for item in document.types}
    fields: list[EnvironmentField] = []
    textures: list[EnvironmentTexture] = []
    seen: dict[str, int] = {}
    seen_tex: dict[str, int] = {}
    claimed: set[tuple[int, int]] = set()
    layouts: list[PrefabPointeeLayout] = [item for item in document.pointee_layouts if item.type_name in VALUE_TYPES]
    layouts.sort(key=lambda item: item.start)
    member_spans: list[tuple[int, int, str, str]] = []  # (start, end, type, member) of selected non-inline members
    for layout in layouts:
        declared = types.get(layout.type_name)
        if declared is None:
            continue
        selected = {item.name for item in layout.members if item.selected}
        for span in layout.members:
            member = declared.members[span.index]
            if member.name.startswith(CHECK_PREFIX):
                continue
            if span.selected and member.flags not in INLINE_KINDS:
                member_spans.append((span.start, span.end, layout.type_name, member.name))
                continue
            if member.flags not in INLINE_KINDS or member.value_size <= 0:
                continue
            check_name = CHECK_PREFIX + member.name.lstrip("_")
            has_check = any(item.name == check_name for item in declared.members)
            check = (CHECK_STORED if check_name in selected else CHECK_ABSENT) if has_check else CHECK_NONE
            presence = layout.type_name in PRESENCE_TYPES
            if span.selected:
                raw = data[span.start:span.end]
                kind = editable_kind(member.type_name, raw, colors=True)
                if len(raw) != member.value_size or kind not in EDITABLE_KINDS:
                    continue
                claimed.add((span.start, span.end))
                fields.append(EnvironmentField(
                    _unique(f"{layout.type_name}.{member.name}", seen), layout.type_name, member.name,
                    member.type_name, kind, decode_value(member.type_name, raw), span.start, member.value_size,
                    True, check, "", presence))
            else:
                kind = editable_kind(member.type_name, b"\0" * member.value_size, colors=True)
                if kind not in EDITABLE_KINDS:
                    continue
                fields.append(EnvironmentField(
                    _unique(f"{layout.type_name}.{member.name}", seen), layout.type_name, member.name,
                    member.type_name, kind, None, -1, member.value_size, False, check, "", presence))
    materials = _materials(document)
    for obj in document.objects:
        owner = obj.component_type
        if owner in COMPONENT_TYPES:
            for number in obj.numbers:
                if (number.offset, number.end) in claimed:
                    continue
                if _inside(layouts, number.offset):
                    continue  # a member of a pointee the studio does not show (its _check__ flags, say)
                kind = editable_kind(number.type_name, number.raw, colors=True)
                if kind not in EDITABLE_KINDS:
                    continue
                fields.append(EnvironmentField(
                    _unique(f"{owner}.{number.name}", seen), owner, number.name, number.type_name, kind,
                    decode_value(number.type_name, number.raw), number.offset, len(number.raw)))
        elif owner.startswith("MaterialParameter"):
            names = dict((key, item.text) for key, item in obj.values if key == "_name")
            param = names.get("_name", "")
            material = _material_of(materials, obj.offset)
            if owner == "MaterialParameterTexture":
                for key, item in obj.values:
                    if key == "_value" and item in obj.resources:
                        textures.append(EnvironmentTexture(
                            _unique(f"texture:material:{_material_key_name(material)}.{param}", seen_tex),
                            owner, param, item.text, item.offset))
                continue
            stored = next((number for number in obj.numbers if number.name == "_value"), None)
            key = _unique(f"material:{_material_key_name(material)}.{param}", seen)
            if stored is None:
                fields.append(EnvironmentField(key, owner, param, _PARAM_TYPES.get(owner, ""),
                                               _PARAM_KINDS.get(owner, ""), None, -1, 0, False, CHECK_NONE,
                                               material))
                continue
            kind = editable_kind(stored.type_name, stored.raw, colors=True)
            if kind not in EDITABLE_KINDS:
                continue
            fields.append(EnvironmentField(key, owner, param, stored.type_name, kind,
                                           decode_value(stored.type_name, stored.raw), stored.offset,
                                           len(stored.raw), True, CHECK_NONE, material))
        # Textures held by the value types' pointees (climate maps, moss maps).
        for key_name, item in obj.values:
            if item not in obj.resources:
                continue
            for start, end, type_name, member in member_spans:
                if start <= item.offset < end:
                    textures.append(EnvironmentTexture(_unique(f"texture:{type_name}.{member}", seen_tex),
                                                       type_name, member, item.text, item.offset))
                    break
    declared_types = tuple(sorted({item.type_name for item in layouts} | {
        obj.component_type for obj in document.objects if obj.component_type in COMPONENT_TYPES}))
    if not declared_types and not state:
        state = NOT_ENVIRONMENT
    fields.sort(key=lambda item: (item.offset < 0, item.offset, item.key))
    textures.sort(key=lambda item: item.offset)
    return EnvironmentPreset(tuple(fields), tuple(textures), state, declared_types)


_PARAM_TYPES = {"MaterialParameterFloat": "float", "MaterialParameterFloat2": "float2",
                "MaterialParameterFloat3": "float3", "MaterialParameterFloat4": "float4",
                "MaterialParameterColor": "Color"}
_PARAM_KINDS = {"MaterialParameterFloat": "float", "MaterialParameterFloat2": "float2",
                "MaterialParameterFloat3": "float3", "MaterialParameterFloat4": "float4",
                "MaterialParameterColor": "color"}


def _inside(layouts: Iterable[PrefabPointeeLayout], offset: int) -> bool:
    return any(layout.start <= offset < layout.length_field for layout in layouts)


def check_value(kind: str, value: object, what: str) -> object:
    """``value`` in the shape ``kind`` stores, or :class:`EnvironmentPrefabError`."""

    if kind == "bool":
        if not isinstance(value, bool):
            raise EnvironmentPrefabError(f"{what} is yes or no (true/false).")
        return value
    if kind == "color":
        from cdmw.domain.archives.prefab_values import color_from_xml

        try:
            if isinstance(value, str):
                return color_from_xml(value)
            items = tuple(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise EnvironmentPrefabError(f"{what}: {exc}") from None
        if len(items) != 4 or any(isinstance(item, bool) or not isinstance(item, int) or not 0 <= item <= 255
                                  for item in items):
            raise EnvironmentPrefabError(f"{what} is a colour: four whole numbers from 0 to 255, or #RRGGBBAA.")
        return tuple(int(item) for item in items)
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) != int(value):
            raise EnvironmentPrefabError(f"{what} is a whole number.")
        return int(value)
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise EnvironmentPrefabError(f"{what} must be a finite number.")
        return float(value)
    if kind in ("float2", "float3", "float4"):
        count = int(kind[-1])
        try:
            items = tuple(value)  # type: ignore[arg-type]
        except TypeError:
            raise EnvironmentPrefabError(f"{what} needs {count} numbers.") from None
        if len(items) != count or any(isinstance(item, bool) or not isinstance(item, (int, float))
                                       or not math.isfinite(float(item)) for item in items):
            raise EnvironmentPrefabError(f"{what} needs {count} finite numbers.")
        return tuple(float(item) for item in items)
    raise EnvironmentPrefabError(f"{what} cannot be edited here.")


def same_value(kind: str, left: object, right: object) -> bool:
    """Do two values of ``kind`` agree (floats at float32 precision)?"""

    if left is None or right is None:
        return left is right
    if kind in ("float", "float2", "float3", "float4"):
        a = left if isinstance(left, tuple) else (left,)
        b = right if isinstance(right, tuple) else (right,)
        return len(a) == len(b) and all(
            math.isclose(float(x), float(y), rel_tol=1e-6, abs_tol=1e-7) for x, y in zip(a, b))
    return tuple(left) == tuple(right) if isinstance(left, tuple) and isinstance(right, (tuple, list)) else left == right


def _refuse_state(preset: EnvironmentPreset) -> None:
    if preset.state:
        raise EnvironmentPrefabError(f"This preset cannot be changed: {preset.state}.")


def apply_environment_values(data: bytes, values: Mapping[str, object]) -> bytes:
    """Write each ``key -> value`` into the bytes the preset already stores for it.

    Nothing moves. Refused when the preset cannot be written, a key is not a
    value the preset stores, or a value is the wrong shape. The result is read
    again: it is the same length, every byte outside the edited values is the
    same, every edited value reads back as asked and every other value as it was.
    """

    data = bytes(data)
    preset = read_environment_prefab(data)
    _refuse_state(preset)
    if not values:
        return data
    buffer = bytearray(data)
    spans: list[tuple[int, int]] = []
    wanted: dict[str, object] = {}
    for key, raw_value in values.items():
        item = preset.field(str(key))
        if item is None:
            raise EnvironmentPrefabError(f"{key} is not a value this preset has.")
        if not item.present:
            raise EnvironmentPrefabError(
                f"{key} is not set in this preset (it is inherited); turn on Override to add it.")
        value = check_value(item.kind, raw_value, item.key)
        try:
            encoded = encode_value(item.value_type, data[item.offset:item.offset + item.size], value)
        except (OverflowError, struct.error):
            raise EnvironmentPrefabError(f"{key}: the value is too large for this field.") from None
        except (TypeError, ValueError) as exc:
            raise EnvironmentPrefabError(f"{key}: {exc}") from exc
        if len(encoded) != item.size:
            raise EnvironmentPrefabError(f"{key} would change size.")
        buffer[item.offset:item.offset + item.size] = encoded
        spans.append((item.offset, item.size))
        wanted[item.key] = decode_value(item.value_type, encoded)
    patched = bytes(buffer)
    allowed = bytearray(len(data))
    for at, size in spans:
        allowed[at:at + size] = b"\1" * size
    if any(a != b and not allowed[index] for index, (a, b) in enumerate(zip(data, patched))):
        raise EnvironmentPrefabError("A byte outside the edited values changed.")
    verify_environment(patched, preset, values=wanted)
    return patched


def verify_environment(
    patched: bytes,
    before: EnvironmentPreset,
    *,
    values: Mapping[str, object] = (),  # type: ignore[assignment]
    textures: Mapping[str, str] = (),  # type: ignore[assignment]
    added: Iterable[str] = (),
    removed: Iterable[str] = (),
) -> EnvironmentPreset:
    """Read ``patched`` again and refuse it unless it holds exactly what was asked.

    Shares no arithmetic with the writers: it compares fields by key. Every
    key keeps its value unless ``values`` names it; ``added`` keys become
    present and ``removed`` ones inherited; textures keep their paths unless
    ``textures`` names them.
    """

    values = dict(values or {})
    textures = dict(textures or {})
    added, removed = set(added), set(removed)
    try:
        after = read_environment_prefab(patched)
    except EnvironmentPrefabError as exc:
        raise EnvironmentPrefabError(f"The edited preset does not read back: {exc}") from exc
    if after.state:
        raise EnvironmentPrefabError(f"The edited preset no longer reads cleanly: {after.state}.")
    keys_before = {item.key for item in before.fields}
    keys_after = {item.key for item in after.fields}
    if keys_before != keys_after:
        raise EnvironmentPrefabError("The edited preset does not read back with the same fields.")
    for item in before.fields:
        now = after.field(item.key)
        assert now is not None
        present = (item.present or item.key in added) and item.key not in removed
        if now.present != present:
            state = "set" if present else "inherited"
            raise EnvironmentPrefabError(f"{item.key} should read back as {state}.")
        if not present:
            continue
        expected = values.get(item.key, item.value)
        if expected is None:
            continue  # added without a value given: whatever bytes were added (checked by the caller)
        if not same_value(now.kind, now.value, expected):
            raise EnvironmentPrefabError(f"{item.key} reads back as {now.value!r}, not {expected!r}.")
    before_tex = {item.key: item.path for item in before.textures}
    after_tex = {item.key: item.path for item in after.textures}
    expected_tex = {key: textures.get(key, path) for key, path in before_tex.items()}
    if after_tex != expected_tex:
        raise EnvironmentPrefabError("The edited preset's texture paths do not read back as asked.")
    return after


def _valid_texture_path(path: str) -> str:
    text = str(path or "").replace("\\", "/").strip()
    if not text or text.startswith("/") or ".." in text.split("/") or not text.lower().endswith(".dds"):
        raise EnvironmentPrefabError(f"{path!r} is not a texture path (a game path ending in .dds).")
    if not text.isascii() or any(ch in text for ch in '<>:"|?*') or len(text) > 255:
        raise EnvironmentPrefabError(f"{path!r} is not a texture path the game can use.")
    return text


def swap_environment_textures(data: bytes, swaps: Mapping[str, str]) -> bytes:
    """Point linked textures at other ``.dds`` paths, relocating everything after them.

    ``swaps`` maps a texture key (``texture:...``) to its new path. The prefab
    rewriter moves every pointer and pointee length; the result is read again
    and every value and every other path must be unchanged.
    """

    data = bytes(data)
    preset = read_environment_prefab(data)
    _refuse_state(preset)
    edits: list[PrefabPathEdit] = []
    wanted: dict[str, str] = {}
    for key, path in swaps.items():
        texture = preset.texture(str(key))
        if texture is None:
            raise EnvironmentPrefabError(f"{key} is not a texture this preset links.")
        new_path = _valid_texture_path(path)
        if new_path == texture.path:
            continue
        edits.append(PrefabPathEdit(offset=texture.offset, old_text=texture.path, new_text=new_path))
        wanted[texture.key] = new_path
    if not edits:
        return data
    try:
        result = rewrite_prefab_paths(data, edits)  # type: ignore[arg-type]
    except PrefabEditError as exc:
        raise EnvironmentPrefabError(f"The texture paths could not be changed: {exc}") from exc
    verify_environment(result.data, preset, textures=wanted)
    return result.data


def build_environment_prefab(
    data: bytes,
    *,
    values: Mapping[str, object] = (),  # type: ignore[assignment]
    textures: Mapping[str, str] = (),  # type: ignore[assignment]
    presence: Mapping[str, bool] = (),  # type: ignore[assignment]
) -> bytes:
    """Apply presence changes, then values, then texture swaps; each step is verified on its own.

    ``presence`` maps a key to ``True`` (add the value, Override) or ``False``
    (remove it, Inherited). An added value takes its value from ``values``,
    which must name it.
    """

    data = bytes(data)
    values = dict(values or {})
    presence = dict(presence or {})
    if presence:
        try:
            from cdmw.core.prefab_presence_edit import apply_presence_changes
        except ImportError:
            raise EnvironmentPrefabError("This CDMW cannot add or remove preset values (Override / Inherited).") \
                from None

        data = apply_presence_changes(data, presence, values)
        # A removed value has nothing left to set. An added one was written with its value, and
        # setting it again is a no-op; one already present is set below like any other.
        values = {key: value for key, value in values.items() if presence.get(key) is not False}
    if values:
        data = apply_environment_values(data, values)
    if textures:
        data = swap_environment_textures(data, dict(textures))
    return data


__all__ = [
    "CHECK_ABSENT",
    "CHECK_NONE",
    "CHECK_STORED",
    "COMPONENT_TYPES",
    "EDITABLE_KINDS",
    "EnvironmentField",
    "EnvironmentPrefabError",
    "EnvironmentPreset",
    "EnvironmentTexture",
    "PRESENCE_TYPES",
    "VALUE_TYPES",
    "apply_environment_values",
    "build_environment_prefab",
    "check_value",
    "environment_from_document",
    "read_environment_prefab",
    "same_value",
    "swap_environment_textures",
    "verify_environment",
    "write_state",
]
