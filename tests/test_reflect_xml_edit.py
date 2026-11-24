"""default.xml and lightpreset.xml: attribute edits that keep every other byte."""

from __future__ import annotations

import pytest

from cdmw.core.reflect_xml_edit import ReflectXmlError, apply_xml_values, read_xml_preset
from tests.atmosphere_builder import LIGHT_PRESET_XML, POSTPROCESS_XML


def test_values_are_keyed_like_the_prefab_editor() -> None:
    preset = read_xml_preset(POSTPROCESS_XML)
    assert preset.root == "ScenePostProcessing"
    keys = {item.key: item.kind for item in preset.values}
    assert keys["ScenePostProcessing._minLuminance"] == "float"
    assert keys["ScenePostProcessing._blurOrientation"] == "float2"
    assert keys["material:PostProcessSky._starRatio"] == "float"
    assert keys["material:PostProcessSky._enemyMaskColor"] == "color"
    assert keys["texture:material:PostProcessSky._moonTexture"] == "path"
    assert "ScenePostProcessing.ReflectObjectXMLDataVersion" not in keys
    assert preset.value("material:PostProcessSky._enemyMaskColor").value == (0xFF, 0x24, 0x19, 0xFF)
    lights = read_xml_preset(LIGHT_PRESET_XML)
    kinds = {item.key: item.kind for item in lights.values}
    assert kinds == {"light:Lux.Sun.Value": "float", "light:Lux.Moon.Value": "float",
                     "light:Lumen.Candlelight.Value": "float", "light:Lumen.Candlelight.ColorTemperature": "int",
                     "light:Nit.Spark.Value": "float", "light:Nit.Spark.AutoExposure": "bool"}


@pytest.mark.parametrize("data", [POSTPROCESS_XML, LIGHT_PRESET_XML])
def test_no_edit_round_trip_is_byte_identical(data) -> None:
    preset = read_xml_preset(data)
    assert apply_xml_values(data, {}) == data
    assert apply_xml_values(data, {item.key: item.value for item in preset.values if item.kind != "text"}) == data


def test_edits_rewrite_only_the_attribute_text_in_the_files_style() -> None:
    out = apply_xml_values(POSTPROCESS_XML, {
        "ScenePostProcessing._focusDistance": 4.5,
        "material:PostProcessSky._enemyMaskColor": (1, 2, 3, 4),
        "texture:material:PostProcessSky._moonTexture": "texture/my_moon.dds",
        "ScenePostProcessing._blurOrientation": (0.5, 0.25),
    })
    assert out.startswith(b"\xef\xbb\xbf") and out.count(b"\r\n") == POSTPROCESS_XML.count(b"\r\n")
    assert "주석".encode("utf-8") in out
    assert b'_focusDistance="4.500000"' in out
    assert b'_value="#01020304"' in out
    assert b'_path="texture/my_moon.dds"' in out
    assert b'_blurOrientation="0.500000 0.250000"' in out
    lights = apply_xml_values(LIGHT_PRESET_XML, {"light:Lux.Sun.Value": 1200,
                                                 "light:Lumen.Candlelight.ColorTemperature": 2200,
                                                 "light:Lux.Moon.Value": 0.15,
                                                 "light:Nit.Spark.AutoExposure": False})
    assert b'Name="Sun" Value="1200"' in lights
    assert b'ColorTemperature="2200"' in lights
    assert b'Value="0.15"' in lights
    assert b'AutoExposure="False"' in lights  # keeps the file's capitalised True/False
    assert b'Name="Candlelight" \t\t\tValue="12.57" \t' in lights  # tab alignment kept
    assert len(lights) == len(LIGHT_PRESET_XML) + 2  # "0.1" -> "0.15" and "True" -> "False"


@pytest.mark.parametrize("key, value, message", [
    ("light:Lux.Sun.Value", "bright", "finite number"),
    ("light:Lumen.Candlelight.ColorTemperature", 1850.5, "whole number"),
    ("light:Lux.Nothing.Value", 1, "not a value"),
    ("material:PostProcessSky._enemyMaskColor", "red", "colour"),
    ("texture:material:PostProcessSky._moonTexture", "texture/moon.png", "texture path"),
    ("texture:material:PostProcessSky._moonTexture", 'texture/"x".dds', "texture path"),
])
def test_bad_values_are_refused(key, value, message) -> None:
    data = LIGHT_PRESET_XML if key.startswith("light:") else POSTPROCESS_XML
    with pytest.raises((ReflectXmlError, ValueError), match=message):
        apply_xml_values(data, {key: value})


def test_markup_the_editor_does_not_read_is_refused() -> None:
    with pytest.raises(ReflectXmlError):
        read_xml_preset(b"<LightPreset><Light Name='single quotes' Value='1'/></LightPreset>")
    with pytest.raises(ReflectXmlError):
        read_xml_preset(b"<LightPreset><Light Name=\"x\" Value=\"1\"></LightPreset>")
