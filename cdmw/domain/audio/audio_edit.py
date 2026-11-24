"""The declarative `audio_edit` project component (plan #1 D6, for `.cdmwproj` #6).

An `audio_edit` component records what Audio & Voiceover changed, not the bytes it wrote:

- **bank edits**: one `SoundBankEditPlan` per game `.bnk` (in-place values, added, changed
  or removed properties, removed and added variations), with the bank's SHA-256 when the
  plan was made;
- **media replacements**: a game `.wem` path and the finished `.wem` kept in the project
  (encoding needs ffmpeg or WwiseConsole, so the project keeps its result), with the
  shipped file's SHA-256 and the banks that played it.

Every file the component names inside the project is a relative POSIX path; a drive, a
leading `/`, a `\\` or `..` is refused, so a project never carries a machine-local path.
`document()` is deterministic JSON (sorted keys, lists in stored order) and
`component_from_document` gives back an equal component.

The build, the conflict check against the installed game and the post-patch rebase are in
`cdmw/services/audio_edit_service.py`. Pure: no Qt, no file reads, no archive access.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from cdmw.core.archive_wwise_bank_edit import HircEdit, HircPropertyChange
from cdmw.core.archive_wwise_bank_plan import SoundBankEditPlan, VariationRequest
from cdmw.domain.audio.voiceover_matching import VOICE_LANGUAGES, dmm_language_advisory

AUDIO_EDIT = "audio_edit"
"""The `#6` component kind."""

SCHEMA = 1
GAME_ROOTS = ("sound", "soundcommon")
MEDIA_NAMED_VOICE = "named_voice"
MEDIA_BANK_MEDIA = "media"

_DRIVE = re.compile(r"^[A-Za-z]:")
_TARGET = re.compile(r"^(property|range|value|weight):[^:\s][^\s]*$")


class AudioEditError(ValueError):
    pass


# --------------------------------------------------------------------------- paths


def project_path(text: object, *, what: str = "project file") -> str:
    """A path inside the project: relative POSIX with no empty, `.` or `..` part."""

    value = str(text or "")
    if (not value or "\\" in value or value.startswith("/") or _DRIVE.match(value) or ":" in value
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise AudioEditError(f"{value!r} is not a {what} inside the project.")
    return value


def game_path(text: object, suffix: str) -> str:
    """A game archive path under `sound/` or `soundcommon/`, lower case with `/`, ending in `suffix`."""

    value = str(text or "").replace("\\", "/").strip("/").casefold()
    parts = value.split("/")
    if (len(parts) < 3 or parts[0] not in GAME_ROOTS or any(part in ("", ".", "..") for part in parts)
            or not value.endswith(suffix) or _DRIVE.match(value)):
        raise AudioEditError(f"{text!r} is not a game {suffix} path under sound/ or soundcommon/.")
    return value


def path_language(path: str) -> str:
    """The voice language folder a game audio path belongs to, or "" for language-free audio.

    Named lines are `sound/windows/<language>/<name>.wem`, localized media
    `sound/windows/media/<language>/<id>.wem` and localized banks `sound/windows/<language>/<id>.bnk`.
    """

    parts = str(path).casefold().split("/")
    if len(parts) == 5 and parts[2] == "media" and parts[3] in VOICE_LANGUAGES:
        return parts[3]
    if len(parts) == 4 and parts[2] in VOICE_LANGUAGES:
        return parts[2]
    return ""


def media_kind(path: str) -> str:
    """`named_voice` for a line the game asks for by name, `media` for an id a bank plays."""

    stem = str(path).rsplit("/", 1)[-1][: -len(".wem")]
    return MEDIA_BANK_MEDIA if stem.isdigit() else MEDIA_NAMED_VOICE


# --------------------------------------------------------------------------- the component


@dataclass(frozen=True, slots=True)
class BankEdit:
    path: str
    """The game `.bnk` the plan edits."""

    plan: SoundBankEditPlan
    """`VariationRequest.audio_path` values are project paths (relative POSIX)."""

    base_sha256: str = ""
    """SHA-256 of the bank the plan was made against; "" when it was not recorded."""


@dataclass(frozen=True, slots=True)
class MediaReplacement:
    target: str
    """The game `.wem` path that is replaced."""

    asset: str
    """The finished replacement `.wem`, as a project path."""

    sha256: str
    """SHA-256 of `asset`."""

    base_sha256: str = ""
    """SHA-256 of the shipped `target` the replacement was made for."""

    banks: tuple[str, ...] = ()
    """Banks that played or embedded the media when it was replaced; they are rewritten on build."""

    @property
    def kind(self) -> str:
        return media_kind(self.target)

    @property
    def language(self) -> str:
        return path_language(self.target)


@dataclass(frozen=True, slots=True)
class AudioEditComponent:
    id: str
    title: str
    banks: tuple[BankEdit, ...] = ()
    media: tuple[MediaReplacement, ...] = ()
    experimental: bool = True
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def declared_paths(self) -> tuple[str, ...]:
        """Every `.bnk` and `.wem` the component names (the build may also rewrite banks that play its media)."""

        paths = {edit.path for edit in self.banks}
        for item in self.media:
            paths.add(item.target)
            paths.update(item.banks)
        return tuple(sorted(paths))

    @property
    def languages(self) -> tuple[str, ...]:
        """The voice languages the component writes, for DMM's language check."""

        found = {path_language(path) for path in self.declared_paths}
        return tuple(sorted(language for language in found if language))

    def document(self) -> dict:
        return component_document(self)


# --------------------------------------------------------------------------- plan <-> JSON


def _number(value: object, label: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AudioEditError(f"{label} is not a number: {value!r}.")
    if isinstance(value, float) and not math.isfinite(value):
        raise AudioEditError(f"{label} is not a finite number: {value!r}.")
    return value


def _object_id(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
        raise AudioEditError(f"{label} is not a Wwise object id: {value!r}.")
    return value


def _target(value: object) -> str:
    text = str(value or "")
    if not _TARGET.match(text):
        raise AudioEditError(f"{text!r} is not a sound bank value target.")
    return text


def plan_document(plan: SoundBankEditPlan) -> dict:
    """A `SoundBankEditPlan` as JSON. A range value is `[min, max]`; a removal is `null`."""

    def change_value(value: object) -> object:
        if value is None:
            return None
        if isinstance(value, (tuple, list)):
            return [value[0], value[1]]
        return value

    return {
        "values": [{"object": edit.object_id, "target": edit.target, "value": edit.value} for edit in plan.values],
        "properties": [{"object": change.object_id, "target": change.target, "value": change_value(change.value)}
                       for change in plan.properties],
        "removed_variations": [{"container": container, "sound": sound} for container, sound in plan.removed_variations],
        "added_variations": [{"container": item.container_id, "template_sound": item.template_sound_id,
                              "audio": project_path(PurePosixPath(Path(item.audio_path)).as_posix(), what="audio file"),
                              "weight": item.weight}
                             for item in plan.added_variations],
    }


def plan_from_document(document: Mapping) -> SoundBankEditPlan:
    if not isinstance(document, Mapping):
        raise AudioEditError("A bank plan is an object.")
    values = []
    for item in document.get("values") or ():
        values.append(HircEdit(_object_id(item.get("object"), "object"), _target(item.get("target")),
                               _number(item.get("value"), str(item.get("target")))))
    properties = []
    for item in document.get("properties") or ():
        target = _target(item.get("target"))
        if not target.startswith(("property:", "range:")):
            raise AudioEditError(f"{target} cannot be added or removed; only property: and range: targets can.")
        raw = item.get("value")
        if raw is None:
            value = None
        elif target.startswith("range:"):
            if not isinstance(raw, (list, tuple)) or len(raw) != 2:
                raise AudioEditError(f"{target} takes [min, max].")
            value = (_number(raw[0], target), _number(raw[1], target))
        else:
            value = _number(raw, target)
        properties.append(HircPropertyChange(_object_id(item.get("object"), "object"), target, value))
    removed = tuple((_object_id(item.get("container"), "container"), _object_id(item.get("sound"), "sound"))
                    for item in document.get("removed_variations") or ())
    added = []
    for item in document.get("added_variations") or ():
        weight = item.get("weight")
        if weight is not None and (isinstance(weight, bool) or not isinstance(weight, int) or weight < 0):
            raise AudioEditError(f"A variation weight is a whole number: {weight!r}.")
        added.append(VariationRequest(_object_id(item.get("container"), "container"),
                                      _object_id(item.get("template_sound"), "template sound"),
                                      Path(project_path(item.get("audio"), what="audio file")), weight))
    return SoundBankEditPlan(tuple(values), tuple(properties), removed, tuple(added))


# --------------------------------------------------------------------------- component <-> JSON


def _sha(value: object, label: str, *, required: bool) -> str:
    text = str(value or "").casefold()
    if not text and not required:
        return ""
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise AudioEditError(f"{label} is not a SHA-256: {value!r}.")
    return text


def component_document(component: AudioEditComponent) -> dict:
    """The component's `cdmwproj.json` entry: sorted keys, POSIX paths, no machine-local path."""

    document = {
        "banks": [{"base_sha256": edit.base_sha256, "path": game_path(edit.path, ".bnk"), "plan": plan_document(edit.plan)}
                  for edit in component.banks],
        "experimental": bool(component.experimental),
        "id": str(component.id),
        "kind": AUDIO_EDIT,
        "languages": list(component.languages),
        "media": [{"asset": project_path(item.asset, what="replacement .wem"), "banks": list(item.banks),
                   "base_sha256": item.base_sha256, "kind": item.kind, "sha256": item.sha256,
                   "target": game_path(item.target, ".wem")} for item in component.media],
        "notes": list(component.notes),
        "paths": list(component.declared_paths),
        "schema": SCHEMA,
        "title": str(component.title),
    }
    return _sorted(document)


def _sorted(value):
    if isinstance(value, dict):
        return {key: _sorted(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_sorted(item) for item in value]
    return value


def component_from_document(document: Mapping) -> AudioEditComponent:
    """Reads and checks a component entry. `languages` and `paths` are derived, so they are not trusted."""

    if not isinstance(document, Mapping) or document.get("kind") != AUDIO_EDIT:
        raise AudioEditError("This is not an audio_edit component.")
    if document.get("schema") != SCHEMA:
        raise AudioEditError(f"audio_edit schema {document.get('schema')!r} is not one this CDMW reads.")
    identifier = str(document.get("id") or "").strip()
    if not identifier:
        raise AudioEditError("An audio_edit component needs an id.")
    banks = []
    seen_banks: set[str] = set()
    for item in document.get("banks") or ():
        path = game_path(item.get("path"), ".bnk")
        if path in seen_banks:
            raise AudioEditError(f"{path} has two plans in one component; merge them into one.")
        seen_banks.add(path)
        banks.append(BankEdit(path, plan_from_document(item.get("plan") or {}),
                              _sha(item.get("base_sha256"), f"{path} base", required=False)))
    media = []
    seen_media: set[str] = set()
    for item in document.get("media") or ():
        target = game_path(item.get("target"), ".wem")
        if target in seen_media:
            raise AudioEditError(f"{target} is replaced twice in one component.")
        seen_media.add(target)
        asset = project_path(item.get("asset"), what="replacement .wem")
        if not asset.casefold().endswith(".wem"):
            raise AudioEditError(f"{asset} is not a .wem; the project keeps the finished replacement.")
        media.append(MediaReplacement(target, asset, _sha(item.get("sha256"), asset, required=True),
                                      _sha(item.get("base_sha256"), f"{target} base", required=False),
                                      tuple(game_path(path, ".bnk") for path in item.get("banks") or ())))
    return AudioEditComponent(identifier, str(document.get("title") or identifier), tuple(banks), tuple(media),
                              bool(document.get("experimental", True)),
                              tuple(str(note) for note in document.get("notes") or ()))


# --------------------------------------------------------------------------- conflicts and languages


@dataclass(frozen=True, slots=True)
class AudioConflict:
    path: str
    components: tuple[str, ...]
    reason: str


def plan_keys(plan: SoundBankEditPlan) -> set[tuple]:
    """What a plan changes in its bank; two plans on one bank compose when these do not meet."""

    keys: set[tuple] = {("value", edit.object_id, edit.target) for edit in plan.values}
    for change in plan.properties:
        name = change.target.split(":")[1]
        keys.add(("property", change.object_id, change.target.split(":")[0], name))
        if change.target.startswith("range:"):
            keys.update({("value", change.object_id, f"range:{name}:min"), ("value", change.object_id, f"range:{name}:max")})
        else:
            keys.add(("value", change.object_id, change.target))
    keys.update(("variation", container, sound) for container, sound in plan.removed_variations)
    return keys


def _describe(key: tuple) -> str:
    if key[0] == "variation":
        return f"sound {key[2]} in container {key[1]}"
    return f"{key[-1] if key[0] == 'property' else key[2]} of object {key[1]}"


def component_conflicts(components: Sequence[AudioEditComponent]) -> tuple[AudioConflict, ...]:
    """Where enabled components disagree. Identical media are kept once; bank plans compose unless they touch
    the same value; a bank one component edits and another component's media rewrites composes in order."""

    conflicts: list[AudioConflict] = []
    media: dict[str, list[tuple[str, str]]] = {}
    for component in components:
        for item in component.media:
            media.setdefault(item.target, []).append((component.id, item.sha256))
    for path, users in sorted(media.items()):
        if len({digest for _owner, digest in users}) > 1:
            conflicts.append(AudioConflict(path, tuple(owner for owner, _digest in users),
                                           "Two components replace this file with different audio."))
    plans: dict[str, list[tuple[str, set[tuple]]]] = {}
    for component in components:
        for edit in component.banks:
            plans.setdefault(edit.path, []).append((component.id, plan_keys(edit.plan)))
    for path, users in sorted(plans.items()):
        for index, (owner, keys) in enumerate(users):
            for other, other_keys in users[index + 1:]:
                shared = sorted(keys & other_keys)
                if shared:
                    conflicts.append(AudioConflict(path, (owner, other),
                                                   "Both change " + ", ".join(_describe(key) for key in shared[:5])
                                                   + (" and more." if len(shared) > 5 else ".")))
    return tuple(conflicts)


def language_advisory(components: Iterable[AudioEditComponent], dmm_selected: str) -> str:
    """DMM's notice when the components write voice languages DMM does not mount; "" otherwise."""

    languages = sorted({language for component in components for language in component.languages})
    return dmm_language_advisory(languages, dmm_selected) if languages else ""


__all__ = [
    "AUDIO_EDIT",
    "MEDIA_BANK_MEDIA",
    "MEDIA_NAMED_VOICE",
    "SCHEMA",
    "AudioConflict",
    "AudioEditComponent",
    "AudioEditError",
    "BankEdit",
    "MediaReplacement",
    "component_conflicts",
    "component_document",
    "component_from_document",
    "game_path",
    "language_advisory",
    "media_kind",
    "path_language",
    "plan_document",
    "plan_from_document",
    "plan_keys",
    "project_path",
]
