# Saved Work: project workspace (experimental)

Holds the `.cdmwproj` project panel that sits under the saved-work list in **Drafts & Mods**
(the `saved_work` tab under **My mods**) and the studios' **Add to Active Project (.cdmwproj)** button.
A project is a folder with `cdmwproj.json` (`cdmw_project_v1`) whose components, from
several studios, build together into one loose DMM mod. The panel only presents; the
rules, the build and every file operation live below it. Archived plan:
`docs/archive/2026-12-04/plans/active/unified-project-and-conflict-inspector.md` (local).

## Ownership

| Concern | Owner |
|---|---|
| `cdmwproj.json` document, component kinds and stages, presets, relative-path rules | `cdmw/domain/projects/project_schema.py` |
| Staged composition: one writer, kept once, record-level merge, blocked collisions, priority winners | `cdmw/domain/projects/project_composition.py` |
| Create, open, save, adopt and link components, tag upgrade, Active Project record, portable `.cdmwproj.zip` | `cdmw/services/cdmwproj_service.py` |
| Stages, plan, atomic publish, Send to DMM, game readers | `cdmw/services/cdmwproj_build.py` |
| Studio edits as components (UI & HUD, Atmosphere & Weather, Audio & Voiceover) | `cdmw/services/studio_project_components.py` |
| One cancellable job at a time with stale-result rejection | `cdmw/workers/project_jobs.py` |
| Project panel in Drafts & Mods | `cdmw/ui/saved_work/project_panel.py`, hosted by `cdmw/ui/mesh_editor/saved_work_page.py` |
| Add to Active Project button and `project_events()` | `cdmw/ui/saved_work/add_to_project.py` |
| Crash-recovery offers for projects and studio autosaves | `cdmw/services/crash_draft_recovery.py` |
| `mods.project_list`, `mods.project_inspect` (read only) | `cdmw/mcp/project_tools.py` |

## Controls

- **Combine into one mod:** the project box and **New...**, **Open...**, **Import...**
  (`.cdmwproj.zip`) and **New from Folder...** (turns a Drafts & Mods folder into a project,
  linking its rows or copying them).
- **Components:** the table (**Included**, **Component**, **Component kind**, **Build
  stage**, **Held as**), **Link to Project...**, **Copy into Project...**, **Add Table Recipe...**,
  **Copy Mod Folder into Project...**, **Remove**, **Earlier**, **Later**. Link and Copy open a
  list of saved work to pick from (`saved_work_picker.py`).
- **Build:** Preset box and **Save Preset...**, **Send to DMM**, **Check Build**, **Build
  Mod...**, **Check Against My Mods...**, **Export...** (`.cdmwproj.zip`), **Cancel**.
- **Add to Active Project (.cdmwproj):** at the bottom of Audio & Voiceover,
  UI & HUD Studio (Export) and Atmosphere & Weather. The Active Project is the project
  last opened in Drafts & Mods. Adding again under the same name replaces that component.

## Contracts

- **One writer per path.** A component's folder lives under `components/<id>/`; a linked
  row keeps its place on this PC in `.cdmw-local/bindings.json`, never in `cdmwproj.json`.
  Every path in the document is relative POSIX; a path on this PC is refused on save.
- **Composition.** Tables (pairs), `.paloc`, `.pappt`, `.pab`, `meta/0.pathc`, the item icon
  XML and the bone offset table merge record by record on the shipped file; two components
  changing one record block the build and name it. Any other file written differently by two
  components blocks until one is unticked or the path has a priority winner in
  `priority_winners`, configured under **When two mods change the same file** (**Choose Which One
  Wins...** / **Clear Choice**) in the project panel or `project_schema.set_priority_winner`.
  Table recipes that disagree get one such row per table, under the table's body file; its
  winner settles only the values of that table it takes part in.
- **Check is not Build.** Check Build, the dry-run, Patch Health and the MCP reads never
  compose item packages (that records item identities); Build Mod... does.
- **Writes.** The publish is atomic and is the commit point: a cancel after it still records
  the compatibility file, the project witness and `.cdmw-local/last_build.json`. Output goes
  to a folder you choose or, with Send to DMM, to DMM's mods folder through
  `dmm_send.destination`; a folder CDMW did not write is never replaced, and the game
  folder is refused. Keep the output separate from the workspace and every input.
  A changed linked mod or item package stops the build before publication.
  DMM's settings are never changed. The panel prints the DMM steps.
- **Stale copies.** A save from the panel is skipped, and the project read again, when
  `cdmwproj.json` changed on disk since the panel read it (a studio's add, say).
- **Portable copy.** `.cdmwproj.zip` leaves out `.cdmw-local/`, Mesh Editor drafts, text
  files that name a PC path (refused) and every file equal to the shipped one (its SHA-256 is
  kept). Import refuses links, `..`, drive letters, `.cdmw-local/` entries and linked
  components, then compares the kept hashes with this PC's game, read only.
  A mod folder can be entirely represented by those hashes. Sharing keeps its
  DLC requirements and shop registrations.

## Evidence limits

Fixture games and headless Qt prove composition, file and cancellation behaviour. No run
against the installed game, a real DMM mount or the running game is recorded. Whether the
game honours a composed loose table, string table, stylesheet, preset or sound bank is
open, and the visible Mod Management and Drafts & Mods windows are not checked by these
tests.

## Tests

- `tests/test_cdmwproj_domain.py`: schema, path rules, presets, composition rules.
- `tests/test_cdmwproj_service.py`: workspaces, adopt and link, portable archive, builds
  through the owners' contracts, Send to DMM into a fixture folder, cancellation, recovery.
- `tests/test_studio_project_components.py`, `tests/test_studio_add_to_project_ui.py`:
  Active Project, studio adapters, replace in place, stale copies.
- `tests/test_cdmwproj_ui.py`: job runner, panel, hosting in Drafts & Mods, shutdown.
- `tests/test_mcp_project_tools.py`: the read-only project tools.
