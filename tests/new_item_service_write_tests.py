"""Write, texture-registry, and real-game cases for the New Item service."""

from __future__ import annotations

import json
from dataclasses import replace
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "tests"))

from cdmw.core.archive_extraction import read_archive_entry_data  # noqa: E402
from cdmw.core.archive_format import calculate_pa_checksum, parse_archive_pamt  # noqa: E402
from cdmw.core.item_icon_addition import NewItemIcon  # noqa: E402
from cdmw.core.itemgroupinfo_table import parse_item_group_table  # noqa: E402
from cdmw.core.iteminfo_row import equip_type_key, parse_iteminfo_row  # noqa: E402
from cdmw.core.paloc_format import LocalizationEntry, encode_paloc, parse_paloc  # noqa: E402
from cdmw.core.pappt_format import PartPrefabPart, PartPrefabRecord, PartPrefabTable, encode_pappt, parse_pappt  # noqa: E402
from cdmw.core.prefab_binary import decode_prefab_binary  # noqa: E402
from cdmw.core.storeinfo_table import parse_store_table  # noqa: E402
from cdmw.core.stringinfo_table import build_stringinfo_row, parse_stringinfo, stringinfo_index, stringinfo_key  # noqa: E402
from cdmw.core.structured_binary_editor import parse_pabgh_table  # noqa: E402
from cdmw.domain.archives.mutation import ArchiveAddRequest  # noqa: E402
from cdmw.domain.cancellation import RunCancelled  # noqa: E402
from cdmw.domain.new_item.allocation import localization_keys  # noqa: E402
from cdmw.domain.new_item.spec import (  # noqa: E402
    BuyPriceEdit,
    IconSource,
    ItemGroupsChoice,
    ModelSource,
    NewItemSpec,
    Placement,
    PlacementKind,
    PriceEdit,
    SheathedModel,
    StatEdit,
    UNLIMITED_STOCK,
)
from cdmw.services.archive_mutation_service import ArchiveMutationService  # noqa: E402
from cdmw.services.new_item_planning import ModelFiles, NewItemPlanError  # noqa: E402
from cdmw.services.new_item_service import NewItemInstallRefused, NewItemService  # noqa: E402
from cdmw.services.new_item_snapshot import EFFECT_DONOR_PATH, EFFECT_DONOR_PREFAB, build_context  # noqa: E402
from cdmw.workers.new_item_workers import export_task, install_task, plan_task, snapshot_task  # noqa: E402
from test_iteminfo_row import COPPER, DDD, build_row  # noqa: E402
from test_prefab_binary_edit import _build as build_prefab  # noqa: E402
from test_prefab_component_graft import build_prefab as build_component_prefab  # noqa: E402
from test_storeinfo_table import _entry as stock_entry, _row as store_row  # noqa: E402

TEMPLATE = 1001295
OTHER = 240018
FOLDER = "1_pc/01_phm/weapon/01_onehandweapon"
MODEL_FOLDER = "1_pc/1_phm/weapon/1_onehandweapon"
STEM = "cd_phm_01_sword_0109"
PAC = f"character/model/{MODEL_FOLDER}/{STEM}.pac"
PAC_XML = f"character/modelproperty/{MODEL_FOLDER}/{STEM}.pac_xml"
HKX = f"character/bin__/meshphysics/{MODEL_FOLDER}/{STEM}.hkx"
ICON = f"ui/texture/icon/itemicon_prefab_{STEM}.dds"
ICON_STRING = "ItemIcon_Prefab_CD_PHM_01_Sword_0109"
BIN = "gamedata/binary__/client/bin"
LOC = "gamedata/stringtable/binary__"
NAME_KEY, DESC_KEY = "4300529278648432", "4300529278648433"
import pytest

def _fake_dds(width: int = 256, height: int = 256) -> bytes:
    data = bytearray(128)
    data[0:4] = b"DDS "
    struct.pack_into("<I", data, 4, 124)
    struct.pack_into("<I", data, 12, height)
    struct.pack_into("<I", data, 16, width)
    struct.pack_into("<I", data, 28, 1)
    struct.pack_into("<I", data, 76, 32)
    struct.pack_into("<I", data, 80, 0x4)
    data[84:88] = b"DXT5"
    return bytes(data) + bytes(((width + 3) // 4) * ((height + 3) // 4) * 16)

def _read(entry) -> bytes:
    return read_archive_entry_data(entry)[0]

class _WriteTestsMixin:
    def _plan(self):
        spec = NewItemSpec(
            template_key=TEMPLATE, internal_name="Ziane_Clone_OneHandSword", display_names={"eng": "Wolf's Fang (Clone)"},
            model_source=ModelSource.IMPORTED, placement=Placement(PlacementKind.SWAP, "Store_Camp_Equipment", "Cigar_OneHandSword"),
        )
        return self.service.plan(spec, self.snapshot, model=ModelFiles(pac_data=self.snapshot.payload(PAC)))

    def test_direct_install_is_refused_even_after_confirmation(self) -> None:
        from unittest.mock import Mock

        plan = self._plan()
        mutations = Mock()
        before = self.reread()
        for confirmed in (False, True):
            with self.assertRaisesRegex(NewItemInstallRefused, "Installing into the game is no longer available"):
                self.service.install(plan, mutation_service=mutations, confirmed=confirmed, game_running=lambda: False)
        with self.assertRaisesRegex(NewItemInstallRefused, "Installing into the game is no longer available"):
            install_task(plan, service=self.service, mutation_service=mutations, confirmed=True)(lambda _message: None, None)
        self.assertEqual(mutations.mock_calls, [])
        self.assertEqual(self.reread(), before)


    def test_a_read_that_fails_after_the_archives_moved_says_so(self) -> None:
        """Another program rewriting the archives -- a mod manager mounting or unmounting
        them -- moves every payload, and the entries a snapshot was built from then point
        at the wrong bytes. The read fails somewhere deep in decompression or decryption,
        and the message that surfaces has to name the cause rather than the symptom."""

        from tests.support.archive_patch_writer import patch_archive_entries
        from cdmw.domain.archives.mutation import ArchivePatchRequest
        from cdmw.services.new_item_snapshot import NewItemSnapshotError

        snapshot = self.snapshot
        path = f"{BIN}/stringinfo.pabgb"
        entry = snapshot.entry(path)

        # the same file, written again: the payload moves to the end of the PAZ, so the
        # entry this snapshot holds now points at bytes that are not the file
        patch_archive_entries((ArchivePatchRequest(entry, b"a rewritten table"),))

        def refuse(_entry):
            raise ValueError(f"ChaCha20 decryption validation failed for {path}")

        snapshot._payloads.pop(path.lower(), None)
        object.__setattr__(snapshot, "read_entry", refuse)
        with self.assertRaises(NewItemSnapshotError) as caught:
            snapshot.payload(path)
        message = str(caught.exception)
        self.assertIn("not where the workbench last saw it", message)
        self.assertIn("read the archives again", message)
        self.assertIn(path, message)

    def test_export_writes_a_loose_mod_with_new_paths(self) -> None:
        plan = self._plan()
        out = self.root / "export"
        result = export_task(plan, out, service=self.service, manager="CDUMM")(lambda _m: None, None)
        self.assertEqual(result.manager, "CDUMM")
        self.assertEqual(sorted(result.payload_paths), sorted(plan.loose_files))
        self.assertEqual(result.new_paths, plan.new_paths)
        files_root = out / "files"
        self.assertTrue((files_root / "character" / "model" / Path(MODEL_FOLDER) / "cd_phm_01_sword_9109.pac").is_file())
        manifest_path = out / "manifest.json"
        self.assertTrue(manifest_path.is_file(), sorted(p.name for p in out.iterdir()))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        text = json.dumps(manifest)
        self.assertIn("cd_phm_01_sword_9109", text)
        with self.assertRaisesRegex(ValueError, "manager profile"):
            self.service.export_loose(plan, self.root / "x", manager="nope")
        with self.assertRaisesRegex(ValueError, "manager profile"):
            self.service.export_loose(plan, self.root / "retired", manager="JMM")
        self.assertFalse((self.root / "retired").exists())

    def test_a_failed_export_leaves_the_existing_folder_unchanged(self) -> None:
        plan = self._plan()
        out = self.root / "atomic_failure"
        out.mkdir()
        (out / "keep.txt").write_bytes(b"original")
        before = {
            path.relative_to(out).as_posix(): path.read_bytes()
            for path in out.rglob("*")
            if path.is_file()
        }

        with patch("cdmw.core.mod_package.finalize_mod_package_export", side_effect=RuntimeError("metadata failed")):
            with self.assertRaisesRegex(RuntimeError, "metadata failed"):
                self.service.export_loose(plan, out, manager="CDUMM")

        after = {
            path.relative_to(out).as_posix(): path.read_bytes()
            for path in out.rglob("*")
            if path.is_file()
        }
        self.assertEqual(after, before)

    def test_cancelling_mid_export_never_publishes_the_staged_files(self) -> None:
        plan = self._plan()
        out = self.root / "atomic_cancel"
        out.mkdir()
        (out / "keep.txt").write_bytes(b"original")
        stop = threading.Event()
        original_write = Path.write_bytes
        wrote_staged_file = False

        def cancelling_write(path: Path, payload: bytes) -> int:
            nonlocal wrote_staged_file
            result = original_write(path, payload)
            if ".cdmw-stage-" in str(path) and not wrote_staged_file:
                wrote_staged_file = True
                stop.set()
            return result

        with patch.object(Path, "write_bytes", cancelling_write):
            with self.assertRaises(RunCancelled):
                self.service.export_loose(plan, out, manager="CDUMM", stop_event=stop)

        self.assertTrue(wrote_staged_file, "the cancellation happened after staging began")
        self.assertEqual(
            {
                path.relative_to(out).as_posix(): path.read_bytes()
                for path in out.rglob("*")
                if path.is_file()
            },
            {"keep.txt": b"original"},
        )

    def test_plan_task_runs_the_service(self) -> None:
        spec = NewItemSpec(template_key=TEMPLATE, internal_name="Ziane_Clone_OneHandSword", display_names={"eng": "X"})
        plan = plan_task(spec, self.snapshot, service=self.service)(lambda _m: None, None)
        self.assertEqual(plan.spec.item_key, 1990000)


    def test_rewritten_archive_refresh_uses_fresh_source_tracking(self) -> None:
        import os

        path = Path(self.snapshot.iteminfo.payload_entry.pamt_path)
        stamp = path.stat()
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
        spec = NewItemSpec(template_key=TEMPLATE, internal_name="Ziane_Refreshed_OneHandSword", display_names={"eng": "Refreshed"})
        plan = plan_task(spec, self.snapshot, service=self.service)(lambda _m: None, None)
        self.assertIsNotNone(plan.refreshed_snapshot)
        self.assertFalse(plan.refreshed_snapshot.source_files_changed())

class _TextureRegistryTestsMixin:
    """New `.dds` files are registered in `meta/0.pathc`, written and backed up with the install."""

    NEW_ICON = "ui/texture/icon/itemicon_prefab_cd_phm_01_sword_9109.dds"

    def setUp(self) -> None:
        super().setUp()
        from cdmw.core.pathc_format import PathcEntry, PathcTable, encode_pathc, pathc_checksum

        icon_header = _fake_dds()[:128] + bytes(20)
        # the shipped registry tags a colour-with-alpha (DXT5) header 13 in dwReserved2; a header is only reused when its tag matches too
        small = bytearray(_fake_dds(4, 4)[:128])
        struct.pack_into("<I", small, 124, 13)
        small_header = bytes(small) + bytes(20)
        rows = sorted((
            PathcEntry(pathc_checksum(ICON), 0, 255, 255, struct.pack("<4I", 65536, 65536, 0, 0)),
            PathcEntry(pathc_checksum("ui/texture/icon/itemicon_prefab_cd_phm_01_sword_0016.dds"), 0, 255, 255, struct.pack("<4I", 65536, 65536, 0, 0)),
            PathcEntry(pathc_checksum(f"character/texture/1_pc/{STEM}_d.dds"), 1, 255, 255, struct.pack("<4I", 16, 0, 0, 0)),
        ), key=lambda row: row.checksum)
        self.pathc_path = self.root / "meta" / "0.pathc"
        self.pathc_before = encode_pathc(PathcTable(0, 148, (icon_header, small_header), tuple(rows), (), b""))
        self.pathc_path.write_bytes(self.pathc_before)
        self.snapshot = self.service.build_snapshot(self.entries, read_entry=_read)

    def _plan(self):
        spec = NewItemSpec(
            template_key=TEMPLATE, internal_name="Ziane_Clone_OneHandSword", display_names={"eng": "Wolf's Fang (Clone)"},
            model_source=ModelSource.IMPORTED, icon=IconSource.GENERATED,
        )
        model = ModelFiles(pac_data=self.snapshot.payload(PAC), side_files={f"character/texture/1_pc/{STEM}_d.dds": _fake_dds(4, 4)})
        allocated = self.service.allocate(spec, self.snapshot)
        icon = NewItemIcon(
            icon_string="ItemIcon_Prefab_cd_phm_01_sword_9109", icon_hash=stringinfo_key("ItemIcon_Prefab_cd_phm_01_sword_9109"),
            target_path=self.NEW_ICON, payload_data=_fake_dds(),
            add_request=ArchiveAddRequest.from_template(self.snapshot.entry(ICON), self.NEW_ICON, _fake_dds()), build=None,
        )
        return self.service.plan(allocated, self.snapshot, model=model, icon=icon)

    def test_plan_registers_every_new_dds(self) -> None:
        from cdmw.core.pathc_format import parse_pathc

        self.assertIsNotNone(self.snapshot.pathc)
        plan = self._plan()
        self.assertEqual([m.path for m in plan.meta_files], ["meta/0.pathc"])
        table = parse_pathc(plan.meta_files[0].payload_data)
        self.assertEqual(len(table.entries), 5)
        icon = table.find(self.NEW_ICON)
        texture = table.find("character/texture/1_pc/cd_phm_01_sword_9109_d.dds")
        self.assertEqual((icon.header_index, icon.block_infos), (0, struct.pack("<4I", 65536, 65536, 0, 0)), "like the template's icon")
        self.assertEqual((texture.header_index, texture.block_infos), (1, struct.pack("<4I", 16, 16, 0, 0)), "raw mip sizes under the matching header, independent of the donor's storage")
        self.assertEqual(sorted(plan.manifest["texture_registry"]), sorted([self.NEW_ICON, "character/texture/1_pc/cd_phm_01_sword_9109_d.dds"]))
        self.assertIn("meta/0.pathc", plan.touched_paths)
        self.assertNotIn("meta/0.pathc", plan.loose_files, "a loose mod leaves the registry to the manager")
        self.assertTrue(any("texture registry" in line for line in plan.summary_lines))
        # a texture of a shape the registry has never seen gets a header row of its own
        odd = ModelFiles(pac_data=self.snapshot.payload(PAC), side_files={f"character/texture/1_pc/{STEM}_d.dds": _fake_dds(8, 8)})
        odd_plan = self.service.plan(self.service.allocate(NewItemSpec(template_key=TEMPLATE, internal_name="Ziane_Odd_OneHandSword", display_names={"eng": "X"}, model_source=ModelSource.IMPORTED), self.snapshot), self.snapshot, model=odd)
        odd_table = parse_pathc(odd_plan.meta_files[0].payload_data)
        self.assertEqual(len(odd_table.headers), 3, "one header row added for the 8x8 shape")
        self.assertEqual(odd_table.find("character/texture/1_pc/cd_phm_01_sword_9109_d.dds").header_index, 2)

    def test_without_a_registry_the_plan_only_warns(self) -> None:
        self.pathc_path.unlink()
        snapshot = self.service.build_snapshot(self.entries, read_entry=_read)
        self.assertIsNone(snapshot.pathc)
        spec = self.service.allocate(NewItemSpec(template_key=TEMPLATE, internal_name="Ziane_Clone_OneHandSword", display_names={"eng": "X"}, model_source=ModelSource.IMPORTED), snapshot)
        plan = self.service.plan(spec, snapshot, model=ModelFiles(pac_data=snapshot.payload(PAC), side_files={f"character/texture/1_pc/{STEM}_d.dds": _fake_dds(4, 4)}))
        self.assertEqual(plan.meta_files, ())
        self.assertTrue(any("meta/0.pathc" in w for w in plan.warnings), plan.warnings)

    def test_dmm_folder_and_zip_keep_textures_without_the_registry(self) -> None:
        from zipfile import ZipFile
        from cdmw.core.mod_compatibility import read_compatibility
        from cdmw.services.mod_output_revision import output_revision

        plan = self._plan()
        folder = self.root / "dmm-textures"
        for previous_group in (None, "0045"):
            with self.subTest(previous_group=previous_group):
                if previous_group:
                    (folder / "0036").rename(folder / previous_group)
                    (folder / "meta").mkdir(exist_ok=True)
                    (folder / "meta/0.pathc").write_bytes(plan.meta_files[0].payload_data)
                approved = output_revision(folder.with_suffix(".zip"), exists=True) if previous_group else None
                result = self.service.export_loose(plan, folder, manager="DMM", create_zip=True,
                                                   approved_zip_revision=approved)
                self.assertFalse((folder / "meta/0.pathc").exists())
                self.assertNotIn("meta/0.pathc", result.metadata_files)
                entries = {entry.path: entry for entry in parse_archive_pamt(folder / "0036/0.pamt")}
                for addition in plan.additions:
                    if addition.path.endswith(".dds"):
                        self.assertEqual(read_archive_entry_data(entries[addition.path])[0], addition.payload_data)
                evidence = read_compatibility(folder)
                self.assertNotIn("meta/0.pathc", {row["path"] for row in evidence.files})
                self.assertNotIn("meta/0.pathc", evidence.originals)
                with ZipFile(result.zip_path) as archive:
                    self.assertFalse(any(name.endswith("meta/0.pathc") for name in archive.namelist()))
                    self.assertIn("0036/0.paz", archive.namelist())
        self.assertEqual(self.pathc_path.read_bytes(), self.pathc_before)
        self.assertEqual([write.path for write in plan.meta_files], ["meta/0.pathc"])


    def test_refused_direct_install_cannot_change_the_texture_registry(self) -> None:
        plan = self._plan()
        with self.assertRaisesRegex(NewItemInstallRefused, "Installing into the game is no longer available"):
            self.service.install(plan, mutation_service=ArchiveMutationService(), confirmed=True)
        self.assertEqual(self.pathc_path.read_bytes(), self.pathc_before)

class _VanillaNewItemTestsMixin:
    """The snapshot and a plan against the shipped tables (nothing is written)."""

    def test_snapshot_and_plans_against_the_shipped_archives(self) -> None:
        import time
        from tools.placement_studio import corpus

        if not corpus.game_root().is_dir():
            self.skipTest("needs the installed game")
        entries = [entry for _package, entry in corpus._iter_archive_entries(corpus.game_root())]
        service = NewItemService()
        started = time.perf_counter()
        snapshot = service.build_snapshot(entries)
        elapsed = time.perf_counter() - started
        print(f"New Item snapshot took {elapsed:.1f}s")
        self.assertGreater(len(snapshot.rows), 6000)
        self.assertEqual(len(snapshot.languages), 15)
        self.assertIn("ara", snapshot.languages, "game 2.00.00 adds Arabic localization")
        self.assertLess(elapsed, 120.0, f"snapshot took {elapsed:.1f}s")
        ziane = snapshot.keys_by_name["Ziane_OneHandSword"]
        context = build_context(snapshot, ziane)
        self.assertEqual(context.template.equip_type_name, "OneHandSword")
        self.assertEqual(context.template.owned_stems, ("cd_phm_01_sword_0109_r", "cd_phm_01_sword_0109_l"))
        self.assertIn("Store_Pai_BlackMarket", context.store_names)
        self.assertIn("Ziane_OneHandSword", context.store_stock_names["Store_Pai_BlackMarket"])
        spec = NewItemSpec(
            template_key=ziane, internal_name="Ziane_GateClone_OneHandSword",
            display_names={"eng": "Wolf's Fang (gate)"}, descriptions={"eng": "A planning gate."},
            stat_edits=(StatEdit(0, DDD, 99999),),
            placement=Placement(PlacementKind.SWAP, "Store_Pai_BlackMarket", "Ziane_OneHandSword"),
        )
        plan = service.plan(spec, snapshot)
        self.assertEqual(plan.additions, ())
        self.assertEqual(len([p for p in plan.patches if p.entry.path.endswith(".paloc")]), len(snapshot.languages))
        self.assertNotIn(plan.spec.item_key, snapshot.rows)
        # P-11 guard: validate Ziane and sample unblocked iteminfo rows through validate_item_graph
        from cdmw.core.new_item_record import RecordError
        from cdmw.services.iteminfo_dependency_graph import validate_item_graph

        ziane_row = snapshot.rows[ziane]
        self.assertIsNotNone(validate_item_graph(ziane_row.raw, snapshot, key_layout=getattr(ziane_row, "key_layout", None)))
        unblocked_keys = [k for k in sorted(snapshot.rows) if not snapshot.rows[k].is_blocked]
        stride = max(1, len(unblocked_keys) // 50)
        sample_rows = [snapshot.rows[k] for k in unblocked_keys[::stride][:50]]
        self.assertGreaterEqual(len(sample_rows), 40)
        passed_graphs = 0
        refusals: list[tuple[int, str]] = []
        for s_row in sample_rows:
            try:
                graph = validate_item_graph(s_row.raw, snapshot, key_layout=getattr(s_row, "key_layout", None))
                self.assertIsNotNone(graph)
                passed_graphs += 1
            except RecordError as exc:
                msg = str(exc)
                self.assertNotIn(
                    "Unqualified behavior StringInfo reference",
                    msg,
                    f"P-11 regression on item {s_row.key}: {msg}",
                )
                refusals.append((s_row.key, msg))
        self.assertGreaterEqual(
            passed_graphs,
            len(sample_rows) // 2,
            f"Too many validate_item_graph refusals ({len(refusals)}/{len(sample_rows)}): {refusals[:5]}",
        )
        # the localisation keys are the ones the game computes, and every shipped row agrees
        self.assertEqual((plan.spec.name_key, plan.spec.desc_key), localization_keys(plan.spec.item_key))
        shipped = [row for row in snapshot.rows.values() if row.key < 1_990_000 and row.name_key]
        self.assertGreater(len(shipped), 6000)
        self.assertEqual([row.key for row in shipped if row.name_key != localization_keys(row.key)[0]], [], "a shipped name key that is not (key << 32) | 0x70")
        self.assertEqual([row.key for row in shipped if row.desc_key and row.desc_key != localization_keys(row.key)[1]], [], "a shipped description key that is not (key << 32) | 0x71")
        # and the new records sit in the table's numeric order (between their numeric neighbours), not at the end
        eng_path = snapshot.paloc_entries["eng"].path.replace("\\", "/").lstrip("/")
        eng = parse_paloc(dict(plan.loose_files)[eng_path]).entries
        at = [index for index, entry in enumerate(eng) if entry.key == plan.spec.name_key]
        self.assertEqual(len(at), 1)
        before = [int(e.key) for e in eng[:at[0]] if e.key.isdigit()]
        after = [int(e.key) for e in eng[at[0] + 2:] if e.key.isdigit()]
        self.assertEqual(eng[at[0] + 1].key, plan.spec.desc_key)
        self.assertLess(before[-1], int(plan.spec.name_key))
        self.assertGreater(after[0], int(plan.spec.desc_key))
        self.assertLess(at[0], len(eng) - 2, "the records were appended rather than slotted in")
        imported = service.plan(
            NewItemSpec(template_key=ziane, internal_name="Ziane_GateCloneB_OneHandSword", display_names={"eng": "B"}, model_source=ModelSource.IMPORTED),
            snapshot,
            model=ModelFiles(pac_data=snapshot.payload("character/model/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_sword_0109.pac")),
        )
        # on compact/live archives NewItemService routes single imported models through the primary
        # VariantAppearance (`<stem>_v<hash>`) while cloning the borrowed sheathed `_in` prefabs too
        variant_stems = list(imported.manifest["pappt_records"].values())
        self.assertEqual(len(variant_stems), 1)
        variant_stem = variant_stems[0]
        self.assertTrue(variant_stem.startswith(f"{imported.spec.stem}_v"), variant_stem)
        self.assertEqual(sorted(request.path.rsplit("/", 1)[-1] for request in imported.additions), sorted([
            f"{imported.spec.stem}_l_in.prefab", f"{imported.spec.stem}_r_in.prefab",
            f"{variant_stem}.prefab", f"{variant_stem}_m0.hkx",
            f"{variant_stem}_m0.pac", f"{variant_stem}_m0.pac_xml",
        ]))
        self.assertTrue(imported.spec.stem.startswith("cd_phm_01_sword_"))
        for request in imported.additions:
            self.assertFalse(snapshot.has_entry(request.path), request.path)
