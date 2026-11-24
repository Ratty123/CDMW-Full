"""Headless Qt and integration seams for the Morph & Refit cross-body port."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY, CrossBodySettings
from cdmw.models import ArchiveEntry

PHM = "character/model/1_pc/1_phm"
PHW = "character/model/1_pc/2_phw"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _pump(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_port_dialog_ports_fits_plainly_or_cancels(app):
    from cdmw.ui.mesh_editor.port_outfit_dialog import PortOutfitDialog

    summary = {"exact": 417, "alias": 26, "source_only": ["Bip01 F Beard"], "ambiguous": [],
               "proportions": {"height": {"ratio": 0.94}}}
    dialog = PortOutfitDialog(None, PHM, PHW, analyse=lambda _stop: summary)
    assert _pump(lambda: "417" in dialog.summary.text())
    assert "height x0.94" in dialog.summary.text() and "Beard" in dialog.summary.text()
    dialog.blend.setChecked(True)
    dialog.port_button.click()
    assert dialog.port_chosen and dialog.settings == CrossBodySettings(PHM, PHW, target_weight_blend=1.0)
    plain = PortOutfitDialog(None, PHM, PHW)
    plain.plain_button.click()
    assert plain.result() == plain.DialogCode.Accepted and plain.settings is None
    full = PortOutfitDialog(None, PHM, PHW)
    full.retarget.setCurrentIndex(full.retarget.findData("full"))
    assert not full.blend.isEnabled()
    full.strict.setChecked(False)
    assert full.chosen_settings() == CrossBodySettings(PHM, PHW, retarget="full", strict_palette=False)


def test_port_is_offered_only_across_rigs(app, monkeypatch):
    from cdmw.ui.mesh_editor import archive_refit_flow

    asked = []
    monkeypatch.setattr("cdmw.ui.mesh_editor.port_outfit_dialog.choose_port_outfit",
                        lambda owner, source, target, analyse=None: asked.append((source, target))
                        or CrossBodySettings(source, target))
    garment = ArchiveEntry(f"{PHM}/armor/x.pac", Path("a"), Path("a"), 0, 1, 1, 0, 0)
    same = ArchiveEntry(f"{PHM}/nude/y.pac", Path("b"), Path("b"), 0, 1, 1, 0, 0)
    other = ArchiveEntry(f"{PHW}/nude/y.pac", Path("c"), Path("c"), 0, 1, 1, 0, 0)
    assert archive_refit_flow.choose_cross_body_port(None, garment, same, None) is None
    settings = archive_refit_flow.choose_cross_body_port(None, garment, other, None)
    assert settings == CrossBodySettings(PHM, PHW) and asked == [(PHM, PHW)]


def test_loading_a_ported_body_stores_the_port_and_drafts_keep_it(tmp_path):
    from cdmw.services.mesh_archive_refit import load_archive_refit_context, save_archive_refit_context
    from cdmw.services.mesh_service import MeshService
    from tests.test_mesh_archive_refit import _entry
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _rig_command

    source, authority, session = _open_exact_session(tmp_path / "session")
    try:
        outfit = _entry(tmp_path, "owned-rust-exact.pac", source)
        body = _entry(tmp_path, "body.pac", source)
        other = MeshService()
        mesh = other.load_mesh_bytes(source, body.path, run_roundtrip=True)
        other_id = other.open_edit_session(mesh, mode="edit").session_id
        try:
            incoming = other.capture_export_snapshot(other_id)
        finally:
            other.close_edit_session(other_id, force_without_saving=True)
        port = CrossBodySettings(PHM, PHW)
        _rig_command(session, 2, "refit_choose_archive", {
            "role": "body", "_primary_entry": outfit, "_archive_entry": body, "_archive_snapshot": incoming,
            "_cross_body": port.to_dict()})
        context = session.shadow_service._session(session.shadow_session_id).archive_refit_context
        assert context.refit_extension(CROSS_BODY_KEY) == port.to_dict()
        payload = save_archive_refit_context(context, tmp_path / "draft", None)
        assert load_archive_refit_context(payload, tmp_path / "draft").refit_extension(CROSS_BODY_KEY) == port.to_dict()
    finally:
        session.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_build_mod_refuses_a_port_it_cannot_validate(tmp_path):
    """A fixture PAC has no resolvable palette: the port refuses rather than ship it."""
    from cdmw.services.mesh_refit_cross_body import CrossBodyRefused, retarget_outfit_for_build
    from cdmw.domain.archives.mutation import ArchivePatchRequest
    from tests.test_mesh_refit_jiggle_transfer import _fixture

    garment = ArchiveEntry(f"{PHM}/armor/g.pac", Path("g"), Path("g"), 0, 1, 1, 0, 0)
    body = ArchiveEntry(f"{PHW}/nude/b.pac", Path("b"), Path("b"), 0, 1, 1, 0, 0)
    skeleton = SimpleNamespace(bones=[SimpleNamespace(name="Root", parent_index=-1)])
    assets = (SimpleNamespace(entry=body, source=SimpleNamespace(original_data=b""), part_indices=(0,), role="body",
                              preview_lease=SimpleNamespace(archive_dependencies=object())),
              SimpleNamespace(entry=garment, source=SimpleNamespace(original_data=b""), part_indices=(1,), role="armor"))
    snapshot = SimpleNamespace(archive_refit_context=SimpleNamespace(assets=assets))
    import cdmw.services.mesh_refit_reference_lookup as lookup
    import cdmw.services.mesh_archive_refit as refit

    original = (lookup._skeleton, refit.archive_refit_body_assets)
    lookup._skeleton = lambda asset, deps, read: SimpleNamespace(skeleton=skeleton, path="x")
    refit.archive_refit_body_assets = lambda context, state: (assets[0],)
    try:
        with pytest.raises(CrossBodyRefused, match="does not resolve"):
            retarget_outfit_for_build(snapshot, None, CrossBodySettings(PHM, PHW),
                                      [ArchivePatchRequest(garment, _fixture(jiggle_low=15))])
    finally:
        lookup._skeleton, refit.archive_refit_body_assets = original


def test_build_dialog_offers_create_new_item_for_a_port(app):
    from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog

    owner = QWidget()
    dialog = MeshModExportDialog(owner, title="T", description="D", output_parent=str(Path.cwd()),
                                 output_choice="", manager_profile="dmm", body_files=("body.pac",),
                                 refit_panels={"cross_body": {"summary": "Cross-body port", "wearer": "damiane",
                                                              "wearer_label": "Damiane"}})
    assert "Damiane" in dialog.port_new_item.text() and not dialog.send_to_new_item()
    dialog.port_new_item.setChecked(True)
    assert dialog.send_to_new_item()


def test_built_port_opens_in_create_new_item_with_its_wearer(app, tmp_path):
    from cdmw.services.mesh_port_handoff import pending_port_handoff, take_port_handoff
    from cdmw.ui.mesh_editor.tab_direct_output import MeshEditorDirectOutputMixin

    model = tmp_path / "mod" / f"{PHM}/armor/x.pac"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"PAR ")
    opened = []
    window = SimpleNamespace(open_new_item_studio=lambda **kw: opened.append(kw))
    tab = SimpleNamespace(_pending_port_new_item=(f"{PHM}/armor/x.pac", "damiane"),
                          window=lambda: window, status_message_requested=SimpleNamespace(emit=lambda *a: None))
    MeshEditorDirectOutputMixin._open_port_in_new_item(tab, SimpleNamespace(output_path=tmp_path / "mod"))
    assert opened == [{"model_path": model}]
    handoff = pending_port_handoff()
    assert handoff.wearer == "damiane" and handoff.model_path == str(model)
    take_port_handoff()
    assert pending_port_handoff() is None


def test_new_item_controller_ticks_the_ported_wearer_once(monkeypatch):
    from cdmw.services.mesh_port_handoff import offer_port_handoff, pending_port_handoff
    from cdmw.services.new_item_wearers import WearerSupport
    from cdmw.ui.new_item.controller_model_mixin import NewItemModelControllerMixin

    support = WearerSupport(frozenset({"kliff"}), frozenset({"kliff"}), frozenset({"kliff", "damiane"}))
    calls = []
    monkeypatch.setattr("cdmw.services.new_item_wearers.wearer_support", lambda *a, **k: support)
    monkeypatch.setattr("cdmw.services.new_item_wearers.set_wearer_support",
                        lambda row, settings, strings, character, enabled, **k: calls.append((character, enabled))
                        or "settings")
    messages = []
    controller = SimpleNamespace(
        snapshot=SimpleNamespace(rows={7: object()}, stringinfo_texts={}),
        draft=SimpleNamespace(behavior_settings=None),
        log_message=SimpleNamespace(emit=messages.append),
        status_message=SimpleNamespace(emit=lambda text, error: messages.append(text)))
    offer_port_handoff("x.pac", "damiane")
    NewItemModelControllerMixin._apply_port_handoff(controller, 7)
    assert calls == [("damiane", True)] and controller.draft.behavior_settings == "settings"
    assert pending_port_handoff() is None and any("Damiane" in text for text in messages)
    NewItemModelControllerMixin._apply_port_handoff(controller, 7)
    assert len(calls) == 1


def test_a_two_garment_port_retargets_each_piece_and_names_the_refused_one(monkeypatch):
    from cdmw.domain.archives.mutation import ArchivePatchRequest
    from cdmw.services import mesh_refit_cross_body as module
    from tests.test_mesh_refit_jiggle_transfer import _fixture

    upper = ArchiveEntry(f"{PHM}/armor/upper.pac", Path("u"), Path("u"), 0, 1, 1, 0, 0)
    lower = ArchiveEntry(f"{PHM}/armor/lower.pac", Path("l"), Path("l"), 0, 1, 1, 0, 0)
    body = ArchiveEntry(f"{PHW}/nude/b.pac", Path("b"), Path("b"), 0, 1, 1, 0, 0)
    lease = SimpleNamespace(archive_dependencies=object())
    assets = tuple(SimpleNamespace(entry=entry, source=SimpleNamespace(original_data=b""), part_indices=(i,),
                                   role=role, preview_lease=lease)
                   for i, (entry, role) in enumerate(((body, "body"), (upper, "armor"), (lower, "armor"))))
    bones = lambda *names: SimpleNamespace(bones=[SimpleNamespace(name=n, parent_index=i - 1, name_hash=-1)
                                                  for i, n in enumerate(names)])
    source, target = bones("Root", "Bip01 Head", "Bip01 Beard"), bones("Root", "Bip01 Head")
    import cdmw.services.mesh_refit_reference_lookup as lookup
    import cdmw.services.mesh_archive_refit as refit
    import cdmw.services.mesh_service_morph_jiggle as jiggle

    monkeypatch.setattr(lookup, "_skeleton", lambda asset, deps, read: SimpleNamespace(
        skeleton=target if asset.entry is body else source, path="x"))
    monkeypatch.setattr(refit, "archive_refit_body_assets", lambda context, state: (assets[0],))
    upper_data, lower_data = _fixture(jiggle_low=15), _fixture(jiggle_low=14)
    names = {upper_data: ("", "", "", "Bip01 Head", "", "", "", "Root"),
             lower_data: ("", "", "", "Bip01 Beard", "", "", "", "Bip01 Head")}
    monkeypatch.setattr(jiggle, "palette_names", lambda data, sk: names[bytes(data)])
    snapshot = SimpleNamespace(archive_refit_context=SimpleNamespace(assets=assets))
    requests = [ArchivePatchRequest(upper, upper_data), ArchivePatchRequest(lower, lower_data)]
    with pytest.raises(module.CrossBodyRefused, match="lower.pac: palette slots the target skeleton lacks: Bip01 Beard"):
        module.retarget_outfit_for_build(snapshot, None, CrossBodySettings(PHM, PHW), requests)
    relaxed = CrossBodySettings(PHM, PHW, strict_palette=False)
    result, report = module.retarget_outfit_for_build(snapshot, None, relaxed, requests)
    assert [r.entry for r in result] == [upper, lower]
    assert result[0].payload_data == upper_data  # already valid: untouched
    assert result[1].payload_data != lower_data  # the beard's weight moved to the head slot
    assert any("lower.pac keeps unused palette slots" in note and "Bip01 Beard" in note for note in report.notes)
    assert set(report.record()["outfits"]) == {upper.path, lower.path}
