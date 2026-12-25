"""Tree column helpers for Research tab views."""

from __future__ import annotations

from PySide6.QtWidgets import QTreeWidget

from cdmw.ui.list_columns import ListColumns
from cdmw.ui.widgets import make_tree_columns_persistent

__all__ = [
    "make_research_tree_columns_persistent",
    "research_tree_storage_key",
]

# How far a long name, and any other long text, gives way before a column is left out.
_LEAST_NAME_CHARACTERS = 28
_LEAST_CHARACTERS = 18


def research_tree_storage_key(storage_name: str) -> str:
    return f"research/{storage_name}"


def make_research_tree_columns_persistent(
    tree: QTreeWidget,
    settings: object,
    storage_name: str,
    *,
    minimum_width: int = 56,
) -> None:
    # The first column names the row and the ones after it say less and less about it.
    ListColumns(tree, research_tree_storage_key(storage_name), range(tree.columnCount()),
                least=dict.fromkeys(range(tree.columnCount()), _LEAST_CHARACTERS) | {0: _LEAST_NAME_CHARACTERS},
                spare=0)
    make_tree_columns_persistent(tree, settings, research_tree_storage_key(storage_name), minimum_width=minimum_width)
