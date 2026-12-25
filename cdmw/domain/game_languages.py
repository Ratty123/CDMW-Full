"""Plain names for the game's language folders: string tables (`eng`) and voices (`english(us)`)."""

from __future__ import annotations

GAME_LANGUAGE_NAMES = {
    "eng": "English", "kor": "Korean", "jpn": "Japanese", "tur": "Turkish",
    "spa-es": "Spanish (Spain)", "spa-mx": "Spanish (Latin America)", "fre": "French", "ger": "German",
    "ita": "Italian", "pol": "Polish", "por-br": "Portuguese (Brazil)", "zho-tw": "Chinese (Traditional)",
    "zho-cn": "Chinese (Simplified)", "ara": "Arabic", "rus": "Russian",
}

VOICE_LANGUAGE_NAMES = {
    "english(us)": "English", "korean": "Korean", "japanese": "Japanese", "chinese(prc)": "Chinese",
    "french": "French", "german": "German", "spanish(es)": "Spanish (Spain)",
    "portuguese(br)": "Portuguese (Brazil)",
}


def game_language_name(code: str) -> str:
    """The name of a string-table language, or the folder name itself when it is a new one."""

    text = str(code or "")
    return GAME_LANGUAGE_NAMES.get(text.casefold(), text)


def voice_language_name(folder: str) -> str:
    text = str(folder or "")
    return VOICE_LANGUAGE_NAMES.get(text.casefold(), text)


__all__ = ["GAME_LANGUAGE_NAMES", "VOICE_LANGUAGE_NAMES", "game_language_name", "voice_language_name"]
