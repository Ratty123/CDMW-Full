"""Pure rules for gameplay tables: the `cdmw_cdpatch_v1` recipe contract, its compiler and
multi-recipe merge, and the relations between tables.

`cdmw.services.cdpatch_service` reads the game's tables and calls into these modules; nothing
here reads or writes files or archives.
"""

from __future__ import annotations

__all__: list[str] = []
