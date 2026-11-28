"""画布全选快捷键，保留文本编辑控件自身的 Ctrl+A 行为。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QGraphicsItem, QGraphicsTextItem, QListWidget, QStyle, QStyledItemDelegate


class _ExportRowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        # The native check indicator and the text share one row in every state.
        indicator = self.parent().style().pixelMetric(
            QStyle.PixelMetric.PM_IndicatorHeight, option, self.parent())
        size.setHeight(max(option.fontMetrics.height(), indicator) + 8)
        return size


class ExportCheckList(QListWidget):
    """Export picker with stable checkbox and label geometry."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("drawingExportSelection")
        self.setUniformItemSizes(True)
        self.setItemDelegate(_ExportRowDelegate(self))
        # Equal box metrics when checked, selected, focused or hovered.
        self.setStyleSheet(
            "QListWidget#drawingExportSelection::item { padding: 0px 4px;"
            " border: 1px solid transparent; }")

    def check_all(self, state):
        for row in range(self.count()):
            self.item(row).setCheckState(state)


def is_select_all(event):
    return event.matches(QKeySequence.StandardKey.SelectAll)


def select_scene_items(scene):
    if scene is None or getattr(scene, "read_only", False):
        return False
    focus = scene.focusItem()
    if isinstance(focus, QGraphicsTextItem) and (
            focus.textInteractionFlags() & Qt.TextInteractionFlag.TextEditable):
        return False
    scene.clearSelection()
    for item in scene.items():
        if item.parentItem() is None and item.isVisible() and item.isEnabled() and (
                item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable):
            item.setSelected(True)
    return True
