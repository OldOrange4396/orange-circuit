"""Shared pin chips and responsive grid used by the component list and remark forms."""

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QLabel, QMenu, QSizePolicy, QWidget

from . import i18n, theme


class _PinChip(QLabel):
    """元件列表中的图形化点位：可拖到图纸，单击进入放置，双击定位/放置。"""

    def __init__(self, text, payload, placed, tooltip, activated, clicked=None,
                 located=None, parent=None, *, drag_mime=None, menu_actions=None):
        super().__init__(text, parent)
        self._payload = payload
        self._activated = activated
        self._clicked = clicked
        self._located = located
        self._menu_actions = menu_actions
        self._placed = bool(placed)
        self._press = None
        self._drag_mime = drag_mime
        self.setToolTip(tooltip)
        # 已放置（绿色）点位：右键“转到位置”
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._idle_cursor = (Qt.CursorShape.OpenHandCursor if drag_mime
                             else Qt.CursorShape.PointingHandCursor)
        self.setCursor(self._idle_cursor)
        # 点位方块保持统一大小，便于按可见宽度换行。
        f = self.font()
        f.setPointSizeF(7)
        f.setBold(True)
        self.setFont(f)
        fm = self.fontMetrics()
        self.setFixedSize(max(18, fm.horizontalAdvance("MM") + 6), fm.height() + 5)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setContentsMargins(0, 0, 0, 0)
        dark = theme.is_dark(theme.current())
        if placed:
            bg, fg, bd = (("#1b3a20", "#81c784", "#43a047") if dark
                          else ("#e8f5e9", "#2e7d32", "#66bb6a"))
        else:
            bg, fg, bd = (("#3a1d1d", "#ef9a9a", "#e57373") if dark
                          else ("#ffebee", "#c62828", "#ef9a9a"))
        self._base_style = (f"QLabel{{background:{bg};color:{fg};"
                            f"border:1px solid {bd};border-radius:2px;padding:0 1px;}}")
        # 单击选中（等待放置）：紫色边框
        arm_bd = "#ce93d8" if dark else "#8e24aa"
        self._armed_style = (f"QLabel{{background:{bg};color:{fg};"
                             f"border:2px solid {arm_bd};border-radius:2px;padding:0 1px;}}")
        self.setStyleSheet(self._base_style)
        self._highlighting = False
        # 画布双击定位时的高亮样式：紫色底/字/边框（不影响红/绿已放置语义）
        hl = ("QLabel{background:#2e1a33;color:#ce93d8;border:2px solid #ba68c8;"
              "border-radius:2px;padding:0 1px;}" if dark else
              "QLabel{background:#f3e5f5;color:#6a1b9a;border:2px solid #8e24aa;"
              "border-radius:2px;padding:0 1px;}")
        self._highlight_style = hl

    def set_highlight(self, on):
        """画布双击定位高亮：紫色显示，清除时恢复原红/绿样式。"""
        self._highlighting = bool(on)
        self.setStyleSheet(self._highlight_style if on else self._base_style)

    def set_armed(self, on):
        """单击选中态：紫色边框提示“已选中，等待在图纸中点击放置”。"""
        self.setStyleSheet(self._armed_style if on else self._base_style)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            if self._drag_mime:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not self._drag_mime or self._press is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._press).manhattanLength() < 6:
            return
        self._press = None
        self.setCursor(self._idle_cursor)
        mime = QMimeData()
        mime.setData(self._drag_mime, self._payload.encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    def mouseReleaseEvent(self, event):
        pressed = self._press is not None
        self._press = None
        self.setCursor(self._idle_cursor)
        # 单击（未拖动）：进入“紫色边框 + 图纸点击放置”模式
        if (pressed and event.button() == Qt.MouseButton.LeftButton
                and self._clicked is not None):
            self._clicked(self._payload, self)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 双击：取消单击的等待态，走原有的放置/定位
        self.set_armed(False)
        if self._activated is not None:
            self._activated(self._payload)
        super().mouseDoubleClickEvent(event)

    def _show_menu(self, pos):
        """显示点位操作，已放置的点位还可定位。"""
        menu = QMenu(self)
        if self._placed and self._located is not None:
            menu.addAction(i18n.tr("转到位置"), lambda: self._located(self._payload))
        if self._menu_actions is not None:
            self._menu_actions(menu, self._payload, self._placed)
        if not menu.isEmpty():
            menu.exec(self.mapToGlobal(pos))


class PinPointGrid(QWidget):
    """按可见宽度换行的引脚点位网格。"""

    _GAP_X = 6
    _GAP_Y = 4
    _TOP = 2
    _BOTTOM = 4
    _RIGHT = 2

    def __init__(self, points, activated=None, clicked=None, located=None, parent=None, *,
                 drag_mime=None, menu_actions=None):
        super().__init__(parent)
        self.chips = []
        self._columns = 0
        for pt in points:
            chip = _PinChip(pt["text"], pt["payload"], pt.get("placed", False),
                            pt.get("tooltip", ""), activated, clicked, located, self,
                            drag_mime=drag_mime, menu_actions=menu_actions)
            self.chips.append(chip)

    def minimum_grid_width(self):
        return self.chips[0].width() + self._RIGHT if self.chips else 0

    def fit_width(self, width):
        if not self.chips:
            return 0
        chip_width = self.chips[0].width()
        chip_height = self.chips[0].height()
        pitch_x = chip_width + self._GAP_X
        pitch_y = chip_height + self._GAP_Y
        columns = max(1, min(len(self.chips), (width - self._RIGHT + self._GAP_X) // pitch_x))
        if columns != self._columns:
            self._columns = columns
            for i, chip in enumerate(self.chips):
                row, col = divmod(i, columns)
                chip.move(col * pitch_x, self._TOP + row * pitch_y)
        rows = (len(self.chips) + columns - 1) // columns
        return self._TOP + (rows - 1) * pitch_y + chip_height + self._BOTTOM
