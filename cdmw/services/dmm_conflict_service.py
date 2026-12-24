"""The DMM Conflict Inspector: Layer 1 path scan, Pre-Send Dry-Run, Layer 2 semantics.

Read-only over DMM, the game and every mod (plan `#6` D4/D6):

- `scan_conflicts` (Layer 1) maps every game path the loadout's mods write, with the
  winner DMM's manifest serves (or the one DMM's order predicts), the shadowed losers,
  files DMM merges itself, identical copies and sibling mistakes. With `dry_run` it adds
  an open `.cdmwproj`'s planned files as the last mod, before anything is sent.
- `analyze_semantics` (Layer 2) looks deeper at the colliding paths only (or every path,
  `deep=True`): whether two copies of a structured file merge record by record against
  the shipped file, split mesh/material/texture sets, global singletons, DLC-layer
  shadowing, sound banks and voice languages, and `.cdpatch` recipe merges. Results are
  cached by the effective conflict, game and each copy's file metadata (`SemanticCache`).
- `handoffs` names the one-click next step for a finding (Layer 3). Every handoff writes
  a separate CDMW-owned mod; no source mod is edited.
- `conflict_report` builds the sanitized Markdown/JSON report.
"""

from __future__ import annotations

import getpass
import hashlib
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.conflicts import dmm_conflict_rules as rules
from cdmw.services.dmm_inventory_service import DmmInventory

ReadGame = Callable[[str], Optional[bytes]]
_MAX_HASH_BYTES = 512 * 1024 * 1024


def _sha_file(path: Path, stop_event=None) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            raise_if_cancelled(stop_event, "The conflict scan was cancelled.")
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class DryRun:
    """A project's planned unified mod, as a would-be last mod of the loadout."""

    title: str
    files: Mapping[str, bytes]
    project_dir: Optional[Path] = None
    blocked: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConflictScan:
    inventory: DmmInventory
    conflicts: tuple[rules.PathConflict, ...]
    siblings: tuple[rules.SiblingWarning, ...]
    #: Every path each mod writes (for the semantic pass).
    mod_paths: Mapping[str, tuple[str, ...]]
    #: game path -> mod key that serves it.
    winners: Mapping[str, str]
    dry_run: Optional[DryRun] = None
    include_disabled: bool = False
    #: (mod key, game path) -> source, for reading copies again in Layer 2.
    sources: Mapping[tuple[str, str], object] = field(default_factory=dict)
    scanned_at: float = 0.0

    @property
    def banners(self) -> tuple[str, ...]:
        return self.inventory.banners

    @property
    def shadowed(self) -> tuple[rules.PathConflict, ...]:
        return tuple(item for item in self.conflicts if item.kind == rules.KIND_SHADOWED)

    def guidance(self) -> tuple[str, ...]:
        """Copyable DMM steps; CDMW never changes DMM's settings itself."""

        steps: list[str] = []
        for warning in self.siblings:
            steps.extend(warning.guidance())
        if self.shadowed:
            steps.append("To let another mod win a file, change the load order in DMM (later mods win), then mount "
                         "again.")
        if self.inventory.mount_problem:
            steps.append("Mount the mods again in DMM so its runtime manifest matches the game.")
        return tuple(dict.fromkeys(steps))


def _digest_of(source, claim, stop_event) -> str:
    """The SHA-256 of one copy: dry-run bytes, a packed file, or a loose file."""

    if isinstance(source, (bytes, bytearray)):
        return hashlib.sha256(source).hexdigest()
    if getattr(source, "payload", None) is not None:
        raise_if_cancelled(stop_event, "The conflict scan was cancelled.")
        return hashlib.sha256(source.read_bytes()).hexdigest()
    return _sha_file(Path(getattr(source, "source", claim.source)), stop_event)


def copy_bytes(scan: "ConflictScan", claim, path: str) -> Optional[bytes]:
    """One copy's bytes, wherever it is held; None when it cannot be read."""

    source = scan.sources.get((claim.mod, path))
    try:
        if isinstance(source, (bytes, bytearray)):
            return bytes(source)
        if source is not None and hasattr(source, "read_bytes"):
            return bytes(source.read_bytes())
        return Path(claim.source).read_bytes()
    except (OSError, ValueError):
        return None


def _project_claim_source(dry: DryRun, path: str) -> str:
    return f"(dry-run) {dry.title}/{path}"


def _variants_of(mod) -> tuple[str, ...]:
    """The entries an enabled mod stands for: ticking a package's own folder in DMM turns
    on every mod inside it, the ones its author says to pick one of included."""

    if "/" in mod.key or mod.folder is None:
        return (mod.key,)
    try:
        inside = sorted(child.name for child in Path(mod.folder).iterdir()
                        if child.is_dir() and not child.is_symlink()
                        and any((child / name).is_file() for name in ("manifest.json", "modinfo.json", "mod.json")))
    except OSError:
        inside = []
    return tuple(f"{mod.key}/{name}" for name in inside) if len(inside) > 1 else (mod.key,)


def scan_conflicts(inventory: DmmInventory, *, dry_run: Optional[DryRun] = None, include_disabled: bool = False,
                   stop_event: Optional[threading.Event] = None) -> ConflictScan:
    """Layer 1: winners, shadowed losers, DMM-merged files, identical copies, siblings."""

    from cdmw.services.dmm_runtime_mount import DMM_MERGED_LABEL

    mount = inventory.mount
    claims: dict[str, list[rules.Claim]] = {}
    sources: dict[tuple[str, str], object] = {}
    mod_paths: dict[str, tuple[str, ...]] = {}
    last = max((mod.order for mod in inventory.mods), default=0)
    for index, mod in enumerate(inventory.mods):
        raise_if_cancelled(stop_event, "The conflict scan was cancelled.")
        if mod.enabled is False and not include_disabled:
            continue
        order = mod.order if mod.order >= 0 else index
        mod_paths[mod.key] = tuple(sorted(mod.files))
        for path, item in mod.files.items():
            shown = str(item.source) if item.payload is None else f"{item.source}::{path}"
            claims.setdefault(path, []).append(rules.Claim(mod.key, mod.name, shown, order,
                                                           mod.enabled is not False, rules.ORIGIN_MOD, "", item.size))
            sources[(mod.key, path)] = item
    if dry_run is not None:
        key = f"project:{dry_run.title}"
        mod_paths[key] = tuple(sorted(dry_run.files))
        for path, data in dry_run.files.items():
            claims.setdefault(path, []).append(rules.Claim(key, dry_run.title, _project_claim_source(dry_run, path),
                                                           last + 1_000_000, True, rules.ORIGIN_PROJECT,
                                                           hashlib.sha256(data).hexdigest(), len(data)))
            sources[(key, path)] = bytes(data)
    manifest_sources: dict[str, str] = {}
    merged: set[str] = set()
    if mount is not None:
        for path, served in mount.files.items():
            if served.mod == DMM_MERGED_LABEL:
                merged.add(path)
            else:
                manifest_sources[path] = str(served.source)
    # DMM merges `.patch` and `.merge` files instead of letting one win; before a mount
    # there is no manifest to say so, only that every enabled copy is such a file.
    for path, items in claims.items():
        enabled_copies = [item for item in items if item.enabled]
        if len(enabled_copies) >= 2 and path not in manifest_sources and all(
                item.source.casefold().endswith((".patch", ".merge")) for item in enabled_copies):
            merged.add(path)
    # Hash only the paths with competing copies whose sizes allow them to be identical.
    for path, items in claims.items():
        if len(items) < 2:
            continue
        sizes = {item.size for item in items}
        if len(sizes) != 1 or next(iter(sizes)) > _MAX_HASH_BYTES:
            continue
        hashed = []
        for item in items:
            raise_if_cancelled(stop_event, "The conflict scan was cancelled.")
            if item.digest:
                hashed.append(item)
                continue
            try:
                digest = _digest_of(sources.get((item.mod, path)), item, stop_event)
            except (OSError, ValueError):
                digest = ""
            hashed.append(rules.Claim(item.mod, item.name, item.source, item.order, item.enabled, item.origin, digest,
                                      item.size))
        claims[path] = hashed
    conflicts = rules.layer1(claims, manifest_sources=manifest_sources, merged_paths=merged & set(claims))
    winners: dict[str, str] = {}
    conflict_at = {item.path: item for item in conflicts}
    for path, items in claims.items():
        conflict = conflict_at.get(path) if len(items) > 1 else None
        if conflict is not None and conflict.winner is not None:
            winners[path] = conflict.winner.mod
        elif len(items) == 1 and items[0].enabled:
            winners[path] = items[0].mod
    colliding = []
    for conflict in conflicts:
        if conflict.kind == rules.KIND_SHADOWED and conflict.winner is not None:
            colliding.extend((conflict.winner.mod, loser.mod) for loser in conflict.losers if loser.enabled)
    enabled = [entry for mod in inventory.mods if mod.enabled is not False for entry in _variants_of(mod)]
    siblings = rules.sibling_mistakes(enabled, colliding=colliding)
    return ConflictScan(inventory, conflicts, siblings, mod_paths, winners, dry_run, include_disabled, sources,
                        time.time())


def project_dry_run(project_dir: Path | str, context, *, preset: Optional[str] = None,
                    stop_event: Optional[threading.Event] = None) -> DryRun:
    """Plan an open `.cdmwproj`'s unified mod (nothing is written) for the dry-run."""

    from cdmw.services.cdmwproj_build import plan_build
    from cdmw.services.cdmwproj_service import open_project

    project = open_project(project_dir)
    plan = plan_build(project_dir, project, context, preset=preset, stop_event=stop_event)
    return DryRun(project.build_title, dict(plan.composition.files), Path(project_dir),
                  plan.problems() if plan.blocked else ())


# --------------------------------------------------------------------------- layer 2


class SemanticCache:
    """Layer-2 results by path, accounting for the loadout as well as file changes."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[tuple, tuple[rules.SemanticFinding, ...]]] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def stamp(conflict: rules.PathConflict) -> tuple:
        claims = ([conflict.winner] if conflict.winner is not None else []) + list(conflict.losers)
        parts = []
        for claim in claims:
            try:
                info = Path(claim.source).stat()
                parts.append((claim.mod, claim.source, info.st_size, info.st_mtime_ns))
            except OSError:
                parts.append((claim.mod, claim.source, claim.size, claim.digest))
        # PathConflict also records enabled flags, winner, ordering, digests and DMM merges.
        return conflict, tuple(parts)

    def get(self, conflict: rules.PathConflict, *, context: tuple = ()):
        stamp = context, self.stamp(conflict)
        with self._lock:
            entry = self._entries.get(conflict.path)
            if entry is not None and entry[0] == stamp:
                self.hits += 1
                return entry[1]
            self.misses += 1
        return None

    def put(self, conflict: rules.PathConflict, findings, *, context: tuple = ()) -> None:
        with self._lock:
            self._entries[conflict.path] = ((context, self.stamp(conflict)), tuple(findings))


def _merge_check(conflict: rules.PathConflict, scan: ConflictScan, read_game: Optional[ReadGame]
                 ) -> Optional[rules.SemanticFinding]:
    """Whether the enabled copies of a structured file merge record by record."""

    from cdmw.domain.archives.overlay_merge import OverlayConflict, merge_overlay_files
    from cdmw.domain.projects.project_composition import file_group, is_mergeable

    path = conflict.path
    if not is_mergeable(path) or conflict.kind != rules.KIND_SHADOWED or len(file_group(path)) != 1:
        return None
    if read_game is None:
        return rules.SemanticFinding(path, "mergeable", rules.SEVERITY_INFO,
                                     "CDMW merges this file record by record; set the game folder to check whether "
                                     "these copies merge cleanly.", conflict.mods, rules.HANDOFF_MOD_MERGE)
    shipped = read_game(path)
    if shipped is None:
        return rules.SemanticFinding(path, "mergeable", rules.SEVERITY_WARNING,
                                     "The game does not ship this file, so the copies cannot be merged.",
                                     conflict.mods)
    copies = []
    for claim in ([conflict.winner] if conflict.winner is not None else []) + [item for item in conflict.losers
                                                                               if item.enabled]:
        data = copy_bytes(scan, claim, path)
        if data is not None:
            copies.append((claim, bytes(data)))
    current = {path: bytes(shipped)}
    try:
        for _claim, data in reversed(copies):
            current = merge_overlay_files({path: bytes(shipped)}, {path: data}, current)
    except (OverlayConflict, ValueError) as exc:
        return rules.SemanticFinding(path, "record_clash", rules.SEVERITY_WARNING,
                                     f"The copies change the same record: {exc}", conflict.mods,
                                     rules.HANDOFF_MOD_MERGE)
    return rules.SemanticFinding(path, "mergeable", rules.SEVERITY_INFO,
                                 "The copies change different records and merge cleanly; Combine can write one "
                                 "compatibility mod with all of them.", conflict.mods, rules.HANDOFF_MOD_MERGE)


def _css_finding(conflict: rules.PathConflict) -> Optional[rules.SemanticFinding]:
    if conflict.category != "css" or conflict.kind != rules.KIND_SHADOWED:
        return None
    return rules.SemanticFinding(conflict.path, "css_rules", rules.SEVERITY_WARNING,
                                 "Stylesheets are replaced whole; only one mod's rules apply. Keep one mod "
                                 "enabled or combine their CSS edits manually.", conflict.mods,
                                 rules.HANDOFF_CSS_MERGE)


@dataclass(frozen=True)
class SemanticReport:
    findings: tuple[rules.SemanticFinding, ...]
    analyzed: int
    cached: int

    def for_path(self, path: str) -> tuple[rules.SemanticFinding, ...]:
        return tuple(item for item in self.findings if item.path == path)


def analyze_semantics(scan: ConflictScan, *, read_game: Optional[ReadGame] = None,
                      dlc_paths: Sequence[str] = (), cache: Optional[SemanticCache] = None, deep: bool = False,
                      paths: Optional[Sequence[str]] = None, stop_event: Optional[threading.Event] = None
                      ) -> SemanticReport:
    """Layer 2 over the colliding paths (`paths` narrows it; `deep` adds every path)."""

    cache = cache or SemanticCache()
    context = (scan.inventory.game_root, getattr(scan.inventory.mount, "build", None), read_game is not None)
    wanted = set(paths) if paths is not None else None
    findings: list[rules.SemanticFinding] = []
    analyzed = cached = 0
    for conflict in scan.conflicts:
        raise_if_cancelled(stop_event, "The conflict analysis was cancelled.")
        if wanted is not None and conflict.path not in wanted:
            continue
        hit = cache.get(conflict, context=context)
        if hit is not None:
            findings.extend(hit)
            cached += 1
            continue
        found = [item for item in (_merge_check(conflict, scan, read_game), _css_finding(conflict)) if item]
        cache.put(conflict, found, context=context)
        findings.extend(found)
        analyzed += 1
    findings.extend(rules.singleton_contention(scan.conflicts))
    findings.extend(rules.companion_splits(scan.winners))
    mod_paths = {key: paths_ for key, paths_ in scan.mod_paths.items()}
    if dlc_paths:
        colliding = {item.path for item in scan.conflicts}
        shipped = mod_paths if deep else {key: tuple(path for path in values
                                                      if path in colliding or rules.path_category(path) in ("table", "descriptor",
                                                                                       "strings", "part_table"))
                                          for key, values in mod_paths.items()}
        findings.extend(rules.dlc_shadowing(_names(scan, shipped), dlc_paths))
    findings.extend(rules.audio_findings(scan.conflicts, _names(scan, mod_paths), scan.inventory.selected_language))
    recipe_mods = {mod.key for mod in scan.inventory.mods if mod.manifest.get("cdpatch_recipes")}
    findings.extend(rules.cdpatch_handoffs(scan.conflicts, recipe_mods))
    ship_mods = {mod.key for mod in scan.inventory.mods if isinstance(mod.manifest.get("ship_recipe"), Mapping)}
    findings.extend(rules.ship_recipe_handoffs(scan.conflicts, ship_mods))
    unique = tuple(dict.fromkeys(findings))
    return SemanticReport(unique, analyzed, cached)


def _names(scan: ConflictScan, mod_paths: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
    names = {mod.key: mod.name for mod in scan.inventory.mods}
    return {names.get(key, key): tuple(paths) for key, paths in mod_paths.items()}


def check_merge_output(folder: Path, inputs: Sequence[str]) -> None:
    """Keep the sanitized compatibility mod path separate from every selected mod."""
    target = folder.resolve()
    for path in inputs:
        source = Path(path).resolve()
        if target.is_relative_to(source) or source.is_relative_to(target):
            raise ValueError(f"{folder.name} overlaps a source mod. Choose a separate folder for the merged mod.")


def recipe_merge(scan: ConflictScan, mod_keys: Sequence[str], layers_by_table, *, stop_event=None):
    """The `#5` multi-mod `.cdpatch` merge for the Conflict Inspector's handoff
    (`cdpatch_integration.merge_installed`), mods in DMM load order (lowest first)."""

    from cdmw.services.cdpatch_integration import merge_installed, read_installed_mod

    chosen = sorted((mod for mod in scan.inventory.mods if mod.key in set(mod_keys) and mod.folder is not None),
                    key=lambda mod: mod.order)
    return merge_installed([read_installed_mod(mod.folder) for mod in chosen], layers_by_table,
                           stop_event=stop_event)


def ship_recipe_merge(scan: ConflictScan, mod_keys: Sequence[str]):
    """The `#8a` merge of CDMW ship-part mods' recipes (`merge_recipes`), in DMM load order.

    Returns a `RecipeMerge`: the joined recipe and every value two mods set differently.
    Reads each mod's manifest only; nothing is written.
    """

    from cdmw.domain.ship_parts.recipe import merge_recipes
    from cdmw.services.ship_parts_service import read_ship_mod

    chosen = sorted((mod for mod in scan.inventory.mods if mod.key in set(mod_keys) and mod.folder is not None),
                    key=lambda mod: mod.order)
    recipes = [(mod.name, read_ship_mod(mod.folder)[0]) for mod in chosen]
    return merge_recipes(recipes, title=" + ".join(name for name, _recipe in recipes))


# --------------------------------------------------------------------------- layer 3


@dataclass(frozen=True, slots=True)
class Handoff:
    kind: str
    label: str
    #: Mod folders (for Combine), a game path (Mesh Editor), or a project folder.
    targets: tuple[str, ...]


def handoffs(finding: rules.SemanticFinding, scan: ConflictScan) -> tuple[Handoff, ...]:
    folders = tuple(str(mod.folder) for mod in scan.inventory.mods
                    if mod.folder is not None and (mod.key in finding.mods or mod.name in finding.mods))
    if finding.handoff == rules.HANDOFF_MOD_MERGE and len(folders) >= 2:
        return (Handoff(finding.handoff, "Combine into a compatibility mod", folders),)
    if finding.handoff == rules.HANDOFF_CSS_MERGE:
        return ()
    if finding.handoff == rules.HANDOFF_MESH_EDITOR:
        return (Handoff(finding.handoff, "Open in the Mesh Editor", (finding.path,)),)
    if finding.handoff == rules.HANDOFF_CDPATCH_MERGE:
        return (Handoff(finding.handoff, "Merge the table recipes", folders),)
    if finding.handoff == rules.HANDOFF_SHIP_MERGE:
        return (Handoff(finding.handoff, "Merge the ship-part recipes", folders),)
    if scan.dry_run is not None and scan.dry_run.project_dir is not None and finding.path:
        return (Handoff(rules.HANDOFF_PROJECT_PRIORITY, "Set a priority in the project",
                        (str(scan.dry_run.project_dir), finding.path)),)
    return ()


# --------------------------------------------------------------------------- the report


def report_roots(scan: ConflictScan) -> list[tuple[str, str]]:
    inventory = scan.inventory
    roots = []
    for placeholder, path in (("<GAME_ROOT>", inventory.game_root), ("<DMM_MODS>", inventory.mods_folder),
                              ("<DMM_ROOT>", inventory.dmm_install)):
        if path is not None:
            roots.append((placeholder, str(path)))
    if scan.dry_run is not None and scan.dry_run.project_dir is not None:
        roots.append(("<PROJECT_ROOT>", str(scan.dry_run.project_dir)))
    home = str(Path.home())
    roots.append(("<HOME>", home))
    return roots


def _claim_text(claim: rules.Claim) -> str:
    return f"{claim.name}" + ("" if claim.enabled else " (disabled)")


def conflict_report(scan: ConflictScan, semantics: Optional[SemanticReport] = None, *,
                    users: Sequence[str] = ()) -> dict:
    """The Conflict Report as a sanitized JSON-ready document (`report_markdown` renders it)."""

    from cdmw.core.mod_compatibility import build_label

    inventory = scan.inventory
    sections = []
    rows = []
    for conflict in scan.conflicts:
        if conflict.kind == rules.KIND_DMM_MERGED:
            rows.append(f"{conflict.path}: merged by DMM from {', '.join(_claim_text(c) for c in conflict.losers)}")
        elif conflict.kind == rules.KIND_IDENTICAL:
            rows.append(f"{conflict.path}: identical copies in {', '.join(conflict.mods)}")
        else:
            rows.append(f"{conflict.path}: {_claim_text(conflict.winner)} wins ({conflict.basis}) over "
                        f"{', '.join(_claim_text(c) for c in conflict.losers)}")
    sections.append({"title": "File conflicts", "rows": rows})
    sections.append({"title": "Sibling mistakes", "rows": [f"{item.package}: {', '.join(item.members)}. {item.reason}"
                                                           for item in scan.siblings]})
    if semantics is not None:
        sections.append({"title": "Details", "rows": [f"[{item.severity}] {item.path or '-'}: {item.message}"
                                                      for item in semantics.findings]})
    sections.append({"title": "What to do in DMM", "rows": list(scan.guidance())})
    if scan.dry_run is not None:
        sections.append({"title": "Pre-Send Dry-Run", "rows": [f"Project: {scan.dry_run.title}",
                                                               *scan.dry_run.blocked]})
    identity = getattr(inventory.mount, "build", "") if inventory.mount is not None else ""
    document = {
        "title": "CDMW Conflict Report",
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "game_build": identity or build_label(None),
        "mounted": inventory.mounted_at or "unknown",
        "banners": list(inventory.banners),
        "mods": [{"name": mod.name, "key": mod.key, "enabled": mod.enabled, "order": mod.order,
                  "files": len(mod.files), "written_by_cdmw": mod.written_by_cdmw} for mod in inventory.mods],
        "conflicts": [{"path": item.path, "kind": item.kind, "basis": item.basis,
                       "winner": item.winner.name if item.winner else None,
                       "losers": [loser.name for loser in item.losers]} for item in scan.conflicts],
        "sections": sections,
    }
    users = tuple(users) or (getpass.getuser(),)
    return rules.sanitize(document, report_roots(scan), users)


__all__ = [
    "ConflictScan", "DryRun", "Handoff", "SemanticCache", "SemanticReport", "analyze_semantics", "conflict_report",
    "check_merge_output", "handoffs", "project_dry_run", "recipe_merge", "report_roots", "scan_conflicts",
    "ship_recipe_merge",
]
