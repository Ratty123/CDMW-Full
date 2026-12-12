"""Role-mapped texture sync: the one place the normal-map green channel is flipped.

CDMW keeps game normal maps in DirectX orientation (green down). The add-on
shows them through a node-graph flip, so an image that came from CDMW stays
DirectX and goes back unchanged; an image Blender made (a bake, a new paint
canvas) is OpenGL and is flipped once on the way to CDMW. Flipping twice is
the identity, so CDMW -> Blender -> CDMW never drifts.

Pure Python 3.11: no `bpy`, no `cdmw`.
"""

from __future__ import annotations

#: CDMW's texture roles (Texture Editor / PBR paint) -> the bridge's role PNGs.
CDMW_ROLES = {"base_color": "albedo", "material": "roughness_metallic", "normal": "normal",
              "emissive": "emissive", "alpha": "alpha_cutout"}
BRIDGE_ROLES = {bridge: cdmw for cdmw, bridge in CDMW_ROLES.items()}
DIRECTX, OPENGL = "directx", "opengl"
_INVERT = bytes(255 - value for value in range(256))

# Longest edge of an interchange image. Zero keeps the exporter's automatic policy.
TEXTURE_LIMITS = ((512, "512"), (1024, "1K"), (2048, "2K"), (4096, "4K"), (8192, "8K"))


def texture_limit(value: object) -> int:
    """Accept only the presets, including string values from Blender and settings."""
    for pixels, _label in TEXTURE_LIMITS:
        if value == pixels or value == str(pixels):
            return pixels
    return 0


def limited_size(width: int, height: int, limit: int) -> tuple[int, int]:
    longest = max(width, height)
    if limit <= 0 or longest <= limit:
        return width, height
    return max(1, round(width * limit / longest)), max(1, round(height * limit / longest))


def flip_green_rgba(data: bytes, *, channels: int = 4) -> bytes:
    """Invert the green channel of 8-bit interleaved pixels (RGBA by default)."""

    if channels < 2 or len(data) % channels:
        raise ValueError("Pixel data is not a whole number of pixels.")
    out = bytearray(data)
    out[1::channels] = bytes(out[1::channels]).translate(_INVERT)
    return bytes(out)


def needs_flip(role: str, source_space: str, target_space: str = DIRECTX) -> bool:
    """Whether a `role` image in `source_space` must be flipped to reach `target_space`."""

    if role != "normal":
        return False
    if source_space not in {DIRECTX, OPENGL} or target_space not in {DIRECTX, OPENGL}:
        raise ValueError(f"Unknown normal-map space {source_space!r} -> {target_space!r}.")
    return source_space != target_space


def to_space(data: bytes, role: str, source_space: str, target_space: str = DIRECTX, *, channels: int = 4) -> bytes:
    return flip_green_rgba(data, channels=channels) if needs_flip(role, source_space, target_space) else bytes(data)


__all__ = ["BRIDGE_ROLES", "CDMW_ROLES", "DIRECTX", "OPENGL", "TEXTURE_LIMITS",
           "flip_green_rgba", "limited_size", "needs_flip", "texture_limit", "to_space"]
