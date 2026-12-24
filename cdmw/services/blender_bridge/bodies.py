"""Reference bodies and test-pose clips for the Blender Bridge, from the game archives and DMM.

Built from CDMW's existing pieces: the nude-body chooser behind effect
character references (`_body_mesh_paths`), the player rig folders
(`character/model/1_pc/<rig>/*.pab`), `parse_pab`, `parse_pac`,
`resolve_pac_bone_palette`, the DMM character library scanner, and the
resident archive index a worker opens. Everything here runs off the UI thread.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Callable, Iterable

#: Panel label -> the folder of the character's body.
CHARACTER_RIGS = {"Kliff 1_phm": "1_phm", "Damiane 2_phw": "2_phw", "Oongka 5_pom": "5_pom"}
#: What add-on 3.2.0 called a body that has another name now, for scenes saved with it.
OLD_LABELS = {"Oongka 14_ptm": "Oongka 5_pom"}
#: Body folders without a skeleton of their own -> the folder whose skeleton they use.
SKELETON_FOLDERS = {"5_pom": "1_phm"}
#: Characters who do not wear the plain body of their folder.
_OWN_BODIES = {"2_phw": "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001_damian.pac"}
DMM_PREFIX = "DMM: "
_NUDE = re.compile(r"^character/model/1_pc/([^/]+)/nude/[^/]+\.pac$")


class ArchiveBodies:
    """Bodies, rigs and clips through one opened resident archive index (opened once, lazily)."""

    def __init__(self, source=None, *, read_entry: Callable[[Any], bytes] | None = None,
                 dmm_library: Callable[[], Any] | None = None, index=None) -> None:
        self.source = source
        self._index = index
        self._lock = threading.Lock()
        self._read_entry = read_entry
        self._dmm_library = dmm_library
        self._dmm = None
        self._skeleton_cache: dict[tuple[int, str], Any] = {}
        self._pose_cache: dict[tuple[int, str, int], Any] = {}

    # -- archive access ---------------------------------------------------------
    def set_source(self, source, *, read_entry: Callable[[Any], bytes] | None = None) -> None:
        """Replace the resident archive source and drop any cached index."""

        with self._lock:
            self.source = source
            self._read_entry = read_entry
            self._index = None
            self._skeleton_cache.clear()
            self._pose_cache.clear()

    def index(self):
        with self._lock:
            if self._index is not None:
                return self._index
            source = self.source
        if source is None:
            return None
        opened = source.open()
        with self._lock:
            if self._index is None and self.source == source:
                self._index = opened
            return self._index

    def status_summary(self) -> tuple[bool, int]:
        """Return ``(archives_loaded, entry_count)`` without opening the mmap index."""

        with self._lock:
            index = self._index
            source = self.source
        if index is not None:
            try:
                count = len(index)
            except TypeError:
                count = len(getattr(index, "by_path", ()) or ())
            return True, int(count)
        if source is not None:
            return True, int(getattr(source, "entry_count", 0) or 0)
        return False, 0

    def read(self, entry) -> bytes:
        if self._read_entry is not None:
            return self._read_entry(entry)
        from cdmw.services.archive_read_service import read_archive_entry_data

        return read_archive_entry_data(entry)[0]

    def entry(self, path: str):
        index = self.index()
        if index is None:
            return None
        active = getattr(index, "active_entry", None)
        if callable(active):
            return active(path)
        rows = index.by_path.get(path)
        return rows[0] if rows else None

    def paths_under(self, prefix: str, extension: str) -> list[str]:
        index = self.index()
        if index is None:
            return []
        matching = getattr(index, "matching", None)
        if callable(matching):
            return sorted({str(entry.path).replace("\\", "/").lower() for entry in matching((extension,), contains=prefix)
                           if str(entry.path).replace("\\", "/").lower().startswith(prefix)})
        return sorted(p for p in index.by_path if p.startswith(prefix) and p.endswith(extension))

    # -- rigs and bodies ------------------------------------------------------------
    def parse_cached_skeleton(self, entry):
        """Parse and cache a `.pab` skeleton entry per active archive index."""

        from cdmw.modding.skeleton_parser import parse_pab

        if entry is None:
            return None
        raw_path = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/")
        norm = raw_path.lower()
        index = self.index()
        cache_key = (id(index) if index is not None else 0, norm)
        with self._lock:
            cached = self._skeleton_cache.get(cache_key)
        if cached is not None:
            return cached
        skel_bytes = self.read(entry)
        skeleton = parse_pab(skel_bytes, raw_path)
        if not getattr(skeleton, "bones", ()):
            return None
        skeleton.path = raw_path
        with self._lock:
            if self._index is index or index is None:
                self._skeleton_cache[cache_key] = skeleton
        return skeleton

    def player_rigs(self) -> list[str]:
        """The folder of every player skeleton the archives have, the playable characters' first."""

        folders = {path.split("/")[3] for path in self.paths_under("character/model/1_pc/", ".pab")
                   if path.count("/") == 4}
        playable = [folder for folder in dict.fromkeys(SKELETON_FOLDERS.get(rig, rig) for rig in CHARACTER_RIGS.values())
                    if folder in folders]
        return [*playable, *sorted(folders.difference(playable))]

    def rig_skeleton(self, rig: str, *, override: bytes | None = None):
        from cdmw.modding.skeleton_parser import parse_pab

        if override is not None:
            data, path = override, f"character/model/1_pc/{rig}/override.pab"
            skeleton = parse_pab(data, path)
            if skeleton.parser_mode != "fixed" or skeleton.parse_warning or not skeleton.bones:
                return None, f"The {rig} rig could not be read."
            skeleton.path = path
            return skeleton, ""

        rig = SKELETON_FOLDERS.get(rig, rig)
        index = self.index()
        cache_key = (id(index), f"rig:{rig}") if index is not None else None
        if cache_key is not None:
            with self._lock:
                cached = self._skeleton_cache.get(cache_key)
            if cached is not None:
                return cached, ""

        rigs = [p for p in self.paths_under(f"character/model/1_pc/{rig}/", ".pab") if p.count("/") == 4]
        if not rigs:
            return None, f"The game archive has no {rig} rig."
        path = rigs[0]
        data = self.read(self.entry(path))
        skeleton = parse_pab(data, path)
        if skeleton.parser_mode != "fixed" or skeleton.parse_warning or not skeleton.bones:
            return None, f"The {rig} rig could not be read."
        skeleton.path = path
        if cache_key is not None:
            with self._lock:
                if self._index is index:
                    self._skeleton_cache[cache_key] = skeleton
        return skeleton, ""

    def character_body(self, rig: str):
        from cdmw.services.effect_character_reference import _body_mesh_paths

        paths = self.paths_under(f"character/model/1_pc/{rig}/", ".pac")
        bodies = [p for p in _body_mesh_paths(paths, {}, rig_model=rig) if _NUDE.match(p)]
        own = _OWN_BODIES.get(rig)
        if own in paths:
            bodies.insert(0, own)
        if not bodies:
            return f"The game archive has no {rig} body."
        skeleton, problem = self.rig_skeleton(rig)
        if skeleton is None:
            return problem
        return _rigged_mesh(self.read(self.entry(bodies[0])), bodies[0], skeleton)

    # -- DMM bodies ---------------------------------------------------------------------
    def dmm_bodies(self) -> dict[str, tuple[Any, str, Path]]:
        """Panel label -> (mod, game path, file) for each nude body an installed DMM mod supplies."""

        if self._dmm is None:
            self._dmm = {}
            library = None
            try:
                library = self._dmm_library() if self._dmm_library is not None else None
            except (OSError, ValueError):
                library = None
            for mod in getattr(library, "mods", ()) or ():
                for game_path, file in mod.files:
                    match = _NUDE.match(str(game_path).lower())
                    if match:
                        label = f"{DMM_PREFIX}{mod.title} ({match.group(1)})"
                        self._dmm.setdefault(label, (mod, str(game_path).lower(), Path(file)))
        return self._dmm

    def dmm_body(self, label: str):
        row = self.dmm_bodies().get(label)
        if row is None:
            return "That DMM body is no longer installed."
        mod, game_path, file = row
        rig = _NUDE.match(game_path).group(1)
        own_rig = next((Path(f) for p, f in mod.files if str(p).lower().startswith(f"character/model/1_pc/{rig}/")
                        and str(p).lower().endswith(".pab")), None)
        skeleton, problem = self.rig_skeleton(rig, override=own_rig.read_bytes() if own_rig is not None else None)
        if skeleton is None:
            return problem
        return _rigged_mesh(file.read_bytes(), game_path, skeleton)

    # -- the hub's resolver -----------------------------------------------------------
    def targets(self) -> list[str]:
        return sorted(self.dmm_bodies())

    def resolve(self, target: str):
        target = OLD_LABELS.get(target, target)
        if target in CHARACTER_RIGS:
            if self.index() is None:
                return "Load the game archives in CDMW first."
            return self.character_body(CHARACTER_RIGS[target])
        if target.startswith(DMM_PREFIX):
            if self.index() is None:
                return "Load the game archives in CDMW first; the DMM body uses the game rig."
            return self.dmm_body(target)
        return f"CDMW does not offer {target!r}."

    # -- test poses -----------------------------------------------------------------------
    def pose_source(self) -> Callable[[Any], Any]:
        """skeleton -> PoseSet: shipped clips where found, deterministic procedural poses for the rest."""

        from .poses import complete_with_procedural, poses_from_archive, sample_test_poses

        def source(skeleton):
            rig = _rig_of(skeleton)
            index = self.index() if rig else None
            # One rig can rest in the bind pose or in a character's displayed pose.
            rest = hash(tuple(tuple(bone.position) for bone in skeleton.bones)) if rig else 0
            cache_key = (id(index), rig, rest) if (rig and index is not None) else None
            if cache_key is not None:
                with self._lock:
                    cached = self._pose_cache.get(cache_key)
                if cached is not None:
                    return cached
            if rig and index is not None:
                prefix = f"character/motion/1_pc/{rig}/"
                sampled = poses_from_archive(skeleton, lambda: self.paths_under(prefix, ".paa"),
                                             lambda path: self.read(self.entry(path)), prefix=prefix)
            else:
                reason = "No game archives are loaded." if rig else "The rig's game folder is unknown."
                sampled = sample_test_poses(skeleton, {}, missing_reasons={
                    name: reason for name in ("Idle", "Arms Raised", "Crouch", "Walk Stride", "Weapon Swing")})
            completed = complete_with_procedural(skeleton, sampled)
            if cache_key is not None:
                with self._lock:
                    if self._index is index:
                        self._pose_cache[cache_key] = completed
            return completed

        return source


def _rig_of(skeleton) -> str:
    match = re.match(r"^character/model/1_pc/([^/]+)/", str(getattr(skeleton, "path", "") or "").replace("\\", "/").lower())
    return match.group(1) if match else ""


def _rigged_mesh(data: bytes, path: str, skeleton):
    from cdmw.modding.mesh_parser import parse_pac, resolve_pac_bone_palette

    mesh = parse_pac(data, path)
    mesh.interchange_skeleton = skeleton
    palette = resolve_pac_bone_palette(data, skeleton)
    if not palette and any(part.bone_indices for part in mesh.submeshes):
        return f"{Path(path).name}: its bone palette does not match the rig, so it cannot be sent with it."
    if palette:
        mesh.interchange_bone_palette = palette
    return mesh, skeleton


def procedural_pose_source() -> Callable[[Any], Any]:
    """Without any archive: every built-in pose is procedural (and says so)."""

    return ArchiveBodies().pose_source()


__all__ = ["ArchiveBodies", "CHARACTER_RIGS", "DMM_PREFIX", "procedural_pose_source"]
