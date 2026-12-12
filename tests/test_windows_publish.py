"""Run with unittest discovery on each supported Windows Python. No Qt or game required."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cdmw.core.atomic_file import atomic_publish_directory, atomic_publish_paths
from cdmw.services.mesh_refit_body_sources import scan_dmm_body_mods
from tools.placement_studio.packaging import PackageMetadata, _validate_destination, package_destinations


class SourceRuntime(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / "stage"
        self.stage.mkdir()
        (self.stage / "sample.txt").write_bytes(b"fixture")
        self.final = self.root / "Example - DMM"

    def test_one_directory(self):
        atomic_publish_directory(self.stage, self.final, replace_existing=False)
        self.assertEqual((self.final / "sample.txt").read_bytes(), b"fixture")

    def test_grouped_output(self):
        atomic_publish_paths([(self.stage, self.final)], replace_existing=False)
        self.assertEqual((self.final / "sample.txt").read_bytes(), b"fixture")

    def test_ordinary_mod_library(self):
        (self.root / "mods" / "Example").mkdir(parents=True)
        (self.root / "DMM.exe").write_bytes(b"fixture")
        self.assertEqual(len(scan_dmm_body_mods(str(self.root))), 0)

    def test_ordinary_package_name(self):
        result = package_destinations(PackageMetadata("Example"), out_root=self.root, managers=("DMM",))
        self.assertEqual(result, [self.final])

    def test_ordinary_destination(self):
        _validate_destination(self.final, replace_existing=False)

    def test_reserved_names(self):
        from tools.placement_studio.packaging import PackagingError

        for name in ("CON.txt", "a?", "conin$", "LPT³.prn", "aux .mod", "trailing."):
            with self.subTest(name=name), self.assertRaises(PackagingError):
                package_destinations(PackageMetadata(name), out_root=self.root)

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_junction_to_game_remains_protected(self):
        import _winapi
        from cdmw.core.protected_roots import ProtectedGameFolderWrite
        from tools.placement_studio.packaging import PackagingError

        game = self.root / "game"
        (game / "meta").mkdir(parents=True)
        (game / "meta/0.papgt").touch()
        (game / "bin64").mkdir()
        (game / "bin64/CrimsonDesert.exe").touch()
        link = self.stage / "link"
        _winapi.CreateJunction(str(game), str(link))
        with self.assertRaises(PackagingError):
            _validate_destination(link, replace_existing=True)
        with self.assertRaises(ProtectedGameFolderWrite):
            atomic_publish_directory(self.stage, self.final, replace_existing=False)
        self.assertTrue((game / "meta/0.papgt").is_file())
