"""Environment preset prefabs: Color codec, in-place values, texture swaps, fail-closed writes.

Synthetic fixtures (tests/atmosphere_builder.py) cover the rules; the ``real_game``
tests walk the 32 shipped presets and both XML presets read-only.
"""

from __future__ import annotations

import hashlib
import struct

import pytest

from tests.atmosphere_builder import LIGHT_PRESET_XML, POSTPROCESS_XML, build_environment_prefab
from cdmw.core.environment_prefab import (
    CHECK_ABSENT,
    CHECK_STORED,
    PARTLY_READ,
    EnvironmentPrefabError,
    apply_environment_values,
    read_environment_prefab,
    swap_environment_textures,
)
from cdmw.core.prefab_binary import decode_prefab_binary
from cdmw.domain.archives.prefab_values import (
    color_from_bgra,
    color_from_xml,
    color_to_bgra,
    color_to_xml,
    decode_value,
    describe_value,
    editable_kind,
    encode_value,
)

# --- Color -------------------------------------------------------------------------------


def test_color_is_bgra_in_a_prefab_and_rrggbbaa_in_xml() -> None:
    # preset_boss_rematch_01's _enemyMaskColor against default.xml's (shipped values).
    assert color_from_bgra(bytes.fromhex("1924ffff")) == (0xFF, 0x24, 0x19, 0xFF)
    assert color_to_xml(color_from_bgra(bytes.fromhex("1924ffff"))) == "#ff2419ff"
    assert color_to_bgra("#6f2a2a7f") == bytes.fromhex("2a2a6f7f")
    assert color_from_xml("#6F2A2A7F") == (0x6F, 0x2A, 0x2A, 0x7F)
    assert color_from_xml("#102030") == (0x10, 0x20, 0x30, 0xFF)
    for bad in ("102030ff", "#1020", "#zz2030ff", ""):
        with pytest.raises(ValueError):
            color_from_xml(bad)
    with pytest.raises(ValueError):
        color_to_bgra((256, 0, 0, 0))
    with pytest.raises(ValueError):
        color_to_bgra((1, 2, 3))


def test_color_editing_is_opt_in_and_round_trips() -> None:
    raw = bytes.fromhex("3636e5ff")
    assert editable_kind("Color", raw) == ""  # editors without a colour control see no editor
    assert editable_kind("Color", raw, colors=True) == "color"
    assert editable_kind("Color", raw[:3], colors=True) == ""
    assert decode_value("Color", raw) == (0xE5, 0x36, 0x36, 0xFF)
    assert encode_value("Color", raw, "#e53636ff") == raw
    assert encode_value("Color", raw, (1, 2, 3, 4)) == bytes((3, 2, 1, 4))
    assert describe_value("Color", raw) == "#e53636ff"


# --- reading ------------------------------------------------------------------------------


def test_preset_fields_say_what_is_set_and_what_is_inherited() -> None:
    preset = read_environment_prefab(build_environment_prefab())
    assert preset.state == ""
    assert {"WeatherComponent", "WeatherConstant", "ScenePostProcessingComponent",
            "ScenePostProcessing"} <= set(preset.types)
    cloudiness = preset.field("WeatherConstant._cloudiness")
    assert cloudiness.present and cloudiness.value == 0.5 and cloudiness.check == CHECK_ABSENT
    wind = preset.field("WeatherConstant._windSpeed")
    assert wind.present and wind.check == CHECK_STORED  # the shipped value-and-check shape
    color = preset.field("WeatherConstant._mieScatterColor")
    assert color.kind == "color" and color.value == (0xFF, 0x24, 0x19, 0xFF)
    rain = preset.field("WeatherConstant._precipitation")
    assert not rain.present and rain.value is None and rain.offset == -1 and rain.presence_editable
    # A _check__ companion is a state of its field, never a field of its own.
    assert not any(field.member.startswith("_check__") for field in preset.fields)
    assert preset.field("WeatherComponent._priority").value == 50
    assert not preset.field("WeatherComponent._priority").presence_editable
    assert [texture.path for texture in preset.textures] == ["texture/climate_texture_1.dds"]


def test_pointee_layouts_record_each_member_span() -> None:
    data = build_environment_prefab()
    document = decode_prefab_binary(data)
    layout = next(item for item in document.pointee_layouts if item.type_name == "WeatherConstant")
    cloudiness = layout.member("_cloudiness")
    assert cloudiness.selected and struct.unpack("<f", data[cloudiness.start:cloudiness.end])[0] == 0.5
    rain = layout.member("_precipitation")
    assert not rain.selected and rain.start == rain.end
    assert int.from_bytes(data[layout.mask_offset:layout.mask_offset + layout.mask_width], "little") == layout.mask
    assert struct.unpack_from("<I", data, layout.length_field)[0] == layout.length_field - layout.start


# --- in-place edits -----------------------------------------------------------------------


def test_an_edit_changes_only_its_own_bytes_and_reads_back() -> None:
    data = build_environment_prefab()
    preset = read_environment_prefab(data)
    edits = {"WeatherConstant._cloudiness": 0.9, "WeatherConstant._mieScatterColor": "#102030ff",
             "ScenePostProcessing._filmGrainRatio": 0.0, "WeatherComponent._priority": 70}
    patched = apply_environment_values(data, edits)
    assert len(patched) == len(data)
    changed = [index for index, (a, b) in enumerate(zip(data, patched)) if a != b]
    allowed = set()
    for key in edits:
        field = preset.field(key)
        allowed.update(range(field.offset, field.offset + field.size))
    assert changed and set(changed) <= allowed
    after = read_environment_prefab(patched)
    assert after.field("WeatherConstant._mieScatterColor").value == (0x10, 0x20, 0x30, 0xFF)
    color = preset.field("WeatherConstant._mieScatterColor")
    assert patched[color.offset:color.offset + 4] == bytes((0x30, 0x20, 0x10, 0xFF))  # B, G, R, A
    assert after.field("ScenePostProcessing._filmGrainRatio").value == 0.0
    assert after.field("WeatherComponent._priority").value == 70


def test_no_edit_and_same_values_return_the_shipped_bytes() -> None:
    data = build_environment_prefab()
    preset = read_environment_prefab(data)
    assert apply_environment_values(data, {}) == data
    assert apply_environment_values(data, preset.values()) == data


@pytest.mark.parametrize("key, value, message", [
    ("WeatherConstant._precipitation", 0.5, "inherited"),
    ("WeatherConstant._nothing", 1.0, "not a value"),
    ("WeatherConstant._cloudiness", "lots", "finite number"),
    ("WeatherConstant._cloudiness", float("nan"), "finite number"),
    ("WeatherConstant._mieScatterColor", (1, 2, 3), "colour"),
    ("WeatherComponent._priority", 1.5, "whole number"),
    ("WeatherComponent._isEnable", 1, "yes or no"),
])
def test_bad_edits_are_refused_and_write_nothing(key, value, message) -> None:
    data = build_environment_prefab()
    with pytest.raises(EnvironmentPrefabError, match=message):
        apply_environment_values(data, {key: value})


def test_a_partly_read_preset_is_never_written() -> None:
    data = bytearray(build_environment_prefab())
    preset = read_environment_prefab(bytes(data))
    # Corrupt the ScenePostProcessing pointee's length field: the walk stops there.
    document = decode_prefab_binary(bytes(data))
    layout = next(item for item in document.pointee_layouts if item.type_name == "ScenePostProcessing")
    struct.pack_into("<I", data, layout.length_field, 999)
    broken = read_environment_prefab(bytes(data))
    assert broken.state == PARTLY_READ
    with pytest.raises(EnvironmentPrefabError, match="cannot be changed"):
        apply_environment_values(bytes(data), {"WeatherConstant._cloudiness": 0.1})
    assert preset.state == ""


def test_texture_swaps_relocate_and_read_back() -> None:
    data = build_environment_prefab()
    key = "texture:WeatherConstant._climateTexture1"
    longer = swap_environment_textures(data, {key: "texture/my_mod/climate_texture_longer_name.dds"})
    assert len(longer) == len(data) + len("texture/my_mod/climate_texture_longer_name.dds") - len(
        "texture/climate_texture_1.dds")
    after = read_environment_prefab(longer)
    assert after.texture(key).path == "texture/my_mod/climate_texture_longer_name.dds"
    assert after.values() == read_environment_prefab(data).values()
    assert swap_environment_textures(longer, {key: "texture/climate_texture_1.dds"}) == data
    for bad in ("texture/x.png", "../texture/x.dds", "/texture/x.dds", "", "texture/x|y.dds"):
        with pytest.raises(EnvironmentPrefabError):
            swap_environment_textures(data, {key: bad})
    with pytest.raises(EnvironmentPrefabError, match="not a texture"):
        swap_environment_textures(data, {"texture:WeatherConstant._other": "texture/x.dds"})


# --- the shipped presets (read-only) ---------------------------------------------------------


def _game_files():
    """The 32 presets and 2 XMLs from the installed game, or skip when it is not installed."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.domain.atmosphere import catalog
    from cdmw.services.atmosphere_service import locate_atmosphere_entries
    from tools.placement_studio import corpus

    root = corpus.game_root()
    if not root.is_dir():
        pytest.skip("needs the installed game")
    located = locate_atmosphere_entries(entry for _package, entry in corpus._iter_archive_entries(root))
    wanted = (*catalog.PRESET_PATHS, *catalog.XML_PATHS)
    missing = [path for path in wanted if path not in located]
    # The game is installed: a missing preset is a finding, not a reason to skip.
    assert not missing, f"not in the installed game: {missing}"
    return root, {path: read_archive_entry_data(located[path])[0] for path in wanted}


def _pamt_fingerprint(root):
    """sha256 of every .pamt plus the size and mtime of every .pamt/.paz/.papgt (package_signature)."""

    from cdmw.core.archive_format import discover_pamt_files
    from tools.placement_studio import corpus

    hashes = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in discover_pamt_files(root)}
    return hashes, corpus.package_signature(root)


@pytest.mark.real_game
def test_every_shipped_environment_preset_round_trips_and_edits_in_place() -> None:
    from cdmw.core.reflect_xml_edit import apply_xml_values, read_xml_preset
    from cdmw.domain.atmosphere import catalog

    root, files = _game_files()
    before = _pamt_fingerprint(root)
    assert len(catalog.PRESET_PATHS) == 32
    weather = post = 0
    for path in catalog.PRESET_PATHS:
        data = files[path]
        preset = read_environment_prefab(data)
        assert preset.state == "", f"{path}: {preset.state}"
        weather += "WeatherComponent" in preset.types
        post += "ScenePostProcessingComponent" in preset.types
        assert apply_environment_values(data, preset.values()) == data, path
        edits = {}
        for field in preset.present:
            if field.kind == "float":
                edits[field.key] = field.value + 0.25
            elif field.kind == "bool":
                edits[field.key] = not field.value
            elif field.kind == "int":
                edits[field.key] = field.value + 1
            elif field.kind.startswith("float"):
                edits[field.key] = tuple(item + 0.5 for item in field.value)
            elif field.kind == "color":
                edits[field.key] = (1, 2, 3, 4)
        assert edits, path
        patched = apply_environment_values(data, edits)
        allowed = set()
        for key in edits:
            field = preset.field(key)
            allowed.update(range(field.offset, field.offset + field.size))
        assert {index for index, (a, b) in enumerate(zip(data, patched)) if a != b} <= allowed, path
        if preset.textures:
            swaps = {texture.key: texture.path[:-4] + "_modded_longer.dds" for texture in preset.textures}
            swapped = swap_environment_textures(data, swaps)
            assert swap_environment_textures(swapped, {t.key: t.path for t in preset.textures}) == data, path
    assert (weather, post) == (19, 30)
    for path in catalog.XML_PATHS:
        data = files[path]
        preset = read_xml_preset(data)
        assert apply_xml_values(data, {item.key: item.value for item in preset.values if item.kind != "text"}) == data
    assert _pamt_fingerprint(root) == before  # the archives were only read


@pytest.mark.real_game
def test_shipped_colors_agree_with_default_xml_as_bgra() -> None:
    from cdmw.core.reflect_xml_edit import read_xml_preset
    from cdmw.domain.atmosphere import catalog

    _root, files = _game_files()
    binary = read_environment_prefab(files["object/bin__/preset/weatherpostprocess/preset_boss_rematch_01.prefab"])
    xml = read_xml_preset(files[catalog.POSTPROCESS_XML])
    binary_colors = {field.member: field.value for field in binary.present if field.kind == "color"}
    xml_colors = {value.key.rsplit(".", 1)[-1]: value.value for value in xml.values if value.kind == "color"}
    shared = sorted(set(binary_colors) & set(xml_colors) - {"_borderColor"})  # the preset overrides the border
    assert len(shared) >= 8, shared
    for member in shared:
        assert binary_colors[member] == xml_colors[member], member
    # Asymmetric channels pin the order: B, G, R, A in the prefab.
    assert binary_colors["_enemyMaskColor"] == (0xFF, 0x24, 0x19, 0xFF)


def test_xml_fixtures_are_plain_bytes() -> None:
    assert POSTPROCESS_XML.startswith(b"\xef\xbb\xbf") and b"\r\n" in LIGHT_PRESET_XML
