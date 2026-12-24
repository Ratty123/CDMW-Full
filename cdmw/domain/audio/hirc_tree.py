"""A bank's HIRC objects as Event -> Action -> Container -> Sound -> Media trees, with Wwise names.

Pure data: the Audio Studio turns these nodes into a tree view, and audition uses a node's
media reference. Built from `cdmw.core.archive_wwise_hirc.read_hirc_graph`; names come from an
optional `WwiseNameIndex`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from cdmw.core.archive_wwise_bank import (
    HIRC_OBJECT_TYPES,
    HIRC_STREAM_TYPES,
    WWISE_CODECS,
    is_codec_plugin,
)
from cdmw.core.archive_wwise_hirc import (
    KIND_ACTION,
    KIND_EVENT,
    KIND_MUSIC_TRACK,
    KIND_SOUND,
    HircGraph,
    HircNode,
)

MAXIMUM_TREE_DEPTH = 10
MAXIMUM_TREE_NODES = 50_000

NODE_EVENT = "event"
NODE_ACTION = "action"
NODE_OBJECT = "object"
NODE_MEDIA = "media"
NODE_MISSING = "missing"


@dataclass(frozen=True, slots=True)
class MediaReference:
    source_id: int
    codec: str
    stream: str
    embedded: bool
    """True when this bank's DATA chunk holds the media; otherwise it is a loose `<id>.wem`."""

    playable: bool


@dataclass(frozen=True, slots=True)
class AudioTreeNode:
    role: str
    """`event`, `action`, `object`, `media` or `missing` (an id this bank does not hold)."""

    object_id: int
    kind: str
    name: str = ""
    detail: str = ""
    children: tuple[AudioTreeNode, ...] = ()
    media: MediaReference | None = None

    @property
    def label(self) -> str:
        head = self.name or str(self.object_id)
        return f"{head} [{self.object_id}]" if self.name else head

    def walk(self) -> Iterable[AudioTreeNode]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True, slots=True)
class BankTree:
    events: tuple[AudioTreeNode, ...]
    unreached: tuple[AudioTreeNode, ...]
    """Sounds and music tracks no event in this bank reaches (often played from other banks)."""

    truncated: bool = False


class _Builder:
    def __init__(self, graph: HircGraph, names, root: str, embedded: frozenset[int]) -> None:
        self.by_id: dict[int, HircNode] = graph.by_id()
        self.names = names
        self.root = root
        self.embedded = embedded
        self.count = 0
        self.truncated = False
        self.reached: set[int] = set()

    def name(self, object_id: int) -> str:
        if self.names is None:
            return ""
        return self.names.describe_id(object_id, root=self.root)

    def media(self, node: HircNode) -> tuple[AudioTreeNode, ...]:
        nodes = []
        for source in node.sources:
            codec = WWISE_CODECS.get(source.plugin_id, f"plugin 0x{source.plugin_id:08x}")
            stream = HIRC_STREAM_TYPES.get(source.stream_type, f"type {source.stream_type}")
            playable = is_codec_plugin(source.plugin_id)
            embedded = source.source_id in self.embedded
            where = "in this bank" if embedded else f"loose {source.source_id}.wem"
            reference = MediaReference(source.source_id, codec, stream, embedded, playable)
            detail = f"{codec}, {stream}, {where}" if playable else f"generator plugin 0x{source.plugin_id:08x}"
            nodes.append(AudioTreeNode(NODE_MEDIA, source.source_id, "Media", detail=detail, media=reference))
        return tuple(nodes)

    def object(self, object_id: int, depth: int, path: frozenset[int]) -> AudioTreeNode:
        self.count += 1
        node = self.by_id.get(object_id)
        if node is None:
            return AudioTreeNode(NODE_MISSING, object_id, "Not in this bank", self.name(object_id),
                                 "held by another bank or the init bank")
        self.reached.add(object_id)
        kind = HIRC_OBJECT_TYPES.get(node.kind, f"type {node.kind}")
        children: list[AudioTreeNode] = []
        if node.kind in (KIND_SOUND, KIND_MUSIC_TRACK):
            children.extend(self.media(node))
        if depth < MAXIMUM_TREE_DEPTH and object_id not in path:
            for child_id in node.children:
                if self.count >= MAXIMUM_TREE_NODES:
                    self.truncated = True
                    break
                children.append(self.object(child_id, depth + 1, path | {object_id}))
        detail = ""
        if node.kind != KIND_SOUND and node.children:
            detail = f"{len(node.children):,} children"
        return AudioTreeNode(NODE_OBJECT, object_id, kind, self.name(object_id), detail, tuple(children))

    def action(self, action_id: int) -> AudioTreeNode:
        self.count += 1
        node = self.by_id.get(action_id)
        if node is None or node.kind != KIND_ACTION:
            return AudioTreeNode(NODE_MISSING, action_id, "Action not in this bank")
        self.reached.add(action_id)
        children: tuple[AudioTreeNode, ...] = ()
        if node.target_id:
            children = (self.object(node.target_id, 1, frozenset({action_id})),)
        return AudioTreeNode(NODE_ACTION, action_id, node.action_name, "", f"target {node.target_id}", children)

    def event(self, node: HircNode) -> AudioTreeNode:
        self.count += 1
        self.reached.add(node.object_id)
        actions = tuple(self.action(action_id) for action_id in node.actions)
        detail = ""
        if self.names is not None:
            info = self.names.event(node.object_id, root=self.root)
            if info is not None:
                parts = []
                if info.attenuated:
                    parts.append(f"radius {info.radius:g} m")
                if info.endless:
                    parts.append("endless")
                elif info.duration_ms:
                    parts.append(f"{info.duration_ms / 1000:.2f} s")
                detail = ", ".join(parts)
        return AudioTreeNode(NODE_EVENT, node.object_id, "Event", self.name(node.object_id), detail, actions)


def build_bank_tree(graph: HircGraph, *, names=None, root: str = "", embedded_media: Iterable[int] = ()) -> BankTree:
    """Every event of the bank as a tree, plus the sounds no event reaches."""

    builder = _Builder(graph, names, str(root or "").casefold(), frozenset(int(item) for item in embedded_media))
    events = []
    for node in graph.nodes:
        if node.kind == KIND_EVENT:
            if builder.count >= MAXIMUM_TREE_NODES:
                builder.truncated = True
                break
            events.append(builder.event(node))
    unreached = []
    for node in graph.nodes:
        if node.kind in (KIND_SOUND, KIND_MUSIC_TRACK) and node.object_id not in builder.reached:
            unreached.append(builder.object(node.object_id, MAXIMUM_TREE_DEPTH, frozenset()))
    return BankTree(tuple(events), tuple(unreached), builder.truncated)


def versions_of(tree: BankTree, event_id: int) -> tuple[MediaReference, ...]:
    """Every playable media an event reaches in its bank, once each, in stored order."""

    node = next((item for item in tree.events if item.object_id == event_id), None)
    if node is None:
        return ()
    found = {item.media.source_id: item.media for item in node.walk()
             if item.role == NODE_MEDIA and item.media is not None and item.media.playable}
    return tuple(found.values())


def filter_tree(nodes: Iterable[AudioTreeNode], needle: str) -> tuple[AudioTreeNode, ...]:
    """Top-level nodes whose subtree mentions `needle` (name, id, kind or detail), unchanged otherwise."""

    text = str(needle or "").strip().casefold()
    if not text:
        return tuple(nodes)
    found = []
    for node in nodes:
        for item in node.walk():
            if text in f"{item.name} {item.object_id} {item.kind} {item.detail}".casefold():
                found.append(node)
                break
    return tuple(found)


__all__ = [
    "NODE_ACTION",
    "NODE_EVENT",
    "NODE_MEDIA",
    "NODE_MISSING",
    "NODE_OBJECT",
    "AudioTreeNode",
    "BankTree",
    "MediaReference",
    "build_bank_tree",
    "filter_tree",
    "versions_of",
]
