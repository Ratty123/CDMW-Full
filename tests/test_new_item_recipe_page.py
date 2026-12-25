"""The recipe page and the lists beside it: names people know, and a reason for each refused value."""
import os
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
pytest.importorskip('PySide6')
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from cdmw.services.new_item_panel_search import group_choices, item_label, reward_details
from tests.test_new_item_settings_editor import editor_fixture

TEMPLATE, RECIPE, KNOWLEDGE = 1001295, 9001, 777


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def _index():
    ingredient = SimpleNamespace(item_key=11, quantity=3, enhancement=0, coupon_quantity=0, character_key=0, gimmick_key=0)
    source = SimpleNamespace(name='Sword recipe', key=RECIPE, tool_key=5, knowledge_key=KNOWLEDGE, consume_type=0, flags=b'\0',
                             elemental_statuses=(), ingredients=(ingredient,), group_ingredients=(),
                             reward_keys=(1,), additional_reward_keys=())
    product = SimpleNamespace(item_key=TEMPLATE, minimum=1, maximum=1, enhancement=0, weight=1, sub_weight=0, condition_references=())
    return SimpleNamespace(recipes={RECIPE: source}, rewards={1: SimpleNamespace(entries=(product,))},
                           knowledge={KNOWLEDGE: 'Knows swords'}, tools={5: 'Anvil'}, recipe_items={TEMPLATE: (RECIPE,)},
                           unsupported={'multichangeinfo': {}}, consumers=(), uses={})


@pytest.fixture
def recipes(tmp_path, app):
    controller, panel, _settings = editor_fixture(tmp_path)
    editor = panel.recipes
    editor.inherited.setChecked(False)
    editor._ready('acquisition', _index())
    app.processEvents()
    assert editor.recipe.currentData() == RECIPE
    editor.customize.setChecked(True)
    assert controller.draft.recipes[0].recipe_key == RECIPE and not controller.draft.authoring_errors
    yield controller, editor
    controller.shutdown()


@pytest.mark.parametrize('column, text, said', (
    (1, 'copper', 'Ingredient 1: every number has to be a whole number.'),
    (2, '0', 'Ingredient 1: the quantity starts at 1 and no number can be negative.'),
    (0, 'coin', 'Ingredient 1: the kind is item or group.'),
))
def test_a_refused_ingredient_is_named_with_its_reason(recipes, column, text, said):
    controller, editor = recipes
    editor.inputs.item(0, column).setText(text)
    assert editor.state.text() == controller.draft.authoring_errors['recipes'] == said


@pytest.mark.parametrize('column, text, said', (
    (1, 'one', 'Output 1: every number has to be a whole number.'),
    (1, '2', 'Output 1: the minimum starts at 1 and the maximum cannot be lower.'),
    (3, '-2', 'Output 1: the result level goes from -1 to 32767.'),
))
def test_a_refused_output_is_named_with_its_reason(recipes, column, text, said):
    controller, editor = recipes
    editor.outputs.item(0, column).setText(text)
    assert controller.draft.authoring_errors['recipes'] == said


def test_the_condition_text_and_the_ingredient_name_follow_the_typed_keys(recipes):
    controller, editor = recipes
    assert editor.requirements.text() == 'Knows swords'
    editor.knowledge.setText('')
    assert editor.requirements.text() == 'No knowledge requirement' and controller.draft.recipes[0].knowledge_key == 0
    editor.knowledge.setText('12')
    assert controller.draft.authoring_errors['recipes'].startswith('There is no knowledge with this key')
    editor.knowledge.setText(str(KNOWLEDGE))
    assert not controller.draft.authoring_errors
    editor.inputs.item(0, 1).setText('0')
    assert editor.inputs.item(0, 1).toolTip() == 'New item'
    assert controller.draft.recipes[0].inputs[0].key == 0


def test_a_reopened_draft_shows_the_recipe_it_changes(recipes, app):
    _controller, editor = recipes
    index = editor.index
    index.recipes = {8000: SimpleNamespace(**{**vars(index.recipes[RECIPE]), 'name': 'Another recipe', 'key': 8000}), **index.recipes}
    editor.recipe.clear()
    editor.show_draft()
    app.processEvents()
    assert editor.recipe.count() == 2 and editor.recipe.currentData() == RECIPE and editor.customize.isChecked()


def test_items_are_named_as_players_know_them():
    snapshot = SimpleNamespace(item_names=lambda: {1: 'Sword_Internal', 2: 'Same'}, item_display_names=lambda: {1: "Wolf's Fang", 2: 'Same'})
    assert item_label(snapshot, 1) == "Wolf's Fang (Sword_Internal)"
    assert item_label(snapshot, 2) == 'Same' and item_label(snapshot, 3) == '3'
    entry = SimpleNamespace(item_key=1, minimum=1, maximum=2, enhancement=0)
    index = SimpleNamespace(rewards={4: SimpleNamespace(entries=(entry,))}, consumers=((1, 0, 7, 4),), uses={7: SimpleNamespace(conditions=())})
    rows, _details, tooltip = reward_details(snapshot, index, (1, 0, 7, 4), None)
    assert rows[0][0].startswith("Wolf's Fang (Sword_Internal)") and "Wolf's Fang" in tooltip


def test_chosen_groups_come_first_and_are_never_cut_off():
    groups = tuple(SimpleNamespace(key=number, name=f'Group {number:03d}') for number in range(300))
    rows = group_choices(SimpleNamespace(item_groups=groups), '', None, frozenset({299}))
    assert len(rows) == 200 and rows[0] == (299, 'Group 299') and rows[1] == (0, 'Group 000')
