"""The New Item Studio's editable state, and the pure helpers around it.

No Qt here. The panels write into a :class:`NewItemDraft`, and :func:`spec_from_draft`
turns it into the domain's :class:`NewItemSpec` by diffing the stat grid against the
template's own ladder, so only what the reader changed becomes an edit.
"""

from __future__ import annotations

from cdmw.domain.mesh.emission import GlowAnimation, RgbGlow
from cdmw.domain.mesh.shader_controls import ShaderControls
from cdmw.domain.new_item.body_visibility import BodyVisibilityChoice
from cdmw.domain.new_item.surface import SurfaceEdit
from cdmw.domain.new_item.item_settings import ItemSettings
from cdmw.domain.new_item.item_stats import ItemStatSettings
from cdmw.domain.new_item.item_inventory import ItemInventorySettings
from cdmw.domain.new_item.item_definition import ItemDefinitionSettings
from cdmw.domain.new_item.item_behavior import ItemBehaviorSettings

from dataclasses import dataclass, field, fields, replace
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from cdmw.domain.new_item.authoring import (
    SocketSlot, LevelBonuses, RecipeOverride, RewardAcquisition, VariantAppearance,
)

from cdmw.domain.new_item.spec import (
    BuyPriceEdit,
    EffectLook,
    EnhancementRows,
    GlowChoice,
    TranslucencyChoice,
    IconSource,
    ItemGroupsChoice,
    MaterialRoute,
    ModelSource,
    NewItemSpec,
    SheathedModel,
    Placement,
    PlacementKind,
    PriceEdit,
    StatEdit,
    UNLIMITED_STOCK,
)

from cdmw.domain.new_item.effect_authoring import EffectLayer, EmitterEdit

# Other mod managers are not updated for the October 2026 DLC, so new item
# mod folders are written for DMM only.
MANAGERS: Tuple[str, ...] = ("DMM",)
STAT_KIND = "stat"
BUY_PRICE_KIND = "buy_price"


@dataclass(frozen=True, slots=True)
class StatColumn:
    """One column of the stats grid: a StatusInfo stat or a buy-price money item."""

    kind: str  # "stat" | "buy_price"
    key: int
    label: str


@dataclass(frozen=True, slots=True)
class StatGrid:
    """The template's enchant ladder as a grid the panel can show and edit."""

    columns: Tuple[StatColumn, ...]
    #: level -> column index -> value (None where the template has no entry)
    template_values: Tuple[Tuple[Optional[int], ...], ...]
    price_items: Tuple[Tuple[int, str, Optional[int]], ...]  # (item key, label, template price)

    @property
    def level_count(self) -> int:
        return len(self.template_values)


#: The game's status entries as a reader knows them; the key stays in brackets so the
#: table still names the row's own member. A reading of the names, not the exe's words.
STATUS_LABELS = {
    "DDD": "Attack",
    "DPV": "Defence",
    "DDV": "Evasion",
    "GuardPVRate": "Guard rate",
    "AttackSpeedRate": "Attack speed",
    "AttackedDamageRate": "Damage taken",
    "AttackedDamageReduction": "Damage reduction",
    "CriticalRate": "Critical rate",
    "CriticalDamage": "Critical damage",
    "HitRate": "Accuracy",
    "RangeHitRate": "Ranged accuracy",
    "MaxDamageRate": "Max damage",
    "MoveSpeedRate": "Move speed",
    "ClimbSpeedRate": "Climb speed",
    "SwimSpeedRate": "Swim speed",
    "Hp": "HP",
    "Mp": "MP",
    "Stamina": "Stamina",
    "Stamina_UseResourceDecreaseRate": "Stamina cost reduction",
    "Mp_UseResourceDecreaseRate": "MP cost reduction",
    "FireResistance": "Fire resistance",
    "IceResistance": "Ice resistance",
    "ElectricityResistance": "Lightning resistance",
    "MoraleResistance": "Morale resistance",
    "Strength": "Strength",
    "Agility": "Agility",
    "Pressure": "Pressure",
    "Fatal": "Fatal",
    "KnockOut": "Knock-out",
    "KnockOutPVRate": "Knock-out defence",
    "DPVRate": "Defence rate",
    "DHIT": "Hit",
}


def status_label(name: str) -> str:
    """`Attack (DDD)` for a status the reader has a word for, the bare name otherwise."""

    friendly = STATUS_LABELS.get(str(name))
    return f"{friendly} ({name})" if friendly else str(name)


def stat_grid_for(
    row: object,
    status_names: Mapping[int, str],
    item_names: Mapping[int, str],
    extra_status_keys: Sequence[int] = (),
    extra_price_keys: Sequence[int] = (),
) -> StatGrid:
    """Columns in first-seen order across the ladder; a value where the level has one.
    `extra_status_keys` are stats the reader added that the template's ladder lacks:
    they follow the template's stat columns (before the prices) with no template value,
    so every value typed into them is an addition the plan writes.

    `extra_price_keys` are draft-added money items the template's own price list lacks;
    their template value is None so restoring the step removes them again.

    `row` is a parsed ItemInfo row (the service's snapshot hands one over); only its
    `enchant_levels` and `price_list` are read, so the UI layer needs no core import.
    """

    columns: List[StatColumn] = []
    seen_stats: List[int] = []
    seen_prices: List[int] = []
    for level in row.enchant_levels:
        for stat in level.stats:
            if stat.status_key not in seen_stats:
                seen_stats.append(stat.status_key)
                columns.append(StatColumn(STAT_KIND, stat.status_key, status_label(status_names.get(stat.status_key, str(stat.status_key)))))
    for key in extra_status_keys:
        key = int(key)
        if key not in seen_stats:
            seen_stats.append(key)
            columns.append(StatColumn(STAT_KIND, key, status_label(status_names.get(key, str(key)))))
    for level in row.enchant_levels:
        for price in level.buy_prices:
            if price.item_key not in seen_prices:
                seen_prices.append(price.item_key)
                columns.append(StatColumn(BUY_PRICE_KIND, price.item_key, f"Price ({item_names.get(price.item_key, str(price.item_key))})"))
    values = []
    for level in row.enchant_levels:
        stats = {stat.status_key: stat.value for stat in level.stats}
        prices = {price.item_key: price.price for price in level.buy_prices}
        values.append(tuple(
            (stats.get(column.key) if column.kind == STAT_KIND else prices.get(column.key)) for column in columns
        ))
    price_items: List[Tuple[int, str, Optional[int]]] = [
        (price.item_key, item_names.get(price.item_key, str(price.item_key)), price.price)
        for price in row.price_list
    ]
    seen_base_prices = {item_key for item_key, _label, _template in price_items}
    for key in extra_price_keys:
        key = int(key)
        if key not in seen_base_prices:
            price_items.append((key, item_names.get(key, str(key)), None))
            seen_base_prices.add(key)
    return StatGrid(columns=tuple(columns), template_values=tuple(values), price_items=tuple(price_items))


@dataclass(slots=True)
class NewItemDraft:
    """What the panels hold. Everything is optional until the plan is built."""

    template_key: Optional[int] = None
    internal_name: str = ""
    display_names: Dict[str, str] = field(default_factory=dict)
    descriptions: Dict[str, str] = field(default_factory=dict)
    stem: str = ""
    item_key: Optional[int] = None
    model_source: ModelSource = ModelSource.TEMPLATE
    #: how an imported model's materials are written; the plain-PBR shaders unless the
    #: Builder's own sidecar is asked for
    material_route: MaterialRoute = MaterialRoute.PLAIN_PBR
    #: what an imported weapon draws when sheathed: a part of its own, or the template's borrowed one
    sheathed_model: SheathedModel = SheathedModel.OWN_MODEL
    #: whether an imported model inherits the template's cloth and collision
    keep_template_physics: bool = False
    #: the material parts that glow, and how. Empty is no glow, which is what an imported
    #: model does unless it brought an emissive map of its own.
    glow_parts: Tuple[str, ...] = ()
    glow_color: Tuple[float, float, float] = (1.0, 1.0, 1.0)
    glow_intensity: float = 4.0
    glow_animation: GlowAnimation = GlowAnimation()
    glow_rgb: RgbGlow | None = None
    icon: IconSource = IconSource.TEMPLATE
    icon_source_path: str = ""
    #: level -> column index -> value; None means "as the template".
    grid_values: Dict[Tuple[int, int], Optional[int]] = field(default_factory=dict)
    extra_levels: int = 0
    #: StatusInfo keys added as stat columns the template's ladder lacks, in the order added
    extra_stat_keys: List[int] = field(default_factory=list)
    price_values: Dict[int, int] = field(default_factory=dict)
    include_perk_prices: bool = True
    max_stack_count: Optional[int] = None
    item_tier: Optional[int] = None
    required_level: Optional[int] = None
    max_durability: Optional[int] = None
    item_settings: Optional[ItemSettings] = None
    stat_settings: Optional[ItemStatSettings] = None
    inventory_settings: Optional[ItemInventorySettings] = None
    definition_settings: Optional[ItemDefinitionSettings] = None
    behavior_settings: Optional[ItemBehaviorSettings] = None
    #: Edits to existing rows of other game tables; kept across template changes.
    table_edits: tuple = ()
    #: cdmw_cdpatch_v1 recipes attached in Step 4's Game Tables tab (#5 companion rules).
    cdpatch_companions: tuple = ()
    #: Appearance > Texture maps: ``(material, parameter, digest)`` per replaced map.
    texture_overrides: tuple = ()
    placement_kind: PlacementKind = PlacementKind.NONE
    store_name: str = ""
    old_item_name: str = ""
    #: Keep the shop line's unlock-knowledge requirement (default: sell freely).
    keep_requirement: bool = False
    #: The shop line never runs out (default); off keeps the line's own count, which is
    #: 1 on most equipment lines: sold once, then "0 in stock".
    unlimited_stock: bool = True
    stock_count: Optional[int] = None
    stock_index: Optional[int] = None
    shop_placements: Optional[Tuple[Placement, ...]] = None
    item_groups: ItemGroupsChoice = ItemGroupsChoice.ORDINARY
    explicit_item_groups: Tuple[int, ...] = ()
    manager: str = "DMM"
    export_root: str = ""
    mod_name: str = ""
    own_enhancement_rows: bool = False
    #: The perks (Abyss Gear socket items) the item carries; None keeps the template's.
    socket_items: Optional[List[int]] = None
    socket_slots: Optional[Tuple[SocketSlot, ...]] = None
    equipment_bonuses: Optional[Tuple[LevelBonuses, ...]] = None
    recipes: Optional[Tuple["RecipeOverride", ...]] = None
    reward_acquisitions: Optional[Tuple["RewardAcquisition", ...]] = None
    authoring_errors: Dict[str, str] = field(default_factory=dict)
    variants: Optional[Tuple["VariantAppearance", ...]] = None
    #: A shipped visual-effect stem (`fx_cc_firesweapon_a__fire1`); empty for none.
    effect_stem: str = ""
    #: the grafted effect's uniform scale, offset (x, y, z, metres in the item's axes)
    #: and turn (Euler degrees about the item's axes, x then y then z)
    effect_scale: float = 1.0
    effect_offset: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    effect_rotation: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    #: The effect's look: colour (RGB 0..1) or None, and factors on brightness, particle
    #: size, spawn rate and lifetime; all as shipped by default.
    effect_color: Optional[Tuple[float, float, float]] = None
    effect_intensity: float = 1.0
    effect_size: float = 1.0
    effect_rate: float = 1.0
    effect_lifetime: float = 1.0
    effect_emitter_edits: Tuple[EmitterEdit, ...] = ()
    effect_emitter_order: Optional[Tuple[int, ...]] = None
    effect_layers: Optional[Tuple[EffectLayer, ...]] = None
    translucency: Optional[TranslucencyChoice] = None
    template_transform: Tuple[float, ...] = ()
    shader_controls: tuple[tuple[str, ShaderControls], ...] = ()
    body_visibility: BodyVisibilityChoice = BodyVisibilityChoice()
    surface_settings: tuple[tuple[str, SurfaceEdit], ...] = ()
    #: (prefab path, model path) bindings left out of the export, folded. Their own
    #: source, placement and appearance stay in the variant state for re-including.
    excluded_bindings: tuple[tuple[str, str], ...] = ()
    independent_identity: str = ""
    #: What the last build for a mod folder gave this item: (what it was built as, item key,
    #: model stem, perk copy keys). A save refers to the item by its key, so building the same
    #: item for the same mod again must not hand out another one.
    issued_identity: tuple = ()

    def reset_for_template(self, template_key: Optional[int]) -> None:
        if self.template_key != template_key:
            self.independent_identity = ""
        self.template_key = template_key
        self.model_source = ModelSource.TEMPLATE
        self.grid_values = {}
        # Added stat columns belong to the old template's stat grid.
        self.extra_stat_keys = []
        self.extra_levels = 0
        self.price_values = {}
        self.include_perk_prices = True
        self.max_stack_count = None
        self.item_tier = None
        self.required_level = None
        self.max_durability = None
        self.item_settings = None
        self.stat_settings = None
        self.inventory_settings = None
        self.definition_settings = None
        self.behavior_settings = None
        self.stem = ""
        self.item_key = None
        self.socket_items = None
        self.socket_slots = None
        self.equipment_bonuses = None
        self.recipes = None
        self.reward_acquisitions = None
        self.authoring_errors.clear()
        self.variants = None
        self.translucency = None
        self.surface_settings = ()
        self.shader_controls = ()
        self.body_visibility = BodyVisibilityChoice()
        if self.item_groups is ItemGroupsChoice.EXPLICIT:
            # Hand-picked groups were chosen for the previous template's kind of item.
            self.item_groups = ItemGroupsChoice.ORDINARY
        self.explicit_item_groups = ()
        self.excluded_bindings = ()
        self.template_transform = ()
        self.texture_overrides = ()
        self.glow_parts = ()
        self.glow_color = (1.0, 1.0, 1.0)
        self.glow_intensity = 4.0
        self.glow_animation = GlowAnimation()
        self.glow_rgb = None
        self.effect_stem = ""
        self.effect_scale = 1.0
        self.effect_offset = (0.0, 0.0, 0.0)
        self.effect_rotation = (0.0, 0.0, 0.0)
        self.effect_color = None
        self.effect_intensity = 1.0
        self.effect_size = 1.0
        self.effect_rate = 1.0
        self.effect_lifetime = 1.0
        self.effect_emitter_edits = ()
        self.effect_emitter_order = None
        self.effect_layers = None


@dataclass(frozen=True, slots=True)
class EffectWorkspaceState:
    """One staged effect choice, transform and look before it reaches the draft."""

    stem: str = ""
    scale: float = 1.0
    offset: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    color: Optional[Tuple[float, float, float]] = None
    intensity: float = 1.0
    size: float = 1.0
    rate: float = 1.0
    lifetime: float = 1.0
    emitter_edits: Tuple[EmitterEdit, ...] = ()
    emitter_order: Optional[Tuple[int, ...]] = None
    layers: Optional[Tuple[EffectLayer, ...]] = None
    active_layer: int = 0

    @property
    def look(self) -> EffectLook:
        return EffectLook(self.color, self.intensity, self.size, self.rate, self.lifetime, self.emitter_edits, self.emitter_order)

    def resolved_layers(self) -> Tuple[EffectLayer, ...]:
        layer = EffectLayer(self.stem, scale=self.scale, offset=self.offset, rotation=self.rotation, look=self.look)
        if self.layers is None:
            return (layer,) if self.stem else ()
        layers = list(self.layers)
        if layers and 0 <= self.active_layer < len(layers):
            old = layers[self.active_layer]
            layers[self.active_layer] = replace(layer, name=old.name, enabled=old.enabled, kind=old.kind)
        return tuple(layers)

    @classmethod
    def from_layers(cls, layers: Tuple[EffectLayer, ...], active_layer: int = 0) -> "EffectWorkspaceState":
        if not layers:
            return cls(layers=())
        index = max(0, min(active_layer, len(layers) - 1))
        layer = layers[index]
        look = layer.look
        return cls(layer.stem, layer.scale, layer.offset, layer.rotation, look.color, look.intensity, look.size, look.rate, look.lifetime, look.emitters, look.emitter_order, layers, index)

    @classmethod
    def from_draft(cls, draft: NewItemDraft) -> "EffectWorkspaceState":
        if draft.effect_layers:
            return cls.from_layers(draft.effect_layers)
        return cls(
            stem=str(draft.effect_stem or ""),
            scale=float(draft.effect_scale),
            offset=tuple(float(value) for value in draft.effect_offset),
            rotation=tuple(float(value) for value in draft.effect_rotation),
            color=None if draft.effect_color is None else tuple(float(value) for value in draft.effect_color),
            intensity=float(draft.effect_intensity),
            size=float(draft.effect_size),
            rate=float(draft.effect_rate),
            lifetime=float(draft.effect_lifetime),
            emitter_edits=draft.effect_emitter_edits, emitter_order=draft.effect_emitter_order,
            layers=draft.effect_layers,
        )

    @classmethod
    def defaults(cls, stem: str = "") -> "EffectWorkspaceState":
        return cls(stem=str(stem or "").strip())

    def write_to(self, draft: NewItemDraft) -> None:
        draft.effect_stem = str(self.stem or "")
        draft.effect_scale = float(self.scale)
        draft.effect_offset = tuple(float(value) for value in self.offset)
        draft.effect_rotation = tuple(float(value) for value in self.rotation)
        draft.effect_color = None if self.color is None else tuple(float(value) for value in self.color)
        draft.effect_intensity = float(self.intensity)
        draft.effect_size = float(self.size)
        draft.effect_rate = float(self.rate)
        draft.effect_lifetime = float(self.lifetime)
        draft.effect_emitter_edits = self.emitter_edits
        draft.effect_emitter_order = self.emitter_order
        draft.effect_layers = self.resolved_layers() if self.layers is not None else None


def stat_edits_from_grid(draft: NewItemDraft, grid: StatGrid) -> Tuple[Tuple[StatEdit, ...], Tuple[BuyPriceEdit, ...]]:
    """Every grid cell that differs from the template, as edits; new levels are copied then edited."""

    stats: List[StatEdit] = []
    prices: List[BuyPriceEdit] = []
    for (level, column_index), value in sorted(draft.grid_values.items()):
        if value is None or column_index >= len(grid.columns):
            continue
        column = grid.columns[column_index]
        template_value = grid.template_values[level][column_index] if level < grid.level_count else None
        if template_value == value:
            continue
        if column.kind == STAT_KIND:
            stats.append(StatEdit(level=level, status_key=column.key, value=int(value)))
        else:
            prices.append(BuyPriceEdit(level=level, item_key=column.key, price=int(value)))
    return tuple(stats), tuple(prices)


def scaled_grid_values(grid: StatGrid, factor: float, *, kinds: Sequence[str] = (STAT_KIND,)) -> Dict[Tuple[int, int], Optional[int]]:
    """Every template value of the given column kinds multiplied by `factor` (rounded)."""

    out: Dict[Tuple[int, int], Optional[int]] = {}
    for level, values in enumerate(grid.template_values):
        for column_index, value in enumerate(values):
            if value is None or grid.columns[column_index].kind not in kinds:
                continue
            out[(level, column_index)] = int(round(value * factor))
    return out


def flat_grid_values(grid: StatGrid, value: int, *, kinds: Sequence[str] = (STAT_KIND,)) -> Dict[Tuple[int, int], Optional[int]]:
    out: Dict[Tuple[int, int], Optional[int]] = {}
    for level, values in enumerate(grid.template_values):
        for column_index, template_value in enumerate(values):
            if template_value is None or grid.columns[column_index].kind not in kinds:
                continue
            out[(level, column_index)] = int(value)
    return out


def glow_choice(draft: NewItemDraft) -> Optional[GlowChoice]:
    """The draft's glow as the domain states it: None when no part is ticked."""

    if not draft.glow_parts:
        return None
    return GlowChoice(
        parts=tuple(draft.glow_parts), color=tuple(draft.glow_color), intensity=float(draft.glow_intensity),
        animation=draft.glow_animation, rgb=draft.glow_rgb,
    )


def spec_from_draft(draft: NewItemDraft, grid: Optional[StatGrid]) -> NewItemSpec:
    """The domain spec for the draft; unset identity fields stay None for allocation."""

    if draft.template_key is None:
        raise ValueError("Choose a template item first.")
    if draft.authoring_errors:
        raise ValueError("; ".join(draft.authoring_errors.values()))
    stats, buy_prices = stat_edits_from_grid(draft, grid) if grid is not None else ((), ())
    price_edits = tuple(
        PriceEdit(item_key=int(key), price=int(value))
        for key, value in sorted(draft.price_values.items())
        if grid is None or all(not (item == key and template == value) for item, _label, template in grid.price_items)
    )
    placement = Placement(
        kind=draft.placement_kind,
        store_name=draft.store_name if draft.placement_kind is not PlacementKind.NONE else "",
        old_item_name=draft.old_item_name if draft.placement_kind is PlacementKind.SWAP else "",
        keep_requirement=bool(draft.keep_requirement),
        stock_count=UNLIMITED_STOCK if draft.unlimited_stock else draft.stock_count,
        stock_index=draft.stock_index if draft.placement_kind is PlacementKind.SWAP else None,
    )
    return NewItemSpec(
        template_key=int(draft.template_key),
        internal_name=draft.internal_name.strip(),
        display_names={code: text for code, text in draft.display_names.items() if str(text).strip()},
        descriptions={code: text for code, text in draft.descriptions.items() if str(text).strip()},
        item_key=draft.item_key,
        stem=draft.stem.strip() or None,
        model_source=draft.model_source,
        material_route=draft.material_route,
        sheathed_model=draft.sheathed_model,
        keep_template_physics=draft.keep_template_physics,
        glow=glow_choice(draft),
        translucency=draft.translucency, shader_controls=draft.shader_controls,
        surface_settings=draft.surface_settings,
        body_visibility=draft.body_visibility,
        template_transform=draft.template_transform,
        icon=draft.icon,
        stat_edits=stats,
        buy_price_edits=buy_prices,
        price_edits=price_edits,
        include_perk_prices=draft.include_perk_prices,
        max_stack_count=draft.max_stack_count,
        item_tier=draft.item_tier,
        required_level=draft.required_level,
        max_durability=draft.max_durability,
        item_settings=draft.item_settings,
        stat_settings=draft.stat_settings,
        inventory_settings=draft.inventory_settings,
        definition_settings=draft.definition_settings,
        behavior_settings=draft.behavior_settings,
        table_edits=tuple(draft.table_edits),
        cdpatch_companions=tuple(draft.cdpatch_companions),
        texture_overrides=tuple(tuple(entry) for entry in draft.texture_overrides),
        placement=placement,
        shop_placements=draft.shop_placements,
        item_groups=draft.item_groups,
        explicit_item_groups=tuple(draft.explicit_item_groups),
        enhancement=EnhancementRows.OWN if draft.own_enhancement_rows else EnhancementRows.TEMPLATE,
        socket_items=None if draft.socket_items is None else tuple(int(item) for item in draft.socket_items),
        socket_slots=draft.socket_slots,
        equipment_bonuses=draft.equipment_bonuses,
        recipes=draft.recipes,
        reward_acquisitions=draft.reward_acquisitions,
        variants=draft.variants,
        effect=effect_reference(draft.effect_stem),
        effect_scale=float(draft.effect_scale),
        effect_offset=tuple(float(v) for v in draft.effect_offset),
        effect_rotation_degrees=tuple(float(v) for v in draft.effect_rotation),
        effect_look=EffectLook(
            color=tuple(float(v) for v in draft.effect_color) if draft.effect_color is not None else None,
            intensity=float(draft.effect_intensity), size=float(draft.effect_size),
            rate=float(draft.effect_rate), lifetime=float(draft.effect_lifetime),
            emitters=draft.effect_emitter_edits, emitter_order=draft.effect_emitter_order,
        ),
        effect_layers=draft.effect_layers,
    )


EFFECT_KIND = "level"


def effect_reference(stem: str) -> Optional[str]:
    """`<stem>.level.effect`, the persistent form an item carries; None for no stem."""

    clean = str(stem or "").strip()
    return f"{clean}.{EFFECT_KIND}.effect" if clean else None


def effect_stem_from_reference(reference: Optional[str]) -> str:
    from cdmw.domain.new_item.effect_authoring import split_effect_reference

    text = str(reference or "").strip()
    if not text:
        return ""
    stem, suffix = split_effect_reference(text)
    return stem if suffix else text


def draft_from_spec(spec: NewItemSpec) -> NewItemDraft:
    """A draft that plans `spec` again: the reverse of :func:`spec_from_draft`.

    The stat grid needs the template's ladder, so the spec's stat and buy-price edits
    are left for :func:`grid_values_from_edits` once the template is read.
    """

    placement = spec.placement
    glow = spec.glow
    look = spec.effect_look
    return NewItemDraft(
        template_key=int(spec.template_key),
        internal_name="",
        display_names=dict(spec.display_names),
        descriptions=dict(spec.descriptions),
        stem=str(spec.stem or ""),
        item_key=spec.item_key,
        model_source=spec.model_source,
        material_route=spec.material_route,
        sheathed_model=spec.sheathed_model,
        keep_template_physics=bool(spec.keep_template_physics),
        glow_parts=tuple(glow.parts) if glow else (),
        glow_color=tuple(glow.color) if glow else (1.0, 1.0, 1.0),
        glow_intensity=float(glow.intensity) if glow else 4.0,
        glow_animation=glow.animation if glow else GlowAnimation(),
        glow_rgb=glow.rgb if glow else None,
        icon=spec.icon,
        price_values={int(edit.item_key): int(edit.price) for edit in spec.price_edits},
        include_perk_prices=bool(spec.include_perk_prices),
        max_stack_count=spec.max_stack_count,
        item_tier=spec.item_tier,
        required_level=spec.required_level,
        max_durability=spec.max_durability,
        item_settings=spec.item_settings,
        stat_settings=spec.stat_settings,
        inventory_settings=spec.inventory_settings,
        definition_settings=spec.definition_settings,
        behavior_settings=spec.behavior_settings,
        table_edits=tuple(spec.table_edits),
        cdpatch_companions=tuple(getattr(spec, "cdpatch_companions", ()) or ()),
        texture_overrides=tuple(tuple(entry) for entry in getattr(spec, "texture_overrides", ()) or ()),
        placement_kind=placement.kind,
        store_name=placement.store_name,
        old_item_name=placement.old_item_name,
        keep_requirement=bool(placement.keep_requirement),
        unlimited_stock=placement.stock_count == UNLIMITED_STOCK,
        stock_count=None if placement.stock_count == UNLIMITED_STOCK else placement.stock_count,
        stock_index=placement.stock_index,
        shop_placements=spec.shop_placements,
        item_groups=spec.item_groups,
        explicit_item_groups=tuple(spec.explicit_item_groups),
        own_enhancement_rows=spec.enhancement is EnhancementRows.OWN,
        socket_items=None if spec.socket_items is None else [int(item) for item in spec.socket_items],
        socket_slots=spec.socket_slots,
        equipment_bonuses=spec.equipment_bonuses,
        recipes=spec.recipes,
        reward_acquisitions=spec.reward_acquisitions,
        variants=spec.variants,
        effect_stem=effect_stem_from_reference(spec.effect),
        effect_scale=float(spec.effect_scale),
        effect_offset=tuple(float(v) for v in spec.effect_offset),
        effect_rotation=tuple(float(v) for v in spec.effect_rotation_degrees),
        effect_color=tuple(look.color) if look.color is not None else None,
        effect_intensity=float(look.intensity),
        effect_size=float(look.size),
        effect_rate=float(look.rate),
        effect_lifetime=float(look.lifetime),
        effect_emitter_edits=tuple(look.emitters),
        effect_emitter_order=look.emitter_order,
        effect_layers=spec.effect_layers,
        translucency=spec.translucency,
        template_transform=tuple(spec.template_transform),
        shader_controls=tuple(spec.shader_controls),
        body_visibility=spec.body_visibility,
        surface_settings=tuple(spec.surface_settings),
    )


def grid_values_from_edits(
    grid: StatGrid,
    stat_edits: Sequence[StatEdit],
    buy_price_edits: Sequence[BuyPriceEdit],
) -> Tuple[Dict[Tuple[int, int], Optional[int]], int, List[int]]:
    """Grid cells and extra levels that reproduce the edits on `grid`, and the stats it lacks.

    Levels past the ladder become extra levels. When the third value is not empty, add
    those keys as stat columns (``extra_stat_keys``) and map the edits onto that grid.
    """

    columns = {(column.kind, column.key): index for index, column in enumerate(grid.columns)}
    missing: List[int] = []
    values: Dict[Tuple[int, int], Optional[int]] = {}
    highest = grid.level_count - 1
    for kind, edits in ((STAT_KIND, stat_edits), (BUY_PRICE_KIND, buy_price_edits)):
        for edit in edits:
            key = int(edit.status_key if kind == STAT_KIND else edit.item_key)
            index = columns.get((kind, key))
            if index is None:
                if kind == STAT_KIND and key not in missing:
                    missing.append(key)
                continue
            values[(int(edit.level), index)] = int(edit.value if kind == STAT_KIND else edit.price)
            highest = max(highest, int(edit.level))
    return values, max(0, highest - (grid.level_count - 1)), missing


def copied_draft(draft: NewItemDraft) -> NewItemDraft:
    """A draft that later edits to `draft` do not reach."""

    return replace(
        draft,
        grid_values=dict(draft.grid_values),
        price_values=dict(draft.price_values),
        extra_stat_keys=list(draft.extra_stat_keys),
        display_names=dict(draft.display_names),
        descriptions=dict(draft.descriptions),
        authoring_errors=dict(draft.authoring_errors),
        socket_items=None if draft.socket_items is None else list(draft.socket_items),
    )


def with_template(draft: NewItemDraft, template_key: Optional[int]) -> NewItemDraft:
    """A copy of the draft re-pointed at a template, with the per-template fields cleared."""

    copy = copied_draft(draft)
    copy.reset_for_template(template_key)
    return copy


#: Fields a template change clears without costing the user any authoring.
_NOT_TEMPLATE_WORK = frozenset({"template_key", "independent_identity", "issued_identity", "stem", "item_key", "authoring_errors"})
#: Fields a template change keeps, but opening another item replaces.
ITEM_WORK_FIELDS = ("display_names", "descriptions", "shop_placements", "table_edits", "cdpatch_companions")


def has_template_work(draft: NewItemDraft, start: NewItemDraft) -> bool:
    """Whether another template would clear a choice made since `start`."""

    cleared = with_template(draft, draft.template_key)
    return any(getattr(draft, item.name) not in (getattr(cleared, item.name), getattr(start, item.name))
               for item in fields(draft) if item.name not in _NOT_TEMPLATE_WORK)


def has_item_work(draft: NewItemDraft, start: NewItemDraft) -> bool:
    """Whether opening another item would lose a choice made since `start`."""

    return has_template_work(draft, start) or any(getattr(draft, name) != getattr(start, name) for name in ITEM_WORK_FIELDS)


def stats_summary(draft: NewItemDraft, grid: Optional[StatGrid], *,
                  translate: Optional[Callable[[str], str]] = None) -> tuple[str, bool]:
    """Summarize the draft without constructing the combat page."""
    stat_count = price_count = 0
    if grid is not None:
        for (level, column_index), value in draft.grid_values.items():
            if value is None or column_index >= len(grid.columns):
                continue
            if level >= grid.level_count:
                continue
            template = grid.template_values[level][column_index] if level < grid.level_count else None
            if value == template:
                continue
            if grid.columns[column_index].kind == STAT_KIND:
                stat_count += 1
            else:
                price_count += 1
    template_prices = {key: template for key, _label, template in (grid.price_items if grid is not None else ())}
    price_count += sum(1 for key, value in draft.price_values.items() if value != template_prices.get(key))
    properties_changed = any(value is not None for value in (draft.item_tier, draft.required_level, draft.max_durability, draft.item_settings, draft.stat_settings, draft.inventory_settings, draft.definition_settings, draft.behavior_settings))
    extras = (
        int(draft.extra_levels > 0)
        + int(bool(draft.extra_stat_keys))
        + int(draft.max_stack_count is not None)
        + int(draft.own_enhancement_rows)
        + int(properties_changed)
        + int(not draft.include_perk_prices)
        + int(draft.socket_slots is not None)
        + int(draft.equipment_bonuses is not None)
        + int(bool(draft.table_edits))
        + int(bool(draft.cdpatch_companions))
    )
    if not (stat_count or price_count or extras):
        return "Combat and prices: template values", False
    parts = []
    if stat_count:
        parts.append(f"{stat_count} stat cell(s)")
    if price_count:
        parts.append(f"{price_count} price field(s)")
    if draft.extra_levels:
        parts.append(f"{draft.extra_levels} added level(s)")
    if draft.extra_stat_keys:
        parts.append(f"{len(draft.extra_stat_keys)} added stat(s)")
    if draft.max_stack_count is not None:
        parts.append("stack changed")
    if properties_changed:
        label = "item properties changed"
        parts.append(translate(label) if translate is not None else label)
    if draft.own_enhancement_rows:
        parts.append("separate enhancement rows")
    if not draft.include_perk_prices:
        parts.append("zero-price perk copies")
    if draft.socket_slots is not None:
        parts.append("socket slots edited")
    if draft.equipment_bonuses is not None:
        parts.append("bonuses edited")
    if draft.table_edits:
        parts.append("game table edits")
    if draft.cdpatch_companions:
        parts.append(".cdpatch companions")
    return f"Combat and prices: {', '.join(parts)}", True


__all__ = [
    "EFFECT_KIND",
    "MANAGERS",
    "NewItemDraft",
    "copied_draft",
    "effect_reference",
    "has_item_work",
    "has_template_work",
    "StatColumn",
    "StatGrid",
    "flat_grid_values",
    "scaled_grid_values",
    "spec_from_draft",
    "stat_edits_from_grid",
    "stat_grid_for",
    "stats_summary",
    "with_template",
]
