"""Read one finished Mesh Editor replacement into a self-contained item model."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from cdmw.core.filesystem import filesystem_path
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.mesh_saved_work_service import (
    KIND_DRAFT, PROJECT_RELATIVE_PATH, WORKSPACE_MANIFEST_NAME, draft_baseline_entries, list_saved_work,
)


@dataclass(frozen=True)
class ReplacementDraft:
    row_id: str
    name: str
    path: str
    digest: str
    generation: str
    game_digest: str
    edit_pass: int


def _path(value):
    return value.replace("\\", "/").lower()


def replacement_drafts(root, *, stop_event=None):
    """List only single-PAC replacements. Opening checks the actual generation and blobs."""
    from cdmw.services.mesh_layer_project_service import (
        MESH_CLOTH_PROJECT_FORMAT, MESH_EXPERIMENTAL_REPLACEMENT_PROJECT_FORMAT,
        MESH_JIGGLE_PROJECT_FORMAT, MESH_REPLACEMENT_PROJECT_FORMAT,
    )

    if not root:
        raise ValueError("Open Create New Item in a workspace with saved Mesh Editor drafts.")
    root = Path(root).resolve()
    choices = []
    for row in list_saved_work(root):
        raise_if_cancelled(stop_event)
        path = _path(row.source_archive_path)
        if (row.kind != KIND_DRAFT or tuple(map(_path, row.game_files)) != (path,)
                or not path.startswith("character/model/") or not path.endswith(".pac")):
            continue
        project = row.folder / PROJECT_RELATIVE_PATH
        if (row.folder.resolve() != row.folder or row.manifest_path.parent != row.folder
                or not project.resolve().is_relative_to(row.folder)):
            continue
        try:
            descriptor = json.loads(filesystem_path(project).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(descriptor, dict) or descriptor.get("format") not in (
                MESH_REPLACEMENT_PROJECT_FORMAT, MESH_EXPERIMENTAL_REPLACEMENT_PROJECT_FORMAT,
                MESH_CLOTH_PROJECT_FORMAT, MESH_JIGGLE_PROJECT_FORMAT):
            continue
        choices.append(ReplacementDraft(row.row_id, row.display_name, path, row.source_sha256,
                                        str(descriptor.get("current_generation_manifest_sha256", "")),
                                        row.game_source_sha256 or row.source_sha256, row.edit_pass))
    return tuple(choices)


def replacement_base(snapshot, target, binding):
    """Recheck the source even on direct package replay, which skips import preparation."""
    from cdmw.services.independent_item_package import virtual_path

    source, digest = binding
    if (not virtual_path(source).startswith("character/model/") or not source.endswith(".pac")
            or PurePosixPath(source).parent != PurePosixPath(_path(target)).parent):
        raise ValueError(f"Choose gear for the same wearer and slot as the draft ({source}). "
                         "Select a template component in the same game model folder.")
    if not snapshot.has_entry(source) or hashlib.sha256(snapshot.payload(source)).hexdigest() != digest:
        raise ValueError(f"The draft's source {source} is missing or changed. Read the archives again "
                         "and save a replacement against the current game file.")
    return source


def _baseline(snapshot, workspace, choice, stop_event):
    """A later pass may start with a previous build's mesh and edited materials."""
    if choice.edit_pass == 1:
        if choice.game_digest != choice.digest:
            raise ValueError("The replacement's original game fingerprint is inconsistent. Save the draft again.")
        return snapshot.payload(choice.path), {}
    mesh, companions = draft_baseline_entries(
        workspace / WORKSPACE_MANIFEST_NAME, snapshot.entry(choice.path), edited_note="Saved replacement")
    if mesh.prepared_sha256 != choice.digest:
        raise ValueError("The replacement's saved base mesh changed. Reopen this edit pass in Mesh Editor.")
    side = {}
    for entry in companions:
        raise_if_cancelled(stop_event)
        side[_path(entry.path)] = filesystem_path(entry.prepared_path).read_bytes()
    return filesystem_path(mesh.prepared_path).read_bytes(), side


def _check_dependencies(snapshot, source, original, baseline, state, stop_event):
    from cdmw.services.new_item_variants import xml_path

    for file in (*state.dependencies, *state.existing_material_textures):
        raise_if_cancelled(stop_event)
        data = baseline.get(_path(file.path))
        if data is None:
            data = snapshot.payload_or_none(file.path)
        if data is not None and state.part_extension and _path(file.path) == xml_path(source):
            # Adding PAC sections also appends wrappers to the captured base
            # sidecar. Replay those copies before comparing it to the game.
            from cdmw.domain.pac_xml_editor import decode_pac_xml_payload, encode_pac_xml_text
            from cdmw.modding.mesh_parser import parse_pac
            from cdmw.modding.pac_part_extension import add_pac_xml_parts
            from cdmw.services.mesh_replacement_materials import material_binding_name, material_binding_names

            parts = parse_pac(original, source).submeshes
            names = material_binding_names(state)
            copies = [(material_binding_name(parts[part.source_index], names), part.name)
                      for part in state.part_extension.parts]
            text, form = decode_pac_xml_payload(data)
            data = encode_pac_xml_text(add_pac_xml_parts(text, copies), form)
        if data != file.data:
            raise ValueError(f"Draft dependency {file.path} is missing or changed. Refresh the replacement in Mesh Editor.")


def _check_separate_edits(workspace):
    from cdmw.services.mesh_draft_textures import MANIFEST_NAME, TEXTURES_FOLDER
    from cdmw.services.mesh_pbr_paint_edit import EDIT_DIRNAME

    for folder in (workspace, workspace / Path(PROJECT_RELATIVE_PATH).parent):
        textures = filesystem_path(folder / TEXTURES_FOLDER / MANIFEST_NAME)
        manifest = json.loads(textures.read_text(encoding="utf-8")) if textures.is_file() else {}
        if (not isinstance(manifest, dict) or manifest.get("textures")
                or any(filesystem_path(folder / EDIT_DIRNAME).glob("edit-*.json"))):
            raise ValueError("Separate Texture Editor or PBR Paint layers cannot be copied. "
                             "Choose a draft with its material maps saved in the replacement.")


def replacement_has_physics(files):
    """Keep authored simulation. Otherwise use the normal collision-only import path."""
    from cdmw.services.new_item_skinning import strip_template_material_physics, strip_template_vertex_physics
    from cdmw.services.new_item_variants import xml_path

    material = files.side_files[xml_path(files.replacement_source[0])]
    return (strip_template_vertex_physics(files.pac_data) != files.pac_data
            or strip_template_material_physics(material) != material)


def _material_files(snapshot, source, baseline, output):
    from cdmw.core.pac_xml_references import parse_pac_xml_references
    from cdmw.core.pathc_format import validate_dds_payload
    from cdmw.services.independent_item_package import virtual_path
    from cdmw.services.new_item_resource_copies import stock_material_names
    from cdmw.services.new_item_variants import xml_path

    material = xml_path(source)
    side = {**baseline, **{_path(file.path): file.data for file in output.companion_files}}
    for path, data in side.items():
        if virtual_path(path).endswith(".dds"):
            validate_dds_payload(data)
        elif path != material:
            raise ValueError(f"Cannot give {path} a private item path. Choose a replacement with PAC materials and DDS maps only.")
    stock_xml = snapshot.payload_or_none(material)
    if material not in side:
        if stock_xml is None:
            raise ValueError(f"Missing material for {source}. Restore its PAC_XML or choose a draft with materials.")
        side[material] = stock_xml
    stock = stock_material_names(stock_xml)
    for ref in parse_pac_xml_references(side[material]).references:
        if ref.tag == "ResourceReferencePath_ITexture" and ref.path:
            path = virtual_path(_path(ref.path))
            if path not in side and path not in stock and not snapshot.has_entry(path):
                raise ValueError(f"Draft texture {path} is missing. Restore the material maps and save the draft again.")
    return side


def load_replacement_model(root, choice, snapshot, identity, *, stop_event=None):
    """Rebuild from private mesh objects without opening an editor session or saving the draft."""
    from cdmw.modding.mesh_totals import refresh_mesh_totals
    from cdmw.modding.mesh_parser import parse_pac
    from cdmw.services.mesh_layer_project_service import load_mesh_layer_project
    from cdmw.services.mesh_lod_output import with_repaired_pac_lods
    from cdmw.services.mesh_replacement_output import prepare_replacement_output
    from cdmw.services.mesh_service_state import MeshExportSnapshot
    from cdmw.services.new_item_cloth_check import verify_painted_cloth
    from cdmw.services.new_item_planning import ModelFiles
    from cdmw.services.new_item_variants import validate_variant_rig, xml_path

    raise_if_cancelled(stop_event)
    if choice not in replacement_drafts(root, stop_event=stop_event) or not re.fullmatch("[0-9a-f]{64}", choice.generation):
        raise ValueError("This replacement draft changed or is unavailable. Finish it in Mesh Editor and select it again.")
    prefab, target = identity
    binding = choice.path, choice.game_digest
    source = replacement_base(snapshot, target, binding)
    workspace = Path(root) / choice.row_id
    project = workspace / PROJECT_RELATIVE_PATH
    descriptor = json.loads(filesystem_path(project).read_text(encoding="utf-8"))
    # Editor recovery may fall back to an older generation. A new item must use
    # precisely the save the author selected, or fail before replacing their model.
    if (not isinstance(descriptor, dict) or not descriptor.get("current_generation")
            or descriptor.get("current_generation_manifest_sha256") != choice.generation
            or descriptor.get("source_asset_sha256") != choice.digest):
        raise ValueError("The replacement draft changed. Select the finished draft again.")
    _check_separate_edits(workspace)
    original, baseline = _baseline(snapshot, workspace, choice, stop_event)
    mesh = parse_pac(original, source)
    try:
        loaded = load_mesh_layer_project(mesh, project, expected_source_asset_sha256=choice.digest,
                                         stop_event=stop_event, generation=(descriptor["current_generation"], choice.generation))
    except (OSError, KeyError, TypeError, IndexError, ValueError) as exc:
        raise ValueError(f"Cannot read the saved replacement. Reopen it in Mesh Editor and finish it again. {exc}") from exc
    state = loaded["replacement_state"]
    if (state is None or _path(state.target_path) != source or loaded["hair_state"] is not None
            or loaded["format"] != descriptor["format"].replace("project", "generation")
            or loaded["archive_refit_context"] is not None or loaded["morph_payload"] is not None):
        raise ValueError("Select a finished single-piece gear replacement matching its original PAC.")
    if not any(part.included for part in state.parts):
        raise ValueError("This replacement has no included parts. Include a part and finish the draft again.")
    base_pac = original
    if state.part_extension is not None:
        from cdmw.modding.pac_part_extension import extended_pac
        original = extended_pac(base_pac, state.part_extension)
    _check_dependencies(snapshot, source, base_pac, baseline, state, stop_event)
    if state.palette_extension is not None:
        from cdmw.modding.skeleton_parser import parse_pab
        from cdmw.services.new_item_variants import variant_skeleton
        rig = variant_skeleton(snapshot, source, snapshot.payload(source))
        mesh.interchange_skeleton = parse_pab(snapshot.payload(rig.path), rig.path)
    refresh_mesh_totals(mesh)
    captured = MeshExportSnapshot("item-replacement", loaded.get("mesh_revision", 0), 0, 0, (), mesh, None,
                                  original, replacement_state=state)
    output = prepare_replacement_output(captured)
    output, _ = with_repaired_pac_lods(original, output, output.report)
    raise_if_cancelled(stop_event)
    extension = state.palette_extension
    if extension and extension.target_sha256 != choice.game_digest:
        # Mesh Editor extended a previous edit pass or added sections first.
        # The package validates against the shipped PAC before either operation.
        from cdmw.modding.pac_palette_extension import extend_pac_palette
        _, extension = extend_pac_palette(snapshot.payload(source), mesh.interchange_skeleton, extension.appended_names)
    validate_variant_rig(snapshot, source, output.data, prefab_path=prefab, palette_extension=extension)
    side = _material_files(snapshot, source, baseline, output)
    cloth = verify_painted_cloth(output.data, side[xml_path(source)])
    return ModelFiles(output.data, side, "builder", notes=(f"Saved replacement {choice.name} ({source})",),
                      cloth_painted=bool(cloth.cloth_parts),
                      palette_extension=extension, replacement_source=binding)
