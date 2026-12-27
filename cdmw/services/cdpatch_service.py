"""Load, compile, combine and export `.cdpatch` recipes against the game's tables.

`cdmw.domain.game_tables` owns the `cdmw_cdpatch_v1` contract, the compiler and the
multi-recipe merge. This service supplies them with the table copies the game loads and
turns their result into a DMM mod:

- the game archives are only read (`game_table_edits.archive_table_layers`);
- a table's rows come from the copy the game reads, the DLC copy where it replaces a base
  row (`layer: "active"`); an edit to such a row carries the DLC's version into the base
  copy, because DMM merges a mod's base copy and ignores its DLC copy;
- values change in place through `static_table_records.apply_field_edits`, which re-reads
  each edited row with the closed schema and refuses a change to any byte outside the
  edited spans;
- the exported mod's root `manifest.json` carries the recipes themselves under
  `"cdpatch_recipes"` (never mounted as game files), so a mod built from recipes can be
  merged with others and rebuilt after a game patch; delegated DMM V3 appends go into the
  same operations file CDMW's item export writes.

`build_cdpatch` and `rebase_cdpatch` are the entry points the unified project build and
Patch Health (`#6`) bind to.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.dye_material_tags import DYE_TABLE
from cdmw.core.static_table_records import (
    DECODED_TABLES,
    StaticTableError,
    TableFieldEdit,
    decode_static_table,
    table_rules,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.game_tables.cdpatch_compiler import (
    CompiledRecipe,
    RowView,
    TableView,
    ValueView,
    compile_recipe,
    pinned_recipe,
    worst_health,
)
from cdmw.domain.game_tables.cdpatch_merge import MergeResult, merge_recipes
from cdmw.domain.game_tables.cdpatch_schema import (
    MAX_BYTES,
    CdpatchError,
    Recipe,
    dumps_recipe,
    loads_recipe,
    parse_recipe,
    recipe_digest,
    recipe_document,
)
from cdmw.services.game_table_edits import (
    TableEditError,
    TableLayer,
    TableModResult,
    archive_table_layers,
    compose_table_edits,
    composed_files,
    dye_material_values,
    write_table_edit_mod,
)

RECIPE_SUFFIX = ".cdpatch"
MANIFEST_RECIPES_KEY = "cdpatch_recipes"
MANIFEST_BUILD_KEY = "cdpatch_build"
_INTEGER_SHAPES = ("u8", "u16", "u32", "u64")


class CdpatchServiceError(ValueError):
    pass


# --------------------------------------------------------------------------- recipe files


def read_recipe(path: Path | str) -> Recipe:
    """A `.cdpatch` file, validated; a link, a folder or an oversized file is refused."""

    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise CdpatchServiceError(f"{path.name} is not a recipe file.")
    if path.stat().st_size > MAX_BYTES:
        raise CdpatchServiceError(f"{path.name} is larger than a recipe may be.")
    try:
        return loads_recipe(path.read_bytes(), tables=DECODED_TABLES)
    except OSError as exc:
        raise CdpatchServiceError(f"{path.name} cannot be read: {exc}") from exc


def write_recipe(path: Path | str, recipe: Recipe) -> Path:
    """Write `recipe` as canonical `.cdpatch` text, replacing the file atomically."""

    from cdmw.core.atomic_file import atomic_write_text

    path = Path(path)
    if path.suffix.lower() != RECIPE_SUFFIX:
        path = path.with_name(path.name + RECIPE_SUFFIX)
    atomic_write_text(path, dumps_recipe(recipe))
    return path


# --------------------------------------------------------------------------- reading tables


def game_table_layers(game_root: Path | str, tables: Iterable[str], *, scan=None, read=None,
                      stop_event: Optional[threading.Event] = None) -> dict[str, list[TableLayer]]:
    """The base and DLC copies of each table, read from the game archives (read-only)."""

    layers = {}
    for table in sorted(set(tables)):
        raise_if_cancelled(stop_event, "Reading the game tables was cancelled.")
        if table not in DECODED_TABLES:
            raise CdpatchServiceError(f"{table} has no closed record schema.")
        layers[table] = archive_table_layers(game_root, table, scan=scan, read=read, stop_event=stop_event)
    return layers


def table_view(table: str, layers: Sequence[TableLayer], *, experimental: bool = False,
               stop_event: Optional[threading.Event] = None,
               readable_members: Optional[Mapping[tuple[str, str], object]] = None,
               on_record: Optional[Callable[[TableLayer, object], None]] = None) -> TableView:
    """The rows the game loads, with every scalar a predicate can read and the values
    the curated (or, with `experimental`, every proven) rule set can edit.

    `readable_members` ({(owner, member): FieldRule}) adds nested values that are shown and
    compared but never editable (references, for example); `on_record(layer, record)` sees
    every decoded record of that same single decode, in layer order."""

    field_rules, member_rules = table_rules(table, experimental=experimental)
    extra = {name: rule for name, rule in dict(readable_members or {}).items() if name not in member_rules}
    decode_rules = {**member_rules, **extra} if extra else member_rules
    rows: dict[int, RowView] = {}
    refused: set[int] = set()
    base_keys: set[int] = set()
    for layer in sorted(layers, key=lambda item: (not item.is_base, item.stem)):
        raise_if_cancelled(stop_event, "Reading the game tables was cancelled.")
        decoded = decode_static_table(table, layer.header, layer.body, member_rules=decode_rules,
                                      stop_event=stop_event)
        for key, _reason in decoded.refused:
            # The game reads this layer's copy of the row, so an earlier copy must not stand in.
            refused.add(key)
            rows.pop(key, None)
            if layer.is_base:
                base_keys.add(key)
        for record in decoded.records:
            refused.discard(record.key)
            values = []
            for field in record.fields:
                if field.shape not in _INTEGER_SHAPES or not isinstance(field.value, int):
                    continue
                rule = field_rules.get(field.name)
                if rule is not None and rule.width * 8 != int(field.shape[1:]):
                    rule = None
                values.append(ValueView(field.name, "", field.value, rule))
            values.extend(ValueView(member.target, member.owner, member.value,
                                    None if (member.owner, member.target[-1]) in extra else member.rule)
                          for member in record.members)
            if table == DYE_TABLE:
                try:
                    values.extend(ValueView(tag.target, tag.owner, tag.value, tag.rule)
                                  for tag in dye_material_values(layer, record))
                except ValueError:
                    if layer.is_base:
                        base_keys.add(record.key)
                    refused.add(record.key)
                    rows.pop(record.key, None)
                    continue
            if on_record is not None:
                on_record(layer, record)
            if layer.is_base:
                base_keys.add(record.key)
            rows[record.key] = RowView(record.key, record.name, layer.stem, record.key in base_keys, tuple(values))
    ordered = tuple(rows[key] for key in sorted(rows))
    return TableView(table, ordered, tuple(sorted(refused)), experimental)


def table_views(layers_by_table: Mapping[str, Sequence[TableLayer]], *, experimental: bool = False,
                stop_event: Optional[threading.Event] = None) -> dict[str, TableView]:
    return {table: table_view(table, layers, experimental=experimental, stop_event=stop_event)
            for table, layers in sorted(layers_by_table.items())}


# --------------------------------------------------------------------------- compile and build


def compile_against(recipe: Recipe, layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                    stop_event: Optional[threading.Event] = None,
                    views: Optional[Mapping[str, TableView]] = None) -> CompiledRecipe:
    """`recipe` compiled against the given table layers (a dry run: nothing is written)."""

    if views is None:
        needed = {table: layers_by_table[table] for table in recipe.tables() if table in layers_by_table}
        views = table_views(needed, experimental=recipe.experimental_scalars, stop_event=stop_event)
    return compile_recipe(recipe, views)


@dataclass(frozen=True, slots=True)
class CdpatchBuild:
    """Several recipes compiled and merged: what a DMM export (or `#6`) writes."""

    compiled: tuple[CompiledRecipe, ...]
    merge: MergeResult
    edits: tuple[TableFieldEdit, ...]
    health: str
    experimental: bool

    @property
    def blocked(self) -> bool:
        return self.merge.blocked or any(not item.ok for item in self.compiled)

    def problems(self) -> tuple[str, ...]:
        lines = [f"{item.recipe.id}/{line}" for item in self.compiled for line in item.errors()]
        for conflict in self.merge.conflicts:
            target = conflict.target if isinstance(conflict.target, str) else "/".join(map(str, conflict.target))
            lines.append(f"{conflict.table} row {conflict.key} {target}: {conflict.kind.replace('_', ' ')} between "
                         f"{', '.join(conflict.recipes)}" + (f" ({conflict.detail})" if conflict.detail else ""))
        return tuple(lines)


def build_cdpatch(recipes: Sequence[Recipe], layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                  stack_relative: bool = False, priority: Sequence[str] = (),
                  winners: Optional[Mapping[str, str]] = None,
                  stop_event: Optional[threading.Event] = None) -> CdpatchBuild:
    """Compile every recipe against the same tables and merge them (`#6` build entry point).

    `priority` is the load order (lowest first) that resolves value conflicts; `winners`
    ({table: recipe id}) settles only the conflicts of that table the recipe takes part in;
    `stack_relative` opts into applying relative rules of several recipes in load order.
    """

    if not recipes:
        raise CdpatchServiceError("There are no recipes to build.")
    experimental = any(recipe.experimental_scalars for recipe in recipes)
    # A recipe sees the values its own setting lets it read, whatever it is combined with.
    views: dict[bool, dict[str, TableView]] = {}
    for mode in sorted({recipe.experimental_scalars for recipe in recipes}):
        tables = set().union(*(recipe.tables() for recipe in recipes if recipe.experimental_scalars == mode))
        views[mode] = {table: table_view(table, layers_by_table[table], experimental=mode, stop_event=stop_event)
                       for table in sorted(tables) if table in layers_by_table}
    compiled = tuple(compile_recipe(recipe, views[recipe.experimental_scalars]) for recipe in recipes)
    try:
        merged = merge_recipes(compiled, stack_relative=stack_relative, priority=priority, winners=winners)
    except ValueError as exc:
        raise CdpatchServiceError(str(exc)) from exc
    edits = tuple(TableFieldEdit(table, key, target, value) for table, key, target, value in merged.edits())
    return CdpatchBuild(compiled, merged, edits, worst_health([item.health for item in compiled]), experimental)


def compose_build(build: CdpatchBuild, layers_by_table: Mapping[str, Sequence[TableLayer]]) -> dict[str, TableLayer]:
    """{table: its base copy with the build's edits}; every edited row is re-read and checked."""

    if build.blocked:
        raise CdpatchServiceError("The recipes cannot be combined:\n" + "\n".join(build.problems()))
    by_table: dict[str, list[TableFieldEdit]] = {}
    for edit in build.edits:
        by_table.setdefault(edit.table, []).append(edit)
    composed = {}
    for table, edits in sorted(by_table.items()):
        try:
            composed[table] = compose_table_edits(table, layers_by_table[table], edits, experimental=build.experimental)
        except (TableEditError, StaticTableError) as exc:
            raise CdpatchServiceError(f"{table}: {exc}") from exc
    return composed


@dataclass(frozen=True, slots=True)
class RebaseResult:
    """A recipe classified and re-pinned against the current game (`#6` Patch Health)."""

    recipe: Recipe
    compiled: CompiledRecipe
    health: str
    changed: bool


def rebase_cdpatch(recipe: Recipe, layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                   stop_event: Optional[threading.Event] = None) -> RebaseResult:
    """Classify `recipe` on the current tables and return it rebased: every healthy or
    rebasable rule pinned to the values it now sees, moved rows under their new keys.
    An incompatible rule is left exactly as it was."""

    compiled = compile_against(recipe, layers_by_table, stop_event=stop_event)
    rebased = pinned_recipe(compiled)
    return RebaseResult(rebased, compiled, compiled.health, recipe_digest(rebased) != recipe_digest(recipe))


def pin_recipe(recipe: Recipe, layers_by_table: Mapping[str, Sequence[TableLayer]], *,
               stop_event: Optional[threading.Event] = None) -> Recipe:
    """The recipe with `expected_before` recorded from the current game, as authored."""

    compiled = compile_against(recipe, layers_by_table, stop_event=stop_event)
    if not compiled.ok:
        raise CdpatchServiceError("The recipe does not compile:\n" + "\n".join(compiled.errors()))
    return pinned_recipe(compiled)


# --------------------------------------------------------------------------- manifest


def table_witness(layers_by_table: Mapping[str, Sequence[TableLayer]], tables: Iterable[str]) -> dict:
    """{table: [{stem, header_sha256, body_sha256}]}: the game copies a build read.

    Patch Health compares it with the installed game: while every copy is unchanged, a mod
    built from recipes is exactly what the recipes make of the current game."""

    import hashlib

    witness = {}
    for table in sorted(set(tables)):
        witness[table] = [{"stem": layer.stem,
                           "header_sha256": hashlib.sha256(bytes(layer.header)).hexdigest(),
                           "body_sha256": hashlib.sha256(bytes(layer.body)).hexdigest()}
                          for layer in sorted(layers_by_table.get(table, ()), key=lambda item: item.stem)]
    return witness


def game_build(game_root: Optional[Path | str]) -> str:
    """The installed game's build (from `meta/0.paver`), or "" when it cannot be read."""

    from cdmw.core.mod_compatibility import decode_paver_build

    if not game_root:
        return ""
    paver = Path(game_root) / "meta" / "0.paver"
    try:
        with paver.open("rb") as stream:
            return decode_paver_build(stream.read(4096))
    except (OSError, ValueError):
        return ""


def manifest_entries(recipes: Sequence[Recipe], build: CdpatchBuild, *, witness: Optional[Mapping] = None,
                     built_for: str = "", stack_relative: bool = False, priority: Sequence[str] = ()) -> dict:
    """The root `manifest.json` keys of a recipe-built mod: the recipes and a short summary.

    `recipes` are the documents embedded (pinned by `export_dmm_mod`); `witness` is
    `table_witness` of the copies the build read, `built_for` the game build, and
    `stack_relative` and `priority` the merge settings a rebuild must use again."""

    health = {item.recipe.id: item.health for item in build.compiled}
    summary = {
        "health": build.health,
        "values_changed": len(build.edits),
        "stack_relative": any(value.stacked for value in build.merge.values),
        "recipes": [{"id": recipe.id, "sha256": recipe_digest(recipe), "health": health.get(recipe.id, "")}
                    for recipe in recipes],
    }
    summary["settings"] = {"stack_relative": bool(stack_relative), "priority": [str(item) for item in priority]}
    if built_for:
        summary["game_build"] = built_for
    if witness is not None:
        summary["tables"] = {table: [dict(copy) for copy in copies] for table, copies in sorted(witness.items())}
    return {MANIFEST_RECIPES_KEY: [recipe_document(recipe) for recipe in recipes], MANIFEST_BUILD_KEY: summary}


def manifest_build(source: Path | str | Mapping) -> dict:
    """A mod manifest's `cdpatch_build` summary ({} when it has none)."""

    manifest = source if isinstance(source, Mapping) else _read_manifest(source)
    summary = manifest.get(MANIFEST_BUILD_KEY, {})
    return dict(summary) if isinstance(summary, Mapping) else {}


def _read_manifest(source: Path | str) -> Mapping:
    path = Path(source)
    if path.is_dir():
        path = path / "manifest.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * MAX_BYTES:
        raise CdpatchServiceError(f"{path} is not a mod manifest CDMW can read.")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise CdpatchServiceError(f"The mod manifest cannot be read: {exc}") from exc
    if not isinstance(manifest, Mapping):
        raise CdpatchServiceError("The mod manifest is not a JSON object.")
    return manifest


def manifest_recipes(source: Path | str | Mapping) -> tuple[Recipe, ...]:
    """The recipes a mod's root `manifest.json` carries (a folder, a file or its object)."""

    manifest = source if isinstance(source, Mapping) else _read_manifest(source)
    documents = manifest.get(MANIFEST_RECIPES_KEY, [])
    if not isinstance(documents, list):
        raise CdpatchServiceError(f"The manifest's {MANIFEST_RECIPES_KEY} is not a list.")
    recipes = []
    for index, document in enumerate(documents):
        try:
            recipes.append(parse_recipe(json.loads(json.dumps(document, allow_nan=False)), tables=DECODED_TABLES))
        except (CdpatchError, ValueError) as exc:
            raise CdpatchServiceError(f"Recipe {index + 1} in the manifest is not valid: {exc}") from exc
    return tuple(recipes)


# --------------------------------------------------------------------------- DMM export


def _append_targets(recipes: Sequence[Recipe]) -> list[dict]:
    """The recipes' delegated appends as DMM V3 targets, each checked to encode."""

    from cdmw.core.dmm_item_fields import stock_bytes
    from cdmw.core.new_item_record import RecordError

    targets: dict[str, list] = {}
    for recipe in recipes:
        for append in recipe.dmm_appends:
            intent = json.loads(json.dumps(append.intent))
            if append.file == "storeinfo.pabgb":
                try:
                    stock_bytes(intent["new"])
                except RecordError as exc:
                    raise CdpatchServiceError(f"{recipe.id}/{append.id}: {exc}") from exc
                if intent["new"].get("lookup_a") != intent["key"]:
                    raise CdpatchServiceError(f"{recipe.id}/{append.id}: the stock line names another shop.")
            if intent not in targets.setdefault(append.file, []):
                targets[append.file].append(intent)
    return [{"file": name, "intents": intents} for name, intents in sorted(targets.items())]


@dataclass(frozen=True, slots=True)
class CdpatchExport:
    result: TableModResult
    build: CdpatchBuild


def embedded_recipes(build: CdpatchBuild, *, built_for: str = "",
                     on_log: Optional[Callable[[str], None]] = None) -> tuple[Recipe, ...]:
    """The recipes as a recipe-built mod embeds them: each rule pinned to the values it was
    built against (`expected_before`), and `authored_game_build` filled in when it is empty.

    Patch Health can then tell a vanilla change from an unchanged game, and a `set` rule
    notices when the game's own value moved. A recipe whose pinned form would exceed the
    recipe size limit is embedded as written, and `on_log` says so."""

    out = []
    for item in build.compiled:
        recipe = pinned_recipe(item)
        if built_for and not recipe.authored_game_build:
            recipe = replace(recipe, authored_game_build=built_for)
        if len(dumps_recipe(recipe).encode("utf-8")) > MAX_BYTES:
            if on_log is not None:
                on_log(f"{item.recipe.id}: its pinned values are too large to embed, so it is embedded as written.")
            recipe = item.recipe
        out.append(recipe)
    return tuple(out)


def export_dmm_mod(recipes: Sequence[Recipe], layers_by_table: Mapping[str, Sequence[TableLayer]], *,
                   parent: Path, title: str, game_root: Optional[Path] = None, stack_relative: bool = False,
                   priority: Sequence[str] = (), on_log: Optional[Callable[[str], None]] = None,
                   stop_event: Optional[threading.Event] = None,
                   validate_output: Optional[Callable[[Path], None]] = None, require_new: bool = False) -> CdpatchExport:
    """Build `recipes` and write them as one DMM mod folder under `parent`.

    Refused when any recipe is incompatible or the recipes conflict; the game archives
    are only read. `layers_by_table` must hold every table a recipe names, with the
    archive entries (`TableLayer.source`) the mod's archive is built from. The manifest
    embeds the recipes pinned to the game they were built against (`embedded_recipes`)
    and a witness of the table copies read (`table_witness`).
    """

    build = build_cdpatch(recipes, layers_by_table, stack_relative=stack_relative, priority=priority,
                          stop_event=stop_event)
    if build.blocked:
        raise CdpatchServiceError("The recipes cannot be exported:\n" + "\n".join(build.problems()))
    if not build.edits:
        raise CdpatchServiceError("The recipes change no value of the current game.")
    built_for = game_build(game_root)
    embedded = embedded_recipes(build, built_for=built_for, on_log=on_log)
    witness = table_witness(layers_by_table, set().union(*(recipe.tables() for recipe in recipes)))
    targets = _append_targets(recipes)
    composed = compose_build(build, layers_by_table)
    files = {}
    for layer in composed.values():
        files.update(composed_files(layer))
    raise_if_cancelled(stop_event, "Recipe export cancelled.")

    def _operations(stage: Path) -> None:
        if targets:
            from cdmw.services.dmm_send import write_operations

            write_operations(stage, title, targets)

    try:
        result = write_table_edit_mod(files, parent=parent, title=title, edits=build.edits, game_root=game_root,
                                      on_log=on_log, stop_event=stop_event,
                                      manifest_extra=manifest_entries(embedded, build, witness=witness,
                                                                      built_for=built_for, stack_relative=stack_relative,
                                                                      priority=priority),
                                      stage_hook=_operations, validate_output=validate_output, require_new=require_new)
    except TableEditError as exc:
        raise CdpatchServiceError(str(exc)) from exc
    return CdpatchExport(result, build)


__all__ = [
    "CdpatchBuild",
    "CdpatchExport",
    "CdpatchServiceError",
    "MANIFEST_BUILD_KEY",
    "MANIFEST_RECIPES_KEY",
    "RECIPE_SUFFIX",
    "RebaseResult",
    "build_cdpatch",
    "compile_against",
    "compose_build",
    "embedded_recipes",
    "export_dmm_mod",
    "game_build",
    "game_table_layers",
    "manifest_build",
    "manifest_entries",
    "manifest_recipes",
    "table_witness",
    "pin_recipe",
    "read_recipe",
    "rebase_cdpatch",
    "table_view",
    "table_views",
    "write_recipe",
]
