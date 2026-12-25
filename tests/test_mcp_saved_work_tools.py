from cdmw.services.mesh_saved_work_service import list_saved_work
from tests.mcp_rail_helpers import RailClient, wait_for
from tests.test_saved_work_combine_page import _owned_history, app, combine


def test_saved_work_names_projects_continuation_and_deletion(combine):
    page = combine.page
    client = RailClient(combine.tmp, widgets={"saved_work": page})
    state = client.ok("saved.list")
    row = next(row for row in state["rows"] if row["name"] == "Wing piece")
    continued = []
    page.continue_requested.connect(continued.append)
    client.ok("saved.change", action="continue", id=row["id"])
    assert continued[-1].display_name == "Wing piece"

    client.ok("saved.change", action="new_project", name="Rail project")
    wait_for(lambda: any(project.name == "Rail project" for project in page.projects()))
    project = next(project.project_id for project in page.projects() if project.name == "Rail project")
    client.ok("saved.change", action="rename_project", project=project, name="Renamed project")
    wait_for(lambda: any(project.name == "Renamed project" for project in page.projects()))
    client.ok("saved.change", action="rename", id=row["id"], name="Renamed wing", notes="Owned evidence", project=project)
    wait_for(lambda: any(row.display_name == "Renamed wing" for row in page.rows()))
    saved = next(row for row in list_saved_work(combine.drafts) if row.display_name == "Renamed wing")
    assert (saved.notes, saved.project_id) == ("Owned evidence", project)
    client.ok("saved.delete", action="project", project=project)
    wait_for(lambda: not page.projects())
    client.ok("saved.delete", action="entry", id=row["id"])
    wait_for(lambda: len(page.rows()) == 1)
    assert combine.wing.is_dir() and len(list_saved_work(combine.drafts)) == 1


def test_saved_work_combines_real_built_mods_and_publishes_one_row(combine):
    client = RailClient(combine.tmp, widgets={"saved_work": combine.page})
    rows = client.ok("saved.list")["rows"]
    target = combine.tmp / "combined-from-mcp"
    result = client.ok("saved.combine", ids=[row["id"] for row in rows], name="Combined", destination=str(target))
    assert result["output"]
    wait_for(lambda: len(combine.page.rows()) == 3)
    assert target.is_dir() and any(path.is_file() for path in target.rglob("*"))
    assert len(list_saved_work(combine.drafts)) == 3


def test_saved_work_adds_a_mod_folder_and_item_package_via_the_page(combine):
    from cdmw.services.independent_item_package import package_bytes
    from tests.test_independent_item_fields import field_package
    from tests.test_independent_items import setup_game
    from tests.test_mesh_build_combine import UPPER, _build

    client = RailClient(combine.tmp, widgets={"saved_work": combine.page})
    folder = _build(combine.builds, "Additional build", {UPPER: (b"third build", "0009")})
    client.ok("saved.change", action="add_folder", path=str(folder))
    wait_for(lambda: any(row.display_name == "Additional build" for row in combine.page.rows()))

    _, snapshot, _ = setup_game(combine.tmp / "package-fixture")
    path = combine.tmp / "Owned item.cdmw"
    raw = package_bytes(field_package(snapshot, value=1))
    path.write_bytes(raw)
    client.ok("saved.change", action="add_package", path=str(path))
    wait_for(lambda: any(row.package_path == path for row in combine.page.rows()))
    saved = list_saved_work(combine.drafts)
    assert any(row.display_name == "Additional build" for row in saved)
    assert any(row.package_path == path for row in saved) and path.read_bytes() == raw


def test_a_change_that_fails_is_this_calls_error_and_leaves_no_message_open(combine, monkeypatch):
    from cdmw.ui.mesh_editor import saved_work_page

    shown = []
    monkeypatch.setattr(saved_work_page.QMessageBox, "warning", lambda *args, **kwargs: shown.append(args[2]))
    client = RailClient(combine.tmp, widgets={"saved_work": combine.page})
    folder = combine.tmp / "no meshes"
    folder.mkdir()
    (folder / "readme.txt").write_text("text only", encoding="utf-8")
    refused = client.call("saved.change", action="add_folder", path=str(folder))
    assert refused["error"]["message"].startswith("This mod changes no model") and not shown

    combine.page._run(lambda: (_ for _ in ()).throw(ValueError("The person sees this one.")), combine.page._action_done)
    wait_for(lambda: shown)
    assert shown == ["That did not work: The person sees this one."]


def test_a_combine_that_fails_after_its_review_returns_the_reason(combine, monkeypatch):
    from cdmw.workers import mesh_build_combine_workers

    def refuse(*_args, **_kwargs):
        def task(_log, _stop):
            raise ValueError("The table was made from another game version.")
        return task

    monkeypatch.setattr(mesh_build_combine_workers, "mesh_build_combine_export_task", refuse)
    client = RailClient(combine.tmp, widgets={"saved_work": combine.page})
    ids = [row["id"] for row in client.ok("saved.list")["rows"]]
    failed = client.call("saved.combine", ids=ids, destination=str(combine.tmp / "combined"), name="Combined")
    assert "The table was made from another game version." in failed["error"]["message"]
    assert not combine.page.combine_flow.busy


def test_the_list_names_its_view_and_a_busy_app_says_so(combine):
    from types import SimpleNamespace

    client = RailClient(combine.tmp, widgets={"saved_work": combine.page})
    assert client.ok("saved.list")["project"] == "All work"
    shell = SimpleNamespace(_tool_widgets_by_key={"saved_work": combine.page}, _shell_busy=True)
    client = RailClient(combine.tmp, window=SimpleNamespace(shell=shell))
    combine.page.setEnabled(False)
    try:
        assert "busy with another task" in client.call("saved.list")["error"]["message"]
    finally:
        combine.page.setEnabled(True)


def test_the_list_is_read_even_when_the_page_was_never_shown(combine):
    from cdmw.services.mesh_saved_work_service import create_project
    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage

    page = SavedWorkPage(draft_root=combine.drafts)
    try:
        client = RailClient(combine.tmp, widgets={"saved_work": page})
        assert len(client.ok("saved.list")["rows"]) == 2 and not page.isVisible()
        # Work saved since then is in the next answer, although nobody opened the page.
        create_project(combine.drafts, "Made meanwhile")
        assert "Made meanwhile" in [project["name"] for project in client.ok("saved.list")["projects"]]
    finally:
        page.deleteLater()
