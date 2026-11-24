"""`live_link_v1`: the declarative mailbox contract between CDMW and Crimson Live Edit.

Live Link is a local file mailbox, nothing more. Crimson Live Edit (an in-game companion
mod, a separate project and download) publishes a read-only ``status.json`` heartbeat when
its INI says ``LiveLink=1``; CDMW publishes a ``cdmw.json`` heartbeat, writes bounded
``inbox/<id>.json`` preview commands and reads ``responses/<id>.json`` and ``handoff/<id>.json``.
No code, address data or binary crosses the boundary: only the JSON documents below and
payload files CDMW stages itself (GLB, DDS, PAC).

Every document is strict UTF-8 JSON with exactly the keys this module names. A byte-order
mark, a duplicated key, ``NaN``/``Infinity``, a lone surrogate, a nesting deeper than
:data:`MAX_DEPTH`, trailing bytes or an unknown key is refused, never ignored, so the
hand-written C++ reader in Crimson Live Edit (``src/asi/live_link/live_link_protocol.hpp``)
reaches the same verdict. ``schemas/live_link_v1.json`` publishes the same contract as
JSON Schema; the tuples below are the runtime authority and a test keeps the two equal.
``tests/fixtures/live_link_v1/cases.json`` holds the shared verdict cases; Crimson Live
Edit carries a byte-identical copy and runs it through its own reader.

Checks run in a fixed order so both readers name the same first failure: size, encoding,
JSON grammar, ``format``/``kind``, the closed key set and field types, then the session
fences (token, session epoch), the operation, the deadline, the build and the arguments.
"""

from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import dataclass
from typing import Any, Mapping

FORMAT = "live_link_v1"
PROTOCOL = 1
KINDS = ("status", "client", "command", "response", "handoff")

#: The Tier-1 preview operations. Each maps onto one of Live Edit's ordinary editor
#: admission routes; nothing else (and none of the private acceptance driver's operations)
#: is reachable over Live Link.
OPS = ("import", "original", "material", "placement", "draw", "stow", "speed_live", "effect_apply", "clear", "test_field")
#: The verdicts a reader returns. ``ok`` is the only acceptance.
CODES = (
    "ok", "oversize", "malformed", "wrong_format", "unknown_kind", "missing_field", "unknown_field", "invalid_field",
    "token_mismatch", "session_mismatch", "stale", "unknown_op", "expired", "build_mismatch", "path_refused",
)
#: What Live Edit answers in ``responses/<id>.json``. Every response is final: a command
#: whose answer is lost or late is never replayed by either side.
RESPONSE_CODES = (
    "ok", "refused", "busy", "paused", "lease_held", "not_ready", "fatal", "expired", "token_mismatch",
    "session_mismatch", "unknown_op", "build_mismatch", "path_refused", "invalid", "failed",
)
TWEAK_KINDS = ("placement", "material", "transparency", "effect", "speed", "carry")
HANDOFF_TARGETS = ("auto", "browse", "mesh", "texture", "refit", "placement", "new_item")
IMPORT_KINDS = ("model", "mod")

MAX_BYTES = {"status": 262_144, "client": 4_096, "command": 65_536, "response": 16_384, "handoff": 65_536}
MAX_DEPTH = 20
MAX_VALUES = 250_000
MAX_ARRAY = 60_000
MAX_TEXT = 512
MAX_GAME_PATH = 260
#: The game opens staged preview files itself, and its paths stop at 150 characters of
#: plain ASCII (Live Edit's ``local_paths::engine_path_limit``).
MAX_RESOURCE_PATH = 150
RESOURCE_PATH_REFUSED = frozenset('&<>"\'')
MAX_EQUIPPED = 64
MAX_TWEAK_KEYS = 32
MAX_TWEAK_ARRAY = 16
MAX_SPEED_FACTORS = 512
MAX_MAGNITUDE = 1_000_000.0
MAX_SAFE_INTEGER = 9_007_199_254_740_991
#: Live Edit writes its heartbeat about every 250 ms; older than this, it is not running.
HEARTBEAT_MS = 250
STALE_AFTER_MS = 3_000
FUTURE_TOLERANCE_MS = 2_000
#: A handoff from "Open in CDMW" that waited longer than this is not acted on.
HANDOFF_MAX_AGE_MS = 120_000
#: How far ahead of Live Edit's tick a command deadline may lie.
COMMAND_DEADLINE_MS = 5_000
MAX_DEADLINE_AHEAD_MS = 60_000

STATUS_KEYS = ("format", "kind", "protocol", "token", "session_epoch", "pid", "tick", "written_unix_ms", "heartbeat_ms",
               "build", "state", "character", "equipped", "focused", "tweaks", "ops")
BUILD_KEYS = ("exe", "exe_size", "paver", "mod_version", "mod_build")
STATE_KEYS = ("ready", "paused", "busy", "lease_held", "fatal", "reason")
ITEM_KEYS = ("slot", "item_key", "name", "archive_path", "source_hash")
CLIENT_KEYS = ("format", "kind", "pid", "written_unix_ms", "app", "app_version", "accepts_handoff")
COMMAND_KEYS = ("format", "kind", "id", "token", "session_epoch", "op", "deadline_tick", "source_hash", "build", "args")
COMMAND_BUILD_KEYS = ("paver", "exe_size")
RESPONSE_KEYS = ("format", "kind", "id", "token", "tick", "accepted", "code", "reason", "automatic_replay")
HANDOFF_KEYS = ("format", "kind", "id", "token", "session_epoch", "written_unix_ms", "item", "tweaks", "target")

#: Arguments per operation: name -> (type, required). Types: ``text``, ``game_path``,
#: ``resource_path``, ``bool``, ``number``, ``positive``, ``int:<lo>:<hi>``, ``vec3``,
#: ``factors``, ``enum:<a>|<b>``.
ARGS: dict[str, dict[str, tuple[str, bool]]] = {
    "import": {"path": ("resource_path", True), "kind": ("enum:model|mod", True)},
    "original": {"instance": ("text", True)},
    "material": {
        "part": ("int:0:63", False), "enabled": ("bool", False), "emissive_enabled": ("bool", False),
        "emissive_multiplier": ("number", False), "emissive_color_override": ("bool", False),
        "emissive_tint": ("vec3", False), "smoothness": ("number", False), "metallic": ("number", False),
        "surface_override": ("bool", False), "part_smoothness": ("number", False), "part_metallic": ("number", False),
        "part_emission": ("int:0:2", False), "part_emission_color": ("vec3", False),
        "part_emission_strength": ("number", False), "transparency": ("int:0:15", False),
        "part_coverage": ("number", False), "part_color_reduction": ("number", False),
        "part_surface_detail": ("number", False),
    },
    "placement": {"profile": ("int:0:1", True), "position": ("vec3", False), "degrees": ("vec3", False),
                  "scale": ("positive", False)},
    "draw": {"weapon": ("text", True)},
    "stow": {"weapon": ("text", True)},
    "speed_live": {"path": ("game_path", True), "factors": ("factors", True), "rate_factor": ("positive", True)},
    "effect_apply": {"stem": ("text", True), "layer_id": ("text", True)},
    "clear": {},
    "test_field": {"back": ("bool", False)},
}
#: Arguments that only make sense for one part; they need ``part``.
MATERIAL_PART_ARGS = frozenset({
    "surface_override", "part_smoothness", "part_metallic", "part_emission", "part_emission_color",
    "part_emission_strength", "transparency", "part_coverage", "part_color_reduction", "part_surface_detail",
})

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HASH = re.compile(r"^[0-9a-f]{16,128}$")
_PAVER = re.compile(r"^(?:[0-9a-f]{2}){0,64}$")
_DECIMAL = re.compile(r"^(?:0|[1-9][0-9]{0,19})$")
_ITEM_KEY = re.compile(r"^(?:|0|[1-9][0-9]{0,19})$")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:\\")


class LiveLinkRefused(ValueError):
    """A document failed one check; :attr:`code` names it (one of :data:`CODES`)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Verdict:
    code: str
    message: str = ""
    document: Mapping[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.code == "ok"


@dataclass(frozen=True, slots=True)
class Context:
    """What a reader compares a document against. A missing value skips that check."""

    now_unix_ms: int | None = None
    tick: int | None = None
    token: str | None = None
    session_epoch: str | None = None
    staging_root: str | None = None
    paver: str | None = None
    exe_size: int | None = None
    id: str | None = None

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any] | None) -> "Context":
        values = dict(values or {})
        build = values.pop("build", None) or {}
        return cls(paver=build.get("paver"), exe_size=build.get("exe_size"), **values)


def _refuse(code: str, message: str):
    raise LiveLinkRefused(code, message)


# --- strict JSON ----------------------------------------------------------------------

def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _refuse("malformed", f"Duplicated JSON key {key!r}.")
        result[key] = value
    return result


def _constant(name):
    _refuse("malformed", f"{name} is not JSON.")


def _float(text):
    # As the C++ reader's from_chars: out of range either way is not a number it reads.
    value = float(text)
    mantissa = text.lower().split("e")[0]
    if not math.isfinite(value) or (value == 0.0 and any(digit in mantissa for digit in "123456789")):
        _refuse("malformed", "A number is out of range.")
    return value


def _depth_and_text(value: Any, depth: int = 0, counter: list[int] | None = None) -> None:
    # The C++ reader's bounds: nesting, values read (keys are not counted) and array length.
    counter = [0] if counter is None else counter
    counter[0] += 1
    if depth > MAX_DEPTH or counter[0] > MAX_VALUES:
        _refuse("malformed", "The document nests too deeply or holds too many values.")
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > sys.float_info.max:
        _refuse("malformed", "A number is out of range.")
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            _refuse("malformed", "A string holds a lone surrogate.")
    elif isinstance(value, dict):
        for key, item in value.items():
            try:
                key.encode("utf-8")
            except UnicodeEncodeError:
                _refuse("malformed", "A key holds a lone surrogate.")
            _depth_and_text(item, depth + 1, counter)
    elif isinstance(value, list):
        if len(value) > MAX_ARRAY:
            _refuse("malformed", "An array is too long.")
        for item in value:
            _depth_and_text(item, depth + 1, counter)


def loads_strict(raw: bytes | str, *, limit: int) -> Any:
    """Parse one document the way Live Edit's reader does, or raise :class:`LiveLinkRefused`."""

    data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    if len(data) > limit:
        _refuse("oversize", f"The document is {len(data):,} bytes; at most {limit:,} are read.")
    if data.startswith(b"\xef\xbb\xbf"):
        _refuse("malformed", "The document starts with a byte-order mark.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        _refuse("malformed", "The document is not UTF-8.")
    try:
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_float)
    except LiveLinkRefused:
        raise
    except (ValueError, RecursionError):
        _refuse("malformed", "The document is not valid JSON.")
    _depth_and_text(value)
    return value


def dumps(document: Mapping[str, Any]) -> bytes:
    """Compact, key-sorted UTF-8 JSON, as Live Edit writes it."""

    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


# --- field checks ---------------------------------------------------------------------

def _object(value: Any, keys: tuple[str, ...], where: str, *, required: tuple[str, ...] | None = None) -> dict:
    if not isinstance(value, dict):
        _refuse("invalid_field", f"{where} is not an object.")
    for key in (keys if required is None else required):
        if key not in value:
            _refuse("missing_field", f"{where} has no {key!r}.")
    for key in value:
        if key not in keys:
            _refuse("unknown_field", f"{where} has an unknown field {key!r}.")
    return value


def _is_int(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and value.is_integer()


def _int(value: Any, where: str, low: int = 0, high: int = MAX_SAFE_INTEGER) -> int:
    if not _is_int(value) or not low <= value <= high:
        _refuse("invalid_field", f"{where} is not a whole number from {low} to {high}.")
    return int(value)


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or abs(value) > MAX_MAGNITUDE:
        _refuse("invalid_field", f"{where} is not a number within ±{MAX_MAGNITUDE:g}.")
    return float(value)


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        _refuse("invalid_field", f"{where} is not true or false.")
    return value


def _text(value: Any, where: str, *, limit: int = MAX_TEXT, empty: bool = True) -> str:
    if not isinstance(value, str) or len(value.encode("utf-8")) > limit or (not empty and not value):
        _refuse("invalid_field", f"{where} is not text of at most {limit} bytes.")
    if any(ord(character) < 32 for character in value):
        _refuse("invalid_field", f"{where} holds a control character.")
    return value


def _pattern(value: Any, pattern: re.Pattern, where: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        _refuse("invalid_field", f"{where} is not in the expected form.")
    return value


def is_game_path(value: str) -> bool:
    """A game-relative archive path: forward slashes, no drive, no ``..``."""

    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_GAME_PATH:
        return False
    if not value:
        return True
    if "\\" in value or ":" in value or value.startswith("/") or any(ord(c) < 32 for c in value):
        return False
    return ".." not in value.split("/")


def _game_path(value: Any, where: str) -> str:
    if not isinstance(value, str) or not is_game_path(value):
        _refuse("invalid_field", f"{where} is not a game path.")
    return value


def resource_path_problem(value: str, staging_root: str | None) -> str:
    """Why a staged payload path cannot be handed to the game, or "" when it can."""

    if not isinstance(value, str) or not _DRIVE_PATH.match(value.replace("/", "\\")):
        return "The staged file is not an absolute path on a drive."
    if len(value) > MAX_RESOURCE_PATH:
        return f"The staged file's path is {len(value)} characters; the game opens at most {MAX_RESOURCE_PATH}."
    if any(not 32 <= ord(c) < 127 or c in RESOURCE_PATH_REFUSED for c in value):
        return "The staged file's path is not plain ASCII without & < > \" or '."
    normal = value.replace("/", "\\")
    if ".." in normal.split("\\"):
        return "The staged file's path climbs out with '..'."
    if staging_root is not None:
        root = staging_root.replace("/", "\\").rstrip("\\").casefold() + "\\"
        if not normal.casefold().startswith(root):
            return "The staged file is not inside the Live Link staging folder."
    return ""


def _item(value: Any, where: str) -> dict:
    item = _object(value, ITEM_KEYS, where)
    _text(item["slot"], f"{where}.slot", limit=64)
    _pattern(item["item_key"], _ITEM_KEY, f"{where}.item_key")
    _text(item["name"], f"{where}.name")
    _game_path(item["archive_path"], f"{where}.archive_path")
    if item["source_hash"] != "":
        _pattern(item["source_hash"], _HASH, f"{where}.source_hash")
    return item


def _factor_map(value: dict, where: str, *, positive: bool) -> None:
    """Move speeds as Live Edit's speed helper takes them: animation clip game path -> factor."""

    if not 1 <= len(value) <= MAX_SPEED_FACTORS:
        _refuse("invalid_field", f"{where} is not 1 to {MAX_SPEED_FACTORS} clip factors.")
    for clip, factor in value.items():
        if not clip or not is_game_path(clip):
            _refuse("invalid_field", f"{where} names a clip that is not a game path.")
        number = _number(factor, f"{where}[{clip}]")
        if positive and not 0 < number <= 10:
            _refuse("invalid_field", f"{where} holds a factor outside 0 to 10.")


def _tweaks(value: Any, where: str) -> dict:
    tweaks = _object(value, TWEAK_KINDS, where, required=())
    for kind, entry in tweaks.items():
        if entry is None:
            continue
        if not isinstance(entry, dict) or len(entry) > MAX_TWEAK_KEYS:
            _refuse("invalid_field", f"{where}.{kind} is not an object of at most {MAX_TWEAK_KEYS} values.")
        for name, item in entry.items():
            _text(name, f"{where}.{kind} key", limit=64, empty=False)
            label = f"{where}.{kind}.{name}"
            if item is None or isinstance(item, bool):
                continue
            if isinstance(item, str):
                _text(item, label)
            elif isinstance(item, (int, float)):
                _number(item, label)
            elif isinstance(item, list) and len(item) <= MAX_TWEAK_ARRAY:
                for number in item:
                    _number(number, label)
            elif isinstance(item, dict) and kind == "speed" and name == "factors":
                # The one nested value: the applied move speeds, clip -> factor.
                _factor_map(item, label, positive=False)
            else:
                _refuse("invalid_field", f"{label} is not a plain value.")
    return tweaks


def _fresh(written: int, context: Context, max_age: int) -> None:
    if context.now_unix_ms is None:
        return
    age = context.now_unix_ms - written
    if age > max_age:
        _refuse("stale", f"The document is {age / 1000:.1f} s old.")
    if -age > FUTURE_TOLERANCE_MS:
        _refuse("stale", "The document is dated in the future.")


def _envelope(document: Any, kind: str, keys: tuple[str, ...]) -> dict:
    if not isinstance(document, dict):
        _refuse("malformed", "The document is not a JSON object.")
    if document.get("format") != FORMAT:
        _refuse("wrong_format", f"The document is not {FORMAT}.")
    if document.get("kind") not in KINDS:
        _refuse("unknown_kind", "The document's kind is unknown.")
    if document.get("kind") != kind:
        _refuse("unknown_kind", f"Expected a {kind} document.")
    return _object(document, keys, kind)


def _check_status(document: Any, context: Context) -> dict:
    status = _envelope(document, "status", STATUS_KEYS)
    if not _is_int(status["protocol"]) or status["protocol"] != PROTOCOL:
        _refuse("wrong_format", f"Live Edit speaks Live Link protocol {status['protocol']!r}; CDMW speaks {PROTOCOL}.")
    _pattern(status["token"], _HEX32, "status.token")
    _pattern(status["session_epoch"], _DECIMAL, "status.session_epoch")
    _int(status["pid"], "status.pid", 1, 0xFFFFFFFF)
    _int(status["tick"], "status.tick")
    _int(status["written_unix_ms"], "status.written_unix_ms")
    _int(status["heartbeat_ms"], "status.heartbeat_ms", 50, 5_000)
    build = _object(status["build"], BUILD_KEYS, "status.build")
    _text(build["exe"], "status.build.exe", limit=64)
    _int(build["exe_size"], "status.build.exe_size", 0)
    _pattern(build["paver"], _PAVER, "status.build.paver")
    _text(build["mod_version"], "status.build.mod_version", limit=64)
    _text(build["mod_build"], "status.build.mod_build", limit=128)
    state = _object(status["state"], STATE_KEYS, "status.state")
    for key in STATE_KEYS[:-1]:
        _bool(state[key], f"status.state.{key}")
    _text(state["reason"], "status.state.reason")
    _text(status["character"], "status.character", limit=128)
    equipped = status["equipped"]
    if not isinstance(equipped, list) or len(equipped) > MAX_EQUIPPED:
        _refuse("invalid_field", f"status.equipped is not a list of at most {MAX_EQUIPPED} items.")
    for index, item in enumerate(equipped):
        _item(item, f"status.equipped[{index}]")
    if status["focused"] is not None:
        _item(status["focused"], "status.focused")
    _tweaks(status["tweaks"], "status.tweaks")
    ops = status["ops"]
    if not isinstance(ops, list) or len(set(map(str, ops))) != len(ops) or any(op not in OPS for op in ops):
        _refuse("invalid_field", "status.ops is not a list of distinct Live Link operations.")
    _fresh(status["written_unix_ms"], context, STALE_AFTER_MS)
    if context.paver is not None and (build["paver"] != context.paver or build["exe_size"] != context.exe_size):
        _refuse("build_mismatch", "Live Edit runs another game build than the one in CDMW's game folder.")
    return status


def _check_client(document: Any, context: Context) -> dict:
    client = _envelope(document, "client", CLIENT_KEYS)
    _int(client["pid"], "client.pid", 1, 0xFFFFFFFF)
    _int(client["written_unix_ms"], "client.written_unix_ms")
    if client["app"] != "CDMW":
        _refuse("invalid_field", "client.app is not CDMW.")
    _text(client["app_version"], "client.app_version", limit=64)
    _bool(client["accepts_handoff"], "client.accepts_handoff")
    _fresh(client["written_unix_ms"], context, STALE_AFTER_MS)
    return client


def _check_args(op: str, args: Any, context: Context) -> dict:
    spec = ARGS[op]
    args = _object(args, tuple(spec), "command.args", required=tuple(name for name, (_, need) in spec.items() if need))
    # In the contract's order, not the document's, so both readers name the same first failure.
    for name, (kind, _) in spec.items():
        if name not in args:
            continue
        value = args[name]
        where = f"command.args.{name}"
        if kind == "text":
            _text(value, where, limit=128, empty=False)
        elif kind == "game_path":
            if not value:
                _refuse("invalid_field", f"{where} is empty.")
            _game_path(value, where)
        elif kind == "resource_path":
            if not isinstance(value, str):
                _refuse("invalid_field", f"{where} is not text.")
            problem = resource_path_problem(value, context.staging_root)
            if problem:
                _refuse("path_refused", problem)
        elif kind == "bool":
            _bool(value, where)
        elif kind == "number":
            _number(value, where)
        elif kind == "positive":
            if _number(value, where) <= 0 or value > 100:
                _refuse("invalid_field", f"{where} is not above 0 and at most 100.")
        elif kind.startswith("int:"):
            _, low, high = kind.split(":")
            _int(value, where, int(low), int(high))
        elif kind == "vec3":
            if not isinstance(value, list) or len(value) != 3:
                _refuse("invalid_field", f"{where} is not three numbers.")
            for number in value:
                _number(number, where)
        elif kind == "factors":
            if not isinstance(value, dict):
                _refuse("invalid_field", f"{where} is not an object of clip path to factor.")
            _factor_map(value, where, positive=True)
        elif kind.startswith("enum:"):
            if value not in kind[5:].split("|"):
                _refuse("invalid_field", f"{where} is not one of {kind[5:].replace('|', ', ')}.")
    if op == "material":
        if not args:
            _refuse("invalid_field", "A material command changes nothing.")
        if "part" not in args and MATERIAL_PART_ARGS.intersection(args):
            _refuse("invalid_field", "A part setting needs command.args.part.")
    return args


def _check_command(document: Any, context: Context) -> dict:
    command = _envelope(document, "command", COMMAND_KEYS)
    _pattern(command["id"], _HEX32, "command.id")
    _pattern(command["token"], _HEX32, "command.token")
    _pattern(command["session_epoch"], _DECIMAL, "command.session_epoch")
    _text(command["op"], "command.op", limit=64, empty=False)
    _int(command["deadline_tick"], "command.deadline_tick")
    if command["source_hash"] != "":
        _pattern(command["source_hash"], _HASH, "command.source_hash")
    build = _object(command["build"], COMMAND_BUILD_KEYS, "command.build")
    _pattern(build["paver"], _PAVER, "command.build.paver")
    _int(build["exe_size"], "command.build.exe_size", 0)
    if not isinstance(command["args"], dict):
        _refuse("invalid_field", "command.args is not an object.")
    if context.token is not None and command["token"] != context.token:
        _refuse("token_mismatch", "The command names another Live Edit session's token.")
    if context.session_epoch is not None and command["session_epoch"] != context.session_epoch:
        _refuse("session_mismatch", "The command was written for an earlier game session.")
    if command["op"] not in OPS:
        _refuse("unknown_op", f"{command['op']!r} is not a Live Link operation.")
    if context.tick is not None:
        if context.tick > command["deadline_tick"]:
            _refuse("expired", "The command arrived after its deadline.")
        if command["deadline_tick"] - context.tick > MAX_DEADLINE_AHEAD_MS:
            _refuse("invalid_field", "The command's deadline is too far ahead.")
    if context.paver is not None and (build["paver"] != context.paver or build["exe_size"] != context.exe_size):
        _refuse("build_mismatch", "The command was prepared for another game build.")
    _check_args(command["op"], command["args"], context)
    return command


def _check_response(document: Any, context: Context) -> dict:
    response = _envelope(document, "response", RESPONSE_KEYS)
    _pattern(response["id"], _HEX32, "response.id")
    _pattern(response["token"], _HEX32, "response.token")
    _int(response["tick"], "response.tick")
    _bool(response["accepted"], "response.accepted")
    if response["code"] not in RESPONSE_CODES:
        _refuse("invalid_field", "response.code is unknown.")
    if response["accepted"] != (response["code"] == "ok"):
        _refuse("invalid_field", "response.accepted disagrees with response.code.")
    _text(response["reason"], "response.reason", limit=2048)
    if response["automatic_replay"] is not False:
        _refuse("invalid_field", "Live Link never replays a command.")
    if context.token is not None and response["token"] != context.token:
        _refuse("token_mismatch", "The response names another Live Edit session's token.")
    if context.id is not None and response["id"] != context.id:
        _refuse("invalid_field", "The response answers another command.")
    return response


def _check_handoff(document: Any, context: Context) -> dict:
    handoff = _envelope(document, "handoff", HANDOFF_KEYS)
    _pattern(handoff["id"], _HEX32, "handoff.id")
    _pattern(handoff["token"], _HEX32, "handoff.token")
    _pattern(handoff["session_epoch"], _DECIMAL, "handoff.session_epoch")
    _int(handoff["written_unix_ms"], "handoff.written_unix_ms")
    _item(handoff["item"], "handoff.item")
    _tweaks(handoff["tweaks"], "handoff.tweaks")
    if handoff["target"] not in HANDOFF_TARGETS:
        _refuse("invalid_field", "handoff.target is unknown.")
    if context.token is not None and handoff["token"] != context.token:
        _refuse("token_mismatch", "The handoff names another Live Edit session's token.")
    if context.session_epoch is not None and handoff["session_epoch"] != context.session_epoch:
        _refuse("session_mismatch", "The handoff was written in an earlier game session.")
    _fresh(handoff["written_unix_ms"], context, HANDOFF_MAX_AGE_MS)
    return handoff


_CHECKS = {"status": _check_status, "client": _check_client, "command": _check_command,
           "response": _check_response, "handoff": _check_handoff}


def validate(kind: str, raw: bytes | str, context: Context | Mapping[str, Any] | None = None) -> Verdict:
    """Read one Live Link document of ``kind``; never raises for a refused document."""

    if kind not in _CHECKS:
        return Verdict("unknown_kind", f"{kind!r} is not a Live Link document kind.")
    if not isinstance(context, Context):
        context = Context.from_mapping(context)
    try:
        document = loads_strict(raw, limit=MAX_BYTES[kind])
        return Verdict("ok", "", _CHECKS[kind](document, context))
    except LiveLinkRefused as refusal:
        return Verdict(refusal.code, str(refusal))


def check(kind: str, document: Mapping[str, Any], context: Context | Mapping[str, Any] | None = None) -> Verdict:
    """Validate a document CDMW built itself, through the same bytes Live Edit will read."""

    try:
        raw = dumps(document)
    except (TypeError, ValueError) as exc:
        return Verdict("malformed", str(exc))
    return validate(kind, raw, context)


__all__ = [
    "ARGS", "CODES", "COMMAND_DEADLINE_MS", "Context", "FORMAT", "HANDOFF_MAX_AGE_MS", "HANDOFF_TARGETS", "HEARTBEAT_MS",
    "IMPORT_KINDS", "KINDS", "LiveLinkRefused", "MAX_BYTES", "MAX_RESOURCE_PATH", "OPS", "PROTOCOL", "RESPONSE_CODES",
    "STALE_AFTER_MS", "TWEAK_KINDS", "Verdict", "check", "dumps", "is_game_path", "loads_strict",
    "resource_path_problem", "validate",
]
