# Mesh Editor

Archive overlay installation and restoration in-place remain disabled following
the October 2026 DLC update. Build Mod offers DMM Loose Mesh and DMM Archive
Group folders for ordinary meshes. DMM handles mounting. Hair Tools offers DMM
additive, full-table, and loose replacement packages for Hair Tools
hairstyles, with optional direct Send to DMM. Viewport selection, physics and
other visual overlays are unaffected.

## Contents

- [Layout and shared controls](#layout-and-shared-controls)
- [Feature ownership and scope](#feature-ownership-and-scope)
- [Edit, export, and reopen](#edit-export-and-reopen)
- [Parts and appearance](#parts-and-appearance)
- [Opening meshes and preparing sessions](#opening-meshes-and-preparing-sessions)
- [Tools, options strip and panels](#tools-options-strip-and-panels)
- [Hair creation](#hair-creation)
- [Replacement workflow](#replacement-workflow)
- [Cloth influence](#cloth-influence)
- [Vertex Parameters](#vertex-parameters)
- [Existing editing controls](#existing-editing-controls)
- [Preview compatibility and output](#preview-compatibility-and-output)

## Layout and shared controls

### Editable mesh exchange

In **Output**, choose **Export…**, then **GLB (.glb)** (listed first),
**FBX (.fbx)** or **OBJ (.obj)** and a filename. Export reads the current Rust
edit session without finishing it or changing Undo history. It writes only the
chosen format, portable textures and CDMW companions; keep those files together.
Use **Open Package in CDMW...** and select their folder to return an edited mesh.
Separate `.gltf` export is not offered. OBJ has no armature or weights in the mesh
file; its companion retains the original protected channels. The retained
editable-package worker can still write all three formats together.

Set **Settings > Performance > Mesh export texture limit** for exported materials
and **Edit in Blender**. **Auto** retains the existing sizes and automatic
layered bake budget. **512**, **1K**, **2K**, **4K** and **8K** cap the longest
edge, preserving proportions. Smaller images stay small. Large layered sets
can bake below the chosen limit. Try **2K** before **8K**, which can use
256 MiB for one uncompressed 8192 × 8192 RGBA8 image alone.
Original DDS files and protected image copies remain available for round trips.
The limit leaves the viewport, Texture Editor, raw extraction and Build Mod unchanged.

Use GLB when keeping PBR materials, multiple UV sets, vertex
colors, a resolved rig or morph targets. It embeds textures and retains existing
animation clips; animation editing is not supported.
For a Free Edit return, Open Package carries supported GLB material edits and
secondary UVs into the next export. Combine checks each copy of a shared DDS
again before publishing. Review the inputs again if any copy changed.

Keep the companion beside the edited mesh. It retains source hashes, LODs,
unknown game data and protected channels. Re-import checks vertex and joint
identity before rebuilding the original mesh. Enable **Data > Mesh > Attributes**
in Blender's glTF export options to keep `_CDMW_VERTEX_ID` when returning GLB,
or keep the `CDMW_VERTEX_ID` UV layer when returning FBX.
Unproven identity, changed topology and unsupported game channels are rejected.
Vertices Blender writes once per face (its glTF importer shades flat areas flat,
so an edit that tilts them splits the shared vertices) are merged back into their
source vertex: a copy that kept the source normal wins, otherwise copies within
30 degrees average. Copies further apart are a hard edge, and a Part whose vertex
count still differs is refused by name (`mesh_interchange_identity.py`).

For GLB or separate-file glTF returns, set **Use Vertex Color > Active** and
enable **Include All Bone Influences**. Select the model meshes and armature,
then export selected objects only; exclude the rig's bone-display shapes. Disable
modifiers that change topology. A mesh saved back in another format under the
export's name (`edited.fbx` beside `edited.glb.meta.json`) uses that export's
companion; when exports of one name in several formats lie beside it, nothing is
guessed and the return asks you to rename the right companion to
`<file>.meta.json` (`roundtrip_companion_path` in `mesh_obj_importer.py`). The
companion recovers omitted UV sets, texture bindings and protected channels,
and restores static OBJ geometry to the original local coordinates. Imported
UVs, existing texture bindings and material values retain their edits. Vertex
IDs travel only in the exported format (GLB's attribute, FBX's UV layer), so a
GLB or FBX return of another format's export proves identity from unchanged
positions alone and is refused, naming both formats, once vertices moved.
Return moved vertices in the format they were exported in.

FBX import uses the Blender executable selected on Create New Item's Model step.
Conversion runs in the background, supports cancellation and publishes only a
completed result. OBJ/FBX texture copies include material factors that Blender's
legacy readers otherwise ignore; original images remain in the package.
Companion reports list missing inputs and format limitations. OBJ retains rigs,
morphs and extra UV/color data in the companion. Exact material extensions,
samplers and animation clips require GLB for exchange.
Split OBJ exports retain each part's source identity, rig, scene graph and existing
clips in its companion. A single split part cannot rebuild an entire game mesh.

The widths of the panel beside the tool rail and of the Inspector, and whether the
rail shows tool names, are saved in CDMW's user `.cfg` and restored for new editor
sessions. The helper
receives them in the initial theme's `layout` field and publishes bounded,
session/generation-correlated `layout_changed` events. These presentation events
bypass authoring workers, mesh revisions and Undo/Redo. The shared
[layout persistence policy](../shell/README.md) also covers the Qt character
context pane and detached editor window.

[Shader experiments](SHADER_CONTROLS.md) extend
the selected-parts workflow with captured material dependencies, Undo/Redo and
replacement draft version 12. Static Dissolve stays object-only.

### Blender Bridge

The **Blender** menu beside **Output** (it reads "Blender · Return waiting" while a
return waits) links the open mesh to Blender through the bundled
**CDMW Bridge** add-on. The manual export, edit and **Open Package in CDMW...** route
above is unchanged. Service contract: [Blender Bridge service](../../services/blender_bridge/README.md).

- **Install / Update Bridge in Blender** installs the extension into the user's own
  Blender; nothing else in Blender changes. **Edit in Blender** starts that Blender
  detached, or sends the mesh in place to the Blender already linked. Both use the
  Blender saved on Create New Item's Model step (**Choose blender.exe...**); the
  panel has no chooser of its own.
- **Send options** offers **Full**, **Mesh + textures** and **Mesh only**.
  Mesh only sends geometry and UVs. Both mesh presets leave the rig in CDMW.
  In Blender, choose the piece under **In This Scene** and click **Send to CDMW**.
  Problems show under the list by themselves, and **Show Me** selects the vertices
  when the original vertex IDs are available.
- The panel shows the link (Not linked, Exporting for Blender, Starting Blender,
  Waiting for Blender, Connected, Blender did not answer, Blender closed, Link
  closed, Link stopped: protocol error) and the sync state (In sync, Edited in
  Blender, Return waiting, CDMW changed, Both changed).
- **Review Blender's return** shows per-Part counts (moved, normals, UV0, weights)
  and warnings. **Apply** commits geometry and returned textures as one Undo step.
  **Discard** drops it. When both sides changed, **Apply Blender's version** or
  **Update Blender instead**. For topology changes, **Apply** maps matching
  parts to their original materials. **Continue in Import Replacement** lets
  you map parts manually. Both paths transfer compatible PAC cloth bindings
  and stop if CDMW cannot verify the result at every stored LOD.
  If you edit the mesh or Blender sends another return before Apply or Import
  Replacement, review the waiting return again. Free Edit keeps hidden parts
  in the document when you bring the visible parts back.
- **Fast Apply (clean edits)** is off by default. It applies a clean same-topology
  return without Review and opens Review for a conflict, a topology change, an
  active Fit, a heavy cloth move (more than 5 percent of the Part's size), a
  cloth transfer, returned textures or an Archive Refit.
- Rig & Weights' **Paint Weights in Blender...** is the same route with a start hint:
  Blender opens in Weight Paint on the active bone's vertex group. Its package is the
  bind pose, whatever pose the Rig page shows.
- Worn sets edit in Blender as one package; only the pieces Blender changed are
  applied. An Archive Refit that is not a worn set keeps a stop: Edit in Blender is
  disabled with "Finish this refit first, then edit the result in Blender."
- Textures travel as role PNGs (albedo, normal, roughness_metallic, emissive,
  alpha_cutout). Apply finds the original DDS by part, role and source hash
  even with the Texture Editor closed. Resolve missing or ambiguous maps
  before retrying. Undo restores any earlier unsaved paint with the mesh.
  Supported ORM/ARM, RMA and MRA layouts preserve occlusion and alpha when
  converting glTF metallic-roughness. Linked edits push back to Blender.
- Blender-first: with no mesh open, the Blender panel's **Pull Target Rig &
  Reference Body from CDMW** brings the Kliff, Damiane or Oongka rig and body, an
  installed DMM body or the open asset into Blender; **Send to Create New Item**
  opens the finished model in Create New Item with Keep Imported Weights chosen.
- AI connections: `blender_bridge_status` (read) and `blender_bridge_edit`,
  `_review`, `_apply`, `_discard`, `_update_blender`, `_fast_apply` (edit, ask first).
  There is no install tool.
- Proof limits: tested with the Blender versions recorded in the add-on's
  `tested_versions.json`, on owned fixtures. Nothing here is in-game proof.

### Precise numeric controls

Click a number to type an exact value and press Enter to apply it. While the
number is focused, hover it and use the mouse wheel or Up/Down to adjust it.
The **⋮** menu beside each number selects its increment, including **0.1**,
**0.5**, **1**, smaller steps and a custom increment. A number inside a menu's button
has no **⋮**; right-click it for the same choices. Number dragging and sliders
use the selected increment; typing remains independent of it. Each control
remembers its increment for the editor session. Count fields use whole numbers
and all existing limits still apply. Scrolling an unfocused control scrolls
the panel without changing its value.

Sliders use a full-width track below the number, increment menu and label.
Tracks within a section have the same alignment, width and theme styling,
independent of label length or numeric precision. Disabled controls retain
their disabled appearance.

This applies to Cloth preview and profile settings, transforms, brushes,
topology, UVs, Morph & Refit, rigging, Hair Tools and material settings.
Colour swatches also have **RGB** or **RGBA** channel menus for numeric editing.
Vertex Parameters also supports stepping while retaining its staged Apply
workflow and blank **Unchanged** fields.

## Feature ownership and scope

Owns the direct, mesh-only Mesh Editor tab shell, typed archive-session requests,
resident authoring workspace, and output orchestration. Archive internals and
destructive writes stay outside this UI package. Static-replacement builder
hosting remains compatibility-only in this tab. Archive Browser's separate
**Replace Mesh from File...** workflow is temporarily disabled for release review;
its retained implementation does not replace the active Mesh Editor session.
Use the editor's **Import Replacement...** workflow for supported replacement edits.

The current product boundary is geometry authoring: selection, topology,
transforms, normals/tangents, rigging, Morph & Refit, UV-coordinate editing,
history, original-vs-edited review, validation, and read-only textured display.
Replacement imports, reversible output inclusion, experimental translucency and glow
extend that foundation through the Inspector's Parts and material controls.
General material assignment, recolouring and in-game swaps remain separate
workflows. Hair Appearance has a scoped DDS handoff.

## Edit, export, and reopen

Choose the reopening route by what you need to recover or verify:

| Action | State it reads | Persistence and proof boundary |
|---|---|---|
| **Resume current edit** after Finish | The accepted mesh in the existing `MeshService` session. | Keeps the original source reference and accepted state; the reopened editor starts a new per-action history. It does not read a package from disk. |
| **Start next edit pass** | Validated rebuilt game bytes and retained source dependencies. | Makes the edited bytes the next baseline and clears the previous pass's edit state. This is an in-app continuation, not restart recovery. |
| **Add to Archive Browser**, then open **Edited results** | Prepared entries with source identity, rebuilt-byte hashes and dependency context. | Results survive closing the editor, but remain local to the current CDMW app session. |
| **Continue Earlier Work...**, then a draft | The draft's newest valid saved generation, or its previous valid generation, over the game file or the draft's saved copy of its source. | Survives restarting CDMW. Recovers authoring state, not the last exported mod. A draft only matches the exact source it was saved from. |
| **Continue Earlier Work...**, then a built mod | The editing state Build Mod saved with the mod, or the mod's finished mesh when none was saved. | With saved state, continues in a new draft and leaves the mod's own state as built. Without it, the finished mesh starts a new edit pass. |
| Open the exported mesh/package payload | The file at the completed output path, with its required companions. | Establishes output readback only when those exact bytes and dependencies are used. Opening the original archive entry does not establish this. |
| Preview an installed overlay | The currently mounted overlay and its metadata. | Checks installed content, which can differ from both the live edit and an uninstalled export. |

For an existing game mesh, start from the exact archive entry through **Open in
Mesh Editor**. Retain its archive path and source hash: the same filename can occur
in stock archives, prepared edited results and mounted overlays. `ArchiveEntry.identity`
identifies the source location; `prepared_sha256` identifies prepared bytes when
present. Neither a filename nor a session revision alone identifies a portable result.

For a loose non-vanilla `.pac`, `.pam`, or `.pamlod` on disk, use **Open Local Mesh...**
(or drag and drop the file or mod folder onto Mesh Editor). `cdmw/services/local_mesh_source.py`
infers a game-relative path when the file lives under a known game root or mod folder,
or assigns a synthetic `local/<name>` path when bare. Sibling material sidecars,
`.dds` textures and `.pab` skeletons are loaded locally first and enriched from loaded
game archives when available; local files never overwrite themselves in **Export PAC As…**,
and bare files without an inferred game path require **Export PAC As…** instead of
**Build Mod**. Dragging `.glb`/`.gltf`/`.fbx`/`.obj`/`.dae`, `.paa` clips, textures, or
editable round-trip package folders onto an active Mesh Editor routes to round-trip
package import, **Import Replacement…**, rig clip preview, or **Textures > Edit**
(`WindowEvent::DroppedFile` is forwarded from the embedded Rust viewport).

**Finish Edit Mesh** accepts one validated revision into CDMW. Its successful
validation remains usable by **Build Mod** until a later edit invalidates it.
Finish does not write the mod folder or install an overlay. In a session opened
from Archive Browser, each change accepted into the session, normally each Finish,
schedules a draft save; the session view reports a pending or failed save
separately from output validation. Edits still open in the editor are not in the
draft until Finish accepts them. If saving fails on close, retry saving or
explicitly choose to close without saving. Keep the workspace manifest, project
descriptor and generation files together; copying only `mesh_layer_project.json`
is insufficient.

### Saved drafts and built mods

**Drafts & Mods** is its own page in the Authoring tools, after Mesh Editor
(`saved_work` in the tool registry; [page](saved_work_page.py)). **Continue Earlier
Work...** in the Mesh Editor top bar, **Choose a Draft...** in the question asked when a
file with drafts opens, and Archive Browser's right-click menu on a mesh open it, the
last two filtered to that file.

The page has three parts:

- **Projects** on the left: **All work**, **No project** and the user's own projects,
  each with a count. **New Project...**, **Rename Project...** and **Delete Project...**
  manage them; deleting a project keeps its drafts and mods, which move to No project.
- The work table: when each row was saved, its name, the game file it came from, its
  kind (**Saved draft**, **Built mod**, **Built mod (no draft)**, **Item package** or
  **Item package (no draft)**), its edit pass (for a package, how often it was written), its
  status and its project. Columns sort, and the filter matches names, game files and notes.
  Several rows can be selected for **Move to Project...**.
- **Details** for the selected row: **Name in list**, **Project** and **Your notes** with
  **Save Changes**, the game file, kind, edit pass, status and folder, and the actions.

The status is checked against the current game files:

- **Matches the current game files**: the game file is the one the work started from.
- **Game updated since this was made**: continuing uses the copy saved with the work
  and asks first, because a mod built from it replaces the updated game file.
- **Source file not found**, **Mod folder not found**, or **Original game version
  unknown** for a mod listed by hand whose history CDMW cannot see.

The actions are **Continue Editing**, **Open Folder**, **Duplicate...** (drafts only:
an independent copy with its own name, in the same project) and **Delete...** for a
draft, which asks first. A built mod offers **Remove from List...** instead: the mod
folder and its files are never deleted from this list, and **Open Folder** is the way
to delete them by hand. Names and projects change only how the list shows the work;
folders keep their names. The draft open in Mesh Editor cannot be deleted. **Add Mod
Folder...** lists a mod built before saved drafts existed, or by someone else, in the
selected project; its game path comes from CDMW's local export record, or from the
mesh file's place in the folder.

**Combine into One Mod...** ([flow](saved_work_combine.py), command
`saved_work.combine`, registered by the page as Browse registers its own) writes two or
more selected built mods that change different game files into one new mod (GitHub
issue 31). It is enabled only for two or more built-mod rows whose folders exist, with
the reason otherwise. One dialog holds every stage: a worker reads the builds and plans
(`prepare_mesh_build_combine`, nothing written); the plan, or the refusal naming the
shared file and the builds; a title, a new or empty folder and an optional ZIP; then a
worker writes and lists the mod (`export_combined_mesh_builds`, `register_combined_mod`,
[tasks](../../workers/mesh_build_combine_workers.py)). The configured game folder, read
from Archive Browser through the page's source resolver, is always passed, so an output
inside the game is refused on the loose route too. Cancel works at every stage: the
workers stop, and a cancel after the mod was published removes it again (an empty
folder the user chose is put back). The selected builds are never changed.

The **Game file** column fits each path to its width with
[`game_file_label`](../../domain/packages/game_file_label.py): the file name stays whole
and leading folders go first, so two files of one armour stay apart. A row that writes
several files (`SavedWorkRow.game_files`) reads "first + N more"; its tooltip and the
Details list show every file.

**Name Draft...** beside Continue Earlier Work... names the draft of the open mesh and
chooses its project, with **New Project...** in the same dialog. It works before the
first save too: the planned draft carries the name. Later edit passes, continued built
mods and built mods inherit the draft's name and project.

Opening a game file that already has drafts asks first, before anything loads
([question](draft_choice.py)): **Resume** the newest, **Start Fresh** from the file,
**Choose a Draft...** in Drafts & Mods, or **Cancel**. Each answer loads the mesh once,
and starting fresh leaves every draft in place. Continue Editing, a next edit pass and
a retry name what they open, so they never ask.

The top bar shows the open draft's name on the left with **Name Draft...**, and
**Continue Earlier Work...**, Hair Tools and Close on the right. A long name is shortened
to fit; its tooltip holds the whole name.

Storage and ownership:

- A draft is a folder under the workspace's `modify_original_sessions` with a
  `cdmw_modify_original_workspace_v1` manifest (`draft_origin` is
  `mesh_editor_session`), its layer project, and a `baseline/` copy of the mesh it
  started from plus any edited or added companion files of a later edit pass. The
  folder is created by the first save, so opening and closing a file leaves nothing.
- Each save keeps the current and previous generation; older generations are removed.
- Names, notes and the project id live in each draft manifest and built-mod record;
  projects are listed in `projects.json` beside the drafts. Every read-modify-write of
  these files, including the autosave's manifest update, holds one lock, so a rename
  is never lost to a concurrent save.
- **Start next edit pass** starts a new draft with the next pass number, the same name
  and the original game file's fingerprint, so it can be resumed after the in-session
  edited result is gone.
- **Build Mod** saves the session's draft at the built revision, freezes a copy
  (`built_mod_draft` mode, never offered when a file opens), and records the mod in
  `built_mods.json` beside the drafts. Continuing that mod restores removed parts, the
  Morph & Refit setup and the fitted shape into a new draft. Undo history is not saved.
- The Parts list's **View** ticks travel with Finish (`viewport_hidden_parts` in the
  `finish_request`), are saved in the draft generation, and come back in the editor
  state's `viewport.hidden_parts` when it reopens, so a reopened draft or mod hides the
  same parts. They stay viewport-only and never change what is exported.
- A built mod without saved state opens its finished mesh, read from a loose file or a
  DMM archive group, as a new edit pass. Materials, skeleton and textures still come
  from the game's own files. A mod with several meshes reopens the one it records.
- Continuing first selects the game file in Archive Browser so its dependencies are
  prepared, then overlays the saved copies by archive identity. Archive reads stay
  read-only, and preparation runs off the UI thread. Hairstyle builds are not listed.
- Create New Item's **Write item package** records each .cdmw in `item_packages.json`
  beside the drafts ([service](../../services/item_package_saved_work.py)), with the
  draft it was written from in an `item-*` folder ([format](../new_item/draft_file.py):
  typed JSON that rebuilds only `cdmw.domain` and New Item state types). Writing the same
  file again keeps the row and counts a revision. **Add Item Package...** lists a package
  without a draft; continuing it rebuilds a draft from the package recipe. Continue reads
  the package off the UI thread, commits the template in Create New Item, then restores the
  draft with the package's finished models marked as baked, so planning never applies
  their translucency, surface or shader settings again and refuses changed ones. Only
  Create New Item packages continue; others are listed. Remove from List keeps the .cdmw.

After **Finish Edit Mesh**, choose **Export PAC As…** beside **Build Mod** to save
only the validated PAC under a chosen name and path. The next export remembers
the full destination of the last successful PAC export. Existing exports are
replaced atomically; interruption before publication preserves the previous file. This
route creates no mod folder or report sidecar and cannot overwrite its original
source. A renamed PAC retains its contents' original references.

Edits requiring material, texture, physics or other companion files, hairstyles,
and combined multi-mesh refits explain why **Build Mod** is needed. Archive-bound
sessions can **Build Mod** with all generated companions. Free Edit uses
**Export Free Edit Package**; Finish only accepts its
geometry after checking the chosen destination. Editable GLB/FBX/OBJ exchange
packages retain their own [companion contract](#editable-mesh-exchange).

To verify a finished export, record the accepted revision, source hash, final
output path and hashes of the mesh and generated companions. Read the published
files, then compare a known edit and the relevant materials/LOD data against the
accepted result. Keep the original archive and any earlier package distinguishable;
a matching preview with no file provenance is insufficient. Unchanged dependencies
may still come from the original game data, so a mod package is not automatically
a self-contained editing project. See [validation and export](#validation-and-export)
for package layouts and the separate installation boundary.

After an uncertain export outcome, inspect the final folder and optional ZIP
before retrying. These mesh-package routes refuse existing destinations; use a
new destination after identifying the completed output rather than deleting it
to make a retry succeed. Keep rejected draft generations for diagnosis. A recovered
generation may be older than the newest save attempt; identify the loaded generation
in any verification record.

The owning code is [Finish publication](tab_rust_process.py),
[output orchestration](tab_direct_output.py),
[draft persistence](../../services/mesh_layer_project_service.py),
[source-bound draft discovery](../../services/modify_original_workspace_service.py),
[saved drafts and built mods](../../services/mesh_saved_work_service.py),
the [Drafts & Mods page](saved_work_page.py), [Name Draft](saved_work_naming.py)
and the [shell routes](saved_work_bridge.py),
and [edited-result preparation](../../services/mesh_archive_results.py).

## Parts and appearance

The upper half of the Inspector always shows the **Parts** list, with **Mesh islands**
as its second tab. Each list has one scrolling area and keeps its scroll position.
Below it are the tabs **Material** (translucency, material colours, glow and shader
experiments), **Vertex**, **Layers**, **History** and **Paint**. **Hair** and **Import**
join them only while the mesh has hair controls or a replacement is waiting. Part
selection stays the same when you switch tabs. Drag the divider to give the Parts
list more or less room; the split is saved with the other panel sizes.

The **⋯** button above the list holds **All**, **None**, **Invert**, **Hide Selected**,
**Show All**, **Show all islands**, **Part colors**, **Island colors** and
**Open Parts on hover**. The colors work outside Morph & Refit. **Open Parts on hover**
expands a collapsed Inspector and is off by default; an existing saved choice is retained.

Parts use compact single-line rows with aligned **View** and **Include** columns.
**View** only affects the viewport; **Include** controls exported output. Physics
badges occupy a separate column. Long names and badges truncate; hover for the
full name, material and physics evidence. **Import Replacement…**, **Duplicate**,
**Delete** and the comparison controls stay below the scrolling area; in a short
panel they scroll with the list. The placement and mapping controls of a waiting
replacement are in the **Import** tab, under the parts they name.

### Mesh islands

Open **Parts**, select a part, then switch to **Mesh islands** to address disconnected
pieces inside that part. Selecting an island selects its faces for the existing
move, rotate, scale and Free Edit tools; it does not create a new material or part.
The island list is separate from the Parts list and groups islands by their source
part. Each compact row contains its selectable name, **Isolate**, **View** and
**Include**. **Show all islands** stays above the list. Long names retain their
full text on hover. Hover over the tab for selection and seam grouping guidance.
Viewport hover keeps this tab active and highlights the matching listed island,
scrolling its name into view without changing the selection. It follows the
frontmost visible island; hidden islands stay hidden.
Hovering an island's name temporarily highlights only that island's visible faces
in the viewport, including obscured surfaces. Leaving the name clears the tint;
selection, fitting targets and pending edits stay unchanged.
Enable **Island colors** beside **Part colors** in the **⋯** menu above the list,
or under **View → Display**. These options are available outside Morph & Refit.
Each island has a stable shaded color, with a matching swatch beside its name here
and in **Choose mesh islands**. Switching
between Part and Island colors keeps selection and fitting edits; turning off the
active color option returns to the previous normal display. Hidden islands keep
their color when shown again. Colors apply in Edit view; comparison views keep
their own display. New local geometry stays gray until its island data updates.
Coincident UV-seam vertices are grouped at 1e-5 model-unit precision without
welding or moving the model. Existing **Linked** selection still follows vertex
indices when that stricter connectivity is wanted.

`mesh_islands.color_faces` carries one source-face root ID per triangle for every
Part, including unselected Parts. The existing cancellable worker discovers and
caches these seam-aware groups; the renderer and both island lists use the same
identities. Active fitting uses neutral groups so a live preview cannot merge or
split their colors. This derived display state does not change output inclusion.

- **View** hides only that island in the viewport and picking. **Isolate** shows
  only that island within its part; **Show all islands** restores viewport masks.
- **Include** includes or excludes the island from the exported PAC, independently
  of View. **Preview output** shows the export result. Undo/Redo and saved drafts
  retain exclusions; re-enabling an island restores its source triangles.

Island inclusion requires an original PAC at LOD0 with unchanged topology. Disabled
controls show the reason beside the island list. After Morph & Refit, replacement
import or supported topology edits, use **Finish Mesh > Continue editing modified
mesh** to start from the rebuilt PAC before changing island inclusion. **Reopen
Edit** resumes the existing editing state and does not establish that new source.
Free Edit publishes OBJ; its island selection, View and Delete controls remain
available, while game-format inclusion is unavailable. Lower
LODs can use exact source positions or safely separated component bounds, including
pieces that split or disappear as detail decreases. The simplified component must
fit wholly within one source island's bounds, expanded by at most 10% of the bounds
diagonal and one third of the gap to its nearest neighbour. Overlapping source bounds,
including interlocking accessories, can also use exactly retained UV and skin
records, including palette-resolved bones and weights when guide/mask data varies
between LODs. Every vertex in a lower-LOD component must have an unambiguous source
inclusion. Movement must stay within one incident-edge length of its matching vertex
or one of that vertex's directly connected neighbours in the preceding LOD. This also
supports simplified corners that move beyond the matching vertex's own edge radius;
distant vertices of the same component do not extend that local allowance, nor do a
neighbour's longer edges. Every vertex of the preceding component must also have a
consistent, proven inclusion. Changed normals do not invalidate retained records.
Reused records spanning included and excluded islands, conflicting positions,
components crossing inclusion boundaries and unproven movement remain rejected
before changing the session.
Excluding the last island automatically uses the same hidden-part output as the
whole part's **Include** checkbox across stored LODs. The island controls stay available
to restore individual islands, and Undo/Redo retains the choices. Partial exclusion
suppresses only selected triangle indices across LODs and retains vertex data,
materials and bindings. If every surviving island at one lower LOD is excluded,
that LOD retains a tiny valid triangle with identical donor skin/guide records at
its corners, preserving the part slot without stretching under animation. Output is
rejected if the stored position precision cannot represent an invisible triangle.
Other parts and retained vertices remain unchanged. Drafts containing these masks
use replacement version 13; older drafts remain readable. View masks are temporary
presentation state.

Overlapping translucent islands can still expose shader limits. See the
[EyeCover overlap investigation](EYECOVER_OVERLAP.md).

### Glow on parts

Select parts and expand **Glow (experimental)** for colour, strength, emission UV
scrolling and pulsing. **Apply glow** stages an undoable edit; **Restore glow**
returns to the captured source material. **Use RGB glow map** retains source RGB
and alpha, with red-channel reveal, softness, inversion and a separate RGB strength.
See [Create New Item's glow controls](../new_item/README.md) for the shared semantics
and shader limitations. RGB glow needs a source glow map. Animated/RGB glow and
translucency cannot share a part; unsupported shader switches report a reason.

These edits work on original PAC parts and replacement parts with their captured
material sidecar. Edits resolve the PAC part's exact material wrapper before its
fallback material label; sharing a texture label does not tie independent parts
together. Parts bound to the same wrapper require matching settings. Glow, translucency
and shader experiment numbers have sliders and editable values. The viewport reuses
loaded textures; only material parameters change. Edits survive Undo/Redo, Finish, Build
Mod and saved drafts (replacement draft version 11 when glow is present).

Material-only output keeps PAC geometry bytes unchanged and patches only selected
material wrappers plus a solid glow DDS if needed. Restore uses the original inputs
rather than attempting to invert an already modified XML.

### Translucency on parts

Select one or more parts, expand **Translucency (experimental)**, set **Thickness**
and **Extinction** (0–1), and click **Apply translucency**. This works on original
PAC parts and imported replacements in an eligible item session at LOD0. There
is no New Item requirement. **Restore material**, Undo and Redo recover the
previous material; Finish and saved drafts retain the choices. Restoring an
imported part keeps its imported materials. Drafts with captured dependencies
can be edited without the archive mounted. A part whose source material is already
`SkinnedMeshTranslucent` starts from its authored thickness and extinction instead
of a preset.

**Source surface** retains authored roughness and metallic textures. **Low-shine
translucent** sets roughness to 0.9 and metallic to 0, keeping absorption unchanged.
The **Roughness** and **Metallic** checkboxes enable independent absolute channel
overrides from 0 to 1. Uncheck a channel to retain its source texture. Higher roughness
softens highlights; lower metallic reduces metallic reflections. These controls
match Create New Item and are retained through Undo/Redo, Finish and saved drafts
(replacement draft version 10 when a surface override is present).

The viewport reuses its prepared textures for absorption and surface changes. Export
changes the selected PAC XML material to `SkinnedMeshTranslucent` with
the two absorption parameters. Explicit surface overrides export a private
`_materialTexture` DDS with roughness in green and metallic in blue, preserving unedited
channels and complete mipmaps. Other parameters, colour, normal and glow paths stay
intact; shared source DDS are never overwritten. Material-only edits keep the PAC bytes
unchanged.

Layered materials without a usable base map use New Item's shared texture preparation,
baking colour and surface maps up to 2048px. Baked dye colours become fixed; missing
declared textures or unusable colour inputs stop the edit before it is committed.
Prepared maps are reused for absorption adjustments. Each model variant bakes from its
own textures; a part name repeated within one variant is reported as ambiguous. Shared
wrappers require the same settings on all their parts; missing sidecars and unmatched
wrappers report an error
before applying. Free Edit meshes without the original PAC binding are outside this
export route. Authored `SkinnedMeshTranslucent` sidecars also supply absorption on
reopening.

Existing renderer packages rebuild once to pick up this interpretation; source DDS
caches remain reusable.

This is an experimental approximation of the game's translucency. As in game, only
the nearest translucent surface shows the scene behind it: glass behind glass, and the
back of a closed glass part, stay hidden. Overlapping glass at the same depth looks
darker in the preview; in game it can flicker. Light scattered inside the glass takes
its base colour, so dense, light-coloured glass turns milky. Refraction distortion and
game lighting are not reproduced. The game's translucent shaders never read their
declared glow inputs: export keeps glow paths, but the part does not glow in game, and
the viewport does not draw it. Verify appearance in game.
Some game reflections may remain even at high roughness and zero metallic. There
is no verified independent reflection-strength control for this path; its declared
refractive-index parameter is ignored in the normal non-depth-thickness path, so
the UI does not expose a misleading refraction slider.

## Opening meshes and preparing sessions

The helper identifies its process and parent before compiling its renderer.
Controls become available after `ready`; a validated child gets a separate,
bounded initialization deadline. This avoids reporting a protocol failure while
the first launch is still compiling shaders. Release packages include the
verified DirectX shader compiler runtime.

Detached mesh metadata uses scalar fast paths, and large numeric JSON arrays
are encoded in bounded blocks. Copies, cancellation, canonical JSON bytes and
exact per-file output remain part of the existing session contract.

From an Item Finder set preview, **Open in Mesh Editor** edits the selected PAC
and draws the other worn files as **Reference pieces**. Their Inspector **View**
checkboxes affect display only. **Switch editable piece** lists the set's files
and uses the existing close/reopen confirmation, including unsaved edits.
Selection, editing, drafts and output still belong to the selected PAC.

**Open set in Mesh Editor** instead opens the worn pieces together for editing.
The Parts list groups them by source file. Each file has a filled row with its `.pac`
name and number of parts, and its own parts are indented below it. Click the name to
select every part of that file, or the arrow to fold them away. **View** changes
display; **Include** controls Build Mod output, independently, for a part or a complete
file. Transform, sculpt, smooth, weight and normal edits can span files. Weight
commands and their colours resolve each file's own bone palette.

A set accepts every command in the **Mesh** menu and **Auto Unwrap** without Free Edit,
as long as the selection stays inside one source file. The menu says so when it does
not. Topology changes, including Loop Cut, split, merge and Geometry Layers paste, are
refused across files.

Each asset retains its captured dependencies, original PAC bytes and stable part
identities. Splits, deletions and reordered parts cannot redirect another file's
output. Build Mod rebuilds each included changed asset through its own exact writer;
unchanged files are omitted. That writer cannot store some new vertices or faces, such
as an extrusion. Only a part it refuses is rebuilt from its own original vertex records
(`mesh_item_set_rebuild.py`), and every other part keeps the exact route. A rebuilt part
uses the edited mesh at every detail level, and the output report names it. A part holds
at most 65,535 vertices. Removed or excluded sections retain the existing
hidden-section representation. Deleting all geometry from a file, changing its rig,
or pasting across file owners is refused. Turn off a file's Include checkbox to
omit it. Hair Tools and replacement import still require opening one PAC separately.

#### Mesh commands on one file

A single .pac, .pam or .pamlod takes every command in the **Mesh** menu under Exact
output (`mesh_single_file_rebuild.py`). The exact writer still comes first. When it
cannot trace a new vertex or face, only that part is rebuilt from its own original
vertex records, as in a set, with the edited mesh at every detail level. The file keeps
its own part list: a part made with Duplicate, Mirror, Create Part or Paste is written
into the game part it came from. A rebuilt part keeps its weights editable, except on
cloth. A part with left-out islands takes no command that adds or removes geometry until
its islands are back.

Build Mod can also delete the same faces from every detail level (experimental) instead
of showing the edited mesh at each. Its notes name the parts that now use the full model
at every distance.

An edited mesh exported as OBJ, DAE, GLB or FBX can come back through Import Replacement
(`mesh_package_return.py`), with the vertices and parts the edit added.

Set drafts retain per-file source hashes, source rig metadata, part ownership and
Include choices; their identity is the sorted list of source hashes. Existing
single-PAC and Morph & Refit drafts retain their formats. Loading an oversized set
keeps the selected file and the greatest number of other files that fit the measured
512 MiB geometry/texture and 768 MiB session limits, reserving the manifest's bounded
space. The remaining files are named as references with reduced geometry and no
textures. If the selected file and those references cannot fit, opening is refused.
These are source and owned-fixture checks; set output has not been checked in game.

Each file gets its own prepared dependency snapshot before launch. The Rust
preparation worker loads reference geometry and materials with the same bounded
source loader as Archive Refit, then copies immutable payloads into the owned
session. References are separate from both the authoritative and shadow mesh;
only the renderer's draw snapshot combines them. They cannot be selected or
submitted as editor state, and do not contribute archive output authority.
Cancellation, catalogue replacement, close and shutdown discard stale work.

PAC readers distinguish the declared LOD count from the reserved geometry slots.
A three-LOD game model can retain LOD0 in slot 4, with its lowest slot empty.
Reading, cloth-record inspection and supported rebuilds retain that arrangement.
Position edits that expand the bounds preserve lower-LOD positions and packed skin
records within the existing quantization limits; other output restrictions still apply.

The resident editor defers hidden Qt compatibility panels until an explicit widget
or action lookup needs them. Output controls keep their identity, and the latest
panel state and fonts are replayed when the panels are constructed. Embedded
replacement controls retain their existing construction path. Initial authoring
packages read the worker-owned shadow directly; authoritative, editable shadow
and immutable base geometry remain separate.

PAC opening covers archive bytes, appearance and skeleton, material context, the
isolated authoring package, and the Rust host. Preparation reports geometry, material,
texture and final validation stages. Load failures replace the loading overlay with the
error and a Retry action for the same archive entry or local file, preserving draft
selection. Close cancels the load and rejects late results. A replacement request waits
for retiring loaders and Rust workers, retaining only the latest requested file.
Unpublished sessions and failed preparation folders are disposed.

Sparse preview batches retain their original PAC part indices, and repeated layer
parameter tables share snapshot storage without losing owners or relaxing the depth and
size bounds. Texture composition skips inactive normal mask pixels while retaining the
original output bytes.

### Prepared textures and material context

**Open Mesh** can lease the prepared texture package and its matching material
context while Archive Browser is hidden. It does not wait for the archive
viewport to render the package; stale requests and mismatched entries are rejected.
Once the editor owns the texture lease, clearing Archive Preview retires its pending
texture acknowledgement. Each subsequent PAC starts its own request through either
**Open in Mesh Editor** or the preview's editor button, including after closing a
session before the archive viewport rendered its textures.

Unedited parts with a verified Preview Core material source carry their native
layer graph into the authoring package. The Rust renderer uses the same GPU
composition as Browse Archives, with CPU composition for unsupported materials
or adapters. File, original section, material and texture ownership are checked;
geometry edits retain these bindings, while changed or imported materials use
the existing authoring compositor. Painted alpha retains its dedicated channel.
Material updates and Undo replace or restore the graph with their owned texture
state. Layer DDS files count against the existing set/session budgets. Sources
in an editable set resolve a separate native graph for each original PAC before
budgeting, even when the browser's combined package is not reused. Resolution
runs on the cancellable preparation worker and retains each source's DDS lease.
This keeps additional pieces' authored dye and layer settings intact. Sources
without a native graph and view-only reference packages retain their baked path.
Create New Item's ParsedMesh preview shares this rule. Material Authority,
Fast preview, Exact and exported material output retain their existing meanings.

Viewport's **Shadows** and **Ambient occlusion** start enabled in Textured and
Game Outdoor. **Studio (fixed lights)** keeps the key/fill/rim lighting fixed as
the camera orbits; the default preset remains Neutral studio. Icon captures keep
self-shadowing with transparent background pixels. These controls affect preview
presentation, not exported game materials or verified game appearance.

Large command responses, including dense jiggle data returned after part selection,
use an atomic session-owned file with verified size and SHA-256. The control pipe
keeps its 256 KiB limit; referenced response state is bounded to 16 MiB.

The archive session loader retains the exact PAC XML under `modelproperty`, the PBD
catalogue and referenced profile documents with archive identities and content hashes.
This also runs when archive textures are already prepared. Physics bindings keep their
part names, variants and explicit empty assignments, including inherited empty
assignments. The editing context owns these immutable sources; ordinary preview models
and their serialized form stay unchanged. Cancellation, stale load results and closing
the session release the context. Missing or ambiguous paths remain unresolved, and
same-name files elsewhere are not used.

The active game variant is not inferred. These captured sources support explicit profile
selection for cloth preview and reversible companion-file output through the [Authored
physics profiles](#authored-physics-profiles) workflow below.

## Tools, options strip and panels

The tools are one column of icons on the left. Select stands first, then the tools
that move the selection (Move, Rotate, Scale), the ones that shape the mesh (Grab, Bend,
Smooth, Inflate, Pinch), Cloth and Jiggle, Rig & Weights, and Morph & Refit. Tools of a
kind are joined. Hover an icon for its name and shortcut, or click the arrow at the top
of the rail to show the names beside the icons; the choice is remembered. In a short
window the icons get smaller before the rail scrolls.

Click a tool to use it. Click it again, or press Escape, to return to **Orbit**, where a
drag in the view turns the model.

The strip under the top bar names the active tool and holds its options: what Select
picks and how, the distances, angles or factors of Move, Rotate and Scale with their
**Apply** button, and the size, strength, falloff and symmetry of a brush. Options that
do not fit as buttons become lists, and in a narrow window the strip takes a second
line. It says why a tool is unavailable, for instance while another command runs. The
strip is there for every tool, so the view does not jump when you change tools.

Cloth, Jiggle, Rig & Weights and Morph & Refit have more settings than fit in a line.
They open in one panel beside the rail, with a close button in its header. While they
work on the selection, the strip keeps the selection options at hand. Drag the edge
of the panel to change its width. The other tools leave that room to the view.

Cloth, Jiggle and Rig & Weights are columns of cards. Click a card's heading to fold or
open it; the less used ones start closed. What a card is about stands at the right of its
heading, for example the number of parts, or the number of vertices that need a look in
**Check weights**. Hover the heading for an explanation. When the open mesh cannot use a
tool, such as Cloth for a set, a note at the top of the panel gives the reason once and
the cards it closes are grey. A single grey card has its reason in its tooltip.

In code these are `CdmwPanelCard` (`section_header.rs`) and `cdmw_panel_tools`
(`menu_layout.rs`), which draws commands the way the menus do. A new command needs an
icon in `tool_icons.rs`, and explanations belong in tooltips, not between the controls.

The arrow beside the **Inspector** hides or shows it, also while an operation is busy.
These controls work in Classic, Compact, and detached Mesh Editor windows. Hair mode has
its own tools in the Inspector, so the rail and the strip make room for them.
Hair Tools and Close share a compact row above the editor. Close retains its
unsaved-changes confirmation; the embedded workspace fills the remaining height
without a separate Close row or outer padding below the viewport.

### Top bar menus

Commands and settings that are not viewport tools are in the top bar's menus:

| Menu | Holds |
| --- | --- |
| **Select** | selection commands, such as Select All, Clear, Invert, Grow and Shrink |
| **Mesh** | topology, cleanup and normals commands with their numbers |
| **UV** | UV commands and seams |
| **View** | framing, fixed views and 15° turns, display mode, overlays, viewport shading, ground, and **Keyboard Shortcuts...** |
| **Blender** | the [Blender Bridge](#blender-bridge) |
| **Output** | **Exact** / **Free Edit**, the route status, the Free Edit package folder, exports and **Open Package in CDMW...** |

A menu shows everything it holds at once under its own title bar. Each section is a
card, and its commands are buttons with an icon that join into captioned groups. All
of it is drawn in the colours of the application's theme. The cards wrap to the window,
and the menu scrolls only when the window is too small. Clicking outside or pressing
Escape closes it; a click outside does nothing else. The pin in its title bar keeps it open while you work in the
viewport. A command closes an unpinned menu, except the steps that are usually
repeated. Only one unpinned menu is open at a time.

**Output** stays available in a read-only session, where choosing a route is the next
step. Its button, such as **Output: Exact**, always shows the current route. Hair Tools
keeps only the Select and View menus.

Changing tools and hiding panels preserves panel widths and open sections, tool
settings, mesh selection, history, and output inclusion.
The app navigation has a separate arrow button that remains visible when its
navigation is hidden.

## Hair creation

Open **Hair Tools (Experimental)** above the viewport and choose Kliff, Damiane
or Oongka. **Edit hairstyle** opens the gallery by default and preselects the
active compatible hairstyle. **Create hairstyle** opens a blank scalp with
**Draw hair** selected. Drag from the scalp to shape a lock. To use your own
mesh, open **Setup** and choose **Import custom hair mesh…**.

**Start** stays disabled until the catalogue and donor checks finish. You can
browse choices without replacing the scene. The Finder uses the same dialog.
Check the result in game before publishing a new hairstyle.

Setup, loading, and catalogue errors use a compact form with one action row; Edit
expands for the hairstyle gallery once the catalogue is available. Mounted barber
documents using `Hair` and older/modded documents using `hairShape` are both supported
without changing their slot names or existing choices.

### Character references and hairstyle catalogue

Mounted appearance and customization documents supply the head, facial details, scalp,
neck and shoulders. References share one skeleton pose: the body's authored transforms
with the head's explicit PABC bone overrides applied to both the face and skull. Bones
absent from the head PABC retain the body's neck and shoulder adjustments. Each PAC
keeps its own skin palette, including separate eye references. Face and body then use
the same skin-weighted head scale around the shared head joint. Applying the two PABCs
independently separates their matching jaw and temple edges. The complete upper body
surface supplies the temples and sides of the skull before the face seam is joined.
The common character scale cancels in the donor's authoring coordinates. Oongka uses his `5_pom`
references even though his registered hair belongs to `1_phm`. The clean, untextured
mannequin uses the head's fitted eye-cover surfaces as smooth eyes, excluding separate
shader-dependent iris/lens meshes, lashes and brows. Heads without fitted covers retain
their separate eye reference.

Reference loading parses fitting geometry and authored transforms directly, without
opening editable sessions or decoding DDS. Eyes follow the head but remain outside the
scalp planting and collision surface. **Advanced > Show character bust** only controls
reference visibility. It can be turned off before any hair is created; the empty
viewport remains usable, and turning it back on restores the reference without changing
the hairstyle. Compatible single-mesh PAC registrations at LOD0 are supported, including
registered variants without a `_player` suffix.

Entries with multiple PAC references, additional LODs, unsupported layouts or incomplete
dependencies explain their restriction before Start. Unavailable choices remain
selectable for preview and for reading the exact reason, while Start stays disabled.
Styles with a separate tail mesh require multiple PACs and cannot currently be edited
together in Hair Tools. Ordinary hair PACs retain the general mesh tools.

The hairstyle chooser shows each registered mesh once, keeps the first slot's
number and icon, and searches both that number and the asset name. It loads 24
choices per page with at most four detail requests in flight. Opening a hairstyle
from Finder starts on its page. Mounted barber DDS icons supply the grid images;
missing or unreadable icons use the existing rendered thumbnails. The selected
style still gets its full 3D preview. Page changes cancel obsolete icon and
compatibility work, and unavailable styles keep their explanation.
Mouse and keyboard selections stay selected while other compatibility checks
finish. Start waits for the selected hairstyle's own check.

### Starting an isolated replacement

Start prepares a complete replacement in isolation before the existing unsaved
work confirmation and scene switch. Cancellation and failed preparation preserve
the current scene; **Retry loading choices** restarts preparation. In Create
mode, the compact setup dialog keeps **Keep donor scalp cap** enabled by default
(preserving `*_Hair_Base_*` / scalp submeshes as rigid existing locks while
clearing donor card sections) and offers **Choose donor material & textures...**
to expand the gallery and pick which donor hairstyle supplies the material and
strand atlas. Use **Draw hair** to add locks by hand. **Start empty**
clears the current Create session in one undoable edit without reopening the archive.
Repeated Create requests bypass isolation when donor-material and scalp-cap choices match
the open session. Under **Setup**, **Import custom hair mesh…** converts the
hair session into an Import Replacement flow for GLB/FBX/OBJ meshes (cancelling
or failing import leaves the active hair authoring state untouched).

### Selection and grooming

Select a visible lock and use **Move** to drag it. Ctrl-click toggles selection; drag
empty space for a marquee. **Move reach** sets how much of the lock follows the grabbed
point, with a smooth falloff and fixed roots. **Draw hair** offers **Freehand**,
**Straight**, **Arc** and **Circle**. Drag the endpoints of a line or arc, or the
diameter of a circle. **Bend** adjusts an arc's direction and depth; **Stroke
smoothing** reduces freehand jitter without trailing behind the pointer. It uses the
same physical smoothing distance at different mouse sampling rates. Slow, small pointer
movements accumulate into a continuous stroke instead of repeatedly being discarded.

**Draw width** and **Draw cards** set the width and follower count before a stroke.
They affect new locks; **Appearance > Apply to selected locks** changes existing ones.
Narrower locks reduce both card width and follower spread. Use fewer cards for flatter
locks and more for volume, with several smaller strokes to control the silhouette.

Drawn cards follow smooth curves with up to three sections per guide segment and
continuous shading through bends, including during grooming and motion. Extra card
detail does not add physics points and stays within the existing vertex budget. Older
drawn hair gains this detail on its next grooming edit or geometry rebuild; imported
hair keeps its original topology. Drafts and output retain the refined geometry.

#### Scalp following and shape tools

**Follow scalp** starts enabled for Freehand; the shape tools start in the view
plane. Toggle it to choose surface following, or hold **Ctrl** temporarily to draw
away from the scalp. Contacts remain active in either mode, including card width.
Cards start narrow and follow the scalp before widening into the lock. Long
strokes retain evenly spaced guides; cached scalp data keeps live preview work
local to the active locks. Older strokes with a baked-in straight root retain
their saved shape and need redrawing.

#### Erasing and cutting

**Erase** removes only brushed, visible triangles from imported hair by default, so a
connected scalp section is not deleted from one small hit at the neck. Its boundary
follows the source triangles. Drawn locks still erase as a whole. Enable **Whole locks**
to remove complete connected sections; Delete removes the selected locks. Hidden faces
stay protected, Escape cancels the stroke, and a completed erase is one Undo step.
**Cut** trims every visible lock inside the brush at the point nearest the brush centre.
Click for one cut or drag across several locks; the completed stroke is one Undo step.
**Lengthen** extends the tips of every brushed lock without moving roots, spreading the
extension gradually through the tail instead of stretching one final segment. **Smooth**
rounds jagged bends while keeping both the root and tip in place. **Curl** wraps around
each lock's direction. Grooming falloff follows distance along the lock, so closely
spaced root points do not introduce abrupt changes. Comb, Smooth,
Curl and Clump also affect every visible lock inside the brush, even when another lock
is selected. **Move** continues to act on selected locks. Grooming works with hair drawn
with **Follow scalp** either on or off.

Short and thin locks anywhere inside the brush circle can be groomed, including between
pointer events during fast strokes. Entering another lock does not reset the strength
already applied to covered locks. The character reference and nearer hair still block
edits to hidden locks. **Physics** paints regions
along locks with **Static** or **Physical**. Blue marks fixed rows and orange marks
moving rows. Roots always remain fixed. The brush affects visible hair without needing a
selection, even when other locks are selected. Enable **Selected locks only** to
restrict painting to the selection; with that option enabled, an empty selection paints
nothing. The brush uses explicit symmetry pairs.

Paint is retained in drafts and Undo/Redo and follows cuts and grooming. Static rows and
their follower cards stay attached to the head during preview. Output disables retained
PAC cloth bindings at static rows, including lower LODs through nearest-vertex transfer
from LOD0. Physical restores the template's cloth bindings on rebuild; it does not
create a game physics rig or change skeletal weights. Original sections need grooming
roots before painting. Appearance controls width and generated follower cards. Symmetry
uses explicit pairs created while drawing. Escape cancels a stroke;

Ctrl-Z/Ctrl-Y undo or redo one completed action; these, Delete and the hair tools are
rebindable shortcuts. Alt-drag orbits, Shift-drag pans, and the wheel zooms.

### Existing hair and source preservation

Existing hair retains its original geometry, UVs, skinning and material sections.
Sections without editor guides are not broken: unchanged sections can be exported
without preparation. To groom them or preview their motion, expand preparation, select a
group or visible locks, choose **Set root / group selected sections**, then click the
scalp. This explicitly combines selected sections sharing a material. Changed sections
without valid guides remain blocked. Mark rigid scalp pieces as rigid.

Preparation controls remain available after every section has been assigned, so roots
and rigid attachments can be corrected without resetting the hairstyle. **Draw hair**
works in both Create and Edit hairstyles (drawing appends new locks
with `-1` vertex provenance and transferred weights while preserving exact donor
weights, offsets, triangles and UVs on surviving original vertices). Multi-section
donors expose **Target section**, and **Strand card** (filtering out negative-U
atlas outliers) selects which donor card strip new strokes or selected drawn
locks use. Existing locks support grooming, cutting and deletion once bound.

### Setup and references

Setup contains the readable hairstyle name and **Change references**. Alternatives
show compatible heads or base bodies, filtered in the resident catalogue before
pagination. There is no fallback to an unrestricted archive list. Changed heads
invalidate bindings until explicit rebinding. Setup, Appearance and Advanced are
collapsed; unrelated topology, rigging and UV controls stay hidden in Hair mode.
Switching choices cancels the previous preparation; its late results and errors
cannot replace the current selection. Failed reference choices remain retryable.
Cancelled reference loads release their unpublished assets.

### Motion preview

**Play** becomes available when roots, geometry ownership and required textures are
ready. **Head and shoulders** is the default test; Turn, Nod, Body sway and Wind are
also available. Existing sections spanning too far from their guide cannot simulate
safely: assign roots to smaller selections, or mark scalp sections rigid. Static editing
remains available. The Rust XPBD solver drives the rendered cards and uses matching
reference/root/collision transforms. Cached scalp-surface contacts check guide segments
and card width.

New reference setups retain the complete body surface for shoulder, chest and back
contacts, independently of bust visibility; the neck uses the same blended pose for
rendering and collisions. Older drafts use their saved bust until **Change references**
loads the full body. Local contact searches avoid scanning distant surfaces during soft
motion. Head contacts use the actual scalp surface, so starting Play does not push
fitted hair outward to the head's larger bounding capsule.

A rest-shape force preserves the groom while allowing softer tip movement; adjust
**Shape softness** to change it. This is an editor preview, not a simulation of the
donor's in-game rig or physics. A stroke pauses playback and resumes from the edited
rest shape at the current pose. Reset is deterministic. Simulation frames never modify
drafts, output or history. **Use settled shape** explicitly accepts the
neutral-coordinate result as one undoable edit after motion has played. Losing focus or
resizing cancels an unfinished stroke and clears its busy state.

While a topology edit is finishing, another click reports that preparation is still
running; completed edits remain ordered and bounded.

### Texture editing

**Appearance > Background color** changes the viewport backdrop. **Hair color > Apply
hair color** recolors all base-color maps in one undoable edit. Each tint starts
from the latest imported map for that slot or the original DDS when no import
exists. Repeated changes preserve strand shading and can recover from black.
The preview and mod payload update together. Recoloring retains the DDS headers, compression, dimensions and
authored mip levels. BC2/BC3 transparency blocks stay byte-for-byte identical; other
supported formats pass the original alpha through DDS encoding. Flow, normal and
surface-response maps are retained.
Unknown or conflicting color slots require explicit editing in Texture Editor.

**Texture to edit** selects one DDS for editing, not the only texture used by the hair.
All DDS files referenced by the donor material remain bound and travel with the output.
The selected file shows its authored slot and missing-file status. Numeric names such
as `0003`, and suffixes such as `_f` or `_sp`, do not by themselves define a material
role; the material's parameter binding is authoritative.

**Open in Texture Editor** and **Apply edited DDS** retain the template's verified
material slots, dimensions, compression and mip counts. Edits follow the selected
texture's identity; separate DDS bindings remain independent even when their bytes
match. Repeated edits and Undo preserve the same preview and export bindings.
Missing required DDS files block game-ready validation. Guides are an optional
overlay. **Convert to ordinary
mesh** is an explicit undoable action under Advanced. Once the host accepts the
conversion, Undo and Finish are available without waiting for another edit.

### 3D PBR Paint layers (experimental)

Choose resolution before starting a new stack. Restored layers keep their
original resolution. With the brush active, **Undo Paint** and **Redo Paint**
follow the paint stack. Finish or cancel a 3D or UV stroke before changing
history. Changing part or paint mode closes the previous stack, including
when the new destination cannot be opened.

The helper paints a part's non-destructive layer stack (`cdmw_texel`, `cdmw_paint`)
and keeps it in its session folder, which `mesh_rust_authoring._validate_owned_session_tree`
and the helper's initial-file guard accept only with the names it writes:

- `pbr_paint_edit/edit-<key>.json`: schema `cdmw_pbr_paint_part_edit_v1`. It holds the
  part's identity (LOD, part, paint mode, mask channel, resolution, UV direction, UV
  layout hash, the SHA-256 of each base channel's pixels) and the layer stack
  (`cdmw_pbr_paint_layers_v1`: settings, masks, and the tiles each image allocated).
  `<key>` is `l<lod>-p<part>-<mode>[-c<channel>]`.
- `pbr_paint_edit/tiles/<sha256>.t16`: one LZ4-compressed 64x64 tile of 16-bit pixels,
  named by the SHA-256 of its pixels. Tiles no stroke allocated are not written.
- `pbr_paint_cache/<key>-<mesh>.bkm`: the baked AO, Curvature, World Normal and Position
  maps for that part's geometry and bake settings.
- `pbr_paint_apply/r<n>_<name>.png`: Apply to Mesh's hand-off files.

A save runs on a worker after the layers stop changing (`SAVE_DELAY`, 600 ms) and on
End, a part switch or a new start: new tiles first, then the part file by an atomic
rename, then tiles no part names are removed. The helper then sends
`pbr_paint_edit_saved`. `PbrPaintEditKeeper` (`pbr_paint_edit_keeping.py`) copies the
folder into the document's draft with `mesh_pbr_paint_edit.keep_session_edit`, the cache
into the draft's `.cdmw-local/pbr_paint_cache/`, and touches the draft manifest so crash
recovery offers a draft whose only change was paint. Before the first Finish there is no
draft: the Texture Editor panel says the layers are not kept yet, and
`end_edit_prompt.has_pending_edit` asks before closing. When the editor of a reopened
draft is ready, `seed` gives the new session folder the draft's parts (never over a part
the session already saved) and cache.

`start_pbr_paint_session` restores a kept part when its identity matches. It adopts the
kept resolution and refuses another part or mode, a flipped UV direction, or changed base
pixels (`RestoreRefusal`). Changed base pixels cover a mask texture that already holds
the paint through the draft's texture edits, so the layers are not painted twice. A
refused edit stays on disk until the user paints that part again. A changed UV layout
restores the layers with a warning. Smart masks that need the baked maps install them
from the cache, or bake again when it is missing.

The draft's `pbr_paint_edit/` is the `pbr_paint_edit` component: relative POSIX paths,
`component.json` as its index, ready for a `.cdmwproj` project. `.cdmw-local/` is
machine-local and regenerable; `_copy_draft` (Duplicate, built-mod freezes) skips it,
and `portable_component_files` never lists it. The UV G-buffer is rebuilt from the mesh
at every session start and is not kept. `pbr_paint_edit_hooks` exposes the component
and the baked Plain PBR texture files by role, for the Blender Bridge to
attach to; nothing there sends or converts anything.

The AI tools `mesh_pbr_paint_state`, `mesh_pbr_paint_layers` and `mesh_uv_overlap`
(`cdmw/mcp/mesh_pbr_paint_tools.py`) read this state and never paint, bake or save.

Tests: `tests/test_mesh_pbr_paint_edit.py` (with the helper-written fixture in
`tests/fixtures/pbr_paint_edit_session`), `tests/test_mcp_pbr_paint_tools.py`, and the
helper's `cdmw_pbr_paint_persist` and `cdmw_pbr_paint` tests.

### Drafts and geometry ownership

Hair state v2 records stable locks, geometry ownership and retained source vertices.
Drafts use `mesh_layer_project_v5`/`mesh_layer_generation_v5`, with reads of v1-4.
Legacy generated bindings recover lock ownership without regenerating geometry; legacy
existing hair needs explicit preparation for grooming or motion. Hair, geometry,
materials and output inclusion are saved atomically. The helper advertises
`hair_authoring_v2`. Small grooming updates publish only changed positions and authored
normals; unchanged UVs, materials and skin records remain resident. Each completed
action keeps its own Undo step. Pending Undo/Redo and Finish wait for ordered
publication.

Parts, action history, guides/roots and collision overlays remain available in collapsed
panels; visibility never removes hair from the exported result. Hair section names and
texture choices shorten to fit the Inspector, with full names on hover. Texture and
movement selectors place their labels above the choice so larger fonts keep the
surrounding controls clickable. Drawing and rebuilding populated sections preserve their
**Include in Mod** setting. The first hair drawn into an empty section starts included.
Incremental candidates reuse immutable references; acknowledgements preserve the camera,
selection and newer local edits.

Finish drains pending actions first. Acknowledgements read the validated revision
without decoding the complete hair document again.

### Package output

Build Mod offers **Add New Barber Hairstyle (DMM Additive)** (default, emitting
DMM `CDMW items - shops and groups.json` operations for `partprefabtable.pappt`
and `.xml.patch` patches for `meshparam_example_*.xml`), **Replace Existing
Hairstyle (DMM Loose Mod)** (writing normalized PAC and DDS overlays at the
donor's original archive paths), and **Add New Barber Hairstyle (Full Tables
Archive)** as a compatible fallback. Users can customize the generated asset stem, supply an
optional custom barber icon (PNG/JPG/WEBP/BMP/DDS transcoded to match the
character's donor icon DDS layout), and send directly to `DMM\mods\<ModName>`.
Clean mod roots place internal authoring/history data under `meta/cdmw-history/`
with `generator` set to `"Crimson Desert Mod Workbench"`, normalize PartialDDS
sizes for DMM loading, and register Hair Tools builds in Drafts & Mods saved
work alongside overlay-mounted DMM/legacy archive sources.

Packages retain the additional-choice contract, automatically allocate distinct internal
identities and use the readable name in their manifest. Existing barber slots, including
mod-added duplicates, remain byte-for-byte unchanged; the new choice inherits the first
matching donor slot's settings and icon (or the custom icon when provided). Retained PAC
vertices preserve their original skeletal and cloth-guide records when reshaped, cut,
mixed with drawn locks in Hybrid Mode, or deleted. Generated geometry transfers skinning
from an immutable original PAC donor matched by stable part identity, including after
consecutive Draw strokes, Undo/Redo and reopening.

Generated vertices needing five or six bone weights use ordinary skin records;
compatible cloth bindings remain intact. The 40-byte PAC layout guard remains in force.
Drafts can be reopened and saved repeatedly without losing part identities (including
newly started drafts from `prepare_hair_editor_session`). Barber packaging compares
the donor and rebuilt part and material layout at every stored LOD. Newly drawn
and imported strands stay static. Conversion retains donor cloth and painted pins
while the vertex mapping is intact. Further topology changes can make a mixed
section static. Installed archives stay read-only. In-game barber
selection, additive/loose loading, custom icons, save/load, headgear and motion
remain unverified and not tested in game.

## Tattoos

**Tattoos (Experimental)** above the viewport opens the body or face of Kliff, Damiane
or Oongka with the tool on. Any other body or head opened from Browse Archives has the
**Tattoos** tab below the Parts list too. Only LOD 0 is used.

A body in the game is several parts, each with its own texture coordinates, so a picture
painted on one part stops at the shoulder, neck or wrist. The game draws a body tattoo
through a second set of coordinates that all skin parts share: the neck, hands and feet
lie in the corners of the body's sheet. The tool places designs in 3D and draws every
piece into that sheet, so they continue across those seams and the ankles.

While the tool is on, the body is shown the way round the game shows it. The rest of the
Mesh Editor shows models mirrored against the game, so writing would read backwards there.

1. **Add Design…** takes a PNG or DDS. A see-through background works best; **White is
   see-through** turns a drawing or scan on white paper into ink.
2. Press **Place on Body** and click the skin. Drag to move, Ctrl+Drag to resize and
   Shift+Drag to turn, or type the numbers. **Mirror** also puts the tattoo on the other arm or
   leg, **Wrap around the limb** lays it around like a sleeve, and **Fit Once Around** makes
   its two ends meet. **Hide Arms** takes both arms out of the view, so the ribs and hips
   behind them can be seen and clicked.
3. **Build Tattoo Mod…** hands the sheet to CDMW, which asks which barbershop tattoo to
   replace. The texture is written with that tattoo's size, format and mip count. The
   chooser says when men and women share a tattoo. Its barbershop picture can be changed too.

A design stays on the part of the body it lies on. However large it is, it leaves out skin
that is only close by, such as the hip behind a forearm: ink goes where the way along the
skin from the design's middle is not much longer than on the design itself
(`cdmw_tattoo_surface.rs`). Turn off **Stay on this body part** to cover all skin within its
reach.

**Hide Arms** changes only the view. The tattoos on the arms stay in the sheet, and the arms
come back when the tool is closed. Each arm is cut off straight across just below the armpit
(`cdmw_tattoo/arms.rs`).

In game, pick the replaced tattoo at the barber. Its colour, strength, place and size are
set there. Everyone who wears that tattoo gets the new design.

**Start From a Sheet…** puts a finished tattoo texture under the placed designs. **Save
Tattoo Project…** keeps every design movable in one `.cdmwtattoo` file. CDMW also keeps
the tattoos of each body in the `tattoos` folder of the workspace and brings them back the
next time that body is opened. Undo and Redo step through the tattoos while the tool is on.

Limits:

- No tattoo mod has been tested in game. The tool replaces existing tattoos; it does not
  add new entries to the barbershop.
- **Keep picture colours** writes the design's own colours. The game's sheets hold one ink
  colour and the barbershop colours it, so what the game does with other colours is unknown.
- Hands and neck have fewer pixels in the sheet than the torso, so fine lines look softer there.
- The layout belongs to the game's own body. After vertices are added or removed the tool
  stays off until that edit is undone.

The session folder holds `tattoo/layout.bin` (the shared coordinates per part, from
`cdmw/services/mesh_tattoo_layout.py`), `project.json`, `sheet-N.png`, `icon-N.png` and
`design-N.png`. The helper sends `tattoo_state` and `tattoo_export`;
`cdmw/ui/mesh_editor/tattoo_flow.py` answers them.

### Tattoos made by an AI connection (experimental)

| Tool | What it does |
| --- | --- |
| `mesh_tattoo_open` | Opens a character's body or face with the tool on. |
| `mesh_tattoo_draw` | Draws a design from SVG and brush strokes (`mesh_tattoo_design.py`), or draws an earlier one again. |
| `mesh_tattoo_import` | Makes a design from a PNG, JPEG, WebP, BMP, TIFF, GIF, TGA, PSD, DDS or SVG, also from a photo of a drawing or of a tattoo on skin (`mesh_tattoo_picture.py`). A finished tattoo texture from a mod's folder or `.zip`, or from the game, goes under the placed designs. |
| `mesh_tattoo_spots` | Lists the 52 places on a body and 16 on a face that have a name, such as `left_forearm`. |
| `mesh_tattoo` | Places, moves, copies, reorders and changes tattoos; hides and shows the arms; undo, projects and the finished sheet. |
| `mesh_tattoo_view` | Turns the view to a tattoo or place and returns its picture; also a design or the flat sheet. |
| `mesh_tattoo_targets`, `mesh_tattoo_export` | List the game's tattoos and build the mod. |

The named places are positions in the tattoo sheet, which all bodies share, so a name means
the same place on each character (`cdmw_tattoo/spots.rs`). A design made here is in the panel
at once, and the user can go on with it by hand. Tattoos painted into a body's own skin
texture cannot be moved over as a whole; a single motif can be cropped out of such a picture.
AVIF and HEIC pictures are not read.

## Replacement workflow

Open an archive mesh, choose **Import Replacement…**, and select **Entire Mesh**
or **Selected Parts**. OBJ, DAE, glTF and GLB use the retained import pipeline.
Review the source-to-target mapping before **Apply Replacement**. Selected-part
replacement preserves every untouched part and its material binding, including
the original PAC vertex and index records at every LOD. Multiple
source parts can map to a target with original materials; imported-material mode
requires one source material part per target.

The import panel names the replacement scope and labels each mapping as **Imported
part** and **Replaces game part**. Entire Mesh includes all original parts; originals
without a mapped import are excluded from output. Selected Parts keeps originals
outside that scope unchanged and excludes unmapped parts within it. The mapping
dropdowns choose destinations for imported geometry.

### New parts

**New part** at the top of the **Import** tab keeps every game part and adds the imported
model beside them, one new part per imported part, each with a material of its own. The
**Parts** card then asks which game part each new part starts as a copy of; several can
start from the same one. That part gives the bone and cloth settings, the shader and, with
**Original**, the material. **Game item** and **From file** work as they do for Replace.

A PAC lists its parts in the metadata: a u16 count and one record per part, whose length
depends on the LODs that part stores. `cdmw/modding/pac_part_extension.py` writes the copy
as the last record and as the last vertices and indices of every LOD, and adds a material
wrapper to every colour variant of the `.pac_xml` in the same order. The records,
vertices and indices already in the file keep their bytes. The import then replaces the copy through the normal writers
(`cdmw/services/mesh_new_parts.py`), so a new part has its full mesh at every LOD.

The session's source bytes and base mesh hold the new parts for as long as
`MeshReplacementState.part_extension` is set, and `use_replacement_state` moves them
together, in Undo and in a reopened draft too (replacement draft version 22).
`archive_source` gives the game file's own bytes. The captured `.pac_xml` holds the new
wrappers, so read that one, not the archive's (`material_file_reader` for 3D PBR Paint).
New parts need a PAC outside Hair Tools, its `.pac_xml` and at most 64 parts in total;
shipped files go up to 69. New parts are experimental and have not been tested in game.

### Adding to a part and combining parts

Two more ways put something new in a model without removing anything, and keep its number
of parts (`cdmw/services/mesh_part_joining.py`):

- **Add** at the top of the **Import** tab keeps what the target part has. The
  imported model joins it and uses its material, so no material is asked for and the
  model's UVs must fit that part's textures. Several imported parts can join one part.
- **Combine…** below the **Parts** list, shown when two or more parts are selected,
  moves the others into the part you choose. That part keeps its material and options,
  so combine parts that share a texture. The others become empty, are left out of the
  mod and can take another import with a material of its own.

Both work on PAC models outside Hair Tools and are one History step each. The part that
stays keeps its cloth bindings at every LOD; what joins it follows the bones only
(`ReplacementPart.kept_vertices`, replacement draft version 21). A part that moves with
cloth has to be the one that stays, a part with new cloth guides needs its cloth
restored first, and a part left out of the mod is refused. A joined part uses its full
mesh at every LOD, like an imported one. **Fit to Original** skips joined parts;
**Reset Placement** restores them. Combined parts worked in game with one armor (a cloth
part kept, two parts freed and imported over); **Add** has not been checked in game.

**Import Replacement** requires an original game PAC, PAM or PAMLOD target at LOD0.
**Free Edit** creates a new OBJ package for geometry editing; OBJ does not retain a
rig or skin weights. An eligible original mesh can return to **Exact** under
**Output**. For an external import, open its game target from Archive Browser in
Mesh Editor first. The disabled replacement control shows this guidance directly.
Switching output workflows is explicit and does not apply a replacement by itself.

Mapping rows stay within the Inspector width; hover a shortened source or target
name to read it in full. Apply and Cancel wrap when the panel is narrow.

OBJ face regions with different materials appear as separate source parts even
when they belong to the same object. Material assignments continue across OBJ
object/group boundaries until the file specifies another material.

### Cloth of a replaced part

**Transfer original cloth bindings** gives an imported model the cloth bindings of the PAC
part it replaces. Every stored LOD is read from the original's own surface at that LOD: a
vertex that did not move keeps its binding, any other takes it from the nearest point. The
guide mesh itself does not change.

The option starts on when CDMW recognizes every replaced cloth part as an edited copy.
It checks for the same vertex count and shared triangle corners, or a match for at least half
of the sampled vertex positions. Check the box yourself if you changed the topology
and moved most of the vertices. When the option is off, the panel warns that the
replacement will only follow the bones. Returns from Blender always transfer cloth.

A model without a rig, such as an OBJ, takes its weights from the original's surface.
Each cloth vertex keeps the four strongest bones its record can hold. Cloth transfer
never trims imported weights. If the geometry or weights are incompatible, Apply stops
and explains why. The pending import stays open. The experimental MCP tool
`mesh.replacement_apply` offers the same option through `preserve_cloth`.

### Coordinates and source validation

Unskinned imports preserve decoded coordinates: no automatic scaling, alignment or
centering. Scale starts at 1, rotation and translation at 0. Use the existing
transform tools for placement. **Fit to Original** explicitly fits the imported
parts; **Reset Placement** restores their imported positions and normals. Both
restore the imported normal orientation and invalidate outdated tangents, and
both are undoable.
New Item fitting defaults are unchanged.

Replacement and geometry updates refresh the camera clipping range without moving
the camera, so larger or offset imports are not sliced by the original asset's far plane.

Source positions, UVs, normals and tangents must contain finite values within
the supported float range. Invalid values stop import before automatic UV
generation or preview conversion, preserving the current edit for a valid retry.
OBJ faces must also reference existing vertices, UVs and normals. Invalid indices
stop import instead of substituting geometry or regenerating authored channels.

### Imported GLB skin weights

Skinned GLB/glTF replacements retain their authored influences when the original
PAC target has a resolved matching skeleton and bone palette. Used joint names
must each match one target palette entry. Matching known joints must retain their
hierarchy and prove a common conversion into the target's bind space. Blender
armatures with different local bone axes are supported when their noncollinear
rest-joint positions prove one rotation, positive uniform scale and translation.
Coincident or collinear joints cannot establish this alternative conversion.
Import uses bind geometry rather than baking the current pose. Unused foreign
joints do not require palette entries; unused matching game joints still take part
in the compatibility check.

Authored weights survive replacement, texture UV seam splits and vertex reordering,
Undo/Redo and PAC output. PAC stores byte weights, so export includes its normal
quantization. The authored mapper refuses more than six influences per vertex,
incompatible bind frames, unknown used bones, unresolved target rigs and unsupported
layouts with an explanation. A retained cloth-bound record has four skeletal lanes.
The full topology rebuild can instead convert a donor record to an ordinary
six-lane skeletal record, clearing its cloth-guide lanes when the imported weights
need more than four. This is not rebuilt cloth simulation. New Item's explicit
per-part policy exposes reduction and requires physics off for five/six influences;
the shared byte writer refuses excess influences instead of trimming them. This does not retarget
a foreign rig or add bones to a game palette. Skinned and unskinned source parts
must map to separate game parts so that merging cannot discard authored weights.

Check weights before exporting from Blender. A GLB exported with four bone
influences can discard and renormalize weights from a mesh that has more; CDMW
cannot reconstruct those discarded influences. Reduce and normalize weights
deliberately for the chosen target layout, then set Blender's export influence
limit accordingly. A matching skeleton alone also does not guarantee that an
equipment PAC's palette contains every bone used by a complete imported outfit.
Replacement edits the selected PAC, not every PAC referenced by an item's prefab.
A split must verify each piece's actual palette, ownership, materials and retained
companions; dividing an outfit alone does not make unsupported bones available.

Unskinned replacements retain the existing transfer from original game geometry.
Since 2026-11-08 that transfer runs when Apply composes the import rather than when
the writer runs, so the editor holds the rows and Rig & Weights can change them.
This authored-weight path belongs to **Import Replacement** on PAC targets;
Create New Item now reuses the same compatibility proof before static conversion, and
Free Edit's OBJ output does not retain a rig.

#### Weights choice

Preparation no longer refuses a rig it cannot keep. `assess_imported_skin`
(`cdmw/services/mesh_skin_import_policy.py`) tries each choice on a copy and the
mapping step offers **Keep Imported Weights** (`preserve`), **Reduce to Six
Influences** (`reduce`) and **Transfer from Original** (`transfer`), each enabled or
explained. Keep is preselected when the rig matches; otherwise Apply waits for a
choice. A static original (no weights) defaults to Transfer, which then drops the
imported weights. Transfer applies the rig's bind frame when it is provable and
otherwise uses the model as authored, exactly as Create New Item's transfer does;
both features call the same keep, reduce and transfer helpers. In neutral sessions a
transferred model is treated like an unskinned import.

**Export Rig GLB…** in the **Output** menu writes the open PAC on its attached skeleton
(`export_rig_glb`) for weighting in Blender. FBX replacements convert through the
Blender chosen for Create New Item; the user's FBX is the hashed source and the GLB is
CDMW's working copy under the session root. Owned GLB/glTF and PAC fixtures
verify the replacement writer. The supplied Rosa Cassius Blender/GLB pair was
also inspected: geometry and named hierarchy agree, while the GLB reduces the
source's weights to four influences. Its rest-joint layout matches the PHW game
skeleton, including different local bone axes. The reported Elegant Carmine
Leather Armor resolves to five PACs. Its primary `cd_phw_00_ub_00_0170.pac`
palette lacks two bones used by the complete GLB (`Bip01 L Thigh_Side` and
`Bip01 Neck`), so importing that complete outfit is correctly refused. This is
file and preparation evidence; packaged appearance and game animation remain
unverified. The five existing item PAC palettes together still lack Neck. That
bone carries the entire 337-vertex `Main_submesh3.001` source part, so removing it
would change an authored rigid attachment rather than clean up a minor weight.

A subsequent read-only investigation and owned temporary-copy experiment extended
the primary palette from 93 to 95 entries with those two existing PHW bones.
Sequential metadata framing, cloth-guide data, embedded volumes, all four geometry
sections and the original parsed LOD influences survived the eight-byte insertion.
The later semantic palette writer and captured `PacPaletteExtension` contract also
passed complete seven-part Rosa output with imported materials and physics off.
Independent record decoding verified the two new slots and source weight sets at
every stored LOD (within measured byte quantization). Undo/Redo and versioned drafts
retain the explicit contract. Original archive bytes stay the provenance witness;
the writer derives the expanded metadata separately and validates final output.
Malformed framing, unknown flag combinations, ambiguous PAB identities, reordered
old slots and changed source/PAB inputs refuse. The small per-LOD
`SubMesh.source_bone_palette` guard remains unchanged.

A separate six-influence Blender/GLB review copy and loss-hotspot CSV are available.
Direct Blender export avoids coincident-position ambiguity, and the original GLB's
embedded material/image graph is retained. The six-influence 95-slot primary passed
four-LOD record checks (maximum byte-weight change 1.892 percentage points). Reduction
removes up to 12.93% on one original vertex, with 61 over 5%. The authorized follow-up
rendered 60 Rust D3D12 captures of the exact four/six-weight LOD0 outputs and original
nine-weight reference: seven controlled poses and three decoded PHW PAA samples, with
two views of each. Six weights follows the reference more closely in the sampled
walking/crouching and shoulder/chest/hip poses. Original surface-vertex measurements
still find a 10.5 mm maximum displacement from reduction in the raised-arm stress
pose, so this does not approve the 61 high-loss vertices. Common camera, framing and
generated DDS base/normal textures isolate the comparison; the material presentation
does not qualify selected PABC appearance, body masks, auxiliaries or simulation.

Static analysis of build 1.0.0.2976 confirms the counted hash reader and
count-sized CPU remapping, including explicit 1,024-entry/index bounds. Remap
resource preparation also receives the captured count. Final matrix/upload/draw
and special-physics consumers still need qualification. This remains an internal
experiment and is not exposed by the normal replacement
controls. New Item keeps strict equality for ordinary imports; experimental callers
must supply the exact captured contract. Appearance, companion ownership, full motion
playback, lower-LOD deformation, packaged behavior and game acceptance remain unverified.

### Materials and diagnostics

The **Import** tab shows **Parts**, **Material** and **Weights** as cards, and opens
only what still needs a choice. The **Material** buttons are short names; this section
uses the full names from their tooltips: **Original** is **Keep Original Materials**,
**Game item** is **Existing Game Materials** and **From file** is **Imported Materials
& Textures**. The **Choose Material** window reads the item list on a worker thread
and filters it in memory.

For a model with its own textures, choose **Imported Materials & Textures**.
Leave **Plain PBR materials** checked and both sliders untouched to keep the
variation in shine and metalness across the surface. This works for a single
part or multiple pieces sharing a texture. Uncheck the option to keep the
target shaders. To preserve native dye layers, use **Keep Original Materials**
or **Existing Game Materials** with a matching UV layout.

The checkbox appears for compatible mappings with imported roughness or
metallic maps. It defaults on. For each eligible opaque part with a generated
colour texture and a `SkinnedMeshStandard` or `SkinnedMeshStandard_Ver2` target,
CDMW uses the same Plain PBR writer as Create New Item. It binds the imported
colour, normal when available, and a packed material texture to the mesh UVs.
Changing either slider still sets a uniform finish. Specialized shaders and
other parts keep their existing material handling.

**Keep Original Materials** is the default. Missing or stale imported MTL and
texture references do not block this geometry-only mode. Source geometry and
external geometry buffers in both glTF and GLB must still exist and remain
unchanged while reviewing the mapping. **Imported Materials & Textures**
prepares the required DDS and material sidecars before publishing the import.
Missing textures, ambiguous material wrappers, shared selected/untouched material
ownership, incompatible skinning, or invalid coordinate/layout conversion block
preparation or Apply with a specific reason. This mode also rejects material
dependencies that changed after import preparation and never silently uses original
materials.

Keep Original Materials draws the target's textures on the imported model's own
UVs, so it only looks right when those UVs match the original layout. The mapping
step says so. When the import found the model's own textures it suggests
**Imported Materials & Textures**; when its MTL or textures are missing it
disables that choice and shows a warning, with the exact missing file on hover.
`replacement_ui_state()` sends this as `pending.materials`
(`{"error", "textures", "surface", "helper_targets", "untextured_targets"}`).

A few game parts are drawn by a material without any texture (a
`SkinnedMeshGhost` accessory, a helmet's `mold`). Imported textures are written in
the format of the game textures they replace, so such a part cannot take them on
its own: the mapping step warns before Apply, `untextured_targets` lists those
parts, and Apply names the part. Mapped together with a textured part it is
accepted and its material receives the texture row. Each game part takes one
imported part in this mode, and every imported part needs a texture of its own; a
plain material colour is not imported. Each refusal names the material and what
to change.

Imported materials drop the target's detail, grime, colour-blend and height layers
and replace its normal map with a flat one when the import has none. On the Ver2
equipment shaders retained without Plain PBR, that leaves roughness and metalness at 0. Their G-buffer pixel
shaders read roughness (G) and metalness (B) only from the layer material textures,
never from `_materialTexture`, and an unbound texture samples as zero. **Roughness**
and **Metallic** under **Imported Materials & Textures** restore a surface: Apply
binds a generated 4x4 B8G8R8A8 texture as `_detailMaterialMaskR` (layer R has no
mask), binds `texture/nonetexture0xff888888.dds` (`ItemID="1028073018359806"`) as
`_detailDiffuseMaskR` when missing so the Ver2 `_overlayColorTexture` overlay pass
keeps full imported colour instead of blending against the unbound black
`NoneTexture0x00000000.dds` default (confirmed in game on `cd_phm_00_hel_00_0415`),
sets `_colorBlendingFlag` bit 2 and `_dyeingGlobalOpacity` byte 0 to 255
(`cdmw/core/pac_xml_surface_layer.py`). The values are uniform because layer UVs are
always rotated by at least 0.7 degrees.

The older SkinnedMeshStandard-technique shaders that most creatures use
(`SkinnedMeshStandard`, `Cloth`, `Emissive`, `Fur`, `BlendHeight` and
`StaticBlendHeight`, `MATERIAL_TEXTURE_SURFACE_SHADERS`) read roughness (G) and
metalness (B) from `_materialTexture`, with the layers mixed over it. Imported
materials drop that texture too, and its declared default is
`NoneTexture0x00000000`, so these also land at roughness 0. For their wrappers
Apply writes a uniform `_materialTexture` (`ItemID="6"`, red 255 as in the game's
`_sp` textures) instead of layer R; one import can use both paths, and a texture
no wrapper names is pruned. The BlendHeight shaders take that texture alone once
every layer weight is 0: their G-buffer shader branches on the largest layer
weight being above 0, so the removed `_heightTexture` does not matter.

Without a slider choice Apply still writes a surface, so an import is never a
mirror by default (`_apply_replacement_surfaces`). Per wrapper and per channel it uses
the import's own map (OBJ `map_Pr`/`map_Pm`, glTF roughness, metalness or packed
metallic-roughness), else its `Pr`/`Pm` value, else the mean of the game part's
own `_materialTexture` (Ver2: `_detailMaterialMaskR`) read from the captured game
files, else 0.5 roughness and no metal. The game texture itself is not kept: it is
painted for the original UVs. Standard-technique wrappers take the maps per pixel,
packed as R 255, G roughness, B metal in the game `_sp` format (BC1, full mips);
wrappers that remain Ver2 take their mean as layer R. The stock wyvern body `_sp` averages
G 0.47 and B 0.22 (B is a flat 57 on body, head and wings).

An OBJ cannot name a channel, so Blender's exporter writes the image a node chain
starts from: a packed or mask texture split with Separate Color comes out as the
same file for `map_Pr` and `map_Pm`, and both read its red channel. A DD2 helm
exported this way named its dye mask for both and started at 0.26 roughness and
metal, a dark mirror. `imported_surface_shared_maps` lists such materials (same
file and channel for both); the status sends them as `surface.shared_maps` and the
mapping step warns under the sliders. The values are kept: only the user knows
what the texture holds.

Each model-property variant is handled on its own, wrapper by wrapper
(`edit_material_variants_indexed`): one part can use a different shader and a
different game texture in each variant. In the stock south-faction armour
`cd_m0001_00_so_phm_ub_33005`, `cd_phm_00_ub_belt_0010_02` is Standard_Ver2 in
variant 0 and SkinnedMeshStandard in variant 1. Looking the shader up by part
name bound the Ver2 wrapper's layer R to an empty path (roughness 0) and gave
the Standard one the 0.5 fallback. `apply_surface_layer` now refuses a wrapper
whose surface path is empty.
`capture_replacement_dependencies` also captures every texture any variant's
wrappers name by exact path: the shared reference reader keeps one wrapper per
part name, so variant 1's `cd_phm_00_ub_belt_0010_02_sp.dds` was missing and its
mean (G 0.55, B 1.0) could not be read.

`pending.materials.surface` carries the sliders' starting values (`roughness`,
`metallic`): the import's own values, else the target wrappers' game surface mean,
else 0.5 and 0. The sliders send nothing until one is moved; a moved slider sends
both as one uniform surface, 0% included, which replaces the default and any maps.
Target wrappers outside the traced shader families (`SURFACE_SHADERS`): eyes,
hair, skin, `SkinnedMeshAnisotropy` and `SkinnedMeshAmplifiedGlare` (whose
shipped wrappers never declare `_materialTexture`) keep their own surface.
`surface.unsupported` lists those target part ids; the mapping step names the
ones a source is mapped to and disables the sliders only when every mapped part
is one, and `apply_surface_layer` skips them. The import strips their
`_materialTexture` (and an eye's `_irisMaterialTexture`) too, so
`_restore_own_surfaces` binds a uniform texture of the game texture's own R, G and
B means there, with the game row's ItemID. `reason` disables the sliders when
no target in the import's scope can take a surface (or the `.pac_xml` is
missing), and Apply refuses a slider value only when none of its chosen targets
can. `replacement_apply` takes `roughness` and
`metallic` in 0..1; without them it writes the default surface. In-game appearance
is not yet verified.

Imported materials follow the selected part's exact sidecar binding, even when its
embedded material label differs from the part name or uses different letter case.
Separate bindings can retain the same embedded label. Repeating part bindings in
different model-property variants are matched by their property index; each variant
keeps the untouched parts. Truly shared bindings and ambiguous variants remain blocked.

Hover over the bottom status message to read the full text, or choose **Details**
for a scrollable, selectable view. **Copy** copies the complete message, including
any part that does not fit in the status bar.

### Mod inclusion and preview modes

The **Include** checkbox controls exported output and is independent of viewport
visibility. Excluding a part retains all its editable geometry; re-enabling is
lossless, and every part may be excluded. Only export creates the existing tiny
triangle placeholders, retaining required target sections and their existing
index convention. Output Preview ignores temporary viewport/layer hiding.
Use **Output Preview** to see excluded parts or islands removed; **Edit** keeps
their geometry available for restoration. The Parts list states this distinction.
Inclusion-only changes retain the original PAC skin records, including seventh
and eighth influences. Re-enabling every unchanged part restores the original
mesh bytes. The textured editor retains the exact native-selected hair base DDS
and its alpha even when its material wrapper differs from the geometry part index.

**Edit**, **Original**, and **Output Preview** share the current viewport.
Comparison views are read-only. Finish the edit, validate its current revision,
then **Build Mod**. Preview, validation and packaging consume the same immutable
rebuilt mesh/sidecar/texture/paired-LOD bundle. Single-file export is disabled
when companions are required. Original archive bytes are never modified by
preparation or package creation.

### Eligibility and limitations

This workflow handles one eligible PAC/PAM/PAMLOD at LOD0. Finish active Morph &
Refit work and choose **Start next edit pass** to change inclusion on
the rebuilt source. Direct replacement remains unavailable while its profile or
archive bindings are active.
Unsupported target layouts remain blocked. Existing sessions without replacement
state retain Exact Game Asset/Free Edit behavior. Replacement uses its own
`replacement_game_asset` policy, not weakened Exact validation.

Neutral-appearance meshes show an **Experimental** warning above the import controls.
Imports and **Include** are available immediately for eligible meshes, with no
extra enable button. Positioning, scale or animation may be wrong in game. Imports still
preserve their bind-space placement. Unskinned imports transfer weights from the
displayed original part; compatible skinned imports retain their mapped weights.
Export uses the final weights to invert the neutral display transform. Output Preview
reparses the actual written mesh and displays it in the same neutral frame. Singular
transforms, unsupported skin layouts, invalid geometry and missing dependencies still
block the operation.

The left part checkbox controls viewport visibility; the right **Include** checkbox controls
output inclusion. Opening the editor alone does not change geometry or output;
cancelling the editor discards its edits.

Clicking **Delete** for selected whole Parts in Exact output opens guidance:
untick **Include** to exclude them from game output, or choose **Free Edit** for
structural editing to OBJ. Supported vertex/face deletion stays available in
Exact output. The Delete key follows the same selection rules, leaves text
editing and hair controls in charge of their own input, and does not delete
through a modal or comparison view. Rejected Delete commands show their actual
error in a popup without changing the retained mesh or selection.

### History and drafts

Imports, inclusion and placement changes participate in normal Undo/Redo and
Finish/cancel. Replacement-bearing drafts use version 2 and keep captured dependencies
and output intent together; older apps reject them. Existing version-1 drafts still load
unchanged. Source files are unnecessary after Apply. Reopened replacement drafts use
their captured original DDS and material data to restore untouched parts and the
**Original** comparison after preview caches or source files disappear. Saved
material-owner and layer metadata is retained, and readable authoritative preview
textures keep their existing bindings.

Recovery handles texture roles separately, so a surviving normal map does not block
restoration of a missing colour texture. Native-selected hair and base textures keep
their saved binding identity and cutout transparency after their captured DDS files are
relocated. Empty, malformed or truncated cached DDS files can be replaced by validated
saved copies. Damaged DDS inputs are rejected if neither a valid cached binding nor a
valid saved copy is available. New replacement payloads also retain import normals.

Older replacement drafts still reopen and export, but require reimporting before Reset
Placement or Fit to Original because their original normal orientation was not saved.
Older applications reject the new replacement payload version. No bulk migration is
performed. Experimental replacement drafts use project and payload version 3, retaining
the exact neutral transform and coordinate frame. Older apps reject this format before
attempting generation recovery. Ordinary replacement drafts remain v2.

Repeated unskinned imports transfer weights from the retained original target in the
active coordinate frame, so earlier imports do not become skin donors. Skinned imports
use their own authored influences. Draft restoration is staged for every format;
a rejected generation leaves the loaded geometry unchanged
before recovery tries a previous generation. Malformed replacement fields, duplicate
part identities and invalid target mappings reject the generation and allow recovery of
the previous valid save. PAC replacement also rejects non-finite UVs or values that
overflow its half-float storage before committing the import.

Python rebuilds and native rebuild handoffs use the same check; valid negative and tiled
UV coordinates remain supported.

### Implementation and checks

`mesh_replacement_import.py`, `mesh_replacement_skinning.py`,
`mesh_replacement_materials.py`, and `mesh_replacement_output.py` own detached
preparation and complete output.
`mesh_rust_replacement.py` and `mesh_rust_replacement_materials.py` publish through
the existing shadow-session/control/material contracts. Task cancellation,
revision checks and import tokens prevent stale candidates from taking over.

Synthetic verification covers format round-trips and the packaged editor. It
does not establish real-game rendering or animation compatibility.

## Cloth influence

For an original PAC at LOD0, open **Physics > Cloth**. Choose all included
cloth parts or **Selected parts only**. **Cloth amount** scales their existing
influence; **Disable cloth** makes them follow skeletal animation. Enable
**Fix vertices above height** to set where movement begins, with an optional
fade below that height. Height uses displayed model Y, including the neutral
appearance transform when present, and is evaluated separately at every stored
LOD. Previously rigid vertices remain rigid.

A worn set (**Open set in Mesh Editor**) also offers **Cloth amount** and **Jiggle
amount**. Each part's bindings and profile are read from its own .pac, and its change is
written there on **Build Mod**. Motion preview, cloth guides, pins, profile editing and
colliders need one piece opened on its own.

### Applying and restoring influence

**Apply cloth settings**, **Restore cloth**, Undo/Redo, Finish/cancel and drafts use the
existing replacement output transaction. PAC output retains the source bindings and
reapplies the rule on every rebuild, including after replacement. Restore removes the
rule and recovers those retained bindings. An exported PAC whose bindings have been
disabled cannot recover them without its source/draft. Unproven or shared vertex
layouts, missing bindings and active hair/refit workflows are rejected before committing
output. Incomplete or undecoded lower LODs disable cloth controls without blocking an
otherwise readable mesh from opening.

Replacements reject non-finite or out-of-range retained cloth-guide indices before
committing the imported mesh. Skin-weight edits made before applying cloth settings
remain in PAC output, including after inclusion changes, replacement of other parts and
draft recovery. Parts whose geometry is unchanged keep their original lower LOD weights;
authored LOD0 weights are patched at their final output offsets. Weight commands reject
a fifth skeletal influence on cloth vertices and removal of a vertex's last bone before
changing the mesh or Undo/Redo history.

By default, position, UV and normal edits on original parts with unchanged vertex counts and faces
patch their LOD0 channels while retaining lower LOD topology and packed fields,
including when another part is replaced, parts are reordered or Mod inclusion changes.
Moves within the original bounds preserve lower LOD records exactly. Moves outside those
bounds expand them and re-encode lower LOD positions within the new quantization
precision. Draft recovery uses the same exact record-map checks before accepting these
edits.

### Detected physics

The **Parts** list marks parts with cloth, spline or jiggle influence. Select a
part and expand **Detected physics** below the list in the **Parts** tab.
It starts collapsed, with each selected part's evidence grouped under its name.
The Cloth page keeps its physics details expanded initially. The details show
retained source vertex counts, the guide mesh and its fixed anchors, exact
profile assignments by variant, and current disabled contributions where the
editor can still prove vertex ownership. Hover over a part for the same evidence.

Detection combines render bindings with validated guide indices and resources.
Part names, fabric appearance and a shared physics profile alone do not identify
cloth. Exact profile modes take precedence over the PAC default; a default is
identified as such, and unresolved, mixed, absent or unsupported data stays
explicit. An empty variant assignment is retained. Detection works without a
preview skeleton and does not change the mesh or its output.

Free Edit still inspects an eligible original PAC's LOD0 bindings and exact source
profile assignments. Badges mark these as **source** data, separately report
whether current geometry retains the source binding layout, and explain that
edited physics remains unverified. Surviving parts are matched by their original
descriptor ownership after whole-Part deletion; current row numbers and display
names are not source identity. Unmatched parts stay unknown. Cloth/Jiggle
authoring and physics output remain unavailable: Free Edit publishes OBJ, which
does not retain the game rig, cloth, jiggle or physics profiles.

An active Morph & Refit profile or archive binding pauses physics inspection.
Parts show **Blocked by Morph & Refit**, and Jiggle and Cloth explain that existing
physics data is unchanged. The jiggle region overlay pauses instead of colouring
the model as unknown. The previous overlay setting and normal detection return when the
blocking Morph & Refit state is cleared or undone. While a jiggle transfer is applied in
Morph & Refit, the overlay and Jiggle motion preview instead show the transferred LOD 0
values for the outfit's Parts, as vertex motion only.

For example, a weapon ribbon can use **Spline** physics through its retained
guides. Supported ordered chains can play in a controlled spline preview, with
stretch, bend and angular spring-back. This approximates game motion; it does
not reproduce the game's spline solver. Detected source bindings and profiles describe
authored data; they do not establish active in-game simulation, ordinary bone
animation or runtime overrides. **No guide or jiggle bindings** therefore does
not claim that a part can never move.

### Influence and profile boundaries

These influence controls edit render-vertex cloth influence. Profile authoring
uses the separate **Edit profile for mod** section described below. Simulation
anchors and collision shapes stay as the source stores them unless the
experimental **Create cloth guides** or **Collision shapes** sections change them.
Cloth-only drafts use project/generation v6 and replacement payload v4 so older apps
reject them before attempting recovery that could lose the settings. Drafts
without cloth settings retain their existing formats unless jiggle settings are present.

`mesh_rust_cloth.py` owns the command/state handoff, `domain/mesh/cloth.py` the
height rule, and `modding/pac_cloth.py` the validated byte patch. In cloth mode,
only four packed slots are skeletal; the other four influences address cloth
guides. Disabling cloth clears the guide fields that the ordinary six-bone
shader branch would otherwise reinterpret. Original skeletal weights, mesh
geometry, materials, physics sections and companion files are preserved.

### Motion preview

**Motion preview** in **Physics > Cloth** now applies those saved influence
edits to an experimental native guide simulation. Choose **Up / down**,
**Start / stop**, **Turning** or **Freehand**, then **Play preview**. Freehand
moves the whole model with a left-mouse drag in the viewport; release to let the
cloth settle. **Current flags** uses
the saved cloth amount/height/fade rule; **Original flags** uses retained source
weights; **All disabled** shows rigid motion. Height rules use the original neutral
display coordinates, matching PAC output even after sculpting. Jiggle flags are
not required. **Pause preview**, **Resume preview** and **Reset preview** share
the existing Jiggle controller; changing between Cloth and Jiggle resets playback.

#### Preview settings

**Cloth preview settings** supplies gravity, stretch/bend response, damping, iteration
count, optional authored vertex-alpha blending and a floor with an adjustable Y height.
**Guide rotation correction** optionally turns the cloth surface with its guide
particles, using decoded orientation neighbors. It is available only when those
neighbors are known. **Single-edge rotation** selects the decoded alternative that
follows one neighbor; leave it off for two-edge frame alignment. Short single edges
preserve the animated orientation. The active game material is not selected
automatically. These settings affect only the preview.

Saved cloth influence rules remain separate. Smaller internal simulation steps reduce
excessive stretch on dense guide meshes while retaining the damping control's effect
over time. Preparation runs on the bounded background loader; failed comparisons keep
the last usable frame paused, and Reset/source changes reject late results. Preview
frames never change authored geometry, drafts or exports.

#### Body collisions

**Body collisions** optionally projects moving cloth guides against authored sphere,
cylinder and capsule volumes. By default, a decoded, nonempty model PAC volume set takes precedence;
a confirmed empty set uses the matched PAB rig's primary defaults. The panel identifies
which source is used. Model volumes bind through stored bone hashes, independently of
palette order. Colliders use the same neutral pose and up/down or turning motion as the
model. **Collision margin** adds preview clearance. Fixed guides and zero-contribution
render vertices retain their existing behavior.

Undecoded model metadata, missing or ambiguous bone bindings, and unsupported volumes
disable this option while leaving ordinary cloth playback available. They do not
silently substitute rig defaults. **Collision sources** accepts body/head PABV inputs
from **External file…** or **Game archives…** for the current preview. Archive search
shows only the requested file type and loads only the selected file. The body input replaces
model or rig defaults and the head input replaces the first matching head volume in that
set. Both inputs can be selected together, including an external body and an archive head.
Standalone inputs must use bone hashes; unsupported shapes or bindings are rejected.
**Clear collision inputs** restores the model or rig defaults.

Failed or cancelled loads preserve the previous inputs. Inputs are held for this session
only and do not change mesh Undo, drafts or exported PACs. Outfit files are not selected
automatically and game collision activation remains unverified.

#### Collision shapes (experimental)

**Collision shapes**, under **Experimental features**, lists the volumes of each
editable set: **This model's shapes** (the PAC's own embedded set) and the body
and head PABV files loaded under **Collision sources**. Each row shows the bone,
the kind and the current sizes and position.

- Enter a new size or position for a shape, or use **Scale all sizes**.
- **Copy shape** adds another shape of the same kind on the same bone;
  **Delete copy** drops it again.
- **Remove shape** marks a shipped shape for removal; **Keep shape** undoes that.
- **Apply shape edits** stages the edit. **Restore source shapes** removes it.

`cdmw/services/mesh_collision_volumes.py` owns the `set_collision_volume_edit`
shadow command and the `collision_volumes` state. The staged edit is one
`CollisionVolumeEdit` per source in the replacement state, pinned to the source
file's SHA-256, so Undo/Redo, Finish, saved drafts (version 17) and Build Mod carry
it. A body or head file's source bytes travel in the session dependencies under
its archive path. The cloth preview resolves its body volumes through the edited
bytes, so a staged edit acts on preview contacts at once.

Build Mod writes the model's own shapes into the output PAC and adds an edited
body or head PABV as a companion file at its game path. That file is shared by
every model on the body, and the panel says so while such a set is selected: the
mod changes them all and conflicts with any other mod that ships the same file.

Limits come from `cdmw/modding/collision_volume_edit.py`. A new shape is a copy of
an existing one and keeps its kind. Mesh shapes can be moved, copied or removed,
not resized. A set keeps at least one shape, and a body or head set keeps a
`Bip01 Head` shape when it had one. Sizes are limited to 100 and positions to
1,000 units, and a set to 128 shapes or its shipped count. A body or head set
with a box or mesh shape is not loaded for preview, and PABV files in a header
layout the decoder does not read are refused. Game collision with edited shapes
is unverified.

#### Weapon collisions

In **Cloth**, **Cloth pins**, **Create cloth guides**, **Weapon colliders**,
**Collision sources** and **Collision shapes** are closed cards under **Experimental
features**. The weapon PAC picker appears once, in **Collision sources**.

**Weapon colliders > Weapon collisions** is a preview switch for supported single-root weapon
PACs. Capsules are fitted around included rigid parts; guide-bound ribbons are excluded.
It can run together with **Body collisions**. **Show collision shapes**, in **Motion preview**, draws body shapes
in blue and weapon shapes in gold, through the mesh, following **Keep model centred**.
It prepares a paused view before playback, so volumes inside a cloak can be inspected
without starting the simulation. Its tooltip says how many shapes are available; Reset
clears the inspection view.

For character cloth, **Collision sources**, directly below **Weapon colliders**, offers
**Choose weapon PAC…** to load a separate weapon
reference from **External file…** or **Game archives…**, such as Rhett's Longsword
(`cd_phm_02_sword_0009.pac`). A cloak does not provide its own rigid weapon parts: load a
weapon reference to enable **Weapon collisions**. Loading it automatically displays its
rigid parts as an untextured solid reference, fits collision capsules and shows their gold
outlines. Enable **Weapon collisions** under **Weapon colliders** to use those contacts
during playback; no separate creation step is needed for a reference. **Show collision
shapes** hides the outlines independently of the reference mesh. **Move weapon** and
**Rotate weapon** show a separate gizmo at the weapon's origin. Drag an axis or the
centre to place the weapon without editing the cloak; Escape cancels the drag.
Position and rotation each use one horizontal XYZ row that keeps its height as values
change. Gizmo and numeric placement move the mesh and contacts together and resume a
stationary-body cloth test. With **Weapon collisions** enabled, moving contacts push
the cloth guides; fast crossings retain the entering side. Fixed guides and disabled cloth
influence remain fixed. Placement is retained on release without resetting the simulation.
The other motion tests still move the body and reference together; game sockets and
weapon animation are not loaded. Loading and placing
it changes only the current preview. Clear, failed-load and cancellation behavior match
the body/head inputs above.

Mesh Editor keeps control labels, live status and actionable errors visible. Instructions
and preview limitations are available by hovering the relevant control or section heading.
Collision inputs show filenames in the panel and the complete source path on hover.

**Weapon colliders > Create weapon colliders** experimentally adds capsules to the
weapon's exported PAC through the normal Undo, draft and Build PAC/Mod workflow.
This export action appears when the currently edited model is a supported weapon;
a sword loaded as a cloak's preview reference does not become part of that cloak's mod.
**Restore source colliders** removes this authoring choice and retains original volumes.
The writer currently supports verified, rigid, single weapon roots and preserves all
render LOD geometry. Unsupported layouts or attachments are rejected with a reason.

For a weapon's own ribbon, **Edit profile for mod > Collision and attachment overrides > Skip own model collisions** exposes the stored
`SkipSelfMeshCollidable` flag. Explicitly overriding it to disabled exports `0` to that
weapon's cloned profile. This does not change the shared source profile. These exported
shapes and flags are experimental: live collider registration and collision eligibility
remain unverified, so preview contact does not establish in-game contact.

#### Required decoded inputs

Cloth playback requires decoded PAC guide data, a matching fixed-layout PAB rig, and
verified original LOD0 render mappings within the existing 100,000-vertex /
200,000-triangle preview limit. Unsupported inputs keep their saved cloth controls and
explain why playback is unavailable. The controlled solver uses decoded stretch/bend
kernels and authored fixed vertices with unit dynamic masses; it does not reproduce
runtime profiles or layer/world collisions. Body contacts use an explicit preview
admission rule and frictionless response. Area records are retained but inactive in the
decoded normal-step path.

Spline playback additionally requires complete, disjoint ordered guide chains,
fixed roots and retained pair constraints on every chain edge. When every guide
and render vertex across every stored LOD uses one rigid skeletal attachment,
the editor can preview the spline without a PAB. **Standalone rigid attachment**
means controlled model-root motion, not identification of an in-game socket.
Edited or multiple skeletal attachments retain the matching-rig requirement.
Body/appearance collision inputs and decoded bone jiggle require a matching rig;
the standalone spline still offers an optional preview floor and weapon contacts.

**Spline preview settings** provides gravity, damping, stretch, bend, iterations,
vertex-alpha blending and guide rotation. **Spring-back response** pulls the chain
toward its animated source directions; zero disables that angular restoration.
Spline rotation follows adjacent chain guides rather than cloth triangles.
Entering spline mode or resetting its settings starts with free bending, zero
spring-back, authored vertex-alpha blending and guide rotation. Tune those
preview values or explicitly load an authored profile for different starting
settings. Spline bend and spring-back account for the duration of each small
simulation step, so substeps do not artificially hold a ribbon straight.
These controls are temporary preview settings. The chain projection, fixed preview
clock, absent wind/water and runtime overrides are not game-equivalent physics.

Initial overlap is corrected without adding launch velocity; moving bodies still
transfer normal contact speed. Optional cloth guide rotation uses its two-edge branch; this
does not establish which branch the game selects. Headless controls and synthetic
playback are tested. Packaged visual checks have exercised a Damiane body and two
garments; game behavior and complete material fidelity remain unverified.

### Experimental jiggle contribution

Open **Physics > Jiggle**, separately from Cloth. Compatible original body and
clothing PAC meshes are supported; cloth bindings are not required. Select
the intended part, keep **Selected parts** enabled, and use
**Only below height > Below Y** to limit the edit to the lower body. The boundary
uses displayed model coordinates and applies strictly below that height at every
stored LOD. Its initial midpoint is not an anatomical waist detector. Unchecking
the height limit applies the edit to the whole selected part.

#### Region overlay and eligibility

**Show jiggle regions** is an optional viewport overlay, off by default. Blue to
orange shows increasing vertex contribution, gray marks zero contribution, and
purple marks unknown data. It covers all visible parts, independent of part
selection and motion comparisons, and remains usable on an entirely disabled PAC.
Disable/restore, Undo/Redo, and visibility changes refresh the colors. The toggle
works during playback without restarting it; turning it off restores the normal
viewport display. It does not change vertex colors, materials, drafts, or exports.
Region colours retain directional surface shading so bends remain visible.
**Region tint** adjusts the colour strength without restarting playback.

Only verified source PAC LOD0 vertex mappings are classified. Other formats,
imported or unverified geometry, other LODs, and Original/Output comparison views
show unknown instead of being treated as disabled. These colors identify the
decoded vertex contribution, not confirmed in-game activation. The overlay and
preview use byte 38's low four bits, matching the traced game's skinned-mesh
setup. Runtime bone overrides remain unresolved and can change the final motion.

#### Contribution and disable controls

**Retain original % > Apply contribution** scales each source vertex's contribution
instead of replacing the authored gradient with one value. It supports every
source byte while preserving its upper four bits:
`new = (original & 0xF0) | (15 - floor((15 - (original & 15)) * retained + 0.5))`.
For example, 249 becomes 252 at 50%, and `0x89` becomes `0x8C`.
Values are quantized; a weak source may have only one useful step.
100% retains the source and 0% removes the byte-derived contribution. This cannot
create bindings, amplify motion, or override runtime bone masks.

With a matching source skeleton, the region selector lists its named bones. Choose
a bone and use the same **Retain original %**, **Apply contribution** and
**Disable jiggle** controls to change that region independently. All PAC palette
slots belonging to that bone are handled together. Each vertex blends the regional
amounts through its exported skin weights, including any weight reduction required
by generated cloth guides. Mixed vertices can still receive contribution from
other bones when one region is set to zero.

**Use whole-part contribution** removes only the selected region's override. Existing
whole-part height limits still apply to regional edits. Selecting **Whole selected
parts** and applying an amount replaces the selected parts' regional overrides;
**Restore original jiggle** there clears every contribution rule on those parts.
Regional editing needs a matching skeleton to resolve bone names, while saved
regional amounts can still export after draft recovery without that skeleton.
Recovered drafts can also use the whole-part controls and restore their source
contribution without reopening the original archive.

**Disable jiggle** sets only the low four bits of zero-based byte 38 (`0x26`) to 15 in
validated 40-byte PAC records. The upper four bits, colours, the separate cloth gate at
byte 39, skinning, geometry and other bytes are retained. **Restore original jiggle**
removes the rule and restores the retained source values. Undo/Redo, Finish and saved
drafts use the existing replacement output transaction. Restore cannot recover values
lost before the source PAC was opened. Layouts without proven record ownership at every
LOD are rejected.

Jiggle drafts use project/generation v7 and replacement payload v5 for disable-only
rules, v6 for relative contributions or v15 for independent regional contributions;
older drafts remain readable. Repeated adjustments start from the source, not the
last result.

#### Reported game evidence

The disable value `255` is externally reported as tested on a modified Damiane
body. The current shipped shader additionally decodes byte 38 as either
`(255-byte)/255` or `(15-(byte&15))/15`. These are render-blend weights, not damping
or stiffness, and bone overrides can supersede them. CDMW has not independently
validated the result in-game. The source waist threshold `Y < 1.2` applies only to
the reporter's model.

#### Jiggle motion preview

**Motion preview** in the same section provides experimental inertial deformation of the
rendered mesh. **Up / down** is the default: it repeatedly raises and lowers the model
along its displayed Y axis, making vertical lag and bounce easier to compare. **Start /
stop** and **Turning** remain available. Choose a motion, then **Play preview**. **Keep
model centred** is enabled by default. It removes the test's whole-body translation and
rotation from the displayed frame while the solver still receives the full motion.

This keeps the body steady so small jiggles are easier to see. Uncheck it to see the
full moving-model preview. It also works while paused and does not change camera orbit
or pan. **Freehand** lets you shake the preview with the left mouse button in the
viewport. The affected regions react to that motion; releasing lets physics settle.
Dragging follows the camera's screen plane and is limited to one model extent from the
starting position. Right mouse orbits, middle mouse pans, and Reset returns the model to
its starting position.

Freehand works with approximate jiggle, decoded bones and guide cloth. It changes only
the motion preview, leaving mesh transforms, history, drafts and exports unchanged.
**Current flags**, **Original flags** and **All disabled** compare the saved jiggle
rule, the retained source weights, and rigid motion using the same geometry. Changing
comparison or motion restarts a playing test for a repeatable comparison.

Motion and comparison buttons keep the same size on hover and selection; narrow panels
wrap the choices without moving them under the pointer. **Pause preview** retains the
frame; **Reset preview** returns to the editable rest shape. Camera orbit and framing
remain available during playback.

#### Decoded bones

**Decoded bones** is the default and requires a matching fixed-layout PAB rig. It drives
the recovered bone solver through the original hierarchy and retained PAC skinning
records. **Bone solver settings** exposes linear/angular response, damping, speed limits
and offset limits. Hover a setting for an explanation and a simple example.
Higher decoded damping values retain more velocity
(less braking); speed and offset limits only affect motion that reaches the limit.
Angular settings are easiest to compare with Turning.

The same region selector also scopes these eight settings. With a named bone
selected, changes affect that bone while other bones keep their settings; **Reset
bone settings** returns the selected bone to the shared preview values. With
**Whole selected parts** selected, the controls change the shared defaults for the
rig, keeping regional overrides. Reset there restores the decoded initialization
values and clears all regional preview overrides. Changing the selected parts still
controls which mesh parts are drawn; it does not remove bones from the solver.

All eight settings take effect on the next simulation step, without reloading the rig.
These are preview-only parameters, separate from byte 38. Rig reading and vertex
preparation run on the existing background loader; cancellation and source changes
reject late results, and a failed replacement keeps the previous frame paused.

#### Approximate vertices

**Approximate vertices** remains available for meshes without a resolved rig,
with its existing editor-only softness/damping controls. Both modes use a repeatable
60 Hz procedural pose test, rather than game animation or a verified live profile.
They do not simulate inter-part collisions or guide cloth. Decoded per-vertex weights
blend simulated and ordinary motion, preserving the source gradient. Byte-255
vertices follow the controlled model motion without added deformation. Existing
custom normals are rotated with the deforming surface.

The initial preview supports LOD0 with verified, unchanged source vertex ownership
and up to 100,000 visible vertices / 200,000 triangles. Imported replacements and
topology-changed meshes remain editable but cannot use this preview. The decoded
rig snapshot is also limited to 100,000 retained source vertices across its parts.
Preview frames
never modify mesh data, drafts, Undo/Redo or exported PACs. Surface picking waits
for Reset; source edits, selection changes and host state updates discard playback.
`cdmw_jiggle.rs` owns playback and viewport snapshots; its `native` module binds the
decoded `cdmw_mesh::jiggle_rig` solver, while `cdmw_mesh::jiggle` owns the approximate
mode. Compatibility with game motion still needs reporter comparison.

#### Reporter testing and implementation

Reporter test: retain the original PAC and export 50%, disabled and restored variants
using **Build PAC**. On the same game build, compare walking, sprinting and
stopping, then change camera distance to exercise LODs. Check that chest, hair,
accessory and cloth movement and normal animation remain intact. Repeat with
0145 and 0166 clothing, recording whether any returning jiggle belongs to the
clothing or the visible underlying body. Include the game build, exact input and
output hashes, selected part and height with any regression report.

`mesh_rust_jiggle.py` owns the command/state handoff, `domain/mesh/jiggle.py` the
height and weighted region rules, and `modding/pac_jiggle.py` the byte patch. The
shared PAC LOD reader validates record ownership without requiring cloth bindings.

### Creating cloth guides on existing bones

In **Cloth**, open **Create cloth guides** under **Experimental features**. This
requires a guide-free PAC with a decoded 2-, 3- or 4-LOD layout and a matching
skeleton. Select the parts to affect and enable **Create guides for selected
parts only** when appropriate. Choose a **Source LOD** and **Pin guides at or
above Y**, then **Create / update guides**. Pin height uses displayed neutral
coordinates; generated positions remain in the PAC source frame.

Painted pins are the second way to hold guides. Under **Cloth
pins**, **Pin brush** and **Unpin brush** paint the per-vertex
`cloth_pin` attribute along a viewport stroke (`cloth_pin_set`, with Undo),
**Pin selection** and **Unpin selection** set it on the selected vertices,
**Clear all pins** removes it, and **Show cloth pins** draws the pinned vertices.
Tick **Use painted pins** in **Create cloth guides** to pin every guide welded
from a pinned vertex; the pin height can stay on, in which case both apply, or be
unticked so that only paint pins. The rule stores the displayed positions of the
pinned vertices at the time it was made, so changing the pins afterwards does not
silently change the guides: the panel reports that the pins differ and **Create /
update guides** applies them. Every separate piece of the guide mesh needs at
least one pin or a vertex above the height. A rule with painted pins, or without a
height, is saved as replacement draft version 17.

#### Generation and skinning limits

The generator welds identical positions with identical bone weights, builds
distance/bend/area constraints and fixed-root chains, and binds the visible
vertices at every stored LOD to up to four nearby guides in their own part.
The total is limited to 1,024 guides. Degenerate or non-manifold source geometry,
pieces without anchors, all-fixed selections and undecoded metadata are rejected.
Choose a lower source LOD, a different height or fewer parts when needed.

**Reduce skinning to four bones** is off by default. Enable it only when the
conversion is wanted: it merges duplicate influences, keeps the four strongest
existing bones and normalizes their weights at every LOD of each selected part.
Without it, sources that need weight conversion are rejected. Other parts retain
their original records. No bones are created or added to a skeleton.

The generated guide data feeds the existing decoded motion preview. Cloth amount,
Disable cloth and Restore cloth continue to work on these new bindings. **Restore
source guides** removes the creation recipe and dependent cloth-influence rule for
the chosen parts. Undo/Redo, Finish, saved drafts and Build Mod retain creation
settings and the captured bone palette. Draft version 9 reopens without an archive
or skeleton for output; decoded motion still needs the matching rig.

The first version generates from PAC LOD geometry; importing or hand-editing a
separate guide mesh and changing existing authored guide topology are not included.
Offline decoder, deformation-reference and retained-asset checks establish
structure and preservation, not in-game activation, appearance or solver parity.

### Authored physics profiles

In **Cloth**, open **Physics profile** and choose a variant.
Assignments come from the exact captured PAC sidecar and profile catalogue,
including explicit empty variants. The active in-game variant is not inferred.
**Use profile in preview** loads supported settings after decoded stiffness
conversion. Motion tests and preview sliders remain preview-only.
Explicit spline profiles also load their simulation mode and converted
`RestoreAngleStiffness`. Applying or restoring a saved edit refreshes a loaded
profile for the same selected parts and variant. Changing selection or variant
restores the previous manual preview values. Profile edits reset playback; press
**Play preview** again to run with the updated values.
Both the preview gravity control and raw profile gravity use negative values for
downward acceleration and positive values for upward acceleration, from -100 to
100. Loading a profile preserves that direction; restoring manual settings
restores the previous gravity as well.

#### Assignments and guide information

The profile panel reports the current model's cloth-guide count and fixed guides,
including generated guides in Edit comparison and source guides in Original.
A model without guides is labelled explicitly; an unsupported or damaged guide
layout is reported as unknown instead. Profile metadata remains editable where
its source assignment is available, but editing it does not add cloth or bone
jiggle to a model without those bindings.

#### Editing profile output

Choosing a variant adds the **Edit profile for mod** card. Open it, choose the shared
assignment group if there is more than one, and choose a captured source profile. Each
group lists every affected part; a shared owner changes as one unit. Empty variants can receive
an explicit assignment through their existing owner. Tick the raw XML values to
override: stretching/bending stiffness, spring-back stiffness (`RestoreAngleStiffness`), damping, gravity, iteration count,
vertex-alpha blending or guide rotation. Unticked values retain the source.
Models whose variants are all empty do not provide a captured source template;
profile authoring remains unavailable for those models.
Invalid source numbers are labelled; explicit overrides use finite bounded
values. Preview stiffness coefficients are never copied into raw XML overrides.

#### Collision and attachment overrides

**Collision and attachment overrides** exposes cloak behavior, backstop
collisions, input-position collisions, shrinking around a sheathed shield and
long-range attachments. Tick a switch to override the captured value, then
use **Enabled** to choose on or off. Unselected switches retain their original
XML. Closing this section keeps selected overrides. These switches use the same
Apply/Restore, history, draft and mod-output path as the other profile values.
They do not change the manual preview's collision controls. Runtime globals,
collider availability and scene conditions still gate the game's behavior;
the preview does not reproduce every branch.

#### History and source preservation

**Apply profile edit** and **Restore profile assignment** each use Undo/Redo in
the isolated edit session. **Finish Edit Mesh** accepts the edits into the main
session. Save/Open Draft retains exact source bytes, archive locations and
rules, so profile editing can continue without the original archive context.
**Build Mod** includes the cloned profile, catalogue and selected sidecar
assignments. Profile-only edits keep the PAC byte-identical. Single-file PAC
export cannot contain the required companions.

Original shared profiles, unknown XML, encoding and unrelated variants are
preserved. Catalogue edits compose with existing entries, but packages that
override the same catalogue must be merged. This does not create guide geometry
or physics/bone bindings. A generated profile changing Canta Plate Cloak's gravity
from -10 to +20 was verified in game: the user observed upward cloth movement and
supplied a screenshot, with the PAC unchanged. This verifies that assignment and
gravity override on that cloak; it does not establish every setting, other
models' activation or game-equivalent preview motion.

## Vertex Parameters

Open the **Vertex** tab below the Parts list. It follows the current selection and
does not change the viewport tool. Select vertices,
edges, faces or whole parts; an empty selection has no target. Edges and faces contribute their
unique vertices.

### Editable groups and Apply behaviour

**Position**, **UV Coordinates**, **Normals**, and **Skin Weights** group the
selection's values with their editing controls. Component rows show the axis,
current value, and new input. Displayed numbers are rounded for readability;
hover a current value for its full precision or the exact **Mixed** selection
range. **Inspect one vertex** contains the row picker and pages (at most 128
vertices), letting you inspect a member without changing the batch target. Rows
show current part/vertex indices and original or donor indices only when source
provenance proves them. Generated
and unmapped vertices are identified explicitly. Coordinates are **model editing
space**, including neutral appearance when active, rather than animated or
camera positions.

Expand an edit group and enter only the components to change. Position and UV0
offer **Set** and **Offset**, defaulting to Set for one vertex and Offset for a
batch. **Apply to N vertices** commits the complete batch as one Undo step;
**Discard** clears inputs. Selection, topology or mesh changes discard pending
inputs with an explanation. Inspecting another row or page keeps the batch.
Skin Weights shows only the fields needed for its selected operation; unavailable
weight editing shows its reason. **Cloth & other data** groups read-only summaries,
unsupported-channel information, and **Open Cloth Controls**.

### Channel support

| Channel | Current support and remaining boundary |
| --- | --- |
| Position | Set or offset individual XYZ components. PAC output expands shared bounds when needed and retains lower LOD positions within quantization precision. |
| UV0 | Set or offset U/V. Tiled UVs outside 0 to 1 are preserved. PAC/PAM/PAMLOD half-float limits apply where those writers are used. |
| Normals | Set a direction; all three components are required. Valid vectors are normalized; zero-length and nonfinite input is rejected. PAM/PAMLOD normal writeback is unavailable. |
| Skin weights | Resolved bone names, influences, totals and batch ranges. Set/offset a chosen influence, remove it, or normalize. Other influences redistribute proportionally. Exact PAC LOD0 layout and a resolved palette are required. Cloth vertices support four skeletal slots; ordinary supported rows support six. Removing the last influence or exceeding capacity rejects the batch. Brush, cleanup, transfer and pose-test tools are in Rig & Weights. |
| Cloth | Read-only original/effective influence, fixed/moving status and proven guide bindings. Height rules use the existing quantized PAC output path, including the saved neutral frame. Unproven mappings report unavailable. **Open Cloth Controls** opens the existing controls. |
| Tangent frame | Generate Tangents computes editing data. The current PAC writer retains or clears donor tangent bits; it does not encode an arbitrary authored tangent frame. More writeback validation is needed before promising saved tangent edits. |
| Packed colour fields | Original record bytes are retained through replacement donors. There is no editable per-vertex colour channel in the current mesh model. Shader-specific interpretation and a complete preview/save path are needed before adding painting controls. |

Viewport selection, weight and deformation colours are overlays, not saved vertex
colour data. Unidentified tail bits remain source-owned; they should not be shown
as named editable parameters until their consumers are proven.

UV1, vertex colours and undecoded fields explicitly report unavailable or unsupported.
Renderer placeholder UVs/normals are never used as stored values. Editing is limited by
the active format, LOD, workflow and proven output path; a missing source map keeps
exact channel edits read-only. Skin weights are also read-only when neutral appearance
uses different bone transforms: the current inverse conversion would otherwise move
saved vertices during a weight edit. A mixed-capability batch is rejected in full.
Unedited channels, materials, topology and cloth bindings are retained. Geometry-channel
edits invalidate derived tangents.

Channel operations, Undo/Redo and drafts use the existing operation types. Ordinary
draft generations keep their current format and now retain channel-operation metadata
and original PAC bounds. Ordinary neutral edits return to source coordinates at Finish;
replacement drafts retain their existing explicit neutral-coordinate state.

### Implementation ownership

`cdmw/domain/mesh/vertex_parameters.py` owns selection/numeric rules and
`cdmw/services/mesh_vertex_parameters.py` owns authoritative inspection and
candidate validation. `cdmw_vertex_inspector.rs` owns the Rust UI. The additive
`vertex_parameters_v1` capability enables the read-only `vertex_inspect` event
and atomic `vertex_edit` command. Older combinations leave the feature
unavailable. Requests bind session, mesh revision, selection revision and
topology generation. Inspection is debounced, cancellable background work with
one active request and only the newest pending query. It stops when closed and
does not publish a mesh document, advance history/revisions or rebuild materials.
Inspection errors remain local. Edits validate the entire candidate before the
existing prepared-mesh commit, preserving an existing Redo branch on rejection.

## Existing editing controls

Rust's **Visible** selection compares projected depth with a floating-point
rounding allowance, so fitted human meshes do not select the hidden back surface
through the front. **X-Ray** explicitly selects through occluders. A brush stroke
accumulates its painted path and commits one undo step.
Recording a completed selection keeps the side panels visually stable; new edits
still wait for the host acknowledgement, without briefly dimming the whole UI.
Selected controls pair the muted accent background with the theme's strong text
colour. Disabled labels stay readable; their fill, border, and interaction still
distinguish unavailable controls.

### Parts and status presentation

Parts use compact, single-line names with the full name and material on hover. Geometry
Layer names also shorten to fit, reserving room for the visibility button; hover a
shortened name to read it in full. The Inspector scrollbar has its own space, keeping
button edges clickable. The checkboxes and Visibility menu hide/show parts in the
viewport; hidden parts remain in the output, and a hidden Geometry Layer still controls
its own parts. All and Invert operate on visible parts, and selection changes update the
viewport immediately.

Duplicate and Delete target only the explicitly selected whole parts. They wait for
pending selection updates; the disabled buttons name the reason. Delete keeps at least one part, and successful structural edits
refresh the list through the same shadow history used by Undo/Redo.
Whole-Part Delete uses the current document size as a conservative capacity
bound, avoiding a disposable clone before the native transaction. Capacity
refusal leaves the current mesh and history intact. Other operations that need
a native clone retain the failing snapshot stage and native error when refused;
Python fallback stays blocked while the native core is available.

### Shell and workspace owners

`tab.py` is the stable public Qt class. Bounded `tab_*.py` owners hold shell,
Rust process/protocol, package, report, session, state, interaction, and action
behavior. Retained `.NET`/`d3d11` module names are compatibility imports and
persisted-setting adapters only; every production preview and editor process is
Rust.

`workspace.py` is the stable standalone Blender-style workspace class. Bounded
`workspace_*.py` owners hold state synchronization, skeleton presentation,
shell/panel construction, reports, interaction, and the UV canvas/helpers. Its
widgets emit action descriptors; mesh edits still execute through
`MeshEditorController` and `MeshService`. Its Validator tab renders
service/domain export validation findings; it does not inspect mesh geometry
itself. Outliner, material, UV, and skeleton panel rows are populated from the
service-backed workspace summary. Its Compare tab renders the service-backed
source-vs-edited summary and emits preview-mode requests for edited, source,
and ghost overlay views.

### Archive sessions and neutral appearance

`MeshEditorTab.open_archive_session()` is the normal entry point. A correlated,
cancellable `MeshArchiveSessionLoadWorker` reads and round-trip-validates the
exact archive bytes, creates the authoritative `MeshService` edit session, and
publishes only the current completion. An open that names no draft looks for
drafts by the SHA-256 of the raw archive bytes first; when it finds some, the worker
stops before parsing and emits `drafts_found`, and the tab's answer starts one new
load. Starting fresh never deletes a draft. `MeshEditorTab.open_session()` remains a compatibility
wrapper over this direct contract.

Archive PAC sessions resolve the same head-specific PABC neutral appearance as Archive
Browser. The embedded editor labels these meshes **neutral appearance** and uses the
reconstructed face for selection, move/sculpt operations, comparison, and Undo/Redo. The
authoritative mesh keeps the original PAC coordinates. Finish inverts each vertex's
blended skin transform before exact-writer validation and committing edits, so the game
does not apply the face correction twice. Opening and finishing without a geometry edit
preserves the source bytes.

Unreadable or non-invertible resolved appearance data reports a load/preparation error
rather than opening a falsely corrected face; meshes with no linked variation retain
their source shape. Finish or cancel this edit before importing an unrelated source
mesh. Archive Refit has its own per-asset neutral mappings, so it can load body and
armor together without applying the body's appearance transform to the armor. Free Edit
OBJ output retains the displayed neutral shape; game-asset output retains the reversible
source-coordinate mapping.

Body and armor may use different PAC slot ranges. Free Edit combines their
geometry for OBJ output without requiring a shared rig, retaining up to eight
original influence lanes in the session. Exact PAC output preserves each
asset's original skin bytes, including references beyond its attached PAB's
bone count; changed weights still require the explicit safe weight operation.
Rigid accessories need no character appearance mapping. When no complete PAC
palette resolves, archive loading retains source geometry and reports that
character appearance and named weight editing are unavailable. Other appearance
decode errors still stop loading. Rejections include the available zero-based
mesh/vertex coordinates and expected/actual values in Activity and Log.

### Scripted edit sessions

`MeshEditorTab.open_mesh_session()` opens a scripted in-tab edit session for a
`ParsedMesh` without starting Archive Browser UI. It creates the same authoritative
service session and embedded Rust shadow workflow as an archive open; it does not build
a Vortice authoring package. `MeshEditorController.native_update_for_result()` is
native-payload-only; Python mesh-based preview packing is explicit archive-only code
behind `legacy_python_update_for_result(...,
allow_archive_legacy_preview_rebuild=True)`. `MeshEditorTab.open_mesh_file_session()`
opens a supported PAC/PAM/PAMLOD file through `MeshService.load_mesh_file()` before
entering the same standalone edit session path for scripted callers.

UI callers should use `MeshEditorTab.open_mesh_file_session_async()`, which runs file
IO, parsing, and service session creation in `MeshFileSessionLoadWorker`, then attaches
the controller and already-loaded mesh on the UI thread. `tab_rust_editor.py` owns the
only production editor route, with process startup, protocol handling, diagnostics, and
shutdown in `tab_rust_process.py`. `tab_archive_material_context.py` owns correlated
archive material requests; `tab_direct_output.py` owns the direct output actions. The
retired `mesh_editor_backend` preference is ignored and no engine selector is built.

Before loading a mesh, CDMW validates the bundled `cdmw_mesh_lab.exe`; a missing or
incompatible package blocks the open with a visible reason and never falls back to
Vortice.

### Rust startup and shadow session

After the authoritative archive `MeshService` exists, CDMW starts `cdmw_mesh_lab.exe
--cdmw-session <manifest> --embedded-parent-hwnd <decimal>`. Rust creates one
undecorated winit/wgpu child containing the complete editor UI. `rust_host.py` verifies
the reported HWND belongs to the launched process, attaches it to the native Qt host,
and synchronizes resize, show/hide, focus, DPI/screen changes, and Qt `WinIdChange`
re-parenting. Failure terminates the owned process, leaves no detached window, and
offers Retry from a fresh shadow.

The child uses a dedicated native surface beneath the loading/result pages, so GPU
initialization cannot cover the loading page with a blank window. The New Item and Mod
Management hosts retain that page until their first rendered state; an asynchronous
paint request lets the covered child produce that first frame. The compiled Rust UI
emits the merged `cdmw_rust_mesh_editor_control_contract_v2`; every enabled row has a
compiled UI and dispatch anchor, while every disabled row carries a reason. It has no
Vortice contract input or build-time Vortice probe.

Standalone Rust Lab modes remain independent. The five direct output buttons use
explicit normal, hover, pressed, and disabled states. Validation-gated outputs and
receipt-gated restore stay visibly unavailable until their prerequisites exist. The
session-state bridge carries one explicit output policy: **Exact Game Asset**, **Free
Edit/Rebuild**, or **Read Only**. Exact PAC/PAM/PAMLOD LOD0 sessions show only
writer-safe actions, disable operations whose result cannot preserve protected records,
expose the exact reason in help, and still defer the final decision to the writer and
validator. Higher unproven LODs do not silently enter the exact policy;

Free Edit may author the active higher LOD only to a new validated OBJ/MTL destination.
Imported OBJ/FBX/DAE/glTF sessions likewise require the user to choose a new output
folder before proven non-exact topology tools appear. MeshInfo and unknown formats
remain read-only for selection, inspection, comparison, and safe export. The Python host
and resident forms reject the same unavailable command before mutation.

In **Output**, active Free Edit sessions show **Choose output folder...**
until a destination is configured, then **Change output folder...** with the chosen
path. This also works for imported meshes opened from Create New Item, which already
start in Free Edit. The picker chooses the parent of a new package folder; existing
destination validation still applies. Cancelling the picker keeps the current
destination. Selecting a folder does not export the mesh. Every export makes a new
folder: once a package is in the chosen one, the next goes beside it as `<name>_2`,
`<name>_3` and so on, so editing, Finish and Resume stay available after an export.

Integrated Rust authoring owns a disposable shadow `MeshService` under a single session
directory. The preparation worker creates that isolated mesh once and the shadow service
adopts it directly; it no longer performs two additional full-mesh clones before the
helper can start. Protected channels, Geometry Layers, object transform, output state,
provenance, and the native Morph & Refit runtime remain isolated from the authoritative
session. The initial channel file references geometry already stored in `document.bin`
instead of writing a second positions/normals/UV/index copy.

Revisioned local gestures and typed asynchronous service commands update only that
shadow. Candidate payloads are consumed, superseded state files are pruned after safe
replacement, generated layer and morph-profile trees are independently bounded, and the
complete owned tree has an aggregate limit. Path escape, hash, length, unexpected-entry,
stale-generation, replay, and out-of-order checks fail closed.

Runtime snapshot restore and cleanup support Windows temporary folders redirected
through directory junctions, including Finish Edit Mesh. Snapshot location, length,
and checksum validation remain mandatory.

### Authoring geometry transport and derived state

New authoring packages publish geometry as `mesh_document_binary_v1` and require the helper capability with that name. The first document is `document.bin`; acknowledged updates use `state-<revision>-<10 lowercase hex>.bin`. The reader also accepts the existing JSON document contract. Archive Preview retains its explicit JSON/Preview Core paths. An unsupported binary version or incompatible helper is rejected before loading the document.

#### Binary document version 1

The 16-byte little-endian header is `<8sHHI>`: magic `CDMWMSH1`, version `1`, flags `0`, and the UTF-8 metadata length. Metadata is bounded to 16 MiB and uses schema `cdmw_mesh_document_binary_v1`. It retains format, source SHA-256, parser, LODs, part names/materials, source ranges, layouts, warnings, and reported LOD count. Each numeric channel has a descriptor containing `dtype`, `components`, `count`, `offset`, and `byte_length`.

| Channel | Wire scalar | Components |
| --- | --- | --- |
| Positions, normals, shader masks | Little-endian float64 | 3 |
| UV0 | Little-endian float64 | 2 |
| Triangle indices | Little-endian uint32 | 1 |
| Current source vertex indices | Little-endian int32 | 1 |

Array order within each part is positions, normals, UV0, triangle indices, source vertex indices, and shader masks. Offsets are relative to the first byte after metadata. Spans must be contiguous and consume the file exactly; size multiplication, offsets, counts, scalar widths, and schema fields are checked before allocating decoded arrays. Existing native geometry validation remains authoritative, including finite float32 values, valid triangle indices, and shader mask bounds. Partial/empty normal and UV arrays and signed source mappings retain the existing native admission rules.

Float64 transport preserves the Python values until the existing Rust float32 rendering boundary. Fractional shader masks and negative source mappings retain their values. Original-relative PAC provenance, skin weights, tangents, and UV1 continue through `channels.json`, whose geometry reference points to the matching document.

The structural fingerprint is versioned with the transport. SHA-256 starts with `cdmw_mesh_document_binary_v1` plus a zero byte and the uint32 LOD count. For each LOD it includes uint32 level and part count; for each part it includes uint64 position/index counts followed by raw position and index bytes. The consumer verifies it before float32 conversion. The outer file reference independently verifies SHA-256 over the entire document, including metadata and every channel.

#### Publication and caching

Documents retain the owned-session path, root identity, exact byte length, SHA-256, and total submesh-count checks. The payload limit remains 512 MiB and the aggregate session limit remains 768 MiB. A complete replacement is installed atomically before obsolete state documents are pruned, preserving the last usable recovery document if preparation, capacity checks, or publication fail.

Each authoring session retains one immutable prepared geometry encoding. Capacity preflight and publication reuse those exact bytes only after the same prepared mesh successfully commits against its captured revision and unchanged channel identities. Cancellation, stale revisions, malformed candidates, and failed admission discard pending bytes. State-only changes can retain the current geometry encoding; unknown service revisions invalidate conservatively. Closing the session releases its derived caches.

Inspector caches track geometry and weight revisions separately. Selection, layer presentation, and active-bone changes refresh their small response fields while reusing verified static skinning summaries and bounded influence rows. Immutable original PAC row/palette checks are keyed to their source and rig identity. Weight, topology, rig, provenance, and policy changes invalidate the affected results. Island discovery also follows position changes, since coincident seam positions affect connectivity; it does not hash entire position/index arrays on every inspector update.

#### Native working meshes and textures

Smooth uses the working mesh's immutable, sorted vertex adjacency. Topology changes rebuild
that graph; compatible authoritative attribute updates reuse it. The initial authoring
load constructs the selected LOD's editing graph while retaining all authoritative LOD
geometry. An uncached LOD is constructed on the bounded loader with shared immutable
source data. The current scene remains usable until a result with the matching source
and generation is accepted; cancellation and newer requests discard stale results.
Parked LODs retain their own history, and an authoritative document replacement invalidates
inactive graphs when required.

Decoded DDS payloads have shared immutable ownership. Material mappings and role-specific
interpretation remain separate, while remapping and document refresh avoid copying the same
CPU texture data. Queued loaders and installed scenes retain only their own live references.


### Theme and input handling

The embedded child receives CDMW's active semantic palette, explicit light or
dark variant, UI and data font sizes, scale, and density before reveal and after
every live appearance change. Rust maps those roles to its panels, fields,
buttons, selections, warnings, and disabled states instead of inheriting the OS
theme. The session bar, camera strip, left tools, Parts, Layers, and History are
split into named compact groups so controls remain scannable at constrained
sizes.

Control kinds stay visually distinct in every theme, derived from that theme's palette:

- **Disabled** controls fade as far as the theme's own disabled button text (as the
  host app draws it), never below 4.5:1, so they read as unavailable but stay legible.
- The **recommended next action** fills with the accent and uses the palette's
  `accent_text`. **Destructive** actions (Delete, Clear Refit) carry the theme's error
  colour. **Selected** toggles and tabs use the soft accent.
- **Values** are drawn as entry fields, like text boxes, apart from the buttons and
  increment menus beside them. **Sliders** show a rail in the control outline colour
  (at least 3:1 against the panel) filled with the accent up to the value.
- Fixed status colours (body, garments, ready, warnings and errors) keep their hue
  but are darkened or lightened to 4.5:1 on light themes. Colour legends show the
  true viewport colour as a swatch beside normal text.

`cdmw_ui/theme_readability.rs` checks these rules for every application theme using
`tests/fixtures/ui-theme-palettes.json`; `tests/test_mesh_rust_embedding.py` fails
when that copy differs from `cdmw/ui/theme_schemes.py`.

### Local gestures and history

The Inspector's **History** tab lists confirmed actions in order. Click a row to
select it without changing the model, then right-click **Undo from here** to undo
that action and every later action. Undone entries remain in the list with hollow
markers and dimmed labels. Right-click **Restore through here** on an undone entry
to restore the intervening actions, including that entry. Numbers distinguish
repeated action names. A new edit after undoing replaces the redo branch, just as
with the existing Undo/Redo buttons.

History navigation waits for each confirmed Undo/Redo result before continuing.
Controls are disabled while edits are pending, and a failed restore or expired
history entry stops at the last confirmed state. These controls use the current
editing session's retained history; they do not replay or remove isolated edits
out of order. `cdmw_history.rs` owns the list and traversal; the existing host
history still restores geometry, selection, profiles and other editor state.
Morph & Refit snapshots retain the earlier native actions needed to cross between
body controls, fitting and ordinary mesh edits in both directions. Their retained
native data counts toward the existing history memory budget; a new edit after
Undo still discards the previous Redo branch.

Select, Move, Rotate, Scale, Grab, Smooth, Inflate, and Pinch execute locally in Rust.
Completed viewport drags submit only changed vertex attributes, including the normal
one-ring, instead of copying and serializing every Part's geometry. Revision, payload,
topology, capacity, export validation and one-entry shadow history remain enforced.
The v1 candidate accepts sorted, unique per-Part `vertex_indices` for sparse updates;
position and supplied normal/UV rows follow that index order. Such updates cannot
create missing attribute channels or carry topology/source-vertex changes. Every Part
still has a candidate slot, and unchanged slots contain empty updates. Legacy full
candidates remain accepted. The existing base revision identifies the geometry to
which each delta applies.
Selection is acknowledged with a selection-only command; it never sends geometry
channels. Geometry candidates preserve original channel values when their Rust `f32`
representation is unchanged, including fractional PAC values. Whole-part translation
preserves authored normals; rotation and nonuniform scaling transform them without
replacing custom shading with face averages. Partial-part deformation still updates
affected geometry normals. Selection, bone choice, output policy, and layer presentation
changes leave resident geometry loaded.

**Sculpt > Bend** holds point **1** while you drag point **2**. Select the whole rope
Part or island, click the fixed end, then drag farther along that section. For a
vertex-region selection, use X-Ray to include its back side. **Reset anchor** lets you
choose another fixed point. The first click creates no history entry; release commits
one Bend entry, and Esc, focus loss or viewport resize cancels an unfinished drag.

Bend follows only the selected connected component in the anchored Part. Exact
coincident seams in that Part connect; nearby or other Parts never enlarge the scope.
The fixed side stays in place, while circular bending rotates cross-sections without
scaling and retains the centreline's arc length. The endpoint follows a constrained
curve and may stop short of the cursor. Tight bends are limited to avoid collapsing
the inside. This is intended for elongated sections, with enough lengthwise segments;
it does not add geometry or solve collisions, knots or arbitrary branching shapes.
Undo and Redo use the existing validated Mesh Editor history.

Geometry updates reuse successfully uploaded textures when their ownership is unchanged
and retain the Bones overlay preference. Numeric transform steps use the same revisioned
transaction lane. Inflate uses signed strength, where positive values inflate and
negative values deflate, and face Extrude sends an explicit world-X, Y, or Z offset.
Cleanup, mirror, normals/tangents, UV0, bone selection and skin-weight editing are
strict typed `MeshService` commands with explicit selection, allowlisted arguments,
output-policy checks, disposable candidate preflight, and shadow history.
Adjust/Normalize require explicitly selected Vertex elements;

Transfer from Original may restore the immutable source skin channels into an unskinned
working mesh from selected vertices or Parts. Loop Cut count/factor, Refine Smooth
strength/passes, and Weld distance are carried with typed topology commands. Successful
no-op results and host diagnostics are shown instead of claiming that an edit completed.

Deleting the last vertices in a Part retains its empty slot in the editing session.
Other Parts keep their source and material identities, and Undo/Redo restores the
deleted geometry, including after Finish. Exact PAC output suppresses a fully deleted
source Part at every stored LOD, retaining its descriptor and material slot as a tiny
valid draw with matching source skin/cloth bindings. Other Parts' LOD records remain
unchanged unless explicitly edited. This output representation never populates the
empty editor slot. Missing deletion provenance, unsupported layouts and bounds that
cannot represent the tiny draw still block export without closing the session or
discarding edits.

Morph & Refit hydrates the selected bound garment's saved
enabled/mode/intensity/clearance values before applying a change; profile creation
exposes its rule, axis, amount, feather, falloff, and mirror inputs instead of creating
a hard-coded deformation.

Geometry Layer Copy/Paste names the required selection and output route, and layer
visibility removes hidden Parts from both rendering and picking. Selection spans every
visible layer, as it does for Archive Refit assets; the active layer receives Rename,
Up/Down, Delete and new Parts, and activating a layer keeps the selection. Hiding a layer
drops only its Parts from the selection.

Copy, Paste New Layer and layer Delete work in **Free Edit** with an output folder and
in **Exact** output of a PAC at LOD0; the host refuses them elsewhere before anything
changes. Free Edit leaves hidden layers out of its package. Exact output keeps the
source file's Part list, so at validation and output each pasted Part is folded into the
game Part whose vertex records it copies (`cdmw/modding/mesh_pac_paste_fold.py`): every
copied vertex reuses its source record, so skin, cloth and protected bytes are exact and
only position, UV and normal are authored, and every copied face must match a face of
that Part. The fold is recorded as a `paste_copies_topology` operation and written by the
exact LOD0 topology writer, so the copy appears only at LOD0; lower LODs stay unchanged.
Hiding a layer in Exact changes the view only, as for **Include**; delete the layer to
leave its copy out. A copy is refused, with its name and reason, when it spans two game
Parts, has edited weights or another material, has faces that are not copies, holds
vertices without a game record (Loop Cut, Subdivide), or extends outside its game Part's
stored bounds, which the exact writer never widens. Returning to Exact from Free Edit is
allowed only while every added Part folds and no source Part was removed. Archive Refit
keeps the Free Edit requirement. In a single .pac, .pam or .pamlod, what the exact
writer refuses is rebuilt instead (see **Mesh commands on one file** below). Bevel/chamfer, UV1 and a 2D UV workspace, normal-direction or edge
extrusion, sculpt symmetry, and full layered/dye material composition remain open rather
than being presented as functional controls. Weight touch-up and a display-only pose test
are in Rig & Weights; the saved mesh is never posed.

### Skeleton lookup and Rig and Weights

Archive PAC sessions resolve a matching PAB automatically from the same archive index,
using the original PAC's bone references as well as descriptor and family matches,
before attaching it to the shadow service. The current Archive Browser passes its
prepared per-asset dependency snapshot into the session instead of relying on legacy
global indexes. Queued opens and draft resumes retain that snapshot for both skeleton
and material lookup until the session closes. The PAB is a separate skeleton dependency;
the PAC's vertex weights alone do not contain the named bone hierarchy.

The Rust window has no manual PAB picker. Rig & Skin Weights reports the actual
automatic-resolution failure (including missing dependencies, ambiguous matches, and
invalid or empty skeletons) and keeps weight editing disabled until the exact PAC LOD0,
palette, source-map, and record-layout requirements are satisfied.

Rig & Weights has its own icon in the tool rail, after Cloth and Jiggle.
It was hidden from 2026-09-07 to 2026-11-08 with no recorded defect and returned
with the replacement weight choices below.

In a replacement session, imported parts whose rows fit a new six-lane PAC record
(`replacement_skin_part_safe` in `cdmw/modding/mesh_pac_skin_contract.py`) are
editable too; `_rust_skin_weight_capability` lists them as
`replacement_submesh_indices`. Their edits change the working rows that the
replacement writer encodes and add no exact-record operation. Transfer from
Original samples the original part at the same index. Vertex Parameters still
edits exact original records only and points imported parts to Rig & Weights.

Rig & Weights identifies the loaded mesh, named Parts, and automatically attached PAB.
Its searchable bone chooser (see Bone list and picking below) shows a labelled gold
marker on the active bone. Bone inspection preserves the edit selection and camera; **Frame bone** and
**Frame influence** provide explicit navigation. **Weight colours** displays the active
bone's resolved influence on visible surfaces using a labelled blue-to-gold 0–100%
scale, independently of orange edit-selection highlights and saved materials. **Select
influenced vertices** replaces the edit selection with positive-weight vertices in
visible Parts, including their rear vertices.

Hidden Parts remain excluded. Selected weight details are collapsible below the
controls. Missing mappings and oversized or invalid display data show an unavailable
reason rather than a partial or guessed influence. Skeleton lines use mesh-space bind
positions, not the PAB's parent-local offsets. Inspection works on the bind rig. The
sections below add palette-aware bone choice, diagnostics, a touch-up brush, cleanup,
reference transfer and a display-only pose test; none of them can pose the saved mesh.

#### Palette boundary

PAC influence slots address the mesh's own bone palette, not the PAB's bone list (see the
research reference, section 5.2). Every Rig tool works inside that boundary and refuses,
with a reason, whatever would cross it.

- A bone is **editable** only when the PAC's resolved palette stores it. Choosing or
  weighting a `.pab` bone outside the palette is refused. Adding a bone to a palette is not
  a Rig tool; **Add Bones to Model (Experimental)** in Import Replacement is the separate,
  opt-in route.
- A vertex record stores up to six bones, or four on a cloth-bound record. Every operation
  packs each row to its own vertex's capacity as one to six unique positive weights that
  sum to 1. Adding a bone to a vertex that already holds the most its record stores is
  refused; transfer and prune keep the strongest influences instead.
- Original parts keep the exact-PAC record proof: the service fingerprints each changed
  row by original vertex identity, and a row outside the 40-byte record contract rolls
  the whole edit back. Imported replacement parts take new six-lane records and edit their
  working rows, with no original record to prove.
- A worn set keeps one palette per PAC. A bone is editable when any piece stores it (its
  slot differs per piece, so the list shows none), each operation runs per piece against
  that piece's own palette, and diagnostics classify each piece against its own records.
- Bones are matched by name when weights move between meshes (mirror, symmetry, reference
  transfer, donors). A bone the receiving palette lacks is dropped and reported, and a
  vertex left with no usable bone refuses the transfer.

Pure rules live in `cdmw/domain/mesh/rig_weight_ops.py` and `weight_transfer.py` (see the
mesh domain README); the host work is `cdmw/services/mesh_rust_rig_tools.py` and
`mesh_item_set_weights.py` for worn sets.

#### Bone list and picking

**Active bone** lists the skeleton in hierarchy order, indented by parent. **Search bones**
filters by index or name. Three filters choose the rows:

- **Editable (In PAC Palette)** (the default): bones this PAC stores weights for.
- **All .pab Bones**: every bone of the attached skeleton. A bone outside the palette
  shows **not in PAC**, and hovering it gives the reason.
- **Weighted Only**: bones that move at least one vertex of this mesh.

A palette bone shows its PAC slot and its vertex count. **Pick bones in viewport** makes a
click on a bone point choose the active bone; turn it off to select vertices again. A
helper that does not report palette membership shows the plain list without filters.

#### Weight diagnostics and the vertex table

**Check weights** has four one-click selectors with live counts. Its heading shows how many
vertices need a look:

| Selector | Selects |
| --- | --- |
| **Zero-Weight** | Vertices no bone moves. |
| **Unnormalized** | Vertices whose weights do not sum to 1 within 2%. |
| **Over-Cap** | Vertices with more bones than their record stores (6, or 4 when cloth-bound). |
| **Cloth 4-Slot** | Cloth-bound vertices, whose record stores four bones. |

A selector is disabled at zero. The lists are bounded at 131,072 vertices; beyond that
selecting takes the first part and a note says so.

**Vertex weights** is a closed card with a paged table (32 vertices a page, **Previous**
and **Next**) of at most the host's 256 summarised rows. Each row shows the vertex's
influences, total and its **cap 6** or **cap 4**; invalid rows are tinted. Typing a
weight on a bone sets it and the vertex's other bones share the rest. Each such edit is one
Undo step, with the record proof above.

#### Touch-up brush and cleanup

**Paint weights** and **Selected vertices** are for quick fixes; **Paint Weights in
Blender...** is for heavy painting.

- **Add weight**, **Subtract weight**, **Set weight** and **Smooth weights** are
  viewport brushes (**Brush size px**, **Brush strength**, default 0.1). Add, Subtract and
  Set act on the active bone; Smooth blends each vertex with its neighbours. A stroke
  sends one `rig_paint_stroke` request and is one Undo step, like the cloth brush, and
  another tool or selection mode ends the brush.
- **Auto-Normalize** (on by default) keeps the active bone's value and shares the rest
  among the vertex's other bones. Off, every bone is rescaled together. Weights always sum
  to 1 either way.
- **L ↔ R symmetry** paints the mirrored vertices with the mirrored bone as well. It is
  refused when the mirrored bone is not in the PAC's palette. Vertices with no mirror
  partner on the other side are left alone.
- **Smooth Selected** blends the selected vertices' weights with their neighbours
  (Laplacian, strength from **Brush strength**).
- **Set / Flood** gives the selected vertices the flood weight (default 1) for the active
  bone.
- **Prune Tiny** removes influences below the threshold (default 0.01, at most 0.5) and
  renormalises; each vertex keeps at least one bone.
- **Mirror L → R** and **Mirror R → L** copy one side's weights onto the selected
  vertices of the other side, swapping left and right bones by name. Select vertices on
  the receiving side; the rig's left and right must be distinguishable, and the mirrored
  bone must be in the palette.

Cleanup acts on the explicit selection, and each operation commits one Undo step.

#### Transfer from Reference

**Transfer from Reference** copies weights onto the selected vertices from the nearest
surface of another source (nearest-surface sampling of the donor's triangles, blended
across the face). Choose the source:

- **Reference Part** (shown with two or more weighted Parts): another open Part, such as
  the body under a garment, or another PAC of a worn set. It must not be a receiving Part.
- **Donor PAC from Game Archives...**: a `.pac` in the loaded game archives, through the
  archive picker Cloth's collision input also uses. The helper reads only the picker's
  prepared copy, checked by size and SHA-256.
- **Donor PAC File...**: an extracted `.pac` on disk. Both outside donors are limited to
  64 MiB and 250,000 faces.

An outside donor's palette must resolve against this mesh's skeleton, so choose a donor
made for the same rig; otherwise the transfer is refused. Bones are matched by name, the
receiving vertices are compared with the donor in game coordinates, and a worn set sends
the transfer through each piece's own palette. If the selection is too far from the donor
(95th-percentile distance above 5% of the donor's bounding-box diagonal) the transfer is refused instead of
guessing. The nearest-surface search is the brute-force answer culled by a centroid bound
(`nearest_surface_samples`), so a body-sized donor against a whole garment takes seconds.

#### Pose test

The **Pose test** group bends the mesh by a pose to check the weights. It is display
only.

- **Pose preview** shows the posed mesh. **Turn X**, **Turn Y** and **Turn Z** (±180°)
  turn the active bone; **Reset bone** and **Reset all poses** undo turns. Turning off
  Pose preview also stops a playing clip; the pose and clip are kept.
- **Test poses** are Rest, Idle, Arms Raised, Crouch, Walk Stride and Weapon Swing, the
  same table and names Blender Bridge uses (`stress_poses.py`). Here they are always the
  rule-based turns, never a frame sampled from a game clip. Morph & Refit's **Pose-test in
  Rig** (Cross-Body Port) opens this page with Pose preview on.
- **Load .paa clip...** loads an extracted `.paa`; **From Game Archives...** picks one from
  the loaded game archives without extracting it. Loaded clips show **Play** or **Pause**,
  **Scrub** and **Clear clip**. A playing clip keeps stepping without pointer input and
  Pause works while a frame is in flight. A clip with no tracks for this rig's bones is
  refused. Clips are limited to 64 MiB.
- Pose preview shows one PAC at a time: in a worn set, open one piece. It is limited to
  262,144 vertices.

The posed positions travel as a display-only `rig-pose.json` in the session folder. The
working mesh, selection and every edit use the bind pose, and Finish, Export Mesh, Edit /
Paint Weights in Blender, drafts and Build Mod keep writing the bind pose.

#### Paint Weights in Blender, drafts and AI connections

- **Paint Weights in Blender...** sends the mesh through Blender Bridge as **Edit in
  Blender** does (same Blender requirement, blocked with the same reason), with a start
  hint: the add-on opens Weight Paint on the active bone's vertex group. The package is the
  bind pose. Return it with Blender Bridge's Review and Apply; the PAC palette and 6 / 4-slot
  checks run again then. Opening Weight Paint is a convenience only: anything the Blender
  cannot do leaves the scene as loaded.
- Rig edits are ordinary history: they survive a Mesh Editor draft and a `.cdmwproj`
  `mesh_draft` reopen.
- AI connections: `mesh.weights` also takes `set_weight`, `paint_stroke`, `smooth_weights`,
  `prune_weights`, `mirror_weights`, `transfer_reference_weights` (an open Part, `donor_path`
  or `archive_path`) and the preview-only `pose_preview`, `pose_set_rotation`,
  `pose_reset`, `pose_apply_preset`, `clip_load` (`path` or `archive_path`), `clip_clear`,
  `clip_playback`, `clip_scrub` and `clip_step`, with typed shapes. A bare `source:
  archive` is refused, because no one would answer the picker. `mesh_panels` shows
  `rig_diagnostics` and `rig_pose`. The four earlier weight commands are unchanged. A
  helper that does not announce the `host_rig_tools_v1` hello capability refuses the new
  actions before they are sent, because an older helper closes on an unknown command.
  `coverage.json` lists every host command.

#### Rig evidence and limits

Evidence is source and owned-fixture tests (including the 6 / 4 caps, the record proof,
worn sets, drafts and the bind-pose output), headless Rust UI tests, and one background
Blender 5.1.1 run proving Paint Weights in Blender opens Weight Paint on the bone's vertex
group and still sends cleanly. That run proves the add-on's load path, not the windowed
timer of an interactive Blender. Nothing here is in-game deformation proof: a posed
preview is CDMW's own skinning of the bind rig, clips are played through CDMW's preview
clip parser without the game's animation graph, and Pose test results do not show how
the game deforms the item. Weight quality, rigid-piece choices and cloth behaviour in game remain
for you to test.

### Morph & Refit workflow

Finish or cancel a slider capture before saving a draft. Presets need the same
slider set and compatible ranges. If a slider has been added, save a new preset
for that profile. Renaming a slider to an existing name is blocked. When the
authored body cannot be loaded, Fit reports the fallback to the current body
and clears the previous reference and its weight transfer in one Undo step.
In Build Mod, Restore clears an unfinished jiggle part selection.

**Morph & Refit** opens in the panel beside the tool rail. Click its icon to open or
close it; closing returns to Orbit navigation. It opens directly to
**Setup**, with **Fit**, **Shape** and **Saved** tabs. Arrows between Setup, Fit and
Shape show their order; Saved stands apart. **Part colors**, **Island colors** and
**Open Parts on hover** are in the **⋯** menu above the Parts list. The selected tab, nested page
and drafts stay available when returning from another tool. Closing the panel
preserves geometry and selection.

Each page fills its recommended next action with the theme accent, and only while that
action is enabled. The same emphasis marks **Bake** while a preview is active, a pending
**Apply**, a ready **Add Slider** and, once there are edits, **Finish Edit Mesh**.

**Setup** follows **1 · Body**, **2 · Garments**, and **3 · Bind to body**. Completed
steps show a tick and the current step uses the accent colour. Without a body, step 1
explains its two routes and highlights **Load body...**; the next actions are then
**Select garments**, **Bind selected garments** and **Continue to Fit**.
Load and selection actions sit with their role. **Use loaded parts** retains per-asset
body assignment and **Set body from selection**; **Choose Parts** retains the named
Part checkboxes and **Open Selection tool**, without an inner scrollbar. Long names
remain on one line with the full name on hover. Binding uses the explicit selected
garment set; **Continue to Fit** becomes available once garments are bound. **Clear
Refit** remains separate from preview Reset and Bake.

**Fit** starts with **Fit all enabled garments**, whose scope is independent of the
settings selection. It is highlighted unless settings await Apply or a preview awaits
Bake. **Review parts** opens the compact **Choose garments** list;
rows show each Part's name on the left and its mode or **Skip** on the right. Click a name to highlight that Part and edit
its settings; Ctrl-click selects several. **Adjust garments** has one **Editing**
scope and one Apply action, targeting either selected garments or all bound garments.
Choosing a garment switches the editor to the selected scope. Clearing a selected
scope disables Apply; it never silently expands to all garments. **Fit as** offers
Flexible, Rigid component, legacy Offset follow and Skip. **Skip**, or clearing
**Refit enabled**, excludes the targets while retaining their mode and settings.

At 0% Tightness, local clearance repairs favor widening a Flexible hem around the
body over sliding it toward a narrower waist. Rolled and tilted openings retain
their contour. Deliberate tightening and protected areas keep their existing
controls, and unresolved contact or strain still refuses the fit.

**Restore fitting shape…**, at the end of Fit after **Check current fit**, previews
positions from an explicitly chosen matching
unbaked PAC when an earlier Bake or saved fit has damaged the garment's shape.
Select the garment Parts or whole mesh islands first, then Bake or Reset any
current preview and apply pending fitting settings. The source must match the
loaded source's vertex, triangle, UV and skin identities; names or nearby positions
alone cannot establish a match. Unsupported or ambiguous edited topology refuses
restoration. Included selected surfaces are restored; excluded Parts and island
faces, unused vertices, unselected sculpting, materials and fitting settings remain
intact. The preview lists its source, SHA-256 and selected scope. **Apply** records
one undoable edit; **Cancel** restores the preceding geometry and history. Finish
and conflicting edits wait for that choice, and an unapplied preview is not saved
into a draft. Restoration does not infer the lost shape from an already baked PAC.

Tightness and Clearance stay visible. **Follow body shape** contains **Body-shape
following %** (the former Intensity control). **Body region**, **Local influence**
and **Check current fit** open directly from their headings. Region and influence
headings show existing restrictions and masks even when closed. Optional sections
retain their open state while using the tool. **Create body slider** is in Shape.
**Shape** offers **Body**, **Sides** and **Sliders** pages for coordinated controls,
paired adjustments and manual values. When **Create body controls** is unavailable,
Body states why. **+ Create** opens **Procedural** or **Sculpted**
creation; **Edit slider** opens its procedural fields directly. Procedural creation
warns in amber until a Part or region is selected, and Rule, Falloff and Mirror show
their labels rather than stored values. Sculpted creation
captures a neutral body and the edited target shape. Each slider can also own a
separate outfit correction. **Saved** separates **Profiles**, **Presets** and
**Fitting setups**, including existing import, export and matching-setup actions.

**Reset** and **Bake** remain below the scrolling content in every tab and panel
presentation; an active preview is labelled in amber. Once nothing is pending and the
session has edits to keep, the strip names the next steps: **Finish Edit Mesh** at the
top right, then **Build Mod** on the accepted page, or Finish alone for a Free Edit
package. A pending sculpted slider replaces them with **Save slider** and
**Discard base**; an outfit correction shows **Save correction** and **Cancel**.
Restoring a fitting shape shows **Apply** and **Cancel** in the same strip, with
the source and selection details in the scrolling area.
Tab navigation remains available while these operations are pending, while conflicting
actions stay disabled. Correction comparison also remains accessible in this strip.

Slider definition labels and fields use separate rows to fit the panel without
horizontal clipping. Short windows scroll vertically. The preview warning means that topology and definition changes are locked
until Reset or Bake; it does not mean the topology is incompatible.

Framing a small selection retains the complete mesh's camera clipping range.
Scrolling a panel cannot carry camera zoom into a later viewport click.

#### Asset roles and catalogue browsers

**Setup** lists loaded assets under their body or garment role: the file name (full
path on hover), then how many of its Parts belong to that step, such as **1 Part**,
**1 of 2 Parts** when one file holds both body and garment Parts, or **2 Parts · not
assigned yet** before a body is chosen. Morph & Refit counts use the singular for one
Part or garment. **Set as body**, inside **Use loaded parts**, assigns only
that asset's Parts as the driver. **Load body...** (it also offers **Other Body Source**, see Body sources and worn sets) and **Load garments...** open the
loaded game archive catalogue with search,
paging, and source previews. Choosing a body assigns its Parts as the driver; choosing
armor adds and selects its Parts ready for binding. No Free Edit or external mesh file
is required. The panel lists loaded files separately from the assigned body driver and
bound armor/clothing.

Both browsers search the same catalogue: the chosen role determines what the
mesh does. Body is the shape driver; armor is the garment that follows it after
binding. If you load armor before assigning a body, the initial mesh becomes
the body driver, including when an existing Morph profile has no assigned driver.
If you started with clothing instead, Load body assigns the
new body while keeping the original clothing available for selection and binding.

The catalogue comes from the archive workspace, including when Mesh Editor is detached
into its own window. Cancelling the picker or failing to open the catalogue leaves the
editor session available for further commands. The picker puts the searchable archive
list on the left and a taller combined preview on the right. The current target and
selected source share one view in their original archive coordinates, preserving their
relative size and position.

Each has its own **Solid** or **Wire** display choice. **Load garments...** starts with a
shaded, untextured solid target and wire armor; **Load body...** starts with a solid
body source and wire target. Wire edges overlay solid surfaces, including hidden edges,
to make overlap visible.

#### Combined preview and source identity

The combined preview uses the interactive 3D viewport: Alt/Ctrl-drag to orbit,
Shift-drag to pan, and scroll to zoom. **Reset view** restores the shared
framing. Each model keeps its Solid/Wire choice while the camera moves. Display
changes reuse decoded meshes and retain the camera; resizing does not decode or
rebuild the scene. It shows the original archive geometry; live edits and refit
results are inspected in the main editor viewport.

Archive sources keep their own original bytes, Part mappings, palettes, and archive
paths. Each neutral appearance uses its own reversible mapping; Finish restores each
asset's source coordinates before validation and writing. Drafts retain those mappings
in the version 2 refit record and can still load version 1 records. Added meshes retain
their resolved textures and layered material data across loading, Undo/Redo, Bake,
Finish, and reopening.

New archive-refit draft generations own checksummed copies of their DDS and decoded
layer images (up to 512 MiB combined), so clearing the preview cache does not remove
their textures. Missing or damaged draft files reject that generation before it replaces
the loaded geometry. Older drafts still open, with a warning when their cached material
files are missing; reopen the source meshes to reload those textures. Adding an asset
reuses the existing owned textures and compiles only the incoming asset's materials.
Archive loading also reuses geometry during read-only validation and avoids redundant
temporary topology and history snapshots. Per-asset source checks, independent export
copies, and the reversible load remain in place.

Generated support maps use bounded array decoding and fast, lossless PNG compression;
material ownership and texture pixels are preserved. Geometry, rig dependencies, and
materials prepare off the UI thread before one undoable publication. Cancelled, stale,
duplicate, invalid, or oversized sources leave the edit unchanged. Rejected material
preparation also leaves the session material cache unchanged, so another valid archive
import can proceed after a size, write, or cancellation error. Reset or Bake before
loading; Clear Refit first if garments are already bound.

Archive refits preserve the original topology and allow selection across all visible
loaded assets.

#### Body selection and garment binding

**Select body** selects the assigned driver Parts; it does not open another
file. Its highlighted state shows when the body is already selected.
**Select garments** selects non-body Parts even before they are bound. It stays
disabled until the body is assigned, so an unassigned body cannot be included.
When only a body is loaded, **Load armor...** opens the archive browser directly.
Refit setup appears immediately after the meshes, with one compact next action.
The Rust control messages carry slider metadata, status and counts. Full weighted
vertex scopes, target deltas, corrections and masks stay in the host for editing,
saving and export.

Select clothing/armor Parts and bind them. **Create body slider** selects the driver and
opens the slider creator in view when no shape sliders exist. Custom regions can still
be selected with the Selection tool. The panel rejects overlapping roles and setup
changes during an unbaked preview. The initial-binding warning records distance at
bind time; it is not a measurement of the current fit. Binding
replaces the garment set; select every garment that should participate.

Surface, Offset follow and Rigid component modes retain each garment's enabled state,
body-follow intensity, Tightness and clearance. **Changes not applied** marks pending
settings. The single Apply button follows **Editing**: **Apply to Selected Garments**
or **Apply to All Bound Garments**.
Choose **Selected mesh islands** in **Editing** to fit whole selected islands.
**Choose mesh islands** expands an embedded list grouped by garment Part. Each
row shows its effective Fit-as type and **Inherited** or **Custom** status. Click
to select an island, Ctrl-click for several, or use **Select islands** and
**Clear selection**. Each island inherits its Part until edited; mode, Skip, body following, Tightness and clearance
can then be overridden independently. **Apply to Selected Islands** changes only
the fields you edit. **Use Part settings** removes those overrides. Part settings
remain the defaults for the other islands, and island overrides survive Part edits,
Undo/Redo, Bake, saved fitting setups and draft reopening. Output Part identities,
vertices, faces, UVs and skin weights are retained. Rigid islands with matching
settings can keep touching pieces and nearby small caps together within the same
authored Part. Different settings, assigned body regions or protection masks keep
those island fits independent; nearby full-size objects are not joined across a gap.
An enabled Custom island still fits when its Part is set to Skip; inherited
islands follow that Skip. Use **Use Part settings** on the Custom island to make
it follow the Part again.

Only fields you change are applied. A **Mixed** marker identifies settings that differ
across the chosen garments. Mixed numeric fields initially display the first Part's
value; **Use displayed following**, **Use displayed tightness** and **Use displayed
clearance** explicitly choose that value for the whole scope. Unchanged fields retain
each Part's settings and masks. Apply is disabled until a field changes, and a refused
update retains the pending edits. Apply pending settings before **Fit all enabled
garments**; fitting stays disabled while edits are pending.
Tightness requires Surface or Rigid component mode on every chosen garment.

**Part colors**, in the **⋯** menu above the Parts list, gives each Part a stable,
distinct shaded viewport color to make overlaps easier to inspect. It also appears
under **View → Display**. Colors follow Part identity, including new Parts that
share a material; hiding other pieces does not reassign their colors. Turning the
color toggle off restores the previous display mode. This changes only the
viewport; fitting, selection, pending edits, textures and exports remain intact.
**Island colors**, beside it, colors disconnected islands within each Part and
adds matching swatches in both island lists. The color modes are mutually
exclusive and return to the previous normal display when turned off.
Matching swatches beside Part names in Morph & Refit, fit warnings and the Parts
inspector identify each piece while Part colors is enabled.
Hovering a Part name temporarily highlights its visible geometry in cyan, including
obscured surfaces, without changing the selection or fitting targets. This also works
with Part colors off. In **Mesh islands** and Morph & Refit's **Choose mesh islands**,
hovering an island name highlights just that island. Leaving the name clears the
hover tint. Hidden Parts and islands
stay hidden, and comparison views keep their own display. Hovering a surface in the
viewport also expands a collapsed Inspector when **Open Parts on hover**, below the
color options in that menu, is enabled. It is off by default, so closed panels
stay closed. Existing saved choices are retained.
The choice is saved with the editor layout when remembering panel sizes is enabled.
With automatic opening enabled, Inspector expands when needed and keeps your
chosen Parts or Mesh islands tab. Hover outlines matching Part or island names in cyan and scrolls them into
view in open lists. It moves only enough to reveal a name and keeps an already visible
match in place, including fit warnings. It uses the frontmost visible surface,
keeps selection and fitting edits, and clears over empty space or during drags.
Leaving the viewport cancels pending scrolling; other closed sections stay closed.
In Morph & Refit's open **Choose mesh islands** list, viewport hover reveals and
highlights the exact island name, including when another island in the same Part
was hovered previously. The parent Part heading does not prevent an offscreen
island name from scrolling into view. Moving away or hovering a different island
cancels stale scrolling; selection, fitting targets and pending edits stay intact.

If fitting is refused, Fit shows the affected garment names, a short reason and a
targeted next step. Overlaps suggest more Clearance (0.1% when starting at zero) or
less Tightness; folding, rigid pieces and protected areas have their own guidance.
The previous preview and pending edits are kept. Raw errors are under **Fit details**.
Affected garments receive an orange viewport tint, including obscured areas of the
retained preview. **Highlight in viewport** toggles this independently of selection.
**Select affected parts** selects the whole reported group; clicking a garment name
selects that Part. Hidden Parts are shown before selection; hidden islands and layer
filters remain respected. This uses the normal Part selection and fitting scope, so
changing scope discards pending edits as usual. The notice survives acknowledged
selection changes and clears after a successful fit, Reset, another LOD or a changed
preview. The tint identifies Parts from the refused fit; it does not mark exact
intersection points on the retained preview.

**Fit all enabled garments** fits a fresh setup at 100% Tightness, with at least
0.1% clearance. Binding itself leaves the shape unchanged so modes and protection
can be configured first. The editor displays the upcoming 100% default, allowing
0% to be chosen explicitly. Explicit Part and mesh-island Tightness choices, including
0%, remain authoritative on subsequent fits and in saved setups. Modes, intensity,
masks and allowed body regions are retained. Fit needs no viewport selection or body
slider; inputs must already share the intended alignment and pose. The original body
is optional and is found automatically (see the authored body below). Choose 0% Tightness for loose skirts, drapes and hanging trim that should
retain their silhouette while clearing local intersections. Use Part, mesh-island
or local influence controls when snug and loose cloth share one material.
A garment left at 0% still backs the tightened layers over it. A belt over a loose
skirt keeps clear of the skirt where it covers it and tightens around the body above
it, and small trim resting on the skirt, such as a hanging rope end, stays on it
instead of sinking through it to the skin. Natively the layers the solve leaves in
place become fixed support surfaces: each tightened sample over one gets a floor at
that layer's height plus the stacked layer gaps, samples the smoothed field carries
below their floor are held on it along the body normal and solved again, and a waist
band ignores no such layer even when the pair has no global order. Only a nested
layer or a carried ornament is linked to the support; anything else follows its own
moving layers, so one fixed overlap does not hold every piece attached to it.
Intermediate Tightness checks the requested shape before publishing it, and zero
Clearance still prevents tightened cloth from passing through the body.
At full Tightness, broad waistcloth follows the body's changing contour at each
height instead of retaining one profile across the waist and hips. Flexible belts
fit over that cloth. Rigid accessories receive their whole-piece placement from
the fitted support; their separate body targets do not distort the cloth's fit.
Clearance, authored thickness and folds can still leave space; inspect the result
before Bake, especially where hard pieces overlap several layers.

**Authored body.** When the bound garments come from archive Refit assets that share
one skeleton, Fit also uses the body they were authored on. `mesh_refit_reference_lookup` resolves the
garment PAC's skeleton (`resolve_skeleton_for_model`), takes the nude body of that rig
folder (the same choice as character preview) and resolves the driver's skeleton the
same way. Humanoid skeletons share bone names, so a boss or NPC outfit's palette ties
between the player rigs and its family's boss skeletons, and the resolver refuses. The
lookup then reads the character's nude prefabs (`*_nude_*.prefabdata_xml` in the
prefab folder mirroring `character/model/2_mon/<family>/<character>`) and takes the
tied skeleton they name; every humanoid boss checked names `phm_01.pab`, which also
fitted their hand-made female versions best. A quarter of the humanoid family's
characters have no nude prefab: they take a tied player rig their path names
(`cd_m0001_02_phw`), else the skeleton most of the family's nude prefabs name. Choosing
the nude body nearest the garment picked the bulkier PTM rig instead and fitted up to
23 mm worse, so a tie these do not settle stays refused. `mesh_refit_reference` retargets that body with its own skin weights from
its bind pose into the driver skeleton's (`inv(bind_source) @ bind_target` per bone,
nearest shared ancestor for a missing bone), posed through each asset's character
appearance so it matches the viewport. The service sends it with the Fit settings as
one undoable `morph_set_reference_body`. Natively, what remains between the moved
body and the driver becomes one smooth displacement field that every garment samples,
so stacked layers move together; rigid pieces take the field's best rigid motion
(touching rigid pieces, also across Parts, move as one assembly, unless one rigid
motion would sink part of it into the body where the body's own motion keeps it
outside; it then splits into sub-assemblies that join only a small piece onto a
larger one, so a row of studs along a strap follows a changed chest) and a bounded
relaxation restores layer order, clearance, cloth edge lengths and rigid shapes. Layer
constraints weigh as much as cloth edges and use a plain (not over-relaxed) step; a
constraint whose particle has slid more than three layer radii from its authored
partner point is moved to the partner surface beneath it, on a triangle facing the
same way, and a partner triangle that has turned over is ignored. Stiffer, fixed
constraints tore stacked straps and panels on bodies of very different shape. An
open rim has no inside: a body PAC's head has the face cut out, so cloth whose closest
body feature is an open edge or corner gets no clearance push (it would otherwise be
pulled through the opening's rim). Skin can also come through a garment triangle
whose corners all keep their clearance (a breast or knee under a coarse panel). A
driver vertex whose closest garment triangle faces the same way, with the point
beneath the vertex inside the body, pushes that triangle out to the clearance from
then on; rows are found again every ten iterations. A closest point on the garment's
open hem never counts, nor does a hand in front of a strap lying on the hip (the
strap point is outside the body), nor a place where that garment point, as authored,
was already inside the authored body: many archive outfits come with their own body
through them. Pushing every layer at such a point, not only the nearest, scored no
better on the harness corpus. With **Take weights from the body** (default on;
`body_weights: false` opts out) the Fit also sends `weight_transfer`, which
`cdmw.services.mesh_refit_weights` builds: every driver bone maps to a slot of each
garment Part's own PAC palette by name, else its nearest named ancestor, so palettes
never grow. Only Parts the exact PAC writer can store in place take part (exact output
at LOD 0, unchanged 40-byte `pac_slot_u10x6` records whose rows are valid, and no
character appearance, where new weights would also move the saved positions);
the others keep their weights and Fit names them. Natively
(`session_refit_weights.cpp`), garment vertices within 10 mm of the driver take its
weights beneath them, fading back to their own by 30 mm (scaled like the other fit
distances). Each rigid piece, and each small closed island the body does not pass
through, follows the single strongest bone beneath its point nearest the body, or
keeps its own weights beyond that distance. Pieces joined into one assembly by the fit
each take their own: one set for a whole chain of studs could not follow a twisting
torso, and a blended set still squashed a large piece in a crouch. Cloth made to hang
free of the skin keeps its own weights: on the authored body, in four moderate test
turns of its own skeleton (`cdmw.modding.mesh_refit_motion.DESIGN_POSES`), a garment
point that strays more than 25 mm from the skin beneath it takes less of the body's
weights, and none past 75 mm (a cape beside the arm). Comparing bone names instead
read weighting to a parent bone as disagreement and gave back half the gain. Rows keep each record's capacity (six influences, four on
cloth-simulated records) and drop shares below half a byte step. The pre-Fit rows stay
in the morph runtime and runtime snapshot: Reset, Clear and a Fit without weights
restore them, undo restores them with the positions, and Bake keeps the new rows. The
service records `replace_skin_weights_same_count` (`cdmw_exact_pac_skin_weights_v1`
with the Part's palette size) for every Part whose rows changed and marks the session
for read-back, so export carries them. Only LOD 0 rows change. The same small-accessory inference as the bound fitter makes unmarked closed attachments
rigid. Disabled Parts, removed islands, masks and post-refit corrections behave as in
the bound fitter; Tightness and Intensity are not used. **Pull to skin**
(`skin_pull_percent`, per Part and island like Tightness, default 0) closes that share
of the outfit's own gap to the skin: after the transfer, each garment point moves in
along the body normal by the gap under the innermost garment over the same skin
(within 20 mm, averaged once), down to its Clearance, so a stack of layers moves together
and keeps its spacing. Where that innermost gap is 60 to 90 mm the pull fades out, so
cloth hanging clear of the body keeps its drape; pieces inside the authored body are
left alone, and rigid pieces take the best rigid motion of their pulled points. The
last fit reports `pulled_to_skin`. The reference survives
rebinding, is dropped by Reset and Bake, is stored in runtime snapshot version 5 and
is reported, with the latest fit's diagnostics, as `morph_state.refit.reference_body`.
The editor's archive sets are bounded per opened PAC (`ArchivePreviewDependencySet`):
they hold each PAC's skeleton candidates but no nude body. Before the Fit the host
(`refit_reference_preparation`) therefore merges the opened file's and every Refit
asset's set, lists `<rig>/nude/*.pac` for each character skeleton folder they name in
one archive-worker query, with every player rig's skeleton and nude body and the nude
prefabs of each opened PAC's character family, prepares the body the same chooser picks, and hands the
merged set to the Fit worker as `_reference_archive`, a ticket the worker waits on for
up to 60 s; full local indexes need none. Without it the lookup could not resolve an
outfit's skeleton from the body's set, and every app Fit fell back to the driver.
The panel's **Use the authored body** (default on) sends `reference_body: false` to
fit the driver alone; Fit also falls back to the driver alone, with a diagnostic and
an **Authored body not used: …** line under the Fit button
(`state.refit_reference_reason`), when the garments did not come from the archive,
the archive files cannot be listed or prepared, the skeletons or nude body cannot be
resolved, or the garments were authored on the driver itself.
`tools/refit_reference_harness.py` scores a fit on real PACs (rigid distortion, new
inside-body vertices, new skin through cloth, new layer crossings, cloth edge strain;
with `--poses`, also what limb and torso rotations add when both are skinned with
their own weights, beside the outfit on its authored body); it is development
evidence, not proof of in-game behaviour. `tools/refit_reference_benchmark.py` measures
accuracy instead of damage: given an extracted package of hand-reshaped outfits with
the same vertices as the game's (the Female Armor Fit mod's `zz_` PACs, kept out of the
repository), it fits each `cd_` original onto a PHW body and reports per-vertex
distance to the author's shape per part, slot and body band, beside the unfitted
original, with the signed gap difference and per-axis bias. Hand-made targets are not
consistent with each other everywhere (one necklace family's pendants sit 25 mm lower
than another's), so judge changes on broad medians, not single parts.

Turned rims retain their authored width across the edge while their circumference
can contract. Thickness constraints run with body and layer contact checks, including
closed cloth walls and matching seams between materials. Uneven rim triangulation
can slide along the edge without widening the fold. Pins remain fixed; a pinned
return that would turn inside out rejects the fit and retains the previous preview.
Inspect the front, back, sides, top and underside before Bake.

Refitting retains smooth shading across texture and material seams while keeping
authored hard edges sharp. Normal updates include the neighboring seam when only
one panel moves, without changing positions, UVs or material assignments. The
smoothing boundaries survive repeated previews and Undo/Redo; unaffected faces
retain their existing normals. Fitting does not add polygons: coarse silhouettes
and authored folds can remain angular. Incompatible shapes can still require
manual mesh edits. Inspect the actual editor preview from every side; alternate
renderers or extra render-only smoothing are not fitting acceptance evidence.

Keep jewellery and hard details, including separate decorative petals, in
**Rigid component** mode when they should keep their shape while moving. This
preserves each connected assembly; it does not turn all disconnected pieces in
a Part into one rigid object. Zero Tightness on Flexible cloth still allows local
deformation to clear a contact.
Use **Skip** for details that should retain their placement. A garment can need
repairs on its bodice or sleeves while its skirt and hanging details stay loose.
Hem preservation follows the clearance solve. If a hem refinement cannot finish
safely, fitting retains its checked clearance result.
Part and island exclusions set with **Include** are respected while fitting in the
same session. Excluded garment surfaces retain their positions and do not obstruct
the included surfaces. Stored mode, Tightness and influence choices remain
authoritative, including Custom island overrides. Set inclusion before binding; changing inclusion after
binding still requires finishing the fitting pass. The body remains a fitting
reference even when it is excluded from output.
After starting a new edit session from a finished PAC, unused vertex records do not need body correspondences for tightening.
They retain their followed positions while the remaining garment surface is fitted;
topology and exclusion stay intact. Visible surfaces with unreliable body matches
still reject the fit and retain the previous preview.

| Mode | Fitting behavior | Typical use |
| --- | --- | --- |
| Flexible / Surface | Changes the broad silhouette with a smooth displacement field, retaining folds and moving openings with adjacent cloth. | Cloth and flexible armor. |
| Offset follow | Keeps the existing local-offset body following. It can bend a piece; inward tightening requires another mode. Stored as the legacy `rigid` mode. | Compatibility with existing fits. |
| Rigid component | Keeps connected or touching hard pieces together, including matching material seams; follows the fitted cloth and moves clear of the body without changing dimensions. | Daggers, hard plates, assembled necklaces, pendants, buckles and trim. |
| Skip | Disables body following and fitting for this Part, retaining its stored settings. | Accessories to leave unchanged and position manually. |

**Body-shape following %** controls body-slider following. **Tightness %** independently
controls inward fitting: 0 preserves the authored silhouette while repairing local
body intersections, 100 requests inward reshaping of the chosen area, and intermediate
values blend from the same neutral geometry. A safe body gap alone does not establish
acceptable garment shape; inspect skirts, drapes, cords and other details before Bake.
Clearance sets the gap as a percentage of body size. Parts joined into one rigid
component require consistent intensity, Tightness, clearance and mask influence.
Materials do not choose a mode automatically. A hard piece can span several material
Parts: highlight each, then choose **Rigid component** for all of them. Ctrl-select
and **Apply to Selected Garments** can set their mode together. Matching material
borders with tiny coordinate differences also move as one piece, without snapping
the authored vertices.
Touching ornaments, including tiny gaps at their joins, form one rigid assembly.
A rigid assembly follows its Flexible attachment, moving and rotating with that
area while retaining the shape and spacing of all its links and pendants.
Jewelry spanning the body's centre uses a central join or joins on both sides;
a headwrap touching only one side does not steer the entire necklace. Without
such an attachment, fitting centres the assembly on the body and preserves that
placement during clearance correction. Tightness and influence control how much
centring is applied; Skip and zero influence leave the piece in place.
Use matching body-follow intensity and mask influence at the join for coordinated
body-slider following; deliberately different strengths retain independent following.
Without a nearby Flexible attachment, sparse, body-centred hanging assemblies
can adjust depth and pitch together against the settled cloth and body. The
necklace remains one rigid shape and stays centred; dense plates retain their
existing orientation rules. The search preserves the assembly's dimensions and
uses Tightness and influence to blend the adjustment. This preserves authored
overlaps at joins and prevents pieces from twisting into each other.
An unchanged hard shape can leave extra space where it cannot sit flush to the body.
For separate Flexible layers, Tightness also takes up the loose gap between an
outer belt and its wrap. It retains a clearance gap and their layer order instead
of squeezing both onto the skin. Authored crossing folds retain their construction;
coarse faces cutting through an otherwise outer layer are checked as contacts.
Waist bands retain their height contour and taper as they tighten. The sides of
a rolled profile move together, including on open or double-sided bands, so an
inner edge does not push through the outer face. Proven solid walls keep their
depth. Nonuniform influence masks retain their per-vertex control.
Irregularly spaced rolled edges share a smooth circumferential displacement
field. Contact pressure spreads over the band's physical width, preserving
separation from the inner wrap without introducing narrow ridges that disrupt
the band and its attached rope. This changes fitting movement, not source folds
or material identity.
If the smoother profile cannot resolve a new self-crossing, fitting retries the
previous checked profile/cloth paths from the same starting pose. Each attempt
must still pass all body, layer, shape and rigidity checks.
Rolled belt edges are checked for new self-crossings, including open or repeated
skins. An unresolved crossing retains the previous preview.
Small inset Flexible details follow their supporting cloth, including broad
waist wraps and sleeves away from the body's centre. Folded bows retain their
relief instead of becoming another cloth layer to flatten. Compact touching
knot pieces keep their shape and attachment; long hanging panels retain their
own fit. Coarse attachment edges are sampled between vertices. Surrounding cords
share a continuous backing fit across their thickness, including after Bake.
Fresh default fits recognize small closed solid accessories attached to broader
cloth, including matching material seams and nearby small links or caps.
Those assemblies use rigid contact motion without changing saved Part or island
settings. Explicit island choices, Skip, Tightness, follow strength, protection
and exclusions remain authoritative. Recognition uses geometry, not material
names; open or ambiguous hard details still need **Rigid component**.
Rigid means shape-preserving, not fixed in place. Fitting retains the authored
spacing between nearby cloth and hard pieces before resolving body contact.
Clearance then moves each connected hard piece as a whole, so cloth fitting to a
larger body can carry a buckle or dagger outward without stretching it. Skip and
zero influence still prevent this movement.
**Surface** can reshape hard ornaments around the body. **Rigid component** preserves
their dimensions, but may refuse a fit that cannot satisfy body or layer spacing.
Corrections that detach or deform a rigid assembly are refused with the previous
preview retained.
Use **Skip** for accessories that should stay unchanged while the cloth fits, then
position them manually. One Part can contain both flexible and hard geometry;
use its mesh-island controls to give those pieces different fit types.

The fitter uses local body-surface correspondences and a seam-connected displacement
solve, then checks contacts against the complete body, including when an allowed
region limits correspondence. Edge/triangle checks also cover body crossings between
the regular fitting samples. The body search crosses coincident material seams and
measures distance to triangle surfaces, so coarse mesh sections do not cut it short.
Adjoining body Parts can share the correspondence walk across tiny boundary-coordinate
differences when reversed boundary edges match reciprocally with compatible face orientations.
Ambiguous or overlapping candidates remain separate; source vertices are not snapped.
Matching panel borders also share displacement when independent mesh quantization
leaves tiny coordinate differences. Reversed boundary edges with agreeing surface
orientation identify those seams; nearby parallel layer rims remain separate. The
original coordinate offsets stay intact, and protection carries across the seam.
An isolated coincident point does not establish a material seam. Unused copies
of vertices across a proven material split still follow their used counterparts.
Missing body surfaces, such as a face supplied by a separate mesh, do not pull
covering cloth onto the hole's rim. Clearance checks distinguish that open space
from occupied body volume. Waist and cuff rims follow the nearby fit along a
tapering body while retaining authored flare; narrow bands can tighten even when
their mesh has no interior vertex row. Smoothing follows the width of each connected
piece so loading a full body does not make small arm bands resist tightening.
Contact smoothing stays within connected garment and layer groups, so a difficult
waist contact does not set the smoothing radius of an unrelated cuff. A hard
assembly resolves its contacts with one shared translation instead of alternating
between the largest individual corrections.
An isolated target on a different nearby body surface, such as a waist vertex
binding to an arm, is excluded when it jumps far beyond its cloth neighborhood
and pulls against that neighborhood. It is also omitted from the shared band field.
Complete wraps use their own centre so asymmetric body bounds cannot skew that field.
Surrounding cloth carries the vertex instead;
allowed regions and retained bindings remain unchanged, and body clearance still applies.
It follows the broad cloth direction when choosing targets; a small hem fold should
not redirect a long panel onto nearby feet. Overlapping panels, belts and trim share
nearby cloth movement even when their mesh densities differ. Layer links must run
primarily across the body surface rather than along it, so a nearby sloping cloth
edge does not hold a waist opening at the width of a lower body section. Layer order
comes from the pre-fit garment. Disconnected surface islands receive the same layer protection
whether they occupy one Part or several Parts. Trustworthy coincident seams still
form a continuous surface. Open edges do not push surfaces they do not cover.
Already intersecting or nearly coincident trim follows the shared movement instead
of imposing contradictory inside/outside constraints. The collision stage uses the
conformed silhouette for
shape constraints so original garment width does not resist narrowing. Triangle
guards limit distortion while carrying common movement, so folded hems and trim do
not stick at their old positions. Body contacts are evaluated together: larger
corrections move a wider patch around the limb, while small residuals settle locally.
Contact corrections use two shorter smoothing passes to reduce new pointed areas
around isolated contacts, including on denser meshes. Late adjustments remain local
enough to clear cuffs and thin trim. This smooths the fitting displacement rather
than the garment vertices, so authored folds retain their shape.
Edited outfits retain uniform movement during the clearance solve, including tiny
draws left by excluded Parts. Attached cords limit stretching through their backing
cloth, so the final attachment update retains that protection.
Layer separation is checked again after smoothing. A shortened edge may recover its
authored length during clearance correction; that limit does not pull the garment
back to its old width. Thin folds are checked against their moving neighbors. Masks
constrain movement, including coincident seams.
Unreliable correspondence, unresolved contact or invalid geometry refuses the whole
candidate and identifies the affected Part; the previous preview and settings remain.
A refused fit may need a narrower allowed region, different protection or manual edits.
Inspect the front, back and both sides after fitting, especially thin cords and
folded skirts. Similar colours or a single grey shaded view can conceal overlap
even when the fitting command completes.

Repeated fitting evaluates the same neutral mesh. **Reset** restores the pre-fit
geometry and clears active Tightness. **Bake** makes the preview the new neutral and
clears Tightness; both actions support Undo/Redo. To undo a baked fit, undo Bake or
reload the original. No subdivision, remeshing, UV or skin-weight changes are involved.
Position-only PAC exports preserve the existing face-index slots, including hidden
slots left by exclusions, so fitting does not duplicate retained faces.

Fitting recipes and native morph snapshots write version 3 when island overrides
are present, otherwise version 2. Version 1 reads with Tightness disabled.
Native snapshots and Morph drafts with bound Include exclusions use version 4;
recipes retain their fitting settings and derive exclusions from the current
output intent when applied. Morph draft payloads otherwise use version 3 for island
overrides. Older apps reject these newer files instead of silently dropping
exclusions or island settings. Drafts with Morph & Refit state use layer-project version 8 and
retain the neutral geometry and active settings for reopening and Reset. Older readers
reject these new formats. Existing files are read without being rewritten.

Complex outfits retain the existing 90-second command budget, including subsequent
body-slider changes. Inspect the result before baking. Very loose skirts and long
panels may need lower Tightness or protection masks to keep their intended silhouette;
geometry alone does not identify which looseness is part of the garment's design.
Static geometry, renderer and PAC round-trip checks do not establish animation or
in-game appearance.

#### Inspect the current fit

**Analyze current fit**, inside **Check current fit**, measures the garments in
**Editing** (selected or all bound garments). It inspects the current preview without
applying pending settings. The read-only native query runs off the UI thread and does not change
geometry, settings, revisions or Undo/Redo history. It is disabled while another host
request is pending.

**Current fit diagnostics** separates distance to the current body from spacing between
recognized garment layers. Body results include minimum unsigned surface distance and
local normal offset. The normal offset uses the nearest face orientation; it does not
determine whether a point is inside the body. Layer results compare current gaps with
the neutral authored gaps and report the minimum retained fraction. Sample locations
identify the original Part and vertex so you can inspect the smallest measured gaps.

Measurements use model units and deterministic bounded sampling. The panel shows sample
counts, limited location details, partial results and explicit unavailable values.
Missing measurements are never displayed as zero. These samples do not prove that the
whole mesh is collision-free or that the outfit looks correct. Changes to the preview,
Morph & Refit state or selected garment scope hide stale measurements and ask you to
analyze again. The initial-binding warning remains separate from these current results.

#### Control what follows the body

In **Fit**, open **Choose garments** or use **Review parts**, then click a name to
highlight that piece in the viewport and load its fitting settings. Ctrl-click names
to add or remove Parts from the selection. Use **Body-shape following %** under
**Follow body shape** for body-slider following and **Tightness %** for inward fitting,
then use the Apply action for the displayed **Editing** scope. Names stay on one line;
hover to read the full name. Hidden Parts must be shown before selecting them.

**Local influence** uses the ordinary vertex, edge, face or whole-Part selection.
Its **Open Selection tool** action retains that selection.
Set **Selected influence** and choose **Set selected influence** to assign that weight
to the selected garment vertices. **Protect selection** assigns zero; **Restore
selected influence** assigns full influence. **Clear masks on selected garments**
removes their custom masks and returns those garments to full influence.

An absent mask follows fully. In a saved sparse mask, vertices absent from its rows
are protected. Zero influence prevents fitting, clearance and saved outfit corrections
from moving those vertices. Coincident seam vertices use the least influence in their
cohort, so a protected side of a seam stays protected. Protected areas may retain
clipping intentionally. Surface and the original Rigid mode accept mixed weights;
Rigid component requires one weight throughout each connected piece.

When a rigid piece spans several material Parts, select all of those Parts and set
their shared influence together. Setting influence or clearing masks applies the
whole selection as one undoable edit, preserving each Part's mode, intensity and
clearance.

**Body region** keeps binding targets separate from viewport selection:

1. Open **Body region**. Check its target garment names, or use **Use editing targets**
   to capture the current **Editing** scope.
2. Select the body faces or vertices they may follow. **Select body** and **Open
   Selection tool** provide the existing selection routes.
3. Choose **Use selected body region**.

Target checkboxes and **Use editing targets** preserve selected body faces or vertices.
Those targets remain captured when the viewport selection changes. Clicking a garment
name in **Choose garments** still selects it for editing and replaces the body selection.
Region targets choose where garments may follow; they do not change strength.

Only complete triangles inside the selected body vertices are eligible for binding.
A region with no usable triangle is refused. **Use whole body** removes the constraint
for the checked garments. Region changes require a neutral preview, and rebinding
preserves other garments' bindings, modes and masks. Regions constrain correspondence;
clearance still checks the complete selected body.

#### Coordinated body controls and sides

After assigning the body driver, open **Shape → Body** and choose **Create body
controls**. Generation requires source-owned PAC body Parts and their resolved,
matching skeleton. An unavailable reason identifies missing source or palette
information. Reset or Bake the current preview first. Generation creates a new
profile and preserves the previous custom profile and existing garment bindings;
Undo restores them together.

Profiles use compact, lossless JSON and load existing formatted profiles too.
Creation, saving, loading, portable presets and draft storage have no fixed profile
byte limit. Large JSON work runs incrementally on the command worker. Repeated
weighted selections are shared, and history keeps large files in shared temporary
disk storage. These files are released with their last history reference. Memory
budgets can discard older history, but retain the latest Morph edit for Undo/Redo.
Plain geometry edits retain the configured history memory limit even when their
native session has initialized an empty Morph runtime. Finish refuses an edit
whose Undo or Redo snapshot cannot fit.
Topology, file ownership, checksums and atomic rollback remain validated; all
vertex weights and definition fields are retained.

Supported anatomical regions receive detailed Size, Length, Taper, Flatten and
Shift sliders. Coordinated controls appear only when every required generated
slider and its supported rule are present:

| Control | Coordinated shape |
| --- | --- |
| Shoulder contour | Shoulder, upper torso and upper-arm fullness |
| Waist shape | Lower torso, with smaller pelvis and upper-torso contributions |
| Hip-to-thigh transition | Pelvis, hips and thighs |
| Upper-body balance | Upper torso, shoulders, upper arms and forearms |

These controls add to retained manual values. **Shape → Sliders** edits those manual
values and shows the combined preview value when it differs. **Reset body controls**
removes only the coordinated contributions, restoring the manual shape even after
the combined preview reached a slider limit. Ordinary **Reset** clears the complete
morph preview and its layers; **Bake** keeps the current geometry and clears the
layers. All these operations support Undo/Redo.

Layered changes validate saved authored targets and outfit corrections against
their neutral geometry and source/skin identity before use. Every garment referenced
by a correction must remain bound. Resolve pending slider or correction authoring
before changing these controls.

**Shape → Sides** offers **Both**, **Left** and **Right** for supported generated
pairs. Both shifts the two manual values equally and keeps their difference.
Its range narrows near the limits to preserve that difference, including fractional
side offsets. Both displayed endpoints remain usable. Left and Right change only
the selected retained side value. **Link sides** evaluates each pair
at the average of its retained manual values before applying coordinated controls.
It preserves the independent inputs, so unlinking restores them. Editing Left or
Right while linked still updates the retained input; the linked preview continues
to evaluate the pair together. Equal control values do not remove asymmetry already
present in the source body.

#### Sculpted body sliders

Use a sculpted slider when a saved target shape is more useful than a procedural rule:

1. Assign the body driver and Reset the current preview.
2. Open **Shape → Sliders → + Create → Sculpted** and choose **Capture body base**.
3. Shape the body with the existing editing tools, keeping its topology and source
   mapping unchanged. A compatible edited package can also supply the target.
4. Enter the profile and sculpted slider names, then choose **Save slider** below the scrolling controls.
5. Use **Save Profile**, **Save Preset** or a portable export to retain the definition.

The capture becomes the slider's zero base. Saving activates the new slider at 100%
and keeps the visible target; intermediate percentages blend its saved vertex deltas.
Other sliders can be combined with it against that same base. Capturing, saving,
discarding, and normal geometry edits use the existing Undo/Redo history.

**Recapture body base** deliberately replaces the pending reference with the current
neutral geometry. **Discard base** removes the reference and keeps the
current geometry. Save or discard it before changing Morph & Refit setup or finishing.
Compatible Rust sculpt publications retain the capture and fitting runtime across
native-session replacement.

External authored targets must come from a compatible package with retained source
vertex mapping. Matching counts alone are insufficient: Part order, triangles,
source mapping and skin identity are checked. Reindexed or unrelated imports are
rejected before replacing a pending capture.

Authored definitions store exact neutral coordinates at the native float32 boundary.
They are refused on a different neutral body instead of silently applying the saved
deltas to an unrelated shape. Reset retains the original base for further adjustment.
Bake makes the current geometry the new base; undo that bake or reopen the original
matching mesh to reuse the old authored definition, or capture a new definition for
the baked base.

#### Per-slider outfit corrections

Select bound garment Parts, then choose **Edit outfit correction** below the desired
Shape slider. The editor isolates that slider at 100% and sets the other sliders to
zero. Sculpt the selected garments, then choose **Save correction** below the scrolling controls.

The saved displacement is additional to the normal body fit and scales with that
slider. Zero removes its correction; intermediate values apply the corresponding
fraction. With direct sliders, saving keeps the selected slider at 100%. When retained
body-control layers are active, saving returns to the preceding manual, macro and
linked-side settings. **Cancel** in the correction action strip restores every Part's vertex
positions and all slider layers that were active when
editing began. This also discards accidental body edits and shape changes outside
the selected garments. UV and material edits are retained. Undo/Redo restores the
pending correction and discarded shapes. If topology or source/skin identity has
changed, undo that incompatible edit before cancelling; Cancel does not overwrite
changed geometry structure or source mappings.

Edits to unrelated Parts, changed topology, or effectively protected vertices are
refused when saving. Correction capture uses the fitter's actual seam-aware influence
weights, so fractional masks do not attenuate the captured correction twice. Finish
and unrelated Morph & Refit operations require the pending correction to be saved or
cancelled first.

Corrections retain the matching garments' topology, neutral geometry and skin/source
identity. Bind those garments before using a profile that contains their corrections.
Save Profile or Save Preset retains the correction with its slider; the mask and
binding constraints belong in a fitting setup.

Editing a procedural slider retains its saved corrections, including when the
slider is renamed. Undo/Redo restores the definition and corrections together.
Change a sculpted slider by capturing a new target instead of replacing its saved
shape with a procedural rule.

**Clear Refit** removes fitted movement and saved-correction displacement from the
garments. Correction data stays in the profile and applies again only after those
garments are bound and enabled. Saved influence masks remain part of exported
fitting setups; clearing the current bindings clears their session masks.

**Show outfit corrections** compares the automatic fit with the saved corrections
hidden while retaining the body shape and correction data. Turn it back on, or choose
**Resume editing**, before editing, exporting or finishing. View controls, selection,
Undo/Redo and Cancel remain available during the comparison.

**Reset selected outfit correction**, below a Shape slider, removes that slider's
saved correction only from the selected corrected, bound garment Parts. Other
corrections, body-control layers, bindings and influence masks remain intact.
Undo/Redo restores the removed correction and its geometry. When other corrections
remain on that slider, Reset first verifies their original neutral geometry and
source/skin identity. Removing every correction for the slider remains available
if that original base has changed.

#### Geometry layers and output

Archive Refit keeps the original game-file topology, so its Geometry Layers
organise loaded assets but cannot add or remove geometry. Free Edit is disabled
before any folder picker opens. For a separate PAC, Exact output accepts pasted
Geometry Layers by folding each copy into its game Part and rebuilds parts for other
structural edits. Free Edit asks for a folder containing a new OBJ package. Finish the
archive refit and open a separate mesh to use either route.

**Finish Edit Mesh** keeps edits to both body and armor. **Build Mod** rebuilds
each asset through its own exact game-format writer and packages the original
archive paths together, except the body the Fit follows: a body chosen with
**Load body...**, or a loaded file whose Parts are all the body driver. A file that
also holds bound garment Parts is always written. Shipping an unchanged body would
override every other mod that changes it, so the Build Mod window names the body
under **Include the body**, off by default; turn it on to ship body edits too. A body from a DMM mod or a local file, or a body loaded into a worn set, is never shipped: the checkbox is off and disabled.
Install as Overlay has no such choice and always leaves the body out. Add to
Archive Browser and Start next edit pass mark the body as a Fit body result
(`BODY_RESULT_NOTE`), so a later pass's Build Mod treats it the same way, and the
package's `mesh-editor-session.json` lists what was left out under
`omitted_body_assets`. Hiding an asset changes the view without omitting its
output. Native fitting records its position/normal edits, and splitting the combined
session remaps admitted edit operations to each source file's own Part indices.
Earlier channel edits remain valid through Fit, Bake and Finish; unrelated
unrecorded channel changes still block output. Draft generations retain each
source fingerprint and asset mapping; Undo/Redo restores those mappings with
the geometry. A failure rebuilding any
asset prevents the package from being published. Shipped archives remain
unchanged; installation still uses the existing confirmation and recovery flow.

This is geometry refitting: it does not align mismatched poses automatically or
convert animation. A cross-body port (see Cross-body port and Hybrid Smart Retarget)
warps an outfit to another rig's proportions and moves its skin weights onto bones the
target skeleton has, without extending bone palettes. Visual fit, clipping during animation, and game
compatibility require separate inspection.

#### Presets and library history

**Save Preset** saves both the active profile and its current percentages into the
settings-owned `mesh_slider_profiles/definitions` and `presets` folders as one undoable
transaction. Finish Edit Mesh commits this library; cancelling the edit discards its
library changes. **Export Preset...** writes a portable JSON file immediately,
defaulting to the `mesh_presets` folder beside application settings. The file includes
the profile, saved vertex regions, procedural rules, topology fingerprint, and
percentages. **Load Preset...** validates the file, loads its profile and values,
previews it, and adds it to the session library with Undo/Redo.

Conflicting IDs get a new imported identity rather than overwriting different saved
definitions. The same driver topology and Part order are required. Authored targets
and corrections also require their recorded neutral geometry and source/skin identity.
Procedural-only profiles retain their version 2 shape. Profiles containing authored
targets or corrections declare version 3, so older CDMW builds refuse unsupported
data instead of silently omitting it. Value presets containing retained manual,
macro or linked-side layers also declare version 3 and verify that their combined
values still agree with the saved slider rules. Direct-value presets retain version 2.
Existing version 1 region migration remains
available; unverified legacy external target files are not reconstructed automatically.

Ordinary preset files retain slider definitions and values. They do not retain
session-specific garment bindings, masks or allowed body regions; use a fitting setup
for that complete configuration.

Body-control, correction and refit operations that do not save files keep their
Undo/Redo independent of other sessions' saved-profile changes. Operations that
write library files still verify the saved library before restoring it, so
unacknowledged external changes are not overwritten.

#### Reusable fitting setups and multiple outfits

Name the fit in the preset-name field and choose **Save reusable fitting setup** to
retain it in the session library. **Matching fitting setups** lists saved setups whose
body and garment Parts have the required neutral geometry, topology and source/skin
identity. Choose a **Saved setup** to apply it to the selected matching garment Parts,
or to all its garment Parts when none are selected. Selection also works before a
profile or garment binding has been configured. A selection containing none of that
setup's garments disables its application; clear the selection to apply to all of
its garment Parts. The body's preset remains shared.
An active shape preview can stay in place during matching and application because
compatibility is checked against its neutral base. Application checks the current
saved file again before changing the fit.

The saved setup includes manual and coordinated values, linked-side settings,
corrections, garment settings, influence masks and allowed body regions. It uses the
same undoable session library as profiles and presets: Finish commits it and Cancel
discards the session's library changes. Matching uses verified loaded Parts; it does
not guess compatibility from an outfit's name or transfer indexed data to other meshes.

**Save fitting setup...** writes a portable JSON file containing the active profile,
slider percentages, body roles, each garment's mode/intensity/clearance, influence
masks and allowed body regions. It records the neutral base even when a preview is
active. Give the setup a name in the preset-name field before saving.

**Load fitting setup...** validates the complete file against the currently loaded
meshes before applying it. The ordered body and garment slots, topology, neutral
coordinates and available source/skin identity must match. It recreates the saved
bindings and applies the body preset and garment settings in one undoable operation.
Conflicting profile or preset IDs receive new identities. Failed imports restore the
previous mesh, runtime, metadata and session library, including failures after the
preview and profile have changed. Retrying starts from the restored fit.
All target Parts' settings and masks are applied together, so a connected rigid
piece split across material Parts keeps a valid shared influence when its setup is
loaded. Other Parts retain their individual mode, intensity and clearance.

A setup can be reopened in a later compatible session. Load multiple outfit assets
around the same body to apply one preset and their individual settings together;
Finish and Build Mod continue through the existing atomic multi-asset output.
The saved-setup selector and service callers can target a subset of the setup's garment
slots. Unselected garments retain their current corrections, bindings and settings.
A partial application that changes body definitions required by those corrections
is refused; include their garment Parts or resolve those corrections first. The body
preset remains shared, so changing it can still change the automatic fit of other
bound garments.

This workflow operates on loaded, verified meshes. It does not search arbitrary
folders for outfits or transfer a garment's indexed mask and corrections to different
topology. Portable setup export writes its chosen file immediately; imported profile
and preset library changes are committed by Finish and discarded when the edit is
cancelled.

Undo and Redo restore library files through the same locked history path and update
the acknowledged profile fingerprint. Subsequent commands and Finish accept those
history changes while continuing to reject unacknowledged external file changes.

#### Body sources and worn sets

**Load body...** opens the game-archive body picker directly. Beside its **Load Body**
button, **Other Body Source** offers **DMM Body Mod...** and **Local .pac File...**. The
first lists every body PAC in DMM's library (Character Creator, Female Armor Fit and
Module mods are labelled; any other mod that ships a character body is found by the
same scan) and **Local .pac File...** opens the file dialog at once. The chooser then
copies the chosen body, checks that it is a skinned PAC whose bone palette resolves on
its rig, and loads it as the body. A local file with no `character/model/...` path
takes the rig picked in the chooser, or the one player skeleton its palette resolves
on; a tie is refused. Without the archive catalogue, **Load body...** goes straight to
the DMM and local chooser.

A DMM or local body is read only. The scan never writes DMM or the game, a body over
256 MiB is refused, and a mod with more than 50,000 files is skipped and named. The
staged copy lives in a process-owned temporary folder, carries a reference-only note and is
never shipped: **Include the body** is unticked and disabled for it and for a body loaded
into a worn set. Drafts keep the reference-only note.

In a worn set (**Open set in Mesh Editor**), **Load body...** adds the body as a
reference asset of the set, with its own Part identities, instead of refusing. Every
piece can be bound and fitted, jiggle transfer and body hiding apply to each piece,
and a cross-body port retargets the pieces together in one build. The set's body is
never written, drafts keep it and its port, and a set holds one body at a time. **Load
armor** in a set still needs one piece open. The Rust **Port & build options** section
is not available for a worn set; the port and the Build Mod panels below are.

Checked on owned fixtures and read-only against the installed game's files and DMM's
library. Not checked: the fit quality of third-party bodies, or any result in game.

#### Cross-body port and Hybrid Smart Retarget

When the body and the outfit come from different character rigs (for example Kliff's
outfit on Damiane's body), **Load body...** (any source), or **Load armor** onto a body
already opened, shows **Cross-Body / Port Outfit**. It compares the two skeletons off
the UI thread (exact, spelling-alias and folded bones, and height, shoulder, hip,
torso, arm and leg ratios) and asks for:

- **Skin weights**: **Hybrid Smart Retarget (keep the outfit's weights)**, or **Full
  target-body weight transfer (skin-tight)**.
- **Blend in the body's weights where the outfit touches the skin** (Hybrid only).
- **Refuse bones the body's skeleton lacks (recommended)**, on by default.

**Port outfit** stores a versioned `cross_body` record on the session (drafts keep it);
**Fit without porting** stores none; **Cancel** cancels the body load. A file the AI
connection names for Load body skips the window; set the port with `mesh_refit_set_settings`.

The port has two stages. In **Fit** the outfit's own body is moved from its skeleton's
bind pose into the target's bone by bone (proportions) through the reference-body route
described under Authored body, with an alias map added to its retarget and weight-slot
mapping; the native fitter then turns the remaining surface difference into the
displacement field. Hybrid keeps the outfit's authored weights in Fit; Full, or Hybrid with
the blend ticked, takes near-skin weights from the body. At **Build Mod**, for either
choice, **Hybrid Smart Retarget** moves every skin row of every written outfit PAC, at every
LOD, onto palette slots whose bone the target skeleton has. Bones match by exact name,
then by name ignoring case and separators, then zero padding; an ambiguous name never
matches; a bone with no match folds to its nearest matched ancestor. A slot counts as
present by its stored bone hash, as the game resolves it. Rows keep at most 6
influences, or 4 on cloth records whose guide lanes are kept. Palettes are never
extended or renamed, only skin lanes change, and rows that already fit stay byte for
byte. A row with nowhere to go refuses its Part, and a palette slot for a bone the target lacks
refuses the build unless **Refuse bones the body's skeleton lacks (recommended)** is
turned off in the Build Mod port panel; the build then names each unused slot as
unproven. A per-bone table goes into `mesh-editor-session.json` under `cross_body`.

**Build Mod** replaces the outfit's own file, so whoever wears it gets the ported shape.
For a separate item, tick **Then open the outfit in Create New Item, wearable by {name}**
(offered when the target is Kliff, Damiane or Oongka): the built loose PAC opens in
Create New Item's normal model import and its first template that allows that character
gets the wearer ticked. A build with no loose PAC (an archive-group package) says so. A
chosen body-hiding tag does not travel to Create New Item. A ported outfit's Free Edit /
GLB package stays on **Finish Edit Mesh**.

Checked: synthetic tests for the solver, retarget rules, caps, cloth and refusals, and
read-only corpus checks on the three player rigs (1_phm, 2_phw, 14_ptm). Not checked: any
ported outfit in game, palette slots left unused with the check off, other rigs. A port
does not align poses or convert animation.

#### Transfer body jiggle (Experimental)

Open **Build Mod** after Finish Edit Mesh on a Morph & Refit outfit with one body and
bound garments. **Transfer body jiggle (Experimental)** raises the outfit's jiggle towards
the body's where the outfit lies on the skin, at every stored LOD, for the loose-mod and
overlay-package outputs.

- **Transfer the body's jiggle to the outfit** turns it on.
- **Strength** and **Max surface distance** (mm; 1 to 500, default 30) scale the effect.
  Each outfit vertex is matched to the Fit body's current surface (after sliders or
  sculpting). Record byte 38's low four bits rise towards the body's value, scaled by
  Strength and a smooth distance falloff to zero at the cutoff. An authored value is
  never lowered, and byte 38's upper four bits are preserved. Cloth hanging beyond the
  cutoff keeps its own value.
- **Region**: **All**, **Upper body**, **Lower body** (the split is 55% of the body's
  height) or **Selected parts** with a Part list.
- **Leave Rigid component pieces unchanged** (on by default) skips rigid Parts and
  islands.
- **Blend jiggle-bone weights** (on by default) raises the outfit's weights on the
  body's jiggle helper bones (`_sub`, chest side and muscle, clavicle body sub, breast,
  butt) towards the body's share, never above it, only for bones the outfit's palette
  already names. Missing bones are listed, not added. Rows keep 6 influences, or 4 on cloth.
- **Undo**, **Redo** and **Restore original jiggle** step through up to 64 settings of the
  session; drafts keep the current settings only.

Only byte 38's low nibble and the skin lanes can change; any other change refuses the
output. It refuses without exactly one body, without bound garments, when the body's
palette does not resolve, or when the body has no jiggle (every byte-38 value off). The
Rust editor previews the transfer: see "Port & build options" below.

Checked on synthetic fixtures, plus a read-only run that restores the PGW nude's own
jiggle (1,761 vertices) from itself. Not checked: that the game moves the transferred
values, or which of byte 38 and the helper-bone weights it uses. Reducing jiggle stays in
**Physics > Jiggle**.

#### Body hiding (shrink tag)

**Body hiding (shrink tag, experimental)** in Build Mod points the outfit's components
at another shipped shrink tag. The game hides layers under equipment through
`character/descriptors/partshrinkdesc.xml`: each `SkinnedMeshComponent` in an outfit
prefab names a `_shrinkTag`, and that tag's rule lists the layers it cuts (`Nude` is
the skin). Tick **Use another shipped shrink tag for this outfit** and choose from the
tags read from the mounted game, grouped by slot; the readout names the layers it
hides and an approximate share of body height (Hands, for example, 38% to 62%). The
band is a height estimate for a viewport highlight, not the game's shrink geometry, and
the preview does not simulate shrink rules.

The default writes only the outfit's own prefabs, so it cannot conflict with other
mods' shrink rules. Every component binding an output PAC is retagged through the
relocating prefab rewriter, only when the prefab decodes completely with a determined
walk, and read back field by field. A prefab with no single `_shrinkTag` field, with
inferred components or ambiguous bindings, or with a tag string shared with another
field is refused; so is a build where no prefab binds the outfit.

**Custom rule (Advanced)** clones the chosen tag under a `CDMW_` name, with receivers
chosen in **Stop hiding:** and **Also hide:**, and ships the game's shared
`partshrinkdesc.xml`; any other mod that ships that file replaces this rule or loses its
own, and DMM cannot merge them. **Body hiding and Keep layers underneath cannot both be
on.** The choice is stored as the versioned `body_hiding` record on the session (drafts
keep it) and, in the built mod, as the outfit's prefab tags, the descriptor for a custom
rule only, and a `body_hiding` block in `mesh-editor-session.json`. A stored choice stands
until the tags have loaded.

Checked: tag grouping, prefab retagging and refusals on synthetic prefabs; real PHW
outfit prefabs retag exactly or refuse; the shipped descriptor has 44 tags (read-only).
Not checked: what the game hides in game.

#### Batch queue and AI tools

The **Batch Queue** fits up to 64 archive outfits to one body with one recipe (Fit
options, the stored port, jiggle transfer and body hiding). Each outfit runs the
editor's own pipeline headless in its own folder: open, Load body, bind every Part,
Fit to body, measure the fit, Bake, Finish, Build Mod. One outfit's failure never stops
the others, and cancelling stops before the next stage. Each outfit ends as:

- **Pass**: the fit check ran, no sampled point near the skin lies more than 2 mm
  behind the skin surface it is nearest to, none is closer than the requested
  clearance, and the build produced no skin warnings.
- **Pass with warnings**: a skin note (missing palette bones, rows cut to the influence
  limit, unused or unproven slots) or a sampled distance below the clearance.
- **Needs manual touch-up**: the fit check was unavailable, or a sampled point within
  10 mm of the skin lies more than 2 mm behind it. The check's local normal offset is not
  an inside-body proof.
- **Failed**: the outfit could not be fitted or built; a refused Fit action fails the
  outfit before Bake.
- **Cancelled**.

Even **Pass** is a sampled result on the editor's geometry; it is not a collision proof
and not game behaviour. Passing outfits can be bundled as one DMM pack folder
(`dmm_pack.json` and a mod folder per outfit), published atomically and never written
into the game or DMM's library; a cancelled queue writes no bundle.

AI connections reach this through `mesh_refit_*` tools. Reads: `mesh_refit_body_sources`,
`mesh_refit_shrink_tags`, `mesh_refit_bone_match`, `mesh_refit_settings`,
`mesh_refit_batch_status`. Edits, asked like every edit: `mesh_refit_set_settings`
(jiggle transfer, body hiding and port; null clears one), `mesh_refit_highlight_shrink_band`
(selects the body's approximate height band for a tag), `mesh_refit_batch_cancel`,
`mesh_refit_open_flagged`. Output, approved before it runs: `mesh_refit_batch_start`,
whose bundle folder passes the server's output-folder check. The MCP batch takes a game
archive body path.

#### Port & build options (Rust editor)

The Fit tab's collapsed **Port & build options (Experimental)** section drives the same
records as Build Mod, drafts and the tools above. It needs one loaded body and bound
garments (otherwise it says what is missing, or that morph data is still being
prepared). It has four blocks.

- **Cross-Body Port** shows when the rigs differ, **Cross-Body Port…** opens the Port
  Outfit window, **Refuse bones the body's skeleton lacks (recommended)** edits the
  stored port, **Pose-test in Rig** opens Rig & Weights with Pose preview on, to bend the
  ported outfit with the shared test poses and fix weights there, and **Stop porting**
  clears the port.
- **Transfer body jiggle (Experimental)**: **Strength %**, **Max surface distance (mm)**,
  **Region**, **Leave Rigid component pieces unchanged**, **Blend jiggle-bone weights**,
  then **Apply jiggle transfer**, **Undo**, **Redo**, **Restore original jiggle** and
  **Refresh preview**. The transfer is previewed live: the Build Mod transfer runs on the outfit
  as fitted in the editor (LOD 0), and **Show jiggle regions** and **Jiggle motion
  preview** read those bytes while Morph & Refit still blocks the PAC jiggle editor. The
  preview is vertex motion only (no decoded rig), leaves Parts over 40,000 vertices
  (or beyond 60,000 in total) unknown, and goes stale when the mesh changes; **Refresh
  preview** recomputes it. Commands change settings only and never move the mesh.
- **Body hiding**: **Load shipped shrink tags**, the **Shrink tag** list (**Unchanged (the
  outfit's own tag)** first), **Custom rule (Advanced)** with **Also hide** and **Stop
  hiding**, **Use custom rule**, **Use the shipped tag only** and **Clear body hiding**.
  Tags are read from the mounted game, so an outfit that is not from it cannot load them.
- **Batch Queue**: **Add outfit…** (archive picker, PAC files), **Remove**, **Clear list**,
  **Bundle into one DMM pack** with **Pack name**, **Start batch**, **Cancel batch**, a
  verdict per outfit and **Show in Browse** for flagged ones. An editor that opens while a
  batch runs, or after one finished, shows the queue at once.

Evidence: Rust headless interaction tests and Python tests that drive the commands
through a real authoring session. No visible, licensed-window or in-game run is recorded.

### Material presentation

The integrated Rust viewport reuses Archive Browser's complete resolved PAC/PAC_XML
material model together with the native material package for the same mesh identity. The
asynchronous resolver publishes the full model, its exact owning package, and the
acquired lease as one correlated result; native batch reconstruction is only a degraded
fallback because those flattened rows do not retain the complete dye and layer parameter
graph. Stale or cancelled results release their lease rather than leaving a
geometry-only package paired with new material rows.

Verification uses the complete archive identity (normalized path, source PAMT, PAZ
index, and entry offset), so two entries with the same virtual path cannot exchange
materials. CDMW carries that verified context into the isolated shadow package and
copies only bounded, hash-checked DDS resources beneath the session root, retaining
their role, LOD, and material range. Owner-conserved full-graph channels supersede
simplified package composites, while a package composite fills only a channel the
complete graph cannot produce.

A missing, incomplete, or unusable preview package leaves geometry editing available on
the neutral opaque surface and reports the exact texture fallback reason; it is never
presented as successful textured display.

#### Material handoff and relief

If another archive mesh is requested while a Rust Finish is still reaching its
terminal cancellation boundary, CDMW retains only the latest immutable open
request and its package lease. The current session closes first, then the queued
mesh opens once on the next UI turn; a late Finish close cannot tear down the
replacement session. A newer open request supersedes the older one, while an
explicit Close or application shutdown discards the queue and releases its
distinct lease instead of reopening work during teardown.

Height relief follows the same owner boundary. Rust uses the finite displacement
strength attached to the exact authoritative height input first, then the
owner's exact wrapper parameter, the native package amount, and finally the
renderer default. Layer-only and unowned diagnostic height inputs cannot leak
strength to another Part.

#### Renderer sampling

The D3D12 renderer selects 4x MSAA only when the adapter supports both colour resolve
and multisampled depth, otherwise it stays at 1x. Material samplers use linear
minification, magnification, and mip filtering, with 16x anisotropy when the adapter
supports it and a 1x fallback otherwise. **Solid + Wire** renders its wire pass with the
same scene depth test and no depth writes or forward bias, so rear edges remain behind
the surface. Only explicit **X-Ray** uses the no-depth wire pipeline.

Wire and vertex appearance pickers update the GPU overlay colours, and the Normals
overlay uses short, evenly sampled direction guides capped for dense meshes instead of
painting a spike from every vertex. The UV menu can switch directly to UV Checker so
coordinate edits have an immediate visible comparison. The mesh buffers stay resident:
same-topology position/normal changes update them in place, while a topology-generation
or ownership change replaces the affected GPU geometry.

The window waits when idle and requests another frame only for pointer/UI input, loader
or CDMW state, resize, or an immediate egui repaint. Edit-change colours compare a
same-topology gesture with its starting positions and distinguish outward, inward, and
tangential movement; these colours are preview vertex data only and do not alter the
authoritative mesh, materials, textures, or output. These behaviors have source/unit and
offscreen renderer coverage, not visible Windows or licensed-game appearance proof.

### Finish, cancellation and terminal outcomes

**Finish Edit Mesh** drains the shadow and prepares one replacement. Exact Game Asset
uses the existing exact validator and in-memory writer without fallback. Free Edit
rechecks the selected destination at Finish and again immediately before commit, then
proves the complete mesh through OBJ export and reparse. The authoritative mesh
revision, Geometry Layers revision, and Morph & Refit revision/state must all still
match the opening snapshot. Geometry, layers, object transform, output state, morph
profiles, and native Morph & Refit runtime then commit as one reversible `Rust Edit
Session`;

Undo and Redo restore that full state. Any rejection keeps Rust open and leaves
authority unchanged. Cancel, close, crash, protocol failure, or forced termination
discards the shadow and only its owned files. An accepted Finish retains validation
for that exact revision; subsequent edits require validation again before
**Build Mod** or **Add to Archive Browser** can publish it. Build Mod supports
DMM/CDUMM loose packages through owned sibling staging. The retained overlay
installation and restoration paths are unavailable following the DLC update.

Neither route rewrites source PAMT/PAZ archives in place.

Finish and Cancel record their terminal outcome before replying to the helper;
neither reads the disposed shadow session. A successful helper exit preserves
the accepted Finish or intentional Cancel status, including during worker teardown.
Late command replies cannot overwrite a terminal outcome, and reopening Hair
Tools during cleanup does not read a disposed session.
Mesh Editor's Current Tool Log retains its latest 2,000 status lines, including
progress, validation failures, and terminal outcomes. Copy and Clear act on this
tool's log without clearing another tool's output.

### State, controller and action ownership

`tab_ui_state.py` is the effect bridge into the domain reducer. Existing mixins still
send protocol messages, run workers, load packages and record diagnostics, but action
visibility, blocker reasons, report/output authority and the resident session payload
are projected from `MeshEditorUiState`. Serious synchronization failures record its
bounded snapshot with session, process generation, request, base/target/service/renderer
revisions and the stable recovery error code. The resident strip keeps **Close** at its
far edge.

It remains available while session work is active, confirms before discarding edits, and
returns Mesh Editor to its no-session state through the same nonblocking worker and
renderer teardown path. The Rust host remains visible before a session and after close
as a loading, availability, or result page. Opening an archive or file session replaces
that page with the process-owned child.

An accepted Finish disposes the shadow and groups the next steps into **Save and
reuse**, **Keep editing** and **Check**, with **Build Mod...** highlighted. Each
action has a clickable **?** explaining its result. **Resume current edit** retains the current setup;
**Start next edit pass** uses rebuilt game-format bytes as a new baseline.
**Build Mod...**, **Add to Browse Archives**, **Check mesh** and **Close this mesh**
act on the accepted revision. Overlay installation and restoration are unavailable.
`native_preview_payloads.py` and the old helper-status
path remain compatibility code for retained preview consumers; the direct editor does
not invoke them.

`controller.py` owns the feature-side edit-session bridge over `MeshService` and
converts edit results into native preview update payloads.

### Keyboard shortcuts

The Rust editor owns its keymap. `src/shortcuts.rs` holds the action IDs (control-contract
keys where one exists), Blender-style defaults, chord parsing and the override merge;
`src/cdmw_ui/keyboard.rs` dispatches keys, words tooltips and draws **Keyboard
Shortcuts...** (View menu and Hair Tools). A shortcut does what clicking its control
does and is refused with that control's disabled reason. Keys wait while a text field has
focus, a popup or the delete guidance is open, or a gesture runs; Escape cancels the
gesture, then closes an open top menu, then returns to Orbit, which also closes the
panel beside the tool rail.

Defaults: Q/G/R/S Select/Move/Rotate/Scale, Shift+G Grab, Shift+S Smooth, I Inflate,
P Pinch, Shift+W Bend; 1/2/3 Vertex/Edge/Face, B Rectangle, C Brush, A all, Alt+A clear,
Ctrl+I invert, L linked, Ctrl+numpad plus/minus grow/shrink, Shift+Z Visible/X-Ray
(Blender's Alt+Z is a global hotkey of the AMD and NVIDIA overlays);
F or numpad period frame, Home fit, numpad 1/3/7 (Ctrl for the opposite) views; Ctrl+Z
undo, Ctrl+Shift+Z or Ctrl+Y redo; Delete deletes. Pages, Click/Lasso, Operation choices,
yaw steps and hair tools start unbound. Held Shift/Ctrl override the Operation choice
for one gesture (Shift-click toggles); both modifiers are rebindable. They are read from
the raw window events at the moment of the press, because on a dense mesh the frame that
handles the click can run after the user has already let go of Shift.

egui reports numpad digits as top-row digits, so the window loop records each numpad
press beside the egui key it produced and the dispatcher pairs them. The host stores only
overrides under `mesh_editor/shortcuts/v1` (`cdmw/services/mesh_editor_shortcuts.py`),
sends them as `theme.shortcuts`, and saves the `shortcuts_changed` event. Its presence in
the theme is what tells the editor the host can save; unknown IDs survive a round trip.
Unlike the panel layout, shortcuts ignore the layout-memory preference.

### Command palette and tool actions

`actions.py` and `action_bar.py` own the Mesh Editor command palette and Qt tool
surface. They map visible tools to service command keys without applying edits. Topology
tools include local Subdivide and Refine Smooth. Their shared action descriptor owns the
200,000-faces-per-submesh safety cap, which is merged into resident requests before
caller overrides; a request the cap rejects reports the native reason and leaves the
resident session exactly as it was. Faces subdivide exactly; selected wires and vertices
expand to incident faces.

An unselected neighbour across the region border is stitched against the new midpoints
on its edges rather than left spanning them as a T-junction. The remapped selection
keeps the original vertices, the split wires, and the midpoints of fully selected wires
only, so repeating the command refines the same region instead of adopting the bled
boundary ring and quadrupling it per click. Face-selection values are compact face
offsets everywhere in the resident session; per-face source indices are ancestor
bookkeeping, never a selection space.

Geometry and selection are one native history pair, so one Undo or Redo restores both.
The Builder adopts the native remapped selection after remapping topology rather than
clearing its mirror independently. Delete is the exception: it intentionally clears
element selection after commit and never republishes the pre-delete native target
against compacted face offsets. For imported-model authoring, the Selection panel offers
**Create Part from Selection**.

It sends the existing `separate` command after current or provisional Brush selection
authority has landed, requires Faces from exactly one source part, moves those faces
into a uniquely named appended submesh, and retains the source part's vertex channels
and material route. The new Parts row is selected and revealed with its moved-face
count. Create New Item opens an imported source here with Faces as the target while
keeping Orbit as the neutral initial tool, then accepts a stable resident revision back
into its placement/build workflow.

Normal tools include service-routed recalc, tangent generation, flip, sharpen/soften,
weighted normals, and source-normal copy commands; cleanup tools include remove doubles,
delete loose vertices, compact orphans, winding repair, and hole fill. Widgets only emit
descriptors. **Remove Doubles** welds only coincident vertices whose UVs also match, so
UV seams stay split, and every survivor keeps its own normal. It supports **Exact Game
Asset** for PAC LOD0. Native
cleanup retains original-relative vertex and face lineage through Undo/Redo and
reopening. The exact writer retains each survivor's original skin and cloth record,
with deliberate weight edits limited to the proven skin lanes. Edit weights in
**Vertex Parameters** before merging; the survivor keeps its own edited weights,
without averaging other vertices' weights. Missing lineage, unrecorded skin changes,
invalid bounds and unsupported layouts remain blocked.
Moving vertices before **Remove Doubles** can finish in both Exact and Free Edit.
Earlier moves are checked against the cleanup's recorded input vertex count;
the final topology and source skin rows must still validate.
Deliberate weight edits followed by Remove Doubles also finish in either mode;
Free Edit's OBJ output still omits rig weights. Weight editing itself retains its
Exact PAC LOD0, resolved skeleton, palette and record-layout requirements.
Other cleanup actions rebuild the part under Exact output.

Distinct lower LODs remain unchanged. Independently stored, byte-identical LOD0
copies may receive the same verified cleanup only when their descriptor counts and
vertex/index splits also match. Their counts and offsets are updated and their
complete payloads checked against the rebuilt LOD0. A distinct lower LOD that would
outrank the new LOD0 still blocks output; no approximate correspondence is inferred.

The generic PAC full rebuild (replacement import, contract-free OBJ/GLB/FBX return,
Create New Item weight transfer) has no decimator. A part whose positions, faces, UVs
and normals are unchanged keeps the source's own lower-LOD records, with skin lanes
taken from the LOD0 vertex at the same stored position (else the nearest one) when its
weights changed. Any other rebuilt part writes its whole LOD0 at every stored LOD.
Parts are paired with descriptors by descriptor offset, and faces are addressed by the
stored triple the parser read them from (`SubMesh.source_face_slots`), because the
parser skips collapsed triples and descriptors with no live LOD0 face. A descriptor
the parser skipped is carried over byte for byte, or the rebuild is refused. Writers
refuse PAC files declaring more than four LODs, and part names that are not plain
ASCII or exceed 120 characters. The native C++ twin is used only for in-place patches
over dense index streams without clean-shading records; its full rebuild is off.

**Free Edit** writes the whole edited mesh to a new OBJ package, which holds geometry
without a rig. Finish therefore takes the editor's mesh as it stands: the recorded edit
operations, which tell an Exact writer what to put back into the source file, neither
limit nor replay it. Bone rows that follow changed geometry (Extrude, Inset, Split,
Merge) are accepted as long as they are valid. Weights changed on unchanged geometry
are refused, because the package would lose them.

`triangulate_display` and `quadrangulate_display` are deliberately not
among them: the service refuses both unless the caller passes
`allow_legacy_display_cleanup=True`, so they are legacy/archive-path helpers rather than
tools the rail may offer. `MeshEditorTab.update_editor_session_state()`,
`MeshEditorTab.update_editor_action_state()`, and
`MeshEditorTab.set_active_tool_state()` keep tool enablement and active mode state in
the feature tab, including embedded static-builder refreshes.
`MeshEditorController.apply_editor_action()` is the execution bridge for those
descriptors;

UI shells should emit actions, not implement edit commands.
`MeshEditorController.run_editor_action()` wraps that bridge with native preview update
packaging for action-bar consumers. Correlated resident updates treat every positive
helper request ID as an ordering boundary. A terminal selection may wait behind an
acknowledged geometry frame at the same revision, but it cannot be merged into that
frame or published under its ID. Cancellation or publication failure returns an explicit
rollback result so provisional selection cannot remain stranded.
`MeshEditorController.export_validation_report()` exposes the service-backed pre-export
validator for the active session.

The visible **Run validation** action executes it in a background worker. Its report is
stamped to the checked geometry revision; a later edit retires its output authority
until validation is run again while keeping the previous report visible as
last-known-good context. `MeshEditorController.workspace_summary()` exposes the
service-backed part, material route, UV channel, and skinning summary for panel
rendering. Whole-part selection belongs to the explicit Parts/PARTS lists: clicking a
row toggles it without clearing other selected rows, and the part context menu routes
clone/delete/normal actions through `MeshEditorController` and `MeshService`.

Material and texture names remain read-only diagnostics; no assignment or copy action is
exposed. `MeshEditorController.compare_summary()` exposes source-vs-edited topology,
bounds, scale, orientation, material, texture, and UV mismatch data for the workspace
Compare panel. Parts, UV Map, Rig, Compare, validation, and rebuild presentation all use
`MeshPanelSnapshot`: `ready`, `pending`, `error`, or `unavailable`, with the requested
session/revision kept separate from the revision that produced any retained value. Only
a matching session, geometry revision, request, and generation may publish a worker
result.

Selection-only resident revisions do not invalidate geometry reports, while an
acknowledged geometry revision does; expected native-snapshot gaps remain unavailable
instead of hydrating stale Python geometry, and unexpected exceptions remain visible and
enter the runtime diagnostic trail.

## Preview compatibility and output

Historical `d3d11_*`, `dotnet_*`, and `native_preview_*` Python names remain
where imports, settings, tests, or object names consume them. They construct the
shared Rust preview host; they do not launch the retired renderer. The old
resident C++ interaction packets are described in
[Mesh Core](../../../native/cdmw_mesh_core/README.md), separately from the
production Rust editor's shadow-session contract above.

### Preview profiles

Archive and specialist previews use the viewport-only `--cdmw-preview-session`
route. Their canonical Preview Core material packages, source bindings, role
cameras, and capture requests are owned by the shared preview services. They
are distinct from the editor's `--cdmw-session` route. Read-only source textures
stay with the model while geometry and UVs change.

### Validation and export

For an existing item, use **Open in Mesh Editor**. When fitting and removing Parts,
complete **Morph & Refit** first, inspect and **Bake** the fit, then **Finish Edit
Mesh > Start next edit pass**. In the next pass, exclude unwanted Parts
with the **Include** controls, then finish and **Build Mod**. **Add to Archive Browser**
offers the same handoff through **Browse Archives > Actions > Edited Results...**,
where another source asset can be selected. Combined archive Refit retains
each source asset separately; the handoff carries their edited output and captured
dependencies through later passes. A new independent item is not required for an
existing-path replacement. Removing geometry first can also start a later fitting
pass when that edited asset passes the game-format writer. Unsupported topology
cannot be made compatible merely by finishing or reopening it.

**Start next edit pass** rebuilds the accepted changes with the same
validated game-format handoff, then directly opens the current source asset as a
fresh editing session. Materials, textures, rig and captured physics dependencies
remain available; other edited Refit assets and generated companions travel into
later outputs. For the same source identity, continuation carries the verified
material model and its texture-package lease through session teardown, preserving
resolved texture layers, owner slots and colour parameters after geometry removal.
The new baseline still comes from the rebuilt mesh, without copying preview geometry.
It waits for the output worker to retire and drops a queued
continuation if the session closes or changes. Failed preparation leaves the
accepted working session available. It does not switch to Archive Browser.

**Resume current edit** reopens the accepted mesh in the existing working session,
keeping its output policy, Parts and fitting state. The original source remains
the reference; per-action Undo/Redo starts again in the reopened editor.
Starting the next edit pass from the rebuilt mesh starts with the
modified bytes as its new baseline and clears the previous pass's editing state.
Reopened exact sessions validate retained topology against the original source
mesh, rather than treating the edited shadow's opening geometry as the original.
This prevents a false `TOPOLOGY_CONTRACT_UNSUPPORTED` after supported deletion;
the source skin, topology and writer admission checks still apply.

The Refit archive picker excludes the current target from its source search.
That mesh is already loaded; **Load Armor** adds a different mesh. If the current
mesh is the armor, load or assign its body driver, then select the existing armor
Parts and bind them. A disabled Load Armor button without a different prepared
selection does not mean that modified PACs are categorically unsupported.

**Add to Archive Browser** prepares game-format output off the UI thread and
publishes complete results for the current app session without a folder picker,
rescan or change to the archive root. It preserves source identity, prepared
materials, textures, rig and physics resources, and starts the next pass from the
rebuilt bytes with clean editing state. It does not repair physics affected by
geometry changes. Missing source contexts or unsupported game-format rebuilding
remain blocked. See [Archive Browser's edited-result contract](../archive_browser/README.md#edited-mesh-editor-results).

Both result routes retain bounded, geometry-free material metadata for each
source asset. Saved results own independent texture-package and image-cache
leases, so closing the original editor or a reopened pass cannot remove their
resolved layers or colour parameters. Each reopened editor acquires its own
package lease; other fitted assets retain their own material owners. Results
remain session-local and do not survive restarting CDMW.
When rebuilding changes a PAC XML or PAMI material sidecar, the next pass resolves
the rebuilt companions instead of reusing the earlier material snapshot. This
prevents retained source bindings from hiding authored material changes.

**Finish Edit Mesh** retains its successful validation for the accepted revision, so
**Build Mod** opens immediately without requiring a second validation. Any later edit
invalidates that report; **Run validation** checks the new revision. **Export Mesh
File** publishes a separate rebuilt asset and report. **Build Mod** opens one form for
the mod manager, mod name, output folder, version, author and description. It publishes
**DMM** loose mesh packages or a **DMM Archive Group** in `0036/`. Both produce
folders for DMM. Saved archive-group choices reopen with that output selected.
Retired manager choices default to DMM Loose Mesh.

DMM owns the mount list, so that package omits `meta/0.papgt`. Packages contain the
replacement payloads and manager descriptors/markers only. The generated README and CDMW
baseline, compatibility and session records stay out of the mod; authoring records are
saved in CDMW's local `mod_export_history` store and remain discoverable for the exact
exported bytes. DMM uses only `manifest.json` for its metadata, without a duplicate
`modinfo.json`. The retained, no longer offered CDUMM writer uses `modinfo.json` with its
default `files/` directory, without a duplicate manifest or unused encryption marker.

Its detector accepts this layout and its importer reads mod details from `modinfo.json`:
[CDUMM
importer](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/blob/master/src/cdumm/engine/import_handler.py).
[DMM's changelog](https://www.nexusmods.com/crimsondesert/mods/633?tab=logs) documents
metadata lookup from `manifest.json` when `modinfo.json` is absent. **Create ZIP beside
the mod folder** adds an archive containing exactly the same files, with no enclosing
staging folder. **Open folder after creation** opens the completed mod folder only after
successful publication. Both options are independent and off by default. Existing
folders and ZIPs are never overwritten; folder names containing dots keep their full
name in the sibling ZIP.

#### Apply shape edits to all LODs

When a reshaped character changes back as the camera moves away, the game may
be displaying a reduced mesh. For an original multi-LOD PAC, reshape the
vertices without changing topology and choose **Finish Edit Mesh**. Then use
either of these per-export options.

- In **Build Mod**, tick **Apply shape edits to all LODs (experimental)**.
  Both DMM Loose Mod and DMM Archive Group support the option.
- In **Export PAC As…**, choose **PAC with shape edits at all LODs - experimental**
  in the file type list.

The default keeps reduced meshes at their original positions. The option uses the
original source in the current editing pass as its reference. Reopen the original
edit or draft to export it again. A new session opened on the finished PAC alone
has no record of how the original vertices moved.

This works on a single PAC with readable 40-byte records at every level.
Full replacements, added or removed geometry, island exclusions, guide creation,
hair sessions and combined refits are outside its scope. The writer matches
positions within each part. Where there is no exact match, it applies a verified
whole-part transform or interpolates movement from the original surface. Conflicting
seam movements, distant matches and incompatible layouts stop export.
Only positions and shared bounds change. The reduced meshes keep their own
triangles, normals, UVs, skin weights and physics records. Test seams, shading and
animation in game, especially around folds and closely spaced surfaces.

#### Rebuild broken LODs

CDMW 0.12.0-alpha.5 and older wrote each lower LOD of a rebuilt part as every Nth
triangle of the full model, so the part falls apart in the distance. Later versions
write the full model at every LOD, but a file built earlier keeps the damage through
a reshape, and so does every part an edit leaves alone.

Mesh Editor recognises the pattern when a PAC opens (`cdmw/modding/pac_lod_repair.py`)
and names the parts. The stored triangles must equal every Nth triangle of the full
model, renumbered in order of first use, and the vertices must have the same positions
or UVs. Loose triangles alone are not enough, because shipped parts have those too.

- **Build Mod** shows **Rebuild broken LODs from the full model**, on by default, only
  when a part is broken. The mesh needs **Finish Edit Mesh**, but no edit.
- **Export PAC As…**, Edited results and Blender Bridge's direct export always rebuild them.
- AI connections (experimental) list them with `mesh_lods`, and `mesh_build_mod` takes
  `repair_lods`.

A broken LOD gets the part's full model, vertex records included, so skin weights and
physics lanes stay right and the file grows. Other LODs and parts keep their bytes. A
file whose full model lost triangles after the damage can no longer be recognised;
import the model into the original game file again instead. PAMLOD files are not checked.

#### Keep layers underneath

**Keep layers underneath (experimental)** stops an edited garment cutting the
layers you tick where it used to cover them, for example `Lowerbody` to show
pants under a shortened coat, or `Nude` for the skin a trimmed garment now leaves
bare. It is off by default. The build reads the mounted
prefabs and `character/descriptors/partshrinkdesc.xml` on the output worker
(read-only), finds every prefab component that binds any edited outfit PAC in the
build (including worn sets and Morph & Refit builds, excluding the reference body),
and gives those components an output-owned shrink tag of the same byte length. The descriptor gains
a copy of each original rule without the kept layers. A replacement keeps its item
identity, so whole-part hide conditions, which match prefab name suffixes shared with
other items, stay unchanged. Ticking `Nude` therefore changes only this garment's
geometry cut: a whole-part hide rule, from this item or other equipment, can still
hide skin. Hair is not offered, since a helmet's hair hiding is mostly whole-part. Layers match
the rule's spelling regardless of case. A ticked layer the garment's rules never cut
is reported after the build and changes nothing. If none of the ticked layers is cut
(for example Lowerbody on the pants themselves), or no prefab binds the mesh, the mod
is built without its own descriptor or prefabs and a note names the layers the mesh's
rules do cut. It refuses when a prefab that mentions the mesh cannot be decoded
exactly, rather than leaving that item cutting. A Build Mod failure is shown in a
dialog as well as the status bar.
`mesh-editor-session.json` records the prefabs, tags and kept layers under
`layer_visibility`. The mod ships the whole descriptor, so another mod that ships it
replaces these rules, or loses its own. The preview does not simulate shrink rules;
test in game. In a Morph & Refit Build Mod it cannot be combined with Body hiding
(shrink tag): both change the same shrink tags.

The chosen mod name remains independent of the generated folder name. Cancelling the
form writes nothing, and changing the mesh or target while it is open requires
validation again. Output stages in an owned sibling directory and publishes once; stale
revisions, cancellation, and failure cannot leave a partial final folder or ZIP.

### Overlay installation

**Install to game...** uses the overlay workflow to prepare the exact mount change, carry-forward files,
ownership, and recovery targets for review before confirmation. The service
rechecks the game state, validates staged content, backs up through
`ArchiveMutationService`, and publishes the mount list last. The saved receipt
supports restoring the prior state and removing only paths created by that
installation through the overlay recovery service. Restoration is not offered
on the Finish page. Foreign groups are never adopted.

The worker reports a committed install even if cancellation arrives after publication.
An installation or recovery failure remains an error when cancellation is pending;
failed recovery includes the backup location. Cancellation alone does not claim that
a rollback was performed or succeeded.

### Localization and proof limits

The surrounding PySide controls and Rust's embedded editor receive the app's active
localization catalog, including custom translations. Native messages omit entries
identical to their English source text, which the renderer already uses as a fallback.
The session manifest carries the remaining catalogue whole, bounded to 4 MiB and
10,000 entries on both sides. A later language or appearance change that does not fit
one 256 KiB control line arrives as ordered `theme_translations_part` lines whose
joined text must match the update's declared length, SHA-256 and entry count; the
editor applies nothing from an incomplete, interleaved or stale transfer. An editor
build that does not advertise `ui_translation_parts_v1` keeps its current language
and the host reports the line limit instead. An unchanged theme is not resent. See the root
[documentation and languages](../../../README.md#documentation-and-languages)
reference for the current boundary.
