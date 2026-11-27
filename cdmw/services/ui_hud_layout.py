"""Layout (`.uibinary`) reading and patching for the UI & HUD Studio.

`patch_layout` is the only route from `LayoutEdit`s to bytes. It refuses unless the
shipped file re-encodes byte-identically (so every byte it does not edit is
reproduced), applies the edits to the decoded tree, encodes, decodes the result
again and checks every edited field reads back. `build_layout_files` is the
`dom_builder` the exporter calls; it reads the current game files through the UI
index, so a rebuild after a patch uses the patched layouts and refuses edits whose
element moved.

Everything here is read-only against the game: it reads archive entries through the
index and returns bytes for the exporter to write into a new mod folder.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional

from cdmw.core.uibinary_codec import (
    ACTION_KINDS,
    NODE_KINDS,
    UiBinaryDocument,
    UiBinaryError,
    decode_uibinary,
    encode_uibinary,
    iter_nodes,
)
from cdmw.domain.ui_hud.layout_edits import (
    LayoutEdit,
    LayoutOutcome,
    apply_layout_edits,
    current_value,
    node_at,
    node_label,
)

__all__ = [
    "LayoutPatchError",
    "LayoutRow",
    "build_layout_files",
    "companion_component_path",
    "layout_rows",
    "load_layout",
    "patch_html_inline_style",
    "patch_layout",
    "patch_layout_combined",
]


class LayoutPatchError(ValueError):
    """The layout edits cannot be written safely; nothing was produced."""


def load_layout(data: bytes) -> UiBinaryDocument:
    """Decode a shipped layout and prove it re-encodes to the same bytes."""

    document = decode_uibinary(data)
    if encode_uibinary(document) != bytes(data):
        raise UiBinaryError("CDMW cannot reproduce this layout byte for byte, so it will not edit it")
    return document


def patch_layout(data: bytes, edits: Iterable[LayoutEdit]) -> tuple[bytes, list[LayoutOutcome]]:
    patched, outcomes, _report = patch_layout_combined(data, edits, ())
    return patched, outcomes


def patch_layout_combined(
    data: bytes,
    edits: Iterable[LayoutEdit],
    style_edits=(),
) -> tuple[bytes, list[LayoutOutcome], object]:
    """Patch DOM `edits` and/or inline `<style>` `style_edits` in one fail-closed pass."""

    from cdmw.core.ui_css_patch import UiCssError, apply_css_text_edits

    edits = list(edits)
    style_edits = list(style_edits)
    try:
        document = load_layout(data)
    except UiBinaryError as exc:
        raise LayoutPatchError(str(exc)) from exc
    outcomes: list[LayoutOutcome] = []
    if edits:
        outcomes = apply_layout_edits(document.data, edits)
        problems = [outcome for outcome in outcomes if outcome.status in ("conflict", "missing")]
        if problems:
            raise LayoutPatchError(
                "; ".join(f"{outcome.edit.describe_target()}: {outcome.note}" for outcome in problems)
            )
    report = None
    if style_edits:
        if not document.dialect.endswith("3840"):
            raise LayoutPatchError("this pre-2.06 .uibinary dialect has no inline <style> section")
        inline_text = str(document.data.get("inline_style") or "")
        try:
            patched_css, report = apply_css_text_edits(inline_text, style_edits)
        except UiCssError as exc:
            raise LayoutPatchError(f"inline <style>: {exc}") from exc
        document.data["inline_style"] = patched_css
    try:
        patched = encode_uibinary(document)
        check = decode_uibinary(patched)
    except UiBinaryError as exc:
        raise LayoutPatchError(f"the edited layout does not encode: {exc}") from exc
    for edit in edits:
        node = node_at(check.data, edit.path)
        if node is None or current_value(node, edit.op, edit.key) != (
                tuple(edit.value) if edit.op == "classes" else edit.value):
            raise LayoutPatchError(f"{edit.describe_target()}: the edit did not read back from the written layout")
    return patched, outcomes, report


def companion_component_path(layout_path: str) -> str:
    """Map `ui/bin__/foo_game.uibinary` -> `ui/bin__/foo_component_game.uibinary` (or '' if not a _game layout)."""

    clean = str(layout_path or "").replace("\\", "/").strip().lower()
    if clean.endswith("_game.uibinary") and not clean.endswith("_component_game.uibinary"):
        return clean[: -len("_game.uibinary")] + "_component_game.uibinary"
    return ""


def patch_html_inline_style(html_bytes: bytes, style_edits) -> bytes:
    """Replace the first `<style>...</style>` block inside an `.html`/`.thtml` file losslessly."""

    import re
    from cdmw.core.ui_css_patch import UiCssError, apply_css_text_edits, decode_css, encode_css

    text = decode_css(html_bytes)
    match = re.search(r"(<style\b[^>]*>)(.*?)(</style>)", text, flags=re.I | re.S)
    if match is None:
        nl = "\r\n" if "\r\n" in text else "\n"
        patched_css, _report = apply_css_text_edits("", list(style_edits))
        insert = f"{nl}\t<style>{nl}{patched_css}{nl}\t</style>{nl}"
        head_end = re.search(r"</head>|<body\b|</html>", text, flags=re.I)
        if head_end is not None:
            pos = head_end.start()
            return encode_css(text[:pos] + insert + text[pos:])
        return encode_css(text + insert)
    patched_css, _report = apply_css_text_edits(match.group(2), list(style_edits))
    return encode_css(text[: match.start(2)] + patched_css + text[match.end(2) :])


def build_layout_files(recipe, index, *, stop_event: Optional[threading.Event] = None) -> dict[str, bytes]:
    """The exporter's `dom_builder`: each layout the recipe edits, patched on the current file."""

    grouped: dict[str, list[LayoutEdit]] = {}
    for edit in recipe.dom:
        grouped.setdefault(edit.file, []).append(edit)
    files: dict[str, bytes] = {}
    for path, edits in grouped.items():
        if stop_event is not None and stop_event.is_set():
            raise LayoutPatchError("cancelled")
        if not index.has(path):
            raise LayoutPatchError(f"{path} is not in the game archives")
        shipped = index.read(path)
        try:
            patched, _outcomes = patch_layout(shipped, edits)
        except LayoutPatchError as exc:
            raise LayoutPatchError(f"{path}: {exc}") from exc
        if patched != shipped:
            files[path] = patched
    return files


# ------------------------------------------------------------------------- display


@dataclass(frozen=True, slots=True)
class LayoutRow:
    path: tuple
    depth: int
    label: str
    kind: str
    classes: tuple
    attributes: tuple
    texts: tuple
    events: tuple = ()
    editable: bool = True
    note: str = ""


def _event_summary(events) -> tuple:
    out = []
    for event in events or ():
        if event is None:
            continue
        kinds = [ACTION_KINDS.get(action["kind"], str(action["kind"])) for action in event["actions"] if action]
        out.append(f"{event['type']}: " + (", ".join(kinds) if kinds else "no actions"))
    return tuple(out)


def layout_rows(document: UiBinaryDocument) -> list[LayoutRow]:
    """One display row per element node, in tree order (the Layouts page and MCP read these)."""

    rows = []
    for path, node in iter_nodes(document):
        # A component's own children are its top level, like the root element.
        depth = len(path) - (1 if path[0] == "root" else 3)
        kind = NODE_KINDS.get(node["kind"], str(node["kind"]))
        override = node["kind"] == 9 or node.get("override") is not None
        rows.append(LayoutRow(
            path, depth, node_label(node), kind, tuple(node.get("classes") or ()),
            tuple(tuple(pair) for pair in node.get("attributes") or ()), tuple(node.get("texts") or ()),
            _event_summary(node.get("events")), not override,
            "override record: kept exactly as shipped" if override else "",
        ))
    return rows


@dataclass
class LayoutSummary:
    source_path: str
    dialect: str
    nodes: int
    components: list = field(default_factory=list)
    stylesheets: list = field(default_factory=list)


def summarize(document: UiBinaryDocument) -> LayoutSummary:
    return LayoutSummary(document.source_path, document.dialect, sum(1 for _ in iter_nodes(document)),
                         [component["name"] for component in document.components],
                         list(document.data.get("stylesheets") or ()))


def edits_by_path(edits: Iterable[LayoutEdit], file: str) -> Mapping[tuple, list]:
    found: dict[tuple, list] = {}
    for edit in edits:
        if edit.file == file:
            found.setdefault(edit.path, []).append(edit)
    return found
