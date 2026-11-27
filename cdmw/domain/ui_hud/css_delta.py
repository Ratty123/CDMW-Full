"""Selector-level CSS deltas: what a HUD edit changes, and how deltas diff, merge and apply.

A `CssEdit` names one property of one block in one game file: ``ui/xml/gamecommon.css``,
selector path ``(".ui-view-max-size",)``, property ``max-width``, value ``2520px``
(``None`` removes the declaration). Nested blocks use a longer path, such as
``("@keyframes click-effect", "50%")`` or ``("@material-param preset-x",)`` for a shader
parameter. `occurrences` picks among sibling blocks with the same selector; ``-1`` is
the last, which is the one the cascade lets win, and is what hand-made edits use.

Deltas are the unit of everything the studio saves: drafts, JSON recipes and the
``ui_hud_edits`` section of an exported mod's manifest. Applying them to the current
game file is how an export is rebuilt after a game patch, and `apply_edits` reports
each edit whose selector or declaration the new file no longer has.

`diff_documents` turns a modded stylesheet back into deltas against the shipped one,
and `merge_edit_sets` combines the deltas of several mods: edits that agree or touch
different properties merge, and two mods setting one property to different values is
a `CssConflict` that needs a choice. Formatting and comment changes in a mod are not
deltas and are dropped; the merged file keeps the shipped file's own text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional, Sequence

from cdmw.domain.ui_hud.css_document import (
    Block,
    CssDocument,
    CssParseError,
    normalize_prelude,
)

__all__ = [
    "INLINE_STYLE_SUFFIX",
    "ApplyOutcome",
    "ApplyReport",
    "CssConflict",
    "CssEdit",
    "MergePlan",
    "apply_edits",
    "diff_documents",
    "inline_style_layout_path",
    "is_inline_style_path",
    "merge_edit_sets",
    "normalize_game_path",
]

INLINE_STYLE_SUFFIX = "#style"


def normalize_game_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").lower()


def is_inline_style_path(path: str) -> bool:
    """Whether `path` addresses a compiled `.uibinary`'s inline `<style>` block."""

    clean = normalize_game_path(path)
    return clean.startswith("ui/bin__/") and clean.endswith(f".uibinary{INLINE_STYLE_SUFFIX}")


def inline_style_layout_path(path: str) -> str:
    """Strip `#style` from a `.uibinary#style` path to yield the owning `.uibinary` path."""

    clean = normalize_game_path(path)
    if clean.endswith(INLINE_STYLE_SUFFIX):
        return clean[: -len(INLINE_STYLE_SUFFIX)]
    return clean


@dataclass(frozen=True, slots=True)
class CssEdit:
    file: str
    path: tuple[str, ...]
    property: str
    value: Optional[str]
    occurrences: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "file", normalize_game_path(self.file))
        path = tuple(normalize_prelude(part) for part in (self.path if not isinstance(self.path, str) else (self.path,)))
        object.__setattr__(self, "path", path)
        occurrences = tuple(int(value) for value in self.occurrences) or (-1,) * len(path)
        object.__setattr__(self, "occurrences", occurrences)
        object.__setattr__(self, "property", str(self.property or "").strip())
        if self.value is not None:
            object.__setattr__(self, "value", " ".join(str(self.value).split()))
        if not (self.file.endswith(".css") or is_inline_style_path(self.file)):
            raise ValueError(f"a CSS edit targets a .css or .uibinary#style file, not {self.file!r}")
        if not path or not all(path):
            raise ValueError("a CSS edit needs a selector")
        if len(occurrences) != len(path):
            raise ValueError("a CSS edit's occurrences must match its selector path")
        if not self.property:
            raise ValueError("a CSS edit needs a property")

    @property
    def key(self) -> tuple:
        return (self.file, self.path, self.occurrences, self.property)

    @property
    def selector(self) -> str:
        return " > ".join(self.path) if len(self.path) > 1 else self.path[0]

    @property
    def removes(self) -> bool:
        return self.value is None

    def describe(self) -> str:
        where = f"{self.file} {self.selector}"
        if self.removes:
            return f"{where}: remove {self.property}"
        return f"{where}: {self.property}: {self.value}"

    def to_data(self) -> dict:
        data: dict = {"file": self.file, "selector": list(self.path), "property": self.property,
                      "value": self.value}
        if any(value != -1 for value in self.occurrences):
            data["occurrences"] = list(self.occurrences)
        return data

    @classmethod
    def from_data(cls, data: object) -> "CssEdit":
        if not isinstance(data, Mapping):
            raise ValueError("a CSS edit is an object")
        selector = data.get("selector")
        if isinstance(selector, str):
            selector = [selector]
        if not isinstance(selector, list) or not all(isinstance(item, str) for item in selector):
            raise ValueError("a CSS edit's selector is a list of strings")
        value = data.get("value")
        if value is not None and not isinstance(value, (str, int, float)):
            raise ValueError("a CSS edit's value is text or null")
        occurrences = data.get("occurrences") or ()
        if not isinstance(occurrences, (list, tuple)) or not all(
                isinstance(item, int) and not isinstance(item, bool) for item in occurrences):
            raise ValueError("a CSS edit's occurrences are whole numbers")
        return cls(str(data.get("file") or ""), tuple(selector), str(data.get("property") or ""),
                   None if value is None else str(value), tuple(occurrences))


@dataclass(frozen=True, slots=True)
class ApplyOutcome:
    edit: CssEdit
    status: str  # "changed", "added", "unchanged", "removed", "created_rule", "missing"
    note: str = ""


@dataclass(slots=True)
class ApplyReport:
    outcomes: list[ApplyOutcome] = field(default_factory=list)

    @property
    def missing(self) -> list[ApplyOutcome]:
        return [item for item in self.outcomes if item.status in {"missing", "created_rule"}]

    @property
    def changed(self) -> int:
        return sum(1 for item in self.outcomes if item.status in {"changed", "added", "removed", "created_rule"})


def apply_edits(document: CssDocument, edits: Iterable[CssEdit]) -> ApplyReport:
    """Apply `edits` in order to `document` (in place).

    A selector the file does not have gets a new block at the end of the file, reported
    as ``created_rule`` because, after a game patch, that usually means the game renamed
    or removed it. A removal whose declaration is gone is ``missing`` and changes nothing.
    """

    report = ApplyReport()
    for edit in edits:
        block = document.find(edit.path, edit.occurrences)
        if block is None:
            if edit.removes:
                report.outcomes.append(ApplyOutcome(edit, "missing", "the selector is not in the file"))
                continue
            exists = document.count(edit.path) > 0
            document.append_block(edit.path, [(edit.property, edit.value)])
            report.outcomes.append(ApplyOutcome(
                edit, "added" if exists else "created_rule",
                "" if exists else "the selector is not in the shipped file; added as a new rule"))
            continue
        if edit.removes:
            removed = block.remove(edit.property)
            report.outcomes.append(ApplyOutcome(edit, "removed" if removed else "missing",
                                                "" if removed else "the property is not in that rule"))
            continue
        status = block.set(edit.property, str(edit.value))
        report.outcomes.append(ApplyOutcome(edit, status))
    return report


def _indexed_blocks(document: CssDocument) -> dict[tuple, Block]:
    return {(path, occurrences): block for path, occurrences, block in document.walk()}


def diff_documents(file: str, vanilla: CssDocument, modded: CssDocument) -> list[CssEdit]:
    """The edits that turn `vanilla` into `modded`, property by property.

    Blocks are matched by selector path and occurrence. A block only the mod has
    becomes "set" edits (applied, they create it); a block the mod removed becomes
    removals of each of its properties.
    """

    before = _indexed_blocks(vanilla)
    after = _indexed_blocks(modded)
    edits: list[CssEdit] = []
    for (path, occurrences), block in after.items():
        old = before.get((path, occurrences))
        old_values = old.properties() if old is not None else {}
        new_values = block.properties()
        for name, value in new_values.items():
            if old_values.get(name) != value:
                edits.append(CssEdit(file, path, name, value, occurrences))
        for name in old_values:
            if name not in new_values:
                edits.append(CssEdit(file, path, name, None, occurrences))
    for (path, occurrences), block in before.items():
        if (path, occurrences) in after:
            continue
        # A removed parent removes its children too; one removal per property is enough.
        for name in block.properties():
            edits.append(CssEdit(file, path, name, None, occurrences))
    return edits


@dataclass(frozen=True, slots=True)
class CssConflict:
    key: tuple
    file: str
    selector: str
    property: str
    choices: tuple[tuple[str, Optional[str]], ...]  # (source name, value or None for removal)
    vanilla: Optional[str] = None


@dataclass(slots=True)
class MergePlan:
    edits: list[CssEdit] = field(default_factory=list)
    conflicts: list[CssConflict] = field(default_factory=list)
    sources: dict[tuple, tuple[str, ...]] = field(default_factory=dict)  # edit key -> sources that set it

    @property
    def resolved(self) -> bool:
        return not self.conflicts


def merge_edit_sets(
    edit_sets: Mapping[str, Sequence[CssEdit]],
    *,
    resolutions: Optional[Mapping[tuple, str]] = None,
    vanilla_values: Optional[Mapping[tuple, Optional[str]]] = None,
) -> MergePlan:
    """Merge the edits of several sources (``{mod name: edits}``).

    Edits touching different properties all apply. Several sources giving one property
    the same value apply once. Different values are a conflict, unless `resolutions`
    names the source to take for that edit key (or ``"vanilla"`` to keep the shipped
    value, which drops the edit). Conflicts left open stay in the plan, so a caller
    can refuse to write until every one is chosen.
    """

    resolutions = dict(resolutions or {})
    by_key: dict[tuple, list[tuple[str, CssEdit]]] = {}
    order: list[tuple] = []
    for source, edits in edit_sets.items():
        for edit in edits:
            if edit.key not in by_key:
                by_key[edit.key] = []
                order.append(edit.key)
            by_key[edit.key].append((source, edit))
    plan = MergePlan()
    for key in order:
        entries = by_key[key]
        values = {edit.value for _source, edit in entries}
        if len(values) == 1:
            plan.edits.append(entries[0][1])
            plan.sources[key] = tuple(source for source, _edit in entries)
            continue
        choice = resolutions.get(key)
        if choice == "vanilla":
            continue
        chosen = next((edit for source, edit in entries if source == choice), None)
        if chosen is not None:
            plan.edits.append(chosen)
            plan.sources[key] = (choice,)
            continue
        first = entries[0][1]
        plan.conflicts.append(CssConflict(
            key, first.file, first.selector, first.property,
            tuple((source, edit.value) for source, edit in entries),
            (vanilla_values or {}).get(key)))
    return plan


def vanilla_value(document: CssDocument, edit: CssEdit) -> Optional[str]:
    block = document.find(edit.path, edit.occurrences)
    return block.get(edit.property) if block is not None else None


def check_edit_value(edit: CssEdit) -> None:
    """Refuse an edit whose text could break out of its declaration."""

    if edit.value is None:
        return
    if any(char in edit.value for char in "{};") or "/*" in edit.value or "*/" in edit.value:
        raise CssParseError(f"{edit.describe()}: a value cannot contain braces, ';' or comments")
