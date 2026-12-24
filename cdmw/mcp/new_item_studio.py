"""The studio evolution's surfaces through their own controls: the Visual Effects stage
(backdrop, emitter light, Solo / Mute), the Dyes studio's viewport-only test dyes and
mask highlight, Appearance finish presets, and Step 4's tabs, ladder curve and .cdpatch
companions. Every action drives the visible widget as a click or edit would.
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from cdmw.mcp.errors import INVALID_ARGUMENTS, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, READ
from cdmw.mcp.new_item_workflow import (
    BOOL, NUMBER, TEXT, act, action_schema, array, choice, idle, json_value, set_control, workflow,
)
from cdmw.mcp.tools import ON_CALL, Tool

_ACTIONS = ("state", "stage", "dye_test", "finish", "step4_tab", "ladder_curve", "companion")
_INDEX = {"type": "integer", "minimum": 0}
_COLOR = {"type": ["string", "null"], "maxLength": 32}


def _stage_controls(page):
    panel = page._perks_panel
    workspace = panel.effects_workspace if panel is not None else None
    return getattr(workspace, "stage_controls", None) if workspace is not None else None


def _state(page):
    from cdmw.domain.new_item.appearance import dye_display_patch
    from cdmw.domain.new_item.effect_stage import stage_display_patch

    stage = _stage_controls(page)
    stats = page._stats_panel
    model = page.model_panel
    dyes = getattr(getattr(model, "dyes", None), "test_dyes", None)
    out = {
        "stage": None if stage is None else {
            **stage_display_patch(stage.stage),
            "emitters": [stage.emitters.item(i).text() for i in range(stage.emitters.count())],
            "solo": stage.solo.isChecked(), "notice": stage.notice.text(),
        },
        "dye_test": None if dyes is None else {
            **dye_display_patch(dyes.state),
            "palettes": [dyes.groups.itemText(i) for i in range(dyes.groups.count())],
            "palette": dyes.groups.currentIndex(), "swatch_count": dyes.swatch_grid.count(),
        },
        "finish_presets": [model.appearance_studio.finish.itemData(i)
                           for i in range(model.appearance_studio.finish.count())],
        "step4": None,
    }
    if stats is not None:
        views = stats.views
        out["step4"] = {
            "tabs": [views.tabText(i).replace("&&", "&") for i in range(views.count())], "current": views.currentIndex(),
            "advanced_shown": views.advanced_shown(),
            "companions": json_value(tuple(recipe.id for recipe in page.controller.draft.cdpatch_companions)),
            "summary": stats.summary_card.text(),
        }
    return out


def _color(value):
    if value is None:
        return None
    colour = QColor(value)
    if not colour.isValid():
        raise ValueError("Enter a valid colour, for example #ff8844, or null.")
    return (colour.redF(), colour.greenF(), colour.blueF())


def _stage(page, a):
    stage = _stage_controls(page)
    if stage is None:
        raise ValueError("Open Visual Effects and pick an effect first; the Stage tab comes with the viewport.")
    inspector = getattr(page._perks_panel.effects_workspace.placement, "inspector_tabs", None)
    if inspector is not None:
        # The Stage tab is one of the pages behind Advanced; opening it shows them.
        inspector.setCurrentWidget(next((inspector.widget(i) for i in range(inspector.count())
                                         if inspector.widget(i).isAncestorOf(stage)), stage))
    if "backdrop" in a:
        index = stage.backdrop.findData(a["backdrop"])
        if index < 0:
            raise ValueError("Choose studio, dark_arena, dusk or night_torch.")
        stage.backdrop.setCurrentIndex(index)
    if "motion" in a and hasattr(stage, "motion"):
        index = stage.motion.findData(a["motion"])
        if index < 0:
            raise ValueError("Choose static, idle_sway, weapon_swing or orbit_path.")
        stage.motion.setCurrentIndex(index)
    if "ground" in a and hasattr(stage, "show_ground"):
        set_control(stage.show_ground, a["ground"])
    if "emitter_light" in a:
        set_control(stage.emitter_light, a["emitter_light"])
    if "light_intensity" in a:
        set_control(stage.light_intensity, a["light_intensity"])
    if "bloom_strength" in a and hasattr(stage, "bloom_strength"):
        set_control(stage.bloom_strength, a["bloom_strength"])
    if "mute_rows" in a:
        muted = set(a["mute_rows"])
        if any(row >= stage.emitters.count() for row in muted):
            raise ValueError("A mute row is past the emitter list.")
        for row in range(stage.emitters.count()):
            item = stage.emitters.item(row)
            item.setCheckState(Qt.CheckState.Unchecked if row in muted else Qt.CheckState.Checked)
    if "solo_row" in a:
        row = a["solo_row"]
        if row is None:
            stage.solo.setChecked(False)
        else:
            if row >= stage.emitters.count():
                raise ValueError("The solo row is past the emitter list.")
            stage.emitters.setCurrentRow(row)
            stage.solo.setChecked(True)


def _dye_test(page, a):
    model = page.model_panel
    studio = getattr(getattr(model, "dyes", None), "test_dyes", None)
    if studio is None:
        raise ValueError("The Dyes tab is not ready.")
    # The Dyes tab's own controls; no step change (leaving Visual Effects with a
    # staged effect would open its apply-or-discard prompt).
    model.inspector_tabs.setCurrentWidget(model.dyes)
    if "palette" in a:
        if not 0 <= a["palette"] < studio.groups.count():
            raise ValueError("palette is past the palette list; read state for it.")
        studio.groups.setCurrentIndex(a["palette"])
    if "slot" in a:
        studio.slot.setCurrentIndex(a["slot"])
    if "pick" in a:
        if not 0 <= a["pick"] < studio.swatch_grid.count():
            raise ValueError("pick is past the shown palette's swatches.")
        studio.pick_swatch(a["pick"])
    for slot, value in enumerate((a.get("swatches") or [])[:3]):
        rgb = _color(value)
        if rgb is not None:
            studio.set_swatch(slot, rgb)
    if "highlight" in a:
        index = studio.highlight.findData(a["highlight"])
        if index < 0:
            raise ValueError("highlight is 0 (off), 1 (R/G/B), 2, 3 or 4 (one channel).")
        studio.highlight.setCurrentIndex(index)
    if "enabled" in a:
        studio.enabled.setChecked(bool(a["enabled"]))


def _finish(page, a):
    model = page.model_panel
    model.inspector_tabs.setCurrentWidget(model.appearance_page)
    card = model.appearance_studio
    index = card.finish.findData(a.get("preset", ""))
    if index < 0:
        raise ValueError("Unknown finish preset; read state for the list.")
    card.finish.setCurrentIndex(index)
    card.apply_finish.click()


def _stats(page):
    stats = page.stats_panel
    if stats is None:
        raise ValueError("Step 4 is not ready.")
    return stats


def _studio(call):
    a, context = call.arguments, call.context
    action = a["action"]
    if action == "state":
        return context.ui_call(lambda: _state(workflow(context)))

    def change():
        page = workflow(context)
        idle(page)
        if action == "stage":
            _stage(page, a)
        elif action == "dye_test":
            _dye_test(page, a)
        elif action == "finish":
            _finish(page, a)
        elif action == "step4_tab":
            stats = _stats(page)
            row = a.get("tab", 0)
            if not 0 <= row < stats.views.count():
                raise ValueError("Step 4 has five tabs, 0 to 4.")
            # The tab only; switching steps is new_item's step tool, which handles prompts.
            stats.views.setCurrentIndex(row)
        elif action == "ladder_curve":
            stats = _stats(page)
            index = stats.curve_mode.findData(a.get("mode", "linear"))
            if index < 0:
                raise ValueError("mode is linear, smooth, exponential or scale.")
            stats.curve_mode.setCurrentIndex(index)
            if "factor" in a:
                set_control(stats.curve_factor, a["factor"])
            stats.curve_button.click()
        elif action == "companion":
            stats = _stats(page)
            if a.get("remove_row") is not None:
                row = a["remove_row"]
                if not 0 <= row < stats.companions.count():
                    raise ValueError("remove_row is past the companion recipe list.")
                stats.companions.setCurrentRow(row)
                stats.remove_companion.click()
            elif a.get("path"):
                if not stats.attach_companion(a["path"]):
                    raise ValueError(stats.companion_state.text())
            else:
                raise ValueError("Give path to attach a .cdpatch recipe or remove_row to remove one.")
        return _state(page)

    def checked():
        try:
            return change()
        except ValueError as exc:
            raise ToolError(UNAVAILABLE, str(exc)) from None

    if action == "dye_test" and any(value is not None and not QColor(value).isValid()
                                    for value in (a.get("swatches") or [])):
        raise ToolError(INVALID_ARGUMENTS, "Enter valid colours, for example #ff8844, or null.")
    return act(call, checked)


def studio_tool():
    return Tool(
        name="new_item.studio", family="new_item", title="New Item stage, test dyes and Step 4",
        description="The Visual Effects Stage tab (backdrop studio/dark_arena/dusk/night_torch, motion "
                    "static/idle_sway/weapon_swing/orbit_path, ground toggle, emitter light, mute_rows, "
                    "solo_row), the Dyes tab's viewport-only test dyes (swatches per R/G/B slot, or palette + slot + "
                    "pick from the game's dye palettes, highlight 0-4, which switches to the Layer Mask view), "
                    "an Appearance finish preset, and Step 4: choose a tab, apply a ladder curve to the selected "
                    "stat column, or attach/remove a .cdpatch companion recipe. Tabs behind Advanced (Step 4's Repairs & "
                    "Extraction, Item Rules and Game Tables; Visual Effects' Layers, Emitters and Stage) open when "
                    "they are used. Stage and test dyes never change "
                    "exported data.",
        input_schema=action_schema(_ACTIONS, {
            "backdrop": choice("studio", "dark_arena", "dusk", "night_torch"),
            "motion": choice("static", "idle_sway", "weapon_swing", "orbit_path"),
            "ground": BOOL, "emitter_light": BOOL, "light_intensity": NUMBER, "bloom_strength": NUMBER,
            "mute_rows": array(_INDEX, limit=128), "solo_row": {"type": ["integer", "null"], "minimum": 0},
            "swatches": array(_COLOR, limit=3), "highlight": {"type": "integer", "minimum": 0, "maximum": 4},
            "enabled": BOOL, "preset": TEXT, "tab": _INDEX, "palette": _INDEX,
            "slot": {"type": "integer", "minimum": 0, "maximum": 2}, "pick": _INDEX,
            "mode": choice("linear", "smooth", "exponential", "scale"), "factor": NUMBER,
            "path": TEXT, "remove_row": {"type": ["integer", "null"], "minimum": 0},
        }, default="state"),
        effect=EDIT, effect_of=lambda call: READ if call.arguments["action"] == "state" else EDIT,
        route="ui:EffectStageControls,DyeTestStudio,AppearanceStudioCard,StatsPanel", handler=_studio,
        runs_on=ON_CALL,
    )


__all__ = ["studio_tool"]
