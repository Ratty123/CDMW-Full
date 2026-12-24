# Tools

Owns utility workspaces that do not belong to Assets, Textures, or Research. **Utilities
> Mod Management** opens one **Mods** list of `.cdmw` item packages that it sends to DMM,
which loads them in the game. CDMW never installs into the game: the overlay installs,
the virtual loader, and the pages that managed them (installed overlays, item
identities, shared files, health and recovery) were removed (decision 39). Browse
Archives' **Remove What an Older CDMW Installed...** takes out what an older CDMW
installed.

- **Prepare packages** (hidden unless the mod folder tools are on) offers **Convert**,
  **Combine**, and **Update**. Each task retains its inputs when switching. These
  operations write separate output packages; they never apply them to the game.

Compatibility and unsupported-input
checks remain mandatory; the combined list does not expand format or in-game support.
The visible workspace uses the existing Rust presentation bridge over an offscreen
`ModManagementTab`. The Rust layout measures
translated labels at the current font size, stacks the groups when they no longer fit
side by side, and scrolls when the window is short. All management pages share these
panel, input, button and navigation styles. Lists and review panes fill the available
height and scroll locally; profile, recovery and package details start collapsed.
At narrow widths, package details becomes a closable full-width panel. Form sections and inventory/preview panes
stack at narrow widths or larger text sizes; tables retain horizontal scrolling for
additional columns. Explanations stay concise, with longer guidance in hover help.
The shared game-folder selector
updates the existing archive setting. Installed mod details use the existing preview
and Files and history inspector without a second mod list. All workflows are embedded
pages; pickers and mutation confirmations still use dialogs.

Activity is collapsed by default and includes management operations and its own preview,
rather than unrelated Create New Item work. Progress percentages update continuously;
each progress message is recorded only when it changes and is recorded again for each
new operation. Diagnostics and errors remain visible. Source verification freshly hashes
complete files on every preparation, with bounded workers and cancellable reads.
The loading page remains visible until the
Rust interface has rendered its first state. A newly loaded inventory has no selected
row; choosing an overlay starts its preview. Refresh preserves an existing selection,
and filtering clears a selection when its row is hidden instead of selecting and loading
another model.

## Shared controllers and read-only preparation

The workspace shares Create New Item's controller and services without requiring a draft
or archive snapshot. Both tools use one operation lane, preventing an install from
overlapping removal or recovery. Inventory and runtime status use separate cancellable
read workers, so startup's item-table preparation and runtime checks do not restart or
delay inventory browsing. Repeated status requests for the same root share the in-flight
read. A shared operation that could change the installation cancels these reads and
queues fresh reads after it finishes; stale results cannot replace current state.
Cancelled or failed status reads leave browsing and Refresh available, while Apply,
Launch and other state-changing actions await a current completed status check.
Runtime checks wait for a live session to end. Background rechecks preserve operation
results and session progress; Refresh can show the newly checked runtime status.

The Files and history inspector verifies the complete journal digest and validates its
metadata and member bounds without decompressing every stored payload. Composition,
removal and recovery retain the full payload verification path.

Installed previews resolve the selected item from current mounted sources, reading only
the needed model metadata instead of rebuilding the authoring catalogue. Current
snapshots and the published archive catalogue supply shared, lazy path lookups;
selecting an item does not copy the full archive index. Skeleton and descriptor searches
filter indexed filenames before decoding candidate records, including when obsolete
archive groups must be excluded. Loading and errors appear beside and within the
viewport; Reload preview, refresh and reopening use new request identities. The
renderer's acknowledgement remains separate from package creation.

## Game updates and overlay health

Build comparison and physical overlay health are shown separately. Disable/enable
recomposes owned changes while retaining the install ID and journal; removal retires
that logical install. Dependency and identity conflicts block incompatible changes.
Rebuild / reapply reviews saved changes against the current mounted underlay,
preserves independent game/external-mod records and texture registrations, and
creates versioned journals while retaining the previous inventory and journals.
Changed owned bytes and conflicting item IDs require review, not forced replacement.
All mutations retain confirmation, verified backup, stale-input checks and rollback;
opening, filtering, inspecting and previewing the workspace are read-only.

Other mounted archive folders are informational. This does not make DMM accept an
installation it considers non-vanilla, or establish simultaneous manager compatibility.
Overview shows archive folders with an existing index by default. **Show missing
references** reveals mod entries left in the mount list whose archive index is absent;
these are labelled stale references, with unknown ownership unless CDMW tracks them.
The count remains visible while those entries are hidden. Required missing game archives
still produce a visible warning. **Clean missing references...** reviews the affected
mod entries and game folder, then removes the confirmed stale references from
`meta/0.papgt` after creating a verified backup. Cleanup preserves every game entry,
existing mod index, folder and saved item identity. It requires the game to be closed
and rechecks the list and absent indexes after backup; changed inputs require a new
review. A failed write restores the backup, which remains available through the normal
archive-backup recovery workflow. Filtering never changes the mount list or game files.
Create New Item can read the remaining data when a non-game folder is absent; missing
required game archives and present but unindexed folders still block reading. Neither
read operation edits the mount list. A previously absent folder reappearing invalidates a
cached read, requiring an archive refresh.
Game-update comparisons handle both added and replaced textures while preserving
unrelated texture registrations.
The shell tracks the tab's operations, lookups and overlay preview during shutdown.

## Conflicts and After a game update (experimental)

**Mod Management** also has two whole-loadout tabs, **Conflicts** (Conflict Inspector)
and **After a game update** (Patch Health). Both are shown whatever `MOD_FOLDER_TOOLS_ENABLED` says, run on a cancellable
`ProjectJobRunner` (one job at a time; a newer start, **Cancel** or closing the tab rejects
a late result), and read DMM, the game and every mod. **Update Mods** changes only
mods CDMW wrote. DMM's own settings stay unchanged. **Copy DMM Steps** copies the
instructions for adjustments in DMM. When merging table or ship-part recipes,
choose a new output folder separate from the source mods. Scan again after
changing enabled mods or their order to refresh detailed warnings.

**Conflicts** (`conflict_inspector_page.py`, rules in
`cdmw/domain/conflicts/dmm_conflict_rules.py`, service in
`cdmw/services/dmm_conflict_service.py`, DMM reader in
`cdmw/services/dmm_inventory_service.py`). **Find Conflicts** lists every game file that two
or more mods write: its **Game file**, **What happens** (One mod wins, Same file in each,
Merged by DMM, Only disabled mods lose, Variants enabled together), **Mod that wins** and **Decided by**
(DMM's manifest when the loadout is mounted, otherwise Predicted from DMM's order, where the
later entry wins). **Include disabled mods** adds mods DMM has off; they never win. A second
pass then checks the colliding files (or every file with **Check every file**): whether the
copies merge record by record against the shipped file, mesh, material and texture sets
split across mods, global singleton files, full copies of files the DLC updates, stylesheets
and sound banks that are replaced whole, voice-language notices and `.cdpatch` recipes on
one table. The cache tracks the game, load order, enabled mods, winner and file
metadata. A drop-down and **Open**
carry a finding on: Combine, Mounted in DMM for the Mesh Editor, UI & HUD Studio, a merge of
table recipes into a new mod, or the project's priority rules (which only opens Drafts & Mods
today). Each result is a separate mod; no source mod is changed. **Check Against My
Mods...** in Drafts & Mods opens this page and adds the project's planned unified mod as
the last mod (**Leave It Out** removes it). **Export Report...** saves a Markdown or JSON
report with every path on this PC replaced by a placeholder.

DMM's files are read through guards: a missing or changed `config.json`,
`backups/mounted.json` or `manifest.tsv` field adds a banner and falls back to the manifest
and a folder scan instead of guessing.

**After a game update** (`patch_health_page.py`, `cdmw/domain/conflicts/patch_health_rules.py`,
`cdmw/services/patch_health_service.py`). **Check My Mods** gives every known `.cdmwproj`
project and every DMM mod one tier against the installed game build: Verified Healthy,
Auto-Rebasable, Stale / Review Needed, Incompatible or Unverified Third-Party. The list shows them in plain words (Up to date, CDMW
can update it, Needs your check, Does not fit this game version, Unknown) with the tier's name as
the tooltip. A mod CDMW did
not write is always Unverified Third-Party, with labelled heuristics that never promote it;
an unknown baseline or a build that cannot be compared is never Verified Healthy. Only
CDMW-written, Auto-Rebasable entries can be ticked. **Preview Update** lists, off the UI
thread, every file a rebuild would change, add or remove, and why a step cannot apply;
changing the ticks voids the preview. **Update Mods** publishes each step atomically and
refuses when the game changed since the preview. A loose CDMW mod is rebuilt in place; a
packed one is rebuilt into `<name> - rebased` beside it and the original stays. UI & HUD
Studio, Atmosphere & Weather and `.cdpatch` mods are rebuilt through their own exporters.
**Open the Project** opens Drafts & Mods but does not select the project.
**Export Report...** saves the sanitized Patch Health Report. Buttons on both pages appear when
they have something to work on, and one button at a time is highlighted as the next step
(`cdmw/ui/next_step.py`).

Evidence limits: fixture DMM loadouts, a fixture game with simulated updates and headless
Qt checks cover both pages. They do not show how a real DMM mounts a unified mod, which copy
the game reads, or what a game update does to a mod in play. The visible Mod Management
window is the Rust presentation over `ModManagementTab`; these pages' rendering there has
not been checked.

Tests: `tests/test_dmm_conflict_inspector.py`, `tests/test_conflict_inspector_ui.py`,
`tests/test_patch_health.py`, `tests/test_patch_health_studio_rebase.py`,
`tests/test_patch_health_ui.py`, `tests/test_mcp_project_tools.py`.

## Retrofit and Repackage

**Mod Management > Prepare packages > Convert** converts existing folders or ZIPs for supported managers.
It is constructed on first use and keeps its selection, output settings and inline
results when switching pages. Existing Repackage menu actions and saved navigation
open this page. Old Archive Browser imports remain compatibility wrappers.

Retrofit/Repackage scans and conversions run through its tracked request-ID
worker controller. A newer scan cancels and supersedes older results; conversion
requests stage all selected packages before transactional publication.
Cancel retains ownership until the worker stops; another conversion cannot start
while a cancelled writer is draining. The shared Activity drawer records its progress.
Available filenames are checked against both the folder and its complete name
with `.zip` appended. Filename selection also honours cancellation.
