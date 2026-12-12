"""Compose immutable effect layers without decoding on the UI thread."""
from dataclasses import replace

from cdmw.services.effect_placement_rotation import euler_xyz_matrix
from cdmw.services.effect_preview_model import EffectPreview, preview_effect_from_snapshot


def layer_matrix(layer):
    m = tuple(v * layer.scale for v in euler_xyz_matrix(layer.rotation))
    return (m[0], m[1], m[2], 0.0, m[3], m[4], m[5], 0.0, m[6], m[7], m[8], 0.0, *layer.offset, 1.0)


def preview_effect_layers(snapshot, layers, active_layer=0, *, cancelled=lambda: False):
    layers = tuple(layers)
    emitters, carriers, sub_links, notes, editor = [], [], [], [], []
    vector_fields, spline_tracks = {}, {}
    box = ((-0.5,) * 3, (0.5,) * 3)
    for index, layer in enumerate(layers):
        if not layer.stem:
            continue
        # A disabled layer still supplies its inspector, but contributes no particles.
        if not layer.enabled and index != active_layer:
            continue
        preview = preview_effect_from_snapshot(snapshot, layer.stem, layer.look, cancelled=cancelled)
        if index == active_layer:
            box = preview.box_min, preview.box_max
            editor = list(preview.editor_emitters)
        notes.extend(f"{layer.name or layer.stem}: {note}" for note in preview.notes)
        if layer.enabled:
            matrix = layer_matrix(layer)
            emitters.extend(replace(e, layer_index=index, layer_transform=matrix) for e in preview.emitters)
            carriers.extend(replace(c, layer_index=index, layer_transform=matrix) for c in preview.carriers)
            # Source slots are local to each effect, including duplicated layers.
            # Keep the original single-effect wire shape (implicit layer zero).
            for link in preview.sub_emitter_links:
                sub_links.append(dict(link, layer_index=index) if len(layers) > 1 else dict(link))
            vector_fields.update(preview.vector_fields)
            spline_tracks.update(preview.spline_tracks)
    return EffectPreview(
        "composition",
        tuple(emitters),
        *box,
        notes=tuple(notes),
        active_layer=active_layer,
        editor_emitters=tuple(editor),
        carriers=tuple(carriers),
        sub_emitter_links=tuple(sub_links),
        vector_fields=vector_fields,
        spline_tracks=spline_tracks,
    )
