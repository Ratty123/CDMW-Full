"""Gates for model family discovery: ItemInfo row -> owned/borrowed parts -> files."""

from __future__ import annotations

import struct
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "tests"))

from cdmw.core import item_model_family  # noqa: E402
from cdmw.core.item_model_family import (  # noqa: E402
    ItemModelFamilyError,
    discover_item_model_family,
    find_icon_string,
    find_part_stems,
)
from cdmw.core.pappt_format import PartPrefabPart, PartPrefabRecord, PartPrefabTable  # noqa: E402
from cdmw.core.prefab_binary_edit import rewrite_prefab_paths_any_length  # noqa: E402
from cdmw.core.stringinfo_table import stringinfo_key  # noqa: E402
from test_prefab_binary_edit import _build as build_prefab  # noqa: E402

FOLDER = "1_pc/01_phm/weapon/01_onehandweapon"
MODEL_FOLDER = "1_pc/1_phm/weapon/1_onehandweapon"


def _record(stem: str, part: str = "CD_MainWeapon_Sword_R", folder: str = FOLDER) -> PartPrefabRecord:
    return PartPrefabRecord(stem=stem, folder=folder, sockets_path="x.xml", parts=(PartPrefabPart(part, 1),))


def _row(key: int, name: str, *texts: str, prefix: bytes = b"\x00" * 16) -> types.SimpleNamespace:
    """A stand-in with the four row attributes discovery reads: raw, prefix_end, key, string_key."""

    body = b"".join(struct.pack("<I", stringinfo_key(text)) for text in texts)
    return types.SimpleNamespace(raw=prefix + body + b"\x00" * 3, prefix_end=len(prefix), key=key, string_key=name)


class _Archive:
    """A dict of path -> payload standing in for the archives."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = {k.lower(): v for k, v in files.items()}

    def read(self, path: str):
        return self.files.get(path.lower())

    def exists(self, path: str) -> bool:
        return path.lower() in self.files


def _ziane_like():
    """A sword that owns `_r/_l` and borrows another sword's sheath, as Ziane's does."""

    pac_0109 = f"character/model/{MODEL_FOLDER}/cd_phm_01_sword_0109.pac"
    pac_0168_in = f"character/model/{MODEL_FOLDER}/cd_phm_01_sword_0168_in.pac"
    pappt = PartPrefabTable(records=(
        _record("cd_phm_01_sword_0109_r"), _record("cd_phm_01_sword_0109_l", "CD_MainWeapon_Sword_L"),
        _record("cd_phm_01_sword_0168_r_in_index01"), _record("cd_phm_01_sword_0168_l_in_index01"),
        _record("cd_phm_01_sword_0168_r"),
    ))
    texts = [r.stem for r in pappt.records] + ["ItemIcon_Prefab_CD_PHM_01_Sword_0109", "Unrelated"]
    stringinfo = {stringinfo_key(t): t for t in texts}
    archive = _Archive({
        f"character/bin__/prefab/{FOLDER}/cd_phm_01_sword_0109_r.prefab": build_prefab(pac_0109),
        f"character/bin__/prefab/{FOLDER}/cd_phm_01_sword_0109_l.prefab": build_prefab(pac_0109),
        f"character/bin__/prefab/{FOLDER}/cd_phm_01_sword_0168_r_in_index01.prefab": build_prefab(pac_0168_in),
        f"character/bin__/prefab/{FOLDER}/cd_phm_01_sword_0168_l_in_index01.prefab": build_prefab(pac_0168_in),
        pac_0109: b"PAC-bytes",
        f"character/modelproperty/{MODEL_FOLDER}/cd_phm_01_sword_0109.pac_xml": b"<pac_xml texture='cd_phm_01_sword_0109_d.dds'/>",
        f"character/bin__/meshphysics/{MODEL_FOLDER}/cd_phm_01_sword_0109.hkx": b"HKX",
        "ui/texture/icon/itemicon_prefab_cd_phm_01_sword_0109.dds": b"DDS",
    })
    row = _row(
        1001295, "Ziane_OneHandSword",
        "cd_phm_01_sword_0109_r", "cd_phm_01_sword_0168_r_in_index01", "cd_phm_01_sword_0109_r",
        "cd_phm_01_sword_0109_l", "cd_phm_01_sword_0168_l_in_index01", "ItemIcon_Prefab_CD_PHM_01_Sword_0109",
    )
    return row, stringinfo, pappt, archive


class DiscoveryTests(unittest.TestCase):
    def test_a_sword_that_borrows_its_sheath(self) -> None:
        row, stringinfo, pappt, archive = _ziane_like()
        stems = find_part_stems(row, stringinfo, pappt)
        self.assertEqual([s for _h, s in stems], [
            "cd_phm_01_sword_0109_r", "cd_phm_01_sword_0168_r_in_index01",
            "cd_phm_01_sword_0109_l", "cd_phm_01_sword_0168_l_in_index01",
        ], "first occurrence order, duplicates collapsed")
        self.assertEqual(find_icon_string(row, stringinfo)[1], "ItemIcon_Prefab_CD_PHM_01_Sword_0109")
        family = discover_item_model_family(row, stringinfo=stringinfo, pappt=pappt, read_entry=archive.read, path_exists=archive.exists)
        self.assertEqual(family.model_stem, "cd_phm_01_sword_0109")
        self.assertEqual(family.model_folder, MODEL_FOLDER)
        self.assertEqual(family.owned_stems, ("cd_phm_01_sword_0109_r", "cd_phm_01_sword_0109_l"))
        self.assertEqual(family.borrowed_stems, ("cd_phm_01_sword_0168_r_in_index01", "cd_phm_01_sword_0168_l_in_index01"))
        self.assertEqual([(f.role, f.exists) for f in family.files], [
            ("pac", True), ("pac_xml", True), ("hkx", True), ("prefab", True), ("prefab", True), ("icon", True),
        ])
        self.assertEqual(family.files_for("pac_xml")[0].mentions_stem, True, "the pac_xml names its own textures")
        self.assertEqual(family.files_for("pac")[0].mentions_stem, False)
        self.assertEqual(family.missing_files, ())
        self.assertEqual(family.icon_hash, stringinfo_key("ItemIcon_Prefab_CD_PHM_01_Sword_0109"))
        renamed = dict((old, new) for _role, old, new in family.renamed("cd_phm_01_sword_9109"))
        self.assertEqual(renamed[f"character/model/{MODEL_FOLDER}/cd_phm_01_sword_0109.pac"], f"character/model/{MODEL_FOLDER}/cd_phm_01_sword_9109.pac")
        self.assertEqual(renamed[f"character/bin__/prefab/{FOLDER}/cd_phm_01_sword_0109_l.prefab"], f"character/bin__/prefab/{FOLDER}/cd_phm_01_sword_9109_l.prefab")
        self.assertEqual(renamed["ui/texture/icon/itemicon_prefab_cd_phm_01_sword_0109.dds"], "ui/texture/icon/itemicon_prefab_cd_phm_01_sword_9109.dds")
        self.assertEqual(family.renamed_icon_string("cd_phm_01_sword_9109"), "ItemIcon_Prefab_cd_phm_01_sword_9109")
        self.assertIn("icon string", family.notes[0])

    def test_lower_case_icon_strings_of_the_dlc_update_name_the_icon(self) -> None:
        row, stringinfo, pappt, archive = _ziane_like()
        lower = "itemicon_prefab_cd_phm_01_sword_0109"
        stringinfo = {key: text for key, text in stringinfo.items() if not text.startswith("ItemIcon_Prefab_")}
        stringinfo[stringinfo_key(lower)] = lower
        row = _row(row.key, row.string_key, "cd_phm_01_sword_0109_r", "cd_phm_01_sword_0109_l", lower)
        self.assertEqual(find_icon_string(row, stringinfo)[1], lower)
        family = discover_item_model_family(row, stringinfo=stringinfo, pappt=pappt, read_entry=archive.read, path_exists=archive.exists)
        self.assertEqual([(f.path, f.exists) for f in family.files_for("icon")],
                         [("ui/texture/icon/itemicon_prefab_cd_phm_01_sword_0109.dds", True)])
        self.assertEqual(family.renamed_icon_string("cd_phm_01_sword_9109"), "ItemIcon_Prefab_cd_phm_01_sword_9109")

    def test_a_part_whose_mesh_has_an_unrelated_name_is_copied_under_the_new_stem(self) -> None:
        # Oongka_Rocket_Helm wears `phm_00_hair_00_0512_player`, which shares no word with the helmet.
        row, stringinfo, pappt, archive = _ziane_like()
        hair = f"character/model/{MODEL_FOLDER}/phm_00_hair_00_0512_player.pac"
        archive.files[hair] = b"HAIR"
        read_paths = item_model_family._prefab_pac_paths
        with patch.object(item_model_family, "_prefab_pac_paths", lambda read, path: read_paths(read, path) + (
                (hair,) if path.endswith("_0109_l.prefab") else ())):
            family = discover_item_model_family(row, stringinfo=stringinfo, pappt=pappt, read_entry=archive.read,
                                                path_exists=archive.exists)
        renamed = dict((old, new) for _role, old, new in family.renamed("cd_phm_01_sword_9109"))
        self.assertEqual(renamed[hair], f"character/model/{MODEL_FOLDER}/cd_phm_01_sword_9109_phm_00_hair_00_0512_player.pac")
        self.assertEqual(len(set(renamed.values())), len(renamed), "no two files get the same new name")
        with self.assertRaises(ItemModelFamilyError):
            family.rename_stem("phm_00_hair_00_0512_player", "cd_phm_01_sword_9109")
        self.assertEqual(family.rename_member("phm_00_hair_00_0512_player", "cd_phm_01_sword_9109"),
                         "cd_phm_01_sword_9109_phm_00_hair_00_0512_player")

    def test_missing_files_are_listed_not_hidden(self) -> None:
        row, stringinfo, pappt, archive = _ziane_like()
        del archive.files[f"character/bin__/meshphysics/{MODEL_FOLDER}/cd_phm_01_sword_0109.hkx"]
        family = discover_item_model_family(row, stringinfo=stringinfo, pappt=pappt, read_entry=archive.read)
        self.assertEqual([f.role for f in family.missing_files], ["hkx"])

    def test_icon_that_names_a_part_resolves_to_its_mesh(self) -> None:
        pac = "character/model/1_pc/1_phm/armor/18_acc/cd_phm_00_ring_00_0011.pac"
        pappt = PartPrefabTable(records=(
            _record("cd_phm_00_ring_0011_r", folder="1_pc/01_phm/armor/18_acc"),
            _record("cd_phm_00_ring_0011_l", folder="1_pc/01_phm/armor/18_acc"),
            _record("cd_phw_01_ring_0011_r", folder="1_pc/02_phw/armor/18_acc"),
        ))
        stringinfo = {stringinfo_key(t): t for t in [r.stem for r in pappt.records] + ["ItemIcon_Prefab_CD_PHM_00_Ring_0011_L"]}
        archive = _Archive({
            "character/bin__/prefab/1_pc/01_phm/armor/18_acc/cd_phm_00_ring_0011_r.prefab": build_prefab(pac),
            "character/bin__/prefab/1_pc/01_phm/armor/18_acc/cd_phm_00_ring_0011_l.prefab": build_prefab(pac),
            "character/bin__/prefab/1_pc/02_phw/armor/18_acc/cd_phw_01_ring_0011_r.prefab": build_prefab(pac.replace("phm_00", "phw_01")),
            pac: b"pac",
        })
        row = _row(8502, "Ring", "cd_phm_00_ring_0011_r", "cd_phm_00_ring_0011_l", "cd_phw_01_ring_0011_r", "ItemIcon_Prefab_CD_PHM_00_Ring_0011_L")
        family = discover_item_model_family(row, stringinfo=stringinfo, pappt=pappt, read_entry=archive.read)
        self.assertEqual(family.model_stem, "cd_phm_00_ring_00_0011")
        self.assertEqual(family.owned_stems, ("cd_phm_00_ring_0011_r", "cd_phm_00_ring_0011_l"))
        self.assertEqual(family.borrowed_stems, ("cd_phw_01_ring_0011_r",))
        # the prefab stems only share `cd_phm_00_ring` with the mesh stem, so they keep their tail
        self.assertEqual(family.rename_stem("cd_phm_00_ring_0011_l", "cd_phm_00_ring_00_9011"), "cd_phm_00_ring_00_9011_0011_l")
        self.assertEqual(family.rename_stem("cd_phm_00_ring_00_0011", "cd_phm_00_ring_00_9011"), "cd_phm_00_ring_00_9011")
        with self.assertRaisesRegex(ItemModelFamilyError, "shares no name"):
            family.rename_stem("gimmick_trap_bomb_01", "cd_phm_00_ring_00_9011")
        with self.assertRaisesRegex(ItemModelFamilyError, "new model stem"):
            family.rename_stem("cd_phm_00_ring_00_0011", "")

    def test_one_part_keeps_every_model_path_named_by_its_prefab(self) -> None:
        upper = "character/model/2_mon/armor/9_upperbody/cd_m0001_00_so_phm_ub_31037.pac"
        lower = "character/model/2_mon/armor/10_lowerbody/cd_m0001_00_so_phm_lb_31037.pac"
        stem = "cd_m0001_00_so_phm_ub_31035"
        pappt = PartPrefabTable(records=(_record(stem, folder="2_mon/armor"),))
        icon = "ItemIcon_Prefab_CD_M0001_00_SO_PHM_UB_31035"
        stringinfo = {stringinfo_key(text): text for text in (stem, icon)}
        prefab_path = "character/bin__/prefab/2_mon/armor/cd_m0001_00_so_phm_ub_31035.prefab"
        upper_hkx = upper.replace("character/model/", "character/bin__/meshphysics/").replace(".pac", ".hkx")
        lower_hkx = lower.replace("character/model/", "character/bin__/meshphysics/").replace(".pac", ".hkx")
        archive = _Archive(
            {
                prefab_path: b"prefab",
                upper: b"upper",
                lower: b"lower",
                upper_hkx: b"upper collision",
                lower_hkx: b"lower collision",
            }
        )
        document = types.SimpleNamespace(
            resource_strings=lambda: (
                types.SimpleNamespace(text=upper),
                types.SimpleNamespace(text=lower),
            )
        )

        with patch("cdmw.core.item_model_family.decode_prefab_binary", return_value=document):
            family = discover_item_model_family(
                _row(114341, "Alsace_Fabric_Armor", stem, icon),
                stringinfo=stringinfo,
                pappt=pappt,
                read_entry=archive.read,
                path_exists=archive.exists,
            )

        self.assertEqual(family.parts[0].pac_path, upper, "the established primary path stays compatible")
        self.assertEqual(family.parts[0].pac_paths, (upper, lower))
        self.assertEqual([item.path for item in family.files_for("pac")], [lower, upper])
        self.assertEqual([item.path for item in family.files_for("hkx")], [lower_hkx, upper_hkx])
        self.assertTrue(all(item.exists for item in family.files_for("hkx")))
        renamed = {old: new for _role, old, new in family.renamed("cd_m0001_00_so_phm_ub_91037")}
        self.assertIn(lower, renamed, "the secondary body model must be cloned and re-pathed too")
        self.assertEqual(Path(renamed[lower]).stem, "cd_m0001_00_so_phm_lb_91037")
        self.assertEqual(Path(renamed[lower_hkx]).stem, Path(renamed[lower]).stem)
        self.assertEqual(Path(renamed[upper_hkx]).stem, Path(renamed[upper]).stem)

    def test_indexed_armour_prefab_resolves_physics_from_its_actual_mesh(self) -> None:
        for prefab_suffix in ("", "_index02"):
            with self.subTest(prefab_suffix=prefab_suffix):
                stem = "cd_phm_00_hand_0008_03" + prefab_suffix
                record = _record(stem, part="CD_Hand", folder="1_pc/01_phm/armor/11_hand")
                model = "character/model/1_pc/1_phm/armor/11_hand/cd_phm_00_hand_belt_0008_03.pac"
                physics = model.replace("character/model/", "character/bin__/meshphysics/").replace(".pac", ".hkx")
                archive = _Archive({record.prefab_path: build_prefab(model), model: b"mesh", physics: b"collision"})
                family = discover_item_model_family(
                    _row(9001, "Gloves", stem),
                    stringinfo={stringinfo_key(stem): stem},
                    pappt=PartPrefabTable(records=(record,)),
                    read_entry=archive.read,
                    path_exists=archive.exists,
                )
                self.assertEqual([(item.path, item.exists) for item in family.files_for("hkx")], [(physics, True)])

    def test_fallbacks_and_refusals(self) -> None:
        pac_a = "character/model/6_object/tools/cd_t0000_paper_0002.pac"
        pappt = PartPrefabTable(records=(_record("cd_t0000_paper_0258", folder="6_object/tools"), _record("cd_t0000_paper_0259", folder="6_object/tools")))
        stringinfo = {stringinfo_key(t): t for t in ["cd_t0000_paper_0258", "cd_t0000_paper_0259", "ItemIcon_Prefab_gimmick_paper", "ItemIcon_Prefab_cd_t0000_other"]}
        archive = _Archive({"character/bin__/prefab/6_object/tools/cd_t0000_paper_0258.prefab": build_prefab(pac_a), pac_a: b"pac"})
        # no icon: the mesh the parts share
        family = discover_item_model_family(_row(1, "Paper", "cd_t0000_paper_0258"), stringinfo=stringinfo, pappt=pappt, read_entry=archive.read)
        self.assertEqual(family.model_stem, "cd_t0000_paper_0002")
        self.assertEqual(family.owned_stems, ("cd_t0000_paper_0258",))
        self.assertIsNone(family.icon_string)
        self.assertIsNone(family.renamed_icon_string("x"))
        self.assertIn("no icon", " ".join(family.notes))
        # an icon named after something else falls back, and takes the new stem when renamed
        family = discover_item_model_family(_row(2, "Paper", "cd_t0000_paper_0258", "ItemIcon_Prefab_gimmick_paper"), stringinfo=stringinfo, pappt=pappt, read_entry=archive.read)
        self.assertEqual(family.model_stem, "cd_t0000_paper_0002")
        self.assertEqual(family.renamed_icon_string("cd_t0000_paper_9002"), "ItemIcon_Prefab_cd_t0000_paper_9002")
        self.assertEqual(family.renamed("cd_t0000_paper_9002")[-1][2], "ui/texture/icon/itemicon_prefab_cd_t0000_paper_9002.dds")
        self.assertEqual(family.rename_stem("cd_t0000_paper_0258", "cd_t0000_paper_9002"), "cd_t0000_paper_9002_0258")
        # a stem the table does not know is noted, and one whose prefab is unreadable too
        family = discover_item_model_family(_row(3, "Paper", "cd_t0000_paper_0258", "cd_t0000_paper_0259"), stringinfo=stringinfo, pappt=pappt, read_entry=archive.read)
        self.assertTrue(any("names no .pac" in note for note in family.notes), family.notes)
        with self.assertRaisesRegex(ItemModelFamilyError, "no part-prefab stems"):
            discover_item_model_family(_row(4, "Nothing", "Unrelated"), stringinfo=stringinfo, pappt=pappt, read_entry=archive.read)


@pytest.mark.real_game
class VanillaFamilyTests(unittest.TestCase):
    """Ziane's sword resolves exactly as the installed spike found it, and the corpus resolves."""

    def test_every_shipped_item_with_parts_resolves_and_swords_own_both_hands(self) -> None:
        from tools import new_item_corpus
        from tools.placement_studio import corpus
        from cdmw.core.archive_extraction import read_archive_entry_data
        from cdmw.core.iteminfo_row import parse_iteminfo_row
        from cdmw.core.pappt_format import parse_pappt
        from cdmw.core.prefab_binary import decode_prefab_binary
        from cdmw.core.stringinfo_table import parse_stringinfo, stringinfo_index
        from cdmw.core.structured_binary_editor import parse_pabgh_table

        root = corpus.game_root()
        if not root.is_dir():
            self.skipTest("needs the installed game")
        entries = {}
        for _package, entry in corpus._iter_archive_entries(root):
            entries[corpus.normalize_game_path(entry.path)] = entry

        def read(path):
            entry = entries.get(path.lower())
            return read_archive_entry_data(entry)[0] if entry is not None else None

        item_pair = new_item_corpus.read_table("iteminfo", root)
        string_pair = new_item_corpus.read_table("stringinfo", root)
        stringinfo = stringinfo_index(parse_stringinfo(string_pair.payload, string_pair.header))
        pappt = parse_pappt(read("character/bin__/partprefabtable.pappt"))
        table = parse_pabgh_table(item_pair.header, payload=item_pair.payload)
        spans = table.row_spans(len(item_pair.payload))
        keys = {row.row_id for row, _s, _e in spans}
        rows = {
            row.row_id: parse_iteminfo_row(
                item_pair.payload[s:e],
                item_keys=keys,
                string_key=row.string_key,
                key_layout=table.key_layout,
            )
            for row, s, e in spans
        }

        ziane = discover_item_model_family(rows[1001295], stringinfo=stringinfo, pappt=pappt, read_entry=read, path_exists=lambda p: p.lower() in entries)
        self.assertEqual(ziane.model_stem, "cd_phm_01_sword_0109")
        self.assertEqual(ziane.model_folder, "1_pc/1_phm/weapon/1_onehandweapon")
        self.assertEqual(ziane.owned_stems, ("cd_phm_01_sword_0109_r", "cd_phm_01_sword_0109_l"))
        self.assertEqual(ziane.borrowed_stems, ("cd_phm_01_sword_0168_r_in_index01", "cd_phm_01_sword_0168_l_in_index01"))
        self.assertEqual(ziane.icon_string, "ItemIcon_Prefab_CD_PHM_01_Sword_0109")
        self.assertEqual([f.role for f in ziane.files], ["pac", "pac_xml", "hkx", "prefab", "prefab", "icon"])
        self.assertEqual(ziane.missing_files, ())
        self.assertEqual([f.mentions_stem for f in ziane.files[:2]], [False, False], "a byte copy of pac and pac_xml is self-contained")

        # NI-008: the two owned prefabs take a longer stem through the full rewriter
        old_pac = ziane.files_for("pac")[0].path
        new_pac = old_pac.replace("cd_phm_01_sword_0109", "cd_phm_01_sword_0109_longer_stem")
        for prefab in ziane.files_for("prefab"):
            result = rewrite_prefab_paths_any_length(read(prefab.path), {old_pac: new_pac})
            self.assertGreater(result.byte_delta, 0)
            texts = [s.text for s in decode_prefab_binary(result.data).resource_strings()]
            self.assertIn(new_pac, texts)
            self.assertNotIn(old_pac, texts)

        resolved = swords = swords_both_hands = 0
        for row in rows.values():
            if not find_part_stems(row, stringinfo, pappt):
                continue
            family = discover_item_model_family(row, stringinfo=stringinfo, pappt=pappt, read_entry=read, path_exists=lambda p: p.lower() in entries)
            resolved += 1
            if family.model_folder == "1_pc/1_phm/weapon/1_onehandweapon":
                swords += 1
                suffixes = {stem[len(family.model_stem):] for stem in family.owned_stems}
                if {"_r", "_l"} <= suffixes and not family.missing_files:
                    swords_both_hands += 1
        self.assertGreater(resolved, 5000)
        self.assertGreater(swords, 100)
        self.assertGreater(swords_both_hands / swords, 0.9, (swords, swords_both_hands))


if __name__ == "__main__":
    unittest.main()
