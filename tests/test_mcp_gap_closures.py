"""Track 3.3 MCP gap-closure tool tests."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication
import pytest

from cdmw.mcp.catalogue import typed_tools
from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, REFUSED, UNAVAILABLE, ToolError
from cdmw.mcp.schema import validate_arguments
from cdmw.mcp.server import ToolCall
from cdmw.mcp.tools import ToolTable
from cdmw.models import ArchiveEntry


def _tool(name: str):
    table = {t.name: t for t in ToolTable(typed_tools()).typed()}
    return table[name]


def _entry(path: str) -> ArchiveEntry:
    return ArchiveEntry(
        path=path,
        pamt_path=Path("pamt.bin"),
        paz_file=Path("pad00000.paz"),
        offset=0,
        comp_size=16,
        orig_size=16,
        flags=0,
        paz_index=0,
    )


def _ctx(*, index=None, window=None, game_folder="", app_folder=None, ui_direct=True):
    def ui_call(fn):
        return fn()

    return SimpleNamespace(
        window=window,
        ui_call=ui_call if ui_direct else ui_call,
        resident_index=lambda _cancel=None: index,
        archive_source=lambda _root: None,
        game_folder=lambda: str(game_folder),
        app_folder=lambda: str(app_folder or ""),
        services=lambda: None,
    )


def test_coverage_has_zero_generic_only_surfaces() -> None:
    from cdmw.mcp.coverage import load_coverage

    doc = load_coverage()
    remaining = [s["key"] for s in doc["surfaces"] if s.get("gap") == "generic_only"]
    assert remaining == []


def test_replace_from_archive_plan_and_export(monkeypatch, tmp_path: Path) -> None:
    from cdmw.domain.archives.mesh_contracts import ArchiveLooseExportResult
    from cdmw.domain.archives.replace_from_archive import (
        ReplaceFromArchiveActionKind,
        ReplaceFromArchiveCharacterMode,
        ReplaceFromArchiveFileAction,
        ReplaceFromArchivePlan,
        ReplaceFromArchiveRequest,
    )

    target = _entry("character/model/1_pc/1_phm/torso_a.pac")
    source = _entry("character/model/1_pc/1_phm/torso_b.pac")
    index = SimpleNamespace(
        entries=(target, source),
        by_path={target.path: (target,), source.path: (source,)},
        by_basename={target.basename: (target,), source.basename: (source,)},
    )
    req = ReplaceFromArchiveRequest(target, source, ReplaceFromArchiveCharacterMode.PRESERVE_TARGET)
    fake_plan = ReplaceFromArchivePlan(
        request=req,
        actions=(ReplaceFromArchiveFileAction("Model", ReplaceFromArchiveActionKind.COPY, source, target, "Copy"),),
        warnings=("Rig warning",),
        blockers=(),
    )
    monkeypatch.setattr(
        "cdmw.services.replace_from_archive_service.build_replace_from_archive_plan",
        lambda *_a, **_kw: fake_plan,
    )
    out_file = tmp_path / "Mod" / "files" / target.path
    monkeypatch.setattr(
        "cdmw.services.replace_from_archive_service.export_replace_from_archive_plan",
        lambda *_a, **_kw: ArchiveLooseExportResult(
            package_root=tmp_path / "Mod",
            written_files=[out_file],
            package_roots=(tmp_path / "Mod",),
        ),
    )

    plan_tool = _tool("mesh.replace_from_archive_plan")
    args = validate_arguments({"target_path": target.path, "source_path": source.path}, plan_tool.input_schema)
    ctx = _ctx(index=index)
    res = plan_tool.handler(ToolCall(plan_tool, args, ctx, None))
    assert res["can_build"] is True
    assert res["warnings"] == ["Rig warning"]
    assert res["actions"][0]["kind"] == "copy"

    export_tool = _tool("mesh.replace_from_archive_export")
    with pytest.raises(ToolError) as warned:
        e_args = validate_arguments(
            {"target_path": target.path, "source_path": source.path, "folder": str(tmp_path)},
            export_tool.input_schema,
        )
        export_tool.handler(ToolCall(export_tool, e_args, ctx, None))
    assert warned.value.code == REFUSED

    e_args2 = validate_arguments(
        {"target_path": target.path, "source_path": source.path, "folder": str(tmp_path), "accept_warnings": True},
        export_tool.input_schema,
    )
    exported = export_tool.handler(ToolCall(export_tool, e_args2, ctx, None))
    assert exported["package_root"] == str(tmp_path / "Mod")
    assert exported["written_files"] == [str(out_file)]


def test_textures_choose_archive_review_items_and_independent_package(monkeypatch, tmp_path: Path) -> None:
    from cdmw.core.replace_assistant import ReplaceAssistantItem, ReplaceAssistantReviewItem

    dds = _entry("texture/char_a_d.dds")
    index = SimpleNamespace(
        entries=(dds,), by_path={dds.path: (dds,)}, by_basename={dds.basename: (dds,)},
        active_entry={dds.path: dds}.get,
    )
    src_dds = tmp_path / "edit.dds"
    src_dds.write_bytes(b"DDS ")

    item = SimpleNamespace(
        source_path=src_dds,
        source_kind="dds",
        status="unresolved",
        status_detail="",
        warning="",
        matched_original=None,
    )
    review_item = ReplaceAssistantReviewItem(
        source_path=src_dds,
        relative_path=Path("edit.dds"),
        output_dds_path=tmp_path / "out.dds",
        original_dds_path=None,
        build_mode="convert",
        size_mode="same",
    )
    matched_calls = []
    tab = SimpleNamespace(
        items=[item],
        workspace=None,
        pending_review_items=(review_item,),
        review_dialog=None,
        is_busy=lambda: False,
        status_label=SimpleNamespace(text=lambda: "Ready"),
        match_source_combo=SimpleNamespace(currentData=lambda: "archive", findData=lambda _d: 0, count=lambda: 1, itemData=lambda _i: "archive", setCurrentIndex=lambda _i: None, isEnabled=lambda: True),
        originals_folder_edit=SimpleNamespace(text=lambda: ""),
        package_output_root_edit=SimpleNamespace(text=lambda: ""),
        preview_refresh_suspended=False,
        queue_tree=SimpleNamespace(
            clearSelection=lambda: None,
            topLevelItemCount=lambda: 1,
            topLevelItem=lambda _i: SimpleNamespace(
                data=lambda _c, _r: 0,
                setSelected=lambda _v: None,
            ),
            setCurrentItem=lambda _x: None,
        ),
        _update_controls=lambda: None,
        _refresh_queue_tree=lambda: None,
    )
    monkeypatch.setattr("cdmw.mcp.texture_replace_tools.page", lambda *_a, **_kw: tab)
    monkeypatch.setattr("cdmw.mcp.texture_replace_tools.ui", lambda _c, fn, *_a, **_kw: fn())
    monkeypatch.setattr("cdmw.mcp.texture_replace_tools.choose", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "cdmw.core.replace_assistant.match_replace_assistant_item_to_archive_entry",
        lambda it, entry, **_kw: matched_calls.append((it, entry.path)),
    )

    state_tool = _tool("textures.replace_state")
    st = state_tool.handler(ToolCall(state_tool, {}, _ctx(index=index), None))
    assert len(st["review_items"]) == 1
    assert st["review_items"][0]["build_mode"] == "convert"

    replace_tool = _tool("textures.replace")
    args = validate_arguments(
        {"action": "choose_archive", "row": 0, "archive_path": dds.path},
        replace_tool.input_schema,
    )
    replace_tool.handler(ToolCall(replace_tool, args, _ctx(index=index), None))
    assert matched_calls == [(item, dds.path)]

    # Independent texture package
    dest = tmp_path / "pkg.cdmw"
    monkeypatch.setattr(
        "cdmw.services.texture_workflow_service.find_existing_texture_targets",
        lambda *_a, **_kw: SimpleNamespace(paths=[dds.path], total_matches=1),
    )
    monkeypatch.setattr(
        "cdmw.services.texture_workflow_service.prepare_texture_package",
        lambda *_a, **_kw: SimpleNamespace(title="Tex", release="1", lines=["ok"]),
    )
    monkeypatch.setattr(
        "cdmw.services.texture_workflow_service.write_texture_package",
        lambda _plan, dst, **_kw: SimpleNamespace(path=Path(dst)),
    )
    ind_tool = _tool("textures.independent_package")
    i_args = validate_arguments(
        {
            "target_path": dds.path,
            "replacement_path": str(src_dds),
            "destination": str(dest),
            "game_root": str(tmp_path),
        },
        ind_tool.input_schema,
    )
    res = ind_tool.handler(ToolCall(ind_tool, i_args, _ctx(index=index), None))
    assert res["path"] == str(dest)
    assert res["lines"] == ["ok"]


@pytest.mark.parametrize("action", ["replacement_drafts", "use_replacement"])
def test_new_item_replacement_discovery_observes_mcp_cancellation(monkeypatch, tmp_path, action):
    from cdmw.domain.cancellation import RunCancelled

    page = SimpleNamespace(controller=SimpleNamespace(saved_work_root=tmp_path))
    monkeypatch.setattr("cdmw.mcp.new_item_model.workflow", lambda _ctx: page)
    tool = _tool("new_item.model")
    call = ToolCall(tool, {"action": action}, _ctx())
    call.cancel_event.set()
    with pytest.raises(RunCancelled):
        tool.handler(call)


def test_new_item_installed_reference_and_placement_carry_rows(monkeypatch, tmp_path: Path) -> None:
    fake_mod = SimpleNamespace(identifier="mod-1", title="Body Outfit", enabled=True, mounted=True)
    fake_lib = SimpleNamespace(root=tmp_path, mods=(fake_mod,))
    monkeypatch.setattr("cdmw.services.dmm_character_mods.scan_character_library", lambda *_a, **_kw: fake_lib)
    monkeypatch.setattr(
        "cdmw.services.dmm_character_mods.character_model_paths",
        lambda *_a, **_kw: (
            ("character/model/1_pc/1_phm/chest.pac",),
            {"character/model/1_pc/1_phm/chest.pac": ("Chest Alpha",)},
            (),
        ),
    )
    started = []
    fake_controller = SimpleNamespace(
        snapshot=None,
        busy=False,
        _lane="",
        draft=SimpleNamespace(model_source=SimpleNamespace(value="template"), body_visibility={}, socket_slots=[]),
        model_import=None,
        model_placement={},
        model_result=None,
        start_installed_reference=lambda req: (started.append(req), True)[1],
    )
    fake_page = SimpleNamespace(
        controller=fake_controller,
        model_panel=SimpleNamespace(
            components=SimpleNamespace(rows=lambda: ()),
            apply_button=SimpleNamespace(isEnabled=lambda: False),
            apply_status=SimpleNamespace(plain_text=lambda: ""),
            body_visibility_editor=SimpleNamespace(layers=SimpleNamespace(count=lambda: 0)),
            dyes=SimpleNamespace(_values=lambda: {}, source=SimpleNamespace(count=lambda: 0)),
            translucency_editor=SimpleNamespace(parts=SimpleNamespace(count=lambda: 0)),
            shader_controls_editor=SimpleNamespace(part=SimpleNamespace(count=lambda: 0)),
        ),
    )
    monkeypatch.setattr("cdmw.mcp.new_item_model.workflow", lambda _ctx: fake_page)
    monkeypatch.setattr("cdmw.mcp.new_item_model.idle", lambda _p: None)
    monkeypatch.setattr("cdmw.mcp.new_item_model.act", lambda _c, fn: fn())

    model_tool = _tool("new_item.model")
    list_args = validate_arguments({"action": "installed_reference", "dmm_folder": str(tmp_path)}, model_tool.input_schema)
    listed = model_tool.handler(ToolCall(model_tool, list_args, _ctx(), None))
    assert listed["models"][0]["path"] == "character/model/1_pc/1_phm/chest.pac"

    load_args = validate_arguments(
        {"action": "installed_reference", "dmm_folder": str(tmp_path), "mod": "mod-1", "model_path": "chest.pac"},
        model_tool.input_schema,
    )
    loaded = model_tool.handler(ToolCall(model_tool, load_args, _ctx(), None))
    assert loaded["requested_path"] == "character/model/1_pc/1_phm/chest.pac"
    assert len(started) == 1 and started[0].path == "character/model/1_pc/1_phm/chest.pac"

    # Carry rows inside placement.state
    fake_w = SimpleNamespace(
        _session=SimpleNamespace(
            warnings=(),
            model="1_phm",
            weapon=None,
            body_sockets=lambda: (),
            child_sockets=lambda: (),
        ),
        _model_loading=False,
        statusBar=lambda: SimpleNamespace(currentMessage=lambda: "OK"),
        _body_problems=(),
        _history_position=lambda _a: (0, False),
        _visible_history=lambda: "placement",
        _model_box=SimpleNamespace(count=lambda: 0),
        _weapon_box=SimpleNamespace(count=lambda: 0),
        _armour_choice={},
        _armour_index=SimpleNamespace(pieces=lambda *_a: ()),
        _bindings=(),
        _mod_changes=lambda: (),
        clip_index_ready=False,
        _playback=SimpleNamespace(loaded=False, label="", playing=False, looping=False, frame=0, last_frame=0),
        _clip_edit=None,
        _rig_constraints=None,
        _rig_scan=None,
        _behaviour_rows=(),
        _tab_built=lambda _n: False,
        _timing_all_rows=(),
        _edits=None,
        _clip_index=SimpleNamespace(entries=()),
        _carry_unit=lambda: ("unit_obj", None, ""),
    )
    monkeypatch.setattr("cdmw.mcp.placement_tools._tab", lambda _c: SimpleNamespace(_studio=fake_w))
    monkeypatch.setattr(
        "tools.placement_studio.carry_plan.describe_rows",
        lambda _u, _e: [("Weapon", {"Row": "Sword", "Put away on": "Back"})],
    )
    p_tool = _tool("placement.state")
    p_res = p_tool.handler(ToolCall(p_tool, {}, _ctx(), None))
    assert p_res["carry_rows"] == [{"part": "Weapon", "Row": "Sword", "Put away on": "Back"}]


def test_structured_data_read_and_export(monkeypatch, tmp_path: Path) -> None:
    from cdmw.core.material_sidecar_editor import MaterialSidecarEditResult, MaterialSidecarEditableValue
    from cdmw.domain.pac_xml_editor import PacXmlSourceFormat
    from cdmw.services.material_sidecar_document_service import (
        MaterialSidecarEditorDocument,
        MaterialSidecarExportPreparation,
    )

    xml_entry = _entry("character/model/1_pc/1_phm/mat.pac_xml")
    index = SimpleNamespace(
        entries=(xml_entry,),
        by_path={xml_entry.path: (xml_entry,)},
        by_basename={xml_entry.basename: (xml_entry,)},
    )
    row = MaterialSidecarEditableValue(
        row_id="0:Specular",
        kind="float",
        group_label="Skin",
        parameter_name="Specular",
        value="0.5",
        shader_name="PBRSkin",
        editable=True,
    )
    fake_doc = MaterialSidecarEditorDocument(
        entry=xml_entry,
        original_text="<Material/>",
        rows=(row,),
        parsed_document=SimpleNamespace(),
        original_payload=b"<Material/>",
        source_format=PacXmlSourceFormat(),
    )
    monkeypatch.setattr(
        "cdmw.services.material_sidecar_document_service.load_material_sidecar_editor_document",
        lambda *_a, **_kw: fake_doc,
    )
    monkeypatch.setattr(
        "cdmw.services.material_sidecar_document_service.prepare_material_sidecar_export",
        lambda *_a, **_kw: MaterialSidecarExportPreparation(
            MaterialSidecarEditResult(text="<Material v='1'/>", changed_rows=1, payload=b"<Material v='1'/>"),
            (),
        ),
    )
    monkeypatch.setattr(
        "cdmw.services.material_sidecar_service.export_material_sidecar_mod_package",
        lambda **_kw: SimpleNamespace(package_root=tmp_path / "Out", written_files=[tmp_path / "Out" / "mat.pac_xml"]),
    )

    read_tool = _tool("files.structured_data_read")
    r_args = validate_arguments({"path": xml_entry.path}, read_tool.input_schema)
    res = read_tool.handler(ToolCall(read_tool, r_args, _ctx(index=index), None))
    assert res["rows"][0]["id"] == "0:Specular"

    export_tool = _tool("files.structured_data_export")
    e_args = validate_arguments(
        {"path": xml_entry.path, "edits": [{"id": "0:Specular", "value": "0.8"}], "folder": str(tmp_path)},
        export_tool.input_schema,
    )
    exp = export_tool.handler(ToolCall(export_tool, e_args, _ctx(index=index), None))
    assert exp["changed_rows"] == 1
    assert exp["package_root"] == str(tmp_path / "Out")


def test_action_chart_finder_and_link_clip(monkeypatch, tmp_path: Path) -> None:
    opened = []
    monkeypatch.setattr(
        "cdmw.services.action_chart_edit_service.chart_archive_index",
        lambda root, **options: opened.append((root, options["resident_source"]))
        or SimpleNamespace(paths_by_extension={".paac": ("actionchart/bin__/kliff.paac",)}),
    )
    monkeypatch.setattr(
        "cdmw.services.action_chart_edit_service.character_rows_from_index",
        lambda *_a, **_kw: (
            SimpleNamespace(
                package="Player_Kliff",
                slot="Sword",
                chart="sword_upper",
                archive_path="actionchart/bin__/kliff.paac",
                main=True,
            ),
        ),
    )
    monkeypatch.setattr(
        "cdmw.services.chart_scan_cache.chart_scan",
        lambda *_a, **_kw: SimpleNamespace(includes={"actionchart/bin__/kliff.paac": ["dualweapon.paac"]}),
    )

    finder_tool = _tool("files.action_chart_finder")
    f_args = validate_arguments({"query": "kliff"}, finder_tool.input_schema)
    ctx = _ctx(game_folder=tmp_path, window=SimpleNamespace(archive=None))
    ctx.archive_source = lambda root: ("loaded archives", root)
    res = finder_tool.handler(ToolCall(finder_tool, f_args, ctx, None))
    assert opened == [(str(tmp_path), ("loaded archives", str(tmp_path)))]
    assert len(res["rows"]) == 1
    assert res["rows"][0]["includes"] == ["dualweapon.paac"]

    # link_clip on mock ActionChartEditorDialog
    fake_anim = SimpleNamespace(index=0, start_time=0.0, end_time=1.0, events=())
    fake_chart = SimpleNamespace(
        animations=(fake_anim,),
        clip_name=lambda _a: "clip/orig.paa",
        blend_name=lambda _a: "",
    )
    dialog = SimpleNamespace(
        _path="actionchart/bin__/kliff.paac",
        _chart=fake_chart,
        _data=b"",
        _linked={},
        busy=lambda: False,
        rate_spin=SimpleNamespace(value=lambda: 1.0),
        table_combo=SimpleNamespace(count=lambda: 0, itemText=lambda _i: ""),
        pending_list=SimpleNamespace(count=lambda: 0, item=lambda _r: None),
        changes_view=SimpleNamespace(toPlainText=lambda: ""),
        status_label=SimpleNamespace(text=lambda: "", styleSheet=lambda: ""),
        apply_button=SimpleNamespace(isEnabled=lambda: False),
        export_button=SimpleNamespace(isEnabled=lambda: False),
        _other_charts=lambda _c: [SimpleNamespace(chart="actionchart/bin__/other.paac", animations=2)],
        _chart_users_of=lambda _c: ["Kliff"],
        _pending_changed=lambda: None,
        _show_changes=lambda: None,
        isVisible=lambda: True,
    )
    archive = SimpleNamespace(
        _action_chart_editors=[dialog],
        _open_current_archive_action_chart_editor=lambda: None,
    )
    monkeypatch.setattr("cdmw.mcp.action_chart_tools._select_animation", lambda *_a: None)
    monkeypatch.setattr("cdmw.mcp.action_chart_tools.ui", lambda _c, fn, *_a, **_kw: fn())
    monkeypatch.setattr("cdmw.services.action_chart_edit_service.animation_value_rows", lambda *_a: ())
    monkeypatch.setattr("cdmw.services.action_chart_edit_service.animation_event_rows", lambda *_a: ())

    state_tool = _tool("files.action_chart_state")
    s_args = validate_arguments({"animation": 0}, state_tool.input_schema)
    st = state_tool.handler(ToolCall(state_tool, s_args, _ctx(window=SimpleNamespace(archive=archive)), None))
    assert st["other_charts"] == [{"chart": "actionchart/bin__/other.paac", "animations": 2, "users": ["Kliff"]}]

    edit_tool = _tool("files.action_chart_edit")
    e_args = validate_arguments({"action": "link_clip", "animation": 0, "new": "clip/new.paa"}, edit_tool.input_schema)
    edited = edit_tool.handler(ToolCall(edit_tool, e_args, _ctx(window=SimpleNamespace(archive=archive)), None))
    assert edited["linked_charts"] == [
        {"chart": "actionchart/bin__/other.paac", "old_clip": "clip/orig.paa", "new_clip": "clip/new.paa"}
    ]


def test_prefab_save_requires_at_least_one_operation(tmp_path: Path) -> None:
    save_tool = _tool("files.prefab_save")
    args = validate_arguments({"folder": str(tmp_path)}, save_tool.input_schema)
    with pytest.raises(ToolError) as err:
        save_tool.handler(ToolCall(save_tool, args, _ctx(), None))
    assert err.value.code == INVALID_ARGUMENTS


def test_strings_get_asks_for_a_key_before_it_reads_the_game_texts(monkeypatch, tmp_path: Path) -> None:
    from cdmw.mcp import read_tools

    monkeypatch.setattr(read_tools, "_strings_catalogue", lambda *_a: pytest.fail("the texts were read"))
    tool = _tool("strings.get")
    with pytest.raises(ToolError, match="Give key, keys or search") as err:
        tool.handler(ToolCall(tool, validate_arguments({}, tool.input_schema), _ctx(game_folder=tmp_path), None))
    assert err.value.code == INVALID_ARGUMENTS


def test_replace_and_recolor_are_found_inside_textures() -> None:
    from cdmw.mcp.rail_actions import page

    QApplication.instance() or QApplication([])
    from PySide6.QtWidgets import QWidget

    replace, recolor = QWidget(), QWidget()
    shell = SimpleNamespace(_tool_widgets_by_key={"textures": QWidget()}, replace_assistant_tab=replace,
                            recolor_variants_tab=recolor)
    call = SimpleNamespace(context=_ctx(window=SimpleNamespace(shell=shell)))
    assert page(call, "replace_assistant") is replace and page(call, "recolor_variants") is recolor
    recolor.setEnabled(False)
    with pytest.raises(ToolError) as err:
        page(call, "recolor_variants")
    assert err.value.code == UNAVAILABLE
