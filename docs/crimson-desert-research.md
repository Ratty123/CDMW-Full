# Crimson Desert Research Reference

**Reviewed:** 20 October 2026

**Research baseline:** [CDMW Full `e22f3b1a`][baseline], labelled `0.11.0-alpha.24`

**Scope:** Recorded CDMW research into game resources, authoring, rendering,
mod composition and runtime integration.

This reference brings together the conclusions behind CDMW's tools: what the
formats contain, how resources connect, which operations are implemented, where
the evidence stops, and which questions remain open. It is intended for mod
authors, tool developers and contributors who need more than a feature list.

The baseline is a public CDMW Full source snapshot. Capabilities in other
revisions and released executables can differ. Source links are pinned to that
baseline so that the implementation being discussed remains inspectable.
Consult the installed version's release notes for availability.

“Complete” here means a consolidated account of the recorded research areas,
including unsuccessful approaches and unknowns. It does not mean the entire
engine has been decoded. Historical measurements describe their original sample;
they are not fresh verification of every asset in the current game.

## Contents

1. [Reading the status and evidence](#1-reading-the-status-and-evidence)
2. [Research overview](#2-research-overview)
3. [Archives, resource identity and dependencies](#3-archives-resource-identity-and-dependencies)
4. [Textures and materials](#4-textures-and-materials)
5. [Meshes, skeletons and character appearance](#5-meshes-skeletons-and-character-appearance)
6. [Cloth, jiggle and collision physics](#6-cloth-jiggle-and-collision-physics)
7. [Animation, placement and rig behaviour](#7-animation-placement-and-rig-behaviour)
8. [Prefabs and reflection containers](#8-prefabs-and-reflection-containers)
9. [Game tables, localisation and item creation](#9-game-tables-localisation-and-item-creation)
10. [Effects and particle rendering](#10-effects-and-particle-rendering)
11. [World, projectiles, audio and other resources](#11-world-projectiles-audio-and-other-resources)
12. [Independent packages and mod composition](#12-independent-packages-and-mod-composition)
13. [Virtual loading, native resources and saves](#13-virtual-loading-native-resources-and-saves)
14. [Rendering, performance and validation](#14-rendering-performance-and-validation)
15. [Conclusions and unresolved work](#15-conclusions-and-unresolved-work)
16. [Reproducing and extending the research](#16-reproducing-and-extending-the-research)
17. [Format inventory](#17-format-inventory)

## 1. Reading the status and evidence

Implementation status and evidence are separate. A byte-exact writer can still
produce an edited resource whose gameplay consequences have not been tested.
A convincing screenshot can still conceal an incorrect dependency or export.

| Status used in this reference | Meaning |
| --- | --- |
| Implemented | An owning reader, writer or workflow exists for the stated subset. Its source and restrictions are identified. |
| Constrained | Selected fields, layouts or operations are supported; the surrounding format is not unrestricted. |
| Experimental | A workflow is available with material compatibility or game-validation questions still open. |
| Research only | A layout, consumer or possible route has been investigated without establishing an end-to-end supported workflow. |
| Unresolved | The required semantics, implementation or evidence is missing. |
| Superseded | A dated finding or plan has an identified replacement. Retained as history, with the current conclusion or owner identified. |

| Evidence | What it establishes | What it leaves open |
| --- | --- | --- |
| Source and owned-fixture tests | Implemented rules and behaviour on the tested inputs | Acceptance of arbitrary game assets |
| Read-only asset inspection | The observed bytes, declarations and references in a particular corpus/build | Runtime activation or generality across updates |
| Byte-exact round trip | An unedited parse/rebuild preserves the tested input | Correctness of an intentional edit in the engine |
| Executable or shader analysis | The inspected consumer's calculations, fields or dispatch path | Whether that path is active in a particular scene |
| Headless or offscreen rendering | The tested renderer produced measurable output | Normal-window usability, packaged behaviour or game appearance |
| Packaged validation | The built distribution contains and runs the checked components | Gameplay correctness |
| Controlled game observation | The stated operation worked under the recorded conditions | Other equipment, versions, save histories or mod combinations |
| External report | A contributor's observation or proposed explanation | Independent local reproduction |

There is no general “fully supported” percentage. The capability inventory uses
`full`, `partial`, `surface` and `none` for decoding, and `full`, `constrained`
and `none` for writing. These are maintained catalogue labels, not guarantees
that every operation or every asset is supported. In particular, a text format
can be writable without a semantic validator for its contents.

## 2. Research overview

| Area | Established conclusion | Current boundary |
| --- | --- | --- |
| Archives | Indexes, payload ranges, known compression and filename-derived encryption can be decoded. Mounted resources have an explicit priority order. | Unknown encryption/compression and unsupported partial layouts remain refused. |
| Textures | Supported DDS resources can be reconstructed, decoded, edited and registered. Material parameters are stronger evidence than filename suffixes. | A valid DDS is not proof that a particular game material accepts a changed layout. |
| Meshes | Proven PAC/PAM/PAMLOD layouts support inspection and bounded authoring; static PAT geometry has a read-only route. | Export depends on format, LOD, source mapping and the specific operation. |
| Skeletons | Every shipped PAB decodes and writes back byte for byte; hierarchy and bind transforms support bone resolution, skinning and clip playback. | Child bones can be appended, untested in game; shipped bones cannot be renamed, removed or reordered. |
| Physics | Several render-cloth, jiggle and collision consumers have been traced and reproduced as bounded reference stages. | Preview motion, resource activation and game physics compatibility remain distinct. |
| Animation | PAA tracks, supported clocks, bind-relative motion and lossless encoding are implemented. Action charts read to the last byte, with typed combat fields, structural edits and a decoded branch graph checked offline on the shipped charts. | What combat values and branch conditions mean, arbitrary timing profiles and game acceptance of edited clips and charts remain incomplete. |
| Prefabs | Reflection metadata and a supported structural heap grammar enable safe reference and placement edits. Render/simulation presets, UI animation states, save presets and convex collision geometry walk completely with the effect grammar. | Ambiguous or incomplete walks restrict editing; the effect-grammar formats other than presets have no writer. |
| Game data | Known table directories, typed item, string, shop, group, recipe and reward subsets for new-item composition, and a closed serializer-derived schema that decodes 140 of 142 table families. | 13 rows behind virtualized readers and one 10-row table stay undecoded; field units and gameplay effects are unverified. |
| Effects | PAE/PAEM reflection, keyed inheritance and constrained authoring are implemented; DXIL-aligned Fresnel, distortion, HDR additive/alpha composite, scene refraction, B-spline ribbons, GPU mesh particles, 3D DDS vector fields, baked spline tracks, sub-emitter links and multi-light smoke scattering are reproduced offscreen (10.4). | Exact runtime target binding, animated character surfaces, per-material uber-shader permutations beyond `c424fdfd_ps`/`a9338bec_ps`, and complete game appearance comparison remain open. |
| Packages | Independent packages retain identities, owned resources, explicit requirements and recoverable lifecycle changes. | Typed adapters cover selected domains, not every mod category. |
| Virtual loading | A guarded launch route has narrow recorded game evidence; native registration has also been investigated. | General redirection, additive native registration and save compatibility cannot be inferred from those results. |
| Live preview | Runtime disabled. The repository retains `schemas/live_link_v1.json` and `tests/fixtures/live_link_v1/cases.json` for offline checks. | Restore runtime integration and verify in game. |

## 3. Archives, resource identity and dependencies

### 3.1 Storage and mount order

**30 October 2026 patch-day review:** game `1.0.0.3392`, Steam build `26308950`,
including `dlc/dlc_01`. Source baseline `83acd2dc` plus the compact-format changes
in this revision. The installed indexes now use backward varuint name references,
a trailing extension dictionary selected by the flags' high byte, and sparse PAZ
IDs. Legacy readers treated extension bits as encryption and assumed contiguous
PAZ IDs; those assumptions are corrected in the Python and native readers.
The new PAPGT has a four-byte header and 64 opaque trailing bytes. Its directory
list is readable, and the game authenticates the file: on 31 October a headless launch
of game 2.04.02 (executable `fec07be1`) through CDMW's virtual runtime served a list
that differed only by one added private group, with the shipped header and trailer kept.
The game logged the mount list as corrupted and its resource loader as uninitialized,
and opened no archive index at all. No hash of the body matches the trailer; both shipped trailers
end in a byte at most `0x10`, consistent with an Ed25519 signature, which is unproven.
Adding archive groups (overlays, CDMW's private view) therefore cannot work on this
build. DMM's runtime instead serves individual files inside the game's package resource
loader. Served that way in a second headless launch, CDMW's composition of five new
swords (ItemInfo, StoreInfo, ItemGroupInfo, StringInfo, MultiChangeInfo, the part-prefab
table and the item names) passed all twelve data-loading stages with no error beyond those
an unmodified launch logs. A third launch added CDMW's runtime serving a rewritten
`meta/0.pathc` with the swords' texture registrations, mount list untouched, and loaded
just as cleanly: the texture registry is not authenticated. A research probe that wrapped
the package worker's exists and load slots (found by RTTI, calls forwarded unchanged)
recorded the game asking it about 1,010 paths in no base or DLC index (optional normal
maps, absent XML) among 37,440 exists queries, so the worker is consulted for paths the
index does not hold and per-path serving can add new files. That was confirmed in game
on 31 October with the user playing: DmmRuntime served the composition, including the
DLC's StoreInfo and ItemGroupInfo layers that replace the camp shop and the swords'
groups, and CDMW's runtime served the texture registry. The five swords appeared in
Tranan's camp equipment shop with names and prices, and a bought one showed its model
when equipped. The game requested each sword's new `.pac`, `.pac_xml` and 40 textures,
paths in no archive index, and DMM served them all. The game also looked for a mesh-physics
file per new model (`character/bin__/meshphysics/.../<stem>.hkx`) and logged it as missing:
the swords used imported models, for which CDMW then wrote none. Plans now copy the
template's collision shape under the new stem ([6.5](#65-havok-hkx)); what the missing
file affected (dropped-item physics, for example) was not tested, and the copy has not
been checked in game.
The other data errors matched unmodified launches. The DMM app was not running; only its
runtime and a temporarily extended manifest were used.

The read-only audit decoded all **2,089,061 indexed entries**, including **307,263
DLC entries**, to their declared sizes. No unsupported encryption type or
`PartialRaw` result occurred. All 1,155 PALOC payloads parsed. One text heuristic
warning was a valid UTF-8 Korean test string, not undecrypted data. This is payload
decoding evidence, not complete semantic validation of every format. The decoder
SHA-256 was `127a24b5020776f246e7f2363b1a73fbdd94b51f070cbcaf739db77894896389`.

**31 October 2026 Archive Browser format review:** game `1.0.0.3446`, Steam build
`26329202`, 73 indexes and 2,095,396 entries (307k in `dlc_01`) across 99
extensions. Thirteen extensions were absent from the capability manifest and are now
registered, and the stored inventory is recounted from this installation. Gameplay
tables no longer ship as `.pabgb`/`.pabgh`: 279 `binarystaticinfo__` header/body
pairs replace them, 212 resolving as name-before-key row directories and 67 as
empty-table markers. Text ships as 1,155 per-domain PALOC containers. A sampled
header survey found no PAR-family, DDS, HKX or BNK version present only in DLC.
The Python reader had rejected 1,031 encrypted entries in 18 formats (`.save`,
`.uibinary`, `.pars`, `.tga`, DLC metadata and others) because its content check did
not recognise them. Each LZ4 entry among them expands to exactly its declared size
after filename-key decryption, so the earlier manifest claim of an unknown key was
wrong; all 119,467 encrypted entries now read in Python as they do natively. Preview
builder sweeps over every extension, plus every PALOC, PAB and staticinfo file, found
no remaining failure beyond a 16-byte `XAR ` PAT stub and 31 DLC proxy-LOD PAMs that
declare no submeshes. Small `leveldata/hda` PAMs fail only the Python fallback
geometry check; the native preview renders them. This is read-only source and
headless evidence; visible app and game behaviour were not checked.

**1 November 2026 DLC layering audit** (game `1.0.0.3446` index, read-only): the DLC
ships its own copy of **13,500 base paths** (6,192 DDS, 1,418 `.palevel`, 1,403 PAM,
1,371 `.pami`, 1,191 `.levelinfo`, 578 `.pampg`, 395 XML, 327 PAA, 282 HKX, 163
`.paa_metabin`, 148 `.binarygimmick`, 16 prefabs, 7 PAMLOD, 4 MP4, 3 `.meshinfo`, 2
`.pac_xml`; no PAC). Every pair sits in the same numbered folder (`0015` and
`dlc/dlc_01/0015`) and the copies differ (25 of 25 sampled PAMs, 19 of 25 DDS). Both
PAPGT files list the same folder order, so their ranks tie; the base list also names
0036-0040 with a low flag byte of 1, which exist only under `dlc/`. CDMW's lookups had
used three disagreeing tie-breaks (PAPGT rank kept base for all 13,500, load priority
picked DLC for 1,532 by PAZ index, first-candidate lookups always base). They now agree
that the DLC copy wins, in Python, the native index and the .NET worker. That the game
loads the DLC copy is inferred from the DLC's table layers replacing base rows; it is not
observed in game. The DLC also added `dlc_01.admeta` (u32 length, `dlc_01`, u32 1),
`base`/`dlc_01.contentgroupkeymap` (a u32 count and that many u32 keys: base 999000,
998003, 0, 8, 10, 11; DLC 1001, 1002, 1003, 1005, 1006, 998002) and a DLC
`gimmickchartcacheddata` whose first u32 is a record count (base 14,210, DLC 1,503), not
a magic. `meta/0.paver` grew from 10 to 28 bytes: the u16 version (2.4.5), a u32-counted
list of (u32 length, name, u32) records naming `dlc_01`, then the four build bytes. The
DLC's `meta/0.paeid` holds u32 7, the DLC's Steam app id `5001840` and 64 opaque bytes,
probably a signature. What the content group keys and the gimmick cache records mean is
not established; `entitlementinfo` (base and DLC layer) maps reward packages to store
SKUs; it had no field schema on main at the time of this audit.

**31 October 2026 inspector pass** (same installation): formats that still fell
back to a readable-strings dump were matched against documented or decoded
layouts, and the Archive Browser now decodes them. All 84,432 `.padxil` shaders
share one wrapper and DXBC layout, and all 246 `.pars` files are single D3D12
root signatures ([section 11.4](#114-text-ui-and-shader-resources)). The effect
reflection grammar walks every `.parg` (783), `.pasg` (42), `.uianiminit`
(489) and `.pcg` (320, once schema revision 14 is read without collection
presence bytes) and 396 of 397 `.save` presets to the last byte
([section 8.4](#84-related-reflection-resources)). The 19 fonts and 3 cursors
are standard TrueType and RIFF `ACON` files, and the 1,612 tree impostor
descriptors are fixed 72-byte records beside their atlases
([section 11.1](#111-world-and-scene-data)). Preview-builder sweeps over every
entry of those formats except `.padxil` and `.imp`, plus 1,500 sampled `.padxil`,
300 `.imp` and 2,060 `.pae`/`.paem` files, raised no exception. Source, synthetic
tests and headless rendering only; the visible app and the game were not checked.

The new `.admeta`, `.overridedlevellistbinary` and `.staticinfodummy` files are
extractable; their semantic editing contracts are not established. DLC metadata
uses `.dlc_01` table/localization names. Updated Item Finder joins yield 8,373
distinct items. The 30 October catalogue follow-up compared the base and DLC row
directories: 1,309 IDs are newly introduced and 242 base IDs are overridden by DLC.
On 31 October the same comparison for shops and item groups found the DLC layers
sharing keys with 151 of 440 stores (among them `Store_Camp_Equipment`, 6600) and
349 of 1,680 item groups, while MultiChangeInfo and StringInfo only add rows. CDMW
treats a shared key as the DLC row replacing the base row and writes new shop and
group lines there; that the game reads the DLC row is inferred from this layering,
not yet observed in game. The DLC installs from its own Steam depot, so its files
are absent on games without it.
The worker's DLC-only filter returned exactly those 1,309 new IDs, with no missing
or unclassified rows. Definition/equipment-based categorization recovers 102 ship
equipment items, four ship blueprints, six blueprint parts, 40 equipment blueprints
and six ship-material entries. These are metadata/search observations, not a count
of every playable vessel or an in-game grant test.

The December Item Finder audit compared the indexed reader with the full
ItemInfo layout on 7,073 base rows and 8,369 distinct rows after DLC overrides.
The equipment key, category, item type, housing flag and worn player selectors
agreed throughout. A whole-row slot scan had picked up 14 unrelated references
on socket items and missed nine actual slots. All 49 slotless entries previously
in Armor now have other categories, including storage, reward and quest items.
CharacterInfo identifies male player selectors 1, 3 and 4 and female selectors
2, 5 and 6. Only worn prefab entries count. Nine armor records with player
selectors still carried the explicit cannot-equip warning, which takes priority.
Missing or ambiguous lists are unknown. This is metadata evidence only.
Actual equipping, progression restrictions and modded character shapes remain
unverified.

The subsequent icon/preview follow-up on `1d74aca4` plus the current fixes found
that the old icon scanner missed current StringInfo keys and non-`cd_` ship icons.
Validated StringInfo hashes now select the archived inventory DDS directly;
the empty `cd_t9999_empty` placeholder is excluded. All 158 ship item icons and
1,307 of the 1,309 new DLC item icons prepared and decoded with visible alpha.
Desert Antumbra Cloth Armor references an absent inventory DDS; Binoculars uses
the empty `ItemIcon_` name. These retain the UI letter tile. Ship model discovery
now follows bounded nested prefabs and PAMI references, preserving icon-derived
relationships as related rather than exact item-prefab ownership.

Body & Face Finder's managed name reader also needed PALOC decompression and
base/DLC localization merging. The corrected catalogue resolves names for all
7,336 linked character identities. Of 285 new CharacterInfo IDs, 267 have browsable
appearances; the other 18 point to invisible object appearances and remain outside
the body/face results. All 60,397 candidate files are accounted for: 33,104 resolved,
2,819 unresolved and 24,474 excluded. One appearance hash has no unique installed
match and remains explicitly unresolved. Real archive dependency preparation and
Rust render/camera captures succeeded for a DLC spotted seal body and an ancient
stone-warrior head. Both also rendered visibly in the rebuilt alpha.27 executable.
The packaged ship-category check exposed a second flicker source: scrollbar-driven
column-count oscillation. Reserving the scrollbar gutter removed that loop in the
regression test and a 155-size grid sweep. These are application/runtime checks,
not game acceptance.
The final packaged related-file route also rendered Large Fair Wind Stern's PAM
with partial material coverage. Its linked lamp remains geometry-only: the
referenced `cd_bg_trimborder_metal_06_n_emc.dds` and `_emi.dds` are absent from the
installed archive catalogue. Missing source textures are not decryption failures.

Direct archive patching refused compact/extended PAMT indexes (the route was removed
from CDMW on 2026-11-12), and archive overlay workflows remain disabled. A subsequent 30 October source migration qualified
Create New Item's compact table readers and loose/package writers against game
`1.0.0.3446`: all 8,616 base/DLC ItemInfo records decode, with 8,374 effective items
after overrides. Empty DLC headers use one-, two- or four-byte zero counts. Shops,
groups, crafting, item rewards, equipment bonuses, dyes and optional item fields
retain source boundaries; edited DLC records retain their source table. The
[Create New Item contract](../cdmw/ui/new_item/README.md#current-game-tables-and-extended-authoring)
owns supported variants and refusal boundaries. Owned fixtures exercise snapshot,
editing, planning and export readback. These source and read-only corpus checks
do not establish archive-write compatibility, packaged behavior or game acceptance.
The review made no game changes, installation or in-game acceptance test.

**4 November 2026 ItemInfo patch compatibility:** executable `1.0.0.3527` (Steam
build `26423880`) adds `_soundNameOnMaxCharged` and `_soundSocketNameOnMaxCharged`
after `_filterType`. Both are length-prefixed strings; the socket text is hashed
only after the executable reads it. The reader retains the earlier compact layout
and accepts exactly one complete layout, preserving the new fields during edits.
A read-only New Item snapshot loaded all 7,064 base and 1,552 DLC rows (8,374
effective items), 464 stores and 1,789 groups. Every item stat block rebuilt byte
for byte, including DLC records with nonempty sound socket names. Owned fixture
checks cover compatibility, refusal, cloning and export readback. Unknown future
layouts still refuse; this proves source/corpus reading, not packaged behavior,
archive mutation or in-game acceptance.

**13 November 2026 shop-table patch compatibility:** executable `1.0.0.3663`
reads a further opaque byte after the signed two-byte `DropInfoData` enchantment
level, before the result-specific reference, under the same error label. Its
gameplay meaning remains unknown. The earlier reader lost alignment inside shop
stock, stopping Create New Item with an invalid presence flag. Against
`faf38eed0` plus this fix, complete-row checks distinguish the old and new widths;
shop edits and cloned/appended/reordered rewards preserve the extra byte.
DropSetInfo's new `_isToVehicle` field after `_isEqualPercent` is retained too.
DMM shop and reward operations use `raw_h` and `raw_58` respectively, checked
against [dmm-parser `9778425d672b`](https://github.com/exodiaprivate-eng/dmm-parser/tree/9778425d672b6dc747b9e80016f812ba6ae0b3c4).
This is source-schema evidence; the manager was not run.
All 440 base and 175 DLC shop rows (8,604 stock entries) rebuilt byte for byte.
All 17,186 base/DLC DropSetInfo rows completed the layout walk; the 14,979 supported
item-reward rows rebuilt byte for byte. Other reward variants remain outside the
typed item editor. Owned exports retain the new byte in DMM shop registrations.
A read-only snapshot loaded 8,379 effective items, 464 stores and 1,789 groups;
source index fingerprints stayed unchanged. Owned fixtures cover both formats,
refusal, snapshot/plan/export and reward preservation. This does not establish
packaged behavior, archive mutation or in-game acceptance.

**16 November 2026 GimmickInfo and condition compatibility:** executable `1.0.0.3663`
reads two further GimmickInfo members after `_lookAtDataList`,
`_autoTargetingConstraintDataList` and `_gimmickConstraintDataList` (names from the
executable's member labels). Every installed row stores each as one zero byte, so
both are read as absent presence-flagged values, a present one is refused as not
qualified, and their order follows the label order because no row tells them apart.
The same build adds ConditionData type 144; older types 144 to 500 now arrive as
145 to 501. Evidence from the bytes: the shifted numbering is the only one under
which every GimmickInfo row decodes and the shipped refusals fall on exactly the
three unqualified types (9, 367 and 432, now 9, 368 and 433); the executable's type
name table has `CheckTargetToPushMercenaryInventory` at 144, beside
`CheckTargetToPushInventory`, and `DayOfWeek`, `CheckVoxelType` and
`NavigationMoveType` at 9, 368 and 433. No installed row uses type 144, so its payload stays
unqualified. The name table has 504 entries, one more than the move explains, and no
installed row uses a type above 501, so types 502 and 503 are refused as well. The
reader keeps the earlier member list and numbering, walks the new numbering only
for rows that read a type from 144 up, and accepts exactly one layout. All 14,218 base and 2,376 DLC GimmickInfo rows decode and rebuild byte for
byte through `replace_layout_fields`; a before/after walk of every closed table found
24,495 rows that now decode (GimmickInfo, and ConditionInfo, InteractionInfo,
CharacterInfo, Inventory, MinigameDataInfo and GlobalStageSequencerInfo rows that use
moved condition types) and none read differently or refused. The 78 DLC painting
gimmicks differ from their base rows only in one `_managementStatDataList` entry
(StatusInfo 1000079 "Service" with a value of 1 to 6). This is corpus evidence; the
game was not run.

**19 November 2026 ItemInfo patch compatibility:** executable `1.0.0.3732` (Steam
build `26776744`) adds two one-byte fields, so no ItemInfo row decoded and Create
New Item refused. `ItemInfo._discardSingleCount` sits in the one-byte flag run
before `_itemType`, and `PageData._uiTextureRotationType` ends each fixed or
dynamic page record. Parsing alone accepts the flag at 61 positions. The shield
flags match shield items only when it comes before `_isTowerShieldItem`, and the
executable's field labels, stored in reverse field order beside their owner
names, place it after `_discardable` and the page byte after
`_rightPageRelatedKnowledgeInfo`. The 133 items that set the flag are puzzle and
gimmick parts; its meaning is otherwise unknown. Base pages all hold rotation 0,
and 40 DLC pages hold 2. The reader keeps the pre-3527 and 3527 layouts and
still requires exactly one complete match. All 7,068 base and 1,555 DLC rows
decode, including 1,601 fixed and 21 dynamic pages. A read-only snapshot loaded
8,379 effective items. A planned clone kept the template's new values, and
every untouched row was copied byte for byte. The same check found 146
random-box item-use actions still unreadable since `1.0.0.3663`: their inline
`DropInfoData` lacked that build's enchantment byte. They now read too. When a
later patch adds a field, the reader still needs a named update; the probe
`tools/probe_iteminfo_layout.py` narrows the candidates. This is source and
corpus evidence, not archive mutation or in-game acceptance.

**24 November 2026 generic table read on `1.0.0.3732`:** the eight tables the generic
gameplay-table reader refused on 19 November (4,703 rows in DetectInfo,
FactionSpawnDataInfo, MissionInfo, SkillGroupInfo, SpawningPoolAutoSpawnInfo, StageInfo,
StatusInfo and UIMapTextureInfo) now decode every row; 309,966 of the 309,979 rows in
all closed tables decode. The 13 left are the known virtualized condition rows in
ConditionInfo (2) and InteractionInfo (11). Each change was placed from the executable's
field labels (`"<Owner>의 <field>를 읽어들이는데 실패했다"`, stored roughly in reverse field
order) and confirmed by byte traces of the installed rows:

- DetectInfo: `_detectDetailData` is a presence byte followed by the 64-entry
  DetectSenseData run the retired DetectDetailInfo table carried (25 rows absent,
  19 present).
- FactionSpawnDataInfo: PatrolGroupSetData opens with `_spawnGroupType` (u8) and
  `_formationInfo` (u32).
- MissionInfo: MissionResultData gains `_levelGimmickSceneObjectInfo` (u32, 0 in every
  row) after `_completeStageInfo`.
- SkillGroupInfo: `_groupType` (u8) after `_isBlocked`; the key list is labelled
  `_skillInfoList`.
- SpawningPoolAutoSpawnInfo: `_useSceneCollectSpawn` (u8, 0 or 1) before
  `_spawningPoolData`.
- StageInfo: each stage game event entry ends with a further u32.
- StatusInfo: FrameEventAttribute gains `_aiMoveAcc`, `_aiMoveDcc` and `_aiMoveSpeed`
  (floats from 0.7 to 1).
- UIMapTextureInfo: `_isMovingPlatform` is gone, `_platformZIndex` is now
  `_platformIconZIndex`, and two float pairs (`_platformIconSize`,
  `_platformIconCenterOffset`) follow `_maxScale`.

Inside a run of equal-width reads the bytes cannot place a field (MissionInfo decodes at
12 positions, SkillGroupInfo at two); the label order decides. Three labels match no
bytes and the reader keeps its earlier names for them:
`AutoSpawnTargetData._spawnTerrainType`, `PatrolGroupSetData._navigationMoveType` and
`SequencerStageChartDesc_SpawnDesc._voxelType`. The older layouts still read, and every
row must match exactly one layout. `tools/diff_static_schemas.py --game <root>` compares
every table's schema with the installed executable's labels and names each new, missing
or renamed field. `tools/patch_day_check.py` runs every `real_game` guard after a patch,
compares the result with `tests/patch_day_baseline.json`, and points to the differ for a
table that refuses rows. The game now ships 141 tables in 212 non-empty base and DLC
pairs (DetectDetailInfo is retired); 139 have a closed schema. This is corpus and
executable-label evidence; no changed table has been loaded by the game.

**26 November 2026 game 2.06 (`1.0.0.3840`, Steam build `26949954`) updates:** `.staticinfoheader` switched from inline-string-key directories to `indexed_3840` entries (`(key, index, offset, size, string_key)`) while `.staticinfobody` rows replace inline `_stringKey` with a 4-byte `_staticInfoIndex` right after `_key` across static tables (`ItemInfo`, `DyeColorData`, `StoreInfo`, ship-part tables, and `decode_static_table`). `FrameEventAttrGroupInfo` (`frameeventattrgroupinfo` / `.dlc_01`) is retired, `FailMessageInfo` leaves `1` virtualized condition row undecoded, `.paloc` files consolidated from `1,155` to `690` across `14` shipped languages (`rus` directory removed), and `.pamu` (`MaterialPermutationUsage` XML under `shadercache__/`) became the `100`th shipped extension (`155` total in the capability manifest). Evidence scope: read-only corpus inspection and offline reader/writer tests only; no edited `1.0.0.3840` asset has been tested in the running game.

**10 December 2026 game 2.07 (`1.0.0.3999`, Steam build `27279318`) updates:** `ConditionData` inserts type `91` (shifting `91..503` to `92..504`) and adds leaf type `505`, while 18 decoded static tables update schemas (`PageData` adds `_leftPageSubOpacityCondition` and `_rightPageSubOpacityCondition` before `_uiTextureRotationType`, `ItemUseInfo` `READERS[1147]` switches to variable-length inline condition entries, and `ConditionInfo`/`FailMessageInfo`/`InteractionInfo` account for `25` closed virtualized-condition refusals out of `479,304` shipped rows across `140` decoded tables). Two new unmodelled tables ship (`dyeingcolorpalleteinfo` and `dyeingcolorpalleteinfo.dlc_01`), and `dlc/dlc_01/meta/0.paver` (`28` bytes) ships an all-zero build tuple (`0.00.00`), requiring fallback to base `meta/0.paver` (`2.07.00`) when tagging DLC archive metadata. Evidence scope: read-only corpus inspection and offline codec/round-trip checks only; no edited `1.0.0.3999` asset has been tested in game.

**17 December 2026, game 2.07.02 (`1.0.0.4084`, Steam build `27464221`).**
Inventory move prompts and faction operation names now store four-byte
little-endian keys into `LocalStringInfo`. Their field names did not change.
Other inventory text still uses inline records, as do the earlier layouts of
these five fields. Across base and DLC data, all 216 nonzero prompt keys and
1,294 operation names resolve. The two tables decode all 30 inventory and
1,881 faction rows, yielding 24 inventories and 1,262 faction nodes after
overrides. Changing the Character bag limit from 240 to 241 and back restored
both original table bodies byte for byte. The new references remain read-only.
The edited data has not been tested in game.

Numbered archive groups pair a `.pamt` index with numbered `.paz` payloads.
The index records paths, payload locations, stored/original sizes and flags.
`meta/0.papgt` describes mounted archive groups and their ordering. Correct
resolution must use the active mounted view, rather than whichever duplicate
path a directory scan happens to find first.

The same extension can have different roles. The outer archive-index `.pamt`
is not a morph-target PAMT resource, nor is it necessarily equivalent to a
`.pamt` file found as content inside another archive. This explains why a
catalogue row for an embedded `.pamt` can say undecoded while the archive
browser successfully reads the installation's indexes.

```mermaid
---
config:
  htmlLabels: false
---
flowchart TD
    A["Mounted archive groups<br/>and PAMT indexes"] --> B["Resolve exact virtual path<br/>and source"]
    B --> C["Decode stored<br/>payload"]
    C --> D["Appearance and<br/>prefab references"]
    D --> E["Mesh and<br/>skeleton"]
    D --> F["Material sidecar"]
    F --> G["DDS textures and<br/>PATHC records"]
    D --> H["Effects and<br/>accompanying resources"]
    E --> I["Validated<br/>authoring plan"]
    G --> I
    H --> I
    I --> J["Loose export, managed overlay<br/>or experimental package"]
```

### 3.2 Compression and encryption

The known archive flag layout separates compression and encryption nibbles.
Stored and LZ4 data have implemented paths. The supported Partial DDS path is
a texture-specific reconstruction operation; it is not a generic decompressor
for every resource marked Partial.

Filename-derived ChaCha20 uses the lower-case basename, lookup3/hashlittle and
the recorded key/nonce derivation. Encryption type and content validation still
matter: a filename-derived key does not make every encrypted entry readable.
Unknown algorithms and malformed results must remain explicit failures.

`PAR ` sectioned resources and `PARC` wrappers have their own container rules.
Archive-level compression and internal resource compression must be handled at
the appropriate layer instead of treating all assets as one LZ4 blob.

### 3.3 Identity and dependency tracing

Paths, numeric IDs, hashed names and registry names serve different purposes.
The common `hashlittle(..., 0xC5EDE)` contract appears in several registries,
but each caller determines which name or stem is hashed. A matching stem is
not enough to infer a mesh path or ownership relationship.

Appearance XML, prefabs, material sidecars, texture registries and item tables
must be followed as a graph. An inventory record commonly identifies a prefab
through a name hash; its actual mesh path must be read from that prefab.
PAPPT part/prefab registrations and socket descriptors add further bindings.

**Conclusion:** Resolve exact resources from the mounted snapshot and retain
the source evidence used by the final plan. Do not identify an asset by a
convenient filename alone. Missing, ambiguous and unindexed references are
different states; an index that does not cover a resource cannot prove absence.

**Which formats name which files (31 October 2026, game `1.0.0.3446`).**
All 1,133,077 files of the reference-container formats (shader bytecode excluded)
were searched for path tokens, ASCII and UTF-16LE, ending in each extension Find
references can target. Textures are named by material sidecars (`.pami`,
`.pac_xml`, `.mi`, `.material`), meshes (`.pam`, `.pamlod`), effects and their
presets, levels, XML, `.pat`, techniques and sequences, and a few by
`iteminfo` rows. Meshes are named by `.pami`, effects, presets, levels, XML,
sequences and prefabs; `.pac` by levels, prefabs, sequences, `.pac_xml`, blend
spaces, clips, XML and effects; `.pab` mostly by clips (187,634 of 381,871 name a
skeleton), blend spaces and prefab data; clips by blend spaces, action charts and
sequences; prefabs by levels, sequences and other prefabs; `.tga`, `.png` and
`.jpg` by `.pat`. A format counts when at least 2 of its files and at least 0.05%
of them name the kind. The rarer hits in large binary formats were checked by hand
and are random bytes (`eU.WEm`, `dDG.dDS`, `p.avi`). No file stores a `.wem` path,
only `sound/soundconfig.xml` names a bank (`init.bnk`), and nothing names
`.pamlod`, `.seqmt` or most audio and video types, so Find references does not
search for those. The table is
[`reference_sources.py`](../cdmw/domain/archives/reference_sources.py); a search
reads only its formats.

Sounds are linked through banks, not paths. All 3,450 banks are version 150. Of
their 125,904 HIRC Sound objects that use a codec, 30,490 play media in their own
bank, 95,314 a loose numeric `.wem`, 10 another bank's media and 90 none found;
another 11,127 Sound objects are generator plugins with no media. Wwise's
"in memory" stream type therefore does not mean "inside this bank". Some numeric
voice media, for example `sound/windows/media/german/896392984.wem`, appear in no
bank at all, not even as raw bytes. Named voice lines such as
`unique_kliff_aidialogstringinfo_affinity_quest_51013.wem` are picked by name
while the game runs; Asset Family pairs them with their lip-sync clip and language
copies by path layout ([section 7.3](#73-placement-sockets-and-action-routing)).

Reflection containers (prefabs, effects, presets) store a path as a u32 length
followed by its characters, and the next field's first byte can be anything,
including `/`. A text matcher that requires a non-path character after a match
therefore misses them; a length prefix equal to the path's own length is the
stronger test. With both rules, Find references on
`effect/texture/pafx_grass_001a_1bit.dds` confirms its two effects and one render
preset, and on `effect/mesh/cdfx_bg_leaf_pine_01a_ksh.pam` 25 effects. Measured
through the real worker protocol on an otherwise idle machine, the texture took
66 s over 312,207 files, the mesh 40 s over 230,027, a numeric sound 3 s over
3,450 banks, and a named voice line returns at once. The worker byte-searches
those formats on up to six threads and Python reads only the candidates; decoding
is now the cost. Before this, a search read about 1.2 million files of every
reference-container format in Python and redrew Asset Family after every 16.

Sources: [archive format][archive-format], [extraction][archive-extraction],
[mount table][papgt], [resource graph and prefab resolution][item-family],
[PAPPT][pappt].

### 3.4 Safe modification

Browsing, scanning, previewing and extraction read the source. Physical archive
changes are separate service-owned transactions with exact targets, verified
recovery material, stale-source checks and rollback. New output is prepared
before publication. An unknown recovery target is preserved for diagnosis
rather than overwritten on the assumption that rollback is harmless.

Checksums, file identity and size/timestamp checks serve different purposes.
Same-size changes can preserve timestamps, so metadata alone is insufficient
where a content witness is required. Cached catalogues and prepared outputs
must retain the original archive indexes used to interpret the bytes.

Sources: [archive mutation service][archive-mutation],
[core patching][archive-patching], [independent-package recovery][independent-items].

## 4. Textures and materials

### 4.1 DDS and PATHC reconstruction

Supported legacy and DX10 DDS layouts retain dimensions, format, mip count,
caps and extension metadata. `meta/0.pathc` supplies the texture registry data
needed for supported archive reconstruction and registration.

For supported Partial DDS entries, reconstruction resolves the exact virtual
path, validates the registry/header and mip layout, then decodes the admitted
single-chunk or first-four-mip LZ4 arrangement. Supported Sparse DDS handling
reconstructs only within validated declared bounds. These are offline resource
operations; they do not by themselves establish how the running game streams
or replaces GPU textures.

An installed DLC carries its own registry, `dlc/dlc_NN/meta/0.pathc`, which
registers the DLC's textures (the DLC item icons, for example); they are absent
from the base `meta/0.pathc`. On game `1.0.0.3446` it has 76,792 rows; 70,594 DDS ship only in DLC
archives and are registered only there, and 2,996 of the 6,192 DDS the DLC replaces
are registered with a different header or block layout than in the base registry
(2026-11-01). Texture packages check a DLC texture against this registry. Uncompressed RGB(A), luminance and alpha DDS files
are registered too, including the engine's `texture/nonetexture*` placeholders:
wherever a shipped row stores raw sizes for such a header, they equal width x
bytes per pixel x height per mip (checked on game 1.0.0.3446, 2026-10-31).

The writer derives mip block information for supported raw DDS layouts and
checks complete payload lengths. New registry entries have format and capacity
restrictions; collision-table authoring is not implemented. Arrays, cubes,
volumes, unknown formats and incomplete payloads require their own supported
route rather than being accepted as ordinary 2D textures.

**Engine dimension limits and streaming mip selection (checked on game
`1.0.0.4014`, 2026-12-11):** A read-only census of all 311,942 entries (666
headers) in base `meta/0.pathc` and 77,993 entries (89 headers) in
`dlc/dlc_01/meta/0.pathc` found two base worldmap textures at `8192 x 8192`
(`ui/texture/image/worldmap/cd_worldmap_blur_height.dds` and
`ui/texture/image/worldmap/cd_worldmap_road_sdf_32768x32768.dds`, 14 mips,
uncompressed 8-bit) and 26 base textures at `4096 px` (8 character hair maps
`character/texture/phm_00_hair_0001..0004.dds` plus `_f.dds`, 17
environment/boss/decal maps and 1 worldmap bitmap); every remaining base entry
is at most `3488 px`, DLC entries max at `2048 px`, and no shipped armour,
outfit, body or weapon DDS exceeds `2048 x 2048`.

Static disassembly of unobfuscated `.sdata` paths in `CrimsonDesert.exe`
(`1.0.0.4014`) found no hardcoded `2048`, `4096` or `8192` cap in DDS parsing
(`0x143d97320`, `0x143d96310`), `decompressDDSLOD` (`0x1429cd090`),
`TextureResourceInfo` upload, `TextureStreaming` or GPU texture creation. Both
concrete D3D12 texture validators (`0x143e111e0`, `0x14439b760`) enforce the
standard Direct3D 12 limits: `width <= 16384`, `height <= 16384` (`0x4000`) and
`arraySize <= 2048` (`0x800`) for 2D textures, and `<= 2048` per axis for 3D
textures. DDS parsing clamps `dwMipMapCount <= floor(log2(max(width, height))) + 1`,
enforces a `32 px` minimum mip-skip floor (`0x143d97e10`), and logs a warning
for uncompressed 32-bit RGBA textures above `512 px`; none of the 31
`TextureStreaming` CVars (`0x14709cbf8..0x14709d558`) cap pixel dimensions
(`500` at `0x14709ce28` is a 500 us per-frame `QueryPerformanceCounter`
time-slice at `0x1442188b0`, while `1024` at `0x14709ce78` and the two `16`
values at `0x14709cec8`/`0x14709cf68` are streaming scan/queue batch sizes at
`0x14421fba0` and `0x1442208d0`). Streamable 2D textures (`>= 6` mips,
`0x143d98170`) select `start_mip` from screen-projected texel density
(`0x144222d80`), clamped to `[max(0, min_mip), min(total_mips - 5, max_mip)]`
and `<= 10`, with a global mip offset `CVar[28]` (`0x14709d4b8`) set by the
`textureQualityLevel` switch (`0x143779500`, cases `0..5`) to `1` on levels
`0..1` (skipping mip 0 and halving streamed resolution) and `0` on levels
`2..5` while scaling LOD/texel-density multipliers (`0.5/0.5`, `0.5/1.0`,
`0.75/1.0`, `1.0/1.0`, `1.5/3.0`); hardware/tier checks (`0x1442238e0`) can
also raise `CVar[28]` to `1` or `3`. Upscaling a streamable character or armour
texture to `8192` therefore still requires matching `meta/0.pathc` header and
mip-size updates and will ordinarily stream mip 1 (`4096`) or mip 2 (`2048`) at
normal gameplay framing unless the surface fills thousands of screen pixels.
Evidence boundary: this rests on read-only `0.pathc` inspection and static
`.sdata` disassembly; Denuvo-obfuscated `.ecode` (`0x14790d000`) functions were
not statically read, and live in-game loading, DXGI VRAM eviction and visual
behaviour with patched 4K/8K textures are untested.

**Conclusion:** A replacement must satisfy both the DDS layout and the registry
contract. Preserve source headers and unknown fields when a workflow promises
layout compatibility. Changing compression, mip count or dimensions is a
separate compatibility decision, not an automatic improvement.

Sources: [PATHC codec][pathc], [DDS bounds][dds-limits],
[DirectXTex helper][texture-helper], [existing-texture package contract][independent-textures].

### 4.2 Texture roles and channel interpretation

Material parameter names and shader consumers take priority over suffixes.
Short suffixes such as `_ma`, `_mg`, `_m`, `_f` or `_sp` are not universal
promises about albedo, roughness or a particular packed channel. The same
suffix may participate in a different role under a different wrapper or shader.

Reviewed 2026-12-25: beside a character or item base color such as
`cd_phm_00_vest_0083.dds`, the shipped files name the normal map `_n`, the material map
`_sp` (roughness in green, metalness in blue), the emissive map `_emi` and the height map
`_disp`. The base color itself has no suffix and ends in its number. PBR Studio opens
the `_n` and `_sp` files with the base color and Recolor treats an unsuffixed, numbered color format as a base
color; both are naming conventions, and a material that binds a texture still decides.

The material pipeline retains owner-bound base, normal, surface, opacity,
emissive, detail, flow, wrinkle and other supported roles. Packed roughness,
metallic and occlusion must follow the actual material contract. An explicitly
resolved separate map and a packed map cannot be combined by filename guess.

Colour-space metadata is also part of the input. A decoded presentation-space
image must not be gamma-converted a second time on re-encoding to an sRGB DDS.
Normal maps and numeric masks require their own channel and filtering policies.
Unchanged DDS resources can remain unchanged instead of incurring another
lossy encode.

Sources: [parameter-first role rules][texture-roles],
[material authoring notes][modding-notes], [texture output policy][texture-output].

### 4.3 Shader behaviour and approximate preview

The production viewport is the Rust `wgpu`/D3D12 host. Material preparation and
authoring remain coordinated by CDMW's Python services. Retained `.NET`,
Vortice and `d3d11_*` filenames can be compatibility names; they do not identify
the active production renderer.

Preview correctness must be judged against the game consumer. Agreement between
two preview implementations can merely reproduce the same assumption. Shader
reflection identifies bindings; instructions establish how a parameter is used;
the active runtime permutation and final scene still require separate evidence.

Selected Wing reveal, TornCloth, HairAnimatedUV, Anisotropy, Poster and static
Dissolve controls have constrained authoring routes. Compatibility depends on
the source family, required masks and vertex channels. A plain material cannot
become every supported experiment by changing its shader name.

Glow and opacity are distinct. Emissive intensity is not always an exponential
brightness multiplier: the inspected lightning pixel shader uses
`_emissiveIntensityExponent` as a power on sampled mask channels. An additive
effect can emit visible light with zero base opacity.

Ver2 equipment surface response (static DXIL analysis, 9 November 2026). The
shipped G-buffer pixel shaders of `SkinnedMeshStandard_Ver2`, `Cloth_Ver2`,
`Emissive_Ver2`, `Fur_Ver2`, `TornCloth_Ver2`, `AmplifiedGlare_Ver2`, `Sail_Ver2`
and `SkinnedMeshStaticStandard` share one surface path. Their textures are
bindless indices in the material constant buffers. Data-flow from each sampled
channel to the render targets shows:

- Roughness (high byte of `SV_Target0.z`) and metalness come only from the
  colour-blend layers: layer R's `_detailMaterialMaskR` G and B channels, weighted
  by `_dyeingGlobalOpacity` byte 0 and gated by `_colorBlendingFlag` bit 2, then
  layers G and B over it through `_colorBlendingMaskTexture`, the grime
  `_grime*MaterialTexture*` layers, and `_scratchRoughness`/`_scratchMetallic`
  where `_detailMaskTexture` R is non-zero. Wetness lowers roughness by up to 70%.
- `_materialTexture`, although declared by the Ver2 material files, is not read
  by these shaders. An unbound texture samples as zero, so a Ver2 material with
  its layers removed renders at roughness 0, which is mirror-like.
- `_detailDiffuseMaskR` is sampled unconditionally by layer R before the
  `_overlayColorTexture` Photoshop Overlay pass. When dropped, it defaults to
  `Texture/NoneTexture0x00000000.dds` (black), crushing `_overlayColorTexture`
  channels below 0.5 to black and `>= 0.5` to `2O - 1`; binding the shipped
  2x2 uniform 0x80 grey `texture/nonetexture0xff888888.dds` passes
  `_overlayColorTexture` through uncrushed without UV-rotation artifacts.
- Layer UVs are `rotate((uv - 0.5 - offset) / scale) + 0.5` with the angle
  `byte * 2π/255 - π` from `_dyeingPropertyBlend`; no byte gives exactly zero
  (±0.7°), so only a uniform layer value reproduces exactly on the mesh UVs.

Mesh Editor's imported materials that retain Ver2 use this to set Roughness and Metallic as a
uniform layer R and bind `texture/nonetexture0xff888888.dds` as `_detailDiffuseMaskR`.
The neutral-grey `_detailDiffuseMaskR` fix was confirmed in game by a user on
replaced `SkinnedMeshCloth_Ver2` / `SkinnedMeshStandard_Ver2` helmet
`cd_phm_00_hel_00_0415` (26 November 2026); broader roughness/metallic slider
values and other shader families remain unchecked in game.

For compatible opaque imports with surface maps, **Plain PBR materials** uses
Create New Item's `SkinnedMeshStandard` writer so the colour, normal and
roughness/metallic maps use the same UVs. On game build `1.0.0.4014`, four of
the Crude Devil Mask's five parts used Standard_Ver2 and received a uniform
layer instead of the imported surface pattern. A tester reported the detail
restored in game on 13 December 2026. Offline comparison against the test
package matched the PAC and all three 4096² DDS files byte for byte, and the
material XML after normalizing the generated surface filename. Other models
and slider overrides still need in-game checks.

Standard-technique surface response (static DXIL analysis, 17 November 2026, game
1.0.0.3446). The `.material` files of `SkinnedMeshStandard`, `Cloth`, `Emissive`,
`Fur`, `AmplifiedGlare` and `BlendHeight` all name the `SkinnedMeshStandard`
technique (`StaticBlendHeight` names `SkinnedMeshStaticStandard`). Every 4-target
G-buffer permutation of these seven (72 each, 36 for AmplifiedGlare, 26 for
StaticBlendHeight) reads roughness from `_materialTexture` G and puts its B into
the metalness byte (the low byte of `SV_Target0.y`, packed as in Ver2):

- Standard, Cloth, Emissive, Fur and AmplifiedGlare mix layers R, G and B over that
  base by `_maskTexture` R/G/B, `_colorBlendingFlag` bits 2, 6 and 10 and
  `_dyeingGlobalOpacity` bytes 0 to 2.
- BlendHeight and StaticBlendHeight blend by height instead: each layer weighs
  `_maskTexture` × `_detailHeightMask*` R × its opacity byte against
  `_heightTexture` R × `_screenSpaceDisplacementScale`, with no colour-blend flag.
  When every layer weight is 0 the surface is `_materialTexture` alone: the
  shader branches on the largest layer weight being above 0 and otherwise takes
  `_materialTexture` G without the height blend, so `_heightTexture` is not needed.
- `_materialTexture` defaults to `NoneTexture0x00000000`, so the same material with
  its layers and `_materialTexture` removed renders at roughness and metalness 0.
- The same check finds no `_materialTexture` read in any permutation of
  `SkinnedMeshStandard_Ver2` or `SkinnedMeshStaticStandard`, matching the Ver2
  result above.

No shipped AmplifiedGlare wrapper declares `_materialTexture` (all 39,349 rows of
the other six use `ItemID="6"`), so Mesh Editor writes it only for the other six.
The dragon and wyvern bodies use BlendHeight. Hair, eye, skin and
`SkinnedMeshAnisotropy` (horse coats) also read `_materialTexture` G for
roughness but shade differently and were not traced further.

The shipped wyvern `_sp` maps (BC1, 1024², 11 mips) hold R 246 to 255, G 53 to 160
(mean 0.47) and a flat B of 57 (0.224) on body, head and wings; the eye's `_sp` is
G 0, B 33. Its BlendHeight detail layers' `_sp` have B 0. Mesh Editor's imported
materials therefore default to the import's own roughness/metallic maps or values
and otherwise to the mean of the replaced part's own `_sp`, never to the
unbound default.

Sources: [renderer contract][renderer-contract], [rendering ownership][rendering-notes],
[shader compatibility guide][shader-controls], [effect consumer reference][effect-preview].

### 4.4 Transparency and underlying body parts

Ordinary translucent materials, Ghost/dithered cutouts and EyeCover composition
are different mechanisms. The EyeCover investigation found inspected shaders
reading character/scene buffers and writing render targets. Overlapping
translucent islands produced a reported game symptom consistent with an
ordering problem. A specific aliasing hazard or active failing permutation has
not been proven by that investigation. Crimson Live Edit's per-part transparency modes (Cutout, EyeCover, Translucent, Texture cutout, Ghost, Veil, Clear glass) and the three CDMW maps from them are in Section 12.5.

Ordinary translucency was read from the installed render-pass definitions and
compiled shaders on 2026-10-26: 12 `PSMainTranslucent`, 16 `RenderRefractionsPS`
and 6 `PSMainShadowTranslucent` variants. The evidence is static; no game run
confirms it.

- **One layer.** `SkinnedMeshTranslucent` and static `Translucent` write depth
  into a translucency G-buffer, without blending or culling. A full-screen pass
  then composites only the nearest translucent surface per pixel over the opaque
  scene. Glass behind glass, or behind the front of the same closed part, is not
  seen through it. Coplanar overlaps compete for the pixel, which is an expected
  source of flicker for these shaders. Whether the EyeCover report shares that
  cause is unproven.
- **Absorption.** The extinction per channel is `alpha × _extinctionCoefficient ÷
  base colour`, over a path of `_thickness ÷ |N·V|`. Thickness is stored in 256
  steps.
- **Scattering.** Light scattered inside the glass uses the base colour as
  albedo, adding roughly `colour × (1 − transmission)` of scene light. Dense,
  light-coloured glass therefore turns milky rather than dark.
- **Alpha.** Base alpha only scales absorption. The only discard is the
  engine's dithered fade.
- **Unread inputs.** No shader that binds the translucent parameter block reads
  its declared glow map or colour. `_refractiveIndex` matters only in the hidden
  depth-thickness mode.
- **Shadows.** `_extinctionTint` affects only the separate, multiply-blended
  shadow pass.
- **Shipped use.** Seven shipped sidecars use the skinned shader: monster saliva
  and one helm. Their thickness ranges from 0.01 to 0.13 and their extinction
  from 0.106 to 0.75.

A second, blended route was read on 2026-10-31 from the same render-pass file,
the material definitions and the shipped `PSMainTransparency` shaders (4 glass
and 4 veil variants). The evidence is static, plus one in-game screenshot of the
shipped veil helmet shared by the user; no converted material has been tested.

- **Pass.** The `SkinnedMeshTransparency` technique renders into scene colour
  with premultiplied alpha blending, depth test without depth write, and two
  pipelines: front-face culling first, then back-face culling. Back faces are
  therefore drawn before front faces and layers stay visible behind each other.
  A separate depth pass writes depth and velocity for this technique.
- **Two families.** `SkinnedMeshGlass` and `SkinnedMeshTransparency` both use
  this technique. Glass ships on eight helmet visor wrappers (four helmets with
  slim variants); the veil ships only on `cd_phw_00_hel_00_0219`.
- **Glass alpha.** `1 − (1 − saturate(colour alpha × base alpha ×
  _tintOpacity))^(1 + _thickness × (1/max(|N·V|, 0.01) − 1))`. Colour is the lit
  `_glassColor × base colour` premultiplied by that alpha, plus reflection that
  is not faded. `_refractiveIndex` only sets F0 = ((n − 1)/(n + 1))²; the pass
  cannot refract the scene it draws into. `_roughness` is a scalar; material,
  mask and height maps are not read.
- **Veil alpha.** A procedural hexagonal net in UV space (`veilNetCoverage`):
  cell spacing `max(_netPitch × 0.0015, 1e-4) × 2√(3840·2160/pixels)`, thread
  width `_netThread × 0.0003 × height.R(uv/_uvScale)`, four times wider on back
  faces, box-filtered by the pixel footprint and faded to the mean coverage
  `1 − (1 − width/spacing)²`. Coverage thickens at grazing angles, is multiplied
  by base and `_dyeingColor` alpha, and the output alpha is 30% (front) or 70%
  (back) of it while colour uses the full coverage. Spacing depends on screen
  resolution but thread width does not, so the veil is sheerer at lower
  resolutions. The colour map is declared without sRGB decoding.
- **Unread inputs.** Neither variant reads `_maskTexture`. `_glow` and `_sheen`
  feed the veil's lighting, which CDMW only approximates.

CDMW offers both as experimental shader controls and previews shipped parts of
either family as blended; see the [shader controls guide][shader-controls].

Disabling conservative rasterization did not resolve the reported overlap.
It is not a general transparency-ordering control. Practical workarounds include
avoiding overlap, excluding selected islands or using a different compatible
material; each changes the resulting appearance. A verified engine-side fix
remains open.

Equipment can also hide underlying skin, head, hair or beard through shrink
profiles and conditional prefab rules. CDMW's experimental controls create
isolated prefab/profile changes and preserve matching suffix-based conditions.
Shrink rules cut underlying clothing the same way: in the game 2.04 descriptor the
`Upperbody`, `Vest` and `Jacket` rules all list `Lowerbody`, which is why trimmed
coats leave gaps in the pants beneath (descriptor read 2026-11-07). New Item and
Mesh Editor Build Mod can clone a rule without chosen clothing layers; Mesh
Editor changes only the geometry cut, since its in-place replacement cannot
isolate suffix-based hide conditions. In-game effect is not yet confirmed.
They do not simulate every game cut rule in preview, create absent body
geometry, or override every other equipped item's hide condition. The separate
live-process helmet visibility-bit approach reported by community tools is not
an established CDMW export contract.

Sources: [EyeCover investigation][eyecover], [underlying-part workflow][new-item],
[lossless visibility edits][equipment-visibility], [transparency mask preparation][transparency-masks].

### 4.5 Body and face tattoos

Reviewed 2026-12-21 on game build `1.0.0.4090` (read-only archive inspection). A body
tattoo is one DDS, `character/texture/cd_phm_00_nude_tattoo_*.dds`, shared by torso,
neck and shoulders, and hands. Most are 2048 DXT5 with 12 mips. The colour is one ink
value, (132, 130, 132), and the shape is in alpha. Female bodies wear the same `phm`
textures; there are no `phw` tattoo files. Face tattoos are the separate
`cd_phm_00_head_tattoo_*.dds`.

Body skin parts carry a second UV pair as two half floats at bytes 12 to 15 of the
40-byte PAC vertex record. For the torso it equals the first pair. For the neck and hands
it maps the part into the shared tattoo sheet, and shipped tattoos drawn through it land
on both sides of the wrist and shoulder seams. Cloth-bound records use those bytes for
other data, so the pair is only read for known skin parts. Feet belong to the torso part: their upper sides and soles are
islands of their own near the top of the sheet. The neck lies in its lower left corner and
the hands in its lower right. Face tattoos use the head's first UV pair.

The barbershop list is `customizationmeta/customizationtexturepalette.xml`, a document
with several top-level elements: palette 54 is the male body, 50 the male face, 104 the
female body and 100 the female face. Each row names its texture and its icon (256 DXT5,
one mip). Colour, strength, placement and size are `DecorationParam` values, set in game.

**Status:** Implemented as experimental replacement of an existing tattoo and its icon.
In-game results, coloured sheets and additional palette rows are untested.

Sources: [tattoo layout reader](../cdmw/services/mesh_tattoo_layout.py),
[tattoo mod output](../cdmw/services/mesh_tattoo_export.py), [Tattoos workflow][mesh-editor].

## 5. Meshes, skeletons and character appearance

### 5.1 Mesh containers and exact output

The 30 October 2026 DLC audit sampled 32 PAC/PAM/PAMLOD assets across base and DLC
archives. One DLC helmshelter ship initially failed: the native PAMLOD scanner
mistook DDS-looking bytes inside a material name for an additional descriptor.
Skipping both fixed-width name fields after an accepted descriptor corrects that
case without guessing new geometry. The owned malformed-descriptor regression
passes through the real helper; all 12 sampled PAMLODs pass after the correction,
alongside the 20 PAC/PAM samples that passed initially. These are nonvisual mesh
parse checks. PAMLOD rebuild support, visible appearance and game acceptance are
not established by this audit.

A PAMLOD states its level layout, and the Python mesh reader now decodes it
instead of searching for it. Read-only inspection on 31 October 2026 covered every
shipped PAMLOD in game `1.0.0.3446`: 34,168 base and 1,435 DLC files, 203,025
levels. From `0x50` the descriptor table repeats the level count, then gives each
level a 1-based ordinal, a part count and that many 0x218-byte part records:
vertex and index counts, running vertex and index element offsets, a 256-byte
texture name, a 256-byte material name and two floats. A variable-length trailer
follows each level's records; it appears to hold per-part index ranges and bounds
and is not decoded. A table of level blocks ends at most 12 bytes before the
geometry offset. In layout version 4 (byte `0x0C`, every file but one) it stores
offset, decoded size and compressed size, each block starting 16-byte aligned
after the previous one and the last ending the file. The one version 3 file
stores offsets only. Each block holds the level's vertex records followed by u16
indices that are local to each part.

No field names the vertex stride or attribute offsets. The block sizes fix the
stride exactly, and it is 20 bytes on every level of every file. Position (three
u16 values against the header bounds) at byte 0 and a half-float UV at byte 8 are
decoded; bytes 6-7 and 12-19 remain unidentified. In 456 levels of 195 files the
UV field holds NaN bit patterns (`0x7FFF`, `0xFFFF`) in the shipped records; these
are authored, not misreads, and the preview draws them at UV 0.

The previous reader found parts by searching for `.dds` strings and then guessed
each level's base and stride. Name fields keep stale bytes after their terminator
(a material reads `boxleather`, then `fabric_09.dds`), so the search invented
parts, split levels in the wrong place and fitted wrong strides to them. Across
the same files it decoded every level correctly in only 4,252 of 35,603 files,
left an empty level in 18,919 and produced 59.5 million non-finite UV values in
31,102. With the stated layout, all 35,603 files decode every level inside its
stated block, no level is empty, no file fails to parse, and the only non-finite
UVs left are the 14,344 authored ones. The Mesh Editor's no-op round trip, which
gates exact export, is now byte-identical for all 1,435 DLC files and for a
random sample of 1,000 base files, against 347 and 146 before; no file lost a
passing round trip. A stated layout that does not add up
(descriptors that do not fill their blocks, indices outside their part, blocks
still compressed) is refused. A payload without a consistent block table, such as
an owned fixture, keeps the searching reader. The Rust preview no longer writes
NaN into its document: it draws non-finite UVs at 0 and refuses non-finite
positions or normals with the part named.

This is full-corpus asset inspection plus source and owned-fixture evidence. The
executable's reader was not analysed, so that the game uses the block table is
inferred from its consistency rather than observed, and nothing was checked
visually or in game. The Python model preview, the native preview core and both
LOD0 topology writers still locate levels by searching, and neither LOD0 topology
writer rewrites the block table when LOD0 changes size.

PAC uses a sectioned `PAR ` container with metadata, submeshes, LODs, vertex
layouts, indices and accompanying material data. Supported PAM and PAMLOD
layouts provide static geometry; PAT has a bounded read-only geometry path.
Companion resources are part of the source identity and must remain attached
to the mesh they describe.

A PAM states where its geometry is, and the Python mesh reader now uses that. The
u32 at `0x3C` is the offset of the vertex data and the u32 at `0x40` the byte size
of vertices and indices together. With the counts of the part table, that size gives
the vertex stride. A read-only pass over every PAM entry of game `1.0.0.4090`
(2 January 2027, 54,735 entries, one of which is no PAM) found both fields in 54,728
files, and they give 20 bytes in each. Six older files (versions `0x12` and `0x16`)
have neither; their 20-byte records start right after the part table, which the range
of their indices confirms. Every file holds more data after the indices, which is not
decoded. The reader used to guess the stride from the length of the file where the parts
share one buffer. That guess misses 20 bytes in 317 of the files that state their size;
a comparison of the old and new reader found about 50 files that had opened scrambled
or not at all. This is asset inspection with owned-fixture tests. The game's own reader
was not analysed, and nothing was checked in game.

PAM parts in one shared index buffer count their indices from the part's own first
vertex. All 137 sampled multi-part PAMs of game `1.0.0.4090` do (offline check,
2026-12-21); none counts from the start of the file's vertex buffer. CDMW's combined
writers emitted file-wide indices until then, which scrambled every part after the
first on a full rebuild while Build Mod still passed.

LOD section order and metadata order are not interchangeable. Proven PAC
builders account for the file's lower-detail-to-higher-detail section arrangement
while maintaining the corresponding offsets and size records. A file that
renders once is not enough to establish that every later LOD/reload path is valid.

Read-only asset review on 2026-10-24, confirmed by `6cbd9bce` against game
`1.0.0.2976` (Steam build `25477059`), corrected the 2026-10-23 fixture-only
interpretation in `8bbb2751`: the declared LOD count does not identify LOD0's
physical section slot. Three inspected three-LOD game PACs retain slots 4/3/2;
the earlier count-only change made them load empty. Readers, descriptor-prefix
validation, cloth LOD inspection and supported edit/rebuild paths now distinguish
reserved slots from the count, while retaining compact authored layouts.

Of 150 sampled PACs from package `0009`, 147 declared four LODs and three declared
three. Detailed checks on 33 models retained byte-identical no-edit output.
Six bounds-expanding edits preserved lower-LOD positions within quantization and
packed skin/normal/UV records. The three real three-LOD models also passed full
rebuild and exact LOD0 face-deletion readback with lower sections retained.
CDKit 0.3.0 independently read the selected source/edited geometry counts and
the three topology outputs. Two-LOD coverage remains owned-fixture evidence.
PAMT and re-read selected payload hashes were unchanged; PAZ size/timestamps were
unchanged, without full-container PAZ hashing. These are headless asset and writer
checks, not packaged viewport appearance, cloth simulation or in-game acceptance.

Exact authoring is selected by format, LOD and operation. The proven exact
topology path is LOD0; lower LODs are not granted arbitrary topology editing.
Other constrained operations can preserve or deliberately update validated
records across multiple LODs. The final writer remains authoritative for each
operation.

The optional [PAC shape transfer](../cdmw/modding/pac_lod_shape.py) moves
original lower-level vertices using coincident LOD0 positions, a whole-part
affine fit within packing precision or closest-face displacement interpolation.
On the adult Great Dane, all 1,965 LOD1 body vertices matched source positions.
Only 73 of 827 LOD2 body vertices and none of the 167 LOD3 body vertices matched.
A local reshape and a supplied dog mod both retained the four original triangle
counts, skin weights and guide data after transfer and reparse. Interpolation
is approximate. In-game deformation and shading remain unverified.

In 37 dog PACs with guides under the base package 0009 dog directory, bit 15
was set and the first guide index stream listed every point in order. The
ordered guide groups reproduced that stream. These are spline chains, including
streams whose lengths happen to divide by three. The reader retains these
indices separately and checks ordinary triangle streams as before.

PAC island exclusion can follow exact retained UV and skin records through
simplification, including movement within the matching preceding-LOD vertex's
incident neighbourhood. Each vertex must agree on inclusion, and the matching
preceding component must be consistently mapped. The movement limit is the
matching vertex's longest incident edge, measured from that vertex or a directly
connected neighbour. A neighbour's longer edges do not enlarge the allowance.
Conflicting records, mixed inclusion and movement outside that local bound
remain refused.

Reviewed on 2026-10-21 against `1b2cea2e56e7` plus the scoped island-mapping fix.
Owned fixtures reproduce the LOD3 corner failure. A retained copy of
`cd_m0001_00_de_phm_ub_11002.pac` (SHA-256
`a2bf53e967398f4f6c74c3c2da65525f689ecc9bd87ebc2da515d3281fb5862c`)
confirmed all six islands of `CD_PHM_00_Belt_0281_00_01_01` can be excluded
individually across four LODs, with only the expected triangle indices changing.
The source copy remained unchanged. This is source, fixture and retained-asset
evidence; packaged, visible-UI and in-game behaviour were not checked.
The [island mapper](../cdmw/modding/mesh_islands.py) and its
[focused tests](../tests/test_mesh_islands.py) own this bounded correspondence.

Exact PAC LOD0 **Remove Doubles** retains original-relative vertex and face
lineage, original donor skin/cloth records, bounds and opaque data. The native
result is composed before geometry/history commit, and Finish must pass the
existing exact serializer. Review scope: 2026-10-21, `1fe43bf7` plus this scoped
native cleanup/writer change. Changed weights, missing or stale lineage,
unsupported layouts and unrepresentable output remain refused.

The supplied `cd_phw_00_ub_00_0163.pac` (SHA-256
`7ef0e06838ac0380bdb3a05a2b12cdff19a4853d3f4f4953d830d7dc87d9f41e`)
stores four byte-identical geometry payloads. Compacting LOD0 alone was correctly
blocked because a lower LOD would outrank it. Cleanup can synchronize independently
stored copies only after proving identical complete payloads, descriptor counts
and vertex/index splits. Output checks cover all rewritten payloads and counts;
distinct lower LODs retain the original rank guard and byte-preservation checks.
The supplied asset passed Undo/Redo, Exact Finish, PAC reparse and loose-package
creation for part 3 (917 to 817 vertices) and all five parts (3,522 to 2,915 vertices).
Surviving skin/cloth and tangent/handedness bits, source bounds and the input ZIP
were preserved. This is source/native, headless and supplied-asset export evidence;
packaged visible UI, animation and in-game behavior remain unverified.

Viewport tangents (reviewed 2026-11-21): Browse previews and the Mesh Editor now
light 40-byte PAC vertices with the stored tangent frame instead of a UV-derived
one. The decode reads the signed 16-bit lane at record offset 6 and bits 0-9 of the
packed normal at offset 16 as the bitangent, and bit 31 as handedness, giving
`T = sign * (B x N)`. This matches the stored-vector model in
`tools/pac_midpoint_derivation_study.py` (`stored = normalise(cross(normal, tangent) * handedness)`).
Other layouts, edited vertices whose UVs change, and generated geometry keep
UV-derived tangents. This is source and synthetic-fixture evidence only; whether
normal maps now match the game on mirrored or seamed parts has not been checked
in game.

Free Edit is a separate non-exact interchange output. Its new OBJ-based package
does not confer unrestricted PAC/PAM/PAMLOD writeback. Importing geometry from
OBJ, glTF/GLB, DAE or the configured Blender FBX route also does not establish
retention of every game-specific vertex or physics field.

A PAC states how many parts it has, and nothing found so far fixes that number.
After the flags, the LOD count and one vertex and one index offset per LOD, the
metadata holds a u16 part count and that many records: two length-prefixed names and
a descriptor of `40 + 6 * n` bytes, where `n` (byte 35) is how many LODs the part
stores. A part that skips the last LODs therefore has a shorter record, which a reader
that searches for descriptors does not notice. Each LOD section holds the vertices and
then the indices of all parts in record order. Read-only inspection on 24 December
2026 with game `1.0.0.4090` read the count of 13,048 shipped PACs: up to 69 parts, and
up to 44 in player armour. The executable's part loader uses the count as its loop
limit and compares it with no maximum; the material and drawing code after it was not
read. No part name was found in the matching HKX or prefab of the armour examined.
The `.pac_xml` has one material wrapper per part in every `ModelProperty`.

**New part** in Mesh Editor (experimental) uses this layout: it appends a copy of a
game part at every LOD, with a wrapper in every `ModelProperty`, and the replacement
writers then replace the copy. Existing records, vertices and indices keep their
bytes. Checked with owned fixtures and with `cd_phm_00_ub_00_0054.pac` (20 to 22
parts), read back by a separate sequential reader. Whether the game shows an added
part has not been tested.

Mesh Editor replacement materials use the exact PAC sidecar part binding rather
than the binary material label. Repeating bindings in distinct `ModelProperty`
indices are separate variants; selected changes preserve each variant's unrelated
parts. True shared owners, duplicate bindings within a variant and ambiguous
property indices remain refused. Reviewed on 2026-10-21 against `fc18bc78cc14`
plus the scoped replacement-material correction. Owned fixtures cover label/case
differences, shared-owner refusal, variant matching and restoration. Bounded
read-only preparation with `cd_phm_00_hel_0010.pac` and the supplied textured helmet
GLB generated DDS and a sidecar retaining all five property variants. This is
source, fixture and asset-preparation evidence; packaged, visible-UI and in-game
material appearance remain unverified.

Reviewed 2026-12-25 on game build `1.0.0.4090` (read-only archive inspection and rebuilt
copies; no game observation):

- The declared LOD0 is the model even when a lower LOD holds more faces. Two shipped files
  do (`owlent`, `gimmickchain_05_10m`), and an edit can delete most of LOD0. The reader and
  the preview no longer rank LODs by face count while LOD0 has faces, which replaces the
  "a lower LOD would outrank it" reason above.
- A u16 part count stands between the per-LOD offset table and the first part record. A
  record added elsewhere, or without raising the count, is not part of that list. Reading
  part names forward from there is exact. The older backward search cut a name when one of
  its characters equalled its distance from the end, which needs a name of about 48
  characters or more.
- 4,823 of 13,393 `.pac_xml` files list each part once per colour variant, in one
  `_subMeshResources` vector each. Only 15 repeat a name inside one variant, where it stands
  for several parts.
- Coincident PAC vertices can follow different cloth guides where layers touch, so equal
  positions do not identify one binding.
- [Part rebuild for one file](../cdmw/services/mesh_single_file_rebuild.py) writes a part
  whose new vertices the exact writer cannot trace from its own records, with the edited
  mesh at every stored LOD. PAM keeps its own LODs in a separate PAMLOD, which is a
  different file. In-game appearance of rebuilt parts remains unverified.

Sources: [mesh parser][mesh-parser], [exact capability rules][authoring-capability],
[PAC builders][pac-builder], [topology builder][pac-topology],
[PAT reader][pat], [Mesh Editor output notes][mesh-editor].

### 5.2 Skinning: palette slots are not bone indices

In the proven 40-byte PAC vertex layout, the fields at bytes 20 and 24 each
pack three 10-bit influence slots. Six byte weights begin at byte 28. A slot
addresses the mesh's bone palette, whose hashes must resolve against the
selected PAB skeleton. Reading these fields as four byte-sized bone indices
produces plausible-looking but incorrect bindings.

Cloth-bound records use some lanes differently. When byte 39's low six bits
equal 63, all six packed slots are skeletal. Below that value, only the first
four are skeletal; two packed slots and two half-float lanes at bytes 12–15
address cloth guides. The weights at bytes 32–35 then have separate cloth
meaning. They must not appear as invented named skeleton influences.

A rigid attachment has one full-weight slot, and its palette can be a single
entry. A helmet, glasses or a mask names the rig bone it follows there (`Bip01
Head`); a weapon names its own embedded `B_Weapon_` root, so its attachment
comes from prefab/socket context. The palette has to be read in place by
sequential decoding: a search for runs of bone hashes needs eight entries to
tell a table from chance, and embedded collision data alone produces dozens of
longer runs that are not palettes. On the 6,687 PACs under
`character/model/1_pc` (installed post-DLC game, 2026-11-11, source `6e2c51b88`
plus that day's change), the in-place read and the search agree on all 4,805
models where both give a rig, and the in-place read alone resolves 269 more,
each with every vertex slot inside its palette. 1,305 stay unresolved: 805 embed
bones of their own (a weapon's palette names its embedded root), 481 have a
metadata layout that is not decoded, and 19 name bones no indexed rig has.
Across all 13,307 PACs the skeleton resolver names a rig for 890 models it
refused before (265 player, 625 creature, mount and object), each through a
prefab descriptor or a rig in a folder above the model. A palette shorter than
eight entries does not select a rig elsewhere by itself: `B_Weapon_0001` is in
one creature's rig and `Bone001` in a carriage's. Conversely, a matching filename
does not prove that a smooth-skinned mesh belongs to a particular rig. Related
character races can share the principal PHM, PHW or PTM skeletons; resolution
must be demonstrated by the palette.

The 2026-10-30 Body & Face Finder investigation confirmed missing shared-rig inputs
for dwarf/goblin heads and missing `_nude_<variant>` descriptors for creature bodies.
The resident worker now follows those descriptors within the existing dependency
bounds; an added family descriptor supplies skeleton references only. Valid head
descriptors without shape references preserve source geometry, while malformed XML
and unresolved declared shapes still fail. Focused synthetic regressions and 28
concurrent thumbnail jobs against the installed post-DLC archives passed with these
source changes on baseline `a08470eba146`. PAMT content hashes and PAZ size and
modification-time metadata remained unchanged. This is preview-rendering evidence,
not packaged-release or in-game acceptance.

These are supported authoring limits for the inspected layout, not a claim that
every stored game record has at most six influences. Untouched records can retain
extra raw influence data. The authored import mapper refuses more than six
influences, but the lower-level ordinary-record packer still selects the strongest
six in other call paths. Retained cloth records reject more than four; the full
topology rebuild can instead clear donor cloth lanes and use an ordinary record.
Those are separate weight-loss and physics decisions which a shared import policy
must expose explicitly.

**Conclusion:** The reader and writer must use the same proven layout, preserve
protected lanes, and reject unresolved or unapproved excessive influences.
Agreement between two implementations is not useful if both use the same wrong
offsets.

Mesh Editor **Import Replacement** now retains authored GLB/glTF influences for
compatible PAC targets. Used joint names must resolve uniquely into the captured
target palette. Matching known joints must retain their hierarchy and establish
one conversion into the game rig's bind space. A common inverse-bind conversion
is accepted directly. Blender's per-bone local-axis changes are also supported
when noncollinear rest-joint centers prove one proper rotation, positive uniform
scale and translation. Unused foreign joints do not require palette entries;
unused matching game joints still participate in the compatibility proof.
Unknown used bones, incompatible frames, unsupported layouts and excessive
influences are refused; foreign-rig retargeting remains unavailable.
PAC output quantizes weights to its byte representation. Unskinned replacements
retain donor-weight transfer. Create New Item now preserves compatible authored
skin before conversion using the same proof, starts in game bind space and offers
explicit per-part preservation, four/six-influence reduction and named template/body
transfer. Reduction, donor filtering and byte quantization have separate reports.
Preservation failure cannot initiate transfer. Free Edit's OBJ output does not retain a rig.

The initial authored-weight route was reviewed on 2026-10-21 against
`277b82ccc786` plus the scoped authored-weight patch.
The [mapping service](../cdmw/services/mesh_replacement_skinning.py) and
[owned regression fixtures](../tests/test_mesh_replacement_imported_skinning.py)
verify joint-to-palette mapping, bind-space conversion, serialization and reparse,
history, repeated imports, and the actual neutral Rust-host import/Finish handoff.
The [material UV checks](../tests/test_scene_gltf_uv_bake.py) cover weight retention
through texture-driven vertex reordering and seam splits.
The Blender bone-axis correction was reviewed on 2026-10-21 against
`a7ca7e498ab4` plus the scoped compatibility patch. The
[bind-frame checks](../tests/test_mesh_replacement_bind_frames.py) cover changed
local bases, a single used joint, neutral-coordinate PAC serialization, and
refusal of changed hierarchy, changed unused known joints, reflection and
degenerate rest centers. The two authored-weight test files passed together
(21 tests). This is source and executable fixture evidence, not game proof.

Inspection of the supplied Rosa Cassius Blender/GLB pair found matching garment
geometry and all 448 named joint parents. The source has up to nine influences
per vertex; the GLB keeps four, affecting 5,469 original garment vertices and
discarding up to 32.86% of a vertex's original weight before renormalization.
An analytical strongest-six preparation would still affect 1,465 original vertices,
remove up to 12.93% of a vertex's weight, and remove over 5% on 61 vertices. Those
figures measure source reduction, not output quantization. CDMW's authored-skin
reader retains the weights actually present in the GLB. A separate ordinary-record
packing check found a maximum individual weight change of 1.345 percentage points;
the byte writer reserves a nonzero byte for each retained positive influence.
Neither result establishes deformation quality. The
rest-joint centers match the installed PHW skeleton within 1.1 micrometers after
one common transform, despite differing local bone axes. Blender 5.1.1 read a
file saved by 5.2.45, so this establishes the inspected geometry/rig data, not
complete newer-version feature or source-material parity. The GLB contains eight
embedded PNGs; its source armour materials reference external DDS files that
were not supplied alongside the Blender file.

Installed item tables, English localization and prefab references resolve the
reported **Elegant Carmine Leather Armor** to five PACs. Its primary
`cd_phw_00_ub_00_0170.pac` has 93 resolved palette entries, but lacks the GLB's
used `Bip01 L Thigh_Side` and `Bip01 Neck` joints. Preparing the complete GLB
against that exact PAC correctly refuses the missing palette bone without
changing the live mesh revision. A matching whole skeleton therefore does not
establish compatibility with a single equipment PAC. Asset provenance for this
inspection is the primary PAC SHA-256
`dacc5740226f21d075535ee54a4ebd690294b9ec920b653163b79624cab9dafa`
and PHW PAB SHA-256
`1686637e26ecde30943cb6519178b6efc8bcc40f4c5c053ea7620c1ba6621605`;
Steam's installed app manifest reports build ID `25477059`. This is installation
metadata, not a runtime executable or in-game check. The selected PAB resolved
with palette confidence; exact appearance/variant consumers remain a separate
question. The five item PAC palettes together still lack Neck, which is the sole
influence on the imported 337-vertex `Main_submesh3.001` part. A bounded scan of
45 primary PHW torso PACs in the selected archive found no complete 51-bone match;
this is not a search of every possible target asset.

The 2026-10-21 investigation also verified that the matching PHW nude body is not
a complete skeleton palette: it lacks Neck and R UpperArm used by this outfit.
The current [body donor filter](../cdmw/services/new_item_skinning.py) removes
unsupported influences and renormalizes partially supported rows before excluding
faces with zero-supported vertices. Against the selected armor palette this
changes 3,119 body rows and leaves 5,228 rows with no supported influence, before
garment transfer. A 128-vertex-per-part closest-triangle sample against the filtered
usable donor measured a 0.363 m p95 and 0.435 m maximum for the rigid pelvis-bound
part. These are sampled surface distances, not transferred-weight or animation
results. They support explicit donor selection, region review and preservation
of intentional rigid weighting instead of an automatic whole-outfit substitute.

A bounded metadata-only palette experiment on an owned copy appended the two
missing existing PHW hashes at slots 93 and 94. Sequential decoding located the
count at byte 27,570 and the following bounds/volume trailer at byte 27,944.
Inserting eight bytes required the metadata size and eight absolute LOD stream
pointers to grow by eight. All four geometry sections remained byte-identical;
all parsed LOD parts, original influences, guide data and embedded-volume
semantics remained unchanged. Independent decoding of a standalone weight record
resolved both appended slots. Full-GLB replacement preparation then succeeded
against this copy without publishing a live edit.

The 2026-10-21 implementation adds a [semantic palette writer](../cdmw/modding/pac_palette_extension.py)
for bounded decoded 3/9 layouts and a source/PAB-bound extension contract. It
preserves old slots, uniquely resolves appended existing identities, relocates all
LOD streams, and rejects malformed or undecoded metadata. The
[New Item validator](../cdmw/services/new_item_variants.py) retains palette equality
unless the exact contract authorizes the appended identities; it checks every LOD.
Replacement output, history and versioned drafts retain that intent separately
from original archive bytes. Extending this list does not add or modify PAB bones.

A complete seven-part primary from the supplied four-influence GLB was written
with 95 entries, imported
materials and inherited template physics disabled. Independent decoding of every
stored skin record verified both appended slots across four LODs; matched source
rows retained their named influence sets with maximum byte-weight change of
1.345 percentage points. Lower LODs compact/reorder source vertices, so the
comparison matched final positions rather than assuming identical vertex order.
The supplied GLB/Blender hashes and all 34 available PAMT fingerprints stayed unchanged.
This is final file-level output evidence. Source-owned tests cover strict refusal,
all-LOD relocation, authored New Item import, reduction, donor loss, selected donor
surfaces, hidden companion slots, history and draft reopen.

A separate unapproved six-influence Blender/GLB candidate was then exported directly
from the original Blender vertex identities, with the supplied GLB's embedded
material/image graph retained. Position-only restoration was rejected because
coincident source vertices have different weights. Deterministic reduction affects
1,465 original vertices; 61 lose over 5%, with maximum removed mass 12.93%. It still
needs only the same two extra palette bones. Complete 95-slot six-influence primary
output also passed independent all-LOD checks, with maximum byte-weight change
1.892 percentage points. The review copy, loss-hotspot CSV and output are preparation
and file-level evidence; original inputs stay unchanged.

The authorized rendered follow-up produced **60 Rust D3D12 captures** on the Radeon
RX 9070 XT: seven controlled PAB joint poses and three full-decoder PHW PAA frame
samples, comparing the exact written four/six-weight LOD0 PACs with the original
nine-weight Blender geometry from two views. All motion tracks matched the same PHW
PAB hashes; bind reconstruction error stayed below 4.19e-6 in matrix elements. Shared
camera/framing and exact generated DDS base/normal pixels were retained. The sampled
walk's symmetric nearest-vertex p95 error decreased from 2.63 to 0.44 mm; the crouch
sample decreased from 4.95 to 1.02 mm. This metric does not establish source-vertex
correspondence or triangle-surface error. A separate comparison using original
surface vertex IDs, excluding one unused vertex, still measures up to **10.5 mm**
displacement from six-weight reduction in the raised-arm stress pose. The 61 vertices
losing over 5% still need artist approval. The material presentation is common
imported glTF appearance; PABC/body masks, inherited material auxiliaries, body
clipping, simulation, full playback and lower-LOD deformation are not qualified.

Bounded static analysis of build **1.0.0.2976**, executable SHA-256
`57da440d72f4db974f25fef047cf84c4dadd999a88cb2a3c5af4c9bd67fde1e7`,
confirmed the current metadata loader at `0x142C619E0`, counted-palette read at
`0x142C6505B`–`0x142C650CE` inside `0x142C63D60`, and bounds/volume reader at
`0x142C65110`. The palette is a u16 count followed by u32 hashes, stored at model
offsets `+0x88`/`+0x90`. Binding work at `0x142CD53B0` sizes a u16 remap to that
count and binary-searches skeleton hashes, with explicit 1,024-entry/index bounds.
Unresolved hashes fall back to bone zero in that engine path; CDMW requires unique
resolution before writing. The remap-resource path jumps from `0x142C6AA30` into
`.xtls` at `0x1508E2CF0` and prepares a resource using the captured count. Seven
complete bounded bodies, 3,308 instructions, matched independent PE/Capstone
decoding byte for byte. REA's automatic provider analysis timed out; the confirming
exports came from an isolated read-only Ghidra project copy without full analysis.
Older source-comment addresses are interior instructions in this build and were
not treated as current function entries.

Palette extension remains an experiment. Since 2026-11-11 Mesh Editor Import
Replacement offers it as the opt-in **Add Bones to Model (Experimental)** weights
choice for existing skeleton bones a model uses but the target palette lacks; the
default and the recommended **Move to Parent Bones** choice leave the palette
unchanged. Final resource stride, matrix allocation/upload, draw/shader/partition and
special-physics consumers remain unqualified. Source six-influence approval,
selected PABC/companion appearance, full motion playback and game acceptance remain open.
No packaging, installation or game launch was performed for this implementation.

**What the Mesh Editor's Rig tools do inside this boundary (2026-11-25, source at
`fbe8bc48e`).** The Rig page's palette-aware list, diagnostics, touch-up brush, cleanup,
reference transfer and display-only pose test all work in palette-slot space and add no
palette entry. A bone is editable only when the PAC's resolved palette stores it; a `.pab`
bone outside it is listed with the reason and refused. Each row is packed to its own
vertex's capacity (six, or four on a cloth-bound record), summing to exactly 1 and holding
at least one bone; adding a bone to a full vertex is refused. Original parts keep the
exact-PAC record proof (fingerprints by original vertex identity, with a row outside the
40-byte record contract rolling the edit back), and imported replacement parts take new
six-lane records edited as working rows. A worn set keeps one palette per PAC: a bone is
editable when any piece stores it, each operation runs against that piece's own palette,
and diagnostics classify each piece against its own records. Weights that move between
meshes (mirror, symmetry, reference transfer, donor PACs) are matched by bone name; a
bone the receiving palette lacks is dropped and reported, a vertex left with no usable
bone refuses the edit, and an outside donor whose palette does not resolve against this
mesh's skeleton is refused. Nearest-surface sampling refuses a selection whose 95th
percentile distance to the donor exceeds 5% of the donor's bounding-box diagonal. The pose
test is separate from deformation in the game: posed positions are CDMW's own skinning of
the bind rig, written only to a display-only `rig-pose.json`; the working mesh, Finish,
exports, drafts and Blender Bridge packages keep the bind pose. Clips from
the loaded archives or from disk play through the Mesh Editor's preview clip parser
(only tables owned by the PAB's bone hashes; section 7) without the game's animation
graph, blending or physics, and the six built-in test poses
are rule-based bone turns, never sampled clip frames. Evidence level: source and
owned-fixture tests (6 / 4 caps, record proof, worn sets, draft and `.cdmwproj`
reopen, bind-pose output), headless Rust UI construction, and one background Blender
5.1.1 run for the Weight Paint start (section 5.6). Remaining limits: no recorded run on a
real game garment, no visible-window check of the full Rig page, no packaged build, and no
in-game observation that edited weights, a posed preview or a transferred donor row deform
as the preview suggests.

Sources: [skinning research][modding-notes], [weight writer][mesh-skinning],
[real-layout regression entry point][skin-tests].

### 5.3 PAB bind transforms and appearance variations

The fixed PAB reader retains hierarchy, bone names/hashes and four row-major
matrices per bone: global bind, inverse global bind, local bind and inverse
local bind. The latter pair are not disposable copies. In the inspected layout,
`localBind * parentGlobalBind` reproduces the global bind transform.

PABC appearance records and morph-target PAMT resources affect the presented
character, including shared head/body relationships. The appearance pipeline
retains the resolved authored bone indices so a head override does not reset
body bones it never authored. Restoring neutral geometry and reversing
interchange coordinates must retain the relevant source transforms and each
mesh's own palette.

PAC vertices are stored on the skeleton's bind pose. Applying its PABC appearance
moved some vertex by 3 to 16 cm in 26 of 28 sampled Kliff (`phm`) pieces (offline
check on `1.0.0.4090`, 2026-12-21). An interchange file that holds the displayed
vertices must therefore rest its rig in the displayed shape as well; otherwise a
reader applies the appearance a second time. CDMW's exports do so since that date, and
an import decides from its rig's rest joints which shape it is in.

Reviewed 2026-10-28 (archive inspection of the installed build, executable
SHA-256 prefix `57da440d`): a face's runtime shape is its head's skeleton
variation. Each customization file (`.paccd_xml`) holds `DecorationParam`
values (colour, tattoo, makeup), `MeshParam` choices that index
`customizationmeta/meshparam_example_*.xml`, and a `Bone` block. A mesh-list
`MeshSet` names its `.pabc` with `UseSkeletonVariation="True"`; for Kliff's
default head the prefab names the same file. All 461 shipped `.pabc` files
parse (239 under `head/`, all version `0x34`).

A head's `HeadPrefabData` names its `SkeletonVariationName` and a
`MorphTargetSet` (`FacialBlendShapeSet`, beside the emotion and facial
animation sets). The PAMT targets are 52 or 53 ARKit-style expression shapes
(`eyeBlinkLeft`, `jawOpen`, ...), not identity shapes. Of 350 head prefabs
with a `.pabc`, 142 are not named after a `.pac`: they reuse another head's
mesh, and 124 of them with a different `.pabc` than the mesh's own prefab
(Kliff's alternate heads, and goblin and dwarf heads built on human meshes).
Over all 287 head PACs, CDMW's export appearance step applied a `.pabc` to
216, moving vertices by a median 1.2 cm and at most 13.4 cm on heads about
19 cm tall; 29 resolve no `.pabc`, and 42 (goblin, orc, dwarf and some
monster heads) stop because several skeletons score equally. Archive export
uses the `.pac`'s own prefab, so the 124 reused-mesh shapes are reachable
only through Character Finder's appearance preview.

The game also defines bone sliders: `boneparam_example.xml` has 183 (129
translate, rotate or scale Head bones; the rest are body and hair) and
`bonecontrol_example.xml` has 309 weighted controls. `BoneData` index is the
slider index times three plus the axis. Only 42 of the 1,413 shipped
customization files fill `Bone`, and all 42 carry the same values: every
translate axis 125, every scale axis 99, rotations 255. Khione95's Character
Creator plugin edits only the mesh choices and 250 decoration values, and
re-swaps the head so the game applies its skeleton variation.

Reviewed 2026-11-01 (archive inspection of the installed 2.04.03 build; no
game observation): equipment can reshape the wearer's skeleton through
`character/descriptors/boneoffset/boneoffsetsample.xml`, one base-game file
with no DLC copy. Its developer comment says that when a skinned mesh is
equipped, the listed bones move by the given `Rotation` (degrees),
`Translation` (metres) and `Scale`; most rows set `IsCharacterSpace="false"`.
The file has four sections:

- `BoneOffsetByPrefab`: 34 `BoneDesc PrefabName=` entries, optionally naming a
  `Skeleton Path` `.pabc`. Thirty name a prefab that ships; the others are dead.
  Several entries are commented as compatibility fits of an outfit to Damiane or
  Kliff, such as Spine1 at 0.8 x 0.85 for the Skullknight upper body on PHW. One
  keys a nude-like name (`p8_phw_00_nude_00_0001`) with no matching prefab.
- `BoneOffset`: 11 named `Tag` profiles, selected by a prefab's
  `_boneOffsetTag`. A byte search finds `Chest01` (chest bones turned about 10
  degrees) in 65 prefabs, mostly PHW upper bodies, and `WideShoulder01` in 97,
  mostly PHM cloaks; 16 of each are the combined `Chest01_WideShoulder01`. The
  rest move mount reins and rider binds.
- `FootOffset` heel sets, plus an `EditableBoneList` of 37 body bones.
- `IgnoreReceiveScaleBones`: the main limb, spine, head and finger bones,
  presumably those that do not inherit a parent's scale.

Elements close with `</>`. New Item copies a template prefab's `PrefabName`
entry to the item's renamed prefab, and item-package composition merges the
file per entry (`cdmw/core/bone_offset_table.py` and the native composer). Fit
and preview still use bind or PABC poses without these offsets.

Observed in game 2026-11-01 (one attended session, game 2.04.03, the table
served as a loose file by DMM's runtime; the game log showed no new data
error): a served table is honoured. Kliff's head grew when the empty
`phm_00_nude_01_0002_macduff` entry was given `Bip01 Head` at 1.5, so an
entry keyed on a character's nude prefab reshapes that character. His left
forearm thickened from a new entry keyed on his always-worn inner top
(`cd_phm_00_ub_inner_0054`), so new keys for shipped prefabs work too.

A second attended session the same day keyed `Bip01 R UpperArm` (1.6 on bone
y/z) on his always-worn gloves (`cd_phm_00_hand_inner_0054`). The shirt's
right sleeve grew over the upper arm, which the gloves do not cover: while
the keyed prefab is worn, its offsets move the shared skeleton, so every worn
mesh follows. The forearm and hand below did not visibly grow, consistent with
those bones being listed in `IgnoreReceiveScaleBones`. Equipping a chest armour
hid the inner top and gloves and both offsets disappeared; taking it off
restored them, so an entry applies only while its keyed prefab is loaded and
is re-evaluated on equipment changes. Still unproven: keys for a prefab that
only a mod provides, the rotation order, and which entry wins when two worn
prefabs set the same bone.

Saves (`%LOCALAPPDATA%\Pearl Abyss\CD\save\<id>\slotN\save.save`) are a
128-byte `SAVE` header (version 2, uncompressed size at `0x12`, payload size
at `0x16`, a 16-byte ChaCha20 nonce at `0x1A`, an HMAC-SHA256 at `0x2A`)
over a ChaCha20-encrypted lz4 block. The key derivation published in
NattKh's MPL-2.0 save editor decrypted three local slots with matching HMACs
(read-only, in memory). Each holds `CustomizationSaveData` with `_meshData`
and `_decorationData`, matching the 16 mesh and 250 decoration values above,
and `_customizationAppearanceIndexKey` and `_nudeAppearanceIndexKey`; no
bone-slider field name appears. The decompressed stream opens with a schema of
99 classes; `CustomizationSaveData` is `_meshData` (uint8 array),
`_decorationData` (uint8 array) and `_version`. The player's top-level block is
a field mask, 16 mesh bytes, 250 decoration bytes and the version (287 bytes).
In the three local slots every mesh byte is `0xFF` (the slot default) and one
decoration value is set; no other block with that layout occurs, so a
mercenary's nested `_customizationSaveData` is either absent there or laid out
differently.

Character Creator 9.1.16 does not write its look into the save: a test save
made after changing Kliff's look still stores every mesh byte as `0xFF`, and
the plugin's log shows it rebuilding Kliff from its own files on each load
("Kliff mesh 1: 255 -> 99"). Its `bin64\CharacterCreator` folder holds the
look as plain text: `profile[_damiane|_oongka].txt` (`mesh <slot> <option>`,
`decoration <index> <value>`), `identity*.txt` (gender, race, height %,
movement) and `menu.txt`, whose `mesh <slot> <Kliff option> <race> <shown>
<icon> <prefab> <Damiane option> <Oongka option>` rows turn an option into a
game prefab (Kliff's head option 99 is `cd_phw_00_head_00_0111`). The editor's
on-screen numbering ("Head 15") is not the stored option. Its F6/F7/F8 editors
change appearance only; the played character stays Kliff. The owner observed
in game that Damiane's profile does not reach the real Damiane once she is
switched in with Crimson Live Edit, although the log shows the plugin writing
a separate Damiane controller; only Kliff's profile is confirmed to match the
played character. Open: which side drops the Damiane look, a save whose
look was changed at a Barber Shop, mercenary customization blocks, the
meaning of 125, 99 and 255, and a visible comparison against the game.

Reviewed 2026-11-03 (installed-file inspection and local import checks; no mount
or game observation): Create New Item's private DMM reader sees Character Creator
Enhanced 9.1.30, Female Armor Fit 1.0.9 and Female Armor Module 3.1 independently.
Fit declares 1,130 female-body replacement rules and supplies 868 PACs; Module's
491 rules resolve to 438 distinct models against the loaded game, including exact
subpart prefab references absent from PAPPT. Creator supplies 78 PACs. These are
file inventories, not runtime compatibility assertions. A Fit upper-body model
was imported with declared game textures and its source PAB joint identity.
Following the mod author's 2026-11-03 guidance, installed models and textures are
preview/fitting references only and are excluded from item recipes and exports.
The author confirms that CC changes Kliff's body, not his equip identity; new-item
wearer choices are written into the item itself. Original game parts can reuse
FAF/FAM rules; custom parts do not automatically inherit them. CDMW emits no
additional fitting rules for existing parts, and DMM exports register new parts
with additive PAPPT intents instead of replacing the shared table. Source guards
check installed-file updates when preparing references. Owned-fixture tests cover
reference isolation and output contracts; no game acceptance is claimed.
The current-profile format and ASI behavior were not validated; the existing
9.1.16 profile-reader boundary above remains unchanged. See the
[installed-model contract](../cdmw/ui/new_item/README.md#installed-character-models).

Reviewed 2026-10-28 (archive inspection, source): orc, dwarf and goblin heads
tie the human and several creature rigs on every palette bone. Every prefab
descriptor in a `character/prefab/1_pc/<NN>_<family>` folder names one rig
(`phm_01.pab` for the men's families, `phw_01.pab` for the women's), and
settling the tie with that answer let all 42 previously refused heads take
their `.pabc`, moving vertices by a median 4 cm. Export can now take the
appearance component's own prefab, so Kliff's alternate, young and old heads
apply `cd_phm_macduff_head_0008.pabc`, `cd_phm_macduff_young_head_0001.pabc`
and the like instead of the shared mesh's default. These are export-summary
and geometry checks, not an in-game comparison.

Reviewed 2026-10-28 (plugin files and log, archive export; Character Creator
9.1.16): `menu.txt` also has `base <gender> <race> <customization> <body>
<scale> <head> <head scale> <hair>` rows. The log shows the plugin building
Kliff from the identity's base row first (female human: Damiane's body and
`cd_phw_00_head_00_0111`, body scale 0.94 times the +12% height = 1.0528) and
then applying the profile's slots. Slot 5 rows repeat the head list and the
plugin keeps it matched to the head; what it changes is unknown, so export
reports it without using it. Body & Face Finder's Kliff export resolved the
owner's look to body, head, hair and beard prefabs through the archive worker.
The head applied its own `cd_phw_00_head_00_0111.pabc` (209 of 210 records)
and `phw_damian.pamt`; the two eye PACs and the hair's `uptail` PAC resolve no
skeleton and are skipped. Not compared in game.

Reviewed 2026-11-02 (archive inspection of game 1.0.0.3446, source and owned
fixtures; no game observation): the PAB layout is closed. All 269 shipped files
(266 base, 3 dlc_01; 254 distinct) decode to the last byte and write back byte
for byte through `cdmw/modding/skeleton_writer.py`, and
`scripts/pab_corpus_check.py` re-derives the figures below from extracted files.
The fixed bone records are followed, by header flag, by an i32 per bone (0x10),
a u8 per bone (0x02) and one or three volume sets in the PABV record grammar,
each volume carrying a flags word under 0x04. Shipped headers use flags 0x17
(236 files), 0x1F (17), 0x15 (9), 0x07 (4), 0x05 (1) and 0x00 (2, which carry
one empty set). Bits 0x01 and 0x08 add no bytes, and what they mean is unknown.
The best-effort legacy scan never triggers on a shipped file.

- **Name hash.** Every one of the 23,454 bone hashes is the PA checksum of its
  case-sensitive name, the same function that produces the executable's
  interned `Bip01 Head` key (`0xA23A288E`).
- **Secondary parent (0x10).** It equals the hierarchy parent for 22,951 of
  23,308 bones and always names an earlier bone. Each of the other 357 names
  an earlier sibling under the same parent: both clavicles the neck beside
  them under the spine (the link 3ds Max Biped uses), the teeth the upper or
  lower jaw piece, the second tongue bone the first. It looks like a
  source-hierarchy link kept beside the flattened one; its engine use is not
  traced.
- **Core-bone flag (0x02).** It is set on every root and on 8,532 bones in all,
  in a rig such as `phm_01.pab` the locomotion chain, IK targets and weapon
  sockets (57 of 448; no fingers, face, twist or cloth bones), and never on a
  bone whose parent lacks it. The 1.0.0.3479 executable names a core-bone
  subsystem (`CoreBoneAnimationBuffer`, `CopyCoreBoneAnimationMatrix`,
  `CollectUnderRayOnlyCoreBone`), which fits a reduced set of bones copied
  for CPU-side queries; which code reads this byte is not traced.
- **Bind data.** Stored scale, rotation and position rebuild the local bind
  matrix for all but 73 bones, whose local matrices are sheared.

Skeleton edits are now possible within those findings. A child bone can be
appended after the last bone, with both bind pairs computed from a local
transform; the secondary parent defaults to the parent and the core flag to
zero. Appending changes no existing index or hash. That matters because almost
everything outside the file binds bones by hash or name: PAC palettes, PAA
tracks, PABC records and PAMT morph bones by hash; prefab sockets, the bone
offset table and Havok files by name. Inside the file, volume keys below the
bone count are indices and larger keys are hashes, so an append is refused if
a stored hash would fall below the new count. `.meshinfo` files sit under
object, level and tree folders and name no character skeleton. Renaming
recomputes the hash and the file's own volume keys, but the edit service allows
it only for bones added in the same edit, because a shipped bone's hash is held
by data the service cannot rewrite. Removing or reordering bones is not
offered, since both shift indices. A PAC can list a new bone in its palette
through the existing palette extension, checked against an edited rig in owned
fixtures. Archive Browser exposes appending as an Add Bones dialog (bone tree,
front and side outlines, single bones or chains in a character-space direction)
and as Export and Import Skeleton Edit JSON; both write a mod-ready loose
package. New bones have no tracks, PABC
records, volumes or Havok bodies, so they can only follow their parent
rigidly. None of this has been loaded in game: whether the engine accepts a longer skeleton, and what the secondary
parent and core flag need for a new bone, are open.

Reviewed 2026-11-02 (source and owned fixtures; no game observation): Create New
Item can now weight an imported model to added bones. Because equipment binds to
the wearer's rig, which the nude prefab's `SkeletonName` chooses, a per-mod copy of
`phm_01.pab` cannot isolate the bones; the edit has to change the shared rig. The
item package therefore stores the added bones as a recipe against the template's
PAB, the plan appends them to the installed file, and composition (including Send
to DMM) merges several items' `.pab` changes by bone name, refusing the same name
with a different definition or any change to a shipped bone. The owned-fixture
chain covers the edited rig, the PAC palette, a rig GLB with the added joint, the
package recipe and a two-item composition; an extracted `phm_01.pab` and `phw_01.pab`
also merged two edits in either order. Neither player rig has a dlc_01 copy: the three
DLC skeletons belong to a boss, a monster and a mount. Still open beyond the questions above:
whether a DMM mod that replaces the same PAB is common enough to need a warning
outside CDMW, and how added bones behave under animation once loaded.

Reviewed 2026-10-26 (archive inspection): humanoid characters under
`character/model/2_mon/cd_m0001_00_twofeet/` share bone names with the player rigs,
so an outfit's bone palette alone ties between `phm_01.pab`, the other player rigs
and the family's boss PABs, and palette scoring cannot choose. Each character's
`<character>_nude_*.prefabdata_xml` names its skeleton (`SkeletonName`) and a
skeleton variation PABC. The inspected humanoid bosses (orcumer, skullknight,
tarandus warrior, wellsknight, pgm) all name `1_pc/1_phm/phm_01.pab`, as do 77 of the
family's nude prefabs. A quarter of the family's 93 character folders have no nude
prefab, among them the rig-named `cd_m0001_02_phw`, `_06_pow` and `_10_pgw`. Shared
descriptor matching deliberately keeps a nude descriptor away from a differently
named outfit component (`ub` against `nude`); Fit to body reads the nude prefab only
to settle a palette tie. Which skeleton the game uses when a different character
wears such an outfit is not verified.

Reviewed 2026-12-25 (archive inspection, game 1.0.0.4090): horse armour, helmets,
horseshoes and stirrups under `4_riding/cd_r0002_00_fourfeet/cd_r0002_00_horse/armor/`
have no prefab descriptor of their own that names a skeleton. The horse body prefabs
name `r0002_00_horse.pab`, whose folder lacks the `cd_` prefix. The armour's palettes of
1 to 52 bones also resolve in the golem horse, and the shorter ones in the pig, llama and
other mounts, so neither the palette nor another mount's descriptor identifies the rig.
CDMW takes the rig that the model's own folder is named after when it holds the palette.
The same rule applies to the war robot's fists and tools. Not checked in game.

Sources: [PAB reader][skeleton-parser], [variation reader][skeleton-variations],
[appearance assembly][appearance], [bind-transform findings][modding-notes].

### 5.4 Morph & Refit

Morph work distinguishes authored shape changes from bind-pose and presentation
differences. Body-region decomposition requires proven correspondence. Equal
vertex counts alone do not establish matching topology, part names or ordering.
Regions whose correspondence is unresolved are skipped or refused instead of
being subtracted as if they matched.

Morph & Refit retains the body driver, selected garment parts, flexible/rigid
roles, regional masks, procedural or sculpted definitions and optional garment
corrections. Reset, Bake and saved fitting setups have different ownership
consequences. Transient preview deformation is not automatically a permanent
mesh edit, and a correction for one source binding cannot silently transfer to
another.

Reviewed 2026-10-23: explicit fitting-shape recovery is implemented in the native
command and authoring host. A user-selected unbaked PAC must match immutable source
vertex, triangle, UV and skin identity before selected included surfaces can be
previewed. Ambiguous lineage and derived selected vertices refuse restoration.
Apply/Cancel, Undo/Redo, cancellation, draft isolation, neutral-coordinate output
and Include exclusions have focused fixture and real authoring-host coverage.
The caller-provided test33 save was restored from its matching unbaked source and
produced the same fitted positions as fitting that source directly. Both paths
exported and reopened successfully; their independent reloads differ within PAC
position quantization. Both paths also pass when bundled product bytecode,
resources and native helpers are executed with an external test driver that
refuses product-source fallback. These are source/native, authoring and packaged
content checks. Normal-window interaction has not been exercised.

The same source work preserves broad Flexible openings during zero-Tightness
clearance repairs. Whole-surface orientation distinguishes a rolled hem from a
flat panel, avoiding a misclassification found by eight failing rolled-rim
reproducers. Plain/rolled, level/tilted, rotated and scaled fixtures now pass,
alongside rounded-cover regressions. In the caller-provided G03-B03 shirt/body
pair, the actual Fit, Bake and exact PAC export/reopen passed; maximum retained
hem-edge height movement in the reopened exports decreased from 6.17 mm with the
shipped helper to 0.84 mm with the source build. Opening-length refinement follows
a checked clearance solve and retains that pose if refinement cannot complete.
The candidate retains newly discovered contacts and the existing geometry and
clearance checks. This resolves two acceptance regressions found by comparing
the layered-waist and larger-body cases with the earlier helper.

The earlier source/native authoring matrix covers 30 garments across 14 bodies,
primarily at zero Tightness; it does not qualify every Tightness/Clearance sequence. With
explicit fitting roles, 231 combinations passed Fit, Bake, exact PAC export,
Finish and reopening; all four neutral-material views of each were inspected.
Another 119 refused geometry or clearance checks and 70 reached the existing
90-second caller budget. Every refusal or timeout retained the previous geometry.
These are coverage results, not proof that every pair fits.

The floral trim on `cd_phm_00_ub_00_0310.pac` requires **Rigid component** roles on
its separate decorative Parts. All 14 bodies pass with that setup, with each
connected trim piece retaining its shape. The all-Flexible trial distorted petals
in 13 accepted outputs; those outputs are superseded by the checked rigid-role
results. The earlier helper reproduces that distortion. Material names do not
automatically assign fitting roles.

Complex layered forearm refusals and some convergence limits remain unresolved.
One layered case still refuses with both the current and earlier free fitter,
although a superseded experiment found a valid fit; refusal does not prove
geometric incompatibility. Normal-window interaction was waived by the caller;
rendered inspection does not establish game behavior.

The authoring host now permits Morph & Refit after live Include edits. Binding
captures garment exclusions, and temporary fitting domains omit their surfaces
without deleting editable records or overriding user fitting settings. Whole-Part
and island exclusions remain fixed through body changes, fitting, Undo/Redo, Bake,
recipes and draft reopening. A fixture-backed real host sequence also passes
Include, Fit, exact PAC export and reopening with the excluded Part retained as
excluded output. Native snapshots and Morph drafts carrying this intent use
version 4; earlier supported versions retain their existing semantics. These are
source/native and exact-writer checks, also exercised against bundled product
code and helpers. The 390 owned editing/state scenarios pass across three fit
modes, including transformed geometry, sculpt, UV and topology edits, local
influence, exclusions, drafts, recipes, Undo/Redo, Reset and Bake. These do not
establish game behavior; outfit/body compatibility and its remaining limits are
recorded above.

Reviewed 2026-10-22: body-centred rigid assemblies retain their lateral placement
during fitting; an incidental one-sided cloth contact is not an attachment.
Flexible layer fitting takes up authored slack while preserving ordered layers,
waist-band height contours and raised cord relief. Compact touching knot pieces
share a backing motion; rolled band edges have local repair for new transverse
self-crossings. Solid wall depth requires coherent, closed geometry; duplicated
or open skins remain flexible. The native conform/contact owners and focused
rigid-assembly, layer-boundary and tightening tests own these contracts.

Two caller-provided PAC outfit saves cover the actual authoring Fit command,
Undo/Redo, repeat fitting, Bake and PAC export/reload on
`cd_phw_00_nude_00_0001_damian.pac`. Independent static triangle checks found no
body crossings, band/wrap crossings or band self-crossings in either runtime or
exported geometry; the necklace remained rigid and centred. Unlit Part-ID colours
and solid offscreen captures expose the cord, band and wrap separately from front,
back and both sides. Grey shaded silhouettes alone were insufficient: they hid
buried rope detail and small rolled-edge crossings in the earlier fit.

An additional fixed selection of twenty original upper/lower garments was tested
on that body, with verified appearance mappings and archive provenance. Thirteen
fitted and exported with no transverse body crossings; seven refused while
retaining geometry, settings and edit history. Eleven accepted garments still
have self-crossing folds also present with the older fitter; their crossing counts
were unchanged or lower. Distinct surface colours and solid captures were reviewed,
so those results are not a claim that all twenty outfits are visually clean or
that general cloth self-collision is solved. Some previously accepted, intersecting
fits now refuse publication. Original PACs and source PAMT/PAZ fingerprints were
unchanged. This is native-source, authoring, asset and offscreen-renderer evidence;
packaged, visible-UI and in-game proof remain separate.

Reviewed 2026-10-26: the authored-body Fit was measured per vertex against a
third-party reference, the Female Armor Fit mod (Nexus 837, v1.0.4): 636 male armor
PACs hand-reshaped for PHW with unchanged parts, vertices and faces, so every vertex
has a target. Its meshes stay outside the repository;
`tools/refit_reference_benchmark.py` reads them from an extracted package and fits
each original onto the plain PHW nude bind pose. Of 581 worn parts, 563 found an
authored body; the median per-part error is 6.3 mm against 41.3 mm unfitted, and 4
parts end further from the target than unfitted. Settling humanoid palette ties
from nude prefabs (5.3) let 66 previously refused boss and NPC parts use their
authored body, at 5.1 mm. Choosing the nude body nearest the garment instead picked
the bulkier PTM rig and fitted up to 23 mm worse. Remaining differences: about half
the necklaces keep their pendant drop in the modder's version while the rest rise
with the chest as the Fit does, so no rule matches both; helmets sit about 10 mm
further back than the modder's on 24 of 26 parts, and adding both base faces to the
body field made seven worse and six better; 18 parts (mostly helmets and bags) resolve
no complete skeleton palette. The reference is one modder's interpretation fitted to
an unknown in-game appearance, not ground truth, and this is native-source and asset
evidence only.

Reviewed 2026-11-24: Morph & Refit gained experimental sources and outputs around the
authored-body Fit. Each is a source and owned-fixture workflow with read-only corpus
checks; none has an in-game observation.

*Body sources.* A Fit body can come from the game archives, an installed DMM body mod
(found by a read-only scan of DMM's library for a character `nude` PAC) or a local `.pac`.
A chosen body is read with a size and timestamp witness, staged in a process-owned
copy and marked reference-only, so Build Mod never ships it. It must be a skinned PAC
whose palette resolves on its rig's skeleton. A read-only run of the DMM scan changed
nothing in the installed DMM library.

*Cross-body port.* An outfit made for one player rig can be fitted to another rig's body.
Skeletons match by exact bone name, then by a name key that ignores case and separators,
then zero padding; a key shared by several bones is ambiguous and never matches, and an
unmatched bone folds to its nearest matched ancestor. In the corpus 1_phm (448 bones),
2_phw (462) and 14_ptm (430) share 398 bone names; phm to phw matches 417 exact names plus
at least 18 aliases with none ambiguous (the commit text records 26 aliases; the test
asserts the lower bound), and the leftovers are beard, first-person camera and eye IK
bones. The port has two stages. Fit uses the existing reference-body route: the outfit's
own body is moved from its skeleton's bind pose into the target's bone by bone, and the
native fitter turns the remaining surface difference into one smooth displacement field.
Build Mod then applies Hybrid Smart Retarget: every skin row of each written PAC, at every
LOD, moves onto palette slots whose bone hash the target skeleton has (exact, alias or
the nearest ancestor the palette names), within 6 influences or 4 on cloth records whose
guide lanes are kept. Palettes are not extended or renamed (5.2). Only the skin lanes
change and the writer checks every other byte unchanged. A row with no slot, or a palette
slot for a bone the target lacks, refuses the output unless the user turns the strict
check off, in which case the unused slots are named as unproven. Evidence: synthetic
solver, lane, cap, cloth and refusal tests; read-only retargeting of up to 120 armour
PACs per source rig on phm to phw, phm to ptm and phw to phm, where strict acceptance
agrees with hash palette resolution on every PAC, rows stay within their caps, and
Damiane's armour is refused for Kliff where it names female-only helper bones. The commit
records 119 of 119 Kliff armour PACs valid on Damiane and Oongka and 114 of 120 Damiane
PACs refused for Kliff, from a run whose output is not stored. Open: how the game treats
a palette slot for a bone the skeleton lacks; skinning, clipping and appearance of a
ported outfit in game; rigs other than the three player rigs.

*Body hiding.* The game cuts layers under equipment through `partshrinkdesc.xml`: a
`SkinnedMeshComponent` names a `_shrinkTag`, and the tag's rule lists receiver layers
(`Nude` is the skin). Pointing an outfit's components at another shipped tag changes only
the outfit's prefab, so it needs no shared file. The 44 shipped tags group by slot; a
custom tag cloned from one, with receivers added or removed, ships the shared descriptor
and conflicts with any other mod that ships it. Prefabs are retagged only when they
decode completely with a determined walk, and are read back field by field. The session
stores the choice as a versioned `body_hiding` record that drafts carry, the mod carries
the prefab tags (and the descriptor for a custom rule), and the mod metadata records the
choice. Real PHW outfit prefabs retagged exactly or were refused in a read-only run.
The viewport highlight is an approximate per-slot height band, not the game's shrink
geometry. Open: what the game hides after a retag; the interaction of two mods that ship
the descriptor.

*Batch verdict.* A batch fits up to 64 archive outfits to one body with one recipe and
classifies each from the native fit check's sample: Pass, Pass with warnings (skin
notes, or a sampled distance below the requested clearance), Needs manual touch-up (the
check was unavailable, or a sample within 10 mm of the skin lies more than 2 mm behind the
surface it is nearest to) or Failed. The offset is the check's local normal offset, not an
inside-body test, and the check samples the garment; even Pass is neither a global
collision proof nor game behaviour.

Supersedes: nothing in this section contradicts it. The Mesh Editor README's "does not
align mismatched poses automatically or convert skeletons/weights" now applies to poses and
animation only, since the port moves skin weights between skeletons.
Sources: [Morph & Refit port, jiggle transfer and body hiding][mesh-editor],
[cross-body rules](../cdmw/domain/mesh/cross_body.py),
[Hybrid Smart Retarget writer](../cdmw/modding/mesh_cross_body.py),
[body hiding](../cdmw/services/mesh_body_hiding.py),
[batch classification](../cdmw/domain/mesh/refit_batch.py),
[port corpus checks](../tests/test_mesh_refit_cross_body_real_game.py).

The exact output policy still applies after fitting. A useful preview does not
establish absence of clipping during all game animations or compatibility with
every retained physics profile.

Sources: [Morph & Refit workflow and limits][mesh-editor],
[body-region decomposition][region-decompose],
[native contact owner](../native/cdmw_mesh_core/src/owners/session_morph_01.cpp),
[layer regressions](../tests/test_mesh_refit_layer_boundaries_native.py).

### 5.5 Hair creation

Experimental Hair Tools generate and edit guide/card geometry, resolve mounted
character references and retain material and skinning provenance. Rust owns
interactive grooming, geometry and preview motion; the host validates history,
drafts and output.

The XPBD preview includes supported scalp, neck and shoulder contacts and a
head-relative rest-shape force. It does not simulate the donor's in-game hair
rig. Simulation frames are transient; adopting a settled shape is an explicit
undoable rest-shape change. New game physics rigs and hair-to-hair collision
remain outside the established workflow.

**Status:** Implemented experimental authoring and output paths; generated
hairstyle behaviour in game remains unverified in the recorded reference.

Sources: [published hair research][hair-reference], [Hair Tools implementation notes][mesh-editor].

### 5.6 Blender Bridge

The Mesh Editor's Blender Bridge links an open mesh to Blender through a bundled extension, **CDMW Bridge**, so an
edit can go to Blender and come back without the manual export, import and **Open Package in CDMW...** steps.
It is an interchange and review route, not a new game format. Blender never reads or writes game archives; CDMW
stays the only writer and checks every return before it touches the working mesh. Messages travel as files in a
workspace folder (no network port); a return is copied into a CDMW-private folder and verified (digest, GLB
structure, vertex identity, Part names, influence limits) before import.

**What it establishes, with evidence.**

- *Same-topology return is exact on the tested inputs.* A no-edit round trip through the bridge's own Blender import
  and export rebuilds PAC, PAM and PAMLOD byte-identical, and a posed Blender sends the Rest mesh back
  byte-identical. Evidence: byte-exact round trip on owned synthetic fixtures in Blender 5.1.1, recorded at
  `ab07ab3e7`, and in Blender 5.3.1, recorded at `84cc77f`; add-on 3.3.0 repeats it in 4.5.3, 5.1.1, 5.2.3 and 5.3.1.
- *Topology changes.* A changed vertex or face set requires a reviewed replacement. If CDMW can uniquely
  match the parts, Apply uses the original game materials directly. Manual mapping is available for other
  cases. Vertex identity is compared in ID space, so regrouping a quad into two triangles alone is harmless.
- *Test poses and reference bodies.* Five poses (Idle, Arms Raised, Crouch, Walk Stride, Weapon Swing) plus Rest are
  sampled as one frame of a shipped `.paa` clip where the path keywords find one, and otherwise from deterministic
  procedural bone turns labelled as such; Blender previews them, and Send always exports at Rest. Kliff, Damiane
  and Oongka bodies and rigs are read from the mounted archives, DMM bodies from installed mods, and a body whose
  palette does not match its rig is refused. Evidence: owned fixtures and fake archive indexes; real Blender 5.1.1
  proves that the six poses move a rig and that Rest export is unchanged. Open: the real game characters and
  real clips were not part of any recorded run. The Mesh Editor's Rig page uses the same pose table (always the
  rule-based turns there, as a display-only preview) and never sends a pose to Blender.
- *Bone axes.* The bones of a game skeleton do not point at their children along the axis that Blender draws a bone
  on. In a 462-bone Damiane rig taken from a user's `.blend`, imported with the bridge's pinned options, none of the 98
  bones that have a child ends at one. Blender's importer can turn the bones (its Temperance and Fortune settings), but
  a clip exported from such a rig keeps every joint in place and turns 451 or more of the 462 bones by up to 180
  degrees when CDMW reads it back, because `.paa` tracks are stored relative to the bone's own axes. The add-on
  therefore leaves the bones alone and draws the connections as custom bone shapes; the model and clip it exports are
  byte-identical with and without them. Evidence: that rig with a made-up clip in Blender 5.3.1, and an owned-fixture
  test in 4.5.3, 5.1.1, 5.2.3 and 5.3.1. Not checked with a creature's skeleton or in the game.
- *Paint Weights in Blender.* The Rig page's **Paint Weights in Blender...** sends the bind-pose package with a start
  hint, and the add-on opens Weight Paint on the active bone's vertex group; anything Blender cannot do leaves the
  scene as loaded. The return goes through the usual Review and the PAC palette and 6 / 4-slot checks. Evidence:
  owned-fixture tests, and a background Blender 5.1.1 test showing that WEIGHT_PAINT is entered on the bone's group,
  nothing is marked dirty and a send still returns (`fbe8bc48e`). Open: the windowed timer that loads a package in an
  interactive Blender, other Blender versions, and any in-game result of weights painted this way.
- *Textures.* Blender returns role PNGs for albedo, normal, roughness_metallic, emissive and alpha_cutout.
  The original document supplies the destination DDS even with the Texture Editor closed. Apply verifies
  hashes and channel assignments before committing geometry. Undo includes the previous pixels, including
  unsaved paint. A real Qt dock and a closed dock both passed Apply, Undo and Redo with a moved vertex.
  DirectX normals stay in game orientation in CDMW. Packed ORM/ARM, RMA and MRA assets exchange linear
  roughness in glTF G and metallic in B. Independent occlusion and alpha data remain on the host. A Blender
  5.1.1 fixture also verified linked scalar changes without painting. Unknown layouts, ambiguous materials
  and baked multilayer material maps cannot be reliably reversed.
- *Working texture size.* The GLB, FBX and OBJ writers can cap working images at
  512 through 8192 pixels on the longest edge. The Blender add-on can also switch
  selected meshes to smaller copies of the imported images. These are authoring
  controls. The 8192 option establishes no in-game maximum for a material slot.
  Applying a returned texture to an existing DDS retains the destination dimensions.
- *Oongka's body.* `cd_phm_oongka_00000.app_xml` names the prefab `pom_00_nude_00_0001_oongka`, whose data file puts
  `5_pom/nude/pom_00_nude_00_0001.pac` on `1_phm/phm_01.pab` with a body scale of 1.09007. The bone table of that body
  resolves on Kliff's skeleton and on no other player skeleton. `14_ptm` has a skeleton of its own, and add-ons up to 3.2.0
  gave its body for Oongka. The bridge does not apply the body scale. Evidence: shipped files, December 2026.
- *Several pieces in one scene.* Since add-on 3.2.0, the add-on hangs pieces of the same character on one shared rig, brings in the
  pieces of an armor set or worn item found by its in-game name, and keeps the untouched mesh of each piece for
  comparing and going back. Evidence: 11 tests in a real Blender 5.3.1 on owned fixtures, and a separate check with
  shipped Kliff armor pieces in 5.1.1 and 5.3.1. Whole shipped outfits: see 25 December 2026 below.
- *Body clipping check.* The add-on marks body points that lie outside the clothes, in the current pose and in every
  test pose. It compares the two meshes in Blender. It knows nothing about the game's own cloth simulation or hidden
  body sections, so a marked point is a place to look at, not proof of clipping in game.

**Cloth-physics preservation.** A cloth-bound PAC part allows four bone influences. A large move, more than
five percent of the part's size, pauses Fast Apply. Same-topology edits preserve the original guide records.
A topology-changing return now projects new vertices onto the original surface, interpolates guide weights
and verifies the encoded bindings using the stored guide tables. Failed transfers leave the mesh intact.
A three-LOD synthetic PAC test added a vertex and checked its guide weights, Undo, Redo, subsequent editing,
Finish and draft reload. A Blender 5.1.1 test exercised direct Apply and the manual replacement handoff.
These checks establish data preservation on the tested files. The engine's simulation after a topology
change still needs a motion comparison in game.

**Live checks on build 4014, 11 December 2026.** DMM served CDMW's edited assets during gameplay at Grace
Estate. The two recolored hair base maps produced visibly cyan hair in daylight without an XML dye edit.
The two glass shader replacements produced a pink belt. Trousers with generated guides and a tunic with
modified jiggle weights loaded and rendered. The boots obscured the free ankle guides. A separate item run
reached gameplay with the rebuilt item table, DLC group and English localization files loaded. Re-reading
the mounted table confirmed one new item ID and both localized strings. A second trial loaded the edited
store table with one extra row in the camp general store. The belt changed to turquoise and the garments
remained intact during short steps and a turn. Controlled movement comparisons, a purchase, equipping the
new item and reloading a save with it still need verification.

**Whole outfits, 25 December 2026.** Four shipped outfits (Kairos, Belkandor and Valortread armor and one mixed
set, 32 pieces) were found by name in the full game index and brought into Blender 5.3.1 with add-on 3.3.0: every piece
arrived, 92 Parts on one shared rig. Kairos was edited (some points of five Parts moved) and its nine pieces built
into one DMM mod. Read back, the archive held nine models with the original sizes; only the moved points and the
normals next to them differed, weights and UVs did not, and the pieces that were not edited kept their points. The mixed set gave the same
result in 4.5.3 LTS. Not loaded in the game.

**Archive Refit stop.** An Archive Refit that is not a worn set refuses Edit in Blender and refuses to apply a
return ("Finish this refit first, then edit the result in Blender"), in the panel, the host command, the Review
and the apply step. The design needs a gate before a refit can take a same-topology return: per-Part topology
checked against each source asset, the Fit baked, and bake plus replacement committed as one Undo step; the
slice that would have built it recorded that this would need refit-aware applies and kept the stop instead
(`d853a275d`). With an active Morph or Fit profile outside an Archive Refit, Apply keeps the profile and commits
Blender's geometry under it; the Review says so and Fast Apply pauses. Worn sets are not stopped: only the pieces
Blender changed are applied, copied onto the working mesh so each Part keeps its source-file identity.

**Status:** Experimental. Add-on 3.3.0 was tested with Blender 5.1.1 on Windows (`13e606c`) and with 4.5.3 LTS, 5.2.3 LTS
and 5.3.1 on Linux (`e752345`): 61 tests in seven suites, most of them in a real Blender, with owned fixtures. 5.1.1, 5.2.3
and 5.3.1 also ran one test in a visible window. Add-on 3.4.0 passed the same suites, now 64 tests, in all four versions on
Linux only, and the window test in 5.2.3 and 5.3.1. Nobody has looked at the panel of add-on 3.2.0 and later on Windows.
Other versions show an "untested version" note. Live checks above used separate Mesh Editor outputs.

**Open questions.** Whether cloth and jiggle data that survive the round trip behave in game; the real game
characters and clips through the Blender-first pull; the Mesh Editor Apply and Build Mod chain on cloth bytes at
every stored LOD; an Archive Refit return gate; behaviour with a user's own Blender add-ons; Live Link with the
game (runtime disabled), the add-on's presence in a packaged build, and
the add-on's translated text (only German was looked at in a running Blender).

Sources: Blender Bridge service (`cdmw/services/blender_bridge/`), add-on (`cdmw/blender_addon/cdmw_blender_bridge/`),
pure rules (`cdmw/domain/mesh/blender_bridge.py`), proofs (`tests/blender_bridge_proofs/`),
[Mesh Editor notes][mesh-editor].

## 6. Cloth, jiggle and collision physics

### 6.1 Separate data, solver and activation

Physics investigation has three distinct questions:

1. Which bytes describe weights, profiles, constraints and collision geometry?
2. Which CPU/GPU consumers transform those bytes into motion?
3. Which runtime owner loads, activates, updates and retires those consumers?

Answering the first two does not establish the third. Preview controls must
identify whether they edit exported resource data or only the preview solver.

### 6.2 Render-cloth bindings and profiles

The proven PAC layout separates skeletal and cloth-guide weights. Inspection
can retain zero-weight records; editing requires a valid supported binding.
Existing cloth influence reduction, profile overrides and constrained guide
generation have explicit source-layout and all-LOD checks.

Free Edit source inspection is independent of its output policy. Retained PAC
bindings and exact variant assignments describe the source; current geometry's
binding-layout eligibility is reported separately and does not validate edited
physics. Free Edit's OBJ output retains no game rig, cloth, jiggle or physics
profiles. Source descriptor ownership, rather than current part ordering, keeps
inspection attached to surviving parts after deletion. Owned-fixture and
headless-control checks reviewed on 2026-10-21 against `fc18bc78` plus this scoped
fix confirm that separation and native Delete/Undo/Redo without a preliminary
clone. They do not reproduce the reported armour PAC's underlying clone failure
or establish packaged, visible-UI or in-game behaviour.

PBD configuration/profile XML, PAC guide data, skeleton references and runtime
shader records form a dependency chain. A generic `.pbd` binary listed as
undecoded in the format catalogue is not evidence that every PBD-related XML
or PAC field is unknown. Equally, editing an XML profile does not supply an
arbitrary `.pbd` binary writer.

Decoded cloth reference stages and supported collision inputs drive bounded
preview motion. Wind, water, animation samples, profile selection and game
activation remain separately supplied or unresolved where stated. Generated
guides, new profiles and copied template physics retain experimental game
compatibility limits.

Guides can also be built from cloth paint (2026-11-09, source revision
`rr/cloth-collision-pins`). `cdmw/modding/pac_cloth_painted_guides.py` removes a
PAC's existing guide block, returns every render vertex to skeleton-only skinning,
and takes the painted faces of the highest-detail stored LOD that fits the
1,024-guide limit. When no LOD fits, the smallest one is reduced by edge collapse
that keeps the surface manifold, its borders and its pins; a surface that cannot be
brought under the limit is refused with the count it stopped at. Guides are pinned
where paint meets unpainted vertices and wherever a pin was painted. A separate
painted piece that no pin holds takes the bindings of the nearest held cloth instead
of becoming a free-falling guide island. The profile written into the material
sidecar's `_pbdSimulationMaterialName` must be a name present in
`character/descriptors/pbd/pbdconfig.xml`. The same pin source is available to the
Mesh Editor guide generator, where painted pins replace or add to the pin height.

Evidence level: source, owned fixtures, and read-only round trips of shipped PACs
through CDMW's own decoder. Removing the guide block left a decodable, guide-free
PAC for 191 of 200 guided samples, with 9 refused before any write; 37 further
samples do not decode with the current reader and were not attempted. Painted
guides built and decoded again on 40 of 40 sampled PACs. Reduction of real LOD 0
surfaces reached the limit on 23 of 25 single surfaces and 11 of 14 fragmented
ones; the rest are hair and fur strips that end in the refusal above. These runs
show that the writer and the decoder agree. They are not preview evidence, the
motion preview does not show guides built this way, and nothing here has been
checked in game.

Sources: [PAC cloth bindings][pac-cloth], [runtime reference][cloth-runtime],
[profile editing][pbd-profile], [physics workflow][mesh-editor].

### 6.3 Jiggle contribution and native reference

For the traced skinned-mesh consumer in game build `1.0.0.2944`, the per-vertex
jiggle contribution is:

```text
contribution = (15 - (byte38 & 15)) / 15
```

Only the low nibble is edited by that contribution control. Every `xF` value
has zero contribution; neither `255` alone nor the whole byte is the correct
general test. The upper nibble and unrelated lanes must be preserved. This
supersedes the earlier assumption that full-byte and low-nibble interpretations
were equally likely for the traced path.

The native reference covers ordinary and timed bone effects, frame continuity,
origin resets, spring acceleration, damping, linear/angular limits, fading and
matrix reconstruction. CPU activation and resource-to-shader handoff have also
been traced as pure stages over supplied runtime records.

These stages require caller-supplied animation, frame/time and runtime state.
Per-update damping, vector-length linear limits and independent angular limits
must not be replaced with a generic spring approximation while claiming native
equivalence. Reflected frequency fields not consumed by the inspected body are
not proven solver controls.

**Boundary:** Vertex contribution is not a spring constant or proof that the
mesh has an active game solver. Bone masks can override the vertex blend.
Other builds and consumer paths need their own evidence.

Reviewed 2026-11-24: Morph & Refit can copy a body's jiggle onto a fitted outfit as an
output step. For each outfit vertex, at every stored LOD, the nearest point of the Fit
body's current surface gives a distance and the body's values; the low four bits of byte 38
rise towards the body's, scaled by a strength and a smooth distance falloff that reaches
zero at a cutoff (30 mm by default), and are never lowered. Optionally the outfit's weights
on the body's jiggle helper bones (`_sub` helpers, chest side and muscle, clavicle body sub,
breast, butt) rise towards the body's shares, never above them, and only on bones the
outfit's palette already names; rows keep 6 influences, or 4 on cloth with guide lanes
kept. Only byte 38's low nibble and the skin lanes can change, and the writer refuses the
output otherwise. Evidence: synthetic tests of the numerator, falloff, region, rigid
exclusion, blending and refusals; and a read-only run that strips the low nibble of the
PGW nude and transfers from the same body, restoring all 1,761 jiggling vertices at LOD 0,
raising values at every LOD, and moving weight rows by at most 2.5/255 with the weight blend
on. That run restores a body from itself; it does not measure a transfer onto a real outfit
or any game motion. The Rust editor previews the Build Mod values on the outfit as fitted
(LOD 0) through the jiggle region overlay and a vertex-motion preview. **Boundary:** the
transfer moves the data the traced consumer reads; whether the game's jiggle at runtime
follows byte 38, the helper-bone weights or a bone mask for the transferred outfit is not
proven, and the preview is not the game's solver.

Sources: [jiggle contribution and consumer analysis][modding-notes],
[bone reference][jiggle-bones], [CPU/runtime stages][jiggle-runtime],
[shader-consumer study tool][shader-study], [focused reference tests][jiggle-tests].

### 6.4 Skeleton volumes and weapon collision

Supported PABV and embedded PAB/PAC volume layouts have bounded decoders.
Serialized shape tags differ from the CPU/GPU shape enum, and standalone versus
embedded records have different bone-key conventions. Resolution must use the
correct hash/index interpretation before binding a volume to a skeleton.

A constrained writer, `cdmw/modding/collision_volume_edit.py`, edits the decoded
sets (2026-11-09, source revision `rr/cloth-collision-pins`): a standalone body or
head PABV and a PAC's own embedded set. It resizes or moves a volume by rewriting
only its dimension and translation floats, copies an existing record onto the same
bone, or removes one. Untouched records stay byte for byte, and in a PAC only the
section size and the LOD offset words that point past the set change. Every result
is decoded again and compared with the requested records before it is returned.
The writer refuses what it cannot justify: a new shape kind, a resized mesh
volume, an emptied set, a hashed-key set that loses its last `Bip01 Head` volume
(the body/head merge goes through it), growth past 128 volumes or the shipped
count, and any file the decoder does not read.

Read-only round trips of shipped files, each a resize, a move, an exact restore,
a copy and a removal: all 60 decodable PABV files of 101 passed (40 use a header
the decoder does not read and one is empty; both are refused cleanly), and in a
600-PAC sample all 91 PACs with a decoded set passed, 70 were refused as
undecoded and 439 carry no set. This is writer and decoder agreement, not game
acceptance. A body or head PABV is one file shared by every model on that body, so
shipping an edited copy changes them all and conflicts with any other mod that
ships it. The cloth preview still refuses a body or head set that contains a box
or mesh volume.

A weapon PAC can provide collision shapes without providing a rendered weapon
mesh. Mesh Editor can inspect those shapes and use supported references for
cloth preview. Constrained collider/profile export and collision shape editing
are experimental; shape visibility in the editor, or an edited shape acting in
the preview, does not establish game-side collision activation.

Sources: [volume decoder][pabv], [weapon collision layouts][weapon-collision],
[collision and profile workflow][mesh-editor].

### 6.5 Havok HKX

The HKX investigation includes tagfile sections, SDK version, type/string
registries, ITEM records, data spans, fixup observations and selected object
layouts. Recognised skeleton poses and collision shapes have bounded previews.
Arbitrary object graphs are not converted into invented proxy geometry.

The native helper provides raw-preserving no-edit rebuilds and whitelisted
fixed-size float patches. The Python tagfile codec rebuilds files from their
decoded item graph and is the route for structural edits; today it allows only
string replacement (see below). Havok XML export is an inspection/interchange
representation, not proof that an arbitrary edited XML document can be compiled
into a compatible game asset.

Structural rebuild review, 2026-11-02, read-only against every installed HKX
(69,301 unique paths, executable `1.0.0.3479`):

- **Format.** Every file is a Havok 2024.2 `TAG0` tagfile with `SDKV`, `DATA`,
  `TYPE` (`MTTP`, `TST1`, `TNA1`, `TPAD`) and `INDX` (`ITEM`, plus `PTCH` in all
  but the 13,306 mesh-physics files). There are no type bodies, so sizes and field
  layouts are not described by the files. 114 classes occur; none is a Havok Cloth
  (`hcl`) class, so garment cloth is not HKX data. Ragdolls (`hknpRagdollData`,
  212 files) and skeleton mappers live only in the 359 files under
  `character/bin__/havokphysics/` (characters, mounts and a few objects).
- **References.** `PTCH` lists DATA words that hold an ITEM index (`hkArray`,
  `hkRefPtr`, `hkStringPtr`, `hkRefVariant`); an `hkArray` keeps its size in the
  target ITEM's count. `hknp` shapes, shape properties and constraint motors
  instead use self-relative offsets, 64-bit pointers or 32-bit offset/count pairs,
  that `PTCH` never lists. Sixteen owner layouts were identified; each listed slot
  is zero or lands on an ITEM start in every file, and a relative array's count
  always equals its target's ITEM count.
- **Layout.** Each class has one stride and one alignment that reproduce every
  item offset (arrays 16 bytes, strings 2, most `hknp` objects 8). Padding is zero
  and DATA ends on a 16-byte boundary.
- **Rebuild.** The [tagfile codec](../cdmw/core/archive_hkx_tagfile_model.py)
  lays DATA out again from the model, re-encodes every reference and regenerates
  `ITEM`, `PTCH` and section sizes. The
  [corpus harness](../tools/hkx_tagfile_corpus_harness.py) reproduced 69,299 files
  byte for byte, also after moving every item by 16 bytes and back, and after
  lengthening and restoring all 24,618 replaceable strings (358 files). It refuses two files: a wagon with a legacy
  compressed mesh and a quiver with an `hknpShapeSignals` record, both reached
  through fields the table does not list.
- **Allowed edits.** Strings reached only through `hkStringPtr` (bone, body, variant
  and source names) may change length; shared strings change for every owner.
  Joint limits are edited in place. In all 945 hinges and 2,135 of 2,137 ragdoll
  constraints, each Havok constraint atom (friction 17, angle limit 14, twist 15,
  cone/plane 16) sits at the same offset, so limits are located by atom type, not
  by value. Cone and plane limits also cache `1/cos` and `tan` of their angles;
  that rule matches all 11,058 regular cached values within 10 float32 ulps (most
  within 0), while 0, 90 and 180 degrees use clamped or sentinel values, so edits
  stay within 1 to 85 and 95 to 179 degrees. A sweep over the 359 physics files
  changed each of 14,599 editable values once: each read back and changed no byte
  outside its constraint record. Constraint infos name both bodies (+8 child, +16
  parent) and the joint itself (+32), so every joint is shown by body names.
- **Collision swap.** A collision file can be replaced as a whole by another
  shipped file with the same root class and patch layout; no derived data changes.
- **Blocked edits.** A generated convex hull needs each face's `minHalfAngle`.
  Taking it from the smallest angle between adjacent face normals reproduces the
  shipped byte for about half of 80,000 sampled faces, so hull generation is
  refused. Hulls also carry two header tolerances and packed mass properties; in
  the sampled hulls the stored volume exceeds the polyhedron's own volume. Compound children need the
  instance SIMD tree and compound mass properties rebuilt. Uniform scaling of a
  hull was checked for a precedent: no hull in a third of the corpus (648,233
  distinct topologies) is a scaled copy of another, so how the header tolerances
  and mass properties scale stays unproven and scaling stays blocked. Ragdoll
  bodies, constraint frames, motors and mesh shapes have the same kind of
  unreproduced derived data.

The review is archive inspection and corpus round-trip evidence. No edited joint,
renamed string or swapped collision file has been loaded in game, and game code
may look bones or bodies up by name. The HKX Physics Editor in Archive Browser
offers exactly these edits.
[Codec tests](../tests/test_hkx_tagfile_rebuild.py) cover the rebuild, relocation,
string edits and every refusal on owned fixtures.

Independent item packages can copy witnessed convex/compound collision templates.
Beside the template's own mesh the whole cloth graph must be unchanged; beside a
replacement mesh the copy is accepted only as a collision shape, with no template
cloth, jiggle or simulation assignment left in the mesh or material. Copying a
collision HKX alone does not transfer cloth motion to a new mesh.

Read-only mesh-physics survey, 2026-10-31, against game executable `1.0.0.3446`
(game 2.04.02): the installed archives index 13,306 HKX files under
`character/bin__/meshphysics/` in 1,065 folders. All 982 files in the player weapon
folders and up to four per other folder (3,291 in all) were read. Each is a 2024.2
tagfile of rigid `hknp` shapes (convex hulls, compounds, capsules, spheres, triangles)
with mass properties; none contains a cloth (`hcl`) type or its own stem name, so a
template's file can be copied byte for byte under a new stem. All 305 player one-hand
sword PACs have a same-stem HKX. Of the 6,687 player (`1_pc`) HKX files, 6,598 pass
the package collision recogniser; the 89 that do not hold triangle, capsule or sphere
shapes. On 31 October the game logged a missing HKX for each new stem of five
imported-model swords; Create New Item now copies the template's file for imported
models as well. Collision then follows the template's outline. What the game uses the
file for (dropped items, world collision) and the copy's in-game effect remain
unverified. This is archive inspection and source/fixture evidence only.

Read-only naming review, 2026-10-24, against CDMW implementation `5a7b18a3` and
game executable `1.0.0.2976` (SHA-256
`57da440d72f4db974f25fef047cf84c4dadd999a88cb2a3c5af4c9bd67fde1e7`): the
selected native HKX path constructor at `0x142C628B0` replaces `character/model`
with `character/bin__/meshphysics`, removes the extension and appends `.hkx`.
The inspected routine does not derive a prefab basename or strip `_index` suffixes.
All 4,859 player-armour PAC paths in the inspected installed numbered groups
`0000`–`0035` have same-relative-path HKX entries. The 33 inspected armour prefabs
include seven composed prefabs; one female chest prefab names 16 meshes, with an
HKX companion for each. Archive-index fingerprints stayed unchanged during review.

The indexed glove prefab `cd_phm_00_hand_0008_03_index02` is a useful counterexample
to a universal prefab-name rule: it names mesh `cd_phm_00_hand_belt_0008_03`, whose
HKX exists, while `cd_phm_00_hand_0008_03.hkx` does not. The existing mesh-based
discovery, variant export and unchanged-physics audit therefore retain their
current naming rule. [Owned-fixture family checks](../tests/test_item_model_family.py)
and [variant plan checks](../tests/test_new_item_variant_authoring.py) cover indexed
prefabs, differing mesh names, multiple companions and imported-physics choices.
This is archive inspection, static executable analysis and source/fixture evidence;
the guide's reported GPU hang was not reproduced, and game physics activation and
movement remain unverified by this review.

Sources: [native HKX scope][hkx], [HKX edit gate][hkx-gate],
[template physics restrictions][independent-items],
[tagfile layout table](../cdmw/core/archive_hkx_tagfile_layout.py),
[joint limits](../cdmw/core/archive_hkx_joint_limits.py),
[structural edits](../cdmw/core/archive_hkx_structural_edits.py).

## 7. Animation, placement and rig behaviour

### 7.1 PAA container, tracks and clocks

The implemented motion reader handles the supported `PAR ` clip container,
flag-dependent prelude, track table, bone hashes and standard/packed key codecs.
Bone names come from the linked skeleton, not from an assumed clip name table.
Opaque prelude words, bounds frames, filler and translation-key bytes are
retained for lossless encoding rather than assigned invented semantics.

The optional second transform frame follows the admitted flag interpretation;
assuming an unconditional 80-byte prelude misread duration in some additive bow
clips while a later track scan concealed the mistake. Declared positive clip
duration controls the endpoint, including constant poses.

Header layout, reviewed 2027-01-02: flag `0x400` adds one unidentified `u32` after the
tag, and flag `0x100` changes the track table to a `u32` lead of 5, a `u16` packed-bone
count, the standard and root counts and a zero `u16`. Skipping either misread the
duration or refused the clip. Of the 329,975 installed clips, 329,953 parse and
re-encode byte for byte; 3 use container version 2.2 and 19 set unknown header flags
(such as `0x200`), and both groups stay refused. This is archive inspection, not
in-game playback.

Standard channel indices use 30 Hz. The validated packed skeletal profile uses
5 Hz byte indices; separate packed-clip root-motion records retain the standard
30 Hz clock. Unknown packed timing profiles are unsupported. Treating every
stored index as a universal 30 Hz frame makes plausible playback incorrect.

### 7.2 Bind-relative motion

Keys are deltas from the skeleton's local bind pose. In the stored row-vector
convention:

```text
M_local = M_delta * M_bind_local
```

In a column-vector TRS representation, the corresponding rotation is
`q_bind * q_delta`, and translation is
`t_bind + scale_bind * rotate(q_bind, t_delta)`. Treating a delta quaternion as
an absolute local rotation can collapse an otherwise correctly parsed rig.
The inspected character convention is Y-up with forward along negative Z;
unit and coordinate conversion must still follow the specific caller.

The encoder recomputes key byte totals and preserves unsupported surrounding
fields. Historical corpus no-edit comparisons support format fidelity. They
do not prove that arbitrary retiming or newly authored motion is accepted by
the game.

The Mesh Editor's Rig page plays a clip, extracted or read from the loaded archives,
through its own preview clip parser (`cdmw/modding/animation_parser.py`, which keeps only
tables owned by the PAB's bone hashes) as a display-only pose test of skin weights. It is
not the game's animation graph and says nothing about in-game deformation (section 5.2).

Sources: [PAA reader][paa-reader], [timing profiles][paa-timing],
[PAA writer][paa-writer], [writer regression tests][paa-tests].

### 7.3 Placement, sockets and action routing

Motion & Combat (the Placement Studio, called Placement & Animations until
2026-11) joins decoded clips to a resolved hierarchy, then uses the
resulting world matrices for sockets, attachments and preview geometry. Socket
placement and clip replacement are different workflows. Draw/sheath selection
also depends on equipment descriptors, action-chart associations and the
specific active prefab; a correctly edited offset is not evidence that the
game selected that prefab or animation.

The replacement workspace retains exact installed paths, Full/LOD companions
and source identity. Packed timing analysis uses matched clip families rather
than assuming a distance variant is a different rig.

**Part role names lost the `CD_` prefix in the DLC update.** Checked 2026-11-08
against the installed game (executable 1.0.0.3576, archives read-only):
`CD_MainWeapon_Sword_R` is now `MainWeapon_Sword_R`, `CD_Upperbody` is
`Upperbody` and the `CD_Bag_For_Dock` element is `Bag_For_Dock`. No name keeps
the prefix in the 83 `PartInOutSocket` rows of `phm_description_player_kliff.xml`,
the 25,535 part slots of `partprefabtable.pappt`, the Hide targets of
`conditionalpartprefab_postfix.xml` or the 1,280 player weapon prefabs that carry
placement sockets. In a prefab the role is the first `SkinnedMeshComponent`'s
name, at the same value position as before. Internal PAC submesh names such as
`CD_PHW_00_Nude_00_0001` did not change, and Kliff's description no longer has
the `MainWeapon_Sword_*_Aux` rows. CDMW compares part names in either form and
writes the form the edited file already uses; placement mods built this way
have not been tested in game.

Action charts (`.paac`) are now read to the last byte. Reviewed 2026-11-02
against the installed 2.04.03 build (executable 1.0.0.3479; loader read from a
runtime dump, archives read-only):

- **Container.** `ActionChartPackage` reads a chart as one sequential stream and
  keeps pointers into the buffer, so every record is a flat struct and nothing
  stores a file offset. Each read has a failure message naming the member it
  fills, which names the sections: per-animation `AnimationInfo` (a 0xA8-byte
  header plus eleven arrays and frame-event instances), ten string tables,
  `ActionSpeedRate`, an always-empty `ShareValue` block, `CountInfo`,
  `DefaultSocket`, included sub-chart names, 0x120-byte `actionChart` nodes,
  condition, branch and key-guide arrays, and the frame-event buffers.
  `cdmw/core/action_chart_binary.py` owns the exact grammar.
- **Coverage.** All 558 standard charts and `commonactioninfo.paac` parse
  exactly. `commonactioninfo_serialized.paac` parses except a 7,034-byte tail
  that a separate reflection-stream reader consumes; that span is recorded, not
  decoded.
- **Semantics established.** An animation's header holds its clip (table 1) and
  blend space (table 5) indices and a start/end time in seconds; the end time
  equals the clip's `.paa` duration on every sampled clip unless the chart trims
  it. A node's animations are `[first, first + count)`, and nodes partition the
  animation list exactly in every chart. The ten string tables are typed (names,
  clips, camera clips, effects, effect switches, blend spaces, bones and
  sockets, equipment types, sequencers, prefabs). Frame-event instances are
  `(begin, end, dword offset, sequence, condition)`; the 185 event kinds are
  named from the client factory switch, and they moved with the update
  (ModelAttachmentSocket went from 60 to 62, and its event gained a 12-byte
  header). All 171,884 socket events validate against tables 6 and 7.
- **Event buffers.** Every event kind has one fixed size, and those sizes walk all
  1,116 frame-event and key-guide buffers to their last byte. Events are shared:
  816,918 frame-event instances point at 71,553 events. Effect events name their
  effect (table 3) and bone (table 6); Prefab events their prefab (table 9) and
  sockets; ShowPart/HidePart a part (table 7); PlaySequencerConnectActor a
  sequencer (table 8). Sound events carry no string reference; they carry
  Pearl Abyss keys of `.pasound` records, which name them
  ([Section 11.3](#113-audio-and-video)).
- **Body masks and lower-body clip pairing (2026-12-08, game `2.06`, read-only scan of all 558 charts / 108,801 animations).**
  `AnimationInfoData +0x46` holds a `u16` index into string table 0 (or `0xFFFF`) naming a
  `MaskPart` from `character/descriptors/maskanimationlayer/maskanimationparts.xml` (such as
  `Spine2_Upper`, `BothHands`, or `FullBody`; 0 out-of-range indices across 108,801 animations).
  On lower-synced upper wait nodes (node byte `+0x0F0 == 1`, such as `fist_upper.paac`'s `fist_wait`
  and `sword_upper.paac`'s `weapon1h_wait`), `AnimationInfoData +0xA0` (`u16` index into table 1, or
  `0xFFFF`) names the paired lower-body clip and `+0x1C` (`u32`) stores
  `hashlittle("character/motion/" + clip, 0xC5EDE)` (`15,571` / `15,571` exact matches, `0` mismatches,
  and `0` nonzero `+0x1C` hashes without `+0xA0`).
  Although `Player_Kliff_Lower` binds its `Fist` slot to `loweraction/2_mon/common_fist_lower.paac`
  (shared with `Player_PHW_Lower` and 12 NPC/monster lower packages; 1 node `fist_bt_wait`,
  `0x71589004`), zero branches in any `1_pc` lower chart target `0x71589004` or `common_fist_lower`.
  Instead, `basic_lower` branches via `common_lower_branchset` into player-only
  `loweraction/1_pc/1_phm/auxweapon_onehand_lower.paac` (`weapon1h_shield_wait` `0xDF773D35` and
  `weapon1h_shield_bt_wait` `0xE4E70B84`), and `fist_upper`'s `fist_wait` (`0xF2683C1C`) matches
  179 of `auxweapon_onehand_lower`'s 214 clips.
  Across all 86,618 shipped nodes, node byte `+0x0F0` partitions upper-spliced actions (`0x00`),
  lower-synced multi-animation wait tables (`0x01`), full-body actions and all 10,501 lower-body
  nodes (`0x02`), and upper idle (`0x03`).
- **Typed fields and what stays raw (2026-11-25).** Eight combat event kinds (Attack,
  Projectile, SoundEvent, VoiceSound, TimeScale, CameraShake, Rotate, IllusionEffect)
  have typed f32 or u32 payload slots, listed only where every value of every shipped
  event of the kind (29,646 events) agrees with the type; a few inferred meanings (time
  scale, strength, angle) are kept apart as labels, and a name says type and offset, not
  what the value does. SoundEvent, VoiceSound and KillSound carry the keys of
  `.pasound` records at fixed offsets, and every key in the 558 charts names a record
  of the expected kind. Projectile +296 and SoundEvent +228 hold one odd constant and
  stay opaque. Most other node, key-guide and frame-event payload fields stay raw bytes,
  as do the values of branch conditions, two u32 hashes and a second rate after
  `ActionSpeedRate`. On `1.0.0.3840` (`2.06`), charts omit the empty `ShareValue`
  block, resize six frame event kinds (`5`->52, `58`->60, `102`->28, `131`->220,
  `161`->68, `178`->16 bytes), use `Rotate +56` as flags on 60-byte events, and carry
  varying values at `Projectile +248` and `+280` (kept opaque). On `1.0.0.3999` (`2.07`),
  `aiMoveSpeedInfoArray` widens from `0xA0` to `0xA4` bytes, five frame-event kinds grow
  by 8 bytes (`7`->316, `11`->272, `25`->252, `39`->264, `113`->596 bytes),
  `r0014_boat_lower.paac` adds kind `186` (`16` bytes), and `Projectile` combat fields
  from `+220` shift by `+8` bytes across all `561` shipped `.paac` files (dispatched by
  event size to preserve `308`-byte `2.06` charts). How branches are owned
  and where they lead is decoded (see the branch graph below).
- **Branch graph (2026-11-25, game 2.05 + dlc_01; exe read-only, the
  326,610,840-byte `CrimsonDesert.exe` dated 2026-11-19, VAs below).** The loader
  (`0x1421c24f0`) maps `branchInstanceArray` in place as three counted arrays with
  no index fix-up: 0x38-byte branches, 8-byte branch sets (u16 count, u16 first,
  u32 hash) and 32-byte branch records.
  - **Ownership is in the file.** A node owns records `[u16 +0xE4, + u16 +0xE8)`.
    That is the loop in `0x14c502fa0`, and ten other walkers read both fields. Of
    the 17 functions that index the record array, the two resolvers take the index
    as an argument, and the callers read (`0x1421c0f10`, `0x142592bb0`) pass a node
    or set first plus a loop counter; not every caller was listed. Node and set
    ranges tile all 196,774 shipped records, with no gap or overlap, in all 558
    charts.
  - **What a record names depends on flag byte +0x1D** (`0x1421bce00`, `0x1421bcfc0`):
    - bit 0x01, 0x10 or 0x20: a branch, by index at +0x0C (157,235 records);
    - otherwise, with bit 0x08: a set named by the u32 hash at +0x00 (35,350
      records). `getExternalBranchSet` (`0x1421c2426`) binary-searches for it in
      the root chart, then in the root's direct includes. Every shipped set list is
      sorted by hash.
    - otherwise: a set of this chart, by index at +0x0C (4,189 records);
    - bit 0x02 makes the walker expand a set member by member (`0x1421c0f10`).
  - **Windows are tested against play time.** A record's f32 +0x04 and +0x08 form
    a [start, end) window. `0x142592bb0` tests it for overlap with the action
    state's time interval. 189,503 of the 189,648 node-owned records end at
    `FLT_MAX` (the end of the move), and 188,593 open at 0. Of the 1,051 that open
    later in a node with animations, 1,026 open within the animation's end time and
    112 of the 119 finite ends fall within it, as seconds of the move would.
  - **Targets are matched by hash at runtime.** A branch's u32 +0x14 is compared
    with node u32 +0x18 across the nodes loaded together (`0x1426990c0`). Node
    hashes are unique within every chart. The figures below take as roots the 238
    charts no other chart includes, each with its include closure; the package
    table's main-plus-slot loading (next item) is not modelled. Of 88,182 branches:
    - 65,902 target a node of their own chart whose hash no other chart in any
      root's include closure repeats;
    - 3,293 more target a node of their own chart, but a node elsewhere in that
      closure has the same hash;
    - 11,843 target a node of another chart in a root's include closure;
    - 4,609 target a node outside every root's include closure, and 637 of those
      match no node of any shipped chart;
    - 2,535 have no target.

    Of the external set records, 65 resolve differently, or not at all, depending
    on the root chart.
  - **Two more rules from the target lookup.** `0x1421c0f10` also compares the
    branch's u32 +0x18, which is nonzero in 2,795 branches (243 name a node of
    their own chart), so +0x18 is read as a second target. It skips records
    flagged 0x10 or 0x20 (9,886 of each, not paired by position) and branches
    whose byte +0x32 is set (110), while other walkers take them. These are
    exactly the branches with no target: every one of the 20,788 direct records of
    those kinds names a zero-target branch, and the other 136,447 direct records
    all name a target.
  - **What CDMW does with this.** Motion & Combat draws an edge only when the
    target (first or second) is a node of the same chart, which is 146,600 of
    257,016 leads. It counts the other leads (83,643 to a node of another chart or
    through a set found by hash, and 26,773 of the kinds the target lookup skips,
    which are counted as skipped and never drawn) and shows windows that do not cover
    the whole move as a read-only track. Branch insert, delete and duplicate stay
    refused, because targets and sets resolve at runtime by hash against the charts
    loaded together; that rests on hash resolution alone. Unknown: what the values
    of a branch's conditions mean, and what the skipped kinds (flag 0x10 or 0x20,
    byte +0x32) are for. Evidence level (CDMW Full `215dd96e2`, corrected in
    `8c0c29a04`): the executable read, the decoder and byte checks on the 558
    shipped charts, and headless checks of the interface; the
    graph and the windows have not been compared with a move in game.
  - The record's u16 +0x0C is the branch index. The finisher scan below read it as
    a possible node index.
- **Character packages (2026-11-25).** `characteractionpackagedescription.paacdesc`
  names a main chart and slot charts for each `Player_*` package. No chart folder
  ships for Oongka: `actionchart/bin__/<upper|lower>action/1_pc/` holds only `1_phm`
  and `2_phw`. `Player_Oongka` loads Kliff's `1_phm` upper charts, from
  `basic_upper` (slot `DefaultUpperMain`) through the weapon, skill, selector and AI
  slots, plus the `2_phw` rapier and pistol charts, and no `Player_Oongka_Lower`
  package exists. `Player_PHW` as Damiane's is an inference: the package lists the
  `2_phw` charts first, and no character table row naming it was read. `Player_Yahn`, `Player_Nairah` and `Player_Witch` are built the
  same way. Oongka's rig, `14_ptm`, plays in the troll NPC charts (`2_mon/ntm_*`,
  `common_troll_*`, `actionpoint_ntm`, `schedule_action_ntm`, `ptm_facial`).
  Motion & Combat lists, for each chart, the characters whose package loads it. A chart
  names clips and blend spaces, not a skeleton, so it takes the `_skeletonFileName` of a
  blend space it names, else the rig folder of its clips; that resolves 444 of the 558
  charts, and the rest play no 3D preview.
- **Finisher states (read-only scan, 2026-11-15, game 2.05, exe 1.0.0.3663).**
  Paired finishers are identifiable only by clip name. Thirty-six attacker-side
  animations (`att_finish_link_*`, `execute_lk_*`, `takedown`) in nine player
  charts, most of them in `sword_upper` (12) and `dualsword_upper` (8), each sit
  in a node of their own and open with `AttackCatch` and close with
  `ReleaseCatch`. The victim's matching `*_link_*` clips are mostly in
  `common_hitaction` and `basic_hitaction`. `AttackCatch` is no finisher marker:
  1,040 animations in 59 charts use it, including grabs, pickups and
  assassinations. In the 32-byte branch records, +8 is `FLT_MAX` in 196,604 of
  196,773 records. The u32 at +12 is a branch index (see the branch graph above),
  not a node index; in 163 charts 40,793 records exceed the chart's own node
  count. Removing finishers needs a structural branch edit, which stays refused;
  slowing or speeding them needs only the speed-window edits already proven in
  game.
- **Writes (constrained).** Any string table entry can be retargeted at any
  length up to 254 ASCII characters: the table is rebuilt and every other byte
  moves as one block, which round-trips on every table of all 558 charts. One
  animation can get its own clip or blend space: a new path is appended, so no
  existing index moves. The named event references above, and a socket event's
  mode and blend time, can be edited; a shared event is first copied to the end
  of the buffer for the edited animation, and on all 558 charts the other
  animations kept the old value. In-place f32 edits cover `ActionSpeedRate`,
  animation start/end, speed windows and their rate, frame-tag and just-time
  windows, and frame-event begin/end. Everything else is refused, except the two
  tiers added on 2026-11-25 (CDMW Full `e7ca8f553` and `5f2c56200`, game 2.05 +
  dlc_01), checked offline on all 558 charts:
  - **Tier A, typed values in place.** The typed combat payload slots above, with the
    same copy-on-edit for a shared event (an event whose header flags no shipped event
    of its kind carries is refused); `defenceInfoArray` (start, end, type, two angles),
    `onHitEventInfoArray` and `moveSpeedInfoArray` fields; and the chart-wide
    `branchInstanceArray` values and branch-record windows (+4/+8). Every edit changes
    only its own bytes and reverts byte for byte. `StumbleOnHitInfoArray` is refused:
    no shipped chart has a record of it. Defence records are not held to start <= end,
    because 15 shipped ones are not.
  - **Tier B, structural edits.** A frame event can be inserted, duplicated or deleted
    (the bytes are appended from a same-chart template, and a delete removes them only
    when no animation or child instance still uses them), and a speed, parry or defence
    window can be inserted, duplicated or deleted (the record goes at the end of its
    array and the header's count and every later array offset follow). Every shipped
    chart satisfies, and every edit keeps, the structural invariants: header offsets
    are running byte offsets with counts below 256, every buffer byte belongs to a used
    event, and instances stay in begin order with their index as sequence. One sampled
    edit per kind in every chart (a delete of a singly used event, a delete of a shared
    instance, a duplicate then a delete, a window insert and a delete) changed only its
    target in a canonical dump of the chart. **Branch
    insert, delete and duplicate stay refused**, because a branch's target and a
    shared set are resolved by hash against the charts the game loads together; that
    is a proof limit, not a decoded rule.

  Archive Browser's **Edit Action Chart...** exposes the earlier writes and the typed
  combat numbers, names the sound events with their Wwise names, names the other
  charts that play a clip, and exports the edited charts as one DMM archive-group
  mod. Motion & Combat (formerly Placement & Animations) draws a move's combat events,
  windows and branch windows on a timeline and a chart's nodes in a Combo Graph, queues
  the edits above with its Animation speed sets in one draft, and writes them as one
  DMM loose mod from Your mod. Nothing in this paragraph has been played in game: the
  proof is the codec, the byte round trips on the shipped charts and headless checks
  of the interface, and the only in-game results are the ones recorded in the next
  item.
- **In game (2026-11-02, game 2.04.03, exe 1.0.0.3479, mounted with DMM 1.0).**
  Clip retargets work: with the two sword-drawn idle clips retargeted to a
  clapping loop in the six Kliff charts that play them (each table grew by 10
  bytes per entry), Kliff clapped with the sword drawn and the game loaded
  normally. The same edit in `sword_upper.paac` alone changed nothing visible,
  although DmmRuntime served exactly the edited chart, so the sword-drawn idle on
  screen comes from another chart that plays the same clip. Single-chart tests
  settled it: with two one-handed swords drawn, the idle comes from
  `dualweapon_upper.paac`, which no package names directly. Player_Kliff's
  SubWeapon slot uses `subweapon_upper`, and that chart includes
  `dualweapon_upper` through its included-chart names. `basic_upper_maskset`
  alone changed nothing. Which chart a player sees therefore depends on the
  loadout, and a chart can be reached only through another chart's includes.
  Timing works too: halving `dualweapon_upper`'s `ActionSpeedRate` slowed
  every dual-wield action, and halving its 2,491 speed-window rates did the
  same. The Alt dodge kept its speed in both tests although the chart's 197
  dodge animations all carry speed windows; Kliff's lower-body chart
  `basic_lower` has its own dodge and roll animations and is the likely source,
  which is not tested. Socket-event `begin` edits were seen working in game on
  2026-11-08 and 2026-11-09 ([Section 7.5](#75-weapon-carry-sockets-mirrored-carries-and-swap-timing)).
  External in-game report (2026-12-08, not run locally): setting `AnimationInfoData +0x46` to
  `FullBody` (`table[0][20]`, defined on `Bip01 Pelvis` in `maskanimationparts.xml`) on
  `fist_upper.paac`'s `fist_wait` idle rows enabled authored pelvis and leg motion on Kliff's
  equipped unarmed idle in game without changing sword or unequipped idles; other masks, paired
  lower-clip edits, and arbitrary hex patches remain unverified in game here.
- **Descriptor.** `.paacdesc` is fully decoded: each character package names its
  main chart and the charts for its weapon slots (Player_Kliff's Sword slot is
  `upperaction/1_pc/1_phm/sword_upper`). `.paatt` was not needed for the charts
  and stays undecoded.
- **Blend spaces (`.motionblending`, 2026-11-25, CDMW Full `e7ca8f553`, count
  corrected in `215dd96e2`).** A blend space is a reflected `ParameterizedMotionSpace`
  read through the prefab container; the stored triangulation is authoritative and
  none is invented. The in-place writer changes only values the file stores: the
  animation scale, the two weight-smoothing speeds, the loop flag, the parameter
  min/max, each dimension's smoothing factor and calculation flag, an example's
  probability and the phase boundaries. It refuses an unknown container
  version or revision (the shipped ones are (3, 14), (4, 14) and (4, 15)), an
  incomplete walk, an inferred object type, a member the file leaves out (adding one
  is a structural edit), parameter coordinates and triangle vertices (the stored
  triangulation must keep matching them) and any change of shape, and it proves the
  reflection walk and the typed model unchanged after each write. Of the 1,705
  shipped files, 1,699 edit and revert in place and 6 are refused by the typed model.
  Whether the game honours an edited blend value, and the meaning of the unsupported features the
  model lists, are not known: nothing here was seen in game.

The placement studio's own chart reader still assumed the pre-update layout and
read no shipped chart; it now uses the shared decoder. Sequence and stage formats
do not yet provide unrestricted cutscene authoring. A previewed clip does not
establish a live animation-control or possession API.

A read-only inventory of the installed archives (game 1.0.0.3446, executable
SHA-256 prefix `fec07be1b725a466`, 2,081,896 paths, 2026-10-31) fixed the path
conventions Asset Family and Find references now follow:

- **Resource roots.** All 560 charts store strings as `<strlen + 1><ASCII><NUL>`.
  Of their clip strings, 65,294 resolve exactly under `character/motion/`, 171 are
  full paths and 15 name a folder the clip is no longer in. Sub-charts are stored
  without an extension (977 resolve as `actionchart/bin__/<name>.paac`), sequences
  as `sequencer/<name>.paseq`, and prefabs under `character/prefab/` or
  `object/prefab/` for their `bin__/prefab/` copies. Blend spaces and animation
  sets use the same clip root; clips name their skeleton with a one-byte
  `<strlen>` prefix.
- **Layout companions.** Every one of the 197,516 `.paa_metabin` files is
  `actionchart/bin__/animmeta/<clip path>_metabin` of an installed clip, and
  179,502 of 179,503 LOD clips are `character/motion/motion_lod__/<path>_lod.paa`
  of one. No LOD clip has its own metadata.
- **Lip-sync pairs.** 79,838 of the 80,490 `99_autofacial/<language>/` clips have
  a voice line of the same name in `sound/windows/<language>/`; the misses are
  mostly lines with no shipped voice file. The pairing is a naming convention:
  neither file names the other, and it says nothing about which clip the game
  plays with a line.

These are path facts. They do not decode chart nodes, event timing or the
`AnimationMetaData` records, whose time-range fields remain unnamed.

Sources: [Placement Studio (Motion & Combat)][placement], [clip replacement and timing owners][placement-playback],
[format inventory][capabilities].

### 7.4 PAPR constraints and live pose-modifier data

The PAPR work decoded the supported container, entry chains, bone/parent pairs,
transform frames, weights and configuration blocks. It recovered expression
controllers and Max-style rig vocabulary. A previously missed unparented entry
explained the final known rig's entry-count mismatch.

The recorded binary/reference searches did not establish a runtime PAPR loader.
The evidence supports an authoring-artifact interpretation, but absence from
searched strings is not proof that no dynamic loader exists. Editing PAPR must
not be advertised as an established way to alter in-game driven bones.

`jiggledescriptor.xml` and `posemodifierdata.xml` are stronger runtime-consumer
leads. Their section vocabulary corresponds to inspected engine classes and
includes LookAt, AimIK, SpineTrain, RootBoneIK, LimbIK, Multileg, Vehicle and
smaller modifiers. That is static consumer evidence; a changed value still
needs a controlled runtime comparison to establish its effect.

The shipped pose-modifier text includes multiple roots, anonymous closing tags
and meaningful comments. The editor therefore performs bounded source-preserving
edits instead of normalising the whole file through a conventional XML serializer.

Sources: [PAPR container][papr], [configuration block grammar][papr-block],
[pose-modifier editor][posemodifier], [rig-behaviour workflow][rig-behaviour],
[constraint tests][papr-tests].

### 7.5 Weapon carry: sockets, mirrored carries and swap timing

Reviewed 2026-11-08 and 2026-11-09 while building a modular carry mod (1H swords
and axes on the back, the 2H sword on the hip, and a female-Kliff variant) for game
2.04.08 (executable 1.0.0.3576), mounted with DMM 4.7.4 with and without Character
Creator Enhanced 9.1.30. Archives were read only. The mod's build and measurement
scripts are local research material, not published; the clip, chart and prefab
work went through `tools/paa_motion/edit.py`, `cdmw/core/action_chart_binary.py`
and `build_prefab_socket_name_patch`.

- **The descriptor row picks the body socket.** A `PartInOutSocket` row's
  `InSocketBone`/`InChildSocketBone` (stowed) and `OutSocketBone`/`OutChildSocketBone`
  (held) decide where a part hangs. The prefab's `_attachedSocketName` does not:
  Damiane's seven 2H prefabs name `Spine2_B_Socket`, which neither of her body
  socket files defines, and a body socket that only the descriptor named
  (`Pelvis_R_SubWeapon_Socket`, inserted by the mod) carried her 2H sword in game.
  Renaming prefab sockets as well is harmless, but it is not what moves the weapon.
- **Where a weapon sits.** In the row-vector form of Section 7.2, a stowed weapon's
  origin is `inverse(child socket) * body socket * parent bone`, with the child from
  the weapon's `.sockets.xml` and the body socket from the skeleton's
  `.pab.sockets.xml`. Held, it is `inverse(Basic_ChildSocket) * RHand_Socket` (or
  `LHand_Socket`) `* hand bone`. Child sockets live in each weapon's socket file, so
  a child edit moves only the weapons that share that file. Measured on Kliff's 1H
  axe (`cd_phm_01_axe_0001.pac`): the axe lies along -Z with the head at z -0.36 to
  -0.54 and the blade along -X; children `1 0 0 0` (right) and `0 -1 0 0` (left)
  at z -0.12 put both blades outward and flat, heads 25 cm apart.
- **Female Kliff reads Damiane's files.** With Character Creator's gender switch,
  Kliff uses `phw_description_player_001.xml` and the `phw_01` and `phw_damian_01`
  `.pab.sockets.xml` files on Damiane's skeleton, so every carry edit needs a
  Damiane-side copy. Her weapon-attach bones match Kliff's, except that
  `Bip_Weapon_Attach_In_02` sits 4.6 cm nearer the spine. Which of the two body files
  the game reads was not settled; both get the same edit. Her 2H prefabs 0001 to 0007
  have phm twins of the same number (253 phw stems in `partprefabtable.pappt` do);
  that the game picks the phw twin by name is inferred, not shown. Damiane has no
  charts: Kliff's charts name `cd_phw_*` clips only for the 2H longsword and the tool
  axe. Character Creator's copy of her descriptor is the only one with
  `MainWeapon_Axe_*` rows.
- **Handedness and mirrored carries.** Damiane's 2H row holds the sword in
  `LHand_Socket`, so Kliff's right-handed draw from the left hip looks wrong on her.
  What worked in game is Kliff's carry mirrored. The right-hip socket is solved so
  the weapon's world transform becomes `S * W * S`, where S reflects the skeleton's
  left-right axis (x), with the existing child socket and per body file. The draw
  and sheathe clips are mirrored with `ClipEdit(mirror=True)` on Kliff's
  `phm_01.pab`, the skeleton they were made for; the hands land within 0.4 mm of
  the reflected original.
- **Swap timing is a chart event in clip seconds.** The hand-off between carry
  socket and hand is a `ModelAttachmentSocket` frame event (mode 0 stows, mode 1
  draws) on the chart animation, not part of the clip. Its `begin` counts the clip's
  own seconds, before speed windows. In the game's own 2H clips the event fires as
  the hand reaches the weapon (hand bone to carry bone, a coarse measure):

  | Vanilla clip | Hand at weapon | Event `begin` |
  | --- | --- | --- |
  | Her standing 2H sheathe | 0.60 s | 0.567 s |
  | Her standing 2H draw | 0.73 s | 0.767 s |
  | Her sitting 2H sheathe | 0.93 s | 0.933 s |
  | Her riding 2H sheathe | 1.33 s | 1.400 s |
  | His standing 2H sheathe | 1.13 s | 1.150 s |
  | His standing 2H draw | 0.40 s | 0.550 s |
  | His sitting 2H sheathe | 0.47 s | 0.467 s |
  | His riding 2H sheathe | 1.33 s | 1.667 s |

  Replacing a draw or sheathe clip without moving its event therefore pops the
  weapon early or late. The earlier 1H and 2H carry packs did: their 1H standing sheathe
  swapped at 0.50 s with the hand at the back at 1.10 s, and their 2H sitting
  sheathe at 0.47 s against 1.30 s. Setting `begin` to the frame where the held and
  stowed weapon origins meet fixed it. The female-Kliff events were seen right in
  game on 2026-11-08; a set of 140 retimed events across seven of Kliff's charts
  was reported working in game on 2026-11-09. The animation's end time bounds the
  usable `begin`: an event that only fits after the entry ends needs a faster clip.
  The same check exposed a clip that never reaches the weapon: those packs shipped
  one left-hip draw under eight back-carry draw names (the hand stayed 0.51 m from
  the stowed sword).
- **Per animation, not per clip.** One clip can be played by several chart
  animations with different events: Kliff's sitting 2H sheathe entry swaps at
  0.467 s and the phw entry that later played the same clip at 0.933 s. Edits go to
  frame-event instances, which belong to one animation even when the event payload
  is shared. Some socket events name no part (part index 0xFFFF) and address an
  equipment-type hash with slot 0 or 1 instead (dual-wield draws, the 1H riding
  sheathe); what the slot means is not established, and those were retimed only
  by their order.
- **Shared charts.** One chart can hold several weapons' entries:
  `basic_upper_weaponin.paac` has the 1H, axe and 2H sheathes of both genders. A
  manager serves one copy of each chart, so timing for independently optional
  parts cannot ship in separate packages; the mod ships one Timing package that
  assumes all its carry parts. Character Creator ships its own
  `twohandsword_upper.paac` (4 bytes differ from the game's; its grip fix), so a
  timing copy has to start from that copy and load after it.
- **Hip sheathes swing by physics attachment, per body socket.** The sway of a
  hip-carried weapon is neither animation (`B_WeaponIn_R_00` and `_L_00` are still in
  every locomotion clip) nor the sheathe itself (sheathe PACs are skinned to one bone).
  `character/descriptors/physicsattachment/1_pc/1_phm/phm_01.xml` simulates the
  sockets `Pelvis_L_Socket` and `Pelvis_R_Socket`: each one gets a dynamic box body
  (`_childBodyDesc`), hung from a static body on `Physics_Parent_Pelvis_L/R_Socket`
  (`_parentBodyDesc`) by a ragdoll constraint (cone 15°). Anything a descriptor row
  stows on those sockets swings, and a carry moved to any other socket is rigid.
  Damiane's file (`.../2_phw/phw_01.xml`, the one phw skeleton, so female Kliff too)
  has lanterns only, so her hip carries are rigid even in vanilla. A
  `.xml.patch` with `<insert into="Vector" match-Name="_instanceDescs">` adds an item.
  A body's `_socketName` may name a bone. To make a mirrored carry swing, mirror
  Kliff's item the same way as its socket, by conjugating with S. Seen working in
  game on 2026-11-09.
- **Damiane's own 1H moveset is the rapier.** Played as Damiane, her 1H sword is `MainWeapon_Sword_L` in `LHand_Socket` with the shield as
  `MainWeapon_Shield_R`. Her draws are in `2_phw/rapier_upper.paac` (stand, alert,
  sit), her sheathes in Kliff's `basic_upper_weaponin.paac` anims 22 to 25, and her
  riding pair in `ride_weapon_upper` / `ride_upper`
  (`cd_phw_rd_prh_00_01_rpr_*`). Kliff's back draws, mirrored and retimed (20
  events), gave her a working left-hand back carry. With two swords she draws
  through Kliff's `dualweapon_upper` entries; no chart plays the unused dual-rapier
  clips. Female Kliff (Character Creator or Heroine of Pywel) uses the same files,
  so one set of edits covers both.
- **Heroine of Pywel** adds female Kliff's axe rows with a partial descriptor file,
  so the carry's axe rows for it ship as a partial file too (Section 12.3); every
  other carry patch applies unchanged on its files.

What this suggested for Motion & Combat, then called Placement & Animations (written
before it was built; Carry & Fit's Move it and Mirror to the other side and Moves &
Speed's Timing page now cover part of it):

- resolve a stowed or held part as descriptor row, body socket and child socket,
  and edit the descriptor when moving a weapon, not only the prefab;
- under a draw or sheathe clip, plot the held-to-stowed gap with the chart's socket
  events marked, and offer to move an event to the contact frame;
- when a clip is replaced, list every chart animation that plays it with its socket
  events, since timing belongs to each animation;
- offer a mirrored carry (mirrored socket plus mirrored clips) for left-handed
  characters;
- warn when another installed mod ships the same chart.

## 8. Prefabs and reflection containers

### 8.1 What is decoded

The supported self-describing prefab family has a header, flat type/member
declarations, a revision-dependent string pool, a data header and a
pointer-addressed object blob. Version/revision differences matter: the content
hash and string pool cannot be assumed at fixed offsets for every file.

The type table is flat even when declared types reference one another.
Component headers and masks determine which members are present. Some markers
provide an explicit type index; ambiguous groups require a deterministic
supported interpretation rather than whichever candidate happens to fit.

Socket lists are a separate collection form. `SocketComponent._socketList` is
declared with member `extra` 0x100; after a non-zero count it writes a 13-byte
reference (`01`, a u32, eight zero bytes), and each `TransformSocket` element
carries a u32 index between its owner field and its name pointer. The index is
authored rather than positional: a food prop with one `SocketComponent` per
socket numbers them 0, 1, 2, while a throwing-dagger gimmick restarts each list
at 0. An object's name record may
hold several names, each after its own index (`Tool_FishingRod`, `fishingrod`). A group's
pointee closes with a length field that the walk does not otherwise read, so a
collection header that follows a group directly is read only after those
validated length fields. Measured over the shipped revision-15 prefabs on game
1.0.0.3446 (2026-10-31): 5,122 more walks complete, and 224 that used to
complete only by reading socket elements as other components now report a
partial walk. This is a decode result over the archive corpus, not game proof.

Nested prefab instances, wide components, by-value lists and large type tables
use more forms than the walk first followed. The element header ends
`u16 typeIndex, u8 override` (the effect grammar's layout): files that declare
more than 256 types write indexes such as `02 01`, and an overridden object
says `override` 1, on a group (`CustomAttributeSplineComponent`) or on a pointee
(`DecalComponent._decalInfo` with only `_tintColor` set). Overridden records
(`SplineObject3D`, `SplineDecalPointData`, `SplineDecalVolumeData`,
`CustomAttributeLayoutContainer`) open with a u16 `z` of 1 instead of 0. The
mask is as many bytes as the stated type needs: `SplineDecalComponent` (43
members) writes 6, `ScenePostProcessing` (103 members, every weather and
post-process preset) 13. Kind 6 (by-value) object lists are laid out in a prefab
as kind 7 lists are. Every object list carries the effect grammar's preamble
after its count, even when empty: `u8 withIds, u32, u32, u32 n`, then `n` u64
keys and, with ids, `n` u32 indexes (and a u32 index after each element's
owner field). `n` is usually 0, sometimes written as -1, and a nested instance's
`_childSceneObjects` can list 78 keys with no children. Revisions 13 and 14
write a list as its bare count (no kind byte and no empty byte, even when
unselected), and revision 13 has no `withIds` byte. Measured over the 51,178
prefabs of the installed game (2026-11-21): every walk completes, against
50,910 before, and none completes less. The 268 newly complete walks are all
determined. Of the walks that already completed, 16 change to the group-list
reading. None of them loses a pointee length field or a resource, and none has
more collections over-declared. A handful of values the earlier reading had
attributed inside misread objects are dropped, and objects past type 255 now
carry their real types. A `.pcg` kind 6 member still does not read this way.
This is a decode result over the archive corpus, not game proof.

The decoder exposes objects, asset references, numeric values and transforms.
The supported serialized `Transform` is 40 bytes: scale, quaternion `xyzw` and
position. A larger runtime transform structure is a different contract and must
not be written into that serialized field merely because both are called a
transform.

### 8.2 Editing and relocation

Fixed-size placement edits do not move later bytes. Length-changing reference
edits require relocation of the proven pointer sites, enclosing pointee lengths
and data-header sizes. A byte pattern that resembles an address is not enough
to establish a pointer or an enclosing object's extent.

Resource-path pointees have stronger boundaries than some name-record pointees.
Ambiguous enclosing length fields can therefore block a resize even when a
path is readable. Complete and determined walks are stricter states than
“some useful values were recovered”.

Collection insertion/removal additionally requires known element spans and a
fully recovered declared collection. A structural splice invalidates later
offset-keyed edits, so the workflow must not apply a pending edit at its old
location after a resize. Resizing (and grafting a component into) an indexed
socket list, or an object list whose preamble lists keys or sets `withIds`, is
refused: what the keys and indexes refer to is not known, and a splice would
leave them out of step with the list while the read-back still passed. The
earlier readings step over a preamble in the header search, so for them the
preamble is read from the bytes before the first element (2026-11-22, source
and synthetic fixtures only).

### 8.3 Findings that superseded earlier assumptions

| Earlier approach | Research conclusion |
| --- | --- |
| Parse type declarations recursively | The on-disk declarations are flat; nested parsing desynchronises the table. |
| Infer a component type from its presence mask alone | Multiple types can fit the same mask; explicit marker/type evidence is stronger. |
| Treat residual blob bytes as an arbitrary footer | Many are validated enclosing-pointee lengths and terminators. A remaining legacy tolerance must not be mistaken for explained grammar. |
| Scan for any word equal to a known string offset | Coincidental integers can match; relocation needs the owning pointer/length contract and output validation. |
| Narrow masks until more files appear to parse | Historical experiments reduced correct coverage; a more permissive verdict is not evidence of a correct walk. |
| Retry every component choice recursively | Nested retries multiply; the attempted corpus approach became impractical without resolving the discriminator. |
| A complete walk of a file with sockets is a correct walk | Before the indexed socket-list form was decoded (2026-10-31), 224 prefabs completed by reading `TransformSocket` elements as `SceneObject` and other components. Completion alone did not prove the reading. |

**Status:** Implemented metadata and constrained structural editing. Partial
or ambiguous assets remain restricted. No single historical walk-completion
percentage describes every prefab family or proves game acceptance.

### 8.4 Related reflection resources

PARG (emitter render presets), PASG (emitter simulation presets), PCG (convex
collision geometry), save presets (`.save`) and UI animation start states
(`.uianiminit`) use the same reflection container as prefabs and effects. Their
object data does not follow the prefab heap rules, but it does follow the effect
grammar documented in [the effect reader][effect-binary]. On 31 October 2026
(game `1.0.0.3446`) every shipped PARG (783) and PASG (42) walked to the last
byte, as did every UIANIMINIT (489, after four leading zero bytes) and 396 of
397 save presets. The remaining save preset, `miscellaneous/inputpresetb.save`,
is a 36-byte container that declares no types. Effect authoring already clones
and edits render and simulation presets through this reader; the capability
labels now record that.

All 320 PCG files walk as well. The 56 at schema revision 14 write every
collection's count without the one-byte presence flag that revision 15 puts in
front of it; read that way, and only for revision 14, they decode to the last
byte. No revision-14 effect, preset, save preset or UI animation state ships, so
the rule changes nothing else. (An earlier reading on the same day blamed the
by-value `_convexHullList` collection kind; the revision explains all 56.) A
`ConvexHull` lists face `f` as
`_indices[_firstFaceVertexIndices[f] : + _faceNumIndices[f]]`, indexes into
`_vertices`. Over all 72,035 faces of the 5,788 hulls, the median face is exactly
planar with every other hull vertex behind its plane, and 99% are within 0.3% of
the hull's size on both counts, so this reading is treated as established.
`_faceLinks` is not interpreted.

The Archive Browser shows these objects as a typed object graph, opens decoded
PCG hulls as 3D models, and leads PAE/PAEM previews with the exact effect graph.
Values follow their declared member types: `Transform` as scale, quaternion and
position (a decoded save-preset rotation is a unit quaternion), `HashCode32` in
hexadecimal and key types as integers. Member names are the only semantics; no
gameplay meaning beyond them is established, and no writer exists for PCG, save
presets or UI animation states.

**Superseded on 2026-10-31:** a padding byte followed by a small value of 1, 2
or 3 at the end of PARG/PASG pointees was earlier read as a kind tag that a
prefab-style heap walk would need. The effect grammar describes these files
without it.

Sources: [prefab reader][prefab-reader], [relocation writer][prefab-writer],
[blob closure][prefab-tail], [collection edits][prefab-collections],
[JSON import policy][prefab-json], [structural tests][prefab-tests],
[reflection-object inspector](../cdmw/core/archive_reflect_preview.py).

## 9. Game tables, localisation and item creation

### 9.1 PABGH/PABGB directories and rows

The paired files separate a row directory (`.pabgh`) from its row payloads
(`.pabgb`). The directory is not a conventional hash-bucket table. Admitted
count/key widths and row boundaries are checked against the payload, including
the row's repeated inline key where that contract is established.

The shared structured editor can append or replace supported whole rows and
rebuild the corresponding offsets. That does not decode the contents of every
table. Composite-key directory flavours and unknown row layouts have separate
read/write limits.

| Table or resource | Modelled subset and conclusion | Remaining boundary |
| --- | --- | --- |
| ItemInfo | Item identity, full stored stack count, internal name, localisation references, distinct equipment/item type and category, and supported status/price/enhancement data | Unknown layouts, opaque fields and undecoded connections are not general editable properties. |
| StringInfo | Known string-to-key records, using the table's hash contract | A new string key must remain consistent with its consumers and collision checks. |
| StoreInfo | Stock lists and supported whole-row/additive changes | Opaque prefixes/tails are preserved; all shop behaviour is not inferred from a valid list. |
| ItemGroupInfo | Known grouping rows and additive membership | New membership does not establish every gameplay acquisition route. |
| MultiChangeInfo | Supported enhancement transitions and known item-reference locations | Other payload fields retain their opaque/source-preserving treatment. |
| Recipe and reward families | Current bounded recipe, item-reward and ItemUse reward codecs and their verified connections | Unknown connections, missing ingredients/tools/rewards and unmodelled consumers block a complete item plan. |
| PAPPT and icon registries | Supported part/prefab bindings and icon registrations | Registry structure, stem/hash identity, referenced assets and source conflicts must all agree. |
| 130 further game tables | Closed field layouts for skills, characters, NPCs, inventories, knowledge, missions, quests, stages, gimmicks, conditions, interactions, effects, regions, factions, mercenaries, vehicles, bounties, AI and UI tables; constrained in-place edits of whitelisted fixed-width fields, and of any other fixed-width scalar the layout proves when the experimental option is on (Set only; keys, counts, indexes, types, variant tags and presence flags stay locked) | `479,304` shipped rows across `140` tables decoded on `1.0.0.3999` (`25` rows use virtualized condition readers and are refused); `dyeingcolorpalleteinfo` / `.dlc_01` unmodelled; BitmapPosition is boundaries only; no edited table has been loaded by the game. |

Targeted decoder correction, 2026-10-23, against `9d542c85` plus the scoped
ItemInfo patch: stack counts use the full eight-byte field; the earlier u8 item
type is separate from the later u16 category. Category discovery walks the second
LocalStringInfo description and u32 level requirement rather than requiring
seventeen zero bytes. Retained fixture rows and focused constructed regressions
cover large counts, separate classifications, nonzero descriptions/requirements,
clone preservation and existing field adapters. Stored u64 values do not widen
the supported positive-u32 stack edits or admit high-word source rows through
those adapters. The `.cditem` wire formats remain unchanged. This is source and
fixture evidence, with no new game, save, rendering or native-admission claim.

Item settings extension, 2026-10-24, against `82ece562` plus the scoped adapters:
tier u8, required level u32 and durability u16 retain `item.properties@1`.
`item.properties@2` adds repairs, item-rule flags, extraction reward references,
use actions and full-width quantities. A bounded address-free grammar qualifies
all 115 ItemInfo field spans and discriminated ItemUseInfo payloads. Declared
icon/prefab/animation and use/recipe fields replace scans on qualified layouts;
resource hashes and recipe IDs have separate rebinding namespaces. PriceFloor
amounts occupy eight bytes followed by a separate symbol word; raw stat counters
occupy eight bytes and enchant levels two. Full-width edits retain these complete
storage values while preserving the legacy 32-bit views and frozen recipe.

Repair resources, supported extraction rewards, use definitions and established
action references are checked and pinned to source tables. Usable-item templates
can compile without equipment meshes through both deployment routes, retaining
source appearance/actions. The background catalogue preserves cancellation and
stale-result guards. Unknown layouts, missing dependencies and ambiguous edits
refuse. Equipment defaults remain v1; extended/usable recipes explicitly require
v2 support. All 15 retained legacy rows qualify; current layouts, integer limits,
unassigned-byte preservation and package/UI flows have owned constructed proof.
Golden replay remains separate historical byte evidence. Timer units, raw enum
meanings, current game effects, saves and independent native registration remain
unverified. Stored endurance 65,535 does not establish an unlimited-durability
sentinel, and known resource roots do not prove complete engine lookup closure.

Stat-family extension, 2026-10-24, against `8e9ed31b` plus the scoped adapters:
`item.stats@1` adds/edits/removes regeneration maxima and regeneration i64 counters,
and u8 level-based parameters, within existing enhancement levels. It replaces or
inherits the equipment passive skill list with u32 key/level pairs. Typed declared
list spans preserve all other stat families, prices, buffs and ItemInfo fields.
Final status/passive references, including inherited entries, are checked and
source-pinned. Named use-action skill, condition, sublevel, character, sequencer
spawn and level-gimmick-scene references also receive existence/directory checks;
unnamed integers and runtime aliases remain unresolved. V1 recipes and property
versions 1/2 retain their exact schemas. Constructed legacy/current rows, headless
controls/native presentation and both synthetic deployment routes provide scoped
proof. The level-based byte is not established as a flat amount or scaling
formula, and raw skill levels have no verified gameplay range. Native admission,
complete reference closure, game/save effects and rate/timer units remain open.

Inventory extension, 2026-10-24, against `08a3c63b` plus the scoped adapters:
`item.inventory@1` edits consumable flags, raw u32 type/tag IDs, u8 quick-slot/alert
selectors, reserve-slot/condition pairs and transmutation material eligibility.
The group pair is u16 group key plus a raw u32 parameter; no quantity meaning is
claimed. Stack editing now accepts exact positive u64 text, preserving the legacy
u32 recipe path for small edits. Final material item/gimmick/group and reserve
slot/condition dependencies, including inherited entries, are checked and pinned.
Complete declared-field resizing preserves unassigned bytes; all earlier package
schemas stay frozen. Constructed legacy/current rows, headless/native-presentation
controls and both synthetic deployment/rebuild/removal routes provide scoped
proof. Tag/type namespaces, byte enum names, group-parameter semantics, native
admission and game/save effects remain open. Save-at-use/logout-at-use overrides
use the separate definition capability below.

Definition extension, 2026-10-24, against `da6a54c6` plus the scoped adapters:
`item.definition@1` covers secondary descriptions/knowledge, item links/bundles,
remaining flags, occupied slots/compatibility and sharpness, presentation
references, and world/economy fields. All earlier recipe/capability schemas stay
frozen. Secondary text takes an observed source namespace and owns new numeric
localization keys. Direct typed references are checked and source-pinned;
CraftToolInfo has a u16 key, map icons resolve through StringInfo and UI texture
XML/DDS, and missing/ambiguous/changed dependencies refuse. Equipment hashes and
indices must be witnessed in supported source rows.

Read-only static inspection of the local **1.0.0.2976** executable resolved the
sealing reader at RVA `0x1531f00`: a common ItemInfo reference and u64 count are
followed by item (0), gimmick (1), UTF-8 tag (2), character (3), tribe (4), or empty
(5) payloads. Read sites and typed call targets agree with the embedded schema;
this is function-level evidence, not equivalence to the complete build 3790
executable. Unknown discriminants refuse. Independent legacy/current byte
fixtures, headless/native-presentation editing, closed admission and both owned
deployment/rebuild/removal routes establish source support. Respawn stays raw
u64, sealing money stays raw u32, and inventory routing stays a generation-sized
u16 array. Enum meanings, timer units, recursive engine closure, native admission
and game/save effects remain open. No ASI/game execution or packaging occurred.

Behavior/stock extension, 2026-10-24, against `0070351f` plus the scoped adapters:
`item.behavior@1` adds the 29 remaining complete roots for classification and
metadata, drop defaults, pages/inspection, docking/inventory events, currency,
and conditional icons/prefabs. `item.overrides@1` adds declared complete-field
stock replacements, including variable-sized values, with immutable identity,
exact source preconditions and directory reconstruction. All previous wire
schemas remain frozen; stock packages allocate no dummy IDs. The existing studio
settings page now writes a stock package directly without a new-item plan.
Localization references reuse qualified existing entries; new localized text
still uses the independent new-item route.

Category/character-group/item-group references use u16 keys; docking's NPC-only
field is a u32 ConditionInfo reference. Both default-subitem positions accept the
established 0/3/9/14/15/16/17/18/255 storage branches; only 0/3/9 carry u32.
Tag 0's namespace, discard-Y raw bits, currency price-floor units and remaining
enum/hash meanings are not inferred. Prefab scales are finite float32 triples.
Known ItemInfo references and decoded prefab/material/effect resources are
traversed recursively with cycle, size and cancellation checks and source
witnesses. Borrowed records participate in stock-edit conflicts. Opaque source
rows, auxiliary condition/effect payloads, implicit runtime lookup and lifetimes
remain exact-source dependencies with partial closure.

Independent legacy/current byte fixtures, package admission, both owned
physical/virtual composition routes, rebuild/disable/removal, cancellation,
source-change refusal and headless native-presentation editing establish source
support only. No executable/game/ASI execution, real archive writes, packaging
or publication occurred for this extension. Native admission, game behavior and
save compatibility remain open. The nearest feature contract owns selectors and
the closed wire shape; no new schema dump or licensed input is committed.

Gameplay-table extension, 2 November 2026, on the installed game 1.0.0.3479 (base
plus `dlc/dlc_01`, data of 1 November). The 30 October serializer extraction from the
1.0.0.3446 executable was rebuilt byte for byte, then given a reader root for every
table, found through each class's read-failure member names. The closed schema now
covers 140 of the 142 table families (208 of 212 non-empty pairs, 310,039 rows); StringInfo
keeps its own reader and BitmapPosition (10 rows) is left out. On the installed data,
310,026 rows decode to the exact row end with the inline key equal to the directory key
(composite-key tables compare all 8 or 12 key bytes); the other 13 stop on a closed
refusal and none on a misread. The CharacterInfo reader tree of 3446 matches the 3479
executable event for event, apart from one helper call.

What the generic extraction missed, each fixed from the disassembly: incremental-link
`jmp` thunks and tail-called fixed-width reads; an outer fixed loop around a counted
list (CharacterInfo's friendly-knowledge data is three lists); u8 jump-table switches,
tagged records (common fields, then a per-tag payload) and two-level switch tables such
as ConditionInfo's 129 primitive cases; per-element presence flags and early returns that
make a member nullable; inline key lookups misflagged as branches; registers clobbered on
error paths (SubLevelInfo's u8 reads); and text values longer than 4 KiB (gimmick state
scripts reach 12 KiB). ConditionData's u16 type resolves through the game's enum name
table (pointer array at RVA `0x5cf56a0`) and the RTTI vtable named `ConditionData_<name>`:
this agrees with the constructor scan on 405 types, corrects 6 where that scan had taken a
base or neighbouring vtable, and recovers the 91 whose constructors are obfuscated. The
mutated-code section (RVA `0x7a35000` onward, byte-identical in the runtime dump) is mostly
plain x86 that hides read widths as `add`, `sub`, `xor` or `and` with a stored dword; folding
those recovers BuffData variant 92 and most mutated condition readers, and the trigger
handlers `ForceField` and `DetectTriggerExpansion` were identified from the vtables their
obfuscated constructors store. A first draft of this extension reported 223 refusals as
obfuscated; 163 of them (QuestInfo and NpcInfo) were in fact an extractor crash and a
misflagged lookup, and an expression-literal case had been modelled as one byte without
its payload. Shapes for StageInfo, ConditionInfo, GimmickInfo, FactionNode and the last
73 tables came from four Codex research runs; each was checked against the disassembly
and the full corpus walk before adoption.

Three readers sit in VM-style mutated code (register shuffles through `pushfq`/`xchg`/`xor`
chains) that static folding does not resolve, in every executable build examined (3424,
3446, 3460, 3462, 3479). One of them, BuffData variant 74 (`AddSubLevelBuffData`), was
recovered by emulation: unicorn runs the 1.0.0.3479 BuffData reader inside the runtime
memory dump (start-up state included; heap reads served as zero pages, allocators and
system-DLL calls stubbed, a real `pa::DeserializerMemory` as the stream). On the only shipped
row (Skill 65145) it reads two u32 and the row then ends exactly; 23 randomised payloads give
the same two reads, so the shape is fixed. The two condition readers (`ConditionData_DayOfWeek`
and the reader shared by `CheckVoxelType` and `NavigationMoveType`) still refuse 13 rows
(11 InteractionInfo, 2 ConditionInfo): under emulation, with constructed objects and a real
deserializer, they return without reading or spin past 200 million instructions, which looks
like anti-emulation rather than an empty payload. `static_table_records.py` exposes each record's top-level fields,
which the Archive Browser preview shows, and rewrites only whitelisted fixed-width fields
in place (inventory slot counts, skill max level, cooldown and low-resource flag, bounty
increase, mercenary hire and summon limits, character scale and companion call cooldown,
gameplay variable defaults), proving that no other byte changed. Owned constructed rows
for every table and an opt-in installed-corpus test cover this.

Nested members are offered the same way once their width is the same on every shipped
occurrence: DropSetInfo's per-drop chance and minimum and maximum quantity, CharacterInfo's
equipment drop chances on death and when thrown, and each CharacterLevelData's experience.
An edit names the row key and the member path (for example `_list`, 2, `_percent`), and the
member must exist exactly once at that path. Character stat lists stay closed: their entries
are positional and nothing proves which index is which stat. Buff values sit in unlabelled
variant payloads and quest rewards are not named members, so neither is offered.

DMM merges table mods record by record, ignores a mod's copy of a DLC table, and turns a
changed base row into a whole-row replacement of the DLC's row with the same key. An edit
therefore lands in the copy the game reads: a row the base table supplies is changed in
place, a row the DLC replaces is changed in its DLC version and that whole row is placed in
the base copy (so the DLC's own values survive), and a row only the DLC has is refused. On
the installed data the inventory table's Character bag is DLC-supplied; its composed base row
carries the DLC's 31,229 bytes with only the edited two bytes changed. Archive Browser's
**Edit Game Table Values...** and Create New Item's **Game table changes…** write these edits
into DMM mod folders. It is byte-level evidence only: field units, gameplay effects and game
acceptance of an edited table are untested.

**Existing equipment dye materials** (27 December 2026, Unreleased changes
on CDMW `6f3c7278e`). On game build `1.0.0.4090`, the installed
`PartPrefabDyeSlotInfo` base table contained 1,703 model records. The three
`PartModelPropertyDyeInfo._tag` strings are separate from the three
`PartSubMeshDyeData._dyeSlotNo` bytes. Across defaults and property overrides,
11,385 active channels had a `cloth`, `leather` or `metal` tag. An active slot
can also have an empty tag, and some inactive channels contain a tag. Both
cases stay untouched. Multiple parts can share a slot. No two nonempty
default tags on a shared slot in the same model differed in this sample.

Browse Archives' **Edit Dye Materials...** uses the
[dye row codec](../cdmw/core/partprefab_dye_table.py) and
[tag editor](../cdmw/core/dye_material_tags.py) to rewrite only selected tags.
The directory reflects any change in string length. In-memory edits and
restoration across all eligible bindings preserved the slot numbers. In a
separate export for `cd_phm_00_ub_0054_06`, switching six shared tags from
metal to leather increased the body by 12 bytes. The loose files and DMM
archive read back identically, and reopening the recipe reproduced the
edited table. All 20,865 slot entries and the other 1,702 rows were unchanged.
The [regression tests](../tests/test_dye_material_tags.py) cover the codec,
the DMM package on owned data and an opt-in installed-table check.

**Cloth shading after a dye change** (1 January 2027, Alpha.18 report,
source changes on CDMW `0d86f506b`). A player reported that Wanderer of Faith
Leather Armor kept its Leather to Cloth appearance in gameplay. On Elegant
Carmine Leather Armor the Cloth to Leather and Cloth to Metal results looked
different after moving the dye shop highlight. The paired screenshots still
show the material icon on the original slot. They do not establish that the
game reset the tag or that the highlighted brightness should persist.

Read-only inspection of the local dye table (body SHA-256 prefix
`62ba346e8096c15`) and material files found five default R tags sharing
zero-based slot 4 on `cd_phw_00_ub_00_0170.pac`. All five corresponding
`SkinnedMeshCloth_Ver2` materials use Velvet, sheen 0.3 and
`_clothMaskBit=1`. The lower-body PAC has no active tags. On the Wanderer
upper-body jacket (`0166`), slot 3 uses R and B with mask 2. A tag change
alone leaves these masks in place. The bits cannot be reconstructed from
tag names alone. Among 44 inspected PHW upper-body files, the property 0
Cloth_Ver2 sample included 22 active Leather channels with their bit set
and 20 Cloth channels with it clear.

In one four-target Cloth_Ver2 G-buffer pixel shader (DXBC SHA-256 prefix
`763ae78831bdb5d0`), the flags at byte 264 select R, G and B of
`_colorBlendingMaskTexture` with bit values 1, 2 and 4. A sufficient sum
of the selected channels enters a cloth branch that zeros the metallic
component before subsequent processing and supplies cloth category and
sheen. This establishes a separate surface control. The active gameplay
permutation, runtime parameter overrides and the shop's highlight effect
were not observed.

The [optional mask adjustment](../cdmw/core/dye_cloth_mask.py) clears only set
bits of explicitly changed Cloth channels on supported single-property
models. In memory, both slot 4 conversions on Carmine changed exactly five
bytes in the 136,734-byte sidecar (original SHA-256 prefix `784039c53dee87b`).
The reverse conversion on Wanderer slot 3 left its sidecar unchanged.
[Fixture checks](../tests/test_dye_cloth_mask.py) cover exact matching,
preservation and DMM archive read-back.

**Player report in gameplay** (received 2 January 2027, Alpha.18 cloth
mask test build based on CDMW `0d86f506b`). A player followed the slot 4
instructions for Elegant Carmine Leather Armor and supplied two screenshots
outside the dye shop. With only the **Edit Dye Materials...** mod enabled
in DMM, the gold pattern along the skirt hem looked dull. Adding the
**Test cloth mask…** mod made the pattern catch the light again. The player
confirmed that this was the intended finish. This supports clearing the
matching mask bits for this outfit. The player did not specify whether they
chose Leather or Metal. Other outfits, mixed tags on one slot and the exact
runtime shader path remain unverified.

**Combined DMM export** (2 January 2027, changes based on CDMW `9731931b4`).
**Adjust cloth shading** applies the same mask changes as the separate test
mod. The [editor](../cdmw/ui/archive_browser/README.md) includes the reviewed
material files and edited table pair in one archive. Synthetic checks verified
read-back, reopening and removing the adjustment on a subsequent save. The
player tested the two-mod version. The combined archive still needs a gameplay
check.

Historical game observations establish acceptance of selected appended item/string
records and shop substitutions. They do not establish arbitrary table rewrites.
Later virtual-item observations are narrower experiments described in
[Section 13](#13-virtual-loading-native-resources-and-saves).

Sources: [structured table editor][structured-tables], [ItemInfo][iteminfo],
[StringInfo][stringinfo], [StoreInfo][storeinfo], [item groups][itemgroup],
[enhancement rows][multichange], [recipe/reward codecs][core-notes],
[icon registry][icon-registry].

### 9.2 PALOC localisation

The flat PALOC record model carries category, reserved value, UTF-8 key and
UTF-8 text; its count is a footer. Reading the count as a leading header was
an incorrect starting assumption. Keys need not be numeric, and empty text is
a valid record value.

Variable-length translations can be rebuilt from the known records. Category
names inferred from key prefixes are descriptions of observed content, not
declared enum names. Current assets also include a supported version-0 container
with a 512-byte header and LZ4 payload. Unedited containers retain their original
compressed bytes; edits preserve opaque header data while updating admitted sizes.
Unknown versions or malformed payloads are refused.

Current installations can split each language into several tables such as
`<language>/item.paloc` and `<language>/aidialog.paloc`. Discovery retains the
original table paths and matches reference keys within their table identity.
Current split tables take precedence over obsolete monolithic tables for the
same language; repeated keys in different tables are not the same record.

Game localisation and CDMW interface localisation are separate systems. Editing
PALOC does not translate the Python/Rust application UI, and adding a UI language
does not rewrite game dialogue or item text.

Sources: [PALOC reader/writer][paloc], [flat-table tests][paloc-tests],
[container tests][paloc-container-tests], [Translation Studio][translation-studio].

### 9.3 Creating a complete item

A new visible mesh is only one part of an item. A complete plan can require item
and string identities, localised text, recipes/rewards or shop stock, group
membership, prefab and part registrations, meshes, materials, textures, icons,
effects and accompanying physics.

Source-bound identities must survive plan review, export, updates and removal.
The mounted modded source and the original game baseline are different inputs
and must remain distinguishable. A package that validates against a modified
donor cannot silently claim to depend only on stock game bytes.

Game 1.0.0.3446 (the DLC update) changed several identity conventions, checked
against the shipped tables on 2026-10-31. Many DLC rows, and some base ones,
spell the icon string `itemicon_prefab_<stem>` in lower case. Every DLC ship part
borrows one dummy model stem, `cd_t9999_empty`. A compact stock line's result
type is byte 8 of its drop data: 0 is an item, 1 property (the `_Owner` shops),
9 furniture and 3 a sell-only category line, so the 20 property, stable and
furniture shops hold no item line to shape a new one after. In-game behaviour
of those conventions has not been re-tested.

Reviewed 2026-11-25: the Create New Item studio gained four routes that reach the
export, and several viewport aids that do not. Evidence is source, owned-fixture and
headless Qt tests plus read-only reads of the installed game; none has an in-game
observation.

- *Table edits and `.cdpatch` companions.* A `cdmw_cdpatch_v1` recipe attached to a draft
  is compiled into the DMM export after the item's own table edits, against the table
  bytes the plan already holds, so a relative rule stacks on the item's change to the
  same table. Planning stops, with the reason, for an item package, a table the studio
  does not write (it writes nine: `characterinfo`, `dropsetinfo`, `gameplayvariableinfo`,
  `inventory`, `mercenaryinfo`, `skill`, `wantedinfo`, `aimovespeedinfo`, `gimmickinfo`),
  a table the game lacks and a refused or conflicting recipe. How the game treats the
  edited rows is unverified.
- *Per-part texture overrides.* A draft keeps each override as (material, parameter,
  digest of a DDS in the shader texture store). Planning binds it on that one material
  wrapper as an item-owned file that keeps the source texture's kind suffix, so the
  registry and DMM still classify a normal map or mask by it, and the item gets its own
  model family. Item packages, items with variants, a texture missing from the store and
  a part the model no longer has stop the plan. Whether the game accepts such a rebound
  texture is untested.
- *Game dye palettes.* The `dyecolorgroupinfo` table holds ten groups of 109 swatches in
  the November 2026 game. Each `_dyeColorDataList` is a u32 count followed, per entry, by
  a 4-byte colour and a u32 condition key; the colour is read as the engine's B, G, R, A
  `Color`, following the measured prefab `Color` convention, and a DLC row replaces the
  base row with the same key. Read-only decode of the installed tables; no dye was
  compared in game, so the byte order is inferred, not confirmed.
- *Step 4 and test dyes.* The unified **Stats, Perks & Prices** step regroups existing
  editors, adds ladder and bonus-level curve tools bounded by shipped ranges, and shows
  raw stored values; the viewport test dyes and the Layer Mask channel highlight are
  presentation state and never enter a draft, texture or package. These make no claim
  about balance or in-game dye appearance.

*DLC ship parts* (reviewed 2026-11-25 on game 1.0.0.3732, read-only over the installed
archives; source revision `rr/dlc-ship-parts-179e33`). A ship part does not reach its model
through its prefab list: that list names only `cd_t9999_empty` and carries the hull
selectors. The chain is ItemInfo `_gimmickInfo`, `_dockingChildData` (all 63 sails, socket
`B_GMK_05`) and `_changeCharacterDockingChildDataList` (one record per hull socket on the
39 figureheads, sterns and cannons) to GimmickInfo `_prefabPath`, then
`object/bin__/<path>.prefab`. A sail's prefab draws a rigged `.pac` whose `.pac_xml`,
meshphysics and havokphysics `.hkx` sit at the same relative path under
`character/modelproperty` and `character/bin__/...physics`; the other parts draw `.pam`
meshes named by `.pami` files and nest child prefabs, each instance placed by
`_worldTransform` (scale, rotation quaternion x y z w, translation). Measured: 102 parts,
all only in `iteminfo.dlc_01`; 172 gimmicks (one shared by two cannons), all only in
`gimmickinfo.dlc_01`; 258 prefab files, all decoding to the end; 21 `.pac` and 150 `.pami`;
39 parts name 63 textures the archives lack. Hull eligibility is only the worn entry's
selectors (`verybigboat_<hull>_none`, the standard hull `verybigboat_none`); every docking
record's character key is 0. GimmickInfo rows bind back through `_gimmickName` (text key
`gimmick << 32 | 0x200`) and `_convertItemInfo` (101 of 172). The six ship shops are DLC-only
store rows, and a ship shop line's `sub_data` names a shared per-tier reference rather than
the item. Ship blueprints (`Recipe_item_*ship*`) name no part key directly; they go through
ItemUseInfo, which CDMW has not decoded for ships.
CDMW now writes ship-part overrides and clones to the DLC layers, relying on DMM 5.2.2's
release note that a mod's copy of a DLC table mounts record by record. A clone copies every
bound gimmick under new keys and owns its root prefabs and the files its edits touch; a child
prefab it owns gets a same-length name, because child prefabs are named in the type table.
The read-only sweep (`tests/test_ship_parts_corpus.py`) plans a clone with a material edit
for every part, rewrites real prefabs and decodes them back; of the 566 cross-hull pairings
356 are backed by a shipped donor and 210 refused. None of this has been mounted by DMM or
loaded by the game: DMM's DLC routing, cloned gimmicks, cross-hull scale and sail cloth on a
reshaped sail are unverified.

**Conclusion:** Successful geometry conversion is not complete item creation.
The dependency graph and every required registry consumer determine whether
the final item is complete.

Sources: [New Item workflow][new-item], [independent item contracts][independent-items],
[resource-family resolution][item-family].

## 10. Effects and particle rendering

### 10.1 Definitions, inheritance and authoring

PAE/PAEM resources use reflected definitions, including embedded emitter
overrides, spawn/simulation/render settings, materials, timelines and curves.
The supported reader retains byte offsets and keyed collection identities.
Selected numeric edits and bounded reference changes can be written back.
This is not unrestricted collection/string resizing.

Since 31 October 2026 the Archive Browser opens a PAE or PAEM with this exact
decoded graph, ahead of the older candidate-offset scan; all 300 effects and
emitters sampled from game `1.0.0.3446` decoded to the last byte.

An emitter's position in a collection is not its identity. Inherited entries,
removals and inserted overrides must resolve by their explicit IDs or lookup
keys. Positional flattening previously assigned the wrong colour curve and
resurrected removed parent entries. An omitted override can legitimately inherit
its value; supplying an independent guessed default changes the effect.

Bare inline-emitter labels are not automatically external
`effect/binary__/emitter/<name>.paem` dependencies. Explicit `emitter/...`
paths and inherited PAEM type references still require real resources.
Suppressing all missing-emitter checks would conceal a different class of error.

Scoped headless review on 2026-10-24 used the installed `1.0.0.2976` resources
(Steam build `25477059`) and the existing preview services at `6cbd9bce`.
Eleven effects decoded, and all 39 render-enabled emitters agreed with CDKit
0.3.0 on burst counts and lifetimes after applying CDMW's existing minimum/range
guard. Disabled emitters were excluded explicitly; display labels on fully inline
`EmitterData` objects were not treated as missing inherited files. Four placement
packages validated, and the existing read-only proof prepared weapon, armour and
accessory effect grafts. All PAMT and 66 re-read source payload hashes, plus PAZ
size/timestamps, were unchanged; whole PAZ hashes were not calculated.

Those initial checks establish decoded values and package structure, not preview
pixels. The windowless material-capture entry point does not execute the particle
overlay simulation. Unsupported spawn shapes remain explicit limitations.

Deeper headless review on 2026-10-24, confirmed by `9443daa2`, found four sprite
emitters across 12 real effects incorrectly routed through mesh rendering because
they retained an unused `_meshObjectFileName`. One such mesh was absent, hiding
the firefly emitter in `fx_hit_common_fire_attach_a_loop`. CDKit 0.3.0 independently
reported geometry type 0 and rendered that isolated emitter without the mesh.
CDMW now ignores mesh references for geometry type 0, including its omitted
default and explicit overrides of inherited mesh mode. The four inspected
geometry-type-2 mesh emitters retain their complete geometry. Four corrected
placement packages validate. A CPU replay using the production Rust simulation
and the real firefly descriptor, with a controlled point-spawn selection, changed
from zero particles to nonzero output. The original surface-spawn mode still
requires a valid target and volume; this is not a claim that it spawns everywhere.
The selected 45 payload and PAMT hashes were unchanged. No CDMW particle pixel
capture, packaged viewport or in-game appearance was verified.

The tracking-way resource contains a non-drawing carrier with three children,
two using ribbon geometry type 4. CDKit's headless preview produces ribbon points
along its sample route. That route is preview input, not recovered game motion.

A headless follow-up on 2026-10-24, confirmed by `12d89d68`, established one
carrier control correction. In the real tracking-way file, setting the carrier
spawn count to zero gave zero particles and ribbon points in CDKit; CDMW had
continued drawing all three children independently. CDMW now suppresses a
parent-driven emitter when its resolved ancestor cannot spawn, using unique
variation IDs, both directions of the link and explicit parent-driven spawn
mode. Missing or ambiguous links are not guessed. Render visibility remains
separate: a hidden carrier can still create children. A second real effect
retained its unrelated emitter while its zero-count carrier's child stopped.
The four original real-effect descriptors were unchanged by the correction.
A windowless CPU replay through the production Rust simulation confirmed that
the corrected zero-count route no longer supplies child draw instances; this
is not particle pixel capture or in-game proof.

The initial ribbon follow-up compared native frame exports for the route, two
standalone ribbon effects and a second carrier effect. Both standalone ribbon
exports reported zero ribbon points despite geometry type 4. This limits CDKit
as an oracle for general ribbon behaviour.

A complete read-only motion-field inventory on 2026-10-24 inspected the installed
6,447 `.pae` definitions and 560 `.paem` templates. The game executable remains
1.0.0.2976 (SHA-256 prefix `57da440d72f4`); the preview source still includes the
`12d89d68` carrier correction. Across 434 emitter declarations with named paths or
the dynamic flag, 252 name paths without that flag and 182 declare it. These are
file declarations, not verified active game instances. All 33 distinct referenced
path files exist under `miscellaneous/splinedata/`. They contain 177 3D control
points across attribute, nested-element and typed-item XML layouts. Four point
positions are omitted, requiring constructor defaults. Declared spline names
match the references after case normalization. Static path data is therefore
available; the tracking-way sample route is not a substitute for it.

Fresh DXC disassembly from the installed `0017` shader package identifies the
tracking material's `GPUParticleUpdateCS`, spawn-point update, render-command
generation and particle vertex entry points. A full tracking-update permutation
actually reads the path-transform buffer, a four-pose emitter-history buffer and
its spawn/history counters. This is instruction-level evidence beyond reflected
field names. The inspected vertex path consumes grouped particle spans and
segment counts. It does not establish how each real effect populates those
buffers or selects the active permutation.

Further static tracing of those installed shader payloads establishes conditional
consumer rules. The checked payload SHA-256 prefixes are `7fcad2def981b61a`
(tracking update), `b946736f1df1d13f` (spawn-point update) and `ef0baf06fc52a8ae`
(particle vertex shader), from the installed 1.0.0.2976 files:

- Life curves use `u = (127 * progress + 0.5) / 128` with the bilinear-clamp
  sampler. Progress divides particle elapsed time by its half-precision lifetime;
  repeating it requires both the variable flag `0x40000` and constant flag `1`.
  The preview already preserves the 128 packed samples and uses the corresponding
  interpolation mapping. A check of 15 real tracking-way curves found no lost
  samples, so this does not justify changing that sampler.
- A texture-backed move-track branch reads position/scale and orientation from
  two rows at `v = 0.25` and `0.75`, using the same fixed sample-coordinate
  convention. The native follow-up below also checks the complete baker for
  the observed modes and the host's mode/speed packing. Controller resource
  preparation and caller state still prevent a complete playback contract.
- In the examined vertex permutation, render flag `0x40` connects adjacent
  particles within a span; `0x80` also checks the packed spawn-group ordinal and
  count. Each surviving pair is subdivided by the segment count. Two-point trails
  use linear positions. Longer trails use uniform cubic B-spline weights over
  four neighbours, with extrapolated endpoint neighbours. State checks still
  gate drawing. The declared next-particle field alone is not its connection rule.
- The spawn-point writer shifts its four-pose history on nonzero spawn events,
  updates the event number and accumulates admitted spawn counts. The tracking
  update uses event matching and those counts to interpolate history, with
  separate startup branches. Uniform wall-time samples do not reproduce that
  population rule. The particle age write adds emitter delta time separately
  from the capped simulation step used elsewhere; the host clock mapping remains
  unproved.

A bounded CPU interpretation of the selected compiler arithmetic checked sample
coordinates, repeat conditions, span/group boundaries, subdivision, smoothing,
endpoint continuity and history-count formulas with controlled inputs. It did
not execute the compiled shaders or recover running-game buffers. Authored
ribbon-connection flags and segment counts in the real files do not prove that
host upload preserves those bits unchanged or selects this permutation.

The shader pass reread the selected effect and three shader payloads unchanged,
and fresh DXC output matched the analysed instructions; the two package PAMTs
stayed unchanged. The earlier corpus recheck covered 7,083 payloads and three
PAMTs; whole PAZ hashes were not calculated.

Infinite-life particles after their authored life remain an open question
(read-only census of the installed resources, 2026-10-26). Of 7,007 PAE/PAEM
files, `_isInfiniteParticle` is set on 1,585 spawn records: 181 also set
`_useCureveRepeat`, 416 clear it and 988 omit it. The decoded rules above cover
curve progress (it clamps without the repeat flags) and retained slots for native
surface births; neither establishes whether position keeps integrating force once
the authored life has ended. Torch 4 (`fx_fire_torch_a__torch4`) shows the
consequence: its flame is 16 sprites with a 0.32 s life, 2.5 m/s² lift and no
curve repeat, so integrating forever carried it out of the preview within a
second. Its `fx_seq_fire_tiny_08a_emi_4pack` flipbook is a seamless loop; every
one of the 32 cells in each channel holds a full flame (5–9% mean coverage, no
fade-out cell). The preview now holds such particles at their end-of-life
position and keeps cycling their flipbook once per life. Both are preview
choices checked by a CPU replay of the real descriptor, not a pixel capture or
an in-game observation; how the game keeps a torch flame alive is not yet
decoded. The same flame emitter is authored as a ribbon: `_geometryType` 4,
render preset `child_fire_tiny_08a_ribbon_uber_loop`, the 0x40 connection bit in
`_gpuParticleRenderingFlags` (3584066), and a precomputed
`_particleAverageDistance` of 0.0565 m along Y between its 16 particles. That
spacing suggests a tall connected strip in game, which the preview, drawing type
4 as sprites, does not reproduce.

A replay sweep of 6,435 decodable effects (26,548 emitters) through the
production Rust simulation, 2026-10-26, separated preview gaps from authored
behaviour. 11,426 emitters play once and finish, which a preview replay now
covers. Of the continuous emitters that draw without a chosen surface or mesh
geometry, 4,812 stayed visible; 73 of those that faded had an authored particle
cap thinned over expired bursts, now counted only over live ones. The remaining
faders are mostly infinite decals whose authored opacity ends at zero, and
looping collision bursts with no spawn interval. 296 continuous emitters
travel several metres, mostly vector-field particles that the preview moves in
straight lines. Eleven effect stems contain a dot (for example
`fx_fire_common_b__fire0.5m`) and were unreadable until the reference suffix was
read from its end.

Native path preparation, baking and host handoff, reviewed 2026-10-24 against
CDMW Effects source baseline `0b5fca04` and the same installed 1.0.0.2976
executable (full SHA-256
`57da440d72f4db974f25fef047cf84c4dadd999a88cb2a3c5af4c9bd67fde1e7`):

- The current `SplineObject3D` constructor, point factory and enum registration
  establish cubic Bezier as the omitted curve mode, Linear as mode 2, zero as
  the omitted position, and tangent offsets as separate point fields. This
  replaces reliance on the historical scalar-spline evaluator for these facts.
- The actual baker at RVA `0x274f930` emits 128 samples at
  `float32(i * float32(1/127))`. The first RGBA row contains position XYZ and
  scalar scale; the second contains orientation converted to four quaternion
  components. Its upload caller constructs a 128-by-2 texture. These are native
  instruction findings; the complete baker now also runs in isolated CPU probes
  for the observed modes. Texture upload was not executed.
- The baker's custom-key wrapper at RVA `0x274f690` chooses the stored-key
  interval and maps it to a segment index plus fractional parameter. The cubic
  position controls are the start position plus its outer tangent and the end
  position plus its inner tangent. The four explicitly Linear paths use scalar
  float32 interpolation. Equal segment spacing or a distance reparameterization
  is not a substitute for this stored-key branch.
- The nonempty post-load preparation at RVA `0x274cdf0` preserves the supplied
  keys, positions, rotations, scales and tangents, assigns each point its spline
  group identifier and replaces zero normals with Y up. It does not normalize
  other normals. This passed for all 177 real points; eight owned cases also
  checked both custom-key flags and preparation input flags with nonuniform
  keys. Generic XML/reflection loading, inheritance and empty-resource
  allocation were not replayed.
- The complete baker, admitted arithmetic helpers and nonempty preparation run
  in private CPU memory with owned objects and preallocated output. All 4,224
  position samples again match independent float32 arithmetic bit for bit:
  3,712 from 29 default-mode paths and 512 from four Linear paths. Scalar scale
  interpolation also matches. The earlier ten owned position cases remain
  separate evidence.
- All 33 paths also pass an independent geometric orientation comparison. The
  27 default `Tangent` paths use tangent plus global Y up; six `TangentAndRoll`
  paths interpolate and normalize point normals. Cubic tangent sampling uses
  local segment offsets of float32 `0.0005` and `0.001`, with endpoint clamping.
  The replay includes the native quaternion/Euler round trip. The maximum basis
  component error is below `0.0000035`, with no mismatches. Other rotation modes
  were not exercised.
- Native enum registration at RVA `0x20da80` names modes 0 through 5 as
  `DONT_USE_TRACK`, `EMITTER_MOVE_TRACK`, `PARTICLE_MOVE_TRACK`,
  `PARTICLE_SPAWN_TRACK_LINEAR`, `PARTICLE_SPAWN_TRACK_RANDOM` and
  `PARTICLE_POSITION_TRACK`. The host builder at RVA `0x2fcd120` sets particle
  variable bit `0x800` for modes 2/5, `0x1000` for mode 3 and `0x2000` for mode 4,
  conditional on a cached path pointer or dynamic declaration. Dynamic and Bezier
  declarations select variable bits `0x80000` and `0x100000` in that branch.
  Modes 0/1 do not set these particle-path bits. This does not prove mode-1
  activation in the separate CPU emitter-transform path.
- The same builder copies the authored transform into 64-byte path records for
  modes 2 through 5, packs play speed unchanged into row 0 W and the cached
  texture handle as float into row 1 W, and places the record index in the
  particle variable's packed upper 16 bits. Capacity is 512 records. Isolated
  native fragments passed 48 flag cases, 144 packing/capacity cases and 65 real
  stored mode/speed/transform tuples. Resource availability and handles were
  controlled inputs; complete inheritance and per-instance overrides were not
  reproduced.
- A separate 67-byte host fragment replaces both particle lifetime bounds with
  a host scalar divided by authored constant speed when that speed is strictly
  above float32 `0.001`. It passed 24 owned cases and six real declared values.
  The scalar's population is not established as arc length or world speed. In
  the inspected tracking shader, path phase also uses controller-curve samples;
  linear and random spawn modes choose phase differently. These findings do not
  justify a common `age * play_speed` path sampler.
- Reflection offsets map `_spawnTime`, `_spawnDelayMin`, `_delayFirstLoopOnly`
  and `_loopCount` to fields read by one host cycle-phase calculation. Its
  528-byte fragment at RVA `0x2fbb1b1` matched 264 controlled CPU cases exactly,
  using an owned ABI wrapper and this process's UCRT `fmodf`. Positive duration
  and nonnegative clock/delay were premises. This checks startup-only versus
  repeated delay, normalized phase and the positive loop-count cap; it does not
  establish particle birth decisions or zero-duration behaviour. The resulting
  phase feeds the CPU path-transform caller under a host gate. Complete caller
  clock providers and particle birth decisions remain open. The controller and
  GPU variable handoff below has narrower direct checks.

Fresh reads reconfirmed all 33 path payloads, 12 emitter masters, 41 effects
covering the 70 distinct admitted parameter tuples, the selected tracking shader
and executable. Fresh DXC output matched the analysed tracking instructions.
The `0007`, `0011` and `0017` PAMTs stayed unchanged; whole PAZ hashes were not
calculated. These checks confirm the stored fields and the survey's single-master
merge, not the game's complete inheritance or per-instance override processing.

The further controller/instance/history pass on the same executable establishes:

- The controller packer initializes 32 slots to `0xff` and uses `_splineID` as
  the slot identity. A valid low-byte texture row below 127 gains high bit
  `0x80` when `_presetName` is nonempty. The shader then chooses the global
  preset texture with no emitter row offset; unnamed rows use the emitter atlas
  plus `_curveBeginOffset`. Low seven bits equal to 127 mean missing. The
  inspected particle-path controller uses slot 11 and a scalar fallback of one.
  The native fragment at RVA `0x2fcef5d` passed 58 owned packing cases. Actual
  atlas allocation, preset registration and complete inheritance were not run.
- The native GPU variable writer at RVA `0x2fd024a` passed 96 controlled CPU
  cases. It selects among four frame-time fields before multiplying delta time
  by an instance scalar. It separately writes the instance's double elapsed
  time as float, its ratio to `_spawnableTime`, and the emitter's CPU cycle
  phase. Reflection offsets join that denominator to the stored spawn field.
  These checks do not recover the time providers or pause/reset/update rules;
  one uniform age-times-speed clock remains unjustified.
- The host maps `_spawnData._interpolateSpawnpoint` to variable bit `0x10000`,
  checked in eight isolated native cases. The spawn-point shader requests a
  history slot for that bit or geometry values 4 through 7. Its pool gate is
  strictly below 4,096; allocation failure can suppress the spawn. A bounded
  CPU interpretation checked 45 writer steps with birth gaps, initialization
  and integer boundaries, plus 24 gate/allocation cases. Admitted birth events
  shift the four poses and accumulated counts; existing history remains on
  zero-birth frames. This evaluates the compiled copy/select/phi/state formulas
  with owned post-transform poses, not real game history or shader execution.

Fresh read-only inspection covers 231 effect payloads containing the 434 known
motion declarations, 3,025 stored/keyed controller entries and 79 explicit enabled
spawn-interpolation fields. All eight referenced `.spline2d` presets exist; their
definitions use both attribute and nested-element XML layouts. Twenty-two scale
controller overrides name presets without embedded samples: 15 unit constants
and seven `cubicbezier_descent` references. This identifies a preparation gap to
investigate, not a proven visual correction. Complete preset baking, inheritance
and instance selection still need verification. The selected tracking and
history-writer payloads were freshly reread, fresh DXC output matched, the
executable hash was reconfirmed and all three PAMTs stayed unchanged. Whole PAZ
hashes were not calculated.

No additional preview rendering change qualified. Generic resource loading,
omitted movement defaults, controller resource allocation/baking, clock providers,
parent-specific birth/span population, active shader selection and dynamic route
binding remain open.
The probes did not load the game image or call its entry point, attach to the
game, execute shaders or produce CDMW particle pixels. Packaged viewport and
in-game appearance remain untested. RGB brightness experiments likewise remain
without a qualified implementation change. Existing translated Help/Wiki
limitations remain accurate: ribbons and moving emitter paths are still not
fully simulated.

Sources: [effect reflection reader][effect-binary], [constrained writer][effect-edit],
[dependency and authoring contracts][independent-items], [binary tests][effect-tests].

### 10.2 Registered names and attachment

Reviewed 2026-11-10: a constrained PASEQ skinned-decal editor reads metadata 3
and serialization 13/14, including indexed and inline strings. It edits only
present texture references and supported scalar/transform settings, preserving
absence separately from zero/false. The writer retains the original sequence
bytes outside the changed values and required string-table, pointer and record
length relocations; unchanged saves are byte-identical. Complete structural
readback checks every decoded record for unintended changes. Archive Browser
saves a loose copy through its cancellable utility worker.

The supplied two blood sequences and finisher cover both serialization versions;
their donor game build was not recorded. The supplied CDKit-edited material-path
example independently exercises inline-string decoding. Owned fixtures and
caller-supplied asset checks establish offline editing, not runtime attachment,
normal-only blending or removal. General sequence authoring, new events and
materializing omitted settings remain unsupported. The earlier `unexpected
magic 0x0000` result came from passing PASEQ to the PAE/PAEM decoder, not from
the supported read-only PASEQ analysis route. Exact contracts and tests:
`cdmw/core/skinned_decal.py`, `cdmw/ui/archive_browser/README.md`, and
`tests/test_skinned_decal.py`.

Reviewed 2026-12-25: the newer of the game's decal sequences use metadata 4 with
serialization 14/15, and the editor reads and writes those too. All 24 decal effect
sequences in the 2026-12-24 game files reopen unchanged and take edited textures and
values offline. The runtime limits above still apply.

The level/action/gimmick/system/sequencer registries establish effect namespaces.
A clone of an `.action.effect` source must not acquire `.level.effect` merely
because a default suffix was convenient. Final prefab, effect and emitter
readback must agree on the selected resource and transform.

An EffectComponent reference can be structurally correct while no particles
spawn. Target selection, spawn volume, runtime ownership, kill conditions and
shader behaviour are separate. A mesh-shaped marker or forced minimum
visibility would hide those missing contracts instead of validating them.

Sources: [effect component grafting][effect-graft],
[preview/source assembly][effect-preview], [item effect workflow][new-item].

### 10.3 Lightning and surface spawning

The Aftertaa investigation traced a concrete failure beyond ordinary colour
editing: the authored lightning mesh was replaced by a preview marker under an
old triangle cap, inherited curve keys were misread, and the material required
procedural deformation and a target surface. Correct exported colour did not
explain the missing in-game wearable result.

Subsequent source work established selected consumer rules:

- Supported lightning deformation uses the authored packed normal and branch
  controls, admitted noise modes and stepped/continuous phase selection.
- Reconstructed BCC and simplex derivative kernels were compared with decoded
  shader calculations; their derivative constants are not interchangeable.
- The inspected spline evaluator distinguishes cubic Bezier, linear and held
  interpolation. Tangents are scaled by segment width; replacing unresolved
  curves with straight lines would change the authored motion.
- Supported static surface spawning samples the admitted item or character
  triangle surface, applies the decoded volume filtering and density rules,
  and produces no particle when the required surface is missing.
- Indexed GPU lightning reuses static geometry/curves and uploads per-particle
  state. The particle budget applies to complete particles instead of silently
  reducing every large emitter to one mesh.
- Decoded emitter defaults and pivot order matter. Explicit zero overrides take
  precedence over nonzero parent values.

Historical offscreen checks include colour/alpha/coverage comparisons and
deformed-vertex comparisons against the CPU reference. These establish the
tested source-renderer path, not a fresh packaged build or the game's result.

**Unresolved:** Exact birth/random-state sequencing, animated stream-out target
surfaces, all normal-aligned/noise variants, final masks/HDR response and engine
attachment/lifetime binding. The recorded wearable case is not established as
a persistent in-game accessory.

Sources: [particle model and source inputs][effect-preview],
[effect services][services-notes], [production Rust sources][rust-runtime],
[effect binary tests][effect-tests].

### 10.4 HDR preview pass, DXIL material semantics and particle simulation

Reviewed 2026-11-28. This records what the preview draws from the shipped `.paem`
materials, DXIL pixel-shader analysis, and simulation inputs, and where the evidence
stops. The renderer and solver approximate the game's effect pipeline; no row below is
a live in-game comparison.

*Preview passes and DXIL-aligned material behaviour (implemented, offscreen-tested).*
Effect particles, GPU mesh particles, B-spline ribbons and lightning meshes accumulate
premultiplied linear light in a shared `Rgba16Float` HDR pass that reuses scene depth
read-only at matching MSAA (`1x`/`4x`), composites with ACES after blending, and emits a
5-mip bloom halo. Additive particles keep full unclamped HDR energy (`EFFECT_HDR_ADDITIVE`),
and lit alpha smoke approximates spherical + normal-mapped scattering against up to 4
clustered emitter point lights. A separate screen-space distortion pass draws
`fs_effect_distortion` into `Rgba16Float` displacement targets using soft sprite masking
and resolves multi-pass scene refraction over the resolved opaque scene copy when
`_sceneDistortionIntensity` > 0.

DXIL inspection (`c424fdfd_ps` / `a9338bec_ps`) plus asset inspection across the 560
shipped `.paem` emitters resolved key secondary-layer contracts:

| Parameter / Resource | Reading used by the preview | Notes / Scope |
| --- | --- | --- |
| `_fresnelAlpha` x `_fresnelAlphaSpline` | Signed Fresnel `[-16, 16]` on mesh and ribbon/mesh shading: positive fades grazing edges `(ndotv^p)`, negative fades facing centres `(1 - ndotv)^|p|`. | DXIL-aligned; camera-facing billboard quads stay unmasked unless mesh/Fresnel-flagged. |
| `_selfDistortionIntensity` / `_sceneDistortionIntensity` | Signed 2D RG flow `(d.rg * 2 - 254/255) * d.a * intensity * spline`; self-warps UV or distorts resolved scene copy via `RefractionTargets`. | DXIL `254/255` bias and alpha weighting verified offscreen; multi-layer distortion resolves cleanly. |
| `_textureBase` + `_textureMask` + `_textureNormal` + `_textureDistortion` | Coexisting `@group(1)` bindings (`base`, `mask`, `normal`, `companion` + repeat sampler) with `_uvTilingAndOffset` (`fract`) and `min(r, a)` mask selection. | Allows base flipbook/noise, normal-mapped lighting and mask/distortion simultaneously. |
| `_useFresnelEmissive`, `_emissiveIntensityExponent`, `_depthBiasAlpha`, `_dissolveAmount` | Fresnel-weighted emissive boost, nonlinear emissive exponent `pow(e, exp)`, smooth camera-depth fade, and combined dissolve erosion. | Offscreen shader proofs pass; remaining exotic material flags (`_dissolveAmount` edge cases) stay bounded. |
| `4pack` sequential flipbooks, `_textureOpticalFlow`, `_depthOffsetTexture`, `_temperatureColorSpline` LUT & `lightpreset.xml` | Decodes 2×2 quadrant sequential `4pack` channels across authored `logical_sequence` grids using lifetime-cycle `_sequencePlaySpeed` progress (and a 30 FPS base cycle for held infinite flipbooks), samples BC4/BC5 linear `_op` UV warps and `_depth_grayscale`/`_temp_grayscale` companion maps, evaluates a 128-stop `Rgba16Float` `_temperatureColorSpline` HDR blackbody LUT scaled by `miscellaneous/lightpreset.xml` Nit presets (`fire=3500`, `FireFlakes=4500`, `WildFire=5000`, `Spark=60000`, `Lightning=1000`) plus `(nits / 12.0).max(1.0)` physical Nit radiance scaling (with chromaticity-preserving soft knee above `16.0`) on non-LUT additive emitters while keeping `alpha` smoke unboosted, and composites translucent `Alpha` smoke before `Additive` fire/lightning/sparks. | Pixel correlation, shader proofs, and D3D12 offscreen renders of shipped torch/lightning/ice `.pae` packs checked; Nit-to-EV exposure mapping is calibrated empirically rather than from engine post-exposure constants. |
| GPU geometry, lightning & loop classification | Instanced GPU mesh particles (`_geometryType == 2`, up to `65536` vertices / `131072` triangles with cached bind-group invalidation on particle storage buffer growth), `key & 0xFFFFFFFF` 64-bit owner masking resolving inherited material overrides (`483/483` shipped `EffectTest_Lightning` emitters, admitting empty splines and approximated vertex noise), cubic B-spline ribbons (`_geometryType == 3/4` with `0x80` spawn-group splits, anchored vertical undulating `infinite_life` flames, softened wobble, and crossed beams), `vol_type=2` filled spheres and `vol_type=4` cylinders/annuli, world-space buoyancy (`_forceType == 1` + upright world `+Y` neutralization of held `item_rotation`), DX10/legacy 3D DDS vector fields, baked 128-sample `SplineObject3D`/`.pas`/`.spline2d` tracks, carrier/sub-emitter anchors (`_subEmitterList`, `_inheritVelocityRate`), alignment modes (`0,1,3..7`, `_particleLookAtSpawnNormal`, ground decals), animated Stage Motion trails (`!use_local_space`), and per-variation `.paem`/inherit loop classification (`CATALOGUE_SCHEMA = 5`: `3,119 Loop`, `3,473 One-shot`, `0 Unknown` across `6,592` `.pae` files). | Checked via unit tests, Rust `preview_effect` + offscreen HDR/D3D12 renders of shipped torch and lightning `.pae` packages, and read-only corpus walks over all 560 `.paem` and 6,592 `.pae` files; animated noise on lightning remains an offline approximation. |

These viewport lighting/backdrop/motion settings in the Visual Effects **Stage** tab
(`Night Torch` backdrop, `Motion` clip, `Show stage floor`, emitter lights, mute/solo)
never write into an effect, draft or export.

*Evidence kept apart.* Shader math reflects DXIL analysis of `c424fdfd_ps` and
`a9338bec_ps`; multi-pass HDR, refraction, bloom, Fresnel signs, 2D RG distortion, GPU
mesh particles, lightning owner-key inheritance, buffer-growth rebinding, flipbook
timing, physical Nit scaling, ribbons, vector fields, splines, sub-emitters, Stage
Motion, and full-corpus loop classification are backed by Rust unit tests, D3D12
offscreen GPU proofs (`1x` and `4x` MSAA) and read-only corpus checks against the
installed game's `.pae`/`.paem` files. Live in-game visual parity remains unverified.

**Unresolved:** per-permutation uber-shader differences outside `c424fdfd_ps`/
`a9338bec_ps`, animated skinned character stream-out spawn surfaces, exact runtime
lighting/tone-map match with every game zone, and live in-game comparison.

Sources: [effect secondary layer](../cdmw/services/effect_secondary_layer.py),
[vector fields](../cdmw/services/effect_vector_field.py),
[spline tracks](../cdmw/services/effect_spline_track.py),
[HDR pass](../tools/rust_mesh_lab/crates/cdmw_render_wgpu/src/effect_hdr.rs),
[particle shader](../tools/rust_mesh_lab/crates/cdmw_render_wgpu/src/effect_particle_shader.rs),
[studio corpus test](../tests/test_new_item_studio_corpus.py),
[New Item workflow][new-item].

## 11. World, projectiles, audio and other resources

### 11.1 World and scene data

Readable strings, resource paths and metadata are useful for discovery but
are not placement records. PALEVEL/LEVELINFO, schedules, schedule paths,
motion-blending graphs, roads and sequence/stage families retain substantial
unmodelled layout or event semantics. There is no general world, NPC schedule
or cutscene authoring claim behind their metadata previews.

PAT geometry has a supported bounded LOD0 inspection/OBJ route, not a general
writer. Meshinfo remains read-only metadata where count/offset and physics
semantics are unproven. Preserving it beside a mesh is different from rebuilding it.

**Tree impostors.** Distant vegetation uses `tree/impostor/<name>.imp` with two
atlases beside it, `<name>_impostor_color.dds` (DXT1) and
`<name>_impostor_depth.dds` (BC4). All 1,612 descriptors in game `1.0.0.3446`
(reviewed 31 October 2026) are 72 bytes: `IMP `, version bytes `00 01 00 00`,
eight zero bytes, ten float32 values that vary per plant, then three u32 values
that are 1024, 8 and 1 in every file, and four zero bytes. Every atlas sampled is
1024 x 1024 and a rendered colour atlas is an 8 x 8 grid of views with top-down
views at its centre, so the first two integers read as atlas size and views per
side. Those labels rest on that correlation, not on game code; the floats and the
third integer are not identified. The Archive Browser shows the colour atlas for a
selected descriptor and lists both atlases in Asset Family.

**Environment presets (Atmosphere & Weather, 2026-11-24).** The installed game
holds 32 environment `.prefab` presets that set `WeatherComponent` or
`ScenePostProcessingComponent` values: five under `object/bin__/prefab/preset/`,
26 under `object/bin__/preset/weatherpostprocess/` and `ocean_tornado.prefab`,
which only the DLC ships (19 carry a weather component with `WeatherConstant`,
`AtmosphereConstant` and `SeaConstant`; 30 carry post-processing). Two XML presets,
`miscellaneous/postprocess/default.xml` and `miscellaneous/lightpreset.xml`, hold
the global defaults and light units. A pointee serialises only the members its
presence mask selects and the rest are inherited, so a preset sets few values:
`weather.prefab` stores 14 numeric weather fields and 4 post-processing fields,
`preset_outdoor_normal_01.prefab` 66 and 5. A binary `Color` is four bytes in
**BGRA** order where the XML writes `#RRGGBBAA`; the post-processing presets'
`_berserkColor` and `_borderColor` bytes agree with `default.xml`'s `_borderColor`
and `_enemyMaskColor` under that reading. Every `_check__<member>` companion in the
32 presets stores `00` (761 check-only, 69 beside a value, 92 values without one).
The values that carry a check are generic defaults `weather.prefab` also holds, and
the values a preset exists for (a boss's wind, the tornado's rain) carry none, so a
stored `00` most likely switches its value off. **That reading is inferred from the
corpus, not proven.** Adding or removing a fixed-width inline member sets or clears
its presence bit, splices its bytes where declaration order puts them and relocates
every later pointer and enclosing pointee length. A presence-mask oracle removes and
re-adds every shipped value (and adds then removes every inherited one) and requires
the original bytes: 9,306 byte-exact operations over the 32 presets in the recorded
run, with the PAMT and PAZ fingerprints unchanged.

Evidence scope: file format, offline. The studio's 2D preview applies the tone curve
and grading maths to a ramp or a screenshot and is approximate. Whether the game
honours an edited preset, a `00` check or a swapped sky or climate texture, and how
volumetric sky, cloud, fog and ocean waves then look, is not tested in game. Version 1
refuses to export a replacement `.dds` file itself (a DDS shipped to DMM needs its
stored mip sizes and archive flags normalised); texture path swaps and Edit in
Texture Editor work. Sources: [environment prefab reader](../cdmw/core/environment_prefab.py),
[presence-mask editor](../cdmw/core/prefab_presence_edit.py),
[Prefabs & World README](../cdmw/ui/prefabs_world/README.md).

### 11.2 Projectile research

The PAPROJDESC descriptor has a decoded route. PAPROJ tables remain unresolved.
Recorded executable analysis associated different files with projectile subclass
families rather than one shared fixed record layout.

A periodic region in `projectileshotinfo.paproj` was a useful lead, but the
inspected `ProjectileShotData` read/write pair serializes only a small component.
Its field list cannot be equated with the much larger top-level table record.
In-memory vtables/base state also cannot be copied directly into an on-disk
layout. The owning record reader still needs a complete, independently checked
walk.

**Status:** Consumer and subclass leads, not projectile-table authoring.
The catalogue retains the recorded evidence and failed record-size assumptions.

### 11.3 Audio and video

Wwise BNK inspection recovers section tags and the DIDX media table; supported
embedded sounds can be decoded through the bundled audio path. The 2026-10-30
source expansion adds incoming texture/audio path searches and media-ID links in
Asset Family / Used By. Standard little-endian HIRC Sound source headers in bank
versions 113–154 expose embedded or streamed source IDs for Find references.
Unknown versions report incomplete bank coverage while retaining valid DIDX IDs.

**HIRC decode (2026-11-02).** All 3,450 shipped banks are version 150 (Wwise
2023.1 in wwiser's table). `cdmw/core/archive_wwise_hirc.py` decodes every
object type they ship after wwiser's version-150 layouts (sounds, actions,
events, random/sequence, switch and layer containers, actor-mixers, buses and aux
buses, attenuations, effect share sets and custom effects, modulators, audio
devices, music segments, tracks, switches and playlists), and counts an object
only when its body ends exactly on its declared size. On the whole shipped
corpus (the installed game on 2026-11-02, read-only extraction) all 260,852
objects decode to the byte. The exact-end check caught the one wrong reading on
the first pass: a music transition rule read as 24 bytes is 26. Plugin
parameter blocks, music decision trees and curves are skipped as sized spans,
not interpreted. Stored property types were measured on every occurrence:
Volume, Pitch, LPF, HPF, MakeUpGain, Priority, bus and aux send volumes,
InitialDelay and CenterPercent are floats; Loop is an unsigned count; DelayTime
and TransitionTime are signed milliseconds (some ranges go negative);
AttenuationID is an id. Properties and randomizer ranges are always stored
sorted by id, container children are always sorted, and children always precede
their parents in HIRC (203,208 of 203,208), as actions precede their events.
Events are almost all Play actions (8,786 of 9,258 actions), with Seek, Stop,
Pause, Resume, Trigger and SetState making up the rest. Event names are FNV
hashes with no string table in the banks, and gameplay triggers are still
outside the reader.

**Media sizes in banks.** Every in-memory source stores its media's exact byte
size: 29,912 Sounds whose media the bank embeds and 94,807 whose media is a loose
`.wem` match to the byte. A prefetched or streamed source stores a prefix size:
the stream's headers plus a few Vorbis packets (about 0.05 to 0.2 s), ending
exactly on a packet boundary for 2,210 of 2,211 sources. Prefetched sources embed
that prefix of the loose file, and a short file's prefetch can be the whole file.
Walking u16-sized packets from data plus the audio offset ends exactly at the
end of data on 3,000 of 3,000 sampled streams. Embedded media sit on 16-byte
boundaries with zero padding, DIDX is sorted by id and precedes DATA, and DATA
ends at the last sound. Embedded media are Wwise Vorbis (25,282) or PTADPCM
(2,709, format 0x8311, plugin "ADPCM"); 3,152 embedded blobs are prefetch
prefixes, not complete files. The 30 media ids played through the external
source plugin exist as no file and no embedded copy: the game supplies those at
run time.

**Constrained bank writing (2026-11-02).** `archive_wwise_bank_edit.py`,
`archive_wwise_bank_variations.py` and `archive_wwise_bank_plan.py` admit these
edits, each re-decoded before it is returned, with the read-only corpus evidence
for each:

- in-place fixed-size values (properties of the measured types, randomizer
  bounds, container loop and transition values, playlist weights, Set-property
  action values): writing every shipped value back reproduced all 3,376 banks
  with values byte for byte (637,629 edits);
- replacing media, embedded or loose: replacing each of 24,839 complete embedded
  sounds with itself reproduced its bank, and so did a 1,522-bank sample of loose
  retargets. Prefetched and streamed sources get a prefix of the same playing
  time cut at the replacement's next packet: replacing every one of the 2,204
  such ids with its own file reproduced all 3,663 affected banks, and a copy cut
  to half its packets gave valid prefixes in all of them. Of the 101,563 media ids
  that decoded sources reference, 101,532 are replaceable; one streamed source's
  prefix is not on a packet and the 30 external-source placeholders have no file;
- adding or removing a stored property or range: allowed only for a property
  some shipped object of the same type stores; removing every editable property
  and range of every object and adding them back reproduced all 3,395 such banks
  (95,911 changes; one bank with a duplicated object id is refused);
- adding or removing a sound in a random/sequence container: an added sound is a
  copy of a sibling with new ShortIDs and new media embedded in the bank.
  Removing one sound from each of the 52,883 containers that have two or more and
  inserting it back with its media reproduced every bank byte for byte; one-sound
  containers are refused. A removed sound's embedded media stays in the bank,
  since a Sound in another bank can play it (10 such cross-bank uses ship).

`BKHD` is 40 bytes of header data followed by zero padding. In all 2,254 banks
with media, DIDX and DATA follow BKHD directly, and the padding is the fewest
zeros that put DATA's payload on a 16-byte boundary. A writer that changes
DIDX's size recomputes that padding.

Source-level runs on real game data rebuilt a bank, retargeted seven banks for
one loose id, and added a PCM sound to a shipped container; vgmstream decoded the
replaced, added and untouched subsongs and the PCM `.wem`. New events are not
offered: nothing in the game posts an event id it does not already know.

**In-game check (2026-11-02, game 1.0.0.3479, DmmRuntime 1.0.0, title screen and
menus).** Each edit went in as a DMM loose mod, and DmmRuntime.log recorded the
game reading the edited banks. The game loads the init bank only from `sound\`;
it never asked for the `soundcommon\` copy.

- A -96 dB `BusVolume` added to `Master Audio Bus` silenced everything; added to
  bus 2093044213 it silenced music and menu sounds while the sea ambience
  played. Added properties load and take effect, and the bus hierarchy read from
  the bank matches what the game mixes.
- Added to `BGM`, neither `Volume` nor `BusVolume` silenced the title music. The
  title music reaches 2093044213 through a sibling of `BGM`, and `Volume` on a
  bus is the voice volume of sounds routed straight to it, not the bus's own gain.
- Raising the UI bus high-pass filter from 15 to 80 in place thinned the menu
  sounds.
- Replacing all 93 menu-sound media (embedded in 95 banks) with a shipped Vorbis
  voice line played that line on every menu sound. DIDX and DATA were rebuilt and
  every in-memory size updated.
- The same replacement with a PCM beep, with the 108 sources switched from
  Vorbis to Wwise's PCM codec, played the beep. The 2023.1 runtime plays PCM
  under a bank that shipped as Vorbis.

A second round the same day covered the rest:

- the 78 music media on the title music's buses, replaced by the voice line
  (74 loose `.wem` and 10 banks with recomputed prefetch prefixes), played it in
  place of the title music; a PCM tone in their place played too, quietly, so
  streamed PCM works;
- 1,208 language-free sounds that load a loose `.wem` into memory, replaced by
  the voice line: the one-handed light and heavy attacks and the two-handed
  heavy attack spoke it, so loose in-memory replacement works (the other sounds
  heard were not in that set);
- a +1200 cent pitch added to the 112 menu Sound objects raised them an octave;
- a beep added as an extra sound to 67 menu random containers played on some
  clicks.

DMM treats a mod's language folders (`sound\windows\english(us)\` and the
like) as variants and serves only the selected language's files. A first
ambience test shipped files in three language folders, and DMM served the
Chinese set to an English game, so nothing changed. Audio mods that touch
language folders have to be mounted with the game's language selected.

Not yet checked in game: removed objects, and replacing a named voice line. A
named line is handed to Wwise by the game, which also names its codec, so CDMW
accepts only a `.wem` in the original's codec there. Music tracks keep their
clip timing, so a replacement of a different length is cut off or followed by
silence. CDMW warns about that and does not edit the timing.
The source-header layout follows `CAkBankMgr__LoadSource` and
`CAkBankMgr__ReadSourceParent_CAkSound_` in
[wwiser's parser](https://github.com/bnnm/wwiser/blob/master/wwiser/parser/wparser.py).
Owned synthetic bank/path fixtures and headless UI checks establish source behavior,
not acceptance of every shipped bank or actual runtime playback. Confirmed paths
and media IDs are separated from basename guesses; media IDs do not select language
variants or archive overrides. The owning Archive Browser README records scan limits.
The 2026-10-31 correction checks banks and text metadata before other containers,
preserves language-folder parentheses in paths, and continues searches past the old
2 GiB total limit in bounded batches. Owned fixtures through the real resident worker
confirm streamed preparation reaches the search; the earlier final-reply-only reader
lost those items. Bank IDs still require numeric WEM filenames;
named dialogue files need a path or filename reference. An isolated copy of the
reported cached dialogue clip decodes to PCM and loads in Qt after removing the
Windows I/O prefix from decoder arguments; this is cached-asset/headless evidence,
not packaged-app or game acceptance.

The same 2026-10-31 inventory found 488,038 `.wem` files. Numeric media IDs under
`sound/windows/media/` are unique across languages (211,988 IDs, one file each),
so an ID has no language copies to link. Named dialogue files repeat across
`sound/windows/<language>/` in three or eight languages, and 330 banks repeat in
three. A 2026-11-02 header sweep of all 488,038 found every one Wwise Vorbis with
a 0x42-byte `fmt ` (278,025 at 48 kHz, 210,013 at 44.1 kHz; 483,618 mono, 4,400
stereo, 20 four-channel); a few carry `smpl` loops or a `cue` marker labelled with
the source WAV name. The header reader's sample count, rate, channels, speaker
mask and loop points matched `vgmstream-cli -m` on all 40 extracted samples.

**Encoder finding (2026-11-02).** No redistributable route writes Wwise Vorbis.
Open tools decode it (vgmstream, ww2ogg and its MIT successors) but none encodes
it; the one open converter that writes `.wem` takes 16-bit WAV only and says other
codecs need Wwise. A home-made encoder would need libvorbis plus a remap onto
Wwise's packed codebook library and could not be checked except in game, so it was
not attempted. The clean route is Audiokinetic's own authoring tool, installed and
licensed by the user: `WwiseConsole convert-external-source` with a Vorbis
conversion setting, ideally from Wwise 2023.1 to match the banks. CDMW must not
bundle or download it; whether a free non-commercial licence covers a given mod is
the user's call under Audiokinetic's terms. CDMW therefore accepts a `.wem` the
user made that way as it is, and otherwise writes 16-bit PCM with the original's
channels, rate and speaker layout and switches the banks that play it to Wwise's
built-in PCM codec. PCM came to 4.3 and 5.3 times the Vorbis size in the two real
cases tried. No shipped
bank declares PCM, so PCM playback in game is unproven.

**Names and named voice lines (2026-11-24).** The 16 `.pasound` files (eight
languages under `sound/bin__/windows/` and under `soundcommon/bin__/windows/`) are the
game's compiled Wwise SoundbanksInfo: a `u16` version (3) and tagged records of audio
devices, switch and state groups, events, banks, game parameters, triggers and
auxiliary buses. Each named record carries two keys of its lower-cased name, the Pearl
Abyss key `hashlittle(name, 0xC5EDE)` (the hash the rest of the game's data uses) and
the Wwise ShortID (FNV-1 32). The decoder recomputes both for every record and
refuses a mismatch; all 16 files decode and re-encode byte for byte, and every one of
the 3,452 banks and all 8,797 HIRC events in them resolve to a name. The event radius
pair, duration, flags and counted lists, and two switch-group fields, are kept as
stored and not interpreted; normal buses are not named, only auxiliary ones. Nothing in
the game reads a modded name from these files, so there is no writer.

A named voice line is `sound/windows/<language>/<speaker>_<paloc_key>.wem`, where the
key is a record of `aidialog`, `questdialog` or `sequencer` (or a `.dlc_01` copy) under
`gamedata/stringtable/binary__/<lang>/`; the speaker is everything before the longest
suffix that is a key. That matches 72,601 of 74,966 English named lines; the rest name
keys none of those tables holds. Numeric media under `media/<language>/` are
bank-referenced and have a language but no speaker. Evidence scope: file and codec
level. Name resolution, subtitle linkage, `vgmstream` decodes and the batch
replacement routes are checked offline; in-game playback of a replaced voice line, of a
WwiseConsole Vorbis stream or of a mixer change beyond the 2026-11-02 checks is not.
Sources: [`.pasound` decoder](../cdmw/core/archive_wwise_pasound.py),
[voice-line matching](../cdmw/domain/audio/voiceover_matching.py),
[Audio & Voiceover README](../cdmw/ui/audio_studio/README.md).

### 11.4 Text, UI and shader resources

Text/XML/JSON inspection and loose-file editing do not validate every engine
schema. Font and image decoding establish presentation access, not arbitrary
game UI behaviour. Compiled PADXIL shader resources are valuable ground truth
for parameter consumers, but the application does not supply a general edited
shader recompilation and cache-integration workflow.

**Shader cache.** `shadercache__/d3d12` holds 84,432 `.padxil` shaders and 246
`.pars` root signatures (game `1.0.0.3446`, reviewed 31 October 2026). Each
PADXIL starts with a 36-byte `PASC` header: version 8, the entry size, a u32
that was 61 in every one of 600 sampled entries and is not identified, the
payload offset 36, and a 16-byte digest that equalled the DXBC `HASH` chunk in
all 600. A standard DXBC container follows. A 400-entry survey found the chunks
SFI0, ISG1, OSG1, PSV0, STAT, HASH and DXIL in every entry, all shader model
6.6. A 1,500-entry sample split into 635 pixel, 555 vertex, 293 compute, 11
geometry, 3 library, 2 domain and 1 hull shader. Library (ray-tracing) shaders
carry VERS and RDAT instead of the signatures, and RDAT names their exported
functions and resources (for example `RayTraceLocalLightsRayGenerationRG` and
`__3__36__0__0__g_baseColor`). Other stages keep resource names only in the
STAT bitcode, which CDMW does not disassemble; their PSV0 still gives the entry
point, thread-group size, register ranges and resource kinds.

Every PARS is an encrypted DXBC container holding only `RTS0`, a version 1.1
root signature. `underwater.pars` and `sky.pars`, for instance, declare 16 and
17 root parameters: large bindless descriptor tables (SRV ranges up to
`t0-t64999`), 13 static samplers, and a UAV at `u0` in register space
2147420894, the space AMD GPU Services documents for its shader-intrinsics
slot. The files do not record which pipelines use each root signature.

**Fonts and cursors.** The 19 `ui/fonts` files are TrueType fonts. Eleven are
byte-identical copies of Vollkorn Medium (the base font for ten Latin and
Cyrillic interface languages, plus the minigame font); Korean, Japanese,
Simplified and Traditional Chinese and Arabic have their own fonts, and the
gamertag font maps 45,188 characters. The three `.ani` files are Windows
animated cursors with a single `.cur` frame each.

The Archive Browser decodes all of the above read-only: shader stage, entry
point, signatures, bindings, feature flags and root-signature layouts as text,
font names, metrics and Unicode coverage with a rendered specimen, and cursor
frames as an enlarged strip.

**UI styling and layouts (2026-11-24).** All 178 shipped `ui/` stylesheets (PA-CSS,
UTF-8 with a BOM and CRLF) parse and print back unchanged, so an edit changes only the
declaration it names. All 356 `ui/bin__/*.uibinary` files, the engine's compiled form
of an `.html` or `.thtml` layout, decode and re-encode byte for byte from one grammar
that both reads and writes: the element tree with classes, attributes and text, override
records, component definitions and compiled event actions with their `$...$` templates
and expression token trees. Unknown node, action, literal and token kinds, truncation,
trailing bytes, invalid UTF-8 and nesting past 200 levels are refused. An override
record comes in two dialects: 342 files carry one more byte after its type, and 14
`_game` files (13 compiled from templates, plus `bossrushpanel_game`) do not. Nothing in
a file names its dialect; every shipped file with an override record parses under
exactly one, and the decoder keeps the one that parsed. The writer changes only an
element's class list, a plain attribute, its id or a plain text entry, refuses
expressions, events, actions, LocalString keys and override records, and requires the
written file to read back as asked. Flag-names in `.uibinary` (`node` tail bytes, the component
flag, an expression's trailing `u32`) are working labels. On `1.0.0.3840` (`2.06`),
stylesheets consolidated from `178` to `94` files (`#QuestHudWrap` moved into
`ui/xml/gamemain/template/cdcommon.css`), and the `356` `.uibinary` files decode and
round-trip byte for byte under `N3840` (`325` files), `N` (`17`), and `O3840` (`14`).
On `1.0.0.3999` (`2.07`, 10 December 2026), `N3840` nodes replace `reserved2 == 0` with an
optional component-script list (`scripts`, exercised in 13 files), and all `374` shipped
`.uibinary` layouts round-trip (`N3840`: `343`, `N`: `17`, `O`: `14`, `O3840`: `0`).

Evidence scope: offline file format. Whether the game loads a loose stylesheet, which of
a layout's `_game` and `_component_game` copies (templates are copied into the layouts
that use them) it reads, and whether a `.uibinary` or the `.html` it was compiled from
wins when both exist, are not tested in game. The HUD Canvas is an approximate preview
of seven Quick-Tweak components; it ignores the rest of the cascade, runtime visibility
states, `@material-param` shaders and real text metrics. Sources:
[`.uibinary` codec](../cdmw/core/uibinary_codec.py),
[PA-CSS document](../cdmw/domain/ui_hud/css_document.py),
[UI & HUD Studio README](../cdmw/ui/ui_hud_studio/README.md).

Rare encrypted or unknown resources remain named gaps, including relevant
binary strings, projectile/attack data and linked scene resources. High-volume
formats that still preview only as strings include `.pampg` (24,639 files),
`.binarygimmick` (15,713) and `.imp` (1,612). A named
extension or recognizable container is not a decoded payload.

Sources: [complete capability inventory][capabilities], [PAT decoder][pat],
[audio owners][archive-audio], [shader-consumer study][shader-study],
[shader-cache inspector](../cdmw/core/archive_shader_preview.py),
[font and cursor previews](../cdmw/core/archive_ui_resource_preview.py).

## 12. Independent packages and mod composition

### 12.1 Portable packages, stable identities and typed requirements

Experimental `.cditem` packages retain recipes, resources and package identity.
They are not standalone game archives that Crimson Desert automatically
discovers. CDMW compiles compatible contributors into the selected physical or
virtual deployment view.

Installation issues destination-specific item/resource identities while retaining
the package UUID and original content. Updates preserve those identities;
removal removes the contributor rather than freeing every historical name/ID.
Retired reservations protect saves and later reinstallation. Portable
`.cdprofile` identity profiles help preserve those mappings across machines,
but are not proof of save compatibility.

| Package domain at the baseline | Status and limits |
| --- | --- |
| Legacy item authoring | Implemented experimental equipment package route, with strict dependency/source checks |
| Existing ItemInfo field operations | Typed supported fields and explicit requirements; unknown records remain refused |
| Package links and exported objects | Explicit dependency/content/identity requirements; no automatic inference of opaque reference relocation |
| Existing DDS replacement (`texture.replace@1`) | Implemented v2 module for supported registered 2D block-compressed targets; exact original header and source witnesses retained |
| General material, character, body, hair or outfit adapters | Not implemented as general independent-package modules |
| Unknown/native-plugin behaviour | No unrestricted compatibility or runtime command guarantee |

The authoring UI writes the admitted v1 item format. V2 has its own closed
capability/module validation; a broad future envelope must not silently enlarge
v1 fields or enable unimplemented domains.

### 12.2 Composition and ownership

Two contributions to different resources can compose. Equal final requirements
may share bytes while retaining both owners. Different requirements for the
same resource conflict, including an explicit request to retain its original
value. Ordering an incompatible pair does not prove semantic compatibility.

Removing one owner releases only its requirement. A separately identified clone
that no longer references its donor does not keep the donor's final ItemInfo row
protected; a remaining borrowed reference does. Both cases retain exact
author-source checks. The [2026-10-24 lifecycle audit](../tests/test_independent_item_semantic_routes.py)
covers source-equal requirements, removal, retained clone bytes/IDs and opposing
edits in both package orders and physical/virtual composition. This is
owned-fixture evidence; it does not establish in-game or save behaviour.

The resolver protects borrowed game dependencies, package-owned additions,
issued IDs, resource paths and the current compiler/binding evidence. Foreign
mod folders require admitted metadata and known composition rules. Accepting a
folder does not create a new typed adapter for its opaque internals.

This is stronger than a changed-byte comparison: intent, dependency requirements
and original baselines are needed for safe update/removal. Repeated content may
share storage without merging the contributors' lifecycle ownership.

### 12.3 Export, reimport and manager compatibility

Scoped implementation review, 2026-10-24: an opt-in DMM V3 field-JSON adapter
now lowers verified existing-model `.cditem` contributions through Shared files
and semantic Merge exports. It retains each original package, UUID, assigned IDs,
bindings and source witnesses in the included `cdmw-source/cdmw-semantic.cditem`.
Existing export formats and defaults are unchanged. The adapter emits complete
clone patches, owned refinement/reward references, additive shops/groups and every
available item-language table. It refuses custom resources, unknown changes,
stock field-operation and texture modules, package links and foreign contributors.
CDMW dependency checks and final source/cancellation checks remain in force.

The format follows the attached Custom Item Guide 3.0 and the public
[DMM parser schema at `2e3b7a59c49f`](https://github.com/exodiaprivate-eng/dmm-parser/tree/2e3b7a59c49fbcc6c38adf84d8dcd9cc252d3d39).
[Owned-fixture tests](../tests/test_dmm_item_export.py) and
[queued caller tests](../tests/test_dmm_item_export_ui.py) cover output,
identity/source retention and refused publication. This is source/headless
evidence, not a DMM mount or game check. DMM does not enforce CDMW's dependency
hashes while mounting, and can inherit earlier mods' donor edits or skip intents;
re-export and manager-log review remain necessary. Acquisition, refinement,
rendering and saves need separate game validation. V3 still composes shared tables;
it is not proof of native independent definition or resource registration.

Semantic export retains complete supported original packages, baseline/output
witnesses, typed requirements and identity bindings. Import validates and
reconstructs the contribution before composing it. Untyped foreign edits,
unknown compiler versions and unsupported game-reference relocation are refused.
Extracting raw output files deliberately loses those semantic guarantees.

External managers have different package layouts and merge/texture-registration
behaviour. A successful import or mount message is not proof that added item
records and textures reached the final game view. The recorded DMM 3.5.0
new-item path could lose additions or omit texture registration. On 2026-10-21,
New Item's DMM export was re-enabled for user testing after a developer-reported
fix. Preservation of item records and textures with the updated DMM remains an
open in-game check. The earlier failure remains a workflow/version finding, not
a claim that every DMM file replacement fails.

DMM runtime XML patches, observed 2026-11-08 with DMM 4.7.4 (no documentation
was found; every rule below comes from in-game mounts and DMM's mount log). DMM
merges a full copy of a shared XML descriptor with other mods' copies by
position. Character Creator Enhanced inserts three rows into Kliff's descriptor,
so a full copy's edits landed on the wrong rows and the game crashed at load. A
`<name>.xml.patch` file beside the target's path edits rows in place instead:

- `<xml-patch>` holds `<set find="PartInOutSocket" match-PartName="..." attr="..." value="..."/>`,
  `<unset ... attr="..."/>` and `<insert into="SocketList"><Socket .../></insert>`;
- `find` takes a bare element name and searches the whole file; `[@...]` predicates
  and `A/B` paths matched nothing;
- each `match-<attr>` filter narrows the rows and several are ANDed; an op with an
  attribute DMM does not know ignores it, so it hits every row the filters leave;
- the mount log reports `[XML PATCH] <mod> :: <file>.patch: N applied, M failed`,
  and an op whose rows are missing is shown as a mod "made for an older version"
  (seen when a patch aimed at Character Creator's added rows ran without it);
- identical files shipped by two enabled mods still raise `[RUNTIME_CONFLICT]`, and
  the last-loaded mod wins.

Further rules, seen 2026-11-09 next to Heroine of Pywel 2.4.1 (DMM 4.7.4, and the
same engine strings in 4.8.1):

- DMM applies every mod's `.xml.patch` before any partial file
  (`<file>__<mod>.xml`, Heroine of Pywel's form), whatever the load order. A patch
  therefore cannot edit rows that a partial file adds; it reports them as missing.
- A partial file keys `PartInOutSocket` rows by `PartName` and overwrites only the
  attributes it carries, so a later partial row with fewer attributes leaves the
  rest standing.
- A row is deleted only by a partial file holding an exact copy of it with
  `__delete="true"`; `__delete="1"` added the row instead. To change rows another
  mod adds through a partial file, ship a partial file too (delete the exact row,
  then add the new one).
- `<insert into="Vector" match-Name="...">` picks one of several same-named
  elements (DMM changelog 1.5.5); it was used to add an item to
  `physicsattachment` files (Section 7.5).
- A wrong `SocketList Count` after inserts was harmless in game. DMM 3.1.1 also
  says it fixes socket-list counts in merged files.

Reviewed on 2026-10-21 against `b0c6ad68248b` plus the scoped DMM export patch.
[Owned-fixture interface checks](../tests/test_new_item_mod_name.py) confirm DMM
selection, retained saved choices and complete archive-package export through the
Rust presentation bridge. These headless checks do not run DMM or the game.

### 12.4 Projects, conflicts and Patch Health

Status, 2026-11-24 (commits `e19e96dea`, `493eb33c3`, `dba286a65`, `c125ed1bd`, `abe4ef5ab`;
merge `8dac5db8f`): experimental. Evidence: source and owned-fixture tests only; no run against
the installed game, a real DMM mount or the running game is recorded.

**The `.cdmwproj` format.** A project is a folder holding `cdmwproj.json`
(`cdmw_project_v1`). Each component is an envelope (enabled, stage order, role, preset
membership) around the document its owning studio already writes, kept verbatim and read back
through that owner's loader. Every file reference is a relative POSIX path; a path on the
author's PC, a drive letter, `..`, a link or `.cdmw-local/` is refused, and where a linked
draft lives on one PC stays in `.cdmw-local/`. A portable `.cdmwproj.zip` omits that folder,
Mesh Editor drafts and every file byte-identical to the shipped game file, and keeps those
files' SHA-256 so an importer's game can be compared. In fixture round trips, a component
whose files all match the game still imports and builds. Shared mod folders carry DLC
requirements and shop registrations. Established: the document, the path
rules and the export and import refusals, on fixtures (`e19e96dea`). Not established: that the
shipped-file witnesses stay meaningful across game builds beyond the byte comparison itself.

**The unified build.** Enabled components run in four stages (table recipes, declarative UI &
HUD and atmosphere edits, audio edits, mod files and item packages) and one writer is
decided per game path. Identical bytes are kept once. Tables (`.pabgb`/`.pabgh` and
`.staticinfobody`/`.staticinfoheader` as pairs), `.paloc`, `.pappt`, `.pab`, `meta/0.pathc`,
the item icon XML and the bone offset table are merged record by record on the shipped file
with the existing overlay merge; two components changing the same record stop the build with
the record named. Every other file (meshes, textures, prefabs, action charts) that two
components write differently blocks the build until one is unticked or a priority winner is
named for the path; the winner field is read and honoured, but no interface sets it yet. The
result is one loose DMM mod, published atomically, with a compatibility record in CDMW's
history store and shipped-file hashes in the mod's manifest. Before publication the
builder checks the output against the workspace and component paths and verifies the
mod files and packages used for the build. Fixture builds retain DLC
requirements from enabled components and allocate distinct stock indices per shop in
the top-level StockData field. The nested item value is preserved. Established on fixtures: the
decisions above, cancellation before and after the publish, and that an audio component built
in a project gives the same bytes as the studio's own loose mod (`e19e96dea`, `c125ed1bd`,
`abe4ef5ab`). **Open:** the composed table, string, part-table, stylesheet, preset and
sound-bank files are written as whole loose files. Whether DMM mounts such a file as it
mounts any loose file, whether the game then reads it, and whether a whole-table copy loses a
DLC layer's rows (the Conflict Inspector itself warns about that case) are unchecked; the
build's own documentation says loose table serving is not game-proven by these checks.

**Conflict rules.** The Conflict Inspector reads DMM 5's `bin64/dmm/manifest.tsv`,
`config.json` (`activeBrowserMods`, `definitiveLoadOrder`, `selectedLanguage`),
`backups/mounted.json` and the `mods/` and `archive_cache/` folders, read only, and falls
back to the manifest and a folder scan, with a banner, for any field it does not find
(`493eb33c3`). Layer 1 names, for every game path two or more mods write, the winner the
manifest serves when the loadout is mounted and otherwise a winner *predicted* from DMM's
load order (later wins), the shadowed losers, files DMM merges itself, identical copies,
disabled-only losers and "pick one" sibling variants enabled together. A project's planned
unified mod can be added last as a Pre-Send Dry-Run, always as a prediction. Layer 2 looks
only at colliding files: whether copies of a structured file merge record by record against
the shipped file, mesh, material and texture sets split across mods, global singleton files,
full copies of files the DLC updates, whole-file replacement of stylesheets and sound banks,
voice-language notices and `.cdpatch` recipes on one table. A finding hands off to a separate
CDMW-written mod or an existing studio; no source mod and no DMM setting is changed. The
report replaces every path on the machine with a placeholder. Established on fixture DMM
loadouts: the winner and predicted-winner rules, banner fallbacks (missing config, changed
fields, unknown manifest version, stale mount), the Layer 2 classifiers, caching by size and
time, and that scans leave DMM's and the game's folders byte-for-byte unchanged. **Not
established:** that the manifest winner or the predicted winner is what the running game
loads (the report says so itself), DMM versions other than the fixtures' shape, and the
heuristic that variant names saying "pick one" are alternatives.

**Patch Health.** Five tiers are assigned against the installed game's identity (the
`meta/0.paver` build and the executable hash): Verified Healthy, Auto-Rebasable, Stale /
Review Needed, Incompatible and Unverified Third-Party. A mod CDMW did not write is always
Unverified Third-Party, whatever heuristics say (DMM's mount older than the build, full copies
of DLC-updated files, files that no longer read as their format, files older than the game
executable); an unknown baseline or a build that cannot be compared is never Verified Healthy.
Projects are judged by the shipped-file hashes recorded at their last build, the owners' own
verdicts for recipes and audio, and a dry build; CDMW mods by the `.cdpatch`
contract, the hashes in their manifest (UI & HUD, atmosphere, project-built) or their recorded
baseline and the 3-way comparison used for mod updates. A rebase previews changes and
removals off the UI thread, publishes only CDMW-written, Auto-Rebasable entries, refuses if
the game, reviewed project or mod changed, rebuilds a packed mod beside the original, and never plans or
writes a third-party mod (`dba286a65`, `c125ed1bd`, `abe4ef5ab`). Established on fixtures: a
simulated game build bump and patched shipped files move mods between tiers as described, and
a third-party mod's bytes and times stay untouched. **Not established:** that the tiers
predict what a real game update does to a mod in play; a tier is an offline comparison of
bytes and records, not an in-game check.

**AI tools.** `mods.project_list`, `mods.project_inspect`, `mods.dmm_conflict_scan` and
`mods.dmm_patch_health_audit` only read. The rebase stays a reviewed step in the interface.
The conflict scan tool does not yet pass the DLC file list to the Layer 2 pass, so it reports
no DLC-shadowing findings that the page does.

Open questions:

- Does DMM mount, and the game read, a composed loose table, string table, stylesheet, preset
  or sound bank from a unified project mod, and does a whole-table copy hide DLC rows?
- Which winner does the running game use where DMM's manifest and the predicted order differ,
  and does DMM's `definitiveLoadOrder` match its merge order for every file kind?
- Do the DMM 5 file layouts the reader depends on (`config.json`, `mounted.json`,
  `manifest.tsv`) hold on DMM versions beyond the fixtures' shape?
- Does an Auto-Rebasable verdict after a real game patch turn out right once the rebuilt mod
  is mounted and played?
- Priority winners cannot be chosen in the interface yet, and the planned component kinds
  (combat and moveset, outfit refit, housing, ship parts) are still not buildable.

Tests: [project schema and composition](../tests/test_cdmwproj_domain.py), [workspaces and build](../tests/test_cdmwproj_service.py), [Conflict Inspector](../tests/test_dmm_conflict_inspector.py), [Patch Health](../tests/test_patch_health.py).

Sources: [independent items and composition][independent-items],
[existing texture modules][independent-textures], [semantic export format][semantic-export],
[manager/export boundaries][new-item].

### 12.5 Live Link with Crimson Live Edit (archived)

**Runtime disabled.** The Live Link implementation and tests were archived on 2026-11-29. The repository retains the schema and shared verdict fixtures. The following description covers the archived design.

Live Link connects CDMW with Crimson Live Edit, a separate in-game companion mod, so that the studios can preview an edit on the running game and take Live Edit's live edits back as drafts. It is a local file mailbox, not a loader: Live Edit publishes `status.json` and answers commands; CDMW reads it, writes its own heartbeat and one command at a time. Only declarative JSON crosses the boundary, plus payload files CDMW stages itself (GLB, PAC, `.pac_xml`, DDS); CDMW carries no Live Edit code, address data or binaries, injects nothing and writes no game archive or save. The mailbox is `%LOCALAPPDATA%\CrimsonLiveEdit\live-link`, outside every game folder. Reviewed 2026-11-24 against commits `7ae540bcf` to `6ba4205dc`, merged as `8ea6ac498`; deferred for `alpha.8` on 2026-11-29 for lack of pre-release game testing.

**Contract.** Format `live_link_v1`, published as [`schemas/live_link_v1.json`](../schemas/live_link_v1.json) with 155 shared verdict cases in [`tests/fixtures/live_link_v1/cases.json`](../tests/fixtures/live_link_v1/cases.json) (sha256 `a2e210e8...16007b`). Documents are strict UTF-8 JSON with closed key sets; a duplicated key, a BOM, NaN, deep nesting or trailing bytes is refused. A command carries Live Edit's session token and epoch, a deadline on Live Edit's tick, the game build (`meta/0.paver` and exe size) and, for previews, the focused item's source hash.

**What has been observed live.** Nothing recorded. No CDMW commit, test or document of this feature records a run against the game, and Live Edit's own notes say the same ("Not seen in game"; "These are offline checks").

**Open.** Runtime preview, `Clear Live Preview`, placement offset, shader mapping, `speed_live` and `effect_apply` all require in-game verification.

Sources: [`schemas/live_link_v1.json`](../schemas/live_link_v1.json), [`tests/fixtures/live_link_v1/cases.json`](../tests/fixtures/live_link_v1/cases.json); confirming commits `7ae540bcf` (contract), `5600ebf6f` (speed factors object, geometry preview, studio apply), `6ba4205dc` (apply fixes), `e534df768` (Blender Bridge chain).

## 13. Virtual loading, native resources and saves

**Retired.** CDMW no longer loads anything into the game itself; items reach the game
through DMM. The virtual loader's native sources and research notes were removed from
the repository on 2026-11-19; the links below point at the last revision that held them.
What follows is the historical record of that route, kept for its findings. Live Link (Section 12.5) previews edits through Crimson Live Edit's own editor admission and is not a revival of this route.

### 13.1 Guarded launch and recorded game evidence

The experimental virtual loader prepared a private, verified game view and
launches through an admitted executable/bootstrap route. It does not turn every
independent package into a new native registry. Physical and virtual ownership
remain separate; preparation and publication have their own recovery contracts.

At the research baseline, the general redirect mode remains gated. The reviewed
controlled-launch route requires an explicit launch and a fresh verified save
backup. Startup has exact-build checks and a separate process/readiness handshake.

The recorded controlled observations are specific:

| Recorded observation | Evidence boundary |
| --- | --- |
| Startup diagnostics reached the title screen, with readiness observed before the first archive read | Establishes the checked startup route, not acceptance of every package |
| Two test items appeared in the camp shop, equipped and returned in saved inventory after restart under the same profile | Narrow user-confirmed item/profile scenario |
| Display-name changes reached the saved items without repurchase | Does not establish arbitrary asset or behaviour updates |
| Removing one package left the other saved item usable; restoring the originals in reverse order recovered both saved swords | Does not establish safe loading of arbitrary saves with missing providers |

These historical observations are recorded in the source documentation. They
were not rerun for this reference and must not be expanded into a general
mod, animation, effect or save-compatibility claim.

Source: [virtual-loader contract and evidence][virtual-loader].

Targeted continuation, 2026-10-21: a different ASI-loader file identity does not
by itself demonstrate incompatibility. Inspection of UAL 9.7.4 preserves the
required forwarding/startup instruction shapes at changed code, import and
phase offsets. A separately pinned private probe variant uses those witnesses;
the strict build, actual frame-matcher fixture and no-session inert check pass.
The first controlled activation passed startup/install but closed early with
incomplete headers; that failure is preserved. A corrected bounded caller then
captured the exact independently prepared private archive path with the same
current loader and unchanged probe binary. Fresh independent packet/provenance
review and exact restoration pass. The differing loader therefore worked for
this guarded path route. The later selected payload reads are recorded below;
resource use and production loader admission remain separate and unproved.

On 2026-10-23 the user separately requested installation of the first authored
Sword for their own visual test. The existing supported composed physical route
records verified writes and a matching backup. This adds no native registry
admission or shop/inventory placement; the reported Live Edit Add callback timeout
is under separate diagnosis, with appearance/equip/save still unproved. The
[resource and installation boundary](#133-native-resource-loading-separate-from-item-registration)
distinguishes that overlay from the earlier controlled captures.

Targeted continuation, 2026-10-25: a published launcher-independent profile
(standalone mode 4) loads without a CDMW session host. After DMM mounted its own
group, CDMW applied and published a five-sword profile against that mount. A launch
from DMM came up ready in the game's process with redirected mount-table,
texture-registry and private archive opens, and the user confirmed all five items
in game. The profile holds only while DMM's mount is unchanged since publication.
Save behaviour and removal remain untested.

Targeted continuation, 2026-10-26: the runtime can compose packages itself at launch.
A portable C++ port of CDMW's record merge, its codecs and the archive reader and
writer reproduces CDMW's composition byte for byte in parity tests and on the
installed game. Five change sets written from CDMW's resolve of the five Wolf Trial
packages composed at game startup to a view byte-identical to the confirmed one: 6.2 s
on a cache miss, 312 ms when reusing the verified cache. The game opened the composed
files through the hooks. On UAL's startup path a new thread does not run before the
runtime's initialization returns, so the composition runs on the startup thread; a
build that waited for worker threads never finished. With compose mode then enabled,
the user found all five swords in the inventory of a loaded save. The change-set input
is provisional until packages carry their own `runtime/` members. After a real DMM
remount the next launch composed again and the user confirmed the swords; saving under
composition remains untested.

### 13.2 Native item registration: a rejected shortcut

Read-only analysis identified the ItemInfo owner and startup loading path.
The ordinary/qualified static-info naming pattern initially suggested an
additive family source. The inspected consumer did not establish that route:
a second nonempty header replaced primary count/pointer state while metadata
appending and the single unqualified body cache left unresolved ownership.

The materializer assumes an existing ordinal slot; it does not by itself grow
the registry or register a new numeric key. A return value reporting success
also does not establish complete field parsing or catalogue finalization.

**Conclusion:** The selected unchanged static-info loader is not an established
additive registration API. A real route needs allocation/ordinal ownership,
auxiliary linking, scheduling/thread requirements, failure cleanup, rematerialization
and persistence. No registry call is enabled merely by locating a plausible
function or string.

#### Later bounded registration evidence

Targeted review, 2026-10-21: the retained `.cditem` work goes beyond the rejected
static-loader shortcut. A recorded game experiment added four ItemInfo rows with
numeric/name/getter joins. Separate native isolated experiments established
original typed backing and selected map-reader behavior under explicit helper
substitutions. These experiments do not establish a complete native package route.

The fixed-backing result also rejects count-last as a readiness barrier: the
selected native numeric lookup can expose a new ordinal when its bucket pair
becomes visible, before a final map count or diagnostic owner count changes.
Backing, metadata and private decoder routing must be ready before that exposure.
The full native name callback, affected concurrent readers/writers, ordinary
maintenance and a coherent full owner remain open.

The retained fixed-backing fixture was already built and run on 2026-10-19.
The 2026-10-21 review matched its twelve referenced source/result/binary pins;
it did not rerun the experiment or promote it to game evidence. Native
independence remains unadmitted. That reconciliation reviewed source
`905c0ca7b55763f554968031628138d49af4d8b6`.

A further 2026-10-21 continuation from
`0aa0a1bea155c982a5aea8ce0ac39edf9d3e166f` reproduced a separate composition
hazard: sequential single-map calls can expose the numeric entry before the
name map refuses validation. Source review also identified premature cleanup
on observer reentry. A maintained
[paired-publication C++ experiment](https://github.com/Ratty123/CDMW-Full/blob/52cc7e8f60ee16930cc68b49b80ae89c368a66d0/native/cdmw_virtual_loader/research/README.md)
now validates both maps and concrete owned backing before writes, retains their
ownership together, and rejects recursive publication without cleanup.
Its 41 cases and 963 checks pass under address/undefined sanitizers.

This is new owned-memory model evidence. Both lookup paths, rows, metadata routes
and completed resource bytes are modeled; no engine constructor, native file
operation or game execution occurred. The fixture deliberately records partial
numeric/name visibility, so concurrent-reader atomicity remains unproved.
Joining actual native storage and decoding to a qualified reader boundary is
still required. Other reference sections retain their existing review scope.

Sources: [native registration investigation][virtual-loader] and the
[current identity/native architecture contract](https://github.com/Ratty123/CDMW-Full/blob/52cc7e8f60ee16930cc68b49b80ae89c368a66d0/native/cdmw_virtual_loader/research/runtime-registration.md).

### 13.3 Native resource loading: separate from item registration

The recorded related Loadouts investigation identified an asynchronous resource
manager with cache lookup, factory selection and scheduled loading. The reviewed
cache compared nonempty names byte for byte; normalisation by earlier callers
remains a separate question.

Historical receipts reported private mesh/material/prefab and DDS loading stages
and a later component-to-mesh link. Those receipts did not establish a final
texture-to-mesh binding or complete visible scene application. Their reporting
version label also lacked a bound reporting-binary/source/host identity chain.
Current executable pins do not retroactively supply that provenance.

Generic prefab resource loading does not establish the consumer of
`PAPPT.sockets_path`, private socket loading, independent ItemInfo registration
or safe replacement/retirement of cached resources. Those contracts need their
own receiver, lifecycle and actual-consumer evidence.

Separate `.cditem` experiments recorded private native metadata parsing and
lookup of the expected private entry. Source qualification established the
file-manager wrapper and conditional holder close/release. The 2026-10-21
continuation now identifies the concrete open/read/size methods and holder
construction against the unchanged executable and current/retained REA evidence.
The complete read body waits pending I/O before normal return under the bounded
valid-private-handle and unique-operation Win32 assumptions. Its AL success
value still hides terminal errors and exposes no transferred count. These are
source/API conclusions. The later fixed 102-byte game observation is recorded
below; visible use and general resource retirement remain unproved.

The new offline [private archive path reviewer](https://github.com/Ratty123/CDMW-Full/blob/52cc7e8f60ee16930cc68b49b80ae89c368a66d0/native/cdmw_virtual_loader/research/runtime-registration.md#private-archive-path-evidence-review)
binds independently pinned preparation, the selected private archive and its
expected payload. It refuses a different archive beneath the same root. Focused
fixtures and a retained-input check passed on 2026-10-21. The later controlled
B113 capture now passes exact-path review and a separate actual process/source
provenance join. That path result did not itself prove byte delivery or resource use.

The maintained [per-package resource image preparation](https://github.com/Ratty123/CDMW-Full/blob/52cc7e8f60ee16930cc68b49b80ae89c368a66d0/native/cdmw_virtual_loader/research/runtime-registration.md#per-package-resource-image-preparation)
now produces a separate PAPGT/PAMT/PAZ image from each package's actual validated
compiler contributions. Each included resource is joined to that package's
ownership and reservations. Shared definitions and integrations remain omitted
and reported; this preparation does not publish a game or profile change.

Twenty-four focused cases are verified on owned synthetic fixtures, covering
exact compiler/archive bytes, independent updates, retained ordering,
removal/reinstall and identity-profile transfer. The report distinguishes
package UUID, canonical content, exact ZIP artifact, reservation and resource-image
digests. It also distinguishes current resources from retained retired paths.
The image-local group and archive ordinal do not establish native discovery.
Small fixture verification does not qualify the large-payload helper path,
native decoding, resource retirement or save behavior.

A later path-probe review found an overlapping-callback race between metadata
production and the independent path one-shot. The separately frozen successor
claims that complete chain once. Deterministic owned native controls reproduce
the old concurrent/reentrant behavior and verify the fix with synchronized
fixture dependencies. No engine metadata/path function or private payload is
executed by those controls. The compiled probe's first controlled startup
produced valid headers without a path body before an early liveness-triggered
close. That incomplete failed evidence is preserved. The unchanged compiled
probe then produced the exact B93 private archive path under the corrected
caller. Fresh independent decodes join complete native packets to the owned
process and source pins, with provider and ItemInfo counts unchanged. Exact
restoration and process closure completed in 24.406 seconds. This verifies
path construction independently of file-I/O qualification.

The separately versioned small-read prototype now builds with bounded
selected Windows entry/root and hook-composition witnesses. Its first compiled
synthetic run failed once it reached the simulated file manager, while the
selected API-guard controls passed. This is retained failed isolated validation;
static inspection locates incorrect computed function addresses in the test
fixture. The separate fixture-only correction now passes all 18 compiled read
cases with the actual probe header and CFG unchanged. Actual own-process API
guards and the unchanged ASI's inactive check also pass. The subsequent
2026-10-23 controlled game run returned all 102 expected bytes from the exact
112-byte private archive after normal return. Independent review joins physical
open/read captures, source and owned process identities; exact restoration
completed in 39.235 seconds. Both full stock snapshots precede the private
operation. The initial failed fixture is retained. This fixed byte observation
does not expose API success/count or prove actual resource consumption, general
retirement or native item admission. Production admission remains unchanged.

Definition-consumer source review against build `1.0.0.2976` also distinguishes
typed backing from private-byte routing. The ordinary getter's cold branch
first obtains the stock body Reader; bulk has a distinct direct materializer
call. Retained real private-cache decoding proves explicit helper calls, while
central routing of newly owned ordinals remains unproved. The earlier stock
fetch dependency must also be qualified. This is source evidence, not a new
game failure or independent-item admission. Further executable review identifies
the typed loader, reset and global publication slots. The 2026-10-23 passive
game witness now observes the global ItemInfo owner already set while its
count, metadata and backing are empty at loader entry. Normal return has 6,816
entries and matching metadata/cookie. The loader and bootstrap threads differ;
TLS was not sampled. Pointer presence is not metadata readiness. This does not
show another reader using partial data or establish exclusion, safe publication
or lifetime. A subsequent actual return address joins the unchanged serial
149-family dispatcher: all load and `+0x60` calls precede the retained AF1
before-finalizer boundary; later passes and outer task completion follow.
Reconciliation with existing B115 data already establishes that AF1 was reached
with all 6,816 stock slots resident, matching metadata keys, zero expiry and both
maps. Both full snapshots precede the private operation. The stock body-reader
field is zero and phase TLS is unknown. These observations qualify neither a
cold stock-reader path nor all-reader/maintenance coverage or safe publication.
Original native reservation of an unexposed tail and subsequent checked record
staging are now observed with stock counts/maps unchanged. Unpublished pair
preparation passes ten owned native cases, five physical encoder channels
and independent emitted-code review. Its controlled game capture now also
produces both complete unpublished maps, with public maps/counts unchanged;
root physical/source/restoration checks and independent actual review pass.
Joining getter/bulk still requires coherent
maps, failure-stop and lifetime. Complete source review
explains stock eager materialization and the later auxiliary-state/link checks.
Expiry zero permits sampled eviction; eager loading cannot replace private
rematerialization or the later derived-manager validation. Constructor-registered key/
name adapters are not lifecycle callbacks.

The next resource proof joins the two separate package images to an actual
engine consumer. The actual-compiler fixture images contain distinct 144-byte
DDS payloads at offset 2704. The separate producer passes 17
compiled native cases and 13 aggregate wire reviews with engine substitutes,
including full-payload/last-byte controls and a recheck of the first context after
creating the second. These controls preserve constructor side effects as an
explicit actual-game question. The subsequent game attempt refused metadata
comparison before either read, and independent review confirms exact restoration
in 40.860 seconds. A four-byte error in preparing the expected PAPGT group record
was also present in the fixture's substitute response. A separately frozen source
successor corrects that boundary with four focused generation/format checks and
passes its own 17 compiled native cases/13 aggregate reviews plus inactive
loading, followed by independent linked review. Its reviewed successor controller
now compares both complete private payloads in the actual game, with a metadata
recheck after constructing the second context and exact physical archive-open
joins. Independent capture review passes with no material defects, and exact
restoration completes in 40.985 seconds. Original raw/offline false flags remain
unchanged. The selected fixed bytes establish neither actual engine resource
consumption nor general context independence or retirement.

External-mod comparison validates canonical game-relative paths separately from
the `.cditem` resource-root allowlist. Unrelated sequence files no longer block
private-image preparation; mounted and selected-folder fixtures preserve the exact
package images. Package resource limits, source/containment checks and unresolved
native capability boundaries remain unchanged.

The separate reserved-tail adapter passes its native fixture, independent linked
review and controlled-caller source review. Its 216 full source pins protect all
167 runtime origins with 210 recovery sources within the unchanged 256 limit.
Its subsequent controlled game capture passes the four original-helper forwards
and the expected AF1 reserved shape, with stock logical counts at N, consistent
stock identity maps and four null tail slots. Physical/process/restoration checks
and independent actual review pass, with restoration in 30.719 seconds. Cleanup
execution remains unproved.
The following checked stage reuses the unchanged Cache with base N/native spans
N+4; Router/null-tail observers and the four-argument central materializer remain
separate contracts. Its native fixtures, encoder/parser controls and independent
linked/caller reviews pass. The 218-pin caller retains all 167 runtime origins
and three decoders with 212 recovery rows within the unchanged 256 limit. The
actual game capture completes four constructors, two-argument Bool decodes and
inspections with exact keys, names and cursors. Full represented stock prefix,
header and maps remain equal except four exact tail pointers, and public
counts/maps stay unchanged. Root physical/source/process checks and restoration
pass in 29.391 seconds; independent capture review also passes. These are one
item and three perk records, not central private-item integration or a two-item
gameplay/save result. The existing unpublished pair builder now passes its owned
native qualification and independent emitted-code review. Its controlled game
capture produces two private 6,820-entry maps from stock N=6,816 plus four staged
Rows, using eight native inserts and twelve name callbacks. Public maps/counts
and represented owner/source/record bytes remain unchanged; all five physical
channels and root restoration checks pass in 47.188 seconds. Independent actual
capture review now passes with no material defects. Normal closure followed the
guardian's stale-heartbeat decision while offline review ran, rather than solely
an explicit result-close request. This restoration is historical and precedes
the later authorized physical Sword overlay.

The V3 owned-dummy DbgEng check now passes strict compilation, all eight held
threads over five snapshots, typed contexts/TIBs/stacks and explicit
detach/resumption, with cleanup in 1.701304 seconds within 20 seconds and
independent actual review passing 88 pins. This is
platform evidence, without a game reader or writer lease. The selected pause
also stops the target publisher. Debugger-read counter equality does not exclude
caching, and [Microsoft's memory-write contract](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/dbgeng/nf-dbgeng-idebugdataspaces-writevirtual)
requires attention to partial byte counts and cached stores. The separate owned
V4 scratch-store experiment with independent process-memory readback/restoration
now passes independent source review, strict compilation and one owned native
run. Its first foreign-MSBuild preflight refusal remains preserved. Three direct
process-memory phases observe exact 32-byte pattern/restoration and fixed worker
counters, followed by explicit detach/resumption and cleanup in 2.388533 seconds.
Root verifies 68 raw files; independent actual review passes 120 closure pins
without material defects. This excludes
a debugger-cache-only pass for these bytes, without proving an atomic OS/I/O
freeze or game publication. Actual owner commits, prepared Router activation, resumed
continuations and complete reader/cleanup coverage remain unqualified.

The actual-owner source roster additionally identifies a durable-cache gap:
the staged allocator is tied to original owner state and the incomplete startup
worker/controller context. Dormant Router activation and a final-shape cache
continuation for later hot/cold getter/bulk use still need native allocator,
thread/TLS, source and lifetime qualification. Retained hot records do not
establish that durable route.
The underlying identical backend nevertheless has a retained B81 family-zero
witness for controlled eviction/rematerialization on two different threads,
both with TLS selector zero. It narrows the backend question without qualifying
arbitrary later callers, concurrency, natural eviction or final-owner publication.
Read-only build-2976 source inspection now verifies bounded heap/helper entries,
including a distinct indexed TLS context and atomic cross-owner free handling.
The selected record allocation takes a general aligned path. Independent
PE/instruction review accepts the captures. A selected follow-up independently
verifies the raw allocation dispatch/general body and base-relative aligned-pointer
recovery. Their external context and block/pointer services and metadata
prerequisites remain unclosed, alongside live readiness, queue draining and
borrowed-record lifetime.
These source findings do not qualify the durable native route.

A separately compiled direct-call precursor passes 27 owned native cases
on 2026-10-24, exercising typed forwarding, original C++ exceptions, TLS binding
restoration, nested/concurrent association and terminal patch-failure handling.
Independent linked review accepts the actual same-page CALL boundaries, selected
GuardCF membership and active unwind cleanup. All owned processes retire and
input pins remain unchanged; independent actual review passes all raw logs and
runtime layouts. These are isolated fixture observations, without
a natural game call, game thread contract or publication lease. Existing early
UAL startup does not exclude younger threads or all executors from a shared
code page. External executable-code changes and safe resumption after
already-used callers remain unqualified; uncertain mutation must stay contained
until owned termination. Native routing, resource use and lifecycle remain open.

One separate ordinary DLL load now observes its selected non-ASLR preferred
base and three uncalled compiled wrapper addresses within the numeric source
CALL range. This is owned placement/arithmetic evidence, without proof of runtime
CFG enforcement or production placement. Effective CFG requires `/DYNAMICBASE`,
disabled by this exact experiment. A quoted-option postcheck failure is retained
beside a separate accepted compile/link proof. Static follow-up also
independently verifies the selected allocator base/size arithmetic through
35 physically joined instructions. Further block-selection and classifier
reviews identify the selected small/default path and derive class 25/cell
`H+0x668` for the `0x44F` request. These are file-derived results without a live
cell read. Independent candidate-helper review now joins 64 instructions,
including atomic tagged-head detachment followed by ordinary staged-list and
counter updates. External serialization and safe reclamation remain unproved.
The overlength diagnostic has no local requeue if it returns; no game defect
is inferred. Replenishment source review reaches the producer with a full
cell-derived size. A separate free/consumer source join matches offsets and tag
masks without concrete metadata-base identity or complete queue-drain proof.
Producer review also joins local owner/size/quotient/flag stores through 75
instructions, without initial descriptor/block-count provenance or a nonzero
divisor guard. The descriptor wrapper's 35 reviewed instructions only route
onward. The normal descriptor target also passes 140-instruction review: its
block-count store targets scanned `D`, without proving identity with returned
`M`. Post-call R11 preservation stays unresolved. Descriptor/backing provenance,
metadata validity, synchronization and lifetime remain unqualified.

The bounded TLS-initializer capture also joins 31 instructions: its guard store
precedes a list of nineteen callback cells, without a local heap-pointer check.
The numeric loader TLS index is unobserved. Completed readiness, exception
behavior, ownership and ordinary-caller lifetime remain unqualified.

Independent callback/template, lazy-entry and thread-heap reviews now trace the
initial `+0x90` template pointer into a separate lazy-allocation path. The
nineteen callbacks do not locally write that field. A reviewed leaf capture
locates its dynamic TLS store. Its separately reviewed tail forwards the pointer
and a global index to the declared `FlsSetValue` import; the caller ignores its
result. A reviewed key writer passes a callback address to the declared
`FlsAlloc` import and stores every normal returned DWORD without testing success.
The declared callback delegates cleanup before its normal-return FLS-clear
request; invocation and cleanup effects remain unproved.
The null-candidate path still reaches attempt-counter work. Live key
validity, successful registration/association, cleanup and thread/heap lifetime remain
unqualified. B81's later-thread rematerialization has no allocating-thread
termination witness. Native inspect/release and same-Cache rematerialization
after confirmed OS-thread exit remain a distinct lifetime check.

A separate owned Cache and Router continuation
is source/linked reviewed and compiled. It retains one fresh Cache through
dormant preparation and checked local activation under its own publication lock;
old Stage guards remain unchanged. All fifteen owned cases now pass after a
preserved resource-guard refusal, including later-worker hot/evict/cold behavior;
independent actual review passes 62 current pins, raw child/exit joins and
lifecycle/refusal assertions without material defects. This supplies no engine
context, game reader coverage, central routing, resource use, lifetime or
native-admission proof.

A separate owned thread-retirement fixture passes five cases and independent
source, linked and actual reviews. It retains one Cache and fake Api through
worker A, confirmed OS-thread exit, coordinator inspection/release, then worker B
rematerialization and the same checks. Its parked-work negative refuses release
when work is done but the OS thread has not exited. This verifies owned ordering
and evidence collection; its identity-prefix fake decoder does not qualify
native decoding, FLS cleanup or record lifetime. The configured eight-second
wait does not establish a hard eight-second total wall limit.

A separately source-reviewed native retirement caller v1 passes its strict
standalone build, independent linked review and one exact-PID direct-interpreter
inactive load. The first virtualenv PID-join failure remains failed. The context
observer, retained Trial and synchronous bounded codec are compiled; that caller's C++ encoder has not executed. Raw TLS values infer no readiness or first-ever use.
File-only collector v2 passes nine new capture-order/refusal checks and source
review after its preserved v1 refusal. The external eight-second validator and
collector still need active guardian arming, immediate owned-process stop, a
fresh post-validation completion clock and provenance/recovery integration.
Actual B80 calls and post-exit record survival remain unperformed, alongside
engine readers, publication and resource/save proof.

Arming gate v4 passes independent source and build-driver review after the preserved v2/v3
refusals. It requires the exact guardian acknowledgment before bridge installation
and permits mutable callbacks only after successful startup acknowledgment.
Seventeen pure acknowledgment-codec checks pass, but this source is uncompiled
and supplies no active guardian or deadline/stop proof. The retained process handle passes three owned Win32 cases and independent
actual review; its earlier foreign-build preflight refusal is preserved.
The standalone C++ wire fixture passes strict build, linked review and six
actual synthetic record cases.

Independent static FLS review qualifies owner-gated context retirement, possible
16-slot context caching and delegated backing handling. It establishes neither
freeing nor preserving outstanding item-record payloads. Further reviewed mode-2
visitors distinguish raw zero-node metadata/backing handling from nonzero region
handoff. Deeper helpers, counter meanings and the private-record-to-node ownership
join remain open.

A further reviewed nonempty-head allocator path links raw block return to that
same counter increment. Aligned-pointer membership, complete accounting and
post-exit lifetime remain unproved.

A separate collection-decision component passes source review and 93 fake-only
checks. It samples the supplied clock after collector and wrapper validation
and immediately asks the same retained handle to stop on every final decision.
It supplies no active watchdog, actual Windows clock/stop or retirement proof.
The watch design separates collector work from the sole stop owner. Its
256-byte start-channel codec passes independent source review and 332 bytes-only
checks, joining the exact acknowledgment and one-shot 32-byte native start.
Stateless decoding supplies no publication history, atomic or readiness proof.

The injected crash-stop lease passes source review and 105 fake-only checks;
its lazy Win64 adapter separately passes source review and 62 fake ABI/wiring
checks. The source authenticates one handle with the additional Job-assignment right,
verifies a new unnamed noninherited kill-on-close Job and retains uncertain
ownership explicitly. Its owned Windows Job and guardian-crash behavior now pass actual review;
Steam/game compatibility and complete-watch Job ownership remain unqualified.

Caller v5 passes independent source/build-driver review. It opens the matching
start channel before bridge installation, then commits the same 32-byte start
and wake signal before the start-file write. The existing Trial and callback
publication order are retained. V5 remains uncompiled; no channel creator,
reader or active watch has executed. These are source prerequisites, with no
deadline, crash-stop, retirement, engine lifetime or native-admission proof.

File-only review of this host's pinned kernel32/KernelBase export tables finds
no named `InterlockedCompareExchange64` entry; no live symbol lookup occurred.
A separate data-only native atomic interface now passes source/build-driver
review. It owns fresh noninherited mapping/event handles, separates creation
from arming and acquires published state before reading the start payload.
The fixed Python binding passes independent review and 100 fake-only binding
checks, retaining publication history and quarantining uncertain ownership.
A benign producer and the complete owned IPC qualifier now pass independent
source review. The qualifier requires both actual build proofs and separate
linked reviews joined to its exact source before native loading or child
creation. Its 201 fake-only checks cover pipe capacity/ownership, framed status
and explicit process retirement. A frozen predecessor was refused because
optimized Python could erase helper assertions; its successor requires isolated,
nonoptimized interpreters before setup. Timestamp and failure-receipt corrections
retain the failed first fake run. Those IPC2 source-stage results remain
historical; the IPC3 failure and current IPC4 qualification are recorded below.

The retained guardian V2 source passes independent review and 243 focused
file-only checks, including witnessed empty diagnostic logs while refusing empty
code and JSON. Its three owned Win32 handle cases, six compiled synthetic wire
cases and three owned crash-lease cases retain their independent actual reviews.
Those three component records remain unchanged.

The current V6 caller now passes strict zero-warning compile/link from a shorter
source and output location. All 34 native program/CMake/header files match V5
byte for byte. This actual build resolves the observed path-length failures;
the existing identity header was never missing. The original long-path failures
and the intervening guard refusal before compilation remain preserved. The
fresh output has its own reviewed wrapper and dispatch record; later linked
review must join both that outer provenance and the inner build proof.

Both V2 channel products also pass strict zero-warning compile/link and exact
linked review for the source-reviewed IPC3 qualifier. Its 201 focused fake
checks pass. The first actual publish case refuses the pipe endpoint/type/read
mode/instance predicate before starting the producer. The failing endpoint,
individual comparison and raw returned values were not recorded. That failed
attempt remains unchanged; the separate fresh-pipe diagnosis follows below.

Independent bounded cleanup review confirms the two first input-pipe handles,
owner DLL/kernel references and the direct case process were released; the
case process exited 1 and its retained handle closed. The original case and
outer failure/resource-false flags remain unchanged. This does not certify the
legacy identity module, lifetime Job, unexposed tool handle or whole process
tree. No later IPC3 case ran. The first pipe-only diagnostic source was
refused for exceptional child cleanup and final-receipt gaps and never ran.

The corrected V2 diagnostic now passes complete independent source and actual
review. One fresh owned pair reports flags 9 on the server and 8 on the
client: the local-clients-only bit is returned with the endpoint bit. The
old exact endpoint-only comparison rejects both of these observed values.
Read mode remains zero, maximum/current instances one and both quotas 4096;
peer identity, noninheritance and pipe type also pass. Both pipe handles,
child kernel reference and parent identity reference have checked release;
the exact diagnostic child exits zero with its retained handle closed.
This reproduces the flags mismatch on that new pair; it does not recover
the original IPC3 endpoint/scalars or qualify a producer/channel/game run.

The frozen IPC4 successor requires exactly the observed local-only plus
endpoint flags and retains all mode, instance, peer, quota and handle
checks. Its 209 focused fake-only checks pass, including missing local
protection, wrong endpoints, message mode/type and unknown flag bits. The
native products are unchanged and their exact linked reaffirmations bind
the approved complete IPC4 source. All seven fresh owned Windows cases
now pass independent actual review: publish, claim-pending, regression,
mutation, malformed record, mapping collision and event collision. All
seven direct case processes retire with fresh signal/exit-zero and
explicit retained-handle closure. The five launched producers retire
normally; collision cases start none. Every scoped case/controller
resource check passes, with unchanged inputs and empty fresh censuses.
This establishes the owned IPC channel only. Legacy outer identity, Job,
tool-handle and whole-tree limits remain; the failed IPC3 result is not
relabeled and no game/native-feature admission follows.

Watcher V3 and V4 remain frozen and refused. V3 missed an integration
reference; V4 omitted exact current-watch component-review joins and coupled
the first owned full-watch prerequisite to the game-only caller. Frozen V5
corrects those source contracts and passes 299 focused fake-only checks. It
requires the production V6 source, build, linked and inactive-load proofs in
both modes, while its owned mode additionally requires a separate native test
target and evidence profile. Fixture evidence cannot satisfy game mode. The
completed fixture record must join the actual ACK identities and armed tick
before the final decision. V5 has complete independent source approval with
all deferred actual
qualifications still mandatory. The 299 passing fake-only checks and source
approval do not activate the watcher or replace a complete owned-watch run.

The separate owned fixture reuses the real retirement core with OS threads
and allocations, plus the unchanged Lease/ACK/RCS1 helpers. Its manifest and
record format explicitly identify fixture evidence and do not imitate game
installation or engine support. Its first frozen build owner was independently
refused for checks that did not survive the blocking process census and an
ordinary Job-service import that did not bind execution to pinned source bytes.
The reviewed successor loads witnessed sources directly and rechecks the full
frozen input set after each census. It passes 131 focused checks and its strict
x64 compile/link completes with zero warnings or errors. All four direct build
tools retire normally with their retained handles closed, the identity module
reference is explicitly released, and fresh scoped censuses are empty. The
lifetime Job and outer tool/tree proof limits remain explicit. The fixture now has complete independent linked approval: its six callbacks
and read-only token match the actual executable. Its entry path uses the
separate fixture adapter; unused production parser symbols retained in linked
protocol code are not evidence of game execution. The fixture has now run in
the first complete owned attempt described below. Independent physical-byte
review finds its record internally consistent; this does not establish timely
Collector qualification or complete-watch success.

The production V6 source/PE/MAP/disassembly linkage now has complete
independent approval against this exact watcher and its actual build/output
wrapper. The inspection/step callbacks match the compiled image, ABI, unwind
and compiled CFG metadata. This remains static evidence; runtime CFG, reader
exclusion, process retirement and engine behaviour are separate proof levels.
A fresh independently reviewed inactive qualification loads the exact V6
image in a direct BASE test process, observes state zero before and after
initialization, explicitly unloads it and observes its absence. The child
retires normally on its retained handle, which is closed; its kernel and the
controller's identity module references are explicitly released. Fresh scoped
censuses are empty and no timeout, forced cleanup or unknown owner is recorded.
Independent actual review confirms this inactive prerequisite only. Lifetime
Job return, the outer tool handle and universal process/kernel closure remain
outside that recorded proof; no engine API or game session ran.

The nineteen retained component cases now have exact current-watch independent
reaffirmations, without replay, and the owned launch scope is independently
reviewed. The frozen component bundle passes the actual admission validator.
The first frozen external operator passes 37 isolated checks but its complete
independent source review refuses two uncovered failure paths: uncertain pipe
creation could bypass quarantine, and a fresh Job-helper digest could admit
changed source after validation. That source and its refusal remain immutable;
it was never executed. The successor protects the full creation-to-ownership
registration boundary and loads only the unique frozen Job source row. It
preserves the original checks, adds the failure regressions and passes all 62
focused isolated cases. V2 passes complete independent source review with the
same approved fixture, component bytes and owned launch scope. Its first launch
is refused before any owned native operation because another build is active.
That build exits naturally; the separately verified idle orphaned reuse worker
is stopped under the user's standing authorization. The unchanged fresh attempt
passes its global guards, prepares both monitoring workers, binds the actual
fixture/host/guardian identities, publishes the ACK and runs the native fixture.

The first actual complete-watch result is failed and remains immutable. The
Collector refuses a start record as future. Independent source review identifies
a stale pre-I/O timestamp race: newly published start bytes may be compared with
an earlier tick, and completion work may be backdated. The exact failed poll tick
was not logged. Independent decoding consumes all 7,616 fixture bytes and joins
the actual manifest, policy, ACK, start, scalar channel, actor births/session and
seven linked API addresses. The owned record has consistent native worker
retirement and lifecycle counters, but the Collector qualified no physical
completion and recorded no qualified completion tick. Both monitoring workers
exit zero normally, and the guardian's scoped target/worker/control retirement
checks pass. The outer controller exits one, forcibly stops its host, reports
unknown ownership and resources false, and retains nine handles without explicit
closure or API-module release proof. Process exit does not turn this into a
global resource-return certificate. A repeated pending-stop source defect is a
qualified secondary explanation; swallowed cleanup diagnostics prevent assigning
that exact branch to this actual attempt.

Watcher V6 has complete independent source approval for all 17 authored
files and 917 declared inputs. Its combined pure run records 670 passed and one
skipped physical-symlink creation branch in 59.99 seconds; synthetic reparse and
hard-link checks remain covered. The physical start observer samples its clock
after reads, and both Collectors sample after reads, decoding, metadata joins
and result projection. Those source repairs preserve the native protocol,
13-key result projection and deferred launch gates. Source and pure checks do
not alone prove actual Windows timing or a complete watch.

The nineteen retained component cases have separate Watch V6 independent
reaffirmations without replay, and the fresh owned launch scope V2 is reviewed.
The V7 production linked review joins this exact Watch V6 source and approval
to the unchanged production V6 image, source, build/output wrapper and ABI.
The owned fixture C++ and compiled binary are unchanged. The current component
bundle V2 joins those prerequisites to the current inactive-load evidence.

Inactive qualifier V5 now has complete independent source and actual approval
for this Watch V6 context. Its newly created direct BASE child loads the exact
production V6 image, observes state zero before and after initialization,
explicitly unloads it and observes its absence. The retained child handle and
child/controller query-module references have recorded explicit release; no
timeout, forced cleanup, partial observation or unknown owner is reported.
This is inactive evidence only. The sealed external return receipt retains an
inherited WatchV5 descriptive label; its exact current source/linked pins and
the separate actual review bind Watch V6. That old receipt is unchanged.
Lifetime Job return, the outer tool process handle and global process/kernel
closure remain outside the recorded proof; no engine API or session ran.

External operator V3 is frozen with three authored files and 990 declared
inputs and has complete independent source approval. It joins an already
requested stop on the same retained child and keeps diagnostic failures from
erasing ownership facts. Its first final pure run retains one failed inherited
V2-path assertion and 66 passing cases. Correcting only that test to check the
fresh scope and immutable failed predecessor leaves the operational sources
unchanged; the final run records all 67 cases passing in 0.84 seconds. A separate
global-guard refusal before Job, child or handle creation remains preserved.
Those checks and source approval are distinct from the fresh owned actual below.

The second complete owned-watch attempt is failed and independently refused.
The Collector reports that its decoded result differs from the actual native
wire, then exits two with a stop attempt and forced cleanup. No Collector FINAL
or qualified completion tick is recorded, and the guardian exits one. The ACK
publisher exits zero, while the host requires a forced stop. This is not a
successful watch or an end-to-end verification of the clock repairs.

Independent decoding consumes the complete 7,616-byte owned record. A separate
pure reproduction identifies the same representation mismatch: JSON copying
changes only the decoder's counts tuple into a list, preserving all six values
but violating strict equality with the reparsed raw record. The strict transport
correctly refuses that change. The source analogue also exists in the production
Collector; no production execution was performed. The worker's hidden result,
status and completion tick were not retained, so the physical counterexample
does not establish timely acceptance or rule out additional unlogged issues.

The outer operator records all 18 direct handles and its API reference returned
with known ownership. The inner worker records close all 14 handles, and parent
control resources return, but the guardian's aggregate resource result remains
false and Collector retirement required forced cleanup. This separates scoped
cleanup from qualification; it is not a lifetime Job, outer tool handle or global
process/kernel closure certificate. Both failed complete-watch attempts and
their independent refusals remain unchanged.

The previously pending Watcher V7 source review and owned complete-watch
qualification are complete. `retirement-watch-owned-actual-v3` records normal
completion and return of its declared owned resources. Earlier failed actuals
remain retained. The game adaptation reuses the qualified native watch and
transport bodies, ASI and host; unchanged binaries and developer qualification
were not rebuilt or replayed.

**Bounded real-game result, 2026-10-25:** Crimson Desert `1.0.0.2976`, PID 40416,
executed the B80 private Cache/Router retirement route. The physical 7,616-byte
completed record is accepted with failure reason zero, all 16 phases, 64 step
events and 72 context events. Both native OS threads have matching process/thread
identities, successful work and independently observed OS retirement with exit
code zero. The represented stock-manager snapshot is identical before and after,
including its 6,816 primary and metadata entries; this is a bounded snapshot,
not a proof of general publication or reader safety.

The external collector and ACK publisher also exit normally with code zero.
The complete watch qualifies the physical result and returns its declared owned
resources without forced worker cleanup or unknown ownership. The ACK is observed
within the original ten-second launch deadline, and completion is within the
native and outer deadlines, without rebasing the clock. The watch then requests
the bounded game stop and proves target retirement; target exit code 1 is retained.
No visible gameplay or playable independent item was observed.

The original runner receipt remains `FAILED_OR_INCOMPLETE`: recovery refused to
remove additional FastLoad settings/logs. The temporary ASI, session and staged
stock generation are removed. Postflight confirms six installed loader/mod
companions unchanged, 39 complete file hashes unchanged (35 PAMT indexes and four
metadata files), 193 PAZ metadata fingerprints unchanged, and all 26 saves and
verified backup copies unchanged. PAZ payloads were not fully hashed. The user
explicitly chose to keep the current FastLoad runtime data, including later
runtime logs; original folder/startup-file absence is deliberately not restored.
That retention decision is recorded separately and does not rewrite the failed
runner receipt.

The confirming source baseline is `aab11130c90ac1e1180529c135dfaaf3ce4f92ae` plus
the separately frozen game adapter. The real-game receipt is
`retirement-game-actual-v5/actual-result.json`, SHA-256
`e20e0cca21b44860f8620a0436cc09fc51afcdff2464733e5556e20e5d820e41`;
its preservation assessment records the explicit runtime-data exception.
This closes the bounded game-experiment milestone. Coherent publication/readers,
actual resource consumption, independent-item registration and native save
lifecycle remain open. `native_admission=false`; all 45 original CDISO/CDRUN
acceptance lines remain unchanged and full feature completion remains unproved.

The separately qualified three-case owned crash lease remains retained,
including guardian death with an independently retained target handle and live
unassigned sentinel. The bounded game result above now exercises the composed
watch; general game Job compatibility, hard real-time Windows guarantees and
production admission remain unproved.

Production `native_admission=false` and all original acceptance conditions remain
unchanged.

A separately authored sword package passes full import,
four hand/sheath attachment checks and exact package readback. Its compiler image
contains 24 private resources with 29 shared outputs excluded and 12 resource
boundaries unresolved. Bindings remain proposals and the source's double-sided
material has no verified plain-PBR shader mapping. These results establish no
rendered appearance, native resource use, acquisition/equip or save behavior.
The user's subsequent test-install request is fulfilled by the existing composed
physical overlay as item 1,990,000 in group 0041, with a matching verified backup,
exact output readback and seven loader companions unchanged. A subsequent
supported update adds one sword to Tranan's compiled stock while retaining all
112 prior lines and the other 435 stores; all existing target files have
byte-verified pre-write backups, and independent actual review passes. The user
reports successful acquisition and supplies screenshots of the custom sword at
Tranan and visibly equipped in gameplay. Sheath duplication and incorrect held
orientation are accepted test limits; the user requests no cosmetic work.
Live Edit's longstanding Add timeout remains separate, and save/reload behavior
is unproved. The overlay intentionally changes
shared mount metadata after the historical capture and does not establish native
independent activation. Native name values/body offsets differ from the portable model's fixture fields,
and its clone-allocation ownership needs checked adapter boundaries. Resource
consumption, derived state, readers, cleanup, retirement and saved ownership
remain open. Join the separate resources and independently owned definitions in
one supported lifecycle. Metadata success, prepared archives and related Loadouts
observations remain separate evidence.

Sources: [resource-admission research and recorded receipt limits][virtual-loader]
and the [independent-content evidence boundary](https://github.com/Ratty123/CDMW-Full/blob/52cc7e8f60ee16930cc68b49b80ae89c368a66d0/native/cdmw_virtual_loader/research/runtime-registration.md#retained-evidence-and-unresolved-contracts).

### 13.4 Save lineage and migration

Save safety has more requirements than a verified backup. A backup establishes
which selected bytes were copied; it does not identify every package that
produced the save or prove that a later load is compatible.

The implemented receipt/experiment tools distinguish:

- the proposed profile and retained packages from observed runtime activation;
- reported successful, failed and unknown save attempts from actual file changes;
- unchanged, partially changed, missing and unreadable selected files;
- a complete observed selected set from proof that the set is a complete save slot;
- exact restoration from restoration of the wrong copy;
- local hashes and process observations from trusted producer/ancestry evidence.

A failed or unknown attempt may still change files. Conversely, a changed file
does not prove that the game committed a complete successful save. Copying
timestamps, retaining IDs or hashing a profile cannot fill in missing lineage.

**Open:** Trusted profile-origin evidence, a production save-commit verifier,
complete provider requirements and migration admission. CDMW does not provide a
general save editor or automatically make saves safe after removing dependencies.

Sources: [session receipt contract][session-receipts], [save-lineage policy tests][save-lineage-tests],
[save-attempt outcome tests][save-outcome-tests], [virtual save workflow][virtual-loader].

## 14. Rendering, performance and validation

### 14.1 Production and standalone boundaries

The production renderer identity at the baseline is `wgpu_d3d12_rust`, with
distinct preview and authoring backend contracts. The standalone Rust archive/
mesh reader and the CDMW-managed editor are different boundaries. Managed
authoring deliberately exchanges commands and validated resources with a Python
shadow MeshService; a standalone reader's missing feature is not automatically
the managed editor's missing feature, or vice versa.

Large geometry/textures travel as bounded file-backed resources with identity
checks. Finish publishes accepted shadow state as one reversible transaction
only after the owning source/revision conditions still hold. Preview appearance,
authoring state and final game output are independently reviewable.

Sources: [production identity][renderer-contract], [Rust parity contract][rust-parity],
[managed editor workflow][mesh-editor], [rendering ownership][rendering-notes].

### 14.2 What the performance work established

The recurring costs include archive discovery, repeated table/path decoding,
material/texture preparation, geometry transport and automatic background work.
The implemented responses include reusable source-bound indexes, bounded
parallel preparation, shared immutable texture data, content-aware encoding
caches, resident viewport sessions and promotion of requested foreground work.

Moving work off the UI thread is useful only if cancellation, stale-result
rejection and source witnessing survive. Reusing a cache is useful only if the
cache key includes the inputs that affect the result. A completed output must
not be deleted by late cancellation after its owner accepted it.

A 2026-10-31 pass on the installed game (2,095,396 archive entries, 8-core
desktop, NVMe, OS cache warm, process warm) confirmed four more cost classes,
each removed with output proven identical by hashes:

- **Full-entry materialization in scans.** Archive Browser queries built a
  complete, name-enriched entry for every row and re-parsed each pattern per
  row. Filtering on the index's own fields, resolving item names once per
  session and scanning in ordered parallel chunks took filters from about 2–10 s
  to 0.1–0.5 s and full sorts from about 9 s to 2.5 s, with identical entry-id
  order.
- **Per-byte Python loops over whole files.** The no-edit roundtrip compared
  original and rebuilt bytes one byte at a time, about 3 s on a 23 MiB PAC.
- **Locale-aware number formatting and container relocation in the native mesh
  core.** MSVC iostream doubles and `std::vector` regrowth that deep-copies
  JSON values (their `std::map` member has no `noexcept` move) dominated large
  OBJ/GLB exports; the remaining JSON-tree cost scales with payload size.
- **Per-file durable flushes.** Bulk export flushes every staged file to disk,
  about 2–4 ms each on NVMe even in parallel; this durability choice, not
  decoding, bounds a many-file export (11,090 files: 47 s flushed, about 2 s
  without). **Settings > Performance > Export safety** keeps it on by default and
  lets users trade it for speed; the written bytes are the same either way.

Performance claims need a defined endpoint: geometry-ready is not textured
viewport-ready; a warm helper is not process-cold startup; fewer repeated
hashes do not justify weaker source verification. Private-cache cold, process
cold, OS-cache state, first load and repeated load are different measurements.
No single historical benchmark is presented as current universal performance.

Sources: [preview preparation and lifetime contracts][rendering-notes],
[mesh session ownership][mesh-editor], [startup benchmark entry point][startup-benchmark],
[texture helper][texture-helper].

### 14.3 Choosing evidence that can falsify a claim

| Claim | Minimum useful evidence |
| --- | --- |
| A parser understands a record | Independently constrained boundaries/counts and representative malformed cases, not just readable strings |
| An unedited writer preserves an asset | Byte comparison against the source, with opaque fields retained |
| A reference rewrite is correct | Re-decoding, changed-reference inspection and unchanged unrelated bytes/dependencies |
| A shader parameter has a meaning | The actual consumer calculation and relevant source/permutation identity |
| A viewport change works | Executed renderer/readback or the affected visible interaction, according to the claim |
| An item is complete | All required tables, registries and resource dependencies, followed by scoped game acceptance |
| Physics matches the game | Compatible activation plus motion/collision comparison; a similar preview spring is insufficient |
| A save transition is safe | Proven producer/provider context, committed save outcome, load and required persistence evidence |

Source-string assertions are useful guards, but cannot be the sole proof of UI
wiring or native behaviour. An unchanged-byte round trip also cannot prove
unmodelled semantics merely because a raw-preserving writer copied them back.

## 15. Conclusions and unresolved work

### 15.1 Durable conclusions

1. **Resource identity is a graph.** Mesh names, item names and hashes are not
   interchangeable; mounted source, prefab, material and registry bindings matter.
2. **Preservation is a feature.** Unknown fields can be retained without claiming
   to understand them. Uncertainty must not be filled with convenient defaults.
3. **Support belongs to an operation.** Reading, fixed-size editing, restructuring,
   interchange export and game activation require different proof.
4. **The consumer decides semantics.** A field name, reflected enum or shared
   preview assumption is weaker evidence than the actual engine/shader path.
5. **Runtime ownership is essential.** A decoded resource or successful function
   return is incomplete without loading, activation, lifetime and cleanup.
6. **Compatibility includes persistence.** Stable item IDs and complete backups
   help, but cannot independently establish a save's origin or missing requirements.

### 15.2 Open research register

This is a research register, not a promised delivery schedule.

| Question | Established starting point | Evidence needed to close it |
| --- | --- | --- |
| Can every relevant prefab be structurally edited? | Header/type grammar and constrained heap/relocation rules | Resolve ambiguous groups/lengths without permissive fallback; independent edited-asset game checks |
| Do Live Link previews and the mapped transparency modes look right in game? | The `live_link_v1` contract and 155 shared verdict cases remain available offline. | Restore runtime integration and run a controlled in-game check with a compatible Crimson Live Edit build. |
| What do the high-volume string-only binaries contain? | `.pampg` (24,639) starts `PAM ` version 5 and names impostor `.pat` files; about half of 200 sampled also hold byte patterns shaped like 64-bit process addresses. `.binarygimmick` (15,713 interactive-object charts) repeats a 4-byte marker and keys its records by 32-bit hashes with no type table. `.pbd` (636 world-object rope and cloth files) starts `PBD ` and a version-like u32 (three values in 25 sampled files); the two files dumped continue with repeated 12-byte groups. `.imp` leaves ten floats unidentified | A record grammar checked against every file of each format, with any address-like or hashed fields explained |
| Can exact mesh authoring be broadened? | Operation/LOD-specific writer gates | Source-preserving layouts, lower-LOD correspondence and physics/skin retention for each new operation |
| Do imported authored-weight garments animate correctly in game? | New Item preserves compatible authored skin with explicit loss/transfer policies. The internal source/PAB-bound 93-to-95 extension passed complete Rosa primary output, materials and independently decoded four-LOD skin records. Current 1.0.0.2976 executable analysis confirms the counted reader, count-sized CPU remap, 1,024-entry/index bounds and remap-resource preparation. Sixty D3D12 captures compare four/six-weight LOD0 outputs with the original under seven controlled poses and three decoded PHW motion samples; six weights is closer, with localized reduction loss still present. | Final resource stride, matrix/upload/draw/shader and special-physics consumers; artist approval of the six-influence source; exact PABC/item/companion appearance, full playback, lower-LOD deformation and packaged/game animation comparisons |
| Does the game show a part added to a PAC? | Stated part count and record layout, shipped files with up to 69 parts, no maximum in the part loader; the writer keeps every existing record (5.1) | An edited armour with added parts in game: visible, animated with its cloth, and correct at every LOD and in every colour variant |
| Can skeletons be restructured? | Exact PAB layout and writer for all 269 files; appended child bones keep every existing index and hash | Game acceptance of an appended bone, a PAC weighted to it in game, and the engine meaning of the secondary parent and core-bone flag |
| Do generated hair and new cloth/collider profiles behave correctly in game? | Experimental authoring and bounded preview | Exact exported equipment, activation, movement/collision and reload comparisons |
| What is the remaining EyeCover overlap mechanism? | Inspected scene-buffer composition and overlap-related user observation | Active-frame resource/permutation capture and a verified fix or bounded workaround |
| Can effect previews reproduce runtime surfaces and final appearance? | Keyed reflection, selected lightning kernels, static-surface spawning, DXIL-aligned HDR/refraction/Fresnel/distortion/smoke passes, B-spline ribbons, GPU mesh particles, 3D DDS vector fields, baked spline tracks, sub-emitters and multi-light clustering across the 560-emitter corpus (10.4) | Animated character stream-out surfaces, exact seed/birth parity, remaining uber-shader permutations beyond `c424fdfd_ps`/`a9338bec_ps`, attachment lifetimes and live in-game visual comparison |
| Can full action charts, scenes and projectile tables be authored? | Charts read to the last byte from the loader's own member order, with constrained string and timing writes; clip retargets, speed windows and socket-event `begin` edits work in game; typed combat payload fields and array values edit in place, frame events and windows can be inserted, duplicated and deleted, and the branch graph (ownership, record kinds, windows, targets by hash) is decoded, all checked on the 558 shipped charts offline; scenes and projectile tables have metadata/references and selected consumer leads | Node and frame-event payload semantics (what typed values do, the opaque Projectile +296 and SoundEvent +228 slots, slot-addressed socket events), the meaning of branch condition values and of the skipped record kinds, branch insert, delete and duplicate (targets and sets resolve by hash among the charts loaded together, and 4,609 targets lie outside every root's include closure), and source-faithful writers for scenes and projectile tables |
| Do combat event, window, structural, branch-value and blend-space edits change a move in game as the offline checks predict? | Codecs, byte round trips on the 558 charts and 1,699 of 1,705 blend spaces, the branch graph, and headless interface checks in Motion & Combat; nothing beyond speed windows, the speed rate, clip retargets and socket-event `begin` has been played | A controlled in-game run per edit kind (a retimed attack window, a duplicated and a deleted event, a defence window, an edited blend value) on a chart the loadout really uses; the Player_PHW-as-Damiane mapping checked against a character table row |
| Can items be registered additively through a native API? | Rejected ordinary static-info shortcut and identified owners | Independent definition sets, real lookup/auxiliary registration, lifecycle and persistence |
| Can native resource loading be generalized safely? | Recorded asynchronous manager/provider route | Exact receiver/build provenance, texture binding, retirement, failure recovery and required socket consumers |
| Can arbitrary package domains compose? | Typed item, field, link and texture subsets | A complete adapter and real consumer for each new domain; explicit conflict semantics |
| Can save migration/removal be admitted generally? | Identity profiles, backups, receipts and experiment tools | Trusted origin, complete requirements, successful save commitment, controlled absent-provider/load evidence |
| What do the virtualized condition readers read, and do edited tables load in game? | 140 families decoded with zero misreads; one VM reader recovered by emulating the runtime dump; 13 rows depend on two condition readers that resist emulation | Defeating their anti-emulation checks or devirtualizing them, then corpus walks with zero misreads; in-game checks of edited fields |
| Do edited environment presets, a stored `00` `_check__` flag and swapped sky textures behave as inferred in game? | 32 presets read and edited byte-exactly, BGRA colour, a 9,306-operation presence-mask oracle | A controlled live check of an edited preset, an Override on a value whose check is stored, and a swapped climate texture; a normalised replacement-DDS export route |
| Does the game load loose stylesheets and edited layouts, and which copy and format wins? | 178 of 178 stylesheets lossless, 356 of 356 layouts byte-exact, two override dialects | Live checks of a stylesheet-only mod and a layout edit in the `_game` and `_component_game` copies, and of `.uibinary` against `.html` precedence |
| Do replaced voice lines, a mixer change and WwiseConsole Vorbis streams play in game as the offline checks predict? | `.pasound` v3 exact, name resolution, `<speaker>_<key>` linkage, bank and media round trips | Live playback checks per route; the meaning of the event flags and lists |
| Which remaining binary resources are encrypted or merely unmodelled? | Capability inventory and inspected container signatures | Algorithm/key evidence or a complete record grammar; readable metadata alone is insufficient |

### 15.3 Approaches not to repeat without new evidence

| Tempting shortcut | Why it did not establish the required result |
| --- | --- |
| Guess texture channels from the suffix alone | Material wrappers and shader families can assign different roles. |
| Treat all packed animation keys as 30 Hz | The validated packed skeletal clock differs from the root-motion clock. |
| Read palette slots as direct bone indices | Bone identity belongs to the mesh palette and resolved skeleton. |
| Hide unresolved particle geometry behind a visible marker | It conceals missing shape, density and shader behaviour. |
| Expand a prefab tail tolerance until more files pass | A broader acceptance verdict does not explain the residual bytes. |
| Read a shader/reflection name as proof of activation | The active consumer, resource and runtime owner remain unproven. |
| Treat a fixed-size HKX patch or copied collider as new physics | Structural data, bindings and simulation activation are separate. |
| Treat a second static-info header as an additive registry | The inspected owner replaces primary state and retains unresolved cache/lifetime behaviour. |
| Treat successful manager import as complete installation | Added table records or texture registrations can be lost downstream. |
| Ship a full copy of a shared XML descriptor to DMM | DMM merges copies by position; another mod's inserted rows moved the edits onto the wrong rows and crashed the game. Patch the rows instead. |
| Move a stowed weapon by renaming prefab sockets alone | The descriptor's `PartInOutSocket` row chooses the body socket. |
| Replace a draw or sheathe clip and keep its chart events | The swap happens at the event's clip time, so the weapon pops early or late. |
| Treat file changes as a successful save | Failed or unknown attempts can also modify selected files. |
| Treat a reporting version label as binary provenance | The executable, reporting binary, source and observation must be bound explicitly. |
| Read a branch record's +0x0C as a node index | Flag byte +0x1D decides whether it names a branch, a set of this chart or (with a hash at +0x00) a set in another chart; the finisher scan took it for a node. |
| Insert, delete or duplicate a branch because the byte ranges tile | Node and set ranges tile every shipped chart, but a branch's target and a shared set resolve by hash among the charts the game loads together, so one chart cannot show the edit safe. |
| Edit a shared frame event in place for one move | 816,918 instances share 71,553 events; the edit would change every user. Copy the event for the move first, or choose Apply to all on purpose. |
| Keep an event size table across a game update | The dlc_01 update grew GuideTargetIK from 24 to 28 bytes, and with the old size 149 of 558 charts stopped walking; re-run the all-chart walk after a patch. |
| Treat a zero-valued `.uibinary` reserved byte as a fixed scalar flag | Game `1.0.0.3999` (`2.07.00`) populated `N3840` `node.scripts` as `_Opt(_List(_COMP_SCRIPT_3840))` across 13 of 374 shipped layouts where pre-patch files held only `0x00`. |
| Inline every `call(21)` condition uniformly or skip `READERS[1107]`'s inner presence byte | On `1.0.0.3999`, `FactionManagementSpawnData` kept `_orderStartCondition` as `call(21)` while inlining `_condition`, and every present `optional(1107)` carries two `0x01` flags (`optional` + inner `presence`) before `READERS[1166]`. |
| Trust `dlc/*/meta/0.paver` alone for DLC archive build metadata | `dlc/dlc_01/meta/0.paver` ships a 28-byte `0.00.00` build tuple on `1.0.0.3999` while base `meta/0.paver` carries `2.07.00`; metadata readers must fall back to base `meta/0.paver`. |
| Derive legacy action-chart event-size tables from the newest table or ignore event size on shifted `Projectile` fields | `2.07` grew 5 event kinds by 8 B and shifted `Projectile` value fields from `+220`, requiring size-based dispatch (`308` B vs `316` B) and chaining `_FRAME_EVENT_SIZES_3732` from `_FRAME_EVENT_SIZES_3840` to keep `2.06` charts intact. |

## 16. Reproducing and extending the research

### 16.1 Public evidence and private inputs

The linked implementation, focused tests and schemas are the inspectable public
record. Game payloads, extracted archives, texture data, full disassemblies,
captures, saves and machine-local reports are not included. Some integration or
corpus tests require an authorised installation and skip without their inputs.
A skipped real-data check must not be reported as an asset-level pass.

The examples below identify small existing entry points. They are not a claim
that these tests were rerun while writing this document:

```powershell
.\.venv\Scripts\python.exe -m pytest `
    tests/test_paloc_format.py `
    --basetemp "$env:TEMP\cdmw-research-paloc"

.\.venv\Scripts\python.exe -m pytest `
    tests/test_paa_motion_encode.py `
    --basetemp "$env:TEMP\cdmw-research-paa"

.\.venv\Scripts\python.exe -m pytest `
    tests/test_prefab_binary.py `
    --basetemp "$env:TEMP\cdmw-research-prefab"

.\.venv\Scripts\python.exe -m pytest `
    tests/test_effect_binary.py `
    --basetemp "$env:TEMP\cdmw-research-effects"
```

Use the source revision being investigated and the affected owner's actual
tests. Native builds, offscreen GPU checks, packaging and visible/game tests
answer different questions and should be selected for the claim being made.
Do not modify a live game archive to investigate a read-only format question.

### 16.2 Recording a new finding

A useful research entry records:

- the question and practical consequence;
- source revision plus game/build and input identity when applicable;
- the reader/writer or consumer being examined;
- what was independently observed, what was inferred and what failed;
- the implementation and focused reproducer, where one exists;
- current supported operations and explicit refusal boundaries;
- the exact remaining evidence needed before strengthening the conclusion.

Keep old measurements labelled with their original scope. Replace superseded
conclusions explicitly rather than appending a contradictory success claim.
External observations remain attributed reports until reproduced; they must not
quietly become CDMW validation results.

### 16.3 Maintaining this public reference

This file is the public research overview. Owning code, schemas and focused
module documentation remain authoritative for exact operational contracts.
The [contribution policy](../CONTRIBUTING.md#research-and-documentation-maintenance)
owns the maintenance and archival workflow for every CDMW task.

Before handing off confirmed progress, update the affected finding, implementation
status, support/refusal boundary, evidence and open-question entry. Record a
corrected assumption, regression or unsuccessful route as such; progress does
not require a positive result. A proposed feature or repeated passing check is
not a newly confirmed capability.

Each changed conclusion needs an identifiable source or consumer, the relevant
check or observation, its confirming revision/build where applicable, and the
remaining limitation. Use the evidence levels in
[Section 1](#1-reading-the-status-and-evidence). A source test cannot close a
game-validation gap, and an external report cannot become a local observation
without reproduction.

Update the review date and evidence pins only for the material actually reviewed.
New findings may have a later confirming revision than the original baseline;
identify that revision with the finding rather than blindly repinning unrelated
sources. Preserve the original scope and date of older measurements. A formatting
or policy edit does not revalidate the research.

Replace superseded current conclusions instead of appending competing versions.
Keep useful failed approaches concise and dated. The format inventory below is
a catalogue snapshot: when support changes, reconcile the actual reader/writer,
capability manifest and affected inventory rows. Catalogue counts and heuristic
percentages must not become percentages of supported gameplay.

### 16.4 Keeping current knowledge separate from history

Current navigation points to the operational owner and this reference. A retired
implementation audit or completed plan belongs in the ignored local archive,
with its original scope, limitations and pending checks preserved. Archive only
after identifying a successor or confirmed completion/supersession; an old date
alone is insufficient. Do not mark open research done to make a folder look tidy.

The local archive uses `docs/archive/YYYY-MM-DD/` and one index recording original
paths, reasons, successors and content hashes. Archive banners distinguish old
readiness verdicts from current proof. Relative links and incoming navigation
must be repaired when a record moves; archived files are historical evidence,
not another active source of truth.

This research reference is explicitly admitted through the `docs/` ignore rule.
Existing tracked documents retain their status. Archives, plans, raw evidence
and working notes remain local. Public links must lead to tracked sources,
and maintenance must not widen the publication allowlist or force-add local
material. Before handoff, check changed claims, navigation, source/inventory
agreement and the staged publication scope.

## 17. Format inventory

The following tables reproduce the **154 registered extension labels** in the
capability manifest as reviewed on 31 October 2026 against game `1.0.0.3446`,
grouped by area. `PA` identifies Pearl Abyss formats,
`Middleware` licensed/third-party engine formats, and `Open` interchange or
standard formats; `Unknown` is an unclassified origin. These labels describe
the catalogue's resource role, not
every application workflow involving that extension.

Read levels: **Full**, **Partial**, **Surface** (metadata/strings only), **None**.
Write levels: **Full**, **Constrained**, **None**. A Full label remains subject
to the operation-specific restrictions described above. The catalogue is not
automatically upgraded by every newer typed-subset investigation: PABV, PABC,
PBD-related data and compiled shaders are examples where the relevant source
and the narrative explain more than one coarse extension label can express.

The outer archive-index PAMT, morph-target PAMT and archive-stored PAMT entry
are distinct roles. Non-shipped interchange entries can have application
import/export routes even when their archive-oriented label is None. No table
below establishes game acceptance of an edited asset.

The `.motionblending` row was raised on 25 November 2026 (game 2.05 + dlc_01), when
its typed in-place writer landed ([Section 7.3](#73-placement-sockets-and-action-routing)); the `.paac`
row keeps Partial and Constrained, with the typed fields and structural edits of the same
section behind it.

Source: [capability manifest](../schemas/archive_content_capabilities.v1.json).

### Textures and images (12 formats)

| Extension | Origin | Read | Write |
| --- | --- | --- | --- |
| `.bmp` | Open | Full | None |
| `.dds` | Open | Full | Full |
| `.gif` | Open | Full | None |
| `.hdr` | Open | Surface | None |
| `.jpeg` | Open | Full | None |
| `.jpg` | Open | Full | None |
| `.png` | Open | Full | Full |
| `.texture` | PA | None | None |
| `.tga` | Open | Full | None |
| `.tif` | Open | Full | None |
| `.tiff` | Open | Full | None |
| `.webp` | Open | Surface | None |

### Models, meshes and physics (19 formats)

| Extension | Origin | Read | Write |
| --- | --- | --- | --- |
| `.3ds` | Middleware | None | None |
| `.dae` | Open | Full | None |
| `.fbx` | Middleware | None | None |
| `.glb` | Open | Full | Full |
| `.gltf` | Open | Full | Full |
| `.hkt` | Middleware | Partial | Constrained |
| `.hkx` | Middleware | Partial | Constrained |
| `.mdl` | Unknown | None | None |
| `.mesh` | Unknown | None | None |
| `.meshinfo` | PA | Surface | None |
| `.model` | Unknown | None | None |
| `.obj` | Open | Full | Full |
| `.pab` | PA | Partial | None |
| `.pac` | PA | Full | Full |
| `.pam` | PA | Full | Full |
| `.pamlod` | PA | Full | Full |
| `.pat` | PA | Partial | None |
| `.patx` | PA | None | None |
| `.pcg` | PA | Full | None |

### Animation and scenes (14 formats)

| Extension | Origin | Read | Write |
| --- | --- | --- | --- |
| `.motionblending` | PA | Partial | Constrained |
| `.paa` | PA | Full | Full |
| `.paa_metabin` | PA | Surface | None |
| `.paac` | PA | Partial | Constrained |
| `.pae` | PA | Full | Constrained |
| `.paem` | PA | Full | Constrained |
| `.pai` | PA | None | None |
| `.papr` | PA | Full | Full |
| `.paschedule` | PA | Surface | None |
| `.paschedulepath` | PA | Surface | None |
| `.paseq` | PA | Surface | Constrained |
| `.paseqc` | PA | Surface | Constrained |
| `.pastage` | PA | Surface | Constrained |
| `.pma` | PA | Full | Full |

### Materials and metadata (74 formats)

| Extension | Origin | Read | Write |
| --- | --- | --- | --- |
| `.admeta` | PA | Full | None |
| `.app_xml` | PA | Full | Full |
| `.binarygimmick` | PA | Surface | None |
| `.binarygimmickcacheddata` | PA | Partial | None |
| `.binarygimmickframeevent` | PA | None | None |
| `.binarystring` | PA | None | None |
| `.contentgroupkeymap` | PA | Full | None |
| `.dat` | PA | None | None |
| `.ies` | Open | Full | None |
| `.imp` | PA | Partial | None |
| `.impostor` | PA | None | None |
| `.json` | Open | Full | Full |
| `.levelinfo` | PA | Surface | None |
| `.linkedsceneobject` | PA | None | None |
| `.material` | PA | Full | Full |
| `.mi` | PA | Full | Full |
| `.mtl` | Open | Full | Full |
| `.nav` | PA | Surface | None |
| `.overridedlevellistbinary` | PA | None | None |
| `.paacdesc` | PA | Full | None |
| `.paasmt` | PA | None | None |
| `.paatt` | PA | None | None |
| `.pabc` | PA | Surface | None |
| `.pabgb` | PA | Partial | Constrained |
| `.pabgh` | PA | Full | Constrained |
| `.pabv` | PA | Surface | None |
| `.pac_xml` | PA | Full | Full |
| `.paccd` | PA | Surface | None |
| `.paccd_xml` | PA | Full | Full |
| `.pacpmt` | PA | None | None |
| `.padxil` | Middleware | Partial | None |
| `.pagbg` | PA | Surface | None |
| `.palevel` | PA | Surface | None |
| `.pam_xml` | PA | Full | Full |
| `.pamhc` | PA | Surface | None |
| `.pami` | PA | Full | Full |
| `.pamlod_xml` | PA | Full | Full |
| `.pampg` | PA | Surface | None |
| `.pamu` | PA | Full | Full |
| `.pamt` | PA | None | None |
| `.pappt` | PA | Full | Constrained |
| `.paproj` | PA | None | None |
| `.paprojdesc` | PA | Full | Full |
| `.parg` | PA | Full | Constrained |
| `.pars` | Middleware | Full | None |
| `.pas` | PA | Full | Full |
| `.paschedulectx` | PA | None | None |
| `.paseqh` | PA | None | None |
| `.pasg` | PA | Full | Constrained |
| `.pashv` | PA | None | None |
| `.pasound` | PA | Full | None |
| `.pathc` | PA | Full | Constrained |
| `.pbd` | PA | None | None |
| `.prefab` | PA | Partial | Constrained |
| `.prefab_xml` | PA | Full | Full |
| `.prefabdata_xml` | PA | Full | Full |
| `.questgaugecount` | PA | None | None |
| `.road` | PA | Surface | None |
| `.roadidx` | PA | None | None |
| `.roadsector` | PA | Surface | None |
| `.save` | PA | Full | None |
| `.seqmt` | PA | Surface | None |
| `.shader` | PA | Full | Full |
| `.spline` | PA | Full | Full |
| `.spline2d` | PA | Full | Full |
| `.staticinfobody` | PA | Partial | Constrained |
| `.staticinfodummy` | PA | None | None |
| `.staticinfoheader` | PA | Full | Constrained |
| `.staticinfomisc` | PA | None | None |
| `.technique` | PA | Full | Full |
| `.vce_meta` | Unknown | None | None |
| `.xml` | Open | Full | Full |
| `.yaml` | Open | Full | Full |
| `.yml` | Open | Full | Full |

### Interface and text (18 formats)

| Extension | Origin | Read | Write |
| --- | --- | --- | --- |
| `.ani` | Open | Full | None |
| `.bak` | PA | Full | Full |
| `.cfg` | Open | Full | Full |
| `.css` | Open | Full | Full |
| `.csv` | Open | Full | Full |
| `.h` | Open | Full | Full |
| `.hpp` | Open | Full | Full |
| `.html` | Open | Full | Full |
| `.ini` | Open | Full | Full |
| `.log` | Open | Full | Full |
| `.lua` | Open | Full | Full |
| `.paloc` | PA | Full | Full |
| `.thtml` | Open | Full | Full |
| `.ttf` | Open | Full | None |
| `.txt` | Open | Full | Full |
| `.ui` | PA | None | None |
| `.uianiminit` | PA | Full | None |
| `.uibinary` | PA | Full | Constrained |

### Audio and video (18 formats)

| Extension | Origin | Read | Write |
| --- | --- | --- | --- |
| `.aac` | Open | Surface | None |
| `.avi` | Open | Surface | None |
| `.bk2` | Open | Surface | None |
| `.bnk` | Middleware | Partial | Constrained |
| `.flac` | Open | Surface | None |
| `.m4a` | Open | Surface | None |
| `.m4v` | Open | Surface | None |
| `.mov` | Open | Surface | None |
| `.mp3` | Open | Full | None |
| `.mp4` | Open | Full | None |
| `.mpeg` | Open | Surface | None |
| `.mpg` | Open | Surface | None |
| `.ogg` | Open | Full | None |
| `.wav` | Open | Full | Full |
| `.webm` | Open | Surface | None |
| `.wem` | Middleware | Partial | Constrained |
| `.wma` | Open | Surface | None |
| `.wmv` | Open | Surface | None |

[baseline]: https://github.com/Ratty123/CDMW-Full/commit/e22f3b1a5f5879b23c3b63a6482e95e7035d200d
[archive-format]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/archive_format.py
[archive-extraction]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/archive_extraction.py
[papgt]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/papgt_format.py
[item-family]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/item_model_family.py
[pappt]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/pappt_format.py
[archive-mutation]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/services/archive_mutation_service.py
[archive-patching]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/archive_patching.py
[independent-items]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/ui/new_item/INDEPENDENT_ITEMS.md
[pathc]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/pathc_format.py
[dds-limits]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/dds_resource_limits.py
[texture-helper]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/native/cd_texture_dx/README.md
[independent-textures]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/services/INDEPENDENT_TEXTURES.md
[texture-roles]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pac_xml_texture_semantics.py
[modding-notes]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/README.md
[texture-output]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/domain/textures/output.py
[renderer-contract]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/services/mesh_rust_contract.py
[rendering-notes]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/rendering/README.md
[shader-controls]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/ui/mesh_editor/SHADER_CONTROLS.md
[effect-preview]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/services/effect_preview_model.py
[eyecover]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/ui/mesh_editor/EYECOVER_OVERLAP.md
[new-item]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/ui/new_item/README.md
[equipment-visibility]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/equipment_visibility.py
[transparency-masks]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/services/transparency_masks.py
[mesh-parser]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/mesh_parser.py
[authoring-capability]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/domain/mesh/authoring_capability.py
[pac-builder]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/mesh_pac_builder.py
[pac-topology]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/mesh_pac_topology_builder.py
[pat]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/pat_decoder.py
[mesh-editor]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/ui/mesh_editor/README.md
[mesh-skinning]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/mesh_skinning.py
[skin-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_pac_skin_layout_regression.py
[skeleton-parser]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/skeleton_parser.py
[skeleton-variations]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/skeleton_variation_parser.py
[appearance]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/archive_mesh_appearance.py
[region-decompose]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/mesh_region_decompose.py
[hair-reference]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/docs/hair-authoring-feasibility.md
[pac-cloth]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pac_cloth.py
[cloth-runtime]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pac_cloth_runtime.py
[pbd-profile]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pbd_profile_edit.py
[jiggle-bones]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pac_jiggle_bones.py
[jiggle-runtime]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pac_jiggle_runtime.py
[shader-study]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/pac_shader_consumer_study.py
[jiggle-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_pac_jiggle_bones.py
[pabv]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pabv_parser.py
[weapon-collision]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/modding/pac_weapon_collisions.py
[hkx]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/native/cd_hkx/README.md
[hkx-gate]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/archive_hkx_edit_gate.py
[paa-reader]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/paa_motion/format.py
[paa-timing]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/paa_motion/timing.py
[paa-writer]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/paa_motion/encode.py
[paa-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_paa_motion_encode.py
[placement]: https://github.com/Ratty123/CDMW-Full/tree/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/placement_studio
[placement-playback]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/placement_studio/playback.py
[capabilities]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/schemas/archive_content_capabilities.v1.json
[papr]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/papr_format.py
[papr-block]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/papr_block.py
[posemodifier]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/posemodifier_xml.py
[rig-behaviour]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/placement_studio/rig_behaviour.py
[papr-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_papr_format.py
[prefab-reader]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/prefab_binary.py
[prefab-writer]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/prefab_binary_edit.py
[prefab-tail]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/prefab_blob_tail.py
[prefab-collections]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/prefab_array_edit.py
[prefab-json]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/prefab_json.py
[prefab-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_prefab_binary.py
[structured-tables]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/structured_binary_editor.py
[iteminfo]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/iteminfo_row.py
[stringinfo]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/stringinfo_table.py
[storeinfo]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/storeinfo_table.py
[itemgroup]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/itemgroupinfo_table.py
[multichange]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/multichangeinfo_table.py
[core-notes]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/README.md
[icon-registry]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/item_icon_registry.py
[paloc]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/paloc_format.py
[paloc-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_paloc_format.py
[paloc-container-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_paloc_container.py
[translation-studio]: https://github.com/Ratty123/CDMW-Full/tree/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/translation_studio
[effect-binary]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/effect_binary.py
[effect-edit]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/effect_edit.py
[effect-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_effect_binary.py
[effect-graft]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/prefab_component_graft.py
[services-notes]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/services/README.md
[rust-runtime]: https://github.com/Ratty123/CDMW-Full/tree/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/rust_mesh_lab
[archive-audio]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/archive_audio.py
[semantic-export]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/core/SEMANTIC_EXPORT.md
[virtual-loader]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/ui/new_item/VIRTUAL_LOADER.md
[session-receipts]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/cdmw/services/VIRTUAL_SESSION_RECEIPTS.md
[save-lineage-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_virtual_save_lineage.py
[save-outcome-tests]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tests/test_virtual_save_attempt_outcomes.py
[rust-parity]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/rust_mesh_lab/PARITY.md
[startup-benchmark]: https://github.com/Ratty123/CDMW-Full/blob/e22f3b1a5f5879b23c3b63a6482e95e7035d200d/tools/benchmark_app_startup.py
