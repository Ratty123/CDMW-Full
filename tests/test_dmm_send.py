"""Send to DMM writes a new item into DMM's mods folder without touching foreign folders."""
import json

import pytest

from cdmw.services.dmm_send import destination, dmm_mods_folder, find_dmm, send_plan
from tests.test_new_item_compact_dlc import setup, spec


def _dmm(tmp_path, mods_path=None):
    install = tmp_path / "DMM"
    install.mkdir()
    (install / "DMM.exe").write_bytes(b"MZ")
    mods = install / "mods" if mods_path is None else mods_path
    mods.mkdir(parents=True, exist_ok=True)
    if mods_path is not None:
        (install / "config.json").write_text(json.dumps({"modsPath": str(mods_path)}), encoding="utf-8")
    return install, mods


def test_dmm_folder_comes_from_its_own_config_and_must_hold_dmm_exe(tmp_path):
    install, mods = _dmm(tmp_path, tmp_path / "elsewhere" / "mods")
    assert find_dmm(str(install)) == install
    assert dmm_mods_folder(install) == mods
    with pytest.raises(ValueError, match="DMM.exe"):
        dmm_mods_folder(tmp_path / "elsewhere")


def test_a_folder_cdmw_did_not_write_is_never_replaced(tmp_path):
    _install, mods = _dmm(tmp_path)
    (mods / "Frost").mkdir()
    (mods / "Frost" / "manifest.json").write_text(json.dumps({"generator": "Someone else"}), encoding="utf-8")
    with pytest.raises(ValueError, match="CDMW did not write"):
        destination(mods, "Frost")
    assert destination(mods, "Ember") == (mods / "Ember", False)


def test_send_writes_the_dmm_mod_and_a_resend_replaces_only_cdmws_copy(tmp_path):
    service, snapshot = setup(tmp_path)
    plan = service.plan(spec("CompactOwned"), snapshot, capture_independent=True)
    _install, mods = _dmm(tmp_path)
    first = send_plan(plan, mods, "Frost blade", service=service)
    assert first.folder == mods / "Frost blade" and not first.replaced
    assert (first.folder / "0036" / "0.pamt").is_file()
    assert json.loads((first.folder / "manifest.json").read_text(encoding="utf-8"))["manager_targets"] == ["dmm"]
    (first.folder / "stale.txt").write_text("from the earlier send", encoding="utf-8")
    second = send_plan(plan, mods, "Frost blade", service=service)
    assert second.replaced and not (second.folder / "stale.txt").exists()
    assert sorted(path.name for path in mods.iterdir()) == ["Frost blade"]
    assert not any(path.name.startswith(".cdmw-send-") for path in mods.parent.iterdir())


@pytest.mark.parametrize("existing", [False, True])
def test_send_preserves_a_competing_export_during_staging(tmp_path, monkeypatch, existing):
    service, snapshot = setup(tmp_path)
    plan_a = service.plan(spec("First"), snapshot, capture_independent=True)
    plan_b = service.plan(spec("Second"), snapshot, capture_independent=True)
    _, mods = _dmm(tmp_path)
    target = mods / "Collection"
    if existing:
        send_plan(plan_a, mods, "Collection", service=service)
    actual_export = service.export_loose
    competitor = {}

    def overlapping_export(_service, *args, **kwargs):
        result = actual_export(*args, **kwargs)
        assert target.exists() == existing
        actual_export(plan_b, target, manager="DMM", replace_existing=existing)
        competitor["bytes"] = (target / "0036/0.paz").read_bytes()
        return result

    monkeypatch.setattr(type(service), "export_loose", overlapping_export)
    with pytest.raises((ValueError, FileExistsError)):
        send_plan(plan_a, mods, "Collection", service=service)
    assert competitor["bytes"] == (target / "0036/0.paz").read_bytes()


def test_resend_checks_the_approved_mod_before_staging(tmp_path):
    from cdmw.services.mod_output_revision import output_revision

    service, snapshot = setup(tmp_path)
    plan = service.plan(spec("First"), snapshot, capture_independent=True)
    _, mods = _dmm(tmp_path)
    target = send_plan(plan, mods, "Collection", service=service).folder
    revision = output_revision(target, exists=True)
    payload = target / "0036/0.paz"
    payload.write_bytes(b"edited in another tool")
    with pytest.raises(ValueError, match="changed"):
        send_plan(plan, mods, "Collection", service=service, approved_revision=revision)
    assert payload.read_bytes() == b"edited in another tool"


def test_package_batch_preserves_a_late_destination_before_recording_ids(tmp_path, monkeypatch):
    from cdmw.services import dmm_send
    from tests.support.game_fixtures import packages

    root, files = packages(tmp_path)
    _, mods = _dmm(tmp_path)
    target = mods / "Collection"
    def progress(_value, _total, detail):
        if detail.startswith("Writing the DMM mod"):
            target.mkdir()
            (target / "manifest.json").write_text(json.dumps({"generator": dmm_send._CDMW_GENERATOR}))
            (target / "saved.txt").write_text("newer mod")

    monkeypatch.setattr(dmm_send, "_keep_identities", lambda *_args: pytest.fail("stale send recorded identities"))
    with pytest.raises(ValueError, match="changed"):
        dmm_send.send_item_packages(files, root, mods, "Collection", on_progress=progress)
    assert (target / "saved.txt").read_text() == "newer mod"


def test_a_resend_never_leaves_the_previous_version_in_dmms_mods_folder(tmp_path, monkeypatch):
    service, snapshot = setup(tmp_path)
    plan = service.plan(spec("CompactOwned"), snapshot, capture_independent=True)
    _install, mods = _dmm(tmp_path)
    send_plan(plan, mods, "Frost blade", service=service)
    # DMM can hold a file of the old mod open, so deleting the backup in place may fail.
    import cdmw.core.atomic_file as atomic_file
    monkeypatch.setattr(atomic_file.shutil, "rmtree", lambda *args, **kwargs: None)
    send_plan(plan, mods, "Frost blade", service=service)
    assert sorted(path.name for path in mods.iterdir()) == ["Frost blade"]


def test_several_packages_go_to_dmm_as_one_composed_mod(tmp_path):
    from cdmw.services.dmm_send import send_item_packages
    from tests.support.game_fixtures import game_bytes, packages
    root, files = packages(tmp_path)
    before = game_bytes(root)
    _install, mods = _dmm(tmp_path)
    steps = []
    result = send_item_packages(files, root, mods, "Two items", on_progress=lambda value, total, detail: steps.append(value))
    assert result.folder == mods / "Two items" and not result.replaced
    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    overrides = manifest["overrides"]
    # One copy of each shared table, carrying both items, rather than two mods that hide each other.
    assert len(overrides) == len(set(overrides))
    assert "gamedata/binarystaticinfo__/bin/iteminfo.staticinfobody" in overrides
    # DMM reads every .json in a mod folder as a mod; only what DMM needs is shipped.
    shipped = {p.relative_to(result.folder).as_posix() for p in result.folder.rglob("*") if p.is_file()}
    # No texture registry: DMM registers new textures itself and flags a shipped one.
    assert shipped == {"0036/0.pamt", "0036/0.paz", "manifest.json", "modinfo.json",
                                         "CDMW items - shops and groups.json"}
    # Shops and groups go as additions DMM applies to base and DLC rows, not as table copies.
    operations = json.loads((result.folder / "CDMW items - shops and groups.json").read_text(encoding="utf-8"))
    ops = {target["file"]: target["intents"] for target in operations["targets"]}
    assert operations["format"] == 3 and ops["storeinfo.pabgb"]
    assert all(intent["op"] == "array_append" for intent in ops["storeinfo.pabgb"])
    assert not any("storeinfo" in path or "itemgroupinfo" in path for path in overrides)
    # Nothing in the game folder changes; the item identities are kept in the CDMW folder (decision 46).
    assert game_bytes(root) == before
    assert not (root / ".cdmw").exists()
    from cdmw.services.game_records import registry_path
    assert registry_path(root).is_file()
    assert steps == sorted(steps) and steps[-1] == 100
    again = send_item_packages(files, root, mods, "Two items")
    assert again.replaced


def test_a_later_send_keeps_every_item_key(tmp_path):
    from cdmw.services.dmm_send import send_item_packages
    from cdmw.services.independent_item_install import load_registry
    from cdmw.services.independent_item_package import read_package
    from tests.support.game_fixtures import packages
    root, files = packages(tmp_path, count=3)
    _install, mods = _dmm(tmp_path)
    send_item_packages(files, root, mods, "CDMW items")
    first = {identity: row["values"] for identity, row in load_registry(root)["items"].items()}
    # Dropping the first item and reordering the rest must not renumber them.
    send_item_packages(tuple(reversed(files[1:])), root, mods, "CDMW items")
    second = {identity: row["values"] for identity, row in load_registry(root)["items"].items()}
    for path in files[1:]:
        identity = read_package(path).identity
        assert second[identity] == first[identity]


def test_an_overlay_from_an_earlier_version_does_not_block_sending_to_dmm(tmp_path):
    # Moved from the removed virtual-loader tests: an older CDMW's overlay install in
    # the game must not stop the live composition that Send to DMM uses.
    from cdmw.services.virtual_loader_composition import compose_packages
    from tests.support.game_fixtures import packages
    from tests.support.item_install import prepare_install
    from tests.test_archive_overlay_manager import Backups
    root, files = packages(tmp_path)
    Backups(tmp_path).apply(prepare_install(files[:1], root).preparation)
    resolved, composed, _flags, _pathc = compose_packages(files, (), root)
    assert len(resolved.registry['items']) == 2 and composed


def test_send_plan_loose_files_writes_exposed_dmm_mod(tmp_path):
    service, snapshot = setup(tmp_path)
    plan = service.plan(spec("CompactOwned"), snapshot, capture_independent=True)
    _install, mods = _dmm(tmp_path)
    result = send_plan(plan, mods, "Frost loose", service=service, loose_files=True)
    assert result.folder == mods / "Frost loose"
    assert not (result.folder / "0036").exists()
    assert not (result.folder / "meta" / "0.pathc").exists()
    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["structure"] == "game_relative" and manifest["kind"] == "archive_loose_mod"
    assert (result.folder / "gamedata" / "binarystaticinfo__" / "bin" / "iteminfo.staticinfobody").is_file()
    assert (result.folder / "CDMW items - shops and groups.json").is_file()


def test_write_operations_preserves_requires_dlc_and_plain_copy_updates_dds(tmp_path):
    from cdmw.services.dmm_send import OPERATIONS_FILE, _plain_copy, write_operations

    out = tmp_path / "mod"
    out.mkdir()
    target = [{"file": "storeinfo.pabgb", "intents": [{"op": "array_append", "key": 1, "field": "stock_data_list", "new": {"value": {"raw_q": 9001, "raw_d": 3}}}]}]
    write_operations(out, "First", target, owned_items=(9001,), requires_dlc=True)
    doc1 = json.loads((out / OPERATIONS_FILE).read_text(encoding="utf-8"))
    assert doc1["modinfo"]["requires_dlc"] is True

    target2 = [{"file": "storeinfo.pabgb", "intents": [{"op": "array_append", "key": 1, "field": "stock_data_list", "new": {"value": {"raw_q": 9002, "raw_d": 4}}}]}]
    write_operations(out, "Second", target2, owned_items=(9002,), requires_dlc=False)
    doc2 = json.loads((out / OPERATIONS_FILE).read_text(encoding="utf-8"))
    assert doc2["modinfo"]["requires_dlc"] is True

    # Build a 4x4 BC1 DDS with 1 mip whose dwReserved1 mip size is zeroed out (stale partial sizes).
    import struct
    dds_header = bytearray(128)
    dds_header[:4] = b"DDS "
    struct.pack_into("<IIIIIII", dds_header, 4, 124, 0x1007, 4, 4, 8, 0, 1)
    # dwReserved1 at 32..76 left all zeros; pfFlags at 80 (FOURCC=0x4), FourCC='DXT1' at 84
    struct.pack_into("<III", dds_header, 76, 32, 0x4, int.from_bytes(b"DXT1", "little"))
    stale_dds = bytes(dds_header) + b"\xab" * 8
    updated = _plain_copy("ui/icon/test_icon.dds", stale_dds)
    assert updated != stale_dds and updated[76:] == stale_dds[76:]
    assert struct.unpack_from("<II", updated, 32) != (0, 0)
