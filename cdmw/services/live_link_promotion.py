"""Promote Live Edits to a CDMW Draft or Mod (Live Link, slice 3).

Three conversions, all into CDMW's own folders and never into the game folder:

- :func:`promote_to_draft` keeps Live Edit's live edits of an item as a
  ``live_link_promotion.json`` record (:mod:`cdmw.domain.live_link.promotion`). When a
  Mesh Editor draft of the same model exists, the record goes into that draft's folder, so
  it travels with it (Duplicate copies it, Delete removes it); otherwise into
  ``<drafts>/live-link-promotions/``.
- :func:`promote_preview_to_mod` turns the last preview CDMW staged for Live Edit (a loose
  mod: ``manifest.json`` with a ``files`` folder, the DMM layout) into a mod folder under the
  CDMW workspace and lists it in Drafts & Mods, from where Send to DMM takes it.
- Create New Item starts from the item's key; the shell routes that (:mod:`cdmw.ui.live_link.routing`).

Live Edit's own standalone export is not involved and is not changed. Plain blocking I/O:
call these on a worker thread.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from cdmw.domain.live_link.promotion import PromotionRecord, parse_document

RECORD_NAME = "live_link_promotion.json"
PROMOTIONS_DIRNAME = "live-link-promotions"
PROMOTED_MODS_DIRNAME = "live-link-mods"
MAX_PROMOTED_MOD_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PromotionResult:
    path: Path
    message: str
    listed: bool = False


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").casefold()).strip("-")
    return slug[:48] or "item"


def _draft_for(draft_root: Path, archive_path: str) -> Path | None:
    """The newest Mesh Editor draft folder of this model, if any."""

    from cdmw.services.mesh_saved_work_service import WORKSPACE_MANIFEST_NAME, read_draft_manifest

    wanted = str(archive_path or "").replace("\\", "/").strip("/").casefold()
    if not wanted or not draft_root.is_dir():
        return None
    best: tuple[float, Path] | None = None
    for entry in os.scandir(draft_root):
        if not entry.is_dir(follow_symlinks=False):
            continue
        manifest = read_draft_manifest(Path(entry.path) / WORKSPACE_MANIFEST_NAME)
        if not manifest or str(manifest.get("source_archive_path", "")).replace("\\", "/").strip("/").casefold() != wanted:
            continue
        stamp = float(manifest.get("updated_at", 0) or 0)
        if best is None or stamp > best[0]:
            best = (stamp, Path(entry.path))
    return best[1] if best else None


def promote_to_draft(record: PromotionRecord, draft_root: Path | str) -> PromotionResult:
    """Keep ``record`` with the item's Mesh Editor draft, or as a promotion of its own."""

    from cdmw.core.atomic_file import atomic_write_text

    root = Path(draft_root).expanduser().resolve()
    draft = _draft_for(root, record.item.get("archive_path", ""))
    if draft is not None:
        target = draft / RECORD_NAME
        atomic_write_text(target, record.dumps())
        return PromotionResult(target, f"Kept {record.label}'s live edits with its Mesh Editor draft {draft.name}.", True)
    folder = root / PROMOTIONS_DIRNAME / f"{_slug(record.item.get('name') or record.item.get('item_key'))}-" \
                                         f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / RECORD_NAME
    atomic_write_text(target, record.dumps())
    return PromotionResult(target, f"Kept {record.label}'s live edits in {folder}.")


def read_promotion(path: Path | str) -> PromotionRecord:
    return parse_document(Path(path).read_bytes())


def _staged_mod_folder(staged_path: str) -> Path:
    path = Path(staged_path)
    folder = path.parent if path.name.casefold() == "manifest.json" else None
    if folder is None or not (folder / "files").is_dir():
        raise ValueError("The last preview was a model file, not a mod; only a staged mod (a painted material or a "
                         "texture) becomes a CDMW mod.")
    return folder


def promote_preview_to_mod(staged_path: str, *, output_root: Path | str, draft_root: Path | str | None,
                           title: str) -> PromotionResult:
    """Copy the staged preview mod into CDMW's workspace as a mod folder and list it in Drafts & Mods."""

    from cdmw.core.atomic_file import atomic_write_text
    from cdmw.services.live_link_service import escapes

    source = _staged_mod_folder(staged_path)
    if escapes(source.parent, source) or escapes(source, source / "files"):
        raise PermissionError("The staged preview lies behind a link; CDMW does not copy it.")
    total = 0
    files = []
    for path in sorted((source / "files").rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise PermissionError("The staged preview holds a link; CDMW does not copy it.")
        if path.is_file():
            total += path.stat().st_size
            if total > MAX_PROMOTED_MOD_BYTES:
                raise ValueError("The staged preview is larger than CDMW promotes.")
            files.append(path)
    if not files:
        raise ValueError("The staged preview holds no file.")
    root = Path(output_root).expanduser().resolve()
    folder = root / f"{_slug(title)}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    partial = folder.with_name(folder.name + ".partial")
    partial.mkdir(parents=True)
    try:
        for path in files:
            target = partial / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        manifest = {"id": _slug(title), "title": title, "author": "CDMW", "version": "1.0.0", "files_dir": "files",
                    "description": "Promoted from a Crimson Live Edit preview (Live Link)."}
        atomic_write_text(partial / "manifest.json", json.dumps(manifest, indent=2))
        os.replace(partial, folder)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    listed = False
    message = f"The previewed mod is in {folder}."
    has_model = any(path.suffix.casefold() in (".pac", ".pac_xml") for path in files)
    if draft_root is not None and has_model:
        from cdmw.services.mesh_saved_work_service import add_built_mod_folder

        try:
            add_built_mod_folder(draft_root, folder / "files")
            listed = True
            message += " It is listed in Drafts & Mods, where Send to DMM takes it."
        except ValueError as exc:
            message += f" It could not be listed in Drafts & Mods: {exc}"
    elif not has_model:
        message += " It holds textures only, so Drafts & Mods does not list it; add the folder in DMM yourself."
    return PromotionResult(folder, message, listed)


def promoted_mods_root() -> Path:
    from cdmw.app.app_folder import workspace_folder

    return workspace_folder() / PROMOTED_MODS_DIRNAME


__all__ = ["PROMOTIONS_DIRNAME", "PromotionResult", "RECORD_NAME", "promote_preview_to_mod", "promote_to_draft",
           "promoted_mods_root", "read_promotion"]
