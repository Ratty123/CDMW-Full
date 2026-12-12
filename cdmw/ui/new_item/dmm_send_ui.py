"""Finding DMM's mods folder for Send to DMM, shared by Create New Item and Mod Management."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QFileDialog, QMessageBox

from cdmw.services.dmm_send import DMM_FOLDER_SETTING, dmm_mods_folder, find_dmm
from cdmw.services.settings_service import resolve_settings_file_path
from cdmw.ui.widgets import request_settings_sync


def preferred_dmm_destination(settings: QSettings | None = None) -> tuple[Path, Path] | None:
    """Resolve the installation and its configured mods folder without showing a dialog.

    A missing saved installation needs a new choice. Discovering another installation
    automatically in that case could send a mod to the wrong library.
    """
    settings = settings if settings is not None else QSettings(str(resolve_settings_file_path()), QSettings.Format.IniFormat)
    saved = str(settings.value(DMM_FOLDER_SETTING, "") or "").strip()
    install = Path(saved) if saved else find_dmm()
    try:
        return (install, dmm_mods_folder(install)) if install is not None else None
    except (OSError, ValueError):
        return None


def choose_dmm_destination(parent, settings: QSettings | None = None) -> tuple[Path, Path] | None:
    """Return and remember a usable (installation, mods folder), asking when necessary."""
    settings = settings if settings is not None else QSettings(str(resolve_settings_file_path()), QSettings.Format.IniFormat)
    destination = preferred_dmm_destination(settings)
    if destination is None:
        chosen = QFileDialog.getExistingDirectory(parent, "Choose DMM's folder (the one that contains DMM.exe)")
        if not chosen:
            return None
        install = Path(chosen)
        try:
            destination = install, dmm_mods_folder(install)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(parent, "Send to DMM", str(exc))
            return None
    settings.setValue(DMM_FOLDER_SETTING, str(destination[0]))
    request_settings_sync(settings)
    return destination


def choose_dmm_mods_folder(parent, settings: QSettings | None = None):
    """Return the chosen mods directory, or None when selection failed or was cancelled."""
    destination = choose_dmm_destination(parent, settings)
    return destination[1] if destination is not None else None
