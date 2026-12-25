"""Focused regression tests for Create New Item deep-pass fixes."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_rewrite_pac_xml_texture_paths_handles_tags_single_quotes_bare_and_bom():
    from cdmw.services.new_item_planning import _Planner

    planner = _Planner.__new__(_Planner)
    bom_xml = (
        "\ufeff<Root>"
        "<ResourceReferencePath_ITexture Path='character/texture/old_a.dds'/>"
        "<texture>old_b.dds</texture>"
        "</Root>"
    ).encode("utf-8")
    out = planner._rewrite_pac_xml_texture_paths(
        bom_xml,
        {"character/texture/old_a.dds": "character/texture/new_a.dds"},
        {"old_b.dds": "new_b.dds"},
    )
    decoded = out.decode("utf-8")
    assert decoded.startswith("\ufeff")
    assert "Path='character/texture/new_a.dds'" in decoded
    assert "<texture>new_b.dds</texture>" in decoded


def test_inspect_effect_targets_checks_all_enabled_layers(monkeypatch):
    from cdmw.core.item_model_family import FamilyFile, FamilyPart, ItemModelFamily
    from cdmw.core.pappt_format import PartPrefabPart, PartPrefabRecord
    from cdmw.domain.new_item.spec import EffectLayer, NewItemSpec
    from cdmw.services.new_item_effect_targets import inspect_effect_targets
    from cdmw.services.new_item_snapshot import EFFECT_DONOR_PREFAB
    from tests.test_new_item_effect_targets import _Snapshot, _compatible_prefab, _donor

    record = PartPrefabRecord(
        stem="cd_test_00",
        folder="1_pc/01_phm/equipment/weapon",
        sockets_path="",
        parts=(PartPrefabPart("CD_Equipment"),),
    )
    family = ItemModelFamily(
        item_key=1,
        model_stem="cd_test",
        model_folder="1_pc/01_phm/equipment/weapon",
        parts=(FamilyPart(stem="cd_test_00", hash=1, record=record, pac_path="character/model/cd_test_00.pac", owned=True),),
        files=(FamilyFile("prefab", record.prefab_path, True), FamilyFile("pac", "character/model/cd_test_00.pac", True)),
        icon_string=None,
        icon_hash=None,
    )
    snap = _Snapshot(
        family,
        {
            EFFECT_DONOR_PREFAB: _donor(),
            record.prefab_path: _compatible_prefab("character/model/cd_test_00.pac"),
        },
    )
    monkeypatch.setattr(
        "cdmw.services.effect_reference.resolve_effect_reference",
        lambda _snap, ref: ref,
    )

    def fail_on_second(_src, _donor, *, path_replacements, **_kw):
        ref = next(iter(path_replacements.values()))
        if "bad_layer" in ref:
            raise ValueError("broken layer graft")
        return SimpleNamespace(data=b"ok")

    monkeypatch.setattr("cdmw.services.new_item_effect_targets.graft_prefab_component", fail_on_second)
    spec = NewItemSpec(
        template_key=1,
        internal_name="MultiLayerTest",
        display_names={"eng": "MultiLayer"},
        effect_layers=(
            EffectLayer(stem="fx_ok", enabled=True),
            EffectLayer(stem="bad_layer", enabled=True),
        ),
    )
    res = inspect_effect_targets(snap, spec)
    assert not res.supported
    assert any("broken layer graft" in err for err in res.errors)


def test_table_edits_refuses_dmm_appends():
    from cdmw.services.cdpatch_service import Recipe
    from cdmw.services.new_item_planning import NewItemPlanError
    from cdmw.services.new_item_table_edits import plan_cdpatch_companions

    recipe = Recipe(
        id="bad_companion",
        title="Bad Companion",
        rules=(),
        dmm_appends=(SimpleNamespace(table="iteminfo", key=999999),),
    )
    planner = SimpleNamespace(
        independent=False,
        spec=SimpleNamespace(cdpatch_companions=(recipe,), template_key=1),
        stop_event=None,
    )
    with pytest.raises(NewItemPlanError, match="DMM append"):
        plan_cdpatch_companions(planner)


def test_snapshot_cache_handles_corrupt_header_index_error(tmp_path, monkeypatch):
    from cdmw.constants import APP_VERSION
    from cdmw.services.new_item_provenance import SourceTracker
    from cdmw.services.new_item_snapshot_cache import (
        _CACHE_SCHEMA,
        _FORMAT_VERSION,
        _MAGIC,
        _PREAMBLE,
        load_snapshot_cache,
    )

    pkg_root = tmp_path / "pkg"
    pkg_root.mkdir()
    cache_path = tmp_path / "snap.cache"
    catalogue = SimpleNamespace(
        source=SimpleNamespace(
            package_root=str(pkg_root),
            package_version="1",
            index_roots=(),
            archive_count=0,
        ),
        entries=(),
    )
    source_desc = {"package_root": str(pkg_root)}
    header = {
        "schema": _CACHE_SCHEMA,
        "app_version": APP_VERSION,
        "catalogue_digest": "abc",
        "source": source_desc,
        "indexes": [],
        "meta_root": str(pkg_root),
        "meta_digests": [["meta/0.pathc", None], ["meta/1.pathc", None]],
        "pinned_files": [[]],
        "catalogue_files": [],
        "payload_revisions": [],
        "compression": "zlib",
        "uncompressed_size": 0,
        "body_sha256": hashlib.sha256(b"").hexdigest(),
    }
    header_bytes = json.dumps(header).encode("utf-8")
    cache_path.write_bytes(_PREAMBLE.pack(_MAGIC, _FORMAT_VERSION, len(header_bytes)) + header_bytes)
    monkeypatch.setattr("cdmw.services.new_item_snapshot_cache.snapshot_cache_path", lambda _cat: cache_path)
    monkeypatch.setattr("cdmw.services.new_item_snapshot_cache._source_descriptor", lambda _cat: source_desc)
    monkeypatch.setattr("cdmw.services.new_item_snapshot_cache._collect_meta_files", lambda _m, _s=None: ((("meta/0.pathc", None), ("meta/1.pathc", None)), {}))
    assert load_snapshot_cache(catalogue, SourceTracker(lambda _e: b""), catalogue_digest="abc", verified_indexes=()) is None


def test_review_reads_stores_and_cdmwproj_defers_item_package_check():
    from cdmw.services.cdmwproj_build import BuildContext, BuildPlan, ProjectComponent
    from cdmw.services.new_item_review import plan_review_content

    from cdmw.domain.new_item.spec import NewItemSpec
    plan_for_review = SimpleNamespace(
        spec=NewItemSpec(template_key=1, item_key=100, internal_name="Sword_New", display_names={"eng": "Sword"}),
        manifest={"item_key": 100, "stem": "sword_9001", "stores": [{"name": "CalpheonMerchant", "kind": "insert"}]},
        warnings=(),
        issues=(),
        patches=(),
        changes=(),
        additions=(),
        new_paths=(),
        summary=(),
        summary_lines=(),
        file_rows=lambda: (),
    )
    _rows, text = plan_review_content(plan_for_review, "folder", ("Template",), stop_event=None)
    assert "CalpheonMerchant (insert)" in text

    ctx = BuildContext(item_packages_deferred=True)
    comp = ProjectComponent(id="pkg1", kind="item_package", title="Sword", enabled=True)
    composition = SimpleNamespace(blocked=False, files={}, problems=lambda: ())
    plan = BuildPlan(
        project_dir=Path("."),
        project=SimpleNamespace(),
        preset="dmm",
        components=(comp,),
        outputs=(),
        composition=composition,
        issues=(),
        witnesses={},
        context=ctx,
    )
    assert not plan.blocked


def test_draft_file_rejects_nan_infinity_and_bad_frozen():
    from cdmw.ui.new_item.draft_file import DRAFT_FORMAT, DraftFileError, decode_draft

    nan_payload = json.dumps({"format": DRAFT_FORMAT, "draft": {"template_key": float("nan")}}, allow_nan=True).encode("utf-8")
    with pytest.raises(DraftFileError):
        decode_draft(nan_payload)

    bad_frozen = json.dumps({
        "format": DRAFT_FORMAT,
        "draft": {"excluded_bindings": {"$set": [["a", "b"]], "frozen": "yes"}},
    }).encode("utf-8")
    with pytest.raises(DraftFileError):
        decode_draft(bad_frozen)


def test_state_reset_deep_copy_effect_stem_and_stats_summary():
    from cdmw.domain.mesh.emission import GlowAnimation, RgbGlow
    from cdmw.domain.new_item.spec import NewItemSpec, SurfaceEdit
    from cdmw.ui.new_item.state import NewItemDraft, effect_stem_from_reference, stats_summary, with_template

    assert effect_stem_from_reference("fx.cool.level.effect") == "fx.cool"
    assert effect_stem_from_reference("fx_act.action.effect") == "fx_act"
    assert effect_stem_from_reference("fx_seq.sequencer.effect") == "fx_seq"

    draft = NewItemDraft(
        template_key=1,
        display_names={"eng": "A"},
        descriptions={"eng": "D"},
        authoring_errors={"x": "err"},
        socket_items=[10, 20],
        texture_overrides=(("m", "_baseColorTexture", "a" * 64),),
        glow_parts=("blade",),
        glow_color=(0.2, 0.4, 0.6),
        glow_intensity=9.0,
        glow_animation=GlowAnimation(pulse_frequency=2.0),
        glow_rgb=RgbGlow(intensity=1.0),
        effect_stem="fx_a",
        effect_scale=2.5,
    )
    copied = with_template(draft, 2)
    assert copied.display_names == {"eng": "A"} and copied.display_names is not draft.display_names
    assert draft.authoring_errors == {"x": "err"} and copied.authoring_errors == {} and copied.authoring_errors is not draft.authoring_errors
    assert draft.socket_items == [10, 20] and copied.socket_items is None
    assert copied.texture_overrides == () and copied.glow_intensity == 4.0 and copied.glow_rgb is None
    assert copied.effect_stem == "" and copied.effect_scale == 1.0

    assert NewItemSpec(
        template_key=1,
        internal_name="S",
        display_names={"eng": "S"},
        surface_settings=(("blade", SurfaceEdit(metallic=1.0)),),
    ).needs_own_family

    price_draft = NewItemDraft(template_key=1, price_values={1: 50}, include_perk_prices=False, socket_slots=())
    text, changed = stats_summary(price_draft, None)
    assert changed and "1 price field(s)" in text and "zero-price perk copies" in text and "socket slots edited" in text


def test_domain_validation_and_package_palette_extension_roundtrip():
    from cdmw.domain.mesh.emission import GlowAnimation
    from cdmw.domain.new_item.allocation import allocate_item_key
    from cdmw.domain.new_item.authoring import RecipeInput, RecipeOverride, VariantAppearance
    from cdmw.domain.new_item.authoring_rules import validate_authoring
    from cdmw.domain.new_item.rules import validate_spec
    from cdmw.domain.new_item.spec import EffectLayer, GlowChoice, MaterialRoute, ModelSource, NewItemSpec
    from cdmw.modding.pac_palette_extension import PacPaletteExtension
    from cdmw.services.independent_item_package import _recipe_values, from_plan
    from cdmw.services.new_item_planning import ModelFiles

    with pytest.raises(ValueError):
        allocate_item_key(frozenset(), preferred=0x1_0000_0000)

    disabled_bad = EffectLayer(stem="fx_a", enabled=False, scale=999.0)
    spec_ok = NewItemSpec(template_key=1, internal_name="DisabledLayerOk", display_names={"eng": "Ok"}, effect_layers=(disabled_bad,))
    assert not any(i.code == "effect.scale" for i in validate_spec(spec_ok))

    spec_glow = NewItemSpec(
        template_key=1,
        internal_name="GlowNoParts",
        display_names={"eng": "Glow"},
        model_source=ModelSource.IMPORTED,
        material_route=MaterialRoute.BUILDER,
        glow=GlowChoice(animation=GlowAnimation(pulse_frequency=2.0)),
    )
    assert not any(i.code == "glow.invalid" for i in validate_spec(spec_glow))

    bad_recipe_spec = NewItemSpec(
        template_key=1,
        internal_name="BadRecipe",
        display_names={"eng": "Bad"},
        recipes=(RecipeOverride(recipe_key=5, tool_key=True, inputs=(RecipeInput(key=0, quantity=1, kind="group"),)),),
        variants=(VariantAppearance(prefab_path="a.prefab", model_path="a.pac", glow_intensity=True),),
    )
    codes = {issue.code for issue in validate_authoring(bad_recipe_spec)}
    assert "recipes.keys" in codes and "recipes.inputs" in codes and "variant.glow" in codes

    ext = PacPaletteExtension(
        target_sha256="a" * 64,
        skeleton_sha256="b" * 64,
        original_hashes=(1,),
        appended_names=("bone_a",),
        appended_hashes=(2,),
    )
    mf = ModelFiles(pac_data=b"PAC", side_files={}, material_route="builder", palette_extension=ext)
    plan = SimpleNamespace(
        spec=NewItemSpec(
            template_key=1,
            internal_name="CDI_0123456789abcdef0123456789abcdef",
            display_names={"eng": "Test"},
        ),
        independent_inputs=(mf, {}, None),
        source_revision=SimpleNamespace(
            validate=lambda _stop=None: None,
            payloads=(SimpleNamespace(entry=SimpleNamespace(path="character/model/tpl.pac", pamt_path="0001/0.pamt"), sha256="a" * 64),),
        ),
        manifest={},
    )
    payload = from_plan(plan, "0123456789abcdef0123456789abcdef")
    _recipe, parsed_model, *_rest = _recipe_values(payload)
    assert parsed_model is not None and parsed_model.palette_extension == ext


def test_dye_editor_capture_isolation_stats_summary_and_navigation(app):
    from cdmw.domain.new_item.appearance import DyeTestState
    from cdmw.domain.new_item.item_behavior import ItemBehaviorSettings
    from cdmw.ui.new_item.appearance_studio import DyeTestStudio
    from cdmw.ui.new_item.dye_editor import DyeEditor
    from cdmw.ui.new_item.panels_model import ModelPanel
    from cdmw.ui.new_item.panels_model_preview_mixin import ModelPanelPreviewMixin
    from cdmw.ui.new_item.panels_stats import StatsPanel
    from cdmw.ui.new_item.rust_ui_document import PresentationDocument
    from cdmw.ui.new_item.tab import _workflow_step_for_issue
    from cdmw.ui.new_item.workflow_header import WorkflowHeader, WorkflowStepState
    from cdmw.ui.new_item.texture_thumbnails import TextureThumbnailLoader

    assert _workflow_step_for_issue(SimpleNamespace(code="glow.invalid", field="glow")) == 2
    assert _workflow_step_for_issue(SimpleNamespace(code="slots.capacity", field="socket_slots")) == 3
    assert _workflow_step_for_issue(SimpleNamespace(code="effect.scale", field="effect_scale")) == 4

    header = WorkflowHeader(["Step 1", "Step 2", "Step 3", "Step 4", "Step 5", "Step 6", "Step 7"])
    assert not header.wasVisited(5)
    header.setCurrentRow(5)
    assert header.wasVisited(5)
    header.revertCurrentRow(4)
    assert header.currentRow() == 4
    assert not header.wasVisited(5)
    assert header.item(5).state() == WorkflowStepState.PENDING

    sent = []
    studio = DyeTestStudio(lambda: SimpleNamespace(set_dye_display=lambda s: sent.append(s) or True))
    fake_ctrl = SimpleNamespace(
        current_variant_identity=lambda: ("a.prefab", "a.pac"),
        _variant_states={("a.prefab", "a.pac"): SimpleNamespace(source=None, result=None, appearance=SimpleNamespace(dyes=()))},
        model_result=None,
    )
    editor_stub = SimpleNamespace(
        controller=fake_ctrl,
        test_dyes=studio,
        index=SimpleNamespace(),
        _context=None,
        _values=lambda: (),
        _row=lambda: None,
        blockSignals=lambda _b: None,
        setChecked=lambda _b: None,
        contents=SimpleNamespace(setVisible=lambda _v: None),
        mask=SimpleNamespace(clear=lambda: None),
        preview=SimpleNamespace(blockSignals=lambda _b: None, setChecked=lambda _b: None),
        source=SimpleNamespace(clear=lambda: None),
        target=SimpleNamespace(clear=lambda: None, currentText=lambda: "", findText=lambda _t: -1),
        _preset=lambda: None,
        mappings=SimpleNamespace(clear=lambda: None),
        add=SimpleNamespace(setEnabled=lambda _b: None),
        _validate_target=lambda: False,
        state=SimpleNamespace(setText=lambda _t: None),
    )
    DyeEditor.refresh(editor_stub)
    assert studio.isEnabled()

    sent.clear()
    studio.enabled.setChecked(True)
    studio.set_swatch(0, (1.0, 0.0, 0.0))
    studio.setVisible(True)
    cap_stub = SimpleNamespace(
        dyes=SimpleNamespace(test_dyes=studio),
        preview=SimpleNamespace(capture=lambda: False),
        preview_status=SimpleNamespace(setText=lambda _t: None),
        _capture_suspended_dyes=False,
    )
    cap_stub._restore_capture_dyes = lambda: ModelPanelPreviewMixin._restore_capture_dyes(cap_stub)
    ModelPanelPreviewMixin._capture_inline(cap_stub)
    assert len(sent) >= 2 and sent[-2] == DyeTestState() and sent[-1].enabled is True

    loader = TextureThumbnailLoader(lambda _p: b"")
    loader._cache[("f",)] = b"png"
    loader._path_keys["a.dds"] = ("f",)
    gen_before = loader._generation
    loader.clear()
    assert loader._cache == {} and loader._path_keys == {} and loader._generation > gen_before

    got_glow = []
    panel_stub = SimpleNamespace(
        _controller=SimpleNamespace(draft=SimpleNamespace(
            glow_parts=("blade",),
            glow_intensity=6.5,
            glow_animation=SimpleNamespace(pulse_frequency=3.25),
        )),
        appearance_studio=SimpleNamespace(set_glow=lambda i, f: got_glow.append((i, f))),
    )
    ModelPanel._refresh_glow_feedback(panel_stub)
    assert got_glow[-1] == (6.5, 3.25)

    recorded = []
    prefab_entry = [{"data_type": 0, "prefabs": ["p"], "tribe_genders": ["player_1"]}]
    stats_stub = SimpleNamespace(
        _changed_facts=lambda: frozenset(),
        _controller=SimpleNamespace(
            draft=SimpleNamespace(
                display_names={"eng": "Test"},
                internal_name="Test_New",
                template_key=100,
                item_tier=None,
                required_level=None,
                max_durability=None,
                max_stack_count=None,
                extra_levels=0,
                grid_values={},
                price_values={1: 420},
                include_perk_prices=True,
                extra_stat_keys=[],
                item_settings=None,
                stat_settings=None,
                inventory_settings=None,
                definition_settings=None,
                behavior_settings=ItemBehaviorSettings(fields={"prefabs": prefab_entry, "other": 9}),
                own_enhancement_rows=False,
                socket_slots=None,
                socket_items=(),
                equipment_bonuses=None,
                cdpatch_companions=(),
            ),
            snapshot=SimpleNamespace(rows={100: SimpleNamespace(string_key="Tpl", add_socket_materials=())}, item_names=lambda: {1: "Copper"}),
            template_socket_items=lambda: (),
            perk_label=lambda k: str(k),
        ),
        _grid=SimpleNamespace(level_count=1, columns=(), price_items=((1, "Copper", 10),)),
        _column_values=lambda _c: {},
        summary_card=SimpleNamespace(set_summary=lambda s: recorded.append(s)),
        item_settings=SimpleNamespace(default_settings=lambda: None),
        own_rows=SimpleNamespace(blockSignals=lambda _b: None, setChecked=lambda _v: None),
        price_state_changed=SimpleNamespace(emit=lambda: None),
        _draft_changed=lambda rebuild=False: None,
    )
    StatsPanel.refresh_summary(stats_stub)
    assert recorded[-1].price == 420 and recorded[-1].price_currency == "Copper"
    StatsPanel._reset(stats_stub)
    assert stats_stub._controller.draft.behavior_settings.fields == {"prefabs": prefab_entry}

    doc = PresentationDocument()
    btn1 = QPushButton("A")
    btn1.setStyleSheet("QPushButton { border-left: 12px solid #12abef; }")
    btn2 = QPushButton("B")
    btn2.setStyleSheet("background-color: rgb(16, 32, 48); color: white;")
    btn1.show()
    btn2.show()
    try:
        n1 = doc.widget(btn1)
        n2 = doc.widget(btn2)
        assert n1["props"]["swatch"] == "#12abef"
        assert n2["props"]["swatch"] == "#102030"
    finally:
        btn1.deleteLater()
        btn2.deleteLater()


def test_blender_flow_and_mcp_new_fixes(app):
    from cdmw.mcp.new_item_output import _review
    from cdmw.mcp.new_item_studio import studio_tool
    from cdmw.ui.mesh_editor.blender_bridge_flow import _start_new_item_import
    from cdmw.ui.shell.language_controller import LanguageControllerMixin

    queued = []
    page = SimpleNamespace(
        controller=SimpleNamespace(busy=False, draft=SimpleNamespace(template_key=None)),
        open_model_source=lambda p: queued.append(p),
    )
    # The page keeps the model until a template is chosen, so Blender hears that it was taken.
    accepted, text = _start_new_item_import(page, "model.glb")
    assert accepted and "Choose a template" in text and len(queued) == 1

    published = []
    tab_widget = QWidget()
    tab_widget._state_fingerprint = b"abc"
    tab_widget._publish_state = lambda: published.append(True)
    fake_window = SimpleNamespace(
        ui_localizer=SimpleNamespace(
            language_code="de",
            available_languages=lambda: (),
            apply=lambda _w: None,
            apply_registered_roots=lambda: None,
        ),
        settings_tab=None,
        texture_editor_tab=None,
        new_item_studio_tab=tab_widget,
        mod_management_tab=None,
        _ui_translation_applied=False,
        textures=SimpleNamespace(_update_ncnn_preset_hint=lambda: None),
        _schedule_column_autofit=lambda: None,
        _sync_mesh_editor_theme=lambda: None,
    )
    try:
        LanguageControllerMixin._apply_ui_language(fake_window)
        assert tab_widget._state_fingerprint == b"" and published == [True]
    finally:
        tab_widget.deleteLater()

    tool = studio_tool()
    assert "bloom_strength" in tool.input_schema["properties"]
    fake_panel = SimpleNamespace(
        output_mode=SimpleNamespace(currentData=lambda: "folder"),
        plan_state=SimpleNamespace(plain_text=lambda: "ready"),
        _review_lookup=SimpleNamespace(busy=False),
        _summary_writer=SimpleNamespace(text="ok"),
        summary=SimpleNamespace(toPlainText=lambda: "ok"),
        _file_model=SimpleNamespace(rows=()),
        loose_files=SimpleNamespace(isChecked=lambda: True),
        export_problem=SimpleNamespace(plain_text=lambda: ""),
        _mcp_export=None,
    )
    rev = _review(SimpleNamespace(output_panel=fake_panel, controller=SimpleNamespace(plan=None, has_current_plan=False, busy=False, _lane="")))
    assert rev["loose_files"] is True
