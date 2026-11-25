"""Where the three Speed & Prefabs pages live since the tab was dissolved (2026-11).

* Animation speed: Motion & Combat > Moves & Speed > Speed (`placement_studio`).
* Prefabs: a page of Prefabs & World (`prefabs_world`).
* Game tables: a page of Game Tables (`game_tables`).

One `SpeedPrefabsWorkspace` still owns the three pages and their state. It is built by the
Archive Browser on first use and kept in the shell's hidden `speed_prefabs_tab` holder, which
is not on the rail and not in the tool stack. `speed_prefabs` stays a valid key for the AI
tools (`cdmw/mcp/speed_tools.py`, `tables.editor_*` with where "speed_prefabs"), Live Link
and `_activate_tool_key`: each resolves the workspace here and is routed to the tab that
shows the page it asked for.

A host shows a page through `HostedPageSlot`, which asks for the page the first time it is
shown, so opening Prefabs & World or Game Tables builds the workspace's widgets but reads no
action chart, and opening Motion & Combat reads nothing until Speed is shown.
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtWidgets import QVBoxLayout, QWidget

SPEED_TOOL_KEY = "speed_prefabs"
#: page -> the tool key of the tab that shows it.
PAGE_HOSTS = {"animation": "placement_studio", "prefabs": "prefabs_world", "tables": "game_tables"}
#: Tool keys no longer on the rail, resolved through a shell attribute instead.
HIDDEN_TOOL_ATTRS = {SPEED_TOOL_KEY: "speed_prefabs_tab"}


class HostedPageSlot(QWidget):
    """A page placeholder that is filled from ``provider()`` the first time it is shown."""

    def __init__(self, provider: Callable[[], Optional[QWidget]], *,
                 on_shown: Optional[Callable[[], None]] = None, object_name: str = "",
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        if object_name:
            self.setObjectName(object_name)
        self._provider = provider
        self._on_shown = on_shown
        self._page: Optional[QWidget] = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

    @property
    def page(self) -> Optional[QWidget]:
        return self._page

    def fill(self) -> Optional[QWidget]:
        if self._page is None:
            page = self._provider()
            if page is not None:
                self._page = page
                self.layout().addWidget(page, 1)
                page.show()
        return self._page

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self.fill()
        if self._on_shown is not None:
            self._on_shown()


def hidden_tool_widget(shell: object, key: str) -> Optional[QWidget]:
    """The holder of a tool that is reachable by key but not on the rail, or None."""

    attribute = HIDDEN_TOOL_ATTRS.get(str(key or ""))
    return getattr(shell, attribute, None) if attribute else None


def speed_workspace_of(shell: object, *, create: bool = True):
    """The Speed workspace: a registered `speed_prefabs` tool (older shells, tests) or the hidden holder."""

    from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

    widget = (getattr(shell, "_tool_widgets_by_key", None) or {}).get(SPEED_TOOL_KEY)
    if widget is None:
        widget = hidden_tool_widget(shell, SPEED_TOOL_KEY)
    if widget is None:
        return None
    if isinstance(widget, LazyToolTab):
        return widget.ensure_widget() if create else widget.widget_if_created()
    return widget


def show_speed_host(shell: object, page: str = "") -> None:
    """Show the tab hosting ``page`` (default: the page the workspace last showed)."""

    workspace = speed_workspace_of(shell, create=False)
    if workspace is not None and not page and not workspace.shown_page:
        # Nothing shown yet: the AI tools activate the key first and then name a page in the
        # same call. Showing Animation speed now would build Motion & Combat's rig and read
        # every set before the call reaches Prefabs or Game tables, so wait one turn.
        from PySide6.QtCore import QTimer
        from shiboken6 import isValid

        def fallback() -> None:
            if isValid(workspace) and not workspace.shown_page:
                workspace.show_page("animation")

        QTimer.singleShot(0, fallback)
        return
    if not page:
        page = workspace.shown_page if workspace is not None else "animation"
    if workspace is not None:
        workspace.show_page(page)  # its router activates the host and the page inside it
        return
    route_speed_page(shell, page)


def route_speed_page(shell: object, page: str) -> None:
    """Activate the host tab of ``page`` and open the page inside it once the tab exists."""

    from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

    key = PAGE_HOSTS.get(page, PAGE_HOSTS["animation"])
    activate = getattr(shell, "_activate_tool_key", None)
    if callable(activate):
        activate(key)
    container = (getattr(shell, "_tool_widgets_by_key", None) or {}).get(key)
    if container is None:
        return

    def open_page(tool: QWidget) -> None:
        if page == "animation":
            opener = getattr(tool, "show_speed_page", None)
            if callable(opener):
                opener()
        else:
            opener = getattr(tool, "show_page", None)
            if callable(opener):
                opener(SPEED_HOST_PAGES[page])

    if isinstance(container, LazyToolTab):
        container.when_created(open_page)
        container.request_widget()
    else:
        open_page(container)


#: The page key each host uses for the Speed workspace's page.
SPEED_HOST_PAGES = {"prefabs": "speed_prefabs", "tables": "speed_tables"}


__all__ = [
    "HIDDEN_TOOL_ATTRS",
    "HostedPageSlot",
    "PAGE_HOSTS",
    "SPEED_HOST_PAGES",
    "SPEED_TOOL_KEY",
    "hidden_tool_widget",
    "route_speed_page",
    "show_speed_host",
    "speed_workspace_of",
]
