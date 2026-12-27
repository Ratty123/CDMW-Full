"""Exact prefab/model variant ownership and independent imported builds."""
from dataclasses import dataclass, replace
import hashlib
from pathlib import PurePosixPath

from cdmw.core.item_model_family import FamilyFile
from cdmw.core.pappt_format import insert_part_prefabs, encode_pappt
from cdmw.core.prefab_binary_edit import rewrite_prefab_paths_any_length
from cdmw.core.stringinfo_table import append_stringinfo_strings, stringinfo_key
from cdmw.domain.new_item.spec import MaterialRoute


class _SkinPaletteBoundsError(ValueError):
    """A resolved palette cannot represent the imported influence rows."""


def xml_path(model_path):
    return model_path.replace("character/model/", "character/modelproperty/").removesuffix(".pac") + ".pac_xml"


def variant_bindings(family):
    return tuple((part, path) for part in family.parts if part.record is not None for path in part.pac_paths)


def variant_family(family, appearance):
    part = next((p for p, path in variant_bindings(family) if (p.prefab_path.casefold(), path.casefold()) == appearance.identity), None)
    if part is None:
        raise ValueError("The selected variant is not an exact prefab/model binding of this item.")
    path = appearance.model_path
    folder = path.removeprefix("character/model/").rsplit("/",1)[0]
    files = (FamilyFile("pac",path,True), FamilyFile("pac_xml",xml_path(path),True), FamilyFile("prefab",part.prefab_path,True))
    return replace(family, model_stem=PurePosixPath(path).stem, model_folder=folder, parts=(part,),files=files)


def _has_exact_socket_attachment(prefab_data, target_path):
    from cdmw.core.archive_attachment_patches import inspect_prefab_attachment_profile_fields
    from cdmw.core.prefab_binary import PrefabBinaryError, decode_prefab_binary

    if not prefab_data:
        return False
    profile = {field.field_name: field.value for field in inspect_prefab_attachment_profile_fields(prefab_data)}
    if not all(profile.get(name) for name in ("_attachedSocketName", "_pivotSocketName", "_socketFileName")):
        return False
    normalized_target = target_path.replace("\\", "/").casefold()
    if profile.get("_skinnedMeshFileName", "").replace("\\", "/").casefold() == normalized_target:
        return True
    try:
        document = decode_prefab_binary(bytes(prefab_data))
    except PrefabBinaryError:
        return False
    return any(
        item.text.replace("\\", "/").strip().casefold() == normalized_target
        for item in document.resource_strings()
    )


def bind_static_import_to_attachment(mesh, target_path, prefab_data):
    """Keep an unrigged import on its exact socket instead of transferring accessory skin."""
    from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs
    from cdmw.modding.mesh_skinning import SOURCE_VERTEX_MAP_TOPOLOGY

    if (mesh.has_bones or any(part.bone_indices or part.bone_weights or part.source_bone_palette
                             or part.source_skin_weight_layout for part in mesh.submeshes)
            or not _has_exact_socket_attachment(prefab_data, target_path)):
        return mesh
    bound_parts = []
    for part in mesh.submeshes:
        bound = replace(part)
        # Material factors and texture inputs live outside the dataclass fields.
        # Keep them when adding the socket weights so export sees the same source.
        copy_extra_submesh_attrs(part, bound)
        bound.bone_indices = [(0,)] * len(part.vertices)
        bound.bone_weights = [(1.0,)] * len(part.vertices)
        bound.source_vertex_map = []
        bound.source_vertex_map_authority = SOURCE_VERTEX_MAP_TOPOLOGY
        bound_parts.append(bound)
    return replace(mesh, has_bones=True, submeshes=bound_parts)


def prepare_variant_models(spec, snapshot, models, scenes, *, on_log=None, on_progress=None, stop_event=None):
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.new_item_materials import route_model_files
    from cdmw.services.new_item_planning import ModelFiles, model_files_from_import
    result = {}
    for appearance in spec.variants or ():
        raise_if_cancelled(stop_event, "Variant preparation cancelled.")
        family = variant_family(snapshot.family(spec.template_key), appearance)
        model = models.get(appearance.identity)
        if not appearance.custom_model:
            if isinstance(model, ModelFiles) and model.baked_appearance is not None:
                from cdmw.services.new_item_planning import require_baked_appearance
                require_baked_appearance(model, appearance.translucency, appearance.surface_settings,
                                         appearance.shader_controls, appearance.model_path,
                                         glow=appearance.glow_choice(), material_route=appearance.material_route)
                result[appearance.identity] = model
            elif (appearance.glow_parts or appearance.translucency is not None or appearance.shader_controls
                  or appearance.template_transform or appearance.surface_settings):
                from cdmw.services.new_item_template_model import prepare_template_model

                result[appearance.identity] = prepare_template_model(
                    snapshot, [appearance.model_path], glow=appearance.glow_choice(),
                    translucency=appearance.translucency, shader_controls=appearance.shader_controls,
                    transform=appearance.template_transform, surface_settings=appearance.surface_settings,
                    on_log=on_log, on_progress=on_progress, stop_event=stop_event,
                )
            continue
        if model is None:
            raise ValueError(f"Apply the imported model for {appearance.model_path} before planning.")
        baked = isinstance(model, ModelFiles) and model.baked_appearance is not None
        if baked:
            from cdmw.services.new_item_planning import require_baked_appearance
            require_baked_appearance(model, appearance.translucency, appearance.surface_settings,
                                     appearance.shader_controls, appearance.model_path,
                                     glow=appearance.glow_choice(), material_route=appearance.material_route)
            files = model
        elif isinstance(model, ModelFiles):
            from cdmw.services.new_item_translucency import apply_prebuilt_translucency
            files = apply_prebuilt_translucency(model, MaterialRoute(appearance.material_route),
                                               appearance.translucency, on_log=on_log, stop_event=stop_event)
        else:
            files = model_files_from_import(model, family=family)
            files = route_model_files(files, MaterialRoute(appearance.material_route), result=model,
                                      scene=scenes.get(appearance.identity), glow=appearance.glow_choice(),
                                      translucency=appearance.translucency, on_log=on_log, stop_event=stop_event)
        if appearance.keep_template_physics and not getattr(files, "cloth_painted", False):
            from cdmw.modding.pac_cloth import pac_cloth_lods
            from cdmw.services.new_item_skinning import validate_imported_skin_physics
            validate_imported_skin_physics(part for level in pac_cloth_lods(files.pac_data) for part in level.submeshes)
        rigs = None
        if files.skeleton_edit is not None:
            # The contract was captured against the template's rig with this model's bones appended.
            rig = files.skeleton_edit.path
            rigs = {rig: files.skeleton_edit.apply(snapshot.payload(rig)).data}
        source = appearance.model_path
        if files.replacement_source:
            from cdmw.services.new_item_replacement import replacement_base
            source = replacement_base(snapshot, source, files.replacement_source)
        try:
            validate_variant_rig(snapshot, source, files.pac_data, prefab_path=appearance.prefab_path,
                                 attachment_path=appearance.model_path if files.replacement_source else None,
                                 palette_extension=files.palette_extension, rigs=rigs)
        except _SkinPaletteBoundsError:
            source = getattr(scenes.get(appearance.identity), "mesh", None)
            if (isinstance(model, ModelFiles) or "/armor/" not in appearance.model_path.replace("\\", "/").casefold()
                    or source is None or source.has_bones or not source.submeshes
                    or any(part.bone_indices or part.bone_weights or part.source_bone_palette
                           or part.source_skin_weight_layout for part in source.submeshes)):
                raise
            if appearance.keep_template_physics:
                raise ValueError("Turn off Template cloth / physics to transfer this armour's weights from the character body.") from None
            from cdmw.services.new_item_skinning import rebind_armour_from_body
            files = rebind_armour_from_body(snapshot, appearance.model_path, files, stop_event=stop_event)
            validate_variant_rig(snapshot, appearance.model_path, files.pac_data, prefab_path=appearance.prefab_path)
        if baked:
            result[appearance.identity] = files
            continue
        from cdmw.services.new_item_surface import apply_surface_settings
        files = apply_surface_settings(files, appearance.surface_settings, result=model,
                                       scene=scenes.get(appearance.identity), stop_event=stop_event)
        from cdmw.services.new_item_shader_controls import apply_shader_controls
        result[appearance.identity] = apply_shader_controls(
            files, appearance.shader_controls, result=model, scene=scenes.get(appearance.identity), stop_event=stop_event, on_log=on_log)
    return result


def variant_skeleton(snapshot, target_path, original):
    from cdmw.core.skeleton_resolver import resolve_skeleton_for_model

    by_path, by_basename = snapshot.archive_index_maps()
    selected, _report = resolve_skeleton_for_model(
        snapshot.entry(target_path), archive_entries_by_normalized_path=by_path,
        archive_entries_by_basename=by_basename, pac_data=original,
        read_entry_data=lambda entry: snapshot.payload(entry.path),
    )
    if selected is None:
        raise ValueError("The selected variant's skeleton is missing or ambiguous.")
    return selected


def validate_variant_rig(snapshot, target_path, payload, *, prefab_path="", attachment_path=None,
                         palette_extension=None, rigs=None):
    """Preserve an exact attachment or require the target's actual skin palette.

    For a finished draft, ``target_path`` is its original PAC. In this case
    ``attachment_path`` is the template PAC occupying the selected prefab slot.
    ``rigs`` maps a PAB path to the skeleton the item ships in its place (the
    shipped rig with appended bones). The import's palette may then add those
    bones after the template's own palette, and nothing else.
    """
    from cdmw.modding.mesh_parser import parse_pac, resolve_pac_bone_palette
    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.services.new_item_template_model import is_placed_template
    original = snapshot.payload(target_path)
    mesh = parse_pac(payload, target_path)
    if not mesh.total_vertices:
        raise ValueError("The variant import contains no supported mesh geometry.")
    if palette_extension is None and (payload == original or is_placed_template(original, payload)):
        return "unchanged template binding"
    target_mesh = parse_pac(original, target_path)

    def rigid(value):
        return bool(value.submeshes) and all(
            len(part.bone_indices) == len(part.vertices) and len(part.bone_weights) == len(part.vertices)
            and all(tuple((index,weight) for index,weight in zip(indices,weights) if weight > 0) == ((0,1.0),)
                    for indices,weights in zip(part.bone_indices,part.bone_weights))
            for part in value.submeshes)

    if rigid(target_mesh) and palette_extension is None:
        if not rigid(mesh):
            raise ValueError("The rigid target requires its single attachment slot; this import changes the skin binding.")
        return "rigid prefab attachment"
    if prefab_path and rigid(mesh) and palette_extension is None:
        # A socket-attached weapon can contain weighted accessories without a
        # character PAB. A rigid replacement keeps the selected prefab's slot;
        # the discarded accessory weights do not give the import a body rig.
        if _has_exact_socket_attachment(snapshot.payload(prefab_path), attachment_path or target_path):
            return "rigid prefab attachment"
    selected = variant_skeleton(snapshot, target_path, original)
    shipped = snapshot.payload(selected.path)
    edited = (rigs or {}).get(str(selected.path).replace("\\", "/").lower())
    skeleton = parse_pab(shipped if edited is None else edited, selected.path)
    palette = resolve_pac_bone_palette(original, skeleton)
    if skeleton.parser_mode != "fixed" or skeleton.parse_warning or not palette:
        raise ValueError("The selected variant's skeleton is missing or ambiguous.")
    output_palette = resolve_pac_bone_palette(payload, skeleton)
    if palette_extension is not None:
        from cdmw.modding.pac_palette_extension import validate_palette_extension
        contract_rig = skeleton
        if attachment_path is not None and edited is not None:
            # A saved draft was weighted against the game rig. Another item
            # component may append bones, but it cannot alter a single source
            # record or change the slots the draft's palette resolves to.
            from cdmw.modding.skeleton_writer import appended_bones, read_pab_document
            appended_bones(read_pab_document(shipped, selected.path), read_pab_document(edited, selected.path))
            contract_rig = parse_pab(shipped, selected.path)
            if resolve_pac_bone_palette(payload, contract_rig) != output_palette:
                raise ValueError("The item changes a saved replacement's bone bindings.")
        validate_palette_extension(original, payload, contract_rig, palette_extension)
    elif edited is not None:
        shipped_count = len(parse_pab(shipped, selected.path).bones)
        if (tuple(output_palette[:len(palette)]) != tuple(palette)
                or any(index < shipped_count for index in output_palette[len(palette):])):
            raise ValueError("The import's skin palette differs from the selected variant's target rig "
                             "and the bones the item adds to it.")
    elif output_palette != palette:
        raise ValueError("The import's skin palette differs from the selected variant's target rig.")
    limit = len(output_palette)
    from cdmw.modding.pac_cloth import pac_cloth_lods
    for part in (part for level in pac_cloth_lods(payload) for part in level.submeshes):
        for indices, weights in zip(part.bone_indices,part.bone_weights):
            if any(weight > 0 and not 0 <= index < limit for index,weight in zip(indices,weights)):
                raise _SkinPaletteBoundsError("The imported skin weights reference bones outside the target palette.")
    return selected.path


@dataclass
class VariantPlan:
    settings: tuple
    stem_map: dict
    models: dict


def _allocate_variant_stems(planner, parts):
    from cdmw.core.archive_format import hashlittle
    from cdmw.core.equipment_visibility import POSTFIX_PATH, matching_postfixes
    parts = tuple(parts)
    if not parts:
        return {}
    snapshot = planner.snapshot
    # Portable variants must inherit the template's existing whole-part rules.
    # Copying those rules into the shared descriptor is not a supported package
    # operation. Keep their suffix on the allocated identity instead.
    postfix = (snapshot.payload(POSTFIX_PATH)
               if planner.independent and snapshot.has_entry(POSTFIX_PATH) else None)
    string_keys = set(snapshot.stringinfo_texts)
    names = set(snapshot.pappt.index())
    dye_keys = set()
    if snapshot.sources and "partprefabdyeslotinfo" in snapshot.sources.tables:
        from cdmw.services.new_item_dyes import load_dye_index
        dye_keys.update(row.key for row in load_dye_index(snapshot,stop_event=planner.stop_event).rows.values())
    mapping = {}
    for part in parts:
        suffix = hashlib.sha256(part.prefab_path.casefold().encode()).hexdigest()[:8]
        preferred = f"{planner.new_stem}_v{suffix}"
        inherited = matching_postfixes(postfix, part.stem) if postfix is not None else ()
        rule_suffix = max(inherited, key=len, default="")
        # Retain the source spelling as well as its matched rules.
        rule_suffix = part.stem[-len(rule_suffix):] if rule_suffix else ""
        for attempt in range(1000):
            planner.check()
            stem = (preferred if attempt == 0 else f"{preferred}_{attempt+1}") + rule_suffix
            if postfix is not None and matching_postfixes(postfix, stem) != inherited:
                continue
            models = tuple(str(PurePosixPath(path).with_name(f"{stem}_m{ordinal}.pac")) for ordinal,path in enumerate(part.pac_paths))
            hashes = {hashlittle(path.encode("utf-8"),0xC5EDE) for path in models}
            paths = [part.record.cloned(stem).prefab_path]
            for path in models:
                paths.extend((path,xml_path(path),path.replace("character/model/","character/bin__/meshphysics/").removesuffix(".pac")+".hkx"))
            if (stem in names or stringinfo_key(stem) in string_keys or hashes & dye_keys
                    or len(hashes) != len(models) or any(snapshot.has_entry(path) for path in paths)):
                continue
            mapping[part.stem] = stem
            names.add(stem)
            string_keys.add(stringinfo_key(stem))
            dye_keys.update(hashes)
            break
        else:
            raise ValueError("No collision-free identity is available for the selected variant.")
    return mapping


def prepare_variant_plan(planner):
    if planner.spec.variants is None:
        return None
    choices = tuple(planner.spec.variants)
    if len({value.identity for value in choices}) != len(choices):
        raise ValueError("A variant binding can be selected only once.")
    parts = {part.prefab_path.casefold():part for part in planner.family.parts if part.record is not None}
    selected_parts = {}
    for value in choices:
        variant_family(planner.family,value)
        part = parts[value.prefab_path.casefold()]
        selected_parts[part.stem] = part
    # A part only a DLC part table holds is out of reach of the new base ItemInfo row
    # (in game the copy drew no model), so an unselected one gets an unchanged copy too.
    snapshot = planner.snapshot
    if snapshot.pappt_base is not None and snapshot.pappt_base is not snapshot.pappt:
        held, combined = snapshot.pappt_base.index(), snapshot.pappt.index()
        for part in parts.values():
            if part.pac_paths and part.stem in combined and part.stem not in held:
                selected_parts.setdefault(part.stem, part)
    mapping = _allocate_variant_stems(planner,selected_parts.values())
    # Effects on other bindings remain explicit: the selected variants receive the
    # item effect and every unselected binding retains its shipped appearance.
    return VariantPlan(choices,mapping,dict(planner.variant_models))


def plan_variant_records(planner):
    variants = planner.variant_plan
    if not variants or not variants.stem_map:
        return
    texts = list(variants.stem_map.values())
    pair = planner.snapshot.stringinfo
    extra_pairs = [planner.table_data(sib) for sib in planner.snapshot.metadata_pairs.get("stringinfo", ()) if sib is not pair]
    body, header, _keys = append_stringinfo_strings(*planner.table_data(pair),texts,name="stringinfo",extra_pairs=extra_pairs)
    planner.patch(pair.payload_entry,body,"StringInfo: variant identities")
    planner.patch(pair.header_entry,header,"Variant identity directory")
    index = planner.snapshot.pappt.index()
    sheathed = planner.sheathed_stem_map()
    rows = [index[old].cloned(new) for old,new in variants.stem_map.items()]
    rows += [index[old].cloned(new) for old,new in sheathed.items()]
    base = planner.snapshot.pappt_base if planner.snapshot.pappt_base is not None else planner.snapshot.pappt
    donor = next(iter(variants.stem_map))
    table = insert_part_prefabs(base,rows,after_stem=donor if donor in base.index() else None)
    planner.patch(planner.snapshot.pappt_entry,encode_pappt(table),"PartPrefab: selected variant copies")
    planner.manifest["pappt_records"] = dict(variants.stem_map)
    planner.manifest["sheathed_records"] = dict(sheathed)


def plan_variant_files(planner):
    from cdmw.domain.new_item.spec import ModelSource
    from cdmw.services.new_item_dyes import plan_variant_dye
    from cdmw.services.new_item_planning import NewItemPlanError

    variants, snapshot = planner.variant_plan, planner.snapshot
    overrides = tuple(getattr(planner.spec, "texture_overrides", ()) or ())
    overrides_applied: set = set()
    by_prefab = {}
    for choice in variants.settings:
        by_prefab.setdefault(choice.prefab_path.casefold(),{})[choice.model_path.casefold()] = choice
    manifest, written = [], []
    donor = planner._effect_donor()
    imported_pac_by_old = {}
    for part in planner.family.parts:
        selected = by_prefab.get(part.prefab_path.casefold(), {})
        if part.stem not in variants.stem_map:
            for path in part.pac_paths:
                manifest.append({"prefab_path":part.prefab_path,"model_path":path,"appearance":"template"})
            continue
        new_stem = variants.stem_map[part.stem]
        paths = {}
        for ordinal, old in enumerate(part.pac_paths):
            planner.check()
            choice = selected.get(old.casefold())
            stem = f"{new_stem}_m{ordinal}"
            new = str(PurePosixPath(old).with_name(stem+".pac"))
            paths[old] = new
            model = variants.models.get(choice.identity) if choice else None
            imported = choice is not None and choice.custom_model
            if imported and model is None:
                raise ValueError(f"No applied model for {old}")
            # The template owns the prefab slot and allocated names. A saved
            # replacement owns the mesh binding, sidecar and implicit physics.
            source = old
            saved_replacement = model is not None and model.replacement_source is not None
            if saved_replacement:
                from cdmw.services.new_item_replacement import replacement_base
                if not imported or model.skeleton_edit is not None:
                    raise ValueError("A replacement draft needs its own unmodified source rig.")
                source = replacement_base(snapshot, old, model.replacement_source)
            if imported:
                imported_pac_by_old[old.casefold()] = new
            if model is not None:
                planner.summary.extend(f"  {old}: {note}" for note in model.notes)
                planner.warnings.extend(f"{old}: {warning}" for warning in model.warnings)
            payload = model.pac_data if model is not None else snapshot.payload(old)
            if imported and not choice.keep_template_physics and not saved_replacement:
                from cdmw.services.new_item_skinning import strip_template_vertex_physics
                payload = strip_template_vertex_physics(payload)
                planner.summary.append(f"  {old}: template cloth and jiggle bindings removed from every LOD.")
            planner.add(snapshot.entry(source),new,payload,f"Variant model: {new}")
            written.append(new)
            source_xml, new_xml = xml_path(source),xml_path(new)
            side = dict(model.side_files) if model is not None else {}
            material = side.get(source_xml)
            if material is None and snapshot.has_entry(source_xml):
                material = snapshot.payload(source_xml)
            if saved_replacement and material is None:
                # A prepared model can reach planning without going through
                # the draft loader. Its simulation bindings still need a PAC_XML.
                raise ValueError(f"Missing material for {source}. Restore its PAC_XML or choose a draft with materials.")
            texture_map = {}
            dds_fallback = planner._dds_template_entry(old, planner.family.files) if hasattr(planner, "_dds_template_entry") else snapshot.entry(old)
            # The package may serialize companions in a different order. Give
            # competing registry keys the same winner when rebuilding a draft.
            side_items = sorted(side.items()) if saved_replacement else side.items()
            for index,(path,data) in enumerate(side_items):
                if not path.lower().endswith(".dds"):
                    continue
                if model.replacement_source:
                    # Preserve normal, mask and other DDS suffixes that select
                    # the texture registry's header tag when DMM packs the item.
                    from cdmw.services.new_item_resource_copies import allocate_texture_path
                    target = allocate_texture_path(planner, stem, path)
                elif planner.independent:
                    target = str(PurePosixPath(path.replace("\\", "/").lower()).with_name(f"{stem}_t{index}.dds"))
                else:
                    target = str(PurePosixPath(path).with_name(f"{stem}_t{index}.dds"))
                planner.add(snapshot.entry(path) if snapshot.has_entry(path) else dds_fallback,target,data,f"Variant texture: {target}")
                texture_map[path] = target
                written.append(target)
            if material is not None:
                cloth_profile = getattr(model, "cloth_profile", None) if model is not None else None
                if cloth_profile is not None and imported and choice.keep_template_physics:
                    from cdmw.services.new_item_cloth_guides import CATALOGUE_PATH, assign_cloth_profile
                    catalogue = snapshot.payload(CATALOGUE_PATH) if snapshot.has_entry(CATALOGUE_PATH) else None
                    material = assign_cloth_profile(material, cloth_profile[0], cloth_profile[1], catalogue=catalogue)
                if saved_replacement:
                    # Check the final bytes on package replay too. Never discard
                    # per-vertex jiggle just because this model needs no cloth.
                    from cdmw.services.new_item_replacement import replacement_physics
                    cloth, material = replacement_physics(payload, material, snapshot)
                    if cloth != model.cloth_painted or (cloth and not choice.keep_template_physics):
                        raise ValueError("The replacement's cloth settings changed. Select the saved draft again.")
                elif imported and not choice.keep_template_physics:
                    from cdmw.services.new_item_skinning import strip_template_material_physics
                    material = strip_template_material_physics(material)
                if planner.independent:
                    from cdmw.core.pac_xml_references import parse_pac_xml_references
                    material = parse_pac_xml_references(material, check=planner.check).rewrite_textures(texture_map, check=planner.check)
                else:
                    short_map = {}
                    for old_p, new_p in texture_map.items():
                        norm_old = old_p.replace("\\", "/")
                        short_map[norm_old.casefold()] = new_p.replace("\\", "/").rsplit("/", 1)[-1]
                        short_map.setdefault(norm_old.rsplit("/", 1)[-1], new_p.replace("\\", "/").rsplit("/", 1)[-1])
                    material = planner._rewrite_pac_xml_texture_paths(material, texture_map, short_map)
                material = plan_variant_dye(planner,old,new,material,choice,imported)
                if overrides and not planner.independent:
                    from cdmw.services.new_item_texture_overrides import apply_texture_overrides
                    pre_rename_paths = {
                        new_p.replace("\\", "/").casefold(): old_p
                        for old_p, new_p in texture_map.items()
                    }
                    before_additions = len(planner.additions)
                    material, applied = apply_texture_overrides(
                        planner,
                        material,
                        overrides,
                        pre_rename_paths=pre_rename_paths,
                        fallback_template=dds_fallback,
                    )
                    written.extend(request.path for request in planner.additions[before_additions:])
                    overrides_applied |= applied
                if planner.independent:
                    from cdmw.services.new_item_resource_copies import copy_material_textures
                    material, copied = copy_material_textures(
                        planner, material, {},
                        stock=snapshot.payload(source_xml) if snapshot.has_entry(source_xml) else None)
                    written.extend(copied)
                planner.add(snapshot.entry(source_xml) if snapshot.has_entry(source_xml) else snapshot.entry(old),new_xml,material,f"Variant material: {new_xml}")
                written.append(new_xml)
            elif choice is not None and choice.dyes:
                raise ValueError("Dye authoring requires a complete model material file.")
            physics = source.replace("character/model/","character/bin__/meshphysics/").removesuffix(".pac")+".hkx"
            if snapshot.has_entry(physics):
                target = str(PurePosixPath(physics).with_name(stem+".hkx"))
                if imported and not choice.keep_template_physics:
                    from cdmw.services.new_item_skinning import template_collision_copy
                    collision = template_collision_copy(planner, physics)
                    planner.summary.append(f"  {old}: " + ("template collision shape copied; its cloth is not" if collision is not None
                                           else "the template's collision layout is not carried by packages; no mesh physics"))
                else:
                    collision = snapshot.payload(physics)
                if collision is not None:
                    planner.add(snapshot.entry(physics),target,collision,f"Variant physics: {target}")
                    written.append(target)
            manifest.append({"prefab_path":part.prefab_path,"model_path":old,"output_model":new,
                             **({"replacement_source": source} if saved_replacement else {}),
                             "appearance":"custom model" if imported else "owned template copy",
                             "companion":choice is None,"material_route":model.material_route if model else "template"})
        target = part.record.cloned(new_stem).prefab_path
        try:
            result = rewrite_prefab_paths_any_length(planner.prefab_source(part.prefab_path),paths)
        except ValueError as exc:
            raise ValueError(f"Cannot copy prefab {part.prefab_path}: {exc}") from exc
        if not result.edits:
            raise ValueError("The selected variant prefab has no exact model binding to repoint.")
        payload = planner._graft_effect(result.data,donor,target) if donor is not None and selected else result.data
        planner.add(snapshot.entry(part.prefab_path),target,payload,f"Variant prefab: {target}")
        written.append(target)
    if overrides:
        missing = [f"{material} {parameter}" for material, parameter, _digest in overrides
                   if (material.strip().casefold(), parameter) not in overrides_applied]
        if missing:
            raise NewItemPlanError("The model no longer has the part a texture override names: "
                                   + ", ".join(missing) + ". Reset it under Appearance > Texture maps.")
    sheathed_map = planner.sheathed_stem_map()
    if sheathed_map and imported_pac_by_old:
        primary_old = next(
            (item.path for item in planner.family.files_for("pac")
             if item.exists and item.path.lower().rsplit("/", 1)[-1] == f"{planner.family.model_stem.lower()}.pac"),
            None,
        )
        target_pac = imported_pac_by_old.get(primary_old.casefold()) if primary_old else None
        if target_pac is None:
            target_pac = next(iter(imported_pac_by_old.values()))
        for old_stem, new_stem in sheathed_map.items():
            part = next(p for p in planner.sheathed_parts() if p.stem == old_stem)
            if not part.prefab_path or not snapshot.has_entry(part.prefab_path):
                continue
            new_prefab = part.record.cloned(new_stem).prefab_path
            source = snapshot.payload(part.prefab_path)
            result = rewrite_prefab_paths_any_length(source, {part.pac_path: target_pac})
            if not result.edits:
                raise NewItemPlanError(f"{part.prefab_path} names no mesh to re-path to the imported model")
            payload = result.data
            if donor is not None:
                payload = planner._graft_effect(payload, donor, new_prefab)
            planner.add(snapshot.entry(part.prefab_path), new_prefab, payload,
                        f"sheathed prefab: {new_prefab} (draws the imported mesh instead of {part.pac_path.rsplit('/', 1)[-1]})")
            written.append(new_prefab)
    planner.manifest["sheathed_model"] = (
        planner.spec.sheathed_model.value if planner.spec.model_source is ModelSource.IMPORTED else None
    )
    planner.manifest["variants"] = manifest
    planner.manifest["model_files"] = written
