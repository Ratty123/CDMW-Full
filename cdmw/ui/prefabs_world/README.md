# Prefabs & World (experimental)

Lazy Authoring tab (`prefabs_world`) for world-level prefab authoring. Its pages are
**Atmosphere & Weather**, which edits the game's environment presets (weather, sky, fog,
ocean, post-processing and global lights) as small declarative changes and writes them as
one DMM loose mod; **Ship Parts**, which edits the DLC's 102 ship parts as a `ship_recipe`
(see below); and **Prefabs** (hosted from Speed & Prefabs). Plans:
`docs/plans/active/atmosphere-weather-ocean-studio.md`, `docs/plans/active/dlc-ship-parts.md` (local).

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
| Ship Parts page (presentation only) | `cdmw/ui/prefabs_world/ship_parts_page.py` |
| Ship Parts reads, 3D view source, export, reopen, Clone handoff | `cdmw/ui/archive_browser/ship_parts_actions.py` |
| Ship part edits widget, shared with New ship part | `cdmw/ui/new_item/ship_part_editor.py` |
| Ship catalogue, `ship_recipe` planning, DMM export, drafts | `cdmw/services/ship_parts_service.py` |
| ItemInfo -> GimmickInfo -> prefab tree resolver | `cdmw/core/ship_gimmick_graph.py` |
| Lossless `.pami` / `.pac_xml` edits | `cdmw/core/pami_material.py` |
| Slots, hulls, recipe, merge, allocation, cross-hull rules, table layer | `cdmw/domain/ship_parts/` |
| `ship.*` MCP tools | `cdmw/mcp/ship_tools.py` |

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

## Ship Parts

- **Census** (installed game 1.0.0.3732, 2026-11-25, read-only): 102 ship equipment rows, all
  only in `iteminfo.dlc_01`, in seven slots (63 sails); 172 gimmicks, only in
  `gimmickinfo.dlc_01`; 258 prefab files, every one decoding to the end; 21 `.pac` sails or
  cloth decorations and 150 `.pami`. 39 parts name 63 textures the archives lack.
- **Graph.** `_gimmickInfo`, `_dockingChildData` (sails, socket `B_GMK_05`) and
  `_changeCharacterDockingChildDataList` (one record per socket) name the family; each
  `_prefabPath` is `object/bin__/...`. Child prefabs are types named by their path, placed
  by `_worldTransform` (scale, quaternion xyzw, translation). Hulls are only the worn entry's
  selectors; docking records name sockets, never hulls (`_charcaterKey` is 0 everywhere).
- **Layer.** Overrides edit the DLC rows in place; clones append new ItemInfo and
  GimmickInfo rows to the DLC layer (`domain/ship_parts/delivery.py`), because DMM 5.2.2
  mounts a mod's copy of a DLC table. Shop lines are V3 `array_append` operations naming the
  DLC shop, written to `<mod> - ship shops.json`.
- **Clones** own a key per bound gimmick, their root prefabs (any-length path), and only the
  files an edit touches: an edited `.pami`, an edited `.pac_xml` with its `.pac` and both
  physics `.hkx`, a replaced mesh. A child prefab is owned (same-length name, type-table
  rename) only when something under it is.
- **Refusals.** A stat or material value a part does not ship, a cross-hull unlock without a
  shipped donor for `(slot, hull)`, a single-socket part whose donor docks elsewhere, a
  replacement sail whose vertex counts differ from the shipped cloth's, a changed mesh file,
  and any `.cdmw` package.
- **Not done.** Blueprints (`Recipe_item_*ship*` items reach their part through ItemUseInfo,
  not decoded for ships), hull-wide `VehicleInfo` / `ShipStationData` (Game Tables), Live Link,
  and housing `.pcg` (`housing_recipe` stays planned).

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
- `tests/test_ship_parts_domain.py`, `test_pami_material.py`, `test_ship_gimmick_graph.py`,
  `test_ship_parts_service.py`: the ship rules, codec, graph, planning, export and drafts.
- `tests/test_ship_parts_page.py`: the headless page, drafts, handoffs and the lazy page.
- `tests/test_ship_parts_projects.py`: `ship_recipe` builds, conflicts and Patch Health.
- `tests/test_mcp_ship_tools.py`: the `ship.*` tools.
- `tests/test_ship_parts_corpus.py` (`real_game`): all 102 installed parts, read-only.
