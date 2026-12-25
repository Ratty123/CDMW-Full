"""Shared QSettings reader for archive performance settings.

Both the settings tab and the main shell restore these values independently.
They must read the same keys with the same fallbacks, so the key mapping lives
here once rather than in each caller.
"""

from __future__ import annotations

from typing import Protocol

from cdmw.models import ArchivePerformanceSettings, clamp_archive_performance_settings


class _SettingsSource(Protocol):
    def value(self, key: str, default: object = None) -> object: ...


def _read_bool(settings: _SettingsSource, key: str, default: bool) -> bool:
    value = settings.value(key, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _read_int(settings: _SettingsSource, key: str, default: int) -> int:
    value = settings.value(key, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def read_archive_performance_settings(
    settings: _SettingsSource,
) -> ArchivePerformanceSettings:
    defaults = clamp_archive_performance_settings()
    return clamp_archive_performance_settings(
        ArchivePerformanceSettings(
            preview_cache_limit=_read_int(
                settings,
                "archive/preview_cache_limit",
                defaults.preview_cache_limit,
            ),
            native_preview_cache_mode=str(
                settings.value("archive/native_preview_cache_mode", defaults.native_preview_cache_mode)
                or defaults.native_preview_cache_mode
            ),
            quick_then_full_preview=_read_bool(
                settings,
                "archive/quick_then_full_preview",
                defaults.quick_then_full_preview,
            ),
            durable_exports=_read_bool(
                settings,
                "archive/durable_exports",
                defaults.durable_exports,
            ),
        )
    )


__all__ = ["read_archive_performance_settings"]
