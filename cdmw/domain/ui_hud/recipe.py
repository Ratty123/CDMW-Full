"""HUD recipes: the declarative edits a draft, a JSON recipe file and an exported mod share.

A recipe never holds game file bytes. It holds:

- `css`: selector-level `CssEdit`s, applied to the current game stylesheets on export;
- `replacements`: whole-file swaps of a font (`ui/fonts/*.ttf`) or animated cursor
  (`*.ani`), each pointing at a local file by path with its SHA-256 so a moved or
  changed file is noticed instead of shipped;
- `dom`: `LayoutEdit`s of compiled `.uibinary` layouts (classes, plain attributes, ids
  and plain text of element nodes), applied through the fail-closed layout codec.

The same JSON is stored under ``ui_hud_edits`` in an exported mod's ``manifest.json``,
together with ``base`` (the SHA-256 of each game file the export was built from), so
Reopen restores the edits and Rebase can rebuild them on patched game files.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Mapping, Optional

from cdmw.domain.ui_hud.css_delta import CssEdit, normalize_game_path
from cdmw.domain.ui_hud.fonts import is_replaceable_cursor, is_replaceable_font
from cdmw.domain.ui_hud.layout_edits import LayoutEdit

__all__ = [
    "FileReplacement",
    "HudRecipe",
    "MANIFEST_KEY",
    "RECIPE_FORMAT",
    "RECIPE_VERSION",
    "RecipeError",
]

RECIPE_FORMAT = "cdmw.ui_hud_edits"
RECIPE_VERSION = 1
MANIFEST_KEY = "ui_hud_edits"
MAX_RECIPE_EDITS = 20_000


class RecipeError(ValueError):
    """The JSON is not a HUD recipe this version can read."""


@dataclass(frozen=True, slots=True)
class FileReplacement:
    target: str          # game path, e.g. "ui/fonts/basefont_eng.ttf"
    source: str          # local file path the bytes come from
    sha256: str = ""
    kind: str = ""       # "font" or "cursor"

    def __post_init__(self) -> None:
        target = normalize_game_path(self.target)
        object.__setattr__(self, "target", target)
        kind = self.kind or ("font" if is_replaceable_font(target) else "cursor" if is_replaceable_cursor(target) else "")
        if kind == "font" and not is_replaceable_font(target):
            raise RecipeError(f"{target} is not a replaceable game font")
        if kind == "cursor" and not is_replaceable_cursor(target):
            raise RecipeError(f"{target} is not a replaceable game cursor")
        if kind not in {"font", "cursor"}:
            raise RecipeError(f"{target} is not a game font or cursor CDMW can replace")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "sha256", str(self.sha256 or "").lower())

    def to_data(self) -> dict:
        return {"target": self.target, "source": self.source, "sha256": self.sha256, "kind": self.kind}

    @classmethod
    def from_data(cls, data: object) -> "FileReplacement":
        if not isinstance(data, Mapping):
            raise RecipeError("a replacement is an object")
        return cls(str(data.get("target") or ""), str(data.get("source") or ""), str(data.get("sha256") or ""),
                   str(data.get("kind") or ""))


@dataclass(frozen=True, slots=True)
class HudRecipe:
    css: tuple[CssEdit, ...] = ()
    replacements: tuple[FileReplacement, ...] = ()
    dom: tuple[LayoutEdit, ...] = ()
    title: str = ""
    description: str = ""
    preset: str = ""
    base: Mapping[str, str] = field(default_factory=dict)
    #: Quick-Tweak control states by target id, so a reopened recipe shows its sliders.
    tweaks: Mapping[str, Mapping[str, object]] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.css or self.replacements or self.dom)

    @property
    def files(self) -> tuple[str, ...]:
        names = [edit.file for edit in self.css] + [item.target for item in self.replacements]
        names += [edit.file for edit in self.dom]
        return tuple(dict.fromkeys(names))

    def with_css(self, edits) -> "HudRecipe":
        return replace(self, css=tuple(compact_css(edits)))

    def with_dom(self, edits) -> "HudRecipe":
        return replace(self, dom=tuple(compact_dom(edits)))

    def with_replacement(self, item: FileReplacement) -> "HudRecipe":
        kept = tuple(existing for existing in self.replacements if existing.target != item.target)
        return replace(self, replacements=kept + (item,))

    def without_replacement(self, target: str) -> "HudRecipe":
        target = normalize_game_path(target)
        return replace(self, replacements=tuple(item for item in self.replacements if item.target != target))

    def to_data(self) -> dict:
        data: dict = {"format": RECIPE_FORMAT, "version": RECIPE_VERSION,
                      "css": [edit.to_data() for edit in self.css],
                      "replacements": [item.to_data() for item in self.replacements]}
        if self.dom:
            data["dom"] = [edit.to_data() for edit in self.dom]
        for name in ("title", "description", "preset"):
            if getattr(self, name):
                data[name] = getattr(self, name)
        if self.base:
            data["base"] = dict(sorted(self.base.items()))
        if self.tweaks:
            data["tweaks"] = {key: dict(value) for key, value in sorted(self.tweaks.items())}
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_data(), indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_data(cls, data: object) -> "HudRecipe":
        if not isinstance(data, Mapping):
            raise RecipeError("a HUD recipe is a JSON object")
        if data.get("format") != RECIPE_FORMAT:
            raise RecipeError("this is not a CDMW UI & HUD recipe")
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version > RECIPE_VERSION or version < 1:
            raise RecipeError(f"recipe version {version!r} is not one this CDMW reads")
        css = data.get("css") or []
        replacements = data.get("replacements") or []
        dom = data.get("dom") or []
        if not all(isinstance(value, list) for value in (css, replacements, dom)):
            raise RecipeError("a recipe's css, replacements and dom are lists")
        if len(css) + len(replacements) + len(dom) > MAX_RECIPE_EDITS:
            raise RecipeError("the recipe holds more edits than CDMW reads")
        try:
            css_edits = tuple(CssEdit.from_data(item) for item in css)
        except ValueError as exc:
            raise RecipeError(str(exc)) from exc
        try:
            dom_edits = tuple(compact_dom(LayoutEdit.from_data(item) for item in dom))
        except ValueError as exc:
            raise RecipeError(str(exc)) from exc
        base = data.get("base") or {}
        if not isinstance(base, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in base.items()):
            raise RecipeError("a recipe's base is a map of game path to SHA-256")
        tweaks = data.get("tweaks") or {}
        if not isinstance(tweaks, Mapping) or not all(
                isinstance(k, str) and isinstance(v, Mapping) for k, v in tweaks.items()):
            raise RecipeError("a recipe's tweaks are a map of target to control values")
        try:
            replacement_items = tuple(FileReplacement.from_data(item) for item in replacements)
        except ValueError as exc:
            raise RecipeError(str(exc)) from exc
        return cls(css_edits, replacement_items, dom_edits,
                   str(data.get("title") or ""), str(data.get("description") or ""), str(data.get("preset") or ""),
                   {normalize_game_path(k): v.lower() for k, v in base.items()},
                   {str(k): dict(v) for k, v in tweaks.items()})

    @classmethod
    def from_json(cls, text: str) -> "HudRecipe":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise RecipeError(f"the recipe is not JSON: {exc}") from exc
        return cls.from_data(data)


def compact_css(edits) -> list[CssEdit]:
    """Keep the last edit of each key, in the order keys were first edited."""

    last: dict[tuple, CssEdit] = {}
    for edit in edits:
        last.pop(edit.key, None)
        last[edit.key] = edit
    return list(last.values())


def compact_dom(edits) -> list[LayoutEdit]:
    """Keep the last layout edit of each (file, element, field), in first-edit order.

    The first edit's `before` and `anchor` are kept: they describe the shipped element."""

    first: dict[tuple, LayoutEdit] = {}
    last: dict[tuple, LayoutEdit] = {}
    for edit in edits:
        first.setdefault(edit.edit_key, edit)
        last[edit.edit_key] = edit
    return [replace(last[key], before=first[key].before, anchor=first[key].anchor or last[key].anchor)
            for key in first]


def merge_recipes(base: HudRecipe, extra: HudRecipe) -> HudRecipe:
    """`extra` on top of `base`: later CSS edits of a key win, replacements by target."""

    merged = base.with_css(list(base.css) + list(extra.css))
    for item in extra.replacements:
        merged = merged.with_replacement(item)
    if extra.dom:
        merged = merged.with_dom(list(base.dom) + list(extra.dom))
    return merged


def recipe_or_none(text: str) -> Optional[HudRecipe]:
    try:
        return HudRecipe.from_json(text)
    except RecipeError:
        return None
