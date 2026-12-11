from __future__ import annotations

import os
from pathlib import Path

import pytest

from cdmw.core import archive_scan_cache
from cdmw.core.archive_scan_cache import discover_pamt_files
from cdmw.models import ArchiveEntry
from cdmw.domain.archives.discovery import BUILTIN_IGNORED_ARCHIVE_FOLDERS, normalize_ignored_archive_folders


def test_custom_nested_folders_are_pruned_without_hiding_similar_names(tmp_path, monkeypatch):
    ignored = tmp_path / "Extras" / "Old"
    live = [tmp_path / "0009" / "0.pamt", tmp_path / "Extras" / "Old2" / "0.pamt",
            tmp_path / "Old" / "0.pamt"]
    for path in [*live, ignored / "nested" / "0.pamt"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"index")
    real_scandir = os.scandir

    def checked_scandir(path):
        assert not Path(path).is_relative_to(ignored)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", checked_scandir)
    assert set(discover_pamt_files(tmp_path, ignored_folders=["extras\\OLD"])) == set(live)
    assert discover_pamt_files(ignored / "nested" / "0.pamt", ignored_folders=["extras/old"]) == [ignored / "nested" / "0.pamt"]


@pytest.mark.parametrize("path", ["", ".", "..", "../old", "/old", "C:/old", "old/../live", "old/*", "old//nested"])
def test_ignored_folders_reject_ambiguous_or_outside_paths(path):
    with pytest.raises(ValueError):
        normalize_ignored_archive_folders([path])


def test_ignored_folders_normalize_separators_and_duplicate_case():
    assert normalize_ignored_archive_folders([" Extras\\Old/ ", "extras/old"]) == ("Extras/Old",)


def test_bin64_bsx_cdal_and_mod_loader_folders_are_pruned_at_known_paths_only(tmp_path, monkeypatch):
    ignored = [
        tmp_path / ".CrimsonModsCache",
        tmp_path / "BIN64",
        tmp_path / "bsx",
        tmp_path / "CDAL",
        tmp_path / "CrimsonFastLoad",
        tmp_path / "dmm",
    ]
    live = [
        tmp_path / "0009" / "0.pamt",
        tmp_path / "bin64_extra" / "0.pamt",
        tmp_path / "extras" / ".CrimsonModsCache" / "0.pamt",
        tmp_path / "extras" / "BSX" / "0.pamt",
    ]
    ignored_files = [
        *(root / "main" / "hash" / "0009" / "0.pamt" for root in ignored),
        tmp_path / "BIN64" / "BSX" / "plugins" / "mount_probe_dumps" / "character" / "model"
        / "4_riding" / "r0002_00_fourfeet" / "r0002_00_horse" / "r0002_00_horse.pamt",
        tmp_path / "BIN64" / "CDAL" / "packs" / "0.pamt",
        tmp_path / "BIN64" / "dmm" / "files" / "0.pamt",
        tmp_path / "BIN64" / "CrimsonFastLoad" / "0.pamt",
        tmp_path / "BIN64" / ".CrimsonModsCache" / "main" / "0.pamt",
    ]
    for path in [*live, *ignored_files]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"index")
    real_scandir = os.scandir

    def checked_scandir(path):
        assert not any(Path(path).is_relative_to(root) for root in ignored)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", checked_scandir)
    assert set(discover_pamt_files(tmp_path)) == set(live)


@pytest.mark.parametrize("folder", BUILTIN_IGNORED_ARCHIVE_FOLDERS)
def test_default_ignored_folder_can_be_restored_or_all_exclusions_cleared(tmp_path, folder):
    ignored_index = tmp_path / folder.swapcase() / "0009" / "0.pamt"
    live_index = tmp_path / "0009" / "0.pamt"
    for path in (ignored_index, live_index):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"index")
    assert discover_pamt_files(tmp_path) == [live_index]
    remaining = [name for name in BUILTIN_IGNORED_ARCHIVE_FOLDERS if name != folder]
    assert set(discover_pamt_files(tmp_path, ignored_folders=remaining, use_default_ignored_folders=False)) == {live_index, ignored_index}
    assert set(discover_pamt_files(tmp_path, use_default_ignored_folders=False)) == {live_index, ignored_index}


@pytest.mark.parametrize("live_parent", ["", "game_files"])
def test_archive_discovery_does_not_visit_backup_or_mod_library_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_parent: str
) -> None:
    live_indexes = [
        tmp_path / live_parent / "0009" / "0.pamt",
        tmp_path / live_parent / "0036" / "0.pamt",
        tmp_path / "0.pamt",
    ]
    ignored_roots = [
        tmp_path / "BaCkUpS",
        tmp_path / "Cdmods",
        tmp_path / ".CdMw",
        tmp_path / "CrImSoNfOrGe_BaCkUpS",
    ]
    ignored_indexes = [
        ignored_roots[0] / "vault" / "5c03e5214c46a260" / "files" / "0009" / "0.pamt",
        ignored_roots[1] / "some_mod" / "0009" / "0.pamt",
        ignored_roots[2] / "virtual-loader" / "generations" / "previous" / "files" / "0041" / "0.pamt",
        ignored_roots[3] / "20261002_173535" / "0.pamt",
    ]
    for index in [*live_indexes, *ignored_indexes]:
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_bytes(b"synthetic index")

    real_scandir = os.scandir

    def checked_scandir(path: str | os.PathLike[str]):
        directory = Path(path)
        assert not any(directory.is_relative_to(root) for root in ignored_roots)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", checked_scandir)
    assert set(discover_pamt_files(tmp_path)) == set(live_indexes)


@pytest.mark.parametrize("storage", ["backups", ".cdmw", "crimsonforge_backups", ".CrimsonModsCache", "bin64", "BSX", "CDAL"])
def test_explicit_backup_index_remains_available_for_inspection(tmp_path: Path, storage: str) -> None:
    backup_index = tmp_path / storage / "vault" / "files" / "0009" / "0.pamt"
    backup_index.parent.mkdir(parents=True)
    backup_index.write_bytes(b"synthetic index")

    assert discover_pamt_files(backup_index) == [backup_index]


@pytest.mark.parametrize("storage", ["backups", ".cdmw", "crimsonforge_backups", ".CrimsonModsCache", "bin64", "BSX", "CDAL"])
def test_legacy_scan_cache_with_backup_entries_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, storage: str
) -> None:
    indexes = [
        tmp_path / "0009" / "0.pamt",
        tmp_path / storage / "vault" / "files" / "0009" / "0.pamt",
    ]
    entries = []
    for index in indexes:
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_bytes(b"synthetic index")
        paz = index.with_suffix(".paz")
        paz.write_bytes(b"payload")
        entries.append(ArchiveEntry("text/hello.txt", index, paz, 0, 7, 7, 0, 0))

    cache_root = tmp_path / "cache"
    # Seed a valid cache using the previous policy, which included the backup index.
    with monkeypatch.context() as old_policy:
        old_policy.setattr(archive_scan_cache, "discover_pamt_files", lambda _: indexes)
        archive_scan_cache.save_archive_scan_cache(tmp_path, cache_root, entries)
        assert archive_scan_cache.load_archive_scan_cache(tmp_path, cache_root) is not None

    assert archive_scan_cache.load_archive_scan_cache(tmp_path, cache_root) is None


def test_list_archive_entries_skips_bsx_cdal_and_bin64_dumps_and_respects_custom_ignored(tmp_path: Path) -> None:
    from tests.test_new_item_provenance import build_package
    from cdmw.workers.new_item_workers import list_archive_entries

    game_root = tmp_path / "game"
    valid_pamt = build_package(game_root, {"text/hello.txt": b"hi"})
    for dump in (
        game_root / "bin64" / "BSX" / "plugins" / "mount_probe_dumps" / "character" / "model"
        / "4_riding" / "r0002_00_fourfeet" / "r0002_00_horse" / "r0002_00_horse.pamt",
        game_root / "bin64" / "CDAL" / "packs" / "0.pamt",
        game_root / "BSX" / "dump.pamt",
        game_root / "CDAL" / "dump.pamt",
    ):
        dump.parent.mkdir(parents=True, exist_ok=True)
        dump.write_bytes(b"truncated non-archive pamt")

    catalogue = list_archive_entries(game_root, lambda _msg: None, None)
    assert [entry.pamt_path for entry in catalogue.entries] == [valid_pamt]

    custom_bad = game_root / "CustomDump" / "0.pamt"
    custom_bad.parent.mkdir(parents=True, exist_ok=True)
    custom_bad.write_bytes(b"truncated")
    with pytest.raises(ValueError, match="Cannot read archive index"):
        list_archive_entries(game_root, lambda _msg: None, None)
    filtered = list_archive_entries(
        game_root,
        lambda _msg: None,
        None,
        ignored_folders=("CustomDump",),
    )
    assert [entry.pamt_path for entry in filtered.entries] == [valid_pamt]
