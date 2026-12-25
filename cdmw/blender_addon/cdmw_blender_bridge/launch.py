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


def _staged_version(here: Path) -> str:
    import re

    manifest = here / "blender_manifest.toml"
    try:
        text = manifest.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else ""


def _addon_py_digest(folder: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    if not folder.is_dir():
        return ""
    for path in sorted(folder.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            rel = path.relative_to(folder).as_posix()
            digest.update(rel.encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
        except OSError:
            continue
    return digest.hexdigest()


def _bridge_module():
    import bpy

    here = Path(__file__).resolve().parent
    expected_version = _staged_version(here)
    expected_digest = _addon_py_digest(here)
    has_v3 = (
        hasattr(bpy.types, "CDMW_PT_bridge")
        and hasattr(bpy.types, "CDMW_PT_fit")
        and hasattr(bpy.types, "CDMW_PT_rig")
        and hasattr(bpy.types, "CDMW_PT_textures")
        and hasattr(bpy.types, "CDMW_OT_bridge_import_popup")
    )
    if has_v3 and expected_version:
        for name, module in list(sys.modules.items()):
            if (name == "cdmw_blender_bridge" or name.endswith(".cdmw_blender_bridge")) and getattr(module, "ADDON_VERSION", "") == expected_version:
                mod_file = getattr(module, "__file__", "") or ""
                if mod_file and _addon_py_digest(Path(mod_file).resolve().parent) == expected_digest:
                    return module
    if hasattr(bpy.types, "CDMW_PT_bridge"):
        # Replace an older or stale installed extension copy for this session so staged UI is active.
        for name, module in list(sys.modules.items()):
            if (name == "cdmw_blender_bridge" or name.endswith(".cdmw_blender_bridge")) and hasattr(module, "unregister"):
                try:
                    module.unregister()
                except Exception:  # noqa: BLE001
                    pass
    for name in list(sys.modules):
        if (
            name == "cdmw_blender_bridge"
            or name.startswith("cdmw_blender_bridge.")
            or name.endswith(".cdmw_blender_bridge")
            or ".cdmw_blender_bridge." in name
        ):
            sys.modules.pop(name, None)

    parent_str = str(here.parent)
    if parent_str in sys.path:
        sys.path.remove(parent_str)
    sys.path.insert(0, parent_str)
    import cdmw_blender_bridge

    if not hasattr(bpy.types, "CDMW_PT_bridge"):
        cdmw_blender_bridge.register()
    return cdmw_blender_bridge


def _reveal_sidebar() -> float | None:
    import bpy

    try:
        wms = list(getattr(bpy.data, "window_managers", ()) or ())
        ctx_wm = getattr(bpy.context, "window_manager", None)
        if ctx_wm is not None and ctx_wm not in wms:
            wms.append(ctx_wm)
        for wm in wms:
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
        ui.ensure_timer(first_interval=0.01)
    if not getattr(bpy.app, "background", False):
        try:
            bpy.app.timers.register(_reveal_sidebar, first_interval=0.5)
        except Exception:  # noqa: BLE001
            pass


main()
