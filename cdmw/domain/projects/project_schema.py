"""The `cdmwproj.json` document (`cdmw_project_v1`): components, presets and paths.

A `.cdmwproj` is a folder. Its root holds `cdmwproj.json`, sorted JSON whose every file
reference is a relative POSIX path inside the folder (`components/<id>/...`,
`assets/...`). Machine-local state, such as where a linked draft lives on this PC or a
regenerable cache, is kept in `<project>/.cdmw-local/`, which carries its own
`.gitignore` and is never exported.

Each component is an envelope around the document its owning contract writes
(`cdpatch_integration.RecipeComponent.document`, `audio_edit.component_document`, the
`pbr_paint_edit` component index, ...). The envelope adds what the project decides:
enabled, stage order, a role note and preset membership. The contract's document is kept
verbatim, so the owner reads it back with its own `load_component`.

Nothing here touches the disk; `cdmw/services/cdmwproj_service.py` does.
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Iterable, Mapping, Optional, Sequence

from cdmw.core.windows_paths import is_reserved_name

PROJECT_FILE = "cdmwproj.json"
PROJECT_FORMAT = "cdmw_project_v1"
LOCAL_DIRNAME = ".cdmw-local"
COMPONENTS_DIRNAME = "components"
ASSETS_DIRNAME = "assets"
ARCHIVE_SUFFIX = ".cdmwproj.zip"
LOCAL_GITIGNORE = ("# Machine-local CDMW data (paths on this PC, caches, game baselines).\n"
                   "# Never part of a shared project.\n*\n")
MAX_NAME_LENGTH = 120
MAX_NOTE_LENGTH = 4000
MAX_COMPONENTS = 512
MAX_PRESETS = 64

#: Build stages, in the order the unified build runs them.
STAGE_STRUCTURED = "structured"
STAGE_DECLARATIVE = "declarative"
STAGE_AUDIO = "audio"
STAGE_FILES = "files"
STAGE_AUTHORING = "authoring"
STAGE_ORDER = (STAGE_STRUCTURED, STAGE_DECLARATIVE, STAGE_AUDIO, STAGE_FILES)

#: How a component's files are held.
SOURCE_ADOPTED = "adopted"
SOURCE_LINKED = "linked"
SOURCES = (SOURCE_ADOPTED, SOURCE_LINKED)

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
_DRIVE = re.compile(r"^[A-Za-z]:")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SLUG = re.compile(r"[^a-z0-9]+")
_MACHINE_PATH = re.compile(
    r"(?:\b[A-Za-z]:[\\/])|(?:^\\\\[^\\])|(?:^/(?:home|Users|mnt|media|var|tmp|root)/)|(?:%[A-Z]+%)")


class ProjectError(ValueError):
    """A project document or path is not one CDMW writes."""


@dataclass(frozen=True, slots=True)
class ComponentKind:
    kind: str
    label: str
    stage: str
    #: The unified build has a builder for it in this CDMW version.
    buildable: bool = True
    #: A forward-compatible slot whose studio has not shipped yet.
    planned: bool = False
    #: Plan item that owns the kind.
    owner: str = ""


#: Every component kind a project may hold. Unknown kinds are kept verbatim but never built.
COMPONENT_KINDS: Mapping[str, ComponentKind] = {item.kind: item for item in (
    ComponentKind("patch_recipe", "Table recipe (.cdpatch)", STAGE_STRUCTURED, owner="#5"),
    ComponentKind("atmosphere_edit", "Atmosphere & Weather edits", STAGE_DECLARATIVE, owner="#4"),
    ComponentKind("ui_hud_edit", "UI & HUD edits", STAGE_DECLARATIVE, owner="#2"),
    ComponentKind("audio_edit", "Audio & Voiceover edits", STAGE_AUDIO, owner="#1"),
    ComponentKind("built_mesh_mod", "Built Mesh Editor mod", STAGE_FILES),
    ComponentKind("item_package", "Item package (.cdmw)", STAGE_FILES),
    ComponentKind("loose_files", "Mod files", STAGE_FILES),
    ComponentKind("texture_edit", "Texture edits", STAGE_FILES),
    ComponentKind("placement_edit", "Placement edits", STAGE_FILES),
    ComponentKind("speed_prefab_edit", "Speed & prefab edits", STAGE_FILES),
    ComponentKind("translation_edit", "Translation edits", STAGE_FILES),
    ComponentKind("mesh_draft", "Mesh Editor draft", STAGE_AUTHORING, buildable=False),
    ComponentKind("pbr_paint_edit", "3D PBR Paint layers", STAGE_AUTHORING, buildable=False, owner="#8c"),
    ComponentKind("combat_moveset_edit", "Combat & moveset edits", STAGE_FILES, buildable=False, planned=True,
                  owner="#7"),
    ComponentKind("morph_refit_edit", "Outfit refit", STAGE_FILES, buildable=False, planned=True, owner="#8b"),
    ComponentKind("housing_recipe", "Housing recipe", STAGE_DECLARATIVE, buildable=False, planned=True,
                  owner="#8a"),
    ComponentKind("ship_recipe", "Ship parts recipe", STAGE_DECLARATIVE, owner="#8a"),
)}


def kind_info(kind: str) -> ComponentKind:
    """The registry row for `kind`; an unknown kind reads as a non-buildable file component."""

    return COMPONENT_KINDS.get(kind) or ComponentKind(kind, kind.replace("_", " ").capitalize() or "Unknown",
                                                      STAGE_FILES, buildable=False)


# --------------------------------------------------------------------------- paths


def project_relative_path(text: object, *, allow_local: bool = False) -> str:
    """A path inside the project: relative POSIX, no `..`, no drive, no `.cdmw-local`
    (unless `allow_local`). Returned unchanged when it is one."""

    value = str(text or "")
    pure = PurePosixPath(value)
    if (not value or "\\" in value or value.startswith("/") or _DRIVE.match(value) or ":" in value
            or _CONTROL.search(value) or pure.is_absolute()
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ProjectError(f"{value!r} is not a path inside the project.")
    if not allow_local and value.split("/", 1)[0].casefold() == LOCAL_DIRNAME:
        raise ProjectError(f"{value} is in {LOCAL_DIRNAME}/, which stays on this PC.")
    return value


def game_path(text: object) -> str:
    """A game file path as CDMW keys it: lower-case POSIX, relative, no `..` or drive."""

    value = str(text or "").replace("\\", "/").strip().strip("/")
    parts = value.split("/")
    if not value or _DRIVE.match(value) or ":" in value or _CONTROL.search(value) or any(
            part in ("", ".", "..") for part in parts):
        raise ProjectError(f"{text!r} is not a game file path.")
    return "/".join(parts).lower()


def find_machine_paths(value: object, *, limit: int = 20) -> tuple[str, ...]:
    """Strings in a JSON-like value that look like paths on someone's PC (drive letters,
    UNC shares, home folders, environment variables)."""

    found: list[str] = []

    def walk(item: object) -> None:
        if len(found) >= limit:
            return
        if isinstance(item, str):
            if _MACHINE_PATH.search(item):
                found.append(item)
        elif isinstance(item, Mapping):
            for key, child in item.items():
                walk(key)
                walk(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                walk(child)

    walk(value)
    return tuple(found)


def machine_paths_in_text(name: str, text: str) -> tuple[str, ...]:
    """The same for a text file. JSON (`.json`, `.cdpatch`) is judged by its values, not its
    spelling: a line break is written `\\n`, so `Plan B:` before one would read as a drive."""

    if PurePosixPath(name).suffix.lower() in (".json", ".cdpatch"):
        try:
            return find_machine_paths(json.loads(text.removeprefix("\ufeff"), object_pairs_hook=list))
        except (ValueError, RecursionError):
            pass
    return find_machine_paths(text.splitlines())


def component_folder(component_id: str) -> str:
    """Where an adopted component keeps its files."""

    return f"{COMPONENTS_DIRNAME}/{component_id}"


# --------------------------------------------------------------------------- the document


def clean_name(value: object, *, default: str = "") -> str:
    text = " ".join(str(value or "").split())[:MAX_NAME_LENGTH]
    return text or default


def new_component_id(title: str, taken: Iterable[str]) -> str:
    """A stable, readable component id: the title's letters and digits plus a number. It names
    a folder, so a Windows device name (`aux`, `con`, `com1`) gets a longer id."""

    used = set(taken)
    stem = _SLUG.sub("-", str(title or "").casefold()).strip("-")[:40] or "component"
    if not stem[0].isalnum():
        stem = "c" + stem
    if is_reserved_name(stem):
        stem = f"component-{stem}"
    candidate, number = stem, 2
    while candidate in used:
        candidate, number = f"{stem}-{number}", number + 1
    return candidate


@dataclass(frozen=True, slots=True)
class ComponentSource:
    type: str = SOURCE_ADOPTED
    #: Adopted: the component folder (relative). Linked: empty.
    path: str = ""
    #: Linked: what it points at, as Drafts & Mods lists it (no machine path).
    saved_work_kind: str = ""
    row_id: str = ""
    display_name: str = ""

    def document(self) -> dict:
        if self.type == SOURCE_LINKED:
            return {"display_name": self.display_name, "row_id": self.row_id,
                    "saved_work_kind": self.saved_work_kind, "type": SOURCE_LINKED}
        return {"path": self.path, "type": SOURCE_ADOPTED}


@dataclass(frozen=True, slots=True)
class ProjectComponent:
    id: str
    kind: str
    title: str
    enabled: bool = True
    order: int = 0
    role: str = ""
    source: ComponentSource = field(default_factory=ComponentSource)
    #: The owning contract's own document, verbatim.
    document: Mapping[str, object] = field(default_factory=dict)

    @property
    def info(self) -> ComponentKind:
        return kind_info(self.kind)

    @property
    def linked(self) -> bool:
        return self.source.type == SOURCE_LINKED

    def to_document(self) -> dict:
        return {"document": _plain(self.document), "enabled": bool(self.enabled), "id": self.id, "kind": self.kind,
                "order": int(self.order), "role": self.role, "source": self.source.document(), "title": self.title}


@dataclass(frozen=True, slots=True)
class BuildPreset:
    name: str
    components: tuple[str, ...] = ()

    def to_document(self) -> dict:
        return {"components": sorted(self.components), "name": self.name}


@dataclass(frozen=True, slots=True)
class ProjectWitness:
    """The game a project was last built against: its identity and the SHA-256 of every
    shipped file the build read (game-source witnesses; never the bytes)."""

    target_game: Mapping[str, object] = field(default_factory=dict)
    files: Mapping[str, str] = field(default_factory=dict)
    built_at: float = 0.0

    def to_document(self) -> dict:
        return {"built_at": float(self.built_at), "files": dict(sorted(self.files.items())),
                "target_game": {key: self.target_game[key] for key in sorted(self.target_game)}}


@dataclass(frozen=True, slots=True)
class CdmwProject:
    id: str
    name: str
    components: tuple[ProjectComponent, ...] = ()
    presets: tuple[BuildPreset, ...] = ()
    active_preset: str = ""
    #: game path -> the component whose bytes win a binary collision.
    priority_winners: Mapping[str, str] = field(default_factory=dict)
    witness: ProjectWitness = field(default_factory=ProjectWitness)
    notes: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    #: The title the unified mod is built under ("" = the project name).
    mod_title: str = ""

    def component(self, component_id: str) -> Optional[ProjectComponent]:
        return next((item for item in self.components if item.id == component_id), None)

    def preset(self, name: str) -> Optional[BuildPreset]:
        return next((item for item in self.presets if item.name == name), None)

    @property
    def build_title(self) -> str:
        return self.mod_title or self.name

    def to_document(self) -> dict:
        components = sorted(self.components, key=lambda item: (item.order, item.id))
        return {
            "active_preset": self.active_preset,
            "components": [item.to_document() for item in components],
            "created_at": float(self.created_at),
            "format": PROJECT_FORMAT,
            "id": self.id,
            "mod_title": self.mod_title,
            "name": self.name,
            "notes": self.notes,
            "presets": [item.to_document() for item in sorted(self.presets, key=lambda item: item.name.casefold())],
            "priority_winners": dict(sorted(self.priority_winners.items())),
            "updated_at": float(self.updated_at),
            "witness": self.witness.to_document(),
        }


def _plain(value: object) -> object:
    """A JSON-ready deep copy (mappings with string keys, lists for sequences)."""

    if isinstance(value, Mapping):
        return {str(key): _plain(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(child) for child in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ProjectError(f"{type(value).__name__} cannot be stored in a project.")


def new_project(name: str, *, now: Optional[float] = None) -> CdmwProject:
    stamp = time.time() if now is None else float(now)
    return CdmwProject(uuid.uuid4().hex, clean_name(name, default="Project"), created_at=stamp, updated_at=stamp,
                       presets=(BuildPreset("Full Mod"),))


def _stamp(value: object) -> float:
    try:
        stamp = float(value or 0.0)
    except (TypeError, ValueError, OverflowError):
        stamp = math.nan
    if not math.isfinite(stamp):
        raise ProjectError(f"{str(value)[:80]} is not a time a project records.")
    return stamp


def _source(value: object) -> ComponentSource:
    if not isinstance(value, Mapping):
        raise ProjectError("A component has no source.")
    kind = str(value.get("type") or "")
    if kind == SOURCE_LINKED:
        return ComponentSource(SOURCE_LINKED, "", str(value.get("saved_work_kind") or ""),
                               str(value.get("row_id") or ""), clean_name(value.get("display_name")))
    if kind == SOURCE_ADOPTED:
        return ComponentSource(SOURCE_ADOPTED, project_relative_path(value.get("path")))
    raise ProjectError(f"{kind!r} is not a component source.")


def component_from_document(value: object) -> ProjectComponent:
    if not isinstance(value, Mapping):
        raise ProjectError("A component is not a JSON object.")
    component_id = str(value.get("id") or "")
    if not _ID.match(component_id):
        raise ProjectError(f"{component_id!r} is not a component id.")
    kind = str(value.get("kind") or "")
    if not kind or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", kind):
        raise ProjectError(f"{component_id}: {kind!r} is not a component kind.")
    document = value.get("document") or {}
    if not isinstance(document, Mapping):
        raise ProjectError(f"{component_id}: its document is not a JSON object.")
    order = value.get("order", 0)
    if isinstance(order, bool) or not isinstance(order, int):
        raise ProjectError(f"{component_id}: its order is not a whole number.")
    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ProjectError(f"{component_id}: enabled must be true or false.")
    return ProjectComponent(component_id, kind, clean_name(value.get("title"), default=component_id), enabled, order,
                            str(value.get("role") or "")[:MAX_NOTE_LENGTH], _source(value.get("source")),
                            _plain(document))


def project_from_document(value: object) -> CdmwProject:
    """A `cdmwproj.json` document read back and checked; raises `ProjectError`."""

    if not isinstance(value, Mapping) or value.get("format") != PROJECT_FORMAT:
        raise ProjectError(f"This is not a {PROJECT_FORMAT} project.")
    project_id = str(value.get("id") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", project_id):
        raise ProjectError("The project has no id.")
    raw_components = value.get("components") or []
    if not isinstance(raw_components, list) or len(raw_components) > MAX_COMPONENTS:
        raise ProjectError("The project's components are not a list CDMW reads.")
    components = tuple(component_from_document(item) for item in raw_components)
    ids = [item.id for item in components]
    if len(set(ids)) != len(ids):
        raise ProjectError("Two components share an id.")
    raw_presets = value.get("presets") or []
    if not isinstance(raw_presets, list) or len(raw_presets) > MAX_PRESETS:
        raise ProjectError("The project's presets are not a list CDMW reads.")
    presets = []
    for item in raw_presets:
        if not isinstance(item, Mapping):
            raise ProjectError("A preset is not a JSON object.")
        name = clean_name(item.get("name"))
        members = item.get("components") or []
        if not name or not isinstance(members, list) or any(not isinstance(member, str) for member in members):
            raise ProjectError("A preset has no name or no component list.")
        presets.append(BuildPreset(name, tuple(sorted(set(members) & set(ids)))))
    if len({preset.name for preset in presets}) != len(presets):
        raise ProjectError("Two presets share a name.")
    winners = value.get("priority_winners") or {}
    if not isinstance(winners, Mapping):
        raise ProjectError("The project's priority winners are not a JSON object.")
    priority = {}
    for path, owner in winners.items():
        if str(owner) in ids:
            priority[game_path(path)] = str(owner)
    witness = value.get("witness") or {}
    if not isinstance(witness, Mapping):
        raise ProjectError("The project's build witness is not a JSON object.")
    files = witness.get("files") or {}
    target = witness.get("target_game") or {}
    if not isinstance(files, Mapping) or not isinstance(target, Mapping):
        raise ProjectError("The project's build witness is not one CDMW writes.")
    clean_files = {}
    for path, digest in files.items():
        if not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
            raise ProjectError(f"The witness for {path} is not a SHA-256.")
        clean_files[game_path(path)] = str(digest)
    active = clean_name(value.get("active_preset"))
    return CdmwProject(
        project_id, clean_name(value.get("name"), default="Project"), components, tuple(presets),
        active if any(preset.name == active for preset in presets) else "", priority,
        ProjectWitness({str(key): _plain(child) for key, child in target.items()}, clean_files,
                       _stamp(witness.get("built_at"))),
        str(value.get("notes") or "")[:MAX_NOTE_LENGTH], _stamp(value.get("created_at")),
        _stamp(value.get("updated_at")), clean_name(value.get("mod_title")))


# --------------------------------------------------------------------------- editing


def add_component(project: CdmwProject, component: ProjectComponent) -> CdmwProject:
    if project.component(component.id) is not None:
        raise ProjectError(f"The project already has a component {component.id}.")
    if len(project.components) >= MAX_COMPONENTS:
        raise ProjectError(f"A project holds at most {MAX_COMPONENTS} components.")
    order = component.order or (max((item.order for item in project.components), default=0) + 10)
    added = replace(component, order=order)
    presets = tuple(replace(preset, components=tuple(sorted({*preset.components, added.id})))
                    if preset.name == "Full Mod" else preset for preset in project.presets)
    return replace(project, components=(*project.components, added), presets=presets)


def remove_component(project: CdmwProject, component_id: str) -> CdmwProject:
    return replace(
        project,
        components=tuple(item for item in project.components if item.id != component_id),
        presets=tuple(replace(preset, components=tuple(member for member in preset.components
                                                       if member != component_id)) for preset in project.presets),
        priority_winners={path: owner for path, owner in project.priority_winners.items() if owner != component_id},
    )


def set_enabled(project: CdmwProject, component_id: str, enabled: bool) -> CdmwProject:
    if project.component(component_id) is None:
        raise ProjectError(f"The project has no component {component_id}.")
    return replace(project, components=tuple(replace(item, enabled=bool(enabled)) if item.id == component_id else item
                                             for item in project.components))


def move_component(project: CdmwProject, component_id: str, step: int) -> CdmwProject:
    """Move a component earlier (`step` < 0) or later in the stage order."""

    ordered = sorted(project.components, key=lambda item: (item.order, item.id))
    index = next((number for number, item in enumerate(ordered) if item.id == component_id), None)
    if index is None:
        raise ProjectError(f"The project has no component {component_id}.")
    target = max(0, min(len(ordered) - 1, index + step))
    item = ordered.pop(index)
    ordered.insert(target, item)
    return replace(project, components=tuple(replace(entry, order=(number + 1) * 10)
                                             for number, entry in enumerate(ordered)))


def set_preset(project: CdmwProject, name: str, components: Sequence[str]) -> CdmwProject:
    name = clean_name(name)
    if not name:
        raise ProjectError("Name the preset.")
    ids = {item.id for item in project.components}
    members = tuple(sorted(set(components) & ids))
    kept = tuple(preset for preset in project.presets if preset.name != name)
    if len(kept) >= MAX_PRESETS:
        raise ProjectError(f"A project holds at most {MAX_PRESETS} presets.")
    return replace(project, presets=(*kept, BuildPreset(name, members)))


def set_priority_winner(project: CdmwProject, path: str, component_id: str) -> CdmwProject:
    key = game_path(path)
    winners = dict(project.priority_winners)
    if not component_id:
        winners.pop(key, None)
    else:
        if project.component(component_id) is None:
            raise ProjectError(f"The project has no component {component_id}.")
        winners[key] = component_id
    return replace(project, priority_winners=winners)


def selected_components(project: CdmwProject, preset: Optional[str] = None) -> tuple[ProjectComponent, ...]:
    """The components a build includes, in stage order: enabled ones, and with a preset
    only those the preset names. `preset=None` uses the project's active preset."""

    name = project.active_preset if preset is None else preset
    chosen = project.preset(name) if name else None
    if name and chosen is None:
        raise ProjectError(f"The project has no preset {name}.")
    members = set(chosen.components) if chosen is not None else None
    picked = [item for item in project.components if item.enabled and (members is None or item.id in members)]
    stage_rank = {stage: number for number, stage in enumerate((*STAGE_ORDER, STAGE_AUTHORING))}
    return tuple(sorted(picked, key=lambda item: (stage_rank.get(item.info.stage, len(stage_rank)), item.order,
                                                  item.id)))


__all__ = [
    "ARCHIVE_SUFFIX", "ASSETS_DIRNAME", "COMPONENTS_DIRNAME", "COMPONENT_KINDS", "LOCAL_DIRNAME", "LOCAL_GITIGNORE",
    "PROJECT_FILE", "PROJECT_FORMAT", "SOURCE_ADOPTED", "SOURCE_LINKED", "STAGE_AUDIO", "STAGE_AUTHORING",
    "STAGE_DECLARATIVE", "STAGE_FILES", "STAGE_ORDER", "STAGE_STRUCTURED", "BuildPreset", "CdmwProject",
    "ComponentKind", "ComponentSource", "ProjectComponent", "ProjectError", "ProjectWitness", "add_component",
    "clean_name", "component_folder", "component_from_document", "find_machine_paths", "game_path", "kind_info",
    "machine_paths_in_text", "move_component", "new_component_id", "new_project", "project_from_document",
    "project_relative_path", "remove_component", "selected_components", "set_enabled", "set_preset",
    "set_priority_winner",
]
