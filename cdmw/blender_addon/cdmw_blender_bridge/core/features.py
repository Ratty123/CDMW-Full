"""Pinned glTF operator options and RNA feature detection.

The add-on reads the glTF operators' RNA properties at startup and fails
closed, naming the exact option or enum value, when a pinned setting is not
available in this Blender.

Pure Python 3.11: no `bpy`, no `cdmw`.
"""

from __future__ import annotations

from typing import Any, Mapping

MINIMUM_BLENDER = (4, 5, 0)

#: Pinned import options (12).
PINNED_IMPORT: dict[str, Any] = {
    "merge_vertices": False,
    "import_shading": "NORMALS",
    "disable_bone_shape": True,
    "bone_heuristic": "BLENDER",
    "guess_original_bind_pose": True,
    "import_pack_images": True,
    "import_merge_material_slots": True,
    "import_scene_extras": True,
    "import_scene_as_collection": True,
    "import_select_created_objects": False,
    "import_unused_materials": False,
    "import_webp_texture": False,
}

#: Pinned export options (31).
PINNED_EXPORT: dict[str, Any] = {
    "export_format": "GLB",
    "export_image_format": "AUTO",
    "use_selection": True,
    "export_apply": False,
    "export_attributes": True,
    "export_skins": True,
    "export_all_influences": True,
    "export_vertex_color": "ACTIVE",
    "export_normals": True,
    "export_texcoords": True,
    "export_tangents": False,
    "export_morph": True,
    "export_morph_normal": True,
    "export_try_sparse_sk": False,
    "export_materials": "EXPORT",
    "export_yup": True,
    "export_rest_position_armature": True,
    "export_def_bones": False,
    "export_extras": False,
    "export_cameras": False,
    "export_lights": False,
    "export_gn_mesh": False,
    "export_shared_accessors": False,
    "export_hierarchy_flatten_objs": False,
    "export_armature_object_remove": False,
    "export_leaf_bone": False,
    "export_draco_mesh_compression_enable": False,
    "export_unused_images": False,
    "export_unused_textures": False,
    "will_save_settings": False,
    "export_animations": False,
}

#: Pinned export options for animation clips returned to CDMW's Clip Editor.
PINNED_ANIMATION_EXPORT: dict[str, Any] = {
    **PINNED_EXPORT,
    "export_animations": True,
    # Only the motion now on the rig. By default Blender writes every action of the file that would
    # fit it, and CDMW reads one.
    "export_animation_mode": "ACTIVE_ACTIONS",
    "export_rest_position_armature": False,
    "export_apply": False,
}


class FeatureError(RuntimeError):
    """This Blender lacks a pinned option; the bridge refuses to run."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__("This Blender's glTF add-on lacks: " + ", ".join(missing))
        self.missing = missing


def missing_options(pinned: Mapping[str, Any], available: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Name every pinned option or enum value `available` does not offer.

    `available` maps a property identifier to `{"type": ..., "enum": [...]}`,
    as read from `get_rna_type().properties`.
    """

    missing = []
    for name, value in pinned.items():
        prop = available.get(name)
        if prop is None:
            missing.append(name)
            continue
        kind = str(prop.get("type", "") or "")
        if kind == "ENUM":
            items = prop.get("enum") or ()
            # A dynamic enum lists no items without a context; the operator
            # still refuses an unknown value when it runs.
            if items and value not in items:
                missing.append(f"{name}={value}")
        elif kind == "BOOLEAN" and not isinstance(value, bool):
            missing.append(f"{name}:bool")
    return missing


def require_options(import_props: Mapping[str, Mapping[str, Any]], export_props: Mapping[str, Mapping[str, Any]]) -> None:
    missing = [f"import.{name}" for name in missing_options(PINNED_IMPORT, import_props)]
    missing += [f"export.{name}" for name in missing_options(PINNED_EXPORT, export_props)]
    if missing:
        raise FeatureError(missing)


def version_note(version: tuple[int, int, int], tested: list[str]) -> str:
    """Empty when tested; otherwise the note the panel shows."""

    if tuple(version) < MINIMUM_BLENDER:
        return f"Blender {'.'.join(map(str, version))} is older than 4.5 LTS, the oldest the bridge supports."
    label = ".".join(map(str, version))
    major_minor = ".".join(map(str, version[:2]))
    if label in tested or major_minor in tested:
        return ""
    return f"Blender {label} is an untested version. It has the export options the bridge needs."


__all__ = ["FeatureError", "MINIMUM_BLENDER", "PINNED_ANIMATION_EXPORT", "PINNED_EXPORT", "PINNED_IMPORT",
           "missing_options", "require_options", "version_note"]
