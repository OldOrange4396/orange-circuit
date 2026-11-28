"""Shared color chooser and persistent application-wide custom swatches."""
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QLabel, QPushButton

from . import i18n


_PALETTE_KEY = "ui/custom_color_palette"
_LABELS = {
    "Basic colors": "基本颜色", "Custom colors": "自定义颜色",
    "Pick Screen Color": "从屏幕取色", "Add to Custom Colors": "添加到自定义颜色",
    "Hue:": "色相：", "Sat:": "饱和度：", "Val:": "明度：",
    "Red:": "红色：", "Green:": "绿色：", "Blue:": "蓝色：",
    "Alpha channel:": "透明度：", "HTML:": "颜色代码：",
    "OK": "确定", "Cancel": "取消",
}


def choose_color(initial, parent=None, title="选择颜色", *, alpha=False):
    settings = QSettings()
    count = QColorDialog.customCount()
    saved = settings.value(_PALETTE_KEY, [], type=list)
    for index, value in enumerate(saved[:count]):
        color = QColor(value)
        if color.isValid():
            QColorDialog.setCustomColor(index, color)

    dialog = QColorDialog(initial, parent)
    dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog)
    dialog.setOption(QColorDialog.ColorDialogOption.ShowAlphaChannel, alpha)
    dialog.setWindowTitle(i18n.tr(title))
    if i18n.lang() == i18n.LANG_ZH:
        for cls in (QLabel, QPushButton):
            for widget in dialog.findChildren(cls):
                label = _LABELS.get(widget.text().replace("&", ""))
                if label:
                    widget.setText(label)
    try:
        return dialog.selectedColor() if dialog.exec() else QColor()
    finally:
        settings.setValue(_PALETTE_KEY, [
            QColorDialog.customColor(i).name(QColor.NameFormat.HexArgb)
            for i in range(count)
        ])
        settings.sync()
        dialog.deleteLater()
