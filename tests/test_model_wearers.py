"""Composite Preview asks the archive helper which appearances wear a model."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QListWidget, QWidget

from cdmw.domain.archives.npc_catalogue import NpcCatalogRow, NpcWearer, NpcWearersResult
from cdmw.models import ArchiveEntry
from cdmw.ui.archive_browser import appearance_composite
from cdmw.ui.archive_browser.appearance_common import ArchiveAppearanceCommonMixin
from cdmw.ui.archive_browser.appearance_composite import ArchiveAppearanceCompositeMixin
from cdmw.ui.archive_browser.model_wearers import start_model_wearers_lookup

BOOT = "character/model/1_pc/1_phm/armor/12_foot/cd_phm_00_foot_0057.pac"
MARINA = "character/appearance/3_npc/cd_nhw_south_00086.app_xml"
ALRIC = "character/appearance/3_npc/cd_nhm_north_50501.app_xml"


def _wearer(name: str, path: str, key: str) -> NpcWearer:
    row = NpcCatalogRow(key, 1, name, "NHM_Unique", "npc", "3_npc", 1, 3, "resolved", path, True)
    return NpcWearer(row, path, "armor", "Foot", "cd_phm_00_foot_0057_index05", BOOT)


class _Service(QObject):
    result_ready = Signal(str, str, object)
    request_failed = Signal(str, object)
    request_cancelled = Signal(str)
    npc_catalog_available = True

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, object]] = []
        self.cancelled: list[str] = []

    def build_npc_catalog(self, session_id, *, ui_generation):
        self.calls.append(("build", session_id))
        return "build-1"

    def find_npc_wearers(self, request, *, ui_generation):
        self.calls.append(("wearers", request.piece))
        return "wearers-1"

    def cancel(self, request_id) -> None:
        self.cancelled.append(request_id)


def _owner(service: object) -> SimpleNamespace:
    bridge = SimpleNamespace(current_session=SimpleNamespace(session_id="s"), controller=SimpleNamespace(generation=2))
    return SimpleNamespace(archive_catalogue_service=service, archive_remote_bridge=bridge)


def _entry(path: str) -> ArchiveEntry:
    return ArchiveEntry(path, Path("0.pamt"), Path("0.paz"), 0, 1, 1, 0, 0)


def test_the_catalogue_is_built_and_wearers_are_grouped_by_appearance() -> None:
    QApplication.instance() or QApplication([])
    service, answers = _Service(), []
    assert start_model_wearers_lookup(_owner(service), BOOT, answers.append)
    service.result_ready.emit("other", "x", object())
    service.result_ready.emit("build-1", "build_npc_catalog", object())
    assert service.calls == [("build", "s"), ("wearers", BOOT)] and not answers
    wearers = (_wearer("Alric", ALRIC, "npc:1"), _wearer("Abbess Marina", MARINA, "npc:2"),
               _wearer("Guard", ALRIC, "npc:3"))
    service.result_ready.emit("wearers-1", "find_npc_wearers", NpcWearersResult("s", BOOT, wearers, 3, False))
    assert answers == [{ALRIC: ("Alric", "Guard"), MARINA: ("Abbess Marina",)}]


def test_a_helper_that_cannot_answer_leaves_the_search_to_the_caller() -> None:
    QApplication.instance() or QApplication([])
    service, answers = _Service(), []
    owner = _owner(service)
    assert start_model_wearers_lookup(owner, BOOT, answers.append)
    # A second request replaces the first, which must not answer any more.
    assert start_model_wearers_lookup(owner, BOOT, answers.append)
    assert service.cancelled == ["build-1"] and not answers
    service.request_failed.emit("build-1", "no NPC tables")
    assert answers == [{}]
    service.npc_catalog_available = False
    assert not start_model_wearers_lookup(owner, BOOT, answers.append)


def test_composite_preview_offers_the_appearances_that_wear_the_model(monkeypatch) -> None:
    appearances = {MARINA: _entry(MARINA), ALRIC: _entry(ALRIC)}
    files = SimpleNamespace(active_entry=appearances.get)
    monkeypatch.setattr(appearance_composite, "open_archive_files", lambda *_a, **_k: files)
    monkeypatch.setattr(appearance_composite, "start_model_wearers_lookup",
                        lambda _owner, path, done: done({ALRIC: ("Alric",), "gone.app_xml": ("Nobody",)}) or True)
    chosen = []
    browser = SimpleNamespace(
        shell=SimpleNamespace(
            worker_thread=None,
            set_status_message=lambda *_a, **_k: None,
            _run_utility_task_when_idle=lambda *, task, on_complete, **_k: on_complete(task(lambda _m: None, None)),
        ),
        _appearance_archive_lookup=lambda: (object(), (), {}, {}),
        _begin_archive_appearance_composite_selection=lambda *args, **kwargs: chosen.append((args, kwargs)),
    )
    ArchiveAppearanceCompositeMixin._open_archive_appearance_composite_preview_for_entry(browser, _entry(BOOT))
    (_model, candidates), options = chosen[0]
    assert candidates == (appearances[ALRIC],)
    assert options["wearing"][ALRIC] == ("Alric",)


def test_the_chooser_names_the_characters_and_filters_by_them(monkeypatch) -> None:
    QApplication.instance() or QApplication([])

    class _Owner(QWidget, ArchiveAppearanceCommonMixin):
        pass

    shown = []

    def answer(dialog) -> int:
        rows = dialog.findChild(QListWidget)
        shown.extend(rows.item(row).text() for row in range(rows.count()))
        dialog.findChild(QLineEdit).setText("marina")
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", answer)
    entries = (_entry(ALRIC), _entry(MARINA))
    owner = _Owner()
    picked = owner._select_archive_appearance_candidate(
        _entry(BOOT), entries, wearing={ALRIC: ("Alric",), MARINA: ("Abbess Marina",)}
    )
    assert shown == ["Alric (cd_nhm_north_50501.app_xml)", "Abbess Marina (cd_nhw_south_00086.app_xml)"]
    assert picked is entries[1]
    owner.deleteLater()
