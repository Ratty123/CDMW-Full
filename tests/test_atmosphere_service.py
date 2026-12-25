"""Atmosphere & Weather service: lookup, edits, diff, batch apply, recipes, drafts, export and reopen.

Every file is an owned synthetic fixture; exports go to ``tmp_path`` only.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from cdmw.domain.atmosphere import catalog
from cdmw.models import ArchiveEntry
from cdmw.services import atmosphere_service as service
from tests.atmosphere_builder import LIGHT_PRESET_XML, POSTPROCESS_XML, build_environment_prefab

WEATHER = "object/bin__/prefab/preset/weather.prefab"
OUTDOOR = "object/bin__/preset/weatherpostprocess/preset_outdoor_normal_01.prefab"
FLASHBACK = "object/bin__/preset/weatherpostprocess/preset_flashback_cool.prefab"
TORNADO = "object/bin__/cd_gimmick/effect_gimmick/ocean_tornado.prefab"


def _entry(root: Path, path: str, package: str = "0000") -> ArchiveEntry:
    folder = root / package
    folder.mkdir(parents=True, exist_ok=True)
    return ArchiveEntry(path, folder / "0.pamt", folder / "0.paz", 0, 1, 1, 0, 0)


@pytest.fixture
def library(tmp_path):
    payloads = {
        WEATHER: build_environment_prefab(),
        OUTDOOR: build_environment_prefab(weather={"_cloudiness": struct.pack("<f", 0.25)},
                                          post={"_filmGrainRatio": struct.pack("<f", 0.1)}),
        FLASHBACK: build_environment_prefab(with_weather=False),
        TORNADO: build_environment_prefab(with_post=False),
        catalog.POSTPROCESS_XML: POSTPROCESS_XML,
        catalog.LIGHT_PRESET_XML: LIGHT_PRESET_XML,
    }
    game = tmp_path / "game"
    entries = [_entry(game, path, "dlc/dlc_01/0000" if path == TORNADO else "0000") for path in payloads]
    entries.append(_entry(game, "texture/moon.dds", "0002"))
    entries.append(_entry(game, "effect/binary__/releasebin/fx_weather_a__rain.pae", "0007"))
    entries.append(_entry(game, "object/elsewhere/castle.prefab"))
    located = service.locate_atmosphere_entries(entries)
    assert "object/elsewhere/castle.prefab" not in located
    reads: list[str] = []

    def read(entry):
        reads.append(entry.path)
        return payloads[entry.path]

    lib = service.load_atmosphere_library(located, read)
    assert sorted(reads) == sorted(payloads)  # only the studio's own files are read
    return lib


def test_library_reads_only_the_known_files_and_names_the_missing(library) -> None:
    assert len(library.presets) == 4
    assert len(library.missing) == len(catalog.PRESET_PATHS) - 4
    assert library.file(TORNADO).dlc and not library.file(WEATHER).dlc
    assert "texture/moon.dds" in library.textures
    assert library.particles == ("effect/binary__/releasebin/fx_weather_a__rain.pae",)
    assert library.file(catalog.LIGHT_PRESET_XML).xml is not None


def test_batch_apply_sets_what_is_stored_and_explains_the_rest(library) -> None:
    edits = service.AtmosphereEdits()
    outcomes = service.batch_apply(library, edits, [WEATHER, OUTDOOR, FLASHBACK], "WeatherConstant._cloudiness", 0.0)
    by_path = {item.path: item.outcome for item in outcomes}
    assert by_path[WEATHER] == service.SET and by_path[OUTDOOR] == service.SET
    assert by_path[FLASHBACK] == service.NOT_DECLARED
    outcomes = service.batch_apply(library, edits, [WEATHER], "WeatherConstant._precipitation", 0.5)
    assert outcomes[0].outcome == service.INHERITED
    with_override = service.batch_apply(library, edits, [WEATHER], "WeatherConstant._precipitation", 0.5,
                                        override=True)
    assert with_override[0].outcome == service.ADDED
    assert edits.of(WEATHER)["presence"] == {"WeatherConstant._precipitation": True}
    bad = service.batch_apply(library, edits, [WEATHER], "WeatherConstant._cloudiness", "cloudy")
    assert "finite number" in bad[0].outcome
    # weather.prefab stores _windSpeed with its check flag stored off (00).
    off = service.batch_apply(library, edits, [WEATHER], "WeatherConstant._windSpeed", 4.0)
    assert off[0].outcome == service.SET_CHECK_OFF and off[0].changed
    on = service.batch_apply(library, edits, [WEATHER], "WeatherConstant._windSpeed", 4.0, override=True)
    assert on[0].outcome == service.SWITCHED_ON
    assert edits.of(WEATHER)["presence"]["WeatherConstant._windSpeed"] is True


def test_starters_and_copy_from_another_preset(library) -> None:
    edits = service.AtmosphereEdits()
    outcomes = service.apply_starter(library, edits, catalog.STARTERS[0], [WEATHER, OUTDOOR])
    assert edits.of(WEATHER)["values"]["ScenePostProcessing._filmGrainRatio"] == 0.0
    assert edits.of(OUTDOOR)["values"]["ScenePostProcessing._filmGrainRatio"] == 0.0
    assert any(item.outcome == service.INHERITED for item in outcomes)  # OUTDOOR inherits its vignette
    copied = service.AtmosphereEdits()
    service.copy_preset_values(library, copied, WEATHER, OUTDOOR)
    assert copied.of(OUTDOOR)["values"]["WeatherConstant._cloudiness"] == 0.5


def test_diff_shows_edited_and_inherited_values(library) -> None:
    edits = service.AtmosphereEdits()
    edits.set_value(OUTDOOR, "WeatherConstant._cloudiness", 0.5)
    rows = {row.key: row for row in service.diff_presets(library, WEATHER, OUTDOOR, edits)}
    assert "WeatherConstant._cloudiness" not in rows  # equal once edited
    assert rows["ScenePostProcessing._vignettingRatio"].right_set is False
    everything = service.diff_presets(library, WEATHER, OUTDOOR, edits, only_different=False)
    assert any(row.key == "WeatherConstant._cloudiness" for row in everything)


def test_edits_json_round_trip_and_refuse_strangers() -> None:
    edits = service.AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._mieScatterColor", "#102030ff")
    edits.set_value(WEATHER, "WeatherConstant._seedPoint", (1.0, 2.0))
    edits.set_presence(WEATHER, "WeatherConstant._rain", True)
    edits.set_texture(WEATHER, "texture:WeatherConstant._climateTexture1", "texture/x.dds")
    edits.set_texture_file("texture/moon.dds", "C:/mods/moon.dds")
    again = service.AtmosphereEdits.from_data(json.loads(json.dumps(edits.to_data())))
    assert again.to_data() == edits.to_data()
    assert edits.count() == 5
    edits.clear_value(WEATHER, "WeatherConstant._mieScatterColor")
    edits.set_presence(WEATHER, "WeatherConstant._rain", None)
    edits.set_texture(WEATHER, "texture:WeatherConstant._climateTexture1", None)
    edits.set_value(WEATHER, "WeatherConstant._seedPoint", (1.0, 2.0))
    assert edits.edited_paths() == (WEATHER,)
    for bad in ({"files": {"object/elsewhere.prefab": {}}}, {"version": 2},
                {"files": {WEATHER: {"presence": {"k": "yes"}}}}, {"texture_files": {"texture/other.dds": "x"}}):
        with pytest.raises(service.AtmosphereError):
            service.AtmosphereEdits.from_data(bad)


def test_recipe_round_trip_warns_when_a_source_changed(library) -> None:
    edits = service.AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._cloudiness", 0.75)
    edits.set_texture_file("texture/moon.dds", "C:/Users/someone/moon.dds")
    text = service.recipe_to_json(edits, library, title="Mine")
    assert "someone" not in text  # local file paths stay on this computer
    edits.set_texture_file("texture/moon.dds", None)
    again, warnings = service.recipe_from_json(text, library)
    assert again.to_data() == edits.to_data() and warnings == ()
    changed = json.loads(text)
    changed["sources"][WEATHER] = "0" * 64
    _again, warnings = service.recipe_from_json(json.dumps(changed), library)
    assert warnings and "changed since" in warnings[0]
    with pytest.raises(service.AtmosphereError):
        service.recipe_from_json('{"format": "something else"}', library)


def test_drafts_survive_and_an_empty_one_is_removed(tmp_path) -> None:
    path = tmp_path / "drafts" / "atmosphere.json"
    assert service.load_draft(path) is None
    edits = service.AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._cloudiness", 0.75)
    service.save_draft(edits, path)
    assert service.load_draft(path).to_data() == edits.to_data()
    service.save_draft(service.AtmosphereEdits(), path)
    assert not path.exists()
    path.write_text("not json", encoding="utf-8")
    assert service.load_draft(path) is None


def test_build_applies_values_xml_and_textures_and_refuses_what_it_cannot(library, tmp_path) -> None:
    edits = service.AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._cloudiness", 0.75)
    edits.set_texture(WEATHER, "texture:WeatherConstant._climateTexture1", "texture/climate_texture_2.dds")
    edits.set_value(catalog.LIGHT_PRESET_XML, "light:Lux.Sun.Value", 1200)
    edits.set_value(catalog.POSTPROCESS_XML, "texture:material:PostProcessSky._moonTexture", "texture/my_moon.dds")
    outputs = {item.path: item for item in service.build_outputs(library, edits)}
    assert set(outputs) == {WEATHER, catalog.LIGHT_PRESET_XML, catalog.POSTPROCESS_XML}
    from cdmw.core.environment_prefab import read_environment_prefab

    rebuilt = read_environment_prefab(outputs[WEATHER].data)
    assert rebuilt.field("WeatherConstant._cloudiness").value == 0.75
    assert rebuilt.texture("texture:WeatherConstant._climateTexture1").path == "texture/climate_texture_2.dds"
    assert b'Value="1200"' in outputs[catalog.LIGHT_PRESET_XML].data
    assert service.check_edits(library, edits) == ()
    edits.set_value(WEATHER, "WeatherConstant._precipitation", 0.5)  # inherited, no Override
    problems = service.check_edits(library, edits)
    assert problems and "inherited" in problems[0]
    edits.clear_value(WEATHER, "WeatherConstant._precipitation")
    # A replacement DDS is not shipped yet (DMM needs its mip sizes and flags normalised): refused.
    edits.set_texture_file("texture/moon.dds", str(tmp_path / "moon.dds"))
    assert any("not exported" in line for line in service.check_edits(library, edits))
    with pytest.raises(service.AtmosphereError, match="Edit the texture in Textures"):
        service.build_outputs(library, edits)


def test_export_writes_a_dmm_mod_that_reopens(library, tmp_path) -> None:
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.core.environment_prefab import read_environment_prefab

    edits = service.AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._cloudiness", 0.75)
    edits.set_value(TORNADO, "WeatherConstant._windSpeed", 3.0)
    edits.set_value(catalog.LIGHT_PRESET_XML, "light:Lux.Sun.Value", 1200)
    parent = tmp_path / "mods"
    result = service.export_atmosphere_mod(library, edits, parent=parent, title="Clear Weather", make_zip=True)
    assert result.folder == parent / result.folder.name and not result.replaced
    assert result.dlc_paths == (TORNADO,)
    assert result.zip_path is not None and result.zip_path.is_file()
    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"] == service.GENERATOR and manifest["dlc_only"] == [TORNADO]
    assert manifest[service.ATMOSPHERE_MANIFEST_KEY] == edits.to_data()
    packaged = {entry.path: read_archive_entry_data(entry)[0]
                for entry in parse_archive_pamt(result.folder / manifest["archive_group"] / "0.pamt")}
    assert set(packaged) == {WEATHER, TORNADO, catalog.LIGHT_PRESET_XML}
    assert read_environment_prefab(packaged[WEATHER]).field("WeatherConstant._cloudiness").value == 0.75
    reopened, details = service.read_atmosphere_mod(result.folder)
    assert reopened.to_data() == edits.to_data() and details["title"] == "Clear Weather"
    again = service.export_atmosphere_mod(library, edits, parent=parent, title="Clear Weather")
    assert again.replaced
    (parent / "Foreign Mod").mkdir()
    with pytest.raises(service.AtmosphereError, match="not an atmosphere mod"):
        service.export_atmosphere_mod(library, edits, parent=parent, title="Foreign Mod")
    with pytest.raises(service.AtmosphereError, match="change nothing"):
        service.export_atmosphere_mod(library, service.AtmosphereEdits(), parent=parent, title="Empty")


def test_value_text_round_trips() -> None:
    for kind, value in (("float", 0.25), ("int", 7), ("bool", True), ("float3", (1.0, 2.5, -3.0)),
                        ("color", (1, 2, 3, 4))):
        text = service.value_text(kind, value)
        assert service.parse_value_text(kind, text) == value
    with pytest.raises(service.AtmosphereError):
        service.parse_value_text("float", "abc")
