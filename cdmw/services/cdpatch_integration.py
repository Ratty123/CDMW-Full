"""The `.cdpatch` side of the unified project build, the Conflict Inspector and Patch Health.

`docs/archive/2026-12-04/plans/active/unified-project-and-conflict-inspector.md` (`#6`) consumes recipes in
three places, and this module is what it calls:

- **`patch_recipe` components.** A recipe file inside a `.cdmwproj` folder is recorded as
  a component document (`describe_component`) and read back with its path checked and its
  digest compared (`load_component`). `build_components` is Stage 1 of the unified build:
  every enabled recipe component compiled against the same tables and merged.
- **Conflict Inspector, several mods.** Each installed mod's root `manifest.json` may carry
  `cdpatch_recipes`. `read_installed_mod` reads one (read-only) and `merge_installed`
  merges the recipes of several in DMM load order, naming the mods on every conflict.
- **Patch Health.** `audit_mod` gives a recipe-built mod its `#6` tier against the
  installed game, from its recipes and the table witness its manifest records;
  `plan_rebase` previews the rebuild and `apply_rebase` writes it. Only a mod the game
  table editor wrote is rebuilt in place; any other mod is only read, and its rebuild goes
  to a new mod.

Recipes from different owners may share an id. They are told apart for the merge alone
(`combine`); nothing here writes a changed id back into a recipe or a manifest.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Mapping, Optional, Sequence

from cdmw.domain.game_tables.cdpatch_compiler import HEALTH_ORDER, worst_health
from cdmw.domain.game_tables.cdpatch_schema import Recipe, recipe_digest
from cdmw.services.cdpatch_service import (
    RECIPE_SUFFIX,
    CdpatchBuild,
    CdpatchExport,
    CdpatchServiceError,
    RebaseResult,
    build_cdpatch,
    compile_against,
    export_dmm_mod,
    manifest_build,
    manifest_recipes,
    read_recipe,
    rebase_cdpatch,
    table_witness,
)
from cdmw.services.game_table_edits import TableLayer

#: The `#6` component kind of a `.cdpatch` recipe file.
PATCH_RECIPE = "patch_recipe"

#: Patch Health tiers (`#6` D5), best first.
VERIFIED_HEALTHY = "verified_healthy"
AUTO_REBASABLE = "auto_rebasable"
STALE_REVIEW_NEEDED = "stale_review_needed"
INCOMPATIBLE = "incompatible"
UNVERIFIED_THIRD_PARTY = "unverified_third_party"
TIERS = (VERIFIED_HEALTHY, AUTO_REBASABLE, STALE_REVIEW_NEEDED, INCOMPATIBLE, UNVERIFIED_THIRD_PARTY)
TIER_LABELS = {
    VERIFIED_HEALTHY: "Verified Healthy",
    AUTO_REBASABLE: "Auto-Rebasable",
    STALE_REVIEW_NEEDED: "Stale / Review Needed",
    INCOMPATIBLE: "Incompatible",
    UNVERIFIED_THIRD_PARTY: "Unverified Third-Party",
}
#: A compiled recipe's health as a Patch Health tier.
_TIER_OF_HEALTH = dict(zip(HEALTH_ORDER, (VERIFIED_HEALTHY, AUTO_REBASABLE, STALE_REVIEW_NEEDED, INCOMPATIBLE)))
_DRIVE = re.compile(r"^[A-Za-z]:")
_SLUG = re.compile(r"[^a-z0-9]+")


def tier_of(health: str) -> str:
    """The Patch Health tier of a compiled recipe's health (`cdpatch_compiler.HEALTH_ORDER`)."""

    try:
        return _TIER_OF_HEALTH[health]
    except KeyError:
        raise CdpatchServiceError(f"{health} is not a recipe health.") from None


# --------------------------------------------------------------------------- project components


@dataclass(frozen=True, slots=True)
class RecipeComponent:
    """A `patch_recipe` component: a recipe file at `path`, relative to the project folder."""

    path: str
    recipe_id: str
    title: str
    sha256: str
    tables: tuple[str, ...]
    experimental: bool = False

    def document(self) -> dict:
        """The component's `cdmwproj.json` entry (sorted keys, POSIX path)."""

        return {"experimental_scalars": self.experimental, "kind": PATCH_RECIPE, "path": self.path,
                "recipe_id": self.recipe_id, "sha256": self.sha256, "tables": list(self.tables),
                "title": self.title}


@dataclass(frozen=True, slots=True)
class LoadedComponent:
    component: RecipeComponent
    recipe: Recipe
    #: The file no longer holds the recipe the component recorded.
    changed: bool


def _relative(path: str) -> PurePosixPath:
    """A component path: relative, POSIX, inside the project, with no `..` or drive."""

    text = str(path or "")
    pure = PurePosixPath(text)
    if (not text or "\\" in text or text.startswith("/") or _DRIVE.match(text) or pure.is_absolute()
            or any(part in ("", ".", "..") for part in text.split("/"))):
        raise CdpatchServiceError(f"{text!r} is not a path inside the project.")
    if pure.suffix.lower() != RECIPE_SUFFIX:
        raise CdpatchServiceError(f"{text} is not a {RECIPE_SUFFIX} file.")
    return pure


def _inside(project_dir: Path, relative: PurePosixPath) -> Path:
    """`relative` under `project_dir`; no part of the way may be a link or a junction."""

    root = Path(project_dir)
    if not root.is_dir():
        raise CdpatchServiceError(f"{root} is not a project folder.")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise CdpatchServiceError(f"{relative} goes through a link; a project keeps its own files.")
    resolved = current.resolve()
    if os.path.commonpath([str(resolved), str(root.resolve())]) != str(root.resolve()):
        raise CdpatchServiceError(f"{relative} is outside the project.")
    return current


def describe_component(project_dir: Path | str, recipe_file: Path | str) -> RecipeComponent:
    """The component document for a recipe file inside `project_dir`."""

    root = Path(project_dir)
    try:
        relative = PurePosixPath(Path(recipe_file).resolve().relative_to(root.resolve()).as_posix())
    except ValueError:
        raise CdpatchServiceError(f"{Path(recipe_file).name} is not inside the project folder.") from None
    path = _inside(root, _relative(str(relative)))
    recipe = read_recipe(path)
    return RecipeComponent(str(relative), recipe.id, recipe.title, recipe_digest(recipe), tuple(sorted(recipe.tables())),
                           recipe.experimental_scalars)


def load_component(project_dir: Path | str, document: Mapping) -> LoadedComponent:
    """A component document read back: its path checked, its recipe read and validated."""

    if not isinstance(document, Mapping) or document.get("kind") != PATCH_RECIPE:
        raise CdpatchServiceError(f"The component is not a {PATCH_RECIPE}.")
    path = _inside(Path(project_dir), _relative(document.get("path", "")))
    recipe = read_recipe(path)
    component = RecipeComponent(str(document["path"]), str(document.get("recipe_id") or recipe.id),
                                str(document.get("title") or recipe.title), str(document.get("sha256") or ""),
                                tuple(document.get("tables") or sorted(recipe.tables())),
                                bool(document.get("experimental_scalars", recipe.experimental_scalars)))
    return LoadedComponent(component, recipe, component.sha256 != recipe_digest(recipe))


# --------------------------------------------------------------------------- recipes of several owners


@dataclass(frozen=True, slots=True)
class OwnedRecipe:
    """A recipe and who supplies it: a component path or a mod's name."""

    owner: str
    recipe: Recipe


@dataclass(frozen=True, slots=True)
class Combined:
    """Several owners' recipes made distinct for one merge."""

    recipes: tuple[Recipe, ...]
    #: merge id -> owner
    owners: Mapping[str, str]
    #: merge id -> the recipe's own id
    recipe_ids: Mapping[str, str]
    #: (owner, recipe id, owner whose identical copy is used)
    kept_once: tuple[tuple[str, str, str], ...] = ()
    #: merge id -> every owner that supplies this same recipe, `owners` first
    suppliers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def ids_of(self, owners: Sequence[str]) -> tuple[str, ...]:
        """A merge priority (lowest first) from owners, lowest first; owners not named rank
        below every named one, in the order they were given. A recipe several owners supply
        ranks with the highest of them. () when `owners` is empty."""

        if not owners:
            return ()
        rank = {owner: index for index, owner in enumerate(owners)}
        given = {merge_id: index for index, merge_id in enumerate(self.owners)}
        return tuple(sorted(given, key=lambda merge_id: (
            max(rank.get(owner, -1) for owner in self._suppliers(merge_id)), given[merge_id])))

    def id_of(self, owner: str) -> str:
        """The merge id of the recipe `owner` supplies; "" when it supplies none or several."""

        found = [merge_id for merge_id in self.owners if owner in self._suppliers(merge_id)]
        return found[0] if len(found) == 1 else ""

    def _suppliers(self, merge_id: str) -> tuple[str, ...]:
        return self.suppliers.get(merge_id) or (self.owners[merge_id],)


def _slug(owner: str) -> str:
    """A merge-id prefix for `owner`: its letters and digits, or a short digest of it."""

    import hashlib

    return _SLUG.sub("-", owner.casefold()).strip("-")[:24] or hashlib.sha256(owner.encode("utf-8")).hexdigest()[:8]


def combine(owned: Sequence[OwnedRecipe]) -> Combined:
    """One recipe set for `merge_recipes`: an identical recipe supplied twice is used once,
    and recipes that share an id but differ get `<owner>.<id>` for the merge."""

    seen: dict[str, list[str]] = {}
    distinct, kept = [], []
    for item in owned:
        digest = recipe_digest(item.recipe)
        if digest in seen:
            kept.append((item.owner, item.recipe.id, seen[digest][0]))
            seen[digest].append(item.owner)
            continue
        seen[digest] = [item.owner]
        distinct.append((item, seen[digest]))
    counts: dict[str, int] = {}
    for item, _owners in distinct:
        counts[item.recipe.id] = counts.get(item.recipe.id, 0) + 1
    recipes, owners, recipe_ids, suppliers = [], {}, {}, {}
    taken: set[str] = set()
    for item, supplied_by in distinct:
        merge_id = item.recipe.id
        if counts[merge_id] > 1 or merge_id in taken:
            stem = ".".join((_slug(item.owner), item.recipe.id))[:60]
            merge_id, number = stem, 2
            while merge_id in taken:
                merge_id, number = "-".join((stem, str(number))), number + 1
        taken.add(merge_id)
        recipes.append(item.recipe if merge_id == item.recipe.id else replace(item.recipe, id=merge_id))
        owners[merge_id] = item.owner
        recipe_ids[merge_id] = item.recipe.id
        suppliers[merge_id] = tuple(supplied_by)
    return Combined(tuple(recipes), owners, recipe_ids, tuple(kept), suppliers)


@dataclass(frozen=True, slots=True)
class Conflict:
    """A value two owners change incompatibly, in the owners' words."""

    table: str
    key: int
    string_key: str
    target: str
    kind: str
    owners: tuple[str, ...]
    values: tuple
    detail: str = ""

    def explanation(self) -> str:
        values = ", ".join(f"{owner} makes it {value}" for owner, value in zip(self.owners, self.values))
        what = {"set_conflict": "two Set rules disagree", "set_and_relative": "a Set rule and a relative rule meet",
                "relative_overlap": "relative rules overlap; stacking was not chosen",
                "stack_failed": "the rules cannot be stacked"}.get(self.kind, self.kind.replace("_", " "))
        name = f" ({self.string_key})" if self.string_key else ""
        return (f"{self.table} row {self.key}{name} {self.target}: {what}: {values}"
                + (f" ({self.detail})" if self.detail else "") + ".")


@dataclass(frozen=True, slots=True)
class CombinedBuild:
    build: CdpatchBuild
    combined: Combined
    conflicts: tuple[Conflict, ...]

    @property
    def blocked(self) -> bool:
        return self.build.blocked

    def problems(self) -> tuple[str, ...]:
        lines = [f"{self.combined.owners.get(item.recipe.id, item.recipe.id)}: "
                 f"{self.combined.recipe_ids.get(item.recipe.id, item.recipe.id)}/{line}"
                 for item in self.build.compiled for line in item.errors()]
        return (*lines, *(conflict.explanation() for conflict in self.conflicts))


def _target(target) -> str:
    return target if isinstance(target, str) else "/".join(map(str, target))


def _conflicts(build: CdpatchBuild, combined: Combined) -> tuple[Conflict, ...]:
    names: dict[tuple[str, int], str] = {}
    for item in build.compiled:
        for change in item.changes:
            names.setdefault((change.table, change.key), change.string_key)
    return tuple(Conflict(c.table, c.key, names.get((c.table, c.key), ""), _target(c.target), c.kind,
                          tuple(combined.owners.get(recipe_id, recipe_id) for recipe_id in c.recipes),
                          tuple(c.afters), c.detail)
                 for c in build.merge.conflicts)


def build_combined(owned: Sequence[OwnedRecipe], layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                   priority_owners: Sequence[str] = (), winner_owners: Optional[Mapping[str, str]] = None,
                   stack_relative: bool = False,
                   stop_event: Optional[threading.Event] = None) -> CombinedBuild:
    """Compile and merge several owners' recipes; `priority_owners` (lowest first) settles
    value conflicts, the last owner's value winning. `winner_owners` ({table: owner}) settles
    only that table's conflicts the owner takes part in."""

    if not owned:
        raise CdpatchServiceError("There are no recipes to build.")
    combined = combine(owned)
    winners = {table: combined.id_of(owner) for table, owner in (winner_owners or {}).items()}
    build = build_cdpatch(combined.recipes, layers_by_table, stack_relative=stack_relative,
                          priority=combined.ids_of(priority_owners), winners=winners, stop_event=stop_event)
    return CombinedBuild(build, combined, _conflicts(build, combined))


def build_components(components: Sequence[LoadedComponent], layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                     priority: Sequence[str] = (), winners: Optional[Mapping[str, str]] = None,
                     stack_relative: bool = False,
                     stop_event: Optional[threading.Event] = None) -> CombinedBuild:
    """Stage 1 of a unified project build for its `patch_recipe` components.

    Disjoint values merge; values two components change differently block the build,
    each conflict naming the component paths, until `priority` (component paths, lowest
    first), `winners` ({table: component path}) or `stack_relative` settles them."""

    return build_combined([OwnedRecipe(item.component.path, item.recipe) for item in components], layers_by_table,
                          priority_owners=priority, winner_owners=winners, stack_relative=stack_relative,
                          stop_event=stop_event)


# --------------------------------------------------------------------------- installed mods


@dataclass(frozen=True, slots=True)
class InstalledMod:
    """An installed mod's recipes, as its root `manifest.json` carries them (read-only)."""

    folder: Path
    name: str
    recipes: tuple[Recipe, ...] = ()
    #: CDMW's game table editor wrote it, so CDMW may rebuild it in place.
    owned: bool = False
    #: Another of CDMW's tools wrote it (its records can be trusted, but not rebuilt here).
    written_by_cdmw: bool = False
    build_record: Mapping = field(default_factory=dict)
    error: str = ""
    adjust_cloth_shading: bool = False


# Table recipes cannot reconstruct the reviewed material files from a table witness.
_SHADING_REVIEW = "This mod includes cloth shading. Reopen it in Edit Dye Materials to review the material files."


def read_installed_mod(folder: Path | str) -> InstalledMod:
    """One installed mod's recipes and build record. Nothing in the folder is changed."""

    from cdmw.services.dmm_send import _written_by_cdmw
    from cdmw.services.game_table_edits import GENERATOR

    folder = Path(folder)
    name = folder.name
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return InstalledMod(folder, name)
    except (OSError, ValueError) as exc:
        return InstalledMod(folder, name, error=f"The mod manifest cannot be read: {exc}")
    if not isinstance(manifest, dict):
        return InstalledMod(folder, name, error="The mod manifest is not a JSON object.")
    name = str(manifest.get("title") or manifest.get("name") or name)
    owned = manifest.get("generator") == GENERATOR
    written = owned or _written_by_cdmw(folder)
    try:
        recipes = manifest_recipes(manifest)
    except CdpatchServiceError as exc:
        return InstalledMod(folder, name, owned=owned, written_by_cdmw=written, error=str(exc))
    return InstalledMod(folder, name, recipes, owned, written, manifest_build(manifest),
                        adjust_cloth_shading=bool(manifest.get("adjust_cloth_shading")))


def _owner_names(mods: Sequence[InstalledMod]) -> list[str]:
    """Each mod's title, or its folder name where two mods share a title (then a number)."""

    titles = [mod.name for mod in mods]
    names = [mod.name if titles.count(mod.name) == 1 else mod.folder.name for mod in mods]
    seen: dict[str, int] = {}
    out = []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        out.append(name if names.count(name) == 1 else f"{name} ({seen[name]})")
    return out


def merge_installed(mods: Sequence[InstalledMod], layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                    follow_load_order: bool = False, stack_relative: bool = False,
                    stop_event: Optional[threading.Event] = None) -> CombinedBuild:
    """The Conflict Inspector's merge of several mods' recipes, `mods` in DMM load order
    (lowest priority first).

    Without `follow_load_order` a value two mods change differently is a conflict naming
    both mods; with it the later mod's value wins, as DMM's order decides. Mods without
    recipes take no part; their files are another inspector's concern."""

    if any(mod.adjust_cloth_shading for mod in mods):
        raise CdpatchServiceError(_SHADING_REVIEW)
    names = _owner_names(mods)
    owned = [OwnedRecipe(name, recipe) for mod, name in zip(mods, names) for recipe in mod.recipes]
    if not owned:
        raise CdpatchServiceError("None of these mods carries recipes.")
    order = names if follow_load_order else ()
    return build_combined(owned, layers_by_table, priority_owners=order, stack_relative=stack_relative,
                          stop_event=stop_event)


# --------------------------------------------------------------------------- Patch Health


@dataclass(frozen=True, slots=True)
class RuleHealth:
    rule_id: str
    table: str
    tier: str
    messages: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RecipeHealth:
    recipe_id: str
    title: str
    tier: str
    rules: tuple[RuleHealth, ...] = ()


@dataclass(frozen=True, slots=True)
class ModHealth:
    name: str
    folder: Path
    tier: str
    owned: bool
    recipes: tuple[RecipeHealth, ...]
    #: Tables whose game copies differ from the ones the mod was built from.
    tables_changed: tuple[str, ...]
    built_for: str
    current_build: str
    reasons: tuple[str, ...] = ()

    @property
    def rebasable(self) -> bool:
        """`#6` batch rebase may rebuild it in place."""

        return self.owned and self.tier == AUTO_REBASABLE

    @property
    def label(self) -> str:
        return TIER_LABELS[self.tier]


def audit_recipe(recipe: Recipe, layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                 stop_event: Optional[threading.Event] = None) -> RecipeHealth:
    """A recipe's tier against the current tables, rule by rule."""

    compiled = compile_against(recipe, layers_by_table, stop_event=stop_event)
    rules = tuple(RuleHealth(report.rule_id, report.table, tier_of(report.health), tuple(report.messages))
                  for report in compiled.reports)
    return RecipeHealth(recipe.id, recipe.title, tier_of(compiled.health), rules)


def _tables_changed(record: Mapping, layers_by_table: Mapping[str, Sequence[TableLayer]],
                    tables: set[str]) -> Optional[tuple[str, ...]]:
    """Tables whose copies differ from the witness; None when the mod records none."""

    recorded = record.get("tables")
    if not isinstance(recorded, Mapping):
        return None
    current = table_witness(layers_by_table, tables)
    changed = []
    for table in sorted(tables):
        copies = recorded.get(table)
        if not isinstance(copies, list) or [dict(copy) for copy in copies if isinstance(copy, Mapping)] != current[table]:
            changed.append(table)
    return tuple(changed)


def audit_mod(mod: InstalledMod, layers_by_table: Mapping[str, Sequence[TableLayer]], *, current_build: str = "",
              stop_event: Optional[threading.Event] = None) -> Optional[ModHealth]:
    """A recipe-built mod's Patch Health tier; None when the mod carries no recipes.

    - Incompatible: a recipe cannot apply to the current tables.
    - Stale / Review Needed: a recipe's pinned values changed under a rule that does not
      rebase (a Set rule, or `warn`).
    - Verified Healthy: every table copy equals the witness the mod records, so the mod is
      exactly what its recipes make of the installed game.
    - Auto-Rebasable: the recipes still apply, but a table changed (or no witness was
      recorded), so the mod's table copy must be rebuilt.
    - Unverified Third-Party: a mod CDMW did not write. Its recipes are classified, but its
      archive is not proven to be what they make, and it is never rebuilt in place.
    """

    if not mod.recipes and not mod.error:
        return None
    if mod.error:
        return ModHealth(mod.name, mod.folder, INCOMPATIBLE if mod.owned else UNVERIFIED_THIRD_PARTY, mod.owned, (),
                         (), "", current_build, (mod.error,))
    recipes = tuple(audit_recipe(recipe, layers_by_table, stop_event=stop_event) for recipe in mod.recipes)
    tables = set().union(*(recipe.tables() for recipe in mod.recipes))
    changed = _tables_changed(mod.build_record, layers_by_table, tables)
    built_for = str(mod.build_record.get("game_build") or "")
    reasons = []
    worst = max((recipe.tier for recipe in recipes), key=TIERS.index)
    conflicts = _merge_problems(mod, layers_by_table, stop_event) if worst not in (INCOMPATIBLE,) else ()
    if worst in (INCOMPATIBLE, STALE_REVIEW_NEEDED):
        tier = worst
    elif conflicts:
        tier = STALE_REVIEW_NEEDED
        reasons.extend(conflicts)
    elif changed is None:
        tier = AUTO_REBASABLE
        reasons.append("The mod does not record which game tables it was built from.")
    elif changed:
        tier = AUTO_REBASABLE
        reasons.append("The game changed these tables since the mod was built: " + ", ".join(changed) + ".")
    else:
        tier = VERIFIED_HEALTHY
    if mod.adjust_cloth_shading and (tier == AUTO_REBASABLE or
                                     (tier == VERIFIED_HEALTHY and current_build and current_build != built_for)):
        tier = STALE_REVIEW_NEEDED
        reasons.append(_SHADING_REVIEW)
    if not mod.written_by_cdmw:
        reasons.append(f"CDMW did not write this mod; its recipes read {TIER_LABELS[tier]}.")
        tier = UNVERIFIED_THIRD_PARTY
    return ModHealth(mod.name, mod.folder, tier, mod.owned, recipes, tuple(changed or ()), built_for, current_build,
                     tuple(reasons))


def _settings(mod: InstalledMod) -> tuple[bool, tuple[str, ...]]:
    """The merge settings a mod's recipes were built with (`cdpatch_build.settings`)."""

    settings = mod.build_record.get("settings")
    settings = settings if isinstance(settings, Mapping) else {}
    priority = tuple(str(item) for item in settings.get("priority") or () if isinstance(item, str))
    return bool(settings.get("stack_relative", False)), priority


def _merge_problems(mod: InstalledMod, layers_by_table, stop_event, recipes=None) -> tuple[str, ...]:
    """Why the mod's recipes no longer merge as it was built; () when they do."""

    recipes = tuple(recipes if recipes is not None else mod.recipes)
    if len(recipes) < 2:
        return ()
    stack, priority = _settings(mod)
    problems: list[str] = []
    try:
        merged = build_cdpatch(recipes, layers_by_table, stack_relative=stack, priority=priority,
                               stop_event=stop_event)
    except CdpatchServiceError as exc:
        problems.append(str(exc))
    else:
        for conflict in merged.merge.conflicts:
            problems.append(f"{conflict.table} row {conflict.key}: the recipes {', '.join(conflict.recipes)} "
                            "now change it differently.")
    return tuple(problems)


@dataclass(frozen=True, slots=True)
class RebasePlan:
    """What a rebuild would write, for review before anything is written."""

    mod: InstalledMod
    health: ModHealth
    results: tuple[RebaseResult, ...]
    #: (recipe id, rule id, pinned before, the game's value now) for every re-pinned rule
    repinned: tuple[tuple[str, str, object, object], ...]
    reasons: tuple[str, ...]
    #: The merge settings the mod was built with, used again by `apply_rebase`.
    stack_relative: bool = False
    priority: tuple[str, ...] = ()

    @property
    def can_apply(self) -> bool:
        return not self.reasons


def plan_rebase(mod: InstalledMod, layers_by_table: Mapping[str, Sequence[TableLayer]], *, current_build: str = "",
                stop_event: Optional[threading.Event] = None) -> RebasePlan:
    """Rebase each recipe of `mod` on the current tables, without writing anything."""

    health = audit_mod(mod, layers_by_table, current_build=current_build, stop_event=stop_event)
    if health is None:
        raise CdpatchServiceError(f"{mod.name} carries no recipes.")
    results = tuple(rebase_cdpatch(recipe, layers_by_table, stop_event=stop_event) for recipe in mod.recipes)
    repinned = []
    for before, result in zip(mod.recipes, results):
        for old, new in zip(before.rules, result.recipe.rules):
            if old.expected_before != new.expected_before:
                repinned.append((before.id, old.id, old.expected_before, new.expected_before))
    reasons = []
    if mod.adjust_cloth_shading:
        reasons.append(_SHADING_REVIEW)
    worst = worst_health([result.health for result in results])
    if worst in ("incompatible", "needs_review"):
        reasons.append(f"A recipe is {TIER_LABELS[tier_of(worst)]}; open it in Game Tables and review it first.")
    stack, priority = _settings(mod)
    if not reasons:
        # The rebuild merges the recipes as the mod was built: the same load order and stacking.
        reasons.extend(_merge_problems(mod, layers_by_table, stop_event, [result.recipe for result in results]))
    return RebasePlan(mod, health, results, tuple(repinned), tuple(reasons), stack, priority)


def apply_rebase(plan: RebasePlan, layers_by_table: Mapping[str, Sequence[TableLayer]], *, parent: Path | str,
                 title: str = "", game_root: Optional[Path] = None, on_log: Optional[Callable[[str], None]] = None,
                 stop_event: Optional[threading.Event] = None,
                 validate_output: Optional[Callable[[Path], None]] = None) -> CdpatchExport:
    """Write the rebased recipes as a mod under `parent`.

    A mod the game table editor wrote is rebuilt in place when `parent` is its folder's
    parent and `title` is empty or its own name. Any other mod is never written to: its
    rebuild needs a `title` of its own, and goes into a new folder. Nothing in the game
    folder is written."""

    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    if not plan.can_apply:
        raise CdpatchServiceError("\n".join(plan.reasons))
    parent = Path(parent)
    title = str(title or "").strip() or (plan.mod.name if plan.mod.owned else "")
    if not title:
        raise CdpatchServiceError(f"CDMW did not write {plan.mod.name}; name the new mod its rebuild goes into.")
    destination = parent / sanitize_mod_package_folder_name(title)
    same = destination.resolve() == plan.mod.folder.resolve() if destination.exists() else False
    if same and not plan.mod.owned:
        raise CdpatchServiceError(f"CDMW did not write {plan.mod.name}, so it is only read; name another mod.")
    return export_dmm_mod([result.recipe for result in plan.results], layers_by_table, parent=parent, title=title,
                          game_root=game_root, stack_relative=plan.stack_relative, priority=plan.priority,
                          on_log=on_log, stop_event=stop_event, validate_output=validate_output)


__all__ = [
    "AUTO_REBASABLE",
    "Combined",
    "CombinedBuild",
    "Conflict",
    "INCOMPATIBLE",
    "InstalledMod",
    "LoadedComponent",
    "ModHealth",
    "OwnedRecipe",
    "PATCH_RECIPE",
    "RebasePlan",
    "RecipeComponent",
    "RecipeHealth",
    "RuleHealth",
    "STALE_REVIEW_NEEDED",
    "TIERS",
    "TIER_LABELS",
    "UNVERIFIED_THIRD_PARTY",
    "VERIFIED_HEALTHY",
    "apply_rebase",
    "audit_mod",
    "audit_recipe",
    "build_combined",
    "build_components",
    "combine",
    "describe_component",
    "load_component",
    "merge_installed",
    "plan_rebase",
    "read_installed_mod",
    "tier_of",
]
