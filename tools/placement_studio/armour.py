"""Armour pieces available for a character, read straight from the archives.

The pinned baseline holds only the two body meshes — every helmet, glove, cloak and vest
lives in the packages. Enumerating them reads the archive tables only, so it costs a few
seconds once and no decompression; a piece's geometry is pulled the moment it is chosen.

Slots are the game's own directory names, kept in wearing order rather than the numeric
order they sort into, so the picker reads head-down like a character sheet.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

#: Directory name -> label, in the order they should appear.
SLOTS: tuple[tuple[str, str], ...] = (
    ("13_hel", "Helmet"),
    ("20_mask", "Mask"),
    ("40_glasses", "Glasses"),
    ("14_sho", "Shoulders"),
    ("15_vest", "Vest"),
    ("16_jacket", "Jacket"),
    ("9_upperbody", "Upper body"),
    ("17_belt", "Belt"),
    ("10_lowerbody", "Lower body"),
    ("11_hand", "Hands"),
    ("12_foot", "Feet"),
    ("19_cloak", "Cloak"),
    ("18_acc", "Accessory"),
    ("38_underwear", "Underwear"),
)
SLOT_KEYS = tuple(key for key, _label in SLOTS)
NONE_LABEL = "(none)"

_ARMOUR = re.compile(r"^character/model/([^/]+)/([^/]+)/armor/([^/]+)/([^/]+)\.pac$")
# The bare figure. `nude` is the whole anatomy — torso, arms, hands with fingers, legs, feet
# with toes — but its head is a blank scalp, so the face comes from `head/head` separately.
# Neither lives under `armor/`, which is why the pattern above never found them and the
# character stood there in a coat with no hands, no feet and no face.
_NUDE = re.compile(r"^character/model/([^/]+)/([^/]+)/nude/([^/]+)\.pac$")
_FACE = re.compile(r"^character/model/([^/]+)/([^/]+)/head/head/([^/]+)\.pac$")

#: Indexed like armour so the same cache carries them, but never offered as a slot to pick:
#: they are the body every other choice is worn *on*.
NUDE_SLOT = "nude"
FACE_SLOT = "head"

#: Action charts, indexed here for the same reason the anatomy is: the pinned baseline holds
#: only Kliff's, so Damian was being shown another character's charts and the socket list that
#: reads them came out empty. Carried as a slot so the existing cache round-trips them.
CHART_SLOT = "chart"
WEAPON_PREFAB_SLOT = "weapon_prefab"

#: Other characters whose charts a character's own animations are played from. Damiane has
#: charts of her own only for her rapier; her other draws and sheathes, and female Kliff's
#: (Character Creator, Heroine of Pywel), are `cd_phw` clips played by Kliff's charts
#: (research reference, Section 7.5). So a Damiane session reads Kliff's charts too, under
#: Kliff's own cache. Kliff's animations need nothing of hers.
CHART_SHARERS = {"2_phw": ("1_phm",)}


def chart_models(model: str) -> Tuple[str, ...]:
    """Whose charts a session for `model` loads: its own first, then the ones it plays from."""

    return (model,) + tuple(owner for owner in CHART_SHARERS.get(model, ()) if owner != model)
_WEAPON_PREFAB = re.compile(r"^character/bin__/prefab/1_pc/(\d+_[^/]+)/weapon/.+\.prefab$")
_CHART = re.compile(r"^actionchart/.+/1_pc/([^/]+)/([^/]+)\.paac$")
# Weapon *socket* files, which are what make a weapon placeable rather than merely drawable.
_WEAPON_SOCKETS = re.compile(
    r"^character/descriptors/socketbonedata/([^/]+)/([^/]+)/weapon/.+\.sockets\.xml$"
)
# Weapon geometry, kept so a chosen weapon can be read without rescanning the packages.
_WEAPON_MESH = re.compile(r"^character/model/([^/]+)/([^/]+)/weapon/([^/]+)/([^/]+)\.pac$")


@dataclass(frozen=True, slots=True)
class ArmourPiece:
    path: str
    slot: str
    model: str
    #: The archive entry, kept so reading a piece does not re-scan the package tables.
    source: object = None

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1][: -len(".pac")]


class ArmourIndex:
    """Every armour `.pac` in the install, grouped by model and slot."""

    __slots__ = ("_by_model", "_by_path")

    def __init__(self, pieces: Sequence[ArmourPiece] = ()) -> None:
        self._by_model: Dict[str, Dict[str, List[ArmourPiece]]] = {}
        self._by_path: Dict[str, ArmourPiece] = {p.path: p for p in pieces}
        for piece in pieces:
            self._by_model.setdefault(piece.model, {}).setdefault(piece.slot, []).append(piece)
        for slots in self._by_model.values():
            for items in slots.values():
                items.sort(key=lambda p: p.name)

    def __len__(self) -> int:
        return sum(len(i) for s in self._by_model.values() for i in s.values())

    def models(self) -> List[str]:
        return sorted(self._by_model)

    def pieces(self, model: str, slot: str) -> List[ArmourPiece]:
        return list(self._by_model.get(model, {}).get(slot, ()))

    def piece(self, path: str) -> Optional[ArmourPiece]:
        return self._by_path.get(path)

    def all_pieces(self) -> List[ArmourPiece]:
        """Every piece, flat — what the on-disk cache round-trips."""

        return list(self._by_path.values())

    def base_body(self, model: str) -> List[str]:
        """The bare figure to start from: the nude body, and the head that gives it a face.

        Returns paths in draw order, or an empty list when this model has no anatomy indexed —
        in which case the caller falls back to whatever the baseline pinned.
        """

        return [
            path
            for path in (self._plainest(model, NUDE_SLOT), self._plainest(model, FACE_SLOT))
            if path
        ]

    def _plainest(self, model: str, slot: str) -> str:
        """The default variant of a slot.

        A model carries several bodies and heads — damage states, story variants, one named
        after a character. They all skin to the same rig, so any of them *works*; the plain
        `..._00_0001` is the one that looks like the character at rest, and the shortest name
        is what distinguishes it from `..._0001_custom` and friends.
        """

        pieces = self.pieces(model, slot)
        if not pieces:
            return ""
        return min(pieces, key=lambda p: (0 if "_00_0001" in p.name else 1, len(p.name), p.name)).path


def index_armour(game_root, *, should_stop=None) -> ArmourIndex:
    index, _sockets, _meshes = index_wearables(game_root, should_stop=should_stop)
    return index


def index_wearables(
    game_root,
    *,
    should_stop=None,
    cache: bool = True,
    resident_source=None,
    use_subprocess: bool = True,
):
    """One pass for armour, weapon socket files and weapon meshes.

    They come from the same package tables, so scanning three times would cost three times
    as long for no benefit. Returns `(armour index, {socket path: entry}, {mesh path: entry})`.

    The result is cached on disk. Reading it back takes milliseconds; when cold or stale,
    live calls can run the scan in an isolated ``--motion-worker`` subprocess so the UI
    interpreter never contends on the GIL.
    """

    from types import SimpleNamespace

    signature = _cache_signature(game_root)
    if cache:
        cached = _read_index_cache(game_root, signature=signature)
        if cached is not None:
            return cached
        can_subprocess = (
            use_subprocess
            and getattr(_scan_wearables, "__module__", "") == __name__
            and getattr(_read_index_cache, "__module__", "") == __name__
            and Path(game_root).is_dir()
        )
        if can_subprocess:
            from cdmw.services.motion_worker_process import (
                build_wearables_index_in_subprocess,
                motion_subprocess_enabled,
            )

            if motion_subprocess_enabled():
                stop_event = None
                if callable(should_stop):
                    stop_event = getattr(should_stop, "__self__", None)
                    if not hasattr(stop_event, "is_set"):
                        stop_event = SimpleNamespace(is_set=should_stop)
                build_wearables_index_in_subprocess(
                    game_root,
                    resident_source=resident_source,
                    stop_event=stop_event,
                )
                cached = _read_index_cache(game_root, signature=signature)
                if cached is not None:
                    return cached
    catalogue = resident_source.open(should_stop, package_root=game_root) if resident_source is not None else None
    result = _scan_wearables(game_root, should_stop=should_stop, resident_catalogue=catalogue)
    if catalogue is not None:
        catalogue.validate_sources()
    if signature != _cache_signature(game_root):
        raise ValueError('Installation changed during wearable indexing')
    if cache and (should_stop is None or not should_stop()):
        _write_index_cache(game_root, result)
    return result


def _scan_wearables(game_root, *, should_stop=None, resident_catalogue=None):
    """The uncached scan: every package table, once."""

    from .corpus import _iter_archive_entries, normalize_game_path

    pieces: List[ArmourPiece] = []
    sockets: Dict[str, object] = {}
    meshes: Dict[str, object] = {}
    if resident_catalogue is not None:
        entries = ((entry.pamt_path.parent.name, entry) for entry in
                   resident_catalogue.matching((".pac", ".xml", ".prefab", ".paac"), stop_event=should_stop))
    elif (Path(game_root) / 'meta/0.papgt').exists():
        from .relationships import active_entries
        entries = active_entries(game_root, cancelled=should_stop or (lambda: False))
    else:
        entries = _iter_archive_entries(Path(game_root))
    seen = set()
    for _package, entry in entries:
        if should_stop is not None and should_stop():
            return ArmourIndex(), {}, {}
        path = normalize_game_path(entry.path)
        if path in seen:
            continue
        seen.add(path)
        prefab = _WEAPON_PREFAB.match(path)
        if prefab:
            number, name = prefab.group(1).split('_', 1)
            pieces.append(ArmourPiece(path, WEAPON_PREFAB_SLOT, f'{int(number)}_{name}', entry))
            continue
        match = _ARMOUR.match(path)
        if match:
            pieces.append(
                ArmourPiece(path=path, slot=match.group(3), model=match.group(2), source=entry)
            )
            continue
        chart = _CHART.match(path)
        if chart is not None:
            pieces.append(ArmourPiece(
                path=path, slot=CHART_SLOT, model=chart.group(1), source=entry,
            ))
            continue
        body = _NUDE.match(path) or _FACE.match(path)
        if body is not None:
            pieces.append(ArmourPiece(
                path=path,
                slot=NUDE_SLOT if body.re is _NUDE else FACE_SLOT,
                model=body.group(2),
                source=entry,
            ))
            continue
        if _WEAPON_SOCKETS.match(path):
            sockets[path] = entry
        elif _WEAPON_MESH.match(path):
            meshes[path] = entry
    return ArmourIndex(pieces), sockets, meshes


# Bump when the shape below changes, so a stale file is ignored rather than misread.
# 2: the bare body and the head joined the index, so a v1 file has no anatomy in it.
# 3: action charts joined it, so a v2 file has none of Damian's.
_CACHE_VERSION = 4


def _cache_file(game_root) -> Path:
    from .corpus import work_root

    return Path(work_root()) / "wearables-index.json"


def _cache_signature(game_root) -> List[list]:
    """What the cache was built from: every package table, by name, size and mtime."""

    from .corpus import package_signature

    return package_signature(Path(game_root))


def _entry_fields() -> Sequence[str]:
    import dataclasses

    from cdmw.core.archive_format import ArchiveEntry

    return [field.name for field in dataclasses.fields(ArchiveEntry)]


def _entry_to_json(entry) -> dict:
    out = {}
    for name in _entry_fields():
        value = getattr(entry, name, None)
        out[name] = str(value) if isinstance(value, Path) else value
    return out


def _entry_from_json(raw: dict):
    from cdmw.core.archive_format import ArchiveEntry

    kwargs = {}
    for name in _entry_fields():
        value = raw.get(name)
        # The two path fields have to go back as `Path`, or reading the entry fails deep
        # inside the extractor rather than here.
        if name in ("pamt_path", "paz_file") and isinstance(value, str):
            value = Path(value)
        kwargs[name] = value
    return ArchiveEntry(**kwargs)


def _read_index_cache(game_root, *, signature=None):
    """The cached index, or `None` when there is no usable one."""

    import json

    path = _cache_file(game_root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if raw.get("version") != _CACHE_VERSION:
        return None
    expected = _cache_signature(game_root) if signature is None else signature
    if raw.get("signature") != expected:
        return None
    try:
        pieces = [
            ArmourPiece(
                path=item["path"],
                slot=item["slot"],
                model=item["model"],
                source=_entry_from_json(item["source"]),
            )
            for item in raw["armour"]
        ]
        sockets = {key: _entry_from_json(value) for key, value in raw["sockets"].items()}
        meshes = {key: _entry_from_json(value) for key, value in raw["meshes"].items()}
    except (KeyError, TypeError):
        return None
    return ArmourIndex(pieces), sockets, meshes


def _write_index_cache(game_root, result) -> None:
    """Store the index. A failure here costs a rescan next launch, nothing more."""

    import json

    index, sockets, meshes = result
    payload = {
        "version": _CACHE_VERSION,
        "signature": _cache_signature(game_root),
        "armour": [
            {
                "path": piece.path,
                "slot": piece.slot,
                "model": piece.model,
                "source": _entry_to_json(piece.source),
            }
            for piece in index.all_pieces()
        ],
        "sockets": {key: _entry_to_json(value) for key, value in sockets.items()},
        "meshes": {key: _entry_to_json(value) for key, value in meshes.items()},
    }
    path = _cache_file(game_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        temporary.replace(path)
    except OSError:
        pass


# ── extracted content cache ──────────────────────────────────────────
#
# The index above says where a file is; this one keeps what was in it. Opening the studio
# reads a character's weapon socket files and its action charts out of the packages — 140
# entries and 33 MB decompressed for Kliff — and that was 2.5 seconds of seeking and
# inflating on every open, and again on every character switch. Stored as one blob it is
# 3.6 MiB that reads back in 0.04s.

_CONTENT_VERSION = 1


def _content_file(model: str, kind: str) -> Path:
    from .corpus import work_root

    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in f"{kind}-{model}")
    return Path(work_root()) / f"content-{safe}.bin"


def cached_content(model: str, kind: str, game_root=None, *, signature=None) -> Optional[Dict[str, bytes]]:
    """Previously extracted payloads for one character, or `None` if there are none to use.

    Takes the root the payloads were read from rather than re-resolving it, which is what
    `_read_index_cache` next door already does. Re-resolving keys the cache on wherever the
    setting points *now*, so changing the archive path mid-session would validate a blob
    extracted from the old install against the new one.
    """

    import json
    import zlib

    from .corpus import package_signature

    try:
        raw = zlib.decompress(_content_file(model, kind).read_bytes())
    except (OSError, zlib.error):
        return None
    try:
        header_length = int.from_bytes(raw[:8], "little")
        header = json.loads(raw[8:8 + header_length])
        # A valid zlib stream is not a valid cache: a JSON list here made `.get` raise
        # AttributeError straight out of this function and abort the content load.
        if not isinstance(header, dict):
            return None
        if header.get("version") != _CONTENT_VERSION:
            return None
        expected = package_signature(game_root) if signature is None else signature
        if header.get("signature") != expected:
            return None
        payloads: Dict[str, bytes] = {}
        at = 8 + header_length
        for path, length in header["files"]:
            payloads[str(path)] = raw[at:at + int(length)]
            at += int(length)
        if at != len(raw):
            return None
    except Exception:  # noqa: BLE001 - any malformed cache is a cache miss, never a crash
        return None
    return payloads


def store_content(
    model: str, kind: str, payloads: Mapping[str, bytes], game_root=None, *, signature=None
) -> None:
    """Keep what was extracted. A failure here costs a re-read next launch, nothing more.

    `signature` is the caller's reading of the packages taken *before* it started
    extracting. Signing afterwards would label a payload read from the old install with the
    new one's key if the game were patched during the read.
    """

    import json
    import zlib

    from .corpus import package_signature

    files = [[path, len(data)] for path, data in payloads.items()]
    header = json.dumps({
        "version": _CONTENT_VERSION,
        "signature": package_signature(game_root) if signature is None else signature,
        "model": model,
        "kind": kind,
        "files": files,
    }).encode("utf-8")
    # Level 6, not the clip index's level 1: this is written once per character per game
    # version and read on every open, so 0.3s of compression buys a permanently smaller file.
    body = zlib.compress(
        len(header).to_bytes(8, "little") + header + b"".join(payloads.values()), 6
    )

    target = _content_file(model, kind)
    # Per-writer staging name; see `clips._staging_path` for why a shared one is wrong.
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(body)
        temporary.replace(target)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass


def read_entry(entry) -> bytes:
    """Read one indexed archive entry."""

    from cdmw.core.archive_extraction import read_archive_entry_data

    data, _decoded, message = read_archive_entry_data(entry)
    if not data:
        raise ValueError(f"archive read returned nothing ({message})")
    return data


def read_armour(piece_or_path, index: Optional[ArmourIndex] = None) -> bytes:
    """Pull one armour mesh out of the archives.

    Takes the indexed piece so the read is a direct seek. Re-scanning the package tables per
    piece cost five seconds to dress a character; the entry was already in hand.
    """

    from cdmw.core.archive_extraction import read_archive_entry_data

    piece = piece_or_path
    if isinstance(piece_or_path, str):
        piece = index.piece(piece_or_path) if index is not None else None
        if piece is None:
            raise ValueError(f"{piece_or_path}: not in the armour index")
    if piece.source is None:
        raise ValueError(f"{piece.path}: no archive entry to read")
    data, _decoded, message = read_archive_entry_data(piece.source)
    if not data:
        raise ValueError(f"{piece.path}: archive read returned nothing ({message})")
    return data
