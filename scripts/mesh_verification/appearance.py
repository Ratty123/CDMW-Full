"""Build separate, unmounted DMM checks for Kliff's equipped 0054 outfit."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import math
from pathlib import Path
import subprocess
import tempfile

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.material_shader_controls import control_material_sources, rewrite_shader_controls
from cdmw.core.papgt_format import read_papgt_directories
from cdmw.domain.mesh.cloth_guides import PacClothGuideRule
from cdmw.domain.mesh.jiggle import PacJiggleRule
from cdmw.domain.mesh.shader_controls import ShaderControls
from cdmw.modding.mesh_parser import resolve_pac_bone_palette
from cdmw.modding.pabv_parser import decode_pac_embedded_volumes
from cdmw.modding.pac_cloth import decode_pac_cloth_binding, pac_cloth_lods
from cdmw.modding.pac_cloth_guide_builder import create_pac_cloth_guides_with_report
from cdmw.modding.pac_cloth_guides import decode_pac_cloth_guides, inspect_guide_topology
from cdmw.modding.pac_jiggle import PAC_JIGGLE_OFFSET, apply_pac_jiggle_rules
from cdmw.modding.skeleton_parser import parse_pab
from cdmw.services.new_item_cloth_guides import CATALOGUE_PATH, assign_cloth_profile

from .publish import publish_folder

ARCHIVE = "0009"
UPPER = "character/model/1_pc/1_phm/armor/9_upperbody/cd_phm_00_ub_inner_0054.pac"
LOWER = "character/model/1_pc/1_phm/armor/10_lowerbody/cd_phm_00_lb_inner_0054.pac"
UPPER_XML = UPPER.replace("/model/", "/modelproperty/") + "_xml"
LOWER_XML = LOWER.replace("/model/", "/modelproperty/") + "_xml"
SKELETON = "character/model/1_pc/1_phm/phm_01.pab"
BELTS = ("cd_phm_00_belt_0080_01", "cd_phm_00_belt_0014")
TUNIC = "cd_phm_00_ub_0052"
TROUSERS = "cd_phm_00_lb_0051"
PIN_HEIGHT = 0.68
INPUTS = {
    "shader": (UPPER_XML,),
    "cloth": (LOWER, LOWER_XML, SKELETON, CATALOGUE_PATH),
    "jiggle": (UPPER,),
    "blender": (UPPER, UPPER_XML),
}


def _require(condition, reason):
    if not condition:
        raise ValueError(f"Outfit verification failed. {reason}")


def _entries(game, paths):
    mounts = read_papgt_directories((game / "meta/0.papgt").read_bytes())
    _require(any(m.name == ARCHIVE for m in mounts), "The game does not list archive 0009.")
    found = {}
    for layer in [*sorted((game / "dlc").glob("dlc_*")), game]:
        pamt = layer / ARCHIVE / "0.pamt"
        if pamt.is_file():
            for entry in parse_archive_pamt(pamt):
                key = entry.path.replace("\\", "/").casefold()
                if key in paths:
                    found.setdefault(key, entry)
    _require(set(found) == set(paths), f"Missing outfit assets {sorted(set(paths) - found.keys())}.")
    return found


def _shader(source):
    text = source.decode("utf-8")
    before = control_material_sources(text)
    _require(set(BELTS) <= before.keys(), "Both equipment belt materials must exist.")
    controls = ShaderControls("SkinnedMeshGlass", values=(
        ("_tintOpacity", (0.98,)), ("_roughness", (0.1,)), ("_glassColor", (1.0, 0.04, 0.49)),
    ), rebuild=True, force=True)
    edited, matched = rewrite_shader_controls(text, tuple((name, controls) for name in BELTS))
    after = control_material_sources(edited)
    _require(set(matched) == set(BELTS) and before.keys() == after.keys(), "Unexpected material selection.")
    for name in before:
        if name in BELTS:
            family, values, _ = after[name]
            _require(family == "SkinnedMeshGlass" and values["_glassColor"].upper() == "#FF0A7DFF"
                     and float(values["_tintOpacity"]) == 0.98 and float(values["_roughness"]) == 0.1,
                     f"Glass control readback disagrees for {name}.")
        else:
            _require(before[name] == after[name], f"Unrelated material {name} changed.")
    return {UPPER_XML: edited.encode("utf-8")}, {
        "materials": list(BELTS), "shader": "SkinnedMeshGlass", "glass_rgba": "#FF0A7DFF",
        "opacity": 0.98, "roughness": 0.1,
        "visual_check": "Look for two bright pink belts in daylight. Compare with the brown belts after removing this case.",
    }


def _levels(data, names):
    levels = pac_cloth_lods(data)
    _require(len(levels) == 4 and all(tuple(p.name.casefold() for p in level.submeshes) == names
                                      for level in levels), "The installed outfit parts or LODs have changed.")
    return levels


def _jiggle(source):
    levels = _levels(source, (*BELTS, TUNIC))
    edited = apply_pac_jiggle_rules(source, {2: PacJiggleRule(retained=0.0)})
    counts = []
    expected = bytearray(source)
    for level in levels:
        offsets = [i + PAC_JIGGLE_OFFSET for i in level.submeshes[2].source_vertex_offsets]
        counts.append(sum((source[i] & 15) != 15 for i in offsets))
        for offset in offsets:
            expected[offset] |= 15
    _require(sum(counts) > 0 and expected == edited, "Jiggle must only disable the tunic's active low nibbles.")
    return {UPPER: edited}, {
        "changed_vertices_by_lod": counts, "changed_vertices": sum(counts), "retained": 0.0,
        "visual_check": "Compare the tunic hem during the same run, stop and turn with and without this case.",
    }


def _cloth(inputs):
    original = inputs[LOWER]
    levels = _levels(original, (TROUSERS,))
    _require(decode_pac_cloth_guides(original) is None, "Trousers already have cloth guides.")
    skeleton = parse_pab(inputs[SKELETON])
    slots = resolve_pac_bone_palette(original, skeleton)
    palette = tuple(decode_pac_embedded_volumes(original).bone_palette)
    _require(palette and tuple(skeleton.bones[i].name_hash for i in slots) == palette,
             "The trouser bone palette does not resolve against the player skeleton.")
    rule = PacClothGuideRule(2, PIN_HEIGHT, palette, reduce_skinning=True)
    edited, report = create_pac_cloth_guides_with_report(original, {0: rule})
    _require(not report.skipped and not report.findings, f"Guide build needs review. {report}")
    guides = decode_pac_cloth_guides(edited)
    _require(guides is not None and len(guides.vertices) == report.guide_count, "Guide count mismatch.")
    topology = inspect_guide_topology(guides)
    _require(not topology["record_counts"]["unrecognized"] and not topology["pair_records_extra_edges"]
             and all(v for v in topology.values() if isinstance(v, bool)), "Invalid guide constraints.")
    pinned = sum(v == 255 for v in guides.channel_b)
    _require(0 < pinned < report.guide_count, "Expected both pinned and free guides.")
    for old, new in zip(levels, _levels(edited, (TROUSERS,)), strict=True):
        a, b = old.submeshes[0], new.submeshes[0]
        _require(a.faces == b.faces and a.vertices == b.vertices, "Cloth altered the source silhouette.")
    parts = [levels[0].submeshes[0].name]
    xml = assign_cloth_profile(inputs[LOWER_XML], "Lower_Fabric", parts, catalogue=inputs[CATALOGUE_PATH])
    _require(assign_cloth_profile(xml, "Lower_Fabric", parts) == xml, "Cloth profile did not round-trip.")
    exposed = sum(0.58 < vertex[1] < PIN_HEIGHT for vertex in levels[0].submeshes[0].vertices)
    _require(exposed > 0, "The expected free area above the boots is absent.")
    return {LOWER: edited, LOWER_XML: xml}, {
        "guide_count": report.guide_count, "pinned": pinned, "free": report.guide_count - pinned,
        "guide_triangles": len(guides.triangles), "palette_slots": len(slots), "source_lod": 2,
        "profile": "Lower_Fabric", "pin_height": PIN_HEIGHT, "vertices_above_boot_below_pin": exposed,
        "visual_check": "Watch the trouser band above the boots during bending and jogging. Compare the pinned waist.",
    }


# Scale around the buckle band's own bounds. The PAC is Y-up, Blender is Z-up.
# Expanding all three axes as a visibility marker leaves the belt floating.
BELT_SCALE = (0.99, 0.90, 0.99)
_BELT_EDIT = """
import bpy, sys
sys.path.insert(0, sys.argv[-3])
from cdmw_blender_bridge import blender_io, session
bpy.ops.wm.read_factory_settings(use_empty=True)
peer = session.open_link(sys.argv[-2], sys.argv[-1])
peer.pump()
if peer.state != "connected":
    raise RuntimeError(peer.last_error)
belt, = [obj for obj in blender_io.tagged_parts(peer.link_id) if int(obj["cdmw_part_index"]) == 0]
verts = belt.data.vertices
lo = [min(v.co[k] for v in verts) for k in range(3)]
hi = [max(v.co[k] for v in verts) for k in range(3)]
vertical = min(range(3), key=lambda k: hi[k] - lo[k])
radial_scale, height_scale = %r
for v in verts:
    for k in range(3):
        center = (lo[k] + hi[k]) / 2
        v.co[k] = center + (v.co[k] - center) * (height_scale if k == vertical else radial_scale)
belt.data.update()
peer.send_return("edit")
""" % (BELT_SCALE[:2],)


def _belt_fit(original, edited):
    """Compare corresponding band vertices against the tunic after PAC quantization."""
    import numpy as np

    from cdmw.domain.mesh.weight_transfer import nearest_surface_samples
    from .refit import _crossings

    def measure(level):
        belt, strap, tunic = level.submeshes
        samples = nearest_surface_samples(belt.vertices, tunic.vertices, tunic.faces,
                                          tunic.bone_indices, tunic.bone_weights)
        distances = np.asarray([s.distance for s in samples])
        _require(len(distances) == len(belt.vertices) and np.isfinite(distances).all(),
                 "Could not measure the waist belt against the tunic.")

        def triangles(part):
            return np.asarray(part.vertices)[np.asarray(part.faces)]

        band = triangles(belt)
        return distances, {
            "median": float(np.median(distances)), "p95": float(np.quantile(distances, 0.95)),
            "max": float(distances.max()), "tunic_crossings": _crossings(band, triangles(tunic)),
            "strap_crossings": _crossings(band, triangles(strap)),
        }

    before, initial = measure(original)
    after, fitted = measure(edited)
    increase = float((after - before).max())
    _require(increase <= 0.0021 and fitted["p95"] <= initial["p95"] + 0.0005,
             "The belt pulls away from the tunic. Reduce the waist scale.")
    _require(all(fitted[key] <= initial[key] for key in ("tunic_crossings", "strap_crossings")),
             "The belt creates more intersections with the tunic or lower strap.")
    return {"before": initial, "after": fitted, "max_individual_increase": increase,
            "scope": "Unsigned nearest surface distance in PAC units at the closest standing level."}


def _check_belt(source, edited):
    names = (*BELTS, TUNIC)
    original, built = _levels(source, names), _levels(edited, names)
    drift = 0.0
    cloth_rows = 0
    for lod, (old, new) in enumerate(zip(original, built, strict=True)):
        for index, (a, b) in enumerate(zip(old.submeshes, new.submeshes, strict=True)):
            _require(a.faces == b.faces and a.bone_indices == b.bone_indices and a.bone_weights == b.bone_weights
                     and len(a.vertices) == len(b.vertices), f"Topology or skinning changed on LOD {lod}, part {index}.")
            for i, j in zip(a.source_vertex_offsets, b.source_vertex_offsets, strict=True):
                cloth = decode_pac_cloth_binding(source, i)
                cloth_rows += cloth is not None
                _require(cloth == decode_pac_cloth_binding(edited, j)
                         and source[i + PAC_JIGGLE_OFFSET] == edited[j + PAC_JIGGLE_OFFSET],
                         f"Cloth or jiggle changed on LOD {lod}, part {index}.")
            for axis, (before, after) in enumerate(zip(zip(*a.vertices), zip(*b.vertices), strict=True)):
                expected = before
                if lod == 0 and index == 0:
                    mid = (max(before) + min(before)) / 2
                    scale = BELT_SCALE[axis]
                    expected = [mid + (v - mid) * scale for v in before]
                errors = [abs(x - y) for x, y in zip(expected, after, strict=True)]
                _require(all(map(math.isfinite, errors)), "A Blender vertex is not finite.")
                drift = max(drift, max(errors))
    _require(drift < 0.0001, f"Unexpected belt edit or unrelated vertex displacement ({drift:.6g}).")
    return {"max_coordinate_error": drift, "belt_vertices": len(original[0].submeshes[0].vertices),
            "cloth_bindings_preserved": cloth_rows}


def _blender(inputs, entries, blender, *, load_skeleton=False):
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.daemon import SimpleArchiveIndex, _StaticArchiveSource
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    from cdmw.services.blender_bridge.launcher import ADDON_SOURCE
    from cdmw.services.blender_bridge.link import CdmwLink
    from cdmw.services.blender_bridge.package import write_package
    from cdmw.services.blender_bridge.returns import stage_return
    from .blender_profile import isolated_environment

    def reader(entry):
        return inputs[entry.path.replace("\\", "/").casefold()]

    bodies = ArchiveBodies()
    bodies.set_source(_StaticArchiveSource(SimpleArchiveIndex(entries.values()), reader), read_entry=reader)
    with tempfile.TemporaryDirectory(prefix="cdmw-appearance-") as raw:
        root = Path(raw)
        # The visible test isolates geometry. Regression tests also import the
        # rig to exercise mixed four- and six-influence vertices on the same PAC.
        payload = ArchiveMeshCatalog(bodies).resolve_mesh_for_bridge(
            UPPER, work_dir=root, options={"load_skeleton": load_skeleton, "load_textures": False, "load_poses": False})
        if not isinstance(payload, dict):
            raise ValueError(f"Unable to prepare the outfit for Blender. {payload}")
        if load_skeleton:
            parts = payload["prepared"].parts
            _require(all(part["skinned"] and not part["weights_omitted"] for part in parts)
                     and any(part.get("vertex_influence_limits") for part in parts), "Expected mixed skinned parts.")
        with closing(CdmwLink(root / "workspace", payload["stem"])) as link:
            link.begin_export()
            generation = link.next_generation()
            body = write_package(link.root, link.private_root, generation, [payload["prepared"]],
                                 sidecars={payload["asset_id"]: payload["sidecar"]}, extras={"mesh_revision": 0})
            link.mark_attach()
            link.publish_package(body, link.load_package_json(generation), mesh_revision=0)
            process = subprocess.run(
                [str(blender), "--background", "--factory-startup", "--python-exit-code", "31",
                 "--python-expr", _BELT_EDIT, "--", str(ADDON_SOURCE.parent), str(link.root), link.link_id],
                env=isolated_environment(blender, root / "profile"),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False)
            _require(process.returncode == 0, (process.stdout + process.stderr)[-1500:])
            events = link.poll()
            _require(link.return_waiting is not None, "Blender did not return the outfit.")
            hello = next(event for event in events if event["kind"] == "hello")
            staged = stage_return(link.root, link.private_root, link.return_waiting, link.package)
            asset, = staged.assets
            built, route, warnings = BlenderDirectExporter().export_mesh_bytes(
                glb_path=asset.glb, sidecar_path=asset.companion, original_bytes=inputs[UPPER],
                source_path=UPPER, route="edit")
            _require(route == "edit" and not warnings, f"Unexpected Blender export route or warnings. {route} {warnings}")
    return {UPPER: built}, {
        **_check_belt(inputs[UPPER], built), "blender": hello["blender"], "addon_version": hello["addon_version"],
        "route": route, "geometry_only": not load_skeleton, "belt": BELTS[0], "scale_xyz": list(BELT_SCALE),
        "fit": _belt_fit(pac_cloth_lods(inputs[UPPER])[0], pac_cloth_lods(built)[0]),
        "visual_check": "Check the slimmer waist band from behind and below. Look for daylight and clipping.",
    }


def run(game: Path, output: Path, case: str, blender: Path | None = None) -> dict:
    """Create one independent loose mod. Never write into game archives or mount a mod."""
    game, output = Path(game).resolve(), Path(output).resolve()
    _require(case in INPUTS, f"Unknown case {case!r}.")
    _require(not output.is_relative_to(game) and not game.is_relative_to(output),
             "Output must be separate from the game directory.")
    _require(not output.exists() or (output.is_dir() and not any(output.iterdir())), "Output must be empty.")
    if case == "blender":
        _require(blender and Path(blender).is_file(), "Choose a Blender executable.")
    entries = _entries(game, INPUTS[case])
    inputs = {path: bytes(read_archive_entry_data(entry)[0]) for path, entry in entries.items()}
    if case == "shader":
        files, metrics = _shader(inputs[UPPER_XML])
    elif case == "jiggle":
        files, metrics = _jiggle(inputs[UPPER])
    elif case == "cloth":
        files, metrics = _cloth(inputs)
    else:
        files, metrics = _blender(inputs, entries, Path(blender))
    for path, data in files.items():
        _require(data and data != inputs[path], f"The {case} candidate did not change {path}.")
    output.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="appearance-stage-", dir=output.parent) as stage:
        for path, data in files.items():
            target = Path(stage) / ARCHIVE / path
            target.parent.mkdir(exist_ok=True, parents=True)
            with target.open("xb") as stream:
                stream.write(data)
            _require(target.read_bytes() == data, f"Readback failed for {path}.")
        _require(not any(output.iterdir()), "Output changed during generation.")
        publish_folder(Path(stage) / ARCHIVE, output / ARCHIVE)
    metrics.update(case=case, files=[f"{ARCHIVE}/{path}" for path in files],
                   source_sha256={k: sha256(inputs[k]).hexdigest() for k in files},
                   output_sha256={k: sha256(v).hexdigest() for k, v in files.items()})
    return metrics
