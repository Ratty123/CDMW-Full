"""Step 3 Dyes and Appearance studio: finish presets, dye target validation, viewport-only
test dyes, glow feedback, texture map rows and the 3D / Blender handoffs.

Nonvisual. The Rust pixels (RGB mask highlight, test dye tint and a clean switch-off)
are proved by `offscreen_dye_mask_highlight_and_test_swatches`.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.domain.new_item.appearance import (
    FINISH_PRESETS,
    DyeTestState,
    dye_color_groups,
    dye_display_patch,
    dye_target_status,
    CURATED_DYE_SWATCHES,
    CURATED_GROUP_LABEL,
    finish_edit,
    glow_feedback,
    glow_intensity_to_percent,
    glow_percent_to_intensity,
    texture_strip_rows,
)


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


class _Host:
    def __init__(self):
        self.dyes = []

    def set_dye_display(self, state):
        self.dyes.append(state)
        return True


def test_finish_presets_are_valid_surface_edits():
    assert set(FINISH_PRESETS) == {"brushed_steel", "burnished_gold", "matte_leather", "woven_cloth",
                                   "dark_obsidian", "glowing_rune"}
    steel = finish_edit("brushed_steel")
    assert (steel.roughness, steel.metallic) == (0.35, 1.0)
    assert finish_edit("matte_leather").metallic == 0.0
    with pytest.raises(ValueError):
        finish_edit("chrome")


def test_dye_targets_must_match_an_exported_submesh_exactly():
    exported = ("Blade_01", "Guard_01")
    assert dye_target_status("Blade_01", exported)[0]
    ok, message = dye_target_status("blade_01", exported)
    assert not ok and "Did you mean “Blade_01”" in message
    assert not dye_target_status("", exported)[0]
    assert not dye_target_status("Hilt", exported)[0]


def test_test_dyes_are_display_keys_only_and_bounded():
    off = dye_display_patch(DyeTestState(False, ((1, 0, 0), None, (0, 0, 1)), 9))
    assert off == {"dye_mask_highlight": 4, "dye_test_swatches": [None, None, None]}
    on = dye_display_patch(DyeTestState(True, ((2.0, -1.0, 0.5),), 1))
    assert on == {"dye_mask_highlight": 1, "dye_test_swatches": [[1.0, 0.0, 0.5], None, None]}
    with pytest.raises(ValueError):
        dye_display_patch(DyeTestState(True, ((float("nan"), 0, 0), None, None), 0))


def test_glow_feedback_texture_rows_and_colour_groups():
    assert glow_percent_to_intensity(0) == 0.0
    assert glow_percent_to_intensity(50) == 5.0
    assert glow_percent_to_intensity(100) == 20.0
    assert glow_intensity_to_percent(0.0) == 0
    assert glow_intensity_to_percent(4.0) == 45
    assert glow_intensity_to_percent(20.0) == 100
    assert "without a bloom halo" in glow_feedback(0.4) and "14%" in glow_feedback(0.4)
    assert "HDR bloom halo" in glow_feedback(0.8)
    assert "HDR bloom halo" in glow_feedback(4.0, 2.0) and "45%" in glow_feedback(4.0, 2.0) and "pulses 2" in glow_feedback(4.0, 2.0)
    assert glow_feedback(0).startswith("No glow")
    slots = (SimpleNamespace(target_material="Guard", semantic="normal", source_path="guard_n.png",
                             status=SimpleNamespace(value="packaged"), conversion="PNG → BC5"),
             SimpleNamespace(target_material="Blade", semantic="base_color", source_path="blade.png",
                             status="packaged", conversion=""))
    rows = texture_strip_rows(slots)
    assert [(row.part, row.role) for row in rows] == [("Blade", "Base Color"), ("Guard", "Normal")]
    assert rows[1].conversion == "PNG → BC5" and rows[1].status == "packaged"
    index = SimpleNamespace(color_groups=(
        SimpleNamespace(name="Her Color Group I", colors=((0.8, 0.1, 0.1), (2.0, 0.5, 0.0), "red")),
        SimpleNamespace(name="Broken", colors=("red",)),
        SimpleNamespace(name="Locked", colors=((0.0, 0.0, 1.0),), blocked=True)))
    groups = dye_color_groups(index)
    assert groups[0] == ("Her Color Group I", ((0.8, 0.1, 0.1), (1.0, 0.5, 0.0)))
    assert groups[1][0] == "Locked (locked in game)", "an unreadable group is skipped"
    assert groups[-1][0] == CURATED_GROUP_LABEL and len(groups[-1][1]) == len(CURATED_DYE_SWATCHES)
    assert dye_color_groups(SimpleNamespace()) == (groups[-1],), "no game palette: the curated one"


def test_shipped_dye_colour_lists_decode_as_engine_bgra():
    from cdmw.services.new_item_dyes import palette_colours

    # The first entries of the shipped Her_Color_Group_I list: a count, then per entry a
    # 4-byte Color (B, G, R, A) and a u32 condition key.
    entries = bytes.fromhex("ffffffff ef630f00 dadaf2ff f0630f00 ababf2ff f0630f00 dadaf2ff f0630f00")
    raw = (4).to_bytes(4, "little") + entries
    assert palette_colours(raw) == ((1.0, 1.0, 1.0), (242 / 255, 218 / 255, 218 / 255),
                                    (242 / 255, 171 / 255, 171 / 255)), "repeats dropped"
    assert palette_colours(raw[:-1]) == (), "a malformed list gives nothing"
    assert palette_colours(b"") == ()


def test_dye_test_studio_publishes_to_the_viewport_and_never_to_the_draft(app):
    from cdmw.ui.new_item.appearance_studio import DyeTestStudio
    from cdmw.ui.new_item.draft_file import encode_draft
    from cdmw.ui.new_item.state import NewItemDraft

    draft = NewItemDraft(template_key=1001295, internal_name="Dyed")
    before = encode_draft(draft)
    host = _Host()
    studio = DyeTestStudio(lambda: host)
    try:
        painted = []
        studio.paint_requested.connect(lambda: painted.append(True))
        studio.enabled.setChecked(True)
        assert host.dyes[-1].enabled and len(host.dyes[-1].swatches) == 3
        studio.set_swatch(2, (0.0, 0.0, 1.0))
        assert host.dyes[-1].swatches[2] == (0.0, 0.0, 1.0)
        studio.highlight.setCurrentIndex(studio.highlight.findData(3))
        assert host.dyes[-1].highlight == 3
        assert studio.groups.count() == 1 and studio.swatch_grid.count() == len(CURATED_DYE_SWATCHES),             "with no game palette the curated swatches show"
        studio.set_color_groups((("Dem Color Group II", ((0.8, 0.1, 0.1), (0.1, 0.2, 0.3))),
                                 ("Curated", ((1.0, 1.0, 1.0),))))
        assert not studio.groups.isHidden() and studio.swatch_grid.count() == 2
        studio.slot.setCurrentIndex(1)
        studio.pick_swatch(1)
        assert host.dyes[-1].swatches[1] == (0.1, 0.2, 0.3), "a swatch recolours the chosen slot"
        studio.groups.setCurrentIndex(1)
        assert studio.swatch_grid.count() == 1
        studio.slot.setCurrentIndex(0)
        studio.pick_swatch(0)
        assert host.dyes[-1].swatches[0] == (1.0, 1.0, 1.0)
        studio.paint.click()
        assert painted == [True]
        studio.enabled.setChecked(False)
        assert dye_display_patch(host.dyes[-1])["dye_test_swatches"] == [None, None, None]
        assert encode_draft(draft) == before, "test dyes never enter the draft or its exported textures"
    finally:
        studio.deleteLater()


def test_appearance_card_presets_glow_maps_and_handoffs(app):
    from cdmw.ui.new_item.appearance_studio import AppearanceStudioCard

    card = AppearanceStudioCard()
    try:
        assert not card.isChecked() and card.body.isHidden(), "starts collapsed by default"
        shown, chosen, handoffs, parts_selected = [], [], [], []
        card.shown.connect(lambda: shown.append(True))
        card.finish_chosen.connect(chosen.append)
        card.part_selected.connect(parts_selected.append)
        card.paint_requested.connect(lambda: handoffs.append("paint"))
        card.blender_requested.connect(lambda: handoffs.append("blender"))
        card.setChecked(True)
        assert shown == [True] and not card.body.isHidden()
        assert card.paint.isEnabled() and card.blender.isEnabled() and card.handoff_note.isHidden()
        card.set_parts((("Blade_01", "Blade"), ("Guard_01", "Guard")), "Guard_01")
        assert card.part.currentData() == "Guard_01" and card.apply_finish.isEnabled()
        card.finish.setCurrentIndex(card.finish.findData("burnished_gold"))
        card.apply_finish.click()
        assert chosen[-1].metallic == 1.0 and chosen[-1].color == (1.0, 0.77, 0.34)
        card.paint.click()
        card.blender.click()
        assert handoffs == ["paint", "blender"]
        card.set_handoff_availability(False, "Import a custom model to use 3D PBR Paint or Blender Bridge.")
        assert not card.paint.isEnabled() and not card.blender.isEnabled()
        assert not card.handoff_note.isHidden() and "Import a custom model" in card.handoff_note.text()
        card.set_glow(3.0)
        assert "HDR bloom halo" in card.glow.text()
        assert card.maps.count() == 1 and "once its materials are prepared" in card.maps.item(0).text()
        card.set_texture_rows((
            SimpleNamespace(material="blade_01", parameter="_baseColorTexture", path="blade.dds"),
        ))
        assert parts_selected[-1] == "Blade_01" and card.part.currentData() == "Blade_01"
        card.set_texture_slots((SimpleNamespace(target_material="Blade", semantic="emissive",
                                                source_path="glow.png", status="packaged", conversion=""),))
        assert card.maps.item(0).text().startswith("Blade · Emissive · glow.png")
        card.setChecked(False)
        assert card.body.isHidden(), "the card collapses"
    finally:
        card.deleteLater()


def test_host_merges_the_dye_display_into_presentation_state(app):
    from cdmw.ui.preview.dotnet_host import RustPreviewHostFrame

    sent = []
    stub = SimpleNamespace(_presentation_state={"display": {"grid_visible": False}},
                           _remember_presentation_state=lambda patch: sent.append(patch) or True)
    assert RustPreviewHostFrame.set_dye_display(stub, DyeTestState(True, ((0, 1, 0), None, None), 2))
    assert stub._presentation_state["display"]["dye_mask_highlight"] == 2
    assert sent[-1]["display"]["dye_test_swatches"] == [[0.0, 1.0, 0.0], None, None]


def test_mask_highlight_switches_to_layer_mask_and_restores_the_view(app):
    from cdmw.ui.preview.dotnet_host import RustPreviewHostFrame

    sent = []
    stub = SimpleNamespace(_presentation_state={"display": {"mode": "textured", "view_mode": "material_preview"}},
                           _remember_presentation_state=lambda patch: sent.append(patch) or True,
                           effective_preview_settings=lambda: {"view_mode": "material_preview"})
    display = stub._presentation_state["display"]
    RustPreviewHostFrame.set_dye_display(stub, DyeTestState(False, (), 1))
    assert (display["mode"], display["view_mode"]) == ("textured", "layer_mask")
    RustPreviewHostFrame.set_dye_display(stub, DyeTestState(False, (), 3))
    assert display["view_mode"] == "layer_mask", "changing channel keeps the view"
    RustPreviewHostFrame.set_dye_display(stub, DyeTestState(False, (), 0))
    assert display["view_mode"] == "material_preview", "Off restores the earlier view"
    assert sent[-1]["display"]["view_mode"] == "material_preview"
    # A view the user picked while the highlight was on wins over the restore.
    RustPreviewHostFrame.set_dye_display(stub, DyeTestState(False, (), 2))
    display["view_mode"] = "part_id"
    RustPreviewHostFrame.set_dye_display(stub, DyeTestState(False, (), 0))
    assert display["view_mode"] == "part_id" and "view_mode" not in sent[-1]["display"]


def test_a_settings_refresh_keeps_the_layer_mask_view_while_highlighting(app, monkeypatch):
    import cdmw.ui.preview.dotnet_host as dotnet_host
    from cdmw.ui.preview.dotnet_host import RustPreviewHostFrame

    sent = []
    settings = {"view_mode": "material_preview"}
    stub = SimpleNamespace(_presentation_state={"display": {"mode": "textured", "view_mode": "material_preview"}},
                           _remember_presentation_state=lambda patch: sent.append(patch) or True,
                           effective_preview_settings=lambda: dict(settings), _local_preview_settings={},
                           _local_settings_row=SimpleNamespace(setVisible=lambda _visible: None),
                           _shared_quality=lambda quality: quality)
    monkeypatch.setattr(dotnet_host, "qt_object_is_valid", lambda _obj: True)
    RustPreviewHostFrame.set_dye_display(stub, DyeTestState(False, (), 1))
    settings["view_mode"] = "part_id"  # e.g. a lighting change re-applies the shared settings
    RustPreviewHostFrame._apply_shared_preview_settings(stub)
    assert stub._presentation_state["display"]["view_mode"] == "layer_mask"
    RustPreviewHostFrame.set_dye_display(stub, DyeTestState(False, (), 0))
    assert stub._presentation_state["display"]["view_mode"] == "part_id", "Off restores the newest shared view"


def test_leaving_the_dyes_tab_suspends_the_viewport_dye_display(app):
    from cdmw.ui.new_item.appearance_studio import DyeTestStudio

    host = _Host()
    studio = DyeTestStudio(lambda: host)
    try:
        studio.show()
        studio.highlight.setCurrentIndex(studio.highlight.findData(1))
        assert host.dyes[-1].highlight == 1
        studio.hide()
        assert host.dyes[-1] == DyeTestState(), "hidden: no highlight, no test dyes"
        assert studio.highlight.currentData() == 1, "the control keeps its choice"
        studio.show()
        assert host.dyes[-1].highlight == 1, "coming back shows the highlight again"
    finally:
        studio.deleteLater()


class _Panel(QWidget):
    part_editor_open_requested = Signal()

    def refresh_preview(self):
        pass


def test_dye_editor_validates_targets_autoloads_and_hands_off(tmp_path, app):
    from cdmw.ui.new_item.controller import NewItemStudioController
    from cdmw.ui.new_item.dye_editor import DyeEditor
    from cdmw.ui.new_item.state import NewItemDraft
    from tests.test_independent_items import setup_game

    service, snapshot, _ = setup_game(tmp_path)
    controller = NewItemStudioController(service=service, synchronous=True)
    controller.snapshot = snapshot
    controller.draft = NewItemDraft(template_key=1001295)
    panel = _Panel()
    panel.preview = SimpleNamespace(host=_Host())
    editor = DyeEditor(controller, panel)
    try:
        assert editor.load.isHidden(), "no manual Load button before anything failed"
        editor.setChecked(True)
        app.processEvents()
        assert editor.autoloader.queue.state("dyes") in ("ready", "failed"), "opening the dyes loads them"
        editor.target.addItem("Blade_01")
        editor.target.setCurrentText("Blade_01")
        assert editor.add.isEnabled() and editor.target_status.text().startswith("✓")
        editor.target.setCurrentText("blade_01")
        assert not editor.add.isEnabled() and "Did you mean" in editor.target_status.text()
        opened, messages = [], []
        panel.part_editor_open_requested.connect(lambda: opened.append(True))
        controller.status_message.connect(lambda text, _error: messages.append(text))
        editor.test_dyes.paint.click()
        assert opened == [True] and "Dye / Layer Mask" in messages[-1]
        editor.test_dyes.enabled.setChecked(True)
        assert panel.preview.host.dyes[-1].enabled
    finally:
        editor.deleteLater()
        panel.deleteLater()


def test_appearance_sections_are_collapsible_cards_that_automation_can_reach(app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QCheckBox, QGroupBox, QVBoxLayout, QWidget

    from cdmw.mcp.new_item_workflow import set_control
    from cdmw.ui.new_item.collapsible_card import CollapsibleCard, wrap_in_cards

    page = QWidget()
    layout = QVBoxLayout(page)
    glow = QGroupBox("Glow")
    glow.setObjectName("new_item_glow")
    glow.setCheckable(True)
    inner = QCheckBox("Pulse", glow)
    QVBoxLayout(glow).addWidget(inner)
    layout.addWidget(glow)
    surface = QGroupBox("Surface")
    surface.setObjectName("new_item_surface")
    layout.addWidget(surface)
    try:
        (card,) = wrap_in_cards(layout, [glow])
        (collapsed_card,) = wrap_in_cards(layout, [surface], expanded=False)
        page.show()
        assert isinstance(card, CollapsibleCard) and card.expanded and layout.indexOf(card) == 0
        assert not collapsed_card.expanded and collapsed_card.header.arrowType() == Qt.ArrowType.RightArrow
        assert surface.isHidden()
        assert card.objectName() == "new_item_glow_card" and glow.objectName() == "new_item_glow"
        card.header.click()
        assert not card.expanded and glow.isHidden()
        set_control(inner, True)
        assert card.expanded and inner.isChecked() and inner.isVisible(), "automation expands the card first"
        assert glow.isCheckable(), "the section keeps its own checkable state"
    finally:
        page.deleteLater()


def test_edit_in_blender_starts_directly_only_when_the_model_is_open(app, monkeypatch):
    from types import MethodType

    import cdmw.automation.authoring_commands as commands
    from cdmw.ui.new_item.tab import NewItemStudioTab

    sent, messages = [], []
    monkeypatch.setattr(commands, "_send", lambda tab, command, arguments: sent.append(command) or True)
    editor = SimpleNamespace(standalone_rust_ready=True, standalone_rust_host_output_commands_supported=True)
    tab = SimpleNamespace(_model_part_editor_widget=editor, _model_part_editor_is_open=lambda: True,
                          controller=SimpleNamespace(status_message=SimpleNamespace(
                              emit=lambda text, error: messages.append(text))))
    start = MethodType(NewItemStudioTab._start_model_part_editor_tool, tab)
    assert start("blender") and sent == ["blender_bridge_edit"] and "Blender" in messages[-1]
    assert not start("paint"), "3D PBR Paint has no helper command: the hint stays"
    tab._model_part_editor_is_open = lambda: False
    assert not start("blender") and sent == ["blender_bridge_edit"], "a model still opening is not sent"
    editor.standalone_rust_host_output_commands_supported = False
    tab._model_part_editor_is_open = lambda: True
    assert not start("blender"), "an older helper keeps the hint"
    editor.standalone_rust_host_output_commands_supported = True
    editor.standalone_rust_ready = False
    assert not start("blender"), "an unready helper keeps the hint"


def test_surface_editor_shows_inline_availability_and_template_notes(app):
    from cdmw.ui.new_item.surface_editor import SurfaceEditor

    editor = SurfaceEditor()
    try:
        editor.show()
        editor.refresh((), (), enabled=False)
        assert not editor.isEnabled()
        assert not editor.availability_note.isHidden()
        assert "Choose a template or import a model" in editor.availability_note.text()
        editor.refresh((("Blade_01", "Blade"),), (), enabled=True, template_mode=True)
        assert editor.isEnabled() and editor.availability_note.isHidden()
        editor.setChecked(True)
        assert not editor.template_note.isHidden()
        assert "Plain PBR" in editor.template_note.text()
        editor.refresh((("Blade_01", "Blade"),), (), enabled=True, template_mode=False)
        assert editor.template_note.isHidden()
    finally:
        editor.deleteLater()


def test_model_panel_template_finish_glowing_rune_and_glow_slider_sync(tmp_path, app):
    from cdmw.domain.new_item.spec import ModelSource
    from cdmw.ui.new_item.controller import NewItemStudioController
    from cdmw.ui.new_item.panels_model import ModelPanel
    from cdmw.ui.new_item.state import NewItemDraft
    from tests.test_independent_items import setup_game

    service, snapshot, _ = setup_game(tmp_path)
    controller = NewItemStudioController(service=service, synchronous=True)
    controller.snapshot = snapshot
    controller.draft = NewItemDraft(template_key=1001295)
    identity = controller.primary_variant_identity()
    assert identity is not None
    controller.select_variant(identity)
    controller._template_parts = {identity[1]: (("Blade_01", "Blade"), ("Guard_01", "Guard"))}
    panel = ModelPanel(controller)
    try:
        panel.show()
        assert not panel.appearance_studio.isChecked()
        assert panel.appearance_cards and all(not card.expanded for card in panel.appearance_cards)
        panel.refresh_glow_parts()
        # Passive refresh must preserve default 4.0 rather than snapping to 4.05.
        assert controller.draft.glow_intensity == 4.0
        assert panel.glow_strength_slider.value() == 45
        assert panel.glow_strength_readout.text() == "45% (4.00)"
        assert panel.glow_intensity.isHidden()

        # Slider <-> spinbox bidirectional sync and hidden spinbox invariance.
        panel.glow_box.setChecked(True)
        assert panel.glow_intensity.isHidden()
        assert panel.glow_strength_slider.isVisibleTo(panel.glow_box)
        assert panel.glow_box_feedback.isVisibleTo(panel.glow_box)
        panel.glow_strength_slider.setValue(50)
        assert controller.draft.glow_intensity == 5.0
        assert panel.glow_intensity.value() == 5.0
        assert panel.glow_strength_readout.text() == "50% (5.00)"
        panel.glow_intensity.setValue(8.0)
        assert controller.draft.glow_intensity == 8.0
        assert panel.glow_strength_slider.value() == 63

        # Template mode: surface editor + finish presets enabled; 3D handoffs disabled with note.
        assert controller.draft.model_source is ModelSource.TEMPLATE
        assert panel.surface_editor.isEnabled()
        panel.appearance_studio.setChecked(True)
        assert panel.appearance_studio.apply_finish.isEnabled()
        assert not panel.appearance_studio.paint.isEnabled()
        assert not panel.appearance_studio.handoff_note.isHidden()

        panel.appearance_studio.part.setCurrentIndex(panel.appearance_studio.part.findData("Guard_01"))
        assert panel.surface_editor.part.currentData() == "Guard_01"
        panel.appearance_studio.finish.setCurrentIndex(panel.appearance_studio.finish.findData("brushed_steel"))
        panel.appearance_studio.apply_finish.click()
        assert dict(controller.draft.surface_settings)["Guard_01"].metallic == 1.0

        panel.appearance_studio.finish.setCurrentIndex(panel.appearance_studio.finish.findData("glowing_rune"))
        panel.appearance_studio.apply_finish.click()
        assert "Guard_01" in controller.draft.glow_parts
        assert panel.glow_box.isChecked()
        assert controller.draft.glow_color == FINISH_PRESETS["glowing_rune"][1]
    finally:
        panel.close()
        controller.shutdown()
        panel.deleteLater()
        app.processEvents()


def test_parts_that_cannot_change_are_greyed_with_the_reason(app, tmp_path):
    from cdmw.domain.new_item.translucency import TranslucencyChoice
    from cdmw.ui.new_item.controller import NewItemStudioController
    from cdmw.ui.new_item.panels_model import NO_COLOUR, NO_GLOW, ModelPanel
    from cdmw.ui.new_item.state import NewItemDraft
    from PySide6.QtCore import Qt
    from tests.test_independent_items import setup_game

    service, snapshot, _ = setup_game(tmp_path)
    controller = NewItemStudioController(service=service, synchronous=True)
    controller.snapshot = snapshot
    controller.draft = NewItemDraft(template_key=1001295)
    path = controller.primary_variant_identity()[1]
    controller.select_variant(controller.primary_variant_identity())
    controller._template_parts = {path: (("Blade_01", "Blade"), ("Screen_01", "Screen"), ("Ghost_01", "Ghost"))}
    controller._template_no_colour = {path: frozenset({"screen_01", "ghost_01"})}
    controller._template_no_glow = {path: frozenset({"ghost_01"})}
    panel = ModelPanel(controller)

    def usable(rows):
        return [rows.item(row).data(Qt.ItemDataRole.UserRole) for row in range(rows.count())
                if rows.item(row).flags() & Qt.ItemFlag.ItemIsEnabled]

    try:
        panel.refresh_glow_parts()
        assert usable(panel.glow_parts) == ["Blade_01", "Screen_01"] and panel.glow_parts.item(2).toolTip() == NO_GLOW
        rows = panel.translucency_editor.parts
        assert usable(rows) == ["Blade_01"] and rows.item(1).toolTip() == NO_COLOUR
        assert [panel.surface_editor.part.itemData(row) for row in range(panel.surface_editor.part.count())] == ["Blade_01"]

        # A draft from before this check can still be unticked.
        controller.draft.glow_parts = ("Ghost_01",)
        controller.draft.translucency = TranslucencyChoice.from_settings({"Screen_01": (0.1, 0.3)}, {})
        panel.refresh_glow_parts()
        assert "Ghost_01" in usable(panel.glow_parts) and "Screen_01" in usable(rows)

        controller._template_no_colour = {path: frozenset({"blade_01", "screen_01", "ghost_01"})}
        panel.refresh_glow_parts()
        assert not panel.surface_editor.isEnabled() and panel.surface_editor.availability_note.text() == NO_COLOUR
        assert not panel.appearance_studio.apply_finish.isEnabled()
    finally:
        panel.close()
        controller.shutdown()
        panel.deleteLater()
        app.processEvents()
