"""Asset Research's pages in groups: one row for the group, one for its pages.

The pages stay in one tab widget with their own positions, so callers keep opening them
directly; the group row only decides which of them the tab bar shows.
"""

from __future__ import annotations

from PySide6.QtWidgets import QTabBar, QTabWidget, QWidget


class GroupedTabs(QTabWidget):
    """A tab widget whose bar shows the pages of one group at a time."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        #: Goes wherever the page's header row wants it.
        self.group_bar = QTabBar()
        self.group_bar.setObjectName("ResearchPageGroups")
        self.group_bar.setProperty("pageTabs", True)
        self.group_bar.setDrawBase(False)
        self.group_bar.setExpanding(False)
        self._pages: list[list[QWidget]] = []
        self._last_page: list[QWidget] = []
        self.group_bar.currentChanged.connect(self._group_chosen)
        self.currentChanged.connect(self._page_changed)

    def add_group(self, title: str, tooltip: str, pages: tuple[tuple[QWidget, str], ...]) -> None:
        group = [page for page, _title in pages]
        self._pages.append(group)
        self._last_page.append(group[0])
        for page, page_title in pages:
            self.addTab(page, page_title)
        index = self.group_bar.addTab(title)
        self.group_bar.setTabToolTip(index, tooltip)
        self._show_group(self.group_of(self.currentWidget()))

    def group_of(self, page: QWidget | None) -> int:
        return next((index for index, group in enumerate(self._pages) if page in group), 0)

    def _show_group(self, group_index: int) -> None:
        for index, group in enumerate(self._pages):
            for page in group:
                self.setTabVisible(self.indexOf(page), index == group_index)

    def _group_chosen(self, group_index: int) -> None:
        if 0 <= group_index < len(self._pages) and self.group_of(self.currentWidget()) != group_index:
            self._reveal(self._last_page[group_index])

    def _reveal(self, page: QWidget) -> None:
        # The page is shown first: Qt refuses to open a page that is hidden from the bar.
        self.setTabVisible(self.indexOf(page), True)
        super().setCurrentWidget(page)

    def _page_changed(self, _index: int) -> None:
        page = self.currentWidget()
        if page is None or not self._pages:
            return
        group_index = self.group_of(page)
        self._last_page[group_index] = page
        self.group_bar.setCurrentIndex(group_index)
        self._show_group(group_index)

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802 - Qt's name
        self._reveal(page)

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 - Qt's name
        page = self.widget(index)
        if page is not None:
            self._reveal(page)


__all__ = ["GroupedTabs"]
