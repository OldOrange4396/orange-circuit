"""Common controls and font flags for editable drawing text."""

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import QHBoxLayout, QToolButton, QWidget

from . import i18n


TEXT_FORMAT_KEYS = ("bold", "italic", "underline")


def text_format(style):
    """Read formatting from saved drawing data, including data predating the flags."""
    saved = style if isinstance(style, dict) else {}
    return {key: bool(saved.get(key, False)) for key in TEXT_FORMAT_KEYS}


def apply_text_format(font, style):
    flags = text_format(style)
    font.setBold(flags["bold"])
    font.setItalic(flags["italic"])
    font.setUnderline(flags["underline"])
    return font


class TextFormatButtons(QWidget):
    """Word-style toggles for the current drawing text object or text style."""

    changed = Signal()

    def __init__(self, style=None, parent=None, *, preview=None):
        super().__init__(parent)
        self._buttons = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        flags = text_format(style)
        for key, glyph, label in (("bold", "B", "加粗"), ("italic", "I", "倾斜"),
                                  ("underline", "U", "下划线")):
            button = QToolButton(self)
            button.setText(glyph)
            button.setToolTip(i18n.tr(label))
            button.setAccessibleName(i18n.tr(label))
            button.setCheckable(True)
            button.setChecked(flags[key])
            button.toggled.connect(lambda _checked: self.changed.emit())
            button.setFont(apply_text_format(button.font(), {key: True}))
            button.setFixedSize(28, 26)
            self._buttons[key] = button
            layout.addWidget(button)
        layout.addStretch()
        if preview is not None:
            def refresh():
                preview.setFont(apply_text_format(preview.font(), self.values()))
            self.changed.connect(refresh)
            refresh()

    def values(self):
        return {key: button.isChecked() for key, button in self._buttons.items()}

    def set_values(self, style):
        for key, value in text_format(style).items():
            button = self._buttons[key]
            with QSignalBlocker(button):
                button.setChecked(value)
