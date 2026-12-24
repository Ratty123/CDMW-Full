"""The two lines under a file's name in Browse Archives: how it is, and what it is."""

from __future__ import annotations

from collections.abc import Sequence

from cdmw.ui.facts_label import BAD, GOOD, PARTLY, PLAIN, QUIET

# What a status says -> how it is, and what it means in one sentence.
_STATUS = {
    "Preview OK": (GOOD, "CDMW can show this file."),
    "Readable": (GOOD, "CDMW can read this file. It has no picture or model to show."),
    "3D Preview": (GOOD, "The model is shown in 3D."),
    "Textures Linked": (GOOD, "The textures this file uses were found in the game."),
    "Textures Partial": (PARTLY, "The textures were found, but the game keeps some of them in a partly "
                                 "compressed form."),
    "Material Linked": (GOOD, "The material file that belongs to it was found."),
    "Physics Metadata": (GOOD, "A physics file belongs to it."),
    "Used by Other Files": (PLAIN, "Other game files use this one. Find Related lists them."),
    "Name Exact": (GOOD, "The item name comes from the game's own item list."),
    "Name Inferred": (PARTLY, "The item name is a guess from the file's name."),
    "DMM Companion Files": (PARTLY, "A mod mounted in DMM replaces files that belong to this one."),
}


def status_tone(status: str) -> str:
    if status in _STATUS:
        return _STATUS[status][0]
    if status.startswith("DMM: "):
        return PARTLY
    lowered = status.casefold()
    if any(word in lowered for word in ("error", "fail", "missing", "unsupported")):
        return BAD
    return PLAIN


def status_facts(line: str) -> list[tuple[str, str]]:
    """The statuses of ``line`` with their tones: the ones with a dot first, the rest after them."""

    parts = [part.strip() for part in line.split("|") if part.strip()]
    facts = [(part, status_tone(part)) for part in parts]
    return [fact for fact in facts if fact[1] != PLAIN] + [fact for fact in facts if fact[1] == PLAIN]


def status_help(facts: Sequence[tuple[str, str]]) -> str:
    """One line for every status that has an explanation."""

    return "\n".join(f"{text}: {_STATUS[text][1]}" for text, _tone in facts if text in _STATUS)


def file_facts(summary: str) -> list[tuple[str, str]]:
    """The facts of a file's ``summary``: its type and size stand out, and nothing is said twice."""

    parts = [part.strip() for part in summary.split("|") if part.strip()]
    if len(parts) < 2 or not parts[0].startswith(("." , "no extension")):
        return []
    size = parts[1]
    facts = [(parts[0], PLAIN), (size, PLAIN)]
    for part in parts[2:]:
        if part == f"Stored {size}" or part.casefold() in {"cached preview package", "preview package"}:
            continue  # Said by the size already, or about CDMW's cache: the tooltip has both.
        facts.append((part, QUIET))
    return facts


__all__ = ["file_facts", "status_facts", "status_help", "status_tone"]
