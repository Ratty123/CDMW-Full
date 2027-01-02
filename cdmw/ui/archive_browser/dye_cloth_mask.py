"""Confirm the exact material edits before publishing them with the dye tables."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from cdmw.services.active_ui_translation import translate_active_ui_text


def confirm_cloth_shading(dialog, plans) -> bool:
    lines = []
    for plan in plans:
        lines.append(plan.entry.path)
        for change in plan.changes:
            lines.append(f"{change.part} · {change.channels} · {change.before} → {change.after}")
    prompt = QMessageBox(dialog)
    prompt.setWindowTitle(translate_active_ui_text("Adjust cloth shading"))
    prompt.setIcon(QMessageBox.Warning)
    prompt.setTextFormat(Qt.PlainText)
    prompt.setText(translate_active_ui_text("Include these shading changes in the same DMM mod?"))
    prompt.setInformativeText(translate_active_ui_text(
        "Only the listed channels lose cloth shading. Disable the old test mod. "
        "Other mods replacing the same .pac_xml can conflict."
    ) + "\n\n" + "\n".join(lines[:9]))
    if len(lines) > 9:
        prompt.setDetailedText("\n".join(lines))
    prompt.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
    prompt.setDefaultButton(QMessageBox.Cancel)
    answer = prompt.exec()
    prompt.deleteLater()
    return answer == QMessageBox.Yes
