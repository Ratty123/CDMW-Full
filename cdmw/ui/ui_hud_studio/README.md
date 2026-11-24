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
| `.uibinary` layout codec (fail-closed) | `cdmw/core/uibinary_codec.py` |
| Layout edits (classes, attributes, id, text) | `cdmw/domain/ui_hud/layout_edits.py`, `cdmw/services/ui_hud_layout.py` |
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
- **Layouts.** `cdmw.core.uibinary_codec` decodes all 356 shipped `ui/bin__/*.uibinary` files
  and re-encodes each byte for byte from one grammar definition that both reads and writes.
  It refuses truncation, trailing bytes, unknown node/action/literal/token/override values,
  counts past the end of the file, invalid UTF-8 and nesting past 200 levels. Override
  records come in two dialects (an extra byte in 342 files, none in 14 template `_game`
  files); nothing in a file says which, so the decoder records the one that parsed.
- **Layout edits** change only an element's sorted class list, a plain attribute, its id
  or a plain text entry (`LayoutEdit`, stored under `dom` in the recipe). `$...$`
  expressions, events, actions, LocalString keys and override records (kind 9) are
  refused. Each edit keeps the shipped element's anchor; if a patch moves elements the
  export refuses it instead of editing the wrong one. `patch_layout` requires the shipped
  file to re-encode identically and every edit to read back from the written file.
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
font or cursor, or an edited layout, or how it renders them. Each layout ships as a
`_game` and a `_component_game` copy, and templates are copied into the layouts that use
them; which copy the game loads is unknown, so a layout edit may have no effect in game. Every edit is labelled
experimental and untested in game until a controlled live check says otherwise.

## Tests

- `tests/test_ui_hud_css.py`: parser, patcher, diff and merge on hand-written PA-CSS.
- `tests/test_ui_hud_services.py`: tweaks, presets, recipes, export/reopen/rebase,
  drafts, fonts, cursors, atlases, DMM merger.
- `tests/test_ui_hud_layouts.py`: layout codec round trips, refusals (every truncation,
  unknown values, bad flags and counts, depth), layout edits, conflicts and export.
- `tests/test_ui_hud_studio_widget.py`: headless tab, lazy registration, worker
  stale/cancel behaviour, the Layouts page.
- `tests/test_ui_hud_real_game.py` (`-m real_game`): every shipped stylesheet, layout,
  atlas, font and cursor, read-only.
