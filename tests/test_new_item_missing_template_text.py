"""Templates the game ships without a display name or a description (TestSword, Oongka_Rocket_Helm)."""
from dataclasses import replace

import pytest

from cdmw.core.paloc_format import parse_paloc
from cdmw.services.new_item_planning import NewItemPlanError
from cdmw.services.new_item_snapshot import NewItemSnapshot
from tests.test_archive_overlay_manager import shop_spec
from tests.test_independent_items import imported_game


def _without(monkeypatch, key, languages, change=lambda entry: entry):
    original = NewItemSnapshot.paloc_table

    def paloc_table(self, language):
        table = original(self, language)
        if language in languages:
            table = replace(table, entries=tuple(change(entry) for entry in table.entries if entry.key != key))
        return table

    monkeypatch.setattr(NewItemSnapshot, 'paloc_table', paloc_table)


def _template(service, snapshot, spec):
    return snapshot.rows[service.allocate(spec, snapshot).template_key]


def _texts(plan, language, text):
    data = plan.loose_files[f'gamedata/stringtable/binary__/{language}/item.paloc']
    return [entry for entry in parse_paloc(data).entries if entry.text == text]


@pytest.mark.parametrize('every_language', (True, False))
def test_a_template_without_a_name_can_still_be_copied(tmp_path, monkeypatch, every_language):
    service, snapshot = imported_game(tmp_path)
    spec = replace(shop_spec('Nameless'), display_names={'eng': 'Named By Me'})
    template = _template(service, snapshot, spec)
    known = {language: snapshot.paloc_table(language).index()[template.name_key] for language in snapshot.languages}
    lacking = set(snapshot.languages) if every_language else {snapshot.languages[0]}
    _without(monkeypatch, template.name_key, lacking)
    plan = service.plan(spec, snapshot)
    for language in snapshot.languages:
        # The entry is filed the way the game files the name of every other item.
        (entry,) = _texts(plan, language, 'Named By Me')
        assert (entry.category, entry.reserved) == (known[language].category, known[language].reserved)
        assert entry.key != template.name_key


def test_a_nameless_template_is_refused_only_when_the_game_files_names_in_different_ways(tmp_path, monkeypatch):
    service, snapshot = imported_game(tmp_path)
    spec = shop_spec('Nameless')
    template = _template(service, snapshot, spec)
    named = [row for row in snapshot.rows.values() if row.name_key != template.name_key]
    others = {row.name_key for row in named}
    # No other item has a name either, so there is nothing to copy the category from.
    _without(monkeypatch, template.name_key, set(snapshot.languages),
             lambda entry: replace(entry, key='x' + entry.key) if entry.key in others else entry)
    with pytest.raises(NewItemPlanError, match=f'has no entry {template.name_key} to copy'):
        service.plan(spec, snapshot)
