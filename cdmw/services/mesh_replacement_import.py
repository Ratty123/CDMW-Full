"""Detached replacement preparation; publication uses the existing transaction."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import copy
import hashlib
from pathlib import Path
from uuid import uuid4

from cdmw.core.common import raise_if_cancelled
from cdmw.domain.mesh.cloth import PacClothRule
from cdmw.domain.mesh.replacement import (
    MeshReplacementState, ReplacementPart, ReplacementFile, PART_ID_ATTRIBUTE,
    REPLACEMENT_POLICY, bound_part_indices,
)
from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs
from cdmw.modding.mesh_totals import refresh_mesh_totals
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.modding.static_mesh_replacer import (
    _clone_parsed_mesh_fast, build_static_replacement_preview_mesh,
    StaticSubmeshMapping, suggest_static_submesh_mappings,
)
from cdmw.services.mesh_replacement_output import manual_replacement_options, prepare_replacement_output
from cdmw.services.mesh_service_native_clone import _clone_mesh_for_service_native_snapshot


def archive_location(entry):
    return (str(entry.pamt_path), str(entry.paz_file), entry.offset, entry.comp_size,
            entry.orig_size, entry.flags, entry.paz_index)


def archive_entry(file: ReplacementFile):
    from cdmw.models import ArchiveEntry
    if file.archive_location is None:
        return None
    pamt, paz, offset, comp_size, orig_size, flags, paz_index = file.archive_location
    return ArchiveEntry(file.path, Path(pamt), Path(paz), offset, comp_size, orig_size, flags, paz_index)


def initial_replacement_state(snapshot, entry=None, dependencies=()):
    if snapshot.archive_refit_context is not None:
        raise ValueError("Finish Morph & Refit, then choose Start next edit pass before changing part inclusion or importing replacements.")
    if not snapshot.original_data or snapshot.mesh.format.lower() not in {"pac", "pam", "pamlod"}:
        raise ValueError("Import Replacement works on .pac, .pam and .pamlod models opened from the game.")
    original = parse_mesh(snapshot.original_data, snapshot.mesh.path)
    if len(original.submeshes) != len(snapshot.mesh.submeshes):
        raise ValueError("Parts were added or removed. Undo that first, because Import Replacement needs the game file's own parts.")
    digest = hashlib.sha256(snapshot.original_data).hexdigest()
    parts = tuple(ReplacementPart(f"{digest[:16]}:{index}", index) for index in range(len(original.submeshes)))
    return MeshReplacementState(
        str(snapshot.mesh.path), digest, parts,
        target_location=archive_location(entry) if entry is not None else None,
        dependencies=tuple(dependencies),
    )


def mesh_with_part_ids(snapshot, state):
    mesh = _clone_mesh_for_service_native_snapshot(snapshot.mesh, "replacement.compose", "Replacement snapshot failed")
    # These resolved rig inputs are attached during export capture, outside
    # the native geometry payload. Keep them through the neutral-mode setup.
    for name in ("interchange_skeleton", "interchange_bone_palette"):
        if hasattr(snapshot.mesh, name):
            setattr(mesh, name, copy.deepcopy(getattr(snapshot.mesh, name)))
    if snapshot.replacement_state is None:
        for part, binding in zip(mesh.submeshes, state.parts):
            setattr(part, PART_ID_ATTRIBUTE, binding.part_id)
    bound_part_indices(mesh, state)
    return mesh


@dataclass(frozen=True, slots=True)
class PendingMeshReplacement:
    snapshot: object
    state: MeshReplacementState
    source: object
    source_path: str
    source_sha256: str
    target_part_ids: tuple[str, ...]
    suggested_targets: tuple[str, ...]
    token: str
    # Apply follows protocol-only revision bumps. Keep the actual capture immutable.
    apply_revision: int = field(kw_only=True)
    mapping_id: str = field(kw_only=True)
    cloth_target_ids: frozenset[str] = field(kw_only=True)
    # For each imported part, the moving cloth part it is an edited copy of, or "".
    returned_cloth_ids: tuple[str, ...] = field(default=(), kw_only=True)
    source_files: tuple[tuple[str, str], ...] = ()
    material_source_files: tuple[tuple[str, str], ...] = ()
    material_error: str = ""
    # What each weights choice would do. ``source.mesh`` is the model with
    # ``skin_policy`` applied; ``raw_mesh`` keeps the authored rows so Apply can
    # use another choice.
    skin: object = None
    skin_snapshot: object = None
    raw_mesh: object = None
    skin_policy: str = ""
    skin_notes: tuple[str, ...] = ()
    # The file the user chose when ``source_path`` is its converted GLB (FBX).
    source_label: str = ""
    # ``state`` and ``skin_snapshot`` with the model's missing bones appended to
    # the target palette, for the experimental Add Bones to Model choice.
    extend_state: object = None
    extend_snapshot: object = None
    extend_bones: tuple[str, ...] = ()
    # Provenance & Existing Game Material state (keyed by source submesh index)
    detected_existing_materials: dict[int, object] = field(default_factory=dict)
    selected_existing_materials: dict[int, object] = field(default_factory=dict)
    selected_existing_xml: dict[str, str] = field(default_factory=dict)
    has_provenance: bool = False
    has_foreign_provenance: bool = False
    has_baked_preview: bool = False
    default_material_mode: str = "original"
    #: Why the import cannot be added as parts of its own, or "".
    new_part_reason: str = ""

    @property
    def label(self):
        return self.source_label or Path(self.source_path).name


def _obj_mtllib_values(path):
    """The material library names exactly as the OBJ's mtllib lines write them."""
    values = []
    try:
        with Path(path).open("r", encoding="utf-8-sig", errors="ignore") as handle:
            for line in handle:
                parts = line.strip().split(maxsplit=1)
                if len(parts) == 2 and parts[0].lower() == "mtllib":
                    values.append(parts[1].strip().strip("\"'"))
    except OSError:
        pass
    return tuple(dict.fromkeys(value for value in values if value))


def _import_source_files(path, *, include_materials=True):
    """Keep required geometry separate from optional imported materials."""
    from urllib.parse import unquote
    from cdmw.modding.scene_texture_discovery import (
        _obj_material_texture_references, _obj_material_library_paths,
        _resolve_local_texture_reference,
    )
    files, references = [path], []
    if include_materials and path.suffix.lower() == ".obj":
        libraries = _obj_material_library_paths(path)
        explicit = set(_obj_material_library_paths(path, include_fallback=False))
        # A renamed or re-exported pair keeps the old name in its mtllib line. The
        # importer then reads the MTL named like the OBJ, so that one is enough.
        same_name = path.with_suffix(".mtl").expanduser().resolve()
        for library in libraries:
            if library.is_file():
                files.append(library)
            elif library in explicit and not same_name.is_file():
                # An unquoted name with spaces is split into candidates; name it as written.
                written = ", ".join(_obj_mtllib_values(path)) or library.name
                raise ValueError(f"Missing imported material library: {written}. "
                                 f"Put it next to {path.name}, or name the MTL {same_name.name}.")
        references = list(_obj_material_texture_references(path))
    elif include_materials and path.suffix.lower() == ".dae":
        from xml.etree import ElementTree
        root = ElementTree.parse(path).getroot()
        references = [node.text.strip() for image in root.iter() if image.tag.rsplit("}", 1)[-1] == "image"
                      for node in image.iter() if node.tag.rsplit("}", 1)[-1] in {"init_from", "ref"} and node.text and node.text.strip()]
    elif path.suffix.lower() in {".gltf", ".glb"}:
        if path.suffix.lower() == ".glb":
            from cdmw.modding.scene_gltf_import import _read_glb
            document, _ = _read_glb(path)
        else:
            import json
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        resources = list(document.get("buffers", ()))
        if include_materials:
            resources.extend(document.get("images", ()))
        for item in resources:
            uri = str(item.get("uri", ""))
            if uri and not uri.startswith("data:"):
                local = path.parent / unquote(uri)
                if not local.is_file():
                    raise ValueError(f"Missing imported dependency: {uri}")
                files.append(local)
    for reference in references:
        resolved = _resolve_local_texture_reference(path, reference)
        if resolved is None:
            raise ValueError(f"Missing imported texture: {reference}")
        files.append(resolved)
    return tuple(dict.fromkeys(file.resolve() for file in files))


def verify_import_sources(pending, *, include_materials=False):
    if include_materials and pending.material_error:
        raise ValueError(pending.material_error)
    files = pending.source_files + (pending.material_source_files if include_materials else ())
    for path, digest in files:
        try:
            unchanged = hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
        except OSError:
            unchanged = False
        if not unchanged:
            raise ValueError(f"Imported dependency changed during preparation: {path}. Import again.")


def _unique_part_names(mesh):
    indices = {}
    for index, part in enumerate(mesh.submeshes):
        name = str(part.name or "").strip().casefold()
        if name:
            indices[name] = None if name in indices else index
    return indices


def _suggest_import_targets(target, source, chosen):
    suggested = [""] * len(source.submeshes)
    for mapping in suggest_static_submesh_mappings(target, source):
        for index in mapping.source_submesh_indices:
            if 0 <= index < len(suggested) and 0 <= mapping.target_submesh_index < len(chosen):
                suggested[index] = chosen[mapping.target_submesh_index]

    # The generic matcher can move an exact match to fill an empty slot.
    # Swap it back without assigning skipped markers or guessing among duplicates.
    target_names = _unique_part_names(target)
    for name, index in _unique_part_names(source).items():
        slot = target_names.get(name)
        if index is None or slot is None or not suggested[index]:
            continue
        previous, exact = suggested[index], chosen[slot]
        if previous == exact:
            continue
        if exact in suggested and suggested.count(previous) == 1:
            suggested[suggested.index(exact)] = previous
        suggested[index] = exact
    return tuple(suggested)


def _triangle_indices(faces):
    """Compare connectivity even when the importer renumbers vertices, as OBJ can do."""
    numbers = {}
    for face in faces:
        for index in face:
            yield numbers.setdefault(index, len(numbers))


def _is_edited_copy(part, original):
    """Whether an imported part is the game part itself, edited elsewhere and brought back.

    It keeps its triangles however far it was reshaped, and most of its vertices when it
    was cut or extended. Lying close to the part proves nothing: a new model does too.
    """
    if not part.vertices or not original.vertices:
        return False
    # Equal counts alone can match an unrelated rigid part. Look for the same
    # shared corners. With isolated triangles we need position evidence instead.
    if (len(part.faces) == len(original.faces)
            and len(part.vertices) == len(original.vertices) < 3 * len(part.faces)):
        if part.faces == original.faces or all(a == b for a, b in zip(
                _triangle_indices(part.faces), _triangle_indices(original.faces), strict=True)):
            return True
    import numpy as np
    from cdmw.domain.mesh.weight_transfer import nearest_point_indices

    sample = np.asarray(part.vertices[::max(1, len(part.vertices) // 512)], dtype=np.float64)
    nearest = np.asarray(original.vertices, dtype=np.float64)[nearest_point_indices(sample, original.vertices)]
    # OBJ text and single precision move a vertex by less than this.
    return 2 * int((np.abs(sample - nearest).max(axis=1) <= 1e-5).sum()) >= len(sample)


def _returned_cloth_parts(source, suggested, mesh, indices, state, cloth_targets):
    from cdmw.services.mesh_part_joining import moves_with_cloth

    moving = [part.part_id for part in state.parts
              if part.part_id in cloth_targets and moves_with_cloth(part, cloth_targets)]
    return tuple(
        next((key for key in sorted(moving, key=lambda key: key != suggestion)
              if _is_edited_copy(part, mesh.submeshes[indices[key]])), "")
        for part, suggestion in zip(source.submeshes, suggested, strict=True)
    )


def prepare_import(snapshot, path, *, target_part_ids=(), entry=None, dependencies=(), stop_event=None,
                   palette_extension_bones=(), blender=None, work_dir=None):
    """Run on the managed protocol worker. The existing session is untouched.

    An FBX is converted to GLB through ``blender`` into ``work_dir`` first.
    """
    from cdmw.modding.scene_importer import import_scene_mesh_with_report
    raise_if_cancelled(stop_event, "Replacement import cancelled.")
    source_path = Path(path).expanduser().resolve(strict=True)
    if source_path.suffix.lower() not in {".obj", ".dae", ".gltf", ".glb", ".fbx"}:
        raise ValueError("Choose an OBJ, DAE, glTF, GLB or FBX replacement.")
    state = snapshot.replacement_state or initial_replacement_state(snapshot, entry, dependencies)
    chosen_file = None
    if source_path.suffix.lower() == ".fbx":
        from cdmw.services.fbx_blender_conversion import convert_fbx_for_import
        if work_dir is None:
            raise ValueError("FBX import needs a working folder for its converted copy.")
        chosen_file = source_path
        fbx_digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
        source_path = Path(convert_fbx_for_import(source_path, Path(work_dir), blender,
                                                  stop_event=stop_event)).resolve(strict=True)
    if palette_extension_bones:
        from cdmw.modding.pac_palette_extension import extend_pac_palette
        if state.palette_extension is not None or state.neutral_coordinates:
            raise ValueError("Prepare an existing-bone palette experiment from the original source-coordinate session.")
        _derived, contract = extend_pac_palette(
            snapshot.original_data, getattr(snapshot.mesh, "interchange_skeleton", None), palette_extension_bones)
        state = replace(state, palette_extension=contract)
    chosen = tuple(target_part_ids) or tuple(part.part_id for part in state.parts)
    if len(set(chosen)) != len(chosen) or not set(chosen).issubset({part.part_id for part in state.parts}):
        raise ValueError("The selected replacement parts are no longer available.")
    captured = {str(file): hashlib.sha256(file.read_bytes()).hexdigest()
                for file in _import_source_files(source_path, include_materials=False)}
    digest = captured[str(source_path)]
    if chosen_file is not None:
        # The user's FBX is the source; its GLB is CDMW's own working copy.
        captured[str(chosen_file)] = digest = fbx_digest
    material_files, material_error = {}, ""
    try:
        material_files = {str(file): hashlib.sha256(file.read_bytes()).hexdigest()
                          for file in _import_source_files(source_path) if str(file) not in captured}
    except (OSError, ValueError) as exc:
        # The material choice follows geometry preparation. Retain its failure
        # for imported-material mode without blocking Keep Original Materials.
        material_error = str(exc)
    source = import_scene_mesh_with_report(source_path, tolerate_missing_texture_files=True,
                                           preserve_skinning=True, stop_event=stop_event)
    if source_path.suffix.lower() in {".gltf", ".glb"} and getattr(source, "uvs_v_flipped", True):
        # The general glTF importer supplies bottom-origin UVs unless a
        # roundtrip companion already preserved top-origin UVs. Archive
        # replacement writes top-origin PAC/PAM UVs and upright DDS pixels.
        for part in source.mesh.submeshes:
            part.uvs = [(u, 1.0 - v) for u, v in part.uvs]
            part.uv_sets = {index: [(u, 1.0 - v) for u, v in rows]
                            for index, rows in part.uv_sets.items()}
    if not source.mesh.submeshes or not source.mesh.total_faces:
        raise ValueError("The imported model has no editable triangle geometry.")
    from cdmw.services.mesh_companion_rig import name_companion_rig
    from cdmw.services.mesh_replacement_output import replacement_target_data
    from cdmw.services.mesh_skin_import_policy import apply_skin_policy, assess_imported_skin
    source.mesh, _dropped, rig_notes = name_companion_rig(
        source.mesh, snapshot.original_data, getattr(snapshot.mesh, "interchange_skeleton", None), state.neutral_appearance)
    skin_snapshot = replace(snapshot, original_data=replacement_target_data(snapshot, state))
    extend_state, extend_snapshot, extend_bones, extend_reason = _palette_extension_for(
        source.mesh, snapshot, skin_snapshot, state)
    # A rig that cannot be kept is no longer refused here: the mapping step
    # says why, and Apply can reduce, fold, extend or transfer instead.
    skin = assess_imported_skin(source.mesh, skin_snapshot, state,
                                extended=(extend_snapshot, extend_state) if extend_state is not None else None,
                                extend_reason=extend_reason)
    raw_mesh = source.mesh
    # Show and map the model as the likely choice leaves it: kept weights in
    # game bind space, or (when they cannot be kept) the transfer geometry.
    skin_policy, skin_notes = skin.default_policy or "transfer", rig_notes
    if skin.rigged:
        source.mesh, policy_notes = apply_skin_policy(raw_mesh, skin_snapshot, state, skin_policy)
        skin_notes = (*rig_notes, *policy_notes)
    if not material_error:
        try:
            for binding in source.material_bindings:
                for role, texture_path in binding.texture_slots:
                    if not Path(texture_path).is_file():
                        raise ValueError(f"Missing imported {role} texture: {texture_path}")
            for file in source.discovered_texture_files:
                material_files.setdefault(str(file), hashlib.sha256(Path(file).read_bytes()).hexdigest())
        except (OSError, ValueError) as exc:
            material_error = str(exc)
    mesh = mesh_with_part_ids(snapshot, state)
    indices = bound_part_indices(mesh, state)
    target = _clone_parsed_mesh_fast(mesh)
    target.submeshes = [mesh.submeshes[indices[key]] for key in chosen]
    suggested = _suggest_import_targets(target, source.mesh, chosen)
    from cdmw.services.mesh_existing_materials import inspect_import_material_provenance, match_target_game_materials
    provenance_info = inspect_import_material_provenance(raw_mesh, target_mesh_path=state.target_path)
    detected = dict(provenance_info["detected_by_index"])
    if len(detected) < len(raw_mesh.submeshes):
        detected.update(match_target_game_materials(raw_mesh, target, state))
    # Show only inherited bindings that Apply can transfer. A part name or
    # cloth shader alone says nothing about the original vertex records.
    cloth_indices = (_pac_parts_with_cloth_bindings(snapshot.original_data)
                     if snapshot.mesh.format.lower() == "pac" and getattr(snapshot, "hair_state", None) is None else ())
    cloth_targets = frozenset(part.part_id for part in state.parts
                              if part.cloth_guides is None and part.target_index in cloth_indices)
    raise_if_cancelled(stop_event, "Replacement import cancelled.")
    from cdmw.services.mesh_new_parts import new_parts_refusal
    token = uuid4().hex
    pending = PendingMeshReplacement(snapshot, state, source, str(source_path), digest, chosen, suggested, token,
                                    tuple(captured.items()), tuple(material_files.items()), material_error,
                                    apply_revision=snapshot.mesh_revision, mapping_id=token, cloth_target_ids=cloth_targets,
                                    returned_cloth_ids=_returned_cloth_parts(
                                        source.mesh, suggested, mesh, indices, state, cloth_targets.intersection(chosen)),
                                    skin=skin, skin_snapshot=skin_snapshot, raw_mesh=raw_mesh,
                                    skin_policy=skin_policy if skin.rigged else "", skin_notes=skin_notes,
                                    source_label=chosen_file.name if chosen_file is not None else "",
                                    extend_state=extend_state, extend_snapshot=extend_snapshot,
                                    extend_bones=extend_bones,
                                    detected_existing_materials=detected,
                                    has_provenance=bool(provenance_info["has_provenance"]),
                                    has_foreign_provenance=bool(provenance_info["has_foreign_provenance"]),
                                    has_baked_preview=bool(provenance_info["has_baked_preview"]),
                                    default_material_mode=str(provenance_info["default_mode"]),
                                    new_part_reason=new_parts_refusal(snapshot, state, len(source.mesh.submeshes)))
    verify_import_sources(pending)
    return pending


def _palette_extension_for(mesh, snapshot, skin_snapshot, state):
    """The target with the model's missing game bones appended to its palette.

    Returns ``(state, snapshot, bones, reason)``: the extended replacement state
    and skin snapshot with the appended bone names, or Nones and why not. A
    previous import's extension is kept and added to, so its slots stay put.
    """
    from cdmw.services.mesh_skin_import_policy import missing_palette_bones
    missing = missing_palette_bones(mesh, skin_snapshot)
    if not missing:
        return None, None, (), ""
    skeleton = getattr(snapshot.mesh, "interchange_skeleton", None)
    known = {str(bone.name) for bone in getattr(skeleton, "bones", ()) or ()}
    foreign = [name for name in missing if name not in known]
    if foreign:
        if foreign == ["neutral_bone"]:
            return None, None, (), (
                "Blender created neutral_bone because some vertices have zero bone weight, so it cannot be added to this model's bone list. "
                "Weight every vertex to game bones in Blender and export again."
            )
        return None, None, (), (f"Not in this model's game skeleton, so they cannot be added: {', '.join(foreign)}. "
                                "Choose Move to Parent Bones, or weight to game bones only.")
    if state.neutral_coordinates:
        return None, None, (), "Bones can be added only in the original source-coordinate session."
    from cdmw.modding.pac_palette_extension import extend_pac_palette
    previous = state.palette_extension.appended_names if state.palette_extension is not None else ()
    try:
        data, contract = extend_pac_palette(snapshot.original_data, skeleton, (*previous, *missing))
    except ValueError as exc:
        return None, None, (), f"This model's bone list cannot be extended: {exc}"
    extended = replace(state, palette_extension=contract)
    return extended, replace(snapshot, original_data=data), missing, ""


def pending_skin_source(pending, skin_policy=None):
    """The imported model with the chosen weights policy applied, its notes and state.

    ``None`` takes the assessment's default: Keep when the rig matches. A choice
    the assessment ruled out is refused with its reason. The state is the
    pending one, or for ``extend`` the one carrying the extended palette.
    """
    skin = pending.skin
    if skin is None or not skin.rigged:
        return pending.source.mesh, pending.skin_notes, pending.state
    policy = skin_policy or skin.default_policy
    if not policy:
        raise ValueError(f"Choose how to handle the imported weights. {skin.summary}")
    option = skin.option(policy)
    if not option.available:
        raise ValueError(option.reason)
    if policy == pending.skin_policy:
        # Prepared with this choice already; reuse the shown geometry exactly.
        return pending.source.mesh, pending.skin_notes, pending.state
    from cdmw.services.mesh_skin_import_policy import apply_skin_policy
    if policy == "extend":
        mesh, notes = apply_skin_policy(pending.raw_mesh, pending.extend_snapshot, pending.extend_state, policy)
        return mesh, (f"Added {', '.join(pending.extend_bones)} to this model's bone list. "
                      "Experimental: a model with added bones has not been tested in game.", *notes), pending.extend_state
    return (*apply_skin_policy(pending.raw_mesh, pending.skin_snapshot, pending.state, policy), pending.state)


def _pac_parts_with_cloth_bindings(data: bytes, *, strict=False) -> frozenset[int]:
    if not data or data[:4] != b"PAR ":
        return frozenset()
    from cdmw.modding.pac_cloth import pac_cloth_lods

    try:
        levels = pac_cloth_lods(data)
    except ValueError:
        if strict:
            raise
        return frozenset()
    if not levels:
        return frozenset()
    # Match the PAC writer's active-cloth test. Some unbound records have
    # a zero blend field and no guide weights. Validate actual indices and
    # skeletal weights only for the parts being transferred.
    return frozenset(
        index for index in range(len(levels[0].submeshes))
        if any(data[offset + 39] & 63 != 63 and any(data[offset + 32:offset + 36])
               for level in levels for offset in level.submeshes[index].source_vertex_offsets)
    )


def _limit_cloth_weights(part, data, index, appearance):
    """Keep the four strongest bones of each cloth vertex: its PAC record holds no more.

    Only for weights CDMW took from the original's surface, where they mix up to six.
    Weights the model brought are refused instead (``transfer_pac_cloth_bindings``).
    """
    from cdmw.domain.mesh.rig_weight_ops import CLOTH_SLOT_CAPACITY, normalize_row
    from cdmw.modding.pac_cloth_transfer import cloth_bound_vertices

    wide = {vertex for vertex, row in enumerate(part.bone_weights)
            if sum(weight > 0 for weight in row) > CLOTH_SLOT_CAPACITY}
    if not wide:
        return
    bones, weights = list(part.bone_indices), list(part.bone_weights)
    for vertex in cloth_bound_vertices(data, index, part.vertices, wide, appearance=appearance):
        bones[vertex], weights[vertex] = normalize_row(bones[vertex], weights[vertex], CLOTH_SLOT_CAPACITY)
    part.bone_indices, part.bone_weights = bones, weights


def compose_import(pending, source_targets, *, material_choice="original", companion_files=None,
                   skin_policy=None, skin_notes=None, part_material_choices=None,
                   existing_materials=None, preserve_cloth=False, add_to_part=False):
    """Compose a full editable candidate without collapsing any excluded part.

    ``add_to_part`` keeps what the target parts hold, with their material and cloth,
    and puts the imported geometry behind it; the other parts stay as they are.

    ``skin_policy`` is ``preserve``, ``reduce``, ``fold``, ``extend`` or
    ``transfer`` for a rigged import (``None`` keeps a matching rig). What it did, and every weight
    transfer, is appended to the ``skin_notes`` list when one is given.
    """
    if material_choice not in {"original", "imported", "existing"}:
        raise ValueError("Choose original, existing, or imported materials.")
    per_target_choices = {
        str(k): str(v) for k, v in (part_material_choices or {}).items()
    }
    if any(choice not in {"original", "imported", "existing"} for choice in per_target_choices.values()):
        raise ValueError("Choose original, existing, or imported materials.")
    uses_imported = (material_choice == "imported") or ("imported" in per_target_choices.values())
    verify_import_sources(pending, include_materials=uses_imported)
    if uses_imported and companion_files is None:
        raise ValueError("Imported materials require a complete prepared material and texture bundle.")
    source_mesh, notes, base_state = pending_skin_source(pending, skin_policy)
    if skin_notes is not None:
        skin_notes.extend(notes)
    targets = tuple(str(value) for value in source_targets)
    if len(targets) != len(source_mesh.submeshes) or any(key not in pending.target_part_ids for key in targets):
        raise ValueError("Choose a target part for every imported part before applying replacement.")
    candidate = mesh_with_part_ids(pending.snapshot, base_state)
    indices = bound_part_indices(candidate, base_state)
    if add_to_part:
        from cdmw.services.mesh_part_joining import join_onto, join_refusal
        refusal = join_refusal(candidate.format, pending.snapshot.hair_state)
        if refusal:
            raise ValueError(refusal)
        for part in base_state.parts:
            if part.part_id in targets and not part.included:
                name = candidate.submeshes[indices[part.part_id]].name or part.part_id
                raise ValueError(f"{name} is left out of the mod, so there is nothing to add to. "
                                 "Replace it instead, or tick Include first.")
    mappings = [StaticSubmeshMapping(
        indices[key], candidate.submeshes[indices[key]].name,
        [index for index, target in enumerate(targets) if target == key], indices[key],
    ) for key in pending.target_part_ids]
    # Mixing an authored skin with an unweighted source would make the generic
    # merge drop its rows and transfer donor weights for the whole target.
    for mapping in mappings:
        sources = [source_mesh.submeshes[i] for i in mapping.source_submesh_indices]
        if any(part.bone_weights for part in sources):
            from cdmw.modding.mesh_parser import PAC_SKIN_WEIGHT_LAYOUT
            if candidate.submeshes[mapping.target_submesh_index].source_skin_weight_layout != PAC_SKIN_WEIGHT_LAYOUT:
                raise ValueError("The selected target cannot encode imported skin weights in a proven PAC layout.")
            if any(not part.bone_weights for part in sources):
                raise ValueError("Map skinned and unskinned imported parts to separate game parts to preserve authored skin weights.")
    preview = build_static_replacement_preview_mesh(candidate, source_mesh, manual_replacement_options(mappings))
    # Every import transfers from the retained PAC donor. A previous replacement
    # has authored weights but no original vertex-record layout, and using its
    # surface would also make later transfers depend on import order. Weights
    # are transferred here rather than by the writer, so the editor holds them
    # and Rig & Weights can show and change them after Apply.
    skin_reference = parse_mesh(pending.snapshot.original_data, base_state.target_path)
    if base_state.neutral_coordinates:
        skin_reference = base_state.neutral_appearance.to_neutral(skin_reference)
    # Preparation tolerates unreadable cloth metadata for ordinary imports.
    # A requested transfer must still surface any decoding error.
    if (preserve_cloth and not pending.cloth_target_ids and skin_reference.format.lower() == "pac"
            and getattr(pending.snapshot, "hair_state", None) is None):
        _pac_parts_with_cloth_bindings(pending.snapshot.original_data, strict=True)
    skin_surfaces = {}
    parts = []
    source_to_detected = getattr(pending, "detected_existing_materials", {}) or {}
    existing_map = dict(existing_materials or {})
    for binding in base_state.parts:
        if binding.part_id not in pending.target_part_ids:
            parts.append(binding)
            continue
        index = indices[binding.part_id]
        source_indices = [i for i, target in enumerate(targets) if target == binding.part_id]
        if not source_indices:
            parts.append(binding if add_to_part else replace(binding, included=False))
            continue
        donor = candidate.submeshes[index]
        imported = preview.submeshes[index]
        part_choice = per_target_choices.get(binding.part_id, material_choice)
        if part_choice == "imported" and not add_to_part and len(source_indices) != 1:
            raise ValueError("With Imported Materials, each game part takes one imported part. Choose another target for the others, or use Original Materials.")
        # Keep target ownership and original preview metadata. Imported material
        # presentation comes from the prepared sidecar/DDS bundle, not source paths.
        imported.name, imported.material, imported.texture = donor.name, donor.material, donor.texture
        copy_extra_submesh_attrs(donor, imported)
        from cdmw.modding.mesh_skinning import (
            ensure_final_target_skin_weights, has_valid_target_skin_weights,
            source_vertex_map_is_target_donor_lineage, SOURCE_VERTEX_MAP_TOPOLOGY,
        )
        from cdmw.modding.static_mesh_runtime_builder import _template_skin_surface
        if base_state.neutral_appearance is not None:
            # Transfer on the displayed target surface before any inverse
            # transform. Never let the writer guess weights in source space.
            imported.source_vertex_map_authority = SOURCE_VERTEX_MAP_TOPOLOGY
        target_skin_ref = skin_reference.submeshes[binding.target_index]
        has_authored_weights = has_valid_target_skin_weights(imported)
        skin_donor = target_skin_ref
        if not has_authored_weights and not source_vertex_map_is_target_donor_lineage(target_skin_ref, imported):
            surface_key = (
                target_skin_ref.source_skin_weight_layout,
                target_skin_ref.source_vertex_stride,
                tuple(target_skin_ref.source_bone_palette),
            )
            cached_surface = skin_surfaces.get(surface_key)
            if cached_surface is None:
                cached_surface = _template_skin_surface(skin_reference, target_skin_ref)
                skin_surfaces[surface_key] = cached_surface
            skin_donor = replace(
                cached_surface,
                name=target_skin_ref.name,
                material=target_skin_ref.material,
                texture=target_skin_ref.texture,
                source_descriptor_offset=target_skin_ref.source_descriptor_offset,
            )
        # Kept weights pass through unchanged; only a transfer is worth a note.
        ensure_final_target_skin_weights(imported, skin_donor,
                                         target_index=binding.target_index,
                                         summary=None if has_authored_weights else skin_notes)
        transfer_cloth = preserve_cloth and binding.part_id in pending.cloth_target_ids
        if transfer_cloth and not has_authored_weights and not add_to_part:
            _limit_cloth_weights(imported, pending.snapshot.original_data, binding.target_index,
                                 base_state.neutral_appearance)
        if add_to_part:
            candidate.submeshes[index], joined = join_onto(
                binding, donor, [imported], original=target_skin_ref, cloth_target_ids=pending.cloth_target_ids,
                source_part_ids=[f"{pending.source_sha256}:{i}" for i in source_indices])
            parts.append(replace(joined, source_label=pending.label))
            continue
        setattr(imported, PART_ID_ATTRIBUTE, binding.part_id)
        candidate.submeshes[index] = imported
        existing_ref = None
        if part_choice == "existing":
            existing_ref = existing_map.get(binding.part_id) or source_to_detected.get(source_indices[0])
        cloth_rule = binding.cloth
        cloth_rest_mask = b""
        if transfer_cloth:
            if (len(source_indices) == 1 and base_state.neutral_appearance is None
                    and pending.raw_mesh is not None and (skin_policy or pending.skin_policy) == "preserve"):
                from cdmw.services.mesh_replacement_skinning import reskinned_cloth_vertices
                cloth_rest_mask = reskinned_cloth_vertices(
                    pending.raw_mesh.submeshes[source_indices[0]], imported, target_skin_ref,
                    pending.snapshot.mesh.interchange_skeleton)
            # A previous rigid import mutes inherited cloth after output rebuild.
            # An explicit transfer replaces that default, keeping custom influence.
            if binding.source_part_ids and not binding.transfer_cloth and cloth_rule == PacClothRule(0.0):
                cloth_rule = None
            if skin_notes is not None:
                skin_notes.append(
                    f"Transferred the original cloth bindings for {donor.name or binding.part_id} "
                    "from the matching surface at each stored LOD."
                )
        elif binding.part_id in pending.cloth_target_ids and cloth_rule is None:
            cloth_rule = PacClothRule(0.0)
            if skin_notes is not None:
                skin_notes.append(
                    f"Disabled inherited cloth on {donor.name or binding.part_id}. "
                    "This import did not transfer the original bindings. "
                    "Use Physics > Cloth to restore or author new cloth guides."
                )
        parts.append(replace(binding, included=True, material_choice=part_choice,
            excluded_island_faces=(),
            cloth=cloth_rule, transfer_cloth=transfer_cloth, cloth_rest_mask=cloth_rest_mask,
            source_label=pending.label,
            source_part_ids=tuple(f"{pending.source_sha256}:{i}" for i in source_indices),
            import_positions=tuple(tuple(float(v) for v in position) for position in imported.vertices),
            import_normals=tuple(tuple(float(v) for v in normal) for normal in imported.normals),
            existing_material=existing_ref, kept_vertices=0, vertex_sources=(),
            vertices_renumbered=False))
    refresh_mesh_totals(candidate)
    if add_to_part:
        companion_files = base_state.companion_files
    elif companion_files is None:
        from cdmw.services.mesh_replacement_materials import restore_original_materials
        companion_files = restore_original_materials(pending, targets)
    state = replace(base_state, parts=tuple(parts), revision=base_state.revision + 1,
                    companion_files=tuple(companion_files) if companion_files is not None else base_state.companion_files)
    return candidate, state


def commit_replacement(service, snapshot, candidate, state, *, label, stop_event=None, hair_state=None,
                       texture_batch=(), selection=None):
    from cdmw.services.mesh_replacement_added_parts import layers_for_parts

    raise_if_cancelled(stop_event, "Replacement cancelled.")
    session = service._session(snapshot.session_id)
    with session.export_lock:
        if session.revision != snapshot.mesh_revision or session.closed:
            raise ValueError("The mesh changed since this import. Import again.")
    prepared = service.prepare_working_mesh_replacement(snapshot.session_id, candidate,
        replacement_state=state, validation_output_policy=REPLACEMENT_POLICY,
        hair_state=hair_state, replace_hair_state=hair_state is not None)
    if texture_batch:
        prepared = replace(prepared, blender_texture_batch=texture_batch)
    if selection is not None:
        prepared = replace(prepared, selection=selection)
    if prepared.expected_revision != snapshot.mesh_revision:
        raise ValueError("The mesh changed since this import. Import again.")
    # Prove the final writer before touching live geometry, materials or history.
    output = prepare_replacement_output(replace(snapshot, mesh=candidate, replacement_state=state,
                                                hair_state=hair_state if hair_state is not None else snapshot.hair_state))
    raise_if_cancelled(stop_event, "Replacement cancelled.")
    view = service.commit_prepared_working_mesh_replacement(prepared,
        history_action="mesh_replacement", history_label=label,
        output_policy=REPLACEMENT_POLICY, require_reversible_history=True,
        **layers_for_parts(session, len(candidate.submeshes)))
    with session.export_lock:
        if session.revision == view.revision:
            report = replace(output.report, export_snapshot={
                **output.report.export_snapshot, "mesh_revision": view.revision,
            })
            session.replacement_output = replace(output, report=report,
                revision=(view.revision, view.revision, session.material_generation))
    return view


def set_part_inclusion(service, snapshot, part_ids, included, *, entry=None, dependencies=(), stop_event=None):
    state = snapshot.replacement_state or initial_replacement_state(snapshot, entry, dependencies)
    keys = set(part_ids)
    if not keys or not keys.issubset({part.part_id for part in state.parts}):
        raise ValueError("Choose valid parts to include in the mod.")
    candidate = mesh_with_part_ids(snapshot, state)
    state = replace(state, revision=state.revision + 1,
        parts=tuple(replace(part, included=bool(included)) if part.part_id in keys else part for part in state.parts))
    return commit_replacement(service, snapshot, candidate, state, label="Include parts in mod" if included else "Exclude parts from mod", stop_event=stop_event)


def reset_or_fit_import(service, snapshot, *, fit=False, stop_event=None):
    state = snapshot.replacement_state
    if state is None or not any(part.import_positions for part in state.parts):
        raise ValueError("Import a replacement before adjusting its placement.")
    candidate = mesh_with_part_ids(snapshot, state)
    indices = bound_part_indices(candidate, state)
    # A joined part holds more than the game's own, so its bounds are no size to fit it to.
    affected = [part for part in state.parts if part.import_positions and not (fit and part.kept_vertices)]
    if not affected:
        raise ValueError("Fit to Original works on parts that an import replaced. Move a joined part by hand.")
    points = [point for part in affected for point in part.import_positions]
    source_min = tuple(min(point[axis] for point in points) for axis in range(3))
    source_max = tuple(max(point[axis] for point in points) for axis in range(3))
    scale, offset = 1.0, (0.0, 0.0, 0.0)
    if fit:
        original = parse_mesh(snapshot.original_data, state.target_path)
        if state.neutral_appearance is not None:
            original = state.neutral_appearance.to_neutral(original)
        reference = [point for part in affected for point in original.submeshes[part.target_index].vertices]
        low = tuple(min(point[axis] for point in reference) for axis in range(3))
        high = tuple(max(point[axis] for point in reference) for axis in range(3))
        lengths = [source_max[axis] - source_min[axis] for axis in range(3)]
        ratios = [(high[axis] - low[axis]) / length for axis, length in enumerate(lengths)
                  if length > 1e-12 and high[axis] - low[axis] > 1e-12]
        scale = min(ratios) if ratios else 0.0
        if scale <= 0:
            raise ValueError("Fit to Original cannot tell the size of the original here. Move and scale the import by hand.")
        offset = tuple((low[axis] + high[axis] - scale * (source_min[axis] + source_max[axis])) / 2 for axis in range(3))
    for binding in affected:
        part = candidate.submeshes[indices[binding.part_id]]
        if binding.vertices_renumbered or binding.vertex_sources or len(part.vertices) != len(binding.import_positions):
            raise ValueError("Vertices were added or removed after the import. Undo that before you reset the placement.")
        if binding.import_normals is None:
            raise ValueError("This older replacement draft has no saved import normals. Import the model again before using Reset Placement or Fit to Original.")
        if len(binding.import_normals) not in {0, len(binding.import_positions)}:
            raise ValueError("Saved import normals do not match the replacement geometry.")
        part.vertices = [tuple(point[axis] * scale + offset[axis] for axis in range(3)) for point in binding.import_positions]
        part.normals = list(binding.import_normals)
    from cdmw.services.mesh_service_kernel import _invalidate_tangents_after_edit
    _invalidate_tangents_after_edit(candidate, "transform", {indices[part.part_id] for part in affected},
                                    None, topology_changed=False)
    refresh_mesh_totals(candidate)
    return commit_replacement(service, snapshot, candidate, replace(state, revision=state.revision + 1),
        label="Fit replacement to original" if fit else "Reset replacement placement", stop_event=stop_event)
