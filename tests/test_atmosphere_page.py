"""Headless Qt tests of Prefabs & World > Atmosphere & Weather (owned fixtures, no game)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import struct
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.domain.atmosphere import catalog
from cdmw.services import atmosphere_service as service
from tests.atmosphere_builder import LIGHT_PRESET_XML, POSTPROCESS_XML, build_environment_prefab
from tests.test_atmosphere_service import FLASHBACK, OUTDOOR, TORNADO, WEATHER, _entry


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _payloads():
    return {
        WEATHER: build_environment_prefab(),
        OUTDOOR: build_environment_prefab(weather={"_cloudiness": struct.pack("<f", 0.25)},
                                          post={"_filmGrainRatio": struct.pack("<f", 0.1)}),
        FLASHBACK: build_environment_prefab(with_weather=False),
        TORNADO: build_environment_prefab(with_post=False),
        catalog.POSTPROCESS_XML: POSTPROCESS_XML,
        catalog.LIGHT_PRESET_XML: LIGHT_PRESET_XML,
    }


def _located(tmp_path: Path):
    payloads = _payloads()
    entries = [_entry(tmp_path / "game", path, "dlc/dlc_01/0000" if path == TORNADO else "0000") for path in payloads]
    entries.append(_entry(tmp_path / "game", "texture/moon.dds", "0002"))
    entries.append(_entry(tmp_path / "game", "effect/binary__/releasebin/fx_weather_a__rain.pae", "0007"))
    return service.locate_atmosphere_entries(entries), payloads


@pytest.fixture
def library(tmp_path):
    located, payloads = _located(tmp_path)
    return service.load_atmosphere_library(located, lambda entry: payloads[entry.path])


@pytest.fixture
def page(app, tmp_path, library):
    from cdmw.ui.prefabs_world.atmosphere_page import AtmosphereActions, AtmospherePage

    exported = []
    actions = AtmosphereActions(export=exported.append, draft_path=tmp_path / "draft.json")
    widget = AtmospherePage(actions)
    widget.exported = exported
    widget.set_library(library)
    app.processEvents()
    yield widget
    widget.shutdown()
    widget.deleteLater()
    app.processEvents()


def _wait_preview(app, page) -> None:
    for _ in range(50):
        page.preview.wait_idle(200)
        app.processEvents()
        if page.preview.shipped_label.pixmap() is not None and not page.preview.shipped_label.pixmap().isNull():
            return
    raise AssertionError("the preview never finished")


def test_five_sections_show_set_and_inherited_values(app, page) -> None:
    assert [page.sections.tabText(index) for index in range(page.sections.count())] == [
        title for _key, title in catalog.SECTIONS]
    assert page.select_file(WEATHER)
    cloudiness = page.find_row("WeatherConstant._cloudiness")
    assert cloudiness is not None and cloudiness.text(1) == "0.5" and cloudiness.text(2).startswith("Set")
    wind = page.find_row("WeatherConstant._windSpeed")
    assert "check flag stored off" in wind.text(2)
    from PySide6.QtCore import Qt

    from cdmw.ui.prefabs_world.atmosphere_page import COLUMN_OVERRIDE

    assert wind.checkState(COLUMN_OVERRIDE) == Qt.CheckState.PartiallyChecked
    rain = page.find_row("WeatherConstant._precipitation")
    assert rain.text(2) == "Inherited / not set in this preset" and rain.text(1) == "—"
    post = page.find_row("ScenePostProcessing._filmGrainRatio")
    assert post is not None and page.trees[catalog.POST].indexOfTopLevelItem(post.parent()) >= 0
    light = page.find_row("light:Lux.Sun.Value", catalog.LIGHT_PRESET_XML)
    assert light is not None and page.trees[catalog.LIGHTS].indexOfTopLevelItem(light.parent()) >= 0
    assert page.find_row("light:Lumen.Candlelight.ColorTemperature").icon(1).isNull() is False  # Kelvin swatch
    color = page.find_row("WeatherConstant._mieScatterColor")
    assert color.text(1) == "#ff2419ff" and not color.icon(1).isNull()


def test_editing_a_field_records_the_edit_and_refuses_bad_text(app, page) -> None:
    page.select_file(WEATHER)
    assert page.set_value_text(WEATHER, "WeatherConstant._cloudiness", "float", "0.9")
    assert page.edits.of(WEATHER)["values"] == {"WeatherConstant._cloudiness": 0.9}
    assert page.find_row("WeatherConstant._cloudiness").text(2).startswith("Edited (shipped 0.5)")
    assert "1 edited" in page.preset_list.currentItem().text()
    assert not page.set_value_text(WEATHER, "WeatherConstant._cloudiness", "float", "cloudy")
    assert page.edits.of(WEATHER)["values"]["WeatherConstant._cloudiness"] == 0.9
    assert page.set_value_text(WEATHER, "WeatherConstant._cloudiness", "float", "0.5")  # back to shipped
    assert page.edits.is_empty


def test_preview_math_runs_off_the_ui_thread_and_follows_edits(app, page) -> None:
    page.select_file(WEATHER)
    _wait_preview(app, page)
    before = page.preview.completed_requests
    page.set_value_text(WEATHER, "ScenePostProcessing._exposureCompensation", "float", "2")
    _wait_preview(app, page)
    assert page.preview.completed_requests > before
    shipped, edited = page.preview.grades()
    assert shipped.exposure == 0.25 and edited.exposure == 2.0
    # Exposure is not part of the curve, so the curves agree and the graded images do not.
    assert page.preview.plot.edited == page.preview.plot.shipped
    assert page.preview.shipped_label.pixmap().toImage() != page.preview.edited_label.pixmap().toImage()
    image = tmp = Path(page.actions.draft_path).parent / "shot.png"
    from PySide6.QtGui import QColor, QImage

    shot = QImage(64, 32, QImage.Format.Format_RGB888)
    shot.fill(QColor(120, 80, 40))
    assert shot.save(str(image))
    page.preview.load_screenshot(str(tmp))
    _wait_preview(app, page)
    assert page.preview.last_error == ""
    page.preview.load_screenshot(str(tmp.with_name("missing.png")))
    for _ in range(20):
        page.preview.wait_idle(200)
        app.processEvents()
    assert "could not be read" in page.preview.last_error


def test_compare_and_batch_apply(app, page) -> None:
    page.compare_left.setCurrentIndex(page.compare_left.findData(WEATHER))
    page.compare_right.setCurrentIndex(page.compare_right.findData(OUTDOOR))
    keys = {row.key for row in page.diff_rows()}
    assert "WeatherConstant._cloudiness" in keys
    assert page.compare_table.rowCount() == len(page.diff_rows())
    page.set_checked([WEATHER, OUTDOOR, FLASHBACK])
    outcomes = page.apply_batch("WeatherConstant._cloudiness", 0.0, page.checked_paths())
    assert sorted(item.outcome for item in outcomes) == sorted([service.SET, service.SET, service.NOT_DECLARED])
    assert page.batch_results.count() == 3
    assert "WeatherConstant._cloudiness" not in {row.key for row in page.diff_rows()}
    page.set_checked([WEATHER, OUTDOOR])
    page.apply_starter(catalog.STARTERS[0])
    assert page.edits.of(OUTDOOR)["values"]["ScenePostProcessing._filmGrainRatio"] == 0.0
    assert page.batch_field.findData("ScenePostProcessing._filmGrainRatio") >= 0


def test_recipes_drafts_and_export_request(app, page, tmp_path, library) -> None:
    from cdmw.ui.prefabs_world.atmosphere_page import AtmosphereActions, AtmospherePage

    page.set_value_text(WEATHER, "WeatherConstant._cloudiness", "float", "0.75")
    page.swap_texture(WEATHER, "texture:WeatherConstant._climateTexture1", "texture/climate_texture_2.dds")
    text = page.recipe_text()
    assert page.flush_draft()
    assert (tmp_path / "draft.json").is_file()
    page._export()
    assert page.exported and page.exported[0].to_data() == page.edits.to_data()

    other = AtmospherePage(AtmosphereActions(draft_path=tmp_path / "draft.json"))
    try:
        other.set_library(library)
        assert other.draft_banner.isVisibleTo(other)
        other.recover_draft()
        assert other.edits.to_data() == page.edits.to_data()
        fresh = AtmospherePage(AtmosphereActions())
        fresh.set_library(library)
        assert fresh.import_recipe_text(text) == ()
        assert fresh.edits.to_data() == page.edits.to_data()
        fresh.shutdown()
        fresh.deleteLater()
    finally:
        other.shutdown()
        other.deleteLater()
        app.processEvents()


def test_override_column_adds_and_removes_values(app, page, library) -> None:
    from PySide6.QtCore import Qt

    from cdmw.ui.prefabs_world.atmosphere_page import COLUMN_OVERRIDE

    page.select_file(OUTDOOR)
    row = page.find_row("ScenePostProcessing._vignettingRatio")
    assert row.flags() & Qt.ItemFlag.ItemIsUserCheckable and row.checkState(COLUMN_OVERRIDE) == Qt.CheckState.Unchecked
    row.setCheckState(COLUMN_OVERRIDE, Qt.CheckState.Checked)  # the person ticks Override
    app.processEvents()  # the page acts one event-loop turn later
    own = page.edits.of(OUTDOOR)
    assert own["presence"] == {"ScenePostProcessing._vignettingRatio": True}
    assert own["values"]["ScenePostProcessing._vignettingRatio"] == pytest.approx(0.3)  # seeded from weather.prefab
    row = page.find_row("ScenePostProcessing._vignettingRatio")
    assert row.text(2) == "Override: added by this mod" and row.flags() & Qt.ItemFlag.ItemIsEditable
    assert page.set_value_text(OUTDOOR, "ScenePostProcessing._vignettingRatio", "float", "0")
    film = page.find_row("ScenePostProcessing._filmGrainRatio")
    film.setCheckState(COLUMN_OVERRIDE, Qt.CheckState.Unchecked)  # remove a value the preset sets
    app.processEvents()
    assert page.edits.of(OUTDOOR)["presence"]["ScenePostProcessing._filmGrainRatio"] is False
    assert page.find_row("ScenePostProcessing._filmGrainRatio").text(2).startswith("Inherited: removed by this mod")
    assert service.check_edits(library, page.edits) == ()
    built = {item.path: item for item in service.build_outputs(library, page.edits)}
    from cdmw.core.environment_prefab import read_environment_prefab

    rebuilt = read_environment_prefab(built[OUTDOOR].data)
    assert rebuilt.field("ScenePostProcessing._vignettingRatio").value == 0.0
    assert not rebuilt.field("ScenePostProcessing._filmGrainRatio").present
    assert not page.set_override(OUTDOOR, "WeatherComponent._priority", False)  # a component's own member
    assert not page.set_override(OUTDOOR, "WeatherConstant._mieScatterColor", True)  # an unseen colour
    page.reset_value(OUTDOOR, "ScenePostProcessing._vignettingRatio")
    assert "ScenePostProcessing._vignettingRatio" not in page.edits.of(OUTDOOR)["presence"]
    page.batch_override_box.setChecked(True)
    page.set_checked([OUTDOOR, WEATHER])
    outcomes = page.apply_batch("WeatherConstant._precipitation", 0.2, page.checked_paths(),
                                override=page.batch_override())
    assert {item.outcome for item in outcomes} == {service.ADDED}


def test_typing_in_a_value_cell_commits_through_the_real_editor(app, page) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLineEdit

    page.show()
    page.select_file(WEATHER)
    page.sections.setCurrentIndex(0)
    tree = page.trees[catalog.WEATHER]
    row = page.find_row("WeatherConstant._cloudiness")
    tree.scrollToItem(row)
    tree.setCurrentItem(row, 1)
    tree.editItem(row, 1)
    app.processEvents()
    editor = tree.viewport().findChild(QLineEdit) or tree.findChild(QLineEdit)
    assert editor is not None
    editor.selectAll()
    QTest.keyClicks(editor, "0.65")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    for _ in range(5):
        app.processEvents()
    assert page.edits.of(WEATHER)["values"] == {"WeatherConstant._cloudiness": 0.65}
    assert page.find_row("WeatherConstant._cloudiness").text(1) == "0.65"
    # The switched-off wind speed: ticking Override switches it on.
    wind = page.find_row("WeatherConstant._windSpeed")
    from cdmw.ui.prefabs_world.atmosphere_page import COLUMN_OVERRIDE

    wind.setCheckState(COLUMN_OVERRIDE, Qt.CheckState.Checked)
    app.processEvents()
    assert page.edits.of(WEATHER)["presence"] == {"WeatherConstant._windSpeed": True}
    assert page.find_row("WeatherConstant._windSpeed").text(2).startswith("Override: switched on")
    page.hide()


def test_loading_and_failure_states(app) -> None:
    from cdmw.ui.prefabs_world.atmosphere_page import AtmosphereActions, AtmospherePage

    retried = []
    widget = AtmospherePage(AtmosphereActions(reload=lambda: retried.append(1)))
    try:
        widget.show_loading("Reading…")
        assert widget.loading and widget.body.currentIndex() == 0 and not widget.export_button.isEnabled()
        widget.show_load_error("no game folder")
        assert not widget.loading and "no game folder" in widget.message.text()
        widget.retry_button.click()
        assert retried == [1]
    finally:
        widget.shutdown()
        widget.deleteLater()
        app.processEvents()


class _Shell:
    """Just enough of the main window for the Archive Browser mixin; runs tasks at once."""

    def __init__(self, settings_path: Path) -> None:
        self.settings_file_path = settings_path
        self.worker_thread = None
        self.messages: list[str] = []

    def set_status_message(self, text, error=False) -> None:
        self.messages.append(str(text))

    def _run_utility_task(self, *, status_message, on_error, task, on_complete, **_options) -> None:
        try:
            result = task(lambda _text: None, None)
        except Exception as exc:  # noqa: BLE001 - mirrors the shell's worker
            on_error(str(exc))
            return
        on_complete(result)


def test_the_tab_is_lazy_and_reads_only_the_presets(app, tmp_path, monkeypatch) -> None:
    """Creating Prefabs & World reads nothing; showing it reads only the presets (no chart or rig work)."""

    import cdmw.services.action_chart_edit_service as charts
    import cdmw.ui.archive_browser.atmosphere_actions as actions_module
    from cdmw.ui.archive_browser.atmosphere_actions import ArchiveAtmosphereActionsMixin
    from cdmw.ui.archive_browser.ship_parts_actions import ArchiveShipPartsActionsMixin

    located, payloads = _located(tmp_path)
    looked_up = []

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("Prefabs & World must not read the action charts")

    monkeypatch.setattr(charts, "chart_archive_index", _forbidden)
    monkeypatch.setattr(actions_module, "find_atmosphere_entries",
                        lambda root, **_kwargs: looked_up.append(root) or located)
    monkeypatch.setattr(actions_module, "_read", lambda entry: payloads[entry.path])

    class Host(ArchiveAtmosphereActionsMixin, ArchiveShipPartsActionsMixin):
        def __init__(self) -> None:
            self.shell = _Shell(tmp_path / "cdmw.cfg")

        def _action_chart_root(self) -> str:
            return str(tmp_path / "game")

    host = Host()
    workspace = host.create_prefabs_world_workspace()
    try:
        assert looked_up == [] and workspace.atmosphere.library is None
        assert workspace.page_keys == ["atmosphere", "ship_parts", "speed_prefabs"]
        workspace.show()
        app.processEvents()
        assert looked_up == [str(tmp_path / "game")]
        assert workspace.atmosphere.library is not None and len(workspace.atmosphere.library.presets) == 4
        workspace.hide()
        workspace.show()
        app.processEvents()
        assert len(looked_up) == 1  # read once per game folder
        assert host._atmosphere_draft_path() == tmp_path / "drafts" / "atmosphere_weather_draft.json"
    finally:
        workspace.atmosphere.shutdown()
        workspace.deleteLater()
        app.processEvents()
