"""树分支标记和浏览操作图标共用的图形。"""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem

from . import theme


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


class BranchTree(QTreeWidget):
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

            if has_children:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(color, 1, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.setBrush(color if opened else Qt.BrushStyle.NoBrush)
                painter.drawPolygon(branch_triangle(x, y, radius, opened, direction))
        finally:
            painter.restore()
