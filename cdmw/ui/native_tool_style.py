"""Shared native workbench surface styling."""
import struct
import tempfile
import zlib
from pathlib import Path
from typing import Dict

_ACCENT_BAR_CACHE: dict[tuple[str, int], str] = {}
_CHEVRON_CACHE: dict[tuple[str, bool], str] = {}
_SPLITTER_LINE_CACHE: dict[tuple[str, int, int, int], str] = {}


def _solid_rgba_png_bytes(width: int, height: int, r: int, g: int, b: int, a: int) -> bytes:
    """Encode a tiny solid-color RGBA PNG without invoking Qt/SVG at repaint time."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    row = b"\x00" + bytes((r, g, b, a)) * width
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def _hex_to_rgb(color_hex: str, fallback: tuple[int, int, int] = (128, 128, 128)) -> tuple[int, int, int]:
    raw = str(color_hex or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return fallback
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return fallback


def _rgba_css(color_hex: str, alpha: int) -> str:
    r, g, b = _hex_to_rgb(color_hex)
    return f"rgba({r}, {g}, {b}, {max(0, min(255, int(alpha)))})"


def _is_light_hex(color_hex: str) -> bool:
    r, g, b = _hex_to_rgb(color_hex, (24, 24, 24))
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) >= 145.0


def _chevron_png_url(color_hex: str, *, up: bool = False) -> str:
    """The arrow of a drop-down or number box, as a PNG.

    Not an SVG: the packaged app leaves Qt's SVG image plugin out, and every drop-down box
    then had no arrow. Drawn at four times its size, so it stays sharp on a scaled display.
    """

    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen

    color = str(color_hex or "#9ca3af").strip()
    key = (color, bool(up))
    cached = _CHEVRON_CACHE.get(key)
    if cached and Path(cached).exists():
        return Path(cached).as_posix()
    tag = "".join(ch for ch in color if ch.isalnum()) or "default"
    folder = Path(tempfile.gettempdir()) / "cdmw_qss_icons"
    path = folder / f"chevron_{'up' if up else 'down'}_{tag}.png"
    image = QImage(48, 32, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(color), 6.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        outer, tip = (24.0, 8.0) if up else (8.0, 24.0)
        painter.drawPolyline([QPointF(8, outer), QPointF(24, tip), QPointF(40, outer)])
    finally:
        painter.end()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if not image.save(str(path), "PNG"):
            return ""
    except OSError:
        return ""
    _CHEVRON_CACHE[key] = str(path)
    return path.as_posix()


def accent_bar_png_url(color_hex: str, height: int) -> str:
    """The short upright bar before a section's title, with a copy for scaled displays."""

    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    color = str(color_hex or "#9ca3af").strip()
    key = (color, int(height))
    cached = _ACCENT_BAR_CACHE.get(key)
    if cached and Path(cached).exists():
        return Path(cached).as_posix()
    tag = "".join(ch for ch in color if ch.isalnum()) or "default"
    folder = Path(tempfile.gettempdir()) / "cdmw_qss_icons"
    path = folder / f"bar_{height}_{tag}.png"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for scale, file in ((1, path), (2, path.with_name(f"{path.stem}@2x.png"))):
            image = QImage(3 * scale, height * scale, QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(color))
                painter.drawRoundedRect(QRectF(0, 0, 3 * scale, height * scale), 1.5 * scale, 1.5 * scale)
            finally:
                painter.end()
            if not image.save(str(file), "PNG"):
                return ""
    except OSError:
        return ""
    _ACCENT_BAR_CACHE[key] = str(path)
    return path.as_posix()


def _splitter_line_png_url(
    color_hex: str,
    *,
    width: int,
    height: int,
    opacity_pct: int = 100,
) -> str:
    color = str(color_hex or "#4b5563").strip()
    pct = max(0, min(100, int(opacity_pct)))
    key = (color, int(width), int(height), pct)
    cached = _SPLITTER_LINE_CACHE.get(key)
    if cached and Path(cached).exists():
        return Path(cached).as_posix()
    tag = "".join(ch for ch in color if ch.isalnum()) or "default"
    folder = Path(tempfile.gettempdir()) / "cdmw_qss_icons"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"splitter_{width}x{height}_{tag}_{pct}.png"
        r, g, b = _hex_to_rgb(color)
        alpha = max(0, min(255, int(round(255 * pct / 100.0))))
        png = _solid_rgba_png_bytes(int(width), int(height), r, g, b, alpha)
        if not path.exists() or path.read_bytes() != png:
            path.write_bytes(png)
    except OSError:
        return ""
    _SPLITTER_LINE_CACHE[key] = str(path)
    return path.as_posix()


def _image_rule(url: str) -> str:
    return f"image: url({url});" if url else ""


def _bg_image_rule(url: str, repeat: str) -> str:
    if not url:
        return ""
    return f"background-image: url({url}); background-repeat: {repeat}; background-position: center;"

_NATIVE_TOOL_QSS = """
    QWidget#FlatSectionHeader,
    QWidget#EmptyStatePanel,
    QWidget[compactFlatSurface="true"],
    QFrame[compactFlatSurface="true"],
    QGroupBox[compactFlatSurface="true"],
    QFrame#FlatSectionBody,
    QFrame#SectionBody,
    QFrame#WorkflowProfilePanel,
    QFrame#DdsFlowPanel,
    QFrame#DdsFlowRow,
    QFrame#GuidancePanel,
    QFrame#GuidanceRow,
    QFrame#EditorSectionBody,
    QFrame#EditorActionPane,
    QWidget#EditorLeftSidebar,
    QWidget#EditorInspectorSidebar {{
        background: transparent;
        border: none;
        border-radius: 0px;
    }}
    QGroupBox {{
        background: {surface};
        border: 1px solid {border};
    }}
    QGroupBox::title {{
        subcontrol-origin: padding;
        subcontrol-position: top left;
        left: 8px;
        top: 5px;
        margin: 0px;
        color: {text_muted};
        background: transparent;
    }}
    QWidget[compactStructural="true"],
    QFrame[compactStructural="true"],
    QGroupBox[compactStructural="true"] {{
        background: transparent;
        border: none;
        border-radius: 0px;
        margin-top: 0px;
        padding: 0px;
    }}
    QFrame#CompactNavigationColumn {{
        background: {field_alt};
        border: none;
        border-right: 1px solid {border};
    }}
    QFrame#CompactBottomStatusStrip {{
        background: {surface};
        border: none;
        border-top: 1px solid {border};
        border-radius: 0px;
    }}
    QPushButton#CompactActivityToggle {{
        background: transparent;
        color: {text};
        border: 1px solid transparent;
        border-radius: 4px;
        padding: 2px 8px;
        min-height: 18px;
        font-weight: 400;
    }}
    QPushButton#CompactActivityToggle:hover:enabled {{
        background: {button_hover};
        border-color: {border};
        color: {text_strong};
    }}
    QPushButton#CompactActivityToggle:checked {{
        background: {accent_soft};
        color: {text_strong};
        border: 1px solid {accent};
        padding: 2px 8px;
        min-height: 18px;
        font-weight: 600;
    }}
    QPushButton#CompactActivityToggle:checked:hover {{
        background: {accent_soft};
        color: {text_strong};
        border-color: {accent};
    }}
    QFrame#CompactActivityDrawer {{
        background: {field_alt};
        border: none;
        border-top: 1px solid {border};
        border-radius: 0px;
    }}
    QLabel#CompactDrawerTitle,
    QLabel#SectionHeader {{
        color: {text_strong};
        font-weight: 600;
        background: transparent;
    }}
    QFrame[surfaceCard="true"],
    QFrame[commandBar="true"],
    QFrame[footerBar="true"],
    QFrame#CompactArchiveCommandStrip {{
        background: {surface};
        border: 1px solid {border};
        border-radius: 6px;
    }}
    QFrame[highlightRow="true"] {{
        background: {field_alt};
        border: 1px solid {border};
        border-radius: 4px;
    }}
    QToolButton#SectionToggle {{
        background: transparent;
        color: {text_strong};
        border: none;
        border-radius: 4px;
        text-align: left;
        font-weight: 600;
        padding: 4px 4px;
    }}
    QToolButton#SectionToggle:hover {{
        background: {button_hover};
    }}
    QToolButton#SectionToggle:checked {{
        background: {surface_alt};
    }}
    QFrame#EditorToolGroupLine {{
        background: {border};
        border: none;
    }}
    QToolButton#EditorToolButton {{
        background: transparent;
        border: none;
        border-radius: 4px;
        text-align: left;
        padding: 3px 6px;
    }}
    QToolButton#EditorToolButton:hover {{
        background: {button_hover};
    }}
    QToolButton#EditorToolButton:checked,
    QToolButton#EditorToolButton:checked:hover {{
        background: {accent_soft};
        color: {text_strong};
        border: none;
    }}
    QToolButton#EditorToolButton:disabled {{
        background: transparent;
        color: {button_disabled_text};
        border: none;
    }}
    QToolButton#CompactArchiveSelectButton,
    QToolButton#CompactArchiveFindButton,
    QToolButton#CompactArchiveActionsButton,
    QToolButton#CompactArchiveMoreFiltersButton {{
        background: {button};
        color: {text};
        border: 1px solid {border};
    }}
    QToolButton#CompactArchiveSelectButton:hover:enabled,
    QToolButton#CompactArchiveFindButton:hover:enabled,
    QToolButton#CompactArchiveActionsButton:hover:enabled,
    QToolButton#CompactArchiveMoreFiltersButton:hover:enabled {{
        background: {button_hover};
        border-color: {border_strong};
    }}
    QToolButton#CompactArchiveSelectButton:pressed:enabled,
    QToolButton#CompactArchiveFindButton:pressed:enabled,
    QToolButton#CompactArchiveActionsButton:pressed:enabled,
    QToolButton#CompactArchiveMoreFiltersButton:pressed:enabled,
    QToolButton#CompactArchiveFindButton:open:enabled,
    QToolButton#CompactArchiveActionsButton:open:enabled,
    QToolButton#CompactArchiveMoreFiltersButton:open:enabled {{
        background: {accent_soft};
        color: {text_strong};
        border-color: {accent};
    }}
    QToolButton#CompactArchiveSelectButton:focus,
    QToolButton#CompactArchiveFindButton:focus,
    QToolButton#CompactArchiveActionsButton:focus,
    QToolButton#CompactArchiveMoreFiltersButton:focus {{
        outline: none;
        border-color: {accent};
    }}
    QToolButton#CompactArchiveSelectButton:disabled,
    QToolButton#CompactArchiveFindButton:disabled,
    QToolButton#CompactArchiveActionsButton:disabled,
    QToolButton#CompactArchiveMoreFiltersButton:disabled {{
        color: {button_disabled_text};
        background: {button_disabled};
        border-color: {border};
    }}
    QToolButton#CompactArchiveFindButton::menu-indicator,
    QToolButton#CompactArchiveActionsButton::menu-indicator,
    QToolButton#CompactArchiveMoreFiltersButton::menu-indicator {{
        subcontrol-position: right center;
        right: 6px;
    }}
    QPushButton::menu-indicator,
    QToolButton::menu-indicator {{
        {combo_chevron}
        width: 10px;
        height: 7px;
    }}
    QPushButton[primaryAction="true"]::menu-indicator {{
        {primary_chevron}
    }}
    QPushButton::menu-indicator:disabled,
    QToolButton::menu-indicator:disabled {{
        {combo_chevron_disabled}
    }}
    QPushButton,
    QFrame#MeshEditorEntryBar QPushButton,
    QFrame#MeshEditorDraftChoiceCard QPushButton,
    QPushButton#MeshEditorHairMenu {{
        background: {button};
        color: {text};
        border: 1px solid {border};
    }}
    QPushButton:hover:enabled,
    QFrame#MeshEditorEntryBar QPushButton:hover:enabled,
    QFrame#MeshEditorDraftChoiceCard QPushButton:hover:enabled,
    QPushButton#MeshEditorHairMenu:hover:enabled {{
        background: {button_hover};
        border-color: {border_strong};
    }}
    QPushButton:pressed:enabled,
    QFrame#MeshEditorEntryBar QPushButton:pressed:enabled,
    QFrame#MeshEditorDraftChoiceCard QPushButton:pressed:enabled,
    QPushButton#MeshEditorHairMenu:pressed:enabled {{
        background: {button_pressed};
    }}
    QPushButton:checked {{
        color: {accent_text};
        background: {accent};
        border-color: {accent};
    }}
    QPushButton:checked:hover {{
        color: {text_strong};
        background: {accent_soft};
        border-color: {accent};
    }}
    /* Create New Item's effect toolbar keeps its eight icon buttons on one row. */
    QPushButton#EditorPrimaryButton,
    QPushButton[newItemPrimary="true"],
    QPushButton[primaryAction="true"] {{
        color: {accent_text};
        background: {accent};
        border-color: {accent};
    }}
    QPushButton#EditorPrimaryButton:hover:enabled,
    QPushButton[newItemPrimary="true"]:hover:enabled,
    QPushButton[primaryAction="true"]:hover:enabled {{
        color: {text_strong};
        background: {accent_soft};
        border-color: {accent};
    }}
    QPushButton:disabled,
    QPushButton#EditorPrimaryButton:disabled,
    QPushButton[newItemPrimary="true"]:disabled,
    QPushButton[primaryAction="true"]:disabled {{
        color: {button_disabled_text};
        background: {button_disabled};
        border-color: {border};
    }}
    QLineEdit,
    QTextEdit,
    QPlainTextEdit,
    QTextBrowser,
    QComboBox,
    QSpinBox,
    QDoubleSpinBox {{
        background: {field};
        border: 1px solid {border};
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 22px;
        border: none;
    }}
    QComboBox::down-arrow {{
        {combo_chevron}
        width: 10px;
        height: 7px;
        border: none;
        margin-right: 4px;
    }}
    QComboBox::down-arrow:disabled {{
        {combo_chevron_disabled}
    }}
    QSpinBox::up-button,
    QSpinBox::down-button,
    QDoubleSpinBox::up-button,
    QDoubleSpinBox::down-button {{
        subcontrol-origin: border;
        width: 18px;
        border: none;
        background: transparent;
    }}
    QSpinBox::up-button,
    QDoubleSpinBox::up-button {{
        subcontrol-position: top right;
        margin: 2px 2px 0px 0px;
    }}
    QSpinBox::down-button,
    QDoubleSpinBox::down-button {{
        subcontrol-position: bottom right;
        margin: 0px 2px 2px 0px;
    }}
    QSpinBox::up-button:hover,
    QSpinBox::down-button:hover,
    QDoubleSpinBox::up-button:hover,
    QDoubleSpinBox::down-button:hover {{
        background: {button_hover};
        border-radius: 2px;
    }}
    QSpinBox::up-arrow,
    QDoubleSpinBox::up-arrow {{
        {spin_up}
        width: 9px;
        height: 6px;
    }}
    QSpinBox::down-arrow,
    QDoubleSpinBox::down-arrow {{
        {combo_chevron}
        width: 9px;
        height: 6px;
    }}
    QSpinBox::up-arrow:disabled,
    QSpinBox::up-arrow:off,
    QDoubleSpinBox::up-arrow:disabled,
    QDoubleSpinBox::up-arrow:off {{
        {spin_up_disabled}
    }}
    QSpinBox::down-arrow:disabled,
    QSpinBox::down-arrow:off,
    QDoubleSpinBox::down-arrow:disabled,
    QDoubleSpinBox::down-arrow:off {{
        {combo_chevron_disabled}
    }}
    QLineEdit:hover,
    QTextEdit:hover,
    QPlainTextEdit:hover,
    QTextBrowser:hover,
    QComboBox:hover,
    QSpinBox:hover,
    QDoubleSpinBox:hover {{
        border-color: {border_strong};
    }}
    QLineEdit:focus,
    QTextEdit:focus,
    QPlainTextEdit:focus,
    QTextBrowser:focus,
    QComboBox:focus,
    QSpinBox:focus,
    QDoubleSpinBox:focus,
    QAbstractSpinBox[cleanField="true"]:focus {{
        border-color: {accent};
    }}
    QAbstractSpinBox[cleanField="true"] {{
        padding: 3px 8px;
    }}
    QAbstractSpinBox[cleanField="true"][inCell="true"] {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 4px;
        margin: 0px 4px;
    }}
    QAbstractSpinBox[cleanField="true"][inCell="true"]:hover {{
        border: 1px solid {border_strong};
        background: {field};
    }}
    QAbstractSpinBox[cleanField="true"][inCell="true"]:focus {{
        border: 1px solid {accent};
        background: {field};
    }}
    QListWidget,
    QListView,
    QTreeWidget,
    QTreeView,
    QTableView,
    QTableWidget {{
        background: {field};
        border: 1px solid {border};
        outline: 0;
    }}
    QListWidget,
    QListView,
    QTreeWidget,
    QTreeView[cdmwUnifiedList="true"],
    QTableView,
    QTableWidget {{
        gridline-color: transparent;
        show-decoration-selected: 1;
        selection-background-color: {accent_soft};
        selection-color: {text_strong};
    }}
    QFrame[surfaceCard="true"] QListWidget,
    QFrame[surfaceCard="true"] QListView,
    QFrame[surfaceCard="true"] QTreeWidget,
    QFrame[surfaceCard="true"] QTreeView[cdmwUnifiedList="true"],
    QFrame[surfaceCard="true"] QTableView,
    QFrame[surfaceCard="true"] QTableWidget {{
        background: transparent;
        border: none;
        border-radius: 0px;
        padding: 0px;
    }}
    QListWidget:focus,
    QListView:focus,
    QTreeWidget:focus,
    QTreeView:focus,
    QTableView:focus,
    QTableWidget:focus {{
        border-color: {border_strong};
    }}
    QListWidget::item:hover:!selected,
    QListView::item:hover:!selected,
    QTreeWidget::item:hover:!selected,
    QTreeView[cdmwUnifiedList="true"]::item:hover:!selected,
    QTreeWidget::branch:hover:!selected,
    QTreeView[cdmwUnifiedList="true"]::branch:hover:!selected {{
        background: {button_hover};
    }}
    QListWidget::item:selected:active,
    QListView::item:selected:active,
    QTreeWidget::item:selected:active,
    QTreeView[cdmwUnifiedList="true"]::item:selected:active,
    QTableView::item:selected:active,
    QTableWidget::item:selected:active,
    QTreeWidget::branch:selected:active,
    QTreeView[cdmwUnifiedList="true"]::branch:selected:active {{
        background: {accent_soft};
        color: {text_strong};
    }}
    QListWidget::item:selected:!active,
    QListView::item:selected:!active,
    QTreeWidget::item:selected:!active,
    QTreeView[cdmwUnifiedList="true"]::item:selected:!active,
    QTableView::item:selected:!active,
    QTableWidget::item:selected:!active,
    QTreeWidget::branch:selected:!active,
    QTreeView[cdmwUnifiedList="true"]::branch:selected:!active {{
        background: {selection_inactive};
        color: {text_strong};
    }}
    QHeaderView::section {{
        background: {surface};
        color: {text_muted};
        border: none;
        border-bottom: 1px solid {border};
    }}
    QTableView QHeaderView,
    QTreeWidget QHeaderView,
    QTreeView[cdmwUnifiedList="true"] QHeaderView {{
        background: transparent;
        border: none;
    }}
    QTableView QHeaderView::section,
    QTreeWidget QHeaderView::section,
    QTreeView[cdmwUnifiedList="true"] QHeaderView::section {{
        background: transparent;
        color: {text_muted};
        border: none;
        border-bottom: 1px solid {border};
        text-align: left;
    }}
    QTableView QHeaderView::section:hover,
    QTreeWidget QHeaderView::section:hover,
    QTreeView[cdmwUnifiedList="true"] QHeaderView::section:hover {{
        background: {button_hover};
        color: {text_strong};
    }}
    QTableCornerButton::section {{
        background: transparent;
        border: none;
        border-bottom: 1px solid {border};
    }}
    QTableView QAbstractSpinBox[cleanField="true"][inCell="true"] {{
        background: {field};
        color: {text};
        border: 1px solid {border};
        border-radius: 4px;
    }}
    QScrollArea {{
        background: transparent;
        border: none;
        border-radius: 0px;
        padding: 0px;
    }}
    QAbstractScrollArea::corner,
    QWidget#qt_scrollarea_hcontainer,
    QWidget#qt_scrollarea_vcontainer {{
        background: transparent;
        border: none;
    }}
    QGraphicsView {{
        border-radius: 6px;
        padding: 1px;
    }}
    QSplitter::handle {{
        background: transparent;
        border: none;
        image: none;
    }}
    QSplitter::handle:horizontal:hover,
    QSplitter::handle:horizontal:pressed {{
        {splitter_h_hover}
    }}
    QSplitter::handle:vertical:hover,
    QSplitter::handle:vertical:pressed {{
        {splitter_v_hover}
    }}
    QCheckBox {{
        spacing: 6px;
    }}
    QCheckBox::indicator,
    QProgressBar,
    QProgressBar::chunk {{
        border-radius: 3px;
    }}
    QTabWidget::pane {{
        border: none;
        border-top: 1px solid {border};
        border-radius: 0px;
        background: transparent;
        margin-top: -1px;
    }}
    QTabBar::tab {{
        background: transparent;
        color: {text_muted};
        border: none;
        border-bottom: 2px solid transparent;
    }}
    QTabBar::tab:hover:!selected {{
        color: {text_strong};
        background: {surface};
        border-top-left-radius: 4px;
        border-top-right-radius: 4px;
    }}
    QTabBar::tab:selected {{
        color: {text_strong};
        background: transparent;
        border-bottom: 2px solid {accent};
    }}
    QTabBar#MeshEditorDocumentTabs::tab {{
        padding: 3px 10px;
        margin-right: 2px;
    }}
    QScrollBar:vertical {{
        background: transparent;
        border: none;
        border-radius: 0px;
        width: 8px;
        margin: 2px 1px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        border: none;
        border-radius: 0px;
        height: 8px;
        margin: 1px 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {scrollbar_handle};
        border: none;
        border-radius: 3px;
        min-height: 28px;
    }}
    QScrollBar::handle:horizontal {{
        background: {scrollbar_handle};
        border: none;
        border-radius: 3px;
        min-width: 28px;
    }}
    QScrollBar::handle:vertical:hover,
    QScrollBar::handle:horizontal:hover {{
        background: {border_strong};
        border: none;
    }}
    QScrollBar::handle:vertical:pressed,
    QScrollBar::handle:horizontal:pressed {{
        background: {accent};
        border: none;
    }}
    QScrollBar::add-line,
    QScrollBar::sub-line {{
        background: transparent;
        border: none;
        width: 0px;
        height: 0px;
    }}
    QScrollBar::add-page,
    QScrollBar::sub-page {{
        background: transparent;
        border: none;
    }}
    QLabel#WarningBadge {{
        border-radius: 4px;
        padding: 2px 7px;
    }}
    QLabel#PreviewLabel,
    QLabel#DdsFlowChip,
    QLabel#DdsFlowValue,
    QLabel#GuidanceChip,
    QLabel#GuidanceValue,
    QLabel#ArchivePreviewHealthLabel[attention="true"] {{
        border-radius: 4px;
    }}
    QFrame#WorkflowProfilePanel[profileRole="identity"] {{
        border-left: 3px solid #38bdf8;
    }}
    QFrame#WorkflowProfilePanel[profileRole="dds"] {{
        border-left: 3px solid #22c55e;
    }}
    QFrame#WorkflowProfilePanel[profileRole="ncnn"] {{
        border-left: 3px solid #a78bfa;
    }}
    QFrame#WorkflowProfilePanel[profileRole="correction"] {{
        border-left: 3px solid #f59e0b;
    }}
    QFrame#GuidanceRow[guidanceRole="warning"],
    QFrame#GuidanceRow[guidanceRole="override"] {{
        background: {warning_bg};
        border: 1px solid {warning_border};
        border-radius: 4px;
    }}
    QFrame#MeshEditorEntryBar {{
        border-radius: 0px;
        border: none;
    }}
    """


def native_tool_stylesheet(theme: Dict[str, str]) -> str:
    params = dict(theme)
    light_theme = _is_light_hex(theme.get("window", "#151719"))
    high_contrast = (
        str(theme.get("window", "")).lower() == "#000000"
        and str(theme.get("border_strong", "")).lower() == "#ffffff"
    )
    accent_hex = theme.get("accent", "#e06f3e")
    border_strong_hex = theme.get("border_strong", "#5a626a")

    line_2x1 = _splitter_line_png_url(accent_hex, width=2, height=1, opacity_pct=95)
    line_1x2 = _splitter_line_png_url(accent_hex, width=1, height=2, opacity_pct=95)

    params["splitter_h_hover"] = _bg_image_rule(line_2x1, "repeat-y")
    params["splitter_v_hover"] = _bg_image_rule(line_1x2, "repeat-x")
    params["scrollbar_handle"] = _rgba_css(
        border_strong_hex,
        220 if high_contrast else (180 if light_theme else 145),
    )
    params["selection_inactive"] = theme["accent_soft"]  # chosen looks the same in every list
    ink, dimmed = theme.get("text_muted", "#9ca3af"), theme.get("button_disabled_text", "#6b7280")
    params["combo_chevron"] = _image_rule(_chevron_png_url(ink))
    params["primary_chevron"] = _image_rule(_chevron_png_url(theme.get("accent_text", ink)))
    params["combo_chevron_disabled"] = _image_rule(_chevron_png_url(dimmed))
    params["spin_up"] = _image_rule(_chevron_png_url(ink, up=True))
    params["spin_up_disabled"] = _image_rule(_chevron_png_url(dimmed, up=True))
    return _NATIVE_TOOL_QSS.format_map(params)
