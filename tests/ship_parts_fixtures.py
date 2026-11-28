"""A small synthetic DLC ship-parts game: owned rows and files, no shipped bytes.

Four parts, shaped like the shipped families:

* `SAIL` 1005571, ShipSail on the small hull, one docking record at `B_GMK_05`, a rigged
  `.pac` with its `.pac_xml` and both physics `.hkx` files;
* `PROW` 1005584, ShipFigurehead on the standard hull, two gimmicks (an index variant),
  a docking list, a `.pami` static mesh and a child prefab at a transform;
* `CANNON` 1005569, ShipCannon on the large hull, docking at sockets A and B;
* `TURTLE` 1006890, ShipCannon on the turtle ship, docking at socket W.

Prefab files are JSON stand-ins; :func:`install_fake_prefabs` makes the prefab decoder and
the two prefab rewriters read and write them, so these tests prove the planning rules.
The real binary decoding and rewriting is proven by the read-only `real_game` sweep.
"""

from __future__ import annotations

import json
import struct
from types import SimpleNamespace

from cdmw.core.iteminfo_behavior import write_value
from cdmw.core.paloc_format import LocalizationEntry, LocalizationTable, encode_paloc
from cdmw.domain.new_item.item_behavior import DOCKING
from cdmw.domain.ship_parts.catalog import hull
from cdmw.models import ArchiveEntry
from tests.compact_item_fixtures import item, store, table, text
from tests.item_layout_fixtures import counted
from tests.test_gimmickinfo_patch_layout import gimmick

SAIL, PROW, CANNON, TURTLE = 1005571, 1005584, 1005569, 1006890
EQUIP = {11: "ShipSail", 12: "ShipFigurehead", 13: "ShipCannon", 14: "Upperbody"}
BIN = "gamedata/binarystaticinfo__/bin/"
PALOC = "gamedata/stringtable/binary__/eng/item.paloc"
SAIL_PAC = "character/model/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001.pac"
SAIL_XML = "character/modelproperty/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001.pac_xml"
SAIL_CLOTH = "character/bin__/meshphysics/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001.hkx"
SAIL_HAVOK = "character/bin__/havokphysics/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001.hkx"
PROW_PAMI = "object/00_common/gimmick/ship/cd_gimmick_ship_bowdeco_0001.pami"
PROW_PAM = "object/00_common/gimmick/ship/cd_gimmick_ship_bowdeco_0001.pam"
PROW_LAMP_PAMI = "object/00_common/gimmick/lamp/cd_gimmick_ship_lamp_0001.pami"
PROW_LAMP_PAM = "object/00_common/gimmick/lamp/cd_gimmick_ship_lamp_0001.pam"
CANNON_PAMI = "object/00_common/gimmick/ship/cd_gimmick_ship_cannon_0001.pami"
CANNON_PAM = "object/00_common/gimmick/ship/cd_gimmick_ship_cannon_0001.pam"
LAMP_CHILD = "/object/cd_gimmick/00_common/lamp/gimmick_ship_lamp_0001.prefab"

PAMI = """<StaticMeshInstance Version="1">
\t<StaticMesh Path="{mesh}"/>
\t<MaterialData>
\t\t<Material PrimitiveName="{material}">
\t\t\t<Common MaterialName="Standard"><RepresentColor x="0.5" y="0.4" z="0.3"/></Common>
\t\t\t<Parameters>
\t\t\t\t<MaterialParameterTexture Name="_baseColorTexture" Value="{texture}"/>
\t\t\t\t<MaterialParameterColor Name="_tintColor" Value="0.600000 0.600000 0.600000"/>
\t\t\t</Parameters>
\t\t</Material>
\t</MaterialData>
</StaticMeshInstance>
"""
PAC_XML = ("\ufeff<SkinnedMeshPropertyCommon ReflectObjectXMLDataVersion=\"9\" "
           "_physicsFileName=\"character/model/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001.hkt\"/>\n"
           "<ModelPropertyList><ModelProperty Index=\"0\">\n"
           "<SkinnedMeshMaterialWrapper ItemID=\"1\" _subMeshName=\"sail_cloth\">"
           "<Material Name=\"_resourceMaterial\" _materialName=\"SkinnedMeshSail_Ver2\">\n"
           "<MaterialParameterTexture StringItemID=\"_baseColorTexture\" _name=\"_baseColorTexture\" Index=\"0\">"
           "<ResourceReferencePath_ITexture Name=\"_value\" _path=\"character/texture/sail.dds\"/></MaterialParameterTexture>\n"
           "<MaterialParameterColor StringItemID=\"_tintColorR\" _name=\"_tintColorR\" _value=\"#f2f2f2ff\" Index=\"6\"/>\n"
           "</Material></SkinnedMeshMaterialWrapper></ModelProperty></ModelPropertyList>\n")


def prefab(resources=(), children=(), sockets=()):
    """A JSON stand-in prefab: resources, child instances `(value, [10 floats])` and sockets."""

    return b"PREFAB" + json.dumps({"resources": list(resources), "children": [list(c) for c in children],
                                    "sockets": list(sockets)}).encode()


def _doc(data: bytes):
    if not bytes(data).startswith(b"PREFAB"):
        from cdmw.core.prefab_binary import PrefabBinaryError

        raise PrefabBinaryError("not a fixture prefab")
    body = json.loads(bytes(data)[6:])
    strings = tuple(SimpleNamespace(text=value) for value in body["resources"])
    objects = []
    for value, transform in body["children"]:
        numbers = (SimpleNamespace(name="_worldTransform", raw=struct.pack("<10f", *transform)),) if transform else ()
        objects.append(SimpleNamespace(component_type=value, numbers=numbers, texts=()))
    for name in body["sockets"]:
        objects.append(SimpleNamespace(component_type="TransformSocket", numbers=(), texts=(SimpleNamespace(text=name),)))
    return SimpleNamespace(resource_strings=lambda: strings, objects=tuple(objects), walk_complete=True,
                           walk_progress=1.0, walk_note="", types=())


def install_fake_prefabs(monkeypatch):
    import cdmw.services.atmosphere_service  # bind the real prefab decoder before patching
    import cdmw.core.prefab_binary as binary
    import cdmw.core.prefab_binary_edit as edit

    def rewrite(data, replacements):
        body = json.loads(bytes(data)[6:])
        wanted = {key.lower(): value for key, value in replacements.items()}
        body["resources"] = [wanted.get(value.lower(), value) for value in body["resources"]]
        return SimpleNamespace(data=b"PREFAB" + json.dumps(body).encode())

    def rename(data, replacements):
        body = json.loads(bytes(data)[6:])
        for child in body["children"]:
            if child[0] in replacements:
                if len(replacements[child[0]]) != len(child[0]):
                    raise edit.PrefabEditError("length")
                child[0] = replacements[child[0]]
        return b"PREFAB" + json.dumps(body).encode()

    monkeypatch.setattr(binary, "decode_prefab_binary", _doc)
    monkeypatch.setattr(edit, "rewrite_prefab_paths_any_length", rewrite)
    monkeypatch.setattr(edit, "rename_nested_prefab_types", rename)


def docking(gimmick_key: int, socket: str) -> bytes:
    value = dict(gimmick=gimmick_key, character=0, item=0, parent_socket=socket, child_socket="",
                 docking_tags=[0, 0, 0, 0], equipment_slot=65535, spawn_distance=0, equip_gimmick=False,
                 damage_parent=False, body_part=False, docking_type=0, summoner_team=False, player_only=False,
                 npc_only=0, sync_break_parent=False, hit_part=0, detected_by_npc=False, bag_docking=False,
                 collision=False, disable_other_gimmick_collision=False, slot_key="", inherit_summoner=False,
                 summon_tags=[0, 0, 0, 0], animation_root_bone="")
    return write_value(DOCKING, value, generation="compact")


def _prefab_entry(selectors, kind=0):
    return (struct.pack("<3f", 1, 1, 1) + counted((111 + kind,)) + counted(()) + counted((), "H")
            + counted(selectors) + struct.pack("<IBBB", 0, 0, 0, kind))


def ship_item(key, name, equip, gimmick_key, hulls, *, dock=None, dock_list=()):
    selectors = tuple(hull(value).selector for value in hulls)
    prefabs = struct.pack("<I", 2) + _prefab_entry(selectors) + _prefab_entry((), 3)
    fields = {
        "_equipTypeInfo": struct.pack("<I", equip),
        "_gimmickInfo": struct.pack("<I", gimmick_key), "_prefabDataList": prefabs,
        "_dockingChildData": b"\1" + docking(*dock) if dock else b"\0",
        "_changeCharacterDockingChildDataList": (b"\1" + struct.pack("<I", len(dock_list))
                                                 + b"".join(docking(*value) for value in dock_list)) if dock_list else b"\0",
    }
    from cdmw.core.iteminfo_row import clone_iteminfo_row, parse_iteminfo_row

    raw = item(fields=fields)
    row = parse_iteminfo_row(raw)
    from cdmw.domain.new_item.allocation import localization_keys

    name_key, desc_key = localization_keys(key)
    return clone_iteminfo_row(row, key=key, string_key=name, name_key=str(name_key), desc_key=str(desc_key))


def ship_gimmick(key, name, prefab_value, item_key):
    from cdmw.core.ship_part_records import gimmick_text_key

    text_key = gimmick_text_key(key)
    return gimmick(key, name, fields={"_prefabPath": text(prefab_value),
                                      "_gimmickName": b"\x20" + struct.pack("<Q", text_key) + text(str(text_key)),
                                      "_convertItemInfo": struct.pack("<I", item_key)})


class Game:
    """Files by path, archive entries for them, and a :class:`ShipPartsSource` over them."""

    def __init__(self, root):
        self.root = root
        self.files: dict[str, bytes] = {}
        items = [
            (SAIL, ship_item(SAIL, "item_smallship_sail_open_0001", 11, 1012326, ("small",), dock=(1012326, "B_GMK_05"))),
            (PROW, ship_item(PROW, "item_ship_bowdeco_0001", 12, 1012188, ("standard",),
                             dock_list=((1012188, "Bow_00"), (1013602, "Bow_01")))),
            (CANNON, ship_item(CANNON, "Item_ship_cannon_0001", 13, 1012337, ("large",),
                               dock_list=((1012337, "Socket_A"), (1012337, "Socket_B")))),
            (TURTLE, ship_item(TURTLE, "Item_turtleship_cannon_0001", 13, 1012500, ("turtleship",),
                               dock_list=((1012500, "Socket_W"),))),
            (1001, ship_item(1001, "Not_a_ship", 14, 0, ())),
        ]
        gimmicks = [
            (1012326, ship_gimmick(1012326, "gimmick_smallship_sail", "/object/cd_gimmick/00_common/ships/gimmick_smallship_sail_open_0001.prefab", SAIL)),
            (1012188, ship_gimmick(1012188, "gimmick_ship_bowdeco", "/object/cd_gimmick/00_common/ships/gimmick_ship_bowdeco_0001.prefab", PROW)),
            (1013602, ship_gimmick(1013602, "gimmick_ship_bowdeco_2", "/object/cd_gimmick/00_common/ships/gimmick_ship_bowdeco_0001_index0002.prefab", 0)),
            (1012337, ship_gimmick(1012337, "gimmick_ship_cannon", "/object/cd_gimmick/00_common/trap/gimmick_ship_cannon_0001.prefab", CANNON)),
            (1012500, ship_gimmick(1012500, "gimmick_turtle_cannon", "/object/cd_gimmick/00_common/trap/gimmick_turtleship_cannon_0001.prefab", TURTLE)),
        ]
        self.tables = {}
        for stem, rows in (("iteminfo.dlc_01", items), ("gimmickinfo.dlc_01", gimmicks), ("iteminfo", []),
                           ("gimmickinfo", []),
                           ("storeinfo.dlc_01", [(14642, store(14642, "Store_Del_Shipitem_01", [CANNON]))]),
                           ("storeinfo", []),
                           ("equiptypeinfo", [(key, struct.pack("<I", key) + text(name)) for key, name in EQUIP.items()]),
                           ("statusinfo", [(1000002, struct.pack("<I", 1000002) + text("MoveSpeedLevel_Ship"))])):
            body, header = table(rows, 2 if stem.startswith("storeinfo") else 4)
            self.add(f"{BIN}{stem}.staticinfobody", body)
            self.add(f"{BIN}{stem}.staticinfoheader", header)
            self.tables[stem] = (f"{BIN}{stem}.staticinfobody", f"{BIN}{stem}.staticinfoheader")
        self.add("object/bin__/cd_gimmick/00_common/ships/gimmick_smallship_sail_open_0001.prefab",
                 prefab([SAIL_PAC], sockets=["FX_01_Socket"]))
        for path in (SAIL_PAC, SAIL_CLOTH, SAIL_HAVOK):
            self.add(path, b"PAR " + path.encode())
        self.add(SAIL_XML, PAC_XML.encode("utf-8"))
        self.add("object/bin__/cd_gimmick/00_common/ships/gimmick_ship_bowdeco_0001.prefab",
                 prefab([PROW_PAMI], children=[(LAMP_CHILD, [1, 1, 1, 0, 0, 0, 1, 0.5, 2.0, -1.0])]))
        self.add("object/bin__/cd_gimmick/00_common/ships/gimmick_ship_bowdeco_0001_index0002.prefab", prefab([PROW_PAMI]))
        self.add("object/bin__/cd_gimmick/00_common/lamp/gimmick_ship_lamp_0001.prefab", prefab([PROW_LAMP_PAMI]))
        self.add(PROW_PAMI, PAMI.format(mesh=PROW_PAM, material="prow_wood", texture="object/texture/wood.dds").encode())
        self.add(PROW_LAMP_PAMI, PAMI.format(mesh=PROW_LAMP_PAM, material="lamp_glass",
                                             texture="object/texture/lamp_missing.dds").encode())
        self.add("object/texture/wood.dds", b"DDS wood")
        self.add("character/texture/sail.dds", b"DDS sail")
        for path in (PROW_PAM, PROW_LAMP_PAM, CANNON_PAM):
            self.add(path, b"PAR " + path.encode())
        self.add("object/bin__/cd_gimmick/00_common/trap/gimmick_ship_cannon_0001.prefab", prefab([CANNON_PAMI]))
        self.add("object/bin__/cd_gimmick/00_common/trap/gimmick_turtleship_cannon_0001.prefab", prefab([CANNON_PAMI]))
        self.add(CANNON_PAMI, PAMI.format(mesh=CANNON_PAM, material="iron", texture="object/texture/wood.dds").encode())
        english = LocalizationTable(entries=(LocalizationEntry(category=0, key="1", text="Sail", reserved=0),))
        self.add(PALOC, encode_paloc(english))

    def add(self, path: str, data: bytes) -> None:
        self.files[path] = bytes(data)

    def entry(self, path: str):
        if path not in self.files:
            return None
        folder = self.root / ("dlc/dlc_01/0001" if ".dlc_01." in path or "ship" in path else "0000")
        folder.mkdir(parents=True, exist_ok=True)
        return ArchiveEntry(path, folder / "0.pamt", folder / "0.paz", 0, 1, 1, 0, 0)

    def source(self, overlay=None):
        from cdmw.services.ship_parts_service import ShipPartsSource

        return ShipPartsSource(entry_of=self.entry, read_game=self.files.__getitem__, tables=self.tables,
                               status_names={1000002: "MoveSpeedLevel_Ship"}, equip_type_names=EQUIP,
                               display_names={SAIL: "Small Sail"}, item_paloc={"eng": PALOC}, overlay=overlay or {})


def tables_path(stem: str, *, header: bool = False) -> str:
    return f"{BIN}{stem}.{'staticinfoheader' if header else 'staticinfobody'}"
