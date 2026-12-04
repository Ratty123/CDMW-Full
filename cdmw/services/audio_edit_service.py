"""Building, checking and rebasing `audio_edit` components (plan #1 D6, for `.cdmwproj` #6).

`docs/archive/2026-12-04/plans/active/unified-project-and-conflict-inspector.md` (`#6`) consumes this
as the entry point for audio, in the shape `cdpatch_integration` gives recipes:

- `load_component` reads a component entry and checks that every project file it names is
  inside the project (no link, no `..`) and still has the digest the entry recorded.
- `build_audio_components` is the audio stage of a unified build: every enabled component's
  bank plans and media replacements applied in order to one copy of each file, so a bank one
  component edits and another component's media rewrites gets both changes. Disagreeing
  components block the build (`component_conflicts`); nothing is half-written.
- `rebase_audio_component` checks a component against the installed game after a patch:
  every plan entry is validated against the new bank as the sound bank editor would, and
  the component's witnesses are moved to the new files when everything still validates.
  The rebuilt bytes always come from the new game files; earlier output is never reused.

Game files come in through `read_game(path) -> bytes | None`, so the build reads only what
the components name and tests can hand in fixture bytes. The result is `(path, bytes)` pairs
for the loose-mod writer; nothing here writes the game or the project.
"""

from __future__ import annotations

import hashlib
import os
import struct
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from cdmw.core.archive_wwise_bank_plan import SoundBankEditPlan
from cdmw.domain.audio.audio_edit import (
    MEDIA_NAMED_VOICE,
    AudioConflict,
    AudioEditComponent,
    AudioEditError,
    BankEdit,
    MediaReplacement,
    component_conflicts,
    component_from_document,
    language_advisory,
    project_path,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.cdpatch_integration import (
    AUTO_REBASABLE,
    INCOMPATIBLE,
    STALE_REVIEW_NEEDED,
    VERIFIED_HEALTHY,
)

ReadGame = Callable[[str], bytes | None]

#: Rebase item statuses, best first.
UNCHANGED = "unchanged"
REBASED = "rebased"
STALE = "stale"
MISSING = "missing"
_TIER_OF_STATUS = {UNCHANGED: VERIFIED_HEALTHY, REBASED: AUTO_REBASABLE, STALE: STALE_REVIEW_NEEDED,
                   MISSING: INCOMPATIBLE}
_STATUS_ORDER = (UNCHANGED, REBASED, STALE, MISSING)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- project files


def _inside(project_dir: Path, relative: str) -> Path:
    """`relative` under `project_dir`; no part of the way may be a link or a junction."""

    root = Path(project_dir)
    if not root.is_dir():
        raise AudioEditError(f"{root} is not a project folder.")
    current = root
    for part in PurePosixPath(project_path(relative)).parts:
        current = current / part
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise AudioEditError(f"{relative} goes through a link; a project keeps its own files.")
    resolved = current.resolve()
    if os.path.commonpath([str(resolved), str(root.resolve())]) != str(root.resolve()):
        raise AudioEditError(f"{relative} is outside the project.")
    return resolved


def project_files(component: AudioEditComponent) -> tuple[str, ...]:
    """Every project file the component needs: replacement `.wem` files and added-variation audio."""

    names = [item.asset for item in component.media]
    for edit in component.banks:
        names.extend(PurePosixPath(Path(item.audio_path)).as_posix() for item in edit.plan.added_variations)
    return tuple(dict.fromkeys(names))


@dataclass(frozen=True, slots=True)
class LoadedAudioComponent:
    component: AudioEditComponent
    changed: tuple[str, ...]
    """Replacement assets whose bytes no longer have the recorded SHA-256."""

    missing: tuple[str, ...]


def load_component(project_dir: Path, document) -> LoadedAudioComponent:
    component = component_from_document(document)
    changed, missing = [], []
    for item in component.media:
        path = _inside(project_dir, item.asset)
        if not path.is_file():
            missing.append(item.asset)
        elif sha256(path.read_bytes()) != item.sha256:
            changed.append(item.asset)
    for name in project_files(component):
        if name not in missing and not _inside(project_dir, name).is_file():
            missing.append(name)
    return LoadedAudioComponent(component, tuple(changed), tuple(dict.fromkeys(missing)))


# --------------------------------------------------------------------------- checking a plan against a bank


def plan_problems(data: bytes, plan: SoundBankEditPlan) -> tuple[str, ...]:
    """Why `plan` cannot be applied to this bank as it is now, the way Edit Sound Bank checks; () when it can."""

    from cdmw.core.archive_wwise_bank_plan import build_sound_bank_editor_model
    from cdmw.core.archive_wwise_hirc import read_hirc_graph

    model = build_sound_bank_editor_model(data)
    if not model.rows and not model.objects:
        return tuple(model.notes) or ("The bank stores nothing the editor can change.",)
    rows = {(row.object_id, row.target) for row in model.rows}
    objects = {obj.object_id: obj for obj in model.objects}
    problems: list[str] = []
    for edit in plan.values:
        if (edit.object_id, edit.target) not in rows:
            problems.append(f"Object {edit.object_id} has no value {edit.target}.")
    for change in plan.properties:
        kind, name = change.target.split(":", 1)
        stored = (change.object_id, change.target) in rows if kind == "property" else (
            (change.object_id, f"range:{name}:min") in rows)
        if change.value is None:
            if not stored:
                problems.append(f"Object {change.object_id} stores no {change.target} to remove.")
            continue
        if stored:
            continue
        obj = objects.get(change.object_id)
        offered = (obj.addable_ranges if kind == "range" else obj.addable_properties) if obj is not None else ()
        if name not in offered:
            problems.append(f"Object {change.object_id} cannot take {change.target}.")
    for container, sound in plan.removed_variations:
        obj = objects.get(container)
        if obj is None or sound not in obj.children:
            problems.append(f"Container {container} has no sound {sound} to remove.")
    if plan.added_variations:
        by_id = read_hirc_graph(data).by_id()
        for request in plan.added_variations:
            obj = objects.get(request.container_id)
            template = by_id.get(request.template_sound_id)
            if obj is None or obj.kind != 5:
                problems.append(f"Object {request.container_id} is not a random container in this bank.")
            elif template is None or template.source is None:
                problems.append(f"Sound {request.template_sound_id} is not in this bank.")
    return tuple(problems)


# --------------------------------------------------------------------------- build


@dataclass(frozen=True, slots=True)
class AudioBuild:
    files: tuple[tuple[str, bytes], ...]
    """(game path, bytes) for every file the components write, sorted; empty when blocked."""

    conflicts: tuple[AudioConflict, ...] = ()
    notes: tuple[str, ...] = ()
    advisory: str = ""
    """DMM's language notice, when the caller gave DMM's selected language."""

    @property
    def blocked(self) -> bool:
        return bool(self.conflicts)


def _localized_media_paths(root: str, source_id: int, language: str) -> tuple[str, ...]:
    paths = [f"{root}/windows/media/{source_id}.wem"]
    if language:
        paths.insert(0, f"{root}/windows/media/{language}/{source_id}.wem")
    return tuple(paths)


def build_audio_components(
    components: Sequence[AudioEditComponent],
    read_game: ReadGame,
    project_dir: Path,
    *,
    build_media: Callable[[bytes, Path], bytes] | None = None,
    taken_ids: Iterable[int] = (),
    dmm_selected: str | None = None,
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
) -> AudioBuild:
    """Applies the enabled components in order. Any refusal raises `AudioEditError` and writes nothing.

    `build_media(original, path)` turns an added variation's audio into Wwise media
    (`archive_audio.build_wwise_replacement_media` by default); `taken_ids` are ids used
    elsewhere in the game, which new variation ids avoid.
    """

    from cdmw.core.archive_audio import (
        _named_wem_replacement,
        build_wwise_media_replacement,
        build_wwise_replacement_media,
    )
    from cdmw.core.archive_wwise_bank_edit import WwiseBankEditError
    from cdmw.core.archive_wwise_bank_plan import apply_sound_bank_edit_plan

    log = on_log or (lambda _message: None)
    components = tuple(components)
    conflicts = component_conflicts(components)
    advisory = language_advisory(components, dmm_selected) if dmm_selected is not None else ""
    if conflicts:
        return AudioBuild((), conflicts, (), advisory)
    media_builder = build_media or build_wwise_replacement_media
    written: dict[str, bytes] = {}
    notes: list[str] = []
    taken = tuple(taken_ids)

    def current(path: str) -> bytes | None:
        return written[path] if path in written else read_game(path)

    for component in components:
        for edit in component.banks:
            raise_if_cancelled(stop_event, "The audio build was cancelled.")
            data = current(edit.path)
            if data is None:
                raise AudioEditError(f"{component.title}: the game has no {edit.path}.")
            problems = plan_problems(data, edit.plan)
            if problems:
                raise AudioEditError(f"{component.title}: {edit.path} no longer takes this plan. " + " ".join(problems))
            plan = _with_project_audio(edit.plan, project_dir)
            root = edit.path.split("/", 1)[0]
            language = edit.path.split("/")[2] if edit.path.count("/") == 3 else ""

            def template_media(source_id: int, root=root, language=language) -> bytes:
                for path in _localized_media_paths(root, source_id, language):
                    found = current(path)
                    if found is not None:
                        return found
                raise AudioEditError(f"No loose {source_id}.wem is in the game for a variation to copy.")

            try:
                data, changes = apply_sound_bank_edit_plan(data, plan, build_media=media_builder,
                                                           template_media=template_media, taken_ids=taken, on_log=log)
            except WwiseBankEditError as error:
                raise AudioEditError(f"{component.title}: {edit.path}: {error}") from error
            written[edit.path] = data
            log(f"{edit.path}: " + "; ".join(changes))
        for item in component.media:
            raise_if_cancelled(stop_event, "The audio build was cancelled.")
            original = read_game(item.target)
            if original is None:
                raise AudioEditError(f"{component.title}: the game has no {item.target} to replace.")
            asset = _inside(project_dir, item.asset)
            if sha256(asset.read_bytes()) != item.sha256:
                raise AudioEditError(f"{component.title}: {item.asset} changed since it was added; add it again.")
            try:
                if item.kind == MEDIA_NAMED_VOICE:
                    written[item.target] = _named_wem_replacement(original, asset)
                    continue
                media = build_wwise_replacement_media(original, asset)
                source_id = int(item.target.rsplit("/", 1)[-1][:-4])
                replacement = build_wwise_media_replacement(
                    source_id, media, original_media=original, wem_entries=[SimpleNamespace(path=item.target)],
                    bank_entries=[SimpleNamespace(path=path) for path in item.banks if current(path) is not None],
                    read_entry=lambda entry: current(entry.path), stop_event=stop_event, on_log=log)
            except (ValueError, WwiseBankEditError) as error:
                raise AudioEditError(f"{component.title}: {item.target}: {error}") from error
            gone = [path for path in item.banks if current(path) is None]
            if gone:
                notes.append(f"{item.target}: the game no longer ships {', '.join(gone)}; it was not rewritten.")
            for entry, data in replacement.payloads:
                written[entry.path] = data
            notes.extend(replacement.notes)
    return AudioBuild(tuple(sorted(written.items())), (), tuple(dict.fromkeys(notes)), advisory)


def _with_project_audio(plan: SoundBankEditPlan, project_dir: Path) -> SoundBankEditPlan:
    if not plan.added_variations:
        return plan
    added = tuple(replace(item, audio_path=_inside(project_dir, PurePosixPath(Path(item.audio_path)).as_posix()))
                  for item in plan.added_variations)
    return replace(plan, added_variations=added)


# --------------------------------------------------------------------------- rebase after a patch


@dataclass(frozen=True, slots=True)
class RebaseItem:
    path: str
    kind: str
    """`bank` or `media`."""

    status: str
    """`unchanged`, `rebased` (the game file changed and everything still validates), `stale` or `missing`."""

    problems: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AudioRebase:
    component: AudioEditComponent
    """The component with its witnesses moved to the current game files where they rebased."""

    items: tuple[RebaseItem, ...]
    tier: str
    """The `#6` Patch Health tier (`cdpatch_integration.TIERS`)."""

    @property
    def changed(self) -> bool:
        return any(item.status == REBASED for item in self.items)


def rebase_audio_component(component: AudioEditComponent, read_game: ReadGame,
                           project_dir: Path | None = None) -> AudioRebase:
    """Checks the component against the game as installed now. Read-only; the caller saves `component`.

    With `project_dir`, a named voice line's kept `.wem` is also checked against the codec the
    patched game file uses (the game tells Wwise which codec to decode it with).
    """

    items: list[RebaseItem] = []
    banks: list[BankEdit] = []
    for edit in component.banks:
        data = read_game(edit.path)
        if data is None:
            items.append(RebaseItem(edit.path, "bank", MISSING, (f"The game no longer ships {edit.path}.",)))
            banks.append(edit)
            continue
        digest = sha256(data)
        if digest == edit.base_sha256:
            items.append(RebaseItem(edit.path, "bank", UNCHANGED))
            banks.append(edit)
            continue
        problems = plan_problems(data, edit.plan)
        if problems:
            items.append(RebaseItem(edit.path, "bank", STALE, problems))
            banks.append(edit)
        else:
            items.append(RebaseItem(edit.path, "bank", REBASED))
            banks.append(replace(edit, base_sha256=digest))
    media: list[MediaReplacement] = []
    for item in component.media:
        original = read_game(item.target)
        if original is None:
            items.append(RebaseItem(item.target, "media", MISSING, (f"The game no longer ships {item.target}.",)))
            media.append(item)
            continue
        problems = _media_problems(item, original, read_game, project_dir)
        digest = sha256(original)
        if problems:
            items.append(RebaseItem(item.target, "media", STALE, problems))
            media.append(item)
        elif digest == item.base_sha256:
            items.append(RebaseItem(item.target, "media", UNCHANGED))
            media.append(item)
        else:
            items.append(RebaseItem(item.target, "media", REBASED))
            media.append(replace(item, base_sha256=digest))
    worst = max((item.status for item in items), key=_STATUS_ORDER.index, default=UNCHANGED)
    rebased = replace(component, banks=tuple(banks), media=tuple(media))
    return AudioRebase(rebased, tuple(items), _TIER_OF_STATUS[worst])


def _media_problems(item: MediaReplacement, original: bytes, read_game: ReadGame,
                    project_dir: Path | None) -> tuple[str, ...]:
    from cdmw.core.archive_wwise_bank_edit import media_format_tag

    problems = []
    shipped = media_format_tag(original)
    if shipped is None:
        problems.append(f"{item.target} is no longer a Wwise .wem.")
    elif item.kind == MEDIA_NAMED_VOICE and project_dir is not None:
        asset = _inside(project_dir, item.asset)
        kept = media_format_tag(asset.read_bytes()) if asset.is_file() else None
        if kept != shipped:
            problems.append(f"{item.target} now uses codec 0x{shipped:04X}; the kept {item.asset} does not, and the "
                            "game decodes a named line with the codec it asks for.")
    if item.kind != MEDIA_NAMED_VOICE and item.banks:
        source_id = int(item.target.rsplit("/", 1)[-1][:-4])
        needle = struct.pack("<I", source_id)
        playing = [path for path in item.banks if needle in (read_game(path) or b"")]
        if not playing:
            problems.append(f"None of the banks that played media {source_id} ({', '.join(item.banks)}) "
                            "names it any more.")
    return tuple(problems)


__all__ = [
    "MISSING",
    "REBASED",
    "STALE",
    "UNCHANGED",
    "AudioBuild",
    "AudioRebase",
    "LoadedAudioComponent",
    "RebaseItem",
    "build_audio_components",
    "load_component",
    "plan_problems",
    "project_files",
    "rebase_audio_component",
    "sha256",
]
