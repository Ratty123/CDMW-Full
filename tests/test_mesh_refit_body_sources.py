"""Morph & Refit Load body: read-only DMM and local body sources."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest

from cdmw.models import ArchiveEntry
from cdmw.services.mesh_refit_body_sources import (
    REFERENCE_NOTE_PREFIX, check_body_compatibility, is_body_pac_path, is_reference_body_entry,
    local_body_candidate, scan_dmm_body_mods, stage_refit_body,
)
from cdmw.services.mesh_refit_extensions import validated_refit_extensions
from tests.test_mesh_pac_topology_serializer import _pac_fixture

BODY = "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001.pac"


def _dmm(tmp_path: Path) -> Path:
    install = tmp_path / "DMM"
    mods = install / "mods"
    (mods / "HeroineBody" / "0009" / "character/model/1_pc/2_phw/nude").mkdir(parents=True)
    (install / "DMM.exe").write_bytes(b"MZ")
    (install / "config.json").write_text(json.dumps({"configVersion": 1, "activeBrowserMods": ["HeroineBody"]}))
    heroine = mods / "HeroineBody"
    (heroine / "mod.json").write_text(json.dumps({"modinfo": {"title": "Heroine Body", "version": "2"}}))
    (heroine / "0009" / BODY).write_bytes(_pac_fixture(skinned=True))
    (heroine / "0009" / BODY.replace(".pac", ".pac_xml")).write_bytes(b"<Materials/>")
    (heroine / "0009" / "character/model/1_pc/2_phw/nude/other_body.pac_xml").write_bytes(b"<Other/>")
    fit = mods / "FemaleFit"
    (fit / "character/model/1_pc/2_phw/armor").mkdir(parents=True)
    (fit / "mod.json").write_text(json.dumps({"modinfo": {"title": "Female Armor Fit"}}))
    (fit / "character/model/1_pc/2_phw/armor/cd_phw_00_ub_0001.pac").write_bytes(b"PAR armor")
    (fit / "character/model/1_pc/2_phw/nude").mkdir(parents=True)
    (fit / "character/model/1_pc/2_phw/nude/phw_00_nude_10_0001.pac").write_bytes(_pac_fixture(skinned=True))
    unrelated = mods / "Textures"
    (unrelated / "ui").mkdir(parents=True)
    (unrelated / "ui" / "nude.pac").write_bytes(b"not a game tree")
    return install


def _witness(root: Path):
    rows = {}
    for parent, dirs, files in os.walk(root):
        for name in (*dirs, *files):
            path = Path(parent) / name
            stat = path.stat()
            rows[str(path)] = (stat.st_size, stat.st_mtime_ns,
                               hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "")
    return rows


def test_body_paths():
    assert is_body_pac_path(BODY)
    assert is_body_pac_path("character/model/1_pc/1_phm/cd_phm_00_nude_00_0001.pac")
    assert not is_body_pac_path("character/model/1_pc/2_phw/armor/cd_phw_00_ub_0001.pac")
    assert not is_body_pac_path("ui/nude.pac")


def test_scan_finds_body_mods_and_changes_nothing(tmp_path):
    install = _dmm(tmp_path)
    before = _witness(install)
    found = scan_dmm_body_mods(str(install))
    assert _witness(install) == before
    by_path = {(c.mod_title, c.game_path): c for c in found}
    assert set(by_path) == {("Heroine Body", BODY), ("Female Armor Fit", "character/model/1_pc/2_phw/nude/phw_00_nude_10_0001.pac")}
    heroine = by_path[("Heroine Body", BODY)]
    assert heroine.kind == "dmm" and heroine.mod_kind == "body" and heroine.selected_in_dmm
    assert by_path[("Female Armor Fit", "character/model/1_pc/2_phw/nude/phw_00_nude_10_0001.pac")].mod_kind == "fit"
    assert any(path.endswith(".pac_xml") for path, _file in heroine.companions)


def test_staging_copies_only_the_body_and_its_own_sidecar(tmp_path):
    install = _dmm(tmp_path)
    before = _witness(install)
    candidate = next(c for c in scan_dmm_body_mods(str(install)) if c.mod_title == "Heroine Body")
    staged = stage_refit_body(candidate, tmp_path / "staging")
    assert _witness(install) == before
    assert staged.entry.path == BODY and is_reference_body_entry(staged.entry)
    assert staged.entry.prepared_note == REFERENCE_NOTE_PREFIX + "dmm"
    assert Path(staged.entry.prepared_path).read_bytes() == candidate.file.read_bytes()
    assert not str(staged.entry.prepared_path).startswith(str(install))
    assert [c.path for c in staged.companions] == [BODY.replace(".pac", ".pac_xml")]


def test_a_changed_source_is_refused(tmp_path):
    install = _dmm(tmp_path)
    candidate = next(c for c in scan_dmm_body_mods(str(install)) if c.mod_title == "Heroine Body")
    candidate.file.write_bytes(candidate.file.read_bytes() + b"x")
    with pytest.raises(ValueError, match="changed"):
        stage_refit_body(candidate, tmp_path / "staging")


def test_scan_requires_dmm(tmp_path):
    with pytest.raises(ValueError, match="DMM was not found"):
        scan_dmm_body_mods(str(tmp_path))


def test_local_file_infers_its_game_path_or_needs_one(tmp_path):
    tree = tmp_path / "export" / "character" / "model" / "1_pc" / "2_phw" / "nude"
    tree.mkdir(parents=True)
    file = tree / "custom_nude.pac"
    file.write_bytes(_pac_fixture(skinned=True))
    candidate = local_body_candidate(file)
    assert candidate.game_path == "character/model/1_pc/2_phw/nude/custom_nude.pac"
    loose = tmp_path / "loose.pac"
    loose.write_bytes(_pac_fixture(skinned=True))
    bare = local_body_candidate(loose)
    assert bare.game_path == ""
    with pytest.raises(ValueError, match="rig"):
        stage_refit_body(bare, tmp_path / "staging")
    named = local_body_candidate(loose, "character/model/1_pc/1_phm/nude/loose.pac")
    assert stage_refit_body(named, tmp_path / "staging").entry.prepared_note.endswith("local")
    with pytest.raises(ValueError):
        local_body_candidate(tmp_path / "missing.pac")
    with pytest.raises(ValueError):
        local_body_candidate(loose, "textures/loose.pac")


def test_compatibility_needs_a_skinned_pac():
    report = check_body_compatibility(_pac_fixture(skinned=True), BODY, None)
    assert report.skinned and report.vertices > 0
    with pytest.raises(ValueError, match="no skin weights"):
        check_body_compatibility(_pac_fixture(), BODY, None)
    with pytest.raises(ValueError, match="not a PAC"):
        check_body_compatibility(b"nope", BODY, None)


def test_merged_dependencies_put_the_body_first(tmp_path):
    from cdmw.ui.mesh_editor.archive_refit_flow import merged_body_dependencies

    install = _dmm(tmp_path)
    candidate = next(c for c in scan_dmm_body_mods(str(install)) if c.mod_title == "Heroine Body")
    staged = stage_refit_body(candidate, tmp_path / "staging")
    game_body = ArchiveEntry(BODY, Path("0009/0.pamt"), Path("0009/0.paz"), 0, 1, 1, 0, 0)
    target = SimpleNamespace(entries=(game_body,), entries_by_normalized_path=MappingProxyType({BODY: (game_body,)}),
                             entries_by_basename=MappingProxyType({"phw_00_nude_00_0001.pac": (game_body,)}),
                             remote=True)
    merged = merged_body_dependencies(target, staged)
    assert merged.selected_entry is staged.entry
    assert merged.entry_for_path(BODY) is staged.entry
    assert merged.entry_matching(staged.entry) is staged.entry
    assert merged.entries_by_normalized_path[BODY][1] is game_body


def test_reference_bodies_join_only_as_body(tmp_path):
    from cdmw.services.mesh_archive_refit import append_archive_refit

    entry = ArchiveEntry(BODY, tmp_path / "x.pac", tmp_path / "x.pac", 0, 1, 1, 0, 0,
                         prepared_note=REFERENCE_NOTE_PREFIX + "local")
    current = SimpleNamespace(archive_refit_context=None, texture_resources=(), mesh=SimpleNamespace(submeshes=[]))
    incoming = SimpleNamespace(texture_resources=())
    with pytest.raises(ValueError, match="only be loaded as the body"):
        append_archive_refit(current, entry, incoming, entry, "armor")


def test_draft_extensions_validate_and_drop_unknown_records():
    rows = validated_refit_extensions({
        "jiggle_transfer": {"version": 1, "strength": 0.5},
        "body_hiding": {"version": 1, "tag": "Hand"},
        "from_the_future": {"anything": True},
    })
    assert [key for key, _ in rows] == ["body_hiding", "jiggle_transfer"]
    with pytest.raises(ValueError):
        validated_refit_extensions({"jiggle_transfer": {"version": 1, "strength": 5}})


def test_one_oversized_mod_is_skipped_not_the_whole_library(tmp_path, monkeypatch):
    install = _dmm(tmp_path)
    huge = install / "mods" / "Huge" / "files"
    huge.mkdir(parents=True)
    for index in range(5):
        (huge / f"{index}.txt").write_bytes(b"x")
    monkeypatch.setattr("cdmw.services.mesh_refit_body_sources.MAX_SCAN_FILES", 4)
    found = scan_dmm_body_mods(str(install))
    assert ("Huge", "more than 4 files") in found.skipped
    assert any(c.mod_title == "Heroine Body" for c in found)


def test_local_body_maps_pac_xml_to_modelproperty_and_merges_without_target_deps(tmp_path: Path) -> None:
    from cdmw.ui.mesh_editor.archive_refit_flow import merged_body_dependencies

    body_path = tmp_path / "custom" / BODY
    body_path.parent.mkdir(parents=True)
    body_path.write_bytes(_pac_fixture(skinned=True))
    body_path.with_suffix(".pac_xml").write_bytes(b"<Materials/>")

    candidate = local_body_candidate(body_path)
    assert dict(candidate.companions) == {"character/modelproperty/1_pc/2_phw/nude/phw_00_nude_00_0001.pac_xml": body_path.with_suffix(".pac_xml")}
    staged = stage_refit_body(candidate, tmp_path / "staging")
    assert [c.path for c in staged.companions] == ["character/modelproperty/1_pc/2_phw/nude/phw_00_nude_00_0001.pac_xml"]
    merged = merged_body_dependencies(None, staged)
    assert merged.selected_entry is staged.entry
    assert merged.entry_for_path(BODY) is staged.entry
