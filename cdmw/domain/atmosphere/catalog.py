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
}


def field_label(member: str) -> str:
    return LABELS.get(member) or member_label(member)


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
)


__all__ = [
    "DLC_ONLY_PATHS",
    "LABELS",
    "LIGHTS",
    "LIGHT_PRESET_XML",
    "LINKED_TEXTURES",
    "OCEAN",
    "POST",
    "POSTPROCESS_XML",
    "PRESENCE_TYPES",
    "PRESET_PATHS",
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
    "section_for",
]
