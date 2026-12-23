"""Every typed tool, in one list."""

from __future__ import annotations

from cdmw.mcp.tools import Tool


def typed_tools() -> list[Tool]:
    from cdmw.mcp.blender_bridge_tools import blender_bridge_tools
    from cdmw.mcp.action_chart_tools import action_chart_tools
    from cdmw.mcp.app_read_tools import app_read_tools
    from cdmw.mcp.app_tools import app_tools
    from cdmw.mcp.archive_tools import archive_tools
    from cdmw.mcp.browse_archive_tools import browse_archive_tools
    from cdmw.mcp.character_finder_tools import character_finder_tools
    from cdmw.mcp.control_tools import control_tools
    from cdmw.mcp.decal_tools import decal_tools
    from cdmw.mcp.diagnostics_tools import diagnostics_tools
    from cdmw.mcp.dmm_mount_tools import dmm_mount_tools
    from cdmw.mcp.project_tools import project_tools
    from cdmw.mcp.game_table_tools import game_table_tools
    from cdmw.mcp.hkx_tools import hkx_tools
    from cdmw.mcp.item_icon_tools import item_icon_tools
    from cdmw.mcp.local_file_tools import local_file_tools
    from cdmw.mcp.mesh_edit_tools import mesh_edit_tools
    from cdmw.mcp.mesh_hair_tools import mesh_hair_tools
    from cdmw.mcp.mesh_pbr_paint_tools import mesh_pbr_paint_tools
    from cdmw.mcp.mesh_tattoo_design_tools import mesh_tattoo_design_tools
    from cdmw.mcp.mesh_tattoo_tools import mesh_tattoo_tools
    from cdmw.mcp.mesh_viewport_tools import mesh_viewport_tools
    from cdmw.mcp.mesh_shape_tools import mesh_shape_tools
    from cdmw.mcp.mesh_document_tools import mesh_document_tools
    from cdmw.mcp.mesh_session_tools import mesh_session_tools
    from cdmw.mcp.mesh_refit_tools import mesh_refit_tools
    from cdmw.mcp.mesh_tools import mesh_tools
    from cdmw.mcp.mod_management_tools import mod_management_tools
    from cdmw.mcp.model_library_tools import model_library_tools
    from cdmw.mcp.new_item_tools import new_item_tools
    from cdmw.mcp.npc_tools import npc_tools
    from cdmw.mcp.placement_tools import placement_tools
    from cdmw.mcp.prefab_tools import prefab_tools
    from cdmw.mcp.read_tools import read_tools
    from cdmw.mcp.research_tools import research_tools
    from cdmw.mcp.saved_work_tools import saved_work_tools
    from cdmw.mcp.settings_tools import settings_tools
    from cdmw.mcp.setup_tools import setup_tools
    from cdmw.mcp.skeleton_tools import skeleton_tools
    from cdmw.mcp.sound_tools import sound_tools
    from cdmw.mcp.speed_tools import speed_tools
    from cdmw.mcp.combat_tools import combat_tools
    from cdmw.mcp.structured_data_tools import structured_data_tools
    from cdmw.mcp.text_search_tools import text_search_tools
    from cdmw.mcp.texture_recolor_tools import texture_recolor_tools
    from cdmw.mcp.texture_replace_tools import texture_replace_tools
    from cdmw.mcp.texture_tools import texture_tools
    from cdmw.mcp.texture_upscale_tools import texture_upscale_tools
    from cdmw.mcp.translation_tools import translation_tools
    from cdmw.mcp.turn_tools import turn_tools
    from cdmw.mcp.view_tools import view_tools
    from cdmw.mcp.workspace_folder_tools import workspace_folder_tools

    return [*app_tools(), *control_tools(), *archive_tools(), *read_tools(), *app_read_tools(), *view_tools(), *mesh_tools(), *mesh_session_tools(),
            *mesh_edit_tools(), *mesh_hair_tools(), *mesh_pbr_paint_tools(), *mesh_tattoo_tools(), *mesh_tattoo_design_tools(), *mesh_viewport_tools(), *mesh_shape_tools(), *mesh_refit_tools(), *mesh_document_tools(), *texture_tools(), *texture_replace_tools(), *texture_recolor_tools(), *texture_upscale_tools(), *new_item_tools(), *placement_tools(), *browse_archive_tools(), *hkx_tools(), *sound_tools(), *action_chart_tools(), *skeleton_tools(), *prefab_tools(), *game_table_tools(), *decal_tools(),
            *local_file_tools(), *structured_data_tools(), *saved_work_tools(), *mod_management_tools(), *translation_tools(),
            *text_search_tools(), *model_library_tools(), *item_icon_tools(), *research_tools(), *settings_tools(), *setup_tools(),
            *speed_tools(), *combat_tools(), *diagnostics_tools(), *dmm_mount_tools(), *workspace_folder_tools(), *turn_tools(), *npc_tools(), *character_finder_tools(),
            *project_tools(), *blender_bridge_tools()]
