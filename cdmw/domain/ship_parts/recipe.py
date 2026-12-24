"""`ship_recipe`: the declarative description of a ship-part mod, and how recipes merge.

A recipe names what changes, never bytes: stat values, prices, added hulls, material
edits, mesh replacements and shop lines on shipped parts (`overrides`), and new parts
cloned from a shipped donor (`clones`). The service turns a recipe into table rows and
files against the game it is built on, which is what lets Patch Health rebuild it
after a game update.

Merging is deterministic. Two recipes that set the same value of the same part to
different values conflict; anything else combines (hull additions and shop lines are
unions). Clones never conflict with each other: each gets its own keys when built.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Iterable, Mapping, Sequence

from cdmw.domain.ship_parts.catalog import HULLS, hull

__all__ = [
    "KIND_COLOR",
    "KIND_FLOAT",
    "KIND_TEXTURE",
    "MaterialEdit",
    "MeshSwap",
    "PriceEdit",
    "RECIPE_SCHEMA",
    "RECIPE_VERSION",
    "RecipeConflict",
    "RecipeError",
    "RecipeMerge",
    "ShipPartClone",
    "ShipPartEdit",
    "ShipRecipe",
    "StatEdit",
    "merge_recipes",
    "recipe_from_data",
]

RECIPE_SCHEMA = "cdmw.ship_recipe"
RECIPE_VERSION = 1
KIND_TEXTURE = "texture"
KIND_COLOR = "color"
KIND_FLOAT = "float"
_KINDS = (KIND_TEXTURE, KIND_COLOR, KIND_FLOAT)
_MESH_SUFFIXES = (".pam", ".pamlod", ".pac")
_SIDECAR_SUFFIXES = (".pami", ".pac_xml")


class RecipeError(ValueError):
    """A recipe that is not well formed; the message names the value to fix."""


def _int(value: object, what: str, *, low: int = 0, high: int = 0xFFFFFFFF) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            value = int(str(value).strip())
        except (TypeError, ValueError):
            raise RecipeError(f"{what} must be a whole number.") from None
    if not low <= value <= high:
        raise RecipeError(f"{what} must be between {low} and {high}.")
    return int(value)


def _path(value: object) -> str:
    return str(value or "").replace("\\", "/").strip().strip("/").lower()


@dataclass(frozen=True, slots=True)
class StatEdit:
    """One existing stat of one enhancement level set to a new value."""

    level: int
    status_key: int
    value: int

    def __post_init__(self):
        object.__setattr__(self, "level", _int(self.level, "Enhancement level", high=255))
        object.__setattr__(self, "status_key", _int(self.status_key, "Stat"))
        object.__setattr__(self, "value", _int(self.value, "Stat value", low=-0x80000000, high=0x7FFFFFFF))

    @property
    def slot(self) -> tuple:
        return ("stat", self.level, self.status_key)


@dataclass(frozen=True, slots=True)
class PriceEdit:
    """The price of the part in one currency item (1 is silver)."""

    currency: int
    price: int

    def __post_init__(self):
        object.__setattr__(self, "currency", _int(self.currency, "Currency item"))
        object.__setattr__(self, "price", _int(self.price, "Price"))

    @property
    def slot(self) -> tuple:
        return ("price", self.currency)


@dataclass(frozen=True, slots=True)
class MaterialEdit:
    """One material value of the part's `.pami` or `.pac_xml` files.

    `gimmick` 0 applies the edit to every gimmick variant the part binds; `file` "" to
    every material file of that scope; `material` "" to every material in a file. A
    texture value is an archive path; a colour is three numbers (`"0.6 0.5 0.4"`).
    """

    parameter: str
    value: str
    kind: str = KIND_TEXTURE
    gimmick: int = 0
    file: str = ""
    material: str = ""

    def __post_init__(self):
        kind = str(self.kind or "").strip().lower()
        if kind not in _KINDS:
            raise RecipeError(f"Unknown material value kind {self.kind!r}.")
        parameter = str(self.parameter or "").strip()
        if not parameter:
            raise RecipeError("A material edit needs a parameter name.")
        value = str(self.value or "").strip()
        if kind == KIND_TEXTURE:
            value = _path(value)
            if not value.endswith(".dds"):
                raise RecipeError(f"{parameter}: a texture must be a .dds archive path.")
        elif kind == KIND_COLOR:
            parts = value.replace(",", " ").split()
            if len(parts) != 3:
                raise RecipeError(f"{parameter}: a colour needs three numbers.")
            try:
                numbers = [float(part) for part in parts]
            except ValueError:
                raise RecipeError(f"{parameter}: a colour needs three numbers.") from None
            if any(not math.isfinite(number) or not 0.0 <= number <= 16.0 for number in numbers):
                raise RecipeError(f"{parameter}: colour channels must be between 0 and 16.")
            value = " ".join(f"{number:.6f}" for number in numbers)
        else:
            try:
                number = float(value)
            except ValueError:
                raise RecipeError(f"{parameter}: needs a number.") from None
            if not math.isfinite(number):
                raise RecipeError(f"{parameter}: needs a finite number.")
            value = f"{number:.6f}"
        file = _path(self.file)
        if file and not file.endswith(_SIDECAR_SUFFIXES):
            raise RecipeError(f"{self.file}: material edits apply to .pami or .pac_xml files.")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "parameter", parameter)
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "gimmick", _int(self.gimmick, "Gimmick"))
        object.__setattr__(self, "file", file)
        object.__setattr__(self, "material", str(self.material or "").strip())

    @property
    def slot(self) -> tuple:
        return ("material", self.gimmick, self.file, self.material, self.parameter)


@dataclass(frozen=True, slots=True)
class MeshSwap:
    """The part's root mesh (`target`, an archive path) replaced by a file the user made.

    `source` is the local file; `sha256` pins its bytes so a rebuild uses the same
    mesh, and a changed file is reported instead of silently taken.
    """

    target: str
    source: str
    sha256: str = ""

    def __post_init__(self):
        target = _path(self.target)
        if not target.endswith(_MESH_SUFFIXES):
            raise RecipeError(f"{self.target}: only a .pam, .pamlod or .pac mesh can be replaced.")
        if not str(self.source or "").strip():
            raise RecipeError(f"{target}: choose the replacement mesh file.")
        if PurePosixPath(target).suffix != PurePosixPath(str(self.source).replace("\\", "/").lower()).suffix:
            raise RecipeError(f"{target}: the replacement must be the same kind of mesh file.")
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "source", str(self.source).strip())
        object.__setattr__(self, "sha256", str(self.sha256 or "").strip().lower())

    @property
    def slot(self) -> tuple:
        return ("mesh", self.target)


def _tuple(values, kind):
    return tuple(value if isinstance(value, kind) else kind(**dict(value)) for value in (values or ()))


@dataclass(frozen=True, slots=True)
class ShipPartEdit:
    """Everything a recipe changes on one part (shipped, or a clone's own copy)."""

    item_key: int = 0
    stats: tuple[StatEdit, ...] = ()
    prices: tuple[PriceEdit, ...] = ()
    hulls: tuple[str, ...] = ()
    materials: tuple[MaterialEdit, ...] = ()
    meshes: tuple[MeshSwap, ...] = ()
    shops: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "item_key", _int(self.item_key, "Item key"))
        object.__setattr__(self, "stats", _tuple(self.stats, StatEdit))
        object.__setattr__(self, "prices", _tuple(self.prices, PriceEdit))
        object.__setattr__(self, "materials", _tuple(self.materials, MaterialEdit))
        object.__setattr__(self, "meshes", _tuple(self.meshes, MeshSwap))
        hulls = []
        for value in self.hulls or ():
            found = hull(value)
            if found is None:
                raise RecipeError(f"Unknown hull {value!r}.")
            if found.key not in hulls:
                hulls.append(found.key)
        object.__setattr__(self, "hulls", tuple(hulls))
        shops = []
        for value in self.shops or ():
            name = str(value or "").strip()
            if not name:
                raise RecipeError("A shop line needs the shop's name.")
            if name not in shops:
                shops.append(name)
        object.__setattr__(self, "shops", tuple(shops))
        seen = set()
        for value in (*self.stats, *self.prices, *self.materials, *self.meshes):
            if value.slot in seen:
                raise RecipeError(f"Item {self.item_key} sets {value.slot[0]} {value.slot[1:]} twice.")
            seen.add(value.slot)

    @property
    def is_empty(self) -> bool:
        return not (self.stats or self.prices or self.hulls or self.materials or self.meshes or self.shops)

    def to_data(self) -> dict:
        data: dict = {"item_key": self.item_key}
        if self.stats:
            data["stats"] = [{"level": s.level, "status_key": s.status_key, "value": s.value} for s in self.stats]
        if self.prices:
            data["prices"] = [{"currency": p.currency, "price": p.price} for p in self.prices]
        if self.hulls:
            data["hulls"] = list(self.hulls)
        if self.materials:
            data["materials"] = [{"parameter": m.parameter, "value": m.value, "kind": m.kind, "gimmick": m.gimmick,
                                  "file": m.file, "material": m.material} for m in self.materials]
        if self.meshes:
            data["meshes"] = [{"target": m.target, "source": m.source, "sha256": m.sha256} for m in self.meshes]
        if self.shops:
            data["shops"] = list(self.shops)
        return data

    @classmethod
    def from_data(cls, data: Mapping) -> "ShipPartEdit":
        if not isinstance(data, Mapping):
            raise RecipeError("A part edit must be an object.")
        try:
            return cls(item_key=data.get("item_key", 0), stats=data.get("stats", ()), prices=data.get("prices", ()),
                       hulls=tuple(data.get("hulls", ())), materials=data.get("materials", ()),
                       meshes=data.get("meshes", ()), shops=tuple(data.get("shops", ())))
        except TypeError as exc:
            raise RecipeError(f"A part edit has an unknown field: {exc}") from None


@dataclass(frozen=True, slots=True)
class ShipPartClone:
    """A new ship part copied from the shipped part `donor`, with its edits."""

    donor: int
    names: Mapping[str, str] = field(default_factory=dict)
    descriptions: Mapping[str, str] = field(default_factory=dict)
    edit: ShipPartEdit = field(default_factory=ShipPartEdit)
    #: A stable id the user's project keeps across rebuilds (so keys and stems are reused).
    clone_id: str = ""

    def __post_init__(self):
        object.__setattr__(self, "donor", _int(self.donor, "Donor item", low=1))
        names = {str(k): str(v).strip() for k, v in dict(self.names or {}).items() if str(v).strip()}
        if not names.get("eng"):
            raise RecipeError(f"The copy of {self.donor} needs an English name.")
        object.__setattr__(self, "names", names)
        object.__setattr__(self, "descriptions",
                           {str(k): str(v).strip() for k, v in dict(self.descriptions or {}).items() if str(v).strip()})
        edit = self.edit if isinstance(self.edit, ShipPartEdit) else ShipPartEdit.from_data(self.edit)
        object.__setattr__(self, "edit", replace(edit, item_key=0))
        object.__setattr__(self, "clone_id", str(self.clone_id or "").strip() or f"clone-{self.donor}")

    def to_data(self) -> dict:
        return {"donor": self.donor, "clone_id": self.clone_id, "names": dict(self.names),
                "descriptions": dict(self.descriptions), "edit": self.edit.to_data()}


@dataclass(frozen=True, slots=True)
class ShipRecipe:
    title: str = ""
    overrides: tuple[ShipPartEdit, ...] = ()
    clones: tuple[ShipPartClone, ...] = ()

    def __post_init__(self):
        overrides = tuple(value if isinstance(value, ShipPartEdit) else ShipPartEdit.from_data(value)
                          for value in self.overrides or ())
        keys = [value.item_key for value in overrides]
        if any(key <= 0 for key in keys):
            raise RecipeError("An override must name the shipped part's item key.")
        if len(set(keys)) != len(keys):
            raise RecipeError("A recipe lists one part's override twice; combine the edits.")
        clones = tuple(value if isinstance(value, ShipPartClone) else _clone_from(value) for value in self.clones)
        ids = [value.clone_id for value in clones]
        if len(set(ids)) != len(ids):
            raise RecipeError("Two clones share one id.")
        object.__setattr__(self, "title", str(self.title or "").strip())
        object.__setattr__(self, "overrides", tuple(sorted(overrides, key=lambda value: value.item_key)))
        object.__setattr__(self, "clones", clones)

    @property
    def is_empty(self) -> bool:
        return not self.clones and all(value.is_empty for value in self.overrides)

    def override(self, item_key: int) -> ShipPartEdit | None:
        return next((value for value in self.overrides if value.item_key == int(item_key)), None)

    def with_override(self, edit: ShipPartEdit) -> "ShipRecipe":
        rest = tuple(value for value in self.overrides if value.item_key != edit.item_key)
        return replace(self, overrides=rest if edit.is_empty else (*rest, edit))

    def to_data(self) -> dict:
        return {"schema": RECIPE_SCHEMA, "version": RECIPE_VERSION, "title": self.title,
                "overrides": [value.to_data() for value in self.overrides],
                "clones": [value.to_data() for value in self.clones]}


def _clone_from(data) -> ShipPartClone:
    if not isinstance(data, Mapping):
        raise RecipeError("A clone must be an object.")
    return ShipPartClone(donor=data.get("donor", 0), names=data.get("names") or {},
                         descriptions=data.get("descriptions") or {},
                         edit=ShipPartEdit.from_data(data.get("edit") or {}), clone_id=data.get("clone_id", ""))


def recipe_from_data(data: object) -> ShipRecipe:
    """Read a recipe written by :meth:`ShipRecipe.to_data`; refuse other shapes and newer versions."""

    if not isinstance(data, Mapping) or data.get("schema") != RECIPE_SCHEMA:
        raise RecipeError("This is not a ship recipe.")
    version = data.get("version")
    if version != RECIPE_VERSION:
        raise RecipeError(f"Ship recipe version {version!r} is not one this CDMW reads (it reads {RECIPE_VERSION}).")
    try:
        return ShipRecipe(title=data.get("title", ""),
                          overrides=tuple(ShipPartEdit.from_data(value) for value in data.get("overrides") or ()),
                          clones=tuple(_clone_from(value) for value in data.get("clones") or ()))
    except RecipeError:
        raise
    except (TypeError, ValueError) as exc:  # a list or an object where the other belongs
        raise RecipeError(f"The ship recipe is damaged: {exc}") from None


@dataclass(frozen=True, slots=True)
class RecipeConflict:
    """Two recipes set one value of one part differently; neither is taken."""

    item_key: int
    slot: tuple
    owners: tuple[str, ...]
    values: tuple[str, ...]

    @property
    def text(self) -> str:
        what = " ".join(str(part) for part in self.slot)
        return (f"Item {self.item_key}: {what} is set by " + " and ".join(self.owners)
                + " to different values (" + ", ".join(self.values) + ").")


@dataclass(frozen=True, slots=True)
class RecipeMerge:
    recipe: ShipRecipe
    conflicts: tuple[RecipeConflict, ...]


def _value_of(edit) -> str:
    if isinstance(edit, StatEdit):
        return str(edit.value)
    if isinstance(edit, PriceEdit):
        return str(edit.price)
    if isinstance(edit, MaterialEdit):
        return f"{edit.kind}:{edit.value}"
    return edit.sha256 or edit.source


def merge_recipes(recipes: Sequence[tuple[str, ShipRecipe]], *, title: str = "") -> RecipeMerge:
    """One recipe holding every input's edits; values set differently are left out and reported.

    `recipes` pairs an owner name (the component or mod) with its recipe. The result
    does not depend on how equal values are ordered; conflicting values are dropped from
    every side so neither owner silently wins.
    """

    by_item: dict[int, dict[tuple, list[tuple[str, object]]]] = {}
    hulls: dict[int, list[str]] = {}
    shops: dict[int, list[str]] = {}
    clones: list[ShipPartClone] = []
    clone_ids: set[str] = set()
    for owner, recipe in recipes:
        for edit in recipe.overrides:
            slots = by_item.setdefault(edit.item_key, {})
            for value in (*edit.stats, *edit.prices, *edit.materials, *edit.meshes):
                slots.setdefault(value.slot, []).append((str(owner), value))
            for name in edit.hulls:
                if name not in hulls.setdefault(edit.item_key, []):
                    hulls[edit.item_key].append(name)
            for name in edit.shops:
                if name not in shops.setdefault(edit.item_key, []):
                    shops[edit.item_key].append(name)
        for clone in recipe.clones:
            clone_id = clone.clone_id
            if clone_id in clone_ids:
                clone_id = f"{owner}:{clone_id}"
            clone_ids.add(clone_id)
            clones.append(replace(clone, clone_id=clone_id))
    conflicts: list[RecipeConflict] = []
    overrides: list[ShipPartEdit] = []
    for item_key in sorted(set(by_item) | set(hulls) | set(shops)):
        kept: dict[str, list] = {"stats": [], "prices": [], "materials": [], "meshes": []}
        for slot, values in sorted(by_item.get(item_key, {}).items(), key=lambda pair: repr(pair[0])):
            distinct = sorted({_value_of(value) for _owner, value in values})
            if len(distinct) > 1:
                conflicts.append(RecipeConflict(item_key, slot, tuple(sorted({owner for owner, _v in values})),
                                                tuple(distinct)))
                continue
            value = values[0][1]
            bucket = {StatEdit: "stats", PriceEdit: "prices", MaterialEdit: "materials", MeshSwap: "meshes"}[type(value)]
            kept[bucket].append(value)
        order = {item.key: index for index, item in enumerate(HULLS)}
        edit = ShipPartEdit(item_key=item_key, hulls=tuple(sorted(hulls.get(item_key, ()), key=order.__getitem__)),
                            shops=tuple(sorted(shops.get(item_key, ()))), **{k: tuple(v) for k, v in kept.items()})
        if not edit.is_empty:
            overrides.append(edit)
    merged = ShipRecipe(title=title or "Ship parts", overrides=tuple(overrides), clones=tuple(clones))
    return RecipeMerge(merged, tuple(conflicts))


def edits_of(values: Iterable[ShipPartEdit]) -> dict[int, ShipPartEdit]:
    return {value.item_key: value for value in values}
