"""Layout (`.uibinary`) edits: the small, settled vocabulary the Layouts page records.

A `LayoutEdit` names one element node of one compiled layout by its path in the tree
(``("root", 0, 2)`` or ``("component", 3, 0, 1)``) and changes one field whose meaning is
settled from source twins:

- ``classes``: the element's class list (written sorted, as every shipped list is);
- ``attribute``: one plain attribute's value, added, changed or removed (`value=None`);
- ``id``: the element id;
- ``text``: one plain text entry.

Anything that is compiled rather than stored as text is refused: templates and values
with ``$...$`` expressions, events and their actions, LocalString keys, and override
records (nodes of kind 9 and every override record stay exactly as shipped).

Each edit carries an ``anchor`` (the shipped node's id, name, component, kind and
classes when the edit was made) and the shipped ``before`` value. Applying an edit to a
node whose anchor no longer matches, for example after a game patch moved elements, is
a conflict and is refused rather than written to the wrong element.

Functions here work on the plain mapping tree `cdmw.core.uibinary_codec` reads and
writes; they never touch bytes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional

from cdmw.domain.ui_hud.css_delta import normalize_game_path

__all__ = [
    "LAYOUT_OPS",
    "LayoutEdit",
    "LayoutEditError",
    "LayoutOutcome",
    "apply_layout_edits",
    "node_anchor",
    "node_at",
    "node_label",
    "record_edit",
]

LAYOUT_OPS = ("classes", "attribute", "id", "text")
OVERRIDE_KIND = 9
_CLASS_RE = re.compile(r"^!?[A-Za-z0-9_][A-Za-z0-9_-]*$")
_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ATTRIBUTE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:-]*$")
MAX_TEXT = 4000


class LayoutEditError(ValueError):
    """The edit is outside what CDMW can write into a compiled layout."""


def _check_plain(value: str, what: str) -> None:
    if not isinstance(value, str):
        raise LayoutEditError(f"{what} must be text")
    if "$" in value:
        raise LayoutEditError(f"{what} holds a $...$ expression, which CDMW cannot compile")
    if len(value) > MAX_TEXT:
        raise LayoutEditError(f"{what} is longer than {MAX_TEXT} characters")
    if any(ord(ch) < 32 and ch not in "\t" for ch in value):
        raise LayoutEditError(f"{what} holds control characters")


def check_classes(classes: Iterable[str]) -> tuple[str, ...]:
    """Validated, de-duplicated and sorted the way the game's compiler stores class lists."""

    out = []
    for name in classes:
        if not isinstance(name, str) or not _CLASS_RE.match(name):
            raise LayoutEditError(f"{name!r} is not a class name (letters, digits, '-', '_', an optional leading '!')")
        out.append(name)
    return tuple(sorted(set(out)))


def _check_path(path) -> tuple:
    path = tuple(path)
    if not path or path[0] not in ("root", "component"):
        raise LayoutEditError("a layout path starts with 'root' or 'component'")
    rest = path[1:]
    if not all(isinstance(step, int) and not isinstance(step, bool) and step >= 0 for step in rest):
        raise LayoutEditError("a layout path is a list of child positions")
    if path[0] == "component" and len(rest) < 2:
        raise LayoutEditError("a component path names the component and a child")
    return path


@dataclass(frozen=True, slots=True)
class LayoutEdit:
    file: str
    path: tuple
    op: str
    value: Any
    key: str = ""
    before: Any = None
    anchor: str = ""
    label: str = ""

    def __post_init__(self) -> None:
        file = normalize_game_path(self.file)
        if not (file.startswith("ui/bin__/") and file.endswith(".uibinary")):
            raise LayoutEditError(f"{file} is not a compiled game layout (ui/bin__/*.uibinary)")
        object.__setattr__(self, "file", file)
        object.__setattr__(self, "path", _check_path(self.path))
        if self.op not in LAYOUT_OPS:
            raise LayoutEditError(f"unknown layout edit {self.op!r}")
        if self.op == "classes":
            object.__setattr__(self, "value", check_classes(self.value or ()))
        elif self.op == "attribute":
            if not _ATTRIBUTE_RE.match(self.key or ""):
                raise LayoutEditError(f"{self.key!r} is not an attribute name")
            if self.value is not None:
                _check_plain(self.value, f"the {self.key} attribute")
        elif self.op == "id":
            if not isinstance(self.value, str) or not _ID_RE.match(self.value):
                raise LayoutEditError(f"{self.value!r} is not an element id (letters, digits and '_')")
        elif self.op == "text":
            if not str(self.key).isdigit():
                raise LayoutEditError("a text edit names the text entry by its position")
            _check_plain(self.value, "the text")
        if isinstance(self.before, list):
            object.__setattr__(self, "before", tuple(self.before))

    @property
    def edit_key(self) -> tuple:
        return (self.file, self.path, self.op, self.key)

    @property
    def removes(self) -> bool:
        return self.op == "attribute" and self.value is None

    def describe_target(self) -> str:
        where = "/".join(str(step) for step in self.path)
        return f"{self.label or where} ({where})"

    def describe_value(self) -> str:
        if self.op == "classes":
            return " ".join(self.value) or "(no classes)"
        if self.op == "attribute":
            return f"{self.key} removed" if self.value is None else f"{self.key}={self.value}"
        if self.op == "text":
            return f"text {self.key}: {self.value}"
        return str(self.value)

    def describe(self) -> str:
        return f"{self.file}: {self.describe_target()} {self.op} -> {self.describe_value()}"

    def to_data(self) -> dict:
        value = list(self.value) if isinstance(self.value, tuple) else self.value
        before = list(self.before) if isinstance(self.before, tuple) else self.before
        data = {"file": self.file, "path": list(self.path), "op": self.op, "value": value}
        for name, item in (("key", self.key), ("before", before), ("anchor", self.anchor), ("label", self.label)):
            if item not in ("", None):
                data[name] = item
        return data

    @classmethod
    def from_data(cls, data: object) -> "LayoutEdit":
        if not isinstance(data, Mapping):
            raise LayoutEditError("a layout edit is an object")
        path = data.get("path")
        if not isinstance(path, list):
            raise LayoutEditError("a layout edit's path is a list")
        return cls(str(data.get("file") or ""), tuple(path), str(data.get("op") or ""), data.get("value"),
                   str(data.get("key") or ""), data.get("before"), str(data.get("anchor") or ""),
                   str(data.get("label") or ""))


# ------------------------------------------------------------------------- tree


def node_at(tree: Mapping, path: tuple) -> Optional[dict]:
    """The node a path names in a decoded layout, or None when it is not there."""

    path = tuple(path)
    if not path:
        return None
    if path[0] == "root":
        node = tree.get("root")
        steps = path[1:]
    else:
        components = tree.get("components") or []
        if len(path) < 3 or path[1] >= len(components):
            return None
        children = components[path[1]].get("children") or []
        if path[2] >= len(children):
            return None
        node = children[path[2]]
        steps = path[3:]
    for step in steps:
        if node is None:
            return None
        children = node.get("children") or []
        if step >= len(children):
            return None
        node = children[step]
    return node


def node_anchor(node: Mapping) -> str:
    return "|".join((str(node.get("id") or ""), str(node.get("name") or ""), str(node.get("component") or ""),
                     str(node.get("kind")), " ".join(node.get("classes") or ())))


def node_label(node: Mapping) -> str:
    for key, prefix in (("id", "#"), ("name", ""), ("component", "")):
        if node.get(key):
            return prefix + str(node[key])
    classes = node.get("classes") or []
    return "." + ".".join(classes[:3]) if classes else "(element)"


def _attribute_values(node: Mapping, name: str) -> list:
    return [value for key, value in (node.get("attributes") or ()) if key == name]


def current_value(node: Mapping, op: str, key: str = "") -> Any:
    if op == "classes":
        return tuple(node.get("classes") or ())
    if op == "attribute":
        values = _attribute_values(node, key)
        return values[0] if values else None
    if op == "id":
        return str(node.get("id") or "")
    texts = node.get("texts") or []
    index = int(key)
    return texts[index] if index < len(texts) else None


def editable_problem(node: Optional[Mapping], op: str, key: str = "") -> str:
    """Why `op` cannot be applied to `node` ('' when it can)."""

    if node is None:
        return "the element is not in this layout"
    if node.get("kind") == OVERRIDE_KIND or node.get("override") is not None:
        return "override records are kept exactly as shipped"
    if op == "attribute":
        values = _attribute_values(node, key)
        if len(values) > 1:
            return f"the element has {len(values)} {key} attributes"
        if values and "$" in values[0]:
            return f"the {key} attribute is a $...$ expression"
    if op == "text":
        texts = node.get("texts")
        if texts is None or int(key) >= len(texts):
            return "the element has no such text entry"
        if "$" in texts[int(key)]:
            return "the text is a $...$ expression"
    return ""


def record_edit(file: str, path: tuple, node: Mapping, op: str, value: Any, key: str = "") -> LayoutEdit:
    """A new edit of `node` (the shipped node at `path`), with its anchor and before value."""

    problem = editable_problem(node, op, key)
    if problem:
        raise LayoutEditError(problem)
    return LayoutEdit(file, tuple(path), op, value, key, current_value(node, op, key), node_anchor(node),
                      node_label(node))


@dataclass(frozen=True, slots=True)
class LayoutOutcome:
    edit: LayoutEdit
    status: str          # "changed", "unchanged", "conflict" or "missing"
    note: str = ""


def _set(node: dict, edit: LayoutEdit) -> bool:
    if edit.op == "classes":
        new = list(edit.value)
        if list(node.get("classes") or ()) == new:
            return False
        node["classes"] = new
        return True
    if edit.op == "id":
        if node.get("id") == edit.value:
            return False
        node["id"] = edit.value
        return True
    if edit.op == "text":
        texts = node["texts"]
        index = int(edit.key)
        if texts[index] == edit.value:
            return False
        texts[index] = edit.value
        return True
    attributes = node.get("attributes")
    present = [i for i, (key, _value) in enumerate(attributes or ()) if key == edit.key]
    if edit.value is None:
        if not present:
            return False
        node["attributes"] = [pair for i, pair in enumerate(attributes) if i not in present]
        return True
    if present:
        index = present[0]
        if attributes[index][1] == edit.value:
            return False
        attributes[index] = (edit.key, edit.value)
        return True
    node["attributes"] = list(attributes or []) + [(edit.key, edit.value)]
    return True


def apply_layout_edits(tree: dict, edits: Iterable[LayoutEdit]) -> list[LayoutOutcome]:
    """Apply `edits` to `tree` in place. Anchors are checked on the shipped tree first, so
    no edit is applied when any one of them conflicts."""

    edits = list(edits)
    outcomes: list[LayoutOutcome] = []
    nodes = []
    for edit in edits:
        node = node_at(tree, edit.path)
        problem = editable_problem(node, edit.op, edit.key)
        if node is None:
            outcomes.append(LayoutOutcome(edit, "missing", problem))
        elif problem:
            outcomes.append(LayoutOutcome(edit, "conflict", problem))
        elif edit.anchor and node_anchor(node) != edit.anchor:
            outcomes.append(LayoutOutcome(edit, "conflict", "the element at this position changed since the edit "
                                                            "was made (a game patch may have moved it)"))
        else:
            outcomes.append(LayoutOutcome(edit, "", ""))
        nodes.append(node)
    if any(outcome.status for outcome in outcomes):
        return [outcome if outcome.status else LayoutOutcome(outcome.edit, "unchanged", "not applied: another edit "
                                                                                     "of this file conflicts")
                for outcome in outcomes]
    result = []
    for edit, node in zip(edits, nodes):
        result.append(LayoutOutcome(edit, "changed" if _set(node, edit) else "unchanged"))
    return result

