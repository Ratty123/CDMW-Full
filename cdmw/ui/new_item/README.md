# Create New Item

Archive overlays are disabled following the October 2026 DLC update. Their
implementation is retained, but overlay export, installation, mounted-item
inclusion and overlay management/recovery are unavailable in CDMW. Descriptions
of those internal paths below document retained code, not available workflows.
DMM mod folders and portable `.cdmw` item packages are the available outputs;
other mod managers are not offered because they are not updated for the DLC.
The compact base/DLC authoring tables are supported; exported items still require
in-game verification. This does not re-enable archive installation.

`MOD_FOLDER_TOOLS_ENABLED` (`cdmw/constants.py`) is off, so **Merge mods** and **Check mods
for game updates** are hidden in current builds. The passages about them describe retained code.

## Contents

- [Shader experiments and transparency](#shader-experiments-and-transparency)
- [Rust interface](#rust-interface)
- [Build planning and preparation](#build-planning-and-preparation)
- [Implementation ownership and workers](#implementation-ownership-and-workers)
- [Templates and shared previews](#templates-and-shared-previews)
- [Imported materials](#imported-materials)
- [Placement and appearance](#placement-and-appearance)
- [Identity, stats and workflow navigation](#identity-stats-and-workflow-navigation)
- [Output review and Mod Management](#output-review-and-mod-management)
- [Visual Effects workspace](#visual-effects-workspace)
- [Model and Placement workflow](#model-and-placement-workflow)
  - [Use a saved gear replacement (experimental)](#use-a-saved-gear-replacement-experimental)
- [Edit, export, and reopen](#edit-export-and-reopen)
- [Mod manager exports](#mod-manager-exports)
- [Archive boundaries and recovery](#archive-boundaries-and-recovery)
- [Current game tables and extended authoring](#current-game-tables-and-extended-authoring)

## Shader experiments and transparency

[Shader experiments](../mesh_editor/SHADER_CONTROLS.md) share
typed controls with Mesh Editor, including per-variant choices and worker-prepared
resources for Model, Effects and dye previews.
The experiment selector marks incompatible choices **Unavailable**, lists the
experiments supported by the selected part, and explains each unavailable option's
required source material in its tooltip.

**Layered glass (experimental)** and **Sheer net veil (experimental)** use the
game's blended transparency pass, so glass behind glass and the far side of a part
stay visible; they suit see-through visors, bottles and veils better than the
one-layer Equipment glass. Their controls, formulas and limits are described in
[Layered glass and Sheer net veil](../mesh_editor/SHADER_CONTROLS.md#layered-glass-and-sheer-net-veil).
Template parts that already use `SkinnedMeshGlass` or `SkinnedMeshTransparency`
preview blended rather than solid.

### Transparent surface blending

**Transparent surface blending (experimental)** is available here for plain Standard,
Emissive and Translucent materials with a base colour texture, and existing
EyeCover materials. Select a part under **Model & Placement → Appearance →
Shader experiments**. This blends the selected surface with what is behind it.
The underlying game shader remains `SkinnedMeshEyeCover`; tool names describe
the effect rather than the shader's original use. The initial overrides are
**Colour mixing** 0.5, **Surface detail and shine** 1 and **Colour reduction** 0;
**Roughness** and **Metallic** initially keep their source channels.
Unchecked fields retain the source; missing inputs use explicit neutral maps,
avoiding the shader's stock face textures. Restore removes the experiment.

### Painting transparency

**Paint transparency…** opens a texture canvas directly from the selected part's
Translucency controls or Transparent surface blending controls. Imported models can be
painted before applying placement: the worker prepares a temporary model to resolve the
selected part's output textures, while placement stays editable and unapplied.
Already-applied models reuse their prepared bindings. Paint lighter for more
transparency, darker for less; Brush, Hardness and Opacity control the stroke. The red
overlay locates the mask on the colour texture; **Mask only** shows its greyscale
values.

Scroll to zoom, middle-drag to pan, and use Undo/Redo or Reset as needed. **Apply**
keeps the edit on this variant and updates the preview; Cancel discards it. Fill, Invert
and horizontal/vertical Gradient share the same undo history. Import/Export PNG uses
lossless pixels on the cancellable worker. Import requires the selected target's exact
dimensions and normal orientation; choose Gray for a grayscale PNG or explicitly select
R/G/B/A. Images are never stretched or automatically flipped. Export each target
separately.

#### Mask targets and restoration

Transparent surface blending offers **Colour coverage**, **Surface response**
and **Linked fade** targets. Switching targets does not copy or discard a mask.
Linked strokes change both masks in one undo step, including masks at different
resolutions using the same normalized UV positions. **Restore colour mask** and
**Restore surface mask** remove just that mask. **Restore colour channel** also
restores source colour parameters and raw mapping; **Restore surface channel**
also clears the uniform surface override. **Restore source shader controls**
removes the entire experiment. The painter's Reset returns to its opening pixels.

#### Channel behaviour and export

For Translucency the mask replaces base-colour alpha (white mask means zero absorption
alpha), including explicit overrides on opaque glTF imports and their source alpha
factors. Colour-only imports can also be painted; their material colour is retained in
the preview. Thickness, extinction and surface reflection controls still apply. For
Transparent surface blending, colour painting replaces material red, taking precedence
over uniform Colour reduction. Surface painting replaces `_alphaTexture.R` with `1 -
mask`, independently of colour: white fades normal and material contribution, black
retains full response.

Superseded uniform controls are disabled; removing the mask recovers their previous
values. White therefore means *more transparent*, not guaranteed invisibility or removal
of reflections. Only the selected channel is edited; BC7 compression can introduce small
differences in other channels. Other parts keep their source textures. Export creates
private BC7 textures with full mip chains and includes them in the DMM package.

#### Texture layouts and preparation

Painting uses one texture layout per part. Shared atlases and parts with several
different texture layouts must be imported as separate materials before painting. New
masks use the colour texture's proportions, up to 2048 pixels on the longest side, and
are resized to the material texture on export. Saved draft pixels are reused when
reopening the painter, avoiding repeated compression loss. Preparation runs on the
controller's cancellable worker; changing the model, variant or draft rejects an
outdated painting session.

Model and Effects previews use derived resources; visible appearance and game rendering
still require separate checks. For imported models, the Translucency painter reads the
selected material's source colour and alpha directly, preserving its alpha mode and
factors. It does not reroute glow, surface or export textures when preparing the canvas.
Pending imports first use the normal model conversion to establish temporary output
material bindings and reject shared atlases; this can take the same time as Apply
placement. Preparation is cancellable, and draft changes discard an outdated request.

Native template graph composition retains the painted colour/absorption channel after
composing its source layers; unrelated channels and owners still use the original graph.
Interactive painting and preview resources do not invoke BC7.

### Calibrated coverage

**Calibrated coverage (experimental)** is an opt-in mapping. Old drafts always load as
**Raw channels (compatible)** with their original numbers and masks. The preset fixes
the packed colour byte at 127 and exposes contribution in 255 steps, from 0 to 254/255.
A white colour mask fades this selected contribution toward zero: `q = coverage * (1 -
mask)`, `R = 254/255 - q`, quantized once. This is a numerical preset, not a
game-validated visibility control. The range is before BC7 compression, which can shift
endpoints.

Advanced raw numbers remain recoverable when switching back to raw mapping. Raw
combinations outside 0–1 show a warning: the viewport clamps colour weight, while the
inspected game expression does not. When the packed colour is inherited, its range
depends on that source value. The preview also omits the game's projection-dependent
surface weighting; it is not a distance-in-metres control.

### Painting hard cutouts

**Paint cutout…** is available under **Patterned reveal** for compatible parts. It
authors a separate, experimental hard-cutout mask: white removes pixels, black keeps
them, and gray is a threshold field rather than smooth transparency. The owned Wing
texture uses red=1 everywhere and blue=mask, progress=0.5 and inversion=0. This
neutralizes red's different UV scale and discards at `B > 0.50025`. Restore cutout mask
recovers the previous Patterned reveal settings; its optional animated reveal is a
separate mode. Base colour, normal and material bindings are preserved.

Each lower mip keeps the nearest representable removed pixel count at that fixed
threshold, with deterministic placement at tied values; tiny holes can still change at
coarse mips and during filtering. Alpha-coverage heuristics are not used for this
blue-channel formula. Source preview uses the same recipe/mips losslessly; export
encodes every mip as BC7 once. Sky/character backgrounds, animation, depth prepass,
shadows and LOD changes still need controlled game checks. Existing atlas/layout and PAC
part-creation guards remain in force.

### Transparency limitations

**Transparency limitation:** Overlapping transparent surfaces may show visible
triangles or other visual glitches in game, even within the same model. Avoid
overlapping transparent surfaces where possible. This warning appears beside
Transparent surface blending and Translucency controls; an approximate preview may not show the issue.

### Raw colour and surface controls

Colour mixing is stored in the low byte of `_eyeCoverDiffuseParameter` (256 steps); the
other bytes are preserved. The recovered colour weight is `2 * packedColour / 255 -
materialTexture.red`. It is not a whole-material opacity percentage. **Colour
reduction** edits `materialTexture.red`. **Surface detail and shine** edits
`_alphaTexture.red`, independently affecting normals and surface properties. The
roughness/metallic overrides replace material G/B and take precedence over the ordinary
Surface controls in preview and export. Colour and source normal maps remain bound;
colour, shine, reflection, depth and shadow behaviour still require in-game testing.

Glow and Translucency overrides must be restored on the same part before choosing this
experiment. Layered materials require a Plain PBR import first; they are not silently
converted.

### Approximate preview and encoding

Transparent surface blending has an **approximate preview** in Model & Placement,
Effects and dye viewports. Colour mixing and Colour reduction control colour coverage,
clamped to 0–1; Surface detail and shine independently controls normal-map detail and
highlights. This is a forward-rendered illustration, not the game's character G-buffer
blend: it does not mix the underlying object's normals/material, reproduce depth or
shadows, or predict exact game reflections. Weights outside 0–1 may behave differently
in game.

Surface detail and shine 0 alone does not remove the colour, and colour coverage 0 can
leave highlights when Surface detail and shine is nonzero. At the initial Colour mixing
0.5 / Colour reduction 0, colour coverage is effectively
1. Try Colour mixing 0.25 / Colour reduction 0 to compare roughly half coverage,
then adjust Surface detail and shine separately. Restore source shader controls removes
the approximation. Unchecked channels use source maps (missing alpha defaults to 1,
material red to 0); colour and channel overrides follow export's byte quantization,
before BC7 compression. Preview changes do not encode export textures. Choices persist
per variant and go through the regular build-plan/export workflow. Edited alpha/material
channels use private BC7 textures with full mip chains; shared source textures, other
parts and installed archives are untouched.

A part repeated in generated draw sections receives one shader choice across all its
sections; each section retains its own source maps and unchecked texture channels. Build
Plan logs identify the part, EyeCover texture, dimensions and mip count, forward the
encoder's 30-second heartbeat during longer conversions, and report completion time.
Identical 4x4 blocks reuse the same BC7 result, retaining the encoder's quality and full
mip chain while reducing repeated work on material maps. BC7 is lossy and channel values
are quantized.

The updated viewport shader reaches the portable app with the next explicitly requested
executable build.

### Character visibility test

**Character visibility test (global, experimental)** is a default-off checkbox
under Transparent surface blending. It tests character visibility behind the
material; it is not a fix for overlapping transparent surfaces.
Enabling it on any selected variant adds one shared
`renderpass/renderpassgbuffercharacter.xml` replacement to the mod. It disables
EyeCover stencil testing/writing in the character depth prepass and both character
G-buffer paths, and explicitly keeps depth testing with `GreaterEqual` and no
depth writes in the G-buffer paths. Other materials, shader code, cache identities
and render-pass order remain unchanged. This tests the missing-character/clothing
problem; it does not guarantee late drawing or correct lighting.

#### Global effects and conflicts

The test affects **all EyeCover materials, including character eye overlays**, while
installed. The viewport does not simulate the change. Use the same pose, equipment and
material values for the game comparison; remove the test mod and restart the game for
the stock result. Other mods replacing the same render file can conflict. Definitions
come from the active source and unsupported layouts stop planning.

A combined base containing the test retains it and produces an explicit warning when the
checkbox is off; use a base without the experiment for an off comparison. The exported
plan records the global scope and file hashes. DMM re-export with the test off retires
an unchanged test patch recorded for the same item. If its ownership cannot be verified,
export asks for a fresh mod folder instead of silently retaining the test or removing
someone else's render changes.

Owns the Create New Item tab: clone an equipment item into a brand-new one with
its own identity, model, icon, stats, shop placement and item groups, then write
it as a loose mod or install it.

## Rust interface

**Create New Item** always opens the Rust interface. The separate Rust entry and
the Rust/Classic presentation switch are removed. The Classic implementation is
retained in source as the offscreen workflow used by the Rust bridge, but cannot
be opened from the application. Both former saved tool keys resolve to the one
workspace, including Model Library and template handoffs, status, and detaching.

The Rust interface uses native egui controls and the existing native preview
windows. Python still owns the workflow, validations, workers, exports, archive
mutation service, and confirmations. File and colour pickers remain native
dialogs. Closing the Rust renderer or retrying it does not discard the draft or
plan. If the helper cannot start or stops responding, **Retry** reopens the Rust
interface for that same workflow without exposing Classic.

### Startup preparation

Switching to another tab during interface startup suspends the first-frame deadline.
Returning resumes startup with the same Rust process and workflow. Hidden time does
not count towards the state-acknowledgement deadline; visible startup and stalled
updates retain their existing timeouts.

After the main window is visible and startup dialogs finish, the shell preloads only the
archive tables on the existing cancellable snapshot worker. Create New Item's interface
stays unconstructed until opened; startup does not launch its Rust renderer or warm a
native preview. Controller and parser imports also run off the GUI thread, in an owned
preparation worker, before the data read starts. Automatic preparation waits for Browse
Archives to publish its cached catalogue; it does not start a second full archive scan
if the window paints first.

Automatic reads run at low priority and pause at cancellation checkpoints during
application input. Two seconds of idle time resumes the same read without
discarding verified progress. Opening Create New Item promotes its read to
requested work. Mod Management reads its own inventory and leaves the unrelated
preload paused during input. Shutdown can cancel a paused read without waiting
for idle time.

The full cached-catalogue comparison runs in an owned background process so its
temporary archive objects and garbage collection cannot stall the GUI. It checks
every parsed entry using the existing exact comparison, bound to a digest of the
parent's mapped catalogue. Only complete index fingerprints return to the snapshot
worker, which checks the mapped generation and current source bytes again before
using them. Changed sources, failed helpers and cancelled reads publish no snapshot.
The private `--archive-verification-worker` bootstrap route bypasses GUI startup;
the existing process runner owns cancellation and reaps the child before cleanup.

A completed comparison is recorded as `new-item-verification.json` beside the
catalogue generation: the catalogue digest, the source identity, the application
version and every parsed index's SHA-256. A later read with the same mapped bytes
re-hashes each index and adopts the record only when every digest still matches;
any mismatch, a different build or an unreadable record repeats the full comparison.
On the shipped game (2,052,577 entries) that turns a 26-29 s comparison into about
0.5 s, measured from source on 2026-10-26 with the game running. The first read
after the archives change still runs the comparison; its status says so.

Beside `new-item-verification.json`, parsed game tables, localized search names,
and the equipment search catalogue are cached in `new-item-snapshot.bin` using an
explicit versioned, LZ4-compressed binary format (never `pickle`) for default
disk-archive reads. Loading checks `APP_VERSION`, the catalogue digest, the
verified `.pamt` witnesses, live `meta/*` and DLC `meta/*` SHA-256 digests, and
pinned source file stamps, and restores the full `SourceTracker` provenance so
exports still verify live sources. Any game patch, Steam repair, DLC change, mod
mount/unmount, or corrupt or unwritable cache file falls back cleanly to a fresh
parse and atomically replaces the cache. Clean stock builds in `.cdmw` mode also
reuse the verified resident catalogue and its cached snapshot when its `.pamt`
set matches the clean stock install.

The child starts below normal priority only for an unpromoted startup preload.
Opening Create New Item, reading from the tab and other requested reads run it at
normal priority, and promotion raises an already running child and worker thread.
File-type groups are built from the mapped path bytes in batches; a row whose last
16 bytes cannot decide its extension (no separator or dot in that window, a trailing
separator or non-ASCII bytes) uses the per-row decoder, so groups and casing match
the row-by-row scan. Retained row lists favour the smallest groups within the
existing shared budget; larger groups still stream.

Opening the shared catalogue does not duplicate every archive path in Python. File-type
scans yield in small batches so input stays responsive after the archive list appears.
Opening the tab reuses the loaded tables or the read already in
progress, and starts the read itself otherwise. While Browse Archives is still loading
its list, the page waits for that list instead of reading every archive beside it.
**Read the archives** stays for a page that opened without a game folder. A failed preload keeps its error and
**Try again** action when the tab is opened, instead of retrying repeatedly. The shared
controller is registered with shell shutdown before either tool exists, so closing the
app still cancels the read.

Once the tab is opened and its data is ready, panel construction runs in separate
event-loop turns so the shell can handle input between panels. The loading view stays in
place until the complete workspace is ready. Template and model handoffs during this
setup reuse the snapshot and wait for the panels; closing the tab stops the remaining
construction and shuts down any preview already created.

Effect metadata loading starts when the **Create New Item** workspace is ready, using
the existing background cache/index worker, before the first visit to **Perks &
Effects**. Startup's data-only preparation does not load that optional catalogue.
Opening Effects reuses the completed metadata or the build already in progress; it never
restarts indexing. A valid disk cache avoids decoding again, and rereading the archives
refreshes the catalogue even before Effects is opened.

Catalogue discovery uses separate source tracking, so browsing unrelated effects does
not add them to an item's export checks. Planning still tracks the selected effect and
every authoring dependency it reads, and changed sources still invalidate the plan.
Metadata decoding reuses bounded immutable schemas only when their contents match and
collects catalogue facts in one traversal. Full authoring decoding and validation remain
available through the same Python parser.

A first build after a missing or outdated cache can still be in progress on an immediate
visit to Effects; the workspace stays usable while it finishes. The native window
resizes after Qt settles its container geometry, so the first opening fills the
workspace even when preparation happened in a hidden tab.

### Focus, layout and interaction

The embedded child takes keyboard focus on clicks and supplies its actual Win32 focus
state to egui. Field edits finish before navigation or dialog actions hide their
controls. Font size and button colors come from the current application theme; hover
changes color without expanding the controls. Selecting a template and then moving focus
to Find or another control keeps the renderer responsive. If the renderer stops
replying, its window is hidden asynchronously so CDMW can stop it and retry with the
same draft.

Buttons fit their labels and related actions stay together. Inspector lists fit their
contents, the navigation footer stays compact, and expanding Quick turn or other
inspector sections preserves the viewport size and splitter position. Rust lists and
table headings align left. Headings use plain text with sorting indicators where
supported, and draggable edges retain manually chosen widths. Content-sized columns
reserve room for their headings and values; stretch columns take the remaining pane
width without hiding the final price or parameter editor.

Material checklists keep long names within their pane and show the full label on hover.
Dropdown menus fit their option labels, including effect categories, up to the window
width. Colour indicators remain inset inside their buttons. The Emitters property table
expands into spare inspector height, keeping curve, texture and reset controls below it
and Apply placement outside the scrolling page. The navigation footer fits one control
row, and the shell status strip has a 30 px minimum height that can grow for the active
font.

Model loading keeps its label, percentage bar and Cancel adjacent; percentages use
reported work counts, while stages without a measurable total remain indeterminate.
Editable choices keep their text field and dropdown arrow on one row. Short tables use
their actual row and font heights, and narrow split panels scroll to keep every
inspector reachable. Context menus open beside the pointer; small dialogs fit their
fields and keep related actions together below the content.

Overlay installation confirmations and completion messages fit their text, with the
action buttons directly below it; long messages scroll within the dialog. Instructional
detail is available on hover over the relevant control or section; validation messages
remain visible. Popup and tooltip rectangles mask the native preview underneath so their
complete contents remain visible and clickable. Wheel zoom keeps the view-plane point
under the cursor in place in both preview and authoring viewports.

The overlay folder field accepts digits; leave it blank for Auto or enter a folder
number from 0036 to 9999. Projected dialogs retain their original results and block
edits behind them in the bridge without registering a second hidden Qt modal window,
which would disable the visible application. Template results fill the available height,
including a short final page, while inspector lists remain compact. Scrolling requests
more source rows only at the end of the loaded results, once per unchanged model and
page. Previous and Next navigate the projected pages.

Internal Name starts wider and header edges resize columns. Preview portals move the
complete native host, keeping its loading/status overlays in one stable slot and
retaining a layout placeholder while the renderer is restarted.

### Control projection and action routing

`rust_ui_document.py` projects the current controls, layouts, models and dialogs;
`rust_ui_actions.py` routes allowlisted input through their original handlers. Checkable
sections, including Glow and Translucency, preserve their checked state and original
toggle/click handlers when switched on or off from Rust. `rust_ui_bridge.py` checks
session, control revisions, enabled/visible state and modal ownership. Large result
lists and review text are paged; Copy retains the complete source text. Editable
descriptions support up to 1,048,576 characters. Unchanged rich captions/tooltips and
text documents reuse their derived text during the 100 ms presentation polling.

Caption reuse is bounded to 128 small values and resets on application-font changes.
Document reuse is keyed by the live document and its revision, with at most eight texts
of 1,048,576 characters; larger documents retain the normal projection path. Every
snapshot still checks current control state, and edits, Undo/Redo, replaced documents,
paging and stale-input rejection retain their existing behavior. Queued Enter and
focus-loss commits follow the acknowledged revision of the same text field, so typing
and immediately pressing Enter still commits fields such as the emitter's Sprite DDS
archive path.

Other controls retain stale-input rejection. `rust_ui_portals.py` retains preview window
identity across renderer restarts. Layout projection reads widgets and nested layouts in
their layout-index order without retaining Qt-owned `QWidgetItem` wrappers. Qt can
delete those items when moving a widget without invalidating their Python bindings,
allowing a later worker or control to reuse a stale address. Shared preview moves
explicitly remove their old layout items, and portal replacement retires both the
returned item and its binding before restoring or reattaching the viewport.

Captured icons use a native image-crop control with the original Reset and Use Selection
handlers. Dialog action buttons remain visible below scrolling content.

### Native contract and validation

The helper's hashed control contract must advertise `cdmw_new_item_ui_v1`. After
changing the native UI, build the local pinned helper with `./build_pyside6_app.ps1
-Mode onefile -BuildProfile release -NativeHelpersOnly`. The owned headless layout and
live transport probes are `tools/new_item_rust_ui_harness.py` and
`tools/new_item_rust_live_harness.py`; neither uses an installed game. The layout
probe's `--audit --material-controls` options include optional editing states, material
sections and owned dialogs. The ignored Rust test
`render_owned_ui_popups_and_scrolled_panels` reads captures under `CDMW_UI_AUDIT_ROOT`
and writes popup and scroll captures for inspection.

The live probe prewarms a hidden renderer and opens the tab with the same process.
The default hidden mode checks protocol acknowledgements, native window geometry and
shutdown; it does not establish rendered frames or keyboard input. Use `--visible`
for Win32 clicks and typing into the original Name and Find fields. That mode waits for
a rendered frame and foreground activation of the owned fixture; click the fixture if
Windows refuses automatic activation. It also checks that page switches do not reject
a finishing edit. Text fields retain focus when asynchronous search status changes
their surrounding layout. Its `--preview` option loads an owned
synthetic mesh into the pinned preview helper and checks camera captures, crop dialog
cancellation, renderer retry and process cleanup. `--visible --interactive --preview`
exposes the owned fixture with a second tool in its sidebar for normal Windows typing,
column dragging, dialog, navigation and tool-switch checks.

It asserts stable preview geometry from loading to ready. See `docs/test-matrix.md` for
focused checks. Helper builds do not repack the main application executable; use a
source launch to try this workspace before the next application package.

## Build planning and preparation

Current Tool Log is available as soon as the tab opens. One bounded log source
keeps archive-read progress, template changes, preview status, effect indexing and
Output messages, including messages emitted before the workspace is built. These
stages also enter `diagnostics_current.jsonl` through the shell's persisted activity
recorder, with elapsed time and the selected template key. Optional tool loading
shows a loading label before construction; archive loading keeps its placeholder
until the workspace has been constructed.

### Effect cache validation

Effects cache validation uses the snapshot's indexed effect-definition paths,
including emitter and preset dependencies. It never materializes unrelated model
or texture entries. Cancellation is checked while gathering and hashing definitions.
Background indexing reports progress and a bounded sample of incomplete metadata
with effect names and decoder reasons; incomplete metadata does not block template
selection. The Effects library retains the individual details.

### Source and overlay checks

Before planning, the worker checks the snapshot's archive/index revisions and
refreshes changed sources, including overlays removed by a mod manager or Steam
verification. The draft remains intact. Overlay output defaults to Auto; the
optional folder number selects a free four-digit group. Both disk folders and
PAPGT reservations are respected, including optional game archives absent on disk.
A stale ownership marker cannot take over a mount record replaced by a game update.
Large overlay payload checksums use the existing cancellable native helper so
building a mod does not occupy the UI's Python interpreter.

### DDS encoding and cache reuse

Native DDS encoding runs at below-normal process priority on Windows so its
parallel compression yields CPU time to the UI. Build plan reuses source-derived
translucent BC7 bytes within the session: the key includes the prepared image
(after factors, alpha and atlas baking), dimensions, mip count and encoder identity.
The cache retains at most 16 entries and 64 MiB. Waiting for an encode and the encode
itself are cancellable; failed or cancelled work is not cached. The first encode
still performs the full-quality conversion.

The shared native encoder also reuses unchanged DDS results for imported model textures,
viewport preparation, Apply placement and Build plan, including surface and emission
maps. This process cache is bounded to 64 results and 128 MiB and matches source
contents and every conversion policy, even when temporary paths change. Direct and full
viewport preparation can reuse the same texture bytes. Changed images, colour/alpha
settings, formats, mipmaps or encoders require a new conversion. Publication and
cancellation checks still run on reused outputs.

First-time BC7 encoding also reuses identical 4x4 blocks across bounded chunks and mip
levels; it preserves the original compressor and bytes. Highly detailed textures with
few repeated blocks can still take significant time on first encode.

### Layered material bake cache

Layered template translucency also reuses completed material bakes in a separate
session cache, bounded to 16 materials and 64 MiB. Its key includes the authored XML,
model path, source DDS contents and encoder identity. Changing only thickness or
extinction updates the material parameters without baking its textures again.
Source dependencies are still read and registered for provenance on cache hits;
failed, incomplete or cancelled material bakes are not retained.

### Progress reporting

Output shows the current Build plan stage and elapsed time, including source reads,
layer combining, colour/normal/surface compression, cache reuse and table planning.
The bar counts completed materials during a template bake and remains indeterminate
for stages without measurable progress. It does not estimate an encoder percentage
or time remaining. Progress travels through the existing worker signal; cancellation
rejects late updates, and the elapsed timer stops when the operation finishes.

### Overlay provenance

Overlay preparation checks source provenance once at the preparation boundary,
including recovery retries. Dependency analysis and composition share decoded
journals only within that call; composition still rechecks each reused journal's
hash. Backups, conflict checks and rollback remain required. Early preparation
stages appear in the operation log before composition begins. The post-install
archive refresh remains a separate background operation.

### Catalogue and archive reads

ItemInfo supports both the earlier compact records and game `1.0.0.3527`'s two
charged-sound strings (`_soundNameOnMaxCharged` and `_soundSocketNameOnMaxCharged`).
The socket name is serialized as text, even though the game hashes it after reading.
Exactly one complete layout must match; unknown or ambiguous records stop loading.
Cloning and field edits preserve both strings, including nonempty DLC socket names.
An ItemInfo read failure reports the source table, archive, row position and reader
details. The visible explanation identifies a possible game-format change, outdated
item mod or damaged data without claiming the error alone distinguishes them.
Patches that leave the item format unchanged do not require a new reader.

Read-only validation on 4 November 2026 against executable `1.0.0.3527` (Steam build
`26423880`) loaded 7,064 base and 1,552 DLC rows, producing 8,374 effective items,
464 stores and 1,789 item groups through the snapshot service. All 8,616 item stat
blocks rebuilt byte for byte. Owned fixtures cover both layouts, mixed base/DLC
tables, cloning and export readback. This does not establish packaged or in-game behavior.

Shops are chosen in `shop_picker.py`, a modal, searchable table (merchant, place,
type, line count, internal `Store_` ID and the items a shop sells). Checks are kept by
StoreInfo key, so filtering and sorting never change the choice. Only names confirmed
in game (`VERIFIED_SHOP_NAMES`) are shown as merchants; every other name is derived
from the key and marked with `*`. In **Add a new shop entry** several shops become one
INSERT route each in `shop_placements`, skipping shops already routed; **Replace one
shop entry** picks one shop and still needs its stock line chosen. The panel's
`store` combo stays as a hidden data holder; its popup, used while the wizard changed
pages, was where the crash in issue 30 was reported. One shop change invalidates the
plan once, an unknown shop name clears the stock lines instead of raising, and
leaving the step closes any open list popup.

Perk search results use a prepared list model shared with the compatibility
selector. Refresh preserves selection by item key without clearing native list
items, and replaced models and selection models are released safely.

The archive snapshot reads StatusInfo and EquipTypeInfo from either their legacy
`gamedata/binary__/client/bin/*.pabgb` / `*.pabgh` pairs or the newer
`gamedata/binarystaticinfo__/bin/*.staticinfobody` / `*.staticinfoheader` pairs.
A complete legacy pair takes precedence when both layouts exist; payloads and
headers are never mixed between layouts. These two tables supply names only.

With a matching Full archive session, snapshot workers open its generation-bound,
read-only catalogue and materialize only relevant rows. Parsed tables are reused
within the service while source metadata remains unchanged; each snapshot has
separate planning caches, and planning/output still checks source provenance.
Exact paths and filenames use the existing mapped FAI3 and ADI1 indexes with bounded
working caches. File-type lookups retain at most 131,072 compact row IDs across 128
groups; larger groups stream from the mapped catalogue. If the derived filename index
is still being prepared, filename queries scan without retaining a second name catalogue
and adopt the index when it becomes available. This creates no additional disk cache.
Older workers and standalone entry lists retain the existing archive-read path.
The shared preview, identity checks and output actions are available immediately;
Stats, Perks & Prices, Visual Effects and Distribution are built when first requested. Workflow
summaries read the draft without constructing those pages. Optional preview warm-up
still cancels and drains before snapshot publication; debug logs report its drain time.

## Implementation ownership and workers

`state.py` is the editable draft and the pure helpers (stat grid, spec from draft).
`controller.py` keeps the public controller, signals, draft and snapshot state;
`controller_preview_mixin.py`, `controller_model_mixin.py` and
`controller_task_mixin.py` own preview, model-authoring and worker-lifecycle behavior
without changing that public class. Every plan is pinned to a draft revision: changing
any plan input invalidates it, and a worker result from an older revision is discarded.
The controller runs the snapshot, plan, export, install and model import through
`cdmw/workers/new_item_workers.py` on one owned task lane.

The effect metadata index has a separate cancellable lane with CPU decoding in an owned
child process, so initial indexing does not compete for the UI interpreter. Effect
payloads are spooled one at a time, cancelled children stop before temporary-file
cleanup, and only complete results enter the existing metadata cache. The resident
placement workspace owns its serialized latest-wins package lane. Changing the effect,
item or reference rig cancels obsolete preparation before the selection debounce runs.
Already queued launches also reject stale generations, while the displayed scene remains
usable.

Effect manifests use compact JSON so dense item/character surfaces do not exceed the
viewport's 16 MiB manifest limit through formatting whitespace. Preparation retains the
full geometry without an extra deep copy and checks the serialized size before
publishing. Oversized packages fail on the worker without replacing the current scene;
rejected host loads retain their package and camera state for Retry until a replacement
is acknowledged or the workspace closes. Mod-folder and icon-folder scans are part of
that planning worker, never UI callbacks.

Shutdown requests cancellation and leaves live threads discoverable to the shell close
sweep; no New Item widget waits on its own worker. The `panels_*.py` modules edit the
draft and ask the controller for facts; `tab.py` composes them, and forwards install to
the shell. Queued effect-toolbar resize and post-install refresh callbacks are tied to
their owning widgets, so destroying the workspace cancels pending delivery.

### Searches and compatibility checks

Secondary catalogue searches and effect compatibility checks use bounded,
cancellable lookup lanes. Each lane runs one request and retains only the newest
pending request; results return through queued signals and must still match the
current snapshot and selection. Hidden Effects pages defer filtering until shown.
Perk, group and recipe results retain their display limits, while large bonus,
reward and tool dropdowns and the output file list use virtual Qt models. Plan,
merge and update review text is prepared on workers and inserted in small batches.
Name validation reuses immutable collision indexes and runs once per name edit.

### Import and session preparation

ZIP/FBX inspection, cold model bounds and Mesh Editor session cloning run on owned
workers. Accepting an edited import warms its baked geometry and preview caches
before publication; preview refresh never triggers a cold bake on the GUI thread.
Model/session results retain source, variant and revision checks, and rejected
sessions are disposed in the cleanup lane. Effect package retirement also uses
that lane, with exact package-root ownership checks. Closing either preview waits
for its owned renderer processes to exit before deleting their packages, while
the GUI continues processing input. Legacy recovery performs its read-only scan
on a worker before presenting the existing concrete mutation confirmation.

## Templates and shared previews

The Template panel searches internal IDs, every available localized item name, equipment
types and item keys with Archive Browser's normalized terms, phrases, alternatives and
exclusions. The snapshot worker prepares immutable equipment names and category
membership once. Find coalesces typing for 150 ms, then searches and sorts on one
cancellable worker; each edit immediately supersedes older work, and only the latest
result for the current snapshot can replace the list. Existing rows stay usable while
searching. Search shutdown returns immediately and keeps unfinished threads visible to
the shell's close sweep.

Its result table separates the internal name, English item name, numeric key and
equipment type plus authoring capabilities into five labelled columns. Column edges are
session-resizable, clicking a heading sorts the complete match set (including numeric
key order), and scrolling near the bottom adds the next 60 rows until every match is
visible. Startup and later panel growth distribute all available width across the
columns instead of leaving an empty strip.

An explicit mouse click starts selection immediately, while keyboard row navigation
keeps its 180 ms latest-row settle so holding an arrow key does not rebuild every
dependent step along the way. A cancellable worker resolves the selected family,
material parts and validation facts before publishing it to the UI. Only the latest
selection can publish, and shared snapshot validation indexes are reused.

It mounts the same resident item viewport used by Identity and Model & Placement, so a
selected helmet, armour piece or weapon can be orbited and zoomed before the workflow
inherits it. Template handoffs search the catalogue once and select the requested row.
Search and results stay in the left column, with search and category on one row and
readable item names first. The resizable list receives more width than the preview by
default.

The workflow summary remains the one selected-template status authority, so Template
does not repeat it in another group or add a second camera explanation. Every shared
preview keeps the current orbit, pan and zoom controls in a footer outside the native
viewport. Initial package framing survives helper startup and progressive texture state
replay, while later explicit camera commands remain authoritative. Camera resets survive
superseded geometry and texture loads until the renderer acknowledges the new template.
Only selecting a different template frames automatically.

Switching tabs, variants, character references, display modes, imports, materials or
effects keeps the live camera, including gestures made while a package is loading. Frame
and the camera view controls remain explicit ways to reposition it. Template and
Identity only show the item: the shared viewport has no transform handles there and
ignores gizmo drags. Model & Placement has a **Show gizmo** checkbox next to the
viewport; Effects and its placement dialog expose the same preference. It updates open New Item views and survives
application restarts. Hiding the transform handles leaves the upper-right orientation
control available.

Model handles follow the center of the visible editable geometry, including its current
transform and comparison layout. Authored placement pivots and exported transforms
retain their existing meaning; an effect's handles stay at its chosen anchor.
Single-template geometry uses the same replacement-only layout as its textured package
so the initial camera stays centered when host presentation arrives. Model and Effect
Placement use one neutral studio lighting setup without a lighting-mode selector.
Imported glTF emissive factors also work without an emissive texture, including explicit
zero strength.

## Imported materials

Declared and discovered emissive maps stay bound to their owning material through import
and the final preview package, so a masked glow cannot become a solid white surface.
External image preparation budgets the whole batch before encoding: preview copies keep
their aspect ratio, at most 2048 pixels per side, and share the existing 128 MiB budget
for uncompressed colour/material/glow maps (including mipmaps and headers). Larger sets
use a smaller common preview limit instead of switching later maps to slow BC7 encoding.
Normal maps retain their existing BC5 format.

Downloaded images and export resolution remain unchanged; old preview packages rebuild
once to pick up the corrected bindings. Large image batches can run through two native
conversion workers when their estimated combined scratch memory fits 512 MiB. Small
batches, oversized sources and exports keep one worker. Both workers receive
cancellation, and a failed batch stops its sibling and waits for owned process teardown
before temporary images are removed. Scheduling does not change texture dimensions,
formats, colour policy or mipmap contents.

### Alpha modes and source material preservation

Imported glTF materials preserve their declared alpha mode and opacity, use
metallic/roughness factors as map multipliers, and draw blended surfaces in the current
camera's depth order. New Item previews use a horizontal Y-up ground grid for every
equipment shape. The camera selects the model's broadside independently: standing models
keep Y upright and open slightly from above; horizontal models open from above with
their longest axis across the viewport. Frame restores that view without changing model
placement, grip/socket alignment or wearable fitting.

A new template resets the camera even when its textured package arrives without a
geometry preview. Texture upgrades for the same model preserve the user's orbit, pan and
zoom. Older cached New Item previews rebuild once to replace sideways grids. Plain-PBR
exports keep each source material's roughness/metalness and emissive outputs separate
even when the Builder shares a colour texture between parts. After Mesh Editor deletes,
reorders or separates parts, material bindings follow the surviving materials so glass,
glow and texture ownership stay with each part.

New Item disables the Builder's automatic brightness balancing so exported colour
textures retain the authored dark detail and highlights shown in the import preview.
Generated texture reuse includes the material's factors, normal scale and colour
controls, so sharing an image cannot transfer another material's appearance. Textureless
colours and opacity factors are applied once, including an explicitly zero opacity.
Normal strength is baked once; a material without a source normal map does not inherit
another part's map. Colliding glTF material names receive distinct names based on their
source indices before grouping.

Binding an unrigged weapon to its template's hand socket preserves those source
materials, including textureless gem colours, opacity and normal strength. The exported
roughness/metalness map includes the source's scalar multipliers; separate OBJ/MTL
roughness and metalness maps are packed into the same game layout. Selected gem glow
stays on those materials; a source emissive map is retained even when the template has
no emissive texture slot, with its authored colour multiplier and intensity.

When source materials share a baked atlas, their emissive masks and relative strengths
follow the same UV regions; non-emissive regions stay dark. An explicit Glow colour on
imported Plain PBR parts replaces both their surface hue and emission colour. The
surface recolour retains texture value detail and alpha; atlas edits follow only the
selected materials' cells. Shared textures receive a separate output so unselected parts
retain their colours. Unticking a part restores its authored colours in preview and when
rebuilding the plan.

This does not remove lighting, metallic reflections or the experimental glass
approximation.

### Surface colour and reflections

**Surface colour and reflections**, under Model & Placement → Appearance, edits imported
Plain PBR materials independently of Glow and Translucency. Choose a part, enable
**Surface colour** or use **Match glow colour**, then adjust **Roughness** and
**Metallic**. **Low-shine** sets roughness to 0.9 and metallic to 0.0. Surface colour
replaces hue while retaining texture brightness and alpha; explicit surface colour takes
precedence over Glow's surface recolour without changing its emission.

Unticked channels inherit the source or the selected Translucency surface settings.
**Restore source surface** clears the selected part; switching the group off clears all
active surface overrides. Edits follow the selected variant, Effects and dye previews,
and Build plan. Shared textures and atlas regions remain separate, so unselected parts
keep their appearance. The controls affect the exported textures; game lighting,
reflections and experimental glass can still differ from the viewport.

### Glow and output precision

Source glow strength takes precedence over the template, faint emission keeps its
colour, and an unavailable declared emissive texture blocks export. The default
single-colour glow route reduces multicoloured emission to an intensity map and tint.
**Use RGB glow map**, described below, keeps the source RGB. Blend and mask textures
retain opacity precision in alpha-capable DDS output. For imported Plain PBR parts using
translucency, Build plan encodes base colour directly from the source images as BC7 with
full mipmaps.

This reduces colour compression errors amplified by glass absorption; it cannot remove
variation already present in the model's textures. Source colour/alpha factors and atlas
regions are preserved. Opaque parts sharing the same image keep their existing texture,
and standalone authored DDS inputs and prebuilt imports are retained. Rebuild the plan
from the imported source to obtain the higher-precision output; converting an already
compressed exported DDS cannot recover lost detail. The plain-PBR route reports
unsupported alpha mode/cutoff and double-sided shader semantics explicitly: preserved
alpha pixels do not establish matching game transparency.

Experimental glass requires an explicit **Translucency** selection for that material
part. A glTF `KHR_materials_transmission` hint alone never switches an untouched part to
`SkinnedMeshTranslucent` or supplies absorption defaults. Unselected parts keep their
normal Plain PBR conversion, base colours, surface maps and source emission, including
when another part is edited. Model and Effects previews follow the same selection rule.
BLEND/MASK materials retain the unsupported-alpha warning when their normal game shader
cannot reproduce the source transparency.

Existing exported or installed items need a new plan and export to replace an earlier
automatic glass conversion.

Glow, Translucency and Surface list every part of the template. A part whose material
cannot glow, or that has no colour texture to change, is greyed with the reason
(`NO_GLOW`, `NO_COLOUR`), and a template without an editable model says so (`NO_MODEL`).
A part whose material names no surface map gets one when its look is changed.

## Placement and appearance

The step has three columns. **Components** sits left of the viewport in a compact
list (name and a one-word state; the full model name is in the tooltip) inside an
outer splitter, `model_outer_splitter`; only the viewport/inspector splitter turns
vertical on a narrow window. The inspector on the right holds titled sections: the
**Model** form (File, Source, Weights, Rig, Notes, FBX; labels hide with their
import-only fields), **Mesh Editor and cloth** (Mesh Editor round trip, **Template
cloth / physics** and cloth-paint status), the Placement, Appearance, Dyes and Icon
tabs, then **Body underneath** for worn templates only (`template_is_worn`). A failed
import is reported in the Model section; a bone or rig refusal offers **Import again
with Transfer from template**. **Apply placement** and its status stay pinned below the
scroll area. The view options and the installed-model fitting reference sit under the
viewport, and the fitting reference is offered only for worn templates. The Rust
presentation draws every titled section with a header bar and quiets form captions, so
the other steps share the same look. **Skin weights…** is shown only for a model with its own bone weights.

Template models also support Move, Rotate, Scale, Glow and **Translucency (experimental)**
without importing a replacement. Template placement goes directly into Build plan;
Reset placement restores the authored geometry. Each selected variant receives its
own PAC/material copies, preserving UVs, skin weights and unselected materials.
Placement updates every stored LOD and its packed normal/tangent frame. Unsupported
or shared vertex layouts stop planning instead of publishing a partial transform.
Glow retains an existing emission mask or supplies a solid mask for the selected part;
the layered shader uses its emissive variant. Discard clears the imported appearance
and placement, and changing the preview source clears live material overrides before
the template is loaded.

### Retaining imported models

Choosing **Template model** retains an existing import so it can be selected again.
Switching away from a variant and back preserves that choice without applying the
retained import to the plan. Effects captures the selected source and the draft's
template transform before starting its worker; inactive imports and their applied
results do not override the template or acquire a preview usage lease.

### Animated glow

**Glow > Animation (experimental)** adds **Scroll U**, **Scroll V**, **Pulse speed** and
**Pulse floor** to templates and separate imported Plain PBR material parts. Hover over
a setting or its label for a short description, including the RGB strength, reveal,
softness and inversion controls. The shared Rust renderer blurs visible HDR emission
separately from surface colour and adds a restrained coloured bloom halo to the viewport
and captures. The halo uses remaining display headroom rather than clipping an already
lit surface to white. Effect particles use a separate HDR pass and bloom; see [HDR
effect pass and secondary layer](#hdr-effect-pass-and-secondary-layer).

Archive emission uses a conservative preview exposure instead of the old brightness
boost; imported glTF retains its authored radiance scale. Strength 1 and 4 remain
distinguishable; lower strengths retain more texture detail. The emission pass respects
depth, cutout, transparent coverage, animation and RGB masks; ordinary bright surfaces
do not bloom. **Preview > Dark mode** dims the background and scene illumination while
retaining emission strength and enough fill to read surface textures at moderate glow
strengths.

This is a viewport lighting simulation; it does not add game lights or change the
exported material. Focus a material number, then use the mouse wheel to adjust it. This
also works for translucency and shader experiment fields; scrolling over an unfocused
control continues to scroll the page without changing its value. Zero speed is static.
Scrolling changes only emission UVs, so it needs a patterned glow map to be visible.

Pulse speed is the shader's raw frequency, not calibrated Hz; the preview uses `0.5 +
0.5 * sin(pi * speed * time)`. The floor is capped by each pixel's emission before
pulsing, so unlit pixels stay dark.

### RGB glow maps

**Use RGB glow map** uses the existing source emission texture. RGB supplies colour,
alpha masks intensity, and its red channel acts as the reveal mask. **RGB strength**
uses the shader's 0..1 progress intensity instead of the ordinary Strength field; the
Colour button supplies a tint. **Reveal** 0 is off and 1 shows all glow. **Reveal
softness** and **Invert reveal mask** control the transition. Softness has a 0.001
minimum to avoid undefined division in the game shader.

This route preserves authored DDS bytes and encodes other source images as BC7 with
alpha and mipmaps. It leaves the base surface hue unchanged. A part without a source
glow texture reports an error; split atlased materials before animating their emission.

### Glow on skin materials

Skin parts using `SkinnedMeshSkin` or `SkinnedMeshSkin_Ver2` support static and
animated Glow in both Create New Item and Mesh Editor. Their colour, normal and
surface inputs are baked into an Emissive material, with nonmetal skin surface
channels and textures up to 2048px. RGB glow still requires a source glow map.
This conversion fixes dye colours in the baked textures and does not retain the
skin shader's subsurface lighting or dynamic skin effects; its appearance needs
in-game verification. Restore/untick or Undo recovers the original skin material.
Unsupported-material errors name the shader; animation/translucency conflicts
are reported only for a translucent material or an overlapping translucency edit.

Both options follow the selected variant, Model & Placement, Visual Effects and
Build plan. The export uses the matching `SkinnedMeshEmissive` variant and retains
other material inputs. Shader combinations that would drop wrinkle inputs, and
animated/RGB glow on the same part as translucency, are rejected. Switching to
ordinary static glow explicitly disables a donor's pulse, scroll and RGB progress;
unticking the part restores its authored material. Viewport timing and brightness
are approximations of decoded shader behavior; this feature has synthetic GPU and
export tests, not game calibration. Mesh Editor has the same controls in Parts.

### Underlying parts

**Body underneath (experimental)** sits in the **Selected component** box, below the
component list, and states the component it applies to. **Keep underlying skin/head**
and **Keep hair/beard** default off and belong to the selected component (one exact
prefab/model binding); every prefab component using that mesh gets the choice.
**Apply to all worn components** copies the two choices to every worn component that
has a template cut rule; the ground model and other items are untouched. A component
without a `_shrinkTag` (the ground model, for example) has nothing to keep, so the
choices are disabled with that reason. Whole-part hide conditions apply to the entire
prefab, so explicit skin/hair choices from its bindings are combined. Other equipped
items can still hide the restored parts. Helmet-owned item hair retains its template rules.

A component left out of the export draws nothing, but its template cut rule used to keep
cutting the body near where its geometry had been (the hidden placeholder triangle sits
at the original part's position, and shipped prefabs use a 0.2 `_shrinkMaskDistance`).
Planning therefore gives every hidden component an isolated profile without the skin and
hair receivers, or any clothing layer its rule lists, whatever its own choice says. Those automatic profiles never feed the
prefab's whole-part postfix copy, so hiding a companion cannot change the visible
garment's whole-part rules. A garment's cut rule also hides the body near its own
geometry where it leaves skin uncovered, so a revealing imported outfit usually needs
**Keep underlying skin/head** on its own component as well. The component list and the
Output step's **Components** tab show, per component, whether the body underneath is
kept or cut by the template rule.

**Keep these layers underneath** lists the clothing layers the current variant's
shrink rule cuts, such as `Lowerbody` (pants) under a coat. Choose **Find layers** to
read them; the lookup runs off the UI thread. Ticked layers are left out of the
item's cloned shrink rule, so this equipment stops cutting them where it covers them.
Clothing layers have no whole-part hide conditions; only the geometry cut changes.
When the choice covers several components, those whose rule cuts none of the kept
layers (and that keep no skin or hair) retain their shipped tag. A ticked layer no
rule cuts is reported in the plan and changes nothing. Item
packages (`.cdmw`) cannot carry kept layers, as with every shared descriptor change;
use DMM output.

Build plan gives the item owned prefab copies and named shrink profiles in
`character/descriptors/partshrinkdesc.xml`. Profiles omit the requested receivers,
retain incoming relationships and copy relevant depth settings. Matching conditions from
`conditionalpartprefab_postfix.xml` are copied to isolated prefab names with only the
selected skin/hair Hide targets removed. Normal appearance copies also preserve these
filename-based conditions when their new names lose the original suffix: leaving the
options off retains the template's hiding rules for comparison. Profile names retain
each original tag's byte length, avoiding binary relocation for visibility edits.

Unknown or absent component tags produce a partial-support warning; incomplete prefabs
and unsupported descriptor forms fail planning instead of guessing. Separately, the
existing mesh-path cloner may reject a readable prefab with ambiguous pointer lengths;
the error identifies that prefab and cause.

These are export experiments, with **no simulation of game cut behavior in the
preview**. Metadata checks do not establish in-game visibility. For A/B testing, export
the same translucent item once with both options off and once with the desired option
on, then compare one version at a time with the same character, hair, pose and other
equipment. Test skin and hair separately before combining them. Other cut volumes or
absent body geometry may still prevent visibility. The plan records each selected
binding, component tag and generated profile in `new-item.json`.

Shared descriptor files travel through ordinary loose export, overlay installation and
recovery. Use the previous exported mod as the base when combining items; separately
exported descriptors can overwrite one another's rules.

### Bone-offset fits

`character/descriptors/boneoffset/boneoffsetsample.xml` names prefabs whose wearer's
bones the game moves, turns or scales while that prefab is worn (shipped compatibility
fits such as Damiane's upper-body armours). When the plan copies such a template prefab
under a new name, it copies the entry under the new prefab name too
(`cdmw/core/bone_offset_table.py`) and records the pair in `new-item.json` as
`bone_offsets`. Everything else in the file stays byte-identical. Item packages
compose these entries per prefab name in Python and in the native composer, so two items
from fitted templates combine. Whether the game applies an entry to a prefab that only a
mod provides is untested in game; entries for shipped prefabs are observed working.

### Translucency controls

For the rose-window investigation's additional controls, use **Appearance → Shader
experiments → Equipment glass (experimental)**. This offers **Thickness**, **Absorption**
and **Shadow colour strength** on compatible template materials and Plain PBR imports.
Check only fields to override; unchecked fields retain their source values. Restore
separate Glow and Translucency overrides on that part first. Shadow colour strength is
exported for in-game testing and is not shown in the preview. Equipment absorption is
limited to 0–1; Mesh Editor's **World-object glass** uses the distinct static shader
and its 0–10 range. See [glass controls](../mesh_editor/SHADER_CONTROLS.md#translucent-glass)
for example values, compatibility and preview limits.

Equipment glass also converts layered Standard/Emissive equipment such as
`cd_phm_02_sword_0014`. It bakes the composed colours, normals and surface maps to
private textures up to 2048px, retaining each variant's appearance and glow inputs.
Dye colours become fixed in those textures. Missing source maps stop conversion;
unsupported shader families remain disabled. Game lighting may differ.

The Appearance page offers **Translucency (experimental)** for both template and
imported models. Enable it and tick the material parts to change, or use **Select all**
to check every part with one preview update. **Clear selection** restores source
materials with one update. Both actions retain individual absorption and surface
settings.

Highlight a checked part to edit its own settings without changing the other checked
parts. A part whose template or prebuilt material is already `SkinnedMeshTranslucent`
starts from its authored thickness and extinction; other parts start at Light absorption.
**Absorption preset** offers Clear, Light, Medium and Dense absorption; the
Clear-to-Dense slider adjusts the exported parameters together, with finer adjustment
near clear glass. **Advanced** exposes **Thickness** and **Extinction** from 0 to 1.
Defaults are 0.1 and 0.3 respectively; increasing either generally reduces transmission.
Texture colour, texture alpha and viewing angle also matter, so these values are not
percentages of opacity.

Selecting parts enables Plain PBR for imports and writes `SkinnedMeshTranslucent` with
`_thickness` and `_extinctionCoefficient`, preserving the chosen parts' texture
bindings. Only explicitly selected parts receive this experimental conversion; turning
it off restores their normal export route. Existing template and prebuilt game materials
remain unchanged unless selected. Settings follow each model variant; old shared-value
choices remain supported. Parts combined into one atlas must use the same absorption and
surface settings or remain separate materials.

#### Surface presets

**Surface preset** offers **Source surface** and **Low-shine translucent**. Low-shine
sets roughness to 0.9 and metallic to 0 without changing absorption. Check **Roughness**
or **Metallic** to override that channel on the highlighted part; uncheck it to retain
the original texture channel. These are absolute values from 0 to 1. Higher roughness
softens highlights and lower metallic reduces metallic reflections. Source surface
restores both source channels while retaining translucency. The same controls are
available in Mesh Editor.

Surface overrides create a private `_materialTexture` DDS for each edited material,
replacing only green (roughness) and/or blue (metallic), with full mipmaps. Source DDS,
colour, normal and glow inputs remain intact, including maps shared with other parts.
Defaults do not decode or re-encode surface textures. Both Model & Placement and
Effects apply the same explicit channel overrides in the renderer. Some game reflections
can remain; this is not a guaranteed reflection-free shader. Independent reflection
strength and refraction sliders are not exposed: the inspected normal skinned shader
path ignores `_refractiveIndex` unless its hidden depth-thickness mode is enabled.

#### Material preparation and preview

Python-decoded template previews prepare their texture slots and convert to the shared
mesh format before applying appearance edits, preserving texture bindings and leaving
the cached source unchanged. Native template previews retain each PAC wrapper name by
its material batch index. Glow, translucency and surface overrides therefore target the
selected part in Model & Placement and Effects, even when several parts share a material
name. Imported resident previews update without rebuilding geometry; template previews
recompose their cached native material inputs. Both restore source defaults when the
manual override is disabled.

Effects previews carry the same settings. Switching to Builder clears the automatic
glass preview. Returning to Effects after changing appearance refreshes its resident
item materials. The refresh cancels obsolete preparation while retaining staged effects
and the camera; price and other unrelated draft changes do not rebuild the preview. For
templates without a usable base-colour map, Build plan bakes only the selected parts
into Plain PBR textures before applying translucency. Each model variant bakes from its
own textures, and explicit surface maps derive from each variant's own material map.

This uses declared material inputs across item types, including cloth and fur on
helmets, armour and shields, without a separate shader-name restriction. Direct
diffuse/albedo inputs and the shared material combiner's colour layers, masks, tints,
normal and surface maps are prepared up to 2048px, with complete DDS mipmaps and game
normal orientation. Base colours use BC7 and retain source alpha. Authored emission
masks and colours remain bound; explicit Glow overrides still apply. Unselected wrappers
and source archives are unchanged.

The plan summary identifies the baked parts: their dye colours become fixed in the
textures. This conversion is approximate; in-game appearance remains unverified. Missing
textures and decode failures identify the part and source path instead of exporting grey
replacement textures. Dye previews use the same translucency choices as export. For
prebuilt imports, manual translucency changes only the selected shaders, absorption
values and explicitly overridden surface channels; existing glow, other parameters and
unselected materials are kept.

Surface-map and RGB glow encoding receive the request's cancellation event, including
prebuilt import and dye-preview routes. The viewport applies absorption to the
background separately from reflection and glow, without painting the opaque diffuse
texture over the glass. On adapters with dual-source blending it preserves RGB
transmission through sorted, overlapping layers; other adapters use a mean-transmission
approximation. As in game, only the nearest translucent surface absorbs: glass behind
glass, and the back of a closed glass part, are hidden, and overlapping glass at the same
depth looks darker (in game it can flicker). Light scattered inside the glass takes its
base colour, so Medium and Dense absorption on light colours look milky rather than dark.
Refraction distortion, game lighting and shadow behaviour remain approximate. These presets
describe absorption strength, not opacity percentages.

The glass shader can change apparent brightness and tint compared with an opaque
material; exact colour parity remains unverified. Verify the result in-game. Glow and
translucency can share a part, but the game's translucent shaders never read the declared
emissive map or colour, so the part does not glow in game. Export retains those inputs;
the preview does not draw them. A mixed opaque/translucent atlas must be separated or all its
materials selected, and missing material selections block export.

When Glow and Translucency select the same part, a warning below the scrolling inspector
names the overlapping parts. Static glow says the part will not glow in game; animated or RGB
glow shows an unsupported-combination warning with instructions to disable those modes
or deselect the shared parts. The warning updates immediately and follows restored
variant choices.

### Material finish, texture maps and handoffs

The Appearance page presents **Glow**, **Translucency**, **Surface** and **Shader
experiments** as collapsible cards (`collapsible_card.py`). Each finished section is
re-parented unchanged into a card with a header toggle, expanded by default, so its object
names, checkable states and signals stay as they were. The MCP `set_control` expands a
collapsed card before it edits a control inside. A **Material finish and maps** card
(`appearance_studio.py`, rules in `domain/new_item/appearance.py`) sits beside them.

- **Finish presets**: **Brushed Steel**, **Burnished Gold**, **Matte Leather**, **Woven
  Cloth**, **Dark Obsidian** and **Glowing Rune**. **Apply to selected part** sets the
  surface colour, roughness and metallic of the part chosen under **Surface**, through the
  Surface editor, and turns that section on. They are starting values; the game shader
  decides the final look. Without an imported model and a chosen part it reports that
  instead.
- A glow line states what the HDR preview does with the current Glow intensity: no
  light, a bloom halo above intensity 1, or a pulse. It is viewport feedback; verify glow
  in game.
- **Texture maps per part** lists the template model's texture maps, read from its
  `.pac_xml` on the template worker, with thumbnails. Thumbnails decode on pool threads
  through the DirectXTex helper, at most 16 per request, cached, cancelled on refresh and
  requested only once the card is shown. An imported model lists no maps yet.
  **Replace…** takes an image (PNG, JPG, TGA or DDS) for a colour map, encoded as BC7, and
  only a DDS for a normal, material or mask map, because colour encoding would corrupt
  them. The file is stored in the shader texture store on the controller lane and the
  draft records the override as `(material, parameter, digest)`. **Reset** removes it.
- An override reaches the DMM export, not the viewport: the row says "replaced in the
  export (the viewport shows the source)". Planning binds the stored DDS on that one
  material wrapper as an item-owned file that keeps the source texture's kind suffix, so
  the registry and DMM still classify normal maps and masks, and gives the item its own
  model family. Planning stops, and says why, for an item package (`.cdmw`), an item with
  variants, a draft without its own model copy, a texture missing from this computer's
  store, an unusable DDS, and a part the model no longer has.
- **Paint PBR / Masks in 3D…** opens the model in Mesh Editor, where 3D PBR Paint runs,
  and the status line names the tool to pick; the helper has no command to enter that
  mode. **Edit in Blender…** does the same, except that it sends `blender_bridge_edit` at
  once when this model is already open in Mesh Editor and the helper takes CDMW's output
  commands; a model that is still opening is not ready and gets the hint. Blender Bridge
  itself is documented with the Mesh Editor.

Evidence: source and headless Qt checks, including a draft byte comparison and planning
tests on owned fixtures. They do not show a replaced texture or a finish preset in game.

### Template preview preparation and caching

Moving to step 3 reparents that live viewport without rebuilding its package or
resetting its camera. Texture upgrades wait for an active drag or orbit to finish and
preserve the resulting placement. Snapshot creation reuses Archive Browser's published
path, basename and extension indexes. A valid durable material-package hit is accepted
before either preview builder, including packages produced by native Preview Core. This
cache probe never waits for unfinished texture dependencies. On a miss, the bare
template mesh loads while native materials prepare in parallel.

Its canonical material package is cached for Model & Placement and Visual Effects, with
texture resources leased until the consuming scene owns them. Effects uses the same
archive render settings as the shared template viewport. New Item reads the cache root
from the archive owner, just as Browse Archives does; warm-up, Model & Placement and
Effects share that native cache. The shell's cache mode and viewport settings remain
connected even though the shell and archive owners are separate objects.

Native material failures are reported instead of silently switching material pipelines.
With a resident archive session, `template_preview_dependencies.py` uses Browse
Archives' bounded association/preparation provider for every selected model and prefab.
Prepared PAC, material and DDS inputs are marked complete only after the whole selection
succeeds. Preparation is shared across previews, cached by archive session/revision, and
cancelled on replacement or shutdown. Only workers wait for it; the GUI never reads or
searches the complete archive catalogue to load a template.

The cache identity includes the native helper, rendering inputs, and archive-file
revisions so borrowed textures also invalidate correctly. Explicit archive reads with
preview caching enabled also prepare the native service and shared material indexes
using one small character model while the remaining archive tables load. It uses the
template preview's cache and captured render settings; unfinished warm-up is cancelled
and drained before the snapshot returns. Warm-up failure does not invalidate the table
snapshot, and waiting for the native service is cancellable. The data-only startup
preload skips this native warm-up.

On a cold native template miss, the geometry-only builder gives the viewport an
interactive mesh before texture preparation finishes. Preview Core supplies the textured
packages without recompiling their materials in Python; upgrades preserve the host and
camera. Standalone callers without native context retain the Python preview path; a
configured native material failure remains visible as an error. Rapid appearance edits
are combined over 80 ms before starting a package worker. Material changes retain the
ready mesh and its camera while the replacement prepares; they skip the bare-mesh
rebuild.

Template, variant, fitted geometry and character changes still establish a new scene.
Clearing the preview cancels pending texture work and ignores late renderer readiness.
Placement and character comparison scenes also consume that native template package.
They retain its complete material graph, layer masks, DDS bytes and material parameters
in the combined scene, including Visual Effects and template appearance edits. Rust
composes these same layers for archive and combined previews; Python does not synthesize
the template maps again. Native resources remain leased until the scene owns its copies.

The full material tier includes the reference, which comparison views can display
textured. Skeleton lookup filters out non-descriptor entries before normalizing archive
paths, while preserving exact descriptor priority and sibling skeleton/morph matching.
The template resolver follows every model dependency embedded in each part prefab and
composes the complete set in both preview stages; its cache identity includes the
selected template, all model components, and the prefab revisions. Right-clicking a
template row can copy the resolved primary model filename or open that exact model in
Archive Browser.

Shared Preview Core material packages reconstruct PAC RGB selector-mask tints before
grime and detail layers, so templates that borrow another numbered model retain the
archive-authored colour regions instead of inheriting the raw texture colours. The
selected template's logical prefab is authoritative when several items share a physical
PAC: its `_modelPropertyIndex` chooses the matching material block for every composed
model, and prefab order remains part of the package cache identity. The part-prefab
reader preserves both the original record layout and game 2.00.00's opaque per-record
tag-prefix byte exactly.

After a successful snapshot, the shell records the current `CrimsonDesert.exe` hash as
compatible with New Item Studio; a later unsupported-layout error mentions a possible
game update only when the executable detector proves a direct transition from that
last-known-good hash. Hidden Combat stats tables keep their data current but defer Qt's
content sizing until that workflow step is actually opened.

## Identity, stats and workflow navigation

Identity leads with the player-facing name and description, beside the same resident
item preview. **Technical identifiers** folds the internal name and manual controls;
its summary remains visible. Checks here show identity issues only; the workflow header
and Output retain cross-step validation. Item keys and model stems stay automatic until **Manual** is
chosen; manual mode starts from the same collision-free allocation the planner
would make. Identifier editors enforce the domain's character and 64-character
limits, and per-field state icons point at the exact collision or format issue
reported in the existing Checks box.

Issued item keys and model stems remain reserved across restarts, including after
more than 200 plans, so older exports absent from the current archive snapshot do
not lose their reservations. Reservations already discarded by an older build
cannot be recovered from settings alone.

An item keeps the key and stem of its last finished plan (`NewItemDraft.issued_identity`,
saved with the draft) when it is planned again for the same mod, so an exported item that
is changed and written again is the same item in a save. The plan warns with
`item_key.reused` that the earlier export has to be replaced, not enabled beside the new
one. A new item, another template or a different existing-mod base gets a new key.

### Recent items

Step 1 lists the last 20 items worked on, finished or not (`new_item_recent.py`,
`recent_items.py`). The draft is saved in the workspace while the item is edited; an
untouched template is not listed. **Open** loads it as a new draft with its settings and
issued key, and **Remove from List** forgets the entry only. An imported model is read
again from its file and placed as before. Transferred weights, Mesh Editor part edits,
added bones and the models of further components are not kept; the log says which of them
to import again.

### Wearable by

The **Template** preview has **Wearable by** beneath it. It preserves the template's
existing wearer selectors and lets the author add Kliff, Damiane or Oongka. Checked,
disabled characters are inherited; unchecking an added character removes only that
addition. Other selectors, prefab references, scales, conditions and drop entries
remain unchanged. Changing the template clears the additions.

`new_item_wearers.py` updates the existing `behavior_settings.prefabs` contract
(`item.behavior@1`), so DMM exports and continued `.cdmw` packages use the same
planning and reference validation as other prefab overrides. No new package field
or version is introduced. With no additions, the template stays inherited. Other
behavior overrides survive adding or removing a wearer.

This guided control accepts equipment with exactly one type-0 prefab entry;
other entries must be type-3 drops. Empty selectors mean unrestricted and show all
three characters as already allowed without turning that into a restriction.
It refuses multiple wearable variants, unknown roles, gimmick/craft prefabs,
and overrides that remove inherited selectors or change the entry structure. A
character can be added only when its exact selector exists in loaded StringInfo.
The loaded CharacterInfo records inspected on 2026-11-03 map Kliff/1 to `player_1`,
Damiane/4 to `player_2`, and Oongka/6 to `player_3`. Generic race/gender selectors and
other player variants are deliberately not inferred from these identities.

The control does not change bodies, skeletons, skin weights, model fit or conditional
body visibility. As confirmed by CC's author, a female Kliff still has Kliff's
equipment identity. Add Kliff explicitly; this new item's own selectors do not
depend on when Equip All Armor runs. Source data and owned-fixture export
checks do not establish successful equipping or appearance in game.

### Installed character models

**Model & Placement > Browse installed models…** opens the dedicated installed-model picker. It reads DMM's existing
`dmm/install_folder` setting or detects its usual installation location. **Choose
DMM folder…** selects the directory containing `DMM.exe`. `config.json` owns the
mods directory and selected modules. Metadata supplies installed versions; presence
in `definitiveLoadOrder` alone never means selected. A selection does not prove a
successful mount. This reader does not enable mods, mount them or execute ASIs.

Choose an installed source and equipment part, search by item name or model ID,
select a row, then **Show fitting reference**. The picker starts with the template part
and prioritizes Female Armor Fit over character components. Nothing is selected
automatically. Known part mismatches cannot be loaded through this guided picker;
part matching does not establish rig or body compatibility. Names are resolved
only through an item’s worn prefab, an explicit mod replacement rule and its
target prefab’s PAC reference. Unmapped models remain labelled unnamed.

Successful loading closes the picker and compares the reference beside the item
in Model & Placement. **Show fitting reference** toggles it; **Clear reference**
retires its private staging files after preview workers release them. It never
becomes `model_import`, a variant input, an icon capture, or an output dependency.
Import the author's own model and use **Apply placement** to change the item.
Failures retain the previous usable reference. Closing the picker cancels only
its pending reference load. Fit and Module are alternative
collections; neither is layered over the other. Creator provides shared dependencies. All loose
PACs in a chosen collection are listed. Module additionally resolves its declared
female-body replacement targets through PAPPT and exact, unique prefab references
in the loaded game. Unresolved targets are reported and unavailable. Unknown rule
or configuration formats are refused rather than interpreted as supported versions.

Discovery runs on cancellable lookup lanes, on opening and every 15 seconds while
the picker is open and idle; **Refresh DMM** checks immediately. Files and directory witnesses detect
replacement, deletion and addition without relying on a version-number bump.
References stage a private snapshot with declared DDS dependencies and proven PAB
joint identities. Material slots retain their exact sidecar bindings without
filename guessing. The original installed files are never edited. Installed
models and textures are preview/fitting references only, under the author's
2026-11-03 permission; none are bundled with CDMW or exported in DMM/.cdmw output.
Legacy internal callers that try applying or planning an installed import are refused.

An update refreshes the catalogue and clears a displayed reference; select it
again to adopt the new revision. Source witnesses are checked when preparing and
building the reference preview. Item settings and author-owned mesh edits remain
unchanged. References are not saved into continued packages.

New item identity does not imply new part identity: retaining game part names lets
separately installed FAF/FAM rules act in game. Custom/new parts do not inherit
those rules. CDMW emits no additional conditional rules for the mods' existing
parts. DMM 4.4.0+ output lowers owned PAPPT additions to `list_append`, key 0,
field `primary`, using the [public parser's PAPPT shape](https://github.com/exodiaprivate-eng/dmm-parser/blob/main/src/tables/pappt/info.rs).
Whole PAPPT files, replacements of existing records/private heads, duplicate names
and registrations without an emitted prefab are refused. Both direct exports and
composed `.cdmw` sends use this lowering. The existing operations filename stays
compatible; its DMM title is now **item registrations**. Dye rows continue to use
the new model's path and require compatible material mappings.

Read-only inspection on 2026-11-03 covered Creator 9.1.30, Fit 1.0.9 and Module
3.1: 78 Creator PACs, 868 Fit PACs and 438 distinct models referenced by Module's
491 replacement rules. The supplied Fit descriptor has 1,130 replacement rules.
These counts describe those installed files, not fixed compatibility limits.
Owned fixtures cover discovery, cancellation, stale results, texture/rig preparation,
reference isolation and additive export contracts. One installed Fit PAC was
previously prepared with textures and source joint identity. These checks do not
establish successful equipping or appearance in game.
Current Character Creator profile parsing, ASI behavior, automatic body selection,
conditional fitting and successful equipping are not established by this feature.
The existing 9.1.16 profile-reader contract is unchanged. Keep this integration
local pending game testing. Do not reuse earlier experimental exports that included
installed models; recreate them with author-owned models or original game parts.

### Stats and prices

Tier, required level and maximum durability inherit the selected template until
changed. Only verified field layouts are editable. Explicit `.cdmw` overrides
use the required v2 [`item.properties` capability](INDEPENDENT_ITEMS.md#tier-required-level-and-durability);
equipment defaults retain frozen v1 compatibility. These raw values and their
effects on gameplay remain experimental.

**Stats, Perks & Prices > Item settings** (the **Repairs & Extraction** and **Item
Rules** tabs behind **Advanced**) adds repair materials and costs, item rules,
extraction rewards, use actions, cooldowns/charges and exact 64-bit price/stat
amounts. Load item references runs in the existing cancellable background lane;
selected resources, rewards and use definitions are checked during planning.
**Template > Usable items** also supports inventory-use templates without an
equipment mesh, retaining source appearance and actions. These features require
[`item.properties@2`](INDEPENDENT_ITEMS.md#extended-item-settings-and-usable-items).
Older capabilities and default equipment recipes retain their existing grammar.
Field locations and source dependencies are qualified; game/save behaviour and
timer/enum meanings remain unverified.

**Item settings > Stats and passive skills** adds, edits and removes regeneration
counters and raw level-based parameters within existing enhancement levels. It
also supports equipment passive skill lists and levels, with template inheritance
and explicit clearing. These use the separate
[`item.stats@1` capability](INDEPENDENT_ITEMS.md#regeneration-level-based-stats-and-equipment-passive-skills).
Final status/skill dependencies and declared item-use table references are checked
and pinned. Level-based parameters are raw bytes, not flat bonuses; their gameplay
meaning and skill-level limits remain unverified. Existing package schemas remain.

**Item settings > Inventory and consumables** edits consumable flags, raw type/tag
IDs, byte selectors, reserve-slot targets and transmutation material eligibility.
Lists can inherit, replace or explicitly clear; typed source references are
checked and pinned. **Max stack** accepts exact positive u64 text, including
grouped digits. Small stack edits keep the legacy recipe path; larger counts and
inventory overrides require the separate
[`item.inventory@1` capability](INDEPENDENT_ITEMS.md#consumable-behavior-tags-material-eligibility-and-stack-counts).
Raw IDs, enums and material-group parameters have unverified gameplay meanings.
Existing recipe, property, stat and field schemas remain unchanged; older readers
refuse the new capability. This is source/headless/owned-fixture support, without
native admission or game/save proof.

**Item settings > Extended item definition** groups secondary descriptions and
knowledge, linked items and bundles, flags, equipment and sharpness, presentation,
and world/economy data. Load definition references, select a section and field,
then check **Override selected field**. Edit the Value column; select a list to
add entries or select rows to remove them. Nested entries are edited and removed
independently. Loaded reference choices supply known IDs. Uncheck an override to
inherit; an overridden empty list clears it. Secondary descriptions use a source
item with an observed secondary-description namespace and receive owned localized
keys. **Source (English)** shows the source text; blank language overrides fall
back to English or that language's source text. The separate
[`item.definition@1` capability](INDEPENDENT_ITEMS.md#extended-item-definition)
preserves every earlier schema. Map icons require a qualified StringInfo name,
unambiguous UI texture XML and valid DDS. Raw routing, money identifiers, timers
and selectors retain unverified meanings; reference validation does not establish
complete transitive engine closure or native/game/save acceptance.

**Item settings > Additional item behavior** edits classification and links,
metadata, complete drop defaults, fixed/dynamic pages and inspections, inventory
events and docking, currency definitions, and conditional icon/prefab entries.
Load behavior references, select a field and check **Override selected field**.
The Value tree preserves exact integers and finite prefab scales. Select lists
to add/remove entries. **Enable section** creates optional data; removing its
root clears it. Uncheck to inherit; Reset and template changes clear overrides.
The separate [`item.behavior@1`](INDEPENDENT_ITEMS.md#additional-item-behavior)
capability preserves earlier package grammars. Source references and decoded
nested resources are checked; raw enum/hash meanings, discard Y bits and currency
price-floor units remain unverified.

**Write stock item package…** on Item settings exports the current combat/item
settings for the selected template directly, retaining its actual identity and
allocating no new item IDs. No new-item plan is required. Appearance, new-item
names and shop placement belong to normal new-item export. This uses the separate
[`item.overrides@1`](INDEPENDENT_ITEMS.md#complete-stock-item-overrides)
capability. Stock packages can select existing localization references; new
localized text still needs a new item. Source changes, conflicting edits and
changes to borrowed records refuse. Known nested references are traversed with
cycle/budget/cancellation checks; opaque auxiliary payloads remain pinned source
dependencies. These are source/owned-fixture and headless UI contracts, without
native registration, game/save, packaging or publication proof.

**Advanced > Game Tables / .cdpatch** (`game_tables_editor.py`) changes values in existing rows of other game tables:
bag sizes, drop set chances and quantities, NPC equipment drop chances, level experience,
skill levels and cooldowns, bounty increases, mercenary limits and gameplay switches. The
table loads through the `game-table:<table>` authoring index on the read snapshot, edits
are stored on the draft as `table_edits`, and planning applies them after the item steps
(`services/new_item_table_edits.py`), so a drop set the item also joins keeps both changes.
Rows a DLC replaces carry their DLC version; rows only the DLC has are locked, because DMM
does not take a mod's copy of a DLC table. Table edits reach DMM mod folders only: an item
package (`.cdmw`) records its own item, so planning one refuses while any are set. Their
effect in game is unverified.

Stats and gameplay perks are explicitly marked experimental. The Stats page uses
compact, alternating rows with columns that fill the enhancement card, alongside a
separate shop-price and stack card. The default view labels ItemInfo values as raw game
data and compares a selected cell with the template and shipped range; arbitrary stats,
flat values, extra levels and separate enhancement rows stay under an experimental fold.

The base-price table also owns draft-added money items: an empty decoded list can create
its first 1-Copper entry from Stats or Distribution, while a row whose all-empty stat
block has no safe anchor disables those controls and explains the format boundary.
StoreInfo placement never carries a second price.

One draft change on that step is one workflow-state refresh: every edit goes through the
panel's `_draft_changed` (refill the grid when its shape changed, then
`invalidate_plan`), the tab refreshes its summary from `plan_invalidated` alone, never
from the tables' own signals (Qt emits one per cell a refill writes), and the tables'
signals are blocked while they are filled. `build_context` is memoized per template on
the read-only snapshot, so a validation is set lookups, not a rebuild of the sets.

### Stats, Perks & Prices tabs

Step 4, **Stats, Perks & Prices**, has five tabs beside a docked **Live item summary**
card. **Stats & Prices** and **Perks, Sockets & Bonuses** always show. **Advanced** at the
end of the row adds **Repairs & Extraction**, **Item Rules** and **Game Tables /
.cdpatch**; a draft that already uses one of them, or a caller that opens one, shows them
too (`cdmw/ui/advanced_tabs.py`). Tab and group titles escape the ampersand (`&&`), because Qt otherwise reads a single `&` as a
mnemonic and drew "Stats  Prices". `panels_stats.py` owns the step; the earlier
step names (**Stats & Prices**, **Effects & Perks**) are gone, and Step 5 is
**Visual Effects** only.

- The summary card (`item_summary_card.py`, rules in `domain/new_item/step4_rules.py`)
  is read-only and refreshes from the draft after a short debounce. It shows the name,
  template, tier, required level, enhancement levels, the lowest and highest value of
  each stat column, sockets (inherited or custom), preinstalled perks, inherent bonuses,
  base price and the number of `.cdpatch` companion recipes. Its values are raw stored
  numbers; they say nothing about in-game balance.
- The nine Item settings pages are regrouped, not rebuilt. One `ItemSettingsEditor`
  moves between **Repairs & Extraction** (Repairs, Extraction) and **Item Rules** (the
  other seven pages) and shows only that group's pages. Its page
  indices, `views` and `item_settings.pages` stay as callers and the MCP tools use them;
  choosing a page from the other group switches to its tab. Enhancement and crafting
  recipes are edited in one place, Distribution's **Recipes** tab.
- **Ladder curve** on **Stats & Prices** (under **Advanced and experimental
  editing**) rewrites the selected stat column: **Linear**, **Smooth ease** and
  **Exponential** run from the column's first to its last value across the levels
  between them, and **× Factor** multiplies every level. Results are rounded integers
  bounded by the field's range, applied with **Apply to selected stat column**. They are
  raw stored values; a curve is not a balance claim.
- The **Perks, Sockets & Bonuses** page is still owned by the Visual Effects panel
  (the compatibility attributes are unchanged) and is mounted into Step 4, inside a
  scroll area that fills the step, when the tab first opens or when the Visual Effects
  panel is built. Customizing perks while Step 4 is shown opens this tab. The perk lists
  grow with the window: `fill_scroll.FillScrollArea` gives the tab the viewport's height,
  down to the layout's minimum for that width, and scrolls only below it, because Qt's
  resizable scroll area had sized the step at its preferred height at every window size.
- Perks are chosen through searchable Available and Selected lists with aligned
  headings. Filter chips narrow the catalogue to **All**, **Stat Gems** (`Item_Stat_*`)
  or **Abyss Skills** (`Item_Skill_*`). Perk search, labels and tooltips share one lookup
  for the immutable English table; loading a different table replaces it so descriptions
  stay current. Four perks is the evidence-backed default cap and five to eight requires
  an explicit experimental opt-in. Individual perk names omit experimental suffixes;
  details and limits are on hover.
- Socket unlock costs gain a searchable **Material** picker of every key shipped socket
  unlocks use, listed by English name and filled on a lookup lane; the raw key column
  stays editable. A warning appears above the shipped slot maximum. Inherent bonuses
  gain **Across enhancement levels** with **Scale selected bonus across levels**: the
  chosen curve runs from the selected bonus's value at the lowest level to the value
  beside it at the highest, clamped to the definition's shipped parameter range, which a
  hint shows. These are raw BuffInfo levels, not percentages.
- Authoring indexes load lazily and off-thread. A shared `AuthoringIndexAutoLoader`
  queues what the visible tab needs on the controller's single lane, cancels an
  in-flight load when the step hides, reloads on a new snapshot, and turns the old
  **Load** buttons into **Retry** buttons shown only after a failure or cancellation.
  Their click handlers are unchanged.
- **Game Tables / .cdpatch** holds the game table changes above and the
  **.cdpatch companion rules** group. **Attach .cdpatch recipe…** validates a
  `cdmw_cdpatch_v1` recipe, keeps it in the draft (`cdpatch_companions`, round-tripped by
  drafts; older drafts open with none) and lists it with its rule and table counts.
  **Remove** detaches it.

Companion recipes are compiled into the DMM export. Planning runs them after the game
table edits, against the table bytes the plan already holds, so a relative rule stacks on
the item's own change to the same table instead of replacing it
(`services/new_item_table_edits.plan_cdpatch_companions`). Nothing is dropped silently.
Planning stops, and says why, for an item package (`.cdmw`), a recipe that changes a table
Create New Item does not write (it writes `characterinfo`, `dropsetinfo`,
`gameplayvariableinfo`, `inventory`, `mercenaryinfo`, `skill`, `wantedinfo`,
`aimovespeedinfo` and `gimmickinfo`), a table the game archives lack, and a recipe the
`.cdpatch` engine refuses or finds conflicting. A recipe that changes no value of the current game is
logged and writes nothing. Item packages keep refusing a spec that carries companions.

Evidence for this step is source and headless Qt: pure curve, summary and queue rules, a
fake-controller index lifecycle (cancellation, failure, retry, new snapshot, stop), real
Step 4 tabs, draft round trips, and planning tests against owned fixtures. They do not
show the edited values working in game. The chips and bonus curve widgets were checked
through their pure rules rather than a click test.

### Step validation and navigation

The horizontal seven-step header replaces the old summary rail. Only the current page
uses the accent; clean pages receive a neutral check after they have been visited, and
untouched future pages keep neutral numbers. Existing validation warnings and blocking
errors add an explicit attention badge to the current or visited owning step, including
price and stat-block issues on **Stats, Perks & Prices**. Per-step tooltips and accessibility
text include the exact validation reasons.

The Effects preview and in-game verification caveats stay in those details and the plan
review; they do not mark applied effects as unfinished. Unapplied changes and actionable
validation issues still mark the step. Its footer keeps Back, `Step N of 7` and Continue
stable. Output hides Continue and keeps the file review on the left and destination
settings in a right sidebar.

## Output review and Mod Management

The sidebar groups **Mod folder** and **Independent item package
(Experimental) · .cdmw**, destination, plan status, **Build plan** and the selected
output action. Its
settings scroll independently while the plan status and output actions stay visible.

The experimental output writes a separate `.cdmw` file that **Mod Management > Mods**
sends to DMM. CDMW never installs into the game (decision 39).
Choose **Build plan**, then **Write item package (.cdmw)**. **Update an existing
item package** keeps the selected package's identity. CDMW refuses to replace a stock
override with a different item. Writing a new package creates a separate item.
CDMW assigns destination identities and
composes shared files automatically. Selecting it preserves the draft and manager
settings. See [Independent item packages](INDEPENDENT_ITEMS.md) for supported
formats, update/removal behaviour, identity profiles and validation limits.

### Mod name

For **Mod folder**, **Mod name** sets the package title shown by the selected mod
manager. Leave it blank to use the item's English display name, shown as the field's
placeholder. Editing this name keeps the current plan ready and changes only package
metadata; the item's names and internal identity are unchanged.

### Destination and plan review

Choose the output type and existing-mod base first, build the plan, then review its
file changes and full details. **Add to existing mod** changes the package being
extended. Only plan inputs clear the plan, including an in-flight result:
the existing-mod base and switching to or from the independent package. The output
folder, manager and mod name are applied when writing, so changing them keeps the
built plan and allocated identity. When a plan is cleared, the plan status says it is out of
date and why, instead of reverting to "not built". **My mods > Mod Management**
contains semantic-package merging and read-only game-update comparisons for mod folders. Overlay inventory,
Shared files and overlay recovery are unavailable. The remaining tools need no
item draft; opening them never performs a write.

### Mod Management workspace

Mod Management opens its own workflow and displays **Preparing Mod Management**
while its renderer starts. It shares the renderer host and operation controller,
but neither imports nor constructs Create New Item's authoring workspace. Shared
operations remain serialized; startup data preloading waits for an active
operation to finish before it begins.

### Output layout and logs

Output has three adjustable columns: **File changes / Details and warnings**,
**Activity log**, and **Destination**. **Build plan** sits under the plan status,
directly above the write or install action, so the sidebar reads in the order it is
used. Review text and activity scroll inside their panes without making the
page taller. The log is always visible and returns to the latest event when a
message arrives, including writes through the controller and beyond a full text page.
Output and Current Tool Log use independent text layouts, keeping the final line
fully visible at different pane sizes and after reopening. Older activity remains
available through scrolling and paging; **Copy** includes every retained message.
Progress and output actions stay visible beside the review.

## Visual Effects workspace

Shared section cards and accent primary buttons keep Continue, Build plan and Apply
placement visually distinct, with palette-based hover, pressed, focus and disabled
states. Step 5, **Visual Effects**, is a non-scrolling full-height page that holds the
effect library and placement workspace only. Gameplay perks, socket capacity and costs,
and inherent bonuses live in Step 4 (see [Stats, Perks & Prices
tabs](#stats-perks--prices-tabs)); the Visual Effects panel still owns that page, which
moves into Step 4 when the panel is built.

The navigator is a compact 46 px row; the outer pages do not repeat numbered titles
underneath it. Distribution fills the available height; Shops scrolls independently,
while recipe ingredients/outputs and reward routes use the remaining workspace. Recipes
and Loot and rewards are marked experimental. Longer active content remains scrollable.
Visual effects stay separate from gameplay perks: an effect adds no damage type or
status.

Effect support is structural rather than equipment-name based: the service dry-runs the
real component graft against every prefab the item will own, accepts only an all-target
success, and never edits a shared borrowed prefab.

Headless effect decoding and placement-package validation check source values,
dependencies and package structure. The windowless material-capture command does
not run the particle overlay simulation. These checks cannot establish the
animated preview's appearance or the effect's behaviour in the game.

The Effects tab uses 24 px virtualized table rows with the specific variant before its
source family, reviewed word splits, preserved numeric suffixes and visible Category,
Type and approximate Size columns; the exact stem stays searchable and appears in
selection details and tooltips instead of being repeated under every row. `No effect` is
the empty-state row. The library starts open; **Browse effects** toggles it from the
left end of the Effects tab bar, above the library and alongside the selected effect
name.

Its larger, bold button uses the active theme's accent colour so it is easy to find even
when the library is folded. Rust retains usable pane widths when it is reopened.
Playback controls are grouped at their natural widths and wrap at the rendered pane
width. Independent corner-label changes no longer invalidate tab navigation, and
rejected Rust inputs are recorded in Activity rather than a banner above the workflow.

### Effect library and readable names

The library keeps a short search field below its heading and result count, with the
category selector beside All / Loops / One-shot. There is no separate search row above
the viewport. A compact footer keeps the preview notice and compatibility messages
visible when the library is folded. Search matches all typed terms, without regard to
case, in the readable name, category, type and exact stem. Shared emitter, texture,
mesh and preset names do not add unrelated results. For example,
`fx_aftertaa_a__lightning_att1` appears as **Lightning ATT 1 · Aftertaa A**. Unknown
artist/character names and ambiguous codes such as ATT and EXP remain intact.

Categories match complete words and reviewed compounds, so fireflies are Wildlife,
medicine is not Frost, and generic shock effects are Impact rather than Lightning. The
specific variant supplies the primary category, with other explicit family traits
retained as filter tags. Authoring, emitter and non-utility resource names are fallbacks
only when the effect's own name supplies no category. Tooltips make this inference
explicit; names do not prove appearance or game compatibility.

The background index follows emitter and render/simulation preset dependencies once per
definition; the current cache version invalidates old dependency results and includes paths and archive
locations. Missing definitions are shown in tooltips without hiding otherwise usable
effects. Effects with missing or incomplete timing metadata show **Unknown**, rather
than being assumed to be one-shot. Explicit loop flags or a loop-name hint remain
usable.

### Filters, favourites and variants

Labelled All / Loops / One-shot filters, a result count and Reset filters make browsing
explicit; only matching effects appear in the results, alongside `No effect`.
Filtering preserves the staged effect in the selection heading and preview even when
it falls outside the results; clearing the filters reveals its selected row again.
Library labels and facts are prepared in short event-loop slices and reused across
filtering and placement changes. Unchanged rows retain their selection and layout, and
metadata column sizing samples a bounded number of rows even while the page is hidden.
Returning to Effects keeps the resident scene; changed inputs and failed updates still
retry. Favourites and Variants narrow the library.

The star, filters and Large thumbnails show their selected state, and library buttons
respond visibly to hovering and pressing. Variant families use the source prefix before
`__`, grouping named smoke, fire and spark variants together. Names without that
separator retain the bounded numeric suffix grouping. Generated layer and emitter labels
use the same readable names; custom layer names and exact exported effect references
stay unchanged.

**Save as...** asks before it replaces a saved effect of the same name, and **Delete** asks
before it removes one. The `new_item.effects` MCP tool needs `replace` for the first.
An effect sits in a copy of the template's model files, so templates without a `.pac`
(ship parts, for example) cannot have one; step 5 says so instead of failing in Build plan.

### Thumbnails and catalogue preparation

**Capture thumbnail** saves the current preview frame into the local library and reports
capture progress, success or failure. A saved capture immediately replaces the displayed
image and enables **Large thumbnails**, which expands the rows and loads only visible
cached images. Failed captures retain the previous thumbnail. Saved recipes contain
references and settings, never game assets. A replaced snapshot or catalogue cancels the
previous preparation; shutdown prevents late catalogue events from restarting it. The
hidden legacy selector mirrors only the committed choice.

Item preview preparation starts when Effects becomes visible, with one initial request,
instead of decoding the item while another step is open. `effect_item_source.py`
captures the selected import, placement, glow, snapshot and template key without
decoding them. Item parsing and baking then run in the existing placement package worker
alongside effect preparation; cancelled requests cannot publish their item mesh, and
source leases last through worker teardown. The preview thread is fully constructed
before it is attached to the resident widget, so child observers cannot resolve an
incomplete Qt thread wrapper.

Until a package loads, the workspace holds its preparation message in the viewport
itself (`show_preparation_status(..., hold=True)`), with an activity bar, over the
host's idle "Select a model to open Preview." text; a failed build stays there without
the bar. The status line under the viewport is kept for notes and shares the camera
hint's inset. The reference character and the item's socket frame are found through
`NewItemSnapshot.entry_paths_with_extensions`, which answers from the resident
catalogue's extension groups: walking `entries` decodes every archive path, about a
minute per cold build on the shipped game.

### Layers and emitters

A single inspector has **Placement**, **Look** and **Saved** tabs; **Advanced** adds
**Layers**, **Emitters** and **Stage**. Apply and Discard are pinned below their local
scroll areas. Placement and
Preview options are independently collapsible and start expanded. Layers add up to 16
effects with independent placement, visibility and appearance. Click a layer's name
to select or rename it; its separate checkbox changes visibility. Duplicate, Remove
and movement actions use the selected layer. Selecting another layer does not itself
create a draft edit. The inspector tabs size to their active contents
and keep actions together at the top. The preview tools, playback controls and Show
gizmo share one compact toolbar; Rust uses tool icons with hover labels.

The toolbar wraps only when its controls cannot fit the available width. Library actions
also share a wrapping row rather than separate rows for each group. Extra workspace
width goes to the viewport, while the inspector remains resizable. Apply and Discard
remain pinned when the inspector needs to scroll. Layer solo and emitter solo affect
only the preview, as does everything on the Stage tab described below. **Create from this emitter** starts a custom recipe from an existing
emitter; duplicate/remove controls change its emitter list, while the inspector exposes
declared emission, lifetime, force, velocity, size, rotation and atlas fields.

Overrides are opt-in, show inherited values, and unavailable fields are disabled.
**Emitters → Orientation** offers **Original**, **Follow placement** and **Face camera**.
Original keeps the source setting. Camera-facing flames, including Jwibul 1's main
flame, can look unchanged when the placement rotates. Select that emitter and choose
Follow placement to tilt its sprite with the rotation controls. This also preserves
the particle's own XYZ rotation; the choice is included in saved recipes and exports.
Colour, size and opacity curves use Start/Middle/End controls; portable JSON recipes can
retain up to 128 samples. Save, load, import and export retain the complete composition.
Playback speed, seek, seed, restart and preview quality support repeatable comparisons;
playback settings do not change exported files.

### Effect visibility and placement

**Show effect** toggles only the particles for comparison with the item underneath; it
never changes the draft, placement or camera. Move, Rotate and Scale use the thin
transform handles. The solid origin and axis helper meshes stay hidden, including after
scaling or restarting the renderer, so they cannot cover the effect. The reach cage
remains optional through **Show the reach**; toggling it does not move the camera.
Initial placement starts beside the combined item and character bounds with a small gap,
converted back to item coordinates for held weapons.

Choosing another effect keeps the current position, including a deliberate move to zero
or browsing through **No effect**. Saved positions and explicit layer changes retain
their own placement; changing the item or choosing Discard restores the draft's
placement. Selection, placement and look are staged; Apply publishes one draft change,
while Continue stays disabled and direct navigation offers Apply, Discard or Stay. The
reusable `EffectPlacementWorkspace` keeps one renderer resident, rebuilds effect/look
packages without resetting the camera, and retains old package files until the
correlated renderer acknowledgement.

Live placement and gizmo updates, including restart replay, send only the mutable
placement state; full effect definitions stay in the loaded package so complex effects
do not exceed the control-message size limit.

### Visual Effects stage

The **Stage** inspector tab (`effect_stage.py`, rules in `domain/new_item/effect_stage.py`)
sets how the viewport shows an effect. Everything on it is viewport-only: the values travel
to the Rust preview as presentation display keys through the host's `set_effect_stage` and
`set_effect_preview_controls`, and are never written into the staged effect, the draft, an
exported `.pae`/`.paem` or a `.cdmw` package.

- **Backdrop** chooses **Studio**, **Dark Arena**, **Dusk** or **Night Torch**,
  coupling background colour to `stage_env_scale` (`1.0`, `0.18`, `0.45`, `0.08`).
- **Light the item from the effect** enables up to four spatially clustered point
  lights (`set_effect_point_lights`) derived from additive sprites and GPU mesh/lightning
  emitters, shading surfaces, lit smoke and the floor.
- **Motion** (`Static`, `Idle sway`, `Weapon swing`, `Orbit path`) animates the stage
  transform so world-space (`!use_local_space`) emitters and ribbons trail cleanly behind.
- **Show stage floor** (`effect_ground_visible`) toggles the ground plane independently.
- The emitter list mutes an emitter when unticked in the preview only; **Solo selected**
  and **Show all** isolate or restore layers without changing exported data.
- A one-line notice states that stage controls are viewport-only, summarizes active
  approximations, and prompts in-game verification.

The `new_item.studio` AI tool (wire name `new_item_studio`) drives these same controls;
see [AI connection tool](#ai-connection-tool).

### HDR effect pass and secondary layer

This section describes the Rust preview (`cdmw_render_wgpu`, `cdmw_mesh_lab`) and Python
decoders (`effect_secondary_layer.py`, `effect_vector_field.py`, `effect_spline_track.py`,
`effect_preview_model.py`). Evidence level: source, DXC DXIL disassembly (`c424fdfd_ps` /
`a9338bec_ps`), read-only shipped `.paem`/`.dds`/`.spline` assets, and offscreen D3D12
pixel proofs; nothing here is a live in-game observation.

*HDR accumulation, composite, bloom & refraction.* Effect particles, B-spline ribbons,
crossed beams, and GPU-instanced meshes accumulate premultiplied linear light in one
shared `Rgba16Float` pass matching scene MSAA. Additive HDR pipelines bypass
`aces_inverse` so soft-edged sprites retain full bloom energy. Multi-mip bloom adds the
soft-knee halo. When `_sceneDistortionIntensity` is active, `prepare_refraction_scene`
captures the opaque scene + AO and `resolve_refraction` samples warped coordinates via
the `Rgba16Float` screen distortion pass.

*DXIL-verified particle materials, GPU meshes, ribbons & paths.* `@group(1)` binds
sprite, secondary, mask, coexisting base/normal companion, and repeat sampler; shaders
evaluate signed `_fresnelAlpha`, 2D RG distortion, `_emissiveIntensityExponent`,
`_uvTilingAndOffset`, `_useFresnelEmissive`, `_depthBiasAlpha`, `_dissolveAmount`, and
lit smoke in-scattering. `MeshParticles` accelerates all `_geometryType == 2` meshes,
`preview_effect_ribbon.rs` tessellates `_geometryType == 4` B-spline ribbons and
`_geometryType == 6` beams, and `preview_effects.rs` runs 3D RGBA8 DDS vector fields,
128-sample `SplineObject3D` tracks, carrier sub-emitter anchors, `_alignMode` `0/1/3/4/5/6/7`,
ground/surface decals (`_geometryType == 3/5`), and `_sequencePlaySpeed`.

*Animated materials.* Colour, normal, depth and refraction samples share the current
frame, next frame and blend. A separate `4pack` opacity sheet follows the same logical
frames across RGBA channels. When the primary sheet drives a temperature ramp, its
value sets the heat and the opacity sheet controls coverage. Ordinary masks retain
their own UV scale and offset. For additive beam animations, the preview uses the
weaker of filtered colour intensity and alpha to keep fine lines visible.

*Particle motion.* The opening front view keeps world Y upright even when the item
is wider than it is tall. The preview applies `_spawnVolumeAbsAxis` in volume space and
`_gravity` along world down. It approximates velocity mode 2 using the surface normal
or an outward direction, and mode 3 using the direction from the volume centre.
The decoder infers mode 2 when the installed emitter omits `_velocityType`. Other
modes and older preview files keep their XYZ velocity. These interpretations are
estimates based on the shipped emitter settings.

*Emitter point light.* `set_effect_point_lights` accepts up to 4 clustered lights as an
additive, depth-tested pass over opaque surfaces, in the resident and headless renderers.

*Secondary layer.* Each particle instance carries a UV offset and scale, a distortion
amount, an alpha-erosion threshold with an emissive edge, and a Fresnel mask for mesh
triangles. The effect texture binding has a second slot (`add_effect_texture_pair`) for
the secondary texture. Without one, the generic noise-style dissolve falls back to tiling
value noise; sprite distortion does not, and is drawn only when the emitter names
`_textureDistortion` (190 of the 560 shipped emitters). A secondary texture that cannot
be read is not a missing sprite: the shipped fire fixture's `cdfx_noise_001a_kdk_n.dds` is
found and shipped when readable.

*Names the shipped `.paem` materials use.* A read-only survey of all 560 shipped `.paem`
emitters on 2026-11-25 found these parameter names, and the matcher reads them first.
Their meanings are inferred from the names and the stored values, not from shader
analysis of these parameters.

| Parameter | What the preview draws |
| --- | --- |
| `_alphaTest` x `_alphaTestSpline` | A coverage dissolve over life, multiplied before clamping to 0..1 (shipped splines reach 4.9). It erodes the sprite's own coverage, not a noise field, with a hard cut. A constant value at or below 0.02 (shipped values sit at 0.001 to 0.004) is a plain cutout, not a dissolve. 88 emitters. |
| `_fresnelAlpha` x `_fresnelAlphaSpline` | A Fresnel fade over life, clamped to 0..16, on mesh triangles only; camera-facing quads are never masked. 27 emitters. |
| `_selfDistortionIntensity` | Warps the sprite through `_textureDistortion`. 190 emitters. |
| `_temperatureColorSpline` | Reported as the colour ramp the preview already draws as colour over life. 152 emitters. |
| `_textureDissolveMaskScale`, `_noisePanning_x/y` | The mean of the mask scale pair, and a UV scroll. |

Still unmodelled, and listed in the preview notice as "not modelled": a negative
`_fresnelAlpha` (sphere and shockwave emitters ship -5, -1.2 and -1; what the sign selects
is not established, so neither direction is drawn), `_dissolveAmount` (two footprint
emitters ship 1.0 with an empty spline, so its polarity is unproven), a nonzero
`_textureMaskOffset` (an offset of the mask over life, not a speed of the secondary
layer), `_useFresnelEmissive`, and `_sceneDistortionIntensity`. The last is refraction of
the scene behind the particle; the preview has no scene copy, so it is reported and not
mistaken for self distortion. Default values are not reported. Authored materials with
other names keep the generic matcher (dissolve, noise, Fresnel with a power, scroll
speed); anything secondary-looking that it cannot place is listed as not modelled.

*Evidence.* Three shipped `.paem` fixtures
(`cdem_foot_water_splash_001a`, `cdem_blood_ribbon_swordlong_001a_1`,
`cdem_last_arrow_trail_ribbon_001a`) and the fire fixtures are decoded as the preview
reads them, covering the alpha-test dissolve, multiply-before-clamp, Fresnel, ramp, self
versus scene distortion and the plain-cutout rule. An opt-in `real_game` test
(`tests/test_new_item_studio_corpus.py`) reads the installed archives and fails if a patch
renames these parameters; its floors sit just under the 2026-11-25 counts above. The Rust
offscreen proof (`offscreen_effect_hdr_bloom_and_secondary_layers`, at 1x and 4x MSAA)
checks a single tone map, occlusion, unclamped energy, overlap without clipping, the bloom
halo against dim light, dissolve, scroll, a decoded secondary texture, Fresnel, alpha 0.5
parity in both blends and the alpha-test cut. Offscreen GPU output and headless UI
construction are separate from, and prove nothing about, how the effect looks in the
game.

*Helper build.* The Rust renderer changes are in the source. Python and packaged runs
launch the pinned helper, which only `./build_pyside6_app.ps1 -Mode onefile -BuildProfile
release -NativeHelpersOnly` rebuilds with its provenance manifest; the studio-evolution
commits deferred that build. Until it is rerun, a Python or packaged run keeps the older
helper's effect rendering, and the HDR pass, stage, test dyes and Layer Mask highlight are
shown only by the offscreen Rust tests.

### Decoding and simulation

Effect, emitter, preset and spawn-mesh decoding runs in that cancellable lane rather
than in the selection callback; spawn meshes are sampled across triangle area into 96
stable surface positions instead of clustering at vertices. Curves retain 128 samples.
The Rust renderer fades particles against completed scene depth for soft intersections,
including MSAA, and offers 64/256/1024/2048 particles per emitter with a 32,768-instance
scene limit. Reset actions clear the corresponding draft authority, and the workflow
summary reports effective changes rather than UI mode.

The standard simulation uses the authored force as acceleration without dividing by
particle mass. This keeps light fire and smoke particles from forming exaggerated
trails; placement, size and colour settings remain independent. The preview still
approximates game materials, lighting and environmental interactions.

### Authoring implementation

`effect_authoring.py` owns immutable layer/emitter recipes. `effect_recipe.py` resolves
editable inherited emitters and compiles the same bytes for preview and export.
`effect_writer.py` rebuilds typed graphs, presence masks, strings, collections and self
pointers, and decodes its output before accepting it. Unknown collection layouts and
incomplete graphs fail rather than producing speculative binary edits. The planner
clones edited definitions and grafts each enabled layer into the item's owned prefabs;
the legacy single-effect API and `.action.effect` references remain compatible. Recipe
creation and loose-package planning do not mutate game archives.

### Preview limitations

The preview approximates the game renderer. Unknown spawn volumes, vector fields and
multi-texture shader graphs can differ. The [HDR effect pass](#hdr-effect-pass-and-secondary-layer)
uses screen-space refraction and point lights to approximate scene interactions.
Custom graphs use verified typed fields and existing emitter templates. Binary readback and synthetic GPU tests
do not establish in-game appearance or acceptance of a newly authored composition.
Inherited curves and material parameters resolve by stable binary collection keys;
removed parent curves are not restored by preview or recipe compilation.

The emitter inspector exposes infinite particle life and repeated lifetime curves
independently of emitter looping. Infinite particles without an authored opacity curve
stay visible in the preview instead of receiving an artificial fade-out, including the
flame in **Torch 1 · Fire BG A**. Authored opacity curves still apply. Without curve
repeat, an infinite particle also holds its position at the end of its authored life:
Torch 4's flame (16 sprites, 0.32 s life, 2.5 m/s² lift) otherwise left the frame
within a second. Its flipbook continues at a steady rate from birth, with a base rate
of up to 30 frames per second before `_sequencePlaySpeed` applies. This timing is a
preview choice. Finite particles start at `_initialSequenceIndex` and hold their final
frame through the end of the last cycle, even when the emitter loops.

Playback's **Loop** (on by default) sends the viewer a replay period for effects that
play once: `replay_seconds` is the longest start delay, spawning time over every
repeat and life, at each emitter's simulation speed, plus a 0.5 s rest. An effect with
a looping emitter or an infinite-life particle gets 0 and runs continuously. An
emitter that fills its pool before any particle can expire keeps the first births.
When the preview must thin variable bursts, it counts only particles that actually
spawned. Effect stems may
contain a dot (`fx_fire_common_b__fire0.5m`); `split_effect_reference` reads the
`.<kind>.effect` or `.pae` suffix from the end.
Scalar brightness, including a declared omitted unit
default on an unpreset emitter, is editable through the checked writer. Export resolves
effect namespaces from the active game registries and keeps that suffix on edited
clones. Mesh particles keep complete supported geometry; unavailable geometry no longer
draws an invented gray marker. Untextured particles use mesh coverage, and every
reported limitation remains visible through the approximation notice.

Unused mesh references no longer switch sprite particles to the mesh renderer.
This avoids missing sprites or unrelated triangles while retaining genuine mesh
particles. Ribbon trails and movement inherited from carrier emitters are not
fully simulated.

Parent-driven particles stay off when a resolved carrier has zero spawn count.
This follows unique variation IDs and matching parent/child links, including
inherited counts; unknown or ambiguous links keep their existing approximation.
Hiding a carrier's own geometry does not stop its children. This does not add
carrier motion, trigger timing, connected ribbon geometry or runtime route data.

Named motion paths are separate `.spline` resources under
`miscellaneous/splinedata/`, with 3D control points, tangents and keys in several
XML layouts. The preview does not currently resolve or sample them. The inspected
game shaders also consume path transforms, emitter transform history and grouped
particle spans. Static consumer analysis establishes the 128-sample half-texel
mapping already used by the preview's life curves. The inspected trail branches
subdivide adjacent particles within spans or packed spawn groups, use linear
positions for two-point trails and cubic B-spline smoothing for longer trails,
and extrapolate endpoint neighbours. Their emitter-history writer shifts poses
on spawn events and their interpolation uses accumulated particle counts.

The 2026-10-24 native follow-up checks the installed 1.0.0.2976 resource and host
contracts against Effects source baseline `0b5fca04`. The nonempty post-load
preparation step preserves the supplied stored keys, positions, rotations,
scales and tangents. It replaces zero normals with `(0, 1, 0)` and assigns the
spline group identifier to its points. Eight owned cases also checked both
custom-key flags and preparation input flags; this branch does not regenerate
nonuniform keys. Generic XML/reflection loading, inheritance and empty-resource
allocation were not replayed.

The complete native 128-by-2 RGBA baker now runs in isolated CPU probes with
preallocated output. Position XYZ and scalar scale occupy the first row, with
quaternion XYZW in the second. It samples at
`float32(i * float32(1/127))` and maps stored custom keys to segment parameters.
All 4,224 position samples from the 33 real paths match independent float32
arithmetic bit for bit: 29 paths use the constructor's cubic Bezier default and
four explicitly use Linear. Bezier controls are endpoint positions plus their
tangent offsets; omitted positions default to zero. Scalar scale interpolation
also matches. The same run checks the full orientation output:

- The 27 default `Tangent` paths build their basis from the tangent and global
  Y up. The six `TangentAndRoll` paths use the normalized interpolation of the
  authored point normals instead. These modes do not linearly blend point Euler
  rotations.
- Cubic tangents use a finite difference in local segment parameter:
  `lo = max(0, float32(u - float32(0.0005)))`, then
  `hi = min(1, float32(lo + float32(0.001)))`. The native quaternion-to-Euler and
  Euler-to-quaternion round trip is included in the replay. Independent basis
  comparisons have no mismatches and a maximum component error below
  `0.0000035`. Other rotation modes were not exercised.

The native `EmitterTrackType` registration and host constant builder establish
the following mapping when a cached named-path pointer is present or
`_isDynamicMoveTrack` is set. These are particle variable flags, separate from
constant flags:

| Authored mode | Registered name | Particle path flag |
| --- | --- | --- |
| 0 | `DONT_USE_TRACK` | none |
| 1 | `EMITTER_MOVE_TRACK` | none in this particle-path branch |
| 2 | `PARTICLE_MOVE_TRACK` | `0x800` |
| 3 | `PARTICLE_SPAWN_TRACK_LINEAR` | `0x1000` |
| 4 | `PARTICLE_SPAWN_TRACK_RANDOM` | `0x2000` |
| 5 | `PARTICLE_POSITION_TRACK` | `0x800` |

`_isDynamicMoveTrack` selects variable bit `0x80000`; `_useBezierMoveTrack`
selects `0x100000` within the admitted path branch. For modes 2 through 5, the
host packs a 64-byte path record from the authored transform, replacing row 0 W
with `_moveTrackPlaySpeed` unchanged and row 1 W with the cached texture handle
converted to float. It admits at most 512 records and writes the record index
into the upper half of particle-variable byte offset 148. Isolated native
fragments passed 48 flag cases, 144 packing/capacity cases and 65 real stored
mode/speed/transform tuples with controlled resource availability and handles.

Constant speed is a separate host calculation: values strictly above the native
float32 `0.001` threshold replace both particle lifetime bounds with a host
scalar divided by `_moveTrackConstantSpeed`. Its fragment passed 24 owned cases
and the six declared real constant-speed values. The host scalar's population
and full caller clock remain unqualified; this is not arc-length or world-speed
proof. In the inspected shader, controller-curve samples participate in the
path phase, while linear/random spawn modes select their phase differently.
Neither `age * play_speed` nor one shared phase for every mode is established.

A separate native cycle-phase fragment previously matched 264 controlled CPU
cases for startup/repeated delay and finite loop limits. Its phase reaches the
CPU emitter transform under a host gate; this does not establish complete caller
time scaling or mode-1 activation. Fresh reads reconfirmed all 33 paths, 12
emitter masters, 41 effects, the selected tracking shader and executable. The
three package PAMTs stayed unchanged; whole PAZ hashes were not calculated.

The controller/instance/history follow-up separates three further contracts:

- The host initializes 32 controller slots to `0xff`. A curve's `_splineID`
  selects its slot; the low byte of `_splineTextureIndex` must be below 127.
  A nonempty `_presetName` sets the selector's high bit. In the inspected shader,
  that bit chooses the global preset texture without an emitter row offset;
  otherwise the row uses the emitter atlas plus `_curveBeginOffset`. A low
  seven-bit value of 127 is missing. The particle-path branch reads slot 11 and
  uses a scalar fallback of one. Native packing passed 58 owned cases, including
  invalid rows and repeated IDs; this does not replay atlas allocation.
- GPU variable delta time selects one of four frame-time fields and multiplies
  it by an instance scalar. The host separately writes the instance's double
  elapsed time converted to float, its ratio to `_spawnableTime`, and the CPU
  emitter cycle phase. The unmodified packing fragment passed 96 owned cases
  with controlled selectors and clocks. These separate values do not establish
  a shared `time * speed` clock or reproduce the providers, pause/reset rules
  and complete instance update.
- `_spawnData._interpolateSpawnpoint` selects variable bit `0x10000`; eight
  native flag cases passed. The inspected spawn-point shader requests history
  for this bit or geometry values 4 through 7. Its allocation gate admits pool
  ordinals below 4,096; allocation failure can suppress that spawn. A bounded
  CPU interpretation checked 45 history-writer steps and 24 allocation/gate
  cases. Nonzero admitted births advance the four poses, event number and
  cumulative counts; zero-birth frames retain existing history. This checks the
  compiled copy/select/state instructions with owned post-transform poses,
  not shader execution or real instance history buffers.

Fresh inspection of 231 effects covers all 434 previously identified motion
declarations, with 3,025 stored/keyed controller entries and 79 explicit enabled
spawn-interpolation fields. Their eight named `.spline2d` preset resources exist
in both attribute and nested-element XML layouts. Twenty-two scale controllers
name presets without embedded samples: 15 name unit constants and seven name
`cubicbezier_descent`. These are input-preparation candidates, not a qualified
rendering fix; inherited/preset resolution and the complete global preset baker
remain unverified. Fresh DXC output for the tracking and history-writer shaders
matches the inspected instructions. Selected payloads, the executable and all
three PAMTs were checked without game writes or shader execution.

The probes supply owned objects from decoded XML/binary fields and inspected
defaults. Complete inheritance, per-instance overrides, controller resource
allocation/baking, clock providers, parent-specific birth/span population,
dynamic route binding and active shader selection remain open. Texture upload,
preview pixels and in-game playback were not exercised. The preview still does
not consume these paths or connected trail data; no additional rendering change
qualified from this partial playback contract.

### Imported item material authority

For an imported item, Effects always derives its placed preview from the live import
source before and after **Apply placement**, so its PBR rows are the same authority that
Model & Placement displays. The rebuilt PAC remains output authority but its borrowed
template material wrappers never replace the import's source materials in the placement
viewport. Material synthesis follows each input's imported or archive provenance after
scene composition. Direct imported textures skip recomposition; archive-owned layers
still compile even when the editable role comes from glTF, OBJ or DAE.

Apply Placement captures the source snapshot and reads its existing archive indexes on
the build worker; it does not rescan the template family in the click handler.
Successful builds are recorded in the Output log. Conversion failures remain beside
**Apply placement** and in that log through preview refreshes, until the model is edited
or the build is retried. Build plan checks for unapplied variants before starting work.

When a template has fewer material slots than the import, automatic atlas allocation
reserves a separate existing slot for each tiled-UV material and combines compatible
materials in the remaining slots. This preserves texture repetition and the PAC draw
layout; insufficient slots or vertex capacity produce an explicit build error. Character
lookup filters relevant PAC, PAB and XML paths before normalization and sorting,
observes cancellation during the scan, and does not copy unused archive sizes.

The current per-part Glow colour and strength are copied into those same rows when the
Effects package is built, and returning to the step refreshes changes made in Model &
Placement.

### Character reference and placement frame

The character reference defaults to the template's player rig. Effects and Model &
Placement reuse Placement & Animations' bare-character choice: the playable rig's nude
anatomy plus its separate face, never the generic distance proxy that previously made
Damiane look like another body and left Kliff on the bar mannequin. The Effects
workspace's **Character** control shares the compact character-visibility row in
**Preview**, so it does not reserve a separate band above the viewport.

It can preview **Auto**, Kliff or Damiane without changing the template, item output or
equip compatibility. `EquipTypeInfo`, rather than the model folder's spelling, decides
the frame. Hand-carried families reuse the selected prefab's primary part and Placement
& Animations' held body/child socket route; body-, creature- and vehicle-mounted
equipment stays in its upright authored bind frame. A folder and the established
right-hand/basic pair are only fallbacks when template metadata is missing or malformed.

The placed preview bakes manual rotation and scale around the same fitted source origin
that Model & Placement and the final Builder use. The Origin anchor targets that applied
origin for wearables; the initial effect position remains beside the subject. A
feet-at-zero bind-space stand-in is used when the matching archive body is unavailable.

## Model and Placement workflow

The Model & Placement step puts a tall resident preview beside one resizable inspector.
**Move**, **Rotate**, **Scale**, **Frame** and **Show gizmo** sit directly above the
viewport in a compact toolbar that wraps when space is limited. Select Rotate to drag
the model's rotation rings; Move and Scale select the corresponding handles. The toolbar
travels with the shared preview into Template and Identity with only **Frame** shown,
keeps the selected tool, and stays accessible while using Appearance, Dyes or Icon. Gizmo edits update the Placement
values; selecting a tool keeps the camera and placement unchanged.

Each placement number includes its X, Y or Z axis. Scale labels identify X as width,
Y as height and Z as depth, along the model's axes before rotation. Enable **Uniform
scale** to keep the current proportions when editing any scale number: doubling one
axis doubles all three. It starts off for independent axis editing; toggling it does
not resize the model. Linked values stop together at the scale limits. Viewport gizmo
handles continue to edit their selected axes.

Model selection, import actions, variant selection, display controls, status and icon
capture share the right inspector with Placement, Appearance, Dyes and Icon. The
viewport uses the full left column; Apply placement stays fixed beneath the inspector's
scroll area. The active tab uses its natural height as sections expand or collapse,
keeping spare space below the controls. Captured icon thumbnails stay in Icon. Controls
retain their values when switching tabs or resizing. When the two columns cannot fit,
the inspector stacks below the preview.

Neither widget changes parent on resize, preserving the resident renderer and current
control values. Full import notes, FBX setup and Quick turn expand on demand; Glow
details collapse while off. Long or expanded inspector content scrolls locally while
Apply placement remains visible. Distribution's Item groups list fills its page and
scrolls internally. Checkable section headers such as Glow and Translucency use the
theme's visible indicator states, including OLED Black, consistently with ordinary
checkboxes and radio buttons.

### Use a saved gear replacement (experimental)

Use this when a gear replacement already fits in game. Each selection copies the
finished model for **one included component**. The template supplies the item
settings and prefab slot. The draft supplies the mesh, placement, bone weights,
bone palette, materials and saved DDS maps. CDMW checks the rig against the
draft's original game model, so its palette can differ from the template's.

1. In Mesh Editor, finish and save a single gear PAC with **Import Replacement**.
   An existing finished draft is ready to use. You can close Mesh Editor.
2. Start a new item, choose a template and name the item. In **Model & Placement**,
   select a component for the same wearer and slot, in the same game model folder
   as the draft's original PAC.
3. Choose **Use saved replacement…** and select the draft by name and game path.
   If you tested the replacement with **Apply shape edits to all LODs**, enable
   it here too. This is a per-export choice in Mesh Editor. It starts off and
   requires a shape edit on a multi-LOD PAC with unchanged topology.
   Check the preview. Placement and weights are already applied. To change the
   fit or materials, edit the draft in Mesh Editor, finish it and select it again.
4. Build and review the plan. Save a new `.cdmw` package or export a DMM mod.
   Start a separate item for each piece you want to equip independently.

**Recent items** remembers the selected save and LOD choice for each component.
If you change or remove the save, select a finished draft again. To continue
without the local save, open the exported `.cdmw` package.

The original gear and saved draft stay unchanged. The package carries the prepared
model and gives its edited assets private paths. If a private texture name
collides with a game or DLC registry key, CDMW picks another stable name and
keeps the texture type. The package still needs compatible game
assets. If a source file or dependency changed, refresh the archives and update
the replacement against the current game files. If the draft changed while the
picker was open, reopen the picker. This workflow excludes multi-file projects,
hair and refit projects, separate Texture Editor or PBR Paint edits (including
baked overrides), and companions other than the model's PAC_XML and DDS maps.

Later edit passes can keep bones appended in earlier passes. The original bone
slots must stay in order and each added bone must exist on the game skeleton.
CDMW preserves verified cloth bindings and per-vertex jiggle, including its wind
setting. If jiggle also names a physics profile without cloth guide bindings,
CDMW stops before applying the draft. With neither cloth nor jiggle vertices,
CDMW clears unused simulation settings on the copy and reports this in the plan.
A material that names an external physics file (`_physicsFileName`) is refused,
even with painted cloth, and so is cloth whose profile file is missing from the
game archives. Check the result in game before distributing it.

The experimental MCP server exposes the same workflow through `new_item_model`.
After `new_item_pick`, use the `component` action if needed. Call
`{"action":"replacement_drafts"}` and pass one returned `draft_id` and
`generation` to `use_replacement`. Set `shape_lods` to `true` for the optional
shape transfer. Poll `state` until `busy` is false. Check
that `replacement_error` is empty, `applied` is true and `replacement_source`
contains the expected game path and SHA-256. A failed selection leaves the
previous model in place. Use `new_item_plan` with `action=refresh` and
`mode=independent`, then `new_item_draft_file` with `action=save_package` and
a new `.cdmw` path. Its `list` action also shows the `replacement_drafts` for
each recent item. Use `continue` with that item's `recent_id` to reload them.

### Quick turn, fitting and Apply placement

Quick turn buttons add −90°, +90° or 180° to the X, Y or Z placement rotation around the
fitted model pivot, retaining position and scale. **Reset rotation** restores the fitted
orientation; **Fit to template** restores the complete fit. These actions move only the
imported model, update the resident viewport, and invalidate an earlier applied mesh or
plan. Use **Apply placement** to prepare the resulting mesh for the item. The Preview is
the exact frame prepared under Template, retaining its camera and package.

The step imports a model file itself: `model_import.py` reads it the way the Model
Library does (the scene import, the source's own textures), and the same cancellable
worker reads the template geometry, retains its bounds and centroid for later re-fit,
and prepares the fitted mesh before publishing the import. The first UI read of the
fitted bounds reuses that mesh. Weapon-family paths use the grip/heavy-end fit; armour,
accessories and other families keep a centred axis fit instead of being interpreted as
weapons.

Import and **Fit to template** level held models against the template's broad plane,
retaining their heading and grip anchor. Wearables retain the template's authored body
orientation and centre, so a garment already aligned to the body stays aligned. Shapes
without a clear axis or plane retain the bounding-box fit. The template stays fixed, and
manual rotation remains available. The fit is baked into the mesh shared by the preview
and **Apply placement**.

### Captured requests and implementation owners

Apply captures the import settings before its worker starts. A change to texture
flipping, source geometry, placement, variant or model choice prevents the old result
from becoming applied. Appearance-only changes retain that geometry build and use
the latest material choices when planning output.
`item_preview.py` owns the resident frame and publishes fitted geometry, direct
DDS textures, and then the complete synthesized material tier without resetting
the resident camera;
`item_preview_materials.py` owns placement-scene composition and the copied-package
canonical-material upgrade, without restarting the renderer, re-exporting geometry or resetting
the camera. `panels_model.py` builds the preview and tabbed inspector while
`panels_model_preview_mixin.py` owns its preview, placement, import and icon interactions.

### FBX images and PBR factors

FBX conversion relinks an explicitly referenced missing image by exact basename from the
extracted package's nearby texture folders; the shared preview then supplements an
embedded base with clearly named Normal, AO, Roughness and Metallic maps without
treating a Thickness map as colour. DirectX normal-map suffixes remain in the same
material group and retain their normal orientation. For converted FBX only, a newly
matched loose colour, roughness or metallic map replaces that channel's legacy
conversion factor with an identity multiplier.

Explicitly linked channels and untextured materials retain their source factors,
including gem colours, opacity and glow. The corrected factors follow the imported mesh
into preview and output preparation. The shared Rust preview package encodes separate
roughness, metallic, occlusion and specular images from material inputs as well as the
top-level colour, normal and packed maps. It retains source DDS priority, packed-channel
ownership and image deduplication. Imported preview caches rebuild when this material
handoff changes. A textureless exported material still keeps its authored `TEXCOORD_0`
channel instead of triggering an unnecessary auto-unwrap.

Generated material synthesis is deduplicated across identical submesh inputs.

### Loading feedback and cancellation

In the compact shell, model import, Apply and preview loading appear beside Ready and
Cache Healthy in the bottom status bar. The controls use one compact row, with full
status text on hover, and take no space from the right inspector. They hide when idle or
when another tool is active. Standalone and legacy-shell workspaces retain their loading
bar above the placement actions. Apply runs through the controller's cancellable
progress lane; its spinner, current phase, percentage when available and Cancel action
remain live while conflicting placement edits are disabled.

Apply placement also reports each backend phase and its elapsed time in **Current Tool
Log** and the Output activity log. Reference lookup names the material and texture being
checked; texture conversion reports the filename, DDS format, dimensions and mip count,
with the native encoder's periodic heartbeat during long conversions. These messages
also enter the runtime diagnostics log. Import stages query the resident archive indexes
directly instead of copying the entire catalogue to resolve a model's dependencies.

Preview-loading text stays in that operation bar while errors and ready/capture messages
remain below the viewport. The fast-texture state explicitly says that full quality is
still loading, and the final state confirms whether that texture pass completed or
failed. Imported-material, Glow and template-specific controls live with the model;
alternate sheathed/holstered visuals and inherited cloth/physics are hidden when the
selected family cannot use them. The viewport shows the model over the template with the
grid and gizmo (`PlacementScene`).

### Placement scenes and character comparison

Both the geometry-first and canonical-material stages declare a placement scene: Overlay
keeps the game's template fixed as a wire guide while the imported, textured model is
the only editable role. Keeping the template model makes the template's own mesh the
editable role on Model & Placement (`item_preview_source(editable_template=True)`), with
no reference and the manual placement anchored at the item origin, as the template
transform is built. Template and Identity keep the faster read-only template package,
so opening Model & Placement loads the placement scene once; its geometry stage reuses
the loaded package. Side by side and Template only expose the full reference
presentation, and changing among the four view modes immediately frames the roles that
are now visible. The grid stays anchored to the scene frame and faces the template's
broad plane; the opening camera looks straight at that plane, so the template reads flat
without changing any model coordinates.

Views looking straight along Y keep positive Y pointing up when orbiting away from that
flat view. Move, Rotate and Scale change only the imported model around its fitted
source origin, so the template remains the in-game placement authority.

A glow ticked on the step lights its parts in that viewport live
(`glow_preview_parameter_groups` in the materials service builds the renderer's
parameter groups from the same three values the plan will write, re-sent whole after
every package rebuild; un-ticking restores the import's own emissive), and
`ModelPlacement.build_transform()` plus the origin-aware preview bake turn the placement
into the static replacement's transform for the headless Builder import
(`build_placed_import`), whose result is what the plan writes.

The fit's baked source origin is the shared preview/build anchor, so the gizmo stays on
a model whose template location is away from world zero and manual rotation/scale
happens around that origin. **Show the character** adds that template's assembled body
to the same resident scene as non-editable reference geometry. A wearable keeps the
upright bind frame; a held item expresses the body in the item's authored frame so the
exact relative fit is preserved without changing the placement numbers, gizmo axes or
Builder transform.

Turning the character on or off rebuilds through the existing latest-wins preview
worker, and the character can never enter the item mesh, Apply result, plan or output
package. Character visibility is part of the composed scene's cache identity for every
texture tier. Texture upgrades retain the selected comparison mode, and rapid on/off/on
changes restart cancelled work while rejecting its late results. Equipment glass and
other shader experiments retain the character and template through both texture tiers;
only the imported model remains editable. Older composed previews rebuild once so cached
scenes cannot restore missing references or an outdated character state.

The viewport's rotation convention (the helper's yaw/pitch/roll) and the pipeline's
x-then-y- then-z are the same matrix re-expressed, proven in
`tests/test_new_item_item_preview.py` and the studio tab tests.

Distribution and Output keep their long lists and plan summary in local scrollable
controls. Their compact heights avoid an outer page scroll at 1280×720 in the graphite
theme, while both controls expand again at 1600×900.

### Opening the import in Mesh Editor

An imported source can be opened in the resident Mesh Editor from this step without
starting a second authoring process. It opens with Faces as the target while retaining
the neutral camera tool. Faces selected there can be moved from one source part into a
uniquely named appended submesh with **Create Part from Selection** in the Selection
panel. Choose **Finish Edit Mesh** before returning to Create New Item. **Use Mesh
Editor changes** asks you to finish if editing is still active. It captures the
accepted revision in the controller's worker, rebuilds
the source's textured preview, and invalidates any placement build made from the
previous geometry.

Imported OBJ/GLB sources can open before an output folder has been selected. In
Mesh Editor's **Output** section, choose **Choose output folder...** before editing or finishing;
**Change output folder...** remains available afterward. The destination is validated
without creating output. **Finish** returns the accepted geometry to New Item;
**Export Free Edit Package** separately writes an OBJ package.

This handoff edits the imported geometry. New Item's model import still converts
external skinning to static geometry. To preserve compatible GLB/glTF authored weights
for an existing PAC item, open that item's matching game mesh and skeleton in Mesh
Editor and use [Import Replacement](../mesh_editor/README.md#imported-glb-skin-weights).

The Mesh Editor session remains open; reopen editing and finish again to accept another
revision without losing its history. New Item exposes the generated submesh name beside
the source materials for per-part Glow. This is face separation, not a knife/cap tool.

## Edit, export, and reopen

The Mesh Editor handoff and the New Item export have separate acceptance points:

1. **Finish Edit Mesh** accepts geometry in the Mesh Editor session. **Use Mesh
   Editor changes** then captures that stable session/revision in New Item's worker.
   A changed source, variant, snapshot or mesh revision cannot publish an obsolete
   handoff. The accepted handoff advances the import's mesh generation and clears
   its previous placement result and build plan.
2. Review and **Apply placement** for the changed import, then **Build plan**.
   The plan belongs to the current draft revision and records the selected template,
   allocated item identity and source dependencies. Changing a plan input requires
   a new plan; the old preview is not export authority.
3. **Write mod folder** publishes that plan to the reviewed destination, with an
   optional sibling ZIP. The service checks source provenance before work and again
   before publication. Wait for completion and retain the final path; selecting an
   output folder, accepting a mesh edit or building a plan does not write the mod.
4. For output verification, read the completed package's actual mesh, material and
   table payloads. Record their hashes and the new item key/internal name from the
   plan. Check a deliberate geometry/material change and the item-to-prefab-to-mesh
   references, rather than reopening the template and comparing its cached preview.

**Add to existing mod** uses an exported folder as the base for another plan; it
does not reconstruct the prior editor session. Select the mod folder itself and
rebuild the plan. Installed-overlay previews read mounted content, so they do not
verify an uninstalled export. A portable `.cdmw` is a separate
[authoring package contract](INDEPENDENT_ITEMS.md), not a loose-manager folder or
a complete Mesh Editor history. Keep these routes distinct when recording what
was reopened. For mesh-session, draft and edited-result recovery, see
[Mesh Editor's reopening routes](../mesh_editor/README.md#edit-export-and-reopen).

If output completion is uncertain, inspect the named final folder and ZIP before
retrying. A new export asks before it replaces a mod folder CDMW wrote earlier, and names
the items in it that the new mod does not hold; the question is bound to the folder's
content at that moment (`approved_revision`). A folder CDMW did not write, or one holding
other files, is still refused. An add-to-existing operation
has different intent: review its base and rebuild before retrying; do not treat it
as a fresh-folder export. None of these offline checks establishes installed or
in-game appearance.

## Mod manager exports

**Create New Item → Output → Mod folder · DMM** writes a DMM archive-group package:
`0036/0.pamt`, `0036/0.paz`, `manifest.json` and a README, plus
`CDMW items - shops and groups.json` when the item needs registrations. DMM reads the
mod's name, version, author and description from `manifest.json`, so no `modinfo.json`
is written, and building again over an older mod removes the one it had. The
authoring record stays in CDMW's export history, not in the mod folder. There is no
manager choice: new drafts and saved selections of other managers use DMM, and other
manager names are refused before export. **Game overlay** stays disabled following
the DLC update. The writer for CDUMM's `files/` layout is retained but not offered.

### DMM archive compatibility

DMM 4.6.0 was detected locally on 2026-11-03. New parts require DMM 4.4.0+:
the archive group carries model resources and the companion **item registrations**
entry appends owned parts, shop stock and group members. It does not replace the
shared PAPPT table or duplicate the installed character mods' condition rules.
Enable both entries in DMM. These routes are checked with owned fixtures; this
revision has not been mounted or accepted in game. The earlier 2026-10-21 route
and DMM 3.5.0 findings below are historical.

The earlier DMM 3.5.0 mount generated a vanilla-only ItemInfo table ahead of the
mod's complete table, hiding its added item record. The shop still referenced that
item, producing an empty, unbuyable entry. The mount also
omitted the package's new PATHC texture registrations. The same mod was reported
working in game with a loose package. These earlier reports do not establish DLC compatibility.

### Mounted source data

The plan uses the currently mounted game data. A clean shipped archive underneath
an active overlay does not make those source tables clean. Plan review names existing
items in CDMW's reserved custom-item range and identifies the source archive when no
mod base was selected. A fresh separate-folder export refuses to silently carry those
items forward. Output shows **Export blocked**, the item names and IDs, and the source
archive before writing. **Choose mod to extend...** opens the existing-folder picker
and enables **Add to existing mod** after a folder is selected. The current item draft
is kept; rebuild the plan to combine its new item with that package's items and assets.
Cancelling the picker leaves the plan and destination unchanged.

**Add to existing mod** uses only the selected mod folder; it does not collect all
installed mods. **Include mounted items in a new mod** reads the installed overlays
instead, carrying their current files into a new package without needing their original
mod folders. To combine several uninstalled packages, use **Mod Management → Merge mods** and
review its compatibility results. Install the combined package in place of its source
packages. To create a separate mod from clean tables, unmount the item mods, read the
archives again and rebuild the plan. Installing a composed game overlay keeps its
existing behavior. This check does not certify arbitrary third-party edits as vanilla.

### Create a combined mod from mounted items

1. Keep the original mods mounted and read the game archives in CDMW.
2. Create the new item normally. In **Output → Mod folder**, select
   **Include mounted items in a new mod**. This and **Add to existing mod** are
   alternative sources; choosing one clears the other.
3. Choose a new mod name and an output folder
   outside the game installation. **Rebuild plan** reads the installed content in
   the background. Cancelling preserves the draft and source files.
4. Review **Included mounted items** and **Archive folders** at the top of Destination,
   and the complete file list under **File changes**. All active content from the
   mounted overlay archives is included, including other changes in those archives.
   **Details and warnings** contains the installation steps.
5. **Write mod folder** creates a separate package and, when selected, a ZIP. The
   originals remain mounted throughout creation. The package's **README.txt** lists
   the included items and archive folders and explains how to install and revert it.
6. Close the game. Use each original manager to disable the included originals
   (for CDMW overlays, use **Mod Management**), then install and enable the combined
   package in their place. Do not run both copies together or delete archive folders
   by hand. Check the new and existing items in game. To revert, disable the combined
   package and re-enable the originals.

This option supports identifiable, separate mounted overlay archives. It preserves the
current mounted result, including models, material files, textures, icons, tables and
item text. Missing required models or declared material textures, incomplete tables,
conflicting custom item rows and unavailable source archives block the plan with the
affected item, file or archive. Items written directly into shipped archives need their
original package; this option cannot isolate them. It also cannot recover changes that
were already overwritten before CDMW read the installation.

Source archives and mount metadata are checked again before publication. Compatibility
records use the underlying game payloads rather than treating mounted mod tables as
vanilla. The live texture registry is preserved with explicit texture ownership, but
is not advertised as a clean vanilla baseline. The resulting package can be extended
with **Add to existing mod** or used in **Merge mods**, subject to the usual compatibility
checks. Creating a package does not establish in-game compatibility.

### Output folders and ZIP files

For a new mod, **Output folder** is the parent folder. With mod name `heahea` and output
`Desktop/mods`, **Write mod folder** creates `Desktop/mods/heahea`. Leaving **Mod name**
blank uses the item's English display name; characters that cannot be used in a folder
name are replaced. The destination is shown before writing. **Also create a ZIP file**
writes `heahea.zip` beside the completed mod folder. When adding to a mod, confirm
replacement of an existing ZIP separately or clear **Also create a ZIP file** to keep it.
The folder and optional ZIP are prepared in the background and published together.
Cancellation or a failed write
preserves the previous output. Write failures remain visible beside the destination
after progress stops, with the reason in the activity log as well. Retry after resolving
the problem, or rebuild the plan when its inputs change.

A new export refuses an existing destination instead of replacing it. **Open folder
after creation** starts checked and opens the completed mod folder. The choice is saved
in CDMW's CFG (`ui/new_item_open_folder_after_creation`) and stays as selected across
exports, new items and restarts until changed manually.

## Archive boundaries and recovery

UI code here never touches the archives: reading is the service's snapshot, installation
is `ArchiveMutationService` through the service's `install_overlay`, and the loose
export is built in a sibling staging directory and published only when complete. DMM
archive groups are readable as mod bases, so repeated exports carry earlier items
forward. Tick **Add to existing mod**, select the mod folder itself (for example
`Desktop/mods/heahea`), then rebuild the plan for each additional item. This keeps its
existing items and adds the new one to the same mod.
The output parent and the mod to extend have separate selections. Choose a single
recognized mod folder. Keep unrelated work and sibling mods outside that folder.
If a continued item package has changed on disk, reopen the newer version or save
to a fresh name before exporting further edits.

A DMM mod holds each item's shop stock, item groups and part registration only as
operations in `CDMW items - shops and groups.json`, not as tables, so a plan built on
it cannot restate the earlier items' entries. The export therefore replaces only the
operations of the item being written and keeps the rest, and the mod keeps its title.
**Send to DMM** follows the same base: with **Add to existing mod** ticked it writes
the combined mod under the chosen mod's folder name in DMM's mods folder, carrying
that file along, and replaces the copy CDMW wrote there earlier after the usual
confirmation. Without the option it sends a separate mod named after the item.

Leaving the option unticked creates a separate named folder. Choosing the existing
folder invalidates the previous plan and reuses the loaded archive reader when
rebuilding. Separate New Item mod folders can replace the same shared tables, so
enabling both in DMM can hide items from the earlier mod even when their item keys
differ. **Merge mods** opens `mod_merge_dialog.py` without requiring a template or draft
plan.

Choose at least two loose or DMM mod folders, the game folder that supplied their
baseline, a package name and a new or empty destination. **Check compatibility** reports
conflicts and the resulting file list; **Write merged mod** produces one DMM package.
Use **Add folder** for each source. Added folders appear as separate named rows;
hover a row to see its full path. **Remove selected** removes only the selected
folder from the combination.
Enable that package in place of the selected originals. `mod_merge_workers.py` uses the
controller's serialized `mod_merge` lane for scans and export.

Closing the dialog cancels its work without waiting and drops late results.
`mod_merge_service.py` checks recorded source hashes against the game or selected base
mods, then composes supported tables through the overlay merge rules. Texture
registrations require recorded CDMW ownership and matching DDS payloads. Inputs are
checked again before atomic publication. The source mods and game archives are read-only
throughout this workflow. Duplicate item or generated recipe IDs, conflicting asset
contents, missing baseline history and unsupported shared changes block export. The
merger does not reassign identities or rewrite their references automatically.

Create New Item and mod merging keep repeated icon-registry entries when their
definitions agree, ignoring letter case in the name and texture filename. A different
texture path, crop rectangle or other attribute blocks the operation. New generated
icon names must still be unique. Both `Filename` and `FileName` spellings are supported;
if an entry uses both, they must name the same texture. Existing entries keep their
original spelling and bytes; compatible repeats are not removed from the source registry.

New Item's direct archive-install button is removed; its compatibility service entry
point refuses every call.

### Game update checks

**My mods > Mod Management > Check mods for game updates...** compares an exported mod
folder with the current game. The same action is available on the start page before the
item catalogue loads. Disable an exported mod in its mod manager before comparing it.
Comparison resolves each archive table's location once for the whole lookup.

The progress bar shows measured percentages and completed/total work for the current
stage, including archive indexes, file lookup and file comparison. It
restarts for each stage; these counts are not a time estimate. Stages without a known
work total show their activity without a percentage. The review shows the original and
current game builds, compared files, missing originals, changed dependencies and merge
conflicts.

The status says whether the game changed nothing the mod uses, changed other values in the
same files, or changed values the mod changes too (conflicting records, reused IDs and
overlapping opaque asset changes). CDMW does not write an updated package: build the mod
again with the current game, or continue editing its item package. Comparing never alters the
source mod or the game archives.

### Build fingerprints and portable original data

New exports record the full available game build and executable fingerprint, file hashes
and original payloads in `cdmw-compatibility.json` and `cdmw-baseline.zip`. Every export
files these records, and `new-item.json` for item exports, under
`workspace/mod_export_history` inside the CDMW folder (earlier exports filed under
`%LOCALAPPDATA%/CrimsonDesertModWorkbench/mod_export_history` are still found) and never in
the mod, because DMM parses every `.json` a mod holds. The history is bound to the payload files
in the mod's sub-folders, so top-level files such as `manifest.json` and `README.txt`
can change, renaming, copying or zipping keeps it, an added file does not hide it, and
an edited payload never reuses it. Packages that carry the records inline still work.
The exported folder
contains the standalone archive group `0036/`, `manifest.json` and `README.txt`. The archive retains the DDS textures; DMM registers them when mounting,
so DMM exports omit `meta/0.pathc`. New Item, merged and updated packages also omit
the manager-owned `meta/0.papgt`. The texture-registry exclusion covers converted
and authored hair DMM packages too, including a registry carried forward from an older export. It does not
change the registries prepared for CDMW's other formats and direct-install plans.
DMM recognises `0036/` inside the package and chooses its own installed archive
directory.

Do not rename it to a free game slot: other numeric names select DMM's group-replacement
route, which skips newly added paths. Re-exporting an older New Item package carries its
prior assets into `0036/` and removes the old archive pair from staging before
publication. Direct CDMW installation still allocates a free game directory
independently. History lookup verifies the exported contents; copied or renamed folders
remain usable on the same computer, while changed package contents cannot reuse stale
history. Extension, merge and update read local history automatically.

A shared DMM package does not carry that history to another computer; retain CDMW's
local history when moving authoring work. Other manager exports and older packages keep
their inline records, which remain readable. Original payload storage is bounded to 256
MiB per file and 512 MiB total; unavailable or larger originals remain explicitly
unknown. New Item exports also record the dependencies read while building the item.
Installed overlays carry a game stamp in their existing transaction history, and their
list shows **Built for** and **Game check**.

A known game build change prompts a new comparison; a matching build is not a gameplay
compatibility guarantee.

### Unknown baselines and recovery

Older mods without recoverable original data remain **Unknown baseline** and
cannot be updated automatically. Old source hashes can establish that existing
data is unchanged, but cannot reconstruct lost pre-update data. A successful
comparison covers recorded files and dependencies; gameplay still needs testing.
`mod_update_service.py` owns comparison and separate package publication.
`mod_update_workers.py` uses the controller's serialized `mod_update` lane;
closing the dialog cancels work without waiting, discards late results and leaves
an incomplete package unpublished. Both source inputs are checked again before
publication.

### Overlay ownership

Game overlays carry a CDMW ownership marker; install, migration and removal ignore
foreign numeric groups and roll back every post-backup failure or cancellation.
Temporary model extraction roots are retired when their import is replaced, discarded,
fails, or the studio closes. Model, Effects and Mesh Editor-accept workers lease the
source while they read it; recursive removal runs on a tracked cleanup worker only after
those usages finish, so Discard cancels first and never waits on filesystem cleanup in
the UI thread. Retired transient preview packages use the same tracked cleanup lane.
Deleting a dialog retains its active cleanup lane until queued jobs finish. The main
window's close sweep also tracks these retained workers.

Parallel geometry/material preparation also owns its cleanup: cancellation joins the
material thread and removes completed packages that never reached the UI. Successfully
delivered stages and durable cache entries keep their ownership. Cleanup is serialized,
remains visible to the shutdown coordinator until drained, and cannot remove the preview
output root or paths outside it. Durable preview caches are retained. Entry points: the
tool tab `new_item_studio` and the Item Finder's `Clone as new item...`; a ready Builder
result can still be handed in through the tab's `receive_imported_model`.

### Related tests

Related tests: `tests/test_new_item_studio_tab.py`,
`tests/test_new_item_service.py`, `tests/test_new_item_effect_workspace.py`,
`tests/test_effect_placement_dialog.py`, `tests/test_new_item_effect_targets.py`, and
`tests/test_new_item_effect_proof.py`. The explicitly invoked real-corpus gate is
`tools/new_item_effect_proof.py report`; it keeps evidence under system temp and is not
part of an ordinary automated check.

## Current game tables and extended authoring

The seven workflow steps support the current `binarystaticinfo__/bin` tables as
well as legacy `binary__/client/bin` tables. Current complete table pairs take
precedence as a generation; missing halves and parse errors cannot fall through
to an old mod. An unreadable included archive index stops authoring rather than exposing
an incomplete catalogue. Empty static tables use a zero count of one, two or four
bytes, with either no body or a verified zero-length body. They are omitted from
the active table set, including when an older complete copy exists. A missing
body with a nonzero or malformed header still stops loading.

The compact serialization used by game `1.0.0.3446` has name-before-key records,
reordered fields and optional-value presence bytes. `compact_static.py` and its
closed schema own those boundaries; edits retain unassigned fields. ItemInfo,
shops, groups, crafting, item rewards/use actions, equipment bonuses, strings and
dye records use their source format when written. Legacy ItemInfo retains its
actual `0x11` or `0x12` stat marker. Removed Important item, Quick slot and
Consumable types controls are disabled for compact templates. New source fields
without controls are preserved. A pre-DLC static mod folder cannot replace compact
tables merely because their file extensions match; rebuild those items.

Base and DLC dictionaries are combined, with later DLC records replacing the same
identity. Shop, group and stock-item edits target the table that supplied the
effective row. New owned rows are appended to the base table with IDs reserved
across both layers, including unsupported records. DLC localization supplies template
names and inherited text; new text is added to the base language container without duplicating its DLC
entries. Base and `partprefabtable_dlc_*.pappt` records form one model lookup;
new cloned records go into the base prefab table without copying unedited DLC records.
The faction, docking and inspection trees expose their additional compact fields.
Unset texture/map-icon keys remain unset. Compact texture hashes resolve through
StringInfo, and their resource dependencies are verified during stock export.
Unknown reward/action variants remain unavailable individually rather
than blocking unrelated authoring.

Game `1.0.0.3663` adds one opaque byte immediately after the signed two-byte
`DropInfoData` enchantment level, before the result-specific reference. The
executable reads it under the same enchantment field/error label; no gameplay
meaning is assigned. Complete-row qualification accepts the earlier two-byte or
the newer three-byte field only when the layout is unambiguous. Shop edits retain
the byte in their raw drop data; reward entries retain it individually through
cloning, appending and reordering. DropSetInfo also adds `_isToVehicle` after
`_isEqualPercent`; edits preserve that field without exposing a new control.
Mixed layouts within one row are refused. DMM shop operations preserve the new
byte as `raw_h`, and reward field operations preserve it as `raw_58`, following
[dmm-parser `9778425d672b`](https://github.com/exodiaprivate-eng/dmm-parser/tree/9778425d672b6dc747b9e80016f812ba6ae0b3c4).
Use a DMM version compatible with this game update; the manager was not run here.

Read-only verification on 13 November 2026, against `faf38eed0` plus this fix,
loaded 8,379 effective items, 464 stores and 1,789 groups. All 440 base and 175 DLC
shop rows (8,604 stock entries) decoded and rebuilt byte for byte. All 17,186 base/DLC DropSetInfo
rows completed the layout walk; the 14,979 supported item-reward rows rebuilt
byte for byte, with other reward variants still outside the typed item editor.
Owned fixtures cover both layouts, malformed rows, snapshot/plan/export, reward
preservation and the actual DMM shop-operation output.
Earlier compact corpus checks additionally covered crafting, dye rows, 38
equipment-used buff definitions and 16,071 prefab records; those checks were not
repeated for this patch. This is source and read-only table evidence, not
executable packaging, rendering, archive mutation or game acceptance.

New Item honors the folder exclusions captured when the archive catalogue opened,
including in its separate verification process. Mounted `dmmsa` and `dmmgen`
folders excluded by discovery do not block loading and do not supply baseline
tables or assets. Custom exclusions follow the same rule. Removing an exclusion
and refreshing makes that folder eligible again; missing non-excluded game
archives and incomplete catalogues still stop loading. Excluded folder contents
are outside this authoring view, so successful loading does not establish
compatibility with their installed mods.

### Item text and languages

Item text uses the current per-language `item.paloc` files, including Arabic, or the
legacy monolithic localization tables. Both raw tables and tables with the 512-byte
`paloc` LZ4 container are supported. New names preserve the source container and its
opaque header bytes; untouched tables rebuild byte for byte. Unreadable encrypted tables
retain the parser's reason and archive source in the error message, including
unsupported container versions, rather than collapsing every failure into a ChaCha20
error. Unsupported data cannot produce an item plan.

Preparing localized item search names validates every record in each language table
while retaining only the referenced name entries. The complete English table remains
available for display names and authoring. Editing another language loads its complete
table on demand. Encrypted-table validation uses the same strict checks without retaining
entries that the caller will discard.

Initial-load and refresh failures show contextual next steps and a **Copy error report**
button. **Details** previews the same report: error code, workbench and runtime
versions, UTC time, exact error and the last twelve loading messages. Reports use
existing progress only, do not read more archives, and replace configured game-folder
and user-profile prefixes with placeholders. Copying is local; users add their game
version, active mods and reproduction steps before sharing. Retrying clears the previous
report, and successful loading hides the panel.

Unspecified text falls back to English using the existing derived keys. Arabic is an
item-text option, not an additional workbench UI language.

### Ship part templates (archived for Alpha.8)

DLC ship parts name only the dummy prefab `cd_t9999_empty`; their models are behind their
GimmickInfo rows. The controller continues to refuse planning a ship template on the item
steps (`start_plan`; packages made earlier keep their install and rebuild route), the
template summary says why, and the controller refuses a `.cdmw` package for one. The
**Ship Parts** mode and **New ship part...** dialog (`ship_part_dialog.py`,
`ship_part_editor.py`, `ship_parts_page.py`, `controller_ship_mixin.py`) and their MCP
tools (`ship_tools.py`, `new_item.ship_part_*`) are archived locally under
`.work/archive/2026-11-28-ship-parts/` and omitted from Alpha.8, while `new_item_ship_parts.py`
and `ship_parts_service.py` remain active for template refusal guards, `.cdmwproj`
`ship_recipe` builds, Conflict Inspector merges, and Patch Health. Tests:
`tests/test_new_item_ship_parts.py`.

### Template search categories

Template searches initially use the game's equipment category, with **All
equipment** and explicit subcategories available. A handoff reveals its requested
item regardless of the active filter. Ordinary category/equipment group memberships
are the default for new drafts; quest, special and collection memberships require
an explicit selection or **Advanced: inherit all template groups**.
The sortable **Authoring** column distinguishes templates with enhancement stats,
decoded prices/sockets and unsupported stat boundaries. Source archives remain in
the row tooltip and generation status.

### Perks, sockets and bonuses

**Stats, Perks & Prices > Perks, Sockets & Bonuses** holds embedded perks, available
socket capacity and unlock costs, and inherent bonuses; visual effects are on the separate
**Visual Effects** step. Bonus presets come from shipped equipment. Parameters are the
validated BuffInfo levels, without invented
percentage conversions. Bonus overrides can apply to one enhancement level or all
levels. Omitted overrides inherit; empty overrides clear. Reducing socket capacity
never silently removes perks. Normal limits remain four embedded perks and five
slots, with the existing eight-entry experimental limit visibly separate.

### Recipes and rewards

**Distribution → Recipes** owns enhancement/crafting recipe authoring, alongside Shops,
Loot and rewards, and Item groups. Stats, Perks & Prices stays on its own step; its enhancement
and shop-price tables fill the available height, with an adjustable divider between
them. Both presentations retain cell editing and table scrolling; the panes stack in
narrow windows, and expanded Advanced controls scroll separately so they cannot collapse
the stats table. Open recipes directly under Distribution, retaining the editor's
current selection and edits.

A selected recipe is copied with owned DropSet outputs and reconnected to the new item.
On the current generation, inheriting recipes automatically creates those owned
connections while preserving costs and requirements, even when the recipe editor is
never opened. The legacy format retains its explicit ownership choice. Customizing one
transition also creates owned copies of the remaining inherited transitions, preserving
their quantities and levels while reconnecting their item references. Otherwise the game
can report maximum refinement at an intermediate level. An unsupported inherited
transition blocks this operation before export.

Inputs, quantities, enhancement levels, tool and knowledge requirements can be edited;
item key zero in an ingredient means the new item. Source flags and
presentation/localization references remain unchanged, including elemental-status
requirements and variable-length refinement descriptions. Both primary and additional
output lists receive owned copies. Output quantity ranges are editable; customizing
another field preserves inherited ranges and zero-filled material placeholders. The
ingredient/output tables size to their rows, keep names readable and leave recipe
actions visible at compact workspace sizes. Unrelated crafting presets stay editable
while an output is selected.

Recipe connections require a unique list associated with the template through its
decoded inputs or outputs; an unrelated list containing recipe-looking keys is not an
editing boundary. Ingredient quantities are separate from item purchase prices. Clearing
connections removes the inherited recipe list.

### Shop and acquisition routes

**Distribution** saves multiple Add/Replace shop routes, including exact stock
indices when the same item appears more than once. Quantity and known unlock
requirements are separate controls. Existing item-use/container reward routes
clone both the reward definition and its ItemUse record, reconnecting only the
selected item consumer. Quantity ranges and raw weights are editable; weights are
not labelled probabilities because roll policy varies. Unrelated consumers keep
their original definitions. Supported conditional item entries preserve their four
stored condition/tag references, sub-weights and use conditions. Tooltips list the
actual indexed consumers and retained references; unknown condition scopes are not
offered as editable gameplay semantics.

### Variant bindings and model imports

**Model & Placement** identifies each variant by its exact prefab/model binding.
Imports, material routes, glow, placement and camera are retained independently.
Selected variants own their resources; unselected variants retain the template. Variant
allocation also reserves StringInfo and dye hashes, including orphaned dye records
carried by a compatible mod base. Companion meshes are preserved, and held/sheathed
bindings are individually visible. On the current format, the legacy single-model
service argument adapts to the primary binding. Rigid attachments must retain their
single slot.

A rigid replacement can also retain the selected prefab's exact model/socket binding
when the original weapon includes weighted accessories; those discarded accessories do
not require a character skeleton for the new rigid mesh. An unrigged source is bound to
that exact socket before conversion, so mapping its parts onto a flexible template
accessory does not transfer the accessory's skin weights. Unused runtime slots retain
their small placeholder draws but follow the same rigid attachment.

Full replacement records authored with up to six influences clear the donor's two
additional weight lanes before encoding, so discarded accessory influences cannot leak
into the new mesh. Authored source skin remains subject to rig validation.
Byte-identical models retain their existing template binding. Changed skinned imports
require a resolved target skeleton and matching bone palette; an unresolved or ambiguous
rig is blocked rather than borrowed from another character. Palette discovery follows
the declared PAC metadata boundary, including palettes beyond the former 4 KB scan
window, and excludes the geometry sections.

### Dye assignments

**Dye assignments** starts unchecked and collapsed, with dyes disabled in the draft and
output. Enabling the checkbox explicitly requests template dye inheritance; unchecking
it clears the assignments. Exact RGB channel-to-slot mappings can then replace the
inherited setup. Replacing an import or changing the template resets dyes to off.
Switching variants restores only that variant's choices, and clears the mask entry and
dye-preview toggle. Moving or reapplying the same import retains its explicit dye
choices. Unselected template resources remain unchanged. Imported renamed parts require
an explicit mask fitted to their UVs.

No fuzzy name matching or inferred shader flags are used. If explicitly requested
template dyes are incompatible with imported materials, preview/export omit them and
Build plan records an actionable warning. Explicit mappings are still validated.
Template copies, including the other models of a copied prefab, keep their shipped dye
rows as the game ships them, even where a row names a part its own material does not
wire. A template part without a dye material stays undyed and Build plan names it.
Build plan refuses only when a Glow, Translucency or shader edit removed wiring the
template had; the error names the model and part. Select that variant under
**Preview > Variant**, then map its dye parts or use **Clear dyes**.
Material preview and export call the same preparation function. The preview is a
material inspection; it does not simulate a chosen in-game pigment or prove dye station
behavior. Mask revisions form part of the preview identity and immutable worker request.
A replaced mask invalidates cached previews and export plans; changing it during
preparation is rejected.

Template dye previews first prepare current Glow, Translucency, shader and placement
edits. Explicit mappings on the same compatible material retain appearance edits and
change only the dye assignment or requested mask. A donor swap or incompatible shader
conversion that would replace an edited material is rejected; remove the dye mapping or
restore those appearance edits. Clear dyes retains an explicit empty override even
without other edits, and remains cleared when switching variants and building the plan.

The target part shows whether it matches an exported submesh exactly (`exact_pac` safety),
and **Set mapping** waits for a match. The target box no longer inserts typed text as if it
were an exported name, so Enter cannot bypass the exact-name check. The presets load
off-thread when the group opens, with **Retry** after a failure.

**Test dyes (viewport only)** (`appearance_studio.DyeTestStudio`) is separate from the
assignments and stays usable without customizing them. **Preview test dyes on the model**
recolours each mask channel's region with a swatch for slot R, G or B while keeping the
texture's light and dark. Pick a colour with **Custom colour…** or from a palette: choose
the slot under **Apply to:**, a group under **Palette:** and a swatch. Test dyes and the
mask highlight are presentation state: they reach the Rust preview as display keys, and a
draft byte comparison shows they never enter the draft, an exported texture or a package.
They are not the preview of the dye assignments above and do not simulate a chosen
in-game pigment.

- **Mask channels** shows which regions map to slots 0, 1 and 2: **Off**, **R / G / B
  regions** in their own colours, or one channel isolated over grey. Choosing a channel
  switches the viewport to the Layer Mask view, where the highlight draws; **Off**
  restores the previous view unless it was changed meanwhile. The switch never reaches the
  shared Preview settings, and a shared-settings refresh (a lighting change, say) keeps the
  Layer Mask view while the highlight is on. Leaving the Dyes tab or the step drops the
  highlight and test dyes from the viewport and restores the view; coming back shows them
  again.
- **Game dye palettes**: the dye index reads the shipped `dyecolorgroupinfo` table off the
  UI thread, as soon as the test dyes show (not only once the assignments open). The
  November 2026 game has ten groups of 109 swatches. Each `_dyeColorDataList` entry is a u32
  count, then per entry a colour and a condition key; the colour is the engine's B, G, R, A
  `Color`. A DLC row replaces the base row with the same key, and a blocked group is
  labelled "(locked in game)". The byte order follows the measured prefab `Color`
  convention; no in-game dye was compared. Without a game folder, or when the table is
  unreadable, a labelled **Curated swatches (not from the game)** palette shows instead.
- **Paint Dye Mask in 3D…** opens the model in Mesh Editor and names the 3D PBR Paint
  **Dye / Layer Mask (RGBA)** mode to pick there.

Evidence: the Rust offscreen proof `offscreen_dye_mask_highlight_and_test_swatches`
(channel separation, per-channel isolation, the unchanged legacy view, an R-slot swatch
that recolours only the red region, and an exact restore when off) and headless Qt tests.
The palette count comes from a read-only decode of the installed game's November 2026
build (an opt-in `real_game` test). None of this shows how a dye looks in game.

### Imported model physics

HKX companions follow each resolved PAC's relative path under
`character/bin__/meshphysics/`, including armour with differently named or indexed
prefabs. A composed armour prefab can name several meshes, each with its own HKX;
stripping an `_index02` suffix from the prefab name does not establish that binding.

**Imported model physics:** with **Template cloth / physics** off (the default),
Build plan removes inherited cloth-guide and jiggle bindings from every PAC LOD and
clears simulation assignments in every material property variant. Skeletal
attachment/animation weights, authored geometry, textures and shader choices remain
intact. This applies to both imported builds and prebuilt model payloads when building
a new or updated plan. The shared Mesh Editor writer still preserves physics for
ordinary edits. Explicitly retaining template physics keeps its original bindings;
copying the template model itself also retains them.

**Cloth paint (experimental):** with **Template cloth / physics** on and no paint, each
imported vertex still copies the nearest template vertex's whole record, cloth lanes
included, so cloth lands unpredictably. Painting replaces that. In Mesh Editor, the
Cloth page's **Cloth paint** section sets a 0–1 value on the explicitly selected
vertices of an imported model, on every vertex with **Paint whole model**, or along a viewport stroke with
**Brush**/**Eraser**, which reuses the brush selection and sends each finished stroke as
`cloth_paint_set` (Undo applies; game models refuse it). The value is the
per-vertex `cloth_paint` attribute and follows copies, topology edits and subdivision.
The Python working mesh is the authority for paint and pins: the resident native
session only holds the attributes a Part had when it was opened, so every export from
it (`export_native_mesh_editor_session_to_mesh`) captures them first and lays them
back onto the returned vertices in `cdmw/modding/mesh_cloth_extras.py`, through the
edit's topology provenance where there is one, by index for a move or sculpt, and by
position after an edit that returns no lineage (an extrusion, a merge, a separation).
At **Apply placement**, `cdmw/services/new_item_cloth_paint.py` places every imported
vertex with the same placement matrix as the viewport and, in
`cdmw/modding/pac_cloth_paint.py`, gives each built vertex at every LOD the value of the
source vertex it was built from. Painted vertices bind to their four nearest guides of
the template's existing guide mesh (inverse-distance weights totalling 255) with the
skeletal blend byte set from the paint (1 = cloth only, 0 = bones only, reduced to four
skeletal influences); unpainted vertices follow bones only. The guide mesh, its
constraints, the physics profile and every other byte stay as the template shipped them.
A built part with no imported vertex nearby is template geometry and keeps its own
cloth; a part that only partly lines up refuses the build instead of painting the wrong
vertices. Cloth moves only in parts whose material sidecar assigns a cloth profile; the
plan summary names the parts that received cloth. Templates without guides are refused.
None of this has been checked in game, and the preview does not simulate it.
Beside **Template cloth / physics**, the model section says whether the model carries
paint and warns when painted cloth would be ignored because the option is off.

**Cloth guides of its own (experimental):** **Painted cloth** in the model section
chooses between **Follows the template's cloth** (the bind above) and **Gets cloth
guides of its own (experimental)**. With the second choice, **Apply placement**
calls `cdmw/services/new_item_cloth_guides.py`, which hands the placed paint and
pin samples to `cdmw/modding/pac_cloth_painted_guides.py`. That removes the
template's guide block, builds a guide mesh from the painted faces (thinned to
1,024 guides when needed), pins it where paint meets unpainted vertices and where
Mesh Editor's **Pin brush** painted the `cloth_pin` attribute, and binds the
painted vertices of every LOD to the new guides. A whole-model paint has no
unpainted edge and needs pins. A separate painted piece that nothing holds follows
the nearest held cloth. **Cloth profile** lists the profile names from the game's
`character/descriptors/pbd/pbdconfig.xml`; the choice is written to
`_pbdSimulationMaterialName` of the cloth parts in the material sidecar, and
**The template's profile** leaves the sidecar's assignment as shipped. A name
that is not in the catalogue is refused. The plan summary reports the guide and
pin counts, the source LOD, any reduction and the cloth parts. Guides built this
way are not shown in the preview and have not been checked in game.

**Painted cloth in the plan and in item packages:** the Builder result
(`MeshImportPreviewResult`) carries the paint report in `cloth_paint_report` and the
profile choice in `cloth_profile_edit`; `model_files_from_import` turns them into
`ModelFiles.cloth_painted` and `ModelFiles.cloth_profile`, and the planner writes the
profile into the material sidecar of the cloth parts. For ordinary model imports,
an item package (`.cdmw`) refuses inherited template cloth, jiggle or simulation
assignments copied by index from the template. For a cloth-painted model, the
audit in `cdmw/services/independent_item_references.py` learns which
output models were painted from the plan's own inputs and checks them with
`cdmw/services/new_item_cloth_check.py` instead. Every cloth vertex of every LOD must
name guides the PAC holds, each cloth part's material owner must name a cloth
profile, and that name must resolve to exactly one document in the game's catalogue.
The catalogue and the profile document become pinned dependencies of the package.
Jiggle amounts taken from the nearest template vertices stay, as they do in a DMM
folder of the same item. A package keeps the `cloth_painted` flag, and its material
file keeps the profile, so the item plans again from the package (Apply, Send to
DMM, Continue) without the paint. An unpainted replacement with **Template cloth /
physics** on is still refused by packages.

Template parts the import did not replace keep their shipped cloth bindings in
**Follows the template's cloth**. The game stores those guide weights with totals of
254, 255 or 256 (142 of 144 sampled armour models with cloth carry all three), so
the bind checks the total of 255 only on the bindings it wrote, and guide indices
on all of them.

Evidence, 2026-11-10 (source and read-only game files, nothing run in game): one
imported seven-part garment was painted in a Mesh Editor service session, returned
to Create New Item through the real controller, applied, planned and written as a
DMM folder and as a `.cdmw`; the package was then planned again, sent to DMM and
continued in a fresh controller. This ran on a template without cloth guides and on
one that ships them, with a painted boundary, with painted pins only, with a
catalogue profile and with the template's profile, and in both Painted cloth modes,
with the controller's tasks inline and on worker threads. Every model the import
replaced was read back from the plan and from the written files and passed the
checks above; so did the untouched template components whose guides the reader
decodes. A template the game ships with a dangling texture reference cannot become
a package with or without a model; its DMM folder is unaffected. Whether the game
simulates the painted cloth is still unproven.

**Mesh Editor round trip:** **Open in Mesh Editor** prepares the session in
`cdmw/workers/new_item_mesh_session.py`, which names a Free Edit folder up front and
sets the session's `handoff_target` to `new_item`. Mesh Editor reads it from the state
payload: Finish reads **Finish and return to Create New Item**, a banner points to
Create Part and cloth paint, the Output page drops the Free Edit folder and package
controls, and **Generate Tangents** is disabled because the PAC build keeps the
template's tangent lanes. When Finish is accepted, the host's accepted page calls
back into Create New Item, which shows its tab, publishes the edit as with **Use
Mesh Editor changes**, and starts **Apply placement** again when a built result
existed before. The edit is published from inside its own worker task, so that Apply
waits for the controller to go idle. Selecting another component while the session is
open keeps the link to it: the panel says Mesh Editor is open for another component,
and the return selects the edited component again before using its changes. The link
is dropped when that import is discarded or replaced, the template changes, or the
session was closed in Mesh Editor. Parts hidden in Mesh Editor still ship; deleting
their faces removes them.

The template's HKX companion is copied byte for byte under each new stem either way.
It is a rigid Havok collision shape that names no vertices or files, and the game
looks one up for every model stem: game 2.04.02 logs each one it cannot find.
Collision therefore follows the template's outline, not the imported mesh's.
`.cdmw` plans carry it only when the package audit recognises its collision layout
and the mesh and material hold no template cloth; otherwise the plan summary says the
item goes without one. Loose exports always copy it.

### Imported armour and skinning

**Imported armour:** compatible GLB/glTF skin is retained before scene conversion.
Create New Item reuses Import Replacement's named-joint, hierarchy and bind-frame
proof. The first placement is identity in proven game bind space; **Fit to template**
is an explicit geometry edit and leaves weights attached to their source vertices.
Missing equipment bones, incompatible rigs and excess influences refuse preservation.
They never initiate donor transfer for an authored skin.

**Weights on next import** selects preservation, deliberate template transfer or
reduction to six influences. **Skin weights…** then exposes each part separately:
keep, reduce to four/six, transfer from the template (optionally one named surface),
or transfer from the verified character body. Transfer uses the current fit and
placement, including rotation about the fitted origin; changing weights preserves
that placement. The import itself transfers where the file puts the model, so **Apply
placement** transfers again first when the fit or placement differs from the one the
weights were sampled at (`ModelImportSource.skinning_transform`). After a Mesh Editor
geometry edit the weights can only be prepared from a fresh import, and the log says so.
Import details and Build plan
retain the named donor, separate removed mass/normalization/byte-quantization results,
1%/5% reduction review counts and native surface-distance warnings. These thresholds
prioritize review; they do not establish deformation quality. Keep rigid pieces on
their authored bones and restrict donors where limbs or layers lie close together.
Mixed parts are weighted individually before merging; the shared merge/writer
refuses incomplete skin and silent influence truncation.

Complete wearable replacements transfer weights from the whole compatible template
surface, independently of its material sections. Partial edits retain their selected
part's donor. Build plan resolves the template's declared PAB through
`cdmw/core/skeleton_resolver.py`, including descriptors outside the model folder,
and checks the rebuilt palette and every weighted index. Rigid helmets keep their
prefab attachment; deforming headgear uses its character rig.

#### Added bones (Skeleton Edit JSON)

The template's skeleton is the one its prefab descriptor names, or the best match for the
model's bone palette. A creature's armour takes the skeleton its own folder is named after
when that holds the palette, so a horse helmet uses the horse and not the pig or the golem
horse (`_own_folder_rig` in `cdmw/core/skeleton_resolver.py`). Weapons, bags and tools have none.

The **Rig** row lets an import weight to bones appended to the template's skeleton;
the **Rig** label's tooltip lists the three steps. **Add bones…** reads the current
variant's resolved PAB on a worker (`start_add_bones`, then `rig_source_ready`) and
opens Archive Browser's `PabBoneEditorDialog` on it once that task has finished,
starting from that rig's current edit and accepting with **Use These Bones**. Default bone
names start with the item's internal name (`name_stem`), so two items' chains do not
share names in one rig; reopened bones keep their exact values (and core flag) unless
edited. Selecting a variant whose model was weighted to an older version of its rig's
bones weights it again, and Build plan names the variants when two still disagree. The
dialog's **Open Draft…** loads a Skeleton Edit JSON (with or without a byte-order
mark) and checks it against the PAB's SHA-256 and bone list. `set_skeleton_edit`
keeps one edit per rig (`skeleton_edits`), so a male and a female variant can each
have one; accepting no bones removes that rig's edit, Cancel keeps it, and changing
the template clears them all. Imports and **Skin weights…** pass the edits to
`prepare_new_item_skin(skeleton_edits=...)`, which applies the edit whose path
matches the resolved rig and reports it as `interchange_skeleton_edit`. Every added
bone that the kept imported weights use with a non-zero weight joins the PAC palette
through the existing palette extension; transferred parts and zero-weight padding add
none. When an edit changes or is cleared while a model imported with its own weights
is open, the controller weights it again once idle (`_reweight_for_skeleton_edits`,
deferred one event-loop turn after `busy_changed`). A missing bone is reported with
what to do: add it with **Add bones…**, or add it to this variant's skeleton too when
only another rig's edit has it.

**Export rig GLB…** writes the template mesh skinned to the current variant's rig,
added joints included, for weighting in Blender. It leaves out the round-trip sidecar,
so a model saved back over the same name imports as a new authored model.

`ModelFiles.skeleton_edit` carries the recipe only when the palette names one of its
bones. Variant preparation and the package reference audit check the extended PAC
against the rig the item ships (`validate_variant_rig(rigs=...)`): with the import's
contract, the shipped rig plus that model's bones; in the package audit, the planned
`.pab` patch, whose palette may only add bones after the template's own. Build plan's
skeleton step re-applies the recipe to the installed PAB and patches that file,
combining several variants' recipes by name. An item package stores the recipe,
not the edited file, in its prepared model; composition and Send to DMM merge the
`.pab` with other items through `overlay_merge._skeleton`, which appends each side's
added bones by name and refuses the same name with a different definition or any change
to a shipped bone. A DMM mod outside CDMW that replaces the same PAB still wins or
loses by DMM's load order. The rig is shared by every character that uses it, added
bones have no animation tracks, volumes or Havok bodies, and none of this has been
loaded in game. Mesh Editor Import Replacement still binds to the shipped rig.

#### Verified body weight donors

Some torso templates carry influences beyond their resolved character palette. For an
unrigged scene import with **Template cloth / physics** off, Build plan can rebuild
those weights from the matching, verified character body used by the existing character
preview. `cdmw/services/new_item_skinning.py` maps body palette slots through the
resolved PAB into the armour's own palette. The body and PAB are tracked snapshot
inputs and stay unchanged. The plan names the donor and warns to check fit and
deformation; distant surface matches also warn.

The current donor filter drops influences that the equipment palette cannot represent
and renormalizes a row when supported influences remain. Faces touching a row with no
supported influences are excluded. Reports quantify partial and unsupported vertices,
excluded faces, maximum partial-row loss and normalization change separately.
A successfully resolved body therefore does not establish that its original
weights were retained, that it includes every character bone, or that its remaining
surface is a suitable donor for every garment part. Closest-triangle distance alone
cannot distinguish nearby limbs, layers, front/back surfaces or rigid decorations.

Bindings already present at variant validation stay intact when valid. Explicit
weights, a changed palette, retained template physics, or a missing usable body do not
receive the automatic body fallback. Authored skin uses preservation unless the user
deliberately selects another policy. Data discarded by the source exporter remains lost.

#### Imported-outfit investigation boundary

The 2026-10-21 Rosa Cassius investigation verified a compatible PHW rest layout, but
the selected Elegant Carmine Leather Armor primary PAC lacks `Bip01 L Thigh_Side`
and `Bip01 Neck`. The inspected PHW body lacks Neck and R UpperArm itself. A body
reference can help with fit or an explicitly chosen transfer; it cannot recover
influences lost at export, add equipment palette entries or recreate cloth simulation.
The neck-bound source part is rigidly weighted to Neck, making blind body transfer
unsuitable for preserving its authored behavior.

The internal file-level palette experiment now uses a semantic writer and captured
`PacPaletteExtension` contract. It accepts only decoded, fully framed PAC 3/9 layouts,
uniquely resolves existing names/hashes against the same fixed PAB, retains the
original palette prefix and relocates every LOD stream. The normal import UI keeps
the existing-palette guard. Runtime allocation/upload/draw limits must be qualified
before exposing extension as a supported import choice. New Item's validator accepts
an expanded palette only with its exact source/PAB-bound contract, never by disabling
palette equality. Fit, placement, Mesh Editor copies and material routes retain that
contract and its fixed PAB; every LOD is bounds-checked.

On 2026-10-21 the supplied four-influence GLB produced a complete seven-part Rosa
primary with 95 slots,
imported materials and physics off. Independent final-record decoding verified
appended slots at all four LODs and source weights within measured byte quantization
(maximum 1.345 percentage points). This is file-level evidence, not game acceptance.

A separate review copy was then exported directly from the original Blender source
with explicit six-influence reduction. It retains the supplied GLB's embedded
materials/images and still needs the same two extra palette bones. Reduction affects
1,465 original vertices, with 61 losing over 5% and maximum removed mass 12.93%.
The six-influence primary also passes independent four-LOD output checks; its maximum
byte-weight change is 1.892 percentage points. Position-only restoration was refused because coincident source
vertices can have different weights; the Blender export retains their identities.

The authorized rendered review now contains 60 Rust D3D12 captures: seven controlled
joint poses and three decoded PHW PAA samples, each comparing the exact four/six-weight
LOD0 outputs with the original nine-weight Blender geometry from two views. The same
rig, camera, framing and generated DDS base/normal textures are used throughout. Six
weights reduced symmetric nearest-vertex p95 distances in the walking sample from
2.63 to 0.44 mm, and in the crouching sample from 4.95 to 1.02 mm. These distances
are diagnostics, not source-vertex correspondence. An independent original-vertex
comparison still finds up to 10.5 mm displacement from six-weight reduction in the
raised-arm stress pose; the 61 high-loss source vertices still require artist review.
The captures use a common imported material presentation, without PABC/body masks,
inherited material auxiliaries, body geometry or simulation. Lower-LOD deformation,
packaged behavior and game acceptance remain unverified.

Static analysis of the SHA-pinned 1.0.0.2976 executable confirmed the counted
palette reader, count-sized CPU remap array, hash-to-skeleton search with explicit
1,024-entry/index limits, and count-driven remap-resource preparation. Ghidra
instruction bytes matched an independent decoder. Final matrix/upload/draw and
special-physics consumers remain unqualified; these findings do not enable the
experimental palette control or prove in-game binding of the appended hashes.

**Components** lists every exact binding of the template, grouped by the ItemInfo
prefab data type of its part: **Worn components** (type 0) and **Ground model (when
dropped)** (type 3); anything else is listed under **Other models**. Rows are named by
the prefab's SkinnedMeshComponent (Upperbody, Lowerbody, ...); prefab and model paths
are in the row tooltip. Columns show the model the component keeps (**Template model**
or **Imported: <file>**) and the body-underneath state.

Inclusion and selection are separate. The row checkbox includes or leaves out that
binding by its stable (prefab, model) identity without selecting it; the choice is
stored in `NewItemDraft.excluded_bindings`, so drafts and Continue keep it. A left-out
binding keeps its source, placement and appearance edits for ticking it again in the
same session; Build plan sends a `HiddenVariantRequest`, and the planning worker writes
the all-LOD hidden placeholder for it. A package holds only that placeholder, so after
Continue a left-out binding comes back as the template model when ticked. Selecting a row scopes the **Editing: <component>** controls
(import or replace, template/import switch, body underneath, weights and rig); an
import replaces only that binding. An import that finishes after another row was
selected is stored on the row it was started for, unapplied.

Neither selecting nor ticking rebuilds the viewport: the preview is marked **Preview
out of date**, placement editing and icon capture wait, and **Refresh preview** rebuilds
it once. The plan and exports always use the current choices, refreshed or not.
Item packages (.cdmw) cannot carry the shared shrink and postfix descriptors, so there a
left-out binding keeps its template cut rule (the plan warns) and Body underneath on an
included binding is refused with that reason; DMM mods carry both. A left-out binding's own
Body underneath choice is ignored until it is ticked again.
Left-out companions are excluded from every preview role; the view modes name the
template as **not exported**. Drafts and packages written by the earlier hide buttons
(a custom model whose mesh is the placeholder) read as left out; ticking them restores
the stashed source, or else the template model.

Lifetime contract (Rust UI): component rows are persistent items keyed by identity and
updated in place; another template's rows are rebuilt on the next event-loop turn, and a
row selection is applied after the dispatcher returns. An index the dispatcher holds
(`setCurrentIndex`, then `scrollTo` and `clicked`) therefore never outlives its item;
`tests/test_new_item_component_dispatch.py` drives this through the bridge in a child
process. Five/six-influence skeletal output requires **Template cloth / physics**
off. Apply checks this policy, and Build plan rechecks every LOD so re-enabling physics
after Apply cannot bypass it. Inherited cloth/jiggle lanes, material simulation
assignments and HKX are handled by the existing all-LOD planning policy. New topology
does not recreate simulation.
The Rosa appearance/PABC, body coverage, clipping, chosen companion arrangement,
complete motion playback and actual equipment behavior remain separate review gates.

### Worker requests and publication

Optional bonus, recipe, dye and reward indexes load in the bounded worker lane.
Requests capture their variant and source state. Source leases cover all selected
imports until the worker thread exits. The resident viewport remains present while
its replacement is prepared. Output reviews variants, records, acquisition routes,
table provenance and changed files. Plans are tied to their draft revision and
source payload/file fingerprints, checked again before atomic publication.
Skin-weight and variant-hiding results also require the captured draft revision.
Changing the model source or discarding the import cancels these jobs, and a late
completion cannot override a newer choice, including Keep template followed by Import.

### Compatible mod bases

Compatible mod bases carry every prior item and added dependency forward. Table
operations accumulate before encoding so recipes, rewards and multiple variants
cannot overwrite earlier additions. Mixed-generation bases are rejected with
affected paths/items and preserved for rebuilding; automatic migration is absent.

### AI connection tool

`new_item.studio` (`cdmw/mcp/new_item_studio.py`; wire name `new_item_studio`) drives the
studio-evolution surfaces through their own controls, as a click or edit would. Its
`action` is one of `state`, `stage`, `dye_test`, `finish`, `step4_tab`, `ladder_curve` or
`companion`:

- `stage`: `backdrop` (`studio`, `dark_arena`, `dusk`, `night_torch`), `motion`
  (`static`, `idle_sway`, `weapon_swing`, `orbit_path`), `ground`, `emitter_light`,
  `light_intensity`, `mute_rows` and `solo_row` on the Visual Effects Stage tab.
- `dye_test`: `swatches` per R/G/B slot, or `palette`, `slot` and `pick` from the shown
  palette, `highlight` 0 to 4 and `enabled`. The highlight switches the viewport to the
  Layer Mask view, as it does by hand.
- `finish`: one Appearance finish preset (`preset`), applied like **Apply to selected
  part**.
- `step4_tab` (0 to 4), `ladder_curve` (`mode` of `linear`, `smooth`, `exponential` or
  `scale`, with `factor`) and `companion` (`path` to attach a `.cdpatch` recipe,
  `remove_row` to remove one).

Actions never change the step, so a staged effect's apply-or-discard prompt cannot block
them. `state` is read-class and returns the stage, test dye and Step 4 state, including
the summary card text and the attached companion ids. Stage and test dyes never change
exported data. `new_item_draft` groups `cdpatch_companions` under Step 4 and routes its
issues there; the other `new_item` tool descriptions name "Stats, Perks & Prices". The
tool has a row in `cdmw/mcp/coverage.json`.

### Verification boundary

The Create New Item studio evolution (HDR effect pass, Visual Effects stage, Step 4 tabs,
Dyes studio, Appearance cards, texture overrides, `.cdpatch` companions) is proved by
source tests, headless Qt construction and Rust offscreen renders. The `RustNewItemStudioTab`
projection test shows the Stage tab, test dyes, Appearance card, summary card and the whole
Step 4 panel project with no unsupported control, and that projected toggles reach the
widgets as native edits. None of it was observed in the game, and the offscreen renders
come from a helper built from source, not the pinned one (see
[HDR effect pass and secondary layer](#hdr-effect-pass-and-secondary-layer)).

The September 2026 corpus check round-trips all 18,576 recipes, 13,045 item reward sets
(including 26 conditional sets), 166 ItemUse reward-reference records and all 1,626 dye
records. The 1,699 other reward definitions include non-item and mixed result variants;
they remain unsupported for item reward editing. Nonempty condition/elemental-material
arrays not present in this recipe corpus remain guarded. The 83 ItemInfo rows with
empty-shaped but unproven stat boundaries remain unsupported, rather than being treated
as empty editable blocks. Templates without a proven recipe-list boundary cannot receive
new recipe connections.

The sampled `cd_phm_00_lb_0002.pac` garment now resolves its 40-entry palette against
`phm_01.pab`; a rebuilt garment passes target-rig validation. Existing item-use
containers are the supported reward consumer path. Generic world-object/quest consumer
rewiring and new world placement are not supported.

The September 9 wearable import check combines template materials and changes mesh
topology before importing an unrigged OBJ. Nine variants pass Apply and Build plan:
weighted and rigid helmets, gloves, boots, lower body, a cloak and three torso
armours. Eight final planned PACs pass exact PAB binding and nine sampled frames of a PAA walking clip,
including deformation beyond root translation; the rigid helmet keeps its prefab
attachment and has no CPU socket-animation claim. The torso plans use the verified
body donor. These are read-only headless checks, with unchanged source archives.

Synthetic fixtures cover edited round trips, ownership, empty/inherited overrides,
exact duplicate-shop selection, multiple imports, cancellation/leases and second-item
base preservation. The optional live-corpus tests fail on missing required tables.
Licensed payloads and local reports belong outside tracked fixtures. File-level,
headless and material-preview evidence do not close gameplay acceptance: bonuses,
unlock costs, recipes, dyes, animation/variant appearance and acquisition still need
recorded obtain/equip/use observations and restoration using a reviewed temporary
package. Installation/restoration continue through `ArchiveMutationService` with
the exact mutation confirmation and recovery checks.
