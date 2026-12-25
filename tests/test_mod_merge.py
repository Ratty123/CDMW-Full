"""Folder composition uses real exported payloads and never touches its sources."""
from dataclasses import replace
import hashlib
import json
import threading

import pytest

from cdmw.core.iteminfo_row import parse_iteminfo_row
from cdmw.core.paloc_format import parse_paloc
from cdmw.core.pathc_format import PathcTable, encode_pathc, parse_pathc, register_dds
from cdmw.core.storeinfo_table import parse_store_table
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.new_item.spec import Placement, PlacementKind, UNLIMITED_STOCK
from cdmw.services.mod_merge_service import export_merged_mod, prepare_mod_merge
from cdmw.services.new_item_mod_base import build_mod_base_snapshot, mod_folder_payloads
from tests.test_new_item_provenance import setup_game, spec
from tests.new_item_service_write_tests import _fake_dds


def fingerprint(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def test_combine_folder_picker_retains_named_rows_and_real_paths(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from unittest.mock import Mock

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog
    from cdmw.ui.new_item.mod_merge_dialog import ModMergeDialog
    from cdmw.ui.new_item.rust_ui_document import PresentationDocument

    app = QApplication.instance() or QApplication([])
    lookup = SimpleNamespace(completed=Mock(), failed=Mock(), cancel=Mock(), request_shutdown=Mock())
    controller = SimpleNamespace(create_lookup_lane=lambda: lookup, busy_changed=Mock(), busy=False)
    dialog = ModMergeDialog(controller, game_root=str(tmp_path / "game"), embedded=True)
    first, second = tmp_path / "First mod", tmp_path / "Second mod"
    first.mkdir()
    second.mkdir()
    choices = iter((str(first), str(second), str(first)))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: next(choices))
    try:
        dialog.add_button.click()
        assert dialog._folder_paths() == (str(first.resolve()),)
        assert not dialog.scan_button.isEnabled()
        dialog.add_button.click()
        dialog.add_button.click()  # Re-selecting the first folder does not duplicate it.
        assert dialog._folder_paths() == (str(first.resolve()), str(second.resolve()))
        assert dialog.scan_button.isEnabled()
        assert dialog.folder_count.text() == "2 folders added."

        node = PresentationDocument().widget(dialog.folders, force=True)
        cells = [row["cells"][0] for row in node["props"]["rows"]]
        assert [cell["text"] for cell in cells] == ["First mod", "Second mod"]
        assert [cell["tooltip"] for cell in cells] == [str(first.resolve()), str(second.resolve())]
        dialog.folders.setCurrentRow(0)
        dialog.remove_button.click()
        assert dialog._folder_paths() == (str(second.resolve()),)
        assert not dialog.scan_button.isEnabled()
    finally:
        dialog.reject()
        dialog.deleteLater()
        app.processEvents()


def make_mods(tmp_path, *, current=True, shop=False, same_key=False):
    service, snapshot, entries = setup_game(tmp_path, current=current)
    plans, folders = [], []
    for index, manager in enumerate(("CDUMM", "DMM")):
        item = replace(spec("First" if index == 0 else "Second"),
                       item_key=1990000 + (0 if same_key else index * 100), recipes=() if current else None)
        if shop:
            item = replace(item, placement=Placement(PlacementKind.INSERT, "Store_Camp_Equipment", stock_count=UNLIMITED_STOCK))
        plan = service.plan(item, snapshot)
        folder = tmp_path / item.internal_name
        service.export_loose(plan, folder, manager=manager)
        plans.append(plan)
        folders.append(folder)
    return service, snapshot, entries, plans, folders


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('repeated_base', [False, True])
def test_generated_icon_mods_merge_through_flat_registry_route(tmp_path, reverse, repeated_base, monkeypatch):
    from cdmw.core.item_icon_addition import NewItemIcon, icon_string_for_stem, icon_target_path
    from cdmw.core.item_icon_registry import ICON_REGISTRY_PATH, parse_icon_registry, registered_icon_names
    from cdmw.core.stringinfo_table import stringinfo_key
    from cdmw.domain.new_item.spec import IconSource

    if repeated_base:
        import tests.test_new_item_provenance as provenance
        fixture_files = provenance.current_files()
        fixture_files[ICON_REGISTRY_PATH] += (
            b'<Texture Name="ItemIcon_Prefab_CD_PHM_01_SWORD_0109" '
            b'FileName="UI/texture/icon/ItemIcon_Prefab_CD_PHM_01_SWORD_0109.dds" '
            b'Type="Image" GetRect="0,0,256,256"/>\r\n')
        monkeypatch.setattr(provenance, 'current_files', lambda: dict(fixture_files))
    service, snapshot, entries = setup_game(tmp_path)
    baseline_rows = parse_icon_registry(snapshot.payload(ICON_REGISTRY_PATH)).textures
    folders, names = [], []
    for index, manager in enumerate(('CDUMM', 'DMM')):
        choice = replace(spec(f'Icon{index}'), item_key=1990000 + index * 100,
                         stem=f'cd_phm_01_sword_{9109 + index}', recipes=(), icon=IconSource.GENERATED)
        name = icon_string_for_stem(choice.stem)
        icon = NewItemIcon(name, stringinfo_key(name), icon_target_path(name), _fake_dds(), None, None)
        plan = service.plan(choice, snapshot, icon=icon)
        folder = tmp_path / choice.internal_name
        service.export_loose(plan, folder, manager=manager)
        folders.append(folder)
        names.append(name)
    original = {root: fingerprint(root) for root in [tmp_path / 'game', *folders]}
    merged = prepare_mod_merge(tuple(reversed(folders)) if reverse else folders, tmp_path / 'game', entries=entries)
    assert not merged.conflicts, merged.conflicts
    result = export_merged_mod(merged, tmp_path / 'combined')
    data = payloads(result.package_root)
    assert set(names) <= set(registered_icon_names(data[ICON_REGISTRY_PATH]))
    assert data[ICON_REGISTRY_PATH].startswith(b'\xef\xbb\xbf')
    inherited = [row for row in parse_icon_registry(data[ICON_REGISTRY_PATH]).textures if row.name not in names]
    assert inherited == list(baseline_rows)
    assert all(icon_target_path(name) in data for name in names)
    assert all(fingerprint(root) == before for root, before in original.items())


def payloads(folder):
    return {path: value.read_bytes() for path, value in mod_folder_payloads(folder).items()}


@pytest.mark.parametrize("current", (False, True))
def test_independent_item_mods_merge_into_readable_dmm(tmp_path, current):
    service, snapshot, entries, plans, folders = make_mods(tmp_path, current=current, shop=True)
    original = {root: fingerprint(root) for root in [tmp_path / "game", *folders]}
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert not plan.conflicts, plan.conflicts
    result = export_merged_mod(plan, tmp_path / "combined")
    from cdmw.core.mod_export_history import HISTORY_FILES, mod_metadata_path

    assert not any((result.package_root / name).exists() for name in (*HISTORY_FILES, "meta/0.papgt"))
    assert mod_metadata_path(result.package_root, "new-item.json").is_file()
    files = payloads(result.package_root)
    body_path, head_path = snapshot.iteminfo.payload_entry.path, snapshot.iteminfo.header_entry.path
    rows = {row.row_id: parse_iteminfo_row(files[body_path][start:end]).string_key
            for row, start, end in parse_pabgh_table(files[head_path], payload=files[body_path]).row_spans(len(files[body_path]))}
    for item in plans:
        assert rows[item.spec.item_key] == item.spec.internal_name
        language_path = snapshot.paloc_entries["eng"].path
        assert parse_paloc(files[language_path]).index()[item.spec.name_key].text == item.spec.internal_name
    shops = parse_store_table(files[snapshot.storeinfo.payload_entry.path], files[snapshot.storeinfo.header_entry.path],
                              layout="current" if current else "legacy")
    camp = next(shop for shop in shops if shop.name == "Store_Camp_Equipment")
    # DMM exports add items to shops as operations beside the archive, not as table rows;
    # the merged mod must carry both kinds.
    from cdmw.services.dmm_send import OPERATIONS_FILE, _operation_item
    operations = result.package_root / OPERATIONS_FILE
    targets = json.loads(operations.read_text(encoding="utf-8"))["targets"] if operations.is_file() else []
    operated = {_operation_item(intent) for target in targets for intent in target["intents"]}
    assert all(camp.entries_for(item.spec.item_key) or item.spec.item_key in operated for item in plans)
    assert len({entry.order_index for entry in camp.entries}) == len(camp.entries)
    for root, before in original.items():
        assert fingerprint(root) == before
    combined = build_mod_base_snapshot(service, snapshot, result.package_root, read_entry=snapshot.provenance.reader)
    third = service.plan(replace(spec("Third"), item_key=1990300), combined)
    assert all(str(item.spec.item_key) in {str(row.row_id) for row, _, _ in
        parse_pabgh_table(third.loose_files[head_path], payload=third.loose_files[body_path]).row_spans(len(third.loose_files[body_path]))}
        for item in plans)


@pytest.mark.parametrize("metadata", ["manifest.json", "modinfo.json", None])
def test_archive_merge_keeps_all_shop_and_group_rows_for_one_item(tmp_path, metadata):
    from cdmw.services.dmm_send import OPERATIONS_FILE, _operation_item, write_operations
    from cdmw.core.dmm_item_fields import stock_value
    from tests.compact_item_fixtures import stock

    _, _, entries, _, folders = make_mods(tmp_path)
    if metadata:
        path = folders[1] / metadata  # only mods from older versions hold a modinfo.json
        details = json.loads(path.read_text()) if path.is_file() else {}
        path.write_text(json.dumps(dict(details, requires_dlc=True)), encoding="utf-8")
    for folder, key in zip(folders, [6600, 6601]):
        shop = {"op": "array_append", "key": key, "field": "stock_data_list",
                "new": stock_value(stock(key, 1990000, index=5))}
        group = {"op": "array_append", "key": key, "field": "item_info_list", "new": 1990000}
        write_operations(folder, "Extra stock", [{"file": "storeinfo.pabgb", "intents": [shop]},
                                                 {"file": "itemgroupinfo.pabgb", "intents": [group]}])
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert not plan.conflicts
    out = export_merged_mod(plan, tmp_path / "combined").package_root
    operations = json.loads((out / OPERATIONS_FILE).read_text())
    assert len(operations["targets"]) == 2
    for target in operations["targets"]:
        assert [i["key"] for i in target["intents"] if _operation_item(i) == 1990000] == [6600, 6601]
    for info in (operations["modinfo"], json.loads((out / "manifest.json").read_text()),
                 json.loads((out / "modinfo.json").read_text())):
        assert info.get("requires_dlc", False) == bool(metadata)


def test_duplicate_item_identity_blocks_export_and_names_the_record(tmp_path):
    _service, _snapshot, entries, _plans, folders = make_mods(tmp_path, same_key=True)
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert any("1990000" in issue and "Second" in issue for issue in plan.conflicts), plan.conflicts
    with pytest.raises(ValueError, match="reported conflicts"):
        export_merged_mod(plan, tmp_path / "blocked")
    assert not (tmp_path / "blocked").exists()


def test_conflicting_duplicate_icon_names_block_generic_export(tmp_path):
    from cdmw.core.item_icon_registry import ICON_REGISTRY_PATH
    from tests.test_item_icon_registry import registry
    _service, _snapshot, entries, _plans, folders = make_mods(tmp_path)
    path = folders[0] / ICON_REGISTRY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(registry('Shared', 'shared').replace(b'icon/shared.dds', b'icon/different.dds'))
    original = {root: fingerprint(root) for root in [tmp_path / 'game', *folders]}
    merged = prepare_mod_merge(folders, tmp_path / 'game', entries=entries)
    assert any('duplicate icon name' in issue for issue in merged.conflicts)
    with pytest.raises(ValueError, match='reported conflicts'):
        export_merged_mod(merged, tmp_path / 'blocked')
    assert not (tmp_path / 'blocked').exists()
    assert all(fingerprint(root) == before for root, before in original.items())


def test_colliding_generated_recipe_ids_require_resolution(tmp_path, monkeypatch):
    # Mods built before per-item record blocks all started at 1990000; merging two of
    # them must still report the clash.
    import cdmw.domain.new_item.allocation as allocation
    monkeypatch.setattr(allocation, "owned_record_block", lambda _item_key: range(0))
    service, snapshot, entries, _plans, folders = make_mods(tmp_path)
    for index, folder in enumerate(folders):
        plan = service.plan(replace(spec(folder.name), item_key=1990000 + index * 100), snapshot)
        service.export_loose(plan, folder, manager="CDUMM" if index == 0 else "DMM")
    merged = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert any("multichangeinfo" in issue and "1990000" in issue for issue in merged.conflicts)


def test_separately_built_items_no_longer_share_generated_record_ids(tmp_path):
    # Two items built into separate mods each took DropSetInfo/MultiChangeInfo 1990000,
    # and DMM mounted only one of the mods. Each item now owns a block of its own.
    service, snapshot, entries, _plans, folders = make_mods(tmp_path)
    for index, folder in enumerate(folders):
        plan = service.plan(replace(spec(folder.name), item_key=1990000 + index * 100), snapshot)
        service.export_loose(plan, folder, manager="DMM")
    merged = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert not any("multichangeinfo" in issue or "dropsetinfo" in issue for issue in merged.conflicts), merged.conflicts


def test_selected_parent_mod_supplies_a_recorded_baseline_in_either_order(tmp_path):
    service, snapshot, entries, plans, folders = make_mods(tmp_path)
    inherited = build_mod_base_snapshot(service, snapshot, folders[0], read_entry=snapshot.provenance.reader)
    dependent = service.plan(replace(spec("Dependent"), item_key=1990200), inherited)
    folder = tmp_path / "dependent"
    service.export_loose(dependent, folder, manager="DMM")
    for chosen in ((folders[0], folder), (folder, folders[0])):
        plan = prepare_mod_merge(chosen, tmp_path / "game", entries=entries)
        assert not plan.conflicts, plan.conflicts
        data = {path: data for path, data, _ in plan.files}
        body, head = snapshot.iteminfo.payload_entry.path, snapshot.iteminfo.header_entry.path
        keys = {row.row_id for row, _, _ in parse_pabgh_table(data[head], payload=data[body]).row_spans(len(data[body]))}
        assert {plans[0].spec.item_key, dependent.spec.item_key} <= keys


def test_every_item_of_one_sitting_records_the_recipe_tables_it_was_made_from(tmp_path):
    from cdmw.services.new_item_service import _snapshot_view

    service, snapshot, entries = setup_game(tmp_path, current=True)
    folders = []
    for index, name in enumerate(("First", "Second")):
        # Each request plans on its own view; the second must not lean on what the first one read.
        item = replace(spec(name), item_key=1990000 + index * 100, recipes=None)
        plan = service.plan(item, _snapshot_view(snapshot))
        recorded = {row["path"] for row in plan.manifest["sources"]}
        assert {request.entry.path for request in plan.patches} <= recorded
        assert any("dropsetinfo" in path for path in recorded)
        folders.append(tmp_path / name)
        service.export_loose(plan, folders[-1], manager="DMM")
    merged = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert not merged.conflicts, merged.conflicts


def test_missing_or_wrong_recorded_baseline_is_reported(tmp_path):
    _service, _snapshot, entries, _plans, folders = make_mods(tmp_path)
    from cdmw.core.mod_export_history import mod_metadata_path
    manifest_path = mod_metadata_path(folders[0], "new-item.json")
    assert not manifest_path.is_relative_to(folders[0])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for digest in (None, "a" * 64):
        edited = dict(manifest, sources=[] if digest is None else [dict(row, sha256=digest) for row in manifest["sources"]])
        manifest_path.write_text(json.dumps(edited))
        plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
        reason = "does not say which version" if digest is None else "was made from another version"
        assert any(f"{folders[0].name} {reason}" in issue for issue in plan.conflicts), plan.conflicts


def test_a_table_only_one_mod_changes_needs_no_recorded_version(tmp_path):
    _service, _snapshot, entries, _plans, folders = make_mods(tmp_path)
    from cdmw.core.mod_export_history import mod_metadata_path

    manifest_path = mod_metadata_path(folders[0], "new-item.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_path.write_text(json.dumps(dict(manifest, sources=[])))
    textures = tmp_path / "textures"
    (textures / "character/texture").mkdir(parents=True)
    (textures / "character/texture/other.dds").write_bytes(b"DDS other")
    before = payloads(folders[0])
    merged = prepare_mod_merge([folders[0], textures], tmp_path / "game", entries=entries)
    assert not merged.conflicts, merged.conflicts
    written = {path: data for path, data, _flags in merged.files}
    tables = [path for path in before if path.endswith((".staticinfobody", ".staticinfoheader"))]
    assert tables and all(written[path] == before[path] for path in tables)
    assert written["character/texture/other.dds"] == b"DDS other"


def texture_mod(folder, path, registry):
    folder.mkdir()
    dds = _fake_dds(4, 4)
    target = folder / path
    target.parent.mkdir(parents=True)
    target.write_bytes(dds)
    (folder / "meta").mkdir()
    (folder / "meta/0.pathc").write_bytes(encode_pathc(register_dds(registry, path, dds)))
    (folder / "new-item.json").write_text(json.dumps({"texture_registry": [path]}))


def test_texture_registrations_are_combined_and_sources_preserved(tmp_path):
    _service, _snapshot, entries = setup_game(tmp_path)
    registry = PathcTable(0, 148, (), (), (), b"")
    (tmp_path / "game/meta/0.pathc").write_bytes(encode_pathc(registry))
    paths = ("character/texture/first.dds", "character/texture/second.dds")
    folders = [tmp_path / "first", tmp_path / "second"]
    for folder, path in zip(folders, paths):
        texture_mod(folder, path, registry)
    originals = {folder: fingerprint(folder) for folder in [tmp_path / "game", *folders]}
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert not plan.conflicts, plan.conflicts
    result = export_merged_mod(plan, tmp_path / "combined")
    files = payloads(result.package_root)
    output_registry = parse_pathc(next(data for path, data, _flags in plan.files if path == "meta/0.pathc"))
    assert all(output_registry.find(path) is not None and files[path] == _fake_dds(4, 4) for path in paths)
    assert "meta/0.pathc" not in files and "meta/0.pathc" not in result.metadata_files
    from cdmw.services.mod_update_service import prepare_mod_update
    assert prepare_mod_update(result.package_root, tmp_path / "game", entries=entries).can_update
    assert all(fingerprint(folder) == before for folder, before in originals.items())


def test_changed_input_and_unsafe_destination_cannot_publish(tmp_path):
    _service, _snapshot, entries, _plans, folders = make_mods(tmp_path)
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert not plan.conflicts, plan.conflicts
    for destination in (folders[0], folders[0] / "child", tmp_path, tmp_path / "game/merged"):
        with pytest.raises(ValueError, match="separate"):
            export_merged_mod(plan, destination)
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "keep.txt").write_text("keep")
    with pytest.raises(ValueError, match="new or empty"):
        export_merged_mod(plan, existing)
    (folders[0] / "new-file.txt").write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        export_merged_mod(plan, tmp_path / "result")
    assert not (tmp_path / "result").exists()
    assert (existing / "keep.txt").read_text() == "keep"


def test_cancellation_after_archive_preparation_leaves_no_partial_package(tmp_path, monkeypatch):
    from cdmw.services import archive_overlay_package_service as writer
    _service, _snapshot, entries, _plans, folders = make_mods(tmp_path)
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    stop = threading.Event()
    original = writer.export_archive_overlay_package
    def cancel_after(*args, **kwargs):
        value = original(*args, **kwargs)
        stop.set()
        return value
    monkeypatch.setattr(writer, "export_archive_overlay_package", cancel_after)
    with pytest.raises(RunCancelled):
        export_merged_mod(plan, tmp_path / "result", stop_event=stop)
    assert not (tmp_path / "result").exists()
    assert not list(tmp_path.glob(".result.cdmw-stage-*"))


def test_input_change_during_export_keeps_destination_empty(tmp_path, monkeypatch):
    from cdmw.services import archive_overlay_package_service as writer
    _service, _snapshot, entries, _plans, folders = make_mods(tmp_path)
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    destination = tmp_path / "result"
    destination.mkdir()
    original = writer.export_archive_overlay_package
    def change_after(*args, **kwargs):
        value = original(*args, **kwargs)
        (folders[0] / "new-item.json").write_text("{}")
        return value
    monkeypatch.setattr(writer, "export_archive_overlay_package", change_after)
    with pytest.raises(ValueError, match="changed"):
        export_merged_mod(plan, destination)
    assert list(destination.iterdir()) == []
    assert not list(tmp_path.glob(".result.cdmw-stage-*"))


def test_unknown_file_conflicts_and_incomplete_tables_are_reported(tmp_path):
    _service, snapshot, entries, _plans, folders = make_mods(tmp_path)
    for index, folder in enumerate(folders):
        (folder / "character").mkdir(exist_ok=True)
        (folder / "character/shared.pac").write_bytes(bytes([index]))
    (folders[0] / "files" / snapshot.iteminfo.header_entry.path).unlink()
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert any("incomplete table pair" in issue for issue in plan.conflicts)
    assert any("character/shared.pac" in issue for issue in plan.conflicts)


@pytest.mark.parametrize("damage", ("undeclared", "wrong_dds", "truncated_dds", "removed"))
def test_unproven_texture_registry_changes_are_refused(tmp_path, damage):
    _service, _snapshot, entries = setup_game(tmp_path)
    baseline = register_dds(PathcTable(0, 148, (), (), (), b""), "character/texture/original.dds", _fake_dds(4, 4))
    (tmp_path / "game/meta/0.pathc").write_bytes(encode_pathc(baseline))
    folders = [tmp_path / "first", tmp_path / "second"]
    paths = [f"character/texture/{name}.dds" for name in ("first", "second")]
    for folder, path in zip(folders, paths):
        texture_mod(folder, path, baseline)
    if damage == "undeclared":
        registry = parse_pathc((folders[0] / "meta/0.pathc").read_bytes())
        registry = register_dds(registry, "character/texture/undeclared.dds", _fake_dds(4, 4))
        (folders[0] / "meta/0.pathc").write_bytes(encode_pathc(registry))
    elif damage == "wrong_dds":
        (folders[0] / paths[0]).write_bytes(_fake_dds(8, 8))
    elif damage == "truncated_dds":
        (folders[0] / paths[0]).write_bytes(_fake_dds(4, 4)[:128])
    else:
        registry = register_dds(PathcTable(0, 148, (), (), (), b""), paths[0], _fake_dds(4, 4))
        (folders[0] / "meta/0.pathc").write_bytes(encode_pathc(registry))
    plan = prepare_mod_merge(folders, tmp_path / "game", entries=entries)
    assert any("meta/0.pathc" in issue for issue in plan.conflicts), plan.conflicts


@pytest.mark.parametrize("full_record", [False, True])
def test_merge_dmm_operations_bumps_colliding_stock_index_and_preserves_requires_dlc(tmp_path, full_record):
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE
    from cdmw.services.mod_merge_service import _merge_dmm_operations

    f1, f2, staging = tmp_path / "mod1", tmp_path / "mod2", tmp_path / "staging"
    for d in (f1, f2, staging):
        d.mkdir()
    doc1 = {
        "format": 3,
        "modinfo": {"title": "M1", "requires_dlc": True},
        "targets": [{"file": "storeinfo.pabgb", "intents": [
            {"op": "array_append", "key": 6600, "field": "stock_data_list", "new": {"value": {"raw_q": 9001, "raw_d": 5}}}
        ]}],
    }
    doc2 = {
        "format": 3,
        "modinfo": {"title": "M2"},
        "targets": [{"file": "storeinfo.pabgb", "intents": [
            {"op": "array_append", "key": 6600, "field": "stock_data_list", "new": {"value": {"raw_q": 9002, "raw_d": 5}}}
        ]}],
    }
    if full_record:
        from cdmw.core.dmm_item_fields import stock_value
        from tests.compact_item_fixtures import stock
        for doc, key in ((doc1, 9001), (doc2, 9002)):
            doc["targets"][0]["intents"][0]["new"] = stock_value(stock(6600, key, index=5))
    (f1 / OPERATIONS_FILE).write_text(json.dumps(doc1), encoding="utf-8")
    (f2 / OPERATIONS_FILE).write_text(json.dumps(doc2), encoding="utf-8")
    written = _merge_dmm_operations((f1, f2), staging, "Merged")
    assert written == (OPERATIONS_FILE,)
    merged = json.loads((staging / OPERATIONS_FILE).read_text(encoding="utf-8"))
    assert merged["modinfo"]["requires_dlc"] is True
    intents = merged["targets"][0]["intents"]
    if full_record:
        assert [i["new"]["raw_d"] for i in intents] == [5, 6]
        assert [i["new"]["value"] for i in intents] == [
            doc["targets"][0]["intents"][0]["new"]["value"] for doc in (doc1, doc2)
        ]
    else:
        assert [i["new"]["value"]["raw_d"] for i in intents] == [5, 6]
