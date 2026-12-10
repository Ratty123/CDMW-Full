"""The fail-closed `.uibinary` codec and layout edits, on hand-built layouts (no game files)."""

from __future__ import annotations

import copy
import json
import struct

import pytest

from cdmw.core.uibinary_codec import (
    MAX_DEPTH,
    UiBinaryDocument,
    UiBinaryError,
    decode_uibinary,
    encode_uibinary,
    iter_nodes,
    round_trip_identical,
)
from cdmw.domain.ui_hud.layout_edits import (
    LayoutEdit,
    LayoutEditError,
    apply_layout_edits,
    node_at,
    record_edit,
)
from cdmw.domain.ui_hud.recipe import HudRecipe, RecipeError
from cdmw.services.ui_hud_export import HudExportError, build_hud_files, read_hud_mod, export_hud_mod
from cdmw.services.ui_hud_layout import LayoutPatchError, layout_rows, load_layout, patch_layout
from tests.ui_hud_fixtures import LAYOUT_FILE, FakeUiIndex, fake_game_files, layout_tree, make_layout, ui_node

LABEL = ("root", 0, 0)
OVERRIDE = ("root", 0, 1)


def _encode(tree, dialect="N") -> bytes:
    return encode_uibinary(UiBinaryDocument(tree, dialect))


# ----------------------------------------------------------------------- codec


@pytest.mark.parametrize("dialect", ["N", "O", "N3840", "O3840"])
def test_layouts_round_trip_and_keep_their_override_dialect(dialect):
    data = make_layout(dialect)
    document = decode_uibinary(data)
    assert document.dialect == dialect and round_trip_identical(data)
    assert document.source_path == "UI/GameMain/Play/TestHud.html"
    paths = [path for path, _node in iter_nodes(document)]
    assert paths == [("root",), ("root", 0), LABEL, OVERRIDE, ("component", 0, 0)]
    action = document.root["children"][0]["events"][0]["actions"]
    assert [a["kind"] for a in action] == [1, 5] and action[1]["payload"]["fade_time"] == 2000


def test_every_truncation_and_trailing_bytes_are_refused():
    data = make_layout()
    for size in range(len(data)):
        with pytest.raises(UiBinaryError):
            decode_uibinary(data[:size])
    with pytest.raises(UiBinaryError, match="unread bytes"):
        decode_uibinary(data + b"\0")


def _mutated(**changes):
    tree = layout_tree()
    wrap = tree["root"]["children"][0]
    for key, value in changes.items():
        if key == "action_kind":
            wrap["events"][0]["actions"][0]["kind"] = value
        elif key == "node_kind":
            wrap["kind"] = value
        elif key == "literal_kind":
            wrap["events"][0]["actions"][0]["condition"]["tokens"][1]["value2"]["literal_kind"] = value
        elif key == "operator":
            wrap["events"][0]["actions"][0]["condition"]["tokens"][0]["op"] = value
    return tree


@pytest.mark.parametrize("change", [{"action_kind": 4}, {"node_kind": 7}, {"literal_kind": 9}, {"operator": 99}])
def test_unknown_enum_values_are_refused_both_ways(change):
    tree = _mutated(**change)
    with pytest.raises(UiBinaryError, match="unknown"):
        _encode(tree)
    # Patch the byte directly so the reader sees it too.
    good = make_layout()
    reference = _mutated()
    key, value = next(iter(change.items()))
    if key == "node_kind":
        reference_bytes = _encode(reference)
        marker = b"UIGamePlayControlTest\x00\x00\x00\x00\x04\x00\x06"   # wrap's script, condition, kind
        at = reference_bytes.index(marker) + len(marker) - 3
        bad = reference_bytes[:at] + bytes([value]) + reference_bytes[at + 1:]
        assert reference_bytes == good
        with pytest.raises(UiBinaryError, match="unknown node kind"):
            decode_uibinary(bad)


def test_flags_counts_text_reserved_bytes_and_depth_are_checked():
    data = bytearray(make_layout())
    assert data[0] == 1                          # root presence flag
    with pytest.raises(UiBinaryError, match="neither 0 nor 1"):
        decode_uibinary(b"\x02" + bytes(data[1:]))
    with pytest.raises(UiBinaryError, match="more than the file holds"):
        decode_uibinary(b"\x01" + struct.pack("<I", 0x7FFFFFFF) + bytes(data[5:]))
    tree = layout_tree()
    tree["root"]["children"][0]["id"] = "Hüd"
    raw = bytearray(_encode(tree))
    at = raw.index("Hüd".encode())
    raw[at + 1] = 0xFF                           # break the UTF-8 sequence
    with pytest.raises(UiBinaryError, match="not UTF-8"):
        decode_uibinary(bytes(raw))
    tree = layout_tree()
    tree["reserved"] = 1
    with pytest.raises(UiBinaryError, match="reserved"):
        _encode(tree)
    nested = ui_node(kind=1)
    for _ in range(MAX_DEPTH + 5):
        nested = ui_node(children=[nested])
    deep = {**layout_tree(), "root": nested, "components": []}
    with pytest.raises(UiBinaryError, match="nests"):
        decode_uibinary(_encode(deep))
    with pytest.raises(UiBinaryError):
        decode_uibinary(b"")


# ------------------------------------------------------------------ layout edits


def test_recorded_edits_apply_sort_classes_and_read_back():
    data = make_layout()
    document = load_layout(data)
    label = node_at(document.data, LABEL)
    edits = [
        record_edit(LAYOUT_FILE, LABEL, label, "classes", ["test-label", "font-title-main", "font-title-main"]),
        record_edit(LAYOUT_FILE, LABEL, label, "id", "RenamedLabel"),
        record_edit(LAYOUT_FILE, LABEL, label, "attribute", "2", "tabindex"),
        record_edit(LAYOUT_FILE, LABEL, label, "attribute", "true", "data-new"),
        record_edit(LAYOUT_FILE, LABEL, label, "text", "Hi there", "0"),
    ]
    assert edits[0].value == ("font-title-main", "test-label") and edits[0].before == ("font-text-main", "test-label")
    patched, outcomes = patch_layout(data, edits)
    assert [outcome.status for outcome in outcomes] == ["changed"] * 5
    after = node_at(decode_uibinary(patched).data, LABEL)
    assert after["classes"] == ["font-title-main", "test-label"] and after["id"] == "RenamedLabel"
    assert dict(after["attributes"])["tabindex"] == "2" and dict(after["attributes"])["data-new"] == "true"
    assert after["texts"] == ["Hi there", "$#x.f()$"]
    removed, _ = patch_layout(patched, [LayoutEdit(LAYOUT_FILE, LABEL, "attribute", None, "data-new")])
    assert "data-new" not in dict(node_at(decode_uibinary(removed).data, LABEL)["attributes"])


def test_compiled_and_override_fields_are_refused():
    document = load_layout(make_layout())
    label = node_at(document.data, LABEL)
    override = node_at(document.data, OVERRIDE)
    with pytest.raises(LayoutEditError, match="expression"):
        record_edit(LAYOUT_FILE, LABEL, label, "text", "x", "1")
    with pytest.raises(LayoutEditError, match="expression"):
        record_edit(LAYOUT_FILE, LABEL, label, "attribute", "plain", "script-text")
    with pytest.raises(LayoutEditError, match="expression"):
        record_edit(LAYOUT_FILE, LABEL, label, "text", "$#a.b()$", "0")
    with pytest.raises(LayoutEditError, match="override"):
        record_edit(LAYOUT_FILE, OVERRIDE, override, "classes", ["x"])
    for bad in (("classes", ["two words"]), ("id", "has space"), ("id", "")):
        with pytest.raises(LayoutEditError):
            record_edit(LAYOUT_FILE, LABEL, label, *bad)
    with pytest.raises(LayoutEditError, match="compiled game layout"):
        LayoutEdit("ui/xml/x.css", LABEL, "id", "A")


def test_an_edit_whose_element_moved_is_a_conflict_and_nothing_is_written():
    data = make_layout()
    label = node_at(load_layout(data).data, LABEL)
    edit = record_edit(LAYOUT_FILE, LABEL, label, "id", "Moved")
    other = record_edit(LAYOUT_FILE, ("component", 0, 0), node_at(load_layout(data).data, ("component", 0, 0)),
                        "classes", ["icon", "big"])
    patched_game = layout_tree()
    wrap = patched_game["root"]["children"][0]
    wrap["children"].insert(0, ui_node(id="NewFirst"))   # a game patch put a new element first
    shifted = _encode(patched_game)
    with pytest.raises(LayoutPatchError, match="changed since the edit"):
        patch_layout(shifted, [edit, other])
    tree = copy.deepcopy(patched_game)
    outcomes = apply_layout_edits(tree, [edit, other])
    assert [o.status for o in outcomes] == ["conflict", "unchanged"] and tree == patched_game
    with pytest.raises(LayoutPatchError, match="not in this layout"):
        patch_layout(data, [LayoutEdit(LAYOUT_FILE, ("root", 0, 9), "id", "Nope")])


def test_layout_rows_mark_override_records_read_only():
    rows = layout_rows(load_layout(make_layout()))
    by_path = {row.path: row for row in rows}
    assert by_path[OVERRIDE].editable is False and "override" in by_path[OVERRIDE].note
    assert by_path[LABEL].label == "#TestHudLabel" and by_path[LABEL].depth == 2
    assert by_path[("component", 0, 0)].depth == 0 and by_path[("root",)].depth == 0
    assert by_path[("root", 0)].events == ("OnShowBegin: StyleClass, Sound",)


# -------------------------------------------------------------- recipe and export


def test_recipes_carry_layout_edits_and_keep_the_first_before():
    label = node_at(load_layout(make_layout()).data, LABEL)
    first = record_edit(LAYOUT_FILE, LABEL, label, "id", "One")
    second = LayoutEdit(LAYOUT_FILE, LABEL, "id", "Two")
    recipe = HudRecipe().with_dom([first, second])
    assert len(recipe.dom) == 1 and recipe.dom[0].value == "Two" and recipe.dom[0].before == "TestHudLabel"
    assert recipe.dom[0].anchor == first.anchor
    again = HudRecipe.from_json(recipe.to_json())
    assert again.dom == recipe.dom and LAYOUT_FILE in again.files
    with pytest.raises(RecipeError, match="compiled game layout"):
        HudRecipe.from_data({"format": "cdmw.ui_hud_edits", "version": 1,
                             "dom": [{"file": "ui/x.css", "path": ["root"], "op": "id", "value": "A"}]})
    with pytest.raises(RecipeError):
        HudRecipe.from_data({"format": "cdmw.ui_hud_edits", "version": 1, "dom": [{"file": LAYOUT_FILE}]})


def test_export_writes_the_patched_layout_and_reopen_restores_the_edits(tmp_path):
    index = FakeUiIndex(fake_game_files())
    label = node_at(load_layout(index.read(LAYOUT_FILE)).data, LABEL)
    recipe = HudRecipe(title="Layout test").with_dom([record_edit(LAYOUT_FILE, LABEL, label, "text", "Bye", "0")])
    build = build_hud_files(recipe, index)
    assert set(build.files) == {LAYOUT_FILE}
    assert node_at(decode_uibinary(build.files[LAYOUT_FILE]).data, LABEL)["texts"][0] == "Bye"
    result = export_hud_mod(recipe, build, parent=tmp_path / "mods", title="Layout test")
    written = result.folder / LAYOUT_FILE
    assert written.read_bytes() == build.files[LAYOUT_FILE]
    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["ui_hud_edits"]["dom"][0]["value"] == "Bye"
    assert read_hud_mod(result.folder).dom == recipe.dom
    moved = layout_tree()
    moved["root"]["children"][0]["children"].insert(0, ui_node(id="Patched"))
    index.files[LAYOUT_FILE] = _encode(moved)
    with pytest.raises(HudExportError, match="Layout edit refused"):
        build_hud_files(recipe, index)


def test_inline_style_plus_dom_companion_and_html_sync(tmp_path):
    from cdmw.domain.ui_hud.css_delta import CssEdit
    from cdmw.services.ui_hud_layout import companion_component_path

    game_path = "ui/bin__/settingsview_game.uibinary"
    comp_path = companion_component_path(game_path)
    html_path = "ui/xml/gamemain/play/settingsview.html"
    assert comp_path == "ui/bin__/settingsview_component_game.uibinary"

    tree = layout_tree("N3840")
    tree["inline_style"] = ".wrap { left: 10px; }\r\n"
    tree["source_path"] = "UI/GameMain/Play/SettingsView.html"
    raw_game = _encode(tree, "N3840")
    raw_comp = _encode(copy.deepcopy(tree), "N3840")
    raw_html = b"\xef\xbb\xbf<html>\r\n<style>\r\n.wrap { left: 10px; }\r\n</style>\r\n</html>\r\n"

    files = {**fake_game_files(), game_path: raw_game, comp_path: raw_comp, html_path: raw_html}
    index = FakeUiIndex(files)
    label_node = node_at(load_layout(raw_game).data, LABEL)
    recipe = HudRecipe(
        css=(CssEdit(f"{game_path}#style", (".wrap",), "left", "48px"),),
        dom=(record_edit(game_path, LABEL, label_node, "text", "Updated", "0"),),
    )
    build = build_hud_files(recipe, index, sync_html_style=True)
    assert {game_path, comp_path, html_path} <= set(build.files)
    for out_path in (game_path, comp_path):
        decoded = decode_uibinary(build.files[out_path])
        assert "left: 48px;" in decoded.data["inline_style"]
        assert node_at(decoded.data, LABEL)["texts"][0] == "Updated"
    assert b"left: 48px;" in build.files[html_path]


def test_n3840_node_scripts_round_trip():
    tree = layout_tree("N3840")
    tree["root"]["scripts"] = [{
        "name": "UIGamePlayControlCommonDefault",
        "attributes": [("Key", "Value")],
        "property_condition": [],
    }]
    raw = _encode(tree, "N3840")
    assert decode_uibinary(raw).data["root"]["scripts"] == tree["root"]["scripts"]
    assert encode_uibinary(decode_uibinary(raw)) == raw
