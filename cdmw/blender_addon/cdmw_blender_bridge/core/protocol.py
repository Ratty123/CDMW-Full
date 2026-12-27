"""Blender Bridge protocol v1: message shapes and validation.

Shared by CDMW and the Blender add-on. Pure Python 3.11: no `bpy`, no `cdmw`.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping

PROTOCOL_VERSION = 1
ADDON_VERSION = "3.4.0"
#: Largest control message either side accepts, in bytes.
MAX_MESSAGE_BYTES = 256 * 1024
#: Largest payload file (GLB, PNG, package.json) either side reads, in bytes.
MAX_PAYLOAD_BYTES = 1024 * 1024 * 1024

TO_BLENDER = "to_blender"
TO_CDMW = "to_cdmw"
DIRECTIONS = (TO_BLENDER, TO_CDMW)

#: Message types each direction may carry.
BLENDER_TO_CDMW_TYPES = frozenset({
    "hello", "loaded", "status", "rig_pull_request", "search_request", "asset_pull_request",
    "local_import_request", "preview_request", "export_request", "config_update", "return_ready", "goodbye",
    "scene_report",
})
CDMW_TO_BLENDER_TYPES = frozenset({
    "package_ready", "texture_update", "return_result", "cdmw_changed", "search_results",
    "preview_ready", "hub_status", "export_result", "link_closing", "scene_command",
})
MESSAGE_TYPES = {TO_CDMW: BLENDER_TO_CDMW_TYPES, TO_BLENDER: CDMW_TO_BLENDER_TYPES}

#: Asset kinds & smart browse categories supported by Hub search & pull.
BROWSE_KINDS = frozenset({"mesh", "character", "animation", "outfit"})
BROWSE_CATEGORIES = ("all", "sets", "outfits", "weapons", "hair", "characters", "animations", "props", "npcs")
#: What CDMW may ask of the Blender scene for an AI connection. Sent only to add-ons that list the capability.
SCENE_ACTIONS = ("report", "fit", "add", "show", "restore")
SCENE_CAPABILITY = "scene_commands_v1"
EXPORT_MODES = frozenset({"dmm_mod", "game_file", "live_preview"})
#: How the rig is drawn. "connected" is a drawing only; the bones keep the axes of the game.
RIG_DISPLAY_MODES = ("connected", "stick", "hidden", "octahedral")
DEFAULT_RIG_DISPLAY = "connected"

#: Return routes a `return_ready` message may name.
RETURN_ROUTES = ("edit", "replacement", "new_item", "animation")
#: Outcomes CDMW reports in `return_result`.
RETURN_OUTCOMES = ("applied", "refused", "discarded", "superseded")
#: Role PNGs either side may carry.
TEXTURE_ROLES = ("albedo", "normal", "roughness_metallic", "emissive", "alpha_cutout")

#: Link and sync states shown in both UIs.
LINK_STATES = ("none", "exporting", "launching", "waiting_hello", "connected",
               "blender_missing", "blender_closed", "closed", "faulted")
SYNC_STATES = ("in_sync", "edited_in_blender", "return_waiting", "cdmw_changed", "both_changed")

HELLO_TIMEOUT_SECONDS = 60.0
HEARTBEAT_STALE_SECONDS = 10.0

_LINK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}-[0-9a-f]{8}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def rig_display_mode(value: object) -> str:
    """`value` as one of the rig display modes; anything unknown is the default."""

    mode = str(value or "").strip().lower()
    return mode if mode in RIG_DISPLAY_MODES else DEFAULT_RIG_DISPLAY


class ProtocolError(ValueError):
    """A message or payload broke the protocol; the link faults."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def is_valid_link_id(value: object) -> bool:
    return isinstance(value, str) and bool(_LINK_ID.match(value))


def make_link_id(asset_stem: str, token_hex8: str) -> str:
    """`<asset-stem>-<8 hex>`, with the stem reduced to safe filename letters."""

    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(asset_stem or "asset")).strip("._-") or "asset"
    token = str(token_hex8).lower()
    if not re.fullmatch(r"[0-9a-f]{8}", token):
        raise ProtocolError("LINK_ID", "A link token is eight hexadecimal digits.")
    link_id = f"{stem[:40]}-{token}"
    if not is_valid_link_id(link_id):
        raise ProtocolError("LINK_ID", f"Cannot build a link id from {asset_stem!r}.")
    return link_id


def make_message(direction: str, link_id: str, seq: int, message_type: str,
                 body: Mapping[str, Any] | None = None) -> dict[str, Any]:
    message = {
        "protocol": PROTOCOL_VERSION,
        "link_id": link_id,
        "direction": direction,
        "seq": int(seq),
        "type": message_type,
        "body": dict(body or {}),
    }
    validate_message(message, direction=direction, link_id=link_id, expected_seq=int(seq))
    return message


def encode_message(message: Mapping[str, Any]) -> bytes:
    data = json.dumps(message, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError("MESSAGE_TOO_LARGE",
                            f"A {message.get('type')} message is {len(data)} bytes; the limit is {MAX_MESSAGE_BYTES}.")
    return data


def decode_message(data: bytes, *, direction: str, link_id: str, expected_seq: int) -> dict[str, Any]:
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError("MESSAGE_TOO_LARGE", f"A message of {len(data)} bytes exceeds {MAX_MESSAGE_BYTES}.")
    try:
        message = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ProtocolError("MESSAGE_JSON", f"A message is not valid JSON: {exc}") from None
    validate_message(message, direction=direction, link_id=link_id, expected_seq=expected_seq)
    return message


def _reject_constant(name: str):
    raise ValueError(f"non-finite number {name}")


def validate_message(message: object, *, direction: str, link_id: str, expected_seq: int) -> None:
    if not isinstance(message, dict):
        raise ProtocolError("MESSAGE_SHAPE", "A message is a JSON object.")
    if message.get("protocol") != PROTOCOL_VERSION:
        raise ProtocolError("PROTOCOL_VERSION", f"Unsupported protocol {message.get('protocol')!r}; this side speaks 1.")
    if direction not in DIRECTIONS or message.get("direction") != direction:
        raise ProtocolError("DIRECTION", f"A message for {message.get('direction')!r} arrived in {direction}.")
    if message.get("link_id") != link_id or not is_valid_link_id(link_id):
        raise ProtocolError("LINK_MISMATCH", "A message names a different link.")
    seq = message.get("seq")
    if type(seq) is not int or seq != expected_seq:
        raise ProtocolError("SEQUENCE", f"Expected message {expected_seq}, got {seq!r}.")
    message_type = message.get("type")
    if message_type not in MESSAGE_TYPES[direction]:
        raise ProtocolError("MESSAGE_TYPE", f"{message_type!r} is not a {direction} message.")
    body = message.get("body")
    if not isinstance(body, dict):
        raise ProtocolError("MESSAGE_SHAPE", "A message body is a JSON object.")
    _validate_body(message_type, body)


def _validate_body(message_type: str, body: Mapping[str, Any]) -> None:
    for ref in body.get("files", ()) or ():
        validate_file_ref(ref)
    if message_type == "return_ready":
        route = body.get("route")
        if route not in RETURN_ROUTES:
            raise ProtocolError("RETURN_ROUTE", f"Unknown return route {route!r}.")
        if not body.get("files"):
            raise ProtocolError("RETURN_FILES", "A return names the GLB it carries.")
        for role in (body.get("textures") or {}):
            if role not in TEXTURE_ROLES:
                raise ProtocolError("TEXTURE_ROLE", f"Unknown texture role {role!r}.")
    elif message_type == "return_result":
        if body.get("outcome") not in RETURN_OUTCOMES:
            raise ProtocolError("RETURN_OUTCOME", f"Unknown return outcome {body.get('outcome')!r}.")
    elif message_type == "texture_update":
        for role in (body.get("textures") or {}):
            if role not in TEXTURE_ROLES:
                raise ProtocolError("TEXTURE_ROLE", f"Unknown texture role {role!r}.")
    elif message_type == "search_request":
        kind = body.get("kind", "mesh")
        if kind not in BROWSE_KINDS:
            raise ProtocolError("BROWSE_KIND", f"Unknown browse kind {kind!r}.")
        category = body.get("category", "all")
        if not isinstance(category, str) or category not in BROWSE_CATEGORIES:
            raise ProtocolError("BROWSE_CATEGORY", f"Unknown browse category {category!r}.")
        query = body.get("query", "")
        if not isinstance(query, str) or len(query) > 256:
            raise ProtocolError("BROWSE_QUERY", "A search query is a short string.")
        limit = body.get("limit", 80)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ProtocolError("BROWSE_LIMIT", "Search limit must be between 1 and 500.")
    elif message_type == "asset_pull_request":
        kind = body.get("kind", "mesh")
        if kind not in BROWSE_KINDS:
            raise ProtocolError("BROWSE_KIND", f"Unknown browse kind {kind!r}.")
        path = body.get("path", "")
        if not isinstance(path, str) or not path.strip() or len(path) > 512:
            raise ProtocolError("BROWSE_PATH", "An asset pull request requires an archive path.")
    elif message_type == "local_import_request":
        path = body.get("path", "")
        if not isinstance(path, str) or not path.strip() or len(path) > 1024:
            raise ProtocolError("LOCAL_PATH", "A local import request requires a file path.")
    elif message_type == "preview_request":
        kind = body.get("kind", "mesh")
        if kind not in BROWSE_KINDS:
            raise ProtocolError("BROWSE_KIND", f"Unknown preview kind {kind!r}.")
        path = body.get("path", "")
        if not isinstance(path, str) or not path.strip() or len(path) > 512:
            raise ProtocolError("BROWSE_PATH", "A preview request requires an archive path.")
        size = body.get("size", 256)
        if type(size) is not int or not 64 <= size <= 512:
            raise ProtocolError("PREVIEW_SIZE", "Preview size must be between 64 and 512.")
        for key, lo, hi in (("yaw_degrees", -360.0, 360.0), ("pitch_degrees", -89.0, 89.0)):
            if key in body and body[key] is not None:
                val = body[key]
                if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                    raise ProtocolError("PREVIEW_CAMERA", f"Invalid {key}.")
                if not lo <= float(val) <= hi:
                    raise ProtocolError("PREVIEW_CAMERA", f"{key} must be between {lo} and {hi}.")
    elif message_type == "preview_ready":
        if not isinstance(body.get("ok"), bool):
            raise ProtocolError("PREVIEW_RESULT", "Preview result must indicate ok status.")
    elif message_type == "export_request":
        mode = body.get("mode", "")
        if mode not in EXPORT_MODES:
            raise ProtocolError("EXPORT_MODE", f"Unknown export mode {mode!r}.")
        route = body.get("route", "auto")
        if route not in ("auto", *RETURN_ROUTES):
            raise ProtocolError("RETURN_ROUTE", f"Unknown export route {route!r}.")
        if mode != "live_preview" and not body.get("files"):
            raise ProtocolError("RETURN_FILES", "An export request must include an asset file.")
    elif message_type == "config_update":
        for key in ("game_root", "dmm_mods_root"):
            val = body.get(key, "")
            if not isinstance(val, str) or len(val) > 1024:
                raise ProtocolError("CONFIG_VALUE", f"Invalid configuration string for {key}.")
    elif message_type == "export_result":
        if not isinstance(body.get("ok"), bool):
            raise ProtocolError("EXPORT_RESULT", "Export result must indicate ok status.")
    elif message_type in ("scene_command", "scene_report"):
        if body.get("action") not in SCENE_ACTIONS:
            raise ProtocolError("SCENE_ACTION", f"Unknown scene action {body.get('action')!r}.")
        if type(body.get("request_id")) is not int:
            raise ProtocolError("SCENE_REQUEST", "A scene message carries the number of its request.")
    elif message_type == "search_results":
        results = body.get("results", ())
        if not isinstance(results, list):
            raise ProtocolError("SEARCH_RESULTS", "Search results must be a list.")


def validate_relative_path(value: object) -> str:
    """Return a normalized forward-slash relative path, or raise."""

    if not isinstance(value, str) or not value or len(value) > 240:
        raise ProtocolError("PATH", "A payload path is a non-empty relative string.")
    if "\x00" in value or "\\" in value or ":" in value:
        raise ProtocolError("PATH", f"Payload path {value!r} is not a plain relative path.")
    posix = PurePosixPath(value)
    if posix.is_absolute() or PureWindowsPath(value).is_absolute() or PureWindowsPath(value).drive:
        raise ProtocolError("PATH", f"Payload path {value!r} is absolute.")
    parts = value.split("/")
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ProtocolError("PATH", f"Payload path {value!r} leaves the link folder.")
    return posix.as_posix()


def validate_file_ref(ref: object) -> dict[str, Any]:
    if not isinstance(ref, dict):
        raise ProtocolError("FILE_REF", "A payload file reference is an object.")
    validate_relative_path(ref.get("path"))
    size = ref.get("size")
    if type(size) is not int or not 0 <= size <= MAX_PAYLOAD_BYTES:
        raise ProtocolError("FILE_REF", f"Payload {ref.get('path')!r} has no valid size.")
    digest = ref.get("sha256")
    if not isinstance(digest, str) or not _SHA256.match(digest):
        raise ProtocolError("FILE_REF", f"Payload {ref.get('path')!r} has no SHA-256 digest.")
    return ref


def sha256_file(path: Path, *, limit: int = MAX_PAYLOAD_BYTES) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            block = handle.read(1 << 20)
            if not block:
                break
            size += len(block)
            if size > limit:
                raise ProtocolError("PAYLOAD_TOO_LARGE", f"{path.name} exceeds {limit} bytes.")
            digest.update(block)
    return size, digest.hexdigest()


def file_ref(root: Path, path: Path, **extra: Any) -> dict[str, Any]:
    """Describe `path` (inside `root`) for a message: relative path, size and digest."""

    relative = Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    size, digest = sha256_file(Path(path))
    ref = {"path": validate_relative_path(relative), "size": size, "sha256": digest}
    ref.update(extra)
    return ref


def resolve_payload(root: Path, ref: Mapping[str, Any]) -> Path:
    """Resolve a payload inside `root` and prove its size and digest before anyone reads it."""

    validate_file_ref(dict(ref))
    base = Path(root).resolve(strict=True)
    candidate = base.joinpath(*PurePosixPath(str(ref["path"])).parts)
    if candidate.is_symlink():
        raise ProtocolError("PATH", f"Payload {ref['path']!r} is a link.")
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        raise ProtocolError("PAYLOAD_MISSING", f"Payload {ref['path']!r} does not exist.") from None
    if resolved != base and base not in resolved.parents:
        raise ProtocolError("PATH", f"Payload {ref['path']!r} escapes the link folder.")
    if not resolved.is_file():
        raise ProtocolError("PAYLOAD_MISSING", f"Payload {ref['path']!r} is not a file.")
    size, digest = sha256_file(resolved)
    if size != ref["size"]:
        raise ProtocolError("PAYLOAD_SIZE", f"Payload {ref['path']!r} is {size} bytes; the message said {ref['size']}.")
    if digest != ref["sha256"]:
        raise ProtocolError("PAYLOAD_DIGEST", f"Payload {ref['path']!r} does not match its SHA-256 digest.")
    return resolved


def finite_numbers(values) -> bool:
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in values)


__all__ = [
    "ADDON_VERSION", "BLENDER_TO_CDMW_TYPES", "BROWSE_CATEGORIES", "BROWSE_KINDS", "CDMW_TO_BLENDER_TYPES",
    "DIRECTIONS", "EXPORT_MODES", "HEARTBEAT_STALE_SECONDS", "HELLO_TIMEOUT_SECONDS", "LINK_STATES",
    "MAX_MESSAGE_BYTES", "MAX_PAYLOAD_BYTES", "MESSAGE_TYPES", "PROTOCOL_VERSION", "ProtocolError",
    "RETURN_OUTCOMES", "RETURN_ROUTES", "RIG_DISPLAY_MODES", "SCENE_ACTIONS", "SCENE_CAPABILITY", "SYNC_STATES", "TEXTURE_ROLES", "TO_BLENDER",
    "TO_CDMW", "decode_message", "encode_message", "file_ref", "finite_numbers", "is_valid_link_id",
    "make_link_id", "make_message", "resolve_payload", "sha256_file", "validate_file_ref",
    "validate_message", "validate_relative_path",
]
