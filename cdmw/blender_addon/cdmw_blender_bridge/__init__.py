"""CDMW Bridge: the Blender side of CDMW's two-way Blender Bridge.

Blender loads this as an extension (`blender_manifest.toml`). CDMW imports
only `core/` from it; importing this package outside Blender stays harmless
because `bpy` is imported inside `register()`.
"""

from __future__ import annotations

from .core.protocol import ADDON_VERSION


def register() -> None:
    from . import ui

    ui.register()


def unregister() -> None:
    from . import ui

    ui.unregister()


__all__ = ["ADDON_VERSION", "register", "unregister"]
