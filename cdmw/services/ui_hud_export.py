"""Build, export, reopen and rebase UI & HUD Studio mods (DMM loose-file mods only).

`build_hud_files` turns a `HudRecipe` into finished game files: every CSS delta is
applied to the *current* shipped stylesheet (`cdmw.core.ui_css_patch`, which verifies
each patched file), each font or cursor replacement is read from its local file,
checked against its recorded SHA-256 and parsed as a font or animated cursor. Layout
(`.uibinary`) edits are refused until the layout format is decoded.

`export_hud_mod` writes those files under their exact game paths in a DMM loose mod
folder (``<mod>/ui/xml/...css``) with ``manifest.json`` (holding the recipe under
``ui_hud_edits`` plus the SHA-256 of every game file it was built from), ``modinfo.json``
and a README. The folder is staged beside its target in an ordinarily created folder
(so it inherits the destination's permissions), read back, and published atomically.
A folder this studio did not write is never replaced. The game archives and DMM's own
files are only read.

`read_hud_mod` reopens such a mod; `rebase_hud_mod` rebuilds it on the current game
files and reports each selector a game patch removed or renamed.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import uuid
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Mapping, Optional

from cdmw.core.ui_css_patch import UiCssError, apply_css_edits, group_by_file, sha256
from cdmw.domain.ui_hud.css_delta import ApplyOutcome, ApplyReport, CssEdit, normalize_game_path
from cdmw.domain.ui_hud.recipe import MANIFEST_KEY, FileReplacement, HudRecipe, RecipeError

__all__ = [
    "GENERATOR",
    "HudBuild",
    "HudExportError",
    "HudExportResult",
    "RebaseReport",
    "build_hud_files",
    "draft_path",
    "export_hud_mod",
    "is_hud_mod",
    "load_draft",
    "mod_destination",
    "read_hud_mod",
    "rebase_hud_mod",
    "recipe_from_loose_mod",
    "save_draft",
    "zip_hud_mod",
]

GENERATOR = "CDMW UI & HUD Editor"
LEGACY_GENERATORS = frozenset({"CDMW UI & HUD Studio", "CDMW UI & HUD Editor"})
MAX_TITLE = 120
MAX_REPLACEMENT_BYTES = 64 * 1024 * 1024
_EXPERIMENTAL_NOTE = ("Made with CDMW's UI & HUD Editor (experimental). These edits have not been confirmed "
                      "in game; disable the mod in DMM to undo them. The game's own files were only read.")


class HudExportError(ValueError):
    """The recipe cannot be built or written as asked."""


@dataclass(slots=True)
class HudBuild:
    files: dict[str, bytes] = field(default_factory=dict)
    base: dict[str, str] = field(default_factory=dict)
    reports: dict[str, ApplyReport] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def missing(self) -> list[ApplyOutcome]:
        return [outcome for report in self.reports.values() for outcome in report.missing]


class _Reader:
    """What `build_hud_files` needs of an index: `read(path)` and `has(path)`."""

    def read(self, path: str) -> bytes:  # pragma: no cover - protocol
        raise NotImplementedError

    def has(self, path: str) -> bool:  # pragma: no cover - protocol
        raise NotImplementedError


def _check_stop(stop_event: Optional[threading.Event]) -> None:
    if stop_event is not None and stop_event.is_set():
        raise HudExportError("The export was cancelled.")


def read_replacement(item: FileReplacement) -> bytes:
    from cdmw.core.archive_ui_resource_preview import UiResourceError, read_animated_cursor, read_font_info

    source = Path(item.source)
    try:
        if not source.is_file() or source.stat().st_size > MAX_REPLACEMENT_BYTES:
            raise HudExportError(f"{item.target}: the replacement file {source} is missing or too large.")
        data = source.read_bytes()
    except OSError as exc:
        raise HudExportError(f"{item.target}: {source} cannot be read ({exc}).") from exc
    if item.sha256 and hashlib.sha256(data).hexdigest() != item.sha256:
        raise HudExportError(f"{item.target}: {source.name} changed since it was added. Add it again.")
    try:
        if item.kind == "font":
            read_font_info(data)
        else:
            read_animated_cursor(data)
    except (UiResourceError, ValueError) as exc:
        raise HudExportError(f"{item.target}: {source.name} is not a valid {item.kind} ({exc}).") from exc
    return data


def build_hud_files(
    recipe: HudRecipe,
    index,
    *,
    stop_event: Optional[threading.Event] = None,
    dom_builder: Optional[Callable[[HudRecipe, object], Mapping[str, bytes]]] = None,
    sync_html_style: bool = False,
) -> HudBuild:
    """Every game file the recipe changes, built on the files `index` reads now."""

    from cdmw.domain.ui_hud.css_delta import inline_style_layout_path, is_inline_style_path

    if recipe.empty:
        raise HudExportError("The recipe has no edits yet.")
    build = HudBuild()
    inline_style_by_layout: dict[str, list[CssEdit]] = {}
    for path, edits in group_by_file(recipe.css).items():
        _check_stop(stop_event)
        if is_inline_style_path(path):
            layout_path = inline_style_layout_path(path)
            inline_style_by_layout.setdefault(layout_path, []).extend(edits)
            continue
        if not index.has(path):
            raise HudExportError(f"{path} is not in the game archives.")
        vanilla = index.read(path)
        try:
            patched, report = apply_css_edits(vanilla, edits)
        except UiCssError as exc:
            raise HudExportError(f"{path}: {exc}") from exc
        build.base[path] = sha256(vanilla)
        build.reports[path] = report
        if patched == vanilla:
            build.warnings.append(f"{path}: the edits leave the shipped file unchanged, so it is not exported.")
            continue
        build.files[path] = patched
    for item in recipe.replacements:
        _check_stop(stop_event)
        if not index.has(item.target):
            raise HudExportError(f"{item.target} is not in the game archives.")
        data = read_replacement(item)
        shipped = index.read(item.target)
        build.base[item.target] = sha256(shipped)
        if data == shipped:
            build.warnings.append(f"{item.target}: the replacement is the shipped file, so it is not exported.")
            continue
        build.files[item.target] = data
    if recipe.dom or inline_style_by_layout:
        if dom_builder is not None and not inline_style_by_layout:
            for path, data in dom_builder(recipe, index).items():
                _check_stop(stop_event)
                build.base[path] = sha256(index.read(path))
                build.files[path] = data
        else:
            from cdmw.services.ui_hud_layout import (
                LayoutPatchError,
                companion_component_path,
                load_layout,
                patch_html_inline_style,
                patch_layout_combined,
            )

            dom_by_file: dict[str, list] = {}
            for edit in recipe.dom:
                dom_by_file.setdefault(edit.file, []).append(edit)
            all_layouts = tuple(dict.fromkeys(list(dom_by_file) + list(inline_style_by_layout)))
            for path in all_layouts:
                _check_stop(stop_event)
                if not index.has(path):
                    raise HudExportError(f"Layout edit refused: {path} is not in the game archives.")
                shipped = index.read(path)
                dom_edits = dom_by_file.get(path, ())
                style_edits = inline_style_by_layout.get(path, ())
                try:
                    patched, _outcomes, report = patch_layout_combined(shipped, dom_edits, style_edits)
                except LayoutPatchError as exc:
                    raise HudExportError(f"Layout edit refused: {path}: {exc}") from exc
                build.base[path] = sha256(shipped)
                if report is not None:
                    build.reports[f"{path}#style"] = report
                if patched == shipped:
                    build.warnings.append(f"{path}: the edits leave the shipped layout unchanged, so it is not exported.")
                    continue
                build.files[path] = patched

                comp_path = companion_component_path(path)
                if comp_path and index.has(comp_path) and comp_path not in dom_by_file and comp_path not in inline_style_by_layout:
                    comp_shipped = index.read(comp_path)
                    try:
                        comp_patched, _c_outcomes, _c_report = patch_layout_combined(comp_shipped, dom_edits, style_edits)
                    except LayoutPatchError as exc:
                        build.warnings.append(f"{comp_path}: companion layout skipped ({exc}).")
                    else:
                        if comp_patched != comp_shipped:
                            build.base[comp_path] = sha256(comp_shipped)
                            build.files[comp_path] = comp_patched

                if sync_html_style and style_edits:
                    try:
                        source_path = load_layout(shipped).source_path
                    except Exception:  # noqa: BLE001 - optional HTML sync
                        source_path = ""
                    norm_src = normalize_game_path(source_path)
                    if norm_src and not norm_src.startswith("ui/xml/"):
                        norm_src = f"ui/xml/{norm_src[3:]}" if norm_src.startswith("ui/") else f"ui/xml/{norm_src}"
                    if norm_src and index.has(norm_src):
                        html_shipped = index.read(norm_src)
                        try:
                            html_patched = patch_html_inline_style(html_shipped, style_edits)
                        except UiCssError as exc:
                            build.warnings.append(f"{norm_src}: HTML <style> sync skipped ({exc}).")
                        else:
                            if html_patched != html_shipped:
                                build.base[norm_src] = sha256(html_shipped)
                                build.files[norm_src] = html_patched
    if not build.files:
        raise HudExportError("Nothing to export: every edit leaves the game's files as shipped.")
    return build


@dataclass(frozen=True, slots=True)
class HudExportResult:
    folder: Path
    replaced: bool
    title: str
    files: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    zip_path: Optional[Path] = None


def _read_manifest(folder: Path) -> Optional[dict]:
    path = Path(folder) / "manifest.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            return None
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def is_hud_mod(folder: Path | str) -> bool:
    manifest = _read_manifest(Path(folder))
    return bool(manifest) and manifest.get("generator") in LEGACY_GENERATORS


def mod_destination(parent: Path | str, title: str) -> tuple[Path, bool]:
    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    title = str(title or "").strip()
    if not title or len(title) > MAX_TITLE:
        raise HudExportError(f"Name the mod (at most {MAX_TITLE} characters).")
    folder = Path(parent) / sanitize_mod_package_folder_name(title)
    if not folder.exists():
        return folder, False
    if is_hud_mod(folder):
        return folder, True
    raise HudExportError(f"A folder named {folder.name} already exists and the UI & HUD Editor did not write it. "
                         "Choose another mod name.")


def _describe(recipe: HudRecipe, build: HudBuild) -> str:
    parts = []
    if recipe.css:
        parts.append(f"{len(recipe.css)} stylesheet change(s)")
    if recipe.replacements:
        parts.append(f"{len(recipe.replacements)} font or cursor replacement(s)")
    if recipe.dom:
        parts.append(f"{len(recipe.dom)} layout change(s)")
    return "UI & HUD edits: " + ", ".join(parts) + f" across {len(build.files)} game file(s)."


def export_hud_mod(
    recipe: HudRecipe,
    build: HudBuild,
    *,
    parent: Path | str,
    title: str,
    author: str = "",
    version: str = "1.0",
    description: str = "",
    zip_copy: bool = False,
    stop_event: Optional[threading.Event] = None,
    validate_output: Optional[Callable[[Path], None]] = None,
) -> HudExportResult:
    """Write `build` as the DMM loose mod `title` under `parent` (replacing only our own)."""

    from cdmw.core.atomic_file import atomic_publish_directory
    from cdmw.core.protected_roots import check_writable

    if not build.files:
        raise HudExportError("Nothing to export.")
    parent = Path(parent)
    folder, replaced = mod_destination(parent, title)
    check_writable(folder)
    parent.mkdir(parents=True, exist_ok=True)
    title = str(title).strip()
    description = str(description or "").strip() or _describe(recipe, build)
    stored = replace(recipe, title=title, description=description, base=dict(build.base))
    stage = parent / f".cdmw-hud-{uuid.uuid4().hex[:12]}"
    stage.mkdir()  # an ordinary folder inherits the destination's permissions (not mkdtemp)
    try:
        for path, data in sorted(build.files.items()):
            _check_stop(stop_event)
            target = stage.joinpath(*normalize_game_path(path).split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for path, data in build.files.items():
            if stage.joinpath(*normalize_game_path(path).split("/")).read_bytes() != data:
                raise HudExportError(f"{path} did not read back as written.")
        manifest = {
            "format": "v1", "schema_version": 1, "kind": "loose_mod", "name": title, "title": title,
            "game": "Crimson Desert", "version": str(version or "1.0"), "author": str(author or ""),
            "description": description, "generator": GENERATOR, "files_dir": ".", "manager_targets": ["dmm"],
            "structure": "loose", "file_count": len(build.files), "overrides": sorted(build.files),
            "experimental": True, MANIFEST_KEY: stored.to_data(),
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                            encoding="utf-8")
        (stage / "modinfo.json").write_text(json.dumps(
            {"name": title, "title": title, "version": str(version or "1.0"), "author": str(author or ""),
             "description": description}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        lines = [f"  {path}" for path in sorted(build.files)]
        (stage / "README.txt").write_text(
            f"{title}\n\n{description}\n\nFiles:\n" + "\n".join(lines) + f"\n\n{_EXPERIMENTAL_NOTE}\n",
            encoding="utf-8")
        _check_stop(stop_event)
        mod_destination(parent, title)  # still ours (or still absent) just before the swap
        if validate_output is not None:
            validate_output(folder)
            _check_stop(stop_event)
        atomic_publish_directory(stage, folder, replace_existing=True)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    zip_path = zip_hud_mod(folder) if zip_copy else None
    return HudExportResult(folder, replaced, title, tuple(sorted(build.files)), tuple(build.warnings), zip_path)


def zip_hud_mod(folder: Path | str, target: Optional[Path | str] = None) -> Path:
    """A ZIP beside the folder holding the mod folder itself (one DMM card)."""

    from cdmw.core.atomic_file import atomic_binary_writer

    folder = Path(folder)
    target = Path(target) if target is not None else folder.with_suffix(".zip")
    with atomic_binary_writer(target) as handle:
        with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    archive.write(path, (Path(folder.name) / path.relative_to(folder)).as_posix())
    return target


def read_hud_mod(folder: Path | str) -> HudRecipe:
    manifest = _read_manifest(Path(folder))
    if not manifest or manifest.get("generator") not in LEGACY_GENERATORS:
        raise HudExportError(f"{Path(folder).name} was not written by the UI & HUD Editor.")
    try:
        recipe = HudRecipe.from_data(manifest.get(MANIFEST_KEY))
    except RecipeError as exc:
        raise HudExportError(f"{Path(folder).name}: {exc}") from exc
    return replace(recipe, title=str(manifest.get("title") or recipe.title))


def recipe_from_loose_mod(folder: Path | str, index) -> HudRecipe:
    """Another mod's loose stylesheets as CSS edits against the current game files."""

    from cdmw.core.ui_css_patch import diff_css
    from cdmw.services.dmm_mount_overlaps import infer_game_path

    folder = Path(folder)
    edits: list[CssEdit] = []
    for path in sorted(folder.rglob("*.css")):
        game_path = infer_game_path(path.relative_to(folder).parts)
        if not game_path or not index.has(game_path):
            continue
        try:
            edits.extend(diff_css(game_path, index.read(game_path), path.read_bytes()))
        except (UiCssError, OSError) as exc:
            raise HudExportError(f"{path.name}: {exc}") from exc
    if not edits:
        raise HudExportError(f"{folder.name} holds no stylesheet changes CDMW can read.")
    return HudRecipe(css=tuple(edits), title=folder.name)


@dataclass(slots=True)
class RebaseReport:
    build: HudBuild
    patched_files: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = []
        if self.patched_files:
            out.append(f"{len(self.patched_files)} game file(s) changed since the mod was built:")
            out.extend(f"  {path}" for path in self.patched_files)
        else:
            out.append("No game file the mod changes was patched since it was built.")
        out.extend(self.problems)
        return out


def rebase_hud_mod(recipe: HudRecipe, index, *, stop_event: Optional[threading.Event] = None,
                   dom_builder=None) -> RebaseReport:
    """Rebuild `recipe` on the files `index` reads now and say what a patch broke."""

    build = build_hud_files(recipe, index, stop_event=stop_event, dom_builder=dom_builder)
    report = RebaseReport(build)
    for path, digest in sorted(build.base.items()):
        old = recipe.base.get(path)
        if old and old != digest:
            report.patched_files.append(path)
    for outcome in build.missing:
        report.problems.append(f"{outcome.edit.describe()}: {outcome.note}")
    return report


# --------------------------------------------------------------------------- drafts


def draft_path() -> Path:
    from cdmw.app.app_folder import workspace_folder

    return workspace_folder() / "ui_hud_studio" / "draft.json"


def save_draft(recipe: HudRecipe, path: Optional[Path] = None) -> Path:
    from cdmw.core.atomic_file import atomic_write_text

    path = Path(path) if path is not None else draft_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if recipe.empty and not recipe.tweaks:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return path
    atomic_write_text(path, recipe.to_json())
    return path


def load_draft(path: Optional[Path] = None) -> Optional[HudRecipe]:
    path = Path(path) if path is not None else draft_path()
    try:
        if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
            return None
        return HudRecipe.from_json(path.read_text(encoding="utf-8"))
    except (OSError, RecipeError):
        return None
