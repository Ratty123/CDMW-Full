"""Building the same item again keeps the item key a save refers to."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cdmw.ui.new_item.controller import NewItemStudioController
from cdmw.ui.new_item.draft_file import decode_draft, encode_draft
from cdmw.ui.new_item.state import NewItemDraft
from tests.test_independent_items import setup_game


@pytest.fixture
def studio(tmp_path):
    app = QApplication.instance() or QApplication([])
    service, snapshot, _ = setup_game(tmp_path)
    made = []

    def make(name="X_New"):
        controller = NewItemStudioController(service=service, synchronous=True)
        controller.snapshot = snapshot
        controller.draft = NewItemDraft(template_key=1001295, internal_name=name, display_names={"eng": "Fire Sword"})
        controller.failures = []
        controller.plan_failed.connect(lambda message, _issues: controller.failures.append(message))
        made.append(controller)
        return controller

    yield make
    for controller in made:
        controller.shutdown()
    app.processEvents()


def build(controller):
    assert controller.start_plan() and not controller.failures, controller.failures
    return controller.plan.spec.item_key


def test_building_again_keeps_the_key_and_the_perk_copies(studio):
    controller = studio()
    controller.draft.include_perk_prices = False
    first = build(controller)
    perks = [row["item_key"] for row in controller.plan.manifest["owned_price_perks"]]
    controller.draft.max_stack_count = 7
    assert build(controller) == first
    assert [row["item_key"] for row in controller.plan.manifest["owned_price_perks"]] == perks
    assert controller.suggest_identity_allocations()[0] == first
    # The draft file carries it to the next session, where the settings only say the key is taken.
    reopened = studio()
    reopened.issued_keys = set(controller.issued_keys)
    reopened.draft = decode_draft(encode_draft(controller.draft))
    assert build(reopened) == first


@pytest.mark.parametrize("change", ["name", "title", "mod", "draft"])
def test_another_item_or_another_mod_takes_its_own_key(studio, tmp_path, change):
    controller = studio()
    first = build(controller)
    if change == "name":
        controller.draft.internal_name = "Y_New"
    elif change == "title":  # a second sword from the same draft, written to a folder of its own
        controller.draft.display_names = {"eng": "Ice Sword"}
    elif change == "mod":
        folder = tmp_path / "other mod"
        folder.mkdir()
        controller.set_mod_base(folder)
        assert controller.kept_identity() == (None, "", ())
        return
    else:
        controller.draft = NewItemDraft(template_key=1001295, internal_name="X_New", display_names={"eng": "Fire Sword"})
    assert build(controller) != first


def test_a_name_given_when_writing_is_the_mod_it_belongs_to(studio, tmp_path):
    controller = studio()
    first = build(controller)
    controller.draft.mod_name = "My swords"
    assert controller.start_export(tmp_path / "My swords", "DMM"), controller.failures
    assert build(controller) == first


def test_a_typed_key_can_be_built_twice_and_warns_when_it_was_another_item_s(studio):
    controller = studio()
    controller.draft.item_key = 1990050
    assert not any(issue.field == "item_key" for issue in controller.validate())
    assert build(controller) == build(controller) == 1990050
    other = studio("Y_New")
    other.issued_keys = set(controller.issued_keys)
    other.draft.item_key = 1990050
    [issue] = [issue for issue in other.validate() if issue.field == "item_key"]
    assert not issue.is_error
    assert build(other) == 1990050
