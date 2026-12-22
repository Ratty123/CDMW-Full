"""Turn a finished tattoo sheet into a mod that replaces one of the game's tattoos.

The game lists its barbershop tattoos in ``customizationtexturepalette.xml``: one palette
each for men's and women's bodies and faces. A sheet made in the Mesh Editor takes the
place of one listed texture, encoded with exactly that texture's size, format and mip
count, because the game keeps a copy of every texture's header outside the archive.

This replaces a tattoo; it adds none to the list. Everyone who wears the replaced tattoo
wears the new one.
"""

from __future__ import annotations

import os
import re
import shutil
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from cdmw.core.filesystem import filesystem_path
from cdmw.models import ArchiveEntry, ModPackageInfo
from cdmw.services.mesh_tattoo_layout import BODY, FACE, TATTOO_DIRNAME

PALETTE_PATH = "character/descriptors/customizationmeta/customizationtexturepalette.xml"
MEN, WOMEN = "men", "women"
#: The palettes named Player_Male_Face, Player_Male_Body, Player_Female_Face and
#: Player_Female_Body in the same folder's palette list.
_PALETTES = {(MEN, FACE): "50", (MEN, BODY): "54", (WOMEN, FACE): "100", (WOMEN, BODY): "104"}
_SHEET_RE = re.compile(rf"{TATTOO_DIRNAME}/(?:sheet|icon|design)-[0-9]{{1,9}}\.png\Z")
_PALETTE_BYTES = 16 * 1024 * 1024
KEPT_PROJECT_NAME = "project.json"
KEPT_SUFFIX = ".cdmwtattoo"


class TattooExportError(ValueError):
    """The tattoo mod cannot be made, with the reason to show."""


@dataclass(frozen=True, slots=True)
class TattooTarget:
    """One of the game's own tattoos."""

    path: str
    icon_path: str
    label: str
    #: Listed for men and for women: both wear the replaced texture.
    shared: bool = False


def who_wears(mesh_path: str) -> str:
    """The palette a character's body or head picks its tattoos from."""

    parts = [part.lower() for part in PurePosixPath(str(mesh_path or "").replace("\\", "/")).parts]
    for part in parts:
        if re.fullmatch(r"\d+_p[a-z]{2}", part):
            return WOMEN if part.endswith("w") else MEN
    name = parts[-1].removeprefix("cd_") if parts else ""
    return WOMEN if re.match(r"p[a-z]w_", name) else MEN


def _normalized(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").lower()


def _label(path: str) -> str:
    stem = PurePosixPath(path).stem
    number = re.search(r"tattoo_([0-9]+[a-z0-9_]*)\Z", stem, re.IGNORECASE)
    return f"Tattoo {number.group(1)}" if number else stem


def _palette_rows(root: ElementTree.Element, index: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for palette in root.iter("TexturePalette"):
        if palette.get("Index") != index:
            continue
        for texture in palette.iter("Texture"):
            path = _normalized(texture.get("File") or "")
            if path.endswith(".dds") and str(texture.get("ShowInGame") or "").strip().lower() != "false":
                rows.append((path, _normalized(texture.get("IconPath") or "")))
    return rows


def tattoo_targets(palette_xml: bytes, kind: str, wearer: str) -> tuple[TattooTarget, ...]:
    """The game's tattoos a sheet of ``kind`` may replace, in the barbershop's order."""

    if not palette_xml or len(palette_xml) > _PALETTE_BYTES:
        raise TattooExportError("The game's tattoo list could not be read.")
    text = palette_xml.decode("utf-8-sig", errors="replace")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise TattooExportError("The game's tattoo list could not be read.")
    text = re.sub(r"\A\s*<\?xml[^>]*\?>", "", text)
    try:
        # The game's file has several top elements.
        root = ElementTree.fromstring(f"<cdmw>{text}</cdmw>")
    except ElementTree.ParseError as exc:
        raise TattooExportError(f"The game's tattoo list could not be read: {exc}") from None
    try:
        rows = _palette_rows(root, _PALETTES[wearer, kind])
    except KeyError:
        raise TattooExportError(f"There is no tattoo list for {wearer} and {kind}.") from None
    other = {path for path, _icon in _palette_rows(root, _PALETTES[MEN if wearer == WOMEN else WOMEN, kind])}
    seen: dict[str, TattooTarget] = {}
    for path, icon in rows:
        seen.setdefault(path, TattooTarget(path, icon, _label(path), path in other))
    if not seen:
        raise TattooExportError("The game lists no tattoos to replace here.")
    return tuple(seen.values())


def sheet_file(session_root: Path, name: object) -> Path:
    """The picture the editor names in its message, which must be one it wrote itself."""

    text = str(name or "")
    if _SHEET_RE.fullmatch(text) is None:
        raise TattooExportError("The Mesh Editor named a tattoo sheet CDMW does not know.")
    path = Path(session_root).joinpath(*PurePosixPath(text).parts)
    resolved = filesystem_path(path)
    if resolved.is_symlink() or not resolved.is_file():
        raise TattooExportError("The tattoo sheet is no longer there. Build the mod again.")
    return path


def default_package_info(info: ModPackageInfo, target: TattooTarget) -> ModPackageInfo:
    title = str(info.title or "").strip() or f"Custom {target.label}"
    return replace(info, title=title, description=str(info.description or "").strip()
                   or f"Replaces the barbershop's {target.label} with a custom tattoo.")


def build_tattoo_mod(
    target: ArchiveEntry,
    sheet_png: Path,
    *,
    icon: tuple[ArchiveEntry, Path] | None = None,
    parent_root: Path,
    package_info: ModPackageInfo,
    export_options: object | None = None,
    create_no_encrypt_file: bool = True,
    on_log: Callable[[str], None] | None = None,
    stop_event=None,
    encode: Callable[..., bytes] | None = None,
):
    """Write a loose mod in which ``sheet_png`` takes the place of ``target``'s texture, and
    ``icon`` (its barbershop picture's entry and the new picture) that of its picture."""

    from cdmw.services.archive_mutation_service import ArchivePatchRequest
    from cdmw.services.archive_read_service import read_archive_entry_data
    from cdmw.services.archive_workflow_service import export_archive_payloads_to_mod_ready_loose

    if encode is None:
        from cdmw.services.mesh_hair_output import encode_dds_like as encode

    log = on_log or (lambda _message: None)
    requests = []
    for entry, picture, what in ((target, sheet_png, "tattoo"), *([(*icon, "barbershop picture")] if icon else [])):
        log(f"Encoding the {what} like the game's own: {entry.path}")
        original, _decompressed, _note = read_archive_entry_data(entry)
        try:
            payload = encode(picture, bytes(original), stop_event=stop_event)
        except ValueError as exc:
            raise TattooExportError(f"The {what} could not be encoded: {exc}") from exc
        requests.append(ArchivePatchRequest(entry=entry, payload_data=payload))
    return export_archive_payloads_to_mod_ready_loose(
        requests,
        parent_root=Path(parent_root), package_info=package_info, export_options=export_options,
        create_no_encrypt_file=create_no_encrypt_file, on_log=log)


# ----- the tattoos kept for a body ----------------------------------------------------------
def kept_project_path(folder: Path, mesh_path: str) -> Path | None:
    """Where a body's or head's tattoos are kept between openings."""

    stem = PurePosixPath(_normalized(mesh_path)).stem
    return Path(folder) / f"{stem}{KEPT_SUFFIX}" if re.fullmatch(r"[a-z0-9_\-]{1,120}", stem) else None


def _copy(source: Path, destination: Path) -> bool:
    source, destination = filesystem_path(source), filesystem_path(destination)
    if source.is_symlink() or not source.is_file():
        return False
    temporary = destination.with_name(destination.name + ".tmp")
    shutil.copyfile(source, temporary)
    os.replace(temporary, destination)
    return True


def restore_kept_project(session_root: Path, kept: Path) -> bool:
    """Put a body's kept tattoos in its new session, for the Tattoos tool to open."""

    folder = Path(session_root) / TATTOO_DIRNAME
    if not filesystem_path(folder).is_dir() or filesystem_path(folder / KEPT_PROJECT_NAME).exists():
        return False
    return _copy(kept, folder / KEPT_PROJECT_NAME)


def keep_project(session_root: Path, kept: Path) -> bool:
    """Keep a closing session's tattoos for the next time its body is opened."""

    source = Path(session_root) / TATTOO_DIRNAME / KEPT_PROJECT_NAME
    if not filesystem_path(source).is_file():
        return False
    filesystem_path(kept.parent).mkdir(parents=True, exist_ok=True)
    return _copy(source, kept)


__all__ = ["KEPT_SUFFIX", "MEN", "PALETTE_PATH", "TattooExportError", "TattooTarget", "WOMEN", "build_tattoo_mod",
           "default_package_info", "keep_project", "kept_project_path", "restore_kept_project",
           "sheet_file", "tattoo_targets", "who_wears"]
