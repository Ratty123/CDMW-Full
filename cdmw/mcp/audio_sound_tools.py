"""One sound's versions, and replacing voice lines and sounds, as typed tools (experimental).

``audio.sound_versions`` reads what Audio & Voiceover's Sounds tab shows for a chosen
sound: every version its Wwise event can play, each with the target to replace it by.
``audio.replace`` takes targets with replacement files and writes them as one DMM loose
mod under ``folder``, with the checks and the writer Export Mod uses. The list that waits
in Audio & Voiceover is not read or changed. The game archives are never changed.
"""

from __future__ import annotations

from pathlib import Path

from cdmw.mcp import mod_ready_prompt
from cdmw.mcp.errors import (
    CANCELLED,
    INVALID_ARGUMENTS,
    NOT_FOUND,
    REFUSED,
    UNAVAILABLE,
    ToolError,
)
from cdmw.mcp.names import OUTPUT, READ
from cdmw.mcp.rail_actions import PATH, TEXT, output, page, tool, ui, window
from cdmw.mcp.tools import ON_WORKER

EXPERIMENTAL = "Experimental: replaced sounds have to be checked in game. "
_MAX_REPLACEMENTS = 500


def _sound_versions(call):
    from cdmw.core.archive_wwise_pasound import wwise_short_id
    from cdmw.domain.audio.audio_batch_plan import bank_sound_target
    from cdmw.domain.audio.hirc_tree import versions_of
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.mcp.sound_tools import _archives, _bank_paths, _names, _root
    from cdmw.services.audio_studio_service import (
        AudioStudioError,
        audition_request_for_media,
        load_bank_view,
        lookup_from_browser_mapping,
    )

    args = call.arguments
    root, asked = _root(args), str(args["sound"]).strip()
    mapping, _entries, names_lookup = _archives(call)
    names = _names(call, names_lookup)
    short_id = int(asked) if asked.isdigit() else wwise_short_id(asked)
    paths = _bank_paths(names, mapping)
    found = None
    for item_root in ([root] if root else names.roots):
        event = names.event(short_id, root=item_root)
        bank = names.event_bank(short_id, root=item_root) if event is not None else None
        path = paths.get((item_root, bank.short_id), "") if bank is not None else ""
        if path:
            found = item_root, event, path
            break
    if found is None:
        raise ToolError(NOT_FOUND, f"No sound {asked} with a bank in the archives; audio_events lists them.")
    item_root, event, path = found
    lookup = lookup_from_browser_mapping(mapping)
    try:
        view = load_bank_view(lookup, path, names, stop_event=call.cancel_event)
        rows = []
        for media in versions_of(view.tree, short_id):
            request = audition_request_for_media(path, media, view.embedded_media, lookup)
            rows.append({"target": request.wem_path or bank_sound_target(path, media.source_id),
                         "media": media.source_id, "codec": media.codec, "only_in_bank": not request.wem_path})
    except RunCancelled:
        raise ToolError(CANCELLED, "Reading the sound was cancelled.") from None
    except AudioStudioError as error:
        raise ToolError(UNAVAILABLE, str(error)) from None
    notes = [] if rows else ["Its bank holds no audio for it; another bank plays it."]
    return {"name": event.name, "id": short_id, "root": item_root, "bank": path, "versions": rows, "notes": notes}


def _pairs(call) -> list[tuple[str, str]]:
    pairs: dict[str, str] = {}
    for item in call.arguments["replacements"]:
        target = str(item["target"]).replace("\\", "/").strip("/").casefold()
        source = Path(str(item["source"]))
        if not source.is_file():
            raise ToolError(NOT_FOUND, f"There is no audio file {source}.")
        if target in pairs:
            raise ToolError(INVALID_ARGUMENTS, f"{target} is given twice.")
        pairs[target] = str(source)
    if not pairs:
        raise ToolError(INVALID_ARGUMENTS, "Give at least one replacement.")
    return list(pairs.items())


def _replace(call):
    from cdmw.domain.audio.audio_batch_plan import plan_batch, split_bank_sound
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.mcp.sound_tools import AUDIO_TAB, _archives
    from cdmw.services.audio_studio_service import (
        AudioStudioError,
        lookup_from_browser_mapping,
    )
    from cdmw.services.voiceover_service import WwiseConsoleEncoder, measure_batch
    from cdmw.ui.audio_studio.replacements import batch_files

    folder, pairs = output(call, call.arguments["folder"], folder=True), _pairs(call)
    mapping, entries, _names_lookup = _archives(call)
    lookup = lookup_from_browser_mapping(mapping)

    def studio():
        workspace = page(call, AUDIO_TAB)
        return Path(workspace.cache_dir).parent / "audio_batch", workspace.replacements.wwise_console()

    work_root, console = call.context.ui_call(studio)
    try:
        measured = measure_batch(pairs, lookup, stop_event=call.cancel_event)
    except RunCancelled:
        raise ToolError(CANCELLED, "Checking the replacements was cancelled.") from None
    except (AudioStudioError, OSError, ValueError) as error:
        raise ToolError(UNAVAILABLE, str(error)) from None
    plan = plan_batch(measured, wwise_available=bool(console))
    rows = [{"target": item.target_path, "written_as": item.route, "warnings": list(item.warnings),
             "refused": item.refusal} for item in plan.items]
    if plan.refused:
        raise ToolError(REFUSED, f"Nothing was written. {plan.refused[0].refusal}", {"replacements": rows})
    encoder = WwiseConsoleEncoder(console, work_root) if console and plan.needs_wwise else None
    first = plan.items[0].target_path
    bank_sound = split_bank_sound(first)
    before = mod_ready_prompt.children(folder)

    def start():
        archive = getattr(window(call), "archive", None)
        if not callable(getattr(archive, "_write_audio_studio_files", None)):
            raise ToolError(UNAVAILABLE, "Browse Archives is unavailable.")
        archive._write_audio_studio_files(batch_files(plan, lookup, entries, work_root, encoder),
                                          label_path=bank_sound[0] if bank_sound else first)
        return {"replacements": rows}

    arguments = {**call.arguments, "folder": str(folder)}
    outcome = ui(call, start, mod_ready_prompt.answers(arguments), dialogs=mod_ready_prompt.dialogs(arguments))
    return mod_ready_prompt.wait_for_package(call, folder, before, outcome, "Replacing the sounds")


def audio_sound_tools():
    keywords = ("audio", "sound", "voice line", "replace", "audio & voiceover", "sounds")
    replacement = {"type": "object", "additionalProperties": False, "required": ["target", "source"],
                   "properties": {"target": TEXT, "source": PATH}}
    return [
        tool("audio.sound_versions", READ,
             "The versions one named sound (a Wwise event: its name or ShortID, as audio_events lists them) can play, "
             "as the Sounds tab of Audio & Voiceover shows them. Each version gives the target audio_replace takes: a "
             ".wem path, or <bank path>#<media id> for a sound stored only inside its bank.",
             "service:audio_studio_service.load_bank_view", _sound_versions,
             {"sound": {**TEXT, "minLength": 1},
              "root": {"type": "string", "enum": ["", "sound", "soundcommon"],
                       "description": "sound or soundcommon; empty for the first that names it."}},
             ("sound",), runs_on=ON_WORKER, keywords=keywords),
        tool("audio.replace", OUTPUT, EXPERIMENTAL +
             "Replace voice lines and sounds with your own files (.wav, .ogg, .mp3, .flac or .wem) and write them, "
             "with the banks that play them, as one DMM loose mod under folder, as Export Mod in Audio & Voiceover "
             "does. target is a path from audio_voice_lines or a target from audio_sound_versions. Named voice lines "
             "need a .wem, or WwiseConsole set in Audio & Voiceover. Nothing is written when one replacement is "
             "refused. The list waiting in Audio & Voiceover and the game archives are not changed.",
             "ui:audioStudioBatchWrite", _replace,
             {"replacements": {"type": "array", "items": replacement, "minItems": 1, "maxItems": _MAX_REPLACEMENTS},
              "folder": PATH, **mod_ready_prompt.SCHEMA},
             ("replacements", "folder"), output_folders=("folder",), runs_on=ON_WORKER, keywords=keywords),
    ]


__all__ = ["audio_sound_tools"]
