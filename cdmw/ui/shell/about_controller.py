"""Shell About and documentation dialog surface."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from cdmw.constants import APP_TITLE, APP_VERSION
from cdmw.ui.layout_metrics import title_font_points


def _resolve_symbol(name: str) -> object:
    existing = globals().get(name)
    if existing is not None:
        return existing
    return __getattr__(name)


def __getattr__(name: str) -> object:
    if name == "AboutDialog":
        from cdmw.ui.widgets import AboutDialog

        globals()["AboutDialog"] = AboutDialog
        return AboutDialog
    if name == "build_monospace_font":
        from cdmw.ui.shell.theme_controller import build_monospace_font

        globals()["build_monospace_font"] = build_monospace_font
        return build_monospace_font
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class AboutControllerMixin:
    """About dialog, project notices, and documentation entry points."""

    def _project_text_file_candidates(self, filename: str) -> List[Path]:
        roots: List[Path] = []
        if getattr(sys, "frozen", False):
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                roots.append(Path(str(meipass)))
            roots.append(Path(sys.executable).resolve().parent)
        roots.append(Path(__file__).resolve().parents[3])
        candidates: List[Path] = []
        for root in roots:
            candidate = root / filename
            if candidate not in candidates:
                candidates.append(candidate)
        return candidates

    def _read_project_text_file(self, filename: str, fallback: str) -> str:
        for candidate in self._project_text_file_candidates(filename):
            try:
                if candidate.exists():
                    return candidate.read_text(encoding="utf-8")
            except OSError:
                continue
        return fallback

    def _read_license_text(self) -> str:
        return self._read_project_text_file(
            "LICENSE",
            "License file was not found beside this build. Check the project repository or bundled release notes.",
        )

    def _read_third_party_notices_text(self) -> str:
        return self._read_project_text_file(
            "THIRD_PARTY_NOTICES.md",
            "Third-party notices file was not found beside this build.",
        )

    def _handle_about_page_link(self, url: QUrl) -> None:
        url_text = url.toString()
        if url_text.startswith("topic:"):
            self.show_documentation_dialog(topic_id=url_text.partition(":")[2] or "overview")
            return
        QDesktopServices.openUrl(url)

    def _build_about_overview_html(self) -> str:
        # Topic links open the Wiki manual there, so this lead-in names the manual
        # instead of the built-in window's side menu and search.
        return f"""
        <p><b>{APP_TITLE} v{APP_VERSION}</b> is a Windows desktop tool for Crimson Desert archive browsing and preview, supported archive patching, DDS rebuild workflows, visible-texture editing, replacement packaging, research, and text search.</p>
        <p>Open a guide in the online manual:
        <a href="topic:documentation_index">Documentation Index</a>,
        <a href="topic:first_run_checklist">First Run Checklist</a>,
        <a href="topic:new_item_studio">Create New Item</a>,
        <a href="topic:model_library">Model Library</a>,
        <a href="topic:icon_creator">Item Icons</a>,
        <a href="topic:workflow_overview">Textures</a>,
        <a href="topic:workflow_profiles">Workflow Profiles</a>,
        <a href="topic:workflow_rules">Ordered Rules</a>,
        <a href="topic:workflow_planner_profiles">Planner Profiles</a>,
        <a href="topic:workflow_planner_paths">Planner Paths</a>,
        <a href="topic:archive_browser">Browse Archives</a>,
        <a href="topic:mesh_editor">Mesh Editor</a>,
        <a href="topic:placement_studio">Motion &amp; Combat</a>,
        <a href="topic:audio_studio">Audio &amp; Voiceover</a>,
        <a href="topic:texture_editor">Textures: Edit</a>,
        <a href="topic:replace_assistant">Textures: Replace</a>,
        <a href="topic:texture_recolor">Textures: Recolor</a>,
        <a href="topic:projects_conflicts">Drafts &amp; Mods</a>,
        <a href="topic:mod_management">Mod Management</a>,
        <a href="topic:mod_package_retrofit">Retrofit/Repackage</a>,
        <a href="topic:format_explorer">Inspect File Formats</a>,
        <a href="topic:translation_studio">Edit Translations</a>,
        <a href="topic:research">Asset Research</a>,
        <a href="topic:text_search">Search File Text</a>,
        <a href="topic:mod_packaging">Mod Packaging</a>,
        <a href="topic:profile_settings">Profile &amp; Settings</a>,
        <a href="topic:ai_connections">AI Connections (MCP)</a>,
        <a href="topic:window_layout">Window &amp; Layout</a>,
        <a href="topic:safety">Safety</a>,
        <a href="topic:faq">FAQ</a>,
        <a href="topic:troubleshooting">Troubleshooting</a>.
        </p>
            <h3>Application Areas</h3>
            <p><b>Find</b>: Browse Archives and Model Library.</p>
            <p><b>Make</b>: Create New Item, Mesh Editor, Textures, Item Icons, Motion &amp; Combat, Audio &amp; Voiceover, and Edit Translations.</p>
            <p><b>My mods</b>: Drafts &amp; Mods and Mod Management.</p>
            <p><b>Look things up</b>: Search File Text, Inspect File Formats, and Asset Research (turn it on in Settings &gt; General).</p>
            <p><b>Help &gt; Documentation</b> opens the online manual on the GitHub Wiki in your browser.</p>
            """

    def _build_about_overview_html_es(self) -> str:
        return self._build_about_overview_html()

    def _build_about_overview_html_de(self) -> str:
        return self._build_about_overview_html()

    def _build_about_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        header = QFrame()
        header.setFrameShape(QFrame.StyledPanel)
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(8, 8, 8, 8)
        header_layout.setSpacing(4)
        title_label = QLabel(f"{APP_TITLE} v{APP_VERSION}")
        title_font = QFont(title_label.font())
        title_font.setPointSizeF(title_font_points(title_font.pointSizeF(), 2))
        title_font.setBold(True)
        title_label.setFont(title_font)
        subtitle_label = QLabel(
            "Crimson Desert archive browsing, texture workflows, mesh preview/import tools, item/icon helpers, research, app profiles, and safe mod packaging."
        )
        subtitle_label.setWordWrap(True)
        subtitle_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        header_layout.addWidget(title_label)
        header_layout.addWidget(subtitle_label)
        layout.addWidget(header)

        about_tabs = QTabWidget()
        layout.addWidget(about_tabs, stretch=1)

        overview_page = QWidget()
        overview_layout = QVBoxLayout(overview_page)
        overview_layout.setContentsMargins(0, 0, 0, 0)
        overview_browser = QTextBrowser()
        overview_browser.setOpenLinks(False)
        overview_browser.anchorClicked.connect(self._handle_about_page_link)
        overview_html = self._build_about_overview_html()
        overview_browser.setProperty("_i18n_source_html", overview_html)
        overview_browser.setHtml(overview_html)
        overview_layout.addWidget(overview_browser)
        about_tabs.addTab(overview_page, "Overview")

        license_page = QWidget()
        license_layout = QVBoxLayout(license_page)
        license_layout.setContentsMargins(0, 0, 0, 0)
        license_edit = QPlainTextEdit()
        license_edit.setReadOnly(True)
        license_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        monospace_font = _resolve_symbol("build_monospace_font")(self.settings)
        license_edit.setFont(monospace_font)
        license_edit.setPlainText(self._read_license_text())
        license_layout.addWidget(license_edit)
        about_tabs.addTab(license_page, "License")

        notices_page = QWidget()
        notices_layout = QVBoxLayout(notices_page)
        notices_layout.setContentsMargins(0, 0, 0, 0)
        notices_edit = QPlainTextEdit()
        notices_edit.setReadOnly(True)
        notices_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        notices_edit.setFont(monospace_font)
        notices_edit.setPlainText(self._read_third_party_notices_text())
        notices_layout.addWidget(notices_edit)
        about_tabs.addTab(notices_page, "Third-Party Notices")

        return page

    def _build_about_intro_html(self) -> str:
        return f"""
        <p><b>{APP_TITLE} v{APP_VERSION}</b> is a Windows desktop tool for Crimson Desert archive browsing and preview, supported archive patching, DDS rebuild workflows, visible-texture editing, replacement packaging, research, and text search.</p>
        <p>Use the indexed side menu, press <b>Ctrl+K</b> to search every topic, or jump straight to:
        <a href="topic:documentation_index">Documentation Index</a>,
        <a href="topic:first_run_checklist">First Run Checklist</a>,
        <a href="topic:new_item_studio">Create New Item</a>,
        <a href="topic:model_library">Model Library</a>,
        <a href="topic:icon_creator">Item Icons</a>,
        <a href="topic:workflow_overview">Textures</a>,
        <a href="topic:workflow_profiles">Workflow Profiles</a>,
        <a href="topic:workflow_rules">Ordered Rules</a>,
        <a href="topic:workflow_planner_profiles">Planner Profiles</a>,
        <a href="topic:workflow_planner_paths">Planner Paths</a>,
        <a href="topic:archive_browser">Browse Archives</a>,
        <a href="topic:mesh_editor">Mesh Editor</a>,
        <a href="topic:placement_studio">Motion &amp; Combat</a>,
        <a href="topic:audio_studio">Audio &amp; Voiceover</a>,
        <a href="topic:texture_editor">Textures: Edit</a>,
        <a href="topic:replace_assistant">Textures: Replace</a>,
        <a href="topic:texture_recolor">Textures: Recolor</a>,
        <a href="topic:projects_conflicts">Drafts &amp; Mods</a>,
        <a href="topic:mod_management">Mod Management</a>,
        <a href="topic:mod_package_retrofit">Retrofit/Repackage</a>,
        <a href="topic:format_explorer">Inspect File Formats</a>,
        <a href="topic:translation_studio">Edit Translations</a>,
        <a href="topic:research">Asset Research</a>,
        <a href="topic:text_search">Search File Text</a>,
        <a href="topic:mod_packaging">Mod Packaging</a>,
        <a href="topic:profile_settings">Profile &amp; Settings</a>,
        <a href="topic:ai_connections">AI Connections (MCP)</a>,
        <a href="topic:window_layout">Window &amp; Layout</a>,
        <a href="topic:safety">Safety</a>,
        <a href="topic:faq">FAQ</a>,
        <a href="topic:troubleshooting">Troubleshooting</a>.
        </p>
        """

    def show_documentation_dialog(self, _checked: bool = False, topic_id: str = "") -> None:
        """Open the GitHub Wiki manual in the interface language, at ``topic_id`` when given.

        Every Documentation entry point comes here: Help > Documentation, the
        command palette, About, the first-run guide and each tool's Help link.
        The built-in window opens only when no browser can be started.
        """

        from cdmw.ui.shell import wiki_links

        language_code = str(getattr(getattr(self, "ui_localizer", None), "language_code", "") or "en")
        if not wiki_links.open_documentation(language_code, topic_id):
            self.show_builtin_documentation_dialog(topic_id=topic_id)

    def show_builtin_documentation_dialog(self, _checked: bool = False, topic_id: str = "") -> None:
        """The Help topics in a window of their own: the Wiki's source, kept for when no browser opens."""

        title, intro_html, sections = self._build_about_document_for_language(self.ui_localizer.language_code)
        # Imported here, not at module load (startup cost), but still called by its
        # own name so the localization scan sees the Help text it is given.
        from cdmw.ui.widgets import AboutDialog

        dialog = AboutDialog(
            self,
            title=title,
            intro_html=intro_html,
            sections=sections,
            initial_section_id=topic_id or "overview",
        )
        self.ui_localizer.apply(dialog)
        dialog.exec()

    def show_about_dialog(self, _checked: bool = False) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("layout_cdmw_ui_shell_about_controller_show_about_dialog_dialog")
        dialog.setWindowTitle(f"About {APP_TITLE}")
        dialog.setMinimumSize(720, 520)
        dialog.resize(920, 680)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self._build_about_page(), stretch=1)
        button_row = QHBoxLayout()
        button_row.addStretch(1)
        documentation_button = QPushButton("Documentation")
        close_button = QPushButton("Close")
        close_button.setDefault(True)
        dialog.setProperty("noMainButton", True)
        button_row.addWidget(documentation_button)
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        def _open_documentation() -> None:
            dialog.accept()
            QTimer.singleShot(0, self.show_documentation_dialog)

        documentation_button.clicked.connect(_open_documentation)
        close_button.clicked.connect(dialog.accept)
        self.ui_localizer.apply(dialog)
        dialog.exec()
