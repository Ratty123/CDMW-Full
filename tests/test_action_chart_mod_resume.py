"""Reopening and updating CDMW chart mods made from synthetic charts."""

import json

import pytest

from cdmw.core.action_chart_binary import ActionChartError
from cdmw.services.action_chart_edit_service import (
    LinkedClipChange,
    load_editable_chart,
    read_chart_mod,
    write_action_chart_mod,
)
from cdmw.services.animation_speed_service import (
    SpeedFactors,
    export_speed_profile,
    plan_speed_edits,
    speed_mod_summary,
)
from tests.test_action_chart_binary import CLIPS, chart_bytes
from tests.test_action_chart_editor import BASIC, NEW_CLIP, PATH, _index, accelerator, stored  # noqa: F401


def _read(entry):
    return entry.paz_file.read_bytes()


def _rate(value):
    return plan_speed_edits(chart_bytes(), PATH, SpeedFactors(value)).edited


@pytest.fixture
def mods(tmp_path, stored, accelerator):
    data = chart_bytes()
    main, other = stored(PATH, data), stored(BASIC, data)
    index, _, _ = _index(tmp_path, [main, other])

    def save(edited, *, entry=main, title="Moves", **options):
        return write_action_chart_mod(entry, data, edited, parent=tmp_path / "mods", title=title,
                                      shipped_entries=index.entry_for_path, read_shipped=_read, **options)

    return save, index


def test_linked_only_export_keeps_prior_edit_and_skips_no_ops(mods):
    save, _ = mods
    earlier = _rate(1.25)
    folder = save(earlier).folder
    linked = (LinkedClipChange(BASIC, CLIPS[0], NEW_CLIP),)
    save(chart_bytes(), linked=linked)
    held = read_chart_mod(folder)
    assert held.charts[PATH] == earlier
    assert load_editable_chart(held.charts[BASIC], BASIC).tables[1].values[0] == NEW_CLIP
    with pytest.raises(ActionChartError, match="no changes"):
        save(chart_bytes(), linked=linked)
    assert read_chart_mod(folder) == held
    with pytest.raises(ActionChartError, match="no changes"):
        save(chart_bytes(), title="No change", linked=(LinkedClipChange(BASIC, "absent.paa", NEW_CLIP),))
    assert not (folder.parent / "No change").exists()


def test_resuming_merges_sibling_updates_but_refuses_a_stale_active_chart(mods):
    save, index = mods
    opened = read_chart_mod(save(_rate(1.25)).folder)
    assert not opened.loose and opened.data_for_path(PATH.upper().replace("/", "\\")) == _rate(1.25)
    assert opened.data_for_path(BASIC) is None
    save(_rate(1.5), entry=index.entry_for_path(BASIC))
    save(_rate(1.75), source_mod=opened)
    for keep in (True, False):
        with pytest.raises(ActionChartError, match="changed since you opened"):
            save(_rate(2.0), source_mod=opened, keep_existing=keep)
    assert read_chart_mod(opened.folder).charts == {PATH: _rate(1.75), BASIC: _rate(1.5)}
    copy = save(_rate(2.0), source_mod=opened, title="Copy")
    assert read_chart_mod(copy.folder).charts == {PATH: _rate(2.0)}


def test_loose_mod_reopens_as_a_source_only(tmp_path):
    from cdmw.services.action_chart_edit_service import CDMW_GENERATOR, mod_destination

    folder = tmp_path / "Loose"
    (folder / PATH).parent.mkdir(parents=True)
    (folder / PATH).write_bytes(chart_bytes())
    (folder / "manifest.json").write_text(json.dumps({"generator": CDMW_GENERATOR, "name": "Loose"}))
    opened = read_chart_mod(folder)
    assert opened.loose and opened.data_for_path(PATH) == chart_bytes()
    with pytest.raises(ActionChartError, match="another kind of mod"):
        mod_destination(tmp_path, opened.title)


@pytest.mark.parametrize("existing", [True, False])
def test_publish_refuses_another_editors_export_during_preparation(mods, existing):
    save, _ = mods
    if existing:
        save(_rate(1.25))
    written = []

    def on_log(_message):
        if not written:
            written.append(save(_rate(1.5)).folder)

    with pytest.raises(ActionChartError, match="changed during export"):
        save(_rate(2.0), on_log=on_log)
    assert read_chart_mod(written[0]).charts == {PATH: _rate(1.5)}


def test_editor_preserves_unmodified_speed_settings_and_invalidates_changed_sets(mods, tmp_path):
    save, index = mods
    factors = SpeedFactors(kinds={"attack": 2.0})
    folder = export_speed_profile(index, _read, [PATH, BASIC], factors, parent=tmp_path / "mods", title="Moves").folder
    opened = read_chart_mod(folder)
    save(opened.charts[PATH], source_mod=opened)
    assert speed_mod_summary(folder).profile["sets"] == sorted([PATH, BASIC])
    save(_rate(1.5), source_mod=opened)
    summary = speed_mod_summary(folder)
    assert summary.factors == {PATH: None, BASIC: factors.to_data()}
    assert summary.profile is None and summary.derived
    save(_rate(1.5), linked=(LinkedClipChange(BASIC, CLIPS[0], NEW_CLIP),))
    assert speed_mod_summary(folder).factors == {PATH: None, BASIC: None}


def test_reopen_refuses_an_archive_that_cannot_round_trip(mods, monkeypatch, stored):
    from cdmw.core import archive_format

    save, _ = mods
    folder = save(_rate(1.25)).folder
    entries = archive_format.parse_archive_pamt(folder / "0036" / "0.pamt")
    for extra, message in [(PATH.upper(), "given twice"), ("other.bin", "not an editable action chart")]:
        monkeypatch.setattr(archive_format, "parse_archive_pamt", lambda _path: [*entries, stored(extra, b"")])
        with pytest.raises(ActionChartError, match=message):
            read_chart_mod(folder)
    manifest = folder / "manifest.json"
    content = json.loads(manifest.read_text(encoding="utf-8"))
    content["archive_group"] = "invalid"
    manifest.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ActionChartError, match="not an action chart mod"):
        read_chart_mod(folder)
