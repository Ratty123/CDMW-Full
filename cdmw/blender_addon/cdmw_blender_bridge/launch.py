"""Entry point CDMW passes to Blender: `blender --python launch.py -- --cdmw-link <folder> --cdmw-link-id <id>`.

Uses the installed CDMW Bridge extension when it is enabled; otherwise
registers this staged copy for this Blender run only. Never changes the
user's Blender preferences.
"""

import sys
from pathlib import Path


def _arguments() -> dict:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    values = {}
    for flag in ("--cdmw-link", "--cdmw-link-id"):
        if flag in argv and argv.index(flag) + 1 < len(argv):
            values[flag] = argv[argv.index(flag) + 1]
    return values


def _bridge_module():
    import bpy

    here = Path(__file__).resolve().parent
    has_v3 = (
        hasattr(bpy.types, "CDMW_PT_bridge")
        and hasattr(bpy.types, "CDMW_PT_import")
        and hasattr(bpy.types, "CDMW_PT_rig")
        and hasattr(bpy.types, "CDMW_PT_export")
        and hasattr(bpy.types, "CDMW_OT_import_popup")
    )
    if has_v3:
        for name, module in list(sys.modules.items()):
            if name.endswith("cdmw_blender_bridge") and getattr(module, "ADDON_VERSION", "") == "3.0.0":
                return module
    if hasattr(bpy.types, "CDMW_PT_bridge"):
        # Replace an older installed extension copy for this session so staged v3 UI is active.
        for name, module in list(sys.modules.items()):
            if name.endswith("cdmw_blender_bridge") and hasattr(module, "unregister"):
                try:
                    module.unregister()
                except Exception:  # noqa: BLE001
                    pass
        for name in list(sys.modules):
            if name == "cdmw_blender_bridge" or name.startswith("cdmw_blender_bridge.") or name.endswith(".cdmw_blender_bridge"):
                sys.modules.pop(name, None)

    if str(here.parent) not in sys.path:
        sys.path.insert(0, str(here.parent))
    import cdmw_blender_bridge

    if not hasattr(bpy.types, "CDMW_PT_bridge"):
        cdmw_blender_bridge.register()
    return cdmw_blender_bridge


def _reveal_sidebar() -> float | None:
    import bpy

    try:
        wm = getattr(bpy.context, "window_manager", None)
        for window in getattr(wm, "windows", ()) or ():
            screen = getattr(window, "screen", None)
            for area in getattr(screen, "areas", ()) or ():
                if getattr(area, "type", "") == "VIEW_3D":
                    for space in getattr(area, "spaces", ()) or ():
                        if getattr(space, "type", "") == "VIEW_3D" and hasattr(space, "show_region_ui"):
                            space.show_region_ui = True
    except Exception:  # noqa: BLE001
        pass
    return None


def main() -> None:
    import bpy

    values = _arguments()
    module = _bridge_module()
    link, link_id = values.get("--cdmw-link"), values.get("--cdmw-link-id")
    if link and link_id:
        from importlib import import_module

        session = import_module(module.__name__ + ".session")
        session.open_link(link, link_id)
        ui = import_module(module.__name__ + ".ui")
        ui.remember_workspace(Path(link).parent)
        ui.ensure_timer()
    if not getattr(bpy.app, "background", False):
        try:
            bpy.app.timers.register(_reveal_sidebar, first_interval=0.5)
        except Exception:  # noqa: BLE001
            pass


main()
