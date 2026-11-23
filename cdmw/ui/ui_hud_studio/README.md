# UI & HUD Studio (experimental)

Lazy Authoring tab (`ui_hud_studio`) for the game's HTML/CSS interface. It edits the
HUD as small declarative changes instead of whole-file overwrites, and exports them as
one DMM loose mod. Plan: `docs/plans/active/visual-ui-hud-studio.md` (local).

## Ownership

| Concern | Owner |
|---|---|
| Lossless PA-CSS parse, read, patch | `cdmw/domain/ui_hud/css_document.py` |
| Selector-level deltas, diff, 3-way merge | `cdmw/domain/ui_hud/css_delta.py`, `cdmw/core/ui_css_patch.py` |
| Recipes (`ui_hud_edits`), drafts | `cdmw/domain/ui_hud/recipe.py`, `cdmw/services/ui_hud_export.py` |
| Quick-Tweaks targets, presets | `cdmw/domain/ui_hud/quick_tweaks.py` |
| Sprite atlas XML, font rules | `cdmw/domain/ui_hud/atlas.py`, `fonts.py` |
| UI-only archive index | `cdmw/services/ui_hud_index.py` |
| DMM HUD Mod Merger | `cdmw/services/ui_hud_dmm_merge.py` |
| Font, cursor, atlas checks | `cdmw/services/ui_hud_resources.py` |
| Background work | `cdmw/workers/ui_hud_workers.py` |
| Pages | `cdmw/ui/ui_hud_studio/*_page.py`, shell in `workspace.py` |
| Browse Archives jump, palette command | `cdmw/ui/archive_browser/ui_hud_actions.py` |

## Contracts

- **Read-only.** The game archives and DMM's mods folder are only read. Output is a new
  mod folder (or a recipe JSON, or the local draft at
  `<workspace>/ui_hud_studio/draft.json`).
- **Lossless CSS.** `parse_css(text).text() == text` for every shipped stylesheet (178 on
  2026-11-24, each UTF-8 with a BOM and CRLF). An edit changes only the declaration it
  names; a new property goes after the rule's last declaration; a selector the file lacks
  becomes a new rule at the end. Values with `{`, `}`, `;` or comments are refused.
- **Deltas, not files.** A `CssEdit` is (game path, selector path, occurrences, property,
  value or `None` to remove). `occurrences` defaults to the last same-selector rule.
  Exports rebuild every file from the *current* game file plus the deltas.
- **Export layout.** `<mod>/<exact game path>` for each changed file, plus `manifest.json`
  (`generator: "CDMW UI & HUD Studio"`, `structure: "loose"`, the recipe under
  `ui_hud_edits` with `base` SHA-256 per game file), `modinfo.json` and `README.txt`.
  Staged in an ordinary sibling folder, read back, published with
  `atomic_publish_directory`. A folder the studio did not write is never replaced.
- **Rebase** rebuilds a reopened mod on the current files and lists files whose hash moved
  and selectors the patch removed (`created_rule`/`missing` outcomes).
- **Merger** diffs each chosen mod's stylesheets against the shipped ones; agreeing or
  disjoint edits merge, a property set two ways is a conflict that blocks the recipe until
  resolved. Other files in those mods are listed, not merged.
- **Fonts** must keep the shipped font's Unicode blocks (90% of each block with 8+
  characters); CFF fonts and collections are warned about. Cursors must parse as RIFF ACON.
- **Atlases.** 242 `ui/xml/texture/*.xml` files: 25,384 live sprites plus 1,006 commented
  out (26,390 `<Texture` tags). `GetRect="-1,-1,-1,-1"` means the whole texture. About 2.6%
  of the `ui/` DDS files they name are not shipped. DDS files are never bulk-decoded; one
  atlas is extracted to the workspace only when the user opens it in the Texture Editor.

## Evidence limits

Corpus round-trips, synthetic merges and headless Qt tests are source and file-format
evidence only. Nothing here proves that the game loads a loose stylesheet, a replaced
font or cursor, or an edited layout, or how it renders them. Every edit is labelled
experimental and untested in game until a controlled live check says otherwise.

## Tests

- `tests/test_ui_hud_css.py`: parser, patcher, diff and merge on hand-written PA-CSS.
- `tests/test_ui_hud_services.py`: tweaks, presets, recipes, export/reopen/rebase,
  drafts, fonts, cursors, atlases, DMM merger.
- `tests/test_ui_hud_studio_widget.py`: headless tab, lazy registration, worker
  stale/cancel behaviour.
- `tests/test_ui_hud_real_game.py` (`-m real_game`): every shipped stylesheet, atlas,
  font and cursor, read-only.
