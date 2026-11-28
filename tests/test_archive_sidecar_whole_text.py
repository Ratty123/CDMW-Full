"""A material sidecar is parsed whole, not cut at the text preview limit.

`cd_m0001_00_so_phm_ub_33012.pac_xml` is 508,914 bytes with four material sets.
Cut at the 240,000 byte preview limit it lost the textures of its later sets,
and a preview built from that list failed with `source_dds_unavailable`.
"""
from pathlib import Path

from cdmw.constants import ARCHIVE_TEXT_PREVIEW_LIMIT
from cdmw.core import archive_model_references
from cdmw.domain.archives.format import try_decode_text_like_archive_data
from cdmw.models import ArchiveEntry


def _wrapper(name: str, texture: str) -> str:
    return (
        f'<SkinnedMeshMaterialWrapper ItemID="1" _subMeshName="{name}">\n'
        '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">\n'
        '<MaterialParameterTexture StringItemID="_grimeDiffuseTextureG" _name="_grimeDiffuseTextureG" Index="1">\n'
        f'<ResourceReferencePath_ITexture Name="_value" _path="{texture}"/>\n'
        "</MaterialParameterTexture>\n</Material>\n</SkinnedMeshMaterialWrapper>\n"
    )


def _long_sidecar() -> bytes:
    early = _wrapper("early", "character/texture/early_layer.dds")
    filler = "<!-- padding -->\n" * (ARCHIVE_TEXT_PREVIEW_LIMIT // 17 + 64)
    late = _wrapper("late", "character/texture/cd_texturelayer_002_0023.dds")
    text = f"<SkinnedMeshPropertyCommon>\n{early}{filler}{late}</SkinnedMeshPropertyCommon>\n"
    assert text.index("cd_texturelayer_002_0023") > ARCHIVE_TEXT_PREVIEW_LIMIT
    return text.encode("utf-8")


def test_the_preview_decode_is_cut_and_the_whole_decode_is_not():
    data = _long_sidecar()
    preview = try_decode_text_like_archive_data(data)
    assert preview is not None and len(preview) == ARCHIVE_TEXT_PREVIEW_LIMIT
    assert "cd_texturelayer_002_0023" not in preview
    whole = try_decode_text_like_archive_data(data, limit=None)
    assert whole is not None and len(whole) == len(data)
    assert "cd_texturelayer_002_0023" in whole


def test_a_model_sidecar_keeps_the_textures_past_the_preview_limit(tmp_path: Path, monkeypatch):
    data = _long_sidecar()
    entry = ArchiveEntry(
        path="character/modelproperty/long_armour.pac_xml",
        pamt_path=tmp_path / "0.pamt",
        paz_file=tmp_path / "0.paz",
        offset=0,
        comp_size=len(data),
        orig_size=len(data),
        flags=0,
        paz_index=0,
    )
    monkeypatch.setattr(
        archive_model_references, "read_archive_entry_data",
        lambda _entry, stop_event=None: (data, False, ""),
    )
    with archive_model_references._MODEL_SIDECAR_PARSE_CACHE_LOCK:
        archive_model_references._MODEL_SIDECAR_PARSE_CACHE.clear()
    bindings, *_ = archive_model_references._extract_model_sidecar_entry_bindings_cached(entry)
    textures = {binding.texture_path.replace("\\", "/").lower() for binding in bindings}
    assert "character/texture/early_layer.dds" in textures
    assert "character/texture/cd_texturelayer_002_0023.dds" in textures


def test_sidecar_parse_cache_distinguishes_prepared_overrides_by_sha256(tmp_path: Path):
    import hashlib

    first_xml = _wrapper("armour", "character/texture/first_diff.dds").encode("utf-8")
    second_xml = _wrapper("armour", "character/texture/second_diff.dds").encode("utf-8")
    first_prepared = tmp_path / "first.pac_xml"
    second_prepared = tmp_path / "second.pac_xml"
    first_prepared.write_bytes(first_xml)
    second_prepared.write_bytes(second_xml)

    stock_pamt = tmp_path / "0.pamt"
    stock_paz = tmp_path / "0.paz"
    base_kwargs = dict(
        path="character/modelproperty/shared_armour.pac_xml",
        pamt_path=stock_pamt,
        paz_file=stock_paz,
        offset=128,
        comp_size=len(first_xml),
        orig_size=len(first_xml),
        flags=0,
        paz_index=0,
    )
    first_entry = ArchiveEntry(
        **base_kwargs,
        prepared_path=first_prepared,
        prepared_sha256=hashlib.sha256(first_xml).hexdigest(),
        prepared_size=len(first_xml),
    )
    second_entry = ArchiveEntry(
        **base_kwargs,
        prepared_path=second_prepared,
        prepared_sha256=hashlib.sha256(second_xml).hexdigest(),
        prepared_size=len(second_xml),
    )

    with archive_model_references._MODEL_SIDECAR_PARSE_CACHE_LOCK:
        archive_model_references._MODEL_SIDECAR_PARSE_CACHE.clear()

    first_bindings, *_ = archive_model_references._extract_model_sidecar_entry_bindings_cached(first_entry)
    second_bindings, *_ = archive_model_references._extract_model_sidecar_entry_bindings_cached(second_entry)
    assert {b.texture_path for b in first_bindings} == {"character/texture/first_diff.dds"}
    assert {b.texture_path for b in second_bindings} == {"character/texture/second_diff.dds"}

    # Mutating a prepared override without prepared_sha256 must also invalidate by file stat.
    unhashed = tmp_path / "unhashed.pac_xml"
    third_xml = _wrapper("armour", "character/texture/third_diff.dds").encode("utf-8")
    unhashed.write_bytes(third_xml)
    unhashed_entry = ArchiveEntry(**base_kwargs, prepared_path=unhashed, prepared_size=len(third_xml))
    third_bindings, *_ = archive_model_references._extract_model_sidecar_entry_bindings_cached(unhashed_entry)
    assert {b.texture_path for b in third_bindings} == {"character/texture/third_diff.dds"}

    fourth_xml = _wrapper("armour", "character/texture/fourth_longer_diff.dds").encode("utf-8")
    unhashed.write_bytes(fourth_xml)
    unhashed_updated = ArchiveEntry(**base_kwargs, prepared_path=unhashed, prepared_size=len(fourth_xml))
    fourth_bindings, *_ = archive_model_references._extract_model_sidecar_entry_bindings_cached(unhashed_updated)
    assert {b.texture_path for b in fourth_bindings} == {"character/texture/fourth_longer_diff.dds"}
