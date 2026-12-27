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


def test_recent_gear_reopens_the_exact_saved_generation_and_forgets_older_imports(studio, tmp_path, monkeypatch):
    from cdmw.services.new_item_replacement import replacement_drafts
    from tests.test_new_item_replacement import SOURCE, game, save_replacement

    controller, keeper = studio()
    _, controller.snapshot = game(monkeypatch, tmp_path / "fixture")
    root = controller.saved_work_root
    draft, _ = save_replacement(root, controller.snapshot, SOURCE, sculpt=True)
    choice, = replacement_drafts(root)
    keeper._models = ({"binding": list(controller.current_variant_identity()), "path": "old.glb"},)
    name_it(controller, "Recent Gear")
    assert controller.start_replacement_draft(choice, shape_lods=True)
    assert not controller.replacement_error
    expected = controller.model_result.pac_data
    keeper.flush()
    item, = recent_items(root)
    record, = item.models
    assert record["path"] == SOURCE and record["replacement"]["generation"] == choice.generation

    again, second = studio()
    again.snapshot = controller.snapshot
    launch = second.launch(item)
    again.restore_continued_item(launch)
    second.opened(launch)
    assert again.model_result.pac_data == expected and again.model_result.shape_lods
    assert again.variant_plan_inputs()[0][again.current_variant_identity()].pac_data == expected

    draft.project_path.unlink()
    again.restore_continued_item(launch)
    second.opened(launch)
    assert again.model_result is None and "changed or is unavailable" in again.replacement_error
    name_it(again, "Edited after save went missing")
    second.flush()
    retry, = recent_items(root)
    assert retry.models == item.models
    assert second.launch(retry).draft.display_names["eng"] == retry.title
    again.discard_model()
    assert second._model_records() == ()


def test_recent_gear_restores_all_bindings_without_mixing_their_lod_choices(studio, tmp_path, monkeypatch):
    from cdmw.services.new_item_replacement import replacement_drafts
    from tests.test_new_item_replacement import PAC, SOURCE, game, save_replacement, selections

    controller, keeper = studio()
    _, controller.snapshot = game(monkeypatch, tmp_path / "fixture")
    root = controller.saved_work_root
    save_replacement(root, controller.snapshot, SOURCE, sculpt=True)
    choice, = replacement_drafts(root)
    left, right = (row.identity for row in selections(controller.snapshot) if row.model_path == PAC)
    name_it(controller, "Two pieces")
    for binding in (left, right):
        controller.select_variant(binding)
        assert controller.start_replacement_draft(choice, shape_lods=binding == right)
    before = controller.variant_plan_inputs()[0]
    assert before[left].pac_data != before[right].pac_data
    keeper.flush()
    item, = recent_items(root)
    assert len(item.models) == 2
    launch = keeper.launch(item)
    controller.restore_continued_item(launch)
    keeper.opened(launch)
    after = controller.variant_plan_inputs()[0]
    assert {key: value.pac_data for key, value in after.items()} == {key: value.pac_data for key, value in before.items()}


@pytest.mark.parametrize("old_record, deleted", [(False, False), (True, False), (True, True)])
def test_excluded_cloth_stays_out_of_recent_items_even_with_old_model_records(
        studio, tmp_path, monkeypatch, old_record, deleted):
    from dataclasses import replace
    from cdmw.services.new_item_cloth_check import CATALOGUE_PATH
    from cdmw.services.new_item_replacement import replacement_drafts
    from tests.test_new_item_cloth_check import CATALOGUE, PROFILE_DOCUMENT, SIDECAR, painted
    from tests.test_new_item_replacement import SOURCE, game, save_replacement, xml_path

    controller, keeper = studio()
    _, controller.snapshot = game(monkeypatch, tmp_path / "fixture", files={
        SOURCE: painted().rebuilt_data, xml_path(SOURCE): SIDECAR % b' _pbdSimulationMaterialName="Cloth_Skirt"',
        CATALOGUE_PATH: CATALOGUE, PROFILE_DOCUMENT: b"<Profile/>"})
    root = controller.saved_work_root
    draft, _ = save_replacement(root, controller.snapshot, SOURCE, use_source_material=True)
    choice, = replacement_drafts(root)
    name_it(controller, "Exclude cloth")
    binding = controller.current_variant_identity()
    assert controller.start_replacement_draft(choice)
    assert controller.model_result.cloth_painted and controller.draft.keep_template_physics
    original = keeper._model_records()
    assert controller.set_component_included(binding, False)
    keeper.flush()
    item, = recent_items(root)
    if old_record:
        # Older versions kept a source alongside the excluded placeholder.
        item = replace(item, models=original)
    else:
        assert not item.models
    assert controller.set_component_included(binding, True)
    assert controller.model_result.cloth_painted and controller.draft.keep_template_physics
    if deleted:
        draft.project_path.unlink()
    again, second = studio()
    again.snapshot = controller.snapshot
    launch = second.launch(item)
    again.restore_continued_item(launch)
    second.opened(launch)
    assert not again.replacement_error and not again.component_included(binding)
    assert again.model_result is None and not second._model_records()
    assert again.set_component_included(binding, True)
    assert again.draft.model_source is ModelSource.TEMPLATE and binding not in again.variant_plan_inputs()[0]


def test_recent_package_without_a_local_save_keeps_settings_and_never_opens_a_game_path(studio, monkeypatch):
    from cdmw.services.new_item_planning import ModelFiles

    controller, keeper = studio()
    name_it(controller, "Package with no local draft")
    controller.draft.model_source = ModelSource.IMPORTED
    controller.model_result = ModelFiles(b"prepared", replacement_source=("model.pac", "1" * 64))
    controller.invalidate_plan()
    keeper.flush()
    item, = recent_items(controller.saved_work_root)
    assert item.models[0]["replacement"] is None
    monkeypatch.setattr(controller, "start_model_import", lambda _path: pytest.fail("tried to import game PAC"))
    launch = keeper.launch(item)
    controller.restore_continued_item(launch)
    keeper.opened(launch)
    assert controller.draft.display_names["eng"] == item.title
    assert controller.model_result is None and ".cdmw" in controller.said[-1]


@pytest.mark.parametrize("discard", [False, True])
def test_recent_file_import_waits_for_the_other_components_replacement(studio, monkeypatch, discard):
    from dataclasses import asdict, replace
    from cdmw.services.new_item_replacement import ReplacementDraft
    from tests.test_new_item_variant_authoring import selections

    controller, keeper = studio()
    left, right = (replace(row, custom_model=True) for row in selections(controller.snapshot)[:2])
    draft = replace(controller.draft, variants=(left, right), model_source=ModelSource.IMPORTED)
    choice = ReplacementDraft("saved", "Cape", "cape.pac", "1" * 64, "2" * 64, "1" * 64, 1)
    item = RecentItem("d" * 32, "Mixed", 1001295, "Sword", 1.0, encode_draft(draft), (
        {"binding": list(left.identity), "path": "sword.glb"},
        {"binding": list(right.identity), "path": choice.path, "replacement": asdict(choice)},
    ))
    launch = keeper.launch(item)
    controller.restore_continued_item(launch)
    imports = []

    def hold(requests, *, restoring):
        assert restoring and requests == {right.identity: (choice, False)}
        controller._replacement_request = object()
        controller._thread = object()
        return True

    monkeypatch.setattr(controller, "_load_replacements", hold)
    monkeypatch.setattr(keeper, "_import_again", lambda model, _saved: imports.append(model["path"]))
    try:
        keeper.opened(launch)
        assert not imports
        if discard:
            controller.discard_model()
    finally:
        controller._thread = None
    controller.busy_changed.emit(False)
    controller.busy_changed.emit(False)
    assert imports == ([] if discard else ["sword.glb"])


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
