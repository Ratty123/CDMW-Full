"""Emit installable mod packages from one plan, for every manager layout.

The app already has a proven packaging pipeline — it produced the golden mods, which carry
`"generator": "Crimson Desert Mod Workbench"`. This module reuses `cdmw.core.mod_package`
rather than reimplementing manifests, so `.no_encrypt`
handling and manifest schema stay in one place and cannot drift apart from the app.

What is new here is the mapping from a *placement plan* to a package: which paths are new
rather than overwrites, and a README that states what the mod actually changes.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from cdmw.core.windows_paths import is_junction, is_reserved_name

from .ops import Plan

# Layouts observed across the golden corpus. `files_wrapper` nests payloads under `files/`;
# `game_relative` puts the game tree at the package root.
MANAGER_PROFILES: Dict[str, Dict[str, object]] = {
    "CDUMM": {
        "manager_targets": ("cdumm",),
        "structure": "files_wrapper",
        "create_manifest_json": True,
        "create_modinfo_json": True,
        "create_no_encrypt_file": True,
        "create_mod_json": False,
        "kind": "archive_loose_mod",
    },
    "DMM": {
        "manager_targets": ("dmm",),
        "structure": "game_relative",
        "create_manifest_json": True,
        "create_modinfo_json": True,
        "create_no_encrypt_file": False,
        "create_mod_json": False,
        "kind": "archive_loose_mod",
    },
}

# The in-game checks the tuning guide requires before a placement change is trusted.
#
# Ordered as a run, not as a menu: a save load first, then the states a stowed weapon is seen
# in, then the ones that only a wider animation scope can break, then the two that catch a
# change which only looks right on the frame you were watching.
IN_GAME_CHECKLIST: Tuple[str, ...] = (
    "Load a save.",
    "Stand idle with the weapon stowed.",
    "Draw the weapon.",
    "Stow the weapon.",
    "Walk and run with the weapon stowed.",
    "Walk and run with the weapon drawn.",
    "Crouch, and move while crouched.",
    "Sit down and stand up again.",
    "Mount a horse and dismount if the package includes riding files.",
    "Equip a shield and repeat draw/stow if shield placement changed.",
    "Watch the weapon and its case through every draw and stow transition, "
    "including the frames where one becomes visible and the other hides.",
    "Check clipping from back, side, and front camera angles.",
    "Reload the character, then reload the save, and check the placement again.",
)

PASS_CRITERIA: Tuple[str, ...] = (
    "Weapon and sheath stay together in every state above.",
    "The weapon is on the side and the destination the package README names.",
    "The weapon is not inverted from any camera angle.",
    "The draw/stow hand reaches close enough.",
    "The off-hand and the shield are unchanged, unless a full-body donor was accepted "
    "on purpose.",
    "No other weapon moved, and no other weapon's animations changed.",
    "The weapon never snaps back to its vanilla position in a context the package covers.",
    "The shield does not snap, rotate wrongly, or cover the camera.",
    "No teleport or eject on horseback.",
)


# For a mod that only changes how moves play: speeds, chart timing and edited clips.
MOVES_CHECKLIST: Tuple[str, ...] = (
    "Load a save.",
    "Play each move listed under Changes on its own, standing still.",
    "Play the same moves in a combo, and let each one lead into the next.",
    "Use them in a fight: hits, effects and sounds should come when the weapon reaches the target.",
    "Dodge, block and jump out of the changed moves.",
    "Get hit during a changed move.",
    "Reload the save and play the moves again.",
)

MOVES_PASS_CRITERIA: Tuple[str, ...] = (
    "Every changed move plays to its end, and the character never freezes or slides.",
    "The next move starts when you expect it to.",
    "Hits, effects and sounds still fit the motion.",
    "Moves that are not listed under Changes play as before.",
)

# For a mod that only changes how the body hangs together: driven bones and rig behaviour.
RIG_CHECKLIST: Tuple[str, ...] = (
    "Load a save.",
    "Stand idle and look at the body parts listed under Changes from all sides.",
    "Walk, run, crouch, jump and turn quickly.",
    "Draw a weapon, attack and dodge.",
    "Ride a horse.",
    "Look at other characters that share the changed skeleton.",
    "Reload the save and look again.",
)

RIG_PASS_CRITERIA: Tuple[str, ...] = (
    "The changed parts move the way you meant, without shaking or stretching.",
    "Clothes, hair and weapons still follow the body.",
    "Other characters look as before, unless the change was meant for them too.",
)

#: What `PackageNotes.checks` picks: the checklist and what passing it means.
_CHECKS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "carry": (IN_GAME_CHECKLIST, PASS_CRITERIA),
    "moves": (MOVES_CHECKLIST, MOVES_PASS_CRITERIA),
    "rig": (RIG_CHECKLIST, RIG_PASS_CRITERIA),
}


class PackagingError(RuntimeError):
    """Raised when a package cannot be laid out as requested."""


@dataclass(frozen=True, slots=True)
class PackageMetadata:
    """The human-facing fields a manager displays."""

    name: str
    version: str = "1.0.0"
    author: str = ""
    description: str = ""

    def title_for(self, manager: str) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class PackageNotes:
    """What the README has to say about changes that no operation in the plan describes."""

    #: (title, detail lines) for each: speeds, chart edits, driven bones, rig behaviour.
    changes: Tuple[Tuple[str, Tuple[str, ...]], ...] = ()
    #: What has to be looked at in game: how items are carried ("carry"), how changed moves
    #: play ("moves"), or how the body moves ("rig").
    checks: str = "carry"


@dataclass(frozen=True, slots=True)
class PackageResult:
    manager: str
    root: Path
    payload_paths: tuple[str, ...] = field(default=())
    new_paths: tuple[str, ...] = field(default=())
    metadata_files: tuple[str, ...] = field(default=())
    backup_root: Optional[Path] = None

    @property
    def file_count(self) -> int:
        return len(self.payload_paths)

    def describe(self) -> str:
        description = (
            f"{self.manager:<6} {self.file_count:>4} payload file(s), "
            f"{len(self.new_paths)} new path(s) -> {self.root}"
        )
        if self.backup_root is not None:
            description += f"\nPrevious output retained at: {self.backup_root}"
        return description


def derive_new_paths(paths: Iterable[str], baseline) -> List[str]:
    """Paths the game does not already ship — these are additions, not overwrites.

    Derived from the pinned baseline rather than declared by hand, so a new file can never be
    silently packaged as an overwrite.
    """

    shipped = list(paths)
    genuinely_new = [path for path in shipped if path not in baseline]
    return sorted(set(genuinely_new))


def build_readme(
    plan: Plan,
    metadata: PackageMetadata,
    *,
    manager: str,
    payload_paths: Sequence[str],
    new_paths: Sequence[str],
    scope=None,
    patched: Sequence[str] = (),
    notes: PackageNotes = PackageNotes(),
) -> str:
    """A README describing what the mod changes, generated from the operation list.

    `scope` is a `preflight.PackageScopeSummary` when the package was built from selected
    operations. Without it the README still describes the files; with it, it also states which
    operations, which equipment unit, which linked rows and which animation families — the
    facts that make an unexpected batch visible to somebody reading it afterwards.
    """

    tiers = plan.tier_counts()
    lines: List[str] = [
        f"{metadata.title_for(manager)}",
        "=" * max(12, len(metadata.title_for(manager))),
        "",
    ]
    if metadata.description:
        lines += [metadata.description, ""]
    lines += [
        f"Version : {metadata.version}",
        f"Author  : {metadata.author or '-'}",
        f"Manager : {manager}",
        f"Files   : {len(payload_paths)}",
        "",
    ]

    if scope is not None:
        lines += _scope_section(scope)

    lines += ["Changes", "-------"]
    labels = {
        "A": "socket transform edits",
        "A2": "socket definitions created",
        "B": "descriptor routing edits",
        "B2": "descriptor alias / attribute additions",
        "C": "action-chart socket retargets (same length)",
        "D": "payload substitutions from existing game files",
        "E": "carried payloads",
    }
    # An animation replacement is opaque bytes and lands in tier D or E alongside genuine
    # prerequisites, so counting by tier alone filed a batch of draws under "carried
    # prerequisite payloads" — where nobody reviewing the package would look for them.
    animation_ops = [
        op for op in plan.operations
        if str(op.detail.get("payload_kind") or "") == "animation"
    ]
    retime_ops = [op for op in plan.operations if op.kind == "paac_event_begin"]
    animation_by_tier: Dict[str, int] = {}
    for op in animation_ops + retime_ops:
        animation_by_tier[op.tier] = animation_by_tier.get(op.tier, 0) + 1
    for tier, count in tiers.items():
        remainder = count - animation_by_tier.get(tier, 0)
        if remainder:
            lines.append(f"  {remainder:>4}  {labels.get(tier, tier)}")
    if animation_ops:
        lines.append(f"  {len(animation_ops):>4}  animation substitutions")
    if retime_ops:
        lines.append(f"  {len(retime_ops):>4}  draw and put-away timing changes")
    for title, detail in notes.changes:
        lines.append(f"  {title}")
        lines += [f"    {line}" for line in detail[:60]]
        if len(detail) > 60:
            lines.append(f"    ... and {len(detail) - 60} more")
    lines.append("")

    if retime_ops:
        lines += ["Draw and put-away timing", "------------------------"]
        for op in retime_ops[:60]:
            lines.append(
                f"  {PurePosixPath(op.game_path).name} animation {op.detail.get('animation')}: "
                f"hand-off {float(op.detail.get('old', 0)):.3f} s -> "
                f"{float(op.detail.get('new', 0)):.3f} s")
        if len(retime_ops) > 60:
            lines.append(f"  ... and {len(retime_ops) - 60} more")
        lines += [
            "",
            "  Each change moves when one chart animation hands the weapon between the body and",
            "  the hand; only those four bytes of the chart differ. DMM serves one copy of each",
            "  chart, so another mod that ships the same chart replaces this one or is replaced",
            "  by it: load this mod after the one whose chart it was made on.",
            "",
        ]

    if animation_ops:
        lines += ["Animations replaced", "-------------------"]
        for op in animation_ops[:60]:
            lines.append(f"  {op.game_path}")
        if len(animation_ops) > 60:
            lines.append(f"  ... and {len(animation_ops) - 60} more")
        lines.append("")

    # Spell out the actual edits: this is what a reviewer needs, and it is free to produce.
    socket_edits = [op for op in plan.operations if op.kind in {"xml_attr", "xml_attr_add"}]
    if socket_edits:
        lines += ["Edited values", "-------------"]
        for op in socket_edits[:40]:
            attribute = op.detail.get("attr", "")
            old = op.detail.get("old", "(absent)")
            new = op.detail.get("new", "")
            lines.append(f"  {op.target}.{attribute}: {old} -> {new}")
        if len(socket_edits) > 40:
            lines.append(f"  ... and {len(socket_edits) - 40} more")
        lines.append("")

    created = [op for op in plan.operations if op.kind == "xml_element_add"]
    if created:
        lines += ["Sockets created", "---------------"]
        for op in created:
            lines.append(f"  {op.target}")
        lines.append("")

    retargets = [op for op in plan.operations if op.kind == "paac_retarget"]
    if retargets:
        lines += ["Animation retargets", "-------------------"]
        for op in retargets:
            sites = len(op.detail.get("offsets") or [])
            lines.append(
                f"  {op.detail.get('old')} -> {op.detail.get('new')}"
                f"  ({sites} site(s) in {PurePosixPath(op.game_path).name})"
            )
        lines += [
            "",
            "  Retargets are same-length in-place string patches: the file size is unchanged",
            "  and every byte outside the patched spans is identical to vanilla.",
            "",
        ]

    if patched:
        lines += ["Shared files changed by patch", "-----------------------------"]
        for path in patched:
            lines.append(f"  {path}.patch")
        lines += [
            "",
            "  These files are shared with other mods (Character Creator, for one), so DMM",
            "  applies these patches to whatever copy it has assembled instead of replacing it.",
            "",
        ]
        from .documents import is_weapon_socket_file

        if any(is_weapon_socket_file(path) for path in patched):
            lines += [
                "  An item's own socket file (under weapon/) is patched only where its points",
                "  change. Another mod that ships a whole copy of the same file (Weapon Carry's",
                "  2H Sword on Hip parts do, for the 2H sword files) sets every point in it, and",
                "  which of the two wins in DMM has not been checked. Turn such a part off.",
                "",
            ]

    if new_paths:
        lines += ["New files (not present in vanilla)", "----------------------------------"]
        for path in new_paths:
            lines.append(f"  {path}")
        lines.append("")

    lines += ["Test checklist", "--------------"]
    checklist, criteria = _CHECKS[notes.checks]
    lines += [f"  [ ] {item}" for item in checklist]
    lines += ["", "Pass means", "----------"]
    lines += [f"  - {item}" for item in criteria]
    lines.append("")
    return "\n".join(lines)


def _scope_section(scope) -> List[str]:
    """The operation scope, stated in the README rather than only in the build dialog."""

    lines = ["Operation scope", "---------------"]
    lines.append(f"  Operations       : {', '.join(scope.operations) or '-'}")
    lines.append(f"  Equipment        : {', '.join(scope.equipment_units) or '-'}")
    lines.append(f"  Linked parts     : {', '.join(scope.linked_parts) or '-'}")
    lines.append(f"  Destination      : {scope.destination or '-'}")
    lines.append(f"  Descriptor rows  : {', '.join(scope.descriptor_parts) or '-'}")
    if scope.created_sockets:
        lines.append("  New child sockets:")
        for name in scope.created_sockets:
            source = dict(scope.orientation_sources).get(name, "")
            lines.append(f"    {name}{f'  ({source})' if source else ''}")
    if scope.modified_sockets:
        lines.append(f"  Sockets changed  : {', '.join(scope.modified_sockets)}")
    lines.append(
        f"  Shared sockets changed in place: {len(scope.shared_sockets_modified)}"
    )
    if scope.animation_targets:
        lines.append("  Animation target families:")
        for name, count in scope.animation_targets.items():
            lines.append(f"    {name}: {count}")
    if scope.animation_donors:
        lines.append("  Animation donor families:")
        for name, count in scope.animation_donors.items():
            lines.append(f"    {name}: {count}")
    if scope.borrowed_count or scope.mounted_count:
        lines.append(f"  Borrowed-character clips: {scope.borrowed_count}")
        lines.append(f"  Mounted clips           : {scope.mounted_count}")
    if scope.warnings_accepted:
        lines.append("  Warnings accepted:")
        lines += [f"    - {item}" for item in scope.warnings_accepted]
    lines.append("")
    return lines


def _lay_out_payload(root: Path, files: Mapping[str, bytes]) -> List[str]:
    written: List[str] = []
    for game_path, data in sorted(files.items()):
        target = root.joinpath(*PurePosixPath(game_path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.append(game_path)
    return written


def package_destinations(
    metadata: PackageMetadata,
    *,
    out_root: Path,
    managers: Sequence[str] = ("CDUMM", "DMM"),
) -> List[Path]:
    """Derive single-component folder names without changing the display metadata."""
    name = metadata.name.strip()
    if (not name or name in {".", ".."} or any(char in name for char in ":/\\")
            or is_reserved_name(name) or any(ord(char) < 32 for char in metadata.name)):
        raise PackagingError("Mod name must be a valid folder name, without paths or reserved characters.")
    profiles = [manager.upper() for manager in managers]
    if any(manager not in MANAGER_PROFILES for manager in profiles):
        raise PackagingError("Unknown manager profile")
    if len(set(profiles)) != len(profiles):
        raise PackagingError("Package manager destinations must be unique")
    parent = Path(out_root).resolve()
    destinations = [Path(out_root) / f"{name} - {manager}" for manager in profiles]
    for destination in destinations:
        if destination.resolve().parent != parent:
            raise PackagingError(f"Package destination must stay inside the selected folder: {destination}")
    return destinations


def _validate_destination(root: Path, *, replace_existing: bool) -> None:
    resolved = root.resolve()
    if resolved == resolved.parent or root.is_symlink() or is_junction(root):
        raise PackagingError(f"Not a package destination: {root}")
    if root.exists():
        if not root.is_dir():
            raise PackagingError(f"Package destination is not a folder: {root}")
        if not replace_existing:
            raise PackagingError(f"Package destination already exists; confirm replacement or choose another name: {root}")


def _baseline_reader(baseline) -> Optional[Callable[[str], Optional[bytes]]]:
    if baseline is None:
        return None
    return lambda path: baseline.read(path) if path in baseline else None


def _lower_for_dmm(files: Mapping[str, bytes], manifest: Optional[Mapping[str, object]],
                   base_for: Optional[Callable[[str], Optional[bytes]]]):
    """`(files, patched, manifest)` with the shared XML as patches and the manifest to match."""

    from .dmm_patch import PatchError, lower_for_dmm, patch_path
    from .prepared_move import digest

    if base_for is None:
        return files, (), manifest
    try:
        lowered = lower_for_dmm(files, base_for)
    except PatchError as exc:
        raise PackagingError(
            f"{exc}. DMM merges a full copy of this file with other mods' copies by position, "
            f"which breaks next to Character Creator, so the mod is not saved this way."
        ) from None
    if not lowered.patched or manifest is None:
        return dict(lowered.files), lowered.patched, manifest
    rewritten = dict(manifest)
    if "payload_paths" in rewritten:
        rewritten["payload_paths"] = sorted(
            lowered.path_for(str(path)) for path in rewritten["payload_paths"] or ())
    if "payload_sha256" in rewritten:
        rewritten["payload_sha256"] = {path: digest(data)
                                       for path, data in sorted(lowered.files.items())}
    rewritten["dmm_xml_patches"] = [patch_path(path) for path in lowered.patched]
    return dict(lowered.files), lowered.patched, rewritten


def _compatibility(files: Mapping[str, bytes], patched: Sequence[str], new_paths: Sequence[str],
                   originals: Mapping[str, bytes], read: Optional[Callable[[str], Optional[bytes]]],
                   target_game: Optional[Mapping[str, object]]):
    """What each file of the package replaces, or None when nothing is known about any.

    An `.xml.patch` replaces no file; the file it is applied to is recorded instead."""

    from cdmw.core.mod_compatibility import compatibility_from_payloads, digest

    known = {path.lower(): data for path, data in originals.items() if data is not None}
    added = {path.lower() for path in new_paths}
    patch_targets = {path.lower() for path in patched}

    def original(path: str) -> Optional[bytes]:
        data = known.get(path.lower())
        return data if data is not None or read is None else read(path)

    before: Dict[str, Optional[bytes]] = {}
    dependencies = []
    for path in files:
        lowered = path.lower()
        target = lowered[: -len(".patch")] if lowered.endswith(".patch") else ""
        if target and target in patch_targets:
            before[lowered] = None
            data = original(target)
            if data is not None:
                dependencies.append({"path": target, "sha256": digest(data)})
            continue
        data = original(path)
        if data is not None or lowered in added:
            before[lowered] = data
    if not before and not target_game:
        return None
    return compatibility_from_payloads(files, before, target_game=dict(target_game) if target_game else None,
                                       dependencies=dependencies)


def build_package(
    manager: str,
    plan: Plan,
    files: Mapping[str, bytes],
    metadata: PackageMetadata,
    *,
    out_root: Path,
    baseline=None,
    created_utc: Optional[str] = None,
    write_readme: bool = True,
    scope=None,
    manifest: Optional[Mapping[str, object]] = None,
    replace_existing: bool = False,
    keep_backup: bool = True,
    managed_folder: bool = False,
    base_for: Optional[Callable[[str], Optional[bytes]]] = None,
    dmm_xml_patches: bool = True,
    manifest_json_extra: Optional[Mapping[str, object]] = None,
    shipped_paths: Sequence[str] = (),
    notes: PackageNotes = PackageNotes(),
    originals: Optional[Mapping[str, bytes]] = None,
    target_game: Optional[Mapping[str, object]] = None,
) -> PackageResult:
    """Build fresh output; explicitly approved replacement retains the complete old folder.

    `managed_folder` says the destination sits in a mod manager's own mods folder, which
    lists every folder in it: the build is staged a level above, the way Send to DMM stages,
    and no backup is kept beside it. The operation manifest stays in the package (the
    inspection command checks a package against it) under a .txt name DMM does not read as a
    mod (`preflight.MANIFEST_NAME`).

    For DMM, character descriptors and body socket files the game ships are written as
    proven `.xml.patch` files (`dmm_patch`), never as full copies: DMM merges full copies of
    those shared files by position, which put edits on the wrong rows next to Character
    Creator and crashed the game. `base_for(path)` gives the game's bytes for a path; without
    it the baseline is asked. An edit no patch can express refuses the whole package.
    `dmm_xml_patches=False` keeps full copies, for reproducing an existing mod's own layout.

    `originals` (game path -> the game's bytes the edit was made on) and `target_game`
    (`mod_compatibility.game_identity`) are recorded beside CDMW's other notes on the mod, so
    Mod Management can tell later whether a game update changed a file under it.
    """

    profile = MANAGER_PROFILES.get(manager.upper())
    if profile is None:
        raise PackagingError(f"Unknown manager profile: {manager!r}")
    if not files:
        raise PackagingError("Nothing to package: no edited files")

    from cdmw.core.atomic_file import atomic_publish_directory
    from cdmw.core.mod_package import finalize_mod_package_export
    from cdmw.core.protected_roots import check_writable
    from cdmw.domain.packages.export_policy import ModPackageExportOptions
    from cdmw.models import ModPackageInfo

    root = Path(out_root)
    check_writable(root)
    _validate_destination(root, replace_existing=replace_existing)
    resolved = root.resolve()
    root.parent.mkdir(parents=True, exist_ok=True)
    new_paths = derive_new_paths(sorted(files), baseline) if baseline is not None else []
    if shipped_paths:
        shipped = {str(path).lower() for path in shipped_paths}
        new_paths = [path for path in new_paths if path.lower() not in shipped]
    patched: Tuple[str, ...] = ()
    if manager.upper() == "DMM" and dmm_xml_patches:
        files, patched, manifest = _lower_for_dmm(files, manifest, base_for or _baseline_reader(baseline))
    if patched:
        lowered_sources = {
            item.lower()
            for p in patched
            for item in (p, p[:-6] if p.lower().endswith(".patch") else p)
        }
        new_paths = [path for path in new_paths if path.lower() not in lowered_sources]
    payload_paths = sorted(files)
    compatibility = _compatibility(files, patched, new_paths, originals or {},
                                   base_for or _baseline_reader(baseline), target_game)

    info = ModPackageInfo(
        title=metadata.title_for(manager.upper()),
        version=metadata.version,
        author=metadata.author,
        description=metadata.description,
    )
    options = ModPackageExportOptions(
        manager_targets=tuple(profile["manager_targets"]),
        structure=str(profile["structure"]),
        create_manifest_json=bool(profile["create_manifest_json"]),
        create_modinfo_json=bool(profile["create_modinfo_json"]),
        create_mod_json=bool(profile["create_mod_json"]),
        create_no_encrypt_file=bool(profile["create_no_encrypt_file"]),
    )

    stage_in = resolved.parent.parent if managed_folder else resolved.parent
    staging = Path(tempfile.mkdtemp(prefix=f".{resolved.name}.cdmw-stage-", dir=stage_in))
    try:
        _lay_out_payload(staging, files)
        result = finalize_mod_package_export(
            staging,
            info,
            kind=str(profile.get("kind") or "archive_loose_mod"),
            payload_paths=payload_paths,
            new_file_paths=new_paths,
            options=options,
            created_utc=created_utc,
            compatibility=compatibility,
        )
        if write_readme:
            (staging / "README.txt").write_text(
                build_readme(
                    plan,
                    metadata,
                    manager=manager.upper(),
                    payload_paths=payload_paths,
                    new_paths=new_paths,
                    scope=scope,
                    patched=patched,
                    notes=notes,
                ),
                encoding="utf-8",
            )

        if manifest is not None:
            from .preflight import write_operation_manifest

            write_operation_manifest(staging, manifest)
        if manifest_json_extra:
            _extend_manifest_json(staging, manifest_json_extra)

        removed: tuple = ()
        if manager.upper() == "DMM":
            # DMM reads every .json in a mod folder as a mod and reports cdmw-compatibility.json
            # as broken. CDMW's records go to local mod history instead, as New Item's and the
            # Mesh Editor's DMM exports do. Last, once the package is complete: the history is
            # filed under the package's files, and `mod_metadata_path` finds it by them.
            from cdmw.core.mod_export_history import retain_dmm_history

            removed = retain_dmm_history(staging)

        # Recheck after preparation in case another writer created the destination.
        _validate_destination(root, replace_existing=replace_existing)
        try:
            backup = atomic_publish_directory(
                staging, resolved, replace_existing=replace_existing,
                retain_backup=keep_backup and not managed_folder,
            )
        except FileExistsError as exc:
            raise PackagingError(f"Package destination already exists: {root}") from exc
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    metadata_files = tuple(
        sorted(
            Path(path).name
            for path in getattr(result, "metadata_files", ()) or ()
            if Path(path).name not in removed
        )
    )
    return PackageResult(
        manager=manager.upper(),
        root=root,
        payload_paths=tuple(payload_paths),
        new_paths=tuple(new_paths),
        metadata_files=metadata_files,
        backup_root=backup,
    )


def build_all(
    plan: Plan,
    files: Mapping[str, bytes],
    metadata: PackageMetadata,
    *,
    out_root: Path,
    baseline=None,
    created_utc: Optional[str] = None,
    managers: Sequence[str] = ("CDUMM", "DMM"),
    write_readme: bool = True,
    scope=None,
    manifest: Optional[Mapping[str, object]] = None,
    replace_existing: bool = False,
    keep_backup: bool = True,
    managed_folder: bool = False,
    base_for: Optional[Callable[[str], Optional[bytes]]] = None,
    manifest_json_extra: Optional[Mapping[str, object]] = None,
    shipped_paths: Sequence[str] = (),
    notes: PackageNotes = PackageNotes(),
    originals: Optional[Mapping[str, bytes]] = None,
    target_game: Optional[Mapping[str, object]] = None,
) -> List[PackageResult]:
    """Emit every manager layout from one plan — the point of the operation model."""

    targets = package_destinations(metadata, out_root=out_root, managers=managers)
    # Detect a collision in any layout before publishing the first one.
    for target in targets:
        _validate_destination(target, replace_existing=replace_existing)
    results: List[PackageResult] = []
    for manager, target in zip(managers, targets):
        results.append(
            build_package(
                manager,
                plan,
                files,
                metadata,
                out_root=target,
                baseline=baseline,
                created_utc=created_utc,
                write_readme=write_readme,
                scope=scope,
                manifest=manifest,
                replace_existing=replace_existing,
                keep_backup=keep_backup,
                managed_folder=managed_folder,
                base_for=base_for,
                manifest_json_extra=manifest_json_extra,
                shipped_paths=shipped_paths,
                notes=notes,
                originals=originals,
                target_game=target_game,
            )
        )
    return results


def _extend_manifest_json(staging: Path, extra: Mapping[str, object]) -> None:
    """Add `extra`'s entries to the staged `manifest.json`; never replaces the package's own keys."""

    import json

    target = staging / "manifest.json"
    try:
        manifest = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PackagingError(f"The package has no readable manifest.json to record the chart edits in: {exc}")
    if not isinstance(manifest, dict):
        raise PackagingError("The package's manifest.json is not an object")
    clash = sorted(key for key in extra if key in manifest and manifest[key] != extra[key])
    if clash:
        raise PackagingError("manifest.json already has " + ", ".join(clash))
    manifest.update(dict(extra))
    target.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ── packaging selected operations ────────────────────────────────────


#: What `build_for_operations` was asked to package.
SELECTION_LATEST = "latest"
SELECTION_SELECTED = "selected"
SELECTION_ALL = "all"


def operation_ids_for(session, mode: str, chosen: Sequence[str] = ()) -> List[str]:
    """Which operation ids a selection mode means.

    `latest` is the default and the only one that needs no confirmation: it is the operation
    the user has just accepted, and nothing else.
    """

    operations = session.operations()
    if mode == SELECTION_ALL:
        return [op.operation_id for op in operations]
    if mode == SELECTION_SELECTED:
        wanted = set(chosen)
        return [op.operation_id for op in operations if op.operation_id in wanted]
    return [operations[-1].operation_id] if operations else []


def build_for_operations(
    session,
    operation_ids: Sequence[str],
    metadata: PackageMetadata,
    *,
    out_root: Path,
    baseline=None,
    created_utc: Optional[str] = None,
    managers: Sequence[str] = ("CDUMM", "DMM"),
    units: Optional[Mapping[str, object]] = None,
    shared_socket_users: Optional[Mapping[str, Sequence[str]]] = None,
    replacements: Sequence[object] = (),
    accept_warnings: bool = False,
    replace_existing: bool = False,
    extra_files: Optional[Mapping[str, bytes]] = None,
    keep_backup: bool = True,
    managed_folder: bool = False,
    file_transforms: Optional[Mapping[str, object]] = None,
    manifest_json_extra: Optional[Mapping[str, object]] = None,
    notes: PackageNotes = PackageNotes(),
    originals: Optional[Mapping[str, bytes]] = None,
    target_game: Optional[Mapping[str, object]] = None,
) -> Tuple[List[PackageResult], object]:
    """Package exactly these operations, replayed onto vanilla, or refuse and say why.

    This replaces calling the builder with the global session preview. The isolated replay is
    what makes an earlier experiment unable to reach the package; the preflight is what proves
    it, and what stops an in-scope change that is nonetheless unsafe — a shared socket edited
    in place, a case row left behind, an animation family that is not this weapon's.

    Returns `(results, preflight)`. `results` is empty when the preflight blocked.

    `extra_files` are whole files edited outside the operation history -- Driven bones and
    Rig behaviour -- written into the same package. They may not touch a file an operation
    writes; two writers to one file would need a merge nobody has reviewed.

    `file_transforms` (path -> an object with `apply(bytes | None) -> bytes`, such as
    `motion_mod_compose.ChartTransform`) are applied after the replay: to the bytes an
    operation wrote for that path, else to the transform's own shipped bytes. Chart edits
    from Moves & Speed compose with a carry hand-off retime on the same `.paac` this way.
    `notes` describes them in the README, which is otherwise written from the operations.
    """

    from .preflight import operation_manifest, run_preflight

    wanted = list(dict.fromkeys(operation_ids))
    if not wanted:
        raise PackagingError("No operation selected, so there is nothing to package")

    verdict = run_preflight(
        session,
        wanted,
        units=units,
        shared_socket_users=shared_socket_users,
        replacements=replacements,
    )
    if verdict.blocked:
        return [], verdict
    if verdict.needs_confirmation and not accept_warnings:
        return [], verdict

    isolated = session.isolated_session(wanted)
    files = isolated.preview()
    extra = dict(extra_files or {})
    files_by_lower = {path.lower(): path for path in files}
    overlap = sorted({files_by_lower[path.lower()] for path in extra if path.lower() in files_by_lower})
    if overlap:
        raise PackagingError(
            "Two kinds of change edit the same file, so they cannot share one mod: "
            + ", ".join(overlap)
        )
    files = {**files, **extra}
    files_by_lower.update({path.lower(): path for path in extra})
    transforms = dict(file_transforms or {})
    extra_lower = {path.lower() for path in extra}
    clash = sorted(path for path in transforms if path.lower() in extra_lower)
    if clash:
        raise PackagingError(
            "Two kinds of change edit the same file, so they cannot share one mod: " + ", ".join(clash))
    for path, transform in transforms.items():
        canonical = files_by_lower.get(path.lower(), path)
        files[canonical] = transform.apply(files.get(canonical))
    if not files:
        raise PackagingError(
            "The selected operation changes no file, so there is nothing to package"
        )
    baseline_read = _baseline_reader(baseline)

    def base_for(path: str) -> Optional[bytes]:
        # The replay's own vanilla first: it is what the edits were made on.
        data = isolated.original_bytes(path)
        if data is None and baseline_read is not None:
            data = baseline_read(path)
        return data

    plan = isolated.to_plan(metadata.name or "operation")
    selected = [op for op in session.operations() if op.operation_id in set(wanted)]
    manifest = operation_manifest(selected, verdict.summary, units=units)
    from .prepared_move import digest
    manifest["payload_paths"] = sorted(files)
    manifest["payload_sha256"] = {path: digest(data) for path, data in sorted(files.items())}
    if extra:
        manifest["other_edited_files"] = sorted(extra)
    if transforms:
        manifest["chart_edited_files"] = sorted(transforms)

    shipped = tuple(dict.fromkeys((
        *transforms,
        *extra,
        *(path for path in files if isolated.original_bytes(path) is not None),
    )))
    results = build_all(
        plan,
        files,
        metadata,
        out_root=Path(out_root),
        baseline=baseline,
        created_utc=created_utc,
        managers=managers,
        scope=verdict.summary,
        manifest=manifest,
        replace_existing=replace_existing,
        keep_backup=keep_backup,
        managed_folder=managed_folder,
        base_for=base_for,
        manifest_json_extra=manifest_json_extra,
        shipped_paths=shipped,
        notes=notes,
        originals=originals,
        target_game=target_game,
    )
    return results, verdict
