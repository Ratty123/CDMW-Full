"""Audio & Voiceover (`audio_studio`): Voice Lines, Sounds and Volume, with Sound Banks and Sound Configs
behind Advanced, and one strip under the tabs for everything that waits to be exported.

The workspace owns one `AudioStudioTaskRunner`; every archive read, decode and index build
runs on its lanes and comes back here, where stale results were already dropped by the runner.
Writes are handed to the host (Browse Archives' loose-mod export); nothing here writes archives.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from cdmw.ui.advanced_tabs import AdvancedTabs
from cdmw.ui.audio_studio.config_page import SoundConfigPage
from cdmw.ui.audio_studio.hirc_page import HircEventsPage
from cdmw.ui.audio_studio.mixer_page import BusMixerPage
from cdmw.ui.audio_studio.replacements import ReplacementTray
from cdmw.ui.audio_studio.sounds_page import SoundsPage
from cdmw.ui.empty_states import ActionEmptyState, EmptyStateSwitch
from cdmw.ui.mesh_editor.elided_label import ElidedLabel
from cdmw.ui.page_header import PANEL_GAP, page_layout, use_page_tabs
from cdmw.workers.audio_studio_workers import AudioStudioTaskRunner

if TYPE_CHECKING:
    from cdmw.services.audio_studio_service import AudioArchiveFiles


AUDIO_NOT_SCANNED_TEXT = "Scan the game archives in Browse Archives, then play and replace their voice lines and sounds here."


class _CurrentPageTabWidget(AdvancedTabs):
    """Prevent inactive tabs from inflating the workspace height and causing outer page scroll."""

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        current = self.currentWidget()
        if current is None:
            return super().minimumSizeHint()
        hint = current.minimumSizeHint().expandedTo(current.minimumSize())
        bar_h = self.tabBar().sizeHint().height() if not self.tabBar().isHidden() else 0
        bar_w = self.tabBar().sizeHint().width() if not self.tabBar().isHidden() else 0
        return QSize(max(320, bar_w, hint.width() + 8), max(220, hint.height() + bar_h + 12))


TOOL_KEY = "audio_studio"
LANE_SCAN = "scan"
LANE_NAMES = "names"
LANE_BANK = "bank"
LANE_SOUND = "sound"
LANE_MIXER = "mixer"
LANE_CONFIGS = "configs"
LANE_AUDITION = "audition"

TAB_VOICEOVER = 0
TAB_SOUNDS = 1
TAB_MIXER = 2
TAB_HIRC = 3
TAB_CONFIGS = 4


def default_audition_cache() -> Path:
    return Path(tempfile.gettempdir()) / "cdmw-audio-audition"


@dataclass(slots=True)
class AudioStudioHost:
    """What the studio needs from the window. Every callable runs on the UI thread."""

    entries_by_normalized_path: Callable[[], Mapping]
    """Browse Archives' current `archive_entries_by_normalized_path` (empty before a scan)."""

    write_bank_plan: Callable[[str, object, tuple], None] | None = None
    """Writes a `SoundBankEditPlan` for the bank at a path as a DMM loose mod (asks for the target)."""

    open_translation: Callable[[str, str], None] | None = None
    """Opens Edit Translations on a string table and key."""

    status: Callable[[str, bool], None] | None = None
    cache_dir: Path | None = None
    dmm_selected_language: Callable[[], str] | None = None
    ui_language: Callable[[], str] | None = None
    """The language CDMW itself is shown in, for the voice language to start with."""

    wwise_console_path: Callable[[], str] | None = None
    write_loose_files: Callable[..., None] | None = None
    """`write_loose_files(build, label_path=...)`: runs `build(log, stop_event, notes)` on the export worker and
    writes the (archive path, bytes) pairs it returns as one DMM loose mod."""

    archive_entries: Callable[[], Sequence] | None = None
    """Browse Archives' flat listing (for the voice-line catalog and the banks a replacement updates)."""

    save_wwise_console_path: Callable[[str], None] | None = None
    game_root: Callable[[], str] | None = None
    """Optional getter for the configured Crimson Desert game folder when Browse runs standalone."""

    archive_files: Callable[[], AudioArchiveFiles] | None = None
    """The loaded archives, whose sound files the studio lists on its worker."""


class AudioStudioWorkspace(QWidget):
    def __init__(self, host: AudioStudioHost, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(TOOL_KEY)
        self.host = host
        self.cache_dir = Path(host.cache_dir) if host.cache_dir is not None else default_audition_cache()
        self.runner = AudioStudioTaskRunner(self)
        self.runner.succeeded.connect(self._succeeded)
        self.runner.failed.connect(self._failed)
        self.names = None
        self.bank_choices = ()
        self._audition_page = None
        self._scanned_mapping: dict[str, tuple[object, ...]] = {}
        self._scanned_entries: tuple[object, ...] = ()
        self._listed_files: AudioArchiveFiles | None = None
        self._loaded_once = False
        self._names_done = False
        self._scan_found_nothing = False
        self._mixer_loaded = False
        self._configs_loaded = False
        self._pending_open = ""

        layout = page_layout(self)
        self.status_label = ElidedLabel(max_chars=40)
        self.status_label.setObjectName("audioStudioStatus")
        self.reload_button = QPushButton("Reload Archives")
        self.reload_button.setObjectName("audioStudioReloadButton")
        self.reload_button.setToolTip("Read the sounds, voice lines and subtitles from the game folder again")
        self.reload_button.clicked.connect(lambda: self.refresh(force_rescan=True))
        self.experimental_label = QLabel("Experimental")
        self.experimental_label.setObjectName("WarningBadge")
        self.experimental_label.setToolTip("Edits made here are checked offline only. Test exported mods in game.")
        self.tabs = _CurrentPageTabWidget(
            self, tooltip="The game's Wwise sound banks (HIRC objects) and its sound config files")
        self.tabs.setObjectName("audioStudioTabs")
        self.hirc_page = HircEventsPage(self)
        self.mixer_page = BusMixerPage(self)
        self.voiceover_page = self._make_voiceover_page()
        self.sounds_page = SoundsPage(self)
        self.config_page = SoundConfigPage(self)
        self.tabs.addTab(self.voiceover_page, "Voice Lines")
        self.tabs.addTab(self.sounds_page, "Sounds")
        self.tabs.addTab(self.mixer_page, "Volume")
        self.tabs.add_advanced_tab(self.hirc_page, "Sound Banks")
        self.tabs.add_advanced_tab(self.config_page, "Sound Configs")
        work_area = QWidget(self)
        work_layout = QVBoxLayout(work_area)
        work_layout.setContentsMargins(0, 0, 0, 0)
        work_layout.setSpacing(PANEL_GAP)
        work_layout.addWidget(self.tabs, 1)
        self.empty_state = ActionEmptyState(AUDIO_NOT_SCANNED_TEXT, "", "shell.open.archive_browser", icon="audio")
        self.work_switch = EmptyStateSwitch(work_area, self.empty_state, self)
        layout.addWidget(self.work_switch, 1)
        self.replacements = ReplacementTray(self)
        use_page_tabs(self.tabs, (self.tabs.advanced_button, self.status_label, self.experimental_label,
                                  self.reload_button, self.replacements.write_button))
        self.mixer_page.changes_changed.connect(self.replacements.refresh)
        work_layout.addWidget(self.replacements)
        self.tabs.currentChanged.connect(lambda _idx: self.tabs.updateGeometry())
        self.tabs.currentChanged.connect(self._tab_changed)

    # ------------------------------------------------------------------ construction hooks

    def _make_voiceover_page(self) -> QWidget:
        from cdmw.ui.audio_studio.voiceover_page import VoiceoverPage

        return VoiceoverPage(self)

    # ------------------------------------------------------------------ lifecycle

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._loaded_once:
            self.refresh()
        elif self._archives_changed():
            self._status("The game's archives changed since they were read here. Press Reload Archives.", True)

    def _capture_files(self) -> AudioArchiveFiles:
        from cdmw.services.audio_studio_service import AudioArchiveFiles

        if self.host.archive_files is not None:
            return self.host.archive_files()
        return AudioArchiveFiles(None, self._game_root())

    def _archives_changed(self) -> bool:
        if self._listed_files is None:
            return False
        now, then = self._capture_files(), self._listed_files
        if now.game_root != then.game_root:
            return True
        return now.source is not None and then.source is not None and now.source.fingerprint != then.source.fingerprint

    def refresh(self, *, force_rescan: bool = False) -> None:
        """Rebuilds the name index and bank list for the archives as scanned now."""

        if force_rescan:
            self._scanned_mapping = {}
            self._scanned_entries = ()
            self._loaded_once = False
            reset_vo = getattr(self.voiceover_page, "reset_catalog", None)
            if callable(reset_vo):
                reset_vo()
        self._mixer_loaded = self._configs_loaded = self._names_done = self._scan_found_nothing = False
        mapping = self._mapping()
        self.work_switch.set_empty(False)
        self._listed_files = None
        if not mapping:
            game_root = self._game_root()
            if game_root and Path(game_root).is_dir():
                self._loaded_once = True
                self._status("Scanning audio, soundbanks, and dialogue tables from the game folder...")
                self._listed_files = files = self._capture_files()
                self.runner.submit(LANE_SCAN, files.listing)
                return
            # Not latched: the next time the tool is shown it tries again.
            self._loaded_once = False
            self._status("Scan the game in Browse Archives first", True)
            self.work_switch.set_empty(True)
            return
        self._start_names_load(mapping)

    def _start_names_load(self, mapping: Mapping) -> None:
        from cdmw.core.archive_wwise_pasound import entry_lookup_from_mapping
        from cdmw.services.audio_studio_service import (
            bank_choices,
            lookup_from_browser_mapping,
        )

        self._loaded_once = True
        names_lookup = entry_lookup_from_mapping(mapping)
        lookup = lookup_from_browser_mapping(mapping)

        def task(stop_event):
            from cdmw.core.archive_wwise_pasound import (
                SHARED_WWISE_NAME_INDEX,
                wwise_name_index_for_archives,
            )

            names = wwise_name_index_for_archives(names_lookup)
            if stop_event.is_set():
                return None
            return names, bank_choices(names, lookup) if names is not None else (), SHARED_WWISE_NAME_INDEX.error

        self._status("Reading the sound names from the archives...")
        self.runner.submit(LANE_NAMES, task)

    def shutdown(self) -> None:
        """Nonblocking: stops work, drops late results, lets go of audition files and clears them."""

        from cdmw.services.audio_studio_service import clear_audition_cache

        self.runner.shutdown()
        for page in (self.hirc_page, self.sounds_page, self.voiceover_page):
            audition = getattr(page, "audition", None)
            if audition is not None:
                audition.release_media()
        shutdown_pages = getattr(self.voiceover_page, "shutdown", None)
        if callable(shutdown_pages):
            shutdown_pages()
        clear_audition_cache(self.cache_dir)
        self.replacements.project_action.request_shutdown()

    def request_shutdown(self) -> None:
        """The shell's close hook (through the lazy tab)."""

        self.shutdown()

    def iter_shutdown_workers(self):
        return ()

    # ------------------------------------------------------------------ public entry points

    def open_path(self, path: str) -> None:
        """Shows an archive path here: a bank in Sound Banks (the init bank in Volume), a `.wem` in
        Voice Lines, a `.pasound` as the name summary."""

        from cdmw.domain.audio.bus_mixer import INIT_BANK_ID

        normalized = str(path or "").replace("\\", "/").strip("/").casefold()
        if normalized.endswith(".bnk"):
            if normalized.endswith(f"/{INIT_BANK_ID}.bnk") and normalized.startswith("sound/"):
                self.tabs.setCurrentIndex(TAB_MIXER)
                return
            self.tabs.setCurrentIndex(TAB_HIRC)
            self.hirc_page.open_bank(normalized)
        elif normalized.endswith(".wem"):
            self.tabs.setCurrentIndex(TAB_VOICEOVER)
            opener = getattr(self.voiceover_page, "open_wem", None)
            if callable(opener):
                opener(normalized)
        elif normalized.endswith(".pasound"):
            self.tabs.setCurrentIndex(TAB_HIRC)
            self._show_name_summary()

    def load_bank(self, path: str) -> None:
        from cdmw.services.audio_studio_service import (
            load_bank_view,
            lookup_from_browser_mapping,
        )

        lookup = lookup_from_browser_mapping(self._mapping())
        names = self.names
        self.hirc_page.show_loading(path)
        self.runner.submit(LANE_BANK, lambda stop_event: load_bank_view(lookup, path, names, stop_event=stop_event))

    def load_sound(self, path: str) -> None:
        """Reads the bank of a sound chosen in Sounds."""

        from cdmw.services.audio_studio_service import (
            load_bank_view,
            lookup_from_browser_mapping,
        )

        lookup, names = lookup_from_browser_mapping(self._mapping()), self.names
        self.runner.submit(LANE_SOUND, lambda stop_event: load_bank_view(lookup, path, names, stop_event=stop_event))

    def load_mixer(self) -> None:
        from cdmw.services.audio_studio_service import (
            load_mixer_view,
            lookup_from_browser_mapping,
        )

        lookup = lookup_from_browser_mapping(self._mapping())
        names = self.names
        self._mixer_loaded = True
        self.mixer_page.show_loading()
        self.runner.submit(LANE_MIXER, lambda stop_event: load_mixer_view(lookup, names, stop_event=stop_event))

    def load_configs(self) -> None:
        from cdmw.services.audio_studio_service import (
            lookup_from_browser_mapping,
            read_sound_configs,
        )

        lookup = lookup_from_browser_mapping(self._mapping())
        names = self.names
        self._configs_loaded = True
        self.config_page.show_loading()
        self.runner.submit(LANE_CONFIGS, lambda _stop: read_sound_configs(lookup, names))

    def audition_media(self, page, bank_path: str, media, embedded) -> None:
        from cdmw.services.audio_studio_service import (
            AudioStudioError,
            audition_request_for_media,
            lookup_from_browser_mapping,
        )

        lookup = lookup_from_browser_mapping(self._mapping())
        try:
            request = audition_request_for_media(bank_path, media, embedded, lookup)
        except AudioStudioError as error:
            page.audition.show_error(str(error))
            return
        self.audition_request(page, request, f"media {media.source_id}")

    def audition_request(self, page, request, what: str) -> None:
        from cdmw.services.audio_studio_service import (
            decode_audition,
            lookup_from_browser_mapping,
        )

        lookup = lookup_from_browser_mapping(self._mapping())
        cache_dir = self.cache_dir
        self._audition_page = page
        page.audition.show_decoding(what)
        self.runner.submit(LANE_AUDITION,
                           lambda stop_event: decode_audition(lookup, request, cache_dir, stop_event=stop_event))

    def write_bank_plan(self, path: str, plan, description: tuple) -> None:
        if self.host.write_bank_plan is None:
            self._status("Writing needs Browse Archives; open this tool from the main window.", True)
            return
        self.host.write_bank_plan(path, plan, tuple(description))

    # ------------------------------------------------------------------ results

    def _succeeded(self, lane: str, result: object) -> None:
        if lane == LANE_SCAN:
            mapping, entries = result
            self._scanned_mapping = dict(mapping or {})
            self._scanned_entries = tuple(entries or ())
            if not self._scanned_mapping:
                self._scan_gave_nothing("No audio files were found in the configured game folder.")
                return
            self._start_names_load(self._mapping())
            return
        if lane == LANE_NAMES:
            if result is None:
                return
            names, choices, error = result
            self.names, self.bank_choices = names, tuple(choices)
            self._names_done = True
            if names is None:
                self._status("The archives hold no sound names (.pasound) that decode; ids are shown instead."
                             + (f" ({error})" if error else ""), True)
            else:
                counts = names.counts().get("sound", {})
                self._status(f"{counts.get('events', 0):,} sounds in {counts.get('banks', 0):,} banks.")
            self.hirc_page.set_bank_choices(self.bank_choices)
            self.sounds_page.set_sounds(names, self.bank_choices)
            names_ready = getattr(self.voiceover_page, "names_ready", None)
            if callable(names_ready):
                names_ready(names)
            self._tab_changed(self.tabs.currentIndex())
        elif lane == LANE_BANK:
            self.hirc_page.show_bank(result)
        elif lane == LANE_SOUND:
            self.sounds_page.show_bank(result)
        elif lane == LANE_MIXER:
            self.mixer_page.show_mixer(result)
        elif lane == LANE_CONFIGS:
            self.config_page.show_configs(result)
        elif lane == LANE_AUDITION and self._audition_page is not None:
            self._audition_page.audition.show_result(result)
        else:
            handler = getattr(self.voiceover_page, "lane_succeeded", None)
            if callable(handler) and handler(lane, result):
                return
            self.replacements.lane_succeeded(lane, result)

    def _scan_gave_nothing(self, message: str) -> None:
        self._loaded_once = False
        self._scan_found_nothing = True
        self._status(message, True)
        load = getattr(self.voiceover_page, "load_catalog", None)
        if callable(load):
            load()  # it was waiting for this scan

    def _failed(self, lane: str, message: str) -> None:
        if lane == LANE_SCAN:
            self._scan_gave_nothing(message)
            return
        if lane == LANE_NAMES:
            self._names_done = True
            self._status(f"The sound names could not be read: {message}", True)
            self._tab_changed(self.tabs.currentIndex())
        elif lane == LANE_BANK:
            self.hirc_page.show_error(message)
        elif lane == LANE_SOUND:
            self.sounds_page.show_error(message)
        elif lane == LANE_MIXER:
            self.mixer_page.show_error(message)
        elif lane == LANE_CONFIGS:
            self.config_page.show_error(message)
        elif lane == LANE_AUDITION and self._audition_page is not None:
            self._audition_page.audition.show_error(f"Could not decode: {message}")
        else:
            for page in (self.voiceover_page, self.replacements):
                handler = getattr(page, "lane_failed", None)
                if callable(handler) and handler(lane, message):
                    return
            self._status(message, True)

    # ------------------------------------------------------------------ helpers

    def _tab_changed(self, index: int) -> None:
        if not self._loaded_once:
            return
        if index == TAB_MIXER and not self._mixer_loaded and self._names_done:
            self.load_mixer()
        elif index == TAB_CONFIGS and not self._configs_loaded and self._names_done:
            self.load_configs()

    def _show_name_summary(self) -> None:
        if self.names is None:
            return
        lines = []
        for root, counts in self.names.counts().items():
            lines.append(f"{root}: " + ", ".join(f"{value:,} {key.replace('_', ' ')}" for key, value in counts.items()))
        self._status("Names from .pasound - " + "; ".join(lines))

    def _game_root(self) -> str:
        if self.host.game_root is None:
            return ""
        try:
            return str(self.host.game_root() or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def game_folder_scan_expected(self) -> bool:
        """True while the sounds are still to be read from a game folder that is set."""

        root = self._game_root()
        return bool(root) and Path(root).is_dir() and not self._scan_found_nothing

    def current_entries_mapping(self) -> Mapping:
        return self._mapping()

    def current_archive_entries(self) -> tuple:
        return self._archive_entries()

    def _mapping(self) -> Mapping:
        try:
            host_mapping = self.host.entries_by_normalized_path() or {}
        except Exception:  # noqa: BLE001 - no archives yet
            host_mapping = {}
        return host_mapping or self._scanned_mapping

    def _archive_entries(self) -> tuple:
        if self.host.archive_entries is not None:
            try:
                host_entries = tuple(self.host.archive_entries() or ())
            except Exception:  # noqa: BLE001
                host_entries = ()
            if host_entries:
                return host_entries
        return self._scanned_entries

    def _status(self, message: str, error: bool = False) -> None:
        self.status_label.setText(message)
        if self.host.status is not None:
            self.host.status(message, error)


__all__ = ["TOOL_KEY", "AudioStudioHost", "AudioStudioWorkspace", "default_audition_cache"]
