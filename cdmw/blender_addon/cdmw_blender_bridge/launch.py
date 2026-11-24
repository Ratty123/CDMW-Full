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

    if hasattr(bpy.types, "CDMW_PT_bridge"):
        for name, module in list(sys.modules.items()):
            if name.endswith("cdmw_blender_bridge") and hasattr(module, "register"):
                return module
    here = Path(__file__).resolve().parent
    if str(here.parent) not in sys.path:
        sys.path.insert(0, str(here.parent))
    import cdmw_blender_bridge

    if not hasattr(bpy.types, "CDMW_PT_bridge"):
        cdmw_blender_bridge.register()
    return cdmw_blender_bridge


def main() -> None:
    values = _arguments()
    module = _bridge_module()
    link, link_id = values.get("--cdmw-link"), values.get("--cdmw-link-id")
    if link and link_id:
        from importlib import import_module

        session = import_module(module.__name__ + ".session")
        session.open_link(link, link_id)
        ui = import_module(module.__name__ + ".ui")
        ui.ensure_timer()
        ui.remember_workspace(Path(link).parent)


main()
