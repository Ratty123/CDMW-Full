"""Live rendered preview image cache for Blender's CDMW Import UI.

Receives textured PNGs rendered offscreen by CDMW's Rust wgpu/D3D12 preview
pipeline (`preview_ready`) and exposes a Blender `icon_id` for `template_icon`.
Pure Python 3.11 + `bpy.utils.previews` (no `cdmw` imports).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Mapping

import bpy

from .core import protocol

MAX_BLENDER_PREVIEWS = 64
DEFAULT_PREVIEW_SIZE = 512

ANGLE_PRESETS: dict[str, tuple[float | None, float | None]] = {
    "front": (None, None),
    "back": (180.0, 10.0),
    "left": (-90.0, 10.0),
    "right": (90.0, 10.0),
}

_collection = None
_key_order: list[str] = []
_meta_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
_state: dict[str, Any] = {
    "link_id": "",
    "path": "",
    "kind": "mesh",
    "angle": "front",
    "request_id": 0,
    "status": "idle",
    "icon_id": 0,
    "summary": "",
    "error": "",
    "cached": False,
    "backend": "",
}


def _ensure_collection():
    global _collection
    if _collection is None:
        import bpy.utils.previews

        _collection = bpy.utils.previews.new()
    return _collection


def clear() -> None:
    """Release all loaded preview icons (called from `ui.unregister()`)."""

    global _collection
    _key_order.clear()
    _meta_cache.clear()
    if _collection is not None:
        try:
            import bpy.utils.previews

            bpy.utils.previews.remove(_collection)
        except Exception:  # noqa: BLE001
            try:
                _collection.clear()
            except Exception:  # noqa: BLE001
                pass
        _collection = None
    _state.update({
        "link_id": "",
        "path": "",
        "kind": "mesh",
        "angle": "front",
        "request_id": 0,
        "status": "idle",
        "icon_id": 0,
        "summary": "",
        "error": "",
        "cached": False,
        "backend": "",
    })


def state() -> dict[str, Any]:
    return dict(_state)


def _load_full_res_preview(col, cache_key: str, png_path: Path) -> int:
    images_api = getattr(getattr(bpy, "data", None), "images", None)
    if images_api is None or not hasattr(images_api, "load") or not hasattr(col, "new"):
        return 0
    img = None
    try:
        img = images_api.load(str(png_path), check_existing=False)
        w, h = int(img.size[0]), int(img.size[1])
        if w <= 0 or h <= 0:
            return 0
        try:
            import numpy as np

            buf = np.empty(w * h * 4, dtype=np.float32)
            img.pixels.foreach_get(buf)
        except Exception:  # noqa: BLE001
            buf = list(img.pixels)
        item = col.new(cache_key)
        item.image_size = (w, h)
        if hasattr(item.image_pixels_float, "foreach_set"):
            item.image_pixels_float.foreach_set(buf)
        else:
            item.image_pixels_float[:] = buf
        icon_id = int(getattr(item, "icon_id", 0) or 0)
        is_bg = bool(getattr(getattr(bpy, "app", None), "background", False))
        if not is_bg and icon_id <= 0:
            if cache_key in col:
                del col[cache_key]
            return 0
        return icon_id
    except Exception:  # noqa: BLE001
        if cache_key in col:
            try:
                del col[cache_key]
            except Exception:  # noqa: BLE001
                pass
        return 0
    finally:
        if img is not None and hasattr(images_api, "remove"):
            try:
                images_api.remove(img)
            except Exception:  # noqa: BLE001
                pass


def _load_icon(cache_key: str, png_path: Path) -> int:
    col = _ensure_collection()
    if cache_key in col:
        _key_order[:] = [k for k in _key_order if k != cache_key] + [cache_key]
        return int(col[cache_key].icon_id)
    while len(_key_order) >= MAX_BLENDER_PREVIEWS:
        oldest = _key_order.pop(0)
        for meta_key in [k for k, v in _meta_cache.items() if v.get("cache_key") == oldest]:
            _meta_cache.pop(meta_key, None)
        if oldest in col:
            try:
                del col[oldest]
            except Exception:  # noqa: BLE001
                pass
    icon_id = _load_full_res_preview(col, cache_key, png_path)
    if cache_key in col:
        _key_order.append(cache_key)
        return icon_id
    item = col.load(cache_key, str(png_path), "IMAGE")
    _key_order.append(cache_key)
    return int(item.icon_id)


def request_for(hub_session: Any, kind: str, path: str, *, angle: str = "front", force: bool = False) -> int:
    """Request a live preview for `(kind, path, angle)`, deduplicating identical state."""

    norm_path = str(path or "").strip()
    link_id = str(getattr(hub_session, "link_id", "") or "")
    if link_id != _state["link_id"]:
        clear()
        _state["link_id"] = link_id
    norm_kind = str(kind or "mesh").strip() or "mesh"
    norm_angle = angle if angle in ANGLE_PRESETS else "front"
    if not norm_path:
        _state.update({
            "path": "",
            "kind": norm_kind,
            "angle": norm_angle,
            "request_id": 0,
            "status": "idle",
            "icon_id": 0,
            "summary": "",
            "error": "",
            "backend": "",
            "cached": False,
        })
        return 0
    if (
        not force
        and _state["path"] == norm_path
        and _state["kind"] == norm_kind
        and _state["angle"] == norm_angle
        and _state["status"] in {"loading", "ready"}
    ):
        return int(_state["request_id"])

    cached_meta = _meta_cache.get((norm_kind, norm_path, norm_angle)) if not force else None
    if cached_meta is not None:
        cache_key = str(cached_meta.get("cache_key") or "")
        col = _collection
        if not cache_key:
            _state.update({
                "path": norm_path,
                "kind": norm_kind,
                "angle": norm_angle,
                "request_id": 0,
                "status": "ready",
                "icon_id": 0,
                "summary": str(cached_meta.get("summary") or ""),
                "error": "",
                "cached": True,
                "backend": str(cached_meta.get("backend") or ""),
            })
            return 0
        if col is not None and cache_key in col:
            _key_order[:] = [k for k in _key_order if k != cache_key] + [cache_key]
            _state.update({
                "path": norm_path,
                "kind": norm_kind,
                "angle": norm_angle,
                "request_id": 0,
                "status": "ready",
                "icon_id": int(col[cache_key].icon_id),
                "summary": str(cached_meta.get("summary") or ""),
                "error": "",
                "cached": True,
                "backend": str(cached_meta.get("backend") or ""),
            })
            return 0
        _meta_cache.pop((norm_kind, norm_path, norm_angle), None)

    yaw, pitch = ANGLE_PRESETS[norm_angle]
    req_id = int(
        hub_session.request_preview(
            norm_kind,
            norm_path,
            size=DEFAULT_PREVIEW_SIZE,
            yaw_degrees=yaw,
            pitch_degrees=pitch,
        )
    )
    _state.update({
        "path": norm_path,
        "kind": norm_kind,
        "angle": norm_angle,
        "request_id": req_id,
        "status": "loading",
        "icon_id": 0,
        "summary": "",
        "error": "",
        "cached": False,
        "backend": "",
    })
    return req_id


def on_preview_ready(session_obj: Any, body: Mapping[str, Any]) -> bool:
    """Handle `preview_ready` from CDMW; drops stale responses and loads verified PNGs."""

    req_id = int(body.get("request_id", 0) or 0)
    # A cached result or a cleared selection has no outstanding request.
    # Old and new Hub sessions also reuse the same request numbers.
    if not req_id or req_id != int(_state["request_id"]):
        return False
    if _state["link_id"] and _state["link_id"] != getattr(session_obj, "link_id", None):
        return False
    _state["request_id"] = 0
    ok = bool(body.get("ok", False))
    _state["path"] = str(body.get("path") or _state["path"])
    _state["kind"] = str(body.get("kind") or _state["kind"])
    _state["summary"] = str(body.get("summary") or "")
    _state["backend"] = str(body.get("backend") or "")
    _state["cached"] = bool(body.get("cached", False))
    if not ok:
        _state["status"] = "error"
        _state["icon_id"] = 0
        _state["error"] = str(body.get("error") or "Preview could not be rendered.")
        return True

    files = list(body.get("files") or ())
    preview_ref = next((ref for ref in files if ref.get("role") == "preview"), None) or (files[0] if files else None)
    icon_id = 0
    cache_key = ""
    if preview_ref is not None:
        try:
            png_path = protocol.resolve_payload(session_obj.root, preview_ref)
            digest = str(preview_ref.get("sha256") or "")[:12]
            key_src = f"{_state['kind']}|{_state['path']}|{_state['angle']}|{digest}"
            cache_key = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:24]
            icon_id = _load_icon(cache_key, png_path)
        except Exception as exc:  # noqa: BLE001
            _state["status"] = "error"
            _state["icon_id"] = 0
            _state["error"] = str(exc)
            return True
    _state["status"] = "ready"
    _state["icon_id"] = icon_id
    _state["error"] = ""
    meta_key = (str(_state["kind"]), str(_state["path"]), str(_state["angle"] or "front"))
    _meta_cache[meta_key] = {
        "cache_key": cache_key,
        "summary": str(_state["summary"]),
        "backend": str(_state["backend"]),
    }
    while len(_meta_cache) > MAX_BLENDER_PREVIEWS * 4:
        _meta_cache.pop(next(iter(_meta_cache)))
    return True


__all__ = ["ANGLE_PRESETS", "DEFAULT_PREVIEW_SIZE", "clear", "on_preview_ready", "request_for", "state"]
