# Audio & Voiceover (experimental)

Lazy tab (`audio_studio`) that puts readable names on the game's Wwise audio and
turns the existing bank and media editing into one workspace. It reads the archives, lets you
audition sounds, and writes changes as DMM loose mods through Browse Archives' existing
loose-mod export. Archived plan: `docs/archive/2026-12-04/plans/active/audio-voiceover-soundscape-studio.md` (local).

## Ownership

| Concern | Owner |
|---|---|
| `.pasound` v3 decoder, name index (Wwise ShortID and Pearl Abyss key) | `cdmw/core/archive_wwise_pasound.py` |
| HIRC objects and the Event > Action > Container > Sound > Media trees | `cdmw/core/archive_wwise_hirc.py`, `cdmw/domain/audio/hirc_tree.py` |
| Bank edit plans, media replacement, prefetch recutting | `cdmw/core/archive_wwise_bank_plan.py`, `archive_wwise_bank_edit.py`, `archive_wwise_bank_variations.py` |
| `init.bnk` bus rows and the plan a mixer change becomes | `cdmw/domain/audio/bus_mixer.py` |
| Voice-line paths and `<speaker>_<string key>` subtitle matching, script sheets | `cdmw/domain/audio/voiceover_matching.py` |
| Replacement routes (`wem_as_is`, `pcm`, `wwise_vorbis`), guardrails | `cdmw/domain/audio/audio_batch_plan.py` |
| Declarative `audio_edit` project component | `cdmw/domain/audio/audio_edit.py`, `cdmw/services/audio_edit_service.py` |
| Banks, mixer, audition and sound configs (read only) | `cdmw/services/audio_studio_service.py` |
| Voice catalog, WAV + script export, replacements, WwiseConsole | `cdmw/services/voiceover_service.py` |
| `audio.*` MCP tools (read only) | `cdmw/mcp/sound_tools.py` |
| Browse Archives jump, loose-mod hand-off | `cdmw/ui/archive_browser/audio_studio_actions.py` |
| Pages and shell | `cdmw/ui/audio_studio/*_page.py`, `audition.py`, `workspace.py` |

## Pages

The tool opens on Voice Lines. Sound Banks and Sound Configs show after **Advanced**.

- **Voice Lines:** every voice line by speaker, language and base game or DLC, with its
  subtitle first. The first language is DMM's, else CDMW's own, else English. **Replace...**
  on each line, Play, Edit Subtitle (in Edit Translations), Save as WAV with Script. The
  list shows the first 2,000 matches.
- **Sounds** (`sounds_page.py`): every named Wwise event whose bank the archives hold, with
  its versions (media) to play and replace. A version stored only inside a bank is a target
  named `<bank path>#<media id>`; one with a loose `.wem` uses that path.
- **Volume** (`mixer_page.py`): the runtime buses of the init bank. **Volume** is a bus's own
  gain (`BusVolume`); **Own sounds only** is `Volume`, for sounds routed straight to it.
- **Sound Banks** (`hirc_page.py`): pick a bank by name and browse Event > Action >
  Container > Sound > Media.
- **Sound Configs:** read-only viewer for `sound/soundconfig.xml` and
  `sound/charactersoundconfig.xml`.

Under the tabs, `ReplacementTray` (`replacements.py`) holds everything that waits: the
replacements (list, folder matching, normalization, WwiseConsole) and the count of volume
changes. **Export Mod...** checks the list first and writes both as one DMM loose mod;
**Add to Active Project** adds both as one component (not a sound stored only in a bank).

## Contracts

- **Read-only archives.** Nothing here writes a game archive. Every write is a DMM loose mod.
  No config of DMM is changed; DMM's selected language is shown only as a hint.
- **`.pasound` v3** (16 of 16 shipped files, to the last byte). A `u16` version then tagged
  records: audio devices, switch and state groups, events, banks, game parameters,
  triggers and auxiliary buses. Each named record carries two keys of its lower-cased name:
  the Pearl Abyss key `hashlittle(name, 0xC5EDE)` and the Wwise ShortID (FNV-1 32). The decoder
  recomputes both for every record and refuses a mismatch, then re-encodes every file byte for
  byte. Every one of the 3,452 `.bnk` files and all 8,797 HIRC events in them resolve to a
  name (2026-11-24). The radius pair, the event flags and lists and two switch-group fields are
  stored as they are and not interpreted. **There is no `.pasound` writer**: nothing in the game
  reads a modded name from it.
- **Named voice lines** are `sound/windows/<language>/<speaker>_<string key>.wem`. The key is a
  record of `aidialog`, `questdialog` or `sequencer` (and their `.dlc_01` tables) under
  `gamedata/stringtable/binary__/<lang>/`; the speaker is everything before the longest
  suffix that is a key. On the 2026-11-24 corpus this matches 72,601 of the 74,966 English
  named lines; the rest name keys none of those tables holds. Numeric media
  (`media/<language>/<id>.wem`) are bank-referenced and have a language but no speaker.
- **Replacement routes.** A `.wem` you supply is used as it is after a codec check. Bank
  media become 16-bit PCM shaped like the original and the banks that play them are switched
  to PCM. A named voice line is decoded by the game as Wwise Vorbis, so anything but a `.wem`
  needs your own `WwiseConsole.exe` (opt-in, detected or set under Replacements > Options); without it the
  item is refused and never written another way. CDMW bundles no Wwise encoder.
- **Project component.** `audio_edit` records bank plans and media replacements with the
  SHA-256 of what they were made from, with project-relative paths only (a drive, a leading
  `/`, `\` or `..` is refused). Builds apply every enabled component to one copy of each file
  and block on disagreement; a rebase re-validates each plan against the patched bank.
- **MCP.** `audio.names`, `audio.events`, `audio.banks`, `audio.buses`, `audio.voice_lines`
  and `audio.state` read and change nothing.

## Evidence limits

`.pasound` decoding, HIRC and bank round trips, `vgmstream` decodes and headless Qt tests
prove file and codec behaviour offline. They do not prove in-game routing, loudness or
playback, or that WwiseConsole Vorbis streams play. The earlier in-game checks (2026-11-02,
game 1.0.0.3479) covered bank volume edits and the init bank's bus gain only. Every audio mod
the studio writes is labelled experimental and untested in game.

## Tests

- `tests/test_archive_wwise_pasound.py`: decoder, hash checks, refusals, corpus round trips.
- `tests/test_audio_studio_domain.py`, `tests/test_audio_voiceover.py`: bus rows, tree
  building, matching, routes and guardrails.
- `tests/test_audio_studio_workspace.py`, `tests/test_audio_studio_voiceover_ui.py`: headless
  pages, lanes, stale results and cancellation.
- `tests/test_audio_edit_component.py`: the `audio_edit` component, build, conflicts, rebase.
- `tests/test_mcp_audio_tools.py`: the `audio.*` tools through the real tool table.
