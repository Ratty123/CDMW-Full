"""Whole-loadout Patch Health and the Review-First Batch Rebase (plan `#6` D5, M3).

`audit_loadout` gives every `.cdmwproj` workspace and every mod of the DMM loadout one of
the five tiers (`cdmw/domain/conflicts/patch_health_rules.py`) against the installed
game (`mod_compatibility.game_identity`):

- **projects**: the build witness in `cdmwproj.json` (target game and the SHA-256 of
  every shipped file the last build read), the owners' own verdicts
  (`cdpatch_integration.audit_recipe` for `patch_recipe`,
  `audio_edit_service.rebase_audio_component` for `audio_edit`) and a dry build;
- **CDMW mods**: `.cdpatch` mods through `cdpatch_integration.audit_mod`; UI & HUD,
  atmosphere, ship-part and project-built mods through the shipped-file hashes their
  manifest records; any other CDMW mod through its `cdmw-compatibility.json` baseline and the
  same 3-way comparison `mod_update_service` uses;
- **third-party mods**: always **Unverified Third-Party**, with labelled heuristics
  (stale DMM mount, DLC-layer shadowing, files that no longer parse, files older than
  the game executable).

`plan_batch_rebase` previews, off the UI thread, exactly what a rebuild would write for
the selected CDMW-owned, Auto-Rebasable subjects; `apply_batch_rebase` publishes each one
atomically. A third-party mod is never planned, never written and never touched.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.conflicts import patch_health_rules as health
from cdmw.domain.conflicts.dmm_conflict_rules import dlc_shadowing, report_markdown, sanitize  # noqa: F401
from cdmw.domain.projects.project_schema import game_path

ReadGame = Callable[[str], Optional[bytes]]
LAST_BUILD_FILE = "last_build.json"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class HealthContext:
    game_root: Optional[Path] = None
    read_game: Optional[ReadGame] = None
    identity: Mapping[str, object] = field(default_factory=dict)
    table_layers: Optional[Callable] = None
    #: The unified build's context, for projects.
    build_context: object = None
    dlc_paths: tuple[str, ...] = ()
    exe_mtime: float = 0.0


def health_context(game_root: Path | str | None, *, stop_event: Optional[threading.Event] = None) -> HealthContext:
    """Readers over the installed game (built on the worker that audits)."""

    from cdmw.core.mod_compatibility import game_identity
    from cdmw.services.cdmwproj_build import _in_dlc, default_build_context

    if not game_root:
        return HealthContext(identity=game_identity(None))
    root = Path(game_root)
    context = default_build_context(root, stop_event=stop_event)
    reader = context.read_game
    try:
        dlc = tuple(path for path, entry in reader.entries().items() if _in_dlc(entry))
    except (OSError, ValueError):
        dlc = ()
    from cdmw.core.archive_scan_cache import resolve_crimson_desert_executable

    exe = resolve_crimson_desert_executable(root)
    return HealthContext(root, reader, game_identity(root, stop_event), context.table_layers, context, dlc,
                         exe.stat().st_mtime if exe is not None and exe.is_file() else 0.0)


# --------------------------------------------------------------------------- projects


def _build_status(recorded: Mapping, ctx: HealthContext) -> str:
    from cdmw.core.mod_compatibility import build_status

    return build_status(recorded, ctx.identity) if recorded and ctx.identity else "unknown"


def _changed_witnesses(witnesses: Mapping[str, str], ctx: HealthContext, stop_event) -> tuple[str, ...]:
    if ctx.read_game is None:
        return ()
    changed = []
    for path, digest in sorted(witnesses.items()):
        raise_if_cancelled(stop_event, "The Patch Health audit was cancelled.")
        current = ctx.read_game(path)
        if current is None or _sha(bytes(current)) != digest:
            changed.append(game_path(path))
    return tuple(changed)


def _project_component_tiers(project_dir: Path, project, ctx: HealthContext, stop_event, *,
                             built_here: bool = False) -> tuple[list[str], list[str], dict]:
    """Each component's tier, the reasons, and the audio documents a rebase would save.

    `built_here`: the last build was made from this very game. A recipe without pinned
    values, or one written for an older game, is rebased by every build, so there is
    nothing left to rebase in it."""

    from cdmw.domain.projects.project_schema import selected_components

    def settled(tier: str) -> str:
        return health.VERIFIED_HEALTHY if built_here and tier == health.AUTO_REBASABLE else tier

    tiers, reasons, rebased = [], [], {}
    for component in selected_components(project):
        raise_if_cancelled(stop_event, "The Patch Health audit was cancelled.")
        try:
            if component.kind == "patch_recipe" and ctx.table_layers is not None:
                from cdmw.services.cdpatch_integration import audit_recipe, load_component

                loaded = load_component(project_dir, component.document)
                verdict = audit_recipe(loaded.recipe, ctx.table_layers(loaded.recipe.tables()), stop_event=stop_event)
                tier = settled(verdict.tier)
                tiers.append(tier)
                if tier != health.VERIFIED_HEALTHY:
                    reasons.append(f"{component.title}: {health.TIER_LABELS[tier]}.")
            elif component.kind == "audio_edit" and ctx.read_game is not None:
                from cdmw.services.audio_edit_service import load_component, rebase_audio_component

                loaded = load_component(project_dir, component.document)
                result = rebase_audio_component(loaded.component, ctx.read_game, project_dir)
                tiers.append(settled(result.tier))
                if result.changed:
                    rebased[component.id] = result.component.document()
                for item in result.items:
                    if item.problems:
                        reasons.append(f"{component.title}: {item.path}: {' '.join(item.problems)}")
        except (OSError, ValueError) as exc:
            tiers.append(health.STALE_REVIEW_NEEDED)
            reasons.append(f"{component.title}: {exc}")
    return tiers, reasons, rebased


def audit_project(project_dir: Path | str, ctx: HealthContext, *, stop_event: Optional[threading.Event] = None
                  ) -> health.HealthVerdict:
    from cdmw.domain.projects.project_schema import STAGE_FILES
    from cdmw.services.cdmwproj_build import plan_build
    from cdmw.services.cdmwproj_service import open_project

    folder = Path(project_dir)
    try:
        project = open_project(folder)
    except (OSError, ValueError) as exc:
        return health.verdict(f"project:{folder.name}", folder.name, health.HealthEvidence(
            health.SUBJECT_PROJECT, True, False, parse_failures=("cdmwproj.json",), reasons=(str(exc),)),
            folder=str(folder))
    witness = project.witness
    has_baseline = bool(witness.files) or bool(witness.built_at)
    changed = _changed_witnesses(witness.files, ctx, stop_event)
    status = _build_status(witness.target_game, ctx) if has_baseline else "unknown"
    built_here = status == "same" and ctx.read_game is not None and not changed
    tiers, reasons, _rebased = _project_component_tiers(folder, project, ctx, stop_event, built_here=built_here)
    rebuildable: list[str] = []
    if ctx.build_context is not None:
        plan = plan_build(folder, project, ctx.build_context, stop_event=stop_event)
        if plan.blocked:
            tiers.append(health.STALE_REVIEW_NEEDED)
            reasons.extend(plan.problems())
        stage_of = {}
        for output in plan.outputs:
            for path in output.files:
                stage_of.setdefault(game_path(path), output.stage)
        rebuildable = [path for path in changed if stage_of.get(path, STAGE_FILES) != STAGE_FILES]
        missing = [path for path in changed if path not in stage_of]
        reasons.extend(f"{path}: the project no longer writes this file." for path in missing if ctx.read_game)
    if not has_baseline:
        reasons.append("The project has not been built yet; build it to record what it was made from.")
    evidence = health.HealthEvidence(
        health.SUBJECT_PROJECT, True, has_baseline, status, changed, tuple(rebuildable), (), (), (), (),
        tuple(tiers), tuple(reasons))
    return health.verdict(f"project:{project.id}", project.name, evidence, folder=str(folder),
                          details={"components": len(project.components), "witnesses": len(witness.files)})


# --------------------------------------------------------------------------- DMM mods


def _payloads(folder: Path, stop_event) -> dict[str, bytes]:
    from cdmw.core.mod_compatibility import payload_path
    from cdmw.services.new_item_mod_base import mod_folder_payloads

    found = {}
    for raw, item in mod_folder_payloads(folder, stop_event=stop_event).items():
        path = payload_path(raw)
        if path == "meta/0.papgt" or (path.startswith("meta/") and path != "meta/0.pathc"):
            continue
        found[path] = item.read_bytes()
    return found


def _parse_failures(files: Mapping[str, bytes]) -> tuple[str, ...]:
    from cdmw.services.mod_merge_service import _group, _validate_group

    failures = []
    for paths in sorted({_group(path) for path in files}):
        if any(path not in files for path in paths):
            continue
        try:
            _validate_group(paths, files)
        except Exception:  # noqa: BLE001 - any parser refusal is the finding
            failures.append(paths[0])
    return tuple(failures)


def _third_party_heuristics(mod, inventory, ctx: HealthContext) -> tuple[str, ...]:
    notes = []
    if inventory is not None and inventory.mount_problem:
        notes.append("Heuristic: DMM's mount does not match the installed game build; mount again in DMM.")
    for finding in dlc_shadowing({mod.name: tuple(mod.files)}, ctx.dlc_paths):
        notes.append(f"Heuristic: {finding.path}: ships a full copy of a file the DLC updates.")
    if ctx.exe_mtime and mod.files:
        newest = max(item.mtime_ns for item in mod.files.values()) / 1e9
        if newest < ctx.exe_mtime:
            notes.append("Heuristic: every file is older than the installed game executable, so the mod was made "
                         "before the latest game update.")
    loose = {}
    for path, item in list(mod.files.items())[:2000]:
        if path.endswith((".paloc", ".pappt", ".pabgb", ".pabgh", ".staticinfobody", ".staticinfoheader")):
            try:
                loose[path] = item.read_bytes() if hasattr(item, "read_bytes") else Path(item.source).read_bytes()
            except (OSError, ValueError):
                continue
    for path in _parse_failures(loose):
        notes.append(f"Heuristic: {path} does not read as its format.")
    return tuple(notes)


def _hash_record_evidence(name: str, recorded: Mapping[str, str], ctx: HealthContext, stop_event,
                          *, rebuildable: bool, owner_known: bool = True) -> health.HealthEvidence:
    changed = _changed_witnesses(recorded, ctx, stop_event)
    status = "changed" if changed else ("same" if ctx.read_game is not None else "unknown")
    reasons = () if owner_known else (f"Rebuild {name} from its project or studio.",)
    return health.HealthEvidence(health.SUBJECT_CDMW_MOD, True, bool(recorded), status, changed,
                                 changed if rebuildable else (), reasons=reasons)


def audit_dmm_mod(mod, ctx: HealthContext, *, inventory=None, stop_event: Optional[threading.Event] = None
                  ) -> health.HealthVerdict:
    """One DMM mod's tier. Nothing in its folder is written."""

    key, name = f"mod:{mod.key}", mod.name
    folder = Path(mod.folder) if mod.folder is not None else None
    if folder is None:
        return health.verdict(key, name, health.HealthEvidence(
            health.SUBJECT_THIRD_PARTY, False, False, reasons=("DMM lists this mod but its folder was not found.",)))
    manifest = dict(mod.manifest or {})
    if not mod.written_by_cdmw and not manifest.get("cdpatch_recipes"):
        return health.verdict(key, name, health.HealthEvidence(
            health.SUBJECT_THIRD_PARTY, False, False, heuristics=_third_party_heuristics(mod, inventory, ctx)),
            folder=str(folder))
    if manifest.get("cdpatch_recipes") and ctx.table_layers is not None:
        from cdmw.services.cdpatch_integration import audit_mod, read_installed_mod

        installed = read_installed_mod(folder)
        tables = set().union(*(recipe.tables() for recipe in installed.recipes)) if installed.recipes else set()
        result = audit_mod(installed, ctx.table_layers(tables), current_build=str(ctx.identity.get("build") or ""),
                           stop_event=stop_event)
        if result is not None:
            heuristics = () if installed.written_by_cdmw else _third_party_heuristics(mod, inventory, ctx)
            return health.HealthVerdict(key, name, health.SUBJECT_CDMW_MOD if installed.written_by_cdmw
                                        else health.SUBJECT_THIRD_PARTY, result.tier, tuple(result.reasons),
                                        heuristics, result.rebasable, str(folder), {"route": "cdpatch"})
    if not mod.written_by_cdmw:
        return health.verdict(key, name, health.HealthEvidence(
            health.SUBJECT_THIRD_PARTY, False, False, heuristics=_third_party_heuristics(mod, inventory, ctx)),
            folder=str(folder))
    from cdmw.domain.ui_hud.recipe import MANIFEST_KEY as HUD_KEY
    from cdmw.services.atmosphere_service import ATMOSPHERE_MANIFEST_KEY

    project = manifest.get("cdmw_project")
    if isinstance(project, Mapping) and isinstance(project.get("witnesses"), Mapping):
        evidence = _hash_record_evidence(name, project["witnesses"], ctx, stop_event, rebuildable=False,
                                         owner_known=False)
        return health.verdict(key, name, evidence, folder=str(folder), details={"route": "project",
                                                                                 "project_id": project.get("id")})
    hud = manifest.get(HUD_KEY)
    if isinstance(hud, Mapping) and isinstance(hud.get("base"), Mapping):
        evidence = _hash_record_evidence(name, hud["base"], ctx, stop_event, rebuildable=True)
        return health.verdict(key, name, replace(evidence, reasons=evidence.reasons), folder=str(folder),
                              details={"route": "ui_hud"})
    # Ship parts (#8a) record every shipped file the mod was built from as `sources`.
    if isinstance(manifest.get("ship_recipe"), Mapping) and isinstance(manifest.get("sources"), Mapping):
        evidence = _hash_record_evidence(name, manifest["sources"], ctx, stop_event, rebuildable=True)
        return health.verdict(key, name, evidence, folder=str(folder), details={"route": "ship_parts"})
    # The atmosphere studio records the shipped files' digests as `atmosphere_sources`.
    sources = manifest.get("atmosphere_sources", manifest.get("sources"))
    if ATMOSPHERE_MANIFEST_KEY in manifest and isinstance(sources, Mapping):
        evidence = _hash_record_evidence(name, sources, ctx, stop_event, rebuildable=True)
        return health.verdict(key, name, evidence, folder=str(folder), details={"route": "atmosphere"})
    return _audit_with_baseline(key, name, folder, ctx, stop_event)


def compare_with_baseline(folder: Path, ctx: HealthContext, stop_event):
    """`mod_update_service`'s 3-way comparison: (record, payloads, output, new baseline,
    comparisons, conflicts, dependencies, status); record is None without a baseline."""

    from cdmw.core.mod_compatibility import read_compatibility
    from cdmw.services.mod_update_service import _compare

    record = read_compatibility(folder, stop_event=stop_event)
    payloads = _payloads(folder, stop_event)
    if record is None or ctx.read_game is None:
        return record, payloads, {}, {}, (), (), (), "unknown"
    output, baseline, comparisons, conflicts, dependencies, status = _compare(
        payloads, {path: 0 for path in payloads}, record, ctx.read_game, stop_event)
    return record, payloads, output, baseline, comparisons, conflicts, dependencies, status


def _audit_with_baseline(key: str, name: str, folder: Path, ctx: HealthContext, stop_event) -> health.HealthVerdict:
    try:
        record, payloads, _output, _baseline, comparisons, conflicts, _deps, status = compare_with_baseline(
            folder, ctx, stop_event)
    except (OSError, ValueError) as exc:
        return health.verdict(key, name, health.HealthEvidence(
            health.SUBJECT_CDMW_MOD, True, False, reasons=(f"Its baseline cannot be read: {exc}",)), folder=str(folder))
    if record is None:
        return health.verdict(key, name, health.HealthEvidence(
            health.SUBJECT_CDMW_MOD, True, False, parse_failures=_parse_failures(payloads)), folder=str(folder))
    changed = tuple(path for path, value in comparisons if value == "changed")
    conflict_paths = tuple(path for path, value in comparisons if value in ("conflict", "unknown"))
    dependency = tuple(path for path, value in comparisons if value == "dependency_changed")
    evidence = health.HealthEvidence(
        health.SUBJECT_CDMW_MOD, True, True, _build_status(record.target_game, ctx), changed, (), changed,
        tuple(conflicts) if conflict_paths or (conflicts and not dependency) else (), dependency,
        _parse_failures(payloads))
    return health.verdict(key, name, evidence, folder=str(folder), details={"route": "baseline", "status": status})


# --------------------------------------------------------------------------- the whole loadout


@dataclass(frozen=True)
class HealthAudit:
    identity: Mapping[str, object]
    verdicts: tuple[health.HealthVerdict, ...]
    banners: tuple[str, ...] = ()
    audited_at: float = 0.0

    def counts(self) -> dict[str, int]:
        found = {tier: 0 for tier in health.TIERS}
        for item in self.verdicts:
            found[item.tier] += 1
        return found

    def verdict(self, key: str) -> Optional[health.HealthVerdict]:
        return next((item for item in self.verdicts if item.key == key), None)


def _unchecked(key: str, name: str, kind: str, folder: Path | str | None, exc: Exception) -> health.HealthVerdict:
    """The verdict of a subject whose own check failed; the rest of the audit goes on."""

    return health.verdict(key, name, health.HealthEvidence(
        kind, kind != health.SUBJECT_THIRD_PARTY, False, component_tiers=(health.STALE_REVIEW_NEEDED,),
        reasons=(f"It could not be checked: {exc}",)), folder=str(folder) if folder is not None else None)


def audit_loadout(ctx: HealthContext, *, inventory=None, project_dirs: Sequence[Path | str] = (),
                  stop_event: Optional[threading.Event] = None, on_log: Optional[Callable[[str], None]] = None
                  ) -> HealthAudit:
    log = on_log or (lambda _message: None)
    verdicts = []
    for folder in project_dirs:
        raise_if_cancelled(stop_event, "The Patch Health audit was cancelled.")
        log(f"Checking project {Path(folder).name}...")
        try:
            verdicts.append(audit_project(folder, ctx, stop_event=stop_event))
        except (OSError, ValueError) as exc:
            verdicts.append(_unchecked(f"project:{Path(folder).name}", Path(folder).name, health.SUBJECT_PROJECT,
                                       folder, exc))
    banners = list(getattr(inventory, "banners", ()) or ())
    for mod in getattr(inventory, "mods", ()) or ():
        raise_if_cancelled(stop_event, "The Patch Health audit was cancelled.")
        log(f"Checking {mod.name}...")
        try:
            verdicts.append(audit_dmm_mod(mod, ctx, inventory=inventory, stop_event=stop_event))
        except (OSError, ValueError) as exc:
            kind = health.SUBJECT_CDMW_MOD if mod.written_by_cdmw else health.SUBJECT_THIRD_PARTY
            verdicts.append(_unchecked(f"mod:{mod.key}", mod.name, kind, mod.folder, exc))
    if not ctx.identity.get("build") and not ctx.identity.get("executable_sha256"):
        banners.append("The game folder is not set or not readable, so nothing can be verified against it.")
    return HealthAudit(dict(ctx.identity), tuple(verdicts), tuple(banners), time.time())


# --------------------------------------------------------------------------- review-first batch rebase


@dataclass(frozen=True)
class RebaseStep:
    key: str
    name: str
    route: str
    #: (game path, "changed" | "added" | "same" | "removed") the rebuild would write.
    files: tuple[tuple[str, str], ...]
    reasons: tuple[str, ...] = ()
    payload: object = field(default=None, repr=False, compare=False)
    reviewed: Optional[_ReviewedFolder] = field(default=None, repr=False, compare=False)

    @property
    def can_apply(self) -> bool:
        return not self.reasons


@dataclass(frozen=True)
class BatchRebasePlan:
    steps: tuple[RebaseStep, ...]
    #: (name, why it is not rebuilt)
    skipped: tuple[tuple[str, str], ...]
    identity: Mapping[str, object] = field(default_factory=dict)


def _last_build(project_dir: Path) -> Optional[dict]:
    path = project_dir / ".cdmw-local" / LAST_BUILD_FILE
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


@dataclass(frozen=True)
class _ReviewedFolder:
    """Content reviewed before a whole-folder replacement, including metadata and sidecars."""

    folder: Path
    hashes: Optional[Mapping[str, str]]  # None means the destination did not exist.

    @classmethod
    def capture(cls, folder: Path, stop_event) -> _ReviewedFolder:
        from cdmw.core.mod_compatibility import hash_file
        from cdmw.core.windows_paths import is_junction

        if folder.is_symlink() or is_junction(folder):
            raise ValueError(f"{folder.name} is a link. Rebuild into a plain folder.")
        if not folder.exists():
            return cls(folder, None)
        hashes = {}
        pending = [folder]
        while pending:
            for path in pending.pop().iterdir():
                raise_if_cancelled(stop_event, "The rebase was cancelled.")
                if path.is_symlink() or is_junction(path):
                    raise ValueError(f"{folder.name} contains a link. Rebuild into a plain folder.")
                if path.is_dir():
                    pending.append(path)
                    continue
                hashes[path.relative_to(folder).as_posix()] = hash_file(path, stop_event)
        return cls(folder, hashes)

    def validate(self, folder: Path, stop_event) -> None:
        if folder != self.folder or self.capture(folder, stop_event) != self:
            raise ValueError(f"{self.folder.name} changed since the preview. Preview the rebase again.")


def _file_changes(old: Mapping[str, bytes | str], new: Mapping[str, bytes | str]) -> tuple[tuple[str, str], ...]:
    rows = []
    for path in sorted(set(old) | set(new)):
        if path not in old:
            rows.append((path, "added"))
        elif path not in new:
            rows.append((path, "removed"))
        else:
            rows.append((path, "same" if old[path] == new[path] else "changed"))
    return tuple(rows)


def _plan_project(verdict: health.HealthVerdict, ctx: HealthContext, stop_event) -> RebaseStep:
    from cdmw.services.cdmwproj_build import plan_build
    from cdmw.services.cdmwproj_service import open_project
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE, read_operations

    folder = Path(verdict.folder)
    original = project = open_project(folder)
    _tiers, _reasons, rebased = _project_component_tiers(folder, project, ctx, stop_event)
    if rebased:
        project = replace(project, components=tuple(replace(item, document=rebased.get(item.id, item.document))
                                                    for item in project.components))
    plan = plan_build(folder, project, ctx.build_context, stop_event=stop_event)
    last = _last_build(folder) or {}
    output = Path(str(last.get("folder") or "")) if last.get("folder") else None
    reasons = tuple(plan.problems()) if plan.blocked else ()
    if plan.has_deferred_packages:
        reasons += ("Preview cannot compose item packages. Use Build Unified Mod in Drafts & Mods.",)
    if reasons:
        return RebaseStep(verdict.key, verdict.name, "project", (), reasons)
    if output is None:
        return RebaseStep(verdict.key, verdict.name, "project", (),
                          ("The project's last unified mod is not recorded on this PC; build it once from Drafts & Mods.",))
    reviewed = _ReviewedFolder.capture(output, stop_event)
    # Include paths no longer in the build. Publishing swaps the whole folder.
    old = {path.lower(): digest for path, digest in (reviewed.hashes or {}).items()
           if path.lower() not in ("manifest.json", "modinfo.json", "readme.txt")}
    new = {path: _sha(data) for path, data in plan.composition.files.items()}
    registrations = old.pop(OPERATIONS_FILE.lower(), None)
    changes = _file_changes(old, new)
    if plan.composition.operations or registrations:
        if not plan.composition.operations:
            status = "removed"
        elif not registrations:
            status = "added"
        else:
            status = "same" if tuple(read_operations(output) or ()) == plan.composition.operations else "changed"
        changes += ((OPERATIONS_FILE, status),)
    return RebaseStep(verdict.key, verdict.name, "project", changes,
                      payload=(plan, last, original, reviewed))


def _plan_baseline_mod(verdict: health.HealthVerdict, ctx: HealthContext, stop_event) -> RebaseStep:
    folder = Path(verdict.folder)
    source = _ReviewedFolder.capture(folder, stop_event)
    target = rebase_target(folder)
    destination = source if target == folder else _ReviewedFolder.capture(target, stop_event)
    _record, payloads, output, baseline, _comparisons, conflicts, dependencies, status = compare_with_baseline(
        folder, ctx, stop_event)
    reasons = tuple(conflicts) if conflicts else (() if status in ("changed", "unchanged") else
                                                  ("Its baseline is incomplete; rebuild it in its studio.",))
    if target != folder and not reasons:
        reasons = () if not target.exists() or _owned(target) else (
            f"{target.name} already exists and CDMW did not write it.",)
    return RebaseStep(verdict.key, verdict.name, "baseline", _file_changes(payloads, output), reasons,
                      (source, destination, output, baseline, dependencies))


def _owned(folder: Path) -> bool:
    from cdmw.services.dmm_send import _written_by_cdmw

    return _written_by_cdmw(folder)


def _plan_recipe_mod(verdict: health.HealthVerdict, ctx: HealthContext, stop_event) -> RebaseStep:
    from cdmw.services.cdpatch_integration import plan_rebase, read_installed_mod
    from cdmw.services.game_table_edits import mod_destination

    installed = read_installed_mod(Path(verdict.folder))
    if mod_destination(installed.folder.parent, installed.name)[0] != installed.folder:
        return RebaseStep(verdict.key, verdict.name, "cdpatch", (),
                          (f"{installed.folder.name} is no longer named after its mod ({installed.name}). "
                           "Rebuild it from the game table editor.",))
    tables = set().union(*(recipe.tables() for recipe in installed.recipes))
    layers = ctx.table_layers(tables)
    plan = plan_rebase(installed, layers, current_build=str(ctx.identity.get("build") or ""), stop_event=stop_event)
    files = tuple((f"{recipe_id}/{rule_id}", "changed") for recipe_id, rule_id, _before, _after in plan.repinned)
    return RebaseStep(verdict.key, verdict.name, "cdpatch", files, tuple(plan.reasons), (plan, layers))


def _manifest_of(folder: Path) -> dict:
    try:
        value = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _studio_details(manifest: Mapping) -> dict:
    """Author, version and description, as the studio's exporter takes them back."""

    return {"author": str(manifest.get("author") or ""), "version": str(manifest.get("version") or "1.0"),
            "description": str(manifest.get("description") or "")}


def _plan_hud_mod(verdict: health.HealthVerdict, ctx: HealthContext, stop_event) -> RebaseStep:
    """A UI & HUD Studio mod (#2 `ui_hud_edits`): its recipe rebuilt on today's files by
    `ui_hud_export.rebase_hud_mod`. A selector that a patched file lost blocks the step."""

    from cdmw.services.cdmwproj_build import _ReaderIndex
    from cdmw.services.ui_hud_export import HudExportError, mod_destination, read_hud_mod, rebase_hud_mod

    folder = Path(verdict.folder)
    manifest = _manifest_of(folder)
    title = str(manifest.get("title") or folder.name)
    old = _payloads(folder, stop_event)
    index = getattr(ctx.build_context, "hud_index", None) or (
        _ReaderIndex(ctx.read_game) if ctx.read_game is not None else None)
    if index is None:
        return RebaseStep(verdict.key, verdict.name, "ui_hud", (),
                          ("Set the game folder: UI edits are built on its files.",))
    try:
        recipe = read_hud_mod(folder)
        report = rebase_hud_mod(recipe, index, stop_event=stop_event)
    except HudExportError as exc:
        return RebaseStep(verdict.key, verdict.name, "ui_hud", (), (str(exc),))
    patched = set(report.patched_files)
    reasons = [f"{outcome.edit.describe()}: {outcome.note}" for outcome in report.build.missing
               if getattr(outcome.edit, "file", "") in patched]
    try:
        destination = mod_destination(folder.parent, title)[0]
    except HudExportError as exc:
        reasons.append(str(exc))
    else:
        if destination != folder:
            reasons.append(f"{folder.name} is no longer named after its mod ({title}); rebuild it from UI & HUD "
                           "Studio > Export.")
    return RebaseStep(verdict.key, verdict.name, "ui_hud", _file_changes(old, report.build.files), tuple(reasons),
                      (folder, recipe, report.build, title, _studio_details(manifest)))


def _plan_atmosphere_mod(verdict: health.HealthVerdict, ctx: HealthContext, stop_event) -> RebaseStep:
    """An Atmosphere & Weather mod (#4 `atmosphere_edits`): its edits applied again to
    today's presets by `atmosphere_service.build_outputs`, kept as the packed mod it was."""

    from cdmw.services.atmosphere_service import AtmosphereError, build_outputs, mod_destination, read_atmosphere_mod

    folder = Path(verdict.folder)
    loader = getattr(ctx.build_context, "atmosphere_library", None)
    if loader is None:
        return RebaseStep(verdict.key, verdict.name, "atmosphere", (),
                          ("Set the game folder: atmosphere edits are built on its presets.",))
    try:
        edits, manifest = read_atmosphere_mod(folder)
        library = loader()
        outputs = build_outputs(library, edits, stop_event)
    except AtmosphereError as exc:
        return RebaseStep(verdict.key, verdict.name, "atmosphere", (), (str(exc),))
    title = str(manifest.get("title") or folder.name)
    reasons = [] if outputs else ["On the current game its edits change nothing; disable it in DMM instead."]
    try:
        destination = mod_destination(folder.parent, title)[0]
    except AtmosphereError as exc:
        reasons.append(str(exc))
    else:
        if destination != folder:
            reasons.append(f"{folder.name} is no longer named after its mod ({title}); rebuild it from Atmosphere "
                           "& Weather.")
    new = {item.path: item.data for item in outputs}
    return RebaseStep(verdict.key, verdict.name, "atmosphere", _file_changes(_payloads(folder, stop_event), new),
                      tuple(reasons), (folder, library, edits, title, _studio_details(manifest)))


def _plan_ship_mod(verdict: health.HealthVerdict, ctx: HealthContext, stop_event) -> RebaseStep:
    """A ship-part mod (#8a `ship_recipe`): its recipe planned again on today's DLC ship parts,
    its clones keeping their item and gimmick keys, written back as the DMM mod it was."""

    from cdmw.services.ship_parts_service import ShipPartsError, mod_destination, plan_ship_mod, read_ship_mod

    folder = Path(verdict.folder)
    loader = getattr(ctx.build_context, "ship_catalog", None)
    if loader is None:
        return RebaseStep(verdict.key, verdict.name, "ship_parts", (),
                          ("Set the game folder: ship-part recipes are built on its DLC ship parts.",))
    try:
        recipe, manifest = read_ship_mod(folder)
        source, catalog = loader()
        plan = plan_ship_mod(source, catalog, recipe, earlier_clones=manifest.get("clones") or {},
                             stop_event=stop_event)
    except (ShipPartsError, OSError) as exc:
        return RebaseStep(verdict.key, verdict.name, "ship_parts", (), (str(exc),))
    title = str(manifest.get("title") or folder.name)
    reasons = []
    moved = [clone_id for clone_id, record in plan.clones.items()
             if (manifest.get("clones") or {}).get(clone_id, {}).get("item_key") not in (None, record["item_key"])]
    if moved:
        reasons.append("The game now uses the item key of " + ", ".join(moved) + "; a rebuild would give it another "
                       "key, and saves that hold it would lose it. Rebuild it from Ship Parts after checking.")
    try:
        destination = mod_destination(folder.parent, title)[0]
    except ShipPartsError as exc:
        reasons.append(str(exc))
    else:
        if destination != folder:
            reasons.append(f"{folder.name} is no longer named after its mod ({title}); rebuild it from Ship Parts.")
    new = dict(plan.patches)
    new.update({path: data for path, (_template, data) in plan.additions.items()})
    return RebaseStep(verdict.key, verdict.name, "ship_parts", _file_changes(_payloads(folder, stop_event), new),
                      tuple(reasons), (folder, plan, source, title, _studio_details(manifest)))


def plan_batch_rebase(audit: HealthAudit, ctx: HealthContext, selected: Sequence[str], *,
                      stop_event: Optional[threading.Event] = None) -> BatchRebasePlan:
    """Preview every selected rebuild; nothing is written. Third-party mods and anything
    not Auto-Rebasable are skipped, with the reason."""

    steps, skipped = [], []
    wanted = set(selected)
    studios = {"cdpatch": _plan_recipe_mod, "ui_hud": _plan_hud_mod, "atmosphere": _plan_atmosphere_mod,
               "ship_parts": _plan_ship_mod}
    for verdict in audit.verdicts:
        if verdict.key not in wanted:
            continue
        raise_if_cancelled(stop_event, "The rebase preview was cancelled.")
        if verdict.subject_kind == health.SUBJECT_THIRD_PARTY or verdict.tier == health.UNVERIFIED_THIRD_PARTY:
            skipped.append((verdict.name, "CDMW did not write this mod; it is only read, never rebuilt."))
            continue
        if not verdict.rebasable:
            skipped.append((verdict.name, f"It is {verdict.label}, not Auto-Rebasable."))
            continue
        route = verdict.details.get("route") if verdict.subject_kind == health.SUBJECT_CDMW_MOD else "project"
        try:
            if route == "project":
                steps.append(_plan_project(verdict, ctx, stop_event))
            elif route == "baseline":
                steps.append(_plan_baseline_mod(verdict, ctx, stop_event))
            elif route in studios:
                # The studio exports over its whole folder, including files outside the recipe.
                reviewed = _ReviewedFolder.capture(Path(verdict.folder), stop_event)
                step = studios[route](verdict, ctx, stop_event)
                steps.append(replace(step, reviewed=reviewed))
            else:
                skipped.append((verdict.name, f"CDMW has no rebuild for its {route or 'unknown'} route."))
        except (OSError, ValueError) as exc:
            skipped.append((verdict.name, str(exc)))
    return BatchRebasePlan(tuple(steps), tuple(skipped), dict(audit.identity))


@dataclass(frozen=True)
class RebaseOutcome:
    key: str
    name: str
    folder: Optional[Path]
    ok: bool
    message: str


def is_packed_mod(folder: Path) -> bool:
    """Whether a mod ships archive groups (`NNNN/0.pamt`); those are never rewritten in place."""

    from cdmw.core.archive_format import discover_pamt_files

    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    if isinstance(manifest, dict) and manifest.get("structure") == "archive_group":
        return True
    try:
        return bool(list(discover_pamt_files(folder)))
    except (OSError, ValueError):
        return False


def rebase_target(folder: Path) -> Path:
    """Where a rebased CDMW mod goes: in place for a loose mod; beside a packed one, in a
    folder of its own (the packed original, with its entry flags, is left as it is)."""

    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    if not is_packed_mod(folder):
        return folder
    return folder.parent / sanitize_mod_package_folder_name(f"{folder.name} - rebased")


def _rewrite_owned_mod(source: _ReviewedFolder, destination: _ReviewedFolder,
                       output: Mapping[str, bytes], baseline: Mapping[str, bytes], dependencies,
                       ctx: HealthContext, stop_event) -> Path:
    """Write a CDMW mod's rebased files as a loose mod, atomically, then file its new
    baseline. A loose mod is replaced in place; a packed mod's rebuild goes beside it
    (`rebase_target`). Only a folder CDMW wrote is ever replaced. Returns the folder."""

    from cdmw.core.atomic_file import atomic_publish_directory
    from cdmw.core.mod_compatibility import build_label, compatibility_from_payloads, write_compatibility
    from cdmw.core.protected_roots import check_writable
    from cdmw.services.dmm_send import _written_by_cdmw

    folder = source.folder
    if not _written_by_cdmw(folder):
        raise ValueError(f"CDMW did not write {folder.name}; it is never replaced.")
    target = rebase_target(folder)
    if target != folder and target.exists() and not _written_by_cdmw(target):
        raise ValueError(f"{target.name} already exists and CDMW did not write it; nothing was written.")
    check_writable(target)
    # DMM lists every folder in its mods folder, so the rebuild stages beside that folder.
    stage = folder.parent.parent / f".cdmw-rebase-{uuid.uuid4().hex[:12]}"
    stage.mkdir()
    try:
        for child in folder.iterdir():
            if child.is_file() and not child.is_symlink() and child.name not in ("manifest.json",):
                shutil.copy2(child, stage / child.name)
        if target != folder:
            for name in ("modinfo.json",):
                info = stage / name
                if info.is_file():
                    try:
                        data = json.loads(info.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        data = None
                    if isinstance(data, dict):
                        data["title"] = data["name"] = f"{data.get('title') or folder.name} - rebased"
                        info.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        for path, data in sorted(output.items()):
            raise_if_cancelled(stop_event, "The rebase was cancelled.")
            written = stage.joinpath(*path.split("/"))
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_bytes(data)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        for stale in ("archive_group", "file_count", "overrides"):
            manifest.pop(stale, None)
        manifest.update(structure="loose", kind="loose_mod", file_count=len(output), overrides=sorted(output),
                        rebased_for=build_label(ctx.identity))
        if target != folder:
            title = f"{manifest.get('title') or folder.name} - rebased"
            manifest.update(title=title, name=title, rebased_from=folder.name)
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                            encoding="utf-8")
        raise_if_cancelled(stop_event, "The rebase was cancelled.")
        if not _written_by_cdmw(folder) or (target != folder and target.exists() and not _written_by_cdmw(target)):
            raise ValueError(f"{folder.name} changed owner during the rebase; nothing was written.")
        source.validate(folder, stop_event)
        if destination is not source or target != folder:
            destination.validate(target, stop_event)
        raise_if_cancelled(stop_event, "The rebase was cancelled.")
        atomic_publish_directory(stage, target, replace_existing=destination.hashes is not None)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    # The publish is the commit point: recording its baseline is never cancelled.
    write_compatibility(target, compatibility_from_payloads(output, baseline, target_game=dict(ctx.identity),
                                                            dependencies=dependencies))
    return target


def apply_batch_rebase(plan: BatchRebasePlan, ctx: HealthContext, *, stop_event: Optional[threading.Event] = None,
                       on_log: Optional[Callable[[str], None]] = None) -> tuple[RebaseOutcome, ...]:
    """Publish each previewed rebuild; a step that cannot apply is reported, not forced."""

    from cdmw.core.mod_compatibility import game_identity

    log = on_log or (lambda _message: None)
    if ctx.game_root is not None and dict(game_identity(ctx.game_root, stop_event)) != dict(plan.identity):
        raise ValueError("The game changed since the preview. Preview the rebase again.")
    outcomes = []
    for step in plan.steps:
        raise_if_cancelled(stop_event, "The rebase was cancelled.")
        if not step.can_apply:
            outcomes.append(RebaseOutcome(step.key, step.name, None, False, " ".join(step.reasons)))
            continue
        try:
            validate_output = None
            if step.reviewed is not None:
                validate_output = partial(step.reviewed.validate, stop_event=stop_event)
                validate_output(step.reviewed.folder)
            if step.route == "project":
                from cdmw.services.cdmwproj_build import execute_build

                build_plan, last, original, reviewed = step.payload
                folder = Path(str(last["folder"]))
                result = execute_build(build_plan, parent=folder.parent, dmm_install=last.get("dmm_install") or None,
                                       stop_event=stop_event, on_log=log, source_project=original,
                                       validate_output=lambda path: reviewed.validate(path.resolve(), stop_event))
                outcomes.append(RebaseOutcome(step.key, step.name, result.folder, True, "Rebuilt."))
            elif step.route == "cdpatch":
                from cdmw.services.cdpatch_integration import apply_rebase

                rebase_plan, layers = step.payload
                export = apply_rebase(rebase_plan, layers, parent=rebase_plan.mod.folder.parent,
                                      game_root=ctx.game_root, on_log=log, stop_event=stop_event,
                                      validate_output=validate_output)
                outcomes.append(RebaseOutcome(step.key, step.name, export.result.folder, True, "Rebuilt."))
            elif step.route == "ui_hud":
                from cdmw.services.ui_hud_export import export_hud_mod

                folder, recipe, build, title, details = step.payload
                raise_if_cancelled(stop_event, "The rebase was cancelled.")
                result = export_hud_mod(recipe, build, parent=folder.parent, title=title, stop_event=stop_event,
                                        validate_output=validate_output, **details)
                log(f"Rebased {step.name}.")
                outcomes.append(RebaseOutcome(step.key, step.name, result.folder, True,
                                              "Rebuilt on the current game by UI & HUD Editor's exporter."))
            elif step.route == "atmosphere":
                from cdmw.services.atmosphere_service import export_atmosphere_mod

                folder, library, edits, title, details = step.payload
                raise_if_cancelled(stop_event, "The rebase was cancelled.")
                result = export_atmosphere_mod(library, edits, parent=folder.parent, title=title, on_log=log,
                                               stop_event=stop_event, validate_output=validate_output, **details)
                log(f"Rebased {step.name}.")
                outcomes.append(RebaseOutcome(step.key, step.name, result.folder, True,
                                              "Rebuilt in place on the current game, packed as before."))
            elif step.route == "ship_parts":
                from cdmw.services.ship_parts_service import export_ship_mod

                folder, ship_plan, source, title, details = step.payload
                raise_if_cancelled(stop_event, "The rebase was cancelled.")
                result = export_ship_mod(ship_plan, source, parent=folder.parent, title=title, on_log=log,
                                         stop_event=stop_event, validate_output=validate_output, **details)
                log(f"Rebased {step.name}.")
                outcomes.append(RebaseOutcome(step.key, step.name, result.folder, True,
                                              "Rebuilt in place on the current game; clones keep their keys."))
            else:
                source, destination, output, baseline, dependencies = step.payload
                folder = source.folder
                written = _rewrite_owned_mod(source, destination, output, baseline, dependencies, ctx, stop_event)
                log(f"Rebased {step.name}.")
                message = ("Rebuilt on the current game." if written == folder else
                           f"Rebuilt into {written.name}; enable it in DMM in place of {folder.name}, which is "
                           "left as it was.")
                outcomes.append(RebaseOutcome(step.key, step.name, written, True, message))
        except (OSError, ValueError) as exc:
            outcomes.append(RebaseOutcome(step.key, step.name, None, False, str(exc)))
    return tuple(outcomes)


def health_report(audit: HealthAudit, *, game_root: str = "", dmm_root: str = "", project_dirs: Sequence[str] = (),
                  users: Sequence[str] = ()) -> dict:
    """The Patch Health Report as a sanitized JSON-ready document (`report_markdown` renders it)."""

    import getpass

    from cdmw.core.mod_compatibility import build_label

    sections = []
    for tier in health.TIERS:
        rows = []
        for item in audit.verdicts:
            if item.tier != tier:
                continue
            text = f"{item.name} ({item.subject_kind.replace('_', ' ')})"
            if item.reasons:
                text += ": " + " ".join(item.reasons)
            if item.heuristics:
                text += " Heuristics: " + " ".join(item.heuristics)
            rows.append(text)
        sections.append({"title": health.TIER_LABELS[tier], "rows": rows})
    document = {
        "title": "CDMW Patch Health Report",
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "game_build": build_label(audit.identity),
        "banners": list(audit.banners),
        "counts": {health.TIER_LABELS[tier]: count for tier, count in audit.counts().items()},
        "verdicts": [{"name": item.name, "kind": item.subject_kind, "tier": item.tier, "label": item.label,
                      "reasons": list(item.reasons), "heuristics": list(item.heuristics),
                      "rebasable": item.rebasable} for item in audit.verdicts],
        "sections": sections,
        "footer": "Generated by CDMW. Offline inspection only: Unverified Third-Party mods are never verified, and "
                  "no tier proves in-game behaviour.",
    }
    roots = [(placeholder, path) for placeholder, path in (("<GAME_ROOT>", game_root), ("<DMM_ROOT>", dmm_root))
             if path]
    roots.extend(("<PROJECT_ROOT>", path) for path in project_dirs if path)
    roots.extend(("<PROJECT_ROOT>", item.folder) for item in audit.verdicts
                 if item.subject_kind == health.SUBJECT_PROJECT and item.folder)
    roots.append(("<HOME>", str(Path.home())))
    return sanitize(document, roots, tuple(users) or (getpass.getuser(),))


__all__ = [
    "BatchRebasePlan", "HealthAudit", "HealthContext", "LAST_BUILD_FILE", "RebaseOutcome", "RebaseStep",
    "apply_batch_rebase", "audit_dmm_mod", "audit_loadout", "audit_project", "compare_with_baseline",
    "health_context", "health_report", "plan_batch_rebase",
]
