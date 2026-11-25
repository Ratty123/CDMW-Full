"""The studios' "Add to Active Project (.cdmwproj)" (plan #6, closing the M1 gap).

Each studio hands its edits to one of the adapters here; each adapter returns a `make`
for `cdmwproj_service.add_studio_component`, which reads the project from disk, adds or
replaces the component and saves it in one step:

- UI & HUD Studio: the recipe as an `ui_hud_edit` (#2 `ui_hud_edits`). Font and cursor
  replacements are copied into the component folder and named by project path, so the
  project holds no path on this PC.
- Atmosphere & Weather: the edits as an `atmosphere_edit` (#4 `atmosphere_edits`).
  Replacement DDS files are refused, as the studio's own export refuses them.
- Audio & Voiceover: bank plans and finished replacement `.wem` files as an `audio_edit`
  (#1 `audio_edit_service`), each with the SHA-256 of the shipped file it was made for.
- Ship Parts: the recipe as a `ship_recipe` (#8a), with the clone keys of an earlier build
  so a rebuild keeps them. Replacement meshes are copied in and named by project path.

Everything here runs on a worker; nothing reads or writes the game or DMM.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Mapping, Optional, Sequence

from cdmw.services.cdmwproj_service import (
    ProjectServiceError,
    StudioAddResult,
    active_workspace,
    add_studio_component,
    is_project_dir,
    open_project,
    register_workspace,
)

STUDIO_UI_HUD = "ui_hud"
STUDIO_ATMOSPHERE = "atmosphere"
STUDIO_AUDIO = "audio"
STUDIO_SHIP_PARTS = "ship_parts"

Make = Callable[[str, str], tuple[Mapping[str, object], Mapping[str, bytes]]]


class NoActiveProject(ProjectServiceError):
    """No project is open in Drafts & Mods; the studio asks for a project folder instead."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_name(name: str, taken: set[str]) -> str:
    import re

    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-.") or "file"
    candidate, number = stem, 2
    while candidate.casefold() in taken:
        base, dot, suffix = stem.rpartition(".")
        candidate = f"{base}-{number}.{suffix}" if dot and base else f"{stem}-{number}"
        number += 1
    taken.add(candidate.casefold())
    return candidate


# --------------------------------------------------------------------------- UI & HUD (#2)


def hud_component(recipe) -> Make:
    """`ui_hud_edits` for a `HudRecipe`; replacement fonts and cursors are copied in."""

    from cdmw.domain.ui_hud.recipe import MANIFEST_KEY

    if recipe.empty:
        raise ProjectServiceError("The UI & HUD recipe has no edits yet.")
    sources = []
    for item in recipe.replacements:
        source = Path(item.source)
        try:
            data = source.read_bytes()
        except OSError as exc:
            raise ProjectServiceError(f"{item.target}: {source.name} cannot be read ({exc}).") from exc
        if item.sha256 and _sha(data) != item.sha256:
            raise ProjectServiceError(f"{item.target}: {source.name} changed since it was added. Add it again.")
        sources.append((item, source.name, data))

    def make(_component_id: str, folder: str):
        files: dict[str, bytes] = {}
        taken: set[str] = set()
        replacements = []
        for item, name, data in sources:
            relative = f"{folder}/{_safe_name(name, taken)}"
            files[relative] = data
            replacements.append(replace(item, source=relative, sha256=_sha(data)))
        stored = replace(recipe, replacements=tuple(replacements), base={})
        return {MANIFEST_KEY: stored.to_data()}, files

    return make


# --------------------------------------------------------------------------- Atmosphere & Weather (#4)


def atmosphere_component(edits) -> Make:
    """`atmosphere_edits` for an `AtmosphereEdits`."""

    from cdmw.services.atmosphere_service import ATMOSPHERE_MANIFEST_KEY

    if edits.texture_files:
        raise ProjectServiceError(
            "Replacement DDS files are not part of a project yet: " + ", ".join(sorted(edits.texture_files))
            + ". Swap the path to another game texture, or edit the texture in the Texture Editor.")
    if edits.is_empty:
        raise ProjectServiceError("The atmosphere edits change nothing yet.")
    data = edits.to_data()

    def make(_component_id: str, _folder: str):
        return {ATMOSPHERE_MANIFEST_KEY: data}, {}

    return make


# --------------------------------------------------------------------------- Audio & Voiceover (#1)


@dataclass(frozen=True)
class AudioBankPlan:
    path: str
    plan: object
    base_sha256: str = ""


@dataclass(frozen=True)
class AudioMedia:
    target: str
    #: The finished replacement `.wem` (what the studio's own Write Loose Mod writes).
    data: bytes
    base_sha256: str = ""
    banks: tuple[str, ...] = ()


def audio_component(title: str, *, banks: Sequence[AudioBankPlan] = (), media: Sequence[AudioMedia] = ()) -> Make:
    """An `audio_edit` component document; replacement media are stored in the project."""

    from cdmw.domain.audio.audio_edit import AudioEditComponent, BankEdit, MediaReplacement, component_document

    if not banks and not media:
        raise ProjectServiceError("There is no audio change to add yet.")
    for item in banks:
        if getattr(item.plan, "added_variations", ()):
            raise ProjectServiceError(f"{item.path}: a plan that adds variations is written as a loose mod only.")

    def make(component_id: str, folder: str):
        files: dict[str, bytes] = {}
        taken: set[str] = set()
        replacements = []
        for item in media:
            name = PurePosixPath(item.target).name
            relative = f"{folder}/media/{_safe_name(name, taken)}"
            files[relative] = bytes(item.data)
            replacements.append(MediaReplacement(item.target, relative, _sha(bytes(item.data)), item.base_sha256,
                                                 tuple(item.banks)))
        component = AudioEditComponent(component_id, title,
                                       tuple(BankEdit(item.path, item.plan, item.base_sha256) for item in banks),
                                       tuple(replacements))
        return component_document(component), files

    return make


# --------------------------------------------------------------------------- Ship Parts (#8a)


def ship_component(recipe, clones: Optional[Mapping[str, Mapping]] = None) -> Make:
    """A `ship_recipe` component for a `ShipRecipe`; replacement meshes are copied into the project."""

    from cdmw.services.ship_parts_service import MANIFEST_KEY

    if recipe.is_empty:
        raise ProjectServiceError("The ship-part recipe changes nothing yet.")
    meshes = []
    for edit in (*recipe.overrides, *(clone.edit for clone in recipe.clones)):
        for swap in edit.meshes:
            source = Path(swap.source)
            try:
                data = source.read_bytes()
            except OSError as exc:
                raise ProjectServiceError(f"{swap.target}: {source.name} cannot be read ({exc}).") from exc
            if swap.sha256 and _sha(data) != swap.sha256:
                raise ProjectServiceError(f"{swap.target}: {source.name} changed since it was chosen. Choose it again.")
            meshes.append((swap, source.name, data))
    kept = {str(key): dict(value) for key, value in dict(clones or {}).items() if isinstance(value, Mapping)}

    def make(_component_id: str, folder: str):
        files: dict[str, bytes] = {}
        taken: set[str] = set()
        moved = {}
        for swap, name, data in meshes:
            if swap.source not in moved:
                relative = f"{folder}/meshes/{_safe_name(name, taken)}"
                files[relative] = data
                moved[swap.source] = (relative, _sha(data))

        def stored(edit):
            return replace(edit, meshes=tuple(replace(swap, source=moved[swap.source][0], sha256=moved[swap.source][1])
                                              for swap in edit.meshes))

        portable = replace(recipe, overrides=tuple(stored(edit) for edit in recipe.overrides),
                           clones=tuple(replace(clone, edit=stored(clone.edit)) for clone in recipe.clones))
        document = {MANIFEST_KEY: portable.to_data()}
        if kept:
            document["clones"] = kept
        return document, files

    return make


# --------------------------------------------------------------------------- the Active Project


def resolve_project(draft_root: Path | str, project_dir: Optional[Path | str] = None) -> Path:
    """The project to add to: `project_dir` when given (it then becomes the Active Project),
    otherwise the Active Project. Raises `NoActiveProject` when there is none."""

    if project_dir:
        folder = Path(project_dir)
        if not is_project_dir(folder):
            raise ProjectServiceError(f"{folder.name} holds no cdmwproj.json; create the project in Drafts & Mods.")
        if str(draft_root or "").strip():
            register_workspace(draft_root, folder, open_project(folder))
        return folder
    folder = active_workspace(draft_root)
    if folder is None:
        raise NoActiveProject("No project is open. Open or create one in Drafts & Mods > Project workspace, "
                              "or choose a project folder.")
    return folder


def add_to_active_project(draft_root: Path | str, kind: str, title: str, make: Make, *, studio: str,
                          project_dir: Optional[Path | str] = None,
                          stop_event: Optional[threading.Event] = None) -> StudioAddResult:
    folder = resolve_project(draft_root, project_dir)
    return add_studio_component(folder, kind, title, make, studio=studio, stop_event=stop_event)


__all__ = [
    "AudioBankPlan", "AudioMedia", "NoActiveProject", "STUDIO_ATMOSPHERE", "STUDIO_AUDIO", "STUDIO_UI_HUD",
    "add_to_active_project", "atmosphere_component", "audio_component", "hud_component", "resolve_project",
    "STUDIO_SHIP_PARTS", "ship_component",
]
