"""Builds Audio & Voiceover and gives it Browse Archives' entries and loose-mod writer."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

TOOL_KEY = "audio_studio"
WWISE_CONSOLE_SETTING = "audio_studio/wwise_console_path"


class ArchiveAudioStudioActionsMixin:
    """Open in Audio Studio, and the host callbacks the studio writes through."""

    def create_audio_studio_workspace(self):
        from cdmw.domain.workspace import workspace_paths
        from cdmw.services.audio_studio_service import AudioArchiveFiles
        from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

        try:
            cache_dir = Path(workspace_paths(self.shell.settings_file_path.parent)["archive_cache_root"]) / "audio_audition"
        except (KeyError, OSError, TypeError, ValueError, AttributeError):
            cache_dir = None
        host = AudioStudioHost(
            entries_by_normalized_path=lambda: getattr(self, "archive_entries_by_normalized_path", None) or {},
            write_bank_plan=self._write_audio_studio_bank_plan,
            open_translation=self._open_audio_studio_translation,
            status=lambda message, error=False: self.shell.set_status_message(message, error=error),
            cache_dir=cache_dir,
            dmm_selected_language=self._audio_studio_dmm_language,
            ui_language=lambda: str(self._audio_studio_settings().value("appearance/language", "") or ""),
            wwise_console_path=self._audio_studio_wwise_console_path,
            write_loose_files=self._write_audio_studio_files,
            archive_entries=lambda: tuple(getattr(self, "archive_entries", ()) or ()),
            save_wwise_console_path=self._save_audio_studio_wwise_console_path,
            game_root=self._audio_studio_game_root,
            archive_files=lambda: AudioArchiveFiles.capture(self),
        )
        workspace = AudioStudioWorkspace(host)
        workspace.setObjectName(TOOL_KEY)
        self._audio_studio_workspace = workspace
        return workspace

    def _audio_studio_game_root(self) -> str:
        edit = getattr(self, "archive_package_root_edit", None)
        if edit is not None and hasattr(edit, "text"):
            return str(edit.text() or "").strip()
        return ""

    def _audio_studio_mapping(self):
        mapping = getattr(self, "archive_entries_by_normalized_path", None) or {}
        if mapping:
            return mapping
        workspace = getattr(self, "_audio_studio_workspace", None)
        if workspace is not None and hasattr(workspace, "current_entries_mapping"):
            return workspace.current_entries_mapping() or {}
        return {}

    def _audio_studio_entries(self) -> tuple:
        entries = tuple(getattr(self, "archive_entries", ()) or ())
        if entries:
            return entries
        workspace = getattr(self, "_audio_studio_workspace", None)
        if workspace is not None and hasattr(workspace, "current_archive_entries"):
            return tuple(workspace.current_archive_entries() or ())
        return ()

    def _open_audio_studio(self, path: str = "") -> None:
        """Shows Audio & Voiceover, on `path` (a `.bnk`, `.wem` or `.pasound`) when one is given."""

        shell = self.shell
        container = getattr(shell, "audio_studio_tab", None)
        activate = getattr(shell, "_activate_tool_key", None)
        if container is None or not callable(activate):
            return
        activate(TOOL_KEY)
        if not path:
            return
        when_created = getattr(container, "when_created", None)
        if callable(when_created):
            when_created(lambda workspace: workspace.open_path(path))
        else:
            container.open_path(path)

    def _open_current_archive_audio_studio(self) -> None:
        entry = self._current_archive_entry()
        self._open_audio_studio(entry.path if entry is not None else "")

    def _audio_studio_entry(self, path: str):
        from cdmw.services.audio_studio_service import (
            active_entry,
            lookup_from_browser_mapping,
        )

        return active_entry(lookup_from_browser_mapping(self._audio_studio_mapping()), path)

    def _write_audio_studio_bank_plan(self, path: str, plan, description: Sequence[str]) -> None:
        """Writes a bank edit plan from the studio as a DMM loose mod, like Edit Sound Bank does."""

        from cdmw.services.archive_mutation_service import ArchivePatchRequest
        from cdmw.domain.audio.bus_mixer import INIT_BANK_PATH
        from cdmw.services.archive_workflow_service import apply_sound_bank_edits

        entry = self._audio_studio_entry(path)
        if entry is None:
            self.shell.set_status_message(f"The archives hold no {path}.", error=True)
            return
        archive_entries = self._audio_studio_entries()

        def _requests(log, stop_event, notes):
            for line in description:
                log(line)
            data, changes = apply_sound_bank_edits(entry, plan, archive_entries, stop_event=stop_event, on_log=log)
            for change in changes:
                log(change)
            notes.append(f"{len(changes):,} change(s) written to {entry.basename}.")
            return [ArchivePatchRequest(entry=entry, payload_data=data)]

        volumes = path.casefold() == INIT_BANK_PATH.casefold()
        self._write_audio_loose_mod(entry, _requests, title="Sound volumes" if volumes else "")

    def _write_audio_studio_files(self, build: Callable, *, label_path: str) -> None:
        """Writes prepared replacements as one DMM loose mod.

        `build(log, stop_event, notes)` runs on the export worker and returns `(archive path, bytes)`
        pairs; each path must be an archive entry, which the replacement takes the place of.
        """

        from cdmw.services.archive_mutation_service import ArchivePatchRequest

        label_entry = self._audio_studio_entry(label_path)
        if label_entry is None:
            self.shell.set_status_message(f"The archives hold no {label_path}.", error=True)
            return

        def _requests(log, stop_event, notes):
            requests = []
            for path, data in build(log, stop_event, notes):
                entry = self._audio_studio_entry(path)
                if entry is None:
                    raise ValueError(f"The archives hold no {path}.")
                requests.append(ArchivePatchRequest(entry=entry, payload_data=data))
            return requests

        self._write_audio_loose_mod(label_entry, _requests, title="Replaced sounds")

    def _open_audio_studio_translation(self, language: str, key: str) -> None:
        """Edit Translations on a subtitle: its language picked and the key in the search box once loaded."""

        shell = self.shell
        activate = getattr(shell, "_activate_tool_key", None)
        if callable(activate):
            activate("translation_studio")
        container = getattr(shell, "translation_studio_tab", None)

        def _focus(tab) -> None:
            focus_fn = getattr(tab, "focus_entry", None)
            if callable(focus_fn):
                focus_fn(language, key)
                shell.set_status_message(f"Opening {key} ({language or 'eng'}) in Edit Translations...")
                return
            languages = getattr(tab, "language_box", None)
            search = getattr(tab, "search_box", None)
            if languages is not None and language and languages.findData(language) >= 0:
                languages.setCurrentIndex(languages.findData(language))
            if search is not None and search.isEnabled():
                search.setText(key)
                shell.set_status_message(f"Edit Translations shows {key}.")
            else:
                shell.set_status_message(f"Load {language or 'the language'} in Edit Translations, then search for {key}.")

        when_created = getattr(container, "when_created", None)
        if callable(when_created):
            when_created(_focus)

    def _audio_studio_settings(self):
        from PySide6.QtCore import QSettings

        return QSettings(str(self.shell.settings_file_path), QSettings.Format.IniFormat)

    def _audio_studio_dmm_language(self) -> str:
        from cdmw.services.audio_studio_service import dmm_selected_language
        from cdmw.services.dmm_send import DMM_FOLDER_SETTING, find_dmm

        install = find_dmm(str(self._audio_studio_settings().value(DMM_FOLDER_SETTING, "") or ""))
        return dmm_selected_language(install) if install is not None else ""

    def _audio_studio_wwise_console_path(self) -> str:
        return str(self._audio_studio_settings().value(WWISE_CONSOLE_SETTING, "") or "")

    def _save_audio_studio_wwise_console_path(self, path: str) -> None:
        settings = self._audio_studio_settings()
        settings.setValue(WWISE_CONSOLE_SETTING, str(path or ""))
        settings.sync()


__all__ = ["TOOL_KEY", "WWISE_CONSOLE_SETTING", "ArchiveAudioStudioActionsMixin"]
