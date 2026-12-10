"""Game updates preserve new game rows, original packages, and unknown history."""
from dataclasses import replace
import json
from pathlib import Path
import threading

import pytest

from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.mod_compatibility import (BASELINE_FILE, COMPATIBILITY_FILE, build_status,
    compatibility_from_payloads, read_compatibility, write_compatibility)
from cdmw.core.structured_binary_editor import parse_pabgh_table, replace_table_row
from cdmw.domain.cancellation import RunCancelled
from cdmw.services.mod_update_service import export_updated_mod, prepare_mod_update
from tests.test_mod_merge import fingerprint, payloads
from tests.test_new_item_provenance import current_files, setup_game, spec
from tests.test_new_item_service import build_package, TEMPLATE


def exported(tmp_path, manager="DMM"):
    service, snapshot, entries = setup_game(tmp_path)
    (tmp_path / "game/meta/0.paver").write_text("2.00.00")
    snapshot = service.build_snapshot(entries, read_entry=snapshot.provenance.reader)
    plan = service.plan(replace(spec("UpdateTest"), recipes=()), snapshot)
    folder = tmp_path / "mod"
    service.export_loose(plan, folder, manager=manager)
    return plan, snapshot, entries, folder


@pytest.mark.parametrize("manager", ("DMM", "CDUMM"))
def test_exports_record_originals_and_compare_unchanged(tmp_path, manager):
    original, _snapshot, entries, folder = exported(tmp_path, manager)
    evidence = read_compatibility(folder)
    assert evidence.target_game["build"] == "2.00.00"
    assert evidence.originals and all(row["baseline_known"] for row in evidence.files)
    assert evidence.dependencies
    checked = prepare_mod_update(folder, tmp_path / "game", entries=entries)
    assert checked.status == "unchanged", checked.conflicts
    assert checked.can_update
    assert original.spec.item_key == checked.new_item["item_key"]


def test_update_preserves_game_patch_and_authored_item(tmp_path):
    original, snapshot, _entries, folder = exported(tmp_path)
    before_mod = fingerprint(folder)
    files = current_files()
    body_path, head_path = snapshot.iteminfo.payload_entry.path, snapshot.iteminfo.header_entry.path
    body, head = files[body_path], files[head_path]
    table = parse_pabgh_table(head, payload=body)
    row = next(body[start:end] for item, start, end in table.row_spans(len(body)) if item.row_id == TEMPLATE)
    # The patch modifies the shipped template; the mod adds a different row.
    from cdmw.core.iteminfo_row import parse_iteminfo_row, price_list_with, rebuild_stat_block
    parsed = parse_iteminfo_row(row)
    replacement = rebuild_stat_block(parsed, price_list=price_list_with(parsed.price_list, 1, 9876))
    files[body_path], files[head_path] = replace_table_row(body, head, TEMPLATE, replacement)
    pamt = build_package(tmp_path / "game", files)
    (tmp_path / "game/meta/0.paver").write_text("2.00.01")
    before_game = fingerprint(tmp_path / "game")
    plan = prepare_mod_update(folder, tmp_path / "game", entries=parse_archive_pamt(pamt))
    assert plan.status == "changed", plan.conflicts
    assert plan.can_update, plan.conflicts
    result = export_updated_mod(plan, tmp_path / "updated")
    from cdmw.core.mod_export_history import HISTORY_FILES, mod_metadata_path

    assert not any((result.package_root / name).exists() for name in (*HISTORY_FILES, "meta/0.papgt"))
    assert mod_metadata_path(result.package_root, "new-item.json").is_file()
    output = payloads(result.package_root)
    rows = {item.row_id: output[body_path][start:end] for item, start, end in
            parse_pabgh_table(output[head_path], payload=output[body_path]).row_spans(len(output[body_path]))}
    assert rows[TEMPLATE] == replacement
    assert original.spec.item_key in rows
    assert fingerprint(folder) == before_mod
    assert fingerprint(tmp_path / "game") == before_game
    assert read_compatibility(result.package_root).target_game["build"] == "2.00.01"


def test_opaque_overlapping_change_blocks_output(tmp_path):
    _service, _snapshot, entries = setup_game(tmp_path)
    folder = tmp_path / "mod"
    (folder / "character").mkdir(parents=True)
    (folder / "character/model.pac").write_bytes(b"mod")
    write_compatibility(folder, compatibility_from_payloads({"character/model.pac": b"mod"},
                                                           {"character/model.pac": b"old"}))
    files = current_files()
    files["character/model.pac"] = b"new game"
    pamt = build_package(tmp_path / "game", files)
    plan = prepare_mod_update(folder, tmp_path / "game", entries=parse_archive_pamt(pamt))
    assert plan.status == "conflict" and not plan.can_update
    with pytest.raises(ValueError, match="conflicts"):
        export_updated_mod(plan, tmp_path / "blocked")
    assert not (tmp_path / "blocked").exists()


def test_updating_an_older_texture_mod_omits_only_the_dmm_registry(tmp_path):
    from cdmw.core.pathc_format import PathcTable, encode_pathc
    from tests.test_mod_merge import texture_mod

    _service, _snapshot, entries = setup_game(tmp_path)
    game = tmp_path / "game"
    baseline = encode_pathc(PathcTable(0, 148, (), (), (), b""))
    (game / "meta/0.pathc").write_bytes(baseline)
    folder = tmp_path / "old-mod"
    texture = "character/texture/new.dds"
    texture_mod(folder, texture, PathcTable(0, 148, (), (), (), b""))
    before = fingerprint(folder)
    original = payloads(folder)
    write_compatibility(folder, compatibility_from_payloads(original, {texture: None, "meta/0.pathc": baseline}))
    plan = prepare_mod_update(folder, game, entries=entries)
    assert plan.can_update, plan.conflicts
    result = export_updated_mod(plan, tmp_path / "updated")
    assert payloads(result.package_root) == {texture: original[texture]}
    assert "meta/0.pathc" not in result.metadata_files
    assert prepare_mod_update(result.package_root, game, entries=entries).can_update
    assert fingerprint(folder) == before
    assert (game / "meta/0.pathc").read_bytes() == baseline


def test_unknown_old_mod_and_modified_export_are_not_certified(tmp_path, monkeypatch):
    _original, _snapshot, entries, folder = exported(tmp_path)
    # A recipient's CDMW installation does not have the author's local history.
    monkeypatch.setattr("cdmw.core.mod_export_history._history_root", lambda: tmp_path / "other-computer")
    plan = prepare_mod_update(folder, tmp_path / "game", entries=entries)
    assert plan.status == "unknown" and not plan.can_update


def test_input_changes_cancellation_and_destination_safety(tmp_path):
    _original, _snapshot, entries, folder = exported(tmp_path)
    plan = prepare_mod_update(folder, tmp_path / "game", entries=entries)
    for output in (folder, tmp_path / "game", folder / "updated"):
        with pytest.raises(ValueError, match="separate"):
            export_updated_mod(plan, output)
    stop = threading.Event()
    stop.set()
    with pytest.raises(RunCancelled):
        export_updated_mod(plan, tmp_path / "cancelled", stop_event=stop)
    (tmp_path / "game/meta/0.paver").write_text("2.00.02")
    with pytest.raises(ValueError, match="changed"):
        export_updated_mod(plan, tmp_path / "stale")
    assert not (tmp_path / "cancelled").exists() and not (tmp_path / "stale").exists()


def test_build_signatures_do_not_discard_patch_components():
    assert build_status({"build": "2.00.00"}, {"build": "2.00.01"}) == "changed"
    assert build_status({}, {"build": "2.00.01"}) == "unknown"
    assert build_status({"executable_sha256": "a"}, {"executable_sha256": "b"}) == "changed"


@pytest.mark.parametrize("payload,expected", [
    (bytes.fromhex("0200030001005b5ed60c"), "2.03.01"),
    (b"2.00.01\r\n", "2.00.01"),
    (b"\xef\xbb\xbf2.00.01", "2.00.01"),
    (b"", ""),
    (bytes.fromhex("020003000100"), ""),
])
def test_paver_version_is_shared_by_mod_and_archive_metadata(tmp_path, payload, expected):
    from cdmw.core.archive_patching import _detect_archive_game_metadata
    from cdmw.core.mod_compatibility import game_identity

    _service, _snapshot, entries = setup_game(tmp_path)
    root = tmp_path / "game"
    (root / "meta/0.paver").write_bytes(payload)
    identity = game_identity(root)
    assert identity["build"] == expected
    import hashlib
    assert identity["paver_sha256"] == hashlib.sha256(payload).hexdigest()
    metadata = _detect_archive_game_metadata(entries[0])
    if expected:
        assert metadata["game_build"] == expected
    else:
        assert metadata["game_build"].startswith("0.papgt ")


def test_dlc_zero_paver_falls_back_to_base_game_build(tmp_path):
    from cdmw.core.archive_patching import ArchiveEntry, _detect_archive_game_metadata

    root = tmp_path / "game"
    (root / "meta").mkdir(parents=True)
    (root / "meta/0.paver").write_bytes(b"2.07.00")
    dlc = root / "dlc" / "dlc_01"
    (dlc / "meta").mkdir(parents=True)
    (dlc / "meta/0.paver").write_bytes(bytes(28))
    pamt = dlc / "0000" / "0.pamt"
    pamt.parent.mkdir(parents=True)
    pamt.write_bytes(b"")
    dlc_entry = ArchiveEntry(
        path="gamedata/binarystaticinfo__/bin/iteminfo.dlc_01.staticinfobody",
        pamt_path=pamt,
        paz_file=pamt.with_name("0.paz"),
        offset=0,
        comp_size=0,
        orig_size=0,
        flags=0,
        paz_index=0,
    )
    assert _detect_archive_game_metadata(dlc_entry)["game_build"] == "2.07.00"


def test_corrected_build_label_does_not_override_hash_evidence():
    old = {"build": "[^", "paver_sha256": "same", "executable_sha256": "exe"}
    current = dict(old, build="2.03.01")
    assert build_status(old, current) == "same"
    assert build_status(old, dict(current, paver_sha256="changed")) == "changed"
    assert build_status(old, dict(current, executable_sha256="changed")) == "changed"
    assert build_status({"build": "2.03.01"}, {"build": "2.03.01"}) == "same"
    # An unchanged executable alone cannot dismiss a changed legacy version.
    assert build_status({"build": "2.03.00", "executable_sha256": "exe"},
                        {"build": "2.03.01", "executable_sha256": "exe"}) == "changed"


def test_tampered_baseline_is_rejected(tmp_path):
    from cdmw.core.mod_export_history import mod_metadata_path
    package = tmp_path / "mod"
    (package / "a").mkdir(parents=True)
    (package / "a/b.pac").write_bytes(b"new")
    evidence = compatibility_from_payloads({"a/b.pac": b"new"}, {"a/b.pac": b"old"})
    write_compatibility(package, evidence)
    assert not (package / BASELINE_FILE).exists()
    assert read_compatibility(package).originals == evidence.originals
    mod_metadata_path(package, BASELINE_FILE).write_bytes(b"replaced")
    with pytest.raises(ValueError, match="changed"):
        read_compatibility(package)


def test_compatibility_survives_zip_and_retrofit(tmp_path):
    import zipfile
    from cdmw.core.mod_package_retrofit import analyze_retrofittable_mod_package, retrofit_mod_package
    _original, _snapshot, _entries, folder = exported(tmp_path, "CDUMM")
    zipped = tmp_path / "mod.zip"
    with zipfile.ZipFile(zipped, "w") as archive:
        for path in folder.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())
    assert read_compatibility(zipped).target_game["build"] == "2.00.00"
    package = analyze_retrofittable_mod_package(folder)
    result = retrofit_mod_package(package, output_parent=tmp_path / "converted", manager_profile="cdumm")
    assert read_compatibility(result.package_root).target_game["build"] == "2.00.00"


def test_game_patch_reusing_authored_item_id_blocks_update(tmp_path):
    from cdmw.services.new_item_service import NewItemService
    original, snapshot, _entries, folder = exported(tmp_path)
    incoming = NewItemService().plan(replace(spec("GameAdded"), item_key=original.spec.item_key, recipes=()), snapshot)
    files = current_files()
    files.update(incoming.loose_files)
    pamt = build_package(tmp_path / "game", files)
    checked = prepare_mod_update(folder, tmp_path / "game", entries=parse_archive_pamt(pamt))
    assert not checked.can_update and checked.status == "conflict"
    assert any(str(original.spec.item_key) in message for message in checked.conflicts)


def test_changed_reference_and_modified_mod_payload_are_blocked(tmp_path):
    from cdmw.core.mod_compatibility import digest
    files = current_files()
    reference = "character/reference.pac"
    files[reference] = b"original reference"
    folder = tmp_path / "mod"
    (folder / "character").mkdir(parents=True)
    payload = folder / "character/new.pac"
    payload.write_bytes(b"authored mesh")
    evidence = compatibility_from_payloads({"character/new.pac": payload.read_bytes()}, {"character/new.pac": None},
        dependencies=({"path": reference, "sha256": digest(files[reference])},))
    write_compatibility(folder, evidence)
    pamt = build_package(tmp_path / "game", files)
    assert prepare_mod_update(folder, tmp_path / "game", entries=parse_archive_pamt(pamt)).can_update
    files[reference] = b"game update reference"
    pamt = build_package(tmp_path / "game", files)
    checked = prepare_mod_update(folder, tmp_path / "game", entries=parse_archive_pamt(pamt))
    assert not checked.can_update and (reference, "dependency_changed") in checked.comparisons
    payload.write_bytes(b"manually changed mesh")
    checked = prepare_mod_update(folder, tmp_path / "game", entries=parse_archive_pamt(pamt))
    # The record is bound to the exported bytes, so an edited payload has none and is refused.
    assert not checked.can_update and any("character/new.pac" in message for message in checked.conflicts)


def test_input_change_during_export_prevents_publication(tmp_path, monkeypatch):
    from cdmw.services import archive_overlay_package_service
    _original, _snapshot, entries, folder = exported(tmp_path)
    checked = prepare_mod_update(folder, tmp_path / "game", entries=entries)
    before_game = fingerprint(tmp_path / "game")
    write = archive_overlay_package_service.export_archive_overlay_package
    def change_source_after_staging(*args, **kwargs):
        result = write(*args, **kwargs)
        with (folder / "manifest.json").open("a", encoding="utf-8") as stream:
            stream.write("\n")
        return result
    monkeypatch.setattr(archive_overlay_package_service, "export_archive_overlay_package", change_source_after_staging)
    with pytest.raises((ValueError, RuntimeError), match="[Ss]ource.*changed|[Ss]ource.*stale"):
        export_updated_mod(checked, tmp_path / "updated")
    assert not (tmp_path / "updated").exists()
    assert fingerprint(tmp_path / "game") == before_game


def test_oversized_originals_remain_unknown(tmp_path, monkeypatch):
    from cdmw.core import mod_compatibility
    monkeypatch.setattr(mod_compatibility, "MAX_FILE_BYTES", 3)
    monkeypatch.setattr(mod_compatibility, "MAX_BASELINE_BYTES", 4)
    evidence = compatibility_from_payloads({"a.pac": b"mod", "b.pac": b"mod", "c.pac": b"mod"},
        {"a.pac": b"1234", "b.pac": b"123", "c.pac": b"12"})
    assert evidence.originals == {"b.pac": b"123"}
    assert [row["baseline_known"] for row in evidence.files] == [False, True, False]


@pytest.mark.parametrize("manager", ("DMM", "CDUMM"))
def test_adding_to_existing_mod_keeps_original_game_baseline(tmp_path, manager):
    from cdmw.services.new_item_mod_base import build_mod_base_snapshot
    from cdmw.services.new_item_service import NewItemService
    original, snapshot, entries, folder = exported(tmp_path, manager)
    service = NewItemService()
    base = build_mod_base_snapshot(service, snapshot, folder, read_entry=snapshot.provenance.reader)
    second = service.plan(replace(spec("SecondItem"), item_key=original.spec.item_key + 100, recipes=()), base)
    service.export_loose(second, folder, manager=manager)
    checked = prepare_mod_update(folder, tmp_path / "game", entries=entries)
    assert checked.status == "unchanged" and checked.can_update, checked.conflicts
    files = payloads(folder)
    body, head = snapshot.iteminfo.payload_entry.path, snapshot.iteminfo.header_entry.path
    ids = {row.row_id for row in parse_pabgh_table(files[head], payload=files[body]).rows}
    assert {original.spec.item_key, second.spec.item_key} <= ids


def test_comparison_resolves_shared_tables_once_and_preserves_archive_order(tmp_path, monkeypatch):
    from cdmw.services.mod_update_service import _reader_context
    _service, _snapshot, entries = setup_game(tmp_path)
    root = (tmp_path / "game").resolve()
    original = entries[0]
    first_table = original.pamt_path.with_name("1.pamt")
    first_table.write_bytes(b"first index")
    first = replace(original, pamt_path=first_table)
    catalogue = [first, *([original] * 8192)]
    resolved = []
    resolve = Path.resolve

    def count_resolve(path, *args, **kwargs):
        if path.suffix == ".pamt":
            resolved.append(path)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", count_resolve)
    progress = []
    tracker, _hashes, _loose, current = _reader_context(root, catalogue,
        lambda entry: entry.pamt_path.name.encode(), None, lambda *args: progress.append(args))
    assert resolved == [first_table, original.pamt_path]
    assert current(original.path.lower()) == b"1.pamt"
    assert [update[0] for update in progress] == [0, 4096, 8192, len(catalogue)]
    assert all(update[1] == len(catalogue) for update in progress)
    # A cached table decision still pins every table, including a lower-priority one.
    original.pamt_path.write_bytes(b"changed index")
    with pytest.raises(ValueError, match="Source changed"):
        tracker.capture().validate()


def test_comparison_can_cancel_while_preparing_large_lookup(tmp_path):
    from cdmw.services.mod_update_service import _reader_context
    _service, _snapshot, entries = setup_game(tmp_path)
    stop = threading.Event()
    progress = []

    def cancel(current, total, detail):
        progress.append(current)
        stop.set()

    with pytest.raises(RunCancelled):
        _reader_context((tmp_path / "game").resolve(), [entries[0]] * 10000, None, stop, cancel)
    assert progress == [0]


def test_comparison_task_reports_measured_stages(tmp_path):
    from cdmw.workers.mod_update_workers import mod_update_scan_task
    _plan, _snapshot, _entries, folder = exported(tmp_path)
    progress = []
    checked = mod_update_scan_task(folder, tmp_path / "game")(
        lambda _message: None, lambda *args: progress.append(args), threading.Event())
    assert checked.can_update, checked.conflicts
    for prefix in ("Reading archive indexes:", "Preparing the game file lookup", "Comparing files:"):
        measured = [(current, total) for current, total, detail in progress if detail.startswith(prefix)]
        assert measured and all(0 <= current <= total and total > 0 for current, total in measured)
    assert any(current == total > 0 and detail == "File comparison complete." for current, total, detail in progress)
    assert progress[-1] == (0, 0, "Verifying the game build and compared data...")


def test_dlc_layer_candidates_and_operations_file_survive_update(tmp_path):
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE
    from cdmw.services.mod_update_service import _reader_context

    original, _snapshot, entries, folder = exported(tmp_path, "DMM")
    ops_payload = json.dumps({
        "format": 3,
        "modinfo": {"title": "Ops", "requires_dlc": True},
        "targets": [{"file": "storeinfo.pabgb", "intents": []}],
    }, indent=2) + "\n"
    (folder / OPERATIONS_FILE).write_text(ops_payload, encoding="utf-8")

    # Verify _reader_context prefers higher DLC layer over base even when base appears first.
    probe_game = tmp_path / "probe-game"
    base_pamt = build_package(probe_game, {"character/shared.pac": b"base-bytes"})
    dlc_pamt = build_package(probe_game / "dlc" / "dlc_01", {"character/shared.pac": b"dlc-bytes"})
    mixed_entries = [*parse_archive_pamt(base_pamt), *parse_archive_pamt(dlc_pamt)]
    _tr, _h, _l, cur = _reader_context(probe_game.resolve(), mixed_entries, None, None)
    assert cur("character/shared.pac") == b"dlc-bytes"

    # Full update retains OPERATIONS_FILE in staging & result.metadata_files.
    plan = prepare_mod_update(folder, tmp_path / "game", entries=entries)
    assert any(name == OPERATIONS_FILE for name, _data in plan.operations_files)
    assert any(path.name == OPERATIONS_FILE for path, _digest in plan.loose_hashes)
    updated = export_updated_mod(plan, tmp_path / "updated-ops")
    assert OPERATIONS_FILE in updated.metadata_files
    assert (updated.package_root / OPERATIONS_FILE).read_text(encoding="utf-8") == ops_payload
