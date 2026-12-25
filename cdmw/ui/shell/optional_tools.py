"""Tools that stay out of the navigation until Settings > General shows them.

Nothing leads to a page without an entry: a button in another tool, the command list
or an AI app can still open such a tool, and its entry then stays until CDMW closes.
"""

from __future__ import annotations

#: The tool's key, and the setting that lists it (off by default).
OPTIONAL_TOOL_SETTINGS = {
    "research": "preferences/show_asset_research",
}


def setting_lists_tool(settings, key: str) -> bool:
    setting = OPTIONAL_TOOL_SETTINGS.get(key)
    if setting is None:
        return True
    return str(settings.value(setting, False)).strip().lower() in {"1", "true", "yes", "on"}


def tool_is_listed(shell, key: str) -> bool:
    """Whether the navigation and the Window menu show ``key``."""

    if key not in OPTIONAL_TOOL_SETTINGS or setting_lists_tool(shell.settings, key):
        return True
    return key in getattr(shell, "_optional_tools_opened", ()) or key in getattr(shell, "_detached_tool_windows", {})


def refresh_listed_tools(shell) -> None:
    """Show or hide the entries of the optional tools, as their setting says now."""

    workspace = getattr(shell, "compact_workspace", None)
    actions = getattr(shell, "_tool_window_actions", {})
    for key in OPTIONAL_TOOL_SETTINGS:
        listed = tool_is_listed(shell, key)
        if workspace is not None:
            workspace.rail.set_tool_listed(key, listed)
        if key in actions:
            actions[key].setVisible(listed)
    classic = getattr(shell, "classic_navigation", None)
    if classic is not None and classic.tools.count():
        classic.refresh_labels()


def list_opened_tool(shell, key: str) -> None:
    """``key`` was opened: its entry stays in the navigation until CDMW closes."""

    if key not in OPTIONAL_TOOL_SETTINGS or tool_is_listed(shell, key):
        return
    opened = getattr(shell, "_optional_tools_opened", None)
    if opened is None:
        opened = shell._optional_tools_opened = set()
    opened.add(key)
    refresh_listed_tools(shell)


def optional_tool_setting_changed(shell) -> None:
    """The switch in Settings was used: from now on only it decides."""

    shell._optional_tools_opened = set()
    refresh_listed_tools(shell)


__all__ = [
    "OPTIONAL_TOOL_SETTINGS",
    "list_opened_tool",
    "optional_tool_setting_changed",
    "refresh_listed_tools",
    "setting_lists_tool",
    "tool_is_listed",
]
