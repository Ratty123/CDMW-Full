"""Live Link in the shell: the poller's lifecycle, the chip, Pick from Game routing, the drawer and Setup."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from pathlib import Path

import pytest
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.domain.live_link import protocol as P
from cdmw.services import live_link_service as S
from cdmw.ui.live_link import hub as hub_module
from cdmw.ui.live_link.hub import live_link_hub
from cdmw.workers.live_link_worker import LiveLinkPoller
from tests.test_live_link_service import TOKEN, install_live_edit, publish, status_doc


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def fresh_hub(app):
    hub_module._reset_for_tests()
    yield
    hub_module._reset_for_tests()
    app.processEvents()


@pytest.fixture
def game(tmp_path) -> Path:
    root = tmp_path / "game"
    (root / "bin64").mkdir(parents=True)
    return root


@pytest.fixture
def mailbox(tmp_path) -> Path:
    root = tmp_path / "local" / "CrimsonLiveEdit" / "live-link"
    root.mkdir(parents=True)
    return root


def wait_until(app, condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return condition()


def connected_snapshot(game: Path, mailbox: Path, **changes) -> S.LiveLinkSnapshot:
    install_live_edit(game)
    publish(mailbox, status_doc(**changes))
    snapshot = S.probe(S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox)))
    assert snapshot.connected, snapshot
    return snapshot


# --- poller -------------------------------------------------------------------------------------

def test_with_live_edit_absent_or_off_no_poll_thread_starts_and_nothing_is_written(app, game, mailbox) -> None:
    poller = LiveLinkPoller(pool=QThreadPool())
    seen = []
    poller.snapshot_changed.connect(seen.append)
    poller.refresh(S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox)))
    assert wait_until(app, lambda: seen and seen[-1].state == "not_installed")
    assert not poller.polling
    install_live_edit(game, "[CrimsonLiveEdit]\nLiveLink=0\n")
    poller.refresh(S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox)))
    assert wait_until(app, lambda: seen[-1].state == "disabled")
    assert not poller.polling and not list(mailbox.iterdir())
    poller.request_shutdown()


def test_polling_connects_writes_the_heartbeat_takes_handoffs_and_shuts_down(app, game, mailbox) -> None:
    install_live_edit(game)
    poller = LiveLinkPoller(pool=QThreadPool())
    snapshots, handoffs = [], []
    poller.snapshot_changed.connect(snapshots.append)
    poller.handoffs_received.connect(handoffs.extend)
    poller.refresh(S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox), app_version="t"))
    assert wait_until(app, lambda: poller.polling and snapshots and snapshots[-1].state == "waiting")
    assert not (mailbox / "cdmw.json").exists()
    publish(mailbox, status_doc())
    assert wait_until(app, lambda: snapshots[-1].state == "ready", timeout=8)
    assert wait_until(app, lambda: (mailbox / "cdmw.json").exists())
    (mailbox / "handoff").mkdir(exist_ok=True)
    handoff = {"format": "live_link_v1", "kind": "handoff", "id": "a" * 32, "token": TOKEN, "session_epoch": "1234",
               "written_unix_ms": int(time.time() * 1000), "item": status_doc()["focused"], "tweaks": {}, "target": "mesh"}
    (mailbox / "handoff" / ("a" * 32 + ".json")).write_bytes(P.dumps(handoff))
    assert wait_until(app, lambda: handoffs)
    assert handoffs[0]["item"]["item_key"] == "240026"
    thread = poller.iter_shutdown_workers()[0][1]
    poller.request_shutdown()
    assert wait_until(app, lambda: thread.isFinished() and not poller.polling)
    count = len(snapshots)
    publish(mailbox, status_doc(state={"busy": True}))
    wait_until(app, lambda: False, timeout=0.6)
    assert len(snapshots) == count  # Nothing reaches the owner after shutdown.
    assert poller.refresh(S.LiveLinkRequest(game_root=str(game))) == 0


def test_a_late_result_of_an_older_request_is_dropped(app, game, mailbox) -> None:
    poller = LiveLinkPoller(pool=QThreadPool())
    seen = []
    poller.snapshot_changed.connect(seen.append)
    first = poller.refresh(S.LiveLinkRequest(game_root=""))
    second = poller.refresh(S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox)))
    poller._probed(first, S.LiveLinkSnapshot("ready", "late"))
    assert all(snapshot.message != "late" for snapshot in seen)
    assert wait_until(app, lambda: seen and seen[-1].state == "not_installed")
    assert second == poller.generation
    poller.request_shutdown()


def test_turning_live_link_off_stops_the_poll_thread(app, game, mailbox) -> None:
    install_live_edit(game)
    poller = LiveLinkPoller(pool=QThreadPool())
    poller.refresh(S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox)))
    assert wait_until(app, lambda: poller.polling)
    thread = poller.iter_shutdown_workers()[0][1]
    install_live_edit(game, "[CrimsonLiveEdit]\nLiveLink=0\n")
    poller.refresh(S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox)))
    assert wait_until(app, lambda: thread.isFinished() and not poller.polling)
    poller.request_shutdown()


# --- chip, button, routing ------------------------------------------------------------------------

def test_the_chip_is_hidden_without_live_edit_and_names_the_state(app, game, mailbox) -> None:
    from cdmw.ui.live_link.chip import LiveLinkStatusChip

    chip = LiveLinkStatusChip()
    parent = QWidget()
    chip.setParent(parent)
    parent.show()
    assert chip.isHidden()
    live_link_hub().publish(S.LiveLinkSnapshot("disabled", "Live Link is off.", install=None))
    assert not chip.isHidden() and chip.text() == "Live Link: Off" and chip.property("healthState") == "unknown"
    snapshot = connected_snapshot(game, mailbox)
    live_link_hub().publish(snapshot)
    assert chip.text() == "Live Link: Ready" and chip.property("healthState") == "healthy"
    live_link_hub().publish(S.LiveLinkSnapshot("build_mismatch", "Other build.", dmm={"state": "serving", "mods": [{}, {}]}))
    assert chip.text() == "Live Link: Build Mismatch · DMM: 2 mods" and chip.property("healthState") == "unhealthy"
    live_link_hub().publish(S.LiveLinkSnapshot("not_installed", "None."))
    assert chip.isHidden()
    parent.close()


class FakeArchive:
    def __init__(self, entries=None):
        self.revealed, self.entries = [], dict(entries or {})

    def _reveal_archive_path_in_live_catalogue(self, path, entry=None):
        self.revealed.append(path)
        return True

    def _find_archive_entry_by_virtual_path(self, path):
        return self.entries.get(path)


class FakeLazyTab:
    def __init__(self, widget):
        self.widget = widget

    def when_created(self, callback):
        callback(self.widget)


class FakeShell(QWidget):
    def __init__(self, entries=None):
        super().__init__()
        self.archive = FakeArchive(entries)
        self.activated, self.opened, self.messages = [], [], []
        self.new_item = type("NewItem", (), {"prefilled": [], "prefill_template": lambda self, key: self.prefilled.append(key)})()
        self.new_item_studio_tab = FakeLazyTab(self.new_item)

    def _activate_tool_key(self, key):
        self.activated.append(key)

    def _open_mesh_editor_for_entry(self, entry, **_kwargs):
        self.opened.append(entry)
        return object()

    def set_status_message(self, message, *, error=False, source=""):
        self.messages.append((message, error))


def test_pick_from_game_is_hidden_offline_and_routes_each_studio(app, game, mailbox) -> None:
    from cdmw.ui.live_link.pick_button import PickFromGameButton
    from cdmw.ui.live_link.routing import open_item

    path = "character/model/weapon/sword_0039.pac"
    shell = FakeShell({path: "ENTRY"})
    button = PickFromGameButton("mesh", shell, shell=shell)
    shell.show()
    assert button.isHidden() and not button.available
    available = []
    button.availability_changed.connect(available.append)
    live_link_hub().publish(connected_snapshot(game, mailbox))
    assert not button.isHidden() and available == [True]
    button._fill_menu()
    labels = [action.text() for action in button.menu().actions()]
    assert labels[0].startswith("Focused: Sword")
    opened, message = button.pick(S.game_items(live_link_hub().snapshot)[0])
    assert opened and shell.opened == ["ENTRY"] and shell.messages[-1] == (message, False)
    focused, equipped = S.game_items(live_link_hub().snapshot)[0], S.GameItem("MainHand", "240026", "Sword", "")
    assert open_item(shell, "browse", focused)[0] and shell.archive.revealed[-1] == path
    assert open_item(shell, "refit", focused)[0] and "Morph & Refit" in open_item(shell, "refit", focused)[1]
    ok, message = open_item(shell, "texture", focused)
    assert ok and "Texture Editor" in message and shell.archive.revealed[-1] == path
    assert open_item(shell, "new_item", equipped)[0] and shell.new_item.prefilled == [240026]
    assert not open_item(shell, "mesh", equipped)[0]  # No archive path: Live Edit must focus it first.
    missing = S.GameItem("Helm", "1", "Helm", "character/model/armor/none.pac")
    ok, message = open_item(shell, "mesh", missing)
    assert not ok and "not in the scanned archives" in message
    assert not open_item(shell, "bin64", focused)[0]
    live_link_hub().publish(S.LiveLinkSnapshot("waiting", "Game closed."))
    assert button.isHidden() and available == [True, False]
    shell.close()


def test_handoffs_open_their_target_and_report(app, game, mailbox) -> None:
    from cdmw.ui.live_link.controller import LiveLinkController, handoff_target

    assert handoff_target({"target": "placement", "item": {}}) == "placement"
    assert handoff_target({"target": "auto", "item": {"archive_path": "a/b.pac", "item_key": "1"}}) == "mesh"
    assert handoff_target({"target": "auto", "item": {"archive_path": "", "item_key": "7"}}) == "new_item"
    path = "character/model/weapon/sword_0039.pac"
    shell = FakeShell({path: "ENTRY"})
    controller = LiveLinkController(shell, poller=LiveLinkPoller(pool=QThreadPool()))
    controller._handoffs([{"item": status_doc()["focused"], "target": "auto", "tweaks": {"placement": {"scale": 2}}}])
    assert shell.opened == ["ENTRY"] and "handed over" in shell.messages[-1][0]
    assert controller.last_handoff["tweaks"]["placement"]["scale"] == 2
    assert list(controller.iter_shutdown_workers()) == []
    controller.request_shutdown()
    shell.close()


def test_the_drawer_lists_gear_and_opens_the_selected_item(app, game, mailbox) -> None:
    from cdmw.ui.live_link.drawer import LiveLinkDrawer

    path = "character/model/weapon/sword_0039.pac"
    shell = FakeShell({path: "ENTRY"})
    drawer = LiveLinkDrawer(shell)
    assert drawer.gear.topLevelItemCount() == 0 and not drawer.jump_buttons["mesh"].isEnabled()
    live_link_hub().publish(connected_snapshot(game, mailbox, character="Damiane"))
    assert drawer.gear.topLevelItemCount() == 1 and drawer.character_value.text() == "Damiane"
    assert drawer.jump_buttons["mesh"].isEnabled()
    drawer.jump_buttons["mesh"].click()
    assert shell.opened == ["ENTRY"] and "Mesh Editor" in drawer.result_label.text()
    drawer.close()
    shell.close()


def test_setup_detects_asks_and_writes_only_after_confirmation(app, game, tmp_path, monkeypatch) -> None:
    from cdmw.ui.live_link.setup_dialog import LiveLinkSetupDialog

    install_live_edit(game, "[CrimsonLiveEdit]\nDataDirectory=\nCdmwDirectory=\n")
    live_link_hub().publish(S.LiveLinkSnapshot("disabled", "Off.", game_root=str(game)))
    answers, asked, changed = [False], [], []
    dialog = LiveLinkSetupDialog(confirm=lambda text: asked.append(text) or answers.pop(0), pool=QThreadPool(),
                                 on_changed=lambda: changed.append(True), backup_folder=tmp_path / "backups")
    assert wait_until(app, lambda: dialog.enable_check.isEnabled())
    assert dialog.enable_check.isChecked() and dialog.write_button.isEnabled()
    dialog.write_settings()
    assert wait_until(app, lambda: asked and "Nothing was changed" in dialog.message_label.text())
    assert "LiveLink=1 (added)" in asked[0] and "next time the game starts" in asked[0]
    assert "LiveLink" not in (game / "bin64" / "CrimsonLiveEdit.ini").read_text(encoding="utf-8")
    answers.append(True)
    dialog.write_settings()
    assert wait_until(app, lambda: changed)
    assert S.detect_install(game).live_link and list((tmp_path / "backups").iterdir())
    assert wait_until(app, lambda: dialog.enable_check.text().startswith("Turn Live Link off"))
    dialog.close()


def test_closing_setup_drops_its_late_results(app, game, tmp_path) -> None:
    from cdmw.ui.live_link.setup_dialog import LiveLinkSetupDialog

    install_live_edit(game, "[CrimsonLiveEdit]\nLiveLink=0\n")
    live_link_hub().publish(S.LiveLinkSnapshot("disabled", "Off.", game_root=str(game)))
    pool = QThreadPool()
    dialog = LiveLinkSetupDialog(pool=pool, confirm=lambda text: True, backup_folder=tmp_path / "b")
    dialog.close()
    pool.waitForDone(2000)
    app.processEvents()
    assert dialog.asi_value.text() in ("", "Not found")  # The detect result never arrived.


def test_the_real_shell_carries_the_chip_the_menu_entry_and_a_registered_controller(app, tmp_path, preserve_app_appearance) -> None:
    from unittest.mock import patch

    from PySide6.QtCore import Qt

    from cdmw.app.events import AppEventBus
    from cdmw.services.service_container import ServiceContainer
    from cdmw.services.settings_service import create_settings
    from cdmw.ui.main_window import MainWindow
    from cdmw.ui.shell.app_context import AppContext
    from cdmw.ui.shell.close_controller import iter_transient_shutdown_workers

    settings = create_settings(settings_file_path=tmp_path / "live-link.cfg")
    context = AppContext(settings=settings, services=ServiceContainer.create_default(settings=settings),
                         event_bus=AppEventBus())
    with patch.dict(os.environ, {"CDMW_GUI_STARTUP_SMOKE": "1"}):
        window = MainWindow(app_context=context)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.show()
        app.processEvents()
    try:
        assert window.live_link.hub is live_link_hub() and live_link_hub().controller is window.live_link
        assert window.live_link_chip.objectName() == "LiveLinkStatusChip"
        assert window.live_link_action.text() == "Live Link..."
        assert wait_until(app, lambda: window.live_link.poller.generation >= 1)
        assert window.live_link_chip.isHidden()  # No Live Edit in this game folder: nothing shows.
        assert not window.live_link.poller.polling
        assert window.archive.archive_live_link_pick_button.isHidden()
        # Installed but off: the chip shows wherever this shell put it (Classic corner or Compact strip).
        live_link_hub().publish(S.LiveLinkSnapshot("disabled", "Live Link is off."))
        assert not window.live_link_chip.isHidden() and window.live_link_chip.text() == "Live Link: Off"
        compact = getattr(window, "compact_workspace", None)
        expected_parent = compact.status_strip if compact is not None else window.menu_corner_widget
        assert window.live_link_chip.parentWidget() is expected_parent
        assert any(reference() is window.live_link for reference in window._transient_worker_controller_refs)
        assert list(iter_transient_shutdown_workers(window)) == []
        drawer = window.live_link.show_drawer()
        assert drawer.isVisible()
        drawer.close()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
