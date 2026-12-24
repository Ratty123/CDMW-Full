"""Read-only AI tools for `.cdmwproj` projects, the DMM Conflict Inspector and Patch Health (plan #6 M3).

- `mods.project_list`: the project workspaces this PC knows and the Drafts & Mods project
  tags that are not workspaces yet;
- `mods.project_inspect`: one project's components, presets and build witness, and on
  request the unified build's plan (what each file would come from; nothing is written);
- `mods.dmm_conflict_scan`: the Conflict Inspector's Layer 1 and Layer 2 over DMM's
  loadout, optionally with a project as a Pre-Send Dry-Run;
- `mods.dmm_patch_health_audit`: every project and DMM mod in its Patch Health tier.

Every tool only reads: DMM's folder, the game, the mods and the projects are never
written, and the batch rebase stays in Mod Management where the user reviews it.
"""

from __future__ import annotations

from pathlib import Path

from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, ToolError
from cdmw.mcp.names import READ
from cdmw.mcp.rail_actions import BOOL, PATH, TEXT, tool, window
from cdmw.mcp.tools import ON_WORKER

_LIMIT = {"type": "integer", "minimum": 1, "maximum": 1000}
_START = {"type": "integer", "minimum": 0}


def _draft_root(call) -> Path:
    def read():
        getter = getattr(window(call), "_mesh_saved_work_root", None)
        if not callable(getter):
            raise ToolError(NOT_FOUND, "Drafts & Mods is unavailable.")
        return Path(getter())

    return call.context.ui_call(read)


def _dmm_folder(call) -> str:
    """The DMM folder chosen in CDMW, or else the one found in DMM's usual places."""

    from cdmw.services.dmm_send import DMM_FOLDER_SETTING, find_dmm

    def read():
        settings = getattr(window(call), "settings", None)
        return str(settings.value(DMM_FOLDER_SETTING, "") or "") if settings is not None else ""

    try:
        saved = call.context.ui_call(read)
    except ToolError:
        saved = ""
    found = find_dmm(saved)
    return str(found) if found else saved


def _game(call) -> str:
    folder = call.context.game_folder()
    return str(folder) if folder else ""


# --------------------------------------------------------------------------- projects


def _project_list(call):
    from cdmw.services.cdmwproj_service import list_workspaces
    from cdmw.services.mesh_saved_work_service import _read_projects

    root = _draft_root(call)
    workspaces = list_workspaces(root)
    linked = {item.project_id for item in workspaces}
    tags = [{"id": str(record.get("id")), "name": str(record.get("name") or ""),
             "workspace_id": str(record.get("workspace_id") or "")}
            for record in _read_projects(root)]
    return {"experimental": True,
            "workspaces": [{"id": item.project_id, "name": item.name, "folder": str(item.folder),
                            "available": item.available} for item in workspaces],
            "tags_without_workspace": [tag for tag in tags if tag["workspace_id"] not in linked
                                       or not tag["workspace_id"]]}


def _resolve_project(call) -> Path:
    from cdmw.services.cdmwproj_service import is_project_dir, list_workspaces

    folder = str(call.arguments.get("folder") or "")
    project_id = str(call.arguments.get("project_id") or "")
    if folder:
        path = Path(folder)
        if not is_project_dir(path):
            raise ToolError(NOT_FOUND, f"{folder} holds no cdmwproj.json.")
        return path
    if project_id:
        for item in list_workspaces(_draft_root(call)):
            if item.project_id == project_id and item.available:
                return item.folder
        raise ToolError(NOT_FOUND, f"No project workspace has the id {project_id!r}; use mods.project_list.")
    raise ToolError(INVALID_ARGUMENTS, "Name the project with 'folder' or 'project_id'.")


def _project_inspect(call):
    from cdmw.domain.projects.project_schema import selected_components
    from cdmw.services.cdmwproj_service import component_root, open_project

    folder = _resolve_project(call)
    project = open_project(folder)
    included = {item.id for item in selected_components(project)}
    components = []
    for item in sorted(project.components, key=lambda entry: (entry.order, entry.id)):
        try:
            root = component_root(folder, item)
            present = root is not None and root.exists()
        except ValueError:
            present = False
        components.append({"id": item.id, "kind": item.kind, "title": item.title, "stage": item.info.stage,
                           "enabled": item.enabled, "in_build": item.id in included, "order": item.order,
                           "source": item.source.type, "files_present": present, "buildable": item.info.buildable})
    result = {"experimental": True, "folder": str(folder), "id": project.id, "name": project.name,
              "mod_title": project.build_title, "active_preset": project.active_preset,
              "presets": [{"name": preset.name, "components": list(preset.components)} for preset in project.presets],
              "priority_winners": dict(project.priority_winners), "components": components,
              "witness": {"target_game": dict(project.witness.target_game), "files": len(project.witness.files),
                          "built_at": project.witness.built_at}}
    if call.arguments.get("plan"):
        from cdmw.services.cdmwproj_build import default_build_context, plan_build

        plan = plan_build(folder, project, default_build_context(_game(call) or None))
        result["plan"] = {"blocked": plan.blocked, "problems": list(plan.problems()), "notes": list(plan.notes()),
                          "files": len(plan.composition.files),
                          "decisions": [{"path": item.path, "outcome": item.outcome, "owners": list(item.owners),
                                         "winner": item.winner, "detail": item.detail}
                                        for item in plan.composition.decisions[:1000]]}
    return result


# --------------------------------------------------------------------------- the loadout


def _conflict_scan(call):
    from cdmw.services.cdmwproj_build import ArchiveGameReader, default_build_context
    from cdmw.services.dmm_conflict_service import (
        analyze_semantics, conflict_report, project_dry_run, scan_conflicts,
    )
    from cdmw.services.dmm_inventory_service import read_dmm_inventory

    args = call.arguments
    game = _game(call)
    include = bool(args.get("include_disabled"))
    inventory = read_dmm_inventory(game or None, dmm_folder=_dmm_folder(call), include_disabled=include)
    dry = None
    if args.get("project_folder"):
        dry = project_dry_run(Path(args["project_folder"]), default_build_context(game or None))
    scan = scan_conflicts(inventory, dry_run=dry, include_disabled=include)
    semantics = None
    if args.get("semantics", True):
        semantics = analyze_semantics(scan, read_game=ArchiveGameReader(game) if game else None,
                                      deep=bool(args.get("deep")))
    contains = str(args.get("path_contains") or "").replace("\\", "/").casefold()
    rows = [item for item in scan.conflicts if contains in item.path]
    start, limit = args.get("start", 0), args.get("limit", 200)
    result = {
        "experimental": True, "read_only": True, "banners": list(scan.banners),
        "mounted": bool(inventory.mount is not None and not inventory.mount_problem),
        "mods": [{"key": mod.key, "name": mod.name, "enabled": mod.enabled, "order": mod.order,
                  "files": len(mod.files), "written_by_cdmw": mod.written_by_cdmw} for mod in inventory.mods],
        "matching": len(rows), "start": start,
        "conflicts": [{"path": item.path, "kind": item.kind, "basis": item.basis,
                       "winner": item.winner.name if item.winner else None,
                       "losers": [{"name": loser.name, "enabled": loser.enabled} for loser in item.losers]}
                      for item in rows[start:start + limit]],
        "siblings": [{"package": item.package, "members": list(item.members), "reason": item.reason}
                     for item in scan.siblings],
        "dmm_steps": list(scan.guidance()),
        "dry_run": None if dry is None else {"title": dry.title, "files": len(dry.files), "blocked": list(dry.blocked)},
    }
    if semantics is not None:
        result["findings"] = [{"path": item.path, "kind": item.kind, "severity": item.severity,
                               "message": item.message, "mods": list(item.mods), "handoff": item.handoff}
                              for item in semantics.findings[:1000]]
    if args.get("report"):
        result["report"] = conflict_report(scan, semantics)
    return result


def _health_audit(call):
    from cdmw.services.cdmwproj_service import list_workspaces
    from cdmw.services.dmm_inventory_service import read_dmm_inventory
    from cdmw.services.patch_health_service import audit_loadout, health_context, health_report

    game = _game(call)
    context = health_context(game or None)
    projects = []
    if call.arguments.get("include_projects", True):
        projects = [item.folder for item in list_workspaces(_draft_root(call)) if item.available]
    inventory = None
    if call.arguments.get("include_mods", True):
        inventory = read_dmm_inventory(game or None, dmm_folder=_dmm_folder(call))
    audit = audit_loadout(context, inventory=inventory, project_dirs=projects)
    result = {"experimental": True, "read_only": True, "banners": list(audit.banners),
              "game_build": str(audit.identity.get("build") or ""), "counts": audit.counts(),
              "verdicts": [{"key": item.key, "name": item.name, "kind": item.subject_kind, "tier": item.tier,
                            "label": item.label, "reasons": list(item.reasons), "heuristics": list(item.heuristics),
                            "rebasable": item.rebasable} for item in audit.verdicts]}
    if call.arguments.get("report"):
        result["report"] = health_report(audit, game_root=game)
    return result


def project_tools():
    return [
        tool("mods.project_list", READ,
             "Experimental, read-only: the .cdmwproj project workspaces this PC knows (folder, id, whether the "
             "folder is still there) and the Drafts & Mods project tags not upgraded to a workspace yet.",
             "ui:ProjectWorkspacePanel", _project_list, {}, runs_on=ON_WORKER),
        tool("mods.project_inspect", READ,
             "Experimental, read-only: one .cdmwproj project's components (kind, build stage, enabled, in the "
             "active preset, adopted or linked, files present), presets, priority winners and build witness. "
             "With plan=true it also plans the unified build on the installed game: what each file comes from, "
             "what is merged, kept once, won by priority or blocked. Nothing is written.",
             "ui:ProjectWorkspacePanel.plan", _project_inspect,
             {"folder": PATH, "project_id": TEXT, "plan": BOOL}, runs_on=ON_WORKER),
        tool("mods.dmm_conflict_scan", READ,
             "Experimental, read-only: Mod Management's Conflict Inspector over DMM's loadout. Every game file "
             "two or more mods write, the winner DMM's manifest serves (or the one its load order predicts), "
             "shadowed losers, files DMM merges, identical copies, pick-one sibling mistakes, DMM steps to fix "
             "them, and (semantics, default true) record-level merge checks, split mesh/material/texture sets, "
             "singletons, DLC-layer shadowing and audio notices. project_folder adds a .cdmwproj as a Pre-Send "
             "Dry-Run; report=true adds the sanitized Conflict Report. DMM's files are never changed.",
             "ui:ConflictInspectorPage", _conflict_scan,
             {"include_disabled": BOOL, "deep": BOOL, "semantics": BOOL, "project_folder": PATH,
              "path_contains": TEXT, "start": _START, "limit": _LIMIT, "report": BOOL}, runs_on=ON_WORKER),
        tool("mods.dmm_patch_health_audit", READ,
             "Experimental, read-only: Patch Health for every .cdmwproj project and DMM mod against the installed "
             "game build: Verified Healthy, Auto-Rebasable, Stale / Review Needed, Incompatible, or Unverified "
             "Third-Party (mods CDMW did not write, with labelled heuristics; never verified). report=true adds "
             "the sanitized Patch Health Report. The rebase itself stays a reviewed step in Mod Management.",
             "ui:PatchHealthPage", _health_audit,
             {"include_projects": BOOL, "include_mods": BOOL, "report": BOOL}, runs_on=ON_WORKER),
    ]


__all__ = ["project_tools"]
