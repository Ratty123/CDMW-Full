"""Build real DMM archive groups and verify each decoded file before staging."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.protected_roots import check_writable
from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
from cdmw.services.dmm_runtime_mount import normalized_game_path

from .publish import publish_folder


@dataclass(frozen=True)
class Plan:
    name: str
    cases: tuple[str, ...]
    look_for: str


# An outfit has only one upper-body PAC. Different edits to that PAC belong
# in separate trials. A material sidecar and a geometry edit can coexist.
PLANS = (
    Plan("A Fit and Materials", ("refit", "shader"),
         "Fitted tunic and pink belts. Check chest clearance and seams while turning."),
    Plan("B Belt and Cloth", ("blender", "cloth"),
         "Slimmer brown belt and cloth trousers. Check the belt from behind and the knees while jogging."),
    Plan("C Tunic Motion", ("jiggle",),
         "Reduced tunic movement. Repeat the same turn and sudden stop as the control."),
)
CASES = (*tuple(case for plan in PLANS for case in plan.cases), "existing")
BELTS = (
    Plan("Brown Belt", ("blender",),
         "Fitted brown waist band on Kliff's 0054 tunic. Original hairstyle and trousers."),
    Plan("Pink Belts", ("refit", "shader"),
         "Pink belts and fitted 0054 tunic. Original hairstyle and trousers."),
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inventory(folder: Path) -> dict[str, str]:
    result = {}
    for item in sorted(folder.rglob("*")):
        if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
            raise ValueError(f"Unexpected link in verification output: {item}")
        if item.is_file():
            result[item.relative_to(folder).as_posix()] = sha(item.read_bytes())
    return result


def group_files(assets: Path, cases: tuple[str, ...]) -> dict[str, tuple[str, Path]]:
    """Remove only the source archive number. Never let a case win by order."""
    files = {}
    for case in cases:
        if case not in CASES:
            raise ValueError(f"Unknown verification case: {case}")
        base = assets / case
        if not base.is_dir() or base.resolve().parent != assets.resolve():
            raise ValueError(f"Missing verification case folder: {case}")
        entries = inventory(base)
        if not entries:
            raise ValueError(f"No payloads for {case}")
        for relative in entries:
            group, _, name = relative.partition("/")
            key = normalized_game_path(name)
            if (not re.fullmatch(r"[0-9]{4}", group) or not key.startswith("character/")
                    or not key.endswith((".pac", ".pac_xml", ".dds"))
                    or not (base / relative).stat().st_size):
                raise ValueError(f"Unexpected verification payload: {relative}")
            if key in files:
                raise ValueError(f"Conflicting cases for {key}: {files[key][0]} and {case}")
            files[key] = (case, base / relative)
    return files


def read_back(folder: Path, expected: dict[str, str]) -> None:
    indices = list(folder.glob("*/0.pamt"))
    if len(indices) != 1 or (folder / "meta").exists():
        raise ValueError(f"Expected one DMM archive group without game metadata in {folder}")
    found = {}
    for entry in parse_archive_pamt(indices[0]):
        key = normalized_game_path(entry.path)
        if key in found:
            raise ValueError(f"Duplicate packaged file: {key}")
        found[key] = sha(read_archive_entry_data(entry)[0])
    if not expected or found != expected:
        raise ValueError(f"Packaged files do not match tested payloads: {folder.name}")


def build_packages(game: Path, root: Path, plans: tuple[Plan, ...], run_id: str) -> list[dict]:
    assets = root / "assets"
    groups = [(p, group_files(assets, p.cases)) for p in plans]
    by_group = {}
    for _, files in groups:
        for key, (case, file) in files.items():
            group = file.relative_to(assets / case).parts[0]
            by_group.setdefault(group, set()).add(key)
    sources = {}
    for group, keys in by_group.items():
        for entry in parse_archive_pamt(game / group / "0.pamt"):
            key = normalized_game_path(entry.path)
            if key in keys:
                if key in sources:
                    raise ValueError(f"Ambiguous source file: {key}")
                sources[key] = entry
    packages = []
    for plan, files in groups:
        title = f"CDMW Verify {plan.name} {run_id}"
        manifest = {}
        payloads = []
        changed_cases = set()
        for key, (case, file) in files.items():
            entry = sources.get(key)
            if entry is None:
                raise ValueError(f"Missing original archive file: {key}")
            data = file.read_bytes()
            original = sha(read_archive_entry_data(entry)[0])
            digest = sha(data)
            if digest != original:
                changed_cases.add(case)
            manifest[key] = {"case": case, "original": original, "sha256": digest, "size": len(data)}
            payloads.append((entry, entry.path, data))
        unchanged = set(plan.cases) - changed_cases
        if unchanged:
            raise ValueError(f"No effective change for {sorted(unchanged)}")
        folder, warnings = BlenderDirectExporter.build_dmm_mod(
            entries_payloads=payloads, output_root=root / "packages", mod_title=title, game_root=game)
        if warnings or folder.name != title:
            raise ValueError(f"Unexpected package result for {title}: {warnings}")
        read_back(folder, {key: row["sha256"] for key, row in manifest.items()})
        for name in ("manifest.json", "modinfo.json"):
            metadata = folder / name
            info = json.loads(metadata.read_text(encoding="utf-8"))
            info.update(author="CDMW", description=f"Test one Verify package at a time. {plan.look_for}")
            metadata.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        packages.append({"title": title, "cases": list(plan.cases), "look_for": plan.look_for,
                         "files": manifest, "inventory": inventory(folder)})
    return packages


def stage(root: Path, packages: list[dict], mods: Path) -> None:
    """Publish a complete new set or roll back only the folders just published."""
    check_writable(mods)
    targets = [mods / package["title"] for package in packages]
    if not targets or len(set(targets)) != len(targets):
        raise ValueError("Expected distinct package names.")
    for target in targets:
        if target.parent != mods or not target.name.startswith("CDMW Verify "):
            raise ValueError(f"Invalid test folder: {target}")
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
    # DMM scans every folder inside mods. Prepare the complete set outside it.
    check_writable(mods.parent)
    with tempfile.TemporaryDirectory(dir=mods.parent, prefix=".cdmw-stage-") as tmp:
        pending = Path(tmp)
        for package, target in zip(packages, targets):
            source = root / "packages" / target.name
            if inventory(source) != package["inventory"]:
                raise ValueError(f"Local package changed: {target.name}")
            shutil.copytree(source, pending / target.name)
            if inventory(pending / target.name) != package["inventory"]:
                raise ValueError(f"Staged package changed: {target.name}")
        published = []
        try:
            for target in targets:
                publish_folder(pending / target.name, target)
                published.append(target)
        except BaseException:
            for target in reversed(published):
                publish_folder(target, pending / target.name)
            raise
