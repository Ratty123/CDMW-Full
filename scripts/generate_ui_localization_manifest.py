"""Generate or verify the packaged CDMW-owned UI source-string manifest."""

from __future__ import annotations

import argparse
import ast
import bisect
import html
import json
import re
import string
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
RESOURCE_ROOT = ROOT / "cdmw" / "resources" / "localization"
MANIFEST_PATH = RESOURCE_ROOT / "source_manifest.json"
ENGLISH_CATALOG_PATH = RESOURCE_ROOT / "en.json"
RUST_KEYS_PATH = RESOURCE_ROOT / "native_ui_keys.json"
BUILTIN_TRANSLATION_CODES = (
    "de",
    "es-419",
    "es-ES",
    "fr",
    "it",
    "ja",
    "ko",
    "pl",
    "pt-BR",
    "tr",
    "zh-Hans",
    "zh-Hant",
)
EXCLUSIONS_PATH = ROOT / "scripts" / "ui_localization_exclusions.json"

PYTHON_SOURCE_ROOTS = (
    ROOT / "cdmw" / "models.py",
    ROOT / "cdmw" / "constants.py",
    ROOT / "cdmw" / "app",
    ROOT / "cdmw" / "services",
    ROOT / "cdmw" / "ui",
    ROOT / "cdmw" / "workers",
    ROOT / "tools" / "placement_studio",
    ROOT / "tools" / "format_explorer",
    ROOT / "tools" / "translation_studio",
)
# Return values forwarded through typed Rust state have no Python widget sink.
_DECLARED_PYTHON_UI_RETURN_METHODS = {
    "cdmw/services/mesh_service_body_controls.py": frozenset({
        "_body_controls_availability_locked",
    }),
}

# Reasons the host sends the Rust editor from a constant or a helper, where the scan finds no sink.
NATIVE_REASON_KEYS = frozenset(
    {
        # mesh_asset_context.py, ITEM_SET_REASON.
        "Open one piece on its own for this. A set opened together offers Material colours, Glow, Include, "
        "Cloth amount and Jiggle amount.",
        # mesh_rust_authoring.py, an edit that empties a part, and mesh_service_morph.py, the fit check.
        "{value_0} would leave {value_1} without faces. Select fewer faces, or use Delete to remove the part.",
        "Check current fit failed: {value_0}",
        # mesh_item_set_physics.py, _jiggle_blocked.
        "Morph & Refit transfers the body's jiggle to this set. Restore the original jiggle there to edit it here.",
        # mesh_part_joining.py, join_refusal.
        "Adding to a part and combining parts work on .pac models only.",
        "Adding to a part and combining parts are not available while Hair Tools is in use.",
        # mesh_rust_replacement.py, the History steps of Add and New part.
        "Add to part",
        "Add new parts",
        # mesh_new_parts.py, new_parts_refusal, and the files pac_part_extension.py refuses.
        "New parts work on .pac models only.",
        "New parts are not available while Hair Tools is in use.",
        "New parts need this model's material file (.pac_xml).",
        "A model can hold up to {value_0} parts. This one has {value_1}.",
        "New parts are not available because CDMW cannot read this .pac file completely.",
    }
)

MANUAL_SOURCE_KEYS = NATIVE_REASON_KEYS | frozenset(
    {
        # Why an outfit in the Morph & Refit batch failed (mesh_refit_batch.py, _failure_text).
        "This outfit needs more than 75 seconds to fit. Open it in the Mesh Editor and fit fewer parts at a time.",
        # The dye editor displays material and recipe errors from its export worker.
        "Cloth shading needs a unique part with no dye overrides.",
        "Cloth shading requires a single model property at index 0.",
        "No matching material for {value_0}.",
        "Cannot safely read _clothMaskBit for {value_0}.",
        "Invalid material sidecar path.",
        "Invalid cloth shading setting in the mod manifest.",
        "The selected dye model has changed. Reload the table.",
        "Expected one material file at {value_0}.",
        "This mod includes cloth shading. Reopen it in Edit Dye Materials to review the material files.",
        # The Mesh Editor's History names a texture edit so (shared_edit_history.py, B item 4);
        # the Rust editor translates the label it is sent.
        "Texture edit",
        # Browse's preview details say which material variant a PAC opened on its
        # own shows (archive_preview_native.py, appended detail lines).
        "Material variant {value_0} is shown, as {value_1} selects; this model has variants {value_2}.",
        "Material variant 0 is shown; this model has variants {value_0}. Open the model from its item to see "
        "that item's colours.",
        # Command reasons (cdmw/ui/shell/shell_commands.py); the command views set
        # them as tooltips at run time, where the localizer translates them.
        "Wait for the current task to finish.",
        "This tool cannot be moved to a window of its own.",
        "This tool is not in a window of its own.",
        "No tool is in a window of its own.",
        "The Mesh Editor is not ready.",
        # Settings > Shortcuts refuses the palette a Mesh Editor command's key
        # (cdmw/ui/commands/shortcuts_page.py); {name} is the command's label.
        "The Mesh Editor command {name} uses this key.",
        "Open an image first.",
        # The Texture Editor panel's line on which other game files use the opened texture
        # (cdmw/ui/mesh_editor/shared_texture_check.py, step 8 item 5); set at run time.
        "Checking whether other game files use this texture...",
        "Whether other game files use this texture is not known: {reason}",
        "Other game files use this texture, and the mod changes it for them too: {files}.",
        # Build Mod's line for each edited texture, by its status: writes, left out or blocked
        # (cdmw/services/mesh_live_texture_output.py, step 8 item 5); rendered at run time.
        "{path}: writes, {format}, {width} x {height}, {mips} mips",
        "(shared by {parts})",
        "(also used by {files})",
        "{path}: left out, no part in this mod uses it ({parts})",
        "{path}: blocked. {reason}",
        "CDMW does not know which game file this texture came from, so it cannot write it.",
        "The game file was not found in the archives.",
        "The edit is not the original's size.",
        # While the bulkier formats are still being read, and when the search stopped short.
        "Checking whether other game files use this texture: none found yet, still searching the rest of the game files...",
        "Other game files use this texture, and the mod changes it for them too: {files}. Still searching the rest of the game files for more...",
        "Other game files use this texture, and the mod changes it for them too: {files}. There may be more: {reason}",
        # A colour made from several files: the files it is made from (textures_panel.py, item 6).
        "Edit instead: {files}",
        # The close guard's status line (cdmw/ui/shell/close_controller.py, P4 V3).
        "Finishing the edit. Close CDMW again when it has finished.",
        # Settings > Shortcuts: a context name and the conflict line, both translated at run time.
        "Everywhere",
        "Also used by: {names}",
        # Settings > Shortcuts' table (item 12): the line under it, its tooltips, its menu and
        # the Restore all defaults question, all set at run time.
        "Press the new key. Escape cancels.",
        "Default: {keys}",
        "Conflicts: {count}",
        "Record a new key",
        "Restore the default keys of every command, in every tool?",
        # Add to scene's reasons (cdmw/domain/archives/item_sets.py, the catalogue bridge and
        # context_commands.py): the menu entry's tooltip and the command's reason, set at run time.
        "Only .pac models can be added to a scene.",
        "This model is already in the scene.",
        "A scene holds at most {count} model files.",
        "Wait for the scene to finish loading.",
        "Load the game archives in Browse Archives first.",
        "Remove from scene",
        # Item-set preparation forwards these through worker callbacks/signals.
        "Preparing reference meshes...",
        "The archive catalogue changed while preparing the item set.",
        "Item set dependencies do not match the selected mesh",
        # The Wiki exporter uses this shared navigation label without a widget sink.
        "Independent items",
        # Dynamic reference-search confidence and progress labels.
        "Explicit path", "Media ID", "Incomplete", "Finished", "Searching",
        # Asset Family layout-companion roles and evidence chips from cdmw/core.
        "Path layout", "Line name", "Animation Clip", "LOD Clip", "Base Clip",
        "Language Variant", "Voice Line", "Lip-sync Clip",
        "item properties changed",
        "Usable item",
        "Inventory-use template; no equipment model is required.",
        "Block shop sale:",
        "Allow discard:",
        "Important item:",
        "Destroy when broken:",
        "Keep after extraction:",
        "Allow disassembly:",
        "Allow extraction:",
        # Planner descriptions are composed into the shared Help/Wiki HTML.
        ": Visible-color PNG path: generic 8-bit image staging for color-like textures.",
        ": Technical preserve path: keep the original DDS unchanged because the current workflow is not trusted for this texture.",
        ": Technical high-precision path: use high-bit-depth staged PNG data for eligible scalar technical textures instead of the generic visible-color path.",
        # Morph host/service refusals forwarded through the Rust error protocol.
        "Cannot fit excluded islands without valid source face identities.",
        "Undo replacement operations before adding geometry layers.",
        # Virtual preparation reports these stages through its data-only worker protocol.
        "Checking item packages…", "Reading game data…", "Comparing external mods…",
        "Preparing {value_0} of {value_1}: {value_2}", "Checking asset identity collisions…",
        "Item identities and dependencies verified.", "Composing shared game records…",
        "Building private game archives…", "Verifying source file integrity…",
        "Rechecking preparation inputs…", "Checking the prepared result…",
        "Transferring the prepared files…", "Virtual profile prepared.",
        "Checking the saved virtual files…", "Checking the launch runtime…",
        "Backing up saved games…", "Save backup verified. Ready for launch review.",
        "Verifying the save backup…", "Starting the session host…",
        "Verifying launch files...", "Waiting for Steam to start the game...",
        "Waiting for runtime readiness...", "Invalid runtime session progress.",
        "Cannot pin launch input", "Launch verification stopped",
        # The independent-item collision audit forwards this core format error.
        "The template physics uses an unverified collision layout.",
        "Owned physics must accompany its exact model path.",
        "Owned physics has no unambiguous template mesh binding.",
        "Independent packages can only copy unchanged template physics.",
        "Copied template physics requires unchanged mesh geometry and skin/cloth bindings. Disable template physics for a replacement model.",
        # Physical inventory errors forwarded from the pure compilation-storage codec.
        "Invalid or missing shared compilation context. Restore the matching overlay inventory.",
        # Custom virtual-save errors surface through the worker error callback.
        "The game save folder could not be found. Start the game normally and create a save first.",
        "Save backups do not support linked folders or files.",
        "The save folder exceeds the supported backup size or file count.",
        "The save files changed during backup. Close the game and try again.",
        "The save backup could not be verified. Prepare the launch again.",
        "The game save folder changed. Prepare the launch again.",
        "The saved game changed after backup. Prepare the launch again.",
        # Audited dynamic/default captions without a literal widget sink.
        "Show Settings", "Maintenance", "Open Image", "Scan Sidecar Corpus",
        "Ready .zip", "No tool", "No layer", "No state", "Fit {value_0}%",
        "Mesh Editor preview.", "Aim with this", "Plain text",
        "Light", "High Contrast", "OLED Black", "Basecolor Tint",
        "Color / Albedo", "Color / Variant", "Height / Displacement",
        "Mask / Generic", "Mask / Specular", "Mask / Opacity", "Vector", "Keep Unknown",
        "Tool Axe", "Tool Broom", "Tool Farmscythe", "Tool Fishingrod", "Tool Flute",
        "Tool Hammer", "Tool Harpoon", "Tool Hayfork", "Tool Hoe", "Tool Pan",
        "Tool Pickaxe", "Tool Pipe", "Tool Shovel", "Sword Aux", "Towershield", "Handcannon",
        "Sword", "Axe", "Bow", "Dagger", "Mace", "Shield", "Wand",
        "Spear", "Hammer", "Musket", "Quiver", "Gauntlet", "Fan", "Fist",
        "Main weapon", "Second weapon", "Ranged", "(nowhere)", "case",
        # The Tattoos menu takes its captions from the model table.
        "Kliff's body", "Kliff's face", "Damiane's body", "Damiane's face", "Oongka's body", "Oongka's face",
        "{value_0} tiny", "{value_0} normal", "{value_0} large", "{value_0} risky (risky)",
        "Shortcut: {value_0}",
        "color, ui, emissive, impostor", "normal, height, vector, roughness, mask, unknown",
        # Effect emitter controls are labels in the typed domain field table.
        "Infinite particle life (0/1)",
        "Repeat lifetime curves (0/1)",
        "Spawn type (0 = point)",
        "Surface density",
        "Uniform surface density (0/1)",
        "Surface volume (types 5/6)",
        "Surface: Item",
        "Surface: Character",
        "Surface: None",
        "Preview surface for attached particles. A missing surface produces no particles. This selection does not change the exported game target binding.",
        "For surface spawning: X offsets along the normal, Y controls triangle spread (0-1), Z is the outer radius (0 = unlimited), W is the inner radius. Radii apply to type 6.",
        "0 spawns at the origin. 5 samples a mesh surface. 6 samples a target surface inside the volume. Changing this edits the exported effect.",

        # New Item virtual rows and worker-prepared review text have no widget sink.
        "Change", "Built for: {value_0}", "Current game: {value_0}",
        "Compared files:", "Required review:",
        "Game build changed. The file comparison below determines whether an update is possible.",
        "This checks recorded data and merge conflicts. In-game behavior still needs testing.",
        "{value_0} · action {value_1}", "{value_0} · {value_1}–{value_2} · +{value_3}",
        # Shader experiment labels and notes come from the typed domain catalogue.
        "Transparent surface blending (experimental)",
        "Requires a plain opaque, glowing or translucent material with a base colour texture, or an existing transparent surface blending material.",
        "Colour mixing", "Surface detail and shine", "Colour reduction",
        "Roughness", "Metallic",
        "Character visibility test (global, experimental)",
        "The base mod already includes the global character visibility test. Use a base without that test for an off comparison.",
        "The global character visibility test requires the game's character render definition.",
        "Cannot prepare the global character visibility test: {value_0}",
        "Cannot turn off the character visibility test in this existing package safely. Export to a new mod folder for the off comparison.",
        "Global character visibility test: affects every material using transparent surface blending, including character eyes. Render order and lighting remain unverified; test in game. Remove this test mod for the stock comparison.",
        "Blends this surface with what is behind it. Colour mixing and Colour reduction control colour coverage; "
        "Surface detail and shine controls highlights and normal-map detail separately. "
        "The preview is approximate. Test lighting, depth and shadows in game.",
        'Amplitude U',
        'Amplitude V',
        'Surface detail and roughness',
        'Apply shader controls',
        'Band exponent',
        'Band width',
        "Binary cutout, not glass. Higher progress reveals more of the surface. Uses the source mask, or the game's wing mask. Changing a Plain PBR shader is experimental.",
        'Centre mode (0/1/2)',
        'Choose experiment',
        'Cross-grain scale',
        'Cross-grain tear',
        'Detail strength changes normals, not transparency. The roughness byte only acts when the source hair dye has nonzero alpha; editing it never enables or changes dye colour.',
        'Dissolve ratio',
        'Dye roughness byte',
        'Edge colour RGB',
        'Edge glow',
        'Edge width',
        'Glow colour RGB',
        'Glow ratio',
        'Hardness',
        'Invert progress mask',
        'Invert sphere mask',
        'Length-grain scale',
        'Moving hair textures',
        'Noise scale',
        'Noise speed UV',
        'Noise strength',
        'Normal detail scale',
        'Normal detail strength',
        'Object dissolve',
        'Patterned reveal',
        'Glowing band sweep',
        'Radius',
        'Requires HairAnimatedUV and decoded vertex green below white. Speed uses the raw shader time scale; preview timing and game shadows may differ. Zero amplitude stops motion.',
        'Requires a Poster material. Progress drives a colour/glow sweep, not disappearance. Between 0.001 and 1 the sweep ignores glow ratio. The viewport approximates the band and lighting; game activation remains experimental.',
        'Requires a TornCloth material and vertex colour R/G. White R/G disables the tears. Without decoded vertex colours the viewport leaves the shape unchanged.',
        'Restore shader controls',
        'Reveal progress',
        'Selected parts have different shader settings. Applying replaces their explicit overrides.',
        'Spatial frequency U',
        'Spatial frequency V',
        'Speed U',
        'Speed V',
        'Static Dissolve materials only. Centre: 0 player, 1 object pivot, 2 world. Larger ratio removes more unless inverted. The viewport approximates noise and edge lighting; player-relative mode stays visible because no game player position is available.',
        'Sweep progress',
        'These controls preserve the source maps. Game shader activation, shadows and timing still require an in-game test.',
        'Torn cloth',
        'Unchecked fields retain authored values. Compatibility is checked when applying.',
        'World centre XYZ',
        # Experimental replacement controls are drawn by the compiled Rust UI.
        # Vertex inspector labels are shared with the native editor catalog.
        "Vertex Parameters", "Edit Position XYZ", "Edit UV0", "Edit Normal XYZ",
        "Refresh values", "No current inspection. Refresh values to retry.",
        "Edit Skin Weights", "Selected bone influences", "Stage weight change",
        "Open Cloth Controls", "Previous vertices", "Next vertices", "Vertex values",
        "Model editing space", "Model editing space (neutral appearance)",
        "Apply to {value_0} vertices", "Mixed", "Unchanged", "Discard", "Set", "Offset",
        "Selection or mesh changed. Pending inputs were discarded.",
        "Vertex Parameters is unavailable with this host/helper combination.",
        "Viewing a row does not change the batch selection.",
        "This selection has no proven source mapping for same-count channel edits.",
        "Skin weights are read-only while neutral appearance uses different bone transforms; changing them could move saved vertices.",
        "Experimental: positioning, scale or animation may be wrong in game. Skin weights are transferred from the original part; export reverses its neutral display transform.",
        # Item Finder's new definition-based facets arrive through typed worker rows.
        "Ships", "Sails", "Figureheads", "Sterns", "Cannons", "Teleporters",
        "Ship Blueprints", "Blueprint Parts", "Equipment Blueprints", "Ship Materials",
        "Trade Goods", "Packaged Cargo", "Mount Gear", "Vehicle Gear", "Memory Fragment",
        "Upgrade Material", "Sea Life", "Insects", "Buildings / Tents",
        "Doors / Windows / Fences", "Relic", "Recovered item definition / equip type",
        "Armor", "Accessory", "Alchemy Ingredients", "Camp Resources",
        "Horse Feed", "Inventory Expansion", "Mount Supplies", "Seeds",
        "Small Animals", "Test Items", "Socket Gear", "Other Consumable",
        "Miscellaneous", "Container", "Housing / Prop", "Progression / Reward",
        "Reward", "Body / Appearance",
        # Body & Face Finder facets/statuses arrive through typed worker rows.
        "Whole character", "Head", "Facial detail", "Beard", "Unclassified",
        "Humanoids", "Player families", "Creatures", "NPCs", "Mounts", "Objects", "Towers",
        "Humanoids ({value_0})", "Head ({value_0})",
        "Unresolved model", "Ambiguous", "Embedded face",
        "The previous preview is still shown.",
        "Queued", "Reading model details…", "Checking preview cache…", "Finding model files…",
        "Preparing model files…", "Waiting for a matching preview…", "Preparing model geometry…",
        "Preparing model textures…", "Saving preview…", "Rendering thumbnail…", "Retrying preview…",
        # Preview Core selects recovery guidance by the native filesystem error.
        "A required file is missing. Refresh the archive catalogue and select the model again.",
        "Access was denied. Check permissions for the workspace and source files.",
        "A file path is too long. Use a shorter app or workspace location.",
        "A file path is invalid. Check the workspace and source locations.",
        "Select the model again to retry.",
        # Native helper progress stages, storage hints, and recoverable stall notices (cdmw/core/helper_progress.py & filesystem.py).
        "Starting native helper…", "Reading model data…", "Indexing archive tables…",
        "Parsing model geometry…", "Resolving model materials…", "Decoding model textures…",
        "Writing preview package…", "Uploading mesh parts…", "Snapshotting mesh parts…",
        "Exporting mesh snapshot…", "Restoring mesh parts…", "Opening native mesh session…",
        "Exporting native mesh session…", "Building replacement output…", "Working…",
        "network storage", "external/removable storage", "synced cloud folder",
        "non-NTFS storage ({value_0})", "cold archive scan",
        "{value_0} ({value_1}/{value_2})", "{value_0} · {value_1}s", "{value_0} · {value_1}s · {value_2}",
        "No progress after {value_0}s ({value_1}). Likely slowed by {value_2}. Click Retry to continue.",
        "No progress after {value_0}s ({value_1}). Check whether storage or antivirus scanning delayed the helper, then click Retry.",
        "Operation exceeded its time limit after {value_0}s ({value_1}). Likely slowed by {value_2}. Click Retry to continue.",
        "Operation exceeded its time limit after {value_0}s ({value_1}). Check whether storage or antivirus scanning delayed the helper, then click Retry.",
        "No progress while running native helper. Click Retry to continue.",
        # Archive action menus remove the file-dialog ellipsis from this label.
        "Replace Mesh from File",
        # Shared preview combo labels arrive through imported option tables.
        # Keep their Qt translations independent of the help's wording.
        "Solid (Textured)", "Faces (No Textures)", "Faces + Wire", "Wire",
        "Vertices", "Wire + Vertices", "X-Ray", "Solid", "Faces", "Face+W",
        "Verts", "Wire+V",
        # Lazy shell registration supplies this title through a factory call.
        "Texture Recolor",
        # New Item reports use deferred ModelFiles fields and a typed rig error.
        "The imported skin weights reference bones outside the target palette.",
        "Armour weight donor: {value_0}",
        "Armour weights were transferred from the character body. Check fit and deformation; cloth simulation is not rebuilt.",
        # Shared core material errors surface through New Item and Mesh Editor.
        "Translucency settings must name unique selected parts.",
        "Parts sharing one material cannot use different translucency settings. Keep them as separate materials.",
        "Light absorption", "Medium absorption", "Dense absorption",
        "The material has no editable parameter vector.",
        "Translucency material bindings were not found: {value_0}",
        "Translucency material sidecar exceeds the supported size limit.",
        "{value_0}: this material has no base colour texture. Convert it to Plain PBR before using translucency.",
        # Pure overlay composition errors reach the installed-overlay dialog.
        "Overlay conflict in {value_0}; both installs change the same record.",
        "Unsupported table directory layout.",
        "Incomplete table row directory.",
        "Duplicate primary keys in an overlay table.",
        "Table layout changed in {value_0}.",
        "Unsupported icon registry in {value_0}.",
        "Both table files are required to compose {value_0}.",
        "Overlay conflict in {value_0}; overlapping file edits cannot be separated safely.",
        "Shop price: {value_0} owned perk copies with zero price contribution; bonuses retained",
        "The {value_0} table has no localization for perk {value_1}: {value_2}",
        # Placement's model headers and prepared checks are indirect data sinks.
        "Use", "Target file", "Replacement", "Action", "Rig", "Variant", "Checks", "Shared impact",
        "Passed", "Warning", "Unverified", "Blocked", "Scope", "Payload", "Timing", "File set",
        "Contact", "Transitions", "In game", "Relationship coverage", "Full/LOD companion",
        "Part-shrink settings", "Retarget alignment", "Movement compatibility", "Bone mapping",
        "Motion differences", "Animation scale metadata", "Destination fit", "Character proportions",
        "Clearance", "Attachment binding", "Attachment events", "Attachment track", "Installed placement source",
        "Placement only", "Draw and stow only", "Draw, stow, and stowed locomotion",
        "Full-body family replacement (advanced)",
        # Prepared evidence and preview notes are rendered through deferred data models.
        "Chart handoffs: Passed; initial state selected manually",
        "Chart handoffs: Unverified — {value_0}",
        "Chart handoffs: Unverified for this preview; using the initial state",
        "Automatic parameter calculation: Unverified; manual inputs precede the stored parameter scale",
        "Stored character scale: {value_0}; automatic actor inputs Unverified",
        "Previous-motion weights: Unverified; inspecting manually initialized weights",
        "Unsupported initial weight mode: {value_0}",
        "Degenerate stored triangles: excluded from interpolation",
        "Runtime action selection, conditions and inherited attachment state are not simulated",
        "Attachment deformation: Unverified — {value_0}",
        "{value_0} (0x{value_1}) is an optional leaf absent from this mesh; no target bone descends from it. Witness: {value_2}; SHA-256 {value_3}",
        "Weighted slots {value_0} exceed the validated {value_1}-bone palette",
        "An attachment event lies beyond this clip duration",
        "An event socket frame is unavailable in this preview state",
        "Attachment events on a chart blendspace are not simulated",
        "Chart actions disagree on this part's attachment timeline",
        "No decoded action timeline references this clip",
        "No attachment events address this part",
        "This action also changes equipment or docking through unsupported events",
        "Event conditions are not simulated",
        "Event execution flags are unsupported",
        "Event interval is unsupported",
        "Socket blend interpolation is not simulated",
        "Event uses an unsupported execution branch",
        "Equipment-slot lookup is unresolved",
        "All-parts mode is unsupported",
        "Explicit socket pair is incomplete",
        "Global chart events are not simulated",
        "Abort",
        "Apply",
        "AES",
        "ChaCha20",
        "Cancel",
        "Close",
        "Context",
        "Discard",
        "Help",
        "Hint",
        "ICE",
        "Ignore",
        "LZ4",
        "No",
        "No Matching Topics",
        "No to All",
        "No placement chain",
        (
            "No topic contains every search word. Try fewer words or search for "
            "a tool, action, file format, or setting."
        ),
        "OK",
        "Open",
        "Partial",
        "Path hint",
        "QuickLZ",
        "Reset",
        "Restore Defaults",
        "Retry",
        "Save",
        "Save All",
        "Texture Research",
        "Updating app colors and preview panes...",
        "Yes",
        "Yes to All",
        "Zlib",
        "{value_0}; unresolved {value_1}",
        "animation",
        "authoritative",
        "auto-fixed",
        "cloth",
        "context",
        "cross_package",
        "derived_family_heuristic",
        "derived_same_stem",
        "exact_path",
        "full",
        "info",
        "lod",
        "manual",
        "material_sidecar",
        "mesh",
        "metadata",
        "model ok",
        "partial",
        "path_normalized",
        "pending",
        "recommended",
        "requires-manual-review",
        "required",
        "resolved",
        "selected",
        "skeleton",
        "structural",
        "texture",
        "warning",
        "{count} files",
        "{count} topics",
        # Shared-memory descriptor validation is owned by the pure mesh domain.
        # Its error is presented by the UI, but domain files are not scanned.
        "Invalid resident interaction transaction descriptor.",
        # Associated Assets group headers. They are rendered from
        # `cdmw.domain.archives.association_vocabulary.ASSET_FAMILY_GROUP_ORDER`
        # so the panel, the dialog and the graph builder cannot disagree about
        # which groups exist, and `cdmw/domain` is not a scanned source root.
        # Without these the headers would quietly fall back to English.
        "Animation / Motion",
        "Attachment / Placement",
        "Audio / Video",
        "Item Icons",
        "Material",
        "MeshInfo",
        "Other",
        "Physics / HKX",
        "Prefab / Metadata",
        "Selected Model",
        "Skeleton / Rig",
        "Textures",
        # Kliff's Character Creator look: `creator_look.look_report_lines`,
        # the preparation's notes and errors, and the per-model lines reach
        # Body & Face Finder's result message joined into one HTML string.
        "Kliff is built on the male human base look.",
        "Kliff is built on the female human base look.",
        "Kliff is built on the male orc base look.",
        "Kliff is built on the female orc base look.",
        "Kliff is built on the male dwarf base look.",
        "Kliff is built on the female dwarf base look.",
        "Kliff is built on the male goblin base look.",
        "Kliff is built on the female goblin base look.",
        "Height {value_0}%: body scale {value_1} becomes {value_2} in game; not applied to the FBX files.",
        "Height {value_0}%; not applied to the FBX files.",
        "Head scale {value_0}; not applied to the FBX files.",
        "Face details come from {value_0}; not exported.",
        "{value_0} colour and slider values; not exported.",
        "FBX written for {value_0}",
        "No FBX written for {value_0}",
        "{value_0}.prefab is not in the loaded archives; that part is skipped.",
        "{value_0} names no model; that part is skipped.",
        "Not in the loaded archives: {value_0}",
        "{value_0} is at {value_1} archive paths; CDMW cannot tell which one the game loads.",
        "The archive lookup for the look's prefabs was cut short.",
        "None of the look's prefabs is in the loaded archives.",
        "{value_0} was not prepared by the archive worker.",
        "The look's prefabs name no model.",
        "The archive lookup for the look's models was cut short.",
        "None of the look's models is in the loaded archives.",
        "{value_0} is missing; reinstall Character Creator.",
        "{value_0} could not be read: {value_1}",
        # Recovery problems (P15 repair A11): the Mesh Editor's status line shows them.
        "Unfinished Mesh Editor edits are not restored while Morph & Refit has a profile open.",
        "Unfinished Mesh Editor edits were made from an earlier state of this draft and were not restored; the draft has changed since.",
        "Unfinished Mesh Editor edits could not be restored ({value_0}). The draft opens as it was last finished.",
        # AI connections (P13 stage C): texts the Settings section and the title mark show at run time.
        " [AI connections on, Full access]",
        " [AI connections on]",
        "AI connections could not start: {value_0}",
        "Allow without asking",
        "An AI app",
        "Ask first",
        "CDMW asks you every time a tool uses the network: no setting, session allowance or Full access answers it.",
        "Change an open session or document; undoable.",
        "Delete a draft or saved work row in the CDMW folder.",
        "Destructive tool",
        "Destructive tools",
        "Edit tool",
        "Edit tools",
        "It changes the open session or document. You can undo it.",
        "It deletes something you made in the CDMW folder. Undo cannot bring it back.",
        "It writes files outside the session (a mod, an export or a draft folder). Nothing is written into the game.",
        "Network tool: sends data off this computer",
        "Output tool",
        "Output tools",
        "Reading a file outside what CDMW has loaded",
        "Write a mod, an export or a draft folder outside the session.",
        # The preview host's status when its helper window cannot be embedded (REPORT-crash item 3).
        "The preview window could not be placed in its viewport (Windows error {value_0}).",
        # Command labels and reasons the registry shows (section 8.7 E8): the palette,
        # Settings > Shortcuts and menus read them at run time, so the scan cannot see them.
        "Command Palette",
        "Texture Editor",
        "First key",
        "Second key",
        "Copy layer or selection",
        "Copy selection to new layer",
        "Cut selection",
        "Paint tool",
        "Erase tool",
        "Fill tool",
        "Gradient tool",
        "Smudge tool",
        "Dodge/Burn tool",
        "Move tool",
        "Rect select tool",
        "Lasso tool",
        "Heal tool",
        "Patch tool",
        "Fit view",
        "Float active layer copy",
        "Hardness harder",
        "Hardness softer",
        "New layer",
        "Open current source in Compare",
        "Open file",
        "Open project",
        "Save project",
        "Paste centered",
        "Paste layer or selection",
        "Send to Item Icons",
        "Send to Textures > Replace",
        "Send to Textures > Upscale",
        "Toggle quick mask overlay",
        "Switch Textures to Edit first.",
        "The Mesh Editor cannot use this key.",
        "The command failed. The log has the details.",
        "This command needs a key, not Ctrl, Alt or Shift on its own.",
        "This command takes Ctrl, Alt or Shift on its own; change it in the Mesh Editor.",
        "Select PAC, PAM or PAMLOD file rows first",
        "Select an archive file first",
        "Select a mesh/model archive entry first",
        "Select a .hkx or .hkt archive entry first",
        "Select a .hkx/.hkt file, or a .pac/.pam/.pamlod model with a related HKX/HKT file, first",
        "Select a structured sidecar/metadata archive entry first",
        "Select an archive file with recoverable asset-family relationships first",
        "Select an .app_xml, .pac/.pam/.pamlod, .prefabdata_xml, .prefab, or .pappt file first",
        "Wait for the current background task to finish",
        "Open a file with recovered Asset Family relationships first",
        # A CDMW OBJ whose companion file does not name its bones (mesh_companion_rig.py), and a
        # rebuilt PAM read back before it is written (mesh_pam_builder.py); both shown at run time.
        "The companion file has weights but not which bones they belong to, so the weights come from the "
        "original model's nearest surface.",
        "The rebuilt PAM does not read back with the faces of {value_0}.",
        "The rebuilt PAM reads back with {value_0} parts instead of {value_1}.",
        # Why the workspace folder cannot change (workspace_location.py), shown in Settings > Paths.
        "CDMW already keeps its files in {value_0}.",
        "Choose a folder outside the current workspace {value_0}.",
        "Choose a folder with its full path: {value_0}",
        "CDMW cannot write to {value_0}. {value_1}",
        "CDMW cannot read {value_0}. {value_1}",
    }
)
RETIRED_MANUAL_SOURCE_KEYS = frozenset({
    "Recolor Variants",
    "Try Experimental Replacement",
    "Enable experimental replacement",
    "Send to Icon Creator",
    "Send to Texture Replacer",
    "Send to Texture Workflow",
})

_MULTI_VALUE_SINKS = {
    "addItems",
    "setHeaderLabels",
    "setHorizontalHeaderLabels",
    "setVerticalHeaderLabels",
}
#: Calls whose text arguments are declared: name -> (positions, parameter names).
_DECLARED_SINK_ARGUMENTS = {
    "FileMenuItem": ((0, 2), ("text", "run", "tooltip", "enabled", "separated", "key")),
    "_button_item": ((2,), ("browser", "attribute", "text")),
    "ContextCommand": ((1, 6), ("name", "label", "effect", "offered", "run", "needs", "menu_label")),
    "_CurrentPageTabWidget": ((1,), ("parent", "tooltip")),
    "_deferred_workflow_section": ((1,), ("attribute", "title", "builder_name")),
    "add_group": ((0, 1), ("title", "tooltip", "pages")),
}
_PYTHON_SINKS = {
    "QAction",
    "QCheckBox",
    "QCommandLinkButton",
    "QGroupBox",
    "QLabel",
    "QMenu",
    "QListWidgetItem",
    "QPushButton",
    "QRadioButton",
    "QProgressDialog",
    "QTableWidgetItem",
    "QTreeWidgetItem",
    "AlignmentD3D11LoadingRecoveryAction",
    "AlignmentD3D11HostReadyState",
    "AlignmentD3D11StatusPresentation",
    "ArchiveModelTextureReference",
    "ArchivePreviewResult",
    "CompatibilityFinding",
    "SkinPolicyOption",
    "SkinImportAssessment",
    "VirtualSessionStatus",
    "AssetAuthoringHelperSpec",
    "CompactToolSpec",
    "ContextCommand",
    "FileMenuItem",
    "TaskStartPage",
    "_CurrentPageTabWidget",
    "_button_item",
    "_deferred_workflow_section",
    "add_group",
    "build_region_slider_profile",
    "EmptyStateTreeWidget",
    "Guide",
    "MeshImportSetupSelection",
    "MeshImportSupplementalFileSpec",
    "MeshEditorAction",
    "ModelPreviewData",
    "ProviderPreset",
    "PreviewHelpPresentation",
    "ReplacementAssetProfile",
    "ResearchTreeColumnSpec",
    "Section",
    "SourcePartContextActionSpec",
    "SourcePartsPendingPresentation",
    "Term",
    "ArchiveBackendError",
    "OverlayConflict",
    "EditError",
    "FileNotFoundError",
    "PermissionError",
    "RuntimeError",
    "RunCancelled",
    "TypeError",
    "ValueError",
    "ArchiveWorkflowDependenciesUnavailable",
    "addAction",
    "add",
    "addButton",
    "addItem",
    "addItems",
    "addMenu",
    "addRow",
    "add_row",
    "addSection",
    "addTab",
    "appendHtml",
    "appendLog",
    "appendPlainText",
    "append_archive_log",
    "append_log",
    "clear_model",
    "clear_preview",
    "critical",
    "drawText",
    "emit",
    "getItem",
    "getOpenFileName",
    "getOpenFileNames",
    "getExistingDirectory",
    "getColor",
    "getDouble",
    "getInt",
    "getFont",
    "getMultiLineText",
    "getSaveFileName",
    "getText",
    "information",
    "insertTab",
    "insertHtml",
    "insertPlainText",
    "log",
    "_log_progress",
    "_resolve_package_output_path",
    "on_log",
    "progress",
    "question",
    "raise_if_cancelled",
    "report",
    "setDescription",
    "setAccessibleDescription",
    "setAccessibleName",
    "setHeaderData",
    "setData",
    "setHeaderLabels",
    "setHtml",
    "setLabelText",
    "setDetailedText",
    "setFormat",
    "setInformativeText",
    "setItemData",
    "setItemText",
    "setIconText",
    "setPlaceholderText",
    "setPlainText",
    "setPrefix",
    "setStatusMessage",
    "setStatusTip",
    "setSubTitle",
    "setSuffix",
    "setTabToolTip",
    "setTabText",
    "setText",
    "setTitle",
    "setToolTip",
    "setVerticalHeaderLabels",
    "setWhatsThis",
    "setWindowTitle",
    "setHorizontalHeaderLabels",
    "set_status_message",
    "set_empty_state",
    "showText",
    "showMessage",
    "start",
    "tr",
    "pump_startup_splash",
    "set_detail",
    "update_pyinstaller_boot_splash",
    "write_startup_splash_command",
    "write_startup_splash_payload",
    "_update_startup_splash",
    "_append_log",
    "_log",
    "_send_dotnet_command_result",
    "_set_action_button_state",
    "_set_alignment_d3d11_progress",
    "_set_archive_cache_health",
    "_set_archive_load_progress",
    "_set_dotnet_status",
    "_set_inline_preview_status",
    "_set_status",
    "_add_titled_help_header",
    "_add_candidate",
    "_adjustment_param_state",
    "_queue_appearance_apply_step",
    "_push_geometry_undo_snapshot",
    "_set_archive_list_status",
    "_set_archive_warmup_overlay",
    "_set_embedded_dotnet_preview_loading",
    "_set_mesh_edit_row_visible",
    "_simple_morph_command",
    "_push_history",
    "texture_context_kv_row",
    "translate_active_ui_text",
    "_write_crash_report",
    "warning",
    # New Item Studio's tinted vocabulary (cdmw/ui/new_item/ui_kit.py): the text is the first argument
    "DetailsToggle",
    "NoteLabel",
    "intro_label",
    "note",
    "set_note",
    "tinted",
}
_FILE_DIALOG_SINKS = {
    "getExistingDirectory",
    "getOpenFileName",
    "getOpenFileNames",
    "getSaveFileName",
}
_PYTHON_FRAMEWORK_UI_RETURN_METHODS = frozenset({"data", "headerData"})
_CSHARP_WRAPPER_ARG_INDEXES: dict[str, tuple[int, ...] | None] = {
    "AddField": (1,),
    "AddHelpSection": (1, 2),
    "AddPresentationViewButton": (1,),
    "AddSection": (1,),
    "AddToolRailPageButton": (3, 5),
    "AddToolRailToolButton": (3, 5),
    "ApplyOverlayColorButtonStyle": (1,),
    "CameraButton": (0,),
    "ChooseOverlayColor": (0,),
    "CommandButton": (0,),
    "ConfigureCheckBox": (1,),
    "ConfigureCombo": (1, 2, 3, 4, 5, 6),
    "ConfigureMorphStatusLabel": (1,),
    "CreateDockHeader": (1,),
    "CreateMorphCompactCard": (0, 1),
    "GizmoButton": (0,),
    "LabeledControl": (0,),
    "MorphStepLabel": (0,),
    "NavigationChip": (0, 1),
    "OverlayColorButton": (0,),
    "PickPartColour": (1,),
    "SetHelpText": (1,),
    "StyledActionButton": (0,),
    "StyledButton": (0,),
    "ToolButton": (0,),
    "ToolCheckBox": (0,),
}
_CSHARP_CROSS_FILE_UI_RETURN_METHODS = frozenset(
    {
        # Produced in ExperimentForm.Protocol.cs and assigned to _fpsLabel.Text
        # by the timer in the Runtime partial.
        "RendererMetricsText",
    }
)
_HTML_TAG_RE = re.compile(r"(<[^>]+>)")
_HTML_NON_TEXT_BLOCK_RE = re.compile(
    r'<(script|style)\b[^>]*>.*?</\1>|<code translate="no">.*?</code>',
    re.IGNORECASE | re.DOTALL,
)
_WHITESPACE_RE = re.compile(r"\s+")
_CSHARP_UI_SINK_RE = re.compile(
    r"(?:"
    r"\bText\s*=(?!=)|\.Text\s*=(?!=)|SetToolTip\s*\(|MessageBox\.Show\s*\(|"
    r"StatusRequested\?\.Invoke\s*\(|"
    r"Set(?:Status|Hint)\s*\(|SetAccessible|"
    r"Accessible(?:Name|Description)\s*=(?!=)|ToolTipText\s*=(?!=)|"
    r"new\s+(?:Button|Label|CheckBox|RadioButton|GroupBox|ToolStripMenuItem|"
    r"ToolStripButton|TabPage|ComboBoxItem)\s*[\(\{]|"
    r"\.Items\.Add\s*\(|\.Items\.AddRange\s*\(|\.TabPages\.Add\s*\("
    r")"
)
_CSHARP_MAX_SINK_REGION_CHARS = 8_000



def _looks_like_translatable_text(value: str) -> bool:
    text = _WHITESPACE_RE.sub(" ", str(value or "").strip())
    if len(text) < 1 or len(text) > 4_000 or not re.search(r"[A-Za-z]", text):
        return False
    if text.startswith(("http://", "https://", "file://", "#", ".", "*.")):
        return False
    if text.startswith("--"):
        return False
    if ";;" in text or "\\" in text:
        return False
    if "/" in text and " " not in text and "{" not in text:
        return False
    if re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+", text):
        return False
    if re.search(r"\b(?:rgba?|hsla?)\s*\(", text, re.IGNORECASE):
        return False
    if re.search(
        r"\b(?:border|padding|margin|background|font-size|min-height|text-align)\s*:",
        text,
        re.IGNORECASE,
    ):
        return False
    if re.fullmatch(r"[{}()[\].,;:+\\/<>=_*|#%$@!?0-9 -]+", text):
        return False
    if re.fullmatch(
        r"(?:\{[A-Za-z_][A-Za-z0-9_]*(?:![^}:]+)?(?::[^}]+)?\}\s*)+",
        text,
    ):
        return False
    return True


def _html_segments(value: str) -> tuple[str, ...]:
    text = str(value or "")
    if "<" not in text or ">" not in text:
        return (text,) if _looks_like_translatable_text(text) else ()
    text = _HTML_NON_TEXT_BLOCK_RE.sub("", text)
    segments: set[str] = set()
    for segment in _HTML_TAG_RE.split(text):
        if not segment or segment.startswith("<"):
            continue
        normalized = _WHITESPACE_RE.sub(
            " ",
            html.unescape(segment).strip(),
        )
        # Runtime rich-text translation keeps punctuation after an inline tag.
        # A leading ". " is sentence text here, not the path-like value that
        # the general source filter deliberately excludes.
        sentence_after_tag = (
            normalized[1:].lstrip()
            if normalized.startswith(". ")
            else normalized
        )
        if _looks_like_translatable_text(
            normalized
        ) or _looks_like_translatable_text(sentence_after_tag):
            segments.add(normalized)
    return tuple(sorted(segments))


def _python_call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return ""


def _normalized_format_template(value: str) -> str:
    try:
        parsed = tuple(string.Formatter().parse(str(value)))
    except ValueError:
        return str(value)
    output: list[str] = []
    positional_index = 0
    for literal, field, format_spec, conversion in parsed:
        output.append(literal.replace("{", "{{").replace("}", "}}"))
        if field is None:
            continue
        field_name = str(field)
        if not field_name or field_name.isdigit():
            field_name = f"value_{positional_index}"
            positional_index += 1
        rendered = "{" + field_name
        if conversion:
            rendered += f"!{conversion}"
        if format_spec:
            rendered += f":{format_spec}"
        output.append(rendered + "}")
    return "".join(output)


def _python_source_template(
    node: ast.AST,
    *,
    placeholder_index: int = 0,
    allow_placeholder: bool = False,
) -> tuple[str, int]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, placeholder_index
    if isinstance(node, ast.JoinedStr):
        output: list[str] = []
        current_index = placeholder_index
        for value in node.values:
            if isinstance(value, ast.Constant):
                output.append(str(value.value))
                continue
            output.append(f"{{value_{current_index}}}")
            current_index += 1
        return "".join(output), current_index
    if (
        isinstance(node, ast.Call)
        and _python_call_name(node) in {"translate", "translate_rendered"}
        and node.args
    ):
        return _python_source_template(
            node.args[0],
            placeholder_index=placeholder_index,
            allow_placeholder=allow_placeholder,
        )
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        return (
            _normalized_format_template(node.func.value.value),
            placeholder_index,
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, next_index = _python_source_template(
            node.left,
            placeholder_index=placeholder_index,
            allow_placeholder=True,
        )
        right, next_index = _python_source_template(
            node.right,
            placeholder_index=next_index,
            allow_placeholder=True,
        )
        return left + right, next_index
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Mod)
        and isinstance(node.left, ast.Constant)
        and isinstance(node.left.value, str)
    ):
        raw = str(node.left.value)
        current_index = placeholder_index

        def replacement(match: re.Match[str]) -> str:
            nonlocal current_index
            if match.group(0) == "%%":
                return "%"
            result = f"{{value_{current_index}}}"
            current_index += 1
            return result

        return (
            re.sub(
                r"%%|%(?:\([^)]+\))?[-+#0 ]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa]",
                replacement,
                raw,
            ),
            current_index,
        )
    if allow_placeholder and isinstance(
        node,
        (
            ast.Attribute,
            ast.Call,
            ast.Name,
            ast.Subscript,
        ),
    ):
        return f"{{value_{placeholder_index}}}", placeholder_index + 1
    return "", placeholder_index


def _python_source_value(node: ast.AST) -> str:
    value, _next_index = _python_source_template(node)
    return value


def _python_candidate_nodes(call: ast.Call, sink: str) -> Iterable[ast.AST]:
    if sink == "build_region_slider_profile":
        # The built-in profile name is visible; generated IDs remain machine data.
        for keyword in call.keywords:
            if keyword.arg == "name":
                yield keyword.value
        return
    if sink == "VirtualSessionStatus":
        yield from _python_wrapper_candidates(call, (1,), (("state", "detail", "generation", "pid"),))
        return
    if sink == "CompatibilityFinding":
        # Mod labels and virtual paths are user data, not translation keys.
        yield from _python_wrapper_candidates(call, (0, 3), (("status", "mods", "path", "detail"),))
        return
    if sink == "SkinPolicyOption":
        # The policy is a machine value; the reason is shown on the choice.
        yield from _python_wrapper_candidates(call, (2,), (("policy", "available", "reason"),))
        return
    if sink == "SkinImportAssessment":
        # Part names are user data; the summary is shown under the choices.
        yield from _python_wrapper_candidates(
            call, (3,), (("rigged_parts", "options", "over_capacity", "summary", "static_target"),)
        )
        return
    if sink == "CompactToolSpec":
        # The remaining fields are stable tool/icon identifiers, not UI text.
        yield from _python_wrapper_candidates(
            call, (1, 2), (("key", "label", "category", "icon"),)
        )
        return
    if sink in _DECLARED_SINK_ARGUMENTS:
        # The other arguments are handlers, state and machine keys.
        indexes, names = _DECLARED_SINK_ARGUMENTS[sink]
        yield from _python_wrapper_candidates(call, indexes, (names,))
        return
    if sink == "TaskStartPage":
        # (question, tasks, more): a task is (key, title, description, icon, handler).
        rows = [*call.args[1:], *(keyword.value for keyword in call.keywords if keyword.arg in {"tasks", "more"})]
        yield from call.args[:1]
        for table in rows:
            for row in table.elts if isinstance(table, (ast.List, ast.Tuple)) else ():
                if isinstance(row, (ast.List, ast.Tuple)):
                    yield from row.elts[1:3]
        return
    if sink in {"information", "warning", "critical", "question"}:
        indexes = (1, 2)
    elif sink in {"getOpenFileName", "getOpenFileNames", "getSaveFileName"}:
        indexes = (1, 3)
    elif sink == "getExistingDirectory":
        indexes = (1,)
    elif sink in {"getText", "getMultiLineText"}:
        indexes = (1, 2)
    elif sink == "getItem":
        indexes = (1, 2, 3)
    elif sink == "addTab":
        indexes = (1,)
    elif sink == "insertTab":
        indexes = (2,)
    elif sink in _MULTI_VALUE_SINKS:
        indexes = tuple(range(len(call.args)))
    else:
        indexes = tuple(range(len(call.args)))
    for index in indexes:
        if index >= len(call.args):
            continue
        candidate = call.args[index]
        if isinstance(candidate, (ast.List, ast.Tuple)):
            yield from candidate.elts
        else:
            yield candidate
    for keyword in call.keywords:
        if keyword.arg is not None:
            yield keyword.value
    if sink in {"write_startup_splash_command", "write_startup_splash_payload"}:
        for keyword in call.keywords:
            if keyword.arg in {"detail", "message_key"}:
                yield keyword.value


def _python_file_filter_nodes(call: ast.Call, sink: str) -> Iterable[ast.AST]:
    if sink not in _FILE_DIALOG_SINKS or sink == "getExistingDirectory":
        return
    if len(call.args) > 3:
        yield call.args[3]
    for keyword in call.keywords:
        if keyword.arg == "filter":
            yield keyword.value


def _file_filter_labels(value: str) -> tuple[str, ...]:
    labels: list[str] = []
    for raw_part in str(value or "").split(";;"):
        part = raw_part.strip()
        match = re.fullmatch(r"(?P<label>.*?)\s*\([^()]*\)\s*", part)
        label = (match.group("label") if match else "").strip()
        if _looks_like_translatable_text(label):
            labels.append(label)
    return tuple(labels)


def _python_parameters(
    definition: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[str, ...]:
    arguments = definition.args
    parameters = tuple(
        argument.arg
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        )
    )
    if parameters and parameters[0] in {"self", "cls"}:
        return parameters[1:]
    return parameters


def _walk_python_function_body(
    definition: ast.FunctionDef | ast.AsyncFunctionDef,
) -> Iterable[ast.AST]:
    stack = list(reversed(definition.body))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda),
        ):
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(node))))


def _python_argument_for_index(
    call: ast.Call,
    index: int,
    signatures: Iterable[tuple[str, ...]],
) -> Iterable[ast.AST]:
    if index < len(call.args):
        yield call.args[index]
        return
    keyword_map = {
        keyword.arg: keyword.value
        for keyword in call.keywords
        if keyword.arg is not None
    }
    for signature in signatures:
        if index < len(signature) and signature[index] in keyword_map:
            yield keyword_map[signature[index]]


def _python_wrapper_candidates(
    call: ast.Call,
    indexes: Iterable[int],
    signatures: Iterable[tuple[str, ...]],
) -> Iterable[ast.AST]:
    for index in sorted(set(indexes)):
        yield from _python_argument_for_index(call, index, signatures)


def _python_assigned_names(target: ast.AST) -> tuple[str, ...]:
    if isinstance(target, ast.Name):
        return (target.id,)
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
    ):
        return (f"{target.value.id}.{target.attr}",)
    if isinstance(target, (ast.List, ast.Tuple)):
        return tuple(
            name
            for element in target.elts
            for name in _python_assigned_names(element)
        )
    return ()


def _python_local_assignments(
    definition: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    body: list[ast.AST] | None = None,
) -> dict[str, tuple[ast.AST, ...]]:
    if body is None:
        body = list(_walk_python_function_body(definition))
    assignments: dict[str, list[ast.AST]] = defaultdict(list)
    for node in body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for name in _python_assigned_names(target):
                    assignments[name].append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            for name in _python_assigned_names(node.target):
                assignments[name].append(node.value)
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
            for name in _python_assigned_names(node.target):
                assignments[name].append(node.value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, (ast.Name, ast.Attribute))
            and node.func.attr in {"add", "append", "extend", "insert"}
        ):
            target_names = _python_assigned_names(node.func.value)
            if not target_names:
                continue
            if node.func.attr in {"add", "append"} and node.args:
                values = (node.args[0],)
            elif node.func.attr == "insert" and len(node.args) > 1:
                values = (node.args[1],)
            elif node.func.attr == "extend" and node.args:
                extension = node.args[0]
                values = (
                    tuple(extension.elts)
                    if isinstance(extension, (ast.List, ast.Set, ast.Tuple))
                    else (extension,)
                )
            else:
                values = ()
            for name in target_names:
                assignments[name].extend(values)

    assignment_view = {
        name: tuple(values)
        for name, values in assignments.items()
    }

    def iterable_rows(
        node: ast.AST,
        seen: frozenset[int] = frozenset(),
    ) -> tuple[ast.AST, ...]:
        node_id = id(node)
        if node_id in seen:
            return ()
        next_seen = seen | {node_id}
        rows: list[ast.AST] = []
        for expanded in _python_expand_local_value(node, assignment_view):
            if isinstance(expanded, (ast.List, ast.Set, ast.Tuple)):
                rows.extend(expanded.elts)
            elif isinstance(expanded, ast.Dict):
                rows.extend(key for key in expanded.keys if key is not None)
            elif (
                isinstance(expanded, ast.Call)
                and _python_call_name(expanded)
                in {"enumerate", "reversed", "sorted", "tuple", "list"}
                and expanded.args
            ):
                nested = iterable_rows(
                    expanded.args[0],
                    next_seen | {id(expanded)},
                )
                if _python_call_name(expanded) == "enumerate":
                    rows.extend(
                        ast.Tuple(
                            elts=[ast.Constant(index), value],
                            ctx=ast.Load(),
                        )
                        for index, value in enumerate(nested)
                    )
                else:
                    rows.extend(nested)
            elif (
                isinstance(expanded, ast.Call)
                and _python_call_name(expanded) == "zip"
                and expanded.args
            ):
                columns = tuple(
                    iterable_rows(
                        argument,
                        next_seen | {id(expanded)},
                    )
                    for argument in expanded.args
                )
                if columns and all(columns):
                    rows.extend(
                        ast.Tuple(
                            elts=list(values),
                            ctx=ast.Load(),
                        )
                        for values in zip(*columns)
                    )
            elif (
                isinstance(expanded, ast.Call)
                and isinstance(expanded.func, ast.Attribute)
                and expanded.func.attr == "items"
            ):
                for mapping in _python_expand_local_value(
                    expanded.func.value,
                    assignment_view,
                ):
                    if not isinstance(mapping, ast.Dict):
                        continue
                    rows.extend(
                        ast.Tuple(
                            elts=[key, value],
                            ctx=ast.Load(),
                        )
                        for key, value in zip(mapping.keys, mapping.values)
                        if key is not None
                    )
        return tuple(rows)

    for node in body:
        if not isinstance(node, (ast.For, ast.comprehension)):
            continue
        target = node.target
        for row in iterable_rows(node.iter):
            if isinstance(target, (ast.List, ast.Tuple)) and isinstance(
                row,
                (ast.List, ast.Tuple),
            ):
                for target_element, value in zip(target.elts, row.elts):
                    for name in _python_assigned_names(target_element):
                        assignments[name].append(value)
            else:
                for name in _python_assigned_names(target):
                    assignments[name].append(row)
    return {
        name: tuple(values)
        for name, values in assignments.items()
    }


def _python_module_assignments(tree: ast.Module) -> dict[str, tuple[ast.AST, ...]]:
    assignments: dict[str, list[ast.AST]] = defaultdict(list)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for name in _python_assigned_names(target):
                    assignments[name].append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            for name in _python_assigned_names(node.target):
                assignments[name].append(node.value)
    return {
        name: tuple(values)
        for name, values in assignments.items()
    }


def _python_reference_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    if isinstance(node, ast.Subscript):
        return _python_reference_name(node.value)
    return ""


def _python_expand_local_value(
    node: ast.AST,
    assignments: dict[str, tuple[ast.AST, ...]],
    *,
    seen: frozenset[str] = frozenset(),
) -> Iterable[ast.AST]:
    yield node
    reference_name = _python_reference_name(node)
    if not reference_name or reference_name in seen:
        return
    for value in assignments.get(reference_name, ()):
        yield from _python_expand_local_value(
            value,
            assignments,
            seen=seen | {reference_name},
        )


@dataclass(slots=True)
class _PythonFunction:
    name: str
    parameters: tuple[str, ...]
    calls: list[ast.Call]
    returns: list[ast.Return]
    assignments: dict[str, tuple[ast.AST, ...]]


@dataclass(slots=True)
class _PythonModule:
    relative: str
    assignments: dict[str, tuple[ast.AST, ...]]
    calls: list[ast.Call] = field(default_factory=list)
    functions: list[_PythonFunction] = field(default_factory=list)
    constructors: list[tuple[str, _PythonFunction]] = field(default_factory=list)


def _index_python_module(path: Path, tree: ast.Module) -> _PythonModule:
    """Keep only the facts needed across passes, scoped to this scan."""
    module = _PythonModule(path.relative_to(ROOT).as_posix(), _python_module_assignments(tree))
    constructor_names: dict[ast.AST, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            # Also keep calls outside function bodies (defaults, decorators,
            # lambdas, class attributes, etc.) in the original traversal order.
            module.calls.append(node)
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if (
                    isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and member.name == "__init__"
                ):
                    constructor_names[member] = node.name
                    break
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Use the scoped walk for locals. A nested definition has its own
            # assignments, calls and return values, independent of its parent.
            body = list(_walk_python_function_body(node))
            function = _PythonFunction(
                name=node.name,
                parameters=_python_parameters(node),
                calls=[item for item in body if isinstance(item, ast.Call)],
                returns=[item for item in body if isinstance(item, ast.Return) and item.value is not None],
                assignments=_python_local_assignments(node, body=body),
            )
            module.functions.append(function)
            if node in constructor_names:
                module.constructors.append((constructor_names[node], function))
    return module


def _python_ui_return_methods(
    definitions: list[tuple[str, _PythonFunction]],
    wrapper_indexes: dict[str, set[int]],
    signatures: dict[str, set[tuple[str, ...]]],
) -> set[str]:
    by_name: dict[str, list[_PythonFunction]] = defaultdict(list)
    for name, definition in definitions:
        by_name[name].append(definition)
    ui_return_methods = set(_PYTHON_FRAMEWORK_UI_RETURN_METHODS)
    pending = list(ui_return_methods)

    def add_called_helpers(
        candidates: Iterable[ast.AST],
        assignments: dict[str, tuple[ast.AST, ...]],
    ) -> None:
        stack = list(candidates)
        seen_references: set[str] = set()

        def follow(reference: str) -> None:
            # Only reachability matters here. Expand each local once across
            # all paths to it, even in a dense graph of loop-carried aliases.
            # Still walk every expression: a[i()] and a[j()] refer to the
            # same local but may call different helpers.
            if reference and reference not in seen_references and reference in assignments:
                seen_references.add(reference)
                stack.extend(assignments[reference])

        while stack:
            candidate = stack.pop()
            follow(_python_reference_name(candidate))
            for descendant in ast.walk(candidate):
                if isinstance(descendant, ast.Call):
                    called = _python_call_name(descendant)
                    if called in by_name and called not in ui_return_methods:
                        ui_return_methods.add(called)
                        pending.append(called)
                # An f-string hides its parts behind names: `title, text =
                # helper()` then `setText(f"{title}: {text}")` reaches the
                # sink with no Call anywhere under the candidate node. The
                # rendered translation pass resolves such a line as template
                # plus arguments, so the helper's strings are user-visible
                # exactly as if returned to the sink directly. Follow only
                # names interpolated into f-strings; following every
                # reference under a candidate drags identifiers and log
                # fragments into the manifest.
                if isinstance(descendant, ast.FormattedValue):
                    follow(_python_reference_name(descendant.value))

    for _name, definition in definitions:
        for node in definition.calls:
            sink = _python_call_name(node)
            if sink in _PYTHON_SINKS:
                candidates = _python_candidate_nodes(node, sink)
            elif wrapper_indexes.get(sink):
                candidates = _python_wrapper_candidates(
                    node, wrapper_indexes[sink], signatures[sink],
                )
            else:
                continue
            add_called_helpers(candidates, definition.assignments)

    # Reachability only grows. Visit every overload of each newly reached
    # name once, including helpers reached through recursive return chains.
    while pending:
        for definition in by_name.get(pending.pop(), ()):
            for node in definition.returns:
                add_called_helpers((node.value,), definition.assignments)
    return ui_return_methods


def _python_return_source_nodes(
    node: ast.AST,
    assignments: dict[str, tuple[ast.AST, ...]],
    *,
    seen: frozenset[int] = frozenset(),
    visited: set[int] | None = None,
) -> Iterable[ast.AST]:
    if visited is None:
        visited = set()
    if id(node) in seen or id(node) in visited:
        return
    visited.add(id(node))
    reference_name = _python_reference_name(node)
    next_seen = seen | {id(node)}
    if reference_name:
        assigned_values = assignments.get(reference_name, ())
        if assigned_values:
            for assigned_value in assigned_values:
                yield from _python_return_source_nodes(
                    assigned_value,
                    assignments,
                    seen=next_seen,
                    visited=visited,
                )
            return
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        for element in node.elts:
            yield from _python_return_source_nodes(
                element,
                assignments,
                seen=next_seen,
                visited=visited,
            )
    elif isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
        yield from _python_return_source_nodes(
            node.elt,
            assignments,
            seen=next_seen,
            visited=visited,
        )
    elif isinstance(node, ast.Dict):
        for value in node.values:
            yield from _python_return_source_nodes(
                value,
                assignments,
                seen=next_seen,
                visited=visited,
            )
    elif isinstance(node, ast.DictComp):
        yield from _python_return_source_nodes(
            node.value,
            assignments,
            seen=next_seen,
            visited=visited,
        )
    elif isinstance(node, ast.IfExp):
        yield from _python_return_source_nodes(
            node.body,
            assignments,
            seen=next_seen,
            visited=visited,
        )
        yield from _python_return_source_nodes(
            node.orelse,
            assignments,
            seen=next_seen,
            visited=visited,
        )
    elif isinstance(node, ast.BoolOp):
        for value in node.values:
            yield from _python_return_source_nodes(
                value,
                assignments,
                seen=next_seen,
                visited=visited,
            )
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
        and node.args
    ):
        yield from _python_return_source_nodes(
            node.args[0],
            assignments,
            seen=next_seen,
            visited=visited,
        )
    else:
        yield node


def _propagate_python_ui_parameters(
    definitions: list[tuple[str, _PythonFunction]],
    wrapper_indexes: dict[str, set[int]],
    signatures: dict[str, set[tuple[str, ...]]],
) -> None:
    for name, function in definitions:
        signatures[name].add(function.parameters)
        wrapper_indexes.setdefault(name, set())

    # If a callee gains a UI argument, only its callers can learn anything
    # new. Multiple definitions with the same name still share signatures
    # and UI positions, just as they do during source extraction.
    callers: dict[str, list[tuple[str, dict[str, int], ast.Call]]] = defaultdict(list)
    pending = {name for name, indexes in wrapper_indexes.items() if indexes}

    def discover(
        name: str, parameters: dict[str, int], candidates: Iterable[ast.AST],
    ) -> None:
        indexes = wrapper_indexes[name]
        before = len(indexes)
        for candidate in candidates:
            for descendant in ast.walk(candidate):
                if isinstance(descendant, ast.Name) and descendant.id in parameters:
                    indexes.add(parameters[descendant.id])
        if len(indexes) != before:
            pending.add(name)

    for name, function in definitions:
        if not function.parameters:
            continue
        parameters = {parameter: i for i, parameter in enumerate(function.parameters)}
        for node in function.calls:
            sink = _python_call_name(node)
            if sink in _PYTHON_SINKS:
                discover(name, parameters, _python_candidate_nodes(node, sink))
            elif sink in wrapper_indexes:
                callers[sink].append((name, parameters, node))

    while pending:
        sink = pending.pop()
        for name, parameters, node in callers.get(sink, ()):
            candidates = _python_wrapper_candidates(node, wrapper_indexes[sink], signatures[sink])
            discover(name, parameters, candidates)


def _infer_python_ui_wrappers(
    modules: list[_PythonModule],
) -> tuple[
    dict[str, set[int]],
    dict[str, set[tuple[str, ...]]],
    set[str],
]:
    definitions = [
        (function.name, function)
        for module in modules
        for function in module.functions
        if function.name != "__init__"
    ]
    signatures: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    wrapper_indexes: dict[str, set[int]] = {}
    _propagate_python_ui_parameters(definitions, wrapper_indexes, signatures)
    # Constructors consume ordinary wrappers, never the reverse. Keep the
    # two inference phases separate even when a class and function share a name.
    constructors = [entry for module in modules for entry in module.constructors]
    _propagate_python_ui_parameters(constructors, wrapper_indexes, signatures)
    return (
        wrapper_indexes,
        signatures,
        _python_ui_return_methods(definitions, wrapper_indexes, signatures),
    )


def _python_ui_catalogue_sources(
    relative: str,
    assignments: dict[str, tuple[ast.AST, ...]],
) -> Iterable[tuple[str, ast.AST, str]]:
    """Read declared presentation tables whose consumers cross module boundaries."""
    if relative == "cdmw/ui/shell/problem_report_catalog.py":
        names = ("REPORT_TOOLS", "MODEL_SOURCES", "TEXTURE_SOURCES", "INTERFACE_ACTION", "OTHER_ACTION",
                 "MOD_STATES", "MOD_MANAGERS", "INSTALL_METHODS", "GAME_INVOLVEMENT", "ACTION_HELP")
        for name in names:
            for table in assignments.get(name, ()):
                if name == "REPORT_TOOLS" and isinstance(table, (ast.Tuple, ast.List)):
                    # ReportTool's presentation fields; stable keys and old aliases are not UI text.
                    nodes = [field for row in table.elts if isinstance(row, ast.Call) for field in row.args[1:8]]
                else:
                    nodes = [table]
                for node in nodes:
                    for candidate in _python_return_source_nodes(node, assignments):
                        source = _python_source_value(candidate)
                        if source:
                            yield source, candidate, f"python-data:{name}"
        return
    if relative == "cdmw/ui/texture_workflow/editor_brush_presets.py":
        for table in assignments.get("BUILTIN_TEXTURE_EDITOR_BRUSH_PRESET_ORDER", ()):
            if isinstance(table, (ast.Tuple, ast.List)):
                for node in table.elts:
                    label = _python_source_value(node).replace("_", " ").title()
                    if label:
                        yield label, node, "python-data:BUILTIN_TEXTURE_EDITOR_BRUSH_PRESET_ORDER"
    tuple_tables = {
        "cdmw/constants.py": ("UI_LOG_TEXT_STYLE_OPTIONS", "UI_TEXT_COLOR_SCHEME_OPTIONS"),
        "tools/placement_studio/carry.py": ("CARRY_SOCKETS",),
        "tools/placement_studio/clip_names.py": ("_CONTEXT", "_ACTION"),
        "cdmw/ui/archive_browser/model_export_dialog.py": ("FORMATS",),
        "cdmw/ui/model_library/online_catalogue.py": ("_FILE_OPTIONS",),
    }
    #: Rows that also show their third cell, as a tooltip.
    with_tooltips = {"FORMATS", "_FILE_OPTIONS"}
    for name in tuple_tables.get(relative, ()):
        for table in assignments.get(name, ()):
            if isinstance(table, (ast.Tuple, ast.List)):
                for row in table.elts:
                    if isinstance(row, (ast.Tuple, ast.List)) and len(row.elts) > 1:
                        for node in row.elts[1:3 if name in with_tooltips else 2]:
                            source = _python_source_value(node)
                            if source:
                                yield source, node, f"python-data:{name}"
    if relative == "cdmw/ui/mesh_editor/action_bar.py":
        names = ("_BUTTON_LABELS",)
    elif relative == "cdmw/ui/mesh_editor/actions.py":
        names = ("_TOOLTIPS",)
    elif relative == "cdmw/models.py":
        names = tuple(name for name in assignments if name.endswith("_LABELS") and name.startswith("D3D11_"))
    elif relative == "tools/placement_studio/clip_names.py":
        names = ("FAMILY_LABELS", "SOCKET_PLACES", "_SIDE", "_SHORT_ACTION", "_TRIM_WORDS", "_TRIM_PAIRS", "_TRIM_ABBREV", "_PHASE", "RIG_GROUPS")
    elif relative == "tools/placement_studio/carry.py":
        names = ("ZONE_LABELS",)
    elif relative == "cdmw/ui/shell/error_reference.py":
        names = ("ERROR_REFERENCE_INTRO", "ERROR_REFERENCE_FALLBACK", "ERROR_REFERENCE_GROUPS", "CODE_GUIDANCE")
    elif relative == "cdmw/ui/shell/error_reference_guidance.py":
        names = ("MESSAGE_REFERENCE_INTRO", "MESSAGE_AREAS", "RECOVERY_GUIDANCE", "EXTERNAL_ERROR_GUIDE", "WIKI_REFERENCE_FILES", "ARCHIVE_PREVIEW_GUIDANCE")
    elif relative == "cdmw/ui/shell/compact/registry.py":
        names = ("COMPACT_CATEGORY_ORDER",)
    elif relative == "cdmw/ui/archive_browser/file_menu.py":
        names = ("GROUP_TITLES", "GROUP_TOOLTIPS")
    elif relative == "cdmw/ui/audio_studio/replacements.py":
        names = ("_ROUTE_LABELS",)
    elif relative == "cdmw/ui/tools/patch_health_page.py":
        names = ("_KIND", "_STATE")
    elif relative == "cdmw/ui/speed_prefabs/prefab_speeds_window.py":
        names = ("WINDOW_PAGES",)
    elif relative == "tools/format_explorer/catalogue.py":
        names = ("TOOLS", "_TEXT_TOOL", "_NO_TOOL", "READ_WORDS", "WRITE_WORDS", "NO_REMAINING_NOTE", "_HEADLINE")
    elif relative == "tools/format_explorer/workflows.py":
        names = ("OPERATION_LABELS", "READ_LABELS", "WRITE_LABELS")
    elif relative == "cdmw/ui/new_item/effect_library_model.py":
        # Only the first cell is a user-facing category. The other cells are
        # matching tokens, not translatable labels or source identifiers.
        for table in assignments.get("CATEGORY_RULES", ()):
            if isinstance(table, (ast.Tuple, ast.List)):
                for row in table.elts:
                    if isinstance(row, (ast.Tuple, ast.List)) and row.elts:
                        node = row.elts[0]
                        source = _python_source_value(node)
                        if source:
                            yield source, node, "python-data:CATEGORY_RULES"
        return
    else:
        return
    for name in names:
        for value in assignments.get(name, ()):
            # Dictionary values carry labels; keys are extensions/status IDs.
            for node in _python_return_source_nodes(value, assignments):
                text = _python_source_value(node)
                if name in {"TOOLS", "_TEXT_TOOL", "_NO_TOOL"}:
                    # Match localized_tool_location: each route segment has its
                    # own catalog key, including alternatives within a segment.
                    texts = re.split(r" > | / ", text)
                else:
                    texts = (text,)
                for label in texts:
                    for source in _html_segments(label.strip()):
                        yield source, node, f"python-data:{name}"


def _scan_python() -> dict[str, list[dict[str, object]]]:
    origins: dict[str, list[dict[str, object]]] = defaultdict(list)
    modules: list[_PythonModule] = []
    for source_root in PYTHON_SOURCE_ROOTS:
        if not source_root.exists():
            continue
        paths = (source_root,) if source_root.is_file() else sorted(source_root.rglob("*.py"))
        for path in paths:
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            modules.append(_index_python_module(path, tree))

    wrapper_indexes, signatures, ui_return_methods = _infer_python_ui_wrappers(modules)
    for module in modules:
        relative = module.relative
        module_assignments = module.assignments
        for source, node, sink in _python_ui_catalogue_sources(
            relative, module_assignments
        ):
            origins[source].append(
                {
                    "path": relative,
                    "line": int(getattr(node, "lineno", 0) or 0),
                    "sink": sink,
                }
            )
        assignments_by_node: dict[ast.AST, dict[str, tuple[ast.AST, ...]]] = {}
        for definition in module.functions:
            merged = module_assignments.copy()
            for name, values in definition.assignments.items():
                merged[name] = module_assignments.get(name, ()) + values
            for call in definition.calls:
                assignments_by_node[call] = merged
            for returned in definition.returns:
                assignments_by_node[returned] = merged
        for node in module.calls:
            assignments = assignments_by_node.get(node, module_assignments)
            sink = _python_call_name(node)
            if sink in _PYTHON_SINKS:
                candidates = tuple(_python_candidate_nodes(node, sink))
            elif sink in wrapper_indexes:
                candidates = tuple(
                    _python_wrapper_candidates(
                        node,
                        wrapper_indexes[sink],
                        signatures.get(sink, ()),
                    )
                )
            else:
                continue
            for candidate in candidates:
                for source_node in _python_return_source_nodes(
                    candidate,
                    assignments,
                ):
                    value = _python_source_value(source_node)
                    for source in _html_segments(value):
                        origins[source].append(
                            {
                                "path": relative,
                                "line": int(getattr(node, "lineno", 0) or 0),
                                "sink": sink,
                            }
                        )
            for filter_node in _python_file_filter_nodes(node, sink):
                for source_node in _python_return_source_nodes(
                    filter_node,
                    assignments,
                ):
                    for source in _file_filter_labels(
                        _python_source_value(source_node)
                    ):
                        origins[source].append(
                            {
                                "path": relative,
                                "line": int(getattr(node, "lineno", 0) or 0),
                                "sink": f"{sink}:filter-label",
                            }
                        )
        for definition in module.functions:
            if (
                definition.name not in ui_return_methods
                and definition.name not in _DECLARED_PYTHON_UI_RETURN_METHODS.get(relative, ())
            ):
                continue
            for node in definition.returns:
                assignments = assignments_by_node[node]
                for candidate in _python_return_source_nodes(
                    node.value,
                    assignments,
                ):
                    value = _python_source_value(candidate)
                    for source in _html_segments(value):
                        origins[source].append(
                            {
                                "path": relative,
                                "line": int(getattr(node, "lineno", 0) or 0),
                                "sink": f"python-return:{definition.name}",
                            }
                        )
    return origins




























#: Where the Blender Bridge writes what its panel, the Review and the status line show.
_BLENDER_BRIDGE_MESSAGE_FILES = (
    "cdmw/blender_addon/cdmw_blender_bridge/core/features.py",
    "cdmw/blender_addon/cdmw_blender_bridge/textures.py",
    "cdmw/domain/mesh/blender_bridge.py",
    "cdmw/services/blender_bridge/animation_controller.py",
    "cdmw/services/blender_bridge/controller.py",
    "cdmw/services/blender_bridge/hub.py",
    "cdmw/services/blender_bridge/launcher.py",
    "cdmw/services/blender_bridge/link.py",
    "cdmw/services/blender_bridge/returns.py",
    "cdmw/ui/mesh_editor/blender_bridge_flow.py",
)


#: Only a program that sends the bridge something it does not know sees these.
_BLENDER_BRIDGE_INTERNAL = ("Unknown ", "Unsupported ", "A bridge link in ", "The CDMW hub supports ")


def _blender_bridge_messages() -> Iterable[tuple[str, int, str]]:
    """The bridge's sentences as (path, line, text).

    They travel as data (`message`, `reason`, a `text` entry, an exception) through a worker and the
    typed Rust state before a widget shows them, so the walk over widget calls does not see them.
    """

    def alternatives(node: ast.AST) -> Iterable[ast.AST]:
        if isinstance(node, ast.IfExp):
            yield from alternatives(node.body)
            yield from alternatives(node.orelse)
        elif isinstance(node, (ast.List, ast.Tuple)):
            for item in node.elts:
                yield from alternatives(item)
        else:
            yield node

    for relative in _BLENDER_BRIDGE_MESSAGE_FILES:
        for node in ast.walk(ast.parse((ROOT / relative).read_text(encoding="utf-8"))):
            shown: list[ast.AST] = []
            if isinstance(node, ast.Assign):
                names = {_python_reference_name(target).rsplit(".", 1)[-1] for target in node.targets}
                if names & {"message", "text"}:
                    shown.append(node.value)
                elif names & {"LINK_LABELS", "SYNC_LABELS"} and isinstance(node.value, ast.Dict):
                    shown.extend(node.value.values)
                elif "PAINTED_OVER_LAYERS" in names:
                    yield relative, node.lineno, _normalized_format_template(ast.literal_eval(node.value))
            elif isinstance(node, ast.Call):
                if _python_reference_name(node.func).rsplit(".", 2)[-2:] == ["problems", "append"]:
                    shown.extend(node.args)
            elif isinstance(node, ast.Dict):
                shown.extend(value for key, value in zip(node.keys, node.values)
                             if isinstance(key, ast.Constant) and key.value in {"message", "text"})
            elif isinstance(node, ast.keyword) and node.arg in {"reason", "reasons"}:
                shown.append(node.value)
            elif isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                shown.extend(node.exc.args)
            elif isinstance(node, ast.Return) and node.value is not None:
                shown.append(node.value)
            for value in shown:
                for option in alternatives(value):
                    text = _python_source_value(option).strip()
                    label = isinstance(node, ast.Assign) and "_LABELS" in ast.dump(node.targets[0])
                    if ((label or " " in text) and not text.startswith((".", *_BLENDER_BRIDGE_INTERNAL))
                            and _looks_like_translatable_text(text)):
                        yield relative, getattr(option, "lineno", 1), text


def _load_existing_manual_sources() -> set[str]:
    manual: set[str] = set(MANUAL_SOURCE_KEYS)
    if MANIFEST_PATH.is_file():
        payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        for entry in payload.get("entries", ()):
            if isinstance(entry, dict) and entry.get("manual"):
                key = str(entry.get("key", ""))
                if key and key not in RETIRED_MANUAL_SOURCE_KEYS:
                    manual.add(key)
        return manual
    try:
        sys.path.insert(0, str(ROOT))
        from cdmw.ui.localization_catalogs import SOURCE_STRING_CATALOGUE

        manual.update(str(value) for value in SOURCE_STRING_CATALOGUE)
    except Exception:
        pass
    finally:
        if sys.path and sys.path[0] == str(ROOT):
            sys.path.pop(0)
    return manual


def _load_exclusions() -> tuple[dict[str, str], ...]:
    if not EXCLUSIONS_PATH.is_file():
        return ()
    payload = json.loads(EXCLUSIONS_PATH.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("UI localization exclusions must be a JSON array.")
    exclusions: list[dict[str, str]] = []
    for raw in payload:
        if not isinstance(raw, dict):
            raise ValueError("Each UI localization exclusion must be an object.")
        path = str(raw.get("path", "")).strip()
        symbol = str(raw.get("symbol", "")).strip()
        source = str(raw.get("source", ""))
        reason = str(raw.get("reason", "")).strip()
        if not path or not symbol or not source or not reason:
            raise ValueError(
                "Every localization exclusion requires path, symbol, source, and reason."
            )
        exclusions.append(
            {"path": path, "symbol": symbol, "source": source, "reason": reason}
        )
    return tuple(exclusions)


def build_manifest() -> dict[str, object]:
    origins = _scan_python()
    if str(Path(__file__).resolve().parents[1]) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.rust_ui_localization import scan as scan_rust

    for key, rows in scan_rust(ROOT).items():
        origins.setdefault(key, []).extend(rows)
    for path, line, text in _blender_bridge_messages():
        origins.setdefault(text, []).append({"path": path, "line": line, "sink": "rust-presentation"})
    from cdmw.domain.mesh.body_region_sliders import DEFAULT_BODY_REGION_SLIDER_TEMPLATES
    from cdmw.domain.mesh.body_regions import DEFAULT_BODY_REGION_RULES, sided_region_label
    from cdmw.domain.mesh.morph_layers import _MACROS
    from cdmw.domain.mesh.shader_controls import (BLENDED_FIELD_HELP, EYE_COVER, MESH_FAMILIES, GLASS_FIELD_HELP,
                                                 SHADER_PRESETS, TEXTURE_SLOTS, VEIL_EXTRA_HELP,
                                                 LAYOUT_TEXTURE_LABELS)
    for slots in TEXTURE_SLOTS.values():
        for _name, label in slots:
            origins.setdefault(label, []).append({
                "path": "cdmw/domain/mesh/shader_controls.py", "line": 1,
                "sink": "rust-presentation",
            })
    from cdmw.domain.mesh.material_colours import MATERIAL_COLOUR_LABELS
    # Material colours sends these row names to the editor, which translates them.
    for label in MATERIAL_COLOUR_LABELS.values():
        origins.setdefault(label, []).append({
            "path": "cdmw/domain/mesh/material_colours.py", "line": 1,
            "sink": "rust-presentation",
        })
    from cdmw.domain.textures.editor_presets import texture_editor_dds_presets

    # These built-in labels arrive in Rust through the typed morph state.
    # Enumerate only the finite catalogue, never user profile names or IDs.
    body_sources: set[tuple[str, str]] = set()
    for macro in _MACROS:
        for text in (macro.label, macro.description):
            body_sources.add(("cdmw/domain/mesh/morph_layers.py", text))
    for region in DEFAULT_BODY_REGION_RULES:
        body_sources.add(("cdmw/domain/mesh/body_regions.py", region.group))
        for side in (("center", "left", "right") if region.sided else ("center",)):
            label = sided_region_label(region, side)
            body_sources.add(("cdmw/domain/mesh/body_regions.py", label))
            for template in DEFAULT_BODY_REGION_SLIDER_TEMPLATES:
                body_sources.add(("cdmw/domain/mesh/body_region_sliders.py", f"{label} {template.label}"))
        if region.sided:
            for template in DEFAULT_BODY_REGION_SLIDER_TEMPLATES:
                body_sources.add(("cdmw/domain/mesh/morph_layers.py", f"{region.label} {template.label}"))
    for path, text in sorted(body_sources):
        origins.setdefault(text, []).append({
            "path": path, "line": 1, "sink": "rust-presentation",
        })

    for preset in texture_editor_dds_presets():
        for text in (preset.label, preset.warning):
            if text:
                origins.setdefault(text, []).append({
                    "path": "cdmw/domain/textures/editor_presets.py", "line": 1,
                    "sink": "python-data:TextureEditorDdsPreset",
                })

    # Prefabs & World: labels the pages take from their domain catalogues.
    # Only the curated, finite sets are declared; labels derived from reflection member names
    # (`member_label`) are not enumerable without the game and stay as the game names them.
    from cdmw.domain.atmosphere import catalog as atmosphere_catalog

    for text in (
        *(title for _key, title in atmosphere_catalog.SECTIONS),
        *(text for starter in atmosphere_catalog.STARTERS for text in (starter.title, starter.description)),
        *atmosphere_catalog.LABELS.values(),
    ):
        origins.setdefault(text, []).append({
            "path": "cdmw/domain/atmosphere/catalog.py", "line": 1, "sink": "python-data:AtmosphereCatalog",
        })
    from cdmw.domain.game_languages import GAME_LANGUAGE_NAMES, VOICE_LANGUAGE_NAMES

    # Edit Translations and Audio & Voiceover list the game's languages by name.
    for text in sorted({*GAME_LANGUAGE_NAMES.values(), *VOICE_LANGUAGE_NAMES.values()}):
        origins.setdefault(text, []).append({
            "path": "cdmw/domain/game_languages.py", "line": 1, "sink": "python-data:GameLanguages",
        })
    # Create New Item studio and the Rig page: choosers and rows the widgets fill from domain tables
    # (a loop variable reaches addItem or addRow, which the syntax walk cannot follow).
    from cdmw.domain.mesh import stress_poses
    from cdmw.domain.new_item import appearance as new_item_appearance
    from cdmw.domain.new_item import effect_stage as new_item_effect_stage
    from cdmw.domain.new_item import stat_curves as new_item_stat_curves

    for path, texts in (
        ("cdmw/domain/new_item/effect_stage.py", (
            *(label for _id, label in new_item_effect_stage.BACKDROPS),
            *(label for _id, label in new_item_effect_stage.MOTIONS),
        )),
        ("cdmw/domain/new_item/stat_curves.py", (label for _id, label in new_item_stat_curves.CURVE_MODES)),
        ("cdmw/domain/new_item/appearance.py", (
            *(preset[0] for preset in new_item_appearance.FINISH_PRESETS.values()),
            *(label for _level, label in new_item_appearance.HIGHLIGHTS),
            *(name for name, _colour in new_item_appearance.CURATED_DYE_SWATCHES),
            new_item_appearance.CURATED_GROUP_LABEL,
        )),
        # The Live item summary card shows each heading as "<heading>:".
        ("cdmw/domain/new_item/step4_rules.py", tuple(
            f"{heading}:" for heading in (
                "Item", "Template", "Tier", "Required level", "Enhancement levels", "Sockets",
                "Preinstalled perks", "Inherent bonuses", "Base price", "Companion rules",
            )
        )),
        ("cdmw/domain/mesh/stress_poses.py", stress_poses.POSE_NAMES),
        # The combat timeline draws bar labels through translate_active_ui_text.
        ("tools/placement_studio/combat_tracks.py", (
            "speed", "guard", "perfect parry", "Branch window", "→ another chart", "→ no target",
            "→ shared branch set", "→ (kind not known)", "→ (empty set)",
        )),
    ):
        for text in texts:
            origins.setdefault(text, []).append({"path": path, "line": 1, "sink": "python-data:StudioChoosers"})
    # Projects, Conflict Inspector, Patch Health and Morph & Refit batch: labels the pages
    # take from dictionaries, tuples or data tables the syntax walk does not see as interface text.
    from cdmw.domain.conflicts import patch_health_rules
    from cdmw.domain.mesh import refit_batch

    def _assigned_literal(relative: str, name: str):
        tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == name for target in node.targets
            ):
                return ast.literal_eval(node.value)
        raise KeyError((relative, name))

    for path, texts in (
        ("cdmw/domain/conflicts/patch_health_rules.py", patch_health_rules.TIER_LABELS.values()),
        ("cdmw/domain/mesh/refit_batch.py", refit_batch.STATUS_LABELS.values()),
        ("cdmw/ui/tools/conflict_inspector_page.py", _assigned_literal("cdmw/ui/tools/conflict_inspector_page.py", "_OUTCOME").values()),
        ("cdmw/ui/saved_work/project_panel.py", _assigned_literal("cdmw/ui/saved_work/project_panel.py", "COLUMNS")),
    ):
        for text in texts:
            origins.setdefault(text, []).append({"path": path, "line": 1, "sink": "python-data:LiveLabels"})
    # One view-mode list for Browse's preview and the Mesh Editor (P4 V3): both draw these names.
    from cdmw.domain.preview_view_modes import SHARED_VIEW_MODES

    for _mode, text in SHARED_VIEW_MODES:
        origins.setdefault(text, []).append({
            "path": "cdmw/domain/preview_view_modes.py", "line": 1, "sink": "rust-presentation",
        })
    for family in (*MESH_FAMILIES, EYE_COVER):
        for text in (family.label, family.note, *(field.label for field in (*family.fields, *family.extras))):
            origins.setdefault(text, []).append({
                "path": "cdmw/domain/mesh/shader_controls.py", "line": 1,
                "sink": "rust-presentation",
            })
    for text in (*GLASS_FIELD_HELP.values(), *BLENDED_FIELD_HELP.values(), *VEIL_EXTRA_HELP.values(),
                 *LAYOUT_TEXTURE_LABELS.values()):
        origins.setdefault(text, []).append({
            "path": "cdmw/domain/mesh/shader_controls.py", "line": 1,
            "sink": "rust-presentation",
        })
    for presets in SHADER_PRESETS.values():
        for label, _values in presets:
            origins.setdefault(label, []).append({
                "path": "cdmw/domain/mesh/shader_controls.py", "line": 1,
                "sink": "rust-presentation",
            })
    # The menu composes these titles at runtime; its tool identity stays separate.
    for key, rows in tuple(origins.items()):
        registry_rows = [row for row in rows if row["path"] == "cdmw/ui/shell/compact/registry.py" and row["sink"] == "CompactToolSpec"]
        if registry_rows:
            origins.setdefault(f"Show {key}", []).extend(registry_rows)
    # Format Explorer presents this reviewed capability metadata in its table
    # and detail pane, while extension/group IDs remain machine-readable.
    capabilities = ROOT / "schemas" / "archive_content_capabilities.v1.json"
    if capabilities.is_file():
        from tools.format_explorer.catalogue import detail_text_segments, load_rows

        data = json.loads(capabilities.read_text(encoding="utf-8"))
        for row in data["extensions"]:
            for field in ("role", "evidence", "remaining", "group", "origin"):
                text = str(row[field]).replace("_", " ") if field in {"group", "origin"} else str(row[field])
                if field == "origin":
                    text = str(row[field]).replace("_", "-").capitalize() + " format"
                for segment in detail_text_segments(text):
                    if not segment:
                        continue
                    origins.setdefault(segment, []).append({
                        "path": "schemas/archive_content_capabilities.v1.json", "line": 1,
                        "sink": f"json-presentation:{field}",
                    })
        # App operations do not belong in archive research metadata. Collect
        # only the finite presentation fields, including policy-derived limits.
        workflow_sources: set[str] = set()
        application_sources: set[tuple[str, str]] = set()
        for row in load_rows(capabilities):
            workflow_sources.update((
                row.workflow.prerequisites, *row.workflow.limits,
                *(operation.description for operation in row.workflow.operations),
            ))
            if row.files is None:
                application_sources.update((
                    ("role", row.role), ("group", row.group.replace("_", " ")),
                    ("origin", row.origin.replace("_", "-").capitalize() + " format"),
                    ("evidence", row.evidence), ("remaining", row.remaining),
                ))
        for text in sorted(workflow_sources):
            for segment in detail_text_segments(text):
                if segment:
                    origins.setdefault(segment, []).append({
                        "path": "tools/format_explorer/workflows.py", "line": 1,
                        "sink": "python-presentation:workflow",
                    })
        for field, text in sorted(application_sources):
            for segment in detail_text_segments(text):
                if segment:
                    origins.setdefault(segment, []).append({
                        "path": "tools/format_explorer/catalogue.py", "line": 1,
                        "sink": f"python-presentation:application-{field}",
                    })
    exclusions = _load_exclusions()
    for exclusion in exclusions:
        source = exclusion["source"]
        path = exclusion["path"]
        if source == "*":
            for candidate in tuple(origins):
                origins[candidate] = [
                    row
                    for row in origins[candidate]
                    if str(row.get("path", "")) != path
                ]
                if not origins[candidate]:
                    origins.pop(candidate, None)
            continue
        origins[source] = [
            row for row in origins.get(source, ()) if str(row.get("path", "")) != path
        ]
        if not origins[source]:
            origins.pop(source, None)
    manual_sources = _load_existing_manual_sources()
    keys = sorted(set(origins) | manual_sources)
    entries: list[dict[str, object]] = []
    for key in keys:
        rows = sorted(
            origins.get(key, ()),
            key=lambda row: (
                str(row.get("path", "")),
                int(row.get("line", 0) or 0),
                str(row.get("sink", "")),
            ),
        )
        entry: dict[str, object] = {"key": key, "origins": rows}
        if key in manual_sources and not rows:
            entry["manual"] = True
        entries.append(entry)
    return {
        "schema": "cdmw_ui_localization_source_manifest_v1",
        "entries": entries,
        "exclusions": list(exclusions),
    }


def _english_catalog(manifest: dict[str, object]) -> dict[str, object]:
    entries = manifest.get("entries", ())
    keys = [
        str(entry.get("key", ""))
        for entry in entries
        if isinstance(entry, dict) and str(entry.get("key", ""))
    ]
    return {
        "schema_version": 2,
        "language_code": "en",
        "language_name": "English",
        "translations": {
            key: (
                {"one": "{count} file", "other": "{count} files"}
                if key == "{count} files"
                else {"one": "{count} topic", "other": "{count} topics"}
                if key == "{count} topics"
                else key
            )
            for key in keys
        },
    }








def _native_ui_keys(manifest: dict[str, object]) -> list[str]:
    """Select only source keys delivered to the Rust helper."""
    return [
        entry["key"] for entry in manifest["entries"]
        if entry["key"] == "Undo replacement operations before adding geometry layers."
        or entry["key"] in NATIVE_REASON_KEYS or any(
            origin["sink"] == "rust-presentation"
            or origin["path"].startswith((
                "cdmw/services/mesh_rust_", "cdmw/services/mesh_shader_controls", "cdmw/services/mesh_material_colours",
                "cdmw/services/mesh_emission", "cdmw/services/mesh_service_morph",
                "cdmw/services/mesh_morph_profiles", "cdmw/services/mesh_service_body_controls",
                "cdmw/services/mesh_hair_color", "cdmw/services/mesh_skin_import_policy",
                "cdmw/services/mesh_replacement_skinning", "cdmw/services/mesh_item_set_physics",
                "cdmw/services/mesh_part_joining", "cdmw/services/mesh_new_parts",
            ))
            for origin in entry["origins"]
        )
    ]


def _serialized(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def _synchronized_builtin_catalogs(
    english: dict[str, object],
) -> dict[Path, str]:
    """Retain reviewed translations while pruning retired production keys."""
    english_entries = english.get("translations")
    if not isinstance(english_entries, dict):
        raise ValueError("English catalog has no translations object.")
    synchronized: dict[Path, str] = {}
    for code in BUILTIN_TRANSLATION_CODES:
        path = RESOURCE_ROOT / f"{code}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{path.relative_to(ROOT)} is not a JSON object.")
        translations = payload.get("translations")
        if not isinstance(translations, dict):
            raise ValueError(f"{path.relative_to(ROOT)} has no translations object.")
        payload["translations"] = {
            key: translations.get(key, fallback)
            for key, fallback in english_entries.items()
        }
        synchronized[path] = _serialized(payload)
    return synchronized


def _manifest_freshness_view(payload: object) -> object:
    """Return the manifest contract with informational source lines removed."""
    if not isinstance(payload, dict):
        return payload
    normalized = dict(payload)
    entries = payload.get("entries")
    if not isinstance(entries, list):
        return normalized
    normalized_entries: list[object] = []
    for entry in entries:
        if not isinstance(entry, dict):
            normalized_entries.append(entry)
            continue
        normalized_entry = dict(entry)
        origins = entry.get("origins")
        if isinstance(origins, list):
            normalized_origins = [
                (
                    {key: value for key, value in origin.items() if key != "line"}
                    if isinstance(origin, dict)
                    else origin
                )
                for origin in origins
            ]
            normalized_entry["origins"] = sorted(
                normalized_origins,
                key=lambda origin: json.dumps(
                    origin,
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            )
        normalized_entries.append(normalized_entry)
    normalized["entries"] = normalized_entries
    return normalized


def _content_is_current(path: Path, actual: str, expected: str) -> bool:
    if path != MANIFEST_PATH:
        return actual == expected
    try:
        actual_payload = json.loads(actual)
        expected_payload = json.loads(expected)
    except (TypeError, ValueError):
        return False
    return _manifest_freshness_view(actual_payload) == _manifest_freshness_view(
        expected_payload
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="Write the manifest and English catalog.")
    parser.add_argument("--check", action="store_true", help="Fail if packaged files are stale.")
    args = parser.parse_args()
    if args.write == args.check:
        parser.error("Choose exactly one of --write or --check.")
    manifest = build_manifest()
    english = _english_catalog(manifest)
    expected = {
        MANIFEST_PATH: _serialized(manifest),
        ENGLISH_CATALOG_PATH: _serialized(english),
        RUST_KEYS_PATH: _serialized(_native_ui_keys(manifest)),
    }
    expected.update(_synchronized_builtin_catalogs(english))
    if args.write:
        RESOURCE_ROOT.mkdir(parents=True, exist_ok=True)
        for path, text in expected.items():
            path.write_text(text, encoding="utf-8", newline="\n")
        print(f"Wrote {len(english['translations']):,} UI localization source keys.")
        return 0
    stale = []
    for path, text in expected.items():
        actual = path.read_text(encoding="utf-8") if path.is_file() else ""
        if not _content_is_current(path, actual, text):
            stale.append(path.relative_to(ROOT))
    if stale:
        print("Stale UI localization files: " + ", ".join(str(path) for path in stale))
        return 1
    print(f"UI localization manifest is current: {len(english['translations']):,} keys.")
    return 0
if __name__ == "__main__":
    raise SystemExit(main())
