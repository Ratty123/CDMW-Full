import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from cdmw.core.atomic_file import atomic_publish_directory
from cdmw.core.model_catalogue import (
    DEFAULT_MODEL_MIRROR_URL,
    _download_url_to_file,
    MirrorDownloadCandidate,
    build_mirror_catalogue_index,
    download_mirror_model,
    download_mirror_model_candidate,
    catalogue_stats,
    initialize_catalogue_db,
    local_model_texture_status,
    mirror_download_candidates,
    normalize_mirror_base_url,
    normalize_mirror_model_record,
    parse_catalogue_links,
    resolve_importable_model_path,
    safe_extract_zip,
    scan_local_model_files,
    search_catalogue_records,
    upsert_catalogue_records,
    zip_contains_importable_model,
)
from cdmw.models import RunCancelled


class ModelCatalogueTests(unittest.TestCase):
    def test_parse_catalogue_links_keeps_json_pages(self) -> None:
        html = """
        <a href="../">../</a>
        <a href="bak/">bak/</a>
        <a href="None.json">None.json</a>
        <a href="cD0y%3D.json">cD0y=.json</a>
        """

        self.assertEqual(parse_catalogue_links(html), ("cD0y%3D.json", "None.json"))

    def test_normalize_mirror_base_url_accepts_catalogue_url(self) -> None:
        self.assertEqual(
            normalize_mirror_base_url("https://mirror.traines.eu/sketchfab-backup/+catalogue/"),
            DEFAULT_MODEL_MIRROR_URL,
        )

    def test_normalize_mirror_base_url_requires_user_url(self) -> None:
        with self.assertRaisesRegex(ValueError, "web address"):
            normalize_mirror_base_url("")

    def test_catalogue_stats_returns_zero_when_existing_db_cannot_open(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "mirror_catalogue.sqlite"
            db_path.write_bytes(b"not sqlite")

            with mock.patch("cdmw.core.model_catalogue.sqlite3.connect", side_effect=OSError("locked")):
                self.assertEqual(catalogue_stats(db_path), {"models": 0, "shards": 0})

    def test_normalize_record_builds_mirror_download_urls(self) -> None:
        record = normalize_mirror_model_record(
            {
                "uid": "0c03ea90f649461e9799063f9944f62d",
                "name": "Elemental sword",
                "viewerUrl": "https://sketchfab.com/3d-models/example",
                "archives": {"gltf": {"size": 10}, "source": {"size": 20}},
                "license": {"label": "CC Attribution"},
                "user": {"displayName": "Artist"},
                "tags": [{"name": "sword"}],
            },
            DEFAULT_MODEL_MIRROR_URL,
        )

        self.assertEqual(record["creator_name"], "Artist")
        self.assertEqual(record["license_label"], "CC Attribution")
        self.assertEqual(record["gltf_url"], "https://mirror.traines.eu/sketchfab-backup/0c/0c03ea90f649461e9799063f9944f62d.zip")
        self.assertEqual(record["source_url"], "https://mirror.traines.eu/sketchfab-backup/0c/0c03ea90f649461e9799063f9944f62d.source.zip")
        formats = [candidate.format for candidate in mirror_download_candidates(record, DEFAULT_MODEL_MIRROR_URL)]
        self.assertEqual(formats[:2], ["gltf", "source"])

    def test_scan_local_model_files_marks_importable_formats(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "model.glb").write_bytes(b"glb")
            (root / "model.dae").write_text("<COLLADA />", encoding="utf-8")
            (root / "source.fbx").write_bytes(b"fbx")
            (root / "scene.blend").write_bytes(b"blend")
            with zipfile.ZipFile(root / "packed.zip", "w") as zip_file:
                zip_file.writestr("scene/model.gltf", "{}")
                zip_file.writestr("textures/diffuse.png", b"png")
            (root / "textures").mkdir()
            (root / "textures" / "model_d.png").write_bytes(b"png")
            (root / "notes.txt").write_text("ignore", encoding="utf-8")

            rows = scan_local_model_files([root])

        by_name = {row.path.name: row for row in rows}
        self.assertIn("model.glb", by_name)
        self.assertIn("model.dae", by_name)
        self.assertIn("source.fbx", by_name)
        self.assertIn("packed.zip", by_name)
        self.assertEqual(by_name["model.glb"].name, "model")
        self.assertTrue(by_name["model.glb"].import_supported)
        self.assertTrue(by_name["model.dae"].import_supported)
        self.assertTrue(by_name["packed.zip"].import_supported)
        # FBX imports through the converter; Blender files are listed but not importable.
        self.assertTrue(by_name["source.fbx"].import_supported)
        self.assertFalse(by_name["scene.blend"].import_supported)
        self.assertEqual(by_name["model.glb"].texture_status, "Embedded/Unknown")
        self.assertEqual(by_name["model.dae"].texture_status, "Found (1)")
        self.assertEqual(by_name["packed.zip"].texture_status, "In ZIP (1)")
        self.assertEqual(by_name["source.fbx"].texture_status, "Found (1)")
        self.assertEqual(by_name["scene.blend"].texture_status, "Unknown")

    def test_local_model_texture_status_counts_nearby_and_zip_textures(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scene_dir = root / "asset" / "gltf"
            scene_dir.mkdir(parents=True)
            scene_path = scene_dir / "scene.gltf"
            scene_path.write_text("{}", encoding="utf-8")
            texture_dir = root / "asset" / "textures"
            texture_dir.mkdir()
            (texture_dir / "diffuse.dds").write_bytes(b"dds")
            archive_path = root / "packed.zip"
            with zipfile.ZipFile(archive_path, "w") as zip_file:
                zip_file.writestr("model.gltf", "{}")
                zip_file.writestr("textures/normal.tga", b"tga")

            self.assertEqual(local_model_texture_status(scene_path), "Found (1)")
            self.assertEqual(local_model_texture_status(archive_path), "In ZIP (1)")
            self.assertEqual(local_model_texture_status(root / "model.glb"), "Embedded/Unknown")

    def test_scan_local_model_files_uses_metadata_name_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            asset_dir = root / "downloads" / "Windum--Low-c8a2cbf0faf84720938402558e574c40"
            scene_dir = asset_dir / "gltf"
            scene_dir.mkdir(parents=True)
            (asset_dir / "model_metadata.json").write_text(json.dumps({"name": "Windum - Low"}), encoding="utf-8")
            (scene_dir / "scene.gltf").write_text("{}", encoding="utf-8")
            (asset_dir / "c8a2cbf0faf84720938402558e574c40.zip").write_bytes(b"zip")

            rows = scan_local_model_files([root])

        by_file = {row.path.name: row for row in rows}
        self.assertEqual(by_file["scene.gltf"].name, "Windum - Low")
        self.assertEqual(by_file["c8a2cbf0faf84720938402558e574c40.zip"].name, "Windum - Low")

    def test_scan_local_model_files_uses_parent_name_for_generic_scene_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scene_dir = root / "Swordfish-2-15df20021f74133b75868ee00ea7207" / "gltf"
            scene_dir.mkdir(parents=True)
            (scene_dir / "scene.gltf").write_text("{}", encoding="utf-8")
            (scene_dir / "blade.gltf").write_text("{}", encoding="utf-8")

            rows = scan_local_model_files([root])

        by_file = {row.path.name: row for row in rows}
        self.assertEqual(by_file["scene.gltf"].name, "Swordfish 2")
        self.assertEqual(by_file["blade.gltf"].name, "blade")

    def test_scan_local_model_files_ignores_internal_zip_extract_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "escanor axe rhitta.zip").write_bytes(b"zip")
            extracted_dir = root / ".cdmw_extracted" / "escanor_axe_rhitta"
            extracted_dir.mkdir(parents=True)
            (extracted_dir / "scene.gltf").write_text("{}", encoding="utf-8")
            nested_dir = root / ".cdmw_nested_zip" / "inner"
            nested_dir.mkdir(parents=True)
            (nested_dir / "inner_scene.gltf").write_text("{}", encoding="utf-8")

            rows = scan_local_model_files([root])

        self.assertEqual([row.path.name for row in rows], ["escanor axe rhitta.zip"])
        self.assertEqual([row.name for row in rows], ["escanor axe rhitta"])

    def test_resolve_importable_model_path_extracts_zip_contents(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "packed.zip"
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("textures/diffuse.png", b"png")
                zip_file.writestr("scene/model.gltf", "{}")

            self.assertTrue(zip_contains_importable_model(archive))
            resolved = resolve_importable_model_path(archive, extract_root=root / "extracted")

            self.assertIsNotNone(resolved)
            assert resolved is not None
            self.assertEqual(resolved.name, "model.gltf")
            self.assertTrue(resolved.is_file())

    def test_resolve_importable_model_path_finds_nested_gltf_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            model_dir = root / "Animated-Sword-uid"
            nested = model_dir / "gltf"
            nested.mkdir(parents=True)
            (nested / "scene.bin").write_bytes(b"bin")
            scene = nested / "scene.gltf"
            scene.write_text("{}", encoding="utf-8")

            resolved = resolve_importable_model_path(model_dir)

            self.assertEqual(resolved, scene)

    def test_download_mirror_model_can_require_importable_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            record = normalize_mirror_model_record(
                {
                    "uid": "cccc",
                    "name": "Source Only",
                    "archives": {"source": {"size": 20}},
                },
                DEFAULT_MODEL_MIRROR_URL,
            )

            def write_unsupported_source_zip(_url: str, output_path: Path, *, timeout: float) -> None:
                with zipfile.ZipFile(output_path, "w") as zip_file:
                    zip_file.writestr("source.blend", b"blend")

            with self.assertRaisesRegex(ValueError, "importable"):
                with mock.patch("cdmw.core.model_catalogue._download_url_to_file", side_effect=write_unsupported_source_zip):
                    download_mirror_model(
                        record,
                        mirror_url=DEFAULT_MODEL_MIRROR_URL,
                        output_root=Path(temp_dir),
                        preferred_format="source",
                        require_importable=True,
                    )

    def test_download_mirror_model_candidate_downloads_exact_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            record = normalize_mirror_model_record(
                {
                    "uid": "dddd",
                    "name": "Exact Archive",
                    "archives": {"source": {"size": 20}},
                },
                DEFAULT_MODEL_MIRROR_URL,
            )
            candidate = MirrorDownloadCandidate(
                "source",
                "Original source ZIP",
                "https://example.invalid/dddd.source.zip",
                "dddd.source.zip",
                False,
            )

            def write_archive(_url: str, output_path: Path, *, timeout: float) -> None:
                output_path.write_bytes(b"archive")

            with mock.patch("cdmw.core.model_catalogue._download_url_to_file", side_effect=write_archive) as download:
                result = download_mirror_model_candidate(record, candidate, output_root=Path(temp_dir))

            download.assert_called_once()
            self.assertEqual(result.candidate, candidate)
            self.assertEqual(result.archive_path.name, "dddd.source.zip")
            self.assertTrue(result.archive_path.is_file())
            self.assertIsNone(result.import_path)

    def test_failed_download_leaves_no_empty_model_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            record = {"uid": "abcd1234", "name": "Missing Shield"}
            candidate = MirrorDownloadCandidate("glb", "GLB", "https://example.invalid/x.glb", "x.glb", True)
            with mock.patch(
                "cdmw.core.model_catalogue._download_url_to_file",
                side_effect=OSError("HTTP Error 404: File not found"),
            ):
                with self.assertRaises(OSError):
                    download_mirror_model_candidate(record, candidate, output_root=temp_dir)
            self.assertEqual([], list(Path(temp_dir).iterdir()))

    def test_source_zip_download_can_resolve_importable_dae(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            record = normalize_mirror_model_record(
                {
                    "uid": "eeee",
                    "name": "DAE Source",
                    "archives": {"source": {"size": 20}},
                },
                DEFAULT_MODEL_MIRROR_URL,
            )
            candidate = mirror_download_candidates(record, DEFAULT_MODEL_MIRROR_URL, preferred_format="source")[0]

            def write_archive(_url: str, output_path: Path, *, timeout: float) -> None:
                with zipfile.ZipFile(output_path, "w") as zip_file:
                    zip_file.writestr("scene/model.dae", "<COLLADA />")

            with mock.patch("cdmw.core.model_catalogue._download_url_to_file", side_effect=write_archive):
                result = download_mirror_model_candidate(record, candidate, output_root=Path(temp_dir))

            self.assertEqual(candidate.format, "source")
            self.assertTrue(candidate.import_supported)
            self.assertIsNotNone(result.import_path)
            assert result.import_path is not None
            self.assertEqual(result.import_path.suffix.lower(), ".dae")

    def test_search_catalogue_records_filters_license_creator_and_format(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "catalogue.sqlite"
            conn = initialize_catalogue_db(db_path)
            try:
                upsert_catalogue_records(
                    conn,
                    [
                        normalize_mirror_model_record(
                            {
                                "uid": "aaaa",
                                "name": "Iron Sword",
                                "archives": {"gltf": {"size": 10}},
                                "license": {"label": "CC0"},
                                "user": {"displayName": "Mira"},
                                "tags": [{"name": "weapon"}],
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                        normalize_mirror_model_record(
                            {
                                "uid": "bbbb",
                                "name": "Wood Shield",
                                "archives": {"glb": {"size": 20}},
                                "license": {"label": "CC Attribution-NonCommercial"},
                                "user": {"displayName": "Noah"},
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                    ],
                    shard_name="test.json",
                    shard_url="https://example.test/test.json",
                )
            finally:
                conn.close()

            rows = search_catalogue_records(
                db_path,
                "sword",
                license_contains="CC0",
                creator_contains="Mira",
                required_format="gltf",
            )

        self.assertEqual([row["uid"] for row in rows], ["aaaa"])

    def test_search_catalogue_records_excludes_multiple_creators(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "catalogue.sqlite"
            conn = initialize_catalogue_db(db_path)
            try:
                upsert_catalogue_records(
                    conn,
                    [
                        normalize_mirror_model_record(
                            {
                                "uid": "aaaa",
                                "name": "Iron Sword",
                                "archives": {"gltf": {"size": 10}},
                                "user": {"displayName": "Mira", "username": "mira_art"},
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                        normalize_mirror_model_record(
                            {
                                "uid": "bbbb",
                                "name": "Steel Sword",
                                "archives": {"gltf": {"size": 10}},
                                "user": {"displayName": "Noah", "username": "noah_models"},
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                        normalize_mirror_model_record(
                            {
                                "uid": "cccc",
                                "name": "Bronze Sword",
                                "archives": {"gltf": {"size": 10}},
                                "user": {"displayName": "Rin", "username": "rin_props"},
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                    ],
                    shard_name="test.json",
                    shard_url="https://example.test/test.json",
                )
            finally:
                conn.close()

            rows = search_catalogue_records(db_path, "sword", creator_excludes="Mira; noah_models", limit=10)

        self.assertEqual([row["uid"] for row in rows], ["cccc"])

    def test_search_catalogue_records_falls_back_to_partial_token_matches(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "catalogue.sqlite"
            conn = initialize_catalogue_db(db_path)
            try:
                upsert_catalogue_records(
                    conn,
                    [
                        normalize_mirror_model_record(
                            {
                                "uid": "aaaa",
                                "name": "Epitaph Of Calamity",
                                "archives": {"gltf": {"size": 10}},
                                "tags": [
                                    {"name": "monster"},
                                    {"name": "hunter"},
                                    {"name": "sword"},
                                    {"name": "blade"},
                                ],
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                        normalize_mirror_model_record(
                            {
                                "uid": "bbbb",
                                "name": "Wood Shield",
                                "archives": {"gltf": {"size": 10}},
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                    ],
                    shard_name="test.json",
                    shard_url="https://example.test/test.json",
                )
            finally:
                conn.close()

            rows = search_catalogue_records(db_path, "Monster Hunter Great Sword", limit=5000)

        self.assertEqual(rows[0]["uid"], "aaaa")

    def test_search_catalogue_records_ranks_name_matches_before_tag_only_views(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "catalogue.sqlite"
            conn = initialize_catalogue_db(db_path)
            try:
                upsert_catalogue_records(
                    conn,
                    [
                        normalize_mirror_model_record(
                            {
                                "uid": "aaaa",
                                "name": "2827850",
                                "archives": {"gltf": {"size": 10}},
                                "tags": [{"name": "axe"}],
                                "viewCount": 100000,
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                        normalize_mirror_model_record(
                            {
                                "uid": "bbbb",
                                "name": "Axe",
                                "archives": {"gltf": {"size": 10}},
                                "viewCount": 10,
                            },
                            DEFAULT_MODEL_MIRROR_URL,
                        ),
                    ],
                    shard_name="test.json",
                    shard_url="https://example.test/test.json",
                )
            finally:
                conn.close()

            rows = search_catalogue_records(db_path, "axe", limit=10)

        self.assertEqual([row["uid"] for row in rows[:2]], ["bbbb", "aaaa"])

    def test_build_mirror_catalogue_index_can_scope_to_query(self) -> None:
        listing_html = '<a href="one.json">one.json</a>'
        shard_payload = {
            "results": [
                {
                    "uid": "aaaa",
                    "name": "Iron Sword",
                    "archives": {"gltf": {"size": 10}},
                    "tags": [{"name": "weapon"}],
                },
                {
                    "uid": "bbbb",
                    "name": "Wood Shield",
                    "archives": {"gltf": {"size": 10}},
                    "tags": [{"name": "armor"}],
                },
            ]
        }

        def fetch_text(url: str, *, timeout: float) -> str:
            if url.endswith("+README/"):
                return "readme"
            if url.endswith("+catalogue/"):
                return listing_html
            if url.endswith("one.json"):
                return json.dumps(shard_payload)
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as temp_dir, mock.patch("cdmw.core.model_catalogue._fetch_text", side_effect=fetch_text):
            manifest = build_mirror_catalogue_index(
                mirror_url=DEFAULT_MODEL_MIRROR_URL,
                output_dir=Path(temp_dir),
                index_query="sword",
                clear_existing=True,
            )
            rows = search_catalogue_records(Path(temp_dir) / "mirror_catalogue.sqlite", "sword", limit=10)
            all_rows = search_catalogue_records(Path(temp_dir) / "mirror_catalogue.sqlite", "", limit=10)

        self.assertTrue(manifest["index_scoped"])
        self.assertEqual(manifest["indexed_model_records_this_run"], 1)
        self.assertEqual(manifest["seen_model_records_this_run"], 2)
        self.assertEqual([row["uid"] for row in rows], ["aaaa"])
        self.assertEqual([row["uid"] for row in all_rows], ["aaaa"])

    def test_upsert_new_records_does_not_scan_existing_full_text_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            conn = initialize_catalogue_db(Path(temp_dir) / "catalogue.sqlite")
            try:
                self.assertEqual(conn.execute("SELECT value FROM metadata WHERE key = 'fts5_enabled'").fetchone()[0], "1")
                upsert_catalogue_records(
                    conn,
                    [{"uid": f"old-{index}", "name": "Existing model"} for index in range(5000)],
                    shard_name="old.json",
                    shard_url="https://example.test/old.json",
                )
                progress_calls = 0

                def count_steps() -> int:
                    nonlocal progress_calls
                    progress_calls += 1
                    return 0

                conn.set_progress_handler(count_steps, 100)
                upsert_catalogue_records(
                    conn,
                    [{"uid": f"new-{index}", "name": "Incoming model"} for index in range(100)],
                    shard_name="new.json",
                    shard_url="https://example.test/new.json",
                )
                conn.set_progress_handler(None, 0)
                # A generous VM-operation budget, independent of machine speed:
                # scanning 5,000 existing FTS rows per insertion exceeds it.
                self.assertLess(progress_calls * 100, 500_000)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM models_fts WHERE models_fts MATCH 'Incoming'").fetchone()[0], 100)
            finally:
                conn.close()

    def test_upsert_replaces_full_text_tokens_and_same_batch_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            conn = initialize_catalogue_db(Path(temp_dir) / "catalogue.sqlite")
            try:
                upsert_catalogue_records(
                    conn, [{"uid": "one", "name": "Obsolete"}, {"uid": "other", "name": "Unchanged"}],
                    shard_name="one.json", shard_url="https://example.test/one.json",
                )
                upsert_catalogue_records(
                    conn,
                    [{"uid": "one", "name": "Intermediate"}, {"uid": "one", "name": "Replacement"},
                     {"uid": "new", "name": "Discarded"}, {"uid": "new", "name": "Final"}],
                    shard_name="two.json", shard_url="https://example.test/two.json",
                )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM models_fts").fetchone()[0], 3)
                for obsolete in ("Obsolete", "Intermediate", "Discarded"):
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM models_fts WHERE models_fts MATCH ?", (obsolete,)).fetchone()[0], 0)
                for current in ("Replacement", "Unchanged", "Final"):
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM models_fts WHERE models_fts MATCH ?", (current,)).fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT name FROM models WHERE uid = 'one'").fetchone()[0], "Replacement")
            finally:
                conn.close()

    def test_mirror_shard_cache_is_bound_to_full_source_url(self) -> None:
        fetched_shards: list[str] = []

        def fetch_text(url: str, *, timeout: float) -> str:
            if url.endswith("+README/"):
                return "readme"
            if url.endswith("+catalogue/"):
                return '<a href="one.json">one.json</a>'
            fetched_shards.append(url)
            name = "Alpha" if "alpha.test" in url else "Beta"
            return json.dumps({"results": [{"uid": name.lower(), "name": name, "archives": {"gltf": {"size": 10}}}]})

        with tempfile.TemporaryDirectory() as temp_dir, mock.patch("cdmw.core.model_catalogue._fetch_text", side_effect=fetch_text):
            root = Path(temp_dir)
            legacy_cache = root / "catalogue_shards"
            legacy_cache.mkdir()
            (legacy_cache / "one.json").write_text(json.dumps({"results": [{"uid": "legacy", "name": "Unbound"}]}), encoding="utf-8")
            for mirror, expected in (("alpha", "Alpha"), ("beta", "Beta"), ("alpha", "Alpha")):
                base_url = f"https://{mirror}.test/models/"
                build_mirror_catalogue_index(mirror_url=base_url, output_dir=root, clear_existing=True)
                rows = search_catalogue_records(root / "mirror_catalogue.sqlite", "", limit=10)
                self.assertEqual([row["name"] for row in rows], [expected])
                self.assertTrue(rows[0]["gltf_url"].startswith(base_url))
            self.assertEqual(fetched_shards, ["https://alpha.test/models/+catalogue/one.json", "https://beta.test/models/+catalogue/one.json"])

    def test_damaged_cached_shard_is_refetched(self) -> None:
        fetched_shards: list[str] = []

        def fetch_text(url: str, *, timeout: float) -> str:
            if url.endswith("+README/"):
                return "readme"
            if url.endswith("+catalogue/"):
                return '<a href="one.json">one.json</a>'
            fetched_shards.append(url)
            return json.dumps({"results": [{"uid": "alpha", "name": "Alpha", "archives": {"gltf": {"size": 10}}}]})

        with tempfile.TemporaryDirectory() as temp_dir, mock.patch("cdmw.core.model_catalogue._fetch_text", side_effect=fetch_text):
            root = Path(temp_dir)
            base_url = "https://alpha.test/models/"
            build_mirror_catalogue_index(mirror_url=base_url, output_dir=root, clear_existing=True)
            shard = next((root / "catalogue_shards").rglob("one.json"))
            shard.write_text('{"results": [{"uid": "trunc', encoding="utf-8")
            build_mirror_catalogue_index(mirror_url=base_url, output_dir=root, clear_existing=True)
            rows = search_catalogue_records(root / "mirror_catalogue.sqlite", "", limit=10)
            self.assertEqual([row["name"] for row in rows], ["Alpha"])
            self.assertEqual(len(fetched_shards), 2)
            self.assertEqual(json.loads(shard.read_text(encoding="utf-8"))["results"][0]["uid"], "alpha")

    def test_cancelled_index_keeps_committed_pages_but_reports_cancelled(self) -> None:
        stop_event = threading.Event()

        def fetch_text(url: str, *, timeout: float) -> str:
            if url.endswith("+README/"):
                return "readme"
            if url.endswith("+catalogue/"):
                return '<a href="one.json">one.json</a><a href="two.json">two.json</a>'
            stop_event.set()
            return json.dumps({"results": [{"uid": "alpha", "name": "Alpha"}]})

        with tempfile.TemporaryDirectory() as temp_dir, mock.patch("cdmw.core.model_catalogue._fetch_text", side_effect=fetch_text):
            root = Path(temp_dir)
            with self.assertRaises(RunCancelled):
                build_mirror_catalogue_index(mirror_url="https://alpha.test/models/", output_dir=root, stop_event=stop_event)
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["indexed_catalogue_pages"], 1)
            self.assertEqual(catalogue_stats(root / "mirror_catalogue.sqlite")["models"], 1)

    def test_zip_member_with_inner_drive_or_stream_colon_is_rejected(self) -> None:
        from cdmw.core.model_catalogue_zip import safe_zip_member_name

        for name in ("x/C:/Windows/evil.txt", "x/C:evil.txt", "a/file.gltf:ads", "C:/evil.txt"):
            self.assertEqual(safe_zip_member_name(name), "", name)
        self.assertEqual(safe_zip_member_name("scene\\model.gltf"), "scene/model.gltf")

    def test_mirror_uid_that_is_not_a_plain_name_cannot_download(self) -> None:
        record = {"uid": "ab/../../../../evil", "name": "Evil", "archives": {"glb": {"size": 10}}}
        self.assertEqual(mirror_download_candidates(record, DEFAULT_MODEL_MIRROR_URL), ())
        candidate = MirrorDownloadCandidate("glb", "GLB", "https://mirror.test/ev.glb", "ev.glb", True)
        with tempfile.TemporaryDirectory() as temp_dir, mock.patch("cdmw.core.model_catalogue._download_url_to_file") as download:
            with self.assertRaises(ValueError):
                download_mirror_model_candidate(record, candidate, output_root=Path(temp_dir) / "downloads")
            download.assert_not_called()
            self.assertFalse((Path(temp_dir) / "downloads").exists())
        safe = {"uid": "abc123", "name": "Ok"}
        bad_name = MirrorDownloadCandidate("glb", "GLB", "https://mirror.test/ev.glb", "..\\ev.glb", True)
        with tempfile.TemporaryDirectory() as temp_dir, self.assertRaises(ValueError):
            download_mirror_model_candidate(safe, bad_name, output_root=temp_dir)

    def test_nested_zip_reopen_reuses_cache_and_repairs_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "outer.zip"
            destination = root / "extracted"
            nested = io.BytesIO()
            with zipfile.ZipFile(nested, "w") as zip_file:
                zip_file.writestr("scene/model.gltf", "clean")
                zip_file.writestr("scene/model.bin", "data")
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("source/model.zip", nested.getvalue())

            resolved = resolve_importable_model_path(archive, extract_root=destination)
            self.assertIsNotNone(resolved)
            self.assertFalse(resolved.is_relative_to(destination))
            with mock.patch("cdmw.core.model_catalogue.atomic_publish_directory") as publish:
                self.assertEqual(resolve_importable_model_path(archive, extract_root=destination), resolved)
                publish.assert_not_called()

            # Neither an unexpected outer directory (including the old derived
            # cache location) nor a modified inner file may bypass validation.
            dirty_directory = destination / ".cdmw_nested_zip"
            dirty_directory.mkdir()
            (dirty_directory / "unexpected.txt").write_text("unexpected", encoding="utf-8")
            resolved.write_text("dirty", encoding="utf-8")
            with mock.patch("cdmw.core.model_catalogue.atomic_publish_directory", wraps=atomic_publish_directory) as publish:
                self.assertEqual(resolve_importable_model_path(archive, extract_root=destination), resolved)
                self.assertEqual(publish.call_count, 2)
            self.assertFalse(dirty_directory.exists())
            self.assertEqual(resolved.read_text(encoding="utf-8"), "clean")

    def test_nested_zip_cache_distinguishes_outer_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            resolved_paths = []
            for name in ("first", "second"):
                archive = root / f"{name}.zip"
                nested = io.BytesIO()
                with zipfile.ZipFile(nested, "w") as zip_file:
                    zip_file.writestr("scene/model.gltf", name)
                with zipfile.ZipFile(archive, "w") as zip_file:
                    zip_file.writestr("source/model.zip", nested.getvalue())
                resolved = resolve_importable_model_path(archive, extract_root=root / name)
                self.assertIsNotNone(resolved)
                resolved_paths.append(resolved)
            self.assertNotEqual(*resolved_paths)
            self.assertEqual([path.read_text(encoding="utf-8") for path in resolved_paths], ["first", "second"])

    def test_safe_extract_zip_blocks_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "bad.zip"
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("../escape.gltf", "{}")

            with self.assertRaisesRegex(ValueError, "Unsafe path"):
                safe_extract_zip(archive, root / "out")

    def test_safe_extract_zip_replaces_stale_destination_contents(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "model.zip"
            destination = root / "out"
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("scene/model.gltf", "{}")
                zip_file.writestr("scene/old.png", b"old")
            safe_extract_zip(archive, destination)
            self.assertTrue((destination / "scene" / "old.png").is_file())

            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("scene/model.gltf", '{"asset": {"version": "2.0"}}')
            safe_extract_zip(archive, destination)

            self.assertTrue((destination / "scene" / "model.gltf").is_file())
            self.assertFalse((destination / "scene" / "old.png").exists())

    def test_safe_extract_zip_replaces_dirty_same_archive_destination(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "model.zip"
            destination = root / "out"
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("scene/model.gltf", "clean")

            safe_extract_zip(archive, destination)
            (destination / "scene" / "model.gltf").write_text("dirty", encoding="utf-8")
            safe_extract_zip(archive, destination)

            self.assertEqual("clean", (destination / "scene" / "model.gltf").read_text(encoding="utf-8"))

    def test_safe_extract_zip_reuses_verified_complete_destination(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "model.zip"
            destination = root / "out"
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("scene/model.gltf", "clean")
                zip_file.writestr("scene/model.bin", b"mesh data")

            safe_extract_zip(archive, destination)
            with mock.patch("cdmw.core.model_catalogue.atomic_publish_directory") as publish:
                safe_extract_zip(archive, destination)

            publish.assert_not_called()
            self.assertEqual("clean", (destination / "scene" / "model.gltf").read_text(encoding="utf-8"))

    def test_safe_extract_zip_enforces_member_and_expanded_size_limits(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "large.zip"
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("a.gltf", b"123456")
                zip_file.writestr("b.bin", b"123456")

            with self.assertRaisesRegex(ValueError, "too many members"):
                safe_extract_zip(archive, root / "members", max_members=1)
            with self.assertRaisesRegex(ValueError, "expanded size"):
                safe_extract_zip(archive, root / "bytes", max_total_bytes=10)

    def test_safe_extract_zip_rejects_high_compression_ratio_and_low_disk_space(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            compressed_archive = root / "compressed.zip"
            with zipfile.ZipFile(compressed_archive, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
                zip_file.writestr("scene/model.bin", b"\0" * (2 * 1024 * 1024))
            with self.assertRaisesRegex(ValueError, "compression ratio"):
                safe_extract_zip(compressed_archive, root / "compressed", ratio_check_min_bytes=1024 * 1024)

            normal_archive = root / "normal.zip"
            with zipfile.ZipFile(normal_archive, "w") as zip_file:
                zip_file.writestr("scene/model.gltf", "1234")
            with mock.patch("cdmw.core.model_catalogue.shutil.disk_usage", return_value=mock.Mock(free=3)):
                with self.assertRaisesRegex(ValueError, "free disk space"):
                    safe_extract_zip(normal_archive, root / "no-space")

    def test_safe_extract_zip_accepts_small_highly_compressible_textures(self) -> None:
        # A flat 1 MiB gloss map packs about 460:1. It is harmless at that size, and
        # the archive name is not ASCII, as mods shared from Chinese sites often are.
        name = "暗月大剑"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / f"{name}.zip"
            texture = b"DDS " + bytes(1024 * 1024)
            member = "files/character/texture/cd_phm_02_sword_0034_mg.dds"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
                zip_file.writestr(member, texture)
                zip_file.writestr("files/character/cd_phm_02_sword_0034.pac", b"PAR " + bytes(range(256)) * 64)
            with zipfile.ZipFile(archive) as zip_file:
                info = zip_file.getinfo(member)
            self.assertGreater(info.file_size / info.compress_size, 200)
            safe_extract_zip(archive, root / name)
            self.assertEqual((root / name / member).read_bytes(), texture)

    def test_safe_extract_zip_rejects_case_collisions_and_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "duplicate.zip"
            with zipfile.ZipFile(archive, "w") as zip_file:
                zip_file.writestr("Scene/model.gltf", "{}")
                zip_file.writestr("scene/MODEL.gltf", "{}")
            with self.assertRaisesRegex(ValueError, "Duplicate path"):
                safe_extract_zip(archive, root / "duplicate")

            cancelled = threading.Event()
            cancelled.set()
            with self.assertRaises(RunCancelled):
                safe_extract_zip(archive, root / "cancelled", stop_event=cancelled)
            self.assertFalse((root / "cancelled").exists())

    def test_streaming_download_enforces_free_space_and_removes_temporary_file(self) -> None:
        class Response:
            headers = {"Content-Length": "4"}

            def __enter__(self):
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self, _size: int) -> bytes:
                return b"data"

        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "model.glb"
            with (
                mock.patch("cdmw.core.model_catalogue.urlopen", return_value=Response()),
                mock.patch("cdmw.core.model_catalogue.shutil.disk_usage", return_value=mock.Mock(free=3)),
            ):
                with self.assertRaisesRegex(ValueError, "free disk space"):
                    _download_url_to_file("https://example.test/model.glb", output, timeout=1.0, min_free_bytes=0)

            self.assertFalse(output.exists())
            self.assertEqual([], list(output.parent.glob(".model.glb.*.tmp")))

    def test_streaming_download_enforces_total_elapsed_timeout(self) -> None:
        class SlowResponse:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self, _size: int) -> bytes:
                time.sleep(0.02)
                return b"data"

        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "model.glb"
            with mock.patch("cdmw.core.model_catalogue.urlopen", return_value=SlowResponse()):
                with self.assertRaisesRegex(TimeoutError, "total time limit"):
                    _download_url_to_file("https://example.test/model.glb", output, timeout=0.001, min_free_bytes=0)

            self.assertFalse(output.exists())
            self.assertEqual([], list(output.parent.glob(".model.glb.*.tmp")))

    def test_streaming_download_cancellation_removes_temporary_file(self) -> None:
        class Response:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self, _size: int) -> bytes:
                raise AssertionError("cancelled download must not read")

        cancelled = threading.Event()
        cancelled.set()
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "model.glb"
            with mock.patch("cdmw.core.model_catalogue.urlopen", return_value=Response()):
                with self.assertRaises(RunCancelled):
                    _download_url_to_file(
                        "https://example.test/model.glb",
                        output,
                        timeout=1.0,
                        stop_event=cancelled,
                        min_free_bytes=0,
                    )

            self.assertFalse(output.exists())
            self.assertEqual([], list(output.parent.glob(".model.glb.*.tmp")))


if __name__ == "__main__":
    unittest.main()
