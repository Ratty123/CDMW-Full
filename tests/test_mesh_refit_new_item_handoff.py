"""Send to Create New Item with a ported PAC built without a sidecar file beside it."""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from cdmw.services.mesh_port_handoff import pending_port_handoff, take_port_handoff
from cdmw.ui.mesh_editor.tab_direct_output import MeshEditorDirectOutputMixin
from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker
from tests.test_mesh_refit_slice1_integration import _staged_pair
from tests.test_mesh_rust_authoring_exact_output import _request, _rig_command


@pytest.fixture(autouse=True)
def _no_leftover_handoff():
    take_port_handoff()
    yield
    take_port_handoff()


def _tab(pending, opened, messages):
    window = SimpleNamespace(open_new_item_studio=lambda **kw: opened.append(kw))
    return SimpleNamespace(_pending_port_new_item=pending, window=lambda: window,
                           status_message_requested=SimpleNamespace(emit=lambda *a: messages.append(a)))


def test_a_ported_pac_without_a_sidecar_opens_and_imports_in_create_new_item(tmp_path):
    from cdmw.ui.new_item.model_import import load_model_import_source

    source, authority, editor, outfit, _staged, _loaded = _staged_pair(tmp_path)
    try:
        _rig_command(editor, 3, "refit_bind", {"submesh_indices": [0]})
        editor.finish(_request(editor, "finish_request", 4))
        errors, completed = [], []
        worker = MeshDirectOutputWorker(1, authority, editor.authoritative_session_id, outfit, kind="loose_mod",
                                        output_path=tmp_path / "mod", manager_profile="dmm")
        worker.error.connect(lambda _id, message: errors.append(message))
        worker.completed.connect(lambda _id, result: completed.append(result))
        worker.run()
        assert not errors and completed, errors
    finally:
        editor.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)
    built = completed[0]
    model = built.output_path / outfit.path
    assert model.is_file() and not model.with_suffix(".pac_xml").exists()
    assert not list(built.output_path.rglob("*.pac_xml"))
    opened, messages = [], []
    MeshEditorDirectOutputMixin._open_port_in_new_item(_tab((outfit.path, "damiane"), opened, messages), built)
    assert opened == [{"model_path": model}] and not messages
    assert pending_port_handoff().model_path == str(model)
    # Create New Item's own model import reads the bare PAC: no sidecar, no textures, still a model.
    imported = load_model_import_source(model)
    assert imported.scene.mesh.submeshes and imported.texture_count == 0


def test_a_build_without_a_loose_pac_says_so_and_offers_nothing(tmp_path):
    opened, messages = [], []
    result = SimpleNamespace(output_path=tmp_path / "package")  # an archive-group package: no loose files
    MeshEditorDirectOutputMixin._open_port_in_new_item(
        _tab(("character/model/1_pc/1_phm/armor/x.pac", "damiane"), opened, messages), result)
    assert opened == [] and pending_port_handoff() is None
    assert messages and "loose" in messages[0][0].casefold()


def test_nothing_happens_without_a_requested_handoff(tmp_path):
    opened, messages = [], []
    MeshEditorDirectOutputMixin._open_port_in_new_item(_tab(None, opened, messages),
                                                       SimpleNamespace(output_path=tmp_path))
    assert opened == [] and messages == [] and pending_port_handoff() is None
