# Live Link (Crimson Live Edit)

Live Link connects CDMW with Crimson Live Edit, an in-game companion mod that is a separate project and download. It is off until the user turns it on (`LiveLink=1` in `bin64\CrimsonLiveEdit.ini`, which Setup writes after asking). CDMW carries no Live Edit or CDAL code, address data or binaries: only the JSON documents below cross the boundary, plus payload files CDMW stages itself (GLB, PAC, `.pac_xml`, DDS).

## Contract

- Folder: `%LOCALAPPDATA%\CrimsonLiveEdit\live-link`, outside the game folder (CDMW never writes inside a game installation; the one exception is Setup's two INI keys, under the "Live Link Setup" permit in `cdmw/core/protected_roots.py`).
- Documents: `schemas/live_link_v1.json`; the runtime reader is `cdmw/domain/live_link/protocol.py`. Crimson Live Edit's C++ reader (`src/asi/live_link/live_link_protocol.hpp`) runs the same verdict cases, `tests/fixtures/live_link_v1/cases.json`, a byte-identical copy whose digest both repositories pin.
- Live Edit writes `status.json` (about every 250 ms), `responses/<id>.json` and `handoff/<id>.json`. CDMW writes `cdmw.json` (its heartbeat, only while Live Edit's status is current), `inbox/<id>.json` (`.pending`, then renamed) and `staging/<id>/`.
- A command carries Live Edit's session token and epoch, a deadline on Live Edit's tick, the game build and, where it matters, the focused item's source hash. Live Edit claims it with a receipt before anything happens and answers it once. Neither side ever sends or acts on a command twice; an unanswered preview is reported as possibly still applying once.
- Operations: `import`, `original`, `material`, `placement`, `draw`, `stow`, `speed_live`, `effect_apply`, `clear`, `test_field`, each one of Live Edit's ordinary editor admission routes. The private acceptance driver's operations are not part of the contract.
- A staged file's path must fit the game's 150 plain-ASCII characters; `stage_payload` checks it before writing.

## Owners

| Part | Owner |
| --- | --- |
| Wire rules | `cdmw/domain/live_link/protocol.py` |
| Promotion record (`cdmw_live_link_promotion_v1`) | `cdmw/domain/live_link/promotion.py` |
| Detection, probe, heartbeat, handoffs, Setup INI write, staging, commands | `cdmw/services/live_link_service.py` |
| Promote to draft or mod | `cdmw/services/live_link_promotion.py` |
| Probe task and poll thread | `cdmw/workers/live_link_worker.py` |
| Shell controller, chip, drawer, Setup, routing, Pick from Game, previews | `cdmw/ui/live_link/` |
| AI tools (`live_link_status`, `live_link_gear`, `live_link_preview`, `live_link_clear`) | `cdmw/mcp/live_link_tools.py` |

## Lifecycle

`install_live_link` (called once by the main window) runs a read-only probe on the thread pool. Only when it finds `CrimsonLiveEdit.asi` with `LiveLink=1` does the poller start its QThread (500 ms while connected, 2 s while waiting for the game). Generations drop late results; `request_shutdown` is nonblocking and the controller is registered with the shell's close controller. Previews run on one latest-wins `GameTableLane`: a newer preview stops one that is still staging; a preview already sent is never resent.

## Studios

- Pick from Game (hidden unless connected): Browse Archives, Mesh Editor, Texture Editor, Placement & Animations, Create New Item; the drawer also opens items for Morph & Refit.
- Preview in Live Edit:
  - Mesh Editor: the working mesh with its unfinished edits (the editor's shadow session, snapshotted and rebuilt in memory by the exact game-asset writer, as Finish validates; the `.pac` and its `.pac_xml`/DDS companions staged as a loose mod), the painted (#8c) material through the same `.pac_xml` rewrite and custom DDS encode Build Mod uses, and the game's own model (`original`). Nothing is published, saved as a draft or written to an archive, and no Rust helper file is involved.
  - Texture Editor: the edited DDS at its archive path. Create New Item: the imported GLB or ZIP.
  - Placement & Animations: Draw / Stow, and the move speeds of the set open in Speed & Prefabs (`speed_live`, clip -> factor, as Live Edit's speed page sends them).
  - Clear Live Preview in each and in the drawer.
  - Blender Bridge's "Also Preview in Live Edit" after an Apply sends the same Mesh Editor geometry preview through the same lane. The controller registers a provider in `cdmw/services/live_link.py` (no Qt there); its `available()` reads only the published snapshot (connected and accepting `import`), so the bridge's review worker may ask. It is unregistered at shutdown.
- Promote Live Edits (drawer): keep the live edits as `live_link_promotion.json` with the item's Mesh Editor draft (or in `<drafts>/live-link-promotions/`), or keep the last previewed mod as a CDMW mod listed in Drafts & Mods. Live Edit's standalone export is not involved.
- Apply (drawer), from the live state or a record opened with Open Promoted Record... (`cdmw/ui/live_link/studio_apply.py`):
  - Create New Item: starts from the item's template, then Model & Placement takes the offset, rotation and scale (baked into every pose) and the effect workspace the effect stem and its transform.
  - Placement & Animations: the draw destination as the held socket, the stow destination through the Carry box's own plan, and the placement offset on the item's child socket for that pose, in one undo step.
  - Speed & Prefabs: the set with its set factor and clip factors.
  - Mesh Editor: transparency modes CDMW has a shader for (Translucent -> Equipment glass, Veil -> Sheer net veil, Clear glass -> Layered glass) and the glow, as the editor's own undoable replacement commands, one at a time.

## Limits

- Equipped items carry an archive path only when Live Edit has them focused in its editor.
- Live Edit's placement is an offset applied after the attachment; Placement & Animations adds it to the child socket (exact for weapons, whose pivot is zero), and has no scale field (Create New Item takes the scale). The frame has not been checked in game.
- Live Edit's Cutout, EyeCover, Texture cutout and Ghost modes and its surface smoothness/metallic have no Mesh Editor equivalent and stay Live Edit only. Parts are matched by index, and only parts the shader-control panel offers are changed. The glow strength (Live Edit's multiplier x 4 on CDMW's 0-20 scale) is an estimate, not measured in game. The drawer reports what it sent; the Mesh Editor's undo history shows what it took.
- Live Edit reports an effect's stem and the move-speed factors only for what it applied while CDMW was connected (it keeps no stem for effects applied earlier in the session).
- How Live Edit's import treats a texture-only mod, and whether each preview looks right, have not been seen in game.

## Focused checks

`tests/test_live_link_protocol.py`, `test_live_link_service.py`, `test_live_link_ui.py`, `test_live_link_preview_ui.py`, `test_live_link_promotion.py`, `test_live_link_studio_apply.py`, and `test_live_link_mailbox_e2e.py` (drives Crimson Live Edit's `crimson_live_link_host.exe` when a Live Edit build is beside CDMW; skipped otherwise). These are synthetic and headless; they never show live-game behaviour.
