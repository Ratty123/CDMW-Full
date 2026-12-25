# Textures

Owns the unified **Make > Textures** workspace, with one asset list and job.
`TexturesWorkspace` reuses the existing editor for Edit sessions, layers, and history;
Recolor keeps package/ZIP analysis and material-color rules; Upscale reuses the existing
batch pipeline. Replace exposes bulk matching and mod-package output directly. Review &
Export retains native DDS, PNG, project, recolor, and upscale outputs; its Replacement
matches shortcut opens Replace. Recolor previews use the editor canvas's zoom and
original/split views without changing the document or its undo history.

Replace's selected-file preview uses the shared GPU DDS viewer. RGB and individual
R/G/B/A channels, mip selection, optional two-channel normal Z reconstruction, wheel
zoom, drag pan, Fit and 100% operate on the original compressed texture. Single
channels bypass sRGB conversion; signed samples map -1 to black and +1 to white.
Unsupported formats or an unavailable helper use the existing PNG decoder, with
GPU-only controls disabled. PNG and flattened edited documents use the image viewer.
The Edit canvas, layers, Undo, processing and exported textures are unchanged.

Remove closes the active asset in the job; it does not delete the source file. Upscale
automatically widens the sidebar when opened or expanded and adjusts it on window resize
while retaining space for the preview. The sidebar follows the expanded controls' width
and selected font size; the Upscale preview can shrink to leave controls accessible on
narrower windows. Asset Authoring path labels stack above their fields and Browse
buttons. The profile and rule tables open in their own editor through **Workflow
Profiles, Rules & Matches > Edit**.

Lazy panels restore their saved settings when first opened.

## AI connections

Texture MCP tools take `editor` with values `docked` (the shown Mesh Editor document)
and `tool` (the rail workspace). `textures_state` reports both editors.
Edit results include `history_before` and `history_after`. Choosing a tool, active
layer, mask target or export setting can leave those indices equal. Texture Undo
steps the selected editor. Mesh Undo follows the shared document history.

`textures_layer`, `textures_select`, `textures_fill`, `textures_generate` and
`textures_derive` group their controls by action. PNG region reads use local
coordinates in the composite or named layer and return up to 1,048,576 pixels.
Region writes use canvas coordinates on the active raster layer. PNG imports
add a layer at the supplied origin. Each write accepts either a PNG path or
base64 data and commits once. `view_texture_image` returns a scaled PNG preview.

In the rail editor, `textures_open` accepts a file, project or indexed archive
path. `textures_workflow` handles Add Textures, Add Mod and the Export windows.
`textures_export` writes a fresh PNG, DDS, project, selection PNG or grid folder
outside the game. A project also requires a fresh sibling assets folder.
`textures_output_plan` reads the docked Build Mod plan or the rail job's selected
assets and game targets. [MCP capability map](../../mcp/coverage.json)

## Brush strokes

Brush stamps keep their spacing across mouse events, and brush strokes include
the release position when it is inside the image. Flow is each stamp's strength
and builds up where stamps overlap; it honours values below 5%. Opacity caps the
whole stroke, and pen pressure scales that cap where each stamp lands. The same
spacing and flow rules apply to Quick Mask. Painting still commits one history
step on release. Undo and Redo buttons update immediately after strokes and
history navigation, including the incremental canvas refresh path.

## Editable filters and replacement inputs

Editable texture filters and chaiNNer override JSON preserve all entered lines
and support Undo. Recolor source changes invalidate the previous analysis and
preview; a package must be analysed for the current source before Build can run.
Ready-mod preflight reports each selected output profile before conversion.

**Replace** accepts loose PNG/DDS files without opening editor documents or
decoding them for the queue. **Open Folder** recursively replaces the current
shared texture job; **Reload Folder** repeats the last successful folder load,
including external file changes, additions, and deletions. **Add Files** appends
unique paths. Same-name files in different folders remain separate. Empty,
failed, or cancelled scans keep the previous batch. Package settings and earlier
output remain available across reloads.

## Queue inclusion and output

Queue checkboxes control export inclusion; highlighted rows control **Remove Selected**.
**Clear All** clears the shared job. Bulk removal/reset asks once before closing
existing editor documents, never deletes sources or built packages, and does not load
each intervening document. **Open in Edit** deliberately opens one asset; returning to
Replace preserves its edits, history, and matched original. Auto-Match remains explicit,
and unresolved originals must be chosen before building. Choose **Game archives** or
**Local DDS folder** beside **Originals from**. **Choose Folder...** selects a
whole local originals folder, including subfolders;

Auto-Match retries see newly added originals. **Choose Local DDS...** and **Choose
Archive DDS...** below the list assign one original to the selected replacement. Replace
has its own import and matching controls, and **Export > Replacement Mod...** builds
the package. The other modes' texture list is hidden in this mode. File-only builds read the current
source files through the existing package builder; DDS encoding policy is unchanged.
Edited sessions export their current flattened image.

## Standalone texture .cdmw packages

**Make > Textures > Texture .cdmw...** opens the package editor in every
texture mode. Choose the game archive folder, filter and **Find existing textures**,
then select an existing registered target. Choose a prepared replacement DDS,
review the affected path, package UUID and source/replacement hashes, and write
the portable `.cdmw` outside the game archive folder. Search returns at most
200 paths and reports the total so a broad filter can be refined.

The `texture.replace@1` adapter accepts existing direct texture entries whose
complete DDS descriptor and raw mip layout are supported. The replacement must
retain all source header bytes, dimensions, format and mip layout; every mip is
decoded during validation. This workflow creates no item IDs or texture registry
entries. Layout changes, unregistered/new paths and unsupported DDS/storage
layouts are refused with a reason.

For an update, **Load package to update...** selects the existing artifact and
its expected digest before review. This editor updates one texture target,
retains that target, UUID, module ID and envelope metadata, and writes to the
selected package path. The previous package must still validate against the
current exact original source and texture registry. Reauthoring across changed
game inputs requires a separate reviewed compatibility step. Combined modules,
multiple texture targets and additional dependencies require their owning editor.

Discovery, package reads, full texture validation and package writing use the
existing shared background controller. Review pins the original source/indexes,
registry, local replacement bytes and selected update artifact. The existing
writer reads back its staged package and checks these inputs again before atomic
publication. Failure or cancellation before publication preserves prior output;
cancellation after publication reports the committed file. Closing the dialog
requests cancellation and leaves native thread cleanup with its shared owner.

Import the written package through **Mods** for the applicable install/update
review. Authoring and owned-fixture tests establish package/compiler behavior;
rendering, visual parity and live-game behavior require separate game evidence.

## Worker snapshots and publication

Only the original DDS checkpoint may reuse source bytes in a batch conversion.
Reopened projects and edited checkpoints supply their current layers, including
after Clear History. Crop keeps a fully cropped adjustment mask transparent.
Merge Down leaves the layers separate when merging would change the composite.
Image Size resamples technical texture channels independently, including RGB at
zero alpha. Save As refuses to replace unrelated artwork in the companion assets
folder. Missing layer masks stop loading or saving the project.

Workers receive immutable snapshots. Revisions, original DDS identity, exact target
matches, and cancellation are checked before accepting results. Batch output is
staged and transactionally published; a failed or cancelled job keeps prior output.
Ready ZIP filenames append `.zip` to the complete mod folder name, preserving
dots and manager suffixes so each manager output keeps its own ZIP.
Sources may be loose DDS files, mod folders/ZIPs, or exact archive matches. Extraction
and image processing run off the UI thread and never mutate PAMT/PAZ archives.

## Upscale jobs

A run uses the ticked assets only. Each starts from its own DDS, its edited document, or a
PNG of the texture's own size in the PNG folder, never from a picture an earlier run
enlarged. The policy preview stages the same files as the run. The starter rule for
`*.dds` does not upscale technical textures. A mod package receives the textures this run
changed (`_changed_texture_outputs`); files of earlier runs in that package stay.

## PBR Studio

`state.py` owns the page's document and actions, `render.py` the drawing, `history.py` the
undo steps (last in, first out), `image_files.py` reading and the companion maps, and
`export.py` writing. The game names the maps beside a base color `_n` (normal), `_sp`
(roughness in green, metalness in blue), `_emi` and `_disp`. A map opened from a DDS is
written under its own name, format and size, and copied when no layer changed it.

## Unsaved work

`close_prompt.py` collects texture work that no save or export has written: editor
documents and PBR Studio layers. Closing CDMW and removing an asset ask first.

## Navigation compatibility and owners

`textures` is the canonical navigation key. `texture_editor`, `recolor_variants`,
`texture_workflow`, and `replace_assistant` remain handoff aliases for Edit, Recolor,
Upscale, and Replace. `ui/textures_mode` restores the last mode, falling
back to Edit. Both shell layouts use this same widget and job.
Mode buttons use the shared theme's hover, pressed and selected states. Controls
remain inside their stacked page while loading, so switching modes cannot expose
a second panel over the active one.

## Mesh-linked texture updates

Mesh-linked base/albedo documents defer resident dirty-region production until
after the edit handler returns. The producer uses the composite cache, emits a
tight BGRA8 patch, and leases the emitted composite read-only until the Mesh
Editor worker copies it. A racing dirty edit uses copy-on-write, while the
session's original flattened RGBA remains immutable.
