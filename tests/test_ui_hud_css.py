"""PA-CSS documents, deltas and merges on hand-written stylesheets (no game files)."""

from __future__ import annotations

import pytest

from cdmw.core.ui_css_patch import (
    UiCssError,
    apply_css_edits,
    diff_css,
    merge_css,
    parse_css_bytes,
    round_trip_identical,
)
from cdmw.domain.ui_hud.css_delta import CssEdit, merge_edit_sets
from cdmw.domain.ui_hud.css_document import CssParseError, normalize_prelude, parse_css

BOM = "﻿"

PA_SAMPLE = (
    BOM + "/* *** 절대 수정 금지 *** */\r\n"
    ".cpp-show-panel { sequencer-name: 03_ui_seq/panel_test_appear;}\r\n"
    "!none { display: none; } \r\n"
    ".minimap-hud { position: absolute; bottom: 35px; left: 50px; width: 200px; translate-x: -50%; }\r\n"
    "#QuestHudWrap{ position: absolute; left: 44px; bottom: 370px }\r\n"
    ".icon { background-image: textureid(cd_common_check_circleline); mask-image: textureid(a_b); }\r\n"
    "@material-param preset-x\r\n{\r\n\t_originalMaskRatio: float, 0.000000;\r\n"
    "\t_inkSpreadUVPos: float2, 0.000000,0.000000;\r\n}\r\n"
    "@keyframes click-effect\r\n{\r\n\t0% {opacity: 0;}\r\n\t80% {opacity: 1;}\r\n"
    "\t95%     { opacity: 0; transform: scale(4.4);;  border-top-width: 1px; }\r\n"
    "    0% { scale-x:0.8 ;scale-y:0.8; }\r\n}\r\n"
    ".a , .b > .c { opacity-weight: 0.5; rotate-z: 45deg; } /* trailing */\r\n"
)


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


def test_pa_dialect_round_trips_byte_for_byte():
    data = _bytes(PA_SAMPLE)
    assert round_trip_identical(data)
    document = parse_css_bytes(data)
    keys = [path for path, _occ, _block in document.walk()]
    assert ("!none",) in keys
    assert ("@material-param preset-x",) in keys
    assert ("@keyframes click-effect", "0%") in keys and ("@keyframes click-effect", "95%") in keys
    assert (".a,.b>.c",) in keys
    material = document.find(("@material-param preset-x",))
    assert material.get("_inkSpreadUVPos") == "float2, 0.000000,0.000000"
    assert document.find((".icon",)).get("mask-image") == "textureid(a_b)"
    # The duplicate 0% stop is two blocks; occurrence 1 is the later one.
    assert document.find(("@keyframes click-effect", "0%"), (-1, 1)).get("scale-x") == "0.8"


@pytest.mark.parametrize("text", [
    ".a { color: red; ",            # never closed
    ".a { color: red; } }",          # stray close
    ".a { /* open comment }",        # unterminated comment
    '.a { content: "x; }',           # unterminated string
])
def test_damaged_stylesheets_are_refused(text):
    with pytest.raises(CssParseError):
        parse_css(text)


def test_non_utf8_is_refused():
    with pytest.raises(UiCssError):
        parse_css_bytes(b".a { color: \xff; }")


def test_one_property_change_touches_only_its_value():
    data = _bytes(PA_SAMPLE)
    patched, report = apply_css_edits(data, [CssEdit("ui/xml/x.css", (".minimap-hud",), "bottom", "80px")])
    assert report.outcomes[0].status == "changed"
    assert patched == data.replace(b"bottom: 35px;", b"bottom: 80px;")


def test_adding_a_property_keeps_the_rest_of_the_rule():
    data = _bytes(PA_SAMPLE)
    patched, _ = apply_css_edits(data, [CssEdit("ui/xml/x.css", ("#QuestHudWrap",), "opacity", "0.5")])
    assert b"#QuestHudWrap{ position: absolute; left: 44px; bottom: 370px; opacity: 0.5; }" in patched
    assert patched.startswith(_bytes(BOM))
    assert parse_css_bytes(patched).find(("#QuestHudWrap",)).get("bottom") == "370px"


def test_multiline_insert_copies_indentation_and_crlf():
    data = _bytes(PA_SAMPLE)
    patched, _ = apply_css_edits(data, [CssEdit("ui/xml/x.css", ("@material-param preset-x",), "_new", "float, 1")])
    assert b"\t_inkSpreadUVPos: float2, 0.000000,0.000000;\r\n\t_new: float, 1;\r\n}" in patched


def test_missing_selector_becomes_a_new_rule_at_the_end():
    data = _bytes(PA_SAMPLE)
    patched, report = apply_css_edits(data, [CssEdit("ui/xml/x.css", (".brand-new",), "display", "none")])
    assert report.outcomes[0].status == "created_rule"
    assert patched.startswith(data)
    assert patched.endswith(b".brand-new { display: none; }\r\n")


def test_remove_and_missing_removal():
    data = _bytes(PA_SAMPLE)
    patched, report = apply_css_edits(data, [
        CssEdit("ui/xml/x.css", (".minimap-hud",), "translate-x", None),
        CssEdit("ui/xml/x.css", (".gone",), "opacity", None),
    ])
    assert [item.status for item in report.outcomes] == ["removed", "missing"]
    assert b"translate-x" not in patched.split(b".minimap-hud")[1].split(b"}")[0]


@pytest.mark.parametrize("value", ["red; display: none", "x } .b { y", "1 /* sneaky */"])
def test_values_cannot_break_out_of_their_declaration(value):
    with pytest.raises(UiCssError):
        apply_css_edits(_bytes(PA_SAMPLE), [CssEdit("ui/xml/x.css", (".icon",), "color", value)])


def test_prelude_normalisation():
    assert normalize_prelude(" .a ,\r\n .b  >  .c /* x */ ") == ".a,.b>.c"
    assert normalize_prelude("﻿#Id.cpp-show") == "#Id.cpp-show"


def test_diff_then_apply_reproduces_the_mods_values():
    vanilla = _bytes(PA_SAMPLE)
    modded = vanilla.replace(b"left: 50px", b"left: 90px").replace(b"rotate-z: 45deg; ", b"")
    modded += b".added { opacity: 0.2; }\r\n"
    edits = diff_css("ui/xml/x.css", vanilla, modded)
    assert {(edit.path, edit.property, edit.value) for edit in edits} == {
        ((".minimap-hud",), "left", "90px"), ((".a,.b>.c",), "rotate-z", None), ((".added",), "opacity", "0.2")}
    rebuilt, _ = apply_css_edits(vanilla, edits)
    again = parse_css_bytes(rebuilt)
    assert again.find((".minimap-hud",)).get("left") == "90px"
    assert again.find((".a,.b>.c",)).get("rotate-z") is None
    assert again.find((".added",)).get("opacity") == "0.2"


def test_three_way_merge_combines_and_flags_conflicts():
    vanilla = {"ui/xml/x.css": _bytes(PA_SAMPLE)}
    one = {"ui/xml/x.css": vanilla["ui/xml/x.css"].replace(b"left: 50px", b"left: 90px")}
    two = {"ui/xml/x.css": vanilla["ui/xml/x.css"].replace(b"width: 200px", b"width: 300px")}
    three = {"ui/xml/x.css": vanilla["ui/xml/x.css"].replace(b"left: 50px", b"left: 10px")}
    clean = merge_css(vanilla, {"one": one, "two": two})
    assert clean.plan.resolved
    merged = parse_css_bytes(clean.files["ui/xml/x.css"]).find((".minimap-hud",))
    assert (merged.get("left"), merged.get("width")) == ("90px", "300px")

    clash = merge_css(vanilla, {"one": one, "three": three})
    assert not clash.plan.resolved and not clash.files
    conflict = clash.plan.conflicts[0]
    assert conflict.property == "left" and dict(conflict.choices) == {"one": "90px", "three": "10px"}
    assert conflict.vanilla == "50px"
    chosen = merge_css(vanilla, {"one": one, "three": three}, resolutions={conflict.key: "three"})
    assert parse_css_bytes(chosen.files["ui/xml/x.css"]).find((".minimap-hud",)).get("left") == "10px"
    kept = merge_css(vanilla, {"one": one, "three": three}, resolutions={conflict.key: "vanilla"})
    assert kept.plan.resolved and not kept.files  # nothing left to change


def test_agreeing_mods_merge_once():
    edit = CssEdit("ui/xml/x.css", (".a",), "opacity", "0.5")
    plan = merge_edit_sets({"one": [edit], "two": [edit]})
    assert plan.resolved and plan.edits == [edit] and plan.sources[edit.key] == ("one", "two")


def test_edit_data_round_trip_and_validation():
    edit = CssEdit("UI\\XML\\X.css", ("@keyframes a", "50%"), "opacity", "1", (0, 1))
    assert edit.file == "ui/xml/x.css"
    assert CssEdit.from_data(edit.to_data()) == edit
    with pytest.raises(ValueError):
        CssEdit("ui/xml/x.html", (".a",), "opacity", "1")
    with pytest.raises(ValueError):
        CssEdit.from_data({"file": "ui/xml/x.css", "selector": 3, "property": "a", "value": "1"})


def test_inline_style_path_and_text_patching():
    from cdmw.core.ui_css_patch import apply_css_text_edits
    from cdmw.domain.ui_hud.css_delta import inline_style_layout_path, is_inline_style_path

    path = "ui/bin__/settingsview_game.uibinary#style"
    assert is_inline_style_path(path)
    assert inline_style_layout_path(path) == "ui/bin__/settingsview_game.uibinary"
    edit = CssEdit(path, (".settings-body",), "opacity", "0.75")
    patched, report = apply_css_text_edits(".settings-body { position: absolute; }\r\n", [edit])
    assert report.outcomes[0].status == "added"
    assert "opacity: 0.75;" in patched
    with pytest.raises(ValueError):
        CssEdit("ui/xml/settingsview.uibinary#style", (".a",), "opacity", "1")
