from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from cdmw.core.mod_package import ModPackageExportOptions
from cdmw.core.mod_package_retrofit import (
    build_retrofit_path_repair_summary,
    merge_retrofittable_mod_packages,
    retrofit_mod_package,
    scan_retrofittable_mod_packages,
)
from cdmw.models import ArchiveEntry
from cdmw.models import ModPackageInfo


def _entry(path: str, root: Path, group: str = "0009") -> ArchiveEntry:
    pamt_path = root / group / f"{group}.pamt"
    paz_path = root / group / "0.paz"
    pamt_path.parent.mkdir(parents=True, exist_ok=True)
    return ArchiveEntry(
        path=path,
        pamt_path=pamt_path,
        paz_file=paz_path,
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )


def _write_manifest(root: Path, *, kind: str = "mesh_loose_mod") -> None:
    payload = {
        "format": "v1",
        "schema_version": 1,
        "kind": kind,
        "title": root.name,
        "name": root.name,
        "version": "1.0",
        "author": "Tester",
        "description": f"{root.name} description",
        "game_build": "2",
        "game_metadata": {"primary_package_group": "0009"},
        "include_paired_lod": False,
        "assets": [
            {
                "entry_path": "character/model/example.pac",
                "package_group": "0009",
                "format": "pac",
                "vertices": 3,
                "faces": 1,
                "submeshes": 1,
            }
        ],
        "files": [
            {"path": "character/model/example.pac", "package_group": "0009", "format": "pac"},
            {"path": "character/modelproperty/example.pac_xml", "package_group": "0009", "format": "pac_xml"},
            {"path": "character/texture/example.dds", "package_group": "0009", "format": "dds"},
        ],
    }
    (root / "manifest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_mesh_package(root: Path) -> None:
    (root / "character" / "model").mkdir(parents=True)
    (root / "character" / "modelproperty").mkdir(parents=True)
    (root / "character" / "texture").mkdir(parents=True)
    (root / "character" / "model" / "example.pac").write_bytes(b"PAC")
    (root / "character" / "modelproperty" / "example.pac_xml").write_text("<xml/>", encoding="utf-8")
    (root / "character" / "texture" / "example.dds").write_bytes(b"DDS ")
    (root / ".no_encrypt").write_text("", encoding="utf-8")
    (root / "README.txt").write_text("readme", encoding="utf-8")
    (root / "picture_1.png").write_bytes(b"PNG")
    with zipfile.ZipFile(root / f"{root.name}.zip", "w") as archive:
        archive.writestr("old.txt", "old archive")
    _write_manifest(root)


def _write_sword_mesh_package(root: Path, sword_id: str) -> tuple[str, str, str]:
    model_path = f"character/model/1_pc/1_phm/weapon/2_twohandweapon/cd_phm_02_sword_{sword_id}.pac"
    sidecar_path = f"character/modelproperty/1_pc/1_phm/weapon/2_twohandweapon/cd_phm_02_sword_{sword_id}.pac_xml"
    texture_path = f"character/texture/cd_phm_02_sword_{sword_id}_merged_basecolor.dds"
    root.joinpath(*Path(model_path).parts).parent.mkdir(parents=True, exist_ok=True)
    root.joinpath(*Path(sidecar_path).parts).parent.mkdir(parents=True, exist_ok=True)
    root.joinpath(*Path(texture_path).parts).parent.mkdir(parents=True, exist_ok=True)
    root.joinpath(*Path(model_path).parts).write_bytes(f"PAC {sword_id}".encode("ascii"))
    root.joinpath(*Path(sidecar_path).parts).write_text("<xml/>", encoding="utf-8")
    root.joinpath(*Path(texture_path).parts).write_bytes(b"DDS ")
    manifest = {
        "format": "v1",
        "schema_version": 1,
        "kind": "mesh_loose_mod",
        "title": root.name,
        "name": root.name,
        "version": "1.0",
        "author": "Tester",
        "description": f"{root.name} description",
        "game_build": ">9",
        "game_metadata": {"primary_package_group": "0009"},
        "include_paired_lod": False,
        "new_paths": [texture_path],
        "assets": [
            {
                "entry_path": model_path,
                "package_group": "0009",
                "format": "pac",
                "vertices": 3,
                "faces": 1,
                "submeshes": 1,
            }
        ],
        "files": [
            {"path": model_path, "package_group": "0009", "format": "pac"},
            {"path": sidecar_path, "package_group": "0009", "format": "pac_xml"},
            {"path": texture_path, "package_group": "0009", "format": "dds", "is_new": True},
        ],
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return model_path, sidecar_path, texture_path


class ModPackageRetrofitTests(unittest.TestCase):
    def test_scan_parent_and_direct_package_ignore_preview_images_and_existing_zip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            package_root = parent / "SkullLantern_v1"
            package_root.mkdir()
            _write_mesh_package(package_root)

            parent_results = scan_retrofittable_mod_packages(parent)
            direct_results = scan_retrofittable_mod_packages(package_root)

            self.assertEqual(["SkullLantern_v1"], [package.name for package in parent_results])
            self.assertEqual(["SkullLantern_v1"], [package.name for package in direct_results])
            self.assertEqual("mesh_loose_mod", parent_results[0].kind)
            self.assertEqual(
                [
                    "character/model/example.pac",
                    "character/modelproperty/example.pac_xml",
                    "character/texture/example.dds",
                ],
                sorted(parent_results[0].payload_paths),
            )

    def test_files_wrapper_scan_normalizes_to_game_relative_payloads(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "Wrapped"
            (root / "files" / "character" / "texture").mkdir(parents=True)
            (root / "files" / "character" / "texture" / "wrapped.dds").write_bytes(b"DDS ")
            (root / "manifest.json").write_text(json.dumps({"title": "Wrapped", "kind": "dds_loose_mod"}), encoding="utf-8")

            result = scan_retrofittable_mod_packages(root)[0]

            self.assertEqual(("character/texture/wrapped.dds",), result.payload_paths)
            self.assertEqual("dds_loose_mod", result.kind)

    def test_dmm_texture_retrofit_writes_modinfo_zip_and_leaves_original_untouched(self) -> None:
        from cdmw.core.mod_compatibility import compatibility_from_payloads, read_compatibility, write_compatibility

        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "TextureOnly"
            (source / "character" / "texture").mkdir(parents=True)
            (source / "character" / "texture" / "sample.dds").write_bytes(b"DDS ")
            (source / "manifest.json").write_text(json.dumps({"title": "Texture Only", "kind": "dds_loose_mod"}), encoding="utf-8")
            (source / "meta").mkdir()
            (source / "meta/0.pathc").write_bytes(b"old texture registry")
            write_compatibility(source, compatibility_from_payloads(
                {"character/texture/sample.dds": b"DDS ", "meta/0.pathc": b"old texture registry"},
                {"character/texture/sample.dds": None, "meta/0.pathc": b"stock registry"}))
            with zipfile.ZipFile(source / "TextureOnly.zip", "w") as archive:
                archive.writestr("old.txt", "old")
            original_zip_bytes = (source / "TextureOnly.zip").read_bytes()

            package = scan_retrofittable_mod_packages(source)[0]
            result = retrofit_mod_package(package, Path(temp_dir) / "converted", manager_profile="dmm")

            self.assertTrue((result.package_root / "modinfo.json").is_file())
            self.assertFalse((result.package_root / "manifest.json").exists())
            self.assertFalse((result.package_root / ".no_encrypt").exists())
            self.assertTrue(result.zip_path.is_file())
            self.assertEqual(original_zip_bytes, (source / "TextureOnly.zip").read_bytes())
            self.assertTrue((source / "manifest.json").is_file())
            with zipfile.ZipFile(result.zip_path) as archive:
                names = set(archive.namelist())
            self.assertIn("modinfo.json", names)
            self.assertIn("character/texture/sample.dds", names)
            self.assertNotIn("TextureOnly.zip", names)
            self.assertNotIn("old.txt", names)
            self.assertNotIn("meta/0.pathc", names)
            self.assertNotIn("meta/0.pathc", result.payload_paths)
            self.assertFalse((result.package_root / "meta/0.pathc").exists())
            self.assertEqual((source / "meta/0.pathc").read_bytes(), b"old texture registry")
            self.assertEqual(read_compatibility(result.package_root).originals, {"character/texture/sample.dds": None})

    def test_files_of_every_game_folder_reach_the_new_package(self) -> None:
        """Speed, combat, object and level files were dropped from the new package without a word."""
        paths = ["actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", "object/chair.pam",
                 "leveldata/stage.prefab"]
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "Mixed"
            for path in paths:
                (source / path).parent.mkdir(parents=True, exist_ok=True)
                (source / path).write_bytes(path.encode())
            (source / "manifest.json").write_text(json.dumps({"title": "Mixed"}), encoding="utf-8")
            (package,) = scan_retrofittable_mod_packages(source)
            result = retrofit_mod_package(package, Path(temp_dir) / "converted", manager_profile="dmm")
            self.assertEqual(sorted(paths), sorted(str(path) for path in result.payload_paths))
            for path in paths:
                self.assertEqual(path.encode(), (result.package_root / path).read_bytes())

    def test_dmm_mesh_retrofit_keeps_workbench_manifest_and_adds_modinfo(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "MeshMod"
            source.mkdir()
            _write_mesh_package(source)

            package = scan_retrofittable_mod_packages(source)[0]
            result = retrofit_mod_package(package, Path(temp_dir) / "converted", manager_profile="dmm")

            manifest = json.loads((result.package_root / "manifest.json").read_text(encoding="utf-8"))
            modinfo = json.loads((result.package_root / "modinfo.json").read_text(encoding="utf-8"))
            self.assertEqual("mesh_loose_mod", manifest["kind"])
            self.assertEqual("game_relative", manifest["structure"])
            self.assertEqual(["dmm"], manifest["manager_targets"])
            self.assertEqual("MeshMod", modinfo["name"])
            self.assertFalse((result.package_root / ".no_encrypt").exists())
            self.assertTrue(result.zip_path.is_file())

    def test_manager_profiles_generate_expected_metadata_shapes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "Profiles"
            (source / "character" / "texture").mkdir(parents=True)
            (source / "character" / "texture" / "sample.dds").write_bytes(b"DDS " + b"\0" * 8)
            (source / "manifest.json").write_text(json.dumps({"title": "Profiles", "kind": "dds_loose_mod"}), encoding="utf-8")
            package = scan_retrofittable_mod_packages(source)[0]
            output = Path(temp_dir) / "converted"

            dmm = retrofit_mod_package(package, output, manager_profile="dmm").package_root
            cdumm = retrofit_mod_package(package, output, manager_profile="cdumm").package_root
            field_json = retrofit_mod_package(package, output, manager_profile="field_json").package_root

            self.assertTrue((dmm / "modinfo.json").is_file())
            self.assertTrue((cdumm / "modinfo.json").is_file())
            self.assertTrue((cdumm / "files" / "character" / "texture" / "sample.dds").is_file())
            self.assertTrue((field_json / "mod.field.json").is_file())
            self.assertTrue((field_json / "assets" / "character" / "texture" / "sample.dds").is_file())






    def test_custom_compact_paths_retrofit_to_dmm_repairs_model_and_sidecar_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Compact"
            (source / "files" / "character" / "texture").mkdir(parents=True)
            (source / "files" / "character" / "example.pac").write_bytes(b"PAC")
            (source / "files" / "character" / "example.pac_xml").write_text("<xml/>", encoding="utf-8")
            (source / "files" / "character" / "texture" / "example_new.dds").write_bytes(b"DDS ")
            manifest = {
                "format": "v1",
                "schema_version": 1,
                "kind": "mesh_loose_mod",
                "title": "Compact",
                "name": "Compact",
                "version": "1.0",
                "manager_targets": ["cdumm"],
                "files_dir": "files",
                "structure": "custom_compact_paths",
                "new_paths": ["character/texture/example_new.dds"],
                "assets": [
                    {
                        "entry_path": "character/example.pac",
                        "package_group": "0009",
                        "format": "pac",
                    }
                ],
                "files": [
                    {"path": "character/example.pac", "package_group": "0009", "format": "pac"},
                    {"path": "character/example.pac_xml", "package_group": "0009", "format": "pac_xml"},
                    {"path": "character/texture/example_new.dds", "format": "dds", "is_new": True},
                ],
            }
            (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            package = scan_retrofittable_mod_packages(source)[0]
            archive_index = {
                "example.pac": [
                    _entry("character/model/1_pc/weapon/example.pac", root, "0009"),
                ],
                "example.pac_xml": [
                    _entry("character/modelproperty/1_pc/weapon/example.pac_xml", root, "0009"),
                ],
            }

            result = retrofit_mod_package(
                package,
                root / "converted",
                manager_profile="dmm",
                archive_entries_by_basename=archive_index,
            )

            self.assertEqual(2, result.repaired_path_count)
            self.assertTrue((result.package_root / "character" / "model" / "1_pc" / "weapon" / "example.pac").is_file())
            self.assertTrue((result.package_root / "character" / "modelproperty" / "1_pc" / "weapon" / "example.pac_xml").is_file())
            self.assertTrue((result.package_root / "character" / "texture" / "example_new.dds").is_file())
            manifest = json.loads((result.package_root / "manifest.json").read_text(encoding="utf-8"))
            paths = {row["path"] for row in manifest["files"]}
            self.assertIn("character/model/1_pc/weapon/example.pac", paths)
            self.assertIn("character/modelproperty/1_pc/weapon/example.pac_xml", paths)
            self.assertIn("character/texture/example_new.dds", manifest["new_paths"])
            self.assertNotIn("character/example.pac", paths)


    def test_compact_repair_uses_assets_group_and_case_insensitive_archive_key(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "AssetOnly"
            (source / "files" / "character").mkdir(parents=True)
            (source / "files" / "character" / "example.pac").write_bytes(b"PAC")
            (source / "manifest.json").write_text(
                json.dumps(
                    {
                        "kind": "mesh_loose_mod",
                        "structure": "custom_compact_paths",
                        "assets": [
                            {
                                "entry_path": "character/example.pac",
                                "package_group": "0009",
                                "format": "pac",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            package = scan_retrofittable_mod_packages(source)[0]

            summary = build_retrofit_path_repair_summary(
                package,
                archive_entries_by_basename={
                    "Example.PAC": [
                        _entry("character/model/1_pc/weapon/example.pac", root, "0009"),
                        _entry("character/model/1_pc/npc/example.pac", root, "0008"),
                    ]
                },
            )

            self.assertEqual(1, summary.repaired_path_count)
            self.assertEqual("character/model/1_pc/weapon/example.pac", summary.mappings[0].target_path)

    def test_exact_game_relative_path_wins_over_duplicate_basenames(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "ExactPath"
            payload_path = "character/model/1_pc/weapon/example.pac"
            source.joinpath(*Path(payload_path).parts).parent.mkdir(parents=True, exist_ok=True)
            source.joinpath(*Path(payload_path).parts).write_bytes(b"PAC")
            (source / "manifest.json").write_text(
                json.dumps(
                    {
                        "kind": "mesh_loose_mod",
                        "files": [{"path": payload_path, "package_group": "0009", "format": "pac"}],
                    }
                ),
                encoding="utf-8",
            )
            package = scan_retrofittable_mod_packages(source)[0]

            summary = build_retrofit_path_repair_summary(
                package,
                archive_entries_by_basename={
                    "example.pac": [
                        _entry("character/model/1_pc/npc/example.pac", root, "0009"),
                        _entry(payload_path, root, "0009"),
                    ]
                },
            )

            self.assertEqual(0, summary.repaired_path_count)
            self.assertEqual(0, summary.ambiguous_path_count)
            self.assertEqual(0, summary.unresolved_path_count)
            self.assertEqual("unchanged", summary.mappings[0].status)
            self.assertEqual(payload_path, summary.mappings[0].target_path)

    def test_custom_compact_path_without_archive_index_warns_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Compact"
            (source / "files" / "character").mkdir(parents=True)
            (source / "files" / "character" / "example.pac").write_bytes(b"PAC")
            (source / "manifest.json").write_text(
                json.dumps(
                    {
                        "kind": "mesh_loose_mod",
                        "structure": "custom_compact_paths",
                        "files_dir": "files",
                        "files": [{"path": "character/example.pac", "package_group": "0009", "format": "pac"}],
                    }
                ),
                encoding="utf-8",
            )
            package = scan_retrofittable_mod_packages(source)[0]

            summary = build_retrofit_path_repair_summary(package)
            result = retrofit_mod_package(package, root / "converted", manager_profile="dmm")

            self.assertEqual(1, summary.unresolved_path_count)
            self.assertEqual(1, result.unresolved_path_count)
            self.assertTrue(any("without loaded archive index" in warning for warning in result.warnings))
            self.assertTrue((result.package_root / "character" / "example.pac").is_file())

    def test_retrofit_summary_flags_missing_build_metadata_as_manual_review(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "NoBuildMetadata"
            (source / "character" / "texture").mkdir(parents=True)
            (source / "character" / "texture" / "sample.dds").write_bytes(b"DDS " + b"\0" * 4)
            source.joinpath("mod.json").write_text(
                json.dumps(
                    {
                        "name": "NoBuildMetadata",
                        "title": "No Build",
                        "kind": "dds_loose_mod",
                        "files": ["character/texture/sample.dds"],
                    }
                ),
                encoding="utf-8",
            )
            package = scan_retrofittable_mod_packages(source)[0]
            summary = build_retrofit_path_repair_summary(package, archive_entries_by_basename={}, current_game_build="1.10")
            self.assertEqual("unknown_package", summary.build_match_status)
            self.assertEqual(1, summary.binary_exact_unknown_count)
            self.assertGreater(len(summary.warnings), 0)

    def test_retrofit_summary_classifies_build_match_mismatch_and_unknown_current(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "BuildTagged"
            (source / "character" / "texture").mkdir(parents=True)
            (source / "character" / "texture" / "sample.dds").write_bytes(b"DDS ")
            (source / "manifest.json").write_text(
                json.dumps(
                    {
                        "title": "Build Tagged",
                        "kind": "dds_loose_mod",
                        "game_build": "1.09",
                    }
                ),
                encoding="utf-8",
            )
            package = scan_retrofittable_mod_packages(source)[0]

            aligned = build_retrofit_path_repair_summary(package, current_game_build="1.09")
            mismatch = build_retrofit_path_repair_summary(package, current_game_build="1.10")
            unknown_current = build_retrofit_path_repair_summary(package)

            self.assertEqual("aligned", aligned.build_match_status)
            self.assertEqual("mismatch", mismatch.build_match_status)
            self.assertEqual("unknown_current", unknown_current.build_match_status)

    def test_retrofit_summary_quick_scan_defers_exact_byte_compare(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "QuickScan"
            payload_path = "character/texture/sample.dds"
            source.joinpath(*Path(payload_path).parts).parent.mkdir(parents=True, exist_ok=True)
            source.joinpath(*Path(payload_path).parts).write_bytes(b"D")
            (source / "manifest.json").write_text(
                json.dumps({"title": "Quick Scan", "kind": "dds_loose_mod"}),
                encoding="utf-8",
            )
            package = scan_retrofittable_mod_packages(source)[0]

            summary = build_retrofit_path_repair_summary(
                package,
                archive_entries_by_basename={"sample.dds": [_entry(payload_path, root, "0009")]},
                compare_payload_bytes=False,
            )

            self.assertEqual(1, summary.binary_size_match_count)
            self.assertEqual(1, summary.binary_exact_unknown_count)
            self.assertEqual("size_match", summary.mappings[0].binary_status)
            self.assertIn("Exact byte compare not run", summary.mappings[0].binary_note)

    def test_cdumm_retrofit_accepts_structure_conflict_and_language_options(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Cdumm"
            (source / "character" / "texture").mkdir(parents=True)
            (source / "character" / "texture" / "sample.dds").write_bytes(b"DDS ")
            (source / "manifest.json").write_text(json.dumps({"title": "Cdumm", "kind": "dds_loose_mod"}), encoding="utf-8")
            (source / "meta").mkdir()
            (source / "meta/0.pathc").write_bytes(b"texture registry")
            package = scan_retrofittable_mod_packages(source)[0]

            result = retrofit_mod_package(
                package,
                root / "converted",
                manager_profile="cdumm",
                export_options=ModPackageExportOptions(
                    manager_targets=("cdumm",),
                    structure="custom_compact_paths",
                    create_modinfo_json=True,
                    conflict_mode="override",
                    target_language="ko",
                    create_zip=True,
                ),
            )

            manifest = json.loads((result.package_root / "manifest.json").read_text(encoding="utf-8"))
            modinfo = json.loads((result.package_root / "modinfo.json").read_text(encoding="utf-8"))
            self.assertEqual("custom_compact_paths", manifest["structure"])
            self.assertEqual("override", modinfo["conflict_mode"])
            self.assertEqual("ko", modinfo["target_language"])
            self.assertEqual((result.package_root / manifest["files_dir"] / "meta/0.pathc").read_bytes(), b"texture registry")

    def test_cdumm_merge_combines_distinct_sword_packages(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "Gravey"
            second = root / "Hehe"
            first_model, first_sidecar, first_texture = _write_sword_mesh_package(first, "0015")
            second_model, second_sidecar, second_texture = _write_sword_mesh_package(second, "0009")
            packages = scan_retrofittable_mod_packages(root)
            by_name = {package.name: package for package in packages}

            result = merge_retrofittable_mod_packages(
                (by_name["Gravey"], by_name["Hehe"]),
                root / "converted",
                package_info=ModPackageInfo(title="Gravey Hehe Combo v1.2", version="1.0", author="Tester"),
                export_options=ModPackageExportOptions(
                    manager_targets=("cdumm",),
                    structure="files_wrapper",
                    create_modinfo_json=True,
                    create_zip=True,
                ),
            )

            for payload in (first_model, first_sidecar, first_texture, second_model, second_sidecar, second_texture):
                self.assertTrue(result.package_root.joinpath("files", *Path(payload).parts).is_file())
            self.assertTrue((result.package_root / "manifest.json").is_file())
            self.assertTrue((result.package_root / "modinfo.json").is_file())
            self.assertTrue(result.zip_path.is_file())

            self.assertEqual(result.package_root.name + ".zip", result.zip_path.name)

            manifest = json.loads((result.package_root / "manifest.json").read_text(encoding="utf-8"))
            modinfo = json.loads((result.package_root / "modinfo.json").read_text(encoding="utf-8"))
            self.assertEqual(["cdumm"], manifest["manager_targets"])
            self.assertEqual("files_wrapper", manifest["structure"])
            self.assertEqual("Gravey Hehe Combo v1.2", modinfo["name"])
            files = {item["path"]: item for item in manifest["files"]}
            self.assertEqual("0009", files[first_model]["package_group"])
            self.assertEqual("0009", files[second_model]["package_group"])
            self.assertIn(first_texture, manifest["new_paths"])
            self.assertIn(second_texture, manifest["new_paths"])

            readme = (result.package_root / "README.txt").read_text(encoding="utf-8")
            self.assertIn("Import this merged package instead of enabling the source mods separately", readme)
            with zipfile.ZipFile(result.zip_path) as archive:
                names = set(archive.namelist())
            self.assertIn(f"files/{first_model}", names)
            self.assertIn(f"files/{second_model}", names)

    def test_cdumm_merge_blocks_duplicate_resolved_payload_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "First"
            second = root / "Second"
            _write_sword_mesh_package(first, "0009")
            _write_sword_mesh_package(second, "0009")
            packages = scan_retrofittable_mod_packages(root)

            with self.assertRaisesRegex(ValueError, "duplicate payload paths"):
                merge_retrofittable_mod_packages(
                    packages,
                    root / "converted",
                    package_info=ModPackageInfo(title="Duplicate Combo", version="1.0"),
                    export_options=ModPackageExportOptions(manager_targets=("cdumm",), create_zip=True),
                )
            self.assertFalse((root / "converted" / "Duplicate Combo_cdumm_merged").exists())

    def test_cdumm_merge_repairs_compact_paths_before_duplicate_checks(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "CompactA"
            second = root / "CompactB"
            for source, sword_id in ((first, "0009"), (second, "0015")):
                (source / "files" / "character").mkdir(parents=True)
                (source / "files" / "character" / f"cd_phm_02_sword_{sword_id}.pac").write_bytes(b"PAC")
                manifest = {
                    "kind": "mesh_loose_mod",
                    "title": source.name,
                    "structure": "custom_compact_paths",
                    "files_dir": "files",
                    "assets": [
                        {
                            "entry_path": f"character/cd_phm_02_sword_{sword_id}.pac",
                            "package_group": "0009",
                            "format": "pac",
                        }
                    ],
                    "files": [
                        {
                            "path": f"character/cd_phm_02_sword_{sword_id}.pac",
                            "package_group": "0009",
                            "format": "pac",
                        }
                    ],
                }
                (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            packages = scan_retrofittable_mod_packages(root)
            archive_index = {
                "cd_phm_02_sword_0009.pac": [
                    _entry(
                        "character/model/1_pc/1_phm/weapon/2_twohandweapon/cd_phm_02_sword_0009.pac",
                        root,
                        "0009",
                    )
                ],
                "cd_phm_02_sword_0015.pac": [
                    _entry(
                        "character/model/1_pc/1_phm/weapon/2_twohandweapon/cd_phm_02_sword_0015.pac",
                        root,
                        "0009",
                    )
                ],
            }

            result = merge_retrofittable_mod_packages(
                packages,
                root / "converted",
                package_info=ModPackageInfo(title="Compact Combo", version="1.0"),
                export_options=ModPackageExportOptions(manager_targets=("cdumm",), create_zip=True),
                archive_entries_by_basename=archive_index,
            )

            self.assertEqual(2, result.repaired_path_count)
            self.assertTrue(
                (
                    result.package_root
                    / "files"
                    / "character"
                    / "model"
                    / "1_pc"
                    / "1_phm"
                    / "weapon"
                    / "2_twohandweapon"
                    / "cd_phm_02_sword_0009.pac"
                ).is_file()
            )
            manifest = json.loads((result.package_root / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn(
                "character/model/1_pc/1_phm/weapon/2_twohandweapon/cd_phm_02_sword_0015.pac",
                {item["path"] for item in manifest["files"]},
            )

    def test_ui_source_exposes_dialog_and_uses_retrofit_helper(self) -> None:
        source = "\n".join(
            (
                Path("cdmw/ui/shell/app_window.py").read_text(encoding="utf-8"),
                Path("cdmw/ui/tools/mod_package_retrofit.py").read_text(encoding="utf-8"),
                Path("cdmw/ui/tools/mod_package_retrofit_widget.py").read_text(encoding="utf-8"),
                Path("cdmw/ui/tools/mod_package_retrofit_view.py").read_text(encoding="utf-8"),
                Path("cdmw/ui/tools/mod_package_retrofit_tasks.py").read_text(encoding="utf-8"),
                Path("cdmw/workers/mod_package_retrofit_workers.py").read_text(encoding="utf-8"),
            )
        )

        self.assertIn("Retrofit/Repackage Mods", source)
        self.assertIn("Scan loose or zipped mod packages", source)
        self.assertIn("Preview plan", source)
        self.assertIn("Package plan preview", source)
        self.assertIn("Package status", source)
        self.assertIn("QTableWidget(0, 12)", source)
        self.assertIn("QSplitter(Qt.Horizontal)", source)
        self.assertIn("left_panel.setMinimumWidth(0)", source)
        self.assertIn("right_panel.setMinimumWidth(0)", source)
        self.assertIn("QTimer.singleShot(120, self.parent, self._apply_content_splitter_sizes)", source)
        self.assertIn("diff_preview.setMinimumWidth(0)", source)
        self.assertIn("RETROFIT_OFFERED_PROFILES", source)
        self.assertIn("MOD_PACKAGE_MANAGER_PROFILE_LABELS", source)
        self.assertIn("manager.addItem", source)
        self.assertIn("compare_payload_bytes=False", source)
        self.assertIn("build_retrofit_path_repair_summary", source)
        self.assertNotIn("Update for current game version + repackage", source)
        self.assertNotIn("Refresh Game Index", source)
        self.assertNotIn("Game build", source)
        self.assertNotIn("current game", source)
        self.assertNotIn("game version", source)
        self.assertNotIn("Game-file compare", source)
        self.assertNotIn("archive index", source)
        self.assertNotIn("Update plan preview", source)
        self.assertNotIn("Preview Update Plan", source)
        self.assertNotIn("Merge Selected for CDUMM", source)
        self.assertNotIn("merge_retrofittable_mod_packages(", source)
        self.assertNotIn("table.setUniformRowHeights", source)
        self.assertIn("task_controller.start_scan(source)", source)
        self.assertIn("scan_retrofittable_mod_packages(source, stop_event=stop_event)", source)
        self.assertIn("task_controller.start_conversion(request)", source)
        scan_start = source.index("    def _scan(self) -> None:")
        scan_body = source[scan_start : source.index("    def _handle_scan_completed", scan_start)]
        convert_start = source.index("    def _convert_selected(self) -> None:")
        convert_body = source[convert_start : source.index("    def _handle_conversion_completed", convert_start)]
        self.assertNotIn("collect_retrofittable_packages(", scan_body)
        self.assertNotIn("retrofit_mod_package(", convert_body)


if __name__ == "__main__":
    unittest.main()
