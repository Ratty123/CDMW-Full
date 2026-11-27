"""UI & HUD Studio over the installed game's UI files (read-only, `real_game`).

Pinned to the 1.0.0.3840 build read on 2026-11-26: 94 stylesheets, 356 compiled layouts
(`.uibinary`), 244 sprite atlas definitions holding 25,565 live sprites (26,571 tags,
1,006 of them commented out), 19 interface fonts and 3 animated cursors. A
game patch that changes those counts fails here first; raise them only after
reading what changed. Nothing is written and the game is not launched.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_game


@pytest.fixture(scope="module")
def root() -> Path:
    from tools.placement_studio import corpus

    path = Path(os.environ.get("CDMW_GAME_ROOT") or corpus.game_root())
    if not path.is_dir():
        pytest.skip("needs the installed game")
    return path


@pytest.fixture(scope="module")
def tables(root):
    from cdmw.core.archive_format import discover_pamt_files

    return {path: (path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
            for path in discover_pamt_files(root) if "0012" in str(path)}


@pytest.fixture(scope="module")
def index(root, tables):
    from cdmw.services.ui_hud_index import scan_ui_index

    return scan_ui_index(root)


def _count(pattern: str, text: str) -> int:
    return len(re.findall(pattern, re.sub(r"/\*.*?\*/", " ", text, flags=re.S), flags=re.M))


def test_every_shipped_stylesheet_round_trips_losslessly(index):
    from cdmw.core.ui_css_patch import parse_css_bytes, round_trip_identical

    paths = index.css_paths
    assert len(paths) == 94
    totals = {"material": 0, "keyframes": 0, "none": 0}
    for path in paths:
        data = index.read(path)
        assert data.startswith(b"\xef\xbb\xbf"), path
        assert round_trip_identical(data), path
        document = parse_css_bytes(data)
        text = data.decode("utf-8")
        keys = [block.key for block in document.blocks()]
        # The parser's blocks agree with an independent count of the PA at-rules.
        material = sum(key.startswith("@material-param ") for key in keys)
        keyframes = sum(key.startswith("@keyframes ") for key in keys)
        assert material == _count(r"@material-param\s", text), path
        assert keyframes == _count(r"@keyframes\s", text), path
        totals["material"] += material
        totals["keyframes"] += keyframes
        totals["none"] += sum(key == "!none" for key in keys)
    print(totals)
    assert totals["material"] >= 350 and totals["keyframes"] >= 240 and totals["none"] >= 1


def test_one_property_edit_changes_only_that_declaration(index):
    from cdmw.core.ui_css_patch import apply_css_edits, parse_css_bytes
    from cdmw.domain.ui_hud.css_delta import CssEdit

    checked = 0
    for path in index.css_paths:
        data = index.read(path)
        document = parse_css_bytes(data)
        block_path = next(((p, o, b) for p, o, b in document.walk() if b.declarations() and not b.is_at_rule), None)
        if block_path is None:
            continue
        rule, occurrences, block = block_path
        name = block.declarations()[-1].name
        patched, report = apply_css_edits(data, [CssEdit(path, rule, name, "12345px", occurrences)])
        start = next(i for i, (a, b) in enumerate(zip(data, patched)) if a != b)
        tail = 0
        while data[-1 - tail] == patched[-1 - tail]:
            tail += 1
        changed = data[start:len(data) - tail]
        assert b"\n" not in changed and len(changed) < 200, (path, changed)
        assert parse_css_bytes(patched).find(rule, occurrences).get(name) == "12345px"
        checked += 1
    assert checked >= 90


def test_quick_tweak_and_preset_selectors_exist_in_the_game(index):
    from cdmw.core.ui_css_patch import parse_css_bytes
    from cdmw.domain.ui_hud.quick_tweaks import (
        FONT_FILE,
        PRESETS,
        SAFE_ZONE_FILE,
        SAFE_ZONE_SELECTORS,
        TWEAK_TARGETS,
        preset_edits,
    )
    from cdmw.services.ui_hud_export import build_hud_files
    from cdmw.domain.ui_hud.recipe import HudRecipe

    for target in TWEAK_TARGETS:
        assert parse_css_bytes(index.read(target.file)).find(target.path) is not None, target
    common = parse_css_bytes(index.read(SAFE_ZONE_FILE))
    assert common.find((SAFE_ZONE_SELECTORS[0],)).get("max-width") == "3000px"
    assert common.find((SAFE_ZONE_SELECTORS[1],)).get("max-width") == "2520px"
    fonts = parse_css_bytes(index.read(FONT_FILE))
    assert sum(1 for block in fonts.blocks() if block.get("font-size")) >= 40
    for preset in PRESETS:
        edits = preset_edits(preset, lambda path: parse_css_bytes(index.read(path)))
        build = build_hud_files(HudRecipe(css=tuple(edits)), index)
        assert build.files and not build.missing, preset.id


def test_three_way_merge_on_shipped_files(index):
    from cdmw.core.ui_css_patch import merge_css, parse_css_bytes
    from cdmw.domain.ui_hud.quick_tweaks import SAFE_ZONE_FILE

    vanilla = index.read(SAFE_ZONE_FILE)
    one = vanilla.replace(b"max-width: 3000px", b"max-width: 2520px", 1)
    two = vanilla.replace(b".self-center { position: absolute;", b".self-center { position: relative;", 1)
    assert one != vanilla and two != vanilla
    result = merge_css({SAFE_ZONE_FILE: vanilla}, {"one": {SAFE_ZONE_FILE: one}, "two": {SAFE_ZONE_FILE: two}})
    assert result.plan.resolved
    merged = parse_css_bytes(result.files[SAFE_ZONE_FILE])
    assert merged.find((".ui-view-max-size",)).get("max-width") == "2520px"
    assert merged.find((".self-center",)).get("position") == "relative"
    # Everything else in the shipped file is byte for byte as shipped.
    both = vanilla.replace(b"max-width: 3000px", b"max-width: 2520px", 1).replace(
        b".self-center { position: absolute;", b".self-center { position: relative;", 1)
    assert result.files[SAFE_ZONE_FILE] == both


def test_every_sprite_atlas_parses(index):
    from cdmw.services.ui_hud_resources import load_atlases

    assert len(index.atlas_paths) == 244
    load = load_atlases(index)
    assert not load.failed
    problems = [problem for document in load.documents for problem in document.problems]
    assert not problems, problems[:5]
    commented = sum(document.commented for document in load.documents)
    # 26,571 <Texture> tags: 25,565 live sprites and 1,006 commented out.
    assert (load.sprite_count, commented) == (25_565, 1_006)
    referenced = {sprite.dds_path for document in load.documents for sprite in document.sprites}
    ui = {path for path in referenced if path.startswith("ui/")}
    # Nine sprites point outside ui/ (effect/ and texture/ files, outside this index).
    assert len(referenced - ui) <= 20
    missing = ui - set(index.entries)
    print(f"{len(ui)} ui/ DDS files referenced, {len(missing)} not shipped: {sorted(missing)[:5]}")
    # 2026-11-24: 501 of 19,489 (2.6%) name a DDS the game does not ship (stale atlas rows).
    assert len(missing) <= len(ui) * 3 // 100


def test_fonts_read_and_coverage_warnings_fire(index):
    from cdmw.core.archive_ui_resource_preview import read_font_info
    from cdmw.services.ui_hud_resources import check_cursor_replacement, check_font_replacement

    assert len(index.font_paths) == 19 and len(index.cursor_paths) == 3
    for path in index.font_paths:
        assert read_font_info(index.read(path)).code_points, path
    korean, english = index.read("ui/fonts/basefont_kor.ttf"), index.read("ui/fonts/basefont_eng.ttf")
    check = check_font_replacement(korean, english)
    assert check.ok and any("Korean" in warning for warning in check.warnings)
    assert not check_font_replacement(korean, korean).warnings
    for path in index.cursor_paths:
        assert check_cursor_replacement(index.read(path), index.read(path)) == ([], "")


def test_every_shipped_layout_decodes_and_re_encodes_byte_for_byte(index):
    from cdmw.core.uibinary_codec import _DIALECTS, decode_uibinary, encode_uibinary, iter_nodes

    paths = index.uibinary_paths
    assert len(paths) == 356
    dialects = {dialect: 0 for dialect in _DIALECTS}
    nodes = 0
    for path in paths:
        data = index.read(path)
        document = decode_uibinary(data)
        assert encode_uibinary(document) == data, path
        dialects[document.dialect] += 1
        for _path, node in iter_nodes(document):
            nodes += 1
            # Every shipped class list is in plain code-point order; layout edits write the same.
            assert node["classes"] == sorted(node["classes"]), path
    print(dialects, nodes)
    assert dialects == {"N": 17, "O": 14, "N3840": 325, "O3840": 0} and nodes > 100_000


def test_one_layout_edit_changes_only_that_element(index):
    from cdmw.core.uibinary_codec import decode_uibinary
    from cdmw.domain.ui_hud.layout_edits import node_at, record_edit
    from cdmw.services.ui_hud_layout import layout_rows, load_layout, patch_layout

    path = "ui/bin__/timerhud_game.uibinary"
    data = index.read(path)
    document = load_layout(data)
    row = next(row for row in layout_rows(document) if row.editable and row.classes)
    node = node_at(document.data, row.path)
    edit = record_edit(path, row.path, node, "classes", list(row.classes) + ["cdmw-test-class"])
    patched, outcomes = patch_layout(data, [edit])
    assert [outcome.status for outcome in outcomes] == ["changed"]
    after = decode_uibinary(patched)
    assert "cdmw-test-class" in node_at(after.data, row.path)["classes"]
    node_at(after.data, row.path)["classes"] = list(row.classes)
    assert after.data == document.data      # nothing else in the tree moved
    assert len(patched) == len(data) + 4 + len("cdmw-test-class")


def test_canvas_boxes_and_sprites_come_from_the_shipped_files(index):
    import threading

    import numpy as np

    from cdmw.core.ui_css_patch import parse_css_bytes
    from cdmw.domain.ui_hud.layout_engine import VIEWPORTS, hud_boxes
    from cdmw.domain.ui_hud.quick_tweaks import SAFE_ZONE_FILE, TWEAK_TARGETS
    from cdmw.workers.ui_hud_canvas_assets import load_canvas_assets

    documents = {path: parse_css_bytes(index.read(path)) for path in {t.file for t in TWEAK_TARGETS} | {SAFE_ZONE_FILE}}

    def properties(file, path):
        block = documents[file].find(path)
        return block.properties() if block is not None else None

    for viewport in VIEWPORTS:
        layout = hud_boxes(viewport, TWEAK_TARGETS, properties, [], safe_zone_file=SAFE_ZONE_FILE)
        assert not layout.missing and len(layout.boxes) == 7, viewport.id
        screen = layout.frame.screen
        for box in layout.boxes:
            assert box.visible and 0 <= box.rect.x and box.rect.right <= screen.w + 1, (viewport.id, box)
    assert hud_boxes(VIEWPORTS[3], TWEAK_TARGETS, properties, [], safe_zone_file=SAFE_ZONE_FILE).frame.rect.w == 3000
    decoded = []

    def decode(data, name, stop):
        decoded.append(name)
        return np.zeros((2048, 2048, 4), np.uint8)       # no native helper needed: only the choice is checked

    assets = load_canvas_assets(index, TWEAK_TARGETS, documents, threading.Event(), decode=decode)
    assert assets.names == {"minimap": "cd_common_bg_04", "quest": "cd_status_sp_gauge_bg",
                            "gauges": "cd_status_gauge_tip_vehicle_blue",
                            "quickslots": "cd_icon_quickslot_atribute_natural",
                            "crosshair": "cd_hud_crosshair_lockon",
                            "guide": "cd_hud_play_guide_bg_mid"}
    assert len(decoded) == len(set(decoded)) and assets.font


def test_the_game_archives_were_only_read(root, tables, index):
    from cdmw.core.archive_format import discover_pamt_files

    after = {path: (path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
             for path in discover_pamt_files(root) if "0012" in str(path)}
    assert after == tables and tables
