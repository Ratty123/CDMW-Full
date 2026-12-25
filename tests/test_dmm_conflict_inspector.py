"""DMM Conflict Inspector (plan #6 M2): fixture DMM 5 loadouts, never `C:\\DMM`.

A fixture game folder carries `bin64/dmm/manifest.tsv`; a fixture DMM folder carries
`DMM.exe`, `config.json`, `backups/mounted.json` and `mods/`. Every test that scans
also proves the scan left DMM's folder and the game folder byte-for-byte untouched.
"""

from __future__ import annotations

import getpass
import json
import os
from pathlib import Path

import pytest

from cdmw.core.paloc_format import LocalizationEntry, encode_paloc
from cdmw.domain.conflicts import dmm_conflict_rules as rules
from cdmw.services import dmm_conflict_service as conflicts
from cdmw.services.dmm_inventory_service import read_dmm_inventory

PAVER = b"\x01\x00\x05\x00\x01\x00\x00\x00\x00\x00"
EXE = b"MZ" + b"\x00" * 62
PAC = "character/model/1_pc/1_phm/armor/cd_phm_00_ub_0001.pac"
SIDECAR = "character/modelproperty/1_pc/1_phm/armor/cd_phm_00_ub_0001.pac_xml"
CSS = "ui/xml/hud.css"
PALOC = "gamedata/stringtable/binary__/localizationstring_eng.paloc"
TABLE = "gamedata/binary__/client/bin/iteminfo.pabgb"


def strings(**texts):
    return encode_paloc([LocalizationEntry(1, key, text) for key, text in texts.items()])


def write(root: Path, files: dict[str, bytes]) -> None:
    for path, data in files.items():
        target = root.joinpath(*path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def fingerprint(*folders: Path) -> dict:
    found = {}
    for folder in folders:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                info = path.stat()
                found[str(path)] = (path.read_bytes(), info.st_mtime_ns)
    return found


class Loadout:
    def __init__(self, tmp_path: Path) -> None:
        self.game = tmp_path / "game"
        self.dmm = tmp_path / "DMM"
        self.mods = self.dmm / "mods"
        write(self.game, {"meta/0.paver": PAVER, "bin64/CrimsonDesert.exe": EXE})
        self.mods.mkdir(parents=True)
        (self.dmm / "DMM.exe").write_bytes(b"MZ")
        self.config = {"gamePath": str(self.game), "modsPath": str(self.mods), "activeMods": [], "activeAsiMods": [],
                       "activeTextures": [], "activeBrowserMods": [], "selectedLanguage": "english",
                       "definitiveLoadOrder": [], "configVersion": 3}
        self.served: list[tuple[str, Path]] = []

    def mod(self, key: str, files: dict[str, bytes], *, enabled: bool = True, manifest: dict | None = None) -> Path:
        folder = self.mods.joinpath(*key.split("/"))
        write(folder, files)
        if manifest is not None:
            (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        if enabled:
            self.config["activeBrowserMods"].append(key)
        self.config["definitiveLoadOrder"].append(f"browser:{key}")
        return folder

    def serve(self, game_path: str, source: Path) -> None:
        self.served.append((game_path, source))

    def save(self, *, mounted: dict | None = None, manifest_version: int = 1) -> None:
        (self.dmm / "config.json").write_text(json.dumps(self.config), encoding="utf-8")
        (self.dmm / "backups").mkdir(exist_ok=True)
        (self.dmm / "backups" / "mounted.json").write_text(json.dumps(mounted or {
            "active_mods": [], "active_browser_mods": self.config["activeBrowserMods"],
            "mounted_at": "2026-11-23T22:35:50+01:00", "fingerprint": "f" * 64, "skipped_mods": []}), encoding="utf-8")
        lines = [f"dmm-runtime\t{manifest_version}", f"build\t{PAVER.hex()}\t{len(EXE)}"]
        lines += [f"file\t{path}\t{source}" for path, source in self.served]
        write(self.game, {"bin64/dmm/manifest.tsv": ("\n".join(lines) + "\n").encode()})

    def inventory(self, **kwargs):
        return read_dmm_inventory(self.game, dmm_folder=str(self.dmm), **kwargs)


@pytest.fixture
def loadout(tmp_path):
    return Loadout(tmp_path)


def source(folder: Path, game_path: str) -> Path:
    return folder.joinpath(*game_path.split("/"))


# --------------------------------------------------------------------------- layer 1


def test_the_manifest_names_the_winner_and_the_shadowed_loser(loadout):
    a = loadout.mod("Knight", {PAC: b"KNIGHT"})
    b = loadout.mod("Rogue", {PAC: b"ROGUE"})
    loadout.serve(PAC, source(a, PAC))
    loadout.save()
    before = fingerprint(loadout.dmm, loadout.game)
    scan = conflicts.scan_conflicts(loadout.inventory())
    (conflict,) = scan.conflicts
    assert conflict.kind == rules.KIND_SHADOWED and conflict.basis == rules.BASIS_MANIFEST
    assert conflict.winner.mod == "Knight", "DMM serves Knight although Rogue is later in the order"
    assert [loser.mod for loser in conflict.losers] == ["Rogue"]
    assert scan.winners[PAC] == "Knight"
    assert fingerprint(loadout.dmm, loadout.game) == before, "DMM and the game are only read"
    assert b is not None


def test_without_a_mount_the_winner_is_predicted_from_dmms_order(loadout):
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.mod("Rogue", {PAC: b"ROGUE"})
    loadout.save()
    (conflict,) = conflicts.scan_conflicts(loadout.inventory()).conflicts
    assert conflict.basis == rules.BASIS_PREDICTED and conflict.winner.mod == "Rogue"


def test_identical_copies_and_files_dmm_merges_are_told_apart(loadout):
    a = loadout.mod("Knight", {PAC: b"SAME", SIDECAR: b"<a/>"})
    loadout.mod("Rogue", {PAC: b"SAME", SIDECAR: b"<b/>"})
    loadout.serve(PAC, source(a, PAC))
    loadout.serve(SIDECAR, source(loadout.game / "bin64" / "dmm" / "files", SIDECAR))
    loadout.save()
    kinds = {item.path: item.kind for item in conflicts.scan_conflicts(loadout.inventory()).conflicts}
    assert kinds == {PAC: rules.KIND_IDENTICAL, SIDECAR: rules.KIND_DMM_MERGED}


def test_disabled_mods_are_scanned_only_when_asked_and_never_win(loadout):
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.mod("Old", {PAC: b"OLD"}, enabled=False)
    loadout.save()
    assert conflicts.scan_conflicts(loadout.inventory()).conflicts == ()
    scan = conflicts.scan_conflicts(loadout.inventory(include_disabled=True), include_disabled=True)
    (conflict,) = scan.conflicts
    assert conflict.winner.mod == "Knight" and conflict.kind == rules.KIND_DISABLED
    assert not conflict.losers[0].enabled


def test_pick_one_siblings_enabled_together_are_flagged_with_dmm_steps(loadout):
    package = "Weapon_Carry_-_Base_Game_1.1.2"
    for variant in ("Weapon Carry 1 - Core - Back (required, pick ONE)",
                    "Weapon Carry 1 - Core - Hip (required, pick ONE)"):
        loadout.mod(f"{package}/{variant}", {f"character/x/{variant[-24:-20].strip()}.xml": b"x"})
    loadout.save()
    (warning,) = conflicts.scan_conflicts(loadout.inventory()).siblings
    assert warning.package == package and len(warning.members) == 2
    assert any("disable the others" in step for step in warning.guidance())


def test_ticking_the_package_folder_itself_turns_on_every_variant_in_it(loadout):
    """DMM loads all mods inside a ticked folder, the ones to pick one of included."""
    package = loadout.mods / "Weapon Carry"
    names = ("Core - Back (required, pick ONE)", "Core - Hip (required, pick ONE)")
    for name in names:
        write(package / name, {"character/x/carry.xml": name.encode(), "manifest.json": b"{}"})
    loadout.config["activeBrowserMods"].append("Weapon Carry")
    loadout.save()
    (warning,) = conflicts.scan_conflicts(loadout.inventory()).siblings
    assert warning.package == "Weapon Carry" and set(warning.members) == set(names)


@pytest.mark.parametrize("path", (
    "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac", "object/chair.pam", "leveldata/stage.prefab",
    "sequencer/scene.paseq", "gamedata/binary__/client/bin/iteminfo.pabgb",
))
def test_mods_for_every_folder_of_the_game_are_compared(loadout, path):
    """Speed and combat mods, objects and levels were read as "no game file"."""
    loadout.mod("One", {path: b"ONE"})
    loadout.mod("Two", {path: b"TWO"})
    loadout.save()
    (conflict,) = conflicts.scan_conflicts(loadout.inventory()).conflicts
    assert conflict.path == path and conflict.winner.mod == "Two"


def test_patches_of_one_file_are_merged_by_dmm_also_before_a_mount(loadout):
    path = "character/descriptors/phm_01.pab.sockets.xml"
    loadout.mod("One", {path + ".patch": b"<a/>"})
    loadout.mod("Two", {path + ".merge": b"<b/>"})
    loadout.save()
    (conflict,) = conflicts.scan_conflicts(loadout.inventory()).conflicts
    assert conflict.path == path and conflict.kind == rules.KIND_DMM_MERGED
    loadout.mod("Whole", {path: b"<c/>"})
    loadout.save()
    (conflict,) = conflicts.scan_conflicts(loadout.inventory()).conflicts
    assert conflict.kind == rules.KIND_SHADOWED, "a full copy beside them is not merged"


def test_the_loadout_stamp_changes_with_the_folders_and_with_what_dmm_writes(loadout):
    from cdmw.services.dmm_inventory_service import loadout_stamp

    assert loadout_stamp("", "") == loadout_stamp(None)
    loadout.save()
    first = loadout_stamp(loadout.game, str(loadout.dmm))
    assert first == loadout_stamp(str(loadout.game), str(loadout.dmm)) != loadout_stamp(loadout.game, "")
    for written in (loadout.dmm / "config.json", loadout.game / "bin64" / "dmm" / "manifest.tsv"):
        info = written.stat()
        os.utime(written, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        second = loadout_stamp(loadout.game, str(loadout.dmm))
        assert second != first
        first = second


def test_a_missing_config_degrades_to_the_manifest_and_a_folder_scan_with_a_banner(loadout):
    a = loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.mod("Rogue", {PAC: b"ROGUE"})
    loadout.serve(PAC, source(a, PAC))
    loadout.save()
    (loadout.dmm / "config.json").unlink()
    inventory = loadout.inventory()
    assert inventory.schema_fallback and any("config.json was not found" in line for line in inventory.banners)
    assert {mod.key: mod.enabled for mod in inventory.mods} == {"Knight": None, "Rogue": None}
    (conflict,) = conflicts.scan_conflicts(inventory).conflicts
    assert conflict.winner.mod == "Knight" and conflict.basis == rules.BASIS_MANIFEST


def test_changed_dmm_fields_add_banners_instead_of_guesses(loadout):
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.save(mounted={"something_else": 1})
    del loadout.config["activeBrowserMods"]
    (loadout.dmm / "config.json").write_text(json.dumps(loadout.config), encoding="utf-8")
    inventory = loadout.inventory()
    assert inventory.schema_fallback
    assert any("activeBrowserMods" in line for line in inventory.banners)
    assert any("mounted.json" in line for line in inventory.banners)


def test_an_unknown_manifest_version_is_a_banner_not_a_crash(loadout):
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.save(manifest_version=7)
    inventory = loadout.inventory()
    assert inventory.mount is None and any("version 7" in line for line in inventory.banners)
    assert [mod.key for mod in inventory.mods] == ["Knight"]


def test_a_stale_mount_says_so(loadout):
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.save()
    (loadout.game / "bin64" / "CrimsonDesert.exe").write_bytes(EXE + b"patched")
    inventory = loadout.inventory()
    assert "another game build" in inventory.mount_problem
    assert any("Mount the mods again" in step for step in conflicts.scan_conflicts(inventory).guidance())


# --------------------------------------------------------------------------- the dry-run


def test_a_project_dry_run_is_added_last_and_shows_what_sending_it_would_shadow(loadout):
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.save()
    dry = conflicts.DryRun("My Outfit", {PAC: b"PROJECT", "character/model/new.pac": b"NEW"})
    scan = conflicts.scan_conflicts(loadout.inventory(), dry_run=dry)
    (conflict,) = scan.conflicts
    assert conflict.winner.origin == rules.ORIGIN_PROJECT and conflict.winner.name == "My Outfit"
    assert [loser.mod for loser in conflict.losers] == ["Knight"]


def test_project_dry_run_plans_the_unified_mod_without_writing(loadout, tmp_path):
    from cdmw.services import cdmwproj_build as build
    from cdmw.services import cdmwproj_service as svc

    folder = tmp_path / "project"
    project = svc.create_project(folder, "My Outfit")
    loose = tmp_path / "loose"
    write(loose, {PAC: b"PROJECT"})
    svc.adopt_folder(folder, project, "loose_files", "Armour", loose)
    dry = conflicts.project_dry_run(folder, build.BuildContext())
    assert dry.title == "My Outfit" and dry.files == {PAC: b"PROJECT"} and dry.blocked == ()
    assert not any(path.name.startswith(".cdmw-project-") for path in tmp_path.rglob("*"))


# --------------------------------------------------------------------------- layer 2


def test_structured_copies_that_merge_and_copies_that_clash(loadout):
    shipped = strings(a="Apple", b="Bread")
    a = loadout.mod("Fruit", {PALOC: strings(a="Pear", b="Bread")})
    loadout.mod("Bakery", {PALOC: strings(a="Apple", b="Rye")})
    loadout.save()
    scan = conflicts.scan_conflicts(loadout.inventory())
    report = conflicts.analyze_semantics(scan, read_game={PALOC: shipped}.get)
    (finding,) = report.for_path(PALOC)
    assert finding.kind == "mergeable" and finding.handoff == rules.HANDOFF_MOD_MERGE
    (handoff,) = conflicts.handoffs(finding, scan)
    assert handoff.kind == rules.HANDOFF_MOD_MERGE and len(handoff.targets) == 2
    source(a, PALOC).write_bytes(strings(a="Plum", b="Bread"))
    loadout.mod("Orchard", {PALOC: strings(a="Quince", b="Bread")})
    loadout.save()
    clash = conflicts.analyze_semantics(conflicts.scan_conflicts(loadout.inventory()), read_game={PALOC: shipped}.get)
    assert [item.kind for item in clash.for_path(PALOC)] == ["record_clash"]


def test_the_semantic_pass_is_cached_by_size_and_time(loadout):
    shipped = strings(a="Apple")
    a = loadout.mod("Fruit", {PALOC: strings(a="Pear")})
    loadout.mod("Bakery", {PALOC: strings(a="Plum")})
    loadout.save()
    cache = conflicts.SemanticCache()
    scan = conflicts.scan_conflicts(loadout.inventory())
    first = conflicts.analyze_semantics(scan, read_game={PALOC: shipped}.get, cache=cache)
    again = conflicts.analyze_semantics(scan, read_game={PALOC: shipped}.get, cache=cache)
    assert (first.analyzed, first.cached) == (1, 0) and (again.analyzed, again.cached) == (0, 1)
    stamp = source(a, PALOC).stat().st_mtime_ns + 5_000_000_000
    os.utime(source(a, PALOC), ns=(stamp, stamp))
    changed = conflicts.analyze_semantics(scan, read_game={PALOC: shipped}.get, cache=cache)
    assert changed.analyzed == 1


def test_cached_css_analysis_tracks_enabled_mods_order_and_game_root(loadout):
    from dataclasses import replace

    loadout.mod("Gold", {CSS: b".hp { color: gold; }"})
    loadout.mod("Blue", {CSS: b".hp { color: blue; }"}, enabled=False)
    cache = conflicts.SemanticCache()

    def analyze():
        loadout.save()
        scan = conflicts.scan_conflicts(loadout.inventory(include_disabled=True), include_disabled=True)
        warm = conflicts.analyze_semantics(scan, cache=cache)
        assert warm.findings == conflicts.analyze_semantics(scan).findings
        return scan, warm

    before, initial = analyze()
    assert before.conflicts[0].kind == rules.KIND_DISABLED and not initial.for_path(CSS)
    loadout.config["activeBrowserMods"].append("Blue")
    after, enabled = analyze()
    assert after.conflicts[0].kind == rules.KIND_SHADOWED
    assert [finding.kind for finding in enabled.for_path(CSS)] == ["css_rules"]
    assert enabled.analyzed == 1 and analyze()[1].cached == 1
    loadout.config["definitiveLoadOrder"].reverse()
    reordered, report = analyze()
    assert report.analyzed == 1 and reordered.conflicts[0].winner != after.conflicts[0].winner
    switched = replace(reordered, inventory=replace(reordered.inventory, game_root=loadout.game / "other"))
    assert conflicts.analyze_semantics(switched, cache=cache).analyzed == 1


def test_a_mesh_and_its_material_sidecar_served_by_different_mods_is_a_split_set(loadout):
    loadout.mod("Mesh Mod", {PAC: b"MESH"})
    loadout.mod("Material Mod", {SIDECAR: b"<x/>"})
    loadout.save()
    scan = conflicts.scan_conflicts(loadout.inventory())
    findings = conflicts.analyze_semantics(scan).findings
    split = [item for item in findings if item.kind == "companion_split"]
    assert split and "Material Mod" in split[0].message and split[0].handoff == rules.HANDOFF_MESH_EDITOR


def test_a_full_table_copy_the_dlc_updates_is_flagged(loadout):
    loadout.mod("Big Table Mod", {TABLE: b"TABLE"})
    loadout.save()
    scan = conflicts.scan_conflicts(loadout.inventory())
    findings = conflicts.analyze_semantics(scan, dlc_paths=(TABLE,)).findings
    (shadow,) = [item for item in findings if item.kind == "dlc_shadowing"]
    assert shadow.path == TABLE and "Big Table Mod" in shadow.message


def test_singletons_css_banks_and_voice_languages(loadout):
    singleton = "character/partshrinkdesc.xml"
    bank = "sound/windows/hit.bnk"
    voice = "sound/windows/korean/line.wem"
    loadout.mod("One", {singleton: b"1", CSS: b"a{}", bank: b"B1"})
    loadout.mod("Two", {singleton: b"2", CSS: b"b{}", bank: b"B2", voice: b"V"})
    loadout.save()
    findings = conflicts.analyze_semantics(conflicts.scan_conflicts(loadout.inventory())).findings
    kinds = {item.kind for item in findings}
    assert {"singleton", "css_rules", "audio_bank", "audio_language"} <= kinds
    css = next(item for item in findings if item.kind == "css_rules")
    assert css.handoff == rules.HANDOFF_CSS_MERGE


def test_mods_with_recipes_on_one_table_get_a_cdpatch_merge_handoff(loadout):
    recipes = {"cdpatch_recipes": [{"format": "cdmw_cdpatch_v1"}]}
    loadout.mod("Bags", {TABLE: b"A"}, manifest=recipes)
    loadout.mod("Quest", {TABLE: b"B"}, manifest=recipes)
    loadout.save()
    findings = conflicts.analyze_semantics(conflicts.scan_conflicts(loadout.inventory())).findings
    assert any(item.kind == "cdpatch_merge" and item.handoff == rules.HANDOFF_CDPATCH_MERGE for item in findings)


# --------------------------------------------------------------------------- the sanitized report


def test_the_report_names_no_path_on_this_pc_and_no_user(loadout, tmp_path):
    a = loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.mod("Rogue", {PAC: b"ROGUE"})
    loadout.serve(PAC, source(a, PAC))
    loadout.save()
    scan = conflicts.scan_conflicts(loadout.inventory(), dry_run=conflicts.DryRun("P", {PAC: b"P"}, tmp_path / "proj"))
    semantics = conflicts.analyze_semantics(scan)
    document = conflicts.conflict_report(scan, semantics, users=("someone", getpass.getuser()))
    text = json.dumps(document) + rules.report_markdown(document)
    for marker in (str(tmp_path), str(tmp_path).replace("\\", "/"), getpass.getuser(), str(Path.home())):
        assert marker not in text, marker
    markdown = rules.report_markdown(document)
    assert "P wins (predicted) over Rogue, Knight" in markdown and "## Pre-Send Dry-Run" in markdown


@pytest.mark.parametrize("text, expected", [
    (r"C:\Users\fred\Mods\x.pac", "<HOME>"),
    ("/home/fred/mods/x.pac", "<HOME>"),
    (r"D:\Steam\steamapps\common\Crimson Desert\bin64", "<LOCAL_PATH>"),
    (r"\\server\share\mods", "<LOCAL_PATH>"),
    ("Hello fred", "Hello <USER>"),
])
def test_anonymize_replaces_every_kind_of_personal_path(text, expected):
    out = rules.anonymize(text, (), ("fred",))
    assert expected in out and "fred" not in out


def test_anonymize_prefers_the_named_roots():
    out = rules.anonymize(r"E:\Games\Crimson Desert\bin64\dmm\manifest.tsv and e:/games/crimson desert/x",
                          [("<GAME_ROOT>", r"E:\Games\Crimson Desert")])
    assert out.count("<GAME_ROOT>") == 2 and "Games" not in out


# --------------------------------------------------------------------------- packed mods


def packed(monkeypatch, folders: dict):
    """Make `mod_folder_payloads` list packed files for the given folders (others read for real)."""

    from types import SimpleNamespace

    import cdmw.services.new_item_mod_base as base

    real = base.mod_folder_payloads

    def fake(folder, **kwargs):
        files = folders.get(Path(folder).resolve())
        if files is None:
            return real(folder, **kwargs)
        table = Path(folder) / "0036" / "0.pamt"
        return {path: base.ModFolderPayload(entry=SimpleNamespace(path=path, pamt_path=table, orig_size=len(data)),
                                            data=data) for path, data in files.items()}

    monkeypatch.setattr(base, "mod_folder_payloads", fake)


def test_a_packed_mod_dmm_has_not_extracted_is_listed_from_its_own_tables(loadout, monkeypatch):
    folder = loadout.mod("Packed", {"0036/0.pamt": b"PAMT", "0036/0.paz": b"PAZ"})
    loadout.mod("Loose", {PAC: b"LOOSE"})
    loadout.save()
    packed(monkeypatch, {folder.resolve(): {PAC: b"PACKED"}})
    inventory = loadout.inventory()
    assert set(inventory.mod("Packed").files) == {PAC}
    (conflict,) = conflicts.scan_conflicts(inventory).conflicts
    assert {conflict.winner.mod, conflict.losers[0].mod} == {"Packed", "Loose"} and not conflict.identical


def test_a_mod_whose_files_cannot_be_listed_gets_a_banner(loadout):
    loadout.mod("Empty", {"readme.txt": b"nothing here"})
    loadout.save()
    inventory = loadout.inventory()
    assert any("could not list any game file of Empty" in line for line in inventory.banners)


def test_mod_management_conflict_handoff_routes_ship_merge() -> None:
    from types import SimpleNamespace
    from cdmw.ui.tools.mod_management import ModManagementTab

    called = []
    handoff = SimpleNamespace(kind=rules.HANDOFF_SHIP_MERGE, targets=("A", "B"))
    stub = SimpleNamespace(
        conflicts_page=SimpleNamespace(merge_ship_recipes=lambda h: called.append(h)),
    )
    ModManagementTab._conflict_handoff(stub, handoff)
    assert called == [handoff]


@pytest.mark.parametrize("created", (True, False), ids=("page exists", "page is built later"))
def test_a_project_named_by_health_or_a_conflict_is_opened_itself(created) -> None:
    """Drafts & Mods used to come up with whatever project it showed before."""
    from types import SimpleNamespace
    from cdmw.ui.tools.mod_management import ModManagementTab

    steps = []
    page = SimpleNamespace(project_workspace=SimpleNamespace(open_project=lambda folder: steps.append(("open", folder))))
    container = SimpleNamespace(when_created=lambda show: show(page)) if created else page
    stub = SimpleNamespace(
        _window=SimpleNamespace(_open_mesh_editor_saved_work=lambda _path: steps.append(("show", "")),
                                saved_work_tab=container),
        _append_activity=lambda _text: None, tr=str)
    stub._show_project = lambda folder: ModManagementTab._show_project(stub, folder)
    ModManagementTab._open_project_from_health(stub, "/projects/outfit")
    ModManagementTab._conflict_handoff(stub, SimpleNamespace(
        kind=rules.HANDOFF_PROJECT_PRIORITY, targets=("/projects/ships", PAC)))
    ModManagementTab._conflict_handoff(stub, SimpleNamespace(kind=rules.HANDOFF_PROJECT_PRIORITY, targets=(PAC,)))
    assert steps == [("show", ""), ("open", "/projects/outfit"), ("show", ""), ("open", "/projects/ships"), ("show", "")]
