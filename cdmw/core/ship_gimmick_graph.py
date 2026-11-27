"""Read-only resolver for a DLC ship part: ItemInfo -> GimmickInfo -> prefab tree -> assets.

Every shipped ship part names the dummy prefab `cd_t9999_empty` in `_prefabDataList`
(used only for its hull selectors); the real model sits behind the gimmick rows the item
binds:

* `ItemInfo._gimmickInfo`, the part's primary gimmick;
* `ItemInfo._dockingChildData`, one docking record (every sail: socket `B_GMK_05`);
* `ItemInfo._changeCharacterDockingChildDataList`, one record per hull socket (39
  figureheads, sterns and cannons; a cannon and its gun port gimmick).

Each GimmickInfo `_prefabPath` (`/object/cd_gimmick/...prefab`) is the file
`object/bin__/cd_gimmick/...prefab`. A prefab draws a rigged `.pac` through a
`SkinnedMeshComponent` (sails: its `.pac_xml` is `character/modelproperty/<same>.pac_xml`,
its cloth and collision `character/bin__/meshphysics|havokphysics/<same>.hkx`) or a
static mesh through a `MeshComponent` `.pami`, whose `<StaticMesh Path>` names the
`.pam`. Child prefabs are types named by their path; each instance carries its own
`_worldTransform` (scale xyz, rotation quaternion xyzw, translation xyz; an instance
whose transform is not stored sits at the identity).

Census of the installed game (2026-11-25): 102 parts, 172 gimmicks (one shared by two
cannons), 258 distinct prefab files (695 walks across the 102 trees) that all decode to
the end, 21 `.pac` and 150 `.pami`; 112
`.pami` name 1,100 textures the archives do not hold (stern lamps and decorations), which
the graph reports instead of failing on.

Pure: callers pass readers; nothing here opens an archive.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable, Mapping, Optional, Sequence, Union

from cdmw.core.compact_static import field_bytes, field_payload, read_compact_layout
from cdmw.core.item_layout import read_item_layout, replace_layout_fields
from cdmw.core.new_item_record import RecordError

__all__ = [
    "DOCK_FIELD",
    "DOCK_LIST_FIELD",
    "DockingBinding",
    "GimmickNode",
    "PrefabInstance",
    "PrefabNode",
    "ShipGraphError",
    "ShipPartGraph",
    "Transform",
    "append_docking_elements",
    "docking_bindings",
    "docking_element",
    "gimmick_prefab_value",
    "hull_selectors",
    "item_gimmick_family",
    "pac_companions",
    "prefab_file_for",
    "rebind_item_gimmicks",
    "resolve_ship_part",
    "set_hull_selectors",
]

DOCK_FIELD = "_dockingChildData"
DOCK_LIST_FIELD = "_changeCharacterDockingChildDataList"
_DOCK_OWNER = "DockingChildData"
#: The prefab every shipped ship part names in `_prefabDataList` for its hull selectors.
EMPTY_PREFAB_STEM = "cd_t9999_empty"
MAX_DEPTH = 8


class ShipGraphError(ValueError):
    """A row or prefab is not shaped like a shipped ship part's."""


# ----------------------------------------------------------------------------- ItemInfo side


@dataclass(frozen=True, slots=True)
class DockingBinding:
    """One docking record: which gimmick docks at which hull socket."""

    field: str
    index: int
    gimmick: int
    parent_socket: str
    child_socket: str
    slot_no: int
    slot_key: str
    #: Absolute span of the record's u32 `_gimmickInfoKey` inside the item row.
    gimmick_start: int
    #: Absolute span of the whole record inside the item row.
    start: int
    end: int


def _text(data: bytes) -> str:
    if len(data) < 4:
        return ""
    size = struct.unpack_from("<I", data)[0]
    return data[4:4 + size].decode("utf-8", "replace")


def _layout(raw: bytes, *, key_layout: Optional[str] = None):
    try:
        return read_item_layout(bytes(raw), key_layout=key_layout)
    except RecordError as exc:
        raise ShipGraphError(f"The item row cannot be read: {exc}") from exc


def docking_bindings(raw: bytes, *, key_layout: Optional[str] = None) -> tuple[DockingBinding, ...]:
    """Every docking record of an item row, single record first, with its byte spans."""

    layout = _layout(raw, key_layout=key_layout)
    records: dict[tuple[str, int], dict[str, tuple[int, int]]] = {}
    for member in layout.members:
        if member.owner != _DOCK_OWNER:
            continue
        if member.path and member.path[0] == DOCK_LIST_FIELD and len(member.path) >= 2:
            key = (DOCK_LIST_FIELD, int(member.path[1]))
        else:
            span = layout.fields.get(DOCK_FIELD)
            if span is None or not span.start <= member.span.start < span.end:
                continue
            key = (DOCK_FIELD, 0)
        records.setdefault(key, {})[member.name] = (member.span.start, member.span.end)
    result = []
    for (name, index), members in sorted(records.items(), key=lambda pair: (pair[0][0] != DOCK_FIELD, pair[0][1])):
        if "_gimmickInfoKey" not in members:
            raise ShipGraphError(f"{name}[{index}] has no gimmick key.")
        g0, g1 = members["_gimmickInfoKey"]
        if g1 - g0 != 4:
            raise ShipGraphError(f"{name}[{index}] has a gimmick key of {g1 - g0} bytes.")

        def text(member: str) -> str:
            span = members.get(member)
            return _text(raw[span[0]:span[1]]) if span else ""

        slot = members.get("_dockingEquipSlotNo")
        slot_no = int.from_bytes(raw[slot[0]:slot[1]], "little") if slot else 0
        result.append(DockingBinding(
            field=name, index=index, gimmick=int.from_bytes(raw[g0:g1], "little"),
            parent_socket=text("_attachParentSocketName"), child_socket=text("_attachChildSocketName"),
            slot_no=slot_no, slot_key=text("_dockingSlotKey"), gimmick_start=g0,
            start=min(span[0] for span in members.values()), end=max(span[1] for span in members.values())))
    return tuple(result)


def _u32(layout, name: str) -> int:
    payload = field_payload(layout, name)
    if payload is None or len(payload) != 4:
        return 0
    return int.from_bytes(payload, "little")


def item_gimmick_family(raw: bytes, *, key_layout: Optional[str] = None) -> tuple[int, ...]:
    """The part's gimmick keys: `_gimmickInfo` first, then each docking gimmick once."""

    layout = _layout(raw, key_layout=key_layout)
    keys = [_u32(layout, "_gimmickInfo")]
    keys += [binding.gimmick for binding in docking_bindings(raw, key_layout=key_layout)]
    return tuple(dict.fromkeys(key for key in keys if key))


def rebind_item_gimmicks(raw: bytes, mapping: Mapping[int, int], *, key_layout: Optional[str] = None) -> bytes:
    """The item row with every gimmick key in `mapping` replaced, nothing else changed.

    Covers `_gimmickInfo` and the gimmick key of every docking record. Every key of
    `mapping` must occur at least once, and the result is read back to prove only those
    words changed.
    """

    mapping = {int(old): int(new) for old, new in mapping.items()}
    if any(not 0 < value <= 0xFFFFFFFF for value in mapping.values()):
        raise ShipGraphError("A new gimmick key is out of range.")
    layout = _layout(raw, key_layout=key_layout)
    out = bytearray(raw)
    found = set()
    span = layout.fields.get("_gimmickInfo")
    primary = _u32(layout, "_gimmickInfo")
    if primary in mapping and span is not None:
        payload = field_payload(layout, "_gimmickInfo")
        offset = span.end - len(payload)
        struct.pack_into("<I", out, offset, mapping[primary])
        found.add(primary)
    sites = []
    for binding in docking_bindings(raw, key_layout=key_layout):
        if binding.gimmick in mapping:
            struct.pack_into("<I", out, binding.gimmick_start, mapping[binding.gimmick])
            found.add(binding.gimmick)
            sites.append(binding.gimmick_start)
    if found != set(mapping):
        missing = ", ".join(str(key) for key in sorted(set(mapping) - found))
        raise ShipGraphError(f"The item does not bind gimmick {missing}.")
    result = bytes(out)
    check = _layout(result, key_layout=key_layout)
    for name in layout.fields:
        if name in ("_gimmickInfo", DOCK_FIELD, DOCK_LIST_FIELD):
            continue
        if check.data(name) != layout.data(name):
            raise ShipGraphError(f"Rebinding gimmicks changed {name}.")
    return result


def docking_element(raw: bytes, binding: DockingBinding) -> bytes:
    return bytes(raw[binding.start:binding.end])


def append_docking_elements(raw: bytes, elements: Sequence[bytes], *, key_layout: Optional[str] = None) -> bytes:
    """The item row with records appended to its docking list (which must exist)."""

    if not elements:
        return bytes(raw)
    layout = _layout(raw, key_layout=key_layout)
    payload = field_payload(layout, DOCK_LIST_FIELD)
    if payload is None or len(payload) < 4:
        raise ShipGraphError("The part has no docking list to extend.")
    count = struct.unpack_from("<I", payload)[0]
    new = struct.pack("<I", count + len(elements)) + payload[4:] + b"".join(bytes(value) for value in elements)
    try:
        result = replace_layout_fields(layout, {DOCK_LIST_FIELD: field_bytes(layout, DOCK_LIST_FIELD, new)}).raw
    except RecordError as exc:
        raise ShipGraphError(f"The docking list could not be extended: {exc}") from exc
    if len([b for b in docking_bindings(result, key_layout=key_layout) if b.field == DOCK_LIST_FIELD]) != count + len(elements):
        raise ShipGraphError("The extended docking list does not read back.")
    return result


def hull_selectors(raw: bytes, *, key_layout: Optional[str] = None) -> tuple[int, ...]:
    """The worn prefab entry's hull selectors (`tribe_genders`), in row order."""

    from cdmw.core.iteminfo_behavior import read_behavior_fields

    try:
        prefabs = read_behavior_fields(bytes(raw), key_layout=key_layout)["prefabs"]
    except (RecordError, KeyError) as exc:
        raise ShipGraphError(f"The item's prefab list cannot be read: {exc}") from exc
    worn = [entry for entry in prefabs if entry["data_type"] == 0]
    if len(worn) != 1:
        raise ShipGraphError(f"The item has {len(worn)} worn prefab entries, not one.")
    return tuple(int(value) for value in worn[0]["tribe_genders"])


def set_hull_selectors(raw: bytes, selectors: Sequence[int], *, key_layout: Optional[str] = None) -> bytes:
    """The item row with its worn entry's hull selectors replaced."""

    from copy import deepcopy

    from cdmw.core.iteminfo_behavior import read_behavior_fields, set_behavior_fields

    prefabs = deepcopy(read_behavior_fields(bytes(raw), key_layout=key_layout)["prefabs"])
    worn = [entry for entry in prefabs if entry["data_type"] == 0]
    if len(worn) != 1:
        raise ShipGraphError(f"The item has {len(worn)} worn prefab entries, not one.")
    worn[0]["tribe_genders"] = [int(value) for value in dict.fromkeys(selectors)]
    try:
        return set_behavior_fields(bytes(raw), {"prefabs": prefabs}, key_layout=key_layout)
    except RecordError as exc:
        raise ShipGraphError(f"The hull list could not be written: {exc}") from exc


# ----------------------------------------------------------------------------- prefab side


@dataclass(frozen=True, slots=True)
class Transform:
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    rotation: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @classmethod
    def from_bytes(cls, raw: bytes) -> Optional["Transform"]:
        if len(raw) < 40:
            return None
        values = struct.unpack_from("<10f", raw)
        if any(not math.isfinite(value) for value in values):
            return None
        return cls(tuple(values[0:3]), tuple(values[3:7]), tuple(values[7:10]))  # type: ignore[arg-type]

    def matrix(self) -> tuple[float, ...]:
        """Row-major 4x4 (scale, then rotation, then translation)."""

        x, y, z, w = self.rotation
        norm = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
        x, y, z, w = x / norm, y / norm, z / norm, w / norm
        sx, sy, sz = self.scale
        r = ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
             (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
             (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))
        tx, ty, tz = self.translation
        return (r[0][0] * sx, r[0][1] * sy, r[0][2] * sz, tx,
                r[1][0] * sx, r[1][1] * sy, r[1][2] * sz, ty,
                r[2][0] * sx, r[2][1] * sy, r[2][2] * sz, tz,
                0.0, 0.0, 0.0, 1.0)

    @property
    def is_identity(self) -> bool:
        return self == Transform()


def _compose(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(sum(a[row * 4 + k] * b[k * 4 + col] for k in range(4)) for row in range(4) for col in range(4))


@dataclass(frozen=True, slots=True)
class PrefabNode:
    """One prefab file and what it draws; `children` are its child prefab instances."""

    path: str
    exists: bool
    walk_complete: bool = False
    note: str = ""
    meshes: tuple[str, ...] = ()
    sidecars: tuple[str, ...] = ()
    companions: tuple[str, ...] = ()
    sockets: tuple[str, ...] = ()
    children: tuple["PrefabInstance", ...] = ()
    #: Paths this prefab (or a material file it names) needs that the archives lack.
    missing: tuple[str, ...] = ()
    #: (mesh, the `.pami` or `.pac_xml` that dresses it), read once while walking.
    mesh_materials: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class PrefabInstance:
    """A child prefab placed in its parent: the path as written and the decoded transform."""

    value: str
    transform: Transform
    node: PrefabNode


@dataclass(frozen=True, slots=True)
class GimmickNode:
    key: int
    role: str
    prefab_value: str
    prefab_file: str
    convert_item: int
    row_present: bool
    sockets: tuple[str, ...] = ()
    root: Optional[PrefabNode] = None


@dataclass(frozen=True, slots=True)
class ShipPartGraph:
    item_key: int
    string_key: str
    slot: str
    selectors: tuple[int, ...]
    gimmicks: tuple[GimmickNode, ...]
    bindings: tuple[DockingBinding, ...]
    #: Archive paths a material or prefab names that the archives do not hold.
    missing: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def pipeline(self) -> str:
        from cdmw.domain.ship_parts.catalog import PIPELINE_RIGGED, PIPELINE_STATIC

        return PIPELINE_RIGGED if any(path.endswith(".pac") for path in self.meshes()) else PIPELINE_STATIC

    @property
    def docking_form(self) -> str:
        from cdmw.domain.ship_parts.hulls import DOCKING_LIST, DOCKING_NONE, DOCKING_SINGLE

        if any(b.field == DOCK_LIST_FIELD for b in self.bindings):
            return DOCKING_LIST
        return DOCKING_SINGLE if self.bindings else DOCKING_NONE

    @property
    def gimmick_keys(self) -> tuple[int, ...]:
        return tuple(node.key for node in self.gimmicks)

    @property
    def sockets(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(b.parent_socket for b in self.bindings if b.parent_socket))

    def nodes(self, gimmick: int = 0) -> tuple[PrefabNode, ...]:
        """Every prefab file of the part (or of one gimmick), each once, parents first."""

        seen: dict[str, PrefabNode] = {}

        def walk(node: PrefabNode):
            if node.path in seen:
                return
            seen[node.path] = node
            for child in node.children:
                walk(child.node)

        for item in self.gimmicks:
            if item.root is not None and (not gimmick or item.key == gimmick):
                walk(item.root)
        return tuple(seen.values())

    def meshes(self, gimmick: int = 0) -> tuple[str, ...]:
        return tuple(dict.fromkeys(path for node in self.nodes(gimmick) for path in node.meshes))

    def sidecars(self, gimmick: int = 0) -> tuple[str, ...]:
        return tuple(dict.fromkeys(path for node in self.nodes(gimmick) for path in node.sidecars))

    def files(self) -> tuple[str, ...]:
        """Every archive file the part draws from: prefabs, materials, meshes and companions."""

        out = []
        for node in self.nodes():
            if node.exists:
                out.append(node.path)
            out += node.sidecars
            out += node.meshes
            out += node.companions
        return tuple(dict.fromkeys(out))

    def placements(self, gimmick: int = 0) -> tuple[tuple[str, tuple[float, ...], str], ...]:
        """(mesh path, world matrix, owning prefab) for every mesh instance, root meshes first."""

        identity = Transform().matrix()
        out = []

        def walk(node: PrefabNode, matrix, depth):
            for mesh in node.meshes:
                out.append((mesh, matrix, node.path))
            if depth >= MAX_DEPTH:
                return
            for child in node.children:
                walk(child.node, _compose(matrix, child.transform.matrix()), depth + 1)

        for item in self.gimmicks:
            if item.root is not None and (not gimmick or item.key == gimmick):
                walk(item.root, identity, 0)
                if not gimmick:
                    break  # the primary gimmick is what the part looks like
        return tuple(out)


def _normal(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").lower()


def prefab_file_for(value: str) -> str:
    """`/object/cd_gimmick/x.prefab` -> `object/bin__/cd_gimmick/x.prefab`."""

    text = _normal(value)
    head, _, rest = text.partition("/")
    if not head or not rest or not text.endswith(".prefab"):
        raise ShipGraphError(f"{value!r} is not a prefab path.")
    return text if rest.startswith("bin__/") else f"{head}/bin__/{rest}"


def pac_companions(pac: str) -> tuple[str, str, str]:
    """(`.pac_xml`, meshphysics `.hkx`, havokphysics `.hkx`) beside a `character/model/` `.pac`."""

    path = _normal(pac)
    prefix = "character/model/"
    if not path.startswith(prefix) or not path.endswith(".pac"):
        return (path + "_xml", "", "")
    rel = path[len(prefix):-4]
    return (f"character/modelproperty/{rel}.pac_xml", f"character/bin__/meshphysics/{rel}.hkx",
            f"character/bin__/havokphysics/{rel}.hkx")


def gimmick_prefab_value(raw: bytes, *, key_layout: Optional[str] = None) -> tuple[str, int]:
    """(`_prefabPath`, `_convertItemInfo`) of a GimmickInfo row."""

    try:
        layout = read_compact_layout(bytes(raw), "gimmickinfo", key_layout=key_layout)
    except RecordError as exc:
        raise ShipGraphError(f"The gimmick row cannot be read: {exc}") from exc
    payload = field_payload(layout, "_prefabPath") or b""
    if len(payload) < 4 or struct.unpack_from("<I", payload)[0] != len(payload) - 4:
        raise ShipGraphError("The gimmick names no prefab.")
    return payload[4:].decode("utf-8"), _u32(layout, "_convertItemInfo")


Reader = Callable[[str], Optional[bytes]]


class _Walker:
    def __init__(self, read: Reader, has: Callable[[str], bool]):
        self.read, self.has = read, has
        self.cache: dict[str, PrefabNode] = {}
        self.missing: list[str] = []
        self.notes: list[str] = []
        self.sidecar_cache: dict[str, tuple[str, tuple[str, ...]]] = {}

    def lack(self, path: str) -> None:
        if path not in self.missing:
            self.missing.append(path)

    def sidecar(self, path: str) -> tuple[str, tuple[str, ...]]:
        """(mesh a `.pami` names, textures) of a material file; unreadable -> ("", ())."""

        if path in self.sidecar_cache:
            return self.sidecar_cache[path]
        from cdmw.core.pami_material import MaterialSidecarError, read_material_sidecar

        data = self.read(path)
        result = ("", ())
        if data is None:
            self.lack(path)
        else:
            try:
                sidecar = read_material_sidecar(data, path)
                result = (_normal(sidecar.static_mesh), tuple(_normal(p) for p in sidecar.texture_paths))
            except MaterialSidecarError as exc:
                self.notes.append(f"{path}: {exc}")
        for texture in result[1]:
            if texture and not self.has(texture):
                self.lack(texture)
        self.sidecar_cache[path] = result
        return result

    def node(self, path: str, depth: int = 0, stack: tuple[str, ...] = ()) -> PrefabNode:
        if path in self.cache:
            return self.cache[path]
        if path in stack or depth > MAX_DEPTH:
            self.notes.append(f"{path}: child prefabs nest deeper than {MAX_DEPTH} levels or loop; not followed.")
            return PrefabNode(path, exists=True, note="not followed")
        data = self.read(path)
        if data is None:
            self.lack(path)
            node = PrefabNode(path, exists=False, note="not in the archives", missing=(path,))
            self.cache[path] = node
            return node
        from cdmw.core.prefab_binary import PrefabBinaryError, decode_prefab_binary

        try:
            document = decode_prefab_binary(bytes(data))
        except PrefabBinaryError as exc:
            node = PrefabNode(path, exists=True, note=f"cannot be decoded: {exc}")
            self.cache[path] = node
            return node
        meshes, sidecars, companions, sockets, children, missing = [], [], [], [], [], []
        dressed: list[tuple[str, str]] = []

        def lack(value: str) -> None:
            self.lack(value)
            if value not in missing:
                missing.append(value)

        for item in document.resource_strings():
            resource = _normal(item.text)
            if resource.endswith((".pami", ".pac_xml")):
                sidecars.append(resource)
            elif resource.endswith(".pac"):
                meshes.append(resource)
                pac_xml, mesh_physics, havok = pac_companions(resource)
                for companion in (mesh_physics, havok):
                    if companion and self.has(companion):
                        companions.append(companion)
                if self.has(pac_xml):
                    sidecars.append(pac_xml)
                    dressed.append((resource, pac_xml))
                else:
                    lack(pac_xml)
                if not self.has(resource):
                    lack(resource)
            elif resource.endswith((".pam", ".pamlod")):
                meshes.append(resource)
        for sidecar in list(sidecars):
            if not self.has(sidecar):
                lack(sidecar)
                continue
            if sidecar.endswith(".pami"):
                mesh, _textures = self.sidecar(sidecar)
                if mesh:
                    meshes.append(mesh)
                    dressed.append((mesh, sidecar))
                    if not self.has(mesh):
                        lack(mesh)
                    lod = mesh[:-4] + ".pamlod" if mesh.endswith(".pam") else ""
                    if lod and self.has(lod):
                        companions.append(lod)
            else:
                self.sidecar(sidecar)
            for texture in self.sidecar_cache.get(sidecar, ("", ()))[1]:
                if texture and not self.has(texture):
                    lack(texture)
        for mesh in meshes:
            stem = mesh.rsplit(".", 1)[0]
            if self.has(stem + ".pbd"):
                companions.append(stem + ".pbd")
        for obj in document.objects:
            if obj.component_type == "TransformSocket":
                sockets += [text.text for text in obj.texts if text.text]
            if obj.component_type.startswith("/") and obj.component_type.lower().endswith(".prefab"):
                transform = Transform()
                for number in obj.numbers:
                    if number.name == "_worldTransform":
                        transform = Transform.from_bytes(number.raw) or Transform()
                try:
                    child_path = prefab_file_for(obj.component_type)
                except ShipGraphError:
                    continue
                child = self.node(child_path, depth + 1, stack + (path,))
                children.append(PrefabInstance(obj.component_type, transform, child))
        note = "" if document.walk_complete else f"decoded {document.walk_progress:.0%}: {document.walk_note}"
        node = PrefabNode(path, exists=True, walk_complete=document.walk_complete, note=note,
                          meshes=tuple(dict.fromkeys(meshes)), sidecars=tuple(dict.fromkeys(sidecars)),
                          companions=tuple(dict.fromkeys(companions)), sockets=tuple(dict.fromkeys(sockets)),
                          children=tuple(children), missing=tuple(missing),
                          mesh_materials=tuple(dict.fromkeys(dressed)))
        self.cache[path] = node
        return node


def resolve_ship_part(
    raw: bytes,
    *,
    slot: str,
    gimmick_row: Callable[[int], Optional[bytes]],
    read: Reader,
    has: Optional[Callable[[str], bool]] = None,
    walker: Optional[_Walker] = None,
    key_layout: Optional[str] = None,
    gimmick_key_layout: Optional[Union[str, Callable[[int], Optional[str]]]] = None,
    string_key: str = "",
) -> ShipPartGraph:
    """The whole graph of one ship part. `walker` shares decoded prefabs across parts."""

    from cdmw.core.iteminfo_row import parse_iteminfo_row

    has = has or (lambda path: read(path) is not None)
    walk = walker or _Walker(read, has)
    try:
        row = parse_iteminfo_row(bytes(raw), string_key=string_key, key_layout=key_layout)
    except Exception as exc:  # noqa: BLE001  (the row parser raises several kinds)
        raise ShipGraphError(f"The item row cannot be read: {exc}") from exc
    bindings = docking_bindings(raw, key_layout=key_layout)
    family = item_gimmick_family(raw, key_layout=key_layout)
    layout = _layout(raw, key_layout=key_layout)
    primary = _u32(layout, "_gimmickInfo")
    nodes, notes = [], []
    notes_before = len(walk.notes)
    for key in family:
        gimmick = gimmick_row(key)
        sockets = tuple(dict.fromkeys(b.parent_socket for b in bindings if b.gimmick == key and b.parent_socket))
        role = "primary" if key == primary else "docking"
        if gimmick is None:
            notes.append(f"Gimmick {key} is not in the gimmick table.")
            nodes.append(GimmickNode(key, role, "", "", 0, False, sockets))
            continue
        try:
            g_layout = gimmick_key_layout(key) if callable(gimmick_key_layout) else gimmick_key_layout
            value, convert = gimmick_prefab_value(gimmick, key_layout=g_layout)
            prefab = prefab_file_for(value)
        except ShipGraphError as exc:
            notes.append(f"Gimmick {key}: {exc}")
            nodes.append(GimmickNode(key, role, "", "", 0, True, sockets))
            continue
        nodes.append(GimmickNode(key, role, value, prefab, convert, True, sockets, walk.node(prefab)))
    try:
        selectors = hull_selectors(raw, key_layout=key_layout)
    except ShipGraphError as exc:
        selectors = ()
        notes.append(str(exc))
    return ShipPartGraph(item_key=row.key, string_key=row.string_key, slot=str(slot), selectors=selectors,
                         gimmicks=tuple(nodes), bindings=bindings, missing=_part_missing(walk, nodes),
                         notes=tuple(notes) + tuple(walk.notes[notes_before:]))


def _part_missing(walk: _Walker, nodes: Iterable[GimmickNode]) -> tuple[str, ...]:
    """The missing paths one part's own tree reaches (a shared walker records every part's)."""

    reached: list[str] = []
    seen: set[str] = set()

    def visit(node: PrefabNode):
        if node.path in seen:
            return
        seen.add(node.path)
        reached.extend(node.missing)
        for child in node.children:
            visit(child.node)

    for node in nodes:
        if node.root is not None:
            visit(node.root)
    return tuple(dict.fromkeys(reached))


def new_walker(read: Reader, has: Callable[[str], bool]) -> _Walker:
    return _Walker(read, has)
