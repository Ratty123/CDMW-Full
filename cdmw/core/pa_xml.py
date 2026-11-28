"""Helpers for reading Pearl Abyss XML files that use anonymous ``</>`` closers."""

from __future__ import annotations

from bisect import bisect_right
import re
from typing import Sequence
import xml.etree.ElementTree as ET

_TAG_NAME = re.compile(rb"[^\s/>=<!?\"']+")


def expand_anonymous_closes(data: bytes, offset: int = 0) -> tuple[bytes, tuple[int, ...], tuple[int, ...]]:
    """Expand Pearl Abyss's anonymous ``</>`` closers into named tags for Expat.

    Returns the expanded slice starting at ``offset`` along with cumulative
    expanded-end / delta arrays so Expat byte offsets map back to ``data``.
    Unmatched or malformed ``</>`` tokens are left untouched so Expat rejects them.
    """
    out, exp_ends, cum_deltas = [], [], []
    tag_stack: list[bytes] = []
    at, cursor, delta = offset, offset, 0
    length = len(data)
    while at < length:
        if data[at] != 0x3C:
            found = data.find(b"<", at)
            if found < 0:
                break
            at = found
            continue
        if data.startswith(b"<!--", at):
            end = data.find(b"-->", at + 4)
            if end < 0:
                break
            at = end + 3
            continue
        if data.startswith(b"<![CDATA[", at):
            end = data.find(b"]]>", at + 9)
            if end < 0:
                break
            at = end + 3
            continue
        if data.startswith((b"<!", b"<?"), at):
            end = data.find(b"?>" if data.startswith(b"<?", at) else b">", at + 2)
            if end < 0:
                break
            at = end + (2 if data.startswith(b"<?", at) else 1)
            continue
        if data.startswith(b"</", at):
            match = _TAG_NAME.match(data, at + 2)
            if match is not None:
                close = match.end()
                while close < length and data[close] in b" \t\r\n":
                    close += 1
                if close >= length or data[close] != 0x3E:
                    break
                if tag_stack and tag_stack[-1] == match.group():
                    tag_stack.pop()
                at = close + 1
                continue
            close = at + 2
            while close < length and data[close] in b" \t\r\n":
                close += 1
            if close < length and data[close] == 0x3E and tag_stack:
                top = tag_stack.pop()
                replacement = b"</" + top + b">"
                out.append(data[cursor:at])
                out.append(replacement)
                delta += len(replacement) - (close + 1 - at)
                exp_ends.append((close + 1 - offset) + delta)
                cum_deltas.append(delta)
                cursor = close + 1
                at = close + 1
                continue
            at += 2
            continue
        match = _TAG_NAME.match(data, at + 1)
        if match is None:
            at += 1
            continue
        pos = match.end()
        quote = 0
        while pos < length:
            byte = data[pos]
            if quote:
                if byte == quote:
                    quote = 0
            elif byte in (0x22, 0x27):
                quote = byte
            elif byte == 0x3E:
                break
            pos += 1
        if pos >= length:
            break
        if data[pos - 1] != 0x2F:
            tag_stack.append(match.group())
        at = pos + 1
    if not exp_ends:
        return data[offset:], (), ()
    out.append(data[cursor:])
    return b"".join(out), tuple(exp_ends), tuple(cum_deltas)


def to_original_offset(
    exp_pos: int,
    offset: int,
    exp_ends: Sequence[int],
    cum_deltas: Sequence[int],
) -> int:
    """Map a byte offset in expanded XML back to its original offset."""
    if not exp_ends:
        return exp_pos + offset
    index = bisect_right(exp_ends, exp_pos)
    return exp_pos - (cum_deltas[index - 1] if index else 0) + offset


def _detect_utf16_encoding(raw: bytes) -> tuple[str, int] | None:
    """Return ``(codec, bom_len)`` when ``raw`` is UTF-16LE or UTF-16BE."""
    if raw.startswith(b"\xff\xfe"):
        return "utf-16-le", 2
    if raw.startswith(b"\xfe\xff"):
        return "utf-16-be", 2
    sample = raw[:256]
    if b"<\x00" in sample or b"/\x00" in sample:
        return "utf-16-le", 0
    if b"\x00<" in sample or b"\x00/" in sample:
        return "utf-16-be", 0
    return None


def expand_anonymous_closes_bytes(data: bytes) -> bytes:
    """Return XML bytes with anonymous ``</>`` closers expanded when present."""
    raw = bytes(data or b"")
    utf16 = _detect_utf16_encoding(raw)
    if utf16 is not None:
        codec, bom_len = utf16
        text = raw[bom_len:].decode(codec)
        if "</" not in text:
            return raw
        expanded_bytes = expand_anonymous_closes_text(text).encode(codec)
        return (raw[:bom_len] + expanded_bytes) if bom_len else expanded_bytes
    if b"</" not in raw:
        return raw
    start = 3 if raw.startswith(b"\xef\xbb\xbf") else 0
    expanded, _ends, _deltas = expand_anonymous_closes(raw, start)
    return (raw[:start] + expanded) if start else expanded


def expand_anonymous_closes_text(text: str) -> str:
    """Return XML text with anonymous ``</>`` closers expanded when present."""
    raw_text = str(text or "")
    if "</" not in raw_text:
        return raw_text
    return expand_anonymous_closes_bytes(raw_text.encode("utf-8")).decode("utf-8")


def parse_pa_xml(source: bytes | str) -> ET.Element:
    """Parse XML bytes/text, expanding Pearl Abyss anonymous ``</>`` closers if needed."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        raw = bytes(source)
        try:
            return ET.fromstring(raw)
        except ET.ParseError:
            utf16 = _detect_utf16_encoding(raw)
            if utf16 is not None:
                codec, bom_len = utf16
                text = raw[bom_len:].decode(codec)
                if "</" not in text:
                    raise
                return ET.fromstring(expand_anonymous_closes_text(text))
            if b"</" not in raw:
                raise
            return ET.fromstring(expand_anonymous_closes_bytes(raw))
    text = str(source or "")
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        if "</" not in text:
            raise
        return ET.fromstring(expand_anonymous_closes_text(text))


__all__ = [
    "expand_anonymous_closes",
    "expand_anonymous_closes_bytes",
    "expand_anonymous_closes_text",
    "parse_pa_xml",
    "to_original_offset",
]
