"""Persistent snapshot disk cache, deduplicated verification, and stock resident reuse."""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from cdmw.core import archive_format
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.archive_resident_index import ResidentArchiveIndex, _SelectedEntries
from cdmw.core.item_layout import read_item_layout, replace_layout_fields
from cdmw.core.iteminfo_row import parse_iteminfo_row
from cdmw.core.paloc_format import encode_paloc, entries_like, parse_paloc
from cdmw.core.pappt_format import PartPrefabPart, PartPrefabRecord, encode_pappt, parse_pappt
from cdmw.core.pathc_format import PathcTable, encode_pathc
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.archives.iteminfo_composition import replace_rows, rows_of
from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.new_item.spec import NewItemSpec
from cdmw.services import archive_verification_process as verification_owner
from cdmw.services import independent_item_package as independent_owner
from cdmw.services import new_item_provenance as provenance_owner
from cdmw.services import new_item_snapshot as snapshot_owner
from cdmw.services import new_item_snapshot_cache as cache_owner
from cdmw.services.new_item_provenance import SourceTracker, StaleNewItemSource
from cdmw.services.new_item_service import NewItemService
from cdmw.services.new_item_snapshot import PAPPT_PATH
from cdmw.workers.new_item_workers import plan_task
from tests.archive_resident_index_fixtures import write_resident_index
from tests.compact_item_fixtures import files as compact_files, group, store, table, text
from tests.test_independent_item_index_witness import index_fixture, replace_index
from tests.test_new_item_provenance import current_files, spec
from tests.test_new_item_service import TEMPLATE, _fake_dds, _read, build_package, synthetic_files


@pytest.fixture(autouse=True)
def owned_spool(monkeypatch, tmp_path):
    monkeypatch.setattr(
        verification_owner,
        "TemporaryDirectory",
        lambda **kw: tempfile.TemporaryDirectory(dir=tmp_path, **kw),
    )
    monkeypatch.setattr(independent_owner, "_stock_snapshot_cache", None)
    yield
    assert not tuple(tmp_path.glob("cdmw_archive_verification_*"))


def _mounts_bytes(root: Path, names: tuple[str, ...]) -> bytes:
    data, strings = bytearray(12), bytearray()
    data[8] = len(names)
    for name in names:
        checksum, = struct.unpack_from("<I", (root / name / "0.pamt").read_bytes())
        data += struct.pack("<III", 0x007FFF00, len(strings), checksum)
        strings += name.encode("ascii") + b"\0"
    data += struct.pack("<I", len(strings)) + strings
    struct.pack_into("<I", data, 4, archive_format.calculate_pa_checksum(bytes(data[12:])))
    return bytes(data)


def _setup_archive(
    tmp_path: Path,
    *,
    mode: str = "current",
    with_dlc: bool = False,
    with_pathc: bool = True,
):
    root = tmp_path / "game"
    if mode == "legacy":
        base_files = synthetic_files()
    elif mode == "compact":
        base_files = compact_files()
    else:
        base_files = current_files()
    entries = list(parse_archive_pamt(build_package(root, base_files)))
    if with_pathc:
        (root / "meta/0.pathc").write_bytes(encode_pathc(PathcTable(0, 148, (), (), (), b"")))

    if with_dlc:
        bin_root = "gamedata/binarystaticinfo__/bin/"
        body = base_files[bin_root + "iteminfo.staticinfobody"]
        head = base_files[bin_root + "iteminfo.staticinfoheader"]
        raw = next(
            body[s:e]
            for row, s, e in parse_pabgh_table(head, payload=body).row_spans(len(body))
            if row.row_id == TEMPLATE
        )
        dlc_body = replace_layout_fields(read_item_layout(raw), {"_itemMemo": text("DLC cached")}).raw
        dlc_values: dict[str, bytes] = {}
        for path, data in base_files.items():
            if path.endswith("/item.paloc"):
                paloc = parse_paloc(data)
                template = snapshot_owner.parse_iteminfo_row(raw, structured=True)
                added = entries_like(paloc, template.name_key, {template.name_key: "DLC Cached Name"})
                dlc_values[path.replace("/item.paloc", "/item.dlc_01.paloc")] = encode_paloc(
                    replace(paloc, entries=added)
                )
        base_pappt = parse_pappt(base_files[PAPPT_PATH])
        dlc_pappt = replace(
            base_pappt,
            records=(
                PartPrefabRecord(
                    stem="dlc_cached_part",
                    folder="1_pc/01_phm/weapon/01_onehandweapon",
                    sockets_path=base_pappt.records[0].sockets_path,
                    extra="",
                    flag=1,
                    parts=(PartPrefabPart(name="CD_MainWeapon_Sword_R", flag=1),),
                ),
            ),
            head_records=(),
        )
        dlc_values["character/bin__/partprefabtable_dlc_01.pappt"] = encode_pappt(dlc_pappt)
        dlc_values[bin_root + "iteminfo.dlc_01.staticinfobody"], dlc_values[
            bin_root + "iteminfo.dlc_01.staticinfoheader"
        ] = table([(TEMPLATE, dlc_body)])
        dlc_values[bin_root + "storeinfo.dlc_01.staticinfobody"], dlc_values[
            bin_root + "storeinfo.dlc_01.staticinfoheader"
        ] = table([(2003, store(2003, "Store_Pai_BlackMarket", [TEMPLATE]))], 2)
        dlc_values[bin_root + "itemgroupinfo.dlc_01.staticinfobody"], dlc_values[
            bin_root + "itemgroupinfo.dlc_01.staticinfoheader"
        ] = table([(17011, group(17011, "ItemGroup_Equip", [TEMPLATE]))], 2)
        dlc_values[bin_root + "aiactionattributeinfo.dlc_01.staticinfoheader"] = b"\0\0"
        entries.extend(parse_archive_pamt(build_package(root / "dlc/dlc_01", dlc_values)))
        if with_pathc:
            (root / "dlc/dlc_01/meta/0.pathc").write_bytes(encode_pathc(PathcTable(0, 148, (), (), (), b"")))

    source = write_resident_index(root, entries, tmp_path / "catalogue")
    return root, entries, source


def _assert_snapshots_equal(left, right) -> None:
    assert left.rows == right.rows
    assert left.keys_by_name == right.keys_by_name
    assert left.stringinfo_texts == right.stringinfo_texts
    assert left.pappt_entry == right.pappt_entry
    assert left.pappt == right.pappt
    assert left.pappt_base == right.pappt_base
    assert left.stores == right.stores
    assert left.item_groups == right.item_groups
    assert left.status_names == right.status_names
    assert left.equip_type_names == right.equip_type_names
    assert left.multichange_rows == right.multichange_rows
    assert left.paloc_entries == right.paloc_entries
    assert left.dlc_paloc_entries == right.dlc_paloc_entries
    assert left.english == right.english
    assert left.english.source_container == right.english.source_container
    assert left.model_stems == right.model_stems
    assert left.effect_stems == right.effect_stems
    assert left._effect_binary_paths == right._effect_binary_paths
    assert left.sources == right.sources
    assert left.metadata_pairs == right.metadata_pairs
    assert left.row_sources == right.row_sources
    assert left.pathc == right.pathc
    assert left.pathc_source_digest == right.pathc_source_digest
    assert left.dlc_pathcs == right.dlc_pathcs
    assert left.dlc_pathc_names == right.dlc_pathc_names
    assert left._status_ranges == right._status_ranges
    assert left._item_display_names == right._item_display_names
    assert left._item_localized_names == right._item_localized_names
    assert left._template_search_catalogue == right._template_search_catalogue
    # Shared TablePair object identity must survive deserialization
    assert right.metadata_pairs["iteminfo"][0] is right.iteminfo
    assert right.row_sources["iteminfo"][TEMPLATE] is right.metadata_pairs["iteminfo"][-1]
    left_rev = left.provenance.capture()
    right_rev = replace(right.provenance.capture(), reader=left_rev.reader)
    assert left_rev == right_rev


@pytest.mark.parametrize(
    ("mode", "with_dlc"),
    [("legacy", False), ("current", False), ("compact", True)],
)
def test_snapshot_disk_cache_roundtrip_and_zero_archive_parse_on_hit(tmp_path, monkeypatch, mode, with_dlc):
    _root, _entries, source = _setup_archive(tmp_path, mode=mode, with_dlc=with_dlc)
    first = NewItemService().build_snapshot((), resident_catalogue=source.open())
    cache_file = cache_owner.snapshot_cache_path(source.open())
    assert cache_file.is_file()

    def fail_on_hit(*args, **kwargs):
        pytest.fail("Disk cache hit should not read archive payloads or re-parse tables")

    monkeypatch.setattr(snapshot_owner, "_default_reader", fail_on_hit)
    monkeypatch.setattr(snapshot_owner, "parse_iteminfo_row", fail_on_hit)
    monkeypatch.setattr(snapshot_owner, "parse_pappt", fail_on_hit)
    monkeypatch.setattr(snapshot_owner, "parse_paloc", fail_on_hit)
    monkeypatch.setattr(snapshot_owner, "select_paloc_entries", fail_on_hit)
    monkeypatch.setattr(snapshot_owner, "parse_store_table", fail_on_hit)
    monkeypatch.setattr(snapshot_owner, "build_template_search_catalogue", fail_on_hit)
    monkeypatch.setattr(ResidentArchiveIndex, "_prepare_extensions", fail_on_hit)

    logs: list[str] = []
    # Fresh NewItemService simulates restarting the application.
    second = NewItemService().build_snapshot((), resident_catalogue=source.open(), on_log=logs.append)
    _assert_snapshots_equal(first, second)
    assert any("Reusing the parsed item tables" in msg for msg in logs)
    assert second.has_entry("unrelated/textures/image_1.dds") or second.has_entry(
        next(iter(first.entries))
    )


def test_cached_snapshot_plans_exports_and_rejects_post_load_paz_tampering(tmp_path):
    root, entries, source = _setup_archive(tmp_path, mode="current")
    NewItemService().build_snapshot((), resident_catalogue=source.open())

    service = NewItemService()
    rehydrated = service.build_snapshot((), resident_catalogue=source.open())
    plan = service.plan(spec("CachedSword"), rehydrated)
    result = service.export_loose(plan, tmp_path / "out", manager="DMM")
    assert result.payload_paths

    # Mutate a PAZ file after load -> SourceRevision.validate() must still block export.
    paz_file = Path(entries[0].paz_file)
    with paz_file.open("ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(StaleNewItemSource, match="Source changed"):
        service.export_loose(plan, tmp_path / "stale-out", manager="CDUMM")


@pytest.mark.parametrize(
    "invalidation",
    [
        "app_version",
        "papgt_same_stamp",
        "pathc_same_stamp",
        "pathc_deleted",
        "dlc_pathc_added",
        "corrupt_magic",
        "corrupt_body_hash",
        "truncated",
        "oversized_uncompressed",
    ],
)
def test_snapshot_disk_cache_invalidates_and_recovers_cleanly(tmp_path, monkeypatch, invalidation):
    root, _entries, source = _setup_archive(
        tmp_path, mode="current", with_pathc=(invalidation != "pathc_deleted")
    )
    if invalidation == "pathc_deleted":
        (root / "meta/0.pathc").write_bytes(encode_pathc(PathcTable(0, 148, (), (), (), b"")))
    first = NewItemService().build_snapshot((), resident_catalogue=source.open())
    cache_file = cache_owner.snapshot_cache_path(source.open())
    assert cache_file.is_file()

    parses = []
    orig_parse = snapshot_owner.parse_iteminfo_row

    def counted_parse(*args, **kwargs):
        parses.append(True)
        return orig_parse(*args, **kwargs)

    monkeypatch.setattr(snapshot_owner, "parse_iteminfo_row", counted_parse)

    if invalidation == "app_version":
        monkeypatch.setattr(cache_owner, "APP_VERSION", "next-build")
    elif invalidation == "papgt_same_stamp":
        papgt = root / "meta/0.papgt"
        valid_papgt = _mounts_bytes(root, ("0009",))
        altered = bytearray(valid_papgt)
        struct.pack_into("<I", altered, 12, 0x007FFF01)
        struct.pack_into("<I", altered, 4, archive_format.calculate_pa_checksum(bytes(altered[12:])))
        replace_index(papgt, bytes(altered), True)
    elif invalidation == "pathc_same_stamp":
        pathc = root / "meta/0.pathc"
        replace_index(pathc, encode_pathc(PathcTable(1, 148, (), (), (), b"")), True)
    elif invalidation == "pathc_deleted":
        (root / "meta/0.pathc").unlink()
    elif invalidation == "dlc_pathc_added":
        dlc_meta = root / "dlc/dlc_01/meta"
        dlc_meta.mkdir(parents=True, exist_ok=True)
        (dlc_meta / "0.pathc").write_bytes(encode_pathc(PathcTable(0, 148, (), (), (), b"")))
    elif invalidation == "corrupt_magic":
        raw = cache_file.read_bytes()
        cache_file.write_bytes(b"BADMAGIC" + raw[8:])
    elif invalidation == "corrupt_body_hash":
        raw = bytearray(cache_file.read_bytes())
        raw[-1] ^= 0xFF
        cache_file.write_bytes(bytes(raw))
    elif invalidation == "truncated":
        raw = cache_file.read_bytes()
        cache_file.write_bytes(raw[:24])
    elif invalidation == "oversized_uncompressed":
        raw = cache_file.read_bytes()
        _magic, _ver, hdr_len = cache_owner._PREAMBLE.unpack_from(raw, 0)
        import json

        hdr = json.loads(raw[16 : 16 + hdr_len].decode("utf-8"))
        hdr["uncompressed_size"] = cache_owner._MAX_UNCOMPRESSED_BYTES + 1
        hdr_bytes = json.dumps(hdr, separators=(",", ":")).encode("utf-8")
        cache_file.write_bytes(cache_owner._PREAMBLE.pack(cache_owner._MAGIC, 1, len(hdr_bytes)) + hdr_bytes + raw[16 + hdr_len :])

    rebuilt = NewItemService().build_snapshot((), resident_catalogue=source.open())
    assert parses  # Cache missed and re-parsed live tables
    assert rebuilt.rows == first.rows
    if invalidation == "pathc_deleted":
        assert rebuilt.pathc is None
    elif invalidation == "pathc_same_stamp":
        assert rebuilt.pathc is not None and rebuilt.pathc.reserved == 1
    elif invalidation == "dlc_pathc_added":
        assert len(rebuilt.dlc_pathcs) == 1
    else:
        assert cache_file.is_file()


def test_unwritable_cache_directory_does_not_fail_snapshot(tmp_path, monkeypatch):
    _root, _entries, source = _setup_archive(tmp_path, mode="current")
    orig_replace = Path.replace

    def fail_replace(self, target):
        if Path(target).name == cache_owner._CACHE_NAME:
            raise PermissionError("locked")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_replace)
    snapshot = NewItemService().build_snapshot((), resident_catalogue=source.open())
    assert TEMPLATE in snapshot.rows
    cache_dir = cache_owner.snapshot_cache_path(source.open()).parent
    assert not tuple(cache_dir.glob("*.tmp"))


def test_cancellation_during_save_or_load_leaves_no_temp_or_partial_provenance(tmp_path, monkeypatch):
    _root, _entries, source = _setup_archive(tmp_path, mode="current")
    stop_save = threading.Event()
    orig_compress = cache_owner._compress_body

    def cancel_save(raw_body):
        stop_save.set()
        return orig_compress(raw_body)

    monkeypatch.setattr(cache_owner, "_compress_body", cancel_save)
    with pytest.raises(RunCancelled):
        NewItemService().build_snapshot((), resident_catalogue=source.open(), stop_event=stop_save)
    cache_file = cache_owner.snapshot_cache_path(source.open())
    assert not cache_file.exists()
    assert not tuple(cache_file.parent.glob("*.tmp"))

    # Now build cleanly, then cancel mid-decode on load.
    monkeypatch.undo()
    NewItemService().build_snapshot((), resident_catalogue=source.open())
    assert cache_file.is_file()

    stop_load = threading.Event()
    orig_decode = cache_owner._decode_body

    def cancel_load(*args, **kwargs):
        stop_load.set()
        return orig_decode(*args, **kwargs)

    monkeypatch.setattr(cache_owner, "_decode_body", cancel_load)
    provenance = SourceTracker(None)
    digest, indexes = verification_owner.verify_resident_catalogue(source.open(), provenance)
    before_files = dict(provenance._files)
    before_payloads = dict(provenance._payloads)
    with pytest.raises(RunCancelled):
        cache_owner.load_snapshot_cache(
            source.open(), provenance, catalogue_digest=digest, verified_indexes=indexes, stop_event=stop_load
        )
    assert provenance._files == before_files
    assert provenance._payloads == before_payloads


def test_custom_reader_does_not_read_or_write_disk_cache(tmp_path, monkeypatch):
    _root, _entries, source = _setup_archive(tmp_path, mode="current")
    cache_file = cache_owner.snapshot_cache_path(source.open())

    # Custom reader does not write cache
    NewItemService().build_snapshot((), read_entry=lambda entry: _read(entry), resident_catalogue=source.open())
    assert not cache_file.exists()

    # Populate cache via default reader, then verify custom reader ignores it
    NewItemService().build_snapshot((), resident_catalogue=source.open())
    assert cache_file.is_file()
    monkeypatch.setattr(
        cache_owner,
        "load_snapshot_cache",
        lambda *a, **kw: pytest.fail("Custom reader should never consult disk cache"),
    )
    snap = NewItemService().build_snapshot((), read_entry=lambda entry: _read(entry), resident_catalogue=source.open())
    assert TEMPLATE in snap.rows


def test_witness_hit_hashes_catalogue_and_each_pamt_only_once(tmp_path, monkeypatch):
    _root, _entries, source = _setup_archive(tmp_path, mode="current")
    verification_owner.verify_resident_catalogue(source.open(), SourceTracker(None))

    digest_calls = []
    pamt_hash_calls = []
    orig_digest = ResidentArchiveIndex.verification_digest
    orig_validate = provenance_owner._validate_indexes

    def spy_digest(self, stop_event=None):
        digest_calls.append(True)
        return orig_digest(self, stop_event)

    def spy_validate(indexes, stop_event=None):
        pamt_hash_calls.extend(path for path, _ in indexes)
        return orig_validate(indexes, stop_event)

    monkeypatch.setattr(ResidentArchiveIndex, "verification_digest", spy_digest)
    monkeypatch.setattr(provenance_owner, "_validate_indexes", spy_validate)

    tracker = SourceTracker(None)
    cat = source.open()
    verification_owner.verify_resident_catalogue(cat, tracker)
    expected_pamt_count = len([p for p in cat.source_paths if p.suffix.lower() == ".pamt"])
    assert len(digest_calls) == 1
    assert len(pamt_hash_calls) == expected_pamt_count
    assert len(tracker.capture().indexes) == expected_pamt_count


def test_stock_snapshot_reuses_clean_resident_catalogue_lazily(tmp_path, monkeypatch):
    pamt, _, _ = index_fixture(tmp_path)
    root = tmp_path / "game"
    entries = parse_archive_pamt(pamt)
    source = write_resident_index(root, entries, tmp_path / "catalogue")
    resident = source.open()

    # Warm disk cache via normal studio build
    studio_service = NewItemService()
    studio_snap = studio_service.build_snapshot((), resident_catalogue=resident)

    plan_root, _plan_entries, plan_source = _setup_archive(tmp_path / "plan_case", mode="compact")
    plan_resident = plan_source.open()
    plan_snap = studio_service.build_snapshot((), resident_catalogue=plan_resident)

    # Stock snapshot with clean resident_catalogue must not re-parse PAMTs or materialize _SelectedEntries
    monkeypatch.setattr(
        archive_format,
        "parse_archive_pamt_bytes",
        lambda *a, **kw: pytest.fail("Clean stock_snapshot should reuse resident catalogue"),
    )
    monkeypatch.setattr(
        _SelectedEntries,
        "__iter__",
        lambda self: pytest.fail("_SnapshotEntries must not iterate/materialize 2M _SelectedEntries"),
    )

    stock = independent_owner.stock_snapshot(
        root, service=studio_service, resident_catalogue=resident, overlay_changes=()
    )
    assert stock.rows == studio_snap.rows
    assert stock._index_maps is not None
    assert stock.provenance is not studio_snap.provenance
    stock.provenance.capture().validate()

    # Also verify plan_task in independent mode forwards _resident_catalogue
    seen_res = []
    orig_stock = independent_owner.stock_snapshot

    def spy_stock(*a, **kw):
        seen_res.append(kw.get("resident_catalogue"))
        return orig_stock(*a, **kw)

    monkeypatch.setattr(independent_owner, "stock_snapshot", spy_stock)
    task = plan_task(spec("CachedIndependent"), plan_snap, service=studio_service, independent=True)
    plan = task(lambda _: None, threading.Event())
    assert plan.spec.internal_name == "CachedIndependent"
    assert plan.independent_inputs is not None
    assert seen_res == [plan_resident]


def test_stock_snapshot_refuses_resident_reuse_when_overlay_or_dlc_mismatch(tmp_path):
    root, entries, _ = _setup_archive(tmp_path, mode="compact", with_dlc=True)
    # 1. DLC mismatch: resident includes dlc_01, stock_snapshot asks for include_dlc=False
    source_with_dlc = write_resident_index(root, entries, tmp_path / "cat_dlc")
    base_only = independent_owner.stock_snapshot(
        root, include_dlc=False, resident_catalogue=source_with_dlc.open(), overlay_changes=()
    )
    assert not any(stem.endswith(".dlc_01") for stem in base_only.sources.tables)

    # 2. Mounted overlay 0036 present: stock_snapshot must ignore resident_catalogue and read stock only
    pamt, _, changed = index_fixture(tmp_path / "overlay_case")
    ov_root = tmp_path / "overlay_case/game"
    shutil.copytree(pamt.parent, ov_root / "0036")
    (ov_root / "0036/0.pamt").write_bytes(changed)
    (ov_root / "meta/0.papgt").write_bytes(_mounts_bytes(ov_root, ("0036", "0009")))
    ov_entries = [*parse_archive_pamt(pamt), *parse_archive_pamt(ov_root / "0036/0.pamt")]
    ov_source = write_resident_index(ov_root, ov_entries, tmp_path / "ov_cat")

    clean = independent_owner.stock_snapshot(ov_root, resident_catalogue=ov_source.open(), overlay_changes=())
    assert clean.rows[TEMPLATE].max_stack_count == 1
    assert all(path.parent.name != "0036" for path, _ in clean.provenance.capture().indexes)


def test_snapshot_disk_cache_roundtrips_negative_stat_extra(tmp_path, monkeypatch):
    root = tmp_path / "game"
    base_files = current_files()
    bin_root = "gamedata/binarystaticinfo__/bin/"
    body = base_files[bin_root + "iteminfo.staticinfobody"]
    head = base_files[bin_root + "iteminfo.staticinfoheader"]
    row_bytes = bytearray(rows_of(body, head)[TEMPLATE])
    parsed = parse_iteminfo_row(bytes(row_bytes))
    stat = parsed.enchant_levels[0].stats[0]
    struct.pack_into("<ii", row_bytes, stat.offset, -500, -1)
    base_files[bin_root + "iteminfo.staticinfobody"] = replace_rows(body, head, {TEMPLATE: bytes(row_bytes)})

    entries = list(parse_archive_pamt(build_package(root, base_files)))
    (root / "meta/0.pathc").write_bytes(encode_pathc(PathcTable(0, 148, (), (), (), b"")))
    source = write_resident_index(root, entries, tmp_path / "catalogue")

    first = NewItemService().build_snapshot((), resident_catalogue=source.open())
    assert first.rows[TEMPLATE].enchant_levels[0].stats[0].value == -500
    assert first.rows[TEMPLATE].enchant_levels[0].stats[0].extra == -1
    cache_file = cache_owner.snapshot_cache_path(source.open())
    assert cache_file.is_file()

    def fail_on_hit(*args, **kwargs):
        pytest.fail("Disk cache hit should not read archive payloads or re-parse iteminfo rows")

    monkeypatch.setattr(snapshot_owner, "_default_reader", fail_on_hit)
    monkeypatch.setattr(snapshot_owner, "parse_iteminfo_row", fail_on_hit)

    second = NewItemService().build_snapshot((), resident_catalogue=source.open())
    _assert_snapshots_equal(first, second)
    assert second.rows[TEMPLATE].enchant_levels[0].stats[0].value == -500
    assert second.rows[TEMPLATE].enchant_levels[0].stats[0].extra == -1


def test_save_cache_serialization_error_never_fails_snapshot(tmp_path, monkeypatch):
    _root, _entries, source = _setup_archive(tmp_path, mode="current")

    def boom(*args, **kwargs):
        raise struct.error("'Q' format requires 0 <= number <= 18446744073709551615")

    monkeypatch.setattr(cache_owner, "_encode_body", boom)

    snapshot = NewItemService().build_snapshot((), resident_catalogue=source.open())
    assert TEMPLATE in snapshot.rows
    cache_file = cache_owner.snapshot_cache_path(source.open())
    assert not cache_file.exists()
    assert not list(cache_file.parent.glob("*.tmp"))
