"""One size, one weight and one place for every control: the last part of the application's style sheet.

The colours of each control stay with its rules in ``themes.py`` and ``native_tool_style.py``.
Everything about *size* is here and nowhere else: heights, paddings, corners and weights, taken
from ``cdmw.ui.layout_metrics``, which the helper's pages (Mesh Editor, Create New Item, Mod
Management) read too. ``tests/test_unified_style.py`` measures the controls at every text size and fails
when a page sets a text size of its own; ``tests/test_every_tab_fits.py`` opens every page and measures it.

What the parts look like, on every page:

* The window is the darkest layer (in a dark theme). A page's lists, forms and previews are panels
  one tone above it, with no lines around them; the gaps between the panels separate them.
* Buttons, fields, drop-downs and number boxes have one height and stand level in a row.
* The accent colour fills only a page's main button. What is chosen (a mode, a tool, a row) has the
  soft accent, so "chosen" and "press this" never look alike.
* List rows, their headers and tabs each have one height; headers start where their column starts.
* A section is a title in bold over its content, with a short bar of the accent colour before it. A
  foldable one has an arrow there and one that can be switched off its check box.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Dict

from cdmw.ui.native_tool_style import accent_bar_png_url

#: Every corner of a control, and every corner of a panel.
RADIUS = 5
PANEL_RADIUS = 8
#: Between two panels.
GAP = 8
#: How far a panel stands out from the window behind it, as a contrast ratio.
PANEL_STEP = 1.15

_BUTTONS = "QPushButton", 'QToolButton[autoRaise="false"]'
_FIELDS = "QLineEdit", "QComboBox", "QSpinBox", "QDoubleSpinBox"
_LISTS = "QListWidget", "QListView", "QTreeWidget", "QTreeView", "QTableView", "QTableWidget"
_FOLDS = "QToolButton#SectionToggle", 'QToolButton[foldHeader="true"]'
#: The rows of the tool list at the window's left edge.
_NAV = ('QToolButton[compactToolRow="true"]', 'QToolButton[compactFooterRow="true"]',
        'QPushButton[compactFooterRow="true"]')
#: What a panel is: a group, a card, and a list, tree or table that stands by itself.
_PANELS = "QGroupBox", 'QFrame[surfaceCard="true"]', 'QWidget[panel="true"]', *_LISTS
_INSIDE = "QGroupBox", 'QFrame[surfaceCard="true"]', 'QWidget[panel="true"]'


def _mix(base: str, ink: str, share: float) -> str:
    pairs = (int(base[at:at + 2], 16) * (1 - share) + int(ink[at:at + 2], 16) * share for at in (1, 3, 5))
    return "#" + "".join(f"{round(value):02x}" for value in pairs)


def _luminance(color: str) -> float:
    parts = [int(color[at:at + 2], 16) / 255 for at in (1, 3, 5)]
    red, green, blue = (part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(one: str, other: str) -> float:
    low, high = sorted((_luminance(one), _luminance(other)))
    return (high + 0.05) / (low + 0.05)


@lru_cache(maxsize=64)
def _window_behind(window: str, panel: str) -> str:
    """The window's colour, darkened until a panel on it can be told from it."""

    for share in range(0, 40, 2):
        color = _mix(window, "#000000", share / 100)
        if _contrast(color, panel) >= PANEL_STEP:
            return color
    return window


def with_tones(theme: Dict[str, str]) -> Dict[str, str]:
    """``theme`` with its layers, buttons and lines set apart by the same steps in every theme.

    Buttons and lines are the theme's panel colour with a little of its own text colour in it, and
    the window behind the panels is dark enough to show where they end. The black and white theme
    keeps its own: it is built on lines, not on tones.
    """

    if theme["window"].lower() == "#000000" and theme["border_strong"].lower() == "#ffffff":
        return dict(theme)
    panel, ink = theme["surface"], theme["text"]
    return {
        **theme,
        "window": _window_behind(theme["window"], panel),
        "border": _mix(panel, ink, 0.13),
        "button": _mix(panel, ink, 0.09),
        "button_hover": _mix(panel, ink, 0.17),
        "button_pressed": _mix(panel, ink, 0.05),
        "button_disabled": _mix(panel, ink, 0.03),
    }


def good_color(theme: Dict[str, str]) -> str:
    """Green for "this is fine", light or dark as the theme's panels need it to be read."""

    green = "#4ade80" if _luminance(theme["surface"]) < 0.4 else "#146c32"
    return _mix(green, theme["text"], 0.2)


def _each(selectors, suffix: str = "") -> str:
    return ",\n    ".join(selector + suffix for selector in selectors)


def _inside(selectors) -> str:
    return ",\n    ".join(f"{panel} {selector}" for panel in _INSIDE for selector in selectors)


def unified_stylesheet(theme: Dict[str, str], metrics: Dict[str, int]) -> str:
    control = metrics["control_min_h"]
    pad_y, pad_x, button_x = metrics["field_pad_y"], metrics["field_pad_x"], metrics["button_pad_x"]
    row, mark = metrics["row_min_h"], metrics["indicator"]
    # Panels are told apart by tone. Only the black and white theme draws their edges.
    lined = _contrast(theme["window"], theme["surface"]) < 1.1
    edge = f"1px solid {theme['border']}" if lined else "none"
    bar = accent_bar_png_url(theme["accent"], mark)
    title_bar = (f'background-image: url("{bar}"); background-repeat: no-repeat; '
                 "background-position: left center; padding: 0px 0px 0px 9px;") if bar else "padding: 0px;"
    return f"""
    {_each(_BUTTONS)} {{
        min-height: {control}px;
        max-height: {control}px;
        padding: {pad_y}px {button_x}px;
        border-radius: {RADIUS}px;
        font-weight: 400;
    }}
    QToolButton[autoRaise="false"] {{
        background: {theme["button"]};
        color: {theme["text"]};
        border: 1px solid {theme["border"]};
    }}
    QToolButton[autoRaise="false"]:hover:enabled {{
        background: {theme["button_hover"]};
        border-color: {theme["border_strong"]};
    }}
    QToolButton[autoRaise="false"]:pressed:enabled {{
        background: {theme["button_pressed"]};
    }}
    QToolButton[autoRaise="false"]:disabled {{
        color: {theme["button_disabled_text"]};
        background: {theme["button_disabled"]};
    }}
    QToolButton[autoRaise="true"] {{
        min-height: {control}px;
        max-height: {control}px;
        padding: {pad_y}px {pad_x - 2}px;
        border: 1px solid transparent;
        border-radius: {RADIUS}px;
        font-weight: 400;
    }}
    QToolButton[autoRaise="true"]:hover:enabled {{
        background: {theme["button_hover"]};
    }}
    QPushButton:checked,
    QToolButton:checked {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
        border: 1px solid {theme["accent"]};
    }}
    QPushButton:checked:hover:enabled,
    QToolButton:checked:hover:enabled {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
        border-color: {theme["text_strong"]};
    }}
    QToolButton#NavigationVisibilityToggle:checked {{
        background: transparent;
        border-color: transparent;
    }}
    QPushButton::menu-indicator,
    QToolButton::menu-indicator {{
        subcontrol-origin: padding;
        subcontrol-position: center right;
        right: 6px;
    }}
    QPushButton[hasMenu="true"],
    QToolButton[hasMenu="true"] {{
        padding-right: {button_x + 14}px;
    }}
    QToolButton[helpMark="true"],
    QPushButton[helpMark="true"] {{
        min-width: 16px;
        max-width: 16px;
        min-height: 16px;
        max-height: 16px;
        padding: 0px;
        color: {theme["text_muted"]};
        background: transparent;
        border: 1px solid {theme["border"]};
        border-radius: 9px;
    }}
    QToolButton[helpMark="true"]:hover:enabled,
    QPushButton[helpMark="true"]:hover:enabled {{
        color: {theme["text_strong"]};
        border-color: {theme["border_strong"]};
    }}
    QToolButton[iconOnly="true"],
    QPushButton[iconOnly="true"] {{
        padding: {pad_y}px 4px;
        min-width: {control}px;
    }}
    {_each(_FIELDS)} {{
        min-height: {control}px;
        max-height: {control}px;
        padding: {pad_y}px {pad_x}px;
        border-radius: {RADIUS}px;
    }}
    QComboBox {{
        padding-right: 24px;
    }}
    QSpinBox,
    QDoubleSpinBox,
    QAbstractSpinBox[cleanField="true"] {{
        min-height: {control + 2}px;
        max-height: {control + 2}px;
        padding: {pad_y - 1}px 4px {pad_y - 1}px {pad_x}px;
    }}
    QTextEdit,
    QPlainTextEdit,
    QTextBrowser {{
        padding: {pad_y}px {pad_x}px;
        border-radius: {RADIUS}px;
    }}
    {_each(_PANELS)} {{
        background: {theme["surface"]};
        border: {edge};
        border-radius: {PANEL_RADIUS}px;
    }}
    {_each(_LISTS)} {{
        padding: 4px;
    }}
    {_inside(_LISTS)} {{
        background: transparent;
        border: none;
        border-radius: 0px;
        padding: 0px;
    }}
    QComboBox QAbstractItemView {{
        padding: 2px;
    }}
    {_each(_LISTS, ":focus")} {{
        border: {edge};
    }}
    {_each(_LISTS, "::item")} {{
        height: {row}px;
        padding: 0px {pad_x - 2}px;
    }}
    QHeaderView::section {{
        height: {row}px;
        padding: 0px {pad_x}px;
        font-weight: 400;
        text-align: left;
    }}
    QCheckBox,
    QRadioButton {{
        min-height: {control}px;
        spacing: 6px;
    }}
    QCheckBox::indicator,
    QGroupBox::indicator,
    QRadioButton::indicator,
    {_each(_LISTS, "::indicator")} {{
        width: {mark - 2}px;
        height: {mark - 2}px;
        border-radius: 3px;
    }}
    QRadioButton::indicator {{
        border-radius: {mark // 2}px;
    }}
    QSlider::groove:horizontal {{
        height: 4px;
        border: none;
        border-radius: 2px;
        background: {theme["button_hover"]};
    }}
    QSlider::sub-page:horizontal {{
        border-radius: 2px;
        background: {theme["accent"]};
    }}
    QSlider::handle:horizontal {{
        width: 12px;
        height: 12px;
        margin: -4px 0px;
        border: none;
        border-radius: 6px;
        background: {theme["text"]};
    }}
    QSlider::handle:horizontal:hover {{
        background: {theme["text_strong"]};
    }}
    QSlider::sub-page:horizontal:disabled,
    QSlider::handle:horizontal:disabled {{
        background: {theme["button_disabled_text"]};
    }}
    QTabWidget::pane {{
        border-radius: 0px;
    }}
    QTabBar::tab {{
        min-height: {control}px;
        padding: {pad_y}px {button_x}px;
        margin-right: 2px;
        border-radius: 0px;
        font-weight: 400;
    }}
    QTabWidget[pageTabs="true"]::pane {{
        border: none;
        margin-top: 0px;
    }}
    QTabBar[pageTabs="true"]::tab,
    QPushButton[modeButton="true"] {{
        background: transparent;
        color: {theme["text"]};
        border: 1px solid transparent;
        border-radius: {RADIUS}px;
        margin: 0px 4px 0px 0px;
    }}
    QTabWidget[pageTabs="true"] > QTabBar::tab {{
        margin-bottom: 6px;
    }}
    QTabWidget[cornerTools="true"] > QTabBar::tab {{
        margin-bottom: 5px;
    }}
    QTabBar[pageTabs="true"]::tab:hover:!selected,
    QPushButton[modeButton="true"]:hover:enabled {{
        background: {theme["button_hover"]};
        border: 1px solid transparent;
        border-radius: {RADIUS}px;
    }}
    QTabBar[pageTabs="true"]::tab:selected,
    QPushButton[modeButton="true"]:checked,
    QPushButton[modeButton="true"]:checked:hover:enabled {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
        border: 1px solid {theme["accent_soft"]};
    }}
    QToolButton#EditorToolButton[pageTab="true"] {{
        background: transparent;
        color: {theme["text_muted"]};
        border: none;
        border-bottom: 2px solid transparent;
        border-radius: 0px;
        padding: {pad_y}px {button_x}px;
    }}
    QToolButton#EditorToolButton[pageTab="true"]:hover:enabled {{
        background: transparent;
        color: {theme["text_strong"]};
    }}
    QToolButton#EditorToolButton[pageTab="true"]:checked,
    QToolButton#EditorToolButton[pageTab="true"]:checked:hover:enabled {{
        background: transparent;
        color: {theme["text_strong"]};
        border-bottom: 2px solid {theme["accent"]};
    }}
    QToolButton#EditorToolButton[hasMenu="true"] {{
        padding-right: 22px;
    }}
    QPushButton[taskRow="true"] {{
        min-height: {control + 8}px;
        max-height: {control + 8}px;
        padding: {pad_y}px 12px;
        text-align: left;
    }}
    QPushButton[backRow="true"] {{
        background: transparent;
        color: {theme["text"]};
        border: 1px solid transparent;
        padding: {pad_y}px 8px;
        text-align: left;
    }}
    QPushButton[backRow="true"]:hover:enabled {{
        background: {theme["button_hover"]};
        color: {theme["text_strong"]};
    }}
    QFrame[rule="true"] {{
        background: {theme["border"]};
        border: none;
    }}
    QSplitter::handle:horizontal {{
        width: {GAP}px;
    }}
    QSplitter::handle:vertical {{
        height: {GAP}px;
    }}
    QFrame#CompactNavigationColumn,
    QFrame#CompactBottomStatusStrip {{
        background: transparent;
        border: none;
    }}
    {_each(_NAV)} {{
        min-height: {control}px;
        max-height: {control}px;
        background: transparent;
        color: {theme["text"]};
        border: 1px solid transparent;
        border-radius: {RADIUS}px;
        margin: 1px 0px;
        padding: 3px 8px;
        text-align: left;
    }}
    {_each(_NAV, ":hover")} {{
        background: {theme["button_hover"]};
        border: 1px solid transparent;
    }}
    {_each(_NAV, ":pressed")} {{
        background: {theme["button_pressed"]};
    }}
    {_each(_NAV, ":focus")} {{
        border: 1px solid {theme["accent"]};
    }}
    {_each(_NAV, ":checked")},
    {_each(_NAV, ":checked:hover:enabled")} {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
        border: 1px solid transparent;
    }}
    {_each(_NAV, ":disabled")} {{
        color: {theme["button_disabled_text"]};
    }}
    QToolButton[compactCategoryHeader="true"] {{
        background: transparent;
        color: {theme["text_muted"]};
        border: 1px solid transparent;
        border-radius: {RADIUS}px;
        padding: 8px 8px 2px 8px;
        text-align: left;
        font-weight: 600;
    }}
    QToolButton[compactCategoryHeader="true"]:checked,
    QToolButton[compactCategoryHeader="true"]:checked:hover:enabled {{
        background: transparent;
        color: {theme["text_muted"]};
        border: 1px solid transparent;
    }}
    QToolButton[compactCategoryHeader="true"]:hover,
    QToolButton[compactCategoryHeader="true"]:checked:hover:enabled {{
        color: {theme["text_strong"]};
    }}
    QToolButton[compactCategoryHeader="true"]:focus {{
        border: 1px solid {theme["accent"]};
    }}
    QFrame#CompactWorkspaceRail,
    QScrollArea#CompactToolScrollArea,
    QWidget#CompactToolRailContent,
    QWidget#CompactRailFooter {{
        background: transparent;
        border: none;
    }}
    QWidget#CompactRailFooter {{
        border-top: 1px solid {theme["border"]};
    }}
    QFrame[commandBar="true"],
    QFrame#CompactArchiveCommandStrip {{
        background: transparent;
        border: none;
    }}
    {_each(_FOLDS)} {{
        min-height: {control}px;
        max-height: {control}px;
        padding: {pad_y}px {pad_x - 5}px;
        background: transparent;
        color: {theme["text_strong"]};
        border: 1px solid transparent;
        border-radius: {RADIUS}px;
        text-align: left;
        font-weight: 600;
    }}
    {_each(_FOLDS, ":checked")} {{
        background: transparent;
        color: {theme["text_strong"]};
        border: 1px solid transparent;
    }}
    {_each(_FOLDS, ":hover")} {{
        background: {theme["button_hover"]};
        border: 1px solid transparent;
    }}
    QGroupBox {{
        margin-top: 0px;
        padding: {metrics["title_room"]}px 0px 0px 0px;
        font-weight: 400;
    }}
    QGroupBox::title {{
        subcontrol-origin: padding;
        subcontrol-position: top left;
        left: {pad_x}px;
        top: 5px;
        {title_bar}
        color: {theme["text_strong"]};
        font-weight: 600;
    }}
    QGroupBox[checkable="true"]::title {{
        background-image: none;
        padding: 0px;
    }}
    QGroupBox[section="true"] {{
        background: transparent;
        border: none;
        padding: {metrics["title_room"] - 4}px 0px 0px 0px;
    }}
    QGroupBox[section="true"]::title {{
        left: 0px;
        top: 2px;
    }}
    QScrollArea > QWidget > QWidget {{
        background: transparent;
    }}
    QWidget#EmptyStatePanel {{
        background: {theme["surface"]};
        border: {edge};
        border-radius: {PANEL_RADIUS}px;
    }}
    {_inside(("QWidget#EmptyStatePanel",))} {{
        background: transparent;
        border: none;
    }}
    QLabel#PreviewLabel,
    QFrame[previewWell="true"],
    PreviewScrollArea {{
        background: {theme["field"]};
        border: {edge};
        border-radius: {RADIUS}px;
        color: {theme["text_muted"]};
    }}
    PreviewScrollArea QLabel#PreviewLabel {{
        background: transparent;
        border: none;
    }}
    QLabel#EmptyStateTitle {{
        color: {theme["text"]};
        font-weight: 400;
    }}
    QLabel#PageTitle,
    QLabel#WizardTitle,
    QLabel[pageTitle="true"] {{
        padding: 0px 6px 0px 0px;
        qproperty-indent: 0;
        color: {theme["text_strong"]};
        font-weight: 600;
    }}
    QLabel[hint="true"] {{
        color: {theme["text_muted"]};
    }}
    QLabel[tone="error"],
    QLabel#HintLabel[tone="error"] {{
        color: {theme["error"]};
    }}
    QLabel[tone="warning"],
    QLabel#HintLabel[tone="warning"] {{
        color: {theme["warning_text"]};
    }}
    QLabel[tone="accent"],
    QLabel#HintLabel[tone="accent"] {{
        color: {theme["accent"]};
    }}
    QLabel#FlatSectionTitle {{
        {title_bar}
        font-weight: 600;
    }}
    """


__all__ = ["PANEL_RADIUS", "RADIUS", "unified_stylesheet", "with_tones"]
