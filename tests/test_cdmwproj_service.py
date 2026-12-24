"""`.cdmwproj` workspaces on disk, the unified build and the portable archive (plan #6 M1).

Fixture games only: a loose game tree read through `LooseGameReader`, the `.cdpatch`
table fixtures of `tests/test_cdpatch_integration.py` and the Wwise fixtures of
`tests/test_audio_edit_component.py`. Nothing reads the installed game or `C:\\DMM`.
"""

from __future__ import annotations

import getpass
import json
import os
import stat
import time
import zipfile
from pathlib import Path

import pytest

from cdmw.domain.projects.project_schema import LOCAL_DIRNAME, LOCAL_GITIGNORE, PROJECT_FILE, set_priority_winner
from cdmw.services import cdmwproj_build as build
from cdmw.services import cdmwproj_service as svc
from tests.test_mesh_draft_max_path import max_path  # noqa: F401 - a fixture

PAC = "character/model/armour_a.pac"
NEW_PAC = "character/model/armour_new.pac"
VANILLA = b"VANILLA-ARMOUR-BYTES"


@pytest.fixture
def game(tmp_path: Path) -> Path:
    root = tmp_path / "game"
    target = root.joinpath(*PAC.split("/"))
    target.parent.mkdir(parents=True)
    target.write_bytes(VANILLA)
    (root / "meta").mkdir()
    (root / "meta" / "0.papgt").write_bytes(b"PAPGT")
    (root / "meta" / "0.paver").write_bytes(b"\x01\x00\x05\x00\x01\x00\x00\x00\x00\x00")
    return root


def mod_folder(root: Path, files: dict[str, bytes], *, manifest: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for path, data in files.items():
        target = root.joinpath(*path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    if manifest is not None:
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def new(tmp_path: Path, name: str = "Knight"):
    folder = tmp_path / "projects" / name.lower()
    return folder, svc.create_project(folder, name, draft_root=tmp_path / "drafts")


def leaks(data: bytes, tmp_path: Path) -> bool:
    text = data.decode("utf-8", errors="ignore").replace("\\\\", "\\")
    markers = {str(tmp_path), str(tmp_path).replace("\\", "/"), getpass.getuser()}
    return any(marker and marker in text for marker in markers)


# --------------------------------------------------------------------------- folders and isolation


def test_a_new_project_has_its_file_and_an_ignored_local_folder(tmp_path):
    folder, project = new(tmp_path)
    assert (folder / PROJECT_FILE).is_file()
    assert (folder / LOCAL_DIRNAME / ".gitignore").read_text(encoding="utf-8") == LOCAL_GITIGNORE
    assert svc.open_project(folder) == project
    assert [item.folder for item in svc.list_workspaces(tmp_path / "drafts")] == [folder.resolve()]
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x.txt").write_text("x")
    with pytest.raises(svc.ProjectServiceError, match="not empty"):
        svc.create_project(tmp_path / "busy", "Busy")


def test_a_project_inside_the_game_folder_is_refused(tmp_path, game):
    from cdmw.core import protected_roots

    protected_roots.add_game_root(game)
    try:
        with pytest.raises(svc.ProjectServiceError):
            svc.create_project(game / "projects" / "x", "Inside")
    finally:
        protected_roots._reset_for_tests()
    assert not (game / "projects").exists()


def write_saved_work(drafts: Path, mod: Path) -> None:
    drafts.mkdir(parents=True, exist_ok=True)
    (drafts / "built_mods.json").write_text(json.dumps({"format": "cdmw_mesh_editor_built_mods_v1", "mods": [
        {"id": "m1", "mod_root": str(mod), "display_name": "Knight armour", "built_at": 5.0, "project_id": "p1"}]}),
        encoding="utf-8")
    (drafts / "projects.json").write_text(json.dumps({"format": "cdmw_mesh_editor_projects_v1", "projects": [
        {"id": "p1", "name": "Knight"}]}), encoding="utf-8")


def test_a_projects_json_tag_upgrades_by_linking_with_its_paths_kept_local(tmp_path):
    drafts = tmp_path / "drafts"
    mod = mod_folder(tmp_path / "built" / "knight", {NEW_PAC: b"NEW"})
    write_saved_work(drafts, mod)
    folder = tmp_path / "projects" / "knight"
    project = svc.migrate_saved_project(drafts, "p1", folder, mode="link")
    (component,) = project.components
    assert component.linked and component.kind == "built_mesh_mod"
    assert not leaks((folder / PROJECT_FILE).read_bytes(), tmp_path), "no PC path in cdmwproj.json"
    assert svc.read_bindings(folder)[component.id] == str(mod.resolve())
    assert svc.component_root(folder, component) == mod.resolve()
    tags = json.loads((drafts / "projects.json").read_text(encoding="utf-8"))["projects"]
    assert tags[0]["workspace_id"] == project.id


def test_a_projects_json_tag_upgrades_by_adopting_copies(tmp_path):
    drafts = tmp_path / "drafts"
    mod = mod_folder(tmp_path / "built" / "knight", {NEW_PAC: b"NEW"})
    write_saved_work(drafts, mod)
    folder = tmp_path / "projects" / "knight"
    project = svc.migrate_saved_project(drafts, "p1", folder, mode="adopt")
    (component,) = project.components
    assert not component.linked and component.source.path == f"components/{component.id}"
    assert (folder / "components" / component.id / "character" / "model" / "armour_new.pac").read_bytes() == b"NEW"


def test_an_adopted_mesh_draft_keeps_its_game_baseline_on_this_pc(tmp_path):
    folder, project = new(tmp_path)
    draft = mod_folder(tmp_path / "draft", {"mesh_layers/mesh_layer_project.json": b"{}",
                                             "baseline/" + PAC: VANILLA, f"{LOCAL_DIRNAME}/cache.bin": b"c"})
    project, component = svc.adopt_folder(folder, project, "mesh_draft", "Draft", draft)
    adopted = folder / "components" / component.id
    assert (adopted / "mesh_layers" / "mesh_layer_project.json").is_file()
    assert not (adopted / "baseline").exists() and not (adopted / LOCAL_DIRNAME).exists()
    assert (folder / LOCAL_DIRNAME / "components" / component.id / "baseline").is_dir()


def test_removed_component_files_survive_restore_cancel_and_same_name_replacement(tmp_path):
    import threading

    from cdmw.domain.cancellation import RunCancelled
    from cdmw.domain.projects.project_schema import remove_component

    folder, project = new(tmp_path)
    original = mod_folder(tmp_path / "original", {PAC: b"old"})
    project, first = svc.adopt_folder(folder, project, "loose_files", "Armour", original)
    project = svc.save_project(folder, remove_component(project, first.id))
    retained = folder / first.source.path
    stop = threading.Event()
    stop.set()
    with pytest.raises(RunCancelled):
        svc.adopt_folder(folder, project, "loose_files", retained.name, retained, stop_event=stop)
    assert list((folder / "components").iterdir()) == [retained]
    project, restored = svc.adopt_folder(folder, project, "loose_files", retained.name, retained)
    assert restored.id != first.id and (folder / restored.source.path / PAC).read_bytes() == b"old"
    project = svc.save_project(folder, remove_component(project, restored.id))
    replacement = mod_folder(tmp_path / "replacement", {NEW_PAC: b"new"})
    project, _ = svc.adopt_folder(folder, project, "loose_files", "Armour", replacement)
    assert build.plan_build(folder, project, build.BuildContext()).composition.files == {NEW_PAC: b"new"}
    assert (retained / PAC).read_bytes() == b"old"
    with pytest.raises(svc.ProjectServiceError, match="overlap"):
        svc.adopt_folder(folder, project, "loose_files", "All", folder / "components")
    assert not (folder / "components" / "all").exists()


def test_replacing_a_removed_item_package_keeps_its_original_copy(tmp_path):
    from cdmw.domain.projects.project_schema import remove_component

    folder, project = new(tmp_path)
    item = tmp_path / "Item.cdmw"
    item.write_bytes(b"old")
    project, old = svc.adopt_file(folder, project, "item_package", "Item", item)
    project = svc.save_project(folder, remove_component(project, old.id))
    item.write_bytes(b"new")
    project, current = svc.adopt_file(folder, project, "item_package", "Item", item)
    assert (folder / old.source.path / item.name).read_bytes() == b"old"
    assert (folder / current.source.path / item.name).read_bytes() == b"new"


def test_build_refuses_a_stale_project_before_replacing_the_previous_output(tmp_path):
    from cdmw.domain.projects.project_schema import set_preset

    folder, project = new(tmp_path)
    source = mod_folder(tmp_path / "source", {PAC: b"first"})
    project, item = svc.adopt_folder(folder, project, "loose_files", "Armour", source)
    context = build.BuildContext()
    first = build.execute_build(build.plan_build(folder, project, context), parent=tmp_path / "out")
    (folder / item.source.path / PAC).write_bytes(b"second")
    stale = build.plan_build(folder, first.project, context)
    edited = svc.save_project(folder, set_preset(first.project, "Light", [item.id]))
    with pytest.raises(svc.ProjectServiceError, match="project changed"):
        build.execute_build(stale, parent=tmp_path / "out")
    assert svc.open_project(folder).to_document() == edited.to_document()
    assert (first.folder / PAC).read_bytes() == b"first"


def _link_mod(folder, project, source):
    from types import SimpleNamespace

    row = SimpleNamespace(kind="built_mod", mod_root=source, display_name="Linked", row_id="linked")
    return svc.link_saved_work(folder, project, row)


@pytest.mark.parametrize("nested", [False, True])
def test_unified_build_cannot_replace_the_workspace_or_a_linked_mod(tmp_path, nested):
    parent = tmp_path / "out"
    original, first = new(tmp_path)
    source = mod_folder(tmp_path / "input", {PAC: b"first"})
    first, _ = svc.adopt_folder(original, first, "loose_files", "First", source)
    output = build.execute_build(build.plan_build(original, first, build.BuildContext()), parent=parent).folder
    before = (output / "manifest.json").read_bytes()
    folder, project = new(output if nested else tmp_path / "second")
    project, item = svc.adopt_folder(folder, project, "loose_files", "Second",
                                     mod_folder(tmp_path / "second-input", {NEW_PAC: b"authored"}))
    if not nested:
        project, _ = _link_mod(folder, project, output)
    plan = build.plan_build(folder, project, build.BuildContext())
    assert not plan.blocked
    with pytest.raises(svc.ProjectServiceError, match="destination"):
        build.execute_build(plan, parent=parent)
    assert (output / "manifest.json").read_bytes() == before
    assert not (output / NEW_PAC).exists()
    assert (svc.component_root(folder, item) / NEW_PAC).read_bytes() == b"authored"
    assert svc.open_project(folder).id == project.id


@pytest.mark.parametrize("change", ["relink", "bytes", "addition", "metadata", "output"])
def test_unified_build_rechecks_files_outside_the_project_document(tmp_path, change):
    folder, project = new(tmp_path)
    source = mod_folder(tmp_path / "input", {PAC: b"old"})
    project, item = _link_mod(folder, project, source)
    context = build.BuildContext()
    parent = folder / "output"  # ordinary non-overlapping subfolders remain supported
    first = build.execute_build(build.plan_build(folder, project, context), parent=parent)
    plan = build.plan_build(folder, first.project, context)
    if change == "relink":
        svc.relink_component(folder, item.id, mod_folder(tmp_path / "other", {PAC: b"old"}))
    elif change == "bytes":
        before = (source / PAC).stat()
        (source / PAC).write_bytes(b"new")
        os.utime(source / PAC, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif change == "addition":
        (source / NEW_PAC).write_bytes(b"extra")
    elif change == "metadata":
        (source / "modinfo.json").write_text('{"requires_dlc": true}', encoding="utf-8")

    def during_publication(output):
        if change == "output":
            (output / PAC).write_bytes(b"concurrent edit")

    with pytest.raises(svc.ProjectServiceError, match="changed"):
        build.execute_build(plan, parent=parent, validate_output=during_publication)
    assert (first.folder / PAC).read_bytes() == (b"concurrent edit" if change == "output" else b"old")
    assert svc.open_project(folder).witness == first.project.witness


def test_a_save_during_publication_is_never_overwritten_by_the_witness(tmp_path, monkeypatch):
    from cdmw.core import atomic_file

    folder, project = new(tmp_path)
    source = mod_folder(tmp_path / "source", {PAC: b"first"})
    project, _ = svc.adopt_folder(folder, project, "loose_files", "Armour", source)
    plan = build.plan_build(folder, project, build.BuildContext())
    extra = mod_folder(tmp_path / "extra", {NEW_PAC: b"extra"})
    publish = atomic_file.atomic_publish_directory

    def publish_then_edit(*args, **kwargs):
        publish(*args, **kwargs)
        svc.adopt_folder(folder, project, "loose_files", "Extra", extra)

    monkeypatch.setattr(atomic_file, "atomic_publish_directory", publish_then_edit)
    with pytest.raises(svc.ProjectServiceError, match="project changed"):
        build.execute_build(plan, parent=tmp_path / "out")
    assert [item.title for item in svc.open_project(folder).components] == ["Armour", "Extra"]
    assert not (folder / LOCAL_DIRNAME / "last_build.json").exists()


# --------------------------------------------------------------------------- the portable archive


def test_the_portable_archive_holds_no_game_bytes_no_pc_paths_and_no_local_folder(tmp_path, game):
    folder, project = new(tmp_path)
    loose = mod_folder(tmp_path / "loose", {PAC: VANILLA, NEW_PAC: b"AUTHORED"})
    project, adopted = svc.adopt_folder(folder, project, "loose_files", "Armour", loose)
    drafts = tmp_path / "drafts"
    linked_mod = mod_folder(tmp_path / "built" / "cape", {"character/model/cape.pac": b"CAPE"})
    write_saved_work(drafts, linked_mod)
    from cdmw.services.mesh_saved_work_service import list_saved_work

    (row,) = list_saved_work(drafts)
    project, linked = svc.link_saved_work(folder, project, row)
    (folder / LOCAL_DIRNAME / "secret.bin").write_bytes(VANILLA)
    result = svc.export_archive(folder, tmp_path / "share" / "knight", read_game=build.LooseGameReader(game))
    assert result.archive.name == "knight.cdmwproj.zip"
    assert result.stripped == ((adopted.id, PAC),)
    with zipfile.ZipFile(result.archive) as archive:
        names = archive.namelist()
        assert all(not name.startswith(LOCAL_DIRNAME) and ".." not in name for name in names)
        for name in names:
            data = archive.read(name)
            assert data != VANILLA, f"{name} is a shipped game file"
            assert not leaks(data, tmp_path), f"{name} names a path on this PC"
            assert not leaks(name.encode(), tmp_path)
        document = json.loads(archive.read(PROJECT_FILE))
    assert f"components/{adopted.id}/{NEW_PAC}" in names
    assert f"components/{linked.id}/character/model/cape.pac" in names, "a linked component is carried as a copy"
    sources = {item["id"]: item["source"] for item in document["components"]}
    assert sources[linked.id] == {"path": f"components/{linked.id}", "type": "adopted"}
    witnesses = next(item for item in document["components"] if item["id"] == adopted.id)["document"]
    assert witnesses["vanilla_witnesses"][0]["path"] == PAC


@pytest.mark.parametrize("metadata", ["manifest.json", "modinfo.json", None])
def test_portable_build_keeps_dlc_and_accepts_a_fully_stripped_component(tmp_path, game, metadata):
    folder, project = new(tmp_path)
    reader = build.LooseGameReader(game)
    shipped = mod_folder(tmp_path / "vanilla", {PAC: VANILLA})
    project, vanilla = svc.adopt_folder(folder, project, "loose_files", "Vanilla", shipped)
    authored = mod_folder(tmp_path / "custom", {NEW_PAC: b"authored"})
    if metadata:
        (authored / metadata).write_text('{"requires_dlc":true,"other":"private"}', encoding="utf-8")
    svc.adopt_folder(folder, project, "loose_files", "Custom", authored)
    for i in range(2):
        archive = svc.export_archive(folder, tmp_path / f"shared{i}", read_game=reader).archive
        with zipfile.ZipFile(archive) as package:
            assert all(b"private" not in package.read(name) and VANILLA not in package.read(name)
                       for name in package.namelist())
        imported = svc.import_archive(archive, tmp_path / f"copy{i}", read_game=reader)
        folder = imported.folder
        assert imported.rebinding == (svc.Rebinding(vanilla.id, PAC, "matches"),)
        plan = build.plan_build(folder, imported.project, build.BuildContext(read_game=reader))
        assert not plan.blocked and plan.composition.files == {NEW_PAC: b"authored"}
        output = build.execute_build(plan, parent=tmp_path / f"out{i}")
        for name in ("manifest.json", "modinfo.json"):
            assert json.loads((output.folder / name).read_text()).get("requires_dlc", False) == bool(metadata)


def test_an_export_refuses_a_text_file_that_names_a_pc_path(tmp_path):
    folder, project = new(tmp_path)
    loose = mod_folder(tmp_path / "loose", {"ui/xml/notes.xml": rb'<a src="C:\Users\someone\x.dds"/>'})
    svc.adopt_folder(folder, project, "loose_files", "Notes", loose)
    with pytest.raises(svc.ProjectServiceError, match="path on this PC"):
        svc.export_archive(folder, tmp_path / "out.cdmwproj.zip")


def test_a_recipe_with_a_colon_before_a_line_break_can_be_shared(tmp_path):
    from cdmw.services import cdpatch_service
    from tests.test_cdpatch_integration import recipe

    folder, project = new(tmp_path)
    cdpatch_service.write_recipe(tmp_path / "plan.cdpatch", recipe("plan", [
        {"id": "r1", "table": "inventory", "selector": {"kind": "row", "key": 3}, "target": "_maxSlotCount",
         "operation": {"op": "set", "value": 310}}], description="Plan B:\nmore bags"))
    svc.add_recipe_file(folder, project, tmp_path / "plan.cdpatch")
    archive = svc.export_archive(folder, tmp_path / "plan.cdmwproj.zip").archive
    imported = svc.import_archive(archive, tmp_path / "elsewhere")
    assert [item.kind for item in imported.project.components] == ["patch_recipe"]


def test_an_import_rebinds_the_game_witnesses_against_this_pcs_game(tmp_path, game):
    folder, project = new(tmp_path)
    loose = mod_folder(tmp_path / "loose", {PAC: VANILLA, NEW_PAC: b"AUTHORED"})
    svc.adopt_folder(folder, project, "loose_files", "Armour", loose)
    archive = svc.export_archive(folder, tmp_path / "k.cdmwproj.zip", read_game=build.LooseGameReader(game)).archive
    imported = svc.import_archive(archive, tmp_path / "elsewhere", read_game=build.LooseGameReader(game))
    assert [item.status for item in imported.rebinding] == ["matches"]
    assert (imported.folder / LOCAL_DIRNAME / ".gitignore").is_file()
    assert (imported.folder / LOCAL_DIRNAME / "rebind.json").is_file()
    game.joinpath(*PAC.split("/")).write_bytes(b"PATCHED")
    again = svc.import_archive(archive, tmp_path / "patched", read_game=build.LooseGameReader(game))
    assert [item.status for item in again.mismatched] == ["differs"]


def _zip(path: Path, members: dict[str, bytes], *, link: str = "") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            if name == link:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, data)
    return path


@pytest.mark.parametrize("name", ["../evil.txt", "C:/evil.txt", "/abs.txt", f"{LOCAL_DIRNAME}/bindings.json",
                                  "components/../../x"])
def test_an_import_refuses_traversal_drive_and_local_entries_before_writing(tmp_path, name):
    folder, _project = new(tmp_path)
    document = (folder / PROJECT_FILE).read_bytes()
    archive = _zip(tmp_path / "bad.zip", {PROJECT_FILE: document, name: b"x"})
    with pytest.raises(svc.ProjectServiceError):
        svc.import_archive(archive, tmp_path / "target")
    assert not (tmp_path / "target").exists() and not (tmp_path / "evil.txt").exists()


def test_an_import_refuses_a_symlink_entry(tmp_path):
    folder, _project = new(tmp_path)
    archive = _zip(tmp_path / "link.zip", {PROJECT_FILE: (folder / PROJECT_FILE).read_bytes(),
                                           "components/x/link": b"/etc/passwd"}, link="components/x/link")
    with pytest.raises(svc.ProjectServiceError, match="link"):
        svc.import_archive(archive, tmp_path / "target")


@pytest.mark.parametrize("damage", ["not a zip", "bad data", "unknown packing", "encrypted"])
def test_an_import_refuses_a_file_it_cannot_unpack_in_words(tmp_path, damage):
    folder, _project = new(tmp_path)
    archive = tmp_path / "shared.cdmwproj.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr(PROJECT_FILE, (folder / PROJECT_FILE).read_bytes())
    raw = bytearray(archive.read_bytes())
    central = raw.find(b"PK\x01\x02")
    if damage == "not a zip":
        raw = bytearray(b"hello")
    elif damage == "bad data":
        start = 30 + len(PROJECT_FILE)
        raw[start:start + 20] = bytes(value ^ 0xFF for value in raw[start:start + 20])
    elif damage == "unknown packing":
        raw[8:10] = raw[central + 10:central + 12] = b"\x63\x00"
    else:
        raw[6] |= 1
        raw[central + 8] |= 1
    archive.write_bytes(raw)

    with pytest.raises(svc.ProjectServiceError):
        svc.import_archive(archive, tmp_path / "target")
    assert not (tmp_path / "target").exists()


@pytest.mark.parametrize("text", ['{"components": [1]}', '{"components": 5}', "[]", "{"])
def test_damaged_local_links_read_as_no_links(tmp_path, text):
    folder, _project = new(tmp_path)
    (folder / LOCAL_DIRNAME / "bindings.json").write_text(text, encoding="utf-8")
    assert svc.read_bindings(folder) == {}


def test_a_project_with_very_long_file_paths_is_copied_shared_and_built_whole(tmp_path, max_path):  # noqa: F811
    from cdmw.core import filesystem

    inner = "/".join(["character", *("d" * 60 for _ in range(4)), "armour.pac"])
    source = tmp_path / "loose"
    target = filesystem.filesystem_path(source.joinpath(*inner.split("/")))
    target.parent.mkdir(parents=True)
    target.write_bytes(b"AUTHORED")
    assert not source.joinpath(*inner.split("/")).is_file(), "the limit is really enforced"

    folder, project = new(tmp_path)
    project, _component = svc.adopt_folder(folder, project, "loose_files", "Armour", source)
    archive = svc.export_archive(folder, tmp_path / "long.cdmwproj.zip").archive
    with zipfile.ZipFile(archive) as opened:
        assert any(name.endswith(inner) for name in opened.namelist())
    imported = svc.import_archive(archive, tmp_path / "elsewhere")

    for number, (place, content) in enumerate(((folder, project), (imported.folder, imported.project))):
        plan = build.plan_build(place, content, build.BuildContext())
        assert not plan.blocked and dict(plan.composition.files) == {inner: b"AUTHORED"}
        built = build.execute_build(plan, parent=tmp_path / f"out{number}")
        written = filesystem.filesystem_path(built.folder.joinpath(*inner.split("/")))
        assert written.read_bytes() == b"AUTHORED"


# --------------------------------------------------------------------------- the unified build


def two_armours(tmp_path):
    folder, project = new(tmp_path)
    project, first = svc.adopt_folder(folder, project, "loose_files", "Knight",
                                      mod_folder(tmp_path / "a", {PAC: b"KNIGHT", NEW_PAC: b"NEW"}))
    project, second = svc.adopt_folder(folder, project, "loose_files", "Rogue",
                                       mod_folder(tmp_path / "b", {PAC: b"ROGUE"}))
    return folder, project, first, second


def test_a_binary_collision_blocks_the_build_and_a_priority_winner_settles_it(tmp_path, game):
    folder, project, first, second = two_armours(tmp_path)
    context = build.BuildContext(game, build.LooseGameReader(game))
    plan = build.plan_build(folder, project, context)
    assert plan.blocked and any("Knight, Rogue write different bytes" in line for line in plan.problems())
    with pytest.raises(svc.ProjectServiceError):
        build.execute_build(plan, parent=tmp_path / "out")
    project = svc.save_project(folder, set_priority_winner(project, PAC, second.id))
    plan = build.plan_build(folder, project, context)
    assert not plan.blocked and plan.composition.files[PAC] == b"ROGUE"
    assert plan.witnesses == {PAC: __import__("hashlib").sha256(VANILLA).hexdigest()}
    result = build.execute_build(plan, parent=tmp_path / "out")
    out = result.folder
    assert out.joinpath(*PAC.split("/")).read_bytes() == b"ROGUE"
    assert out.joinpath(*NEW_PAC.split("/")).read_bytes() == b"NEW"
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"].startswith("Crimson Desert Mod Workbench") and manifest["structure"] == "loose"
    assert manifest["cdmw_project"]["id"] == project.id
    assert not (out / "cdmw-compatibility.json").exists(), "the record lives in CDMW's history, not the mod"
    from cdmw.core.mod_compatibility import read_compatibility

    record = read_compatibility(out)
    assert {item["path"]: item["baseline_known"] for item in record.files} == {PAC: True, NEW_PAC: True}
    assert record.originals[PAC] == VANILLA and record.originals[NEW_PAC] is None
    assert svc.open_project(folder).witness.files == {PAC: plan.witnesses[PAC]}
    assert game.joinpath(*PAC.split("/")).read_bytes() == VANILLA, "the game is only read"
    again = build.execute_build(build.plan_build(folder, svc.open_project(folder), context), parent=tmp_path / "out")
    assert again.replaced


def test_disabling_a_component_or_a_lite_preset_avoids_the_collision(tmp_path, game):
    from cdmw.domain.projects.project_schema import set_enabled, set_preset

    folder, project, first, second = two_armours(tmp_path)
    context = build.BuildContext(game, build.LooseGameReader(game))
    assert not build.plan_build(folder, set_enabled(project, second.id, False), context).blocked
    lite = set_preset(project, "Lite", [first.id])
    assert not build.plan_build(folder, lite, context, preset="Lite").blocked


def test_a_folder_cdmw_did_not_write_is_never_replaced(tmp_path, game):
    folder, project, first, second = two_armours(tmp_path)
    project = svc.save_project(folder, set_priority_winner(project, PAC, first.id))
    foreign = mod_folder(tmp_path / "out" / "Knight", {"x/y.txt": b"theirs"}, manifest={"generator": "Someone"})
    plan = build.plan_build(folder, project, build.BuildContext(game, build.LooseGameReader(game)))
    with pytest.raises(svc.ProjectServiceError, match="CDMW did not write"):
        build.execute_build(plan, parent=tmp_path / "out")
    assert (foreign / "x" / "y.txt").read_bytes() == b"theirs"


def test_send_to_dmm_writes_into_dmms_mods_folder(tmp_path, game):
    folder, project, first, second = two_armours(tmp_path)
    project = svc.save_project(folder, set_priority_winner(project, PAC, first.id))
    dmm = tmp_path / "DMM"
    (dmm / "mods").mkdir(parents=True)
    (dmm / "DMM.exe").write_bytes(b"MZ")
    (dmm / "config.json").write_text(json.dumps({"modsPath": str(dmm / "mods")}), encoding="utf-8")
    config_before = (dmm / "config.json").read_bytes()
    plan = build.plan_build(folder, project, build.BuildContext(game, build.LooseGameReader(game)))
    result = build.execute_build(plan, dmm_install=dmm)
    assert result.sent_to_dmm and result.folder.parent == dmm / "mods"
    assert result.folder.joinpath(*PAC.split("/")).read_bytes() == b"KNIGHT"
    assert (dmm / "config.json").read_bytes() == config_before, "DMM's own files are only read"
    assert any("enable" in line for line in result.guidance)


def test_the_build_can_be_cancelled_before_anything_is_written(tmp_path, game):
    import threading

    from cdmw.domain.cancellation import RunCancelled

    folder, project, first, _second = two_armours(tmp_path)
    project = svc.save_project(folder, set_priority_winner(project, PAC, first.id))
    plan = build.plan_build(folder, project, build.BuildContext(game, build.LooseGameReader(game)))
    stop = threading.Event()
    stop.set()
    with pytest.raises(RunCancelled):
        build.execute_build(plan, parent=tmp_path / "out", stop_event=stop)
    assert not (tmp_path / "out" / "Knight").exists()
    assert not any(path.name.startswith(".cdmw-project-") for path in (tmp_path / "out").iterdir())


def test_patch_recipe_components_build_through_the_cdpatch_contract(tmp_path):
    from cdmw.services import cdpatch_service
    from tests.test_cdpatch_integration import bags, game as tables, quest

    folder, project = new(tmp_path)
    for name, recipe in (("bags", bags()), ("quest", quest())):
        cdpatch_service.write_recipe(tmp_path / f"{name}.cdpatch", recipe)
        project, _component = svc.add_recipe_file(folder, project, tmp_path / f"{name}.cdpatch")
    context = build.BuildContext(read_game=lambda _p: None, table_layers=lambda _names: tables())
    plan = build.plan_build(folder, project, context)
    assert not plan.blocked, plan.problems()
    (output,) = plan.outputs
    assert output.stage == "structured" and len(output.owners) == 2
    assert any(path.endswith("inventory.staticinfobody") for path in plan.composition.files)


def test_conflicting_recipes_block_and_name_both_components(tmp_path):
    from cdmw.services import cdpatch_service
    from tests.test_cdpatch_integration import bags, game as tables, quest

    folder, project = new(tmp_path)
    cdpatch_service.write_recipe(tmp_path / "bags.cdpatch", bags())
    cdpatch_service.write_recipe(tmp_path / "money.cdpatch", quest(250, key=1, recipe_id="money", name="Money"))
    project, _a = svc.add_recipe_file(folder, project, tmp_path / "bags.cdpatch")
    project, _b = svc.add_recipe_file(folder, project, tmp_path / "money.cdpatch")
    plan = build.plan_build(folder, project, build.BuildContext(table_layers=lambda _names: tables()))
    assert plan.blocked
    text = "\n".join(plan.problems())
    assert "bags.cdpatch makes it 480" in text and "money.cdpatch makes it 250" in text


def test_a_priority_winner_settles_recipes_only_for_the_table_it_was_chosen_for(tmp_path):
    from cdmw.domain.projects.project_composition import decision_target_path
    from cdmw.services import cdpatch_service
    from tests.test_cdpatch_integration import game as tables, quest

    folder, project = new(tmp_path)
    ids = []
    for name, value in (("first", 350), ("second", 320)):
        cdpatch_service.write_recipe(tmp_path / f"{name}.cdpatch", quest(value, recipe_id=name))
        project, component = svc.add_recipe_file(folder, project, tmp_path / f"{name}.cdpatch", title=name)
        ids.append(component.id)
    context = build.BuildContext(table_layers=lambda _names: tables())

    plan = build.plan_build(folder, project, context)
    (decision,) = plan.composition.decisions
    assert plan.blocked and decision.owners == tuple(ids) and "first, second" in decision.detail
    table_file = decision_target_path(decision.path)
    assert table_file.endswith("inventory.staticinfobody")

    elsewhere = build.plan_build(folder, set_priority_winner(project, "character/x.dds", ids[1]), context)
    assert elsewhere.blocked, "a winner for another file must not pick a value here"
    contents = []
    for component_id in ids:
        settled = build.plan_build(folder, set_priority_winner(project, table_file, component_id), context)
        assert not settled.blocked, settled.problems()
        contents.append(settled.composition.files[table_file])
    assert contents[0] != contents[1]


def test_a_stage_that_fails_is_a_named_problem_not_a_crash(tmp_path, monkeypatch):
    from cdmw.services import cdpatch_service
    from tests.test_cdpatch_integration import game as tables, quest

    folder, project = new(tmp_path)
    cdpatch_service.write_recipe(tmp_path / "quest.cdpatch", quest())
    project, component = svc.add_recipe_file(folder, project, tmp_path / "quest.cdpatch")
    project, mod = svc.adopt_folder(folder, project, "loose_files", "Armour",
                                    mod_folder(tmp_path / "loose", {NEW_PAC: b"AUTHORED"}))

    def refuse(*_args, **_kwargs):
        raise ValueError("the table cannot be written")

    monkeypatch.setattr(cdpatch_service, "compose_build", refuse)
    monkeypatch.setattr(build, "_files", refuse)
    plan = build.plan_build(folder, project, build.BuildContext(table_layers=lambda _names: tables()))
    assert plan.blocked and {item.component for item in plan.issues} == {component.id, mod.id}
    assert all("the table cannot be written" in item.message for item in plan.issues)


def test_audio_edit_components_build_through_the_audio_contract(tmp_path):
    from tests.test_audio_edit_component import LOOSE, TWO, game as banks, media_component, wem

    folder, project = new(tmp_path)
    assets = folder / "assets" / "audio"
    assets.mkdir(parents=True)
    (assets / "hit.wem").write_bytes(wem(b"\x09" * 400))
    (assets / "kliff.wem").write_bytes(wem(b"\x0A" * 150))
    document = media_component(folder).document()
    project, component = svc.add_document_component(folder, project, "audio_edit", "New hit", document)
    files = banks()
    plan = build.plan_build(folder, project, build.BuildContext(read_game=files.get))
    assert not plan.blocked, plan.problems()
    assert {TWO, LOOSE} <= set(plan.composition.files)
    assert plan.composition.files[LOOSE] == (assets / "hit.wem").read_bytes()
    assert files == banks(), "the game's banks are only read"


def test_ui_hud_components_join_into_one_recipe_and_a_disagreement_blocks(tmp_path):
    from cdmw.domain.ui_hud.css_delta import CssEdit
    from cdmw.domain.ui_hud.recipe import HudRecipe

    css = "ui/xml/hud.css"
    shipped = {css: b".hp { color: red; width: 10px; }\n"}
    folder, project = new(tmp_path)

    def hud(title, **properties):
        edits = tuple(CssEdit(css, (".hp",), name, value) for name, value in properties.items())
        return svc.add_document_component(folder, current, "ui_hud_edit", title,
                                          {"ui_hud_edits": HudRecipe(css=edits).to_data()})

    current = project
    current, _a = hud("Blue", color="blue")
    current, _b = hud("Wide", width="20px")
    plan = build.plan_build(folder, current, build.BuildContext(read_game=shipped.get))
    assert not plan.blocked, plan.problems()
    text = plan.composition.files[css].decode()
    assert "blue" in text and "20px" in text
    current, _c = hud("Green", color="green")
    blocked = build.plan_build(folder, current, build.BuildContext(read_game=shipped.get))
    assert blocked.blocked and any("'blue'" in line and "'green'" in line for line in blocked.problems())


def test_unbuilt_kinds_are_notes_or_blockers_never_silently_dropped(tmp_path, game):
    from cdmw.domain.projects.project_schema import ComponentSource, ProjectComponent, add_component

    folder, project = new(tmp_path)
    project, _armour = svc.adopt_folder(folder, project, "loose_files", "Armour",
                                        mod_folder(tmp_path / "a", {NEW_PAC: b"NEW"}))
    planned = ProjectComponent("moves", "combat_moveset_edit", "Moves", source=ComponentSource("adopted",
                                                                                                "components/moves"))
    plan = build.plan_build(folder, add_component(project, planned), build.BuildContext(game, build.LooseGameReader(game)))
    assert plan.blocked and any("has not shipped" in line for line in plan.problems())


# --------------------------------------------------------------------------- crash recovery


def test_crash_recovery_offers_projects_and_components_saved_in_the_dead_sessions_window(tmp_path):
    from cdmw.services.crash_draft_recovery import KIND_PROJECT, recoverable_work_during

    drafts = tmp_path / "drafts"
    folder, project = new(tmp_path)
    project, armour = svc.adopt_folder(folder, project, "loose_files", "Armour",
                                       mod_folder(tmp_path / "a", {NEW_PAC: b"NEW"}))
    project, cape = svc.adopt_folder(folder, project, "loose_files", "Cape",
                                     mod_folder(tmp_path / "c", {"character/model/cape.pac": b"C"}))
    now = time.time()
    old = now - 10_000
    for path in (folder / "components" / cape.id).rglob("*"):
        os.utime(path, (old, old))
    heartbeat = {"started_at": str(now - 60), "last_beat_epoch": now, "clean_shutdown": False}
    (offer,) = recoverable_work_during(heartbeat, drafts, autosaves=())
    assert offer.kind == KIND_PROJECT and offer.display_name == "Knight" and offer.components == (armour.id,)
    assert recoverable_work_during({**heartbeat, "clean_shutdown": True}, drafts, autosaves=()) == ()
    for path in [folder / PROJECT_FILE, *(folder / "components").rglob("*")]:
        os.utime(path, (old, old))
    assert recoverable_work_during(heartbeat, drafts, autosaves=()) == ()


def test_crash_recovery_offers_studio_autosaves_in_the_window(tmp_path):
    from cdmw.services.crash_draft_recovery import KIND_STUDIO_AUTOSAVE, autosaves_saved_during

    draft = tmp_path / "ui_hud" / "draft.json"
    draft.parent.mkdir()
    draft.write_text("{}")
    now = time.time()
    heartbeat = {"started_at": str(now - 60), "last_beat_epoch": now}
    (offer,) = autosaves_saved_during(heartbeat, [("UI & HUD Studio", draft)])
    assert offer.kind == KIND_STUDIO_AUTOSAVE and offer.display_name == "UI & HUD Studio"


def test_a_cancel_after_the_publish_still_records_the_build(tmp_path, game, monkeypatch):
    import threading

    from cdmw.core import atomic_file
    from cdmw.core.mod_compatibility import read_compatibility

    folder, project, first, _second = two_armours(tmp_path)
    project = svc.save_project(folder, set_priority_winner(project, PAC, first.id))
    plan = build.plan_build(folder, project, build.BuildContext(game, build.LooseGameReader(game)))
    stop = threading.Event()
    real = atomic_file.atomic_publish_directory

    def publish_then_cancel(*args, **kwargs):
        result = real(*args, **kwargs)
        stop.set()  # the user clicks Cancel just after the swap
        return result

    monkeypatch.setattr(atomic_file, "atomic_publish_directory", publish_then_cancel)
    result = build.execute_build(plan, parent=tmp_path / "out", stop_event=stop)
    assert read_compatibility(result.folder) is not None, "the published mod's baseline is recorded"
    assert svc.open_project(folder).witness.files, "and the project's witness"
    assert json.loads((folder / LOCAL_DIRNAME / "last_build.json").read_text(encoding="utf-8"))["folder"]


def test_a_check_or_dry_run_never_composes_item_packages(tmp_path, game):
    folder, project = new(tmp_path)
    package = tmp_path / "Blade.cdmw"
    package.write_bytes(b"package")
    project, _item = svc.adopt_file(folder, project, "item_package", "Blade", package)
    context = build.default_build_context(game)
    assert context.item_packages is None and context.item_packages_deferred
    plan = build.plan_build(folder, project, context)
    assert any("composed when the mod is built" in line for line in plan.notes())


def test_a_painted_draft_brings_its_pbr_layers_in_and_shares_only_the_portable_files(tmp_path):
    from cdmw.services.mesh_pbr_paint_edit import keep_session_edit, portable_component_files
    from tests.test_mesh_pbr_paint_edit import _draft, _session

    draft = _draft(tmp_path / "drafts", now=time.time())
    keep_session_edit(_session(tmp_path), draft)
    assert (draft / LOCAL_DIRNAME / "pbr_paint_cache").is_dir(), "the fixture draft has a bake cache"
    folder, project = new(tmp_path)
    project, mesh = svc.adopt_folder(folder, project, "mesh_draft", "Gauntlet", draft)
    paint = next(item for item in project.components if item.kind == "pbr_paint_edit")
    assert paint.source.path == mesh.source.path and paint.document["type"] == "pbr_paint_edit"
    from cdmw.services.cdmwproj_build import check_component

    check_component(folder, paint)
    adopted = folder / "components" / mesh.id
    assert not (adopted / LOCAL_DIRNAME).exists(), "the regenerable bake cache is not adopted"
    plan = build.plan_build(folder, project, build.BuildContext())
    assert any("Mesh Editor" in line for line in plan.notes())
    result = svc.export_archive(folder, tmp_path / "paint.cdmwproj.zip")
    with zipfile.ZipFile(result.archive) as archive:
        names = archive.namelist()
    expected = {f"components/{paint.id}/{item}" for item in portable_component_files(adopted)}
    assert expected and expected <= set(names)
    assert not any(LOCAL_DIRNAME in name or name.endswith(".bkm") for name in names)
    assert not any(name.startswith(f"components/{mesh.id}/") for name in names), "the draft itself stays local"


def _atmosphere_located(tmp_path: Path):
    import struct

    from cdmw.domain.atmosphere import catalog
    from cdmw.services import atmosphere_service as service
    from tests.atmosphere_builder import LIGHT_PRESET_XML, POSTPROCESS_XML, build_environment_prefab
    from tests.test_atmosphere_service import FLASHBACK, OUTDOOR, TORNADO, WEATHER, _entry

    payloads = {
        WEATHER: build_environment_prefab(),
        OUTDOOR: build_environment_prefab(weather={"_cloudiness": struct.pack("<f", 0.25)},
                                          post={"_filmGrainRatio": struct.pack("<f", 0.1)}),
        FLASHBACK: build_environment_prefab(with_weather=False),
        TORNADO: build_environment_prefab(with_post=False),
        catalog.POSTPROCESS_XML: POSTPROCESS_XML,
        catalog.LIGHT_PRESET_XML: LIGHT_PRESET_XML,
    }
    entries = [_entry(tmp_path / "game", path, "dlc/dlc_01/0000" if path == TORNADO else "0000") for path in payloads]
    entries.append(_entry(tmp_path / "game", "texture/moon.dds", "0002"))
    entries.append(_entry(tmp_path / "game", "effect/binary__/releasebin/fx_weather_a__rain.pae", "0007"))
    return service.locate_atmosphere_entries(entries), payloads


def test_atmosphere_components_join_and_a_disagreement_blocks(tmp_path):
    from cdmw.services.atmosphere_service import load_atmosphere_library
    from tests.test_atmosphere_service import WEATHER

    located, payloads = _atmosphere_located(tmp_path)
    library = load_atmosphere_library(located, lambda entry: payloads[entry.path])
    folder, project = new(tmp_path)

    def edits(**values):
        return {"atmosphere_edits": {"version": 1, "files": {WEATHER: {"values": values}}}}

    project, _cloudy = svc.add_document_component(folder, project, "atmosphere_edit", "Clear sky",
                                                  edits(**{"WeatherConstant._cloudiness": 0.1}))
    project, _again = svc.add_document_component(folder, project, "atmosphere_edit", "Same sky",
                                                 edits(**{"WeatherConstant._cloudiness": 0.1}))
    context = build.BuildContext(atmosphere_library=lambda: library)
    plan = build.plan_build(folder, project, context)
    assert not plan.blocked, plan.problems()
    (output,) = plan.outputs
    assert output.stage == "declarative" and WEATHER in plan.composition.files and len(output.owners) == 2
    project, _storm = svc.add_document_component(folder, project, "atmosphere_edit", "Storm",
                                                 edits(**{"WeatherConstant._cloudiness": 0.9}))
    blocked = build.plan_build(folder, project, context)
    assert blocked.blocked and any("0.1" in line and "0.9" in line for line in blocked.problems())


@pytest.mark.parametrize("with_game", [False, True])
def test_unified_shop_indices_and_dlc_requirement_follow_enabled_components(tmp_path, with_game):
    from cdmw.core.dmm_item_fields import stock_value
    from cdmw.domain.projects.project_schema import set_enabled
    from cdmw.services.dmm_send import OPERATIONS_FILE, write_operations
    from cdmw.services.game_table_edits import TableLayer
    from tests.compact_item_fixtures import stock, store, table

    folder, project = new(tmp_path)
    for key in (1990001, 1990002):
        source = mod_folder(tmp_path / str(key), {f"character/model/{key}.pac": b"synthetic"})
        value = stock_value(stock(2003, key, index=1))
        target = {"file": "storeinfo.pabgb", "intents": [
            {"op": "array_append", "key": 2003, "field": "stock_data_list", "new": value},
        ]}
        write_operations(source, str(key), [target], requires_dlc=key == 1990001)
        project, _ = svc.adopt_folder(folder, project, "loose_files", str(key), source)
    context = build.BuildContext()
    if with_game:
        body, head = table([(2003, store(2003, "Store_Pai_BlackMarket", [10, 20, 30]))], 2)
        context.table_layers = lambda _: {"storeinfo": [TableLayer("storeinfo", head, body)]}
    plan = build.plan_build(folder, project, context)
    assert not plan.blocked, plan.problems()
    result = build.execute_build(plan, parent=tmp_path / "out")

    def documents():
        return [json.loads((result.folder / p).read_text(encoding="utf-8"))
                for p in (OPERATIONS_FILE, "manifest.json", "modinfo.json")]

    operations, manifest, info = documents()
    assert all(meta.get("requires_dlc") is True for meta in (operations["modinfo"], manifest, info))
    stock_lines = [intent["new"] for intent in operations["targets"][0]["intents"]]
    assert [line["raw_d"] for line in stock_lines] == ([3, 4] if with_game else [1, 2])
    assert [line["value"]["raw_q"] for line in stock_lines] == [1990001, 1990002]
    assert [line["value"]["raw_d"] for line in stock_lines] == [value["value"]["raw_d"]] * 2
    project = svc.open_project(folder)
    project = svc.save_project(folder, set_enabled(project, project.components[0].id, False))
    result = build.execute_build(build.plan_build(folder, project, context), parent=tmp_path / "out")
    operations, manifest, info = documents()
    assert all("requires_dlc" not in meta for meta in (operations["modinfo"], manifest, info))
    assert len(operations["targets"][0]["intents"]) == 1


@pytest.mark.parametrize("name", ["manifest.json", "modinfo.json"])
def test_unified_file_only_mod_preserves_dlc_flag(tmp_path, name):
    folder, project = new(tmp_path)
    source = mod_folder(tmp_path / "input", {PAC: b"edit", name: b'{"requires_dlc": true}'})
    project, _ = svc.adopt_folder(folder, project, "loose_files", "Edit", source)
    result = build.execute_build(build.plan_build(folder, project, build.BuildContext()), parent=tmp_path / "out")
    assert json.loads((result.folder / "manifest.json").read_text())["requires_dlc"] is True
