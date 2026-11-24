"""`cdmw_live_link_promotion_v1`: Live Edit's live edits of one item, kept as a CDMW record.

"Promote Live Edits to CDMW Draft / Mod" turns what Crimson Live Edit reports for the
focused item (placement, material, transparency, carry, effect, move speed: the ``tweaks``
of its status or of an "Open in CDMW" handoff) into this record. It is declarative data with
closed keys and finite numbers; nothing in it is code or a game file. A CDMW draft keeps it,
Create New Item starts from its item, and :func:`preview_commands` sends the parts Live
Edit's ordinary admission takes back to the game. Live Edit's own standalone export is not
involved and stays as it is.

Live Edit reports the applied effect's source ``stem`` and the applied move speeds (the
action chart ``path``, its ``chart``, ``rate_factor`` and the clip -> factor ``factors``), so
both are re-sent too. Carry destinations are kept for the studios that set sockets
(:mod:`cdmw.ui.live_link.studio_apply`), not re-sent: Live Edit sets them on its Carry page.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Mapping

from cdmw.domain.live_link import protocol as P

FORMAT = "cdmw_live_link_promotion_v1"
MAX_BYTES = 64 * 1024
MAX_PARTS = 64

SECTIONS: dict[str, dict[str, str]] = {
    "placement": {"profile": "int:0:1", "position": "vec3", "degrees": "vec3", "scale": "positive", "editing": "bool"},
    "material": {"enabled": "bool", "smoothness": "number", "metallic": "number", "emissive_enabled": "bool",
                 "emissive_multiplier": "number", "emissive_color_override": "bool", "emissive_tint": "vec3"},
    "transparency": {"modes": "modes"},
    "carry": {"draw_destination": "int:0:255", "stow_destination": "int:0:255"},
    "effect": {"enabled": "bool", "id": "text", "reference": "text", "stem": "text", "position": "vec3", "degrees": "vec3",
               "scale": "positive"},
    "speed": {"path": "game_path", "chart": "text", "rate_factor": "positive", "factors": "factors"},
}
ITEM_KEYS = P.ITEM_KEYS
BUILD_KEYS = ("exe", "exe_size", "paver", "mod_version")
TOP_KEYS = ("format", "item", "build", "captured_unix_ms", "source", *SECTIONS)


class PromotionError(ValueError):
    pass


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
        and abs(value) <= P.MAX_MAGNITUDE


def _clean_value(kind: str, value: Any, where: str) -> Any:
    if kind == "bool":
        if not isinstance(value, bool):
            raise PromotionError(f"{where} is not true or false.")
        return value
    if kind == "number":
        if not _finite(value):
            raise PromotionError(f"{where} is not a finite number.")
        return float(value)
    if kind == "positive":
        if not _finite(value) or not 0 < value <= 100:
            raise PromotionError(f"{where} is not above 0 and at most 100.")
        return float(value)
    if kind.startswith("int:"):
        _, low, high = kind.split(":")
        if not _finite(value) or float(value) != int(value) or not int(low) <= int(value) <= int(high):
            raise PromotionError(f"{where} is not a whole number from {low} to {high}.")
        return int(value)
    if kind == "vec3":
        if not isinstance(value, (list, tuple)) or len(value) != 3 or not all(_finite(item) for item in value):
            raise PromotionError(f"{where} is not three finite numbers.")
        return [float(item) for item in value]
    if kind == "modes":
        if not isinstance(value, (list, tuple)) or len(value) > MAX_PARTS or not all(
                _finite(item) and float(item) == int(item) and 0 <= int(item) <= 15 for item in value):
            raise PromotionError(f"{where} is not a list of transparency modes.")
        return [int(item) for item in value]
    if kind == "text":
        if not isinstance(value, str) or len(value.encode("utf-8")) > P.MAX_TEXT or any(ord(c) < 32 for c in value):
            raise PromotionError(f"{where} is not plain text.")
        return value
    if kind == "game_path":
        if not isinstance(value, str) or not value or not P.is_game_path(value):
            raise PromotionError(f"{where} is not a game path.")
        return value
    if kind == "factors":
        if not isinstance(value, Mapping) or not 1 <= len(value) <= P.MAX_SPEED_FACTORS:
            raise PromotionError(f"{where} is not 1 to {P.MAX_SPEED_FACTORS} clip factors.")
        cleaned = {}
        for clip, factor in value.items():
            if not isinstance(clip, str) or not clip or not P.is_game_path(clip):
                raise PromotionError(f"{where} names a clip that is not a game path.")
            if not _finite(factor) or not 0 < factor <= 10:
                raise PromotionError(f"{where}[{clip}] is not a factor above 0 and at most 10.")
            cleaned[clip] = float(factor)
        return dict(sorted(cleaned.items()))
    raise PromotionError(f"{where} has an unknown kind.")


def _clean_section(name: str, values: Any, *, strict: bool) -> dict[str, Any] | None:
    if values is None:
        return None
    if not isinstance(values, Mapping):
        raise PromotionError(f"{name} is not an object.")
    spec = SECTIONS[name]
    cleaned: dict[str, Any] = {}
    for key, value in values.items():
        if key not in spec:
            if strict:
                raise PromotionError(f"{name} has an unknown field {key!r}.")
            continue  # A newer Live Edit may report more; only what CDMW knows is kept.
        cleaned[key] = _clean_value(spec[key], value, f"{name}.{key}")
    return cleaned or None


@dataclass(frozen=True, slots=True)
class PromotionRecord:
    item: Mapping[str, str]
    build: Mapping[str, Any] = field(default_factory=dict)
    captured_unix_ms: int = 0
    source: str = "status"
    sections: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def label(self) -> str:
        name = self.item.get("name") or (f"Item {self.item.get('item_key')}" if self.item.get("item_key") else "Item")
        return f"{name} ({self.item.get('slot')})" if self.item.get("slot") else name

    def to_document(self) -> dict[str, Any]:
        document: dict[str, Any] = {"format": FORMAT, "item": dict(self.item), "build": dict(self.build),
                                    "captured_unix_ms": int(self.captured_unix_ms), "source": self.source}
        for name in SECTIONS:
            document[name] = dict(self.sections[name]) if name in self.sections else None
        return document

    def dumps(self) -> str:
        return json.dumps(self.to_document(), indent=2, sort_keys=True, allow_nan=False) + "\n"

    def summary_lines(self) -> tuple[str, ...]:
        lines = []
        placement = self.sections.get("placement")
        if placement:
            lines.append(f"Placement: position {placement.get('position')}, rotation {placement.get('degrees')}, "
                         f"scale {placement.get('scale')}")
        material = self.sections.get("material")
        if material:
            lines.append(f"Material: smoothness {material.get('smoothness')}, metallic {material.get('metallic')}")
        modes = (self.sections.get("transparency") or {}).get("modes") or []
        if any(modes):
            lines.append("Transparency: " + ", ".join(f"part {index + 1} mode {mode}" for index, mode in enumerate(modes) if mode))
        carry = self.sections.get("carry")
        if carry:
            lines.append(f"Carry: draw {carry.get('draw_destination')}, stow {carry.get('stow_destination')}")
        effect = self.sections.get("effect")
        if effect:
            lines.append(f"Effect: {effect.get('reference') or effect.get('id') or 'on'}")
        speed = self.sections.get("speed")
        if speed:
            lines.append(f"Move speed: {speed.get('path')} x{speed.get('rate_factor')}")
        return tuple(lines)


def _clean_item(item: Any) -> dict[str, str]:
    if not isinstance(item, Mapping):
        raise PromotionError("The item is not an object.")
    verdict = P.check("handoff", {"format": P.FORMAT, "kind": "handoff", "id": "0" * 32, "token": "0" * 32,
                                  "session_epoch": "0", "written_unix_ms": 0, "item": {key: item.get(key, "") for key in ITEM_KEYS},
                                  "tweaks": {}, "target": "auto"})
    if not verdict.ok:
        raise PromotionError(f"The item is not one Live Edit reports: {verdict.message}")
    return {key: str(item.get(key, "")) for key in ITEM_KEYS}


def _clean_build(build: Any) -> dict[str, Any]:
    build = dict(build or {}) if isinstance(build, Mapping) else {}
    return {"exe": str(build.get("exe", ""))[:64], "exe_size": int(build.get("exe_size", 0) or 0),
            "paver": str(build.get("paver", ""))[:128], "mod_version": str(build.get("mod_version", ""))[:64]}


def from_live(item: Mapping[str, Any], tweaks: Mapping[str, Any] | None, *, build: Mapping[str, Any] | None = None,
              captured_unix_ms: int = 0, source: str = "status") -> PromotionRecord:
    """A record from Live Edit's item and tweaks (a status or a handoff). Unknown keys are dropped."""

    sections = {}
    for name in SECTIONS:
        cleaned = _clean_section(name, (tweaks or {}).get(name), strict=False)
        if cleaned:
            sections[name] = cleaned
    if not sections:
        raise PromotionError("Live Edit reports no live edits for this item.")
    return PromotionRecord(_clean_item(item), _clean_build(build), int(captured_unix_ms), str(source)[:32], sections)


def parse_document(raw: bytes | str) -> PromotionRecord:
    """Read a stored record strictly (as written by :meth:`PromotionRecord.dumps`)."""

    data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    if len(data) > MAX_BYTES:
        raise PromotionError("The record is unexpectedly large.")
    try:
        document = P.loads_strict(data, limit=MAX_BYTES)
    except P.LiveLinkRefused as exc:
        raise PromotionError(str(exc)) from None
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise PromotionError(f"The file is not {FORMAT}.")
    unknown = set(document) - set(TOP_KEYS)
    if unknown:
        raise PromotionError(f"The record has unknown fields: {', '.join(sorted(unknown))}.")
    sections = {}
    for name in SECTIONS:
        cleaned = _clean_section(name, document.get(name), strict=True)
        if cleaned:
            sections[name] = cleaned
    build = document.get("build") or {}
    if not isinstance(build, Mapping) or set(build) - set(BUILD_KEYS):
        raise PromotionError("The record's build is not one CDMW wrote.")
    return PromotionRecord(_clean_item(document.get("item")), _clean_build(build),
                           int(document.get("captured_unix_ms", 0) or 0), str(document.get("source", ""))[:32], sections)


def preview_commands(record: PromotionRecord) -> tuple[tuple[tuple[str, dict[str, Any]], ...], tuple[str, ...]]:
    """The Live Link commands (op, args) that put the record back on the item, and what is kept only."""

    commands: list[tuple[str, dict[str, Any]]] = []
    kept_only: list[str] = []
    placement = record.sections.get("placement")
    if placement and any(key in placement for key in ("position", "degrees", "scale")):
        commands.append(("placement", {"profile": int(placement.get("profile", 1)),
                                       **{key: placement[key] for key in ("position", "degrees", "scale") if key in placement}}))
    material = record.sections.get("material")
    if material:
        commands.append(("material", dict(material)))
    for index, mode in enumerate((record.sections.get("transparency") or {}).get("modes") or ()):
        if mode:
            commands.append(("material", {"part": index, "transparency": int(mode)}))
    if record.sections.get("carry"):
        kept_only.append("carry destinations (Placement & Animations sets them; Live Edit's Carry page in the game)")
    effect = record.sections.get("effect")
    if effect and effect.get("stem"):
        commands.append(("effect_apply", {"stem": effect["stem"], "layer_id": _layer_id(effect)}))
    elif effect:
        kept_only.append("effect (this record has no source stem; an older Live Edit did not report it)")
    speed = record.sections.get("speed")
    if speed and speed.get("factors") and speed.get("path"):
        commands.append(("speed_live", {"path": speed["path"], "factors": dict(speed["factors"]),
                                        "rate_factor": float(speed.get("rate_factor", 1.0))}))
    elif speed:
        kept_only.append("move speed (this record has no clip factors; an older Live Edit did not report them)")
    return tuple(commands), tuple(kept_only)


def _layer_id(effect: Mapping[str, Any]) -> str:
    """Live Edit's effect layer id: the record's when it is one, else one derived from the stem."""

    import hashlib
    import re

    layer = str(effect.get("id", ""))
    if re.fullmatch(r"[0-9a-f]{32}", layer):
        return layer
    return hashlib.sha256(f"cdmw-live-link:{effect.get('stem', '')}".encode("utf-8")).hexdigest()[:32]


#: Live Edit's carry destinations by index (Live Edit's carry_runtime.hpp ``names``): 0 keeps the
#: game's own socket; 1-2 are the hands (draw side), 3-12 the body (stow side). The names are
#: the sockets CDMW's Placement & Animations uses (tools/placement_studio/carry.py).
CARRY_DESTINATIONS = (
    "", "RHand_Socket", "LHand_Socket", "Pelvis_R_Socket", "Pelvis_L_Socket", "Pelvis_B_Socket", "RThigh_Socket",
    "LThigh_Socket", "Spine2_B_MainWeapon_Socket", "Spine2_B_SubWeapon_Socket", "Spine2_B_RangeWeapon_Socket",
    "Spine2_B_RangeWeapon_Musket_Socket", "Spine2_B_Shield_Socket",
)


def carry_socket(index: Any) -> str:
    """The socket name of a carry destination index, or "" (keep the game's own, or unknown)."""

    try:
        value = int(index)
    except (TypeError, ValueError):
        return ""
    return CARRY_DESTINATIONS[value] if 0 <= value < len(CARRY_DESTINATIONS) else ""


__all__ = ["CARRY_DESTINATIONS", "FORMAT", "PromotionError", "PromotionRecord", "SECTIONS", "carry_socket", "from_live",
           "parse_document", "preview_commands"]
