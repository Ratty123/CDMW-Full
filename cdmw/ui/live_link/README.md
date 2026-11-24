# Live Link (Crimson Live Edit)

Live Link connects CDMW with Crimson Live Edit, an in-game companion mod that is a separate project and download. It is off until the user turns it on (`LiveLink=1` in `bin64\CrimsonLiveEdit.ini`, which Setup writes after asking). CDMW carries no Live Edit or CDAL code, address data or binaries: only the JSON documents below cross the boundary, plus payload files CDMW stages itself (GLB, PAC, `.pac_xml`, DDS). Setup can also write `LiveLink=0` to turn it off again.

## Contract

- Folder: `%LOCALAPPDATA%\CrimsonLiveEdit\live-link`, outside the game folder (CDMW never writes inside a game installation; the one exception is Setup's two INI keys, under the "Live Link Setup" permit in `cdmw/core/protected_roots.py`).
- Documents: `schemas/live_link_v1.json`; the runtime reader is `cdmw/domain/live_link/protocol.py`. Crimson Live Edit's C++ reader (`src/asi/live_link/live_link_protocol.hpp`) runs the same verdict cases, `tests/fixtures/live_link_v1/cases.json`, a byte-identical copy whose digest both repositories pin.
- Live Edit writes `status.json` (about every 250 ms), `responses/<id>.json` and `handoff/<id>.json`. CDMW writes `cdmw.json` (its heartbeat, only while Live Edit's status is current), `inbox/<id>.json` (`.pending`, then renamed) and `staging/<id>/`.
- A command carries Live Edit's session token and epoch, a deadline on Live Edit's tick, the game build and, where it matters, the focused item's source hash. Live Edit claims it with a receipt before anything happens and answers it once. Neither side ever sends or acts on a command twice; an unanswered preview is reported as possibly still applying once.
- Operations: `import`, `original`, `material`, `placement`, `draw`, `stow`, `speed_live`, `effect_apply`, `clear`, `test_field`, each one of Live Edit's ordinary editor admission routes. The private acceptance driver's operations are not part of the contract; Live Edit answers any other operation `unknown_op`, and `tests/test_live_link_mailbox_e2e.py` sends the private driver's names and expects that.
- A staged file's path must fit the game's 150 plain-ASCII characters; `stage_payload` checks it before writing.

## Reaching it

- The `Live Link: <state>` chip (`chip.py`) shows once `CrimsonLiveEdit.asi` is in the game's `bin64`. Compact, the only production layout, puts it in the bottom status strip beside Activity; the states are Off, Waiting, Build Mismatch, Error, Stopped, Paused, Busy and Ready, with ` · DMM: N mods` when DMM serves mods. The chip opens the drawer.
- `More > Window > Live Link...` opens the same drawer (the menu bar itself is hidden in Compact).
- "Open in CDMW" handoffs from Live Edit are routed by `handoff_target` in `controller.py`: its own target, else the Mesh Editor for a `.pac` path, Create New Item for a numeric item key, otherwise Browse Archives. A handoff file is read and deleted, so it is acted on once, and one older than 120 s is dropped.

## Owners

| Part | Owner |
| --- | --- |
| Wire rules | `cdmw/domain/live_link/protocol.py` |
| Promotion record (`cdmw_live_link_promotion_v1`) | `cdmw/domain/live_link/promotion.py` |
| Detection, probe, heartbeat, handoffs, Setup INI write, staging, commands | `cdmw/services/live_link_service.py` |
| Promote to draft or mod | `cdmw/services/live_link_promotion.py` |
| Probe task and poll thread | `cdmw/workers/live_link_worker.py` |
| Shell controller, chip, drawer, Setup, routing, Pick from Game, preview lane and buttons (`preview.py`), what each studio sends (`studio_previews.py`), applying records (`studio_apply.py`) | `cdmw/ui/live_link/` |
| Published contract and shared verdict cases | `schemas/live_link_v1.json`, `tests/fixtures/live_link_v1/cases.json` (155 cases, digest pinned in `tests/test_live_link_protocol.py`) |
| Registry other features use to reach the preview lane | `cdmw/services/live_link.py` |
| Blender Bridge's optional chain ("Apply + Also Preview in Live Edit") | `cdmw/services/blender_bridge/live_link.py` |
| The one game-folder write (Setup's INI keys) | permit "Live Link Setup" in `cdmw/core/protected_roots.py`; `apply_ini_update` in the service |
| AI tools (`live_link_status`, `live_link_gear`, `live_link_preview`, `live_link_clear`) | `cdmw/mcp/live_link_tools.py` |

## Lifecycle

`install_live_link` (called once by the main window) runs a read-only probe on the thread pool. Only when it finds `CrimsonLiveEdit.asi` with `LiveLink=1` does the poller start its QThread (500 ms while connected, 2 s while waiting for the game). Generations drop late results; `request_shutdown` is nonblocking and the controller is registered with the shell's close controller. Previews run on one latest-wins `GameTableLane`: a newer preview stops one that is still staging; a preview already sent is never resent.

## Studios

- Pick from Game (hidden unless connected): Browse Archives, Mesh Editor, Texture Editor, Placement & Animations, Create New Item; the drawer also opens items for Morph & Refit. The menu reads `Nothing equipped in Live Edit` when nothing is equipped.
- Preview in Live Edit:
  - Controls: `Preview in Live Edit` (a split button with `Clear Live Preview` in its menu) in the Mesh Editor, Texture Editor and Create New Item; the Mesh Editor's menu adds `Preview Painted Material in Live Edit` and `Preview Original Model in Live Edit`. Placement & Animations has `Draw in Game`, with `Stow in Game`, `Preview Move Speed in Game (Speed & Prefabs set)` and `Clear Live Preview` in its menu. Each is hidden unless Live Edit is connected and lists its operation.
  - Mesh Editor, Texture Editor and Create New Item previews carry the focused item's source hash; the Mesh Editor refuses before sending when its document is another model than the one Live Edit has focused.
  - Mesh Editor: the working mesh with its unfinished edits (the editor's shadow session, snapshotted and rebuilt in memory by the exact game-asset writer, as Finish validates; the `.pac` and its `.pac_xml`/DDS companions staged as a loose mod), the painted (#8c) material through the same `.pac_xml` rewrite and custom DDS encode Build Mod uses, and the game's own model (`original`). Nothing is published, saved as a draft or written to an archive, and no Rust helper file is involved.
  - Texture Editor: the edited DDS at its archive path. Create New Item: the imported GLB or ZIP.
  - Placement & Animations: Draw / Stow, and the move speeds of the set open in Speed & Prefabs (`speed_live`, clip -> factor, as Live Edit's speed page sends them).
  - Clear Live Preview in each and in the drawer.
  - Blender Bridge's "Also Preview in Live Edit" after an Apply sends the same Mesh Editor geometry preview through the same lane. The controller registers a provider in `cdmw/services/live_link.py` (no Qt there); its `available()` reads only the published snapshot (connected and accepting `import`), so the bridge's review worker may ask. It is unregistered at shutdown.
- Promote Live Edits (drawer; the button reads `Promote Live Edits (record: <label>)` while an opened record is in use): `To a CDMW Draft` keeps the live edits as `live_link_promotion.json` with the item's Mesh Editor draft (or in `<drafts>/live-link-promotions/`); `Keep Last Preview as a Mod` copies the last accepted staged mod into `<workspace>/live-link-mods/` and lists it in Drafts & Mods only when it holds a `.pac` or `.pac_xml` (a textures-only mod is copied but not listed; a model-file preview is refused). The geometry preview also stages a mod, so it can be kept this way. Live Edit's standalone export is not involved.
- Apply (drawer), from the live state or a record opened with Open Promoted Record... (`cdmw/ui/live_link/studio_apply.py`); the entries are `Apply in Create New Item`, `Apply in Placement & Animations`, `Apply Move Speed in Speed & Prefabs` and `Apply Materials in Mesh Editor`, and `Use Live Edit's Current Edits Again` goes back to the live state. `preview_commands` (domain) can map a record back to ordinary Live Link operations, but no control calls it, only tests do, so re-sending a record to the game is not offered:
  - Create New Item: starts from the item's template, then Model & Placement takes the offset, rotation and scale (baked into every pose) and the effect workspace the effect stem and its transform.
  - Placement & Animations: the draw destination as the held socket, the stow destination through the Carry box's own plan, and the placement offset on the item's child socket for that pose, in one undo step.
  - Speed & Prefabs: the set with its set factor and clip factors.
  - Mesh Editor: transparency modes CDMW has a shader for (Translucent -> Equipment glass, Veil -> Sheer net veil, Clear glass -> Layered glass) and the glow, as the editor's own undoable replacement commands, one at a time. Live Edit's per-part values are not carried: the three mapped modes select the shader family with empty values.

## Limits

- Equipped items carry an archive path only when Live Edit has them focused in its editor.
- Live Edit's placement is an offset applied after the attachment; Placement & Animations adds it to the child socket (exact for weapons, whose pivot is zero), and has no scale field (Create New Item takes the scale). The frame has not been checked in game.
- Live Edit's part transparency modes are numbered Inherit 0, Opaque 1, Cutout 2, EyeCover 3, Translucent 4, TextureCutout 5, Ghost 6, Veil 7, ClearGlass 8. Apply maps only 4, 7 and 8 (to Equipment glass, Sheer net veil and Layered glass); Cutout, EyeCover, Texture cutout and Ghost, any other number, and Live Edit's surface smoothness and metallic stay Live Edit only and are named as such. The Mesh Editor does have an EyeCover shader family of its own, but Apply does not map Live Edit's EyeCover to it, and nothing shows the two are equivalent. Parts are matched by index, and only parts the shader-control panel offers are changed. The glow strength (Live Edit's multiplier x 4 on CDMW's 0-20 scale) is an estimate, not measured in game. The drawer reports what it sent; the Mesh Editor's undo history shows what it took.
- Live Edit reports an effect's stem and the move-speed factors only for what it applied while CDMW was connected (it keeps no stem for effects applied earlier in the session).
- How Live Edit's import treats a texture-only mod, and whether each preview looks right, have not been seen in game.
- Live Edit's side of Live Link is on its `feat/live-link-v1` branch; no released Crimson Live Edit build with Live Link was found when this was written.

## Focused checks

`tests/test_live_link_protocol.py`, `test_live_link_service.py`, `test_live_link_ui.py`, `test_live_link_preview_ui.py`, `test_live_link_promotion.py`, `test_live_link_studio_apply.py`, `tests/test_mcp_tool_table.py` and `tests/test_mcp_coverage.py` (tool names and coverage), `tests/test_blender_bridge_textures.py` (the Blender Bridge chain), and `test_live_link_mailbox_e2e.py` (drives Crimson Live Edit's `crimson_live_link_host.exe`, a scripted host and not the game, when a Live Edit build is beside CDMW; skipped otherwise). These are synthetic and headless; they never show live-game behaviour.
