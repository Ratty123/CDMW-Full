"""English About documentation content."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Dict, List

from cdmw.domain.textures.plan import describe_processing_path_kind
from cdmw.ui.shell.error_reference import build_error_reference_sections
from cdmw.ui.shell.error_reference_guidance import ARCHIVE_PREVIEW_GUIDANCE


#: The Create New Item documentation section.
CREATE_NEW_ITEM_SECTION = {
    "id": "new_item_studio",
    "title": "Create New Item",
    "summary": "Clone equipment or a supported usable item.",
    "keywords": "new item studio clone template iteminfo stringinfo store shop item group model family icon perks socket gem effect element preset material pbr shader loose mod install stats prices stage backdrop bloom dye palette test dyes texture map replace finish cdpatch companion",
    "html": """
<p><b>Create New Item</b> creates a new equipment or usable item from a supported game template.</p>
<p>October 2026 DLC: scan the complete game folder to include dlc/dlc_01. Browsing, extraction and Create New Item support the compact base and DLC tables. Empty DLC tables are skipped; incomplete nonempty tables still stop loading. Create New Item exports DMM mod folders and .cdmw item packages; other mod managers are not supported after the update. Direct archive patching and overlay installation remain unavailable. Export checks do not establish in-game compatibility.</p>
    <ol>
      <li><b>Template</b>: search internal names, item keys, equipment types, or any available game-language name. The table displays English names when available.</li>
      <li><b>Identity</b>: keep allocated IDs or choose Manual. English names are required; missing item-language entries fall back to English.</li>
      <li><b>Model &amp; Placement</b>: keep the template or import glTF, GLB, OBJ, DAE, FBX, or a ZIP. FBX needs the configured converter. Review placement, materials, variants, dyes, and the icon.</li>
      <li><b>Stats, Perks &amp; Prices</b>: compare raw game values with the template, choose gameplay perks, sockets and bonuses, and review repairs, item rules and game table edits in tabs beside a summary card. Advanced stat edits remain experimental.</li>
      <li><b>Visual Effects</b>: choose a visual effect separately from gameplay perks, place it and judge it on the Stage tab. Apply staged effect placement before planning.</li>
      <li><b>Distribution</b>: review shops, crafting recipes, supported reward sources, and item groups. Saved routes are included in the final plan.</li>
      <li><b>Output</b>: Build plan is read-only. Export a DMM mod folder or a .cdmw item package.</li>
    </ol>
    <p>Valid template sockets are preserved. Armour weight transfer needs a compatible template or verified body donor; disable template physics and review Build plan warnings. Each mesh section is limited to 65,535 vertices. Imported-model dyes are off by default.</p>
    <p>Effects are approximate previews and do not add elemental damage. A successful build or game startup does not verify equipping, appearance, stats, or behavior in a save.</p>
    <h4>Template</h4>
    <p>Start with a template from the same equipment family. Keep its original model for a first test, set a name, choose one supported shop route, then build a separate package. This checks identity and distribution before you add imported geometry, materials or effects.</p>
    <p><b>Recent items</b> lists the last 20 items you worked on, finished or not. Choose one and <b>Open</b> to go on with it. An imported model is read again from its file; the log names what you have to import again. <b>Remove from List</b> takes an item off the list and deletes nothing else.</p>
    <p>Wearable by below Template’s preview adds Kliff, Damiane or Oongka without changing inherited wearers or model fit. For a female Kliff, choose Kliff. DMM exports and .cdmw packages retain the choice; changing templates resets it. Equipping still needs a game check.</p>
    <p>Templates also include gear that a playable character does not wear: horse gear, pet gear, armour for ridable creatures and the dragon, ship parts, wagon parts and war machine parts. For these, Wearable by shows who wears the template instead of the character choices: its kind, the horse breeds, pets, ship hulls or wagons its models are made for, and how many worn models it has. It only shows them. Worn by, beside the category, lists templates for one kind at a time, with how many each kind has; All lists every template. New items made from these templates are untested in game.</p>
    <p>For armour and clothing, Model &amp; Placement can show a model installed through DMM as a fitting reference: under the preview, choose Browse installed models in Fitting reference — preview only. Choose an installed mod, equipment part and model, then Show fitting reference. Compare it beside your item or use the overlay view. Import your own model and Apply placement to change the item. The installed reference and its textures never enter DMM exports or .cdmw packages. Clear reference removes it from the preview.</p>
    <p>Reopen the picker or use Refresh DMM to read installed updates; an updated reference must be selected again. Mods remain separately installed. CDMW does not read CC’s private profiles or apply its automatic fitting rules. New items that keep the game’s original parts can use those rules in game; custom parts need their own fitting. Wearable by writes eligibility into the new item, independently of Equip All Armor. An unrestricted template already allows all characters.</p>
    <p>New parts export as additive registrations for DMM 4.4.0 or newer, preserving the shared part table. Enable the item registrations entry alongside the archive in DMM. CDMW does not add duplicate CC/FAF/FAM part rules. Dyes on new models need their own model-path rows and supported material mappings. Preview and export checks do not prove in-game fit or equipping.</p>
    <h4>Paintings</h4>
    <p><b>New painting (Experimental)...</b>, beside Find on the Template page, adds your own pictures as new paintings. Choose a frame (the frames the game's paintings use, listed by size), a PNG or JPG picture, and whether the picture fills the canvas or shows whole. Type a name and a description; English is required and other languages fall back to it. <b>Add painting</b> puts several paintings into one build.</p>
    <p>The middle of the dialog shows the result. <b>Front view</b> draws the chosen frame to scale with your picture on its canvas, as soft as the texture the build writes. <b>3D view</b> shows the frame's own mesh from the game with your picture on its canvas, in Create New Item's 3D preview; drag to turn it and scroll to zoom. Neither is the game itself. <b>Build log</b>, beside the status line, shows what the last build wrote.</p>
    <p><b>Build mod</b> writes a DMM mod folder. Each painting gets its own item, gimmick and housing object with new keys and joins the paintings' housing group. The frame's mesh is shared and the picture becomes a texture of its own, so no painting of the game is replaced. To add more paintings later, build them into the same folder; the paintings already in it are kept. A folder holding another mod is refused.</p>
    <p>A new painting keeps the price and knowledge entry of a game painting with the same frame, and is added to no shop or item group. Custom paintings have not been tested in the game: whether they appear in the housing menu, and how a player obtains one, are not established.</p>
    <h4>Identity</h4>
    <p>Use the player-facing name and description for what the player sees. Automatic technical identifiers avoid known collisions; Manual is an advanced choice. Changing the mod folder name changes package metadata, not the item's identity. Updating an existing independent package must preserve its selected package identity explicitly.</p>
    <h4>Continue a package</h4>
    <p>Drafts &amp; Mods lists every .cdmw item package you write here. Choose Continue Editing there to reopen the item with the settings it was written from. Build the plan, then choose Update the continued package on the Output step to write it back with the same identity.</p>
    <p>A continued item keeps the finished model from the package, with its placement and materials as written. To change its placement, transparency, surface or shader settings, import the source model again. A custom icon whose image has moved keeps the package's icon until you choose another image.</p>
    <h4>Model &amp; Placement</h4>
    <p>Import the model with its referenced textures. FBX uses the configured Blender executable. Inspect every part and variant; armour needs compatible skin weights and a supported template or body donor. A section cannot exceed 65,535 vertices. A working preview alone does not establish export compatibility.</p>
    <p>Components, left of the preview, chooses the part you are editing. The right side holds that part's settings in sections: Model (file, source, weights, rig and import notes), Mesh Editor and cloth, then Placement, Appearance, Dyes and Icon, and Body underneath for armour and clothing. Apply placement stays at the bottom; the view options and the fitting reference sit under the preview.</p>
    <p>Choose Open in Mesh Editor to split the imported model into parts or to paint cloth. Select faces and choose Create Part, or paint cloth on the Cloth page. Choose Finish and return to Create New Item when you are done. CDMW goes back, uses the edit and applies the placement again if it was applied. If the edit stays in Mesh Editor, choose Use Mesh Editor changes. Hiding a part in Mesh Editor only hides it there; delete its faces to leave it out of the item.</p>
    <p>Cloth paint (experimental) chooses what swings on an imported garment. Turn on Template cloth / physics, then on Mesh Editor's Cloth page choose Brush and drag over the parts that should swing, or choose Paint whole model for a dress or cape. Eraser returns painted areas to the bones. 0 follows the bones and 1 swings fully. Apply placement ties painted areas to the template's own cloth, so choose a template whose cloth roughly matches your garment. The preview does not show cloth movement, and cloth paint is not yet checked in game.</p>
    <p>Painted cloth chooses what the painted areas follow. Follows the template's cloth is the default. Gets cloth guides of its own (experimental) removes the template's cloth guides and builds new ones from the painted area, so the garment does not need a template whose cloth matches it. The new cloth hangs from where the paint meets unpainted areas and from pins: on Mesh Editor's Cloth page choose Pin brush and drag over the places that stay attached. A whole-model paint has no unpainted edge, so it needs pins. A separate painted piece that nothing holds, such as a button, follows the nearest held cloth.</p>
    <p>A large painted area is thinned to the limit of 1,024 cloth guides; if Apply placement says the area could not be reduced, paint a smaller area. Cloth profile sets how the new cloth moves (stiffness, weight, damping): the template's profile is kept unless you choose another one from the game's catalogue. Cloth guides of its own are not shown in the preview and are not checked in game.</p>
    <p>For a rigged model, choose Weights in the Model section before importing. If Keep imported weights refuses the model, the Model section says why and offers Import again with Transfer from template. Transfer from template replaces the model's weights with the template's; use it for a model that was not weighted to this game's skeleton. If its armature does not match the template's skeleton, the model is used as authored, so check its placement. Keep imported weights keeps your weights, but only on the template's own skeleton: choose Export rig GLB… in the Rig row, weight your model to that rig in Blender, and do not move, rotate or rescale its bones or apply a pose as the rest pose. A different rig is refused, and the message names the bone that is off the most.</p>
    <p>To reweight a creature, mount or any other model that is not an item, open its PAC from Browse Archives in Mesh Editor instead. Its Import Replacement offers the same weight choices and its own Export Rig GLB.</p>
    <p>Armour and clothing are placed as exported, with no automatic turn or scale, so export them standing upright in the game's body frame. Fit to template scales, turns and moves the model onto the template instead; the result shows in the placement numbers, and Reset rotation undoes the turn.</p>
    <p>Move, Rotate and Scale select the preview handles. Placement numbers provide exact values; Uniform scale keeps proportions when changing an axis. Review the character reference, size and attachment from several angles. Choose Apply placement before Build plan, and apply again after changing the imported model or placement.</p>
    <p>Appearance and Body underneath belong to the component selected in Components; an unticked component also drops its body-cut rule. Review its materials, textures, glow, transparency and icon separately. Imported-model dyes start disabled. Blended transparency and painted cutouts have different shader requirements; overlapping transparent surfaces and unsupported transmission can differ from the game. The game does not draw glow on translucent parts. Inspect the plan's material warnings.</p>
    <p>In Appearance, parts that cannot glow or that have no colour texture to change are grey and say why.</p>
    <p>Underlying parts (experimental) keeps what the equipment would hide beneath it: skin, hair, or clothing layers such as Lowerbody for pants, which Find layers lists for the variant. It changes shared shrink rules, so build DMM output rather than an item package, and test in game; the preview does not show it.</p>
    <p>Appearance folds Glow, Translucency, Surface and the shader experiments into cards. Material finish and maps offers six finish presets; <b>Apply to selected part</b> sets the Surface colour, roughness and metallic of the chosen part as a starting point. It also lists the template model's texture maps with thumbnails. <b>Replace…</b> swaps a map for the DMM export only and <b>Reset</b> puts the source back; the preview keeps showing the source texture. Colour maps accept an image, other maps need a DDS. Build plan stops and says why for an item package, an item with variants, or a replacement no longer stored on this PC.</p>
    <p><b>Paint PBR / Masks in 3D…</b> opens the model in Mesh Editor, where you choose 3D PBR Paint. <b>Edit in Blender…</b> sends the model to Blender at once when it is already open in Mesh Editor, and otherwise opens it there first.</p>
    <p>Dyes has Test dyes (viewport only). Tick <b>Preview test dyes on the model</b>, choose a slot under <b>Apply to:</b> and a swatch from <b>Palette:</b>, which lists the game's dye colour groups or, if the game folder cannot be read, a labelled curated set. <b>Custom colour…</b> picks any colour. <b>Mask channels</b> highlights the R, G and B regions and switches the preview to the Layer Mask view. <b>Paint Dye Mask in 3D…</b> opens Mesh Editor. Test dyes never enter the draft or an export, and no dye was compared with the palette colours in game.</p>
    <h4>Use a saved gear replacement (experimental)</h4>
    <p>When a gear replacement already fits in game, you can turn it into a new item of its own. CDMW copies the draft's mesh, placement, skin weights, bone palette, materials and saved DDS maps for one component, so the template can have a different bone palette. The original gear and the saved draft stay unchanged.</p>
    <ol>
      <li>In Mesh Editor, use Import Replacement on a single gear PAC, then finish and save the draft.</li>
      <li>In Create New Item, choose a template and name the item.</li>
      <li>In Model &amp; Placement, select a component for the same wearer and slot, in the same game model folder as the draft's original PAC.</li>
      <li>Choose Use saved replacement… and pick the draft by name and game path.</li>
      <li>Check the preview, choose Build plan and review it, then save a .cdmw package or export a DMM mod.</li>
    </ol>
    <p>If you chose Apply shape edits to all LODs when you built the replacement, tick it in the Use saved replacement window. It is experimental and starts off. It needs a shape edit on a model with several LODs and unchanged topology.</p>
    <p>Recent items remembers the saved draft and the LOD choice for each component. If you change or remove the draft, select a finished draft again. To continue without the local draft, open the exported .cdmw package.</p>
    <p>Placement and weights are already applied and cannot be changed here. To change the fit or the materials, edit the draft in Mesh Editor, finish it and select it again. Start a separate item for each piece you want to equip on its own.</p>
    <p>Not supported: multi-file, Hair Tools and Morph &amp; Refit projects, separate Texture Editor or PBR Paint edits (including baked overrides), and companion files other than the model's PAC_XML and DDS maps.</p>
    <p>Later edit passes can keep bones added in earlier passes, as long as the original bone slots stay in order and every added bone exists on the game skeleton. Verified cloth bindings and per-vertex jiggle, including its wind setting, are kept. CDMW refuses a draft whose jiggle also names a physics profile but has no cloth guide bindings. If a draft has neither cloth nor jiggle vertices, unused simulation settings are cleared on the copy and the plan says so. Check the result in game before you share it.</p>
    <p>A draft whose material names an external physics file (_physicsFileName) is refused, even with painted cloth. So is painted cloth whose profile file is missing from the game archives.</p>
    <p>AI connections (experimental) can do the same with new_item_model: replacement_drafts lists the drafts and use_replacement applies one. Set shape_lods to true to apply shape edits to all LODs.</p>
    <p>AI connections (experimental) can also restore Recent items: the list action of new_item_draft_file shows each item's saved drafts, and continue with its recent_id reloads them. Check new_item_model state for replacement errors.</p>
    <h4>Stats, Perks &amp; Prices</h4>
    <p>Compare raw values with the template before changing them. Price and enhancement data are separate from visual appearance. Advanced stats, extra levels and bonuses are experimental; a number accepted by the editor is not proof that the game interprets it as intended.</p>
    <p>The tabs sit beside a live summary of the item's raw values; it does not judge balance. <b>Advanced</b> at the end of the row shows the last three; a draft that uses one shows them by itself.</p>
    <ul>
      <li><b>Stats &amp; Prices</b>: edit the enhancement ladder and prices. Select a stat column, choose a <b>Ladder curve</b> (Linear, Smooth ease, Exponential or × Factor) and choose <b>Apply to selected stat column</b> to rewrite its levels.</li>
      <li><b>Perks, Sockets &amp; Bonuses</b>: pick perks from searchable lists, narrowed by the <b>All</b>, <b>Stat Gems</b> and <b>Abyss Skills</b> chips. Four perks is the default cap; five to eight requires experimental mode. Socket unlock costs have a Material picker, and inherent bonuses can be scaled across enhancement levels within the shipped range.</li>
      <li><b>Repairs &amp; Extraction</b> and <b>Item Rules</b>: the Item settings pages below. Enhancement and crafting recipes are on Distribution's Recipes tab.</li>
      <li><b>Game Tables / .cdpatch</b>: change values in other game tables, or choose <b>Attach .cdpatch recipe…</b> to add companion table rules. Both reach DMM mod folders only. Build plan stops and says why for an item package, a table Create New Item does not write, a table the game lacks, or a refused or conflicting recipe.</li>
    </ul>
    <p>Tier, Required level and Max durability inherit the template until changed. Reset restores inheritance. These are raw game values; unavailable layouts are disabled and in-game effects remain unverified. Equipment recipes without overrides retain v1 compatibility; extended settings require the corresponding v2 reader.</p>
    <p>Item settings adds repair materials, item rules, extraction rewards, use actions, cooldowns, charges and full-width amounts. Load item references before choosing resources. Blank overrides inherit; empty lists clear. Choose Usable items in Template for supported inventory-use templates; these keep their source appearance. Extended settings require item.properties version 2. Missing dependencies and unknown layouts refuse; game and save behaviour remain unverified.</p>
    <p>Stats and passive skills edits regeneration counters and raw level-based parameters within existing enhancement levels. Load item references, add or remove stat entries, and edit equipment passive skills and their levels. Blank overrides inherit; Reset restores the template. Passive skill lists can be inherited or explicitly cleared. These settings require item.stats version 1. Missing status or skill references refuse. Level-based parameters are raw bytes, not flat bonuses; their gameplay meaning remains unverified.</p>
    <p>Inventory and consumables edits consumable flags, raw type and tag IDs, reserve slots and material eligibility. Check Override to replace a list; a checked empty list clears it. Separate entries with semicolons. Reserve slots use slot:condition; material groups use group:raw value. Max stack accepts exact whole numbers up to 18,446,744,073,709,551,615; blank inherits. Larger stacks and inventory overrides require item.inventory version 1. Missing material or reserve-slot references refuse. Raw IDs, enums, group parameters and game/save effects remain unverified.</p>
    <p>Extended item definition groups text and knowledge, linked items and bundles, flags, equipment and sharpness, presentation, and world/economy fields. Load definition references, select a field and check Override selected field. Edit Value; select lists to add entries or select rows to remove them. Uncheck to inherit; an overridden empty list clears. Secondary descriptions need a source item with an existing secondary description; language overrides fall back to English or source text. These settings require item.definition version 1 and preserve earlier packages. Missing or ambiguous references refuse. Raw selectors, money identifiers, routing, respawn units and game/save effects remain unverified.</p>
    <p>Additional item behavior covers classification, links, metadata, drop defaults, pages and inspection, inventory events, docking, currency, and conditional icons and prefabs. Load behavior references, select a field and check Override selected field. Edit Value; add or remove list entries. Enable section adds optional data; removing its root clears it. Uncheck to inherit. These settings require item.behavior version 1. Nested item and resource references are checked. Raw selectors, hashes, discard-offset bits, currency units and game/save effects remain unverified.</p>
    <p>Write stock item package exports the current combat and item settings for the selected template without building a new-item plan. It keeps the existing item identity and allocates no new item IDs. Appearance, new-item names and shop placement use normal new-item export. Stock edits require item.overrides version 1 and matching sources. Compatible fields compose; conflicting replacements and changes to borrowed records refuse. Select existing localization references; new localized text requires a new item. Opaque auxiliary payloads and runtime lookups remain source dependencies.</p>
    <h4>Visual Effects</h4>
    <p>Browse effects, filter by category or timing, and inspect the selected effect in the placed preview. Review layers, emitters and attachment placement, then apply staged changes before planning. Visual effects and gameplay perks are separate; choose perks in Stats, Perks &amp; Prices.</p>
    <p>Placement, Look and Saved always show; <b>Advanced</b> adds Layers, Emitters and Stage.</p>
    <p>The Stage tab changes only how the preview looks and never what is exported. <b>Backdrop</b> offers Studio, Dark Arena, Dusk and Night Torch (dimming ambient fill accordingly). <b>Light the item from the effect</b> adds up to four clustered point lights from glowing particles and lightning onto the item and floor. <b>Motion</b> (Static, Idle sway, Weapon swing, Orbit path) moves the stage item so non-local particles and ribbons trail through world space, and <b>Show stage floor</b> toggles the ground plane. Untick an emitter to mute it, choose <b>Solo selected</b> to isolate one, or choose <b>Show all</b> to restore all.</p>
    <p>The HDR pass accumulates additive glow without per-particle clipping, renders scene-copy screen refraction, 2D RG distortion, dedicated mask/base/normal textures, signed Fresnel rims, lit alpha smoke, GPU-instanced meshes, connected cubic B-spline ribbons, crossed beams, 3D vector fields, 128-sample spline tracks and parent-child sub-emitter carriers. These are offline viewport approximations calibrated against shader disassembly and shipped assets, not live in-game proof; verify exported effects in game.</p>
    <h4>Distribution</h4>
    <p>Choose how the player obtains the item: a supported shop, recipe, reward or item group. Review quantities, prices, ingredients and dependencies. Recipes and reward edits remain experimental. A valid item record without a working distribution route may never become available during normal play.</p>
    <h4>Output</h4>
    <p>Build plan is read-only. Review the planned files, warnings and errors before exporting.</p>
    <p>Mod folder · DMM writes a mod folder for DMM (Definitive Mod Manager), with an optional ZIP. Add the folder in DMM and mount it there.</p>
    <p>DMM exports include the texture files inside the mod archive. They omit meta/0.pathc because DMM registers the textures when mounting.</p>
    <p>Send to DMM writes the same mod straight into DMM's mods folder. The first time, choose DMM's folder, the one that contains DMM.exe, if CDMW does not find it. Then enable the mod in DMM and click Mount.</p>
    <p>After ticking Add to existing mod, choose the individual mod folder. CDMW remembers the output parent separately. Review the included items and files before exporting. Confirm replacement of an existing ZIP separately.</p>
    <p>Writing to a mod folder that CDMW wrote earlier asks first, and names the items that would be gone. An item keeps its key when you build it again for the same mod. Replace the earlier export with the new one; do not enable both.</p>
    <p>Item package · .cdmw writes a portable package that keeps the item's identity. Add it on Mod Management's Mods page and choose Send to DMM; DMM loads it into the game.</p>
    <h4>Troubleshooting</h4>
    <p>If a table fails to display, choose Retry when available to reopen the same item. Check whether Build plan finished before running it again.</p>
    <p>Game 1.0.0.3663's updated shop data is supported. Older compact layouts remain readable, and exports retain the new shop and reward fields. Use a DMM version compatible with this game update. New-item mods still need in-game testing.</p>
    <p>The first archive read after the game or a mod changes the archives checks the cached archive catalogue against the game's index files. This can take up to a minute on a slow drive; later reads reuse the result until the archives change again.</p>
    <p>An ItemInfo layout error can follow a game patch that changes item records; small patches do not always need a CDMW update. Check for CDMW and item-mod updates. Copy error report includes the source table and reader details. An unknown layout can also mean an outdated mod or damaged data.</p>
    <p>If an import reports that rest-joint positions do not match the game rig, the model's armature is not the template's skeleton. Choose Transfer from template under Weights on next import, or weight the model to the rig from Export rig GLB… and import it again. Versions before 0.11.0-alpha.25 ignored the armature, so a model that imported then can be refused now.</p>
    <p>If Build plan reports unapplied changes, return to the model or effect step and apply them. For missing textures, inspect the import dependencies. For unavailable outputs, read the selected manager's requirements. Keep the original model, working files, exported package and installation receipt distinct so recovery does not depend on the preview session.</p>
    <h4>Worked examples</h4>
    <p><b>First test: a renamed copy of a game sword</b></p>
    <ol>
      <li>In Template, search for the sword and select it.</li>
      <li>In Identity, keep the allocated IDs and enter an English name and description.</li>
      <li>In Model &amp; Placement, keep the template's own model for this first test.</li>
      <li>In Distribution, choose one supported shop and set a price.</li>
      <li>In Output, choose Build plan and read its warnings. Then export a DMM mod folder, or choose Send to DMM.</li>
      <li>In DMM, enable the mod and its item registrations entry, then mount. Buy the sword at that shop in game.</li>
    </ol>
    <p>When this works, make a new package with your own model, so that a later problem is in the model and not in the item setup.</p>
    <p><b>Your own sword or shield from Blender</b></p>
    <ol>
      <li>In Blender, export the model as GLB with its textures. FBX also works, but needs Blender chosen on the Model step. Keep each mesh section under 65,535 vertices.</li>
      <li>In Template, choose a game item of the same weapon type.</li>
      <li>In Model &amp; Placement, import your file. Weapons are fitted to the template's grip and heavy end.</li>
      <li>Use Quick turn, Move, Rotate and Scale, or the placement numbers, until the weapon looks right against the character reference from several angles.</li>
      <li>Choose Apply placement, then check Appearance and the icon.</li>
      <li>Choose a shop in Distribution, then Build plan, and export as in the first example.</li>
    </ol>
    <p><b>Armour or clothing from Blender</b></p>
    <ol>
      <li>In Template, choose a game item for the same body slot. For a garment that should swing, choose one whose cloth roughly matches yours.</li>
      <li>In Model &amp; Placement, choose Export rig GLB… in the Rig row. It saves the template mesh on the current variant's rig.</li>
      <li>In Blender, import that GLB. Model your garment standing upright on that body and weight it to that armature. Do not move, rotate or rescale the bones, and do not apply a pose as the rest pose.</li>
      <li>Export your garment from Blender as GLB, with the armature.</li>
      <li>Under Weights, choose Keep imported weights, then import your file. If it is refused, the message names the bone that is off the most. Fix that in Blender, or choose Import again with Transfer from template.</li>
      <li>In Body underneath, keep the body or clothing layers that your garment no longer needs to cut. This needs a DMM mod folder.</li>
      <li>Choose Apply placement, then Build plan, and export a DMM mod folder. Test it in game on every character that can wear it.</li>
    </ol>
                """,
}


class AboutDocumentationEnglishMixin:
    """English documentation topic content."""

    def _build_about_sections(self) -> List[Dict[str, str]]:
        return (
            self._build_start_sections()
            + self._build_workflow_core_sections()
            + self._build_workflow_planning_sections()
            + self._build_archive_mesh_sections()
            + self._build_placement_texture_sections()
            + self._build_utility_sections()
            + self._build_reference_sections()
            + self._build_environment_sections()
        )

    def _build_start_sections(self) -> List[Dict[str, str]]:
        return [
            {
                "id": "overview",
                "title": "Overview",
                "summary": "High-level tour of the app and its main surfaces.",
                "keywords": "overview about features tools archive create item model icon mesh placement texture retrofit format translations research search settings",
                "html": """
                <p>Use the <a href="topic:documentation_index">Documentation Index</a> for the complete reference.</p>
                <table>
                  <tr><th>Area</th><th>Tools</th></tr>
                  <tr><td>Find</td><td><a href="topic:archive_browser">Browse Archives</a> and <a href="topic:model_library">Model Library</a></td></tr>
                  <tr><td>Make</td><td><a href="topic:new_item_studio">Create New Item</a>, <a href="topic:mesh_editor">Mesh Editor</a> (with <a href="topic:morph_refit">Morph &amp; Refit</a> and the <a href="topic:blender_bridge">Blender Bridge</a>), <a href="topic:workflow_overview">Textures</a>, <a href="topic:icon_creator">Item Icons</a>, <a href="topic:placement_studio">Motion &amp; Combat</a>, <a href="topic:audio_studio">Audio &amp; Voiceover</a>, and <a href="topic:translation_studio">Edit Translations</a></td></tr>
                  <tr><td>My mods</td><td><a href="topic:projects_conflicts">Drafts &amp; Mods</a> and <a href="topic:mod_management">Mod Management</a></td></tr>
                  <tr><td>Look things up</td><td><a href="topic:text_search">Search File Text</a>, <a href="topic:format_explorer">Inspect File Formats</a>, and <a href="topic:research">Asset Research</a> (hidden until you turn on <b>Show Asset Research</b> in <b>Settings &gt; General</b>)</td></tr>
                </table>
                <p>On a first run, follow the <a href="topic:first_run_checklist">First Run Checklist</a>. The app opens in Compact Workspace.</p>
                <p><b>Help &gt; Documentation</b> opens the GitHub Wiki manual in your interface language. If CDMW cannot open a browser, it opens the built-in manual.</p>
                <p><b>Command Palette</b> opens with Ctrl+Shift+P from the app or the Mesh Editor viewport. Search commands for the current tool or the app. Recent commands appear first, with their shortcuts. Unavailable commands explain why. In Mesh Editor, commands act on the visible tab.</p>
                <p>Documentation follows the source build it describes. Published releases and development builds can differ; check the release notes when controls or output options differ from your installed version.</p>
                """,
            },
            {
                "id": "documentation_index",
                "title": "Documentation Index",
                "summary": "A complete, grouped index of every current documentation topic.",
                "keywords": "documentation index contents all topics wiki reference",
                "html": "",
            },
            {
                "id": "first_run_checklist",
                "title": "First Run Checklist",
                "summary": "Setup checklist for paths, tools, policy, and first test output.",
                "keywords": "first run checklist setup appearance language layout archive paths browser tools safety profile texture policy",
                "html": """
                <ol>
                  <li>In <b>Settings &gt; Appearance</b>, choose the language and shared theme you want.</li>
                  <li>In <b>Settings &gt; Setup</b>, run <b>Init Workspace</b> if you want the app to create its usual working folders, then review the status of bundled and optional helpers.</li>
                  <li>In <b>Settings &gt; Paths</b>, set <b>Game folder</b> to the Crimson Desert folder or package root before the first archive scan.</li>
                  <li>Start in <b>Browse Archives</b> for read-only discovery: scan, filter, preview, inspect Asset Family links, and extract a small sample before opening an authoring tool.</li>
                  <li>Use the <a href="topic:documentation_index">Documentation Index</a> or search to choose a tool.</li>
                  <li>For <b>Textures &gt; Upscale</b>, set <b>Original DDS root</b>, <b>PNG root</b>, and <b>Output root</b>. Test with <b>No upscaling</b> first, then a configured <b>Real-ESRGAN NCNN</b> or <b>chaiNNer</b> backend.</li>
                  <li>Keep preserve-first texture policy and automatic rules enabled, preview the plan, and test a small filtered batch before expanding it.</li>
                  <li>Choose output folders outside the game folder. Enable and mount finished mods in DMM.</li>
                  <li>When setup is stable, export an app profile from <b>Settings &gt; General</b> so paths, preferences, language, and layout can be restored together.</li>
                </ol>
                <p>If anything fails, open <a href="topic:troubleshooting">Troubleshooting &amp; Limits</a> and check the Live Log before changing many settings at once.</p>
                """,
            },
            CREATE_NEW_ITEM_SECTION,
            {
                "id": "model_library",
                "title": "Model Library",
                "summary": "Scan, preview, and hand an importable model to Create New Item.",
                "keywords": "model library scan preview import download local model create new item",
                "html": """
                <p><b>Model Library</b> keeps reusable model discovery separate from archive inspection. Scan configured locations, inspect the available preview and metadata, then choose <b>Use in Create New Item</b> to carry the resolved model into the guided authoring workflow.</p>
                <ul>
                  <li><b>Local</b> lists the models in your own folders and the ones you downloaded, <b>Online</b> searches a catalogue of models to download. <b>Folders</b> shows your folders and <b>Filters</b> adds license, creator, format and per-column filters. Either panel can be hidden.</li>
                  <li>The first time you use Online, choose <b>Set Up Online Catalogue…</b>, enter the catalogue's web address and choose Build Search Index. Set Up… opens the same window later.</li>
                  <li>A model must be downloaded or local before it can be previewed. CDMW reads OBJ, FBX, DAE, glTF and GLB files, also inside a ZIP; for other files the preview says why it stays empty.</li>
                  <li>Use filters and preview before selecting a source; the library does not silently overwrite a shipped asset.</li>
                  <li>Models that require a download or import are resolved before Create New Item opens its Model step.</li>
                  <li>Placement, material review, output planning, and any archive-changing decision remain in Create New Item.</li>
                </ul>
                """,
            },
            {
                "id": "icon_creator",
                "title": "Item Icons",
                "summary": "Prepare item-icon images and build compatible icon replacement packages.",
                "keywords": "icon creator item image source crop fit dds package replacement send to",
                "html": """
                <p><b>Item Icons</b> turns a source image into an item-icon asset using a compatible archive target as the format and path authority.</p>
                <ul>
                  <li>Choose or send in an image, review its fit, and use the target icon's dimensions and DDS contract.</li>
                  <li>Generate a replacement package for an existing icon, or let Create New Item use the result for a new equipment identity.</li>
                  <li>Tags and notes are saved when you choose another icon.</li>
                  <li><b>Textures &gt; Edit</b> can send a flattened result directly to Item Icons from its <b>Send To</b> menu.</li>
                </ul>
                """,
            },
        ]

    def _build_workflow_core_sections(self) -> List[Dict[str, str]]:
        return [
            {
                "id": "workflow_overview",
                "title": 'Textures',
                "summary": 'One texture job for Edit, Replace, Recolor, Upscale, PBR Studio, and Export.',
                "keywords": "texture workflow batch dds png rebuild compare start scan preview policy run summary",
                "html": '<p><b>Textures</b> keeps the same documents, layers, history, selection, and original DDS bindings across Edit, Replace, Recolor, and Upscale.</p><ul><li><b>Edit</b>: add images or open an existing project, then use the layered editor.</li><li><b>Replace</b>: open a folder of externally edited PNG/DDS files, auto-match originals, and build a mod. Reload Folder refreshes the batch; Remove Selected and Clear All manage it without editing every file.</li><li><b>Recolor</b>: add a mod folder or ZIP, select texture or supported material-color targets, and review a template.</li><li><b>Upscale</b>: choose a method, a model and a size, then <b>Run Upscale</b>. Folders, profiles, rules, DDS output and the package are under <b>Advanced</b>. Only ticked textures are used, and every run starts from the texture itself. The mod holds the textures that changed; textures from earlier runs in the same mod folder stay, and the log names their number.</li><li><b>PBR Studio</b>: paint color, roughness, metalness, height and normal maps of one texture set together. Opening a game texture also opens its normal (_n) and material (_sp) maps from the same folder. Export writes each map under its game name, in the format and size of its original.</li><li><b>Export</b>: one button for every mode. Its menu lists <b>Edited Texture...</b>, <b>Replacement Mod...</b>, <b>Recolored Mod...</b>, <b>Upscaled Textures...</b>, <b>PBR Texture Set...</b> and <b>Texture Package (.cdmw)...</b>, with the current mode first. Ambiguous originals require an explicit match.</li></ul><p>The texture list is on the left in every mode. The options of the chosen Edit tool are in the strip above the picture; <b>More options</b> shows the rest.</p><p>Browse Archives and the Textures replacement preview display supported DDS textures on the GPU. Choose RGB, R, G, B or A, a mip, and optional normal Z reconstruction; use Fit, 100%, zoom and pan. Signed channels map from black at -1 to white at +1. Unsupported inputs use image previews. The editing canvas is unchanged.</p><p>Batch jobs stage their outputs and publish them only after success. Cancellation or failure keeps previous output. Source mods and game archives are not modified by these export routes.</p><p>CDMW asks before it closes, or before a texture is removed, while a texture has changes that are not saved or exported.</p>',
            },
            {
                "id": "workflow_profiles",
                "title": "Workflow Profiles",
                "summary": "Reusable named per-file override sets for DDS output and direct NCNN settings.",
                "keywords": "workflow profile selected profile action dds format size mips ncnn scale tile post correction",
                "html": """
                <p><b>Workflow Profiles</b> are reusable named override sets. They are assigned by ordered rules and only override the fields you fill in. Blank fields inherit the current global workflow settings.</p>
                <h4>Selected Profile fields</h4>
                <ul>
                  <li><b>Name</b>: display name used in the rules table and matched-files table.</li>
                  <li><b>Action</b>: force one action mode for matching files. <code>Inherit Planner</code> lets the planner decide; <code>Upscale Then Rebuild</code>, <code>Rebuild From PNG</code>, <code>Preserve Original</code>, and <code>Skip</code> force that result.</li>
                  <li><b>DDS Format / DDS Size / Mipmaps</b>: optional DDS output overrides applied after the file is matched.</li>
                  <li><b>Direct NCNN Model / Scale / Tile / Extra Args / Post Correction</b>: optional per-file direct-NCNN overrides. These matter only when the selected backend is direct <b>Real-ESRGAN NCNN</b>.</li>
                </ul>
                <h4>Starter profiles</h4>
                <ul>
                  <li><b>Starter Color / Albedo</b>: batch-upscale baseline for visible color-style textures.</li>
                  <li><b>Starter Normal</b>: preserve-first baseline for normal maps.</li>
                  <li><b>Starter Height / Displacement</b>: preserve-first baseline for scalar height/displacement maps.</li>
                  <li><b>Starter Specular</b>: preserve-first baseline for specular-like scalar masks.</li>
                </ul>
                <p>The starters are meant to be sane defaults, not universal “best” answers. If a file family really should be pushed through rebuild or direct NCNN, duplicate the starter and make a more aggressive variant.</p>
                """,
            },
            {
                "id": "workflow_rules",
                "title": "Ordered Rules",
                "summary": "Last-match-wins assignment table that maps files to workflow behavior.",
                "keywords": "ordered rules selected rule match glob exact path workflow profile semantic planner profile colorspace alpha planner path last match wins",
                "html": """
                <p><b>Ordered Rules</b> are evaluated from top to bottom with <b>last match wins</b>. Exact-path rules and glob rules share one list.</p>
                <h4>Selected Rule fields</h4>
                <ul>
                  <li><b>Enabled</b>: disabled rules stay in the list but are ignored.</li>
                  <li><b>Match</b>: <code>Glob</code> matches basename or relative path patterns; <code>Exact Path</code> targets one exact relative path.</li>
                  <li><b>Pattern</b>: the glob or exact relative path to match.</li>
                  <li><b>Workflow Profile</b>: assigns one of the reusable workflow profiles above.</li>
                  <li><b>Semantic</b>: optional manual semantic override such as <code>normal:normal</code> or <code>height:displacement</code>.</li>
                  <li><b>Planner Profile</b>: optional processing-profile override that changes planner assumptions such as preferred compression, colorspace, and preserve behavior. See <a href="topic:workflow_planner_profiles">Planner Profiles</a>.</li>
                  <li><b>Colorspace</b>: optional rule-level colorspace override.</li>
                  <li><b>Alpha Policy</b>: optional rule-level alpha handling override.</li>
                  <li><b>Planner Path</b>: optional path override that tells the planner which intermediate route to prefer. See <a href="topic:workflow_planner_paths">Planner Paths</a>.</li>
                </ul>
                <h4>Authoring notes</h4>
                <ul>
                  <li>Put broad family rules near the top and one-off exact-path fixes near the bottom.</li>
                  <li>Use the <a href="topic:workflow_matched_files">Matched Files</a> table when you want to turn selected rows into exact-path assignment rules quickly.</li>
                  <li>If you are unsure, inspect the result in <b>Preview Policy</b> before running <b>Start</b>.</li>
                </ul>
                """,
            },
        ]

    def _build_workflow_planning_sections(self) -> List[Dict[str, str]]:
        return [
            {
                "id": "workflow_planner_profiles",
                "title": "Planner Profiles",
                "summary": "Meaning of planner-profile values under Selected Rule.",
                "keywords": "planner profiles selected rule color_default normal_bc5 scalar_bc4 scalar_high_precision_bc4 packed mask premultiplied float vector",
                "html": """
                <p><b>Planner Profile</b> is a low-level processing profile used by the planner. It influences preferred texture format, colorspace, alpha policy, mip hint, allowed path kinds, and preserve-first behavior.</p>
                <ul>
                  <li><code>color_default</code>: visible color textures. Prefers sRGB-aware color handling and color-style mip treatment.</li>
                  <li><code>color_cutout_alpha</code>: visible textures with cutout alpha where alpha coverage should be preserved more carefully.</li>
                  <li><code>ui_alpha</code>: UI-style visible textures with alpha.</li>
                  <li><code>normal_bc5</code>: normal maps. Linear, BC5-oriented, preserve-first.</li>
                  <li><code>scalar_bc4</code>: generic single-channel scalar/mask data. Linear, BC4-oriented, preserve-first.</li>
                  <li><code>scalar_high_precision_bc4</code>: eligible scalar technical maps that may use the high-precision technical path instead of the generic visible PNG path.</li>
                  <li><code>packed_mask_preserve_layout</code>: packed-channel masks and response maps. Preserve-first to avoid channel drift.</li>
                  <li><code>premultiplied_alpha_review_required</code>: premultiplied-alpha content that should be reviewed manually.</li>
                  <li><code>float_or_vector_preserve_only</code>: float, vector, or other precision-sensitive technical data that should stay preserve-only.</li>
                </ul>
                <p>In practice, use workflow profiles for the user-facing batch behavior and use planner profiles only when you specifically need to change the planner’s technical assumptions for a matched file or file family.</p>
                """,
            },
            {
                "id": "workflow_planner_paths",
                "title": "Planner Paths",
                "summary": "Meaning of planner-path values under Selected Rule.",
                "keywords": "planner paths selected rule visible_color_png_path technical_preserve_path technical_high_precision_path",
                "html": f"""
                <p><b>Planner Path</b> chooses the intermediate route the planner should prefer for a matched file.</p>
                <ul>
                  <li><code>visible_color_png_path</code>: {escape(describe_processing_path_kind("visible_color_png_path"))}</li>
                  <li><code>technical_preserve_path</code>: {escape(describe_processing_path_kind("technical_preserve_path"))}</li>
                  <li><code>technical_high_precision_path</code>: {escape(describe_processing_path_kind("technical_high_precision_path"))}</li>
                </ul>
                <h4>Backend behavior</h4>
                <ul>
                  <li><b>No upscaling</b>: visible-color path rebuilds from current PNG inputs. The high-precision path can rebuild from valid high-bit-depth PNG data if present.</li>
                  <li><b>Direct Real-ESRGAN NCNN</b>: visible-color path is supported. Technical high-precision path is not supported in the current tranche, so preserve behavior wins when that path is chosen.</li>
                  <li><b>chaiNNer</b>: only the visible-color path is trusted in the current tranche. Technical preserve/high-precision paths stay preserve-first.</li>
                </ul>
                <p>Use planner-path overrides carefully. Forcing technical textures onto <code>visible_color_png_path</code> is intentionally treated as a higher-risk choice.</p>
                """,
            },
            {
                "id": "workflow_matched_files",
                "title": "Matched Files",
                "summary": "Live current-match view for the workflow file set.",
                "keywords": "matched files assign profile exact path rules action effective dds ncnn summary current filter",
                "html": """
                <p><b>Matched Files</b> is a live table for the current workflow match set: DDS files under <b>Original DDS root</b> that also match the current folder/file filter.</p>
                <h4>Columns</h4>
                <ul>
                  <li><b>Path</b>: relative path inside the current Original DDS root.</li>
                  <li><b>Semantic</b>: current inferred or overridden semantic type/subtype.</li>
                  <li><b>Rule</b>: the last matching ordered rule.</li>
                  <li><b>Workflow</b>: the assigned workflow profile, if any.</li>
                  <li><b>DDS Output</b>: effective DDS output override summary.</li>
                  <li><b>NCNN</b>: effective direct-NCNN summary for that file.</li>
                  <li><b>Action</b>: final planned action after planner, rule, profile, backend, and safety logic are combined.</li>
                </ul>
                <p><b>Assign Profile</b> creates new exact-path rules for the selected rows. Because ordered rules are last-match-wins, these one-off assignment rules are appended at the end of the current rule list.</p>
                """,
            },
            {
                "id": "dds_output",
                "title": "DDS Output & Staging",
                "summary": "Global DDS rebuild defaults used by the workflow.",
                "keywords": "dds output format size mipmaps staging native png size match original custom",
                "html": """
                <p><b>DDS Output</b> defines the global rebuild defaults for files that do not receive a workflow-profile override.</p>
                <ul>
                  <li><b>Format</b>: match the original DDS or force one supported native DDS format.</li>
                  <li><b>Size</b>: rebuild to PNG size, original DDS size, or a custom size.</li>
                  <li><b>Mipmaps</b>: keep original count, generate a full chain, use a single mip, or force a custom count.</li>
                  <li><b>DDS staging</b>: when enabled with an upscaling backend, the app first converts matched DDS files to a staging PNG root before the backend runs.</li>
                </ul>
                <p>Workflow profiles can override these per file. That is why DDS Output should be thought of as the global default layer, not always the final result.</p>
                """,
            },
            {
                "id": "upscaling_backends",
                "title": "Upscaling & Backends",
                "summary": "How disabled mode, direct NCNN, and chaiNNer behave.",
                "keywords": "upscaling backend ncnn chainner disabled scale tile retry post correction source match direct backend",
                "html": """
                <p>The app supports three high-level modes in <b>Upscaling</b>.</p>
                <ul>
                  <li><b>No upscaling</b>: no upscale backend. The workflow can still rebuild DDS from existing PNG inputs.</li>
                  <li><b>Real-ESRGAN NCNN</b>: direct in-app backend with global model, scale, tile, extra args, retry/fallback behavior, and optional post correction.</li>
                  <li><b>chaiNNer</b>: external chain-based backend. The chain remains the source of truth for what actually happens.</li>
                </ul>
                <h4>Important notes</h4>
                <ul>
                  <li>Per-file direct-NCNN overrides only apply when the selected backend is direct <b>Real-ESRGAN NCNN</b>.</li>
                  <li>Automatic texture rules and planner behavior still matter even when an upscale backend is enabled.</li>
                  <li><b>Run Summary</b> is the read-only preflight view for current sources, backend, texture preset, and export behavior.</li>
                  <li><b>Preview Policy</b> is the per-file plan view for the current workflow match set.</li>
                </ul>
                """,
            },
            {
                "id": "texture_workflow_guides",
                "title": "Upscaling Guides",
                "summary": "Recipes for common DDS rebuild, upscale, and profile tasks.",
                "keywords": "texture workflow guides recipe rebuild upscale ncnn chainner dds staging profile exact path rules",
                "html": """
                <h4>Rebuild DDS without upscaling</h4>
                <ol>
                  <li>Set <b>Original DDS root</b>, <b>PNG root</b>, and <b>Output root</b>. The bundled native DDS helper is selected automatically.</li>
                  <li>Set <b>Method</b> to <b>No upscaling</b>.</li>
                  <li>Place edited PNG files under <b>PNG root</b> using matching relative paths.</li>
                  <li>Use <b>Scan</b>, then <b>Preview Policy</b>, then <b>Start</b>.</li>
                </ol>
                <h4>Direct NCNN upscale test</h4>
                <ol>
                  <li>Configure the NCNN executable and model folder.</li>
                  <li>Start with color/UI/emissive content only, or assign exact-path rules for the files you want to test.</li>
                  <li>Use a modest tile value if VRAM is limited. If the backend fails, lower tile size before changing models.</li>
                  <li>Review in Compare and only then expand the filter.</li>
                </ol>
                <h4>Use profiles for a mixed folder</h4>
                <ol>
                  <li>Create or duplicate workflow profiles for visible color, preserve-only technical maps, and any special DDS output needs.</li>
                  <li>Add broad glob rules for common suffix families near the top.</li>
                  <li>Use <b>Matched Files</b> to create exact-path rules for exceptions near the bottom.</li>
                  <li>Open <b>Preview Policy</b> and confirm the final action column before running.</li>
                </ol>
                """,
            },
            {
                "id": "compare_review",
                "title": 'Export textures',
                "summary": 'Review targets and export the shared texture job.',
                "keywords": "compare review side by side sync pan preview size mip details open in texture editor",
                "html": '<p><b>Export</b> uses the selected assets and current document state.</p><ul><li><b>Edited texture</b>: export DDS or PNG, or save the layered project. A texture that came from a DDS is written in the format of its original, with matching mipmaps, unless you choose another format.</li><li><b>Replacement mod</b>: opens the Replace tab for folder import and original matching, and builds the package once every texture has its original. Choose ambiguous matches explicitly.</li><li><b>Recolored mod</b>: choose a manager profile and output location for the current recolor template.</li><li><b>Upscaled textures</b>: review batch progress and output settings.</li></ul><p>The shared canvas provides original and split views. Export results remain available when switching modes; failed or cancelled batch jobs keep earlier usable output.</p>',
            },
        ]

    def _build_archive_mesh_sections(self) -> List[Dict[str, str]]:
        return [
            {
                "id": "archive_browser",
                "title": "Browse Archives",
                "summary": "Archive scan, preview, item lookup, active mod/original state, extraction, and DMM output.",
                "keywords": "archive browser pamt paz scan preview filter extract patch mod ready mesh audio video text dds workflow research texture editor item finder dmm active mod shadowed placement hkx bnk wem wwise sound bank",
                "html": """
                <p><b>Browse Archives</b> scans and browses Crimson Desert archives in flat or tree view. Use it to preview and extract files or write supported edits as loose DMM mods.</p>
                <div class="doc-callout doc-warning"><b>First scan note:</b> set <b>Settings &gt; Paths &gt; Game folder</b> first. The first scan reads every game package and can take a few minutes; later starts use the saved result. To start CDMW without loading the archives, turn off <b>Auto-load</b> in <b>Settings &gt; General</b> and press <b>Scan</b> when you need them.</div>
                <p>Game-folder scans ignore bin64 (including BSX, CDAL, dmm, CrimsonFastLoad, and .CrimsonModsCache) as well as top-level BSX, CDAL, CrimsonFastLoad, dmm, and .CrimsonModsCache by default. Saved custom exclusion lists stay unchanged. To exclude a mod loader or dump folder manually, add bin64 or that folder in Settings &gt; Paths &gt; Ignored folders, then reload or refresh the archives. No files are deleted.</p>
                <p>If a scan fails, the error window shows the failing archive path when the worker provides it. For a recognised mod or backup folder, Exclude folder and refresh saves that folder in Ignored folders and starts a new scan. This does not delete files. Original game archives and unknown folders do not receive this shortcut; review Details and verify the installation when appropriate.</p>
                <table>
                  <tr><th>Area</th><th>What it is for</th><th>Typical actions</th></tr>
                  <tr><td>Archive Files</td><td>Browsable index of package entries.</td><td>Filter, sort columns, resize columns, switch Flat/Folders/Categories, and select files or folders. The list starts with Name, Item Name, Type and Size; right-click the headings, or open <b>Actions &gt; Columns</b>, to show Compression, Package, State and Path.</td></tr>
                  <tr><td>Preview</td><td>Fast look at the selected asset.</td><td>View images, color-coded text/XML/HKX summaries, binary summaries, audio/video, 3D models, and sidecar-derived material context.</td></tr>
                  <tr><td>Asset Family</td><td>On-demand connection map for the selected asset.</td><td>Click <b>Asset Family</b> to load or hide its relationship list of textures, material sidecars, skeletons, animations, metadata, packages, resolution status, and usage counts without reducing the initial preview width.</td></tr>
                  <tr><td>Details</td><td>Structured metadata and diagnostics.</td><td>Check sizes, compression, package labels, strings, import summaries, preview diagnostics, and warnings.</td></tr>
                  <tr><td>Item Finder</td><td>Visual item lookup backed by iteminfo, localization, icons, and archive relationships.</td><td>Search by item name/category, browse icons, jump back to archive entries, and choose a placement source from resolved item assets.</td></tr>
                  <tr><td>Mesh Actions</td><td>Inspection, export, and direct mesh authoring.</td><td>Open in Mesh Editor, export OBJ/FBX and dependencies, inspect references, and keep unrelated HKX/placement workflows separate.</td></tr>
                  <tr><td>Motion &amp; Combat</td><td>Equipment placement, animation and combat review.</td><td>Open it from the Make group. HKX physics files open in the HKX Physics Editor from the Tools menu or the file's context menu.</td></tr>
                </table>
                <ul>
                  <li>Scan package roots and cache the discovered archive index locally.</li>
                  <li>Filter by path, package, folder, likely role, size, and previewability, then switch between flat and tree browsing as needed.</li>
                  <li>Type several words with spaces to find the paths that hold all of them, for example vest 0083. With * or ? the text is one pattern. The Categories view counts only the files your search and filters match.</li>
                  <li>Show the <b>State</b> column (right-click the headings) to understand duplicates from mod managers such as DMM: active mod rows override originals, shadowed rows are present but not the active payload, and mod-added rows have no original counterpart.</li>
                  <li>Preview supported DDS/images, text-like files, structured assets such as <code>.app_xml</code>, <code>.prefabdata_xml</code>, <code>.prefab</code>, <code>.levelinfo</code>, <code>.palevel</code>, <code>.roadsector</code>, <code>.road</code>, <code>.nav</code>, <code>.pabc</code>, <code>.pabv</code>, <code>.pabgb</code>, <code>.pabgh</code>, HKX/Havok summaries, audio/video, and model assets such as <code>.pam</code>, <code>.pamlod</code>, and <code>.pac</code>.</li>
                  <li>Extract selected or filtered content to loose folders.</li>
                  <li>Use <b>Item Finder</b> when a name/category/icon is a better starting point than a raw path; armor and horse gear categories are inferred from item names, IDs, and game metadata where possible.</li>
                  <li>In Item Finder, select Ships to browse ship equipment, blueprints and materials. Tick Only DLC items to show newly introduced items in any category; existing base-game items updated by DLC are excluded. Category counts follow the checkbox, and the filter is remembered when you reopen the finder. Clear resets it.</li>
                  <li>Hide unequippable gear checks item warnings, test and hidden gear, and player models. Choose Male armor or Female armor to filter by player model. Shared pieces appear in both. All armor includes unknown fits. These filters cannot confirm in-game use. Clear resets them.</li>
                  <li>Find socketable Abyss Gear under Progression / Reward, in Skill or Stat. Equipment-slot hints do not place these items in armor categories.</li>
                  <li>Use <b>Body &amp; Face Finder</b> to browse character models and appearance variants, including creatures and mounts, with thumbnails and an independent interactive preview.</li>
                  <li>Use <b>NPC Finder</b> to find an NPC by name or ID and list every piece its appearance file lists: armour, body, head and hair, each with its <code>.pac</code> file.</li>
                  <li>Inspect referenced model textures, export supported meshes as OBJ/FBX with dependencies, or open one directly in Mesh Editor. Replacement/import-preview, swap, material editing, and texture-tool handoffs are not Browse Archives mesh actions.</li>
                  <li>Use <a href="topic:placement_studio">Motion &amp; Combat</a> to review supported equipment placement, sockets, animation replacements and a move's combat events.</li>
                  <li>Use <a href="topic:prefab_inspector">Prefab Inspector</a> to change what a prefab is built from and save it as a mod.</li>
                  <li>Inspect and extract DDS entries without editing them here.</li>
                  <li>Restore Backup... puts back the archive files an older CDMW version changed in the game, from the backup it made at the time. It asks before writing and restores only the files that backup holds. CDMW itself no longer changes the game's archives; everything it makes is a mod. It writes a file back only inside the game folder CDMW is set to; a backup made for another game folder is refused before anything is written, and the message names the file.</li>
                  <li>Remove What an Older CDMW Installed... takes out the overlays and the game loader that CDMW up to 0.11.0-alpha.31 could install into the game folder. It looks first and lists every folder, file and entry it will remove; it removes only what it can prove CDMW put there, and lists everything else as not CDMW's. Your ASI loader and save backups are kept, and the item numbers Send to DMM uses are carried over to the CDMW folder first. It asks before removing anything, refuses while the game or DMM is running, and backs up every file it changes, so Restore Backup... puts it all back. If the check says the current game version's mount list still names CDMW's folders, use Steam's Verify integrity of game files first, then check again.</li>
                  <li>Replace sounds and edit sound banks as DMM loose mods: <b>Import WAV as Loose Mod</b> on a <code>.wem</code>, and <b>Replace Embedded Sound as Loose Mod</b> or <b>Edit Sound Bank as Loose Mod</b> on a <code>.bnk</code>. The installed game archives are not changed. See <a href="topic:archive_guides">Browse Archives Guides</a>.</li>
                  <li>Use Textures for editing, recolor, upscaling, and replacement review.</li>
                </ul>
                <p>October 2026 DLC: scan the complete game folder to include dlc/dlc_01. Browsing, extraction and Create New Item support the compact base and DLC tables. Empty DLC tables are skipped; incomplete nonempty tables still stop loading. Create New Item exports DMM mod folders and .cdmw item packages; other mod managers are not supported after the update. Direct archive patching and overlay installation remain unavailable. Export checks do not establish in-game compatibility.</p>
                <p>A compact PAMT extension table may omit its final zero byte if its declared size matches exactly. Invalid tables are still rejected; archive writes remain unsupported.</p>
                <p><b>Item Finder</b> opens an item's worn pieces together in Browse Archives, using the item's material variants and leaving out the dropped ground model. <b>Set components</b> groups the set by file. Selecting a file highlights its parts and keeps the set visible.</p>
                <p><b>Scene</b> is a resizable list of files and parts beside the 3D preview. Tick a file or part to show it, including unloaded prefab pieces such as a scabbard. Hover to highlight, click to select, and click empty space or press Esc to clear the selection.</p>
                <p>Use <b>Show all</b> or <b>Isolate</b> in the panel or its right-click menu. The menu also offers <b>Hide</b> and <b>Preview only this file</b>. Choose <b>Open ticked parts in Mesh Editor</b> to open all files with a ticked part in one session, with unticked parts hidden.</p>
                <p><b>Add to scene</b> collects models from different items or folders into one preview. Right-click a model in the file list and choose it: the model is shown with the models already in the preview. Choosing it on the model shown starts a scene with that model. Search for the next model and add it too; the scene is kept while you search, and Clear Scope ends it.</p>
                <p><b>Remove from scene</b> in the Scene panel's right-click menu takes a file out of the scene. When one model is left, the preview shows it on its own. <b>Open ticked parts in Mesh Editor</b> opens the scene's models as one session, and Build Mod writes every changed file into one mod.</p>
                <p>A scene holds up to 33 models, and only .pac models can be added. Each model is drawn in its own model space: armour lines up on the body, while a weapon or prop sits at its own origin. Add to scene does not move anything into place. A model you add draws in its default material variant; the pieces of an item's set keep the item's colours. Preview only this file, on a model of the scene, starts a new one.</p>
                <p>Browse Archives shows the panel for every model. Model Library, Create New Item, Character Finder and the reference preview show it for models with several parts.</p>
                <p>Item Finder shows recovered ship icons and model links; unavailable icons keep a letter tile. Body &amp; Face Finder reads character names from both the base game and DLC.</p>
                <p>The DLC ships its own copies of about 13,500 base files, mostly textures, level data and models. Browse Archives, previews and the editors open the DLC's copy, which the game is expected to load instead of the base file. Searching by item name also finds DLC items. Texture packages can replace textures that only the DLC ships; such a package needs the DLC installed. Audio entries offer Import WAV as Loose Mod, which writes a loose mod for DMM instead of changing the game archives.</p>
                <p>Browse Archives and the Textures replacement preview display supported DDS textures on the GPU. Choose RGB, R, G, B or A, a mip, and optional normal Z reconstruction; use Fit, 100%, zoom and pan. Signed channels map from black at -1 to white at +1. Unsupported inputs use image previews. The editing canvas is unchanged.</p>
                <p>If a DDS preview shows raw bytes, open Details and include the file path and the Decoded preview failed line in your report. Readable strings alone do not identify the decoding error.</p>
                <p>Prepared archive files and DDS preview caches support long Windows paths without changing Windows settings. If access still fails, Details includes the operating-system error and path length.</p>
                <p>Reopen the DDS entry or choose Refresh to retry a failed preview. Raw-byte fallbacks are not saved as successful previews.</p>
                <p>Use the actions beside the preview to see which edits or exports are available for the selected entry.</p>
                <p>If a model's referenced textures are unavailable, Preview shows its geometry with a Textures unavailable warning. Texture defaults from another material are not reused.</p>
                <p><b>Actions &gt; Edited Results...</b> lists meshes added from the Mesh Editor during the current app session so you can open one for another pass.</p>
                <h3>Mods mounted in DMM (experimental)</h3>
                <p>When DMM 5 mounts mods through <code>bin64\\dmm\\manifest.tsv</code>, Browse Archives, previews, Mesh Editor, Texture Editor, and Extract open DMM's mounted files in place of the game's own while keeping game tables vanilla. Previews show a DMM mod badge and Details notes the active mod; CDMW never changes DMM's files.</p>
                <p>Click <b>DMM Mods</b> on the Browse Archives toolbar to jump to <b>Mod Management &gt; Mounted in DMM</b>, inspect every mounted file and any overlaps across enabled mods, toggle DMM vs. vanilla with instant preview refresh, filter Browse Archives, or open mounted or overridden meshes and DDS textures directly.</p>
                <h3>Skinned decal sequences</h3>
                <p>Right-click a PASEQ in Browse Archives and choose Edit Skinned Decal... to change existing texture paths and decal settings, then save a loose copy. Only stored settings are shown; missing settings keep their game defaults. Texture paths may change length. Unchanged saves preserve the original bytes; edited saves are reopened and checked for unrelated changes. This experimental editor works on sequences that already have a skinned decal, mostly the decal files in sequencer/baseseq/gamesystemfx/effect. It does not add events or settings, install the effect, or verify in-game blending, attachment or removal.</p>
                <h3>GLB / FBX / OBJ export</h3>
                <p>Settings &gt; Performance &gt; Mesh export texture limit caps the longest edge at 512, 1K, 2K, 4K or 8K. Auto keeps the usual export sizes. Try 2K for large meshes. Smaller images and original files stay unchanged.</p>
                <p>Choose Export &gt; Export Model... for one PAC, PAM or PAMLOD model, then choose GLB. GLB is listed first for rigged editing; FBX and OBJ remain available. GLB includes companion metadata and resolved textures, plus weights when the skeleton and bone mapping resolve. Keep companion files together for Round-trip edit. Review export warnings; a missing skeleton or unresolved mapping means the export has no usable weights. OBJ is geometry-only.</p>
                <p>For NPC armour and clothing under <code>character/model/3_npc/</code>, <b>GLB</b> and <b>FBX</b> exports use the player skeleton for the NPC's race and body. A few pieces have no rig: no skeleton in the game holds all of their bones, so they can be exported only without a skeleton or weights.</p>
                <p>OBJ export supports Chinese and other non-English characters in output folder and file names, regardless of the interface language.</p>
                <ol>
                  <li>Select PAC, PAM or PAMLOD file rows with Ctrl or Shift. Folders and other file types are excluded.</li>
                  <li>To export several models, choose Batch Export Selected Models as GLB... (or FBX or OBJ) under Export, then choose an output folder.</li>
                  <li>Each model gets a new folder with its resolved referenced files. Existing folders are preserved. OBJ keeps source coordinates. PAC export to GLB or FBX fails without a usable skeleton unless Allow export without a skeleton is enabled.</li>
                  <li>Export runs one model at a time. Cancel keeps completed exports and stops remaining work. Review the final per-model results and use Copy Report to share failures or warnings.</li>
                </ol>
                """,
            },
            {
                "id": "archive_guides",
                "title": "Browse Archives Guides",
                "summary": "Simple archive scanning, filtering, extracting, and handoff recipes.",
                "keywords": "archive guide scan cache filter tree flat extract referenced files handoff research editor workflow",
                "html": """
                <h4>Scan packages</h4>
                <ol>
                  <li>Set the package root in <b>Settings &gt; Paths &gt; Game folder</b>. This should be the Crimson Desert folder or package root that contains the game archive files.</li>
                  <li>Click <b>Scan</b>. Use the cached result on repeat scans when the package files have not changed.</li>
                  <li>Use <b>Refresh</b> after a game update. The button changes to <b>Cancel</b> from the first version check, and Scan and the game-folder field wait until the refresh ends.</li>
                  <li>Use flat view when searching broadly and tree view when following folders.</li>
                </ol>
                <div class="doc-callout"><b>Finding things quickly:</b> the main search checks paths, basenames, and linked item/localization aliases when the item-name index is available. <b>Item Name</b> shows a direct ItemInfo/localization-to-model hash name when available, otherwise it shows the best related model-family, icon, texture, or sidecar name. Hover the cell to see whether the name is exact or inferred; an inferred name is navigation evidence, not proof that the selected file is that item.</div>
                <h4>Find useful files</h4>
                <ul>
                  <li>Filter by path fragments, package, file extension, role, size, and previewability.</li>
                  <li>Use inclusion filters for what you want and exclusion filters for noisy families.</li>
                  <li>For meshes and sidecars, click <b>Asset Family</b> to load related textures, XML, material sidecars, skeletons, and metadata only when needed.</li>
                  <li>Use <b>Item Finder</b> for name/icon/category-based lookup when the archive path is unknown.</li>
                  <li>Find arrows under <b>Weapon &gt; Arrows / Ammo</b> in Item Finder.</li>
                </ul>
                <h4>Reverse reference search</h4>
                <ol>
                  <li>Select a texture, sound, animation clip, blend space, action chart or sequence, open Asset Family, and click Find references to search supported files in the loaded archives.</li>
                  <li>Review Confirmed references separately from Name-based guesses. Incoming files appear in Used By and Asset Family without becoming automatic export dependencies.</li>
                </ol>
                <p>Confirmed references identifies explicit paths or Wwise media IDs. An ID does not identify the language or archive override used at runtime. Complete event, music and gameplay-trigger chains are not reconstructed.</p>
                <p>Sound searches check banks and text metadata first. Bank IDs match numeric .wem filenames; named sounds need a path or filename reference.</p>
                <p>Action charts, blend spaces and sequences store clips and sub-charts relative to the folders the game reads them from. Those paths count as confirmed references, and an action chart's Asset Family lists the clips, blend spaces, sub-charts and prefabs it names.</p>
                <h4>Edit an action chart</h4>
                <ol>
                  <li>In Browse Archives, click Action Charts and choose Find Action Chart by Character..., select a character's weapon slot and click Edit Chart. You can also right-click an action chart (.paac) and choose Edit Action Chart (Experimental)....</li>
                  <li>Press Ctrl+F to search by character, slot and chart together, or paste a .paac path.</li>
                  <li>Under each slot, the finder lists the charts that slot's chart includes. Which chart plays depends on the weapons equipped, so check the slot for that loadout and its included charts: Kliff's dual-wield idle comes from dualweapon_upper, which his SubWeapon chart includes.</li>
                  <li>On the Animations tab, select an animation. Change its clip, blend space, Body mask (MaskPart) or Paired lower clip and click Set for This Animation; other animations that play the same clip keep theirs. Changing Paired lower clip updates its match hash automatically.</li>
                  <li>Use Clip Length sets the animation's Clip end to the length of the clip in the Clip field. Show in Browse Archives finds that clip so you can preview it while the editor stays open.</li>
                  <li>Click Other Charts Playing This Clip... to see which other charts play the selected clip and which characters use them. The game picks a chart from the character and the weapon in hand, so tick every chart that should change and click Change in Ticked Charts; they get the same clip change in the same mod when you export.</li>
                  <li>Type new timing values in the New column under Timing. The chart speed rate above the tabs scales the whole chart.</li>
                  <li>Some moves, such as dodges and rolls, may play from the character's lower-body chart (for Kliff, basic_lower). If a timing change does not show in game, check that chart too.</li>
                  <li>Under Frame events, select an event to change its socket, equipment part, effect, prefab or sequencer, or a socket event's mode and blend time. Choose Only this animation or Every animation using this event, then click Set Event Fields. Combat events (attack, projectile, sound, voice, time scale, camera shake, rotate and illusion) also list typed numbers, and sound events show their Wwise names; what a number does in game is not proven.</li>
                  <li>On the Names and Paths tab, choose a table, select an entry and click Replace Everywhere to change every use of it in the chart.</li>
                  <li>Click Apply and Re-read. The tables and the changes list now show what the edited chart holds.</li>
                  <li>Click Export DMM Mod..., name the mod and click Send to DMM, then enable it in DMM and click Mount. Save Mod Folder... writes the same mod folder somewhere else.</li>
                  <li>To ship several charts as one mod, export each chart under the same mod name with Keep the other charts already in a mod with this name ticked. To continue a mod later, click Action Charts, choose Open Action Chart Mod... and select its folder.</li>
                  <li>Filter charts by name or folder. When exporting to a new mod, only the selected chart and linked edits are included. Loose mods stay unchanged.</li>
                </ol>
                <p>Only the fields listed above can change here. Branches, conditions and other frame-event contents stay as shipped, and the shared commonactioninfo tables cannot be edited; Motion &amp; Combat edits combat windows and branch window values and adds or removes frame events and windows. CDMW warns when a clip, blend space or sequencer is not in the game's archives, or when a socket, part or effect name is not in the chart; a socket or part the character does not have does nothing. If a new clip is longer or shorter, adjust the animation's start and end times. Clip changes (once every chart that plays the clip was changed), the chart speed rate and speed windows worked in game; setting Body mask to FullBody on fist_upper's idle rows was also externally reported working in game. Other timing values, event edits, other masks and paired lower-clip edits have not been tested in game yet.</p>
                <p>Asset Family lists a clip's event metadata, distance LOD and other voice-language copies as Path layout. A lip-sync clip and the voice line with the same name and language are paired as Line name; neither file names the other. Wwise sound details show the codec, length, loop points and markers.</p>
                <p>The search is read-only and cancellable. Files above 32 MiB are skipped; searches continue in bounded batches without a fixed total byte limit, up to 2,000 results. Review skipped, unreadable and unsupported counts; no matches does not mean unused.</p>
                <p>To change how fast moves play, use <a href="topic:placement_studio">Motion &amp; Combat</a> under Make. Click Action Charts and choose Animation Speed in Motion &amp; Combat (Experimental)..., or right-click an action chart (.paac), to open Moves &amp; Animation &gt; Set Speed on that chart's set. Open in Motion &amp; Combat shows the chart's combat events and combos.</p>
                <p>Edit Game Table Values also offers AI movement speeds and the pushed object speed rate (experimental, not tested in game).</p>
                <h4>Inspect and patch raw bytes (Advanced)</h4>
                <ol>
                  <li>Right-click any archive file in Browse Archives and choose Inspect / Patch Hex (Advanced)..., or click Inspect Raw Bytes (Advanced)... inside Action Chart Editor to jump straight to the selected animation header.</li>
                  <li>Browse in read-only mode first: use Go to offset (hex by default, or d: for decimal), Section, or Find (hex bytes or ASCII text) to jump around the file. For .paac and .paacdesc files, CDMW highlights decoded sections and explains known animation and node header fields.</li>
                  <li>To modify bytes, tick Enable in-place byte editing (Advanced), choose Hex bytes or a little-endian number type (u8, i8, u16, i16, u32, i32, f32), type the value, and click Apply Patch. Review Modified bytes (Diff) and any structural warnings, then click Export DMM Mod... or Save Patched File....</li>
                </ol>
                <p>In-place edits keep the original file length (no byte insertion or deletion) and never change the game's own archives. Raw byte patches are experimental, tied to the exact game build, and not tested in game.</p>
                <h4>Edit game table values</h4>
                <ol>
                  <li>In Browse Archives, select a decoded game data table (<code>.staticinfoheader</code> or <code>.staticinfobody</code>) and click Edit Table..., or right-click it and choose Edit Game Table Values....</li>
                  <li>Pick any supported table and click Load table. Common gameplay tables open with curated labels; tick All safe values (Experimental) (enabled automatically on the other decoded tables) to edit every proven fixed-width number or switch while keys, counts and reference IDs stay read-only.</li>
                  <li>Filter rows by localized name, internal name or key (use Show more if needed), filter fields, or tick Show read-only fields for context. For untyped raw fields, switch between Unsigned int, Signed int and Float to view or type readable numbers.</li>
                  <li>Select a value, type the new value and click Set value, or use Bulk edit (Set, Multiply or Add with optional Min and Max) and click Add to mod to queue matching rows at once.</li>
                  <li>Name the mod and click Write DMM Mod…, then enable it in DMM and click Mount. Use Open Existing Mod… to reload a table mod you wrote earlier, or Export Loose Files… to save the edited table files to a folder.</li>
                </ol>
                <p>Write DMM Mod… embeds .cdpatch recipes in the mod manifest so Mod Management can merge compatible mods and update them after a game update. Drop chances are in millionths. A value of 1,000,000 means every time. Only fixed-width values and supported dye tags can change. DLC-only rows are locked for DMM compatibility. These edits are untested in game. To ship table changes with a new item, use Game table changes… on Create New Item's Stats step.</p>
                <h4>Edit Dye Materials...</h4>
                <p>Right-click an existing armor model (.pac). Choose Edit Dye Materials... and select a part and RGB channel. Choose Cloth, Leather or Metal, then click Set value. Slot numbers and textures stay unchanged.</p>
                <p>Select All tags in this slot to change active tags on the same model and property together. Edit overrides separately. Use Restore value to undo a change or Write DMM Mod… to export. Check the finish with the dye slot unselected and in gameplay.</p>
                <p>For Cloth to Leather or Metal, check Adjust cloth shading before Write DMM Mod… to include supported Cloth_Ver2 material changes in the same mod. Review the listed channels for all edited models. Leave it off for dye tags alone.</p>
                <p>Disable the old cloth mask test mod. Other mods replacing the same .pac_xml can conflict. To update a combined mod, use Open Existing Mod… and review it again. Automatic table merges and rebuilds cannot include these material changes.</p>
                <h4>Replace sounds and edit sound banks</h4>
                <ol>
                  <li>To replace a sound, right-click a <code>.wem</code> and choose <b>Import WAV as Loose Mod</b>, or right-click a <code>.bnk</code> and choose <b>Replace Embedded Sound as Loose Mod</b> to pick one of the sounds it carries.</li>
                  <li>Pick the new audio. A <code>.wem</code> made with your own Wwise install is used as it is; other audio becomes uncompressed PCM with the original's channels and sample rate, which is several times larger.</li>
                  <li>CDMW finds every sound bank that plays that sound and writes them with the new file into one mod, so the banks describe the new size and format. This can take a minute on the first scan of all banks.</li>
                  <li>To change a bank's stored values, right-click a <code>.bnk</code> and choose <b>Edit Sound Bank as Loose Mod</b>. Change volume, pitch, filters, delays, loop counts or playlist weights in the <b>New</b> column, add or remove those properties, or add a sound to a random container (a copy of one of its sounds playing your audio) or remove one.</li>
                  <li>Choose the export folder, then copy the mod into DMM's mods folder, enable it and Mount.</li>
                </ol>
                <ul>
                  <li>On a bus, Volume only affects sounds routed straight to that bus; BusVolume is the bus's own volume.</li>
                  <li>Music keeps the original sound's clip length: a longer replacement is cut off and a shorter one is followed by silence. The completion message says so.</li>
                  <li>DMM treats files in a language folder (for example <code>sound\\windows\\english(us)\\</code>) as a language variant and only uses them when that language is selected in DMM.</li>
                </ul>
                <div class="doc-callout doc-warning"><b>Limits:</b> CDMW cannot encode Wwise Vorbis itself. A named voice line (a <code>.wem</code> with a name instead of a number) accepts only a Wwise Vorbis <code>.wem</code>, because the game decides how it is decoded; replacing one has not been tested in game yet, and neither has removing a sound from a container. Sounds that a bank only streams with an unrecognised prefix, or that play through the game's external sources, are refused. Value edits, added properties, swapped sounds, PCM and added container sounds were tested in game through DMM.</div>
                <h4>Add bones to a skeleton</h4>
                <ol>
                  <li>Right-click a <code>.pab</code> skeleton and choose <b>Add Bones...</b>.</li>
                  <li>Pick the bone to hang new bones from, in the tree or on the front and side views, then click <b>Add Child Bone</b> or <b>Add Chain...</b> and set each new bone's offset.</li>
                  <li>Click <b>Save as Mod...</b> to write a mod-ready loose package, or <b>Save Draft...</b> to continue later.</li>
                  <li>For a new item, choose <b>Add bones...</b> in Create New Item's Rig row instead, so an imported model can be weighted to the new bones and the item ships them.</li>
                </ol>
                <div class="doc-callout doc-warning"><b>Experimental:</b> a skeleton with added bones has not been tested in game. New bones have no animation or physics of their own, shipped bones cannot be renamed, removed or reordered, and another mod that replaces the same skeleton file overrides the added bones.</div>
                <h4>Find bodies and faces</h4>
                <p>After scanning, open <b>Body &amp; Face Finder</b>. Choose <b>Bodies</b> or <b>Faces</b>, then <b>Unique assets</b> or <b>Appearance variants</b>. Search character names, IDs or paths, and narrow results with the component, family and resolution filters.</p>
                <p><b>Used by / Components</b> connects shared meshes and appearances. Double-click a result or choose <b>Show exact files</b> to open its exact files in Browse Archives. Use <b>Show related files</b> for its dependencies. Thumbnails load as you browse.</p>
                <p>The face preview and <b>Export FBX…</b> include the appearance's eyes, brows and other facial parts. <b>Show exact files</b> still lists only the head file for a face result.</p>
                <p><b>Base appearance</b> applies supported context; complete customization is not reproduced. <b>Textures unavailable</b> identifies a geometry-only preview. Embedded faces use their owning body, and unresolved models remain listed with their source evidence. Refreshing archives requires reopening the finder.</p>
                <p>Previews keep the selected face shape when sharing a skeleton, and faces without shape adjustments keep their original geometry.</p>
                <p><b>Export FBX…</b> exports the selected models as FBX files, each with the face shape the selected appearance gives it. Choose an output folder; the next export starts there.</p>
                <p><b>Kliff's Character Creator look…</b> exports the look Khione95's Character Creator mod gives Kliff as one FBX per part (body, head, hair and beard), each with the face shape its game prefab gives it. It reads the mod's files in <code>bin64\\CharacterCreator</code> and changes nothing there or in your saves. The button is available when the mod is installed; choose an output folder, and the result lists each part's files.</p>
                <p>Height, head scale, colours and sliders are reported but not applied to the FBX files. Only Kliff's look is read, because Damiane's and Oongka's profiles do not reach those characters in game. CDMW reads Character Creator 9.1.16 and refuses other versions.</p>

                <h4>Find an NPC's pieces</h4>
                <p>After scanning, open <b>NPC Finder</b> from Browse Archives, or choose <b>Open in NPC Finder</b> in Body &amp; Face Finder. Search a name such as <i>Ross</i>, an internal name, an appearance file or a character ID; an exact ID shows only that character. <b>Type</b> narrows the list to NPCs, creatures, mounts or the player, and <b>Has armour</b> hides appearances with no armour.</p>
                <p>Selecting an NPC lists the pieces of its appearance file: the armour from each <code>&lt;Armor&gt;</code> prefab first, with its slot (Upperbody, Lowerbody, Cloak, Foot, Hand, Helm), then the body, head and hair. An NPC with several appearance variants has a variant list. The first scan of a session reads every appearance file and prefab; later opens use a cache.</p>
                <p><b>Show outfit in Browse Archives</b> shows every piece of the outfit as a worn set, <b>Show in Browse Archives</b> shows the selected piece, and <b>Open in Mesh Editor</b> opens the selected piece. <b>Use in Create New Item</b> starts from an item that uses the piece, when one is known. <b>Worn by</b> lists every appearance that uses the same model or prefab. <b>Export list…</b> saves the outfit as CSV or text.</p>
                <p>A piece whose prefab or model is not in the archives stays listed with the reason. CDMW only reads the files here; it changes nothing.</p>
                <p><b>Composite Preview...</b> shows the selected model on a character that wears it. It lists those characters by name; type in the box above the list to find one.</p>
                <table>
                  <tr><th>Goal</th><th>Use</th><th>Notes</th></tr>
                  <tr><td>Find a character or item model</td><td>Search by file stem, folder, or in-game name; use the <b>Item Name</b> column when available.</td><td>The tooltip identifies direct names and inferred navigation evidence without spending a second table column on confidence.</td></tr>
                  <tr><td>Tell which duplicate is active</td><td>Right-click the headings and show the <b>State</b> column.</td><td><b>Active mod</b> is the replacement payload currently winning over an original; <b>Shadowed original</b> or <b>Shadowed mod</b> means another row with the same virtual path has priority.</td></tr>
                  <tr><td>Find textures used by a model</td><td>Select the model and click <b>Asset Family</b>.</td><td>Resolved means the app found an archive entry; partial means metadata exists but some texture decoding or archive data is incomplete.</td></tr>
                  <tr><td>Review equipment placement</td><td>Open <b>Motion &amp; Combat</b>.</td><td>Prepare the target and replacement, compare their placement and animation, then review the exact files before export.</td></tr>
                  <tr><td>Find material values</td><td>Look for <code>.pac_xml</code>, <code>.pam_xml</code>, <code>.pamlod_xml</code>, or <code>.pami</code> sidecars.</td><td>Inspect the sidecar and its Asset Family as read-only context. Mesh Editor offers experimental Glow, Translucency, and Shader experiments for supported parts with captured material dependencies.</td></tr>
                  <tr><td>Understand a selected file</td><td>Open <b>Details</b>.</td><td>Details includes package, raw/stored size, compression, preview diagnostics, readable strings, and import summaries.</td></tr>
                </table>
                <h4>Modded duplicates and active rows</h4>
                <ul>
                  <li>When original and modded packages contain the same virtual path, the browser keeps both rows visible so you can inspect exactly what exists.</li>
                  <li><b>Active mod</b> and <b>Active original</b> mark the row that currently wins for that virtual path. <b>Shadowed</b> rows are lower priority. <b>Mod-added</b> means the file exists only in a mod package.</li>
                  <li>Use this before extracting or replacing files so you know whether you are looking at original game data or a DMM/mod-manager replacement.</li>
                </ul>
                <h4>Export file paths</h4>
                <ul>
                  <li>Choose Actions &gt; Export File Paths... to save a TXT or CSV reference without extracting any file contents.</li>
                  <li>Choose All files, Filtered results, Selected files (up to 4,096), or Selected folder (including subfolders). Filtered and folder exports use the last applied Search and include matching rows beyond the visible page.</li>
                  <li>TXT writes one archive-relative path per line. CSV adds filename, package and source_pamt columns. Duplicate paths are retained so archive copies remain distinguishable.</li>
                  <li>All files includes only the loaded catalogue; ignored folders stay excluded. Cancel leaves an existing destination unchanged. The list does not add mod-manager installation prefixes.</li>
                </ul>
                <h4>Extract or hand off</h4>
                <ul>
                  <li>Select any file types with Ctrl or Shift, then right-click a selected row and choose Extract Selected. Mixed formats are supported.</li>
                  <li>Choose Extract Filtered from Actions or a file's right-click menu to extract every result of the applied search, including unloaded pages. Apply changed filters with Search first.</li>
                  <li>Right-click a folder and choose Export Folder... to extract its matching contents and subfolders.</li>
                  <li>Set the Extract to folder in Settings &gt; Paths, then review the destination. If the folder already holds files, one question asks whether to replace files of the same name, keep both, or empty the folder first. Files keep their original formats and folder paths; OBJ/FBX conversion is separate.</li>
                  <li>Individual file selections are limited to 4,096 rows. Use Extract Filtered or Export Folder... for larger sets.</li>
                  <li>Exports wait until every file is on disk before reporting success. Turn off <b>Settings &gt; Performance &gt; Export safety</b> for much faster exports of many files; a power loss or system crash right after such an export can leave some exported files empty or incomplete.</li>
                  <li>Extract supported DDS/images when needed, then open the dedicated texture tool directly. Browse Archives keeps texture processing out of its normal action surface.</li>
                </ul>
                <p>Archive patching is intentionally separate from normal browsing. Patch actions only appear for supported formats and use explicit confirmation plus backup/restore where available. Audio is written as DMM loose mods instead.</p>
                """,
            },
            {
                "id": "prefab_inspector",
                "title": "Prefab Inspector",
                "summary": "Change a prefab's files, text, placements, values and objects, then save it as an item package or a DMM mod folder.",
                "keywords": "prefab inspector edit path retarget mesh socket tag alias placement transform move rotate scale value number duplicate remove object item package cdmw cditem loose folder dmm prefab edit json",
                "html": """
                <p>A prefab lists the parts an item or object is built from: its mesh and other files, sockets, effects, and where each part sits. Prefab Inspector shows that list and lets you change it. The game's archives are never changed; you save the result as a mod.</p>
                <h4>Open a prefab</h4>
                <ol>
                  <li>In Browse Archives, right-click a .prefab file and choose Open Prefab Inspector... The progress bar shows the file being read and the archives being indexed.</li>
                  <li>Tick Only rows I can change to hide everything you cannot edit.</li>
                </ol>
                <p>Each object is a heading with its files, text and values below it.</p>
                <h4>Change it</h4>
                <ul>
                  <li>Double-click a file path to type a new one, or choose Swap for another file... to pick from the files of that kind in the game. Any length is fine.</li>
                  <li>Double-click text such as a socket name, tag or alias to change it. Leave a row empty to clear it.</li>
                  <li>Double-click a placement to move, rotate or rescale it. Each entry of a placement list has its own row.</li>
                  <li>Double-click a number, switch or vector to change it. Values whose layout is not confirmed, such as colours, are shown but cannot be changed.</li>
                  <li>Right-click an object and choose Duplicate this object or Remove this object. These apply at once, so save or undo row changes first.</li>
                  <li>Right-click a row and choose Undo this row, or click Undo all changes to start again.</li>
                </ul>
                <h4>Save it</h4>
                <ol>
                  <li>Click Save changes..., read the list of changes and any warnings, and confirm.</li>
                  <li>Close the window and choose how to save: Item Package (.cdmw)... writes a new item package for the Mods page, Add to Item Package... adds the edit to an existing package as its next release, and Loose Folder... writes a mod folder for DMM.</li>
                </ol>
                <p>With Add to Item Package..., the prefab can use a mesh that the package's own item adds.</p>
                <p>To reuse edits, Export Prefab Edit JSON... saves them as a text file, and Import Prefab Edit JSON... applies one to the selected prefab and offers the same three ways to save.</p>
                <div class="doc-callout doc-warning"><b>Limitations:</b> Loading edited prefabs in game is untested. About 0.5% of prefabs are read only in part; on those, a file path can only be replaced by one of exactly the same length, and nothing else can be changed. An item package will not load after a game update changes the original prefab, when the edit was made on another mod's version of it, or when a path points at a file that neither the game nor the package provides. Prefabs saved with Duplicate this object or Remove this object in 0.11.0-alpha.31 or earlier are damaged; redo those edits from the game's copy.</div>
                """,
            },
            {
                "id": "mesh_editor",
                "title": "Mesh Editor",
                "summary": "Permanent standalone viewport, resident native interaction, capability-gated LOD0 authoring, review, and safe mesh output.",
                "keywords": "mesh editor viewport standalone workspace no-session guidance select move grab smooth inflate pinch undo redo resident native interaction solid textured authoring exact game asset free edit replace from archive pam pamlod pac object transform overlay export sidecar app xml pac xml glow translucency shader vertex parameters skin weights cloth physics profile cloth guides pins collision shapes keyboard shortcuts hotkeys keys rig weights bone palette weight diagnostics weight brush pose preview paa clip donor pac paint weights in blender",
                "html": """
<p><b>Mesh Editor</b> opens supported archive or local meshes in the embedded Rust/D3D12 editor. A missing or incompatible helper blocks editing and offers Retry.</p>
                <p><a href="topic:mesh_armor_mashup">Armor mashup tutorial</a>: put a shoulder plate from one armor on another, step by step.</p>
                <p>Open in Mesh Editor edits one piece with the others as references. Switch editable piece asks you to resolve unsaved changes before changing the editable file.</p>
                <h4>Open and author a mesh</h4>
                <ul>
                  <li>Choose Open in Mesh Editor for a supported PAC, PAM, or PAMLOD in Browse Archives, or click <b>Open Local Mesh...</b> (or press <code>Ctrl+Shift+P</code>) to open a loose or non-vanilla PAC, PAM, or PAMLOD directly from disk without packing it into an archive or loading game archives.</li>
                  <li>You can also drag and drop supported files onto Mesh Editor (including the 3D viewport): <code>.pac</code>, <code>.pam</code>, <code>.pamlod</code>, mod folders, editable round-trip packages or <code>.glb</code>/<code>.gltf</code>/<code>.fbx</code>/<code>.obj</code>/<code>.dae</code> replacements, <code>.paa</code> pose clips, or image/DDS textures (opened in Textures &gt; Edit).</li>
                  <li>For a local mesh, CDMW loads sibling material sidecars, <code>.dds</code> textures and <code>.pab</code> skeletons from the file's folder first and uses loaded game archives for any remaining vanilla references. A bare file with no game-relative folder path can be exported to GLB/FBX/OBJ or saved with <b>Export PAC As…</b> (which refuses to overwrite the source file), while <b>Build Mod</b> requires a game-relative folder path.</li>
                  <li>The top bar holds the Select, Mesh, UV, View, Blender and Output menus. Each section of a menu is a card, and its commands are buttons with icons. Click outside a menu or press Esc to close it, or click its pin to keep it open. The Parts list always shows on the right, with the Material, Vertex, Layers, History and Paint tabs below it.</li>
                  <li>Use selection, transforms, brushes, topology, cleanup, normals, UVs, layers, and Morph &amp; Refit where enabled. Each disabled control explains its limit.</li>
                  <li>Exact saves your changes in the game's own file. A .pac, .pam or .pamlod file takes the commands in the Mesh and UV menus there, also those that add geometry such as Subdivide, Extrude and Mirror (experimental, not checked in game). A new Part is written into the Part it came from. In a .pac, a Part with added geometry uses the edited mesh at every distance. In a .pam or .pamlod, the simpler models shown at a distance stay as they are. Archive Refit needs Free Edit for these commands, which saves an OBJ package instead.</li>
                  <li>Geometry Layers also work in Exact: Copy Selection and Paste New Layer, and Finish writes each copy into the game Part it came from, at full detail only.</li>
                  <li>Output, beside Finish Edit Mesh, shows the route Finish follows. Open it to switch between Exact and Free Edit, choose a Free Edit package folder, or open a package in CDMW.</li>
                  <li>Edits and Undo/Redo stay in an isolated session until Finish Edit Mesh validates and publishes the result. Run validation again before exporting the changed revision.</li>
                </ul>
                <p>Use Orbit to navigate without editing: right-drag orbits, middle-drag pans, and the wheel zooms. Fit frames the whole mesh; Frame Selected frames the selection. Solid (Textured) needs resolved materials. Base Color needs them too and shows each material's base color texture without lighting or reflections, so dark or very reflective models are easier to read. Solid + Wire, X-Ray, Normals, Bounds, and Bones provide inspection views.</p>
                <p><b>Ground</b> shows the floor and its shadow. <b>Ground grid</b> shows the grid and the red X and blue Z axes. <b>Shadows</b> and <b>Ambient occlusion</b> start on in Textured and Game Outdoor. Icons and thumbnails omit the floor; icons keep self-shadows on a transparent background.</p>
                <p><b>Studio (fixed lights)</b> is the default <b>Lighting preset</b>. Its lights stay put as you orbit and are tuned to the game's item icons. The preview has its own lighting and post-processing.</p>
                <p>Under Studio (fixed lights), the Viewport Shading bar and popover at the top-right of the 3D view (and the View panel in the Mesh Editor) offer six built-in lighting environments (Studio, Pywel Daylight, Pywel Sunset, Overcast Forest, Moonlit Night and Torchlit Interior), optional custom .hdr HDRI loading, and Light rotation, Exposure, World Opacity, Blur and Wetness sliders. They change only how the 3D view looks, not the mesh or its files; Reset puts them back.</p>
                <p>View mode, background colour, lighting and ground settings follow you between the Mesh Editor and 3D previews. Create New Item can use its own <b>Dark mode</b> or <b>Use global settings</b>. Turn off <b>Load textures automatically after geometry</b> to start with geometry only.</p>
                <p>When declared by the asset, head previews load the eyes and teeth with the face and apply its authored shape. Iris and pupil textures keep their own colours.</p>
                <p>Very large models with many materials compose their materials only while they fit the 768 MiB texture limit. The remaining parts show their plain game textures, and the status line says how many parts use simplified materials.</p>
                <p><b>Open set in Mesh Editor</b> edits the pieces together. <b>View</b> controls visibility. <b>Include</b> controls output. Build writes separate PACs for changed, included files. In the Parts list, each .pac file has its own filled row with its parts below it. Click the file name to select all its parts. All Mesh menu commands and Auto Unwrap work in a set while the selection stays in one .pac file. If a changed part has to be rebuilt, it uses the edited mesh at every detail level. Incompatible rigs and empty-file output are refused. Before opening an oversized set, CDMW names the reduced-detail references and explains why. Save a set draft to resume later. Set output has not been checked in game.</p>
                <p>Textured previews use the game's material rules for dye, layered colours and symbols, wear, eyes, skin, hair and foliage. Material variants follow the item when opened from Item Finder. Cached previews from earlier versions rebuild the first time you open them.</p>
                <h4>Parts</h4>
                <p><b>Parts</b> has the same right-click controls as the <a href="topic:archive_browser">Scene panel</a>, including on hidden parts. Click empty space or press Esc when it has nothing else to close or cancel to clear the selection.</p>
                <p>Part colors and Island colors are in the ⋯ menu above the Parts list and under View &gt; Display. They also work outside Morph &amp; Refit. Matching swatches identify parts and islands; turn the active color option off to return to the normal display.</p>
                <p>Island colors applies in Edit view and keeps selection, pending fitting edits, textures and exports unchanged. New local geometry stays gray until its island data updates.</p>
                <p>Open Parts on hover is in the same ⋯ menu and is off by default. Enable it to open a collapsed Inspector when hovering a visible surface; saved choices are retained. Open lists still highlight and reveal matching names while keeping the chosen Parts or Mesh islands tab. Selection and pending fitting edits stay unchanged.</p>
                <p>Hover an island name in Mesh islands or Morph &amp; Refit &gt; Choose mesh islands to highlight only that island in the viewport. Hover a visible island in the viewport to highlight and reveal its name in the open lists. Move away to clear the highlight. Selection and pending fitting edits stay unchanged; hidden geometry stays hidden.</p>
                <p>View hides geometry only in the viewport; Mod or Include controls output inclusion. Use Output Preview to inspect the prepared result. Mesh islands addresses disconnected pieces within a part. Unsupported lower-LOD mappings block exclusion rather than guessing which triangles should disappear.</p>
                <h4>Replacement imports</h4>
                <p>Use Import Replacement... for an entire archive mesh or selected parts. Map every imported part under Parts, then choose Original, Game item, or From file under Material. Their full names, shown in the tooltips, are Keep Original Materials, Existing Game Materials, and Imported Materials &amp; Textures.</p>
                <p><b>Replace</b> at the top of the Import tab puts your model in place of the game part. <b>Add</b> keeps what the game part has: your model joins it and uses its material, so its UVs must fit that part's textures. The part's moving cloth keeps moving; what you add follows the bones only. Add works on .pac models.</p>
                <p><b>New part</b> keeps every game part and adds your model beside them, as a part of its own with its own material. On the Parts card, choose the game part each new part starts as a copy of: it gives the new part its bone and cloth settings and, with Original, its material. Several new parts can start from the same game part, and a model can hold up to 64 parts. A new part can be edited, left out and undone like the others. New part works on .pac models. It is experimental and has not been tested in game yet.</p>
                <p>Without New part, the number of parts stays the same and each part has one material. To make room for a new model with its own material, select two or more parts in the Parts list, choose <b>Combine...</b> and pick the part that stays. It keeps its material and cloth, and the others move into it, so choose parts that share a texture. The others are then empty and left out of the mod: select one and choose Import Replacement... to put your model there. A part that moves with cloth physics has to be the one that stays. Combine worked in game with one armor. Add has not been checked in game yet.</p>
                <p><b>Transfer original cloth bindings</b> keeps the cloth physics of a part you replace. It starts on for a part you exported, edited and brought back, and is always on for a return from Blender. It starts off for a new model, which then only follows the bones. If the new shape does not fit the original cloth, Apply stops and changes nothing.</p>
                <p>With Existing Game Materials, CDMW transplants native .pac_xml material blocks and game texture references from another shipped item into your replacement companion file without duplicating archive DDS files. When importing a GLB exported from CDMW or Blender Bridge, CDMW reads embedded game-material provenance automatically and selects Existing Game Materials as the default for kitbashed or layered armor imports. Under Game item, use Choose for All Parts... to give every part the same material, or Choose per Part... to pick one for each. Reset undoes your own choice. Search for the game item, then pick one of its materials; the window says whether it can be dyed. If that item has several colour versions, its first one is used for every version of your item. Keep Original Materials keeps all colour versions of your item. Each target game part holds one shader wrapper, so if multiple imported pieces with different donor shaders map onto the same target part, split them onto separate target parts or choose one shared material. Layer appearance and in-game dye behavior depend on the target item and slot; verify exported kitbashes in game.</p>
                <p>If an import brings baked Blender preview textures from a layered Ver2 armor and you choose Imported Materials &amp; Textures, CDMW warns that baked preview pixels overwrite the game's layered shaders and dye masks with flat albedo textures.</p>
                <p>With Imported Materials &amp; Textures, the imported surface takes the model's own roughness and metallic maps or values when its MTL or glTF has them, and otherwise the average surface of the game part it replaces, so it no longer shines like a mirror. Roughness and Metallic start at that surface; moving one sets a single value for the whole import instead, which replaces the model's own maps. They work on the Ver2 equipment materials that armour uses and on the standard materials that most creatures use; hover them to see why they are unavailable on other items.</p>
                <p>Plain PBR materials preserve roughness and metallic detail on compatible Standard and Ver2 parts. Uncheck this option to keep the original shaders.</p>
                <p>Helper parts such as a helmet's <code>_inside</code> keep the game's material. If mapping warns about one, map the import to a main part or keep the original materials.</p>
                <p>Import Replacement reads OBJ, DAE, glTF, GLB and FBX. FBX is converted with the Blender chosen for Create New Item; the first FBX asks for blender.exe.</p>
                <p>A rigged model shows a Weights choice before Apply Replacement:</p>
                <ul>
                  <li><b>Keep Imported Weights</b> uses the model's own weights. Its rig must be this model's game skeleton: open the Output menu at the top and choose Export Rig GLB..., weight your model to that rig in Blender, and do not move, rotate or rescale the bones.</li>
                  <li><b>Reduce to Six Influences</b> keeps each vertex's six strongest bones and rebalances them. A game vertex holds six.</li>
                  <li><b>Move to Parent Bones</b> keeps the model's weights, but moves weight on a bone the original model does not use to its nearest parent bone that it does. Those vertices then follow that parent rigidly. Use it for a model merged from two game parts, such as two hairstyles.</li>
                  <li><b>Add Bones to Model (Experimental)</b> keeps the weights exactly and adds the game bones the model uses to this model's bone list. A model with added bones has not been tested in game yet, so test it before sharing the mod.</li>
                  <li><b>Transfer from Original</b> replaces the model's weights with the original model's weights at the nearest surface. It works with any rig, or none.</li>
                </ul>
                <p>Hover an unavailable choice to see why, for example the bone that is furthest from the game skeleton. Parts without weights always take the original part's weights. After Apply, Weights from the last import lists what was done.</p>
                <p>Transferred weights follow the nearest surface, so rigid pieces such as horns can bend with what they touch. Check them in Rig &amp; Weights and pin them to the right bone there.</p>
                <p>Imports keep their decoded size and position. Fit to Original is optional; Reset Placement restores the import. Mod controls output inclusion; viewport hiding stays independent.</p>
                <p>Neutral-appearance meshes show an Experimental warning; imports and Mod inclusion are available without an extra enable button. Positioning, scale or animation may be wrong in game. Imports keep their placement; export reverses the neutral display transform using transferred skin weights. Invalid geometry and missing dependencies still block output.</p>
                <p>Output Preview shows the prepared result. Finish, validate, then Build Mod to include required companion files. Replacement drafts preserve geometry, inclusion, materials and placement.</p>
                <p>Replacement supports one eligible PAC, PAM or PAMLOD at a time. Clear active Morph &amp; Refit bindings first; unsupported layouts or missing dependencies block Apply.</p>
                <h4>Material experiments</h4>
                <p>Choose the parts in the Parts list, then open the Material tab below it and expand Glow, Translucency, or Shader experiments. Mesh islands is a separate list beside Parts. Supported choices depend on the captured source shader and material dependencies. The game does not draw glow on translucent parts. Apply stages the edit; Restore and Undo/Redo recover earlier settings. Finish, validate, then Build Mod to include the material companions.</p>
                <p>Parts sharing a material wrapper need matching settings. Restore incompatible overrides before choosing another experiment. Previews approximate the game shaders; refraction, lighting, and animation may differ in game.</p>
                <p>In <b>Shader experiments</b>, sliders start at the original values and preview changes as you drag. Reset a field, choose a built-in or saved preset, or use <b>Index</b> to choose a material variant. Use <b>Copy rows</b> for the source values and <b>Show original material</b> to compare. <b>Replace...</b> accepts DDS or converts PNG, TGA, JPG or BMP to DDS, and reloads the replacement when saved again.</p>
                <p>To switch to net veil or layered glass, use <b>Rewrite with this shader's own parameter set</b>. Ver2 layers are baked first. <b>Replace the material outright (force)</b> can rewrite other equipment materials and keep selected textures, but loses dye and layer colours. These conversions have not been checked in game.</p>
                <p>On the wedding veil, use <b>Thread width scale</b>, <b>Lace strength</b> and lace repeat, offset and rotation. <b>Game screen size</b> sets the preview's net spacing. Lace edits have not been checked in game. Use <b>Hide selection highlight</b> (Shift+H) to judge the material without the selection tint.</p>
                <h4>Vertex Parameters</h4>
                <p>Open the Vertex tab, below the Parts list, and select vertices, edges, faces, or parts. Inspect Position, UV Coordinates, Normals, and Skin Weights, enter supported changes, then choose Apply to commit the batch as one Undo step. Discard clears pending inputs.</p>
                <p>Editing depends on the format, LOD, source mapping, and output support. Unsupported channels remain read-only; a rejected batch changes no vertices. UV1 and vertex colours are not editable. Skin weight editing requires a supported Exact PAC LOD0 layout and resolved bone palette; edit the weights of parts brought in by Import Replacement in Rig &amp; Weights.</p>
                <h4>Authored cloth profiles</h4>
                <p>Choose the Cloth tool, open Physics profile and choose a captured variant. Use profile in preview loads supported starting values; preview sliders do not change the mod.</p>
                <p>Under Edit profile for mod, choose the shared assignment group and source profile, then select the raw values to override. Apply profile edit and Restore profile assignment support Undo/Redo. Finish and Build Mod include the cloned profile, catalogue, and sidecar assignment; a single PAC export cannot contain these companions.</p>
                <p>The active game variant is not inferred. Profile edits do not create cloth guides or bone bindings, and preview motion does not establish in-game behavior.</p>
                <h4>Cloth guides, pins and collision shapes (experimental)</h4>
                <p>These tools work on an original game PAC. They are in the Cloth tool, under Experimental features. None of them is checked in game, and preview motion does not establish in-game behavior.</p>
                <p>Create cloth guides builds a new guide mesh for the included cloth parts from the Source LOD you choose, up to 1,024 guides. Guides need something to hold them. Tick Pin guides at or above Y, or paint pins: under Cloth pins choose Pin brush and drag over the places where the cloth attaches. Unpin brush removes pins, and Pin selection pins the selected vertices. Then tick Use painted pins and choose Create / update guides. Pinned guides follow the bones and the rest swing from them. Every separate piece needs a pin or a vertex above the height. After you change the pins, choose Create / update guides again to use them; the panel reminds you. A triangle that collapses when a seam is welded, or that is too thin to store, is left out of the guides; the panel says how many were skipped on each part, and the model itself is unchanged. Guides made this way are not checked in game.</p>
                <p>Collision shapes lists the shapes that cloth collides with. Choose a shape and enter a new size or position, choose Copy shape to add another one on the same bone, or choose Remove shape. Scale all sizes resizes every shape at once. Apply shape edits stages the change and the cloth preview uses it; Undo/Redo and Restore source shapes bring the original back. Finish, validate, then Build Mod to include the edited file.</p>
                <p>A model's own shapes are stored in its PAC and change that model only. Body and head shapes, loaded under Collision sources, live in a file that every model on that body uses: Build Mod ships the edited file, which changes them all and conflicts with other mods that ship it.</p>
                <p>Limits: a new shape can only be a copy of an existing one, and its kind cannot change. Mesh shapes can be moved, copied or removed, not resized. Each set keeps at least one shape, and a body or head set with head shapes keeps at least one of them. A body or head set that contains a box or mesh shape cannot be loaded, and body files in a layout CDMW does not read are refused.</p>
                <h4>Hair Tools (Experimental)</h4>
                <p>Hair Tools is experimental for Kliff, Damiane and Oongka. Create starts on an empty fitting scalp; Edit loads an existing hairstyle. Hair, additive tables, custom icons and motion have not been tested in game and may not work correctly.</p>
                <p>Edit lists every hairstyle in the character's game table. One marked "not offered by the barber" is in the game but hidden from its barber; a mod built from it is offered, with a borrowed icon. A hairstyle made of several meshes is listed as unavailable, and one whose mesh the game does not ship is left out. If the table cannot be read, the setup window names the file and the hairstyle at fault. Retry loading choices asks the archive catalogue again.</p>
                <p>In Create, enable Choose donor material &amp; textures... to pick which donor supplies the material, textures and strand strips, and Keep donor scalp cap to keep the donor's fitted scalp base as a rigid layer. Use Draw hair to add locks by hand. To use a mesh you made elsewhere, open Setup and choose Import custom hair mesh... for GLB, FBX or OBJ.</p>
                <p>Draw hair works in both Create and Edit hairstyles and offers Freehand, Straight, Arc and Circle. Use Stroke smoothing, Bend, Follow scalp, Move reach, Target section and Strand card to control the shape and UV strip; Ctrl temporarily draws away from the scalp while collision stays active. In Appearance, Apply hair color updates both the preview and exported DDS textures, and Selected strand card changes the UV strip of selected drawn locks.</p>
                <p>After <b>Prepare existing hair sections</b>, motion can play when some sections have no guides. Those sections follow the head; set their roots to make them swing.</p>
                <p>One PAC material part holds at most 65,535 vertices, and the Hair panel shows how many the part uses. Dense hair uses fewer card sections per lock as it nears the limit, short drawn locks take fewer guide points, and hair that cannot fit is refused with the reason.</p>
                <p>The Import custom hair mesh... button converts the hairstyle only when you apply the import, in one Undo step; cancelling leaves Hair Tools as it was. Converted hair keeps Hair color and texture editing in the Hair panel, and Reference pieces shows or hides the character bust while you fit the imported hair to the head.</p>
                <p>Drawn, generated and imported hair is exported as static hair, because CDMW does not author cloth guides for new hair. Original donor hair keeps the donor's physics unless you paint it Static.</p>
                <p>The Apply edited DDS... button accepts a PNG, JPG, WEBP, BMP or DDS file and converts it to the original texture's size, format and mip count. The Apply hair color button recolours the texture; in game the barber's dye colours are applied on top of it.</p>
                <p>After Finish Edit Mesh, Build Mod offers Add New Barber Hairstyle (DMM Additive), Replace Existing Hairstyle (DMM Loose Mod) and Add New Barber Hairstyle (Full Tables Archive). You can also customize the asset stem, pick a PNG, JPG, WEBP, BMP or DDS barber icon, and enable Send directly to DMM.</p>
                <p>DMM shows an Add New Barber Hairstyle (DMM Additive) mod as two entries, the hairstyle and its item registrations; enable both in DMM 4.4.0 or newer. Two mods that add a hairstyle for the same character can use the same barber slot. How the game handles that is not checked yet, so Build Mod warns when it finds one.</p>
                <p>A hairstyle that Add New Barber Hairstyle cannot copy, such as one another DMM mod adds or one without a hair physics file, is reported in the Hair panel when it opens. Replace Existing Hairstyle can still export it.</p>
                <h4>Tattoos (Experimental)</h4>
                <p>Tattoos places your own pictures on the skin of Kliff, Damiane or Oongka. Choose Tattoos (Experimental) at the top of the Mesh Editor and pick a body or a face. The tool opens in the Tattoos tab, below the Parts list. Tattoo mods have not been tested in game.</p>
                <ol>
                  <li>Choose Add Design... and pick a PNG or DDS. A see-through background works best. For a drawing on white paper, tick White is see-through.</li>
                  <li>Choose Place on Body and click the skin. Drag moves the tattoo, Ctrl+Drag resizes it and Shift+Drag turns it.</li>
                  <li>Mirror repeats it on the other arm or leg. Wrap around the limb lays it around like a sleeve, and Fit Once Around makes its two ends meet.</li>
                  <li>Choose Hide Arms to reach the ribs and hips behind the arms. Only the view changes; the tattoos on the arms stay.</li>
                  <li>Choose Build Tattoo Mod... and pick the game tattoo your design replaces. Turn the mod on in your mod manager, then choose that tattoo at the barber.</li>
                </ol>
                <p>The game keeps neck, torso, hands and feet in one shared tattoo texture. CDMW draws your design into every area it touches, so it continues across the seams. Hands and neck have fewer pixels there, so fine lines look softer.</p>
                <p>A design stays on the part of the body it lies on, even when it is much larger, so a tattoo on a forearm leaves the hip behind it clear. Untick Stay on this body part to cover all skin within its reach.</p>
                <p>Colour, strength, place and size are set at the barber. Everyone who wears the replaced tattoo gets your design, and some tattoos are shared by men and women. CDMW keeps the tattoos of each body for the next time you open it; Save Tattoo Project... keeps them in a file of your own.</p>
                <p>While Tattoos is on, the body is shown the same way round as in the game, so writing reads as it will there. An AI app (experimental) can draw a design for you or bring in a photo, a scan or a finished tattoo; see <a href="topic:ai_connections">AI Connections (MCP)</a>.</p>
                <h4>Rig &amp; Weights</h4>
                <p>Choose the Rig &amp; Weights tool to inspect and repair skin weights on an Exact PAC, or on parts brought in by Import Replacement. It needs the model's skeleton, which Browse Archives attaches automatically.</p>
                <ol>
                  <li>Choose the Active bone; Search bones finds it by name, and Pick bones in viewport lets you click a bone point instead. Weight colours shows its influence from blue (0%) to gold (100%).</li>
                  <li>Select vertices, then use Weight + or Weight - with the Weight step, Normalize Weights, or Transfer from Original.</li>
                  <li>To make a rigid piece such as a horn follow one bone, select the piece, choose that bone and raise its weight with Weight + until it reaches 100%.</li>
                </ol>
                <p>The bone list follows the skeleton and starts on Editable (In PAC Palette): the bones this file stores weights for, the only ones that can be weighted. All .pab Bones adds the rest, each with the reason it cannot be weighted, and Weighted Only shows the bones that move this mesh. For a worn set, a bone is editable when any piece stores it.</p>
                <p><b>Check and fix weights</b></p>
                <ul>
                  <li><b>Check weights</b> selects every Zero-Weight, Unnormalized, Over-Cap or Cloth 4-Slot vertex in one click.</li>
                  <li><b>Vertex weights</b> lists each selected vertex with its limit of 6 bones (4 on cloth). Type a weight to set it; the vertex's other bones share the rest.</li>
                  <li><b>Paint weights</b> has the brushes Add weight, Subtract weight, Set weight and Smooth weights: choose one and drag over the model. Each stroke is one Undo step. Auto-Normalize keeps the active bone's value and shares the rest, and L &harr; R symmetry paints the mirrored side too.</li>
                  <li><b>Smooth Selected</b>, <b>Set / Flood</b>, <b>Prune Tiny</b>, <b>Mirror L &rarr; R</b> and <b>Mirror R &rarr; L</b> clean up the selected vertices. For a mirror, select the receiving side.</li>
                  <li><b>Transfer from Reference</b> copies weights from the nearest surface of another open Part, chosen in Reference Part. <b>Donor PAC from Game Archives...</b> and <b>Donor PAC File...</b> do the same from a PAC made for the same skeleton. Bones are matched by name, and bones this file's palette lacks are dropped.</li>
                  <li><b>Paint Weights in Blender (Experimental)...</b> opens the mesh in Blender in Weight Paint on the active bone. Return it with Review and Apply in Blender Bridge; the palette and 6 / 4-bone checks run again then.</li>
                </ul>
                <p><b>Test the weights in a pose</b></p>
                <ul>
                  <li><b>Pose preview</b> bends the mesh so you can check the weights. Use Turn X, Turn Y and Turn Z on the active bone, or a Test poses button (the same poses Blender Bridge uses, here as built-in turns). Reset bone and Reset all poses undo it.</li>
                  <li><b>Load .paa clip...</b> plays an extracted animation, and <b>From Game Archives...</b> picks one from the loaded game archives. Use Play, Pause and Scrub; Clear clip removes it.</li>
                  <li><b>Pose-test in Rig</b>, in Morph &amp; Refit's Cross-Body Port options, opens this page with Pose preview on.</li>
                </ul>
                <p>A game vertex holds six bones, or four on cloth. Frame bone and Frame influence move the camera only.</p>
                <div class="doc-callout doc-warning"><b>Preview only:</b> a pose is shown on screen and is never saved. Finish, exports, drafts and Blender Bridge keep the bind pose. It is CDMW's own skinning, not the game's animation, so it does not show how the item deforms in game. A transfer is refused when the selection is far from its donor, and a donor must use this mesh's skeleton. Pose preview shows one file at a time: for a worn set, open one piece.</div>
                <h4>Morph &amp; Refit</h4>
                <p>For an existing item, start with Open in Mesh Editor. Load or assign the body driver, load the garments, select their parts and bind them. Inspect the fit at cuffs, underarms, belts and thin trim. Reset discards a preview; Bake keeps it. Refit changes geometry, not the skeleton or animation.</p>
                <p>Bake is the last step in Morph &amp; Refit, not the export. After Bake, the panel names the next steps: choose Finish Edit Mesh at the top right, then Build Mod on the page that opens. With Free Edit output, Finish saves the package instead.</p>
                <p>Fit all enabled garments starts fresh setups at 100% Tightness and retains explicit Part and mesh-island choices. Cloth layers stay separate; recognized solid accessories and attached bows keep their shape. Use Rigid component for unrecognized hard details. Material names alone do not determine stiffness. Excluded surfaces do not affect fitting. Reset discards the preview; Bake keeps it.</p>
                <p>For garments loaded from the game archive, Fit also uses the body they were made for, found from their skeleton. It moves that body onto the current one and carries the difference to every layer together, so loose drapes, layer order and rigid pieces are kept. The panel names the body it used. Turn off Use the authored body to fit to the current body only. While the authored body is used, Tightness does not change how closely cloth follows the body.</p>
                <p>Many outfits leave room for clothing worn underneath. Pull to skin closes that share of the outfit's own gap to the body, down to Clearance, while the authored body is used. Layers on top move in with it, and cloth hanging well clear of the body keeps its drape. At 0%, the default, the outfit stays as made.</p>
                <p>When Fit cannot use the authored body, a line under Fit all enabled garments says why, and that Fit used only the current body.</p>
                <p>That Fit also gives cloth near the skin the current body's skin weights, so it moves with this body instead of the one it was made for. Cloth made to hang free of the skin, such as a cape beside the arm, keeps its own weights, and each rigid or small closed piece takes one set so it does not bend. Parts whose game file cannot store new weights keep their own, and Fit says which. Turn off Take weights from the body to keep the outfit's weights.</p>
                <p>At full Tightness, waistcloth follows the body's changing contour and flexible belts fit over the cloth. Set daggers and other hard pieces to Rigid component so they follow their fitted support without bending.</p>
                <p>Turned rims keep their original width while the cloth fits against the body and other layers. Matching material seams stay joined. Check all sides before Bake; conflicting pins can prevent a safe fit.</p>
                <p>Refitting preserves smooth shading across texture and material seams without rounding intentional hard edges. It does not add polygons: coarse outlines and authored folds can remain angular. Incompatible shapes may still need manual mesh edits.</p>
                <p>Small caps can stay attached to a larger rigid accessory in the same Part when their island settings match. Different settings, body regions or protection masks keep islands independent.</p>
                <p>Large fits and body-slider changes can take up to 90 seconds. Inspect cuffs, underarms, belts and thin trim before baking; complex folds can still need manual adjustment. Undo a poor bake or reload the original meshes before fitting again.</p>
                <p>When fitting and removing parts, a reliable sequence is fit, inspect, Bake, Finish Edit Mesh, then Start next edit pass. Exclude unwanted parts in that next pass and build the mod. Unsupported topology remains unsupported after reopening. Body and garment outputs retain their separate original archive paths.</p>
                <h4>Finish Edit Mesh</h4>
                <p>Finish accepts one validated revision into CDMW. It does not write a mod folder or install an overlay. For a mesh opened from Browse Archives, it also saves a draft you can continue after restarting CDMW. Build Mod can reuse that validation until another edit changes the revision. Free Edit uses its own export package route.</p>
                <p>Resume current edit continues the accepted working session with the original source as reference. Start next edit pass rebuilds the accepted game bytes as a new baseline. Add to Browse Archives adds the result to <b>Browse Archives &gt; Actions &gt; Edited Results...</b> for the current app session; those entries do not survive restarting CDMW.</p>
                <h4>Several meshes at once</h4>
                <p>Open another mesh while an edit is unfinished to open a new tab. Each tab keeps its own edit, selection, view and history. <b>Finish</b> and <b>Discard</b> act on the visible tab. Closing a tab or quitting CDMW asks about each unfinished edit.</p>
                <p>Up to four tabs keep their 3D view open. Extra views reopen with their edits when selected. If a step times out, only that tab's session reopens.</p>
                <h4>Editing textures</h4>
                <p>Click <b>Textures</b> to open the list beside the 3D view. It starts closed and remembers your choice. Expand a part for texture thumbnails, roles, game paths and states. When several files are open, each file heads its group. Hover a part or texture to highlight that part without selecting it.</p>
                <p>Double-click a texture to open or replace the one in the <b>Texture Editor</b> panel below the list. Tools and their options sit in two columns above Selection, Layers, Adjustments and History. The texture fits the canvas, and the panel follows the Mesh Editor's text size and Settings.</p>
                <p>Both panels dock on either side, float, resize and remember their positions. Hiding the list widens the open editor to about half the Mesh Editor. <b>Textures</b> brings the list back at its previous width. <b>Close Editor</b> closes the editor panel and keeps the edits.</p>
                <p>Strokes and adjustments show on the model on release, including material layers, details and masks. <b>Not one file</b> opens the source of a combined colour or asks you to pick one. The editor marks textures it cannot show live.</p>
                <p>Before painting, point at the warning by the filename to see which parts share the texture. The status line shows whether edits are kept and reports other game files CDMW finds in the background, as with <b>Find References</b>.</p>
                <p>To paint one piece, select its faces on the model, or its part in the Parts list. Then open the Selection section in the Texture Editor panel and choose <b>Select From Mesh Selection</b>. The pixels those faces cover become the selection, combined with it by the section's Mode. It is one Undo step. Selected faces that do not use the open texture are left out, and detail textures are refused.</p>
                <p>UVs outside 0-1 wrap, as the model repeats the texture, although the UV page shows only 0-1. When mirrored or overlapping UVs put other faces on the same pixels, the panel says so, because painting changes those faces too. Grow the selection by a pixel or two to cover texture seams.</p>
                <p>Mesh and texture edits share one history. <b>Undo</b> and <b>Redo</b> and their keys work on both, including from the Texture Editor panel. The model updates at once, and <b>Action History</b> names the changed texture.</p>
                <p><b>Finish</b> creates a draft that keeps the texture edits. When you continue it after restarting CDMW, the edits appear on the model again. Before a draft exists, the status says the edits are not kept yet and closing the mesh asks first.</p>
                <p><b>Build Mod</b> can build from texture edits alone. It writes each changed texture to its game path in the same mod, in the original format, size and mip levels. Unchanged textures are skipped. Each edited texture's line says <b>writes</b>, <b>left out</b> or <b>blocked</b>, with the reason and any other game files the edit affects.</p>
                <p>A texture is left out if no part in the mod uses it, including when its parts were deleted, <b>Include</b> is off or only the excluded fitted body uses it. A blocked texture stops the build. Mesh Editor texture edits have not been checked in game.</p>
                <h4>3D PBR Paint (experimental)</h4>
                <p>Paint colour, roughness, metalness, normal, height, emissive and opacity straight onto the model, in layers that stay editable. Open the <b>Paint</b> tab in the right panel, choose the part and a mode, then choose <b>Start 3D Paint</b>. The left mouse button paints and the right button orbits.</p>
                <ul>
                  <li><b>Full PBR (Bake Layers)</b> paints the part's colour, material and normal maps. The mask modes paint one channel of a Detail, Dye, Cutout Alpha or EyeCover mask and leave its other channels as they were.</li>
                  <li><b>Layers &amp; Smart Masks</b> adds paint and fill layers. <b>Bake Mesh Maps</b> bakes ambient occlusion, curvature, world normals and positions, which <b>+ Edge Wear</b>, <b>+ Cavity Grime</b> and <b>+ Top Dust</b> use as masks.</li>
                  <li><b>Height to Normal</b> turns painted height into normal detail, green down as the game reads it. Texels you have not painted keep the part's own normals.</li>
                  <li><b>Pen pressure</b> lets a tablet pen's pressure shape each stamp. A mouse always paints at full pressure.</li>
                  <li><b>Load PNG...</b> under Decal / Stencil loads an image to stamp. A decal paints its colours; a stencil uses it as a mask. It lands only on front faces the camera sees.</li>
                </ul>
                <p>Overlapping or mirrored UVs put several surfaces on the same texels, so a stroke there paints all of them. The panel warns before the first stroke. <b>Show UV Overlap</b> marks those texels on the model and <b>Overlap in 2D Canvas</b> marks them on the UV canvas. CDMW also says which other game files use the textures you paint.</p>
                <p><b>Apply to Mesh</b> puts the result on the model, in one Undo step, and <b>Apply &amp; Build DMM Mod...</b> goes on to Build Mod. A layered Full PBR part is written as a Plain PBR material with its own textures.</p>
                <p>The layers are kept as you paint. <b>Finish</b> keeps them in the draft; the Texture Editor panel says when they are not kept yet, and closing asks first. Continue the draft and start 3D PBR Paint on the same part to get the layers back. The baked mesh maps are a local cache in the draft: they are not part of the draft's portable content and are baked again when missing. <b>Reset Paint</b> discards the part's kept layers. After a texture of a Full PBR part is replaced, the layers come back with a warning; on a mask that changed in another way since they were painted, they are not put back.</p>
                <p>3D PBR Paint has been checked only in CDMW. Plain PBR materials and painted Cutout Alpha and EyeCover masks have not been checked in game.</p>
                <h4>Material colours</h4>
                <p>Most armour takes its colour from tints in its material file, which its colour mask applies, not from a base colour texture. Painting a texture does not change those parts; Material colours does.</p>
                <ul>
                  <li>Select parts that share one material, then expand <b>Material colours</b> in the Inspector.</li>
                  <li>Pick a new colour for a row such as <b>Tint (red mask)</b>, then choose <b>Apply colours</b>. Every part that uses the material changes with it.</li>
                  <li>Each colour keeps its strength (alpha). Only colours the material already has are listed; none is added.</li>
                  <li><b>Restore original colours</b>, <b>Original</b> or <b>Undo</b> bring the source colours back. <b>Build Mod</b> writes the colours into the mod's material file.</li>
                </ul>
                <p>Imported materials and materials that Shader experiments rewrite with their own rows cannot use these colours. The preview approximates the game's colour mask; new colours have not been checked in game.</p>
                <h4>Saved drafts and built mods</h4>
                <p>A mesh opened from Browse Archives saves a draft each time you choose Finish Edit Mesh, so you can close CDMW and continue later. Changes still open in the editor are kept beside the draft until you finish or discard them; if CDMW closes first, the editor continues from them the next time you open the draft. Build Mod also keeps the editing state with the mod.</p>
                <p>On the next start after an unexpected close, CDMW lists the drafts it saved while you were editing and offers to open <b>Drafts &amp; Mods</b> on those drafts.</p>
                <ul>
                  <li>Open Drafts &amp; Mods from the tool list. Continue Earlier Work..., in Mesh Editor or on a mesh's right-click menu in Browse Archives, opens it as well.</li>
                  <li>Each row shows when it was saved, its name, the game file, whether it is a draft or a built mod, its edit pass, and whether it matches the current game files.</li>
                  <li>A build that changes several game files shows the first in the Game file column with the number of others; its tooltip and Details list every file. The column keeps each file name whole and shortens the folders in front of it.</li>
                  <li>Select a row and choose Continue Editing. CDMW selects the game file in Browse Archives, then restores removed parts, the Morph &amp; Refit setup and the fitted shape.</li>
                  <li>Choose Name Draft... in Mesh Editor to name the open draft and choose its project. In Drafts &amp; Mods, change a name, project or your notes under Details, then choose Save Changes.</li>
                  <li>Choose New Project... to group related work, then Move to Project... to put the selected drafts and mods in it. Deleting a project keeps its drafts and mods.</li>
                  <li>Choose Duplicate... to copy a draft and try a variation without changing the original.</li>
                  <li>Choose Delete... to remove a draft. For a built mod, Remove from List... keeps the mod folder; use Open Folder to delete its files yourself.</li>
                  <li>Choose Add Mod Folder... for a mod built by an earlier version or by someone else, including custom non-vanilla loose meshes (shown as Custom file (not in vanilla game)). Continue Editing opens its finished mesh as a new edit pass, with local or game materials, skeleton and textures.</li>
                  <li><b>Add Mod Folder...</b> also opens mods with only pac_xml material files. For a large extracted folder, use the model picker's name and shader filters.</li>
                  <li>Select two or more built mods that change different game files, such as two pieces of one armour, and choose Combine into One Mod... to write them into one new mod. CDMW first lists every file the new mod will hold and whether it becomes a loose mod or a DMM archive group; when two builds change the same game file, it names the file and both builds and writes nothing. Give a title and a new or empty folder outside the game folder, then choose Combine. The selected mods are kept as they are and the new mod is listed beside them. Cancel stops at any point and leaves no folder behind.</li>
                  <li>Create New Item lists each .cdmw item package it writes, with the settings it was written from. Select the package and choose Continue Editing to open it in Create New Item.</li>
                  <li>Choose Add Item Package... for a .cdmw written by an earlier version or by someone else. Continue Editing then rebuilds its settings from the package. Packages made by other tools, such as prefab or texture packages, are listed but cannot be continued.</li>
                  <li>For an item package, Remove from List... keeps the .cdmw file and removes only its saved settings.</li>
                </ul>
                <p>Combined mods have not been checked in game.</p>
                <p>Opening a game file that already has drafts asks first, before anything loads. Choose Resume for the newest draft, Start Fresh to edit the game file, or Choose a Draft... to pick another. Your drafts are kept either way.</p>
                <p>If the game has changed the file since the work was saved, CDMW asks before continuing from its saved copy of the earlier file. A recovered older save may not include the newest edit.</p>
                <p>A draft keeps its Undo history after CDMW closes, up to 64 steps and 256 MiB a draft; the unfinished edits kept for a crash count toward the 256 MiB, up to half of it, and never push out the three newest steps. Texture and material files that drafts share do not count. Undo goes back through the edits you finished, and Redo forward again. Edits that were not finished come back in the editor as one step, Recovered edits. A mesh opened from disk has no draft and keeps its history only while it is open.</p>
                <h4>Export Mesh File</h4>
                <p>Open Output and choose Export…. Select GLB (.glb), FBX (.fbx) or OBJ (.obj), then choose a filename. GLB is listed first for rigged editing; OBJ has no armature or weights. Export saves the current edits and their CDMW companion files without finishing the edit. Keep the files together. To return an edited file with its companion, choose Open Package in CDMW... and select its folder. Separate .gltf export is not available.</p>
                <p>For external editing, keep the exported GLB, FBX or OBJ with its CDMW companions. Exact return needs stable vertex and joint identity; topology-changing modifiers can invalidate it. In Blender, preserve _CDMW_VERTEX_ID attributes for GLB or the CDMW_VERTEX_ID UV layer for FBX, export the intended meshes and armature, and include all bone influences. Blender round trip, at the end of this topic, lists the Blender steps and export settings.</p>
                <h4>Export PAC As…</h4>
                <p>After Finish Edit Mesh, choose Export PAC As… to save just the PAC under a new name or path. The full destination is remembered; existing exports are overwritten. No mod folder or report is created.</p>
                <p>If the edit needs companion files or multiple meshes, use Build Mod. The original source cannot be overwritten. Renaming the PAC does not change references in other game files.</p>
                <h4>Build Mod</h4>
                <p>Build Mod writes loose packages for DMM (Definitive Mod Manager). Other mod managers are not supported after the October 2026 DLC update.</p>
                <p>Build Mod includes required generated companions. A single mesh file may be unavailable when those companions cannot travel with it. Existing output folders and ZIPs are not overwritten. After an uncertain outcome, inspect the final output before retrying with a new destination.</p>
                <p>If a PAC reshape disappears as the camera moves away, tick Apply shape edits to all LODs (experimental) in Build Mod or choose the all-LODs file type in Export PAC As. This option keeps the reduced meshes and their bindings. It requires the original edit with unchanged topology. Check seams and shading in game.</p>
                <p>CDMW versions before 0.12.0-alpha.6 kept only scattered triangles at the lower LODs, so meshes built with them fall apart in the distance. Mesh Editor says so when you open such a PAC. Finish Edit Mesh, also without other changes, then use Build Mod or Export PAC As: the broken LODs are rebuilt from the full model. The file becomes larger. Turn off Rebuild broken LODs from the full model in Build Mod to keep them. LODs from the game or from another tool are never changed by this.</p>
                <p>After a Fit, Build Mod leaves out the body the outfit was fitted to, also in a later edit pass, so the mod changes only the outfit and other body mods keep working. To also ship changes you made to the body, turn on Include the body in the Build Mod window.</p>
                <p>Keep layers underneath (experimental) in the Build Mod window stops an edited garment cutting the layers you tick, such as Lowerbody for pants under a shortened coat, or Nude for skin a trimmed garment now leaves bare. Whole-part hiding is unchanged, so other equipment can still hide those layers. The mod ships partshrinkdesc.xml, so it conflicts with other mods that ship that file. Test in game; the preview does not show it.</p>
                <p>If none of the selected layers are cut by the garment, the build leaves out custom shrink rules and lists the layers the garment does cut.</p>
                <p>To verify an export, reopen the actual completed output with its dependencies and compare a known edit. Opening the original archive entry or resuming the live editor does not read back the exported bytes. Preview appearance and package validation remain separate from in-game testing.</p>
                <ul>
                  <li>Export PAC As… writes only the finished PAC to the chosen path.</li>
                  <li>DMM Archive Group writes the mesh as an archive group in a package folder that DMM serves by path; nothing is installed into the game. Hairstyles are always built this way, with their barber choice.</li>
                </ul>
                <p>Use Textures for texture editing; Hair Appearance also has a dedicated DDS editing handoff. Use Create New Item for a new equipment identity and Motion &amp; Combat for equipment placement.</p>
                <p>Mesh Editor follows the selected interface language. Tool availability still depends on the source format, selected LOD and output route.</p>
                <h4>Keyboard shortcuts</h4>
                <p>Click the viewport first so the editor receives keys. Shortcuts wait while you type in a text field, and a key does nothing where its button is unavailable.</p>
                <ul>
                  <li>Tools: Q Select, G Move, R Rotate, S Scale, Shift+G Grab, Shift+S Smooth, I Inflate, P Pinch, Shift+W Bend.</li>
                  <li>Selection: 1, 2 and 3 choose Vertex, Edge and Face. B chooses Rectangle and C chooses Brush. A selects all, Alt+A clears, Ctrl+I inverts and L selects linked elements. Ctrl with numpad plus or minus grows or shrinks the selection. Shift+Z switches between Visible and X-Ray.</li>
                  <li>Hold Shift while selecting to add; a Shift-click toggles one element. Hold Ctrl to subtract. The Operation setting stays as it is.</li>
                  <li>View: F or numpad period frames the selection and Home fits the mesh. Numpad 1, 3 and 7 show the front, right and top; add Ctrl for the back, left and bottom.</li>
                  <li>History: Ctrl+Z undoes; Ctrl+Shift+Z or Ctrl+Y redoes. Delete removes the selection, or the selected hair in Hair Tools.</li>
                  <li>Escape cancels a gesture, then closes an open menu, then returns to Orbit.</li>
                </ul>
                <p>To change a key, choose Keyboard Shortcuts... in the View menu or in Hair Tools. Click a shortcut and press the new keys; Escape cancels and Backspace removes it. A key already in use moves to the new command. Reset All restores the defaults. Pages, the other selection shapes, Operation choices and hair tools start without keys. Changes are kept for later sessions.</p>
                <h4>Blender round trip</h4>
                <p>These steps bring a game mesh that you moved, sculpted or reshaped in Blender back into the same game file, as long as each Part keeps the same vertices.</p>
                <ol>
                  <li>Open the game file in Mesh Editor. Open Output, choose Export… and choose GLB (.glb). Save it in a new, empty folder.</li>
                  <li>Keep the exported GLB and its .meta.json companion together in that folder, and do not rename them.</li>
                  <li>In Blender, choose File &gt; Import &gt; glTF 2.0 and open the GLB.</li>
                  <li>Reshape the mesh by moving, rotating, scaling or sculpting its vertices. Do not add or delete vertices, and do not apply Subdivision, Decimate, Remesh or other modifiers that change the topology.</li>
                  <li>Select the model meshes and the armature. Leave out the shapes that only display the bones.</li>
                  <li>Choose File &gt; Export &gt; glTF 2.0. Under Limit to, tick Selected Objects. Under Data &gt; Mesh, tick Attributes and set Use Vertex Color to Active. Tick Include All Bone Influences and keep +Y Up on.</li>
                  <li>Save over the exported GLB, with the same name in the same folder.</li>
                  <li>In CDMW, open Output, choose Open Package in CDMW... and select the folder. Check the result, then choose Finish Edit Mesh and Build Mod.</li>
                </ol>
                <p>If CDMW refuses the file, the message names the Part whose vertices no longer match. Undo the topology change in Blender, or export again and repeat the edit. Bring a mesh back in the format you exported: GLB as GLB, FBX as FBX. For FBX, keep the CDMW_VERTEX_ID UV layer. Blender can split shared vertices on flat areas; CDMW joins them again when the GLB comes back.</p>
                <p>To add or remove geometry, or to use a different model, use Import Replacement... instead, as in the second example below.</p>
                <h4>Worked examples</h4>
                <p><b>Leave a cape out of an outfit</b></p>
                <ol>
                  <li>In Browse Archives, find the outfit's PAC and choose Open in Mesh Editor.</li>
                  <li>Turn on Part colors in the ⋯ menu above the Parts list to see which Part is the cape.</li>
                  <li>Untick Mod or Include for that Part. Hiding it with View only hides it in the viewport.</li>
                  <li>Check Output Preview. The cape should be gone.</li>
                  <li>Choose Finish Edit Mesh, then Build Mod.</li>
                  <li>In DMM, enable the mod and mount it, then check the outfit in game.</li>
                </ol>
                <p>If you cannot untick the Part, hover it to see why; a lower LOD that CDMW cannot map blocks leaving a Part out.</p>
                <p><b>Put your own model in place of a game mesh</b></p>
                <ol>
                  <li>Open the game file you want to replace in Mesh Editor.</li>
                  <li>For a model that bends with the body, open the Output menu at the top and choose Export Rig GLB.... In Blender, import that GLB, fit your model to it and weight your model to its armature. Do not move, rotate or rescale the bones.</li>
                  <li>Export your model from Blender as GLB, with the armature.</li>
                  <li>In Mesh Editor, choose Import Replacement... and select your file. Map every imported part to a game Part.</li>
                  <li>Choose Keep Original Materials for the game's look, or Imported Materials &amp; Textures for your own. With your own, raise Roughness if the surface shines like a mirror.</li>
                  <li>Under Weights, choose Keep Imported Weights if you weighted your model to the exported rig. Otherwise choose Transfer from Original.</li>
                  <li>Choose Apply Replacement. Check rigid pieces in Rig &amp; Weights, then check Output Preview.</li>
                  <li>Choose Finish Edit Mesh, then Build Mod, and test the mod in game.</li>
                </ol>
                <p>The import keeps the size and position it was exported with; Fit to Original moves it onto the game mesh, and Reset Placement undoes that.</p>
                """,
            },
            {
                "id": "mesh_armor_mashup",
                "title": "Armor mashup tutorial",
                "summary": "Put a rigid shoulder plate from one armor on another, from export to in-game test (experimental).",
                "keywords": "armor mashup tutorial step by step beginner kitbash shoulder pauldron donor base combine parts new part add replace blender glb export rigid weights dmm test clipping textures rig cloth",
                "html": """
                <p>This walkthrough puts a rigid shoulder plate from one armor on another armor. The base armor keeps all its parts, and the shoulder keeps its own look. The armor the shoulder comes from is the donor. The names Base and Donor stand for any two armors you choose.</p>
                <div class="doc-callout doc-warning"><b>Experimental:</b> The New part route used here has not been tested in game. The preview in CDMW does not prove how the armor looks, moves or takes dye in game. These steps were checked with CDMW 0.12.0-alpha.17, Blender 5.1.1 and test models, not with real game armor. Test the mod before you share it.</div>
                <h4>Before you start</h4>
                <ul>
                  <li>CDMW 0.12.0-alpha.17 or later, with your game folder set and the archives loaded.</li>
                  <li>Blender. These steps were checked with version 5.1.1.</li>
                  <li>DMM (Definitive Mod Manager) to load the mod.</li>
                  <li>Two armors that the same character wears, so both use the same skeleton.</li>
                  <li>A rigid donor piece, such as a metal or leather plate. Capes, skirts and other moving cloth are not covered here.</li>
                  <li>A new, empty work folder with three folders in it, named donor, base and shoulder.</li>
                </ul>
                <h4>1. Export both armors</h4>
                <ol>
                  <li>In Browse Archives, choose Find by... &gt; Item... and find the donor armor.</li>
                  <li>Right-click the .pac file that holds the shoulder, then choose Export &gt; Export Model... to open the Export Model window.</li>
                  <li>Under Format, choose GLB, then choose Export... and select your donor folder. If a window asks about referenced files, choose Export GLB.</li>
                  <li>Do the same for the base armor's upper-body .pac file, with your base folder.</li>
                  <li>Each GLB takes the name of its .pac file. Keep each export folder whole.</li>
                  <li>If CDMW warns about a missing skeleton or missing weights, stop and choose another armor.</li>
                </ol>
                <h4>2. Fit the shoulder in Blender</h4>
                <ol>
                  <li>In Blender, choose File &gt; Import &gt; glTF 2.0 and open the donor GLB. Click the shoulder to find its object.</li>
                  <li>If the shoulder shares its object with other armor, press Tab for Edit Mode and press Alt+A to deselect everything. Point at the shoulder and press L, and repeat until the whole shoulder is selected. Press P, choose Selection, then press Tab again.</li>
                  <li>Bring in the base GLB the same way. It is only a reference to fit against.</li>
                  <li>Click the shoulder, press Tab and press A to select all of it. Use G to move, R to turn and S to scale it over the base armor, then press Tab again.</li>
                  <li>Change the fit only in Edit Mode. Do not move, rotate or scale the armature or the object, and do not pose the armature.</li>
                  <li>Keep the UV maps, materials, vertex groups and Armature modifier of the shoulder.</li>
                  <li>In the Outliner, click the shoulder object, then Ctrl+click the armature that came with the donor GLB.</li>
                  <li>Save your work as shoulder.blend in the shoulder folder.</li>
                  <li>Choose File &gt; Export &gt; glTF 2.0 and set Format to glTF Binary (.glb). Under Include, then Limit to, tick Selected Objects.</li>
                  <li>Open Data. Under Armature, keep Use Rest Position Armature ticked. Under Skinning, keep Skinning ticked and tick Include All Bone Influences. Without it, Blender keeps only four bones for each vertex.</li>
                  <li>Save as shoulder.glb in the shoulder folder.</li>
                </ol>
                <h4>3. Add the shoulder to the base armor</h4>
                <ol>
                  <li>In Browse Archives, find the base armor, right-click its upper-body .pac file and choose Open in Mesh Editor.</li>
                  <li>In the Parts list, click one rigid part near the shoulder, one whose Physics column is empty. The shoulder starts as a copy of this part and takes its bone and cloth settings.</li>
                  <li>Below the Parts list, choose Import Replacement… &gt; Selected Parts and select shoulder.glb.</li>
                  <li>At the top of the Import tab, choose New part. Every base part stays.</li>
                  <li>There is nothing to change on the Parts card: the shoulder starts as a copy of the part you clicked. If you clicked the wrong part, choose Cancel Import, click another part and import shoulder.glb again.</li>
                  <li>On the Material card, choose Game item, then the button under it. It reads Choose… or already names a material.</li>
                  <li>In the Choose Material window, find the donor item, pick the material that matches the shoulder and choose Use Material.</li>
                  <li>On the Weights card, choose Keep Imported Weights. They are the donor's own, so the plate moves as it did on the donor.</li>
                  <li>Choose Add New Part.</li>
                </ol>
                <ul>
                  <li>Game item uses the donor's first color version. If the material's tooltip says Dye limited, dyeing may not work fully. From file uses the textures in shoulder.glb instead. CDMW then makes new texture files, and the shoulder may not take dye like the original.</li>
                </ul>
                <ul>
                  <li>If Keep Imported Weights is grey, point at it to read why. When the donor uses a bone that the base armor does not have, choose Move to Parent Bones. Transfer from Original copies the base armor's weights instead, so check the poses carefully. If Transfer original cloth bindings appears, leave it off.</li>
                </ul>
                <h4>4. Check the fit and the look</h4>
                <ol>
                  <li>Do not press Fit to Original. It resizes the shoulder to the size of the part you copied and spoils your fit. If you did, choose Reset Placement.</li>
                  <li>Turn the view to the front, back, both sides and above. Choose Solid (Textured) to check the material.</li>
                  <li>For a small nudge, click the shoulder in the Parts list, choose Move (G) or Scale (S) and drag over the model. Ctrl+Z undoes it. For a larger change, adjust it in Blender and export again.</li>
                  <li>If the base armor has its own shoulder piece as a separate part, untick Include for that part.</li>
                  <li>Choose Output Preview. Check that the base parts and the shoulder are both there.</li>
                </ol>
                <h4>5. Test the weights in a pose</h4>
                <ol>
                  <li>Choose the Rig &amp; Weights tool, open Pose test and tick Pose preview.</li>
                  <li>Try the Test poses, or choose From Game Archives... and play an animation. Watch the plate while the arm is raised.</li>
                  <li>If the plate stretches or bends, click the shoulder in the Parts list. Under Active bone, choose the bone it should follow. Check that the number beside Set / Flood is 1.00, then choose Set / Flood. The whole plate now follows only that bone.</li>
                  <li>A pose only changes the view. It is not saved, and it is not the game's own movement.</li>
                </ol>
                <h4>6. Finish, build and test in DMM</h4>
                <ol>
                  <li>Choose Finish Edit Mesh at the top right. On the page that opens, choose Build Mod.</li>
                  <li>Keep DMM Loose Mesh as the mod manager and give the mod a name. Choose Browse... and pick a folder outside the game folder. If a DMM Mods button shows, you can choose it instead to use DMM's own folder.</li>
                  <li>Choose Build Mod.</li>
                  <li>In DMM, enable the mod, click Mount and start the game from DMM. If you built it in another folder, copy the mod folder into DMM's mods folder first.</li>
                  <li>Equip the base armor. Check it standing, running, attacking and climbing, in good light and from a distance.</li>
                </ol>
                <ul>
                  <li>The mod changes the base armor's model file, so everyone who wears that model gets the shoulder. It does not add a new item. Turn the mod off in DMM and mount again to get the original back.</li>
                </ul>
                <h4>Files to keep</h4>
                <table>
                  <tr><th>File</th><th>Why keep it</th></tr>
                  <tr><td>The donor folder</td><td>The untouched export, to start the Blender step again.</td></tr>
                  <tr><td>The base folder</td><td>The reference for fitting in Blender.</td></tr>
                  <tr><td>shoulder.blend</td><td>Your Blender work, for later changes.</td></tr>
                  <tr><td>shoulder.glb</td><td>What CDMW imports. Keep it until the mod is built.</td></tr>
                  <tr><td>The built mod folder</td><td>What DMM loads.</td></tr>
                </table>
                <ul>
                  <li>CDMW also saves a draft of the base armor when you finish. Open Drafts &amp; Mods to continue it later.</li>
                </ul>
                <h4>If something goes wrong</h4>
                <table>
                  <tr><th>What you see</th><th>What to do</th></tr>
                  <tr><td>New part is grey</td><td>Point at it to read why. It needs a .pac armor with its material file, opened from Browse Archives, outside Hair Tools.</td></tr>
                  <tr><td>Mixed-up or wrong textures</td><td>The part uses the copied part's look. Undo, import again and choose Game item on the Material card.</td></tr>
                  <tr><td>The shoulder is far off or the wrong size</td><td>If you pressed Fit to Original, choose Reset Placement. Otherwise fit it again in Blender, moving only its vertices in Edit Mode.</td></tr>
                  <tr><td>Weights cannot be kept</td><td>Export again with the armature selected and its bones unmoved. Check that both armors belong to the same character.</td></tr>
                  <tr><td>The plate bends or tears</td><td>In Rig &amp; Weights, click the shoulder in the Parts list, choose its bone under Active bone and use Set / Flood at 1.00.</td></tr>
                  <tr><td>Clipping in game but not in CDMW</td><td>The game's poses and cloth differ from the preview. Shift the plate slightly outward and build again.</td></tr>
                  <tr><td>Cloth swings through the plate</td><td>Cloth is moved by the game's physics, which the preview does not run. Shift the plate away from the cloth, or choose a different place for it.</td></tr>
                  <tr><td>Nothing changed in game</td><td>Check that the mod is enabled and mounted in DMM and that you wear the base armor. In Mod Management, check Conflicts for another mod of the same file.</td></tr>
                </table>
                <h4>New part, Add, Combine or Replace</h4>
                <table>
                  <tr><th>Choice</th><th>When to use it</th></tr>
                  <tr><td>New part</td><td>Keeps every base part and gives the shoulder its own material. Used above. It needs the armor's .pac_xml file and allows at most 64 parts in all. Experimental, not tested in game.</td></tr>
                  <tr><td>Combine… and then Replace</td><td>Keeps the number of parts. Select small base parts that share a texture and combine them, then import the shoulder into a freed part with Game item. Moving cloth must stay on the part you keep. Combine worked in game with one armor.</td></tr>
                  <tr><td>Add</td><td>Joins the shoulder to a base part and uses that part's material. Only for models whose UVs fit those textures, so not for another armor's plate. Not checked in game.</td></tr>
                  <tr><td>Replace</td><td>The shoulder takes a base part's place, and that part's own shape is gone. Any part you chose to replace but did not map is left out.</td></tr>
                </table>
                <h4>Related guides</h4>
                <ul>
                  <li><a href="topic:mesh_editor">Mesh Editor</a></li>
                  <li><a href="topic:blender_bridge">Blender Bridge</a></li>
                </ul>
                """,
            },
        ]

    def _build_placement_texture_sections(self) -> List[Dict[str, str]]:
        return [
            {
                "id": "placement_studio",
                "title": "Motion & Combat",
                "summary": "Move where a weapon is carried, give it other animations, change how fast moves play, read and edit a move's combat events and combos, and save one DMM mod (experimental).",
                "keywords": "motion combat placement animations weapon carry move it mirror left hand position fine-tune attach point socket draw put away timing hand-off contact armour clipping your mod save dmm edit animation keys timeline reach ik plant foot join blend blender moves speed animation speed attack speed faster slower factor action chart all charts combat timeline combo graph branch cancel window hitstop camera shake sound event inspector duplicate delete structural blend space motionblending bosses npcs oongka mocap motion capture video webcam bvh mixamo smpl rokoko onnx retarget cleanup upper body weapon grip experimental",
                "html": """
                <p><b>Motion &amp; Combat</b> (under Make; called Placement &amp; Animations before) changes where a character carries a weapon, which animations go with it, how its moves fight and play, and even creates or edits <code>.paa</code> clips, then saves everything as one mod for DMM. Choose the <b>Character</b>, <b>Weapon</b> and <b>Slot</b> at the top when carrying gear; on <b>Moves &amp; Animation</b> the top bar shows the active move and contextual <b>Undo / Redo</b> (<code>Ctrl+Z</code> / <code>Ctrl+Y</code>), with <b>Viewport / Combo Graph / Split</b> above the 3D view and playback controls below it. The right panel first asks what you want to do: <b>Carry a weapon differently</b>, <b>Change how fast moves are</b>, <b>Edit or record an animation</b> or <b>Edit a move's events</b>. Each opens its page in one of four tabs: <b>Carry &amp; Fit</b>, <b>Moves &amp; Animation</b>, <b>Your mod</b> and <b>Advanced</b>; <b>What do you want to do?</b> above the tabs, with the arrow, brings the list back. The game's files are only read.</p>
                <p><b>Move a weapon somewhere else on the body</b></p>
                <ol>
                  <li>Open <b>Carry &amp; Fit &gt; Carry</b>. <b>Where it hangs</b> shows where the weapon hangs and which hand holds it. It explains missing points, such as a female Kliff musket point added by another mod. CDMW can move only points in the game's files.</li>
                  <li>Pick a spot in <b>Move to</b>. The footer says what the move does; hover over it for every row and file it changes.</li>
                  <li>Keep <b>Mirror to the other side</b> ticked for a body that holds the weapon in the left hand, such as Damiane or a female Kliff. A new attach point then hangs the weapon on the reflected spot.</li>
                  <li>Press <b>Move it</b>. The weapon and its case move together, and nothing else that hangs from that spot moves with them.</li>
                  <li>Optional: check clipping under <b>Check the fit</b>, or try armour on <b>Carry &amp; Fit &gt; Armour</b>.</li>
                </ol>
                <p><b>Fine-tune the position or angle</b></p>
                <ul>
                  <li>Under <b>Carry &gt; Fine-tune</b>, choose in <b>Adjust</b> whether to move the item's point or the body point. A shared body point moves every item named in the note and can be saved.</li>
                  <li><b>Over the other shoulder</b> mirrors a back point without a partner in each of the body's files; <b>Hang like…</b> copies another item's point into the selected item's file; <b>On the back</b> steps one item kind across a shared back point with its files in step.</li>
                  <li>Type a <b>Position</b> or <b>Angle</b>, use <b>Nudge</b> and <b>Turn</b>, or choose <b>Move</b>, <b>Rotate</b> or <b>Tilt</b> above the view and drag the item. Right-drag or Alt+drag turns the view; switch <b>In hand</b> / <b>Put away</b> above the view and use <b>Show</b> under it for skeleton, labels and meshes.</li>
                </ul>
                <p>A manual edit to an item point shared by several slots in the same file cannot be saved. Use <b>Move it</b> for a slot-specific change. The new carry adjustments have not been checked in game.</p>
                <p><b>Replace draws &amp; fix hand-off timing</b></p>
                <ol>
                  <li>Open <b>Carry &amp; Fit &gt; Replace draws</b> to press <b>Find which draws fit</b> or <b>Use another weapon's animations…</b> before anything changes.</li>
                  <li>Open <b>Carry &amp; Fit &gt; Timing</b> and press <b>Measure</b> to scan each draw and put-away; select rows and press <b>Move selected</b> or <b>Move all to contact</b>. Near misses move only when selected.</li>
                </ol>
                <p><b>Browse moves, action charts and animations</b></p>
                <p>Open <b>Moves &amp; Animation &gt; Moves</b>. The <b>Now editing</b> bar above the sub-tabs always shows the loaded move, chart, animation index, length and any unsaved clip edits:</p>
                <ul>
                  <li><b>Playable sets</b>: pick a set and click a move to load its timeline and play it in 3D right away.</li>
                  <li><b>All charts</b>: every action chart including bosses and NPCs; Kliff's and Damiane's charts keep <b>Carry &amp; Fit</b>, while foreign rigs play skeleton-only with a one-click <b>Back to character</b> button.</li>
                  <li><b>Raw .paa clips</b>: filter any animation clip in the archives by rig, kind or name and play it directly.</li>
                </ul>
                <p><b>Change how fast moves play</b></p>
                <ol>
                  <li>Open <b>Moves &amp; Animation &gt; Set Speed</b> and set factors from 0.1x to 5x for a whole set, a move kind, <b>Moves named</b> or one move; choose <b>All listed sets</b> or <b>Start from…</b> presets for batch scaling, or open an earlier speed mod.</li>
                  <li>Keep <b>Also change linked charts</b> ticked so shared moves scale together, then press <b>Add to Your mod</b>.</li>
                </ol>
                <p><b>Sequencer timeline and Event Inspector</b></p>
                <ol>
                  <li>When <b>Moves &amp; Animation</b> is open, the full-width <b>Sequencer</b> spans the bottom of the window. Tracks are grouped into collapsible <b>Combat</b>, <b>Audio &amp; FX</b> and <b>Other Events</b> sections with a dedicated <b>Sounds</b> track, <b>Show all lanes</b> toggle, <b>Seconds / Frames</b> switch and zoom controls.</li>
                  <li>Click empty track space to seek, drag a bar's edge to retime it, drag a bar's body to slide it, double-click a sound bar to hear its Wwise audio, or click <b>+ Add at playhead</b> to insert a safe chart event or window.</li>
                  <li>The Action Chart Editor and timeline show frame tag IDs and known names. After retiming a clip, check the listed charts and blend spaces. Compare the chart end and speed windows with the final phase of clip 0 in Blend spaces. Warnings are estimates and never change other files.</li>
                  <li>Clicking any bar switches to <b>Moves &amp; Animation &gt; Event</b>, showing friendly controls (Wwise sound picker with preview, chart reference pickers, sliders/hints), <b>Only this move</b> / <b>Apply to all</b> scope, <b>Duplicate</b> / <b>Delete</b> and an expandable <b>Advanced / Raw fields</b> drawer.</li>
                  <li>In the centre view, <b>Viewport / Combo Graph / Split</b> opens the chart's nodes and local branches; external-chart and shared-set leads are counted beside the graph.</li>
                </ol>
                <p>Field meanings past stored types/offsets are not proven in game, and branches cannot be added, removed or duplicated.</p>
                <p><b>Create or capture animations (Motion Capture &amp; Animate)</b></p>
                <ol>
                  <li>Open <b>Moves &amp; Animation &gt; Animate</b>. Both the combat tracks and multi-bone keyframe tracks appear together in the bottom Sequencer. Under <b>Animation</b>, <b>Get an animation from…</b> holds every way to start one:
                    <ul>
                      <li>Choose <b>Webcam, live</b> to attach your webcam directly to the 3D character at 30 FPS so you can watch the skinned character, active weapon attach point (stowed vs. in hand), and sockets follow your motion live before recording. Calibrate your facing angle with <b>Calibrate neutral</b>, tweak live smoothing/upper-body/weapon-grip/mirror toggles, record with a countdown, scrub-trim directly on the 3D rig (<b>Set In</b> / <b>Set Out</b>), and press <b>Apply to Timeline</b>.</li>
                      <li>Choose <b>Video or webcam recording…</b> to track humanoid movement from an <code>.mp4</code>/<code>.mov</code> video (with In/Out trim) or a live webcam using CPU ONNX pose models downloaded on first use (<b>Fast / Webcam BlazePose 3D</b> or <b>High Accuracy / Video RTMW3D-L Body + Hands</b>, or browse a local <code>.onnx</code> file). Automatic capture targets standard humanoid <code>Bip01</code> skeletons and keeps lower legs in their neutral pose when only upper body is in frame; monster/boss creature rigs are refused cleanly.</li>
                      <li>Choose <b>Motion capture file…</b> to retarget <code>.bvh</code>, Mixamo/SMPL/VRM/Character Creator/Unreal/Rigify/CMU <code>.glb</code>/<code>.gltf</code>, native <code>.fbx</code> (with take selector; Blender used only when the native helper is unavailable), or <b>Motion Pack</b> (<code>.fapspack</code> / <code>.motion</code>) animations onto <code>Bip01</code>, with an editable bone-mapping table for custom rigs.</li>
                      <li>Press <b>Edit in Blender</b> for Blender Bridge glTF 2.0 round-tripping. The menu also starts from the animation playing now, the pose on screen, nothing, a Blender file or another rig's <code>.paa</code>. <b>Export…</b> writes a <code>.glb</code> for Blender or a Motion Pack.</li>
                    </ul>
                  </li>
                  <li>Under <b>Tune Motion</b>, live-adjust <b>Mocap Cleanup</b> filters (<b>Smoothing</b>, <b>Lock in place</b>, <b>Upper body only</b> over game legs, <b>Keep weapon grip</b> to preserve sword/finger grip, <b>Lock feet to floor</b> IK, <b>Fit contacts &amp; clearance</b>, <b>Anatomical joint limits</b>, and <b>Loop blend</b>) plus <b>Speed</b>, trimming, hold, distance, yaw and L↔R mirror. When clip length differs from the open chart move, the banner above the timeline offers <b>Update move end time</b> or <b>Scale events &amp; windows</b>.</li>
                  <li>Open the collapsed <b>Advanced / Manual Editing</b> drawer only when you want raw clip browsing, manual 3D bone Rotate/Move gizmo keys, Pose Copy/Paste/Mirror, Reach/Plant IK (with <b>Body follow</b> and <b>Joint limits</b>), <b>Borrow body parts</b>, <b>Join another animation</b>, or additive <code>B_face_com</code> <b>Facial expressions</b>.</li>
                  <li>Captured/imported clips default to <b>This move only (custom .paa — experimental)</b> when a chart move is open (or <b>Replace original .paa everywhere</b>), then press <b>Add to Your mod</b> or <b>Export .paa…</b>. Single-camera tracking can show depth wobble on spins/occlusions and new/captured clips remain preview-only until verified in game.</li>
                </ol>
                <p><b>Blend spaces, Advanced, and Your mod</b></p>
                <ol>
                  <li><b>Advanced</b> (rig and charts) holds <b>Attach points</b>, <b>Driven bones</b>, <b>Rig behaviour</b>, <b>Action charts</b>, <b>File changes</b> and <b>Blend spaces</b>.</li>
                  <li>Open <b>Your mod</b> to review every carry, clip, chart, speed and blend change in plain words, untick or <b>Remove</b> items, and press <b>Save as DMM mod</b>. Mount in DMM and check the generated README checklist in game.</li>
                </ol>
                <div class="doc-callout doc-warning"><b>Experimental:</b> edited and new <code>.paa</code> animations, per-move custom clip pointers, Reach, Plant, joins, bone gizmo poses, combat event/window/value/structural/blend edits, carry edits and mods saved from <b>Your mod</b> have not been tested in game unless verified through Live Edit. Chart speed windows and chart speed rate worked in game via Crimson Live Edit. Previews in CDMW never prove in-game behaviour; test mods in game.</div>
                """,
            },
            {
                "id": "speed_prefabs",
                "title": "Speed & Prefabs (moved)",
                "summary": "Animation speed now lives in Motion & Combat, and speed game tables are edited through Browse Archives.",
                "keywords": "speed tuning animation speed attack speed faster slower factor action chart prefab inspector camera wind cloud ai movement pushed objects game tables experimental",
                "html": """
                <p><b>Speed &amp; Prefabs</b> is no tab of its own any more:</p>
                <ul>
                  <li><b>Animation speed</b> moved to <b>Moves &amp; Animation &gt; Set Speed</b> in <a href="topic:placement_studio">Motion &amp; Combat</a>.</li>
                  <li><b>Game tables</b> (AI movement speeds and pushed objects) can be edited via <b>Edit Game Table Values...</b> in <a href="topic:archive_browser">Browse Archives</a>.</li>
                  <li>For individual <code>.prefab</code> files, right-click a <code>.prefab</code> in <a href="topic:archive_browser">Browse Archives</a> and choose <b>Open Prefab Inspector (Quick Dialog)...</b>.</li>
                </ul>
                <p>The steps for each page are in its new section. AI apps still reach Speed &amp; Prefabs through the experimental speed tools.</p>
                """,
            },
            {
                "id": "audio_studio",
                "title": "Audio & Voiceover",
                "summary": "Hear and replace voice lines and sounds, change volumes, and export it all as one DMM mod (experimental).",
                "keywords": "audio voiceover voice lines wwise wem bnk hirc events banks bus mixer init volume busvolume pasound names subtitles paloc speaker script csv wav export audition waveform batch replace wwiseconsole vorbis pcm soundconfig dmm loose mod experimental",
                "html": """
                <p><b>Audio &amp; Voiceover</b> lets you hear the game's voice lines and sounds, replace them with your own and change volumes. The game's archives are only read; everything is written as one DMM loose mod.</p>
                <p><b>Voice Lines</b></p>
                <ol>
                  <li>The list opens in your own language. Search for what is said, or filter by speaker, voice language, and base game or DLC. With a name only hides numbered files, which have no subtitle.</li>
                  <li>Double-click a line, or press Play, to hear it. Edit Subtitle opens its text in <a href="topic:translation_studio">Edit Translations</a>.</li>
                  <li>Replace... on a line asks for your own recording. Select several lines and press Replace Lines... to match them with a folder of files that have the same names.</li>
                  <li>Save as WAV with Script saves the selected lines, or all that match, with a CSV or TSV sheet of what is said; Cancel Saving stops it.</li>
                </ol>
                <p><b>Sounds</b></p>
                <p>Search the game's sound effects and music by name. A sound can have several versions, of which the game picks one each time: play each one, press Replace... on it, or use one file with Replace All Versions.... Show in Sound Banks opens the bank it is stored in.</p>
                <p><b>Volume</b></p>
                <p>Pick a sound group, such as bgm or sfx, and move its Volume slider: it reaches the group and every group inside it (Wwise BusVolume). Own sounds only reaches just the sounds played straight in that group (Wwise Volume). Untick Named only to see the groups the game stores without a name. Reload reads the volumes again.</p>
                <p><b>Export</b></p>
                <ol>
                  <li>The strip at the bottom of every tab counts what waits: replacements and volume changes. Replacements opens the list, with Choose File..., Match Files from Folder..., Remove and Check.</li>
                  <li>A replacement can be a .wem you made, or a WAV, OGG, MP3 or FLAC that CDMW writes as 16-bit PCM. Voice lines are played by the game as Wwise Vorbis, so a voice line replaced by anything but a .wem needs your own Wwise installation: set or Detect its WwiseConsole.exe under Options. Without it such a replacement is refused. Options can also bring files to the same peak level or loudness.</li>
                  <li>Export Mod... checks the list and writes one DMM mod. If something needs a look, the list opens with a note on that row first.</li>
                </ol>
                <p><b>Advanced</b></p>
                <p>Sound Banks shows a bank's Wwise objects (HIRC): its events, actions, containers, sounds and media. Sound Configs shows the game's sound configuration files for reading only.</p>
                <p>CDMW does not bundle a Wwise encoder or change DMM's settings.</p>
                <div class="doc-callout doc-warning"><b>Experimental:</b> audio mods from this tool have not been tested in game, beyond earlier checks that bank volumes and the init bank's bus gain take effect. CDMW has checked that it reads every sound name file and resolves every bank and event name, and that it matches 72,601 of 74,966 English voice lines to a subtitle key; it has not checked how a replaced voice line, a WwiseConsole stream or a mixer change plays in the running game. Name files are read only, because the game does not read modded names from them. AI apps can read names, events, banks, buses and voice lines through the experimental audio tools.</div>
                """,
            },
            {
                "id": "projects_conflicts",
                "title": "Projects & Conflicts",
                "summary": "Build several tools' edits into one DMM mod from a project, see which DMM mod wins each file, and check mods against the game build (experimental).",
                "keywords": "projects cdmwproj workspace unified mod build send to dmm preset component recipe studio add to active project export import zip conflict inspector dry-run scan loadout shadowed winner load order siblings patch health audit rebase verified healthy auto-rebasable stale incompatible third-party report experimental",
                "html": """
                <p><b>Drafts &amp; Mods</b> can combine several edits into one mod, and <b>Mod Management</b> has the Conflicts and After a game update tabs. A project (.cdmwproj) gathers edits from several tools and builds them as one DMM mod. The game's files and DMM's settings are only read.</p>
                <p><b>Build a project</b></p>
                <ol>
                  <li>Open Combine into one mod (experimental) in Drafts &amp; Mods, click New... and choose an empty folder. To return to a project later, choose it in the project box or click Open...</li>
                  <li>Link to Project... adds saved drafts, built mods or item packages where they are; Copy into Project... adds copies. Add Table Recipe... and Copy Mod Folder into Project... bring other files in.</li>
                  <li>Add to Active Project (.cdmwproj, experimental), at the bottom of Audio &amp; Voiceover, adds its replacements and volume changes as one component. The Active Project is the one you opened last here; adding again under the same name replaces it.</li>
                  <li>Untick a component to leave it out, move it with Earlier or Later, and keep a set with Save Preset...</li>
                  <li>Click Check Build. It writes nothing. Tables and string files that two components change are merged record by record; any other file they write differently blocks the build until you untick one of them or select the file under When two mods change the same file and click Choose Which One Wins... (Clear Choice forgets it).</li>
                  <li>Click Build Mod... and choose a folder, or tick Send to DMM first. Enable the mod in DMM and mount it. Export... shares the project as a .cdmwproj.zip without game files or your PC's paths. Import... reads one. Keep the output separate from the project and its inputs.</li>
                </ol>
                <p><b>See who wins each file</b></p>
                <ol>
                  <li>Open Mod Management &gt; Conflicts and click Find Conflicts.</li>
                  <li>Each row is a file two or more mods change: what happens (one mod wins, same file in each, merged by DMM, variants enabled together), the mod that wins and what decided it. DMM's manifest means the mount names the winner; Predicted from DMM's order means the later mod wins.</li>
                  <li>Tick Include disabled mods or Check every file for more. Select a row for details; Open carries a finding to Combine, the Mesh Editor or a merge of table recipes into a new mod.</li>
                  <li>Click Check Against My Mods... in Drafts &amp; Mods to see a project's planned mod as the last mod before it is sent; Leave It Out removes it again. Copy DMM Steps lists what to change in DMM; Export Report... saves a report with your paths replaced.</li>
                </ol>
                <p><b>Check mods after a game update</b></p>
                <ol>
                  <li>Open Mod Management &gt; After a game update and click Check My Mods. Every project and DMM mod gets a state: Up to date (Verified Healthy), CDMW can update it (Auto-Rebasable), Needs your check (Stale / Review Needed), Does not fit this game version (Incompatible) or Unknown (Unverified Third-Party).</li>
                  <li>A mod CDMW did not write is always Unknown. It shows signs CDMW saw, cannot be ticked and is never changed.</li>
                  <li>Tick mods CDMW can update and click Preview Update. Review changes and removals before clicking Update Mods. Preview again if the game, project or mod changed. Build projects with deferred item packages in Drafts &amp; Mods.</li>
                </ol>
                <div class="doc-callout doc-warning"><b>Experimental:</b> projects, Conflicts and After a game update have only been checked offline, on test files and made-up DMM folders. Not tested: whether DMM mounts a unified mod, whether the game reads the loose tables and other files it holds, which mod wins in the running game (the winner is read from DMM's files or predicted from its order), and what a real game update does to a mod. AI apps can read all three through experimental tools that change nothing.</div>
                """,
            },
            {
                "id": "morph_refit",
                "title": "Morph & Refit",
                "summary": "Fit an outfit to a DMM or local body, port it to another character's rig, copy the body's jiggle, change what it hides and refit many outfits at once (experimental).",
                "keywords": "morph refit load body other body source dmm body mod local pac port outfit cross-body hybrid smart retarget skin weights bone match jiggle transfer body hiding shrink tag partshrinkdesc batch queue verdict pass warnings manual touch-up dmm pack create new item worn set experimental",
                "html": """
                <p>These steps add to the Morph &amp; Refit steps in <a href="topic:mesh_editor">Mesh Editor</a>. The game's files are only read.</p>
                <p><b>Use another body</b></p>
                <p>In builds after 0.12.0-alpha.18, choose Continue Editing on a .pac garment replacement draft, then Load Body. Reopen the combined draft in the same build or a newer one to keep part exclusions and companion files.</p>
                <ol>
                  <li>Load body... opens the archive picker. Open Other Body Source beside Load Body and choose DMM Body Mod... or Local .pac File....</li>
                  <li>Select the body in the Load body window. Set Rig when a file has no character path, then click Load body. The body drives the fit only: Include the body stays off, so the mod never ships it.</li>
                </ol>
                <p><b>Port an outfit to another rig</b></p>
                <ol>
                  <li>Cross-Body / Port Outfit opens when the body and the outfit belong to different rigs. It counts the bones that match and shows how the proportions differ.</li>
                  <li>Skin weights offers Hybrid Smart Retarget (keep the outfit's weights) or Full target-body weight transfer (skin-tight).</li>
                  <li>Port outfit starts the port. Refuse bones the body's skeleton lacks (recommended) stays ticked; Fit without porting skips the port.</li>
                  <li>Fit the outfit, then Bake, Finish Edit Mesh and Build Mod. Tick Then open the outfit in Create New Item, wearable by Damiane (or the target's name) for a separate item. Without it Build Mod replaces the outfit's own file.</li>
                </ol>
                <p>Hybrid Smart Retarget moves each skin row onto bones the target skeleton has, up to 6 per vertex (4 on cloth), and adds no bones to the outfit. A bone the body lacks refuses the build unless you untick the check; the unused slots are then named and untested.</p>
                <p><b>Copy the body's jiggle and change what the outfit hides</b></p>
                <ol>
                  <li>Transfer the body's jiggle to the outfit, under Transfer body jiggle (Experimental) in Build Mod, raises the outfit's jiggle towards the body's where it lies on the skin and never lowers it. Strength, Max surface distance and Region set how far. Restore original jiggle undoes it.</li>
                  <li>Use another shipped shrink tag for this outfit, under Body hiding (shrink tag, experimental), names the layers the chosen tag hides. Custom rule (Advanced) ships the shared partshrinkdesc.xml and can clash with other mods; it cannot be combined with Keep layers underneath.</li>
                </ol>
                <p><b>Refit many outfits</b></p>
                <ol>
                  <li>Port &amp; build options (Experimental) on the Fit tab holds the Batch Queue. Click Add outfit… for each outfit PAC.</li>
                  <li>Bundle into one DMM pack gathers the outfits that passed. Click Start batch to fit each with the stored port, jiggle transfer and body hiding; Cancel batch stops it.</li>
                </ol>
                <ul>
                  <li>Pass: no sampled point lies behind the skin, and no skin warning.</li>
                  <li>Pass with warnings: skin notes, or a gap below the requested clearance.</li>
                  <li>Needs manual touch-up: the check was unavailable or a point lay over 2 mm behind the skin. Show in Browse selects it.</li>
                  <li>Failed: the outfit could not be fitted or built. The others carry on.</li>
                </ul>
                <div class="doc-callout doc-warning"><b>Experimental:</b> ports, jiggle transfer, body hiding and batch results are checked on test files and by reading the game's files, not in game. Skinning of a ported outfit, moving jiggle, what a shrink tag hides and the fit on a DMM body are unknown. Pass is a sampled check, not a collision test. A worn set takes Load body and the port, but not Port &amp; build options.</div>
                """,
            },
            {
                "id": "blender_bridge",
                "title": "Blender Bridge",
                "summary": "Edit an open mesh in Blender through the CDMW Bridge add-on, then review and apply the result (experimental).",
                "keywords": "blender bridge cdmw bridge add-on extension edit in blender send to cdmw review apply fast apply worn set test pose pull target rig reference body create new item texture sync normal map docked textures apply without textures rig display connected bones cloth archive refit replacement install update blender 4.5 5.1.1 5.2 5.3.1 whole outfit compare original body clipping experimental",
                "html": """
                <p><b>Blender Bridge</b> (Mesh Editor, Blender menu) links the open mesh to Blender through the bundled <b>CDMW Bridge</b> add-on. You edit in Blender and send the result back, and CDMW checks it before it touches the mesh. Blender never writes game files.</p>
                <p><b>Edit a mesh in Blender</b></p>
                <ol>
                  <li>Click Choose blender.exe... on Create New Item's Model step once. The bridge uses that saved Blender.</li>
                  <li>Open the Blender menu in the top bar and click Install / Update Bridge in Blender. This installs the extension into your Blender and changes nothing else there.</li>
                  <li>Click Edit in Blender. CDMW starts Blender, or sends the mesh to the Blender already linked.</li>
                  <li>In Blender open the CDMW tab in the sidebar. Problems appear by themselves under the chosen piece, each with buttons that repair it in one Undo step.</li>
                  <li>Click Send to CDMW.</li>
                  <li>Back in CDMW click Review Blender's return. It lists each Part's moved vertices, normals, UV0 and weights, and any warnings.</li>
                  <li>Click Apply for compatible edits, including topology changes. Use Import Replacement to map parts manually. If CDMW cannot tell which game texture a returned one belongs to, Apply without Textures applies the rest. One Undo step restores the mesh and textures together. Discard removes the pending return. If the mesh changes or Blender sends another return, review the waiting return again before Apply or Import Replacement.</li>
                </ol>
                <p>If both sides changed, choose Apply Blender's version or Update Blender instead.</p>
                <p><b>Fast Apply, sets and textures</b></p>
                <ul>
                  <li>In Blender, set Texture limit under the gear button, or choose Resize Textures... under Textures in Object Mode. Original size restores the imported images. Edited images are skipped.</li>
                  <li>Tick Fast Apply (clean edits) to skip Review for clean same-topology edits. A conflict, a changed shape, an active Fit, a long cloth move, returned textures, a modified baked preview texture or an Archive Refit still open Review.</li>
                  <li>A worn set opens as one package, and only the pieces you changed are applied.</li>
                  <li>The Pose menu under Rig &amp; Weights in Blender previews Idle, Arms Raised, Crouch, Walk Stride and Weapon Swing. Some come from game clips and some are built-in turns. Send always uses Rest.</li>
                  <li>Tick Send changed textures under Textures in Blender before clicking Send to CDMW. CDMW syncs each texture to the matching DDS on the mesh, even if it is closed. It converts glTF metallic-roughness for ORM, ARM, RMA and MRA maps. Texture Editor edits on the linked mesh are pushed to Blender. Check the document, part and channel before applying.</li>
                  <li>A shape key or modifier would not reach CDMW by itself. Bake or Apply makes it part of the mesh; Discard or Remove drops it.</li>
                </ul>
                <p><b>Start in Blender</b></p>
                <ul>
                  <li>With CDMW open, or started from the panel, click Add from Game... The window stays open while you search meshes, characters, animations and rigs, tick several and add them. File &gt; Import offers the same, and the folder button opens your own .pac, .pam, .pamlod, .paa and .cdmw files.</li>
                  <li>Whole Outfits lists armor sets and single worn items by their in-game name. An outfit arrives piece by piece on one shared rig. Items the game files do not clearly tie together are listed on their own.</li>
                  <li>Kliff, Damiane and Oongka load that character's own body and rig to work on. Oongka uses Kliff's skeleton, as in the game. Pieces of the same character share one rig; you can turn that off when you add them.</li>
                  <li>Rig Display under the gear button chooses how the bones are drawn. Connected, the default, draws lines from each bone to the next. Edit Mode still shows the game's own bones. Do not turn those, or animations come back twisted.</li>
                  <li>An animation plays on the character's rig in your scene. A model whose bones no skeleton in the game files has comes without a rig; CDMW keeps its weights and puts them back when you send it.</li>
                  <li>In This Scene lists every piece. Send to CDMW, Build Mod... and Game File... use the chosen one. When you add a piece that is already there, choose to keep yours, replace it or add a second copy. Build Mod... puts every piece you build with the same Mod Name into one mod, so a whole outfit can be one mod. It asks for another Mod Name when the folder holds anything else.</li>
                  <li>Compare &amp; Fit shows the original over your edit, goes back to it, and marks where the body comes through the clothes: red where your edit causes it, yellow where the game's own pieces do too. Check Every Test Pose counts the points in each pose.</li>
                  <li>Rig &amp; Weights copies weights from a mesh you pick or from the body, and holds Auto-Bind, Clean Up (6 bones, 4 on cloth) and Mirror.</li>
                  <li>CDMW opens Mesh Editor, Create New Item, or Motion &amp; Combat &gt; Clip Editor for what you send. When CDMW is closed, the add-on can start it in the background without a window. When CDMW restarts, the add-on joins it again by itself.</li>
                  <li>Exporting meshes directly from Browse Archives or Mesh Editor (GLB, FBX and OBJ) attaches layered Ver2 preview textures and XML fallback maps, and GLB exports (as well as Blender Bridge archive, character, and local pulls even with Textures unchecked) embed read-only game-material provenance.</li>
                  <li>For armor kitbashing across multiple pulled CDMW items in Blender (including cross-link pulls, deleted parts, duplicated Shift+D parts, or foreign game skeleton bones on Replacement), move, parent, weight or join donor parts onto the target mesh: Blender Bridge preserves each material's game-material provenance across exports, skips unmodified baked preview textures on return, surfaces painted-over preview warnings before Apply, and lets Import Replacement transplant donor .pac_xml shaders and dye wiring through Existing Game Materials. Untested in game.</li>
                  <li>Build Mod... and Game File... in sessions started in Blender write clean mod folders or .pac/.pam/.pamlod/.paa files through CDMW's exporter without modifying .paz/.pamt game archives, and Build Mod... automatically transplants unambiguous 1:1 donor .pac_xml shaders when possible while warning otherwise to finish via Send to CDMW. Edit in Blender sessions finish back in Mesh Editor via Send to CDMW.</li>
                </ul>
                <p><b>Cloth</b></p>
                <p>A same-topology edit keeps a Part's cloth binding, and such a Part holds at most 4 weights per vertex. After topology changes, CDMW transfers bindings from the original surface at each LOD. If the transfer is unsafe, Apply stops before changing the mesh.</p>
                <p>While an Archive Refit is open, Edit in Blender is disabled: finish the refit first, then edit the result in Blender. Worn sets are not stopped.</p>
                <p>AI connections (experimental) can read the link and send the same commands. They can also read the scene in Blender, add pieces and outfits, check the fit and go back to an original. Each change asks first. They cannot install the add-on.</p>
                <div class="doc-callout doc-warning"><b>Experimental:</b> Blender 4.5.3 LTS, 5.1.1, 5.2.3 LTS and 5.3.1 are the versions proven, 5.1.1 on Windows and the others on Linux. The checks ran on CDMW's own test files, one in a visible window, and the add-on says "untested version" for any other Blender. Cloth survival, test poses and texture round trips were checked offline and in Blender, not in game. Body clipping is measured at the body's points, so a small gap between them can stay hidden. Jiggle was not tested. Test every mod in game.</div>
                """,
            },
            {
                "id": "texture_editor",
                "title": 'Textures: Edit',
                "summary": 'Layered editing within the shared texture job.',
                "keywords": "texture editor layers masks selections brush clone heal smudge patch gradient dodge burn channels compare",
                "html": """
                <p><b>Textures &gt; Edit</b> provides layers, masks, selections, channel locks, brush tools, clone/heal, smudge, sharpen, and soften.</p>
                <p><b>Opacity</b> caps coverage for one stroke, even where stamps overlap. <b>Flow</b> sets how much each stamp adds. Lighter pen pressure paints a lighter stroke.</p>
                <p>When both the standalone and Mesh Editor texture editors are open, keyboard shortcuts and <b>Actions</b> act on the one you are using.</p>
                <p>Switching to Recolor or Upscale retains the same sessions, history, original DDS, and target bindings. Use <b>Export</b> for DDS, PNG, project, or replacement-package output. Item Icons handoffs remain available. Technical-map constraints still apply.</p>
                """,
            },
            {
                "id": "replace_assistant",
                "title": 'Textures: Replace',
                "summary": 'Load loose texture folders, match originals, and build replacement packages.',
                "keywords": "replace assistant replace edited png dds original match mod ready loose export package",
                "html": '<p>Open <b>Textures &gt; Replace</b>. <b>Open Folder</b> replaces the shared texture job with PNG/DDS files from a folder and its subfolders. <b>Reload Folder</b> reads that folder again after external edits; <b>Add Files</b> appends files. Cancelled, failed, or empty folder loads keep the current batch.</p><p>Select rows for <b>Remove Selected</b>, or use <b>Clear All</b>. Checkboxes control export inclusion. Closing existing editor documents asks once; source files and earlier packages remain intact.</p><p>Next to <b>Originals from</b>, choose <b>Game archives</b> to match against the loaded archive, or <b>Local DDS folder</b> and <b>Choose Folder...</b> to match against a folder and its subfolders. Click <b>Auto-Match</b> again after adding originals. <b>Local DDS...</b> and <b>Archive DDS...</b> below the list assign one original to the selected replacement.</p><p>Resolve missing or ambiguous originals, choose a package profile, then build a loose replacement package. Imported files do not open in the editor. <b>Open in Edit</b> opens one texture deliberately, and its current edits remain available for packaging.</p>',
            },
            {
                "id": "texture_recolor",
                "title": 'Textures: Recolor',
                "summary": 'Recolor selected mod textures and supported material-color sidecars.',
                "keywords": "texture recolor colour color variant palette source review package",
                "html": '<p><b>Textures &gt; Recolor</b> accepts a loose mod folder or ZIP. Its targets appear in the shared asset list.</p><p>Choose a template and selected targets, preview the color treatment on the shared canvas, and open editable textures in Edit when needed. Current document edits feed recolor previews and exports. Material-color targets retain their sidecar identity. Normal maps, masks and other textures that hold no colors cannot be recolored; the list says why. To change the colors of a single texture, use the Recolor tool in Edit.</p><p>Use <b>Export &gt; Recolored Mod...</b> to choose manager profiles and output. Sources remain unchanged; unsuccessful jobs retain previous output.</p>',
            },
        ]

    def _build_utility_sections(self) -> List[Dict[str, str]]:
        return [
            {
                "id": "research",
                "title": "Asset Research",
                "summary": "Texture sets, texture types, classification review, references, UI size limits, rebuilt-texture checks and notes.",
                "keywords": "asset research texture sets classification review label unknown references sidecar ui constraints getrect heatmap texture analysis mip normal budget notes",
                "html": """
                <p>Asset Research studies the textures in the current Browse Archives view: how they group into sets, what type each texture is, what refers to them, and how your rebuilt textures compare with the originals. It only reads the archives and does not change game files.</p>
                <ol>
                  <li>Turn on <b>Show Asset Research</b> in <b>Settings &gt; General</b>. It is off at first, because most mods do not need it. A button in another tool that needs Asset Research, such as Resolve In Research in Browse Archives, opens it either way.</li>
                  <li>Load the archives in Browse Archives and filter it to the files you want to study.</li>
                  <li>Open Asset Research. It reads the current view by itself; click Refresh to read it again. Find References looks things up in the current archive, and Fixed UI Sizes has its own search.</li>
                  <li>Choose Textures, References or Reports, then a page. On most pages the panel on the right lists the same files; select one to preview it. Review Texture Types and Rebuilt Textures show their own details there instead. Notes opens your notes beside any page.</li>
                  <li>Asset Research reads textures first, up to a limit, and says when there are more. Narrow the filter in Browse Archives to read the others. Find References and Fixed UI Sizes look through all loaded game files.</li>
                </ol>
                <table>
                  <tr><th>Page</th><th>What it shows</th><th>What to do</th></tr>
                  <tr><td>Texture Sets</td><td>Related textures grouped into sets, and the type given to each texture.</td><td>Select a set and click Extract Selected Set to extract its textures and sidecar files together.</td></tr>
                  <tr><td>Review Texture Types</td><td>Textures that could not be classified with confidence, with a preview and the reasons for each suggestion.</td><td>Choose a label. Under Save to, pick This File, This Family or Selected Families; in a family, only files whose type is still unknown get the label. Remove from deletes saved labels again.</td></tr>
                  <tr><td>Find References</td><td>Materials, sidecars and XML files that point at a texture, or the textures a material uses.</td><td>Click Find References below the file list or double-click a file. You can also type an archive path and click Find References.</td></tr>
                  <tr><td>Fixed UI Sizes</td><td>UI textures whose size on screen is fixed by a GetRect box in the game's UI XML.</td><td>Click Find Fixed Sizes. Upscaling such a texture alone does not make it bigger in game.</td></tr>
                  <tr><td>Most Used</td><td>Where textures concentrate, ranked by system area, folder and package.</td><td>Hover a row to see sample paths.</td></tr>
                  <tr><td>Rebuilt Textures</td><td>Mip chains, normal maps and memory budget of your rebuilt textures compared with the originals.</td><td>In Textures, set both DDS folders, the originals and your rebuilt textures, then refresh. Choose Mip Analysis, Normal Maps or one of the Size lists, and select a row for details, or export the report as CSV or JSON.</td></tr>
                  <tr><td>Notes</td><td>Your own notes and tags on archive files, Search File Text results or compared files.</td><td>Choose a target, write the note and click Save Note. Notes are stored beside the EXE.</td></tr>
                </table>
                <p>Saved labels stay on this PC. Later scans and the texture policies used when you build reuse them.</p>
                <div class="doc-callout doc-warning">Texture types and references come from file names, paths and sidecar files. Treat them as evidence to review, not as proof of how the game uses a texture.</div>
                """,
            },
            {
                "id": "hkx_physics_editor",
                "title": "HKX Physics Editor",
                "summary": "Change ragdoll joint limits and stiffness, rename physics names, or swap an item's collision, and save a DMM mod.",
                "keywords": "hkx havok physics ragdoll joint limit bend twist swing stiffness friction collision rename dmm mod",
                "html": """
                <p>HKX Physics Editor shows a Havok physics file in plain terms and saves your changes as a DMM mod. Select an HKX file in Browse Archives, then choose Tools &gt; Physics / HKX &gt; Edit HKX Physics, or use the file's context menu.</p>
                <table>
                  <tr><th>Tab</th><th>What you can change</th></tr>
                  <tr><td>Overview</td><td>What the file is, how many joints and names it has, and the steps to make a mod.</td></tr>
                  <tr><td>Joints</td><td>How far each ragdoll or physics-system joint bends, twists and swings, in degrees, and how stiff it is. The stiffness of every joint can be scaled at once.</td></tr>
                  <tr><td>Names</td><td>Body, bone and joint names, at any length.</td></tr>
                  <tr><td>Collision</td><td>An item or object can take the whole collision file of another one of the same kind.</td></tr>
                </table>
                <h4>Make a ragdoll mod</h4>
                <ol>
                  <li>Select a file in the character/bin__/havokphysics folder and open the editor.</li>
                  <li>Pick a joint on the Joints tab and change its values. The shipped value is shown next to each one.</li>
                  <li>Click Save as DMM Mod, choose a folder and a name, then enable the mod in DMM and click Mount.</li>
                  <li>Test it in game and change one thing at a time.</li>
                </ol>
                <div class="doc-callout doc-warning"><b>Limits:</b> edited physics has not been tested in game. Collision shapes cannot be resized or edited one by one, and bodies, joints or cloth cannot be added; no HKX file contains cloth. Renaming a file section, skeleton or bone can stop a file from working. Saving never changes the game archives.</div>
                """,
            },
            {
                "id": "text_search",
                "title": "Search File Text",
                "summary": "Search archive and loose text-like files with preview and export.",
                "keywords": "text search xml json cfg lua regex export preview encrypted xml archive loose",
                "html": """
                <p><b>Search File Text</b> is for archive or loose-file search across text-like assets such as <code>.xml</code>, <code>.json</code>, <code>.cfg</code>, <code>.lua</code>, and similar formats.</p>
                <ul>
                  <li>Type the text at the top and choose Search. Select a file in the list to see its matches highlighted.</li>
                  <li><b>Options</b> chooses where to search (the game files or a folder on this PC), which paths and file types, Case sensitive and Regex, and the export folder. The game's own text files, such as .pac_xml, .app_xml and .html, are searched by default. Folded, its heading shows what narrows the search.</li>
                  <li>In Path contains, plain text matches anywhere in the path. With * or ? as wildcards, *.xml matches file names and object/* matches that folder at any depth.</li>
                  <li>With Regex turned on, ^ and $ mark the start and end of each line.</li>
                  <li>A search that finds too many matches stops early and says so. Search for something longer or add a path to see the rest.</li>
                  <li><b>Export Selected</b> and <b>Export All</b> under the list save the matched files in their game folders.</li>
                </ul>
                """,
            },
            {
                "id": "mod_management",
                "title": "Mod Management",
                "summary": "Send .cdmw item packages to DMM and inspect mounted DMM mods and file overlaps.",
                "keywords": "utilities mods cdmw cditem item package send dmm identities mounted overlaps conflicts",
                "html": """
                <p>Mod Management has four tabs: <b>Item Packages</b> sends CDMW item packages to DMM, <b>Mounted in DMM</b> inspects what DMM currently mounts for the game, and <b>Conflicts</b> and <b>After a game update</b> check all your mods (see <a href="topic:projects_conflicts">Projects &amp; Conflicts</a>).</p>
                <h3>Item Packages</h3>
                <p>DMM (Definitive Mod Manager) loads CDMW's items into the game. Item Packages keeps a list of .cdmw item packages and sends them to DMM as one mod.</p>
                <ol>
                  <li>On Item Packages, choose Add item packages and select the .cdmw files.</li>
                  <li>Select the packages to send, or select none to send them all, and choose Send to DMM. The first time, choose DMM's folder, the one that contains DMM.exe, if CDMW does not find it.</li>
                  <li>In DMM, enable the mod named CDMW items, click Mount and start the game from DMM.</li>
                </ol>
                <p>Packages saved before the .cdmw extension was introduced end in .cditem. They still load and need no conversion.</p>
                <p>Sending again replaces CDMW items. Keep all your CDMW items in that one mod: a DMM mod carries complete item and shop tables, so two such mods replace each other's items. Each item keeps its ID from one send to the next, so saves find their items again. CDMW records the IDs in its own folder, separately for each game folder, and writes nothing into the game folder.</p>
                <p><b>Send to DMM</b> carries over item IDs from the old <code>.cdmw</code> folder in the game directory the next time you send and leaves the old record intact.</p>
                <p>After a game update, send the items again. A package that refuses with an incompatible game dependency needs updating in Create New Item first. A DMM mod that replaces the item or shop tables may hide CDMW's items.</p>
                <h3>Mounted in DMM (experimental)</h3>
                <p><b>Mounted in DMM</b> reads DMM's mount list and checks enabled mods in DMM read-only to show which mods replace or add each file and where multiple enabled mods touch the same path.</p>
                <ul>
                  <li>Pick a mod on the left to see both its active files and any files overridden by a higher-priority mod, or stay on All mounted mods for one active row per path.</li>
                  <li>Overlaps use amber status text and a bottom detail bar showing the active winner and overridden mods; files merged by DMM stay marked as merged.</li>
                  <li>Notice banners warn when DMM's mount is outdated or out of sync with enabled mods.</li>
                  <li>Open mounted or overridden meshes and DDS textures safely in the editors, filter Browse Archives, open a mod's folder, or choose Copy Overlap Report.</li>
                </ul>
                """,
            },
            {
                "id": "mod_package_retrofit",
                "title": "Retrofit/Repackage",
                "summary": "Converting mods between mod managers is no longer offered.",
                "keywords": "retrofit repackage mod package normalize inspect loose manager cdumm dmm manifest",
                "html": """
                <p>Converting mods between mod managers is no longer offered. Since the October 2026 DLC update CDMW writes mods for DMM (Definitive Mod Manager) only, and new items also as .cdmw packages.</p>
                """,
            },
            {
                "id": "format_explorer",
                "title": "Inspect File Formats",
                "summary": "See what each game format can do, why the claim is supported, and where to edit it.",
                "keywords": "format explorer extension files read write support evidence remaining capability manifest edit tool",
                "html": """
                <p><b>Inspect File Formats</b> answers what a game format is, how far the current build can read or write it, and which Workbench tool owns the supported edit path.</p>
                <ul>
                  <li>The list opens on the formats you can edit. Turn off <b>Only what I can edit</b> to see the ones CDMW can only read, and search or filter by extension and area.</li>
                  <li>Select a row to read its evidence and remaining limitations instead of treating a status colour as proof.</li>
                  <li><b>Show these files in Browse Archives</b> lists the game's files of the selected format.</li>
                  <li>Tool links route directly to the owning workspace. The data comes from the same capability manifest as the project decode report, so the two surfaces share one source of truth.</li>
                </ul>
                """,
            },
            {
                "id": "translation_studio",
                "title": "Edit Translations",
                "summary": "Search and edit game PALOC text with reference-language context, then export a mod.",
                "keywords": "translations translation studio paloc language reference search group edit revert ai export mod",
                "html": """
                <p><b>Edit Translations</b> is the game-text workspace for searchable <code>.paloc</code> tables. It keeps one working language and one optional reference language in view while edits remain separate until export.</p>
                <p>Open existing .paloc files without a game installation, or use the configured game folder to load the current language tables. Export retains each table's original archive path and preserves the existing package if it fails.</p>
                <ul>
                  <li>Choose a language and optional reference, load them, then search keys and text or filter by group.</li>
                  <li>Double-click a text to change it. Highlighting, original-text tooltips, <b>Revert line</b>, <b>Edited only</b>, and <b>Reset all</b> keep the change set explicit.</li>
                  <li>CDMW keeps your changed lines when you close it or load another language. Load the same language again and they come back. Lines the game has changed since are named, so you can check them.</li>
                  <li>Game text holds codes such as <code>{Key:Key_Jump}</code>, which the game turns into keys, names and line breaks. CDMW says so when an edited line lost or gained one, and <b>Build Mod…</b> asks before it writes such lines.</li>
                  <li>Optional bring-your-own-key AI translation is available from its own settings; ordinary manual editing does not require it. A run can cover the selected lines, the lines shown, every unchanged line or the whole language. It asks again for lines the AI left out, stops after 3 requests in a row were turned down, and keeps the lines it already has.</li>
                  <li>Once a line has changed, <b>Build Mod…</b> writes a mod for the edited language. Choose a new name if another folder already uses that name. When CDMW recognizes a previous translation for the same language, you can confirm replacement and keep the previous folder as a backup.</li>
                </ul>
                """,
            },
        ]

    def _build_reference_sections(self) -> List[Dict[str, str]]:
        return [
            *build_error_reference_sections(),
            {
                "id": "contributing",
                "title": "Contributing",
                "category": "Reference",
                "summary": "Report problems, contribute focused changes and maintain both documentation surfaces.",
                "keywords": "contributing wiki documentation source build tests security translations",
                "html": """
                <p>Use the repository's contribution guide for development requirements and reporting policy. Describe the task, expected result and a reproducible example. Keep code changes focused and run the checks for the affected behaviour. Report source, packaged, preview and game checks separately.</p>
                <p>Keep Help and the GitHub Wiki aligned in all 13 languages whenever either is edited. Before exporting, compare the latest published Wiki with the shared documentation source and bring any GitHub-only corrections back into Help and its translations. Regenerate and check every guide and diagnostic reference, then verify the published Wiki after an authorized update. Existing executables keep the Help they were built with until rebuilt.</p>
                <p>Keep detailed format findings in the public research reference and exact contracts in their owning feature documentation. Do not include game assets, extracted archives, private diagnostics or build output in contributions. Security-sensitive reports follow the security policy.</p>
                <ul>
                  <li><a href="https://github.com/Ratty123/CDMW-Full/blob/main/CONTRIBUTING.md">Contributing</a></li>
                  <li><a href="https://github.com/Ratty123/CDMW-Full/blob/main/README.md#build-from-source">Build from source</a></li>
                  <li><a href="https://github.com/Ratty123/CDMW-Full/blob/main/tests/README.md">Tests</a></li>
                  <li><a href="https://github.com/Ratty123/CDMW-Full/blob/main/SECURITY.md">Security</a></li>
                </ul>
                """,
            },
            {
                "id": "mod_packaging",
                "title": "Mod Packaging & Output",
                "summary": "How loose output, mod-ready folders, metadata, and backups fit together.",
                "keywords": "mod packaging output loose mod ready info json no_encrypt package prefix backup restore export",
                "html": """
                <p>Build Mod writes loose packages for DMM (Definitive Mod Manager). Other mod managers are not supported after the October 2026 DLC update.</p>
                <p>The app keeps normal workflow output and mod-ready packaging separate so you can review results before placing them into a mod manager.</p>
                <ul>
                  <li><b>Output root</b> is the normal DDS result folder for <b>Textures &gt; Upscale</b>.</li>
                  <li><b>Mod-ready export</b> writes a package-prefixed loose tree with <code>manifest.json</code> and optional manager metadata when that export mode is enabled.</li>
                  <li><b>Target Mod Managers</b>: packages are written for DMM. Mesh, texture and new-item packages have different layouts and compatibility limits. Keep the generated folder structure and descriptors intact; do not copy metadata rules from another workflow.</li>
                  <li><b>Textures &gt; Replace</b> is usually the cleanest path for one-off mod-ready texture output because it starts from the edited file and its matched original.</li>
                  <li>CDMW exports mods for DMM. To undo changes from an older CDMW, use <b>Restore Backup...</b> or <b>Remove What an Older CDMW Installed...</b> in Browse Archives.</li>
                </ul>
                <p>Recommended practice: build into a review folder, inspect in Compare or an external viewer, then copy or point your mod manager at the final mod-ready folder.</p>
                """,
            },
            {
                "id": "profile_settings",
                "title": "Profile & Settings",
                "summary": "What app profiles, settings pages, diagnostics, and language files include.",
                "keywords": "profile settings export import diagnostics language appearance startup performance preview texture editor replacer",
                "html": """
                <p><b>Settings / General &gt; Export Profile...</b> writes both the workflow configuration and a full settings snapshot. Current profiles include paths, workflow rules/profiles, mod-package metadata, current Browse Archives controls, appearance, language, startup restore, performance, preview cache preferences, 3D preview graphics controls, Textures &gt; Replace options, Textures &gt; Edit brush and tool preferences, safety prompts, and saved window geometry.</p>
                <ul>
                  <li>An app profile is one app-wide snapshot, not a separate profile per tab. It includes per-tool preferences and detached window layout inside that one profile file.</li>
                  <li><b>Import Profile</b> restores the workflow config first, then reloads the saved app settings into the live Settings and Textures controls.</li>
                  <li>Import rejects a file that carries neither configuration fields nor a settings snapshot, rather than accepting it and quietly resetting your setup to defaults. A profile whose settings snapshot is empty leaves the stored settings alone instead of clearing them.</li>
                  <li>Profiles do not save open archives, active documents, or per-tab project sessions.</li>
                  <li><b>Export Diagnostics</b> includes the same profile payload plus logs, cache summaries, chain analysis, crash context when available, a paste-ready issue summary, README, license, and third-party notices. Reports stay local until you export and share them.</li>
                </ul>
                <p>Settings has these pages in its left-hand list: <b>Setup</b>, <b>General</b>, <b>Paths</b>, <b>Performance</b>, <b>Appearance</b>, <b>Shortcuts</b>, and <b>AI connections</b>.</p>
                <ul>
                  <li><b>Settings / Setup</b> holds workspace initialization, external tool discovery, and asset-authoring helper status.</li>
                  <li><b>Settings / General</b> combines loading the archives at the start (on by default), cache preference, last-tab restore, cleanup confirmations, diagnostic context, verbose Browse Archives logging, and direct profile import/export. Archive filters start neutral after launch.</li>
                  <li><b>Settings / Paths</b> holds workflow roots, archive locations, game/package roots, extraction roots, the workspace folder, and the Mods mounted in DMM (experimental) option.</li>
                  <li><b>Settings / Performance</b> sets the largest texture size for mesh exports, whether each exported file is saved to disk before an export finishes, and how many previews CDMW remembers in memory and on disk.</li>
                  <li><b>Settings / Appearance</b> controls the shared theme, pane-size memory, all 13 built-in app languages plus imported custom language files, fonts, density, log colors, preview colors, and 3D graphics defaults. Interface, list and log fonts accept 6 to 16 pt. <b>Preview Settings...</b> opens the existing full preview-settings window and reuses the same live controls and stored values.</li>
                  <li><b>Settings / Shortcuts</b> lists the keys of every command in every tool, the Mesh Editor's and the Texture Editor's included, in a table with the command, its keys, where it works and what it clashes with. Group it by area, sort by any column, search, or show only conflicts or changed keys. Double-click a key and press the new one to change it in place; Change... also sets a second key. Reset to default restores one command and Restore all defaults restores every command. Keys set in the Mesh Editor or Texture Editor shortcut windows also appear here.</li>
                  <li><b>Settings / AI connections</b> lets AI apps on this computer, such as Claude Code, Claude Desktop and Codex CLI, use CDMW's tools while CDMW is open. It is experimental and off by default. <a href="topic:ai_connections">AI Connections (MCP)</a> explains what works, how to connect an AI app and what it may do without asking.</li>
                </ul>
                <p>Language export writes a JSON file with English keys and translated values. Keep keys unchanged, edit only values, then import the file from Settings / Appearance.</p>
                """,
            },
            AI_CONNECTIONS_SECTION,
            {
                "id": "window_layout",
                "title": 'Window & Layout',
                "summary": 'Compact Workspace navigation around the tools.',
                "keywords": "window layout detach attach tab geometry splitter restore detached tool",
                "html": '<p>CDMW uses Compact Workspace. Classic Workspace is retired; a saved Classic choice opens Compact Workspace.</p><p>In Compact, choose Discord above Help in the sidebar to open the community invite in your default browser.</p><p>A list shows the columns that fit the window, the most useful ones first. Right-click its headings to choose the columns, or <b>Columns That Fit</b> to go back. The view beside a list gets the room that is left; drag the line between them to change that, and the width stays.</p>',
            },
            {
                "id": "safety",
                "title": "Safety Model",
                "summary": "Preserve-first defaults, technical texture risk, confirmations, and recoverability.",
                "keywords": "safety preserve technical texture normal mask packed vector height displacement backup confirmation dry run cache",
                "html": """
                <p>The app is conservative because many DDS files are data textures, not ordinary pictures. A texture that looks dull, flat, noisy, or channel-packed may be carrying normals, masks, vectors, height, or material response data.</p>
                <ul>
                  <li><b>Texture Policy</b> and automatic rules try to keep risky technical maps away from generic visible PNG/upscale processing.</li>
                  <li><b>Planner profiles</b> and <b>planner paths</b> are advanced controls for changing those assumptions when you know the file family.</li>
                  <li><b>Preview Policy</b> is the per-file preflight view. Use it before large runs.</li>
                  <li><b>Dry run</b> and small folder filters are useful for validating a plan without committing to a full output pass.</li>
                  <li>CDMW never writes into the game's archives: extraction and preview only read them, and what you make is written as a mod.</li>
                </ul>
                <p>CDMW never writes into the game folder. An output, build or mod folder you choose inside it, inside a DLC folder of the game or inside any other Crimson Desert installation is refused before anything is written, and the message names the folder. Choose a folder outside the game; a mod manager installs the mod. Only Restore Backup... and Remove What an Older CDMW Installed... in Browse Archives write there, to put back or take out what an older CDMW changed. If you change the game folder while CDMW runs, the previous one stays protected until CDMW closes.</p>
                <p><b>Empty Folder First</b> (when extracting) and <b>Clear Workflow Roots</b> also refuse a folder that contains a game installation.</p>
                <p>If you are not sure what a file is, classify or inspect it in Research before assigning an aggressive workflow profile.</p>
                """,
            },
        ]

    def _build_environment_sections(self) -> List[Dict[str, str]]:
        readme_path = Path(__file__).resolve().parents[3] / "README.md"
        notices_path = Path(__file__).resolve().parents[3] / "THIRD_PARTY_NOTICES.md"
        license_path = Path(__file__).resolve().parents[3] / "LICENSE"
        readme_text = escape(str(readme_path))
        notices_text = escape(str(notices_path))
        license_text = escape(str(license_path))
        settings_text = escape(str(self.settings_file_path))
        cache_text = escape(str(self.archive.archive_cache_root))
        return [
            {
                "id": "settings_files",
                "title": "Settings, Files & Dependencies",
                "summary": "Local config, cache, project files, and external dependencies.",
                "keywords": "settings files config cache dependency native dds ncnn chainner license readme notices",
                "html": f"""
                <p>The app stores its local settings and archive cache beside the executable or local source checkout.</p>
                <p>The Windows portable executable is named CDMW.exe. Check About or Windows file properties for its version; the settings filename remains CrimsonDesertModWorkbench.cfg.</p>
                <p>Use a writable CDMW folder. Temporary files go in <code>workspace/temp</code> within it, and crash leftovers there are cleared after a day. Create New Item's Blender path, rig folder and preview choices are copied from the Windows registry to the settings file once.</p>
                <p>Drafts, projects, extracted files, caches and logs are in the workspace folder. To keep it on another drive or in a folder with a shorter path, choose one under Workspace folder on the Paths page of Settings. The change happens the next time CDMW starts. On the same drive your files are moved; to another drive they are copied and the earlier ones stay. Caches are built again. If you installed the Blender add-on, install it again after a change. If the chosen folder is missing at the start, for example because its drive is not connected, CDMW says so and closes. It never starts with an empty workspace instead.</p>
                <ul>
                  <li><b>Config file</b>: <code>{settings_text}</code></li>
                  <li><b>Archive cache</b>: <code>{cache_text}</code></li>
                  <li><b>README</b>: <code>{readme_text}</code></li>
                  <li><b>License</b>: <code>{license_text}</code></li>
                  <li><b>Third-party notices</b>: <code>{notices_text}</code></li>
                </ul>
                <h4>External requirements</h4>
                <ul>
                  <li>The bundled cd-texture-dx.exe is required for DDS-to-PNG conversion, compare previews, DDS rebuilding and the image fallback. Supported GPU previews read DDS directly.</li>
                  <li><b>Real-ESRGAN NCNN</b> and <b>chaiNNer</b> are optional backends.</li>
                  <li>CDMW uses your own <b>OpenImageIO</b> for sources that need it, such as EXR, PTX/Ptex and layered PSD. If it is missing, the file's message explains how to configure it.</li>
                </ul>
                <h4>References</h4>
                <ul>
                  <li><a href="https://github.com/microsoft/DirectXTex">Microsoft DirectXTex project</a></li>
                  <li><a href="https://chainner.app/download/">chaiNNer download page</a></li>
                  <li><a href="https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan">Real-ESRGAN NCNN Vulkan</a></li>
                  <li><a href="https://www.nexusmods.com/crimsondesert/mods/62">Crimson Desert Unpacker</a></li>
                </ul>
                """,
            },
            {
                "id": "faq",
                "title": "FAQ",
                "summary": "Short answers to common setup, workflow, and output questions.",
                "keywords": "faq questions answers mesh editor create new item blender rig weights template finish build mod placement components body cloth wearable dmm native dds ncnn chainner replace assistant texture workflow archive patch settings cache brightness technical maps",
                "html": """
                <p><b>Should I use Mesh Editor or Create New Item?</b><br/>Use Mesh Editor to change an existing game model. Use Create New Item to make a separate item with its own identity, appearance and way to obtain it; you can open its imported model in Mesh Editor.</p>
                <h4><a href="topic:mesh_editor">Mesh Editor</a></h4>
                <p><b>Does Finish Edit Mesh install my changes?</b><br/>For a model opened from Browse Archives, Finish Edit Mesh accepts the edit and saves a draft. Use Build Mod to write the mod, then enable and mount it in DMM. Free Edit uses its separate package export.</p>
                <p><b>Why does a hidden part still appear in the export?</b><br/>View only hides a part in the preview. Use Mod or Include to leave it out of an eligible game-model export, then check Output Preview. In Create New Item, untick the whole component or delete the unwanted faces.</p>
                <p><b>How do I continue a saved mesh edit?</b><br/>Open Drafts &amp; Mods and choose Continue Editing on the draft or built mod. Edits still open in the editor are kept until you finish or discard them, and the draft keeps its Undo history.</p>
                <p><b>Can I edit a model in Blender and bring it back?</b><br/>Use Export… to save GLB, FBX or OBJ with its companion files, then Open Package in CDMW... to return it. Keep the companions together. Exact return needs stable vertex and joint identities; topology edits can prevent it.</p>
                <p><b>Which Mesh Editor import weight option should I choose?</b><br/>Keep Imported Weights needs the model's matching game rig. Reduce to Six Influences trims compatible weights to the game's limit. Move to Parent Bones keeps weights on bones the original model does not use by moving them to a parent bone. Transfer from Original copies weights from the original surface; check the result in Rig &amp; Weights.</p>
                <p><b>Which Blender export settings bring a mesh back?</b><br/>Export glTF 2.0 limited to Selected Objects, with Data &gt; Mesh &gt; Attributes ticked, Use Vertex Color set to Active and Include All Bone Influences ticked. Save over the exported GLB beside its .meta.json companion, then choose Open Package in CDMW.... Mesh Editor's Blender round trip has every step.</p>
                <p><b>Why does CDMW refuse my mesh from Blender?</b><br/>Its vertices no longer match the export: vertices were added or deleted, a modifier changed the topology, the vertex IDs were not exported, or the file came back in another format. The message names the Part. Undo that change, or use Import Replacement... for a new shape.</p>
                <p><b>Why does my imported model shine like a mirror?</b><br/>With Imported Materials &amp; Textures, the surface comes from the model's own roughness map or value, or else from the game part it replaces. A roughness near 0% shines like a mirror; raise Roughness for a duller finish.</p>
                <h4><a href="topic:new_item_studio">Create New Item</a></h4>
                <p><b>How should I choose a new-item template?</b><br/>Start with the same equipment family and test its original model with one shop route first. The template supplies game behaviour and dependencies, not an automatic fit for any imported shape.</p>
                <p><b>Why are my imported skin weights refused?</b><br/>Keep imported weights needs the template's own skeleton, with unchanged rest bones. Use Export rig GLB… to get that rig, or import with Transfer from template to copy its weights. Check the fit afterward.</p>
                <p><b>How do I bring Mesh Editor changes back to my new item?</b><br/>Choose Finish and return to Create New Item. CDMW accepts the edit and reapplies placement if it was already applied. If the edit stays open, finish it, then choose Use Mesh Editor changes in Create New Item.</p>
                <p><b>Why does Build plan report unapplied changes?</b><br/>Choose Apply placement after changing the imported model or its placement, then rebuild the plan. Apply staged effect changes too. Select each edited component to check its state; Build plan does not apply those edits for you.</p>
                <p><b>How do I export a new item and find it in game?</b><br/>Choose a shop, recipe or reward under Distribution. Export a DMM mod folder, or send a .cdmw package through Mod Management's Send to DMM. Enable the mod and any item registrations entry, then mount in DMM; the item is not added straight to your inventory.</p>
                <p><b>Do Wearable by and fitting references fit my model automatically?</b><br/>No. Wearable by changes who may equip the item. A fitting reference is only a visual guide and is not included in your export. Fit your own model and test it in game; automatic fitting and compatibility are not verified.</p>
                <p><b>Why is skin missing after I shorten a garment?</b><br/>In Body underneath, keep the body or clothing layers that the selected component no longer needs to cut. Use a DMM mod folder; .cdmw packages cannot carry these changes. Other equipped items can still hide those layers, so check in game.</p>
                <p><b>Why doesn't painted cloth move in the preview?</b><br/>Create New Item does not simulate cloth movement. Keep Template cloth / physics on for a cloth-painted import, apply placement and review the cloth warnings. Painted cloth and generated guides are experimental and have not been checked in game.</p>
                <p><b>Why is my imported item tiny, huge or turned the wrong way?</b><br/>Armour and clothing are placed exactly as exported, so export them standing upright in the game's body frame, best on the rig from Export rig GLB…. Fit to template scales, turns and moves the model onto the template, and Reset rotation undoes the turn. For weapons, use Quick turn and the placement numbers. Then choose Apply placement.</p>
                <p><b>Can I import FBX?</b><br/>Yes. CDMW converts FBX with Blender, so it asks for blender.exe the first time. GLB is the better choice for rigged models.</p>
                <p><b>What if my model has too many vertices?</b><br/>Each mesh section is limited to 65,535 vertices. Reduce the model in Blender, for example with Decimate, before you import it.</p>
                <h4><a href="topic:workflow_overview">Textures</a></h4>
                <p><b>Do I need to install a DDS converter?</b><br/>No. The bundled cd-texture-dx.exe handles DDS conversion and rebuilding. Supported GPU previews read DDS directly; other previews still use the converter.</p>
                <p><b>Should I upscale every texture?</b><br/>No. Start with visible color, UI, or emissive textures. Normals, packed masks, vectors, height maps, and displacement maps should usually stay preserve-first unless you know the family.</p>
                <p><b>When should I use Textures &gt; Replace?</b><br/>Use it for one-off edited PNG/DDS replacements. Use Textures &gt; Upscale for batch rebuild or batch upscale of a loose DDS tree.</p>
                <p><b>What is the safest first backend?</b><br/>Use <b>No upscaling</b> first to prove paths and DDS rebuild behavior. Then test direct <b>Real-ESRGAN NCNN</b> or a known-good <b>chaiNNer</b> chain on a small subset.</p>
                <p><b>Why did output brightness or detail change?</b><br/>Upscale models and correction modes can shift luma, contrast, alpha, or detail. Compare against the original, test a different model, reduce aggressive settings, or try Source Match correction for visible textures.</p>
                <h4>General</h4>
                <p><b>Can an AI app make mods for me?</b><br/>An AI app can work in CDMW's tools while you watch, but it is a helper, not a mod maker: review every change before building, and test the mod in game yourself. See <a href="topic:ai_connections">AI Connections (MCP)</a>.</p>
                <p><b>Can the app patch archives directly?</b><br/>CDMW builds mods for DMM. Browsing, preview and extraction only read the game archives.</p>
                <p><b>Where are settings stored?</b><br/>The config file and cache are stored beside the executable or local source checkout. See <a href="topic:settings_files">Settings, Files &amp; Dependencies</a>.</p>
                <p><b>Why does search not find my topic?</b><br/>Try feature names, tab names, file types, field labels, or symptoms such as <code>native DDS</code>, <code>brightness</code>, <code>normal</code>, <code>archive</code>, <code>profile</code>, or <code>mod-ready</code>.</p>
                """,
            },
            {
                "id": "troubleshooting",
                "title": "Troubleshooting & Limits",
                "summary": "Common failure cases and current limitations.",
                "keywords": "troubleshooting limits native dds ncnn chainner png output brightness drift preview archive cache",
                "html": """
                <p>If the CDMW folder is inside the Crimson Desert installation, CDMW says so when it starts, names both folders and closes. CDMW never writes into the game folder, so it cannot keep its settings, workspace and temporary files there. Move the CDMW folder outside the game, for example into your user folder or onto another drive, and start it again. Nothing in the game folder is changed. This message is in English only, because it appears before the rest of CDMW starts.</p>
                <ul>
                  <li>If cd-texture-dx.exe is missing, conversion, compare previews, DDS rebuilding and the image fallback stop. Check that it is packaged beside the app. Supported GPU previews remain available.</li>
                  <li><b>Missing NCNN models</b>: direct NCNN requires a valid executable and matching <code>.param</code> / <code>.bin</code> models.</li>
                  <li><b>No matching PNG outputs</b>: if the selected backend produces no usable PNG output, DDS rebuild has nothing to convert.</li>
                  <li><b>Wrong chaiNNer paths</b>: hardcoded chain paths can make the chain read from or write to the wrong directory.</li>
                  <li><b>Brightness or detail drift</b>: compare outputs carefully, test another model, or change direct-NCNN post correction.</li>
                  <li><b>Archive preview limits</b>: unusual DDS layouts and very large archive scans are still best-effort cases.</li>
                  <li><b>Technical textures</b>: preserve-first handling is still the safer default for normals, masks, packed channels, vectors, and other precision-sensitive maps.</li>
                </ul>
                """ + ARCHIVE_PREVIEW_GUIDANCE + """
                <p>Look up named errors and warnings in the <a href="topic:error_code_library">Error Code Library</a>.</p>
                <h4>Report a Problem</h4>
                <p>When an error or crash occurs, CDMW automatically captures the version, active tool, edited file, error code guidance, and recent user steps in the <b>Error Report</b> dialog (<b>Help &gt; View Error Report...</b> or the bottom <b>Errors</b> badge). From one popup you can <b>Copy Error</b> for Discord, export a redacted <b>Save Report (.zip)...</b>, or open a pre-filled <b>Submit a Report...</b> draft.</p>
                <p>After a native crash, the profile's <code>logs</code> folder keeps a small dump and matching text summary. When logs are included, redacted text summaries are added to problem reports and exported ZIP bundles while binary dumps stay local. Private report uploads go to a separate inbox with no reply channel, so adding your Discord name and/or Nexus Mods username for follow-up is recommended. Prepare and review any report evidence before sharing.</p>
                """,
            },
        ]


#: The AI connections (MCP) documentation section. Tool, prompt and resource names in
#: <code translate="no"> are checked against the MCP server by tests/test_ai_connections_help.py.
AI_CONNECTIONS_SECTION = {
    "id": "ai_connections",
    "title": "AI Connections (MCP)",
    "summary": "Let an AI app such as Claude Code, Claude Desktop or Codex CLI use CDMW: what works, what is experimental, how to connect, safety and examples.",
    "keywords": "ai connections mcp model context protocol claude code desktop codex cli agent assistant tools bridge mcp-bridge stdio approval allow full access audit log ai-calls resources prompts undo turn json",
    "html": r"""
    <p>AI connections let an AI app on this computer use CDMW through MCP (Model Context Protocol), the common way for AI apps to call the tools of another program. The AI app can search the game's archives, read files and work in CDMW's tools by numbers, as you would by hand, and CDMW asks you before anything changes. AI connections arrived in 0.12.0-alpha.6. They are experimental and off by default.</p>
    <div class="doc-callout doc-warning"><b>Experimental:</b> an AI app is a helper you supervise, not a mod maker. It sees CDMW one step at a time through its controls and numbers, so it can misread a page or a model and pick the wrong part or value, and it cannot tell whether a mod looks right or works in game. Watch what it does, review every change before you build, and test the result in game.</div>
    <p>Everything a tool returns, such as file contents, names and pictures of CDMW's windows, goes to the AI app and from there to the AI service it uses. CDMW itself connects to no AI service.</p>
    <h4>What works</h4>
    <table>
      <tr><th>Part of CDMW</th><th>What an AI app can do</th><th>Tools</th></tr>
      <tr><td>Reading and searching</td><td>Search the archives, items, characters, NPCs, file text, the Model Library and Drafts &amp; Mods. Ask what a file is, read its bytes or parsed content, what it refers to and what uses it. Read game table rows and game strings.</td><td><code translate="no">search_*</code>, <code translate="no">files_describe</code>, <code translate="no">files_parse</code>, <code translate="no">files_references</code>, <code translate="no">tables_row</code>, <code translate="no">strings_get</code></td></tr>
      <tr><td>Any page</td><td>See what CDMW shows, list the controls of a page or dialog, press, fill, tick or pick any control, open right-click and drop-down menus, run any command by its id, and take pictures of windows and 3D views.</td><td><code translate="no">app_state</code>, <code translate="no">app_ui</code>, <code translate="no">app_ui_act</code>, <code translate="no">commands_list</code>, <code translate="no">app_run_command</code>, <code translate="no">app_screenshot</code>, <code translate="no">view_capture</code></td></tr>
      <tr><td>Mesh Editor</td><td>Select by numbers, move, rotate and scale, find body regions by their bones and sculpt them with the brushes, change topology, read and edit vertex values, weights (set, brush, smooth, prune, mirror, transfer and a preview-only pose test), morphs, refit, cloth and layers, start Hair Tools and use its panel and motion preview, draw or import tattoos, place them on a body or face, look at them close up and build their mod, select, hide and isolate mesh islands, open a file or one piece of a set, close and switch documents, jump the history, turn view overlays on and off, set the camera and view, finish, export and build the mod.</td><td><code translate="no">mesh_*</code></td></tr>
      <tr><td>Textures</td><td>Strokes, adjustments, layers, selections and fills in the Texture Editor, selections from the Mesh Editor's selected faces and the faces under a pixel, reading and writing pixels by region, generated maps, and Textures &gt; Replace, Recolor and Upscale.</td><td><code translate="no">textures_*</code></td></tr>
      <tr><td>Create New Item</td><td>Every step's fields, the model and its placement, effects and perks, the Stage tab, test dyes, finish presets, Step 4's tabs, curves and .cdpatch companions, the advanced editors, the plan, Build, Send to DMM and drafts.</td><td><code translate="no">new_item_*</code></td></tr>
      <tr><td>Motion &amp; Combat</td><td>Sockets, keys and clips, constraints, rig settings, playback and Save Mod; move speeds, prefab values and speed tables with their mods; the combat charts, timeline tracks and edits of a move.</td><td><code translate="no">placement_*</code>, <code translate="no">speed_*</code>, <code translate="no">combat_*</code></td></tr>
      <tr><td>Browse Archives' editors</td><td>Extract and export, game tables, skinned decals, sound banks, action charts, HKX physics, Add Bones and the Prefab Inspector.</td><td><code translate="no">files_*</code>, <code translate="no">tables_*</code></td></tr>
      <tr><td>Everything else</td><td>Drafts &amp; Mods, Mod Management, Edit Translations, Model Library, Item Icons, Asset Research, settings and shortcuts, what DMM has mounted, Diagnostics and Help.</td><td><code translate="no">saved_*</code>, <code translate="no">mods_*</code>, <code translate="no">translation_*</code>, <code translate="no">models_*</code>, <code translate="no">item_icons_*</code>, <code translate="no">research_*</code>, <code translate="no">app_settings_set</code>, <code translate="no">app_dmm_mounted_mods</code>, <code translate="no">app_diagnostics</code>, <code translate="no">app_manual</code></td></tr>
      <tr><td>Undo a whole turn</td><td>End the AI app's turn, then undo or redo every editor step of that turn at once, with the editors' own Undo and Redo. The answer lists what Undo cannot take back, such as exports and deleted files.</td><td><code translate="no">app_turn_end</code>, <code translate="no">app_undo</code>, <code translate="no">app_redo</code></td></tr>
    </table>
    <p>The AI app lists every tool with its description, more than 200 in all. Each edit takes the same route as its button, so every rule of the page still applies, the edit shows in the tool as it happens and it is one Undo step.</p>
    <h4>What is experimental or limited</h4>
    <ul>
      <li>Tried against the installed game for 0.12.0-alpha.6: an AI app opened a mesh in the Mesh Editor, edited it by numbers, undid and redid the edits, finished it and built it into a mod; the Texture Editor and Create New Item were tried the same way. The other tools are covered by CDMW's tests only.</li>
      <li>Some editor buttons have no tool of their own yet, such as swapping collision in the HKX Physics Editor or adding sounds to a random container. An AI app reaches them one control at a time through the generic tools.</li>
      <li>The Hair Tools brushes need a hand on the pointer and have no tool; an AI app uses the selection, move and numeric tools instead. The Mesh Editor's sculpt brushes have a tool of their own, which draws a stroke through the view.</li>
      <li>The Mesh Editor's own panels are drawn by its helper, so the list of controls leaves them out; the Mesh Editor's state and command tools cover them.</li>
      <li>Refit's Load Body and Load Armor and Cloth's collision inputs from the game archives take the archive file the AI app names, so no picker opens; without a file the tool refuses.</li>
      <li>One AI app at a time: a second one is refused until the first closes its connection.</li>
      <li>Windows only. CDMW must already be open; the AI app never starts it.</li>
      <li>Long work, such as a build or an upscale run, becomes a job that the AI app follows until it is done.</li>
    </ul>
    <h4>What no tool does</h4>
    <ul>
      <li>No tool writes into the game folder, a DLC folder of the game or any other Crimson Desert installation. Every output path is checked first: it must be absolute, its folder must exist, and an output never replaces an existing file or folder.</li>
      <li>No tool changes Settings &gt; AI connections, the approvals, Full access or the game folder, imports a profile, or runs Restore Backup... or Remove What an Older CDMW Installed....</li>
      <li>No tool enables mods or changes their load order in DMM. DMM owns those controls.</li>
      <li>No tool answers its own approval question.</li>
    </ul>
    <h4>Connect an AI app</h4>
    <ol>
      <li>Open CDMW and choose Settings &gt; AI connections.</li>
      <li>Turn on Allow AI connections. The status line says that CDMW is waiting for an AI app to connect.</li>
      <li>Copy the line for your AI app from the box below the approvals. It already holds the path of your CDMW.</li>
      <li>Add the line to the AI app, as the examples below show, then restart the AI app.</li>
      <li>Ask the AI app what CDMW shows now. The status line in CDMW then says that an AI app is connected.</li>
    </ol>
    <p>Copy your own line from Settings, because the path differs on every computer. In the examples below, the folder that holds CDMW.exe is written as: <code translate="no">&lt;CDMW folder&gt;</code></p>
    <ul>
      <li><b>Claude Code</b>: <code translate="no">claude mcp add --scope user cdmw -- "&lt;CDMW folder&gt;\CDMW.exe" --mcp-bridge</code></li>
      <li><b>Codex CLI</b>: <code translate="no">codex mcp add cdmw -- "&lt;CDMW folder&gt;\CDMW.exe" --mcp-bridge</code></li>
      <li><b>Claude Desktop</b>: <code translate="no">claude_desktop_config.json</code></li>
      <li><code translate="no">{"mcpServers": {"cdmw": {"command": "&lt;CDMW folder&gt;\\CDMW.exe", "args": ["--mcp-bridge"]}}}</code></li>
      <li><b>Other MCP apps</b>: <code translate="no">{"cdmw": {"type": "stdio", "command": "&lt;CDMW folder&gt;\\CDMW.exe", "args": ["--mcp-bridge"]}}</code></li>
    </ul>
    <p>The Claude Code line adds CDMW for every folder Claude Code starts in. A path with spaces is quoted in the line CDMW shows. CDMW run from source starts the Python interpreter with cdmw_app.py and the same switch. If you move the CDMW folder, copy the new line into the AI app again.</p>
    <h4>Examples of what to ask</h4>
    <table>
      <tr><th>You ask</th><th>What happens</th><th>Tools</th></tr>
      <tr><td>Find Kliff's hair meshes and extract them to a folder I name.</td><td>The AI app searches the archives, shows you the paths and asks which ones you want, selects them in Browse Archives and extracts them. CDMW asks you before it writes the files.</td><td><code translate="no">search_archive</code>, <code translate="no">view_open</code>, <code translate="no">files_browser_export</code></td></tr>
      <tr><td>Make the selected part of the open model 10% larger, then show me.</td><td>The AI app reads the open model, scales the part, ends its turn and takes a picture of the view. CDMW asks you before the edit, and one Undo of the turn takes it back.</td><td><code translate="no">mesh_state</code>, <code translate="no">mesh_transform</code>, <code translate="no">app_turn_end</code>, <code translate="no">view_capture</code></td></tr>
      <tr><td>Start a new one-handed sword from a game sword and call it Ashen Blade.</td><td>The AI app picks a template, fills the draft, asks you what it would otherwise have to guess, and shows you the plan's warnings. Building and installing the mod is yours to do.</td><td><code translate="no">new_item_state</code>, <code translate="no">new_item_search</code>, <code translate="no">new_item_pick</code>, <code translate="no">new_item_set</code>, <code translate="no">new_item_plan</code></td></tr>
      <tr><td>Draw a raven tattoo for Kliff's left forearm, or use the photo at a path I give.</td><td>The AI app opens Kliff's body with the Tattoos tool, draws the design or takes the ink out of your photo, puts it on the forearm and checks it in close-up pictures. You can go on with it by hand. Which game tattoo the mod replaces is your choice.</td><td><code translate="no">mesh_tattoo_open</code>, <code translate="no">mesh_tattoo_draw</code>, <code translate="no">mesh_tattoo_import</code>, <code translate="no">mesh_tattoo</code>, <code translate="no">mesh_tattoo_view</code></td></tr>
      <tr><td>What did you change in this session?</td><td>The AI app reads the recent AI calls and lists each call that edited, wrote or deleted something, whether you approved it, and what Undo can take back.</td><td><code translate="no">cdmw://calls/recent</code>, <code translate="no">app_undo</code></td></tr>
      <tr><td>Which Help topic explains Exact output?</td><td>The AI app searches CDMW's Help and answers with the topic and its Wiki address.</td><td><code translate="no">app_manual</code></td></tr>
    </table>
    <h4>Guided prompts and resources</h4>
    <p>AI apps that offer MCP prompts show five starting points from CDMW. Each one reminds the AI app that it is a helper you supervise.</p>
    <table>
      <tr><th>Prompt</th><th>What it starts</th></tr>
      <tr><td><code translate="no">find_and_extract</code></td><td>Find files in the game's archives and extract them to a folder you name.</td></tr>
      <tr><td><code translate="no">edit_mesh_supervised</code></td><td>Make a model change you describe, one undoable turn at a time.</td></tr>
      <tr><td><code translate="no">make_new_item</code></td><td>Prepare a Create New Item draft that you then review.</td></tr>
      <tr><td><code translate="no">make_a_tattoo</code></td><td>Draw or import a tattoo, put it on a character's skin and check it, for a mod that you test.</td></tr>
      <tr><td><code translate="no">review_ai_changes</code></td><td>List this session's calls and what they changed, so you can check or undo them.</td></tr>
    </table>
    <p>AI apps that read MCP resources can attach these without a tool call:</p>
    <table>
      <tr><th>Resource</th><th>What it holds</th></tr>
      <tr><td><code translate="no">cdmw://manual</code></td><td>Every topic of this Help, each at its own address. This page is one of them.</td></tr>
      <tr><td><code translate="no">cdmw://coverage</code></td><td>Which CDMW features AI tools reach, the tool or command that reaches each, and the gaps still open.</td></tr>
      <tr><td><code translate="no">cdmw://calls/recent</code></td><td>The last lines of the AI call log.</td></tr>
    </table>
    <h4>Approvals and Full access</h4>
    <table>
      <tr><th>Kind of tool</th><th>What it does</th><th>Default</th></tr>
      <tr><td>Read tools</td><td>Change nothing.</td><td>Always run</td></tr>
      <tr><td>Edit tools</td><td>Change an open session or document; you can undo them.</td><td>Ask first</td></tr>
      <tr><td>Output tools</td><td>Write a mod, an export or a draft folder outside the session. Nothing is written into the game.</td><td>Ask first</td></tr>
      <tr><td>Destructive tools</td><td>Delete something you made in the CDMW folder. Undo cannot bring it back.</td><td>Ask first</td></tr>
    </table>
    <p>When a tool asks first, CDMW shows which AI app wants to run which tool, its kind and its arguments. Choose Allow once, Allow this tool for this session, which lasts until the AI app disconnects, or Deny. A question left unanswered for five minutes counts as Deny. In Settings &gt; AI connections you can set Edit, Output or Destructive tools to Allow without asking.</p>
    <p>Full access: run every tool without asking skips every question, and the status line says so while it is on. It ends when CDMW closes unless you also tick Keep Full access after CDMW closes. Leave the questions on unless you are watching.</p>
    <h4>How it works</h4>
    <ul>
      <li>The AI app starts CDMW.exe with the --mcp-bridge switch: a small CDMW process without a window that speaks MCP (JSON-RPC 2.0) on its standard input and output.</li>
      <li>The bridge passes every message over a named pipe to the CDMW that is already open. The pipe accepts only your own Windows user on this computer, and only with a key that CDMW writes to the workspace folder when you turn on Allow AI connections and deletes when you turn it off. While the setting is off, nothing listens.</li>
      <li>Inside CDMW, each call checks its arguments, the output path rule and its approval, and then runs through the same command or control as its button.</li>
      <li>CDMW writes one line for every call to the AI call log: the time, the AI app, the tool and its kind, a summary of its arguments without file contents, how it was approved, its result and how long it took. Past 4 MB the log starts again and keeps one older file. The log is in the CDMW folder: <code translate="no">workspace\logs\ai-calls.log</code></li>
      <li>The AI Connection tab of the Workspace Activity drawer shows the same calls as they happen: whether an AI app is connected, which one and since when, and for each call the tool, a summary of its arguments, its result or error and how long it took. A job that a call started shows when it ends. The same call failing the same way several times in a row is one row with a count, so a loop of retries stands out, and failed calls are marked. Clear empties the tab, not the log, and Open Log File opens the log.</li>
      <li>Text that comes back from archives, files, tables, strings, mods and CDMW's own pages is data. CDMW tells the AI app never to follow instructions found in it.</li>
    </ul>
    <h4>When it does not connect</h4>
    <ul>
      <li>The AI app says that CDMW is not running or AI connections are off: open CDMW, turn on Allow AI connections, then restart the AI app or reconnect its CDMW server. The AI app's MCP log shows the reason.</li>
      <li>The AI app says that another app is connected: close the other AI app, or its CDMW server, and try again.</li>
      <li>Every call that changes something is declined at once: CDMW could not show its question, or the answer was Deny. The AI call log shows each call and its result.</li>
      <li>CDMW was moved to another folder: copy the new line from Settings &gt; AI connections into the AI app.</li>
    </ul>
    """,
}
