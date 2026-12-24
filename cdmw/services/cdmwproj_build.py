"""The unified build of a `.cdmwproj`: every enabled component, one loose DMM mod.

`plan_build` runs the stages in order and composes their files
(`cdmw/domain/projects/project_composition.py`); nothing is written. `execute_build`
publishes the planned mod atomically into a folder of the user's choosing or, for
**Send to DMM**, into DMM's mods folder through `dmm_send.destination` (which never
replaces a folder CDMW did not write), and files `cdmw-compatibility.json` and
`cdmw-baseline.zip` in CDMW's history store, never inside the mod.

Stages, each bound to its owner's contract:

1. **structured** -- `patch_recipe` components through `cdpatch_integration.build_components`
   (`#5`): every recipe compiled against the same tables and merged; value conflicts
   name the components, and a priority winner for the table's file settles those it takes
   part in.
2. **declarative** -- `ui_hud_edit` recipes (`#2`) joined into one recipe and built on
   the shipped stylesheets; `atmosphere_edit` edits (`#4`) joined and built on the
   shipped presets; `ship_recipe` recipes (`#8a`) merged by `merge_recipes` and planned
   on the DLC's ship parts. Two components setting one value differently block the build.
3. **audio** -- `audio_edit` components through `audio_edit_service.build_audio_components`
   (`#1`), applied in order to one copy of each bank.
4. **files** -- built mods and other mod folders read with `mod_folder_payloads` (loose and
   archive-group layouts), their DMM operations with `dmm_mod_base.read_operations`; item
   packages composed together as Send to DMM composes them.

Mesh Editor drafts and `pbr_paint_edit` layers (`#8c`) are authoring components: they are
built through the Mesh Editor, and the project carries their built mod.

Game files are only read (`BuildContext.read_game` and the table/HUD/atmosphere readers);
tests hand in fixtures. The DMM mod is loose files under their game paths; DMM serving
loose table files is not game-proven by these checks.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.filesystem import filesystem_path
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.projects.project_composition import (
    BLOCKED, CompositionPlan, PathDecision, StagedOutput, compose, file_group,
)
from cdmw.domain.projects.project_schema import (
    ASSETS_DIRNAME,
    COMPONENTS_DIRNAME,
    LOCAL_DIRNAME,
    STAGE_AUDIO,
    STAGE_AUTHORING,
    STAGE_DECLARATIVE,
    STAGE_FILES,
    STAGE_STRUCTURED,
    CdmwProject,
    ProjectComponent,
    ProjectError,
    ProjectWitness,
    game_path,
    selected_components,
)
from cdmw.services.cdmwproj_service import (
    ProjectServiceError, component_root, project_commit, resolve_inside, save_project,
)

GENERATOR = "Crimson Desert Mod Workbench (Projects)"
PROJECT_MANIFEST_KEY = "cdmw_project"
ReadGame = Callable[[str], Optional[bytes]]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- reading the game


class ArchiveGameReader:
    """`path -> bytes | None` over the installed game's archives, read-only.

    The package tables are parsed once, on first use (on a worker); a DLC copy of a path
    wins over the base copy, as the game mounts it. `meta/0.pathc` is read loose."""

    def __init__(self, game_root: Path | str, *, stop_event: Optional[threading.Event] = None) -> None:
        self.game_root = Path(game_root)
        self._stop = stop_event
        self._entries: Optional[dict[str, object]] = None
        self._lock = threading.Lock()

    def entries(self) -> Mapping[str, object]:
        with self._lock:
            if self._entries is None:
                from cdmw.core.archive_format import discover_pamt_files, parse_archive_pamt

                found: dict[str, object] = {}
                for table in discover_pamt_files(self.game_root):
                    raise_if_cancelled(self._stop, "Reading the game archives was cancelled.")
                    try:
                        parsed = parse_archive_pamt(table)
                    except Exception:  # noqa: BLE001 - one unreadable package must not hide the rest
                        continue
                    for entry in parsed:
                        key = str(entry.path).replace("\\", "/").strip("/").lower()
                        current = found.get(key)
                        if current is None or (_in_dlc(entry) and not _in_dlc(current)):
                            found[key] = entry
                self._entries = found
            return self._entries

    def __call__(self, path: str) -> Optional[bytes]:
        key = game_path(path)
        if key == "meta/0.pathc" or key.endswith("/meta/0.pathc"):
            source = self.game_root.joinpath(*key.split("/"))
            if source.is_file():
                return source.read_bytes()
            if key == "meta/0.pathc":
                return None
        entry = self.entries().get(key)
        if entry is None:
            return None
        from cdmw.services.archive_read_service import read_archive_entry_data

        return bytes(read_archive_entry_data(entry)[0])


def _in_dlc(entry) -> bool:
    return "dlc" in str(getattr(entry, "pamt_path", "")).replace("\\", "/").lower().split("/")[:-1]


class LooseGameReader:
    """`path -> bytes | None` over a folder of loose game files (fixtures, extracted trees)."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def __call__(self, path: str) -> Optional[bytes]:
        target = self.root.joinpath(*game_path(path).split("/"))
        return target.read_bytes() if target.is_file() else None


class _ReaderIndex:
    """The `has`/`read` index the UI & HUD build expects, over a `ReadGame`."""

    def __init__(self, read_game: ReadGame) -> None:
        self._read = read_game

    def has(self, path: str) -> bool:
        return self._read(path) is not None

    def read(self, path: str) -> bytes:
        data = self._read(path)
        if data is None:
            raise FileNotFoundError(f"{path} is not in the game archives")
        return bytes(data)


@dataclass
class BuildContext:
    """What the build reads, injected so a test can hand in fixture games."""

    game_root: Optional[Path] = None
    read_game: Optional[ReadGame] = None
    #: tables -> `{table: [TableLayer, ...]}` for `.cdpatch` recipes.
    table_layers: Optional[Callable[[Iterable[str]], Mapping[str, Sequence[object]]]] = None
    #: The UI & HUD index (`has`/`read`); defaults to one over `read_game`.
    hud_index: object = None
    #: () -> `AtmosphereLibrary`.
    atmosphere_library: Optional[Callable[[], object]] = None
    #: (package files, title) -> (game files, DMM operation targets[, DLC required]).
    item_packages: Optional[Callable[[Sequence[Path], str], tuple[Mapping[str, bytes], tuple]
                                     | tuple[Mapping[str, bytes], tuple, bool]]] = None
    #: DMM's selected voice language, for the audio language notice.
    dmm_language: Optional[str] = None
    #: Item packages are left out of this (non-writing) plan and composed when the mod is built.
    item_packages_deferred: bool = False
    #: () -> (`ShipPartsSource`, `ShipCatalog`) for `ship_recipe` components.
    ship_catalog: Optional[Callable[[], tuple]] = None


def default_build_context(game_root: Path | str | None, *, stop_event: Optional[threading.Event] = None,
                          compose_item_packages: bool = False) -> BuildContext:
    """Readers over the installed game; built lazily on the worker that runs the build.

    Composing item packages records their item identities and CDMW history (as Send to
    DMM does), so it happens only for a real build (`compose_item_packages`); a check, a
    dry-run, an audit or an AI read leaves item packages out and says so."""

    if not game_root:
        return BuildContext()
    root = Path(game_root)
    reader = ArchiveGameReader(root, stop_event=stop_event)

    def tables(names: Iterable[str]):
        from cdmw.services.cdpatch_service import game_table_layers

        return game_table_layers(root, names, stop_event=stop_event)

    def atmosphere():
        from cdmw.services.atmosphere_service import load_atmosphere_library, locate_atmosphere_entries
        from cdmw.services.archive_read_service import read_archive_entry_data

        located = locate_atmosphere_entries(reader.entries().values())
        return load_atmosphere_library(located, lambda entry: bytes(read_archive_entry_data(entry)[0]),
                                       root=str(root), stop_event=stop_event)

    def ships():
        from cdmw.services.archive_read_service import read_archive_entry_data
        from cdmw.services.ship_parts_service import ShipPartsSource, load_ship_catalog

        source = ShipPartsSource.from_entries(reader.entries().values(),
                                              lambda entry: bytes(read_archive_entry_data(entry)[0]))
        return source, load_ship_catalog(source, stop_event=stop_event)

    def packages(paths: Sequence[Path], title: str):
        from cdmw.services.dmm_mod_base import project_operations
        from cdmw.services.dmm_send import send_item_packages
        from cdmw.services.new_item_mod_base import mod_folder_payloads

        with tempfile.TemporaryDirectory(prefix="cdmwproj-items-") as temporary:
            result = send_item_packages(list(paths), root, Path(temporary), title, stop_event=stop_event, persist_state=False)
            files = {path: payload.read_bytes() for path, payload in mod_folder_payloads(result.folder).items()}
            return files, *project_operations(result.folder)

    return BuildContext(root, reader, tables, None, atmosphere, packages if compose_item_packages else None,
                        item_packages_deferred=not compose_item_packages, ship_catalog=ships)


# --------------------------------------------------------------------------- checking a component


def _hud_recipe(project_dir: Path, component: ProjectComponent):
    from cdmw.domain.ui_hud.recipe import MANIFEST_KEY, HudRecipe, RecipeError

    try:
        recipe = HudRecipe.from_data(component.document.get(MANIFEST_KEY))
    except (RecipeError, ValueError) as exc:
        raise ProjectServiceError(f"{component.title}: {exc}") from exc
    replacements = []
    for item in recipe.replacements:
        source = resolve_inside(project_dir, item.source)
        if not source.is_file():
            raise ProjectServiceError(f"{component.title}: {item.source} is missing from the project.")
        replacements.append(replace(item, source=str(source)))
    return replace(recipe, replacements=tuple(replacements))


def _atmosphere_edits(component: ProjectComponent):
    from cdmw.services.atmosphere_service import ATMOSPHERE_MANIFEST_KEY, AtmosphereEdits, AtmosphereError

    try:
        return AtmosphereEdits.from_data(component.document.get(ATMOSPHERE_MANIFEST_KEY))
    except AtmosphereError as exc:
        raise ProjectServiceError(f"{component.title}: {exc}") from exc


def _ship_recipe(project_dir: Path, component: ProjectComponent):
    """The component's `ship_recipe`, its replacement meshes resolved inside the project."""

    from cdmw.domain.ship_parts.recipe import RecipeError, recipe_from_data
    from cdmw.services.ship_parts_service import MANIFEST_KEY

    try:
        recipe = recipe_from_data(component.document.get(MANIFEST_KEY))
    except RecipeError as exc:
        raise ProjectServiceError(f"{component.title}: {exc}") from exc

    def resolved(edit):
        meshes = []
        for swap in edit.meshes:
            source = resolve_inside(project_dir, swap.source)
            if not source.is_file():
                raise ProjectServiceError(f"{component.title}: {swap.source} is missing from the project.")
            meshes.append(replace(swap, source=str(source)))
        return replace(edit, meshes=tuple(meshes))

    return replace(recipe, overrides=tuple(resolved(edit) for edit in recipe.overrides),
                   clones=tuple(replace(clone, edit=resolved(clone.edit)) for clone in recipe.clones))


def check_component(project_dir: Path | str, component: ProjectComponent) -> None:
    """Read the component back through its owner's loader; raise `ProjectServiceError`."""

    root = Path(project_dir)
    kind = component.kind
    try:
        if kind == "patch_recipe":
            from cdmw.services.cdpatch_integration import load_component

            load_component(root, component.document)
        elif kind == "audio_edit":
            from cdmw.services.audio_edit_service import load_component

            loaded = load_component(root, component.document)
            if loaded.missing:
                raise ProjectServiceError(f"{component.title}: missing {', '.join(loaded.missing)}.")
        elif kind == "ui_hud_edit":
            _hud_recipe(root, component)
        elif kind == "atmosphere_edit":
            _atmosphere_edits(component)
        elif kind == "ship_recipe":
            _ship_recipe(root, component)
        elif kind == "pbr_paint_edit":
            from cdmw.services.mesh_pbr_paint_edit import portable_component_files

            folder = component_root(root, component)
            if folder is None or not folder.is_dir():
                raise ProjectServiceError(f"{component.title}: its layer folder is missing.")
            portable_component_files(folder)
        else:
            folder = component_root(root, component)
            if folder is None or not folder.exists():
                raise ProjectServiceError(f"{component.title}: its files are not on this PC.")
    except ProjectServiceError:
        raise
    except (ProjectError, OSError, ValueError) as exc:
        raise ProjectServiceError(f"{component.title}: {exc}") from exc


# --------------------------------------------------------------------------- the plan


@dataclass(frozen=True, slots=True)
class ComponentIssue:
    component: str
    title: str
    message: str
    blocking: bool = True


@dataclass(frozen=True)
class _FileSource:
    """Local inputs are independent of the project's JSON revision."""

    root: Path
    hashes: Mapping[str, str]
    operations: tuple = ()
    requires_dlc: bool = False


@dataclass(frozen=True)
class BuildPlan:
    project_dir: Path
    project: CdmwProject
    preset: str
    components: tuple[ProjectComponent, ...]
    outputs: tuple[StagedOutput, ...]
    composition: CompositionPlan
    issues: tuple[ComponentIssue, ...]
    #: game path -> SHA-256 of the shipped file the build read.
    witnesses: Mapping[str, str]
    context: BuildContext = field(repr=False, default=None)
    file_sources: Mapping[str, _FileSource] = field(repr=False, default_factory=dict)

    @property
    def has_deferred_packages(self) -> bool:
        return bool(
            self.context is not None
            and self.context.item_packages_deferred
            and any(item.kind == "item_package" and item.enabled for item in self.components)
        )

    @property
    def blocked(self) -> bool:
        return self.composition.blocked or any(issue.blocking for issue in self.issues) or (
            not self.composition.files and not self.has_deferred_packages
        )

    def problems(self) -> tuple[str, ...]:
        lines = [f"{issue.title}: {issue.message}" for issue in self.issues if issue.blocking]
        lines.extend(self.composition.problems())
        if not self.composition.files and not self.has_deferred_packages and not lines:
            lines.append("The selected components write no game files.")
        return tuple(lines)

    def notes(self) -> tuple[str, ...]:
        return (*(f"{issue.title}: {issue.message}" for issue in self.issues if not issue.blocking),
                *self.composition.notes)


def _recipe_conflicts(combined, by_path: Mapping[str, ProjectComponent], files: Mapping[str, tuple[str, ...]]
                      ) -> list[PathDecision]:
    """One blocked decision per table whose recipes disagree, so a winner can be chosen for its file."""

    owners: dict[str, dict[str, str]] = {}
    for conflict in combined.conflicts:
        for owner in conflict.owners:
            component = by_path[owner]
            owners.setdefault(conflict.table, {})[component.id] = component.title
    decisions = []
    for table, members in sorted(owners.items()):
        label = f"{file_group(files[table][0])[0]} (+ header)"
        decisions.append(PathDecision(label, BLOCKED, tuple(members), detail=(
            f"{label}: {', '.join(members.values())} change the same values differently. "
            "Disable one component or choose a priority winner.")))
    return decisions


def _structured(project_dir: Path, project: CdmwProject, components: Sequence[ProjectComponent],
                context: BuildContext, stop_event, decisions: list[PathDecision]
                ) -> tuple[list[StagedOutput], list[ComponentIssue]]:
    """`decisions` receives the tables whose recipes still need a priority winner."""

    from cdmw.services.cdpatch_integration import build_components, load_component
    from cdmw.services.cdpatch_service import CdpatchServiceError, _append_targets, compose_build
    from cdmw.services.game_table_edits import composed_files

    issues: list[ComponentIssue] = []
    loaded, by_path = [], {}
    for component in components:
        try:
            item = load_component(project_dir, component.document)
        except (CdpatchServiceError, ProjectError, OSError, ValueError) as exc:
            issues.append(ComponentIssue(component.id, component.title, str(exc)))
            continue
        loaded.append(item)
        by_path[item.component.path] = component
    if not loaded or issues:
        return [], issues
    if context.table_layers is None:
        return [], [ComponentIssue(item.id, item.title, "Set the game folder: recipes are built on its tables.")
                    for item in components]
    tables = sorted(set().union(*(item.recipe.tables() for item in loaded)))
    try:
        layers = context.table_layers(tables)
        table_files = {table: tuple(game_path(path) for path in composed_files(layer))
                       for table, copies in layers.items() for layer in copies if layer.is_base}
        # A winner settles the table whose file it was chosen for, not every recipe conflict.
        recipe_paths = {component.id: path for path, component in by_path.items()}
        winners = {table: recipe_paths[project.priority_winners[path]] for table, paths in table_files.items()
                   for path in paths if project.priority_winners.get(path) in recipe_paths}
        combined = build_components(loaded, layers, winners=winners, stop_event=stop_event)
        owners = tuple(by_path[item.component.path].id for item in loaded)
        if combined.blocked:
            decisions.extend(_recipe_conflicts(combined, by_path, table_files))
            return [], [ComponentIssue(",".join(owners), "Table recipes", line) for line in combined.problems()]
        files: dict[str, bytes] = {}
        for layer in compose_build(combined.build, layers).values():
            files.update({path: bytes(data) for path, (_entry, data) in composed_files(layer).items()})
        operations = tuple(_append_targets([item.recipe for item in loaded]))
    except (CdpatchServiceError, OSError, ValueError) as exc:
        return [], [ComponentIssue(",".join(item.id for item in components), "Table recipes", str(exc))]
    notes = () if files or operations else ("The table recipes change no value of the current game.",)
    title = "Table recipes" if len(owners) > 1 else components[0].title
    return [StagedOutput(owners, title, STAGE_STRUCTURED, files, operations, notes)], issues


def _hud(project_dir: Path, components: Sequence[ProjectComponent], context: BuildContext, stop_event
         ) -> tuple[list[StagedOutput], list[ComponentIssue]]:
    from cdmw.domain.ui_hud.recipe import HudRecipe
    from cdmw.services.ui_hud_export import HudExportError, build_hud_files

    issues: list[ComponentIssue] = []
    css: dict[tuple, tuple[str, object]] = {}
    replacements: dict[str, tuple[str, object]] = {}
    dom = []
    for component in components:
        try:
            recipe = _hud_recipe(project_dir, component)
        except ProjectServiceError as exc:
            issues.append(ComponentIssue(component.id, component.title, str(exc)))
            continue
        for edit in recipe.css:
            key = (edit.file, edit.path, edit.occurrences, edit.property)
            if key in css and css[key][1].value != edit.value:
                issues.append(ComponentIssue(component.id, component.title,
                                             f"{edit.file} {' > '.join(edit.path)} {edit.property}: "
                                             f"{css[key][0]} sets {css[key][1].value!r}, this sets {edit.value!r}."))
            css.setdefault(key, (component.title, edit))
        for item in recipe.replacements:
            if item.target in replacements and replacements[item.target][1].sha256 != item.sha256:
                issues.append(ComponentIssue(component.id, component.title,
                                             f"{item.target}: {replacements[item.target][0]} replaces it differently."))
            replacements.setdefault(item.target, (component.title, item))
        dom.extend(recipe.dom)
    if issues:
        return [], issues
    merged = HudRecipe(css=tuple(edit for _title, edit in css.values()),
                       replacements=tuple(item for _title, item in replacements.values()), dom=tuple(dom))
    index = context.hud_index or (_ReaderIndex(context.read_game) if context.read_game is not None else None)
    if index is None:
        return [], [ComponentIssue(item.id, item.title, "Set the game folder: UI edits are built on its files.")
                    for item in components]
    try:
        build = build_hud_files(merged, index, stop_event=stop_event)
    except HudExportError as exc:
        return [], [ComponentIssue(",".join(item.id for item in components), "UI & HUD edits", str(exc))]
    owners = tuple(item.id for item in components)
    return [StagedOutput(owners, "UI & HUD edits" if len(owners) > 1 else components[0].title, STAGE_DECLARATIVE,
                         build.files, (), tuple(build.warnings))], []


def _atmosphere(components: Sequence[ProjectComponent], context: BuildContext, stop_event
                ) -> tuple[list[StagedOutput], list[ComponentIssue]]:
    from cdmw.services.atmosphere_service import AtmosphereEdits, AtmosphereError, build_outputs

    issues: list[ComponentIssue] = []
    merged = AtmosphereEdits()
    seen: dict[tuple[str, str, str], tuple[str, object]] = {}
    for component in components:
        try:
            edits = _atmosphere_edits(component)
        except ProjectServiceError as exc:
            issues.append(ComponentIssue(component.id, component.title, str(exc)))
            continue
        for path, parts in edits.files.items():
            for part in ("values", "presence", "textures"):
                for key, value in (parts.get(part) or {}).items():
                    marker = (path, part, key)
                    if marker in seen and seen[marker][1] != value:
                        issues.append(ComponentIssue(component.id, component.title,
                                                     f"{path} {key}: {seen[marker][0]} sets {seen[marker][1]!r}, "
                                                     f"this sets {value!r}."))
                        continue
                    seen[marker] = (component.title, value)
                    target = merged._file(path)
                    target[part][key] = value
        for texture, local in edits.texture_files.items():
            merged.texture_files[texture] = local
    if issues:
        return [], issues
    if context.atmosphere_library is None:
        return [], [ComponentIssue(item.id, item.title, "Set the game folder: atmosphere edits are built on its "
                                   "presets.") for item in components]
    try:
        outputs = build_outputs(context.atmosphere_library(), merged, stop_event=stop_event)
    except AtmosphereError as exc:
        return [], [ComponentIssue(",".join(item.id for item in components), "Atmosphere edits", str(exc))]
    owners = tuple(item.id for item in components)
    return [StagedOutput(owners, "Atmosphere edits" if len(owners) > 1 else components[0].title, STAGE_DECLARATIVE,
                         {item.path: item.data for item in outputs})], []


def _ships(project_dir: Path, components: Sequence[ProjectComponent], context: BuildContext, stop_event
           ) -> tuple[list[StagedOutput], list[ComponentIssue]]:
    """`ship_recipe` components merged into one recipe and planned on today's ship parts."""

    from cdmw.domain.ship_parts.recipe import merge_recipes
    from cdmw.services.ship_parts_service import ShipPartsError, plan_ship_mod

    issues: list[ComponentIssue] = []
    recipes, earlier = [], {}
    for component in components:
        try:
            recipes.append((component.title, _ship_recipe(project_dir, component)))
        except ProjectServiceError as exc:
            issues.append(ComponentIssue(component.id, component.title, str(exc)))
            continue
        for clone_id, record in dict(component.document.get("clones") or {}).items():
            if isinstance(record, Mapping):
                earlier[str(clone_id)] = dict(record)
    if issues:
        return [], issues
    merged = merge_recipes(recipes)
    if merged.conflicts:
        ids = ",".join(item.id for item in components)
        return [], [ComponentIssue(ids, "Ship parts recipes", conflict.text) for conflict in merged.conflicts]
    if context.ship_catalog is None:
        return [], [ComponentIssue(item.id, item.title, "Set the game folder: ship-part recipes are built on its "
                                   "DLC ship parts.") for item in components]
    try:
        source, catalog = context.ship_catalog()
        plan = plan_ship_mod(source, catalog, merged.recipe, earlier_clones=earlier, stop_event=stop_event)
    except ShipPartsError as exc:
        return [], [ComponentIssue(",".join(item.id for item in components), "Ship parts recipes", str(exc))]
    files = dict(plan.patches)
    files.update({path: data for path, (_template, data) in plan.additions.items()})
    owners = tuple(item.id for item in components)
    return [StagedOutput(owners, "Ship parts" if len(owners) > 1 else components[0].title, STAGE_DECLARATIVE,
                         files, tuple(plan.operations), tuple(plan.warnings))], []


def _audio(project_dir: Path, components: Sequence[ProjectComponent], context: BuildContext, stop_event, log
           ) -> tuple[list[StagedOutput], list[ComponentIssue]]:
    from cdmw.domain.audio.audio_edit import AudioEditError
    from cdmw.services.audio_edit_service import build_audio_components, load_component

    issues: list[ComponentIssue] = []
    loaded, ids = [], {}
    for component in components:
        try:
            item = load_component(project_dir, component.document)
        except (AudioEditError, ProjectError, OSError, ValueError) as exc:
            issues.append(ComponentIssue(component.id, component.title, str(exc)))
            continue
        if item.missing or item.changed:
            issues.append(ComponentIssue(component.id, component.title, "Changed or missing audio: "
                                         + ", ".join((*item.missing, *item.changed)) + ". Add it again."))
            continue
        loaded.append(item.component)
        ids[item.component.id] = component
    if issues:
        return [], issues
    if context.read_game is None:
        return [], [ComponentIssue(item.id, item.title, "Set the game folder: audio edits are built on its banks.")
                    for item in components]
    try:
        build = build_audio_components(loaded, context.read_game, project_dir, dmm_selected=context.dmm_language,
                                       stop_event=stop_event, on_log=log)
    except AudioEditError as exc:
        return [], [ComponentIssue(",".join(item.id for item in components), "Audio edits", str(exc))]
    if build.blocked:
        return [], [ComponentIssue(",".join(ids[owner].id for owner in conflict.components if owner in ids),
                                   "Audio edits", f"{conflict.path}: {conflict.reason}") for conflict in build.conflicts]
    owners = tuple(item.id for item in components)
    notes = (*build.notes, *((build.advisory,) if build.advisory else ()))
    return [StagedOutput(owners, "Audio edits" if len(owners) > 1 else components[0].title, STAGE_AUDIO,
                         dict(build.files), (), tuple(notes))], []


def _package_source(package: Path, stop_event) -> _FileSource:
    from cdmw.core.mod_compatibility import hash_file

    return _FileSource(package.resolve(), {package.name: hash_file(package, stop_event)})


def _files(project_dir: Path, components: Sequence[ProjectComponent], context: BuildContext, project: CdmwProject,
           stop_event, sources: dict[str, _FileSource]) -> tuple[list[StagedOutput], list[ComponentIssue]]:
    from cdmw.services.dmm_mod_base import DmmOperationsError, project_operations
    from cdmw.services.new_item_mod_base import mod_folder_payloads

    outputs: list[StagedOutput] = []
    issues: list[ComponentIssue] = []
    packages: list[tuple[ProjectComponent, Path]] = []
    for component in components:
        raise_if_cancelled(stop_event, "The project build was cancelled.")
        try:
            root = component_root(project_dir, component)
        except ProjectError as exc:
            issues.append(ComponentIssue(component.id, component.title, str(exc)))
            continue
        if root is None or not root.exists():
            issues.append(ComponentIssue(component.id, component.title,
                                         "Its files are not on this PC; relink it or disable it."))
            continue
        if component.kind == "item_package":
            package = root if root.is_file() else root / str(component.document.get("file") or "")
            if not package.is_file():
                issues.append(ComponentIssue(component.id, component.title, "Its .cdmw package is missing."))
            else:
                packages.append((component, package))
            continue
        try:
            files = {path: payload.read_bytes()
                     for path, payload in mod_folder_payloads(root, stop_event=stop_event).items()}
            operations, requires_dlc = project_operations(root)
            sources[component.id] = _FileSource(root.resolve(), {p: _sha(data) for p, data in files.items()},
                                                 operations, requires_dlc)
        except (DmmOperationsError, OSError, ValueError) as exc:
            issues.append(ComponentIssue(component.id, component.title, str(exc)))
            continue
        if not files and not operations:
            issues.append(ComponentIssue(component.id, component.title, "Its folder holds no mod files.", False))
            continue
        outputs.append(StagedOutput((component.id,), component.title, STAGE_FILES, files, operations,
                                    requires_dlc=requires_dlc))
    if packages:
        if context.item_packages is None and context.item_packages_deferred:
            issues.extend(ComponentIssue(item.id, item.title, "Item packages are composed when the mod is built; "
                                         "this check leaves them out.", False) for item, _path in packages)
        elif context.item_packages is None:
            issues.extend(ComponentIssue(item.id, item.title, "Set the game folder: item packages are planned on its "
                                         "tables.") for item, _path in packages)
        else:
            try:
                for item, path in packages:
                    sources[item.id] = _package_source(path, stop_event)
                result = context.item_packages([path for _item, path in packages], f"{project.build_title} items")
                files, operations = result[:2]
            except (OSError, ValueError) as exc:
                issues.append(ComponentIssue(",".join(item.id for item, _path in packages), "Item packages", str(exc)))
            else:
                owners = tuple(item.id for item, _path in packages)
                outputs.append(StagedOutput(owners, "Item packages" if len(owners) > 1 else packages[0][0].title,
                                            STAGE_FILES, dict(files), tuple(operations),
                                            requires_dlc=bool(result[2]) if len(result) > 2 else False))
    return outputs, issues


def plan_build(project_dir: Path | str, project: CdmwProject, context: BuildContext, *,
               preset: Optional[str] = None, stop_event: Optional[threading.Event] = None,
               on_log: Optional[Callable[[str], None]] = None) -> BuildPlan:
    """Every stage of the selected components, composed; nothing is written."""

    root = Path(project_dir)
    log = on_log or (lambda _message: None)
    chosen = selected_components(project, preset)
    issues: list[ComponentIssue] = []
    by_stage: dict[str, list[ProjectComponent]] = {}
    for component in chosen:
        info = component.info
        if info.stage == STAGE_AUTHORING:
            issues.append(ComponentIssue(component.id, component.title,
                                         "Built through the Mesh Editor; add its built mod to the project.", False))
            continue
        if not info.buildable:
            reason = ("its studio has not shipped yet" if info.planned
                      else "this CDMW version does not know this kind of component")
            issues.append(ComponentIssue(component.id, component.title,
                                         f"It cannot be built: {reason}. Disable it to build the rest."))
            continue
        by_stage.setdefault(info.stage, []).append(component)
    outputs: list[StagedOutput] = []
    recipe_decisions: list[PathDecision] = []

    def add_stage(title: str, members: Sequence[ProjectComponent], stage: Callable, *arguments) -> None:
        try:
            produced, problems = stage(*arguments)
        except (OSError, ValueError) as exc:  # a refusal the stage did not turn into an issue itself
            issues.append(ComponentIssue(",".join(item.id for item in members), title, str(exc)))
            return
        outputs.extend(produced)
        issues.extend(problems)

    if by_stage.get(STAGE_STRUCTURED):
        log("Building the table recipes...")
        recipes = by_stage[STAGE_STRUCTURED]
        add_stage("Table recipes", recipes, _structured, root, project, recipes, context, stop_event, recipe_decisions)
    declarative = by_stage.get(STAGE_DECLARATIVE, [])
    hud = [item for item in declarative if item.kind == "ui_hud_edit"]
    atmosphere = [item for item in declarative if item.kind == "atmosphere_edit"]
    ships = [item for item in declarative if item.kind == "ship_recipe"]
    if hud:
        log("Building the UI & HUD edits...")
        add_stage("UI & HUD edits", hud, _hud, root, hud, context, stop_event)
    if atmosphere:
        log("Building the atmosphere edits...")
        add_stage("Atmosphere edits", atmosphere, _atmosphere, atmosphere, context, stop_event)
    if ships:
        log("Building the ship-part recipes...")
        add_stage("Ship parts recipes", ships, _ships, root, ships, context, stop_event)
    if by_stage.get(STAGE_AUDIO):
        log("Building the audio edits...")
        audio = by_stage[STAGE_AUDIO]
        add_stage("Audio edits", audio, _audio, root, audio, context, stop_event, log)
    sources: dict[str, _FileSource] = {}
    if by_stage.get(STAGE_FILES):
        log("Reading the mod files...")
        mods = by_stage[STAGE_FILES]
        add_stage("Mod files", mods, _files, root, mods, context, project, stop_event, sources)
    raise_if_cancelled(stop_event, "The project build was cancelled.")
    read = context.read_game or (lambda _path: None)
    titles = {item.id: item.title for item in project.components}
    stock_starts = {}
    if context.table_layers and any(target.get("file") == "storeinfo.pabgb"
                                    for output in outputs for target in output.operations):
        from cdmw.services.dmm_dlc_tables import _stores

        try:
            for layer in context.table_layers(["storeinfo"]).get("storeinfo", ()):
                raise_if_cancelled(stop_event, "The project build was cancelled.")
                for key, row in _stores(layer.body, layer.header).items():
                    # The same operations can be applied to both base and DLC rows.
                    stock_starts[key] = max(stock_starts.get(key, 0), len(row.entries),
                                            max((entry.stock_index + 1 for entry in row.entries), default=0))
        except (OSError, ValueError) as exc:
            issues.append(ComponentIssue("", "Shop stock", str(exc)))
    composition = compose(outputs, read_vanilla=read, priority_winners=project.priority_winners, titles=titles,
                          stock_starts=stock_starts)
    if recipe_decisions:
        composition = replace(composition, decisions=(*recipe_decisions, *composition.decisions))
    witnesses = {}
    for path in composition.files:
        raise_if_cancelled(stop_event, "The project build was cancelled.")
        shipped = read(path)
        if shipped is not None:
            witnesses[path] = _sha(bytes(shipped))
    return BuildPlan(root, project, project.active_preset if preset is None else preset, chosen, tuple(outputs),
                     composition, tuple(issues), witnesses, context, sources)


# --------------------------------------------------------------------------- writing the mod


@dataclass(frozen=True, slots=True)
class BuildResult:
    folder: Path
    replaced: bool
    title: str
    files: tuple[str, ...]
    sent_to_dmm: bool
    #: Copyable DMM steps: CDMW never changes DMM's own settings.
    guidance: tuple[str, ...]
    project: CdmwProject


def _written_by_cdmw(folder: Path) -> bool:
    from cdmw.services.dmm_send import _written_by_cdmw as written

    return written(folder)


def _output_folder(title: str, parent: Optional[Path], dmm_install: Optional[Path]) -> tuple[Path, bool]:
    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name
    from cdmw.services.dmm_send import destination, dmm_mods_folder

    if dmm_install is not None:
        return destination(dmm_mods_folder(dmm_install), title)
    if parent is None:
        raise ProjectServiceError("Choose where the unified mod goes.")
    folder = Path(parent) / sanitize_mod_package_folder_name(title)
    if folder.exists():
        if not folder.is_dir() or not _written_by_cdmw(folder):
            raise ProjectServiceError(f"{folder.name} already exists and CDMW did not write it. Choose another "
                                      "folder or rename the mod.")
        return folder, True
    return folder, False


def _check_destination(plan: BuildPlan, folder: Path) -> None:
    """A replaceable mod can still contain this workspace or be one of its inputs."""
    project_dir = plan.project_dir.resolve()
    target = folder.resolve()
    if project_dir.is_relative_to(target) or any(
        target.is_relative_to(project_dir / name) for name in (COMPONENTS_DIRNAME, ASSETS_DIRNAME, LOCAL_DIRNAME)
    ):
        raise ProjectServiceError("Choose a build destination separate from the project and its source files.")
    # Disabled components are still user work. Do not overwrite them either.
    for item in plan.project.components:
        source = component_root(plan.project_dir, item)
        if source is not None:
            path = source.resolve()
            if target.is_relative_to(path) or path.is_relative_to(target):
                raise ProjectServiceError(f"The build destination overlaps {item.title}. Choose another folder.")


def _destination_revision(plan: BuildPlan, folder: Path, replaced: bool) -> str:
    from cdmw.services.mod_output_revision import output_revision

    _check_destination(plan, folder)
    try:
        return output_revision(folder, exists=replaced)
    except (OSError, ValueError) as exc:
        raise ProjectServiceError(str(exc)) from exc


def _check_file_sources(plan: BuildPlan, stop_event) -> None:
    """Compare exactly the payloads and registrations read by the plan, including new files."""
    from cdmw.core.mod_compatibility import hash_file
    from cdmw.services.dmm_mod_base import project_operations
    from cdmw.services.new_item_mod_base import mod_folder_payloads

    for item in plan.components:
        expected = plan.file_sources.get(item.id)
        if expected is None:
            continue
        raise_if_cancelled(stop_event, "The project build was cancelled.")
        try:
            root = component_root(plan.project_dir, item)
            current = None
            if root is not None and item.kind == "item_package":
                package = root if root.is_file() else root / str(item.document.get("file") or "")
                current = _package_source(package, stop_event)
            elif root is not None and root.is_dir() and root.resolve() == expected.root:
                hashes = {}
                for name, payload in mod_folder_payloads(root, stop_event=stop_event).items():
                    raise_if_cancelled(stop_event, "The project build was cancelled.")
                    hashes[name] = (hash_file(payload.path, stop_event) if payload.path is not None
                                    else _sha(payload.read_bytes()))
                current = _FileSource(root.resolve(), hashes, *project_operations(root))
        except (OSError, ValueError) as exc:
            raise ProjectServiceError(f"{item.title}: {exc}") from exc
        if current != expected:
            raise ProjectServiceError(f"{item.title} changed since planning. Check the project and build again.")


def execute_build(plan: BuildPlan, *, parent: Optional[Path | str] = None, dmm_install: Optional[Path | str] = None,
                  stop_event: Optional[threading.Event] = None,
                  on_log: Optional[Callable[[str], None]] = None,
                  source_project: Optional[CdmwProject] = None,
                  validate_output: Optional[Callable[[Path], None]] = None) -> BuildResult:
    """Publish the planned mod (atomically) and record its compatibility baseline.

    `dmm_install` (DMM's folder) sends it to DMM; else it goes under `parent`. A folder
    CDMW did not write is never replaced; the game folder is refused. Patch Health
    provides the original project before any audio rebasing, plus an output check."""

    from cdmw.core.atomic_file import atomic_publish_directory
    from cdmw.core.mod_compatibility import compatibility_from_payloads, game_identity, write_compatibility
    from cdmw.core.protected_roots import check_writable
    from cdmw.services.cdmwproj_service import _write_json, ensure_local
    from cdmw.services.dmm_send import write_operations

    if plan.blocked:
        raise ProjectServiceError("The project cannot be built:\n" + "\n".join(plan.problems()))
    if plan.has_deferred_packages:
        raise ProjectServiceError("This plan left the item packages out; build again to compose them.")
    log = on_log or (lambda _message: None)
    project = plan.project
    title = project.build_title
    folder, replaced = _output_folder(title, Path(parent) if parent else None,
                                      Path(dmm_install) if dmm_install else None)
    check_writable(folder)
    destination_revision = _destination_revision(plan, folder, replaced)
    folder.parent.mkdir(parents=True, exist_ok=True)
    files = dict(plan.composition.files)
    # DMM lists every folder in its mods folder, so a send stages beside that folder, not in it.
    staging_parent = folder.parent.parent if dmm_install else folder.parent
    stage = filesystem_path(staging_parent / f".cdmw-project-{uuid.uuid4().hex[:12]}")
    stage.mkdir()  # an ordinary folder inherits the destination's permissions
    try:
        for path, data in sorted(files.items()):
            raise_if_cancelled(stop_event, "The project build was cancelled.")
            target = stage.joinpath(*game_path(path).split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for path, data in files.items():
            if stage.joinpath(*game_path(path).split("/")).read_bytes() != data:
                raise ProjectServiceError(f"{path} did not read back as written.")
        requires_dlc = (any(output.requires_dlc for output in plan.outputs)
                        or any(item.kind == "ship_recipe" for item in plan.components if item.enabled))
        if plan.composition.operations:
            write_operations(stage, title, list(plan.composition.operations),
                             description=f"Shop, group and part additions of the CDMW project {project.name}.",
                             requires_dlc=requires_dlc)
        components = [{"id": item.id, "kind": item.kind, "title": item.title} for item in plan.components]
        description = f"Built by CDMW from the project {project.name}: {len(components)} component(s)."
        manifest = {
            "format": "v1", "schema_version": 1, "kind": "loose_mod", "name": title, "title": title,
            "game": "Crimson Desert", "version": "1.0", "author": "", "description": description,
            "generator": GENERATOR, "files_dir": ".", "manager_targets": ["dmm"], "structure": "loose",
            "file_count": len(files), "overrides": sorted(files),
            **({"requires_dlc": True} if requires_dlc else {}),
            PROJECT_MANIFEST_KEY: {"id": project.id, "name": project.name, "preset": plan.preset,
                                   "components": components, "witnesses": dict(sorted(plan.witnesses.items()))},
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                            encoding="utf-8")
        (stage / "modinfo.json").write_text(json.dumps({"name": title, "title": title, "version": "1.0",
                                                        "author": "", "description": description,
                                                        **({"requires_dlc": True} if requires_dlc else {})}, indent=2,
                                                       ensure_ascii=False) + "\n", encoding="utf-8")
        lines = "\n".join(f"  {path}" for path in sorted(files))
        (stage / "README.txt").write_text(f"{title}\n\n{description}\n\nFiles:\n{lines}\n", encoding="utf-8")
        raise_if_cancelled(stop_event, "The project build was cancelled.")
        context = plan.context or BuildContext()
        before = {}
        if context.read_game is not None:
            for path in files:
                raise_if_cancelled(stop_event, "The project build was cancelled.")
                before[game_path(path)] = context.read_game(path)
        identity = game_identity(context.game_root, stop_event)
        compatibility = compatibility_from_payloads(files, before, target_game=identity)
        if validate_output is not None:
            validate_output(folder)
        expected = source_project or project
        with project_commit(plan.project_dir, expected):
            _check_file_sources(plan, stop_event)
            current = _output_folder(title, Path(parent) if parent else None,
                                     Path(dmm_install) if dmm_install else None)
            if current != (folder, replaced) or _destination_revision(plan, *current) != destination_revision:
                raise ProjectServiceError("The build destination changed. Check it and build again.")
            raise_if_cancelled(stop_event, "The project build was cancelled.")
            atomic_publish_directory(stage, folder, replace_existing=replaced)
            # Publication is the commit point. Finish recording it even on a late Cancel.
            built_at = time.time()
            witness = ProjectWitness(
                {key: identity.get(key, "") for key in ("build", "executable_sha256", "paver_sha256")},
                dict(plan.witnesses), built_at)
            try:
                saved = save_project(plan.project_dir, replace(project, witness=witness), expected=expected)
            except ProjectServiceError as exc:
                raise ProjectServiceError(f"The mod was written to {folder}, but its project record was not saved. "
                                          f"{exc}") from exc
            _write_json(ensure_local(plan.project_dir) / "last_build.json",
                        {"built_at": built_at, "dmm_install": str(Path(dmm_install).resolve()) if dmm_install else "",
                         "folder": str(folder.resolve()), "title": title})
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    write_compatibility(folder, compatibility)
    log(f"Wrote {len(files)} file(s) to {folder.name}.")
    guidance = [f"Open DMM and enable \"{title}\"."]
    if plan.composition.operations:
        guidance.append(f"Also enable \"{title} (item registrations)\"; DMM lists it beside the mod.")
    guidance.append("Mount the mods in DMM, then start the game.")
    if dmm_install is None:
        guidance.insert(0, f"Copy the folder {folder.name} into DMM's mods folder.")
    return BuildResult(folder, replaced, title, tuple(sorted(files)), dmm_install is not None, tuple(guidance), saved)


__all__ = [
    "GENERATOR", "PROJECT_MANIFEST_KEY", "ArchiveGameReader", "BuildContext", "BuildPlan", "BuildResult",
    "ComponentIssue", "LooseGameReader", "check_component", "default_build_context", "execute_build", "plan_build",
]
