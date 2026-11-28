"""Open an item Crimson Live Edit reports in the CDMW studio that edits it ("Pick from Game").

Every route uses the studio's ordinary entry point: Browse Archives reveals the archive path
in the live catalogue, the Mesh Editor opens that model (Morph & Refit runs inside it), the
Texture Editor opens a texture, Motion & Combat selects the weapon by name and Create
New Item starts from the item's key as its template. Nothing is written. A route that cannot
take the item says why instead of guessing.
"""

from __future__ import annotations

from typing import Callable

from cdmw.services.live_link_service import GameItem

TARGETS = ("browse", "mesh", "refit", "texture", "placement", "new_item")
TARGET_LABELS = {
    "browse": "Browse Archives",
    "mesh": "Mesh Editor",
    "refit": "Morph & Refit",
    "texture": "Texture Editor",
    "placement": "Motion & Combat",
    "new_item": "Create New Item",
}
#: The shell tool keys the routes activate.
TOOL_KEYS = {"mesh": "mesh_editor", "refit": "mesh_editor", "texture": "texture_editor",
             "placement": "placement_studio", "new_item": "new_item_studio"}
#: The shell attributes holding those tools' (lazy) tabs.
TAB_ATTRIBUTES = {"mesh_editor": "mesh_editor_tab", "texture_editor": "texture_editor_tab",
                  "placement_studio": "placement_studio_tab", "new_item_studio": "new_item_studio_tab"}


def _archive(window):
    return getattr(window, "archive", None)


def _entry(window, path: str):
    archive = _archive(window)
    find = getattr(archive, "_find_archive_entry_by_virtual_path", None)
    return find(path) if callable(find) and path else None


def _activate(window, key: str) -> None:
    activate = getattr(window, "_activate_tool_key", None)
    if callable(activate):
        activate(key)


def _when_created(window, key: str, callback: Callable[[object], None]) -> bool:
    """Run ``callback(widget)`` with the tool's widget once its lazy tab has built it."""

    tab = getattr(window, TAB_ATTRIBUTES.get(key, ""), None)
    if tab is None:
        return False
    when_created = getattr(tab, "when_created", None)
    if callable(when_created):
        when_created(callback)
    else:
        callback(tab)
    return True


def report_status(window, message: str, *, error: bool = False) -> None:
    """The shell's status line (and Compact Activity), when this window has one."""

    setter = getattr(window, "set_status_message", None)
    if callable(setter) and message:
        try:
            setter(message, error=error, source="live_link")
        except Exception:  # A status line that cannot show a message never blocks the route.
            pass


def open_item(window, target: str, item: GameItem) -> tuple[bool, str]:
    """Route ``item`` into ``target``; returns (opened, what happened in one sentence)."""

    if target not in TARGETS:
        return False, f"{target!r} is not a CDMW studio."
    path = item.archive_path
    if target == "new_item":
        if not item.item_key.isdigit():
            return False, "Live Edit did not report this item's key, so Create New Item cannot start from it."
        _activate(window, TOOL_KEYS[target])

        def prefill(widget) -> None:
            prefill_template = getattr(widget, "prefill_template", None)
            if callable(prefill_template):
                prefill_template(int(item.item_key))

        if not _when_created(window, TOOL_KEYS[target], prefill):
            return False, "Create New Item is not available in this window."
        return True, f"Create New Item starts from {item.label}."
    if target == "placement":
        _activate(window, TOOL_KEYS[target])
        name = item.name.strip()

        def select(widget) -> None:
            studio = getattr(widget, "_studio", None)
            box = getattr(studio, "_weapon_box", None)
            if box is None or not name:
                return
            for index in range(box.count()):
                if box.itemText(index).casefold() == name.casefold():
                    box.setCurrentIndex(index)
                    return

        _when_created(window, TOOL_KEYS[target], select)
        return True, f"Motion & Combat: select {item.label} once its studio has loaded."
    if not path:
        return False, ("Live Edit reports an archive path only for the item focused in its editor. "
                       "Focus the item in Live Edit, then pick it again.")
    archive = _archive(window)
    if target == "browse":
        reveal = getattr(archive, "_reveal_archive_path_in_live_catalogue", None)
        if not callable(reveal):
            return False, "Browse Archives is not available in this window."
        _activate(window, "archive_browser")
        return (bool(reveal(path)), f"Browse Archives shows {path}.")
    entry = _entry(window, path)
    if entry is None:
        reveal = getattr(archive, "_reveal_archive_path_in_live_catalogue", None)
        if callable(reveal):
            reveal(path)
        return False, f"{path} is not in the scanned archives yet. Scan in Browse Archives, then pick it again."
    if target in ("mesh", "refit"):
        open_entry = getattr(window, "_launch_archive_mesh_editor_for_entry", None) or getattr(
            window, "_open_mesh_editor_for_entry", None
        )
        if not callable(open_entry):
            return False, "The Mesh Editor is not available in this window."
        request = open_entry(entry)
        if request is False or request is None:
            return False, f"The Mesh Editor cannot open {path}."
        if target == "refit":
            return True, f"{item.label} is open in the Mesh Editor; Morph & Refit is in its side panel."
        return True, f"{item.label} is open in the Mesh Editor."
    if target == "texture":
        if str(path).casefold().endswith(".dds"):
            opener = getattr(getattr(window, "textures", None), "_open_archive_entry_in_texture_editor", None)
            if callable(opener):
                opener(entry)
                return True, f"{path} is open in the Texture Editor."
        reveal = getattr(archive, "_reveal_archive_path_in_live_catalogue", None)
        if callable(reveal):
            _activate(window, "archive_browser")
            reveal(path)
        return True, (f"{item.label} is a model. Browse Archives shows it; pick one of its textures there and "
                      "choose Open in Texture Editor.")
    return False, f"{target!r} is not a CDMW studio."


__all__ = ["TARGETS", "TARGET_LABELS", "TOOL_KEYS", "open_item", "report_status"]
