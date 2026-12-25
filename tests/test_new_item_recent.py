"""Recent items keep what was made in Create New Item when CDMW closes."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cdmw.domain.new_item.spec import ModelSource
from cdmw.services.new_item_recent import MAX_RECENT_ITEMS, RecentItem, forget_recent_item, recent_items, write_recent_item
from cdmw.ui.new_item.controller import NewItemStudioController
from cdmw.ui.new_item.draft_file import encode_draft
from cdmw.ui.new_item.panels_template import TemplatePanel
from cdmw.ui.new_item.recent_items import RecentItemsKeeper
from cdmw.ui.new_item.state import NewItemDraft
from tests.test_independent_items import setup_game


@pytest.fixture
def studio(tmp_path):
    app = QApplication.instance() or QApplication([])
    service, snapshot, _ = setup_game(tmp_path)
    made = []

    def make():
        controller = NewItemStudioController(service=service, synchronous=True)
        controller.snapshot, controller.saved_work_root = snapshot, tmp_path / "saved"
        controller.set_template(1001295)
        controller.said = []
        controller.status_message.connect(lambda message, _error: controller.said.append(message))
        made.append(controller)
        return controller, RecentItemsKeeper(controller)

    yield make
    for controller in made:
        controller.shutdown()
    app.processEvents()


def name_it(controller, name):
    controller.draft.internal_name, controller.draft.display_names = name.replace(" ", "_"), {"eng": name}
    controller.invalidate_plan()


def test_an_unfinished_item_is_there_after_closing(studio, tmp_path):
    controller, keeper = studio()
    keeper.flush()
    assert not recent_items(tmp_path / "saved"), "a template alone is nothing to keep"
    name_it(controller, "Fire Sword")
    controller.draft.max_stack_count = 5
    controller.invalidate_plan()
    keeper.flush()

    again, second = studio()
    item, = recent_items(tmp_path / "saved")
    assert item.title == "Fire Sword"
    launch = second.launch(item)
    again.restore_continued_item(launch)
    second.opened(launch)
    assert (again.draft.internal_name, again.draft.max_stack_count) == ("Fire_Sword", 5)

    name_it(again, "Ice Sword")
    second._save()
    assert [kept.title for kept in recent_items(tmp_path / "saved")] == ["Ice Sword"], "the opened item stays one entry"


def test_another_template_starts_another_entry(studio, tmp_path):
    controller, keeper = studio()
    name_it(controller, "First")
    keeper._save()
    controller.set_template(1001295)
    name_it(controller, "Second")
    keeper._save()
    assert [item.title for item in recent_items(tmp_path / "saved")] == ["Second", "First"]


def test_a_model_file_that_is_gone_leaves_the_template_s_model(studio):
    controller, keeper = studio()
    draft = NewItemDraft(template_key=1001295, internal_name="Blade", display_names={"eng": "Blade"},
                         model_source=ModelSource.IMPORTED, glow_parts=("Blade",))
    place = [[0, 0, 0], [0, 0, 0], [1, 1, 1]]
    item = RecentItem("a" * 32, "Blade", 1001295, "Sword", 1.0, encode_draft(draft),
                      ({"binding": [], "path": "/gone/blade.glb", "bake": place, "placement": place, "applied": True},))
    launch = keeper.launch(item)
    controller.restore_continued_item(launch)
    keeper.opened(launch)
    assert controller.draft.model_source is ModelSource.TEMPLATE and not controller.draft.glow_parts
    assert "blade.glb" in controller.said[-1]


def test_the_list_keeps_the_newest_and_skips_a_damaged_file(tmp_path):
    for number in range(MAX_RECENT_ITEMS + 3):
        write_recent_item(tmp_path, RecentItem(f"{number:032x}", f"Item {number}", 1, "Sword", float(number), b"{}"))
    kept = recent_items(tmp_path)
    assert len(kept) == MAX_RECENT_ITEMS and kept[0].title == f"Item {MAX_RECENT_ITEMS + 2}"
    (tmp_path / "new_item_recent" / f"{kept[0].item_id}.json").write_text("{", encoding="utf-8")
    forget_recent_item(tmp_path, kept[1].item_id)
    assert recent_items(tmp_path) == kept[2:]
    with pytest.raises(ValueError):
        forget_recent_item(tmp_path, "../other")


def test_step_1_shows_the_row_only_when_there_is_something_to_open(studio):
    controller, _keeper = studio()
    panel = TemplatePanel(controller)
    opened = []
    panel.recent_open_requested.connect(opened.append)
    assert not panel.recent_row.isVisibleTo(panel)
    item = RecentItem("a" * 32, "Fire Sword", 1001295, "Sword", 1.0, b"{}")
    panel.show_recent((item,))
    assert panel.recent_row.isVisibleTo(panel) and "Fire Sword" in panel.recent.currentText()
    panel.recent_open.click()
    assert opened == [item]
    panel.show_recent(())
    assert not panel.recent_row.isVisibleTo(panel)
    panel.deleteLater()


def test_the_newest_recent_item_is_chosen_until_another_one_is_picked(studio):
    controller, _keeper = studio()
    panel = TemplatePanel(controller)
    first = RecentItem("a" * 32, "Fire Sword", 1001295, "Sword", 1.0, b"{}")
    second = RecentItem("b" * 32, "Ice Sword", 1001295, "Sword", 2.0, b"{}")
    third = RecentItem("c" * 32, "Storm Sword", 1001295, "Sword", 3.0, b"{}")
    panel.show_recent((first,))
    panel.show_recent((second, first))
    assert panel.recent.currentData() == second
    panel.recent.setCurrentIndex(1)
    panel.recent.activated.emit(1)
    panel.show_recent((third, second, first))
    assert panel.recent.currentData() == first
    panel.show_recent((third, second))
    assert panel.recent.currentData() == third
    panel.deleteLater()
