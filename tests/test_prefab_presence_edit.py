"""Presence-mask authoring: add or remove one fixed-width member of a stated pointee.

The oracle that does not trust the writer: removing a value the file ships and
adding the same bytes back must give back the shipped file exactly. Synthetic
fixtures here; the ``real_game`` test runs the same oracle over all 32 presets.
"""

from __future__ import annotations

import struct

import pytest

from cdmw.core import prefab_presence_edit as presence
from cdmw.core.environment_prefab import build_environment_prefab, read_environment_prefab
from cdmw.core.prefab_binary import decode_prefab_binary
from cdmw.core.prefab_presence_edit import PrefabPresenceError, apply_presence_changes, set_member_presence
from tests.atmosphere_builder import build_environment_prefab as build_fixture


def _oracle(data: bytes) -> int:
    """Every presence-editable field: remove + re-add (shipped) or add + remove (inherited) is exact."""

    preset = read_environment_prefab(data)
    done = 0
    for field in preset.fields:
        if not field.presence_editable:
            continue
        _base, _, number = field.key.partition("#")
        occurrence = int(number) - 1 if number else 0
        if field.present:
            raw = data[field.offset:field.offset + field.size]
            removed = set_member_presence(data, field.owner_type, field.member, None, occurrence=occurrence)
            assert len(removed) == len(data) - field.size, field.key
            assert set_member_presence(removed, field.owner_type, field.member, raw, occurrence=occurrence) == data, \
                field.key
        elif field.kind != "color":
            added = set_member_presence(data, field.owner_type, field.member, b"\x00" * field.size,
                                        occurrence=occurrence)
            assert len(added) == len(data) + field.size, field.key
            assert set_member_presence(added, field.owner_type, field.member, None, occurrence=occurrence) == data, \
                field.key
        done += 1
    # The check companions too: each is a one-byte inline member the writer must splice exactly.
    document = decode_prefab_binary(data)
    counts: dict[str, int] = {}
    for layout in sorted(document.pointee_layouts, key=lambda item: item.start):
        if layout.type_name not in presence.PRESENCE_TYPES:
            continue
        occurrence = counts.get(layout.type_name, 0)
        counts[layout.type_name] = occurrence + 1
        for span in layout.members:
            if not span.name.startswith("_check__"):
                continue
            if span.selected:
                raw = data[span.start:span.end]
                removed = set_member_presence(data, layout.type_name, span.name, None, occurrence=occurrence)
                assert set_member_presence(removed, layout.type_name, span.name, raw, occurrence=occurrence) == data
            else:
                added = set_member_presence(data, layout.type_name, span.name, b"\x00", occurrence=occurrence)
                assert set_member_presence(added, layout.type_name, span.name, None, occurrence=occurrence) == data
            done += 1
    return done


def test_remove_and_re_add_every_field_gives_back_the_same_bytes() -> None:
    assert _oracle(build_fixture()) >= 12


def test_adding_a_value_sets_its_bit_and_moves_everything_after() -> None:
    data = build_fixture()
    before = decode_prefab_binary(data)
    added = apply_presence_changes(data, {"WeatherConstant._precipitation": True}, {"WeatherConstant._precipitation": 0.8})
    after = decode_prefab_binary(added)
    assert after.walk_complete and after.reading == before.reading
    assert len(after.pointers) == len(before.pointers)
    layout = next(item for item in after.pointee_layouts if item.type_name == "WeatherConstant")
    span = layout.member("_precipitation")
    assert span.selected and struct.unpack("<f", added[span.start:span.end])[0] == pytest.approx(0.8)
    old = next(item for item in before.pointee_layouts if item.type_name == "WeatherConstant")
    assert layout.mask == old.mask | (1 << span.index)
    preset = read_environment_prefab(added)
    assert preset.field("WeatherConstant._precipitation").present
    # The _check__ companion is left alone: a value-without-check shape, as shipped presets have.
    assert preset.field("WeatherConstant._precipitation").check == "absent"
    # Everything else reads as it did, including the post-processing values after the splice.
    shipped = read_environment_prefab(data).values()
    assert {key: value for key, value in preset.values().items() if key != "WeatherConstant._precipitation"} == shipped


def test_removing_a_value_makes_it_inherited() -> None:
    data = build_fixture()
    removed = apply_presence_changes(data, {"ScenePostProcessing._filmGrainRatio": False}, {})
    preset = read_environment_prefab(removed)
    assert not preset.field("ScenePostProcessing._filmGrainRatio").present
    assert len(removed) == len(data) - 4
    assert preset.field("ScenePostProcessing._vignettingRatio").value == pytest.approx(0.3)


def test_build_adds_removes_and_sets_in_one_call() -> None:
    data = build_fixture()
    out = build_environment_prefab(
        data,
        presence={"WeatherConstant._rain": True, "WeatherConstant._cloudiness": False,
                  "WeatherConstant._windSpeed": True},  # already set: stays, takes its new value
        values={"WeatherConstant._rain": 0.4, "WeatherConstant._windSpeed": 5.0, "WeatherConstant._cloudiness": 1.0},
        textures={"texture:WeatherConstant._climateTexture1": "texture/climate_texture_2.dds"},
    )
    preset = read_environment_prefab(out)
    assert preset.field("WeatherConstant._rain").value == pytest.approx(0.4)
    assert not preset.field("WeatherConstant._cloudiness").present
    assert preset.field("WeatherConstant._windSpeed").value == 5.0
    # Override switched it on: the stored 00 check is gone (the value-only shape shipped presets have).
    assert read_environment_prefab(data).field("WeatherConstant._windSpeed").check == "stored"
    assert preset.field("WeatherConstant._windSpeed").check == "absent"
    assert preset.texture("texture:WeatherConstant._climateTexture1").path == "texture/climate_texture_2.dds"


@pytest.mark.parametrize("change, values, message", [
    ({"WeatherConstant._precipitation": True}, {}, "Give"),
    ({"WeatherComponent._priority": False}, {}, "cannot be added or removed"),
    ({"WeatherConstant._nothing": True}, {"WeatherConstant._nothing": 1.0}, "not a value"),
    ({"WeatherConstant._precipitation": True}, {"WeatherConstant._precipitation": "wet"}, "finite number"),
])
def test_bad_presence_changes_are_refused(change, values, message) -> None:
    with pytest.raises(Exception, match=message):
        apply_presence_changes(build_fixture(), change, values)


def test_colours_no_shipped_preset_stores_are_not_added() -> None:
    data = build_fixture(weather={"_cloudiness": struct.pack("<f", 0.5)})
    assert not read_environment_prefab(data).field("WeatherConstant._mieScatterColor").present
    with pytest.raises(PrefabPresenceError, match="colour"):
        apply_presence_changes(data, {"WeatherConstant._mieScatterColor": True},
                               {"WeatherConstant._mieScatterColor": "#ffffffff"})
    # A colour the preset already stores can still be removed and put back exactly.
    shipped = build_fixture()
    color = read_environment_prefab(shipped).field("WeatherConstant._mieScatterColor")
    removed = set_member_presence(shipped, "WeatherConstant", "_mieScatterColor", None)
    assert set_member_presence(removed, "WeatherConstant", "_mieScatterColor",
                               shipped[color.offset:color.offset + 4]) == shipped


def test_non_inline_members_and_wrong_widths_are_refused() -> None:
    data = build_fixture()
    with pytest.raises(PrefabPresenceError, match="fixed-width"):
        set_member_presence(data, "WeatherConstant", "_climateTexture1", None)
    with pytest.raises(PrefabPresenceError, match="stores 4 bytes"):
        set_member_presence(data, "WeatherConstant", "_precipitation", b"\x00\x00")
    with pytest.raises(PrefabPresenceError, match="no member"):
        set_member_presence(data, "WeatherConstant", "_missing", b"\x00")
    assert set_member_presence(data, "WeatherConstant", "_cloudiness", struct.pack("<f", 9.0)) == data  # already set


def test_files_the_walk_does_not_pin_down_are_refused(monkeypatch) -> None:
    data = build_fixture()
    document = decode_prefab_binary(data)
    layout = next(item for item in document.pointee_layouts if item.type_name == "ScenePostProcessing")
    broken = bytearray(data)
    struct.pack_into("<I", broken, layout.length_field, 999)
    with pytest.raises(PrefabPresenceError, match="partly read"):
        set_member_presence(bytes(broken), "WeatherConstant", "_precipitation", b"\x00" * 4)
    monkeypatch.setattr(presence, "walk_is_determined", lambda _data: False)
    with pytest.raises(PrefabPresenceError, match="cannot be decided"):
        set_member_presence(data, "WeatherConstant", "_precipitation", b"\x00" * 4)


def test_an_undetermined_length_field_is_refused_not_guessed(monkeypatch) -> None:
    from cdmw.core.prefab_binary_edit import PrefabEditError

    def ambiguous(*_args, **_kwargs):
        raise PrefabEditError("The pointee at 0x10 has 2 possible length fields and the file does not say which")

    monkeypatch.setattr(presence, "affected_length_fields", ambiguous)
    with pytest.raises(PrefabPresenceError, match="possible length fields"):
        set_member_presence(build_fixture(), "WeatherConstant", "_precipitation", b"\x00" * 4)


@pytest.mark.real_game
def test_every_shipped_preset_takes_presence_edits_exactly() -> None:
    from cdmw.domain.atmosphere import catalog
    from tests.test_environment_prefab import _game_files, _pamt_fingerprint

    root, files = _game_files()
    before = _pamt_fingerprint(root)
    operations = 0
    for path in catalog.PRESET_PATHS:
        operations += _oracle(files[path])
    assert operations > 3000
    weather = files["object/bin__/prefab/preset/weather.prefab"]
    added = apply_presence_changes(weather, {"WeatherConstant._precipitation": True, "SeaConstant._choppyScale": True,
                                             "AtmosphereConstant._sunSizeAngle": True},
                                   {"WeatherConstant._precipitation": 0.6, "SeaConstant._choppyScale": 0.5,
                                    "AtmosphereConstant._sunSizeAngle": 0.6})
    preset = read_environment_prefab(added)
    assert preset.state == ""
    assert preset.field("SeaConstant._choppyScale").value == pytest.approx(0.5)
    outdoor = files["object/bin__/preset/weatherpostprocess/preset_outdoor_normal_01.prefab"]
    shipped = read_environment_prefab(outdoor)
    removable = [field.key for field in shipped.present if field.presence_editable][:5]
    removed = apply_presence_changes(outdoor, {key: False for key in removable}, {})
    assert all(not read_environment_prefab(removed).field(key).present for key in removable)
    assert _pamt_fingerprint(root) == before
