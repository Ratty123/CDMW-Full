"""Flat navigation for the existing Mod Management workflow owners."""
from cdmw import constants
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QTabWidget


class ModManagementPages(QTabWidget):
    task_changed = Signal()

    def __init__(self, mods, repackage, merge, updates, parent=None, *, mounted=None, conflicts=None, health=None):
        super().__init__(parent)
        self.setObjectName('mod_management_pages')
        self.setDocumentMode(True)
        # Without the mod folder tools, Item Packages and Mounted in DMM are shown;
        # the retained folder-tool owners stay parented here, hidden, for callers.
        self._folder_tools = constants.MOD_FOLDER_TOOLS_ENABLED
        mods_index = self.addTab(mods, self.tr('Item Packages'))
        self.setTabToolTip(mods_index, self.tr('Manage .cdmw item packages and send them to DMM.'))
        if mounted is not None:
            mounted_index = self.addTab(mounted, self.tr('Mounted in DMM'))
            self.setTabToolTip(
                mounted_index,
                self.tr('Inspect mods DMM mounts at run time, spot file overlaps, and open modded assets.'),
            )
        # The whole-loadout pages (plan #6) are shown whether or not the folder tools are.
        if conflicts is not None:
            index = self.addTab(conflicts, self.tr('Conflicts'))
            self.setTabToolTip(index, self.tr('Mods that change the same file: which one wins, what DMM merges, and how '
                                              'a project would fit in before it is sent (Conflict Inspector).'))
        if health is not None:
            index = self.addTab(health, self.tr('After a game update'))
            self.setTabToolTip(index, self.tr('Which projects and DMM mods still fit the installed game version, and an '
                                              'update you review first for the ones CDMW made (Patch Health).'))
        self.task = QTabWidget()
        self.task.setDocumentMode(True)
        self.task.setObjectName('mod_management_package_task')
        for page, title, help_text in (
            (repackage, self.tr('Convert'), self.tr('Convert for a mod manager')),
            (merge, self.tr('Combine'), self.tr('Combine mod folders')),
            (updates, self.tr('Update'), self.tr('Update for the current game')),
        ):
            index = self.task.addTab(page, title)
            self.task.setTabToolTip(index, help_text)
        self.task.setToolTip('These tools create separate output files. Add the result from Mods when ready.')
        self.task.currentChanged.connect(lambda _index: self.task_changed.emit())
        if self._folder_tools:
            self.addTab(self.task, 'Prepare packages')
        else:
            if self.count() <= 1:
                self.tabBar().setVisible(False)
            self.task.setParent(self)
            self.task.hide()

    @property
    def folder_tools(self):
        return self._folder_tools

    def open_page(self, page):
        if self.task.indexOf(page) >= 0:
            if self._folder_tools:
                self.task.setCurrentWidget(page)
                self.setCurrentWidget(self.task)
        elif self.indexOf(page) >= 0:
            self.setCurrentWidget(page)

    def current_page(self):
        if self.currentWidget() is self.task:
            return self.task.currentWidget()
        return self.currentWidget()
