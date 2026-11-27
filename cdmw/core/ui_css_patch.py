"""Byte-level PA-CSS patching for the game's `ui/xml/**/*.css` files.

Every shipped stylesheet is strict UTF-8 with a BOM and CRLF line ends. This module
decodes exactly that (refusing anything else rather than guessing an encoding), hands
the text to the lossless parser in `cdmw.domain.ui_hud.css_document`, and encodes the
result with the same BOM. Patching is checked twice: the patched text must parse
again, and the patched file must read back with every applied value in place.

`round_trip_identical` is the no-op proof the corpus tests run on all shipped files:
decode, parse, serialise and encode must return the input bytes exactly.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional, Sequence

from cdmw.domain.ui_hud.css_delta import (
    ApplyReport,
    CssEdit,
    MergePlan,
    apply_edits,
    check_edit_value,
    diff_documents,
    merge_edit_sets,
    vanilla_value,
)
from cdmw.domain.ui_hud.css_document import CssDocument, CssParseError, parse_css

__all__ = [
    "CssMergeResult",
    "UiCssError",
    "apply_css_edits",
    "apply_css_text_edits",
    "decode_css",
    "diff_css",
    "encode_css",
    "merge_css",
    "parse_css_bytes",
    "round_trip_identical",
    "sha256",
]

MAX_CSS_BYTES = 8 * 1024 * 1024


class UiCssError(ValueError):
    """The bytes are not a stylesheet CDMW can patch without loss."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def decode_css(data: bytes) -> str:
    """Strict UTF-8 (a BOM stays in the text as U+FEFF, so encoding restores it)."""

    data = bytes(data)
    if len(data) > MAX_CSS_BYTES:
        raise UiCssError(f"the stylesheet is larger than {MAX_CSS_BYTES // (1024 * 1024)} MiB")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UiCssError(f"the stylesheet is not UTF-8 ({exc.reason} at byte {exc.start})") from exc


def encode_css(text: str) -> bytes:
    return str(text).encode("utf-8")


def parse_css_bytes(data: bytes) -> CssDocument:
    try:
        return parse_css(decode_css(data))
    except CssParseError as exc:
        raise UiCssError(str(exc)) from exc


def round_trip_identical(data: bytes) -> bool:
    return encode_css(parse_css_bytes(data).text()) == bytes(data)


def apply_css_text_edits(text: str, edits: Sequence[CssEdit]) -> tuple[str, ApplyReport]:
    """Patch one in-memory stylesheet string (e.g. `.uibinary` `inline_style`) and verify readback."""

    try:
        document = parse_css(str(text or ""))
    except CssParseError as exc:
        raise UiCssError(str(exc)) from exc
    files = {edit.file for edit in edits}
    if len(files) > 1:
        raise UiCssError("apply_css_text_edits patches one file at a time")
    for edit in edits:
        try:
            check_edit_value(edit)
        except CssParseError as exc:
            raise UiCssError(str(exc)) from exc
    try:
        report = apply_edits(document, edits)
    except CssParseError as exc:
        raise UiCssError(str(exc)) from exc
    patched_text = document.text()
    _verify(encode_css(patched_text), report)
    return patched_text, report


def apply_css_edits(data: bytes, edits: Sequence[CssEdit]) -> tuple[bytes, ApplyReport]:
    """Patch one file's bytes with its edits; refuses edits for another file."""

    document = parse_css_bytes(data)
    files = {edit.file for edit in edits}
    if len(files) > 1:
        raise UiCssError("apply_css_edits patches one file at a time")
    for edit in edits:
        try:
            check_edit_value(edit)
        except CssParseError as exc:
            raise UiCssError(str(exc)) from exc
    try:
        report = apply_edits(document, edits)
    except CssParseError as exc:
        raise UiCssError(str(exc)) from exc
    patched = encode_css(document.text())
    _verify(patched, report)
    return patched, report


def _verify(patched: bytes, report: ApplyReport) -> None:
    reread = parse_css_bytes(patched)
    # Later edits of one key win; check the final state of each key only.
    final: dict[tuple, CssEdit] = {}
    for outcome in report.outcomes:
        if outcome.status != "missing":
            final[outcome.edit.key] = outcome.edit
    for edit in final.values():
        found = vanilla_value(reread, edit)
        if edit.removes:
            if found is not None:
                raise UiCssError(f"{edit.describe()}: the property is still set after the patch")
        elif found != edit.value and reread.find(edit.path, edit.occurrences) is not None:
            raise UiCssError(f"{edit.describe()}: the patched file reads back {found!r}")
        elif reread.find(edit.path, edit.occurrences) is None and reread.find(edit.path) is None:
            raise UiCssError(f"{edit.describe()}: the patched file lost the rule")


def diff_css(file: str, vanilla: bytes, modded: bytes) -> list[CssEdit]:
    return diff_documents(file, parse_css_bytes(vanilla), parse_css_bytes(modded))


@dataclass(frozen=True, slots=True)
class CssMergeResult:
    plan: MergePlan
    files: Mapping[str, bytes]  # merged bytes per game path; empty while conflicts are open
    reports: Mapping[str, ApplyReport]


def merge_css(
    vanilla: Mapping[str, bytes],
    mods: Mapping[str, Mapping[str, bytes]],
    *,
    resolutions: Optional[Mapping[tuple, str]] = None,
) -> CssMergeResult:
    """Three-way merge of several mods' stylesheets over the shipped ones.

    `vanilla` is ``{game path: shipped bytes}``; `mods` is ``{mod name: {game path: bytes}}``.
    A mod file whose path the game does not ship is refused (there is nothing to merge
    it onto). The merged files are the shipped ones with every agreed edit applied.
    """

    edit_sets: dict[str, list[CssEdit]] = {}
    documents = {path: parse_css_bytes(data) for path, data in vanilla.items()}
    for name, files in mods.items():
        edits: list[CssEdit] = []
        for path, data in files.items():
            if path not in documents:
                raise UiCssError(f"{name} changes {path}, which the game does not ship")
            edits.extend(diff_documents(path, documents[path], parse_css_bytes(data)))
        edit_sets[name] = edits
    values = {}
    for edits in edit_sets.values():
        for edit in edits:
            values[edit.key] = vanilla_value(documents[edit.file], edit)
    plan = merge_edit_sets(edit_sets, resolutions=resolutions, vanilla_values=values)
    if not plan.resolved:
        return CssMergeResult(plan, {}, {})
    merged: dict[str, bytes] = {}
    reports: dict[str, ApplyReport] = {}
    by_file: dict[str, list[CssEdit]] = {}
    for edit in plan.edits:
        by_file.setdefault(edit.file, []).append(edit)
    for path, edits in by_file.items():
        merged[path], reports[path] = apply_css_edits(vanilla[path], edits)
    return CssMergeResult(plan, merged, reports)


def group_by_file(edits: Iterable[CssEdit]) -> dict[str, list[CssEdit]]:
    grouped: dict[str, list[CssEdit]] = {}
    for edit in edits:
        grouped.setdefault(edit.file, []).append(edit)
    return grouped
