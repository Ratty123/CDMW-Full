"""Handle Blender's glTF G/B map with optional scalar Multiply nodes.

CDMW retains the original material definition on a texture edit. For a changed
factor, only the change relative to that retained factor belongs in the map.
"""

from __future__ import annotations

import math

import numpy as np

ROLE = "roughness_metallic"
_ORIGINAL = "cdmw_original_surface_factors"
_SYNCED = "cdmw_synced_surface_factors"
_SOCKETS = ("Roughness", "Metallic")


class FactorError(ValueError):
    """A texture return cannot represent this Blender material edit."""


def _controls(material, image):
    """Recognize only the standard importer graph. A direct link means 1.0."""
    shader = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if shader is None:
        return None
    controls = []
    for channel, name in enumerate(_SOCKETS, 1):
        socket = shader.inputs.get(name)
        if not socket or not socket.links:
            return None
        link = socket.links[0]
        control = None
        if link.from_node.type == "MATH":
            node = link.from_node
            a, b = node.inputs[:2]
            if node.operation != "MULTIPLY" or node.mute or bool(a.links) == bool(b.links):
                return None
            link, control = (a.links[0], b) if a.links else (b.links[0], a)
        split = link.from_node
        if split.type not in ("SEPARATE_COLOR", "SEPRGB") or getattr(split, "mode", "RGB") != "RGB":
            return None
        if link.from_socket != split.outputs[channel] or not split.inputs[0].links:
            return None
        texture = split.inputs[0].links[0]
        if texture.from_node.type != "TEX_IMAGE" or texture.from_node.image != image:
            return None
        if texture.from_socket != texture.from_node.outputs[0]:
            return None
        controls.append(control)
    return controls


def current(material, image):
    controls = _controls(material, image)
    if controls is None:
        return None
    return tuple(float(c.default_value) if c is not None else 1.0 for c in controls)


def remember(material, image):
    values = current(material, image)
    if values is not None:
        material[_ORIGINAL] = list(values)
        material[_SYNCED] = list(values)


def synced(material):
    return tuple(material.get(_SYNCED, ())) or None


def acknowledge(material, factors):
    material[_SYNCED] = list(factors)


def reset_controls(material, image):
    """A CDMW update already contains the last accepted factor changes."""
    original = material.get(_ORIGINAL)
    if original is None:
        return
    controls = _controls(material, image)
    if controls is None or any(c is None and f != 1.0 for c, f in zip(controls, original)):
        raise FactorError(f"{material.name}: restore the linked glTF Multiply nodes before refreshing.")
    for control, value in zip(controls, original):
        if control is not None:
            control.default_value = value
    acknowledge(material, original)


def apply(data: bytes, material, factors) -> bytes:
    original = material.get(_ORIGINAL)
    if original is None:
        return data
    if factors is None:
        raise FactorError(f"{material.name}: use the same G/B map with optional Multiply nodes for roughness and metal.")
    if tuple(original) == factors:
        return data
    pixels = np.frombuffer(data, np.uint8).reshape(-1, 4).copy()
    for channel, (base, factor) in enumerate(zip(original, factors), 1):
        if base == factor:
            continue
        name = _SOCKETS[channel - 1]
        if base <= 0 or not math.isfinite(factor) or not 0 <= factor <= 1:
            raise FactorError(f"{material.name}: {name} needs a nonzero source factor and a new value from 0 to 1.")
        values = pixels[:, channel].astype(np.float32) * (factor / base)
        if values.max() > 255.0001:
            raise FactorError(f"{material.name}: lower {name}. This factor would clip the original material map.")
        pixels[:, channel] = values + 0.5
    return pixels.tobytes()
