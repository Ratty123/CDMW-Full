"""Atmosphere & Weather studio: find the presets, hold the edits, build and export the mod.

Experimental and untested in game. The game archives are only read: the
presets are looked up by exact path in the archive tables (never by reading
the game's 52,000 prefabs), the edits are applied to copies in memory with
:mod:`cdmw.core.environment_prefab` and :mod:`cdmw.core.reflect_xml_edit`, and
the result is written as a DMM archive-group mod whose ``manifest.json``
carries the declarative edits under ``atmosphere_edits`` so the studio can
reopen it.

Edits are a plain JSON shape, so recipes, drafts and the manifest share it::

    {"version": 1,
     "files": {"<archive path>": {"values": {"<key>": value, ...},
                                  "presence": {"<key>": true | false, ...},
                                  "textures": {"<texture key>": "<new .dds path>", ...}}},
     "texture_files": {"<linked .dds path>": "<local .dds file>"}}

``texture_files`` stays local: replacement DDS files are not exported yet (a
DDS shipped to DMM needs its stored mip sizes and archive flags normalised, as
the hair exporter does), so export refuses them and recipes leave them out.
Edit a linked texture in the Texture Editor instead, or swap the path.

Values are JSON numbers, booleans, lists of numbers, or ``"#RRGGBBAA"`` for a
colour. ``presence`` (Override / Inherited) is the Slice 2 presence-mask edit.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.environment_prefab import (
    EnvironmentPrefabError,
    EnvironmentPreset,
    build_environment_prefab,
    check_value,
    read_environment_prefab,
    same_value,
)
from cdmw.core.reflect_xml_edit import ReflectXmlError, XmlPreset, apply_xml_values, read_xml_preset
from cdmw.domain.atmosphere import catalog
from cdmw.domain.archives.prefab_values import color_from_xml, color_to_xml
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.models import ArchiveEntry

ATMOSPHERE_MANIFEST_KEY = "atmosphere_edits"
CDMW_GENERATOR = "Crimson Desert Mod Workbench"
GENERATOR = f"{CDMW_GENERATOR} - atmosphere studio"
RECIPE_FORMAT = "cdmw-atmosphere-recipe"
EDITS_VERSION = 1
DMM_ARCHIVE_GROUP = "0036"
EXPERIMENTAL_NOTE = ("Atmosphere & Weather edits are experimental and have not been tested in game. "
                     "Disable the mod in DMM to undo it. The game's own files were only read.")


class AtmosphereError(ValueError):
    """An atmosphere studio operation that cannot be done; the message is for the user."""


# --- the edits ---------------------------------------------------------------------------


def _json_value(value: object) -> object:
    if isinstance(value, tuple):
        return list(value)
    return value


@dataclass
class AtmosphereEdits:
    """Edits per archive path. Mutable; copy with :meth:`copy` before sharing with a worker."""

    files: dict[str, dict[str, dict[str, object]]] = field(default_factory=dict)
    texture_files: dict[str, str] = field(default_factory=dict)

    def copy(self) -> "AtmosphereEdits":
        return AtmosphereEdits.from_data(self.to_data())

    def _file(self, path: str) -> dict[str, dict[str, object]]:
        key = catalog.normalize(path)
        return self.files.setdefault(key, {"values": {}, "presence": {}, "textures": {}})

    def of(self, path: str) -> dict[str, dict[str, object]]:
        found = self.files.get(catalog.normalize(path)) or {}
        return {"values": dict(found.get("values") or {}), "presence": dict(found.get("presence") or {}),
                "textures": dict(found.get("textures") or {})}

    def set_value(self, path: str, key: str, value: object) -> None:
        self._file(path)["values"][key] = _json_value(value)

    def clear_value(self, path: str, key: str) -> None:
        found = self.files.get(catalog.normalize(path))
        if found:
            found["values"].pop(key, None)
            self._prune(path)

    def set_presence(self, path: str, key: str, present: Optional[bool]) -> None:
        """``True`` adds (Override), ``False`` removes (Inherited), ``None`` keeps the shipped state."""
        if present is None:
            found = self.files.get(catalog.normalize(path))
            if found:
                found["presence"].pop(key, None)
                self._prune(path)
            return
        self._file(path)["presence"][key] = bool(present)

    def set_texture(self, path: str, key: str, new_path: Optional[str]) -> None:
        if not new_path:
            found = self.files.get(catalog.normalize(path))
            if found:
                found["textures"].pop(key, None)
                self._prune(path)
            return
        self._file(path)["textures"][key] = str(new_path).replace("\\", "/").strip()

    def set_texture_file(self, texture_path: str, local_file: Optional[str]) -> None:
        key = catalog.normalize(texture_path)
        if local_file:
            self.texture_files[key] = str(local_file)
        else:
            self.texture_files.pop(key, None)

    def clear_file(self, path: str) -> None:
        self.files.pop(catalog.normalize(path), None)

    def _prune(self, path: str) -> None:
        key = catalog.normalize(path)
        found = self.files.get(key)
        if found is not None and not any(found.get(part) for part in ("values", "presence", "textures")):
            self.files.pop(key, None)

    @property
    def is_empty(self) -> bool:
        return not self.edited_paths() and not self.texture_files

    def edited_paths(self) -> tuple[str, ...]:
        return tuple(path for path, parts in self.files.items()
                     if any(parts.get(part) for part in ("values", "presence", "textures")))

    def count(self) -> int:
        return sum(len(parts.get(part) or {}) for parts in self.files.values()
                   for part in ("values", "presence", "textures")) + len(self.texture_files)

    def to_data(self) -> dict[str, object]:
        files = {}
        for path in sorted(self.edited_paths()):
            parts = self.files[path]
            files[path] = {part: dict(sorted((parts.get(part) or {}).items()))
                           for part in ("values", "presence", "textures") if parts.get(part)}
        data: dict[str, object] = {"version": EDITS_VERSION, "files": files}
        if self.texture_files:
            data["texture_files"] = dict(sorted(self.texture_files.items()))
        return data

    @classmethod
    def from_data(cls, data: object) -> "AtmosphereEdits":
        """Edits from their JSON shape; anything malformed is refused, not guessed at."""
        if not isinstance(data, Mapping):
            raise AtmosphereError("The atmosphere edits are not a JSON object.")
        version = data.get("version", EDITS_VERSION)
        if version != EDITS_VERSION:
            raise AtmosphereError(f"These atmosphere edits are version {version}; this CDMW reads version 1.")
        files = data.get("files") or {}
        if not isinstance(files, Mapping):
            raise AtmosphereError("The atmosphere edits' files are not a JSON object.")
        edits = cls()
        for path, parts in files.items():
            if not catalog.is_atmosphere_path(str(path)):
                raise AtmosphereError(f"{path} is not one of the files the Atmosphere & Weather studio edits.")
            if not isinstance(parts, Mapping):
                raise AtmosphereError(f"The edits of {path} are not a JSON object.")
            for part in ("values", "presence", "textures"):
                section = parts.get(part) or {}
                if not isinstance(section, Mapping):
                    raise AtmosphereError(f"{path}: {part} is not a JSON object.")
                for key, value in section.items():
                    if part == "values":
                        edits.set_value(str(path), str(key), value)
                    elif part == "presence":
                        if not isinstance(value, bool):
                            raise AtmosphereError(f"{path}: presence of {key} must be true or false.")
                        edits.set_presence(str(path), str(key), value)
                    else:
                        if not isinstance(value, str):
                            raise AtmosphereError(f"{path}: texture {key} must be a path.")
                        edits.set_texture(str(path), str(key), value)
        textures = data.get("texture_files") or {}
        if not isinstance(textures, Mapping):
            raise AtmosphereError("The atmosphere edits' texture files are not a JSON object.")
        for texture, local in textures.items():
            if catalog.normalize(str(texture)) not in catalog.LINKED_TEXTURES:
                raise AtmosphereError(f"{texture} is not a linked sky or climate texture.")
            edits.set_texture_file(str(texture), str(local))
        return edits


# --- the library of shipped files --------------------------------------------------------


@dataclass(frozen=True)
class AtmosphereFile:
    path: str
    kind: str  # "prefab" or "xml"
    entry: ArchiveEntry
    data: bytes
    sha256: str
    package: str
    dlc: bool
    prefab: Optional[EnvironmentPreset] = None
    xml: Optional[XmlPreset] = None
    error: str = ""

    @property
    def label(self) -> str:
        return catalog.preset_label(self.path)

    @property
    def state(self) -> str:
        if self.error:
            return self.error
        return self.prefab.state if self.prefab is not None else ""

    def values(self) -> dict[str, object]:
        if self.prefab is not None:
            return self.prefab.values()
        if self.xml is not None:
            return {item.key: item.value for item in self.xml.values if item.kind not in ("text", "path")}
        return {}


@dataclass(frozen=True)
class AtmosphereLibrary:
    files: Mapping[str, AtmosphereFile]
    textures: Mapping[str, ArchiveEntry]
    particles: tuple[str, ...]
    missing: tuple[str, ...]
    root: str = ""

    def file(self, path: str) -> Optional[AtmosphereFile]:
        return self.files.get(catalog.normalize(path))

    @property
    def presets(self) -> tuple[AtmosphereFile, ...]:
        return tuple(item for item in self.files.values() if item.kind == "prefab")


def _package_of(entry: ArchiveEntry) -> str:
    pamt = getattr(entry, "pamt_path", None)
    if not pamt:
        return ""
    parts = Path(pamt).parts
    if "dlc" in [part.lower() for part in parts]:
        index = [part.lower() for part in parts].index("dlc")
        return "/".join(parts[index:-1])
    return Path(pamt).parent.name


def locate_atmosphere_entries(entries: Iterable[ArchiveEntry]) -> dict[str, ArchiveEntry]:
    """The archive entries of the studio's files, picked out by exact path (metadata only)."""

    wanted = set(catalog.PRESET_PATHS) | set(catalog.XML_PATHS) | set(catalog.LINKED_TEXTURES)
    found: dict[str, ArchiveEntry] = {}
    for entry in entries:
        path = catalog.normalize(getattr(entry, "path", ""))
        if (path in wanted or catalog.is_weather_particle(path)) and path not in found:
            found[path] = entry
    return found


_LIBRARY_LOCK = threading.Lock()
_LIBRARY_CACHE: dict[str, tuple[tuple, dict[str, ArchiveEntry]]] = {}


def _pamt_stamp(root: Path) -> tuple:
    from cdmw.core.archive_format import discover_pamt_files

    stamp = []
    for pamt in sorted(discover_pamt_files(root)):
        try:
            stat = pamt.stat()
        except OSError:
            continue
        stamp.append((str(pamt), stat.st_size, stat.st_mtime_ns))
    return tuple(stamp)


def find_atmosphere_entries(
    root: Path | str,
    *,
    scan: Optional[Callable[[Path], Iterable[ArchiveEntry]]] = None,
    stop_event: Optional[threading.Event] = None,
) -> dict[str, ArchiveEntry]:
    """Look the studio's files up in the game folder's archive tables, kept until a .pamt changes."""

    text = str(root or "").strip()
    if not text or not Path(text).is_dir():
        raise AtmosphereError("Set the game folder in Archive Browser before opening Atmosphere & Weather.")
    root = Path(text)
    key = str(root.resolve()).lower()
    stamp = _pamt_stamp(root) if scan is None else ()
    if scan is None:
        with _LIBRARY_LOCK:
            cached = _LIBRARY_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            return dict(cached[1])
        from cdmw.core.archive_scan_cache import scan_archive_entries as scan
    raise_if_cancelled(stop_event, "Opening Atmosphere & Weather was cancelled.")
    found = locate_atmosphere_entries(scan(root))
    if stamp:
        with _LIBRARY_LOCK:
            _LIBRARY_CACHE[key] = (stamp, dict(found))
    return found


def load_atmosphere_library(
    located: Mapping[str, ArchiveEntry],
    read: Callable[[ArchiveEntry], bytes],
    *,
    root: str = "",
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> AtmosphereLibrary:
    """Read the presets and XMLs (only those files) and decode each one."""

    targets = [path for path in (*catalog.PRESET_PATHS, *catalog.XML_PATHS)]
    files: dict[str, AtmosphereFile] = {}
    missing: list[str] = []
    for number, path in enumerate(targets):
        raise_if_cancelled(stop_event, "Opening Atmosphere & Weather was cancelled.")
        if on_progress is not None:
            on_progress(number, len(targets), path)
        entry = located.get(path)
        if entry is None:
            missing.append(path)
            continue
        package = _package_of(entry)
        dlc = path in catalog.DLC_ONLY_PATHS or package.lower().startswith("dlc")
        try:
            data = bytes(read(entry))
        except Exception as exc:  # noqa: BLE001 - one unreadable file is named, not fatal
            files[path] = AtmosphereFile(path, "xml" if path.endswith(".xml") else "prefab", entry, b"", "",
                                         package, dlc, error=f"could not be read: {exc}")
            continue
        digest = hashlib.sha256(data).hexdigest()
        if path.endswith(".xml"):
            try:
                files[path] = AtmosphereFile(path, "xml", entry, data, digest, package, dlc, xml=read_xml_preset(data))
            except ReflectXmlError as exc:
                files[path] = AtmosphereFile(path, "xml", entry, data, digest, package, dlc, error=str(exc))
            continue
        try:
            preset = read_environment_prefab(data)
        except EnvironmentPrefabError as exc:
            files[path] = AtmosphereFile(path, "prefab", entry, data, digest, package, dlc, error=str(exc))
            continue
        files[path] = AtmosphereFile(path, "prefab", entry, data, digest, package, dlc, prefab=preset)
    if on_progress is not None:
        on_progress(len(targets), len(targets), "")
    textures = {path: located[path] for path in catalog.LINKED_TEXTURES if path in located}
    particles = tuple(sorted(path for path in located if catalog.is_weather_particle(path)))
    return AtmosphereLibrary(files, textures, particles, tuple(missing), str(root))


# --- reading values with edits applied ---------------------------------------------------


def field_kind(item: AtmosphereFile, key: str) -> str:
    if item.prefab is not None:
        found = item.prefab.field(key)
        return found.kind if found is not None else ""
    if item.xml is not None:
        found = item.xml.value(key)
        return found.kind if found is not None else ""
    return ""


def effective_values(item: AtmosphereFile, edits: Optional[AtmosphereEdits]) -> dict[str, object]:
    """``key -> value`` the file would hold with ``edits``: shipped values, edited values, presence."""

    values = item.values()
    if edits is None:
        return values
    own = edits.of(item.path)
    for key, present in own["presence"].items():
        if present is False:
            values.pop(key, None)
    for key, value in own["values"].items():
        kind = field_kind(item, key)
        try:
            values[key] = check_value(kind, value, key) if kind else value
        except EnvironmentPrefabError:
            values[key] = value
    return values


def normalized_value(kind: str, value: object) -> object:
    """A value in its JSON-friendly display form (colours as #rrggbbaa)."""

    if kind == "color" and value is not None and not isinstance(value, str):
        return color_to_xml(value)
    return _json_value(value)


def build_file(item: AtmosphereFile, edits: AtmosphereEdits) -> bytes:
    """The file with its edits applied; the shipped bytes when it has none."""

    own = edits.of(item.path)
    if not any(own.values()):
        return item.data
    if item.error or (item.prefab is not None and item.prefab.state):
        raise AtmosphereError(f"{item.path} cannot be changed: {item.state}.")
    try:
        if item.kind == "xml":
            if own["presence"]:
                raise AtmosphereError(f"{item.path}: XML presets have no Override/Inherited values.")
            values = dict(own["values"])
            values.update(own["textures"])
            return apply_xml_values(item.data, values)
        return build_environment_prefab(item.data, values=own["values"], textures=own["textures"],
                                        presence=own["presence"])
    except (EnvironmentPrefabError, ReflectXmlError) as exc:
        raise AtmosphereError(f"{item.label}: {exc}") from exc


@dataclass(frozen=True)
class AtmosphereOutput:
    path: str
    entry: ArchiveEntry
    data: bytes
    dlc: bool


def build_outputs(library: AtmosphereLibrary, edits: AtmosphereEdits,
                  stop_event: Optional[threading.Event] = None) -> tuple[AtmosphereOutput, ...]:
    """Every file the edits change, built and checked; files left as shipped are left out."""

    outputs: list[AtmosphereOutput] = []
    for path in edits.edited_paths():
        raise_if_cancelled(stop_event, "Building the atmosphere mod was cancelled.")
        item = library.file(path)
        if item is None:
            raise AtmosphereError(f"{path} is not in the game archives this studio read.")
        data = build_file(item, edits)
        if data != item.data:
            outputs.append(AtmosphereOutput(item.path, item.entry, data, item.dlc))
    if edits.texture_files:
        raise AtmosphereError(
            "Replacement DDS files are not exported from Atmosphere & Weather yet: "
            + ", ".join(sorted(edits.texture_files)) + ". Edit the texture in the Texture Editor and export it "
            "there, or swap the path to another game texture.")
    return tuple(outputs)


# --- diff, batch apply, starters ---------------------------------------------------------


@dataclass(frozen=True)
class DiffRow:
    key: str
    label: str
    section: str
    left: object
    right: object
    left_set: bool
    right_set: bool

    @property
    def differs(self) -> bool:
        if self.left_set != self.right_set:
            return True
        return self.left_set and self.left != self.right


def _field_meta(item: AtmosphereFile, key: str) -> tuple[str, str, str]:
    """(kind, label, section) of a key in a file."""

    if item.prefab is not None:
        found = item.prefab.field(key)
        if found is not None:
            return found.kind, catalog.field_label(found.member), catalog.section_for(found.owner_type)
    if item.xml is not None:
        found = item.xml.value(key)
        if found is not None:
            section = catalog.LIGHTS if key.startswith("light:") else catalog.POST
            return found.kind, key.split(".", 1)[-1], section
    return "", key, catalog.POST


def diff_presets(library: AtmosphereLibrary, left: str, right: str,
                 edits: Optional[AtmosphereEdits] = None, *, only_different: bool = True) -> tuple[DiffRow, ...]:
    """Values of two files side by side, edits included."""

    a, b = library.file(left), library.file(right)
    if a is None or b is None:
        raise AtmosphereError("Choose two presets the studio has read.")
    left_values, right_values = effective_values(a, edits), effective_values(b, edits)
    rows = []
    for key in sorted(set(left_values) | set(right_values)):
        kind, label, section = _field_meta(a if key in left_values else b, key)
        lv, rv = left_values.get(key), right_values.get(key)
        row = DiffRow(key, label, section, normalized_value(kind, lv), normalized_value(kind, rv),
                      key in left_values, key in right_values)
        if kind in ("float", "float2", "float3", "float4") and row.left_set and row.right_set \
                and same_value(kind, lv, rv):
            row = DiffRow(key, label, section, row.left, row.left, True, True)
        if only_different and not row.differs:
            continue
        rows.append(row)
    return tuple(rows)


SET = "set"
ADDED = "added"
SWITCHED_ON = "set and switched on (its stored check flag removed)"
SET_CHECK_OFF = "set, but its check flag is stored off, so the game may ignore it (use Override)"
INHERITED = "inherited: turn on Override to add it"
NOT_DECLARED = "not in this preset"


@dataclass(frozen=True)
class BatchOutcome:
    path: str
    outcome: str

    @property
    def changed(self) -> bool:
        return self.outcome in (SET, ADDED, SWITCHED_ON, SET_CHECK_OFF)


def batch_apply(library: AtmosphereLibrary, edits: AtmosphereEdits, paths: Sequence[str], key: str,
                value: object, *, override: bool = False) -> tuple[BatchOutcome, ...]:
    """Set ``key`` to ``value`` in every checked file that can take it; say why the others cannot.

    With ``override``, a preset that inherits the value gets it added
    (presence-mask authoring) where its type allows that.
    """

    outcomes = []
    for path in paths:
        item = library.file(path)
        if item is None:
            outcomes.append(BatchOutcome(path, NOT_DECLARED))
            continue
        if item.state:
            outcomes.append(BatchOutcome(path, f"cannot be changed: {item.state}"))
            continue
        kind = field_kind(item, key)
        if not kind:
            outcomes.append(BatchOutcome(path, NOT_DECLARED))
            continue
        try:
            checked = check_value(kind, value, key)
        except EnvironmentPrefabError as exc:
            outcomes.append(BatchOutcome(path, str(exc)))
            continue
        present = key in item.values()
        own = edits.of(path)
        if own["presence"].get(key) is False:
            present = False
        elif own["presence"].get(key) is True:
            present = True
        if not present:
            found = item.prefab.field(key) if item.prefab is not None else None
            if not override or found is None or not found.presence_editable:
                outcomes.append(BatchOutcome(path, INHERITED if found is not None and found.presence_editable
                                             else "inherited (this value cannot be added)"))
                continue
            edits.set_presence(path, key, True)
            edits.set_value(path, key, normalized_value(kind, checked))
            outcomes.append(BatchOutcome(path, ADDED))
            continue
        edits.set_value(path, key, normalized_value(kind, checked))
        found = item.prefab.field(key) if item.prefab is not None else None
        if found is not None and found.check == "stored" and own["presence"].get(key) is not True:
            if override and found.presence_editable:
                edits.set_presence(path, key, True)
                outcomes.append(BatchOutcome(path, SWITCHED_ON))
            else:
                outcomes.append(BatchOutcome(path, SET_CHECK_OFF))
            continue
        outcomes.append(BatchOutcome(path, SET))
    return tuple(outcomes)


def apply_starter(library: AtmosphereLibrary, edits: AtmosphereEdits, starter: catalog.StarterPreset,
                  paths: Optional[Sequence[str]] = None, *, override: bool = False) -> tuple[BatchOutcome, ...]:
    """A ``Start from...`` preset over the chosen presets (all of them by default)."""

    chosen = tuple(paths) if paths is not None else tuple(item.path for item in library.presets)
    outcomes: list[BatchOutcome] = []
    for owner, member, value in starter.values:
        for outcome in batch_apply(library, edits, chosen, f"{owner}.{member}", value, override=override):
            outcomes.append(BatchOutcome(f"{outcome.path} ({member})", outcome.outcome))
    return tuple(outcomes)


def copy_preset_values(library: AtmosphereLibrary, edits: AtmosphereEdits, source: str, target: str,
                       *, override: bool = False) -> tuple[BatchOutcome, ...]:
    """``Start from`` another shipped preset: its values onto ``target`` where both can hold them."""

    origin = library.file(source)
    if origin is None:
        raise AtmosphereError("Choose a preset to start from.")
    outcomes: list[BatchOutcome] = []
    for key, value in effective_values(origin, edits).items():
        if key.startswith("material:"):
            continue  # material parameters differ per preset family
        outcome = batch_apply(library, edits, (target,), key, value, override=override)[0]
        if outcome.outcome != NOT_DECLARED:
            outcomes.append(BatchOutcome(key, outcome.outcome))
    return tuple(outcomes)


# --- recipes and drafts ------------------------------------------------------------------


def recipe_to_json(edits: AtmosphereEdits, library: Optional[AtmosphereLibrary] = None, *, title: str = "") -> str:
    """A standalone recipe: the edits plus each source file's hash, so a game update is noticed."""

    data = edits.to_data()
    data.pop("texture_files", None)  # local file paths stay on this computer
    sources = {}
    if library is not None:
        for path in data.get("files", {}):  # type: ignore[union-attr]
            item = library.file(path)
            if item is not None:
                sources[path] = item.sha256
    recipe = {"format": RECIPE_FORMAT, "title": title, "note": "Experimental; untested in game.",
              ATMOSPHERE_MANIFEST_KEY: data, "sources": sources}
    return json.dumps(recipe, indent=2, ensure_ascii=False) + "\n"


def recipe_from_json(text: str, library: Optional[AtmosphereLibrary] = None) -> tuple[AtmosphereEdits, tuple[str, ...]]:
    """Edits from a recipe (or from a mod's manifest.json), and warnings for the user."""

    try:
        data = json.loads(text)
    except ValueError as exc:
        raise AtmosphereError(f"The recipe is not JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise AtmosphereError("The recipe is not a JSON object.")
    if data.get("format") not in (RECIPE_FORMAT, None) and ATMOSPHERE_MANIFEST_KEY not in data:
        raise AtmosphereError("This file is not an Atmosphere & Weather recipe.")
    body = data.get(ATMOSPHERE_MANIFEST_KEY, data if "files" in data else None)
    if body is None:
        raise AtmosphereError("This file holds no atmosphere edits.")
    edits = AtmosphereEdits.from_data(body)
    warnings: list[str] = []
    sources = data.get("sources") or {}
    if library is not None:
        for path in edits.edited_paths():
            item = library.file(path)
            if item is None:
                warnings.append(f"{path} is not in this game's archives; its edits will not apply.")
            elif isinstance(sources, Mapping) and sources.get(path) and sources[path] != item.sha256:
                warnings.append(f"{catalog.preset_label(path)} changed since this recipe was made "
                                "(a game update); edits that still fit are kept.")
    return edits, tuple(warnings)


def check_edits(library: AtmosphereLibrary, edits: AtmosphereEdits) -> tuple[str, ...]:
    """Build every edited file; the problems, one line each (empty when all build)."""

    problems = []
    for path in edits.edited_paths():
        item = library.file(path)
        if item is None:
            problems.append(f"{path}: not in the game archives")
            continue
        try:
            build_file(item, edits)
        except AtmosphereError as exc:
            problems.append(str(exc))
    if edits.texture_files:
        problems.append("Replacement DDS files are not exported from Atmosphere & Weather yet: "
                        + ", ".join(sorted(edits.texture_files)) + ".")
    return tuple(problems)


def save_draft(edits: AtmosphereEdits, path: Path | str) -> None:
    """Keep unsaved edits across restarts (an empty set removes the draft)."""

    from cdmw.core.atomic_file import atomic_write_text

    target = Path(path)
    if edits.is_empty:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps({"format": "cdmw-atmosphere-draft", ATMOSPHERE_MANIFEST_KEY: edits.to_data()},
                                         indent=2) + "\n")


def load_draft(path: Path | str) -> Optional[AtmosphereEdits]:
    """The saved draft, or ``None`` when there is none or it cannot be read."""

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        edits = AtmosphereEdits.from_data(data.get(ATMOSPHERE_MANIFEST_KEY))
    except (OSError, ValueError, AttributeError):
        return None
    return None if edits.is_empty else edits


# --- export and reopen -------------------------------------------------------------------


def _sanitize(title: str) -> str:
    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    return sanitize_mod_package_folder_name(title)


def is_atmosphere_mod(folder: Path | str) -> bool:
    try:
        manifest = json.loads((Path(folder) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(manifest, dict) and str(manifest.get("generator", "")) == GENERATOR
            and isinstance(manifest.get(ATMOSPHERE_MANIFEST_KEY), Mapping))


def mod_destination(parent: Path | str, title: str) -> tuple[Path, bool]:
    """The mod folder for ``title`` and whether it replaces an atmosphere mod CDMW wrote."""

    title = str(title or "").strip()
    if not title or len(title) > 120:
        raise AtmosphereError("Name the mod (at most 120 characters).")
    folder = Path(parent) / _sanitize(title)
    if not folder.exists():
        return folder, False
    if folder.is_dir() and is_atmosphere_mod(folder):
        return folder, True
    raise AtmosphereError(f"A folder named {folder.name} already exists and is not an atmosphere mod CDMW wrote. "
                          "Choose another mod name.")


@dataclass(frozen=True)
class AtmosphereExportResult:
    folder: Path
    title: str
    paths: tuple[str, ...]
    dlc_paths: tuple[str, ...]
    replaced: bool
    zip_path: Optional[Path] = None


def _staging_parent(folder: Path) -> Path:
    above = folder.parent.parent
    if above != folder.parent and above.drive.lower() == folder.parent.drive.lower():
        try:
            probe = Path(tempfile.mkdtemp(prefix=".cdmw-probe-", dir=above))
        except OSError:
            return folder.parent
        probe.rmdir()
        return above
    return folder.parent


def export_atmosphere_mod(
    library: AtmosphereLibrary,
    edits: AtmosphereEdits,
    *,
    parent: Path | str,
    title: str,
    author: str = "",
    version: str = "1.0",
    description: str = "",
    make_zip: bool = False,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    validate_output: Optional[Callable[[Path], None]] = None,
) -> AtmosphereExportResult:
    """Write the edited files as the DMM archive-group mod ``title`` under ``parent``.

    Built beside the target, read back from the written archive, then swapped
    in, so a failed build leaves an earlier version in place. A folder CDMW
    did not write is never replaced. The game archives are only read.
    """

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.core.atomic_file import atomic_publish_directory
    from cdmw.core.protected_roots import check_writable
    from cdmw.domain.archives.mutation import ArchivePatchRequest
    from cdmw.services.archive_overlay_package_service import export_archive_overlay_package

    title = str(title or "").strip()
    folder, replaced = mod_destination(Path(parent), title)
    outputs = build_outputs(library, edits, stop_event)
    if not outputs:
        raise AtmosphereError("The edits change nothing; there is no mod to write.")
    log = on_log or (lambda _text: None)
    for item in outputs:
        log(f"Edited: {item.path}" + (" (DLC only)" if item.dlc else ""))
    requests = [ArchivePatchRequest(item.entry, item.data) for item in outputs]
    check_writable(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    root = Path(library.root) if library.root else None
    dlc_paths = tuple(item.path for item in outputs if item.dlc)
    description = str(description or "").strip() or (
        "Atmosphere & Weather edits (experimental) for " + ", ".join(catalog.preset_label(item.path)
                                                                     for item in outputs[:4])
        + (" and others" if len(outputs) > 4 else "") + ".")
    with tempfile.TemporaryDirectory(prefix=".cdmw-atmosphere-", dir=_staging_parent(folder)) as staging:
        stage = Path(staging) / folder.name
        stage.mkdir()
        shared = export_archive_overlay_package(requests, package_root=stage, group=DMM_ARCHIVE_GROUP,
                                                game_root=root, on_log=on_log, stop_event=stop_event)
        wanted = {catalog.normalize(item.path): item.data for item in outputs}
        packaged = parse_archive_pamt(stage / shared.group / "0.pamt")
        if len(packaged) != len(wanted) or any(
                read_archive_entry_data(entry)[0] != wanted.get(catalog.normalize(entry.path)) for entry in packaged):
            raise AtmosphereError("The written mod archive does not read back as the edited files.")
        sources = {item.path: library.file(item.path).sha256 for item in outputs if library.file(item.path)}
        manifest = {
            "format": "v1", "schema_version": 1, "kind": "archive_override_mod", "name": title, "title": title,
            "game": "Crimson Desert", "target_game": shared.target_game, "version": version, "author": author,
            "description": description, "generator": GENERATOR, "files_dir": ".", "manager_targets": ["dmm"],
            "structure": "archive_group", "archive_group": shared.group, "file_count": shared.file_count,
            "overrides": list(shared.paths), "experimental": True, "dlc_only": list(dlc_paths),
            ATMOSPHERE_MANIFEST_KEY: edits.to_data(), "atmosphere_sources": sources,
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (stage / "modinfo.json").write_text(json.dumps(
            {"name": title, "title": title, "version": version, "author": author, "description": description},
            indent=2) + "\n", encoding="utf-8")
        dlc_line = ("\nThese files are only in the DLC; without it they do nothing:\n"
                    + "".join(f"  {path}\n" for path in dlc_paths)) if dlc_paths else ""
        (stage / "README.txt").write_text(
            f"{title}\n\n{description}\n\nEdited files:\n" + "".join(f"  {path}\n" for path in shared.paths)
            + dlc_line + "\nAdd this folder in DMM and enable it there. " + EXPERIMENTAL_NOTE + "\n",
            encoding="utf-8")
        raise_if_cancelled(stop_event, "Writing the atmosphere mod was cancelled.")
        mod_destination(Path(parent), title)  # refuse a foreign folder that appeared meanwhile
        if validate_output is not None:
            validate_output(folder)
            raise_if_cancelled(stop_event, "Writing the atmosphere mod was cancelled.")
        atomic_publish_directory(stage, folder, replace_existing=True)
    zip_path = zip_mod_folder(folder) if make_zip else None
    return AtmosphereExportResult(folder, title, tuple(shared.paths), dlc_paths, replaced, zip_path)


def zip_mod_folder(folder: Path | str, destination: Optional[Path | str] = None) -> Path:
    """A ZIP copy of a written mod folder, beside it unless ``destination`` names one."""

    from cdmw.core.atomic_file import atomic_binary_writer

    folder = Path(folder)
    target = Path(destination) if destination else folder.with_suffix(".zip")
    with atomic_binary_writer(target) as handle:
        with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    archive.write(path, PurePosixPath(folder.name, *path.relative_to(folder).parts).as_posix())
    return target


def read_atmosphere_mod(folder: Path | str) -> tuple[AtmosphereEdits, dict[str, object]]:
    """The edits an exported atmosphere mod carries, and its manifest (title, author, ...)."""

    path = Path(folder) / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AtmosphereError(f"{folder} has no readable manifest.json: {exc}") from exc
    if not isinstance(manifest, dict) or ATMOSPHERE_MANIFEST_KEY not in manifest:
        raise AtmosphereError(f"{Path(folder).name} is not an atmosphere mod CDMW wrote.")
    return AtmosphereEdits.from_data(manifest[ATMOSPHERE_MANIFEST_KEY]), manifest


def value_text(kind: str, value: object) -> str:
    """A value as the studio shows it."""

    if value is None:
        return ""
    if kind == "color":
        return value if isinstance(value, str) else color_to_xml(value)
    if kind == "bool":
        return "yes" if value else "no"
    if isinstance(value, (tuple, list)):
        return ", ".join(f"{float(item):g}" for item in value)
    if isinstance(value, float):
        return f"{value:g}" if math.isfinite(value) else str(value)
    return str(value)


def parse_value_text(kind: str, text: str) -> object:
    """The studio's text form back to a value (the inverse of :func:`value_text`)."""

    text = str(text or "").strip()
    if kind == "color":
        return color_from_xml(text)
    if kind == "bool":
        if text.lower() in ("yes", "true", "1", "on"):
            return True
        if text.lower() in ("no", "false", "0", "off"):
            return False
        raise AtmosphereError("Type yes or no.")
    try:
        if kind == "int":
            return int(text)
        if kind == "float":
            return float(text)
        if kind in ("float2", "float3", "float4"):
            parts = [part for part in text.replace(",", " ").split() if part]
            return tuple(float(part) for part in parts)
    except ValueError:
        raise AtmosphereError(f"{text!r} is not a number.") from None
    return text


__all__ = [
    "ADDED",
    "ATMOSPHERE_MANIFEST_KEY",
    "AtmosphereEdits",
    "AtmosphereError",
    "AtmosphereExportResult",
    "AtmosphereFile",
    "AtmosphereLibrary",
    "AtmosphereOutput",
    "BatchOutcome",
    "DiffRow",
    "GENERATOR",
    "INHERITED",
    "NOT_DECLARED",
    "RECIPE_FORMAT",
    "SET",
    "SET_CHECK_OFF",
    "SWITCHED_ON",
    "apply_starter",
    "batch_apply",
    "build_file",
    "build_outputs",
    "check_edits",
    "copy_preset_values",
    "diff_presets",
    "effective_values",
    "export_atmosphere_mod",
    "field_kind",
    "find_atmosphere_entries",
    "is_atmosphere_mod",
    "load_atmosphere_library",
    "load_draft",
    "locate_atmosphere_entries",
    "mod_destination",
    "normalized_value",
    "parse_value_text",
    "read_atmosphere_mod",
    "recipe_from_json",
    "recipe_to_json",
    "save_draft",
    "value_text",
    "zip_mod_folder",
]
