"""Patch-day guards for the game formats no other `real_game` test reads.

The 1.0.0.3732 patch added two ItemInfo fields and Create New Item stopped. Other
readers fail the same quiet way: a mesh, texture, physics or sound reader starts
refusing files, and every owned-fixture test still passes. Each test here runs the
app's own reader over the installed game, so a layout change fails here on patch day.
`tools/patch_day_check.py` runs these with the rest of the `real_game` sweep and maps
every result to an area of the local patch register (`docs/patch-regressions.md`).

Rules every test follows:

- Read-only. Archive entries and the loose `meta/` files are read; nothing is written
  and the game is not launched (`tests/conftest.py` fences the game folder).
- A missing file or an empty sample is a failure, never a skip: a guard that stops
  finding its input has stopped guarding.
- Samples are deterministic (a fixed stride over the sorted paths, plus named
  sentinels), so two runs on one build read the same files and a new failure is the
  build's, not the sample's.
- Floors are invariants with a margin (every file read, byte-identical rebuilds, a
  refusal share), set from the 1.0.0.3732 figures noted beside each test. Raise a
  floor only after reading the new refusals.
- Each check was shown to refuse damaged copies (truncated, or four bytes inserted
  mid-file) of shipped files, except where its docstring says it is weaker
  (`.work/research/2026-11-19-patch-day-coverage/stronger_checks.py` in the main checkout).
- The stride sample rarely lands on files a patch adds; the inventory diff in
  `tools/patch_day_check.py` is what notices those.
"""

from __future__ import annotations

import collections
import os
import re
from pathlib import Path

import pytest

from tests.test_patch_rename_guards import _Game

pytestmark = pytest.mark.real_game


@pytest.fixture(scope="module")
def root() -> Path:
    from tools.placement_studio import corpus

    path = Path(os.environ.get("CDMW_GAME_ROOT") or corpus.game_root())
    if not path.is_dir():
        pytest.skip("needs the installed game")
    return path


@pytest.fixture(scope="module")
def game(root) -> _Game:
    return _Game(root)


@pytest.fixture(scope="module")
def by_extension(game) -> dict[str, list]:
    """Entries per extension, one per normalized path, sorted by path."""

    from tools.placement_studio import corpus

    grouped: dict[str, list] = collections.defaultdict(list)
    for path, entry in sorted(game.by_path.items()):
        grouped[os.path.splitext(path)[1]].append(entry)
    return grouped


def sample(by_extension, extension: str, count: int, sentinels: tuple[str, ...] = ()) -> list:
    """`count` entries at a fixed stride over the sorted paths, plus the named sentinels."""

    entries = by_extension.get(extension, [])
    assert entries, f"the installed game ships no {extension} entries"
    stride = max(1, len(entries) // count)
    chosen = entries[::stride][:count]
    by_path = {_norm(e.path): e for e in entries}
    for path in sentinels:
        assert path in by_path, f"the installed game no longer ships {path}"
        if by_path[path] not in chosen:
            chosen.append(by_path[path])
    return chosen


def _norm(path: str) -> str:
    return str(path or "").replace("\\", "/").strip("/").lower()


def _refusals(game, entries, check) -> tuple[int, list[tuple[str, str]]]:
    """Run `check(data, path)` on each entry; return (checked, [(path, reason)] refusals)."""

    refused = []
    for entry in entries:
        path = _norm(entry.path)
        try:
            reason = check(game.read_entry(entry), path)
        except Exception as error:  # a reader that raises is a refusal, with its message
            reason = f"{type(error).__name__}: {error}"
        if reason:
            refused.append((path, str(reason)[:200]))
    return len(entries), refused


def _assert_share(name: str, checked: int, refused: list, *, at_most: float) -> None:
    share = len(refused) / checked if checked else 1.0
    reasons = collections.Counter(reason.split(":")[0][:80] for _path, reason in refused)
    print(f"{name}: {checked - len(refused)}/{checked} read; refusals {dict(reasons.most_common(5))}")
    assert checked, f"{name}: nothing was checked"
    assert share <= at_most, (f"{name}: {len(refused)} of {checked} refused (allowed {at_most:.0%}); "
                              f"first: {refused[:5]}")


# --------------------------------------------------------------------------- archives


def test_every_package_table_parses(root):
    """Every `.pamt` under the game parses; the browser would otherwise drop a whole package quietly.

    `corpus._iter_archive_entries` and the browser skip a table that will not parse, so a new
    index layout ([P-01]) shows up only as missing files. 1.0.0.3732: 73 tables, 9 of them
    empty DLC placeholders with no archive.
    """

    from cdmw.core.archive_format import discover_pamt_files, parse_archive_pamt

    tables = list(discover_pamt_files(root))
    assert len(tables) >= 30, len(tables)
    failed, empty = [], []
    for pamt in tables:
        try:
            entries = parse_archive_pamt(pamt)
        except Exception as error:
            failed.append((str(pamt), f"{type(error).__name__}: {error}"))
            continue
        # A DLC folder may hold a 33-byte table and no archive; an empty table beside archives is a break.
        if not entries and any(pamt.parent.glob("*.paz")):
            empty.append(str(pamt))
    assert not failed, failed[:5]
    assert not empty, empty[:5]


@pytest.mark.parametrize("relative", ["meta/0.paver", "dlc/dlc_01/meta/0.paver"])
def test_paver_reads_a_version_label(root, relative):
    """PAVER gives Mod Management its game version label ([P-04], [P-30]).

    1.0.0.3732: both read `2.05.00` from 28 bytes (DLC records before the build bytes).
    """

    from cdmw.core.mod_compatibility import decode_paver_build

    raw = (root / relative).read_bytes()
    label = decode_paver_build(raw)
    print(relative, len(raw), label)
    assert re.fullmatch(r"\d+\.\d{2}\.\d{2}", label), (relative, len(raw), label, raw.hex())
    if relative == "meta/0.paver":
        assert label != "0.00.00", (relative, raw.hex())


@pytest.mark.parametrize("relative", ["meta/0.papgt", "dlc/dlc_01/meta/0.papgt"])
def test_papgt_lists_every_shipped_package(root, relative):
    """The mount list still reads, in the compact layout, and lists the shipped package folders ([P-06]).

    CDMW refuses to rewrite a compact list; a new layout must be looked at before that refusal
    is trusted again. 1.0.0.3732: 735 bytes each.
    """

    from cdmw.core.papgt_format import is_compact_papgt, read_papgt_directories

    raw = (root / relative).read_bytes()
    assert is_compact_papgt(raw), (relative, len(raw), raw[:16].hex())
    directories = read_papgt_directories(raw)
    names = {d.name.strip("/").lower() for d in directories}
    print(relative, len(raw), len(directories))
    assert len(directories) >= 30, (relative, len(directories))
    base = root if relative.startswith("meta/") else root / "dlc" / "dlc_01"
    shipped = {p.name.lower() for p in base.iterdir() if p.is_dir() and (p / "0.pamt").is_file()}
    missing = sorted(shipped - names)
    assert not missing, (relative, missing[:10])


@pytest.mark.parametrize("relative", ["meta/0.pathc", "dlc/dlc_01/meta/0.pathc"])
def test_texture_registry_parses_and_rebuilds(root, relative):
    """Both texture registries parse and rebuild byte for byte ([P-20]).

    Texture replacement and generated icons register DDS files here. The DLC registry had
    never been parsed by a test. 1.0.0.3732: base 7,581,189 bytes, DLC 1,886,183 bytes.
    """

    from cdmw.core.pathc_format import encode_pathc, parse_pathc

    raw = (root / relative).read_bytes()
    table = parse_pathc(raw)
    count = len(table.entries)
    print(relative, len(raw), count)
    assert count >= 1000, (relative, count)
    assert encode_pathc(table) == raw, f"{relative} no longer rebuilds byte for byte"


# --------------------------------------------------------------------------- textures


def test_dds_headers_inspect(game, by_extension):
    """The DDS header reader understands shipped textures (texture editor, previews, replacement)."""

    from cdmw.core.dds_native import inspect_dds_native
    from cdmw.core.pathc_format import validate_dds_payload

    def check(data, _path):
        info = inspect_dds_native(data, payload_size=len(data))
        if not (info.width and info.height) or info.reason:
            return f"refused: {info.reason or info.format_name}"
        validate_dds_payload(data)  # the header explains every byte (a damaged copy fails here)
        return ""

    checked, refused = _refusals(game, sample(by_extension, ".dds", 400), check)
    _assert_share("dds", checked, refused, at_most=0.02)


# --------------------------------------------------------------------------- meshes and skeletons


def test_character_meshes_parse(game, by_extension):
    """The Python mesh parser reads shipped `.pac` meshes completely (Mesh Editor, Refit, replacement).

    Uses the PAC corpus harness's own report, so `unsupported_or_incomplete` (a submesh whose
    counts disagree with its buffers) counts as a refusal. 1.0.0.3732: 120 of 120.
    """

    from tools.pac_parser_corpus_harness import _entry_report

    refused = []
    entries = sample(by_extension, ".pac", 120)
    for entry in entries:
        report = _entry_report(entry)
        if report["status"] != "ok":
            detail = report.get("error") or [i.get("code") for i in report.get("issues", [])][:3]
            refused.append((report["path"], f"{report['status']}: {detail}"))
    _assert_share(".pac", len(entries), refused, at_most=0.03)


@pytest.mark.parametrize("extension", [".pam", ".pamlod"])
def test_static_meshes_parse(game, by_extension, extension):
    """Static and LOD meshes parse to geometry (previews, static replacement, Format Explorer).

    The PAC harness's source-map checks do not apply to these, so the guard is only that the
    parser returns vertices. It is weak: a copy with four bytes inserted mid-file still
    parses, so this catches a header or section-table change, not a vertex layout drift.
    All-zero proxy PAMs exist ([P-05]), hence the margin.
    """

    from cdmw.modding.mesh_parser import parse_mesh

    def check(data, path):
        mesh = parse_mesh(data, path)
        return "" if mesh.total_vertices > 0 and mesh.submeshes else "no geometry"

    checked, refused = _refusals(game, sample(by_extension, extension, 100), check)
    _assert_share(extension, checked, refused, at_most=0.05)


def test_skeletons_read_and_rebuild(game, by_extension):
    """Every shipped `.pab` reads with the strict reader and rebuilds byte for byte.

    Skeletons drive skinning, Refit, Placement Studio and animation export. 1.0.0.3732: 269 files.
    """

    import scripts.pab_corpus_check as pab_check

    def check(data, path):
        row = pab_check.check(data, path)
        problems = [k for k in ("round_trip", "hashes_match", "append_rereads") if row.get(k) is False]
        return row.get("error") or ",".join(problems)

    entries = by_extension.get(".pab", [])
    assert len(entries) >= 200, len(entries)
    checked, refused = _refusals(game, entries, check)
    _assert_share("pab", checked, refused, at_most=0.0)


# --------------------------------------------------------------------------- physics


def test_hkx_tagfiles_round_trip(game, by_extension):
    """The HKX tagfile codec parses, rebuilds and relocates shipped physics files exactly."""

    from tools.hkx_tagfile_corpus_harness import check_hkx_bytes

    def check(data, _path):
        row = check_hkx_bytes(data)
        if row["status"] == "exact":
            return ""
        return f"{row['status']}: {row.get('code', '')}"

    checked, refused = _refusals(game, sample(by_extension, ".hkx", 80), check)
    _assert_share("hkx", checked, refused, at_most=0.10)


# --------------------------------------------------------------------------- materials, appearance, prefabs


def test_pac_xml_sidecars_parse(game, by_extension):
    """Material sidecars (`.pac_xml`) parse into texture references (material editor, texture lookup)."""

    from cdmw.core.pac_xml_references import parse_pac_xml_references

    def check(data, _path):
        refs = parse_pac_xml_references(data)
        return "" if refs is not None else "no result"

    checked, refused = _refusals(game, sample(by_extension, ".pac_xml", 300), check)
    _assert_share("pac_xml", checked, refused, at_most=0.02)


def test_appearance_xml_lists_prefabs(game, by_extension):
    """Character appearance files (`.app_xml`) still name their prefabs (appearance composite, NPC armour)."""

    from cdmw.core.appearance_composite import _parse_appearance_prefabs

    def check(data, _path):
        nodes = _parse_appearance_prefabs(data.decode("utf-8-sig", errors="replace"))
        return "" if nodes else "no prefab nodes"

    checked, refused = _refusals(game, sample(by_extension, ".app_xml", 200), check)
    _assert_share("app_xml", checked, refused, at_most=0.10)


def test_prefabs_decode(game, by_extension):
    """The prefab reader decodes shipped prefabs (New Item, Placement, sockets, part roles) ([P-21])."""

    from cdmw.core.prefab_binary import decode_prefab_binary, walk_is_determined

    def check(data, _path):
        decode_prefab_binary(data)
        # A completed decode alone proved little in P-21; the walk must also be determined.
        return "" if walk_is_determined(data) else "walk not determined"

    sentinels = ("character/bin__/prefab/1_pc/1_phm/weapon/cd_phm_00_sword_0001.prefab",)
    sentinels = tuple(s for s in sentinels if s in game.by_path)
    checked, refused = _refusals(game, sample(by_extension, ".prefab", 300, sentinels), check)
    _assert_share("prefab", checked, refused, at_most=0.02)


# --------------------------------------------------------------------------- effects and sound


@pytest.mark.parametrize("extension", [".pae", ".paem"])
def test_effects_decode(game, by_extension, extension):
    """Effect and emitter binaries decode, including inherited-lookup-table sentinels (effect catalogue) ([P-28])."""

    from cdmw.core.effect_binary import decode_effect_binary
    from cdmw.core.effect_writer import serialize_effect

    def check(data, _path):
        return "" if serialize_effect(data, decode_effect_binary(data)) == data else "does not rebuild byte for byte"

    sentinels: tuple[str, ...] = ()
    if extension == ".pae":
        wanted_names = (
            "cdfx_tongbei_exp_f__cast_01_enhanced.pae",
            "cdfx_tongbei_exp_f__shock_05_enhanced.pae",
            "fx_armorgoblin_sphere_ring_distortion_exp.pae",
            "fx_break_item_a_break2_onlymesh.pae",
            "fx_bugs_gimmick_a__eupatorus_beetle1.pae",
        )
        all_pae = [_norm(e.path) for e in by_extension.get(".pae", ())]
        found_sentinels: list[str] = []
        for target_name in wanted_names:
            match = next((p for p in all_pae if p.endswith("/" + target_name) or p == target_name), "")
            assert match, f"missing P-28 sentinel {target_name}"
            found_sentinels.append(match)
        sentinels = tuple(found_sentinels)

    checked, refused = _refusals(game, sample(by_extension, extension, 150, sentinels), check)
    _assert_share(extension, checked, refused, at_most=0.02)


def test_sound_banks_read(game, by_extension):
    """Wwise banks read their chunks and object graph (sound preview and bank editing)."""

    from cdmw.core.archive_wwise_bank import is_sound_bank, read_bank_chunks
    from cdmw.core.archive_wwise_hirc import read_hirc_graph

    def check(data, _path):
        if not is_sound_bank(data):
            return "not a bank"
        chunks, _ = read_bank_chunks(data)
        if not chunks:
            return "no chunks"
        if chunks[-1].offset + chunks[-1].size != len(data):
            return "chunks do not end the file"
        if any(c.identifier == "HIRC" for c in chunks):
            read_hirc_graph(data)
        return ""

    checked, refused = _refusals(game, sample(by_extension, ".bnk", 80), check)
    _assert_share("bnk", checked, refused, at_most=0.02)


# --------------------------------------------------------------------------- text


def test_every_shipped_text_language_is_known(game):
    """Each language the game ships text for is one New Item patches and names ([P-33]).

    1.0.0.3663 added Arabic: Create New Item has to patch every language's `item.paloc`, and
    the identity panel needs a name for each. A 16th language should fail here, not ship
    unpatched. 1.0.0.3732: 15 folders under `gamedata/stringtable/binary__/`.
    """

    from cdmw.domain.new_item.rules import LOCALIZATION_LANGUAGES
    from cdmw.ui.new_item.panels_identity import LANGUAGE_LABELS

    prefix = "gamedata/stringtable/binary__/"
    shipped = {path[len(prefix):].split("/", 1)[0] for path in game.by_path
               if path.startswith(prefix) and path.endswith("/item.paloc")}
    # `rus` was intentionally removed from LOCALIZATION_LANGUAGES in a46d3b27b.
    supported = shipped - {"rus"}
    print("languages", sorted(shipped))
    assert len(supported) >= 14, sorted(shipped)
    assert supported == set(LOCALIZATION_LANGUAGES), (sorted(supported - set(LOCALIZATION_LANGUAGES)),
                                                      sorted(set(LOCALIZATION_LANGUAGES) - supported))
    assert not supported - set(LANGUAGE_LABELS), sorted(supported - set(LANGUAGE_LABELS))


# --------------------------------------------------------------------------- gameplay tables, one node per table


def _decoded_tables() -> list[str]:
    from cdmw.core.static_table_records import DECODED_TABLES

    return sorted(DECODED_TABLES)


#: Tables the schema still knows that the game no longer ships, with the build that retired them.
RETIRED_TABLES = {
    "detectdetailinfo": "folded into DetectInfo._detectDetailData after 1.0.0.3576 (not shipped on 1.0.0.3663)",
    "frameeventattrgroupinfo": "retired after 1.0.0.3732 (not shipped on 1.0.0.3840)",
}


@pytest.fixture(scope="module")
def static_pairs(game) -> dict[str, dict[str, bytes]]:
    root = "gamedata/binarystaticinfo__/bin/"
    pairs: dict[str, dict[str, bytes]] = {}
    for path, entry in game.by_path.items():
        if path.startswith(root) and path.endswith((".staticinfoheader", ".staticinfobody")):
            stem, _, ext = path[len(root):].rpartition(".")
            pairs.setdefault(stem, {})[ext] = game.read_entry(entry)
    assert len(pairs) >= 200, len(pairs)
    return pairs


#: Tables whose shipped rows use a deliberately unqualified variant (a ConditionData type with
#: no proven payload), with the most such rows a layer may have: 1.0.0.3840 figures.
CLOSED_REFUSALS = {"conditioninfo": 2, "failmessageinfo": 1, "interactioninfo": 11}


@pytest.mark.parametrize("table", _decoded_tables())
def test_static_table_decodes(static_pairs, table):
    """Each gameplay table the app has a schema for decodes, base and DLC layer ([P-08], [P-31], [P-35]).

    `test_static_table_records.py` stops at the first table with an open refusal, so one known
    break hid every later one. Here each table is its own result, and the patch-day baseline
    lists the tables already known to refuse rows. 1.0.0.3732: 309,966 of 309,979 rows decode
    (`compact_static.TABLE_GENERATIONS` holds the eight 1.0.0.3732 layouts); the other 13 are
    the closed refusals of `CLOSED_REFUSALS`. Every other table must decode every row.
    """

    from cdmw.core.static_table_records import LEGACY_TABLE_STEMS, decode_static_table

    if table in RETIRED_TABLES:
        assert table not in static_pairs, f"{table} ships again; drop it from RETIRED_TABLES"
        return
    stems = [s for s in static_pairs if LEGACY_TABLE_STEMS.get(s.split(".", 1)[0], s.split(".", 1)[0]) == table]
    assert stems, f"the game no longer ships {table} under its name or a legacy name ([P-09])"
    closed = ("This compact static variant has not been qualified.", "Unsupported compact static discriminant.")
    for stem in sorted(stems):
        pair = static_pairs[stem]
        if not pair.get("staticinfobody"):
            continue
        result = decode_static_table(table, pair["staticinfoheader"], pair["staticinfobody"])
        open_refusals = collections.Counter(reason for _key, reason in result.refused if reason not in closed)
        print(f"{stem}: {len(result.records)} decoded, {len(result.refused)} refused")
        assert not open_refusals, (stem, len(result.records), dict(open_refusals.most_common(3)))
        assert len(result.refused) <= CLOSED_REFUSALS.get(table, 0), (stem, len(result.records), result.refused[:3])


def test_nested_local_string_keys(static_pairs):
    """2.07.02 inventory moves and faction operations refer to LocalStringInfo rows (P-53, P-54)."""
    from cdmw.core.compact_static import read_compact_layout
    from cdmw.core.static_table_records import apply_field_edits
    from cdmw.core.structured_binary_editor import parse_pabgh_table

    def layer(stem):
        pair = static_pairs[stem]
        header, body = pair["staticinfoheader"], pair["staticinfobody"]
        return header, body, parse_pabgh_table(header, payload=body)

    strings = set()
    for suffix in ("", ".dlc_01"):
        _, body, table = layer("localstringinfo" + suffix)
        strings.update(row.row_id for row, _, _ in table.row_spans(len(body)))

    for kind, owner, names in (
        ("inventory", "InventoryMoveData", {"_keyGuideText", "_moveAllkeyGuideText", "_modalText", "_conditionFailText"}),
        ("factionnode", "FactionScheduleInfo", {"_operationName"}),
    ):
        resolved = set()
        for suffix in ("", ".dlc_01"):
            header, body, table = layer(kind + suffix)
            bag_limit = None
            for row, start, end in table.row_spans(len(body)):
                raw = body[start:end]
                layout = read_compact_layout(raw, kind, key_layout=table.key_layout)
                if kind == "inventory" and row.row_id == 2:
                    bag_limit = layout.integer("_maxSlotCount", width=2)
                for member in layout.members:
                    if member.owner != owner or member.name not in names:
                        continue
                    span = member.span
                    assert span.size == 4, (kind, suffix, row.row_id, member.name)
                    key = int.from_bytes(raw[span.start:span.end], "little")
                    if key:
                        assert key in strings, (kind, suffix, row.row_id, member.name, key)
                        resolved.add(member.name)

            if kind == "inventory":
                slot = (2, "_maxSlotCount")  # Character bag, present in both layers.
                assert bag_limit is not None
                edit = apply_field_edits(kind, header, body, {slot: bag_limit + 1})
                assert edit.body != body
                assert apply_field_edits(kind, header, edit.body, {slot: bag_limit}).body == body
        assert resolved == names


def test_equipment_visibility_descriptors_parse(game):
    """Both shipped equipment visibility XML descriptors parse and preserve </> closers."""

    from cdmw.core.equipment_visibility import (
        POSTFIX_PATH,
        SHRINK_PATH,
        clone_postfix_rules,
        matching_postfixes,
        shrink_rule_names,
    )

    assert SHRINK_PATH in game.by_path, f"missing {SHRINK_PATH}"
    assert POSTFIX_PATH in game.by_path, f"missing {POSTFIX_PATH}"
    shrink_names = shrink_rule_names(game.read_entry(game.by_path[SHRINK_PATH]))
    assert len(shrink_names) >= 5, shrink_names

    postfix_raw = game.read_entry(game.by_path[POSTFIX_PATH])
    assert matching_postfixes(postfix_raw, "cd_phm_00_helm_0001_D")
    cloned = clone_postfix_rules(postfix_raw, ())
    assert cloned == postfix_raw


def test_static_table_index_zero_rows_decode_with_layout(game):
    """Index-0 rows in 1.0.0.3840 tables decode cleanly with the table key layout."""

    from cdmw.core.item_layout import item_use_prefix
    from cdmw.core.itemgroupinfo_table import encode_item_group_row, parse_item_group_row
    from cdmw.core.structured_binary_editor import parse_pabgh_table

    root = "gamedata/binarystaticinfo__/bin/"
    for stem in ("itemgroupinfo", "itemgroupinfo.dlc_01"):
        body_entry = game.by_path.get(root + stem + ".staticinfobody")
        head_entry = game.by_path.get(root + stem + ".staticinfoheader")
        assert body_entry and head_entry, stem
        body, head = game.read_entry(body_entry), game.read_entry(head_entry)
        table = parse_pabgh_table(head, payload=body)
        row, start, end = table.row_spans(len(body))[0]
        raw = body[start:end]
        parsed = parse_item_group_row(raw, key=row.row_id, name=row.string_key, key_layout=table.key_layout)
        assert encode_item_group_row(parsed) == raw

    item_body = game.read_entry(game.by_path[root + "iteminfo.staticinfobody"])
    item_head = game.read_entry(game.by_path[root + "iteminfo.staticinfoheader"])
    item_table = parse_pabgh_table(item_head, payload=item_body)
    row, start, end = item_table.row_spans(len(item_body))[0]
    assert item_use_prefix(item_body[start:end], key_layout=item_table.key_layout)


def test_store_stock_value_round_trips_on_base_and_dlc_3840(game):
    """Shipped 1.0.0.3840 StoreInfo stock entries (including ConditionOptionData) round-trip through DMM V3."""

    from cdmw.core.dmm_item_fields import stock_bytes, stock_value
    from cdmw.core.storeinfo_table import encode_stock_entry, parse_store_table

    root = "gamedata/binarystaticinfo__/bin/"
    checked = 0
    with_option = 0
    for stem in ("storeinfo", "storeinfo.dlc_01"):
        body = game.read_entry(game.by_path[root + stem + ".staticinfobody"])
        head = game.read_entry(game.by_path[root + stem + ".staticinfoheader"])
        rows = parse_store_table(body, head, layout="current")
        for store in rows:
            is_camp = store.name == "Store_Camp_Equipment"
            for entry in store.entries:
                if not entry.item_key or (not is_camp and checked >= 40 and with_option and entry.option_block is None):
                    continue
                raw = encode_stock_entry(entry)
                decoded = stock_value(raw, key_layout=entry.key_layout)
                assert stock_bytes(decoded) == raw
                checked += 1
                if entry.option_block is not None:
                    with_option += 1
    assert checked >= 20 and with_option >= 1, (checked, with_option)


def test_cross_layer_static_info_indices_sit_past_dlc(game):
    """1.0.0.3840 `.dlc_01` tables hold higher `_staticInfoIndex` values than base tables alone."""

    from cdmw.core.structured_binary_editor import next_static_info_index

    root = "gamedata/binarystaticinfo__/bin/"
    for stem in ("iteminfo", "gimmickinfo", "housingobjectinfo", "stringinfo"):
        base_pair = (
            game.read_entry(game.by_path[root + stem + ".staticinfobody"]),
            game.read_entry(game.by_path[root + stem + ".staticinfoheader"]),
        )
        dlc_pair = (
            game.read_entry(game.by_path[root + stem + ".dlc_01.staticinfobody"]),
            game.read_entry(game.by_path[root + stem + ".dlc_01.staticinfoheader"]),
        )
        base_next = next_static_info_index(*([base_pair]))
        combined_next = next_static_info_index(base_pair, dlc_pair)
        assert combined_next > base_next, (stem, base_next, combined_next)


def test_dlc_overlay_coexistence_and_no_silent_collisions(root, game):
    """Base and dlc_01 archive layers coexist cleanly with both layers represented ([P-07])."""

    dlc_root = root / "dlc" / "dlc_01"
    assert dlc_root.is_dir(), f"missing DLC layer {dlc_root}"
    dlc_entries = [p for p in game.by_path if ".dlc_01" in p]
    assert len(dlc_entries) >= 10, f"expected >= 10 .dlc_01 overlay entries, got {len(dlc_entries)}"
    for base_path, dlc_path in (
        ("character/bin__/partprefabtable.pappt", "character/bin__/partprefabtable_dlc_01.pappt"),
        ("gamedata/binarystaticinfo__/bin/iteminfo.staticinfobody", "gamedata/binarystaticinfo__/bin/iteminfo.dlc_01.staticinfobody"),
        ("gamedata/binarystaticinfo__/bin/stringinfo.staticinfobody", "gamedata/binarystaticinfo__/bin/stringinfo.dlc_01.staticinfobody"),
    ):
        assert base_path in game.by_path, f"missing base file {base_path}"
        assert dlc_path in game.by_path, f"missing DLC overlay file {dlc_path}"


def test_iteminfo_docking_switch_unset_sentinel_and_behavior_fields(game):
    """Behavior fields and docking_switch UNSET_TEXTURE_KEY sentinel decode cleanly on shipped ItemInfo ([P-11])."""

    from cdmw.core.iteminfo_behavior import read_behavior_fields
    from cdmw.core.stringinfo_table import UNSET_TEXTURE_KEY
    from cdmw.core.structured_binary_editor import parse_pabgh_table

    root = "gamedata/binarystaticinfo__/bin/"
    total_rows = 0
    unset_count = 0
    for stem in ("iteminfo", "iteminfo.dlc_01"):
        body = game.read_entry(game.by_path[root + stem + ".staticinfobody"])
        head = game.read_entry(game.by_path[root + stem + ".staticinfoheader"])
        table = parse_pabgh_table(head, payload=body)
        assert UNSET_TEXTURE_KEY == 0xEAC5E173
        for _row, start, end in table.row_spans(len(body)):
            beh = read_behavior_fields(body[start:end], key_layout=table.key_layout)
            total_rows += 1
            for prefab in beh["prefabs"]:
                if prefab["docking_switch"] == UNSET_TEXTURE_KEY:
                    unset_count += 1
    assert total_rows >= 7000, total_rows
    assert unset_count >= 5000, (unset_count, total_rows)


def test_multi_layer_static_and_split_paloc_layout(game):
    """Shipped tables use .staticinfobody/.staticinfoheader and split per-language .paloc files ([P-16])."""

    from cdmw.core.paloc_format import parse_paloc

    static_root = "gamedata/binarystaticinfo__/bin/"
    for stem in ("iteminfo", "stringinfo", "itemgroupinfo", "storeinfo"):
        assert f"{static_root}{stem}.staticinfobody" in game.by_path
        assert f"{static_root}{stem}.staticinfoheader" in game.by_path
        assert f"{static_root}{stem}.dlc_01.staticinfobody" in game.by_path
        assert f"{static_root}{stem}.dlc_01.staticinfoheader" in game.by_path

    for part in ("item.paloc", "questdialog.paloc"):
        rel = f"gamedata/stringtable/binary__/eng/{part}"
        assert rel in game.by_path, f"missing split paloc {rel}"
        parsed = parse_paloc(game.read_entry(game.by_path[rel]), name=part)
        assert len(parsed.entries) >= 10_000, (part, len(parsed.entries))


def test_morph_target_pamt_sets_parse_and_preserve_case_distinct_hashes(game, by_extension):
    """All character morph target .pamt files parse and keep case-distinct JawOpen/jawOpen hashes ([P-27])."""

    from cdmw.modding.skeleton_variation_parser import parse_pamt_morph_target_set

    morph_entries = [e for e in by_extension.get(".pamt", ()) if _norm(e.path).startswith("character/")]
    assert len(morph_entries) >= 34, len(morph_entries)
    by_name: dict[str, object] = {}
    for entry in morph_entries:
        parsed = parse_pamt_morph_target_set(game.read_entry(entry), entry.path)
        assert parsed.bones and parsed.targets, entry.path
        by_name[_norm(entry.path).rsplit("/", 1)[-1]] = parsed

    for sentinel in ("phm_kliff.pamt", "phw_damian.pamt"):
        assert sentinel in by_name, f"missing P-27 sentinel {sentinel}"
        hashes = {t.name: t.name_hash for t in by_name[sentinel].targets}
        assert "JawOpen" in hashes and "jawOpen" in hashes, (sentinel, sorted(k for k in hashes if "jaw" in k.lower()))
        assert hashes["JawOpen"] != hashes["jawOpen"], (sentinel, hashes["JawOpen"], hashes["jawOpen"])


def test_wrinkle_xml_invalid_comment_hyphens_recover_in_memory(game, tmp_path):
    """Malformed XML comment hyphens in wolf wrinkle XML recover in memory via the C# archive worker ([P-29])."""

    import struct
    import xml.etree.ElementTree as ET
    from PySide6.QtCore import QCoreApplication
    from cdmw.domain.archives.character_catalogue import CharacterCatalogDetailRequest
    from cdmw.domain.archives.catalogue_operations import OpenArchiveRequest
    from cdmw.services.archive_catalogue_service import ArchiveCatalogueService
    from cdmw.ui.shell.archive_backend_client import ArchiveBackendClient, ArchiveBackendClientState
    from tools.dotnet_archive_backend.probe_full_archive_backend import _Awaiter

    worker = Path(__file__).resolve().parents[1] / (
        "tools/dotnet_archive_backend/src/Cdmw.FullArchive.Worker/bin/Release/"
        "net10.0-windows/win-x64/cdmw-full-archive-worker.exe"
    )
    if not worker.is_file():
        pytest.skip("built archive worker is required for the XML recovery guard")

    wrinkle_path = next((p for p in game.by_path if p.endswith("m0002_00_wolf_00_0001.pac.wrinkle.xml")), "")
    assert wrinkle_path, "m0002_00_wolf_00_0001.pac.wrinkle.xml missing from archives"
    raw = game.read_entry(game.by_path[wrinkle_path])
    with pytest.raises(ET.ParseError):
        ET.fromstring(raw.decode("utf-8", errors="replace"))

    app = QCoreApplication.instance() or QCoreApplication([])
    root = tmp_path / "owned"
    pkg = root / "0000"
    pkg.mkdir(parents=True)
    body_path = "character/model/1_pc/1_phm/nude/m0002_00_wolf_00_0001.pac"
    app_xml = b'<Appearance><Nude Name="m0002_00_wolf_00_0001"/></Appearance>'
    pac_xml = (
        f'<Header/><Material FileName="character/texture/wolf.dds"/>'
        f'<Mesh _subMeshName="wolf_nude_01"/><Wrinkle FileName="{wrinkle_path}"/>'
    ).encode("utf-8")
    payloads = [
        (body_path, b"PAC\x00"),
        ("character/appearance/1_pc/1_phm/wolf.app_xml", app_xml),
        ("character/modelproperty/1_pc/1_phm/nude/m0002_00_wolf_00_0001.pac_xml", pac_xml),
        ("character/texture/wolf.dds", b"DDS "),
        (wrinkle_path, raw),
    ]
    names, contents, records = bytearray(), bytearray(), bytearray()
    for p, data in payloads:
        enc = p.encode("utf-8")
        records += struct.pack("<IIIIHH", len(names), len(contents), len(data), len(data), 0, 0)
        names += struct.pack("<I", 0xFFFFFFFF) + bytes([len(enc)]) + enc
        contents += data
    (pkg / "0.paz").write_bytes(contents)
    (pkg / "0.pamt").write_bytes(
        struct.pack("<7I", 0, 1, 0, 0, 0, 0, 0)
        + struct.pack("<I", len(names))
        + names
        + struct.pack("<II", 0, len(payloads))
        + records
    )
    client = ArchiveBackendClient(cache_root=tmp_path / "cache", worker_executable=worker)
    service = ArchiveCatalogueService(client)
    awaiter = _Awaiter(service)
    try:
        session = awaiter.wait(service.open_archive(OpenArchiveRequest(str(root)), ui_generation=1))
        build = awaiter.wait(service.build_character_catalog(session.session_id, ui_generation=1))
        assert build.asset_count >= 1
        assert build.unresolved_count == 0
        detail = awaiter.wait(
            service.get_character_catalog_detail(
                CharacterCatalogDetailRequest(session.session_id, f"asset:{body_path}"),
                ui_generation=1,
            )
        )
        assert detail.row.resolution == "resolved"
        assert any("Recovered invalid XML comment" in line for line in detail.evidence), detail.evidence
    finally:
        service.request_shutdown()
        _Awaiter._wait_until(
            lambda: client.state is ArchiveBackendClientState.STOPPED and client.process_id == 0,
            timeout_ms=5_000,
        )
        app.processEvents()


def test_game_identity_and_build_metadata_read_live_install(root, game):
    """game_identity, build_label, build_status, and _detect_archive_game_metadata read live metadata ([P-30])."""

    from cdmw.core.archive_patching import _detect_archive_game_metadata
    from cdmw.core.mod_compatibility import build_label, build_status, game_identity

    identity = game_identity(root)
    assert re.fullmatch(r"\d+\.\d{2}\.\d{2}", str(identity.get("build") or "")), identity
    assert len(str(identity.get("executable_sha256") or "")) == 64, identity
    assert len(str(identity.get("paver_sha256") or "")) == 64, identity
    label = build_label(identity)
    assert label == identity["build"], (identity, label)
    assert build_status(identity, identity) == "same"

    sample_entry = game.by_path["gamedata/binarystaticinfo__/bin/iteminfo.staticinfobody"]
    meta = _detect_archive_game_metadata(sample_entry)
    assert meta.get("game_build") == identity["build"], (meta, identity)
    assert str(meta.get("papgt_crc") or "").startswith("0x"), meta
    dlc_entry = game.by_path["gamedata/binarystaticinfo__/bin/iteminfo.dlc_01.staticinfobody"]
    dlc_meta = _detect_archive_game_metadata(dlc_entry)
    assert dlc_meta.get("game_build") == identity["build"], (dlc_meta, identity)
