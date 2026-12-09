"""Tests for Hex Inspector codec, fixed-size in-place patch export, and headless Qt dialog."""

from __future__ import annotations

import json
import os
import struct
import time
from pathlib import Path

import pytest

from cdmw.core.action_chart_binary import decode_action_chart, set_animation_resources
from cdmw.core.hex_inspector import (
    BytePatch,
    HexSpan,
    apply_in_place_patch,
    coalesce_byte_patches,
    decode_hex_spans,
    describe_offset_field,
    encode_typed_value,
    find_bytes,
    interpret_offset,
    parse_hex_bytes,
    parse_offset_text,
    validate_patched_file,
)
from cdmw.models import ArchiveEntry
from cdmw.services.hex_patch_export_service import (
    DMM_ARCHIVE_GROUP,
    HEX_PATCH_GENERATOR,
    hex_patch_mod_destination,
    write_hex_patch_dmm_mod,
    write_patched_loose_file,
)
from tests.test_action_chart_binary import CLIPS, chart_bytes, descriptor_bytes

CHART_PATH = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
DESC_PATH = "actionchart/bin__/actionpackage_desc.paacdesc"
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def stored(tmp_path, monkeypatch):
    monkeypatch.setenv("CDMW_TEMP_CACHE_ROOT", str(tmp_path / "cache"))

    def make(path: str, payload: bytes) -> ArchiveEntry:
        folder = tmp_path / "game" / "0008"
        folder.mkdir(parents=True, exist_ok=True)
        paz = folder / f"{len(list(folder.glob('*.paz')))}.paz"
        paz.write_bytes(payload)
        return ArchiveEntry(path, folder / "0.pamt", paz, 0, len(payload), len(payload), 0, 0)

    return make


@pytest.fixture
def accelerator(monkeypatch):
    from cdmw.core.archive_accelerator import ARCHIVE_ACCELERATOR_BINARY_NAME, find_native_archive_accelerator

    if find_native_archive_accelerator() is None:
        for root in (REPO, *REPO.parents):
            candidate = root / "native" / "cdmw_archive_accelerator" / "build" / "Release" / ARCHIVE_ACCELERATOR_BINARY_NAME
            if candidate.is_file():
                monkeypatch.setenv("CDMW_ARCHIVE_ACCELERATOR_BIN", str(candidate))
                break
        else:
            pytest.skip("needs the native archive accelerator")


@pytest.fixture(scope="module")
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _wait_idle(dialog, timeout: float = 10.0) -> None:
    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + timeout
    while dialog.busy() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    QApplication.processEvents()
    assert not dialog.busy(), "hex inspector background task did not finish"


# --- pure core codec ----------------------------------------------------------------


def test_decode_spans_and_field_annotations_for_paac_paacdesc_and_raw():
    data = set_animation_resources(chart_bytes(), 0, mask_part="FullBody", paired_lower_clip=CLIPS[1])
    chart = decode_action_chart(data, virtual_path=CHART_PATH)

    paac_spans = decode_hex_spans(data, CHART_PATH)
    assert any(span.category == "animation" and span.name.startswith("Animation[0] ") for span in paac_spans)
    assert any(span.category == "node" and span.name.startswith("Node[0] ") for span in paac_spans)

    anim0_base = chart.animations[0].offset
    note_mask = describe_offset_field(data, anim0_base + 0x46, CHART_PATH, chart=chart)
    assert note_mask is not None and "+0x46 mask_part_index" in note_mask.label and "FullBody" in note_mask.value_text
    note_clip = describe_offset_field(data, anim0_base + 0x9C, CHART_PATH, chart=chart)
    assert note_clip is not None and "+0x9C clip_index" in note_clip.label and CLIPS[0] in note_clip.value_text
    note_lower = describe_offset_field(data, anim0_base + 0xA0, CHART_PATH, chart=chart)
    assert note_lower is not None and "+0xA0 paired_lower_clip_index" in note_lower.label and CLIPS[1] in note_lower.value_text
    note_hash = describe_offset_field(data, anim0_base + 0x1C, CHART_PATH, chart=chart)
    assert note_hash is not None and "+0x1C paired_lower_clip_hash" in note_hash.label

    node0_base = chart.nodes[0].offset
    assert "+0x18 node_name_hash" in describe_offset_field(data, node0_base + 0x18, CHART_PATH, chart=chart).label
    assert "+0xF0 node_mode_byte" in describe_offset_field(data, node0_base + 0xF0, CHART_PATH, chart=chart).label
    assert "+0x100 node_flag_byte" in describe_offset_field(data, node0_base + 0x100, CHART_PATH, chart=chart).label

    info = interpret_offset(data, anim0_base + 0x46, paac_spans, virtual_path=CHART_PATH, chart=chart)
    assert info.u16 == 1 and info.field_note == note_mask and info.spans

    desc_data = descriptor_bytes()
    desc_spans = decode_hex_spans(desc_data, DESC_PATH)
    assert [span.category for span in desc_spans] == ["strings", "header", "table", "table"]
    assert decode_hex_spans(b"\x01\x02\x03\x04", "misc/data.bin") == ()


def test_offset_hex_typed_encoding_patching_and_search():
    assert parse_offset_text("1DF", 1024) == 0x1DF
    assert parse_offset_text("0x20", 1024) == 32
    assert parse_offset_text("$10", 1024) == 16
    assert parse_offset_text("d:479", 1024) == 479
    assert parse_offset_text("dec:100", 1024) == 100
    for bad in ("", "xyz", "-1", "400", "d:1024"):
        with pytest.raises(ValueError):
            parse_offset_text(bad, 1024)

    assert parse_hex_bytes("14 00, 0xFF") == b"\x14\x00\xFF"
    assert parse_hex_bytes("DEADBEEF") == b"\xDE\xAD\xBE\xEF"
    for bad_hex in ("", "123", "GG 00"):
        with pytest.raises(ValueError):
            parse_hex_bytes(bad_hex)

    assert encode_typed_value("hex", "0A 0B") == b"\x0A\x0B"
    assert encode_typed_value("u8", "255") == b"\xFF"
    assert encode_typed_value("i8", "-1") == b"\xFF"
    assert encode_typed_value("u16", "0x0014") == b"\x14\x00"
    assert encode_typed_value("i16", "-2") == struct.pack("<h", -2)
    assert encode_typed_value("u32", "305419896") == struct.pack("<I", 0x12345678)
    assert encode_typed_value("i32", "-12345") == struct.pack("<i", -12345)
    assert encode_typed_value("f32", "1.5") == struct.pack("<f", 1.5)
    with pytest.raises(ValueError):
        encode_typed_value("u8", "256")
    with pytest.raises(ValueError):
        encode_typed_value("f32", "nan")

    orig = b"ABCD____EFGH____"
    patched = apply_in_place_patch(apply_in_place_patch(orig, 4, b"12"), 12, b"99")
    assert len(patched) == len(orig)
    assert coalesce_byte_patches(orig, patched) == (
        BytePatch(4, b"__", b"12"),
        BytePatch(12, b"__", b"99"),
    )
    with pytest.raises(ValueError):
        apply_in_place_patch(orig, len(orig) - 1, b"12")

    hay = b"alpha beta alpha gamma"
    assert find_bytes(hay, b"alpha", start=0) == 0
    assert find_bytes(hay, b"alpha", start=1) == 11
    assert find_bytes(hay, b"alpha", start=15, backwards=True) == 11
    assert find_bytes(hay, b"missing", start=0) == -1


def test_validate_patched_file_reports_valid_and_broken_structures():
    paac = chart_bytes()
    assert validate_patched_file(paac, CHART_PATH)[0] is True
    broken_paac = apply_in_place_patch(paac, 0, b"\xFF\xFF\xFF\xFF")
    ok_paac, msg_paac = validate_patched_file(broken_paac, CHART_PATH)
    assert ok_paac is False and msg_paac.startswith("Structural warning:")

    desc = descriptor_bytes()
    assert validate_patched_file(desc, DESC_PATH)[0] is True
    broken_desc = apply_in_place_patch(desc, 0, b"\xFF\xFF")
    ok_desc, msg_desc = validate_patched_file(broken_desc, DESC_PATH)
    assert ok_desc is False and msg_desc.startswith("Structural warning:")

    assert validate_patched_file(b"\x00\x01\x02", "misc/blob.bin")[0] is True


# --- export service -----------------------------------------------------------------


def test_hex_patch_export_loose_and_dmm_mod_round_trip(stored, tmp_path, accelerator):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt

    orig = chart_bytes()
    edited = apply_in_place_patch(orig, 0x10, b"\xAA\xBB")
    loose_target = tmp_path / "loose" / "sword_upper.paac"
    written_loose = write_patched_loose_file(edited, loose_target)
    assert written_loose == loose_target and loose_target.read_bytes() == edited

    entry = stored(CHART_PATH, orig)
    mods_root = tmp_path / "mods"
    result = write_hex_patch_dmm_mod(
        entry,
        orig,
        edited,
        parent=mods_root,
        title="Kliff Mask Patch",
        description="Test hex patch",
        author="tester",
        version="1.2",
    )
    assert result.folder == mods_root / "Kliff Mask Patch"
    assert not result.replaced
    assert result.group == DMM_ARCHIVE_GROUP
    assert result.patch_count == 1 and result.changed_bytes == 2

    packaged = parse_archive_pamt(result.folder / DMM_ARCHIVE_GROUP / "0.pamt")
    assert [item.path for item in packaged] == [CHART_PATH]
    assert read_archive_entry_data(packaged[0])[0] == edited
    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"] == HEX_PATCH_GENERATOR
    assert manifest["structure"] == "archive_group" and manifest["archive_group"] == DMM_ARCHIVE_GROUP
    assert manifest["byte_patches"] == [{"offset": "0x10", "old": orig[0x10:0x12].hex(" ").upper(), "new": "AA BB"}]
    assert json.loads((result.folder / "modinfo.json").read_text(encoding="utf-8"))["name"] == "Kliff Mask Patch"
    assert "0x00000010:" in (result.folder / "README.txt").read_text(encoding="utf-8")

    again = write_hex_patch_dmm_mod(entry, orig, edited, parent=mods_root, title="Kliff Mask Patch")
    assert again.replaced is True

    foreign = mods_root / "ForeignMod"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("do not delete", encoding="utf-8")
    with pytest.raises(ValueError, match="CDMW did not write it"):
        hex_patch_mod_destination(mods_root, "ForeignMod")

    other_cdmw = mods_root / "OtherCdmwMod"
    other_cdmw.mkdir()
    (other_cdmw / "manifest.json").write_text(json.dumps({"generator": "Crimson Desert Mod Workbench - other"}), encoding="utf-8")
    with pytest.raises(ValueError, match="not a hex patch mod"):
        hex_patch_mod_destination(mods_root, "OtherCdmwMod")

    with pytest.raises(ValueError, match="no byte changes"):
        write_hex_patch_dmm_mod(entry, orig, orig, parent=mods_root, title="NoChanges")
    with pytest.raises(ValueError, match="exact file size"):
        write_hex_patch_dmm_mod(entry, orig, edited + b"\x00", parent=mods_root, title="BadSize")


# --- headless Qt model & dialog -----------------------------------------------------


def test_hex_table_model_virtualizes_large_buffer(qt_app):
    from cdmw.ui.archive_browser.hex_inspector_dialog import HexTableModel

    payload = b"\x00" * (2 * 1024 * 1024)
    model = HexTableModel(payload, spans=(HexSpan("Header", 0, 16, "header"),))
    assert model.rowCount() == (2 * 1024 * 1024) // 16
    assert model.columnCount() == 17
    assert not model.has_changes()
    assert model.data(model.index(0, 0)) == "00"
    assert model.data(model.index(0, 16)) == "." * 16

    model.set_bytes(32, b"AB")
    assert model.has_changes()
    assert model.data(model.index(2, 0)) == "41"
    assert model.data(model.index(2, 16)).startswith("AB")


def test_hex_inspector_dialog_navigation_search_patching_undo_and_close(qt_app, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from cdmw.ui.archive_browser.hex_inspector_dialog import HexInspectorDialog

    data = chart_bytes()
    chart = decode_action_chart(data, virtual_path=CHART_PATH)
    spans = decode_hex_spans(data, CHART_PATH)
    anim0_mask_off = chart.animations[0].offset + 0x46

    dialog = HexInspectorDialog(data, virtual_path=CHART_PATH, spans=spans, chart=chart)
    assert dialog.hex_view.property("_cdmwKeepFixedColumns") is True
    assert dialog.typed_table.property("_cdmwKeepFixedColumns") is True
    # Read-only by default.
    assert not dialog.advanced_edit_checkbox.isChecked()
    assert not dialog.patch_group.isEnabled()
    assert not dialog.save_loose_button.isEnabled()
    assert not dialog.export_dmm_button.isEnabled()
    assert dialog.validation_label.text().startswith("Valid .paac structure")

    # Go to offset and inspect known field.
    dialog.goto_edit.setText(f"0x{anim0_mask_off:X}")
    dialog.goto_button.click()
    assert f"0x{anim0_mask_off:08X}" in dialog.offset_info_label.text()
    assert "+0x46 mask_part_index" in dialog.field_note_label.text()

    # Section jump and Text/Hex Find.
    node_idx = next(i for i in range(dialog.section_combo.count()) if "Node[0]" in dialog.section_combo.itemText(i))
    dialog.section_combo.setCurrentIndex(node_idx)
    dialog.section_combo.activated.emit(node_idx)
    assert f"0x{chart.nodes[0].offset:08X}" in dialog.offset_info_label.text()

    dialog.find_mode_combo.setCurrentIndex(1)  # ASCII text
    dialog.find_edit.setText("cd_phm")
    dialog.find_next_button.click()
    assert "Found at 0x" in dialog.status_label.text()

    dialog.find_mode_combo.setCurrentIndex(0)  # Hex bytes
    dialog.find_edit.setText(f"{data[0]:02X} {data[1]:02X}")
    dialog.find_next_button.click()
    assert "Found at 0x" in dialog.status_label.text()

    # Enable Advanced patching and apply u16 + hex patches.
    dialog.advanced_edit_checkbox.setChecked(True)
    assert dialog.patch_group.isEnabled()

    dialog.jump_to_offset(anim0_mask_off)
    dialog.patch_type_combo.setCurrentText("u16")
    dialog.patch_value_edit.setText("0")
    dialog.apply_patch_button.click()
    assert dialog.has_changes()
    assert dialog.diff_list.count() == 1
    assert dialog.diff_list.currentRow() == 0
    assert dialog.typed_table.item(2, 1).text().startswith("0 ")

    # Undo and Redo.
    dialog.undo_button.click()
    assert not dialog.has_changes()
    dialog.redo_button.click()
    assert dialog.has_changes()

    # Second patch, then Revert Selected Patch, then Reset All.
    dialog.jump_to_offset(0)
    dialog.patch_type_combo.setCurrentText("Hex bytes")
    dialog.patch_value_edit.setText("FF FF FF FF")
    dialog.apply_patch_button.click()
    assert "Structural warning:" in dialog.validation_label.text()
    assert dialog.diff_list.count() == 2

    dialog.diff_list.setCurrentRow(0)
    dialog.revert_patch_button.click()
    assert dialog.diff_list.count() == 1

    dialog.reset_all_button.click()
    assert not dialog.has_changes()
    assert dialog.diff_list.count() == 0

    # Reject prompt when dirty: stays open on No, closes on Yes.
    dialog.jump_to_offset(anim0_mask_off)
    dialog.patch_type_combo.setCurrentText("u16")
    dialog.patch_value_edit.setText("1")
    dialog.apply_patch_button.click()
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.No)
    dialog.reject()
    assert dialog.has_changes() and dialog.result() == 0
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    dialog.reject()


def test_hex_inspector_export_worker_completes_and_waits_for_thread(qt_app):
    from cdmw.ui.archive_browser.hex_inspector_dialog import HexInspectorDialog

    data = chart_bytes()
    written: list[tuple[bytes, object]] = []
    done_calls: list[tuple[object, object]] = []

    def _writer(edited: bytes, plan: object, log) -> str:
        log("writing")
        written.append((edited, plan))
        return "ok-result"

    dialog = HexInspectorDialog(
        data,
        virtual_path=CHART_PATH,
        export_details=lambda edited, patches: ("plan", len(patches)),
        export_writer=_writer,
        export_done=lambda plan, res: done_calls.append((plan, res)),
    )
    dialog.advanced_edit_checkbox.setChecked(True)
    dialog.jump_to_offset(0x10)
    dialog.patch_type_combo.setCurrentText("Hex bytes")
    dialog.patch_value_edit.setText("14 00")
    dialog.apply_patch_button.click()
    dialog.export_dmm_button.click()
    _wait_idle(dialog)

    assert len(written) == 1
    assert written[0][1] == ("plan", 1)
    assert done_calls == [(("plan", 1), "ok-result")]
    assert dialog.result_bytes == written[0][0]
    assert dialog.result() == dialog.DialogCode.Accepted
