# CDMW Rust Mesh Lab

## Managed materials, lighting and item sets

Managed Preview Core graph-v5 packages render supported fabric/dye/metal layers
from compressed DDS mips, with wrapper-owned UV affines and channel/opacity
controls. Unchanged source-backed Mesh Editor and Create New Item materials use
the same path; imported/edited materials and unsupported graphs retain bounded
composition. Grime is conserved but hidden. Export semantics are unchanged.

Textured and Game Outdoor expose Shadows and Ambient occlusion, on by default.
Studio (fixed lights) adds a fixed key/fill/rim environment without changing the
default preset. Transparent icon captures keep self-shadowing.

Item Finder opens worn sets without drop models. Browse keeps per-file component
visibility and selection; Mesh Editor can open one editable file with references,
or a whole set with per-file View/Include and separate changed PAC outputs.
Ownership, rig palettes, topology/clipboard provenance and budgets remain
validated. Oversized sets name the pieces retained as reduced-detail references.
These are source, owned-fixture and offscreen rendering contracts, not game proof.

## Read-only DDS viewer

`--cdmw-texture-view --embedded-parent-hwnd <decimal>` opens the dedicated 2D
viewer used by Browse Archives and Textures' replacement preview. It validates
the bounded DDS and uploads its original compressed mip chain; it does not run
the DDS-to-PNG helper. RGB and raw R/G/B/A isolation use a non-sRGB source view and
target. Signed values map to 0–1; BC5/RG8 can reconstruct normal Z. The viewport
supports mip selection, pan, Fit and 100%, including Qt's device pixel ratio.

The line-delimited JSON protocol is `cdmw_texture_view_v1`. Commands are `load`
(`generation`, absolute `path`), `view` (`generation`, `state`), `resize` (`width`,
`height`) and `close`. State contains `channel` (0=RGB, 1–4=R/G/B/A), `mip`,
`reconstruct_z`, `fit`, `zoom` (0.1–16), `pixel_ratio` and two physical-pixel `pan`
coordinates. Load/view events carry their generation; stale requests are ignored.
`ready` identifies the protocol/child HWND, `uploaded` confirms GPU upload,
`loaded` confirms the first presented frame, and `view` acknowledges controls.
An occluded window can upload but cannot promise a presented frame. Input lines
are limited to 64 KiB and DDS data to 512 MiB; arrays, volumes and cubemaps are
refused by the shared 2D upload contract. The Qt host retains its cancellable PNG
fallback. It keeps a ready helper for the next DDS, sending `load` with a higher
generation, and stops it on close or shutdown, for a file that is not a DDS, on
a protocol error or timeout, and 15 seconds after the view is hidden.

`--capture-dds-texture <absolute DDS> <new PNG>` exercises the same shader offscreen
without a native window. It emits `frame_ready` before PNG encoding and `captured`
afterward. Existing outputs are refused. Capture dimensions are bounded to 4096 on each axis. This is synthetic
GPU evidence, not visible UI or game proof. Run the ignored
`texture_view_gpu_known_bc1_bc5_bc7_channels_mips_and_pan` test for known BC texels,
signed channels, raw sRGB-tagged channels, reconstructed Z, mips, pan and DPI.

[Shader experiments](../../cdmw/ui/mesh_editor/SHADER_CONTROLS.md) use the
existing authoring commands and resident preview. `replacement_shader_controls`
accepts selected part IDs and typed controls, or `reset: true`. Python owns source
validation, undo, drafts and output. Optional per-vertex `shader_masks` carry R/G
plus a known-data flag; older documents default to unknown. The GPU vertex is 80
bytes. `shader_mask` / `shader_normal` reuse skin-detail bindings only while an
experiment is active; ordinary materials keep their previous bindings.

New Item's two-mask and cutout authoring reuse these preview controls without
adding families to Mesh Editor's catalogue. Shader-control lane 30 marks the
fixed Wing cutout recipe and enables its authored mip chain; lane 31 remains
the renderer-owned normal-texture presence flag. Legacy reveal keeps its prior
sampling. EyeCover colour remains clamped in this approximate forward renderer;
the authoring UI reports the unclamped nominal range and the omitted game
projection-dependent surface weighting.

Combined native material graphs accept optional `authoring_channels` on each
material (default 0): bit 0 preserves the owned base-alpha channel, bit 1 the
owned material-red channel after source-layer composition. Other bits, missing
or ambiguous painted sources are rejected. Composition retains other channels,
LOD/material ownership and the higher source/mask resolution. Source snapshots
remain immutable. The focused compositor test and the offscreen shader-control
pixel proof cover this path; they do not establish game parity or packaged
availability. The UI painter's Mesh Editor port remains tracked separately.

Product labels use Preview and Mesh Editor, with neutral Layer, Morph Profile,
Morph and Preset defaults. Internal renderer and protocol identities remain unchanged.
Particle BC4/R8 masks use linear sampling; RGB mask coverage is converted back from
sRGB only when the uploaded view actually uses sRGB. The synthetic particle pixel
check covers BC4 half-intensity and authored colour alongside the existing RGBA cases.

Material presentations and live parameter groups accept optional `emission_animation`
`[flow_u, flow_v, pulse_frequency, pulse_floor]` and `emission_reveal`
`[reveal, softness, inverse, rgb_strength]`. A reveal strength of -1 explicitly
restores ordinary glow; null restores authored parameters. RGB emission samples the
same glow texture's RGB/alpha and its red channel as a linear reveal mask. The shader
scrolls emission UVs independently of the base texture and applies the decoded sine
pulse after emission masking. The material clock uses camera-uniform padding without
changing the camera buffer size. The material uniform is now 288 bytes, including
eight vec4s for experimental shader controls.

Animated materials request another frame after 16 ms while the window is visible;
static materials retain event-driven repainting. The resident New Item preview uses
its existing playback clock, including Pause, speed and Seek in Perks & Effects.
Mesh Editor's Parts panel sends
`replacement_emission` with selected part IDs and validated emission settings, or
`reset: true`. Python owns Undo/Redo, draft version 11 and material sidecar output.
Focused control tests and the existing synthetic D3D12 pixel gate verify scrolling,
pulse peaks/floors, RGB reveal, inversion and zero alpha. These are source/test-target
checks and do not establish packaged-helper or game appearance parity.

### Standalone and managed modes

`cdmw_mesh_lab.exe` has standalone diagnostic and CDMW-managed modes. The default standalone
**Rust Mesh Lab** is a Windows-first diagnostic application for testing the
native Rust archive, mesh, editing, and `wgpu` architecture. In CDMW-managed
modes, the same executable owns both production **Mesh Editor** authoring and
**Archive Preview**, including Model Library, New Item and specialist previews.
It creates an undecorated child inside CDMW without importing Rust crates into
Python. Preview exposes viewport controls; authoring exposes the full editor.

### Readiness status

The current readiness state is **PARTIALLY READY**.

The lab builds and launches, opens PA archive roots read-only, browses a virtualized
result list, reads archive entries lazily, reconstructs bounded supported 2D Partial DDS
entries from sibling `meta/0.pathc` metadata and Sparse DDS entries by validated zero
padding, loads supported PAC/PAM/PAMLOD layouts, resolves same-stem material sidecars
and authoritative per-submesh DDS relationships for base color, normal, packed material,
separate roughness/metalness/occlusion, emissive, independent RGB Specular and
red-channel Glossiness/Smoothness, explicit-cutout opacity, explicit global height, hair
Flow, and layer-mask diagnostic preview roles, preserves typed and unknown material
parameters, applies uniquely owned explicit roughness/metalness/specular/height-scale
factors to their material ranges, emissive color/intensity with or without an emissive
texture, explicit alpha-test enable state as an approximate cutout policy, hair
anisotropy only when both Flow and a proven hair/fur shader family own the range, and
production-backed R/B channel selection for color-blending/detail masks, renders
geometry through Direct3D 12, provides a navigable aspect-correct viewport with fifteen
geometry/material preview modes including Game Outdoor lighting and texture-independent
Part ID ownership colors, routes X-Ray and depth-aware Visible selection plus
interactive editing through an in-memory generational mesh, and exports the edited copy
as a validated neutral OBJ/MTL directory.

Its app flow, archive reconstruction boundary, relationship failures, material-parameter
Inspector, multi-role DDS upload, and offscreen D3D12 renderer can also be exercised
without creating a window. Partial PAR, DDS arrays/cubes and fallback transcoding,
complete material-family and blended-alpha coverage, non-global displacement/layer
semantics, remaining scalar/vector sampling, PAC skin/appearance parity, versioned lab
projects, representative performance evidence, and private real-game parity remain
incomplete. See [READINESS.md](READINESS.md).

## Contents

- [GPU resource lifecycle](#gpu-resource-lifecycle)
- [Imported materials](#imported-materials)
- [Asset-safety notice](#asset-safety-notice)
- [Decoded bone jiggle core](#decoded-bone-jiggle-core)
- [Build](#build)
- [Launch](#launch)
- [Materials in CDMW previews](#materials-in-cdmw-previews)
- [Effects in CDMW previews](#effects-in-cdmw-previews)
- [User interface](#user-interface)
- [Asset probe](#asset-probe)
- [Cache and evidence](#cache-and-evidence)
- [Validation](#validation)
- [Troubleshooting](#troubleshooting)

## GPU resource lifecycle

Inactive read-only previews stop drawing immediately and keep their renderer
for 15 seconds. Quick tab returns reuse the device, textures, scene and camera;
continuous inactivity releases GPU allocations while retaining the CPU scene
and camera for later activation. Duplicate hide requests do not extend that
retention period. Scene replacement reuses unchanged DDS allocations.
Interactive D3D12 allocation uses wgpu's native Windows budget check at 85% of
the current process budget and its memory-saving allocation policy.

Hidden Mesh Editor and New Item native windows also stop drawing. Keyboard
focus handoffs are queued to the native window's owning thread when the helper
advertises `host_focus_v1`; late requests cannot focus a hidden child or take
focus from another foreground window. Qt coalesces shared preview geometry
changes after layout and requests asynchronous child-window movement.

Device loss or an allocation failure stops use of that renderer. Preview and
Mesh Editor attempt one delayed device recreation. A repeated failure pauses
rendering until Retry. Mesh Editor's `renderer_failed`/`renderer_recovered`
events and the host's `renderer_retry` request retain the process, shadow
revision, local edits and camera. Read-only Preview can restart its helper and
replay the retained package and presentation state. These safeguards do not
establish the cause of an external driver reset.
Mesh Editor retains egui font/image uploads and texture frees across skipped
surface frames, merging later changes until a frame successfully consumes them.

## Imported materials

Imported glTF metallic-roughness materials use their authored PBR values,
GGX highlights, and HDR studio reflections with one final tone map. Neutral
studio lights preserve silver and gold hues; inferred material categories do
not override these imported values. Emission retains its authored strength.
The studio is procedural; Sketchfab environment maps, refraction, and bloom
are not reproduced by this preview.

## Asset-safety notice

Crimson Desert files are user-supplied local assets. Standalone Rust Mesh Lab
opens archive indexes, PAZ payloads, and direct meshes read-only; editing occurs
only in a separate in-memory working document. Integrated mode edits CDMW's
disposable shadow session and hands an accepted revision back to CDMW for its
existing validated package or overlay paths. Neither mode rewrites source PAC,
PAM, PAMLOD, PAMT, or PAZ files in place. The executable does not upload data
and contains no telemetry.

## Decoded bone jiggle core

`cdmw_mesh::jiggle_bones` implements the ordinary and timed instance paths of
`UpdateJiggleEffect` from game build `1.0.0.2944`, alongside the existing tool-side
vertex preview. It consumes resolved fixed-size animation/runtime records and
returns packed bone state plus the pose matrix and downstream blend metadata.
It includes command addressing, frame/origin resets, seeded spring motion,
linear and angular limits, Euler and axis-angle impulses, fading, expiration
and bone-mask overrides. No fixed timestep or character profile is inferred.

### Wind and water samples

`cdmw_mesh::jiggle_bones::samples` ports the GPU wind/water sample generator. It accepts
explicit 96-byte sample and 224-byte global records, retains the decoded cycle/RNG
feedback, and preserves the second integration after spring clamping. CPU mode emits the
supplied state without advancing it. This does not implement the separate CPU simulator,
weather production or sample initialization. `cargo test --locked -p cdmw_mesh
jiggle_bones::samples` compares 41 owned Python reference vectors, including consecutive
frames using native packed feedback. Regenerate with
`jiggle_bones/samples/generate_vectors.py` from the repo root.

The native Jiggle solver retains its tested wind consumer with explicit speed, direction
and gust inputs, zero initial sample state, the decoded normal profile and a fixed
60 Hz preview clock. Mesh Editor does not expose wind controls: this consumer acts on
jiggle contributions and does not drive Cloth. Water is decoded in the core but is not
exposed as a verified mesh effect. No game weather or live profile is inferred.

### Render skinning and rig snapshots

`cdmw_mesh::jiggle_skinning` connects that output to ordinary inverse-bind
skinning and the retained PAC vertex blend. It preserves the PAC-slot/original-
bone/skinning-index distinction, four-versus-six influence selection, weighted
bone overrides, byte-38 decode modes and the supplied wind-sample composition.
Its output is ready for the separate guide-cloth stage. The focused check is
`cargo test --locked -p cdmw_mesh jiggle_skinning`, including a native bone step
through inverse-bind composition to a guide-bound vertex.

`cdmw_mesh::jiggle_rig` accepts a one-time snapshot of the host's validated PAB/PABC rig
and resolved palette. It rechecks bounded matrix buffers, hierarchy and local/global
consistency, composes local pose overrides, and advances all bones into
original-ordinal-indexed render buffers. Frames and vertex bindings carry an instance
identity and cannot be reused with a different rig. Bindings invert each vertex's
blended neutral rest transform, preserving current sculpted positions without applying
the neutral appearance twice.

An explicit simulation bypass supports all-disabled comparisons even when bone masks
override byte38. `cargo test --locked -p cdmw_mesh jiggle_rig` exercises this native
pipeline, including differently scaled bones, continuing impulses and neutral edits. The
core returns model-space positions; world placement, normal handling and guide cloth are
subsequent stages. Its snapshot matrices are 4-by-4 row arrays, unlike the flat matrices
of the Python reference object.

### Guide cloth preview

`cdmw_mesh::cloth` supplies the next guide-cloth stage as a controlled native
preview core. The optional `cloth` member of the owned `jiggle-rig.json` carries
resolved neutral guide frames, source positions, fixed/alpha channels, orientation
neighbors and the authored constraint rest geometry. Missing neighbors preserve
older snapshots' translation-only playback. The core revalidates bounds, rig, records and
all selected guide indices, including zero-weight fetches. It retains the
original byte39 when selecting four skeletal influences for an all-disabled
comparison, avoiding reinterpretation of guide lanes as skeleton slots.

The current profile advances gravity and the decoded normal damping, pair stretch and
angle-bending kernels, optional vertex-alpha position blending and a preview floor.
Dynamic inverse masses are explicitly one. Its Jacobi averaging, clock/iteration choices
and force settings are controlled preview inputs; they do not reproduce game dispatch or
establish an active material profile. Area constraints remain counted but inactive, and
bone/layer/world contact integration remains pending. Optional guide rotation implements
the decoded two-edge frame correction with explicitly prepared neighbors.

It recovers each edited vertex through the inverse neutral skeletal/guide blend before
applying the guide matrix difference. This preserves nonuniform neutral scale and sculpt
edits. Unknown neighbors disable the control; degenerate frames fail without replacing
the last complete result. The single-edge branch and runtime branch selection are not
inferred. With rigid anchor motion and rotation correction disabled, the decoded full
matrix blend reduces to a weighted guide translation delta. This preserves edited
display positions and neutral scale without repeated matrix inversions or Python/file
work per frame.

Invalid/unstable steps preserve the last complete simulation and draw frame.

Run `cargo test --locked -p cdmw_mesh cloth:: --lib` for the focused core tests.
Python transport and source ownership use `tests/test_mesh_cloth_decoded_preview.py`
and the existing decoded-jiggle transport tests. **Physics > Cloth** connects
this core through `cdmw_cloth::preview` to the shared motion controller and bounded
loader. It supplies up/down, start/stop and turning motion, pause/resume/reset,
current/original/disabled weight comparisons, and preview-only solver settings.

Separate weapon references carry their placed draw geometry, placement transform and
the count of contacts appended to the cloth snapshot. The weapon gizmo and numeric
controls update this reference locally, independently of `WorkingMesh`. Translation
and rotation are interpolated over cloth substeps; relative contact sweeps prevent
fast capsule crossings from skipping a guide. A release persists placement through
the existing host command, and its acknowledgement retains the running simulation.
Body/head source overrides remain preview-only and can replace embedded model defaults.

### Authored cloth profile preview

`Authored cloth profile` shows the exact archive-sidecar assignments for the
original PAC parts, including explicit empty assignments, without using renamed
display labels as source identities. Choose a preview variant explicitly, then
use `Use profile in preview` to load supported values. All selected parts must
resolve to the same profile file; missing, mixed, spline and unsupported profiles
remain inspectable but do not supply cloth settings. Changing the part/variant
or source restores the previous manual values, even with the section collapsed.

The host projects raw gravity, damping, stretch/bend, iteration count, vertex alpha and
guide rotation flags separately from their preview values. Stiffness uses the recovered
float32 conversion, initialized global constants and CPU half packing; gravity/damping
also pass through that packer. Odd authored iteration counts round upward. Unsupported
gravity/damping/iteration ranges or missing values disable the preset instead of being
clamped or inferred from the profile name. Rotation still requires verified orientation
neighbors. The preset uses the existing controlled clock, substeps, unit masses and
constraint schedule.

Automatic weighting, other profile fields, runtime LOD/activation and the active game
variant are not reproduced. This control does not modify profile XML, PAC output, drafts
or mesh history. Exact source bytes and hashes remain on the host; compact
`physics_profiles` state contains provenance, assignments and supported scalar values
only.

Free Edit retains read-only source detection for eligible original PACs at LOD0 while
cloth/jiggle authoring remains disabled. `physics.parts` marks these rows with
`source_only`, reports current source-binding-layout eligibility separately in
`geometry_eligible`, and sets `output_supported` false with an `output_reason`.
The badge adds **(source)** and the evidence explains that edited physics is
unverified and OBJ does not retain game rig/physics data. Original descriptor
ownership keeps source counts and profile assignments attached to surviving
parts after structural deletion; unresolved ownership stays unknown. These
fields do not validate edited or in-game physics.

Focused Rust coverage: `cargo test --locked
-p cdmw_mesh_lab cloth_preview_tests::profiles`. Current cloth bytes use the saved rule
against original neutral source heights, matching PAC output after sculpting. The host
exposes these verified bytes for cloth parts even when every jiggle flag is disabled.
Preparation retains the previous usable frame until replacement succeeds and rejects
cancelled/stale results through the existing generation and geometry-revision checks.
Cloth integrates eight substeps per 60 Hz movement frame, with at most eight frames of
catch-up.

This bounded preview schedule keeps dense guide meshes from stretching excessively under
gravity. Damping and optional authored alpha are converted to preserve their decay/blend
over one movement frame. This is a controlled numerical choice, not a recovered game
dispatch rate. `cargo test --locked -p cdmw_mesh_lab cloth_preview_tests` checks those
actual headless controls and draw-only playback. These are synthetic nonvisual checks;
no packaged, visible or game parity is claimed.

### Authorized motion probes

For explicitly authorized local-asset checks, `CDMW_MOTION_PROBE_CASES` names a JSON
array of caller-owned authoring packages (`name`, `manifest`, `sha256`,
`cloth_available`; optional `rotate_guides`, `max_displacement` and `max_pair_ratio`).
`rotate_guides: true` enables the actual guide-rotation checkbox before playback.
`CDMW_MOTION_PROBE_REPORT` names the report output. Run the ignored
`headless_ui_tests::cloth_preview_tests::supplied_motion_packages_preserve_mesh_and_compare_decoded_playback`
test with `--exact --ignored --nocapture` to check actual package admission, controls,
native preparation and up/down/turning comparisons. It checks finite output,
zero-contribution vertices, rigid disabled motion and unchanged authored
geometry/payloads, and records CPU step time. `--release` measures optimized test code,
not a packaged helper or GPU frame rate.

The separate ignored
`headless_ui_tests::cloth_preview_tests::strain::supplied_guides_measure_constraint_strain`
test uses the same cases and `CDMW_CLOTH_STRAIN_REPORT` to compare one coarse step
against the current substep schedule on the supplied guide graph. Asset packages, source
hashes and generated reports remain outside Git. The ignored
`headless_ui_tests::cloth_preview_tests::strain::supplied_guides_measure_body_contact_response`
test uses the same cases and `CDMW_CLOTH_CONTACT_REPORT` to compare contacts off/on with
stationary anchors and up/down motion over 240 frames. It records peak guide
displacement and upward movement relative to the animated pose, without rendering or
modifying the source payloads.

### Focused jiggle checks

The focused check is `cargo test --locked -p cdmw_mesh jiggle_bones`. Its owned
synthetic vectors compare complete packed states and matrices with
`cdmw/modding/pac_jiggle_bones.py`, feeding the native result into subsequent frames.
Regenerate them from the repository root with the project Python and
`tools/rust_mesh_lab/crates/cdmw_mesh/src/jiggle_bones/generate_vectors.py`.
Calculations use f64 with f32 storage/seed rounding; these checks do not prove GPU
arithmetic or rendered/game parity. The integrated Jiggle pane now defaults to **Decoded
bones**, which requires a valid rig snapshot from the host. Its existing bounded loader
reads the owned, size/hash-checked `jiggle-rig.json` and prepares inverse-rest vertex
bindings.

Results carry a request generation and geometry revision; source changes/reset cancel
preparation, and failures preserve the previous usable frame. Playback has no file or
Python work. Eight preview-only solver parameters control linear/angular response,
damping and limits, starting at decoded initialization values. The preview
can use independent settings for each original bone ordinal through the
existing Jiggle region selector; the same eight controls edit either the selected
bone or the shared defaults. Regional preview overrides stay in memory and do not
enter PAC output, drafts or Undo/Redo. The separate contribution percentage uses
verified PAC palette slots, blends through final skin weights, and is retained in
replacement draft v15 when regional overrides exist. A repeatable 60 Hz
root-pose test supplies up/down, start/stop and turning motion. The default **Keep model
centred** view removes only the rigid test transform from draw positions and normals;
the solver retains the full motion. Freehand and guide cloth use the same display
option, including paused toggles.

Bone controls provide hover examples; decoded damping retains velocity, so
higher values mean less braking. Current/original/disabled comparisons change
contribution, not authored geometry. The **Approximate vertices** choice retains
`cdmw_mesh::jiggle::Simulation`. `cargo test --locked -p cdmw_mesh_lab jiggle` exercises
the native controls, loader, comparisons, cancellation, retained-frame failures and
unchanged authored mesh. Runtime activation, live profiles, game weather and full
guide-cloth collisions remain separate work. This is nonvisual source evidence, not
packaged/game proof.

## Build

From the repository root:

```powershell
.\scripts\build_rust_mesh_lab.ps1 -Release
```

Direct Cargo equivalent:

```powershell
Set-Location .\tools\rust_mesh_lab
cargo build --workspace --release
```

Rust 1.95.0 with the MSVC target is pinned in `rust-toolchain.toml`. Dependencies are locked by `Cargo.lock`.

## Launch

Launch the empty lab:

```powershell
.\scripts\run_rust_mesh_lab.ps1
```

Open an archive root:

```powershell
.\scripts\run_rust_mesh_lab.ps1 -ArchiveRoot "D:\Games\Crimson Desert"
```

Open an extracted mesh:

```powershell
.\scripts\run_rust_mesh_lab.ps1 -MeshPath "D:\Assets\example.pac"
```

The application shows the actual executable path before launch. It does not require administrator rights.

### CDMW-managed launch

CDMW starts integrated mode itself with a manifest it owns:

```text
cdmw_mesh_lab.exe --cdmw-session <manifest> --embedded-parent-hwnd <decimal>
```

`--cdmw-session` cannot be combined with standalone `--mesh` or
`--archive-root`. Preview consumers instead use `--cdmw-preview-session <manifest>` with the
`cdmw_rust_preview_package_v1` package and `cdmw_rust_preview_protocol_v1`.
The authoring manifest uses `cdmw_rust_mesh_authoring_package_v1`; the
window and CDMW then exchange bounded JSONL control messages under
`cdmw_rust_mesh_editor_protocol_v1`. Control messages use stdout and diagnostics
use stderr. Large geometry and state arrays stay in hash-checked files beneath
the owned session directory rather than being embedded in JSONL.

Full preview packages bind eligible RGB detail layers from the shared PAC graph
as source-resolution DDS in bind group 2. Group 0 and its 288-byte material uniform
remain compatible. The renderer requests 40 sampled textures when available;
other adapters and unsupported graphs use the CPU compositor. Each detail has
an affine UV transform, a dye and direct packed response. Colour-blend layers are
dyed as the game's Ver2 shader does: the texel is desaturated 80%, the sRGB dye is
overlaid in display space and mixed in by its alpha alone. Sequential overlays
keep a linear dye scaled by the map's mean luminance.
The layer sampler uses zero LOD bias. Technical masks use sequential overlays
with separate authored colour, normal and packed-response flags and opacity.
Colour-blend layers are not summed: colour and normal come from the layer with
the largest mask channel, and roughness and metal move from layer R to G to B by
mask channel times opacity, as in the game. Missing channels use base maps;
colour seeds are no longer drawn. Ver2 grime layers that state their ramp
(`grime_blend`) and detail mask ride in the same bind group: the detail mask and
a colour, normal and response map per channel. The layer with the largest mask
channel takes its grime where the detail mask's green passes the ramp, as the
game's G-buffer shader does, and its scratches (`scratch`, `scratch_tint`) where
the detail mask's red is set. Other grime is hidden unless the internal
`CDMW_PREVIEW_DRAW_GRIME=1` comparison switch is set. Both capture and window
recorders use this route. Every graph DDS is still hash-validated, even when
disabled grime does not require decoding or upload.

The package reader carries verified DDS digests into inspection and the GPU
cache. Unknown callers still hash their input. Resident Preview uploads at most
8 MiB per frame, stopping between resources after 2 ms, and leaves 1x1 defaults
bound until a texture is complete. Geometry is installed before those slices;
captures wait for the final textures and fail if their scene is superseded.
Old immutable textures remain alive during promotion so matching SHA-256 inputs
reuse GPU allocations. `texture_upload_report` records actual uploads, bytes and
slice timing for headless diagnostics. Synchronous capture and staged preview
share the same mip upload cursor; the ignored pixel comparison checks all mips
of RGBA8, BC1, BC5 and BC7, including a cancelled partial upload.

When all layer DDS are already prepared, native package preparation publishes
full quality directly. Promotion otherwise hard-links immutable verified direct
resources when supported, with a checked copy fallback. Per-file fsync and
atomic publication remain. A hidden dialog spare advertises
`dialog_prewarm_hold_v1`; `prewarm_hold_request` retains its idle device until
ordinary activation/deactivation or shutdown. It never shows its window.

For an authoring PAC material, CDMW uses the shared Archive Browser PAC/PAC_XML graph,
leased DDS cache, and material-combiner path to publish an sRGB base composite and
linear packed-surface composite for each Part with a proven layer graph; direct-only
Parts retain their authored DDS. Packed surface green is roughness and blue is
metalness; selector masks are compositor inputs, while proven normal and height DDS
files remain direct resources. Composite sizing is source-driven, excludes selector
masks, preserves aspect ratio, never upscales, and caps the longest side at 2048.

The integrated renderer consumes the full mip chain with a -2 LOD bias, trilinear
filtering, up to 16x anisotropy, and 4x MSAA when supported. Preparation is bounded and
cancellable; an unresolved material input retains usable direct DDS and never mutates
game archives or the leased preview package.

The leased package also retains its exact per-Part material category and
confidence. An authored PAC `_materialTexture` (normally `*_sp.dds`) outranks
the flattened selector-mask field (`*_m.dds`) for the packed surface slot.
Package-owned resources remain authoritative when an unused compatibility path
points at CDMW's separate decode cache; that external path is still rejected if
no validated packaged/resource alternative exists. Offline generated channels
are accepted only when the PAC compiler proves that the material owner was
conserved with no cross-owner or layer-as-base binding, and tiled skin detail
stays in the runtime mask/normal/material path rather than being baked into the
base normal.

### Control contract report

Parity automation can emit the integrated control contract without opening a
window:

```text
cdmw_mesh_lab.exe --control-contract-json <path>
```

The report uses `cdmw_rust_mesh_editor_control_contract_v2` and merges the
former compatibility and Rust-extension rows into one Rust-owned product
surface. Every enabled row must have a painted UI anchor and compiled dispatch
target; every disabled row must have a reason. Rust contract generation does
not resolve, launch, hash, or read a Vortice executable or report.

## Materials in CDMW previews

Textured and Game Outdoor rendering share a 2048-pixel key-light shadow map and a 12-tap
scene-depth ambient-occlusion pass in window and headless recorders. Shadows affect only
the key contribution, use base alpha for cutouts, and skip blended/glass casters. The
light camera fits visible material bounds, including editable transforms and isolated
captures. The current wgpu bias is constant 2 / slope 1.5, with a radius-scaled receiver
offset and 5x5 comparison sampling. Devices limited to 16 sampled textures retain
unshadowed rendering; 17 enables shadows and 32 supports shadows with GPU layers.
Ambient occlusion reconstructs world position and normals from per-sample depth,
supports orthographic projection, preserves destination alpha, and runs before soft
particles. Both controls default on and leave diagnostic modes unchanged. Icon captures
use transparent clear alpha, including the Dark preset. These are preview effects, not a
game-lighting validation.

The fourth preset, **Studio (fixed lights)**, keeps its key and two fill lights in
world space. It uses GGX/height-correlated Smith visibility, a hemisphere and glossy
environment lobe, normal-variance specular filtering, and a hue-preserving shoulder
curve. Ambient occlusion multiplies linear radiance before that curve: a second
layer of the shadow depth array stores camera depth, capped at 2048 pixels per side.
The 16-texture compatibility path retains approximate post-curve AO. Other presets
retain their existing rendering, and Neutral studio remains the default.

The fifth preset, **Game icon studio**, is tuned against the game's own item icons.
The game bakes those icons ahead of time and does not ship the rig that lit them, so
this is a studio of CDMW's own: five soft boxes placed around the camera and a lit
room with a light floor (`icon_studio.rs`). One description lights everything. A
reflection reads it blurred for the surface's roughness, the diffuse term reads its
irradiance, and the first box casts the shadow. The boxes are spherical Gaussians and
the room is linear in height, so the blur and the irradiance are closed forms that the
shader evaluates directly: there is no cube map to build, filter or cache. Radiance
then passes through one exposure and Hable's filmic curve. The lights turn with the
camera. It shares the fixed studio's depth-based ambient occlusion and material
inputs, and it is a look matched to icons, not the game's lighting.

The authoring Parts panel also exposes **Translucency (experimental)** for original
PAC parts and imported replacements. Apply/Restore send selected stable part IDs
to the host, which validates the material sidecar, preserves undo and drafts,
and publishes absorption changes using existing texture resources. Parts that are
already translucent start from their authored values. Glass shows only its nearest
layer and no glow, as in game; game refraction and lighting are not parity claims.

The integrated Hair section creates cards from scalp guides or binds explicitly
grouped existing hair. Rust owns grooming, background generation and transient
XPBD simulation; Python owns versioned drafts, DDS handoff and additional-choice
package validation. `hair_authoring_v1` is required by the host. Simulation does
not change export until **Use settled shape**; Finish waits for hair generation.
See [Hair creation](../../cdmw/ui/mesh_editor/README.md#hair-creation) and
[hair acceptance](../../docs/hair-authoring-feasibility.md). Game acceptance remains pending.

CDMW-imported glTF materials preserve OPAQUE, MASK and BLEND and scalar opacity.
Blended triangles render after opaque geometry, with depth testing and without
depth writes, sorted for each view and current placement. The same draw path serves
the window and offscreen captures. Imported metallic/roughness factors multiply
their maps and retain glTF defaults when maps are absent. The D3D12 pixel gate
checks overlapping layers, opaque occlusion, moved layers, zero opacity, cutout,
and mapped/unmapped factor semantics. This does not implement transmission,
refraction or the remaining archive-specific layered material composition.

## Effects in CDMW previews

Resident texture-package promotion waits for active camera and placement gestures
to finish. Correlated `package_load_progress` messages pause the host's replacement
deadline only while a prepared package waits for interaction, then restore the
normal deadline. A same-source refresh keeps the completed placement and editable
model matrix; an explicit reset, different source, or changed automatic fit uses
the new package's placement.

The resident effect overlay renders DDS sprites, interpolated flipbooks,
packed mask channels and bounded decoded mesh particles. It uses authored
velocity, damping, speed limits, independent size axes, colour and alpha curves.
Sprite alignment mode 0 retains authored XYZ rotation and the placement transform;
mode 1 remains camera-facing. Older descriptors without an alignment field retain
their camera-facing behavior. Other alignment modes keep the existing approximation.
The authored force range is acceleration, matching the game's standard
`GPUParticleUpdateCS`; particle mass affects external forces rather than dividing
that range. Both sprite and line previews preserve this distinction.
Particle camera/sprite bindings are separate from the mesh material bindings;
transparent particles share camera-depth order and a reusable upload buffer.
The synthetic D3D12 smoke gate asserts particle pixels, mask channels, frame
selection, transparency and triangle shape through the production draw path.

This is an approximate preview. Procedural spawn volumes use the placed origin
unless a spawn mesh was decoded; packed mask variants are selected
deterministically. Vector fields, collision, trails, game lighting, distortion
and full material composition are not reproduced. Missing mesh geometry uses
its sprite when available and reports the missing asset. Captures establish
renderer output, not in-game parity.

## User interface

Editable Mesh Editor numbers share direct entry, focused wheel/arrow adjustment,
and a per-control **⋮** increment menu with presets and custom steps, which a right
click opens for the numbers inside the top menus' buttons. Sliders
and number dragging respect that step without rounding idle or typed values.
Every slider track spans its panel below the number, menu and label, keeping
alignment and theme styling consistent across material and physics controls.
Integer counts retain whole steps. See the
[Mesh Editor numeric controls](../../cdmw/ui/mesh_editor/README.md#precise-numeric-controls).

### Managed localization

In CDMW-managed mode, Rust controls use the selected app language. The host sends
the native catalog at launch and with live theme/language updates. Labels,
tooltips, dialogs and formatted statuses translate without changing command IDs
or editable values. Installed Windows fonts provide CJK glyph coverage.
Standalone sessions default to English. Preview localization acknowledgements
are separate from editor UI translation.

### Standalone layout

The interface described below is the standalone Rust Mesh Lab layout. In CDMW-managed
mode the executable instead presents the Mesh Editor session bar, left tool rail, camera
strip, top bar menus, Parts, Geometry Layers, Action History, Morph & Refit, and
output-policy controls supplied by the integrated control contract. Vertex Parameters is
the Inspector's **Vertex** tab.

It reads host-authoritative positions, UV0, normals and eligible skeletal weights
without changing the active viewport tool. Vertex Parameters stages edits for a single atomic Apply, with read-only
cloth/tangents and explicit unsupported-channel labels. Its additive
`vertex_parameters_v1` capability uses correlated `vertex_inspect` replies without
normal state/document publication and a `vertex_edit` command through the prepared-mesh
commit path. Selection changes debounce and cancel obsolete queries; pages contain at
most 128 rows.

Queries run only while the page is open, and layout changes preserve its staged inputs
and section state. Multiple tool windows stay open during viewport editing; each window
can move, close, or pin independently. See the [Vertex Parameters
workflow](../../cdmw/ui/mesh_editor/README.md#vertex-parameters).

### Panel persistence

The embedded editor restores the Tools, Inspector and pinned-panel widths from
`theme.layout`. Its `layout_changed` event carries only presentation geometry,
the current protocol, session ID and process generation; CDMW saves it in the
existing user CFG without starting an authoring request. Floating tool positions
use the same route. New Item's `split`, `resize_column` and `resize_dialog`
actions save through the retained workflow; snapshots supply saved proportions
and dialog rectangles independently of transient control IDs.

### Morph and Refit

Morph & Refit can load body and armor from the archive catalogue, assign their roles,
and preview an initial **Fit all enabled garments** without a shape slider. The host's native Surface
solver preserves layers and limits sleeve/cuff distortion, with a 90-second command
budget for large fits. Inspect complex trim before Bake. Exact archive refits preserve
source topology and rebuild each loaded asset separately. See the [Mesh Editor
workflow](../../cdmw/ui/mesh_editor/README.md#morph--refit-workflow) for the current
product controls and output limits.

The active controls in `cdmw_ui/morph_authoring.rs` add captured body targets,
per-slider outfit corrections, selected-vertex influence, garment-specific body
regions and portable fitting setups. Rigid component mode uses the host's connected
piece transform. All geometry and file operations dispatch through the existing
typed host command path. Large sparse target, correction and mask arrays remain in
the host; state messages contain metadata and counts.

Pending target/correction workflows gate unrelated Morph & Refit commands and
Finish. Compatible sculpt candidates and imported edited packages preserve native
runtime snapshots and authoring metadata across geometry replacement. External
pending targets require retained source mapping; incompatible replacements fail
before publication. New real headless interaction cases live in
`src/headless_ui_tests/morph_authoring.rs`.

The Fit tab's collapsed **Port & build options (Experimental)** section
(`cdmw_ui/morph_refit_extensions.rs`) edits copies of CDMW's records and sends
`refit_port_outfit`, `refit_jiggle_transfer`, `refit_body_hiding` and `refit_batch` as
typed host commands; the settings, the queue and the windows (Port Outfit, the archive
picker) stay in CDMW. State arrives as `morph_refit_extensions`, drawn only with one body and
bound garments, and the helper decodes `refit_batch` host events
(`host_refit_batch_v1`). A jiggle transfer is previewed from the outfit as fitted
(LOD 0): Jiggle > **Show jiggle regions** and **Jiggle motion preview** read
`state["jiggle"]["refit_transfer"]` while Morph & Refit blocks the PAC jiggle editor, with
vertex motion only and a stale flag after the next mesh change. Commands never move the
mesh. Controls are listed in `control_contract.rs` (`refit.*` rows); the interaction cases
are `src/headless_ui_tests/refit_extensions.rs`.

The session bar holds the Select, Mesh, UV, View, Blender and Output menus
(`src/cdmw_ui/top_menus.rs`, drawn with the cards, headings and rows in
`src/cdmw_ui/menu_layout.rs`), the left rail groups Selection, Transform, Sculpt, Physics,
Rig, and Morph & Refit tools, and the right panel keeps Parts above the Material, Vertex,
Layers, History and Paint tabs (`src/cdmw_ui/inspector.rs`). CDMW supplies its semantic palette, light/dark variant, UI and data
font sizes, scale, and density before reveal and on live appearance changes, so embedded
egui controls do not inherit an unrelated operating-system theme. Selected controls use
the strong-text foreground on the muted accent surface. Disabled controls retain
readable text alongside their distinct fill and border.

The optional `integrated_theme_button_readability_for_supplied_palettes` test reads
current palettes exported from CDMW's theme registry through `CDMW_THEME_PALETTES_FILE`
and writes `CDMW_THEME_READABILITY_REPORT`. It checks paint data without maintaining a
second palette list or opening a desktop window. Rust-native Select, Move, Rotate,
Scale, Grab, Smooth, Inflate, and Pinch remain local; numeric translation, rotation, and
per-axis/uniform scale steps commit through the same local history. Inflate's signed
strength inflates above zero and deflates below zero.

Grab, Smooth, Inflate, and Pinch expose Off/X/Y/Z object-space symmetry within each
Part; an explicit selection clips both sides, mirror-plane vertices apply once, and
unmatched vertices remain untouched. Face and edge Extrude send an explicit world-X, Y,
or Z offset. Cleanup/repair and mirror, normals/tangents, UV0, bone selection and skin
weights, parameterized topology, Geometry Layers, and Morph & Refit route as typed
commands through the disposable shadow `MeshService`. Geometry Layer visibility removes
hidden Parts from both rendering and viewport picking while the base layer remains
visible.

A Bones overlay is available only when the host supplies a complete, bounded, acyclic
linked hierarchy, and Rig & Skin Weights shows a bounded selected-vertex
influence/value/total readout. Weight adjustment and normalization require explicit
Vertex targets; source transfer accepts explicit vertices or Parts. All three are
enabled only for Exact PAC LOD 0 with a resolved PAB palette, unchanged topology/source
mapping, and the proven 40-byte, six-slot `pac_slot_u10x6` record. PAM, PAMLOD, Free
Edit OBJ, unresolved palettes, generated vertices, and protected extra-influence lanes
remain disabled with the owning reason.

Refit controls hydrate the selected bound garment's saved settings, and successful no-op
or diagnostic host results remain visible in the status. CDMW resolves the matching PAB
automatically from the archive/package context; the Rust window deliberately has no
manual PAB attachment control. Morph profile creation exposes rule, axis, amount,
feather, falloff, and mirror inputs, while each active slider shows its saved range and
label.

Cleanup and layer creation explain that their topology-changing actions require Free
Edit; **Copy Selection** followed by **Paste New Layer** creates an editable layer from
the current mesh-element or Part selection.

### Bind transforms

The fixed PAB decoder retains both global and local bind/inverse-bind pairs.
Local matrices use the row-vector relation `local * parent_global = global`;
they are distinct stored transforms and participate in the rig fingerprint.
Older serialized skeletons may lack the local pair, represented by `None`.
See [PAB bind transforms](../../cdmw/modding/README.md#pab-bind-transforms)
for the source evidence and limits of the decoded layout.

### Resolved material inputs

Integrated mode consumes CDMW's already-resolved base, normal, material, height,
emissive, and typed material-input DDS files from the isolated session package. Every
resource is copied beneath the owned session root with a bounded size, SHA-256, DDS
role, per-LOD material ownership, and strict relative path; the same bindings are
restored after every accepted shadow revision, remapped only when the owning Part
remains uniquely identifiable.

CDMW also transports the canonical per-material presentation category, confidence,
normal-Y policy, and bounded roughness, metalness, specular, emissive, height, alpha,
and hair factors already resolved by the shared Archive Preview material graph. Missing,
ambiguous, or unavailable inputs leave **Solid (Textured)** disabled with the exact
reason and use an honest neutral opaque surface rather than a normal-colour
approximation. The integrated Blender-lite boundary does not yet include Bevel/chamfer,
UV1 or a 2D UV workspace, a true weight-paint heatmap/brush, normal-direction extrusion,
or full layered/dye material composition.

The Bones overlay is hierarchy inspection rather than posed or skinned-deformation
preview, and the selected-weight display is numeric rather than weight paint. The CDMW
authoring package and Finish path still preserve protected source channels.

### Native material packages and rendering

The integrated viewport first reuses Archive Browser's resolved native material package
for the same mesh identity. The resolver transfers its material model, exact package
path, and lease atomically so an older geometry-only package cannot silently replace the
texture owner. CDMW leases that context into the shadow session and copies only bounded,
SHA-256-checked DDS resources beneath the owned root.

If the package or a required relationship is unavailable, **Solid (Textured)** keeps its
explicit reason and the mesh remains editable with the neutral opaque surface; there is
no silent texture or normal-colour substitute. Solid and material triangles render
two-sided so intentional interior shells or inconsistent source winding remain visible,
while the same pass still tests and writes depth so the nearest surface occludes the far
side instead of becoming see-through. Character and ordinary meshes start from the same
corrected Front orientation as the **Front** button; **Back** uses the opposite side.

Strongly Z-elongated integrated assets such as swords instead start from a side
three-quarter view, keeping the complete weapon centered and readable without changing
the named camera-button directions or the standalone Lab camera. The swapchain prefers
an sRGB target, the shader keeps texture and lighting math linear until presentation,
and the studio key/fill follows the current camera. Neutral Studio uses an oblique key
and bounded fill, preserving normal-map and height-map relief instead of mixing a flat
albedo contribution into shadows.

This also applies to stone monsters whose material category is inferred as skin. Base
Color, Showcase and Game Outdoor retain their existing presentation. The focused
synthetic D3D12 relief regression in `docs/test-matrix.md` checks opposing normal
slopes, readable shadows and identical unlit albedo; it does not establish game lighting
or complete Lite parity. Canonically synthesized base-colour PNGs are explicitly treated
as sRGB source bytes when CDMW encodes the owned BC7-sRGB session resource, preventing a
second transfer curve from washing midtones toward white; direct DDS resources retain
their existing path.

Back-facing shells flip their lighting normal, and AO uses the same restrained preview
strength instead of multiplying the complete ambient term, and a bounded workbench tone
curve prevents either crushed shadows or a flat global brightness boost. Source
roughness and metalness maps remain authoritative. High-confidence metal adds only a
camera-relative studio-card reflection profile to its specular/environment response so
pale steel retains readable dark and light bands without globally changing base colour
or the leather, cloth, skin, wood, and generic paths.

When those maps are absent, the transported category supplies a conservative metal,
leather, cloth, skin, hair, glass, gem, stone, eye, tooth, wood, or generic response;
category feedback is reduced when authored roughness is present so mapped weapon
materials retain their existing detail. The windowed renderer selects 4x MSAA only when
both the surface format and depth target support it, otherwise it uses 1x.

Textures use linear minification, magnification, and mip filtering with 16x anisotropy
when supported and 1x when not. **Solid + Wire** uses the exact scene depth test without
writing depth or moving edges toward the camera, keeping rear edges behind the surface
instead of painting a permanent grid-like overlay. Only explicit **X-Ray** uses the
no-depth wire pipeline. Integrated wire and vertex colour controls update those GPU
overlays directly.

Normals are short, sampled cyan direction guides with a dense-mesh cap rather than one
full-length spike per vertex, and **UV Checker** is available from the UV menu to make
coordinate changes perceptible.

### Resident mesh updates

GPU mesh state remains resident between edits. A same-topology geometry revision
refreshes existing vertex buffers in place; a topology generation, index layout,
material range, or buffer-length change replaces the buffers. Raw gesture input, UI
changes, loading, CDMW messages, and resize request redraws on demand, while an open but
stationary gesture does not force a continuous repaint loop.

Optional **Persistent edit colours** compare current positions with the loaded
topology's reference and accumulate displacement magnitude across later edit gestures:
green marks a small change, yellow a medium change, and red a large change. Turning the
option off only hides the preview, so turning it back on restores the accumulated
colours. The reference resets to the current mesh after a topology change or LOD switch.
The colour data is not part of the authoring transaction, materials, textures, or saved
game/mod output.

Source/unit and offscreen GPU checks cover these contracts; they do not establish
visible Windows usability or licensed game-asset appearance.

### Finish and validation

Integrated mode does not write a mod directly from the Rust window. **Finish
Edit Mesh** returns the accepted revision to CDMW, where **Run validation** must
pass. **Build Mod** can then create DMM/CDUMM loose output or a
DMM archive group. Those package outputs are revision-pinned and atomically
staged. **Install as Overlay** instead enters the existing confirmed
backup/rollback flow. Source PAMT/PAZ files remain unchanged.

### Standalone panels

- **Archive / Assets** opens an archive root or extracted mesh, searches virtual paths
  off the UI thread, and virtualizes the displayed rows.
- **Viewport** uses `wgpu` with Direct3D 12 on Windows, an aspect-aware shared camera
  matrix, and a depth target. Persistent GPU line buffers provide optional cyan vertex
  normals, an always-readable amber mesh-bounds box, and a blue x-ray Bones hierarchy
  when a supported PAB companion resolves. For direct files it checks an adjacent or
  `modelproperty` same-stem material sidecar; for archive files it derives the same
  family path and resolves it through the asset index. Exact same-stem PAB paths outrank
  the current proven character-family names; more than one family candidate selects
  nothing.

  Archive DDS payloads pass through the bounded Stored/LZ4/Partial/Sparse decoder before
  DDS metadata validation and upload. Explicit sidecar parameters outrank decoded-name
  fallback. Each triangle retains its material owner, noncontiguous faces are batched by
  owner, and distinct supported 2D DDS files bind only to the matching submesh ranges
  for the active LOD.

  The explicitly labelled approximate shader samples base color, reconstructs
  tangent-space normal Z, reads `_materialTexture` G as roughness and B as metalness,
  lets separate roughness and metalness R channels override only those packed values,
  applies occlusion R to its ambient terms, and multiplies bound emissive texture data
  by a uniquely resolved explicit hex emissive color and finite 0–32 intensity when
  present. Linear Specular has its own RGB reflectance slot.

  Legacy Glossiness/Smoothness has a separate red-channel slot and supplies `roughness =
  1 - glossiness` only when packed material, separate Roughness, and packed skin
  response have not already supplied roughness, so Specular and Glossiness can coexist
  without overwriting each other. Explicit roughness factors nudge rather than flatten
  source-map variation, metalness factors may raise the metal response, and specular
  factors follow the same material-category boundary. An authoritative linear Opacity
  texture supplies approximate red-channel coverage when an explicit
  `AlphaTest`/`AlphaClip`/`AlphaCutout`/`Cutout` family parameter is enabled; otherwise
  base-color alpha supplies coverage.

  The current production-preview threshold for an explicit alpha-test material is 0.08.
  Binding the same Opacity texture to an opaque material has no render effect, and true
  blend transparency remains unimplemented. Only an explicitly declared `_heightTexture`
  may bind the global linear Height slot: wrinkle, detail, parallax, and layer
  displacement references remain preserved but unbound until their owning semantics are
  native.

  Height R perturbs the fragment normal from neighboring UV samples and slightly adjusts
  roughness around neutral 0.5; `_screenSpaceDisplacementScale`,
  `_detailScreenSpaceDisplacementScale`, or `_heightIntensity` supplies a unique 0–1
  strength, otherwise the current production-preview default is 0.025. A declared zero
  produces no pixel change. This does not move vertices or claim true displacement.
  Linear Flow textures preserve `_flowTexture`, SSDM, or direction provenance, but only
  `SkinnedMeshHair`, `SkinnedMeshFur`, and `AnimalHair` owners activate the two-channel
  strand direction.

  Qualified owners replace the round direct highlight with shifted primary and secondary
  strand bands; non-hair owners remain pixel-identical even when the Flow relationship
  is loaded. Exact `_colorBlendingMaskTexture` and `_detailMaskTexture` references bind
  as a separate linear Layer Mask role; the diagnostic samples production-selected R and
  B respectively, while the lit material remains unchanged because the actual selected
  color/detail layers are not yet composed. Float and packed Byte4 values follow the
  current native parameter-name families, clamp to 0–1, retain authored-zero presence,
  and bind by material owner on every LOD.

  Missing, duplicate, ambiguous, unmatched, or same-preview-slot conflicting
  relationships keep only the affected roles on defaults; conflicting factor values
  leave only that factor unbound. Blended alpha, actual layered/dye composition,
  non-global displacement, and remaining scalar/vector parameters are preserved and
  reported but not sampled. Role-aware upload maps base/emissive data to sRGB and
  technical data, including Flow and Layer Mask, to linear even when a DDS header
  disagrees. It does not claim exact game-shader, layered-material, general
  scalar/vector, true-displacement, transparency, or PAC skinning parity.
- **Inspector** reports format, editable/declared LOD counts, parser, warnings, archive
  flags, entry sizes, the archive decode method (Stored, Partial raw, Partial DDS,
  Sparse DDS, or LZ4), and every loaded material texture's role, requested reference,
  sidecar parameter/path, resolution method, owning material ranges by LOD, format,
  color space, and mip count. It also reports prepared emissive,
  roughness/metalness/specular/height-scale, alpha-cutout, hair Flow gating, and
  layer-mask channel factors and provides a collapsed list of all preserved typed or
  unknown parameters with original tag, name, raw value, attributes, wrapper/material
  owner, explicit/incomplete confidence, LOD ownership, and sampled-versus-unbound
  status.

  When a supported PAB resolves, the Inspector reports its path, resolution/decode
  provenance, fixed-layout parser, bone/root/depth/segment/tail counts, and a collapsed
  hierarchy with index, name/hash, parent, and bind position. This is read-only
  hierarchy context; PAC palette, weights, rigid binding, PABC, and morph application
  remain unresolved. **Editable LOD** switches between worker-prepared LODs while
  preserving each LOD's geometry, selection, and Undo/Redo history; texture and factor
  ownership are remapped by submesh name for that LOD, and the active counts follow the
  edited mesh rather than summing every source LOD.

  The existing 512 MiB history budget is divided across the loaded LOD sessions.
- **Selection** routes Click, Brush, Rectangle, and Lasso gestures through the same
  revision-stamped projection for Vertex, Edge, and Face domains. **Visible**
  depth-tests candidates against a projected-triangle BVH while **X-Ray** includes
  occluded candidates; both use a persistent 32-pixel screen grid so local queries
  inspect bounded cells instead of rescanning every projected element. Replace, Add,
  Subtract, and Toggle apply once to the complete gesture, including fast drags retained
  by the bounded raw-input queue; pathological long lassos are deterministically
  compacted while preserving the press and release points.

  Type-specific Select All, Linked, Grow, Shrink, Invert, and Clear are deterministic
  selection-only commands: Linked follows vertex, shared-vertex edge, or shared-edge
  face adjacency from the current active-domain seeds without crossing into disconnected
  islands; Grow adds one ring; Shrink removes elements adjacent to an unselected
  neighbor; and Invert complements only the active domain. Each actual change creates
  one Undo entry without changing geometry, while a repeated no-op creates none. Dense
  face selections keep their translucent fill but stop outlining every triangle after
  128 faces, avoiding radiating overlay clutter.
- **Interactive Edit / Sculpt** provides Move, Rotate, and Scale gizmos plus Grab,
  Smooth, Inflate, and Pinch brushes. Every brush uses the same visible surface
  footprint and the current Smooth, Linear, or Constant screen-space falloff,
  intersected with the explicit selection when one exists. Grab captures its initial
  footprint and weights for the whole drag; Smooth, Inflate, and Pinch resample the
  weighted surface footprint as the stroke moves. Smooth can apply 1–8 deterministic
  passes per pointer sample.

  Pinch uses the pointer as its center on a camera-facing plane through the affected
  vertices' mean depth, so even one eligible vertex moves toward the visible brush. Each
  drag previews locally, mouse release commits one undo entry, and Esc, resize, or focus
  loss rolls the gesture back.

  **Bend** uses two handles: select the whole rope Part or island, click **1** to
  anchor it, then drag **2** farther along it. Cross-sections rotate without scaling
  and the centreline keeps its arc length, so the endpoint may stop short of the
  cursor. Only the selected connected component of the anchored Part moves, including
  its exact coincident seams. Include the back side when selecting vertices. The
  fixed side stays in place; Reset anchor chooses another fixed point. Release adds
  one history entry, while Esc, resize and focus loss restore the stroke baseline.
  Tight bends are limited; sparse geometry and collisions remain limitations.

  Viewport geometry gestures submit sparse changed-vertex attributes rather than
  cloning and serializing the complete document and graph on release. The host retains
  the same identity/revision, payload, topology and prepared-commit validation.

  Position edits leave every out-of-scope position exact and recompute normals only for
  the affected one-ring; face deletion, face midpoint subdivision, selected-edge
  midpoint subdivision, face duplication, face extrusion, and individual-face inset
  validate a private working draft before replacing the live mesh and preserve every
  surviving source vertex's decoded position and normal. Face subdivision and
  duplication select their generated faces; edge subdivision selects both generated
  child edges.

  Multi-face duplication shares one isolated clone per selected source vertex so the
  copied patch keeps its internal adjacency. **Duplicate as New Part** additionally
  assigns the copy to the next free submesh while retaining every face's material, UVs,
  and normals, allowing the selected copy to move without changing pre-existing
  vertices. **Extrude** moves one shared cap clone per selected source vertex by the
  positive **Extrude distance** along its normalized source normal, adds two triangles
  only for each selected-region boundary edge, retains the source
  owner/material/UV/normal attributes, omits walls between selected neighbors, and
  selects only the cap for further transforms.

  Side-wall UVs inherit their endpoint values. **Inset Individual** keeps each selected
  triangle's original boundary, interpolates three generated cap vertices and their UVs
  toward that face's centroid by the strict 0–1 **Inset amount**, fills the gap with six
  same-owner ring triangles, and selects only the caps. Multiple selected faces receive
  separate caps and do not share generated vertices; this deliberately does not claim
  region inset or automatic UV unwrapping. Undo and Redo remain one-shot commands.
  Disabled controls state why they are unavailable, and the Inspector scrolls
  independently after a shorter-window resize.
- **Export Neutral OBJ…** asks for a parent folder, refuses the selected game/archive
  root, stages and reparses the active LOD's edited mesh on the worker, verifies its
  structural fingerprint, then publishes a new `cdmw-rust-mesh-export` directory
  atomically. Existing output is never replaced and source textures are not embedded.

### Viewport controls

- Hold **RMB** and drag to orbit.
- Hold **MMB** and drag to pan.
- Use the **mouse wheel** to zoom.
- Press **F** (or numpad period) to frame the selection, or the complete mesh when nothing
  is selected. In the CDMW Mesh Editor every key is a rebindable shortcut; see
  `cdmw/ui/mesh_editor/README.md#keyboard-shortcuts` for the defaults.
- Use **Frame All**, **Frame Selected**, or Front/Back/Left/Right/Top/Bottom for exact camera placement.
- Use **Editable LOD** to inspect and edit another proven LOD without losing the
  previous LOD's changes. Switching keeps the camera and cancels any unfinished gesture
  before parking that LOD's session. PAC levels use only the proven section 4→LOD0
  through section 1→LOD3 mapping; no PAC/PAM/PAMLOD writeback is implied.
- Choose Textured, Game Outdoor, Base Color, Normal Map, UV Checker, Base Alpha, Part
  ID, Material Response, Layer Mask, Solid Faces, Solid + Wire, Wireframe, Vertices,
  Wire + Vertices, or X-Ray from **Preview mode**, then independently toggle
  **Normals**, **Bounds**, and **Bones**. Game Outdoor compares the same material under
  the production preview's approximate warm-direct/cool-ambient preset; it is not
  game-shader parity. Part ID gives every material-owner draw range a stable diagnostic
  color even when no texture is bound.

  Layer Mask shows `_colorBlendingMaskTexture` R or `_detailMaskTexture` B in grayscale
  and does not pretend to compose the selected dye/detail layers. Bones draws decoded
  parent-child bind segments through the surface and remains disabled with an exact
  reason when no supported hierarchy is available; it does not skin or pose the PAC.
- Choose Click, Brush, Rectangle, or Lasso, then drag in the viewport. Use **All
  Vertices**, **All Edges**, or **All Faces** for a complete domain; **Linked** expands
  the current seeds through only their connected island; and **Grow**, **Shrink**, or
  **Invert** make other topology-aware selection changes. Brush radius,
  Smooth/Inflate/Pinch strength, Smooth/Linear/Constant falloff, 1–8 Smooth passes,
  positive face **Extrude distance**, and strict fractional **Inset amount** are
  adjustable in the inspector; Grab follows pointer travel directly and therefore has no
  separate strength control.
- **Visible** is the default and rejects candidates behind the nearest projected
  triangle at their representative point; choose **X-Ray** to include occluded
  candidates. Sculpt brushes always use the visible-only route so a surface stroke does
  not also modify the back side.
- Select Move, Rotate, or Scale and drag the visible axis/ring/center gizmo. Select
  Grab, Smooth, Inflate, or Pinch and drag over eligible vertices.
- Press **Esc** to cancel an active selection or edit gesture. In the Mesh Editor, Shift
  while selecting adds (a click toggles) and Ctrl subtracts, whatever the Operation choice.
- The inspector reports the last and rolling 256-sample p95 CPU selection/edit time.
  Selection also reports how many indexed candidates were inspected out of the complete
  projected element count; these are CPU callback measurements, not frame time or GPU
  latency.

### Selection highlights and visible picking

Face and Part highlights are filled triangles in the GPU depth buffer. Large selections
keep the same fill instead of changing to dots; occluded portions stay hidden unless
X-Ray selection or display is enabled. Brush strokes cover the path between retained
pointer samples and toggle each element only once per stroke. Camera navigation reuses
selection geometry and counts without rebuilding the CPU picking index every frame.

Visible selection is CPU-local and nonblocking with respect to GPU readback: each
candidate queries a bounded projected-triangle BVH and compares interpolated depth. It
uses the current point-based vertex/edge/face selection representatives and double-sided
triangle occlusion; a pixel-ID selection pass and full region/triangle overlap semantics
are not implemented.

## Asset probe

The pure-Rust probe can inspect an index, decode a mesh into a neutral binary package,
inspect DDS metadata, and compare two neutral manifests:

```powershell
Set-Location .\tools\rust_mesh_lab
cargo run --release -p cdmw_asset_probe -- inventory "D:\Game\pack\archive.pamt"
cargo run --release -p cdmw_asset_probe -- decode-mesh "D:\Assets\example.pam" "$env:TEMP\cdmw-rust-oracle"
cargo run --release -p cdmw_asset_probe -- headless-mesh "D:\Assets\example.pac"
cargo run --release -p cdmw_asset_probe -- inspect-texture "D:\Assets\example.dds"
cargo run --release -p cdmw_asset_probe -- compare expected\manifest.json actual\manifest.json
```

Neutral packages keep numeric arrays in binary files, include typed descriptors and
SHA-256 hashes, and never require absolute source paths in the manifest.

### Headless mesh editing

`headless-mesh` decodes the supplied file read-only, then runs Move, Grab, Smooth,
Inflate, Pinch, face Delete, face Subdivide, selected-edge Subdivide, face Duplicate,
Duplicate as New Part, face Extrude, and individual-face Inset on fresh working meshes
for every decoded LOD. Every scenario names its `lod_level`, must make the intended
change, preserve positions and normals outside the operation's permitted scope, create
one history entry, pass mesh invariants, restore the exact baseline through Undo, and
reproduce the exact edited fingerprint through Redo. Top-level vertex/face counts retain
the first decoded LOD's counts. Its JSON timings measure CPU decode/edit/history work;
they are not pointer-latency, frame-rate, or visual-parity measurements.

## Cache and evidence

No persistent decoded-asset cache is published yet. Build output stays under
`tools/rust_mesh_lab/target/` and is ignored. Oracle output is written only to a
destination explicitly selected by the caller and refuses to replace an existing
package.

Use a system temporary directory for private evidence. Do not place game assets, decoded
buffers, screenshots, or private path lists in the repository.

### Offscreen capture

An already-created CDMW session can be rendered through the same package loader,
material bindings, startup camera, and D3D12 draw path without opening a window:

```powershell
.\target\release\cdmw_mesh_lab.exe --capture-cdmw-session "$env:TEMP\session\manifest.json" --capture-output "$env:TEMP\rust-mesh-capture\mesh-textured.bmp" --capture-report-json "$env:TEMP\rust-mesh-capture\report.json"
```

Single captures also accept `--capture-size 256` for square thumbnails (64–2048 pixels;
the default remains 1024). This applies to both authoring and preview-session captures,
retaining the same camera, material inputs and capture validation. Audit batches keep
their existing dimensions. Body & Face Finder requests 256px directly.

The command also writes sibling Base Color and Part ID BMPs. All outputs must be
distinct, outside the canonical session directory, and are staged before atomic
publication. This is diagnostic evidence only; it does not mutate the session or
replace visible Windows or in-game validation.

## Validation

```powershell
.\scripts\codex_check.ps1 -Area rust-mesh-lab-unit
.\scripts\codex_check.ps1 -Area rust-mesh-lab-gpu
.\scripts\codex_check.ps1 -Area rust-mesh-lab-stress
```

The unit gate runs formatting, Clippy with warnings denied, workspace tests, and a
Release workspace build.

Its no-window UI fixture discovers coordinates from egui's clipped draw output, then
uses the real painted controls plus the live bounded raw-pointer route for menus, all
fifteen preview modes and camera settings, LOD switching, PAB hierarchy/Bones state,
texture and material-parameter provenance, pointer and topology-aware selection, all
seven standalone transform/sculpt tools, all seven topology actions (face Delete, face
Subdivide, selected-edge Subdivide, face Duplicate, Duplicate as New Part, face Extrude,
and Inset Individual), history, high-DPI navigation, resize, and cancellation.

The GPU gate creates no window: it requires a D3D12 adapter, uploads sixteen synthetic
DDS files through the windowed renderer's live helper, composes thirteen sampled roles
across two independently based material ranges, reuses the mesh draw path for all
fifteen preview modes plus Normals, Bounds, Bones, and authored-colour effect guides,
renders wide, tall, and 4:3 targets, checks `wgpu` validation scopes, and reads back
unresolved, base-only, one-extra-role, metallic and dielectric Specular-map, metallic
and dielectric Glossiness-map, opaque and cutout Opacity-map, active and explicit-zero
Height-map, inactive non-hair and active hair Flow-map, layer-mask fallback/R/B-channel,
overlay-free Part ID and Game Outdoor, Bones off/on, effect guides off/on,
emissive-factor, roughness-factor, metalness-factor, metalness-plus-specular-factor,
fully composed, Base Color round-trip, and curved generic/metal/leather/cloth/skin/glass
material-proof frames during an 84-frame pass.

The material proof can be retained as a 3x2 BMP without creating a window. Its
additional reversed-winding Solid probe must retain non-background lit pixels, proving
the two-sided triangle path is neither culled nor black while remaining depth-writing.
It fails unless geometry is visible; the Bones and authored-colour effect comparisons
change pixels; base color, normal, packed material, separate roughness, separate
metalness, occlusion, emissive, Specular, Glossiness, cutout Opacity, Height, qualified
hair Flow, and Layer Mask each change rendered pixels independently where applicable;

Specular changes RGB reflectance independently, while Glossiness changes dielectric
roughness through its own slot and unit coverage requires explicit or packed roughness
to outrank it; the Opacity comparison removes visible pixels only when cutout is enabled
and leaves the opaque frame byte-identical; the Height comparison changes pixels at
positive strength and exactly zero at explicit zero; the same Flow binding changes hair
pixels but leaves a non-hair frame byte-identical; the Layer Mask diagnostic differs
from fallback and its R/B selectors differ from each other;

Part ID renders both material-owner ranges as distinct colors even with no texture
binding; Game Outdoor differs from the same base material under standard Textured
lighting; Base Color preserves source sRGB texels through the GPU output path;
front-facing Textured luminance stays within the bounded readability ratio; every
fallback material category changes pixels; explicit emissive color/intensity changes
pixels again; and roughness, metalness, and specular factors each produce another
independent pixel difference.

The stress gate also creates no window and serially drives the real `LabApplication`
through 16,800 lasso gestures, 400 committed and 400 cancelled sculpt strokes, long and
5,000-sample high-rate strokes, tool/mode/resize/focus interruptions, and two
deterministic 1,000-gesture mixed sessions. It asserts mesh invariants, idle operators,
bounded pointer/latency queues, exact cancellation, and the configured total Undo/Redo
history budget.

These gates prove CPU/offscreen execution and control routing, not visible usability, OS
working-set stability, true displacement, all material-family coverage, PAC skinning, or
real-game appearance parity. `cargo deny`, `cargo audit`, and fuzzing are separate
optional gates when installed.

### Managed lifecycle checks

The CDMW-managed authoring lifecycle has separate focused Python tests for
shadow isolation, bounded payloads, exact output, typed cleanup/normals/UV and
rig-weight actions, Morph & Refit safety, atomic history restore, embedded HWND
ownership/lifecycle, and the merged Rust v2 control contract. See
[the Mesh Editor guide](../../cdmw/ui/mesh_editor/README.md); the standalone Rust gates above
do not prove an accepted CDMW Finish transaction.

## Troubleshooting

- **No D3D12 adapter:** update the display driver or run on a Windows device with
  Direct3D 12. The lab currently fails closed rather than silently switching the
  production proof class.
- **Mesh layout unsupported:** the parser did not find a locally proven layout. The
  source is not treated as decoded and remains unchanged.
- **Archive open fails:** select the archive package root containing `.pamt` indexes and
  numbered `.paz` files. `cdmods` is deliberately excluded.
- **No skin texture:** the supplied PAC may not contain texture names. Keep its
  `.pac_xml` material sidecar and referenced DDS files in their extracted virtual-path
  layout, or open the archive root. If no sidecar exists, an owner cannot match a
  decoded submesh, or different paths claim the same material range, the Inspector
  intentionally keeps that range on the approximation and explains why.
- **Partial or Sparse DDS fails:** supported 2D archive DDS entries reconstruct only
  when their validated header, dimensions, mip plan, declared sizes, and active byte
  limits agree. Partial DDS also requires the exact virtual path in the sibling
  `meta/0.pathc`; missing, ambiguous, truncated, oversized, array/cube, or otherwise
  unsupported data fails closed without changing either source file. Partial PAR and GPU
  fallback transcoding are not implemented.
- **Large archive search:** submit the query with **Search**. Filtering runs on the
  bounded worker and the UI shows at most 20,000 matching row identities while reporting
  the full match count.
