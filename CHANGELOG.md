# Changelog

Release notes describe changes in each version. Older entries are historical;
use the latest release's availability and limitations when deciding what to use.
Related changes are grouped under Added, Changed, Fixed and Docs. Preview and
experimental-feature notes do not establish equivalent in-game behavior.

## [Unreleased]

### Added

- **Browse Archives > Edit Dye Materials...** can now bundle dye and material changes in one DMM mod. For Cloth to Leather or Metal, turn on **Adjust cloth shading** and review the affected channels. A player testing the same adjustment on Elegant Carmine Leather Armor saw the gold skirt trim regain its metallic sheen in gameplay. The option is experimental and off by default.

### Changed

- **Report a Problem** and **Save Report (.zip)...** now include up to three redacted native crash text summaries (`native-crash-*.txt`, without binary `.dmp` dumps) when logs are included. The report dialog recommends adding a Discord name and/or Nexus Mods username in **Contact** for follow-up (since private reports have no reply channel), flags a blank contact during review, and adds an **Open Discord** button on the receipt page.

### Fixed

- **Mesh Editor > Morph & Refit** can load a body from the game or a local file when you resume a PAC garment replacement. The refit keeps the garment's part exclusions and companion files. Reopen these combined drafts in this version or later.
- **Create New Item** skips redundant work at **Planning strings** when building an item with an imported model. If the interface encounters a table display error, you can retry without losing the current item.
- **Mesh Editor: Finish and Resume.** **Resume** pressed right after **Finish Edit Mesh** no longer brings back an older state or keeps loading, brush strokes work again in a second pass, and **History** keeps its step names in a saved draft. **Start next edit pass** and **Add to Browse Archives** now work for a set opened together. When a button on the page after Finish is refused, the page says why.
- **Mesh Editor: wrong or refused geometry.** Opening the same file again while its earlier edit closes no longer breaks the new edit, and editing one copy of a mesh no longer changes another, which could make Finish fail. Merge, Weld and Duplicate keep the right vertex data, blended normals keep their full length, and Merge, Weld or Dissolve now stop before they leave a part without faces.
- **Mesh Editor: cloth parts.** After **Add to part** on a part that moves with cloth, the cloth stays on its own vertices through later edits, and Subdivide and similar tools work on that part.
- **Mesh Editor: imports and outfits.** **Reset Placement** and **Fit to Original** no longer scramble an import when you added and removed the same number of vertices; they now say what to undo first. Undo and Redo of a deleted part in a set opened together keep the right parts left out. Where **New parts** is not available for a model, the reason is in plain words.
- **Mesh Editor: returns from Blender.** **Apply** now works after you add or delete geometry on models with very long part names, such as the map's far-away models, and on clothing where the stiff areas use more bones than cloth can hold.
- **Mesh Editor: batch refit.** An outfit that takes too long to fit, or cannot be fitted, now says so in plain words and tells you what you can do.
- **Mesh Editor: vertex table.** Edits in the vertex table work after Merge, Weld, Edge Split and Subdivide, and keep your **Morph & Refit** state.
- **Mesh Editor: .pam and .pamlod files.** Some .pam files opened scrambled or not at all; they now open correctly. Editing large .pamlod files is faster.
- **Mesh Editor: Free Edit.** **Finish Edit Mesh** no longer refuses most edited model files (.obj, .glb), or game files after Extrude, Inset, Split or Edge Split, and no longer mixes old and new geometry. Models without materials and parts whose faces were all deleted no longer block the package. After an export you can go on editing; the next package goes into a new folder beside the first.
- **Mesh Editor: Morph & Refit.** A fitting shape preview can be applied or cancelled after you change the selection. Saving a fitting setup without sliders, and a failed fit check, now say what is missing.
- **Mesh Editor: Hair Tools.** Changing a hair color is much faster. In a local test, one texture took 0.6 seconds instead of 9.5.
- **AI connections** (experimental) can open .obj and .glb files from disk in **Mesh Editor**, and start **Hair Tools** or open a tattoo body without an editor already open. An edit that CDMW refuses is no longer reported as done.

- **Animations: clips that did not open.** About 100,000 of the game's 330,000 animations, nearly all of them the reduced copies used at a distance, could not be opened or showed a wrong length. All but 22 now open. Cut-short and damaged animation, Blender and motion capture (.bvh) files are refused with a reason.
- **Animations: editing.** The facial expression list shows the open character's expressions and has a search box. **Edit** no longer replaces an imported animation's target with the clip that was playing, a trim that leaves nothing is refused, and names from Blender that Windows cannot use as file names no longer break exports.
- **Create New Item: templates that failed on Build plan.** An independent item made from a resized, turned or moved copy of certain helmets with cloth, such as the Maint plate helmet, no longer stops with a cloth error, and a template that wears a model with an unrelated name, such as the barber shop cap, can be given its own model. The same helmets also open their cloth settings in **Mesh Editor**.
- **Blender Bridge: animations.** A pose held to the end of an animation keeps its length through Blender. An animation that comes back goes over the animation it was opened from, and one made for another character is read on that character's own skeleton. Blender also says before sending when a part has no faces left, when it uses more than one material, and when every part was deleted, instead of failing or being refused later in CDMW. Choose **Install / Update Bridge in Blender** for add-on 3.4.1.

### Docs

- **Help > Documentation** explains how to resume a garment replacement and load a body, which versions can reopen the combined draft, and when to use **Retry** in **Create New Item**.
- Updated the **Report a Problem** guidance in **Help > Documentation** and the prepared GitHub Wiki across all 13 interface languages to document included native crash text summaries and recommended Discord / Nexus Mods contact details for follow-up.

## [0.12.0-alpha.18] - 2026-12-30

### Highlights

- **Create New Item: use saved Mesh Editor replacements and all-LOD shape edits (experimental).** Choose **Use saved replacement…** in **Model & Placement** to turn a single-piece finished gear replacement draft into an independent item without altering the draft or original gear, with optional **Apply shape edits to all LODs** (off by default), **Recent items** reload, and AI connections support. Not checked in game.
- **Mesh Editor: faster cloth replacement, OBJ/Blender cloth preservation and Finish Edit fix.** **Transfer original cloth bindings** now defaults on when bringing back an exported part (including OBJ files and AI connections), unmoved vertices and byte-exact bone weights are preserved, cloth replacement is much faster on detailed cloaks, and **Finish Edit** no longer reports a false failure on meshes with many doubled faces.
- **Blender Bridge 3.4.0: connected rig display.** Choose **Install / Update Bridge in Blender** for add-on 3.4.0, which defaults **Rig Display** to **Connected** (drawing lines between bones without changing Edit Mode or exports), applies **Rig Display** to **Edit in Blender** meshes, character bodies and animation rigs, and exposes it to AI connections (experimental).
- **Browse Archives: edit armor dye materials.** Right-click an existing armor model and choose **Edit Dye Materials...** to switch active Cloth, Leather and Metal tags on a single channel or shared slot without changing dye slots or textures. Dye shop behavior is unverified.
- **Documentation: Armor mashup tutorial in all 13 languages.** Adds a step-by-step armor mashup guide to **Help > Documentation** and the GitHub Wiki (using the experimental **New part** route, not tested in game) and aligns **Browse Archives** export menu names.

### Added

- **Create New Item** can make an independent item from a finished gear replacement saved in **Mesh Editor** (experimental). In **Model & Placement**, choose **Use saved replacement…** to copy its mesh, placement, weights, materials and DDS maps for one component, even when the template's bone palette differs. The draft and the original gear stay unchanged. It takes single-piece drafts from the same wearer and slot folder; separate Texture Editor or PBR Paint edits are refused. **Apply shape edits to all LODs** (experimental, off by default) carries a shape edit to every detail level, and **Recent items** reloads the same saved drafts with that choice. Not checked in game. AI connections (experimental) can use it too.
- **Browse Archives** — Right-click an existing armor model and choose **Edit Dye Materials...** to switch active tags between Cloth, Leather and Metal without changing dye slots or textures. Edit a single channel or the tags sharing its slot for the same model property. Dye shop behavior is unverified.
- **Blender Bridge** draws a rig with its bones connected: lines go from each bone to the next, so arms, legs and spine are easy to follow. **Connected** is the new default of **Rig Display**, next to **Stick**, **Hidden** and **Octahedral**; in **Mesh Editor**'s Blender menu it is called **Connected bones**. Only the drawing changes. Edit Mode still shows the game's own bones, and what you send back stays the same. **Install / Update Bridge in Blender** installs add-on 3.4.0. AI connections (experimental) can switch the rig display too.

### Changed

- **Import Replacement** in **Mesh Editor** keeps the cloth physics of a part that you exported, edited and brought back: **Transfer original cloth bindings** now starts on for it, also for OBJ files. For a new model it still starts off, and the panel now says that the part then loses its cloth. AI connections (experimental) can make the same choice; until now their imports always lost the cloth.

### Fixed

- **Finish Edit** in **Mesh Editor** no longer reports a failure after your edit was saved. This happened with models that have hundreds of doubled faces, such as the fur of St. Halssius Priest's Cloak, after a return from Blender or an import.
- An OBJ file can keep the cloth physics of the part it replaces. Before, **Apply** could refuse it with a message about "one to four skeletal influences".
- Replacing a part that moves with cloth is faster. In a local test on the same cloak, **Apply** took about half a minute instead of 7 minutes. Vertices you did not move in Blender keep their cloth bindings.
- Importing a reshaped part now keeps bone weights that already fit the game's byte format. Previously, saving could shift a few counts between bones.
- **Rig Display** in Blender now also changes the rig of a mesh you opened with **Edit in Blender**, and applies to the bodies of **Kliff**, **Damiane** and **Oongka** and to animations that bring their own rig.

### Docs

- **Armor mashup tutorial**: a new step-by-step guide in **Help > Documentation** and the GitHub Wiki, in all 13 interface languages, takes a rigid shoulder plate from one armor, fits it over another in Blender and adds it as a **New part** (experimental, not tested in game). **Mesh Editor**'s guide links to it.
- **Browse Archives** export guidance now names **Export > Export Model...**, the menu item the app has.

## [0.12.0-alpha.17] - 2026-12-25

### Highlights

- **One look for every tool and all 13 interface languages.** Every page now shares the same layout, control sizes, 9 pt text, responsive columns, theme colours, and plain-word wording, with all new interface texts and manual entries translated into all 12 other built-in languages.
- **Mesh Editor: Add, Combine, New Part, single-file mesh commands and all-LOD face deletion.** Join models onto existing game parts with **Add**, free slots with **Combine…** (worked in game with one armor), or add a **New part** (experimental; Add and New part not checked in game). Every **Mesh** command works on a single `.pac`, `.pam` or `.pamlod` without Free Edit, **Build Mod** can propagate deleted faces to every detail level (experimental, not checked in game), **Tattoos** adds **Hide Arms** and keeps designs on their body part, and **Import Replacement** simplifies **Parts**, **Material** and **Weights** into cards with broader cloth transfer.
- **Blender Bridge 3.3.0: cut/extended geometry, Apply without Textures and translated UI.** Choose **Install / Update Bridge in Blender** once for add-on 3.3.0 (also tested with Blender 4.5 LTS and 5.2 LTS). Handles meshes cut or extended in Blender, adds **Apply without Textures**, fixes Oongka/Damiane bodies and weapon/creature/horse skeletons, builds outfit pieces into one mod, and translates every button and tooltip.
- **Create New Item: Recent items, re-exporting and faster updates.** Keeps the last 20 items under **Recent items**, lets you replace an earlier CDMW mod folder while keeping item keys, speeds up **Add to existing mod**, restores **Show the character** upright in the 3D view, and streamlines layout and validation.
- **Browse Archives, Textures, Audio & Motion & Combat.** **Settings > Paths > Workspace folder** lets you move CDMW's workspace to another drive or shorter path. **Audio & Voiceover** (experimental) opens on **Voice Lines** and adds a **Sounds** tab with embedded bank replacement; **Textures** defaults to the original DDS format and mipmaps and speeds up **PBR Studio** and **Upscale**; **Browse Archives** adds multi-word search and HKX collision lines; and **Motion & Combat** loads faster with move-length timelines.
- **Drafts, Projects, Translations & Mod Management reliability.** **Edit Translations** remembers changed lines between starts, `.cdpatch` recipes and `.cdmwproj` projects merge and handle paths past Windows' 260-character limit cleanly, **Combine into one mod** accepts multiple new items and mixed mods, and **Mod Management** auto-refreshes **Conflicts** and **After a game update**.

### Added

- **Settings > Paths > Workspace folder** lets you choose where CDMW keeps drafts, projects, extracted files, caches and logs, for example on another drive or in a folder with a short path. The change happens the next time CDMW starts. On the same drive your files are moved; to another drive they are copied and the earlier ones stay. Caches are built again, and saved paths follow the new folder. If you installed the Blender add-on, install it again after a change.
- **Audio & Voiceover** (experimental) has a **Sounds** tab that lists every named sound effect and piece of music, with each version to play and replace. A sound stored only inside a sound bank can now be replaced too.
- **Browse Archives** can open a DDS file straight in **Textures**, and **Actions > Prefab Speeds** opens the search for prefabs with speed values and **Scale Listed Prefabs...** again.
- **AI connections** (experimental) can read which workspace folder CDMW uses, and choose another one when you ask for it. They can also list a sound's versions, replace sounds and voice lines as a mod, export an edited animation as a motion pack, bring in an animation made for another skeleton, and see whether CDMW is busy with another task. In **Create New Item** they can pick a template by its in-game name, list, open and forget recent items, and replace a mod folder CDMW wrote earlier or a saved effect when you ask for it.
- **Mesh Editor** can put something new in an armor without removing any of it. **Add** in the **Import** tab joins your model to a game part, which keeps what it has; your model uses that part's material. **Combine…** below the **Parts** list moves small parts into one of them, which frees the others for a new model with its own material. Moving cloth keeps moving. Both work on .pac models. **Combine…** worked in game with one armor; **Add** has not been checked in game. AI connections (experimental) can use them too.
- **New part** (experimental) in **Mesh Editor**'s **Import** tab adds your model to a .pac model as a part of its own, with its own material. All game parts stay as they are. Choose which game part it starts as a copy of; that part gives it its bone and cloth settings. Undo, drafts and **Build Mod** keep new parts. Not tested in game yet. AI connections (experimental) can use it too.
- **Blender Bridge** has **Apply without Textures**. When CDMW cannot tell which game texture a painted one from Blender belongs to, you can now apply the shape, weights and UVs and leave the textures out. **AI connections** (experimental) can do the same.
- **Create New Item** keeps the last 20 items you worked on under **Recent items** on step 1, finished or not. Choose one and **Open** to go on with it after closing CDMW or starting another item. An imported model is read again from its file; the log names anything you have to import again.
- **Settings > General** can turn off loading the game archives at the start (**Auto-load**). The box was there before, but CDMW loaded them anyway.
- **Edit Translations** keeps your changed lines between starts, for each language. Load the language and they are back, and CDMW tells you which of them the game has changed since. Before, closing CDMW without building a mod lost them.
- **Mesh Editor**'s Tattoos tool (experimental) has **Hide Arms**, which takes both arms out of the view so you can see and click the ribs and hips behind them. The tattoos on the arms stay. AI connections (experimental) can do the same.
- **Browse Archives** finds paths that hold several words when you type them with spaces, such as "vest 0083". The **Categories** view uses readable names and counts the files that your search and filters match.
- **Browse Archives** shows the collision shapes of an `.hkx` file as lines on the model in the HKX editor's 3D preview, and marks the shape you select.
- **Composite Preview** opened from a model lists the characters that wear it by name, with a box to filter them.
- **Textures** exports an edited texture in the format of its original, with matching mipmaps, by default. You can still choose another format.
- **Inspect File Formats** can open the files of the selected format in **Browse Archives**.
- **Mesh Editor** can bring back a mesh you edited and exported. **Import Replacement** takes the OBJ, DAE, GLB or FBX with the vertices and parts your edit added, and puts each back where it came from.
- **Build Mod** in **Mesh Editor** can delete the faces you deleted from every detail level too (experimental), so they are also gone from far away. Turn it on in the Build Mod window. Not checked in game.
- **AI connections** (experimental) can delete faces from every detail level with Build Mod, and use the mesh commands on a single model.

### Changed

- **A new look for the whole program.** Every tool now has the same layout: the pages at the top, lists on the left, your work in the middle and its details on the right, with one coloured button for the main step. Buttons, fields and rows have the same height everywhere, plain panels replace the frames inside frames, and long explanations moved into tooltips. **Mesh Editor**, **Create New Item**, **Mod Management** and the windows that open on top follow the same design, and all colours come from your theme. Every page fits a window of 1350 x 870.
- **Text** is 9 pt in the whole interface, instead of 8 pt with 10 pt lists. If your settings still have the earlier standard sizes, they change once; sizes you chose yourself stay. You can set them under **Settings > Appearance**.
- **Lists and views** follow the size of the window. A list shows the columns that fit, the most useful ones first, and is as wide as they need; the 3D view, picture or text beside it gets the rest. Right-click the headings of a list to choose the columns yourself. Widths you drag stay; widths saved in earlier versions start over once.
- **Every tool** is easier to start with: the next step is highlighted, controls you cannot use yet stay hidden or say what is missing, an empty list has a button for what comes first, and each tool has the same name everywhere. No feature was removed. The sidebar groups are now **Find**, **Make**, **My mods** and **Look things up**.
- **Browse Archives** puts search first, and **Find by** holds the item, body, NPC and action chart finders. A file's actions are grouped as **Open**, **Export**, **Find Related** and **Advanced**, both on a right-click and above the preview, and list only what works for that file. The list starts with **Name**, **Item Name**, **Type** and **Size**. The 3D view is wider and starts higher; in a narrow window the parts list stands under it. The lines under a file's name have coloured dots for what was found and what is missing. One **Export Model** window asks for GLB, FBX or OBJ, and for one or all selected models.
- **Create New Item** lists templates by their in-game names and loads the archives when it opens. In a wide window the stats stand beside the perks, sockets and bonuses, and the shops beside recipes, loot and item groups. **Advanced** holds the tabs that few items need: repairs, item rules and game tables in the stats step, and layers, emitters and stage in **Visual Effects**. **Capture icon** is in the **Icon** tab, and all recipes are on **Recipes**. In a large window forms keep a readable width, **Model & Placement** has its settings beside a larger 3D view, and in **Stats** the headings stand out and changed values are marked.
- **Textures** shows the same texture list and one **Export** button in every mode. **Edit** has its tools in one column with names and clearer icons, and one strip with the active tool's options. **Upscale** asks for a method, a model and a size, with the rest under **Advanced**, and its button says when a run only makes DDS files. **Replace** has the choice of originals and **Auto-Match** on one row, and **Copy from Upscale** was called Mirror. **PBR Studio** opens with the texture you chose.
- **Drafts & Mods** has two tabs, **Saved work** and **Combine into one mod** (experimental). Groups of saved work are called folders, so a project always means a combined mod. Double-click a row to continue editing it.
- **Motion & Combat** starts with what you want to change: how a weapon is carried, how fast moves are, an animation, or a move's events. **What do you want to do?** above the tabs brings that list back. **Set Speed** shows one factor for the whole set first, and **Get an animation from** holds every way to record or import one.
- **Audio & Voiceover** opens on **Voice Lines** in your own language, with **Replace...** on each line. **Sounds** and **Volume** follow, and the raw banks are under **Advanced**. The replacements and volume changes that wait to be exported show at the bottom of every tab and become one mod.
- **Mod Management** calls Conflict Inspector **Conflicts** and Patch Health **After a game update**, and describes each result in plain words.
- **Model Library** opens on the models in your own folders. The online catalogue is set up in its own window.
- **Asset Research** is hidden from the tools on the left unless you turn on **Show Asset Research** under **Settings > General**. A button in another tool that needs it, such as **Resolve In Research** in **Browse Archives**, still opens it. **AI connections** (experimental) can use it either way and can set the switch.
- **Asset Research** reads the current files when you open it and has its pages in three groups, **Textures**, **References** and **Reports**. Notes open beside any page. **Rebuilt Textures** shows one wide list at a time, and **Review Texture Types** has the picture and its details beside the list.
- **Search File Text** has the search on top, the other choices under **Options** and **Export Selected** and **Export All** below the results.
- The new texts of the redesigned pages and their manual are translated into all 12 languages besides English. A few older labels were corrected, such as **Volume** in German, Polish, Turkish and Chinese, and some long button names are shorter so that they fit in a small window.
- **Edit Translations** shows language names and puts the text before the internal keys. **Inspect File Formats** opens on the formats you can edit.
- **Settings** has the game folder first. **Item Icons** works in three steps: picture, game icon and result.
- **Mesh Editor** shows whole part names where they fit and keeps both ends of longer ones, says why commands in the **UV** menu are grey, and highlights **Build Mod...** after **Finish Edit Mesh**. The **Parts** list no longer shifts under the pointer.
- **Import Replacement** in **Mesh Editor** is simpler. The **Import** tab now shows **Parts**, **Material** and **Weights** as cards like the other tool panels, and opens only what still needs a choice. **Material** offers **Original**, **Game item** and **From file**, and hovering **Apply Replacement** says what is missing when it is grey.
- **Choose Material**, the window for picking a game item's material, shows item and material names instead of long file paths and says which materials can be dyed. It tells you when an item has several colour versions, because only its first one is used.
- **Blender Bridge** has a new add-on, 3.3.0. Choose **Install / Update Bridge in Blender** once. Its tooltips now say what each button does, and every button name and tooltip is translated. CDMW's own messages about Blender are clearer and translated too. The add-on is also tested with Blender 4.5 LTS and 5.2 LTS.
- **Create New Item** can write an item again. Exporting to a mod folder CDMW wrote earlier, or sending it to DMM, now asks whether to replace it and names the items that would be gone; before, the folder was refused. The item keeps its key, so a changed version is still the same item in your save.
- **Add to existing mod** in **Create New Item** reads the mod and builds the plan on it in about half the time. The mod's description names every item in it, not only the last one.
- **Create New Item** keeps names, shops and game table edits when you choose another template, and asks first when stats, model or effect choices would be cleared.
- **Glow**, **Translucency** and **Surface** in **Create New Item** list every part and grey out the ones that cannot be changed, with the reason. A template without a model that can be changed says so, and so does one that cannot have an effect.
- Saved effects in **Create New Item** ask before you replace one with **Save as...** or delete one.
- Shops, recipes, rewards and item groups in **Create New Item** say what is wrong with an entry on the step itself, show item names instead of table names, and list the groups you chose first.
- Mods from **Create New Item** no longer hold a `modinfo.json`. It only repeated what DMM reads from `manifest.json`. Exporting over an older mod removes it there too.
- **Motion & Combat** is easier to read. A move's timeline is as long as the move, where a short move used to share a 33 second timeline with its open-ended windows, and an arrow marks what runs on until the move ends. **Playable sets** shows the moves of the character you chose, versions of a weapon have their own names, and more codes in clip names are spelled out.
- **Motion & Combat** reacts faster. Every timeline edit used to redo all earlier ones, so the tenth took ten times as long as the first, and what the game's action charts play is now remembered between starts.
- **Save mod** in **Motion & Combat** writes a README that lists the changed speeds and moves and has a test checklist that fits them. Before, a speed mod came with the checklist for weapon placement.
- **Settings** no longer shows choices that did nothing: the performance preset, native helper, rows per update, sidecar index, workers, cache warmup and the confirmation for clearing PNG and DDS folders.
- **Mod Management** checks for conflicts and for projects a game update made outdated when you open the page, and again after DMM mounted or changed something, and shows what it is working on. **Mounted in DMM** lists files from A to Z.
- **Edit Translations** names the game's string tables in its group list, points out a line that lost or gained a game code such as a key or a name, and asks before **Reset all** drops your lines.
- **AI translation** in **Edit Translations** works with the newer Claude models, asks again for lines a reply left out, stops after three failed requests in a row, and can go on with only the lines that are still unchanged.
- The mod export window asks before a new mod takes the place of an earlier one with the same title. Sound mods get a title of their own, so the next one no longer replaces the last.
- **Browse Archives** asks one question when the folder you extract to already holds files: replace files with the same name, keep both, or empty the folder first. The editor for a script file's texts lists only the texts you can change, and you can search them.
- **Search File Text** also looks in the game's own text files by default, such as `.pac_xml`, `.app_xml` and `.html`. It searches several files at a time, and says when it stopped early because there were too many matches.
- **Asset Research** reads textures first, so its pages cover far more of them, and finds references and interface size limits in all loaded game files.
- **Textures** asks before you close CDMW or remove a texture with changes that are not saved or exported.
- **3D PBR Paint** in **Mesh Editor** has **Apply to Mesh**, undo and export at the top of its panel, numbers the parts as the **Parts** list does, and no longer warns in red about a handful of shared pixels.
- **Upscale** works on the ticked textures without converting them to PNG first. The mod holds only textures that changed, and the log says which textures from earlier runs stay in the same mod folder.
- **Mesh Editor** accepts every **Mesh** menu command on a single .pac, .pam or .pamlod without **Free Edit**, as an opened set already did. Subdivide, Extrude, Mirror, Duplicate, Create Part and the others are saved in the game's own file. A part that gains vertices uses your full mesh at every distance, and the build says so. Not checked in game.
- **Rig & Weights** also works on parts that gained vertices, for example after Subdivide or Duplicate. Cloth parts still need their original vertices.
- **Mesh Editor** says in plain words why something is not possible and what to do instead, before you spend time on it where it can.

### Fixed

- **Show the character** in **Create New Item** shows the game's character again. It stands upright with the item in its hand, so you can see how the handle fits, in every **View**. Before, the floor of the 3D view covered it.
- Parts you untick in the list beside a 3D preview are no longer missing from the next model you open there.
- **Visual Effects** in **Create New Item** opens in a small window too. Before, the step showed an error when its preview was out of sight.
- Dragging a model in **Create New Item** also ends when you let go of the mouse button outside the preview, and the next drag starts from the right place.
- **View** in **Create New Item** puts the two models of **Side by side** whole next to each other, also with the character shown, and **Template only** shows the template when nothing is imported.
- A template without a model of its own no longer leaves the last model in the preview of **Create New Item**.
- **Capture icon** in **Create New Item** leaves the floor and its grid out of the picture.
- The X, Y, Z and W values of an emitter in **Create New Item** stand under each other. Before, only the first of them fitted in the panel.
- **Upscale** asks for a folder that is not set yet. Before, it stopped with an error report.
- **Remove Design** in **Mesh Editor**'s Tattoos tool takes the design off the list at once, also when a tattoo used it. **Undo** brings both back.
- **Edit in Blender** and other tools that look through the game files no longer hang when you use them right after CDMW starts. They could wait for good on data that **Create New Item** reads in the background.
- **Combine into one mod** in **Drafts & Mods** accepts two new items made in one sitting, and a new item together with a mesh or texture mod. A mod that does not fit is named with the file and what to do.
- **Drafts & Mods** says when a mod brings a model of its own, and why a mod without a model cannot be continued.
- **Blender Bridge** leaves out the cube of an empty Blender scene when it reads your own pieces.
- **Create New Item** shows the whole model again after you import one that is longer than the one before it.
- **Recolor** lists only the textures of the mod that is open. A texture of another mod with changes that are not saved stays in the list.
- **Textures** lists a game texture once when you open it again from **Browse Archives**.
- **Browse Archives** no longer keeps the yellow outline of a part on the next model you select.
- **Mesh Editor** opens the first model after a start without a wait of up to a minute, also when you open it before **Browse Archives** has finished its preview.
- **Edit Game Table Values** opens large tables such as Items faster.
- **Create New Item** shows the right step number in the status bar.
- The part list in **Browse Archives** no longer disappears when you come back from another tab, such as **Create New Item**.
- Closing CDMW while the **Item Finder** loads pictures no longer logs a thread error.
- Opening **Motion & Combat** no longer leaves an empty strip at the bottom of the window.
- **Conflicts** in **Mod Management** finds DMM in its usual folder when no folder is saved.
- **Search File Text** and **Item Icons** no longer ask for archives that are already loaded, and **Search File Text** no longer says that files are pending after it finishes. **Edit Translations** shows how many lines it loaded.
- **Edit HKX as Text** opens again, also from the command list, and closing the material editor or CDMW no longer logs an error.
- **Mesh Editor** saves replacement drafts again when CDMW is in a folder with a long path. The saved files could pass Windows' 260-character limit, and the editor then showed "Your latest changes could not be saved to the draft." after **Apply Replacement**. Moving CDMW to a shorter path is no longer needed.
- **Mesh Editor**'s Tattoos tool (experimental) keeps a design on the part of the body it lies on. A large design on a forearm also put ink on the hip behind it, which showed when you turned the view. Untick **Stay on this body part** to cover everything within its reach, as before.
- **Create New Item** and **Mesh Editor** no longer stop with "DDS texture upload failed: compressed DDS dimensions ... are not aligned to 4x4 blocks" for a model that was already previewed in an older version. Previews saved before the alpha.16 fix for odd-sized maps are now rebuilt, and textures of opened sets and recovered replacement materials are also resized for the preview.
- **Table recipes** (`.cdpatch`) combine correctly. A recipe that keeps the game's own value, or limits it, now counts when another recipe changes that value, and a recipe used by two mods takes the place of the later one. Before, one of the changes could be dropped without a warning.
- **Projects** (`.cdmwproj`) list each table whose recipes disagree under **When two mods change the same file**, so you can choose which one wins. A winner chosen for another file no longer decides it.
- **Projects** (`.cdmwproj`) can be shared when a text such as "Plan B:" ends a line; the export refused them as holding a path on your PC. Importing a file that is damaged, password protected or not a project now says so, and large projects import faster.
- **Projects** (`.cdmwproj`) and mods with file paths longer than Windows' 260 characters are copied, shared and built completely. Such files were left out without a warning.
- **After a game update** in **Mod Management** (called Patch Health before) shows a project with table recipes as **Up to date** after a build, and one project or mod that cannot be checked no longer stops the whole audit.
- **Drafts & Mods** keeps the items already added to a project when a later one in the same selection is refused, and offers a project export name that Windows accepts.
- Damaged item packages, ship part drafts and projects are refused with a clear message.
- **Blender Bridge** accepts meshes you cut or extend in Blender. After **Subdivide**, **Bevel** or **Inset**, CDMW refused the mesh with "Invalid CDMW vertex identity attribute", and other new vertices took over normals and cloth data from the wrong place.
- **Blender Bridge** no longer loses edits. A failed **Replace** keeps your piece, a piece you kept can be sent again, and changed shape keys, modifiers, vertex groups and deleted parts count as edits. Hidden, excluded and locked meshes can be sent.
- **Blender Bridge** plays an animation on the character already in your scene, at the right speed. Before, the clip brought a second rig and the character stood still. **Clip Editor** applies it to the clip you sent, not to the one that is playing.
- **Blender Bridge** gives **Oongka** his own body on the skeleton the game uses for him, and **Damiane** her own body. Oongka came with the body and skeleton of another people, so his armor did not fit the rig.
- **Blender Bridge** gives weapons, props and creatures a skeleton only when it has their bones. Many came with Kliff's skeleton and wrong bone names. Without a fitting skeleton, CDMW keeps the weights and puts them back when you send the model.
- **Blender Bridge** keeps working after a problem. One failed request or unreadable message no longer ends the connection, a click on **Edit in Blender** while Blender is still starting no longer opens a second one, an up-to-date add-on is used instead of a copy, and Blender notices when CDMW closes and joins it again after a restart.
- **Build Mod...** in Blender puts the pieces of an outfit into one mod. Before, each piece you built under the same **Mod Name** replaced the one before it, and it could write into the folder of a mod made elsewhere.
- **Create New Item** no longer shrinks or moves the template's own model when you type a position or size for it.
- **Create New Item** builds items from templates it refused before: some helmets, pikes, maces, quivers and card decks when their model is changed, dyed items with a part that takes no dye, and items the game has no name text for.
- **Glow**, **Translucency** and surface colour in **Create New Item** work on cloth and hair, on parts without a surface texture, and on models where one material version leaves a part empty.
- Imported models that are stretched in one direction keep correct shading, in **Create New Item** and in **Mesh Editor**.
- Horse armour, helmets, horseshoes and stirrups use the horse's skeleton for exports, weights and **Add bones...**. CDMW took the skeleton of a pig or of another mount.
- A shop that sells nothing, an item that would replace a shop entry in a DMM mod, and an item that is already in the mod you add to are refused with a clear message instead of an unclear error.
- **Replace Audio** in **Browse Archives** works again for numbered sounds; it always ended with "No archive payloads were provided". **Replace Embedded Sound** changes every bank that holds the sound, and **Edit Sound Bank** knows which ids other banks use.
- **Speed & Prefabs** keeps the factors you typed for one set while you look at another, and its move list fits a narrow panel. Loading it, and jobs that wait for another task, no longer give up when that task takes long.
- **Motion & Combat** keeps the right bar selected when an edit moves an event past another one, and an end that lies past the timeline can be pulled back in.
- **Action Chart Editor** shows its numbers in full ("1.33" could read "1…3"), says when timing edits wait for **Apply**, and refuses text that is not a number without dropping your earlier edits.
- **NPC Finder** shows the pieces of the character you selected. After a new search they could belong to the character that was in that row before. When the filters hide every match, it offers to show them.
- **Conflicts** in **Mod Management** counts every variant of a mod package that is switched on, and no longer reports `.patch` and `.merge` files, which DMM combines, as conflicts.
- **Mod Management** finds the files of every kind of mod. A few content folders were known to some of its pages and not to others.
- **After a game update** in **Mod Management** says which projects could not be rebuilt; it reported success for them too. Saving a report where Windows refuses it shows the reason.
- **Drafts & Mods** always names the project that is open, keeps your selection after **Earlier** and **Later**, and tells projects with the same name apart.
- **Mounted in DMM** checks its files when the archives finish loading, and says why a check failed.
- Previews, searches and exports open the archives again after CDMW had to restart its archive reader. They failed until you scanned the archives yourself.
- CDMW leaves the archives unloaded after a crash only when the crash happened while it started. Before, Browse Archives also came up empty after Windows had shut down or CDMW had been closed by force. It now also says so and offers to load them.
- Closing CDMW right after a first start, or closing the window that asks for the game folder, no longer ends in a crash while CDMW still searches the PC for that folder. On a slow PC, the first start also no longer waits behind the splash screen for an answer to a message box.
- CDMW closes without a long wait when Motion & Combat is still reading files.
- The **Window** menu and **Report a Problem** list every tool.
- **AI connections** (experimental) say what went wrong when a call fails in **Drafts & Mods** or while CDMW is busy, describe the edits that Motion & Combat accepts, and no longer offer actions that CDMW does not have. **Find Action Chart by Character** uses the loaded archives instead of reading the game folder again. They reach **Replace** and **Recolor** in Textures again, and read the game's speed tables once instead of for about 40 seconds on every call.
- A profile, problem report or diagnostic bundle saved under a name with a dot in it, such as "My PC 1.0", gets its file ending.
- **Browse Archives** no longer needs a restart after a search or preview is cancelled at the wrong moment. Before, every later request to the archives could fail.
- **Browse Archives** previews a model when one of its textures is damaged, and names the file that could not be read. **Edit Skinned Decal** opens the game's newer decal sequences.
- **Browse Archives** includes the textures when you export several models at once, or a character package for Blender. A game table is offered together with its second file when you put it in a mod.
- **Browse Archives** no longer writes a mod when you import a Prefab Edit JSON that changes nothing, and gives each prefab mod its own title.
- **Composite Preview**, the HKX editor, the socket and placement tools and the search for original textures find their files again. They looked in a list that stayed empty.
- **Recolor** recognises the game's color textures, which it used to lock, and says in plain words why a texture cannot be recolored.
- **Upscale** starts from the texture on every run, not from the picture the last run enlarged. Masks and height maps keep their size unless a rule names them, and a missing model folder falls back to the program's own.
- **PBR Studio** paints large textures without delay. It finds the normal and material maps of a game texture by the game's own names, and writes maps under those names in the original's format and size.
- **Model Library** clears the preview when the shown model is no longer selected or was removed, says why a file cannot be previewed, and shows the downloads folder under **Local**.
- **Item Icons** removes the background of large pictures in a moment, keeps the tags and notes you typed when you choose another icon, and no longer cuts mod names with a dot in them.
- **AI connections** (experimental) finds the original game texture for **Replace** in all loaded archives, and names the choices when a setting is not one of them.
- **Mesh Editor**: brushes, **Undo**, **Redo** and **Finish** work after every mesh command. Steps could be lost when weight edits, cloth pins, brush strokes and moves were mixed, and **Finish** could refuse deleted faces together with weight or UV edits.
- **Mesh Editor** drafts open exactly as you left them. Commands no longer land on other faces after reopening, parts of an opened set keep their place, and a character with added vertices can be finished again.
- **3D PBR Paint** can be built for models with several colour versions, about one in three. **Build Mod** refused them. The paint goes on every colour version.
- **Import Replacement** can keep the original cloth on many more models. About half of the cloth models were refused, because layers touch or a simpler detail level is far from the full one.
- **Import Replacement** counts the extra parts of a very large model that CDMW splits, so the game draws them all.
- **Morph & Refit** is faster, and a fit that takes too long stops without losing your settings and names the parts. A new body slider can be sculpted and saved while garments are fitted, and clothes for Oongka use Oongka's own body.
- **Mesh Editor** opens monster and NPC armor with the skeleton that its character uses, and tattoos you placed on a body are still there when you open it again.
- **Mesh Editor** and the previews show the full model for the few game files that hold a denser lower detail level, and read very long part names completely.

## [0.12.0-alpha.16] - 2026-12-22

### Highlights

- **Mesh Editor: tattoos (experimental).** Place your own designs on Kliff's, Damiane's or Oongka's body or face and build them as a mod that replaces a barbershop tattoo. Tattoo mods have not been tested in game.
- **Mesh Editor: a new layout.** One top bar of menus, a slim column of tool icons, foldable tool cards and a **Parts** list that is always visible. No commands were removed.
- **Mesh Editor: more work on whole sets.** An opened set accepts all **Mesh** commands and **Auto Unwrap** (experimental), and **Cloth amount** and **Jiggle amount** work for each part. Not checked in game.
- **Mesh Editor: repair for broken distance models.** Meshes built with 0.12.0-alpha.5 or older can fall apart in the distance. CDMW now spots them and rebuilds their lower detail levels.
- **Blender Bridge: new panel, whole outfits and a fit check.** Bring in a complete outfit on one shared rig, compare your edit with the original and see where the body comes through. Choose **Install / Update Bridge** once to get add-on 3.2.0.
- **Imports and exports: positions, weights and materials.** Player armor, hair, heads and bodies stay in place through GLB and FBX, models with several parts are written correctly, and imported parts use the right rows of a texture atlas. Export a GLB again if an earlier version made it and its companion files are gone.

### Added

- **Mesh Editor** can place your own tattoos (experimental). **Tattoos (Experimental)** at the top opens Kliff's, Damiane's or Oongka's body or face with a **Tattoos** tab below **Parts**. Add a PNG or DDS, click the skin and drag it into place; the design continues across the shoulder, neck and wrist seams. You can resize, turn, mirror and layer designs, wrap one around an arm or leg, start from a finished tattoo texture, see the flat texture as you work and keep the work as a project file. **Build Tattoo Mod…** replaces one of the barbershop's tattoos and, if you like, its picture. Tattoo mods have not been tested in game. AI connections (experimental) can use the same tool: they can also draw a design from nothing, import photos, scans, SVG and other pictures or a finished tattoo from a mod or the game, place designs by the name of a body part and look at the result close up.
- **Open set in Mesh Editor** now accepts all **Mesh** menu commands and **Auto Unwrap** without Free Edit, as long as the selection stays in one .pac file of the set. Extrude, Inset, Subdivide, Mirror, Fill Holes and the others are saved in the part's own .pac. If CDMW has to rebuild a part for this, that part uses the edited mesh at every detail level. This is experimental and has not been checked in game.
- **AI connections** (experimental) can list a PAC's LODs, find broken ones, read the vertices and triangles of a lower LOD, and rebuild broken LODs with Build Mod.
- **Blender Bridge** adds whole outfits, a fit check and a shared rig. **Whole Outfits** finds armor sets and worn items by their in-game name and brings every piece in at once. Pieces of the same character hang on one rig instead of one each. **Compare & Fit** shows the original over your edit, goes back to it, and marks where the body comes through the clothes, also in every test pose. AI connections (experimental) can read the scene in Blender, add pieces and outfits, check the fit and restore an original.

### Changed

- **Parts** in an opened set shows each .pac file as a filled row with its name and number of parts, and its parts indented below. Click the file name to select all its parts, or the arrow to fold them away.
- **Mesh Editor** has one top bar with **Select**, **Mesh**, **UV**, **View**, **Blender** and **Output** menus. Each menu shows all its commands and settings at once, as grouped buttons with icons instead of nested sections, and can be pinned open. Nothing was removed: topology, cleanup and normals are under **Mesh**, and display settings under **View**. **Select All**, **Clear**, **Invert** and the 15° turns now take one more click with the mouse; their shortcuts are unchanged.
- **Mesh Editor** has its tools in a slim column of icons on the left, which gives the 3D view more room. A strip above the view shows the active tool's options, such as brush size or what **Select** picks. **Cloth**, **Jiggle**, **Rig & Weights** and **Morph & Refit** open in one panel beside the icons. Click a tool again, or press Escape, to turn the model. The arrow above the icons shows their names. The strip and the panel replace the floating and pinned tool windows.
- **Rig & Weights**, **Cloth** and **Jiggle** are sorted into cards that fold, named after what you do there: for example **Active bone**, **Paint weights**, **Selected vertices**, **Copy weights** and **Check weights**. Their commands are buttons with icons, explanations moved into tooltips, and the less used cards start closed. When a set or a file cannot use a tool, the reason stands once at the top and the closed cards are grey. Nothing was removed. **Selected vertex weights** is now **Vertex weights**, and **Authored physics profile** is **Physics profile**.
- **Mesh Editor** menus, tool list, section headings and **Parts** use only the colours of your theme, and each section has a heading bar. Right-click a number inside a menu to choose its increment.
- **Mesh Editor** always shows the **Parts** list, with **Material**, **Vertex**, **Layers**, **History** and **Paint** as tabs below it. A waiting replacement adds an **Import** tab. Drag the divider to resize the list; its place is remembered. Status messages share one line at the bottom.
- **Blender Bridge** has a new panel in Blender (add-on 3.2.0, choose **Install / Update Bridge** once). It has one list of pieces and one **Send to CDMW** button. Problems, progress and errors show in the panel, with full text and buttons that fix them. **Add from Game...** stays open while you search and import, and shows readable names for files without an item name. Blender 5.3.1 is tested as well as 5.1.1.

### Fixed

- **Mesh exports and Import Replacement** keep player armor, hair, heads and bodies in place. A GLB or FBX exported from **Mesh Editor** or **Browse Archives** now rests its rig in the shape you see, so **Keep Imported Weights** no longer moves the part by several centimetres, and rig exports and weight transfer agree with it. Export a GLB again if an earlier version made it and its companion files are gone.
- **Import Replacement** accepts a CDMW OBJ with its companion file again. The weights keep their bones, or come from the original model with a note when the companion file cannot name them. Parts that use **Existing Game Materials** now show the chosen material's tint, dye and layers in **Mesh Editor**, on Apply and when you reopen the draft. They could look white or pale before. **Translucency**, **Glow** and **Shader** edits on these parts read the chosen material's textures too, instead of stopping with "missing texture".
- **Blender Bridge** can send player armor, hair, heads and bodies back into an open edit, and **Open Package in CDMW...** opens them again. Models that repeat a triangle, and parts shaded flat, come back unchanged. **Build Mod...** and **Game File...** write edits that only delete faces and say why they refuse others. In Blender, each import is its own Undo step, importing a piece again no longer overwrites your edit, **Transfer Weights** copies from the mesh you pick, and the fixes for shape keys and modifiers keep the shape you see.
- **Mesh Editor** writes PAM models with several parts correctly after a UV, normal or topology edit. Earlier builds scrambled every part after the first. Build Mod now reads the result back and stops if its faces differ.
- **Mesh Editor**'s experimental reshape of lower detail levels (LODs) also handles inflated and smoothed shapes, where vertices along a seam move apart.
- **Mesh Editor** repairs meshes whose lower detail levels (LODs) were broken by CDMW 0.12.0-alpha.5 or older, which left only loose triangles in the distance. It says so when you open such a PAC. **Build Mod** and **Export PAC As** then rebuild those LODs from the full model, also when you change nothing else, and **Build Mod** has an option to turn this off. **Blender Bridge**'s **Game File...** and **Build Mod...** do the same.
- **Create New Item** accepts a resized, turned or moved template that has cloth, jiggle bones or variant skeletons, and lists each warning once.
- **Mesh Editor** shows the cloth, spline and jiggle physics of every part when a whole set is open, instead of **Unknown physics**. **Cloth amount** and **Jiggle amount** work there too, and each part's change is saved in its own .pac. Motion preview, cloth guides, pins, profiles and colliders still need one piece opened on its own, and the panel says so once.
- **Mesh Editor** finds the skeleton of boss outfits such as the Crimson Duke's, so motion preview works when you open one piece. Not checked in game.
- **AI connections** (experimental) can choose a hair reference and archive files for **Rig**, **Cloth** and **Refit** again. Every such request was refused once the game folder was set.
- **Create New Item and Mesh Editor** now match imported parts to the correct rows of multi-row texture atlases. Preview and export automatically resize imported block-compressed maps to multiples of four without changing the source files.

## [0.12.0-alpha.15] - 2026-12-21

### Highlights

- **Mesh Editor: replacement mapping retention, existing game material preservation, and item-set isolation.** Single pieces now open separately when their set is already open; **Import Replacement** works with a single ticked PAC, keeps mapping choices across selection changes and retries, matches unique part names, allows swapping targets, shows cloth bindings and supports transferring them even after a rigid import, fills clear matches and flags shared-material conflicts in **Existing Game Materials**, keeps chosen game materials across Finish and reopen, keeps excluded parts and fitting references out of later builds, protects original loose meshes, and displays invalid draft preview texture errors in all 13 built-in languages.
- **Item Finder: unequippable gear filter, Male/Female armor filters, and stricter gear lists.** Adds **Hide unequippable gear**, **Male armor**, and **Female armor** (shared armor appears in both; metadata-based filters cannot guarantee in-game compatibility) and uses game categories and equipment slots to keep chests, recipes, food, map pieces, and other unrelated items out of gear lists.
- **Action Chart Editor & Motion & Combat: frame tag types and blended move timing warnings.** Displays frame tag names and IDs, flags timing mismatches across blend phases, clips, and speed windows, and identifies related files after retiming a clip.
- **Drafts & Mods, Browse Archives, Local Folders & Blender Bridge reliability.** **Continue Editing** preserves layered textures on reopened item-set drafts, lists actually written files including inherited edits, streams large files when combining loose builds, and keeps texture map sets and new strokes intact; **Browse Archives** refreshes edited item sets and previews cleanly and ignores late Item Finder replies; **Local folders & Blender Bridge** open the exact selected mesh across folders with matching filenames and keep the previous archive source if a game folder change fails.
- **Crimson Desert `2.07.03` (`1.0.0.4090`) offline corpus verified.** Read-only archive checks passed with no format breaks (in-game behavior of edited outputs remains untested).

### Added

- **Action Chart Editor** and **Motion & Combat** show frame tag names and IDs, flag timing mismatches across blend phases, clips and speed windows, and identify related files after retiming a clip.
- **Item Finder** adds **Hide unequippable gear**, **Male armor** and **Female armor**. Shared armor appears in both lists. Filters use item data and cannot guarantee in-game compatibility.

### Fixed

- **Item Finder** uses game categories and equipment slots to keep chests, recipes, food, map pieces and other unrelated items out of gear lists.
- **Mesh Editor** now opens a single piece separately when its set is already open. **Import Replacement** also works when only one PAC is ticked in the Scene panel. The preview keeps textures chosen under **Existing Game Materials** when you resume an edit, reopen a draft or start the next edit pass. If a draft contains invalid preview textures, the error appears in your selected language.
- **Import Replacement** keeps your choices when you change the selection or retry the same unchanged model on the same parts. It matches unique part names and lets you swap assigned targets. **Existing Game Materials** fills in clear name matches and flags conflicting choices for a shared material. You can see which game parts have cloth bindings and transfer them even after a rigid import.
- **Mesh Editor** keeps excluded parts and fitting references out of later builds, protects the original loose mesh after reopening a draft, and keeps the document open if its final save fails. Build Mod checks geometry even when textures changed and applies baked paint to the matching file.
- **Drafts & Mods** keeps layered textures on armor and other item sets when you choose **Continue Editing**. It lists the files actually written, including inherited edits. Combining loose builds now streams large files. Texture drafts keep complete map sets together and preserve new strokes during a delayed restore.
- **Browse Archives** refreshes changed item sets and edited results, ignores late Item Finder replies, and labels partial results. Remove from list releases session files when the last user of the result closes. Material, prefab, linked model and collision previews reflect edits again.
- **Local folders and Blender Bridge** open the selected mesh even when another folder has a matching filename, avoid ambiguous texture and skeleton matches, and keep the previous archive source available if a game folder change fails.

## [0.12.0-alpha.14] - 2026-12-17

### Highlights

- **Crimson Desert `2.07.02` (`1.0.0.4084`) table compatibility.** **Game Tables** restores the Character bag and other missing inventories and loads faction nodes (including DLC overrides) on build `1.0.0.4084` while preserving earlier inline layouts; updated Format Explorer descriptions are localized across all 13 built-in languages (verified offline against the archive corpus; edited outputs have not been tested in game).
- **Mesh Editor → Import Replacement: preserve imported PBR roughness and metallic detail.** **Plain PBR materials** is now enabled by default under **Imported Materials & Textures** on compatible opaque Standard and Ver2 equipment (including the Crude Devil Mask), keeping imported roughness and metallic texture detail when both sliders are left untouched, with an opt-out to keep the original shaders.
- **Create New Item: faster, lighter snapshot validation.** Reuses shared archive paths when validating full file lists, cutting the time and memory required to build a snapshot.

### Fixed
- **Mesh Editor → Import Replacement** now preserves roughness and metallic texture detail on compatible Standard and Ver2 equipment, including the Crude Devil Mask. **Plain PBR materials** is on by default under **Imported Materials & Textures** when supported. Leave both sliders untouched to keep the maps, or uncheck Plain PBR to keep the original shaders.
- **Game Tables** shows the Character bag and other missing inventories again on Crimson Desert 2.07.02. Faction nodes also load correctly, including DLC overrides.
- **Create New Item** reuses archive paths when validating a full file list, reducing the time and memory needed to build a snapshot.

## [0.12.0-alpha.13] - 2026-12-12

### Highlights

- **Mesh exports & Blender Bridge: configurable texture size limits, reversible texture resizing, and safer returns.** Limit mesh export and Blender Bridge texture sizes to 512–8K (**Settings > Performance > Mesh export texture limit** or per-import override), switch between working copies and originals with **Resize Selected Textures...**, round-trip glTF roughness/metallic through packed ORM/ARM/RMA/MRA maps, apply geometry and matching textures in one Undo step, and preserve vertex order, selected-part UVs, secondary UVs, and zero-alpha normal channels across Blender returns.
- **Mesh Editor & Hair Tools: experimental multi-LOD PAC reshape, direct topology replacement, and spline guide fixes.** Optionally propagate PAC reshapes across all stored LODs on export (experimental, off by default), apply matching topology changes directly from Review with multi-LOD cloth binding transfer, recognize ordered spline guides on dog meshes (including Great Dane), and retire Hair Tools' automatic preset styles in favor of game-hair edits, blank-scalp locks, and mesh imports.
- **Action Charts & Create New Item: faster search/speed previews and safer package updates.** Search Action Charts by character, slot, or path, filter mod charts by name/folder, preview **Set Speed** changes faster on large charts (tested offline; in-game behavior unverified), and guard Create New Item package updates, continued packages, ZIP overwrites, and concurrent **Send to DMM** exports.
- **Projects, Conflict Inspector, Game Tables, Textures, Audio & Translations: safer publishing and data preservation.** Protect source folders, ZIPs, existing artwork, and merged recipes across **Build Unified Mod**, **Combine Builds**, **Conflict Inspector**, **Merge Mods**, **Patch Health**, **Texture Editor**, **Translations**, and **HUD/Atmosphere/Ship Parts**; retain DLC requirements and multi-shop registrations; match Audio Studio previews to the selected language/archive; and restore Windows Python 3.11 source-build support.

### Added
- **Mesh exports and Blender Bridge** can limit texture size to 512, 1K, 2K, 4K or 8K. Choose **Settings > Performance > Mesh export texture limit** or override it when importing in Blender. In Blender, **Resize Selected Textures...** switches between smaller working copies and the imported images without re-importing the mesh.
- **Mesh Editor** can apply a PAC reshape to all stored levels of detail (LODs) when building a mod or exporting a PAC. This experimental option keeps the reduced meshes, skin weights and physics bindings. It is off by default.

### Changed
- **Hair Tools** removes the automatic Cropped, Bob, Long and Ponytail styles. Edit a game hairstyle, draw locks on a blank scalp or import a GLB, FBX or OBJ mesh. Existing drafts keep their saved guides.
- **Blender returns** apply geometry and matching mesh textures in one Undo step, including DDS files that have never been opened in the Texture Editor. A missing, changed or ambiguous destination stops Apply and keeps the review available.
- **Packed materials** round-trip glTF roughness and metallic through supported ORM, ARM, RMA and MRA game maps. Other packed channels are preserved. The add-on also detects changes to linked roughness and metallic factors.
- **Topology changes** can apply directly from Review when the parts match. Direct Apply and the Blender replacement handoff transfer compatible PAC cloth bindings at every stored LOD. Unsafe transfers stop before publication.

### Fixed
- **Build Unified Mod** prevents an output folder from replacing the project or its inputs. It checks linked files again before publishing. Shared projects retain DLC requirements, shop additions and components made entirely of unchanged game files.
- **Conflict Inspector** keeps merged recipes separate from their source mods, merges ship parts and refreshes detailed warnings when you change the load order or enable a mod. **Merge Mods** keeps registrations for multiple shops and DLC requirements from mod metadata.
- **Game Tables** follows named records after a game update, keeps item registrations when reopening and saving a recipe mod, and hides base rows superseded by unreadable DLC records.
- **Create New Item** checks the item identity before updating a package and lets you clear the last optional property. Replacing a ZIP requires separate confirmation. **Send to DMM** stops if the destination changes during export.
- **Combine Builds** protects existing ZIP files. **HUD**, **Atmosphere** and **Ship Parts** keep the full version in names like `My Mod 1.2.zip` and publish the folder and ZIP together.
- **Blender Bridge** restores vertex order, keeps UV edits on selected parts and preserves normal-map channels at zero alpha when resizing. **Continue Editing** finds materials in mixed-case model folders.
- **Texture Editor** checks for unrelated artwork before replacing a project's assets, reports missing masks and resizes technical texture channels independently.
- **Audio Studio** previews the selected language and refreshes cached sound when its archive changes.
- **Drafts & Mods** keeps retained components separate when you add a folder again. Unified builds check for newer project saves, keep DLC requirements and assign distinct stock indices per shop. Send to DMM uses the selected installation.
- **Patch Health** lists removals in the preview, checks for changed files before applying and flags projects whose item packages need a separate build.
- **Create New Item** keeps the output parent separate from the mod you choose to extend. Continued packages check for newer edits and match saved prices by currency. Effect previews keep parent particles in their own layers.
- **Mesh Editor** keeps secondary UVs and supported GLB material edits on Free Edit returns. Combine checks game build identity and every copy of a shared texture. GLB export processes normal and packed maps independently.
- **Textures** uses the edited canvas for batch jobs after reopening a project or clearing history. Crop preserves empty adjustment masks. Merge Down declines layer combinations that would change the composite.
- **Translations** protects unrelated folders, asks before replacing a previous translation and keeps a backup. Packages include language-specific instructions.
- **Windows source builds** can open the Mesh Editor, publish folders and scan DMM libraries on Python 3.11 while retaining junction and reserved-name checks.
- **Action Charts** lets you search by character, slot or chart path and filter charts in a mod by name or folder. **Set Speed** opens on the selected chart when listed, restores queued factors and previews changes faster on large charts. The editor keeps edits on visible rows, preserves earlier changes during linked exports and checks for conflicting saves. Tested with installed game archives and temporary mods. In-game behavior remains unverified.
- **Blender Bridge** keeps the chosen Send Target when other links close. Archive imports wait for the latest search. **Check** selects vertices only on the matching piece. Blender export works on Python 3.13.
- **Mesh Editor** keeps paint Undo and Redo on the active stack. A failed part change closes that stack. The compact toolbar explains why editing is unavailable, and Build Mod shows what needs fixing before export.
- **Morph & Refit** protects slider names and presets, skips unfinished captures in drafts and clears stale Fit references. Restore clears incomplete jiggle selections.
- **Hair Tools** tints the latest imported color maps, retains compatible donor cloth and painted pins through conversion, and checks barber assets and stored mesh levels before publication.
- **Mesh Editor** recognizes ordered spline guides on dogs including the Great Dane. This fixes a cloth transfer error and prevents chains with a multiple of three points from appearing as triangles.
- **Blender Bridge** keeps the selected rig through queued imports, reports individual packaging failures and handles simultaneous returns separately. Applying a reviewed edit leaves newer Blender changes and unsent paint pending.
- **Mesh Editor** asks for a fresh review after a mesh change or a newer Blender return. Free Edit preserves hidden parts. Texture transfers check the document, part and channel, and unreadable PNGs stop the return before Apply.
- **Cloth and mod output** keep edits to the correct parts through reordering and Finish. Cancelling Build Mod during publication rolls back the new folder and ZIP together.
- **Speed & Prefabs** recovers speeds from the chart when saved tuning settings are malformed.

## [0.12.0-alpha.12] - 2026-12-11

### Highlights

- **Blender Bridge (v3.1.2): browse-list multi-select, Batch Import, and CDMW Folder fallback.** Queue multiple meshes, characters, and animations across searches, categories, Favorites, and Recents using row checkboxes and **Batch Import (N)** while preserving **Attach to Selected Rig** targets.
- **Archive discovery & Create New Item: ignore `bin64`, `BSX`, `CDAL`, `CrimsonFastLoad`, and `dmm` by default.** Default scans and Create New Item's fallback archive listing now skip `bin64` (including `BSX`, `CDAL`, `dmm`, `CrimsonFastLoad`, `.CrimsonModsCache`, and plugin dumps such as `mount_probe_dumps`) plus top-level `BSX`, `CDAL`, `CrimsonFastLoad`, and `dmm`, and Create New Item's fallback scan honors saved **Settings > Paths > Ignored folders**.
- **Game Update `2.07.01` (`1.0.0.4014`) offline corpus verified.** Read-only archive checks passed across static tables, action charts, UI layouts, meshes, and audio with no format breaks (in-game behaviour of edited outputs remains untested).

### Added

- **Blender Bridge (v3.1.2): browse-list multi-select and Batch Import**: Added checkboxes to rows in **Browse Archives...** and **Quick Archive Search** (alongside **Select Shown**, **Clear**, and **Batch Import (N)** / **Cancel** progress) so users can queue multiple meshes, characters, and animations across searches, categories, Favorites, and Recents and import them in sequence while preserving **Attach to Selected Rig** targets. Users with an older installed add-on should click **Install / Update Bridge** after updating CDMW.

### Fixed

- **Archive discovery & Create New Item: ignore `bin64`, `BSX`, `CDAL`, `CrimsonFastLoad`, and `dmm` by default**: Default archive scans and Create New Item's fallback archive listing now skip `bin64` (including `BSX`, `CDAL`, `dmm`, `CrimsonFastLoad`, `.CrimsonModsCache`, and plugin dumps such as `mount_probe_dumps`) as well as top-level `BSX`, `CDAL`, `CrimsonFastLoad`, and `dmm`, and Create New Item's fallback scan respects saved **Settings > Paths > Ignored folders**. Existing custom exclusion lists remain authoritative and can add `bin64` manually or use **Exclude folder and refresh**.

## [0.12.0-alpha.11] - 2026-12-10

### Highlights

- **Game Update `2.07.00` (`1.0.0.3999`) compatibility across Create New Item, Combat & Action Charts, UI & HUD Studio, Table Editors, and DLC builds.** Updated decoded static gameplay table and condition layouts, Action Chart `.paac` array and frame-event decoders/writers, `.uibinary` per-node script layouts, and DLC `0.paver` version fallback (verified offline against the `1.0.0.3999` archive corpus; in-game behaviour of edited outputs remains untested).
- **Blender Bridge (v3.1.1): fast multi-import, Starter Rig isolation, and much faster textured GLB exports.** Fingerprinting clean textures from compressed bytes eliminates progressive freezes across multiple imports in one Blender session and keeps Starter Rig items isolated by default, while batched/parallel RGB material baking and an automatic multi-material pixel budget cut multi-piece Worn Set **Edit in Blender** export times dramatically and prevent multi-piece outfits from exceeding the 1 GiB GLB limit.

### Fixed

- **Blender Bridge: much faster textured exports and multi-piece Worn Set GLB size fix**:
  - Accelerated layered Preview Core material baking across multi-piece Worn Sets and archive pulls by batching DDS texture decodes, parallelizing material bakes, encoding opaque baked textures as RGB PNGs, skipping unused channel-split copies on GLB exports, and reusing baked textures across repeated **Edit in Blender** sessions.
  - Added an automatic pixel-budget cap for GLB exports that combine many unique layered materials (keeping single pieces and up to four full-4K materials at `4096px` while scaling large multi-piece outfits such as four-piece armor sets to `2048px` or `1024px`) so textured multi-piece **Edit in Blender** packages no longer fail with `Edit in Blender rejected: The GLB exceeds 1 GiB`.
- **Blender Bridge (v3.1.1): multi-import performance, 4K texture memory usage, and Starter Rig isolation**:
  - Clean packed or file-backed textures (including 4096px layered PBR bakes) are now fingerprinted from their compressed bytes instead of decoding uncompressed float buffers on every import, sidebar redraw, and status check, eliminating progressive freezes and memory buildup when importing multiple items into one Blender session (with pixel-level dirty detection preserved whenever a texture is painted or edited).
  - Sidebar redraws and background status polling no longer re-hash untouched previously imported assets or re-read link metadata from disk on every redraw, and mesh validation snapshots read Blender mesh buffers directly.
  - Standalone outfits attached to a shared CDMW Starter Rig now stay isolated in their own collections unless explicitly moved into the target collection, parented to a target part, or co-selected for kitbashing. Users with the previously installed v3.1.0 add-on should click **Install / Update Bridge** after updating CDMW.
- **Game Update `2.07.00` (`1.0.0.3999`) compatibility across Create New Item, Combat & Action Charts, UI & HUD Studio, Table Editors, and DLC builds** (read-only archive corpus verified offline; in-game behaviour of edited outputs remains untested):
  - **Static gameplay tables and conditions**: Updated table layouts and `ConditionData` discrimination across all decoded static tables (including `ItemInfo` `PageData` opacity conditions while keeping behavior round-trips compatible with pre-patch rows, `ItemUseInfo` inline condition entries, and the updated store stock sizes); the newly added `dyeingcolorpalleteinfo` tables remain unmodelled.
  - **Action Chart Editor & Combat Studio**: Added `2.07` `.paac` array and frame-event layouts (`aiMoveSpeedInfoArray`, resized projectile/guide/summon events, and new event kind `186`) while keeping `2.04`–`2.06` chart read/write compatibility.
  - **UI & HUD Studio**: Updated `.uibinary` decoding and round-tripping for `N3840` per-node script lists across all shipped layouts.
  - **Mod metadata & voiceover**: Added fallback to base `meta/0.paver` when `dlc_01`'s `0.paver` reports `0.00.00` during loose/archive metadata detection.

## [0.12.0-alpha.10] - 2026-12-09

### Highlights

- **Browse Archives: Action Chart body masks, paired lower clips, and Advanced Hex Inspector (experimental).** Action Chart Editor now edits animation **Body mask** (`MaskPart`, such as `FullBody`) and **Paired lower clip** (with automatic match hash sync) and jumps directly to the selected animation header via **Inspect Raw Bytes (Advanced)...**, alongside a new read-only **Inspect / Patch Hex (Advanced)...** dialog with decoded `.paac`/`.paacdesc` highlights and opt-in fixed-length in-place patching to loose files or DMM mods. Setting `FullBody` on `fist_upper.paac` idle rows was externally reported working in game; other masks, paired lower edits, and raw hex patches were tested offline only.
- **Mesh Export & Blender Bridge: 4096px layered material bakes.** Raised the layered PBR bake ceiling from 1024px to 4096px for FBX, OBJ, GLB, and Blender Bridge exports, sizing canvases from active tiled detail UV repeat scales, base normals, and overlays so high-resolution Ver2 armor details export sharply without stalling.
- **Mesh Editor & Create New Item: Import Replacement, Worn Set, and skinning fixes.** Fixed inherited donor cloth pulls on replaced parts, multi-part **Transfer from Original** weight sampling, `(null)`/shared-material submesh auto-mapping, `neutral_bone` diagnostics, multi-root `.pac_xml` validation in **Existing Game Materials** and Blender Bridge **Build DMM Mod...**, **Keep layers underneath (experimental)** across multi-piece Worn Sets and Morph & Refit builds, and visible warnings plus **Import details** summaries when unskinned models (such as `.obj`) fall back to template weight transfer in **Create New Item**.

### Added

- **Browse Archives: Action Chart Editor body mask and paired lower-clip editing**: Added **Body mask** (`MaskPart` from `maskanimationparts.xml`, such as `FullBody`) and **Paired lower clip** (with automatic lower-clip match hash sync) to Action Chart Editor's animation controls, plus an **Inspect Raw Bytes (Advanced)...** shortcut to jump directly to the selected animation header. Archive-verified across shipped charts; setting `FullBody` on `fist_upper.paac` idle rows was externally reported working in game, while other masks and paired lower edits have not been tested in game.
- **Browse Archives: Advanced Hex Inspector & In-Place Patcher (experimental)**: Added **Inspect / Patch Hex (Advanced)...** to the Browse Archives context menu and command palette for viewing any archive entry's hex/ASCII bytes with decoded `.paac`/`.paacdesc` section highlights, field annotations, Go-to-Offset, and hex/text search, plus an opt-in **Enable in-place byte editing (Advanced)** mode for fixed-length in-place byte/number patches, diff review, structural warnings, loose-file save, and DMM mod export. Tested offline only; raw patches are tied to the target game build.

### Fixed

- **Mesh Editor: Import Replacement cloth handling, auto-mapping, and `neutral_bone` diagnostics**:
  - **Import Replacement...** now disables inherited donor cloth bindings by default on replaced cloth PAC parts (while keeping untouched parts, existing cloth rules, and custom guide parts unchanged, recording the change in last-import weight notes, and clearing disabled cloth rules when creating new cloth guides) so replacement geometry is not pulled toward the original model's cloth guides.
  - **Mesh Editor: Transfer from Original across multi-part PACs**: **Transfer from Original** in **Import Replacement...** now samples weights across all compatible skinned parts of the original PAC rather than only the single mapped target part, preserving consistent weights on merged meshes and across part seams.
  - **Mesh Editor: auto-mapping with `(null)` or shared material names**: Fixed **Import Replacement...** scrambling exact part-name matches on multi-part PACs whose submeshes use placeholder `(null)` or shared material names, and prioritized exact raw part names when numeric suffixes differ (such as `Wing_0001` vs `Wing_0001_01`).
  - **Mesh Editor & Create New Item: `neutral_bone` zero-weight guidance**: Improved weight-check diagnostics in **Import Replacement...** and **Create New Item** to explain that Blender's `neutral_bone` joint comes from unweighted vertices, naming the affected part and vertex count instead of reporting an armature mismatch.
- **Mesh Editor & Blender Bridge: native `.pac_xml` material transplant XML validation**: Fixed **Existing Game Materials** (**Import Replacement...** -> **Apply Replacement**) and Blender Bridge **Build DMM Mod...** rejecting real multi-root Crimson Desert `.pac_xml` files (`<SkinnedMeshPropertyCommon/>` followed by `<ModelPropertyList>`) with `Transplanted .pac_xml failed XML validation: junk after document element: line 2, column 0`.
- **Mesh Editor: Keep layers underneath across multi-piece Worn Sets and Morph & Refit builds**: Fixed **Keep layers underneath (experimental)** in **Build Mod** applying only to the primary mesh instead of every edited outfit piece in a Worn Set or Morph & Refit build, so multi-part outfits (`ub_`, `ub_sub`, `lb`) now retag all edited components and ship one combined `partshrinkdesc.xml` together. Experimental; test in game.
- **Mesh Export & Blender Bridge: layered material bake resolution**: Raised the layered PBR bake ceiling from 1024px to 4096px for FBX, OBJ, GLB, and Blender Bridge exports, sized baked canvases from base normals, overlays, and active tiled detail UV repeat scales instead of only the blend mask or base diffuse, and optimized tiled sampling so high-resolution Ver2 armor filigree exports cleanly without stalling.
- **Create New Item: unskinned model weight warning and transfer summary**: Importing an unskinned model (such as an `.obj` or a model exported without an armature) for a skinned wearable template while a non-transfer **Weights** choice is selected now displays a visible warning explaining that template weight transfer will be used instead and how to keep authored weights or transfer from the character body, and **Import details** now reports template weight transfers after **Apply placement** instead of hiding them when no authored-skin report exists.

### Docs

- **Help & Contributor Documentation**: Updated in-app **Help > Documentation** across all 13 built-in languages for Action Chart body mask and paired lower-clip editing and **Inspect / Patch Hex (Advanced)...**, and updated `CONTRIBUTING.md` for fork PRs and current CDMW workflows.

## [0.12.0-alpha.9] - 2026-12-06

### Highlights

- **Motion & Combat: native `.fbx` import, 52-slot retargeting, body fitting, joint limits, facial layering, and Motion Packs (experimental).** **Import Mocap…** now samples `.fbx` animations natively without requiring Blender, adds 30 finger slots, neutral-stance normalization, contact/clearance fitting, anatomical joint limits, Body follow Reach IK, additive `B_face_com` facial expression layering, cross-rig `.paa` retargeting, and `.fapspack`/`.motion` import and export. Tested offline only.
- **Mesh Editor: Existing Game Materials & Blender Bridge v3.1.0 kitbashing (experimental).** Import Replacement adds **Existing Game Materials** to transplant native `.pac_xml` shaders, layered mask references, and Ver2 dye wiring directly from donor archive items without duplicating DDS files, paired with Blender Bridge v3.1.0 read-only game-material provenance, cross-link donor support, baked-preview protection, and 1:1 donor shader transplanting in **Build DMM Mod...**. Tested offline and in Blender 5.1; not verified in game.
- **Blender Bridge layered material parity & shared 3D viewport gizmo.** Fixed legacy dye/detail, Ver2 overlay, normal, ORM, culling, and alpha-cutout parity for Blender exports, preserved manifest-declared direct/emissive masks from Browse Archives in Mesh Editor, fixed Browse Archives' Viewport Shading bar and shared 3D viewport handoff crashes, and unified all 3D viewports on the same interactive top-right XYZ camera orientation gizmo.
- **Projects, Mod Management, Visual Effects guides, and resilient long-running helpers.** Added `.cdmwproj` **Priority winners** conflict resolution in Drafts & Mods, `.prefab` inspection from **Mod Management > Mounted in DMM**, preview-only Visual Effects **Test Shell** and **Spawn shells** surface-spawning guides, and progress heartbeats with stall diagnostics and inline **Retry** for slow native operations.
- **Stability & Windows reliability fixes.** Fixed Windows `MAX_PATH` (`[WinError 3]`) failures on long paths, oversized mod history errors on large mesh replacements, false session-cleanup errors on external/synced drives, DMM prefab overlays, loose `.dds` recoloring, textures-only Build Mod, Effect Library elemental discovery, flipbook beam previews, and Browse Archives command-strip layout crashes.

### Added

- **Motion & Combat: Native `.fbx` animation import, cross-rig retargeting, body fitting, joint limits, facial layering, and Motion Pack interchange**:
  - **Blender-free native `.fbx` animation import**: **Import Mocap…** now inspects and samples `.fbx` animations natively with live bone-mapping previews and a multi-take selector; Blender conversion stays available only as a fallback when the native helper is unavailable.
  - **52-slot retargeting, reference-stance normalization & contact fitting**: Improved retargeting adds 30 three-phalange finger slots, VRM/Character Creator/Unreal rig detection, neutral rest-pose selection, T-pose/A-pose reference-stance normalization, glTF `CUBICSPLINE` sampling, and an optional **Fit contacts & clearance** pass for floor support grounding, self-contacts, and body-capsule clearance. Also adds **+ More… > Retarget .paa from another rig…** to transfer animations between different character `.pab` rigs. Experimental; tested offline only.
  - **Anatomical joint limits & Body follow Reach IK**: Added **Anatomical joint limits** across motion cleanup, mocap retargeting, and limb IK (preventing backward elbow/knee hyper-extension) plus a **Body follow** control in **Reach with a hand or foot** so clavicles and upper spine lean naturally into long reaches.
  - **Additive facial expression layering**: Added a collapsible **Facial expressions** section under **Advanced / Manual Editing** to blend `.paa` expression clips onto `B_face_com` face bones with peak-pose hold or full playback, strength, and fade curves without disturbing body animation.
  - **Motion Pack (`.fapspack` / `.motion`) import & export**: **Import Mocap…** now reads canonical `.fapspack` archives/folders and `.motion` files, and **+ More… > Export Motion Pack (.fapspack)…** exports edited clips cleanly for cross-rig reuse. Experimental; preview and offline export checks do not establish in-game behavior.
- **Drafts & Mods: `.cdmwproj` Priority Winners controls**: Added the **Priority winners** table (**Choose Priority Winner...** / **Clear Winner**) in the project workspace panel so conflicting non-mergeable file paths shown by **Check Build** can be resolved persistently from the UI without manually editing `cdmwproj.json` or unticking entire components. Tested offline only.
- **Create New Item: Visual Effects surface-spawning guides & Test Shell**: Added a preview-only **Surface: Test Shell** target sized to each surface-spawning emitter's inner/outer radius band (such as `fx_cc_shock_a__shock1`'s `3–6 m` shell), a Stage **Show spawn shells** / toolbar **Spawn shells** 3D radius guide toggle, and contextual surface-spawn diagnostics in the Visual Effects viewport and Emitter Details panel. Viewport-only inspection aids; exported `.pae` data and game target bindings are unchanged and must be verified in game.
- **Mesh Editor: Existing Game Materials for kitbashed replacements**: Import Replacement adds **Existing Game Materials** alongside **Keep Original Materials** and **Imported Materials & Textures**, transplanting native `.pac_xml` shaders, layered mask references, and Ver2 dye wiring directly from donor archive items into the replacement companion without duplicating archive DDS textures. Includes **Select Existing Material...** (plus per-part **Select Material...** / **Reset**) with live archive search, Ver2 dye compatibility notes, conflicting multi-donor slot validation, live viewport staging, and automatic selection when GLB provenance detects a donor or baked layered preview. Experimental; verify transplanted materials and in-game dye behavior in game.
- **Mod Management: Mounted in DMM prefab support**: Added a **Prefabs (`.prefab`)** filter and **Open in Prefab Inspector** action (plus double-click opening) in **Mod Management > Mounted in DMM** so active or overridden DMM-mounted `.prefab` files can be inspected directly.
- **Mesh Editor & 3D Preview: shared XYZ camera orientation gizmo**: Unified all 3D viewports (**Mesh Editor**, **Browse Archives**, **Create New Item**, **Motion & Combat**, and finder previews) on the same top-right interactive XYZ camera orientation gizmo beneath the Viewport Shading bar for click-to-snap standard views and drag-to-orbit camera rotation.

### Changed

- **Blender Bridge v3.1.0 kitbashing, provenance, and export polish**: Archive, Mesh Editor, and Blender Bridge pulls (even with Textures unchecked or loaded from local files) embed read-only game-material provenance preserved across Blender exports and joins. Added cross-link donor collection, **Fix** support for duplicated (`Shift+D`) and foreign-boned parts, automatic Replacement switching when deleting parts, visible export and Review warnings (and Fast Apply pauses) for painted-over baked previews, unambiguous 1:1 `.pac_xml` shader transplanting in Blender's **Build DMM Mod...**, clearer **Edit in CDMW** routing from Edit in Blender and worn-set sessions, connected add-on version mismatch notices, and updated add-on translations across all 12 non-English locales. Experimental; tested in Blender 5.1, not verified in game.
- **Long-running native operations: progress heartbeats, stall reasons, and inline Retry**: Native helper operations longer than a few seconds stay alive using 45-second no-progress heartbeats (up to a 600-second safety cap) instead of failing on a flat wall-clock cutoff, showing the current stage, elapsed time, and detected cause (such as external or removable storage) inline with a **Cancel** button. If a helper genuinely stops making progress, it stops cleanly with an inline **Retry** button instead of popping the **Error Report** dialog.

### Fixed

- **Create New Item: Effect Library elemental discovery**: Effect Library category filtering and search now recognize `elec`/`electro`/`electcast` names and include elemental tags from an effect's emitters and render presets when the filename only describes a generic role (such as `hit`, `shock`, or `trail`), without overriding explicit filename elements.
- **Create New Item: Visual Effects flipbook beam preview**: Fixed Visual Effects preview rendering for flipbook lightning beam effects (such as `fx_cc_shock_a__shock1`) that could appear blank, speckly, or misshapen due to render-preset light overrides, forced mip-0 sampling on thin lightning bolts, collapsed card widths, ignored `ParticleSimulationBeamExtension` surface arc dimensions, float16-underflowed color curves, and double-mapped flipbook beam UVs. Preview fix only; verify exported effects in game.
- **Mesh Editor: post-Finish session cleanup on external and synced drives**: Fixed a false "Refusing to clean a replaced Mesh session directory" warning after clicking **Finish Edit Mesh** when CDMW is stored on drives or synced folders whose directory IDs change on rename (such as exFAT/FAT32 external drives or cloud-synced folders), and prevented background cleanup warnings from replacing the accepted Finish result screen with an error prompt.
- **Browse Archives: DMM overlay in Prefab Inspector and Prefab Edit JSON**: Fixed opening Prefab Inspector or exporting/importing Prefab Edit JSON before preview preparation finishes so CDMW reads the active DMM-mounted `.prefab` instead of falling back to vanilla archive bytes.
- **Browse Archives: Edit Material Values menu action**: Restored **Edit Material Values...** in the Browse Archives context menu and command palette for `.pac_xml`, `.pam_xml`, `.pamlod_xml`, and `.pami` material sidecars.
- **Mesh Editor: texture-only Build Mod after Finish Edit Mesh**: Fixed **Build Mod...** to build a texture-only mod when **Finish Edit Mesh** ran on an unchanged mesh with live texture or baked PBR edits, avoiding unnecessary re-export of an unmodified mesh.
- **Textures > Recolor: loose `.dds`-only mod packages**: Fixed **Textures > Recolor** analysis and build staging to detect and recolor visible `.dds` textures in loose mod folders and ZIPs without `.pac_xml` sidecars (including numeric-prefixed layouts such as `0009/`), while keeping technical maps locked.
- **Mesh Editor: Build Mod on large mesh replacements**: Fixed **Build Mod** failing with `Invalid or oversized mod history file` on large full-mesh replacements (such as multi-part creature meshes) when the recorded session metadata exceeded the 8 MiB history file limit, and included the offending history record name and size in oversized-file error messages.
- **Mesh Editor & Archive Preview: Windows long-path `[WinError 3]` failures**: Fixed Mesh Editor live texture and 3D PBR Paint draft saving, draft copy/delete, and Archive Preview package validation and cache publication failing with `[WinError 3]` when Windows Long Paths are disabled and workspace or cache paths exceed 260 characters.
- **Browse Archives & Mesh Editor: Viewport Shading bar disappearing and shared 3D viewport crashes**: Fixed Browse Archives losing its Viewport Shading bar frame/icons and crashing the shared 3D viewport after opening **Mesh Editor** (or promoting a view to a tab), and fixed a layout cleanup crash when reparenting controls in Browse Archives' command strip and filters popup.
- **Mesh Editor: missing emissive masks and direct textures from Browse Archives' index store**: Fixed Mesh Editor stripping manifest-declared direct textures (including `emissive_v2` `*_emi.dds` masks) stored in the archive index cache when opening items from Browse Archives, preventing unmasked solid red-orange glow on emissive materials.
- **Blender Bridge: layered material, dye, mask, culling, and cutout parity**: Fixed legacy dye-only and unauthored detail-layer baking (preventing undeclared textures from overwriting dyed cloth and leather, keeping base resolution intact, and writing OpenGL normal and ORM maps without double-tinting), preserved Ver2 overlays, grime, scratches, and emissive channels, and propagated game backface-culling and alpha-cutout settings into exported glTF materials for Blender. Experimental; tested offline in Blender 5.1, not verified in game.

### Docs

- **Help & GitHub Wiki (all 13 languages)**: Updated in-app **Help > Documentation** and the multilingual GitHub Wiki manuals for **Existing Game Materials**, **Blender Bridge v3.1.0** (kitbashing, provenance, direct export, baked-preview Fast Apply pauses, and updated UI control names), **Motion & Combat** native `.fbx`/retargeting/Motion Pack workflows, and **Drafts & Mods** `.cdmwproj` Priority Winners.

## [0.12.0-alpha.8] - 2026-11-30

### Highlights

- **Visual Effects studio & HDR preview (Create New Item, experimental).** Step 5 is now dedicated to **Visual Effects** with a new **Stage** tab (backdrops, item lighting from effects, motion previews, floor toggle, and emitter mute/solo), an HDR preview pass with multi-mip bloom, refraction, distortion, mesh particles, ribbons, beams, and decals, plus fixes for multi-layer placement stability, effect-layer prefab grafting, hand-grip poses on held weapons, and oversized overlay previews. Offline previews only; verify exported effects in game.
- **Viewport Shading bar & LookDev HDRI environments.** Both the Mesh Editor and 3D Preview gain a compact shading bar with six built-in lighting environments, custom `.hdr` HDRI loading, blurred environment backdrops, light rotation, exposure, wetness, and local-only Mesh Editor display modes with global **3D Viewport Defaults** in Settings.
- **Unified Error Report Popup.** Unhandled exceptions, background task errors, archive failures, error dialogs, and high-severity tool errors are captured automatically (auto-opening on high-severity failures) with error-code guidance, recent steps, one-click redacted Discord summaries, redacted report `.zip` exports, and prefilled bug reports.
- **Faster, non-blocking loading & workspace caching.** Startup and **Motion & Combat** indexing now run asynchronously and out-of-process with a unified bottom-bar loading indicator, **Create New Item** persists a self-invalidating snapshot cache on disk, and all preview/audio/mocap/shader caches stay contained inside the workspace with automatic startup cleanup.
- **Blender Bridge (Crimson Desert Blender Studio v3, experimental).** Selective imports (textures off by default for faster loading, clean Stick rigs, per-piece worn sets), layered Ver2 PBR baking, headless `--bridge-daemon`, live 512 px archive previews, Rig & Weights tools, automatic return routing/added-object weighting, and clean Blender exit/daemon shutdown. Untested in game.
- **Mesh Editor: 3D PBR Paint, Rig & Weights, Morph & Refit, and Open Local Mesh.** Paint multi-layer PBR and mask channels with baked mesh maps and decals, touch up skin weights with brushes/diagnostics/donor transfer and pose previews, port outfits across bodies with jiggle transfer, shrink-tag body hiding, and 64-outfit batch queues, and open loose `.pac`/`.pam`/`.pamlod` files directly from disk. Experimental authoring features remain untested in game.
- **Motion & Combat & Motion Capture (experimental).** Replaces Placement & Animations (absorbing Speed & Prefabs) with a full-height inspector, collapsible Sequencer timeline, Combo Graph, combat event and blend-space editing, unified **Your mod** export, and **Live Webcam Puppet** / video ONNX / BVH / GLB / FBX motion capture under **Moves & Animation > Animate**. Untested in game.
- **Audio & Voiceover, Projects (`.cdmwproj`), Conflict Inspector, and Patch Health (experimental).** Browse and replace Wwise events, buses, and voice lines by name, bundle multi-tool edits into unified `.cdmwproj` DMM builds, and audit DMM loadouts for conflicts and patch compatibility. Checked offline only.
- **Browse Archives: Edit Game Table Values for all 140 decoded static tables.** Adds **Edit Table...** across every decoded table, curated fields plus **All safe values (Experimental)**, localized row names, inline bulk edits, loose export, and embedded `.cdpatch` recipes. Unverified in game.
- **Broad foundation fixes.** Restored embedded Mesh Editor focus and Texture/Mesh hotkey handling, fixed DDS/sRGB PNG encoding and material/shader pipelines, fixed DMM/local/direct `.pac` and weapon/GLB skeleton resolution, fixed `1.0.0.3840` shop and painting exports, fixed shared-scabbard weapon scopes, and fixed Motion & Combat audio, clipping, and stability issues.

### Added

- **Viewport Shading bar and LookDev HDRI environments** in both the Mesh Editor and 3D Preview viewports: a compact top-right shading bar switches Wireframe, Solid, Textured, and Game Outdoor modes and opens a **Viewport Shading** popover with six built-in lighting environments (**Studio**, **Pywel Daylight**, **Pywel Sunset**, **Overcast Forest**, **Moonlit Night**, and **Torchlit Interior**), optional custom Radiance `.hdr` HDRI loading, and **Light rotation**, **Exposure**, **World Opacity**, **Blur** (blurred environment backdrop behind the model, off by default), **Wetness**, **Reset**, and ground/shadow toggles. Viewport-only controls; never saved into meshes, textures, or game files.
- **Unified Error Report Popup**: unhandled exceptions, background task errors, archive failures, error dialogs, and high-severity tool status errors are automatically captured (and high-severity tool failures auto-open the popup) with the active tool, edited file, CDMW version, OS/runtime details, error-code guidance, and recent user steps in one **Error Report** dialog (**Help > View Error Report...**, the bottom **Errors** badge, or **Error Report...** in the Activity drawer). From one window you can copy a redacted summary for Discord, save a complete redacted report `.zip` with logs and steps, or open **Submit a Report...** with the problem details, edited file, and steps already filled in.
- **Mesh Editor: Open Local Mesh...**: open loose or non-vanilla `.pac`, `.pam`, or `.pamlod` files directly from disk via **Open Local Mesh...** (or the Command Palette) without packing them into an archive or requiring loaded game archives.
- **Mesh Editor: 3D PBR Paint (experimental)**: paint colour, roughness, metalness, normal, height, emissive, and opacity straight onto a part in editable layers, with fill layers and Edge Wear, Cavity Grime, and Top Dust masks from baked mesh maps. Height to Normal turns painted height into normal detail, a tablet pen's pressure shapes each stamp, and PNG decals and stencils stamp onto the faces the camera sees. Mask modes paint one channel of a Detail, Dye, Cutout Alpha, or EyeCover mask. Overlapping or mirrored UVs are warned about before the first stroke and can be shown on the model and in the 2D UV canvas; PBR Studio shows them too. Apply to Mesh puts the result on the model in one Undo step, and a layered part is built as a Plain PBR material. Layers are kept in the draft and restored when you continue it; baked mesh maps are cached locally and re-baked when missing. AI apps (experimental) can read the paint state, kept layers, and each part's UV overlap with `mesh_pbr_paint_state`, `mesh_pbr_paint_layers`, and `mesh_uv_overlap`. Checked only in CDMW: Plain PBR materials and painted Cutout Alpha and EyeCover masks have not been checked in game.
- **Mesh Editor: Rig & Weights editing and Pose test (experimental)**: test, check, and touch up skin weights in place. The **Active bone** list filters to **Editable (In PAC Palette)**, **All .pab Bones** (with reasons a bone cannot be weighted), or **Weighted Only**, and **Pick bones in viewport** selects a bone by clicking it. **Weight diagnostics** selects **Zero-Weight**, **Unnormalized**, **Over-Cap**, or **Cloth 4-Slot** vertices in one click, and **Selected vertex weights** provides a paged table with typed edits inside each vertex's 6-bone (4-bone on cloth) limit. **Touch-up and cleanup** adds **Add weight**, **Subtract weight**, **Set weight**, and **Smooth weights** brushes (one Undo step per stroke, with **Auto-Normalize** and **L / R symmetry**) plus **Smooth Selected**, **Set / Flood**, **Prune Tiny**, **Mirror L -> R**, and **Mirror R -> L**. **Transfer from Reference** copies weights by bone name from another open part, a donor PAC from the game archives (**Donor PAC from Game Archives...**), or a local file (**Donor PAC File...**). **Paint Weights in Blender...** opens the active bone in Blender's Weight Paint mode through Blender Bridge (tested with Blender 5.1.1 only), and AI connections reach the same weight and pose tools through `mesh.weights`. **Pose preview** bends the mesh with **Turn X**, **Turn Y**, and **Turn Z** on the active bone, built-in test poses, or a `.paa` clip from disk (**Load .paa clip...**) or the game archives (**From Game Archives...**) with **Play**, **Pause**, and **Scrub**; poses are preview-only and never saved into bind pose or exports.
- **Mesh Editor: Morph & Refit cross-body porting, jiggle transfer, body hiding, and Batch Queue (experimental)**:
  - **Other Body Source & Cross-Body / Port Outfit**: **Load body...** accepts bodies from installed DMM mods or local `.pac` files (used only to drive the fit, never written into your mod). When the body uses another character's rig, **Cross-Body / Port Outfit** fits the outfit and **Build Mod** retargets skin weights onto bones present in the target skeleton (**Hybrid Smart Retarget**) within per-vertex influence limits without adding bones (refusing missing bones unless **Refuse bones the body's skeleton lacks (recommended)** is disabled). Worn sets can be ported together and sent to **Create New Item** as a separate item, with **Pose-test in Rig** available after porting.
  - **Transfer body jiggle & Body hiding**: **Transfer body jiggle** raises outfit jiggle toward the body where it lies near the skin (with **Strength**, **Max surface distance**, **Region**, optional jiggle-bone weight blending, **Restore original jiggle**, and viewport **Show jiggle regions** / **Jiggle motion preview**). **Body hiding (shrink tag, experimental)** redirects the outfit to another shipped shrink tag (or a custom rule, which replaces the game's shared shrink file and can conflict with other mods); it cannot be combined with **Keep layers underneath**.
  - **Batch Queue**: fit up to 64 archive outfits to one body with shared port, jiggle-transfer, and body-hiding settings from **Port & build options (Experimental)** or the `mesh_refit_*` AI tools, reporting **Pass**, **Pass with warnings**, **Needs manual touch-up**, or **Failed** per outfit and bundling passing outfits into one DMM pack folder. Not tested in game: ported skinning/motion, transferred jiggle, shrink-tag hiding, or bodies beyond the three player rigs.
- **Blender Bridge (Crimson Desert Blender Studio v3, experimental)**: edit meshes, worn sets, complete characters, and `.paa` animations in Blender, or work directly from Blender (`File > Import` for game archives and local `.pac`/`.pam`/`.pamlod`/`.paa`/`.cdmw` files, or `File > Export` to write a DMM mod folder or game file) through the bundled `v3.0.0` CDMW Bridge add-on. When CDMW is closed, the add-on can start a silent headless engine (`--bridge-daemon`) using your saved game and DMM folders while yielding whenever CDMW is open; archive reads remain strictly read-only and `.paz`/`.pamt` game archives are never modified. **Edit in Blender** and Blender's **Import** panel offer selective options (**Include textures**, **Include skeleton & weights**, **Include test poses**, **Show textures in Blender**, **Rig display** defaulting to clean **Stick** bones, and per-piece checkboxes for worn **Item Sets**), with textures off by default for faster Blender loading while Exact Edit round-trips preserve original skin weights, cloth bindings, textures, and unsent pieces in CDMW and bake layered Ver2 PBR materials cleanly when textures are enabled. Returning edits from Blender automatically reveals **Output > Blender Bridge** and **Inspector > Parts** (for topology replacements) with a top **Return waiting** banner. Blender's archive browser includes a larger window-scaled popup and live 512 px textured **CDMW Preview** renders (`Front`/`Back`/`Left`/`Right`) against a neutral studio grey backdrop. The `CDMW` sidebar organizes **Import** (category filters, LOD hiding, Favorites/Recents, 1-click Character Starters, optional rig attach), **Rig & Weights** (`Auto-Bind to Rig`, `Transfer Weights`, `Clean & Limit Weights` for 6/4-bone PAC palettes, `Mirror Weights L/R`, quick rig display toggles, and `Test Poses` with automatic Rest restoration on export), and **Export & Mod** (smart context detection, plain-English validation hints with inline **Fix** buttons, **Build DMM Mod...**, **Export Game File...**, and **Edit in CDMW** also pinned in the top header panel). Same-topology edits preserve cloth bindings; topology changes drop cloth bindings so they can be rebound afterwards, Archive Refits must finish first, Settings warns when an installed add-on is older than `v3.0.0`, and all 12 add-on translations are updated. Live Blender checks used CDMW fixtures with Blender 5.1.1; headless daemon, direct export, selective import/send, and preview generation were checked offline only, and nothing is tested in game.
- **Motion & Combat: Motion Capture Studio & Live Webcam Puppet (experimental)**: create `.paa` character animations without manual keyframing under **Moves & Animation > Animate**. **Live Webcam Puppet** attaches your webcam onto the 3D character at 30 FPS to preview full-body and stowed/held weapon motion live in the viewport, calibrate neutral facing angle, adjust smoothing/upper-body/weapon-grip/mirror toggles in real time, record with a countdown, and scrub-trim In/Out on the 3D character before baking to the timeline. **Track Video / Studio...** tracks humanoid poses from `.mp4`/`.mov`/`.mkv`/`.avi` recordings or webcam using CPU `onnxruntime` models downloaded on demand and SHA-256 verified (**Fast / Webcam BlazePose 3D** and **High Accuracy / Video RTMW3D-L Body + Hands**, with local `.onnx` override support; gated to humanoid `Bip01` skeletons). **Import Mocap...** parses `.bvh` and retargets `.glb`/`.gltf` or `.fbx` (via Blender) animations with automatic Mixamo, SMPL, Rokoko, Rigify, FreeMocap, and CMU presets plus an editable custom bone mapper. **Tune Motion** adds non-destructive **Mocap Cleanup** controls (**Smoothing**, **Lock in place**, **Upper body only**, **Keep weapon grip**, **Lock feet to floor** IK, and **Loop blend**) alongside trim, speed, and mirror, while manual bone gizmos, Reach/Plant, Borrow, and Join sit in a collapsed **Advanced / Manual Editing** drawer. Imported and captured clips default safely to **This move only (custom .paa, experimental)** when a combat move is open and offer **Duration Sync** when lengths differ. Previews in CDMW do not establish in-game behavior; test exported mods in game.
- **Motion & Combat: Combat timeline, Combo Graph, combat event editing, Blend spaces, and combat AI tools (experimental)**:
  - **Timeline & Combo Graph**: under the 3D viewport on **Moves & Animation**, the collapsible **Sequencer** timeline draws a move's speed windows, active attacks, guard and perfect parry, hitstop and camera shake, effects and sounds (with Wwise names and **Play** auditioning), socket hand-offs, and branch windows. Click to move the playhead, click a bar to inspect it, or drag bar edges to retime it. The 3D view marks hand-socket paths during attacks and event placement points (hit shapes are not drawn). **Viewport / Combo Graph / Split** renders a chart's nodes and in-chart branch edges (cross-chart, shared-set, and skipped branch kinds are counted, not drawn, and branch condition semantics remain unproven). **Moves** lists playable movesets, boss/NPC action charts (with the characters whose packages load them, including Oongka loading Kliff's charts), and raw `.paa` clips; charts whose skeleton cannot be found do not animate in 3D. Browse Archives adds **Open in Motion & Combat**.
  - **Editing combat events & windows**: under **Moves & Animation > Event**, edit typed values of attack, projectile, sound, voice, time scale, camera shake, rotate, and illusion events with **Only this move** (cloning shared events first) or **Apply to all**, **Duplicate** or **Delete** frame events and speed/parry/defence windows, and edit defence, on-hit, move-speed, and branch-window values. Every edit is validated before queuing and malformed charts are refused; adding, removing, or duplicating branches is refused because the game matches targets and shared branch sets by name hash. **Edit Action Chart...** in Browse Archives exposes the same typed values and Wwise sound names.
  - **Blend spaces & AI tools**: **Rig & Charts > Blend spaces (Experimental)** edits stored blend-space values (animation scale, smoothing speeds, loop flag, parameter ranges, example probabilities, and phase boundaries) with **Add to Your mod**, refusing additions, moved parameter points, and unreadable spaces. AI apps (experimental) can list action charts, read timeline tracks, dry-run edit batches, queue validated edits for **Your mod**, and inspect or discard the queue. None of these combat or blend-space edits has been tested in game.
- **Audio & Voiceover (experimental)** under Authoring: work with the game's sounds by name instead of number. **HIRC & Events** browses a bank's events, containers, sounds, and media with waveform auditioning; **Bus Mixer** edits runtime buses; **Voiceover & Script** lists voice lines by speaker, language, and Base/DLC with subtitles and exports WAV files with a script sheet; **Batch & Configs** replaces multiple sounds or voice lines as one DMM mod. Replacing a voice line with anything other than a `.wem` requires your own `WwiseConsole.exe` (CDMW bundles no Wwise encoder). All 16 `.pasound` name files and 72,601 of 74,966 English voice lines are matched to subtitles by name; playback of replaced lines, Vorbis streams, and bus-mixer changes in the running game is untested. AI apps (experimental) read names, events, banks, buses, and voice lines through read-only audio tools.
- **Projects (`.cdmwproj`), Conflict Inspector, and Patch Health (experimental)**:
  - **Projects in Drafts & Mods**: gather edits from multiple tools into a `.cdmwproj` project and build them as one DMM mod. Add table recipes, mod folders, built mods, item packages, and Drafts & Mods work (linked or copied), and use **Add to Active Project (.cdmwproj)** from Audio & Voiceover (**Bus Mixer** and **Batch & Configs**). Toggle and order components, save presets, run **Check Build**, then **Build Unified Mod...** or send to DMM. Conflicting edits to tables and string tables merge record by record; other differing writes to the same file block the build until one component is unticked. **Export .cdmwproj.zip...** strips game files and local paths, and **Import .cdmwproj.zip...** checks referenced game files against your install.
  - **Mod Management > Conflict Inspector**: read-only audit of DMM's loadout showing winning/shadowed/merged/identical files, conflicting "pick one" variants, split mesh/material/texture sets, full copies of DLC-updated files, and mergeable table recipes, with **Dry-Run in Conflict Inspector** for planned project builds and redacted **Export Report...**.
  - **Mod Management > Patch Health**: rates every project and DMM mod against the installed game build (**Verified Healthy**, **Auto-Rebasable**, **Stale / Review Needed**, **Incompatible**, **Unverified Third-Party**) with **Preview Rebase** and **Apply Rebase** for CDMW-authored mods only (third-party mods are strictly read-only).
  - Checked offline on test files and synthetic DMM folders only; DMM mounting of unified mods, in-game loading of loose tables, live conflict winners, and real patch transitions remain untested, and projects cannot yet pick a priority winner from the UI. AI apps (experimental) can read projects, conflicts, and Patch Health through read-only tools (`mods.project_list`, `mods.project_inspect`, `mods.dmm_conflict_scan`, `mods.dmm_patch_health_audit`).
- **Create New Item: Export loose files (DMM 5+, experimental)**: **Write mod folder**, **Send to DMM**, and **New painting...** now offer **Export loose files** so exported `.pac_xml` materials, `.pami` definitions, and `.dds` textures sit in game-relative folders on disk instead of inside `0036/0.pamt` and `0.paz`. Unchecked by default, remembered per item folder choice, and **Add to existing mod** carries files cleanly between packed and loose DMM exports. Checked offline against DMM 5.3.0; mounting and in-game behavior remain untested.
- **Create New Item: Stats, Perks & Prices (Step 4, experimental)**: unified step with five tabs (**Combat Stats & Prices**, **Perks, Sockets & Bonuses**, **Crafting, Repairs & Extraction**, **Item Rules & Advanced**, and **Game Tables / .cdpatch**) beside a **Live item summary** card. Adds **Ladder curve** (Linear, Smooth ease, Exponential, or x Factor) for stat columns, **Scale selected bonus across levels**, **All** / **Stat Gems** / **Abyss Skills** perk filters, a searchable socket-unlock material picker, and background index loading with **Retry**. All values are raw stored numbers; balance and in-game effects are unverified.
- **Create New Item: Visual Effects stage and HDR preview (Step 5, experimental)**: Step 5 is dedicated to **Visual Effects**, adding a **Stage** tab with **Backdrop** (Studio, Dark Arena, Dusk, Night Torch), **Light the item from the effect** (up to four clustered point lights on item and floor), **Motion** (Static, Idle sway, Weapon swing, Orbit path) for world-space trails, **Show stage floor**, and per-emitter mute/solo toggles. Stage settings affect the preview viewport only and are never exported. The shared HDR preview pass accumulates overlapping additive glow without per-particle clipping, composites bloom, and renders screen-space scene refraction, 2D sprite distortion, base/mask/normal maps, signed Fresnel rims, lit alpha smoke, GPU-instanced mesh particles, cubic B-spline ribbons, crossed beams, decals, 3D vector fields, baked spline tracks, and parent-child sub-emitter carriers. Offline approximations checked against shaders and shipped effect files; verify exported effects in game.
- **Create New Item: Dyes studio, Appearance finish & maps, texture overrides, `.cdpatch` companions, and `new_item_studio` AI tool (experimental)**:
  - **Dyes & Appearance**: **Test dyes (viewport only)** recolours dye mask channels using the game's dye palettes (or a labelled curated set when no game folder is set) or custom colours, and **Mask channels** highlights R/G/B regions in Layer Mask view (never exported; unverified in game). Appearance adds a **Material finish and maps** card with six finish presets, collapsible **Glow**, **Translucency**, **Surface colour and reflections**, and **Shader experiments** cards, a texture map list with thumbnails plus **Replace...** and **Reset**, and **Paint PBR / Masks in 3D...** / **Edit in Blender...** handoffs.
  - **DMM export additions**: per-part replaced textures and attached `.cdpatch` companion recipes under **Game Tables / .cdpatch** export into DMM mod folders (item packages, variant items with texture overrides, unsupported/missing tables, and conflicting/refused recipes stop with a clear reason). In-game behavior is unverified.
  - **AI connections**: `new_item_studio` controls the Visual Effects stage, Dyes preview, Appearance finish presets, and Step 4 tabs/ladder curves/`.cdpatch` companions and reads the studio state and summary card.

### Changed

- **Faster, non-blocking startup, loading, and workspace caching**:
  - Starting CDMW or opening **Motion & Combat** (including archive indexing, action-chart/baseline/wearable catalog preparation, Blender Bridge, and AI Connections startup) runs asynchronously and out-of-process where needed instead of freezing or stuttering the interface. **Motion & Combat** pauses background UI updates when switched away, and a single universal loading indicator next to the bottom cache status reports active background tool loading.
  - **Create New Item persistent snapshot cache**: saves parsed game tables, localized search index, and template catalogue in an automatically invalidated cache beside the active archive catalogue generation (reusing verified stock tables for `.cdmw` builds on clean installs), skipping full re-reads on launch while refreshing automatically after game updates, Steam repairs, DLC changes, or mounted mod changes.
  - **Workspace containment & automatic cache cleanup**: Motion & Combat audio auditions share Audio & Voiceover's bounded cache inside the workspace (migrating legacy adjacent `audio_audition_cache`), Create New Item preview caches, shader experiment textures/presets, and downloaded mocap models live inside the workspace (still reading older AppData files), Blender receives the system temporary folder instead of writing recovery files into CDMW's workspace, and startup maintenance automatically sweeps stranded frozen runtime folders, orphaned preview temp directories, and closed Blender Bridge link folders.
- **Create New Item: Visual Effects rendering fidelity and authoring studio (experimental)**: improved fire, smoke, ember, lightning, and magic effect fidelity, playback timing, and UI synchronization. Inherited lightning material overrides and larger effect meshes load and render reliably with HDR bloom calibrated from game light presets; sequential flipbooks and held looping sprites play at their authored lifetime cycle rates without erratic overspeed wobble; the effect library classifies looping vs one-shot effects from emitter dependencies instead of leaving them Unknown; and controls across Placement, Look, Layers, Emitters, Saved, Stage, and the playback toolbar stay synchronized. Previews remain offline approximations; verify exported effects in game.
- **Create New Item: Appearance, Glow, Step layout, and Output progress**:
  - Step 4 is now **Stats, Perks & Prices** (moving perks, sockets, and bonuses out of Step 5) and Step 5 is dedicated to **Visual Effects**.
  - **Appearance** sections start collapsed by default; **Material finish and maps** adds a synced part selector (clicking a texture row selects its part); **Glowing Rune** enables Glow automatically; **Surface colour and reflections** works on both template and imported models with inline status notes when unavailable (and disables 3D PBR Paint / Blender Bridge on templates with a clear reason); and **Glow** uses a perceptual `0-100%` strength slider paired with multi-mip HDR emissive bloom in the 3D preview (offline preview only; verify glow and baked materials in game).
  - Step **7. Output** moves the plan-building, mod-writing, and **Send to DMM** progress bar and status text into the lower-right **Destination** footer beside the action buttons.
- **Browse Archives: Edit Game Table Values upgraded for all 140 decoded static tables**: every decoded `.staticinfobody`/`.staticinfoheader` table now offers an **Edit Table...** button in the preview bar alongside **Edit Game Table Values...** in the right-click and **Tools** menus. Common tables expose curated fields (inventories, drop sets, items, shops, buffs, status values, stat changes, skills and skill trees, mercenaries, vehicles, royal supply, houses, bounties, gameplay switches, AI movement, and pushed objects), while **All safe values (Experimental)** (enabled automatically on non-curated tables) unlocks proven fixed-width numbers and switches while keeping keys, counts, and reference IDs read-only. Adds localized in-game row names, **Show more** paging, field filtering, **Show read-only fields**, an **Unsigned int / Signed int / Float** switcher for untyped raw fields, an inline **Bulk edit** bar (**Set**, **Multiply**, **Add** with optional **Min**/**Max** and live preview), **Open Existing Mod...**, **Export Loose Files...**, and automatic `.cdpatch` recipe embedding in exported DMM mod manifests for Conflict Inspector and Patch Health. DLC-only rows stay locked for DMM compatibility, only fixed-width values may change, and edits remain unverified in game. Create New Item keeps its existing table subset.
- **Placement & Animations renamed to Motion & Combat, and Speed & Prefabs tab dissolved**:
  - **Motion & Combat** replaces Placement & Animations with a full-height right-hand inspector (**Carry & Fit**, **Moves & Animation**, **Your mod**, and **Rig & Charts**) beside the 3D viewport and collapsible **Sequencer** dock (**Hide / Show** toggle), with compacted controls and a 2-column Armour slot grid.
  - **Speed & Prefabs** no longer has a standalone tab: animation speed lives under **Moves & Animation > Set Speed** (with live factor playback), AI movement and pushed-object tables remain editable via **Browse Archives > Edit Game Table Values...**, and Browse Archives' action-chart commands are now **Animation Speed in Motion & Combat (Experimental)...** and **Open in Motion & Combat** (legacy `speed_prefabs` routes remain for AI tools).
  - **One Your mod export**: carry edits, clip edits, animation speed sets, combat edits, and blend-space edits wait in a restart-safe draft and export together as one DMM mod (merging multiple edits to the same chart and still opening older speed mods). Sound events in action charts display their Wwise names instead of numbers. Except for chart speed scaling, the remaining mod payloads have not been tested in game.
- **Mesh Editor: Keep layers underneath (experimental)**: **Build Mod** now offers **Nude** so trimmed or revealing garments can stop cutting the skin they expose (whole-part hide rules from this or other equipment can still hide skin; cannot be combined with **Body hiding** on Morph & Refit outfits; test in game).
- **Crash recovery**: after an unexpected exit, the recovery prompt now also covers `.cdmwproj` project workspaces saved during that session alongside Mesh Editor drafts, without altering or deleting anything until you choose.

### Fixed

- **Mesh Editor and Texture Editor focus & hotkeys**:
  - Clicking inside the embedded **Mesh Editor** (or embedded 3D preview) now gives keyboard focus to the embedded viewport so `Delete` and Mesh Editor hotkeys (`1`/`2`/`3`, `G`/`R`/`S`, `Ctrl+Z`/`Ctrl+Y`, `F`, `Home`, `Esc`, `Ctrl+Shift+P`, etc.) work reliably instead of remaining captured by the parent window, and `Numpad *` (`NumMultiply`) works for bindings and the Command Palette.
  - **Settings > Shortcuts** accurately detects conflicts between Qt key labels (`Del`, `Num+1`, `PgUp`, `,`) and Mesh Editor bindings (`Delete`, `Num1`, `PageUp`, `Comma`).
  - **Texture Editor** hotkeys now support secondary keys from **Settings > Shortcuts**, save in portable format across non-English locales, sync immediately across open editors, and work inside the **Mesh Editor**'s docked **Texture Editor** panel without conflicting with shared Undo/Redo keys.
- **3D viewport display mode persistence & defaults**: changing **Display** (for example **Vertices**, **Wire**, or **X-Ray**) or other **Viewport** settings in the Mesh Editor stays local to that session instead of persisting across restarts and overwriting Browse Archives, Body & Face Finder, Create New Item, and other 3D viewports. Profiles previously stuck on a non-textured mode reset to **Solid (Textured)** on startup, and global viewport defaults (**Display**, **Lighting preset**, **Shadows**, **Ambient occlusion**, **Ground**, **Ground grid**, and **Reset Preview Settings**) are exposed under **Settings > Appearance > 3D Viewport Defaults** and **Preview Settings > Quality / Lighting**.
- **Create New Item: Visual Effects preview, placement, and prefab grafting (experimental)**:
  - Fixed **Build plan** failing during effect-layer prefab grafting (`"effect layer ... could not be grafted: no name-length field after 0x..."`, coincidental pointer-match rejections, and repeated effect-layer string checks) across weapon, armour, and multi-layer prefabs, and chained multi-layer preflight checks (checked offline; verify exported effects in game).
  - Kept multi-layer Visual Effects placement stable when adding layers, toggling visibility, switching active layers, or applying changes on held weapons and wearables (offline preview checks only).
  - Externalized oversized Visual Effects placement overlays into verified preview resources so dense custom weapons, character spawn surfaces, and large mesh/vector-field effects no longer fail with `"preview manifest exceeds its size limit"`.
  - Posed the reference character's hand into a closed grip from game motion clips for held weapons in **Model & Placement** and **Visual Effects** (leaving wearables, stowed items, and exported geometry unchanged).
  - Fixed unmodified emitter references, simulation preset loops, finite loop counts (preventing double playback and misclassified infinite loops), zero root-bounds fallback to emitter bounds, flat opaque squares on mask/distortion/single-channel/opaque DXT1/non-4pack/fallback sprites, Blood normal-map lighting, flipbook mesh particles, dual-layer companions, burst limits, opaque blend selection, alpha-test erosion, crashes on animated distortion curves, and drawing sprite distortion only for effects that actually declare a distortion texture (190 of 560 shipped emitters). Offline preview checks only; verify exported items and effects in game.
- **Create New Item: studio stability, Output progress, shops, and paintings**:
  - Fixed the **7. Output** Destination footer progress indicator showing a stuck blue `0%` dot during single-material or `0/N` plan-build stages by keeping initial/single-item stages indeterminate and rendering determinate bars with a visible track and no hidden `"0%"` text.
  - Fixed **Create New Item** DMM shop exports failing on Crimson Desert `1.0.0.3840` with `Truncated static record`, and skipped internal table row indices cleanly during item-record export.
  - Fixed **Create New Item > New painting...** on `1.0.0.3840` stamping item, gimmick, housing object, or icon string indices that collided with DLC tables, skipped unnecessary archive rescans on DMM painting export, and surfaced busy, cancelled, and failed build messages clearly in the dialog status and log panel (offline checks only; in-game paintings remain untested).
  - Hardened Create New Item studio layout and UI behavior: matched embedded UI sizing on startup and resize, restored the 3D preview cleanly across step switches and dialogs, stopped template selection on **1. Template** from starving page redraws, added isolated renderer fallback on **Retry** and automatic **Error Report** access on hard interface failures, fixed Dyes mask highlight staying on Layer Mask across lighting changes and restoring the prior view on **Off**, loaded game dye palettes as soon as test dyes show, made Step 4 perk lists grow with the window, restored ampersands in Step 4 tab titles, rejected free-typed text in the dye target box, stopped the **Model & Placement > Preview** status line from clipping below the workspace, and hardened draft/state/snapshot-cache validation.
- **DDS textures, Texture Editor, PBR Studio, Material Combiner, and 3D PBR Paint**:
  - Fixed imported normal maps and non-sRGB textures exported from Blender with PNG sRGB metadata being gamma-darkened when encoded to DDS (which tilted BC5 normals off-axis), and stopped opaque colour PNGs targeting sRGB DDS slots from being double-brightened.
  - Improved DX10/BCn header inspection, bounds validation, mip-chain size table updates, and sRGB vs linear conversion handling so encoded, previewed, and repacked `.dds` textures preserve color space, alpha channels, and mip integrity.
  - Fixed roughness/metalness/specular channel packing, alpha compositing, normal-map orientation (`+Y`/`-Y`), Ver2 layered blending, `.pac_xml`/`.pami` material parameter ranges and neutralization, and saved project round-trips across preview and export.
  - Aligned 3D PBR Paint and viewport GPU shaders for linear/sRGB sampling, height-to-normal generation, packed material response output, and undo history channel cleanup.
- **Skeleton & import resolution for DMM-mounted, local, `.pac`, and weapon/GLB meshes**: opening a `.pac` from **Mod Management > Mounted in DMM**, **Browse Archives > Files DMM adds**, or custom-named **Mesh Editor > Open Local Mesh...** resolves vanilla `.pab` skeletons and descriptors alongside DMM/local companions; direct `.pac` imports into **Create New Item** resolve their matching `.pab` skeleton to preserve authored armor weights; and importing sidecar-backed `.glb` exports or rigged `.glb`/`.fbx`/non-rigid `.pac` files onto static, rigid, or socket-attached weapon templates clears incompatible skinning cleanly instead of failing with missing-skeleton errors (offline fixture tests only; in-game equipping and animation remain untested).
- **Blender Bridge & 3D interchange (`GLB`/`glTF`/`FBX`/`OBJ`/`DAE`)**:
  - Fixed double-flipped normal green channels during Blender Bridge round-trips, accurate tracking of modified Blender textures and Non-Color image spaces, unity PBR multipliers, opacity/cutout modes, UV V-orientation, vertex color clamping, and COLLADA/MTL scalar and texture imports.
  - Fixed Blender's archive browser freezing or showing an empty list after browsing items in CDMW by eliminating per-row live name lookups, coalescing queued searches, dropping stale responses, and accelerating archive search, preview PNG caching, character/DDS pulls, and GLB fingerprints.
  - Fixed reloading saved `.blend` files, appending CDMW objects, restarting CDMW/Mesh Editor after **Edit in Blender**, or opening manually imported bridge `.glb` files so **Export & Mod** and **Edit in CDMW** recover package metadata or fall back cleanly without false duplicate-part errors.
  - Fixed returning edited meshes from Blender to route to the exact source file instead of an unrelated or multi-piece Mesh Editor tab, refuse mismatched targets cleanly, route topology edits on skinned meshes directly to replacement checks, and automatically include and weight newly added objects in the asset's collection alongside original parts.
  - Fixed Blender crashing on exit during Python shutdown while linked to CDMW, and made `CDMW.exe --bridge-daemon` track the launching Blender process so it exits promptly when Blender closes instead of lingering in the background (verified offline and against Blender interchange only; in-game rendering remains untested).
- **Motion & Combat audio, editing, playback, mocap, fit checks, and export**:
  - Fixed a crash when playing or looping combat moves with decoded timeline sounds, hardened background sound prefetch across rapid move switches, cleared stale Event Inspector selections when switching moves, and stopped active move audio when pausing, muting, switching moves, or leaving Motion & Combat.
  - Fixed Carry & Fit mirror planning and background character switches; Timeline zoom/scroll hit testing, Event Inspector field bounds and sound pickers, Combo Graph zoom feedback loops and conditional branch retargeting; Action Chart speed-sync duration scaling and atomic archive/mod export preflight checks; Driven Bones and Rig Behaviour selection/reset preservation; and Animation/Animate, Blender Bridge, Live Webcam Puppet, Video Tracking, and Viewport/Gizmo cleanup and error handling (offline checks only; in-game behavior remains untested).
  - Fixed **Check for clipping** false warnings on held weapons by ignoring the gripping hand, comparing against the game's original placement, and distinguishing unposed bind-pose overlaps from edited or animation-frame clipping.
- **Browse Archives & Item Finder: weapons sharing a scabbard**: fixed weapons whose sheathed prefab borrows another weapon's scabbard (such as *Wolf's Fang* borrowing *Fated Shadow*'s scabbard) no longer pulling the donor weapon's unsheathed mesh and icon into the item scope or loading two overlapping swords in the 3D preview; item catalogues rebuild cleanly to clear stale scopes.
- **Browse Archives: Edit Game Table Values dialog scaling**: fixed dialog font scaling, screen-fit sizing, and compact table row density.
- **Audio & Voiceover**: improved HIRC tree bank-load expansion and single-click chain inspection, and fixed Bus Mixer inspector faders, presets, filters, and pending-change tracking.
- **Mesh Editor: Morph & Refit base body with DLC armour**: **Load body** no longer refuses a base-game body (such as Damiane's) while editing DLC armour due to archive-root mismatch checks.
- **HKX Physics Editor localization**: fixed the **Values** page and tab label in Japanese, Korean, and Chinese so it translates as data values rather than principles.

### Docs

- **Wiki Error Code Library**: the Wiki's **Error Code Library** keeps every error code listed on the main page while linking each code's detailed explanation and recovery steps from companion files beside it, keeping every language's manual inside GitHub's single-page rendering limit. In-app Help is unchanged.
- **Help, GitHub Wiki (all 13 languages), and research docs**: added and updated Help and Wiki coverage plus the research overview and format capability inventory for **Audio & Voiceover** (`.pasound` name files), **Projects & Conflicts** (and Mod Management's four tabs), **Morph & Refit**, **Blender Bridge**, **Create New Item** (Stats, Perks & Prices, Visual Effects stage, Dyes, and Appearance), **Mesh Editor** (3D PBR Paint, Rig & Weights, Viewport Shading, and Open Local Mesh), **Motion & Combat** (unified Moves & Animation, combat timeline, Combo Graph, Your mod export, and Speed & Prefabs relocation), **Browse Archives > Edit Game Table Values**, and the **Unified Error Report** workflow, explicitly separating offline checks from unproven in-game behavior.

## [0.12.0-alpha.7-hotfix.2] - 2026-11-27

### Fixed

- **Create New Item (Crimson Desert `1.0.0.3840`)**: planning items that clone models or prefabs (imported models, DLC-only part templates, appearance variants, effects, glow, translucency, and body-visibility/shader/transform overrides) no longer fails on `1.0.0.3840`'s updated equipment visibility descriptor (`conditionalpartprefab_postfix.xml`).
- **Create New Item: `.cdmw` Item Packages & Template Search (`1.0.0.3840`)**: writing or composing `.cdmw` packages that join `ItemGroup_Category_Equipment` no longer fails on `1.0.0.3840` item-group tables, and **Usable items** in the Template step no longer omits `Pyeonjeon_Arrow`.

## [0.12.0-alpha.7-hotfix] - 2026-11-26

### Added

- **Archive Browser & Format Explorer**: added recognition and text/XML inspection support for `.pamu` shader permutation usage files introduced in Crimson Desert `1.0.0.3840`.

### Fixed

- **Import Replacement, Archive Previews, and Mod Exports**: preview cache folders, generated temporary directories, and remaining mod and preview outputs now take their folder's permissions (while keeping user access if a parent folder's permissions do not inherit), and locked or read-only preview cache folders no longer block **Import Replacement** or archive previews.
- **Mesh Editor: Import Replacement (Imported Materials & Textures)**: replaced Ver2 equipment and cloth models no longer turn mostly black with faint coloured fringes in game; their materials now bind neutral 50% grey beneath the imported colour texture so the full imported pattern shows cleanly in game.
- **Create New Item, Archive Browser & Game Table Editing**: updated game-table readers and writers for Crimson Desert `1.0.0.3840` (variable-length `.staticinfoheader` directories, indexed rows, and inline conditions across base and DLC tables), fixing the ItemInfo decode failure on updated installations.
- **Action Charts & Placement Studio**: added support for `1.0.0.3840` action charts (`2.06` layout and updated frame event sizes) while preserving compatibility with earlier charts.
- **Bow & Quiver Mods (Placement Studio, Attachment Patching & Create New Item)**: quiver and bow prefabs (such as `cd_phm_04_quiver_0020.prefab`) now resolve their weapon class for attachment patching, match all arrow/quiver meshes on multi-mesh prefabs for socket-attached imports in Create New Item, and automatically pair bows with their companion quiver descriptor rows and quiver socket files in Placement Studio.
- **Mesh Editor Startup Handshake**: prevented `cdmw_rust_mesh_editor_protocol_v1` handshake stalls and false timeouts when opening from Browse Archives or under heavy startup load (immediate `open_session_over_view` processing even if hidden/minimized, emitting `hello` before GPU renderer/texture setup, draining buffered replies on timeout, falling back to a standalone helper if a shared Browse process stalls, raising the initial handshake deadline to 30 seconds, and surfacing stderr diagnostics).

## [0.12.0-alpha.7] - 2026-11-24

### Highlights

- **See what DMM has mounted (experimental).** CDMW reads DMM 5's mount list, previews and opens the files DMM serves in place of vanilla, and the new **Mod Management > Mounted in DMM** tab shows every mounted file and where enabled mods overlap. Checked with DMM 5.0.4 only.
- **NPC Finder.** Look up an NPC by name or ID and see every armour piece, body, head and hair its appearance lists, then show, open or export them.
- **Speed & Prefabs (experimental).** A new Authoring tab makes a character's moves play faster or slower and saves the result as a DMM mod, with prefab and game table speeds alongside. Mostly untested in game.
- **Hair Tools (experimental).** Starter shapes, custom hair meshes, drawing in Edit hairstyle, a choice of donor material, and a Build Mod dialog that adds a new barber hairstyle through DMM. Not tested in game.
- **A faster CDMW.** Textures, models, item sets and the Finders show sooner, CDMW starts sooner, and the 3D views and editors respond more smoothly.
- **Import Replacement and the Mesh Editor.** Many refusals with imported materials and textures now work or say exactly what is wrong, PAM and PAMLOD models round-trip, and CDMW works from a folder with non-English letters in its path.
- **Every game prefab reads to the end** in the Prefab Inspector, so 268 large prefabs that were only partly read can now be edited.
- **AI connections (experimental)** reach many more tools as typed tools, including the HKX Physics Editor, sound banks, Action Charts, Textures > Recolor, Upscale and Replace, Create New Item's advanced editors and the Mesh Editor's camera and view. It is still a helper you supervise, not a mod maker.
- **Recolour armour and shape models.** **Material colours** changes the tints and dyes most armour gets its colour from, and with **Glow** it works on each piece of a set opened together. AI apps (experimental) can find a body region by its bones and reshape it with the Sculpt brushes, and they now see when the Mesh Editor stopped instead of being told a step worked. Not yet checked in game.

### Added

- **Mods mounted in DMM (experimental).** DMM 5 no longer writes mods into the game's folders: its DmmRuntime plugin serves them to the game while it runs, so alpha.6 and earlier showed only the vanilla file when you reopened a mounted mod. CDMW now reads DMM's mount list (`bin64\dmm\manifest.tsv`) and opens/previews DMM's mounted files in place of vanilla across Browse Archives, the Mesh Editor, the Texture Editor (even before a DDS preview finishes), and exports (keeping game tables vanilla, keeping Create New Item on vanilla files, and recording vanilla originals in **Build Mod** so **Update Mod** survives game patches). **Mod Management** now has two tabs (**Item Packages** and **Mounted in DMM**), and Browse Archives keeps a top-bar **DMM Mods** shortcut (with mounted mod count / status) that jumps straight to **Mounted in DMM**. **Mounted in DMM** pairs a left-hand mod list (with active and overridden counts and **Open Mod Folder**) with a filterable file table (`Overlaps / conflicts only`, `Meshes`, `Textures`, `Replaces game file`, `Added by mod only`, `Merged by DMM`, `Kept vanilla`), runs a read-only background check of DMM's enabled mods to flag overlapping files with calm amber status text and a selection detail bar, warns when enabled mods are out of sync with the current mount, copies a plain-text summary with **Copy Overlap Report**, toggles DMM vs. vanilla with immediate live preview refresh, filters Browse Archives, and opens active or overridden meshes and DDS textures safely in the editors for visual comparison. Browse Archives previews badge active mounted files (`DMM: <mod>`, `DMM Companion Files`, and full details), and opening a mounted file in the Mesh Editor announces the DMM mod in the status bar and draft tooltip. Checked with DMM 5.0.4 only; not yet tried in the built app or in game.
- **AI connections (experimental):** **app_dmm_mounted_mods** reads what DMM has mounted, whether CDMW shows it and the served files by game path. **app_dmm_added_files** finds and lists the files DMM adds and opens one mesh from them in the Mesh Editor, and **app_dmm_added_files_copy** copies them into a folder you allow. **app_settings_set** turns it on or off with `dmm/show_mounted_mods`.
- **NPC Finder** in Browse Archives. Search an NPC by name or character ID, such as Ross or `1001844`, and see every piece its appearance file lists: the armour from each `<Armor>` prefab with its slot and `.pac` file, then the body, head and hair. An NPC with several appearances has a variant list. Show the outfit or one piece in Browse Archives, open a piece in the Mesh Editor or Create New Item, list who else wears a piece, or export the list as CSV or text. Body & Face Finder has an **Open in NPC Finder** button. CDMW only reads the files.
- **AI connections (experimental):** the tools **search_npcs**, **npcs_outfit**, **npcs_wearers** and **npcs_open** give an AI app the same NPC lookups and actions.
- **AI connections (experimental):** an AI app can work the **HKX Physics Editor** with its own tools: open it on the selected file, change joint limits and stiffness within the editor's ranges, rename names, and save the edited `.hkx` file or a DMM mod with the package details it gives; each save asks you first. Swapping collision still goes through the editor's buttons.
- **AI connections (experimental):** an AI app can use **Edit Sound Bank as Loose Mod** and **Import WAV as Loose Mod** with their own tools: list a bank's values and what each object can add, change values, add or remove properties, replace a sound with an audio file, and write the result as a mod package with the details it gives. Each write asks you first. Adding or removing sounds in a random container still goes through the editor's buttons.
- **AI connections (experimental):** an AI app can work the **Action Chart Editor** with its own tools: open it on the selected chart, change the chart speed rate, an animation's timing values, clip, blend space and frame event fields, replace names everywhere, apply and read the chart back, and export the DMM mod to a folder, which asks you first. Send to DMM and Other Charts Playing This Clip still go through the editor's buttons.
- **AI connections (experimental):** an AI app can use **Add Bones** with its own tools: list a skeleton's bones, add child bones that the dialog checks, and save the skeleton as a mod package, which asks you first.
- **AI connections (experimental):** an AI app can use the **Prefab Inspector** with its own tools: list a prefab's objects and fields, change file paths, pass the review (its warnings still block unless the AI says to save anyway) and save a loose mod package, which asks you first. Placement values, adding or removing objects and item packages still go through the Inspector's buttons.
- **AI connections (experimental):** an AI app can work **Edit Game Table Values** and **Edit Skinned Decal** with their own tools: read a table's rows or a decal's settings, change values within the dialog's own limits, and write the DMM mod or the loose decal copy, which asks you first.
- The **command palette** (Ctrl+Shift+P) now lists the Browse Archives actions that were only in the file tree's right-click menu, such as **Open Prefab Inspector**, **Add Bones**, **Edit Game Table Values**, the sound and action chart entries, **Extract Selected** and **Export Folder**. Each acts on the selected file or folder, and when the menu would not offer it for that file the palette says why. AI apps (experimental) run them by id too.
- **Speed & Prefabs (experimental),** a new tab under **Authoring:** make a character's moves play faster or slower and save it as a DMM mod. It has three pages, **Animation speed**, **Prefabs** and **Game tables**, and opens no extra windows. **Action Charts > Speed & Prefabs (Experimental)...** or right-clicking an action chart opens it on that chart's set. Pick a character and a set (one action chart, such as Two-handed sword), set a factor from 0.1x to 5x for the whole set, per kind of move (attacks, jumps, guard and parry, dodges, draw and sheathe, movement, idle) or per move, review the changed values and export. **Moves named** gives a factor to every move whose clip name contains a text, such as finish or takedown; its slider is labelled **Factor for these moves**, stays greyed until a name is typed, and the label shows how many moves match. **Apply to: All listed sets** puts one set of factors on every set the list shows and writes them as one mod, after a summary of what changes and what is left out. **Start from…** offers starting points (faster attacks, quicker draw and sheathe, snappier dodges, slow-motion finishers; the numbers are untested) and **A speed mod you made…**, which opens a mod CDMW wrote so its sets show the factors it holds. Sets exported under one mod name collect in one mod, a set put back to 1x leaves it, and the charts that play the same clips can change too. The mods open in the Action Chart Editor and in Crimson Live Edit. Chart speeds were seen working in game through Crimson Live Edit; trying speeds in the running game stays there. **Show unused** lists the categories the open set does not use, and the notes on what has not been tested in game are in the tooltips of the **Experimental** badge, **Start from…**, the prefab search, **Scale Listed Prefabs** and the game table buttons. AI apps (experimental) can tick **Show unused** through `speed_workspace_edit`.
  - **Prefabs** page and **Prefab Inspector:** search the game's prefabs for speed values (scene cameras, spinning and wind-driven objects, cloud drift) with progress shown while they are read, and the list shows how many speed values each prefab really holds. Pick one and it opens in the Prefab Inspector beside the list with the new **Speed values** filter, and **Scale by factor...** selected number rows. **Scale Listed Prefabs…** scales every listed prefab by one factor and saves them as one item package. A prefab that is only partly read is never changed. Not tested in game. Effect emitter speeds are not offered, because CDMW's prefab reader does not reach them.
  - **Game tables:** AI movement speeds (`aimovespeedinfo`: move, minimum move and turn speed) and the pushed object speed rate (`gimmickinfo`) load in place on the Game tables page, with the rows beside their values, and are also in **Edit Game Table Values**. **Multiply** changes one speed on every row matching the search at once, such as the move speed of every wolf. Their width was checked on every shipped row; units are not known and the edits have not been tested in game.
  - AI apps reach all of it through the experimental `speed_` tools: show the tab on a page, set, prefab or table, put factors into its sliders and start its prefab search, list sets, read one, preview and export factors for one set or many, read a speed mod back, search and scale prefab speed values for one prefab or many, and read, multiply and write the table speeds. The `tables_editor_` tools also work the tab's Game tables page.
- **AI connections (experimental):** **app_turn_end** and **app_undo** now list the calls of the turn that undo cannot take back, such as Edit Translations changes, deleted files and exports, so the AI app can tell you. **app_settings_set** also sets the Real-ESRGAN NCNN and chaiNNer program paths, and the Blender program and DMM folder, each checked first. New tools press **Init Workspace** and **Export** or **Import Language File**, which ask you first, and return the report CDMW shows when the language file is done. **models_delete** deletes downloaded Model Library copies (never your own model files) after asking you, **models_change** previews a local model in Browse Archives, **models_state** lists a mirror model's file URLs, **placement_export** writes a Blender GLB, an edited animation or the edited files without making a mod, **placement_view** sets what the Placement viewport shows, **characters_finder** presses Body & Face Finder's buttons on a result (Show exact or related files, Open in NPC Finder, Create or Edit Hair), **characters_export** runs its Export FBX or Kliff's Character Creator look into a folder you allow, **research_change** refreshes Asset Research, resolves references and saves notes, **research_export** writes the texture analysis report, **research_read** also reads resolved references and UI rect rows, **translation_edit** machine-translates several rows, the lines shown or every line in one pass, and **item_icons_change** can open an icon source in the Texture Editor.
- **AI connections (experimental):** an AI app can open right-click menus and the drop-down menus of buttons such as **Action Charts**, read their entries and pick one, without the menu appearing on screen. A disabled entry is refused with the reason its tooltip gives, and an entry that exports, saves or deletes asks you first as its button would. This reaches every right-click feature of Browse Archives, including **Open Prefab Inspector** and the sound and action chart entries, through the generic **app_ui_act** tool, and the panels Browse Archives' **Actions** menu opens, such as **Edited Results...** and **More Filters**, through **app_ui** and **app_ui_act**. It is still a helper you supervise, not a mod maker.
- **AI connections (experimental):** an AI app can also select several rows of a list at once, tick a row's box (such as the rows **Textures > Replace** exports), edit a table cell where you could edit it, open and close tree branches, and press keys such as Esc or Delete on a control. A key that can delete, such as Delete, asks you first.
- **AI connections (experimental):** an AI app can select many Browse Archives files at once by path (**view_open** with **paths**), then extract the filtered list or a folder to a folder you name, export every selected model, export a model as OBJ with its neutral appearance, or list the paths of the shown, filtered or selected files, all through **files_browser_export**. Each export asks you first.
- **AI connections (experimental):** AI apps can read CDMW's Help topics, the map of what AI tools reach and the recent AI calls as MCP resources, and start from four guided prompts (find and extract files, edit a model, start a new item, review what the AI app changed). Each prompt reminds the AI app that it is a helper you supervise, not a mod maker. **Settings > AI connections** also shows a JSON setup entry for other MCP clients.
- **AI connections (experimental):** **new_item_build** can add the item to a mod you already made (**Add to existing mod**), keeping that mod's items. It no longer unticks the box; the plan is rebuilt on that mod first.
- **AI connections (experimental):** **new_item_send_to_dmm** presses Create New Item's **Send to DMM**: the item goes straight into DMM's mods folder, as a new mod or added to the mod you chose. It asks you first, and it replaces a copy CDMW sent earlier under the same name only when the AI app asks to replace it. You still enable and mount it in DMM.
- **AI connections (experimental):** **new_item_advanced** works the advanced editors of Create New Item's Stats & Prices step through their own controls: Item settings (item rules, repairs, extraction, use and charges, amounts), stats and passive skills, inventory, the extended definition and behavior trees, and game table changes. Each control checks values as it does on the page. Writing a stock item package still goes through the page's button. It also sets **Wearable by**, shows or clears the preview-only fitting reference and clears added bones. **new_item_export_rig** presses **Export rig GLB** into a folder you allow, which asks you first and never replaces a GLB already there.
- **AI connections (experimental):** **new_item_effects** can also edit the active layer's emitters, as the Emitters tab does: enable one, set its orientation, properties, size and opacity curves and sprite, or duplicate, remove or reset it, or start a custom effect from it. It also loads, saves and deletes saved effects by name; deleting asks you first. Emitter colour stops and recipe import and export still go through the generic tools.
- **AI connections (experimental):** **textures_recolor**, **textures_recolor_state** and **textures_recolor_build** work **Textures > Recolor**: analyze a mod, choose, edit, save, import or review a template, pick the targets and preview one, then build the variants into a folder you allow. The source mod is never changed and earlier generated folders are never cleared.
- **AI connections (experimental):** **textures_upscale**, **textures_upscale_state** and **textures_upscale_start** work **Textures > Upscale**: change the run settings, DDS Output, the backend and the mod package choices, add, change, reorder or remove workflow profiles and rules, assign a profile to matched files, and read **Scan**, **Preview Policy** and **Run Summary**. **Start** writes into a folder you allow, never replaces DDS files already there, and asks before going on with files that still lack a saved classification. **textures_workflow**'s Review & Export answer names the tools that export the page it opened.
- **AI connections (experimental):** **mesh_open** can open a worn set of two or more files together (**set**), as **Open set in Mesh Editor** does, or the parts ticked in the Scene panel (**ticked_parts**).
- **AI connections (experimental):** **mesh_draft_choice** can also press **Choose a Draft...**, which opens Drafts & Mods with the file's drafts for **saved_list** and **saved_change**. **mesh_export** also writes FBX, as the editor's **Export** menu does.
- **AI connections (experimental):** **mesh_session** presses the Mesh Editor's buttons after **Finish Edit Mesh** (Resume current edit, Start next edit pass, Add to Archive Browser, Check mesh, Return to Create New Item) and names the open draft and its project, as **Name Draft...** does.
- **AI connections (experimental):** tools that answer in pages, such as **search_archive** and **search_characters**, list the shape of their pages (MCP `outputSchema`), so an AI app knows where the rows, the total and the next page token are.
- **AI connections (experimental):** **textures_replace**, **textures_replace_state** and **textures_replace_build** work **Textures > Replace**: add edited files or a folder, choose where originals come from, Auto-Match, pick a local original, remove rows, and build the package into a folder you allow. The Review & Export dialog still goes through the generic tools.
- **AI connections (experimental):** the map of what AI tools reach now marks what has no tool on purpose: hair brush strokes, which need a hand on the pointer, and features the app does not have yet (Material Variants and Recolour, Make unique, tiled and procedural fills, normals from height). Enabling mods and their load order in DMM stays yours.
- **AI connections (experimental):** new Mesh Editor tools: **mesh_camera** reads or sets the 3D view's camera by numbers (angles, distance, target, or Frame All), **mesh_vertex_edit** applies the Vertex Parameters inspector's edits, **mesh_open_package** imports a Free Edit package edited outside CDMW, and **mesh_output_files** exports the Free Edit OBJ, the rig GLB, morph presets and fitting setups to paths CDMW checks first. **mesh_hair** also starts Hair's Change references and opens a hair texture in the Texture Editor. They need the Mesh Editor helper from this version.
- **AI connections (experimental):** new **mesh_view** tool reads or sets how the Mesh Editor shows and selects: selection shape, operation and X-ray, brush radius, strength and falloff, overlay colours, wire width and vertex size, and which parts are hidden. It also reads and sets the Mesh Editor's **Lighting** preset and the **Wetness**, **Exposure** and **Light rotation** sliders (with **reset** `look`), and says whether the current lighting uses them. It needs the Mesh Editor helper from this version.
- **Mesh Editor:** under the **Studio (fixed lights)** lighting, the View panel has **Wetness**, **Exposure** and **Light rotation** sliders and a **Reset** button. They change only how the 3D view looks, not the mesh or its files. Studio lighting now comes from a prefiltered studio environment, and the view also draws finer surface depth (ambient occlusion and parallax on height-mapped surfaces), eye refraction and a filmic tone curve that keeps cloth, leather, gold and skin colours true.
- **Mesh Editor: Hair Tools (experimental):**
  - **Create hairstyle setup** lets you tick **Choose donor material & textures...** to pick which donor supplies the shader, textures and card atlas, and keeps **Keep donor scalp cap** on by default to retain the fitted scalp base when drawing a new style.
  - Under **Setup**, **Starter shapes** can populate an initial **Cropped**, **Bob**, **Long** or **Ponytail** hairstyle with **Starter length**, and **Import custom hair mesh…** converts the hair session to import a custom GLB, FBX or OBJ mesh on the donor's Hair setup.
  - **Draw** works in **Edit hairstyle** as well as **Create hairstyle**, adding drawn locks alongside surviving donor sections without breaking their skinning, with **Target section** and **Strand card** strip choices (filtering out-of-range atlas islands) in **Draw** and **Appearance**.
  - **Build Mod** on a hairstyle now opens an export dialog supporting **Add New Barber Hairstyle (DMM Additive)** by default (writing DMM additive part-table operations and `.xml.patch` customization edits), **Replace Existing Hairstyle (DMM Loose Mod)**, **Add New Barber Hairstyle (Full Tables Archive)** as a fallback, a customizable asset stem, an optional PNG/JPG/WEBP/BMP/DDS **Custom barber icon**, and optional **Send directly to DMM**. Not tested in game.
- **Add to scene** in Browse Archives: right-click any `.pac` model and choose Add to scene to show it in the preview with the models already there (on the model shown, it starts a scene with that model), then search for more and add them too; Clear Scope ends the scene. **Remove from scene** in the Scene panel's right-click menu takes one out. **Open ticked parts in Mesh Editor** edits the collected models in one session, and Build Mod writes them into one mod. A scene holds up to 33 models; each is drawn in its own model space, so a weapon or prop sits at its own origin rather than in a hand, and a model you add shows its default material variant.
- **Select From Mesh Selection** in the Mesh Editor's Texture Editor panel: select faces on the model, or parts in the Parts list, then choose it in the panel's new Selection section. The pixels those faces cover on the open texture become the selection, combined by its Mode (Replace, Add, Subtract or Intersect), so paint, fills and adjustments stay on that piece. UVs outside 0-1 wrap as the model repeats the texture, and the panel says when mirrored or overlapping UVs put faces outside the selection on the same pixels. Faces that do not use the open texture, and detail textures, are refused with the reason. AI apps (experimental) can do the same with `textures_select_from_mesh`, and `textures_mesh_at` says which faces a texture pixel or the texture selection covers.
- **Material colours** in the Mesh Editor's Inspector: change the tints, wear tints and dyes a part's material already declares, such as `_tintColorR`, which is where most armour gets its colour (painting a texture does not change it). Pick a colour per row and choose **Apply colours**. The preview shows the change, every part that shares the material changes with it, and each colour keeps its strength. Build Mod writes the colours into the mod's material file. It works on a single piece and on each piece of a set opened together (Open set in Mesh Editor, or ticked Scene parts). Original colours come back with **Restore original colours** or Undo. Imported materials and materials that Shader experiments rewrite cannot use it. Not yet checked in game. AI apps (experimental) reach it through `mesh_part_options` and read the rows from `mesh_panels`.
- **Hair Tools, mesh islands and documents for AI apps** (experimental): `mesh_hair_setup` chooses the character, Create or Edit, the donor hairstyle and its options and starts Hair Tools; `mesh_hair` uses the panel by name (prepare sections, starter shapes, lock width and density, strand card, rigid sections, rebind, convert, name, the motion preview and display options) and says why a step was refused. Apply edited DDS, Change references and the new Import custom hair mesh take their file, or the head and body, from the request, so the AI app no longer waits on a chooser it cannot answer. `mesh_islands` selects, hides, isolates and shows mesh islands in the view and turns Island colors on or off; the output is not changed. AI apps can also open a mesh file from disk or one piece of a set on its own, close a document, switch the editable piece, jump the History list, show or hide reference pieces, and turn on Persistent edit colours, Weight colours and the material inspector's preview light. `view_capture` of the Mesh Editor now takes the picture from the editor itself, so it no longer needs CDMW to be the window in front. Hairstyles are still not tested in game.
- **Shaping a model for AI apps** (experimental): `mesh_landmarks` says which way the model faces, which camera angle shows its front, and where its skeleton's bones and their weighted vertices are, so an AI app can find a chest, hip or thigh instead of guessing coordinates. `mesh_select_region` selects vertices in a sphere, a box or by bone weight. `mesh_sculpt` draws a stroke of the Sculpt brushes (Inflate, Smooth, Pinch or Grab) with their falloff and mirror symmetry, as one Undo step, for smooth shape changes. AI apps are now told to work inside CDMW: they should not export files or write scripts to get around a missing tool, and should ask you first when CDMW cannot do what was asked. A Mesh Editor tool that leaves the editor stopped now reports a failure with the reason, and an export reports a failure when its file was not written.
- **AI Connection** tab in the Workspace Activity drawer, for AI connections (experimental): see live whether an AI app is connected, which one and since when, and each tool it calls with a summary of the arguments, the result or error, how long it took and when a job it started ends. The same call failing the same way several times in a row shows as one row with a count, so a retry loop stands out, and failed calls are marked. **Clear** empties the tab and **Open Log File** opens `ai-calls.log`, which holds the same calls.

### Changed

- **Settings > Appearance > Global font size** now defaults to 8 pt instead of 10 pt when no global font size is saved yet (including new installs and earlier installs that never opened **Settings**). Installs that already saved a global font size keep it until you change it there. **Lists / columns font size** stays at 10 pt.
- **Speed.**
  - Textures show sooner in Browse Archives. Going from one DDS texture to the next takes about a tenth of a second instead of half a second, and the previous texture stays on screen until the next one is ready instead of a loading page.
  - Item Finder and Body & Face Finder are ready sooner the first time they are opened after a game update or a new game folder: on the current game about 10 seconds instead of 15 and 8 instead of 12.
  - Models and full item sets appear sooner in Browse Archives and Item Finder the first time they are shown: on the current game a helmet in under 2 seconds instead of 4, and a full armour set in 1 to 3 seconds instead of 2 to 6. Large world models such as houses, towers and ships take 3 to 5 seconds instead of 6 to 8.
  - Textures of 4096 px open in the Texture Editor in about 0.3 seconds instead of 0.5 to 1.4, and 8192 px textures in about 0.7 seconds instead of 1.4.
  - CDMW opens sooner: the Settings tab, the Help window and several Browse Archives and Textures features load the first time they are used instead of at startup, and the Mesh Editor's and Texture Editor's own modules load in the background once the window is shown.
  - Item Finder and Body & Face Finder start building their lists once the archive is open and CDMW is idle, even when another tab is in front, and a list that is still being built is kept when you open a Finder instead of being started again.
  - Opening a full item set from Browse Archives in the Mesh Editor reuses the materials and textures Browse already prepared for the set, prepares the pieces side by side and skips copies it does not need.
  - Opening a texture in the Mesh Editor's docked Texture Editor checks it in the background, so the window stays responsive; opening another texture first cancels the earlier one.
  - Smoother 3D rendering, camera motion, and embedded window resizing in the Mesh Editor and Create New Item, with faster live texture updates from the docked Texture Editor.
  - Smoother painting, hovering, zooming, slider previews, and floating-selection movement in the Texture Editor, Transparency Painter, Effect Workspace thumbnail lists, and Replace Assistant archive picker, plus background Workflow Profiles file matching.
  - Smoother orbiting, zooming, socket dragging, animation playback, timeline scrubbing, and Before/After previews in Placement & Animations Studio, with non-blocking clipping checks.
  - More responsive typing, filtering, resizing, and tree/table loading across Prefab Inspector (with non-blocking **Where else is this used?** lookups), Speed & Prefabs (with background prefab opening and cached archive reads), HKX Physics Editor, Translation Studio, Mounted in DMM, Text Search, and large background extractions or conversions.
- **Browse Archives:** the **Parts** drop-down above the 3D preview is gone. The **Scene** panel beside the preview lists the same files and parts, shows and hides them, and loads prefab pieces such as a scabbard when you tick them.
- **Browse Archives** keeps showing a model while it is open in the Mesh Editor, so going back to Browse no longer needs **Refresh**.
- **Compact Workspace is the only layout.** Classic Workspace is retired: CDMW always opens in Compact Workspace, a saved Classic choice opens Compact Workspace, and **Settings > Appearance** no longer has a **Layout** choice. AI apps (experimental) can no longer set `ui/shell_variant`. Browse Archives' **Edited results** list opens from **Actions > Edited Results...** once the Mesh Editor has added a result.
- **One look across the tools.** Tables, trees and lists open with columns sized to their content that you can still resize, column widths you set are kept the next time the list opens or refreshes, hidden columns leave no empty strip at the right, and the whole row under the pointer is highlighted; Browse Archives' file list keeps its own columns. The tools share the same cards, command bars and spacing, including Research, Text Search, Mesh Editor Textures and Saved Work, Create New Item, Model Library, Item Icons, Mod Management, Format Explorer, Translation Studio and Placement Studio. Browse Archives loses the empty **Files** and **Preview** header strips above its panes.
- **Windows and scaling:** the first window fits the screen it opens on, a restored window that no longer fits is brought back onto the screen, and fractional Windows display scaling such as 125% or 150% is used as set instead of being rounded.
- **Action Chart Editor** shows an **Experimental** badge, with its notes in tooltips instead of long text.
- **Mesh Editor:** the **Textures** panel decodes thumbnails in the background for the parts you expand, so it stays responsive on models with many textures.
- **Mesh Editor layout:**
  - Compacted the top toolbar, multi-document tab strip, and editor header row, and removed the redundant **Mesh Editor** heading that crowded the top edge.
  - Hid the general **Textures** button and panel while **Hair Tools** is active, since hair recoloring and DDS editing belong in **Hair Tools > Appearance**.
  - Filled out the **Hair Tools** hairstyle grid cleanly across the available width without leaving an empty strip at the right or an extra bottom row for **Retry loading choices** when choices load normally.
  - Cleared the "Hair setup cancelled. The current scene is unchanged." message automatically after a moment and whenever another mesh or session opens or closes.
- **Mods mounted in DMM (experimental)** is now off until you turn it on in **Mod Management > Mounted in DMM** or Settings, so Browse Archives and the editors show the game's own files by default. CDMW turns it off once for everyone who had it on from the old default; turn it on again if you want it.
- **Import Replacement** with **Imported Materials & Textures** now warns when an OBJ names the same texture for roughness and metallic (`map_Pr` and `map_Pm`). Blender's OBJ export does this with packed or mask textures, and the Roughness and Metallic sliders then started from the mask, which can look like a dark mirror. Set both sliders yourself when you see the warning.

### Fixed

- **Textures missing in every 3D view.** When the Mesh Editor opened something whose textures could not be loaded, such as a draft whose texture files were gone, it switched to **Faces (No Textures)** and saved that as the view mode every viewport shares. Browse Archives, preview windows and each later Mesh Editor then drew models grey, also after a restart, until you picked **Solid (Textured)** again under **Display**. The editor still draws such a session without textures and says why, but it no longer changes the shared view mode, and it returns to the mode you chose as soon as textures are available. A profile left on **Faces (No Textures)** by 0.12.0-alpha.6 is moved back to **Solid (Textured)** once; if you want that mode, pick it again and it is kept.
- **Mesh Editor:**
  - **Hair Tools:** **Apply hair color** and **Apply edited DDS** now update live viewport textures together with the exported mod payload across Undo/Redo, and Hair drafts created from setup and finished Hair builds save properly to **Drafts & Mods**. Not tested in game.
  - **Drafts & Mods:** **Continue Editing** on a saved mesh or item-set draft now restores its textures and material layers. After a restart it opened the editor before Browse Archives had prepared the file's textured preview, so the draft came back in its raw textures, with wrong colours wherever a material is dyed or layered. It now waits for that preview, as **Open in Mesh Editor** does. Unfinished edits that are picked up again, and Undo steps from an earlier session, use the current textures when the archive index or the preview cache has been rebuilt since they were saved. Saved drafts whose material parameters were stored as whole numbers are restored too, and drafts that bring in a second archive model, as well as Hair drafts, keep their own copies of the layered material DDS files, so they survive archive cache cleanup.
  - **Drafts & Mods:** a new draft closed without **Finish Edit Mesh** brought its unfinished edits back only the first time. After **Continue Editing** and another close without Finish, the next open showed the unedited model, and an item set opened as its first file only. The unfinished edits now come back every time until you choose Finish or Discard. Drafts that already reopened without them get them back too, as long as nothing else was changed in the draft since.
- **AI connections (experimental):** **mesh_open** opens a file that is already the current row in Browse Archives. It used to press Open while the list was being rebuilt, so nothing opened, yet it still reported the file as opening.
- **Prefab Inspector** read some prefabs only partly. One example is `cd_spot_military_totalset.prefab`, which stopped 1% of the way in with "unexpected pointee header". The affected files include large spot, village and stage prefabs, the weather and post-process presets, boss arena pillars, carpets and decals. The reader did not follow several things these files use: objects a nested prefab overrides, components with more than 32 fields (spline decals, post-processing), lists that hold objects by value, list headers that carry extra keys, files that declare more than 256 types, and the older revision 13 and 14 layout. All 51,178 of the game's prefabs are now read to the end, against 50,910 before, and none is read less far. A partly read prefab can only have paths swapped for ones of the same length, so the 268 affected files can now be edited like any other, and they show every object. A few files that were already read fully now show the correct type for objects beyond the 256th declared type. Adding or removing objects in a list whose header carries such keys is refused, because CDMW does not yet know what the keys refer to and would leave them out of step with the list. Not checked in game.
- **Mesh Editor:** the **Tools** panel keeps its compact width when you open **Viewport**, **Output**, or any tool-button group, widening only while a tool's settings (or **Selection** / **Morph & Refit**) are open, and an open panel can now be dragged narrower down to the compact width. Tool-group buttons also use equal-width columns capped at three per row instead of uneven splits or sprawling single rows when widened, so single-word labels such as **Jiggle** never break mid-word next to taller rows while longer names such as **Vertex Parameters** and **Normals & Tangents** wrap cleanly between words. To fit two buttons side by side, the compact panel is a little wider than before (about 34 pt at the default text size).
- **Drop-down lists** across CDMW opened taller than their entries, with empty space under the last one, such as the four categories of **Speed & Prefabs > Find prefabs**. Each list now ends at its last entry. Long lists still stop at ten entries (or 40% of the screen) and scroll. A long list that opens above its box near the bottom of the screen now sits against the box instead of floating higher up.
- **Mesh Editor:** opening a model no longer stops with "Preview Core material graph DDS is missing" after the archive cache has been rebuilt. Browse Archives' saved preview of the model still pointed at texture files of the earlier archive index; the editor now prepares its own materials when those files are gone.
- **Mesh Editor:** applying **Import Replacement** with **Imported Materials & Textures** on a game model opened from Browse Archives closed the 3D view and left "The 3D view stopped again. Your edits up to the last completed step are kept; choose Finish or Discard." with only a Retry button, and the mesh unchanged. The material data sent to the editor still described the game's own layered materials after the imported parts took them over, and the editor refused it. Adding translucency, glow or shader controls to such a model refused it the same way. When the editor does refuse what CDMW sends, it now says why in the Mesh Editor and the activity log, and closing that way is no longer reported as a crash. A first stop in a new session (for example after **Start Fresh**) now restarts the view instead of being counted as a second stop of the previous one.
- **Import Replacement** with **Imported Materials & Textures** said only "Imported material ... has no proven target binding." in several cases. Each one now either works or says what is wrong:
  - A few game parts are drawn by a material with no textures at all, such as the `CD_PHM_00_Acc_00_0451_01` accessory of helmet `cd_phm_00_hel_00_0451` and the `mold` part of `cd_phm_00_hel_00_0468`. A correct import mapped to such a part was refused with that message. **Apply** now names the part and says it cannot take imported textures.
  - A model with a second material that is a plain colour, or that the MTL does not list, was refused with that message. It now names the material and says it has no texture. On a part with a normal map the same import was accepted instead, and that part kept the game's colour texture on the imported UVs. It is now refused the same way.
  - Textures named after the object instead of the material, such as `Helm_BaseColor.png` for an object named Helm, were found and converted and then refused. They are now used.
  - A DAE material name with a space at the end was refused.
  - When the material names no textures but image files lie beside the model, the message lists those files and says they are not assigned to the material.
  - 56 game materials have a name that starts or ends with a space, such as the cloaks `cd_phm_00_cloak_00_0446` and `_0447`. A part named that way lost its own textures in the lookup and was refused. The names are now compared without the space across Import Replacement, surface writes, glow/emission, translucency, and shader controls: before, such a part was refused with "Roughness and Metallic found no replaced equipment material to apply to.", or, with the sliders left alone, got no surface and came out mirror-like.
  - When the session holds the model's material file but none of the part's game textures, the message says so and what to do, instead of blaming the imported material.
- **Browse Archives:** **Open in Mesh Editor** on another file in the Scene panel, such as another piece of an Item Finder set, did nothing. It now opens that file (a prefab component whose own files are not prepared yet says to select it in the archive list first). Ticking a prefab component in the Scene panel now prepares and shows its textures too.
- **Item Finder** no longer draws two armours on top of each other for some items, such as Demeniss Honor Armor, Vyer, Arqus and Wakhan Leather Armor and Gwets Plate Armor. Their prefab lists other models than the one named like it, and that unrelated model was added to the worn set by its name and drawn over the item's own pieces. The set, and **Open set in Mesh Editor**, now leave it out.
- **Import Replacement** now uses the files the Mesh Editor session was opened with. It asked Browse Archives again at the first import, and Browse Archives keeps only its last four previews. After looking at four other files, or clearing the selection, the import stopped with "The archive worker is still preparing the selected file and its dependencies." however long you waited, or it could take another file's set, which may lack the model's textures. That set was then kept for the whole session and its draft.
- **Import Replacement** with **Imported Materials & Textures** onto a part whose game material has an empty parameter list in one of its variants, such as the boots `cd_phm_00_foot_0062` and the bag `cd_phm_00_bag_0029`, wrote the colour texture into a second, unnamed material block beside the real one. It now goes into the part's own material. Not checked in game.
- **Import Replacement:** two imported parts mapped to the same game part with **Imported Materials & Textures** were refused with "Imported materials require one source material part per target part." The message now names the game part and says to join the parts before exporting, map them to different parts or keep the original materials.
- **Import Replacement:** a roughness or metallic map saved as DDS in BC1 sRGB, BC3 sRGB or B8G8R8A8 stopped with "Unimplemented DXGI format" when the model was chosen, and every later import in that session was refused the same way until the import was cancelled. A game texture in such a format on the part being replaced did the same since alpha.6. Those files are now read with CDMW's own DDS decoder, and a file that cannot be read is named with advice to save it as BC7 or PNG.
- **Import Replacement:** an OBJ and MTL pair that was renamed after export, so the OBJ still names the old MTL, was refused with "Missing imported material library" and half of the file name. CDMW already read the MTL named like the OBJ; **Apply** now accepts it. When no MTL is found, the message gives the name as the OBJ writes it and where to put the file.
- **Browse Archives and Mesh Editor:** models are lit with the tangents stored in their `.pac` files, where the file has them, instead of tangents worked out from the UVs, so normal maps shade the way the game's do on mirrored and seamed parts.
- **Mesh Editor:** with a letter outside plain English in the path of the CDMW folder, such as a Chinese or accented Windows user name, every mesh failed to open with "native edit-session clone failed and Python fallback was blocked ... native mesh-core service returned an error". The mesh core read those letters as `?` and looked for a folder that does not exist. Morph snapshots under such a folder are fixed too, and so is the archive helper, which made building a mod fail with "The archive checksum helper is unavailable" and made other archive jobs fall back to slower Python code. The full archive reader failed the same way with non-Latin letters on English Windows: indexing a game that holds a file twice, and reading partial DDS textures, stopped with "No mapping for the Unicode character exists in the target multi-byte code page.", and archive worker errors now keep non-ASCII paths readable.
- **Browse Archives** no longer refuses to preview some files with "Preview dependencies could not be resolved": large uncompressed textures such as the world map fog bitmaps, the ICU `.dat` files, some tree impostors, and files named by an extension alone such as `.vce_meta`. Only a model still needs its complete set of related files before it is shown.
- World models that name glow maps the game does not include now show with their textures in the 3D preview instead of as bare geometry with "Textures unavailable". This is common: houses, lamps, gates and many other world models were affected. Those materials are shown without glow.
- **Browse Archives** no longer reports "Texture loading failed" for world models that are shown with their textures, such as beacons and other layered-material statics, and no longer loads such a model again in the background.
- **Browse Archives** no longer starts the first model over when the name index finishes while that model is still loading; right after opening a game this could turn a 5 second wait into 8 to 17 seconds.
- **Textures > Upscale:** with **Overwrite existing DDS** off, **Start** reported every DDS it rebuilt with the native encoder as skipped ("output DDS already exists"), because it checked for the file after writing it. Those files now count as converted; only DDS files that were in the output folder before the run are skipped.
- **Edit Translations:** **AI Translate** offers **The selected lines** when you select several rows, not only the first of them.
- **Browse Archives** keeps both copies when you export a file that is in the base game and in a DLC. A DLC package now exports under `dlc/dlc_01/0015` instead of `0015`, the **Package** column and the folder view tell base and DLC packages apart, and when two selected files still land on the same output path the report says one replaced the other instead of listing both as exported.
- **Browse Archives** search stays fast with filters that have many wildcards, such as `*a*a*a*a*a*b`. One took 18 seconds.
- **GLB export:** the position bounds match the stored values, so glTF validators no longer report an error for some world-space models.
- **Import Prefab Edit JSON** accepts a file saved as "UTF-8 with BOM", as Notepad saves it.
- **Collision (`.hkx`) JSON import** applies edits made under `collision_shapes`, the second copy of the shape list in the export. They were dropped with "no changes". Different edits in the two copies are refused with a message.
- **Browse Archives** previews of large animation (`.paa`) and collision (`.hkx`) files open in seconds. The keyframe scan of a large cutscene clip took up to two and a half minutes, and an `.hkx` preview built the whole editing document, which the preview does not show.
- **Browse Archives** previews run-length encoded `.tga` files, which are most of the game's, instead of showing an empty pane. A TGA that cannot be read says so.
- **Browse Archives** sound previews keep the details and the play controls at the top of the pane. Video previews show one line of details above the picture, with the rest on hover, so the video gets the height.
- **Textures > Edit** works again after a visit to **Replace**. The tool buttons, the canvas, Undo, **Actions** and **Save PNG** stayed disabled, with the status stuck on "Preparing replacement review...", until you picked another texture in the list.
- The **Texture Editor** keeps the colour stored under fully transparent pixels when it saves or exports, so a texture opened and saved without an edit comes out the same. Game textures keep real colour there for mip maps and edge filtering; CDMW set it to black, which can show as dark fringes in game.
- **Texture Editor:** the selection's **Feather** is applied once. Adding to a selection, **Grow**, **Shrink**, flipping or rotating the image, crop, resize and loading a mask or channel as a selection each blurred the selection's edge again.
- **Texture Editor:** after **Copy selection to new layer** or **Extract channel to new layer**, the canvas and **Save PNG** show the result straight away, not the image from before the command.
- **Texture Editor:** Paint, Erase, Smudge, Dodge and Burn, Soften and Sharpen work on a layer that reaches past the bottom or right edge of the canvas while a selection is active. The stroke was lost without a message.
- **Texture Editor:** an adjustment layer at opacity 0 stays at 0 when a project is saved and opened again. It came back at 100.
- **Texture Editor:** Multiply and Overlay layers over transparent areas show the layer's own colour, as image editors do, instead of opaque black.
- **Texture Editor:** a visible raster layer at opacity 0 no longer bleeds its RGB colour into fully transparent pixels.
- **Textures:** opening a saved project made from a texture that is already open gives the project its own row, named after the project file. It took over the texture's row and hid the open texture and its unsaved edits.
- **Mesh Editor:** on PAM and PAMLOD models, **Export** then **Open Package** then **Finish** works. It was always refused with "Changed geometry requires a source vertex map for every edited vertex", and on a PAMLOD also with "LOD identity metadata was not preserved". The same fix lets **Vertex Parameters** change positions and UV0 on these models, and a continued PAM or PAMLOD draft can be finished without making a new edit first.
- **Mesh Editor:** a PAMLOD keeps its lower LODs when its LOD0 vertex count changes, for example when **Include** hides a Part. CDMW left the file's level table stale, so a PAMLOD with several Parts was refused with "Lower LOD geometry transfer is unsupported", and a PAMLOD with one Part was written with wrong lower LODs. The game's one PAMLOD in the older version 3 layout was still refused for most such edits with "Rebuilt PAMLOD level block table does not validate"; it now keeps its layout. Not yet checked in game.
- **Mesh Editor:** **Import Replacement** on a PAMLOD, or on a PAM with a companion PAMLOD, no longer stalls when only a few vertices changed. Carrying the change onto the lower LODs could run for many minutes.
- **Mesh Editor:** GLB **Export** then **Open Package** works on models whose Parts share a material, such as many pots and props. Since alpha.6 it was refused with "OBJ sidecar material changed for submesh N". That message now starts "Package sidecar", since GLB and FBX returns use it too.
- **Import Replacement** accepts glTF/GLB models with a normal map that were exported without tangents, which is Blender's default. A model whose UVs are mirrored or split where the normal map's tangent direction changes, such as a body, stopped with "glTF UV bake source MikkTSpace requires unsupported topology splitting." CDMW now gives those vertices one copy per tangent direction, as Blender does when you export with **Tangents** ticked, and keeps their skin weights.
- **Export Language File** writes a file again. A string with no translation yet was written blank, so the export stopped with an error such as "Translation for '*_d.dds' is blank." A string not translated yet now keeps its own text, so the file still lists it for the translator.
- **Browse Archives** text and tag previews, such as an `.hkx` file's, fill the whole preview pane. The **Find** and **Wrap lines** row took half of the pane's height and left an empty band below the preview and the **Scene** panel. The separate preview window had the same gap on its **Preview** and **Details** tabs.
- **AI connections (experimental):** undoing an AI app's turn waits up to two seconds for the Texture Editor, Create New Item and Placement & Animations to show the step, so a step that lands a moment late is no longer reported as failed. The server's instructions name **app_job** for following long work, and **app_settings_get** points at **app_settings_set** for changing a setting.
- **AI connections (experimental):** a tool whose action saved CDMW's settings while no game folder was set was refused with "Only you can change this setting", because the save wrote the unset game folder as empty. An unset and an empty game folder now count as the same.
- **Mesh Editor:** **Generate Tangents** works on models whose UVs are mirrored or split, about half of the game meshes tried. It stopped with "mesh editor topology history missed an affected submesh". In **Free Edit** the split vertices are kept and Undo restores the part; in **Exact** output CDMW says the model needs Free Edit before anything changes.
- **Mesh Editor:** tools that Exact output cannot write are now disabled with their reason instead of being refused at **Finish**: **Flip Normals** (it reverses face winding), **Delete Selection** on PAM and PAMLOD models, and the normal and tangent tools on PAM and PAMLOD models, which store no normals or tangents (the game computes them from the faces, so these tools changed nothing in the file while reporting a change). **Free Edit** still offers them, and **Flip Normals** stays available after **Import Replacement**.
- **Mesh Editor:** **Normalize Weights** no longer rewrites the stored weights of vertices that were already normalized. A row that already summed to one was requantized on build, and up to 0.02 of an influence moved on most selected vertices.
- **Mesh Editor:** **Hair Tools** and **Fit to body** see the session's own archive files again. They looked for them on the wrong object, so Fit to body could not find the authored body, and Hair Tools depended on Browse Archives still holding the hairstyle's prepared files.
- **Mesh Editor:** the **Textures** panel now refreshes cached thumbnails when you change the UI font size or move between display scaling levels.
- **AI connections (experimental):** a numeric move, rotate or scale (**mesh_transform**) that goes past the model's original bounds finishes, as the same move with the pointer does. It was refused with "TOPOLOGY_BOUNDS_EXCEED_SOURCE". Deleting whole Parts through **mesh_topology** in Exact output is refused up front with the reason the Parts list gives, instead of failing at Finish, and the **mesh_mesh_action** and **mesh_topology** descriptions name the Exact-output limits above.
- **Create New Item:** **Additional item behavior** reads and writes book, paper, notice and recipe pages on game 1.0.0.3732, which added a texture rotation byte to each page. About 1,350 game items with pages could not be read there, so the editor's choices missed them, and adding a page to a new item stopped with "Unsupported or ambiguous compact ItemInfo layout". Pages keep their rotation, shown as **Page texture rotation**, and a new page gets 0.
- **Create New Item:** **Add to existing mod** on a mod made for DMM keeps the earlier items' parts, shop lines and item groups. A DMM mod has them only in its `CDMW items - shops and groups.json`, which the base ignored, so an earlier own-model item could not be used as a template, or silently used the template's model instead of its own (a backpack clone got the belt), and its clones joined no groups. CDMW now reads those operations back, accepting only the ones it writes itself, and the next DMM export restates them once.
- **Create New Item:** ship sails, cannons, figureheads and sterns and the speargun export for DMM with the default item groups. Their category groups exist only in the DLC's table, which DMM does not take from a mod, so DMM export and **Send to DMM** stopped at the last step. The DMM export now leaves the item out of those groups, and the plan warns about it beforehand. The CDUMM layout keeps them.
- **Create New Item:** 58 armour and gear templates can be saved as an item package (`.cdmw`), for example `Redsentinel_ChainMail_Armor`, `Rochi_PlateArmor_Armor`, `University_BackPack` and `Daeil_Band`. The game's own material files for them name textures the game does not ship (a missing slash, an empty file name), and the package check refused with "Unresolved item dependency". CDMW now leaves such a reference as it is and lists it in the plan's warnings. A missing texture in a file the item itself adds or changes is still refused.
- **Create New Item:** a template the game ships without any display name, such as `TestSword` (72 development leftovers), says so when you build the plan. It used to say "the ara table has no entry", which read as a problem with the Arabic text.
- **Create New Item:** the sealable item list of `KuKu_Pot_TwoHandSpear` and `Kuku_Pot_BackPack` can be edited on a clone. The game ships empty entries (item 0) in it, which the editor refused with "Item definition integer is outside its range".
- **Create New Item:** stat columns you added no longer carry over to the next template when you change templates.
- **Create New Item:** **Finish and return to Create New Item** uses the Mesh Editor edit once. It could stop with "Still busy with the previous step" or skip applying the placement again. With several Mesh Editor documents open, the imported model now stays linked to its own document: **Use Mesh Editor changes** reads that document, not the one shown, and **Open in Mesh Editor** switches back to its tab.
- **AI connections (experimental):** saving a Create New Item draft with **Game table** edits as a draft file works. It failed with "The draft holds an unsupported setting: TableFieldEdit".
- **Hair Tools (experimental):** the Cropped, Bob, Long and Ponytail starter shapes no longer fail every time, and Draw no longer hits the limit after a couple of dozen locks. Hair is now kept within the 65,535 vertices one PAC material part can hold: dense hair uses fewer card sections per lock, drawn locks take fewer guide points when they are short, and the Hair panel shows how many of the part's vertices are used. Hair that cannot fit says so instead of failing when it is applied.
- **Hair Tools:** **Import custom hair mesh…** no longer leaves Hair Tools when you cancel. The hairstyle is converted only when you apply the import, in one Undo step. After conversion the Hair panel keeps **Hair color** and texture editing, and **Reference pieces** shows or hides the character bust so you can fit the imported hair to the head.
- **Hair Tools:** drawn, generated and imported hair is now exported as static hair. It used to keep the donor hairstyle's cloth physics binding, which follows the old hairstyle's guides and could pull new hair out of shape in game. Original donor hair keeps its physics unless you paint it Static.
- **Hair Tools > Build Mod:** **Add New Barber Hairstyle (DMM Additive)** now says, in the dialog and when the mod is built, that DMM shows the mod as two entries and both must be enabled in DMM 4.4.0 or newer; the second entry's description now says it registers the hairstyle instead of talking about shops. Build Mod also warns when another mod in DMM's folder, or a mounted barber list, already uses the new hairstyle's barber slot. How the game handles two hairstyles at one slot is not checked yet.
- **Hair Tools:** a hairstyle that **Add New Barber Hairstyle** cannot copy is reported when it opens, in the Hair panel, instead of after grooming at Build Mod. This covers a missing hair physics file, a material without the game's Hair physics profile, textures outside the folders the export reads, and hairstyles that another DMM mod adds to the barber list; the setup dialog also names those. Replace Existing Hairstyle can still export them.
- **Hair Tools:** **Apply edited DDS…** now takes PNG, JPG, WEBP and BMP images and DDS files of another size or format, and converts them to the original texture's size, format and mip count, as the custom barber icon already did. **Apply hair color** now says that the barber's dye colours are applied on top of the recoloured texture in game.
- **Glow (experimental)** in the Mesh Editor now works on the pieces of a set opened together (Open set in Mesh Editor, or ticked Scene parts), as Material colours does; it refused them with "Open one piece separately before importing a replacement". Translucency, Shader experiments and the other panels that need one file now say to open one piece on its own. Glow in a set has not been checked in game.
- **Browse Archives** now exports NPC armour and clothing (`character/model/3_npc/`) to GLB or FBX with its skeleton and skin weights. The 0.12.0-alpha.6 fix for this never reached the export: the files Browse Archives prepares for a model did not include the player rig, so every NPC piece still offered only a mesh-only export with no weights. Human, orc, dwarf and goblin men take the male rig, women of those families the female rig, tall men their own rig, tall women the female rig, and demon pieces the male rig or, where they carry demon calf bones, the demon rig. Eight pieces have no rig: they are skinned to a bone or two that no skeleton in the game contains, so they can be exported only without a skeleton or weights, and the export now says so. When a model cannot be rigged for another reason, the message lists the skeletons it checked and how many of the model's bones each one lacks, instead of file names it looked for, most of which do not exist.
- **Mesh Editor textures no longer turn blurry on some opens.** Opening a model with Browse Archives' **Mesh** button while an Item Finder set was in scope, or from an AI app (experimental) before Browse Archives had shown the file, gave the editor its own low-resolution materials: the tiled fabric, lace and damask layers of a part were flattened into one 256 px texture. The editor now draws the same layered materials as Browse Archives, taken from Browse's set preview or after Browse's preview of the file is ready, and the set's other files shown beside the edited one draw them too. When the editor has no Browse preview to take them from, it prepares the same layered materials itself; the rare model it still cannot do that for now gets its fabric layers at the editor's texture size instead of 256 px.
- **Open set in Mesh Editor** and **Open ticked parts in Mesh Editor** no longer stop with "Direct preview requires a conserved Preview Core material graph." for sets such as Demenissian Council Robes. The set's pieces now take their materials from the textured preview Browse Archives already shows, as **Open in Mesh Editor** on one file does. A piece that has to prepare its own materials now gets the game's default for a texture its material names but the game does not ship, as Browse Archives does; a piece that still cannot be prepared that way opens with its textures prepared the slower way instead of stopping the whole set.
- **Mesh Editor** no longer stays on "Applying Mesh Editor select..." on large models such as Demenissian Council Robes. When a slow background step was given up just after the model opened, the first selection, and every edit after it, waited for good.
- **Mesh Editor** edits on large textured models answer in about a second instead of 6-14 seconds. The editor no longer passes each part's layered materials back and forth with every edit, Browse Archives' thumbnail and icon preparation pauses while an edit runs, and the automatic recovery save waits until the edit has answered. The editor also no longer leaves temporary files behind after each edit.
- **Browse Archives** fills in the **Item Name** column once item names are ready. Before, files listed before the names finished loading kept an empty column, and scrolling or other work in CDMW could restart the name loading again and again, so names sometimes arrived very late or never, even after Refresh or a restart. A name search or a first preview could also swap the full name list for a smaller one, leaving thousands of models (many of them `.pac` files reached through prefabs) without a name.
- **Browse Archives** no longer shows a long list of unrelated item names (Kliff coupons, House keys, Goyen and Kairos armour and others) on some house, door and window models.
- **Build Mod** to DMM: a mod built while CDMW ran as administrator now loads in the game. Its files kept the private permissions of CDMW's temporary build folder, so DMM could read them but the game, started normally, could not open them. Mods and other files CDMW writes now take the permissions of the folder they are saved to. Mods built with earlier versions need rebuilding, or their permissions reset.
- **Browse Archives** no longer stops a set's preview with "Preview timed out while loading" when the set is shown (with Add to scene, Item Finder or a search) while the same model's own preview is still loading. The timeout message no longer points to the removed Fast Detail option.
- **AI connections (experimental)**: Mesh Editor tools that were listed but failed or stalled now work.
  - `mesh_vertex_edit` takes the token from the new `mesh_vertex_inspect`. That tool reads the selected vertices' positions, UVs, normals, tangents, skin weights with bone names and cloth influence, and says which values can be edited and why not.
  - Refit's **Load Body** and **Load Armor** and Cloth's collision inputs from the game archives take the archive path the AI app names. Before, they opened a picker nothing could answer, and the Mesh Editor waited on it.
  - A Layers **Copy** sent by an AI app copies the current selection; it copied nothing before.
  - `mesh_build_mod` sets a hairstyle's package mode, Hairstyle ID, barber icon and Send to DMM, and **Include the body** is now applied.
  - Export Mesh File and Import Replacement wait for the editor and report a refusal. Import Replacement takes an FBX when a Blender to read it is already chosen.
  - The panel tools (`mesh_weights`, `mesh_morph`, `mesh_refit`, `mesh_cloth`, `mesh_layers`, `mesh_part_options`) and the topology and mesh-action params list each action's fields, typed. A wrong field is refused before anything is sent.
  - `mesh_geometry` also reads tangents, vertex colours, extra UV sets, bone indices and weights, morph targets and a PAMLOD's other LODs.
  - `textures_close_panel` closes the Mesh Editor's Texture Editor panel and keeps its edits.

### Docs

- Streamlined the README overview with direct Wiki links and updated **Help > Documentation** (and the prepared GitHub Wiki source across all 13 languages) for Mods mounted in DMM, **Browse Archives > Actions > Edited Results...**, Speed & Prefabs **Show unused**, updated **Hair Tools (Experimental)** workflows, and the removal of retired Classic Workspace and CDMW runtime-loading instructions.
- **AI Connections (MCP)**, a new Help and Wiki section in all 13 languages: what an AI app can do in CDMW, what is experimental or limited, how to connect Claude Code, Claude Desktop, Codex CLI or another MCP app, example requests, the guided prompts and resources, approvals and Full access, how the connection works and what to do when it does not connect. **Settings > AI connections** in Profile & Settings and the FAQ now link to it instead of repeating it.
- Help and the prepared Wiki manuals no longer say that a few NPC armour pieces ask you to choose a skeleton; in all 13 languages they now say those pieces have no rig and export only without a skeleton or weights.

## [0.12.0-alpha.6] - 2026-11-19

### Highlights

- **Edit textures in the Mesh Editor.** A Textures panel beside the 3D view lists every texture of the model; double-click one to paint or adjust it in a Texture Editor panel beside the model, and each stroke shows on the model as you release it. Mesh and texture edits share one Undo, are kept in the draft, and Build Mod writes the edited textures into the same mod.
- **Previews that look much closer to the game.** Browse Archives, the Mesh Editor and every other 3D preview now draw materials by the game's own shader rules (dye, layered Ver2 materials, symbols, wear, eyes, skin, hair, leaves, glass and more), with shadows, ambient occlusion, a floor, a new default **Studio (fixed lights)** lighting preset, and GPU texture previews.
- **A faster CDMW.** Previews open sooner and are cached, the Mesh Editor opens two to three seconds sooner, the window pauses far less while you work, and fewer programs run in the background.
- **Whole worn sets.** Item Finder previews and edits all the pieces an item wears together, with a **Scene** panel to show, hide and pick parts, and one mod for every changed file.
- **Mesh Editor tabs, a command palette and a Shortcuts page.** Open several meshes side by side, run any command from Ctrl+Shift+P, and change every key in one table.
- **Work that survives a crash.** Unfinished edits come back after CDMW closes unexpectedly, and a draft keeps its Undo history after a restart.
- **New in Create New Item and Placement & Animations:** your own pictures as new paintings, who wears creature, ship and vehicle gear, and finer control of where carried weapons hang.
- **AI apps can work in CDMW (experimental).** With **Settings > AI connections** on, Claude Code, Claude Desktop or Codex CLI can read and edit in every tool by numbers, as you would by hand, and ask you before anything changes. It is a helper you supervise, not a mod maker: check what it does and test the result in game.
- **CDMW never writes into the game folder any more.** The old overlay and direct-patch installs are gone; items reach the game through DMM.

### Added

- **Texture editing in the Mesh Editor.** Not yet checked in game.
  - A **Textures** button at the top of the Mesh Editor shows a panel beside the 3D view that lists each part's textures, with a small thumbnail, the role, the game file and the state. The list is compact and starts closed, one line per part; when several files are open, as with a worn set, each file is named once as a header over its parts. The panel docks on either side, floats as its own window and remembers where you left it, and the choice to show it is kept. Pointing at a part or one of its textures lights that part up in the 3D view without selecting it.
  - **Double-click a texture** to open it in the **Texture Editor** panel under the list, beside the model: the tools in two columns with the chosen tool's options, Layers, Adjustments and History, and the texture beside them, fitted to the canvas. Another texture opens in the same panel. The panel's text follows the Mesh Editor's size and Settings, and one status line at the bottom says whether the edits are kept and what the check for other game files found. **Close Editor** closes only that panel and keeps your edits. Closing the list keeps an open texture in view and widens the Texture Editor to about half the Mesh Editor, so the texture is drawn larger; **Textures** brings the list back.
  - **Each stroke or adjustment shows on the model when you release it**, including layer, detail and mask files the shader combines from a material, such as an armour's dye mask and detail layers. A colour CDMW makes from several files says **Not one file** and opens the file it is made from, or asks which; a file the 3D view does not draw directly says it is not shown live.
  - **One Undo history** holds mesh and texture edits: the Mesh Editor's Undo and Redo, and their keys pressed in the Texture Editor panel, take back the last edit of either kind, the model follows at once, and **Action History** names the texture an entry changed.
  - Texture edits are **kept in the draft** once it exists (Finish creates it) and come back on the model when you continue the draft after a restart. Until then the panel says they are not kept yet, and closing asks first.
  - A texture shared with other parts or other game files is named before you paint: a warning sign by the file name lists the parts it changes, and CDMW looks in the background, as **Find References** does, for other game files that use it.
  - **Build Mod** lists each edited texture and writes it at its own game path in the same mod, in the original's format, size and mips. An unchanged texture is not written, a texture-only change still builds a mod, and an edited texture that no part in the mod uses any more (deleted, **Include** off, or only on the body with **Include the body** off) is left out. Each texture's line says **writes**, **left out** or **blocked** with the reason, and the other game files the texture changes are named again.
- **Worn sets in Browse Archives and the Mesh Editor.** Item Finder opens an item's worn pieces together in Browse Archives, each file drawn in the material variant the item uses. **Set components** groups them by file, with visibility checkboxes, **Show all** and **Isolate**; selecting another file keeps the set visible and highlights its parts, and **Preview only this file** returns to one model. **Open set in Mesh Editor** edits the set together, with View and Include controls for each file and part, saved set drafts and separate output for each changed PAC; topology edits and paste stay within their source file, and oversized sets name the pieces left as reduced-detail references, and why, before the editor opens. **Open in Mesh Editor** still edits one piece with the others as references, and **Switch editable piece** uses the usual unsaved-changes confirmation. Set output has not been checked in game.
- A **Scene** panel beside the 3D preview lists the model's files and their parts, with a tick for each, **Show all**, **Isolate** and a right-click menu (Isolate, Show all, Hide, Preview only this file). It is resizable and names parts as the Mesh Editor does. Nothing is selected when a model is shown: hovering a part in the panel or the view highlights it, a click selects it, and a click on empty space or Esc clears the selection. In Browse Archives it is there for every model, lists a prefab component that is not loaded (such as a sword's scabbard) unticked until you tick it, and **Open ticked parts in Mesh Editor** opens every file with a ticked part as one session, its unticked parts hidden there. Model Library, Create New Item's preview, Character Finder and the reference preview window show it for models with more than one part. The Mesh Editor's Parts list has the same right-click menu, on hidden parts too.
- The **Mesh Editor** opens several meshes as **tabs**: opening another mesh while one has an unfinished edit opens it beside it, and each tab keeps its own edit, view and history. Finish and Discard act on the shown tab, closing a tab or CDMW asks about each unfinished edit, and a step that takes too long reopens only that tab's session. Up to four tabs keep their 3D view open; more are parked and reopen when shown.
- A **command palette** (Ctrl+Shift+P) lists the commands of the tool you are in and of the app, with their keys, recent ones first. A command that cannot run says why, as its button does. It opens from the Mesh Editor's 3D view and the Create New Item and Mod Management pages too, and every entry of the Mesh Editor's tool rail is in it; its Mesh Editor commands act on the tab you see.
- **Settings > Shortcuts** shows the keys of every command, the Mesh Editor's and the Texture Editor's included, in one table that fills the page, with a column each for the command, its keys, where it works and what it clashes with. Rows group by area and sort by any column, **Show** narrows them to conflicts or changed keys, and a clash is named before you save it. Double-click a key and press the new one to change it in place; **Change...** sets a second key, and **Reset to default** and **Restore all defaults** put keys back. Keys set in the Mesh Editor's or the Texture Editor's own shortcut windows appear here and carry over.
- If CDMW closes unexpectedly while you edit a mesh, the next start tells you which drafts were saved and offers to open **Drafts & Mods** on them. Edits still open in the Mesh Editor are no longer lost: the editor continues from them the next time you open the draft, one **Undo** away from the draft as you last finished it. A draft also keeps its **Undo history** after CDMW closes (up to 64 steps and 256 MiB a draft, as **Settings > Safety** says), so Undo steps back through the edits you finished before, for a new draft as far as the model as it was opened. The edits kept for a crash count toward that space, up to half of it, and never push out the three newest steps. Meshes opened from a file on disk are not autosaved, so there is nothing to offer for them and their history ends when they close.
- **Drafts & Mods** can **Combine into One Mod**: select two or more built Mesh Editor mods that change different game files, such as two pieces of one armour, and CDMW writes them into one new mod with every file and manifest entry. It shows what the new mod will hold before writing, and when two builds change the same game file it names the file and both builds and writes nothing. The selected mods are kept as they are, an output folder inside the game folder is refused, and Cancel leaves no folder behind. The **Game file** column now keeps file names whole and shortens the folders in front of them; a build that changes several files reads "first file + N more", and its tooltip and Details list every file. Combined mods have not been checked in game.
- **Viewport and lighting.** Previews and the Mesh Editor show a floor under the model, with grid lines, a red X axis and a blue Z axis, and the model's shadow on it; **Ground** and **Ground grid** turn them off, and icon captures and thumbnails leave the floor out. **Shadows** and **Ambient occlusion** switches for Textured and Game Outdoor views start on, and icon captures keep self-shadows on a transparent background.
- **Studio (fixed lights)** is a new lighting preset for the 3D previews and the Mesh Editor, and the default: lights that stay in place as you orbit and a lit room, set against the game's item icons so plate reads as bright steel, gold and brass shine, and cloth, leather, hair and feathers keep their own colour at the icons' lightness without a pale veil. Profiles that used **Neutral studio** switch to it once; a profile set to **Showcase** or **Dark** keeps its choice, and the other presets stay under **Lighting preset**. The game bakes its icons ahead of time and its files do not hold the lighting that made them, so this is tuned against the icons, not the game's own lighting.
- Browse Archives and the Textures replacement preview show supported DDS textures directly on the GPU, with RGB/R/G/B/A channels, mip selection and optional normal Z reconstruction. Fit, 100%, zoom and pan remain available. Unsupported textures fall back to image previews.
- **Material editing** (contributed by blablahandsome1212, issue #34):
  - Mesh Editor's **Inspector > Shader experiments** is reworked. Each slider starts from the value the source pac_xml writes and shows it as the original, with a reset per field and a live viewport preview while you drag. Built-in presets, presets of your own (save and delete), a model variant (**Index**) selector, a read-only view of the source material rows with **Copy rows**, and **Show original material** sit in the same panel. **Replace...** swaps a shader texture for a DDS or a PNG, TGA, JPG or BMP image encoded as DDS and reloads it when the file is saved again. **Rewrite with this shader's own parameter set** writes the net veil or layered glass with that shader's usual rows.
  - Shader experiments converts SkinnedMeshStandard_Ver2 outfits to the net veil or layered glass, baking their layers first. The optional **Replace the material outright (force)** rewrites any equipment material, such as Cloth or Cloth_Ver2, as the net veil or layered glass and lets you choose which source textures to keep; dye and layer colours are lost, and the panel says so. Not yet checked in game.
  - The November patch wedding veil (SkinnedMeshTransparency Ver2) previews as the game shader draws it: thread width from the wrinkle height map plus the lace detail layer, the lace repeated by its detail UV transform, and alpha x 0.99. **Thread width scale** and **Lace strength** sliders and lace repeat, offset and rotation editing are added; the lace edits are worked out from the shader and not yet checked in game. **Game screen size** sets the veil's net spacing in the preview.
  - **Drafts & Mods > Add Mod Folder** opens mods that ship only pac_xml material files, and large extracted folders through a model picker that filters by name and shader.
  - The viewport has background presets, a light direction that can follow the camera, and **Hide selection highlight** (Shift+H, also in Viewport settings and the shader panel) for judging a material on a selected part.
- Create New Item adds your own pictures as new **paintings** (GitHub issue 32): **New painting...** beside Find on the Template page. Choose a frame of the game by its size, a PNG or JPG picture, whether it fills the canvas or shows whole, and a name and description; **Add painting** puts several into one build. Each painting gets its own item, gimmick and housing object with new keys in a DMM mod folder, with its own picture texture, so no painting of the game is replaced; build more into the same folder to keep one mod. The dialog lists the frames with their game icons and shows the chosen frame to scale with your picture on its canvas, as soft as the texture the build writes; **3D view** shows the frame's own mesh from the game with your picture on it, and **Build log** shows the folded-away log. Custom paintings have not been tested in the game, and the template does not yet add them to a shop.
- Create New Item's Template page shows who wears gear that is not for a playable character. For a horse helm, a pet armour, the dragon's armour, a ship sail, a wagon seat or a war machine part, **Wearable by** lists the template's kind, the horse breeds, pets, ship hulls or wagons its models are made for, how many worn models it has, and whether it is limited to any. It only shows them; it changes nothing. A new **Worn by** choice beside the category filters the template list by who wears it, with how many templates each kind has. New items made from these templates are untested in game.
- **Placement & Animations' Carry > Fine-tune** gains finer control of where carried items hang.
  - It names what a change of a body point moves: select a point several items hang from, such as the left hip, and the note lists them, so you see that moving it moves the 1H sword, the daggers and the rest too. Changing a shared body point still saves.
  - **Over the other shoulder** mirrors an item that hangs from a back point with no left or right partner, such as the musket or the two-handed sword on the back, across the middle of the body, in each of the body's files. Not yet checked in game. Hip points keep **Mirror to the other side** under **Where it hangs**.
  - **Hang like…** copies the selected item's own point from another item's file, for example so a round shield hangs the way a tower shield does, as a patch of the item's own file. Every model of a shield type reads one shared file, and the note says that all of them change together. Not yet checked in game.
  - **On the back** moves one kind of item on the back without moving the others that share its body point: pick **Out from the back**, **Up the blade**, **Across the blade**, **Turn seen from behind** or **Tip out**, and step with **−** and **+**. **With the files in step** moves the other files that hang the same kind of item along with it, such as the sword's two sheath files, and one Undo puts them all back. The same moves as Weapon Carry's 2H tab give the same values as a Weapon Carry Core that moved Kliff's two-handed sword in game; a mod saved from CDMW this way has not been tried in game yet.
  - **Where it hangs** and **Fine-tune** explain a carry point that a body's game file lacks, such as female Kliff's musket point: another mod adds it (for example Character Creator Enhanced or Heroine of Pywel), and CDMW edits the game's own files, so it cannot move that point.
- **AI connections (experimental)** (Settings > AI connections, off by default): AI apps on this computer, such as Claude Code, Claude Desktop and Codex CLI, can connect to the open CDMW through `CDMW.exe --mcp-bridge`.
  - **Reading:** search the archives, items, characters, file text, the Model Library and Drafts & Mods; ask about a file (what it is, its bytes, its parsed content, what it refers to and what uses it), game table rows and game strings; read **Settings > Shortcuts**, the **Help** topics and the Mesh Editor's **Textures** panel.
  - **Using CDMW as you do:** read what is shown on any page and take a picture of a window; open a tool, run any command by its id, and press, fill, tick or pick any control, through the control's own handler so every rule of the page still applies. A file chooser or question an action would show is answered from the call, never left open on your screen.
  - **Editing by numbers, without the mouse,** in every tool on the rail. Each edit takes the same route as its button, so it is one Undo step, shows in the tool as it happens and is saved as a click's would be:
    - **Mesh Editor:** select vertices, edges, faces and parts by number; move, rotate and scale them; topology (delete, duplicate, subdivide, extrude, inset, loop cut, merge, weld, bridge, fill, Create Part), mirror, cleanup, normals and UV transforms; output (Exact, Replacement, Free Edit), findings, weights, morphs, refit, cloth, layers, hair colour and each part's options (shader experiments, emission, translucency, physics); Finish, every Build Mod option, Export PAC As and Export Mesh File. The answer to "Continue where you left off?" and the reason the editor cannot start are shown too.
    - **Texture Editor,** beside a mesh or on its own in **Textures:** tools and strokes, adjustments, layers and masks, selections, fills, reading and writing pixels by region, generating and deriving maps, export, compare and the output plan.
    - **Create New Item:** every step's fields, the model and its placement, effects and perks, the plan, Build, and saving or continuing a draft. **Placement & Animations:** sockets, routes, keys and clips by track and time, events, carry and draw timing, constraints, rig settings, playback, a picture of the pose, Undo and Save Mod.
    - **Everything else:** loading the archives, Browse Archives' extract and export, Drafts & Mods, Mod Management, Edit Translations, Search File Text, Model Library, Item Icons, Asset Research, settings and shortcuts, Diagnostics, and Undo or Redo of one assistant turn's edits across the tools it touched.
    - The Mesh Editor, Texture Editor and Create New Item were tried by an AI app against the installed game: a mesh opened, edited by numbers, undone and redone, finished and built into a mod. The other tools are covered by tests only.
  - **Experimental:** an AI app sees and acts through CDMW's controls one step at a time. It can misread a page or a model, choose the wrong part or value, and does not judge whether a mod looks right or works in game. Watch what it does, review every change before you build, and test the result in game; leave the approval questions on unless you are watching.
  - **Safety:** reading always runs. Anything that changes, writes or deletes asks you in CDMW first with its own kind, unless you allow that kind or turn on Full access. Under every setting, no tool writes into the game folder, changes the AI connection settings or the game folder, runs what removes or restores files in the game, or presses the buttons of its own approval question; a file a tool names to write is never an existing one. Every call is logged in `workspace\logs\ai-calls.log`.
- When CDMW closes because of a fault in its native code, it now leaves a small crash dump (`native-crash-<date>-<time>-<process>.dmp`, a few megabytes at most) in the profile's `logs` folder beside `native_fault_current.log`, so the cause can be read later even when the log shows no Python frame. The three newest are kept. Set `CDMW_NATIVE_CRASH_DUMP=0` to turn it off. Beside the dump it writes a short text report with the same name and `.txt`. It says where in CDMW's native code the fault was and names the objects the failing step was working on, which the dump alone cannot show. The dump also holds the memory its stacks point at.

### Changed

- **Placement & Animations:** changes on the **Constraints** and **Rig Behaviour** pages can be undone and redone like the window's other edits, and the animation editor has **Redo** beside Undo.
- **Materials in the 3D previews.** Browse Archives, the Mesh Editor, Create New Item and the other preview windows draw materials much closer to the game, by the game's own shader rules. Previews made before this release are built again the first time you open them. The previews still do not reproduce the game's lighting or post-processing.
  - **Dye:** dyed armour and clothing of the older material types (about 20,000 parts) show each of their up to three dye colours where the part's mask selects it; hair, manes, fur trims and feathers (about 3,700 dyed parts) take their dye over the strands' own light and dark, at full brightness and with the roughness the dye sets.
  - **Layered materials:** the newer layered types (Ver2) get their overlay colour map (about 17,500 parts), their symbol, such as the griffin on a great helm, at its authored place with its own relief, roughness and metal (about 520 parts), and the layers' relief at the strength the material states. Each spot's own map decides whether it is metal and how rough it is, so leather and cloth on a mostly metal part look matt and brass trim on leather shines. Layered materials without a colour texture of their own show their authored colour layers, and where two layers meet one or the other shows, as in the game.
  - **Wear:** rust, dirt and tarnish where a mask marks them, and scratches as changes of roughness, metal and tint.
  - **Other material types:** eyes place and size the iris and pupil by each eye's own settings, with a soft wet sheen; skin reads its material map as the game does; leaves, grass and fronds take the game's tint, per-side roughness and cut-out; BlendHeight crystal and stone parts show the layer chosen by height; wings, hair and feathers are cut out where their material asks for it; Ghost parts are see-through shells in their own colour (the shimmer and glow are not drawn); ship sails and WhiteHornHair get their colour layers; parts of the game's NoRender shader, such as the titan head's eye covers, are no longer drawn.
  - **Variants:** the Mesh Editor draws each file of an item set opened from Item Finder in the material variant that item uses, and Build Mod and texture edits work on that variant's textures. A PAC opened alone in Browse Archives shows the variant the prefabs in view agree on, and the preview's details say which variant is shown.
  - **Models:** items made of a main model and a `_sub01` or `_sub02` model no longer draw white or pale once the other model is shown (about 310 models); a model with a part whose texture repeats very many times, such as a ship's rigging, keeps its texture coordinates; heads include their eyes and teeth; models show geometry while textures arrive.
  - Polished metal now reflects the lighting preset's surroundings, so under **Neutral studio** and **Showcase** it can look darker than in alpha.5.
- **Speed.**
  - Model previews open faster in Browse Archives, most of all the first time an item is shown, and reselecting an item no longer checks its prepared files again while you wait. **Open set in Mesh Editor** prepares the set's files side by side and opens about a second sooner.
  - The Mesh Editor opens about two to three seconds sooner. Its 3D view starts while the model's session is being prepared, and once it is open a second one waits in the background for the next open (about 100 MB of memory, closed with CDMW). **Open in Mesh Editor** makes its tools usable sooner too: tools still being prepared say so and unlock by themselves, and parts you select meanwhile stay selected.
  - Opening a model in the Mesh Editor soon after starting CDMW no longer waits on background work: Finder thumbnails and Create New Item's table preload pause until the Mesh Editor is ready, which for the Honor Guard upper body cut opening from over 20 seconds to about 7. Mesh Editor sessions share the preview's texture files when both are on the same drive instead of copying them.
  - CDMW pauses far less while you work. Selecting a model or a set in Browse Archives or Item Finder, opening the Mesh Editor, Create New Item, Model Library, Drafts & Mods and the Textures workspace, opening a large texture, closing or finishing in the Mesh Editor and listing a lot of saved work each held the window for a tenth of a second to several seconds, and now answer at once or within a few hundredths of a second. Background work (the item table preload, Finder thumbnails and memory clean-up) waits while you click, preview or open the Mesh Editor, and runs when you are idle.
  - Fewer programs run in the background. Sets and other files opened in the Mesh Editor tab, the Create New Item and Mod Management pages, the 3D previews in Model Library, Create New Item and the placement, replacement, reference and Character Finder windows, and Character Finder's thumbnails are all drawn by the 3D preview that is already running instead of a separate program each, each texture is loaded onto the graphics card once, and CDMW's helpers no longer each carry a hidden console host.
  - The cache check that runs shortly after startup reads the cache folders several times faster, so it no longer slows down the first previews when the workspace cache holds many files.
- **One look for every viewport.** Browse Archives, preview windows and the Mesh Editor share **one view mode** and **one background colour**: every viewport offers the same list (Browse's material views and the editor's Faces, Wire, Vertices and X-Ray views), and changing either in one viewport changes it in the others. Lighting, **Shadows**, **Ambient occlusion**, **Ground** and **Ground grid** apply to all of them together too, and a change in one shows up in the others while they are open; Create New Item's **Dark mode** stays a choice for its own preview, which says so and offers **Use global settings**. Your earlier Preview view choice carries over, and icon captures are always textured. Normal Map, UV Checker, Part ID, Layer Mask, Material Response, wireframe and the other diagnostic views show a darker background so their colours stand out.
- Model previews show textures by default. **Load textures automatically after geometry** is now on for new profiles, and profiles saved before this release are switched on once; turn it off in Settings or Preview settings to keep previews untextured, and that choice is kept.
- **Help > Documentation** opens the online manual on the project's [GitHub Wiki](https://github.com/Ratty123/CDMW-Full/wiki) in your browser, in your interface language, instead of the built-in Documentation window, so there is one manual to keep up to date. The command palette's **Documentation**, About, the first-run guide, the **Docs** buttons of Textures' ordered rules and Placement & Animations' Help open the manual at their own section. The built-in window still opens when no browser can be started.
- CDMW no longer contains any way to install into the game. The archive overlay installs and CDMW's own game loading, switched off since the October 2026 DLC update, are removed with every page that managed them: **Install as an overlay** in **Create New Item** and the **Mesh Editor**, the Mesh Editor's **Restore Last Overlay Install**, **Include mounted items**, and Mod Management's installed overlays, item identities, recovery and virtual loader pages. Items reach the game through DMM, as before.
- CDMW no longer writes anything into the game folder. **Send to DMM** kept the item numbers it hands out in a `.cdmw` folder inside the game folder; they are now kept in the CDMW folder, separately for each game folder, so two game installations never share them. An existing `.cdmw` record is read and carried over on the next send, and never changed. CDMW's file writers now refuse any path inside a game folder: every game folder set or found while CDMW runs (changing the field keeps the previous one protected), and any folder that holds the game's archive index, in CDMW's background processes too. A mod folder, an extraction folder, a texture output folder, an item package or DMM's mods folder set inside the game is refused with a message, and clearing a folder (**Clear Root**, **Clear Workflow Roots**, a mesh export's earlier output) refuses the game folder and any folder that holds it. **Remove What an Older CDMW Installed...** also lists the game's `.cdmw` folder and offers to remove it, after carrying its item numbers over (merged with the ones CDMW keeps; when the two cannot be merged it says so and removes nothing) and keeping a copy of every item package it held in the CDMW folder.
- To take out what an older CDMW installed, use **Remove What an Older CDMW Installed...** in **Browse Archives**, beside **Restore Backup...**. It looks first and lists every folder, file and entry it will remove; it removes only what it can prove CDMW put there (the overlay folders CDMW marked, their mount-list and texture-registry entries, and the game loader CDMW's own record names) and lists everything else as not CDMW's. Your ASI loader and save backups are kept. It asks before removing anything, refuses while the game or DMM is running, and backs up what it changes, so **Restore Backup...** puts it all back. New backups are kept in the CDMW folder's workspace, where Windows' temp cleanup cannot empty them. On the current game version, Steam's **Verify integrity of game files** may be needed first; the check says so when it is.
- CDMW no longer contains the route that patched rebuilt meshes straight into the game's archive files, which nothing in the interface could reach any more. Mesh, audio and texture replacements are always written as mods. **Restore Backup...** in **Browse Archives** stays: it puts back the archive files an older CDMW version changed, from the backup it made then, and asks first. It again finds the backups those versions kept in the Windows temp folder. It writes back only inside the game folder CDMW is set to: a backup made for another game folder, or one whose list names a file outside it, is refused before anything is written, and the message names the file.
- CDMW keeps its temporary files in **workspace\temp** inside its own folder instead of the Windows temp folder, and removes what a crash left there after a day. Create New Item's Blender path, rig folder and preview choices, which were kept in the Windows registry and shared by every copy of CDMW, now live in the settings file; they are copied over once and the registry entry is left as it is. If the CDMW folder cannot be written to, CDMW says so at start instead of using another folder. A CDMW copy unpacked inside the game folder now says so at start and closes, because CDMW never writes into the game folder; move the CDMW folder outside the game and start it again. The mesh baselines kept for comparing edited meshes, the PAC XML profile index and Placement and Animations' work files also live in the CDMW folder now, not in AppData or beside the program; copies left in `%LOCALAPPDATA%\CrimsonDesertModWorkbench\mesh_baselines` are no longer used and can be deleted.
- OpenImageIO is no longer bundled, and unused Qt and audio libraries are left out of the package. CDMW uses your own OpenImageIO when it finds one; without it, the few sources that need it (.exr, .ptx/.ptex and layered .psd) say so and how to point CDMW at it.
- Pages that have nothing to show yet say what to do next, with a button that does it: Drafts & Mods with no saved work (or nothing matching the filter), Model Library with nothing loaded, Search File Text with no results, Edit Translations before it has a table, the Textures job with no textures, Item Icons with no icon sources, Asset Research before an archive scan, and the Ignored folders list.
- Font sizes in **Settings > Appearance** are labelled in points, as they always were, and the interface, list and log fonts all accept 6 to 16 pt. The Mesh Editor, Create New Item and Mod Management follow the same smallest size and density as the rest of the app, and the static replacement dialog's text now matches it. Buttons, fields and tabs grow and shrink with the chosen text size.
- Replacing an open mesh edit, or closing CDMW with one open, now asks **Finish**, **Discard** or **Keep editing** instead of a Yes or No question. If the Mesh Editor's 3D view stops unexpectedly, it restarts and your edits up to the last completed step are kept; only the step in progress is lost. A second stop within a minute offers Finish or Discard. Morph and refit data now finish loading just after the editor opens.
- Placement & Animations now saves a change to an item's own socket file for DMM as a `.sockets.xml.patch` that sets only the changed values, the form Weapon Carry's Cores use, instead of a whole copy of the file. A change a patch cannot express, such as a new attach point, still writes the whole file. Another mod that ships a whole copy of the same file, such as Weapon Carry's 2H Sword on Hip parts, may override the patch, so turn that part off; the README says so.
- **Body & Face Finder:** double-clicking a body or face opens its exact files in Browse Archives, as **Show exact files** does.

### Fixed

- **Create New Item** works again on game build 1.0.0.3732, which added a byte to every item record and failed with "ItemInfo row 2200 did not decode". Items made on 3732 keep the new values from their template, and tables from earlier builds still read. When a later patch changes the item format again, the error now says that none of the game's items decode with the formats this version knows, instead of naming only the first row. The 146 random-box use actions with a built-in reward, unreadable since the 2.05 patch, can be chosen again.
- Material files (`.pac_xml`) larger than 240 KB are read in full. CDMW read only the first 240 KB, which caused several problems:
  - In **Create New Item**, an imported model over a large template material file, such as the upperbody of Demian's Leather Armor, got a material file that was cut off partway through. **Build plan** then stopped with "Physics XML cannot be edited without preserving its structure".
  - Armour with several material sets lost the textures listed past the cut, and previews could fail to find a texture that the game files hold.
  - **Import Replacement**, in-game mesh swaps, donor materials, Source Mix and the material sidecar editor dropped every material past the cut.
- Mesh Editor's **Import Replacement…** and Create New Item's armour weight transfer no longer write a model's lower LODs as its full-detail mesh with most triangles left out, which shows as holes in the model at a distance. A part whose shape is unchanged, such as armour that only gets new weights, keeps its original lower LODs with the new weights; a replaced part uses its whole mesh at every distance, and the import warning now says so instead of describing a different case. Not yet checked in game.
- Rebuilding a PAC whose source has a part with no visible triangles, or triangles hidden by an island exclusion, no longer writes edits into the wrong triangles or the wrong part, where one part's new geometry could be stored under another part's name and the last part dropped. Such parts are carried over as they were, or the build is refused with a message.
- PAC part and material names longer than 32 characters now read back exactly; some could come back cut short or as `unknown_…`. Exporting a part name with non-ASCII letters or more than 120 characters is now refused with a message, instead of writing `?` in place of letters or cutting the name.
- A PAC that declares more than four LODs is now refused by the mesh writers instead of being rebuilt with its extra data treated as a LOD.
- Archive Browser exports NPC armour and clothing (`character/model/3_npc/`, such as the Greymane Cloth Armor pieces) to GLB or FBX with its skeleton, instead of saying no candidate skeleton resolves the bone palette and offering a mesh-only export. NPC gear ships no skeleton of its own; it now takes the player rig of its race, as the NPCs wearing it do: men of the human, orc, dwarf and goblin families the male rig, women the female rig, the tall family its own, and the "ndem" family the male rig its NPCs are built on. A handful of pieces (about 10 of 1,700) still ask you to pick a skeleton.
- Closing a model and opening it again with **Open Selected Mesh** keeps the materials it first opened with. It could rebuild them from the native package with parts and materials paired wrongly, such as the veil's shader on the crown parts. Contributed by blablahandsome1212 (issue #34).
- Preview Core publishes each batch's shader family from the texture binding that names the part's own material. It took the family of the batch's first binding, its base texture, which can belong to a sibling part's material. Reported by blablahandsome1212 (issue #34).
- Material layers read per-part inputs where Preview Core writes them, under `dds_textures.material_inputs`, instead of only the batch's top level. Contributed by blablahandsome1212 (issue #34).
- The material combiner bakes a detail layer's UV transform with the game shader's sign on a vertically flipped image, so a layer with a Y offset or a rotation lands where the game puts it. Reported by blablahandsome1212 (issue #34).
- Mesh Editor **Hair Tools** load Kliff's, Damiane's and Oongka's hairstyles again. Since a game update the setup window stopped at "The hair icon must be a contained ui/texture DDS path" (Damiane) or "The hair slot must contain a valid default choice" (Kliff, Oongka), because the game's hairstyle tables now list hairstyles its barber hides, without an icon, and no longer name a default. **Edit hairstyle** lists those hidden hairstyles too, marked "not offered by the barber"; a mod built from one is offered by the barber and borrows an icon. Hairstyles whose mesh the game does not ship are left out instead of showing an error. In-game behaviour of a hairstyle built from a hidden one has not been tested.
- **Retry loading choices** in the Hair Tools setup window asks the archive catalogue again instead of repeating the same read, and says so. When a character's hairstyle table cannot be read, the window names the file and the hairstyle at fault and what to do, instead of only inviting another retry.
- Cancelling **Apply edited DDS…** in Hair Tools no longer closes the Mesh Editor session and the hair work in it.
- **Create New Item** imports model archives that hold small, highly compressible textures, such as a flat gloss or mask DDS, again. They were refused as "compression ratio is unsafe"; that check now applies only to large files, and the size limits that guard against oversized archives are unchanged.
- In **Create New Item**'s Model & Placement step, the Preview box under the viewport (**Refresh preview**, **Capture icon…** and the status line) stays on the page in a short window, such as a laptop at 150% scaling; the viewport gets smaller instead. The Preview and Fitting reference boxes also stack when the column is too narrow for both, and the status line grows to fit its text, instead of being cut off.
- Hair Tools: an edit still being prepared is no longer dropped when you apply a hair colour, open or apply a hair texture or change references before it finishes; the editor asks you to wait. Erased locks no longer stay selected, a **Select** click no longer pauses the motion preview, and a root click beside the head no longer regroups the selection. Draw and the root tool say to start on the scalp, and a rejected hair edit is named in the Hair panel.
- The **Hair Tools** setup window no longer reloads the 3D view each time it finishes checking another hairstyle, so the preview stops flickering while a page of large hairstyles is checked. The hairstyle you select is checked next, so **Start** becomes available without waiting for every hairstyle listed before it.
- Hair Tools can play motion on an existing hairstyle after **Prepare existing hair sections**, even when some original sections have no grooming guide. Those sections move with the head without swinging; set their root to make them swing. Before, Play refused with "Motion preview needs grooming guides or rigid attachments for every section".
- A hairstyle opened from Character Finder is fitted to its own character instead of the one last chosen in Hair Tools.
- **Sharpen** at its default strength now sharpens a game texture's fine grain. Strength scaled both the sharpening and how much of it was blended in, and the sharpened image was rounded before the blend, so at 25 % a stroke over gentle shading, such as an armour's detail layer, changed nothing. At 100 % it is as strong as before.
- A **Hue / Saturation** or **Vibrance** adjustment with its sliders at 0 no longer changes the texture. Its colour maths worked in 8-bit steps, so adding one moved most coloured pixels by a few levels, and the texture counted as edited for **Build Mod**.
- The Texture Editor's brush **Opacity** is now the most one stroke covers: a stroke at 30 % stays at 30 % where its stamps overlap, and **Flow** is how much each stamp adds as they build up. Opacity used to act as a second Flow, so a 30 % stroke built up to nearly full colour along its length. It applies to Paint, Erase, Smudge, Dodge/Burn, Clone, Heal, Sharpen and Soften, and to Create New Item's transparency brush. A pen's pressure now scales the opacity where each stamp lands, so a lighter press paints a lighter stroke.
- **Recolor**'s **Preserve shading / luminance** keeps each pixel's brightness and gives it the target colour's hue. A dark target colour on a lighter texture came out as a flat, over-bright pure colour (a dark blue turned every pixel the same vivid blue), so the shading was lost.
- The Texture Editor's **Recolor** in **Replace selected color** mode changes only colours within the **Recolor tolerance** of the source colour. It turned nearly every pixel into the target colour, whatever the tolerance, because the colour distance was worked out in 8-bit numbers that wrapped around. Recolor also no longer stops CDMW for several seconds on a large texture.
- **Body & Face Finder** no longer stays on "Opening interactive preview…" when the row it selects is the one its 3D preview already shows, as after a search or a filter change that lists the same first result. It happened most easily once another preview had run, for example after Item Finder's **Show Exact Links**.
- Mesh Editor's **Import Replacement…** can now set **Roughness** and **Metallic** for imports onto creatures, which came out wet or polished with the sliders greyed out. The wyvern's and dragon's bodies and most other creatures use the older standard materials (Standard, Cloth, Fur, Emissive, BlendHeight), whose game shaders take roughness and metalness from the material's `_sp` texture. **Imported Materials & Textures** dropped that texture, so the surface sat at roughness 0, and the sliders only knew the Ver2 armour materials. They now write a uniform `_sp` texture there. Eyes, hair, skin and the anisotropic horse coat keep their own surface, the average of their game `_sp` texture, instead of the roughness 0 the import left them at: an import that also covers a creature's eye no longer greys the sliders out for the other parts, and the mapping step names the parts they do not apply to. Not yet checked in game.
- Mesh Editor's **Import Replacement…** with **Imported Materials & Textures** no longer leaves a part mirror-smooth when its model uses a different material in another variant. Some game models, such as the south-faction armour `cd_m0001_00_so_phm_ub_33005` built from parts of other armours, give one part an armour (Ver2) material in one variant and an older standard material in the other. The default surface looked the material up by part name, so the armour variant's surface texture was written with no file, which the game reads as roughness 0, and the other variant took 50% roughness instead of its own. Each variant now gets the surface of its own material and game texture, and a surface is never written without a file. A part's textures in the second variant are now read too, so that variant's default surface is its own game surface (on 33005, 55% roughness and full metal) instead of 50% and no metal. Not yet checked in game.
- Mesh Editor's **Import Replacement…** no longer makes an import look wet when **Roughness** and **Metallic** are left alone. **Imported Materials & Textures** drops the game part's surface texture, which left roughness at 0, a mirror, unless a slider was raised. Apply now gives the import its own roughness and metallic maps (OBJ `map_Pr`/`map_Pm`, glTF roughness and metalness), which were detected but never used, or its `Pr`/`Pm` values, and otherwise the game part's average surface, such as the wyvern body's 47% roughness. The sliders start at that surface and only change it when moved; a moved slider sets one value for the whole import, as before. Not yet checked in game.
- **Refresh** and **Scan** in Browse Archives show the update as running from its first step, the check of the game version. During that check, which takes a while after a game update, **Refresh** used to keep reading Refresh while **Scan** and the game folder field stayed usable; now **Refresh** reads **Cancel** at once and stops the update, and **Scan** and the folder field wait until it ends, as they do for the rest of the update.
- CDMW no longer risks closing with an access violation after a window's buttons or rows were moved or removed, for example while **Mesh Editor** tabs end their edits as Browse prepares Item Finder icons. PySide kept its record of layout entries Qt had already deleted, and a background job started later could be handed that old record in place of its own. CDMW now drops those records when Qt takes a widget out of a layout.
- CDMW no longer closes with an access violation, or stops responding, when a background job ends at the moment its window lets go of it, for example when **Finish** in the **Mesh Editor** runs while a background search is still working. Such a job could be deleted twice, by its window and by its own thread, a race that busy work such as Finish made likely. Background jobs are now deleted once, by the window, after their thread has ended.
- **Finish** in the **Mesh Editor** no longer fails at once with "Resident C++ morph_state failed." after the mesh helper was slow for a moment, for example while other work kept the computer busy. When one of the helper's jobs took longer than it was given, the helper closed that edit's session, as it should, but CDMW still took the session for open, so every later Morph & Refit query and Finish were refused for the rest of the edit. CDMW now opens the session again from its own copy of the mesh, also after the helper has started again. An edit that was using Morph & Refit at that moment says that its Morph & Refit state was lost, instead of finishing without it, and an edit whose last changes were still held only by the helper refuses to finish rather than finishing without them.
- When the **Mesh Editor**'s mesh helper cannot answer a Morph & Refit query, the message now says why, for example "Resident C++ morph_state timed out after 5 s." or the helper's own reason, instead of only "Resident C++ morph_state failed.". CDMW's diagnostics log also names the helper command that failed.
- The **Mesh Editor** opens a model again after a finished edit that deleted every face. It used to refuse with "CDMW session payload is invalid: file reference type or count is invalid".
- Opening a model in the **Mesh Editor** while Browse Archives still showed its quick preview could give it the wrong materials: grey cloth, shiny blue sleeves and a noisy surface on armour such as `cd_phm_00_ub_00_0374`. The open now waits for Browse's full preview (the status bar says so) and then opens with the model's real materials.
- Mesh Editor's **Build Mod** with **Keep layers underneath** ticked no longer fails when the edited garment never cut the ticked layers, such as Lowerbody on the pants themselves. The mod is built without its own shrink rules, and a note names the layers the garment does cut. When Build Mod does fail, a message now says why instead of the progress bar closing with no mod. While it reads the game's prefabs the progress moves, and it says when it is writing the mod, instead of one message that looked stuck. After **Cancel** its progress window stays closed while the build stops, instead of coming back as if the click had been missed.
- When the archive backend stops unexpectedly, **Copy error report** now includes the worker's exit code and, for common Windows crash codes, what it means, such as a file removed by antivirus or a CPU instruction the worker cannot run.
- **Texture Recolor** now changes material colours, such as `_tintColorR`, in character armour. Their long file paths gave every colour in the file the same name, so **Build Variants** finished without changing any of them. The rewritten `.pac_xml` also keeps its original encoding mark and line endings.
- Mesh Editor's **Import Replacement** now explains why **Imported Materials & Textures** cannot use a piece mapped to a helper part such as a helmet's `_inside`. Those parts keep the game's material, so instead of the unexplained "no proven target binding" refusal at **Apply Replacement**, the mapping step warns as soon as you choose imported materials and names the piece and the part. Map the piece to a main part, join it with one before exporting, or keep the original materials.
- Placement & Animations no longer refuses to save a change of a weapon's own point that only one item type reads. The check counted every row naming the point on any item, so changing the tower shields' `Spine2_B_Shield_ChildSocket` was refused because the round shield row names the same point, although it reads another file. Points are now counted per socket file; a point that several rows read from the same file is still refused.
- The **Mesh Editor** no longer keeps a processor core busy while nothing changes. Its 3D view drew every frame straight after the last, as fast as the graphics card allowed; it now draws only when something changes. A **Finish** chosen while an edit is still being applied, in the editor or in CDMW's Finish, Discard or Keep editing question, now waits for that edit and then finishes; before, it could be dropped and nothing happened.
- In **Textures**, the Upscale controls no longer scroll sideways at large text sizes: when they do not fit beside the preview they move above it, and back once they fit. Replace's queue keeps its Selected file row on one line where the page has room.
- CDMW's own programs now open files in folders deeper than Windows' 260-character path limit, which a long user or profile name can reach: texture conversion and previews, model previews, the archive index and the Mesh Editor's mesh work no longer fail there. If a Mesh Editor draft cannot be saved after a change, the editor now says so until a later save succeeds; before, the failure went unnoticed.
- **Texture Replacer Review** loads the item you select while the previous item's preview is still preparing; before, its panes could stay on "Preparing..." until you picked another row.
- Mesh Editor's experimental **Create cloth guides** now builds when the chosen LOD has triangles that merge into a line where a seam is welded, or that are too thin to store; before, it refused the whole part with "Welding the guide source produces a degenerate triangle". Those triangles are left out of the guides only, the model itself is unchanged, and the panel says how many were skipped on which part and LOD. A part with nothing left, or a piece that nothing holds any more, is refused with its name. Vertices that need **Reduce skinning to four bones** and edges shared by more than two triangles are now refused with the part, the LOD and how many there are, too. As before, the guides are not checked in game.
- Create New Item's **Wearable by** choices no longer offer Kliff, Damiane or Oongka for gear that a playable character does not wear: horse gear, pet gear, armour for ridable creatures and the dragon, ship parts, wagon parts and war machine parts. Adding a playable character to them gave an item that character cannot wear.
- Mesh Editor's **Create body slider** and **+ Create** scroll the slider creator into view when it opens. With a long tool panel above it, the creator could open out of sight.
- Portable builds no longer fail to start because an unrelated installed tool supplies an incompatible ICU library.
- Closing CDMW while the Mesh Editor is open no longer reports an error.
- The Mesh Editor shows a model's companion parts, such as a head's eyes and teeth, as read-only references with the same materials as Browse Archives. Before, a head opened without its eyes. A head opened with its eyes and teeth ticked in the **Scene** panel shows them in the head's own face shape.
- Character Finder previews no longer freeze the window intermittently while thumbnails finish loading.
- Mesh Editor's **Delete unavailable** message names the operation it is waiting for, and gives the Free Edit advice only when the output mode is the reason.
- **Preview Settings** stays on the page you are on. Changing the Lighting preset, or any other setting on Quality or Lighting, moved the window to Camera Input.
- Showing, hiding, renaming, moving or choosing a geometry layer in the Mesh Editor no longer freezes the window while a draft is being saved.
- In the Mesh Editor, Esc clears the selection when there is nothing else for it to cancel or close, as a click on empty space in the view does.
- Gimmick rows from game 1.0.0.3663 decode again; CDMW had refused every one of them, base and DLC, with "Invalid compact static presence flag." The update added two fields to each gimmick and a new kind of condition, which moved the numbers of most later condition kinds. Condition, interaction, character, inventory and minigame rows that use those conditions decode again too, and rows from earlier game versions are still read. Browse Archives shows these rows' fields again. Not yet checked in game.
- With monitors at different scales, such as 150 % and 100 %, the Mesh Editor's text no longer comes out 1.5 times larger or smaller than the rest of CDMW. The editor kept the scale of the monitor it was first opened on; it now uses the scale of the screen CDMW is on, and follows when the window moves to another monitor.
- **Item Finder** lists arrows in a new **Weapon > Arrows / Ammo** group instead of under Armor (Explosive Arrow showed under Head). Words from translated names or from a model's file names, such as French *plate* or the *head* part of an arrow, no longer put items in armor groups.
- **Body & Face Finder** shows a head with the eyes, brows and other facial parts that the appearance wearing it uses, in the preview and in **Export FBX…**, instead of a head without eyes. The eyes and teeth take the head's own face shape and size. **Show exact files** still lists only the head file.

### Docs

- Help's **Profile & Settings** topic, and so the Wiki manual, explains **Settings > AI connections**: which AI apps can use CDMW's tools and what those can do, which of them ask first, how to turn them on and add CDMW to an app, and that no tool writes into the game or changes these settings. The Claude Code line on that page now adds CDMW for every folder (`--scope user`), and a packaged CDMW.exe that cannot reach the app writes why to the AI app's MCP log.
- Help and the prepared Wiki manuals explain worn-set previews and editing, lighting controls, layered materials and GPU texture inspection in all 14 interface languages. The expanded Mesh Editor and Create New Item FAQ is retained.
- Help and the Wiki have worked examples in every language. Mesh Editor gains **Blender round trip**, the Blender export settings that bring an edited game mesh back (Selected Objects, Attributes, Use Vertex Color > Active, Include All Bone Influences), plus examples for leaving a part out of an outfit and replacing a game mesh with your own model. Create New Item gains a first renamed-sword test, a weapon from Blender and armour or clothing from Blender. The FAQ answers why a returned mesh is refused, a mirror-like imported surface, wrong size or turn, FBX import and the vertex limit.

## [0.12.0-alpha.5] - 2026-11-14

### Added

- Mesh Editor's **Export PAC As…**, available after Finish, saves just the PAC with a chosen name and path, remembers the destination and replaces existing exports. Edits needing companion files explain why Build Mod is required.
- Archive Browser's experimental **Edit Skinned Decal...** changes stored texture references and decal settings in supported PASEQ sequences and saves a loose copy. Missing settings retain their defaults; unchanged saves preserve the original file. In-game blending, attachment and removal remain unverified.
- Mesh Editor's Import Replacement accepts a rigged model weighted to bones the original model does not use, such as two hairstyles merged in Blender. **Move to Parent Bones** keeps the weights and moves those bones' weight to their nearest parent bone the original model uses; Create New Item offers the same as **Move weights to parent bones**. The experimental **Add Bones to Model** keeps the weights exactly by adding the game bones to the model's bone list; such models have not been tested in game.
- Mesh Editor's **Viewport > Display** has a **Base Color** choice. It shows each material's base color texture, with its tint, without lighting or reflections, so dark or very reflective models are easier to read. Like **Solid (Textured)** it needs resolved textures, and it changes only the preview.

### Fixed

- Action charts from game 1.0.0.3663 decode again. The update made one per-animation record larger, so 99 of the 560 charts, mostly creature and NPC charts plus Kliff's `ai_basic_lower`, stopped with errors such as "onHitEventInfoArray ... run past the end". Placement & Animations' **Measure** under Timing reported one chart as unreadable, and the Archive Browser could not inspect those charts. Charts from mods made for earlier game versions are still read. Not yet checked in game.
- Create New Item reads the updated shop and reward tables in game 1.0.0.3663 instead of stopping with "Invalid compact static presence flag." Earlier compact layouts remain supported, and shop and reward exports preserve the updated fields. Use a DMM version compatible with the game update. Not yet checked in game.
- Helmets, masks, glasses, hair accessories and other models that follow only a few bones now find their skeleton. Create New Item no longer stops a rigged import onto such a template with "The selected template has no unique matching skeleton", and Archive Browser exports them to GLB or FBX with the armature, bound to the bone they follow, instead of asking to export without a skeleton. Weapons and other models that follow a bone of their own still export without the character armature.

### Docs

- The Wiki has one Documentation Index section in every language, with duplicate lists removed from Home and the index itself. Help and the Wiki now group the FAQ by tool, with concise answers about Mesh Editor exports, Blender, weights and saved work, plus Create New Item templates, fitting, placement, installation, body cuts and cloth limits.

## [0.12.0-alpha.4] - 2026-11-10

### Added

- Create New Item has experimental **Wearable by** choices and a separate **Fitting reference (preview only)** section for models installed through DMM. Browse current Character Creator, Female Armor Fit and Female Armor Module files by equipment part and linked item name; their models and textures stay out of exports. Wearer choices travel with the new item, and unrestricted templates show all characters as allowed. New parts use additive registrations in DMM 4.4.0 or newer. Automatic fitting and in-game compatibility remain unverified.
- Create New Item's Model & Placement step lists the item's worn components and ground model. Untick a component to leave it out of the export without losing its import; a left-out component no longer cuts the body, hair or clothing layers underneath. Set **Body underneath** per component, including which clothing layers to keep, or copy it with **Apply to all worn components**. The Output step's **Components** tab summarises the export. Item packages (.cdmw) keep the template's body cuts; send a DMM mod folder to keep what is underneath.
- Experimental **cloth paint** for models imported in Create New Item. In Mesh Editor, the Cloth page's **Cloth paint** section paints cloth with **Brush** (drag over the model; **Eraser** removes it), or the whole model with **Paint whole model**, from 0 (follows the bones) to 1 (swings fully), and **Show cloth paint** colours them. Create New Item says beside **Template cloth / physics** whether the model is painted, and warns when the option is off. With **Template cloth / physics** on, **Apply placement** ties painted areas to the template's own cloth, and the rest follows the bones, instead of copying cloth from whichever template vertex was nearest. Choose a template with cloth whose shape roughly matches your garment. A cloth-painted item can be saved as a DMM mod folder or an item package (.cdmw); the package checks that the painted cloth has its guides and a cloth profile, and still refuses template cloth on a model that was not painted. Not yet checked in game; the preview does not show cloth movement.
- Cloth-painted models in Create New Item can get experimental **cloth guides of their own**. Set **Painted cloth** to **Gets cloth guides of its own (experimental)**, and **Apply placement** removes the template's cloth guides and builds new ones from the painted area, so the garment no longer needs a template whose cloth matches it. The cloth hangs from where paint meets unpainted areas and from pins painted with Mesh Editor's **Pin brush**; a whole-model paint needs pins. A large painted area is thinned to the limit of 1,024 cloth guides, and a separate painted piece that nothing holds, such as a button, follows the nearest held cloth. **Cloth profile** chooses how the new cloth moves from the game's catalogue; the template's profile is kept otherwise. The new guides are not shown in the preview and are not checked in game.
- Mesh Editor's experimental **Create cloth guides** can hold the cloth with painted pins instead of, or together with, a pin height. Under **Cloth pins (experimental)**, **Pin brush** and **Unpin brush** paint where the cloth attaches and **Pin selection** pins the selected vertices; tick **Use painted pins**, then **Create / update guides**. The panel says when the pins changed after the guides were made. Pins are saved with the draft. Not checked in game.
- Mesh Editor has experimental **Collision shapes** editing under **Mesh Data > Cloth** with **Experimental features** on. Resize, move, copy or remove the shapes cloth collides with, for a model's own shapes and for body and head shapes loaded under **Collision sources**; **Scale all sizes** resizes every shape at once. The cloth preview uses the edit, Undo/Redo and **Restore source shapes** bring the original back, and **Build Mod** includes the edited file. A model's own shapes change that model only. Body and head shapes live in a file every model on that body uses, so shipping it changes them all and conflicts with other mods that ship the same file. A new shape can only be a copy of an existing one, mesh shapes cannot be resized, and files in a layout CDMW does not read are refused. In-game collision is not checked.
- Mesh Editor's **Import Replacement…** has **Roughness** and **Metallic** sliders under **Imported Materials & Textures**. Imported armour often looked like polished chrome because the game takes no roughness from the colour texture; raise **Roughness** for a duller finish. They start from the model's own roughness and metallic maps or values when its MTL or glTF has them, set one value for the whole import, and work on the Ver2 equipment materials that armour uses. Not yet checked in game.
- Mesh Editor's **Import Replacement…** has a **Weights** choice for a rigged model: **Keep Imported Weights**, **Reduce to Six Influences** or **Transfer from Original**. A model weighted to another rig, with more than six bones on a vertex, or with no matching skeleton now reaches the mapping step instead of being refused; hover an unavailable choice to see why. **Export Rig GLB…** in Parts saves the model with its game skeleton for weighting in Blender, and FBX models are read through the Blender chosen for Create New Item. Creatures, mounts and other models that are not items no longer need Create New Item to keep or transfer weights. Not yet checked in game.
- Placement & Animations' **Animations** tab has a **Timing** page for draws and put-aways. The game swaps a weapon between the body and the hand at a set moment of each draw and put-away animation, so after moving a weapon or changing its animations the weapon could pop onto the body or into the hand before the hand got there. **Measure** plays every draw and put-away of the selected slot with your changes and finds where the hand reaches the weapon; a plot shows the distance over the animation with both moments marked. **Move selected** or **Move all to contact** puts the change in **Your mod**; **Move all to contact** takes only animations where the hand plainly reaches the weapon, and those it only nearly reaches move when you select them. Animations whose hand never reaches the weapon, hand-offs at the very start of an animation, hand-offs that already happen while the hand holds the weapon, and other characters' animations keep their timing. With Damiane, the measurement also covers her draws and put-aways that live in Kliff's action charts, which she and female Kliff play, so her tab now loads Kliff's charts as well. The timing is saved as whole action charts, so the mod has to load after another mod that ships the same chart, such as Character Creator. Not yet checked in game.
- Placement & Animations' **Carry** tab moves a weapon somewhere else on the body. **Where it hangs** shows where the selected weapon hangs now and which hand holds it; pick a spot in **Move to** and press **Move it**, and the footer says what will change. **Weapon and case rows…** shows the descriptor rows that decide where the weapon and its case hang. For a character that holds the weapon in the left hand, such as Damiane and female Kliff with Character Creator or Heroine of Pywel, **Mirror to the other side** is on by default: it makes a new attach point so the weapon hangs as it would on the chosen spot, reflected across the body, in each of the character's body files. The move goes into **Your mod**; animations and timing stay on the **Animations** tab, and each character is saved as its own mod. Not yet checked in game.

### Changed

- Placement & Animations has a new layout, in the style of Create New Item. The tabs are **Carry**, **Animations**, **Edit**, **Armour**, **Your mod** and **Advanced**, each with titled sections that fold and its main action pinned at the bottom, and far less text on screen; longer explanations moved into tooltips and the manual. The view tools (**Look**, **Move**, **Rotate**, **Tilt** and **In hand** or **Put away**) sit above the 3D view, and a **Show** menu below it holds the overlays. **Animations** switches between **Browse**, whose animation list now fills the panel's height, **Replace draws** and **Timing**. **Advanced** picks its pages from a dropdown. The Help tab is gone: the **?** button beside the tabs opens Help > Documentation at a rewritten Placement & Animations page. Loading the rig file list and measuring timing no longer freeze the window for up to a second at a time, and the 3D view no longer stalls the window while the character, armour and weapon load or when switching tabs: it keeps the current picture up while the new one is prepared in the background. Playing an animation while something is still loading keeps the window responsive, the **Animations** list filters without a pause, the first read of the rig files for **Advanced** no longer freezes the window, and the window opens faster because each tab is built the first time it is opened.
- Create New Item's Model & Placement step has a new layout. **Components** sits in its own column left of the preview, and the right side holds the selected component's settings in titled sections: **Model** (file, source, weights, rig and import notes as labelled rows), **Mesh Editor and cloth**, then Placement, Appearance, Dyes and Icon, with **Apply placement** pinned below. View options and the fitting reference sit under the preview, and **Body underneath** and the fitting reference appear only for armour and clothing. Section titles across Create New Item now read as header bars. **Import details** is grouped into short lines per part instead of one paragraph each, and the Output step's **Components** list shades its groups and shows imported and left-out parts in their own colours.
- Opening an imported model in Mesh Editor from Create New Item unlocks the editing tools at once and shows a short guide to splitting parts and painting cloth. **Finish and return to Create New Item** goes back by itself, uses the edit, and applies the placement again if it was applied, so you no longer need to reopen Create New Item and choose **Use Mesh Editor changes**. In this mode Mesh Editor hides the Free Edit output folder and package controls, and disables **Generate Tangents**, whose result the item build would not keep.
- **Rig & Weights** is back in the Mesh Editor, in its own **Rig** group. It also edits the weights of parts brought in by **Import Replacement…**, so rigid pieces of a transferred model, such as horns, can be pinned to one bone before **Build Mod**. Imported parts without weights now get the original part's weights as soon as the replacement is applied, so Rig & Weights shows them straight away.

### Fixed

- Placement & Animations keeps animation playback smooth with the **Show** menu closed; opening the menu is no longer needed to avoid stuttering.
- Create New Item no longer spends about half a minute on "Reading StringInfo and the part-prefab table..." when it reads the archives. Since the DLC update it looked for the DLC's part table by going through every file name in the game, about two million of them. It now looks only at part tables, so that step takes under a second.
- Items built into separate mods no longer create the same drop-set, enhancement or item-use records. Before, the second mod reused the first one's record numbers, and DMM mounted only one of them with "create the same new item differently". Each item now numbers these records in a range of its own. Rebuild the newer mod to pick this up; mods built earlier keep their numbers.
- Create New Item's **Add to existing mod** keeps the earlier items' shop stock and item groups when the mod was written for DMM. Before, **Write mod folder** removed them from the mod's `CDMW items - shops and groups.json`, so only the newest item could be bought in game. **Send to DMM** now updates the chosen mod, with its registrations, instead of adding a second mod with the same tables, and adding an item no longer renames the mod. A mod that already lost its earlier items' shop lines does not get them back: rebuild it from its first item, then add the others. Not yet checked in game.
- Mods saved from Placement & Animations now change character descriptors and body attach point files (`.pab.sockets.xml`) with DMM patches (`.xml.patch`) instead of full copies. DMM merges full copies of those shared files with other mods' copies by position, so next to Character Creator the edits could land on the wrong equipment rows and the game could crash at load. Weapon attach point files, prefabs, animations and action charts are still saved whole. If a change cannot be written as a patch, **Save as mod** says why and saves nothing. Not yet checked in game.
- When **Keep imported weights** refuses a model because it uses bones the template does not have, Create New Item now says so in the Model section and offers **Import again with Transfer from template**. Before, the reason appeared only in the status line and the import looked as if it had never finished.
- Weapon placement and attachment work with the part names the game has used since the DLC update, which dropped the `CD_` prefix (`MainWeapon_Sword_R` instead of `CD_MainWeapon_Sword_R`). Before, they skipped current files without a warning: Archive Browser's attachment swaps did not read or copy a weapon prefab's part role, sword attach points and the dual-sword back templates left Kliff's character description unchanged, and Placement & Animations did not recognise weapon rows by type. Create New Item's options to keep skin or hair visible under an item also had no effect on current rules, and Hair Tools refused every current hairstyle as the base for new hair. CDMW still reads files and mods from before the update, and writes a copied part role the way the target file names it. Not yet checked in game.
- Mesh Editor's **Import Replacement…** with **Imported Materials & Textures** no longer keeps the original model's normal map when the imported model has none of its own. The normal map was made for the original UV layout, so its engravings showed through the imported texture, for example Kairos Plate Helm's patterns on a replacement helm. The part now gets a flat normal map; a model that brings its own normal map keeps using it. Not yet checked in game.
- Create New Item and Mesh Editor's **Import Replacement…** no longer refuse a rigged GLB with **Keep imported weights** because a few bones sit a hair off the game skeleton. Blender's export rounding moves small bones such as toes by about 0.01% of the rig's size, which counted as a different rig. Offsets up to 0.1% are now accepted. Bones the model is not weighted to, such as a face rig a game update moved, may sit up to 1% off; Import details names them. A rig whose weighted bones really differ is still refused and names the bone that is off the most.
- Imported DDS textures without a full set of mipmaps are now converted with every level instead of being copied as they are. Textures exported from other games often have only one level, and in game they shimmered into a noisy pattern wherever the item was drawn smaller than full size. Not yet checked in game.
- Create New Item's **Apply placement** now transfers weights again when a rigged model imported with **Transfer from template** was moved, scaled or fitted after the import. Before, the weights stayed as they were copied where the file first put the model, so a model that had to be moved into place deformed with the wrong bones. After a Mesh Editor edit the weights cannot be transferred again; import the model again to refresh them.
- Selecting another component in Create New Item while an imported model is open in Mesh Editor no longer cuts that model off from its Mesh Editor session. Before, its edits could not come back and the session had to be closed. **Finish and return to Create New Item** now selects the edited component again.
- Create New Item's textured template preview shows every model of an item. Before, a template whose prefab is not named after its model, as with some armour sets, showed only the main model.
- Selecting a template again in Create New Item no longer leaves an empty preview that says "Full textures loaded".
- The preview of an imported GLB no longer looks matte when the model sets Specular to 0 and leaves Roughness at 0, as Blender materials often do. The game material has no specular strength, so the item came out mirror-smooth in game while the preview showed it dull. The preview now ignores a specular strength that has no texture, and Import details says so; lower the shine with Roughness instead.
- An imported GLB with a part that has no drawable triangles no longer mixes up the materials of the parts after it. Before, those parts took their neighbours' textures, and some were exported without their normal map.
- Several mistranslated labels are corrected in the built-in languages. "Character" meant a text character in Spanish, Brazilian Portuguese, Italian and Polish, and "Open" was an adjective in French, Italian, Turkish and Latin American Spanish. Mesh Editor's older cloth, guide and collision labels read "guides" as manuals, "fixed" as repaired, "skinning" as flaying and a "positive" radius as a positive attitude in several languages; Help quotes the corrected labels.

## [0.12.0-alpha.3] - 2026-11-07

### Added

- Placement & Animations' **Fine-tune** has **Position** boxes for the exact offset of the selected attach point, and **Turn** arrows that swing, tip or spin the item the way it looks in the view, by the **Turn by** angle. The **Angle** boxes now turn the item as soon as their arrows or the mouse wheel change them.
- Experimental **keep layers underneath** for shortened or trimmed garments. Shrink rules make clothing cut the layers beneath it, so pants could show gaps where a removed coat panel used to be. In Create New Item, **Underlying parts** now has **Find layers**, which lists the layers the variant cuts (such as `Lowerbody` for pants), and you can tick the ones to keep. Mesh Editor **Build Mod** has a matching **Keep layers underneath** option for in-place replacements. It changes the geometry cut only; whole-part hide rules stay as they are. Both ship the game's `partshrinkdesc.xml`, so another mod that ships that file conflicts, and `.cdmw` item packages cannot carry the change. Not yet checked in game.

### Changed

- Dragging in Placement & Animations' view now turns the character the way the pointer moves, left-right as well as up-down, as in the Mesh Editor; before, left-right turned it the other way. **Reverse view drag**, next to the **Show** options, moves the camera with the pointer instead and is remembered. With **Move**, **Rotate** or **Tilt** on, hold Alt while dragging, or drag with the right mouse button, to turn the view without moving the item; let go of Alt to carry on with the item.
- Create New Item chooses shops in a searchable **Choose shop…** list instead of a long dropdown. Search by merchant, place, type, internal `Store_` ID or an item the shop sells. Only merchants confirmed in game are named; other names come from the shop's table key and are marked with `*`. When adding a new shop entry you can tick several shops at once; each becomes a saved route, and shops that already have one are skipped.
- An imported model part with more than 65,535 vertices no longer stops the build with an error. A PAC draw section cannot hold more, so the part is split across extra draw sections and the build notes say so. In a complete swap the extra piece takes a template material slot that no imported part uses; without one, the error says to decimate the part. Mesh Editor's **Import Replacement…** keeps the target's draw sections, so it names such a part and asks you to decimate it before anything is built. A split part has not yet been checked in game.
- Mesh Editor's **Import Replacement…** explains why textures can look mixed up after a replacement. **Keep Original Materials** draws the game's textures on the imported model's own UVs, and the mapping step now says so. It points to **Imported Materials & Textures** when the model brings its own textures. When the model's MTL file or textures are missing, the imported choice is disabled and a warning appears; hover over it to see which file is missing.

### Fixed

- Placement & Animations can rotate a weapon again after **Carried at** moves it, for example a one-handed sword to the back. Rotate and Move drags in the view now turn and move the item about the axis and in the direction shown on screen, instead of about the item's own model axes; slow Rotate drags turn instead of doing nothing; and the **Angle** boxes show the new attach point's own angles instead of the previous point's. After a move the view switches to **Put away**, so Fine-tune works on the point that now holds the item rather than the hand grip all held items share. Clicking the item selects that same point.
- Moving, rotating or tilting a weapon by dragging in Placement & Animations' view is much smoother. The view and Fine-tune follow the drag, and the other panels update once it ends.
- Mesh Editor's **Import Replacement…** with **Imported Materials & Textures** no longer keeps the original model's detail, grime, colour-blend and tint layers. Those layers were made for the original UV layout and showed through the imported texture as a mixed-up second pattern. Not yet checked in game.
- Archive Browser's **Import Loose Mod Folder…** matches edited game files to their archive targets again, so checked rows can be written to a loose package. It reports whether the archive catalogue is still loading or not loaded instead of listing every file as an extra. A filename shared by several archive files is never matched to one of them by guesswork. FBX, OBJ, glTF/GLB and DAE models in the folder are listed as extras with a note pointing to Mesh Editor's **Import Replacement…**, which takes OBJ, glTF/GLB and DAE.
- Mesh Editor's **Show Target In Archive** reveals the original file in the loaded Archive Browser, even when filters or paging hide it, instead of saying the archives are not loaded.
- **Import Mesh** and the Mesh Replacement Builder find the original model's material sidecar and textures in the loaded Archive Browser again, so the original materials, texture routing and texture previews are available. The PAC XML Editor's connection view resolves the files a sidecar points to in the same way.
- **Export Character and Related Game Files…** works with the loaded Archive Browser instead of asking you to load it first. Models no character appearance uses, such as armor, get a message saying the export does not apply to them.
- **Show Only This File** and **Filter to Family** now narrow the list that is shown, and **Extract Filtered** exports exactly that scope. Files that cannot be matched are reported instead of the scope claiming them.
- Right-clicking a different model no longer makes **Asset Family…**, **Filter to Family**, **Export Family…**, **Export This Model as GLB / FBX / OBJ…** or **Open in Mesh Editor** use the previously previewed model's files or materials, even when the previewed model's files include the clicked one. Each action starts preparing the clicked model instead of only saying it is still being prepared; choose it again when its preview finishes.
- Mesh Editor's **Export…** to GLB, FBX or OBJ keeps an imported model's separate roughness, metalness and opacity maps instead of exporting the roughness map as all three. BC5 normal maps export with their depth channel rebuilt instead of looking flat, and painted normal or mask textures are saved as data rather than as colour.
- **Open Package in CDMW…** opens the mesh you saved after exporting, instead of the unedited export file left in the same folder. Returning an unchanged OBJ of a textured part no longer reports a changed texture that blocks **Finish Edit Mesh**. Edits made in CDMW before **Export…** that the returned file leaves unchanged are kept; an **Adjust Weight** change, for example, was reverted when the mesh came back from Blender, and always for OBJ and FBX returns. A mesh saved back in another format under the export's name, such as `edited.obj` beside `edited.glb.meta.json`, now finds that export's companion instead of asking for one or importing without it. Vertex IDs travel only in the exported format, so a GLB or FBX return of another format's export with moved vertices is refused with a message that names both formats.
- Continuing Mesh Editor work keeps what earlier passes made. **Build Mod** from a later edit pass records the game file as the original of every asset it carries forward, so **Update Mod** keeps those edits instead of quietly putting the game files back. Replacement and Archive Refit drafts continued after a game update build again instead of refusing their target as a different file. A Refit draft reopened from saved work can **Add to Archive Browser** and **Start next edit pass** instead of asking to reopen every Refit source. Opening a result from Archive Browser's **Edited results** continues its draft, keeping its name, project, pass number and game file. A reopened draft with pasted geometry layers builds its copies; an unchanged **Build Mod** used to write the game PAC as it was.
- OBJ and MTL files saved in an ANSI encoding, as older exporters write accented names, import instead of failing with a decoding error.
- Archive Browser's **Export This Model as GLB / FBX / OBJ…** no longer silently replaces a different file of the same name in the chosen folder, such as an edit saved over an earlier export; choose an empty folder instead. The export summary lists textures that were left out, instead of reporting a clean success for an untextured model.
- A GLB, FBX or OBJ exported from Archive Browser still finds its textures after its folder is moved: returning it restores the protected texture maps from the package's `textures/` copies instead of from archive paths that no longer resolve. An OBJ exported with referenced files now includes their textures, which it used to report as missing.
- Archive Browser's **Batch Export Selected Models as GLB / FBX / OBJ…** exports every selected row. Rows the list had not loaded, as after Ctrl+A over a long filtered list, were left out while the report still said Failed: 0; they are now read from the archive catalogue first, and the export is refused if the list changes meanwhile. A batch reads at most 50,000 selected rows.
- Mesh Editor's **Import Replacement…** on a PAMLOD carries each replaced part's new shape into its lower levels of detail, so the original model no longer reappears at a distance. Those levels keep their own vertex count and UVs, so they follow the new shape approximately. This has not been checked in game.
- Skeleton matching for archive exports and Mesh Editor uses the DLC's copy of a skeleton that the DLC replaces, as the game does, instead of the base game's copy.
- Create New Item exports OBJ and DAE materials that state no metalness or roughness as non-metallic, as the preview shows them, instead of fully metallic. An FBX model finds the loose texture maps in its own folder, both for a file opened directly and for one in a ZIP subfolder.
- Create New Item's **Use Mesh Editor changes** clears the Glow, translucency and shader settings of parts the edit removed, so **Build plan** no longer fails on a part that no longer exists. Used again in the same Mesh Editor session, it keeps the names it gave split-off parts, so deleting one no longer moves its name and settings to the next.
- Continuing an item package from Drafts & Mods refuses a changed Glow or material route for the model the package already finished, as it does for translucency, surface and shader changes, instead of building a plan that kept the old glow and route. Import the source model again in step 3 to change them. A Continue whose template cannot be prepared is dropped with a message, instead of later restoring the package over another item made from that template.
- Create New Item's **Write item package** works for items with a painted cutout, blending or eye-cover mask; the masks are already in the item's textures. **Send to DMM** asks before replacing a DMM mod of the same name that CDMW sent earlier, and a cancelled send no longer leaves its staging folder beside DMM's mods folder.
- Create New Item handles fast shop changes while moving between steps more safely: the dropdown linked to the reported crash is gone, open lists close when the step changes, each shop change is applied once, and a shop missing from the current game tables clears its stock lines instead of failing.

### Docs

- The Wiki's **Error Code Library** keeps every code and its explanation on the page and links each group's exact messages and source files as a separate file, as it already did for messages without a code. Every language's manual is now well inside the size GitHub can show in full.

## [0.12.0-alpha.2] - 2026-11-04

### Added

- Mesh Editor’s **Output > Export…** saves current edits as GLB, FBX or OBJ with their CDMW companion files for external editing. GLB is listed first for rigged models; OBJ remains geometry-only. Rigged editable-package exports no longer fail their own validation.
- Archive Browser offers **Export This Model as GLB…** and **Batch Export Selected Models as GLB…** first, with companion files, resolved textures and supported rigs. Labels distinguish single-model and batch exports across GLB, FBX and OBJ. Missing skeletons require an explicit mesh-only export choice; review warnings when bone mapping cannot be resolved.
- Archive Browser can export file paths to TXT or CSV without extracting files. Choose all files, filtered results, selected files or a folder and its subfolders; CSV also identifies each source archive. Exports use the current catalogue and report cancelled requests instead of waiting indefinitely.

### Fixed

- Archive Browser’s batch export window identifies the chosen format correctly and keeps its progress messages in sync when the interface language changes.
- Create New Item reads the updated item tables in game 1.0.0.3527 while retaining support for earlier layouts. Unreadable item tables now explain possible patch, mod or file problems and include the source and reader details in the copied report.
- DMM exports no longer include an unused texture registry that triggers a "loose archive files not applied" warning. This covers Create New Item, merged, updated and converted mods, and authored hair; their textures remain included.
- An edited mesh returned from Blender no longer loses the edits to a Part when Blender wrote some of its vertices twice, which happens when an edit tilts the faces of a flat area. Mesh Editor's Import editable package used to rebuild that Part from the original game mesh without a word, undoing a Morph & Refit fit along with the edit; Archive Browser refused it. The copies are now merged back. A Part that comes back with a different vertex count, or with a hard edge the game mesh cannot hold, is refused with its name.
- Create New Item no longer refuses a rigged model whose armature does not match the template's game skeleton when **Transfer from template** is selected. Transfer replaces the model's weights anyway, so the model is now used as authored, like an unrigged one, and Import details says so; check its placement. **Keep imported weights** still refuses such a rig, and the message now says how many bones are off, which bone is off the most and by how much, so a different rig can be told apart from a few moved bones.
- Create New Item places an unrigged armour or clothing model as exported. It used to turn the model to match the template's shape, so an outfit over a differently shaped template, such as a full dress over an upper body, came in sideways or at an angle the Rotation numbers did not show, and Scale then stretched it along unexpected directions. **Fit to template** still fits the model to the template when you want that, and now puts the fit in the Position, Rotation and Scale numbers, so **Reset rotation** undoes its turn.

### Docs

- Help explains how Create New Item handles a rigged model: when to choose Keep imported weights or Transfer from template, how to weight a model to the template's rig with Export rig GLB…, and what to do when an import reports that rest-joint positions do not match the game rig.
- The README download link now opens the releases page instead of a fixed alpha release, and no longer describes the published version as unpublished.

## [0.12.0-alpha.1] - 2026-11-02

### Added

- **Experimental:** Placement & Animations has an **Edit animation** tab for changing animations and making new ones. Key a bone's turn and move at any moment on top of the animation, on a timeline where keys can be dragged to retime them, and pick bones by clicking their joints in the view. **Reach** moves a hand or foot and bends the arm or leg to get it there, and **Plant here** keeps a foot on the ground or a hand on a hilt while the body moves. Change the animation's speed, trim it, play it backwards or hold its end, scale or remove how far it travels, mirror it left to right, borrow a body part such as the arms from another animation, or join another animation after it with a fade, and watch the character as you work. **Start a new one from this pose** builds a new animation from a still pose, and **Export for Blender** / **Import from Blender** let you animate in Blender and bring the motion back. **Add to Your mod** replaces one game animation with the result and saves it with the rest of the mod. Distance (LOD) copies are not edited, and edited animations have not been tested in game yet.

- **Experimental:** Archive Browser opens HKX physics files in the new HKX Physics Editor (**Tools > Physics / HKX > Edit HKX Physics** or the file's context menu). For ragdolls and other physics systems it lists each joint by the two bodies it connects, and you can change how far the joint bends, twists and swings and how stiff it is, one joint at a time or all at once. It can also rename body, bone and joint names, give an item or object the whole collision file of another one of the same kind, and save the result as a DMM mod or a loose HKX file; every save is read back before it is written. HKX decode exports also report whether a file can be rebuilt and why other edits are blocked. The editor's overview says what each kind of HKX file allows: a collision file can only take another file's collision. Collision shapes still cannot be resized or added, no HKX file holds cloth data, and edited physics has not been tested in game.

- **Experimental:** The Prefab Inspector and Prefab Edit JSON import can save an edited prefab as an item package (.cdmw) to add on the Mods page, alongside the loose folder for other mod managers. Prefabs from the DLC work too. **Add to Item Package...** puts the edit into an existing item package as its next release, so a game prefab can use the mesh that package's new item adds. Adding the same prefab again replaces the package's earlier edit of it, and the result says so. The package replaces only the game's own copy of that prefab. It refuses to load after a game update changes that copy, when the edit was made on another mod's version, or when the prefab points at a file that neither the game nor the package provides. Two packages that want different versions of one prefab refuse instead of one silently winning. Loading edited prefabs in game is still untested.
- **Experimental:** The Prefab Inspector can change more of a prefab: socket names, tags, aliases and other text at any length, each transform in a placement list, whole numbers, item keys and two- and four-number vectors. Emptying a row clears that text; a file path cannot be emptied and is refused with the reason. Colours and other values whose layout is not confirmed stay read-only, and a prefab with only numbers at its top level now lists them. Loading edited prefabs in game is still untested.

- Create New Item and Mod Management can send items straight to DMM. **Send to DMM** writes the DMM mod folder into DMM's mods folder. On Mod Management's Mods page it takes the selected .cdmw packages, or all of them, combines them for the installed game and writes them as one mod, CDMW items, so they do not replace each other's items in DMM. Each item keeps its ID from one send to the next, so saves find their items again. CDMW finds DMM in its usual folder or asks once; enable the mod in DMM and click Mount. A mod folder another tool wrote is never replaced. Tested in game with new weapons and armour, including their shops, item groups and textures.

- Drafts & Mods lists the .cdmw item packages Create New Item writes, with the settings each was written from. **Continue Editing** reopens the item in Create New Item, and **Update the continued package** on the Output step writes it back with the same identity, so DMM and existing saves keep recognising it. **Add Item Package...** lists a package written earlier or by someone else, and its settings are rebuilt from the package. A continued item keeps the package's finished model with its placement and materials as written; import the source model again to change them. Packages made by other tools, such as prefab or texture packages, are listed but cannot be continued.

- Archive Browser can reverse-search textures, sounds and other supported assets with Asset Family's Find references action. Asset Family and Used By separate confirmed paths and sound IDs from name-based guesses, with cancellation and visible search coverage limits.

- Asset Family connects animation and voice files. An action chart lists the clips, blend spaces, sub-charts and prefabs it names. An animation clip lists its event metadata, distance LOD and copies in other voice languages. Lip-sync clips and voice lines with the same name and language are paired. Each row says whether it comes from the path layout or a matching line name, because neither file names the other.

- Archive Browser previews of static game data tables show each row's fields for 140 of the game's 142 tables, including skills, characters, NPCs, quests, missions, stages, gimmicks, conditions, interactions, inventories, buffs, knowledge, effects, regions, factions, mercenaries, vehicles and bounties, alongside the item, shop, group and crafting tables. Thirteen rows use layouts the game builds in code CDMW cannot read; they are listed without fields rather than guessed.

- **Experimental:** Game table values can be changed and written as a DMM mod; this has not been tested in game. Right-click a game data table in Archive Browser and choose **Edit Game Table Values...**, or use **Game table changes…** on Create New Item's Stats step to ship the changes with a new item. Pick a table and a row, then change bag sizes, drop chances and quantities in drop sets, the chance an NPC drops its equipment, the experience for each level, skill levels and cooldowns, bounty increases, mercenary limits or gameplay switches. Only values whose storage is the same on every shipped row are offered. Rows the DLC changes keep the DLC's other values; rows that exist only in the DLC cannot be changed, because DMM does not take a mod's copy of a DLC table. Character stats, buff values and quest rewards are not offered yet, and item packages (.cdmw) do not carry table changes.

- Archive Browser shows a Wwise sound's codec, length, speaker layout, loop points and markers in Details.

- **Experimental:** Archive Browser reads every part of a sound bank, and its preview lists each event's actions, the random and sequence containers and the properties the bank stores. **Edit Sound Bank as Loose Mod** changes stored values such as volume, pitch, filters, delays, loop counts and playlist weights, adds or removes those properties, and adds a new sound to a random container (a copy of one of its sounds playing your audio) or removes one. **Replace Embedded Sound as Loose Mod** swaps one sound a bank carries. Replacing a sound, from a .wem or a bank, now also updates every bank that plays it, including music and other streamed sounds, so the banks describe the new file, and everything is written as a DMM loose mod. A .wem made with your own Wwise install is used as it is; other audio is written as uncompressed PCM with the original's channels, sample rate and speaker layout, and you are told when that is much larger than the original. CDMW cannot encode Wwise Vorbis itself. Named voice lines need a .wem in their original codec, because the game decides how they are decoded, and music keeps its original timing, so you are told when a replacement is longer or shorter. Value edits, added properties, swapped sounds (embedded, loose and streamed), PCM sounds and sounds added to a random container were heard working in game through DMM; removing a sound from a container and replacing a named voice line have not been tested in game. For files in a language folder, select the game's language in DMM.

- Archive Browser previews more game formats instead of listing readable strings. Shader cache entries show their stage, entry point, inputs, outputs and resource bindings, and root signatures show their parameters and samplers. Effect render and simulation presets, save presets and UI animation states show their decoded values, and effects and emitters now list their exact decoded values first. All convex collision files open as 3D hulls, tree impostors show their view atlas and link their colour and depth atlases, and fonts and animated cursors show a rendered sample. Format Explorer reflects the improved read support.

- Archive Browser opens action charts (.paac) as a structured view instead of a strings list. It lists every animation the chart plays with its start and end time, clip and blend space, the nodes that group them, each animation's frame events with their timing and the effects, prefabs, parts, sockets and sequencers they name, and the chart's string tables. The character action package description (.paacdesc) lists which chart each character uses for its main actions and for each weapon slot. Format Explorer reflects the improved read support.

- **Experimental:** Archive Browser can edit action charts and export them as a DMM mod. Click **Action Charts** and choose **Find Action Chart by Character...** to pick a character's weapon slot (with the charts each slot includes, such as the dual-wield chart under SubWeapon), or right-click a .paac file and choose **Edit Action Chart...**. Give one animation another clip or blend space (**Use Clip Length** matches its end time to the new clip, **Show in Archive Browser** finds the clip to preview, and **Other Charts Playing This Clip...** changes the same clip in the other charts that play it, since the game may play it from one of them), change its timing (start and end, speed windows, frame tags, just-time windows, frame-event times) or the chart's speed rate, and change what a frame event names: the socket and equipment part a weapon attaches with, its mode and blend time, an effect and its bone, a prefab or a sequencer. A shared event is copied so other animations keep it, unless you choose every animation that uses it. **Names and Paths** replaces a clip, blend space, socket, effect or other name everywhere in the chart. **Apply and Re-read** shows what the edited chart now holds, and CDMW warns about clips and files the game does not have. **Export DMM Mod...** sends the mod straight to DMM's mods folder or saves it as a DMM mod folder; charts exported under one mod name ship together, and **Open Action Chart Mod...** continues a mod CDMW wrote. Branches and conditions cannot be changed, and the shared commonactioninfo tables cannot be edited. Clip changes worked in game once every chart that plays the clip was changed (a clip changed in one chart alone may show nothing), and so did the chart speed rate and speed windows; some moves, such as dodges, may play from the character's lower-body chart instead. Other timing values and event edits have not been tested in game.

- **Experimental:** Create New Item and Mesh Editor add two shaders that use the game's blended transparency pass, so layers behind each other stay visible. **Layered glass** gives equipment a real Opacity value with edge opacity, roughness, reflectance and tint. **Sheer net veil** makes see-through hexagonal net for veils, tulle and net lace. Both accept plain opaque or glowing equipment; in-game appearance after conversion is untested.

- **Experimental:** Archive Browser's skeleton (.pab) preview shows each skeleton's exact layout: its header variant, its secondary-parent and core-bone counts, its collision volumes, and whether CDMW writes it back byte for byte, which it does for every skeleton the game ships. Skeletons can now get extra child bones, the groundwork for capes, long hair and tails on custom armour: right-click a .pab and choose **Add Bones...**. Numbered steps at the top guide you through it. Pick a bone in the tree, on the front and side views, or with the **Quick pick** buttons (Upper back, Neck, Head, Hips, shoulders), then use **Add Child Bone** or **Add Chain...** (a row of bones hanging down, back or to the side), adjust each new bone's offset along the character's axes, and choose **Save as Mod...** to write a mod-ready loose package. **Save Draft...** keeps unfinished work, and **Export/Import Skeleton Edit JSON...** remain for editing the list by hand. Create New Item can weight an imported model to those bones: choose **Add bones...** in the Rig row under the model import to open the same editor on the variant's skeleton (its **Open Draft...** loads a Skeleton Edit JSON; hover **Rig** for the steps), then import the model; **Export rig GLB...** gives Blender the template mesh on the edited skeleton to weight against. Default bone names there start with the item's name so two items' capes do not clash, male and female variants each take their own skeleton edit, a model already imported is weighted again when an edit is changed or cleared, and a model weighted to a bone the skeleton lacks says how to add it. The item ships the added bones with it, and Send to DMM combines bones that several items add to the same skeleton, refusing two items that define the same bone differently. Because every character on that skeleton shares it, another DMM mod that replaces the same skeleton file can still override them. Selecting one of the game's own bones explains why it cannot be changed and points to the game's bone offset table for reshaping it; markers such as root-motion and IK targets are grouped apart, and attaching a bone to one warns that it will not follow the body. Shipped bones cannot be renamed, removed or reordered, Mesh Editor's Import Replacement still uses the shipped skeleton, new bones have no animation or physics of their own, and a skeleton with added bones is untested in game.

### Changed

- Packages that CDMW writes for Mod Management now end in .cdmw instead of .cditem, because they carry more than items: edited prefabs, replacement textures and exported item sets too. Packages ending in .cditem still load, update and send to DMM as before.

- Archive Browser searches, filters and sorts are several times faster on the full game archive: text, wildcard, package, role, override and size filters return in well under a second instead of several seconds, and sorting every entry takes a few seconds instead of about nine. Results and their order are unchanged. Exporting many files from the Archive Browser decodes and writes several at a time. A new Settings > Performance > Export safety option (on by default) can be turned off to skip saving each exported file to disk before the export finishes, which makes many-file exports much faster but lets a power loss or system crash right after an export damage those files.

- Mesh Editor opens large models and finishes edits faster, and OBJ and GLB exports of large models take about half the time or less, with byte-identical output.

- Placement & Animations is reorganised around what you came to do, with tabs for **Position**, **Animations**, **Armour**, **Your mod**, **Advanced** and **Help**. **Position** puts **Carried at**, fine-tuning and the clipping check together, and fine-tuning starts on the attach point that holds the item, with a note saying what else moves with it. **Your mod** lists every change in plain words and replaces Export, Packages and the separate Driven bones and Rig behaviour Build buttons with one **Save as mod**, which can write straight into DMM's mods folder. Hand adjustments such as moves, typed angles and new attach points can be saved now, including fine-tuning the point a move created; an attach point several slots share is still refused, with the reason, and re-routes and chart retargets made under **Advanced** still cannot go into a mod. The attach point list, Driven bones, Rig behaviour, action chart retargeting and the exact file changes are under **Advanced**, and Help is a short getting-started guide. Mods saved through **Your mod** have not been tested in game yet.

- The Prefab Inspector reads about 99% of the game's prefabs all the way through, up from about 76%, including spline, Houdini, audio and mesh-group gimmicks and prefabs with nested prefab instances. On those, paths can be retargeted at any length, placements moved and objects duplicated or removed, and they can be saved as item packages, where before only same-length path swaps were allowed. Prefabs that already read completely show the same objects, apart from some nested prefabs that now also list empty child entries that were skipped before, and a few large scene prefabs that now list hundreds of asset paths the earlier reading stepped over. Fewer path changes are refused as undecidable, and prefabs whose layout could be read two ways no longer refuse object edits. Loading edited prefabs in game is still untested.

- Asset Research is easier to find your way around. Its pages sit in one row (Texture Sets, Classification Review, References, UI Constraints, Heatmap, Texture Analysis, Notes) instead of tabs inside tabs, and each page opens with a short note on what it shows and what to do. Classification Review groups its label buttons into **Save to** and **Remove from** rows for this file, this family or the selected families. Texture Analysis shows which Original DDS root and Output root it compares and says when either is missing. The Archive Files panel's buttons now read **Reload List**, **Find References** and **Add Note**.

- Mesh Editor and Create New Item preview existing glass visors and net veils, such as the bridal veil helmet `cd_phw_00_hel_00_0219`, as see-through instead of solid.

- Mods are exported for DMM (Definitive Mod Manager) only, because other mod managers are not being updated for the DLC. Create New Item offers a DMM mod folder or a .cdmw item package. Mesh Editor Build Mod, Placement & Animations, Texture Replacer, Texture Recolor, texture upscaling, Edit Translations and the other mod-ready exports no longer offer CDUMM, Field-JSON v3.1 or the retired mod-manager option; saved choices of those fall back to DMM. Retrofit no longer offers CDUMM or Field-JSON, and the problem report no longer lists CDUMM, because CDUMM does not work with the DLC update; packages made for them can still be read. Create New Item's DMM mod folders are written as before; mounting them in the updated DMM is untested.

- Archive Browser's audio action is now **Import WAV as Loose Mod**: it writes the replacement sound as a loose mod for DMM. The former Import WAV + Patch to Game rewrote the game's archive index and mount list, which the game refuses since the DLC update.

- Mod Management is now a list of .cdmw item packages that it sends to DMM, and DMM loads them into the game. CDMW no longer loads items itself: there is no Apply changes or Launch game, nothing is installed in the game's bin64 folder, and CDMW ships no program that runs inside the game. Adding mod folders, converting, combining and updating mods, and the Health and recovery page are removed; use DMM for other mods. Archive overlay installation is disabled because it is incompatible with the DLC update. A DMM mod that replaces the item or shop tables may hide the items.

### Fixed

- Mod Management's **Send to DMM** builds the items in a separate process, so CDMW stays responsive while it works instead of lagging until the send finishes.

- Combining item mods for DMM keeps every item in its shops and item groups. Since items are added to shops as DMM operations, the combined mod had dropped those additions.

- Adding an item to an existing mod no longer loses the items already in it when a file was added to the mod folder after export. If CDMW cannot find its record of those items, it now refuses instead of dropping them.

- Where the DLC ships its own copy of a base file (about 13,500 files, mostly textures, level data and models), Archive Browser, previews, Mesh Editor and the texture tools now open the DLC's copy, which the game is expected to load, instead of the base copy. Exported mod manifests, including Mesh Editor's, name a DLC copy's folder as `dlc_01/0015` so it is no longer mistaken for the base folder of the same number. CDMW rebuilds its archive index once after this update, so the change applies without a game update.

- Texture packages can replace textures that only the DLC ships, checked against the DLC's own texture registry; such a package needs the DLC installed. Textures the DLC replaces are checked against the DLC's copy. Untested in game.

- Create New Item's **Mod folder (DMM)** export and its Send to DMM now give DMM shop and item group additions as operations, like Mod Management's Send to DMM, so items placed in shops and groups the DLC replaces are no longer lost and the DLC's own shop and group entries are kept. Adding an item to an existing DMM mod keeps the earlier items' shop and group additions. DMM can only add stock lines, so a **Swap** placement is refused for DMM with that reason, and Create New Item warns about it before planning. Create New Item's own DMM export of these operations is untested in game; the same operations sent from Mod Management were tested in game.

- Mesh Editor's Build Mod offers **DMM Archive Group** again, and hairstyles build again: both write a package folder that DMM serves and never changed the game's archives, so they no longer stop with the archive-overlay message. Hairstyles read the game's signed mount list since the DLC update, and the DLC's copy and texture registration of any file the DLC replaces; generated item icons shaped after a texture the DLC replaces use the DLC's registration too. Loading authored hair and DMM Archive Group packages in game is still untested.

- Archive Browser searches by item name find DLC items, whose names the DLC keeps in its own text tables; items the DLC changes show the DLC's version. Static tables of the current layout, including DLC layers, link the assets they name in Asset Family again.

- Archive Browser shows the DLC's metadata files: the DLC id in `dlc_01.admeta`, the keys of the content group key maps and the record count of the gimmick chart caches. Empty DLC proxy models now say they have no geometry instead of reporting a failed preview. Mod compatibility reports show the game version again, which the DLC update's version file had hidden. A package that pins a file the DLC replaces now says, on a game without the DLC, that the DLC may be what is missing.

- Placement & Animations works on games updated for the DLC again. It now checks its copies of the game files each time it opens and refreshes them after an update; before, it kept working from pre-DLC copies of the weapon prefabs, character descriptors, attach points, skeletons and action charts, so a saved mod would have put those old files back into the game. The Armour list, the animation search and moving a weapon no longer fail or come up empty on the updated game, and the DLC's own weapons, armour and animations are listed. Driven bones' **Softer** and **Stiffer** buttons work, a chain switched **Off** can be turned back up, and the strength slider responds to the keyboard. Driven bones and Rig behaviour no longer write a CDUMM copy alongside the DMM mod.

- Loose mods keep files from the game's sound, sequencer, material, texture and other top-level folders in their folders. They were written as bare file names at the top of the mod, so a mod manager could not place them, and two banks with the same name in `sound` and `soundcommon` overwrote each other.

- Asset Research's Classification Review keeps the rest of the review list after you save or remove a label, instead of narrowing it to the edited files until a filter was typed. Files sent from a Textures build stay listed until you click Refresh Research. A label saved while Research was still refreshing is now reflected once that refresh ends.

- Asset Research Notes no longer carry the previous note's text over to a newly picked target, where saving wrote it under the wrong file. Save and Delete now say when there was nothing to save or delete, and Export Report says to refresh first instead of writing an empty report. **Add Note** opens the Notes page and keeps an unsaved note instead of replacing it.

- In Asset Research's Archive Files panel, **Find References** and double-clicking a file open the References page and look the file up, as their tooltips say.

- Asset Research keeps the Texture Analysis details panel in place during a refresh, keeps a Mip Analysis row's details instead of switching to the first budget row, no longer shows a stale preview after the review list empties, and no longer enables Review In Text Search from a UI Constraints row.

- Create New Item's DMM mod folders export again on games updated for the DLC, where they stopped with a PAPGT checksum error. Mod Management no longer reports the same error when it opens, and its buttons no longer stay greyed out for about 20 seconds while Create New Item reads the archives after startup.

- Edit Translations lists and loads the game's languages again on games updated for the DLC, where it stopped with a PAPGT checksum error before showing any language. Searching a language is several times faster. **Translate with AI** no longer fails every request on Claude Opus 5.5, Sonnet 5.5 and Fable models while extended thinking is turned off; those models get the lowest thinking setting they accept instead.

- Create New Item, Mod Management and the other Rust-based workspaces reopen by themselves after a graphics driver install or GPU reset, instead of stopping with an error and a Retry button.

- Archive Browser plays cached WEM sounds and exports them as WAV again. Long audio preview paths no longer prevent widening Asset Family. Reference searches recognise language-folder paths, check sound banks and metadata first, and continue past 2 GiB in cancellable batches.

- Find references on an animation clip now finds the action charts, blend spaces and sequences that use it, which name clips relative to the game's motion folder. Blend spaces, action charts and sequences can be searched too. Clips named by charts and blend spaces are listed as confirmed references instead of name guesses, and language copies are no longer shown as cross-package hints. WEM details no longer report compressed sounds as 0-bit.

- Find references no longer freezes the Archive Browser or reads the whole game for every search. It reads only the file types that store paths of the selected kind, lets the archive worker find the files that contain the name first, and redraws Asset Family only when results change. Named voice lines report that they are not searched, because the game picks them by name while it runs and no game file stores their path.

- Icon Creator lists the whole icon library again when an icon from the Texture Editor, Model Library or Mesh Editor arrives while the library is still being scanned, for example just after startup. The scan used to stop there and the list showed only the new icon until **Rescan**. Saving tags, notes or **Favorite** now updates that icon's row even if another icon was selected before the save finished, and an icon unmarked as a favorite leaves the list while **Favorites** is on.
- Model Library previews the model you select even while the previous preview is still preparing; it used to refuse with "A model library task is already running" and never preview the new row. Downloaded models stay checked and selected after **Reload**, Local keeps its column sort after a visit to Mirror, and result counts in the status line describe the rows actually shown. **Preview In Archive Browser** shows an error instead of staying on "Preparing..." when a model fails to load, and textured glTF, OBJ and DAE models no longer appear with flipped textures there. **Generate Icon** and **Build Search Index** no longer leave another running task uncancellable, and an icon generated just as you change selection is removed instead of left unused. Search, **Reload** and **Clear filters** wait for the running task instead of being refused, and no longer apply a search you typed but did not submit. Cancelling a scan or **Build Search Index** reports a cancel instead of presenting partial results as complete; pages already indexed stay searchable. Row action buttons stay disabled while a task runs. The message for a download with nothing to import now lists FBX among the supported formats.
- Model Library is safer with untrusted downloads: ZIP entries and mirror model IDs can no longer write outside the library folders, deleting a downloaded folder removes links inside it without touching the folders they point to, only folders Model Library downloaded can be deleted as a whole, a folder replaced after you confirm is left alone, and a damaged cached catalogue page is downloaded again on the next **Build Search Index** instead of dropping its models.

- Opening the Prefab Inspector shows its progress in the Archive Browser's progress bar and log while the prefab is read and the archives are indexed, instead of appearing to do nothing for several seconds.
- The Prefab Inspector's **Duplicate this object** and **Remove this object** no longer write a damaged prefab. Each object ends with a field that records the size of its data, and the edit cut that field off the object or left it with the neighbouring object, so most results stored a wrong size. The Inspector read those files back without complaint. Objects are now copied and removed whole, and when an object sits inside another one, the outer object's recorded size is updated too. Redo prefabs saved with either action in an earlier version from the game's copy. Loading edited prefabs in game is still untested.
- The Prefab Inspector no longer counts untouched text with a leading or trailing space as a change, and after **Duplicate this object** or **Remove this object** it checks again whether paths and placements can still be edited safely. Opening a prefab in the Inspector no longer risks a wrong reading of prefabs that Create New Item reads at the same moment.

- Search File Text no longer stops filling its results list with an error when Asset Research opens a reference in it while a large search is still listing results. Stopping a search or entering an invalid regular expression no longer leaves "Search in progress..." and "Searching..." showing. Previews of large files highlight the matches and scroll to the first one instead of opening at the top with no highlights. In archive searches, a regular expression's `^` and `$` match at the start and end of every line, including files with Windows line endings, as they already did in loose-folder searches and the preview. The path filter accepts `*` and `?` as its hint suggests: `*.xml` matches file names and `object/*` matches a folder at any depth. Text without wildcards still matches anywhere in the path.

- Mods that CDMW exports no longer contain its own records (`cdmw-compatibility.json`, `cdmw-baseline.zip` and similar). DMM read them as mod files, reported them as invalid and left the mod out of its list. CDMW keeps those records on this computer, so update checks and re-editing work as before.

- Placement & Animations reads socket changes from action charts again. Since the game update it could not read any chart, so the times at which an action moves a weapon between hand and holster were missing.

- Archive Browser skips CrimsonMods cache archives by default. Archive parse errors identify the failing file and offer to exclude recognised mod or backup folders and refresh.

- Archive Browser accepts compact PAMT indexes whose final extension ends at the declared table boundary, avoiding an unnecessary extension-table error. Malformed and truncated tables are still rejected.

- Textures extracted from the archives no longer show as noise in game when a mod ships them unchanged. The game stores the largest mips of many textures packed, and the extracted file unpacked them but kept the header note listing their packed sizes, so the game tried to unpack them again. Extracted textures now carry a clean header. Re-extract affected textures, or save them again in a DDS editor. Loading a re-extracted texture in game is untested.

- Archive Browser previews the formats changed by the DLC update. PALOC text tables list their entries instead of compressed bytes, PAB skeletons show their bone summary again, and the new static game data tables list their rows. Empty DLC placeholder meshes say they contain no geometry. Format Explorer and Select Extension recognise the new game table, UI layout, shader cache and character customization formats.

- OBJ export accepts Chinese and other non-English characters in output paths. Archive Browser previews models with unavailable textures, including affected ship PAM files, as geometry with a warning.

- Create New Item opens the DLC game tables, including empty DLC tables, and includes DLC templates, names, models, shops, item groups and crafting when editing and exporting. Settings removed by the game update are disabled individually. Adding a new item to a shop no longer stops the plan with a number range error, which happened for almost every shop in the updated tables. Skill settings are no longer shown as removed by the update, and the two crafting recipes with unlock conditions can be edited. Stock item packages and item behavior edits no longer refuse most items with dependency errors caused by the renamed tables, empty docking switches, props stored outside the usual folders, dialog text references, or the game's uncompressed placeholder textures. New items based on DLC ship parts can get their own icon instead of stopping with a stem allocation error, and generated icons work for DLC templates, whose icons are registered in the DLC's own texture registry and often named in lower case. Stock item packages and behavior edits no longer refuse items whose drop or world model carries attachment sockets, which covered many insects, fish, tools and dropped props. Item packages (.cdmw) can use DLC items as templates, and when the DLC replaces a shop or item group, such as the camp equipment shop, the new item's line goes into the DLC's copy the game reads instead of the base copy. Item packages work on games with and without the DLC unless the DLC changes the item itself, for example when it replaces the template item; such a package needs the DLC and says so when installed without it. Item packages also accept templates that use wagon docking props or foliage textures. A new item made from DLC equipment without changing its model showed no model in game; it now gets its own copy of the template's model, so it no longer depends on the DLC's part list. Items with variants also copy the variants they leave unchanged when only the DLC lists them. Plain copies are confirmed in game; the unchanged variant copies are untested in game.
- Items made in Create New Item from an imported model now get the template's collision shape under their own model name, in loose exports and item packages (.cdmw), so the game no longer reports a missing mesh physics file for every new model. **Template cloth / physics** still removes the template's cloth and jiggle when off. Collision follows the template's outline rather than the imported model's, and its effect on dropped items is untested in game. Packages leave the file out for the few templates whose collision layout they do not recognise.
- Items made in Create New Item from armour that the game fits by adjusting the wearer's bones, such as several of Damiane's upper-body armours, keep that fit. The game looks the adjustment up by the armour's prefab name, which the new item's copy did not carry. Item packages (.cdmw) that carry such a fit combine with each other instead of refusing. Whether the game applies the fit to a new item's prefab is untested in game.
- Mesh Editor Hair Tools find Kliff's, Damiane's and Oongka's base bodies and heads again after the DLC update renamed the player body files, also in the Hair Tools body reference picker, and Archive Browser attachment previews show the player body again. Mesh Editor previews equipment whose game material uses a normal map as its colour texture, including some DLC armour, instead of failing to show the model. Exact export of static PAM models now works after moving, rotating or scaling their parts, instead of stopping with a topology error, and PAMLOD models open in the Mesh Editor instead of failing to load. PAMLOD models now read every LOD and part where the file records them, so lower LODs no longer come out empty or scrambled, parts are no longer split or invented, unedited models pass the exact export check again, and their previews no longer stop with "CDMW session JSON failed".
- Mesh Editor replacement imports keep separate part materials when the game reuses a material name, preserve glTF/GLB texture orientation, and use compatible formats for generated colour and glow textures.
- Mesh Editor and Create New Item prepare the materials of large models with many parts several times faster. The DLC marnidrone and sandcrawler, the war robot and the machine tank open with all their materials in about one to three minutes instead of failing after up to fifteen minutes with a 768 MiB material synthesis limit error, and the larger wagons open in under a minute instead of about eight. Preview textures use faster compression with a negligible quality difference. If a model's composed materials would still exceed the limit, the remaining parts show their plain game textures and Mesh Editor reports how many parts use simplified materials.
- Mesh Editor and Create New Item show the stone, grime and detail textures of materials that have no colour texture of their own, such as the stone of the Antumbra tower `cd_mt0022_antumbra_tower_0001`, the way Archive Browser's preview does, instead of a flat grey surface.
- Imported materials no longer gain glow from Blender's default black emission setting, OBJ surface shading settings or texture folder names. Material previews refresh their shader and glow settings when replaced, and reopening exported materials preserves authored glow strength, including zero.
- Textures' Edit mode: the layer **Up** and **Down** buttons move the selected layer the way they say instead of the opposite way. Undo after dragging a layer's opacity returns to the value before the drag, not the one just before release. Opacity changes made with the keyboard or mouse wheel, and blend mode changes, are now undo steps of their own. Moving or scaling a floating selection with the canvas handles is undoable even when the mouse stops before release, and undo no longer leaves a stale copy where the selection started. Quick Mask strokes and fills no longer blur a feathered selection a little more each time.
- Textures' Edit mode remembers turned-off options such as **Contiguous** fill, **Aligned** clone and the grid after a restart, where they used to come back on. Saving a reopened Texture Editor project keeps the PNGs and compressed DDS previews it had sent to Replace, Texture Workflow, Icon Creator or the Mesh Editor, instead of deleting them. A project saved by a newer version is refused with a reason.
- Textures' Replace mode: **Auto-Match** no longer replaces an original chosen with **Choose Local DDS...** or **Choose Archive DDS...**, or the matched original of an asset that went through **Open in Editor**. Queue checkboxes follow inclusion changes made in another Textures mode, so a build no longer silently leaves out or adds an asset shown the other way. **Build** says to wait when another texture task is still running instead of doing nothing.
- Workflow Profiles, Rules & Matches no longer drops a profile's NCNN model, or copies the previously shown profile's model into it, when the profile is edited before the Upscale panel has listed its models.
- The active-file check for ready mod packages detects a stale copy of the same file in DMM's mounted folders again, instead of reporting it as an ordinary replacement of the base archive.
- Several translated Prefab Inspector labels are corrected: some languages called prefabs "prefab houses", turned "Only rows I can change" into "I can only change rows", or scrambled the Prefab Edit JSON menu entries.

### Docs

- Help > Documentation explains Search File Text's path filter wildcards and how regular expressions match each line, in all 14 languages. Wiki pages no longer turn a `*` in the text, such as a `*.xml` wildcard, into italics.
- Help and the Wiki have a Prefab Inspector guide in all 14 languages: opening a prefab, what can be changed, the three ways to save, Prefab Edit JSON, and the current limits, including which prefabs saved with older versions need redoing.
- Help and the Wiki mark features that have not been tested in game as experimental, with a guide for adding bones to a skeleton and notes on what each feature has and has not been tested with.
- Help and the Wiki explain replacing sounds and editing sound banks as DMM loose mods, step by step, with what was and was not tested in game.
- Help and the Wiki describe Asset Research page by page: what each page shows, what to click, and that its texture types and references are evidence to review rather than proof of how the game uses a texture.


## [0.11.0-alpha.31] - 2026-10-30

### Fixed

- Mesh Editor no longer rejects imported materials because the original material preview still refers to the textures being replaced.

## [0.11.0-alpha.30] - 2026-10-30

### Added

- Compact's sidebar has a Discord button above Help, with the official icon adapting to light and dark themes.

### Changed

- The Windows portable download is named `CDMW.exe`; its version is shown in About and Windows file properties.

### Fixed

- Archive Browser can extract mixed file types from the right-click menu without losing the selection. Extract Filtered exports all matching results and stays available after other operations finish.
- Archive Browser reads prepared files and DDS preview caches from long Windows paths. File-access failures include the operating-system error and path length in Details.
- Mesh Editor applies imported materials when part and material names differ only in capitalization, avoiding a false missing-texture-binding error.

### Docs

- The Wiki includes Help's Settings, Files & Dependencies guide in all 14 languages. Documentation contributions must keep Help and the Wiki aligned, including corrections made directly on GitHub.

## [0.11.0-alpha.29] - 2026-10-30

### Added

- Archive Browser can batch-export selected PAC, PAM and PAMLOD models as OBJ or FBX into separate folders, with referenced files, progress, cancellation and a final per-model report. Existing output folders are preserved; exporting a PAC as FBX without a skeleton requires an explicit choice.

### Changed

- The Windows portable executable is now named `CDMW.exe`. The version remains available in About and Windows file properties; existing settings and workspace folders are reused.

### Fixed

- Archive Browser no longer freezes while updating preview details after quickly switching between DDS files. Failed DDS previews show the converter's error in Details and retry when reopened instead of keeping a cached raw-byte result.
- Archive Browser reads prepared files and generates DDS previews from long cache paths even when Windows long-path support is disabled. File-access failures include the underlying Windows error and path length in Details.

### Docs

- Help and the Wiki explain batch OBJ/FBX export, cancellation and output limits in all 14 interface languages.
- Help > Documentation explains DDS raw-byte preview warnings, how to retry a failed preview, where to find the underlying error in Details, and what to include in a report. The searchable error reference includes more warnings and diagnostic messages across the app, with recovery guidance in all 14 interface languages.

## [0.11.0-alpha.28] - 2026-10-30

### Added

- Item Finder has a Ships category and an Only DLC items checkbox that works across categories and remembers the selection. It shows newly introduced DLC items, excluding updated base-game items.

### Changed

- Mod exports focus on DMM and CDUMM.

### Fixed

- Archive Browser reads the October 2026 compact archive indexes and DLC packages again. Item Finder and Body & Face Finder include the DLC naming tables. Direct archive patching and item installation remain unsupported for the new layout.
- Item Finder correctly groups DLC ship equipment, blueprints, trade cargo, furniture, food and upgrade materials. Socketable Abyss Gear stays with skill and stat items instead of appearing as gloves or boots. Ship icons and nested model links load correctly. The grid keeps a stable column layout, and background icon loading no longer repeatedly redraws the selection details. Item descriptions display their line breaks.
- Body & Face Finder recovers character names from compressed base-game and DLC tables instead of showing internal filenames. Previews now load for characters with shared skeletons, creature bodies with differently named appearance files, and faces without shape adjustments.
- Static-model previews no longer mistake a texture name inside a PAMLOD material record for another mesh, which prevented a DLC ship from opening.

### Docs

- Help and the Wiki include an error-code and error-message reference in all 14 interface languages, covering uncoded messages, native/helper failures, likely causes and recovery steps. The Wiki links complete message lists and a searchable index for AI helpers. Windows and external-tool guidance explains variable errors and what details to report, alongside the current mod-manager compatibility guidance.

## [0.11.0-alpha.27] - 2026-10-28

### Added

- Body & Face Finder's Export FBX... exports the selected models as FBX files, each with the face shape the selected appearance gives it, and remembers the output folder for the next export.
- Body & Face Finder's Kliff's Character Creator look... exports the look Khione95's Character Creator mod gives Kliff as one FBX per part (body, head, hair and beard), each with the face shape its game prefab gives it, and lists what each part exported. It reads the mod's own files without changing them; height, head scale, colours and sliders are reported but not applied. Only Kliff is supported, and only Character Creator 9.1.16.

### Fixed

- Create New Item no longer refuses to build a plan with "the template wiring is incompatible" when a copied template model's dye setup lists a part that its own material does not dye. Template models keep their dyes as the game ships them, including the other models copied with an outfit, such as its lower body and accessories. If a Glow, Translucency or shader edit removes a template part's dye setup, the error now names the model and part and says how to fix it.
- Create New Item's dropdown lists, such as Preview Variant, Transfer from template, the dye part pickers and the Effects & Perks placement and emitter lists, no longer get wider each time the pointer rests on an entry and moves away.
- After a game overlay install, Create New Item gives the draft the next free suggested name, so Identity no longer reports the item it just installed as already existing. A name you typed yourself is kept.
- Report a Problem returns to the first step that still needs an answer when you click a later step, such as a Summary under 10 characters, and highlights only the step that is open.
- Mesh Editor's Keyboard Shortcuts window lines its key buttons up in the same columns for every group, with even button widths and row shading across the full width. Long action names shorten instead of pushing the keys out of line.
- Create New Item's Capture icon renders the view at full resolution, so an icon made from a small part of the preview is no longer blurry.
- Mod Management explains why an item package cannot load alongside another mod that changes a file the item was built against, such as a character skeleton: disable that mod to load the item.
- Create New Item's steps each need only their own width, so the Output step's destination column no longer makes the other steps wider than a narrow window.
- Closing Create New Item while it is still removing an import's temporary files no longer raises an internal error.

## [0.11.0-alpha.26] - 2026-10-27

### Added

- Mesh Editor saves your work so you can close CDMW and continue later. A mesh opened from Archive Browser saves a draft each time you choose Finish Edit Mesh, including later edit passes, removed parts, View ticks in the Parts list and the Morph & Refit setup; Build Mod also keeps the editing state with the mod.
- Drafts & Mods, a new page beside Mesh Editor, lists your drafts and built mods with when each was saved, its name, game file, kind, edit pass, project and whether it still matches the current game files. Continue Editing picks up where you left off. Name drafts there or with Name Draft... in Mesh Editor, add notes, group work into your own projects with New Project... and Move to Project..., and Duplicate a draft to try a variation. Built mods are only removed from the list; their folders are kept. Add Mod Folder... lists a mod built earlier or by someone else, which reopens its finished mesh as a new edit pass with the game's own materials, skeleton and textures. Continue Earlier Work..., in Mesh Editor and on a mesh's right-click menu in Archive Browser, opens the page. Opening a game file that has drafts asks first, before anything loads, whether to resume one or start fresh. Changes still open in the editor are saved when you finish them, Undo/Redo history is not saved, and hairstyle builds are not listed.
- Mesh Editor has keyboard shortcuts for its tools, selection, views and history, with Blender-style defaults: Q, G, R and S for Select, Move, Rotate and Scale, 1/2/3 for vertex, edge and face selection, numpad views, F to frame and Ctrl+Z / Ctrl+Shift+Z to undo and redo. Hold Shift while selecting to add (a Shift-click toggles one element) and Ctrl to subtract, without changing the Operation setting. Keyboard Shortcuts... in Viewport and in Hair Tools rebinds or clears any key, gives the rail pages and hair tools keys of their own, and keeps your changes for later sessions. Escape now also returns to Orbit once nothing else is open.
- Mesh Editor's Geometry Layers now work in Exact output for PAC game files, without exporting a Free Edit OBJ package to a folder. Copy Selection and Paste New Layer are available as soon as the file opens, and Finish Edit Mesh and Build Mod write each pasted copy into the game Part it was copied from, keeping that Part's weights and cloth data exactly. The copy appears at full detail only; the game's lower-detail versions stay unchanged. A copy must stay inside its Part's original bounds and keep the source's weights and material; otherwise Mesh Editor names the copy and the reason, and Free Edit remains the route for it. In Exact output, hiding a layer changes the view only; delete the layer to leave its copy out. PAM and PAMLOD files and Archive Refit still need Free Edit for new geometry.

### Changed

- Morph & Refit names the next steps once a fit is baked: Finish Edit Mesh at the top right, then Build Mod on the page that opens (or Finish alone for a Free Edit package). Bake is no longer the apparent end of the workflow.
- Every built-in language now translates the roughly 1,000 to 1,700 messages, labels and Mesh Editor controls per language that still appeared in English; product names, file formats and technical identifiers stay as they are. Words translated in the wrong sense are corrected throughout (for example a texture "grouper" fish, a frying pan for Pan, a building window for the Window menu, an electrical outlet for a socket), each language now uses one term for each concept such as mesh parts, sockets, rigs, packages and the tool names, German consistently addresses you formally, and German and Spanish words regain their umlauts and accents. Japanese now translates the Mesh Editor controls that still showed English.
- Mesh Editor's Translucency, Glow and Shader experiments sections explain how to choose parts: open Parts, select them, then choose Back to Inspector. The Parts page replaces the Inspector, so these sections are hidden while it is open.

### Fixed

- Create New Item's Move, Rotate and Scale handles now move the template's own model on Model & Placement when you keep the template instead of importing a model. The preview reloads once when you open that step. Template and Identity show the item without handles, since nothing can be placed there.
- CDMW's window keeps up better while background work runs, such as opening a mesh in Mesh Editor or loading a body or garments for Morph & Refit: clicks and redraws on Windows wait far less behind that work.
- Build Mod after a Morph & Refit fit no longer packages the body the outfit was fitted to, which overrode other body mods even when the body was unchanged. The mod now contains only the outfit, also after Start next edit pass, and Install as Overlay leaves the body out too. To ship changes you made to the body as well, turn on Include the body in the Build Mod window; it is off by default.
- Morph & Refit's Fit keeps a tightened belt over a skirt left at 0% Tightness. The belt previously sank through the loose skirt toward the skin; it now stays outside the skirt where it covers it and still tightens around the waist above it. Small trim resting on the skirt, such as a hanging rope end, now stays on it instead of crumpling through it.
- Mesh Editor's Geometry Layers no longer ignore clicks outside the active layer. After Paste New Layer you can select the base mesh, or any other visible layer, in the viewport and the Parts list again, and choosing a layer keeps your selection. Hiding a layer removes only its Parts from the selection, and its button now says what hiding does to the output. Switching back to Exact output after removing Parts, or with added geometry Exact cannot write, is refused with a reason instead of failing at Finish Edit Mesh. The layer name field starts from the active layer's name, and Delete, Up and Down say why they are unavailable.

### Docs

- Help > Documentation and the Wiki manuals describe what follows Bake in Morph & Refit, and the Material experiments steps now use the Parts page and Back to Inspector instead of the former collapsible Parts section.
- Help > Documentation and the Wiki manuals list the Mesh Editor keyboard shortcuts and how to change them.
- Help > Documentation and the Wiki manuals explain that Geometry Layers also work in Exact output for PAC files, and what that route keeps and refuses.

## [0.11.0-alpha.25] - 2026-10-26

### Added

- Create New Item adds extended item definitions for secondary descriptions, knowledge and item links, bundle entries, item flags, occupied equipment slots, sharpness, presentation references, sealing targets and world/economy fields. Overrides retain existing package compatibility and check supported source references. Raw selectors, counters and game/save effects remain experimental and unverified.
- Create New Item preserves compatible imported skin weights and offers per-part weight reduction, named template/body transfer, loss reports and reversible hiding of equipment variants. Weight transfer follows the model's fit and placement, newer model choices take priority over background work, and Build plan checks that retained physics is compatible with the chosen weights. Missing bones and excess influences refuse preservation; foreign-rig retargeting and in-game deformation remain unverified.
- Experimental `.cditem` v2 adds typed stock-item edits. Create New Item adds regeneration and level-based stats, passive skills, consumable behavior, tags, material eligibility, full-width stacks and amounts, repairs, extraction/use settings, and tier, level and durability controls. Additional item behavior covers pages and inspections, drop defaults, inventory events and docking, currency, conditional icons/prefabs and classification/metadata. Write stock item package exports combat and item settings for the selected stock item with its existing identity. Equipment defaults retain v1 compatibility; extended settings require explicit v2 capabilities. Known nested dependencies are checked; unknown layouts, missing references, conflicting edits and changes to borrowed records refuse. Rebuild, enable/disable and removal preserve compatible contributions. Stock packages allocate no dummy items and require the v2 identity profile. Game and save behavior remain unverified.
- Mod Management adds an opt-in, experimental DMM V3 field-JSON export for independent items that reuse existing models and icons. It retains the original `.cditem` sources and IDs, checks dependencies, and refuses unsupported changes. Existing exports and defaults are unchanged; DMM mounting and game behaviour remain unverified.
- Mesh Editor adds Sculpt > Bend: anchor one point and drag another to bend a selected rope or necklace section while retaining its thickness, with Undo/Redo and cancellation.
- Mesh Editor adds Part colors and Island colors views in the Parts browser, also outside Morph & Refit: each Part or mesh island gets a stable, distinct viewport color, with matching swatches in the Part and island lists and in fit warnings, while textures and exports stay unchanged. Hovering a name highlights it in the viewport, and hovering a surface reveals the matching Part or island name in open lists, including Morph & Refit, keeping your chosen tab. Open Parts on hover opens the list automatically; it is off by default and remembered. Selection and fitting stay unchanged.
- Mesh Editor can continue directly from a finished game-format mesh or add it to Archive Browser for another editing pass, retaining source materials, textures, rig and physics dependencies without changing the game archive path.
- Morph & Refit adds independent fitting controls for whole mesh islands, with an embedded selection list showing each island's fit type and whether it uses Custom or inherited Part settings. Islands can inherit their Part settings again.
- Morph & Refit can preview and restore selected garment shapes from a verified matching unbaked PAC, with Apply, Cancel and Undo/Redo. Restore respects Part and island exclusions; recovering a lost shape requires its matching source.
- Morph & Refit's Fit to body can use the body an archive outfit was made for, found from its skeleton (for boss and NPC outfits whose bones match several characters, the skeleton their character is built on), so loose drapes, layer order and rigid pieces carry over to a differently proportioned body, and the new body does not show through cloth where the original body did not. Cloth near the skin also takes the new body's skin weights so it follows that body when the character moves, with each rigid piece kept in one piece; Take weights from the body turns this off, and parts the game file cannot store new weights for keep their own. Unmarked solid accessories keep their shape as in the existing fitter. The panel names the body used, or says why it fitted to the current body only, and Use the authored body turns it off. Pull to skin, set per garment like Tightness, closes part of the gap many outfits leave for clothing worn underneath; layers on top move in with it and hanging cloth keeps its drape. Tightness does not apply in this mode; in-game fit remains unverified.

### Changed

- Mesh Editor and Create New Item preview translucency closer to the game: only the nearest glass surface shows what is behind it, so glass behind glass and the back of a closed glass part no longer show through. Overlapping glass at the same depth looks darker, where the game can flicker. Dense glass with a light colour now looks milky instead of dark. Refraction and game lighting remain approximate.
- Mesh Editor moves Exact / Free Edit and the Free Edit package controls out of Viewport into their own Output section, with an icon in the collapsed tool rail. A button beside Finish Edit Mesh, such as "Output: Exact", always shows the current route and opens Output. The collapsed rail's tool groups are separated correctly again.
- Mesh Editor makes control types easier to tell apart in every theme: unavailable buttons now look clearly faded while staying readable, values look like entry fields, sliders fill with the accent up to their value, and Delete and Clear Refit use the theme's error colour. Status text such as "Preview active" and the Body and Bound counts is now readable on the Light, Desert Dawn and Glacier themes, and colour legends show swatches.
- Morph & Refit is easier to follow: Setup lists body, garments and binding in order with a direct route to Fit, ticks completed steps and highlights the next action, the tabs show their order, and Bake, a pending Apply and Finish Edit Mesh stand out when they are the next step. Fit uses compact sections, an explicit selected/all garment scope and one settings editor, lists garment names on the left and keeps Restore fitting shape at the end. Body regions and local influence open from their headings and show active restrictions and masks; body-slider creation lives in Shape, which explains when body controls are unavailable. A refused fit highlights the affected garments in the viewport, lets you select them from the warning and suggests a next step while keeping the previous preview. Loaded files describe their role in plain words (for example "1 of 2 Parts" or "not assigned yet") instead of MIXED or UNASSIGNED tags, counts read "1 Part" rather than "1 Parts", and several status labels that appeared in English are now translated.
- Mesh Editor groups its Finish actions, distinguishes Resume current edit from Start next edit pass, and adds clickable help. Overlay restoration is removed from this page.
- Create New Item re-enables DMM export for testing with updated DMM versions. In-game item and texture compatibility remains unverified.
- Experimental virtual loading accepts the Ultimate ASI Loader 9.7.4 bootstrap (`winmm.dll`) as well as 9.7.1; any other copy is still refused.
- Settings lists all ignored folders together and lets you remove any default. Archive scans also ignore `dmmsa`, `dmmgen` and `CrimsonFastLoad.backup` by default, while preserving saved custom exclusions.
- Model Library has a simpler layout: one bar for Mirror/Local, search and Reload; a Sources panel that shows only the mirror catalogue settings or the local folders for the current view; and a Filters strip with column filters placed over their columns. Both panels can be hidden and stay as you left them, and Filters shows how many filters are active while hidden. Preview, Use in Create New Item and the other model actions sit beside the preview, Download Checked sits under the results, and progress, Cancel and result counts share one status line. Empty results now say whether to build the search index, add a folder or relax the filters.
- Create New Item's Output step is easier to follow. Build plan now sits under the plan status, directly above Write mod folder or Install as an overlay, and Add to existing mod and Include mounted items appear together at the top of the Mod folder settings. Changing the output folder, mod manager, mod name or overlay folder number, or switching between Mod folder and Game overlay, no longer clears a built plan; changes that do clear it say why. Max stack on Stats & Prices is sized like the other number fields.

### Fixed

- Translucency in Create New Item and Mesh Editor bakes each model variant from its own textures. Items whose layered parts differ between variants, including many gloves and armour pieces, previously gave every variant one variant's colours and surface maps.
- The Translucency panels in Create New Item and Mesh Editor start from the thickness and extinction a part's material already has, instead of overwriting them with Light absorption.
- Glow on a translucent part is no longer shown in the preview, and the warnings now say the game does not draw it. The game's translucent shaders do not read glow maps or colours.
- Create New Item no longer waits on "Opening the archive catalogue" for half a minute each time it opens. Its check of the archive catalogue against the game's index files is reused until the game or a mod changes the archives; the first check after a change is faster, says what it is doing, and no longer runs at background priority once the tab is open.
- Update image handling and build dependencies to address newly disclosed security vulnerabilities.
- Morph & Refit restores useful fitting for fresh setups while keeping explicit Part and mesh-island Tightness choices, including 0% for loose skirts, drapes and hanging trim. Intermediate Tightness no longer uses checks from a different strength, zero Clearance still keeps tightened cloth from passing through the body, and thin folded panels turn with nearby cloth without pulling adjacent faces apart. Valid fits can finish sooner once clearance and shape checks pass; complex intersections can still be refused or need manual adjustment.
- Morph & Refit fits broad waistcloth closer to the body's contours, with flexible belts following the cloth beneath. Turned rims retain their thickness across matching material seams, and refitting preserves smooth shading without rounding intentional hard edges. Rigid accessories follow their fitted support without distorting the cloth's fit; matching rigid island settings also keep small accessory caps attached. Layered wraps, belt details and attached bows resist sharp folds; recognized solid accessories, including daggers sharing a Part with cloth, retain their shape. Explicit island settings and exclusions remain respected, and one difficult contact no longer over-smooths unrelated garments.
- Create New Item's Effects & Perks viewport shows its first placement preview in seconds instead of about a minute. While it prepares, the viewport says so with an activity bar instead of "Select a model to open Preview.", and the status line beneath it no longer cuts off its first letter.
- Create New Item no longer stalls for half a minute or more where it searched the whole archive catalogue. Finding the character body for an armour weight transfer, filling the Default and Emoji texture pickers in an item's behaviour settings (over a minute) and checking each map or behaviour icon now take seconds or less. Build plan for an independent item with custom variant models also no longer spends about ten seconds re-indexing the game archives.
- Create New Item's Effects preview fixes missing or incorrectly shaped sprites caused by unused mesh references, and keeps parent-driven particles off when their carrier's spawn count is zero. Flames whose particles live indefinitely, such as Torch 4, stay where their authored life ends and keep animating instead of drifting out of view; how the game moves them after that is not yet known. A new Loop control, on by default, replays effects that play once, so they no longer need Restart. Emitters that keep only one or two particles alive at a time no longer blink out for seconds, and the 11 shipped effects whose names contain a dot, such as `fx_fire_common_b__fire0.5m`, can be previewed and used.
- Excluding a PAC mesh island in Mesh Editor also works where lower detail levels simplify its corners along neighbouring edges.
- Mesh Editor retains PAC detail-level section layouts when reading, inspecting cloth records and rebuilding models, while preserving lower-detail geometry and skin data during position edits.
- Create New Item correctly reads large stack counts and distinguishes item type from category, including items with secondary descriptions or level requirements. Existing `.cditem` formats and edit limits are preserved.
- Independent item preparation no longer rejects unrelated sequence files in mounted mods or selected mod folders.
- Mesh Editor reduces work after Grab and other viewport drags by submitting only changed vertices, while retaining validation and Undo/Redo.
- Morph & Refit adjusts rigid necklace depth and tilt while keeping the assembly centred, and fits belts snugly over cloth wraps. Layered band and rope fits avoid jagged ridges on irregular rolled edges, retaining their taper, height contour, proven wall depth and clearance. Raised cords and compact knots remain visible after fitting again. Local clearance repairs preserve Flexible shirt and cuff hems, including rolled and tilted edges, while allowing cuffs to clear wider body surfaces. Hem refinement retains a checked fit if the adjustment cannot finish safely. New self-crossings still reject the fit. Follow strengths, Skip and protected parts retain their controls. Fitting respects Include exclusions in the same editing session, leaving excluded garment surfaces unchanged; saved drafts and PAC exports retain those choices. Fitting after Part or island removal avoids false clearance-solve failures and limits stretching in attached cords. Finish Edit Mesh retains valid body and armor fitting edits alongside earlier mesh edits instead of reporting an unrecorded position change.
- Create New Item respects ignored archive folders, so excluded `dmmsa`, `dmmgen` and custom mod folders no longer block loading as missing archives.
- Mesh Editor fixes false topology errors when finishing reopened geometry edits. Parts and mesh islands use separate tabs in a resizable full-height panel, with compact rows, aligned View / Include columns and expandable physics details. They retain selection and scrolling, explain restrictions and blocked Delete actions, and offer Free Edit where supported. Move, Rotate and Scale number fields remain reachable beside a docked panel at larger text sizes. Completed fitting, imports and geometry edits can continue from the finished mesh.
- Mesh Editor preserves colours and texture layers when starting another edit pass or reopening an edited Archive Browser result, including after the original editing session closes.
- Mesh Editor replacement imports clarify scope, part mappings and Free Edit restrictions. Compatible GLB/glTF skins retain authored weights on PAC targets, including Blender armatures with changed local bone axes and a verified matching rest layout. Imported materials resolve differing equipment labels while preserving untouched parts and variants. Rig retargeting remains unavailable, and game animation is unverified.
- Mesh Editor keeps larger or offset replacement meshes visible while orbiting the camera, without resetting the current view.
- Mesh Editor Free Edit lets imported meshes choose or change their output folder and avoids clone-related whole-Part deletion failures while retaining Undo/Redo. Remove Duplicates supports skinned meshes in Free Edit and Exact PAC LOD0 output, retaining surviving vertices' deliberately edited weights and safely updating identical stored LODs. Moving vertices before Remove Duplicates no longer causes a false vertex-count rejection at Finish in either output mode. Unrecorded skin changes remain blocked, and Free Edit OBJ output omits rig weights. Other Exact cleanup actions remain restricted. Physics labels identify retained source data and explain that OBJ output does not preserve game physics.
- Mesh Editor topology tools behave as expected after and around Part edits. After Delete Part, later edits reach the Part you selected instead of the next one or none, and Undo restores each Part's link to its original game section. Dissolve rotates an interior edge without turning its faces inside out, and leaves border or concave edges unchanged instead of deleting the faces beside them. Remove Doubles keeps UV seams split and other vertices' normals intact. Extrude replaces the selected faces with the moved cap instead of keeping them inside, adds no walls along seams within the selection, and Extrude Edges extrudes the edge itself. Edge Split separates only along the selected edges, and Subdivide and Refine Smooth no longer open cracks at UV seams. Vertex colours, extra UV sets and morph targets of imported meshes stay matched to their vertices after topology edits.
- Mesh Editor opens successive PAC files from either Archive Browser action without getting stuck waiting for a previous mesh's textures.
- Switching away from Create New Item while its interface starts no longer causes a false timeout. Returning continues the same workspace.
- Disabled highlighted buttons, such as Texture Editor's export actions, now look disabled instead of active.
- Mesh Editor translates its remaining English labels, tooltips, messages and body-control slider names in German, Spanish, French, Italian, Brazilian Portuguese, Polish, Turkish, Korean and Chinese, and corrects mistranslated 3D terms in all 13 translations, including Bake, Fit, Scale, Free Edit, view directions, garment binding and hair locks. Japanese still shows some English text for now.

### Docs

- Add a public Crimson Desert research reference covering file formats, findings, evidence levels and open questions, with ongoing maintenance and archival guidelines.
- Expand Create New Item and Mesh Editor guidance, and structure all Wiki guides as language manuals with a Home introduction, localized contents sidebars, practical steps, clear controls and separate limitations across all 14 interface locales.

## [0.11.0-alpha.24] - 2026-10-20

### Added

- Developer device tests can run through the portable executable, retain JSON results and match one inspected frame before a guarded baseline action. Native-item scenarios remain unavailable until their separate game contracts are verified.

- Settings > Paths shows the folders ignored during archive scans and lets users add or remove custom exclusions, including nested folders. Changes apply on the next archive load or refresh.

- Developer inspection explains `.cditem` identities, owned resources, stock edits and remaining dependencies through current validation. It reports the current shared-file composition limit and can refuse an unsupported isolation claim before publication.

- Mesh Editor adds experimental World-object glass controls, and Mesh Editor and Create New Item add Equipment glass controls for compatible materials. Layered Standard/Emissive equipment converts to private textures with its composed colours and surface maps; dye colours become fixed. Mesh Editor disables unsupported shader choices. Thickness, absorption and shadow colour strength retain each shader's supported ranges; preview approximates absorption, while coloured shadows and refraction require in-game testing.
- Mesh Editor can save sculpted body shapes as sliders and save outfit corrections for individual sliders, compare the fit with corrections hidden, and reset corrections for selected garments, with profile and preset reuse and Undo/Redo.
- Morph & Refit can generate anatomical controls from a verified body and skeleton, combine coordinated body adjustments with retained manual values, and link or independently edit paired sides without losing their previous settings.
- Morph & Refit adds selected-vertex influence masks, allowed body regions for chosen garments, and a Rigid component mode that preserves the shape of connected hard pieces.
- Mesh Editor can save and load fitting setups containing body-control layers, garment settings, influence masks and body regions. A reusable setup list shows verified matches for the loaded body and outfit and applies them together or to selected garment Parts.

- Mod Management adds experimental virtual loading for independent item packages and supported mods. It keeps original game archives unchanged, retains item identities, verifies a save backup before each virtual launch and refuses changed or incompatible inputs. It requires the verified Windows executable and existing ASI bootstrap; item, effect and other-mod compatibility still require testing.
- Shared files scans archive-installed items and saved virtual-profile `.cditem` packages against mounted mods or an extracted mod folder, including the virtual profile's selected folders. It reports conflicts and missing package data, preserves supported unrelated record changes, and directs virtual results to **Mods > Apply changes**. Archive-only results support a reviewed rebuild or separate merged package; runtime plugins and in-game compatibility remain unverified.
- Item identities can rebuild installed packages from their retained source without changing item IDs, using the normal review and backup flow. Removed entries offer **Delete saved identity**, including bulk deletion with one confirmation and verified backup before freeing their IDs; old saves may still need those IDs. The confirmation shows the selected items and game folder directly. Virtual profiles compiled by an older or different compiler require **Apply changes** before launch.
- Experimental `.cditem` v2 supports the existing item recipe and developer-authored edits to existing stack counts and stat values. Disjoint typed edits combine, opposing edits and changes to records required by legacy packages are refused, and removal recomposes the remaining changes. Field-only packages allocate no dummy items and use a v2 identity profile that older CDMW versions refuse. Create New Item still exports v1; game and save behavior require separate verification.
- Experimental `.cditem` packages can declare exact dependencies and typed references to other packages' exported item identities. Missing or changed providers, dependency cycles and removal of a required provider are refused within the same installation or virtual profile. Game-reference relocation and save compatibility require further adapters and validation.
- Texture tools can create and update standalone `.cditem` replacements for supported existing textures. Exact source and descriptor checks preserve the texture registry; compatible replacements keep separate ownership, while conflicting writes refuse. Packages use no item IDs and support physical or virtual deployment. New paths, unsupported DDS layouts and visible game behavior require further validation.
- Experimental virtual sessions retain launch and verified-backup observations in local receipts, with recording failures shown separately from launch outcomes. Save research prepares a six-stage protocol from explicitly selected disposable copies and retains the actual post-attempt input for restored-provider checks. Producer, ancestry, slot membership and save compatibility remain unverified.
- Independent item packages can copy verified template collision physics while preserving unchanged mesh and cloth bindings, including when adding effects or emission. Unknown physics layouts and transfers to changed geometry are refused. Armor physics still needs in-game validation before community support is advertised.

### Changed

- Mesh Editor reduces repeated work when smoothing, viewing bone influences and updating mesh geometry. It reuses unchanged texture data and prepares the selected editing LOD first.
- Inspect File Formats separates archive inventory from application import, editing, export and package workflows. It includes optional interchange and experimental `.cditem` coverage, explains bounded mesh and sidecar edits, and links to the current tools with their prerequisites. Editing filters retain supported zero-count formats, while application packages have no archive count. Updated capability notes and the generated report keep remaining limits and historical evidence explicit.
- Hair Tools adds background and hair color controls, identifies the material slots used by its DDS files, and applies width and follower-card settings to new strokes. Hair recoloring updates the referenced color textures together while retaining support maps and authored mip levels. Hair Tools remains experimental and unverified in game.
- Morph & Refit adds Tightness to fit loose garments inward around the loaded body while respecting part modes, protection masks and openings. Fitting preserves face coverings over incomplete body meshes, reduces waist and cuff gaps caused by nearby cloth edges, and prevents isolated waist points from pulling toward a nearby arm. Rounded areas fit with fewer unwanted sharp points while retaining folds. Disconnected layered surfaces keep their spacing even within one Part, trim retains its spacing, adjoining panels stay together at their seams, and tiny matching body-border offsets no longer destabilize the fitted hem. Sleeves fit larger bodies without bloating, and long-dress hems narrow without flaring or pulling toward the feet. Fit settings survive drafts and reusable setups; Reset and Bake remain undoable. New saved formats require an updated reader.
- Morph & Refit groups its controls into Setup, Fit, Shape and Saved tabs, opens slider creation directly, and keeps preview and pending-edit actions visible below the scrolling controls. Fit exposes garment selection, influence and body-region controls directly, with Flexible, Rigid component and Skip choices beside each garment before fitting. Clicking a garment name highlights it and loads its strength settings; separate region checkboxes preserve body selections. Hard pieces retain their shape across matching material seams and move with fitted cloth to clear the body, including when fitting onto a larger body. Assembled necklaces keep their links and pendants together, preserving their spacing and orientation while moving clear of the skin. The older bending mode is labelled Offset follow to distinguish it from shape-preserving fitting. Mixed garment selections show differing settings and apply only edited fields, preserving each Part's other values; pending settings must be applied before Fit to body. Analyze current fit reports sampled body clearance and recognized layer spacing for the current preview, with stale and unavailable results identified.
- Morph & Refit prepares added archive armor faster while preserving textures, Undo/Redo and per-file export validation.
- Virtual Loader components now show their CDMW product and version in Windows file properties. This improves identification and does not establish antivirus acceptance.
- Mesh Editor gives Translucency, Glow and Shader experiments separate Inspector headings, accessible with Parts collapsed. Mesh islands starts collapsed inside Parts.
- Create New Item reuses a verified clean archive catalogue for repeated independent Build Plan operations and prepares localized search names with less parsing work. Source changes still invalidate reused data, and each plan retains its own dependency tracking.
- Mod Management keeps inventory browsing available during runtime status checks and opens Files and history with less temporary memory. Apply and Launch still require a current status check.
- Compatible sculpt commits and edited mesh package imports retain Morph & Refit state. Pending sculpted sliders and outfit corrections must be saved or discarded before Finish, and changed topology or source mappings are refused.

- Mod Management opens one searchable, sortable mod list showing each mod's type, loading method and status. **Apply changes** prepares and saves supported new selections, then **Launch game** starts them. Right-click menus and multiple selection expose available mod and identity actions. Virtual `.cditem` packages offer Details and Enable/Disable; disabled mods remain listed after applying changes and reopening. Installed mods support bulk removal and Enable/Disable with review and backup. Existing installs retain their loading method; externally managed mods are clearly identified. First-time virtual loader setup asks once in the same flow, with verified CDMW updates automatic afterward. Installed-only games launch without virtual setup. Previews open from the selected mod. A single tab row opens Mods, Prepare packages, Item identities, Shared files, and Health and recovery. Lists fill the available window, package settings and profile tools open on demand, and controls adapt to narrower windows and larger text.
- Create New Item makes its `.cditem` output explicit. Mod Management keeps guidance concise and adapts to window size and text scaling. Archive folders show existing files by default; Show missing references reveals stale mod entries, and Clean missing references removes them after review and a verified backup. Item package tools retain sortable, resizable columns and numeric Game ID sorting. Repackage keeps results inline and supports cancellation.

### Fixed

- Mesh Editor keeps the session, previous edits and Undo/Redo when deleting the last vertices in a part. Exact PAC export now supports fully deleted parts across all stored LODs while preserving the other parts; unsupported layouts remain blocked.

- Settings > Paths uses the selected language for Archive Locations controls and folder-exclusion guidance.
- Archive validation rejects mount lists with inconsistent directory counts before installing an overlay.
- Developer game tests retry brief Windows file locks when restoring the original runtime files.

- Independent item packages privately copy supported DDS references in their owned mesh materials, including selected variants and companion meshes. Exact material fields, source checks and separate update/removal ownership are preserved; existing installations use the normal rebuild flow.
- Independent item composition allows external or typed edits to a donor ItemInfo row after validating a distinct cloned record with no retained donor identity. Borrowed item and resource dependencies stay protected.
- Independent item imports refuse ASCII ItemInfo name-hash collisions against selected packages, stock/external names and retained reservations. External rows with mismatched directory and body IDs are rejected before composition.

- Independent item collision errors identify the incoming package, conflicting resource paths and existing owners, including external mods and retained identities.
- Moving and resizing CDMW windows across monitors avoids interruptions from layout corrections, repeated geometry saves and redundant DPI updates. Embedded previews stay clipped to their scrolling panes, and usable window positions between screens are preserved.
- Placement & Animations preserves the selected animation clip during socket edits and Undo/Redo, avoiding unnecessary destruction of the clip list during history navigation.
- Mesh Editor keeps Cleanup settings compact at larger font sizes, and refuses finishing plain geometry edits when their Undo/Redo snapshots exceed the history memory limit. Create New Item search fields retain typing focus while results update, and retired import and preview cleanup remains safe after closing its owning dialog. Closing tools cancels pending column-layout restoration to avoid errors from deleted controls.
- Archive Browser controls catalogue cache growth in the background, reclaims unused older generations and prepared files, and preserves active files and reusable indexes for fast reopening. Overlapping workers protect new catalogue generations during refresh so cleanup cannot remove an index being opened.
- Hair Tools erases imported hair locally by default instead of deleting an entire connected scalp section. Whole-lock deletion remains available. Head references retain the sides of the skull and share the character's authored face and body proportions, removing the wide rim around the jaw and temples; narrowing drawn locks also narrows their follower spread.
- Mesh Editor can exclude PAC mesh islands whose lower-detail geometry shifts, splits or disappears, including interlocking accessories with retained UV and skin data. Single-island parts and the last island in a part can be removed through their island's Mod control, and individual islands remain restorable. Lower detail levels keep a valid hidden part when all their surviving islands are excluded. Ambiguous mappings remain rejected, preserving unrelated geometry.
- Create New Item keeps **Show the character** and the template weapon visible after Equipment glass or other shader experiments refresh the preview, preserving hand-placement comparison and editing only the imported model.
- Mesh Editor identifies physics inspection blocked by Morph & Refit, explains that the physics data is unchanged, and pauses the jiggle overlay instead of showing unknown physics. Detection and the overlay return when the restriction clears.
- Archive Browser pauses background Finder and New Item preloading while typing, scrolling, dragging or using embedded viewports, then resumes after a short idle period without losing progress. New Item's full archive integrity checks run separately from the interface to reduce startup stuttering; opening Mod Management keeps the unrelated preload in the background. Requested tool loads keep priority, and archive results arrive in smaller steps to keep input responsive. Archive scans exclude CDMW's saved internal generations and `crimsonforge_backups` to avoid duplicate entries and missing-file failures; affected catalogues rebuild automatically.
- Morph & Refit preserves saved corrections and prior definitions when sliders are edited or undone. Undo/Redo can cross between body controls, fitting and earlier mesh edits without losing retained history. Cancelling a correction restores every Part's previous shape and slider values; clearing a fit removes applied corrections while retaining their saved data. Resetting corrections verifies any retained correction data.
- Morph & Refit supports larger body profiles through creation, saving, loading, portable presets, drafts and Undo/Redo without fixed profile size errors or blocking the interface. Body controls accept displayed Both limits with fractional side values, keep Undo/Redo available after unrelated preset saves, and apply Reset after leaving an unchanged number field. Layered controls block changes during unfinished slider authoring or correction comparison, and refuse saved corrections when their source geometry or bindings no longer match.
- Morph & Refit keeps setup application limited to the selected garment Parts, including after reopening meshes without current bindings, and preserves unselected corrections. Failed setup application restores the previous shape, controls and saved files before retrying. Masks and fitting setups apply together across connected Parts, and compatible session replacements after Bake remain eligible for changing allowed body regions.

- New-item texture registration distinguishes DX10 formats and refuses incomplete or unsupported DDS layouts before output. Mod merging also checks that each declared texture contains its complete pixel data.
- Item Icons accepts selected targets from the paged Archive Browser, so compatible previews and exports remain available after selecting an existing icon DDS.
- Mod merging lists added folders as separate named rows, retains earlier choices when adding another and shows full paths on hover. It accepts generated-icon registries in the game's flat XML format and preserves their surrounding content. Create New Item and mod merging support both filename spellings used by the game and retain equivalent repeated icon entries, while refusing conflicting definitions and reused generated icon names.
- Independent item packages keep a fixed v1 schema so authoring-model changes cannot silently alter supported package fields or enum values.
- Independent item preparation, ordinary New Item catalogues and mod merging retain the original archive indexes used for resource reads. Changed indexes refuse before output even when file sizes and timestamps are unchanged; cached catalogues receive the same verification.
- Overlay changes, installation, migration and removal roll back only the targets their transaction tried to change. Untouched external files survive cancellation; unknown contents are preserved with a recovery error. Automatic rollback uses a separate scoped manifest and keeps the full original backup intact.
- New Item, Mesh Editor and mod-management operations report completed exports, installations and virtual launches even when cancellation arrives late. Cancellation no longer hides a real failure or leaves a successfully exported item's identity out of sync. Mesh overlay recovery failures report the backup location instead of claiming rollback succeeded.
- Independent item exports can retain typed field requirements, exact package dependencies and separate contributors in a semantic `.cditem` wrapper for CDMW reimport. Compatible fields and equal requirements survive export, updates and removal; contradictory requirements, changed sources and conflicting identity bindings refuse. Legacy-only exports remain available, while untyped foreign contributors and game-reference relocation stay unsupported in semantic exports.
- Independent item scans and composition accept compatible exported texture and character mod folders while retaining their metadata checks. Conflicting replacements, changed mount requirements and unsupported metadata remain refused.
- Virtual profile application reports a recovered successful change only after verifying the matching ownership, profile and generation files, and keeps publication or cleanup diagnostics visible. Failed or uncertain recovery remains an error.
- Save research distinguishes reported, failed and unknown save attempts from observed file changes, including unchanged, partially changed or missing selected files. It detects the wrong restored copy before and after loading and leaves save provenance and compatibility unverified.
- Independent item histories share repeated compilation details within the existing size limit. Oversized overlay changes refuse before archive construction, report the required size and limit, and preserve the previous readable installation. Updated physical inventories require this CDMW version; portable packages and item identities are preserved.
- Large independent package imports, exports and preparation use less memory, including repeated resources and physical overlay rebuilds. Repeated preparation reuses validated packages and shared resources, including common textures, while preserving separate ownership, updates and removal. Backup and publication checks still compare complete files. Cancellation interrupts resource processing, including validation of an existing export, and failed or cancelled updates preserve the previous file. Exports exceeding the supported resource limits are refused before replacement.
- Texture Editor brushes keep consistent spacing across mouse movements, honour low Flow values and reach the mouse-release position. Quick Mask uses the same spacing and flow corrections. Undo and Redo buttons update after painting and history navigation.
- Virtual loader preparation runs outside the GUI process and can reuse verified private outputs for unchanged inputs. Launch avoids duplicate prepared-output hashing while retaining final native verification. Proven unused archives can use pinned metadata checks; unresolved dependencies or external providers retain full content checks. Verification shows checked bytes, elapsed time and the current file, and errors identify changed inputs. Progress updates no longer flood Activity, and status polling avoids page flicker or repeated inventory refreshes. Windows security blocks identify the affected runtime file and stop repeated attempts with the same build during that CDMW session.
- Independent item packages recognize named manager archive folders such as `dmmgen` and `dmmsa`, while still refusing conflicting mounted mods and ignoring unmounted ones. They also protect newer ownership from overlapping operations, allow further items to be authored after installing generated textures, recheck imported model bindings, preserve inherited equipment visibility rules for copied variants, and consistently remap and validate cloned effect references. Effects with embedded emitters export without false missing-file errors. Visible effect behavior still needs in-game verification.
- Create New Item can read available archives after a mod folder was manually deleted; missing required game archives still produce an error. Game-update checks now handle added and replaced textures without the unpacking error.

### Docs

- Mesh Editor documents anatomical controls, reversible linked sides, sculpted sliders, correction comparison and reset, selective following, rigid components and reusable fitting setups, mixed garment settings and current-fit measurements, including sampling, compatibility, baking and output limits.

- Independent items and Virtual Loader describe current module coverage, folder coexistence, export limits and scoped recovery. They distinguish verified save backups and observed save attempts from save compatibility, and identify the missing adapters and trusted profile-origin evidence.

## [0.11.0-alpha.23] - 2026-10-04

Adds guided private problem reporting, mounted-item packaging and expanded Mesh
Editor cloth tools, with faster browsing and more reliable authoring workflows.

**Export availability:** Create New Item supports CDUMM (the default) and
CDMW game overlays. DMM remains visible but disabled because of new-item and
texture-registration compatibility problems. Mesh Editor replacement exports
still offer DMM and CDUMM.

**Experimental features:** Weapon collider export, generated cloth guides,
material/shader experiments and other labelled experimental tools still need
in-game testing. Physics and material previews approximate the game; preview
tuning does not establish in-game behavior.

### Added

- Create New Item offers experimental independent `.cditem` packages. Mod Management installs and updates compatible packages without manual merging, retains item identities after removal, and transfers mappings with identity profiles. Unsupported dependencies and conflicts are refused; in-game and save compatibility remain unverified.
- Create New Item can combine mounted overlay items and their assets with a new item in a separate CDUMM package. Output reviews the included items and archives, reports missing assets or conflicts, and supplies installation and rollback steps.
- Jiggle can adjust named bone regions independently through the existing contribution control, preserving skin-weight blending across LODs, Undo/Redo and saved drafts. Recovered drafts can use the whole-part controls without reopening the archive. The existing bone preview settings can also target individual regions; solver settings remain preview-only.
- Mesh Editor offers experimental spline playback with flexible starting settings, guide rotation and adjustable spring-back. Verified rigid attachments can preview without a character skeleton, and saved profile edits refresh the loaded preview.
- Mesh Editor previews cloth against supported rigid weapon parts or a separately positioned weapon reference. Collision inputs can come from external files or game archives; body and weapon shapes can be inspected through the mesh before playback or while paused. Experimental weapon collider export supports Undo, drafts and Build Mod, alongside an explicit own-model collision profile override; in-game activation remains unverified.
- Report a Problem is available below Support Me in the sidebar with a bug icon. Its five-step guided form has tool/action menus, relevant input and setup choices, stall questions and optional **?** help. It includes a readable review, fitted screenshots, redacted evidence, a receipt screen and saved drafts for retry. Public clients use a browser verification check without shared access keys; reports go to a separate private GitHub repository with duplicate protection, submission limits and retry guidance. Destination and privacy details are available through optional help.

### Changed

- Create New Item renames Perks & Effects to Effects & Perks to match its initial Effects tab.
- Create New Item labels every placement value with its axis, identifies scale width, height and depth, and adds optional Uniform scale to resize all three axes while keeping the current proportions.
- Create New Item keeps DMM visible but disabled, with an explanation that DMM 3.5.0 can lose new items and their texture registrations. Saved DMM selections switch to CDUMM; CDMW game overlays remain available.
- Mesh Editor's Experimental features button expands Weapon colliders, Collision sources and Create cloth guides within Cloth settings, with one weapon PAC picker in Collision sources. Wind preview is removed from Jiggle because it does not affect Cloth. Explanatory text uses hover help, collision sources show shorter filenames, and Selection controls open directly from the Selection heading.
- Mesh Editor Action History supports selecting individual entries and right-clicking to undo from that action or restore through an undone action. Later actions remain available to restore until a new edit replaces them.
- Problem reports collect recent activity and logs across tools, detailed worker and helper failures, crash or hang evidence and build fingerprints. Evidence refreshes when preparing a draft, with missing or truncated sources identified in the reviewed report.
- Faster archive browsing, effects-library discovery and effect metadata loading. Browse Archives and Mesh Editor prepare model geometry and textures faster on the first load after restarting. Browse Archives reuses the existing catalogue for shared shader defaults, avoiding the initial scan of unrelated materials. Create New Item uses a smaller working cache for archive lookups, reducing startup work and memory use. Layered model textures decode in parallel, and Mesh Editor texture follow-ups reuse unchanged prepared dependencies.
- Archive Browser uses the standalone backend exclusively; legacy `CDMW_ARCHIVE_BACKEND` overrides are ignored.
- Item Finder places categories and item counts on the left, results in the centre and details on the right. Categories start collapsed, and reopening restores expanded groups, search and category filters, the result page, selected item, scroll positions and pane widths.

### Fixed

- Mesh Editor displays loaded weapon references with separate move and rotation gizmos. Moving the weapon drives cloth contact continuously when Weapon collisions is enabled, including fast drags. Position and rotation use compact horizontal XYZ rows with stable height. Body and head collision sources remain selectable for models with embedded volumes and can combine external files with game archive inputs.
- Effects & Perks filters the library by effect names, categories and types without including unrelated shared resources or nonmatching selected rows. Infinite-lived flames such as Torch 1 no longer receive an artificial preview fade-out when they have no authored opacity curve. Sprite effects support placement rotation, with an emitter Orientation choice for camera-facing flames such as Jwibul; the choice is retained in saved and exported effects.
- Browse Archives opens Select Extension without blocking the application, removing the delay before its cached list appears. Repeated clicks bring the existing picker forward.
- Create New Item shows export blockers with the affected items and source archive, offers an existing mod folder to extend, and keeps write errors visible after progress stops.
- Current Tool Log and Create New Item's Output log automatically follow new messages and keep the last line fully visible when resized or reopened.
- Texture Workflow's OpenImageIO actions start correctly in the current workspace and deliver their reports to the authoring panel.
- Create New Item requires Finish Edit Mesh before accepting edited parts, separates Effects layer selection and renaming from visibility, and retains issued item IDs and model names across restarts. Apply placement avoids a hard crash caused by background cleanup of UI objects and long reference-resolution delays with large archive catalogues. Current Tool Log reports its phases, timings, reference lookups and texture-conversion activity.
- Mesh Editor can apply and restore shader experiments in saved replacement drafts without reopening game archives.
- Mesh Editor identifies cloth and spline physics per part, shows retained guide and jiggle influence, and explains missing data or preview limits.
- Mesh Editor no longer rejects Finish Edit Mesh when Windows uses a redirected temporary folder.
- Rapid tool switching pauses inactive tool preparation, list updates and automatic previews. Recently used previews resume without recreating their renderer, and embedded-window focus and resizing avoid unnecessary work during navigation.
- Completed problem-report browser checks keep their success message when the used verification token expires.
- Dropdown lists open below their fields when space allows and scroll instead of expanding around the selected item.
- Mesh interchange preserves supported material maps and values, UV sets, vertex colours, skin weights, rigs, morph targets and existing animation clips. Export packages include portable textures, game metadata and format-limit reports.
- Meshes returned from Blender retain part/material assignments, local coordinates and bounds after renaming or reordering. Companions recover missing UV sets and textures; geometry-only meshes can return without unwrapping.
- FBX import uses the selected Blender, supports cancellation and retains all bone influences and correct vertex colours. FBX export accepts mixed numeric vertex data.
- Archive Browser's Export OBJ dropdown opens the export workflow for the selected mesh without requiring a loaded preview.
- Item Finder keeps category names, item captions and actions readable at narrow widths and larger fonts; long details wrap without changing copied text.
- Select Extension responds to early startup clicks while archives are loading, fills in automatically without losing the search, and closes reliably after selection.
- Hair Tools draws smoother locks and handles slow strokes reliably. Smooth keeps the tip in place, Lengthen extends the tail gradually, and Curl follows each lock's direction. Brushes affect every visible lock inside their radius, including Cut and Lengthen, with steady strength as locks enter the brush and one Undo step per cut stroke. Unavailable hairstyles remain previewable with their compatibility reason while Start stays disabled; styles with separate base and tail meshes remain unsupported.
- Archive loading and item indexing retry temporary failures once. Stalled work stops after five minutes without progress and offers retry and error details; item-name failures leave archive browsing available.
- Later launches reclaim abandoned temporary data while preserving active sessions, recovery backups and export history.
- Archive scans exclude backup vaults, preventing extraction failures from missing backup files. Existing affected catalogues rebuild automatically.
- ZIP exports retain complete mod folder names, including dots and manager suffixes. Repackage Mods avoids filename-selection loops and remains cancellable.
- Model Library keeps checked models through sorting and refreshes, and removes missing models from batch selections.

### Docs

- Reorganized feature guides for clearer navigation while retaining detailed workflows and compatibility limits.

## [0.11.0-alpha.22] - 2026-09-29

Expanded Mesh Editor and Create New Item authoring, material and physics controls,
mod management, and faster previews. This release includes the unpublished
alpha.21 checkpoint; alpha.20 was the previous GitHub release.

**Export availability:** Create New Item supports CDUMM (the default) and
CDMW game overlays. Its DMM export is temporarily disabled while compatibility
issues are investigated. Mesh Editor replacement exports still offer DMM and CDUMM.

**Experimental features:** Material and shader experiments, generated cloth guides,
and item visibility overrides still need in-game testing. Overlapping transparent
surfaces can show triangles or other visual artifacts. Physics and material
previews approximate the game; preview motion, wind and collision settings do not
change saved mesh or profile settings.

### Added

- Mesh Editor adds percentage adjustment and height-based gradients for retained jiggle influence across stored levels of detail (LODs), with Undo/Redo and saved drafts.
- Jiggle and Cloth previews offer current/original/disabled comparisons, Freehand model movement, and supported rig, wind and body-collision controls. Region colours and tint help identify jiggle influence; Keep model centred is enabled by default.
- Mesh Editor can edit cloth physics profiles by variant and assignment group, restore source values, and include the edited profiles in Build Mod. Profile-only edits leave mesh geometry unchanged. Preview can load supported profile settings; editing a profile does not create missing cloth bindings.
- Mesh Editor can generate experimental cloth guides for compatible parts without guides, using existing bones and an adjustable pin height. Guides support Undo/Redo, drafts and mod output. Reducing skin weights is optional; adding new skeletal bones is unsupported.
- The Parts inspector can select, hide and isolate connected mesh islands, or exclude them from original-mesh output across supported LODs. Output exclusions are reversible and retained in drafts.
- Create New Item supports Move, Rotate, Scale and appearance edits on the template itself, without importing a replacement model. Changes stay with the selected variant.
- Create New Item and Mesh Editor offer per-part experimental translucency with absorption presets, thickness/extinction settings, roughness and metallic controls, and source restoration. Static glow can be retained, although game brightness may differ; incompatible animated/RGB glow combinations are identified before export.
- Create New Item can paint transparency and experimental hard cutouts across a part's texture. The painter includes soft brushes, an overlay, Undo/Redo, source restoration, separate Colour coverage and Surface response masks, Linked fade, PNG import/export, fill, invert and gradients. Masks stay with their variant and are included as item-specific textures in supported output formats.
- Create New Item adds Surface colour and reflections controls, including Match glow colour, independent roughness/metallic edits and a Low-shine preset. Unedited parts retain their source appearance.
- Create New Item and Mesh Editor offer experimental scrolling, pulsing and RGB glow, plus compatible material experiments such as Patterned reveal, Torn cloth, Moving hair textures, Surface detail and roughness, and Glowing band sweep. Mesh Editor also exposes supported dissolve controls. Unsupported material combinations explain why they are unavailable.
- Create New Item offers experimental per-variant options to retain underlying skin/head and hair/beard. Its separate, default-off Character visibility test changes a shared character shader and can affect other materials, including eyes; neither option is simulated by the viewport.
- Hair Tools adds a Static/Physical brush with colour feedback, symmetry, optional selection restriction, Undo/Redo and drafts. Static removes retained cloth influence from painted hair; Physical retains the template's physics.
- Installed overlays can be enabled, disabled and rebuilt for the current game with dependency and ownership checks, while retaining individual recovery history.

### Changed

- Mesh Editor numeric controls share exact typing, focused wheel/arrow adjustment and adjustable increments, including custom steps. Sliders align consistently across physics, transforms, brushes, topology, UVs, rigging, Hair Tools, materials and Vertex Parameters.
- Create New Item and Mesh Editor can save an optional ZIP beside the mod folder and open the completed folder. Create New Item adds editable mod names, clearer Add to existing mod instructions and a separate folder for each new mod; fresh exports refuse existing destinations.
- Mesh Editor packages contain the required game files and manager metadata. CDMW authoring and compatibility history stays locally for later editing and recovery.
- Mod Management is available under Utilities, with a searchable inventory, installed-item preview, file/history inspection, and merge, update and recovery tools. Overlay health and game-build compatibility are shown separately.
- Assets navigation is ordered Browse Archives, Create New Item, Model Library and Item Icons. Window sizes, split panes, preview proportions and resized columns are remembered across restarts and kept within the available screen.
- Create New Item uses one interface and a more compact workspace: viewport transform controls remain accessible, tables use the available height, and Output separates file review, Activity and Destination. Perks, sockets and bonuses share an Experimental Features tab; recipes and loot/rewards retain their experimental labels.
- Startup prepares Create New Item's archive data in the background and opens the interface on demand. Effects indexing starts when the workspace is ready. Preview preparation and repeated texture conversions reuse completed work while retaining texture quality, and long operations show progress and support cancellation.
- The effects library uses clearer names, categories and variant grouping, with improved search, favourites, thumbnails and timing information. Missing timing data is shown as Unknown.
- Hair Tools starts new hairstyles empty and produces smoother drawn cards. Existing saved hairstyles retain their geometry.

### Fixed

- Build Mod uses the revision accepted by Finish Edit Mesh instead of requiring an unnecessary repeat validation. Profile Undo/Redo, large jiggle data, empty lower-LOD parts and case differences in profile assignments no longer prevent supported edits from finishing.
- Create New Item detects custom items already present in loaded game tables and refuses to silently include them in a fresh separate mod. Explicit Add to existing mod remains available.
- Turning Template cloth / physics off removes inherited cloth and jiggle bindings from every output LOD and clears material simulation assignments, preventing template physics from displacing imported parts.
- Imported materials retain unedited colours, textures, transparency, emission and surface maps. Appearance changes target the selected part even when parts share textures or material names; discarding an import restores the template's appearance.
- Painted transparency survives material composition and works with colour-only imports. Painters open before Apply placement without rebuilding unrelated export textures, and source restoration preserves untouched channels.
- Glow, translucency, shader and compatible dye edits remain consistent across Model & Placement, Effects, dye previews and output. Layered template materials no longer fail solely because they lack a simple base-colour map. Glow supports compatible skin materials and preserves more texture detail in preview.
- FBX and other model imports retain normal, roughness, metallic and emissive maps correctly. BC7 colour textures preserve their colour space and alpha, reducing colour noise and avoiding unintended brightness changes.
- Model and Effects previews retain the camera while textures or appearance updates load, frame newly selected models reliably, and keep the grid and gizmos aligned. Template and character visibility remain consistent through rapid switches and cached updates.
- Effect previews improve supported lightning geometry, animation, colour curves, brightness and mesh-surface emission. Missing source geometry is reported instead of replaced with fabricated particles. Surface-dependent effects require a target mesh in game; preview placement does not verify that attachment.
- Effect editing preserves inherited curves, supported field layouts, infinite lifetimes and source references. Unsupported structural edits remain blocked; effect changes and material refreshes retain staged edits and placements.
- Hair Tools preserves skin/cloth records, texture bindings, Include in Mod choices and separate Undo steps through drawing, cutting, grooming and draft recovery. Short locks respond to brushes, close-fitting hair stays near the scalp during motion, and hidden or empty hair scenes no longer crash.
- Hair selection supports current and repeated barber registrations without duplicate choices. Compatibility checks retain the selected hairstyle, and unsupported registrations explain why they cannot be used.
- Cloth preview reduces excessive stretching and artificial launch motion from initial body overlap. Gravity follows the profile's sign, including upward gravity, and missing guides are distinguished from unreadable guide data.
- Archive and model previews preserve complete garments, material ownership and neutral appearance. Browse Archives retains authored clothing colours and layer strengths, including garments without a base-colour texture. Updated PAM/PAMLOD geometry, root-prefixed texture paths, layered materials and supported low-poly models load correctly.
- Item Finder and Create New Item read compressed localization tables, retain valid Unicode names and report unsupported formats with their archive source. Body & Face Finder tolerates malformed comments in shipped wrinkle metadata; facial exports retain case-distinct targets.
- Installed-overlay previews read current mounted geometry and materials, refresh after changes, and load independently of Create New Item. Installation and rebuild checks retain other overlays' table and texture registrations and reject conflicting ownership.
- Placement & Animations validates package names, preserves complete backups when replacing output, and includes only selected operations. Reloads retain pending edits and Undo/Redo; failed preparation can be retried without losing the previous scene.
- Preview loading, cancellation, retries and shutdown handle obsolete work without freezes or late results replacing the current selection. Mesh Editor can use prepared archive textures while Browse Archives is hidden, and application shutdown safely handles outstanding helpers and imports.
- Create New Item and Mod Management keep controls readable and reachable at different font sizes, window sizes and monitor scaling. Text entry, dropdowns, section toggles, status messages and theme feedback behave consistently without duplicate controls or excessive empty space.
- Recolor rejects stale source analysis, Model Library separates catalogue caches correctly, and text search keeps Unicode highlighting and navigation accurate. Game-version labels and compatibility details display correctly.
- Completed translations for the built-in languages across Mesh Editor, material and physics tools, Hair Tools, selectors, status messages and Format Explorer. Open tools update when the language changes.

### Docs

- Updated in-app help for material experiments, Vertex Parameters, cloth profiles and current tool availability.

## [0.11.0-alpha.21] - 2026-09-20

Unpublished local checkpoint. Its jiggle, cloth, translucency, loading and hair
changes shipped in alpha.22 and are included in that release's notes above.

## [0.11.0-alpha.20] - 2026-09-18

### Added

- Experimental jiggle Disable/Restore controls for selected mesh parts, optionally limited by height. In-game verification was still pending at this release.

### Fixed

- Fixed an intermittent startup crash in Browse Archives' More Filters menu.
- Mesh Editor Finish and Cancel no longer access an already closed session. Hair Tools and late replies respect Finish cleanup.
- Current Tool Log shows Mesh Editor progress, failures and final outcomes.

## [0.11.0-alpha.19] - 2026-09-17

### Added

- Vertex Parameters shows individual values and batch ranges, with reversible position, UV, normal and supported skin-weight edits.

### Changed

- Mesh Editor uses compact tool tabs, collapsible headers and movable panels, including multiple floating panels during viewport editing.

### Fixed

- Tool panels, Morph & Refit settings and flyouts remain within the available workspace without covering controls or leaving empty rows.
- Vertex edits and original mesh bounds survive draft recovery. Skin-weight editing remains unavailable when neutral-appearance transforms would make saved positions unsafe.

### Docs

- Updated Mesh Editor help for tool navigation, movable panels and Vertex Parameters.

## [0.11.0-alpha.18] - 2026-09-17

### Added

- Cloth controls can reduce or disable retained influence, pin vertices above a height and fade movement below it across stored LODs. In-game verification was still pending at this release.
- Mesh Editor can hide and restore its Tools and Inspector sidebars independently or together.

### Fixed

- Preview loading, cancellation, cache cleanup and retries no longer lose current packages, retain failed work unnecessarily or leave capture controls waiting. Hidden previews release GPU resources; the reported Blender/NVIDIA driver-reset scenario still required reporter testing.
- Replacement drafts recover original materials, hair transparency and valid saved textures after cache cleanup, and reject malformed state without replacing the last valid edit.
- Normal, UV, position and skin-weight edits survive cloth/mod output, part replacement and draft recovery while preserving untouched LOD data. Unsupported UVs, bone counts and cloth-guide references are rejected before saving.
- Repeated replacements retain the original skin donor. OBJ and glTF/GLB imports preserve material regions and distinct textures, resolve valid material-library paths, and reject invalid geometry or changed external inputs.
- Keep Original Materials accepts geometry-only OBJ files even when their old material references are missing.
- Status details are selectable and copyable; new diagnostics follow all built-in languages.
- Browse Archives resolves material dependencies for Asset Family and export even with Load textures off.
- Overlay installation can recover stale, unmounted sets with backups and reports failures clearly. Game-update checks show progress without repeatedly checking the same directories.
- Create New Item fixes rolled placement views and an Effects preview startup crash.

### Docs

- Updated cloth, replacement, status and sidebar help, including preview and restoration limits.

## [0.11.0-alpha.17] - 2026-09-14

### Added

- Hair Draw offers Freehand, Straight, Arc and Circle strokes, smoothing, arc bend and adjustable Move reach. Hair Tools remains experimental and was not yet verified in game.
- Translations opens existing `.paloc` language mods without a configured game installation, retaining their text and language slot.

### Changed

- Hair Tools provides one Create/Edit setup for Kliff, Damiane and Oongka, with a clean fitting mannequin and explicit experimental guidance.
- Eligible mesh replacements no longer require an extra confirmation button; neutral-appearance replacement retains its experimental warning.

### Fixed

- Hair drawing follows the scalp, keeps roots and texture spacing stable, and retains valid skin records, short guide segments and texture transparency through grooming, Undo/Redo and drafts. Unsupported motion and registrations report a reason.
- Existing hair can be excluded and restored without rewriting its original skin records. Repeated loading and cancelled thumbnail requests no longer strand choices.
- Translations follows mounted archive order, supports current per-language tables and named dialogue keys, refreshes filters and paths, and exports to each table's original location. AI dialogs close safely during active requests.
- The reporter confirmed the bulk texture replacement workflow from alpha.16 resolves [issue #22](https://github.com/Ratty123/CDMW-Full/issues/22).

### Docs

- Updated Hair Tools help for setup, drawing, original-hair editing and experimental limits.

## [0.11.0-alpha.16] - 2026-09-14

### Added

- Body & Face Finder browses bodies, heads, facial details, hair and beards across player, NPC, creature and mount families. Show underwear hides or restores separate underwear parts in preview.
- Textures > Replace supports bulk PNG/DDS replacement, folder reload, batch editing, automatic matching and mod output without opening each image separately.
- Experimental hair authoring for Damiane includes grooming, existing-hair binding, textured cards, character references and motion preview.
- Mesh Editor supports part replacements with manual placement, reversible Include in Mod choices, original/output comparison and complete material/texture companions. Neutral-appearance replacement is explicitly experimental.

### Fixed

- Finder thumbnails load concurrently without cache-publication errors, retain the correct neutral body/head shape and omit unrelated or unresolved models.
- Bulk replacement gives the queue adequate space and reports progress safely. Reporter confirmation for [issue #22](https://github.com/Ratty123/CDMW-Full/issues/22) was pending at this release.
- Hair reference loading can retry failures without accepting obsolete results, and uses matching character references.
- Mesh replacements preserve untouched parts at every LOD; refit drafts retain textures after cache cleanup. Rig matching and weight transfer preserve supported original influences and explain rejected edits.

### Docs

- Updated feature help and translations for Replace, Body & Face Finder and mesh authoring.

## [0.11.0-alpha.15] - 2026-09-11

### Added

- Check mods for game updates compares exports and installed overlays with their recorded game build and original files.
- Merge mods reviews selected packages and combines compatible changes, with conflicts reported before output.
- Installed overlays lists individual installs and can remove one while preserving the remaining items and shared registrations.
- Armour imports can transfer weights across template sections and use a verified matching character body when needed.

### Changed

- Create New Item installs through tracked game overlays. Its seven-step layout is more compact, with clearer identity, model, distribution and output controls.
- Morph & Refit adds clearer asset roles and archive body/armour comparisons with independent Solid/Wire views and camera controls.

### Fixed

- Garment fitting better preserves layers and local shape, reduces sleeve/cuff spikes and underarm clipping, and pushes intersecting clothing outward. Manual adjustment can still be required.
- Archive refit retains separate neutral-appearance mappings through edits, drafts and output. Archive pickers work in detached windows and handle long or Unicode paths.
- Imported materials preserve colour, opacity, normal strength, emission and independent roughness/metallic maps, including shared textures. Unsupported shader behavior is reported; dye assignments are opt-in and reset for a new import.
- Weapon and wearable imports preserve orientation and attachment weights without inheriting unrelated donor influences.
- Overlay removal preserves other mods' registrations and rejects ambiguous ownership. Fresh installs after complete removal use the current game, and archive state refreshes before another item is allocated.
- Plan rebuilding recognizes an existing mod folder correctly. Set price to 1 Copper handles missing prices and embedded perk costs while retaining bonuses.
- Effect previews correct force, particle size and colour ramps. Search, large morph controls and scaled layouts remain responsive and reachable.

### Docs

- Updated fitting, overlay, merge and compatibility guidance. Portable packages include the README, changelog and security policy.

## [0.11.0-alpha.14] - 2026-09-09

### Changed

- Standalone Mesh Replacement entry points were temporarily disabled for release-scope review. Import setup became more compact and defaulted to retaining the target's materials.

### Fixed

- Create New Item fits imported models to the placement grid while preserving direction, size and grip/centre alignment, including broad models such as shields.
- Replacement previews accept alignment updates, and source pickers can use background processing.
- PAM replacement reports a failed required PAMLOD rebuild instead of silently omitting it. Geometry-only replacements can retain target materials when an OBJ has no usable material library.

## [0.11.0-alpha.13] - 2026-09-09

### Changed

- Placement & Animations improves playback and scrubbing responsiveness, reuses unchanged body and armour geometry, and keeps selection and gizmos live during cached drawing.

### Fixed

- Changing animation clips stops previous playback and prepares the new clip in the background while retaining the last usable preview.
- Character previews, Mesh Editor and neutral exports apply the correct facial shape. Ordinary OBJ export retains original coordinates; neutral-appearance export is an explicit choice.
- Mesh edits and OBJ/Blender round trips preserve supported skin data, normals, UVs and lower-LOD bounds. Unresolved or imprecise reconstruction is rejected rather than silently changing the mesh.

## [0.11.0-alpha.12] - 2026-09-08

### Fixed

- Applying translations or exporting language strings no longer constructs unopened tools.
- Temporary-file cleanup respects its time limit, and helper shutdown avoids treating unrelated processes as owned helpers.

## [0.11.0-alpha.11] - 2026-09-08

### Added

- Morph & Refit can select body and armour meshes from the archive catalogue, compare them and bind garments without enabling Free Edit.
- Effects can be combined into reusable recipes with independent placement, visibility and emitter settings. The library supports inherited resources, favourites, variants, thumbnails, playback controls and editable timing, forces and curves.
- Create New Item adds model variants, dye mappings, equipment-bonus presets, socket capacity/costs, enhancement and crafting recipes, multiple shop routes and selected item-use rewards. Gameplay stats and perks remain experimental.
- Placement & Animations brings equipment, linked parts, replacement mappings, shared impact and checks into one workspace with synchronized Before/After playback.
- Mesh Editor is embedded directly in CDMW with a single editor interface. It supports local transforms, sculpting, selection tools, topology, UVs, weights, geometry layers and refit within each format's output limits.
- Replace from Archive lets an archive-backed model use another archive model as a replacement after reviewing the affected files.

### Changed

- Compact Workspace becomes the first-run layout while existing layout choices remain respected. Settings consolidates appearance and general controls and removes unused integration entries.
- Textures combines Edit, Recolor, Upscale and Review & Export around the same assets and edit history.
- Documentation becomes one searchable wiki with an index, topic navigation and history.
- Mesh Editor uses collapsible, themed tool groups and states whether a session supports exact game output, rebuilding or read-only inspection. Unsupported operations explain their limits before editing.
- Model previews display geometry first, then improve materials without resetting the camera. Repeated archive, import and material preparation reuses cached work, and tools open with progress instead of blocking the interface.
- Browse Archives remembers Load textures. HKX actions were temporarily hidden from its menus at this release.

### Fixed

- Archive previews, Mesh Editor and Create New Item preserve layered materials, source colours, dye variants, hair transparency, normal maps, surface response and glow across loading and edits. Missing textures show an explicit limitation while geometry remains usable.
- Imported models retain placement, attachment, tiled textures, alpha and emissive factors. Effects uses the same item materials as Model & Placement, retains the camera and cancels obsolete work promptly.
- Mesh selection and sculpting stay within the intended visible region, preserve normals and commit one reversible edit. Large selections, tool switches and presentation changes no longer corrupt selection or obscure the mesh.
- Validation and output remain tied to the current mesh revision. Unsupported exact-output topology changes are blocked, and stale or failed background work cannot replace a newer edit.
- Placement & Animations loads configured archives in the background and respects clip duration, root motion, attachment relationships and neutral character appearance.
- Item names agree across Browse Archives, Item Finder and Create New Item on current tables and mounted overlays. Newer game-table layouts are accepted.
- PAM/PAMLOD previews and exports retain required geometry, material companions and textures, including long Windows paths. Mesh-only output no longer silently adds unrelated appearance descriptors.
- Overlay allocation avoids occupied archive numbers and stale ownership. Restore and export checks retain recovery information and keep output inside the selected directory.
- Preview startup, retries, texture uploads, hidden windows and shutdown no longer leave frozen controls, stale scenes or stranded helpers. Opening and closing tools during active preparation is handled safely.
- Theme contrast, scaled layouts, panel sizing, text entry and translations work consistently across the supported interface languages.
- Updated dependencies with available security fixes and tightened archive extraction/output path validation.

### Docs

- Updated application, mesh/refit, effects, output and setup guidance to match the available workflows and experimental limits.

## [0.11.0-alpha.10] - 2026-08-28

### Changed

- Layout and theme settings are together under Appearance.
- Create New Item becomes the consistent name for the item-authoring workflow across navigation, handoffs, help and output.

### Fixed

- Exact mesh sessions cannot enter unsupported topology states, and validation enables output only for the revision and destination it checked.
- Mixed refit settings, invalid transform increments and stale control state no longer enable unsafe operations.
- Overlay restore rejects inconsistent ownership, receipts or backup paths before changing files.
- Theme contrast, Compact workspace overflow and preview repainting are corrected. Overlapping helper status updates no longer cause an application-error dialog.

### Docs

- Updated the README and capability guidance to reflect the available tools, Create New Item and archive/effect support.

## [0.11.0-alpha.9] - 2026-08-27

### Added

- Compact Workspace offers a rail-based layout alongside Classic, selected in Settings and applied after restart.
- Create New Item can preview a template on its playable character in Model & Placement and Effects.

### Changed

- Template selection and preview use separate columns, with faster initial geometry and background texture preparation. Search supports combined terms, phrases, OR and exclusions.
- Mesh Editor moves viewport settings into the tool list, leaving more room for Parts, Layers and Action History.

### Fixed

- Compact tools use space consistently, respect font settings and display usable buttons, previews, activity and inspectors at smaller window sizes.
- Mesh Editor adopts the selected theme and opens another mesh after closing the current session.
- Create New Item supports the updated game archives, correct character assembly and equipment attachment routes. A template without a shop price can gain one.
- Imported metals, roughness maps and helmet placement retain their authored appearance and transforms. Character previews and exports use linked neutral-appearance data.
- Material preparation avoids image-read crashes and locked files; remapped archive selections recover during preview loading.
- Corrected Format Explorer editing guidance and localized the compact Archive Browser label.

### Docs

- Corrected the README version badge.

## [0.11.0-alpha.8] - 2026-08-25

### Changed

- Create New Item reuses archive indexes, template previews and compatibility results, reducing repeated work when opening, selecting templates and restoring previews.

### Fixed

- Model imports, complex effect loading and discarded imports no longer block the interface during preparation or cleanup.
- Create New Item and Browse Archives preserve the same material detail. FBX packages can recover referenced textures from their extracted folders and retain authored UVs.

## [0.11.0-alpha.7] - 2026-08-24

### Added

- Create New Item uses a guided seven-step workflow with a resident Effects workspace, effect placement controls and live per-part glow preview.
- Imported faces can be separated into parts through Mesh Editor. Effect compatibility is checked against the actual item prefabs before output.

### Changed

- Model & Placement and Output use wider, more compact layouts. Automatic identifiers are distinguished from manual overrides.
- Mesh Editor opens archive meshes as a focused authoring workspace; Model Library hands imported models to Create New Item.
- Initial geometry appears before textures, and mesh loading reuses preparation work.

### Fixed

- Create New Item preserves imported textures and glow across Model & Placement, Effects, placement application and output. Captured icons match the visible camera.
- Effect brightness, sprite blending and lighting are corrected. Camera orbit, gizmo rotation and scene lighting behave consistently across previews.
- Mesh selection, sculpting and subdivision remain responsive, retain the released result and preserve selected boundaries. Long helper startup no longer causes repeated restart loops.
- Install refresh, template selection and preview cleanup avoid crashes and keep cancellation within the owned workspace.
- Compact layouts, stat editing and output buttons retain usable sizing and feedback. Mesh Editor Close warns about unsaved changes.

## [0.11.0-alpha.6] - 2026-08-21

### Added

- Create New Item provides an end-to-end workflow for cloning a template into a distinct item, with names, icons, stats, prices, enhancement rows, perks, distribution and output review.
- Models can be imported and fitted to a template in a textured viewport, including FBX conversion through a configured Blender installation. Per-part glow, icon capture and placement controls are available.
- Effects can be browsed, positioned and adjusted against the item and character, with trail alignment, approximate particle previews, reach guides and playback controls.
- Add to existing mod combines another item with an existing package. Game overlays place new assets in a separately tracked archive directory and support removal with recovery information.
- Placement & Animations groups a move as one operation, includes linked equipment such as sheaths and packages only selected operations.
- Supported mesh edits can preserve original topology lineage for exact output where the format allows it.

### Changed

- Builder setup and output review use clearer controls for source materials, part setup, glow, placement and the files being replaced or retained.
- Full replacements check required texture companions before output, and builds reject changed inputs or options that no longer describe the reviewed operation.

### Fixed

- Repeated item creation and interrupted work preserve earlier packages, foreign overlays and the current draft. New items receive distinct identities.
- Overlay archive tables and mount data are written correctly, and removal restores the appropriate texture registry. Installation reports archive changes and failures clearly.
- Imports preserve texture orientation, source emission and selected glow parts, align weapons by their grip, and avoid unintended template cloth/collision inheritance.
- Effect placement retains the imported model, textures and chosen position. Supported particles use correct sprites, colour and brightness; approximate or missing inputs are identified.
- Model imports, template reads and plan preparation stay responsive and report failures without closing the application.
- Mesh selection, gizmos, camera settings and textured modes retain their state through edits. Finish cannot report a saved edit after the editor session is lost.
- Mesh decoding preserves supported bone influences, normals and tangents. Archive writing no longer confuses record identity with checksums.

## [0.11.0-alpha.5] - 2026-08-12

### Fixed

- Brush and lasso selection remain responsive on dense meshes, commit the drawn region and retain correct selection/X-Ray behavior.
- Textured previews load and restore reliably, reuse prepared archive materials and report actual texture failures. Skin no longer becomes uniformly shiny or mottled from incorrect layer handling.
- Mesh loading and material preparation avoid repeated work without reducing texture resolution. Editor startup shows a settled layout, and interaction logging no longer stalls gestures.

## [0.11.0-alpha.4] - 2026-08-11

### Added

- Mesh editing adds persistent geometry layers, a selection clipboard and separate vertex, edge and face selection with configurable highlight colours.
- Morph & Refit adds per-garment settings for cloth and rigid parts. Preview Settings adds wireframe and vertex-marker colours.

### Changed

- Mesh sessions open in Orbit, with selection kept separate from whole-part controls. Selection strokes form one Undo operation, and subdivision respects the selected region and mesh-size limits.
- Workspace navigation is grouped by type of work, and dense garment binding is faster.

### Fixed

- Editor tools and textured previews open correctly, preview modes retain their intended overlays, and long selections survive delayed updates.
- Large imports remain responsive, image preparation releases source files, and exact supported OBJ round trips preserve skin records.
- Browse Archives shows its full extension list on first use and reports refused background work in the log.

### Docs

- Updated workspace descriptions and architecture diagrams.

## [0.11.0-alpha.3] - 2026-08-03

### Added

- The interface can switch among 14 built-in languages without restarting.
- Translations adds AI-assisted translation with provider configuration, encrypted API-key storage, response checks, cancellable batches and incremental application of completed results.
- Item Finder shows descriptions, stats and equipment slots. Browse Archives can play sounds embedded in Wwise banks and export folders from the file-list menu.
- Prefab Inspector supports duplicating and removing supported collection objects, ordinary field edits and Undo. Ambiguous or unsupported structures remain restricted.
- Mesh editing adds brush, rectangle and lasso selection, configurable viewport colours/grid, and rebindable camera gestures.

### Changed

- Mesh Editor and Morph & Refit use more compact, guided controls with clearer selection scope and tool settings.
- Placement & Animations becomes a top-level workspace, with cached character/socket preparation and clearer controls and help.
- Archive browsing, dependency preparation and model loading reuse completed work. Translation loading runs in the background.
- Preview-cache controls describe their actual effect; inactive settings are disabled. API keys are not saved if encryption fails.

### Fixed

- Mesh transforms, sculpting, morphs and selection commit the geometry shown in preview, preserve Undo/Redo and reject obsolete results. A refused edit no longer disables the rest of the session.
- Finish reliably returns to placement, and preview modes, grid, gizmos and material loading remain stable through tool changes, resizing and reopening. Placeholder geometry no longer flashes during startup.
- Layered materials retain their own textures, colours, skin response and metal appearance. FBX exports retain the rig and correct scale.
- Item indexing includes previously missed tables and references; clearing filters removes hidden constraints. Associated Assets follows correct file relationships, including audio dependencies.
- Interface language changes update open and detached tools without corrupting identifiers or freezing the application. Theme changes, monitor moves and late callbacks no longer access destroyed controls.
- Prefab parsing and path edits reject ambiguous or invalid output, preserve untouched transforms and provide clearer review and recovery guidance.
- Mesh swaps retain cloth companions, report missing targets and keep scope choices readable. Preview cache clearing and disabling reclaim the intended files.
- Closing during active work completes cleanup without leaving the application running invisibly.

### Docs

- Corrected tool availability, editing guidance, help navigation and third-party notices.

## [0.11.0-alpha.2] - 2026-07-28

### Added

- Prefab Inspector shows declared fields, numeric values, resource paths, placements, companion files and usage references. Supported edits include length-changing paths, per-row Undo and a review before output; partially decoded files expose only supported operations.
- Placement & Animations adds a unified Move a weapon workflow, carry-position changes, linked animation swaps, character/weapon previews and optional borrowed animations with explicit proportion warnings.
- Rig inspection includes Driven bones and runtime Rig behaviour panels. The `.papr` data is treated as authoring data, not proof that changing it affects game physics.
- Added supported animation and localization writing, constraint-rig decoding, and projectile-description decoding. Projectile simulation data remains undecoded.

### Changed

- Placement controls use readable names, compact groups and contextual help, with background rig preparation and cached character data.
- Format support descriptions distinguish decoded, editable and unresolved data.

### Fixed

- Prefab edits validate their output, preserve untouched rotations and refuse unsafe rewrites. Incomplete decoding is explained instead of presented as fully understood data.
- Weapon moves and animation swaps retain character/hand identity, report partial failures accurately and do not continue after a failed prerequisite.
- Character previews include previously missing equipment and avoid repeated rig work. Sculpting no longer applies an extra release stroke or selects noneditable geometry.
- Model previews retain editor state through package changes, load textures correctly and avoid startup crashes or blank preparation dialogs.
- Tool shutdown and cancelled preparation avoid late updates and crashes.

### Docs

- Renamed the repository to CDMW-Full and revised format/editing guidance to state known limits, including the lack of in-game verification for edited prefabs at this release.

## [0.11.0-alpha.1] - 2026-07-27

### Added

- Item Finder is available in Full, with catalogue warm-up, icons and handoff to Browse Archives.
- Structured material/runtime XML editing adds sortable fields, graph connections and source views.
- Mesh editing adds a tool rail, per-part colours, configurable overlays, connectivity checks, body-region morph sliders and garment refit.
- Icon Creator adds region selection; archive preview adds PAT support and improved edge/texture smoothing.

### Changed

- Archive tools share a background archive service and resident previews, reducing repeated index, decode and texture work.
- CDMW Lite moves to its own repository. Full retains the shared archive-decoding behavior.
- Archive columns size to content, item-name evidence is combined into one column, and companion preview parts become opt-in.
- Application shutdown is coordinated in the background. The portable package includes its image-processing dependency and omits unused helper components.

### Fixed

- Mesh controls, tool activation, selection, placement and preview settings remain synchronized through edits, saves, resizing and reopened sessions.
- Layered materials retain correct colour, dye, glow, normal and surface-map ownership. Texture compilation and cache failures are reported instead of accepted as successful textured output.
- OBJ output retains texture bindings; mesh decoding preserves supported skin records and correct part identity.
- Preview startup avoids flashing helper windows, and packaged first-run archive prompts behave correctly. Helpers are cleaned up after shutdown or a previous crash.
- Profile import rejects files without profile data, and pending appearance updates no longer discard other settings changes.
- Item Finder classification and saved filters follow the supported category rules.

### Docs

- Updated workspace, settings, mesh, archive and output guidance for the reorganized application.

## [0.10.0-alpha.2] - 2026-06-06

### Added

- Desert Dawn, High Contrast and OLED Black themes, with matching icons and readable text, selections and borders.

### Changed

- Mesh previews reuse archive material settings more consistently, and live edits update the changed geometry with less repeated work.

### Fixed

- Move and edit strokes no longer freeze or corrupt previews when coordinates use exponent notation.
- Lighting and texture setting changes refresh the preview. Skin/head materials retain their own texture ownership instead of inheriting unrelated layers.

## [0.10.0-alpha.1] - 2026-06-05

### Added

- Grouped Dashboard, Assets, Textures, Research and Settings navigation, plus detachable tools with remembered window positions.
- A dedicated Mesh Editor workspace for supported original-mesh edits, replacements, import previews and archive swaps, with placement, part mapping and output review.
- Model Library for local and catalogue models, companion textures, previews and import handoff. Icon Creator adds source libraries, favourites, tags, template-based DDS output and model-preview capture.
- Texture workflow profiles and ordered rules, recolour variants, package conversion/repair, and source-mix/character dependency package builders.
- Material controls for source/target appearance, roughness, metallic response, opacity and glow, with explicit support checks and package diagnostics.
- Broader archive relationships, structured previews, material/customization sidecars, skeleton/physics inspection and supported HKX import/export.
- Selected archive patch workflows with explicit confirmation, preflight checks, backups and restore support.

### Changed

- Large archive scans, texture conversion and preview preparation use bundled helpers and reusable caches to reduce repeated work and interface stalls.
- Mesh replacement becomes a persistent editing workspace with shared model previews, material context and final-package checks.
- Replace Assistant is renamed Texture Replacer. Settings and help expand to cover the grouped workspaces, preview controls, cache health and package conversion.

### Docs

- Updated user guides, dependency notices and format-support documentation for the expanded archive, model, texture and package workflows.

## [0.9.0-beta.3] - 2026-05-02

### Added

- Broader item-name and alias search, related-file discovery and structured inspectors for supported prefab, level, road, navigation, skeleton and table formats.
- Readable value summaries above XML/text previews and improved physics metadata inspection.

### Changed

- Search ranks direct matches first while keeping extension and other filters authoritative. Technical texture maps remain listed without being mistaken for base colour.
- Removed the unsuccessful experimental layer-composite preview. WEM replacement is described as best-effort, not a complete Wwise rebuild.

### Fixed

- Related-file views retain missing sidecar and support-map references, and expanded searches no longer leak unrelated extensions.
- Archive patching validates checksums, target records, package paths and compression before writing, with improved failure recovery.

### Docs

- Clarified the beta's limits around repacking, audio rebuilding and mod-manager workflows.

## [0.9.0-beta.2] - 2026-04-30

### Added

- Shared relationship discovery across meshes, materials, appearances, textures, skeletons and physics, including visible unresolved references.
- Character/body swap planning can change body/head references while retaining target hair, armour, skeleton and physics by default.
- Determinate progress for selected and filtered archive exports.

### Changed

- Swap planning prefers exact relationships and archive paths. Texture suggestions prioritize exact matches and distinguish body, hand and technical-map roles.
- Select Graph Textures selects resolved DDS files only; sidecars, skeletons, physics and full appearance replacement remain explicit manual choices.

### Fixed

- Choosing swap sources on large archives stays responsive. Same-named textures in different folders remain distinct, and narrow preview layouts avoid overlap.

### Docs

- Added clearer swap-scope and character-plan guidance.

## [0.9.0-beta.1] - 2026-04-30

### Added

- Material-sidecar editing for supported colour, numeric and texture-path values, with approximate preview and package output.
- Mesh Import Setup and Replacement Alignment provide preflight, original/replacement previews, transforms, part mapping, texture review and a test build before output.
- Supported static mesh replacement, archive-to-archive swaps and OBJ/DAE/glTF/GLB scene import, including required material context.
- Shared package finalization with manager profiles, reviewed metadata and optional ZIP output.
- Archive item-name search, floating preview settings, performance controls, progress reporting and local crash diagnostics.
- Built-in Spanish and German translations, custom language import/export and additional themes.

### Changed

- Renamed Crimson Forge Toolkit to Crimson Desert Mod Workbench.
- Archive scanning, previews and package checks do more work in the background. Supported nested game archive layouts are detected.
- Preview guidance distinguishes approximate support-map inspection from final in-game rendering.

### Fixed

- Closing or cancelling archive work waits for active workers safely. Crash reports survive relaunch when appropriate.
- Final package previews resolve generated, copied and original textures correctly, and mesh packages use suitable manager layouts.
- Loose preview toggles and narrow referenced-file panes remain usable.

### Docs

- Updated mesh alignment, material, sidecar and package-preview guidance.

## [0.7.0-beta.4] - 2026-04-21

### Added

- Referenced Files shows supported model companions with direct open, selected export and export-all actions.
- Added structured summaries for mesh metadata, animation and effects, with broader skeleton companion discovery.

### Changed

- Mesh import/export can include optional material sidecars and DDS files. Loose package metadata is simpler and consistent.

### Fixed

- Corrected supported PAC texture orientation and preserved texture roles from sidecars in preview and related-file lists.

## [0.7.0-beta.2] - 2026-04-20

### Added

- Mesh loose export asks for title, version, author, description and encryption-marker choice before writing.

### Changed

- Mesh package metadata is generated from the confirmed export values.

### Fixed

- The actual OBJ export path now uses the metadata prompt. Referenced textures retain their exact base, normal, material, height and mask roles.

## [0.7.0-beta.1] - 2026-04-20

### Added

- Supported archive patching, per-entry backups, restore and mod-ready loose export.
- Interactive 3D previews for recovered mesh geometry, with camera controls, textures and explicit incomplete-geometry messages.
- OBJ/FBX export and OBJ import/preview, supported paired-LOD handling and matching skeleton data for character export.
- Referenced-texture inspection and replacement, audio/video playback, and structured summaries for supported soundbank, skeleton, physics and material files.
- Flat and tree archive views with incremental loading.

### Changed

- Preview, import, export and restore actions are accessible beside the selected asset. Long filtering and preparation operations provide progress and cancellation.
- Texture lookup distinguishes visible colour from support maps, and portable packaging validates bundled runtime assets more thoroughly.

### Fixed

- Restored extension lists, DDS previews and material-text previews. Supported geometry recovery retains more submeshes and companions and reports failures clearly.
- Corrected missing or misoriented model textures, Texture Editor grid initialization and Windows portable-runtime extraction failures.
- Audio decoding no longer opens a console window; interrupted patch workflows expose restore and recovery more clearly.

### Docs

- Updated archive editing/preview guidance, format coverage and third-party notices.

## [0.6.5] - 2026-04-18

### Added

- Persistent app, list and log font settings, density controls and optional log emphasis.
- Research adds in-place archive texture preview and richer DDS metadata. Texture Editor adds grid colour and opacity controls.
- Texture Workflow adds named profiles, ordered rules, matched-file review and per-file assignments, with starter profiles for common colour and technical maps.
- Searchable in-app documentation with topic navigation.

### Changed

- Workflow policy is edited through visual profile/rule controls. Colour textures remain enabled by default; technical-map starters prioritize preservation.
- Texture handoffs decide staging and root-clearing behavior when handed off, and replacement matching uses stronger path evidence with explicit ambiguous choices.
- Layouts, headers and preview panels use space more consistently at smaller sizes.

### Fixed

- Replacement import, matching, packaging and review avoid freezes and incorrect preview metadata. Classification clearly separates inferred roles from local approvals.
- Corrected editor guides, masks, brush presets, icons and metadata sizing, along with font controls and DDS surface estimates.
- Rapid archive browsing avoids repeated heavy preview work. Direct upscaling validates output and retries smaller tiles after supported failures instead of silently accepting flat output.

### Docs

- Updated workflow/profile help, troubleshooting and screenshots.

## [0.6.0] - 2026-04-16

The full release brings together the layered texture-editing features introduced
through the 0.6.0 beta cycle.

### Changed

- Texture editing, replacement, preview and research workflows receive final layout and responsiveness improvements.
- Updated branding and portable configuration names while retaining migration of legacy settings.
- Workflow handoffs stage editor output separately and decide root clearing at handoff time.

### Fixed

- Selection extraction preserves soft edges and holes. Layer removal cleans up masks/adjustments, and guides, rulers and atlas controls behave consistently.
- Replacement matching is explicit, shows indexing progress and preserves its queue. Compare retains image proportions and avoids fit-mode flicker.
- Classification review distinguishes local approvals from inferred roles and offers a direct local-save action.
- Corrected the portable executable's Pillow extraction failure.

### Docs

- Updated release and in-app guidance for the completed editor and workflow changes.

## [0.6.0-beta.4] - 2026-04-16

### Added

- On-canvas transforms, richer masks and selections, packed-channel tools, image-stamp brushes, symmetry painting and editable quick masks.
- Crop, trim, canvas/image resize and atlas region/grid export, with channel copy/paste/swap.

### Changed

- Large editing sessions use lighter refresh and history work. Research and Text Search avoid unnecessary full result updates.

### Fixed

- Corrected masked extraction, merge-down, selection/mask conversion, floating selections and project persistence.
- Improved unusual DDS previews, cancellation and shutdown. Unfocused wheel scrolling no longer accidentally changes controls.

## [0.6.0-beta.3] - 2026-04-15

### Added

- Expanded multi-document, layered editing with floating selections, masks, adjustments and channel/alpha controls.
- Broader paint and retouch tools, brush presets and saved custom settings.

### Changed

- A canvas-focused layout adds contextual settings, shortcuts and clearer status, with improved copy/paste, movement and selection refinement.

### Fixed

- Improved DDS fallback, archive-load responsiveness, preview cancellation, zoom anchoring and project save/load.

## [0.6.0-beta.1] - 2026-04-13

### Added

- Replace Assistant imports edited PNG/DDS files, matches originals, optionally upscales them and builds a mod folder with post-build comparison.
- Texture Editor supports layered, multi-document projects, painting and retouching, selections, masks, adjustments, recolour and export to replacement or batch workflows.
- Source-aware Edited/Original/Split and channel previews, guides, brush presets, custom shortcuts and channel locks support detailed texture work.
- Optional local crash-detail capture is available in Settings and diagnostic bundles.

### Changed

- Workflow is renamed Texture Workflow to distinguish the batch pipeline. Package output uses a child folder named after the mod.
- Editor controls use a compact tool rail and contextual panels. Document loading, saving and export run in the background.

### Fixed

- Replacement matching, model discovery, stale preview handling and package markers use the selected settings and report progress.
- Editor Undo/Redo and project files preserve floating selections, layers, masks and in-progress content. Copy, paste, cut and transform respect the selected region.
- Paint and retouch tools honor channel locks, visible-layer sampling and fine brush sizes. Zoom, pan and source metadata remain consistent across handoffs.
- Portable builds include the editor's dependencies. Archive startup avoids rebuilding heavy hidden views, and DDS preview supports additional luminance formats with cancellable fallback.

### Docs

- Updated editor, channel, brush and workflow guidance.

## [0.5.5] - 2026-04-12

### Added

- Local texture-classification approvals can be saved once and reused. Classification Review provides previews, filters and bulk actions.
- Upscale preflight identifies unclassified textures and can open a focused review. Research references can open the exact source in Text Search.

### Changed

- Upscaling uses direct Real-ESRGAN NCNN or external chaiNNer; the alternate Python backend is removed.

### Fixed

- Classification prompts resume correctly after review, and approvals apply to both archive and extracted paths. Technical-map and texture-family detection is more conservative.
- Research, Text Search and preview work cancel promptly and avoid repeated scans or image decoding.
- Expert overrides and explicit rules are applied consistently, invalid chaiNNer staging references fail early, and full-frame upscaling falls back to smaller tiles only after failure.

### Docs

- Updated classification and upscale-backend guidance.

## [0.5.0] - 2026-04-12

### Added

- Automatic Source Match reconstruction modes for direct Real-ESRGAN NCNN workflows.
- A high-precision path for eligible scalar technical textures, advanced NCNN arguments and an explicit unsafe override for generic processing of technical maps.

### Changed

- One per-texture plan governs preview, preflight, backend use, rebuild and review, including processing path, alpha policy and preservation reasons.
- Run Summary replaces Safe Wizard; editable workflow controls remain in the main panel.

### Fixed

- Technical textures no longer silently enter the visible-colour path. High-precision intermediates are validated, and invalid inputs preserve the original DDS.
- Rebuild respects manual format choices, avoids unintended colour-space flags and applies Source Match to eligible colour-like textures.
- Compare and archive previews load more responsively, retain images correctly and cancel during shutdown. Cache identity includes the converter used.
- Preserve-only runs skip unnecessary backend work, tile retry handles full-frame attempts, and texture-family classification avoids misleading name matches.

### Docs

- Updated processing-policy, Source Match, high-precision and override guidance.

## [0.4.1] - 2026-04-11

### Changed

- Setup and model-catalogue actions open official download/source pages in the browser.
- Research computes and reuses a shared archive snapshot for grouping, classification and analysis.

### Fixed

- Rapid DDS browsing avoids conflicting preview writes and repeated decoding. Long scans and reference searches cancel during shutdown.
- Technical DDS preservation, alpha-bearing normal maps, colour variants and tile retries follow the selected policy correctly.
- Research references focus the correct archive file, refresh progress is consistent and failed analysis clears pending navigation.

## [0.4.0] - 2026-04-11

### Added

- Research provides texture classification, grouping, references, related-set extraction, mip analysis, normal validation and usage information.
- Direct Real-ESRGAN NCNN upscaling, model setup/catalogue, optional colour correction and guided setup.
- Compare adds shared preview sizing, wheel zoom, pan and direct access to mip details. Logs gain clearer highlighting.
- Archive browsing adds exclusions and a base-colour role filter.

### Changed

- Preview Policy shows per-texture actions before a run. Technical maps are identified conservatively and preserved unchanged when excluded from processing.
- Workflow exposes backend and texture-policy controls separately, with clearer preflight and output guidance.
- Research, Compare and other dense layouts use space more effectively and handle display scaling better.

### Fixed

- Corrected workspace-folder creation, profile/diagnostic export and supported legacy float/vector DDS handling.
- Runs that preserve every texture skip unused backend setup and stale intermediate files.
- Related-set extraction explains missing analysis and destinations, Compare retains correct fit/zoom proportions, and duplicate analysis warnings are removed.

### Docs

- Updated workflow, texture-policy, Research, Compare and troubleshooting help.

## [0.3.0] - 2026-04-08

### Added

- Global Settings for appearance, startup, layout memory and cleanup confirmations.

### Changed

- Faster archive parsing, refresh and cached browser preparation.
- Theme selection moves into Settings, and the experimental model viewer is removed from the live application at this release.

### Docs

- Reorganized the README for easier navigation.

## [0.2.1] - 2026-04-08

### Changed

- Portable Windows executable filenames include the version.

## [0.2.0] - 2026-04-08

### Added

- Broader archive-root detection for custom and non-Steam installations, with `CRIMSON_TEXTURE_FORGE_PACKAGE_ROOT` and `CRIMSON_DESERT_PACKAGE_ROOT` overrides.
- Read-only Text Search for archives and loose files, including supported encrypted XML, highlighted results and export with folder structure preserved.
- Text previews add syntax colours, line numbers, local Find, wrapping and font controls.

### Changed

- Search uses a larger preview layout with filenames and full paths clearly separated. Smaller windows use available space more effectively.

### Fixed

- Text preview font changes update the content and line-number gutter together.

## [0.1.0] - 2026-04-07

### Added

- Initial public release with read-only archive browsing, selective DDS extraction and reusable archive caches.
- Loose DDS scanning, optional PNG conversion and chaiNNer processing, configurable DDS rebuilding and side-by-side comparison.
- Profile import/export, diagnostic bundles and built-in help.

### Changed

- Configuration is stored beside the executable for portable use.

### Docs

- Added setup, dependency, credit and limitation guidance.
