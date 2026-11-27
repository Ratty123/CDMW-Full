"""The files the Atmosphere & Weather studio edits, and how their values are grouped.

The set is small and fixed, which is what lets the studio open without scanning
the game's 52,000-odd prefabs: it looks these paths up by name in the archive
tables and reads only them.

Census of the installed game (dlc_01, 2026-11-24, read-only): 32 environment
``.prefab`` presets declare ``WeatherComponent`` or ``ScenePostProcessingComponent``
-- five under ``object/bin__/prefab/preset/``, 26 under
``object/bin__/preset/weatherpostprocess/`` and ``ocean_tornado.prefab``, which
only the DLC ships. 19 carry a ``WeatherComponent`` (with ``WeatherConstant``,
``AtmosphereConstant`` and ``SeaConstant``) and 30 a ``ScenePostProcessingComponent``.
The design note counted 31; its own list adds up to 32.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

_PRESET = "object/bin__/prefab/preset/"
_POST = "object/bin__/preset/weatherpostprocess/"

#: Every environment prefab preset, by archive path.
PRESET_PATHS: tuple[str, ...] = (
    _PRESET + "housingweather.prefab",
    _PRESET + "stagechart_cutscene_postprocess.prefab",
    _PRESET + "weather.prefab",
    _PRESET + "weathercloudiness.prefab",
    _PRESET + "weathernoscript.prefab",
    *(
        _POST + name + ".prefab"
        for name in (
            "postprocess_blue",
            "postprocess_green",
            "postprocess_purple",
            "postprocess_red",
            "postprocess_yellow",
            "preset_boss_rematch_01",
            "preset_flashback_cool",
            "preset_flashback_cool_fast",
            "preset_flashback_sepia",
            "preset_flashback_sepia_fast",
            "preset_flashback_warm",
            "preset_flashback_warm_fast",
            "preset_indoor_blue_01",
            "preset_indoor_green_01",
            "preset_indoor_normal_01",
            "preset_indoor_purple_01",
            "preset_indoor_red_01",
            "preset_light_normal_01",
            "preset_ludvig",
            "preset_outdoor_blue_01",
            "preset_outdoor_green_01",
            "preset_outdoor_normal_01",
            "preset_outdoor_purple_01",
            "preset_outdoor_red_01",
            "preset_weather_boss_seraphim",
            "preset_weather_boss_umbramyurdin",
        )
    ),
    "object/bin__/cd_gimmick/effect_gimmick/ocean_tornado.prefab",
)

#: Presets only a DLC ships: a mod that edits one does nothing without that DLC.
DLC_ONLY_PATHS: frozenset[str] = frozenset({"object/bin__/cd_gimmick/effect_gimmick/ocean_tornado.prefab"})

POSTPROCESS_XML = "miscellaneous/postprocess/default.xml"
LIGHT_PRESET_XML = "miscellaneous/lightpreset.xml"
#: The two global XML presets. ``renderpass/renderpasspostprocess.xml`` is a
#: render-pass graph, not a preset, and is deliberately not here.
XML_PATHS: tuple[str, ...] = (POSTPROCESS_XML, LIGHT_PRESET_XML)

#: Sky and climate textures the presets and ``default.xml`` point at.
LINKED_TEXTURES: tuple[str, ...] = (
    "texture/moon.dds",
    "texture/milkyway.dds",
    "texture/climate_texture.dds",
    "texture/climate_texture_1.dds",
    "texture/climate_texture_2.dds",
    "texture/climatesand_texture.dds",
    "object/texture/cd_nature_tree_stump_moss_01.dds",
    "object/texture/cd_nature_tree_stump_moss_01_n.dds",
    "object/texture/cd_nature_tree_stump_moss_01_d.dds",
    "object/texture/cd_nature_tree_stump_moss_01_sp.dds",
)

#: Weather particle effects, shown only as links into Browse Archives: the
#: effect editor owns them. 19 in the installed game (12 ``fx_weather_*`` and
#: 7 ``fx_property_weather_*``).
_PARTICLE = re.compile(r"(^|/)fx_(property_)?weather_[^/]*\.pae$")


def is_weather_particle(path: str) -> bool:
    return bool(_PARTICLE.search(normalize(path)))


def normalize(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").lower()


def is_atmosphere_path(path: str) -> bool:
    """Is this one of the files the studio opens (a preset or a global XML)?"""
    key = normalize(path)
    return key in _KNOWN


_KNOWN = frozenset(PRESET_PATHS) | frozenset(XML_PATHS)


def preset_label(path: str) -> str:
    """``preset_outdoor_normal_01`` for a preset, the file name for an XML."""
    name = PurePosixPath(normalize(path)).name
    return name[: -len(".prefab")] if name.endswith(".prefab") else name


# --- plain-English preset groups & descriptions -----------------------------------------

PRESET_GROUPS: tuple[tuple[str, str], ...] = (
    ("gameplay", "General Gameplay"),
    ("outdoor", "Outdoor Lighting & Mood"),
    ("indoor", "Indoor Lighting & Mood"),
    ("cutscenes", "Cutscenes, Filters & Flashbacks"),
    ("bosses", "Boss Arenas & Special Events"),
    ("global_xml", "Global Post-Processing & Lights"),
)


@dataclass(frozen=True, slots=True)
class PresetMeta:
    group: str
    title: str
    description: str


_PRESET_META: dict[str, PresetMeta] = {
    _PRESET + "weather.prefab": PresetMeta(
        "gameplay", "Main Weather", "Core world weather, clouds, wind, ocean waves, and sky defaults."
    ),
    _PRESET + "weathercloudiness.prefab": PresetMeta(
        "gameplay", "Overcast / Cloudiness", "Cloud cover override preset for overcast skies."
    ),
    _PRESET + "weathernoscript.prefab": PresetMeta(
        "gameplay", "Unscripted Weather", "Fallback weather preset when no scripted region weather applies."
    ),
    _PRESET + "housingweather.prefab": PresetMeta(
        "gameplay", "Housing Weather", "Weather and lighting used around player housing interiors/exteriors."
    ),
    _PRESET + "stagechart_cutscene_postprocess.prefab": PresetMeta(
        "cutscenes", "Cutscene Post-Processing", "Default post-processing applied during stage-chart cutscenes."
    ),
    _POST + "preset_light_normal_01.prefab": PresetMeta(
        "outdoor", "Default Scene Lighting", "Baseline outdoor/scene lighting and post-processing preset."
    ),
    _POST + "preset_outdoor_normal_01.prefab": PresetMeta(
        "outdoor", "Outdoor — Normal", "Standard outdoor lighting, exposure, and color grading."
    ),
    _POST + "preset_outdoor_blue_01.prefab": PresetMeta(
        "outdoor", "Outdoor — Cool / Blue", "Cool blue-tinted outdoor lighting and color grade."
    ),
    _POST + "preset_outdoor_green_01.prefab": PresetMeta(
        "outdoor", "Outdoor — Green Tint", "Green-tinted outdoor lighting and color grade."
    ),
    _POST + "preset_outdoor_purple_01.prefab": PresetMeta(
        "outdoor", "Outdoor — Purple Tint", "Purple-tinted outdoor lighting and color grade."
    ),
    _POST + "preset_outdoor_red_01.prefab": PresetMeta(
        "outdoor", "Outdoor — Warm / Red", "Warm red-tinted outdoor lighting and color grade."
    ),
    _POST + "preset_indoor_normal_01.prefab": PresetMeta(
        "indoor", "Indoor — Normal", "Standard indoor lighting, exposure, and lens defaults."
    ),
    _POST + "preset_indoor_blue_01.prefab": PresetMeta(
        "indoor", "Indoor — Cool / Blue", "Cool blue-tinted indoor lighting preset."
    ),
    _POST + "preset_indoor_green_01.prefab": PresetMeta(
        "indoor", "Indoor — Green Tint", "Green-tinted indoor lighting preset."
    ),
    _POST + "preset_indoor_purple_01.prefab": PresetMeta(
        "indoor", "Indoor — Purple Tint", "Purple-tinted indoor lighting preset."
    ),
    _POST + "preset_indoor_red_01.prefab": PresetMeta(
        "indoor", "Indoor — Warm / Red", "Warm red-tinted indoor lighting preset."
    ),
    _POST + "postprocess_blue.prefab": PresetMeta(
        "cutscenes", "Color Filter — Blue", "Blue screen-space post-processing filter."
    ),
    _POST + "postprocess_green.prefab": PresetMeta(
        "cutscenes", "Color Filter — Green", "Green screen-space post-processing filter."
    ),
    _POST + "postprocess_purple.prefab": PresetMeta(
        "cutscenes", "Color Filter — Purple", "Purple screen-space post-processing filter."
    ),
    _POST + "postprocess_red.prefab": PresetMeta(
        "cutscenes", "Color Filter — Red", "Red screen-space post-processing filter."
    ),
    _POST + "postprocess_yellow.prefab": PresetMeta(
        "cutscenes", "Color Filter — Yellow", "Yellow screen-space post-processing filter."
    ),
    _POST + "preset_flashback_cool.prefab": PresetMeta(
        "cutscenes", "Flashback — Cool", "Cool-toned flashback grading preset."
    ),
    _POST + "preset_flashback_cool_fast.prefab": PresetMeta(
        "cutscenes", "Flashback — Cool (Fast)", "Fast-blending cool flashback grading preset."
    ),
    _POST + "preset_flashback_sepia.prefab": PresetMeta(
        "cutscenes", "Flashback — Sepia", "Warm sepia flashback grading preset."
    ),
    _POST + "preset_flashback_sepia_fast.prefab": PresetMeta(
        "cutscenes", "Flashback — Sepia (Fast)", "Fast-blending sepia flashback grading preset."
    ),
    _POST + "preset_flashback_warm.prefab": PresetMeta(
        "cutscenes", "Flashback — Warm", "Warm-toned flashback grading preset."
    ),
    _POST + "preset_flashback_warm_fast.prefab": PresetMeta(
        "cutscenes", "Flashback — Warm (Fast)", "Fast-blending warm flashback grading preset."
    ),
    _POST + "preset_ludvig.prefab": PresetMeta(
        "cutscenes", "Character / Scene — Ludvig", "Special scene grading preset for Ludvig sequences."
    ),
    _POST + "preset_boss_rematch_01.prefab": PresetMeta(
        "bosses", "Boss Rematch Arena", "Atmosphere and post-processing used during boss rematch encounters."
    ),
    _POST + "preset_weather_boss_seraphim.prefab": PresetMeta(
        "bosses", "Boss Weather — Seraphim", "Weather and lighting preset for the Seraphim encounter."
    ),
    _POST + "preset_weather_boss_umbramyurdin.prefab": PresetMeta(
        "bosses", "Boss Weather — Umbramyurdin", "Weather and lighting preset for the Umbramyurdin encounter."
    ),
    "object/bin__/cd_gimmick/effect_gimmick/ocean_tornado.prefab": PresetMeta(
        "bosses", "Ocean Tornado (DLC)", "DLC-only ocean storm/tornado weather and wave preset."
    ),
    POSTPROCESS_XML: PresetMeta(
        "global_xml", "Global Post-Processing (default.xml)", "Game-wide post-processing fallback defaults."
    ),
    LIGHT_PRESET_XML: PresetMeta(
        "global_xml", "Global Light Sources (lightpreset.xml)", "Global Lux/Lumen definitions for Sun, Moon, Torch, and Candles."
    ),
}


def preset_meta(path: str) -> PresetMeta:
    norm = normalize(path)
    found = _PRESET_META.get(norm)
    if found is not None:
        return found
    return PresetMeta("gameplay", preset_label(norm), norm)


# --- sections ---------------------------------------------------------------------------

WEATHER = "weather"
SKY = "sky"
OCEAN = "ocean"
POST = "post"
LIGHTS = "lights"

#: The studio's five sections, in order: (key, title).
SECTIONS: tuple[tuple[str, str], ...] = (
    (WEATHER, "Weather & Precipitation"),
    (SKY, "Sky, Sun, Moon & Fog"),
    (OCEAN, "Ocean & Underwater"),
    (POST, "Post-Processing, Tonemapping & Grading"),
    (LIGHTS, "Global Lights"),
)

#: The reflection types whose values the studio shows, and their section.
TYPE_SECTIONS: dict[str, str] = {
    "WeatherComponent": WEATHER,
    "WeatherConstant": WEATHER,
    "AtmosphereConstant": SKY,
    "SeaConstant": OCEAN,
    "ScenePostProcessingComponent": POST,
    "ScenePostProcessing": POST,
    "GTToneMappingParam": POST,
    "HableFilmicToneMappingParam": POST,
    "AcesFilmicToneMappingParam": POST,
}

#: The types whose omitted members Slice 2 can add back (presence-mask authoring).
PRESENCE_TYPES: frozenset[str] = frozenset(
    {"WeatherConstant", "AtmosphereConstant", "SeaConstant", "ScenePostProcessing"}
)

#: Sub-groups inside a section, matched in order against the member name.
_GROUPS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    WEATHER: (
        ("Rain & puddles", ("rain", "puddle", "precipitation", "humidity", "droplet")),
        ("Snow & ice", ("snow", "ice")),
        ("Clouds", ("cloud",)),
        ("Wind", ("wind",)),
        ("Climate & height", ("climate", "height", "altitude")),
        ("Blending", ("priority", "blending", "enable", "blend")),
    ),
    SKY: (
        ("Sun & moon", ("sun", "moon", "earth", "latitude", "directionallight")),
        ("Scattering", ("rayleigh", "mie", "ozone", "atmosphere", "distance")),
        ("Fog", ("fog",)),
        ("Cirrus clouds", ("cirrus",)),
        ("Clouds", ("cloud",)),
    ),
    OCEAN: (
        ("Sea level", ("baseline", "seed", "dirdependency")),
        ("Waves", ("cascade", "choppy")),
        ("Underwater", ("underwater", "extinction", "scattering", "moss")),
    ),
    POST: (
        ("Exposure", ("exposure", "luminance", "eyeadapt", "speeddark", "speedbright", "fixedexposure")),
        ("Bloom & glare", ("glare", "bloom", "lensflare")),
        ("Depth of field", ("dof", "focus", "focal", "aperture", "bokeh", "depthoffield")),
        ("Motion & blur", ("velocity", "blur", "frame")),
        ("Lens", ("chromatic", "vignett", "polarizing", "filmgrain")),
        ("Grading", ("slope", "offset", "power", "whitebalance", "saturation", "brightness", "contrast",
                     "invertcolor", "purkinje")),
        ("Tonemapping", ("tonemap", "tonemapping", "_a", "_b", "_c", "_d", "_e", "_f", "_w", "_aa", "_bb", "_cc",
                         "_dd", "_ee", "maxdisplay", "linearsection", "black", "pedestal")),
        ("Materials", ("material",)),
        ("Blending", ("priority", "blending", "enable", "fade")),
    ),
}

_TONEMAP_TYPES = {"GTToneMappingParam": "GT", "HableFilmicToneMappingParam": "Hable",
                  "AcesFilmicToneMappingParam": "ACES"}


def section_for(owner_type: str) -> str:
    """The section a value of ``owner_type`` belongs in (material parameters go to post)."""
    if owner_type.startswith("MaterialParameter") or owner_type == "material":
        return POST
    return TYPE_SECTIONS.get(owner_type, POST)


def group_for(owner_type: str, member: str) -> str:
    """The sub-group title inside the field's section."""
    if owner_type in _TONEMAP_TYPES:
        return f"Tonemapping ({_TONEMAP_TYPES[owner_type]})"
    if owner_type.startswith("MaterialParameter") or owner_type == "material":
        return "Materials"
    section = section_for(owner_type)
    name = member.lower().replace("_", "")
    for title, needles in _GROUPS.get(section, ()):
        for needle in needles:
            plain = needle.replace("_", "")
            if needle.startswith("_") and member.lower() == needle:
                return title
            if not needle.startswith("_") and plain in name:
                return title
    return "Other"


def member_label(member: str) -> str:
    """``_cloudCirrusWeightR`` as ``Cloud cirrus weight R``, for a field without a curated label."""
    text = str(member or "").lstrip("_")
    if text.startswith("check__"):
        text = text[len("check__"):]
    words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", text) or [text]
    label = " ".join(words)
    return label[:1].upper() + label[1:].lower() if label else str(member)


#: Curated labels where the member name is not plain enough.
LABELS: dict[str, str] = {
    "_cloudiness": "Cloudiness",
    "_precipitation": "Precipitation",
    "_windSpeed": "Wind speed",
    "_windDegree": "Wind direction (degrees)",
    "_seaBaseline": "Sea level",
    "_seaBaselineLowTide": "Sea level at low tide",
    "_choppyScale": "Wave choppiness",
    "_bEyeAdapt": "Eye adaptation",
    "_fGlareThreshold": "Glare threshold",
    "_fGlareExposureCompensation": "Glare exposure compensation",
    "_bDepthOfField": "Depth of field",
    "_whiteBalance": "White balance (Kelvin)",
    "_toneMapMode": "Tonemapping mode",
    "_mieScatterColor": "Mie scattering colour",
    "_rayleighScatteringColor": "Rayleigh scattering colour",
    "_volumeFogScatterColor": "Volume fog scattering colour",
    "_scatteringAlbedo": "Underwater scattering albedo",
    "_filmGrainRatio": "Film grain",
    "_chromaticAberrationRatio": "Chromatic aberration",
    "_vignettingRatio": "Vignette",
    "_exposureCompensation": "Exposure compensation",
    "_saturation": "Saturation",
    "_contrast": "Contrast",
    "_brightness": "Brightness",
}


def field_label(member: str) -> str:
    return LABELS.get(member) or member_label(member)


# --- Guided controls (plain-English sliders, toggles, colors) ---------------------------

@dataclass(frozen=True, slots=True)
class GuidedControl:
    key: str
    label: str
    help_text: str
    widget_kind: str  # "slider", "toggle", "color", "kelvin"
    min_val: float = 0.0
    max_val: float = 1.0
    step: float = 0.05
    decimals: int = 2
    xml_key: str = ""


GUIDED_SECTIONS: tuple[tuple[str, str, tuple[GuidedControl, ...]], ...] = (
    (
        "weather_sky",
        "Weather, Clouds & Sky",
        (
            GuidedControl("WeatherConstant._cloudiness", "Cloud cover", "0 = clear blue sky, 1 = heavy overcast.", "slider", 0.0, 1.0, 0.05),
            GuidedControl("WeatherConstant._precipitation", "Rain / snow intensity", "0 = dry, 1 = heavy storm.", "slider", 0.0, 1.0, 0.05),
            GuidedControl("WeatherConstant._windSpeed", "Wind speed", "Strength of wind affecting foliage, cloth, and weather.", "slider", 0.0, 30.0, 0.5, 1),
            GuidedControl("WeatherConstant._windDegree", "Wind direction (°)", "Compass angle in degrees (0–360).", "slider", 0.0, 360.0, 5.0, 0),
            GuidedControl("AtmosphereConstant._mieScatterColor", "Haze / Mie scattering color", "Tint of sunlit atmospheric haze.", "color"),
            GuidedControl("AtmosphereConstant._rayleighScatteringColor", "Sky / Rayleigh scattering color", "Base sky scattering tint.", "color"),
            GuidedControl("AtmosphereConstant._volumeFogScatterColor", "Volumetric fog color", "Tint of distance and volumetric fog.", "color"),
        ),
    ),
    (
        "ocean",
        "Ocean & Waves",
        (
            GuidedControl("SeaConstant._choppyScale", "Wave choppiness", "0.5 = calm water, 2+ = rough stormy waves.", "slider", 0.0, 4.0, 0.1),
            GuidedControl("SeaConstant._seaBaseline", "Sea level", "Base ocean water height offset.", "slider", -50.0, 50.0, 0.5, 1),
            GuidedControl("SeaConstant._seaBaselineLowTide", "Low-tide sea level", "Ocean height offset at low tide.", "slider", -50.0, 50.0, 0.5, 1),
            GuidedControl("SeaConstant._scatteringAlbedo", "Underwater scatter tint", "Color of light scattering underwater.", "color"),
        ),
    ),
    (
        "camera_lens",
        "Camera & Lens Effects",
        (
            GuidedControl("ScenePostProcessing._filmGrainRatio", "Film grain", "0 disables film grain noise.", "slider", 0.0, 2.0, 0.05, xml_key="ScenePostProcessing._filmGrainRatio"),
            GuidedControl("ScenePostProcessing._chromaticAberrationRatio", "Chromatic aberration", "0 removes color fringing at screen edges.", "slider", 0.0, 2.0, 0.05, xml_key="ScenePostProcessing._chromaticAberrationRatio"),
            GuidedControl("ScenePostProcessing._vignettingRatio", "Vignette", "0 removes dark edge shading.", "slider", 0.0, 2.0, 0.05, xml_key="ScenePostProcessing._vignettingRatio"),
            GuidedControl("ScenePostProcessing._bDepthOfField", "Depth of field", "Enable or disable camera background blur.", "toggle", xml_key="ScenePostProcessing._bDepthOfField"),
            GuidedControl("ScenePostProcessing._bEyeAdapt", "Auto eye adaptation", "Automatic brightness adjustment between dark/bright areas.", "toggle", xml_key="ScenePostProcessing._bEyeAdapt"),
            GuidedControl("ScenePostProcessing._fGlareThreshold", "Bloom / glare threshold", "Higher values restrict bloom to brighter highlights.", "slider", 0.0, 10.0, 0.1, 2, xml_key="ScenePostProcessing._fGlareThreshold"),
        ),
    ),
    (
        "grading",
        "Brightness, Color & Tone",
        (
            GuidedControl("ScenePostProcessing._exposureCompensation", "Exposure", "Overall scene brightness offset (-4 to +4).", "slider", -4.0, 4.0, 0.1, 2, xml_key="ScenePostProcessing._exposureCompensation"),
            GuidedControl("ScenePostProcessing._whiteBalance", "White balance (Kelvin)", "Lower = cooler, 6500 = neutral daylight, higher = warmer.", "kelvin", 2000.0, 12000.0, 100.0, 0, xml_key="ScenePostProcessing._whiteBalance"),
            GuidedControl("ScenePostProcessing._saturation", "Color saturation", "0 = grayscale, 1 = normal, >1 = vivid.", "slider", 0.0, 2.0, 0.05, 2, xml_key="ScenePostProcessing._saturation"),
            GuidedControl("ScenePostProcessing._contrast", "Contrast", "1 = normal contrast.", "slider", 0.2, 2.0, 0.05, 2, xml_key="ScenePostProcessing._contrast"),
            GuidedControl("ScenePostProcessing._brightness", "Brightness", "1 = normal brightness.", "slider", 0.2, 2.0, 0.05, 2, xml_key="ScenePostProcessing._brightness"),
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class StarterPreset:
    """A ``Start from...`` choice: edits applied wherever the value is set (experimental, untested in game)."""

    key: str
    title: str
    description: str
    #: (owner type, member) -> value
    values: tuple[tuple[str, str, object], ...]


#: Small, honest starting points. Each only touches values a preset already
#: sets (or, with Override, adds them). None has been tried in game.
STARTERS: tuple[StarterPreset, ...] = (
    StarterPreset(
        "clean_lens",
        "Clean lens (no film grain, chromatic aberration or vignette)",
        "Sets film grain, chromatic aberration and vignetting to 0 in every post-processing preset that sets them.",
        (("ScenePostProcessing", "_filmGrainRatio", 0.0),
         ("ScenePostProcessing", "_chromaticAberrationRatio", 0.0),
         ("ScenePostProcessing", "_vignettingRatio", 0.0)),
    ),
    StarterPreset(
        "clear_skies",
        "Clear skies",
        "Sets cloudiness and precipitation to 0 wherever a weather preset sets them.",
        (("WeatherConstant", "_cloudiness", 0.0), ("WeatherConstant", "_precipitation", 0.0)),
    ),
    StarterPreset(
        "calm_sea",
        "Calm sea",
        "Sets wave choppiness to 0.5 wherever a preset sets it.",
        (("SeaConstant", "_choppyScale", 0.5),),
    ),
    StarterPreset(
        "stormy_weather",
        "Heavy storm & wind",
        "Sets high cloud cover, precipitation, strong wind, and rough waves where presets define them.",
        (("WeatherConstant", "_cloudiness", 0.95),
         ("WeatherConstant", "_precipitation", 0.85),
         ("WeatherConstant", "_windSpeed", 14.0),
         ("SeaConstant", "_choppyScale", 2.0)),
    ),
    StarterPreset(
        "crisp_visuals",
        "Crisp & clean visuals",
        "Removes film grain, chromatic aberration, and vignette while giving a subtle contrast and clarity boost.",
        (("ScenePostProcessing", "_filmGrainRatio", 0.0),
         ("ScenePostProcessing", "_chromaticAberrationRatio", 0.0),
         ("ScenePostProcessing", "_vignettingRatio", 0.0),
         ("ScenePostProcessing", "_contrast", 1.08),
         ("ScenePostProcessing", "_saturation", 1.05)),
    ),
)


__all__ = [
    "DLC_ONLY_PATHS",
    "GUIDED_SECTIONS",
    "GuidedControl",
    "LABELS",
    "LIGHTS",
    "LIGHT_PRESET_XML",
    "LINKED_TEXTURES",
    "OCEAN",
    "POST",
    "POSTPROCESS_XML",
    "PRESENCE_TYPES",
    "PRESET_GROUPS",
    "PRESET_PATHS",
    "PresetMeta",
    "SECTIONS",
    "SKY",
    "STARTERS",
    "StarterPreset",
    "TYPE_SECTIONS",
    "WEATHER",
    "XML_PATHS",
    "field_label",
    "group_for",
    "is_atmosphere_path",
    "is_weather_particle",
    "member_label",
    "normalize",
    "preset_label",
    "preset_meta",
    "section_for",
]
