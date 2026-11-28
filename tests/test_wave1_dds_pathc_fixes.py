from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from cdmw.core import archive_extraction, texture_native_rgba
from cdmw.core.archive_extraction import _dds_surface_size, reconstruct_partial_dds
from cdmw.core.archive_preview_support import PathcCollection
from cdmw.core.dds_native import inspect_dds_native
from cdmw.core.pathc_format import (
    PathcEntry,
    PathcTable,
    block_infos_for,
    encode_pathc,
    pathc_checksum,
    register_dds,
    register_texture,
    validate_dds_payload,
)
from cdmw.core.texture_native import (
    _dds_decode_rejection_reason,
    _decode_request_payload,
    _validate_staged_dds,
    decode_dds_preview_with_directxtex,
    default_png_source_color_policy,
    encode_dds_with_directxtex,
    find_directxtex_texture_binary,
    NativeTextureDecodeRequest,
    NativeTextureEncodeRequest,
)
from cdmw.core.texture_native_rgba import decode_dds_rgba8_with_directxtex
from cdmw.core.texture_pipeline.inspection import (
    parse_dds,
    validate_dds_payload_size,
)
from cdmw.core.texture_pipeline.manifest import build_incremental_manifest_entry
from cdmw.core.texture_pipeline.preview import stage_dds_to_pngs
from cdmw.domain.textures.original_output import TextureOutputRefused, original_texture_output
from cdmw.domain.textures.output import (
    apply_automatic_texture_rule_adjustments,
    apply_texture_rule_to_output_settings,
    apply_texture_workflow_output_override,
)
from cdmw.domain.textures.semantics import TextureUpscaleDecision
from cdmw.models import (
    ArchiveEntry,
    DdsInfo,
    DdsOutputSettings,
    TextureRule,
    TextureWorkflowDdsOverride,
)


def _make_dx9_dds(
    *,
    width: int = 8,
    height: int = 8,
    mips: int = 1,
    flags: int = 0x1 | 0x2 | 0x4 | 0x1000,
    pf_flags: int = 0x4,
    fourcc: bytes = b"DXT1",
    bit_count: int = 0,
    masks: tuple[int, int, int, int] = (0, 0, 0, 0),
    caps2: int = 0,
    depth: int = 1,
    payload: bytes = b"",
) -> bytes:
    header = bytearray(128)
    header[:4] = b"DDS "
    if mips > 1:
        flags |= 0x20000
    if depth > 1:
        flags |= 0x800000
    struct.pack_into("<7I", header, 4, 124, flags, height, width, 0, depth, mips)
    struct.pack_into(
        "<2I4s5I",
        header,
        76,
        32,
        pf_flags,
        fourcc,
        bit_count,
        masks[0],
        masks[1],
        masks[2],
        masks[3],
    )
    caps = 0x1000 | (0x400008 if mips > 1 else 0)
    struct.pack_into("<2I", header, 108, caps, caps2)
    return bytes(header) + payload


def _make_dx10_dds(
    dxgi_format: int,
    *,
    width: int = 8,
    height: int = 8,
    mips: int = 1,
    resource_dim: int = 3,
    misc_flag: int = 0,
    array_size: int = 1,
    misc_flags2: int = 0,
    payload: bytes = b"",
) -> bytes:
    header = bytearray(_make_dx9_dds(width=width, height=height, mips=mips, fourcc=b"DX10"))
    dx10 = struct.pack("<5I", dxgi_format, resource_dim, misc_flag, array_size, misc_flags2)
    return bytes(header[:128]) + dx10 + payload


def _parse_bytes(tmp_path: Path, name: str, raw: bytes) -> DdsInfo:
    p = tmp_path / name
    p.write_bytes(raw)
    return parse_dds(p)


@pytest.mark.skipif(find_directxtex_texture_binary() is None, reason="cd-texture-dx binary missing")
def test_native_assume_srgb_ignores_gama_100000_and_decodes_srgb_modes(tmp_path):
    arr = np.full((8, 8, 4), [128, 64, 32, 255], dtype=np.uint8)
    plain_png = tmp_path / "plain.png"
    gama_png = tmp_path / "gama.png"
    Image.fromarray(arr, "RGBA").save(plain_png)

    # Explicitly inject gAMA=100000 (linear tag that previously fooled WIC_FLAGS_DEFAULT_SRGB)
    png_bytes = bytearray(plain_png.read_bytes())
    gama_chunk_data = struct.pack(">I", 100000)
    crc = zlib.crc32(b"gAMA" + gama_chunk_data) & 0xFFFFFFFF
    gama_chunk = struct.pack(">I", 4) + b"gAMA" + gama_chunk_data + struct.pack(">I", crc)
    ihdr_end = 8 + 4 + 4 + 13 + 4
    gama_png.write_bytes(bytes(png_bytes[:ihdr_end]) + gama_chunk + bytes(png_bytes[ihdr_end:]))

    out_plain = tmp_path / "plain.dds"
    out_gama = tmp_path / "gama.dds"
    assert encode_dds_with_directxtex(
        plain_png, out_plain, dds_format="R8G8B8A8_UNORM_SRGB", width=8, height=8, mip_count=1, source_color_policy="assume_srgb"
    )
    assert encode_dds_with_directxtex(
        gama_png, out_gama, dds_format="R8G8B8A8_UNORM_SRGB", width=8, height=8, mip_count=1, source_color_policy="assume_srgb"
    )
    # Exact encoded bytes must be identical (no bogus gamma 1.0 -> 2.2 double-lift).
    assert out_plain.read_bytes() == out_gama.read_bytes()
    px_raw = out_gama.read_bytes()[148:152]
    assert tuple(px_raw) == (128, 64, 32, 255)

    # Decode with srgb="off" vs srgb="srgb" on an sRGB DDS
    dec_srgb = tmp_path / "dec_srgb.png"
    dec_linear = tmp_path / "dec_linear.png"
    assert decode_dds_preview_with_directxtex(out_gama, dec_srgb, max_dimension=0, srgb="srgb")
    assert decode_dds_preview_with_directxtex(out_gama, dec_linear, max_dimension=0, srgb="off")
    assert b"sRGB" in dec_srgb.read_bytes()
    assert b"sRGB" not in dec_linear.read_bytes()
    rgb_srgb = np.array(Image.open(dec_srgb).convert("RGBA"))[0, 0]
    assert tuple(rgb_srgb) == (128, 64, 32, 255)

    # Downscaled sRGB checkerboard: linear-light resize averages to ~187, whereas srgb="off" averages bytes (~128)
    cb_arr = np.zeros((8, 8, 4), dtype=np.uint8)
    cb_arr[::2, ::2] = 255
    cb_arr[1::2, 1::2] = 255
    cb_arr[..., 3] = 255
    cb_png = tmp_path / "cb.png"
    cb_dds = tmp_path / "cb.dds"
    Image.fromarray(cb_arr, "RGBA").save(cb_png)
    assert encode_dds_with_directxtex(
        cb_png, cb_dds, dds_format="R8G8B8A8_UNORM_SRGB", width=8, height=8, mip_count=1, source_color_policy="assume_srgb"
    )
    cb_srgb_down = tmp_path / "cb_srgb.png"
    cb_off_down = tmp_path / "cb_off.png"
    assert decode_dds_preview_with_directxtex(cb_dds, cb_srgb_down, max_dimension=4, srgb="srgb")
    assert decode_dds_preview_with_directxtex(cb_dds, cb_off_down, max_dimension=4, srgb="off")
    mean_srgb = int(np.array(Image.open(cb_srgb_down).convert("RGBA"))[..., 0].mean())
    mean_off = int(np.array(Image.open(cb_off_down).convert("RGBA"))[..., 0].mean())
    assert 170 <= mean_srgb <= 205
    assert 115 <= mean_off <= 140


@pytest.mark.skipif(find_directxtex_texture_binary() is None, reason="cd-texture-dx binary missing")
def test_native_bc5_snorm_1x1_full_mips_renormalize_and_uint_refusal(tmp_path):
    arr = np.zeros((8, 8, 4), dtype=np.uint8)
    arr[:, :4, :2] = 0
    arr[:, 4:, :2] = 255
    arr[..., 3] = 255
    src_png = tmp_path / "snorm.png"
    Image.fromarray(arr, "RGBA").save(src_png)
    snorm_dds = tmp_path / "snorm.dds"
    assert encode_dds_with_directxtex(
        src_png,
        snorm_dds,
        dds_format="BC5_SNORM",
        width=8,
        height=8,
        mip_count=0,
        mip_alpha_policy="separate",
    )
    decoded_snorm = decode_dds_rgba8_with_directxtex(snorm_dds)
    assert decoded_snorm is not None
    assert int(decoded_snorm[0, 0, 0]) <= 8
    assert int(decoded_snorm[0, 7, 0]) >= 247

    # 1x1 full mip chain (mip_count=0) must not fail with E_INVALIDARG
    one_px = tmp_path / "one.png"
    Image.new("RGBA", (1, 1), (10, 20, 30, 255)).save(one_px)
    one_dds = tmp_path / "one.dds"
    report = encode_dds_with_directxtex(one_px, one_dds, dds_format="R8G8B8A8_UNORM", width=1, height=1, mip_count=0)
    assert report and parse_dds(one_dds).mip_count == 1

    # Integer DXGI formats must be explicitly refused by encoder
    uint_dds = tmp_path / "bad_uint.dds"
    assert encode_dds_with_directxtex(one_px, uint_dds, dds_format="R8_UINT", width=1, height=1, mip_count=1) is None
    assert not uint_dds.exists()


def test_pathc_format_2_to_5_mips_uncompressed_numeric_fourcc_checksum_and_dlc_order():
    # 1 mip -> (mip0, mip0, 0, 0)
    h1 = _make_dx9_dds(width=8, height=8, mips=1, fourcc=b"DXT1")
    assert struct.unpack("<4I", block_infos_for(h1 + bytes(32))) == (32, 32, 0, 0)

    # 2..5 mips -> (0, 0, 0, 0)
    h4 = _make_dx9_dds(width=16, height=16, mips=4, fourcc=b"DXT1")
    assert struct.unpack("<4I", block_infos_for(h4 + bytes(128 + 32 + 8 + 8))) == (0, 0, 0, 0)

    # >=6 mips -> top 4 mip sizes
    h6 = _make_dx9_dds(width=32, height=32, mips=6, fourcc=b"BC5U")
    assert struct.unpack("<4I", block_infos_for(h6 + bytes(1024 + 256 + 64 + 16 + 16 + 16))) == (1024, 256, 64, 16)

    # DX10 uncompressed R8G8_UNORM (49, 2 bpp) -> 32x32 mip0=2048
    dx10_r8g8_hdr = _make_dx10_dds(49, width=32, height=32, mips=6)
    dx10_r8g8_full = dx10_r8g8_hdr + bytes(2048 + 512 + 128 + 32 + 8 + 2)
    assert struct.unpack("<4I", block_infos_for(dx10_r8g8_hdr)) == (2048, 512, 128, 32)
    assert validate_dds_payload(dx10_r8g8_full).mip_bytes[:4] == (2048, 512, 128, 32)

    # Numeric FourCC 116 (R32G32B32A32_FLOAT, 16 bpp) -> 32x32 mip0=16384
    fourcc_116 = _make_dx9_dds(width=32, height=32, mips=1, pf_flags=0x4, fourcc=struct.pack("<I", 116))
    assert struct.unpack("<4I", block_infos_for(fourcc_116)) == (16384, 16384, 0, 0)

    # Case-insensitive checksum
    assert pathc_checksum("Character/Model/Tex.dds") == pathc_checksum("character/model/tex.dds")

    # DLC precedence via register_texture(reversed(reference_tables)) and PathcCollection collision leading-'/' resolution
    t_empty = PathcTable(reserved=0, header_size=148, headers=(), entries=(), collisions=(), filenames=b"")
    dds_base = _make_dx10_dds(98, width=8, height=8, mips=1) + bytes(64)
    dds_dlc = _make_dx10_dds(98, width=16, height=16, mips=1) + bytes(256)
    t_base = register_dds(t_empty, "char/a.dds", dds_base, tag=0)
    t_dlc = register_dds(t_empty, "char/a.dds", dds_dlc, tag=0)
    out_tbl = register_texture(t_empty, "char/clone.dds", like="char/a.dds", dds_header=dds_dlc, reference_tables=(t_base, t_dlc))
    assert struct.unpack_from("<I", out_tbl.headers[out_tbl.find("char/clone.dds").header_index], 12)[0] == 16

    coll_name = b"Char/Coll.DDS\x00"
    csum = pathc_checksum("Char/Coll.DDS")
    coll_entry = PathcEntry(checksum=csum, header_index=0xFFFF, collision_start=0, collision_end=1, block_infos=bytes(16))
    coll_row = struct.pack("<IHH16s", 0, 0, 0, bytes(16))
    tbl_with_coll = PathcTable(
        reserved=0,
        header_size=152,
        headers=(dds_base[:148] + b"\x00\x00\x00\x00",),
        entries=(coll_entry,),
        collisions=(coll_row,),
        filenames=coll_name,
    )
    coll = PathcCollection(Path("0.pathc"), raw_data=encode_pathc(tbl_with_coll))
    assert coll.lookup_file("/Char/Coll.dds") is not None
    assert coll.lookup_file("char/coll.dds") is not None


def test_dds_inspection_extended_formats_non2d_and_payload_validation(tmp_path):
    rxgb = _make_dx9_dds(width=8, height=8, mips=1, pf_flags=0x4, fourcc=b"RXGB", payload=bytes(64))
    dxt2 = _make_dx9_dds(width=8, height=8, mips=1, pf_flags=0x4, fourcc=b"DXT2", payload=bytes(64))
    a8l8 = _make_dx9_dds(width=8, height=8, mips=1, pf_flags=0x20001, fourcc=b"\x00\x00\x00\x00", bit_count=16, masks=(0xFF, 0, 0, 0xFF00), payload=bytes(128))
    f36 = _make_dx9_dds(width=8, height=8, mips=1, pf_flags=0x4, fourcc=struct.pack("<I", 36), payload=bytes(512))
    r16g16 = _make_dx10_dds(35, width=8, height=8, mips=1, payload=bytes(256))

    for idx, (raw, exp_fmt) in enumerate(
        (
            (rxgb, "BC3_UNORM"),
            (dxt2, "BC2_UNORM"),
            (a8l8, "R8G8_UNORM"),
            (f36, "R16G16B16A16_UNORM"),
            (r16g16, "R16G16_UNORM"),
        )
    ):
        native = inspect_dds_native(raw)
        assert native.format_name == exp_fmt and native.reason == ""
        parsed = _parse_bytes(tmp_path, f"fmt_{idx}.dds", raw)
        assert parsed.dds_format == exp_fmt and parsed.layout_kind == ""

    # Non-2D / cube / volume / array rejection + payload calculation
    cube_hdr = _make_dx10_dds(98, width=8, height=8, mips=1, misc_flag=0x4, array_size=1)
    assert "cubemap" in inspect_dds_native(cube_hdr).reason.lower()
    cube_parsed = _parse_bytes(tmp_path, "cube.dds", cube_hdr)
    assert cube_parsed.layout_kind == "cubemap"
    ok_cube, _, _, _ = validate_dds_payload_size(cube_hdr + bytes(6 * 64))
    assert ok_cube
    ok_short, _, _, _ = validate_dds_payload_size(cube_hdr + bytes(64))
    assert not ok_short

    with pytest.raises(TextureOutputRefused, match="cubemap"):
        original_texture_output(cube_parsed)
    with pytest.raises(TextureOutputRefused, match="cannot write"):
        original_texture_output(DdsInfo(width=8, height=8, mip_count=1, dds_format="R16_UINT", source_path=tmp_path / "u.dds"))


def test_output_settings_dx9_preservation_unknown_colorspace_and_mip_clamping(tmp_path):
    assert default_png_source_color_policy("BC7_UNORM_SRGB") == "assume_srgb"
    assert default_png_source_color_policy("BC5_UNORM") == "ignore_srgb_metadata"

    # Legacy DX9 BC3 (is_dx10=False, unknown alpha mode) preserves "unknown" rather than forcing DX10 straight
    legacy_info = DdsInfo(
        width=64,
        height=64,
        mip_count=4,
        dds_format="BC3_UNORM",
        source_path=tmp_path / "dx9.dds",
        has_alpha=True,
        colorspace_intent="linear_data",
        is_dx10=False,
        dx10_alpha_mode="unknown",
    )
    settings = DdsOutputSettings(
        dds_format="BC3_UNORM",
        mip_count=4,
        width=64,
        height=64,
        resize_to_dimensions=False,
        dds_alpha_mode="unknown",
    )
    decision = TextureUpscaleDecision(
        path="armor_d.dds",
        texture_type="color",
        semantic_subtype="albedo",
        semantic_confidence=100,
        should_upscale=True,
        recommended_colorspace="unknown",
        format_strategy="match",
        recommended_dds_format="BC3_UNORM",
        preserve_alpha=True,
        alpha_mode="cutout",
    )
    adjusted = apply_automatic_texture_rule_adjustments(
        settings,
        Path("armor_d.dds"),
        legacy_info,
        has_alpha=True,
        preset="balanced",
        semantic_decision=decision,
        prefer_manual_visible_format=True,
    )
    assert adjusted.dds_format == "BC3_UNORM"
    assert adjusted.dds_alpha_mode == "unknown"
    assert adjusted.source_color_policy == "ignore_srgb_metadata"

    overridden = apply_texture_workflow_output_override(
        settings,
        TextureWorkflowDdsOverride(format_value="BC7_UNORM", size_value="png", mip_value="12"),
        dds_info=legacy_info,
        note_label="override",
        png_width=128,
        png_height=128,
    )
    assert overridden.width == 128 and overridden.height == 128
    assert overridden.mip_count == 8

    ruled, _note = apply_texture_rule_to_output_settings(
        settings,
        TextureRule(pattern="*", format_value="BC1_UNORM", size_value="original", mip_value="99"),
        png_width=16,
        png_height=16,
        dds_info=DdsInfo(width=16, height=16, mip_count=5, dds_format="BC1_UNORM", source_path=tmp_path / "dx9.dds"),
    )
    assert ruled is not None
    assert ruled.width == 16 and ruled.height == 16 and ruled.mip_count == 5


def test_texture_native_payload_zero_preservation_lock_and_staged_validation(tmp_path):
    assert hasattr(texture_native_rgba, "_HELPERS_WITHOUT_RAW_LOCK")
    req = NativeTextureDecodeRequest(input_path=tmp_path / "a.dds", output_path=tmp_path / "a.png", max_dimension=0, requested_mip=0, srgb="off")
    payload = _decode_request_payload(req)
    assert payload["max_dimension"] == 0 and payload["requested_mip"] == 0 and payload["srgb"] == "off"

    header = _make_dx10_dds(98, width=8, height=8, mips=2)
    png_in = tmp_path / "in.png"
    Image.new("RGBA", (8, 8), (0, 0, 0, 255)).save(png_in)
    bad = tmp_path / "trunc.dds"
    bad.write_bytes(header + bytes(40))
    assert _dds_decode_rejection_reason(bad)
    req_enc = NativeTextureEncodeRequest(input_path=png_in, output_path=bad, dds_format="BC7_UNORM", width=8, height=8, mip_count=2)
    with pytest.raises(ValueError):
        _validate_staged_dds(bad, req_enc, {"format": "BC7_UNORM", "width": 8, "height": 8, "mip_count": 2})


def test_archive_extraction_non_pot_uncompressed_and_header_clear(monkeypatch, tmp_path):
    # Non-POT 100x100 numeric FourCC 116 (16 bpp): surface = 100*100*16 = 160000
    assert _dds_surface_size(100, 100, 0, struct.pack("<I", 116), pf_flags=0x4) == 160000
    # Non-POT 144x140 DX10 R8G8B8A8_UNORM (28, 4 bpp): surface = 144*140*4 = 80640
    assert _dds_surface_size(144, 140, 28, b"DX10", pf_flags=0x4) == 80640

    # reconstruct_partial_dds clears bytes 32:48 on single-chunk partial DDS (2 mips)
    hdr = bytearray(_make_dx9_dds(width=100, height=100, mips=2, pf_flags=0x4, fourcc=struct.pack("<I", 116)))
    struct.pack_into("<IIII", hdr, 32, 160000, 160000, 777, 555)
    monkeypatch.setattr(archive_extraction, "get_archive_partial_dds_header", lambda _e: bytes(hdr))
    entry = ArchiveEntry("tex/a.dds", tmp_path / "a.pamt", tmp_path / "a.paz", 0, 1, 1, 0, 0)
    raw_tail = bytes(160000 + 50 * 50 * 16)
    reconstructed = reconstruct_partial_dds(entry, bytes(hdr) + raw_tail)
    assert reconstructed[32:48] == bytes(16)
    assert len(reconstructed) == 128 + len(raw_tail)


def test_staging_recheck_does_not_skip_mismatched_png_bit_depth_and_manifest_backend(tmp_path, monkeypatch):
    orig = tmp_path / "orig"
    stage = tmp_path / "stage"
    orig.mkdir()
    stage.mkdir()
    dds_path = orig / "height.dds"
    dds_path.write_bytes(_make_dx10_dds(56, width=4, height=4, mips=1))  # R16_UNORM
    stale_png = stage / "height.png"
    Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(stale_png)
    # Force stale PNG mtime newer than source DDS
    dds_mtime = dds_path.stat().st_mtime_ns
    os.utime(stale_png, ns=(dds_mtime + 10_000_000, dds_mtime + 10_000_000))

    called = []
    from cdmw.core.texture_pipeline import preview as preview_mod

    def fake_preview(source, **kwargs):
        called.append(kwargs.get("output_pixel_type"))
        out = stage / "height_16.png"
        Image.fromarray(np.full((4, 4), 1000, dtype=np.uint16)).save(out)
        return out

    monkeypatch.setattr(preview_mod, "ensure_dds_display_preview_png", fake_preview)
    config = SimpleNamespace(enable_dds_staging=True, dds_staging_root=stage, original_dds_root=orig, dry_run=False)
    plan = [SimpleNamespace(dds_path=dds_path, path_kind="technical_high_precision_path", alpha_policy="none")]
    failures = stage_dds_to_pngs(config, plan)
    assert failures == {}
    assert called == ["gray16"]

    # Manifest includes native_backend
    png = tmp_path / "p.png"
    out = tmp_path / "out.dds"
    png.write_bytes(b"123")
    out.write_bytes(b"123")
    info = DdsOutputSettings(dds_format="BC7_UNORM", mip_count=1, width=4, height=4, resize_to_dimensions=False)
    entry = build_incremental_manifest_entry(dds_path, png, out, info)
    assert "native_backend" in entry and entry["native_backend"]
