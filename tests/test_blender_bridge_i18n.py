"""The CDMW Bridge add-on's interface text: language mapping and the 12 shipped catalogs.

No Blender, no Qt. `i18n.catalog_for` maps Blender's language preference onto the catalogs the
app also uses, and every catalog carries every `tr()` source string with its placeholders.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from cdmw.blender_addon.cdmw_blender_bridge import i18n
from cdmw.blender_addon.cdmw_blender_bridge.core import checks
from cdmw.blender_addon.cdmw_blender_bridge.core.names import SLOT_LABELS
from cdmw.services.blender_bridge.hub import BODY_TARGETS
from cdmw.services.blender_bridge.poses import POSE_NAMES

ADDON = Path(__file__).resolve().parents[1] / "cdmw" / "blender_addon" / "cdmw_blender_bridge"
STRINGS = ADDON / "strings"
CATALOGS = ("de", "es-419", "es-ES", "fr", "it", "ja", "ko", "pl", "pt-BR", "tr", "zh-Hans", "zh-Hant")
_STARTER_LABELS = ("Kliff", "Damiane", "Oongka")
#: Character and rig names stay as the game names them. The others are the same word in some languages.
KEPT = frozenset(BODY_TARGETS) | frozenset(_STARTER_LABELS) | {
    "Rig: {target}", "Animations", "Animation", "Pose: {pose}", "Textures", "Hammer", "Ring",
}
_FIX_LABELS = ("Apply", "Remove", "Bake", "Discard", "Fix")
PLACEHOLDER = re.compile(r"\{[^{}]*\}")


def _source_strings() -> set[str]:
    found: set[str] = set()
    for path in sorted(ADDON.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "tr"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                found.add(node.args[0].value)
    # The add-on also reaches tr() through a variable for these fixed lists, and plain_explanation()
    # translates FRIENDLY_EXPLANATIONS.
    return (
        found
        | set(POSE_NAMES)
        | set(BODY_TARGETS)
        | set(SLOT_LABELS.values())
        | set(_STARTER_LABELS)
        | set(_FIX_LABELS)
        | set(checks.FRIENDLY_EXPLANATIONS.values())
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("de_DE", "de"), ("fr_FR", "fr"), ("it_IT", "it"), ("ja_JP", "ja"), ("ko_KR", "ko"),
        ("pl_PL", "pl"), ("tr_TR", "tr"), ("pt_BR", "pt-BR"), ("pt_PT", "pt-BR"),
        ("zh_HANS", "zh-Hans"), ("zh_HANT", "zh-Hant"), ("zh_CN", "zh-Hans"), ("zh_TW", "zh-Hant"),
        ("es", "es-ES"), ("es_ES", "es-ES"), ("es_MX", "es-419"), ("es_AR", "es-419"),
        ("en_US", None), ("ru_RU", None), ("", None), ("DEFAULT", None),
    ],
)
def test_blender_language_codes_map_onto_the_app_catalogs(code, expected):
    assert i18n.catalog_for(code) == expected


def test_there_is_one_catalog_per_built_in_language_and_no_russian():
    assert sorted(path.stem for path in STRINGS.glob("*.json")) == sorted(CATALOGS)


@pytest.mark.parametrize("name", CATALOGS)
def test_each_catalog_translates_every_source_string_and_keeps_its_placeholders(name):
    catalog = json.loads((STRINGS / f"{name}.json").read_text(encoding="utf-8"))
    sources = _source_strings()
    assert set(catalog) == sources
    for source, text in catalog.items():
        assert isinstance(text, str) and text.strip(), source
        assert sorted(PLACEHOLDER.findall(source)) == sorted(PLACEHOLDER.findall(text)), (source, text)
        assert "�" not in text and "—" not in text, (source, text)
        if source not in KEPT:
            assert text != source, f"{name} left {source!r} in English"


def _is_text(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(node.value.strip())


def test_every_button_name_and_tooltip_goes_through_tr():
    """Text written straight into a class or a property stays English in every language."""

    plain = {"CDMW", "View"}  # The tab's own name and the name of Blender's View tab.
    raw: list[str] = []
    for path in sorted(ADDON.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            texts: list[ast.expr] = []
            if isinstance(node, ast.ClassDef):
                texts = [line.value for line in node.body if isinstance(line, ast.Assign)
                         and getattr(line.targets[0], "id", "") in {"bl_label", "bl_description"}]
            elif isinstance(node, ast.Call) and str(getattr(node.func, "id", "")).endswith("Property"):
                texts = [word.value for word in node.keywords if word.arg in {"name", "description"}]
                for word in node.keywords:
                    if word.arg == "items" and isinstance(word.value, (ast.List, ast.Tuple)):
                        texts += [part for item in word.value.elts if isinstance(item, ast.Tuple)
                                  for part in item.elts[1:3]]
            raw += [f"{path.name}:{text.lineno} {text.value}" for text in texts
                    if _is_text(text) and text.value not in plain]
    assert not raw


def test_tr_uses_the_selected_catalog_and_falls_back_to_the_english_source(monkeypatch):
    german = json.loads((STRINGS / "de.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(i18n, "_language", lambda: "de_DE")
    monkeypatch.setattr(i18n, "_catalog", None)
    assert i18n.tr("Connect") == german["Connect"]
    assert i18n.tr("Link: {name}", name="Body") == german["Link: {name}"].format(name="Body")
    assert i18n.tr("A string no catalog has") == "A string no catalog has"
    monkeypatch.setattr(i18n, "_language", lambda: "en_US")
    monkeypatch.setattr(i18n, "_catalog", None)
    assert i18n.tr("Connect") == "Connect"


def test_plain_explanation_translates_through_callback(monkeypatch):
    german = json.loads((STRINGS / "de.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(i18n, "_language", lambda: "de_DE")
    monkeypatch.setattr(i18n, "_catalog", None)
    text = checks.plain_explanation({"code": "ID_MISSING", "part": "Torso", "message": "raw"}, translate=i18n.tr)
    assert text == f"Torso: {german[checks.FRIENDLY_EXPLANATIONS['ID_MISSING']]}"
