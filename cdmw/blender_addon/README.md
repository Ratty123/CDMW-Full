# CDMW Bridge (Blender add-on)

The Blender side of CDMW's Blender Bridge (v3.1.2 — Crimson Desert Blender Studio).
Blender loads it as an extension (`cdmw_blender_bridge/blender_manifest.toml`: id
`cdmw_blender_bridge`, name "CDMW Bridge", minimum Blender 4.5.0). CDMW's service is
`cdmw/services/blender_bridge/`; its README holds the link contract.

When CDMW is open, the add-on auto-connects to its always-on Hub; when CDMW is closed
and `auto_start_engine` is enabled in Add-on Preferences, it starts `cdmw --bridge-daemon`
silently in the background (or use Settings popover / **Launch CDMW**). Use the `CDMW`
3D Viewport sidebar (**Import**, **Rig & Weights**, **Export & Mod** drawers plus
Preferences/Settings popover) or `File -> Import` (`Crimson Desert Game Archives...` /
`Crimson Desert Local File...`) and `File -> Export` (`Crimson Desert DMM Mod...` /
`Crimson Desert Game File...`) to browse categories (`All`, `Outfits`, `Weapons`,
`Hair`, `Characters`, `Animations`, `Props`, `NPCs`), inspect live CDMW-rendered previews, hide `_lod` clutter, bookmark
Favorites/Recents, check multiple assets across searches/categories for sequential **Batch Import**, import `.pac`/`.pam`/`.pamlod`/`.paa`/`.cdmw` files with selective toggles (`Textures`, `Skeleton & Weights`, `Test Poses`, `Rig Display` defaulting to `Stick`, `Material Preview`), auto-bind/transfer/limit/mirror
weights (`rig_tools.py`), kitbash parts across pulls with preserved `cdmw_game_material` provenance and automatic Replacement switching, and build DMM mods (with unambiguous 1:1 `.pac_xml` shader transplanting) or game files directly via CDMW's exporter, or finish in Mesh Editor via **Edit in CDMW**.

## Texture resolution

In **CDMW > Import**, enable **Textures**. **Texture limit** follows the saved
CDMW mesh export setting, or choose 512, 1K, 2K, 4K or 8K for imports from
Blender. A lower cap reduces the images in the GLB before Blender loads it.

In Object Mode select the meshes and choose **Resize Selected Textures...**.
The add-on uses packed working copies for local Image Texture nodes and keeps
unselected meshes on their own maps. Choose **Original size** to restore the
images Blender received. If the import was capped at 1K, restoring reaches 1K.
Import again with a higher limit for more detail. Edited images, linked library
images and unsupported sources such as movies and tiled images are skipped.

Changing the working size alone sends no paint back to CDMW. Painting a
reduced copy limits the detail of that edit. Restore before painting when
you want all the imported detail.

## Queued imports and returns

**Send Target** follows the selected asset when other links close. If that
asset closes, choose another target. File menu export uses the selected
linked object and keeps that link for the duration of the dialog. **Check**
in **Export & Mod** reports problems for the intended asset and package.
Vertex selection requires unique part identities and original vertex IDs.

After changing an archive search, wait for the new results before importing.
The selection follows the archive path across sorting and refreshes.

Archive pulls, local imports and Starter Rig requests share one queue. Each group
keeps the rig selected when it was queued. Cancelling leaves the current import
running. A missing rig or a failed package is reported against the affected item.

The add-on records the submitted pieces and modified texture hashes when you
send. You can keep editing during Review. Later edits and paint omitted from
the send remain pending when CDMW accepts that return.

Enable **Include modified textures** for paint and linked metallic or roughness
changes. With the standard glTF Separate Color and optional Multiply nodes,
the add-on accounts for the retained source factors when baking a change into
the returned map. It warns when a change would clip, uses an unsupported graph
or requires recovering a value from a zero source factor. Procedural materials
and separate metallic and roughness images need a compatible packed image.
CDMW converts the supported game layouts and includes those maps in the same
Undo step as the mesh.

## Layout

```
cdmw_blender_bridge/
  __init__.py             register / unregister (bpy imported lazily, ADDON_VERSION)
  blender_manifest.toml   extension manifest (version 3.1.2)
  tested_versions.json    Blender versions with a passing proof on disk
  launch.py               entry point CDMW passes to Blender (--python, reveals N-panel)
  ui.py                   Preferences, 1-line header + 3 drawers, File Import/Export menus
  session.py              linked session, daemon auto-start, bookmarks, auto-export context
  blender_io.py           glTF import/export with pinned options; tags; rig attach; Stick rig default
  previews.py             live textured preview cache (`bpy.utils.previews`) from CDMW
  rig_tools.py            Auto-Bind, Transfer Weights, Clean & Limit (6/4), Mirror L/R
  autofix.py              undoable Auto-Fixers
  poses.py                Test Pose preview; Send/Export always restores Rest
  textures.py             role PNG send and in-place texture update
  i18n.py                 tr(): interface strings
  strings/<catalog>.json  translated interface strings, one file per catalog
  core/                   pure Python 3.11, no bpy and no cdmw; CDMW imports it too
    protocol.py mailbox.py registry.py checks.py features.py glb_verify.py textures.py
```

Rules: `core/` never imports `bpy` or `cdmw`; the rest of the add-on never imports
`cdmw` (a test parses the whole add-on as Python 3.11). Every geometry-changing
operator is registered with `UNDO`. Nothing here saves Blender preferences.

## Testing against Blender

Only versions listed in `tested_versions.json` are "tested"; any other version
shows an "untested version" note and must pass the feature check on its glTF
options. Run `scripts/test_blender_bridge.ps1 -Blender <blender.exe> [-WithWindow]`
to prove a version. Today: 5.1.1.

## Interface text and translation catalogs

All translatable interface text goes through `i18n.tr(text, **values)`, which looks
the English source up in `strings/<catalog>.json` and falls back to the source.
Placeholders such as `{count}` are kept exactly; a translation must keep every
placeholder name.

Catalogs use the CDMW app's names (`cdmw/resources/localization/`):
`de`, `es-419`, `es-ES`, `fr`, `it`, `ja`, `ko`, `pl`, `pt-BR`, `tr`, `zh-Hans`, `zh-Hant`. English needs no
file. Blender's own list has one Spanish (`es`), which loads `es-ES`; `es-419` loads when the effective
locale of an Automatic language names a Latin American region (for example `es_MX`).

Blender's language preference maps to a catalog by an explicit table, not by the
part before `_`:

| Blender `view.language` | Catalog |
|---|---|
| `de_DE` | `de` |
| `es` (Blender has no regional Spanish) | `es-ES` |
| `fr_FR`, `it_IT`, `ja_JP`, `ko_KR`, `pl_PL`, `tr_TR` | `fr`, `it`, `ja`, `ko`, `pl`, `tr` |
| `pt_BR`, `pt_PT` | `pt-BR` |
| `zh_HANS`, `zh_HANT` | `zh-Hans`, `zh-Hant` |
| `DEFAULT` (Automatic) | the effective locale from `bpy.app.translations.locale`, then the table above |
| anything else, or the Interface translation switch off | English |

`i18n.catalog_for` implements this table and `tests/test_blender_bridge_i18n.py` checks it and every
catalog (all source strings, placeholders, no English fallback) without Blender. The mapping has not
been tried in a running Blender, and `bpy.app.translations.locale` for Automatic is unconfirmed.

All panel strings wrapped in `tr()`, mode labels, category labels, `Auto (selection)`, `core/checks.py` friendly explanations (`FRIENDLY_EXPLANATIONS`), and `rig_tools.py` user-facing error messages are translated across all 12 non-English catalogs (`tests/test_blender_bridge_i18n.py`). Raw internal diagnostic fallback strings and internal enum keys remain English.

`strings/` is copied with the rest of the add-on by `launcher.stage_addon` and
included by `blender extension build` (the manifest excludes only `__pycache__/`,
`*.pyc` and dotfiles). Frozen CDMW builds need a data entry in the PyInstaller spec
for the whole add-on folder; confirm it before shipping catalogs.
