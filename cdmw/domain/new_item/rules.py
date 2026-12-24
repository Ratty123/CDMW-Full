"""What makes a :class:`NewItemSpec` valid.

Two layers, kept apart because they need different inputs and fail at different
times in the UI:

* :func:`validate_spec` needs nothing but the spec: shapes, ranges, required
  fields, internal consistency. It runs on every keystroke.
* :func:`validate_against_context` also needs a read-only snapshot of the
  archives (:class:`NewItemContext`): what keys, names, stems, stores and
  localisation keys already exist, and what the chosen template looks like. The
  service builds that snapshot once per archive scan, off the UI thread, and this
  module never reads a file itself.

Every refusal is a :class:`ValidationIssue` with a stable `code`, the `field` it
belongs to and a message, because the tab shows them next to the field and tests
assert on the code, not the wording. `severity` is `error` (cannot build),
`warning` (can build, worth knowing) or `info`.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass, field
from functools import lru_cache
from typing import FrozenSet, Iterable, Mapping, Optional, Tuple

from cdmw.domain.new_item.allocation import is_conventional_localization_key
from cdmw.domain.new_item.item_properties import PROPERTY_LIMITS
from cdmw.domain.new_item.spec import (
    EnhancementRows,
    IconSource,
    ItemGroupsChoice,
    MaterialRoute,
    ModelSource,
    NewItemSpec,
    Placement,
    PlacementKind,
)

#: Supported game-item languages (independent of the workbench's UI languages).
LOCALIZATION_LANGUAGES: Tuple[str, ...] = (
    "eng", "kor", "jpn", "tur", "spa-es", "spa-mx", "fre", "ger", "ita", "pol", "por-br", "zho-tw", "zho-cn", "ara",
)
REQUIRED_LANGUAGE = "eng"

#: The socket list the row reader accepts, and the most any shipped item carries (Regglin's boss sword, four).
MAX_SOCKET_ITEMS = 8
MAX_SHIPPED_SOCKET_ITEMS = 4
#: The longest `_addSocketMaterialList` any shipped row carries (162 rows carry five).
MAX_SHIPPED_SOCKET_SLOTS = 5

_INTERNAL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_STEM_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
_LOC_KEY_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
# Shipped stems can hold a dot of their own (`fx_fire_common_b__fire0.5m`).
_EFFECT_RE = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127}\.(level|action|gimmick|system|sequencer)\.effect$")
_U32_MAX = 0xFFFFFFFF
_I32_MIN, _I32_MAX = -0x80000000, 0x7FFFFFFF


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    field: str
    message: str
    severity: str = "error"

    @property
    def is_error(self) -> bool:
        return self.severity == "error"


@dataclass(frozen=True, slots=True)
class TemplateLevelFacts:
    """One enchant level of the template: which stats and buy-price items it carries."""

    level: int
    status_keys: Tuple[int, ...] = ()
    buy_price_items: Tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class TemplateFacts:
    """What the validator needs to know about the chosen template item."""

    key: int
    internal_name: str
    #: EquipTypeInfo name (`OneHandSword`, `Helm`, ...); empty for non-equipment.
    equip_type_name: str = ""
    item_type: Optional[int] = None
    has_description: bool = True
    has_stat_block: bool = True
    #: The template's model family stem, e.g. `cd_phm_01_sword_0109`.
    model_stem: str = ""
    #: The prefab stems that belong to that family (`..._r`, `..._l`, ...), not borrowed ones.
    owned_stems: Tuple[str, ...] = ()
    #: Some owned part is only in a DLC part-prefab table, so a new item gets its own
    #: model family (and a stem) even when the spec keeps the template's look.
    copies_dlc_parts: bool = False
    levels: Tuple[TemplateLevelFacts, ...] = ()
    price_items: Tuple[int, ...] = ()
    max_stack_count: int = 1
    item_group_keys: Tuple[int, ...] = ()
    #: The Abyss Gear items the template embeds by default (its tooltip's perk lines).
    socket_items: Tuple[int, ...] = ()
    use_actions: Tuple[int, ...] = ()


@lru_cache(maxsize=4)
def _collision_index(names, pappt_stems, texts, model_stems=()):
    return (
        frozenset(name.casefold() for name in names),
        tuple(sorted(stem.lower() for stem in pappt_stems)),
        tuple(sorted(text.lower() for text in texts)),
        tuple(sorted(text.lower()[::-1] for text in texts)),
        frozenset(stem.lower() for stem in model_stems),
    )


def _has_prefix(values, prefix):
    index = bisect_left(values, prefix)
    return index < len(values) and values[index].startswith(prefix)


@dataclass(frozen=True, slots=True)
class NewItemContext:
    """A read-only snapshot of the archives, as far as a new item can collide with them."""

    template: TemplateFacts
    item_keys: FrozenSet[int] = frozenset()
    internal_names: FrozenSet[str] = frozenset()
    stringinfo_texts: FrozenSet[str] = frozenset()
    pappt_stems: FrozenSet[str] = frozenset()
    #: Model family stems that already have files under `character/model`.
    model_stems: FrozenSet[str] = frozenset()
    store_names: FrozenSet[str] = frozenset()
    #: store name -> internal names of the items currently in its stock.
    store_stock_names: Mapping[str, FrozenSet[str]] = field(default_factory=dict)
    #: Stores that sell nothing (a contact office, the camp's barber): a new line copies the
    #: terms of one the store already has, so none can be added there.
    stores_without_lines: FrozenSet[str] = frozenset()
    localization_keys: FrozenSet[str] = frozenset()
    status_keys: FrozenSet[int] = frozenset()
    item_group_keys: FrozenSet[int] = frozenset()
    #: Item keys some shipped item embeds as a socket item (the Abyss Gear "perks").
    socket_item_keys: FrozenSet[int] = frozenset()
    #: Stems of the shipped effect binaries (`effect/binary__/releasebin/<stem>.pae`).
    effect_stems: FrozenSet[str] = frozenset()
    #: Capabilities of the current build; the rules refuse what the writers cannot do yet.
    store_insert_supported: bool = False
    stat_shape_edits_supported: bool = False
    _collision_lookup: tuple = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        # Contexts are prepared with the snapshot/selection on a worker. Replacing
        # only the template reuses indexes for the same immutable catalogue.
        object.__setattr__(self, "_collision_lookup", _collision_index(
            self.internal_names, self.pappt_stems, self.stringinfo_texts, self.model_stems))


def has_errors(issues: Iterable[ValidationIssue]) -> bool:
    return any(issue.is_error for issue in issues)


#: Shown where a shop entry is replaced and again in the review; the export refuses it.
SWAP_NOT_FOR_DMM = ("DMM can only add shop entries, so an item that replaces one cannot be sent to DMM or written as a "
                    "DMM mod folder. Choose Add a new shop entry instead.")


def _issue(code: str, field_name: str, message: str, severity: str = "error") -> ValidationIssue:
    return ValidationIssue(code=code, field=field_name, message=message, severity=severity)


# --------------------------------------------------------------------------- offline


def _validate_effect_layers(spec: NewItemSpec) -> Tuple[ValidationIssue, ...]:
    from dataclasses import replace
    base = replace(spec, effect=None, effect_layers=None)
    issues = list(validate_spec(base))
    if len(spec.effect_layers) > 16:
        issues.append(_issue('effect.layers.limit', 'effect_layers', 'An item supports at most 16 effect layers.'))
    for index, layer in enumerate(spec.effect_layers[:16]):
        if type(layer.enabled) is not bool or not isinstance(layer.name, str) or len(layer.name) > 128:
            issues.append(_issue('effect.layer.invalid', f'effect_layers[{index}]', 'Invalid layer name or visibility.'))
        if not layer.enabled:
            continue
        single = replace(base, effect=layer.reference, effect_scale=layer.scale, effect_offset=layer.offset, effect_rotation_degrees=layer.rotation, effect_look=layer.look)
        issues.extend(replace(issue, field=f'effect_layers[{index}].{issue.field}') for issue in validate_spec(single) if issue.code.startswith('effect.'))
    return tuple(issues)


def validate_spec(spec: NewItemSpec) -> Tuple[ValidationIssue, ...]:
    """Shapes, ranges and internal consistency; needs no archive access."""

    if spec.effect_layers is not None:
        return _validate_effect_layers(spec)

    issues: list[ValidationIssue] = []
    from cdmw.domain.new_item.body_visibility import BodyVisibilityChoice
    visibility_choices = [("body_visibility", spec.body_visibility)]
    visibility_choices.extend((f"variants[{i}].body_visibility", value.body_visibility)
                              for i, value in enumerate(spec.variants or ()))
    for field_name, choice in visibility_choices:
        try:
            if not isinstance(choice, BodyVisibilityChoice):
                raise ValueError("Invalid underlying-parts choice.")
            choice.validate()
        except ValueError as exc:
            issues.append(_issue("body_visibility.invalid", field_name, str(exc)))
    from cdmw.domain.mesh.shader_controls import validate_choices
    from cdmw.domain.new_item.surface import validate_surface_settings
    surface_choices = [("surface_settings", spec.surface_settings, spec.model_source is ModelSource.IMPORTED, spec.material_route)]
    surface_choices.extend((f"variants[{i}].surface_settings", value.surface_settings, value.custom_model,
                            value.material_route) for i, value in enumerate(spec.variants or ()))
    for field_name, choices, imported, route in surface_choices:
        try:
            validate_surface_settings(choices)
            if choices and imported and route != MaterialRoute.PLAIN_PBR:
                raise ValueError("Surface edits on imported models require Plain PBR materials.")
        except ValueError as exc:
            issues.append(_issue("surface_settings.invalid", field_name, str(exc)))
    try:
        validate_choices(spec.shader_controls, glow_parts=spec.glow.parts if spec.glow else (),
                         translucent_parts=spec.translucency.parts if spec.translucency else (), equipment=True)
    except ValueError as exc:
        issues.append(_issue("shader_controls.invalid", "shader_controls", str(exc)))
    name = str(spec.internal_name or "")
    if spec.glow is not None:
        from cdmw.domain.mesh.emission import EmissionChoice
        try:
            EmissionChoice(spec.glow.color, spec.glow.intensity, spec.glow.animation, spec.glow.rgb).validate()
            if spec.glow.parts and (spec.glow.animation.active or spec.glow.rgb is not None):
                if spec.model_source is ModelSource.IMPORTED and spec.material_route is not MaterialRoute.PLAIN_PBR:
                    raise ValueError("Animated glow requires Plain PBR materials for imported models.")
                if spec.translucency is not None and set(map(str.casefold, spec.glow.parts)) & set(map(str.casefold, spec.translucency.parts)):
                    raise ValueError("Animated glow cannot share a part with translucency.")
        except ValueError as exc:
            issues.append(_issue("glow.invalid", "glow", str(exc)))
    if spec.translucency is not None:
        try:
            spec.translucency.validate()
            if spec.model_source is ModelSource.IMPORTED and spec.material_route is not MaterialRoute.PLAIN_PBR:
                raise ValueError("Translucency requires Plain PBR materials for imported models.")
        except ValueError as exc:
            issues.append(_issue("translucency.invalid", "translucency", str(exc)))
    if not name:
        issues.append(_issue("internal_name.empty", "internal_name", "Give the item an internal name."))
    elif not _INTERNAL_NAME_RE.match(name):
        issues.append(
            _issue("internal_name.shape", "internal_name", "Internal names are ASCII letters, digits and underscores, starting with a letter, at most 64 characters.")
        )

    if spec.template_key is None or int(spec.template_key) <= 0:
        issues.append(_issue("template.missing", "template_key", "Choose a template item."))

    if spec.item_key is not None and not (0 < int(spec.item_key) <= _U32_MAX):
        issues.append(_issue("item_key.range", "item_key", "Item keys are positive 32-bit integers."))

    if spec.stem is not None and not _STEM_RE.match(str(spec.stem)):
        issues.append(_issue("stem.shape", "stem", "Model stems are lowercase letters, digits and underscores, at most 64 characters, no path separators."))

    for field_name, value in (("name_key", spec.name_key), ("desc_key", spec.desc_key)):
        if value is not None and not _LOC_KEY_RE.match(str(value)):
            issues.append(_issue(f"{field_name}.shape", field_name, "Localisation keys are short ASCII identifiers."))
    if spec.name_key is not None and spec.desc_key is not None and spec.name_key == spec.desc_key:
        issues.append(_issue("desc_key.same_as_name", "desc_key", "The description key must differ from the name key."))
    if spec.item_key is not None and 0 < int(spec.item_key) <= _U32_MAX:
        for field_name, value, is_desc in (("name_key", spec.name_key, False), ("desc_key", spec.desc_key, True)):
            if value is not None and not is_conventional_localization_key(int(spec.item_key), str(value), description=is_desc):
                issues.append(_issue(f"{field_name}.unconventional", field_name, "The game derives this key from the item key; a different key is carried in the row but the name stays blank in game. Leave it unset to allocate the derived one.", "warning"))

    english = str(spec.display_names.get(REQUIRED_LANGUAGE, "") or "").strip()
    if not english:
        issues.append(_issue("names.english_missing", "display_names", "An English display name is required; other languages default to it."))
    for mapping_name, mapping in (("display_names", spec.display_names), ("descriptions", spec.descriptions)):
        for code, text in mapping.items():
            if code not in LOCALIZATION_LANGUAGES:
                issues.append(_issue("names.language_unknown", mapping_name, f"{code!r} is not one of the shipped language tables."))
            elif mapping_name == "display_names" and not str(text or "").strip():
                issues.append(_issue("names.empty", mapping_name, f"The {code} display name is empty; leave the language out to fall back to English.", "warning"))

    seen_stats: set[tuple[int, int]] = set()
    for edit in spec.stat_edits:
        if edit.level < 0:
            issues.append(_issue("stat.level", "stat_edits", f"Enchant level {edit.level} is negative."))
        if not _I32_MIN <= int(edit.value) <= _I32_MAX:
            issues.append(_issue("stat.range", "stat_edits", f"Stat values are signed 32-bit; {edit.value} is not."))
        if (edit.level, edit.status_key) in seen_stats:
            issues.append(_issue("stat.duplicate", "stat_edits", f"Level {edit.level} sets stat {edit.status_key} twice."))
        seen_stats.add((edit.level, edit.status_key))

    seen_buy: set[tuple[int, int]] = set()
    for edit in spec.buy_price_edits:
        if edit.level < 0:
            issues.append(_issue("buy_price.level", "buy_price_edits", f"Enchant level {edit.level} is negative."))
        if not 0 <= int(edit.price) <= _U32_MAX:
            issues.append(_issue("buy_price.range", "buy_price_edits", f"Prices are unsigned 32-bit; {edit.price} is not."))
        if (edit.level, edit.item_key) in seen_buy:
            issues.append(_issue("buy_price.duplicate", "buy_price_edits", f"Level {edit.level} prices item {edit.item_key} twice."))
        seen_buy.add((edit.level, edit.item_key))

    seen_price: set[int] = set()
    for edit in spec.price_edits:
        if not 0 <= int(edit.price) <= _U32_MAX:
            issues.append(_issue("price.range", "price_edits", f"Prices are unsigned 32-bit; {edit.price} is not."))
        if edit.item_key in seen_price:
            issues.append(_issue("price.duplicate", "price_edits", f"Item {edit.item_key} is priced twice."))
        seen_price.add(edit.item_key)

    if spec.max_stack_count is not None and not (1 <= int(spec.max_stack_count) <= _U32_MAX):
        issues.append(_issue("max_stack.range", "max_stack_count", "Max stack count is a positive 32-bit integer."))
    if spec.inventory_settings is not None:
        from cdmw.domain.new_item.item_inventory import encode_inventory_settings
        try:
            encode_inventory_settings(spec.inventory_settings)
            if spec.max_stack_count is not None and spec.inventory_settings.max_stack_count is not None:
                raise ValueError('Stack count cannot be edited through both legacy and inventory settings.')
        except (ValueError, TypeError) as exc:
            issues.append(_issue('item_inventory.invalid', 'inventory_settings', str(exc)))
    if spec.behavior_settings is not None:
        from cdmw.domain.new_item.item_behavior import encode_behavior_settings
        try:
            encode_behavior_settings(spec.behavior_settings)
            if 'drop_defaults' in spec.behavior_settings.fields and (spec.socket_items is not None or spec.socket_slots is not None):
                raise ValueError('Drop defaults and separate socket overrides cannot both own the same field.')
        except (ValueError, TypeError) as exc:
            issues.append(_issue('item_behavior.invalid', 'behavior_settings', str(exc)))
    if spec.definition_settings is not None:
        from cdmw.domain.new_item.item_definition import encode_definition_settings
        try:
            encode_definition_settings(spec.definition_settings)
        except (ValueError, TypeError) as exc:
            issues.append(_issue('item_definition.invalid', 'definition_settings', str(exc)))
    for name, maximum in PROPERTY_LIMITS.items():
        value = getattr(spec, name)
        if value is not None and (type(value) is not int or not 0 <= value <= maximum):
            issues.append(_issue("item_property.range", name, f"{name} must be an integer in 0..{maximum}."))
    if spec.stat_settings is not None:
        from cdmw.domain.new_item.item_stats import encode_stat_settings
        try:
            encode_stat_settings(spec.stat_settings)
        except (ValueError, TypeError) as exc:
            issues.append(_issue('item_stats.invalid', 'stat_settings', str(exc)))
    if spec.item_settings is not None:
        from cdmw.domain.new_item.item_settings import encode_settings
        try:
            encode_settings(spec.item_settings)
            existing = ({('stat', edit.level, edit.status_key) for edit in spec.stat_edits}
                        | {('buy_price', edit.level, edit.item_key) for edit in spec.buy_price_edits}
                        | {('price', None, edit.item_key) for edit in spec.price_edits})
            if any((edit.kind, edit.level, edit.key) in existing for edit in spec.item_settings.quantities):
                raise ValueError('A quantity cannot be edited through both legacy and full-width settings.')
        except (ValueError, TypeError) as exc:
            issues.append(_issue('item_settings.invalid', 'item_settings', str(exc)))

    if spec.effect is not None and not _EFFECT_RE.match(str(spec.effect)):
        issues.append(_issue("effect.shape", "effect", "An effect is named `<stem>.<kind>.effect`, with a shipped level, action, gimmick, system or sequencer reference."))
    if spec.effect is not None:
        try:
            scale = float(spec.effect_scale)
        except (TypeError, ValueError):
            scale = float("nan")
        if not 0.01 <= scale <= 10.0:
            issues.append(_issue("effect.scale", "effect_scale", "The effect scale is a factor between 0.01 and 10."))
        try:
            offset = tuple(float(v) for v in spec.effect_offset)
        except (TypeError, ValueError):
            offset = ()
        if len(offset) != 3 or any(not -5.0 <= v <= 5.0 for v in offset):
            issues.append(_issue("effect.offset", "effect_offset", "The effect position is three metre-scale numbers within 5 of the item's origin."))
        try:
            rotation = tuple(float(v) for v in spec.effect_rotation_degrees)
        except (TypeError, ValueError):
            rotation = ()
        if len(rotation) != 3 or any(not -180.0 <= v <= 180.0 for v in rotation):
            issues.append(_issue("effect.rotation", "effect_rotation_degrees", "The effect rotation is three Euler degrees about the item's axes (x, then y, then z), each within 180."))
        look = spec.effect_look
        from cdmw.domain.new_item.effect_authoring import validate_emitter_edits
        try:
            validate_emitter_edits(look)
        except (TypeError, ValueError) as exc:
            issues.append(_issue("effect.emitters.invalid", "effect_look", str(exc)))
        for name in ("intensity", "size", "rate", "lifetime"):
            try:
                factor = float(getattr(look, name))
            except (TypeError, ValueError):
                factor = float("nan")
            if not 0.05 <= factor <= 20.0:
                issues.append(_issue(f"effect.look.{name}", "effect_look", f"The effect look's {name} is a factor between 0.05 and 20 (1 = as shipped)."))
        if look.color is not None:
            try:
                color = tuple(float(v) for v in look.color)
            except (TypeError, ValueError):
                color = ()
            if len(color) != 3 or any(not 0.0 <= v <= 1.0 for v in color):
                issues.append(_issue("effect.look.color", "effect_look", "The effect look's colour is three components between 0 and 1."))
        if not look.is_default:
            issues.append(_issue("effect.look.unproven", "effect_look", "A look edits the cloned effect's named colours, brightness, particle scale, spawn counts and lifetimes in place; which of them the game honours is unproven until the first in-game look.", "warning"))

    if spec.socket_items is not None:
        if any(not 0 < int(item) <= _U32_MAX for item in spec.socket_items):
            issues.append(_issue("sockets.range", "socket_items", "Socket items are positive 32-bit item keys."))
        if len(spec.socket_items) > MAX_SOCKET_ITEMS:
            issues.append(_issue("sockets.too_many", "socket_items", f"At most {MAX_SOCKET_ITEMS} socket items fit the row."))
        elif len(spec.socket_items) > MAX_SHIPPED_SOCKET_ITEMS:
            issues.append(_issue("sockets.unproven", "socket_items", f"No shipped item carries more than {MAX_SHIPPED_SOCKET_ITEMS} socket items; more is unproven in game.", "warning"))

    from cdmw.domain.new_item.authoring_rules import validate_authoring
    issues.extend(validate_authoring(spec))

    placements = (spec.placement,) if spec.shop_placements is None else spec.shop_placements
    for placement in placements or (Placement(),):
        if placement.kind is PlacementKind.NONE and not (spec.recipes or spec.reward_acquisitions):
            issues.append(_issue("placement.none", "placement", "No shop placement: the item will exist but nothing in the game hands it out.", "warning"))
        elif placement.kind is not PlacementKind.NONE:
            if not str(placement.store_name or "").strip():
                issues.append(_issue("placement.store_missing", "placement", "Choose a store."))
            if placement.kind is PlacementKind.SWAP and not str(placement.old_item_name or "").strip():
                issues.append(_issue("placement.old_item_missing", "placement", "Choose which stock entry the new item replaces."))
            if placement.kind is PlacementKind.SWAP:
                # Every output now reaches the game through DMM, whose operations only add stock lines.
                issues.append(_issue("placement.swap_not_for_dmm", "placement", SWAP_NOT_FOR_DMM, "warning"))
            if placement.price is not None and not 0 <= int(placement.price) <= _U32_MAX:
                issues.append(_issue("placement.price", "placement", "A placement price is a non-negative 32-bit integer."))
            if placement.kind is PlacementKind.INSERT and placement.price is not None:
                issues.append(_issue("placement.price_ignored", "placement", "StoreInfo entries carry no price of their own; the shop prices the item from its buy-price list, so this price is not written.", "warning"))
            if placement.stock_count is not None and not 1 <= int(placement.stock_count) <= _U32_MAX:
                issues.append(_issue("placement.stock_count", "placement", "A stock count is 1 or more (0xFFFFFFFF for unlimited)."))

    # An explicit empty set intentionally clears inherited group memberships.
    if spec.item_groups is ItemGroupsChoice.TEMPLATE and spec.explicit_item_groups:
        issues.append(_issue("item_groups.ignored", "item_groups", "The listed item groups are ignored while the template's groups are selected.", "warning"))

    return tuple(issues)


# --------------------------------------------------------------------------- against the archives


def _stem_family_taken(stem: str, context: NewItemContext) -> Optional[str]:
    lower = stem.lower()
    if lower in context._collision_lookup[4]:
        return "a model family with that stem already exists"
    if _has_prefix(context._collision_lookup[1], lower) and (
        lower in context._collision_lookup[1] or _has_prefix(context._collision_lookup[1], lower + "_")
    ):
        return "the part-prefab table already knows that stem"
    if _has_prefix(context._collision_lookup[2], lower) and (
        lower in context._collision_lookup[2] or _has_prefix(context._collision_lookup[2], lower + "_")
    ):
        return "StringInfo already carries that stem"
    if _has_prefix(context._collision_lookup[3], ("_" + lower)[::-1]):
        return "StringInfo already carries that stem"
    return None


def validate_against_context(spec: NewItemSpec, context: NewItemContext) -> Tuple[ValidationIssue, ...]:
    """Collisions and template fit; needs the archive snapshot. Runs after :func:`validate_spec`."""

    issues: list[ValidationIssue] = []
    template = context.template

    if int(spec.template_key) != int(template.key):
        issues.append(_issue("template.mismatch", "template_key", "The snapshot describes a different template than the spec names."))
        return tuple(issues)
    if context.item_keys and template.key not in context.item_keys:
        issues.append(_issue("template.unknown", "template_key", f"Item {template.key} is not in the table."))
    use_item = not template.equip_type_name and bool(template.use_actions) and spec.item_settings is not None
    if not template.equip_type_name and not use_item:
        issues.append(_issue("template.not_equipment", "template_key", f"{template.internal_name} has no equip type; only equipment can be cloned into a new item."))
    if use_item and spec.needs_own_family:
        issues.append(_issue('item_settings.use_model', 'item_settings',
            'Inventory-use templates keep their source appearance; equipment model and effect authoring require an equipment template.'))
    if not template.has_stat_block and spec.stat_settings is None:
        issues.append(_issue("template.no_stat_block", "template_key", f"{template.internal_name}'s stat block did not decode; stats and prices cannot be edited on this template.", "warning"))

    name = str(spec.internal_name or "")
    if name and (name in context.internal_names or name.casefold() in context._collision_lookup[0]):
        issues.append(_issue("internal_name.taken", "internal_name", f"An item named {name} already exists."))
    if name and name == template.internal_name:
        issues.append(_issue("internal_name.same_as_template", "internal_name", "The clone needs its own internal name."))

    if spec.item_key is not None and int(spec.item_key) in context.item_keys:
        issues.append(_issue("item_key.taken", "item_key", f"Item key {spec.item_key} is already used."))

    if spec.stem is not None:
        stem = str(spec.stem)
        if template.model_stem and stem == template.model_stem:
            issues.append(_issue("stem.same_as_template", "stem", "The new model family needs its own stem."))
        else:
            reason = _stem_family_taken(stem, context)
            if reason:
                issues.append(_issue("stem.taken", "stem", f"Stem {stem} cannot be used: {reason}."))
        if not spec.needs_new_stem and not template.copies_dlc_parts:
            issues.append(_issue("stem.unused", "stem", "A stem was given but the item keeps the template's model and icon, so it is not used.", "warning"))
    if spec.needs_own_family and not template.owned_stems:
        issues.append(_issue("template.no_owned_stems", "template_key", f"{template.internal_name} owns no prefab stems to clone (all of its parts are borrowed)."))
    for layer in spec.active_effect_layers:
        stem = layer.stem
        if context.effect_stems and stem not in context.effect_stems:
            issues.append(_issue("effect.unknown", "effect", f"No shipped effect is named {stem}."))
        issues.append(_issue("effect.unproven", "effect", "The visual effect is grafted into every compatible prefab the item owns as an EffectComponent. Compatibility is checked structurally; verify the final placement and fit in game.", "warning"))

    for field_name, value in (("name_key", spec.name_key), ("desc_key", spec.desc_key)):
        if value is not None and str(value) in context.localization_keys:
            issues.append(_issue(f"{field_name}.taken", field_name, f"Localisation key {value} already exists."))
    if spec.desc_key is None and spec.name_key is not None and template.has_description:
        issues.append(_issue("desc_key.needed", "desc_key", "The template has a description; the clone needs a description key too (leave both keys unset to allocate them together).", "warning"))

    by_level = {facts.level: facts for facts in template.levels}
    for edit in spec.stat_edits:
        facts = by_level.get(edit.level)
        if context.status_keys and edit.status_key not in context.status_keys:
            issues.append(_issue("stat.unknown_status", "stat_edits", f"{edit.status_key} is not a StatusInfo key."))
        if facts is None or edit.status_key not in facts.status_keys:
            if not context.stat_shape_edits_supported:
                issues.append(_issue("stat.not_in_template", "stat_edits", f"Level {edit.level} of {template.internal_name} has no {edit.status_key} entry; adding stats needs the stat-block rebuild, which this build does not have."))
    for edit in spec.buy_price_edits:
        facts = by_level.get(edit.level)
        if (facts is None or edit.item_key not in facts.buy_price_items) and not context.stat_shape_edits_supported:
            issues.append(_issue("buy_price.not_in_template", "buy_price_edits", f"Level {edit.level} of {template.internal_name} has no buy price in item {edit.item_key}."))
    for edit in spec.price_edits:
        if edit.item_key not in template.price_items and not context.stat_shape_edits_supported:
            issues.append(_issue("price.not_in_template", "price_edits", f"{template.internal_name} has no price in item {edit.item_key}."))
    placements = (spec.placement,) if spec.shop_placements is None else spec.shop_placements
    if any(p.kind is not PlacementKind.NONE for p in (placements or ())) and not template.price_items and not spec.price_edits:
        issues.append(_issue(
            "placement.price_missing",
            "price_edits",
            "No shop price is set. Add one before placing the item in a shop.",
            "warning",
        ))
    if spec.socket_slots is not None:
        selected = template.socket_items if spec.socket_items is None else spec.socket_items
        if len(selected) > len(spec.socket_slots):
            issues.append(_issue("slots.capacity", "socket_slots", "The selected perks need more slots. Increase capacity or explicitly remove perks."))
        if not template.has_stat_block:
            issues.append(_issue("slots.no_stat_block", "socket_slots", "The template's socket boundary has not been decoded."))
        if context.item_keys and any(slot.material_key not in context.item_keys for slot in spec.socket_slots):
            issues.append(_issue("slots.unknown_material", "socket_slots", "A socket unlock material is missing from the active item table."))

    if spec.socket_items is not None:
        if not template.has_stat_block:
            issues.append(_issue("sockets.no_stat_block", "socket_items", f"{template.internal_name}'s stat block did not decode, so its socket items cannot be replaced."))
        if context.item_keys:
            unknown = [item for item in spec.socket_items if int(item) not in context.item_keys]
            if unknown:
                issues.append(_issue("sockets.unknown_item", "socket_items", f"Not item keys: {', '.join(str(k) for k in unknown)}."))
        if context.socket_item_keys:
            odd = [item for item in spec.socket_items if int(item) in context.item_keys and int(item) not in context.socket_item_keys]
            if odd:
                issues.append(_issue("sockets.not_gear", "socket_items", f"Not Abyss Gear socket items (nothing shipped embeds them): {', '.join(str(k) for k in odd)}.", "warning"))

    placements = (spec.placement,) if spec.shop_placements is None else spec.shop_placements
    for placement in placements or (Placement(),):
        if placement.kind is not PlacementKind.NONE:
            store = str(placement.store_name or "")
            if context.store_names and store not in context.store_names:
                issues.append(_issue("placement.store_unknown", "placement", f"There is no store named {store}."))
            elif placement.kind is PlacementKind.SWAP:
                stock = context.store_stock_names.get(store)
                if stock is not None and str(placement.old_item_name or "") not in stock:
                    issues.append(_issue("placement.old_item_not_in_store", "placement", f"{store} does not stock {placement.old_item_name}."))
            elif placement.kind is PlacementKind.INSERT and not context.store_insert_supported:
                issues.append(_issue("placement.insert_unsupported", "placement", "Adding a stock entry is not available in this build; swap an existing entry instead."))
            elif placement.kind is PlacementKind.INSERT and store in context.stores_without_lines:
                issues.append(_issue("placement.store_without_lines", "placement", f"{store} sells nothing in this game version, so there is no shop entry to copy. Choose another shop."))

    if spec.item_groups is ItemGroupsChoice.EXPLICIT and context.item_group_keys:
        unknown = [key for key in spec.explicit_item_groups if key not in context.item_group_keys]
        if unknown:
            issues.append(_issue("item_groups.unknown", "item_groups", f"Unknown item group key(s): {', '.join(str(k) for k in unknown)}."))
    if spec.enhancement is EnhancementRows.OWN:
        issues.append(_issue("enhancement.own_unproven", "enhancement", "Cloned enhancement rows are unproven in game; sharing the template's rows is the verified form.", "warning"))
    else:
        issues.append(_issue("enhancement.shared", "enhancement", "The item enhances through the template's own transition rows, which name the template.", "info"))
    if spec.icon is IconSource.GENERATED and spec.model_source is ModelSource.TEMPLATE:
        issues.append(_issue("icon.generated_for_template_model", "icon", "A generated icon on the template's model will look like the template's icon; that is allowed, but check it is what you want.", "info"))

    return tuple(issues)


__all__ = [
    "LOCALIZATION_LANGUAGES",
    "MAX_SHIPPED_SOCKET_ITEMS",
    "MAX_SOCKET_ITEMS",
    "REQUIRED_LANGUAGE",
    "NewItemContext",
    "TemplateFacts",
    "TemplateLevelFacts",
    "ValidationIssue",
    "has_errors",
    "validate_against_context",
    "validate_spec",
]
