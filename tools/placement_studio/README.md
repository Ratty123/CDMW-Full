# Motion & Combat (experimental)

The `placement_studio` tab under **Make**, called **Motion & Combat** in CDMW (it was Placement &
Animations until 2026-11). It is also the standalone window `scripts/placement_studio.py`.
It joins the game's decoded animations to a resolved rig, so you can carry a weapon
somewhere else, replace its draws, retime hand-offs, edit clips, change how fast moves play,
read a move's combat events on a timeline and edit what the shipped charts store, and then
save everything as **one DMM loose mod** from Your mod. The game's archives are only read.

`WEAPON_CARRY.md` beside this file is the design note for the carry workflow. This README
covers what the combat work (2026-11) added and where everything is owned.

## Ownership

| Concern | Owner |
|---|---|
| Window, task list, tabs, top bar, view toolbar | `window.py`, `task_start.py`, `window_tasks.py`, `tab.py` (embedded wrapper and baseline bootstrap) |
| Carry & Fit, Armour, Replace draws, Timing | `window_carry.py`, `window_armour.py`, `window_timing.py`, `carry*.py`, `move_*.py` |
| Moves & Animation: shell, sub-tab switching & Now editing bar | `window_animation.py` |
| Moves & Animation > Moves (Playable sets, All 558 charts, Raw .paa clips) | `window_moves_browser.py`, `window_clips.py`, `clips.py` |
| Moves & Animation > Event inspector | `window_combat_inspector.py` |
| Moves & Animation > Set Speed | `window_speed.py`; the page itself is `cdmw/ui/speed_prefabs/workspace.py` |
| Combat Sequencer footer, chart playback, Duration Sync banner & Combat undo | `window_combat.py` |
| Combat timeline widget and its model | `combat_timeline.py`, `combat_tracks.py` (no Qt in the model) |
| Combo Graph | `combo_graph.py` (the model reads `decode_branch_graph`) |
| Moves & Animation > Animate (`ClipEdit`, Live Webcam Puppet, Video/Mocap import, Tune Motion cleanup, Advanced manual tools, Custom `.paa`) | `window_animation_editor.py`, `window_live_mocap.py`, `mocap_studio_dialog.py`, `mocap_import_dialog.py`, `animation.py`, `key_timeline.py`, `cdmw/services/mocap_models.py`, `cdmw/services/mocap_tracker.py`, `cdmw/workers/mocap_worker.py`, `cdmw/modding/mesh_native_fbx_motion.py`, `tools/paa_motion/{bvh,rig_slots,retarget,fit,ik_limits,facial,motion_pack,mocap_cleanup}.py` (`LiveLandmarkRetargeter`, `BodyFitSolver`) |
| 3D viewport & direct bone Rotate/Move gizmo | `viewport.py`, `gizmo.py` |
| Advanced pages (rig and charts), Blend spaces page | `window_rig_tabs.py`, `window_rig_behaviour.py`, `window_tasks.py`, `window_blend.py` |
| `.motionblending` model and in-place writer | `motionblending.py` (`decode`, `blend_fields`, `apply_blend_edits`) |
| Services the host hands in (chart reader, draft, sound cues, names, chart catalogue) | `motion_services.py` (`MotionServices`); embedded, the Archive Browser supplies them |
| Your mod page, plain-words change list, save decisions | `window_save.py`, `save_mod.py` |
| Isolated operation replay and loose-mod writer (`file_transforms`) | `packaging.py` |
| `.paac` reader, typed fields, edits, structural edits, branch graph | `cdmw/core/action_chart_binary.py` |
| Chart edit facade for the editors | `cdmw/services/action_chart_edit_service.py` |
| `.motionblending` edit facade (path rules, change lists) | `cdmw/services/motionblending_edit_service.py` |
| The persisted draft | `cdmw/services/motion_mod_draft.py` |
| Composing draft edits onto the chart bytes | `cdmw/services/motion_mod_compose.py` |
| Chart catalogue, skeletons, characters that load a chart | `cdmw/services/chart_rig_service.py` |
| Wwise names and Play for sound events | `cdmw/services/combat_sound_service.py`, `cdmw/core/archive_wwise_pasound.py` |
| `combat.*` AI tools | `cdmw/mcp/combat_tools.py` |
| Hosting of the dissolved Speed & Prefabs pages | `cdmw/ui/speed_prefabs/hosting.py`, `cdmw/ui/shell/tool_tabs.py` |

## Tabs

The right side first shows the task list (`task_start.py`): **Carry a weapon differently**, **Change how fast moves are**, **Edit or record an animation**, **Edit a move's events**, and **Advanced: rig and charts**. Each opens its page in the tabs below; opening a page from anywhere else leaves the list too, and the **What do you want to do?** row above the tabs brings it back.

The tab bar on the right spans the **full height** of the window and holds **4 top-level tabs**, while the resizable **Sequencer** dock (`_sequencer_dock`, shown while **Moves & Animation** is open, with a **Hide / Show** collapse toggle) sits beneath the 3D view:

- **Carry & Fit**: **Carry** (weapon/sheath slot move, left-hand mirror, fine-tune, fit check), **Armour** (dress gear), **Replace draws** (draw-clip swap), and **Timing** (`GapPlot` under the 3D view).
- **Moves & Animation** opens with an always-visible **Now editing** bar and four sub-tabs:
  - **Moves**: unified browser (`Playable sets`, `All 558 charts`, `Raw .paa clips`) with immediate 3D preview and foreign-rig **Back to character**.
  - **Event**: friendly-first Event & Window Inspector (searchable Wwise sound picker, chart reference dropdowns, typed controls, folded `Advanced / Raw fields`).
  - **Animate**: **Animation > Get an animation from…** holds every way to start a clip (**Webcam, live** attaching your webcam directly to the 3D character at 30 FPS via `LiveLandmarkRetargeter` + `PlacementSession.apply_pose_matrices`, with live stowed/held weapon switching, neutral yaw calibration, live tuning, countdown recording, and 3D scrub-trimming directly on the viewport rig; **Video or webcam recording…** for offline `.mp4`/`.mov` videos and BlazePose/RTMW3D capture; **Motion capture file…** for `.bvh`, foreign `.glb`/`.gltf` with `CUBICSPLINE` support, native multi-take `.fbx` via `ufbx` without Blender fallback unless disabled/absent, and Motion Packs `.fapspack`/`.motion`, with 52-slot Mixamo/SMPL/VRM/CC/Unreal/Rigify/FreeMocap/CMU presets, T-pose/A-pose normalization, and custom bone mapping; the playing animation, the pose on screen, a Blender file and another rig's `.paa`), **Edit in Blender**, **Export…** (`.glb` for Blender or a Motion Pack), **Tune Motion** (live non-destructive **Mocap Cleanup** — Smoothing, Lock in place, Upper body only over game legs, Keep weapon grip, Lock feet to floor IK, Fit contacts & clearance, Anatomical joint limits, Loop blend — plus trim/speed/mirror), collapsed **Advanced / Manual Editing** drawer (raw clip picker, 3D bone gizmo, Pose Copy/Paste/Mirror, Reach/Plant IK with **Body follow** and **Joint limits**, Borrow/Join, additive `B_face_com` **Facial expressions**), multi-bone `KeyTimeline` alongside `CombatTimeline` in the Sequencer, and **This move only (custom .paa — experimental)** defaulting safely when a chart move is open. Humanoid `Bip01` skeletons are enforced for automatic video capture.
  - **Set Speed**: Animation speed factors (0.1x–5x), batch presets, and linked chart propagation.
- **Your mod**: every change in plain words, **Remove**, **Start over**, and **Save as DMM mod**.
- **Advanced** (rig and charts): **Attach points**, **Driven bones**, **Rig behaviour**, **Action charts**, **File changes**, and **Blend spaces**.

The top header switches dynamically between Carry controls and Moves & Animation active-move context while providing contextual **Undo / Redo** (`Ctrl+Z` / `Ctrl+Y`); **Viewport / Combo Graph / Split** sits on the view toolbar above the 3D view and playback controls sit below it. When an edited clip's duration diverges from the open chart move, a **Duration Sync** banner offers **Update move end time** or proportional **Scale events & windows**.

## Dissolved Speed & Prefabs

Speed & Prefabs no longer has a tab. Its three pages live in their new owners:

- **Animation speed**: Motion & Combat > Moves & Animation > Set Speed.
- **Prefabs**: the **Prefabs** page of Prefabs & World (prefabs with speed values, the Prefab
  Inspector, Scale Listed Prefabs).
- **Game tables**: the **Speed tables** page of Game Tables (AI movement speeds, pushed objects).

One `SpeedPrefabsWorkspace` (`cdmw/ui/speed_prefabs/workspace.py`) still owns the three pages
and their state. The Archive Browser builds it on first use and the shell keeps it in a hidden
holder (`speed_prefabs_tab`) that is neither on the rail nor in the tool stack.
`cdmw/ui/speed_prefabs/hosting.py` routes each page to the tab that shows it
(`PAGE_HOSTS`) and fills a host page lazily through `HostedPageSlot`. The tool key
`speed_prefabs` stays valid for the AI tools (`speed.*`, `tables.editor_*` with
`where: "speed_prefabs"`) and `_activate_tool_key`. Building the workspace reads
nothing: the sets are read when Speed is first shown, and the Prefabs search reads only the
file index. Opening Prefabs & World or Game Tables never reads an action chart.

## `.paac` codecs

`cdmw/core/action_chart_binary.py` owns the chart grammar (the loader's member order, read to
the last byte on all 558 standard charts; `commonactioninfo_serialized.paac` keeps a
7,034-byte reflection tail that is recorded, not decoded). The dlc_01 update grew the
GuideTargetIK event (kind 102) from 24 to 28 bytes; with the old size 149 charts did not walk
(`docs/patch-regressions.md`, P-36). The combat work adds two tiers on
top of the constrained writes that existed before (string tables, clip and blend retargets,
socket events, in-place times and rates).

**Tier A: typed fields, edited in place.**

- Combat frame events (Attack, Projectile, SoundEvent, VoiceSound, TimeScale, CameraShake,
  Rotate, IllusionEffect) have typed f32 or u32 payload fields (`FRAME_EVENT_VALUE_FIELDS`).
  A slot is listed only when every value of every shipped event of that kind agrees with its
  type. Names give the type and offset (`float +20`, `int +32`); `FRAME_EVENT_FIELD_HINTS`
  keeps the few inferred meanings (TimeScale, CameraShake, Rotate) apart as labels. What a
  value does in game is not proven.
- **Copy-on-edit.** Events are shared (816,918 instances point at 71,553 events), so an edit
  goes through `apply_event_edits`, which first copies a shared event for the edited move
  (Only this move, the default). **Apply to all** (`only_this_animation=False`) changes every
  user.
- An event whose header flags no shipped event of its kind carries is refused
  (`FRAME_EVENT_KNOWN_FLAGS`), because its payload may be laid out differently.
- Sound keys of SoundEvent, VoiceSound and KillSound are decoded at offsets proven on all 558
  charts (`FRAME_EVENT_SOUND_KEYS`) and named through the shared Wwise name index. Play
  follows event key, then `.pasound` event, bank, first playable media, WAV.
- Array records (`EDITABLE_CHART_FIELDS`, through `apply_chart_value_edits`): speed windows,
  parry (`justTimeFrameTagInfo`), `defenceInfoArray`, `onHitEventInfoArray`,
  `moveSpeedInfoArray`, frame tags, and the chart-wide `branchInstanceArray` values and 32-byte
  branch record windows. Number kinds are `time`, `rate`, `number` (any finite f32) and `int`
  (u32). Defence records are not held to start <= end (15 shipped records are not).
  `StumbleOnHitInfoArray` is refused: no shipped chart has a record of it.
- Every edit is checked: only the named bytes may change, and the chart's sections must be
  unchanged afterwards.

**Tier B: structural edits** (`insert/duplicate/delete_frame_event`,
`insert/duplicate/delete_window`).

- A new frame event is a copy of a template event of the same chart, appended to the frame
  event buffer so no other event moves; its instance goes into the move at its begin order.
  A delete removes the instance, and removes the event's bytes only when no animation or child
  instance still uses it, relocating both instance lists by its dwords.
- Windows are speed (`animationSpeedInfoArray`), parry (`justTimeFrameTagInfo`) and defence
  (`defenceInfoArray`). A new record goes at the end of its array (shipped windows are not in
  start order in 7,783 animations); the header's count and every later array offset follow.
- Limits: at most 255 records per array and 255 frame events per move (header counts stay
  below 256); times between 0 and 3,600 seconds (an event begin may be -1).
- **Invariants** (`check_chart_invariants`, true of every shipped standard chart and after
  every edit): header offsets are running byte offsets, every buffer byte belongs to a used
  event, every instance points at an event start, instances are in begin order with their
  index as sequence. `chart_canonical` shows that an edit changed only its target.
- **Branch insert, delete and duplicate are refused** (`BRANCH_STRUCTURE_REFUSAL`). Which node
  owns a branch is decoded, but a branch's target and a shared branch set are matched by hash
  at runtime against the charts the game loads together, so such an edit cannot be shown safe
  from one chart. This is a proof limit, not a missing button.
- A structurally edited chart is not read back as speed factors.

## Branch graph

`decode_branch_graph` reads `branchInstanceArray`, found in the game 2.05 + dlc_01 executable
(read only) and checked on all 558 charts. It fails closed on any index out of range.

- The loader maps three counted arrays in place: 0x38-byte **branches**, 8-byte **branch
  sets** (u16 count, u16 first, u32 hash) and 32-byte **branch records**.
- A node owns records `[u16 +0xE4, + u16 +0xE8)`; a branch set owns `[u16 +2, + u16 +0)` and is
  found by its u32 +4 hash (every shipped set list is sorted by it). Node and set ranges tile
  all 196,774 records, with no gap and no overlap, in every chart.
- **Record flag +0x1D** says what the record's +0x0C names: a branch (157,235 records), a set of
  this chart (4,189) or, with bit 0x08, a set found by hash in the root chart and then its
  direct includes (35,350). Bit 0x02 makes the walker expand a set member by member.
- A record's f32 **+0x04 and +0x08** are a `[start, end)` window tested against the move's
  time; an end of FLT_MAX runs to the end of the move. Most records open at 0 and never end.
- A branch's u32 **+0x14** is its target, matched against node u32 +0x18 hashes of the charts
  loaded together. Node hashes are unique within every chart. The lookup also compares branch
  u32 +0x18, read as a **second target**.

**Drawn and counted.** The Combo Graph draws an edge only when the target (first or second) is
a node of the same chart: 146,600 of 257,016 leads (a lead is one record or set member reaching
one branch), 692 of them second targets. Everything else is **counted per node, never drawn**:
leads to a node of another chart or through a set found by hash (83,643), and leads of
**skipped kinds** (26,773): records flagged 0x10 or 0x20 and branches whose byte +0x32 is set,
which the game's own target lookup skips, and which are exactly the zero-target branches. The
**Branch windows** track of the combat timeline is read-only: it draws the windows of the
move's node that open part of the move, counts those open for the whole move and those that
open after it ends, and clamps an end past the move. 1,026 of 1,051 non-zero starts fall
within the animation's end time. Windows belong to the node, so every move of the node shows
the same ones.

**Character packages.** `characteractionpackagedescription.paacdesc` names a main chart and
slot charts per `Player_*` package. Each chart entry lists the characters whose package loads
it. No `1_pc` chart folder ships for Oongka: `Player_Oongka` loads Kliff's `1_phm` upper charts
and the `2_phw` rapier and pistol charts. Player_PHW being Damiane's is an **inference** (it
lists the `2_phw` charts first; no character table row naming it was read).

## `.motionblending` writer

`tools/placement_studio/motionblending.py` writes only values the file stores, in place and
fail closed. Rules:

- The container must be one the game ships: (3, 14), (4, 14) or (4, 15)
  (`SUPPORTED_CONTAINERS`). Anything else is refused.
- The reflection walk must be complete and every object type stated, not inferred.
- Only `EDITABLE_BLEND_MEMBERS` can change: animation scale, weight smoothing speeds, loop
  flag, parameter min/max, per-dimension smoothing and calculation flag, example probability
  and phase boundaries. Parameter coordinates and triangle vertices are not offered, because
  the stored triangulation must keep matching them.
- A member the file leaves out of its presence mask is refused (adding one is a structural
  edit). Any change of shape is refused.
- Proof on every write: only the edited bytes differ, the walk finds the same objects at the
  same offsets, and the typed model still decodes (bounds ordered, phases sorted).
- `motionblending_edit_service` adds the path rule (`.motionblending` only) and a change list.
  The Blend spaces page reads the blend spaces the chart in the combat timeline names and
  queues changes with **Add to Your mod**.
  The timeline and Action Chart Editor show the numeric frame tag type and its known name.
  For a blended row they compare the chart end to clip 0's final phase at 30 Hz and to the
  last speed window. An unset end or a missing phase table cannot establish a mismatch.
  **Blend spaces** shows the duration at the last phase of each clip and checks it against
  the readable clip. After adding or exporting a retimed clip, hover over the reference
  note for the matching archive blend spaces and chart row numbers. These checks are
  advisory. They never adjust related files or establish how the game will play an edit.

1,699 of the 1,705 shipped blend spaces edit and revert in place; 6 are refused by the model.
(An earlier commit message said 1,605; that was wrong.) Whether the game honours an edited
blend value is not proven.

## Your mod

The draft (`MotionModDraft`, `motion_combat_draft.json` in the workspace folder) is rewritten
atomically on every change and survives a restart. It holds factors, paths and edit dicts,
never game bytes. Three queues: speed sets, combat edits (`value`, `event` and `structure`
edits per chart) and blend edits. A later edit of the same target replaces the earlier one,
but edits made before a structural edit are never merged with edits after it (indices name
other records after one), and the latest combat edit of a chart can be undone.

On save, `motion_mod_compose` turns each queue into chart transforms and
`compose_transforms` chains them per file in group order (speed, then combat, then blend),
applied after the isolated operation replay (carry and clip changes) through
`packaging.build_package(file_transforms=...)`. Two panels editing one `.paac` therefore
compose; two transforms starting from different game bytes are refused. The result is one
DMM loose mod. `manifest.json` records `speed_tuning` (read back by `read_speed_set`, loose
and 0036 mods alike), `combat_edits` and `motionblending_edits`; only the speed block is read
back as an editable set. The AI `speed_export` tools keep the 0036 writer.

## AI tools

The experimental `combat.*` family (`cdmw/mcp/combat_tools.py`) reads the shipped charts, and
with `with_draft` the charts as the queued edits leave them.

- `combat.charts`: every chart with its skeleton and the characters whose package loads it.
- `combat.tracks`: one animation's timeline bars, the fields each can edit, the chart's node
  count and the nodes of this chart the move's node branches to (leads to other charts are
  counted, not resolved).
- `combat.preview`: applies a batch to a copy and reports the tracks and changed bytes;
  writes nothing.
- `combat.queue`: checks the whole batch against the chart as the draft leaves it, then queues
  it; a refused batch queues nothing. The user saves the mod in Your mod.
- `combat.draft`, `combat.discard`: read and undo or drop queued edits.

`files.action_chart_edit` sets a combat event's typed number in the Action Chart Editor.
Archive reads only; nothing is proven in game.

## Open questions

These are unknown, and the UI and docs say so:

- **Branch condition values.** Branch conditions are not interpreted.
- **Skipped kinds.** What records flagged 0x10 or 0x20, or branches with byte +0x32 set, are
  for is unknown. The game's lookup skips them; the graph counts them and draws nothing.
- **Runtime resolution.** Targets and branch sets resolve by hash at runtime against the charts
  loaded together, so branch insert, delete and duplicate stay refused. Of 88,182 branches,
  taking the 238 charts no other chart includes as roots and their include closures as the
  model (the package table's main-plus-slot loading is not modelled), 4,609 target a node
  outside every root's include closure, and 637 of those match no shipped node.
- **Opaque payloads.** Projectile +296 and SoundEvent +228 hold one odd constant and stay
  opaque; most other node, key-guide and frame-event payload bytes stay raw.
- **Character mapping.** Player_PHW as Damiane is an inference.
- **Meanings.** Names of typed fields give type and offset only; what each value does in game
  is inferred at most. No hit shapes are drawn (Attack carries an id only).

## Evidence limits

Codecs, byte-for-byte round trips on the shipped charts and blend spaces, and offscreen or
headless Qt checks are **offline proof**. They do not show how a move plays, hits, branches or
sounds in game. The only in-game results on record for this area are the older ones in
`docs/crimson-desert-research.md` section 7.3 (clip retargets, the chart speed rate and speed
windows worked in Crimson Live Edit and DMM, socket-event `begin` edits). Combat event and
window edits, structural edits, branch values and blend edits have not been tested in game,
and every mod this tool writes is labelled experimental.

## Tests

Plain tests run by default; `real_game` tests read the installed game and run with
`-m real_game -o addopts=` (`pytest.ini` skips them otherwise). They are part of the patch-day
sweep in `docs/patch-regressions.md`.

| Test file | Covers |
|---|---|
| `tests/test_combat_payload_codecs.py` | typed slots inside their events, copy-on-edit, refusals, array and branch fields. `real_game`: every typed slot holds its type across all charts and edits revert byte for byte |
| `tests/test_combat_structure.py` | insert, duplicate, delete, windows and their refusals, the draft and Your mod. `real_game`: invariants on every chart and sampled structural edits |
| `tests/test_branch_graph.py` | ownership, flag classes, leads, skipped kinds, second targets, the graph and branch-window track. `real_game`: all 558 charts read exactly |
| `tests/test_motionblending_writer.py`, `tests/test_motionblending_decode.py`, `tests/test_placement_studio_motionblending.py` | the in-place writer and the typed model. `real_game`: every shipped blend space edits and reverts in place |
| `tests/test_combat_sound_names.py` | sound offsets, names, hex without names, a move's cues. `real_game`: every shipped sound key names a `.pasound` record |
| `tests/test_motion_combat_timeline.py` | tracks, timeline drag, Combo Graph, package table, skeleton rules, footer strips, inspector, overlay. `real_game`: tracks, graphs and skeletons build for shipped charts |
| `tests/test_motion_combat_hosting.py` | the dissolved pages route to their hosts, nothing is read on build, Add to Your mod queues, standalone says what it needs |
| `tests/test_motion_mod_export.py` | draft persistence, composition onto one chart, the loose mod that reopens |
| `tests/test_mcp_combat_tools.py` | the `combat.*` family |
| `tests/test_action_chart_binary.py`, `tests/test_action_chart_editor.py` | the chart grammar, earlier writes, the editor dialog. `real_game`: every chart decodes and round-trips a rename |
| `tests/test_placement_studio_*.py` | the carry, clip, save and layout parts of the studio (see `docs/test-matrix.md`) |

Not covered: playing any edited chart in game.
