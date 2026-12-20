"""Morph & Refit **Load body...** sources beyond the game archives, read-only.

Two extra sources join the archive catalogue:

* **Installed DMM body mods.** Any mod in DMM's library whose game tree (at its
  root or under a numbered archive group, the layout
  :mod:`cdmw.services.dmm_character_mods` accepts) holds a character body PAC:
  a ``character/model/.../nude/*.pac`` or a ``*_nude_*.pac``. Character
  Creator, Female Armor Fit and Module libraries are labelled as such; any
  other mod (a body replacer such as a heroine body) is found by the same scan.
* **A local ``.pac`` file** chosen by the user.

Nothing here writes to a DMM mod, the DMM configuration or the game. A chosen
body is copied once into a session-owned staging folder; the copy is checked
against the source's size and timestamps before and after reading and
fingerprinted. The staged entry carries a reference-only note, so Build Mod
never ships it as part of the outfit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re

from cdmw.core.windows_paths import is_junction
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.dmm_character_mods import _TITLES, _stamp, normalized

MAX_BODY_BYTES = 256 * 1024 * 1024
#: Files one mod may hold before the scan skips it (and says so).
MAX_SCAN_FILES = 50000
#: ``prepared_note`` of every staged DMM or local body; Build Mod refuses to ship these.
REFERENCE_NOTE_PREFIX = "cdmw-refit-body-reference:"
_SIDECAR_SUFFIXES = (".pac_xml", ".dds", ".pab", ".pabc")
_BODY_NAME = re.compile(r"(?:^|_)nude(?:_|\.|$)", re.I)


def is_body_pac_path(game_path: str) -> bool:
    path = PurePosixPath(str(game_path).casefold())
    if path.suffix != ".pac" or not str(path).startswith("character/"):
        return False
    return "nude" in path.parts or bool(_BODY_NAME.search(path.name))


@dataclass(frozen=True)
class RefitBodyCandidate:
    """One body PAC the user may load; ``file`` is never opened for writing."""

    kind: str              # "dmm" or "local"
    label: str
    game_path: str
    file: Path
    stamp: tuple[int, int, int]
    mod_title: str = ""
    mod_folder: Path | None = None
    mod_kind: str = ""     # creator / fit / module / body
    selected_in_dmm: bool = False
    #: game path -> loose file of this mod (sidecars and textures), for material binding
    companions: tuple[tuple[str, Path], ...] = ()

    @property
    def display(self) -> str:
        source = self.mod_title or (self.mod_folder.name if self.mod_folder else self.file.parent.name)
        return f"{PurePosixPath(self.game_path).name} - {source}"


def _mod_title(folder: Path) -> tuple[str, str]:
    for manifest in (folder / "mod.json", *folder.glob("*/mod.json")):
        try:
            if manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size <= 1024 * 1024:
                info = json.loads(manifest.read_text(encoding="utf-8-sig")).get("modinfo", {})
                if isinstance(info, dict) and info.get("title"):
                    title = str(info["title"])
                    return title, _TITLES.get(title.casefold(), "body")
        except (OSError, ValueError, AttributeError):
            continue
    return folder.name, "body"


def _selected_mods(install: Path) -> set[str]:
    try:
        config = json.loads((install / "config.json").read_text(encoding="utf-8-sig"))
        values = config.get("activeBrowserMods", []) if isinstance(config, dict) else []
        return {normalized(v) for v in values if isinstance(v, str)}
    except (OSError, ValueError):
        return set()


@dataclass(frozen=True)
class DmmBodyScan:
    candidates: tuple[RefitBodyCandidate, ...]
    #: mod folder name -> why it was skipped
    skipped: tuple[tuple[str, str], ...] = ()

    def __iter__(self):
        return iter(self.candidates)

    def __len__(self):
        return len(self.candidates)


class _TooMany(Exception):
    pass


def scan_dmm_body_mods(saved: str = "", *, stop_event=None) -> DmmBodyScan:
    """Every body PAC in DMM's library, without following links or reading payloads.

    A mod with more than :data:`MAX_SCAN_FILES` files is skipped and reported, so
    one large unrelated mod cannot empty the list.
    """
    from cdmw.services.dmm_send import dmm_mods_folder, find_dmm

    install = Path(saved) if saved else find_dmm()
    if install is None or not (Path(install) / "DMM.exe").is_file():
        raise ValueError("DMM was not found. Choose the folder containing DMM.exe.")
    install = Path(install).resolve()
    mods_folder = dmm_mods_folder(install).resolve()
    selected = _selected_mods(install)
    result, skipped = [], []
    for folder in sorted(p for p in mods_folder.iterdir() if p.is_dir()):
        raise_if_cancelled(stop_event, "DMM body scan cancelled.")
        if folder.is_symlink() or is_junction(folder):
            skipped.append((folder.name, "linked folder"))
            continue
        try:
            files = _mod_game_files(folder, stop_event)
        except _TooMany:
            skipped.append((folder.name, f"more than {MAX_SCAN_FILES:,} files"))
            continue
        bodies = sorted(key for key in files if is_body_pac_path(key))
        if not bodies:
            continue
        title, kind = _mod_title(folder)
        identifier = normalized(folder.relative_to(mods_folder).as_posix())
        is_selected = any(p == identifier or p.startswith(identifier + "/") for p in selected)
        companions = tuple(sorted((key, path) for key, path in files.items() if key.endswith(_SIDECAR_SUFFIXES)))
        for key in bodies:
            path = files[key]
            result.append(RefitBodyCandidate(
                "dmm", f"{PurePosixPath(key).name} ({title})", key, path, _stamp(path), title, folder, kind,
                is_selected, companions))
    return DmmBodyScan(tuple(result), tuple(skipped))


def _mod_game_files(folder: Path, stop_event) -> dict[str, Path]:
    """Game-tree files of one mod: at its root or under a numbered archive group."""
    files: dict[str, Path] = {}
    counted = 0
    for parent, directories, filenames in os.walk(folder, followlinks=False):
        raise_if_cancelled(stop_event, "DMM body scan cancelled.")
        parent_path = Path(parent)
        directories[:] = [d for d in directories
                          if not (parent_path / d).is_symlink() and not is_junction(parent_path / d)]
        for name in filenames:
            counted += 1
            if counted > MAX_SCAN_FILES:
                raise _TooMany()
            path = parent_path / name
            if path.is_symlink():
                continue
            parts = path.relative_to(folder).parts
            positions = [i for i, part in enumerate(parts) if part.casefold() == "character"
                         and (i == 0 or parts[i - 1].isdigit())]
            if not positions:
                continue
            try:
                key = normalized("/".join(parts[positions[0]:]))
            except ValueError:
                continue
            files.setdefault(key, path)
    return files


def local_body_candidate(file: Path | str, game_path: str = "") -> RefitBodyCandidate:
    """A user-chosen ``.pac``; ``game_path`` names its rig folder when the file's own path does not."""
    path = Path(file)
    if path.suffix.casefold() != ".pac" or not path.is_file() or path.is_symlink():
        raise ValueError("Choose an existing .pac body file.")
    stamp = _stamp(path)
    if not 0 < stamp[0] <= MAX_BODY_BYTES:
        raise ValueError("A body PAC must be non-empty and no larger than 256 MiB.")
    inferred = game_path or _game_path_from_disk(path)
    if inferred:
        inferred = normalized(inferred)
        if not inferred.startswith("character/model/") or not inferred.endswith(".pac"):
            raise ValueError("The body's game path must be a character model PAC.")
    companions = []
    for suffix in (".pac_xml",):
        sidecar = path.with_suffix(suffix)
        if sidecar.is_file() and not sidecar.is_symlink() and inferred:
            mapped = inferred.replace("character/model/", "character/modelproperty/", 1)
            companions.append((mapped[: -len(".pac")] + suffix, sidecar))
    return RefitBodyCandidate("local", path.name, inferred, path, stamp, "", None, "local", False, tuple(companions))


def _game_path_from_disk(path: Path) -> str:
    parts = [part.casefold() for part in path.resolve().parts]
    for index in range(len(parts) - 2, -1, -1):
        if parts[index] == "character" and index + 1 < len(parts) and parts[index + 1] == "model":
            return "/".join(parts[index:])
    return ""


def infer_body_rig(data: bytes, skeletons: Mapping[str, object]) -> tuple[str, tuple[str, ...]]:
    """The one rig folder whose skeleton resolves the body's palette, and every tied folder.

    ``skeletons`` maps a rig folder (``character/model/1_pc/2_phw``) to its parsed
    skeleton. A tie is returned for the caller to refuse or settle with the user.
    """
    from cdmw.modding.mesh_parser import resolve_pac_bone_palette

    matches = []
    for folder, skeleton in sorted(skeletons.items()):
        try:
            if resolve_pac_bone_palette(data, skeleton):
                matches.append(folder)
        except (ValueError, IndexError):
            continue
    return (matches[0] if len(matches) == 1 else ""), tuple(matches)


@dataclass(frozen=True)
class BodyCompatibility:
    vertices: int
    parts: int
    skinned: bool
    palette_slots: int
    rig: str


def check_body_compatibility(data: bytes, game_path: str, skeleton: object | None) -> BodyCompatibility:
    """Refuse a file that is not a parsable, skinned body PAC whose palette resolves on ``skeleton``."""
    from cdmw.modding.mesh_parser import parse_pac, resolve_pac_bone_palette

    if data[:4] != b"PAR ":
        raise ValueError("The chosen file is not a PAC mesh.")
    mesh = parse_pac(data, PurePosixPath(game_path or "body.pac").name)
    vertices = sum(len(part.vertices) for part in mesh.submeshes)
    if not vertices:
        raise ValueError("The chosen PAC has no geometry.")
    skinned = any(any(row for row in part.bone_indices) for part in mesh.submeshes)
    if not skinned:
        raise ValueError("The chosen PAC has no skin weights, so it cannot drive a fit.")
    slots = 0
    rig = ""
    if skeleton is not None:
        palette = resolve_pac_bone_palette(data, skeleton)
        if not palette:
            raise ValueError("The body's bone palette does not match the skeleton of its rig folder.")
        slots = len(palette)
        rig = str(PurePosixPath(game_path).parent.parent) if game_path else ""
    return BodyCompatibility(vertices, len(mesh.submeshes), skinned, slots, rig)


@dataclass(frozen=True)
class StagedRefitBody:
    entry: object
    companions: tuple[object, ...]
    sha256: str
    source: RefitBodyCandidate

    @property
    def reference_only(self) -> bool:
        return True


def _read_witnessed(path: Path, stamp, limit=MAX_BODY_BYTES) -> bytes:
    if path.is_symlink():
        raise ValueError(f"Linked files are not supported: {path.name}")
    before = _stamp(path)
    if before != tuple(stamp):
        raise ValueError(f"{path.name} changed after it was listed. Refresh the body list.")
    if before[0] > limit:
        raise ValueError(f"{path.name} is larger than 256 MiB.")
    data = path.read_bytes()
    if _stamp(path) != before or len(data) != before[0]:
        raise ValueError(f"{path.name} changed while it was being read. Try again.")
    return data


def stage_refit_body(candidate: RefitBodyCandidate, staging_root: Path | str, *, stop_event=None) -> StagedRefitBody:
    """Copy the body (and its loose companions) into ``staging_root`` and return entries for them."""
    from cdmw.models import ArchiveEntry

    if not candidate.game_path:
        raise ValueError("Choose which character rig this body belongs to before loading it.")
    raise_if_cancelled(stop_event, "Body loading cancelled.")
    data = _read_witnessed(candidate.file, candidate.stamp)
    digest = hashlib.sha256(data).hexdigest()
    root = Path(staging_root) / digest[:16]
    root.mkdir(parents=True, exist_ok=True)
    note = REFERENCE_NOTE_PREFIX + candidate.kind

    def staged_entry(game_path: str, payload: bytes, name: str):
        target = root / name
        if not target.is_file() or target.read_bytes() != payload:
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_bytes(payload)
            os.replace(temporary, target)
        return ArchiveEntry(game_path, target, target, 0, len(payload), len(payload), 0, 0,
                            prepared_path=target, prepared_sha256=hashlib.sha256(payload).hexdigest(),
                            prepared_note=note, prepared_size=len(payload), reference_only=True)

    entry = staged_entry(candidate.game_path, data, PurePosixPath(candidate.game_path).name)
    companions = []
    body_stem = candidate.game_path.rsplit(".", 1)[0]
    body_prop_stem = body_stem.replace("character/model/", "character/modelproperty/", 1)
    for game_path, file in candidate.companions:
        raise_if_cancelled(stop_event, "Body loading cancelled.")
        # Only this body's own sidecar and the mod's textures and rigs travel with it.
        if game_path.endswith(".pac_xml") and game_path.rsplit(".", 1)[0] not in {body_stem, body_prop_stem}:
            continue
        try:
            payload = _read_witnessed(file, _stamp(file), limit=64 * 1024 * 1024)
        except (OSError, ValueError):
            continue
        name = f"{len(companions):04d}_{PurePosixPath(game_path).name}"
        companions.append(staged_entry(game_path, payload, name))
    if _stamp(candidate.file) != tuple(candidate.stamp):
        raise ValueError(f"{candidate.file.name} changed while it was being loaded. Try again.")
    return StagedRefitBody(entry, tuple(companions), digest, candidate)


def is_reference_body_entry(entry: object) -> bool:
    return bool(getattr(entry, "reference_only", False)) or str(
        getattr(entry, "prepared_note", "") or "").startswith(REFERENCE_NOTE_PREFIX)


__all__ = [
    "BodyCompatibility", "DmmBodyScan", "MAX_BODY_BYTES", "REFERENCE_NOTE_PREFIX", "RefitBodyCandidate", "StagedRefitBody",
    "check_body_compatibility", "infer_body_rig", "is_body_pac_path", "is_reference_body_entry",
    "local_body_candidate", "scan_dmm_body_mods", "stage_refit_body",
]
