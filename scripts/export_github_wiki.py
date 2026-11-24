"""Export the in-app guides to a multilingual GitHub Wiki without publishing."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from functools import lru_cache
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cdmw.constants import APP_VERSION
from cdmw.domain.localization import BUILTIN_LANGUAGES
from cdmw.ui.localization import _translate_html_text
from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog
from cdmw.ui.shell.about_documentation_en import AboutDocumentationEnglishMixin
from cdmw.ui.shell.compact.registry import COMPACT_TOOL_SPECS
# Shared with Help > Documentation, which opens these manuals (cdmw/ui/shell/wiki_links.py).
from cdmw.ui.shell.wiki_links import WIKI, manual_slug, manual_url
from cdmw.ui.shell.error_reference_guidance import (
    MESSAGE_AREAS, MESSAGE_REFERENCE_INTRO, RECOVERY_GUIDANCE, EXTERNAL_ERROR_GUIDE,
    WIKI_REFERENCE_FILES,
)
from cdmw.ui.shell.error_reference import (
    CODE_GUIDANCE,
    ERROR_REFERENCE_GROUPS,
    build_error_group_html,
    build_error_reference_sections,
)
from cdmw.ui.shell.error_reference_data import ERROR_REFERENCE, MESSAGE_REFERENCE, DYNAMIC_REFERENCE

#: GitHub stops rendering a Wiki page partway past about this size, so the export refuses a
#: manual over it rather than publish one whose end is cut off.
WIKI_PAGE_LIMIT = 450_000
#: Where the Wiki tests fail, well before the limit: a manual that is filling up is caught
#: while a Help edit still has room, instead of at publication with nothing left to trim.
WIKI_PAGE_BUDGET = 430_000

REPOSITORY = "https://github.com/Ratty123/CDMW-Full"
WIKI_RAW = "https://raw.githubusercontent.com/wiki/Ratty123/CDMW-Full/"
PAGE_TOPICS = {
    "Home": ("overview", "safety"),
    "Getting-Started": ("first_run_checklist",),
    "Tools-and-Navigation": ("documentation_index",),
    "Archive-Browser": ("archive_browser", "archive_guides", "prefab_inspector", "hkx_physics_editor"),
    "Create-New-Item": ("new_item_studio",),
    "Mesh-Editor": ("mesh_editor",),
    "Textures": (
        "workflow_overview", "texture_workflow_guides", "texture_editor",
        "replace_assistant", "texture_recolor", "compare_review",
        "workflow_profiles", "workflow_rules", "workflow_matched_files",
        "dds_output", "upscaling_backends", "workflow_planner_profiles",
        "workflow_planner_paths",
    ),
    "Placement-and-Animations": ("placement_studio",),
    "Speed-and-Prefabs": ("speed_prefabs",),
    "Game-Tables": ("game_tables",),
    "Prefabs-and-World": ("prefabs_world",),
    "UI-and-HUD-Studio": ("ui_hud_studio",),
    "Audio-and-Voiceover": ("audio_studio",),
    "Morph-and-Refit": ("morph_refit",),
    "Blender-Bridge": ("blender_bridge",),
    "Live-Link": ("live_link",),
    "Projects-and-Conflicts": ("projects_conflicts",),
    "Model-Library": ("model_library",),
    "Item-Icons": ("icon_creator",),
    "Mod-Management": ("mod_management", "mod_package_retrofit", "mod_packaging"),
    "Independent-Item-Packages": (),
    "Translations-and-Text-Search": ("translation_studio", "text_search"),
    "Formats-and-Research": ("format_explorer", "research"),
    "Settings-and-Profiles": ("profile_settings", "window_layout", "settings_files"),
    "AI-Connections": ("ai_connections",),
    "Troubleshooting-and-Reporting": ("troubleshooting",),
    "Error-Code-Library": ("error_code_library", *("error_messages_" + area for area in MESSAGE_AREAS), "external_errors"),
    "FAQ": ("faq",),
    "Contributing": ("contributing",),
}
TOPIC_PAGE = {topic: page for page, topics in PAGE_TOPICS.items() for topic in topics}
PAGE_REFERENCES = {
    "Getting-Started": ("README.md#install",),
    "Archive-Browser": ("cdmw/ui/archive_browser/README.md",),
    "Create-New-Item": ("cdmw/ui/new_item/README.md",),
    "Mesh-Editor": ("cdmw/ui/mesh_editor/README.md", "cdmw/ui/mesh_editor/SHADER_CONTROLS.md"),
    "Textures": ("cdmw/ui/texture_workflow/README.md", "cdmw/ui/replace_assistant/README.md"),
    "Model-Library": ("cdmw/ui/model_library/README.md",),
    "Item-Icons": ("cdmw/ui/item_icons/README.md",),
    "Mod-Management": ("cdmw/ui/new_item/README.md#output-review-and-mod-management",),
    "Independent-Item-Packages": (
        "cdmw/ui/new_item/INDEPENDENT_ITEMS.md",
        "cdmw/services/INDEPENDENT_TEXTURES.md",
    ),
    "Translations-and-Text-Search": ("cdmw/ui/text_search/README.md",),
    "Formats-and-Research": (
        "docs/crimson-desert-research.md", "schemas/archive_content_capabilities.v1.json",
    ),
    "Game-Tables": ("schemas/cdpatch.v1.json",),
    "Prefabs-and-World": ("cdmw/ui/prefabs_world/README.md",),
    "UI-and-HUD-Studio": ("cdmw/ui/ui_hud_studio/README.md",),
    "Audio-and-Voiceover": ("cdmw/ui/audio_studio/README.md",),
    "Morph-and-Refit": ("cdmw/ui/mesh_editor/README.md",),
    "Blender-Bridge": ("cdmw/services/blender_bridge/README.md", "cdmw/blender_addon/README.md"),
    "Live-Link": ("cdmw/ui/live_link/README.md", "schemas/live_link_v1.json"),
    "Projects-and-Conflicts": ("cdmw/ui/saved_work/README.md", "cdmw/ui/tools/README.md"),
    "AI-Connections": ("README.md#safety-and-limitations", "cdmw/mcp/coverage.json"),
    "Troubleshooting-and-Reporting": ("README.md#privacy-and-support", "SECURITY.md"),
}
MANUAL_GROUPS = (
    ("Start Here", ("Home", "Getting-Started", "Tools-and-Navigation", "FAQ")),
    ("Assets", ("Archive-Browser", "Create-New-Item", "Model-Library", "Item-Icons")),
    ("Authoring", ("Mesh-Editor", "Placement-and-Animations", "Speed-and-Prefabs", "Game-Tables", "Prefabs-and-World", "UI-and-HUD-Studio", "Audio-and-Voiceover", "Morph-and-Refit", "Blender-Bridge", "Live-Link", "Textures")),
    ("Utilities", ("Mod-Management", "Projects-and-Conflicts", "Independent-Item-Packages", "Translations-and-Text-Search", "Formats-and-Research")),
    ("Help", ("Settings-and-Profiles", "AI-Connections", "Troubleshooting-and-Reporting", "Error-Code-Library", "Contributing")),
)
_CONTROLS = (
    "Mesh Data", "Vertex Parameters", "Position", "UV Coordinates", "Normals", "Skin Weights",
    "Apply", "Discard", "Authored cloth profile", "Use profile in preview", "Edit profile for mod",
    "Apply profile edit", "Restore profile assignment", "Finish Edit Mesh", "Build Mod", "Free Edit",
    "Exact Game Asset", "Finish", "Restore", "Undo/Redo", "Create", "Edit", "Draw", "Freehand",
    "Straight", "Arc", "Circle", "Stroke smoothing", "Bend", "Follow scalp", "Move reach",
    "Build plan", "Apply placement", "Mod folder · DMM", "Mod folder", "Item package · .cdmw",
    "Add to existing mod", "Import Replacement...",
    "Open in Mesh Editor", "View", "Mod", "Include", "Output Preview", "Mesh islands",
    "Solid (Textured)", "Base Color", "Solid + Wire", "X-Ray", "Bounds", "Bones", "Orbit", "Fit", "Frame Selected",
    "Fit to body", "Reset", "Bake", "Modify Original", "Start next edit pass", "Resume current edit",
    "Add to Archive Browser", "Edited results", "Export Mesh File", "Import", "Settings",
    "Archive Locations", "Open Folder", "Auto-Match", "Reload Folder", "Review & Export",
    "Weights on next import", "Transfer from template", "Keep imported weights", "Export rig GLB…",
    "Fit to template", "Reset rotation",
    "Finish and return to Create New Item", "Use Mesh Editor changes", "Create Part", "Paint whole model",
    "Template cloth / physics", "Cloth paint (experimental)", "Components", "Body underneath",
    "Browse installed models", "Show fitting reference", "Brush", "Eraser",
    "Import again with Transfer from template", "Mesh Editor and cloth",
    "Move", "Rotate", "Scale", "Uniform scale", "Template", "Identity", "Distribution", "Output",
    "Glow", "Translucency", "Shader experiments", "Parts", "Part colors", "Report a Problem",
    "Island colors", "Open Parts on hover", "Fit all enabled garments", "Use the authored body",
    "Take weights from the body", "Pull to skin", "Back to Inspector", "Continue Earlier Work...",
    "Drafts & Mods", "Continue Editing", "Delete...", "Remove from List...",
    "Add Mod Folder...", "Choose a Draft...", "Name Draft...", "New Project...", "Move to Project...",
    "Duplicate...", "Save Changes", "Include the body", "Keep layers underneath (experimental)",
    "Underlying parts (experimental)", "Find layers", "Add item packages",
    "Open Prefab Inspector...", "Only rows I can change", "Swap for another file...", "Duplicate this object",
    "Remove this object", "Undo this row", "Undo all changes", "Save changes...", "Item Package (.cdmw)...",
    "Add to Item Package...", "Loose Folder...", "Export Prefab Edit JSON...", "Import Prefab Edit JSON...",
    "Save as DMM Mod", "Edit HKX Physics",
    "Edit Game Table Values...", "Load table", "Set value", "Write DMM Mod…", "Game table changes…",
    "Edit Action Chart...", "Find Action Chart by Character...", "Edit Chart", "Set for This Animation",
    "Set Event Fields", "Replace Everywhere", "Apply and Re-read", "Export DMM Mod...", "Send to DMM",
    "Save Mod Folder...", "Action Charts", "Open Action Chart Mod...", "Use Clip Length", "Show in Archive Browser",
    "Other Charts Playing This Clip...", "Change in Ticked Charts",
    "Refresh Research", "Extract Selected Set", "Find References", "Scan UI Rect References", "Save Note",
    "Import Replacement", "Apply Replacement", "Keep Imported Weights", "Reduce to Six Influences",
    "Move to Parent Bones", "Add Bones to Model (Experimental)",
    "Imported Materials & Textures",
    "Transfer from Original", "Export Rig GLB...", "Export Rig GLB…", "Rig & Weights", "Weights from the last import",
    "Normalize Weights", "Weight colours", "Active bone", "Search bones", "Frame bone", "Frame influence",
    "Weight step", "Weight +", "Weight -",
    "Painted cloth", "Follows the template's cloth", "Gets cloth guides of its own (experimental)",
    "Pin brush", "Unpin brush", "Pin selection", "Experimental features", "Create cloth guides",
    "Cloth pins (experimental)", "Pin guides at or above Y", "Use painted pins", "Create / update guides",
    "Copy shape", "Remove shape", "Scale all sizes", "Apply shape edits", "Restore source shapes",
    "Collision sources", "Cloth profile",
    "Fit to Original", "Reset Placement", "Keep Original Materials", "Quick turn", "Open Package in CDMW...",
    "Import custom hair mesh...", "Apply edited DDS...", "Apply hair color", "Reference pieces",
    "Load Table", "Open Linked Row", "Find Where This Row Is Used", "Add Condition", "Add to Recipe",
    "Save Recipe...", "Open Recipe...", "Export CSV...", "Export JSON...", "Open in Game Tables",
    "Advanced: All Proven Fixed-Width Scalars (Experimental)",
    "Export Mod...", "Open Mod...", "Batch Apply", "Edit in Texture Editor", "Swap Path...", "Reset Path",
    "Show in Browse Archives", "Zero Film Grain, Chromatic Aberration & Vignette", "Check All", "Check None",
    "Reset Every Quick-Tweak", "Start from...", "Save recipe...", "Open recipe...", "Reopen mod...",
    "Rebase onto current game files", "Replace with a file...", "Edit atlas DDS in Texture Editor",
    "Copy textureid(...)", "Export to folder", "Send to DMM", "DMM HUD Mod Merger", "Find HUD mods",
    "Merge the ticked mods", "Remove selected edits", "Remove every edit", "Write Loose Mod...",
    "Check Batch", "Choose Replacement...", "Match Files from Folder...", "Add to Batch Replace",
    "Edit Subtitle in Edit Translations", "Export WAV + Script...", "Cancel Export",
    "Project workspace (.cdmwproj)", "Import .cdmwproj.zip...", "Export .cdmwproj.zip...", "Add Recipe...",
    "Link Selected Work", "Adopt Selected Work", "Add to Active Project (.cdmwproj)", "Save Preset...", "Check Build",
    "Build Unified Mod...", "Dry-Run in Conflict Inspector", "Conflict Inspector", "Patch Health", "Scan Loadout",
    "Include disabled mods", "Deep Scan All", "Copy DMM Steps", "Export Report...", "Audit Loadout", "Preview Rebase",
    "Apply Rebase", "Edit in Blender", "Install / Update Bridge in Blender", "Fast Apply (clean edits)",
    "Review Blender's return", "Apply + Also Preview in Live Edit", "Apply Blender's version",
    "Update Blender instead", "Continue in Import Replacement", "Drop old cloth binding", "Choose blender.exe...",
    "Send to Create New Item", "Pull Target Rig & Reference Body from CDMW", "Setup...", "Pick from Game",
    "Preview in Live Edit", "Preview Painted Material in Live Edit", "Preview Original Model in Live Edit",
    "Draw in Game", "Stow in Game", "Preview Move Speed in Game (Speed & Prefabs set)", "Clear Live Preview",
    "Promote Live Edits", "To a CDMW Draft", "Keep Last Preview as a Mod", "Apply in Create New Item",
    "Apply in Placement & Animations", "Apply Move Speed in Speed & Prefabs", "Apply Materials in Mesh Editor",
    "Open Promoted Record...", "Use Live Edit's Current Edits Again", "Write Settings...", "Get Crimson Live Edit",
    "Other Body Source", "DMM Body Mod...", "Local .pac File...", "Cross-Body / Port Outfit",
    "Hybrid Smart Retarget (keep the outfit's weights)", "Hybrid Smart Retarget", "Port outfit",
    "Fit without porting", "Refuse bones the body's skeleton lacks (recommended)",
    "Transfer body jiggle (Experimental)", "Transfer the body's jiggle to the outfit", "Max surface distance",
    "Leave Rigid component pieces unchanged", "Blend jiggle-bone weights", "Restore original jiggle",
    "Apply jiggle transfer", "Refresh preview", "Use another shipped shrink tag for this outfit",
    "Custom rule (Advanced)", "Load shipped shrink tags", "Use custom rule", "Use the shipped tag only",
    "Clear body hiding", "Port & build options (Experimental)", "Cross-Body Port…", "Stop porting", "Batch Queue",
    "Add outfit…", "Clear list", "Bundle into one DMM pack", "Start batch", "Cancel batch", "Show in Browse",
    "Show jiggle regions", "Jiggle motion preview", "Body hiding (shrink tag, experimental)",
)
# A sentence that opens with a control's name and describes it is not a step.
_CONTROL_SUBJECT = re.compile(
    r"^(?:" + "|".join(re.escape(name) for name in sorted(_CONTROLS, key=len, reverse=True))
    + r") (?:is|are|appears|stays|reads)\b"
)
_INLINE_MARKUP = re.compile(r"(`[^`\n]+`|\[[^\]\n]+\]\([^)\n]+\)|\*\*[^*\n]+\*\*)")
_ADVANCED_MESH_SECTIONS = frozenset({
    "Material experiments", "Vertex Parameters", "Authored cloth profiles",
    "Hair Tools (Experimental)", "Rig & Weights",
    "Cloth guides, pins and collision shapes (experimental)",
})


def _sentences(text: str) -> list[str]:
    """Split prose at sentence ends, protecting controls, links and file identifiers."""
    protected = []
    def mask(match):
        protected.append(match[0])
        return f"\x00{len(protected) - 1}\x00"
    masked = _INLINE_MARKUP.sub(mask, text)
    pieces = []
    start = 0
    for index, character in enumerate(masked):
        end = character in "。！？"
        if character in ".!?" and not (character == "." and (
            (index and masked[index - 1] == ".") or masked[index + 1:index + 2] == "."
        )):
            rest = masked[index + 1:]
            following = rest.lstrip()
            end = not rest or (len(rest) != len(following) and bool(following) and (
                following[0].isupper() or "\uac00" <= following[0] <= "\ud7af"
                or following.startswith(("\x00", '"', "“", "«"))
            ))
        if end:
            pieces.append(masked[start:index + 1].strip())
            start = index + 1
    if masked[start:].strip():
        pieces.append(masked[start:].strip())
    return [re.sub(r"\x00(\d+)\x00", lambda match: protected[int(match[1])], piece) for piece in pieces]


@lru_cache(maxsize=14)
def _control_labels(locale: str) -> dict[str, frozenset[str]]:
    """Map each control label a locale can show to the English names it stands for."""
    catalogue = load_builtin_catalog(locale)["translations"]
    labels = {}
    for name in _CONTROLS:
        for label in (name, str(catalogue.get(name, name))):
            labels.setdefault(label, set()).add(name)
    return {label: frozenset(names) for label, names in labels.items()}


@lru_cache(maxsize=14)
def _control_pattern(locale: str):
    patterns = []
    for name in sorted(_control_labels(locale), key=len, reverse=True):
        cjk = any("\u3040" <= char <= "\u9fff" for char in name)
        korean = any("\uac00" <= char <= "\ud7af" for char in name)
        if korean:
            # Korean particles attach to control names; short names must not match inside words.
            suffix = r"(?=\W|$|(?:에서는|으로|에서|은|는|이|가|을|를|와|과|로|에|도|만)(?=\W|$))"
            patterns.append(r"(?<!\w)" + re.escape(name) + suffix)
        else:
            # "Move away" is the pointer, not the Move tool; "Create New Item",
            # "Mod Management", "Definitive Mod Manager" and hyphenated compounds
            # such as "Mod-Verwaltung" are names, not the Create button or Mod toggle.
            exception = {
                "Move": r"(?! away\b)", "Create": r"(?! New Item\b)", "Mod": r"(?! Manage(?:ment|r)\b)(?!-)",
                # Blender's own glTF export and import labels, not CDMW controls.
                "Include": r"(?! All Bone Influences\b)", "Import": r"(?! > glTF\b)",
            }.get(name, "")
            before = r"(?<![\w-])" if name == "Mod" else r"(?<!\w)"
            patterns.append(re.escape(name) if cjk else before + re.escape(name) + r"(?!\w)" + exception)
    return re.compile("|".join(patterns))


def _control_matches(text: str, locale: str) -> tuple[list[str], list]:
    """Split text around inline markup and find the control labels outside it."""
    parts = _INLINE_MARKUP.split(text)
    return parts, [(index, match) for index, part in enumerate(parts) if not index % 2 for match in _control_pattern(locale).finditer(part)]


def _render_controls(parts: list[str], chosen: set[tuple[int, int]], locale: str) -> str:
    emphasized = "".join(
        part if index % 2 else _control_pattern(locale).sub(
            lambda match: "**" + match[0] + "**" if (index, match.start()) in chosen else match[0], part)
        for index, part in enumerate(parts)
    )
    # Without spaces between words (Chinese, Japanese), names can match back to back.
    # GitHub cannot pair "**A****B**" and shows the asterisks, so join them as "**AB**".
    return re.sub(r"(?<=[^\s*])\*\*\*\*(?=[^\s*])", "", emphasized)


def _emphasize_controls(text: str, locale: str) -> str:
    parts, found = _control_matches(text, locale)
    return _render_controls(parts, {(index, match.start()) for index, match in found}, locale)


def _boundaries(part: str, match) -> int:
    """Count the sides where a label meets punctuation, a quote or an edge; spaces separate every word."""
    return sum(not re.match(r"[\w\s]", side) for side in (part[match.start() - 1:match.start()], part[match.end():match.end() + 1]))


def _emphasize_paired(units: list[str], source_units: list[str], locale: str) -> list[str]:
    """For each control the English units mark, bold the nearest translated label that names it."""
    # Translated labels are often ordinary words: 位置, 出力 and 編集 run through
    # Chinese and Japanese prose, and German capitalizes every noun. Only a label
    # the English source marks is bold, as often as the source marks it. Translations
    # merge and split sentences, so a control may land one unit away from its source.
    english, labels = _control_labels("en"), _control_labels(locale)
    found = [_control_matches(unit, locale) for unit in units]
    candidates = {(position, index, match.start()): match for position, (_, matches) in enumerate(found) for index, match in matches}
    chosen = set()
    for source_position, source_unit in enumerate(source_units):
        target = source_position * len(units) / len(source_units)
        for _, control in _control_matches(source_unit, "en")[1]:
            options = [
                key for key, match in candidates.items()
                if key not in chosen and abs(key[0] - target) <= 1.5 and english[control[0]] & labels[match[0]]
            ]
            if options:
                # Where a label repeats, the copy set apart by quotes or punctuation is the control.
                chosen.add(min(options, key=lambda key: (
                    abs(key[0] - target), -_boundaries(found[key[0]][0][key[1]], candidates[key]), key,
                )))
    return [
        _render_controls(parts, {key[1:] for key in chosen if key[0] == position}, locale)
        for position, (parts, _) in enumerate(found)
    ]


_EXPERIMENTAL_CONTROLS = re.compile(
    "|".join(re.escape(name) for name in sorted(_CONTROLS, key=len, reverse=True) if "experimental" in name.lower())
)


def _sentence_kind(source: str) -> str:
    # A step that names a control called "... (experimental)" is still a step;
    # the warning is the sentence that says what is unproven.
    if _is_instruction(source) and not _EXPERIMENTAL_CONTROLS.match(source):
        source = _EXPERIMENTAL_CONTROLS.sub("", source)
    if re.search(r"\b(experimental|unverified|not (?:been )?tested in game|may (?:be wrong|not work)|not proof|does not (?:verify|establish))\b", source, re.IGNORECASE):
        return "WARNING"
    if re.search(r"\b(unsupported|read-only|not editable|requires?|cannot|do not|does not|depends on|needs? a|source mismatch|not inferred|remain(?:s)? hidden|temporarily hidden|block(?:s)?|refus(?:e|es))\b", source, re.IGNORECASE):
        return "NOTE"
    return ""


def _is_instruction(source: str) -> bool:
    if _CONTROL_SUBJECT.match(source):
        return False
    if re.match(r"^[A-Z][A-Za-z &/().+-]*? (?:shows|writes|clears|restores|keeps|opens|loads|includes|requires|retains|starts|accepts|provides|supports?|remains|permits|controls|offers|previews|selects?)\b", source):
        return False
    return bool(re.match(r"(?:Use|Open|Choose|Select|Start|Import|Move|Compare|Browse|Review|Read|Load|Inspect|Enter|Follow|Keep|Run|Set|Add|Clear|Reset|Bake|Export|Apply|Turn|Tick|Under|For an existing|For external|To verify|When fitting)\b", source))


def _readable_prose(source: str, translated: str, locale: str, *, alert: str = "", portable: bool = False) -> str:
    originals, sentences = _sentences(source), _sentences(translated)
    # Translations may combine sentences. Never infer which translated clause is a warning.
    kinds = [_sentence_kind(sentence) for sentence in originals]
    instructions = [_is_instruction(sentence) for sentence in originals]
    if len(originals) != len(sentences):
        common = kinds[0] if kinds and len(set(kinds)) == 1 else ""
        kinds = [common] * len(sentences)
        instructions = [bool(instructions) and all(instructions)] * len(sentences)
    groups = []
    for sentence, kind, instruction in zip(_emphasize_paired(sentences, originals, locale), kinds, instructions):
        kind = alert or kind
        instruction = instruction and not kind
        if not groups or groups[-1][:2] != (kind, instruction):
            groups.append((kind, instruction, []))
        groups[-1][2].append(sentence)
    rendered = []
    has_steps = any(instruction for _, instruction, _ in groups)
    for kind, instruction, items in groups:
        if len(items) == 1 and not instruction and (kind or not has_steps):
            body = items[0]
        else:
            marker = "1. " if instruction else "- "
            body = "\n".join(marker + item for item in items)
        if kind:
            if portable:
                # GitHub Wiki leaves alert markers literal inside HTML details blocks.
                label = "Warning" if kind in {"WARNING", "CAUTION"} else "Info"
                label = str(load_builtin_catalog(locale)["translations"].get(label, label))
                title = ("⚠️ " if kind in {"WARNING", "CAUTION"} else "ℹ️ ") + label
                body = "> **" + title + "**\n>\n" + "\n".join("> " + line for line in body.splitlines())
            else:
                body = "> [!" + kind + "]\n" + "\n".join("> " + line for line in body.splitlines())
        rendered.append(body)
    return "\n\n".join(rendered)


def _readable_guide(source: str, translated: str, locale: str, *, mesh: bool = False, faq: bool = False) -> str:
    originals, blocks = source.split("\n\n"), translated.split("\n\n")
    if len(originals) != len(blocks):
        raise ValueError("Documentation block structure differs: " + locale)
    catalogue = load_builtin_catalog(locale)["translations"]
    rendered = []
    folded = False
    details_depth = 0
    skip_heading = False
    for index, (original, block) in enumerate(zip(originals, blocks)):
        portable = folded or details_depth > 0
        following = originals[index + 1] if index + 1 < len(originals) else ""
        heading = re.match(r"^## ([^\n]+)$", following)
        anchor = re.fullmatch(r'<a id="[^"]+"></a>', original)
        if mesh and anchor and heading:
            if folded:
                rendered.append("</details>")
                folded = False
            if heading[1] in _ADVANCED_MESH_SECTIONS:
                title = blocks[index + 1][3:]
                # GitHub cannot jump to a custom anchor inside a closed details body.
                # Keep the target visible immediately before the expandable title.
                rendered.append(block)
                rendered.append("<details>\n<summary><strong>" + html.escape(title) + "</strong></summary>")
                folded = True
                skip_heading = True
                continue
        elif skip_heading and original.startswith("## "):
            skip_heading = False
            continue
        elif folded and original.startswith(("## ", "### ")):
            rendered.append("</details>")
            folded = False
        question = re.match(r"^\*\*(.+?)\*\* (.+)$", block)
        if faq and question:
            source_answer = re.match(r"^\*\*(.+?)\*\* (.+)$", original)
            # Short answers read as one paragraph, not a procedure per sentence.
            answer = _emphasize_paired([question[2]], [source_answer[2]], locale)[0]
            block = "#### " + question[1] + "\n\n" + answer
        elif original.startswith("> [!"):
            kind = original.split("]", 1)[0][4:]
            source_body = "\n".join(line[2:] for line in original.splitlines()[1:])
            translated_body = "\n".join(line[2:] for line in block.splitlines()[1:])
            block = _readable_prose(source_body, translated_body, locale, alert=kind, portable=portable)
        elif original and not original.startswith(("#", "<", "|", "- ", "1. ", "[")):
            block = _readable_prose(original, block, locale, portable=portable)
            label = "Preview" if original.startswith("Open Mesh Data > Cloth > Authored cloth profile") else "Edit" if original.startswith("Under Edit profile for mod") else ""
            if label:
                block = "**" + str(catalogue.get(label, label)) + "**\n\n" + block
        elif not original.startswith(("#", "<")):
            # List items and table cells pair one by one with the English block;
            # the separators between them keep a control in its own item or cell.
            units, source_units = (re.split(r"(\n|(?<!\\)\|)", text) for text in (block, original))
            block = "".join(_emphasize_paired(units, source_units, locale))
        rendered.append(block)
        details_depth += original.count("<details>") - original.count("</details>")
    if folded:
        rendered.append("</details>")
    return "\n\n".join(rendered)


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["Node | str"] = field(default_factory=list)


class DocumentParser(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.stack = [self.root]
        self.feed(text)
        if len(self.stack) != 1:
            raise ValueError("Unclosed documentation HTML")

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in {"br", "hr", "img", "input", "meta", "link"}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if tag in {"br", "hr", "img", "input", "meta", "link"}:
            return
        if len(self.stack) == 1 or self.stack[-1].tag != tag:
            raise ValueError(f"Mismatched documentation HTML: {tag}")
        self.stack.pop()

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def page_slug(page: str, locale: str) -> str:
    return page if locale == "en" else f"{page}-{locale}"


def page_url(page: str, locale: str, anchor: str = "") -> str:
    return WIKI + page_slug(page, locale) + ("#" + anchor if anchor else "")


def _inline(node: Node | str, locale: str, *, literal: bool = False) -> str:
    if isinstance(node, str):
        text = re.sub(r"\s+", " ", node)
        # A literal asterisk in prose, such as a *.xml wildcard, must not open emphasis.
        return text if literal else text.replace("*", r"\*")
    literal = literal or node.tag == "code"
    body = "".join(_inline(child, locale, literal=literal) for child in node.children)
    if node.tag in {"b", "strong"}:
        return f"**{body.strip()}**"
    if node.tag in {"i", "em"}:
        return f"*{body.strip()}*"
    if node.tag == "code":
        body = body.strip()
        fence = "`" * (max((len(run) for run in re.findall(r"`+", body)), default=0) + 1)
        padding = " " if body.startswith("`") or body.endswith("`") else ""
        return f"{fence}{padding}{body}{padding}{fence}"
    if node.tag == "a":
        target = node.attrs.get("href", "")
        if target.startswith("topic:"):
            topic = target[6:]
            if topic not in TOPIC_PAGE:
                raise ValueError(f"Unmapped documentation topic: {topic}")
            anchor = "" if topic == "documentation_index" else topic
            target = page_url(TOPIC_PAGE[topic], locale, anchor)
        return f"[{body.strip()}]({target})"
    if node.tag == "br":
        return " "
    return body


def _blocks(node: Node, locale: str, *, heading_level: int = 3) -> str:
    blocks = []
    for child in node.children:
        if isinstance(child, str):
            if child.strip():
                blocks.append(child.strip())
            continue
        if child.tag in {"p", "h4", "h3", "h2", "h1"}:
            prefix = "#" * heading_level + " " if child.tag.startswith("h") else ""
            body = prefix + _inline(child, locale).strip()
            if child.attrs.get("id"):
                body = f'<a id="{child.attrs["id"]}"></a>\n\n' + body
            if child.attrs.get("data-alert"):
                body = f'> [!{child.attrs["data-alert"]}]\n> ' + body
            blocks.append(body)
        elif child.tag in {"ul", "ol"}:
            items = []
            for item in child.children:
                if isinstance(item, Node) and item.tag == "li":
                    prefix = "1. " if child.tag == "ol" else "- "
                    items.append(prefix + _inline(item, locale).strip())
            blocks.append("\n".join(items))
        elif child.tag == "table":
            rows = []
            for row in child.children:
                if isinstance(row, Node) and row.tag in {"thead", "tbody"}:
                    row_nodes = row.children
                else:
                    row_nodes = [row]
                for row_node in row_nodes:
                    if not isinstance(row_node, Node) or row_node.tag != "tr":
                        continue
                    cells = [
                        _inline(cell, locale).strip().replace("|", "\\|")
                        for cell in row_node.children
                        if isinstance(cell, Node) and cell.tag in {"td", "th"}
                    ]
                    rows.append(cells)
            if rows:
                if any(len(row) != len(rows[0]) for row in rows):
                    raise ValueError("Uneven documentation table")
                rows.insert(1, ["---"] * len(rows[0]))
                blocks.append("\n".join("| " + " | ".join(row) + " |" for row in rows))
        elif child.tag in {"div", "section"}:
            if "doc-callout" in child.attrs.get("class", ""):
                kind = "WARNING" if "doc-warning" in child.attrs.get("class", "") else "NOTE"
                blocks.append(f"> [!{kind}]\n> " + _inline(child, locale).strip())
            else:
                blocks.append(_blocks(child, locale, heading_level=heading_level))
        else:
            raise ValueError(f"Unsupported documentation block: {child.tag}")
    return "\n\n".join(block for block in blocks if block)


def _translate_html(body: str, locale: str, translations: dict) -> str:
    def translate(source: str) -> str:
        value = translations.get(source, source)
        if not isinstance(value, str):
            raise ValueError(f"Unexpected plural in documentation: {source}")
        if locale != "en" and value == source and len(source.split()) > 3:
            raise ValueError(f"Untranslated {locale} documentation: {source}")
        return value
    return _translate_html_text(body, translate)


def _title(page: str, sections: dict, translate) -> str:
    if page == "Home":
        return "Crimson Desert Mod Workbench · " + translate("Documentation")
    if page == "Independent-Item-Packages":
        return translate("Independent items")
    if page == "Translations-and-Text-Search":
        return translate("Translations") + " / " + translate("Text Search")
    if page == "Formats-and-Research":
        return translate("Format Explorer") + " / " + translate("Research")
    topics = PAGE_TOPICS[page]
    return translate(sections[topics[0]]["title"])


def _compact_code_library(intro: str, locale: str) -> str:
    """The Error Code Library as the manual page shows it.

    Every code stays on the page, under its group's translated guidance. A code's own
    explanation, its verbatim messages and its source links are in the group's reference
    file (`build_reference_assets`), linked from the group; a manual reached GitHub's page
    budget with the explanations on the page (2026-11-24).
    """

    def code(name: str) -> str:
        return f'<code translate="no">{html.escape(name)}</code>'

    parts = [intro]
    for group, (title, guide) in ERROR_REFERENCE_GROUPS.items():
        rows = [row for row in ERROR_REFERENCE if row['group'] == group]
        parts.append(f'<h4 id="errors-{group}">{html.escape(title)}</h4>{guide}')
        parts.append(f'<p><a href="{WIKI_RAW}reference/{locale}/codes-{group}.txt">'
                     f'{WIKI_REFERENCE_FILES["codes"]}</a></p>')
        explained = [row['code'] for row in rows if row['code'] in CODE_GUIDANCE]
        if explained:
            parts.append(f'<p>{WIKI_REFERENCE_FILES["explained_codes"]} '
                         + ', '.join(code(name) for name in explained) + '</p>')
        rest = [row for row in rows if row['code'] not in CODE_GUIDANCE]
        if group == 'native_tools':
            # Each of these is explained by its recovery step, so list them under it.
            for key, (label, _remedy) in RECOVERY_GUIDANCE.items():
                codes = [row['code'] for row in rest if row['recovery'] == key]
                if codes:
                    parts.append(f'<p><a href="{WIKI_RAW}reference/{locale}/recovery.txt">{html.escape(label)}</a>: '
                                 + ', '.join(code(name) for name in codes) + '</p>')
            listed = {row['code'] for row in rest if row['recovery'] in RECOVERY_GUIDANCE}
            rest = [row for row in rest if row['code'] not in listed]
        if rest:
            parts.append(f'<p>{WIKI_REFERENCE_FILES["group_codes"]} '
                         + ', '.join(code(row['code']) for row in rest) + '</p>')
    return ''.join(parts)


def manual_sizes(manuals: dict[str, str]) -> dict[str, int]:
    """Each language's manual in UTF-8 bytes, which is what GitHub's limit counts."""

    return {language.code: len(manuals[manual_path(language.code)].encode("utf-8"))
            for language in BUILTIN_LANGUAGES}


def build_pages() -> dict[str, str]:
    """Render individual guides in memory for manual composition and migration."""
    builder = AboutDocumentationEnglishMixin()
    builder.settings_file_path = "CrimsonDesertModWorkbench.cfg"
    builder.archive = type("DocumentationArchive", (), {"archive_cache_root": "workspace/cache"})()
    sections = {section["id"]: section for section in builder._build_about_sections()}
    unmapped = sorted(sections.keys() - TOPIC_PAGE.keys())
    if unmapped:
        raise ValueError("Unmapped Help documentation topics: " + ", ".join(unmapped))
    reference_assets = build_reference_assets()
    result = {}
    source_fingerprint = hashlib.sha256(b"".join(
        (ROOT / "cdmw/ui/shell" / name).read_bytes()
        for name in ("about_documentation_en.py", "error_reference.py", "error_reference_data.py", "error_reference_guidance.py")
    )).hexdigest()[:12]
    for language in BUILTIN_LANGUAGES:
        locale = language.code
        translations = load_builtin_catalog(locale)["translations"]
        translate = lambda text: str(translations.get(text, text))
        for page, topics in PAGE_TOPICS.items():
            language_bar = "🌐 " + " · ".join(
                f"[{entry.display_name}]({page_url(page, entry.code)})"
                for entry in BUILTIN_LANGUAGES
            )
            title = _title(page, sections, translate)
            parts = [
                f"# {title}",
                f"[⌂ {translate('Home')}]({page_url('Home', locale)}) · "
                f"[☰ {translate('Documentation Index')}]({page_url('Tools-and-Navigation', locale)}) · "
                f"[🌐 {translate('Language')}]({WIKI}Languages)",
            ]
            if page == "Home":
                parts.extend([
                    language_bar,
                    f"[⬇ {translate('Download')}]({REPOSITORY}/releases) · "
                    f"[{translate('Source')}]({REPOSITORY}) · "
                    f"[CHANGELOG.md]({REPOSITORY}/blob/main/CHANGELOG.md)",
                    "## " + translate("Start Here") + "\n\n" + " · ".join(
                        f"[{_title(target, sections, translate)}]({page_url(target, locale)})"
                        for target in ("Getting-Started", "Create-New-Item", "Mesh-Editor")
                    ),
                ])
            if page == "Tools-and-Navigation":
                rows = [f"| {translate('Name')} | {translate('Path')} |", "|---|---|"]
                for spec in COMPACT_TOOL_SPECS:
                    topic = spec.key if spec.key in TOPIC_PAGE else {
                        "new_item_studio": "new_item_studio", "item_icons": "icon_creator",
                        "textures": "workflow_overview", "translation_studio": "translation_studio",
                        "saved_work": "mesh_editor",
                    }.get(spec.key, spec.key)
                    target = TOPIC_PAGE[topic]
                    rows.append(f"| [{translate(spec.label)}]({page_url(target, locale)}) | {translate(spec.category)} > {translate(spec.label)} |")
                parts.append("\n".join(rows))
            visible_topics = [topic for topic in topics if sections[topic]["html"].strip()]
            if len(visible_topics) > 1 and page != "Home":
                topic_links = "\n".join(
                    f"- [{translate(sections[topic]['title'])}](#{topic})" for topic in visible_topics
                )
                parts.append(f'<details>\n<summary>{html.escape(translate("Documentation Index"))}</summary>\n\n{topic_links}\n\n</details>')
            for topic in visible_topics:
                section = sections[topic]
                source_html = section['html']
                if topic == 'settings_files':
                    # Help shows the user's actual paths; the public manual uses
                    # the same guidance with portable example paths instead.
                    for filename in ('README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md'):
                        source_html = source_html.replace(html.escape(str(ROOT / filename)), filename)
                if page == 'Error-Code-Library':
                    if topic.startswith('error_messages_'):
                        area = topic.removeprefix('error_messages_')
                        source_html = f'<p><a href="{WIKI_RAW}reference/{locale}/{area}.txt">{WIKI_REFERENCE_FILES["text"]}</a></p>'
                    elif topic == 'external_errors':
                        source_html = EXTERNAL_ERROR_GUIDE
                    elif topic == 'error_code_library':
                        reference_digest = hashlib.sha256(reference_assets[f'reference/{locale}/index.json'].encode('utf-8')).hexdigest()
                        intro = source_html.split('<h4 id="errors-', 1)[0]
                        source_html = (
                            f'<p>{WIKI_REFERENCE_FILES["intro"]}</p>'
                            f'<p><a href="{WIKI_RAW}reference/{locale}/index.json#sha256={reference_digest}">{WIKI_REFERENCE_FILES["json"]}</a></p>'
                            + _compact_code_library(intro, locale)
                        )
                body = _translate_html(source_html, locale, translations)
                parsed = DocumentParser(body).root
                if topic == "overview":
                    # The Help search field is outside the article in CDMW.
                    # Wiki navigation replaces that first, app-specific paragraph.
                    first_paragraph = next(node for node in parsed.children if isinstance(node, Node) and node.tag == "p")
                    parsed.children.remove(first_paragraph)
                    for node in parsed.children:
                        if isinstance(node, Node) and node.tag == "p" and "source build" in section["html"]:
                            if _inline(node, locale).strip() == translations.get(
                                "Documentation follows the source build it describes. Published releases and development builds can differ; check the release notes when controls or output options differ from your installed version.",
                                "Documentation follows the source build it describes. Published releases and development builds can differ; check the release notes when controls or output options differ from your installed version.",
                            ):
                                node.attrs["data-alert"] = "NOTE"
                if page in {"Create-New-Item", "Mesh-Editor"}:
                    entries = []
                    for index, node in enumerate(child for child in parsed.children if isinstance(child, Node) and child.tag == "h4"):
                        node.attrs["id"] = f"{topic}-{index + 1}"
                        entries.append(f'- [{_inline(node, locale)}](#{node.attrs["id"]})')
                    if entries:
                        parts.append(f'<details>\n<summary>{html.escape(translate("Documentation Index"))}</summary>\n\n' + "\n".join(entries) + "\n\n</details>")
                    alert_prefix = "Mod folder · DMM" if page == "Create-New-Item" else "Finish accepts"
                    original_paragraphs = [text for text in re.findall(r"<p>(.*?)</p>", section["html"], re.S) if text.startswith(alert_prefix)]
                    if len(original_paragraphs) != 1:
                        raise ValueError("Core guide alert paragraph is missing")
                    alert_text = _translate_html(original_paragraphs[0], locale, translations)
                    for node in parsed.children:
                        if isinstance(node, Node) and node.tag == "p" and _inline(node, locale).strip() == html.unescape(alert_text).strip():
                            node.attrs["data-alert"] = "WARNING" if page == "Create-New-Item" else "IMPORTANT"
                markdown = _blocks(parsed, locale, heading_level=2 if len(visible_topics) == 1 else 3)
                heading = f'<a id="{topic}"></a>'
                if len(visible_topics) != 1:
                    heading += f'\n\n## {translate(section["title"])}'
                if page == "Textures" and topic in {
                    "workflow_profiles", "workflow_rules", "workflow_matched_files",
                    "dds_output", "upscaling_backends", "workflow_planner_profiles", "workflow_planner_paths",
                }:
                    parts.append(f'{heading}\n\n<details>\n<summary>{html.escape(translate(section["title"]))}</summary>\n\n{markdown}\n\n</details>')
                else:
                    parts.extend([heading, markdown])
                if topic == 'external_errors':
                    # The steps themselves are in the recovery file (`build_reference_assets`).
                    recovery = (f'<h4 id="errors-recovery">{WIKI_REFERENCE_FILES["recovery"]}</h4>'
                                f'<p><a href="{WIKI_RAW}reference/{locale}/recovery.txt">'
                                f'{WIKI_REFERENCE_FILES["recovery_file"]}</a></p>')
                    parts.append(_blocks(DocumentParser(_translate_html(recovery, locale, translations)).root, locale))
            if page == "Independent-Item-Packages":
                source = sections["new_item_studio"]["html"]
                paragraphs = re.findall(r"<p>(.*?)</p>", source, re.S)
                selected = [text for text in paragraphs if text.startswith((
                    "Item package · .cdmw writes", "Use the player-facing name", "Add to existing mod",
                ))]
                if len(selected) != 3:
                    raise ValueError("Independent package guide paragraphs are missing")
                parts.append(_blocks(DocumentParser(_translate_html(
                    "".join(f"<p>{text}</p>" for text in selected), locale, translations
                )).root, locale))
            references = PAGE_REFERENCES.get(page, ())
            if references:
                parts.append("### " + translate("References"))
                parts.append("\n".join(
                    f"- [{Path(ref.split('#')[0]).name}]({REPOSITORY}/blob/main/{ref})"
                    for ref in references
                ))
            parts.append(f"---\n\nCDMW `{APP_VERSION}` · `{source_fingerprint}` · {language_bar}")
            result[page_slug(page, locale) + ".md"] = "\n\n".join(parts) + "\n"
    result["Languages.md"] = "# 🌐 Languages\n\n" + "\n".join(
        f"- [{language.display_name}]({page_url('Home', language.code)})"
        for language in BUILTIN_LANGUAGES
    ) + "\n"
    sidebar = [f"**[CDMW Full Wiki]({WIKI}Home)**", f"[🌐 Languages]({WIKI}Languages)"]
    for language in BUILTIN_LANGUAGES:
        catalogue = load_builtin_catalog(language.code)["translations"]
        translate = lambda text: str(catalogue.get(text, text))
        links = "\n".join(
            f"- [{_title(page, sections, translate)}]({page_url(page, language.code)})"
            for page in PAGE_TOPICS
        )
        sidebar.append(f"<details>\n<summary>{language.display_name}</summary>\n\n{links}\n\n</details>")
    result["_Sidebar.md"] = "\n\n".join(sidebar) + "\n"
    result["_Footer.md"] = f"[CDMW Full]({REPOSITORY}) · [🌐 Languages]({WIKI}Languages) · `{APP_VERSION}`\n"
    return result


def manual_path(locale: str) -> str:
    """Scope translated sidebars by folder without changing public Wiki page names."""
    return ("" if locale == "en" else locale + "/") + manual_slug(locale) + ".md"


def _guide_body(markdown: str) -> str:
    body = markdown.split("\n", 1)[1].strip()
    body = re.sub(r"\A\[⌂ [^\n]+\n\n", "", body, count=1)
    body = re.sub(r"\A🌐 [^\n]+\n\n", "", body, count=1)
    return re.sub(r"\n\n---\n\nCDMW [^\n]+\Z", "", body)


def build_manuals(guides: dict[str, str] | None = None) -> dict[str, str]:
    """Consolidate all guide content into one native-named manual per locale."""
    if guides is None:
        guides = build_pages()
    targets = {
        page_slug(page, language.code): (language.code, page)
        for language in BUILTIN_LANGUAGES for page in PAGE_TOPICS
    }
    missing = sorted(name + ".md" for name in targets if name + ".md" not in guides)
    if missing:
        raise ValueError("Missing source Wiki guides: " + ", ".join(missing))

    def rewrite_link(match, current: str):
        target, _, anchor = match[1][len(WIKI):].partition("#")
        if target not in targets:
            return match[0]
        locale, page = targets[target]
        anchor = anchor or "guide-" + page.lower()
        # A section of the same manual is on this page: the bare anchor is enough. The full
        # URL cost every link up to 85 bytes, a percent-encoded name and all.
        if locale == current:
            return "](#" + anchor + ")"
        return "](" + manual_url(locale, anchor) + ")"

    result = {}
    order = [page for _, pages in MANUAL_GROUPS for page in pages]
    for language in BUILTIN_LANGUAGES:
        locale = language.code
        catalogue = load_builtin_catalog(locale)["translations"]
        translate = lambda text: str(catalogue.get(text, text))
        home = guides[page_slug("Home", locale) + ".md"]
        titles = {
            page: translate("Home") if page == "Home" else guides[page_slug(page, locale) + ".md"].splitlines()[0][2:]
            for page in PAGE_TOPICS
        }
        provenance = re.search(r"^CDMW `[^`]+` · `[^`]+`", home, re.MULTILINE)
        if provenance is None:
            raise ValueError("Missing documentation provenance: " + locale)
        parts = [
            home.splitlines()[0],
            f"**{language.display_name}** · [🌐 {translate('Language')}]({WIKI}Languages)",
        ]
        contents = ['<a id="contents"></a>\n\n<details>\n<summary>' + html.escape(translate("Contents")) + '</summary>']
        sidebar = [
            "### " + translate("Contents"),
            f"**[{translate('Home')}]({manual_url(locale, 'guide-home')})**",
            "\n".join(f"- [{translate(title)}]({manual_url(locale, anchor)})" for title, anchor in (
                ("Start Here", "start-here"), ("Overview", "overview"), ("Safety Model", "safety"),
            )),
        ]
        for group, pages in MANUAL_GROUPS:
            contents.extend([
                "**" + translate(group) + "**",
                "\n".join(f"- [{titles[page]}](#guide-{page.lower()})" for page in pages),
            ])
            sidebar.extend([
                "**" + translate(group) + "**",
                "\n".join(f"- [{titles[page]}]({manual_url(locale, 'guide-' + page.lower())})" for page in pages if page != "Home"),
            ])
        contents.append("</details>")
        parts.append("\n\n".join(contents))
        for page in order:
            body = _guide_body(guides[page_slug(page, locale) + ".md"])
            if page == "Error-Code-Library":
                # Keep diagnostic literals untouched; fold the long catalogue
                # into translated areas without creating more Wiki pages.
                body = re.sub(
                    r'(<a id="errors-[^"]+"></a>)\n\n#{2,3} ([^\n]+)\n\n(.*?)(?=\n\n<a id="(?:errors-|error_messages_|external_errors)|\Z)',
                    lambda match: match[1] + '\n\n<details>\n<summary><strong>'
                    + html.escape(match[2]) + '</strong></summary>\n\n' + match[3] + '\n\n</details>',
                    body, flags=re.DOTALL,
                )
            else:
                body = _readable_guide(
                    _guide_body(guides[page + ".md"]), body, locale,
                    mesh=page == "Mesh-Editor", faq=page == "FAQ",
                )
            if page == "Home":
                heading = "## " + translate("Start Here") + "\n"
                if heading not in body:
                    raise ValueError("Home start section is missing: " + locale)
                body = body.replace(heading, '<a id="start-here"></a>\n\n' + heading, 1)
            body = re.sub(r"(?m)^(#{1,5}) ", r"#\1 ", body)
            body = re.sub(r"\]\((" + re.escape(WIKI) + r"[^)\n]+)\)",
                          lambda match, current=locale: rewrite_link(match, current), body)
            parts.extend([
                '---\n\n<a id="guide-' + page.lower() + '"></a>\n\n## ' + titles[page],
                body,
                f"[↑ {translate('Contents')}](#contents)",
            ])
        parts.append("---\n\n" + provenance[0])
        path = manual_path(locale)
        result[path] = "\n\n".join(parts) + "\n"
        result[Path(path).with_name("_Sidebar.md").as_posix()] = "\n\n".join(sidebar) + "\n"
    languages = "\n".join(
        f"- [{language.display_name}]({manual_url(language.code)})"
        for language in BUILTIN_LANGUAGES
    )
    result["Languages.md"] = "# 🌐 Languages\n\n" + languages + "\n"
    result["_Footer.md"] = guides["_Footer.md"]
    return result


def build_reference_assets() -> dict[str, str]:
    """Complete Wiki-owned data without exceeding GitHub's page renderer limit.

    Non-Markdown assets do not create more pages in the global Wiki sidebar.
    They use exactly the same diagnostic data and translations as in-app Help.
    """
    sections = {row['id']: row for row in build_error_reference_sections()}
    assets = {}
    for language in BUILTIN_LANGUAGES:
        locale = language.code
        translations = load_builtin_catalog(locale)['translations']
        translate = lambda value: str(translations.get(value, value))
        render = lambda value: _blocks(DocumentParser(_translate_html(value, locale, translations)).root, locale)
        reference = {
            'schema': 1,
            'language': locale,
            'source_build': APP_VERSION,
            'source_base_url': REPOSITORY + '/blob/main/',
            'scope': render(MESSAGE_REFERENCE_INTRO),
            'areas': {area: translate(title) for area, title in MESSAGE_AREAS.items()},
            'recovery_guidance': {key: {'title': translate(title), 'explanation': translate(text)} for key, (title, text) in RECOVERY_GUIDANCE.items()},
            'codes': [{**row, 'explanation': translate(CODE_GUIDANCE[row['code']]) if row['code'] in CODE_GUIDANCE else render(ERROR_REFERENCE_GROUPS[row['group']][1])} for row in ERROR_REFERENCE],
            'messages': MESSAGE_REFERENCE,
            'dynamic_sources': DYNAMIC_REFERENCE,
            'external_errors': render(EXTERNAL_ERROR_GUIDE),
        }
        assets[f'reference/{locale}/index.json'] = json.dumps(reference, ensure_ascii=False, indent=2) + '\n'
        for area, title in MESSAGE_AREAS.items():
            body = render(sections['error_messages_' + area]['html'])
            assets[f'reference/{locale}/{area}.txt'] = translate(title) + '\n\n' + body + f'\n\nCDMW {APP_VERSION}\n'
        recovery_body = render(''.join(f'<h4>{html.escape(title)}</h4><p>{html.escape(text)}</p>'
                                       for title, text in RECOVERY_GUIDANCE.values()))
        assets[f'reference/{locale}/recovery.txt'] = (translate(WIKI_REFERENCE_FILES['recovery']) + '\n\n'
                                                      + recovery_body + f'\n\nCDMW {APP_VERSION}\n')
        # Every code of a group with its explanation, messages and source files, as Help has
        # them; the manual page links here instead of carrying them (`_compact_code_library`).
        for group, (title, _guide) in ERROR_REFERENCE_GROUPS.items():
            body = render(build_error_group_html(group))
            assets[f'reference/{locale}/codes-{group}.txt'] = translate(title) + '\n\n' + body + f'\n\nCDMW {APP_VERSION}\n'
    return assets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Explicit local Wiki checkout or draft folder.")
    parser.add_argument("--check", action="store_true", help="Check existing pages without writing them.")
    parser.add_argument("--source-wiki", type=Path, help="Preserve guides from an existing pre-manual Wiki checkout instead of regenerating prose.")
    parser.add_argument("--replace-legacy", action="store_true", help="Remove only obsolete generated guide files after writing the manuals.")
    args = parser.parse_args()
    # Reports name native manuals such as ja/日本語.md; a cp1252 console or pipe
    # cannot encode them and would abort the check instead of listing them.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    legacy_names = {
        page_slug(page, language.code) + ".md"
        for page in PAGE_TOPICS for language in BUILTIN_LANGUAGES
    } | {"Languages.md", "_Sidebar.md", "_Footer.md"}
    guides = None if args.source_wiki is None else {
        name: (args.source_wiki / name).read_text(encoding="utf-8") for name in legacy_names
    }
    manuals = build_manuals(guides)
    sizes = manual_sizes(manuals)
    largest = max(sizes, key=sizes.get)
    over = sorted(code for code, size in sizes.items() if size > WIKI_PAGE_LIMIT)
    if over:
        print("GitHub would cut these manuals short; shorten their Help text first: "
              + ", ".join(f"{code} {sizes[code]:,} bytes" for code in over)
              + f" (limit {WIKI_PAGE_LIMIT:,}).")
        return 1
    print(f"Largest manual: {largest} {sizes[largest]:,} bytes, "
          f"{WIKI_PAGE_BUDGET - sizes[largest]:,} below the {WIKI_PAGE_BUDGET:,}-byte budget.")
    pages = {**manuals, **build_reference_assets()}
    output = args.output.resolve()
    old_paths = legacy_names | {manual_slug(language.code) + ".md" for language in BUILTIN_LANGUAGES}
    obsolete = sorted(name for name in old_paths - pages.keys() if (output / name).is_file())
    if args.check:
        stale = [name for name, body in pages.items() if not (output / name).is_file() or (output / name).read_text(encoding="utf-8") != body]
        if stale or obsolete:
            if stale:
                print("Stale Wiki pages: " + ", ".join(stale))
            if obsolete:
                print("Obsolete Wiki guide files: " + ", ".join(obsolete))
            return 1
    else:
        if obsolete and not args.replace_legacy:
            print("Legacy guide files remain; use --replace-legacy to consolidate this checkout.")
            return 1
        output.mkdir(parents=True, exist_ok=True)
        for name, body in pages.items():
            path = output / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8", newline="\n")
        for name in obsolete:
            (output / name).unlink()
    print(f"{'Checked' if args.check else 'Exported'} {len(pages)} Wiki files across {len(BUILTIN_LANGUAGES)} locales. No publication performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
