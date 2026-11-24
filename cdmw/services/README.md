# Services

Owns business coordination boundaries shared by UI features. `ServiceContainer`
constructs archive, archive mutation, asset authoring, cache, diagnostics,
filesystem, Item Icon, mesh, Model Library, New Item, package, research,
settings, and texture workflow services.

Services may coordinate domain, core, modding, rendering, filesystem, and worker
code. They must not import PySide widgets or mutate UI state directly. Archive
mutation flows stay explicit, confirmable, backed up, and recoverable.

## Archive coordination

Archive UI coordination uses focused read, query, preview, extraction,
environment, and cached lazy workflow surfaces composed by `ArchiveService`.
`archive_catalogue_service.py` is the typed v3 catalogue boundary over the
shell-owned resident process client. It publishes bounded pages/batches and
converts only explicitly requested DTOs to the legacy `ArchiveEntry` shape.
After one unexpected worker restart it reopens unchanged sessions and
reconstructs only idempotent query/page/lookup requests; prepare, search, and
export writes are never replayed automatically.
UI modules never import archive implementation modules or the
`cdmw.core.archive` / `cdmw.core.archive_modding` compatibility facades.
Backups and Restore remain owned by `ArchiveMutationService`; long-running calls
are dispatched through workers. CDMW never writes into the game's archives: the
direct patch plan was removed, and what is left is Restore Backup (putting back
what an older CDMW patched, after a confirmation; backups are looked for in the
current backup root and in the system temp folder older versions used) and the
backup/restore pair of the switched-off overlay installs.
`tests/test_no_game_archive_writes.py` pins every caller.

## Preview services

`preview_workflow_service.py` and `preview_rendering_service.py` are cached,
lazy UI surfaces for preview preparation and low-level renderer/native host
operations. They preserve owner object identity without loading optional
preview stacks merely from importing the service modules.
`archive_workflow_service.py` applies the same identity-preserving lazy boundary
to archive export, attachment, model relationship, sidecar, audio, prefab,
weapon-swap, and index operations.

## Live Link

`live_link_service.py` owns Crimson Live Edit detection, the read-only probe, CDMW's heartbeat, "Open in CDMW" handoffs, Setup's two-key INI write (the only service write inside a game folder, under the "Live Link Setup" permit), staging, commands and the answer wait; it is plain blocking I/O for worker threads and imports no widgets. `live_link_promotion.py` keeps promoted live edits with a Mesh Editor draft or as a CDMW mod. `live_link.py` is the small registry through which Blender Bridge (`blender_bridge/live_link.py`) reaches the preview lane without importing UI. Contract and limits: `cdmw/ui/live_link/README.md`.

## Mesh and texture workflows

`mesh_workflow_service.py` and `texture_workflow_service.py` expose the UI's mesh/native
and texture/recolor coordination surfaces without eager imports.
`mesh_rust_authoring.py` owns the production Rust editor's disposable shadow session,
revisioned commands, and validated finish publication. `mesh_service_morph.py`
dispatches native body-slider and garment-refit commands with a bounded 90-second
budget. A failed command retains the previous service state and history.
`mesh_archive_refit.py` keeps each loaded body's or garment's source identity and
neutral-coordinate mapping separate; output validates every rebuilt asset before
publishing the combined mod. `mesh_service_resident_transaction.py` retains the
compatibility trust boundary for shared-memory terminal gestures.

Morph & Refit's optional output steps are separate owners: `mesh_refit_extensions.py`
validates the versioned `jiggle_transfer`, `body_hiding` and `cross_body` records a
draft or session carries; `mesh_refit_body_sources.py` scans DMM's library and stages
read-only DMM or local bodies; `mesh_refit_cross_body.py` matches skeletons and runs the
Build Mod retarget; `mesh_service_morph_jiggle.py` plans the jiggle transfer and owns its
Undo history; `mesh_body_hiding.py` retags outfit prefabs' `_shrinkTag`;
`mesh_refit_batch.py` runs the headless multi-outfit queue (UI-thread wrapper in
`cdmw/workers/mesh_refit_batch_worker.py`); `mesh_port_handoff.py` offers a ported PAC
to Create New Item; and `mesh_rust_refit_extensions.py` serves the Rust editor's Port &
build options commands and live jiggle preview.

It validates the shared-memory descriptor, session identity, revisions, topology
generation, tool/payload kind, and bounds before committing sparse geometry or selection
changes to `MeshService`. One accepted gesture creates one history entry; stale,
malformed, or rejected transactions fail closed. The helper keeps its native result
provisional until the correlated host decision, and accepted, rejected, Undo, and Redo
decisions resynchronize the resident `cdmw_mesh_core` mirror. `mesh_service_history.py`
owns history capture and restoration; `mesh_service_history_files.py` owns bounded Morph
& Refit file snapshots and atomic restoration.

Replacement publication keeps its checkpoint together so rollback restores the same
session state and owned files. Focused material-sidecar, text-search, Texture Replacer,
HKX-edit, and startup splash services provide the same boundary for their owning
features. UI code does not import `cdmw.core`, `cdmw.modding`, or `cdmw.rendering`
directly.

## Projects, DMM conflicts and Patch Health

`cdmwproj_service.py` creates, saves, adopts, links, exports and imports `.cdmwproj`
workspaces, and `cdmwproj_build.py` plans and publishes their unified DMM mod through the
other studios' contracts; neither writes the game or DMM except a CDMW-written mod folder.
`studio_project_components.py` turns studio edits into components. `dmm_inventory_service.py`
reads DMM 5's manifest, config and mod folders strictly read-only, `dmm_conflict_service.py`
scans and classifies colliding files, and `patch_health_service.py` audits projects and
mods against `game_identity()` and runs the review-first rebase for CDMW-written mods only.
`tests/test_dmm_conflict_inspector.py` and `tests/test_patch_health.py` pin the
read-only and never-touch-third-party behaviour on fixtures.

## Research and item icons

`ResearchService` composes archive analysis, reference queries, texture
analysis/report export, preview preparation, and transactional note persistence.
Research UI code imports domain contracts and this service boundary; the
`cdmw.core.research` module is compatibility-only.

`ItemIconService` coordinates library indexes, preview/payload generation, and
loose-package patching. `ModelLibraryService` coordinates local scans, SQLite
catalogues, downloads, and ZIP/import-path resolution. Their UI callers keep
slow requests in existing cancellable workers.

## Asset authoring integrations

`asset_authoring_service.py` owns discovery for active Mesh Core, xatlas, and
OpenImageIO components, plus source scene import, UV/tangent authoring, and
pre-mutation mesh health reports. Missing components are reported as
unavailable/configured-missing and must not break startup. Source maps stay
intermediates; DDS output remains on the existing CDMW/DirectXTex paths. Exact
component versions are opt-in discovery probes so normal startup does not run
external tools.

## New Item snapshots and planning

`new_item_service.py`, `new_item_snapshot.py` and `new_item_planning.py` are the
Create New Item's boundary: a read-only snapshot of the tables a brand-new item
touches, the plan that composes the core format owners into patches and
additions, a loose-mod or archive-group export, and overlay installs that go through
`ArchiveMutationService` and refuse while the game runs. The legacy direct-install
entry point refuses writes. `mod_merge_service.py` reviews selected loose/DMM mod
folders against recorded baselines and atomically exports a combined DMM package;
conflicts block output, and sources stay read-only. Overlay install,
migration, removal and restore stay in the focused `archive_overlay_*.py`
services; they stage complete output, keep an ownership marker and receipt, and
never adopt a foreign numeric archive group.

### Effect catalogue and placement

Effect catalogue, placement, character-reference, rotation, target-compatibility
and preview-model services decode archive facts off the UI thread and produce a
bounded, explicitly approximate resident package. `new_item_materials.py` and
the model-preview services share the canonical material route rather than
building a New Item-only renderer. None of these services mutates a widget or a
shipped archive on its own.

### Effect catalogue process

`effect_catalogue_process.py` spools effect inputs one at a time through the
snapshot's reader, then decodes them in an owned, cancellable child process.
This keeps Python effect decoding from delaying the UI and preview workers.
The existing catalogue lane owns progress, cache I/O and stale-result rejection;
the child receives effect bytes rather than the live archive index or reader.
Metadata decoding retains catalogue fields while validating the full grammar.

## Rust material packages

`mesh_rust_preview_package.py` adapts Preview Core's material graph for both
direct and full Rust preview packages. An untextured base layer may carry
Preview Core's absent-wrapper sentinel (`-1`), including when only detail
layers supply textures. The adapter assigns that source-free base its local
batch index while preserving its empty wrapper identity. Textured layers still
require valid wrapper ownership; the adapter does not assign them an owner.
Repeated material-layer references share one copied DDS resource per source
file. Source identity checks, cancellation, and atomic package publication
still apply, including when a repeated input changes during preparation.

### External image preparation

External-image DDS preparation uses each material role's colour space: base
colour and emission are sRGB, while normal and packed surface maps are linear.
Missing image metadata must not brighten colour pixels, and embedded sRGB
metadata must not alter roughness or metalness values. Explicit encoder policies
still take precedence; older preview packages are invalidated by the cache schema.

### Preview failure reporting

The Model Library preview subprocess returns preparation failures as an error
result and a nonzero exit code. The parent displays that reason; a frozen worker
must exit without opening a blocking PyInstaller exception dialog.

## Focused checks

Related tests: `tests/test_archive_mutation_service.py`,
`tests/test_research_analysis_async.py`, `tests/test_diagnostics_service.py`,
and the focused workflow owners listed in `tests/README.md`.
