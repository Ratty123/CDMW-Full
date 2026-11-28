"""Compare mods with current game data and publish reviewed updates separately."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from cdmw.core.mod_compatibility import (
    BASELINE_FILE, COMPATIBILITY_FILE, ModCompatibility, build_label, compatibility_from_payloads, digest,
    game_identity, hash_file, payload_path, read_compatibility,
)
from cdmw.core.mod_export_history import mod_metadata_path
from cdmw.domain.archives.overlay_merge import merge_overlay_files
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.mod_merge_service import _group, _inventory, _validate_group
from cdmw.services.new_item_mod_base import mod_folder_payloads
from cdmw.services.new_item_provenance import SourceTracker


@dataclass(frozen=True)
class ModUpdatePlan:
    source: Path
    game_root: Path
    label: str
    recorded_game: dict
    current_game: dict
    status: str
    files: tuple[tuple[str, bytes, int], ...]
    comparisons: tuple[tuple[str, str], ...]
    conflicts: tuple[str, ...]
    compatibility: ModCompatibility
    new_item: dict
    inventory: tuple
    revision: object
    loose_hashes: tuple[tuple[Path, str], ...]
    source_kind: str = "folder"
    package_info: dict = field(default_factory=dict)
    operations_files: tuple[tuple[str, bytes], ...] = ()

    @property
    def can_update(self):
        return bool(self.files) and not self.conflicts and self.status != "unknown"

    def validate(self, stop_event=None):
        self.revision.validate(stop_event)
        inventory_root = self.source / ".cdmw" if self.source_kind == "overlays" else self.source
        if _inventory(inventory_root, stop_event) != self.inventory:
            raise ValueError("The source mod changed. Check compatibility again.")
        for path, expected in self.loose_hashes:
            raise_if_cancelled(stop_event, "Mod update cancelled.")
            if hash_file(path, stop_event) != expected:
                raise ValueError(f"Source changed: {path}. Check compatibility again.")
        if game_identity(self.game_root, stop_event) != self.current_game:
            raise ValueError("The game build changed. Check compatibility again.")


def _reader_context(game_root, entries, read_entry, stop_event, progress=None):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.domain.archives.filters import archive_entry_dlc_layer
    from cdmw.services.archive_overlay_install import is_cdmw_overlay_directory

    tracker = SourceTracker(read_entry or (lambda entry: read_archive_entry_data(entry)[0]))
    candidates, owned, tables, hashes = {}, {}, {}, []
    total = len(entries) if hasattr(entries, "__len__") else 0
    count = 0
    for count, entry in enumerate(entries, start=1):
        if (count - 1) % 4096 == 0:
            raise_if_cancelled(stop_event, "Mod comparison cancelled.")
            if progress:
                progress(count - 1, total, "Preparing the game file lookup...")
        # Millions of entries share a few dozen tables. Resolve and inspect each
        # physical table once, while retaining archive order and source checks.
        key = entry.pamt_path
        if key not in tables:
            pamt = Path(key)
            directory = pamt.resolve().parent
            if not directory.is_relative_to(game_root):
                raise ValueError("An archive entry is outside the selected game folder.")
            if directory not in owned:
                owned[directory] = is_cdmw_overlay_directory(directory)
            tracker.pin_file(pamt)
            tables[key] = owned[directory]
        if not tables[key]:
            path = payload_path(entry.path)
            prev = candidates.get(path)
            if prev is None or archive_entry_dlc_layer(entry) > archive_entry_dlc_layer(prev):
                candidates[path] = entry
    raise_if_cancelled(stop_event, "Mod comparison cancelled.")
    if progress:
        progress(count, total, "Preparing the game file lookup...")
    for relative in ("meta/0.papgt", "meta/0.paver", "meta/0.pathc"):
        tracker.pin_file(game_root / relative)

    def loose(path):
        raise_if_cancelled(stop_event, "Mod comparison cancelled.")
        tracker.pin_file(path)
        data = path.read_bytes()
        tracker.pin_file(path)
        hashes.append((path, digest(data)))
        return data

    cache = {}
    def current(path):
        if path not in cache:
            raise_if_cancelled(stop_event, "Mod comparison cancelled.")
            if path == "meta/0.pathc":
                file = game_root / path
                cache[path] = loose(file) if file.is_file() else None
            else:
                entry = candidates.get(path)
                cache[path] = tracker.read(entry) if entry is not None else None
        return cache[path]
    return tracker, hashes, loose, current


def _compare(after, flags, evidence, current, stop_event, progress=None):
    before = dict(evidence.originals) if evidence else {}
    conflicts, comparisons, output, new_baseline = [], [], {}, {}
    recorded = {row["path"]: row for row in evidence.files} if evidence else {}
    for path, data in after.items():
        if path in recorded and digest(data) != recorded[path]["sha256"]:
            conflicts.append(f"{path}: the mod payload changed since its baseline was recorded. Re-export it with CDMW.")
    if set(recorded) - set(after):
        conflicts.append("Recorded files are missing from the mod. Restore or re-export the complete package.")
    groups = sorted({_group(path) for path in after})
    references = [record for record in evidence.dependencies if payload_path(record["path"]) not in after] if evidence else []
    total = len(groups) + len(references)
    for index, paths in enumerate(groups):
        raise_if_cancelled(stop_event, "Mod comparison cancelled.")
        if progress:
            progress(index, total, f"Comparing files: {paths[0]}")
        if any(path not in before for path in paths):
            comparisons.extend((path, "unknown") for path in paths)
            conflicts.append(f"{paths[0]}: original data is unavailable. Re-export using the original game build before updating.")
            continue
        if any(path not in after for path in paths):
            conflicts.append(f"{paths[0]}: both files of this table are required.")
            continue
        live = {path: current(path) for path in paths}
        new_baseline.update(live)
        changed = any(before[path] != live[path] for path in paths)
        try:
            combined = merge_overlay_files({p: before[p] for p in paths}, {p: after[p] for p in paths}, live)
            _validate_group(paths, combined)
            output.update({path: data for path, data in combined.items() if data is not None})
            comparisons.extend((path, "changed" if changed else "unchanged") for path in paths)
        except (ValueError, RuntimeError, KeyError, TypeError, IndexError) as exc:
            comparisons.extend((path, "conflict") for path in paths)
            conflicts.append(f"{paths[0]}: {exc}")
    dependencies = []
    for index, record in enumerate(references, start=len(groups)):
        raise_if_cancelled(stop_event, "Mod comparison cancelled.")
        path = payload_path(record["path"])
        if progress:
            progress(index, total, f"Comparing files: {path}")
        live = current(path)
        if live is None or digest(live) != record["sha256"]:
            comparisons.append((path, "dependency_changed"))
            conflicts.append(f"{path}: a referenced source changed. Review the mod's references before rebuilding.")
        else:
            dependencies.append({"path": path, "sha256": digest(live)})
    if progress:
        progress(total, total, "File comparison complete.")
    if not after:
        conflicts.append("No supported mod payloads were found.")
    status = "unknown" if any(path not in before for path in after) or not after else (
        "conflict" if conflicts else "changed" if any(value == "changed" for _, value in comparisons) else "unchanged")
    return output, new_baseline, tuple(comparisons), tuple(conflicts), tuple(dependencies), status


def prepare_mod_update(folder, game_root, *, entries, read_entry=None, stop_event=None, on_log=None, progress=None):
    source, game_root = Path(folder).expanduser().resolve(), Path(game_root).expanduser().resolve()
    if source.is_relative_to(game_root) or game_root.is_relative_to(source):
        raise ValueError("Choose a mod folder separate from the game installation.")
    inventory = _inventory(source, stop_event)
    tracker, hashes, loose, current = _reader_context(game_root, entries, read_entry, stop_event, progress)
    if progress:
        progress(0, 0, "Reading the mod's recorded original data...")
    if on_log:
        on_log(f"Comparing {source.name} with the current game data...")
    evidence = read_compatibility(source, stop_event=stop_event)
    for name in (COMPATIBILITY_FILE, BASELINE_FILE):
        path = mod_metadata_path(source, name, stop_event=stop_event)
        if path.is_file():
            tracker.pin_file(path)
            hashes.append((path, hash_file(path, stop_event)))
    after, flags = {}, {}
    for raw_path, item in mod_folder_payloads(source, stop_event=stop_event).items():
        path = payload_path(raw_path)
        if path == "meta/0.papgt":
            continue
        if path.startswith("meta/") and path != "meta/0.pathc":
            raise ValueError(f"Unsupported game metadata in mod: {path}")
        if item.entry is not None:
            for physical in (item.entry.pamt_path, item.entry.paz_file):
                if not Path(physical).resolve().is_relative_to(source):
                    raise ValueError("A mod archive payload is outside its package.")
            after[path] = tracker.read(item.entry)
            flags[path] = int(item.entry.flags)
        else:
            after[path], flags[path] = loose(item.path), 0
    new_item = {}
    package_info = {}
    for name in ("modinfo.json", "manifest.json"):
        metadata = source / name
        if metadata.is_file():
            if metadata.stat().st_size > 8 * 1024 * 1024:
                raise ValueError("The mod metadata is too large.")
            record = json.loads(loose(metadata))
            if not isinstance(record, dict):
                raise ValueError("Invalid mod metadata.")
            package_info.update(record)
    manifest = mod_metadata_path(source, "new-item.json", stop_event=stop_event)
    if manifest.is_file():
        if manifest.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("The New Item metadata is too large.")
        new_item = json.loads(loose(manifest))
        if not isinstance(new_item, dict):
            raise ValueError("Invalid New Item metadata.")
    if evidence is None:
        # Older source hashes can identify unchanged data, but cannot recover a
        # missing original after a patch. Only accept originals proven by a hash.
        before = {}
        records = new_item.get("sources", [])
        if not isinstance(records, list):
            raise ValueError("Invalid legacy source hashes.")
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("Invalid legacy source record.")
            path = payload_path(record.get("path", ""))
            if path in after:
                live = current(path)
                if live is not None and digest(live) == record.get("sha256"):
                    before[path] = live
        target = package_info.get("target_game")
        if not isinstance(target, dict):
            target = {"game": "Crimson Desert", "build": str(package_info.get("game_build", "") or "")}
        evidence = compatibility_from_payloads(after, before, target_game=target)
    output, baseline, comparisons, conflicts, dependencies, status = _compare(after, flags, evidence, current, stop_event, progress)
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE
    operations_files: list[tuple[str, bytes]] = []
    seen_ops: set[str] = set()
    op_candidates = [source / OPERATIONS_FILE, *sorted(source.glob("*.operations.json"))]
    for op_path in op_candidates:
        if op_path.is_file() and op_path.name.casefold() not in seen_ops:
            seen_ops.add(op_path.name.casefold())
            operations_files.append((op_path.name, loose(op_path)))
    if progress:
        progress(0, 0, "Verifying the game build and compared data...")
    identity = game_identity(game_root, stop_event)
    updated = compatibility_from_payloads(output, baseline, target_game=identity, dependencies=dependencies)
    label = str(package_info.get("title") or package_info.get("name") or source.name)
    plan = ModUpdatePlan(source, game_root, label, evidence.target_game, identity, status,
        tuple((path, data, flags[path]) for path, data in sorted(output.items())), comparisons, conflicts,
        updated, new_item, inventory, tracker.capture(), tuple(hashes), package_info=package_info,
        operations_files=tuple(operations_files))
    plan.validate(stop_event)
    return plan


def export_updated_mod(plan: ModUpdatePlan, destination, *, title="", stop_event=None, on_log=None):
    from dataclasses import replace
    from cdmw.core.mod_compatibility import write_compatibility
    from cdmw.core.mod_export_history import file_mod_history
    from cdmw.domain.archives.mutation import ArchiveAddRequest
    from cdmw.services.archive_overlay_package_service import export_archive_overlay_package
    from cdmw.services.new_item_service import NewItemExportResult, _publish_package_atomically

    if not plan.can_update:
        raise ValueError("Resolve the compatibility conflicts before writing an updated mod.")
    root = Path(destination).expanduser().resolve()
    def validate():
        for source in (plan.source, plan.game_root):
            if root.is_relative_to(source) or source.is_relative_to(root):
                raise ValueError("Choose an output folder separate from the game and the original mod.")
        if root.exists() and (not root.is_dir() or any(root.iterdir())):
            raise ValueError("Choose a new or empty output folder. The original mod is preserved.")
        plan.validate(stop_event)
    validate()
    title = str(title).strip() or plan.label + " - updated"
    dmm_compatibility = replace(
        plan.compatibility,
        files=tuple(row for row in plan.compatibility.files if row["path"] != "meta/0.pathc"),
        originals={path: data for path, data in plan.compatibility.originals.items() if path != "meta/0.pathc"},
    )
    info = dict(plan.new_item)
    info["sources"] = [{"path": row["path"], "sha256": row["baseline_sha256"]}
                       for row in dmm_compatibility.files if row["baseline_sha256"]]
    def write(staging):
        additions = [ArchiveAddRequest(plan.game_root / "0.pamt", path, data, flags)
                     for path, data, flags in plan.files if path != "meta/0.pathc"]
        metadata = [(path, data) for path, data, _ in plan.files if path == "meta/0.pathc"]
        result = export_archive_overlay_package((), additions, package_root=staging,
            game_root=plan.game_root, metadata_files=metadata, compatibility=dmm_compatibility,
            stop_event=stop_event, on_log=on_log, for_dmm=True, record_compatibility=False)
        manifest = {"format": "v1", "schema_version": 1, "kind": "archive_override_mod",
            "name": title, "title": title, "game": "Crimson Desert",
            "version": str(plan.package_info.get("version") or "1.0.0"),
            "author": str(plan.package_info.get("author") or ""),
            "description": str(plan.package_info.get("description") or ""),
            "generator": "Crimson Desert Mod Workbench - Update Mod", "files_dir": ".",
            "manager_targets": ["dmm"], "manager_target_labels": ["Definitive Mod Manager"],
            "structure": "archive_group", "archive_group": result.group, "file_count": result.file_count,
            "overrides": list(result.paths), "target_game": plan.current_game,
            "updated_from": {"name": plan.label, "target_game": plan.recorded_game}}
        for name in ("manifest.json", "modinfo.json"):
            (staging / name).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (staging / "README.txt").write_text(title + "\n\nBuilt against: " + build_label(plan.current_game) +
            "\nEnable this updated DMM package in place of the original mod.\n"
            "Data comparison passed; this is not an in-game compatibility test.\n", encoding="utf-8")
        for op_name, op_data in plan.operations_files:
            (staging / op_name).write_bytes(op_data)
        return NewItemExportResult(staging, "DMM", result.paths, (),
            ("manifest.json", "modinfo.json", "README.txt",
             *(op_name for op_name, _op_data in plan.operations_files), *result.metadata_files))
    published = _publish_package_atomically(root, write, stop_event=stop_event, before_publish=validate)
    # File mod history only after atomic publication so before_publish validation
    # is never invalidated when payload hashes match an unchanged source package.
    write_compatibility(published.package_root, dmm_compatibility, stop_event=stop_event)
    file_mod_history(
        published.package_root,
        {"new-item.json": (json.dumps(info, ensure_ascii=False, indent=2) + "\n").encode("utf-8")},
        stop_event=stop_event,
    )
    return published


__all__ = ["ModUpdatePlan", "prepare_mod_update", "export_updated_mod"]
