"""UI & HUD Studio rules and services on hand-written files: tweaks, recipes, export, merge."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from cdmw.core.ui_css_patch import parse_css_bytes
from cdmw.domain.ui_hud.atlas import parse_atlas_xml, sprite_index, textureid_names
from cdmw.domain.ui_hud.css_delta import CssEdit
from cdmw.domain.ui_hud.quick_tweaks import (
    FONT_FILE,
    PRESETS,
    SAFE_ZONE_FILE,
    TextTweak,
    TweakState,
    preset_edits,
    safe_zone_edits,
    target_by_id,
    text_edits,
    tweak_edits,
)
from cdmw.domain.ui_hud.recipe import FileReplacement, HudRecipe, RecipeError
from cdmw.services import ui_hud_export as export
from cdmw.services.ui_hud_dmm_merge import DmmMergeError, merge_hud_mods, scan_dmm_hud_mods
from cdmw.services.ui_hud_resources import check_cursor_replacement, check_font_replacement, load_atlases
from tests.ui_hud_fixtures import ATLAS, FakeUiIndex, fake_game_files, make_cursor, make_font


@pytest.fixture
def index():
    return FakeUiIndex(fake_game_files())


def _doc(index, path):
    return parse_css_bytes(index.read(path))


# --------------------------------------------------------------------------- quick tweaks


def test_hide_opacity_scale_and_anchor(index):
    target = target_by_id("minimap")
    edits = tweak_edits(target, TweakState(hidden=True, opacity=0.5, scale=0.8, anchor="left-bot"),
                        _doc(index, target.file))
    assert {(e.property, e.value) for e in edits} == {
        ("display", "none"), ("opacity", "0.5"), ("scale-x", "0.8"), ("scale-y", "0.8"),
        ("transform-origin", "0% 100%")}
    assert all(e.path == (".minimap-hud",) for e in edits)


def test_offsets_move_the_rules_own_pixel_anchors(index):
    minimap = target_by_id("minimap")  # left: 50px, bottom: 35px
    edits = {e.property: e.value for e in tweak_edits(minimap, TweakState(dx=30, dy=10), _doc(index, minimap.file))}
    assert edits == {"left": "80px", "bottom": "25px"}
    slots = target_by_id("quickslots")  # left/top in percent: margins instead
    edits = {e.property: e.value for e in tweak_edits(slots, TweakState(dx=-20, dy=5), _doc(index, slots.file))}
    assert edits == {"margin-left": "-20px", "margin-top": "5px"}


def test_default_state_has_no_edits(index):
    target = target_by_id("boss")
    assert tweak_edits(target, TweakState(), _doc(index, target.file)) == []
    assert TweakState.from_data(TweakState(scale=1.25, dx=4).to_data()) == TweakState(scale=1.25, dx=4)


def test_text_tweak_scales_recolours_and_swaps_family(index):
    edits = text_edits(TextTweak(scale=1.5, colour_from="#f6f0f0", colour_to="#ffffff", family="CreditFont"),
                       _doc(index, FONT_FILE))
    sizes = {e.path[0]: e.value for e in edits if e.property == "font-size"}
    assert sizes == {".font-title-main": "48px", ".font-text-main": "36px", ".font-text-21-yellow": "31.5px"}
    assert {e.path[0] for e in edits if e.property == "color"} == {".font-title-main", ".font-text-main"}
    assert {e.value for e in edits if e.property == "font-family"} == {"CreditFont"}
    with pytest.raises(ValueError):
        text_edits(TextTweak(colour_from="#f6f0f0", colour_to="red; x"), _doc(index, FONT_FILE))


def test_safe_zone_and_every_preset_build_edits(index):
    assert {e.path[0]: e.value for e in safe_zone_edits("21x9")} == {
        ".ui-view-max-size": "2520px", ".ui-view-max-size-21-9": "2520px"}
    assert safe_zone_edits("shipped") == []
    for preset in PRESETS:
        edits = preset_edits(preset, lambda path: _doc(index, path) if index.has(path) else None)
        assert edits, preset.id
        build = export.build_hud_files(HudRecipe(css=tuple(edits)), index)
        assert build.files and not build.missing, preset.id


# --------------------------------------------------------------------------- recipes


def test_recipe_json_round_trip(tmp_path):
    font = tmp_path / "f.ttf"
    font.write_bytes(make_font([(0x20, 0x7E)]))
    recipe = HudRecipe(css=(CssEdit("ui/xml/gamecommon.css", ("!none",), "display", "block"),),
                       replacements=(FileReplacement("ui/fonts/basefont_eng.ttf", str(font), "ab" * 32),),
                       title="T", tweaks={"minimap": {"opacity": 0.5}})
    again = HudRecipe.from_json(recipe.to_json())
    assert again == replace(recipe, base={})
    with pytest.raises(RecipeError):
        HudRecipe.from_json(json.dumps({"format": "something else"}))
    with pytest.raises(RecipeError):
        HudRecipe.from_json(json.dumps({"format": "cdmw.ui_hud_edits", "version": 99}))
    with pytest.raises(RecipeError):
        FileReplacement("ui/xml/gamecommon.css", "x")


def test_recipe_keeps_the_last_edit_per_key():
    first = CssEdit("ui/xml/a.css", (".a",), "opacity", "0.1")
    second = CssEdit("ui/xml/a.css", (".a",), "opacity", "0.9")
    assert HudRecipe().with_css([first, second]).css == (second,)


# --------------------------------------------------------------------------- export, reopen, rebase


def _recipe(index):
    target = target_by_id("minimap")
    return HudRecipe(css=tuple(tweak_edits(target, TweakState(opacity=0.5, dx=10), _doc(index, target.file))
                               + safe_zone_edits("16x9")))


def test_export_writes_a_dmm_loose_mod_and_reopens(index, tmp_path):
    from cdmw.services.dmm_mount_overlaps import infer_game_path

    recipe = _recipe(index)
    build = export.build_hud_files(recipe, index)
    result = export.export_hud_mod(recipe, build, parent=tmp_path, title="My HUD", zip_copy=True)
    folder = tmp_path / "My HUD"
    assert result.folder == folder and not result.replaced
    written = {"/".join(p.relative_to(folder).parts): p for p in folder.rglob("*.css")}
    assert set(written) == set(build.files)
    for rel, path in written.items():
        # DMM serves the file at the game path the folder layout names.
        assert infer_game_path(tuple(rel.split("/"))) == rel
        assert path.read_bytes() == build.files[rel]
        assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"] == export.GENERATOR and manifest["structure"] == "loose"
    assert set(manifest["ui_hud_edits"]["base"]) == set(build.base)
    assert (folder / "modinfo.json").is_file() and result.zip_path.is_file()
    assert not list(tmp_path.glob(".cdmw-hud-*"))  # the staging folder is gone
    reopened = export.read_hud_mod(folder)
    assert reopened.css == recipe.css and reopened.title == "My HUD"
    again = export.export_hud_mod(recipe, build, parent=tmp_path, title="My HUD")
    assert again.replaced


def test_studio_archives_preserve_dotted_titles_and_refuse_foreign_zips(index, tmp_path):
    import zipfile

    recipe = _recipe(index)
    build = export.build_hud_files(recipe, index)
    def publish(title):
        return export.export_hud_mod(recipe, build, parent=tmp_path, title=title, zip_copy=True)

    first = publish("Mod 1.0")
    original = first.zip_path.read_bytes()
    second = publish("Mod 1.1")
    assert first.zip_path.name == "Mod 1.0.zip" and second.zip_path.name == "Mod 1.1.zip"
    assert first.zip_path.read_bytes() == original
    with zipfile.ZipFile(first.zip_path) as archive:
        assert "Mod 1.0/manifest.json" in archive.namelist()
    assert publish("Mod 1.0").replaced
    with zipfile.ZipFile(first.zip_path, "a") as archive:
        archive.writestr("Notes/only-copy.txt", b"private")
    before = first.zip_path.read_bytes()
    with pytest.raises(FileExistsError):
        publish("Mod 1.0")
    assert first.zip_path.read_bytes() == before
    foreign = tmp_path / "Other.zip"
    foreign.write_bytes(b"unrelated")
    with pytest.raises(FileExistsError):
        publish("Other")
    assert not (tmp_path / "Other").exists() and foreign.read_bytes() == b"unrelated"


def test_standalone_zip_stages_on_destination_volume(tmp_path, monkeypatch):
    import zipfile
    from cdmw.services import studio_mod_output

    folder = tmp_path / "source" / "Example"
    folder.mkdir(parents=True)
    (folder / "test.bin").write_bytes(b"mod")
    target = tmp_path / "elsewhere" / "Example.zip"
    publish = studio_mod_output.atomic_publish_paths

    def check_volume(pairs, **kwargs):
        assert pairs[0][0].parent.parent == target.parent
        publish(pairs, **kwargs)

    monkeypatch.setattr(studio_mod_output, "atomic_publish_paths", check_volume)
    assert export.zip_hud_mod(folder, target=target) == target
    with zipfile.ZipFile(target) as archive:
        assert archive.read("Example/test.bin") == b"mod"
    with pytest.raises(ValueError):
        export.zip_hud_mod(folder, target=folder / "itself.zip")


def test_export_never_replaces_a_folder_it_did_not_write(index, tmp_path):
    (tmp_path / "Theirs").mkdir()
    (tmp_path / "Theirs" / "keep.txt").write_text("x")
    recipe = _recipe(index)
    with pytest.raises(export.HudExportError):
        export.export_hud_mod(recipe, export.build_hud_files(recipe, index), parent=tmp_path, title="Theirs")
    assert (tmp_path / "Theirs" / "keep.txt").read_text() == "x"


def test_rebase_reports_patched_files_and_renamed_selectors(index, tmp_path):
    recipe = _recipe(index)
    build = export.build_hud_files(recipe, index)
    export.export_hud_mod(recipe, build, parent=tmp_path, title="Rebase me")
    stored = export.read_hud_mod(tmp_path / "Rebase me")
    patched = dict(index.files)
    minimap_file = target_by_id("minimap").file
    patched[minimap_file] = patched[minimap_file].replace(b".minimap-hud", b".minimap-hud-v3")
    report = export.rebase_hud_mod(stored, FakeUiIndex(patched))
    assert report.patched_files == [minimap_file]
    assert any(".minimap-hud" in line for line in report.problems)
    assert any("changed since" in line for line in report.lines())


def test_unchanged_recipe_is_refused(index):
    with pytest.raises(export.HudExportError):
        export.build_hud_files(HudRecipe(), index)
    same = CssEdit(SAFE_ZONE_FILE, (".ui-view-max-size",), "max-width", "3000px")
    with pytest.raises(export.HudExportError):
        export.build_hud_files(HudRecipe(css=(same,)), index)


def test_replacements_are_checked_and_pinned(index, tmp_path):
    font = tmp_path / "mine.ttf"
    font.write_bytes(make_font([(0x20, 0x7E), (0xA0, 0xFF)], "Mine"))
    import hashlib

    item = FileReplacement("ui/fonts/basefont_eng.ttf", str(font), hashlib.sha256(font.read_bytes()).hexdigest())
    build = export.build_hud_files(HudRecipe(replacements=(item,)), index)
    assert build.files["ui/fonts/basefont_eng.ttf"] == font.read_bytes()
    font.write_bytes(make_font([(0x20, 0x7E)], "Changed"))
    with pytest.raises(export.HudExportError, match="changed since"):
        export.build_hud_files(HudRecipe(replacements=(item,)), index)
    bogus = tmp_path / "bogus.ttf"
    bogus.write_bytes(b"not a font")
    with pytest.raises(export.HudExportError, match="not a valid font"):
        export.build_hud_files(HudRecipe(replacements=(FileReplacement("ui/fonts/basefont_eng.ttf", str(bogus)),)),
                               index)


def test_draft_round_trip(tmp_path):
    path = tmp_path / "draft.json"
    recipe = HudRecipe(css=(CssEdit("ui/xml/a.css", (".a",), "opacity", "0.5"),))
    export.save_draft(recipe, path)
    assert export.load_draft(path) == recipe
    export.save_draft(HudRecipe(), path)
    assert not path.exists() and export.load_draft(path) is None
    path.write_text("{not json")
    assert export.load_draft(path) is None


def test_foreign_loose_mod_reads_back_as_edits(index, tmp_path):
    mod = tmp_path / "Other"
    target = mod / "ui" / "xml" / "gamecommon.css"
    target.parent.mkdir(parents=True)
    target.write_bytes(index.read(SAFE_ZONE_FILE).replace(b"3000px", b"1920px"))
    recipe = export.recipe_from_loose_mod(mod, index)
    assert [(e.path, e.property, e.value) for e in recipe.css] == [((".ui-view-max-size",), "max-width", "1920px")]


# --------------------------------------------------------------------------- fonts, cursors, atlases


def test_font_coverage_warns_about_dropped_scripts(index):
    shipped = index.read("ui/fonts/basefont_kor.ttf")
    latin = check_font_replacement(shipped, make_font([(0x20, 0x7E)]))
    assert latin.ok and any("Hangul Syllables (Korean)" in warning for warning in latin.warnings)
    full = check_font_replacement(shipped, make_font([(0x20, 0x7E), (0xAC00, 0xAC00 + 400)]))
    assert full.ok and not full.warnings
    assert not check_font_replacement(shipped, b"junk").ok


def test_cursor_check(index):
    shipped = index.read("ui/cursor/cd_common_mouse_cursor_normal.ani")
    warnings, error = check_cursor_replacement(shipped, make_cursor(48, 48))
    assert not error and warnings
    assert check_cursor_replacement(shipped, b"RIFF")[1]


def test_atlas_parse_handles_attribute_case_and_reports_problems(index):
    document = parse_atlas_xml("ui/xml/texture/cd_test_00.xml", ATLAS)
    assert [sprite.name for sprite in document.sprites] == ["cd_icon_a", "cd_icon_b"]
    assert document.sprites[1].rect == (73, 1, 10, 12)
    assert document.sprites[0].dds_path == "ui/texture/cd_test_00.dds"
    assert len(document.problems) == 1 and document.animations == ["gaugeAnimation"]
    assert sprite_index([document])["cd_icon_b"].name == "cd_icon_b"
    assert textureid_names(".a { background-image: textureid(cd_icon_a); mask-image: textureid( x ); }") == (
        "cd_icon_a", "x")
    assert load_atlases(index).sprite_count == 2


# --------------------------------------------------------------------------- DMM merger


def _loose_mod(mods: Path, name: str, files: dict[str, bytes]) -> None:
    for game_path, data in files.items():
        target = mods.joinpath(name, *game_path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def test_scan_and_merge_installed_mods(index, tmp_path):
    mods = tmp_path / "mods"
    vanilla = index.read(SAFE_ZONE_FILE)
    _loose_mod(mods, "Wide HUD", {SAFE_ZONE_FILE: vanilla.replace(b"max-width: 3000px", b"max-width: 2520px")})
    _loose_mod(mods, "Pack/Narrow", {SAFE_ZONE_FILE: vanilla.replace(b"max-height: 1080px", b"max-height: 900px")})
    _loose_mod(mods, "Clash", {SAFE_ZONE_FILE: vanilla.replace(b"max-width: 3000px", b"max-width: 1920px")})
    _loose_mod(mods, "Textures only", {"ui/texture/x.dds": b"DDS "})
    (mods / "_asi").mkdir()
    before = {p: p.read_bytes() for p in mods.rglob("*") if p.is_file()}
    found = scan_dmm_hud_mods(mods)
    assert [mod.name for mod in found] == ["Clash", "Pack/Narrow", "Wide HUD"]
    by_name = {mod.name: mod for mod in found}
    clean = merge_hud_mods(index, [by_name["Wide HUD"], by_name["Pack/Narrow"]])
    assert not clean.conflicts and clean.recipe is not None
    merged = parse_css_bytes(clean.result.files[SAFE_ZONE_FILE])
    assert merged.find((".ui-view-max-size",)).get("max-width") == "2520px"
    assert merged.find((".ui-view-max-size-21-9",)).get("max-height") == "900px"
    clash = merge_hud_mods(index, [by_name["Wide HUD"], by_name["Clash"]])
    assert clash.recipe is None and len(clash.conflicts) == 1
    chosen = merge_hud_mods(index, [by_name["Wide HUD"], by_name["Clash"]],
                            resolutions={clash.conflicts[0].key: "Clash"})
    assert chosen.recipe.css[0].value == "1920px"
    with pytest.raises(DmmMergeError):
        merge_hud_mods(index, [by_name["Clash"]])
    assert {p: p.read_bytes() for p in mods.rglob("*") if p.is_file()} == before  # DMM's folder is only read


def test_ui_index_prefers_the_dlc_copy_of_a_path():
    from types import SimpleNamespace

    from cdmw.services.ui_hud_index import index_from_entries

    base = SimpleNamespace(path="ui/xml/gamecommon.css", pamt_path=Path("C:/game/0012/0.pamt"))
    dlc = SimpleNamespace(path="UI/XML/GameCommon.css", pamt_path=Path("C:/game/dlc/dlc_01/0012/0.pamt"))
    other = SimpleNamespace(path="effect/x.dds", pamt_path=Path("C:/game/0012/0.pamt"))
    for order in ((base, dlc), (dlc, base)):
        index = index_from_entries(Path("C:/game"), [*order, other])
        assert index.entries == {"ui/xml/gamecommon.css": dlc}


def test_read_hud_mod_accepts_legacy_and_new_generator(tmp_path):
    mod = tmp_path / "LegacyHud"
    mod.mkdir()
    manifest = {
        "generator": "CDMW UI & HUD Studio",
        "title": "LegacyHud",
        "ui_hud_edits": HudRecipe(css=(CssEdit(SAFE_ZONE_FILE, (".ui-view-max-size",), "max-width", "2520px"),)).to_data(),
    }
    (mod / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert export.is_hud_mod(mod)
    reopened = export.read_hud_mod(mod)
    assert reopened.title == "LegacyHud" and len(reopened.css) == 1
