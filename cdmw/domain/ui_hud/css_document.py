"""Lossless Pearl Abyss CSS documents: parse, read and patch without reformatting.

The game's `ui/xml/**/*.css` files are plain UTF-8 stylesheets in a CSS dialect of
its own: `@material-param <name> { _field: float2, 0,1; }` shader blocks, priority
classes written as `!none { ... }`, transform shorthands (`translate-x`, `scale-y`,
`rotate-z`, `opacity-weight`), `sequencer-name`, `textureid(...)` values, Korean
developer comments, BOMs, CRLF line ends and the odd stray `;;`. A general CSS
library would drop or normalise much of that, so this module keeps every byte.

A document is a tree of spans. Each node owns the exact text it was parsed from and
`text()` concatenates them, so `parse_css(text).text() == text` for every input that
parses at all. Parsing fails closed (`CssParseError`) on an unterminated comment or
string and on unbalanced braces; nothing is guessed.

Structure:

- `Trivia`: whitespace and `/* comments */` between statements.
- `Declaration`: ``name: value;`` (the terminator is optional before ``}``).
- `Junk`: a statement without a colon, such as a stray ``;``. Kept, never interpreted.
- `Block`: ``prelude { body }``. The prelude is a selector (``.a.b``, ``#Id``,
  ``!none``), an at-rule (``@keyframes x``, ``@material-param y``) or a keyframe stop
  (``50%``). Its body holds the same kinds of nodes, so keyframes nest naturally.

Edits change only the spans they touch: a value is replaced between its own colon and
terminator (keeping the whitespace either side), a new declaration is inserted after
the block's last one, and a new block is appended at the end of the file using the
file's own line ending. Everything else is left byte for byte.

Pure: no Qt, no I/O. `cdmw.core.ui_css_patch` adds the byte encoding.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, Optional, Sequence, Union

__all__ = [
    "Block",
    "CssDocument",
    "CssParseError",
    "Declaration",
    "Junk",
    "Trivia",
    "normalize_prelude",
    "parse_css",
    "strip_comments",
]

_BOM = "﻿"
_WS = " \t\r\n\f﻿"
_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_SPACES = re.compile(r"\s+")


class CssParseError(ValueError):
    """The text is not a stylesheet this parser can keep losslessly."""


def strip_comments(text: str) -> str:
    return _COMMENT.sub(" ", str(text or ""))


def normalize_prelude(prelude: str) -> str:
    """A prelude as a comparable key: comments dropped, whitespace collapsed.

    Spaces around ``,`` and ``>`` are removed, so ``.a , .b`` and ``.a,.b`` match.
    Case is kept: the game's ids and material-param names are case sensitive.
    """

    text = _SPACES.sub(" ", strip_comments(prelude).replace(_BOM, "")).strip()
    text = re.sub(r"\s*([,>])\s*", r"\1", text)
    return text


@dataclass(eq=False)
class Trivia:
    raw: str

    def text(self) -> str:
        return self.raw


@dataclass(eq=False)
class Junk:
    raw: str

    def text(self) -> str:
        return self.raw


@dataclass(eq=False)
class Declaration:
    """``name: value;`` exactly as written; `raw` always reproduces the source."""

    raw: str

    def _split(self) -> tuple[str, str, str]:
        """(head up to and including the colon, value text, terminator)."""

        raw = self.raw
        colon = _find_outside(raw, ":")
        if colon < 0:
            raise CssParseError(f"declaration without a colon: {raw!r}")
        terminator = ";" if raw.endswith(";") else ""
        body_end = len(raw) - len(terminator)
        return raw[: colon + 1], raw[colon + 1 : body_end], terminator

    @property
    def name(self) -> str:
        head, _value, _term = self._split()
        return strip_comments(head[:-1]).strip()

    @property
    def value(self) -> str:
        _head, value, _term = self._split()
        return _SPACES.sub(" ", strip_comments(value)).strip()

    @property
    def terminated(self) -> bool:
        return self.raw.endswith(";")

    def with_value(self, value: str) -> "Declaration":
        head, old, term = self._split()
        lead = old[: len(old) - len(old.lstrip(_WS))]
        trail = old[len(old.rstrip(_WS)) :]
        if not lead and not old.strip():
            lead = " "
        return Declaration(f"{head}{lead}{value}{trail}{term}")

    def terminated_copy(self) -> "Declaration":
        if self.terminated:
            return self
        stripped = self.raw.rstrip(_WS)
        return Declaration(stripped + ";" + self.raw[len(stripped) :])

    def text(self) -> str:
        return self.raw


Node = Union[Trivia, Junk, Declaration, "Block"]


@dataclass(eq=False)
class Block:
    """``prelude { body }``; the prelude keeps its trailing whitespace."""

    prelude: str
    body: list = field(default_factory=list)

    @property
    def key(self) -> str:
        return normalize_prelude(self.prelude)

    @property
    def is_at_rule(self) -> bool:
        return self.key.startswith("@")

    def text(self) -> str:
        return self.prelude + "{" + "".join(node.text() for node in self.body) + "}"

    # --- reading ---------------------------------------------------------------

    def declarations(self) -> list[Declaration]:
        return [node for node in self.body if isinstance(node, Declaration)]

    def blocks(self) -> list["Block"]:
        return [node for node in self.body if isinstance(node, Block)]

    def properties(self) -> dict[str, str]:
        """Each property's effective (last written) value, in first-written order."""

        values: dict[str, str] = {}
        for declaration in self.declarations():
            values[declaration.name] = declaration.value
        return values

    def get(self, name: str) -> Optional[str]:
        found = None
        for declaration in self.declarations():
            if declaration.name == name:
                found = declaration.value
        return found

    # --- editing -----------------------------------------------------------------

    def set(self, name: str, value: str) -> str:
        """Set `name` to `value`; returns "changed", "added" or "unchanged"."""

        value = _check_value(value)
        name = _check_name(name)
        index = self._last_index(name)
        if index is not None:
            current = self.body[index]
            if current.value == _SPACES.sub(" ", value).strip():
                return "unchanged"
            self.body[index] = current.with_value(value)
            return "changed"
        self._insert_declaration(name, value)
        return "added"

    def remove(self, name: str) -> bool:
        """Remove every declaration of `name` (and the whitespace just before each)."""

        removed = False
        index = 0
        while index < len(self.body):
            node = self.body[index]
            if isinstance(node, Declaration) and node.name == name:
                del self.body[index]
                if index > 0 and isinstance(self.body[index - 1], Trivia) and not self.body[index - 1].raw.strip():
                    del self.body[index - 1]
                    index -= 1
                removed = True
                continue
            index += 1
        return removed

    def _last_index(self, name: str) -> Optional[int]:
        found = None
        for index, node in enumerate(self.body):
            if isinstance(node, Declaration) and node.name == name:
                found = index
        return found

    def _insert_declaration(self, name: str, value: str) -> None:
        last = None
        for index, node in enumerate(self.body):
            if isinstance(node, (Declaration, Block)):
                last = index
        newline = "\r\n" if "\r\n" in self.text() else "\n"
        if last is None:
            multiline = "\n" in "".join(node.text() for node in self.body)
            if multiline:
                self.body.insert(0, Trivia(f"{newline}\t"))
                self.body.insert(1, Declaration(f"{name}: {value};"))
            else:
                self.body.insert(0, Trivia(" "))
                self.body.insert(1, Declaration(f"{name}: {value};"))
                if not self.body[2:] or not isinstance(self.body[-1], Trivia):
                    self.body.append(Trivia(" "))
            return
        previous = self.body[last]
        if isinstance(previous, Declaration) and not previous.terminated:
            self.body[last] = previous.terminated_copy()
            previous = self.body[last]
            # The whitespace a terminator-less declaration carried moves after the new one.
        separator = " "
        if last > 0 and isinstance(self.body[last - 1], Trivia):
            lead = self.body[last - 1].raw
            if "\n" in lead:
                separator = newline + lead.rsplit("\n", 1)[1]
        raw = previous.raw if isinstance(previous, Declaration) else ""
        tail = raw[len(raw.rstrip(_WS)) :] if raw else ""
        if tail and isinstance(previous, Declaration):
            # "a: 1; " keeps its trailing space at the end of the new declaration instead.
            self.body[last] = Declaration(raw[: len(raw) - len(tail)])
            self.body.insert(last + 1, Trivia(separator))
            self.body.insert(last + 2, Declaration(f"{name}: {value};{tail}"))
            return
        self.body.insert(last + 1, Trivia(separator))
        self.body.insert(last + 2, Declaration(f"{name}: {value};"))


def _check_name(name: str) -> str:
    name = str(name or "").strip()
    if not name or any(ch in name for ch in "{};:") or "/*" in name or not re.fullmatch(r"[A-Za-z_\-][\w\-]*", name):
        raise CssParseError(f"not a property name: {name!r}")
    return name


def _check_value(value: str) -> str:
    value = str(value if value is not None else "").strip()
    if not value or any(ch in value for ch in "{};") or "/*" in value or "*/" in value:
        raise CssParseError(f"not a property value: {value!r}")
    if value.count('"') % 2 or value.count("'") % 2:
        raise CssParseError(f"unbalanced quote in value: {value!r}")
    return value


def _check_prelude(prelude: str) -> str:
    prelude = str(prelude or "").strip()
    if not prelude or any(ch in prelude for ch in "{};") or "/*" in prelude or "*/" in prelude:
        raise CssParseError(f"not a selector: {prelude!r}")
    return prelude


@dataclass(eq=False)
class CssDocument:
    """A whole stylesheet; `bom` is a leading U+FEFF kept apart from the nodes."""

    nodes: list = field(default_factory=list)
    bom: str = ""

    def text(self) -> str:
        return self.bom + "".join(node.text() for node in self.nodes)

    @property
    def newline(self) -> str:
        return "\r\n" if "\r\n" in self.text() else "\n"

    def walk(self) -> Iterator[tuple[tuple[str, ...], tuple[int, ...], Block]]:
        """Every block with its key path and its occurrence path (0-based per sibling key)."""

        def visit(nodes: Sequence, path: tuple[str, ...], occurrences: tuple[int, ...]):
            seen: dict[str, int] = {}
            for node in nodes:
                if isinstance(node, Block):
                    key = node.key
                    occurrence = seen.get(key, 0)
                    seen[key] = occurrence + 1
                    here, numbers = path + (key,), occurrences + (occurrence,)
                    yield here, numbers, node
                    yield from visit(node.body, here, numbers)

        yield from visit(self.nodes, (), ())

    def blocks(self) -> list[Block]:
        return [block for _path, _occ, block in self.walk()]

    def find(self, path: Sequence[str], occurrences: Optional[Sequence[int]] = None) -> Optional[Block]:
        """The block at `path`; each occurrence picks among same-key siblings (-1 = last)."""

        path = tuple(normalize_prelude(part) for part in path)
        if not path:
            return None
        wanted = tuple(occurrences) if occurrences is not None else (-1,) * len(path)
        if len(wanted) != len(path):
            raise ValueError("path and occurrences differ in length")
        nodes: Sequence = self.nodes
        block = None
        for key, occurrence in zip(path, wanted):
            matches = [node for node in nodes if isinstance(node, Block) and node.key == key]
            if not matches:
                return None
            try:
                block = matches[occurrence]
            except IndexError:
                return None
            nodes = block.body
        return block

    def count(self, path: Sequence[str]) -> int:
        """How many sibling blocks share `path`'s last key under its (last) parent."""

        path = tuple(normalize_prelude(part) for part in path)
        if not path:
            return 0
        nodes: Sequence = self.nodes
        if len(path) > 1:
            parent = self.find(path[:-1])
            if parent is None:
                return 0
            nodes = parent.body
        return sum(1 for node in nodes if isinstance(node, Block) and node.key == path[-1])

    def append_block(self, path: Sequence[str], declarations: Sequence[tuple[str, str]] = ()) -> Block:
        """Append ``selector { name: value; }`` at the end (inside its parent for nested paths)."""

        path = tuple(_check_prelude(part) for part in path)
        if not path:
            raise CssParseError("a block needs a selector")
        newline = self.newline
        if len(path) == 1:
            nodes = self.nodes
            indent = ""
        else:
            parent = self.find(path[:-1])
            if parent is None:
                parent = self.append_block(path[:-1])
            nodes = parent.body
            indent = "\t"
        block = Block(f"{path[-1]} ")
        for name, value in declarations:
            block.body.append(Trivia(" "))
            block.body.append(Declaration(f"{_check_name(name)}: {_check_value(value)};"))
        block.body.append(Trivia(" "))
        text_before = "".join(node.text() for node in nodes)
        if len(path) == 1:
            if text_before and not text_before.endswith(("\n",)):
                nodes.append(Trivia(newline))
            nodes.append(block)
            nodes.append(Trivia(newline))
        else:
            # Before the parent's own closing whitespace, so "}" stays where it was.
            insert_at = len(nodes)
            while insert_at > 0 and isinstance(nodes[insert_at - 1], Trivia) and not nodes[insert_at - 1].raw.strip():
                insert_at -= 1
            nodes.insert(insert_at, Trivia(newline + indent))
            nodes.insert(insert_at + 1, block)
        return block

    def remove_block(self, block: Block) -> bool:
        def visit(nodes: list) -> bool:
            for index, node in enumerate(nodes):
                if node is block:
                    del nodes[index]
                    if index < len(nodes) and isinstance(nodes[index], Trivia) and not nodes[index].raw.strip():
                        del nodes[index]
                    return True
                if isinstance(node, Block) and visit(node.body):
                    return True
            return False

        return visit(self.nodes)


# --------------------------------------------------------------------------- parsing


def _find_outside(text: str, wanted: str, start: int = 0) -> int:
    """Index of `wanted` outside comments and strings, or -1."""

    index = start
    length = len(text)
    while index < length:
        char = text[index]
        if char == "/" and text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                return -1
            index = end + 2
            continue
        if char in "\"'":
            end = _string_end(text, index)
            if end < 0:
                return -1
            index = end
            continue
        if char == wanted:
            return index
        index += 1
    return -1


def _string_end(text: str, start: int) -> int:
    quote = text[start]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        if char in "\r\n":
            return -1
        index += 1
    return -1


def _trivia_end(text: str, start: int) -> int:
    index = start
    length = len(text)
    while index < length:
        if text[index] in _WS:
            index += 1
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise CssParseError(f"unterminated comment at offset {index}")
            index = end + 2
        else:
            break
    return index


def _statement_stop(text: str, start: int) -> tuple[int, str]:
    """The first ``;``, ``{`` or ``}`` outside comments and strings (index, char); EOF -> (len, "")."""

    index = start
    length = len(text)
    while index < length:
        char = text[index]
        if char == "/" and text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise CssParseError(f"unterminated comment at offset {index}")
            index = end + 2
            continue
        if char in "\"'":
            end = _string_end(text, index)
            if end < 0:
                raise CssParseError(f"unterminated string at offset {index}")
            index = end
            continue
        if char in ";{}":
            return index, char
        index += 1
    return length, ""


def _statement(raw: str) -> Node:
    return Declaration(raw) if _find_outside(raw, ":") >= 0 else Junk(raw)


def _parse_body(text: str, start: int, *, top: bool) -> tuple[list, int]:
    nodes: list = []
    index = start
    length = len(text)
    while index < length:
        end = _trivia_end(text, index)
        if end > index:
            nodes.append(Trivia(text[index:end]))
            index = end
            continue
        char = text[index]
        if char == "}":
            if top:
                raise CssParseError(f"unbalanced '}}' at offset {index}")
            return nodes, index
        stop, kind = _statement_stop(text, index)
        if kind == "{":
            block = Block(text[index:stop])
            block.body, close = _parse_body(text, stop + 1, top=False)
            if close >= length or text[close] != "}":
                raise CssParseError(f"block {normalize_prelude(block.prelude)!r} is never closed")
            nodes.append(block)
            index = close + 1
        elif kind == ";":
            nodes.append(_statement(text[index : stop + 1]))
            index = stop + 1
        else:  # "}" or end of text: a statement without terminator
            segment = text[index:stop]
            if segment:
                # A declaration's trailing whitespace stays with it, like the source.
                nodes.append(_statement(segment))
            index = stop
            if kind == "" and not top:
                raise CssParseError("a block is never closed")
    if not top:
        raise CssParseError("a block is never closed")
    return nodes, index


def parse_css(text: str) -> CssDocument:
    """Parse a stylesheet; ``parse_css(t).text() == t`` whenever it succeeds."""

    if not isinstance(text, str):
        raise CssParseError("a stylesheet is text")
    if "\x00" in text:
        raise CssParseError("a stylesheet holds no NUL characters")
    bom = _BOM if text.startswith(_BOM) else ""
    body = text[len(bom) :]
    nodes, _end = _parse_body(body, 0, top=True)
    document = CssDocument(nodes, bom)
    if document.text() != text:  # pragma: no cover - the parser keeps every span
        raise CssParseError("the parser did not keep the text exactly")
    return document


# Public names for the checks the studio's editors run before adding an edit.
check_property_name = _check_name
check_property_value = _check_value
check_selector = _check_prelude
__all__ += ["check_property_name", "check_property_value", "check_selector"]
