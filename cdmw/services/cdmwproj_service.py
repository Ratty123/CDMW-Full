"""`.cdmwproj` project workspaces on disk (plan `#6` M1).

A project is a folder rooted at `cdmwproj.json` (`cdmw_project_v1`, see
`cdmw/domain/projects/project_schema.py`). This module creates, opens and saves it,
adds components (adopting their files into `components/<id>/` or linking a Drafts &
Mods row in place), upgrades a `projects.json` tag into a workspace, and writes and
reads the portable `.cdmwproj.zip`.

Machine-local state never leaves `<project>/.cdmw-local/` (with its own `.gitignore`):
where a linked row lives on this PC (`bindings.json`), a Mesh Editor draft's game
baseline, the last import's rebinding report. The unified build is
`cdmw/services/cdmwproj_build.py`.

Nothing here reads or writes the game folder or DMM's files; a project folder inside the
game folder is refused (`protected_roots.check_writable`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
import uuid
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.filesystem import filesystem_path, resolve_logical_path
from cdmw.core.windows_paths import is_junction
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.projects.project_schema import (
    ARCHIVE_SUFFIX,
    COMPONENTS_DIRNAME,
    LOCAL_DIRNAME,
    LOCAL_GITIGNORE,
    PROJECT_FILE,
    SOURCE_ADOPTED,
    SOURCE_LINKED,
    STAGE_FILES,
    CdmwProject,
    ComponentSource,
    ProjectComponent,
    ProjectError,
    add_component,
    component_folder,
    find_machine_paths,
    game_path,
    machine_paths_in_text,
    new_component_id,
    new_project,
    project_from_document,
    project_relative_path,
)

WORKSPACES_INDEX_NAME = "cdmwproj_workspaces.json"
WORKSPACES_INDEX_FORMAT = "cdmw_project_workspaces_v1"
BINDINGS_FILE = "bindings.json"
REBIND_FILE = "rebind.json"
MAX_ARCHIVE_MEMBERS = 50_000
MAX_ARCHIVE_BYTES = 4 * 1024 * 1024 * 1024
MAX_MEMBER_BYTES = 1024 * 1024 * 1024
#: Text files a portable copy scans for paths on this PC.
_TEXT_SUFFIXES = (".json", ".xml", ".txt", ".cdpatch", ".css", ".html", ".thtml", ".md", ".ini", ".cfg")
#: Draft files that hold the shipped game file or machine-local session state.
_DRAFT_LOCAL_PARTS = ("baseline", LOCAL_DIRNAME, "pbr_paint_cache")
_LOCK = threading.RLock()


class ProjectServiceError(ProjectError):
    """A project operation was refused; the message says why."""


# --------------------------------------------------------------------------- folders


def project_file(project_dir: Path | str) -> Path:
    return Path(project_dir) / PROJECT_FILE


def is_project_dir(path: Path | str) -> bool:
    return project_file(path).is_file()


def _is_link(path: Path) -> bool:
    return path.is_symlink() or is_junction(path)


def _check_folder(project_dir: Path) -> Path:
    from cdmw.core.protected_roots import check_writable

    root = Path(project_dir).expanduser()
    if _is_link(root):
        raise ProjectServiceError(f"{root} is a link; choose the project folder itself.")
    try:
        check_writable(root)
    except (OSError, ValueError) as exc:
        raise ProjectServiceError(str(exc)) from exc
    return root


def resolve_inside(project_dir: Path | str, relative: str, *, allow_local: bool = False) -> Path:
    """`relative` under the project; no part of the way may be a link or a junction."""

    root = Path(project_dir)
    text = project_relative_path(relative, allow_local=allow_local)
    current = root
    for part in PurePosixPath(text).parts:
        current = current / part
        if _is_link(current):
            raise ProjectServiceError(f"{text} goes through a link; a project keeps its own files.")
    resolved = current.resolve()
    base = root.resolve()
    if os.path.commonpath([str(resolved), str(base)]) != str(base):
        raise ProjectServiceError(f"{text} is outside the project.")
    return current


def ensure_local(project_dir: Path | str) -> Path:
    """`<project>/.cdmw-local/` with its `.gitignore` (machine-local data stays out of VCS)."""

    local = Path(project_dir) / LOCAL_DIRNAME
    if _is_link(local):
        raise ProjectServiceError(f"{LOCAL_DIRNAME} is a link; CDMW keeps it as a plain folder.")
    local.mkdir(parents=True, exist_ok=True)
    ignore = local / ".gitignore"
    if not ignore.is_file() or ignore.read_text(encoding="utf-8") != LOCAL_GITIGNORE:
        ignore.write_text(LOCAL_GITIGNORE, encoding="utf-8")
    return local


def _write_json(path: Path, payload: object) -> None:
    from cdmw.core.atomic_file import atomic_write_text

    atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _read_json(path: Path, *, limit: int = 16 * 1024 * 1024) -> object:
    if _is_link(path):
        raise ProjectServiceError(f"{path.name} is a link.")
    if path.stat().st_size > limit:
        raise ProjectServiceError(f"{path.name} is too large.")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def create_project(project_dir: Path | str, name: str, *, draft_root: Optional[Path | str] = None) -> CdmwProject:
    """A new, empty project folder (an existing empty folder may be used)."""

    root = _check_folder(Path(project_dir))
    if root.exists():
        if not root.is_dir():
            raise ProjectServiceError(f"{root} is a file.")
        if any(root.iterdir()):
            raise ProjectServiceError(f"{root} is not empty; choose an empty folder for the new project.")
    root.mkdir(parents=True, exist_ok=True)
    project = new_project(name)
    save_project(root, project, touch=False)
    if draft_root is not None:
        register_workspace(draft_root, root, project)
    return project


def open_project(project_dir: Path | str) -> CdmwProject:
    root = Path(project_dir)
    path = project_file(root)
    if not path.is_file():
        raise ProjectServiceError(f"{root} holds no {PROJECT_FILE}.")
    try:
        project = project_from_document(_read_json(path))
    except (OSError, ValueError) as exc:
        raise ProjectServiceError(f"{PROJECT_FILE} cannot be read: {exc}") from exc
    return project


@contextmanager
def project_commit(project_dir: Path | str, expected: Optional[CdmwProject]):
    """Keep cooperating writers out between checking the source document and committing.

    Compare the persisted form, including component documents and presets. File timestamps
    alone cannot distinguish two same-sized saves in the same clock tick.
    """
    with _LOCK:
        if expected is not None:
            baseline = project_from_document(expected.to_document()).to_document()
            if open_project(project_dir).to_document() != baseline:
                raise ProjectServiceError("The project changed. Reopen it and try again.")
        yield


def save_project(project_dir: Path | str, project: CdmwProject, *, touch: bool = True,
                 expected: Optional[CdmwProject] = None) -> CdmwProject:
    """Write `cdmwproj.json` atomically (sorted keys, relative paths only)."""

    root = _check_folder(Path(project_dir))
    if touch:
        project = replace(project, updated_at=time.time())
    document = project.to_document()
    leaked = find_machine_paths(document)
    if leaked:
        raise ProjectServiceError(f"The project would record a path on this PC ({leaked[0]}); it was not saved.")
    with project_commit(root, expected):
        ensure_local(root)
        _write_json(project_file(root), document)
    return project


# --------------------------------------------------------------------------- the workspaces this PC knows


def workspaces_index_path(draft_root: Path | str) -> Path:
    return Path(draft_root).expanduser() / WORKSPACES_INDEX_NAME


@dataclass(frozen=True, slots=True)
class KnownWorkspace:
    project_id: str
    name: str
    folder: Path
    available: bool


def _read_index(draft_root: Path | str) -> tuple[list[dict], str]:
    """The index's workspaces and its Active Project folder ("" when none)."""

    path = workspaces_index_path(draft_root)
    try:
        payload = _read_json(path) if path.is_file() else {}
    except (OSError, ValueError):
        payload = {}
    if not isinstance(payload, Mapping) or payload.get("format") != WORKSPACES_INDEX_FORMAT:
        return [], ""
    records = [dict(item) for item in payload.get("workspaces") or () if isinstance(item, Mapping)]
    return records, str(payload.get("active") or "")


def _read_workspaces(draft_root: Path | str) -> list[dict]:
    return _read_index(draft_root)[0]


def _write_index(draft_root: Path | str, records: list[dict], active: str) -> None:
    payload: dict[str, object] = {"format": WORKSPACES_INDEX_FORMAT,
                                  "workspaces": sorted(records, key=lambda r: str(r.get("path") or ""))}
    if active:
        payload["active"] = active
    _write_json(workspaces_index_path(draft_root), payload)


def register_workspace(draft_root: Path | str, project_dir: Path | str, project: CdmwProject, *,
                       active: bool = True) -> None:
    """Remember a project folder on this PC. `active` also makes it the Active Project, the
    one the studios' "Add to Active Project" adds to."""

    folder = str(Path(project_dir).expanduser().resolve())
    with _LOCK:
        records, current = _read_index(draft_root)
        records = [item for item in records if str(item.get("path") or "").casefold() != folder.casefold()]
        records.append({"id": project.id, "name": project.name, "path": folder})
        _write_index(draft_root, records, folder if active else current)


def forget_workspace(draft_root: Path | str, project_dir: Path | str) -> None:
    folder = str(Path(project_dir).expanduser().resolve()).casefold()
    with _LOCK:
        records, current = _read_index(draft_root)
        records = [item for item in records if str(item.get("path") or "").casefold() != folder]
        _write_index(draft_root, records, "" if current.casefold() == folder else current)


def active_workspace(draft_root: Path | str) -> Optional[Path]:
    """The Active Project: the project folder last opened in Drafts & Mods, if it still is one."""

    if not str(draft_root or "").strip():
        return None
    _records, active = _read_index(draft_root)
    if not active:
        return None
    folder = Path(active)
    return folder if is_project_dir(folder) else None


def project_stamp(project_dir: Path | str) -> Optional[tuple[int, int]]:
    """`cdmwproj.json`'s (mtime_ns, size). A copy of the project read at one stamp is
    stale once the stamp moves: something else saved the project meanwhile."""

    try:
        info = project_file(project_dir).stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def list_workspaces(draft_root: Path | str) -> tuple[KnownWorkspace, ...]:
    """The project folders CDMW has opened on this PC (small JSON only)."""

    found = []
    for item in _read_workspaces(draft_root):
        text = str(item.get("path") or "")
        if not text:
            continue
        folder = Path(text)
        found.append(KnownWorkspace(str(item.get("id") or ""), str(item.get("name") or folder.name), folder,
                                    is_project_dir(folder)))
    return tuple(sorted(found, key=lambda item: item.name.casefold()))


# --------------------------------------------------------------------------- bindings (linked components)


def _bindings_path(project_dir: Path | str) -> Path:
    return Path(project_dir) / LOCAL_DIRNAME / BINDINGS_FILE


def read_bindings(project_dir: Path | str) -> dict[str, str]:
    path = _bindings_path(project_dir)
    try:
        payload = _read_json(path) if path.is_file() else {}
    except (OSError, ValueError):
        return {}
    components = payload.get("components") if isinstance(payload, Mapping) else None
    if not isinstance(components, Mapping):
        return {}
    return {str(key): str(value.get("path") or "") for key, value in components.items() if isinstance(value, Mapping)}


def _write_binding(project_dir: Path | str, component_id: str, target: Optional[Path]) -> None:
    with _LOCK:
        bindings = read_bindings(project_dir)
        if target is None:
            bindings.pop(component_id, None)
        else:
            bindings[component_id] = str(Path(target).expanduser().resolve())
        ensure_local(project_dir)
        _write_json(_bindings_path(project_dir),
                    {"components": {key: {"path": value} for key, value in sorted(bindings.items())}})


def component_root(project_dir: Path | str, component: ProjectComponent) -> Optional[Path]:
    """Where a component's files are: its folder in the project, or (linked) on this PC."""

    if component.source.type == SOURCE_LINKED:
        bound = read_bindings(project_dir).get(component.id)
        return Path(bound) if bound else None
    if not component.source.path:
        return None
    return resolve_inside(project_dir, component.source.path)


# --------------------------------------------------------------------------- adding components


@contextmanager
def _new_component_folder(root: Path, project: CdmwProject, title: str):
    """Claim a new directory. Removed components keep their old directories indefinitely."""
    _check_folder(root)
    taken = {item.id for item in project.components}
    components = resolve_inside(root, COMPONENTS_DIRNAME)
    components.mkdir(exist_ok=True)
    for parent in (components, resolve_inside(root, f"{LOCAL_DIRNAME}/{COMPONENTS_DIRNAME}", allow_local=True)):
        if parent.is_dir():
            taken.update(path.name.casefold() for path in parent.iterdir())
    while True:
        component_id = new_component_id(title, taken)
        folder = component_folder(component_id)
        target = resolve_inside(root, folder)
        try:
            target.mkdir()
        except FileExistsError:  # Another add reserved this name while we were choosing it.
            taken.add(component_id)
        else:
            break
    try:
        yield component_id, folder, target
    except BaseException:
        shutil.rmtree(filesystem_path(target), ignore_errors=True)
        raise


def _copy_file(source: Path, target: Path) -> None:
    """`shutil.copy2` for a project's files, whose paths can pass Windows' 260 characters."""

    shutil.copy2(filesystem_path(source), filesystem_path(target))


def _copy_tree(source: Path, target: Path, *, skip: Callable[[PurePosixPath], bool] = lambda _p: False,
               stop_event: Optional[threading.Event] = None) -> int:
    """Copy plain files; refuse links; `skip` sees each path relative to `source`."""

    if _is_link(source):
        raise ProjectServiceError(f"{source} is a link; CDMW copies plain folders only.")
    src, dst = resolve_logical_path(source), resolve_logical_path(target)
    if dst.is_relative_to(src) or src.is_relative_to(dst):
        raise ProjectServiceError("A component's source and destination folders overlap.")
    source, target = filesystem_path(source), filesystem_path(target)
    count = 0
    for path in sorted(source.rglob("*")):
        raise_if_cancelled(stop_event, "Adding the component was cancelled.")
        relative = PurePosixPath(path.relative_to(source).as_posix())
        if skip(relative):
            continue
        if _is_link(path):
            raise ProjectServiceError(f"{relative} is a link; CDMW copies plain files only.")
        destination = target.joinpath(*relative.parts)
        if path.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        elif path.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
            count += 1
        else:  # leaving it out would make an incomplete copy look finished
            raise ProjectServiceError(f"{relative} cannot be read.")
    return count


def _skip_local(relative: PurePosixPath) -> bool:
    return bool(relative.parts) and relative.parts[0] in _DRAFT_LOCAL_PARTS


def add_document_component(project_dir: Path | str, project: CdmwProject, kind: str, title: str,
                           document: Mapping[str, object], *, role: str = "") -> tuple[CdmwProject, ProjectComponent]:
    """A declarative component (recipe or edit document) whose files already sit in the
    project. The owner's loader checks it before it is added."""

    root = Path(project_dir)
    component_id = new_component_id(title, (item.id for item in project.components))
    folder = component_folder(component_id)
    resolve_inside(root, folder).mkdir(parents=True, exist_ok=True)
    component = ProjectComponent(component_id, kind, title or component_id, True, 0, role,
                                 ComponentSource(SOURCE_ADOPTED, folder), dict(document))
    from cdmw.services.cdmwproj_build import check_component

    check_component(root, component)
    updated = add_component(project, component)
    return save_project(root, updated, expected=project), updated.component(component_id)


STUDIO_ROLE_PREFIX = "studio:"


@dataclass(frozen=True)
class StudioAddResult:
    project_dir: Path
    project: CdmwProject
    component: ProjectComponent
    #: The earlier component from the same studio with the same title that this replaced.
    replaced: Optional[ProjectComponent] = None


def add_studio_component(
    project_dir: Path | str,
    kind: str,
    title: str,
    make: Callable[[str, str], tuple[Mapping[str, object], Mapping[str, bytes]]],
    *,
    studio: str,
    stop_event: Optional[threading.Event] = None,
) -> StudioAddResult:
    """Add a studio's edits to a project as one component, read, added and saved in one step.

    `make(component_id, folder)` returns the owner's document and the files it names, as
    {project-relative path under `folder`: bytes}. The project is read from disk here (never
    from a copy a page holds), so a component another tool added meanwhile is kept. Adding
    again from the same studio under the same title replaces that component in place: same
    order, enabled state and presets. A failed check leaves the project as it was."""

    root = Path(project_dir)
    title = str(title or "").strip() or kind
    role = STUDIO_ROLE_PREFIX + str(studio)
    with _LOCK:
        project = open_project(root)
        previous = next((item for item in project.components if item.kind == kind and item.role == role
                         and item.title.casefold() == title.casefold()), None)
        with _new_component_folder(root, project, title) as (component_id, folder, target):
            document, files = make(component_id, folder)
            for relative, data in sorted(files.items()):
                raise_if_cancelled(stop_event, "Adding to the project was cancelled.")
                path = resolve_inside(root, relative)
                if os.path.commonpath([str(path.resolve()), str(target.resolve())]) != str(target.resolve()):
                    raise ProjectServiceError(f"{relative} is outside the component's folder.")
                path = filesystem_path(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(bytes(data))
            component = ProjectComponent(component_id, kind, title, True, 0, role,
                                         ComponentSource(SOURCE_ADOPTED, folder), dict(document))
            from cdmw.services.cdmwproj_build import check_component

            check_component(root, component)
            raise_if_cancelled(stop_event, "Adding to the project was cancelled.")
            if previous is not None:
                component = replace(component, enabled=previous.enabled, order=previous.order)
                updated = replace(
                    project,
                    components=tuple(component if item.id == previous.id else item for item in project.components),
                    presets=tuple(replace(preset, components=tuple(sorted(
                        component_id if member == previous.id else member for member in preset.components)))
                        for preset in project.presets),
                    priority_winners={path: (component_id if owner == previous.id else owner)
                                      for path, owner in project.priority_winners.items()})
            else:
                updated = add_component(project, component)
            saved = save_project(root, updated, expected=project)
        if previous is not None and previous.source.type == SOURCE_ADOPTED and previous.source.path:
            old = resolve_inside(root, previous.source.path)
            if old.is_dir() and PurePosixPath(previous.source.path).parts[:1] == (COMPONENTS_DIRNAME,):
                shutil.rmtree(old, ignore_errors=True)
    return StudioAddResult(root, saved, saved.component(component_id), previous)


def add_recipe_file(project_dir: Path | str, project: CdmwProject, recipe_file: Path | str,
                    *, title: str = "") -> tuple[CdmwProject, ProjectComponent]:
    """Adopt a `.cdpatch` recipe file as a `patch_recipe` component (#5 contract)."""

    from cdmw.services.cdpatch_integration import PATCH_RECIPE, describe_component
    from cdmw.services.cdpatch_service import CdpatchServiceError, read_recipe

    root = Path(project_dir)
    source = Path(recipe_file)
    try:
        recipe = read_recipe(source)
    except (CdpatchServiceError, OSError, ValueError) as exc:
        raise ProjectServiceError(str(exc)) from exc
    name = title or recipe.title or source.stem
    with _new_component_folder(root, project, name) as (component_id, folder, target_dir):
        target = target_dir / re.sub(r"[^A-Za-z0-9._-]+", "-", source.name)
        _copy_file(source, target)
        try:
            described = describe_component(root, target)
        except CdpatchServiceError as exc:
            raise ProjectServiceError(str(exc)) from exc
        component = ProjectComponent(component_id, PATCH_RECIPE, name, True, 0, "",
                                     ComponentSource(SOURCE_ADOPTED, folder), described.document())
        updated = add_component(project, component)
        return save_project(root, updated, expected=project), updated.component(component_id)


def adopt_folder(project_dir: Path | str, project: CdmwProject, kind: str, title: str, source_folder: Path | str,
                 *, stop_event: Optional[threading.Event] = None) -> tuple[CdmwProject, ProjectComponent]:
    """Copy a folder of mod files into `components/<id>/` as a files-stage component."""

    from cdmw.domain.projects.project_schema import kind_info

    root = Path(project_dir)
    source = Path(source_folder)
    if not source.is_dir():
        raise ProjectServiceError(f"{source} is not a folder.")
    if root.resolve().is_relative_to(source.resolve()):
        raise ProjectServiceError("The project cannot adopt a folder that holds the project itself.")
    if kind_info(kind).stage != STAGE_FILES and kind != "mesh_draft":
        raise ProjectServiceError(f"{kind} is not a component made of mod files.")
    with _new_component_folder(root, project, title or source.name) as (component_id, folder, target):
        local = None
        try:
            _copy_tree(source, target, skip=_skip_local, stop_event=stop_event)
            if kind == "mesh_draft" and (source / "baseline").is_dir():
                # The draft's copy of the shipped game file stays on this PC.
                private = ensure_local(root) / COMPONENTS_DIRNAME / component_id
                private.mkdir(parents=True, exist_ok=False)
                local = private
                _copy_tree(source / "baseline", local / "baseline", stop_event=stop_event)
            raise_if_cancelled(stop_event, "Adding the component was cancelled.")
            component = ProjectComponent(component_id, kind, title or source.name, True, 0, "",
                                         ComponentSource(SOURCE_ADOPTED, folder), {"layout": "mod_folder"})
            updated = add_component(project, component)
            if kind == "mesh_draft":
                updated = _attach_pbr_paint(updated, component, target, component.source)
            return save_project(root, updated, expected=project), updated.component(component_id)
        except BaseException:
            if local is not None:
                shutil.rmtree(filesystem_path(local), ignore_errors=True)
            raise


def _attach_pbr_paint(project: CdmwProject, draft: ProjectComponent, draft_root: Path,
                      source: ComponentSource) -> CdmwProject:
    """A Mesh Editor draft that keeps 3D PBR Paint layers (#8c) brings them in as their own
    `pbr_paint_edit` component over the same folder; its regenerable bake cache stays in
    the draft's `.cdmw-local/` and is never part of it."""

    from cdmw.services.mesh_pbr_paint_edit import PbrPaintEditError, pbr_paint_edit_hooks

    try:
        hooks = pbr_paint_edit_hooks(draft_root)
    except (PbrPaintEditError, OSError, ValueError):
        return project
    if not hooks.component:
        return project
    component_id = new_component_id(f"{draft.title} paint", (item.id for item in project.components))
    paint = ProjectComponent(component_id, "pbr_paint_edit", f"{draft.title} (3D PBR Paint layers)", True, 0,
                             f"Layers of {draft.id}", source, dict(hooks.component))
    return add_component(project, paint)


def adopt_file(project_dir: Path | str, project: CdmwProject, kind: str, title: str, source_file: Path | str,
               ) -> tuple[CdmwProject, ProjectComponent]:
    """Copy one file (a `.cdmw` item package) into `components/<id>/`."""

    root = Path(project_dir)
    source = Path(source_file)
    if not source.is_file() or _is_link(source):
        raise ProjectServiceError(f"{source} is not a plain file.")
    with _new_component_folder(root, project, title or source.stem) as (component_id, folder, target):
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", source.name)
        _copy_file(source, target / name)
        component = ProjectComponent(component_id, kind, title or source.stem, True, 0, "",
                                     ComponentSource(SOURCE_ADOPTED, folder), {"file": name})
        updated = add_component(project, component)
        return save_project(root, updated, expected=project), updated.component(component_id)


_ROW_KINDS = {"draft": "mesh_draft", "built_mod": "built_mesh_mod", "item_package": "item_package"}


def _row_target(row) -> Optional[Path]:
    if row.kind == "built_mod":
        return Path(row.mod_root or row.folder)
    if row.kind == "item_package":
        return Path(row.package_path) if row.package_path is not None else None
    return Path(row.folder)


def link_saved_work(project_dir: Path | str, project: CdmwProject, row) -> tuple[CdmwProject, ProjectComponent]:
    """Reference a Drafts & Mods row in place. Its path on this PC goes to `.cdmw-local/`."""

    root = Path(project_dir)
    kind = _ROW_KINDS.get(row.kind)
    target = _row_target(row)
    if kind is None or target is None:
        raise ProjectServiceError(f"{row.display_name} cannot be added to a project.")
    component_id = new_component_id(row.display_name, (item.id for item in project.components))
    document = {"file": target.name} if row.kind == "item_package" else {"layout": "mod_folder"}
    component = ProjectComponent(component_id, kind, row.display_name, True, 0, "",
                                 ComponentSource(SOURCE_LINKED, "", row.kind, row.row_id, row.display_name), document)
    updated = add_component(project, component)
    if kind == "mesh_draft" and target.is_dir():
        before = {item.id for item in updated.components}
        updated = _attach_pbr_paint(updated, component, target, ComponentSource(
            SOURCE_LINKED, "", row.kind, row.row_id, row.display_name))
        paint = [item.id for item in updated.components if item.id not in before]
    else:
        paint = []
    saved = save_project(root, updated, expected=project)
    _write_binding(root, component_id, target)
    for paint_id in paint:
        _write_binding(root, paint_id, target)
    return saved, saved.component(component_id)


def adopt_saved_work(project_dir: Path | str, project: CdmwProject, row, *,
                     stop_event: Optional[threading.Event] = None) -> tuple[CdmwProject, ProjectComponent]:
    """Copy a Drafts & Mods row's authored files into the project."""

    kind = _ROW_KINDS.get(row.kind)
    target = _row_target(row)
    if kind is None or target is None or not target.exists():
        raise ProjectServiceError(f"The files of {row.display_name} are missing.")
    if row.kind == "item_package":
        return adopt_file(project_dir, project, kind, row.display_name, target)
    return adopt_folder(project_dir, project, kind, row.display_name, target, stop_event=stop_event)


def relink_component(project_dir: Path | str, component_id: str, target: Path | str) -> None:
    """Point a linked component at its files on this PC again (after an import or a move)."""

    project = open_project(project_dir)
    component = project.component(component_id)
    if component is None or component.source.type != SOURCE_LINKED:
        raise ProjectServiceError(f"{component_id} is not a linked component.")
    _write_binding(project_dir, component_id, Path(target))


# --------------------------------------------------------------------------- projects.json upgrade


def migrate_saved_project(draft_root: Path | str, saved_project_id: str, project_dir: Path | str, *,
                          mode: str = "link", stop_event: Optional[threading.Event] = None) -> CdmwProject:
    """Turn a Drafts & Mods project tag into a `.cdmwproj` workspace.

    `mode` "link" references every tagged row in place; "adopt" copies their files into
    the project. The tag stays, and remembers its workspace."""

    from cdmw.services.mesh_saved_work_service import (
        SAVED_WORK_LOCK,
        _read_projects,
        _write_projects,
        list_projects,
        list_saved_work,
    )

    if mode not in ("link", "adopt"):
        raise ProjectServiceError(f"{mode!r} is not link or adopt.")
    saved = next((item for item in list_projects(draft_root) if item.project_id == saved_project_id), None)
    if saved is None:
        raise ProjectServiceError("That Drafts & Mods project no longer exists.")
    rows = [row for row in list_saved_work(draft_root) if row.project_id == saved_project_id]
    project = create_project(project_dir, saved.name, draft_root=draft_root)
    root = Path(project_dir)
    for row in sorted(rows, key=lambda item: item.saved_at):
        raise_if_cancelled(stop_event, "The project upgrade was cancelled.")
        if mode == "adopt":
            project, _component = adopt_saved_work(root, project, row, stop_event=stop_event)
        else:
            project, _component = link_saved_work(root, project, row)
    with SAVED_WORK_LOCK:
        records = _read_projects(draft_root)
        for record in records:
            if str(record.get("id")) == saved_project_id:
                record["workspace_id"] = project.id
        _write_projects(draft_root, records)
    return project


# --------------------------------------------------------------------------- portable archive


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class ExportResult:
    archive: Path
    files: int
    #: (component id, game path) of shipped game files left out; the archive keeps their SHA-256.
    stripped: tuple[tuple[str, str], ...]
    skipped: tuple[str, ...]
    #: Whether the files were checked against a game at all (False without a game folder:
    #: then no shipped file could be recognised and left out).
    checked: bool = True


def _portable_files(project_dir: Path, component: ProjectComponent, read_game, stop_event
                    ) -> tuple[dict[str, bytes], list[dict], str]:
    """{path inside the component folder: bytes} a portable copy carries, the shipped files
    it leaves out (`{"path", "sha256"}`), and why it carries nothing ("" = it carries)."""

    from cdmw.services.mesh_pbr_paint_edit import portable_component_files

    root = component_root(project_dir, component)
    if component.kind == "mesh_draft":
        return {}, [], "Mesh Editor drafts stay on this PC; add the built mod to share it."
    if root is None or not root.exists():
        return {}, [], "Its files are not on this PC; relink it first."
    files: dict[str, bytes] = {}
    stripped: list[dict] = []
    if component.kind == "pbr_paint_edit":
        for relative in portable_component_files(root):
            files[relative] = filesystem_path(resolve_inside(root, relative)).read_bytes()
        return files, stripped, ""
    if root.is_file():
        files[root.name] = root.read_bytes()
        return files, stripped, ""
    if component.info.stage == STAGE_FILES and component.kind != "item_package":
        from cdmw.services.dmm_mod_base import OPERATIONS_FILE, project_operations
        from cdmw.services.new_item_mod_base import mod_folder_payloads

        for path, payload in sorted(mod_folder_payloads(root, stop_event=stop_event).items()):
            raise_if_cancelled(stop_event, "The project export was cancelled.")
            data = payload.read_bytes()
            shipped = read_game(path) if read_game is not None else None
            if shipped is not None and bytes(shipped) == data:
                stripped.append({"path": path, "sha256": _digest(data)})
                continue
            files[path] = data
        # Normalize named ship registrations too. Carry only the metadata the
        # build consumes, without copying machine-specific source manifests.
        targets, requires_dlc = project_operations(root)
        if targets:
            operations = {"format": 3, "targets": targets, "modinfo": {"requires_dlc": requires_dlc}}
            files[OPERATIONS_FILE] = (json.dumps(operations, indent=2) + "\n").encode()
        if requires_dlc:
            files["modinfo.json"] = b'{"requires_dlc": true}\n'
        return files, stripped, ""
    walked = filesystem_path(root)
    for path in sorted(walked.rglob("*")):
        raise_if_cancelled(stop_event, "The project export was cancelled.")
        relative = PurePosixPath(path.relative_to(walked).as_posix())
        if _skip_local(relative):
            continue
        if _is_link(path):
            raise ProjectServiceError(f"{component.title}: {relative} is a link.")
        if path.is_file():
            files[relative.as_posix()] = path.read_bytes()
    return files, stripped, ""


def export_archive(project_dir: Path | str, target: Path | str, *,
                   read_game: Optional[Callable[[str], Optional[bytes]]] = None,
                   stop_event: Optional[threading.Event] = None,
                   on_log: Optional[Callable[[str], None]] = None) -> ExportResult:
    """Write `<name>.cdmwproj.zip`: the authored components and recipes, with every path on
    this PC, `.cdmw-local/` and every shipped game file left out (`read_game` names them;
    their SHA-256 is kept so the importer's game can be checked against them)."""

    from cdmw.core.atomic_file import atomic_binary_writer

    root = Path(project_dir)
    project = open_project(root)
    target = Path(target)
    if not target.name.lower().endswith(ARCHIVE_SUFFIX):
        target = target.with_name(target.name + ARCHIVE_SUFFIX)
    from cdmw.core.protected_roots import check_writable

    check_writable(target)
    log = on_log or (lambda _message: None)
    members: dict[str, bytes] = {}
    stripped_all: list[tuple[str, str]] = []
    skipped: list[str] = []
    exported_components = []
    for component in sorted(project.components, key=lambda item: (item.order, item.id)):
        raise_if_cancelled(stop_event, "The project export was cancelled.")
        files, stripped, why = _portable_files(root, component, read_game, stop_event)
        if why:
            skipped.append(f"{component.title}: {why}")
            continue
        folder = component_folder(component.id)
        for relative, data in files.items():
            name = f"{folder}/{project_relative_path(relative)}"
            if PurePosixPath(relative).suffix.lower() in _TEXT_SUFFIXES:
                leaked = machine_paths_in_text(relative, data.decode("utf-8", errors="replace"))
                if leaked:
                    raise ProjectServiceError(f"{component.title}: {relative} names a path on this PC "
                                              f"({leaked[0][:80]}); it cannot be shared as it is.")
            members[name] = data
        document = dict(component.document)
        if stripped:
            document["vanilla_witnesses"] = stripped
        stripped_all.extend((component.id, item["path"]) for item in stripped)
        exported_components.append(replace(component, source=ComponentSource(SOURCE_ADOPTED, folder),
                                           document=document))
        log(f"{component.title}: {len(files)} file(s)" + (f", {len(stripped)} shipped file(s) left out"
                                                         if stripped else ""))
    exported = replace(project, components=tuple(exported_components),
                       presets=tuple(replace(preset, components=tuple(member for member in preset.components
                                                                      if any(item.id == member
                                                                             for item in exported_components)))
                                     for preset in project.presets),
                       priority_winners={path: owner for path, owner in project.priority_winners.items()
                                         if any(item.id == owner for item in exported_components)})
    document = exported.to_document()
    leaked = find_machine_paths(document)
    if leaked:
        raise ProjectServiceError(f"The project names a path on this PC ({leaked[0][:80]}).")
    members[PROJECT_FILE] = (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()
    with atomic_binary_writer(target) as handle:
        with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(members):
                raise_if_cancelled(stop_event, "The project export was cancelled.")
                info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(info, members[name])
    return ExportResult(target, len(members), tuple(stripped_all), tuple(skipped), read_game is not None)


def _member_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        raise ProjectServiceError(f"{name} is a link; a project archive holds plain files only.")
    if name.endswith("/"):
        return ""
    try:
        return project_relative_path(name)
    except ProjectError as exc:
        raise ProjectServiceError(f"The archive holds {name!r}, which is not a path inside a project.") from exc


@dataclass(frozen=True, slots=True)
class Rebinding:
    component: str
    path: str
    #: "matches", "differs", "missing" or "unchecked" (no game folder).
    status: str


@dataclass(frozen=True, slots=True)
class ImportResult:
    folder: Path
    project: CdmwProject
    rebinding: tuple[Rebinding, ...]

    @property
    def mismatched(self) -> tuple[Rebinding, ...]:
        return tuple(item for item in self.rebinding if item.status in ("differs", "missing"))


@contextmanager
def _open_archive(path: Path | str):
    """The archive for reading; a file that is no ZIP, or a damaged one, is refused in words."""

    name = Path(path).name
    try:
        with zipfile.ZipFile(path) as archive:
            yield archive
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise ProjectServiceError(f"{name} is not a {ARCHIVE_SUFFIX} file or is damaged: {exc}") from exc
    except NotImplementedError as exc:
        raise ProjectServiceError(f"{name} is packed in a way CDMW does not read: {exc}") from exc


def import_archive(archive_path: Path | str, project_dir: Path | str, *,
                   read_game: Optional[Callable[[str], Optional[bytes]]] = None,
                   draft_root: Optional[Path | str] = None,
                   stop_event: Optional[threading.Event] = None) -> ImportResult:
    """Unpack a `.cdmwproj.zip` into a new folder and check its shipped-file witnesses
    against this PC's game (read-only). Links, `..`, drive letters and `.cdmw-local/`
    entries are refused before anything is written."""

    from cdmw.core.atomic_file import atomic_publish_directory

    target = _check_folder(Path(project_dir))
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ProjectServiceError(f"{target} is not empty; choose an empty folder to import into.")
    with _open_archive(archive_path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_MEMBERS:
            raise ProjectServiceError("The project archive holds too many files.")
        names: dict[str, zipfile.ZipInfo] = {}
        seen: set[str] = set()
        total = 0
        for info in infos:
            name = _member_name(info)
            if not name:
                continue
            if name.casefold() in seen:
                raise ProjectServiceError(f"The archive holds {name} twice.")
            seen.add(name.casefold())
            if info.flag_bits & 1:
                raise ProjectServiceError(f"{name} is encrypted; a project archive has no password.")
            if info.file_size > MAX_MEMBER_BYTES:
                raise ProjectServiceError(f"{name} is too large.")
            total += info.file_size
            names[name] = info
        if total > MAX_ARCHIVE_BYTES:
            raise ProjectServiceError("The project archive is too large.")
        if PROJECT_FILE not in names:
            raise ProjectServiceError(f"The archive holds no {PROJECT_FILE}.")
        try:
            project = project_from_document(json.loads(archive.read(names[PROJECT_FILE]).decode("utf-8-sig")))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProjectServiceError(f"The archive's {PROJECT_FILE} cannot be read: {exc}") from exc
        if any(item.source.type != SOURCE_ADOPTED for item in project.components):
            raise ProjectServiceError("A shared project cannot hold linked components.")
        target.parent.mkdir(parents=True, exist_ok=True)
        stage = filesystem_path(target.parent / f".cdmwproj-import-{uuid.uuid4().hex[:12]}")
        stage.mkdir()
        try:
            for name, info in sorted(names.items()):
                raise_if_cancelled(stop_event, "The project import was cancelled.")
                destination = stage.joinpath(*PurePosixPath(name).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, destination.open("wb") as handle:
                    shutil.copyfileobj(source, handle, 1024 * 1024)
            # A component made entirely of shipped files has witnesses but no
            # zip member. Restore its directory without bundling game bytes.
            for component in project.components:
                if (component.info.stage == STAGE_FILES and component.kind != "item_package"
                        and component.document.get("vanilla_witnesses")):
                    resolve_inside(stage, component.source.path).mkdir(parents=True, exist_ok=True)
            ensure_local(stage)
            if target.is_dir():
                target.rmdir()  # the empty folder the user chose
            atomic_publish_directory(stage, target, replace_existing=False)
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
    rebinding = []
    for component in project.components:
        for item in component.document.get("vanilla_witnesses") or ():
            if not isinstance(item, Mapping):
                continue
            path = game_path(item.get("path"))
            if read_game is None:
                status = "unchecked"
            else:
                shipped = read_game(path)
                status = "missing" if shipped is None else (
                    "matches" if _digest(bytes(shipped)) == str(item.get("sha256")) else "differs")
            rebinding.append(Rebinding(component.id, path, status))
    _write_json(target / LOCAL_DIRNAME / REBIND_FILE,
                {"checked_at": time.time(), "witnesses": [{"component": item.component, "path": item.path,
                                                           "status": item.status} for item in rebinding]})
    if draft_root is not None:
        register_workspace(draft_root, target, project)
    return ImportResult(target, project, tuple(rebinding))


__all__ = [
    "BINDINGS_FILE", "ExportResult", "ImportResult", "KnownWorkspace", "ProjectServiceError", "Rebinding",
    "STUDIO_ROLE_PREFIX", "StudioAddResult", "WORKSPACES_INDEX_NAME", "active_workspace", "add_document_component",
    "add_recipe_file", "add_studio_component", "adopt_file", "adopt_folder", "project_stamp",
    "adopt_saved_work", "component_root", "create_project", "ensure_local", "export_archive", "forget_workspace",
    "import_archive", "is_project_dir", "link_saved_work", "list_workspaces", "migrate_saved_project",
    "open_project", "project_file", "read_bindings", "register_workspace", "relink_component", "resolve_inside",
    "save_project",
]
