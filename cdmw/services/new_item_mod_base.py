"""Build the next item on top of a mod folder the studio already wrote.

A loose mod carries whole tables: its `iteminfo.pabgb` is the shipped one with the item's
row appended, and so on for the strings, the groups, the shop and the fourteen language
tables. Two such mods therefore cannot both be enabled -- whichever the manager mounts
last owns the table, and the other item's row is simply not there. That is not a fault in
any manager; it is what replacing a whole file means.

The way out is to stop making a second mod. An item planned against the tables *in the
folder* appends its row to the rows already there, so one folder holds both, and the
manager mounts one table with two items in it. Nothing about the archives changes: the
plan still patches the same archive entries, and only the bytes it starts from are the
mod's rather than the game's, which is exactly what the overlay install does when it
reads the archives back after an install.

Only the payloads are taken from the folder. The entries stay the game's own, because an
entry names where a file lives in the archives, and an install has to write there.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, Mapping, Optional, Sequence

from cdmw.core.filesystem import filesystem_path

__all__ = [
    "MOD_BASE_TABLE_PATHS",
    "ModFolderPayload",
    "mod_folder_payloads",
    "item_mod_payloads",
    "read_entry_over_mod_folder",
    "describe_mod_folder",
]

#: The tables a new item rewrites; a folder holding any of them is one to build on.
MOD_BASE_TABLE_PATHS: tuple = (
    "gamedata/binary__/client/bin/iteminfo.pabgb",
    "gamedata/binary__/client/bin/iteminfo.pabgh",
    "gamedata/binary__/client/bin/stringinfo.pabgb",
    "gamedata/binary__/client/bin/stringinfo.pabgh",
    "gamedata/binary__/client/bin/itemgroupinfo.pabgb",
    "gamedata/binary__/client/bin/itemgroupinfo.pabgh",
    "gamedata/binary__/client/bin/storeinfo.pabgb",
    "gamedata/binary__/client/bin/storeinfo.pabgh",
) + tuple(
    f"gamedata/binarystaticinfo__/bin/{stem}.{extension}"
    for stem in ("iteminfo", "stringinfo", "itemgroupinfo", "storeinfo")
    for extension in ("staticinfobody", "staticinfoheader")
)


def _normalize(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").lower()


def _roots(folder: Path) -> Iterable[Path]:
    """Where a manager's layout puts the game-relative tree: at the top, or under
    `files/` for the wrapper layouts."""

    yield folder
    wrapper = folder / "files"
    if wrapper.is_dir():
        yield wrapper


@dataclass(frozen=True, slots=True)
class ModFolderPayload:
    """One game-relative payload, either loose or inside an exported archive group."""

    path: Optional[Path] = None
    entry: object = None
    #: Bytes CDMW built for the base, such as a table with the mod's DMM operations applied.
    data: Optional[bytes] = None

    def read_bytes(self) -> bytes:
        if self.data is not None:
            return self.data
        if self.path is not None:
            return filesystem_path(self.path).read_bytes()
        if self.entry is None:
            raise FileNotFoundError("Source folder does not exist.")
        from cdmw.core.archive_extraction import read_archive_entry_data

        return bytes(read_archive_entry_data(self.entry)[0])

def _payload(value: object) -> ModFolderPayload:
    return value if isinstance(value, ModFolderPayload) else ModFolderPayload(path=Path(value))


def mod_folder_payloads(
    folder: Path,
    *,
    stop_event: Optional[threading.Event] = None,
    parse_index: Optional[Callable] = None,
) -> Dict[str, ModFolderPayload]:
    """`{game path: the file in the folder}` for everything the folder carries.

    Both layouts the studio writes are read: game-relative at the top of the folder, and
    the same tree under `files/`.
    """

    found: Dict[str, ModFolderPayload] = {}
    from cdmw.domain.cancellation import raise_if_cancelled

    raise_if_cancelled(stop_event, "New item plan cancelled.")
    root = Path(folder)
    if not root.is_dir():
        return found
    from cdmw.core.mod_compatibility import semantic_export_path

    if semantic_export_path(root) is not None:
        raise ValueError("This semantic export retains required package intent. "
                         "Import it through CDMW or select it in Merge; "
                         "it cannot be used as an ordinary mod folder or a New Item base.")
    # Data intents are not loose game payloads. Ignoring them would bypass
    # dependency/conflict checks and could export a seemingly empty mod.
    import json
    for manifest in root.glob('*.field.json'):
        raise_if_cancelled(stop_event, "New item plan cancelled.")
        if manifest.is_symlink() or manifest.stat().st_size > 8 * 1024 * 1024:
            raise ValueError('Invalid or oversized field JSON manifest.')
        document = json.loads(manifest.read_text(encoding='utf-8-sig'))
        if isinstance(document, dict) and any(isinstance(target, dict) and 'intents' in target
                for target in document.get('targets', ())):
            raise ValueError('DMM field JSON cannot be read as ordinary mod files. '
                             'For a CDMW export, import cdmw-source/cdmw-semantic.cdmw instead.')
    for base in _roots(root):
        # Windows does not see a plain path of 260 characters or more, and `is_file` then
        # answers False: without the extended path such a file would be left out silently.
        walked = filesystem_path(base)
        for path in walked.rglob("*"):
            raise_if_cancelled(stop_event, "New item plan cancelled.")
            if not path.is_file():
                continue
            relative = path.relative_to(walked)
            parts = relative.parts
            if not parts or parts[0].lower() in {"files", "meta"} and base == root and parts[0].lower() == "files":
                continue
            if len(parts) < 2:
                continue  # manifest.json, modinfo.json, README.txt and the like
            if len(parts) == 2 and parts[0].isdigit() and parts[1].casefold() in {"0.pamt", "0.paz"}:
                continue  # an archive group's contents are indexed below, not as loose paths
            found.setdefault(PurePosixPath(*parts).as_posix().lower(), ModFolderPayload(path=base / relative))

    # DMM writes the game-relative files inside ``<group>/0.pamt`` and ``0.paz``.
    # ``discover_pamt_files`` follows meta/0.papgt, so setdefault preserves the same
    # first-mounted-wins rule the game uses when more than one group is present.
    from cdmw.core.archive_format import discover_pamt_files, parse_archive_pamt

    for pamt in discover_pamt_files(root):
        for entry in (parse_index or parse_archive_pamt)(pamt):
            raise_if_cancelled(stop_event, "New item plan cancelled.")
            found.setdefault(_normalize(getattr(entry, "path", "")), ModFolderPayload(entry=entry))
    return found


def item_mod_payloads(folder: Path, *, stop_event=None, parse_index=None, allow_staging=False):
    """Only extend one mod. Other consumers of mod_folder_payloads accept arbitrary trees."""
    from cdmw.core.mod_export_history import HISTORY_FILES
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE
    from cdmw.services.dmm_mount_overlaps import infer_game_path

    root = Path(folder)
    problem = f"Choose a single existing mod folder. CDMW could not verify the contents of {root}."
    if not root.is_dir():
        raise ValueError(problem)
    if allow_staging and all(child.name == OPERATIONS_FILE and child.is_file() for child in root.iterdir()):
        # Send to DMM seeds a fresh destination with the earlier shop operations.
        return {}
    payloads = mod_folder_payloads(root, stop_event=stop_event, parse_index=parse_index)
    if not (any(item.entry is not None for item in payloads.values())
            or any(path in payloads for path in MOD_BASE_TABLE_PATHS)):
        raise ValueError(problem)
    # Root files also go into a ZIP. Fail before publishing anything if the
    # selection contains unrelated work or another mod, including in files/.
    metadata = {name.casefold() for name in (*HISTORY_FILES, OPERATIONS_FILE, ".no_encrypt", "README.txt",
                                            "info.json", "manifest.json", "mod.field.json", "mod.json", "modinfo.json")}
    for base in _roots(root):
        for path in base.iterdir():
            raise_if_cancelled(stop_event, "New item plan cancelled.")
            if path.is_file() and (base != root or path.name.casefold() not in metadata):
                raise ValueError(f"{problem} Unrecognized file {path.relative_to(root)}.")
    extra_roots = frozenset({"object", "renderpass", "actionchart"})
    archive_members = []
    for path, item in payloads.items():
        if item.path is None:
            continue
        raise_if_cancelled(stop_event, "New item plan cancelled.")
        parts = PurePosixPath(path).parts
        if (len(parts) == 2 and parts[0].isdigit() and item.path.stem.isdigit()
                and item.path.suffix.casefold() == ".paz" and (item.path.parent / "0.pamt").is_file()):
            # Multi-volume archives can also carry 1.paz, 2.paz, etc. The
            # index already contributed their contents as game paths.
            archive_members.append(path)
            continue
        # DMM can infer a game path from inside a wrapper. Here the files/
        # wrapper has already been stripped, so the path must match exactly.
        if infer_game_path(parts) != path and infer_game_path(parts, known_roots=extra_roots) != path:
            raise ValueError(f"{problem} Unrecognized mod file {item.path.relative_to(root)}.")
    for path in archive_members:
        del payloads[path]
    return payloads


def read_entry_over_mod_folder(
    read_entry: Callable[[object], bytes],
    payloads: Mapping[str, object],
) -> Callable[[object], bytes]:
    """`read_entry`, but a path the folder carries reads from the folder.

    The entry itself is untouched: it still names the archive the install writes into.
    """

    files = {_normalize(key): _payload(value) for key, value in dict(payloads or {}).items()}

    def read(entry) -> bytes:
        loose = files.get(_normalize(getattr(entry, "path", "")))
        if loose is not None:
            # A selected mod base is authoritative. Falling through to the game after a
            # read failure silently plans a replacement that drops the mod's prior rows.
            return loose.read_bytes()
        return read_entry(entry)

    return read


def describe_mod_folder(folder: Path, *, item_keys: Optional[Sequence[int]] = None) -> str:
    """One line about what is already in the folder, or "" when there is nothing to say."""

    payloads = mod_folder_payloads(folder)
    if not payloads:
        return ""
    tables = [path for path in payloads if path in {value.lower() for value in MOD_BASE_TABLE_PATHS}]
    if not tables:
        return f"{Path(folder).name} holds {len(payloads)} file(s), but none of the tables a new item is built from."
    counted = f", {len(item_keys)} item(s) in its table" if item_keys else ""
    return f"{Path(folder).name} already holds a mod: {len(payloads)} file(s), {len(tables)} table file(s){counted}."


def build_mod_base_snapshot(service, snapshot, folder: Path, *, read_entry, on_log=None, stop_event=None):
    """Validate the generation, then load every carried dependency into the new base."""
    import json
    from dataclasses import replace
    from cdmw.core.item_sources import LEGACY_TABLE_ROOT, STATIC_TABLE_ROOT
    from cdmw.core.structured_binary_editor import parse_pabgh_table
    from cdmw.core.iteminfo_row import parse_iteminfo_row
    from cdmw.domain.cancellation import raise_if_cancelled

    from cdmw.services.new_item_provenance import ArchiveCatalogue, SourceTracker
    if snapshot.provenance is not None:
        snapshot.provenance.capture().validate(stop_event)
        tracker = snapshot.provenance.fork(read_entry)
    else:
        tracker = SourceTracker(read_entry)
        tracker.bind_catalogue(snapshot.entries.values(), stop_event=stop_event)
    payloads = item_mod_payloads(folder, stop_event=stop_event,
        parse_index=lambda path: tracker.parse_index(path, stop_event=stop_event))
    current = bool(snapshot.sources and snapshot.sources.static_layout)
    rejected_root = LEGACY_TABLE_ROOT if current else STATIC_TABLE_ROOT
    rejected = sorted(path for path in payloads if path.startswith(rejected_root + "/"))
    if rejected:
        suffixes = (".pabgb", ".pabgh") if current else (".staticinfobody", ".staticinfoheader")
        paths = [f"{rejected_root}/iteminfo{suffix}" for suffix in suffixes]
        affected = []
        if all(path in payloads for path in paths):
            body, head = (payloads[path].read_bytes() for path in paths)
            table = parse_pabgh_table(head, payload=body)
            affected = [f"{row.row_id}: {parse_iteminfo_row(body[start:end], string_key=row.string_key, key_layout=table.key_layout).string_key}"
                        for row, start, end in table.row_spans(len(body)) if row.row_id not in snapshot.rows]
        raise ValueError(
            f"Incompatible mod base {folder}: {'legacy' if current else 'current'} item tables cannot extend the active "
            f"{'current' if current else 'legacy'} generation. Rebuild the affected items; the folder is preserved. "
            f"Items: {', '.join(affected) or 'see the base ItemInfo table'}. Paths: {', '.join(rejected)}")
    body_suffix, head_suffix = ((".staticinfobody", ".staticinfoheader") if current else (".pabgb", ".pabgh"))
    for path in payloads:
        for suffix, other in ((body_suffix, head_suffix), (head_suffix, body_suffix)):
            if path.endswith(suffix) and path[:-len(suffix)] + other not in payloads:
                raise ValueError(f"Incomplete table pair in mod base: {path}")
    if current:
        for path,payload in payloads.items():
            if not path.endswith(body_suffix) or not snapshot.has_entry(path):
                continue
            header_path = path[:-len(body_suffix)] + head_suffix
            source = parse_pabgh_table(snapshot.payload(header_path),payload=snapshot.payload(path))
            carried = parse_pabgh_table(payloads[header_path].read_bytes(),payload=payload.read_bytes())
            if (source.key_layout,source.key_width) != (carried.key_layout,carried.key_width):
                raise ValueError(f'Incompatible mod base {folder}: {path} uses a different static-table format. '
                                 'Rebuild the affected items for this game version; the folder is preserved.')
    from cdmw.core.mod_compatibility import build_label, build_status, game_identity, read_compatibility
    compatibility = read_compatibility(folder, stop_event=stop_event)
    if compatibility is not None:
        raw_root = Path(snapshot.iteminfo.payload_entry.pamt_path).parent.parent
        game_root = raw_root.parent.parent if raw_root.parent.name.casefold() == "dlc" else raw_root
        current_game = game_identity(game_root, stop_event)
        changed = []
        for path, original in compatibility.originals.items():
            raise_if_cancelled(stop_event, "Mod base compatibility check cancelled.")
            if path not in payloads or path.startswith("meta/"):
                continue
            current_data = read_entry(snapshot.entry(path)) if snapshot.has_entry(path) else None
            if current_data != original and current_data != payloads[path].read_bytes():
                changed.append(path)
        if changed:
            raise ValueError("This mod's source data changed. Use Check mods for game updates and review or rebuild it before adding items. "
                             + "Changed files: " + ", ".join(changed[:8]))
        if on_log and build_status(compatibility.target_game, current_game) != "same":
            on_log(f"Mod built for {build_label(compatibility.target_game)}; current game {build_label(current_game)}. "
                   "Use Check mods for game updates to review its recorded dependencies.")
    elif on_log:
        on_log("This older mod has no portable game baseline. Its game compatibility is unknown.")
    # A DMM export keeps the parts, shop lines and groups of its items only as
    # operations. Apply them, so the base holds the same tables as the CDUMM layout.
    from cdmw.services.dmm_mod_base import operation_payloads
    folded = operation_payloads(folder, snapshot, payloads, stop_event=stop_event)
    if folded:
        payloads = {**payloads, **{path: ModFolderPayload(data=data) for path, data in folded.items()}}
        if on_log:
            on_log(f"Read the mod's DMM part, shop and item group operations back into {len(folded)} table file(s).")
    entries = dict(snapshot.entries)
    added = set()
    for path, payload in payloads.items():
        raise_if_cancelled(stop_event, "New item plan cancelled.")
        if path.startswith("meta/"):
            continue
        if path not in entries:
            entries[path] = replace(payload.entry or snapshot.iteminfo.payload_entry, path=path)
            added.add(path)
    reader = read_entry_over_mod_folder(read_entry, payloads)
    catalogue = ArchiveCatalogue(tuple(entries.values()), tracker.capture().indexes)
    base = service.build_snapshot(catalogue, read_entry=reader, on_log=on_log, stop_event=stop_event, known=snapshot)
    for path in (folder, *folder.rglob("*")):
        raise_if_cancelled(stop_event, "New item plan cancelled.")
        base.provenance.pin_file(path)
    base.base_payloads = {path: base.payload(path) for path in payloads if not path.startswith("meta/")}
    base.base_added_paths = frozenset(added)
    from cdmw.core.mod_export_history import HISTORY_FILES, mod_metadata_path

    for name in HISTORY_FILES:
        metadata = mod_metadata_path(folder, name, stop_event=stop_event)
        if metadata.is_file():
            base.provenance.pin_file(metadata)
    manifest = mod_metadata_path(folder, "new-item.json", stop_event=stop_event)
    if manifest.is_file():
        if manifest.stat().st_size > 8 * 1024 * 1024:
            raise ValueError(f"New Item manifest is too large: {manifest}")
        base.base_manifest = json.loads(manifest.read_text(encoding="utf-8"))
    elif _written_by_create_new_item(folder):
        # Extending without the record would silently drop the items already in this mod.
        raise ValueError(
            f"CDMW cannot find its record of the items in {folder.name}. Its files were changed after export, "
            "or it was exported on another computer. Export the new item to a new mod instead."
        )
    return base


def _written_by_create_new_item(folder: Path) -> bool:
    import json

    try:
        manifest = json.loads((Path(folder) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and str(manifest.get("generator", "")).endswith("Create New Item")
