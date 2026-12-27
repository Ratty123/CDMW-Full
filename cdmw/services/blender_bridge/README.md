# Blender Bridge service

CDMW's side of the two-way link between a Mesh Editor session and Blender.
Blender runs the bundled **CDMW Bridge** add-on (`cdmw/blender_addon/`); CDMW
stays the only writer of game formats. Blender never imports `cdmw`.

## Owners

| Concern | File |
|---|---|
| Link states and Fast Apply rules (pure) | `cdmw/domain/mesh/blender_bridge.py` |
| Session controller: Edit in Blender, Review, Apply, Fast Apply, texture push | `controller.py` |
| Validate texture destinations, preserve packed channels and build a reversible batch | `texture_batch.py`, `materials.py` |
| Match changed parts and prepare a replacement from Review | `topology.py` |
| One link folder, registry row, mailbox, liveness | `link.py` |
| Package writer: tagged GLB, `package.json`, private companion | `package.py` |
| Stage, verify, review and apply a return | `returns.py` |
| Rebuild a deletion-only edit on the source's own vertex records for direct export | `deleted_faces.py`, `cdmw/modding/mesh_face_removal.py` |
| Hand a return to Import Replacement or Create New Item | `handoff.py` |
| Launch Blender detached; stage, build, validate and install the extension | `launcher.py` |
| Blender-first hub (Pull Rig/Body, search, local import, direct export, Send to Create New Item) | `hub.py` |
| Archive mesh/character/animation search & GLB preparation | `catalog.py` |
| Item display-name & localized search-alias resolution from CDMW's item catalogue | `item_names.py` |
| Whole outfits and worn items by their in-game name, and the models each one brings | `outfits.py` |
| Headless background engine (`cdmw --bridge-daemon`) when CDMW GUI is closed | `daemon.py` |
| Direct safe `.pac`/`.pam`/`.pamlod`/`.paa` & DMM overlay/loose mod writer | `exporter.py` |
| Live offscreen preview rendering & disk LRU cache (`preview_request`) | `preview.py` |
| Rig and body targets, DMM bodies, pose clips from the archives | `bodies.py` |
| Built-in Test Poses | `poses.py` |
| Live Link availability (preview disabled) | `live_link.py` |
| Poll worker | `cdmw/workers/blender_bridge_workers.py` |
| Mesh Editor glue (state push, polling, hub, Docked Textures, texture push) | `cdmw/ui/mesh_editor/blender_bridge_flow.py` |
| Rust panel (Output > Blender Bridge) | `tools/rust_mesh_lab/apps/cdmw_mesh_lab/src/cdmw_ui/blender_bridge.rs` |
| MCP tools | `cdmw/mcp/blender_bridge_tools.py` |

The Rust panel issues `blender_bridge_*` commands (capability
`host_blender_bridge_v1`, `cdmw/services/mesh_rust_contract.py`). They run on the
authoring worker through `run_command`; the tab's poll worker calls `poll()`. A
lock in the controller serializes both. Nothing here runs link I/O on the UI thread.

## Link and mailbox contract

The add-on resolves targets by link and asset identity. A closed link
invalidates its pending file dialog. Archive search, previews and export
receipts must match the request they answer. See
[`test_blender_bridge_workflow.py`](../../../tests/test_blender_bridge_workflow.py)
for the multi-link and delayed-reply cases.

- Link folder: `<workspace>/blender_bridge/<asset-stem>-<8 hex>/`. CDMW's private
  companions: `<workspace>/blender_bridge_private/<link id>/`. Blender may write
  only the first; every return is copied to the second and verified there.
- Two queues, `to_blender/` and `to_cdmw/`, of `<8-digit seq>-<type>.json`. A writer
  stages `.tmp` and publishes with `os.replace`. Sequence numbers are gapless per
  direction and both sides keep cursors, so either can restart and resume. A gap
  or a forged file stops the link: CDMW asks Blender to say hello again
  (`link_closing` with `restart`) and reads on from that hello.
- A request that fails is answered with a refusal, so Blender never waits for a reply that
  does not come, and the poll worker keeps polling. It reports trouble after 5 failed polls in a row.
- Payloads (GLB, PNG, `package.json`) are named by relative path, size and SHA-256
  and must stay inside the link folder. Limits: 256 KiB per control message.
- `<workspace>/blender_bridge/links.json` lists open links so an installed
  Blender can join one. Only CDMW writes it. The hub row has `kind: "hub"`.
- Messages: Blender to CDMW `hello` (including `addon_version`), `loaded`, `status`, `rig_pull_request`,
  `search_request` (with `category` & `hide_lods`), `asset_pull_request` (with
  import `options`: `load_textures`, `texture_max_dimension`, `load_skeleton`, `load_poses`, `rig_display`, `material_preview`, `attach_selected_rig`, `copy`, `item_name`, `body`), `local_import_request`, `preview_request` (`kind`, `path`, `size`, `yaw_degrees`, `pitch_degrees`), `export_request`, `config_update`,
  `return_ready` (including `texture_warnings`), `scene_report`, `goodbye`; CDMW to Blender `package_ready` (including `send_options`, `material_provenance`, `material_provenance_by_name`, `piece_source_path`, and per-part `weights_omitted` / `source_part_index` / `normal_space`), `hub_status` (including `bundled_addon_version`),
  `search_results`, `preview_ready` (PNG thumbnail + `.paa` summary or cache metadata), `export_result`, `texture_update`, `return_result`,
  `cdmw_changed`, `scene_command`, `link_closing`. Routes: `auto`, `edit`, `replacement`,
  `new_item`, `animation`. Export modes: `game_file`, `dmm_mod`, `live_preview`.
  Outcomes: `applied`, `refused`, `discarded`, `superseded`.
- `asset_pull_request` with kind `outfit` is answered by a `package_ready` of kind
  `outfit_pieces`: no files, only the archive path and item name of each model. Blender
  then asks for them one by one. `copy` (2 to 99) gives a second copy an asset id of its own.
- `scene_command` (`report`, `fit`, `add`, `show`, `restore`) asks the add-on about the scene
  for an AI connection; the add-on answers with one `scene_report` that carries the same
  `request_id`. CDMW sends it only to an add-on whose hello names `scene_commands_v1`.
  The commands never send, export or delete anything.
- Selective `Edit in Blender` & Exact Edit round-trips: `controller.edit_in_blender` accepts `include_textures`, `texture_max_dimension`, `include_rig`, `include_poses`, `rig_display` (`connected`, the default | `stick` | `hidden` | `octahedral`), `material_preview`, and `pieces` (Item Set submesh selection). `cdmw/modding/material_layer_bake.py` composites legacy dye/detail, Ver2 multi-layer `_colorBlendingMaskTexture` / `_detailMaskTexture`, BlendHeight, Eye, Hair, Skin ORM, and OpenGL `+Y` normal maps (with batched DirectXTex DDS decoding, ORM packing, and emissive factors) into cached PNGs at the chosen bake size alongside direct `dds_textures`, `alpha_cutout`/`doubleSided` flags, and `.pac_xml` fallbacks when `include_textures` is enabled; `sync_normal_space_from_sidecar` keeps sidecar `normal_space` synced across `controller.py` and `catalog.py`, while omitted skin weights, textures, cloth bindings, and unselected Item Set pieces are preserved from CDMW's private companion copy on return.
- Kitbashing, provenance & **Send to CDMW**: `cdmw/services/mesh_export_materials.py` embeds read-only `cdmw_game_material` provenance (`source_mesh_path`, `sidecar_path`, `wrapper_name`, `shader`, authoritative `baked_preview` / `baked_preview_roles`) across archive, local, session, and `Edit in Blender` pulls even with `include_textures=False`. `catalog.py` (`ArchiveMeshCatalog`) binds Preview Core layered materials when native core is available, `item_names.py` (`ItemDisplayNameResolver`) provides read-only item display names & localized search aliases, `daemon.py` runs the headless read-only Hub via `cdmw --bridge-daemon` (`gui_running: false`) and yields promptly when CDMW GUI starts, and `hub.py` persists `blender_bridge_private/pulled_index.json` across restarts so **Send to CDMW** routes edits, whole-piece worn-set deletions (single-piece redirect back onto the editing link or clear multi-piece guidance), and donor kitbashes into Mesh Editor, Existing Game Materials, Create New Item, or Clip Editor. `exporter.py` (`BlenderDirectExporter`) writes single game files and DMM mod folders without touching `.paz`/`.pamt` archives and performs unambiguous 1:1 `.pac_xml` shader transplanting (`inspect_dmm_material_transplants`).
- A hello that does not come within 60 s shows the link as "Blender did not
  answer"; a stale heartbeat (10 s) with a dead pid shows it as "Blender closed". A hello
  that comes later connects it again. **Edit in Blender** while Blender is still starting
  sends the mesh to that Blender and starts no second one.
- The protocol and rule modules under `cdmw/blender_addon/cdmw_blender_bridge/core/`
  are pure Python 3.11 and are imported by both sides, so a return Blender passed
  cannot be judged differently in CDMW.

An import with `texture_max_dimension` set to 0 or omitted inherits
`mesh_export/texture_max_dimension` from CDMW. Accepted overrides are 512, 1024,
2048, 4096 and 8192 pixels. The cap applies before GLB embedding and the
layered bake budget may reduce it further. An unchanged Blender working copy
uses the source fingerprint so a resolution change alone cannot send a texture.

## What a return must satisfy

`returns.stage_return` refuses, before import: a file whose digest or size changed,
a GLB that fails structure checks, a missing or extra Part, lost vertex ids, a
changed vertex or face set (edit route), too many bone influences, a texture that
names no Part CDMW sent, and a return made from an older package (`SUPERSEDED`).
Staged names come from CDMW's own indexes, never from message text.

A Blender mesh keeps one face per vertex set. A Part whose source repeats a
triangle lists those in `repeated_triangles` with a signature without them
(`topology_once`), so an untouched return passes, and the import puts the copies
back (`restore_repeated_faces`).

An `Edit in Blender` package holds the displayed shape with a rig that rests in it.
A model pulled from the archives, a worn-set piece included, is in the bind pose.
`returns.import_session_edit` reads which one a return is in from its rig and moves it
into the shape the session edits in. A skinned Part that needs that and came back
without weights is refused (`RIG_SHAPE`).

Apply is one Mesh Editor Undo step ("Apply Blender Edit"). An Archive Refit that is
not a worn set refuses `blender_bridge_edit` and `blender_bridge_apply`
("Finish this refit first, then edit the result in Blender."); the same stop is in
the Rust panel, the Review warning `ARCHIVE_REFIT` and `apply_staged_edit`.

Fast Apply stays off unless the user turns it on. It still opens Review for
`BOTH_CHANGED`, `TOPOLOGY`, `FIT_BAKE`, `CLOTH_DISPLACED`,
`CLOTH_TRANSFER`, `TEXTURE_OVERWRITE`, `BAKED_PREVIEW_TEXTURE` and `ARCHIVE_REFIT`.

Each review token identifies one return and the mesh revision reviewed. Apply
and Import Replacement require a new review if either changes. A Hub poll keeps
each return with its own sequence number, including when another return follows
it in the same poll.

The bridge checks that each returned PNG decodes and belongs to a unique
asset, part and role in the sent package. The editor uses `source_part_index`
to map visible parts back into the complete document. Queued texture pushes
expire when the linked package changes.

**Apply without Textures** (`skip_textures`) leaves the returned maps out and applies the
rest, for a map whose game texture cannot be told.

The worker resolves each map against the document's DDS sources, validates
the source hash and prepares both pixel states before committing geometry.
Existing unsaved paint is the pre-edit state. A shared file can receive only
one distinct result. Missing, changed, conflicting or ambiguous sources keep
the review available. The mesh snapshot owns the compressed changes. Undo
and Redo refresh the renderer, draft keeper and any matching dock.

Packed material maps use glTF G for linear roughness and B for metallic.
CDMW repacks ORM/ARM, RMA and MRA using the source layout and preserves
occlusion and alpha on return. Only explicit layouts or supported direct
materials qualify. A baked layered preview, ambiguous material or unknown
shader cannot establish the destination of those channels.

Review offers direct Apply for an eligible single model with one unambiguous
part or a one-to-one name match. The existing replacement writer preserves
target materials and validates transferred PAC cloth data against the decoded
guide tables for every LOD. A rejected transfer leaves the source intact.
Direct export writes moved vertices and deleted faces. When the exact PAC writer
refuses a deletion, for example because the close-up model would end with fewer triangles
than the next simpler one, each removed triangle is folded onto one that stays and every
count in the file is kept. It refuses added, joined or kitbashed geometry and points to
**Send to CDMW**.
A mod folder that already exists is written only when an earlier build of the same model
made it; anything else is refused with what the folder holds.
Import Replacement provides manual mapping within the sent subset. A worn-set
piece reopened on its own uses its local part indices.

For skinned PAC parts, keep the influence budget of each source vertex.
Mixed parts use four influences at cloth bindings and up to six elsewhere.
The Blender checks, weight cleanup and CDMW return validator use the same
source IDs. When Blender re-skins a marked PAC mesh during glTF import,
the add-on restores its original rest coordinates by vertex ID before
editing. The marker is removed immediately. The return still contains the
user's edits.

The [installed-asset checks](../../../scripts/mesh_verification/README.md)
exercise Blender, hair generation, fitting, materials and movement inputs.
They build separate packages to compare in DMM and preserve the original
mount. An in-game comparison is still required for clearance in motion.

A vertex made in Blender has no number of its own: Subdivide, Bevel and Inset blend the
numbers around it, and other tools write 0. `mesh_interchange_identity.number_new_vertices`
gives each one the number of the closest vertex CDMW sent, because the number says which
record of the game file its protected values come from.

## Skeletons

`catalog._fitting_skeleton` sends a model with a skeleton only when that skeleton has every
bone the file is bound to. It tries the file's own `.pab`, skeletons beside a loose file and
then every player skeleton in the archives, the one the file name points to first. Without a
fit the model goes out unrigged (`rig_missing`) and its weights stay in CDMW
(`weights_omitted`).

`bodies.CHARACTER_RIGS` names the folders of the playable characters' bodies. The game's
`cd_phm_oongka_00000.app_xml` puts Oongka's `5_pom` body on Kliff's `phm_01.pab`;
`14_ptm` is another people with a skeleton of its own. Damiane wears
`phw_00_nude_00_0001_damian.pac`, not the plain body of her folder.

## Outfits

The game data has no record of an outfit. `outfits.py` groups worn items whose internal
name agrees without its slot and material words and whose display names share a word of
their own. A family with one slot twice is split by material, or left as single items.
The models come from the items' own prefabs through `item_sets.worn_set_members`, for one
wearer: the body most pieces in the Blender scene were made for, else the one most of the
outfit's prefabs name. Oongka gets what was made for Kliff, except for pieces of his own.

## Add-on packaging

- Source of truth: `cdmw/blender_addon/cdmw_blender_bridge/` with
  `blender_manifest.toml` (extension id `cdmw_blender_bridge`, minimum Blender 4.5.0).
- `launcher.stage_addon` copies every file except `__pycache__` and bytecode into
  `<link folder>/addon/cdmw_blender_bridge` (for Edit in Blender) or
  `<workspace>/blender_bridge_install/source/cdmw_blender_bridge` (for Install /
  Update), and writes `cdmw_home.json` naming the bridge folder, so an installed
  extension finds this CDMW's links. Edit in Blender launches `launch.py` from the copy.
- **Install / Update Bridge in Blender** runs `blender --factory-startup --command
  extension build`, `validate`, then `install-file --repo user_default --enable`.
  It is the only step that changes the user's Blender profile and has no MCP tool.
- Only the Blender saved on Create New Item's Model step (`new_item/blender_executable`,
  **Choose blender.exe...**) is ever launched. The environment passed to Blender drops
  Python, Qt, `CDMW_` and PyInstaller variables.
- Frozen builds: `CrimsonDesertModWorkbench.spec` bundles
  `cdmw/blender_addon/cdmw_blender_bridge` into `datas` for packaged
  `Install / Update Bridge` and `launch.py` staging.

## Evidence

Keep the levels apart; none of them is in-game proof.

- Automated tests without Blender use owned fixtures and a fake Blender peer
  (`tests/test_blender_bridge_*.py`, `tests/blender_bridge_helpers.py`).
- The real-Blender proof is recorded per version in `tests/blender_bridge_proofs/`
  and listed in the add-on's `tested_versions.json`: Blender 5.1.1 on Windows, and 5.2.3 LTS
  and 5.3.1 on Linux, each with one windowed test, and 4.5.3 LTS on Linux without a window.
  All of it on owned fixtures. Each
  proof names its suites and source commit. Other Blender versions show an "untested
  version" note.
- Tests with several pieces in one scene run a background Blender against the real Hub
  (`tests/test_blender_bridge_scene_blender.py`, `tests/blender_bridge_scene_driver.py`,
  `tests/test_blender_bridge_recovery_blender.py`).
- Cloth guide data, test poses and Create New Item hand-off were checked on owned
  fixtures. Real game characters, jiggle and Live Link with the game are not covered.
- Regenerate the proof with `scripts/test_blender_bridge.ps1` (needs an explicit
  Blender path and authorization; it writes tracked files).
