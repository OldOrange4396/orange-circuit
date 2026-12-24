"""树分支标记和浏览操作图标共用的图形。"""
from PySide6.QtCore import QEvent, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QStyledItemDelegate, QStyleOptionViewItem, QTreeWidget, QTreeWidgetItem

from . import theme

SIDEBAR_INDENT = 20


def iter_tree_items(tree):
    """Walk existing items in display order without registering a Qt model iterator."""
    root = tree.invisibleRootItem()
    pending = [root.child(i) for i in reversed(range(root.childCount()))]
    while pending:
        item = pending.pop()
        yield item
        pending.extend(item.child(i) for i in reversed(range(item.childCount())))


def refresh_status_red(*trees):
    """换主题时重着色状态红字，同时保留树的选择和展开状态。"""
    target = QColor(theme.status_red())
    for tree in trees:
        for item in iter_tree_items(tree):
            for column in range(tree.columnCount()):
                if item.foreground(column).color().name() in ("#c62828", "#d99191"):
                    item.setForeground(column, target)


def branch_triangle(x, y, radius, opened, direction=1):
    if opened:
        points = (QPointF(x - radius, y - radius / 2),
                  QPointF(x + radius, y - radius / 2),
                  QPointF(x, y + radius))
    else:
        base = x - direction * radius / 2
        points = (QPointF(base, y - radius), QPointF(base, y + radius),
                  QPointF(x + direction * radius, y))
    return QPolygonF(points)


class _DeviceLeafDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        if (index.parent().isValid()
                and isinstance(index.data(Qt.ItemDataRole.UserRole), int)
                and not index.model().hasChildren(index)):
            option = QStyleOptionViewItem(option)
            option.rect.adjust(-self.parent().indentation(), 0, 0, 0)
        super().paint(painter, option, index)


class BranchTree(QTreeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.viewport().setObjectName("branchTreeViewport")
        self._sidebar_hover_row = QRect()
        self.itemExpanded.connect(self._on_fractional_relayout)
        self.itemCollapsed.connect(self._on_fractional_relayout)

    def _on_fractional_relayout(self, *_):
        if self._has_fractional_sidebar_scale():
            self.viewport().update()

    def use_sidebar_style(self, *, compact_device_leaves=False):
        self.setProperty("sidebarTree", True)
        self.setAlternatingRowColors(False)
        if compact_device_leaves:
            self.setItemDelegate(_DeviceLeafDelegate(self))

    def _has_fractional_sidebar_scale(self):
        ratio = self.viewport().devicePixelRatioF()
        return abs(ratio - round(ratio)) > 1e-6

    def viewportEvent(self, event):
        result = super().viewportEvent(event)
        event_type = event.type()
        if not self._has_fractional_sidebar_scale() or event_type not in (
                QEvent.Type.HoverMove, QEvent.Type.HoverEnter, QEvent.Type.HoverLeave):
            return result
        row = QRect()
        if event_type != QEvent.Type.HoverLeave:
            row = self.visualRect(self.indexAt(event.position().toPoint()))
        if row != self._sidebar_hover_row:
            # The rounded hover background can touch the next physical pixel
            # outside Qt's dirty row rectangle at fractional scaling.
            viewport = self.viewport()
            for rect in (self._sidebar_hover_row, row):
                if not rect.isEmpty():
                    viewport.update(0, rect.top() - 2, viewport.width(), rect.height() + 4)
            self._sidebar_hover_row = row
        return result

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if self._has_fractional_sidebar_scale():
            self.viewport().update()

    def selectionChanged(self, selected, deselected):
        super().selectionChanged(selected, deselected)
        if self._has_fractional_sidebar_scale():
            self.viewport().update()

    def drawBranches(self, painter, rect, index):
        indent = self.indentation()
        if indent <= 0 or rect.isEmpty():
            return

        rtl = self.isRightToLeft()
        direction = -1 if rtl else 1
        x = rect.left() + indent / 2 if rtl else rect.right() + 1 - indent / 2
        y = rect.top() + rect.height() / 2
        radius = min(3.5, indent * 0.34, rect.height() * 0.23)
        item = self.itemFromIndex(index)
        policy = item.childIndicatorPolicy()
        policy_type = QTreeWidgetItem.ChildIndicatorPolicy
        has_children = policy == policy_type.ShowIndicator or (
            policy != policy_type.DontShowIndicator
            and any(not item.child(i).isHidden() for i in range(item.childCount())))
        opened = has_children and self.isExpanded(index)

        painter.save()
        try:
            painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
            color = QColor(theme.icon_fg())
            sidebar = self.property("sidebarTree")
            if sidebar:
                x += direction * min(2, indent / 6)
            guide_color = QColor(color)
            guide_color.setAlpha(120)
            guide = QPen(guide_color)
            guide.setCosmetic(True)
            guide.setCapStyle(Qt.PenCapStyle.FlatCap)
            guide.setDashPattern([2, 3])
            # 以内容坐标为基准，让虚线跨行连接，滚动时也保持同一节奏。
            offset = self.verticalOffset()
            guide.setDashOffset((rect.top() + offset) % 5)
            painter.setPen(guide)
            parent = index.parent()
            guide_x = x - direction * indent
            while parent.isValid():
                painter.drawLine(QPointF(guide_x, rect.top()), QPointF(guide_x, rect.bottom() + 1))
                parent = parent.parent()
                guide_x -= direction * indent
            if opened:
                start = round(y + radius + 1)
                guide.setDashOffset((start + offset) % 5)
                painter.setPen(guide)
                painter.drawLine(QPointF(x, start), QPointF(x, rect.bottom() + 1))

            if has_children and sidebar:
                self._draw_sidebar_chevron(painter, x, y, radius, opened, direction, color)
            elif has_children:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(color, 1, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.setBrush(color if opened else Qt.BrushStyle.NoBrush)
                painter.drawPolygon(branch_triangle(x, y, radius, opened, direction))
        finally:
            painter.restore()

    @staticmethod
    def _draw_sidebar_chevron(painter, x, y, radius, opened, direction, color):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(color, 1.35, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if opened:
            points = (QPointF(x - radius, y - radius * 0.5), QPointF(x, y + radius * 0.5),
                      QPointF(x + radius, y - radius * 0.5))
        else:
            base = x - direction * radius * 0.5
            points = (QPointF(base, y - radius), QPointF(x + direction * radius * 0.5, y),
                      QPointF(base, y + radius))
        painter.drawPolyline(QPolygonF(points))
