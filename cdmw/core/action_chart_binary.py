"""Reader and constrained writer for `.paac` action charts and the `.paacdesc` descriptor.

The layout follows the loader in CrimsonDesert.exe 1.0.0.3479 (game 2.04.03):
`ActionChartPackage` reads the file as one sequential stream and keeps pointers into
the buffer, so every record below is a flat struct and nothing stores a file offset.
Every read in the loader has a read-failure message naming the member it fills
("ActionChartPackage ... : <member>: %s"), which is where the section names come from.

    u32 animation_count
    animation_count x AnimationInfo
        0xA8 AnimationInfoData              +0x00 f32 start, +0x04 f32 end (seconds)
                                            +0x70 11 x (u16 offset, u16 count) arrays
                                            +0x9C u16 clip (table 1), +0xA2 u16 blend (table 5)
        11 arrays, widths 12 16 104 160 24 36 12 96 12 12 16, counts from the header
                                            (aiMoveSpeedInfo was 148 before game 2.05)
        u8 n; n x 20 frame event instance   f32 begin, f32 end, u32 dword offset into
                                            the frame event buffer, u32 sequence, u32 condition
    u32 n; n x 8,  u32 n; n x 4,  u32 n; n x 4
    10 x string table                       u16 count; count x (u8 len incl. NUL, bytes)
    f32 ActionSpeedRate, u32, u32, f32, u8 isEndBehaviorActionChart, u8 isNPCScheduleActionChart
    ShareValue                              string table, 10 x u16 counts (all zero shipped)
    CountInfo (10 bytes)                    u8 a, u8 sockets, u8 includes, u16 nodes, u16 n12
    a x u32, sockets x 40 (DefaultSocket), includes x u16 (sub-chart names, table 0),
    nodes x 0x120 (actionChart), n12 x 12
    conditionInstanceArray                  u32 n; n bytes, u32 m; m x u16
    branchInstanceArray                     u32 n; n x 0x38 branches, u32 n; n x 8 branch sets,
                                            u32 n; n x 32 branch records (`decode_branch_graph`)
    keyGuideInstanceArray                   u16 n; n x 0x1C, u32 n; n x 8
    _keyGuideFrameEventBuffer               u32 n; n bytes, u8 n; n x 20 instances
    _frameEventBuffer                       u32 n; n bytes
    _childFrameEventInstanceBuffer          u8 n; n x 20
    _contentsGroupTable                     u32 n; n bytes

Records refer to strings by table index, never by byte offset, and the string tables
come before every blob, so a string can change length by rewriting its table alone.
A node's animations are `[first, first + count)` (node +0x54 u32, +0xEE u16); across
the 558 shipped charts the nodes partition the animation list exactly. A node's branch
records are `[first, first + count)` too (node +0xE4 u16, +0xE8 u16), and node and branch-set
ranges tile the records in every shipped chart; see "Branch graph" below. The loader
writes node +0x111 and branch32 +0x14 at load time, so their file values are scratch.
Frame-event buffers are dense runs of events with one size per kind
(`FRAME_EVENT_SIZES`), and frame-event instances share events by offset. The dlc_01
update (2026-11) grew GuideTargetIK (kind 102) from 24 to 28 bytes; with the old size 149 of
the 558 charts stopped walking.

`commonactioninfo.paac` and `commonactioninfo_serialized.paac` go through different
loaders and are decoded to their sections; the serialized file's tail is a separate
reflection stream and stays an unexplained span.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Iterable, Mapping, Optional, Sequence

from cdmw.core.archive_format import hashlittle

ACTION_CHART_STRING_TABLES = (
    "names",
    "animations",
    "camera animations",
    "effects",
    "effect switches",
    "motion blending",
    "bones and sockets",
    "equipment types",
    "sequencers",
    "prefabs",
)
NAME_TABLE = 0
ANIMATION_TABLE = 1
BLEND_TABLE = 5
PAIRED_LOWER_CLIP_PREFIX = "character/motion/"
PAIRED_LOWER_CLIP_HASH_SEED = 0xC5EDE
ANIMATION_HEADER_SIZE = 0xA8
NODE_SIZE = 0x120
FRAME_EVENT_INSTANCE_SIZE = 20
NO_INDEX = 0xFFFF
MAX_STRING_BYTES = 254

#: AnimationInfo arrays in stream order: member name and record width. The count of
#: array k is the byte at header +0x72 + 4k, the read the loader makes.
#: Game 2.05 (1.0.0.3663) widened `aiMoveSpeedInfoArray` from 0x94 to 0xA0 bytes, and
#: game 2.07 (1.0.0.3999) widened it again from 0xA0 to 0xA4 bytes.
ANIMATION_ARRAYS = (
    ("frameTag", 12),
    ("animationSpeedInfoArray", 16),
    ("moveSpeedInfoArray", 0x68),
    ("aiMoveSpeedInfoArray", 0xA4),
    ("verticalMoveSpeedInfoArray", 24),
    ("defenceInfoArray", 36),
    ("characterClimbTagInfoArray", 12),
    ("onHitEventInfoArray", 96),
    ("StumbleOnHitInfoArray", 12),
    ("aiReviseTurnInfoArray", 12),
    ("justTimeFrameTagInfo", 16),
)
#: The same arrays as games 2.05 and 2.06 wrote them.
ANIMATION_ARRAYS_2_06 = tuple(
    (name, 0xA0 if name == "aiMoveSpeedInfoArray" else width) for name, width in ANIMATION_ARRAYS)
#: The same arrays as games before 2.05 wrote them. Charts in mods made for those games
#: still use it, so a chart that does not decode in the current layout is read in this one.
ANIMATION_ARRAYS_2_04 = tuple(
    (name, 0x94 if name == "aiMoveSpeedInfoArray" else width) for name, width in ANIMATION_ARRAYS)
#: Layouts tried in order; `(name, arrays, has_share_value)` ends up on `ActionChart.array_layout`.
_ARRAY_LAYOUTS = (
    ("2.07", ANIMATION_ARRAYS, False),
    ("2.06", ANIMATION_ARRAYS_2_06, False),
    ("2.05", ANIMATION_ARRAYS_2_06, True),
    ("2.04", ANIMATION_ARRAYS_2_04, True),
)

#: Frame event kinds, indexed by the u16 at the start of each event. Read from the
#: client factory switch (185 cases) by the RTTI class each case constructs, minus
#: the `ClientFrameEvent` prefix. Kind numbers moved with the 2.04 update (the socket
#: event was 60 before it and is 62 now), so they are tied to this game version. Game 2.05
#: (1.0.0.3663) did not move them: Kliff's four weapon and riding charts kept per-kind
#: event counts identical across that update.
FRAME_EVENT_KINDS = (
    "Attack", "AttackThrow", "AttackCatch", "ReleaseCatch", "RemoteCatch", "UpdateCatch",
    "ReleaseRemoteCatch", "Projectile", "RemoveProjectile", "UseItem", "AIEvent", "Drop",
    "UpdateShareValue", "UpdateRandomShareValue", "CallMercenary", "CallMercenaryReservedSlot",
    "CallHyosi", "RegistMercenary", "Hide", "SpecialMode", "PushCharacterToInventory",
    "PushCharacterToEquipment", "DetectEvent", "GlobalStageSequencer", "ChangeEquipByQuickSlot",
    "ReflectProjectile", "DetachDockingGimmick", "ChangeDockingSocket", "GrowGimmick",
    "VaryFriendly", "PickUpItem", "DoInteraction", "RemoteCatchPullOutStart",
    "RemoteCatchPullOutSuccess", "RemoteCatchTransmutation", "SetCriminalAction",
    "UseSkillResourceStat", "SummonActor", "ReserveSummonAndRide", "ProjectileToNearActor",
    "FollowLearnTarget", "FollowLearnPlayer", "StealItem", "RewardFromCharacter",
    "CreateElementalArea", "SealToInventory", "SetPassableState", "SummonPortal", "Docking",
    "FeedFrom", "AttachDockingGimmick", "RemoteCatchPull", "GrowMercenaryByInteraction",
    "UseDispenserGimmick", "EquipItemFromGimmick", "CreatePlatformPortal",
    "UpdateItemChargeCount", "Effect", "Rotate", "EffectSwitch", "EffectSwitchControl", "Jump",
    "ModelAttachmentSocket", "Prefab", "ShowPart", "HidePart", "FaceAnimation", "SoundEvent",
    "VoiceSound", "KillSound", "CameraPreset", "GamePlayCameraEffect",
    "FollowTargetCameraEffect", "CameraAnimationEffect", "CameraPulse", "CameraShake",
    "CameraShakeSwitch", "CameraRotateSpeed", "RotateCamera", "AdditiveAnimation",
    "MaskAnimation", "SetGravity", "Blur", "SetPbdPreset", "SetRagdollPreset", "PhysicsBreak",
    "SetPartPhysicsMotionType", "SetAimRange", "MotionBlur", "WindVolume",
    "SplineClothGravity", "SplineClothPartStop", "RiderIK", "LookAt", "FootOffset",
    "QuickTimeEvent", "Vibrate", "VibrateSwitch", "PSTriggerEffect", "CameraShakeSine",
    "PlaySequencerConnectActor", "JointSpring", "GuideTargetIK", "LimbIK", "LaserAimIK",
    "SkeletalDynamicBlend", "ActivateJointSpring", "StretchJointSpring", "TransformShowPart",
    "CutMeshPartAll", "EaseAnimationSpeed", "ArrowAimIK", "ArmCompressor", "DrawGuideEffect",
    "DrawGuideEffectControl", "AimIK", "MoveBodyOffsetIK", "HoveringIK", "BoneAim",
    "MiniGameTrigger", "RopeSwingAnchorShot", "RemoteCatchDeliverEffect",
    "RemoteCatchEffectState", "RemoteCatchSeal", "EffectChangeMaterialParameter", "TimeScale",
    "ChangeMaterialParameter", "AttachReservedSlotItemMesh", "SnowboardParameter",
    "StickGimmick", "IK", "CharacterTriggerVolume", "SkidMark", "RemoteCatchFishingPull",
    "CameraLockOn", "ClothSimulation", "SlipParameter", "MoveImpact",
    "BlockCameraInputUntilNeutral", "GamePlayGauge", "TreePulling", "SendWarning", "UIEvent",
    "MagnetCharge", "UpdateGimmick", "UpdateMiniGame", "AiJumpTarget", "ChargeAimPosition",
    "StickToObject", "ConvergenceProjectile", "GimmickEventSwitch", "KeyframeMotion",
    "UpdateAimPosition", "PlayerBehaviorEnd", "GamePlayFade", "ProjectileChangeShot",
    "DeadEyeOption", "ChangeGlobalMaterialParameter", "SendDangerAlert", "AdditiveEffect",
    "HousingControl", "WaitTargetArea", "IllusionEffect", "CharacterMeshEffect",
    "ChangeFocusActor", "FindLiftable", "MakeBuoyancyHole", "Escape", "EnableInspect",
    "InspectTarget", "NakMessage", "SetVisualEquipItem", "None", "FrontTextureHigh",
    "ShowCatchSpawnTarget", "RootBoneIK", "CheckSpaceRayCast", "MotionBlendingParam",
    "ShowGaugeUi", "WindForce", "RemoteCatchPullSwitch", "MaterialParameterUpdateSwitch",
    "ShowAIDialog", "ChildFrameEventSwitch", "PostCharacterScale",
)
MODEL_ATTACHMENT_SOCKET_KIND = FRAME_EVENT_KINDS.index("ModelAttachmentSocket")
#: u16 kind, u16, u16, u16 flags, u16 (0xFFFF shipped), 2 bytes of padding.
FRAME_EVENT_HEADER_SIZE = 12

#: Bytes per event, header included, for every kind the shipped 2.07 (1.0.0.3999) charts use.
#: Each kind has one size, and these sizes walk every frame-event and key-guide buffer to
#: their last byte. Kind 186 is new in 2.07 (`r0014_boat_lower.paac`, 16 bytes).
FRAME_EVENT_SIZES = {
    0: 16, 1: 16, 2: 16, 3: 16, 4: 108, 5: 52, 6: 16, 7: 316, 8: 16, 9: 44, 10: 84, 11: 272,
    12: 32, 13: 24, 14: 116, 15: 32, 17: 20, 18: 20, 19: 32, 20: 24, 21: 24, 22: 28, 23: 16,
    24: 12, 25: 252, 26: 24, 27: 16, 29: 20, 30: 16, 31: 12, 32: 16, 33: 16, 35: 24, 36: 16,
    37: 148, 38: 24, 39: 264, 40: 32, 41: 12, 42: 20, 43: 24, 44: 96, 45: 20, 46: 16, 47: 44,
    48: 56, 49: 20, 50: 28, 51: 48, 52: 12, 53: 56, 54: 24, 55: 56, 57: 360, 58: 60, 59: 368,
    61: 32, 62: 32, 63: 24, 64: 16, 65: 16, 66: 32, 67: 236, 68: 120, 69: 24, 70: 48, 71: 60,
    72: 40, 73: 16, 75: 60, 76: 76, 77: 20, 78: 28, 79: 40, 80: 32, 81: 20, 82: 72, 83: 16,
    84: 24, 85: 16, 87: 20, 89: 60, 91: 24, 92: 16, 93: 24, 94: 24, 95: 20, 96: 36, 97: 28,
    98: 28, 99: 68, 100: 20, 102: 28, 103: 52, 104: 36, 111: 16, 112: 20, 113: 596, 114: 340,
    115: 48, 116: 12, 117: 20, 118: 28, 121: 28, 122: 16, 123: 16, 124: 36, 125: 32, 126: 52,
    127: 24, 128: 44, 129: 36, 130: 24, 131: 220, 132: 36, 133: 40, 134: 16, 136: 44, 137: 32,
    138: 12, 139: 52, 140: 12, 141: 24, 144: 40, 145: 40, 146: 24, 147: 44, 148: 60, 149: 20,
    150: 28, 152: 68, 153: 12, 156: 188, 157: 20, 158: 12, 160: 16, 161: 68, 162: 84, 163: 76,
    164: 16, 165: 24, 166: 52, 167: 16, 168: 16, 170: 16, 171: 20, 173: 16, 174: 12, 176: 40,
    178: 16, 179: 24, 182: 20, 186: 16,
}
_FRAME_EVENT_SIZES_3840 = {
    **{kind: size for kind, size in FRAME_EVENT_SIZES.items() if kind != 186},
    7: 308, 11: 264, 25: 244, 39: 256, 113: 588,
}
_FRAME_EVENT_SIZES_3732 = {
    **{kind: size for kind, size in _FRAME_EVENT_SIZES_3840.items() if kind != 178},
    5: 44, 58: 64, 131: 216, 161: 56,
}
_FRAME_EVENT_SIZES_LEGACY = {**_FRAME_EVENT_SIZES_3732, 102: 24}
_FRAME_EVENT_SIZE_TABLES = (
    FRAME_EVENT_SIZES, _FRAME_EVENT_SIZES_3840, _FRAME_EVENT_SIZES_3732, _FRAME_EVENT_SIZES_LEGACY,
)

#: u16 string-table indices inside event payloads: kind -> ((role, byte offset, table), ...).
#: Each field indexes its table (or holds 0xFFFF) in every shipped event of its kind and
#: names plausible values there; the socket fields are also the placement studio's.
FRAME_EVENT_REFERENCES = {
    FRAME_EVENT_KINDS.index("ModelAttachmentSocket"): (("part", 20, 7), ("parent socket", 22, 6), ("child socket", 24, 6)),
    FRAME_EVENT_KINDS.index("Effect"): (("effect", 284, 3), ("bone", 290, 6)),
    FRAME_EVENT_KINDS.index("Prefab"): (("prefab", 12, 9), ("parent socket", 14, 6), ("child socket", 16, 6)),
    FRAME_EVENT_KINDS.index("ShowPart"): (("part", 12, 7),),
    FRAME_EVENT_KINDS.index("HidePart"): (("part", 12, 7),),
    FRAME_EVENT_KINDS.index("PlaySequencerConnectActor"): (("sequencer", 12, 8),),
}

#: u32 Wwise keys inside sound event payloads: kind -> ((role, byte offset, name kind), ...).
#: The keys are Pearl Abyss keys (`hashlittle(lower name, 0xC5EDE)`, the `.pasound` record
#: key), not Wwise ShortIDs. Measured 2026-11-25 on game 2.05 + dlc_01 across all 558 charts:
#: every nonzero value at each offset names a `.pasound` record of the listed kind (SoundEvent
#: +196: 7,379 of 7,396 events, the rest 0; VoiceSound +12 and +32: 1,731 of 1,731; KillSound
#: +12: 49 of 49; the state, game-parameter and switch offsets of SoundEvent: 12, 156, 20, 1).
#: No other u32 of these payloads names a record by key or by ShortID.
FRAME_EVENT_SOUND_KEYS = {
    FRAME_EVENT_KINDS.index("SoundEvent"): (
        ("event", 196, "event"),
        ("state group", 56, "state_group"), ("state", 76, "state"),
        ("second state group", 104, "state_group"), ("second state", 124, "state"),
        ("volume parameter", 152, "game_parameter"), ("filter parameter", 156, "game_parameter"),
        ("switch", 208, "switch"),
    ),
    FRAME_EVENT_KINDS.index("VoiceSound"): (("switch group", 12, "switch_group"), ("switch", 32, "switch")),
    FRAME_EVENT_KINDS.index("KillSound"): (("event", 12, "event"),),
}


#: Typed numeric fields of combat event payloads (Tier A): kind -> ((name, byte offset, code), ...).
#: Code "f" is an f32, "I" a u32. A slot is listed only when every value of every shipped event of
#: the kind agrees with its type (measured 2026-11-25 on game 2.05 + dlc_01, all 558 charts,
#: `tests/test_combat_payload_codecs.py` checks it again under `-m real_game`):
#: f32 slots hold 0, -0.0, +-FLT_MAX or finite values with |x| >= 1e-6 in every event and at least
#: 10 nonzero values; u32 slots hold values below 0x10000 or 0xFFFFFFFF. The Wwise keys of
#: `FRAME_EVENT_SOUND_KEYS` and the Attack/IllusionEffect ids are u32 too. Names say only the
#: type and offset: what each value does in game is not proven, so `FRAME_EVENT_FIELD_HINTS`
#: carries the inferred meanings separately. Every byte not listed stays as it was.
def _typed(*offsets: tuple[int, str]) -> tuple[tuple[str, int, str], ...]:
    return tuple((f"{'float' if code == 'f' else 'int'} +{offset}", offset, code) for offset, code in offsets)


_PROJECTILE_KIND = FRAME_EVENT_KINDS.index("Projectile")
_PROJECTILE_COMMON_VALUE_FIELDS = _typed(
    (24, "f"), (32, "I"), (48, "I"), (56, "f"), (60, "f"), (64, "f"), (68, "f"), (72, "f"), (76, "f"),
    (80, "f"), (84, "f"), (88, "f"), (92, "f"), (96, "f"), (100, "f"), (104, "f"), (108, "f"), (112, "f"),
    (116, "f"), (120, "f"), (124, "f"), (128, "f"), (132, "f"), (136, "f"), (140, "f"), (144, "f"),
    (156, "f"), (168, "f"), (176, "f"), (180, "f"), (184, "f"), (188, "f"), (192, "f"), (196, "f"),
    (216, "f"),
)
_PROJECTILE_VALUE_FIELDS_3840 = _PROJECTILE_COMMON_VALUE_FIELDS + _typed(
    (220, "f"), (224, "f"), (228, "f"), (232, "f"), (252, "I"), (300, "f"),
)

FRAME_EVENT_VALUE_FIELDS = {
    FRAME_EVENT_KINDS.index("Attack"): (("attack id", 12, "I"),),
    _PROJECTILE_KIND: _PROJECTILE_COMMON_VALUE_FIELDS + _typed(
        (228, "f"), (232, "f"), (236, "f"), (240, "f"), (244, "f"), (260, "I"),
        (308, "f")),  # 2.07 adds 8 bytes at +220 (+304 holds the shifted -0.000644 constant from +296)
    FRAME_EVENT_KINDS.index("SoundEvent"): tuple(
        (f"{role} key", offset, "I") for role, offset, _kind in FRAME_EVENT_SOUND_KEYS[FRAME_EVENT_KINDS.index("SoundEvent")]
    ) + _typed((96, "I"), (144, "I"), (172, "f"), (176, "f"), (192, "I"), (204, "f"), (212, "f")),
    # +228 holds one odd constant (660.76) where set, as defenceInfoArray +24 does: kept opaque
    FRAME_EVENT_KINDS.index("VoiceSound"): (("switch group key", 12, "I"), ("switch key", 32, "I"))
    + _typed((52, "I"), (100, "f"), (104, "f")),
    FRAME_EVENT_KINDS.index("TimeScale"): _typed((12, "f"), (16, "f"), (20, "f"), (24, "f"), (28, "I")),
    FRAME_EVENT_KINDS.index("CameraShake"): _typed((20, "f"), (24, "f"), (28, "f"), (32, "f"), (36, "f"),
                                                   (52, "f"), (56, "I")),
    FRAME_EVENT_KINDS.index("Rotate"): _typed((16, "f"), (20, "f"), (24, "f"), (32, "f"), (40, "f"), (44, "f"),
                                              (48, "f"), (52, "f")),
    FRAME_EVENT_KINDS.index("IllusionEffect"): (("illusion id", 12, "I"),)
    + _typed((16, "f"), (36, "f"), (40, "f"), (48, "f"), (72, "f"), (80, "f")),
}

#: Inferred meanings, for labels only (values read on shipped events; not proven in game).
FRAME_EVENT_FIELD_HINTS = {
    FRAME_EVENT_KINDS.index("TimeScale"): {"float +12": "time scale", "float +16": "end time scale",
                                           "float +20": "blend in (s)", "float +24": "length (s)"},
    FRAME_EVENT_KINDS.index("CameraShake"): {"float +20": "strength", "float +24": "frequency",
                                             "float +28": "length (s)"},
    FRAME_EVENT_KINDS.index("Rotate"): {"float +16": "angle (rad)"},
}

#: The header flags (u16 at +6) every shipped event of a typed kind carries. An event with other
#: flags may have another payload layout, so its fields are refused rather than guessed.
FRAME_EVENT_KNOWN_FLAGS = {
    FRAME_EVENT_KINDS.index("Attack"): frozenset({256, 257, 258, 288, 289, 290}),
    FRAME_EVENT_KINDS.index("Projectile"): frozenset({256, 257, 258, 288, 289, 290}),
    FRAME_EVENT_KINDS.index("SoundEvent"): frozenset({256, 257, 258, 288, 289, 290}),
    FRAME_EVENT_KINDS.index("VoiceSound"): frozenset({256, 258, 288, 290}),
    FRAME_EVENT_KINDS.index("TimeScale"): frozenset({256, 258, 288}),
    FRAME_EVENT_KINDS.index("CameraShake"): frozenset({256, 257, 258, 260, 261, 262, 272, 288, 292}),
    FRAME_EVENT_KINDS.index("Rotate"): frozenset({258}),
    FRAME_EVENT_KINDS.index("IllusionEffect"): frozenset({256, 258, 290}),
}
COMBAT_EVENT_KINDS = frozenset(FRAME_EVENT_VALUE_FIELDS)
FLT_MAX = struct.unpack("<f", struct.pack("<I", 0x7F7FFFFF))[0]

LAYOUT_CHART = "chart"
LAYOUT_COMMON_ACTION_INFO = "commonactioninfo"
LAYOUT_COMMON_ACTION_INFO_SERIALIZED = "commonactioninfo_serialized"


class ActionChartError(ValueError):
    """The bytes do not follow the chart grammar, or an edit is outside the proven scope."""


@dataclass(frozen=True, slots=True)
class ChartSpan:
    """A run of bytes with the member it belongs to. Spans tile the file."""

    name: str
    offset: int
    size: int
    item_size: int = 0
    count: int = 0
    explained: bool = True


@dataclass(frozen=True, slots=True)
class StringTable:
    index: int
    role: str
    offset: int
    size: int
    raw: tuple[bytes, ...]

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(_text(item) for item in self.raw)

    def value(self, index: int) -> str:
        if index == NO_INDEX or not 0 <= index < len(self.raw):
            return ""
        return _text(self.raw[index])


@dataclass(frozen=True, slots=True)
class FrameEventRef:
    offset: int
    begin: float
    end: float
    dword_offset: int
    sequence: int
    condition: int


@dataclass(frozen=True, slots=True)
class ChartArray:
    name: str
    offset: int
    count: int
    width: int


@dataclass(frozen=True, slots=True)
class AnimationInfo:
    index: int
    offset: int
    start_time: float
    end_time: float
    clip_index: int
    blend_index: int
    arrays: tuple[ChartArray, ...]
    events: tuple[FrameEventRef, ...]
    mask_part_index: int = NO_INDEX
    paired_lower_clip_index: int = NO_INDEX
    paired_lower_clip_hash: int = 0

    def array(self, name: str) -> ChartArray:
        for item in self.arrays:
            if item.name == name:
                return item
        raise KeyError(name)


_FRAME_TAG_NAMES = {12: "AttackCancel", 14: "Restart", 15: "MoveCancel", 16: "EvadeCancel", 25: "SitNormal"}


def frame_tag_type(animation: AnimationInfo, data: bytes, item: int) -> int:
    """Read the opaque ActionFrameTag ID without making it an editable timing field."""
    array = animation.array("frameTag")
    offset = array.offset + item * array.width
    if not 0 <= item < array.count or array.width != 12 or not 0 <= offset <= len(data) - 12:
        raise ActionChartError("Invalid frame tag record.")
    return struct.unpack_from("<I", data, offset + 8)[0]


def frame_tag_label(tag: int) -> str:
    name = _FRAME_TAG_NAMES.get(tag)
    return f"{name} ({tag})" if name else f"ID {tag}"


@dataclass(frozen=True, slots=True)
class ChartNode:
    index: int
    offset: int
    first_animation: int
    animation_count: int
    contents_group: int


@dataclass(frozen=True, slots=True)
class FrameEvent:
    """The fixed header of one event in a frame event buffer."""

    offset: int
    kind: int
    flags: int
    size: int = 0

    @property
    def kind_name(self) -> str:
        return FRAME_EVENT_KINDS[self.kind] if 0 <= self.kind < len(FRAME_EVENT_KINDS) else f"kind {self.kind}"


def _value_fields_for_event(kind: int, size: int = 0) -> tuple[tuple[str, int, str], ...]:
    if kind == _PROJECTILE_KIND and size == 308:
        return _PROJECTILE_VALUE_FIELDS_3840
    return FRAME_EVENT_VALUE_FIELDS.get(kind, ())


@dataclass(frozen=True, slots=True)
class ActionChart:
    layout: str
    size: int
    spans: tuple[ChartSpan, ...]
    tables: tuple[StringTable, ...] = ()
    animations: tuple[AnimationInfo, ...] = ()
    nodes: tuple[ChartNode, ...] = ()
    action_speed_rate: float = 1.0
    action_speed_rate_offset: int = -1
    end_behavior: bool = False
    npc_schedule: bool = False
    include_names: tuple[int, ...] = ()
    frame_event_buffer: Optional[ChartSpan] = None
    key_guide_event_buffer: Optional[ChartSpan] = None
    key_guide_events: tuple[FrameEventRef, ...] = ()
    child_events: tuple[FrameEventRef, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)
    #: Which game's AnimationInfo / ShareValue layout the chart was read with ("2.07", "2.06", "2.05", or "2.04").
    array_layout: str = "2.07"
    _record_spans: tuple[ChartSpan, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # A chart has thousands of animation spans. Only the chart-wide record
        # spans are needed for branch fields, which are read once per cell.
        object.__setattr__(self, "_record_spans", tuple(s for s in self.spans if s.name in CHART_RECORD_ARRAYS))

    @property
    def explained_bytes(self) -> int:
        return sum(span.size for span in self.spans if span.explained)

    @property
    def unexplained_spans(self) -> tuple[ChartSpan, ...]:
        return tuple(span for span in self.spans if not span.explained)

    def table(self, index: int) -> StringTable:
        return self.tables[index]

    def clip_name(self, animation: AnimationInfo) -> str:
        return self.tables[ANIMATION_TABLE].value(animation.clip_index) if self.tables else ""

    def blend_name(self, animation: AnimationInfo) -> str:
        return self.tables[BLEND_TABLE].value(animation.blend_index) if self.tables else ""

    def mask_part_name(self, animation: AnimationInfo) -> str:
        return self.tables[NAME_TABLE].value(animation.mask_part_index) if self.tables else ""

    def paired_lower_clip_name(self, animation: AnimationInfo) -> str:
        return self.tables[ANIMATION_TABLE].value(animation.paired_lower_clip_index) if self.tables else ""


def _text(raw: bytes) -> str:
    return raw[:-1].decode("utf-8", "replace") if raw.endswith(b"\0") else raw.decode("utf-8", "replace")


class _Stream:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.spans: list[ChartSpan] = []

    def take(self, size: int, name: str) -> bytes:
        if size < 0 or self.pos + size > len(self.data):
            raise ActionChartError(f"{name}: {size} bytes at offset {self.pos} run past the end ({len(self.data)} bytes)")
        start = self.pos
        self.pos += size
        return self.data[start:self.pos]

    def scalar(self, code: str, name: str):
        size = struct.calcsize("<" + code)
        start = self.pos
        value = struct.unpack("<" + code, self.take(size, name))[0]
        self.spans.append(ChartSpan(name, start, size))
        return value

    def records(self, count: int, width: int, name: str) -> int:
        start = self.pos
        self.take(count * width, name)
        if count * width:
            self.spans.append(ChartSpan(name, start, count * width, width, count))
        return start

    def counted(self, count_code: str, width: int, name: str) -> tuple[int, int]:
        count = self.scalar(count_code, name + " count")
        return self.records(count, width, name), count

    def strings(self, name: str, index: int = -1) -> StringTable:
        start = self.pos
        count = struct.unpack("<H", self.take(2, name))[0]
        raw = []
        for _ in range(count):
            length = self.take(1, name)[0]
            item = self.take(length, name)
            if not item or item[-1] != 0 or b"\0" in item[:-1]:
                raise ActionChartError(f"{name}: string at offset {self.pos - length} is not NUL-terminated")
            raw.append(item)
        self.spans.append(ChartSpan(name, start, self.pos - start, 0, count))
        role = ACTION_CHART_STRING_TABLES[index] if 0 <= index < len(ACTION_CHART_STRING_TABLES) else name
        return StringTable(index, role, start, self.pos - start, tuple(raw))

    def events(self, name: str) -> tuple[FrameEventRef, ...]:
        count = self.scalar("B", name + " count")
        start = self.records(count, FRAME_EVENT_INSTANCE_SIZE, name)
        refs = []
        for item in range(count):
            at = start + item * FRAME_EVENT_INSTANCE_SIZE
            begin, end, dword, sequence, condition = struct.unpack_from("<ffIII", self.data, at)
            refs.append(FrameEventRef(at, begin, end, dword, sequence, condition))
        return tuple(refs)


def _layout_for_path(virtual_path: str) -> str:
    name = PurePosixPath(str(virtual_path or "").replace("\\", "/")).name.lower()
    if name == "commonactioninfo_serialized.paac":
        return LAYOUT_COMMON_ACTION_INFO_SERIALIZED
    if name == "commonactioninfo.paac":
        return LAYOUT_COMMON_ACTION_INFO
    return LAYOUT_CHART


def action_chart_layout(virtual_path: str) -> str:
    """Which loader the game uses for a `.paac`, chosen by file name."""

    return _layout_for_path(virtual_path)


def decode_action_chart(data: bytes, *, virtual_path: str = "") -> ActionChart:
    """Decode a `.paac`. The file name picks the loader, as it does in the game."""

    data = bytes(data)
    layout = _layout_for_path(virtual_path)
    if layout == LAYOUT_COMMON_ACTION_INFO:
        return _decode_common_action_info(data)
    if layout == LAYOUT_COMMON_ACTION_INFO_SERIALIZED:
        return _decode_common_action_info_serialized(data)
    return _decode_chart(data)


def _decode_chart(data: bytes) -> ActionChart:
    """Read a chart in the current game's layout, else fall back to 2.05/2.04; report the current error."""

    first_error: Optional[ActionChartError] = None
    for name, arrays, has_share_value in _ARRAY_LAYOUTS:
        try:
            return _decode_chart_layout(data, arrays, name, has_share_value=has_share_value)
        except ActionChartError as error:
            first_error = first_error or error
    raise first_error


def _decode_chart_layout(data: bytes, animation_arrays, array_layout: str, *, has_share_value: bool = True) -> ActionChart:
    stream = _Stream(data)
    animations = []
    animation_count = stream.scalar("I", "animation count")
    if animation_count > len(data) // ANIMATION_HEADER_SIZE:
        raise ActionChartError(f"animation count {animation_count} cannot fit in {len(data)} bytes")
    for index in range(animation_count):
        header_at = stream.records(1, ANIMATION_HEADER_SIZE, "AnimationInfoData")
        header = data[header_at:header_at + ANIMATION_HEADER_SIZE]
        arrays = []
        for slot, (name, width) in enumerate(animation_arrays):
            count = header[0x72 + 4 * slot]
            arrays.append(ChartArray(name, stream.records(count, width, name), count, width))
        events = stream.events("_frameEventInstanceBuffer")
        for sequence, ref in enumerate(events):
            if ref.sequence != sequence:
                raise ActionChartError(f"animation {index}: frame event {sequence} carries sequence {ref.sequence}")
        start, end = struct.unpack_from("<ff", header, 0)
        paired_hash, = struct.unpack_from("<I", header, 0x1C)
        mask_part, = struct.unpack_from("<H", header, 0x46)
        clip, = struct.unpack_from("<H", header, 0x9C)
        paired_lower, = struct.unpack_from("<H", header, 0xA0)
        blend, = struct.unpack_from("<H", header, 0xA2)
        animations.append(AnimationInfo(
            index, header_at, start, end, clip, blend, tuple(arrays), events,
            mask_part, paired_lower, paired_hash,
        ))
    stream.counted("I", 8, "u64 list")
    stream.counted("I", 4, "u32 list A")
    stream.counted("I", 4, "u32 list B")
    tables = tuple(stream.strings(f"string table {index}", index) for index in range(len(ACTION_CHART_STRING_TABLES)))
    speed_at = stream.pos
    speed = stream.scalar("f", "ActionSpeedRate")
    stream.scalar("I", "u32 hash A")
    stream.scalar("I", "u32 hash B")
    stream.scalar("f", "f32 rate B")
    end_behavior = stream.scalar("B", "isEndBehaviorActionChart")
    npc_schedule = stream.scalar("B", "isNPCScheduleActionChart")
    if has_share_value:
        stream.strings("ShareValue string table")
        share_counts = struct.unpack("<10H", data[stream.pos:stream.pos + 20]) if stream.pos + 20 <= len(data) else ()
        stream.records(1, 20, "ShareValue CountInfo")
        if any(share_counts):
            raise ActionChartError(f"ShareValue sections {share_counts} are not decoded (every shipped chart has none)")
    count_info = stream.take(10, "CountInfo")
    stream.spans.append(ChartSpan("CountInfo", stream.pos - 10, 10))
    word_count, socket_count, include_count = count_info[0], count_info[2], count_info[4]
    node_count, list12_count = struct.unpack_from("<HH", count_info, 6)
    stream.records(word_count, 4, "u32 list (CountInfo)")
    stream.records(socket_count, 40, "DefaultSocket")
    include_at = stream.records(include_count, 2, "_includeActionChartNameStringTableIndices")
    include_names = struct.unpack_from(f"<{include_count}H", data, include_at) if include_count else ()
    node_at = stream.records(node_count, NODE_SIZE, "actionChart")
    stream.records(list12_count, 12, "actionChart list (12 bytes)")
    nodes = []
    for index in range(node_count):
        at = node_at + index * NODE_SIZE
        first, = struct.unpack_from("<I", data, at + 0x54)
        count, = struct.unpack_from("<H", data, at + 0xEE)
        group, = struct.unpack_from("<H", data, at + 0x112)
        if first + count > animation_count:
            raise ActionChartError(f"node {index} names animations {first}..{first + count} of {animation_count}")
        nodes.append(ChartNode(index, at, first, count, group))
    stream.counted("I", 1, "conditionInstanceArray bytecode")
    stream.counted("I", 2, "conditionInstanceArray indices")
    _, branch_count = stream.counted("I", 0x38, "branchInstanceArray")
    stream.counted("I", 8, "branchInstanceArray u64 list")
    stream.counted("I", 32, "branchInstanceArray records (32 bytes)")
    stream.counted("H", 0x1C, "keyGuideInstanceArray")
    stream.counted("I", 8, "keyGuideInstanceArray u64 list")
    key_at, key_size = stream.counted("I", 1, "_keyGuideFrameEventBuffer")
    key_events = stream.events("_keyGuideFrameEventInstanceBuffer")
    event_at, event_size = stream.counted("I", 1, "_frameEventBuffer")
    child_events = stream.events("_childFrameEventInstanceBuffer")
    stream.counted("I", 1, "_contentsGroupTable")
    if stream.pos != len(data):
        raise ActionChartError(f"{len(data) - stream.pos} bytes follow the last chart section")
    for animation in animations:
        for ref in animation.events:
            if ref.dword_offset * 4 + FRAME_EVENT_HEADER_SIZE > event_size:
                raise ActionChartError(f"animation {animation.index}: frame event offset {ref.dword_offset * 4} is outside the buffer")
    return ActionChart(
        layout=LAYOUT_CHART,
        size=len(data),
        spans=tuple(stream.spans),
        tables=tables,
        animations=tuple(animations),
        nodes=tuple(nodes),
        action_speed_rate=speed,
        action_speed_rate_offset=speed_at,
        end_behavior=bool(end_behavior),
        npc_schedule=bool(npc_schedule),
        include_names=tuple(include_names),
        frame_event_buffer=ChartSpan("_frameEventBuffer", event_at, event_size),
        key_guide_event_buffer=ChartSpan("_keyGuideFrameEventBuffer", key_at, key_size),
        key_guide_events=key_events,
        child_events=child_events,
        counts={
            "animations": animation_count,
            "nodes": node_count,
            "branches": branch_count,
            "frame events": sum(len(item.events) for item in animations),
            "sockets": socket_count,
            "included charts": include_count,
        },
        array_layout=array_layout,
    )


def _decode_common_action_info(data: bytes) -> ActionChart:
    stream = _Stream(data)
    for key_code, group in (("I", "action group A"), ("H", "action group B")):
        groups = stream.scalar("I", f"{group} count")
        for _ in range(groups):
            stream.scalar(key_code, f"{group} key")
            stream.counted("I", 0x58, f"{group} records")
    stream.counted("I", 1, "condition bytecode")
    stream.counted("I", 2, "condition indices")
    stream.counted("I", 1, "data buffer")
    table = stream.strings("string table", 0)
    if stream.pos != len(data):
        raise ActionChartError(f"{len(data) - stream.pos} bytes follow the last commonactioninfo section")
    return ActionChart(LAYOUT_COMMON_ACTION_INFO, len(data), tuple(stream.spans), tables=(table,))


def _decode_common_action_info_serialized(data: bytes) -> ActionChart:
    stream = _Stream(data)
    count = stream.scalar("I", "serialized entries")
    for _ in range(count):
        stream.counted("I", 1, "serialized entry")
        stream.records(1, 16, "serialized entry tail")
    stream.counted("I", 8, "u64 list")
    spans = list(stream.spans)
    if stream.pos < len(data):
        spans.append(ChartSpan("reflection stream (not decoded)", stream.pos, len(data) - stream.pos, explained=False))
    return ActionChart(LAYOUT_COMMON_ACTION_INFO_SERIALIZED, len(data), tuple(spans))


# --- frame events -------------------------------------------------------------------


@lru_cache(maxsize=2)
def _variable_event_size(data: bytes, buffer: ChartSpan) -> int:
    """Resolve the layout once per immutable chart copy during a before/after comparison."""
    try:
        return _event_sizes_for_buffer(data, buffer)[0].get(_PROJECTILE_KIND, 0)
    except ActionChartError:
        return 0


def frame_event_at(chart: ActionChart, data: bytes, ref: FrameEventRef) -> FrameEvent:
    buffer = chart.frame_event_buffer
    if buffer is None:
        raise ActionChartError("this chart has no frame event buffer")
    at = buffer.offset + ref.dword_offset * 4
    kind, _, _, flags = struct.unpack_from("<4H", data, at)
    size = 0
    if kind == _PROJECTILE_KIND and buffer.size:
        size = _variable_event_size(bytes(data), buffer)
    return FrameEvent(at, kind, flags, size)


@dataclass(frozen=True, slots=True)
class SocketEventPayload:
    """ModelAttachmentSocket payload: the 20 bytes after the 12-byte event header."""

    blend_time: float
    equipment_type: int
    part: int
    parent: int
    child: int
    mode: int
    all_parts: int
    disabled: int
    slot: int


def socket_event_payload(data: bytes, event: FrameEvent) -> SocketEventPayload:
    if event.kind != MODEL_ATTACHMENT_SOCKET_KIND:
        raise ActionChartError(f"event at {event.offset} is {event.kind_name}, not ModelAttachmentSocket")
    return SocketEventPayload(*struct.unpack_from("<fIHHHBBBb", data, event.offset + FRAME_EVENT_HEADER_SIZE))


def _walk_frame_events_with_sizes(data: bytes, buffer: ChartSpan, sizes: Mapping[int, int]) -> tuple[FrameEvent, ...]:
    events = []
    at = 0
    while at < buffer.size:
        kind, _, _, flags = struct.unpack_from("<4H", data, buffer.offset + at)
        size = sizes.get(kind)
        if size is None:
            raise ActionChartError(f"frame event kind {kind} at buffer offset {at} has no known size")
        events.append(FrameEvent(buffer.offset + at, kind, flags, size))
        at += size
    if at != buffer.size:
        raise ActionChartError(f"frame events run {at - buffer.size} bytes past their buffer")
    return tuple(events)


def _event_sizes_for_buffer(data: bytes, buffer: ChartSpan) -> tuple[Mapping[int, int], tuple[FrameEvent, ...]]:
    first_error: Optional[ActionChartError] = None
    for sizes in _FRAME_EVENT_SIZE_TABLES:
        try:
            return sizes, _walk_frame_events_with_sizes(data, buffer, sizes)
        except ActionChartError as error:
            first_error = first_error or error
    assert first_error is not None
    raise first_error


def walk_frame_events(data: bytes, buffer: ChartSpan) -> tuple[FrameEvent, ...]:
    """Every event in a frame-event buffer, in order, using `FRAME_EVENT_SIZES` or legacy fallbacks."""

    return _event_sizes_for_buffer(data, buffer)[1]


@dataclass(frozen=True, slots=True)
class EventReference:
    role: str
    table: int
    index: int
    value: str


def event_references(chart: ActionChart, data: bytes, event: FrameEvent) -> tuple[EventReference, ...]:
    """The string-table entries an event names, for the kinds in `FRAME_EVENT_REFERENCES`."""

    found = []
    for role, offset, table in FRAME_EVENT_REFERENCES.get(event.kind, ()):
        index, = struct.unpack_from("<H", data, event.offset + offset)
        found.append(EventReference(role, table, index, chart.tables[table].value(index)))
    return tuple(found)


@dataclass(frozen=True, slots=True)
class SoundKey:
    """One Wwise key a sound event carries (`FRAME_EVENT_SOUND_KEYS`); 0 means none."""

    role: str
    offset: int
    name_kind: str
    key: int


def event_sound_keys(data: bytes, event: FrameEvent) -> tuple[SoundKey, ...]:
    """The nonzero Wwise keys of a SoundEvent, VoiceSound or KillSound event, in table order."""

    found = []
    for role, offset, name_kind in FRAME_EVENT_SOUND_KEYS.get(event.kind, ()):
        key, = struct.unpack_from("<I", data, event.offset + offset)
        if key:
            found.append(SoundKey(role, offset, name_kind, key))
    return tuple(found)


def event_values(data: bytes, event: FrameEvent) -> tuple[tuple[str, object], ...]:
    """The typed fields of a combat event (`FRAME_EVENT_VALUE_FIELDS`), as (name, value)."""

    found = []
    for name, offset, code in _value_fields_for_event(event.kind, event.size):
        value, = struct.unpack_from("<" + code, data, event.offset + offset)
        found.append((name, value))
    return tuple(found)


def check_event_layout(event: FrameEvent) -> None:
    """Refuse an event whose kind has no typed layout or whose header flags no shipped event has."""

    known = FRAME_EVENT_KNOWN_FLAGS.get(event.kind)
    if known is None:
        raise ActionChartError(f"{event.kind_name} events have no typed fields")
    if event.flags not in known:
        raise ActionChartError(
            f"{event.kind_name} event at {event.offset} has header flags 0x{event.flags:04X}, which no shipped "
            f"event carries; its fields are not edited")


def _check_number(name: str, code: str, value: object) -> object:
    if code == "f":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) \
                or abs(float(value)) > FLT_MAX:
            raise ActionChartError(f"{name} takes a finite number")
        return float(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
        raise ActionChartError(f"{name} takes a whole number from 0 to 4294967295")
    return int(value)


def event_users(chart: ActionChart, ref: FrameEventRef) -> tuple[int, ...]:
    """Indices of the animations whose frame events point at the same event as `ref`."""

    return tuple(sorted({animation.index for animation in chart.animations
                         for other in animation.events if other.dword_offset == ref.dword_offset}))


# --- Tier B: structural edits ---------------------------------------------------------
#
# Measured on all 558 shipped charts (game 2.05 + dlc_01, 2026-11-25), and checked again by
# `check_chart_invariants` before and after every structural edit:
#   * the AnimationInfo header's 11 (u16 offset, u16 count) slots at +0x70: the offset is the
#     byte offset of the array from the first array (empty arrays included) and the count's
#     high byte is never set, so a count is 0..255;
#   * every byte of `_frameEventBuffer` belongs to an event that an animation or child
#     instance points at, and every instance points at an event start;
#   * every animation's instances are sorted by begin and carry their index as `sequence`;
#     every animation instance's condition is 0x1FFFF;
#   * no event payload holds a dword offset into the buffer or an instance index (the
#     `*Switch` kinds were checked; ChildFrameEventSwitch never ships), so moving events
#     only relocates the two instance lists.
# Windows (array records) are not ordered by start in 7,783 shipped animations, so a new
# record goes at the end of its array. New bytes always come from a template record or event
# of the same kind in the same chart. Branches are never inserted, deleted or duplicated:
# which node owns a branch record is decoded (see "Branch graph"), but a branch's target node
# and a set named by hash are matched at runtime against the charts the game loads with this
# one, so a change to the branch arrays cannot be shown to be safe from the file alone.

#: Arrays whose records are windows a structural edit may insert, duplicate or delete.
STRUCTURAL_WINDOW_ARRAYS = {
    "speed": "animationSpeedInfoArray",
    "parry": "justTimeFrameTagInfo",
    "defence": "defenceInfoArray",
}
BRANCH_STRUCTURE_REFUSAL = ("Combo branches cannot be inserted, deleted or duplicated: the game matches a "
                            "branch's target and shared branch sets by hash against the charts it loads "
                            "together, so such an edit cannot be proven safe from this chart alone.")
ANIMATION_CONDITION = 0x1FFFF
MAX_ARRAY_RECORDS = 255
MAX_FRAME_EVENTS = 255


def check_chart_invariants(chart: ActionChart, data: bytes) -> None:
    """Raise `ActionChartError` naming the first broken structural invariant (see above)."""

    if chart.layout != LAYOUT_CHART or chart.frame_event_buffer is None:
        raise ActionChartError("only standard charts have a structure to check")
    buffer = chart.frame_event_buffer
    events = walk_frame_events(data, buffer)
    starts = {(event.offset - buffer.offset) // 4 for event in events}
    refs = {ref.dword_offset for animation in chart.animations for ref in animation.events}
    refs |= {ref.dword_offset for ref in chart.child_events}
    if refs - starts:
        raise ActionChartError(f"instances point inside events at dwords {sorted(refs - starts)[:5]}")
    if starts - refs:
        raise ActionChartError(f"events at dwords {sorted(starts - refs)[:5]} are not used by any instance")
    for animation in chart.animations:
        header = animation.offset
        running = 0
        for slot, array in enumerate(animation.arrays):
            offset, count = struct.unpack_from("<HH", data, header + 0x70 + 4 * slot)
            if offset != running or count >> 8 or count != array.count:
                raise ActionChartError(f"animation {animation.index}: {array.name} header slot does not match its records")
            running += array.count * array.width
        begins = [ref.begin for ref in animation.events]
        if begins != sorted(begins):
            raise ActionChartError(f"animation {animation.index}: frame events are not in begin order")
        if any(ref.sequence != index for index, ref in enumerate(animation.events)):
            raise ActionChartError(f"animation {animation.index}: frame event sequences are not their indices")


def _animation_layout(chart: ActionChart, data: bytes, index: int) -> tuple[int, int, int]:
    """(first array byte, count byte offset, instances end) of one AnimationInfo."""

    animation = chart.animations[index]
    first = animation.offset + ANIMATION_HEADER_SIZE
    arrays = sum(array.count * array.width for array in animation.arrays)
    count_at = first + arrays
    return first, count_at, count_at + 1 + data[count_at] * FRAME_EVENT_INSTANCE_SIZE


def _structural(data: bytes, virtual_path: str) -> ActionChart:
    chart = _require_chart(data, virtual_path)
    check_chart_invariants(chart, data)
    return chart


def _finish(patched: bytes, virtual_path: str) -> bytes:
    after = _decode_chart(bytes(patched))
    check_chart_invariants(after, bytes(patched))
    return bytes(patched)


def _write_instances(data: bytearray, chart: ActionChart, animation: int, rows: Sequence[tuple]) -> bytearray:
    """Replace one animation's instance list with ``rows`` (begin, end, dword, condition), sorted."""

    rows = sorted(rows, key=lambda row: row[0])  # stable: equal begins keep their order
    if len(rows) > MAX_FRAME_EVENTS:
        raise ActionChartError(f"an animation holds at most {MAX_FRAME_EVENTS} frame events")
    _first, count_at, end = _animation_layout(chart, bytes(data), animation)
    block = bytes([len(rows)]) + b"".join(
        struct.pack("<ffIII", begin, finish, dword, sequence, condition)
        for sequence, (begin, finish, dword, condition) in enumerate(rows))
    return bytearray(bytes(data[:count_at]) + block + bytes(data[end:]))


def _rows(animation: AnimationInfo) -> list[tuple]:
    return [(ref.begin, ref.end, ref.dword_offset, ref.condition) for ref in animation.events]


#: Shipped frame events may begin a few frames before their animation (148 do, down to -0.433 s).
EARLIEST_EVENT_BEGIN = -1.0


def _check_time(name: str, value: float, *, instant_ok: bool = False, earliest: float = 0.0) -> float:
    value = float(value)
    if not math.isfinite(value) or not (earliest <= value <= 3600 or (instant_ok and value == -1)):
        raise ActionChartError(f"{name} must be between {earliest:g} and 3600 seconds"
                               + (" or -1 (instant)" if instant_ok else ""))
    return value


def insert_frame_event(data: bytes, animation: int, source_animation: int, source_item: int, *,
                       begin: Optional[float] = None, end: Optional[float] = None,
                       virtual_path: str = "") -> bytes:
    """Give ``animation`` a new frame event: a copy of event ``source_item`` of ``source_animation``.

    The event's bytes are appended to the frame event buffer (so no other event moves) and a
    new instance, timed ``begin``/``end`` (default: the source's), goes into the animation at
    its begin order. Duplicating an event within one animation is the same call.
    """

    data = bytes(data)
    chart = _structural(data, virtual_path)
    for index in (animation, source_animation):
        if not 0 <= index < len(chart.animations):
            raise ActionChartError(f"animation {index} does not exist")
    source = chart.animations[source_animation]
    if not 0 <= source_item < len(source.events):
        raise ActionChartError(f"animation {source_animation} has no frame event {source_item}")
    ref = source.events[source_item]
    event = frame_event_at(chart, data, ref)
    sizes, _ = _event_sizes_for_buffer(data, chart.frame_event_buffer)
    size = sizes.get(event.kind)
    if size is None:
        raise ActionChartError(f"{event.kind_name} events have no known size")
    begin = _check_time("begin", ref.begin if begin is None else begin, earliest=EARLIEST_EVENT_BEGIN)
    end = _check_time("end", ref.end if end is None else end, instant_ok=True)
    if end != -1 and end < begin:
        raise ActionChartError("the new frame event would end before it begins")
    buffer = chart.frame_event_buffer
    tail = buffer.offset + buffer.size
    patched = bytearray(data[:tail] + data[event.offset:event.offset + size] + data[tail:])
    struct.pack_into("<I", patched, buffer.offset - 4, buffer.size + size)
    moved = _decode_chart(bytes(patched))
    rows = _rows(moved.animations[animation]) + [(begin, end, buffer.size // 4, ref.condition)]
    return _finish(_write_instances(patched, moved, animation, rows), virtual_path)


def duplicate_frame_event(data: bytes, animation: int, item: int, *, begin: Optional[float] = None,
                          end: Optional[float] = None, virtual_path: str = "") -> bytes:
    return insert_frame_event(data, animation, animation, item, begin=begin, end=end, virtual_path=virtual_path)


def delete_frame_event(data: bytes, animation: int, item: int, *, virtual_path: str = "") -> bytes:
    """Take frame event ``item`` out of ``animation``; its bytes go too when nothing else uses them.

    Removing an event's bytes moves every later event down by its size, so every animation and
    child instance pointing past it is relocated by the same number of dwords.
    """

    data = bytes(data)
    chart = _structural(data, virtual_path)
    if not 0 <= animation < len(chart.animations):
        raise ActionChartError(f"animation {animation} does not exist")
    info = chart.animations[animation]
    if not 0 <= item < len(info.events):
        raise ActionChartError(f"animation {animation} has no frame event {item}")
    dword = info.events[item].dword_offset
    rows = _rows(info)
    del rows[item]
    patched = _write_instances(bytearray(data), chart, animation, rows)
    chart = _decode_chart(bytes(patched))
    users = sum(1 for a in chart.animations for ref in a.events if ref.dword_offset == dword)
    users += sum(1 for ref in chart.child_events if ref.dword_offset == dword)
    if users:
        return _finish(patched, virtual_path)
    buffer = chart.frame_event_buffer
    at = buffer.offset + dword * 4
    kind, = struct.unpack_from("<H", patched, at)
    sizes, _ = _event_sizes_for_buffer(bytes(patched), buffer)
    size = sizes[kind]
    shift = size // 4
    # Relocate before cutting, while every instance is still where the decoder found it.
    for other in chart.animations:
        for ref in other.events:
            if ref.dword_offset > dword:
                struct.pack_into("<I", patched, ref.offset + 8, ref.dword_offset - shift)
    for ref in chart.child_events:
        if ref.dword_offset > dword:
            struct.pack_into("<I", patched, ref.offset + 8, ref.dword_offset - shift)
    struct.pack_into("<I", patched, buffer.offset - 4, buffer.size - size)
    patched = patched[:at] + patched[at + size:]
    return _finish(patched, virtual_path)


def _window_array(name: str) -> str:
    array = STRUCTURAL_WINDOW_ARRAYS.get(name, name if name in STRUCTURAL_WINDOW_ARRAYS.values() else "")
    if not array:
        if name in REFUSED_ARRAYS:
            raise ActionChartError(f"{name}: {REFUSED_ARRAYS[name]}")
        raise ActionChartError(f"{name!r} is not a window array; windows are {', '.join(STRUCTURAL_WINDOW_ARRAYS)}")
    return array


def _set_array_count(data: bytearray, chart: ActionChart, animation: int, array_name: str, delta: int) -> None:
    info = chart.animations[animation]
    names = [array.name for array in info.arrays]
    slot = names.index(array_name)
    width = info.arrays[slot].width
    count = info.arrays[slot].count + delta
    if not 0 <= count <= MAX_ARRAY_RECORDS:
        raise ActionChartError(f"an animation holds at most {MAX_ARRAY_RECORDS} {array_name} records")
    struct.pack_into("<H", data, info.offset + 0x72 + 4 * slot, count)
    for later in range(slot + 1, len(info.arrays)):
        offset, = struct.unpack_from("<H", data, info.offset + 0x70 + 4 * later)
        struct.pack_into("<H", data, info.offset + 0x70 + 4 * later, offset + delta * width)


def insert_window(data: bytes, animation: int, window: str, source_animation: int, source_item: int, *,
                  start: Optional[float] = None, end: Optional[float] = None, virtual_path: str = "") -> bytes:
    """Give ``animation`` a new window record: a copy of record ``source_item`` of ``source_animation``.

    The record goes at the end of its array (shipped windows are not kept in start order); the
    header's count for that array grows by one and every later array's offset by its width.
    """

    data = bytes(data)
    array_name = _window_array(window)
    chart = _structural(data, virtual_path)
    for index in (animation, source_animation):
        if not 0 <= index < len(chart.animations):
            raise ActionChartError(f"animation {index} does not exist")
    source = chart.animations[source_animation].array(array_name)
    if not 0 <= source_item < source.count:
        raise ActionChartError(f"animation {source_animation} has no {array_name} record {source_item}")
    record = bytearray(data[source.offset + source_item * source.width:source.offset + (source_item + 1) * source.width])
    old_start, old_end = struct.unpack_from("<ff", record, 0)
    start = _check_time("start", old_start if start is None else start)
    end = _check_time("end", old_end if end is None else end)
    if end < start and array_name != "defenceInfoArray":
        raise ActionChartError("the new window would end before it starts")
    struct.pack_into("<ff", record, 0, start, end)
    target = chart.animations[animation].array(array_name)
    at = target.offset + target.count * target.width
    patched = bytearray(data[:at] + bytes(record) + data[at:])
    _set_array_count(patched, chart, animation, array_name, +1)
    return _finish(patched, virtual_path)


def duplicate_window(data: bytes, animation: int, window: str, item: int, *, start: Optional[float] = None,
                     end: Optional[float] = None, virtual_path: str = "") -> bytes:
    return insert_window(data, animation, window, animation, item, start=start, end=end, virtual_path=virtual_path)


def delete_window(data: bytes, animation: int, window: str, item: int, *, virtual_path: str = "") -> bytes:
    data = bytes(data)
    array_name = _window_array(window)
    chart = _structural(data, virtual_path)
    if not 0 <= animation < len(chart.animations):
        raise ActionChartError(f"animation {animation} does not exist")
    array = chart.animations[animation].array(array_name)
    if not 0 <= item < array.count:
        raise ActionChartError(f"animation {animation} has no {array_name} record {item}")
    at = array.offset + item * array.width
    patched = bytearray(data[:at] + data[at + array.width:])
    _set_array_count(patched, chart, animation, array_name, -1)
    return _finish(patched, virtual_path)


def insert_branch(*_args, **_kwargs) -> bytes:
    raise ActionChartError(BRANCH_STRUCTURE_REFUSAL)


def delete_branch(*_args, **_kwargs) -> bytes:
    raise ActionChartError(BRANCH_STRUCTURE_REFUSAL)


def duplicate_branch(*_args, **_kwargs) -> bytes:
    raise ActionChartError(BRANCH_STRUCTURE_REFUSAL)


def chart_canonical(chart: ActionChart, data: bytes) -> dict:
    """What a chart says, without where it says it: for checking that an edit changed only its target.

    Per animation: the header outside the array table, each array's records, and each instance
    as (begin, end, condition, the bytes of the event it points at). Every other section by name.
    """

    buffer = chart.frame_event_buffer
    size_table, events = _event_sizes_for_buffer(data, buffer)
    sizes = {event.offset: size_table[event.kind] for event in events}
    animations = []
    for info in chart.animations:
        header = data[info.offset:info.offset + ANIMATION_HEADER_SIZE]
        arrays = {array.name: tuple(data[array.offset + i * array.width:array.offset + (i + 1) * array.width]
                                    for i in range(array.count)) for array in info.arrays}
        events = []
        for ref in info.events:
            at = buffer.offset + ref.dword_offset * 4
            events.append((ref.begin, ref.end, ref.condition, data[at:at + sizes[at]]))
        animations.append((header[:0x70] + header[0x9C:], arrays, tuple(events)))
    child = []
    for ref in chart.child_events:
        at = buffer.offset + ref.dword_offset * 4
        child.append((ref.begin, ref.end, ref.sequence, ref.condition, data[at:at + sizes[at]]))
    # The counts in front of the instance lists and the buffer follow from what is compared above.
    skip = {"AnimationInfoData", "_frameEventBuffer", "_frameEventInstanceBuffer", "_childFrameEventInstanceBuffer",
            "_frameEventBuffer count", "_frameEventInstanceBuffer count", "animation count",
            *(name for name, _width in ANIMATION_ARRAYS)}
    others = {}
    for span in chart.spans:
        if span.name in skip or span.name.endswith("InfoArray") or span.name in ("frameTag", "justTimeFrameTagInfo"):
            continue
        others.setdefault(span.name, []).append(data[span.offset:span.offset + span.size])
    return {"animations": animations, "child": tuple(child), "others": {k: tuple(v) for k, v in others.items()}}


# --- descriptor -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionPackage:
    name: str
    main_chart: str
    main_slot: str
    sub_packages: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class ActionPackageDescription:
    strings: tuple[str, ...]
    packages: tuple[ActionPackage, ...]


def decode_action_package_description(data: bytes) -> ActionPackageDescription:
    """`.paacdesc`: string table, u32 packages, u32 subs, packages x 10, subs x 4.

    A package is (u16 sub count, u16 first sub, u16 main chart, u16 main slot, u16 name)
    and a sub-package (u16 chart, u16 slot name), all string indices.
    """

    stream = _Stream(bytes(data))
    table = stream.strings("string table")
    package_count = stream.scalar("I", "package count")
    sub_count = stream.scalar("I", "sub-package count")
    package_at = stream.records(package_count, 10, "packageDesctionDataArray")
    sub_at = stream.records(sub_count, 4, "subPackageInstanceArray")
    if stream.pos != len(stream.data):
        raise ActionChartError(f"{len(stream.data) - stream.pos} bytes follow the descriptor")

    def text(index: int) -> str:
        if index >= len(table.raw):
            raise ActionChartError(f"descriptor string index {index} is out of range")
        return _text(table.raw[index])

    subs = [struct.unpack_from("<2H", stream.data, sub_at + 4 * item) for item in range(sub_count)]
    packages = []
    for item in range(package_count):
        count, first, chart, slot, name = struct.unpack_from("<5H", stream.data, package_at + 10 * item)
        if first + count > sub_count:
            raise ActionChartError(f"package {item} names sub-packages {first}..{first + count} of {sub_count}")
        packages.append(ActionPackage(
            text(name), text(chart), text(slot),
            tuple((text(subs[index][1]), text(subs[index][0])) for index in range(first, first + count)),
        ))
    return ActionPackageDescription(table.values, tuple(packages))


# --- writes -------------------------------------------------------------------------


def _encode_strings(raw: Sequence[bytes]) -> bytes:
    if len(raw) > 0xFFFF:
        raise ActionChartError("a string table holds at most 65,535 strings")
    out = bytearray(struct.pack("<H", len(raw)))
    for item in raw:
        out.append(len(item))
        out += item
    return bytes(out)


def _encode_value(value: str) -> bytes:
    text = str(value)
    if not text or not all(" " <= char <= "~" for char in text):
        raise ActionChartError(f"chart strings must be printable ASCII and not empty: {value!r}")
    encoded = text.encode("ascii") + b"\0"
    if len(encoded) > MAX_STRING_BYTES + 1:
        raise ActionChartError(f"chart strings hold at most {MAX_STRING_BYTES} characters: {value!r}")
    return encoded


def _require_chart(data: bytes, virtual_path: str = "") -> ActionChart:
    if _layout_for_path(virtual_path) != LAYOUT_CHART:
        raise ActionChartError("only standard action charts can be edited, not the commonactioninfo tables")
    return _decode_chart(bytes(data))


def _rewrite_table(data: bytes, chart: ActionChart, table: int, raw: Sequence[bytes]) -> bytes:
    """Splice a rebuilt string table in and prove nothing else changed but its position."""

    source = chart.tables[table]
    rebuilt = _encode_strings(raw)
    start, end = source.offset, source.offset + source.size
    patched = data[:start] + rebuilt + data[end:]
    after = _decode_chart(patched)
    if patched[:start] != data[:start] or patched[start + len(rebuilt):] != data[end:]:
        raise ActionChartError("bytes outside the string table changed")
    if after.tables[table].raw != tuple(raw):
        raise ActionChartError("the rebuilt string table does not read back")
    before_shape = [(span.name, span.size) for span in chart.spans if span.offset != start]
    after_shape = [(span.name, span.size) for span in after.spans if span.offset != start]
    if before_shape != after_shape:
        raise ActionChartError("the chart's sections changed shape after the edit")
    return patched


def replace_chart_strings(data: bytes, table: int, replacements: Mapping[int, str], *, virtual_path: str = "") -> bytes:
    """Rewrite entries of one string table at any length.

    The table is rebuilt and spliced in; every other byte moves as one block. The
    result must decode with the same sections, and every byte outside the table must
    match the original, or the edit is refused. A rewritten entry changes every
    record that names it; `set_animation_resources` and `apply_event_edits` change one.
    """

    data = bytes(data)
    chart = _require_chart(data, virtual_path)
    if not 0 <= table < len(chart.tables):
        raise ActionChartError(f"string table {table} does not exist")
    raw = list(chart.tables[table].raw)
    for index, value in replacements.items():
        if not 0 <= index < len(raw):
            raise ActionChartError(f"string table {table} has no entry {index}")
        raw[index] = _encode_value(value)
    return _rewrite_table(data, chart, table, raw)


def _string_index(data: bytes, chart: ActionChart, table: int, value: str) -> tuple[bytes, ActionChart, int]:
    """The index of `value` in `table`, appended at the end when the table lacks it.

    Appending leaves every existing index where it was, so no other record moves.
    An empty value means "none" (0xFFFF).
    """

    if value == "":
        return data, chart, NO_INDEX
    encoded = _encode_value(value)
    raw = chart.tables[table].raw
    if encoded in raw:
        return data, chart, raw.index(encoded)
    if len(raw) >= NO_INDEX:
        raise ActionChartError(f"string table {table} is full")
    patched = _rewrite_table(data, chart, table, list(raw) + [encoded])
    return patched, _decode_chart(patched), len(raw)


def _patch_fields(data: bytes, chart: ActionChart, fields: Sequence[tuple[int, str, object]]) -> bytes:
    """Write fixed-size values in place and prove only those bytes changed."""

    buffer = bytearray(data)
    allowed = bytearray(len(data))
    for at, code, value in fields:
        size = struct.calcsize("<" + code)
        struct.pack_into("<" + code, buffer, at, value)
        allowed[at:at + size] = b"\1" * size
    patched = bytes(buffer)
    for index, (left, right) in enumerate(zip(data, patched)):
        if left != right and not allowed[index]:
            raise ActionChartError(f"byte {index} changed outside the edited fields")
    after = _decode_chart(patched)
    if [(span.name, span.offset, span.size) for span in after.spans] != [(span.name, span.offset, span.size) for span in chart.spans]:
        raise ActionChartError("the chart's sections changed after a field edit")
    return patched


def paired_lower_clip_hash(clip: str) -> int:
    """Pearl Abyss key (`hashlittle("character/motion/" + clip, 0xC5EDE)`) for a paired lower clip."""

    text = str(clip or "").strip().replace("\\", "/").lstrip("/")
    if not text:
        return 0
    _encode_value(text)
    full = text if text.lower().startswith(PAIRED_LOWER_CLIP_PREFIX) else PAIRED_LOWER_CLIP_PREFIX + text
    return hashlittle(full.encode("ascii"), PAIRED_LOWER_CLIP_HASH_SEED)


def set_animation_resources(
    data: bytes,
    animation: int,
    *,
    clip: Optional[str] = None,
    blend: Optional[str] = None,
    mask_part: Optional[str] = None,
    paired_lower_clip: Optional[str] = None,
    virtual_path: str = "",
) -> bytes:
    """Point one animation at another clip, blend space, body mask, or paired lower clip.

    A path or name the chart does not hold yet is appended to its table. Empty string
    clears the optional field (`0xFFFF`, plus `0` for the paired lower clip hash).
    The header carries the clip index twice (+0x9C and +0x9E); both are written.
    """

    data = bytes(data)
    chart = _require_chart(data, virtual_path)
    if not 0 <= animation < len(chart.animations):
        raise ActionChartError(f"animation {animation} does not exist")
    fields: list[tuple[int, str, object]] = []
    if clip is not None:
        if clip == "":
            raise ActionChartError("an animation needs a clip")
        data, chart, index = _string_index(data, chart, ANIMATION_TABLE, clip)
        at = chart.animations[animation].offset
        fields += [(at + 0x9C, "H", index), (at + 0x9E, "H", index)]
    if blend is not None:
        data, chart, index = _string_index(data, chart, BLEND_TABLE, blend)
        fields.append((chart.animations[animation].offset + 0xA2, "H", index))
    if mask_part is not None:
        data, chart, index = _string_index(data, chart, NAME_TABLE, mask_part)
        fields.append((chart.animations[animation].offset + 0x46, "H", index))
    if paired_lower_clip is not None:
        if paired_lower_clip == "":
            at = chart.animations[animation].offset
            fields += [(at + 0xA0, "H", NO_INDEX), (at + 0x1C, "I", 0)]
        else:
            data, chart, index = _string_index(data, chart, ANIMATION_TABLE, paired_lower_clip)
            at = chart.animations[animation].offset
            fields += [(at + 0xA0, "H", index), (at + 0x1C, "I", paired_lower_clip_hash(paired_lower_clip))]
    return _patch_fields(data, chart, fields) if fields else data


#: Socket event payload fields that are not string references: name -> (offset, code).
_SOCKET_VALUE_FIELDS = {"mode": (26, "B"), "blend time": (12, "f")}


@dataclass(frozen=True, slots=True)
class EventEdit:
    """Set one field of the event an animation's frame event points at.

    `field` is a reference role from `FRAME_EVENT_REFERENCES` (value: a string, "" for
    none), on ModelAttachmentSocket events "mode" (0 In, 1 Out, 2 explicit sockets) or
    "blend time" (seconds), or on combat events a name from `FRAME_EVENT_VALUE_FIELDS`
    (a number; the event's header flags must be ones the shipped charts use).
    """

    animation: int
    event: int
    field: str
    value: object


def event_edit_fields(kind: int) -> tuple[str, ...]:
    roles = tuple(role for role, _offset, _table in FRAME_EVENT_REFERENCES.get(kind, ()))
    values = tuple(name for name, _offset, _code in FRAME_EVENT_VALUE_FIELDS.get(kind, ()))
    return roles + (tuple(_SOCKET_VALUE_FIELDS) if kind == MODEL_ATTACHMENT_SOCKET_KIND else ()) + values


def _instances(chart: ActionChart, dword: int) -> int:
    return sum(1 for animation in chart.animations for ref in animation.events if ref.dword_offset == dword) + sum(
        1 for ref in chart.child_events if ref.dword_offset == dword)


def _copy_event(data: bytes, chart: ActionChart, animation: int, event: int) -> tuple[bytes, ActionChart]:
    """Give one animation its own copy of a shared event, appended to the buffer."""

    buffer = chart.frame_event_buffer
    ref = chart.animations[animation].events[event]
    source = frame_event_at(chart, data, ref)
    sizes, _ = _event_sizes_for_buffer(data, buffer)
    size = sizes.get(source.kind)
    if size is None:
        raise ActionChartError(f"{source.kind_name} events have no known size, so one cannot be copied")
    end = buffer.offset + buffer.size
    patched = bytearray(data[:end] + data[source.offset:source.offset + size] + data[end:])
    struct.pack_into("<I", patched, buffer.offset - 4, buffer.size + size)
    struct.pack_into("<I", patched, ref.offset + 8, buffer.size // 4)
    patched = bytes(patched)
    changed = set(range(buffer.offset - 4, buffer.offset)) | set(range(ref.offset + 8, ref.offset + 12))
    if any(patched[index] != data[index] for index in range(end) if index not in changed) or patched[end + size:] != data[end:]:
        raise ActionChartError("copying the event changed other bytes")
    after = _decode_chart(patched)
    walk_frame_events(patched, after.frame_event_buffer)
    return patched, after


def apply_event_edits(data: bytes, edits: Iterable[EventEdit], *, only_this_animation: bool = True,
                      virtual_path: str = "") -> bytes:
    """Edit event payloads in place.

    Events are shared between animations (816,918 frame events point at 71,553 events
    in the shipped charts), so by default an edited event that other frame events also
    use is first copied for this animation alone. With `only_this_animation=False`
    every user of the event sees the change.
    """

    data = bytes(data)
    chart = _require_chart(data, virtual_path)
    for edit in edits:
        if not 0 <= edit.animation < len(chart.animations):
            raise ActionChartError(f"animation {edit.animation} does not exist")
        animation = chart.animations[edit.animation]
        if not 0 <= edit.event < len(animation.events):
            raise ActionChartError(f"animation {edit.animation} has no frame event {edit.event}")
        event = frame_event_at(chart, data, animation.events[edit.event])
        roles = {role: (offset, table) for role, offset, table in FRAME_EVENT_REFERENCES.get(event.kind, ())}
        typed = {name: (offset, code) for name, offset, code in _value_fields_for_event(event.kind, event.size)}
        if edit.field in typed:
            check_event_layout(event)
            offset, code = typed[edit.field]
            value = _check_number(edit.field, code, edit.value)
        elif edit.field in roles:
            if not isinstance(edit.value, str):
                raise ActionChartError(f"{edit.field} takes a name")
            offset, table = roles[edit.field]
            data, chart, value = _string_index(data, chart, table, edit.value)
            code = "H"
        elif event.kind == MODEL_ATTACHMENT_SOCKET_KIND and edit.field in _SOCKET_VALUE_FIELDS:
            offset, code = _SOCKET_VALUE_FIELDS[edit.field]
            value = edit.value
            if edit.field == "mode" and value not in (0, 1, 2):
                raise ActionChartError("socket mode must be 0 (In), 1 (Out) or 2 (explicit sockets)")
            if edit.field == "blend time" and not (
                    isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 60):
                raise ActionChartError("socket blend time must be between 0 and 60 seconds")
        else:
            raise ActionChartError(f"{event.kind_name} events have no editable field {edit.field!r}")
        ref = chart.animations[edit.animation].events[edit.event]
        if only_this_animation and _instances(chart, ref.dword_offset) > 1:
            data, chart = _copy_event(data, chart, edit.animation, edit.event)
            ref = chart.animations[edit.animation].events[edit.event]
        at = frame_event_at(chart, data, ref).offset
        data = _patch_fields(data, chart, [(at + offset, code, value)])
        chart = _decode_chart(data)
    return data


def retarget_chart_string(data: bytes, table: int, old: str, new: str, *, virtual_path: str = "") -> tuple[bytes, int]:
    """Replace every entry of `table` equal to `old` with `new`. Returns (bytes, count)."""

    chart = _require_chart(data, virtual_path)
    if not 0 <= table < len(chart.tables):
        raise ActionChartError(f"string table {table} does not exist")
    hits = {index: new for index, value in enumerate(chart.tables[table].values) if value == old}
    if not hits:
        raise ActionChartError(f"string table {table} ({chart.tables[table].role}) has no entry {old!r}")
    return replace_chart_strings(data, table, hits, virtual_path=virtual_path), len(hits)


def retarget_animation(data: bytes, old: str, new: str, *, virtual_path: str = "") -> tuple[bytes, int]:
    """Point every use of clip `old` at clip `new`; paths are as the chart stores them."""

    return retarget_chart_string(data, ANIMATION_TABLE, old, new, virtual_path=virtual_path)


#: Values that may be edited in place: field -> (record, byte offset, kind).
#: Times are seconds; the start/end pair of AnimationInfoData matches the clip's
#: `.paa` duration on every sampled clip, and the other pairs share that shape.
EDITABLE_CHART_FIELDS = {
    "chart.action_speed_rate": ("chart", 0, "rate"),
    "animation.start_time": ("animation", 0x00, "time"),
    "animation.end_time": ("animation", 0x04, "time"),
    "speed.start_time": ("animationSpeedInfoArray", 0x00, "time"),
    "speed.end_time": ("animationSpeedInfoArray", 0x04, "time"),
    "speed.rate": ("animationSpeedInfoArray", 0x08, "rate"),
    "frame_tag.start_time": ("frameTag", 0x00, "time"),
    "frame_tag.end_time": ("frameTag", 0x04, "time"),
    "just_time.start_time": ("justTimeFrameTagInfo", 0x00, "time"),
    "just_time.end_time": ("justTimeFrameTagInfo", 0x04, "time"),
    "event.begin": ("event", 0x00, "time"),
    "event.end": ("event", 0x04, "event_end"),
    # Tier A combat arrays (2026-11-25). Every listed slot holds its type in every shipped record
    # (`tests/test_combat_payload_codecs.py`, `-m real_game`); the other bytes of a record are kept
    # as they are. "number" is any finite f32, "int" a u32. Meanings past start/end are inferred.
    "defence.start_time": ("defenceInfoArray", 0x00, "time"),
    "defence.end_time": ("defenceInfoArray", 0x04, "time"),
    "defence.type": ("defenceInfoArray", 0x08, "int"),
    "defence.angle_min": ("defenceInfoArray", 0x0C, "number"),
    "defence.angle_max": ("defenceInfoArray", 0x10, "number"),
    "on_hit.start_time": ("onHitEventInfoArray", 0x00, "time"),
    "on_hit.end_time": ("onHitEventInfoArray", 0x04, "time"),
    "move_speed.start_time": ("moveSpeedInfoArray", 0x00, "time"),
    "move_speed.end_time": ("moveSpeedInfoArray", 0x04, "time"),
    **{f"move_speed.float_{offset}": ("moveSpeedInfoArray", offset, "number")
       for offset in (20, 24, 28, 32, 36, 40, 44, 48, 52, 72, 76, 80, 84, 92)},
    # branchInstanceArray (0x38 records) and its 32-byte records are chart-wide: `item` is the
    # record index. +4/+8 of a 32-byte record are the [start, end) window the game tests a
    # branch against (+8 is FLT_MAX for "to the end"); the record belongs to a node (see
    # "Branch graph"), so the window applies to every animation of that node.
    "branch.float_0": ("branchInstanceArray", 0x00, "number"),
    "branch.float_8": ("branchInstanceArray", 0x08, "number"),
    "branch.float_12": ("branchInstanceArray", 0x0C, "number"),
    "branch.target_hash": ("branchInstanceArray", 0x14, "int"),
    "branch.second_target_hash": ("branchInstanceArray", 0x18, "int"),
    "branch.int_52": ("branchInstanceArray", 0x34, "int"),
    "branch_window.start_time": ("branchInstanceArray records (32 bytes)", 0x04, "number"),
    "branch_window.end_time": ("branchInstanceArray records (32 bytes)", 0x08, "number"),
    "branch_window.int_20": ("branchInstanceArray records (32 bytes)", 0x14, "int"),
}
#: Chart-wide record arrays (a section of the chart, not of one animation): name -> record width.
CHART_RECORD_ARRAYS = {"branchInstanceArray": 0x38, "branchInstanceArray records (32 bytes)": 32}
#: Arrays with no editable field, and why. StumbleOnHitInfoArray has no record in any shipped
#: chart, so nothing about its 12 bytes is known.
REFUSED_ARRAYS = {"StumbleOnHitInfoArray": "no shipped chart has a StumbleOnHitInfo record, so its fields are unknown"}
_PAIRS = {
    "animation": (0x00, 0x04),
    "animationSpeedInfoArray": (0x00, 0x04),
    "frameTag": (0x00, 0x04),
    "justTimeFrameTagInfo": (0x00, 0x04),
    # Not defenceInfoArray: 15 of its 19,818 shipped records end before they start (most with an
    # end of 0), so +0/+4 is not held to an order there.
    "onHitEventInfoArray": (0x00, 0x04),
    "moveSpeedInfoArray": (0x00, 0x04),
}


@dataclass(frozen=True, slots=True)
class ChartValueEdit:
    field: str
    value: float
    animation: int = 0
    item: int = 0


def _edit_offset(chart: ActionChart, edit: ChartValueEdit) -> tuple[int, str, int]:
    if edit.field not in EDITABLE_CHART_FIELDS:
        raise ActionChartError(f"{edit.field!r} is not an editable chart field")
    record, offset, kind = EDITABLE_CHART_FIELDS[edit.field]
    if record == "chart":
        return chart.action_speed_rate_offset, kind, -1
    if record in CHART_RECORD_ARRAYS:
        if not 0 <= edit.item < chart_record_count(chart, record):
            raise ActionChartError(f"the chart has no {record} entry {edit.item}")
        base = chart_record_span(chart, record).offset + edit.item * CHART_RECORD_ARRAYS[record]
        return base + offset, kind, base
    if not 0 <= edit.animation < len(chart.animations):
        raise ActionChartError(f"animation {edit.animation} does not exist")
    animation = chart.animations[edit.animation]
    if record == "animation":
        return animation.offset + offset, kind, animation.offset
    if record == "event":
        if not 0 <= edit.item < len(animation.events):
            raise ActionChartError(f"animation {edit.animation} has no frame event {edit.item}")
        return animation.events[edit.item].offset + offset, kind, animation.events[edit.item].offset
    if record in REFUSED_ARRAYS:
        raise ActionChartError(f"{record}: {REFUSED_ARRAYS[record]}")
    array = animation.array(record)
    if not 0 <= edit.item < array.count:
        raise ActionChartError(f"animation {edit.animation} has no {record} entry {edit.item}")
    base = array.offset + edit.item * array.width
    return base + offset, kind, base


def chart_record_span(chart: ActionChart, record: str) -> ChartSpan:
    """The section holding a chart-wide record array (`CHART_RECORD_ARRAYS`)."""

    found = [span for span in chart._record_spans if span.name == record]
    if len(found) != 1 or found[0].size % CHART_RECORD_ARRAYS[record]:
        raise ActionChartError(f"the chart has no readable {record}")
    return found[0]


def chart_record_count(chart: ActionChart, record: str) -> int:
    """Records in a chart-wide array; 0 when the chart stores none (an empty section has no span)."""

    if not any(span.name == record for span in chart._record_spans):
        return 0
    return chart_record_span(chart, record).size // CHART_RECORD_ARRAYS[record]


def read_chart_value(chart: ActionChart, data: bytes, edit: ChartValueEdit) -> object:
    """The value a `ChartValueEdit` would replace (f32, or u32 for "int" fields)."""

    at, kind, _base = _edit_offset(chart, edit)
    return struct.unpack_from("<I" if kind == "int" else "<f", data, at)[0]


def chart_value_offset(chart: ActionChart, edit: ChartValueEdit) -> int:
    """Where the f32 an edit would write lives; raises as the writer does for a missing target."""

    return _edit_offset(chart, edit)[0]


def apply_chart_value_edits(
    data: bytes,
    edits: Iterable[ChartValueEdit],
    *,
    virtual_path: str = "",
    keep_event_order: bool = False,
) -> bytes:
    """Write f32 values in place. Same length; only edited fields change (plus sorted instances if `keep_event_order`)."""

    data = bytes(data)
    chart = _require_chart(data, virtual_path)
    buffer = bytearray(data)
    touched: list[tuple[int, int]] = []
    records: dict[int, tuple[str, int]] = {}
    reordered_animations: set[int] = set()
    for edit in edits:
        at, kind, base = _edit_offset(chart, edit)
        if kind == "int":
            raw = edit.value
            if isinstance(raw, float) and raw.is_integer():
                raw = int(raw)  # a number typed in a table cell
            value = _check_number(edit.field, "I", raw)
            struct.pack_into("<I", buffer, at, value)
            touched.append((at, 4))
            continue
        value = float(edit.value)
        if not math.isfinite(value):
            raise ActionChartError(f"{edit.field} must be finite")
        if kind == "number" and abs(value) > FLT_MAX:
            raise ActionChartError(f"{edit.field} must fit a 32-bit float")
        if kind == "rate" and not 0 < value <= 100:
            raise ActionChartError(f"{edit.field} must be above 0 and at most 100")
        if kind == "time" and not 0 <= value <= 3600:
            raise ActionChartError(f"{edit.field} must be between 0 and 3600 seconds")
        if kind == "event_end" and value != -1 and not 0 <= value <= 3600:
            raise ActionChartError(f"{edit.field} must be -1 (instant) or between 0 and 3600 seconds")
        struct.pack_into("<f", buffer, at, value)
        touched.append((at, 4))
        record = EDITABLE_CHART_FIELDS[edit.field][0]
        if edit.field == "event.begin":
            reordered_animations.add(edit.animation)
        if base >= 0:
            records[base] = (record, base)
    for record, base in records.values():
        if record == "event":
            begin, end = struct.unpack_from("<ff", buffer, base)
            if end != -1 and end < begin:
                raise ActionChartError(f"frame event at {base} would end before it begins")
        elif record in _PAIRS:
            start, end = (struct.unpack_from("<f", buffer, base + item)[0] for item in _PAIRS[record])
            if end < start:
                raise ActionChartError(f"{record} at {base} would end before it starts")
    if keep_event_order:
        for anim_idx in sorted(reordered_animations):
            _first, count_at, end = _animation_layout(chart, data, anim_idx)
            count = buffer[count_at]
            if count > 1:
                rows = [
                    struct.unpack_from("<ffIII", buffer, count_at + 1 + idx * FRAME_EVENT_INSTANCE_SIZE)
                    for idx in range(count)
                ]
                sorted_rows = sorted(rows, key=lambda row: row[0])
                if any(a[:3] != b[:3] or a[4] != b[4] for a, b in zip(rows, sorted_rows)):
                    block = b"".join(
                        struct.pack("<ffIII", begin, finish, dword, seq, cond)
                        for seq, (begin, finish, dword, _old_seq, cond) in enumerate(sorted_rows)
                    )
                    buffer[count_at + 1:end] = block
                    touched.append((count_at + 1, end - (count_at + 1)))
    patched = bytes(buffer)
    allowed = bytearray(len(data))
    for at, size in touched:
        allowed[at:at + size] = b"\1" * size
    for index, (left, right) in enumerate(zip(data, patched)):
        if left != right and not allowed[index]:
            raise ActionChartError(f"byte {index} changed outside the edited fields")
    after = _require_chart(patched)
    if [(span.name, span.offset, span.size) for span in after.spans] != [(span.name, span.offset, span.size) for span in chart.spans]:
        raise ActionChartError("the chart's sections changed after a value edit")
    return patched


# ── Branch graph (read-only) ─────────────────────────────────────────────────────────────
# Read 2026-11-25 from CrimsonDesert.exe (the 326,610,840-byte build dated 2026-11-19; the
# addresses below are its VAs) and checked on all 558 shipped charts (`tests/test_branch_graph.py`,
# `-m real_game`):
#   * The loader maps `branchInstanceArray` (package +0x130) in place as three counted arrays,
#     with no index fix-up (0x1421c24f0): 0x38-byte branches, 8-byte branch sets and 32-byte
#     branch records.
#   * A node owns records [u16 +0xE4, +0xE4 + u16 +0xE8) (0x14c502fa0 and ten other walkers
#     read both fields; of the 17 functions that index the record array, the two resolvers take
#     the index as an argument, and the callers read here pass a node or set first plus a loop
#     counter). A set owns [u16 +2, +2 + u16 +0) and is found by its u32 +4 hash: `getExternalBranchSet`
#     (0x1421c2426) binary-searches the list, and every shipped list is sorted by that hash.
#     Node and set ranges tile the records with no gap or overlap in every shipped chart.
#   * The record's flag byte +0x1D says what u16 +0x0C names (0x1421bce00, 0x1421bcfc0): with
#     bit 0x01, 0x10 or 0x20 it is a branch; otherwise, with bit 0x08, the record names a set by
#     the hash at +0x00, which the game looks up in the root chart and then in the root's direct
#     includes; otherwise it is a set of this chart, by index. Bit 0x02 marks a set the walker
#     expands member by member, and a member may be a set once more (0x1421c0f10).
#   * The record's f32 +0x04 and +0x08 are a [start, end) window that the walker tests against
#     the action state's time interval (0x142592bb0); an end of FLT_MAX runs to the end of the
#     move. Records belong to a node, so every animation of that node shares them.
#   * The branch's u32 +0x14 is its target. The walker compares it with node u32 +0x18 across the
#     nodes loaded with the chart (0x1426990c0, 0x142d732f0). Node hashes are unique within each
#     shipped chart, so a target that is a node of the same chart is read from the file alone.
#     A target outside the chart, or a set found by hash, depends on which charts the game
#     loads together, so the graph counts those leads but does not draw them.
#   * The target lookup at 0x1421c0f10 also compares a branch's u32 +0x18 (nonzero in 2,795 of
#     88,182 shipped branches; 243 name a node of their own chart), so +0x18 is read as a second
#     target. That lookup skips records flagged 0x10 or 0x20 (9,886 of each, not paired by
#     position) and branches whose byte +0x32 is set (110); other walkers take them. What those
#     kinds mean is not known, so their leads are counted, not drawn.
BRANCH_SIZE = 0x38
BRANCH_SET_SIZE = 8
BRANCH_RECORD_SIZE = 32
BRANCH_ARRAY = "branchInstanceArray"
BRANCH_SET_ARRAY = "branchInstanceArray u64 list"
BRANCH_RECORD_ARRAY = "branchInstanceArray records (32 bytes)"
BRANCH_DIRECT = "branch"
BRANCH_LOCAL_SET = "set"
BRANCH_EXTERNAL_SET = "external set"
#: Why a lead is not drawn as an edge of this chart.
LEAD_OTHER_CHART = "its target node is not in this chart"
LEAD_NO_TARGET = "its branch names no target node"
LEAD_EXTERNAL_SET = "it goes through a branch set found by hash in another chart"
LEAD_SKIPPED_KIND = "it is a kind the game's target lookup skips (record flag 0x10 or 0x20, or branch byte +0x32)"


def _branch_record_kind(flags: int) -> str:
    """What a record names, as the resolver reads flag byte +0x1D (0x1421bce00 / 0x1421bcfc0)."""

    if flags & 0x02:
        return BRANCH_EXTERNAL_SET if flags & 0x08 else BRANCH_LOCAL_SET
    if flags & 0x31:
        return BRANCH_DIRECT
    return BRANCH_EXTERNAL_SET if flags & 0x08 else BRANCH_LOCAL_SET


@dataclass(frozen=True, slots=True)
class BranchRecord:
    """One 32-byte branch record and who owns it."""

    index: int
    owner_kind: str  # "node" or "set"
    owner: int
    kind: str  # BRANCH_DIRECT, BRANCH_LOCAL_SET or BRANCH_EXTERNAL_SET
    #: Branch index (direct), set index (local set) or -1 (external set).
    target: int
    #: The set hash at +0x00 for an external set, else 0.
    set_hash: int
    start: float
    end: float
    flags: int

    @property
    def whole_move(self) -> bool:
        """The window opens at 0 and runs to the end of the move (most shipped records)."""

        return self.start <= 0.0 and self.end >= FLT_MAX


@dataclass(frozen=True, slots=True)
class BranchSet:
    index: int
    first: int
    count: int
    hash: int


@dataclass(frozen=True, slots=True)
class BranchLead:
    """Where one record of a node leads, after expanding sets as the walker does."""

    #: The node's own record.
    record: int
    #: The record the branch was read from: the node's record or a member of a set.
    member: int
    #: The local set the lead went through, or -1.
    via_set: int
    branch: int  # -1 when the lead stops at an external set
    target_hash: int
    #: A node of this chart, or -1 with `reason` saying why.
    target_node: int
    reason: str = ""
    #: The lead is the branch's second target (u32 +0x18).
    second: bool = False


@dataclass(frozen=True, slots=True)
class BranchGraph:
    records: tuple[BranchRecord, ...]
    sets: tuple[BranchSet, ...]
    #: u32 +0x14 of every branch: the target node's hash (0 = none).
    branch_targets: tuple[int, ...]
    #: u32 +0x18 of every node.
    node_hashes: tuple[int, ...]
    #: (first, count) of every node's records.
    node_ranges: tuple[tuple[int, int], ...]
    #: Node and set ranges cover every record exactly once (true of every shipped chart).
    tiles: bool
    #: u32 +0x18 of every branch: a second target hash (0 = none).
    branch_second_targets: tuple[int, ...] = ()
    #: Byte +0x32 of every branch is set (the target lookup skips such a branch).
    branch_skipped: tuple[bool, ...] = ()

    def node_records(self, node: int) -> tuple[BranchRecord, ...]:
        first, count = self.node_ranges[node]
        return self.records[first:first + count]

    def set_records(self, index: int) -> tuple[BranchRecord, ...]:
        found = self.sets[index]
        return self.records[found.first:found.first + found.count]

    def node_of_hash(self, value: int) -> int:
        """The node of this chart with that hash, or -1 (hashes are unique in shipped charts)."""

        if not value:
            return -1
        matches = [index for index, item in enumerate(self.node_hashes) if item == value]
        return matches[0] if len(matches) == 1 else -1

    def _branch_leads(self, record: int, member: BranchRecord, via_set: int) -> list[BranchLead]:
        branch = member.target
        target = self.branch_targets[branch]
        skipped = bool(self.branch_skipped and self.branch_skipped[branch])
        if member.flags & 0x30 or skipped:
            return [BranchLead(record, member.index, via_set, branch, target, -1, LEAD_SKIPPED_KIND)]
        found = []
        second = self.branch_second_targets[branch] if self.branch_second_targets else 0
        for value, is_second in ((target, False), (second, True)):
            if is_second and (not value or value == target):
                continue
            node = self.node_of_hash(value)
            reason = "" if node >= 0 else (LEAD_NO_TARGET if not value else LEAD_OTHER_CHART)
            found.append(BranchLead(record, member.index, via_set, branch, value, node, reason, is_second))
        return found

    def _set_leads(self, record: int, member: BranchRecord) -> list[BranchLead]:
        """A member that names a set: its direct members, as the walker's inner loop takes them."""

        if member.kind == BRANCH_EXTERNAL_SET:
            return [BranchLead(record, member.index, -1, -1, member.set_hash, -1, LEAD_EXTERNAL_SET)]
        return [lead for inner in self.set_records(member.target) if inner.kind == BRANCH_DIRECT
                for lead in self._branch_leads(record, inner, member.target)]

    def leads(self, node: int) -> tuple[BranchLead, ...]:
        """Every lead of a node's records, mirroring the walker at 0x1421c0f10: a record marked
        to expand (bit 0x02) is read member by member, and a member that is a set is read once
        more for its branches; members marked to expand are skipped there, as the game skips them."""

        found: list[BranchLead] = []
        for record in self.node_records(node):
            if record.flags & 0x02:
                if record.kind == BRANCH_EXTERNAL_SET:
                    found.append(BranchLead(record.index, record.index, -1, -1, record.set_hash, -1,
                                            LEAD_EXTERNAL_SET))
                    continue
                for member in self.set_records(record.target):
                    if member.flags & 0x02:
                        continue
                    if member.kind == BRANCH_DIRECT:
                        found.extend(self._branch_leads(record.index, member, record.target))
                    else:
                        found.extend(self._set_leads(record.index, member))
            elif record.kind == BRANCH_DIRECT:
                found.extend(self._branch_leads(record.index, record, -1))
            else:
                found.extend(self._set_leads(record.index, record))
        return tuple(found)


def _section(chart: ActionChart, data: bytes, name: str, width: int) -> list[bytes]:
    spans = [span for span in chart.spans if span.name == name]
    if not spans:
        return []
    span = spans[0]
    if len(spans) != 1 or span.size % width:
        raise ActionChartError(f"the chart's {name} is not a whole number of {width}-byte records")
    return [data[at:at + width] for at in range(span.offset, span.offset + span.size, width)]


def decode_branch_graph(chart: ActionChart, data: bytes) -> BranchGraph:
    """The chart's branch records, sets and targets; raises on any index outside its array."""

    if chart.layout != LAYOUT_CHART:
        raise ActionChartError("only standard charts have branches")
    branches = _section(chart, data, BRANCH_ARRAY, BRANCH_SIZE)
    set_rows = _section(chart, data, BRANCH_SET_ARRAY, BRANCH_SET_SIZE)
    rows = _section(chart, data, BRANCH_RECORD_ARRAY, BRANCH_RECORD_SIZE)
    owners: dict[int, tuple[str, int]] = {}
    overlap = False
    ranges = []
    for node in chart.nodes:
        first, = struct.unpack_from("<H", data, node.offset + 0xE4)
        count, = struct.unpack_from("<H", data, node.offset + 0xE8)
        if first + count > len(rows):
            raise ActionChartError(f"node {node.index} names branch records {first}..{first + count} of {len(rows)}")
        ranges.append((first, count))
        for item in range(first, first + count):
            overlap |= item in owners
            owners[item] = ("node", node.index)
    sets = []
    for index, row in enumerate(set_rows):
        count, first, value = struct.unpack_from("<HHI", row)
        if first + count > len(rows):
            raise ActionChartError(f"branch set {index} names records {first}..{first + count} of {len(rows)}")
        sets.append(BranchSet(index, first, count, value))
        for item in range(first, first + count):
            overlap |= item in owners
            owners[item] = ("set", index)
    records = []
    for index, row in enumerate(rows):
        set_hash, start, end, target = struct.unpack_from("<IffH", row)
        flags = row[0x1D]
        kind = _branch_record_kind(flags)
        if kind == BRANCH_DIRECT and target >= len(branches):
            raise ActionChartError(f"branch record {index} names branch {target} of {len(branches)}")
        if kind == BRANCH_LOCAL_SET and target >= len(sets):
            raise ActionChartError(f"branch record {index} names branch set {target} of {len(sets)}")
        owner_kind, owner = owners.get(index, ("", -1))
        records.append(BranchRecord(index, owner_kind, owner, kind, target if kind != BRANCH_EXTERNAL_SET else -1,
                                    set_hash if kind == BRANCH_EXTERNAL_SET else 0, start, end, flags))
    targets = tuple(struct.unpack_from("<I", row, 0x14)[0] for row in branches)
    seconds = tuple(struct.unpack_from("<I", row, 0x18)[0] for row in branches)
    hashes = tuple(struct.unpack_from("<I", data, node.offset + 0x18)[0] for node in chart.nodes)
    return BranchGraph(tuple(records), tuple(sets), targets, hashes, tuple(ranges),
                       tiles=not overlap and len(owners) == len(rows), branch_second_targets=seconds,
                       branch_skipped=tuple(bool(row[0x32]) for row in branches))


__all__ = [
    "ACTION_CHART_STRING_TABLES",
    "BRANCH_ARRAY",
    "BRANCH_DIRECT",
    "BRANCH_EXTERNAL_SET",
    "BRANCH_LOCAL_SET",
    "BRANCH_RECORD_ARRAY",
    "BRANCH_SET_ARRAY",
    "BranchGraph",
    "BranchLead",
    "BranchRecord",
    "BranchSet",
    "LEAD_EXTERNAL_SET",
    "LEAD_NO_TARGET",
    "LEAD_OTHER_CHART",
    "LEAD_SKIPPED_KIND",
    "decode_branch_graph",
    "ANIMATION_ARRAYS",
    "ANIMATION_ARRAYS_2_04",
    "ANIMATION_TABLE",
    "BLEND_TABLE",
    "ActionChart",
    "ActionChartError",
    "ActionPackage",
    "ActionPackageDescription",
    "AnimationInfo",
    "ChartArray",
    "ChartNode",
    "ChartSpan",
    "ChartValueEdit",
    "CHART_RECORD_ARRAYS",
    "COMBAT_EVENT_KINDS",
    "EDITABLE_CHART_FIELDS",
    "FRAME_EVENT_FIELD_HINTS",
    "FRAME_EVENT_KNOWN_FLAGS",
    "FRAME_EVENT_VALUE_FIELDS",
    "REFUSED_ARRAYS",
    "EventEdit",
    "EventReference",
    "FRAME_EVENT_KINDS",
    "FRAME_EVENT_REFERENCES",
    "FRAME_EVENT_SIZES",
    "FRAME_EVENT_SOUND_KEYS",
    "FrameEvent",
    "FrameEventRef",
    "MODEL_ATTACHMENT_SOCKET_KIND",
    "NAME_TABLE",
    "paired_lower_clip_hash",
    "SocketEventPayload",
    "SoundKey",
    "StringTable",
    "action_chart_layout",
    "apply_chart_value_edits",
    "apply_event_edits",
    "chart_value_offset",
    "decode_action_chart",
    "decode_action_package_description",
    "event_edit_fields",
    "BRANCH_STRUCTURE_REFUSAL",
    "STRUCTURAL_WINDOW_ARRAYS",
    "chart_canonical",
    "check_chart_invariants",
    "delete_branch",
    "delete_frame_event",
    "delete_window",
    "duplicate_branch",
    "duplicate_frame_event",
    "duplicate_window",
    "insert_branch",
    "insert_frame_event",
    "insert_window",
    "chart_record_count",
    "chart_record_span",
    "check_event_layout",
    "event_references",
    "event_values",
    "read_chart_value",
    "event_sound_keys",
    "event_users",
    "frame_event_at",
    "replace_chart_strings",
    "retarget_animation",
    "retarget_chart_string",
    "set_animation_resources",
    "socket_event_payload",
    "walk_frame_events",
]
