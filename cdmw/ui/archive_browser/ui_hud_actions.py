"""Browse Archives jumps into the UI & HUD Studio: the right-click entry and a palette command.

A UI stylesheet, layout (`.uibinary`, `.html`, `.thtml`), interface font, animated
cursor or sprite atlas definition opens the studio on the page that owns it. The
command `browse.ui_hud_studio` makes the studio reachable from the Command Palette,
`app.run_command` and the AI connection tools. Both only switch tabs; nothing is read
or written here.
"""

from __future__ import annotations

from typing import Callable, Optional

COMMAND_ID = "browse.ui_hud_studio"
COMMAND_LABEL = "UI & HUD Studio (Experimental)..."
TOOL_KEY = "ui_hud_studio"


def is_ui_hud_path(path: str) -> bool:
    path = str(path or "").replace("\\", "/").strip("/").lower()
    if path.startswith("ui/xml/") and path.endswith((".css", ".html", ".thtml")):
        return True
    if path.startswith("ui/xml/texture/") and path.endswith(".xml"):
        return True
    if path.startswith("ui/bin__/") and path.endswith(".uibinary"):
        return True
    if path.startswith("ui/fonts/") and path.endswith((".ttf", ".otf")) and path.count("/") == 2:
        return True
    return path.startswith("ui/") and path.endswith(".ani")


def open_ui_hud_studio(shell, path: str = "") -> bool:
    """Show the studio tab (building it if needed), on `path`'s page when one is given."""

    container = getattr(shell, "ui_hud_studio_tab", None)
    activate = getattr(shell, "_activate_tool_key", None)
    if container is None or not callable(activate):
        return False
    activate(TOOL_KEY)

    def _show(workspace) -> None:
        focus = getattr(workspace, "focus_game_path", None)
        if path and callable(focus):
            focus(path)

    when_created = getattr(container, "when_created", None)
    if callable(when_created):
        when_created(_show)
    else:
        _show(container)
    return True


def install_ui_hud_command(browser) -> Optional[object]:
    from cdmw.mcp.names import READ
    from cdmw.ui.commands.registry import Command, command_registry

    registry = command_registry()
    if registry is None:
        return None

    def reason() -> str:
        root = getattr(browser, "_action_chart_root", None)
        return "" if (callable(root) and root()) else "Set the game folder in Archive Browser first."

    registry.register(Command(COMMAND_ID, COMMAND_LABEL, "browse", lambda: open_ui_hud_studio(browser.shell), reason,
                              keywords=("hud", "ui", "css", "font", "cursor", "minimap", "ultrawide", "uibinary"),
                              effect=READ),
                      replace=True)
    return registry


def add_ui_hud_menu_action(menu, icon, entry, shell, add_section: Callable[[str, str], None]) -> None:
    """The right-click entry for one archive file (called by the Browse Archives menu)."""

    path = str(getattr(entry, "path", "") or "")
    if not is_ui_hud_path(path):
        return
    add_section("data", "UI & HUD")
    action = menu.addAction(icon, "Open in UI & HUD Studio (Experimental)...")
    action.setToolTip("Edit this HUD file as safe stylesheet or layout changes and export a DMM mod.")
    action.triggered.connect(lambda _checked=False, target=path: open_ui_hud_studio(shell, target))


__all__ = ["COMMAND_ID", "COMMAND_LABEL", "add_ui_hud_menu_action", "install_ui_hud_command", "is_ui_hud_path",
           "open_ui_hud_studio"]
