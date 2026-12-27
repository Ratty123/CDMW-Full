# CDMW Bridge (Blender add-on)

The Blender side of CDMW's Blender Bridge (version 3.4.0). Blender loads it as an
extension (`cdmw_blender_bridge/blender_manifest.toml`: id `cdmw_blender_bridge`, name
"CDMW Bridge", minimum Blender 4.5.0). CDMW's service is
`cdmw/services/blender_bridge/`; its README holds the link contract.

When CDMW is open, the add-on connects to its Hub by itself. When it is closed and
**Start CDMW in the background when it is closed** is on in the add-on's preferences,
the add-on starts `cdmw --bridge-daemon` without a window.

## The panel

The **CDMW** tab in the 3D Viewport sidebar, from top to bottom:

- The connection, with the settings behind the gear (rig display, texture limit,
  preferences). Errors, import progress and results show right below it, with
  **Try Again** and **Copy Details** for an import that failed.
- **Add from Game...** opens the browse window; the folder button opens a local
  `.pac`, `.pam`, `.pamlod`, `.paa` or `.cdmw` file; **Kliff**, **Damiane** and
  **Oongka** add that character's own body and rig. Oongka's body hangs on Kliff's
  skeleton, as in the game.
- **In This Scene** lists every piece and which ones are edited, hidden or blocked.
  The chosen row is what every button below works on, and a click selects its meshes.
- Under the list, the chosen piece's problems. Checks run by themselves after an
  edit. Every fix is one Undo step; a fix that could lose the shape on screen offers
  both ways (**Bake** or **Discard**, **Apply** or **Remove**).
- **Send to CDMW**, **Build Mod...** and **Game File...**.
- **Rig & Weights** (weights from a picked mesh or from the body, Auto-Bind, Clean Up,
  Mirror, test poses), **Compare & Fit** and **Textures**, closed until needed.

The browse window searches while you type and stays open while it imports. It shows
CDMW's live previews, Favorites, Recents and the categories, and keeps what is ticked
across searches. **Whole Outfits** lists worn items and the sets they form by their
in-game name. `File > Import` and `File > Export` offer the same.

## Pieces already in the scene

A piece that is imported again keeps the edited one unless **Replace** or **Second
copy** is chosen. A second copy has an asset id of its own (`-c2`). Each import is one
Undo step. Pieces whose skeletons match bone for bone hang on one shared rig
(`shared_rig.py`); a rig standing elsewhere or with other bones stays separate.
**Replace** keeps your piece when the new one cannot be loaded, and a kept piece is
still sent against the package it was made from. When CDMW sends an edited mesh anew
(**Update Blender instead**), deleted parts come back and the panel says that your
changes were replaced; Undo returns them.

**Rig Display** (`bone_shapes.py`) is **Connected** by default: each bone is drawn as lines to
the child bones the skeleton goes on through. A game bone does not point at its child, and
turning it would change the axes that `.paa` clips are stored in, so the lines are custom bone
shapes and the bones stay as they are. The shapes are in no scene and are not exported. Edit
Mode does not draw custom shapes and shows the real bones. A shape you gave a bone yourself
stays. **Stick**, **Octahedral** and **Hidden** are the other choices.

A piece counts as edited when its shape, faces, weights, UVs, shape keys, modifiers or
position change, or when one of its parts is deleted.

An animation plays on the character's rig in the scene when one fits. Otherwise it
brings a rig of its own. The scene takes the clip's frame rate and length.

Each tagged object keeps the mesh it came with in a custom property (`originals.py`).
**Show Original** draws it see-through over the edit, and **Go Back to Original** puts
shape, weights and position back. Painted textures stay.

**Show Body Clipping** (`clipping.py`) marks points of the reference body that have
clothing just under them and none over them. The game's own pieces let some skin through
because the game hides it, so each point is also tested against the untouched pieces:
red is new, yellow was there before. Only the body's own points are tested.

## Texture resolution

Tick **Load textures with pieces** under **Textures**. **Texture limit**, behind the
gear, follows the saved CDMW mesh export setting, or choose 512, 1K, 2K, 4K or 8K for
imports from Blender. A lower cap reduces the images in the GLB before Blender loads it.

In Object Mode select the meshes and choose **Resize Textures...**.
The add-on uses packed working copies for local Image Texture nodes and keeps
unselected meshes on their own maps. Choose **Original size** to restore the
images Blender received. If the import was capped at 1K, restoring reaches 1K.
Import again with a higher limit for more detail. Edited images, linked library
images and unsupported sources such as movies and tiled images are skipped.

Changing the working size alone sends no paint back to CDMW. Painting a
reduced copy limits the detail of that edit. Restore before painting when
you want all the imported detail.

## Queued imports and returns

The chosen row stays chosen when other links close or pieces are removed. File menu
export uses the selected linked object and keeps that link for the duration of the
dialog. **Show Me** on a problem requires unique part identities and original vertex IDs.

After changing an archive search, wait for the new results before importing.
The selection follows the archive path across sorting and refreshes.

Archive pulls, outfits, local imports and character bodies share one queue. Each group
keeps the rig selected when it was queued. An outfit is answered with its models, which
then load one by one. Stopping drops what has not started and ignores the import on its
way. A missing rig or a failed package is reported against the affected item.

A model that names bones no skeleton in the archives has arrives without a rig. Its
weights stay in CDMW and are put back when you send it.

When CDMW closes or restarts, the panel says so and the add-on joins it again by
itself. A message that cannot be read is skipped, and the link goes on after it.

The add-on records the submitted pieces and modified texture hashes when you
send. You can keep editing during Review. Later edits and paint omitted from
the send remain pending when CDMW accepts that return.

Tick **Send changed textures** for paint and linked metallic or roughness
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
  blender_manifest.toml   extension manifest (version 3.4.0)
  tested_versions.json    Blender versions with a passing proof on disk
  launch.py               entry point CDMW passes to Blender (--python, reveals N-panel)
  ui.py                   Preferences, scene options, operators, browse window, File menus
  panel.py                the sidebar panel and its three subpanels
  pieces.py               the list of pieces, the chosen one, checks that run by themselves
  session.py              linked session, daemon auto-start, bookmarks, auto-export context
  remote.py               the few commands an AI connection may send (experimental)
  blender_io.py           glTF import/export with pinned options; tags; rig attach; undo steps
  shared_rig.py           one armature for pieces with the same skeleton
  bone_shapes.py          the Connected rig display: lines from each bone to the next
  originals.py            the untouched mesh of each piece: show it, measure against it, go back
  clipping.py             where the body comes through the clothes
  previews.py             live textured preview cache (`bpy.utils.previews`) from CDMW
  rig_tools.py            Auto-Bind, Transfer Weights, Clean & Limit (6/4), Mirror L/R
  autofix.py              undoable Auto-Fixers
  poses.py                Test Pose preview; Send/Export always restores Rest
  textures.py             role PNG send and in-place texture update
  i18n.py                 tr(): interface strings
  strings/<catalog>.json  translated interface strings, one file per catalog
  core/                   pure Python 3.11, no bpy and no cdmw; CDMW imports it too
    protocol.py mailbox.py registry.py checks.py features.py glb_verify.py names.py textures.py
```

Rules: `core/` never imports `bpy` or `cdmw`; the rest of the add-on never imports
`cdmw` (a test parses the whole add-on as Python 3.11). Every geometry-changing
operator is registered with `UNDO`. Nothing here saves Blender preferences.

## Testing against Blender

Only versions listed in `tested_versions.json` are "tested"; any other version
shows an "untested version" note and must pass the feature check on its glTF
options. Run `scripts/test_blender_bridge.ps1 -Blender <blender.exe> [-WithWindow]`
to prove a version. Today: 5.1.1 (Windows) and 4.5.3 LTS, 5.2.3 LTS and 5.3.1 (Linux).
4.5.3 ran without a window.

`tests/test_blender_bridge_scene_blender.py` drives several pieces in one scene through
CDMW's real Hub: shared rig, importing again, fixes, weights, compare, body clipping,
outfits and the AI commands. `tests/test_blender_bridge_recovery_blender.py` covers what
happens when something goes wrong: failed replacements, sending again, a closed or
restarted CDMW, animations and cut geometry.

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
catalog (all source strings, placeholders, no English fallback) without Blender. German was also
looked at in a running Blender 5.3.1; the other languages were not, and
`bpy.app.translations.locale` for Automatic is unconfirmed.

Text set through `tr()` as a label also passes `translation_context` (`i18n.TEXT_CONTEXT`). Without
it Blender translates the translation again: German "Links" (left) became "Verknüpfungen".

Button names and tooltips go through `tr()` where the operator class is defined, and a test
fails when one does not. All panel strings wrapped in `tr()`, category and slot labels, `core/checks.py` friendly explanations (`FRIENDLY_EXPLANATIONS`), and `rig_tools.py` user-facing error messages are translated across all 12 non-English catalogs (`tests/test_blender_bridge_i18n.py`). Raw internal diagnostic fallback strings and internal enum keys remain English.

`strings/` is copied with the rest of the add-on by `launcher.stage_addon` and
included by `blender extension build` (the manifest excludes only `__pycache__/`,
`*.pyc` and dotfiles). Frozen CDMW builds need a data entry in the PyInstaller spec
for the whole add-on folder; confirm it before shipping catalogs.
