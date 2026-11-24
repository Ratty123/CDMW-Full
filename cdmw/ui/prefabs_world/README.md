# Prefabs & World (experimental)

Lazy Authoring tab (`prefabs_world`) for world-level prefab authoring. It has one page
today, **Atmosphere & Weather**, which edits the game's environment presets (weather, sky,
fog, ocean, post-processing and global lights) as small declarative changes and writes them
as one DMM loose mod. Plan: `docs/plans/active/atmosphere-weather-ocean-studio.md` (local).

Opening the tab reads only the presets named below. It never scans the game's 52,000
prefabs and starts no 3D rig or action chart work.

## Ownership

| Concern | Owner |
|---|---|
| The fixed asset set, the five sections, value grouping, Start from... presets | `cdmw/domain/atmosphere/catalog.py` |
| Approximate tone-curve and grading maths | `cdmw/domain/atmosphere/tone_curves.py` |
| Read and edit values stored in an environment `.prefab`, in place | `cdmw/core/environment_prefab.py` |
| Add or remove a member (presence mask, `_check__` companion, pointer relocation) | `cdmw/core/prefab_presence_edit.py` |
| `Color` and other inline value kinds | `cdmw/domain/archives/prefab_values.py` |
| Resource path edits, pointer and pointee-length relocation | `cdmw/core/prefab_binary_edit.py` |
| Round-trip edits of `default.xml` and `lightpreset.xml` | `cdmw/core/reflect_xml_edit.py` |
| Recipes, drafts, Diff, Batch Apply, mod build, export, reopen | `cdmw/services/atmosphere_service.py` |
| `atmosphere.*` MCP tools | `cdmw/mcp/atmosphere_tools.py` |
| Browse Archives jump and command palette entry | `cdmw/ui/archive_browser/atmosphere_actions.py` |
| Page and 2D preview | `cdmw/ui/prefabs_world/atmosphere_page.py`, `tone_preview.py` |
| Tab shell | `cdmw/ui/prefabs_world/workspace.py` |

## What it edits

- **32 environment `.prefab` presets** (installed game, read-only census 2026-11-24): five
  under `object/bin__/prefab/preset/`, 26 under `object/bin__/preset/weatherpostprocess/`
  and `ocean_tornado.prefab`, which only the DLC ships. 19 hold a `WeatherComponent` (with
  `WeatherConstant`, `AtmosphereConstant` and `SeaConstant`) and 30 a
  `ScenePostProcessingComponent`. The design note counted 31; its own list adds up to 32.
- **Two global XML presets:** `miscellaneous/postprocess/default.xml` and
  `miscellaneous/lightpreset.xml`.
- **Linked sky and climate textures,** shown as a strip: Edit in Texture Editor, Swap Path,
  Reset Path and Show in Browse Archives.
- The 12 weather particle `.pae` files are only quick-jump links; there is no second
  effect editor. `renderpass/renderpasspostprocess.xml` is a render-pass graph, not a
  preset, and stays out.

The page groups the values into five sections: Weather & Precipitation; Sky, Sun, Moon &
Fog; Ocean & Underwater; Post-Processing, Tonemapping & Grading; Global Lights. Beside
them are the preview, Compare (two presets side by side), Batch Apply (one value across the
checked presets, with a one-click "Zero Film Grain, Chromatic Aberration & Vignette") and
the Textures strip. Recipes (JSON), a local draft with Recover, Open Mod and Start from...
starter presets sit in the header.

## Contracts

- **Read-only game.** Archives are only read. The export is a new DMM loose mod (optionally
  sent to DMM, with a ZIP copy); a folder CDMW did not write is never replaced. The mod's
  `manifest.json` carries the edits under `atmosphere_edits`, so Open Mod reopens them.
- **Fail-closed writes.** A preset is edited only when its walk completes and its layout is
  determined (`walk_is_determined`) and it was read by the group-list rules. Anything else
  is refused with the reason. Unmodelled bytes are preserved. Every edit is read back by key
  from the written bytes before it is accepted.
- **Presence.** A pointee stores only the members its presence mask selects; an omitted
  member is *Inherited / not set in this preset*. Override adds the member and Inherited
  removes it, for fixed-width inline members of `WeatherConstant`, `AtmosphereConstant`,
  `SeaConstant` and `ScenePostProcessing` (`bool`, `int`, `float`, `float2/3/4`). Pointers,
  strings, collections and a `Color` member no shipped preset stores are refused. The
  result is decoded again and every other value must be unchanged.
- **`Color` byte order.** Binary `.prefab` colours are 4-byte **BGRA**; XML presets
  (`ReflectObjectXMLData`) write **`#RRGGBBAA`**. The conversion is centralised in
  `prefab_values.py` and `reflect_xml_edit.py`. Evidence: the postprocess presets'
  `_berserkColor` and `_borderColor` bytes against `default.xml`'s `_borderColor` and
  `_enemyMaskColor`.
- **`_check__<member>` companions** are reported as a state of their value, never as fields.
  Every one serialised in the 32 presets stores `00` (761 check-only, 69 with a value, 92
  values without one). The values that carry a check are generic defaults that
  `weather.prefab` also holds; the values a preset is evidently for carry none. So a stored
  `00` most likely switches its value off. **That is corpus-inferred and unproven in game.**
  Override writes the value-only shape (92 shipped values have it) and never writes `01`.
- **Presence oracle.** The oracle does not trust the writer: for every shipped preset it
  removes each value the file ships, adds it back and requires the original bytes (and the
  reverse for an inherited one), with PAMT/PAZ fingerprints unchanged
  (`tests/test_prefab_presence_edit.py`, `real_game`). The run recorded for this release
  counted 9,306 byte-exact operations over the 32 presets; the test itself asserts only
  that there are more than 3,000.
- **No replacement `.dds` export in v1.** A linked texture can be swapped to another
  archive path or opened in the Texture Editor, but the studio refuses to export a
  replacement `.dds` file itself. A DDS shipped to DMM needs its stored mip sizes and archive
  flags normalised, as the hair exporter does, and that route is not built. Recipes leave
  local texture files out. Edit the texture in the Texture Editor and ship it from there.
- **MCP.** `atmosphere.presets`, `.preset`, `.diff`, `.check`, `.mod` and `.workspace` read;
  `atmosphere.workspace_edit` asks as an edit; `atmosphere.export` and `atmosphere.batch`
  are output tools limited to the folder named.

## Evidence limits

Byte-exact round trips, the presence oracle, synthetic fixtures and headless Qt tests are
file-format and source evidence. The **2D preview** applies the ACES, GT or Hable tone
curve and the grading maths to a gradient ramp or a screenshot you load, and is badged
approximate. It does not model volumetric sky, clouds, fog or ocean waves, and it proves
nothing about how the running game blends a preset. Nothing here has been tested in game;
every export is labelled experimental until a controlled live check says otherwise.

## Tests

- `tests/test_environment_prefab.py`: reading and editing the 32 presets, `Color`, refusals.
- `tests/test_prefab_presence_edit.py`: add/remove, relocation, the oracle (`real_game`).
- `tests/test_reflect_xml_edit.py`: the two XML presets.
- `tests/test_atmosphere_tone_curves.py`: the preview maths.
- `tests/test_atmosphere_service.py`: recipes, drafts, Diff, Batch Apply, export and reopen.
- `tests/test_atmosphere_page.py`: headless page, lazy tab, controls, Textures strip.
- `tests/test_mcp_atmosphere_tools.py`: the `atmosphere.*` tools through the real tool table.
