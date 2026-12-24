"""主窗口：EPLAN 风格布局 —— 左上图纸导航树、左下当前页元件列表、中央画布、右侧设备库。"""
import json
import hashlib
import math
import os
import re
import sqlite3
import time
from copy import deepcopy
from uuid import uuid4

from .export_target import check_export_target, export_error_message

from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QMarginsF, QMimeData, QPoint, QRect,
                            QRegularExpression,
                            QRectF, QSettings, QSignalBlocker, QSize, QSizeF, Qt,
                            QPointF, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QBrush, QColor, QCursor, QDesktopServices, QDrag, QFont,
                           QFontMetrics, QIcon,
                           QImage, QImageReader, QKeySequence, QLinearGradient, QPageSize, QPainter,
                           QPainterPath, QPalette, QPdfWriter, QPen, QPicture, QPixmap,
                           QRegularExpressionValidator, QRegion, QTransform,
                           QWheelEvent)
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QApplication, QCheckBox,
                               QComboBox, QDialog,
                               QDialogButtonBox, QDockWidget, QFileDialog, QFontComboBox,
                               QFormLayout, QFrame, QGridLayout,
                               QGroupBox, QGraphicsItem, QGraphicsOpacityEffect,
                               QGraphicsScene, QGraphicsTextItem,
                               QGraphicsView, QHBoxLayout, QHeaderView, QInputDialog,
                               QKeySequenceEdit,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QRadioButton,
                               QScrollArea,
                               QSpinBox, QSlider, QSplitter, QStackedWidget, QStyle,
                               QStyledItemDelegate, QStyleOptionToolButton, QStyleOptionViewItem,
                               QStylePainter, QToolBar, QTabBar, QTabWidget,
                               QTableWidget, QTableWidgetItem, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QLineEdit,
                               QLabel, QListWidget, QListWidgetItem, QDoubleSpinBox,
                               QSizePolicy, QPlainTextEdit)

from . import (canvas_background, category_icons, category_presentation, drawing_icons,
               drawing_languages, harness_config, theme, work_timer)
from .category_icon_dialog import CategoryIconDialog
from .cabinet_text_style import (DIMENSION_SIZE_KEY, DIMENSION_SNAP_SIZE_KEY,
                                 DIMENSION_SNAP_SIZE_RANGE, NameStyleEditor,
                                 default_dimension_size, default_name_style, dimension_snap_size,
                                 persist_project_text_styles, save_default_dimension_size,
                                 save_default_name_style)
from .symbol_help import show_symbol_help
from .usage_help import show_usage_help, show_usage_manual
from .theme import ORDER as THEME_ORDER
from .theme import normalize as _theme_normalize
from . import i18n
from . import APP_VERSION
from .branch_tree import SIDEBAR_INDENT, BranchTree, iter_tree_items
from .layout_state import remember_header, remember_splitter
from .text_format import TextFormatButtons, apply_text_format
from .canvas import (ANNOT_DEFAULT_WIDTH, ANNOT_FONT_FAMILY_KEY, ANNOT_FONT_SIZE_DEFAULT,
                     ANNOT_FONT_SIZE_KEY, ANNOT_HORIZ_SIDE_KEY, ANNOT_MAX_DIST_DEFAULT,
                     ANNOT_MAX_DIST_KEY, ANNOT_SLASH_COLOR_KEY, ANNOT_TEXT_COLOR_KEY,
                     ANNOT_VERT_SIDE_KEY, ANNOT_TEXT_FORMAT_KEY, DEFAULT_DIVIDER_COLOR, DEFAULT_SCHEMATIC_WIRE_COLOR, GRID,
                     BRANCH_PASS_THROUGH_CATEGORIES, REPEAT_CONNECT_MODES, WIRE_DRAW_MODES,
                     apply_line_style, clear_wire_designation, SchematicScene,
                     SchematicView, CrossBlockItem, CrossRefNoteItem,
                     DeviceItem, ImageItem, ShapeItem, TextNoteItem, WireItem, INK, color_to_str,
                     cross_block_wire_names, cross_blocks_by_uid, css_background, pick_color_alpha,
                     wire_bundles, wire_color_hex)
from .db import (Database, FRAME_CHANGE_COLUMNS, FRAME_CHANGE_ROWS, FRAME_CONTENT_KEYS, harness_page_numbers,
                 MOUNT_NAMES, PARTS_DOC_FOLDER, connector_remark_key, supports_connector_remarks,
                 WIRE_DEFAULTS, WIRE_LINE_WIDTHS, WIRE_LINE_TYPES, WIRE_SPACING_RANGE, line_spacing,
                 frame_size_px, point_remark_key, terminal_pin_label, terminal_sequence, uses_pin_level_symbols,
                 wire_pin_removal_updates)
from .schematic_remarks import (CROSS_TABLE_FIELDS, CROSS_TABLE_STYLE_KEY, DeviceRemarkItem,
                                PART_REMARK, STYLE_KEY, cross_table_style, remark_style, remark_text)
from .device_dialog import CategoryManagerDialog, DeviceLibraryDialog, NewDeviceDialog
from .project_device_sync import confirm_called_device_sync
from .gallery import (configured_gallery_dir, default_gallery_root, reset_gallery,
                      set_gallery_dir, warmup_gallery)
from .gallery_ui import GalleryDialog
from .project_filenames import project_filename, project_import_location, project_name
from .image_asset_library import ImageAssetLibrary
from .import_progress import ExportProgress, ImportProgress, run_import
from .harness_window import STATE_KEY as HARNESS_STATE_KEY, HarnessWindow, WireColorLegend
from .library_panel import LibraryPanel
from .logo import logo_icon, logo_pixmap
from .pin_grid import PinPointGrid
from .project_parts import (CabinetDialog, CabinetManagerDialog, DividerDialog, PartDialog,
                            TerminalPartDialog, load_project_mode, save_project_mode)
from .shared_library import DEFAULT_SHARE_URL, SharedLibraryDialog, normalize_url, saved_share_url
from .update_dialog import VersionInfoDialog, auto_check_updates
from .schematic_tools import (
    ComponentFindDialog, build_bom_rows, build_cross_ref_index,
    collect_occurrences, cross_ref_label, cross_ref_others,
    cross_ref_token, export_bom_csv, export_bom_xlsx,
)


def add_expand_collapse_actions(menu, tree):
    """给任意可折叠树的右键菜单追加“一键展开 / 一键折叠”（作用于整棵列表）。"""
    menu.addSeparator()
    menu.addAction(i18n.tr("一键展开"), tree.expandAll)
    menu.addAction(i18n.tr("一键折叠"), tree.collapseAll)


def _add_cabinet_edit_actions(menu, db, cabinet_id, edit_cabinet, edit_device):
    menu.addAction(i18n.tr("修改元件…"), lambda: edit_cabinet(cabinet_id))
    device_id = db.get_cabinet_body_device_id(cabinet_id)
    action = menu.addAction(i18n.tr("修改零部件…"), lambda: edit_device(device_id))
    action.setEnabled(bool(device_id and db.get_device_full(device_id)))


class _TriangleButton(QToolButton):
    """带右侧小三角的模式按钮基类。

    图标严格 20×20 绘制在「小三角左侧的主区域」内并居中；小三角区独立绘制，
    不参与图标布局（原生 QToolButton 会按整钮居中图标，导致主区视觉偏右）。
    """

    ARROW_W = theme.TOOL_BUTTON_ARROW_WIDTH
    ICON_SIZE = 20    # 所有工具图标的统一绘制区
    HEIGHT = 28

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setIconSize(QSize(self.ICON_SIZE, self.ICON_SIZE))
        # 主区宽度与普通工具按钮一致（32），总宽只额外多出右侧三角区。
        self.setFixedSize(32 + self.ARROW_W, self.HEIGHT)

    def main_rect(self):
        """图标主区（不含右侧小三角）。"""
        return QRect(0, 0, self.width() - self.ARROW_W, self.height())

    def icon_rect(self):
        """20×20 图标在主区内的居中绘制矩形。"""
        mr = self.main_rect()
        s = self.ICON_SIZE
        return QRect(mr.x() + (mr.width() - s) // 2,
                     mr.y() + (mr.height() - s) // 2, s, s)

    def paintEvent(self, event):
        # 先画按钮底板/边框/按下态，但清空原生图标，改由本类在 main_rect 内居中绘制。
        opt = QStyleOptionToolButton()
        self.initStyleOption(opt)
        opt.icon = QIcon()
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ToolButton, opt)
        mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        self.icon().paint(painter, self.icon_rect(), Qt.AlignmentFlag.AlignCenter, mode)
        theme.paint_tool_button_arrow(painter, self, self.isChecked())
        painter.end()


class _CrossModeButton(_TriangleButton):
    """跨接模式按钮：主区放 Ø / 跨接块图标，右侧小三角选择子模式。

    点图标主体 = 切换跨接模式（再点退出）；
    点右侧小三角 = 弹出“跨接点 / 跨接块”菜单选择子模式。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cross_menu = None
        self.setToolTip("跨接：点击切换跨接模式；点右侧小三角选择跨接点 / 跨接块")

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton and self.cross_menu is not None
                and event.position().x() >= self.width() - self.ARROW_W):
            # 右侧小三角：在按钮下方弹出子模式菜单（不切换当前模式）
            self.cross_menu.exec(self.mapToGlobal(QPoint(self.width() - self.ARROW_W,
                                                         self.height())))
            event.accept()
            return
        super().mousePressEvent(event)


class _MenuModeButton(_TriangleButton):
    """带子模式菜单的模式按钮（通用版）。

    点图标主体 = 切换该模式（再点退出）；点右侧小三角 = 弹出子模式菜单。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.menu = None

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton and self.menu is not None
                and event.position().x() >= self.width() - self.ARROW_W):
            self.menu.exec(self.mapToGlobal(QPoint(self.width() - self.ARROW_W,
                                                  self.height())))
            event.accept()
            return
        super().mousePressEvent(event)


class _ReorderToolBar(QToolBar):
    """条目级可拖动排序的工具栏。

    原生 QToolBar 只能整条移动位置；这里给每个控件/分隔符分配稳定 `tb_key`，
    按住条目拖动超过阈值后按 actionGeometry 计算插入点，重排后再持久化顺序。
    """

    order_changed = Signal()
    DRAG_THRESHOLD = 10
    # 功能区块整体拖动排序：按住区块内任一按钮拖动，整个区块一起换位。
    # 默认关闭，只有从“视图 → 操作栏编辑”进入编辑态后才允许拖动，
    # 避免正常绘图时误拖动工具栏。
    allow_item_drag = False

    def __init__(self, title, parent=None):
        super().__init__(title, parent)
        self._press_pos = None
        self._press_action = None
        self._dragging = False
        self._sep_count = 0
        self.default_order = []
        self._drop_indicator = None      # 编辑态拖动时的插入指示线 x（工具栏局部坐标）
        self._selected_sep = None        # 编辑态单击选中的分隔竖线
        self._app_filter_on = False      # 编辑态是否已挂应用级事件过滤器
        self._ghost = None               # 拖动中跟随鼠标的半透明拖影
        self._ghost_widget = None        # 被拖条目控件（拖动期间原位变淡）
        self._ghost_offset = QPoint(0, 0)
        self._pressed_widget = None      # 当前按下的条目控件（用于生成拖影）
        self._block_drag = False         # 本次拖动是否整块移动（按住 Ctrl）
        self._extra_sep_seq = 0          # 编辑态新增分隔线的编号

    # ---------- 构建时登记 ----------
    def addWidget(self, widget):
        act = super().addWidget(widget)
        if act is not None:
            widget.installEventFilter(self)
            self._remember_defaults()
        return act

    def addSeparator(self):
        act = super().addSeparator()
        if act is not None:
            act.setProperty("tb_key", f"sep_{self._sep_count}")
            self._sep_count += 1
            self._remember_defaults()
        return act

    def set_widget_key(self, widget, key):
        act = self._action_for_widget(widget)
        if act is not None:
            act.setProperty("tb_key", key)
        self._remember_defaults()

    def set_widget_block(self, widget, block):
        """给控件登记所属功能区块；拖动时整块一起移动。"""
        act = self._action_for_widget(widget)
        if act is not None:
            act.setProperty("tb_block", str(block))

    def _block_actions(self, block):
        if not block:
            return []
        return [a for a in self.actions() if a.property("tb_block") == block]

    def _sibling_toolbars(self):
        root = self.parentWidget()
        if root is None:
            return []
        return [tb for tb in root.findChildren(_ReorderToolBar) if tb is not self]

    def apply_block_map(self, mapping):
        """按 tb_key → 区块名 批量登记，供整块拖动使用。"""
        for a in self.actions():
            k = str(a.property("tb_key") or "")
            if k in mapping:
                a.setProperty("tb_block", mapping[k])

    def _remember_defaults(self):
        self.default_order = [a.property("tb_key") for a in self.actions()
                              if a.property("tb_key")]

    def _action_for_widget(self, widget):
        for a in self.actions():
            if hasattr(a, "defaultWidget") and a.defaultWidget() is widget:
                return a
        return None

    # ---------- 顺序持久化 ----------
    def order_keys(self):
        return [a.property("tb_key") for a in self.actions() if a.property("tb_key")]

    def apply_order(self, keys):
        """按保存的 key 顺序重排；未知/缺失项忽略，保证工具栏始终完整。

        旧配置里没有的新条目（如新版本新增的按钮）按其默认顺序插到前一个已存在
        条目之后，而不是统一追加到末尾，保证新按钮出现在预期位置。
        """
        keys = [str(k) for k in (keys or [])]
        if not keys:
            return
        for idx, k in enumerate(self.default_order):
            if k in keys:
                continue
            insert_at = 0
            for prev in reversed(self.default_order[:idx]):
                if prev in keys:
                    insert_at = keys.index(prev) + 1
                    break
            keys.insert(insert_at, k)
        by_key = {}
        for a in self.actions():
            k = a.property("tb_key")
            if k:
                by_key[str(k)] = a
        ordered = [by_key[k] for k in keys if k in by_key]
        self._reorder_all(ordered, [a for a in by_key.values() if a not in ordered])

    def rebuild_layout(self, keys):
        """按保存的布局重建条目：支持分隔线增删，新按钮插到默认位置。

        与 apply_order 的区别：保存列表里没有的分隔线会被移除（编辑态删除
        后保存的），列表里有但当前缺失的分隔线会就地重建（编辑态新增后保存的）。
        """
        keys = [str(k) for k in (keys or []) if str(k)]
        if not keys:
            return
        by_key = {}
        for a in self.actions():
            k = a.property("tb_key")
            if k:
                by_key[str(k)] = a
        for k, a in list(by_key.items()):
            if k.startswith("sep") and k not in keys:
                self.removeAction(a)
                by_key.pop(k, None)
        # 旧配置里没有的新按钮：按默认顺序插到前一个已存在条目之后
        for idx, k in enumerate(self.default_order):
            if k in keys or k not in by_key:
                continue
            insert_at = 0
            for prev in reversed(self.default_order[:idx]):
                if prev in keys:
                    insert_at = keys.index(prev) + 1
                    break
            keys.insert(insert_at, k)
        ordered = []
        for k in keys:
            a = by_key.get(k)
            if a is None and k.startswith("sep"):
                a = QAction(self)
                a.setSeparator(True)
                a.setProperty("tb_key", k)
                by_key[k] = a
            if a is not None:
                ordered.append(a)
        rest = [a for a in self.actions() if a not in ordered]
        self._reorder_all(ordered, rest)

    def reset_order(self):
        self.apply_order(self.default_order)

    def move_keys_to_end(self, keys):
        """把指定条目固定到工具栏最右侧（不改变其它条目的相对顺序）。"""
        keys = {str(k) for k in (keys or [])}
        cur = self.order_keys()
        keep = [k for k in cur if k not in keys]
        tail = [k for k in cur if k in keys]
        if len(tail) == 0 or keep + tail == cur:
            return
        self.rebuild_layout(keep + tail)

    def _reorder_all(self, ordered, rest):
        if not ordered:
            return
        for a in list(ordered) + list(rest):
            self.removeAction(a)
        for a in list(ordered) + list(rest):
            self.addAction(a)
            w = a.defaultWidget() if hasattr(a, "defaultWidget") else None
            if w is not None:
                w.show()

    # ---------- 编辑态视觉反馈 ----------
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        # 编辑态：选中的分隔竖线加淡蓝底，便于确认删除对象
        if self._selected_sep is not None and self._selected_sep in self.actions():
            r = self.actionGeometry(self._selected_sep)
            if r.width() > 0:
                p.fillRect(r.adjusted(-1, 3, 1, -3), QColor(21, 101, 192, 55))
        if self._drop_indicator is None:
            p.end()
            return
        p.setPen(QPen(QColor("#1565c0"), 2))
        x = max(1, min(self.width() - 1, int(self._drop_indicator)))
        p.drawLine(x, 4, x, self.height() - 4)
        p.end()

    def mousePressEvent(self, event):
        """编辑态：单击分隔竖线选中它（删除按钮只作用于选中项）。"""
        if self.allow_item_drag and event.button() == Qt.MouseButton.LeftButton:
            if self._select_separator_at(event.position().toPoint()):
                event.accept()
                return
            for tb in [self] + self._sibling_toolbars():
                tb._selected_sep = None
                tb.update()
        super().mousePressEvent(event)

    def _select_separator_at(self, pos):
        """点击位置命中分隔竖线时选中并返回 True。"""
        for a in self.actions():
            if not str(a.property("tb_key") or "").startswith("sep"):
                continue
            r = self.actionGeometry(a)
            if r.width() > 0 and r.adjusted(-2, 0, 2, 0).contains(pos):
                for tb in [self] + self._sibling_toolbars():
                    tb._selected_sep = a if tb is self else None
                    tb.update()
                return True
        return False

    def selected_separator(self):
        """当前选中的分隔竖线（不在本工具栏时返回 None）。"""
        sep = self._selected_sep
        return sep if sep is not None and sep in self.actions() else None

    def _set_drop_indicator(self, target, exclude=None):
        """更新插入指示线：吸附到目标条目左边界；落在末尾时贴右边缘。"""
        exclude = exclude or ()
        if target is not None:
            self._drop_indicator = self.actionGeometry(target).left()
        else:
            edge = 0
            for a in self.actions():
                if a in exclude:
                    continue
                r = self.actionGeometry(a)
                if r.width() > 0:
                    edge = max(edge, r.right() + 1)
            self._drop_indicator = edge if edge else max(0, self.width() - 6)
        self.update()

    def _target_before(self, local_x, exclude=()):
        """返回接收插入的条目：光标左侧最近的条目之后即该条目之前。

        exclude 用于排除正在拖动的条目；其余每个条目都是独立个体，
        任意相邻两个条目之间都可作为插入点。
        """
        for a in self.actions():
            if a in exclude:
                continue
            r = self.actionGeometry(a)
            if r.width() <= 0:
                continue
            if local_x < r.center().x():
                return a
        return None

    # ---------- 拖动排序 ----------
    def eventFilter(self, obj, event):
        if not self.allow_item_drag:
            return super().eventFilter(obj, event)
        t = event.type()
        # 左键已经松开但没收到 release（例如在工具栏外松开、或跨排后事件
        # 被别的控件收走）：立即结束拖动，避免鼠标未按住仍带着拖影走。
        if (t == QEvent.Type.MouseMove and self._press_action is not None
                and not (event.buttons() & Qt.MouseButton.LeftButton)):
            self._end_item_drag(notify=True)
            return False
        if t == QEvent.Type.MouseButtonPress \
                and event.button() == Qt.MouseButton.LeftButton:
            act = self._action_for_widget(obj)
            if act is not None:
                self._press_pos = event.globalPosition().toPoint()
                self._press_action = act
                self._pressed_widget = obj
                # 点选图标时清掉竖线选中态（删除只作用于选中的那条竖线）
                for tb in [self] + self._sibling_toolbars():
                    tb._selected_sep = None
                    tb.update()
                self._dragging = False
                # 默认拖单个图标（每个图标都是独立个体）；按住 Ctrl 才整块移动
                self._block_drag = bool(
                    event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                # 编辑态按下即接管：不触发按钮功能，后续移动/松开由应用级
                # 过滤器统一处理，保证鼠标移出工具栏也能正确结束拖动。
                event.accept()
                return True
            return False
        if t == QEvent.Type.MouseMove and self._press_action is not None:
            gpos = event.globalPosition().toPoint()
            if not self._dragging and self._press_pos is not None:
                if (gpos - self._press_pos).manhattanLength() >= self.DRAG_THRESHOLD:
                    self._dragging = True
                    self._start_ghost(gpos)
                    QApplication.setOverrideCursor(Qt.CursorShape.DragMoveCursor)
            if self._dragging:
                # 只移动拖影 + 更新插入指示线，已有图标一律不动
                self._update_drag_preview(gpos)
                event.accept()
                return True
            return False
        if t == QEvent.Type.MouseButtonRelease and self._press_action is not None:
            was_dragging = self._dragging
            if was_dragging:
                target_tb, target = self._drop_target(
                    event.globalPosition().toPoint())
                if target_tb is not None:
                    self._drop_block(target_tb, target)
            self._end_item_drag(notify=was_dragging)
            event.accept()
            return True
        return super().eventFilter(obj, event)

    def _dragged_actions(self):
        """本次拖动涉及的条目：默认只有按下的那个；Ctrl 拖动时是整块。"""
        act = self._press_action
        if act is None:
            return []
        if not self._block_drag:
            return [act]
        block = act.property("tb_block")
        return self._block_actions(block) or [act]

    def _start_ghost(self, global_pos):
        """生成跟随鼠标的半透明拖影（手机桌面式拖动预览）。

        先按原样抓取控件位图再给原控件加透明度效果：拖动期间原位只留一个
        变淡的占位（布局不参与重排），视觉上就是“图标被拎起来跟着鼠标走”。
        """
        w = self._pressed_widget
        if w is None:
            return
        self._destroy_ghost()
        pm = w.grab()
        ghost = QLabel()
        ghost.setWindowFlags(Qt.WindowType.Tool
                             | Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.WindowStaysOnTopHint)
        ghost.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ghost.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ghost.setWindowOpacity(0.55)
        ghost.setScaledContents(True)
        ghost.setPixmap(pm)
        ghost.resize(w.size())
        self._ghost_offset = self._press_pos - w.mapToGlobal(QPoint(0, 0))
        ghost.move(global_pos - self._ghost_offset)
        ghost.show()
        self._ghost = ghost
        effect = QGraphicsOpacityEffect(w)
        effect.setOpacity(0.3)
        w.setGraphicsEffect(effect)
        self._ghost_widget = w

    def _destroy_ghost(self):
        if self._ghost_widget is not None:
            self._ghost_widget.setGraphicsEffect(None)
            self._ghost_widget = None
        if self._ghost is not None:
            self._ghost.hide()
            self._ghost.deleteLater()
            self._ghost = None

    def _drop_target(self, global_pos):
        """根据鼠标位置返回 (目标工具栏, 插入到哪个条目之前)。

        目标条目为 None 表示插到该排末尾；鼠标不在任何工具栏上时返回
        (None, None)，松手视为放弃移动。
        """
        dragged = set(self._dragged_actions())
        # 只接受同样处于编辑态的工具栏（导线属性栏固定不参与）
        for tb in [self] + [t for t in self._sibling_toolbars() if t.allow_item_drag]:
            local = tb.mapFromGlobal(global_pos)
            if not tb.rect().contains(local):
                continue
            # 逐条目判定：任一相邻条目之间都是合法插入点
            return tb, tb._target_before(local.x(), dragged)
        return None, None

    def _update_drag_preview(self, global_pos):
        """拖动中只移动拖影并更新插入指示线，不移动任何已有图标。"""
        if self._ghost is not None:
            self._ghost.move(global_pos - self._ghost_offset)
        target_tb, target = self._drop_target(global_pos)
        for tb in [self] + [t for t in self._sibling_toolbars() if t.allow_item_drag]:
            if tb is not target_tb and tb._drop_indicator is not None:
                tb._drop_indicator = None
                tb.update()
        if target_tb is not None:
            target_tb._set_drop_indicator(target, self._dragged_actions())

    def _drop_block(self, target_tb, target):
        """松手落位：把整个功能区块插到目标位置（此时才真正移动图标）。"""
        acts = self._dragged_actions()
        if not acts or (target is not None and target in acts):
            return
        for a in acts:
            self.removeAction(a)
        for a in acts:
            w = a.defaultWidget() if hasattr(a, "defaultWidget") else None
            if w is not None:
                w.removeEventFilter(self)
                w.installEventFilter(target_tb)
            if target is not None:
                target_tb.insertAction(target, a)
            else:
                target_tb.addAction(a)
            if w is not None:
                w.show()

    def _end_item_drag(self, notify=False):
        """结束条目拖动并清理残留状态（松开左键 / 退出编辑态时调用）。"""
        was_dragging = self._dragging
        self._press_pos = None
        self._press_action = None
        self._pressed_widget = None
        self._block_drag = False
        self._dragging = False
        if was_dragging:
            QApplication.restoreOverrideCursor()
        self._destroy_ghost()
        for tb in [self] + self._sibling_toolbars():
            if tb._drop_indicator is not None:
                tb._drop_indicator = None
                tb.update()
        if notify and was_dragging:
            self.order_changed.emit()

    def set_drag_edit_mode(self, on):
        """切换条目拖动编辑态。

        开启时挂应用级事件过滤器，鼠标在工具栏外松开也能收到 release；
        关闭时结束可能残留的拖动并恢复常规行为。
        """
        app = QApplication.instance()
        if on:
            self.allow_item_drag = True
            if app is not None and not self._app_filter_on:
                app.installEventFilter(self)
                self._app_filter_on = True
            return
        self._end_item_drag()
        self._selected_sep = None
        self.allow_item_drag = False
        if app is not None and self._app_filter_on:
            app.removeEventFilter(self)
            self._app_filter_on = False

    # ---------- 编辑态：结构快照 / 分隔线 ----------
    def snapshot_actions(self):
        """记录当前完整条目结构（含分隔线对象），用于“取消”精确还原。"""
        return list(self.actions())

    def restore_actions(self, actions):
        """按快照原样恢复条目结构（顺序、分隔线、跨排分布）。"""
        for a in list(self.actions()):
            self.removeAction(a)
        for a in actions:
            self.addAction(a)
            w = a.defaultWidget() if hasattr(a, "defaultWidget") else None
            if w is not None:
                for other in self._sibling_toolbars():
                    w.removeEventFilter(other)
                w.installEventFilter(self)
                w.show()
        self._drop_indicator = None
        self._selected_sep = None
        self.update()

    def insert_separator_at(self, before=None):
        """在 before 条目之前插入一条竖线分隔；before 为空时追加到末尾。"""
        used = {str(a.property("tb_key") or "") for a in self.actions()}
        n = self._extra_sep_seq
        while f"sepx{n}" in used:
            n += 1
        self._extra_sep_seq = n + 1
        a = QAction(self)
        a.setSeparator(True)
        a.setProperty("tb_key", f"sepx{n}")
        if before is not None and before in self.actions():
            self.insertAction(before, a)
        else:
            self.addAction(a)
        self.update()
        return a


class _SepDragHandle(QWidget):
    """面板上的分隔竖线拖柄：按住拖到任意两个图标之间，松开即插入。"""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._window = window
        self._dragging = False
        self.setFixedSize(26, 44)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("按住这条竖线拖到操作栏任意两个图标之间，松开即插入")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.fillRect(self.rect().adjusted(0, 0, -1, -1), QColor("#f2f6fd"))
        p.setPen(QPen(QColor("#c3cfdf"), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.setPen(QPen(QColor("#1565c0"), 3))
        x = self.width() // 2
        p.drawLine(x, 9, x, self.height() - 10)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._window._sep_drag_start(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging:
            self._window._sep_drag_update(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._dragging:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._window._sep_drag_finish(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _ToolbarEditPanel(QDialog):
    """操作栏编辑面板（非模态）：说明 + 竖线拖柄 +「保存并退出」/「取消」。

    非模态是必须的：拖动操作栏条目的鼠标事件要能落在主窗口工具栏上。
    """

    def __init__(self, window):
        super().__init__(window, Qt.WindowType.Tool)
        self._window = window
        self.setWindowTitle("操作栏编辑")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        v = QVBoxLayout(self)
        tip = QLabel(
            "按住某个图标拖动：图标跟随鼠标并变为半透明，其余图标保持不动；\n"
            "松开时落在哪两个图标之间，就插到哪两个中间，上下各排与右侧属性栏可互相拖动。\n"
            "每个图标都是独立个体，任意相邻两个图标之间都可插入；\n"
            "按住 Ctrl 拖动则可整块移动同一功能分区的图标。\n"
            "蓝色竖线为落点提示。按住下面的竖线拖到图标之间可插入功能分区线；\n"
            "单击某条竖线选中后点“删除选中的竖线”即可删除。\n"
            "点“保存并退出”才会保存；点“取消”完整还原进入前的布局。")
        tip.setWordWrap(True)
        v.addWidget(tip)
        row_sep = QHBoxLayout()
        row_sep.addWidget(_SepDragHandle(window))
        lbl_sep = QLabel("← 按住竖线拖到图标之间插入")
        lbl_sep.setStyleSheet("background:transparent;color:#5f6b7a;")
        row_sep.addWidget(lbl_sep)
        row_sep.addSpacing(12)
        btn_del_sep = QPushButton("－ 删除选中的竖线")
        btn_del_sep.setToolTip("先在操作栏上单击一条竖线选中它，再点此删除")
        btn_del_sep.clicked.connect(window._toolbar_delete_separator)
        row_sep.addWidget(btn_del_sep)
        row_sep.addStretch(1)
        v.addLayout(row_sep)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(window._cancel_toolbar_edit)
        btn_ok = QPushButton("保存并退出")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(lambda: window.act_toolbar_edit.setChecked(False))
        row.addWidget(btn_cancel)
        row.addWidget(btn_ok)
        v.addLayout(row)
        self.resize(460, 200)

    def closeEvent(self, event):
        # 关闭面板等同“取消”，避免用户误以为关闭即保存；只有“保存并退出”落盘
        if getattr(self._window, "_toolbar_edit_on", False):
            self._window._cancel_toolbar_edit()
        super().closeEvent(event)


FILE_FILTER = "电气工程 (*.ocdb);;所有文件 (*.*)"
PDF_FILTER = "PDF 文件 (*.pdf)"


DXF_FILTER = "DXF 文件 (*.dxf)"

# 默认调色板（黑/白 + 红橙黄绿青蓝紫粉）：图形化网格显示，不写文字或颜色编号
BASIC_COLORS = [
    ("黑", "#000000"), ("白", "#ffffff"), ("红", "#c62828"), ("橙", "#f9a825"),
    ("黄", "#ffff00"), ("绿", "#2e7d32"), ("青", "#0097a7"), ("蓝", "#1565c0"),
    ("紫", "#6a1b9a"), ("粉", "#ec407a"),
]
PALETTE_COLS = 5        # 调色板网格列数（10 色 → 5×2）

MAX_BRANCH_SEQUENCE = 100

# 线号标注的线径候选（mm²）：默认 0.75，可在标注对话框里直接输入其它值
ANNOT_WIDTHS = [0.5, 0.75, 1.0, 1.5, 2.5, 4.0]

WIRE_COLOR_KEY = "ui/wire_color_names"


def load_wire_color_texts():
    """线号标注可选的导线颜色名称（设置页与标注对话框共用，QSettings 持久化）。"""
    s = QSettings()
    raw = s.value(WIRE_COLOR_KEY, None)
    if raw in (None, ""):
        return [name for name, _hex in BASIC_COLORS]
    if isinstance(raw, str):
        items = [x.strip() for x in raw.split("|") if x.strip()]
    else:
        items = [str(x).strip() for x in raw if str(x).strip()]
    return items or [name for name, _hex in BASIC_COLORS]


def save_wire_color_texts(items):
    """保存导线颜色名称列表（去重、去空、保持输入顺序）。"""
    out = []
    for it in items or []:
        t = str(it).strip()
        if t and t not in out:
            out.append(t)
    if not out:
        out = [name for name, _hex in BASIC_COLORS]
    QSettings().setValue(WIRE_COLOR_KEY, "|".join(out))
    return out


def add_wire_color_text(name):
    """把一个新颜色名称加入可选列表（已存在则忽略）。"""
    t = str(name or "").strip()
    items = load_wire_color_texts()
    if t and t not in items:
        items.append(t)
        save_wire_color_texts(items)
    return load_wire_color_texts()


def _swatch_icon(hexv, size=22):
    """纯色块图标（不含文字/编号）。"""
    pm = QPixmap(size, size)
    pm.fill(QColor(hexv))
    return QIcon(pm)


def pick_color_grid(parent, current="#212121", title="选择颜色", *, default_color=None):
    """图形化网格调色板：默认 10 色 + 自定义色，另有透明度滑条。

    默认点色块即完成选择。提供默认颜色时，允许先预览和恢复默认，再保存。
    """
    from . import symbol_editor as _se
    colors = [h for _n, h in BASIC_COLORS] + _se._custom_colors()
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    v = QVBoxLayout(dlg)
    grid = QGridLayout()
    grid.setSpacing(4)
    picked = {"v": None}
    start = QColor(current or "#212121")
    alpha = {"v": start.alpha() if start.isValid() else 255}
    use_opaque_swatch = alpha["v"] == 0

    # 透明度预览（底色叠加在白色纸面上，接近图纸实际观感）
    preview = QLabel()
    preview.setFixedSize(26, 22)
    preview.setToolTip("当前透明度预览")

    def _preview():
        c = QColor(start)
        if not c.isValid():
            c = QColor("#212121")
        c.setAlpha(alpha["v"])
        bg = QColor("#ffffff")
        mix = QColor(
            int(c.red() * c.alpha() / 255 + bg.red() * (255 - c.alpha()) / 255),
            int(c.green() * c.alpha() / 255 + bg.green() * (255 - c.alpha()) / 255),
            int(c.blue() * c.alpha() / 255 + bg.blue() * (255 - c.alpha()) / 255))
        preview.setStyleSheet(
            f"QLabel{{background:{mix.name()};border:1px solid #9e9e9e;border-radius:3px;}}")

    def _choose(hexv):
        c = QColor(hexv)
        if not c.isValid():
            c = QColor("#212121")
        if default_color is not None:
            start.setNamedColor(c.name())
            if use_opaque_swatch:
                sl.setValue(255)
            _preview()
            return
        c.setAlpha(alpha["v"])
        picked["v"] = color_to_str(c)
        dlg.accept()

    for i, hexv in enumerate(colors):
        b = QToolButton()
        b.setFixedSize(26, 26)
        b.setIconSize(QSize(22, 22))
        b.setIcon(_swatch_icon(hexv, 22))
        b.setToolTip("")
        b.setStyleSheet(
            "QToolButton{border:1px solid #9e9e9e;border-radius:3px;}"
            "QToolButton:hover{border:2px solid #d32f2f;}")
        b.clicked.connect(lambda _=False, c=hexv: _choose(c))
        grid.addWidget(b, i // PALETTE_COLS, i % PALETTE_COLS)
    v.addLayout(grid)
    # 透明度滑条：0=完全透明 255=不透明
    arow = QHBoxLayout()
    arow.addWidget(QLabel("透明度"))
    sl = QSlider(Qt.Orientation.Horizontal)
    sl.setRange(0, 255)
    sl.setValue(alpha["v"])
    lbl_a = QLabel(str(alpha["v"]))
    lbl_a.setFixedWidth(30)

    def _alpha_changed(val):
        nonlocal use_opaque_swatch
        use_opaque_swatch = False
        alpha["v"] = int(val)
        lbl_a.setText(str(int(val)))
        _preview()

    sl.valueChanged.connect(_alpha_changed)
    arow.addWidget(sl, 1)
    arow.addWidget(lbl_a)
    arow.addWidget(preview)
    v.addLayout(arow)
    _preview()
    row = QHBoxLayout()
    b_custom = QPushButton("自定义…")
    b_cancel = QPushButton("取消")

    def _custom():
        nonlocal use_opaque_swatch
        selected = QColor(start)
        selected.setAlpha(alpha["v"])
        c = pick_color_alpha(dlg, color_to_str(selected), "自定义颜色")
        if c.isValid():
            _se._add_custom_color(color_to_str(c))
            if default_color is not None:
                use_opaque_swatch = False
                start.setNamedColor(c.name())
                sl.setValue(c.alpha())
                _preview()
                return
            picked["v"] = color_to_str(c)   # 自定义色自带透明度，不再叠加滑条
            dlg.accept()

    b_custom.clicked.connect(_custom)
    b_cancel.clicked.connect(dlg.reject)
    row.addWidget(b_custom)
    if default_color is not None:
        def _restore_default():
            nonlocal use_opaque_swatch
            color = QColor(default_color)
            start.setNamedColor(color.name())
            sl.setValue(color.alpha())
            use_opaque_swatch = color.alpha() == 0
            _preview()

        def _save_color():
            color = QColor(start)
            color.setAlpha(alpha["v"])
            picked["v"] = color_to_str(color)
            dlg.accept()

        reset = QPushButton(i18n.tr("恢复默认"))
        reset.clicked.connect(_restore_default)
        row.addWidget(reset)
    row.addStretch(1)
    if default_color is not None:
        save = QPushButton(i18n.tr("保存"))
        save.clicked.connect(_save_color)
        row.addWidget(save)
    row.addWidget(b_cancel)
    v.addLayout(row)
    dlg.exec()
    return picked["v"]


def _display_color(hexv):
    """基础色在当前底色下的显示色（与图纸渲染的自动适配保持一致）。"""
    from .canvas import INK
    try:
        return INK(hexv).name()
    except Exception:
        return hexv


def _draw_line_sample(painter, rect, key, color, spacing=100):
    """在线型示意区域画一条该线型的短线。"""
    pen = QPen(QColor(color), 1.5)
    apply_line_style(pen, key, spacing)
    painter.save()
    painter.setPen(pen)
    y = rect.center().y()
    painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
    painter.restore()


class _LineTypeDelegate(QStyledItemDelegate):
    """线型下拉列表：名称后面画出该线型的示意线。"""

    SAMPLE_W = 40

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        r = opt.rect
        fg = opt.palette.color(QPalette.ColorRole.Text)
        if opt.state & QStyle.StateFlag.State_Selected:
            fg = opt.palette.color(QPalette.ColorRole.HighlightedText)
        painter.save()
        painter.setPen(QPen(fg))
        painter.drawText(r.adjusted(6, 0, -(self.SAMPLE_W + 10), 0),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.restore()
        sample = QRectF(r.right() - self.SAMPLE_W - 6, r.top(), self.SAMPLE_W, r.height())
        _draw_line_sample(painter, sample, index.data(Qt.ItemDataRole.UserRole), fg.name(),
                          self.parent().spacing)


class _ToolbarCombo(QComboBox):
    SAMPLE_W = 0

    def __init__(self, parent=None, *, toolbar=True):
        super().__init__(parent)
        self._toolbar_arrow = toolbar
        if toolbar:
            self.setFixedHeight(_TriangleButton.HEIGHT)
            self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, event):
        if not self._toolbar_arrow:
            super().paintEvent(event)
            return
        colors = theme.palette(theme.current())
        enabled = self.isEnabled()
        highlighted = self.underMouse() or self.view().isVisible()
        fill = colors["disabled_bg"] if not enabled else colors["btn_hover" if highlighted else "btn_bg"]
        fg = colors["btn_fg" if enabled else "disabled_fg"]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(colors["border"])))
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        label = self.rect().adjusted(6, 0, -(theme.TOOL_BUTTON_ARROW_WIDTH + self.SAMPLE_W + 8), 0)
        painter.setPen(QColor(fg))
        painter.drawText(label, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         self.fontMetrics().elidedText(self.currentText(), Qt.TextElideMode.ElideRight,
                                                       label.width()))
        theme.paint_tool_button_arrow(painter, self)
        painter.end()


class _LineTypeCombo(_ToolbarCombo):
    """线型下拉：弹出列表与按钮文字后面都带线型示意线。"""

    SAMPLE_W = 34

    def __init__(self, parent=None, *, toolbar=False):
        super().__init__(parent, toolbar=toolbar)
        self.spacing = 100
        self.setItemDelegate(_LineTypeDelegate(self))

    def set_spacing(self, value):
        self.spacing = value
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        r = QRectF(self.width() - self.SAMPLE_W - 22, 0,
                   self.SAMPLE_W, float(self.height()))
        _draw_line_sample(p, r, self.currentData(),
                          self.palette().color(QPalette.ColorRole.WindowText).name(), self.spacing)
        p.end()


class _LineSpacingInput(QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(*WIRE_SPACING_RANGE)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setSuffix(" %")
        self.setKeyboardTracking(False)
        self.setValue(WIRE_DEFAULTS["line_spacing"])
        self.setToolTip(i18n.tr("线型间距：100% 为标准间距，数值越大越稀疏"))

    def wheelEvent(self, event):
        event.ignore()


class _WelcomeBackground(QWidget):
    """起始页背景：默认柔和渐变 + 装饰圆（可在设置里上传自定义背景图）。"""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self._window = window

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r = QRectF(self.rect())
        # 统一背景设置：支持铺满 / 适应 / 拉伸 / 居中 / 平铺及透明度等效果。
        bg_cfg = canvas_background.load("cover")
        if canvas_background.is_active(bg_cfg):
            canvas_background.paint(p, r, bg_cfg)
            p.end()
            return
        dark = getattr(self._window, "_dark", False)
        pal = theme.palette(theme.current())
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        c0, c1 = QColor(pal["bg"]), QColor(pal["panel"])
        if dark:
            c0, c1 = c0.darker(112), c1.lighter(106)
            ring1, ring2 = QColor(pal["accent"]), QColor("#2e68b4")
            ring1.setAlpha(46)
            ring2.setAlpha(40)
        else:
            c0, c1 = c0.lighter(103), c1
            ring1, ring2 = QColor(pal["accent"]), QColor("#1e5ab4")
            ring1.setAlpha(22)
            ring2.setAlpha(18)
        g.setColorAt(0.0, c0)
        g.setColorAt(1.0, c1)
        p.fillRect(r, g)
        p.setPen(Qt.PenStyle.NoPen)
        d = min(r.width(), r.height()) * 0.6
        p.setBrush(ring1)
        p.drawEllipse(QPointF(r.left() + r.width() * 0.16, r.top() + r.height() * 0.16),
                      d / 2, d / 2)
        p.setBrush(ring2)
        p.drawEllipse(QPointF(r.right() - r.width() * 0.12, r.bottom() - r.height() * 0.14),
                      d / 2.6, d / 2.6)
        p.end()


class PdfExportDialog(QDialog):
    """导出 PDF 前选择页面：勾选列表（默认全选）+ 全选 / 全不选。"""

    def __init__(self, pages, current_page_id=None, parent=None):
        from .selection import ExportCheckList

        super().__init__(parent)
        self.setWindowTitle("导出 PDF —— 选择页面")
        self.resize(440, 520)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("勾选需要导出的页面（默认全选）："))
        self.listw = ExportCheckList(self)
        for p in pages or []:
            it = QListWidgetItem(p.get("name") or
                                 i18n.trf("页面 #{id}", id=p.get('id')))
            it.setToolTip(p.get("folder_name") or "")
            it.setData(Qt.ItemDataRole.UserRole, p.get("id"))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self.listw.addItem(it)
        v.addWidget(self.listw, 1)
        row = QHBoxLayout()
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_all.clicked.connect(lambda: self.listw.check_all(Qt.CheckState.Checked))
        b_none.clicked.connect(lambda: self.listw.check_all(Qt.CheckState.Unchecked))
        row.addWidget(b_all)
        row.addWidget(b_none)
        row.addStretch(1)
        v.addLayout(row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)

    def selected_page_ids(self):
        """勾选的页面 id（保持列表顺序）。"""
        out = []
        for i in range(self.listw.count()):
            it = self.listw.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out

COVER_INFO_KEY = "project_cover_info"
COVER_FIELDS = (
    ("project", "项目名称"),
    ("customer", "客户名称"),
    ("drawing_no", "图号"),
    ("designer", "绘制人员"),
    ("date", "绘制时间"),
    ("checker", "审核人员"),
)
COVER_COMPANY_FIELDS = (
    ("company", "绘制公司"),
    ("company_address", "公司地址"),
    ("company_phone", "公司电话"),
)


class CoverInfoDialog(QDialog):
    def __init__(self, fields, parent=None):
        super().__init__(parent)
        self.setWindowTitle("编辑封面信息")
        self.setMinimumWidth(400)
        form = QFormLayout(self)
        self._edits = {}
        for key, label in (*COVER_FIELDS, *COVER_COMPANY_FIELDS):
            edit = QLineEdit(fields.get(key, ""))
            self._edits[key] = edit
            form.addRow(label, edit)
        self._logo_data = fields.get("company_logo", "")
        self._logo_preview = QLabel()
        self._logo_preview.setFixedSize(56, 44)
        self._logo_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_row = QHBoxLayout()
        logo_row.addWidget(self._logo_preview)
        logo_import = QPushButton("导入 Logo…")
        logo_import.clicked.connect(self._choose_logo)
        logo_row.addWidget(logo_import)
        self._logo_remove = QPushButton("移除 Logo")
        self._logo_remove.clicked.connect(self._remove_logo)
        logo_row.addWidget(self._logo_remove)
        logo_row.addStretch()
        form.addRow("公司 Logo", logo_row)
        self._update_logo_preview()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    @staticmethod
    def logo_pixmap(encoded):
        pixmap = QPixmap()
        if encoded:
            pixmap.loadFromData(QByteArray.fromBase64(encoded.encode("ascii", errors="ignore")))
        return pixmap

    def _choose_logo(self):
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("导入 Logo…"), "",
            i18n.tr("图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.ico);;所有文件 (*.*)"))
        if not path:
            return
        def load_logo():
            reader = QImageReader(path)
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid() and max(size.width(), size.height()) > 1024:
                reader.setScaledSize(size.scaled(1024, 1024, Qt.AspectRatioMode.KeepAspectRatio))
            image = reader.read()
            buffer = QBuffer()
            buffer.open(QBuffer.OpenModeFlag.WriteOnly)
            if not image.isNull() and image.save(buffer, "PNG"):
                return bytes(buffer.data().toBase64()).decode("ascii")
            return ""

        logo_data = run_import(self, "导入 Logo…", "正在读取 Logo 图片…", load_logo)
        if not logo_data:
            QMessageBox.warning(self, i18n.tr("导入 Logo…"), i18n.tr("无法读取这张 Logo 图片。"))
            return
        self._logo_data = logo_data
        self._update_logo_preview()

    def _remove_logo(self):
        self._logo_data = ""
        self._update_logo_preview()

    def _update_logo_preview(self):
        pixmap = self.logo_pixmap(self._logo_data)
        self._logo_preview.setPixmap(pixmap.scaled(
            self._logo_preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation) if not pixmap.isNull() else QPixmap())
        self._logo_remove.setEnabled(not pixmap.isNull())

    def result_fields(self):
        fields = {key: edit.text().strip() for key, edit in self._edits.items()}
        fields["company_logo"] = self._logo_data
        return fields


class CoverPage(QWidget):
    """项目封面，展示客户、绘制单位和签署信息。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._info = {}
        self._company_logo = QPixmap()
        self.setMinimumSize(420, 300)

    def set_info(self, info):
        info = dict(info or {})
        if info.get("company_logo") != self._info.get("company_logo"):
            self._company_logo = CoverInfoDialog.logo_pixmap(info.get("company_logo"))
        self._info = info
        self.update()

    def _font(self, px, bold=False):
        f = QFont(self.font())
        f.setPixelSize(max(7, int(px)))
        f.setBold(bold)
        return f

    def paintEvent(self, event):
        info = self._info
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        # 背景（深色主题下用深灰，避免刺眼）
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        background = (theme.palette(theme.current())["bg"] if theme.current() == "lightgray"
                      else "#2b2b2b" if dark else "#dfe3e8")
        p.fillRect(self.rect(), QColor(background))
        # 图纸：A3 横向比例，居中并留边
        ratio = 420.0 / 297.0
        margin = 18.0
        avail = QRectF(margin, margin, max(1.0, self.width() - 2 * margin),
                       max(1.0, self.height() - 2 * margin))
        w = min(avail.width(), avail.height() * ratio)
        h = w / ratio
        sheet = QRectF(avail.center().x() - w / 2.0, avail.center().y() - h / 2.0, w, h)
        p.fillRect(sheet, QColor("#ffffff"))
        p.setPen(QPen(QColor("#9aa4b1"), 1))
        p.drawRect(sheet)
        inset = max(5.0, h * 0.022)
        p.setPen(QPen(QColor("#1f2937"), max(1.0, h * 0.004)))
        p.drawRect(sheet.adjusted(inset, inset, -inset, -inset))

        ink = QColor("#1f2937")
        sub = QColor("#5b6675")
        line = QColor("#b6bec8")
        brand = QColor("#e8611a")
        left = sheet.left() + inset * 2.6
        right = sheet.right() - inset * 2.6
        width = max(1.0, right - left)

        def text(x, y, s, px, color=ink, bold=False, max_width=None):
            text_width = width if max_width is None else max_width
            f = self._font(px, bold)
            p.setFont(f)
            p.setPen(QPen(color))
            fm = QFontMetrics(f)
            txt = fm.elidedText(str(s), Qt.TextElideMode.ElideRight, int(text_width))
            p.drawText(QRectF(x, y - px * 1.4, text_width, px * 2.0),
                       Qt.AlignmentFlag.AlignLeft, txt)

        brand_width = width * 0.36
        text(left, sheet.top() + h * 0.10, "封面", h * 0.055, brand, True,
             max_width=brand_width)
        text(left, sheet.top() + h * 0.15, "COVER SHEET · OrangeCircuit",
             h * 0.018, sub, max_width=brand_width)

        # 公司抬头整体靠右，名称、地址、电话各一行，Logo 紧贴文字块左侧。
        company_top = sheet.top() + h * 0.041
        company_rows = [
            (info.get(key) or "", offset, self._font(h * size, bold), row_height, color)
            for key, offset, size, row_height, bold, color in (
                ("company", 0, 0.043, 0.059, True, ink),
                ("company_address", 0.059, 0.020, 0.031, False, sub),
                ("company_phone", 0.090, 0.020, 0.031, False, sub),
            )
        ]
        logo = self._company_logo
        logo_size = QSizeF(0, 0)
        if not logo.isNull():
            logo_size = QSizeF(logo.size()).scaled(
                QSizeF(width * 0.16, h * 0.123), Qt.AspectRatioMode.KeepAspectRatio)
        natural_width = max(QFontMetrics(font).horizontalAdvance(value)
                            for value, _, font, _, _ in company_rows)
        logo_gap = h * 0.028 if not logo.isNull() and natural_width else 0
        company_width = min(natural_width, width * 0.61 - logo_size.width() - logo_gap)
        company_left = right - company_width
        if not logo.isNull():
            logo_rect = QRectF(company_left - logo_gap - logo_size.width(),
                               company_top + (h * 0.123 - logo_size.height()) / 2,
                               logo_size.width(), logo_size.height())
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(logo_rect, logo, QRectF(logo.rect()))
        for value, offset, font, row_height, color in company_rows:
            p.setFont(font)
            p.setPen(color)
            row = QRectF(company_left, company_top + h * offset, company_width, h * row_height)
            value = QFontMetrics(font).elidedText(value, Qt.TextElideMode.ElideRight,
                                                  int(company_width))
            p.drawText(row, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, value)
        p.setPen(QPen(line, max(1.0, h * 0.0025)))
        p.drawLine(QPointF(left, sheet.top() + h * 0.18),
                   QPointF(right, sheet.top() + h * 0.18))

        # 项目名称（主标题）
        project = str(info.get("project") or "未命名项目")
        f = self._font(h * 0.062, True)
        p.setFont(f)
        p.setPen(QPen(ink))
        fm = QFontMetrics(f)
        p.drawText(QRectF(left, sheet.top() + h * 0.215, width, h * 0.10),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   fm.elidedText(project, Qt.TextElideMode.ElideRight, int(width)))
        text(left, sheet.top() + h * 0.332, "电气原理图设计 · 项目封面", h * 0.020, sub)

        # 主要信息（两列表格）
        rows = [(label, info.get(key) or "—") for key, label in COVER_FIELDS if key != "project"]
        rows.append(("工程文件", info.get("file") or "—"))
        top = sheet.top() + h * 0.365
        step = h * 0.45 / len(rows)
        label_w = width * 0.26
        for i, (k, v) in enumerate(rows):
            y = top + step * i
            p.setPen(QPen(line, 1))
            p.drawLine(QPointF(left, y + step * 0.78),
                       QPointF(right, y + step * 0.78))
            f = self._font(h * 0.021, True)
            p.setFont(f)
            p.setPen(QPen(sub))
            p.drawText(QRectF(left, y, label_w, step * 0.78),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), i18n.tr(k))
            f = self._font(h * 0.023)
            p.setFont(f)
            p.setPen(QPen(ink))
            fm = QFontMetrics(f)
            p.drawText(QRectF(left + label_w, y, width - label_w, step * 0.78),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       fm.elidedText(str(v), Qt.TextElideMode.ElideRight,
                                     int(width - label_w)))

        # 右下角标题栏（与图纸图框一致）
        tb_h = h * 0.085
        tb = QRectF(left, sheet.bottom() - inset - h * 0.025 - tb_h, width, tb_h)
        p.setPen(QPen(line, 1))
        p.drawRect(tb)
        p.drawLine(QPointF(left + width * 0.5, tb.top()),
                   QPointF(left + width * 0.5, tb.bottom()))
        cells = [("设计", info.get("designer") or "—"),
                 ("审核", info.get("checker") or "—"),
                 ("日期", info.get("date") or "—"),
                 ("图号", info.get("drawing_no") or "—")]
        cw = width / 4.0
        for i, (k, v) in enumerate(cells):
            cx = left + cw * i
            if i:
                p.drawLine(QPointF(cx, tb.top()), QPointF(cx, tb.bottom()))
            f = self._font(h * 0.014)
            p.setFont(f)
            p.setPen(QPen(sub))
            p.drawText(QRectF(cx + 4, tb.top(), cw - 8, tb.height() * 0.4),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), k)
            f = self._font(h * 0.019)
            p.setFont(f)
            p.setPen(QPen(ink))
            fm = QFontMetrics(f)
            p.drawText(QRectF(cx + 4, tb.top() + tb.height() * 0.38, cw - 8,
                              tb.height() * 0.58),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       fm.elidedText(str(v), Qt.TextElideMode.ElideRight, int(cw - 8)))

# 可配置快捷键的默认值（“选择模式”固定用 Esc，不在此列）
DEFAULT_SHORTCUTS = {
    "undo": "Ctrl+Z",
    "redo": "Ctrl+Y",
    "line": "D",
    "repeat_connect": "C",
    "cross": "S",
    "find": "V",
    "break_wire": "X",
    "delete": "Del",
    "rotate": "Ctrl+R",
    "zoom_in": "Ctrl++",
    "zoom_out": "Ctrl+-",
    "fit": "Ctrl+0",
}

# 操作栏新增项只登记命令，不分配按键。分组同时用于设置页和运行时绑定。
TOOL_SHORTCUT_GROUPS = {
    "导线与标注": {
        "line_ortho": "正交画线", "line_diagonal": "画斜线",
        "crossref": "跨接点", "crossblock": "跨接块",
        "annotate": "手动标注主线号", "branch_annot": "线号分支标注",
        "auto_annot": "自动标注主线号", "wire_break": "中断点",
        "wire_glue": "粘合线束", "wire_trim": "剪切导线",
        "wire_color": "导线颜色", "wire_width": "线宽",
        "wire_type": "线型", "wire_spacing": "线型间距",
    },
    "放置与查找": {
        "terminal": "端子排放置", "cabinet_term": "电柜插头放置",
        "divider": "添加柜内/柜外分界线", "find_part": "查找元件",
        "find_wire": "查找线号", "find_unmarked": "查找未标注线束",
    },
    "图形与排列": {
        "text": "文字备注", "rect": "矩形", "ellipse": "椭圆", "arrow": "箭头",
        "import_img": "导入图形", "import_gallery": "从图库导入",
        "mirror_h": "水平镜像", "mirror_v": "垂直镜像",
        "position_lock": "锁定 / 解锁位置", "lock": "锁定位置", "unlock": "解锁位置",
        "align_h": "水平对齐", "align_v": "垂直对齐",
        "align_hdist": "水平均分", "align_vdist": "垂直均分",
    },
    "图纸与导出": {
        "reference_file": "打开参考文件", "harness": "线束图",
        "cabinet_open": "开孔图", "cabinet_arrange": "布局图",
        "export_pdf": "导出原理图 PDF", "export_dxf": "导出原理图 DXF",
        "export_xlsx": "导出零部件 BOM（XLSX）",
    },
}
TOOL_SHORTCUTS = {key: label for group in TOOL_SHORTCUT_GROUPS.values()
                  for key, label in group.items()}
DEFAULT_SHORTCUTS.update(dict.fromkeys(TOOL_SHORTCUTS, ""))

# 程序底色=黑色时的深色皮肤（图纸也会同步切换为黑纸白线）
DARK_QSS = """
QWidget { background: #2b2b2b; color: #e0e0e0; }
QMainWindow, QDialog { background: #2b2b2b; }
QMenuBar { background: #2b2b2b; color: #e0e0e0; padding: 2px; }
QMenuBar::item { padding: 4px 10px; border-radius: 4px; }
QMenuBar::item:selected { background: #444444; }
QMenu { background: #2b2b2b; color: #e0e0e0; border: 1px solid #555555; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 14px; border-radius: 4px; }
QMenu::item:selected { background: #4a4a4a; }
QMenu::separator { height: 1px; background: #555555; margin: 4px 8px; }
QToolBar { background: #2b2b2b; border: none;
           spacing: 4px; padding: 3px 6px; }
QToolBar::separator { background: #4a4a4a; width: 1px; margin: 4px 6px; }
QToolButton { border: 1px solid transparent; border-radius: 6px; padding: 2px; }
QToolButton:hover { background: #3a3d40; border-color: #555555; }
QToolButton:pressed { background: #333333; }
QToolButton:checked { background: #4a2a2a; border-color: #8d4a4a; }
QToolTip { background: #1f1f1f; color: #eeeeee; border: 1px solid #555555;
           padding: 4px 6px; border-radius: 4px; }
QStatusBar { background: #2b2b2b; color: #cfcfcf; border-top: 1px solid #3a3a3a; }
QStatusBar::item { border: none; }
QDockWidget { color: #e0e0e0; }
QDockWidget::title { background: #2b2b2b; padding: 6px; border-bottom: 1px solid #3a3a3a; }
QTreeWidget, QListWidget, QPlainTextEdit, QLineEdit, QComboBox,
QSpinBox, QDoubleSpinBox, QKeySequenceEdit {
    background: #1f1f1f; color: #e0e0e0; border: 1px solid #4a4a4a; border-radius: 6px;
    alternate-background-color: #262626;
    selection-background-color: #455a64; selection-color: #ffffff;
}
QComboBox { padding: 2px 6px; }
QTreeWidget::item, QListWidget::item { padding: 3px 2px; border: none; border-radius: 0px; }
QTreeWidget::item:selected, QListWidget::item:selected {
    background: #455a64; color: #ffffff;
}
QTreeWidget::item:hover, QListWidget::item:hover { background: #343a3d; }
QHeaderView::section { background: #333333; color: #dddddd; border: none;
                       border-bottom: 1px solid #484848; padding: 6px 8px; }
QTableWidget { background: #1f1f1f; alternate-background-color: #262626; color: #e0e0e0;
               border: 1px solid #4a4a4a; border-radius: 6px;
               gridline-color: #3a3a3a; selection-background-color: #455a64;
               selection-color: #ffffff; }
QTableWidget::item { padding: 4px 6px; }
QTableWidget::item:selected { background: #455a64; color: #ffffff; }
QTabWidget::pane { border: 1px solid #484848; border-radius: 8px; background: #2b2b2b; }
QTabBar::tab { background: transparent; color: #cfcfcf; padding: 6px 8px;
               margin-right: 2px; border: 1px solid transparent; border-radius: 6px; }
QTabBar::tab:selected { background: #383838; color: #ffb27a; border: 1px solid #484848; }
QPushButton { background: #3c3f41; color: #e8e8e8; border: 1px solid #555555;
              border-radius: 6px; padding: 5px 14px; }
QPushButton:hover { background: #4a4d4f; border-color: #6a6a6a; }
QPushButton:pressed { background: #333333; }
QPushButton:disabled { color: #7f7f7f; background: #333333; border-color: #464646; }
QGroupBox { color: #e0e0e0; border: 1px solid #484848; border-radius: 8px;
            margin-top: 10px; padding-top: 10px; background: #2b2b2b; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
QCheckBox, QRadioButton { color: #e0e0e0; spacing: 6px; }
QLabel { color: #e0e0e0; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #5a5f63; min-height: 30px; border-radius: 5px; }
QScrollBar::handle:vertical:hover { background: #6f7478; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #5a5f63; min-width: 30px; border-radius: 5px; }
QSplitter::handle { background: #3a3a3a; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
"""

# 浅色主题：与深色主题同一套视觉规范（圆角、留白、橙色强调）
LIGHT_QSS = """
QWidget { background: #f3f5f9; color: #1f2a37; }
QMainWindow, QDialog { background: #f3f5f9; }
QMenuBar { background: #ffffff; color: #1f2a37; padding: 2px; }
QMenuBar::item { padding: 4px 10px; border-radius: 4px; }
QMenuBar::item:selected { background: #eef3fb; }
QMenu { background: #ffffff; color: #1f2a37; border: 1px solid #dfe5ee; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 14px; border-radius: 4px; }
QMenu::item:selected { background: #fff1e8; color: #b24610; }
QMenu::separator { height: 1px; background: #e8ecf3; margin: 4px 8px; }
QToolBar { background: #ffffff; border: none;
           spacing: 4px; padding: 3px 6px; }
QToolBar::separator { background: #e6eaf1; width: 1px; margin: 4px 6px; }
QToolButton { border: 1px solid transparent; border-radius: 6px; padding: 2px; }
QToolButton:hover { background: #eef3fb; border-color: #dbe4f0; }
QToolButton:pressed { background: #e3ebf7; }
QToolButton:checked { background: #fff0e6; border-color: #f4c3a1; }
QStatusBar { background: #ffffff; color: #4b5866; border-top: 1px solid #e2e7ef; }
QStatusBar::item { border: none; }
QToolTip { background: #1f2a37; color: #f7f9fc; border: 1px solid #1f2a37;
           padding: 4px 6px; border-radius: 4px; }
QDockWidget { color: #1f2a37; }
QDockWidget::title { background: #f3f5f9; padding: 6px; border-bottom: 1px solid #e6eaf1; }
QTreeWidget, QListWidget, QPlainTextEdit, QLineEdit, QComboBox,
QSpinBox, QDoubleSpinBox, QKeySequenceEdit {
    background: #ffffff; color: #1f2a37; border: 1px solid #dfe5ee; border-radius: 6px;
    selection-background-color: #e8f0fb; selection-color: #123a66;
}
QComboBox { padding: 2px 6px; }
QTreeWidget::item, QListWidget::item { padding: 3px 2px; border: none; border-radius: 0px; }
QTreeWidget::item:selected, QListWidget::item:selected { background: #e8f0fb; color: #123a66; }
QTreeWidget::item:hover, QListWidget::item:hover { background: #f4f8fd; }
QHeaderView::section { background: #f6f8fc; color: #5b6675; border: none;
                       border-bottom: 1px solid #e6eaf1; padding: 6px 8px; }
QTableWidget { background: #ffffff; alternate-background-color: #f7f9fc; color: #1f2a37;
               border: 1px solid #e2e7ef; border-radius: 6px;
               gridline-color: #edf1f6; selection-background-color: #e8f0fb;
               selection-color: #123a66; }
QTableWidget::item { padding: 4px 6px; }
QTableWidget::item:selected { background: #e8f0fb; color: #123a66; }
QTabWidget::pane { border: 1px solid #e2e7ef; border-radius: 8px; background: #ffffff; }
QTabBar::tab { background: transparent; color: #5b6675; padding: 6px 8px;
               margin-right: 2px; border: 1px solid transparent; border-radius: 6px; }
QTabBar::tab:selected { background: #ffffff; color: #b24610; border: 1px solid #e2e7ef; }
QPushButton { background: #ffffff; color: #1f2a37; border: 1px solid #d8e0ec;
              border-radius: 6px; padding: 5px 14px; }
QPushButton:hover { background: #f4f8fd; border-color: #b9c8dd; }
QPushButton:pressed { background: #eaf1fa; }
QPushButton:disabled { color: #a7b1bf; background: #f5f7fa; border-color: #e7ebf1; }
QGroupBox { color: #1f2a37; border: 1px solid #e2e7ef; border-radius: 8px;
            margin-top: 10px; padding-top: 10px; background: #ffffff; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
QCheckBox, QRadioButton { color: #1f2a37; spacing: 6px; }
QLabel { color: #1f2a37; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c9d3e0; min-height: 30px; border-radius: 5px; }
QScrollBar::handle:vertical:hover { background: #aebcd0; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #c9d3e0; min-width: 30px; border-radius: 5px; }
QSplitter::handle { background: #e6eaf1; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
"""


_SIDEBAR_TREE_INDENT_KEY = "ui/navigation_and_parts_indent"
_TREE_HL_ROLE = Qt.ItemDataRole.UserRole + 99


class _PartsHighlightDelegate(QStyledItemDelegate):
    """元件列表紫色定位底色。

    应用级 QSS 存在 `QTreeWidget::item` 规则时，Qt 会用样式表绘制行背景，
    `QTreeWidgetItem.setBackground()` 不会真正显示（数据有值、界面仍是白底）。
    这里在委托绘制前直接铺一层底色，保证界面上可见。
    """

    @staticmethod
    def _component_row(index):
        data = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        return isinstance(data, dict) and data.get("type") in ("part", "connector")

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if self._component_row(index):
            # 只规整列表显示，保留设备库原文、备注与工具提示。
            option.text = " ".join(option.text.splitlines())

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        if self._component_row(index):
            # 避免字体回退、隐藏列或换行导致同级元件行高不同。点位网格仍可动态增高。
            size.setHeight(option.fontMetrics.height() + 6)
        return size

    def paint(self, painter, option, index):
        bg = index.data(_TREE_HL_ROLE)
        if bg:
            painter.fillRect(option.rect, QColor(bg))
        super().paint(painter, option, index)


class _PartsHeader(QHeaderView):
    def paintSection(self, painter, rect, logical_index):
        super().paintSection(painter, rect, logical_index)
        if self.sectionPosition(logical_index) + self.sectionSize(logical_index) < self.length():
            theme.paint_short_separator(painter, rect.right(), rect.top(), rect.height())


def _component_action_row(item):
    """多页插头行沿用所属元件的操作，点位拖放仍使用原始行。"""
    if item is None:
        return None
    data = item.data(0, Qt.ItemDataRole.UserRole) or {}
    if data.get("type") == "connector" and data.get("group_only"):
        parent = item.parent()
        if parent is not None:
            owner = parent.data(0, Qt.ItemDataRole.UserRole) or {}
            if owner.get("type") == "part" and owner.get("id") == data.get("part_id"):
                return parent
    return item


class _PartsTree(BranchTree):
    """元件列表树：点位沿树层级缩进，使用本行剩余的可见宽度。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        header = _PartsHeader(Qt.Orientation.Horizontal, self)
        header.setSectionsMovable(True)
        header.setFirstSectionMovable(False)
        header.setHighlightSections(False)
        self.setHeader(header)
        self._grid_rows = []
        self._manual_horizontal_offset = 0
        self._horizontal_bar_pressed = False
        # 覆盖层和 viewport 同层，点位位置使用树的滚动偏移统一计算。
        self._pin_layer = QWidget(self)
        self._pin_layer.hide()
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._grid_fit_timer = QTimer(self)
        self._grid_fit_timer.setSingleShot(True)
        self._grid_fit_timer.timeout.connect(self._fit_grid_rows)
        self.itemExpanded.connect(self.schedule_grid_fit)
        self.itemCollapsed.connect(self.schedule_grid_fit)
        # 点位图标相对本层级的附加缩进（由设置窗口调节）
        self.left_margin = 10
        bar = self.horizontalScrollBar()
        bar.setSingleStep(8)
        bar.installEventFilter(self)
        bar.actionTriggered.connect(self._remember_horizontal_action)
        bar.valueChanged.connect(self._restore_horizontal_offset)

    def _remember_horizontal_action(self, _action):
        # 滑条操作先更新 sliderPosition，再触发 valueChanged。
        if self._horizontal_bar_pressed:
            self._manual_horizontal_offset = self.horizontalScrollBar().sliderPosition()

    def _restore_horizontal_offset(self):
        # Qt 定位选中项和重排列表都会写滑条值。保留用户选定的位置，
        # 即使列表暂时变窄，也只在当前有效范围内显示。
        bar = self.horizontalScrollBar()
        offset = max(bar.minimum(), min(self._manual_horizontal_offset, bar.maximum()))
        if bar.value() != offset:
            bar.setValue(offset)

    def eventFilter(self, obj, ev):
        if obj is self.horizontalScrollBar():
            event_type = ev.type()
            if event_type == QEvent.Type.Wheel:
                return True
            if event_type in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                self._horizontal_bar_pressed = True
            elif event_type in (QEvent.Type.MouseButtonRelease, QEvent.Type.Hide,
                                QEvent.Type.UngrabMouse):
                self._horizontal_bar_pressed = False
        return super().eventFilter(obj, ev)

    def wheelEvent(self, ev):
        if (ev.modifiers() & Qt.KeyboardModifier.ShiftModifier
                or (not ev.angleDelta().y() and not ev.pixelDelta().y())):
            ev.accept()
            return
        super().wheelEvent(ev)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            owner = _component_action_row(item)
            data = (owner.data(0, Qt.ItemDataRole.UserRole) or {}) if owner is not None else {}
            if data.get("type") == "part" and self.indexAt(pos).isValid():
                # 元件行双击打开属性，展开与收起仍由左侧箭头控制。
                event.accept()
                self.itemDoubleClicked.emit(item, self.indexAt(pos).column())
                return
        super().mouseDoubleClickEvent(event)

    def add_grid_row(self, item, grid):
        """点位挂在覆盖层，通过所属树行确定位置。"""
        grid.setParent(self._pin_layer)
        self._grid_rows.append((item, grid))
        self.schedule_grid_fit()

    def schedule_grid_fit(self, *_):
        if self._grid_rows and not self._grid_fit_timer.isActive():
            self._grid_fit_timer.start(0)

    def scroll_to_pin(self, item, chip):
        self._fit_grid_rows()
        self.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
        self._fit_grid_rows()
        row = self.visualRect(self.indexFromItem(item, 0))
        offset = row.top() + chip.geometry().center().y() - self.viewport().height() // 2
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + offset)

    def clear(self):
        for _, grid in self._grid_rows:
            grid.hide()
            grid.deleteLater()
        self._grid_rows = []
        self._pin_layer.hide()
        super().clear()

    def _fit_grid_rows(self):
        vp = self.viewport()
        if vp is None:
            return
        viewport_width = vp.width()
        scroll_x = self.horizontalOffset()
        self._pin_layer.setGeometry(vp.geometry())
        hit_region = QRegion()
        alive = []
        pending_heights = []
        for it, wid in self._grid_rows:
            try:
                index = self.indexFromItem(it, 0)
                r = self.visualRect(index)
            except RuntimeError:
                wid.hide()
                wid.deleteLater()
                continue          # 该行已被销毁（列表重建中）
            alive.append((it, wid))
            if r.height() <= 0:
                wid.hide()
                continue
            minimum_width = wid.minimum_grid_width()
            if viewport_width < minimum_width:
                wid.hide()
                continue
            depth = int(self.rootIsDecorated())
            while (index := index.parent()).isValid():
                depth += 1
            left = max(0, min(depth * self.indentation() + self.left_margin,
                              viewport_width - minimum_width))
            width = viewport_width - left
            height = wid.fit_width(width)
            if it.sizeHint(0).height() != height:
                pending_heights.append((it, height))
            if height <= r.height() and r.y() < vp.height() and r.y() + height > 0:
                wid.setGeometry(left - scroll_x, r.y(), width, height)
                wid.show()
                for chip in wid.chips:
                    hit_region |= QRegion(chip.geometry().translated(wid.pos()))
            else:
                wid.hide()  # 等待树行增高，避免一帧内覆盖下一行
        self._grid_rows = alive
        hit_region &= QRegion(vp.rect())
        if hit_region.isEmpty():
            self._pin_layer.hide()
        else:
            self._pin_layer.setMask(hit_region)
            self._pin_layer.raise_()
            self._pin_layer.show()
        for item, height in pending_heights:
            item.setSizeHint(0, QSize(0, height))
        if pending_heights:
            self.schedule_grid_fit()

    def updateGeometries(self):
        super().updateGeometries()
        self._restore_horizontal_offset()
        self.schedule_grid_fit()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if (dx or dy) and self._grid_rows:
            self._fit_grid_rows()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.schedule_grid_fit()


class ImageAssetDialog(QDialog):
    """图片素材配置：旋转 / 翻转 / 亮度 / 对比度，保存回素材库。"""

    def __init__(self, db, asset_id, parent=None):
        super().__init__(parent)
        self.db = db
        self.asset_id = asset_id
        self.setWindowTitle("图片素材配置")
        self.resize(780, 520)
        self._angle = 0
        self._flip_h = False
        self._flip_v = False
        name, blob = db.get_image_asset(asset_id)
        self._orig = QImage.fromData(blob) if blob else QImage()
        self._preview_src = self._orig
        if not self._orig.isNull():
            self._preview_src = self._orig.scaled(
                360, 360, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)

        root = QHBoxLayout(self)
        self.lbl_preview = QLabel()
        self.lbl_preview.setMinimumSize(420, 380)
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setStyleSheet(
            "background:#f7f8fa;border:1px solid #dbe4f0;border-radius:6px;color:#78828f;")
        root.addWidget(self.lbl_preview, 1)

        side = QVBoxLayout()
        root.addLayout(side)
        side.addWidget(QLabel(name or i18n.trf("图片{id}", id=asset_id)))
        row_rot = QHBoxLayout()
        b_rot = QPushButton("旋转 90°")
        b_rot.clicked.connect(self._rotate)
        b_flip_h = QPushButton("水平翻转")
        b_flip_h.clicked.connect(self._flip_horiz)
        row_rot.addWidget(b_rot)
        row_rot.addWidget(b_flip_h)
        side.addLayout(row_rot)
        b_flip_v = QPushButton("垂直翻转")
        b_flip_v.clicked.connect(self._flip_vert)
        side.addWidget(b_flip_v)

        self.sl_bright = QSlider(Qt.Orientation.Horizontal)
        self.sl_bright.setRange(-100, 100)
        self.sl_bright.setValue(0)
        self.lbl_bright = QLabel("0")
        self.sl_bright.valueChanged.connect(lambda v: self.lbl_bright.setText(str(v)))
        self.sl_bright.sliderReleased.connect(self._update_preview)
        bl = QHBoxLayout()
        bl.addWidget(QLabel("亮度"))
        bl.addWidget(self.sl_bright, 1)
        bl.addWidget(self.lbl_bright)
        side.addLayout(bl)

        self.sl_contrast = QSlider(Qt.Orientation.Horizontal)
        self.sl_contrast.setRange(-100, 100)
        self.sl_contrast.setValue(0)
        self.lbl_contrast = QLabel("0")
        self.sl_contrast.valueChanged.connect(lambda v: self.lbl_contrast.setText(str(v)))
        self.sl_contrast.sliderReleased.connect(self._update_preview)
        cl = QHBoxLayout()
        cl.addWidget(QLabel("对比度"))
        cl.addWidget(self.sl_contrast, 1)
        cl.addWidget(self.lbl_contrast)
        side.addLayout(cl)

        b_reset = QPushButton("重置")
        b_reset.clicked.connect(self._reset)
        side.addWidget(b_reset)
        side.addStretch(1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        side.addWidget(btns)
        self._update_preview()

    def _reset(self):
        self._angle = 0
        self._flip_h = self._flip_v = False
        for sl, lbl in ((self.sl_bright, self.lbl_bright),
                        (self.sl_contrast, self.lbl_contrast)):
            sl.blockSignals(True)
            sl.setValue(0)
            sl.blockSignals(False)
            lbl.setText("0")
        self._update_preview()

    def _rotate(self):
        self._angle = (self._angle + 90) % 360
        self._update_preview()

    def _flip_horiz(self):
        self._flip_h = not self._flip_h
        self._update_preview()

    def _flip_vert(self):
        self._flip_v = not self._flip_v
        self._update_preview()

    @staticmethod
    def _apply_effects(img, angle=0, flip_h=False, flip_v=False,
                       brightness=0, contrast=0):
        if img.isNull():
            return img
        out = img
        if angle:
            out = out.transformed(QTransform().rotate(angle),
                                  Qt.TransformationMode.SmoothTransformation)
        if flip_h or flip_v:
            out = out.mirrored(flip_h, flip_v)
        if not brightness and not contrast:
            return out
        out = out.convertToFormat(QImage.Format.Format_ARGB32)
        b = int(brightness * 2.55)
        c = (contrast + 100) / 100.0
        n = out.width() * out.height() * 4
        data = bytearray(bytes(out.bits()[:n]))
        for i in range(0, n, 4):
            for k in (0, 1, 2):
                v = int((data[i + k] - 128) * c + 128 + b)
                data[i + k] = 0 if v < 0 else (255 if v > 255 else v)
        return QImage(bytes(data), out.width(), out.height(),
                      QImage.Format.Format_ARGB32).copy()

    def _update_preview(self):
        img = self._apply_effects(
            self._preview_src, self._angle, self._flip_h, self._flip_v,
            self.sl_bright.value(), self.sl_contrast.value())
        if img.isNull():
            self.lbl_preview.setText("图片无法读取")
            return
        pm = QPixmap.fromImage(img).scaled(
            max(200, self.lbl_preview.width() - 12),
            max(200, self.lbl_preview.height() - 12),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        self.lbl_preview.setPixmap(pm)

    def _save(self):
        img = self._apply_effects(
            self._orig, self._angle, self._flip_h, self._flip_v,
            self.sl_bright.value(), self.sl_contrast.value())
        if img.isNull():
            QMessageBox.warning(self, "图片素材配置", "图片无法读取，未保存。")
            return
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        self.db.update_image_asset_data(self.asset_id, bytes(ba.data()))
        self.saved = True
        self.accept()


class _ArrowSpin(QWidget):
    """整数调节控件：左侧 QSpinBox + 右侧自绘上/下箭头，每次加减 1。

    原生 QSpinBox 上下箭头较小且深色主题下不易看清，这里隐藏原生箭头，
    改用两个自绘三角按钮（12×11），颜色取调色板文字色，深浅主题均可见。
    """

    BTN_W = 12
    BTN_H = 11

    class _ArrowButton(QToolButton):
        """自绘上/下三角的箭头按钮。"""

        def __init__(self, up=True, parent=None):
            super().__init__(parent)
            self._up = bool(up)
            self.setFixedSize(_ArrowSpin.BTN_W, _ArrowSpin.BTN_H)
            self.setAutoRaise(True)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("加 1" if self._up else "减 1")

        def paintEvent(self, event):
            super().paintEvent(event)
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            # 深色主题下调色板文字色仍为黑色，这里按所在窗口主题改取亮色
            win = self.window()
            if (getattr(win, "_dark", False) or getattr(win, "_dark_theme", False)):
                col = QColor("#e0e0e0")
            else:
                col = self.palette().color(QPalette.ColorRole.WindowText)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            w, h = float(self.width()), float(self.height())
            if self._up:
                pts = [QPointF(w / 2, 3.0), QPointF(w / 2 - 3.2, h - 3.0),
                       QPointF(w / 2 + 3.2, h - 3.0)]
            else:
                pts = [QPointF(w / 2, h - 3.0), QPointF(w / 2 - 3.2, 3.0),
                       QPointF(w / 2 + 3.2, 3.0)]
            p.drawPolygon(pts)
            p.end()

    def __init__(self, value=0, minv=0, maxv=9999, suffix="", decimals=0,
                 parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self._decimals = int(decimals or 0)
        if self._decimals:
            self.spin = QDoubleSpinBox()
            self.spin.setDecimals(self._decimals)
        else:
            self.spin = QSpinBox()
        # 用样式表把原生上下箭头宽度压成 0（右侧已有自绘三角按钮）。
        # 注意不能用 setButtonSymbols(NoButtons)：Qt 会把内部行编辑压成 1px，
        # 数值和单位会完全看不见。
        self.spin.setStyleSheet(
            "QSpinBox::up-button, QSpinBox::down-button,"
            "QDoubleSpinBox::up-button, QDoubleSpinBox::down-button"
            "{width:0px;height:0px;border:none;}")
        self.spin.setRange(minv, maxv if self._decimals else int(maxv))
        self.spin.setSingleStep(0.1 if self._decimals else 1)
        # 数字右对齐并留足宽度：长数值（如 1188 px）不会被截断到看不清
        self.spin.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
        self.spin.setMinimumWidth(84)
        self.spin.setMinimumHeight(24)
        if suffix:
            self.spin.setSuffix(suffix)
        self.spin.setValue(value)
        lay.addWidget(self.spin, 1)
        col_btns = QVBoxLayout()
        col_btns.setContentsMargins(0, 0, 0, 0)
        col_btns.setSpacing(1)
        self.btn_up = self._ArrowButton(True)
        self.btn_down = self._ArrowButton(False)
        self.btn_up.clicked.connect(self.spin.stepUp)
        self.btn_down.clicked.connect(self.spin.stepDown)
        col_btns.addWidget(self.btn_up)
        col_btns.addWidget(self.btn_down)
        lay.addLayout(col_btns)

    def value(self):
        return self.spin.value()

    def setValue(self, v):
        self.spin.setValue(v)

    def setRange(self, a, b):
        self.spin.setRange(a, b if self._decimals else int(b))

    def setSuffix(self, s):
        self.spin.setSuffix(s)

    def setSingleStep(self, s):
        self.spin.setSingleStep(s if self._decimals else int(s))

    def lineEdit(self):
        return self.spin.lineEdit()


class SettingsDialog(QDialog):
    """设置窗口：程序底色、图纸显示（查找减淡 / 端子点颜色）+ 全部操作的快捷键。"""

    ITEMS = [
        ("undo", "撤销"),
        ("redo", "重做（另支持 Ctrl+Shift+Z）"),
        ("line", "画线模式（正交折线）"),
        ("repeat_connect", "重复连接"),
        ("cross", "跨接模式（跨接点 / 跨接块）"),
        ("find", "查找模式"),
        ("break_wire", "打断当前线束（同画线模式 Enter）"),
        ("delete", "删除所选"),
        ("rotate", "右旋 90°"),
        ("zoom_in", "放大"),
        ("zoom_out", "缩小"),
        ("fit", "适应窗口"),
        *TOOL_SHORTCUTS.items(),
    ]

    def __init__(self, theme_key, shortcuts, find_dim_pct=70, pin_color="#d32f2f",
                 pin_connected="#2e7d32", icon_margin=10, tree_indent=SIDEBAR_INDENT,
                 welcome_bg="", font_size=10, language="zh",
                 share_url="", share_auto_login=False, db=None, parent=None,
                 start_page=None, gallery_dir="", *, find_object_dim_pct=55,
                 divider_color=DEFAULT_DIVIDER_COLOR, wire_color=DEFAULT_SCHEMATIC_WIRE_COLOR):
        super().__init__(parent)
        self._db = db
        self._imported = False
        theme_key = _theme_normalize(theme_key)
        self._theme_key = theme_key
        self._dark_theme = theme.is_dark(theme_key)
        self.setWindowTitle("设置")
        self.resize(760, 560)
        self.setMinimumSize(680, 480)
        root = QHBoxLayout(self)
        self.nav = QListWidget()
        self.nav.setObjectName("settingsNav")
        self.nav.setFixedWidth(210)
        self.nav.setSpacing(2)
        # 选中项只保留一层整块底色：不加边框、不加额外填充，避免文字上下出现第二块色块
        self.nav.setStyleSheet(self._nav_qss())
        root.addWidget(self.nav)
        right = QVBoxLayout()
        root.addLayout(right, 1)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, 1)
        self._page_layouts = {}
        cross_table_settings = start_page == "跨接块点位备注表"
        if cross_table_settings:
            start_page = "备注设置"
        for title in ("外观配色", "界面语言", "元件列表", "背景", "窗口与布局",
                      "线号标注", "备注设置", "线束图", "开孔与布局图", "共享设备库", "图库", "导入导出", "快捷键"):
            self.nav.addItem(i18n.tr(title))
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            self.pages.addWidget(page)
            if title in ("线束图", "背景", "线号标注", "备注设置", "快捷键"):
                # 1：线束设置项较多，整页放进滚动区，窗口变矮时控件不被压扁 / 截断
                scroll = QScrollArea(page)
                scroll.setWidgetResizable(True)
                scroll.setFrameShape(QFrame.Shape.NoFrame)
                scroll.setHorizontalScrollBarPolicy(
                    Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                scroll.setVerticalScrollBarPolicy(
                    Qt.ScrollBarPolicy.ScrollBarAsNeeded)
                content = QWidget()
                cl = QVBoxLayout(content)
                cl.setContentsMargins(0, 0, 8, 0)
                scroll.setWidget(content)
                if title == "快捷键":
                    shortcut_page = page
                if title == "备注设置":
                    remarks_scroll = scroll
                lay.addWidget(scroll)
                self._page_layouts[title] = cl
            else:
                self._page_layouts[title] = lay
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        # 29：从线束图进来时直接定位到对应设置页（默认仍停在第一页）
        if start_page:
            want = i18n.tr(str(start_page))
            for i in range(self.nav.count()):
                if self.nav.item(i).text() == want:
                    self.nav.setCurrentRow(i)
                    break
        self._welcome_bg = str(welcome_bg or "")
        la = self._page_layouts["外观配色"]
        lui = self._page_layouts["界面语言"]
        lp = self._page_layouts["元件列表"]
        lbg = self._page_layouts["背景"]
        lw = self._page_layouts["窗口与布局"]
        lan = self._page_layouts["线号标注"]
        lhar = self._page_layouts["线束图"]
        lsh = self._page_layouts["共享设备库"]
        lg = self._page_layouts["图库"]
        lie = self._page_layouts["导入导出"]
        lk = self._page_layouts["快捷键"]

        remarks_page = self._page_layouts["备注设置"]
        remark_form = QFormLayout()
        style = remark_style()
        self.cb_remark_font = QFontComboBox()
        if style["family"]:
            self.cb_remark_font.setCurrentFont(QFont(style["family"]))
        self.sp_remark_size = QDoubleSpinBox()
        self.sp_remark_size.setRange(4, 72)
        self.sp_remark_size.setSingleStep(0.5)
        self.sp_remark_size.setSuffix(" pt")
        self.sp_remark_size.setValue(style["size"])
        self.btn_remark_color = self._color_button(style["color"], "备注文字颜色",
                                                   default_color="#000000")
        self.sp_remark_distance = QSpinBox()
        self.sp_remark_distance.setRange(0, 2000)
        self.sp_remark_distance.setSingleStep(10)
        self.sp_remark_distance.setSuffix(" px")
        self.sp_remark_distance.setValue(round(style["max_dist"]))
        self.sp_remark_distance.setToolTip(i18n.tr("备注文字中心到元件中心或对应点位的最大距离"))
        remark_form.addRow(i18n.tr("字体"), self.cb_remark_font)
        remark_form.addRow(i18n.tr("字号"), self.sp_remark_size)
        remark_form.addRow(i18n.tr("文字颜色"), self.btn_remark_color)
        remark_form.addRow(i18n.tr("最大距离"), self.sp_remark_distance)
        remarks_page.addLayout(remark_form)
        cross_style = cross_table_style()
        cross_box = QGroupBox(i18n.tr("跨接块点位备注表"))
        cross_form = QFormLayout(cross_box)
        self.cross_table_font = QFontComboBox()
        if cross_style["family"]:
            self.cross_table_font.setCurrentFont(QFont(cross_style["family"]))
        cross_form.addRow(i18n.tr("字体"), self.cross_table_font)
        self.cross_table_fields = {}
        for key, label, suffix in (
            ("header_pt", "表头字号", " pt"), ("body_pt", "正文字号", " pt"),
            ("width", "表格宽度", " px"), ("row_height", "最小行高", " px"),
            ("gap", "表格与跨接块距离", " px"), ("number_percent", "序号列宽比例", " %"),
        ):
            field = QSpinBox()
            _, low, high = CROSS_TABLE_FIELDS[key]
            field.setRange(low, high)
            field.setSuffix(suffix)
            field.setValue(cross_style[key])
            self.cross_table_fields[key] = field
            cross_form.addRow(i18n.tr(label), field)
        preview = QTableWidget(2, 2)
        preview.setHorizontalHeaderLabels([i18n.tr("序号"), i18n.tr("备注")])
        preview.verticalHeader().hide()
        preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        preview.setFixedSize(300, 105)
        for row in range(2):
            preview.setItem(row, 0, QTableWidgetItem(f"P{row + 1}"))
        preview.setItem(0, 1, QTableWidgetItem(i18n.tr("点位备注")))
        header = preview.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ratio = self.cross_table_fields["number_percent"]

        def update_preview():
            family = self.cross_table_font.currentFont()
            family.setPointSize(self.cross_table_fields["body_pt"].value())
            preview.setFont(family)
            header_font = QFont(family)
            header_font.setPointSize(self.cross_table_fields["header_pt"].value())
            header_font.setBold(True)
            header.setFont(header_font)
            with QSignalBlocker(header):
                header.resizeSection(0, round(preview.viewport().width() * ratio.value() / 100))

        def preview_column_moved(section, _old, width):
            if section == 0:
                ratio.setValue(round(100 * width / max(1, preview.viewport().width())))
                update_preview()

        header.sectionResized.connect(preview_column_moved)
        for key in ("number_percent", "header_pt", "body_pt"):
            self.cross_table_fields[key].valueChanged.connect(update_preview)
        self.cross_table_font.currentFontChanged.connect(update_preview)
        update_preview()
        cross_form.addRow(preview)
        remarks_page.addWidget(cross_box)
        remarks_page.addStretch(1)
        if cross_table_settings:
            QTimer.singleShot(0, lambda: remarks_scroll.ensureWidgetVisible(cross_box, 0, 12))

        cabinet_page = self._page_layouts["开孔与布局图"]
        self.cabinet_name_editors = {}
        for kind, title in (("hole", "开孔图孔位备注"), ("layout", "布局图元件名称")):
            box = QGroupBox(i18n.tr(title))
            box_layout = QVBoxLayout(box)
            editor = NameStyleEditor(default_name_style(kind, db=self._db), box)
            self.cabinet_name_editors[kind] = editor
            box_layout.addWidget(editor)
            cabinet_page.addWidget(box)
        dim_box = QGroupBox(i18n.tr("尺寸标注"))
        dim_form = QFormLayout(dim_box)
        self.sp_cabinet_dim_size = QDoubleSpinBox()
        self.sp_cabinet_dim_size.setRange(5, 96)
        self.sp_cabinet_dim_size.setDecimals(1)
        self.sp_cabinet_dim_size.setSingleStep(0.5)
        self.sp_cabinet_dim_size.setSuffix(" pt")
        self.sp_cabinet_dim_size.setValue(default_dimension_size(db=self._db))
        dim_form.addRow(i18n.tr("尺寸标注默认字号"), self.sp_cabinet_dim_size)
        self.sp_hole_dim_snap = QSpinBox()
        self.sp_hole_dim_snap.setRange(*DIMENSION_SNAP_SIZE_RANGE)
        self.sp_hole_dim_snap.setSuffix(" px")
        self.sp_hole_dim_snap.setValue(dimension_snap_size())
        dim_form.addRow(i18n.tr("开孔图标注捕捉点大小"), self.sp_hole_dim_snap)
        cabinet_page.addWidget(dim_box)
        cabinet_page.addStretch(1)

        box_bg = QGroupBox("主题配色（一键切换，仅影响屏幕显示）")
        grid_bg = QGridLayout(box_bg)
        self._theme_radios = {}
        for i, key in enumerate(THEME_ORDER):
            rb = QRadioButton(theme.label(key))
            rb.setToolTip("切换后立即生效，并覆盖原理图 / 线束图 / 孔位图 / 柜内布局")
            rb.setChecked(key == theme_key)
            self._theme_radios[key] = rb
            grid_bg.addWidget(rb, i // 3, i % 3)
        la.addWidget(box_bg)

        # 图纸显示：查找减淡 + 端子点颜色（图纸底色跟随“程序底色”自动适配）
        box_draw = QGroupBox("图纸显示")
        dform = QFormLayout(box_draw)
        self.sp_paper_brightness = QSpinBox()
        self.sp_paper_brightness.setRange(0, 100)
        self.sp_paper_brightness.setSuffix(" %")
        self.sp_paper_brightness.setValue(theme.paper_brightness())
        dform.addRow("绘图图纸颜色亮度", self.sp_paper_brightness)
        self.sp_find_dim = QSpinBox()
        self.sp_find_dim.setRange(0, 100)
        self.sp_find_dim.setSuffix(" %")
        self.sp_find_dim.setToolTip("查找模式下，未命中线束降低的透明度百分比")
        self.sp_find_dim.setValue(int(find_dim_pct))
        dform.addRow("查找时非命中线束降低透明度:", self.sp_find_dim)
        self.sp_find_object_dim = QSpinBox()
        self.sp_find_object_dim.setRange(0, 100)
        self.sp_find_object_dim.setSuffix(" %")
        self.sp_find_object_dim.setValue(int(find_object_dim_pct))
        dform.addRow(i18n.tr("查找时元件及图形降低透明度"), self.sp_find_object_dim)
        self.btn_pin_color = self._color_button(pin_color, "端子点默认颜色")
        self.btn_pin_conn = self._color_button(pin_connected, "端子点已连接颜色")
        dform.addRow("端子点默认颜色:", self.btn_pin_color)
        dform.addRow("端子点已连接颜色:", self.btn_pin_conn)
        self.btn_divider_color = self._color_button(
            divider_color, "柜内外分界线颜色", default_color=DEFAULT_DIVIDER_COLOR)
        self.btn_default_wire_color = self._color_button(
            wire_color, "原理图新导线默认颜色", default_color=DEFAULT_SCHEMATIC_WIRE_COLOR)
        dform.addRow(i18n.tr("柜内外分界线颜色"), self.btn_divider_color)
        dform.addRow(i18n.tr("原理图新导线默认颜色"), self.btn_default_wire_color)
        la.addWidget(box_draw)
        la.addStretch(1)

        # 界面语言 + 全局字体大小（确定后立即生效）
        box_ui = QGroupBox("界面")
        uform = QFormLayout(box_ui)
        self.cb_lang = QComboBox()
        self.cb_lang.addItem("中文", "zh")
        self.cb_lang.addItem("English", "en")
        idx_lang = self.cb_lang.findData(str(language or "zh"))
        self.cb_lang.setCurrentIndex(idx_lang if idx_lang >= 0 else 0)
        uform.addRow("界面语言:", self.cb_lang)
        self.sp_font_size = QSpinBox()
        self.sp_font_size.setRange(8, 24)
        self.sp_font_size.setSuffix(" pt")
        self.sp_font_size.setValue(max(8, min(24, int(font_size or 10))))
        self.sp_font_size.setToolTip("整个程序界面使用的默认字号（重启后仍保持）")
        uform.addRow("全局字体大小:", self.sp_font_size)
        tip_ui = QLabel("切换语言后立即生效；元件名称、设备名称等手动输入内容保持原文。")
        tip_ui.setWordWrap(True)
        tip_ui.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        lui.addWidget(box_ui)
        lui.addWidget(tip_ui)
        category_box = QGroupBox(i18n.tr("设备库类型名称"))
        category_layout = QVBoxLayout(category_box)
        category_help = QLabel(i18n.tr(
            "现有自动翻译已填入表格，可按语言修改。缺少译名时显示已有名称。"))
        category_help.setWordWrap(True)
        category_layout.addWidget(category_help)
        self.category_language_table = category_presentation.CategoryLanguageTable(db, category_box)
        category_layout.addWidget(self.category_language_table, 1)
        lui.addWidget(category_box, 1)

        # 元件列表：点位图标左侧距离 + 层级缩进，均可调（像素）
        box_parts = QGroupBox("元件列表")
        pform = QFormLayout(box_parts)
        self.sp_icon_margin = QSpinBox()
        self.sp_icon_margin.setRange(0, 60)
        self.sp_icon_margin.setSuffix(" px")
        self.sp_icon_margin.setToolTip("点位图标在所属树层级内的附加缩进")
        self.sp_icon_margin.setValue(int(icon_margin))
        pform.addRow("点位图标左侧距离:", self.sp_icon_margin)
        self.sp_tree_indent = QSpinBox()
        self.sp_tree_indent.setRange(0, 60)
        self.sp_tree_indent.setSuffix(" px")
        self.sp_tree_indent.setToolTip(i18n.tr("图纸导航与元件列表共用的层级缩进"))
        self.sp_tree_indent.setValue(int(tree_indent))
        pform.addRow(i18n.tr("导航与元件列表缩进"), self.sp_tree_indent)
        lp.addWidget(box_parts)
        lp.addStretch(1)

        # 窗口：工具栏 / 侧边面板位置一键恢复初始布局
        box_win = QGroupBox("窗口")
        wv = QVBoxLayout(box_win)
        self.chk_reset_layout = QCheckBox("恢复工具栏与面板的初始位置")
        self.chk_reset_layout.setToolTip(
            "勾选后点击“确定”：工具栏回到顶部、设备库面板回到右侧、左右面板宽度恢复默认")
        wv.addWidget(self.chk_reset_layout)
        tip = QLabel("工具栏可直接拖动移动位置；勾选此项可在确定时一次性复位。")
        tip.setWordWrap(True)
        tip.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        wv.addWidget(tip)
        self.chk_work_timer = QCheckBox(i18n.tr("启用工作计时"))
        self.chk_work_timer.setChecked(QSettings().value(work_timer.ENABLED_KEY, True, type=bool))
        wv.addWidget(self.chk_work_timer)
        lw.addWidget(box_win)

        # 三维预览：旋转方向（原开孔布局图内的设置，迁移到此，对全局三维生效）
        box_3d = QGroupBox("三维预览")
        v3 = QVBoxLayout(box_3d)
        self.chk_inv_x = QCheckBox("旋转水平方向相反（左键拖动）")
        self.chk_inv_y = QCheckBox("旋转竖直方向相反（左键拖动）")
        self.chk_pan_x = QCheckBox("中键拖动水平方向相反")
        self.chk_pan_y = QCheckBox("中键拖动竖直方向相反")
        from .cabinet_3d import migrate_view_gesture_settings
        _s3 = migrate_view_gesture_settings()
        for checkbox, key in ((self.chk_inv_x, "invert_rotate_x"),
                              (self.chk_inv_y, "invert_rotate_y"),
                              (self.chk_pan_x, "invert_pan_x"),
                              (self.chk_pan_y, "invert_pan_y")):
            checkbox.setChecked(_s3.value(key, False, type=bool))
            v3.addWidget(checkbox)
        tip3 = QLabel("旋转与平移的水平、竖直方向分别设置；中键和右键共用平移设置。"
                      "对柜内布局、开孔图、零部件布局图和 STP 导入预览生效。")
        tip3.setWordWrap(True)
        tip3.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        v3.addWidget(tip3)
        lw.addWidget(box_3d)
        lw.addStretch(1)

        # 全部页面背景统一在设置中管理：起始页 / 原理图 / 线束图 / 开孔图 / 布局图
        bg_box = QGroupBox("页面背景")
        bg_lay = QVBoxLayout(bg_box)
        self.background_tabs = QTabWidget()
        self._bg_editors = {}
        for mode, label in canvas_background.MODES.items():
            editor = canvas_background.BackgroundEditor(mode)
            self._bg_editors[mode] = editor
            self.background_tabs.addTab(editor, label)
        bg_lay.addWidget(self.background_tabs)
        bg_tip = QLabel(
            "每一页可单独选择背景图，并设置铺满、适应、拉伸、居中或平铺，"
            "以及透明度、模糊和去饱和。背景不会写入导出文件。")
        bg_tip.setWordWrap(True)
        bg_tip.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        bg_lay.addWidget(bg_tip)
        lbg.addWidget(bg_box)
        lbg.addStretch(1)

        # 线号标注：默认位置 + 样式（字体/字号/文字色/斜杠色）+ 拖动限距
        box_annot_pos = QGroupBox("线号标注（位置与样式）")
        apos = QFormLayout(box_annot_pos)
        self.cb_annot_vert = QComboBox()
        self.cb_annot_vert.addItem("线的左侧", "left")
        self.cb_annot_vert.addItem("线的右侧", "right")
        self.cb_annot_vert.setCurrentIndex(
            0 if QSettings().value(ANNOT_VERT_SIDE_KEY, "right") == "left" else 1)
        self.cb_annot_horiz = QComboBox()
        self.cb_annot_horiz.addItem("线的上方", "above")
        self.cb_annot_horiz.addItem("线的下方", "below")
        self.cb_annot_horiz.setCurrentIndex(
            1 if QSettings().value(ANNOT_HORIZ_SIDE_KEY, "above") == "below" else 0)
        apos.addRow("竖线标注:", self.cb_annot_vert)
        apos.addRow("横线标注:", self.cb_annot_horiz)
        # 字体/字号/文字颜色/斜杠颜色
        self.cb_annot_font = QFontComboBox()
        cur_family = str(QSettings().value(ANNOT_FONT_FAMILY_KEY, "") or "")
        if cur_family:
            self.cb_annot_font.setCurrentFont(QFont(cur_family))
        apos.addRow("线标字体:", self.cb_annot_font)
        self.annot_format = TextFormatButtons(QSettings().value(ANNOT_TEXT_FORMAT_KEY, {}), self)
        apos.addRow(i18n.tr("文字格式"), self.annot_format)
        self.sp_annot_font_size = QDoubleSpinBox()
        self.sp_annot_font_size.setRange(4.0, 48.0)
        self.sp_annot_font_size.setSingleStep(0.5)
        self.sp_annot_font_size.setDecimals(1)
        self.sp_annot_font_size.setSuffix(" pt")
        try:
            cur_size = float(QSettings().value(ANNOT_FONT_SIZE_KEY,
                                               ANNOT_FONT_SIZE_DEFAULT))
        except (TypeError, ValueError):
            cur_size = ANNOT_FONT_SIZE_DEFAULT
        self.sp_annot_font_size.setValue(cur_size)
        apos.addRow("线标字号:", self.sp_annot_font_size)
        self.btn_annot_text_color = self._color_button(
            str(QSettings().value(ANNOT_TEXT_COLOR_KEY, theme.WIRE_LABEL_BLUE) or theme.WIRE_LABEL_BLUE),
            "线标文字颜色")
        apos.addRow("文字颜色:", self.btn_annot_text_color)
        self.btn_annot_slash_color = self._color_button(
            str(QSettings().value(ANNOT_SLASH_COLOR_KEY, theme.WIRE_LABEL_BLUE) or theme.WIRE_LABEL_BLUE),
            "线标斜杠颜色")
        apos.addRow("斜杠颜色:", self.btn_annot_slash_color)
        # 文字拖动限距（px）：不写死 160
        self.sp_annot_dist = QSpinBox()
        self.sp_annot_dist.setRange(20, 600)
        self.sp_annot_dist.setSingleStep(10)
        self.sp_annot_dist.setSuffix(" px")
        try:
            cur_dist = int(float(QSettings().value(ANNOT_MAX_DIST_KEY,
                                                   ANNOT_MAX_DIST_DEFAULT)))
        except (TypeError, ValueError):
            cur_dist = int(ANNOT_MAX_DIST_DEFAULT)
        self.sp_annot_dist.setValue(max(20, min(600, cur_dist)))
        self.sp_annot_dist.setToolTip("拖动线标文字时，文字中心到导线上斜杠的最大距离")
        apos.addRow("拖动限距:", self.sp_annot_dist)
        tip_apos = QLabel("新建或重新生成的线标按此方向摆放；"
                          "已手动拖动过的线标保持自己的位置。")
        tip_apos.setWordWrap(True)
        tip_apos.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        apos.addRow(tip_apos)
        for field in (self.cb_annot_vert, self.cb_annot_horiz, self.cb_annot_font,
                      self.annot_format, self.sp_annot_font_size, self.btn_annot_text_color,
                      self.btn_annot_slash_color, self.sp_annot_dist):
            field.setMinimumHeight(field.sizeHint().height())
        box_annot_pos.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        lan.addWidget(box_annot_pos)

        # 线号标注：可选颜色名称（表格每行一个，标注对话框下拉与此同步）
        box_colors = QGroupBox("导线颜色名称（线号标注下拉选项）")
        cv = QVBoxLayout(box_colors)
        self.tbl_wire_colors = QTableWidget(0, 1)
        self.tbl_wire_colors.setHorizontalHeaderLabels(["颜色名称"])
        self.tbl_wire_colors.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.tbl_wire_colors.verticalHeader().setVisible(False)
        self.tbl_wire_colors.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_wire_colors.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_wire_colors.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed)
        for name in load_wire_color_texts():
            self._append_wire_color_row(name)
        color_btns = QHBoxLayout()
        b_add_color = QPushButton("添加颜色")
        b_add_color.clicked.connect(self._add_wire_color_row)
        b_del_color = QPushButton("删除选中")
        b_del_color.clicked.connect(self._del_wire_color_row)
        color_btns.addWidget(b_add_color)
        color_btns.addWidget(b_del_color)
        color_btns.addStretch(1)
        tip_c = QLabel("每行一个颜色名称，双击可编辑；保存后线号标注对话框的颜色下拉立即同步。")
        tip_c.setWordWrap(True)
        tip_c.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        cv.addWidget(self.tbl_wire_colors, 1)
        cv.addLayout(color_btns)
        cv.addWidget(tip_c)
        lan.addWidget(box_colors, 1)

        # 线束图设置
        box_har = QGroupBox("线束图")
        hf = QFormLayout(box_har)
        def _mm(px, min_mm, max_mm):
            """内部按像素保存，界面按 mm 显示（1 mm = 4 px）。"""
            return self._spin_mm(round(harness_config.px_to_mm(px), 1), min_mm, max_mm)

        self.sp_har_title_w = _mm(harness_config.num("title_block_w"), 60, 600)
        self.sp_har_title_h = _mm(harness_config.num("title_block_h"), 40, 250)
        hf.addRow("标题栏宽度:", self.sp_har_title_w)
        hf.addRow("标题栏高度:", self.sp_har_title_h)
        self.sp_har_pair_limit = _mm(harness_config.num("pair_limit"), 10, 10000)
        self.sp_har_pair_limit.setToolTip(i18n.tr("单独拖动时，表格与插头图边缘之间允许的最大空隙"))
        hf.addRow(i18n.tr("表格与插头图最大距离"), self.sp_har_pair_limit)

        # 3：连接点 / 线束标注文字框中心到目标点的最大距离（默认 160px ≈ 40mm）
        self.sp_har_label_dist = _mm(
            harness_config.num("label_max_dist"), 10, 500)
        hf.addRow("标注最大距离:", self.sp_har_label_dist)
        # 29：线长标注可拖动的最大距离（独立设置，默认 240px ≈ 60mm）
        self.sp_har_len_dist = _mm(
            harness_config.num("len_label_max_dist"), 10, 500)
        hf.addRow("线长标注最大距离:", self.sp_har_len_dist)
        # 5：纸面左上角标题条文字颜色（PDF / DXF 导出同色）
        self.btn_har_title_color = self._color_button(
            harness_config.text("title_text_color", "#000000"), "标题栏文字颜色")
        hf.addRow("标题栏文字颜色:", self.btn_har_title_color)

        # 2：三类标注样式（字体 / 字号 / 颜色），即时生效并随工程持久化
        box_annot = QGroupBox("标注样式")
        af = QFormLayout(box_annot)
        self._annot_rows = {}
        self._har_arrow_sizes = {}
        for kind, label in (("bundle", "线束备注箭头大小"), ("conn", "连接点备注箭头大小")):
            spin = QSpinBox()
            spin.setRange(2, 30)
            spin.setSuffix(" px")
            spin.setValue(harness_config.num(f"{kind}_arrow_size"))
            af.addRow(i18n.tr(label), spin)
            self._har_arrow_sizes[kind] = spin
        for kind in harness_config.ANNOTATION_KINDS:
            st = harness_config.annotation_style(kind)
            label = harness_config.ANNOTATION_LABELS[kind]
            font = QFontComboBox()
            font.setCurrentFont(QFont(st["font"]))
            size = QDoubleSpinBox()
            size.setRange(harness_config.ANNOTATION_PT_MIN,
                          harness_config.ANNOTATION_PT_MAX)
            size.setDecimals(1)
            size.setSingleStep(0.5)
            size.setSuffix(" pt")
            size.setValue(float(st["pt"]))
            color = self._color_button(st["color"], label + "颜色")
            af.addRow(label + "字体:", font)
            af.addRow(label + "字号:", size)
            af.addRow(label + "颜色:", color)
            formatting = TextFormatButtons(st, self)
            af.addRow(i18n.tr(label) + " · " + i18n.tr("文字格式"), formatting)
            self._annot_rows[kind] = (font, size, color, formatting)

        # 6：工具栏功能 + 导出全部可录制快捷键（冲突时提示）
        box_har_key = QGroupBox("线束图功能快捷键")
        hk = QFormLayout(box_har_key)
        self._har_shortcut_edits = {}
        for action, label, _default in harness_config.HARNESS_ACTIONS:
            edit = QKeySequenceEdit(
                QKeySequence(harness_config.harness_shortcut(action)))
            edit.setToolTip("选中输入框后按下组合键；留空表示不绑定")
            self._har_shortcut_edits[action] = edit
            hk.addRow(label + ":", self._shortcut_row(
                edit, lambda e=edit: self._clear_har_shortcut(e)))
        self.key_har_draw = self._har_shortcut_edits["draw"]
        self.lb_har_shortcut_warn = QLabel("")
        self.lb_har_shortcut_warn.setWordWrap(True)
        theme.set_text_tone(self.lb_har_shortcut_warn, "error")
        self.lb_har_shortcut_warn.setStyleSheet("font-size:11px;")
        hk.addRow("", self.lb_har_shortcut_warn)

        tip_h = QLabel("表格列数、表格宽高、列宽比例、字号请在画布内右键“表格样式…”调整；"
                       "旧配置仍会读取并沿用。")
        tip_h.setWordWrap(True)
        tip_h.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")

        # 图框内容改为在线束图内双击图纸名称设置（按图纸独立，含图号）

        hv = QVBoxLayout()
        hv.addWidget(box_har)
        hv.addWidget(box_annot)
        hv.addWidget(box_har_key)
        # 2：提示文字移到整页最底部
        hv.addWidget(tip_h)
        hv.addStretch(1)
        lhar.addLayout(hv, 1)

        box_key = QGroupBox("快捷键（选中输入框后按下组合键）")
        form = QFormLayout(box_key)
        self._edits = {}
        self._last_shortcut = {}
        headers = {next(iter(group)): title for title, group in TOOL_SHORTCUT_GROUPS.items()}
        for key, label in self.ITEMS:
            if key in headers:
                heading = QLabel(i18n.tr(headers[key]))
                heading.setStyleSheet("font-weight:bold; padding-top:10px;")
                form.addRow(heading)
            edit = QKeySequenceEdit(QKeySequence(shortcuts.get(key, "")))
            self._edits[key] = edit
            self._last_shortcut[key] = edit.keySequence().toString()
            edit.keySequenceChanged.connect(
                lambda seq, k=key: self._on_shortcut_changed(k, seq))
            form.addRow(label, self._shortcut_row(edit))
        self.lb_shortcut_warn = QLabel("")
        self.lb_shortcut_warn.setWordWrap(True)
        theme.set_text_tone(self.lb_shortcut_warn, "error")
        self.lb_shortcut_warn.setStyleSheet("font-size:11px;")
        lk.addWidget(box_key, 1)
        # 冲突提示始终可见，即使用户正在编辑长列表顶部。
        shortcut_page.layout().addWidget(self.lb_shortcut_warn)

        # 共享设备库：服务器地址 + 记住密码/自动登录
        box_share = QGroupBox("共享设备库服务器")
        sform = QFormLayout(box_share)
        self.ed_share_url = QLineEdit(normalize_url(share_url) or DEFAULT_SHARE_URL)
        self.ed_share_url.setPlaceholderText(DEFAULT_SHARE_URL)
        self.ed_share_url.setToolTip("客户端内「设备库 → 共享设备库（在线）…」使用该地址")
        sform.addRow("服务器地址:", self.ed_share_url)
        self.chk_share_auto = QCheckBox("登录后记住密码并自动登录")
        self.chk_share_auto.setChecked(bool(share_auto_login))
        sform.addRow("", self.chk_share_auto)
        lsh.addWidget(box_share)
        tip_s = QLabel("密码使用 Windows DPAPI 加密后保存在本机（仅当前 Windows 账户可解密），"
                       "退出登录时自动清除；非 Windows 系统不会保存密码。\n"
                       "该地址与旧版「共享服务器地址设置…」共用同一配置，已有地址会直接沿用。")
        tip_s.setWordWrap(True)
        tip_s.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        lsh.addWidget(tip_s)
        lsh.addStretch(1)

        # 图库：本地图库目录（默认自动识别安装目录下的 图库）
        box_gal = QGroupBox("图库目录")
        gform = QFormLayout(box_gal)
        self.ed_gallery_dir = QLineEdit(str(gallery_dir or ""))
        self.ed_gallery_dir.setPlaceholderText(default_gallery_root())
        self.ed_gallery_dir.setToolTip(
            "留空 = 自动使用程序目录下的「图库」文件夹；可手动填写或浏览选择其他文件夹")
        row_gal = QWidget()
        hb_gal = QHBoxLayout(row_gal)
        hb_gal.setContentsMargins(0, 0, 0, 0)
        b_gal_pick = QPushButton("浏览…")
        b_gal_pick.clicked.connect(self._pick_gallery_dir)
        b_gal_default = QPushButton("恢复默认")
        b_gal_default.setToolTip("恢复为程序目录下的「图库」文件夹")
        b_gal_default.clicked.connect(self._reset_gallery_dir)
        hb_gal.addWidget(self.ed_gallery_dir, 1)
        hb_gal.addWidget(b_gal_pick)
        hb_gal.addWidget(b_gal_default)
        gform.addRow("图库文件夹:", row_gal)
        self.lbl_gallery_effective = QLabel("")
        self.lbl_gallery_effective.setWordWrap(True)
        self.lbl_gallery_effective.setStyleSheet(
            "background:transparent;color:palette(mid);font-size:11px;")
        gform.addRow("当前生效路径:", self.lbl_gallery_effective)
        tip_gal = QLabel("图库是真实文件夹，内部按「图片 / DXF / STP / 其他」分类；"
                         "软件导入的图会原样复制进去，也可以直接用资源管理器把文件放进去。"
                         "修改目录后点击“确定”会立即重新扫描并生效。")
        tip_gal.setWordWrap(True)
        tip_gal.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        gform.addRow(tip_gal)
        self.ed_gallery_dir.textChanged.connect(self._update_gallery_effective)
        self._update_gallery_effective()
        lg.addWidget(box_gal)
        lg.addStretch(1)

        # 导入导出：整体打包 / 恢复（程序设置 + 设备库 + 孔模板）
        box_exp = QGroupBox("整体导出")
        ev = QVBoxLayout(box_exp)
        lbl_exp = QLabel("把当前全部程序设置、所有设备库（通用库 + 项目库）、"
                         "所有孔模板（导入孔 + 自定义孔）打包成一个配置包，"
                         "换电脑时一次性搬过去。")
        lbl_exp.setWordWrap(True)
        ev.addWidget(lbl_exp)
        row_exp = QHBoxLayout()
        self.btn_export_all = QPushButton("导出全部配置…")
        self.btn_export_all.clicked.connect(self._export_all_config)
        row_exp.addWidget(self.btn_export_all)
        row_exp.addStretch(1)
        ev.addLayout(row_exp)
        lie.addWidget(box_exp)

        box_imp = QGroupBox("整体导入")
        iv = QVBoxLayout(box_imp)
        lbl_imp = QLabel("从另一台电脑导出的配置包恢复；导入前会校验包格式与版本，"
                         "设备库 / 孔模板同名时可选择覆盖、跳过或另存副本。")
        lbl_imp.setWordWrap(True)
        iv.addWidget(lbl_imp)
        row_imp = QHBoxLayout()
        self.btn_import_all = QPushButton("导入配置包…")
        self.btn_import_all.clicked.connect(self._import_all_config)
        row_imp.addWidget(self.btn_import_all)
        row_imp.addStretch(1)
        iv.addLayout(row_imp)
        lie.addWidget(box_imp)

        self.lbl_io_status = QLabel("")
        self.lbl_io_status.setWordWrap(True)
        lie.addWidget(self.lbl_io_status)

        tip_io = QLabel(
            "说明：导入孔模板与自定义孔模板只随本配置包在本机迁移；"
            "线上共享设备库上传仍然只上传设备库内容，孔位相关数据不会上传。")
        tip_io.setWordWrap(True)
        tip_io.setStyleSheet("background:transparent;color:palette(mid);font-size:11px;")
        lie.addWidget(tip_io)
        lie.addStretch(1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        right.addWidget(btns)
        # A1：所有数值输入忽略滚轮，滚轮只滚页面；键盘输入不受影响
        self._install_wheel_guard()

    def _install_wheel_guard(self):
        for sp in self.findChildren(QSpinBox) + self.findChildren(QDoubleSpinBox):
            sp.installEventFilter(self)
        # A1：本页所有下拉框（含三个标注字体 QFontComboBox）同样忽略折叠态滚轮
        for cb in self.findChildren(QComboBox):
            cb.installEventFilter(self)

    def eventFilter(self, obj, ev):
        """数值框 / 下拉框上的滚轮：不改值，转交给所在滚动区滚动页面。

        下拉框只在折叠状态拦截；展开后的弹出列表是独立窗口，滚轮仍按 Qt 原生行为
        翻选项（可接受），键盘方向键始终可改值。
        """
        if (ev.type() == QEvent.Type.Wheel
                and isinstance(obj, (QSpinBox, QDoubleSpinBox, QComboBox))):
            area = obj.parentWidget()
            while area is not None and not isinstance(area, QScrollArea):
                area = area.parentWidget()
            if area is not None:
                bar = area.verticalScrollBar()
                dy = ev.angleDelta().y() or ev.angleDelta().x()
                if dy:
                    step = bar.singleStep() or 20
                    n = max(1, abs(dy) // 120)
                    bar.setValue(bar.value() - step * n if dy > 0
                                 else bar.value() + step * n)
            ev.accept()
            return True
        return super().eventFilter(obj, ev)

    def _shortcut_row(self, edit, clear=None):
        """快捷键输入框 + 「清除」按钮；清除后该项变为未设置（空绑定）。"""
        row = QWidget()
        hb = QHBoxLayout(row)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(4)
        hb.addWidget(edit, 1)
        btn = QPushButton("清除")
        btn.setFixedWidth(56)
        btn.setToolTip("清除该快捷键（变为未设置，可重新录制）")
        if clear is None:
            btn.clicked.connect(
                lambda _=False: edit.setKeySequence(QKeySequence("")))
        else:
            btn.clicked.connect(lambda _=False, f=clear: f())
        btn.setEnabled(not edit.keySequence().isEmpty())
        edit.keySequenceChanged.connect(
            lambda seq, b=btn: b.setEnabled(not seq.isEmpty()))
        hb.addWidget(btn)
        return row

    def _clear_har_shortcut(self, edit):
        edit.setKeySequence(QKeySequence(""))
        self.lb_har_shortcut_warn.setText("")

    def result_theme(self):
        for key, rb in getattr(self, "_theme_radios", {}).items():
            if rb.isChecked():
                return key
        return self._theme_key

    def result_share_url(self):
        """共享设备库服务器地址（空则回退默认地址）。"""
        return normalize_url(self.ed_share_url.text()) or DEFAULT_SHARE_URL

    def result_share_auto_login(self):
        return bool(self.chk_share_auto.isChecked())

    def result_language(self):
        """界面语言：zh / en。"""
        return str(self.cb_lang.currentData() or "zh")

    def result_shortcuts(self):
        return {k: self._edits[k].keySequence().toString() for k in self._edits}

    def _on_shortcut_changed(self, key, seq):
        """录制快捷键时检测冲突：重复键直接回退到上一次有效值并提示。"""
        text = seq.toString()
        labels = dict(self.ITEMS)
        if not text:
            self._last_shortcut[key] = ""
            self.lb_shortcut_warn.setText("")
            return
        conflict = None
        for other, label in self.ITEMS:
            if other != key and self._edits[other].keySequence().toString() == text:
                conflict = label
                break
        if conflict is None and text == "Ctrl+Shift+Z" and key != "redo":
            conflict = labels["redo"]
        if conflict is None and seq[0] == QKeySequence("Ctrl+C")[0]:
            conflict = "复制线束和图形"
        if conflict is None and seq[0] == QKeySequence("Ctrl+X")[0]:
            conflict = "剪切零部件"
        if conflict is None:
            for binding, name in (("Esc", "取消操作"), ("Ctrl+V", "粘贴"), ("Ctrl+N", "新建工程"),
                                  ("Ctrl+O", "打开工程"), ("Ctrl+S", "保存"), ("Ctrl+Shift+S", "另存为")):
                if seq[0] == QKeySequence(binding)[0]:
                    conflict = name
                    break
        if conflict is not None:
            self.lb_shortcut_warn.setText(i18n.trf(
                "快捷键 {shortcut} 已被「{label}」占用，请重新录制",
                shortcut=text, label=i18n.tr(conflict)))
            edit = self._edits[key]
            edit.blockSignals(True)
            edit.setKeySequence(QKeySequence(self._last_shortcut.get(key, "")))
            edit.blockSignals(False)
            return
        self._last_shortcut[key] = text
        self.lb_shortcut_warn.setText("")

    def result_find_dim(self):
        """查找时非命中线束降低的透明度百分比（0-100）。"""
        return int(self.sp_find_dim.value())

    def result_pin_color(self):
        return color_to_str(QColor(getattr(self.btn_pin_color, "_color", "#000000")))

    def result_pin_connected(self):
        return color_to_str(QColor(getattr(self.btn_pin_conn, "_color", "#000000")))

    def result_drawing_colors(self):
        return self.btn_divider_color._color, self.btn_default_wire_color._color

    def result_icon_margin(self):
        """元件列表点位图标与左边缘的距离（像素）。"""
        return int(self.sp_icon_margin.value())

    def result_tree_indent(self):
        """元件列表层级缩进（像素）。"""
        return int(self.sp_tree_indent.value())

    def result_font_size(self):
        """全局字体大小（pt）。"""
        return int(self.sp_font_size.value())

    def result_welcome_bg(self):
        """兼容旧调用：返回统一背景设置里的起始页图片路径。"""
        editor = getattr(self, "_bg_editors", {}).get("cover")
        return str(editor.result_config().get("path") or "") if editor else self._welcome_bg

    def result_backgrounds(self):
        """五个页面的背景配置：cover / schematic / harness / hole / layout。"""
        return {mode: editor.result_config()
                for mode, editor in getattr(self, "_bg_editors", {}).items()}

    def result_reset_layout(self):
        """是否需要恢复窗口初始布局（工具栏与面板位置复位）。"""
        return bool(self.chk_reset_layout.isChecked())

    def _welcome_bg_name(self):
        if self._welcome_bg and os.path.exists(self._welcome_bg):
            return os.path.basename(self._welcome_bg)
        return "（默认背景）"

    @staticmethod
    def _spin(value, minv, maxv, suffix=""):
        """创建整数调节控件（线束图默认参数用，步进固定为 1）。"""
        return _ArrowSpin(int(value), int(minv), int(maxv), suffix)

    @staticmethod
    def _spin_mm(value, minv, maxv):
        """毫米调节控件：显示 1 位小数，步进 0.1 mm。"""
        return _ArrowSpin(float(value), float(minv), float(maxv), " mm", decimals=1)

    def _append_wire_color_row(self, text=""):
        """在颜色表格末尾追加一行（文本可为空，随后可直接编辑）。"""
        row = self.tbl_wire_colors.rowCount()
        self.tbl_wire_colors.insertRow(row)
        self.tbl_wire_colors.setItem(row, 0, QTableWidgetItem(str(text or "")))

    def _add_wire_color_row(self):
        """添加一个可编辑的空颜色行并进入编辑状态。"""
        self._append_wire_color_row("")
        row = self.tbl_wire_colors.rowCount() - 1
        item = self.tbl_wire_colors.item(row, 0)
        self.tbl_wire_colors.setCurrentCell(row, 0)
        if item is not None:
            self.tbl_wire_colors.editItem(item)

    def _del_wire_color_row(self):
        """删除当前选中的颜色行。"""
        row = self.tbl_wire_colors.currentRow()
        if row >= 0:
            self.tbl_wire_colors.removeRow(row)

    def result_wire_colors(self):
        """线号标注可选颜色名称（读取表格第 0 列，过滤空值）。"""
        out = []
        for row in range(self.tbl_wire_colors.rowCount()):
            item = self.tbl_wire_colors.item(row, 0)
            text = item.text().strip() if item is not None else ""
            if text:
                out.append(text)
        return out

    def result_annot_side(self):
        """线标默认位置：竖线 left/right，横线 above/below。"""
        return (str(self.cb_annot_vert.currentData() or "right"),
                str(self.cb_annot_horiz.currentData() or "above"))

    def result_annot_style(self):
        """线标样式：字体族/字号/文字色/斜杠色，以及文字拖动限距（px）。"""
        return {
            "font_family": self.cb_annot_font.currentFont().family(),
            "formatting": self.annot_format.values(),
            "font_size": float(self.sp_annot_font_size.value()),
            "text_color": getattr(self.btn_annot_text_color, "_color", theme.WIRE_LABEL_BLUE),
            "slash_color": getattr(self.btn_annot_slash_color, "_color", theme.WIRE_LABEL_BLUE),
            "max_dist": int(self.sp_annot_dist.value()),
        }

    def result_harness(self):
        """线束图通用标题栏尺寸和标注几何参数。"""
        return {
            "title_block_w": harness_config.mm_to_px(self.sp_har_title_w.value()),
            "title_block_h": harness_config.mm_to_px(self.sp_har_title_h.value()),
            "pair_limit": harness_config.mm_to_px(self.sp_har_pair_limit.value()),
            "label_max_dist": harness_config.mm_to_px(
                self.sp_har_label_dist.value()),
            "len_label_max_dist": harness_config.mm_to_px(
                self.sp_har_len_dist.value()),
            **{f"{kind}_arrow_size": spin.value()
               for kind, spin in self._har_arrow_sizes.items()},
        }

    def result_title_color(self):
        """纸面左上角标题条文字颜色（PDF / DXF 导出同色）。"""
        return getattr(self.btn_har_title_color, "_color", "#000000")

    def result_harness_draw_shortcut(self):
        """电缆绘制快捷键；空串表示用户已清除（不回退默认值）。"""
        return self.key_har_draw.keySequence().toString()

    def result_harness_shortcuts(self):
        """6：所有线束功能 + 导出的可录制快捷键。"""
        return {action: ed.keySequence().toString()
                for action, ed in self._har_shortcut_edits.items()}

    def result_annotation_styles(self):
        """2：三类标注样式（字体 / 字号 / 颜色）。"""
        out = {}
        for kind, (font, size, color, formatting) in self._annot_rows.items():
            out[kind] = {
                "font": font.currentFont().family(),
                "pt": float(size.value()),
                "color": getattr(color, "_color", "#000000"),
                **formatting.values(),
            }
        return out

    def _validate_harness_shortcuts(self):
        """6：同一线束窗口内快捷键不能重复；冲突时提示并阻止保存。"""
        seen = {}
        for action, label, _default in harness_config.HARNESS_ACTIONS:
            seq = self._har_shortcut_edits[action].keySequence().toString()
            if not seq:
                continue
            key = QKeySequence(seq).toString()
            if key in seen:
                first = seen[key]
                msg = i18n.trf("快捷键 {key} 被“{a}”和“{b}”同时占用，请改掉一个。",
                               key=key, a=first, b=label)
                self.lb_har_shortcut_warn.setText(msg)
                return False
            seen[key] = label
        self.lb_har_shortcut_warn.setText("")
        return True

    def accept(self):
        if not self._validate_harness_shortcuts():
            return
        gdir = self.ed_gallery_dir.text().strip()
        if gdir:
            path = os.path.abspath(os.path.expanduser(gdir))
            try:
                os.makedirs(path, exist_ok=True)
                probe = os.path.join(path, ".oc_gallery_write_test")
                with open(probe, "wb"):
                    pass
                os.remove(probe)
            except OSError as exc:
                QMessageBox.warning(
                    self, "图库目录",
                    "无法使用该图库文件夹：\n%s\n\n%s" % (path, exc))
                return
        _s3 = QSettings("laojuzhitu", "hole_panel")
        _s3.setValue("invert_rotate_x", self.chk_inv_x.isChecked())
        _s3.setValue("invert_rotate_y", self.chk_inv_y.isChecked())
        _s3.setValue("invert_pan_x", self.chk_pan_x.isChecked())
        _s3.setValue("invert_pan_y", self.chk_pan_y.isChecked())
        _s3.remove("invert_all")
        super().accept()

    def _pick_gallery_dir(self):
        path = QFileDialog.getExistingDirectory(
            self, i18n.tr("选择图库文件夹"), self._gallery_dir_preview())
        if path:
            self.ed_gallery_dir.setText(path)

    def _reset_gallery_dir(self):
        self.ed_gallery_dir.clear()

    def _gallery_dir_preview(self):
        text = self.ed_gallery_dir.text().strip()
        if text:
            return os.path.abspath(os.path.expanduser(text))
        return default_gallery_root()

    def _update_gallery_effective(self, *_):
        if not hasattr(self, "lbl_gallery_effective"):
            return
        self.lbl_gallery_effective.setText(self._gallery_dir_preview())

    def result_gallery_dir(self):
        """设置页填写的图库目录；空字符串表示使用默认安装目录。"""
        return self.ed_gallery_dir.text().strip()

    def _pick_welcome_bg(self):
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("选择起始页背景图片"), "",
            i18n.tr("图片文件 (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;所有文件 (*.*)"))
        if path:
            self._welcome_bg = path
            self.lbl_welcome_bg.setText(self._welcome_bg_name())

    def _clear_welcome_bg(self):
        self._welcome_bg = ""
        self.lbl_welcome_bg.setText(self._welcome_bg_name())

    def was_imported(self):
        """本次设置窗口里是否执行过“整体导入”（导入后需按新配置刷新主界面）。"""
        return bool(self._imported)

    def _export_all_config(self):
        """整体导出：程序设置 + 全部设备库 + 全部孔模板 → .ozip。"""
        if self._db is None:
            QMessageBox.warning(self, "整体导出", "当前没有可导出的工程数据库。")
            return
        default = os.path.join(
            os.path.expanduser("~"),
            project_filename(self._db, time.strftime("配置备份_%Y%m%d.ozip")))
        path, _flt = QFileDialog.getSaveFileName(
            self, i18n.tr("整体导出配置"), default,
            i18n.tr("配置备份包 (*.ozip);;所有文件 (*)"))
        if not path:
            return
        if not path.lower().endswith(".ozip"):
            path += ".ozip"
        from .config_backup import export_backup
        try:
            check_export_target(path, replace=True)
            with ExportProgress(self, "整体导出") as progress:
                manifest = export_backup(self._db, path, report=progress.stage, run_bg=progress.write)
        except Exception as exc:
            QMessageBox.warning(self, "整体导出", export_error_message(exc, path))
            return
        msg = ("已导出配置包：\n%s\n\n程序设置 %d 项 · 设备 %d 个（通用 %d / 项目 %d）"
               " · 孔模板 %d 个" % (
                   path, manifest["settings_count"], manifest["device_count"],
                   manifest["global_device_count"],
                   manifest["project_device_count"],
                   manifest["hole_template_count"]))
        self.lbl_io_status.setText(msg)
        QMessageBox.information(self, "整体导出", msg)

    def _import_all_config(self):
        """整体导入：校验包格式 / 版本，按覆盖 / 跳过 / 另存副本处理冲突。"""
        if self._db is None:
            QMessageBox.warning(self, "整体导入", "当前没有可导入的工程数据库。")
            return
        path, _flt = QFileDialog.getOpenFileName(
            self, i18n.tr("整体导入配置"),
            project_import_location(self._db, time.strftime("配置备份_%Y%m%d.ozip")),
            i18n.tr("配置备份包 (*.ozip);;所有文件 (*)"))
        if not path:
            return
        from .config_backup import import_backup, read_backup
        try:
            manifest, _parts = read_backup(path)
        except Exception as exc:
            QMessageBox.warning(self, "整体导入", "无法导入：%s" % exc)
            return
        info = ("备份包创建时间：%s\n"
                "程序设置 %d 项 · 设备 %d 个（通用 %d / 项目 %d）"
                " · 孔模板 %d 个\n\n"
                "遇到同名设备 / 孔模板时如何处理？" % (
                    manifest.get("created_at") or "-",
                    int(manifest.get("settings_count") or 0),
                    int(manifest.get("device_count") or 0),
                    int(manifest.get("global_device_count") or 0),
                    int(manifest.get("project_device_count") or 0),
                    int(manifest.get("hole_template_count") or 0)))
        box = QMessageBox(self)
        box.setWindowTitle("整体导入")
        box.setText(info)
        box.setInformativeText(
            "覆盖：同名项用包内内容替换；跳过：保留本机现有内容，只补充新项；"
            "另存副本：同名设备 / 孔模板自动追加序号后导入。")
        btn_over = box.addButton("覆盖", QMessageBox.ButtonRole.AcceptRole)
        btn_skip = box.addButton("跳过", QMessageBox.ButtonRole.ActionRole)
        btn_copy = box.addButton("另存副本", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_over:
            policy = "overwrite"
        elif clicked is btn_skip:
            policy = "skip"
        elif clicked is btn_copy:
            policy = "rename"
        else:
            return
        try:
            stats = import_backup(self._db, path, conflict=policy)
        except Exception as exc:
            QMessageBox.warning(self, "整体导入", "导入失败：%s" % exc)
            return
        self._imported = True
        dev = stats["devices"]
        hole = stats["holes"]
        msg = ("导入完成：程序设置 %d 项（跳过 %d），"
               "设备新增 %d / 覆盖 %d / 跳过 %d / 失败 %d，"
               "孔模板新增 %d / 覆盖 %d / 跳过 %d / 失败 %d。" % (
                   stats["settings"]["applied"], stats["settings"]["skipped"],
                   dev["added"], dev["replaced"], dev["skipped"], dev["failed"],
                   hole["added"], hole["replaced"], hole["skipped"], hole["failed"]))
        self.lbl_io_status.setText(msg)
        QMessageBox.information(
            self, "整体导入",
            msg + "\n\n设置已立即写入；关闭设置窗口后主界面会按新配置刷新。")

    def apply_ui_theme(self):
        """主题切换时立即重算左侧导航样式，避免滞后一拍。"""
        self._dark_theme = theme.is_dark(theme.current())
        self.nav.setStyleSheet(self._nav_qss())
        theme.repolish(self.nav)
        self.nav.viewport().update()

    def _nav_qss(self):
        """设置页左侧标签：选中项只保留一层整块底色，无边框、无第二层填充。"""
        p = theme.palette(theme.current())
        base, sel, sel_text = p["input"], p["sel_bg"], p["accent"]
        hover, border = p["hover"], p["border"]
        return f"""
        QListWidget#settingsNav {{
            background: {base}; border: 1px solid {border};
            border-radius: 8px; padding: 4px; outline: 0;
        }}
        QListWidget#settingsNav::item {{
            background: transparent; border: none; outline: 0;
            padding: 9px 12px; border-radius: 6px;
        }}
        QListWidget#settingsNav::item:hover {{ background: {hover}; }}
        QListWidget#settingsNav::item:selected {{
            background: {sel}; color: {sel_text}; border: none;
        }}
        """

    def _color_button(self, color, title, *, default_color=None):
        """颜色选择按钮：按钮底色即当前颜色，点击打开取色框。"""
        b = QPushButton()
        b.setFixedSize(100, 26)
        b._title = title
        b.setToolTip(i18n.trf("{title}：点击选择颜色", title=i18n.tr(title)))
        b.clicked.connect(lambda: self._pick_color(b, default_color=default_color))
        self._set_btn_color(b, color)
        return b

    @staticmethod
    def _set_btn_color(btn, color):
        c = QColor(color)
        if not c.isValid():
            c = QColor("#000000")
        # 色块只显示颜色，不写颜色编号（带透明度时用 rgba 才能正确显示）
        btn._color = color_to_str(c)
        btn.setText("")
        btn.setStyleSheet(
            f"QPushButton{{background:{css_background(c)};"
            f"border:1px solid #888888;border-radius:3px;}}")

    def _pick_color(self, btn, *, default_color=None):
        cur = QColor(getattr(btn, "_color", "#000000"))
        title = i18n.trf("选择{title}", title=i18n.tr(getattr(btn, "_title", "颜色")))
        if default_color is None:
            c = pick_color_alpha(self, color_to_str(cur), title)
        else:
            c = QColor(pick_color_grid(self, color_to_str(cur), title,
                                       default_color=default_color) or "")
        if c.isValid():
            self._set_btn_color(btn, c)


class PinSubsetDialog(QDialog):
    """多页面跨页布局：让用户选本实例在当前图纸上显示哪些引脚。"""

    def __init__(self, part, device, scene, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.trf("选择本页显示的引脚 —— {name}",
                                    name=part.get('name')))
        self.resize(480, 500)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(
            "该零部件引脚较多，本页只需要一部分。\n"
            "勾选需要在当前图纸上显示并可连线的引脚；未勾选的在本页隐藏，可在其他图纸上单独放置。"))
        self.listw = QListWidget()
        # 让 device_item 实例化一次拿到全部引脚（不用放进 scene）
        from .canvas import DeviceItem
        it = DeviceItem(part, device, {"uid": "dummy", "x": 0, "y": 0, "tag": "X"}, scene_ref=scene)
        for pid, label in it.pin_subset_options():
            li = QListWidgetItem(f"pin {pid}  —  {label}")
            li.setData(Qt.ItemDataRole.UserRole, pid)
            li.setFlags(li.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            li.setCheckState(Qt.CheckState.Checked)
            self.listw.addItem(li)
        v.addWidget(self.listw, 1)
        row = QHBoxLayout()
        b_all = QPushButton("全选")
        b_all.clicked.connect(lambda: self._all(Qt.CheckState.Checked))
        b_none = QPushButton("取消全部")
        b_none.clicked.connect(lambda: self._all(Qt.CheckState.Unchecked))
        b_inv = QPushButton("反选")
        b_inv.clicked.connect(self._invert)
        row.addWidget(b_all); row.addWidget(b_none); row.addWidget(b_inv); row.addStretch(1)
        v.addLayout(row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)

    def _all(self, state):
        for i in range(self.listw.count()):
            self.listw.item(i).setCheckState(state)

    def _invert(self):
        for i in range(self.listw.count()):
            it = self.listw.item(i)
            it.setCheckState(Qt.CheckState.Checked
                             if it.checkState() == Qt.CheckState.Unchecked
                             else Qt.CheckState.Unchecked)

    def result_pins(self):
        """返回勾选 pin_id 列表；若全选返回 None（表示不限制）。"""
        all_ids = [self.listw.item(i).data(Qt.ItemDataRole.UserRole)
                   for i in range(self.listw.count())]
        selected = [pid for pid in all_ids
                    for i in range(self.listw.count())
                    if self.listw.item(i).data(Qt.ItemDataRole.UserRole) == pid
                    and self.listw.item(i).checkState() == Qt.CheckState.Checked]
        if len(selected) == len(all_ids):
            return None          # 全选 = 不限制（省存储）
        return selected


class WireSplitDesignationDialog(QDialog):
    """中断点断开后：为断开出的每一段分别设置线号（可留空表示暂不标）。

    非模态、靠主窗口右侧弹出，不遮住画布上的断点位置；
    原线号默认留在第一段，其余段默认空白，避免各段继续共用同一线号。
    """

    def __init__(self, segments, original="", parent=None, *, inline=False):
        super().__init__(parent)
        self.setProperty("wireParameterFields", True)
        self.segments = list(segments or [])
        self.original = str(original or "").strip()
        self.inline = inline
        self.setWindowTitle("接入元件：填写另一侧线号" if inline else "中断点：重新设置线号")
        self.setModal(False)
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.setMinimumWidth(320)
        form = QFormLayout(self)
        tip = QLabel("导线已断开。被断口隔开的段各自设置线号（可留空表示暂不标）；"
                     "仍然相接的段属于同一根线，会一起改成同一个线号。")
        if inline:
            tip.setTextFormat(Qt.TextFormat.PlainText)
            tip.setText(f"原标注侧已保留线号 {self.original}。请填写另一侧的新线号，取消则暂不编号。")
        tip.setWordWrap(True)
        form.addRow(tip)
        self.edits = []
        self._edited = set()          # 用户手动改过的行（改号时以它为准）
        self._hover_targets = {}
        for i, seg in enumerate(self.segments):
            ed = QLineEdit(str(seg.wire.get("wire_designation") or ""))
            ed.setPlaceholderText("可留空")
            ed.textEdited.connect(lambda _t, idx=i: self._edited.add(idx))
            btn = QPushButton("高亮")
            btn.setToolTip("在画布上选中并居中该段导线")
            btn.clicked.connect(lambda _=False, idx=i: self._highlight(idx))
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(ed, 1)
            h.addWidget(btn)
            info = self._segment_info(seg)
            label = QLabel("新线号" if inline else f"第 {i + 1} 段")
            if info:
                label.setToolTip(info)
                ed.setToolTip(info)
                row.setToolTip(info)
            # 悬停该行任意控件 → 画布选中对应导线，便于分辨“第 N 段”是哪一根
            for w in (row, ed, btn, label):
                self._hover_targets[w] = i
                w.installEventFilter(self)
            form.addRow(label, row)
            self.edits.append(ed)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._apply)
        btns.rejected.connect(self.reject)
        form.addRow(btns)
        QTimer.singleShot(0, self, lambda: self._highlight(0))

    def _segment_info(self, seg):
        """该段所在页与大致位置（起点→终点），用于区分各段。"""
        try:
            pts = seg.wire.get("points") or []
        except RuntimeError:
            return ""
        page = ""
        parent = self.parent()
        scene = getattr(parent, "scene", None)
        if scene is not None:
            page = str(getattr(scene, "page_name", "") or "")
        if pts and len(pts[0]) >= 2 and len(pts[-1]) >= 2:
            return i18n.trf("{page}  起点({x1}, {y1}) → 终点({x2}, {y2})",
                            page=page or i18n.tr("当前页"),
                            x1=float(pts[0][0]), y1=float(pts[0][1]),
                            x2=float(pts[-1][0]), y2=float(pts[-1][1]))
        return page

    def _highlight(self, idx):
        """在画布上选中/居中第 idx 段。"""
        if idx < 0 or idx >= len(self.segments):
            return
        parent = self.parent()
        fn = getattr(parent, "_highlight_split_segment", None)
        if callable(fn):
            fn(self.segments[idx])

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Enter:
            idx = self._hover_targets.get(obj)
            if idx is not None:
                self._highlight(idx)
        return super().eventFilter(obj, event)

    def _connection_groups(self):
        """把本次各段按“现在是否仍电气连通”分组（断口不算连通）。

        同组 = 同一根线（拐角相接 / 同束端点相接）；断点两侧各自成组，
        保留上一轮“中断后各段分别确认线号”的规则。
        """
        idx_of = {}
        for i, seg in enumerate(self.segments):
            try:
                uid = str(seg.wire.get("uid") or "")
            except RuntimeError:
                continue
            if uid:
                idx_of[uid] = i
        groups, assigned = [], set()
        for i, seg in enumerate(self.segments):
            if i in assigned:
                continue
            members = {i}
            try:
                for w in (seg._connected_wires() or []):
                    j = idx_of.get(str(w.wire.get("uid") or ""))
                    if j is not None:
                        members.add(j)
            except RuntimeError:
                pass
            groups.append(sorted(members))
            assigned |= members
        return groups

    def _bundle_uids(self):
        """本次各段所在整条线（含未列进本次的相连段）的 uid 集合。"""
        out = set()
        for seg in self.segments:
            try:
                items = [seg] + list(seg._connected_wires() or [])
            except RuntimeError:
                continue
            for w in items:
                uid = str(w.wire.get("uid") or "")
                if uid:
                    out.add(uid)
        return out

    def _apply(self):
        texts = [ed.text().strip() for ed in self.edits]
        scene = getattr(self.parent(), "scene", None)
        if self.inline:
            try:
                if scene is None or self.segments[0].scene() is not scene or scene.read_only:
                    self.reject()
                    return
            except RuntimeError:
                self.reject()
                return
            if texts[0] == self.original:
                QMessageBox.warning(self, "线号重复", "该线号已由元件另一侧保留，请填写不同的线号。")
                return
            if not texts[0]:
                self.reject()
                return
        groups = self._connection_groups()
        # 1) 仍相连的段就是同一根线：同组只能有一个线号，用户刚改的那一行说了算。
        #    只被断口隔开的段各自成组，仍按“中断后分别确认线号”处理。
        for group in groups:
            edited = [i for i in group if texts[i] and i in self._edited]
            if len({texts[i] for i in edited}) > 1:
                QMessageBox.warning(
                    self, "线号冲突",
                    "这几段现在仍然相连（属于同一根线），不能填不同线号，"
                    "请只保留一个线号。")
                return
            value = texts[edited[-1]] if edited else \
                next((texts[i] for i in group if texts[i]), "")
            for i in group:
                texts[i] = value
        # 2) 重复校验按连通组：不同线束之间才不允许重号
        seen = {}
        for gi, group in enumerate(groups):
            value = next((texts[i] for i in group if texts[i]), "")
            if not value:
                continue
            if value in seen:
                QMessageBox.warning(
                    self, "线号重复",
                    i18n.trf("线号 {des} 在断开后的多段中重复，请分别填写不同线号。",
                             des=value))
                return
            seen[value] = gi
        # 3) 不得与项目内其它导线重号（排除这几段所在的整条线，含未列出的相连段）
        parent = self.parent()
        checker = getattr(parent, "_all_wire_designations", None)
        if callable(checker):
            used = checker(self._bundle_uids())
            for value in seen:
                if value in used:
                    QMessageBox.warning(
                        self, "线号重复",
                        i18n.trf("线号 {des} 已被其它导线占用，请更换线号。", des=value))
                    return
        before = scene.page_state() if self.inline else None
        if self.inline:
            scene.set_inline_number(self.segments[0], texts[0], before)
        else:
            dialog_uids = {str(seg.wire.get("uid") or "") for seg in self.segments}
            for i, seg in enumerate(self.segments):
                try:
                    des = texts[i]
                    seg.wire["wire_designation"] = des
                    if des and seg.wire.get("annot_width") in (None, ""):
                        seg.wire["annot_width"] = ANNOT_DEFAULT_WIDTH
                    seg.refresh()
                except RuntimeError:
                    continue
                if not des:
                    continue
                # 同一根线上、但没列进本次分段的其它段：一并改号，避免半套状态
                try:
                    mates = list(seg._connected_wires() or [])
                except RuntimeError:
                    mates = []
                for w in mates:
                    uid = str(w.wire.get("uid") or "")
                    if not uid or uid in dialog_uids:
                        continue
                    if w.wire.get("aux_base") or w.wire.get("branch_parent"):
                        continue
                    w.wire["wire_designation"] = des
                    if w.wire.get("annot_width") in (None, ""):
                        w.wire["annot_width"] = ANNOT_DEFAULT_WIDTH
                    w.refresh()
        scene = getattr(parent, "scene", None)
        if scene is not None:
            scene.mark_dirty()
        if self.inline:
            scene.push_page_undo(before, "设置元件另一侧线号")
        save = getattr(parent, "_save_current_page", None)
        if callable(save):
            try:
                save()
            except Exception:
                pass
        mark = getattr(parent, "_mark_wire_nav_dirty", None)
        if callable(mark):
            mark()
        self.accept()


class WirePropertiesDialog(QDialog):
    """导线属性：颜色 / 线宽 / 线型 / 线号。"""

    def __init__(self, wire, parent=None, annotate=False, lock_designation=False,
                 known_prefixes=None, default_number=1,
                 branch_of="", branch_default="", read_only=False):
        super().__init__(parent)
        self.setProperty("wireParameterFields", True)
        self.wire = wire
        self.annotate = bool(annotate)
        self.lock_designation = bool(lock_designation)
        self.read_only = bool(read_only)                # 双击线标：只读查看
        self.branch_of = str(branch_of or "").strip()   # 分支标注：父线号
        self.delete_requested = False
        self.cb_prefix = None        # 标注时的前缀下拉（锁定线号时不用）
        self.ed_suffix = None           # 标注时的序号
        self.lbl_des_preview = None  # 线号预览
        if self.read_only:
            self.setWindowTitle("导线参数（只读）")
        else:
            self.setWindowTitle("线号分支标注" if self.branch_of
                                else ("线号标注" if self.annotate else "导线属性"))
        self.setMinimumWidth(380)
        self.form = QFormLayout(self)
        # 图形显示颜色沿用原色板（BASIC_COLORS），不额外追加颜色
        self.palette_colors = list(BASIC_COLORS)
        self._color_value = ""       # 当前颜色：色板=中文名，自定义=#hex
        self._bundle_value = ""      # 线束颜色（独立字段，空=跟随导线颜色）
        self.cb_prefix = None
        self.ed_suffix = None
        self.lbl_des_preview = None
        self.chk_no_des = None

        self.ed_design = QLineEdit(wire.get("wire_designation", ""))
        self.ed_design.setPlaceholderText("可选，如 W1 / L(+) / M1")
        if self.branch_of and branch_default:
            self.ed_design.setText(str(branch_default))

        if not self.annotate:
            # 图形显示：原理图导线自身的绘制属性（颜色 / 线宽 / 线型）
            graph = QGroupBox("图形显示")
            gform = QFormLayout(graph)
            gform.addRow("颜色", self._build_color_row(
                str(wire.get("color") or "#212121"), annotate=False))
            self.cb_width = QComboBox()
            for w in WIRE_LINE_WIDTHS:
                self.cb_width.addItem(f"{w} px", w)
            cur_wire_w = wire.get("line_width", 1.6)
            existing = [self.cb_width.itemData(i) for i in range(self.cb_width.count())]
            if cur_wire_w not in existing:
                self.cb_width.addItem(f"{cur_wire_w} px", cur_wire_w)
            self.cb_width.setCurrentIndex(self.cb_width.findData(cur_wire_w))
            gform.addRow("线宽 (px)", self.cb_width)
            self.cb_type = _LineTypeCombo()
            for key, label in WIRE_LINE_TYPES:
                self.cb_type.addItem(label, key)
            cur_type = wire.get("line_type", "solid")
            existing_keys = [self.cb_type.itemData(i) for i in range(self.cb_type.count())]
            if cur_type not in existing_keys:
                self.cb_type.addItem(cur_type, cur_type)
            self.cb_type.setCurrentIndex(self.cb_type.findData(cur_type))
            gform.addRow("线型", self.cb_type)
            self.sp_spacing = _LineSpacingInput()
            self.sp_spacing.setValue(line_spacing(wire.get("line_spacing")))
            self.sp_spacing.setEnabled(self.cb_type.currentData() != "solid")
            self.cb_type.set_spacing(self.sp_spacing.value())
            self.cb_type.currentIndexChanged.connect(
                lambda: self.sp_spacing.setEnabled(self.cb_type.currentData() != "solid"))
            self.sp_spacing.valueChanged.connect(self.cb_type.set_spacing)
            gform.addRow(i18n.tr("线型间距"), self.sp_spacing)
            self.form.addRow(graph)

            # 导线参数：线号 / 线径(mm²) / 线束颜色（与绘制属性分开存字段）
            params = QGroupBox("导线参数")
            pform = QFormLayout(params)
            pform.addRow("线号 / 线名", self.ed_design)
            self.cb_diameter = QComboBox()
            self.cb_diameter.setEditable(True)
            for w in ANNOT_WIDTHS:
                self.cb_diameter.addItem(f"{w:g}", w)
            try:
                cur_dia = float(wire.get("annot_width") or ANNOT_DEFAULT_WIDTH)
            except (TypeError, ValueError):
                cur_dia = ANNOT_DEFAULT_WIDTH
            idx = self.cb_diameter.findData(cur_dia)
            if idx < 0:
                self.cb_diameter.addItem(f"{cur_dia:g}", cur_dia)
                idx = self.cb_diameter.count() - 1
            self.cb_diameter.setCurrentIndex(idx)
            pform.addRow("线径 (mm²)", self.cb_diameter)
            pform.addRow("颜色", self._build_material_color_row(wire))
            self.form.addRow(params)
        else:
            # 线号标注：只改标注自身的颜色/线径/线号，不改原理图导线绘制颜色
            box = QGroupBox("线号标注")
            aform = QFormLayout(box)
            # 颜色 = 设置 → 线号标注 里的颜色名称文本列表（纯文字下拉，无图形色板）
            annot_colors = load_wire_color_texts()
            cur_annot_color = str(wire.get("annot_color") or "").strip()
            self.cb_annot_color = QComboBox()
            self.cb_annot_color.addItem("（不填）", "")
            for name in annot_colors:
                self.cb_annot_color.addItem(name, name)
            # 当前值若与列表里的某个颜色同色（如“白色”↔“白”），选中同色项；
            # 列表里没有的颜色不额外追加，避免多出“白色”这类条目。
            idx = -1
            if cur_annot_color:
                idx = self.cb_annot_color.findData(cur_annot_color)
                if idx < 0:
                    cur_hex = wire_color_hex(cur_annot_color)
                    if cur_hex:
                        for i in range(1, self.cb_annot_color.count()):
                            if wire_color_hex(self.cb_annot_color.itemText(i)) == cur_hex:
                                idx = i
                                break
            else:
                # 标注颜色默认白色（列表里有白色/白 时选中它，不额外新增条目）
                for i in range(1, self.cb_annot_color.count()):
                    if wire_color_hex(self.cb_annot_color.itemText(i)) == "#ffffff":
                        idx = i
                        break
            self.cb_annot_color.setCurrentIndex(max(0, idx))
            self.cb_annot_color.setToolTip(
                "颜色名称选项来自「设置 → 线号标注」的颜色列表；选（不填）则线标不显示颜色")
            aform.addRow("颜色", self.cb_annot_color)
            self.cb_annot_width = QComboBox()
            self.cb_annot_width.setEditable(True)
            self.cb_annot_width.addItem("（不填）", "")
            for w in ANNOT_WIDTHS:
                self.cb_annot_width.addItem(f"{w:g}", w)
            saved_width = wire.get("annot_width")
            try:
                cur_annot_w = float(saved_width) if saved_width not in (None, "") else ANNOT_DEFAULT_WIDTH
            except (TypeError, ValueError):
                cur_annot_w = ANNOT_DEFAULT_WIDTH
            idx = self.cb_annot_width.findData(cur_annot_w)
            if idx < 0:
                self.cb_annot_width.addItem(f"{cur_annot_w:g}", cur_annot_w)
                idx = self.cb_annot_width.count() - 1
            self.cb_annot_width.setCurrentIndex(idx)
            aform.addRow("线径 (mm²)", self.cb_annot_width)
            if self.branch_of:
                # 分支标注：父线号只读，分支线号可编辑（默认父线号 / 下一个可用序号）
                aform.addRow("父线号", QLabel(self.branch_of))
                aform.addRow("线号 / 线名", self.ed_design)
                hint = QLabel(i18n.trf(
                    "分支线号独立写入该段导线（父线号：{p}），"
                    "用于线束清单按线号和线径分行。", p=self.branch_of))
                hint.setWordWrap(True)
                aform.addRow(hint)
            elif not self.lock_designation:
                # 手动标注：线号 = 前缀 + 序号，避免手输重复或错号
                des0 = str(wire.get("wire_designation") or "").strip()
                m = re.match(r"^(.+?)(\d+)$", des0)
                prefixes = sorted({str(p).strip() for p in (known_prefixes or [])
                                   if str(p).strip()})
                self.cb_prefix = QComboBox()
                self.cb_prefix.setEditable(True)
                self.cb_prefix.addItems(prefixes)
                saved_prefix = str(wire.get("annot_prefix") or "").strip()
                cur_prefix = saved_prefix or (m.group(1) if m else "W")
                if self.cb_prefix.findText(cur_prefix) < 0:
                    self.cb_prefix.addItem(cur_prefix)
                self.cb_prefix.setCurrentText(cur_prefix)
                suffix = (des0[len(saved_prefix):] if saved_prefix and des0.startswith(saved_prefix)
                          else m.group(2) if m else str(default_number or 1))
                self.ed_suffix = QLineEdit(suffix)
                self.ed_suffix.setMinimumWidth(72)
                self.lbl_des_preview = QLabel()
                row_des = QHBoxLayout()
                row_des.addWidget(self.cb_prefix)
                row_des.addWidget(self.ed_suffix)
                row_des.addWidget(self.lbl_des_preview)
                row_des.addStretch(1)
                self.chk_no_des = QCheckBox("不填写线号")
                self.chk_no_des.setToolTip("勾选后只标注前缀，省略序号")
                self.chk_no_des.toggled.connect(self._on_no_des_toggled)
                self.chk_no_des.setChecked(bool(saved_prefix and (not des0 or saved_prefix == des0)))
                row_des.addWidget(self.chk_no_des)
                aform.addRow("线号 / 线名", row_des)
                self.cb_prefix.currentTextChanged.connect(self._update_des_preview)
                self.ed_suffix.textChanged.connect(self._update_des_preview)
                self._update_des_preview()
            else:
                self.ed_design.setReadOnly(True)
                self.ed_design.setToolTip("同一条线已有线号，整束共用；此处只能修改线径/颜色")
                aform.addRow("线号 / 线名", self.ed_design)
                des = str(wire.get("wire_designation") or "").strip()
                hint = QLabel(i18n.trf(
                    "该线束已有线号：{des}（不可修改线号，可单独修改线径）", des=des))
                hint.setWordWrap(True)
                aform.addRow(hint)
            self.form.addRow(box)

        if self.read_only:
            # 双击线标：框内内容一律不可修改，只保留“关闭”
            for cls in (QLineEdit, QComboBox, QSpinBox, QCheckBox, QToolButton, QPushButton):
                for w in self.findChildren(cls):
                    w.setEnabled(False)
            btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            btns.rejected.connect(self.reject)
        else:
            btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                    | QDialogButtonBox.StandardButton.Cancel)
            btns.accepted.connect(self.accept)
            btns.rejected.connect(self.reject)
        self.form.addRow(btns)

    # ---------- 颜色行：默认色板 + 右侧“自定义颜色”（取色器 + 颜色值） ----------
    def _build_color_row(self, current, annotate=False):
        """单行颜色控件：左侧默认色板，右侧自定义颜色（取色器 + 颜色值）。

        线号标注（annotate=True）时色板写入颜色中文名（线标按名称显示），
        自定义/图形显示写入 #hex；本方法只负责取值，写回字段在 apply_to()。
        """
        self._color_value = str(current or "").strip()
        self._annot_color_row = bool(annotate)
        row = QHBoxLayout()
        grid = QGridLayout()
        grid.setSpacing(4)
        for i, (label, hexv) in enumerate(self.palette_colors):
            b = QToolButton()
            b.setFixedSize(24, 24)
            b.setIconSize(QSize(20, 20))
            b.setIcon(_swatch_icon(_display_color(hexv), 20))
            b.setToolTip(label)
            b.setProperty("color_hex", hexv)
            b.clicked.connect(
                lambda _=False, n=label, h=hexv: self._set_color_value(
                    n if annotate else h, h))
            grid.addWidget(b, i // PALETTE_COLS, i % PALETTE_COLS)
        palette = QWidget()
        palette.setLayout(grid)
        row.addWidget(palette)
        row.addSpacing(10)
        row.addWidget(QLabel("自定义颜色"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_color = QPushButton()
        self.btn_color.setFixedSize(40, 24)
        self.btn_color.setToolTip("自定义颜色（取色器）")
        self.btn_color.clicked.connect(self._pick_color)
        self.color_code = QLineEdit()
        self.color_code.setFixedWidth(92)
        self.color_code.editingFinished.connect(self._on_color_code_edited)
        row.addWidget(self.btn_color)
        row.addWidget(self.color_code)
        row.addStretch(1)
        self._sync_color_text()
        return row

    def _initial_color_hex(self, value):
        """把颜色名/hex 统一解析成 #hex（无法识别返回空串）。"""
        c = QColor(value or "")
        if c.isValid():
            return c.name()
        alias = {"白色": "#ffffff", "黑色": "#000000"}
        hexv = alias.get(str(value or "").strip())
        for name, h in self.palette_colors:
            if str(value or "").strip() == name:
                hexv = h
                break
        c = QColor(hexv or "")
        return c.name() if c.isValid() else ""

    def _sync_color_text(self):
        """把当前颜色值同步到颜色值输入框与色块预览。"""
        if not hasattr(self, "color_code"):
            return
        h = self._initial_color_hex(self._color_value)
        if h:
            self.color_code.setText(h)
        self._sync_preview()

    def _set_color_value(self, value, hexv):
        self._color_value = str(value or "")
        self.color_code.setText(str(hexv or ""))
        self._sync_preview()

    def _on_color_code_edited(self):
        t = self.color_code.text().strip()
        c = QColor(t)
        if c.isValid():
            self._color_value = color_to_str(c)
            self.color_code.setText(c.name())
        self._sync_preview()

    def _pick_color(self):
        cur = self.color_code.text().strip() or "#212121"
        initial = QColor(cur)
        if not initial.isValid():
            initial = QColor("#212121")
        c = pick_color_alpha(self, color_to_str(initial), "选择颜色")
        if c.isValid():
            self._color_value = color_to_str(c)
            self.color_code.setText(c.name())
            self._sync_preview()

    def _sync_preview(self):
        cur = self.color_code.text().strip()
        c = QColor(cur)
        if c.isValid():
            self.btn_color.setStyleSheet(
                f"background-color: {css_background(c)}; border: 1px solid #888;"
            )
            self.btn_color.setText("")
        else:
            self.btn_color.setStyleSheet("")
            self.btn_color.setText("选择")

    # ---------- 导线参数·颜色：纯文字下拉（线材颜色，仅线束图使用） ----------
    def _build_material_color_row(self, wire):
        """导线参数·颜色 = 这根线所用线材的颜色（纯文字下拉，无图形色板）。

        选项取「设置 → 线号标注」的颜色名称列表（含自定义名称）；
        写入 bundle_color（名称）+ bundle_color_hex（可渲染 hex），
        只供线束图表现线材颜色，不影响原理图导线颜色与线号标注。
        """
        names = load_wire_color_texts()
        cur = str(wire.get("bundle_color") or wire.get("annot_color") or "").strip()
        cur_name = ""
        if cur in names:
            cur_name = cur
        else:
            # 旧数据里 bundle_color 可能是 #hex：反查同名颜色
            hexv = wire_color_hex(cur) or str(wire.get("bundle_color_hex") or "").strip()
            c = QColor(hexv)
            if c.isValid():
                for n in names:
                    if (wire_color_hex(n) or "").lower() == c.name().lower():
                        cur_name = n
                        break
                if not cur_name:
                    cur_name = cur or c.name()
            elif cur:
                cur_name = cur
        if not cur_name:
            # 默认线材颜色 = 白色（设置名称列表里可能是“白色”或“白”）
            cur_name = "白" if "白" in names or "白色" not in names else "白色"
        self._bundle_value = cur_name
        self.cb_bundle = QComboBox()
        self.cb_bundle.addItem("")
        for n in names:
            self.cb_bundle.addItem(n)
        if cur_name and self.cb_bundle.findText(cur_name) < 0:
            self.cb_bundle.addItem(cur_name)
        self.cb_bundle.setCurrentText(cur_name)
        self.cb_bundle.setToolTip("线材颜色：只用于线束图，不改变原理图导线与线号标注")
        return self.cb_bundle

    def _mark_delete(self):
        """点击“删除该标注”：标记删除意图并立即关闭对话框。"""
        self.delete_requested = True
        self.accept()

    def _on_no_des_toggled(self, checked):
        if checked:
            self.ed_suffix.clear()
        self.ed_suffix.setEnabled(not checked)
        self._update_des_preview()

    def annotation_prefix(self):
        if self.chk_no_des is not None and self.chk_no_des.isChecked():
            return self.cb_prefix.currentText().strip()
        return ""

    def _update_des_preview(self):
        """前缀或序号变化时刷新线号预览。"""
        if self.lbl_des_preview is None:
            return
        self.lbl_des_preview.setText(
            i18n.trf("预览：{des}", des=self.designation_text() or self.annotation_prefix()))

    def designation_text(self):
        """当前设置的线号：标注模式用“前缀 + 序号”，其余用文本输入框。"""
        if self.annotate and not self.lock_designation and self.cb_prefix is not None:
            if self.chk_no_des is not None and self.chk_no_des.isChecked():
                return self.annotation_prefix()
            prefix = self.cb_prefix.currentText().strip()
            return f"{prefix}{self.ed_suffix.text().strip()}"
        return self.ed_design.text().strip()

    def apply_to(self, wire):
        """把对话框结果写回 wire dict（图形显示与导线参数各自独立字段）。"""
        if self.annotate:
            wire["wire_designation"] = self.designation_text()
            prefix = (self.cb_prefix.currentText().strip() if self.cb_prefix is not None
                      else str(wire.get("annot_prefix") or "").strip())
            if prefix:
                wire["annot_prefix"] = prefix
            else:
                wire.pop("annot_prefix", None)
            value = str(self.cb_annot_color.currentData() or "").strip()
            if value:
                wire["annot_color"] = value
                add_wire_color_text(value)
            else:
                wire.pop("annot_color", None)
            text_w = str(self.cb_annot_width.currentText() or "").strip()
            if not text_w or text_w == "（不填）":
                wire.pop("annot_width", None)
            else:
                try:
                    wire["annot_width"] = float(text_w)
                except (TypeError, ValueError):
                    wire.pop("annot_width", None)
            return wire
        c = QColor(self.color_code.text().strip())
        wire["color"] = c.name() if c.isValid() else WIRE_DEFAULTS["color"]
        wire["line_width"] = float(self.cb_width.currentData() or WIRE_DEFAULTS["line_width"])
        wire["line_type"] = self.cb_type.currentData() or WIRE_DEFAULTS["line_type"]
        wire["line_spacing"] = self.sp_spacing.value()
        wire["wire_designation"] = self.ed_design.text().strip()
        # 导线参数：线径(mm²) / 颜色（线材颜色名称，仅线束图使用）
        try:
            wire["annot_width"] = float(self.cb_diameter.currentText().strip())
        except (TypeError, ValueError):
            wire["annot_width"] = ANNOT_DEFAULT_WIDTH
        name = str(self.cb_bundle.currentText() or "").strip()
        wire["bundle_color"] = name
        h = wire_color_hex(name)
        if h:
            wire["bundle_color_hex"] = h
        else:
            wire.pop("bundle_color_hex", None)
        return wire


class _BranchConfirmationView(QGraphicsView):
    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        self.highlight = QPainterPath()
        self.setInteractive(False)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)

    def focus_wire(self, points):
        self.highlight = QPainterPath(points[0])
        for point in points[1:]:
            self.highlight.lineTo(point)
        bounds = self.highlight.boundingRect().adjusted(-55, -55, 55, 55)
        self.resetTransform()
        self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)
        self.centerOn(bounds.center())
        self.viewport().update()

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        pen = QPen(QColor("#0277ff"), 4.0, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        painter.save()
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self.highlight)
        painter.restore()


class AutoAnnotateDialog(QDialog):
    """自动线号标注：选择标注范围与线号前缀（前缀 + 数字序号）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("wireParameterFields", True)
        self.setWindowTitle("自动线号标注")
        self.setMinimumWidth(320)
        form = QFormLayout(self)
        self.cb_scope = QComboBox()
        self.cb_scope.addItem(i18n.tr("当前页面"), "page")
        self.cb_scope.addItem(i18n.tr("当前柜子全部图纸"), "cabinet")
        self.cb_scope.addItem(i18n.tr("全部图纸（所有柜子）"), "all")
        form.addRow("标注范围", self.cb_scope)
        self.ed_prefix = QLineEdit("W")
        self.ed_prefix.setMaxLength(8)
        self.ed_prefix.setPlaceholderText("前缀 + 数字，如 W12 / A3")
        form.addRow("线号前缀", self.ed_prefix)
        form.addRow(QLabel(i18n.tr("仅为尚无线号的电气连通线束自动标注主线号。")))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def keyPressEvent(self, event):
        """Esc 明确关闭自动线号标注框（避免看起来像“模式退不出去”）。"""
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)

    def scope(self):
        return self.cb_scope.currentData() or "page"

    def prefix(self):
        return self.ed_prefix.text().strip() or "W"


class _PlacementRowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(max(22, option.fontMetrics.height() + 8))
        return size


class TerminalPlaceDialog(QDialog):
    """按柜子选择要放置的端子排或插头。"""

    def __init__(self, parts, cabinets, default_id=None, parent=None, *, kind="terminal",
                 title="端子排放置", default_cabinet_id=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr(title))
        self.resize(520, 330)
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        confirm = btns.button(QDialogButtonBox.StandardButton.Ok)
        layout.addWidget(QLabel(i18n.tr("每次点击图纸放置一个未放置的点位。")))
        layout.addWidget(btns)

        names = {cab["id"]: cab["name"] for cab in cabinets}
        groups = {cab_id: [] for cab_id in names}
        for part in parts:
            groups.setdefault(part.get("cabinet_id"), []).append(part)
        default_tab = None
        for cab_id, entries in groups.items():
            tree = QTreeWidget()
            tree.setRootIsDecorated(False)
            tree.setUniformRowHeights(True)
            tree.setItemDelegate(_PlacementRowDelegate(tree))
            if kind == "terminal":
                tree.setHeaderLabels([i18n.tr("端子排"), i18n.tr("元件备注")])
                tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
                tree.setColumnWidth(0, 132)
                tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            else:
                tree.setHeaderHidden(True)
            self.tabs.addTab(tree, names.get(cab_id, i18n.tr("（未分配柜子）")))
            if default_cabinet_id is not None and cab_id == default_cabinet_id:
                default_tab = tree
            for part in entries:
                name = part["name"]
                text = [name]
                if kind == "terminal":
                    remark = part.get("remark") or ""
                    text = [i18n.trf("{name}（{count} 个端子）", name=name, count=part["count"]),
                            " ".join(line.strip() for line in remark.splitlines() if line.strip())]
                item = QTreeWidgetItem(tree, text)
                item.setData(0, Qt.ItemDataRole.UserRole, part["id"])
                if kind == "terminal":
                    item.setToolTip(0, text[0])
                    item.setToolTip(1, remark)
                if part["id"] == default_id:
                    tree.setCurrentItem(item)
            if tree.currentItem() is None:
                if first := tree.topLevelItem(0):
                    tree.setCurrentItem(first)
            tree.currentItemChanged.connect(lambda *_: confirm.setEnabled(self.part_id() is not None))
            tree.itemDoubleClicked.connect(lambda *_: self.accept())
        if default_tab is not None:
            self.tabs.setCurrentWidget(default_tab)
        self.tabs.currentChanged.connect(lambda *_: confirm.setEnabled(self.part_id() is not None))
        confirm.setEnabled(self.part_id() is not None)

    def part_id(self):
        tree = self.tabs.currentWidget()
        item = tree.currentItem() if tree is not None else None
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None


class _CrossNameCombo(QComboBox):
    def __init__(self):
        super().__init__()
        self.setEditable(True)
        self.lineEdit().installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.lineEdit() and event.type() == QEvent.Type.Wheel:
            self.wheelEvent(event)
            return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event):
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is None:
            event.ignore()
            return
        viewport = area.viewport()
        forwarded = QWheelEvent(viewport.mapFromGlobal(event.globalPosition()), event.globalPosition(),
                                event.pixelDelta(), event.angleDelta(), event.buttons(),
                                event.modifiers(), event.phase(), event.inverted(), event.source(),
                                event.pointingDevice())
        QApplication.sendEvent(viewport, forwarded)
        event.accept()


def _cross_name_combo(current, choices, object_name, placeholder):
    combo = _CrossNameCombo()
    combo.setObjectName(object_name)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.addItem("")
    combo.addItems(choices)
    combo.setCurrentIndex(combo.findText(str(current or "")))
    combo.setEditText(str(current or ""))
    combo.lineEdit().setPlaceholderText(placeholder)
    combo.lineEdit().setClearButtonEnabled(True)
    return combo


class CrossRefDialog(QDialog):
    """手动输入跨接名称，或从普通跨接点和各个跨接块的标签页中选择。"""

    def __init__(self, current="", parent=None, dark=None, *, points=(), blocks=(), formatting=None):
        super().__init__(parent)
        if dark is None:
            dark = bool(getattr(parent, "_dark", False))
        self._dark = bool(dark)
        self.setWindowTitle("跨接点")
        self.resize(520, 380)
        self.setMinimumSize(380, 280)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(8)

        self.lbl_title = QLabel("跨接点名称")
        self.lbl_title.setObjectName("xrefSection")
        v.addWidget(self.lbl_title)
        self.ed_name = QLineEdit(str(current or ""))
        self.ed_name.setObjectName("xrefInput")
        self.ed_name.setPlaceholderText("手动输入名称，或点击下方已有点位")
        self.ed_name.setClearButtonEnabled(True)
        self.ed_name.setMinimumHeight(32)
        v.addWidget(self.ed_name)
        self.format_buttons = TextFormatButtons(formatting, self, preview=self.ed_name)
        v.addWidget(self.format_buttons)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("xrefTabs")
        self.tabs.setUsesScrollButtons(True)
        tab_bar = self.tabs.tabBar()
        tab_bar.setObjectName("xrefTabBar")
        tab_bar.setDrawBase(False)
        tab_bar.setExpanding(False)
        self._add_points_tab("跨接点", ((name, name) for name in points))
        seen_blocks = set()
        for name, _, pins in blocks:
            if name in seen_blocks:
                continue
            seen_blocks.add(name)
            rows = ((f"{key} · {remark}" if remark else key, f"{name}.{key}")
                    for key, remark in pins)
            self._add_points_tab(name, rows)
        v.addWidget(self.tabs, 1)

        self.lbl_hint = QLabel(i18n.tr("选择跨接块点位时会填入“跨接块名称.点位编号”。留空可取消跨接点。"))
        self.lbl_hint.setObjectName("xrefHint")
        self.lbl_hint.setWordWrap(True)
        v.addWidget(self.lbl_hint)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)
        self.setStyleSheet(self._theme_qss())
        self.ed_name.setFocus()

    def _add_points_tab(self, title, rows, tooltip=""):
        points = QListWidget()
        points.setObjectName("xrefPoints")
        metrics = points.fontMetrics()
        row_height = metrics.height() + 12
        for text, name in rows:
            item = QListWidgetItem(text, points)
            item.setSizeHint(QSize(metrics.horizontalAdvance(text) + 16, row_height))
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setToolTip(name)
        if points.count() == 0:
            item = QListWidgetItem("暂无跨接点", points)
            item.setSizeHint(QSize(0, row_height))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        points.itemClicked.connect(self._fill_point_name)
        points.itemActivated.connect(self._fill_point_name)
        index = self.tabs.addTab(points, title)
        self.tabs.setTabToolTip(index, tooltip or title)

    def _fill_point_name(self, item):
        name = item.data(Qt.ItemDataRole.UserRole)
        if name is not None:
            self.ed_name.setText(name)

    def _theme_qss(self):
        """与全局 QSS 同色系的局部样式（深/浅两套）。"""
        if self._dark and theme.current() == "lightgray":
            pal = theme.palette(theme.current())
            c = {"text": pal["fg"], "muted": pal["sub"], "base": pal["input"],
                 "border": pal["border"], "accent": pal["accent"],
                 "dlg": pal["bg"], "btn": pal["btn_bg"], "btn_hover": pal["hover"],
                 "btn_border": pal["border_strong"]}
        elif self._dark:
            c = {"text": "#e0e0e0", "muted": "#8f9aa5", "base": "#1f1f1f",
                 "border": "#4a4a4a", "accent": "#ffb27a",
                 "dlg": "#2b2b2b", "btn": "#3c3f41", "btn_hover": "#4a4d4f",
                 "btn_border": "#555555"}
        else:
            c = {"text": "#1f2a37", "muted": "#6b7785", "base": "#ffffff",
                 "border": "#dfe5ee", "accent": "#b24610",
                 "dlg": "#f3f5f9", "btn": "#ffffff", "btn_hover": "#f4f8fd",
                 "btn_border": "#d8e0ec"}
        return f"""
        QDialog {{ background: {c['dlg']}; }}
        QLabel#xrefSection {{
            background: transparent; color: {c['text']};
            font-weight: 600; padding-left: 2px;
        }}
        QLineEdit#xrefInput {{
            background: {c['base']}; color: {c['text']};
            border: 1px solid {c['border']}; border-radius: 6px; padding: 6px 9px;
        }}
        QLineEdit#xrefInput:focus {{ border-color: {c['accent']}; }}
        QTabWidget#xrefTabs, QTabWidget#xrefTabs::pane, QTabBar#xrefTabBar {{
            background: transparent; border: none;
        }}
        QTabBar#xrefTabBar::tab {{
            background: transparent; color: {c['muted']};
            border: none; border-bottom: 2px solid transparent;
            border-radius: 0; margin: 0; padding: 6px 12px;
        }}
        QTabBar#xrefTabBar::tab:hover {{ color: {c['accent']}; }}
        QTabBar#xrefTabBar::tab:selected {{
            background: transparent; color: {c['accent']};
            border-bottom: 2px solid {c['accent']};
        }}
        QTabBar#xrefTabBar QToolButton {{ background: transparent; border: none; }}
        QListWidget#xrefPoints {{
            background: {c['base']}; color: {c['text']}; border: none;
        }}
        QListWidget#xrefPoints::item {{ padding: 5px 8px; }}
        QListWidget#xrefPoints::item:selected {{ background: {c['btn_hover']}; color: {c['accent']}; }}
        QLabel#xrefHint {{ background: transparent; color: {c['muted']}; }}
        QPushButton {{
            background: {c['btn']}; color: {c['text']};
            border: 1px solid {c['btn_border']}; border-radius: 6px;
            padding: 5px 16px; min-width: 64px;
        }}
        QPushButton:hover {{ background: {c['btn_hover']}; }}
        """

    def result_name(self):
        return self.ed_name.text().strip()


class _BlockLabelText(QGraphicsTextItem):
    """跨接块文字位置编辑器中的可拖动标签（吸附 5px 网格，双击恢复默认）。"""

    STEP = 5.0

    def __init__(self, key, text, color, formatting=None):
        super().__init__(text)
        self.key = key
        self._center = QPointF(0.0, 0.0)
        self._half = QPointF(0.0, 0.0)
        self.offset = [0.0, 0.0]
        f = QFont()
        f.setPointSizeF(6.5)
        self.setFont(apply_text_format(f, formatting))
        self.setDefaultTextColor(INK(color))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setToolTip(i18n.trf("{key}：拖动调整位置；双击恢复默认", key=key))

    def set_home(self, center, offset=None):
        """设置默认中心点与当前偏移（相对默认位置的 dx/dy）。"""
        off = [0.0, 0.0] if not offset else [float(offset[0]), float(offset[1])]
        self._center = QPointF(center)
        self._half = QPointF(self.boundingRect().width() / 2.0,
                             self.boundingRect().height() / 2.0)
        self.offset = off
        self.setPos(self._center + QPointF(off[0], off[1]) - self._half)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            d = value + self._half - self._center
            d = QPointF(round(d.x() / self.STEP) * self.STEP,
                        round(d.y() / self.STEP) * self.STEP)
            self.offset = [d.x(), d.y()]
            return self._center - self._half + d
        return super().itemChange(change, value)

    def mouseDoubleClickEvent(self, event):
        self.set_home(self._center, [0.0, 0.0])
        event.accept()


class CrossBlockLabelDialog(QDialog):
    """跨接块文字位置图形化编辑器：拖动 P1..Pn 文字即可调整位置。"""

    def __init__(self, name="", points=2, w=100.0, h=60.0, spacing=40.0,
                 pin_refs=None, label_offsets=None, parent=None,
                 spec_text=None, hidden_labels=None, *, colors=None, pins_at_top=False, pin_x=None):
        super().__init__(parent)
        self.setWindowTitle("调整跨接块文字位置")
        self.resize(700, 480)
        default_spec = i18n.trf("{n} 点 · 间距{spacing:.0f}",
                                n=max(1, int(points)), spacing=float(spacing))
        self._element = {
            "type": "cross_block", "uid": "preview", "name": str(name or "跨接块"),
            "points": max(1, int(points)), "w": float(w), "h": float(h),
            "spacing": float(spacing), "pin_refs": dict(pin_refs or {}),
            "pins_at_top": pins_at_top, "pin_x": pin_x,
            "hide_point_labels": list(hidden_labels or ()),
            "spec_text": default_spec if spec_text is None else str(spec_text),
            **(colors or {})}
        hidden = set(str(k) for k in (hidden_labels or []))
        v = QVBoxLayout(self)
        v.addWidget(QLabel("拖动全部文字调整位置（吸附 5px 网格）；双击文字恢复默认位置。"))
        self._block = CrossBlockItem(self._element)
        self._block._hide_labels = True    # 隐藏内置文字，只显示可拖动的标签
        self._block._hide_all_text = True  # 名称 / 说明 / 点位文字全部由句柄呈现
        self._scene = QGraphicsScene(self)
        self._scene.addItem(self._block)
        self._view = QGraphicsView(self._scene)
        self._view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._view.setBackgroundBrush(QBrush(QColor(theme.canvas(theme.current())["paper"])))
        self._view.setMinimumHeight(300)
        v.addWidget(self._view, 1)
        offs = label_offsets if isinstance(label_offsets, dict) else {}
        self._hidden_offsets = {key: offs[key] for key in hidden if key in offs}
        self._handles = []
        items = [("name", self._block.block_name, self._block.name_rect())]
        if self._element.get("spec_text"):
            items.append(("spec", self._element.get("spec_text"),
                          self._block.spec_rect()))
        for i in range(self._element["points"]):
            key = f"P{i + 1}"
            if key in hidden:
                continue
            items.append((key, self._block.label_text(i), self._block.label_rect(i)))
        for key, text, rect in items:
            hd = _BlockLabelText(key, text, self._element.get("text_color") or CrossBlockItem.DEFAULT_INK,
                                 self._block.label_format(name=key == "name"))
            hd.setParentItem(self._block)
            hd.set_home(rect.center(), offs.get(key))
            self._handles.append(hd)
        self._scene.setSceneRect(self._block.boundingRect().adjusted(-60, -60, 60, 80))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        b_reset = QPushButton("恢复默认")
        b_reset.clicked.connect(self._reset)
        btns.addButton(b_reset, QDialogButtonBox.ButtonRole.ResetRole)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)
        QTimer.singleShot(0, self._fit)

    def _fit(self):
        self._view.fitInView(self._scene.sceneRect(),
                             Qt.AspectRatioMode.KeepAspectRatio)

    def _reset(self):
        for hd in self._handles:
            hd.set_home(hd._center, [0.0, 0.0])
        self._view.viewport().update()

    def result_offsets(self):
        """返回 {P键: [dx, dy]}（仅保留非零偏移）。"""
        out = dict(self._hidden_offsets)
        for hd in self._handles:
            dx, dy = hd.offset
            if abs(dx) >= 0.5 or abs(dy) >= 0.5:
                out[hd.key] = [round(dx, 1), round(dy, 1)]
        return out


class CrossBlockDialog(QDialog):
    """跨接块编辑：名称、点位数、尺寸、点距、背景颜色与点位备注。

    - 不同图纸同名跨接块的对应序号点位（P1↔P1）自动连通；
    - 某个点填写了跨接名称后，该点按名称与所有同名跨接点/点位跨页连通。
    """

    def __init__(self, name="", points=2, w=100.0, h=60.0, spacing=40.0, pin_refs=None,
                 bg_color="", label_offsets=None, parent=None, show_name=True,
                 spec_text=None, pin_radius=3.5, pin_color="", pin_connected="",
                 hidden_labels=None, dark=None, *, border_color="", text_color="",
                 formatting=None, templates=(), pins_at_top=False, pin_x=None,
                 pin_positions=(), unplaced_pins=(), is_new=False):
        super().__init__(parent)
        self.setWindowTitle("编辑跨接块")
        self.setMinimumWidth(440)
        pin_refs = pin_refs or {}
        self._templates = {}
        self._locked_template = None
        self._pins_at_top = pins_at_top
        self._pin_x = pin_x
        self._pin_positions = pin_positions
        self._unplaced_pins = set(unplaced_pins)
        self._block_color_refresh = []
        self._reuse = None
        self._name_mode = None
        self._new_draft = None
        self._colors = {"bg_color": str(bg_color or ""), "border_color": str(border_color or ""),
                        "text_color": str(text_color or "")}
        self._pin_color = str(pin_color or "")
        self._pin_connected = str(pin_connected or "")
        self._hidden = set(str(k) for k in (hidden_labels or []))
        self._label_offsets = {
            str(k): [float(v[0]), float(v[1])]
            for k, v in (label_offsets or {}).items()
            if isinstance(v, (list, tuple)) and len(v) >= 2}
        form = QFormLayout(self)
        self.ed_name = QLineEdit(name)
        self.ed_name.setPlaceholderText("如：X1（不同图纸同名跨接块互相连通）")
        form.addRow("跨接块名称:", self.ed_name)
        if is_new or templates:
            self._name_mode = QTabBar()
            self._name_mode.setExpanding(False)
            self._name_mode.setDrawBase(False)
            self._name_mode.addTab(i18n.tr("新建名称"))
            self._name_mode.addTab(i18n.tr("选择已有"))
            self._name_mode.setTabEnabled(1, bool(templates))
            form.addRow(self._name_mode)
            reuse = QComboBox()
            self._reuse = reuse
            for element in templates:
                existing_name = element.get("name") or "跨接块"
                if existing_name not in self._templates:
                    self._templates[existing_name] = element
                    reuse.addItem(existing_name, element)
            form.addRow(reuse)
            reuse.hide()
        self._template_hint = QLabel(i18n.tr("同名跨接块沿用已有参数。"))
        self._template_hint.setProperty("muted", True)
        self._template_hint.setVisible(False)
        form.addRow(self._template_hint)
        self.ck_name = QCheckBox("在图中显示块名称")
        self.ck_name.setChecked(bool(show_name))
        self.sp_points = QSpinBox()
        self.sp_points.setRange(1, 50)
        self.sp_points.setValue(max(1, int(points)))
        self.sp_points.setSuffix(" 个")
        # 宽/高不再在设置里显示：默认拖动方块边框调整；这里仅保留当前值用于保存
        self._w0 = float(w)
        self._h0 = float(h)
        self.sp_spacing = QDoubleSpinBox()
        self.sp_spacing.setRange(10.0, 400.0)
        self.sp_spacing.setDecimals(0)
        self.sp_spacing.setSuffix(" px")
        self.sp_spacing.setValue(float(spacing))
        # 说明文字（可编辑、可删除）
        self.ck_spec = QCheckBox("显示说明文字")
        self.ck_spec.setChecked(bool(spec_text))
        self.ed_spec = QLineEdit(str(spec_text or ""))
        self.ed_spec.setPlaceholderText("留空则隐藏说明文字")
        self.ck_spec.toggled.connect(self.ed_spec.setEnabled)
        self.ed_spec.setEnabled(self.ck_spec.isChecked())
        # 点位大小 / 连接前后颜色
        self.sp_pin_size = QDoubleSpinBox()
        self.sp_pin_size.setRange(1.5, 12.0)
        self.sp_pin_size.setDecimals(1)
        self.sp_pin_size.setSingleStep(0.5)
        self.sp_pin_size.setSuffix(" px")
        self.sp_pin_size.setValue(float(pin_radius or 3.5))
        self._initial_pin_layout = self._pin_layout_values()
        self.btn_pin_color = QPushButton()
        self.btn_pin_color.setToolTip("跨接点未连接时的颜色（留默认则跟随“设置”）")
        self.btn_pin_color.clicked.connect(lambda: self._pick_pin_color(False))
        self.btn_pin_conn = QPushButton()
        self.btn_pin_conn.setToolTip("跨接点已连接时的颜色（留默认则跟随“设置”）")
        self.btn_pin_conn.clicked.connect(lambda: self._pick_pin_color(True))
        self._sync_pin_color_buttons()
        self.btn_bg = self._block_color_button("bg_color", "跨接块背景颜色",
                                              CrossBlockItem.DEFAULT_BG, "默认（全透明白色）")
        self.btn_bg.setToolTip(i18n.tr("修改跨接块的背景颜色（默认全透明白色）"))
        self.btn_border_color = self._block_color_button(
            "border_color", "跨接块边框颜色", theme.cross_icon_accent(), "默认（橘色）")
        self.btn_text_color = self._block_color_button(
            "text_color", "跨接块文字颜色", CrossBlockItem.DEFAULT_INK, "默认（黑色）")
        form.addRow("", self.ck_name)
        form.addRow("跨接点位数:", self.sp_points)
        form.addRow("点位间距:", self.sp_spacing)
        form.addRow("点位大小:", self.sp_pin_size)
        form.addRow("点位颜色（未连接）:", self.btn_pin_color)
        form.addRow("点位颜色（已连接）:", self.btn_pin_conn)
        form.addRow("背景颜色:", self.btn_bg)
        form.addRow(i18n.tr("边框颜色:"), self.btn_border_color)
        form.addRow(i18n.tr("文字颜色:"), self.btn_text_color)
        formatting = formatting or {}
        self.name_format = TextFormatButtons(formatting.get("name", {"bold": True}), self,
                                             preview=self.ed_name)
        form.addRow(i18n.tr("块名称格式"), self.name_format)
        form.addRow("", self.ck_spec)
        form.addRow("说明文字:", self.ed_spec)
        self.labels_format = TextFormatButtons(formatting.get("labels"), self, preview=self.ed_spec)
        form.addRow(i18n.tr("说明及点位文字格式"), self.labels_format)
        # 文字位置图形化编辑（拖动 P1..Pn 标注的位置）
        self.btn_labels = QPushButton()
        self.btn_labels.setToolTip("图形化拖动 P1..Pn 文字位置")
        self.btn_labels.clicked.connect(self._edit_label_positions)
        self._sync_label_btn()
        form.addRow("文字位置:", self.btn_labels)
        # 点位备注随点位数动态增减。
        self._dark = (bool(dark) if dark is not None
                      else bool(getattr(parent, "_dark", False)))
        self.lbl_pins = QLabel(i18n.tr("点位备注"))
        self.lbl_pins.setObjectName("pinSection")
        self.lbl_pins.setStyleSheet(
            "QLabel#pinSection{background:transparent;color:%s;font-weight:600;"
            "padding-left:2px;}"
            % ("#e0e0e0" if self._dark else "#1f2a37"))
        form.addRow(self.lbl_pins)
        self.pin_rows = QWidget()
        self.pin_rows.setObjectName("pinRows")
        self.pin_layout = QGridLayout(self.pin_rows)
        self.pin_layout.setContentsMargins(8, 8, 8, 8)
        self.pin_layout.setVerticalSpacing(5)
        self.pin_layout.setHorizontalSpacing(0)
        self._pin_edits = []
        self.sp_points.valueChanged.connect(self._rebuild_pin_rows)
        self._rebuild_pin_rows(pin_refs)
        # 跨接点可达 50 个：名称行放进可滚动区域，避免对话框无限拉高。
        # 圆角面板负责边框与底色，滚动区/内容透明，四角不会被方块状内容顶掉。
        self.pin_panel = QFrame()
        self.pin_panel.setObjectName("pinPanel")
        panel_layout = QVBoxLayout(self.pin_panel)
        panel_layout.setContentsMargins(6, 6, 6, 6)
        panel_layout.setSpacing(0)
        self.pin_scroll = QScrollArea()
        self.pin_scroll.setObjectName("pinScroll")
        self.pin_scroll.setWidgetResizable(True)
        self.pin_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.pin_scroll.setWidget(self.pin_rows)
        self.pin_scroll.setMinimumHeight(150)
        self.pin_scroll.setMaximumHeight(280)
        self.pin_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pin_panel.setStyleSheet(self._pin_area_qss())
        panel_layout.addWidget(self.pin_scroll)
        form.addRow(self.pin_panel)
        pin_hint = QLabel(i18n.tr("同名跨接块按点位编号连通。点位备注可在图纸上右键显示。"))
        pin_hint.setObjectName("pinHint")
        pin_hint.setWordWrap(True)
        pin_hint.setStyleSheet("background:transparent;color:%s;"
                               % ("#8f9aa5" if self._dark else "#6b7785"))
        form.addRow(pin_hint)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Save).setText(i18n.tr("保存"))
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)
        if self._name_mode is not None:
            self._name_mode.currentChanged.connect(self._change_name_mode)
            self._reuse.currentIndexChanged.connect(self._select_block_template)

    def _change_name_mode(self, index):
        reuse = index == 1
        self._reuse.setVisible(reuse)
        self._template_hint.setVisible(reuse)
        if reuse:
            self._new_draft = {
                "name": self.ed_name.text(), "points": self.sp_points.value(),
                "w": self._w0, "h": self._h0, "spacing": self.sp_spacing.value(),
                "pin_refs": self._collect_pin_refs(), "label_offsets": self._label_offsets,
                "show_name": self.ck_name.isChecked(), "spec_text": self.ed_spec.text(),
                "show_spec": self.ck_spec.isChecked(), "pin_radius": self.sp_pin_size.value(),
                "pin_color": self._pin_color, "pin_color_connected": self._pin_connected,
                "text_format": self._text_format(), "hide_point_labels": self._collect_hidden(),
                **self._colors,
            }
            self._select_block_template(self._reuse.currentIndex())
        else:
            self._locked_template = None
            self._apply_block_template(self._new_draft)
            self._set_template_locked(False)
            self.ed_name.setFocus()

    def _select_block_template(self, index):
        if self._name_mode.currentIndex() != 1 or index < 0:
            return
        self._locked_template = self._reuse.itemData(index)
        self._apply_block_template(self._locked_template)
        self.ed_name.setText(self._reuse.itemText(index))
        self._set_template_locked(True)

    def _set_template_locked(self, locked):
        editable = not locked
        for widget in (self.ed_name, self.ck_name, self.ck_spec, self.sp_points, self.sp_spacing,
                       self.sp_pin_size, self.btn_pin_color, self.btn_pin_conn, self.btn_bg,
                       self.btn_border_color, self.btn_text_color, self.btn_labels,
                       self.name_format, self.labels_format):
            widget.setEnabled(editable)
        for _key, edit, _checkbox in self._pin_edits:
            edit.setEnabled(editable)
        self.ed_spec.setEnabled(editable and self.ck_spec.isChecked())

    def _apply_block_template(self, element):
        self.ed_name.setText(element.get("name") or "")
        self._w0 = float(element.get("w") or 100.0)
        self._h0 = float(element.get("h") or 60.0)
        with QSignalBlocker(self.sp_points):
            self.sp_points.setValue(int(element.get("points") or 2))
        self.sp_spacing.setValue(float(element.get("spacing") or 40.0))
        self.sp_pin_size.setValue(float(element.get("pin_radius") or 3.5))
        self.ck_name.setChecked(element.get("show_name", True) is not False)
        spec = (str(element.get("spec_text") or "") if "spec_text" in element
                else CrossBlockItem(dict(element)).spec_text())
        self.ck_spec.setChecked(element.get("show_spec", bool(spec)))
        self.ed_spec.setText(spec)
        for key in self._colors:
            self._colors[key] = element.get(key) or ""
        for refresh in self._block_color_refresh:
            refresh()
        self._pin_color = element.get("pin_color") or ""
        self._pin_connected = element.get("pin_color_connected") or ""
        self._sync_pin_color_buttons()
        formatting = element.get("text_format") or {}
        self.name_format.set_values(formatting.get("name", {"bold": True}))
        self.labels_format.set_values(formatting.get("labels"))
        self.name_format.changed.emit()
        self.labels_format.changed.emit()
        self._label_offsets = dict(element.get("label_offsets") or {})
        self._sync_label_btn()
        self._rebuild_pin_rows(element.get("pin_refs") or {})
        hidden = set(element.get("hide_point_labels") or ())
        for key, _, checkbox in self._pin_edits:
            checkbox.setChecked(key not in hidden)

    def _block_color_button(self, key, title, default, default_label):
        button = QPushButton()

        def refresh():
            value = self._colors[key]
            if value and value.lower() != default:
                button.setText(value)
                button.setStyleSheet(
                    f"QPushButton{{background:{css_background(QColor(value))};"
                    "border:1px solid #555;border-radius:3px;padding:3px 10px;}")
            else:
                button.setText(i18n.tr(default_label))
                button.setStyleSheet("")

        def pick():
            value = pick_color_grid(self, self._colors[key] or default,
                                    i18n.tr(title), default_color=default)
            if value:
                self._colors[key] = "" if key == "border_color" and value.lower() == default else value
                refresh()

        button.clicked.connect(pick)
        self._block_color_refresh.append(refresh)
        refresh()
        return button

    def _pick_pin_color(self, connected):
        cur = self._pin_connected if connected else self._pin_color
        default = "#2e7d32" if connected else "#d32f2f"
        c = pick_color_grid(self, cur or default,
                            "跨接点已连接颜色" if connected else "跨接点未连接颜色")
        if c:
            if connected:
                self._pin_connected = c
            else:
                self._pin_color = c
            self._sync_pin_color_buttons()

    def _sync_pin_color_buttons(self):
        """两个点位颜色按钮：未设置时显示“默认（跟随设置）”。"""
        for btn, val, txt in ((self.btn_pin_color, self._pin_color, "默认（跟随设置）"),
                              (self.btn_pin_conn, self._pin_connected, "默认（跟随设置）")):
            if val:
                btn.setText(val)
                btn.setStyleSheet(
                    f"QPushButton{{background:{css_background(QColor(val))};"
                    f"border:1px solid #555;border-radius:3px;padding:3px 10px;}}")
            else:
                btn.setText(txt)
                btn.setStyleSheet("")

    def _sync_label_btn(self):
        n = len(self._label_offsets)
        self.btn_labels.setText(
            i18n.trf("编辑文字位置…（已自定义 {n} 个）", n=n) if n
            else i18n.tr("编辑文字位置…"))

    def _edit_label_positions(self):
        """打开文字位置图形化编辑器（拖动 P1..Pn 标注）。"""
        width, pin_x, _, _ = self._pin_geometry(self._collect_hidden())
        dlg = CrossBlockLabelDialog(
            self.ed_name.text().strip() or "跨接块", self.sp_points.value(),
            width, self._h0, self.sp_spacing.value(),
            self._collect_pin_refs(), self._label_offsets, self,
            spec_text=(self.ed_spec.text().strip() if self.ck_spec.isChecked() else ""),
            hidden_labels=self._collect_hidden(),
            pins_at_top=self._pin_row_at_top(),
            pin_x=pin_x,
            colors={**self._colors, "text_format": self._text_format(),
                    "pin_radius": self.sp_pin_size.value()})
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._label_offsets = dlg.result_offsets()
            self._sync_label_btn()

    def _rebuild_pin_rows(self, pin_refs=None):
        """按当前点位数重建备注输入及显示选项。"""
        pin_refs = pin_refs if isinstance(pin_refs, dict) else self._collect_pin_refs()
        hidden = self._hidden if not self._pin_edits else set(self._collect_hidden())
        # 清空旧行
        self._pin_edits = []
        while self.pin_layout.count():
            it = self.pin_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        for i in range(self.sp_points.value()):
            key = f"P{i + 1}"
            row = QFrame()
            row.setObjectName("pinRowAlt" if i % 2 else "pinRow")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(6, 4, 6, 4)
            rl.setSpacing(8)
            lbl = QLabel(key)
            lbl.setObjectName("pinKey")
            lbl.setFixedWidth(30)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            rl.addWidget(lbl)
            ed = QLineEdit(str(pin_refs.get(key) or ""))
            ed.setObjectName("pinInput")
            ed.setPlaceholderText(i18n.tr("填写点位备注"))
            ed.setMinimumHeight(26)
            rl.addWidget(ed, 1)
            ck = QCheckBox("显示")
            ck.setObjectName("pinShow")
            ck.setToolTip(i18n.tr("隐藏点位及文字，保留已有连接。"))
            ck.setChecked(key not in hidden)
            rl.addWidget(ck)
            self.pin_layout.addWidget(row, i, 0)
            self._pin_edits.append((key, ed, ck))
        self.pin_layout.activate()
        # 按行高估算内容高度：布局尺寸在未完成事件循环时还是 0，直接算更可靠，
        # 否则可滚动区域会把内容压缩到视口高度、滚动条不出现。
        if self._pin_edits:
            row_h = max(self.pin_layout.itemAt(0).widget().sizeHint().height(), 30)
            n = len(self._pin_edits)
            self.pin_rows.setMinimumHeight(
                n * row_h + max(0, n - 1) * self.pin_layout.verticalSpacing()
                + self.pin_layout.contentsMargins().top()
                + self.pin_layout.contentsMargins().bottom())
        self.pin_rows.updateGeometry()

    def _pin_area_qss(self):
        """每点跨接名称区域的局部样式：圆角面板 + 斑马行 + 细滚动条。"""
        if self._dark and theme.current() == "lightgray":
            pal = theme.palette(theme.current())
            c = {"text": pal["fg"], "muted": pal["sub"], "base": pal["input"],
                 "border": pal["border"], "row": pal["input"], "row_alt": pal["alt"],
                 "hover": pal["hover"], "accent": pal["accent"],
                 "key_bg": pal["header"], "handle": pal["scroll"]}
        elif self._dark:
            c = {"text": "#e0e0e0", "muted": "#9aa4ae", "base": "#1f1f1f",
                 "border": "#4a4a4a", "row": "#262626", "row_alt": "#2c2c2c",
                 "hover": "#343a3d", "accent": "#ffb27a",
                 "key_bg": "#3a2c22", "handle": "#5a5a5a"}
        else:
            c = {"text": "#1f2a37", "muted": "#6b7785", "base": "#ffffff",
                 "border": "#dfe5ee", "row": "#ffffff", "row_alt": "#f6f9fd",
                 "hover": "#eef4fb", "accent": "#b24610",
                 "key_bg": "#fff1e8", "handle": "#c7ced9"}
        return f"""
        QFrame#pinPanel {{
            background: {c['base']}; border: 1px solid {c['border']};
            border-radius: 8px;
        }}
        QScrollArea#pinScroll {{ background: transparent; border: none; }}
        QWidget#pinRows {{ background: transparent; }}
        QFrame#pinRow {{
            background: {c['row']}; border: 1px solid transparent;
            border-radius: 6px;
        }}
        QFrame#pinRowAlt {{
            background: {c['row_alt']}; border: 1px solid transparent;
            border-radius: 6px;
        }}
        QFrame#pinRow:hover, QFrame#pinRowAlt:hover {{
            background: {c['hover']}; border-color: {c['border']};
        }}
        QLabel#pinKey {{
            color: {c['accent']}; background: {c['key_bg']};
            border-radius: 4px; font-weight: 600;
        }}
        QLineEdit#pinInput {{
            background: {c['base']}; color: {c['text']};
            border: 1px solid {c['border']}; border-radius: 6px;
            padding: 3px 8px;
        }}
        QLineEdit#pinInput:hover {{ border-color: {c['muted']}; }}
        QLineEdit#pinInput:focus {{ border-color: {c['accent']}; }}
        QCheckBox#pinShow {{ color: {c['muted']}; spacing: 5px; }}
        QScrollBar:vertical {{
            background: transparent; width: 8px; margin: 2px 1px 2px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {c['handle']}; border-radius: 4px; min-height: 24px;
        }}
        QScrollBar::handle:vertical:hover {{ background: {c['muted']}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0; background: transparent;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: transparent;
        }}
        """

    def _collect_pin_refs(self):
        refs = {}
        for key, ed, _ck in getattr(self, "_pin_edits", []):
            text = ed.text().strip()
            if text:
                refs[key] = text
        return refs

    def _collect_hidden(self):
        return [key for key, _ed, ck in getattr(self, "_pin_edits", [])
                if not ck.isChecked()]

    def original_hidden_pins(self):
        if self._locked_template is not None:
            return set(self._locked_template.get("hide_point_labels") or ())
        return self._hidden

    def _text_format(self):
        return {"name": self.name_format.values(), "labels": self.labels_format.values()}

    def _pin_row_at_top(self):
        if self._locked_template is not None:
            return bool(self._locked_template.get("pins_at_top"))
        return self._pins_at_top

    def _pin_layout_values(self):
        return self.sp_points.value(), self.sp_spacing.value(), self.sp_pin_size.value()

    def _pin_geometry(self, hidden):
        """计算块宽、点位坐标、中心偏移和仍未排布的隐藏点。"""
        layout = self._pin_layout_values()
        count, spacing, radius = layout
        hidden = set(hidden)
        if self._locked_template is not None:
            block = CrossBlockItem(dict(self._locked_template))
            old_positions = [p.x() for p in block.point_local_positions()]
            width, pin_x = block.w, block._saved_pin_x()
            unplaced = set(block.element.get("unplaced_pins") or ())
        else:
            old_positions = self._pin_positions
            width = self._w0
            pin_x = self._pin_x if layout == self._initial_pin_layout else None
            unplaced = self._unplaced_pins
        old_count = len(old_positions)
        keys = [f"P{i}" for i in range(1, count + 1)]
        if old_count:
            unplaced = unplaced.intersection(keys).union(keys[old_count:])
        # 兼容旧版已同步、但仍留在块右边界外的隐藏点。
        newly_shown = self.original_hidden_pins() - hidden
        unplaced.update(key for key, x in zip(keys, old_positions)
                        if key in newly_shown and x + radius > width / 2)
        place = unplaced - hidden
        pending = sorted(unplaced & hidden)
        if old_count and (count != old_count or place):
            positions = (list(old_positions[:count]) + [0.0] * max(0, count - old_count))
            visible = [x for key, x in zip(keys, positions) if key not in hidden and key not in place]
            added = CrossBlockItem.right_pin_positions(visible, len(place), width, spacing, radius)
            for i, x in zip((i for i, key in enumerate(keys) if key in place), added):
                positions[i] = x
            visible.extend(added)
            left, right = -width / 2, width / 2
            if visible:
                left = min(left, min(visible) - radius)
                if max(visible) + radius > right:
                    right = max(visible) + max(CrossBlockItem.MARGIN, radius + GRID / 2)
            shift = (left + right) / 2
            return right - left, [x - shift for x in positions], shift, pending
        min_width = CrossBlockItem.required_width(count, spacing, radius, hidden, pin_x)
        return max(width, min_width), pin_x, 0.0, pending

    def result_values(self):
        """返回跨接块全部可编辑属性元组。"""
        hidden = self._collect_hidden()
        width, pin_x, center_shift, pending = self._pin_geometry(hidden)
        template = self._locked_template
        if template is not None:
            text_opts = {key: template.get(key) for key in (
                "spec_text", "border_color", "text_color", "text_format", "pin_radius",
                "pin_color", "pin_color_connected")}
            text_opts["show_name"] = template.get("show_name", True)
            text_opts["pins_at_top"] = self._pin_row_at_top()
            text_opts["pin_x"] = pin_x
            text_opts["center_shift"] = center_shift
            text_opts["unplaced_pins"] = pending
            text_opts["hide_point_labels"] = hidden or None
            return (template.get("name") or "跨接块", int(template.get("points") or 2),
                    width, float(template.get("h") or 60.0),
                    float(template.get("spacing") or 40.0), dict(template.get("pin_refs") or {}),
                    template.get("bg_color") or "", template.get("label_offsets"), text_opts)
        name = self.ed_name.text().strip() or "跨接块"
        count = self.sp_points.value()
        spacing = self.sp_spacing.value()
        radius = self.sp_pin_size.value()
        spec = self.ed_spec.text().strip() if self.ck_spec.isChecked() else ""
        return (name, count, width, self._h0,
                spacing, self._collect_pin_refs(), self._colors["bg_color"],
                dict(self._label_offsets) or None,
                {"show_name": bool(self.ck_name.isChecked()),
                 "pins_at_top": self._pin_row_at_top(),
                 "pin_x": pin_x,
                 "center_shift": center_shift,
                 "unplaced_pins": pending,
                 "spec_text": spec,
                 "border_color": self._colors["border_color"] or None,
                 "text_color": self._colors["text_color"] or None,
                 "text_format": self._text_format(),
                 "pin_radius": radius,
                 "pin_color": self._pin_color or None,
                 "pin_color_connected": self._pin_connected or None,
                 "hide_point_labels": hidden or None})

    def accept(self):
        if self._name_mode is not None and self._name_mode.currentIndex() == 0:
            name = self.ed_name.text().strip()
            if not name or name in self._templates:
                message = ("请输入跨接块名称。" if not name else
                           "此名称已存在。请填写新名称，或切换到「选择已有」。")
                QMessageBox.warning(self, self.windowTitle(), i18n.tr(message))
                self.ed_name.setFocus()
                return
        super().accept()


class TextNoteDialog(QDialog):
    """文字备注编辑：内容 / 字体 / 字号 / 颜色 / 旋转。"""

    def __init__(self, text="", font="", size=10.0, color="#212121", rotation=0.0,
                 parent=None, *, formatting=None):
        super().__init__(parent)
        self.setWindowTitle("文字备注")
        self.setMinimumWidth(360)
        self._color = str(color or "#212121")
        form = QFormLayout(self)
        self.ed_text = QPlainTextEdit(str(text or ""))
        self.ed_text.setPlaceholderText("输入图纸备注内容（支持多行；留空则删除该备注）")
        self.ed_text.setMinimumHeight(90)
        # 与画布文字备注一致：换行只由用户回车决定，不因斜体字宽变化挤行。
        self.ed_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.cb_font = QFontComboBox()
        if font:
            self.cb_font.setCurrentFont(QFont(str(font)))
        self.sp_size = QDoubleSpinBox()
        self.sp_size.setRange(4.0, 120.0)
        self.sp_size.setDecimals(1)
        self.sp_size.setSuffix(" pt")
        self.sp_size.setValue(float(size or 10.0))
        self.btn_color = QPushButton()
        self.btn_color.setFixedWidth(90)
        self.btn_color.clicked.connect(self._pick_color)
        self._sync_color_btn()
        self.sp_rotation = QSpinBox()
        self.sp_rotation.setRange(0, 359)
        self.sp_rotation.setSuffix(" °")
        self.sp_rotation.setValue(int(round(float(rotation or 0))) % 360)
        form.addRow("内容:", self.ed_text)
        form.addRow("字体:", self.cb_font)
        self.format_buttons = TextFormatButtons(formatting, self, preview=self.ed_text)
        form.addRow(i18n.tr("文字格式"), self.format_buttons)
        form.addRow("字号:", self.sp_size)
        form.addRow("颜色:", self.btn_color)
        form.addRow("旋转:", self.sp_rotation)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def _pick_color(self):
        c = pick_color_alpha(self, color_to_str(QColor(self._color)), "文字颜色")
        if c.isValid():
            self._color = color_to_str(c)
            self._sync_color_btn()

    def _sync_color_btn(self):
        """颜色按钮显示纯色块（不写颜色编号）。"""
        self.btn_color.setText("")
        self.btn_color.setToolTip("点击选择文字颜色（支持透明度）")
        self.btn_color.setStyleSheet(
            f"QPushButton{{background:{css_background(QColor(self._color))};"
            "border:1px solid #616161;border-radius:3px;padding:0;}}")

    def result_values(self):
        """返回 (text, font, color, size, rotation)。"""
        return (self.ed_text.toPlainText().strip(),
                self.cb_font.currentFont().family(),
                self._color, self.sp_size.value(),
                float(self.sp_rotation.value()))


class WireNavEditDialog(QDialog):
    def __init__(self, designation, width, conflicts, parent=None, *, color=""):
        super().__init__(parent)
        self.setProperty("wireParameterFields", True)
        self.setWindowTitle(i18n.tr("修改线号、线径和颜色"))
        self.original_designation = designation
        self._conflicts = conflicts
        self.ed_designation = QLineEdit(designation)
        self.cb_width = QComboBox()
        self.cb_width.setEditable(True)
        self.cb_width.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cb_width.addItems([""] + [f"{value:g}" for value in ANNOT_WIDTHS])
        self.original_width_text = "" if width is None else str(width).strip()
        self.cb_width.setCurrentText(self.original_width_text)
        self.width = None
        self.original_color = str(color or "").strip()
        self.cb_color = QComboBox()
        self.cb_color.setEditable(True)
        self.cb_color.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cb_color.addItems([""] + load_wire_color_texts())
        self.cb_color.setCurrentText(self.original_color)
        form = QFormLayout(self)
        form.addRow(i18n.tr("线号 / 线名"), self.ed_designation)
        form.addRow(i18n.tr("线径 (mm²)"), self.cb_width)
        form.addRow(i18n.tr("线材颜色"), self.cb_color)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.ed_designation.selectAll()

    def accept(self):
        designation = self.ed_designation.text().strip()
        if not designation:
            QMessageBox.warning(self, self.windowTitle(), i18n.tr("线号不能为空。"))
            return
        pages = self._conflicts(designation) if designation != self.original_designation else []
        if pages:
            QMessageBox.warning(self, i18n.tr("线号重复"),
                                i18n.trf("线号 {des} 已被占用（页面：{pages}），请更换线号。",
                                         des=designation, pages=", ".join(pages)))
            return
        text = self.cb_width.currentText().strip()
        self.width_changed = text != self.original_width_text
        if self.width_changed and text:
            try:
                self.width = float(text)
            except ValueError:
                self.width = math.nan
            if not math.isfinite(self.width) or self.width <= 0:
                QMessageBox.warning(self, self.windowTitle(), i18n.tr("请输入大于 0 的线径。"))
                return
        else:
            self.width = None
        self.designation = designation
        self.color = self.cb_color.currentText().strip()
        self.color_changed = self.color != self.original_color
        super().accept()


class WireNavTree(QTreeWidget):
    """按线号前缀列出已标注线束，双击查找，右键可修改参数。"""

    wire_delete_requested = Signal(list)
    wire_edit_requested = Signal(str)
    wire_find_requested = Signal(str)
    PREFIX_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent=None, *, find_only=False):
        super().__init__(parent)
        self._find_only = find_only
        self._filter_text = ""
        self._before_search = None
        self._index = None
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection if find_only
                              else QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setExpandsOnDoubleClick(False)
        activation = self.itemActivated if find_only else self.itemDoubleClicked
        activation.connect(self._on_dbl)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.rebuild({})

    def _menu(self, pos):
        menu = QMenu(self)
        item = self.itemAt(pos)
        designation = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if designation:
            if self._find_only:
                menu.addAction(i18n.tr("查找"), lambda: self.wire_find_requested.emit(designation))
            else:
                menu.addAction(i18n.tr("修改参数"), lambda: self.wire_edit_requested.emit(designation))
                entries = self.selectedItems() if item.isSelected() else [item]
                names = self._entry_designations(entries)
                menu.addAction(i18n.tr("删除线号…"), lambda: self.wire_delete_requested.emit(names))
        add_expand_collapse_actions(menu, self)
        menu.exec(self.viewport().mapToGlobal(pos))

    @staticmethod
    def _entry_designations(items):
        return list(dict.fromkeys(name for item in items
                                 if (name := item.data(0, Qt.ItemDataRole.UserRole))))

    def event(self, event):
        if (event.type() == QEvent.Type.ShortcutOverride and not self._find_only
                and event.key() == Qt.Key.Key_Delete
                and self._entry_designations(self.selectedItems())):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if not self._find_only and event.key() == Qt.Key.Key_Delete:
            names = self._entry_designations(self.selectedItems())
            if names:
                self.wire_delete_requested.emit(names)
                event.accept()
                return
        super().keyPressEvent(event)

    @staticmethod
    def _sort_key(des):
        """有线号数字时按数字升序，其余按文本。"""
        m = re.match(r"^(.+?)(\d+)$", str(des))
        if m:
            return (0, int(m.group(2)), str(des))
        return (1, 0, str(des))

    @staticmethod
    def _prefix_of(des):
        """带序号的线号按末尾数字拆分，保留前缀中的数字。"""
        s = str(des or "").strip()
        numbered = re.fullmatch(r"(.+?)(\d+)", s)
        if numbered and not s.isdecimal():
            return numbered.group(1).strip() or s
        m = re.match(r"^([^\d]+)", s)
        prefix = (m.group(1) if m else "").strip()
        return prefix or s

    def _node_key(self, item):
        designation = item.data(0, Qt.ItemDataRole.UserRole)
        if designation is not None:
            return ("wire", designation)
        prefix = item.data(0, self.PREFIX_ROLE)
        return ("prefix", prefix) if prefix is not None else None

    def _expanded_keys(self):
        return {self._node_key(item) for item in iter_tree_items(self) if item.isExpanded()}

    def _restore_expanded(self, keys):
        for item in iter_tree_items(self):
            if item.childCount():
                item.setExpanded(self._node_key(item) in keys)

    def set_filter(self, text):
        query = text.casefold().strip()
        if query == self._filter_text:
            return
        if query and not self._filter_text:
            self._before_search = self._expanded_keys()
        self._filter_text = query
        self._filter_items(reveal=True)
        if not query and self._before_search is not None:
            self._restore_expanded(self._before_search)
            self._before_search = None

    def _filter_items(self, *, reveal=False):
        def walk(item):
            designation = item.data(0, Qt.ItemDataRole.UserRole) or ""
            children = [walk(item.child(i)) for i in range(item.childCount())]
            visible = not self._filter_text or self._filter_text in designation.casefold() or any(children)
            item.setHidden(not visible)
            if not visible and item.isSelected():
                item.setSelected(False)
            if reveal and self._filter_text and any(children):
                item.setExpanded(True)
            return visible

        for i in range(self.topLevelItemCount()):
            walk(self.topLevelItem(i))

    def rebuild(self, index):
        """index 形如 {线号: {"count": 根数, "pages": [页面名, ...], "parent": 父线号}}。

        线号所在页面内联在名称后，每级子线号挂在直接父线号下。
        """
        index = index or {}
        if index == self._index:
            return
        self._index = index
        expanded = self._expanded_keys()
        selection = {self._node_key(item) for item in self.selectedItems()}
        current = self._node_key(self.currentItem()) if self.currentItem() is not None else None
        scroll = self.verticalScrollBar().value()
        self.clear()
        if not index:
            hint = QTreeWidgetItem([i18n.tr("暂无已标注的线号")])
            hint.setForeground(0, QBrush(QColor(theme.palette(theme.current())["sub"])))
            self.addTopLevelItem(hint)
            return

        def _label(des):
            pages = [str(p or "").strip()
                     for p in (index.get(des) or {}).get("pages") or []]
            pages = [p for p in pages if p]
            return (i18n.trf("{des}（{pages}）", des=des, pages="/".join(pages))
                    if pages else str(des))

        def _root_of(des):
            """沿 branch_parent 上溯到索引内的最顶层线号（有环或父不在索引则止）。"""
            cur = str(des)
            seen = {cur}
            while True:
                parent = str((index.get(cur) or {}).get("parent") or "").strip()
                if not parent or parent not in index or parent in seen:
                    return cur
                seen.add(parent)
                cur = parent

        tops, children = [], {}
        for des in map(str, index):
            root = _root_of(des)
            if root == des:
                tops.append(des)
            else:
                children.setdefault(index[des]["parent"], []).append(des)

        def make_node(des):
            node = QTreeWidgetItem([_label(des)])
            node.setData(0, Qt.ItemDataRole.UserRole, des)
            node.setToolTip(0, i18n.tr("双击查找导线" if self._find_only
                                      else "双击查找导线，右键可修改参数"))
            for child in sorted(children.get(des, []), key=self._sort_key):
                node.addChild(make_node(child))
            return node
        groups = {}
        for des in tops:
            prefix = index[des].get("prefix") or self._prefix_of(des)
            groups.setdefault(prefix, []).append(des)
        for prefix in sorted(groups):
            rows = sorted(groups[prefix], key=self._sort_key)
            folder = QTreeWidgetItem([i18n.trf("{prefix}（{n}）", prefix=prefix, n=len(rows))])
            folder.setData(0, self.PREFIX_ROLE, prefix)
            f = folder.font(0)
            f.setBold(True)
            folder.setFont(0, f)
            for des in rows:
                folder.addChild(make_node(des))
            self.addTopLevelItem(folder)
        if self._filter_text:
            self._filter_items()
        current_item = next((item for item in iter_tree_items(self)
                             if not item.isHidden() and self._node_key(item) == current), None)
        self.setCurrentItem(current_item)
        for item in iter_tree_items(self):
            item.setSelected(not item.isHidden() and self._node_key(item) in selection)
        self._restore_expanded(expanded)
        self.doItemsLayout()
        self.verticalScrollBar().setValue(scroll)

    def _on_dbl(self, item, col):
        """双击线号或子线号节点进行查找。"""
        if item is None:
            return
        des = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(des, str) and des:
            self.wire_find_requested.emit(des)
        elif self._find_only and item.childCount():
            item.setExpanded(not item.isExpanded())


class _PageTreeDelegate(QStyledItemDelegate):
    """图纸导航行高恒定：字体行高 + 样式表上下内边距（3px×2）。

    QTreeWidget 在样式表生效前后会算出不同的行高（重建前 13px、重建后 19px），
    查找模式里点击页面会触发 reload 重建，列表文字的行距因此突然变宽。
    这里不依赖 delegate 的默认 sizeHint，始终用字体度量得出同一行高。
    """

    PAD_Y = 3

    def sizeHint(self, option, index):
        base = super().sizeHint(option, index)
        fm = option.fontMetrics
        return QSize(base.width(), max(base.height(), fm.height() + 2 * self.PAD_Y))


class PageTree(BranchTree):
    """左上图纸导航：每个柜子一个图纸文件夹，文件夹内自动带"零部件说明"子文件夹与页面。"""

    page_selected = Signal(int)
    page_order_changed = Signal()
    page_frame_edit_requested = Signal(int)  # 双击页面名称 → 编辑该页图框内容
    cross_ref_jump = Signal(int, str, str)   # 双击跨接点 → (page_id, name, wire_uid)
    cross_block_jump = Signal(int, str)      # 双击跨接块 → (page_id, name)
    cover_selected = Signal()                # 选中顶部“封面”节点
    cover_edit_requested = Signal()          # 右键 / 双击“封面” → 编辑项目信息

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.current_page_id = None
        self._loading = False
        self._cover_item = None       # 顶部“封面”节点（只存在于图纸导航）
        self.show_extras = True       # False：只显示页面导航（查找窗口用）
        self._cross_entries = []      # 跨接点汇总 [{name, page_id, page_name, wire_uid}]
        self._cross_blocks = []       # 跨接块汇总 [{name, page_id, page_name, uid, points}]
        self._cross_order = self._load_cross_order()   # 用户手动调整后的跨接点组顺序
        self._find_page_ids = set()   # 查找命中的页面（导航节点显示为绿色）
        self._last_cross_sel = None   # 最近跳转的跨接点 (page_id, name, wire_uid)
        self._last_block_sel = None   # 最近跳转的跨接块 (page_id, name)
        self.setHeaderLabels([i18n.tr("图纸导航")])
        # 行高固定：样式表生效前后不改变行距（点击页面重建列表时文字不跳）
        self.setItemDelegate(_PageTreeDelegate(self))
        # 双击只用于定位（跨接点跳转），不再折叠/展开节点
        self.setExpandsOnDoubleClick(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.itemSelectionChanged.connect(self._on_sel)
        self.itemDoubleClicked.connect(self._on_dbl)
        self.reload()

    def set_db(self, db):
        self.db = db
        self.current_page_id = None
        self._find_page_ids = set()
        # 换工程必须清掉上一工程的跨接汇总：否则新建空工程时导航树仍挂着
        # 旧工程的“跨接点”节点（要等双击跳转触发重建才消失）
        self._cross_entries = []
        self._cross_blocks = []
        self._last_cross_sel = None
        self._last_block_sel = None
        self._cross_order = self._load_cross_order()
        self.reload(preserve_cross_expansion=False)

    def reload(self, select_page=None, *, preserve_cross_expansion=True):
        self._loading = True
        cross_expansion = {}
        if preserve_cross_expansion:
            for i in range(self.topLevelItemCount()):
                root = self.topLevelItem(i)
                data = root.data(0, Qt.ItemDataRole.UserRole) or {}
                kind = data.get("type")
                if kind in ("crossroot", "blockroot"):
                    groups = {}
                    for j in range(root.childCount()):
                        group = root.child(j)
                        name = (group.data(0, Qt.ItemDataRole.UserRole) or {}).get("name")
                        groups[name] = group.isExpanded()
                    cross_expansion[kind] = root.isExpanded(), groups
        self.clear()
        self._cover_item = None
        target = select_page if select_page is not None else self.current_page_id
        # 顶部固定“封面”节点：显示项目主要信息（绘制/审核人员、日期等）
        if self.show_extras:
            cover = QTreeWidgetItem([i18n.tr("封面")])
            cover.setData(0, Qt.ItemDataRole.UserRole, {"type": "cover"})
            f = cover.font(0)
            f.setBold(True)
            cover.setFont(0, f)
            cover.setToolTip(0, i18n.tr("项目封面：双击可编辑项目名称 / 图号 / 绘制人员 / 审核人员"))
            self.addTopLevelItem(cover)
            self._cover_item = cover
        # 只显示图纸文件夹：零部件文件夹（kind='part'）与“零部件说明”不进入图纸导航
        folders = [f for f in self.db.list_folders()
                   if f.get("kind") not in ("part", "parts_doc")]
        children = {}
        for f in folders:
            children.setdefault(f.get("parent_id"), []).append(f)
        for f in children.get(None, []):
            self.addTopLevelItem(self._folder_item(f, children, target))
        orphans = self.db.list_pages_in(None)
        if orphans:
            root = QTreeWidgetItem([i18n.tr("未分类")])
            category_icons.set_item_icon(root, folder=True)
            root.setData(0, Qt.ItemDataRole.UserRole, {"type": "folder", "id": None,
                                                      "kind": "page"})
            self.addTopLevelItem(root)
            for p in orphans:
                root.addChild(self._page_item(p, target))
        self._rebuild_cross_refs()
        self._rebuild_cross_blocks()
        self._apply_find_pages()
        self.expandAll()
        # 保留跨接导航的展开状态；首次打开工程时默认收起。
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            d = it.data(0, Qt.ItemDataRole.UserRole) or {}
            if d.get("type") in ("crossroot", "blockroot"):
                expanded, groups = cross_expansion.get(d["type"], (False, {}))
                it.setExpanded(expanded)
                for j in range(it.childCount()):
                    group = it.child(j)
                    name = (group.data(0, Qt.ItemDataRole.UserRole) or {}).get("name")
                    group.setExpanded(groups.get(name, False))
        self._loading = False
        want = self._find_page_item(target)
        if want is not None:
            # 目标页存在：静默选中（不能再触发 page_selected，否则会递归切页）
            self._loading = True
            self.setCurrentItem(want)
            self.current_page_id = target
            self._loading = False
            self.page_order_changed.emit()
        elif self.topLevelItemCount():
            for i in range(self.topLevelItemCount()):
                got = self._first_page_item(self.topLevelItem(i))
                if got:
                    self.setCurrentItem(got)
                    break

    def _folder_item(self, folder, children, target):
        text = folder["name"]
        item = QTreeWidgetItem([text])
        category_icons.set_item_icon(item, folder=True)
        item.setData(0, Qt.ItemDataRole.UserRole,
                     {"type": "folder", "id": folder["id"], "kind": folder.get("kind"),
                      "cabinet_id": folder.get("cabinet_id")})
        if folder.get("kind") in ("cabinet", "parts_doc"):
            item.setFont(0, theme.cabinet_name_font())
        for p in self.db.list_pages_in(folder["id"]):
            item.addChild(self._page_item(p, target))
        for sub in children.get(folder["id"], []):
            item.addChild(self._folder_item(sub, children, target))
        return item

    def _page_item(self, page, target=None):
        """创建页面节点。选中的处理统一放在 reload() 末尾：
        此时节点还没挂到树上，setCurrentItem 会被 Qt 忽略。"""
        item = QTreeWidgetItem([page["name"]])
        item.setData(0, Qt.ItemDataRole.UserRole, {"type": "page", "id": page["id"]})
        return item

    def _find_page_item(self, page_id, parent=None):
        """按页面 id 找到树中的节点（递归，找不到返回 None）。"""
        if page_id is None:
            return None
        if parent is None:
            for i in range(self.topLevelItemCount()):
                got = self._find_page_item(page_id, self.topLevelItem(i))
                if got is not None:
                    return got
            return None
        d = parent.data(0, Qt.ItemDataRole.UserRole)
        if d and d.get("type") == "page" and d.get("id") == page_id:
            return parent
        for i in range(parent.childCount()):
            got = self._find_page_item(page_id, parent.child(i))
            if got is not None:
                return got
        return None

    def _first_page_item(self, item):
        for i in range(item.childCount()):
            ch = item.child(i)
            d = ch.data(0, Qt.ItemDataRole.UserRole)
            if d and d["type"] == "page":
                return ch
            got = self._first_page_item(ch)
            if got:
                return got
        return None

    def _on_sel(self):
        if self._loading:
            return
        item = self.currentItem()
        if item is None:
            return
        self._last_cross_sel = self._last_block_sel = None
        d = item.data(0, Qt.ItemDataRole.UserRole)
        if d and d["type"] == "cover":
            self.cover_selected.emit()
            return
        if d and d["type"] == "page":
            self.current_page_id = d["id"]
            self.page_selected.emit(d["id"])

    def select_page(self, page_id):
        """切页时让导航回到图纸节点，避免汇总刷新时恢复跨接选中项。"""
        self._last_cross_sel = self._last_block_sel = None
        self.current_page_id = page_id
        if item := self._find_page_item(page_id):
            with QSignalBlocker(self):
                self.setCurrentItem(item)

    def select_cover(self):
        """选中顶部“封面”节点（不触发切页信号）。"""
        if self._cover_item is None:
            return
        self._last_cross_sel = self._last_block_sel = None
        self._loading = True
        self.setCurrentItem(self._cover_item)
        self._loading = False

    def _on_dbl(self, item, col):
        d = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if d and d.get("type") == "cover":
            self.cover_edit_requested.emit()
        elif d and d.get("type") == "page":
            # 双击页面名称 → 只编辑这一页的图框内容（单击仍只切页）
            pid = d.get("id")
            if pid is not None:
                self.page_frame_edit_requested.emit(pid)
        elif d and d.get("type") == "crossref":
            self.cross_ref_jump.emit(d["page_id"], d["name"], d["wire_uid"])
        elif d and d.get("type") == "crossblock":
            self.cross_block_jump.emit(d["page_id"], d["name"])

    def set_cross_refs(self, entries):
        """更新跨接点列表（[{name, page_id, page_name, wire_uid}]）并重建节点。"""
        self._cross_entries = list(entries or [])
        self._rebuild_cross_refs()

    def set_cross_blocks(self, entries):
        """更新跨接块列表（[{name, page_id, page_name, uid, points}]）并重建节点。"""
        self._cross_blocks = list(entries or [])
        self._rebuild_cross_blocks()

    def clear_find_results(self):
        """清除查找的绿色页面标记。"""
        self._find_page_ids = set()
        self._apply_find_pages()

    def set_find_pages(self, page_ids):
        """查找命中所在的页面节点显示为绿色（图中有命中的线）。"""
        self._find_page_ids = {pid for pid in (page_ids or []) if pid is not None}
        self._apply_find_pages()

    def _apply_find_pages(self):
        """把命中页面节点染成绿色；未命中的恢复默认颜色。

        命中页只改前景色，**不改字体**：给节点加粗会让同一个页面名称的
        字形变宽，查找模式里在命中/未命中页之间点击时，导航列表的文字
        看起来就在“跳”。统一用固定字体 + 颜色标记，字距恒定。
        """
        green = QColor(theme.palette(theme.current())["success"])

        def walk(item):
            d = item.data(0, Qt.ItemDataRole.UserRole)
            if d and d.get("type") == "page":
                hit = d.get("id") in self._find_page_ids
                if hit:
                    item.setForeground(0, QBrush(green))
                else:
                    # 清除前景色角色 → 恢复主题默认文字颜色
                    item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
                f = item.font(0)
                f.setBold(False)
                item.setFont(0, f)
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.topLevelItemCount()):
            walk(self.topLevelItem(i))

    def _load_cross_order(self):
        """读取用户手动调整过的跨接点组顺序（工程 settings 持久化）。"""
        try:
            data = json.loads(self.db.get_setting("cross_ref_order") or "[]")
        except (TypeError, ValueError):
            data = []
        if not isinstance(data, list):
            return []
        return [str(n) for n in data if str(n or "").strip()]

    def _ordered_cross_names(self):
        """跨接点组顺序：先按用户手动顺序，再按名称稳定排序补齐新出现的组。"""
        names = []
        for e in self._cross_entries:
            name = e.get("name")
            if name and name not in names:
                names.append(name)
        saved = [n for n in self._cross_order if n in names]
        rest = sorted((n for n in names if n not in saved),
                      key=lambda s: (str(s).lower(), str(s)))
        return saved + rest

    def _move_cross_group(self, name, delta):
        """跨接点组上移 / 下移：只改导航列表先后，绝不移动画布上的任何图元。"""
        order = self._ordered_cross_names()
        if name not in order:
            return
        i = order.index(name)
        j = max(0, min(len(order) - 1, i + delta))
        if i == j:
            return
        order.insert(j, order.pop(i))
        self._cross_order = order
        try:
            self.db.set_setting("cross_ref_order",
                                json.dumps(order, ensure_ascii=False))
        except Exception:
            pass
        self._apply_cross_order()

    def _apply_cross_order(self):
        """原地调整跨接点组的排列（不重建根节点、不触碰画布图元与视图滚动）。"""
        root = None
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            d = it.data(0, Qt.ItemDataRole.UserRole)
            if d and d.get("type") == "crossroot":
                root = it
                break
        if root is None:
            return
        keep_scroll = self.verticalScrollBar().value()
        blocker = QSignalBlocker(self)
        moved = []
        try:
            by_name = {}
            while root.childCount():
                g = root.takeChild(0)
                gd = g.data(0, Qt.ItemDataRole.UserRole) or {}
                by_name[gd.get("name")] = g
            for group_name in self._ordered_cross_names():
                g = by_name.pop(group_name, None)
                if g is not None:
                    root.addChild(g)
            for g in by_name.values():
                root.addChild(g)
            moved = True
        finally:
            blocker.unblock()
        self.verticalScrollBar().setValue(keep_scroll)
        if moved and self._last_cross_sel is not None:
            self._select_cross_ref_item(self._last_cross_sel)

    def _rebuild_cross_refs(self):
        """在导航树顶部重建"跨接点"节点：同名分组，子项注明所在页面。"""
        if not self.show_extras:
            return
        # 记录旧节点展开状态：切页会反复重建，用户手动收起的节点不能被重新展开
        prev_root = None
        prev_groups = {}
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            d = it.data(0, Qt.ItemDataRole.UserRole)
            if d and d.get("type") == "crossroot":
                prev_root = it.isExpanded()
                for j in range(it.childCount()):
                    gp = it.child(j)
                    gd = gp.data(0, Qt.ItemDataRole.UserRole) or {}
                    if gd.get("type") == "crossgroup" and gd.get("name"):
                        prev_groups[gd["name"]] = gp.isExpanded()
                self.takeTopLevelItem(i)
                break
        groups = {}
        for e in self._cross_entries:
            groups.setdefault(e["name"], []).append(e)
        order = self._ordered_cross_names()
        root = QTreeWidgetItem([i18n.trf("跨接点（{n}组）", n=len(order))])
        root.setData(0, Qt.ItemDataRole.UserRole, {"type": "crossroot"})
        f = root.font(0)
        f.setBold(True)
        root.setFont(0, f)
        for name in order:
            # 组内子项按页面 id + 导线 uid 固定排序：切换图纸不会换位
            es = sorted(groups[name],
                        key=lambda e: (e.get("page_id") or 0, str(e.get("wire_uid") or "")))
            g = QTreeWidgetItem([i18n.trf("{name}（{n}处）", name=name, n=len(es))])
            g.setData(0, Qt.ItemDataRole.UserRole, {"type": "crossgroup", "name": name})
            # 同一页面出现多次时才加 #序号 后缀
            page_counts = {}
            for e in es:
                page_counts[e["page_name"]] = page_counts.get(e["page_name"], 0) + 1
            seen = {}
            for e in es:
                pn = e["page_name"]
                seen[pn] = seen.get(pn, 0) + 1
                label = pn if page_counts[pn] == 1 else f"{pn} #{seen[pn]}"
                ch = QTreeWidgetItem([label])
                ch.setData(0, Qt.ItemDataRole.UserRole,
                           {"type": "crossref", "page_id": e["page_id"],
                            "name": name, "wire_uid": e["wire_uid"]})
                g.addChild(ch)
            g.setExpanded(prev_groups.get(name, False))   # 保持用户此前的展开/收起状态
            root.addChild(g)
        self.addTopLevelItem(root)
        # 默认收起：首次构建不自动展开，之后按用户此前的状态恢复
        root.setExpanded(False if prev_root is None else prev_root)
        # 子节点展开状态须在插入树之后设置，否则不生效
        for j in range(root.childCount()):
            ch = root.child(j)
            cd = ch.data(0, Qt.ItemDataRole.UserRole) or {}
            ch.setExpanded(prev_groups.get(cd.get("name"), False))
        # 重建后恢复之前选中的跨接点节点
        if self._last_cross_sel is not None:
            self._select_cross_ref_item(self._last_cross_sel)

    def _rebuild_cross_blocks(self):
        """在导航树顶部重建"跨接块"节点：同名分组，子项列出各页面的块与跨接点。"""
        if not self.show_extras:
            return
        # 记录旧节点展开状态：与跨接点一致，切页重建时不强行展开
        prev_root = None
        prev_groups = {}
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            d = it.data(0, Qt.ItemDataRole.UserRole)
            if d and d.get("type") == "blockroot":
                prev_root = it.isExpanded()
                for j in range(it.childCount()):
                    gp = it.child(j)
                    gd = gp.data(0, Qt.ItemDataRole.UserRole) or {}
                    if gd.get("type") == "blockgroup" and gd.get("name"):
                        prev_groups[gd["name"]] = gp.isExpanded()
                self.takeTopLevelItem(i)
                break
        groups = {}
        order = []
        for e in self._cross_blocks:
            if e["name"] not in groups:
                groups[e["name"]] = []
                order.append(e["name"])
            groups[e["name"]].append(e)
        root = QTreeWidgetItem([i18n.trf("跨接块（{n}组）", n=len(order))])
        root.setData(0, Qt.ItemDataRole.UserRole, {"type": "blockroot"})
        f = root.font(0)
        f.setBold(True)
        root.setFont(0, f)
        for name in order:
            es = groups[name]
            n_pts = max(e.get("points", 2) for e in es)
            g = QTreeWidgetItem([i18n.trf("{name}（{n}块 · {p}点）",
                                          name=name, n=len(es), p=n_pts)])
            g.setData(0, Qt.ItemDataRole.UserRole, {"type": "blockgroup", "name": name})
            for e in es:
                summary = e["summary"] or e["page_name"]
                ch = QTreeWidgetItem([summary])
                ch.setToolTip(0, e["page_name"])
                ch.setData(0, Qt.ItemDataRole.UserRole,
                           {"type": "crossblock", "page_id": e["page_id"], "name": name})
                g.addChild(ch)
            g.setExpanded(prev_groups.get(name, False))
            root.addChild(g)
        self.addTopLevelItem(root)
        root.setExpanded(False if prev_root is None else prev_root)
        for j in range(root.childCount()):
            ch = root.child(j)
            cd = ch.data(0, Qt.ItemDataRole.UserRole) or {}
            ch.setExpanded(prev_groups.get(cd.get("name"), False))
        if self._last_block_sel is not None:
            self._select_block_item(self._last_block_sel)

    def _select_block_item(self, key):
        """按 (page_id, name) 在树中选中对应跨接块节点。"""
        was_loading = self._loading
        self._loading = True
        for i in range(self.topLevelItemCount()):
            root = self.topLevelItem(i)
            d = root.data(0, Qt.ItemDataRole.UserRole)
            if not (d and d.get("type") == "blockroot"):
                continue
            for gi in range(root.childCount()):
                g = root.child(gi)
                for ci in range(g.childCount()):
                    ch = g.child(ci)
                    cd = ch.data(0, Qt.ItemDataRole.UserRole)
                    if cd and cd.get("type") == "crossblock" \
                            and (cd["page_id"], cd["name"]) == key:
                        self.setCurrentItem(ch)
                        self.scrollToItem(ch)
                        break
        self._loading = was_loading

    def select_cross_block(self, page_id, name):
        """外部（跳转后）选中跨接块节点并记住，重建时保持。"""
        self._last_cross_sel = None
        self._last_block_sel = (page_id, name)
        self._select_block_item(self._last_block_sel)

    def _select_cross_ref_item(self, key):
        """按 (page_id, name, wire_uid) 在树中选中对应跨接点节点。"""
        was_loading = self._loading
        self._loading = True
        for i in range(self.topLevelItemCount()):
            root = self.topLevelItem(i)
            d = root.data(0, Qt.ItemDataRole.UserRole)
            if not (d and d.get("type") == "crossroot"):
                continue
            for gi in range(root.childCount()):
                g = root.child(gi)
                for ci in range(g.childCount()):
                    ch = g.child(ci)
                    cd = ch.data(0, Qt.ItemDataRole.UserRole)
                    if cd and (cd["page_id"], cd["name"], cd.get("wire_uid")) == key:
                        self.setCurrentItem(ch)
                        self.scrollToItem(ch)
                        break
        self._loading = was_loading

    def select_cross_ref(self, page_id, name, wire_uid):
        """外部（跳转后）选中跨接点节点并记住，重建时保持。"""
        self._last_block_sel = None
        self._last_cross_sel = (page_id, name, wire_uid)
        self._select_cross_ref_item(self._last_cross_sel)

    def first_page_id(self):
        for i in range(self.topLevelItemCount()):
            got = self._first_page_item(self.topLevelItem(i))
            if got:
                return got.data(0, Qt.ItemDataRole.UserRole)["id"]
        return None

    def _menu(self, pos):
        item = self.itemAt(pos)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        menu = QMenu(self)

        def new_page():
            if data and data["type"] == "folder" and data.get("id") is not None:
                fid = data["id"]
            else:
                folders = [f for f in self.db.list_folders() if f.get("kind") == "cabinet"]
                fid = folders[0]["id"] if folders else None
            if fid is None:
                QMessageBox.information(self, "新建页面", "请先创建柜子（图纸会随柜子自动生成）。")
                return
            n = len(self.db.list_pages_in(fid)) + 1
            name, ok = QInputDialog.getText(
                self, "新建页面", "页面名称:", text=i18n.trf("图纸{n:02d}", n=n))
            if ok and name.strip():
                self.db.create_page(fid, name.strip())
                self.reload()

        if data is None or data["type"] == "folder":
            menu.addAction("新建页面…", new_page)

        if data and data["type"] == "cover":
            menu.addAction("编辑封面信息…", self.cover_edit_requested.emit)
        elif data and data["type"] == "crossgroup":
            # 跨接点组：顺序只由用户手动调整并持久化，切换图纸不重排
            order = self._ordered_cross_names()
            name = data.get("name")
            idx = order.index(name) if name in order else -1
            act_up = menu.addAction("上移", lambda: self._move_cross_group(name, -1))
            act_down = menu.addAction("下移", lambda: self._move_cross_group(name, 1))
            act_up.setEnabled(idx > 0)
            act_down.setEnabled(0 <= idx < len(order) - 1)
        elif data and data["type"] == "page":
            def rename_page():
                name, ok = QInputDialog.getText(self, "重命名页面", "名称:", text=item.text(0))
                if ok and name.strip():
                    self.db.rename_page(data["id"], name.strip())
                    self.reload(data["id"])
            def del_page():
                r = QMessageBox.question(
                    self, "删除页面", i18n.trf("确定删除页面 “{name}”？",
                                              name=item.text(0)))
                if r == QMessageBox.StandardButton.Yes:
                    self.db.delete_page(data["id"])
                    if self.current_page_id == data["id"]:
                        self.current_page_id = None
                    self.reload()
            menu.addSeparator()
            menu.addAction("重命名页面…", rename_page)
            menu.addAction("删除页面", del_page)
        elif data and data["type"] == "folder" and data.get("kind") == "page" and data.get("id") is not None:
            def rename_folder():
                name, ok = QInputDialog.getText(self, "重命名文件夹", "名称:", text=item.text(0))
                if ok and name.strip():
                    self.db.rename_folder(data["id"], name.strip())
                    self.reload()
            menu.addSeparator()
            menu.addAction("重命名文件夹…", rename_folder)
        add_expand_collapse_actions(menu, self)
        menu.exec(self.viewport().mapToGlobal(pos))


class FindWindow(QDialog):
    """查找模式独立窗口：使用只读预览场景显示图纸和查找结果。

    导航中包含命中导线的页面显示为绿色字体，图纸中命中的导线也画成绿色；
    关闭窗口会自动退出查找模式（由主窗口响应 closed 信号）。
    """

    closed = Signal()

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.setWindowTitle("查找")
        self.setModal(False)
        if parent is not None:
            self.resize(max(720, int(parent.width() * 0.78)),
                        max(520, int(parent.height() * 0.82)))
        else:
            self.resize(1100, 720)
        self.page_tree = PageTree(db)
        self.page_tree.show_extras = False   # 只保留页面导航（不显示跨接点/跨接块汇总）
        self.page_tree.reload()
        self.preview_scene = SchematicScene(db=db)
        self.preview_scene.set_read_only(True)
        self.preview_scene.set_mode("find")
        self.view = SchematicView(self.preview_scene)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setProperty("schematicGrip", True)
        split.addWidget(self.page_tree)
        drawing = QWidget(split)
        drawing_layout = QVBoxLayout(drawing)
        drawing_layout.setContentsMargins(0, 0, 0, 0)
        drawing_layout.setSpacing(0)
        self.wire_color_legend = WireColorLegend(columns=4, even_columns=True,
                                                 dark=theme.CANVAS[theme.current()]["dark"], parent=drawing)
        drawing_layout.addWidget(self.wire_color_legend)
        drawing_layout.addWidget(self.view, 1)
        split.addWidget(drawing)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([230, 760])
        remember_splitter(split, "ui/find_split")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)
        act_esc = QAction(self)
        act_esc.setShortcut(QKeySequence("Esc"))
        act_esc.triggered.connect(self.close)
        self.addAction(act_esc)

    def sync_page(self, page_id):
        """主窗口切页后同步左侧导航（保持查找结果与绿色页面标记）。"""
        self.page_tree.reload(page_id)

    def set_find(self, title, page_ids):
        """查找命中：只把页面节点染绿（不再单独列出查找结果）。"""
        self.page_tree.set_find_pages(page_ids)
        self.setWindowTitle(i18n.trf("查找：{title}", title=title))

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)


FRAME_CONTENT_FIELDS = (
    ("project", "工程名称"), ("drawing_name", "图纸名称"),
    ("drawing_no", "图号"), ("company", "单位名称"),
    ("designer", "设计"), ("process", "工艺"),
    ("drafter", "制图"), ("standard", "标准"),
    ("checker", "校对"), ("approver", "批准"),
    ("reviewer", "审核"), ("date", "日期"),
    ("stage", "阶段标记"), ("quantity", "数量"), ("ratio", "比例"),
    ("pages_total", "共（总页数）"), ("page_no", "第（页码）"),
)


class _FrameContentEditor(QWidget):
    """原理图和线束图共用的标题栏内容编辑区。"""

    CLIPBOARD_TYPE = "application/x-orangecircuit-title-block"

    def __init__(self, parent=None, *, compact=False):
        super().__init__(parent)
        grid = QGridLayout(self)
        margin = 6 if compact else 8
        grid.setContentsMargins(margin, margin, margin, margin)
        if compact:
            grid.setVerticalSpacing(3)
            grid.setHorizontalSpacing(6)
        self._edits = {}
        for i, (key, label) in enumerate(FRAME_CONTENT_FIELDS):
            row, col = divmod(i, 2)
            edit = QLineEdit()
            edit.setMinimumWidth(140 if compact else 180)
            if key in ("page_no", "pages_total"):
                edit.setReadOnly(True)
                edit.setToolTip("按图纸列表顺序自动计算")
            self._edits[key] = edit
            grid.addWidget(QLabel(label + ":"), row, col * 2)
            grid.addWidget(edit, row, col * 2 + 1)
        row = (len(FRAME_CONTENT_FIELDS) + 1) // 2
        grid.addWidget(QLabel("更改记录"), row, 0, 1, 4)
        self.change_table = QTableWidget(len(FRAME_CHANGE_ROWS), len(FRAME_CHANGE_COLUMNS))
        self.change_table.setHorizontalHeaderLabels([label for _, label in FRAME_CHANGE_COLUMNS])
        header = self.change_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        row_height = self.change_table.fontMetrics().height() + (5 if compact else 8)
        row_height = max(24 if compact else 28, row_height)
        self.change_table.verticalHeader().setDefaultSectionSize(row_height)
        self.change_table.setFixedHeight(header.sizeHint().height()
                                         + row_height * len(FRAME_CHANGE_ROWS)
                                         + 2 * self.change_table.frameWidth() + 4)
        grid.addWidget(self.change_table, row + 1, 0, 1, 4)
        self.remark_edit = QPlainTextEdit()
        self.remark_edit.setFixedHeight(
            self.remark_edit.fontMetrics().height() * (2 if compact else 3) + 16)
        grid.addWidget(QLabel("备注"), row + 2, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.remark_edit, row + 2, 1, 1, 3)
        actions = QHBoxLayout()
        copy = QPushButton("复制标题栏内容")
        paste = QPushButton("粘贴标题栏内容")
        copy.clicked.connect(self._copy)
        paste.clicked.connect(self._paste)
        actions.addWidget(copy)
        actions.addWidget(paste)
        actions.addStretch()
        grid.addLayout(actions, row + 3, 0, 1, 4)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

    def set_content(self, content):
        content = content or {}
        for key, edit in self._edits.items():
            edit.setText("" if content.get(key) is None else str(content.get(key)))
        for row, keys in enumerate(FRAME_CHANGE_ROWS):
            for col, key in enumerate(keys):
                self.change_table.setItem(row, col, QTableWidgetItem(str(content.get(key) or "")))
        self.remark_edit.setPlainText(str(content.get("title_remark") or ""))

    def content(self):
        result = {key: edit.text().strip() for key, edit in self._edits.items()}
        for row, keys in enumerate(FRAME_CHANGE_ROWS):
            for col, key in enumerate(keys):
                item = self.change_table.item(row, col)
                result[key] = item.text().strip() if item is not None else ""
        result["title_remark"] = self.remark_edit.toPlainText().strip()
        return result

    def _copy(self):
        mime = QMimeData()
        mime.setData(self.CLIPBOARD_TYPE,
                     json.dumps(self.content(), ensure_ascii=False).encode("utf-8"))
        QApplication.clipboard().setMimeData(mime)

    def _paste(self):
        mime = QApplication.clipboard().mimeData()
        if mime is None or not mime.hasFormat(self.CLIPBOARD_TYPE):
            QMessageBox.information(self, i18n.tr("粘贴标题栏内容"),
                                    i18n.tr("请先复制一张图纸的标题栏内容。"))
            return
        try:
            content = json.loads(bytes(mime.data(self.CLIPBOARD_TYPE)))
        except (ValueError, UnicodeError):
            return
        if isinstance(content, dict):
            for key in ("page_no", "pages_total"):
                content[key] = self._edits[key].text()
            self.set_content(content)


class FrameSettingsDialog(QDialog):
    """原理图外框尺寸与各类图纸的逐页标题栏内容。"""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("图框设置")
        self.resize(900, 780)
        self._loading = False
        cfg = db.get_frame_settings()
        cur_w, cur_h = frame_size_px(cfg)

        outer = QVBoxLayout(self)
        # ---------- 图框尺寸（外框固定，不随文字多少变化） ----------
        box_size = QGroupBox("图框尺寸（仅原理图）")
        form = QFormLayout(box_size)
        self.sp_w = QDoubleSpinBox()
        self.sp_w.setRange(20.0, 2000.0)
        self.sp_w.setDecimals(1)
        self.sp_w.setSuffix(" mm")
        self.sp_w.setValue(float(cur_w) / 4.0)
        self.sp_h = QDoubleSpinBox()
        self.sp_h.setRange(20.0, 2000.0)
        self.sp_h.setDecimals(1)
        self.sp_h.setSuffix(" mm")
        self.sp_h.setValue(float(cur_h) / 4.0)
        quick_size = QWidget()
        quick_lay = QHBoxLayout(quick_size)
        quick_lay.setContentsMargins(0, 0, 0, 0)
        quick_lay.setSpacing(6)
        self.quick_size_buttons = {}
        for label, mm_w, mm_h in (("A3", 420.0, 297.0),
                                  ("A4", 297.0, 210.0),
                                  ("A2", 594.0, 420.0),
                                  ("A1", 841.0, 594.0)):
            btn = QPushButton(label)
            btn.setToolTip("%s 横向：%g × %g mm" % (label, mm_w, mm_h))
            btn.setFixedWidth(54)
            btn.clicked.connect(
                lambda _checked=False, w=mm_w, h=mm_h:
                (self.sp_w.setValue(w), self.sp_h.setValue(h)))
            self.quick_size_buttons[label] = btn
            quick_lay.addWidget(btn)
        quick_lay.addStretch(1)
        self.sp_tb_w = QDoubleSpinBox()
        self.sp_tb_w.setRange(60.0, 600.0)
        self.sp_tb_w.setDecimals(1)
        self.sp_tb_w.setSuffix(" mm")
        self.sp_tb_w.setValue(float(cfg.get("tb_w") or 720) / 4.0)
        self.sp_tb_h = QDoubleSpinBox()
        self.sp_tb_h.setRange(40.0, 400.0)
        self.sp_tb_h.setDecimals(1)
        self.sp_tb_h.setSuffix(" mm")
        self.sp_tb_h.setValue(float(cfg.get("tb_h") or 160) / 4.0)
        form.addRow("图框宽度:", self.sp_w)
        form.addRow("图框高度:", self.sp_h)
        form.addRow("快速尺寸:", quick_size)
        form.addRow("标题栏宽度:", self.sp_tb_w)
        form.addRow("标题栏高度:", self.sp_tb_h)
        outer.addWidget(box_size)

        # ---------- 内容：原理图页面 / 线束图页面分开 ----------
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_schematic_tab(), "原理图页面")
        self.tabs.addTab(self._build_harness_tab(), "线束图页面")
        outer.addWidget(self.tabs, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

    # ---------- 原理图页面 ----------
    @staticmethod
    def _scroll_editor(editor):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(editor)
        return scroll

    def _build_schematic_tab(self):
        self._page_contents = {}
        self._page_originals = {}
        self._page_current = None
        tab = QWidget()
        lay = QHBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        self.lst_pages = QListWidget()
        self.lst_pages.setMinimumWidth(230)
        numbers = self.db.schematic_page_numbers()
        for page in self.db.list_all_pages():
            # 「零部件说明」属于柜内零件文档，不是原理图图纸，不进入图框设置
            # （旧工程的该文件夹可能还没有 parts_doc 标记，按名称再兜底一次）
            if page.get("folder_kind") == "parts_doc" \
                    or page.get("folder_name") == PARTS_DOC_FOLDER:
                continue
            pid = page.get("id")
            label = str(page.get("name") or "")
            folder = str(page.get("folder_name") or "").strip()
            if folder:
                label = f"{label}  ·  {folder}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, pid)
            self.lst_pages.addItem(item)
            content = self.db.get_page_frame(pid, numbers=numbers)
            self._page_contents[pid] = content
            self._page_originals[pid] = dict(content)
        self.ed_page = _FrameContentEditor()
        lay.addWidget(self.lst_pages, 0)
        lay.addWidget(self._scroll_editor(self.ed_page), 1)
        self.lst_pages.currentItemChanged.connect(self._on_page_changed)
        if self.lst_pages.count():
            self.lst_pages.setCurrentRow(0)
        else:
            self.ed_page.setEnabled(False)
            self.lst_pages.addItem("（当前工程还没有原理图页面）")
            self.lst_pages.setEnabled(False)
        return tab

    def _on_page_changed(self, current, _previous):
        if self._loading:
            return
        self._store_current_page()
        pid = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self._page_current = pid
        if pid is None:
            return
        self._loading = True
        try:
            self.ed_page.set_content(self._page_contents.get(pid, {}))
        finally:
            self._loading = False

    def _store_current_page(self):
        if self._page_current is not None:
            self._page_contents[self._page_current] = self.ed_page.content()

    def _save_page_contents(self):
        for pid, content in self._page_contents.items():
            if content != self._page_originals.get(pid):
                self.db.save_page_frame(pid, content)

    # ---------- 线束图页面 ----------
    def _read_harness_doc(self):
        try:
            data = json.loads(self.db.get_setting(HARNESS_STATE_KEY) or "{}")
        except (TypeError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _build_harness_tab(self):
        self._harness_contents = {}
        self._harness_originals = {}
        self._harness_current = None
        tab = QWidget()
        lay = QHBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        self.lst_harness = QListWidget()
        self.lst_harness.setMinimumWidth(230)
        legacy = {key: str(self.db.get_frame_settings().get(key) or "")
                  for key in FRAME_CONTENT_KEYS}
        entries = self._read_harness_doc().get("harnesses") or []
        numbers = harness_page_numbers(entries)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            hid = str(entry.get("id") or "")
            item = QListWidgetItem(str(entry.get("name") or "线束"))
            item.setData(Qt.ItemDataRole.UserRole, hid)
            self.lst_harness.addItem(item)
            frame = entry.get("frame") if isinstance(entry.get("frame"), dict) else {}
            content = ({key: str(frame.get(key) or "") for key in FRAME_CONTENT_KEYS}
                       if frame else dict(legacy))
            content.update(numbers[hid])
            self._harness_contents[hid] = content
            self._harness_originals[hid] = dict(content)
        self.ed_harness = _FrameContentEditor()
        lay.addWidget(self.lst_harness, 0)
        lay.addWidget(self._scroll_editor(self.ed_harness), 1)
        self.lst_harness.currentItemChanged.connect(self._on_harness_changed)
        if self.lst_harness.count():
            self.lst_harness.setCurrentRow(0)
        else:
            self.ed_harness.setEnabled(False)
            self.lst_harness.addItem("（当前工程还没有线束图页面）")
            self.lst_harness.setEnabled(False)
        return tab

    def _on_harness_changed(self, current, _previous):
        if self._loading:
            return
        self._store_current_harness()
        hid = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self._harness_current = hid
        if hid is None:
            return
        self._loading = True
        try:
            self.ed_harness.set_content(self._harness_contents.get(hid, {}))
        finally:
            self._loading = False

    def _store_current_harness(self):
        if self._harness_current is not None:
            self._harness_contents[self._harness_current] = self.ed_harness.content()

    def _save_harness_contents(self):
        if not self._harness_contents:
            return
        doc = self._read_harness_doc()
        harnesses = doc.get("harnesses")
        if not isinstance(harnesses, list):
            return
        changed = False
        for entry in harnesses:
            if not isinstance(entry, dict):
                continue
            hid = str(entry.get("id") or "")
            content = self._harness_contents.get(hid)
            if content is None or content == self._harness_originals.get(hid):
                continue
            entry["frame"] = dict(content)
            changed = True
        if changed:
            self.db.set_setting(HARNESS_STATE_KEY,
                                json.dumps(doc, ensure_ascii=False))

    def accept(self):
        self._store_current_page()
        self._store_current_harness()
        self._save_page_contents()
        self._save_harness_contents()
        super().accept()

    def result_cfg(self):
        return {
            "size": "自定义",
            "custom_w": round(self.sp_w.value() * 4.0, 1),
            "custom_h": round(self.sp_h.value() * 4.0, 1),
            "tb_w": round(self.sp_tb_w.value() * 4.0, 1),
            "tb_h": round(self.sp_tb_h.value() * 4.0, 1),
        }


class FrameContentDialog(QDialog):
    """编辑或复制当前页的标题栏内容。"""

    def __init__(self, content, parent=None):
        super().__init__(parent)
        self.setWindowTitle("图框内容（当前页）")
        self.setMinimumWidth(580)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(5)
        self.editor = _FrameContentEditor(compact=True)
        self.editor.set_content(content)
        outer.addWidget(FrameSettingsDialog._scroll_editor(self.editor), 1)
        self.resize(640, 510)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

    def result_cfg(self):
        return self.editor.content()


def edit_arrow_properties(parent, item):
    el = item.element
    dlg = QDialog(parent)
    dlg.setWindowTitle(i18n.tr("箭头属性"))
    form = QFormLayout(dlg)

    color = str(el.get("line_color") or "#212121")
    btn_color = QPushButton()
    btn_color.setFixedHeight(24)

    def paint_color():
        btn_color.setStyleSheet(
            "background-color: %s; border: 1px solid #888; border-radius: 3px;"
            % _display_color(color))
        btn_color.setText(color)

    def choose_color():
        nonlocal color
        c = pick_color_grid(dlg, color, i18n.tr("箭头颜色"))
        if c:
            color = c
            paint_color()

    paint_color()
    btn_color.clicked.connect(choose_color)

    spin_size = QSpinBox()
    spin_size.setRange(3, 80)
    spin_size.setSuffix(" px")
    spin_size.setValue(int(round(float(el.get("head_size") or 10))))

    combo_type = _LineTypeCombo()
    for key, label in WIRE_LINE_TYPES:
        combo_type.addItem(label, key)
    idx = combo_type.findData(str(el.get("line_type") or "solid"))
    if idx >= 0:
        combo_type.setCurrentIndex(idx)
    spacing = _LineSpacingInput()
    spacing.setValue(line_spacing(el.get("line_spacing")))
    spacing.setEnabled(combo_type.currentData() != "solid")
    combo_type.set_spacing(spacing.value())
    combo_type.currentIndexChanged.connect(
        lambda: spacing.setEnabled(combo_type.currentData() != "solid"))
    spacing.valueChanged.connect(combo_type.set_spacing)

    form.addRow(i18n.tr("颜色"), btn_color)
    form.addRow(i18n.tr("大小（箭头）"), spin_size)
    form.addRow(i18n.tr("线型"), combo_type)
    form.addRow(i18n.tr("线型间距"), spacing)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    form.addRow(buttons)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return False
    el["line_color"] = color
    el["head_size"] = float(spin_size.value())
    el["line_type"] = combo_type.currentData() or "solid"
    el["line_spacing"] = spacing.value()
    item.prepareGeometryChange()
    item.update()
    return True


class MainWindow(QMainWindow, ImageAssetLibrary):
    PARTS_PANEL_DEFAULT_WIDTH = 200

    def __init__(self):
        super().__init__()
        self.setProperty("schematicGrips", True)
        self.setWindowIcon(logo_icon())
        self.setAcceptDrops(True)
        self.db = Database()          # 默认内存工程，另存后落盘
        self.current_page_id = None
        self.device_cache = {}
        self.part_cache = {}
        # 端子排放置队列（进入放置模式时构建，退出/切页后清空）
        self._terminal_place_state = None
        self._placing_terminal_point = False
        self._terminal_refresh_pending = False
        # 元件列表中被单击选中（紫色边框）的点位方块
        self._pin_arm_chip = None
        # 画布双击插头/点位 → 元件列表紫色定位（节点或点位方块）及原始颜色
        self._tree_highlight = []
        self._tree_highlight_key = None
        self._tree_highlight_anchor = None
        # 项目累计计时：工作计时按本次运行，总计时写回当前工程 settings。
        self._project_timer_db = None
        self._project_timer_save = QTimer(self)
        self._project_timer_save.setInterval(15000)
        self._project_timer_save.timeout.connect(self._persist_project_timer)
        # 拖动元件时合并刷新，避免每移动一像素就重建元件列表
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(120)
        self._refresh_timer.timeout.connect(self._flush_scene_refresh)

        self.scene = SchematicScene(self, db=self.db)
        self.view = SchematicView(self.scene)
        self.page_tree = PageTree(self.db)
        # 起始页背景图（设置里可自行上传；空 = 使用默认渐变背景）
        self._welcome_bg = str(QSettings().value("ui/welcome_bg", "") or "")
        # 元件列表显示设置（设置窗口可调）：点位图标左侧距离 / 层级缩进
        self._parts_icon_margin = self._int_setting("ui/parts_icon_margin", 10, 0, 60)
        self._parts_indent = self._int_setting(
            _SIDEBAR_TREE_INDENT_KEY, self.page_tree.indentation(), 0, 60)
        self.page_tree.setIndentation(self._parts_indent)
        # 全局字体大小（设置窗口可调，8-24 pt）
        self._font_size = self._int_setting("ui/font_size", 10, 8, 24)
        self.device_list = _PartsTree()
        self.device_list.setObjectName("schematicPartsTree")
        self.device_list.use_sidebar_style()
        self.device_list.left_margin = self._parts_icon_margin
        self.device_list.setIndentation(self._parts_indent)
        self.device_list.setHeaderLabels([i18n.tr("名称"), i18n.tr("零部件名称"),
                                         i18n.tr("零部件型号"), i18n.tr("插头型号"),
                                         i18n.tr("元件备注")])
        parts_header = self.device_list.header()
        parts_header.setObjectName("schematicPartsHeader")
        parts_header.setStretchLastSection(False)
        parts_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        # 只调整显示顺序，让原来保存的列宽继续对应同一列数据。
        parts_header.moveSection(parts_header.visualIndex(4), 2)
        self.device_list.setRootIsDecorated(True)
        self.device_list.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.device_list.setItemDelegate(_PartsHighlightDelegate(self.device_list))
        self.device_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.device_list.setDragEnabled(True)
        self.device_list.setDragDropMode(QTreeWidget.DragDropMode.DragOnly)
        # 记住用户最后选中的柜子：元件列表会被定时刷新清空当前项，
        # 电柜布置入口不能因此误判“未选柜子”。
        self._last_cabinet_id = None
        self.device_list.currentItemChanged.connect(self._remember_cabinet_selection)
        # Undo / Redo（自实现，轻量）
        self._undo_stack = []
        self._redo_stack = []
        self._max_undo = 50
        # 读档视图：非 None 时画布只读（{'archive': 行数据, 'page_id': 原图纸 id}）
        self._archive_view = None
        # 线束导航脏标记：线号变化后按需重建（页签显示时才刷新）
        self._wire_nav_dirty = False
        # 元件交叉引用索引 {component_key: [occurrence, ...]}
        self._cross_ref_index = {}
        self._schematic_clipboard = None
        self._schematic_clipboard_source = None
        self._schematic_paste_count = 0
        self._cut_schematic_parts = []
        self._cut_schematic_wires = []
        # 主题配色（六套）与快捷键均可通过“设置”修改并持久化
        self._theme_key = theme.load_key()
        self._dark = theme.is_dark(self._theme_key)
        self.shortcuts = self._load_shortcuts()

        def _start_drag(_supported):
            item = self.device_list.currentItem()
            if not item:
                return
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if not data:
                return
            if data.get("type") == "part":
                # 零部件本身不允许拖入图纸：只能拖插头 / 端子引脚（点位）
                return
            elif data.get("type") == "connector":
                if data.get("group_only"):
                    return  # 引脚级类别：插头仅分组，需展开后拖单个引脚
                payload = f"conn:{data['part_id']}:{data['connector_id']}"
            elif data.get("type") == "pin":
                # 特殊零部件（控制器/柜子/端子排）：单个引脚点位拖放
                payload = f"pin:{data['part_id']}:{data['connector_id']}:{data['pin_id']}"
            else:
                return
            mime = QMimeData()
            mime.setData(SchematicView._PART_MIME, payload.encode())
            drag = QDrag(self.device_list)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)

        self.device_list.startDrag = _start_drag

        self._build_image_asset_library()

        self.wire_nav = WireNavTree()
        self.wire_nav.wire_edit_requested.connect(self._edit_wire_designation)
        self.wire_nav.wire_find_requested.connect(self._find_wire_by_designation)
        self.wire_nav.wire_delete_requested.connect(self._delete_wire_designation)
        self.wire_nav_search = QLineEdit()
        self.wire_nav_search.setPlaceholderText(i18n.tr("搜索线号"))
        self.wire_nav_search.setClearButtonEnabled(True)
        self.wire_nav_search.textChanged.connect(self.wire_nav.set_filter)
        self.wire_nav_page = QWidget()
        wire_layout = QVBoxLayout(self.wire_nav_page)
        wire_layout.setContentsMargins(0, 4, 0, 0)
        wire_tools, self._wire_browse_buttons = self._tree_browse_row(
            self.wire_nav_search, self.wire_nav, "一键展开", "一键折叠")
        wire_layout.addLayout(wire_tools)
        wire_layout.addWidget(self.wire_nav, 1)

        # 元件交叉引用：选中元件后列出它在其它图纸页的出现处，双击直接跳转
        self.xref_tree = QTreeWidget()
        self.xref_tree.setColumnCount(3)
        self.xref_tree.setHeaderLabels([i18n.tr("图纸页"), i18n.tr("位置"),
                                        i18n.tr("说明")])
        remember_header(self.xref_tree.header(), "ui/xref_header")
        self.xref_tree.setRootIsDecorated(False)
        self.xref_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.xref_tree.itemDoubleClicked.connect(self._on_xref_double_clicked)
        # 交叉引用列表右键：一键展开 / 一键折叠
        self.xref_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.xref_tree.customContextMenuRequested.connect(self._xref_menu)

        self.left_tabs = QTabWidget()
        self.left_tabs.setObjectName("schematicNavigation")
        self.left_tabs.tabBar().setDrawBase(False)
        self.left_tabs.addTab(self.page_tree, "图纸导航")
        self.left_tabs.addTab(self.wire_nav_page, "线束导航")
        self.left_tabs.addTab(self.xref_tree, "交叉引用")
        self.left_tabs.addTab(self.asset_page, "图片素材库")
        # 标签按文字宽度排布，不随左栏拉伸均分（否则每个页签都很宽、不好点）
        self.left_tabs.tabBar().setExpanding(False)
        self.left_tabs.tabBar().setUsesScrollButtons(True)
        self.left_tabs.currentChanged.connect(self._on_left_tab_changed)
        # 图纸导航使用外层的淡色边框，树本身无需再描一层。
        self.page_tree.setObjectName("schematicPageTree")
        self.page_tree.use_sidebar_style()
        self.page_tree.setHeaderHidden(True)

        self.left_split = QSplitter(Qt.Orientation.Vertical)
        self.left_split.setProperty("schematicGrip", True)
        left_top = QWidget()
        lv = QVBoxLayout(left_top)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.left_tabs)
        left_top.setMinimumWidth(self.PARTS_PANEL_DEFAULT_WIDTH)
        left_bottom = QFrame()
        left_bottom.setObjectName("schematicPartsPanel")
        lb = QVBoxLayout(left_bottom)
        lb.setContentsMargins(0, 0, 0, 4)
        lb.setSpacing(0)
        controls = QWidget()
        controls.setObjectName("schematicPartsControls")
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(6, 3, 6, 3)
        controls_layout.setSpacing(2)
        title = QLabel(i18n.tr("元件列表"))
        title.setProperty("sidebarHeading", True)
        controls_layout.addWidget(title)
        self.parts_search = QLineEdit()
        self.parts_search.setProperty("compactSidebar", True)
        self.parts_search.setPlaceholderText("搜索元件、型号或备注")
        self.parts_search.setClearButtonEnabled(True)
        part_tools, self._parts_browse_buttons = self._tree_browse_row(
            self.parts_search, self.device_list, "展开全部元件", "折叠元件列表")
        part_tools.setContentsMargins(0, 0, 0, 0)
        controls_layout.addLayout(part_tools)
        self.parts_placement_filter = QComboBox(controls)
        self.parts_placement_filter.setProperty("compactSidebar", True)
        self.parts_placement_filter.addItem(i18n.tr("全部元件"), False)
        self.parts_placement_filter.addItem(i18n.tr("未放置"), True)
        controls_layout.addWidget(self.parts_placement_filter)
        lb.addWidget(controls)
        divider = QWidget()
        divider.setObjectName("schematicPartsDivider")
        divider.setFixedHeight(1)
        lb.addWidget(divider)
        self.parts_no_matches = QLabel("没有匹配的元件")
        self.parts_no_matches.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.parts_no_matches.hide()
        lb.addWidget(self.parts_no_matches)
        self._parts_browse_expanded = None
        self._parts_filter_timer = QTimer(self)
        self._parts_filter_timer.setSingleShot(True)
        self._parts_filter_timer.setInterval(120)
        self._parts_filter_timer.timeout.connect(self._apply_parts_filter)
        self.parts_search.textChanged.connect(lambda *_: self._parts_filter_timer.start())
        self.parts_placement_filter.currentIndexChanged.connect(self._apply_parts_filter)
        lb.addWidget(self.device_list)
        left_bottom.setMinimumWidth(self.PARTS_PANEL_DEFAULT_WIDTH)
        self.left_split.addWidget(left_top)
        self.left_split.addWidget(left_bottom)
        self.left_split.setStretchFactor(0, 1)
        self.left_split.setStretchFactor(1, 1)

        main_split = QSplitter(Qt.Orientation.Horizontal)
        main_split.setProperty("schematicGrip", True)
        main_split.addWidget(self.left_split)
        # 中央区域：初始页面（新建/打开图纸）↔ 图纸画布 切换
        self.center_stack = QStackedWidget()
        self.center_stack.addWidget(self._build_welcome())   # index 0：初始页面
        self.center_stack.addWidget(self.view)               # index 1：图纸画布
        # index 2：项目封面（图纸导航顶部的「封面」节点）
        self.cover_page = CoverPage()
        self.center_stack.addWidget(self.cover_page)
        main_split.addWidget(self.center_stack)
        main_split.setStretchFactor(0, 0)
        main_split.setStretchFactor(1, 1)
        main_split.setSizes([self.PARTS_PANEL_DEFAULT_WIDTH, 1020])
        self.left_split.setSizes([240, 420])
        self.main_split = main_split
        self.setCentralWidget(main_split)
        # 布局尺寸实时保存：拖动分隔条 / 调整列宽后写入 QSettings，下次启动恢复
        self._device_cols = None
        self._device_header = None
        self._layout_saved = False
        self._restore_ui_layout()
        self.main_split.splitterMoved.connect(self._save_ui_layout)
        self.left_split.splitterMoved.connect(self._save_ui_layout)
        self.device_list.header().sectionResized.connect(self._save_device_cols)
        # 查找模式独立窗口（懒创建）
        self._find_win = None
        # 线束图独立窗口（懒创建）
        self._harness_win = None
        # 线束窗口打开期间的原理图 UI 锁定状态（[(对象, 原 enabled), ...]）
        self._schematic_lock_state = []
        # 柜内布局 / 柜位孔图独立窗口（懒创建）
        self._layout_win = None
        self._hole_win = None
        # 查找命中的导线按页面保存：{page_id: {wire_uid, ...}}，切页时按页重放绿色点画线
        self._find_highlight = {}
        self._find_branch_highlight = {}
        self._find_unannotated = False
        self._find_branch_focus = None
        # 断开跨页导线前捕获的网络线号与其它页面导线（供分段重设弹窗使用）
        self._pending_split_network = None

        # 右侧：设备库停靠面板（按类型分类 + 预览）
        self.dock_lib = QDockWidget("设备库", self)
        self.dock_lib.setObjectName("dock_lib")
        # 不再显示 dock 自带的灰色标题条（面板内部已有「设备库」标题）；
        # 用空标题栏控件彻底去掉那条灰带，而不是只把文字清空。
        self.dock_lib.setTitleBarWidget(QWidget(self.dock_lib))
        # 设备库面板固定常驻：去掉关闭 / 浮动能力，避免被叉掉后消失
        self.dock_lib.setFeatures(
            QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self.lib_panel = LibraryPanel(self.db, self.scene)
        self.lib_panel.called_devices_synced.connect(self._refresh_called_device_views)
        self.dock_lib.setWidget(self.lib_panel)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_lib)

        # 启动进入欢迎页：只显示主页面，隐藏左右侧边面板（打开图纸进画布时再恢复）
        self.left_split.setVisible(False)
        self.dock_lib.setVisible(False)

        self._build_menus()
        self._build_toolbar()
        # 操作栏编辑态（默认关闭：常规绘图时工具栏条目不可误拖动）
        self._toolbar_edit_on = False
        self._toolbar_edit_snapshot = {}
        self._toolbar_edit_panel = None
        self._toolbar_edit_new_actions = []
        self._sep_ghost = None            # 编辑态拖动“竖线拖柄”时的跟随预览
        self._sep_ghost_offset = QPoint(4, 14)
        self._restore_default_wire_style()
        self._build_wire_toolbar()
        self.toolbar_separator = QToolBar(self)
        self.toolbar_separator.setObjectName("mainToolbarSeparator")
        self.toolbar_separator.setAllowedAreas(Qt.ToolBarArea.TopToolBarArea)
        self.toolbar_separator.setMovable(False)
        self.toolbar_separator.setFloatable(False)
        self.toolbar_separator.setFixedHeight(1)
        self.toolbar_separator.toggleViewAction().setVisible(False)
        self._restore_toolbar_state()
        # 工具栏浮动/停靠时立即记录位置；同一行内拖动在关闭软件时统一保存
        for tb in (self.main_toolbar, self.main_toolbar_row2, self.wire_toolbar):
            tb.topLevelChanged.connect(self._save_toolbar_state)
            tb.order_changed.connect(self._save_toolbar_order)
        # 条目级顺序：在位置恢复之后应用，避免被 saveState 覆盖
        self._apply_saved_toolbar_orders()
        self._connect()
        self._load_canvas_settings()
        self._apply_theme(self._theme_key, persist=False)
        self._apply_shortcuts()
        # 启动时按已保存字号应用一次（不重复持久化）
        self._apply_font_size(self._font_size, persist=False)
        # 右下角工作计时：本次运行持续计时，不受窗口焦点影响
        self.work_timer_label = work_timer.attach_to_statusbar(self.statusBar())
        self._set_work_timer_enabled(
            QSettings().value(work_timer.ENABLED_KEY, True, type=bool), persist=False)
        self._sync_divider_button()
        self.resize(1440, 880)
        geometry = QSettings().value("ui/main_window_geometry", type=QByteArray)
        if isinstance(geometry, QByteArray) and not geometry.isEmpty():
            self.restoreGeometry(geometry)
        # 启动时扫描一次本地图库文件夹：手动放入 / 删除的文件即刻同步
        warmup_gallery()
        # 启动进入起始页：新建工程文件，或双击打开历史工程文件
        self._after_db_change()

    def _tree_browse_row(self, search, tree, expand_tip, collapse_tip):
        row = QHBoxLayout()
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(4)
        row.addWidget(search, 1)
        buttons = {}
        compact = tree is self.device_list
        prefix = "sidebar" if compact else "tree"
        if compact:
            row.setSpacing(2)
        for kind, tip, slot in ((f"{prefix}_expand", expand_tip, tree.expandAll),
                                (f"{prefix}_collapse", collapse_tip, tree.collapseAll)):
            button = QToolButton()
            button.setAutoRaise(True)
            side = 16 if compact else 20
            button.setIconSize(QSize(side, side))
            if compact:
                button.setFixedSize(23, 23)
            button.setIcon(self._tool_icon(kind))
            button.setToolTip(i18n.tr(tip))
            button.setAccessibleName(i18n.tr(tip))
            button.clicked.connect(slot)
            row.addWidget(button)
            buttons[kind] = button
        return row, buttons

    # ---------- 初始页面 ----------
    def _build_welcome(self):
        """起始页：渐变背景 + 品牌介绍卡片 + 最近工程列表。"""
        page = _WelcomeBackground(self)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(40, 32, 40, 32)
        outer.addStretch(1)

        card = QFrame()
        card.setObjectName("welcomeCard")
        card.setMinimumWidth(620)
        card.setMaximumWidth(860)
        self._welcome_card = card
        cl = QVBoxLayout(card)
        cl.setContentsMargins(36, 30, 36, 26)
        cl.setSpacing(14)

        badge = QLabel()
        badge.setObjectName("welcomeLogo")
        badge.setFixedSize(54, 54)
        badge.setPixmap(logo_pixmap(54))
        badge.setScaledContents(True)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("OrangeCircuit")
        title.setObjectName("welcomeTitle")
        sub = QLabel("电气原理图设计 · 线束与跨接管理")
        sub.setObjectName("welcomeSub")
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(title)
        tcol.addWidget(sub)
        head.addLayout(tcol, 1)
        cl.addLayout(head)

        accent = QFrame()
        accent.setObjectName("welcomeAccent")
        accent.setFixedHeight(2)
        cl.addWidget(accent)

        hint = QLabel("最近工程")
        hint.setObjectName("welcomeHint")
        cl.addWidget(hint)

        self.welcome_list = QListWidget()
        self.welcome_list.setObjectName("welcomeList")
        self.welcome_list.setAlternatingRowColors(False)
        self.welcome_list.setSpacing(4)
        self.welcome_list.setMinimumHeight(230)
        self.welcome_list.itemDoubleClicked.connect(
            lambda it: self._welcome_open(it.data(Qt.ItemDataRole.UserRole)))
        self.welcome_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.welcome_list.customContextMenuRequested.connect(self._welcome_menu)
        # Delete 键移除所选历史记录（只删记录，不删文件）
        act_rm = QAction("从历史记录移除", self.welcome_list)
        act_rm.setShortcut(QKeySequence("Delete"))
        act_rm.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        act_rm.triggered.connect(self._remove_selected_recent)
        self.welcome_list.addAction(act_rm)
        cl.addWidget(self.welcome_list, 1)

        row = QHBoxLayout()
        row.setSpacing(10)
        b_new = QPushButton("+  新建工程")
        b_new.setObjectName("welcomePrimary")
        b_new.setMinimumHeight(40)
        b_new.setMinimumWidth(150)
        b_new.clicked.connect(self.action_new)
        # 打开列表中选中的工程（先选择，再打开）
        b_open_sel = QPushButton("打开工程")
        b_open_sel.setObjectName("welcomeSecondary")
        b_open_sel.setMinimumHeight(40)
        b_open_sel.setMinimumWidth(110)
        b_open_sel.setToolTip("打开上方列表中选中的工程（也可双击列表项）")
        b_open_sel.clicked.connect(self._welcome_open_selected)
        # 浏览其它工程文件
        b_open = QPushButton("打开其他工程…")
        b_open.setObjectName("welcomeSecondary")
        b_open.setMinimumHeight(40)
        b_open.setMinimumWidth(140)
        b_open.clicked.connect(self.action_open)
        self.b_remove_recent = QPushButton("移除所选")
        self.b_remove_recent.setObjectName("welcomeLink")
        self.b_remove_recent.setToolTip("只从历史列表移除，不会删除工程文件；文件请在资源管理器中手动删除")
        self.b_remove_recent.clicked.connect(self._remove_selected_recent)
        self.b_clear_recent = QPushButton("清空历史")
        self.b_clear_recent.setObjectName("welcomeLink")
        self.b_clear_recent.setToolTip("只清空历史列表，不会删除任何工程文件")
        self.b_clear_recent.clicked.connect(self._clear_recent)
        row.addWidget(b_new)
        row.addWidget(b_open_sel)
        row.addWidget(b_open)
        row.addStretch(1)
        row.addWidget(self.b_remove_recent)
        row.addWidget(self.b_clear_recent)
        cl.addLayout(row)

        foot = QLabel("支持多页图纸、跨页跨接、图框自定义与 PDF 导出")
        foot.setObjectName("welcomeFoot")
        foot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(foot)

        outer.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(2)
        self._style_welcome()
        return page

    def _style_welcome(self):
        """起始页配色：随程序底色（白色/黑色）切换。"""
        if not hasattr(self, "_welcome_card"):
            return
        dark = getattr(self, "_dark", False)
        if dark:
            tcol, scol, hintc, footc = "#f2f4f8", "#a9b3c1", "#9aa4b2", "#7f8894"
            primary = ("QFrame#welcomeCard QPushButton#welcomePrimary"
                       "{background:#ffe3cf;color:#b24610;"
                       "border:none;border-radius:8px;font-size:14px;font-weight:600;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:hover"
                       "{background:#ffd5b5;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:pressed"
                       "{background:#ffc9a0;}")
            secondary = ("QFrame#welcomeCard QPushButton#welcomeSecondary"
                         "{background:transparent;color:#e8e8e8;"
                         "border:1px solid rgba(255,255,255,0.25);border-radius:8px;"
                         "font-size:14px;}"
                         "QFrame#welcomeCard QPushButton#welcomeSecondary:hover"
                         "{border-color:#e0611c;color:#ffb27a;}")
            item = ("QListWidget#welcomeList{background:transparent;border:none;"
                    "outline:none;}"
                    "QListWidget#welcomeList::item{background:transparent;border:none;"
                    "padding:8px 6px;}"
                    "QListWidget#welcomeList::item:hover{"
                    "background:rgba(255,255,255,0.06);color:#ffb27a;"
                    "border-radius:8px;}"
                    "QListWidget#welcomeList::item:selected{"
                    "background:rgba(224,97,28,0.28);color:#ffb27a;"
                    "border-radius:8px;}")
        else:
            tcol, scol, hintc, footc = "#1b2430", "#5b6675", "#78828f", "#98a1ad"
            primary = ("QFrame#welcomeCard QPushButton#welcomePrimary"
                       "{background:#ffe3cf;color:#b24610;"
                       "border:none;border-radius:8px;font-size:14px;font-weight:600;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:hover"
                       "{background:#ffd5b5;}"
                       "QFrame#welcomeCard QPushButton#welcomePrimary:pressed"
                       "{background:#ffc9a0;}")
            secondary = ("QFrame#welcomeCard QPushButton#welcomeSecondary"
                         "{background:transparent;color:#1b2430;"
                         "border:1px solid rgba(20,40,70,0.22);border-radius:8px;"
                         "font-size:14px;}"
                         "QFrame#welcomeCard QPushButton#welcomeSecondary:hover"
                         "{border-color:#e0611c;color:#c24f12;}")
            item = ("QListWidget#welcomeList{background:transparent;border:none;outline:none;}"
                    "QListWidget#welcomeList::item{background:transparent;border:none;"
                    "padding:8px 6px;}"
                    "QListWidget#welcomeList::item:hover{"
                    "background:rgba(224,97,28,0.10);color:#c24f12;"
                    "border-radius:8px;}"
                    "QListWidget#welcomeList::item:selected{"
                    "background:#ffe3cf;color:#b24610;"
                    "border-radius:8px;}")
        # 文字下方不加底色：卡片与列表都透明，直接显示起始页背景（含自定义背景图）
        self._welcome_card.setStyleSheet(
            "QFrame#welcomeCard{background:transparent;border:none;}"
            # 卡片内所有子控件透明底色：文字/最近工程行不再盖住自定义背景图
            "QFrame#welcomeCard QLabel, QFrame#welcomeCard QWidget,"
            "QFrame#welcomeCard QListWidget{background:transparent;}"
            f"QLabel#welcomeLogo{{background:transparent;border:none;}}"
            f"QLabel#welcomeTitle{{color:{tcol};font-size:26px;font-weight:700;}}"
            f"QLabel#welcomeSub{{color:{scol};font-size:13px;}}"
            f"QLabel#welcomeHint{{color:{hintc};font-size:12px;font-weight:600;}}"
            f"QLabel#welcomeFoot{{color:{footc};font-size:11px;}}"
            f"QFrame#welcomeAccent{{border:none;background:qlineargradient("
            f"x1:0,y1:0,x2:1,y2:0,stop:0 #e0611c,"
            f"stop:0.55 rgba(224,97,28,0.28),stop:1 rgba(224,97,28,0.02));}}"
            f"QPushButton#welcomeLink{{background:transparent;border:none;"
            f"color:{scol};font-size:12px;}}"
            + primary + secondary + item)
        self.welcome_list.viewport().update()

    def _show_welcome(self):
        self._save_ui_layout()
        self._welcome_reload()
        self.center_stack.setCurrentIndex(0)
        # 欢迎页只显示主页面，隐藏左右侧边面板
        self.left_split.setVisible(False)
        self.dock_lib.setVisible(False)
        self._update_project_only_entries()

    def _show_project_panels(self):
        was_hidden = self.left_split.isHidden()
        self.left_split.show()
        self.dock_lib.show()
        self._update_project_only_entries()
        if was_hidden and self._layout_saved:
            QTimer.singleShot(0, self._restore_visible_panel_sizes)

    def _restore_visible_panel_sizes(self):
        if self.left_split.isHidden() or not self._layout_saved:
            return
        settings = QSettings()
        dock_width = settings.value("ui/library_dock_width", 0, type=int)
        if dock_width > 0:
            self.resizeDocks([self.dock_lib], [dock_width], Qt.Orientation.Horizontal)
        self.layout().activate()
        for splitter, extent, key in (
                (self.main_split, self.main_split.width(), "ui/main_split_sizes"),
                (self.left_split, self.left_split.height(), "ui/left_split_sizes")):
            sizes = self._parse_cols(settings.value(key))
            if sizes and len(sizes) == 2 and all(sizes) and extent > 0:
                splitter.setSizes([sizes[0], max(1, extent - splitter.handleWidth() - sizes[0])])

    def _welcome_reload(self):
        """起始页列出历史工程文件（双击直接打开并进入编辑器）。"""
        self.welcome_list.clear()
        files = [p for p in self._recent_files() if os.path.exists(p)]
        for p in files:
            it = QListWidgetItem()
            it.setToolTip(p)
            it.setData(Qt.ItemDataRole.UserRole, p)
            it.setSizeHint(QSize(0, 48))
            self.welcome_list.addItem(it)
            self.welcome_list.setItemWidget(it, self._recent_item_widget(p))
        if not files:
            hint = QListWidgetItem("还没有历史工程，点击下方“新建工程”开始")
            hint.setFlags(hint.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.welcome_list.addItem(hint)

    def _recent_item_widget(self, path):
        """最近工程条目：文件名 + 路径两行，带文件图标。"""
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(2, 2, 2, 2)
        h.setSpacing(10)
        icon = QLabel()
        icon.setFixedSize(26, 26)
        icon.setPixmap(theme.file_icon(22).pixmap(22, 22))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        name = QLabel(os.path.basename(path))
        name.setStyleSheet("font-size:13px;font-weight:600;background:transparent;")
        sub = QLabel(path)
        sub.setStyleSheet("font-size:11px;color:palette(mid);background:transparent;")
        col.addWidget(name)
        col.addWidget(sub)
        h.addLayout(col, 1)
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return row

    def _welcome_open(self, path):
        """双击历史工程文件：打开该工程并进入编辑器。"""
        if not path:
            return
        if not os.path.exists(path):
            QMessageBox.warning(self, "文件不存在",
                                i18n.trf("找不到工程文件：\n{path}", path=path))
            QSettings().setValue(
                "recent_files", [p for p in self._recent_files() if p != path])
            self._rebuild_recent_menu()
            self._welcome_reload()
            return
        if not self._confirm_discard():
            return
        try:
            db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "打开失败", str(e))
            return
        self.db = db
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    def _welcome_open_selected(self):
        """起始页「打开工程」：打开列表中当前选中的历史工程。"""
        item = self.welcome_list.currentItem()
        path = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not path:
            self.statusBar().showMessage(i18n.tr("请先在历史列表中选择一个工程（也可直接双击打开）"), 4000)
            return
        self._welcome_open(path)

    def _welcome_menu(self, pos):
        """起始页历史记录右键：移除所选 / 清空历史（均不删除文件）。"""
        item = self.welcome_list.itemAt(pos)
        menu = QMenu(self)
        if item is not None and item.data(Qt.ItemDataRole.UserRole):
            menu.addAction("从历史记录移除", self._remove_selected_recent)
        menu.addAction("清空历史记录（不删除文件）", self._clear_recent)
        menu.exec(self.welcome_list.viewport().mapToGlobal(pos))

    def _remove_selected_recent(self):
        """移除当前选中的历史记录条目；磁盘上的工程文件保持不动。"""
        item = self.welcome_list.currentItem()
        path = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not path:
            return
        QSettings().setValue(
            "recent_files", [p for p in self._recent_files() if p != path])
        self._rebuild_recent_menu()
        self._welcome_reload()

    def _enter_project(self):
        """进入当前工程编辑器：有图纸则打开第一页，无图纸则停留空画布。

        每次打开 / 新建工程先显示项目封面（图纸导航顶部的「封面」节点）。
        """
        self._start_project_timer()
        db = self.db
        if db.called_device_ids():
            QTimer.singleShot(0, lambda: self._offer_called_device_sync(db))
        pid = self.page_tree.first_page_id()
        if pid is not None:
            self._switch_page(pid)
            self._show_cover()
            return
        self.current_page_id = None
        self.scene.page_id = None
        self.scene.set_page_name("")
        self.scene.load_elements([], self._resolve_part)
        self.center_stack.setCurrentIndex(1)
        self._show_project_panels()
        self._update_title()
        self._show_cover()
        self.statusBar().showMessage(
            "工程已打开：在左侧“图纸导航”中右键柜子即可新建页面", 8000)

    def _offer_called_device_sync(self, db):
        if self.db is db and confirm_called_device_sync(self, db, on_open=True):
            self._refresh_called_device_views()

    def _refresh_called_device_views(self):
        self._on_library_changed()
        for dialog in self.findChildren(DeviceLibraryDialog):
            if dialog.isVisible() and dialog.db is self.db and dialog is not self.sender():
                dialog.refresh_list(preserve_expansion=True)

    def _set_work_timer_enabled(self, enabled, *, persist=True):
        self._work_timer_enabled = enabled
        work_timer.set_session_enabled(enabled)
        if enabled:
            if self.center_stack.currentIndex() > 0:
                self._start_project_timer()
            self._project_timer_save.start()
        else:
            self._finish_project_timer()
            self._project_timer_save.stop()
        self.work_timer_label.set_running(enabled)
        if persist:
            QSettings().setValue(work_timer.ENABLED_KEY, enabled)

    def _start_project_timer(self):
        """为当前工程恢复累计总时长；切换工程前先把旧工程时长落盘。"""
        if not self._work_timer_enabled:
            return
        if self._project_timer_db is self.db and work_timer.project_timer_active():
            return
        self._finish_project_timer()
        total = 0
        try:
            total = int(self.db.get_setting("project_total_seconds", 0) or 0)
        except (TypeError, ValueError, AttributeError):
            total = 0
        self._project_timer_db = self.db
        work_timer.start_project(total)
        if self.work_timer_label is not None:
            self.work_timer_label.refresh()

    def _persist_project_timer(self):
        """把当前工程累计秒数写回工程文件。"""
        if self._project_timer_db is None or not work_timer.project_timer_active():
            return
        try:
            self._project_timer_db.set_setting(
                "project_total_seconds", work_timer.project_elapsed_seconds())
        except (RuntimeError, AttributeError, ValueError):
            pass

    def _finish_project_timer(self):
        """停止当前工程累计计时并保存总时长。"""
        if self._project_timer_db is None:
            return
        total = work_timer.stop_project()
        try:
            self._project_timer_db.set_setting("project_total_seconds", total)
        except (RuntimeError, AttributeError, ValueError):
            pass
        self._project_timer_db = None
        if self.work_timer_label is not None:
            self.work_timer_label.refresh()

    # ---------- 项目封面 ----------
    def _cover_fields(self, legacy_frame):
        try:
            saved = json.loads(self.db.get_setting(COVER_INFO_KEY) or "{}")
        except (TypeError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        defaults = {
            "project": legacy_frame.get("project") or "",
            "drawing_no": legacy_frame.get("drawing_no") or "",
            "designer": legacy_frame.get("designer") or "",
            "checker": legacy_frame.get("reviewer") or legacy_frame.get("checker") or "",
            "date": legacy_frame.get("date") or time.strftime("%Y-%m-%d"),
            "company": legacy_frame.get("company") or "",
        }
        fields = {key: str(saved.get(key, defaults.get(key, "")) or "")
                  for key, _ in (*COVER_FIELDS, *COVER_COMPANY_FIELDS)}
        fields["company_logo"] = str(saved.get("company_logo") or "")
        return fields

    def _edit_cover_info(self):
        if self.db is None:
            return
        dlg = CoverInfoDialog(self._cover_fields(self.db.frame_cfg_for_page(self.current_page_id)),
                              self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.set_setting(COVER_INFO_KEY, json.dumps(dlg.result_fields(), ensure_ascii=False))
            self._refresh_cover()

    def _refresh_cover(self):
        """读取封面字段和工程文件名。"""
        cover = getattr(self, "cover_page", None)
        if cover is None:
            return
        info = {}
        path = None
        if self.db is not None:
            info = self._cover_fields(self.db.frame_cfg_for_page(self.current_page_id))
            path = self.db.path
        info["file"] = os.path.basename(path) if path else i18n.tr("（尚未保存为文件）")
        cover.set_info(info)

    def _show_cover(self):
        """显示项目封面（不改变当前页，返回画布时仍停在原页）。"""
        if self.db is None:
            return
        self._save_current_page()
        self._refresh_cover()
        self.center_stack.setCurrentIndex(2)
        self._show_project_panels()
        self.page_tree.select_cover()
        self.statusBar().showMessage(
            i18n.tr("项目封面：双击「封面」或右键「编辑封面信息…」可修改项目信息"), 6000)

    # ---------- 零部件排列 ----------
    def _align_parts(self, kind):
        if not self.scene.align_selected(kind):
            QMessageBox.information(self, "排列", "请先按住 Ctrl 多选至少两个零部件。")

    def _sync_align_buttons(self):
        n = len(self.scene.selected_devices_in_order())
        for b in self._align_btn_objs:
            b.setEnabled(n >= 2)

    # ---------- UI 构建 ----------
    def _build_menus(self):
        from .project_recovery import ProjectRecovery
        from .library_maintenance import organize
        from .production import deliver
        self.recovery = ProjectRecovery(self)
        self._menu_actions = []
        mb = self.menuBar()
        mb.setObjectName("schematicMenuBar")
        m_file = mb.addMenu("文件")
        self._add(m_file, "新建工程…", self.action_new, QKeySequence.StandardKey.New)
        self._add(m_file, "打开工程…", self.action_open, QKeySequence.StandardKey.Open)
        self._add(m_file, "打开参考文件…", self.action_open_reference)
        self._add(m_file, "保存", self.action_save, QKeySequence.StandardKey.Save)
        self._add(m_file, "另存为…", self.action_save_as, QKeySequence.StandardKey.SaveAs)
        self._add(m_file, "从自动备份恢复…", self.recovery.browse)
        m_file.addSeparator()
        # 正式版图纸：发布 = 把当前图纸存为正式版，查阅 = 只读查看
        self.act_archive_page = self._add(
            m_file, "发布图纸为正式版…", self.action_archive_page)
        self.m_archive = m_file.addMenu("查阅正式版图纸")
        self.m_archive.aboutToShow.connect(self._rebuild_archive_menu)
        from .archive_dialog import remove_archives
        self._add(m_file, "删除正式版图纸…", lambda: remove_archives(self))
        self.act_archive_overwrite = self._add(
            m_file, "将旧版单页快照覆盖当前图纸…", self.action_archive_overwrite)
        self.act_archive_close = self._add(
            m_file, "关闭查阅（返回当前图纸）", self.action_close_archive)
        self.act_archive_overwrite.setEnabled(False)
        self.act_archive_close.setEnabled(False)
        self.m_recent = m_file.addMenu("最近打开")
        m_file.addSeparator()
        self._add(m_file, "关闭当前工程（返回起始页）", self.action_close_project)
        m_file.addSeparator()
        self._add(m_file, "导出 PDF…", self.action_export_pdf)
        self._add(m_file, "导出 DXF…", self.action_export_dxf)
        self._add(m_file, "导出零部件 BOM…", self.action_export_bom)
        self.act_production = self._add(m_file, "一键生成生产资料…", lambda: deliver(self))
        m_file.addSeparator()
        self._add(m_file, "退出", self.close)
        self._rebuild_recent_menu()

        m_edit = mb.addMenu("编辑")
        self.act_undo = self._add(m_edit, "撤销", self._undo, QKeySequence.StandardKey.Undo)
        self.act_redo = self._add(m_edit, "重做", self._redo, QKeySequence.StandardKey.Redo)
        # 同时挂到主窗口上（WindowShortcut），保证画布/元件列表/对话框关闭后都能触发；
        # 只挂在菜单里时，焦点丢失（如查找框关闭后 focusWidget 为空）快捷键会失效。
        for act in (self.act_undo, self.act_redo):
            act.setIconVisibleInMenu(False)
            act.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            self.addAction(act)
        m_edit.addSeparator()
        self._add(m_edit, "复制线束、图形和文字", self._copy_schematic_selection,
                  QKeySequence("Ctrl+C"))
        cut = self._add(m_edit, "剪切图元", self._cut_schematic_selection, QKeySequence("Ctrl+X"))
        cut.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.view.addAction(cut)
        self._add(m_edit, "粘贴", self._paste_schematic_selection,
                  QKeySequence("Ctrl+V"))

        m_view = mb.addMenu("视图")
        m_view.setProperty("menuIndicatorInPadding", True)
        self.act_zoom_in = self._add(m_view, "放大", lambda: self.view.scale(1.2, 1.2))
        self.act_zoom_out = self._add(m_view, "缩小",
                                      lambda: self.view.scale(1 / 1.2, 1 / 1.2))
        self.act_fit = self._add(m_view, "适应窗口", self.action_fit)
        m_view.addSeparator()
        self.act_toolbar_edit = QAction("操作栏编辑", self)
        self.act_toolbar_edit.setCheckable(True)
        self.act_toolbar_edit.setToolTip(
            "进入操作栏布局编辑：拖动图标调整位置，落点即插入位置；"
            "可拖动竖线插入功能分区，完成后保存并退出")
        self.act_toolbar_edit.toggled.connect(self._toggle_toolbar_edit)
        m_view.addAction(self.act_toolbar_edit)
        m_sheet = mb.addMenu("图纸")
        self._add(m_sheet, "图框设置…", self.action_frame_settings)
        self._add(m_sheet, "柜子管理…", self.action_cabinets)
        self._add(m_sheet, "添加分界线…", self.action_add_divider)
        m_sheet.addSeparator()
        self.act_erc = self._add(m_sheet, "电气规则检查…", self.action_erc)
        self.act_health = self._add(m_sheet, "一键工程体检…", lambda: self.action_erc(health=True))
        self._add(m_sheet, "导出 BOM…", self.action_export_bom)

        m_gallery = mb.addMenu("图库")
        self._add(m_gallery, "打开图库…", self.action_gallery)
        self._add(m_gallery, "从本地导入图库…", self.action_gallery_import)
        self._add(m_gallery, "共享图库（在线）…", self.action_online_gallery)

        m_lib = mb.addMenu("设备库")
        self._add(m_lib, "打开设备库管理…", self.action_library)
        self._add(m_lib, "一键设备库整理与瘦身…", lambda: organize(self))
        self._add(m_lib, "设备类型图标…", self.action_category_icons)
        self._add(m_lib, "新建零部件…", self.action_new_part)
        self._add(m_lib, "导出设备库…", self.action_export_library)
        self._add(m_lib, "导入设备库…", self.action_import_library)
        self._add(m_lib, "共享设备库（在线）…", self.action_shared_library)

        # “设置”先展开菜单，再由“设置…”进入设置页面。
        m_settings = mb.addMenu(i18n.tr("设置"))
        self.act_settings = m_settings.menuAction()
        self._add(m_settings, i18n.tr("设置…"), self.action_settings)

        self.drawing_language_menu = mb.addMenu(i18n.tr("多语言"))
        self.drawing_language_menu.setProperty("menuIndicatorInPadding", True)
        self.drawing_language_menu.aboutToShow.connect(self._populate_drawing_language_menu)

        m_help = mb.addMenu("帮助")
        self._add(m_help, "简易使用说明", lambda: show_usage_help(self))
        self._add(m_help, "使用说明", lambda: show_usage_manual(self))
        m_help.addSeparator()
        self._add(m_help, "基本文字符号", lambda: show_symbol_help(self))
        self._add(m_help, "辅助文字符号", lambda: show_symbol_help(self, auxiliary=True))
        m_help.addSeparator()
        self._add(m_help, "关于", self.action_about)
        self._add(m_help, i18n.trf("版本信息（当前版本 {v}）…", v=APP_VERSION),
                  self.action_version)

    def _build_toolbar(self):
        tb = _ReorderToolBar("主工具栏", self)
        # objectName 是保存/恢复工具栏位置的前提（saveState 按名字记录）
        tb.setObjectName("main_toolbar")
        # 禁止拖动工具栏与图标：避免误触进入移动模式后其它操作无法进行
        tb.setMovable(False)
        tb.setAllowedAreas(Qt.ToolBarArea.AllToolBarAreas)
        self.main_toolbar = tb
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        self._tool_shortcut_buttons = {}
        self._build_schematic_export_toolbar()
        # 第二排：撤销/重做之后的按钮全部移到这里，主页面不再堆成超长一行
        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)
        tb2 = _ReorderToolBar("主工具栏第二排", self)
        tb2.setObjectName("main_toolbar_2")
        tb2.setMovable(False)
        tb2.setAllowedAreas(Qt.ToolBarArea.TopToolBarArea)
        self.main_toolbar_row2 = tb2
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb2)
        # 查找模式隔离时，除三个模式按钮外全部禁用
        self._toolbar_lock_widgets = []
        self._toolbar_actions = []
        self._icon_buttons = list(getattr(self, "_asset_icon_buttons", []))  # 切换底色时统一重绘
        mirror_btn_keys = {}        # 镜像按钮 → 排序 key

        for kind, action in (("undo", self.act_undo), ("redo", self.act_redo)):
            # 图标只设在工具栏按钮上，避免“编辑”菜单因含图标动作而多出左侧图标栏导致文字缩进与其它菜单不一致
            button = QToolButton()
            button.setIcon(self._tool_icon(kind))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setIconSize(QSize(20, 20))
            button.setFixedSize(28, 28)
            button.setAutoRaise(True)
            button.clicked.connect(action.trigger)

            def _sync_btn(btn=button, act=action):
                btn.setEnabled(act.isEnabled())
                btn.setToolTip(act.toolTip() or act.text())

            action.changed.connect(_sync_btn)
            _sync_btn()
            tb.addWidget(button)
            tb.set_widget_key(button, kind)
            self._icon_buttons.append((button, kind))

        # 画线 / 跨接 / 查找：三个按钮同高、图标同尺寸、四角圆角一致。
        # 再次点击同一个按钮即退出该模式（浅红色表示选中）。
        self._line_mode = "line"
        self.btn_line = _MenuModeButton()
        self.btn_line.clicked.connect(lambda: self._enter_mode(self._line_mode))
        line_menu = QMenu(self)
        line_menu.addAction(self._mode_icon("line", theme.wire_tool_color()), i18n.tr("正交画线"),
                            lambda: self._select_line_mode("line"))
        line_menu.addAction(self._mode_icon("line_diagonal", "#2e9d4c"), i18n.tr("画斜线"),
                            lambda: self._select_line_mode("line_diagonal"))
        self.btn_line.menu = line_menu
        tb.addWidget(self.btn_line)
        self.btn_repeat_connect = self._make_mode_btn(32)
        self.btn_repeat_connect.clicked.connect(self._enter_repeat_connect)
        tb.addWidget(self.btn_repeat_connect)
        self._toolbar_lock_widgets.append(self.btn_repeat_connect)
        self.act_repeat_connect = QAction(i18n.tr("重复连接"), self.view)
        self.act_repeat_connect.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.act_repeat_connect.setAutoRepeat(False)
        self.act_repeat_connect.triggered.connect(self._enter_repeat_connect)
        self.view.addAction(self.act_repeat_connect)

        self._cross_mode = "crossref"      # 底部小三角选择的具体模式，主图标点击直接进入
        self.btn_cross = _CrossModeButton()
        self.btn_cross.clicked.connect(lambda: self._enter_cross_mode(self._cross_mode))
        cross_menu = QMenu(self)
        cross_menu.addAction("跨接点（点击导线输入名称）",
                             lambda: self._enter_cross_mode("crossref", from_menu=True))
        cross_menu.addAction("跨接块（点击空白放置虚线方块）",
                             lambda: self._enter_cross_mode("crossblock", from_menu=True))
        self.btn_cross.cross_menu = cross_menu
        tb.addWidget(self.btn_cross)

        # 线号标注：主按钮进入手动标注；右侧小三角选择 手动 / 自动标注
        self._annot_mode = "manual"
        self.btn_annot = _MenuModeButton()
        auto_annotate_hint = i18n.tr("仅为尚无线号的电气连通线束自动标注主线号。")
        self.btn_annot.setToolTip(i18n.tr(
            "线号标注：点击进入手动标注；点右侧小三角选择标注方式。")
            + "\n" + auto_annotate_hint)
        self.btn_annot.clicked.connect(lambda: self._enter_annot_mode("manual"))
        annot_menu = QMenu(self)
        annot_menu.setToolTipsVisible(True)
        annot_menu.addAction("手动标注（点击导线输入线号 / 线径 / 颜色）",
                             lambda: self._enter_annot_mode("manual", from_menu=True))
        branch_action = annot_menu.addAction("线号分支标注（点击已标线号的导线，输入分支号 / 线径）",
                             lambda: self._enter_annot_mode("branch", from_menu=True))
        annot_menu.addSeparator()
        auto_action = annot_menu.addAction(
            i18n.tr("自动标注主线号"),
            lambda: self._enter_annot_mode("auto", from_menu=True))
        auto_action.setToolTip(auto_annotate_hint)
        annot_menu.aboutToShow.connect(lambda: branch_action.setEnabled(
            bool(self._wire_number_index())))
        self.btn_annot.menu = annot_menu
        tb.addWidget(self.btn_annot)

        # 中断点 / 连接点：主按钮进入当前子模式（再点退出）；小三角选择两种模式
        self._wire_join_mode = "break"
        self._pending_glue_uid = None
        self.btn_wire_join = _MenuModeButton()
        self.btn_wire_join.setToolTip(
            "中断点 / 连接点：点击进入当前模式；点右侧小三角选择中断点 / 粘合线束")
        self.btn_wire_join.clicked.connect(
            lambda: self._enter_wire_join_mode(self._wire_join_mode))
        join_menu = QMenu(self)
        join_menu.addAction("中断点（点击导线在该处打断）",
                            lambda: self._enter_wire_join_mode("break", from_menu=True))
        join_menu.addAction("粘合线束（选中两根导线，延伸相接）",
                            lambda: self._enter_wire_join_mode("glue", from_menu=True))
        self.btn_wire_join.menu = join_menu
        tb.addWidget(self.btn_wire_join)
        self._icon_buttons.append((self.btn_wire_join, "wire_break"))

        self.btn_wire_trim = QToolButton()
        self.btn_wire_trim.setFixedSize(32, 28)
        self.btn_wire_trim.setIconSize(QSize(20, 20))
        self.btn_wire_trim.setToolTip(i18n.tr("剪切导线：先选边界线，再点击要剪掉的悬空侧（Esc 取消）"))
        self.btn_wire_trim.setAccessibleName(i18n.tr("剪切导线"))
        self.btn_wire_trim.clicked.connect(self._enter_wire_trim)
        tb.addWidget(self.btn_wire_trim)
        self._icon_buttons.append((self.btn_wire_trim, "wire_trim"))

        # 端子排：点击进入端子排放置（再点退出）
        self.btn_terminal = QToolButton()
        self.btn_terminal.setCheckable(True)
        self.btn_terminal.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_terminal.setIconSize(QSize(20, 20))
        self.btn_terminal.setFixedSize(32, 28)
        self.btn_terminal.setToolTip(i18n.tr("端子排放置"))
        self.btn_terminal.setAccessibleName(i18n.tr("端子排放置"))
        self.btn_terminal.clicked.connect(lambda: self._enter_terminal_tool("place"))
        tb.addWidget(self.btn_terminal)

        # 电控柜端子放置：与端子排放置一致，只是按顺序放置电控柜插件的点位
        self.btn_cabinet_term = QToolButton()
        self.btn_cabinet_term.setCheckable(True)
        self.btn_cabinet_term.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_cabinet_term.setIconSize(QSize(20, 20))
        self.btn_cabinet_term.setFixedSize(32, 28)
        self.btn_cabinet_term.setToolTip(i18n.tr("电柜插头放置"))
        self.btn_cabinet_term.setAccessibleName(i18n.tr("电柜插头放置"))
        self.btn_cabinet_term.clicked.connect(
            lambda: self._enter_terminal_tool("place", kind="cabinet"))
        tb.addWidget(self.btn_cabinet_term)

        def drawing_button(label, kind, tooltip, open_window):
            button = QToolButton()
            button.setText(label)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setIcon(self._tool_icon(kind))
            button.setToolTip(tooltip)
            button.clicked.connect(open_window)
            self._toolbar_lock_widgets.append(button)
            self._icon_buttons.append((button, kind))
            return button

        self.btn_harness = drawing_button(
            "线束图", "harness", "线束图：打开线束图窗口（拖动插头生成线束表）",
            self._open_harness_window)
        self.btn_cabinet_open = drawing_button(
            "开孔图", "cabinet_open", "电柜面板开孔模式：按柜体六面绘制孔位、标注并导出 DXF/PDF",
            self._open_hole_panel_window)
        self.btn_cabinet_arrange = drawing_button(
            "布局图", "cabinet_arrange", "电柜端子布置模式：在柜内安装板上布置零部件与端子排",
            self._open_cabinet_layout_window)

        # 查找按钮带右侧小三角：小三角弹出「查找元件 / 查找线号」菜单
        self.btn_find = _MenuModeButton()
        self.btn_find.clicked.connect(lambda: self._enter_mode("find"))
        self.btn_find.setToolTip(i18n.tr("查找：左键进入查找模式（点选导线）；右侧小三角选择查找元件/线号"))
        self.find_menu = QMenu(self)
        self.find_menu.addAction(i18n.tr("查找元件"),
                                 lambda: self._find_component_dialog("part"))
        self.find_menu.addAction(i18n.tr("查找线号"),
                                 lambda: self._find_component_dialog("wire"))
        self.find_menu.addAction(i18n.tr("查找未标注线束"), self._find_unannotated_wires)
        self.btn_find.menu = self.find_menu
        tb.addWidget(self.btn_find)

        self.btn_text = self._make_mode_btn(32)
        self.btn_text.setToolTip(i18n.tr("文字备注"))
        self.btn_text.clicked.connect(lambda: self._enter_mode("text"))
        tb.addWidget(self.btn_text)

        # 矩形 / 椭圆：按住拖动绘制，线色/线型/线宽与填充色取自上方导线属性工具栏
        self.btn_rect = self._make_mode_btn(32)
        self.btn_rect.clicked.connect(lambda: self._enter_mode("rect"))
        tb.addWidget(self.btn_rect)
        self.btn_ellipse = self._make_mode_btn(32)
        self.btn_ellipse.clicked.connect(lambda: self._enter_mode("ellipse"))
        tb.addWidget(self.btn_ellipse)

        # 箭头：按住拖动画箭头（方向 = 拖拽方向），双击可改颜色/大小/线型
        self.btn_arrow = self._make_mode_btn(32)
        self.btn_arrow.setToolTip("箭头：按住拖动画箭头（方向跟随拖拽方向）；双击已画箭头可改颜色/大小/线型")
        self.btn_arrow.clicked.connect(lambda: self._enter_mode("arrow"))
        tb.addWidget(self.btn_arrow)

        # 导入图形：把本地图片加入「图片素材库」（随工程保存，可拖入图纸放置）
        self.btn_import_img = QToolButton()
        self.btn_import_img.setIcon(self._tool_icon("image"))
        self.btn_import_img.setIconSize(QSize(20, 20))
        self.btn_import_img.setFixedSize(28, 28)
        self.btn_import_img.setAutoRaise(True)
        self.btn_import_img.setToolTip("导入图形：把图片加入图片素材库（可拖入图纸放置）")
        self.btn_import_img.clicked.connect(lambda: self._import_image_asset())
        tb.addWidget(self.btn_import_img)
        self._toolbar_lock_widgets.append(self.btn_import_img)
        self._icon_buttons.append((self.btn_import_img, "image"))

        # 从图库导入：与本地导入走同一条链路（图库文件本身就是真实文件路径）
        self.btn_import_gallery = QToolButton()
        self.btn_import_gallery.setIcon(self._tool_icon("gallery"))
        self.btn_import_gallery.setIconSize(QSize(20, 20))
        self.btn_import_gallery.setFixedSize(28, 28)
        self.btn_import_gallery.setAutoRaise(True)
        self.btn_import_gallery.setToolTip("从图库导入：选择图库中已有的图片加入图片素材库")
        self.btn_import_gallery.clicked.connect(self._import_image_asset_from_gallery)
        tb.addWidget(self.btn_import_gallery)
        tb.set_widget_key(self.btn_import_gallery, "import_gallery")
        self._toolbar_lock_widgets.append(self.btn_import_gallery)
        self._icon_buttons.append((self.btn_import_gallery, "gallery"))

        # 从这里开始统一放入第二排
        tb = self.main_toolbar_row2
        # 右旋90°：把选中的零部件顺时针旋转 90 度（旋转随工程保存）
        self.act_rotate = QAction("右旋 90°", self)
        self.act_rotate.triggered.connect(self._rotate_selected_parts)
        self.addAction(self.act_rotate)
        self._toolbar_actions.append(self.act_rotate)
        # 打断当前线束：与画线模式 Enter 完全一致（结束当前导线，仍留在画线模式）
        self.act_break_wire = QAction("打断当前线束", self)
        self.act_break_wire.triggered.connect(self.scene.break_current_wire)
        self.addAction(self.act_break_wire)
        b_rot = QToolButton()
        b_rot.setIcon(self._rotate_icon())
        b_rot.setIconSize(QSize(20, 20))
        b_rot.setFixedSize(28, 28)
        b_rot.setAutoRaise(True)
        b_rot.setToolTip("右旋 90°：旋转所选零部件；选中交叉圆弧时切换圆弧方向")
        b_rot.clicked.connect(self.act_rotate.trigger)
        tb.addWidget(b_rot)
        self._toolbar_lock_widgets.append(b_rot)
        self._icon_buttons.append((b_rot, "rotate"))
        # 水平镜像 / 垂直镜像：把选中的零部件左右 / 上下翻转（随工程保存）
        self.act_mirror_h = QAction("水平镜像", self)
        self.act_mirror_h.triggered.connect(lambda: self._mirror_selected_parts(True))
        self.addAction(self.act_mirror_h)
        self._toolbar_actions.append(self.act_mirror_h)
        self.act_mirror_v = QAction("垂直镜像", self)
        self.act_mirror_v.triggered.connect(lambda: self._mirror_selected_parts(False))
        self.addAction(self.act_mirror_v)
        self._toolbar_actions.append(self.act_mirror_v)
        for act, kind, tip in (
                (self.act_mirror_h, "mirror_h", "水平镜像：左右翻转所选零部件"),
                (self.act_mirror_v, "mirror_v", "垂直镜像：上下翻转所选零部件")):
            b = QToolButton()
            b.setIcon(self._mirror_icon(kind))
            b.setIconSize(QSize(20, 20))
            b.setFixedSize(28, 28)
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.clicked.connect(act.trigger)
            tb.addWidget(b)
            self._toolbar_lock_widgets.append(b)
            self._icon_buttons.append((b, kind))
            mirror_btn_keys[b] = kind

        tb.addSeparator()
        # 删除 / 缩放 / 适应窗口：全部用图标，说明文字放在悬停提示里
        self.btn_position_lock = _MenuModeButton()
        self.btn_position_lock.setCheckable(False)
        self.btn_position_lock.setToolTip("锁定 / 解锁所选导线和零部件")
        self.btn_position_lock.setIcon(self._tool_icon("lock"))
        self.btn_position_lock.clicked.connect(lambda: self._set_selected_position_lock())
        lock_menu = QMenu(self.btn_position_lock)
        lock_menu.addAction("锁定位置", lambda: self._set_selected_position_lock(True))
        lock_menu.addAction("解锁位置", lambda: self._set_selected_position_lock(False))
        self.btn_position_lock.menu = lock_menu
        tb.addWidget(self.btn_position_lock)
        self._toolbar_lock_widgets.append(self.btn_position_lock)
        self._icon_buttons.append((self.btn_position_lock, "lock"))
        self.act_delete = QAction("删除所选", self)
        self.act_delete.triggered.connect(self._delete_selected_checked)
        self.addAction(self.act_delete)
        self._toolbar_actions.append(self.act_delete)
        self._action_buttons = []
        action_btn_keys = {}
        for kind, label, act in (
                ("delete", "删除所选", self.act_delete),
                ("zoom_in", "放大", self.act_zoom_in),
                ("zoom_out", "缩小", self.act_zoom_out),
                ("fit", "适应窗口", self.act_fit)):
            b = QToolButton()
            b.setIcon(self._tool_icon(kind))
            b.setIconSize(QSize(20, 20))
            b.setFixedSize(28, 28)
            b.setAutoRaise(True)
            b.clicked.connect(act.trigger)
            tb.addWidget(b)
            self._toolbar_lock_widgets.append(b)
            self._action_buttons.append((b, label))
            self._icon_buttons.append((b, kind))
            action_btn_keys[b] = kind
        # 零部件排列：顶部四个小方块图标按钮（多选零部件后可用，以最后选中为基准）
        tb.addSeparator()
        self._align_btn_objs = []
        align_btn_keys = {}
        for kind, tip in (("h", "水平对齐：所有零部件的 Y 对齐到最后选中者"),
                          ("v", "垂直对齐：所有零部件的 X 对齐到最后选中者"),
                          ("hdist", "水平均分：按 X 排序，两端固定、中间等距"),
                          ("vdist", "垂直均分：按 Y 排序，两端固定、中间等距")):
            b = QToolButton()
            b.setIcon(self._align_icon(kind))
            b.setIconSize(QSize(20, 20))
            b.setFixedSize(28, 28)
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.setEnabled(False)
            b.clicked.connect(lambda _=False, k=kind: self._align_parts(k))
            tb.addWidget(b)
            self._align_btn_objs.append(b)
            self._toolbar_lock_widgets.append(b)
            self._icon_buttons.append((b, kind))
            align_btn_keys[b] = f"align_{kind}"

        # 柜内外分界线：放到顶部操作栏（仅“有柜子模式”可用）
        tb.addSeparator()
        self.btn_divider = QToolButton()
        self.btn_divider.setIcon(self._divider_icon())
        self.btn_divider.setIconSize(QSize(20, 20))
        self.btn_divider.setFixedSize(28, 28)
        self.btn_divider.setAutoRaise(True)
        self.btn_divider.setToolTip("添加柜内/柜外分界线")
        self.btn_divider.clicked.connect(self.action_add_divider)
        tb.addWidget(self.btn_divider)
        self._toolbar_lock_widgets.append(self.btn_divider)
        self._icon_buttons.append((self.btn_divider, "divider"))

        reference_button = drawing_button(
            "打开参考...", "reference_file", "打开参考文件…",
            self.action_open_reference)
        tb.addWidget(reference_button)

        # 线束图 / 电柜面板开孔 / 电柜端子布置：固定放在操作栏最右侧
        tb.addWidget(self.btn_harness)
        tb.addWidget(self.btn_cabinet_open)
        tb.addWidget(self.btn_cabinet_arrange)

        # 端子排按钮同样登记图标，随底色切换重绘
        self._icon_buttons.append((self.btn_terminal, "terminal"))
        self._icon_buttons.append((self.btn_cabinet_term, "cabinet_term"))

        # 登记条目排序 key（拖动排序 / 重启恢复顺序）
        key_map = {
            self.btn_line: "line",
            self.btn_repeat_connect: "repeat_connect",
            self.btn_cross: "cross", self.btn_annot: "annotate",
            self.btn_wire_join: "wire_join", self.btn_wire_trim: "wire_trim",
            self.btn_terminal: "terminal",
            self.btn_cabinet_term: "cabinet_term",
            self.btn_find: "find",
            self.btn_text: "text", self.btn_rect: "rect", self.btn_ellipse: "ellipse",
            self.btn_arrow: "arrow",
            self.btn_harness: "harness",
            self.btn_cabinet_open: "cabinet_open",
            self.btn_cabinet_arrange: "cabinet_arrange",
            self.btn_import_img: "import_img", b_rot: "rotate", self.btn_divider: "divider",
            self.btn_position_lock: "position_lock",
        }
        key_map.update(mirror_btn_keys)
        key_map.update(action_btn_keys)
        key_map.update(align_btn_keys)
        self._tool_shortcut_buttons.update({k: w for w, k in key_map.items() if k in TOOL_SHORTCUTS})
        self._tool_shortcut_buttons.update(import_gallery=self.btn_import_gallery,
                                           reference_file=reference_button)
        # 两排共用同一套 key：控件只在其所属工具栏内生效，登记到两排互不影响
        for w, k in key_map.items():
            self.main_toolbar.set_widget_key(w, k)
            self.main_toolbar_row2.set_widget_key(w, k)
        self._style_icon_buttons()
        self._style_mode_btns(False, False)
        self._sync_undo_buttons()
        # 功能区块：拖动区块内任一按钮，整块一起换位（可跨上下两排）
        block_map = {
            "line": "draw", "repeat_connect": "draw",
            "cross": "cross", "annotate": "cross", "wire_join": "cross",
            "terminal": "place", "cabinet_term": "place",
            "find": "find", "text": "find",
            "rect": "shape", "ellipse": "shape", "arrow": "shape",
            "import_img": "media",
            "import_gallery": "media",
            "undo": "history", "redo": "history",
            "rotate": "transform", "mirror_h": "transform", "mirror_v": "transform",
            "delete": "view", "zoom_in": "view", "zoom_out": "view", "fit": "view",
            "align_h": "align", "align_v": "align",
            "align_hdist": "align", "align_vdist": "align",
            "divider": "extra", "harness": "extra",
            "position_lock": "view",
            "cabinet_open": "extra", "cabinet_arrange": "extra",
        }
        for tb in (self.main_toolbar, self.main_toolbar_row2):
            tb.apply_block_map(block_map)

    def createPopupMenu(self):
        """关闭 Qt 默认的工具栏和停靠面板右键菜单。"""
        return None

    def _set_selected_position_lock(self, locked=None):
        if self.scene.read_only:
            return
        selected = [(item, item.element if isinstance(item, DeviceItem) else item.wire)
                    for item in self.scene.selectedItems()
                    if isinstance(item, (DeviceItem, WireItem))]
        if not selected:
            self.statusBar().showMessage(i18n.tr("请先选中导线或零部件。"), 3000)
            return
        if locked is None:
            locked = not all(data.get("locked") for _, data in selected)
        before = self.scene.page_state()
        for item, data in selected:
            if locked:
                data["locked"] = True
            else:
                data.pop("locked", None)
            if isinstance(item, DeviceItem):
                item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, not locked)
            item.update()
        label = "锁定位置" if locked else "解锁位置"
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, label)
        self.statusBar().showMessage(label, 3000)

    @staticmethod
    def _make_mode_btn(width):
        """模式按钮统一样式：先占位，图标由 _style_mode_btns 按当前状态刷新。"""
        b = QToolButton()
        b.setCheckable(True)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        b.setIconSize(QSize(20, 20))
        b.setFixedSize(width, 28)
        return b

    def _mode_icon(self, kind, color=None):
        return drawing_icons.mode_icon(kind, color)

    def _cross_icon_kind(self):
        """跨接按钮当前子模式对应的图标种类（跨接点 / 跨接块）。"""
        return "crossblock" if getattr(self, "_cross_mode", "crossref") == "crossblock" else "cross"

    def _refresh_tool_icons(self):
        """程序底色变化后重绘删除/缩放/适应/旋转/排列等图标。"""
        for b, kind in getattr(self, "_icon_buttons", []):
            if kind in ("undo", "redo"):
                b.setIcon(self._tool_icon(kind))
            elif kind == "rotate":
                b.setIcon(self._rotate_icon())
            elif kind in ("mirror_h", "mirror_v"):
                b.setIcon(self._mirror_icon(kind))
            elif kind in ("h", "v", "hdist", "vdist"):
                b.setIcon(self._align_icon(kind))
            elif kind == "divider":
                b.setIcon(self._divider_icon())
            elif kind == "wire_trim":
                b.setIcon(self._mode_icon(kind, theme.tool_icon_color(self.scene.mode == kind)))
            elif kind == "wire_break":
                mode = getattr(self.scene, "mode", "")
                active = mode in ("wire_break", "wire_glue")
                b.setIcon(self._mode_icon(
                    "wire_glue" if mode == "wire_glue" else "wire_break",
                    theme.tool_icon_color(active)))
            elif kind == "terminal":
                active = bool(getattr(self, "btn_terminal", None) is not None
                              and self.btn_terminal.isChecked())
                b.setIcon(self._mode_icon(
                    "terminal", theme.tool_icon_color(active)))
            elif kind == "cabinet_term":
                active = bool(getattr(self, "btn_cabinet_term", None) is not None
                              and self.btn_cabinet_term.isChecked())
                b.setIcon(self._mode_icon(
                    kind, theme.tool_icon_color(active)))
            else:
                b.setIcon(self._tool_icon(kind))

    def _tool_icon(self, kind):
        return drawing_icons.tool_icon(kind)

    def _rotate_icon(self):
        return drawing_icons.rotate_icon()

    def _rotate_selected_parts(self):
        """右旋 90°：选中的零部件绕符号右上角引脚顺时针旋转 90 度并随工程保存。

        旋转后刷新连线（引脚位置随旋转变化），rotation 写入 element 持久化。
        文字备注同样支持旋转（rotation 写入文字元素）。
        交叉圆弧只有两个方向（画在横线侧 / 竖线侧）→ 旋转指令对圆弧只是切换方向。
        """
        before = self.scene.page_state()
        toggled = self._toggle_selected_crossing_arcs()
        if toggled:
            self.scene.mark_dirty()
            self.scene.update()
            self.scene.push_page_undo(before, "旋转圆弧")
            return
        items = [it for it in self.scene.selectedItems()
                 if isinstance(it, (DeviceItem, TextNoteItem, ShapeItem, ImageItem,
                                    CrossBlockItem))]
        if not items:
            return
        items = self._same_part_transform_items(items)
        for it in items:
            if isinstance(it, (ShapeItem, ImageItem, CrossBlockItem)):
                it.rotate90()          # 方块/圆形/箭头/图片/跨接块：绕自身中心 90°
                self.scene.mark_dirty()
                continue
            if isinstance(it, TextNoteItem):
                it.set_style(rotation=(it.rotation() + 90.0) % 360.0)
                self.scene.mark_dirty()
                continue
            it.rotate90()
        self.scene.update()
        self.scene.push_page_undo(before, "旋转图元")

    def _toggle_selected_crossing_arcs(self):
        """旋转指令作用于圆弧：切换选中交叉点（或选中导线上交叉点）的圆弧方向。

        返回切换的个数；为 0 时旋转指令继续走零部件/文字旋转。
        """
        scene = self.scene
        toggled = 0
        explicit = []
        for wire in scene.items():
            if isinstance(wire, WireItem):
                keys = set(wire._boxed_crossings)
                if wire._sel_crossing:
                    keys.add(wire._sel_crossing)
                explicit.extend((wire, key) for key in keys)
        if explicit:
            return sum(wire.toggle_crossing_dir(key) for wire, key in explicit)
        # 2) 选中的导线：同一交叉弧只切换一次。
        handled = set()
        for w in [it for it in scene.selectedItems() if isinstance(it, WireItem)]:
            if w._crossings_dirty:
                w._compute_crossings()
            for crossing in list(w._crossings):
                key = crossing["key"]
                pair = (key, frozenset((id(w), id(crossing["other"]))))
                if not crossing["same_net"] and pair not in handled and w.toggle_crossing_dir(key):
                    handled.add(pair)
                    toggled += 1
        return toggled

    def _same_part_transform_items(self, items):
        """旋转/镜像时把同一元件的插头级、点位级实例一并带上。

        图纸上的主元件与它的插头/点位是各自独立的 DeviceItem；操作主元件时
        只转它本身会出现“图形转了、插头与点位没动”。这里以 part_id 为纽带
        把本页同类实例纳入同一次变换；若用户直接选中插头级/点位级实例，
        则保持只作用于自身，避免反向扩大操作范围。
        """
        seen = {id(it) for it in items}
        out = list(items)
        for it in list(items):
            if not isinstance(it, DeviceItem):
                continue
            el = it.element or {}
            # 主元件：无插头绑定、且不是单点位实例
            if el.get("connector_id") is not None or el.get("pins_shown"):
                continue
            pid = el.get("part_id")
            if pid is None:
                continue
            for other in self.scene.items():
                if (isinstance(other, DeviceItem) and id(other) not in seen
                        and (other.element or {}).get("part_id") == pid):
                    seen.add(id(other))
                    out.append(other)
        return [item for item in out if not isinstance(item, DeviceItem)
                or not (item.element.get("locked")
                        or self.scene._device_has_locked_wire(item.element.get("uid")))]

    def _mirror_selected_parts(self, horizontal):
        """水平/垂直镜像：翻转选中零部件本体（含引脚位置），随工程保存。"""
        items = [it for it in self.scene.selectedItems()
                 if isinstance(it, (DeviceItem, ShapeItem, ImageItem, CrossBlockItem))]
        if not items:
            return
        items = self._same_part_transform_items(items)
        before = self.scene.page_state()
        for it in items:
            if isinstance(it, (ShapeItem, ImageItem, CrossBlockItem)):
                it.mirror(horizontal)  # 箭头翻转方向；图片翻转；矩形/椭圆/跨接块记录标记
                self.scene.mark_dirty()
                continue
            it.apply_mirror(horizontal)
        self.scene.update()
        self.scene.push_page_undo(before, "镜像图元")

    def _mirror_icon(self, kind):
        return drawing_icons.mirror_icon(kind)

    def _align_icon(self, kind):
        return drawing_icons.align_icon(kind)

    def _divider_icon(self):
        """柜内外分界线图标（20×20）：中间一条横线，线上方 IN、线下方 OUT。"""
        def build(stroke):
            drawing = QPicture()
            p = theme.ToolbarIconPainter(drawing, stroke)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            col = QColor(theme.tool_icon_color())
            p.setPen(QPen(col, 1.6))
            p.drawLine(QPointF(2.5, 10), QPointF(17.5, 10))
            f = QFont()
            f.setPixelSize(7)
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor(theme.icon_accent("#2059a6", "#88baff")))
            p.drawText(QRectF(0, 0, 20, 9), Qt.AlignmentFlag.AlignCenter, "IN")
            p.setPen(QColor(theme.icon_accent("#247a38", "#89db9a")))
            p.drawText(QRectF(0, 11, 20, 9), Qt.AlignmentFlag.AlignCenter, "OUT")
            p.end()
            return drawing

        return theme.vector_tool_icon(build)

    def _enter_cross_mode(self, mode, from_menu=False):
        """跨接按钮：进入跨接点 / 跨接块模式；再次点击主按钮退出跨接状态。"""
        self._cross_mode = mode
        self.scene.set_pending_device(None, None)
        if not from_menu and self.scene.mode in ("crossref", "crossblock"):
            # 主按钮再点一下 = 退出跨接模式
            self.scene.set_mode("select")
            self.view.setFocus()
            return
        self.scene.set_mode(mode)
        self.view.setFocus()
        # 跨接点 / 跨接块子模式切换后，按钮图标立即反映当前子模式
        self._sync_cross_icon()

    def _enter_annot_mode(self, mode, from_menu=False):
        """线号标注按钮：手动进入画布标注模式；自动先选范围再批量编号。

        branch = 线号分支标注（按钮图标随模式切换为带 Y 角标的版本）。
        """
        if mode == "branch":
            if not self._wire_number_index():
                self.statusBar().showMessage(i18n.tr("请先标注主线号"), 5000)
                return
            self._annot_mode = "branch"
            self.scene.set_pending_device(None, None)
            if self.scene.mode == "branch_annot":
                # 再次选择“线号分支标注”（含小三角菜单）= 退出，恢复默认光标
                self.scene.set_mode("select")
                self.view.setFocus()
                return
            self.scene.set_mode("branch_annot")
            self.view.setFocus()
            self.statusBar().showMessage(
                i18n.tr("线号分支标注：点击已标线号的导线，为该段设置分支号 / 线径 / 颜色"),
                10000)
            return
        self._annot_mode = "auto" if mode == "auto" else "manual"
        self.scene.set_pending_device(None, None)
        if self._annot_mode == "manual":
            if not from_menu and self.scene.mode in ("annotate", "branch_annot"):
                # 主按钮再点一下（或从分支标注切回主按钮）= 退出标注模式，恢复光标
                self.scene.set_mode("select")
                self.view.setFocus()
                return
            self.scene.set_mode("annotate")
            self.view.setFocus()
            self.statusBar().showMessage(
                "手动线号标注：点击导线，为整束导线设置线号 / 线径 / 颜色", 10000)
            return
        # 自动标注：不进入画布模式，先选择范围
        if self.scene.mode in ("annotate", "branch_annot"):
            self.scene.set_mode("select")
        dlg = AutoAnnotateDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._auto_annotate_wires(dlg.scope(), dlg.prefix())
        # 结束/取消后一律回到选择模式，避免按钮残留激活态
        if self.scene.mode in ("annotate", "branch_annot"):
            self.scene.set_mode("select")
        self._on_scene_mode_changed(self.scene.mode)

    def _enter_wire_trim(self):
        if self.scene.mode == "wire_trim":
            self.scene.set_mode("select")
            return
        wires = self._selected_wires()
        if len(wires) != 1 or not self.scene.begin_wire_trim(wires[0]):
            self.statusBar().showMessage(i18n.tr("请先选择一根导线作为剪切边界"), 4000)

    def _enter_wire_join_mode(self, kind, from_menu=False):
        """中断点 / 连接点按钮：主按钮进入当前子模式；小三角切换两种模式。"""
        self._wire_join_mode = "glue" if kind == "glue" else "break"
        mode = "wire_glue" if self._wire_join_mode == "glue" else "wire_break"
        self.scene.set_pending_device(None, None)
        # 先点连接点、再点“打断”：直接打断该连接点上的全部导线
        if mode == "wire_break" and not from_menu:
            j = self.scene.picked_junction()
            if j is not None:
                self._break_junction(j)
                self.view.setFocus()
                return
        if not from_menu and self.scene.mode == mode:
            # 主按钮再点一下 = 退出该模式
            self.scene.set_mode("select")
            self.view.setFocus()
            return
        # 先选中两根线再点“粘合”：直接延伸相接，不切换模式
        if mode == "wire_glue" and self.scene.mode != "wire_glue":
            from .canvas import WireItem
            sel = [it for it in self.scene.selectedItems() if isinstance(it, WireItem)]
            if len(sel) == 2:
                self._glue_selected_wires()
                self.view.setFocus()
                return
        self._pending_glue_uid = None
        self.scene.set_mode(mode)
        self.view.setFocus()
        if mode == "wire_break":
            self.statusBar().showMessage(
                "中断点：点击导线或连接点，在该处打断（点连接点会打断其全部相连导线）；"
                "也可先点连接点再点本按钮", 12000)
        else:
            self.statusBar().showMessage(
                "粘合线束：选择两根导线，沿自由端延伸至交点或同轴接合", 10000)

    def _break_junction(self, junction):
        """打断一个连接点：一次断开该点上的所有导线，一次撤销。"""
        scene = self.scene
        if not junction:
            return 0
        # 跨页场景：连接点上的导线本地可能没有线号，先按电气网络捕获原线号
        for entry in list(junction.get("through") or []) + list(junction.get("ends") or []):
            w = entry[0] if isinstance(entry, (list, tuple)) and entry else None
            if w is not None and w.scene() is scene:
                self._capture_split_network(w)
                if self._pending_split_network:
                    break
        before = scene.page_state()
        n = scene.break_junction(junction)
        if n:
            scene.push_page_undo(before, "打断连接点")
            self.statusBar().showMessage(
                f"已打断连接点（{n} 根导线在此断开）", 5000)
            scene.clearSelection()
        else:
            self.statusBar().showMessage("该连接点没有可打断的导线", 4000)
        return n

    def _wire_break_at(self, wire_item, scene_pos):
        """中断点：连接点处一次打断全部相连导线；普通线段处断成两根。"""
        scene = self.scene
        if scene_pos is None:
            return
        # 捕捉 1：连接点（只在真正点中连接点本身时打断连接点；
        # 点在导线附近不应顺带打断旁边连接点上的其它线）
        j = scene.junction_at(scene_pos, 3.0)
        if j is not None:
            self._break_junction(j)
            if scene.mode != "wire_break":
                scene.set_mode("wire_break")
            self.view.setFocus()
            return
        if wire_item is None or wire_item.scene() is not scene:
            # 捕捉 2：导线（点到导线附近但未被命中时，兜底重新取线）
            wire_item = scene._wire_at(scene_pos, 14.0)
        if wire_item is None or wire_item.scene() is not scene:
            return
        if wire_item.wire.get("locked"):
            return
        # 捕捉 3：导线端点 / 线上最近的网格点；不在网格上不允许打断
        pt, kind = scene.break_target(wire_item, scene_pos, tol=12.0)
        if kind == "junction":
            j2 = scene.junction_at(pt, 3.0)
            if j2 is not None:
                self._break_junction(j2)
                if scene.mode != "wire_break":
                    scene.set_mode("wire_break")
                self.view.setFocus()
                return
        if pt is None:
            self.statusBar().showMessage(
                "该位置不能打断（打断点必须落在网格上）", 4000)
            if scene.mode != "wire_break":
                scene.set_mode("wire_break")
            self.view.setFocus()
            return
        if kind == "end":
            self.statusBar().showMessage(
                "该位置不能打断（端点与引脚处无效）", 4000)
            if scene.mode != "wire_break":
                scene.set_mode("wire_break")
            self.view.setFocus()
            return
        # 跨页场景：本地这段可能没有线号（线号在另一页、靠跨接点/跨接块连通），
        # 断开前按电气网络捕获原线号，确保断开后仍弹出分段重设窗口。
        self._capture_split_network(wire_item)
        before = scene.page_state()
        segs = scene._split_wire_at(wire_item, pt, manual=True)
        ok = bool(segs)
        if ok:
            scene.push_page_undo(before, "打断导线")
            # 分段重设线号由场景的 wire_split_done 信号统一触发（_on_wires_split），
            # 这里不再直接弹窗，避免与其它断开入口重复。
            self.statusBar().showMessage("已在该网格点打断，两侧电气断开", 4000)
        else:
            self.statusBar().showMessage(
                "该位置不能打断（端点与引脚处无效）", 4000)
        if scene.mode != "wire_break":
            scene.set_mode("wire_break")
        self.view.setFocus()

    def _prompt_split_designations(self, segments, original, *, inline=False):
        """中断已标线号的导线后：右侧弹出窗口，逐段重设线号。"""
        # 跨页断开时本地各段都没有原线号：把原线号预置到第一段，
        # 其余段留空由用户填写（所有段仍列在弹窗中可改）。
        original = str(original or "").strip()
        has_any = any(
            str(seg.wire.get("wire_designation") or "").strip()
            for seg in segments or [])
        # 只有“本地各段都没有线号”的跨页场景才把网络原线号预置到第一段；
        # 只要有一段已有线号（例如左侧保留的原号、分支线自己的 W3），就不覆盖，
        # 各段在弹窗里按自己的现有线号显示，由用户确认/修改。
        if not inline and original and not has_any and segments:
            try:
                segments[0].wire["wire_designation"] = original
                segments[0].refresh()
            except RuntimeError:
                pass
        dlg = WireSplitDesignationDialog(segments, original, self, inline=inline)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        # 强引用，避免非模态窗口被 Python 垃圾回收提前销毁
        self._split_designation_dlg = dlg
        dlg.adjustSize()
        geo = self.frameGeometry()
        x = max(geo.left() + 8, geo.right() - dlg.width() - 24)
        y = geo.top() + max(80, geo.height() // 4)
        dlg.move(x, y)
        dlg.show()
        dlg.raise_()
        if inline:
            dlg.activateWindow()
            dlg.edits[0].setFocus()

    def _inline_network(self, seed):
        rows = self._wire_component(seed.wire["uid"], self.current_page_id, include_number_family=False)
        ids = {}
        for row in rows:
            ids.setdefault(row["page_id"], set()).add(row["wire_uid"])
        local = ids.pop(self.current_page_id, set())
        items = [it for it in self.scene.items() if isinstance(it, WireItem)
                 and it.wire.get("uid") in local]
        remote = {p["id"]: (p, ids[p["id"]]) for p in self.db.list_pages()
                  if p["id"] in ids} if ids else {}
        return items or [seed], remote

    def _highlight_split_segment(self, seg):
        """弹窗行悬停/点击时：在画布上选中并居中对应的那一段导线。"""
        try:
            if seg is None or seg.scene() is not self.scene:
                return
            self.scene.clearSelection()
            for item in self.scene.inline_network(seg)[0]:
                item.setSelected(True)
            self.view.centerOn(seg)
            self.scene.update()
        except RuntimeError:
            pass

    def _split_network_designation(self, wire_item):
        """返回该导线所在电气网络已有的线号（跨页、含跨接点/跨接块）。

        本地 `wire_designation` 优先；没有时用 `_wire_component` 找到同一
        电气网络在其它页面上的导线，取第一个非空线号。
        """
        if wire_item is None:
            return ""
        try:
            uid = str(wire_item.wire.get("uid") or "")
            local = str(wire_item.wire.get("wire_designation") or "").strip()
        except RuntimeError:
            return ""
        if local or not uid or self.current_page_id is None:
            return local
        try:
            comp = self._wire_component(uid, self.current_page_id, include_number_family=False)
        except Exception:
            return ""
        cur = {str(w.get("uid")): w for w in self.scene.serialize_wires()}
        pages = {p.get("id"): (p.get("wires") or []) for p in self.db.list_pages()}
        for e in comp:
            wid = str(e.get("wire_uid") or "")
            pid = e.get("page_id")
            if not wid or wid == uid:
                continue
            row = cur.get(wid) if pid == self.current_page_id else None
            if row is None:
                row = next((w for w in pages.get(pid, [])
                            if str(w.get("uid")) == wid), None)
            des = str((row or {}).get("wire_designation") or "").strip()
            if des:
                return des
        return ""

    def _capture_split_network(self, wire_item):
        """断开前记录：网络原线号 + 其它页面同网络的导线（跨页断开用）。"""
        self._pending_split_network = None
        if wire_item is None or wire_item.scene() is not self.scene:
            return
        try:
            uid = str(wire_item.wire.get("uid") or "")
            local = str(wire_item.wire.get("wire_designation") or "").strip()
        except RuntimeError:
            return
        if not uid:
            return
        # 让 _wire_component 能看到当前页最新导线（画布可能尚未落盘）
        self._save_current_page()
        des = self._split_network_designation(wire_item)
        if not des:
            return
        others = []
        try:
            for e in self._wire_component(uid, self.current_page_id):
                pid = e.get("page_id")
                wid = str(e.get("wire_uid") or "")
                if pid is None or pid == self.current_page_id or not wid:
                    continue
                others.append((pid, wid))
        except Exception:
            others = []
        self._pending_split_network = {"designation": des, "others": others,
                                       "local": bool(local)}

    def _clear_split_network_designations(self, others, segments):
        """跨页断开：清掉其它页面同网络导线上的旧线号，避免与新分段线号矛盾。

        原线号由弹窗第一段继承，用户可改；对端页面不再保留会被误认为
        仍与整条旧网络一致的旧线号。
        """
        seg_uids = set()
        for seg in segments or []:
            try:
                seg_uids.add(str(seg.wire.get("uid") or ""))
            except RuntimeError:
                continue
        by_page = {}
        for pid, wid in others or []:
            if pid is None or pid == self.current_page_id or not wid or wid in seg_uids:
                continue
            by_page.setdefault(pid, set()).add(wid)
        for pid, uids in by_page.items():
            page = self.db.get_page(pid)
            if not page:
                continue
            rows = page.get("wires") or []
            changed = False
            for w in rows:
                if (isinstance(w, dict) and str(w.get("uid")) in uids
                        and w.get("wire_designation")):
                    w["wire_designation"] = ""
                    changed = True
            if changed:
                self.db.set_page_wires(pid, rows)

    def _on_wires_split(self, segments, original):
        """任意入口手动断开导线后：原线号存在则右侧弹窗逐段重设线号。

        跨页场景下场景侧的原线号可能为空（线号在另一页），此时使用断开前
        捕获到的网络线号触发弹窗，并清掉对端页面上的旧线号。
        """
        pending = getattr(self, "_pending_split_network", None)
        self._pending_split_network = None
        eff = str(original or "").strip()
        if not eff and pending:
            eff = str(pending.get("designation") or "").strip()
        if not isinstance(segments, list) or len(segments) < 2:
            return
        has_any = any(str(seg.wire.get("wire_designation") or "").strip()
                      for seg in segments)
        if not eff and not has_any:
            return
        # 原线号不在本地这段上（跨页带出来的）：清掉对端页面同网络的旧线号
        if (pending and eff == str(pending.get("designation") or "").strip()
                and not pending.get("local")):
            self._clear_split_network_designations(pending.get("others"), segments)
        self._prompt_split_designations(segments, eff)
        self._mark_wire_nav_dirty()

    def _all_wire_designations(self, exclude_uids=()):
        """项目内全部已用线号 → {线号: 导线 uid}（用于断开分段时的重号拦截）。

        当前页取画布实时导线，其余页取数据库；排除 exclude_uids（本次分段自身）。
        """
        exclude = {str(u) for u in (exclude_uids or []) if u}
        out = {}
        cur_wires = self.scene.serialize_wires() if self.current_page_id is not None else []
        for page in self.db.list_pages():
            pid = page.get("id")
            rows = cur_wires if pid == self.current_page_id else (page.get("wires") or [])
            for w in rows or []:
                if not isinstance(w, dict) or w.get("aux_base"):
                    continue
                des = str(w.get("wire_designation") or "").strip()
                uid = str(w.get("uid") or "")
                if des and uid not in exclude:
                    out.setdefault(des, uid)
        return out

    def _restore_device_branch_feeds(self, pages):
        """修复旧版跨过普通元件端子、把父线来线一起改为子线号的记录。"""
        from .canvas import wire_contact_group

        parts = {part["id"] for part in self.db.list_project_parts()
                 if part.get("category") and part["category"] not in BRANCH_PASS_THROUGH_CATEGORIES
                 and part.get("kind") != "cabinet"}
        fields = ("wire_designation", "branch_parent", "annot_width", "annot_color", "annot_prefix",
                  "bundle_color", "bundle_color_hex", "cross_annot_inherited")
        changed = set()
        for page in pages:
            devices = {str(element["uid"]) for element in page.get("elements") or []
                       if element.get("uid") and element.get("part_id") in parts}
            if not devices:
                continue

            def pin_key(ref):
                if isinstance(ref, dict) and str(ref.get("el")) in devices and ref.get("pin") is not None:
                    return str(ref["el"]), str(ref["pin"])
                return None

            paths = self._branch_paths(page.get("wires") or [])
            marked = {(key, wire["wire_designation"], wire["branch_parent"])
                      for wire, _ in paths if wire.get("annot_marks") and wire.get("wire_designation")
                      and wire.get("branch_parent") and not wire.get("aux_base")
                      for end in ("a", "b") if (key := pin_key(wire.get(end))) is not None}
            repairs = []
            for wire, path in paths:
                parent = wire.get("branch_parent")
                if (not parent or len(path) < 2 or wire.get("annot_marks") or wire.get("aux_base")
                        or wire.get("locked") or wire.get("cross_ref") or wire.get("cross_annot_inherited")):
                    continue
                for end, opposite in (("a", path[-1]), ("b", path[0])):
                    if (pin_key(wire.get(end)), wire.get("wire_designation"), parent) not in marked:
                        continue
                    group = wire_contact_group(wire, opposite, paths)
                    source = next((other for other, _ in group if other.get("wire_designation") == parent), None)
                    if source is not None:
                        repairs.append((wire, {key: source[key] for key in fields if key in source}))
                        break
            for wire, values in repairs:
                for field in fields:
                    wire.pop(field, None)
                wire.pop("branch_child_end", None)
                wire.update(values)
                changed.add(page["id"])
        return changed

    def _repair_empty_wire_labels(self):
        """旧工程线标修复：空壳补线号；已有线标补颜色/线径。

        - 同束恰有一个非空线号 → 采用该线号补全空壳线标（不生成新线号）；
        - 无法唯一确定线号 → 只清掉残留的标注位置，不猜号码、不覆盖其它线号；
        - 已有线标缺颜色/线径 → 按同束已有标注补齐，再回落标注默认设置；
          线号原样保留。
        返回 (补全线号处数, 清理空壳处数, 补全颜色/线径处数)。
        """
        fixed = cleaned = styled = 0
        pages = self.db.list_pages()
        changed_pages = self._restore_device_branch_feeds(pages)
        changed_pages.update(self._reconcile_wire_widths(pages))
        for page in pages:
            wires = page.get("wires") or []
            changed = False
            for group in wire_bundles(wires):
                designs = {str(w.get("wire_designation") or "").strip()
                           for w in group
                           if str(w.get("wire_designation") or "").strip()}
                bundle_color = ""
                bundle_width = None
                widths = {}
                for w in group:
                    c = str(w.get("annot_color") or "").strip()
                    if c and not bundle_color:
                        bundle_color = c
                    wv = w.get("annot_width")
                    if wv not in (None, ""):
                        widths.setdefault(str(w.get("wire_designation") or "").strip(), wv)
                        if bundle_width is None:
                            bundle_width = wv
                for w in group:
                    des = str(w.get("wire_designation") or "").strip()
                    marks = w.get("annot_marks")
                    prefix = str(w.get("annot_prefix") or "").strip()
                    if not des and prefix:
                        w["wire_designation"] = prefix
                        fixed += 1
                        changed = True
                        continue
                    has_text = bool(des or str(w.get("annot_color") or "").strip()
                                    or w.get("annot_width") not in (None, ""))
                    has_mark = isinstance(marks, list) and bool(marks)
                    if has_mark and not des and len(designs) == 1:
                        # 有标注位置但没线号：同束恰有一个线号 → 补全（不生成新线号）
                        w["wire_designation"] = next(iter(designs))
                        fixed += 1
                        changed = True
                    elif has_mark and not has_text:
                        # 没有任何线号可借，且本段也没有颜色/线径 → 清理空壳位置
                        w.pop("annot_marks", None)
                        w.pop("annot_offsets", None)
                        cleaned += 1
                        changed = True
                        continue
                    elif not has_text:
                        continue
                    # 已有线标（含刚补全线号的）：补齐缺失的颜色/线径，线号不动
                    filled = False
                    if not str(w.get("annot_color") or "").strip():
                        w["annot_color"] = bundle_color or "白色"
                        filled = True
                    if w.get("annot_width") in (None, ""):
                        width = widths.get(des) if des else bundle_width
                        w["annot_width"] = width if width is not None else ANNOT_DEFAULT_WIDTH
                        filled = True
                    if filled:
                        styled += 1
                        changed = True
            if changed:
                changed_pages.add(page["id"])
        changed_pages.update(self._reconcile_wire_widths(pages))
        if changed_pages:
            self.db.set_pages_wires({page["id"]: page["wires"] for page in pages
                                     if page["id"] in changed_pages})
        return fixed, cleaned, styled

    def _wire_glue_pick(self, wire_item):
        """粘合线束：工具激活后依次点击两根导线（点击第二根后自动延伸）。"""
        scene = self.scene
        from .canvas import WireItem
        if not isinstance(wire_item, WireItem) or wire_item.scene() is not scene:
            return
        uid = wire_item.wire.get("uid")
        if not self._pending_glue_uid:
            self._pending_glue_uid = uid
            scene.clearSelection()
            wire_item.setSelected(True)
            self.statusBar().showMessage(
                i18n.tr("已选择第一根导线，请点击要延伸相接的另一根导线。"), 8000)
            return
        if uid == self._pending_glue_uid:
            self._pending_glue_uid = None
            scene.clearSelection()
            self.statusBar().showMessage("已取消第一根导线的选择", 3000)
            return
        first = None
        for it in scene.items():
            if isinstance(it, WireItem) and it.wire.get("uid") == self._pending_glue_uid:
                first = it
                break
        self._glue_two_wires(first, wire_item)

    def _glue_selected_wires(self):
        """先选中两根导线再点粘合按钮：直接延伸相接。"""
        from .canvas import WireItem
        wires = [it for it in self.scene.selectedItems() if isinstance(it, WireItem)]
        if len(wires) != 2:
            QMessageBox.information(
                self, i18n.tr("粘合线束"),
                i18n.tr("请选择两根导线，或在粘合模式下依次点击它们。"))
            return
        self._glue_two_wires(wires[0], wires[1])

    def _glue_two_wires(self, w1, w2, plan=None):
        scene = self.scene
        self._pending_glue_uid = None
        plans = scene.glue_plans(w1, w2)
        if plan is None and len(plans) > 1:
            scene.begin_glue_choice(w1, w2, plans)
            self.view.setFocus()
            self.statusBar().showMessage(i18n.tr("点击高亮交点选择粘合位置，Esc 取消"))
            return
        if not plans or (plan is not None and plan not in plans):
            self.statusBar().showMessage(i18n.tr("所选导线无法沿自由端延伸相接"), 3500)
            return
        before = scene.page_state()
        if scene.glue_wires(w1, w2, plan=plan):
            chosen = w1.wire.get("wire_designation")
            scene.push_page_undo(before, "粘合线束")
            self._save_current_page()
            msg = (i18n.trf("已粘合，合并后线号 {des}", des=chosen) if chosen
                   else i18n.tr("已粘合，线号留空"))
            self.statusBar().showMessage(msg, 4000)
        scene.clearSelection()
        if scene.mode == "wire_glue":
            self.view.setFocus()

    def _terminal_parts(self, category="terminal"):
        """列出工程内可供放置的端子排及其所属柜子。"""
        out = []
        for p in self.db.list_project_parts():
            try:
                _part, dev = self._resolve_part(p["id"])
            except Exception:
                continue
            if not dev or dev.get("category") != category:
                continue
            conns = dev.get("connectors") or []
            if not conns:
                continue
            if category != "terminal":
                # 电控柜：按插头/引脚总数展示
                count = sum(len(c.get("pins") or []) for c in conns)
                out.append({"id": p["id"], "name": p.get("name") or "", "count": count})
                continue
            indices = set()
            for c in conns:
                idx = Database.terminal_connector_index(c.get("id"))
                if idx is not None:
                    indices.add(idx)
            try:
                count = len(indices) or int(p.get("quantity") or len(conns))
            except (TypeError, ValueError):
                count = len(conns)
            out.append({"id": p["id"], "name": p.get("name") or "", "count": count,
                        "cabinet_id": p.get("cabinet_id"), "remark": p.get("remark") or ""})
        return out

    def _selected_tree_part_id(self):
        """元件列表当前节点对应的零部件 id（插头节点返回其 part_id）。"""
        item = self.device_list.currentItem()
        while item is not None:
            data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if data.get("type") == "part":
                return data.get("id")
            if data.get("type") == "connector":
                return data.get("part_id")
            item = item.parent()
        return None

    def _terminal_default_part(self, parts):
        """默认选中的端子排：优先当前树节点，否则第一项。"""
        sel = self._selected_tree_part_id()
        ids = [p["id"] for p in parts]
        return next((key for key in ids if (key[0] if isinstance(key, tuple) else key) == sel),
                    ids[0] if ids else None)

    PLACE_TOOL_INFO = {
        "terminal": {"title": "端子排放置",
                     "empty": "请先在元件列表中新建端子排。"},
        "cabinet": {"title": "电柜插头放置",
                    "empty": "请先在元件列表中新建带插头的电控柜。"},
        "pin": {"title": "点位放置", "label": "点位", "unit": "个点位", "empty": ""},
    }

    def _cabinet_plug_parts(self):
        """工程内电控柜的插头选项（选择插头而不是柜子）。

        每个选项的 id 为 (part_id, connector_id)，放置队列只排该插头的引脚。
        """
        out = []
        for p in self.db.list_project_parts():
            try:
                _part, dev = self._resolve_part(p["id"])
            except Exception:
                continue
            if not dev or dev.get("category") != "cabinet":
                continue
            for conn in dev.get("connectors") or []:
                pins = conn.get("pins") or []
                if not pins:
                    continue
                plug_title = str(conn.get("plug_no") or conn.get("model") or conn.get("id"))
                out.append({
                    "id": (p["id"], conn.get("id")),
                    "name": plug_title,
                    "cabinet_id": p.get("cabinet_id"),
                })
        return out

    def _enter_terminal_tool(self, mode="place", from_menu=False, kind="terminal"):
        """端子排 / 电控柜按钮：进入按顺序放置点位模式。"""
        if mode != "place":
            return
        info = self.PLACE_TOOL_INFO.get(kind, self.PLACE_TOOL_INFO["terminal"])
        if self.scene.mode == "terminal_place":
            cur_kind = (self._terminal_place_state or {}).get("kind", "terminal")
            self._leave_terminal_place()
            if not from_menu and cur_kind == kind:
                self.view.setFocus()
                return
        else:
            self.scene.set_pending_device(None, None)
        # 按钮在点击信号发出前会自动切换状态，等待选择期间仍以画布模式为准。
        self._on_scene_mode_changed(self.scene.mode)
        parts = self._cabinet_plug_parts() if kind == "cabinet" \
            else self._terminal_parts(kind)
        if not parts:
            QMessageBox.information(self, i18n.tr(info["title"]), i18n.tr(info["empty"]))
            return
        cabinets = self.db.list_cabinets()
        cabinet_ids = [cabinet["id"] for cabinet in cabinets]
        nav_item = self.page_tree.currentItem()
        nav_data = (nav_item.data(0, Qt.ItemDataRole.UserRole) or {}) if nav_item else {}
        cabinet_id = None
        if self.center_stack.currentWidget() is self.view and nav_data.get("type") == "page":
            cabinet_id = self._page_cabinet_id(self.db.get_page(nav_data["id"]))
        if cabinet_id not in cabinet_ids:
            cabinet_id = cabinet_ids[0] if cabinet_ids else None
        default_id = self._terminal_default_part(
            [part for part in parts if part.get("cabinet_id") == cabinet_id])
        dlg = TerminalPlaceDialog(parts, cabinets, default_id, self,
                                  kind=kind, title=info["title"], default_cabinet_id=cabinet_id)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        part_id = dlg.part_id()
        # 电控柜端子：选择的是插头，选项 id = (part_id, connector_id)
        conn_id = None
        if isinstance(part_id, tuple):
            part_id, conn_id = part_id
        part, device = self._resolve_part(part_id)
        if part is None or device is None:
            return
        # 已放置点位：按全工程范围计算（含整件/整插头实例覆盖的点位）
        placed = {(cid0, pin0) for pid0, cid0, pin0 in self._placed_keys_all()
                  if pid0 == part_id and pin0 is not None
                  and (conn_id is None or cid0 == conn_id)}
        candidates = []
        for ci, conn in enumerate(device.get("connectors") or []):
            if conn_id is not None and conn.get("id") != conn_id:
                continue
            idx = Database.terminal_connector_index(conn.get("id"))
            for pi, pin in enumerate(conn.get("pins") or []):
                if (conn.get("id"), pin.get("id")) in placed:
                    continue
                num = pin.get("number") or pin.get("name") or pin.get("id")
                candidates.append({
                    "connector_id": conn.get("id"),
                    "pin_id": pin.get("id"),
                    "label": (terminal_pin_label(terminal_sequence(conn, ci + 1), pin)
                              if device.get("category") == "terminal"
                              else f"{conn.get('model') or conn.get('id')}{num}"),
                    "_key": (idx if idx is not None else ci, ci, pi),
                })
        # 端子序号从小到大；同序号按 connector 原始顺序（层），同层按引脚原始顺序
        candidates.sort(key=lambda q: q["_key"])
        for q in candidates:
            q.pop("_key", None)
        if not candidates:
            QMessageBox.information(self, info["title"], "该零部件已全部放置。")
            return
        self._terminal_place_state = {
            "kind": kind, "part_id": part_id, "part": part, "device": device,
            "queue": candidates, "index": 0,
        }
        self.scene.set_mode("terminal_place")
        self.scene.set_terminal_hint(
            i18n.trf("下一个：{hint}", hint=self._terminal_next_hint()))
        self.statusBar().showMessage(i18n.trf(
            "{title}：已选 “{name}”，剩余 {remaining} 个点位；点击图纸放置",
            title=i18n.tr(info['title']), name=part.get('name') or '',
            remaining=len(candidates)), 0)
        self.view.setFocus()

    def _leave_terminal_place(self):
        """退出端子排 / 电控柜 / 点位放置模式。"""
        self.scene.set_mode("select")
        self.scene.set_terminal_hint("")
        self._terminal_place_state = None
        self._clear_pin_arm()

    def _clear_pin_arm(self):
        """取消元件列表点位的紫色选中框。"""
        chip = getattr(self, "_pin_arm_chip", None)
        self._pin_arm_chip = None
        if chip is not None:
            try:
                chip.set_armed(False)
            except (RuntimeError, AttributeError):
                pass

    def _arm_pin_chip(self, payload, chip):
        """元件列表点位单击：紫色边框；随后在图纸点一下即放置该点位。"""
        if self._archive_view is not None:
            return
        part_id, cid, pid = self._parse_part_payload(payload)
        if part_id is None or pid is None:
            return
        if (part_id, cid, pid) in self._placed_keys_all():
            self._locate_part(part_id, cid, pid)
            return
        part, device = self._resolve_part(part_id)
        if part is None or device is None:
            return
        conn = next((c for c in (device.get("connectors") or [])
                     if c.get("id") == cid), None)
        pin = next((p for p in (conn or {}).get("pins") or []
                    if p.get("id") == pid), None) if conn else None
        num = (pin or {}).get("number") or (pin or {}).get("id") or pid
        label = f"{(conn or {}).get('model') or cid}{num}"
        if device.get("category") == "terminal":
            label = terminal_pin_label(terminal_sequence(conn or {}), pin or {})
        self._clear_pin_arm()
        self._pin_arm_chip = chip
        try:
            chip.set_armed(True)
        except AttributeError:
            pass
        self.scene.set_pending_device(None, None)
        self._terminal_place_state = {
            "kind": "pin", "part_id": part_id, "part": part, "device": device,
            "queue": [{"connector_id": cid, "pin_id": pid, "label": label}],
            "index": 0,
        }
        self.scene.set_mode("terminal_place")
        self.scene.set_terminal_hint(i18n.trf("下一个：{hint}", hint=label))
        self.statusBar().showMessage(
            i18n.trf("已选点位 “{label}”：点击图纸放置", label=label), 0)
        self.view.setFocus()

    def _terminal_next_hint(self):
        """返回端子放置队列中下一个未放置点位的提示文字。"""
        state = self._terminal_place_state
        if not state:
            return ""
        part_id = state["part_id"]
        placed = {(cid, pin) for (pid0, cid, pin) in self._placed_keys_all()
                  if pid0 == part_id}
        queue = state["queue"]
        i = state["index"]
        while i < len(queue) and (queue[i]["connector_id"], queue[i]["pin_id"]) in placed:
            i += 1
        if i >= len(queue):
            return i18n.tr("已全部放置")
        return str(queue[i]["label"])

    def _terminal_place_next(self, pos):
        """端子排放置模式点击图纸：放置队列中的下一个点位。"""
        state = self._terminal_place_state
        if not state:
            return
        kind = state.get("kind", "terminal")
        info = self.PLACE_TOOL_INFO.get(kind, self.PLACE_TOOL_INFO["terminal"])
        part_id = state["part_id"]
        queue = state["queue"]

        placed = {(cid, pin) for (pid0, cid, pin) in self._placed_keys_all()
                  if pid0 == part_id}
        while (state["index"] < len(queue)
               and (queue[state["index"]]["connector_id"],
                    queue[state["index"]]["pin_id"]) in placed):
            state["index"] += 1
        if state["index"] >= len(queue):
            if kind != "pin":
                QMessageBox.information(self, info["title"], "该零部件的全部点位已放置完成。")
            self._leave_terminal_place()
            return
        entry = queue[state["index"]]
        part = dict(state["part"])
        part["connector_id"] = entry["connector_id"]
        # 去重被拒绝（返回 None）也继续下一个候选，避免卡住
        self._placing_terminal_point = True
        try:
            self.scene.place_device(part, state["device"], pos,
                                    pins_subset=[entry["pin_id"]])
        finally:
            self._placing_terminal_point = False
        state["index"] += 1
        remaining = [q for q in queue[state["index"]:]
                     if (q["connector_id"], q["pin_id"]) not in placed]
        if not remaining:
            if kind != "pin":
                QMessageBox.information(self, info["title"], "该零部件的全部点位已放置完成。")
            self._leave_terminal_place()
            return
        self.scene.set_terminal_hint(
            i18n.trf("下一个：{hint}", hint=str(remaining[0]["label"])))
        self.statusBar().showMessage(i18n.trf(
            "{title}：已选 “{name}”，剩余 {remaining} 个点位；点击图纸放置",
            title=i18n.tr(info['title']), name=state['part'].get('name') or '',
            remaining=len(remaining)), 0)

    def _paint_mode_btn(self, btn, active):
        theme.style_toolbar_button(btn, active=active,
                                   split=isinstance(btn, _TriangleButton))

    def _style_icon_buttons(self):
        """给已登记的普通图标按钮统一上底色（模式按钮由 _style_mode_btns 处理）。"""
        for b, _kind in getattr(self, "_icon_buttons", []):
            if isinstance(b, QToolButton):
                theme.style_toolbar_button(b, split=isinstance(b, _TriangleButton))

    def _style_mode_btns(self, line_active, cross_active, find_active=False,
                         text_active=False, rect_active=False, ellipse_active=False,
                         annotate_active=False, terminal_active=False,
                         cabinet_term_active=False,
                         arrow_active=False, branch_active=False, join_active=False):
        self._paint_mode_btn(self.btn_line, line_active)
        repeat_active = self.scene.mode in REPEAT_CONNECT_MODES
        self._paint_mode_btn(self.btn_repeat_connect, repeat_active)
        self.btn_repeat_connect.setIcon(
            self._mode_icon("repeat_connect", theme.tool_icon_color(repeat_active)))
        self.btn_repeat_connect.setChecked(repeat_active)
        self._paint_mode_btn(self.btn_cross, cross_active)
        self._paint_mode_btn(self.btn_annot, annotate_active or branch_active)
        self._paint_mode_btn(self.btn_wire_join, join_active)
        trimming = self.scene.mode == "wire_trim"
        self._paint_mode_btn(self.btn_wire_trim, trimming)
        self.btn_wire_trim.setIcon(self._mode_icon("wire_trim", theme.tool_icon_color(trimming)))
        self._paint_mode_btn(self.btn_terminal, terminal_active)
        self._paint_mode_btn(self.btn_cabinet_term, cabinet_term_active)
        self._paint_mode_btn(self.btn_find, find_active)
        self._paint_mode_btn(self.btn_text, text_active)
        self._paint_mode_btn(self.btn_rect, rect_active)
        self._paint_mode_btn(self.btn_ellipse, ellipse_active)
        self._paint_mode_btn(self.btn_arrow, arrow_active)
        line_col = "#2e7d32" if line_active else theme.wire_tool_color()
        find_col = "#247a38" if find_active else theme.icon_accent("#247a38", "#89db9a")
        text_col = theme.tool_icon_color(text_active)
        annot_on = bool(annotate_active or branch_active)
        annot_col = "#2059a6" if annot_on else theme.icon_accent("#2059a6", "#88baff")
        terminal_col = theme.tool_icon_color(terminal_active)
        cabinet_col = theme.tool_icon_color(cabinet_term_active)
        if self._line_mode == "line_diagonal":
            line_col = theme.icon_accent("#2e9d4c", "#69d486")
        self.btn_line.setIcon(self._mode_icon(self._line_mode, line_col))
        self.btn_cross.setChecked(cross_active)
        self._sync_cross_icon()
        self.btn_annot.setIcon(
            self._mode_icon("annotate_branch" if branch_active else "annotate", annot_col))
        join_kind = "wire_glue" if self._wire_join_mode == "glue" else "wire_break"
        join_col = theme.tool_icon_color(join_active)
        self.btn_wire_join.setIcon(self._mode_icon(join_kind, join_col))
        self.btn_terminal.setIcon(self._mode_icon("terminal", terminal_col))
        self.btn_cabinet_term.setIcon(self._mode_icon("cabinet_term", cabinet_col))
        self.btn_find.setIcon(self._mode_icon("find", find_col))
        self.btn_text.setIcon(self._mode_icon("text", text_col))
        self.btn_rect.setIcon(self._mode_icon("rect", theme.tool_icon_color(rect_active)))
        self.btn_ellipse.setIcon(
            self._mode_icon("ellipse", theme.tool_icon_color(ellipse_active)))
        self.btn_arrow.setIcon(
            self._mode_icon("arrow", theme.tool_icon_color(arrow_active)))
        self.btn_line.setChecked(line_active)
        self.btn_annot.setChecked(annot_on)
        self.btn_wire_join.setChecked(join_active)
        self.btn_terminal.setChecked(terminal_active)
        self.btn_cabinet_term.setChecked(cabinet_term_active)
        self.btn_find.setChecked(find_active)
        self.btn_text.setChecked(text_active)
        self.btn_rect.setChecked(rect_active)
        self.btn_ellipse.setChecked(ellipse_active)
        self.btn_arrow.setChecked(arrow_active)

    def _build_schematic_export_toolbar(self):
        toolbar = QToolBar(i18n.tr("原理图导出"), self)
        toolbar.setObjectName("schematic_export_toolbar")
        toolbar.setMovable(False)
        toolbar.setAllowedAreas(Qt.ToolBarArea.TopToolBarArea)
        spacer = QWidget(toolbar)
        spacer.setObjectName("schematicToolbarSpacer")
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)

        group = QFrame(toolbar)
        group.setObjectName("schematicExportGroup")
        group.setStyleSheet(
            "QFrame#schematicExportGroup{border:1px solid #b8c0cc;"
            "border-radius:3px;background:transparent;}")
        row = QHBoxLayout(group)
        row.setContentsMargins(3, 0, 3, 0)
        row.setSpacing(2)
        for label, tip, export in (
                ("PDF", "导出原理图 PDF", self.action_export_pdf),
                ("DXF", "导出原理图 DXF", self.action_export_dxf),
                ("XLSX", "导出零部件 BOM（XLSX）",
                 lambda: self.action_export_bom(xlsx_only=True))):
            button = QToolButton(group)
            button.setText(label)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setToolTip(i18n.tr(tip))
            button.clicked.connect(export)
            self._tool_shortcut_buttons["export_" + label.lower()] = button
            theme.style_export_button(button)
            row.addWidget(button)
        toolbar.addWidget(group)
        self.schematic_export_toolbar = toolbar
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)

    def _build_wire_toolbar(self):
        """导线属性工具栏：颜色 / 线宽 / 线型，设置新建导线默认值，也作用于已选中的导线。"""
        tb = _ReorderToolBar("导线属性", self)
        tb.setObjectName("wire_toolbar")
        # 禁止拖动位置（图标条目也不可通过 eventFilter 拖动）
        tb.setMovable(False)
        tb.setAllowedAreas(Qt.ToolBarArea.AllToolBarAreas)
        tb.allow_item_drag = False    # 导线属性条目固定，不参与拖动重排
        self.wire_toolbar = tb
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        self.btn_wire_color = QPushButton()
        self.btn_wire_color.setFixedSize(18, 18)
        self.btn_wire_color.setToolTip("导线颜色")
        self.btn_wire_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_wire_color.clicked.connect(self._pick_wire_color)
        tb.addWidget(self.btn_wire_color)

        self.cb_wire_width = _ToolbarCombo()
        for w in WIRE_LINE_WIDTHS:
            self.cb_wire_width.addItem(f"{w} px", w)
        self.cb_wire_width.setFixedWidth(72)
        self.cb_wire_width.setToolTip("线宽（仅作用于新绘制的导线）")
        self.cb_wire_width.currentIndexChanged.connect(self._apply_default_wire_width)
        tb.addWidget(self.cb_wire_width)

        self.cb_wire_type = _LineTypeCombo(toolbar=True)
        for key, label in WIRE_LINE_TYPES:
            self.cb_wire_type.addItem(label, key)
        self.cb_wire_type.setFixedWidth(122)
        self.cb_wire_type.setToolTip(
            "线型：选中导线 / 矩形 / 椭圆时修改它们的线型；未选中时作为新绘制对象的默认线型")
        self.cb_wire_type.currentIndexChanged.connect(self._apply_wire_props)
        tb.addWidget(self.cb_wire_type)

        spacing_widget = QWidget()
        spacing_row = QHBoxLayout(spacing_widget)
        spacing_row.setContentsMargins(3, 0, 0, 0)
        spacing_row.setSpacing(4)
        spacing_row.addWidget(QLabel(i18n.tr("间距")), 0, Qt.AlignmentFlag.AlignVCenter)
        self.ed_wire_spacing = QLineEdit(spacing_widget)
        self.ed_wire_spacing.setObjectName("wireSpacingInput")
        self.ed_wire_spacing.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.ed_wire_spacing.setStyleSheet("QLineEdit#wireSpacingInput{padding:1px 4px;}")
        self.ed_wire_spacing.setFixedWidth(
            self.ed_wire_spacing.fontMetrics().horizontalAdvance(str(WIRE_SPACING_RANGE[1])) + 16)
        self.ed_wire_spacing.setValidator(QRegularExpressionValidator(
            QRegularExpression("[0-9]{0,3}"), self.ed_wire_spacing))
        self.ed_wire_spacing.setToolTip(i18n.tr("线型间距：100% 为标准间距，数值越大越稀疏"))
        self.ed_wire_spacing.editingFinished.connect(self._commit_wire_spacing)
        spacing_row.addWidget(self.ed_wire_spacing, 0, Qt.AlignmentFlag.AlignVCenter)
        spacing_row.addWidget(QLabel("%"), 0, Qt.AlignmentFlag.AlignVCenter)
        tb.addWidget(spacing_widget)

        # 为导线属性控件保留工具栏布局键。
        tb.set_widget_key(self.btn_wire_color, "wire_color")
        tb.set_widget_key(self.cb_wire_width, "wire_width")
        tb.set_widget_key(self.cb_wire_type, "wire_type")
        tb.set_widget_key(spacing_widget, "wire_spacing")

        # 矩形 / 椭圆的填充由双击图形设置。
        self._sync_wire_toolbar_from_defaults()

    def _restore_default_wire_style(self):
        settings = QSettings()
        saved_color = settings.value("ui/default_wire/color", "", type=str)
        color = QColor(saved_color)
        self.scene.default_wire["color"] = (
            color_to_str(color) if color.isValid() else DEFAULT_SCHEMATIC_WIRE_COLOR)
        shape_color = QColor(settings.value("ui/default_shape_color", saved_color, type=str))
        self.scene.default_shape_color = (
            color_to_str(shape_color) if shape_color.isValid() else WIRE_DEFAULTS["color"])
        for key in ("line_width", "line_type", "line_spacing"):
            default = WIRE_DEFAULTS[key]
            self.scene.default_wire[key] = settings.value(f"ui/default_wire/{key}", default,
                                                          type=type(default))

    def _save_default_wire_style(self):
        settings = QSettings()
        for key in ("color", "line_width", "line_type", "line_spacing"):
            settings.setValue(f"ui/default_wire/{key}", self.scene.default_wire[key])
        settings.setValue("ui/default_shape_color", self.scene.default_shape_color)
        self.scene.update()

    def _sync_wire_toolbar_from_defaults(self):
        """用 scene.default_wire 同步工具栏显示。"""
        dw = self.scene.default_wire
        self._sync_wire_color_button(self._default_toolbar_color())
        idx = self.cb_wire_width.findData(dw.get("line_width", 1.6))
        if idx >= 0:
            self.cb_wire_width.blockSignals(True)
            self.cb_wire_width.setCurrentIndex(idx)
            self.cb_wire_width.blockSignals(False)
        idx = self.cb_wire_type.findData(dw.get("line_type", "solid"))
        if idx >= 0:
            self.cb_wire_type.blockSignals(True)
            self.cb_wire_type.setCurrentIndex(idx)
            self.cb_wire_type.blockSignals(False)
        self._sync_wire_spacing(dw)

    def _sync_wire_spacing(self, style):
        value = line_spacing(style.get("line_spacing"))
        self.ed_wire_spacing.setText(str(value))
        self.ed_wire_spacing.setEnabled(style.get("line_type", "solid") != "solid")
        self.cb_wire_type.set_spacing(value)

    def _selected_line_items(self):
        """当前选中的导线 / 矩形 / 椭圆（线型可作用对象）。"""
        out = []
        for it in self.scene.selectedItems():
            if isinstance(it, (WireItem, ShapeItem)):
                out.append(it)
        return out

    def _sync_line_type_from_selection(self):
        """选中导线/图形时线型下拉自动显示其线型；取消选中恢复之前的默认线型。"""
        items = self._selected_line_items()
        if items:
            key = None
            for it in items:
                if isinstance(it, WireItem):
                    style = it.wire
                else:
                    style = it.element
                key = style.get("line_type")
                if key:
                    break
            idx = self.cb_wire_type.findData(key or "solid")
            if idx >= 0:
                self.cb_wire_type.blockSignals(True)
                self.cb_wire_type.setCurrentIndex(idx)
                self.cb_wire_type.blockSignals(False)
            self._sync_wire_spacing(style)
        else:
            self._sync_wire_toolbar_from_defaults()

    def _picker_fill(self, item):
        """矩形 / 椭圆填充设置：图形化网格调色板 + 自定义色 + 透明度。"""
        default = "#00ffffff"
        cur = str(item.element.get("fill_color") or default)
        c = pick_color_grid(self, cur, i18n.tr("填充颜色"), default_color=default)
        if not c:
            return
        before = self.scene.page_state()
        item.set_fill_color(c if QColor(c).alpha() else "")
        self.scene.push_page_undo(before, "填充设置")
        self._save_current_page()

    def _on_shape_edit(self, item):
        """双击图形：箭头打开箭头属性（颜色/大小/线型），矩形/椭圆打开填充设置。"""
        if item is None:
            return
        self.scene.clearSelection()
        item.setSelected(True)
        if getattr(item, "kind", "") == "arrow":
            self._edit_arrow(item)
            return
        self._picker_fill(item)

    def _edit_arrow(self, item):
        """箭头属性对话框：颜色、箭头大小、线型；确认后写入图元并保存。"""
        before = self.scene.page_state()
        if not edit_arrow_properties(self, item):
            return
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, i18n.tr("修改箭头属性"))
        self._save_current_page()

    def _on_shape_context(self, item, screen_pos):
        """右键箭头打开属性与删除菜单。"""
        if item is None or item.kind != "arrow":
            return
        if not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        menu.addAction("箭头设置…", lambda: self._edit_arrow(item))
        menu.addSeparator()
        menu.addAction("删除图形", self.scene.remove_selected)
        menu.exec(screen_pos)

    def _default_toolbar_color(self):
        if self.scene.mode in ("rect", "ellipse", "arrow"):
            return self.scene.default_shape_color
        return self.scene.default_wire["color"]

    def _pick_wire_color(self):
        """画线颜色：图形化网格调色板（黑白+红橙黄绿青蓝紫粉）+ 自定义色。

        选中导线/图形时以色板上该对象的当前颜色为起点，改完立即作用于选中对象。
        """
        cur = self._default_toolbar_color()
        for it in self.scene.selectedItems():
            if isinstance(it, WireItem):
                cur = it.wire.get("color") or cur
                break
            if isinstance(it, ShapeItem):
                cur = it.element.get("line_color") or cur
                break
            if isinstance(it, TextNoteItem):
                cur = it.element.get("color") or cur
                break
        c = pick_color_grid(self, cur, "导线颜色")
        if c:
            self._set_wire_color(c)

    def _sync_wire_color_button(self, hexv):
        """工具栏色块显示指定颜色（不写颜色编号）。"""
        self.btn_wire_color.setStyleSheet(
            "background-color: %s; border: 1px solid #888; border-radius: 3px;"
            % _display_color(hexv))
        self.btn_wire_color.setText("")
        self.btn_wire_color.setToolTip(
            i18n.trf("导线颜色（{color}）", color=hexv))

    def _set_wire_color(self, hexv):
        """颜色按钮：有选中对象时立即改选中对象；未选中时只改后续新建默认色。

        与线型下拉一致：选中导线 / 矩形 / 椭圆 / 文字时直接写入其工程数据并
        入撤销栈；选中不支持改色的对象（如设备、图片）时给出可读提示。
        """
        if not hexv:
            return
        supported = [it for it in self.scene.selectedItems()
                     if isinstance(it, (WireItem, ShapeItem, TextNoteItem))]
        selected = self.scene.selectedItems()
        if supported:
            before = self.scene.page_state()
            for it in supported:
                if isinstance(it, WireItem):
                    it.set_line_color(hexv)
                elif isinstance(it, ShapeItem):
                    it.set_line_color(hexv)
                else:
                    it.set_style(color=hexv)
            self.scene.mark_dirty()
            self.scene.push_page_undo(before, "修改颜色")
            self.scene.update()
            self._save_current_page()
            self._sync_wire_color_button(hexv)
            skipped = len(selected) - len(supported)
            msg = i18n.trf("已把 {n} 个对象改为颜色 {color}",
                           n=len(supported), color=hexv)
            if skipped:
                msg += i18n.trf("；另有 {n} 个对象不支持改色，已跳过", n=skipped)
            self.statusBar().showMessage(msg, 5000)
            return
        if selected:
            QMessageBox.information(
                self, i18n.tr("不支持改色"),
                i18n.tr("当前选中的对象不支持修改颜色。\n"
                        "请选中导线、矩形 / 椭圆 / 箭头或文字备注后再点颜色按钮。"))
            return
        # 未选中任何对象：只更新后续新建导线 / 图形的默认颜色
        self.scene.default_wire["color"] = hexv
        self.scene.default_shape_color = hexv
        self._save_default_wire_style()
        self._sync_wire_toolbar_from_defaults()

    def _apply_wire_props(self):
        """线型：选中导线 / 矩形 / 椭圆时直接改为所选线型；未选中时写入默认值。

        这样两套流程都成立：
        1) 先选线 → 下拉自动显示该线线型 → 改成其它线型立即作用于该线，
           退出选择后下拉恢复为选择前的默认线型；
        2) 先选线型 → 之后新画的导线 / 图形都用该线型。
        """
        t = self.cb_wire_type.currentData()
        if t is None:
            return
        sel = self._selected_line_items()
        if sel:
            before = self.scene.page_state()
            for it in sel:
                it.set_line_type(t)
            self.scene.mark_dirty()
            self.scene.update()
            self.scene.push_page_undo(before, i18n.tr("线型"))
            self._save_current_page()
            self._sync_line_type_from_selection()
            return
        self.scene.default_wire["line_type"] = t
        self._sync_wire_spacing(self.scene.default_wire)
        self.scene.update()
        self._save_default_wire_style()

    def _apply_default_wire_width(self):
        width = self.cb_wire_width.currentData()
        if width is not None:
            self.scene.default_wire["line_width"] = float(width)
            self._save_default_wire_style()

    def _commit_wire_spacing(self):
        text = self.ed_wire_spacing.text()
        value = line_spacing(text) if text else self.cb_wire_type.spacing
        self.ed_wire_spacing.setText(str(value))
        if value != self.cb_wire_type.spacing:
            self._apply_wire_spacing(value)

    def _apply_wire_spacing(self, value):
        self.cb_wire_type.set_spacing(value)
        selected = self._selected_line_items()
        if selected:
            before = self.scene.page_state()
            for item in selected:
                style = item.wire if isinstance(item, WireItem) else item.element
                style["line_spacing"] = value
            self.scene.mark_dirty()
            self.scene.push_page_undo(before, i18n.tr("线型间距"))
            self._save_current_page()
        else:
            self.scene.default_wire["line_spacing"] = value
            self._save_default_wire_style()
        self.scene.update()

    def _add(self, menu, text, slot, shortcut=None):
        a = QAction(text, self)
        if shortcut is not None:
            a.setShortcut(shortcut)
        a.triggered.connect(slot)
        menu.addAction(a)
        self._menu_actions.append(a)
        return a

    def _connect(self):
        self.page_tree.page_selected.connect(self._switch_page)
        self.page_tree.page_order_changed.connect(self._refresh_frame_numbers)
        self.page_tree.page_frame_edit_requested.connect(self._edit_page_frame_content_for)
        self.page_tree.cross_ref_jump.connect(self._jump_to_cross_ref)
        self.page_tree.cross_block_jump.connect(self._jump_to_cross_block)
        # 图纸导航顶部「封面」：选中即显示项目封面，双击/右键编辑项目信息
        self.page_tree.cover_selected.connect(self._show_cover)
        self.page_tree.cover_edit_requested.connect(self._edit_cover_info)
        self.scene.mode_changed.connect(self._on_scene_mode_changed)
        self.scene.wire_found.connect(self._on_wire_found)
        # 元件结构变化（放置/删除/撤销）→ 立即刷新元件列表，点位图标实时变红/变绿
        self.scene.elements_changed.connect(self._on_scene_elements_changed)
        # 元件/导线变化（含删除线束）→ 线束导航同步重建，避免删除后导航仍残留旧线束
        self.scene.elements_changed.connect(self._mark_wire_nav_dirty)
        # 双击柜内/柜外分界线 → 打开编辑对话框调整位置
        self.scene.divider_double_clicked.connect(
            lambda d: self._edit_divider(d.get("id")) if d.get("id") else None)
        # 双击图框（含右下角图纸名称）→ 只改当前页的图框内容
        self.scene.frame_edit_requested.connect(self._edit_page_frame_content)
        self.scene.page_changed.connect(
            lambda: self._refresh_timer.start(250 if self._placing_terminal_point else 120))
        # 导线增删改 / 跨接点变化都会 mark_dirty：线束导航索引实时重建
        self.scene.page_changed.connect(self._mark_wire_nav_dirty)
        self.scene.cross_block_edit.connect(self._edit_cross_block)
        self.scene.cross_table_settings_requested.connect(lambda: self.action_settings("跨接块点位备注表"))
        self.scene.cross_point_edit.connect(self._edit_cross_point)
        self.scene.text_note_edit.connect(self._edit_text_note)
        self.device_list.itemDoubleClicked.connect(self._on_device_double_click)
        self.device_list.customContextMenuRequested.connect(self._device_list_menu)
        # 元件列表选中节点后按 Delete 直接删除（零部件 / 文件夹）
        self.act_del_tree = QAction("删除所选（零部件 / 文件夹）", self.device_list)
        self.act_del_tree.setShortcut(QKeySequence("Delete"))
        self.act_del_tree.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.act_del_tree.triggered.connect(self._delete_device_tree_selection)
        self.device_list.addAction(self.act_del_tree)
        self.lib_panel.edit_requested.connect(self._edit_device_in_library)
        self.lib_panel.open_library_requested.connect(lambda scope: self.action_library(scope=scope))
        self.lib_panel.library_changed.connect(self._on_library_changed)
        self.view.context_requested.connect(self._canvas_menu)
        self.view.dropped_part.connect(self._on_dropped_part)
        self.view.dropped_image.connect(self._on_dropped_image)
        self.scene.wire_double_clicked.connect(self._edit_wire_props)
        # 双击画布插头/点位 → 元件列表对应节点紫色定位；点击空白 / Esc 恢复
        self.scene.device_instance_double_clicked.connect(
            self._on_canvas_instance_double_clicked)
        self.scene.instance_highlight_cleared.connect(self._clear_tree_highlight)
        self.scene.cross_ref_clicked.connect(self._on_cross_ref_clicked)
        self.scene.wire_annotate_requested.connect(self._annotate_wire_bundle)
        self.scene.wire_branch_annotate_requested.connect(self._branch_annotate_wire)
        self.scene.wire_break_requested.connect(self._wire_break_at)
        # 任意手动断开入口（中断工具 / 打断连接点）统一弹窗重设线号
        self.scene.wire_split_done.connect(self._on_wires_split)
        self.scene.inline_wire_number_needed.connect(
            lambda segment, original: self._prompt_split_designations([segment], original, inline=True))
        # 断开时按电气网络（含跨接点/跨接块的另一页）查询已有线号
        self.scene.network_designation_resolver = self._split_network_designation
        self.scene.inline_network_resolver = self._inline_network
        self.scene.wire_glue_requested.connect(self._wire_glue_pick)
        self.scene.glue_target_chosen.connect(self._glue_two_wires)
        self.scene.trim_rejected.connect(lambda msg: self.statusBar().showMessage(msg, 3500))
        self.scene.terminal_point_requested.connect(self._terminal_place_next)
        self.scene.net_ensure = self._ensure_net
        self.scene.undo_callback = self._push_undo
        # 跨图纸点位/插头唯一性：放置前统一由主窗口校验（含其它图纸与当前页实时内容）
        self.scene.placement_guard = self._check_placement_conflict
        self.scene.cross_nets_changed = self._on_cross_nets_changed
        self.scene.selectionChanged.connect(self._sync_align_buttons)
        # 选中元件 → 刷新交叉引用列表
        self.scene.selectionChanged.connect(self._refresh_cross_ref_panel)
        self.scene.xref_note_edit.connect(self._edit_xref_note)
        self.scene.xref_note_activate.connect(self._goto_xref_target)
        self.scene.xref_note_menu.connect(self._xref_note_context_menu)
        self.scene.device_remark_changed.connect(self._save_current_page)
        self.scene.cross_ref_provider = self._cross_ref_label_for_item
        # 选中导线 / 图形时线型下拉跟随其线型，取消选中恢复默认线型
        self.scene.selectionChanged.connect(self._sync_line_type_from_selection)
        self.scene.shape_edit.connect(self._on_shape_edit)
        self.scene.shape_context.connect(self._on_shape_context)
        self.scene.image_context.connect(self._on_image_context)
        # 查找模式下主窗口被隔离时，Esc 仍可退出模式（不必先切回其它模式）
        self.act_exit_mode = QAction("退出当前模式", self)
        self.act_exit_mode.setShortcut(QKeySequence("Esc"))
        self.act_exit_mode.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.act_exit_mode.triggered.connect(self._exit_current_mode)
        self.addAction(self.act_exit_mode)

    # ---------- Undo / Redo ----------
    @staticmethod
    def _shortcut_tip(act):
        seq = act.shortcut().toString()
        return f"{act.text()}（{seq}）" if seq else act.text()

    def _sync_undo_buttons(self):
        """按历史记录更新编辑菜单及操作栏的撤销/重做。"""
        ro = self._archive_view is not None or bool(getattr(self, "_find_lock_stage", None))
        can_undo = bool(self._undo_stack) and not ro
        can_redo = bool(self._redo_stack) and not ro
        if getattr(self, "act_undo", None) is not None:
            self.act_undo.setEnabled(can_undo)
            label = self._op_label(self._undo_stack[-1]) if can_undo else ""
            self.act_undo.setText(i18n.trf("可撤销：{op}", op=label) if label
                                  else i18n.tr("撤销"))
            self.act_undo.setToolTip(self._shortcut_tip(self.act_undo))
        if getattr(self, "act_redo", None) is not None:
            self.act_redo.setEnabled(can_redo)
            label = self._op_label(self._redo_stack[-1]) if can_redo else ""
            self.act_redo.setText(i18n.trf("可重做：{op}", op=label) if label
                                  else i18n.tr("重做"))
            self.act_redo.setToolTip(self._shortcut_tip(self.act_redo))

    def _push_undo(self, rec):
        self._undo_stack.append(rec)
        self._redo_stack.clear()
        if len(self._undo_stack) > self._max_undo:
            self._undo_stack = self._undo_stack[-self._max_undo:]
        self._sync_undo_buttons()

    def _push_part_update(self, part_id, before, after, label, references=None):
        """元件名称/型号/属性修改入撤销栈（数据库字段级快照）。"""
        keys = ("name", "kind", "device_id", "cabinet_id", "link_cabinet_id",
                "mounting", "remark", "connector_id", "part_folder_id", "quantity", "pin_remarks",
                "text_color")
        before_fields = {k: before.get(k) for k in keys if before.get(k) != after.get(k)}
        after_fields = {k: after.get(k) for k in keys if before.get(k) != after.get(k)}
        if not before_fields and not (references and any(references.values())):
            return
        self._push_undo({
            "op": "part_update", "label": label, "part_id": part_id,
            "before": before_fields, "after": after_fields, "references": references,
        })

    # ---------- 交叉引用 ----------
    def _all_pages_with_current(self):
        """全部页面快照；当前页用画布实时数据（未保存的改动也能跨页引用）。"""
        pages = self.db.list_pages()
        if self.current_page_id is not None:
            for page in pages:
                if page.get("id") == self.current_page_id:
                    page["elements"] = self.scene.serialize()
                    page["wires"] = self.scene.serialize_wires()
                    break
        return pages

    def _collect_cross_ref(self):
        parts = {p["id"]: p for p in self.db.list_project_parts()}
        pages = self._all_pages_with_current()
        contexts = {}

        def part_context(part_id):
            if part_id not in contexts:
                contexts[part_id] = self.db.get_part_context(part_id)
            return contexts[part_id]

        occs = collect_occurrences(pages, parts, context_fn=part_context)
        index = build_cross_ref_index(occs)
        # 单体元件不做交叉引用：不能作为目标，也不显示其它出现处
        by_uid = {o.get("uid"): o for o in occs if cross_ref_token(o)}
        return index, by_uid

    def _refresh_cross_ref_index(self):
        try:
            self._cross_ref_index, self._cross_by_uid = self._collect_cross_ref()
        except Exception:
            self._cross_ref_index, self._cross_by_uid = {}, {}
        if self.scene is not None:
            self.scene.update()   # 元件旁的交叉引用标注重绘

    def _on_elements_changed_xref(self):
        self._refresh_cross_ref_index()
        self._refresh_cross_ref_panel()

    def _on_scene_elements_changed(self):
        if self._placing_terminal_point:
            self._terminal_refresh_pending = True
            self._refresh_timer.start(250)
            return
        self._refresh_timer.stop()
        self._flush_scene_refresh(elements_changed=True)

    def _flush_scene_refresh(self, *, elements_changed=False):
        terminal_refresh = self._terminal_refresh_pending
        self._terminal_refresh_pending = False
        self.refresh_device_list()
        if elements_changed or terminal_refresh:
            self._on_elements_changed_xref()
        if terminal_refresh:
            self._mark_wire_nav_dirty()

    def _cross_ref_label_for_item(self, item):
        occ = getattr(self, "_cross_by_uid", {}).get(item.element.get("uid"))
        if occ is None:
            return ""
        return cross_ref_label(self._cross_ref_index, occ)

    def _selected_device_item(self):
        for it in self.scene.selectedItems():
            if isinstance(it, DeviceItem):
                return it
        return None

    def _refresh_cross_ref_panel(self, *_):
        tree = getattr(self, "xref_tree", None)
        if tree is None:
            return
        tree.clear()
        item = self._selected_device_item()
        if item is None or not getattr(self, "_cross_by_uid", {}):
            return
        occ = self._cross_by_uid.get(item.element.get("uid"))
        if occ is None:
            self._refresh_cross_ref_index()
            occ = getattr(self, "_cross_by_uid", {}).get(item.element.get("uid"))
        if occ is None:
            return
        others = cross_ref_others(self._cross_ref_index, occ)
        for other in others:
            row = QTreeWidgetItem([
                str(other.get("page_name") or ""),
                f"({round(float(other.get('x') or 0))}, {round(float(other.get('y') or 0))})",
                str(other.get("conn_model") or ""),
            ])
            row.setData(0, Qt.ItemDataRole.UserRole, {
                "page_id": other.get("page_id"), "uid": other.get("uid")})
            tree.addTopLevelItem(row)
        if tree.topLevelItemCount() == 0:
            hint = QTreeWidgetItem([i18n.tr("（该元件没有其它图纸页出现处）"), "", ""])
            hint.setFlags(Qt.ItemFlag.NoItemFlags)
            tree.addTopLevelItem(hint)
        tree.resizeColumnToContents(0)
        tree.resizeColumnToContents(1)

    def _on_xref_double_clicked(self, item, _col=0):
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not data:
            return
        self._jump_to_occurrence(data.get("page_id"), data.get("uid"))

    def _xref_menu(self, pos):
        """交叉引用列表右键：一键展开 / 一键折叠。"""
        menu = QMenu(self)
        add_expand_collapse_actions(menu, self.xref_tree)
        menu.exec(self.xref_tree.viewport().mapToGlobal(pos))

    def _jump_to_occurrence(self, page_id, uid):
        """跳到指定页面并居中高亮指定元件（交叉引用/查找共用）。"""
        if page_id is not None and page_id != self.current_page_id:
            self._switch_page(page_id)
        it = self.scene.find_device_item(uid)
        if it is None:
            QMessageBox.information(self, i18n.tr("定位"), i18n.tr("目标元件已不存在。"))
            return False
        self.scene.clearSelection()
        it.setSelected(True)
        try:
            self.view.ensureVisible(it, 80, 80)
        except Exception:
            pass
        self.view.centerOn(it)
        return True

    def _sync_cross_icon(self):
        """跨接按钮：仅按当前子模式（跨接点/跨接块）刷新单一图标，不涉及备注模式。"""
        kind = self._cross_icon_kind()
        active = self.btn_cross.isChecked()
        col = "#a45300" if active else theme.cross_icon_accent()
        self.btn_cross.setIcon(self._mode_icon(kind, col))
        self.btn_cross.setToolTip(
            i18n.tr("跨接：点击切换跨接模式；点右侧小三角选择跨接点 / 跨接块"))

    def _xref_note_candidates(self, uid, el):
        """按粒度规则给出交叉引用候选（排除当前部分）。

        粒度规则（用户口径）：
          - 多页符号：只引用到引脚级，名称 `元件-插头序号-引脚序号`；
          - 端子排：引用到点位级，名称 `元件-端子序号-点位序号`；
          - 分离符号：只引用到插头级，名称 `元件-插头序号`；
          - 单体元件：不提供任何交叉引用候选。
        名称只用元件名称，不掺元件标识/自动编号；候选不带型号字段。
        """
        from .db import resolve_variant
        pid = el.get("part_id")
        import json as _json
        cur_shown = el.get("pins_shown")
        if isinstance(cur_shown, str):
            try:
                cur_shown = _json.loads(cur_shown)
            except (ValueError, TypeError, _json.JSONDecodeError):
                cur_shown = None
        cur = (el.get("connector_id"),
               cur_shown[0] if isinstance(cur_shown, list) and len(cur_shown) == 1 else None)
        try:
            part_obj, full = self._resolve_part(pid)
        except Exception:
            part_obj, full = None, {}
        name = str((part_obj or {}).get("name")
                   or (full or {}).get("name") or "").strip()
        category = str((full or {}).get("category")
                       or (part_obj or {}).get("category") or "")
        variant = resolve_variant(category, (full or {}).get("symbol_variant") or "auto")
        remark = str((part_obj or {}).get("remark") or "")
        conns = {c.get("id"): c for c in ((full or {}).get("connectors") or [])}
        conn_order = {c.get("id"): i + 1
                      for i, c in enumerate((full or {}).get("connectors") or [])}
        placements = self._part_placements().get(pid) or []
        if not name or variant == "simple":
            return []
        # 多页符号 / 端子排按引脚（点位）粒度；分离符号按插头粒度
        pages_with_pins = {o.get("page_id") for o in placements
                           if o.get("pin_id") is not None and o.get("page_id") is not None}
        pin_granularity = (variant in ("multipage", "terminal")
                           or len(pages_with_pins) > 1)
        if variant != "split" and not pin_granularity and len(conns) < 2:
            return []      # 无可引用粒度：不提供候选

        def _plug_name(cdef):
            """插头序号：优先 plug_no；历史数据为空时用插头在设备中的 1 基顺序号。"""
            pn = str(cdef.get("plug_no") or "").strip()
            if pn:
                return pn
            return str(conn_order.get(cdef.get("id")) or "1")

        def _pin_no(cid, pin_id):
            for p in (conns.get(cid) or {}).get("pins") or []:
                if p.get("id") == pin_id:
                    return str(p.get("number") or p.get("name") or pin_id)
            return str(pin_id)

        def _pin_label(cid, pin_id):
            cdef = conns.get(cid) or {}
            if category == "terminal" or variant == "terminal":
                seq = terminal_sequence(cdef, conn_order.get(cid) or "1")
                pin = next((p for p in cdef.get("pins", []) if p.get("id") == pin_id), {})
                return f"{name}-{terminal_pin_label(seq, pin)}"
            seg = _plug_name(cdef)
            return (f"{name}-{seg}-{_pin_no(cid, pin_id)}" if cid is not None
                    else f"{name}-{_pin_no(cid, pin_id)}")

        out = []
        placed_keys = set()
        for o in placements:
            cid, pin_id = o.get("connector_id"), o.get("pin_id")
            placed_keys.add((cid, pin_id))
            if o.get("uid") == uid or (cid, pin_id) == cur:
                continue
            if pin_granularity:
                if pin_id is None:
                    continue
                label = _pin_label(cid, pin_id)
            else:
                if cid is None:
                    continue      # 整件实例：分体式只引用到插头级
                label = f"{name}-{_plug_name(conns.get(cid) or {})}"
            out.append({"uid": o.get("uid"), "connector_id": cid, "pin_id": pin_id,
                        "label": label, "page_id": o.get("page_id"),
                        "page_name": o.get("page_name") or "",
                        "placed": True, "remark": remark})
        if pin_granularity:
            # 未放置引脚也列出置灰
            for cid, c in conns.items():
                for p in (c.get("pins") or []):
                    if (cid, p.get("id")) in placed_keys or (cid, p.get("id")) == cur:
                        continue
                    out.append({"uid": None, "connector_id": cid, "pin_id": p.get("id"),
                                "label": _pin_label(cid, p.get("id")),
                                "page_id": None, "page_name": "",
                                "placed": False, "remark": remark})
        else:
            # 分体式：未放置的插头也列出置灰
            for cid, c in conns.items():
                if cid == cur[0] or (cid, None) in placed_keys:
                    continue
                out.append({"uid": None, "connector_id": cid, "pin_id": None,
                            "label": f"{name}-{_plug_name(c)}",
                            "page_id": None, "page_name": "",
                            "placed": False, "remark": remark})
        return out

    def _edit_xref_note(self, uid, *, ref_uid=None):
        """勾选同元件已放置的其它插头或点位，每条引用生成一个说明框。"""
        item = self.scene.find_device_item(uid)
        if item is None:
            return False
        el = item.element
        entries = self._xref_note_candidates(uid, el)
        notes = self.scene._element_xref_notes(el)
        existing = {n.get("ref_uid"): n for n in notes}
        target = existing.get(ref_uid)
        legacy = ref_uid == "__legacy__"
        dlg = QDialog(self)
        dlg.setWindowTitle(i18n.tr("编辑交叉引用说明…" if target is not None else "添加交叉引用"))
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(i18n.tr("勾选其它插头 / 点位（每条引用生成一个独立说明框）：")))
        tree = QTreeWidget()
        tree.setHeaderLabels([i18n.tr("插头 / 点位"), i18n.tr("图纸页")])
        tree.setRootIsDecorated(False)
        tree.setColumnWidth(0, 280)
        for e in entries:
            placed = e.get("placed", True)
            page = e["page_name"] or ("" if not placed else i18n.tr("未放置"))
            suffix = "" if placed else i18n.tr("（未放置）")
            it = QTreeWidgetItem([e["label"] + suffix, page])
            it.setData(0, Qt.ItemDataRole.UserRole, e)
            ref = e.get("uid")
            if placed:
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Checked if ref in existing
                                 else Qt.CheckState.Unchecked)
            else:
                it.setFlags(Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
                sub = QBrush(QColor(theme.palette(theme.current())["sub"]))
                it.setForeground(0, sub)
                it.setForeground(1, sub)
            tree.addTopLevelItem(it)
            if ref_uid is not None and ref == ref_uid:
                tree.setCurrentItem(it)
                tree.scrollToItem(it)
        tree.setMinimumHeight(180)
        lay.addWidget(tree)
        lay.addWidget(QLabel(i18n.tr("引用说明" if legacy else "附加备注（可选，追加到每条说明末尾）：")))
        remark = QPlainTextEdit()
        remark.setFixedHeight(56)
        initial = target if target is not None else next(iter(existing.values()), {})
        remark.setPlainText(str(initial.get("text" if legacy else "extra") or ""))
        lay.addWidget(remark)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        before = self.scene.page_state()
        extra = str(remark.toPlainText() or "").strip()
        if target is not None:
            if legacy:
                target["text"] = extra
            else:
                self._set_xref_extra(target, extra)
        checked = set()
        for i in range(tree.topLevelItemCount()):
            it = tree.topLevelItem(i)
            e = it.data(0, Qt.ItemDataRole.UserRole) or {}
            if not e.get("placed", True):
                continue
            if it.checkState(0) == Qt.CheckState.Checked and e.get("uid"):
                checked.add(e["uid"])
        # toggle：保留仍勾选的、取消未勾选的、新增刚勾选的
        new_notes = [note for note in notes if note.get("ref_uid") == "__legacy__"]
        base_x = float(el.get("x", 0) or 0) + 70
        base_y = float(el.get("y", 0) or 0) - 40
        n_new = 0
        for e in entries:
            ref = e.get("uid")
            if not ref or not e.get("placed", True):
                continue
            old = existing.get(ref)
            if ref in checked:
                if old is not None:
                    new_notes.append(old)
                else:
                    slot = n_new
                    n_new += 1
                    new_notes.append({
                        "ref_uid": ref, "label": e["label"],
                        "text": self._xref_note_text(e, extra),
                        "extra": extra,
                        "x": base_x + slot * 8, "y": base_y + slot * 46})
        self._write_xref_notes(el, new_notes)
        self.scene.refresh_cross_ref_notes()
        self.scene.push_page_undo(before, "修改交叉引用说明")
        self._save_current_page()
        return True

    @staticmethod
    def _set_xref_extra(note, extra):
        previous = str(note.get("extra") or "")
        if previous == extra:
            return
        text = str(note.get("text") or "")
        if previous:
            if text == previous:
                text = ""
            else:
                text = text.removesuffix("\n" + previous)
        note["text"] = "\n".join(filter(None, (text, extra)))
        note["extra"] = extra

    @staticmethod
    def _xref_note_text(e, extra=""):
        """说明文字：首行固定 `交叉引用：`，其后每个引用项一行，再附元件备注/附加备注。

        不写型号行，也不掺元件标识/自动编号；名称只用 `元件-插头[-引脚]`。
        """
        lines = ["交叉引用：", str(e.get("label") or "").strip()]
        rk = str(e.get("remark") or "").strip()
        if rk:
            lines.append(f"备注 {rk}")
        if extra:
            lines.append(extra)
        return "\n".join(lines)

    @staticmethod
    def _write_xref_notes(element, notes):
        for note in notes:
            note.pop("hidden", None)
        element["xref_notes"] = notes
        for key in ("xref_note", "xref_note_hidden", "xref_note_x", "xref_note_y"):
            element.pop(key, None)

    def _xref_note_context_menu(self, uid, ref_uid, screen_pos):
        item = self.scene.find_device_item(uid)
        if item is None:
            return
        notes = self.scene._element_xref_notes(item.element)
        note = next((entry for entry in notes if entry.get("ref_uid") == ref_uid), None)
        if note is None:
            return
        menu = QMenu(self)
        act_edit = menu.addAction(i18n.tr("编辑交叉引用说明…"))
        act_style = menu.addAction(i18n.tr("交叉引用说明样式…"))
        chosen = menu.exec(screen_pos)
        if chosen is act_edit:
            self._edit_xref_note(uid, ref_uid=ref_uid)
        elif chosen is act_style:
            self._edit_xref_style(item.element, notes, note)

    def _edit_xref_style(self, element, notes, note):
        from .canvas import XREF_NOTE_COLORS, xref_note_style
        st = xref_note_style(note.get("style"))
        dlg = QDialog(self)
        dlg.setWindowTitle(i18n.tr("交叉引用说明样式"))
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        font_cb = QFontComboBox()
        font_cb.setCurrentFont(QFont(st["family"] or self.font().family()))
        form.addRow(i18n.tr("字体："), font_cb)
        formatting = TextFormatButtons(st, dlg)
        form.addRow(i18n.tr("文字格式"), formatting)
        size_sp = QDoubleSpinBox()
        size_sp.setRange(5.0, 48.0)
        size_sp.setDecimals(1)
        size_sp.setSingleStep(0.5)
        size_sp.setValue(float(st["size"]))
        form.addRow(i18n.tr("字号："), size_sp)
        colors = {"text": QColor(st["text"]),
                  "border": QColor(st["border"]),
                  "bg": QColor(st["bg"])}
        buttons = {}

        def _pick(key, title):
            color = pick_color_grid(dlg, color_to_str(colors[key]), title,
                                    default_color=XREF_NOTE_COLORS[key])
            if color:
                colors[key] = QColor(color)
                _sync_buttons()

        def _sync_buttons():
            for key, button in buttons.items():
                color = colors[key]
                button.setText(color_to_str(color))
                button.setStyleSheet("background:%s; border:1px solid #888; min-width:64px;"
                                     % css_background(color))

        for key, label in (("text", i18n.tr("文字颜色：")),
                           ("border", i18n.tr("框线颜色：")),
                           ("bg", i18n.tr("框背景色："))):
            b = QPushButton()
            b.clicked.connect(lambda _=False, k=key, t=label: _pick(k, t))
            buttons[key] = b
            form.addRow(label, b)
        _sync_buttons()
        lay.addLayout(form)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                               | QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Save).setText(i18n.tr("保存"))
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addWidget(box)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        before = self.scene.page_state()
        note["style"] = {"family": font_cb.currentFont().family(), "size": size_sp.value(),
                         **formatting.values(),
                         **{key: color_to_str(color) for key, color in colors.items()}}
        self._write_xref_notes(element, notes)
        self.scene.refresh_cross_ref_notes()
        self.scene.push_page_undo(before, "交叉引用说明样式")
        self._save_current_page()

    def _goto_xref_target(self, uid, ref_uid):
        """跳到交叉引用目标元件所在图纸页并定位到它附近。"""
        item = self.scene.find_device_item(uid)
        if item is None:
            return
        if not ref_uid or ref_uid == "__legacy__":
            candidates = [entry for entry in self._xref_note_candidates(uid, item.element)
                          if entry.get("placed") and entry.get("uid")]
            if len(candidates) == 1:
                target = candidates[0]
                self._jump_to_occurrence(target.get("page_id"), target["uid"])
            else:
                QMessageBox.information(self, i18n.tr("定位"),
                                        i18n.tr("此交叉引用没有可唯一定位的目标。"))
            return
        pid = item.element.get("part_id")
        for occ in self._part_placements().get(pid, []):
            if occ.get("uid") == ref_uid:
                self._jump_to_occurrence(occ.get("page_id"), ref_uid)
                return
        # 兜底：用当前页尝试
        self._jump_to_occurrence(self.current_page_id, ref_uid)

    def _delete_xref_note(self, uid, ref_uid):
        """删除一条交叉引用说明，支持撤销。"""
        item = self.scene.find_device_item(uid)
        if item is None:
            return
        el = item.element
        before = self.scene.page_state()
        if isinstance(el.get("xref_notes"), list):
            el["xref_notes"] = [n for n in el["xref_notes"] if n.get("ref_uid") != ref_uid]
        elif ref_uid == "__legacy__":
            el["xref_note"] = ""
            el.pop("xref_note_x", None)
            el.pop("xref_note_y", None)
        self.scene.refresh_cross_ref_notes()
        self.scene.push_page_undo(before, "删除交叉引用说明")
        self._save_current_page()


    def _undo(self):
        if not self._undo_stack or self._archive_view is not None:
            return
        rec = self._undo_stack[-1]
        reason = self._undo_redo_placement_conflict(rec, reverse=False)
        if reason:
            QMessageBox.information(self, i18n.tr("插头/点位唯一"),
                                    i18n.tr("无法撤销：") + reason)
            return
        rec = self._undo_stack.pop()
        self._redo_stack.append(rec)
        self._apply_undo(rec, reverse=False)
        self._mark_wire_nav_dirty()
        self._sync_undo_buttons()
        self.statusBar().showMessage(
            i18n.trf("已撤销：{label}", label=self._op_label(rec)), 3000)

    def _redo(self):
        if not self._redo_stack or self._archive_view is not None:
            return
        rec = self._redo_stack[-1]
        reason = self._undo_redo_placement_conflict(rec, reverse=True)
        if reason:
            QMessageBox.information(self, i18n.tr("插头/点位唯一"),
                                    i18n.tr("无法重做：") + reason)
            return
        rec = self._redo_stack.pop()
        self._undo_stack.append(rec)
        self._apply_undo(rec, reverse=True)
        self._mark_wire_nav_dirty()
        self._sync_undo_buttons()
        self.statusBar().showMessage(
            i18n.trf("已重做：{label}", label=self._op_label(rec)), 3000)

    @staticmethod
    def _op_label(rec):
        if not rec:
            return ""
        if rec.get("label"):
            return i18n.tr(str(rec.get("label")))
        op = rec.get("op", "")
        if op == "page_snapshot":
            return i18n.tr("绘图操作")
        return i18n.tr({
            "remove_device": "删除元件",
            "add_device": "放置元件",
            "remove_wire": "删除导线",
            "add_wire": "添加导线",
            "wire_annotate": "线号标注",
            "archive_overwrite": "正式版覆盖当前图纸",
            "part_update": "修改元件属性",
        }.get(op, op or "编辑"))

    def _apply_undo(self, rec, reverse):
        op = rec.get("op")
        if op == "archive_overwrite":
            # 正式版覆盖当前图纸：撤销 = 恢复覆盖前内容，重做 = 再次覆盖
            data = rec["before"] if not reverse else rec["after"]
            page_id = rec["page_id"]
            self.db.set_page_elements(page_id, data.get("elements", []))
            self.db.set_page_wires(page_id, data.get("wires", []))
            if self.current_page_id == page_id:
                self.scene.load_elements(deepcopy(data.get("elements", [])), self._resolve_part,
                                         deepcopy(data.get("wires", [])))
                self.scene.select_uids(data.get("selected"))
                self.refresh_device_list()
                self._reload_dividers()
            else:
                self._switch_page(page_id)
            return
        if op == "page_snapshot":
            # 整页快照：撤销 = 恢复 before，重做 = 恢复 after
            # （覆盖删除/移动/旋转/镜像/属性编辑等全部画图指令）
            direction = "after" if reverse else "before"
            data = rec[direction]
            pid = data.get("page_id")
            if rec.get("reference_parts"):
                from .reference_parts import restore_parts
                restore_parts(self.db, rec["reference_parts"], reverse)
                self.part_cache.clear()
            related_pages = rec.get("related_pages")
            if related_pages is not None:
                if (self.current_page_id != pid
                        and all(page["page_id"] != self.current_page_id for page in related_pages)):
                    self._save_current_page()
                for page in related_pages:
                    snapshot = page[direction]
                    self.db.set_page_elements(page["page_id"], snapshot["elements"])
                    self.db.set_page_wires(page["page_id"], snapshot["wires"])
            if pid is None or pid == self.current_page_id:
                self.scene.load_elements(deepcopy(data.get("elements", [])), self._resolve_part,
                                         deepcopy(data.get("wires", [])))
                self.scene.select_uids(data.get("selected"))
                self.refresh_device_list()
                self._reload_dividers()
                self._save_current_page()
                self._refresh_cross_ref_tree()
            else:
                self.db.set_page_elements(pid, data.get("elements", []))
                self.db.set_page_wires(pid, data.get("wires", []))
                self._switch_page(pid, save_current=related_pages is None)
                self.scene.select_uids(data.get("selected"))
            return
        if op == "part_update":
            part_id = rec.get("part_id")
            direction = "after" if reverse else "before"
            fields = rec.get(direction)
            references = rec.get("references")
            if part_id is not None and (fields or references):
                try:
                    if references:
                        self._save_current_page()
                    self.db.update_project_part(
                        part_id, reference_changes=(references, direction) if references else None,
                        **fields)
                except ValueError as exc:
                    QMessageBox.warning(self, i18n.tr("无法撤销"), str(exc))
                    return
                self.part_cache.pop(part_id, None)
                self._refresh_replaced_part_views(references)
            return
        if op == "wire_annotate":
            pages = rec.get("pages")
            if pages:
                for p in pages:
                    data = p["after"] if reverse else p["before"]
                    pid = p.get("page_id")
                    if pid == self.current_page_id:
                        self.scene.restore_wires(data)
                        if p.get("selected") is not None:
                            self.scene.select_uids(p["selected"])
                        self.refresh_device_list()
                    else:
                        self.db.set_page_wires(pid, data)
            elif rec.get("before") is not None:
                data = rec["after"] if reverse else rec["before"]
                if rec.get("page_id") == self.current_page_id or rec.get("page_id") is None:
                    self.scene.restore_wires(data)
                    self.refresh_device_list()
                else:
                    self.db.set_page_wires(rec.get("page_id"), data)
            self._save_current_page()
            return
        if op == "add_device":
            if not reverse:
                self._remove_device_by_uid(rec["uid"])
            else:
                self.scene.addItem_back_from_dict(rec["element"], self._resolve_part)
        elif op == "remove_device":
            if not reverse:
                self.scene.addItem_back_from_dict(rec["element"], self._resolve_part)
                for wd in rec.get("wires", []) or []:
                    self.scene.addWire_from_dict(wd)
            else:
                self._remove_device_by_uid(rec["uid"])
        elif op == "add_wire":
            if rec.get("before") is not None:
                # 快照恢复：连同 normalize_junctions 对既有导线的拆分/合并一起回滚
                self.scene.restore_wires(rec["before"] if not reverse else rec["after"])
            elif not reverse:
                self._remove_wire_by_uid(rec["uid"])
            else:
                self.scene.addWire_from_dict(rec["wire_dict"])
        elif op == "remove_wire":
            if not reverse:
                self.scene.addWire_from_dict(rec["wire_dict"])
                # 挂在该导线上的辅助接线一并恢复（否则点位“已连接”状态丢失）
                for wd in rec.get("aux_wires", []) or []:
                    self.scene.addWire_from_dict(wd)
            else:
                self._remove_wire_by_uid(rec["uid"])
        self._save_current_page()

    def _remove_device_by_uid(self, uid):
        from .canvas import DeviceItem, WireItem
        import json as _json
        uids = {uid}
        is_point = False
        for it in list(self.scene.items()):
            if isinstance(it, DeviceItem) and it.element.get("uid") in uids:
                # 单引脚“点位”：pins_shown 解析后只有一个引脚
                shown = it.element.get("pins_shown")
                try:
                    arr = _json.loads(shown) if isinstance(shown, str) else shown
                except (ValueError, TypeError, _json.JSONDecodeError):
                    arr = None
                is_point = isinstance(arr, list) and len(arr) == 1
                # 同时删除与其相连的 WireItem；点位只删自身 aux_base 辅助接线，
                # 保留它接入的正常导线（与 remove_device 一致）
                for w in list(self.scene.items()):
                    if isinstance(w, WireItem):
                        a_el = (w.wire.get("a") or {}).get("el")
                        b_el = (w.wire.get("b") or {}).get("el")
                        if a_el not in uids and b_el not in uids:
                            continue
                        if is_point and not w.wire.get("aux_base"):
                            continue
                        self.scene.removeItem(w)
                self.scene.removeItem(it)
        if is_point:
            # 删除点位后清理残留并口，避免“幽灵”连接点
            try:
                self.scene.normalize_junctions()
            except Exception:
                pass
        self.scene.invalidate_wire_crossings()
        self.scene._pin_conn_cache = None
        self.scene.mark_dirty()
        self.scene.update()
        # 撤销/重做删除后立即刷新元件列表的点位红/绿状态
        self.scene.elements_changed.emit()

    def _remove_wire_by_uid(self, uid):
        from .canvas import WireItem
        for it in list(self.scene.items()):
            if isinstance(it, WireItem) and it.wire.get("uid") == uid:
                self.scene.removeItem(it)
                break
        # 重做删除时同样清理挂在该导线上的辅助接线（否则点位仍显示已连接）
        self.scene.prune_aux_wires({uid})
        self.scene.invalidate_wire_crossings()
        self.scene.update()      # 点位“已连接”颜色同步刷新
        self.scene.mark_dirty()

    # ---------- 工程生命周期 ----------
    def _after_db_change(self):
        self.recovery.track()
        self._refresh_timer.stop()
        self._terminal_refresh_pending = False
        self._parts_filter_timer.stop()
        with QSignalBlocker(self.parts_search):
            self.parts_search.clear()
        self._parts_browse_expanded = None
        self.device_list.clear()
        self.wire_nav_search.clear()
        self.wire_nav.rebuild({})
        self._cut_schematic_parts = []
        self._cut_schematic_wires = []
        self.scene.drawing_languages = drawing_languages.for_project(self.db)
        # 打开/新建工程时关闭查找窗口（它绑定的是旧数据库）
        if self._find_win is not None:
            self._find_win.close()
        if self._harness_win is not None:
            self._harness_win.close()
        if self._layout_win is not None:
            self._layout_win.close()
            self._layout_win = None
        if self._hole_win is not None:
            self._hole_win.close()
            self._hole_win = None
        # 旧工程空壳线标：在加载任何图纸之前修好，避免打开后又被旧场景覆盖
        fixed, cleaned, styled = self._repair_empty_wire_labels()
        self.device_cache.clear()
        self.part_cache.clear()
        self._last_cabinet_id = None
        self._terminal_place_state = None
        self.page_tree.set_db(self.db)
        self.lib_panel.set_db(self.db)
        self.refresh_asset_list()
        # 画布持有工程库引用（图片素材等按当前工程库读取），换工程时必须同步
        self.scene.db = self.db
        self.scene.reload_frame(self.db.get_frame_settings())
        self.current_page_id = None
        self.scene.page_id = None
        self.scene.load_elements([], self._resolve_part)
        # 重开工程：历史记录清空（旧工程的对象引用不应继续可撤销）
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._cross_ref_index = {}
        self._cross_by_uid = {}
        self._sync_undo_buttons()
        self._refresh_cross_ref_panel()
        self._reload_dividers()
        # 打开工程后检测历史重复点位（不静默删除，由用户选择处理方式）
        self._check_historical_duplicates()
        # 初始页面：不直接打开图纸，由用户新建图纸或打开历史图纸
        self._show_welcome()
        self._sync_divider_button()
        self._update_title()
        self._mark_wire_nav_dirty()
        if fixed or cleaned or styled:
            self.statusBar().showMessage(i18n.trf(
                "已修复 {f} 处空线标，清理 {c} 处残留标注，补全 {s} 处线标颜色/线径",
                f=fixed, c=cleaned, s=styled), 8000)

    def _update_title(self):
        if self.db.path:
            name = os.path.basename(self.db.path) + " — "
        else:
            name = i18n.tr("未命名工程* — ")
        self.setWindowTitle(f"{name}{i18n.tr('OrangeCircuit 电气原理图')}")

    def _project_file_stem(self):
        """当前工程文件名（去扩展名），用于所有导出文件的默认名。"""
        return project_name(self.db)

    # ---------- 数据访问 ----------
    def _get_device(self, device_id):
        if device_id not in self.device_cache:
            self.device_cache[device_id] = self.db.get_device_full(device_id)
        return self.device_cache[device_id]

    def _resolve_part(self, part_id):
        """part_id -> (part, device_full)，带缓存；柜子零部件会附带 cabinet_symbol。"""
        if part_id not in self.part_cache:
            self.part_cache[part_id] = self.db.get_part_context(part_id)
        part, dev = self.part_cache[part_id]
        if part and part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            cab = self.db.get_cabinet(part["link_cabinet_id"])
            if cab and cab.get("symbol"):
                part["cabinet_symbol"] = cab["symbol"]
        return part, dev

    def _get_part(self, part_id):
        return self._resolve_part(part_id)[0]

    # ---------- 页面切换与保存 ----------
    def _refresh_frame_numbers(self):
        if self.current_page_id is not None:
            numbers = self.db.schematic_page_numbers().get(self.current_page_id)
            if numbers:
                self.scene.frame_cfg.update(numbers)
                self.scene.update()

    def _switch_page(self, page_id, *, save_current=True):
        self._refresh_timer.stop()
        self._terminal_refresh_pending = False
        self.page_tree.select_page(page_id)
        if self._archive_view is not None:
            # 从读档视图切页：退出只读，且读档内容绝不写回实时图纸
            self._exit_archive_view(reload_page=False)
            self.current_page_id = None
        if save_current and self.current_page_id is not None:
            self._save_current_page()
            # 切页前合并跨接点/跨接块网络（含刚画完的线）
            self._resolve_cross_nets()
        self.current_page_id = page_id
        self.scene.page_id = page_id
        page = self.db.get_page(page_id)
        self.scene.set_page_name(page["name"] if page else "")
        # 图框内容按页独立：换页即切换该页自己的标题栏内容
        self.scene.reload_frame(self.db.frame_cfg_for_page(page_id))
        self.scene.set_archive_banner(None)   # 普通图纸：清除正式版顶部说明
        self.scene.load_elements(page["elements"] if page else [], self._resolve_part,
                                 page["wires"] if page else [])
        # 级联删除兜底：其它页删除被引部分后，本页指向它的说明条目在加载时清理
        if self._prune_dangling_xref_notes():
            self._save_current_page()
        # 查找模式：切到哪一页就重放该页命中的绿色点画线（含该线束在该页的全部相连导线）
        if self._find_highlight:
            self._apply_page_find_highlight(page_id)
        self._reload_dividers()
        self.refresh_device_list()
        self._refresh_cross_ref_tree()
        if self._find_win is not None:
            self._find_win.sync_page(page_id)
        self._refresh_cross_ref_index()
        self._refresh_cross_ref_panel()
        self.center_stack.setCurrentIndex(1)
        # 切页视为退出标注模式，并统一恢复默认光标（避免带页残留标注笔形光标）
        if self.scene.mode in ("annotate", "branch_annot"):
            self.scene.set_mode("select")
        try:
            self.view.apply_mode_cursor()
        except Exception:
            pass
        # 进入画布：恢复左右侧边面板（欢迎页时隐藏）
        self._show_project_panels()

    def _save_current_page(self):
        if self.current_page_id is None or self._archive_view is not None:
            return
        self.db.set_page_elements(self.current_page_id, self.scene.serialize())
        self.db.set_page_wires(self.current_page_id, self.scene.serialize_wires())
        self._mark_wire_nav_dirty()

    # ---------- 线束导航 ----------
    def _on_left_tab_changed(self, index):
        """只有线号数据有变化时才重建导航。"""
        if self._wire_nav_dirty and self.left_tabs.widget(index) is self.wire_nav_page:
            self._refresh_wire_nav()

    def _wire_number_index(self):
        """汇总全部页面已标注线号：{线号: {"count": 导线根数, "pages": [页面名, ...]}}。

        当前页可能尚未落盘，用画布实时导线覆盖；这里不能触发保存，避免递归。
        """
        index = {}
        if self.db is None:
            return index
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        page_order = {}      # 页面名 -> 顺序（保持图纸导航顺序）
        ref_pages = {}       # 跨接名 -> {页面名}（同一次跨接的所有页面）
        net_pages = {}       # net_id -> {页面名}（跨接块合并后的网络）
        for pos, p in enumerate(self.db.list_pages()):
            pid = p.get("id")
            page_name = str(p.get("name") or "").strip()
            page_order.setdefault(page_name, pos)
            rows = cur_wires if pid == self.current_page_id else (p.get("wires") or [])
            for w in rows or []:
                if not isinstance(w, dict) or w.get("aux_base"):
                    continue
                ref = str(w.get("cross_ref") or "").strip()
                if ref and page_name:
                    ref_pages.setdefault(ref, set()).add(page_name)
                net = str(w.get("net_id") or "").strip()
                if net and page_name:
                    net_pages.setdefault(net, set()).add(page_name)
                des = str(w.get("wire_designation") or "").strip()
                if not des:
                    continue
                info = index.setdefault(des, {"uids": set(), "raw": 0, "pages": [],
                                              "parent": "", "refs": set(), "nets": set()})
                prefix = str(w.get("annot_prefix") or "").strip()
                if prefix and des.startswith(prefix):
                    info["prefix"] = prefix
                if not info.get("parent"):
                    info["parent"] = str(w.get("branch_parent") or "").strip()
                if ref:
                    info["refs"].add(ref)
                if net:
                    info["nets"].add(net)
                uid = w.get("uid")
                if uid:
                    info["uids"].add(uid)
                else:
                    info["raw"] += 1
                if page_name and page_name not in info["pages"]:
                    info["pages"].append(page_name)
        # 跨接点/跨接块把同一根线连到别的页：把那些页面也并入该线号的图纸路径，
        # 即使对端导线还没标线号（用户要看到“这根线出现过的所有页面”）。
        for info in index.values():
            extra = set()
            for ref in info["refs"]:
                extra |= ref_pages.get(ref, set())
            for net in info["nets"]:
                extra |= net_pages.get(net, set())
            for page_name in extra:
                if page_name and page_name not in info["pages"]:
                    info["pages"].append(page_name)
            info["pages"].sort(key=lambda n: page_order.get(n, 10 ** 9))
        return {des: {"count": len(info["uids"]) + info["raw"],
                      "pages": info["pages"],
                      "parent": info.get("parent") or "",
                      "prefix": info.get("prefix") or ""}
                for des, info in index.items()}

    def _edit_wire_designation(self, designation):
        if self._archive_view is not None:
            return
        matches = [wire for page in self._all_pages_with_current() for wire in page.get("wires") or []
                   if isinstance(wire, dict) and not wire.get("aux_base")
                   and str(wire.get("wire_designation") or "").strip() == designation]
        if not matches:
            QMessageBox.information(self, i18n.tr("线束导航"),
                                    i18n.trf("未找到线号 {des}", des=designation))
            return
        source = max(matches, key=lambda wire: (bool(wire.get("annot_marks")),
                                                wire.get("annot_width") is not None))
        color = source.get("annot_color") or source.get("bundle_color") or ""
        dlg = WireNavEditDialog(designation, source.get("annot_width"), self._designation_conflicts,
                                self, color=color)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._update_wire_designation(designation, dlg.designation,
                                      width_changed=dlg.width_changed, width=dlg.width,
                                      color_changed=dlg.color_changed, color=dlg.color)

    def _update_wire_designation(self, designation, new_designation, *, width_changed, width,
                                 color_changed, color, local_wire=None, local_style=None):
        renamed = new_designation != designation
        if not renamed and not (width_changed or color_changed or local_style):
            return
        changes = []
        current_updates = {}
        for page in self._all_pages_with_current():
            before = page.get("wires") or []
            after = []
            for original in before:
                wire = original
                if isinstance(wire, dict) and not wire.get("aux_base"):
                    if str(wire.get("wire_designation") or "").strip() == designation:
                        wire = dict(wire)
                        if renamed:
                            wire["wire_designation"] = new_designation
                            if not new_designation.startswith(str(wire.get("annot_prefix") or "")):
                                wire.pop("annot_prefix", None)
                        if width_changed:
                            if width is None:
                                wire.pop("annot_width", None)
                            else:
                                wire["annot_width"] = width
                        if color_changed:
                            for field, value in (("annot_color", color), ("bundle_color", color),
                                                 ("bundle_color_hex", wire_color_hex(color))):
                                if value:
                                    wire[field] = value
                                else:
                                    wire.pop(field, None)
                    if renamed and wire.get("branch_parent") == designation:
                        wire = {**wire, "branch_parent": new_designation}
                    if local_style and original is local_wire:
                        wire = {**wire, **local_style}
                after.append(wire)
                if wire != original and page["id"] == self.current_page_id:
                    current_updates[wire.get("uid")] = wire
            if before != after:
                changes.append({"page_id": page["id"], "before": deepcopy(before),
                                "after": deepcopy(after)})
        if not changes:
            return
        self.db.set_pages_wires({page["page_id"]: page["after"] for page in changes})
        if current_updates:
            for item in self.scene.items():
                if isinstance(item, WireItem) and item.wire.get("uid") in current_updates:
                    updated = current_updates[item.wire["uid"]]
                    item.wire.clear()
                    item.wire.update(updated)
                    item.refresh()
            self.scene.mark_dirty()
        else:
            self._mark_wire_nav_dirty()
        if color_changed and color:
            add_wire_color_text(color)
        self._push_undo({"op": "wire_annotate", "label": "修改线号、线径和颜色", "pages": changes})

    def _delete_wire_designation(self, designation):
        if self._archive_view is not None:
            return
        from copy import deepcopy

        pages = self._all_pages_with_current()
        names = {designation} if isinstance(designation, str) else set(designation)
        names.discard("")
        if not names:
            return
        # 子线号可能在另一页，旧工程也可能有多层子线号（同时按 branch_parent 与 前缀/ 级联展开）。
        dependent = {}
        all_des = set()
        for page in pages:
            for wire in page.get("wires") or []:
                parent = str(wire.get("branch_parent") or "").strip()
                child = str(wire.get("wire_designation") or "").strip()
                if child:
                    all_des.add(child)
                if parent and child:
                    dependent.setdefault(parent, set()).add(child)
        pending = list(names)
        while pending:
            cur = pending.pop()
            added = (dependent.get(cur, set()) | {d for d in all_des if d.startswith(cur + "/")}) - names
            names.update(added)
            pending.extend(added)
        prompt = i18n.trf("删除 {n} 个线号及其所有标注？导线会保留。", n=len(names))
        if QMessageBox.question(self, i18n.tr("删除线号…"), prompt) != QMessageBox.StandardButton.Yes:
            return

        changes = []
        for page in pages:
            before = deepcopy(page.get("wires") or [])
            after = deepcopy(before)
            for wire in after:
                wdes = str(wire.get("wire_designation") or "").strip()
                wp = str(wire.get("branch_parent") or "").strip()
                if (wdes in names or wp in names
                        or any(wdes.startswith(p + "/") for p in names)):
                    clear_wire_designation(wire, restore_parent=False)
            if before != after:
                changes.append({"page_id": page["id"], "before": before, "after": after})
        if changes:
            for change in changes:
                if change["page_id"] == self.current_page_id:
                    self.scene.restore_wires(change["after"])
                else:
                    self.db.set_page_wires(change["page_id"], change["after"])
            self._save_current_page()
            rows = []
            pages = self._all_pages_with_current()
            blocks = cross_blocks_by_uid(pages)
            for page in pages:
                highlighted = self._find_highlight.get(page["id"], set())
                if highlighted:
                    rows.extend({"page_id": page["id"], "wire_uid": wire["uid"],
                                 "wire": wire, "points": path,
                                 "cross_names": self._cross_wire_names(wire, blocks)}
                                for wire, path in self._branch_paths(page.get("wires") or [])
                                if wire.get("uid") in highlighted)
            self._find_branch_highlight = self._branch_find_continuations(rows)
            self._apply_page_find_highlight(self.current_page_id)
            self._push_undo({"op": "wire_annotate", "pages": changes})
            self._mark_wire_nav_dirty()

    def _refresh_wire_nav(self):
        if not hasattr(self, "wire_nav"):
            return
        self.wire_nav.rebuild(self._wire_number_index())
        self._wire_nav_dirty = False

    def _mark_wire_nav_dirty(self):
        """线号可能变化：标记待重建；页签正在显示则立即刷新。"""
        self._wire_nav_dirty = True
        if self._placing_terminal_point:
            return
        if (getattr(self, "wire_nav", None) is not None
                and getattr(self, "left_tabs", None) is not None
                and self.left_tabs.currentWidget() is self.wire_nav_page):
            self._refresh_wire_nav()

    def _wire_prefixes(self):
        """读取当前项目各页已使用的线号前缀，包括只标前缀的线。"""
        pages = self.db.list_pages() if self.db is not None else []
        current = self.scene.serialize_wires()
        sources = [current]
        sources.extend(page.get("wires") or [] for page in pages
                       if page["id"] != self.current_page_id)
        prefixes = set()
        for wires in sources:
            for wire in wires:
                if not isinstance(wire, dict) or wire.get("aux_base"):
                    continue
                prefix = str(wire.get("annot_prefix") or "").strip()
                if prefix:
                    prefixes.add(prefix)
                    continue
                designation = str(wire.get("branch_parent") or
                                  wire.get("wire_designation") or "").strip()
                match = re.fullmatch(r"(.+?)(\d+)", designation)
                if match and match.group(1).strip() and not designation.isdecimal():
                    prefixes.add(match.group(1).strip())
                elif designation and not designation.isdecimal():
                    prefixes.add(designation)
        return sorted(prefixes) or ["W"]

    def _next_designation_number(self, prefix):
        """全部页面中同前缀编号最大值 +1（忽略空号与辅助接线），作为默认序号。"""
        prefix = str(prefix or "W").strip() or "W"
        num_re = re.compile(re.escape(prefix) + r"(\d+)$")
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        max_num = 0
        for p in self.db.list_pages():
            rows = cur_wires if p.get("id") == self.current_page_id else (p.get("wires") or [])
            for w in rows or []:
                if not isinstance(w, dict) or w.get("aux_base"):
                    continue
                m = num_re.match(str(w.get("wire_designation") or "").strip())
                if m:
                    max_num = max(max_num, int(m.group(1)))
        return max_num + 1

    def _designation_conflicts(self, des, exclude_uids=None):
        """返回占用了该线号的页面名列表（exclude_uids 内的导线不计，如本线束自己）。"""
        des = str(des or "").strip()
        if not des:
            return []
        exclude = set(exclude_uids or ())
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        pages = []
        for p in self.db.list_pages():
            rows = cur_wires if p.get("id") == self.current_page_id else (p.get("wires") or [])
            hit = any(isinstance(w, dict)
                      and w.get("uid") not in exclude
                      and str(w.get("wire_designation") or "").strip() == des
                      for w in (rows or []))
            if hit:
                page_name = str(p.get("name") or "").strip()
                if page_name and page_name not in pages:
                    pages.append(page_name)
        return pages

    # ---------- 存档 / 读档 ----------
    def _rebuild_archive_menu(self):
        """查阅正式版图纸子菜单：列出全部正式版记录（新→旧）。"""
        self.m_archive.clear()
        from .archive_dialog import view_release
        from .project_releases import list_releases
        versions = list_releases(self.db) if self.db else []
        for row in versions:
            action = self.m_archive.addAction(f"#{row['id']}  {row['name']}")
            action.triggered.connect(lambda _=False, entry=row: view_release(self, entry))
        legacy = self.db.list_page_archives() if self.db else []
        if legacy:
            old = self.m_archive.addMenu("旧版单页快照")
            for row in legacy:
                action = old.addAction(f"#{row['id']}  {row['name']}" +
                                       ("" if row["version"] else "  [旧版未编号]"))
                action.triggered.connect(lambda _=False, aid=row["id"]: self._open_archive_view(aid))
        if not versions and not legacy:
            self.m_archive.addAction("（暂无正式版图纸）").setEnabled(False)

    def action_archive_page(self):
        """按工程统一发布整套图纸。"""
        if not self._project_is_open():
            QMessageBox.information(self, "发布图纸为正式版", "请先打开工程。")
            return
        if self._archive_view is not None:
            QMessageBox.information(self, "发布图纸为正式版",
                                    "查阅正式版图纸时不能发布，请先关闭查阅。")
            return
        from .archive_dialog import publish
        publish(self)

    def _open_archive_view(self, archive_id):
        """查阅正式版图纸：只读查看（不能拖动/放置/连线/删除/修改）。"""
        arc = self.db.get_page_archive(archive_id)
        if arc is None:
            QMessageBox.warning(self, "查阅正式版图纸", "正式版图纸不存在或已被删除。")
            return
        if self._archive_view is None:
            self._save_current_page()
        self._archive_view = {"archive": arc, "page_id": arc["page_id"]}
        self.scene.set_mode("select")
        # 先置只读标志，load_elements 载入后会同步禁用新图元的拖动/选择
        self.scene.set_read_only(True)
        self.scene.page_id = arc["page_id"]
        self.scene.set_page_name(arc.get("name") or "")
        self.scene.reload_frame(self.db.frame_cfg_for_page(arc["page_id"]))
        self.scene.set_archive_banner(arc.get("name") or "")
        self.scene.load_elements(arc.get("elements") or [], self._resolve_part,
                                 arc.get("wires") or [])
        self._refresh_archive_dividers(arc["page_id"])
        self.refresh_device_list()
        self._set_editing_enabled(False)
        self.act_archive_overwrite.setEnabled(True)
        self.act_archive_close.setEnabled(True)
        self._sync_undo_buttons()
        self.center_stack.setCurrentIndex(1)
        self._show_project_panels()
        self.statusBar().showMessage(
            "查阅正式版图纸：只读不可修改。"
            "如需修改，请用“文件 → 将旧版单页快照覆盖当前图纸”。", 0)

    def _refresh_archive_dividers(self, page_id):
        """读档视图的分界线：按存档所属图纸显示（不写数据库）。"""
        if page_id is None:
            self.scene.set_dividers([])
            return
        self.scene.set_dividers(self.db.list_page_dividers(page_id))

    def action_close_archive(self):
        """关闭查阅，返回当前图纸（当前图纸内容不受影响）。"""
        if self._archive_view is None:
            return
        page_id = self._archive_view.get("page_id")
        self._archive_view = None
        self.scene.set_read_only(False)
        self.scene.set_archive_banner(None)
        self._set_editing_enabled(True)
        self.act_archive_overwrite.setEnabled(False)
        self.act_archive_close.setEnabled(False)
        self._sync_undo_buttons()
        if page_id is not None:
            self.current_page_id = None    # 跳过保存，避免把存档内容写回
            self._switch_page(page_id)
        self.statusBar().showMessage(i18n.tr("已关闭查阅，返回当前图纸。"), 4000)

    def _exit_archive_view(self, reload_page=True):
        """内部退出查阅（不弹提示）；reload_page=True 时回到原图纸。"""
        if self._archive_view is None:
            return
        page_id = self._archive_view.get("page_id")
        self._archive_view = None
        self.scene.set_read_only(False)
        self.scene.set_archive_banner(None)
        self._set_editing_enabled(True)
        self.act_archive_overwrite.setEnabled(False)
        self.act_archive_close.setEnabled(False)
        self._sync_undo_buttons()
        if reload_page and page_id is not None:
            self.current_page_id = None
            self._switch_page(page_id)

    def _set_editing_enabled(self, on):
        """查阅正式版图纸期间禁用所有编辑入口；退出后恢复。"""
        for b in (getattr(self, "btn_line", None), getattr(self, "btn_cross", None),
                  getattr(self, "btn_repeat_connect", None),
                  getattr(self, "btn_wire_join", None),
                  getattr(self, "btn_wire_trim", None),
                  getattr(self, "btn_find", None)):
            if b is None:
                continue
            b.setEnabled(on)
            if not on and b.isCheckable():
                b.setChecked(False)
        for b in getattr(self, "_toolbar_lock_widgets", []):
            b.setEnabled(on)
        for a in getattr(self, "_toolbar_actions", []):
            a.setEnabled(on)
        if hasattr(self, "device_list"):
            self.device_list.setDragEnabled(on)
        if hasattr(self, "view"):
            self.view.setAcceptDrops(on)
        self._sync_align_buttons()
        if not on:
            for b in getattr(self, "_align_btn_objs", []):
                b.setEnabled(False)
        self._sync_undo_buttons()

    def action_archive_overwrite(self):
        """把当前正式版图纸覆盖到当前图纸（会丢失最新内容，可撤销）。"""
        if self._archive_view is None:
            return
        arc = self._archive_view["archive"]
        page_id = arc["page_id"]
        page = self.db.get_page(page_id)
        if page is None:
            QMessageBox.warning(self, "覆盖", "找不到对应的当前图纸。")
            return
        ret = QMessageBox.warning(
            self, "将正式版图纸覆盖当前图纸",
            "确定要用该正式版图纸覆盖当前图纸吗？\n\n"
            "此操作会导致现有最新图纸内容全部消失。\n"
            "覆盖后仍可通过“撤销”（Ctrl+Z）恢复被覆盖的内容。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if ret != QMessageBox.StandardButton.Yes:
            return
        before = {"elements": page.get("elements") or [],
                  "wires": page.get("wires") or []}
        after = {"elements": arc.get("elements") or [],
                 "wires": arc.get("wires") or []}
        self.db.set_page_elements(page_id, after["elements"])
        self.db.set_page_wires(page_id, after["wires"])
        self._push_undo({"op": "archive_overwrite", "page_id": page_id,
                         "before": before, "after": after})
        # 覆盖后关闭查阅，显示被覆盖后的当前图纸
        self.current_page_id = None
        self._exit_archive_view(reload_page=False)
        self._switch_page(page_id)
        self.statusBar().showMessage(
            "已用正式版图纸覆盖当前图纸；如需恢复，请点击撤销。", 10000)

    # ---------- 分界线（柜内 / 柜外） ----------
    def _reload_dividers(self):
        if self.current_page_id is None:
            self.scene.set_dividers([])
            return
        self.scene.set_dividers(self.db.list_page_dividers(self.current_page_id))

    def _ensure_net(self):
        """连线时自动分配内部网络编号（"电位"不暴露给用户，仅用于并线分组）。"""
        return self.db.create_net("", self.current_page_id)

    def _cross_name_groups(self):
        names = set()
        blocks = []
        for page in self.db.list_pages():
            if page["id"] == self.current_page_id:
                wires, elements = self.scene.serialize_wires(), self.scene.serialize()
            else:
                wires, elements = page.get("wires") or [], page.get("elements") or []
            names.update(wire["cross_ref"] for wire in wires if wire.get("cross_ref"))
            for element in elements:
                if element.get("type") != "cross_block":
                    continue
                block_name = element.get("name") or "跨接块"
                refs = element.get("pin_refs")
                refs = refs if isinstance(refs, dict) else {}
                keys = [f"P{i + 1}" for i in range(int(element.get("points") or 2))]
                blocks.append((block_name, page["name"], [(key, refs.get(key)) for key in keys]))
        return sorted(names, key=lambda name: (name.casefold(), name)), blocks

    def _on_cross_ref_clicked(self, wire_item, pos):
        """跨接模式下点击导线任意点：选择/输入连接名，在点击处生成跨接点标记。"""
        cur = wire_item.wire.get("cross_ref", "") or ""
        points, blocks = self._cross_name_groups()
        dlg = CrossRefDialog(cur, self, points=points, blocks=blocks,
                             formatting=wire_item.wire.get("cross_ref_format"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.result_name()
        wire_item.wire["cross_ref"] = name or None
        if name:
            wire_item.wire["cross_ref_format"] = dlg.format_buttons.values()
            # 标记落在点击处：吸附到导线路径再对齐网格
            anchor = wire_item.nearest_on_path(pos)
            from .canvas import GRID
            wire_item.wire["cross_ref_pos"] = [
                round(anchor.x() / GRID) * GRID, round(anchor.y() / GRID) * GRID]
        wire_item.refresh()
        self.scene.mark_dirty()
        self._save_current_page()      # 先落盘：跨接合并/导航索引需看到本次改动
        self._resolve_cross_nets()
        # 保持在跨接模式，可连续标注多个连接点；Esc 退出

    def _edit_cross_point(self, marker):
        """双击跨接点标记：修改名称（留空即删除该跨接点）。"""
        from .canvas import CrossRefPointItem
        if not isinstance(marker, CrossRefPointItem):
            return
        points, blocks = self._cross_name_groups()
        dlg = CrossRefDialog(marker.name, self, points=points, blocks=blocks,
                             formatting=marker.wire.get("cross_ref_format"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.result_name()
        w = marker.wire
        if name:
            w["cross_ref"] = name
            w["cross_ref_format"] = dlg.format_buttons.values()
        else:
            w["cross_ref"] = None
            w.pop("cross_ref_pos", None)
            w.pop("cross_ref_format", None)
        marker.wire_item.refresh()
        self.scene.mark_dirty()
        self._save_current_page()      # 先落盘：跨接合并/导航索引需看到本次改动
        self._resolve_cross_nets()
        self._refresh_cross_ref_tree()

    def _on_cross_nets_changed(self):
        # 导航与跨页连通关系都从数据库读取，先写入画布上的删除结果。
        self._save_current_page()
        self._resolve_cross_nets()

    @staticmethod
    def _inherit_cross_annotations(pages):
        """Copy the annotation at each cross-page contact without merging its branches."""
        from .canvas import wire_contact_group, wire_rays_at

        groups, block_groups = {}, {}
        blocks = cross_blocks_by_uid(pages)
        ancestry = {}
        paths_by_page = {}
        changed = set()
        restored_trunks = {}
        main_fields = ("wire_designation", "annot_width", "annot_color", "annot_prefix")
        main_annotations = {wire["wire_designation"]: wire for page in pages
                            for wire in page.get("wires") or []
                            if wire.get("wire_designation") and not wire.get("branch_parent")
                            and not wire.get("aux_base")}

        def restore_trunk(pid, wire, main):
            for field in ("branch_parent", "branch_child_end", "cross_annot_inherited"):
                wire.pop(field, None)
            for field in main_fields:
                if field in main:
                    wire[field] = main[field]
                else:
                    wire.pop(field, None)
            changed.add(pid)

        for page in pages:
            pid = page["id"]
            paths = paths_by_page[pid] = MainWindow._branch_paths(page.get("wires") or [])
            # 跨页干线在 T 接点处直行。跨接点可以在接点两侧的任一段上。
            for wire, path in paths:
                parent = wire.get("branch_parent")
                if (not parent or wire.get("locked") or wire.get("a") or wire.get("b")
                        or len(path) < 2):
                    continue
                if wire.get("cross_ref") and parent in main_annotations:
                    # 跨接段也可能与相邻干线一起被误标。多个同级支路接入其直行段，
                    # 可以确认它属于父线，即使接点另一侧的线段也已误标。
                    taps = set()
                    for branch, branch_path in paths:
                        if (branch.get("branch_parent") != parent or len(branch_path) < 2
                                or branch.get("wire_designation") == wire.get("wire_designation")):
                            continue
                        for point in (branch_path[0], branch_path[-1]):
                            rays = wire_rays_at(path, point)
                            if len(rays) != 2 or len({axis for axis, _ in rays}) != 1:
                                continue
                            group = wire_contact_group(wire, point, paths)
                            if any(other is branch and directions - rays for other, directions in group):
                                taps.add((point.x(), point.y()))
                        if len(taps) >= 2:
                            restore_trunk(pid, wire, main_annotations[parent])
                            restored_trunks[wire["cross_ref"], parent] = wire
                            break
                    if not wire.get("branch_parent"):
                        continue
                for point in (path[0], path[-1]):
                    rays = wire_rays_at(path, point)
                    if len(rays) != 1:
                        continue
                    axis, sign = next(iter(rays))
                    if not wire.get("cross_ref") and any(
                            abs((p.y() - point.y()) if axis == 0 else (p.x() - point.x())) > 0.8
                            for p in path):
                        continue
                    group = wire_contact_group(wire, point, paths)
                    if not any(ray_axis != axis for _, directions in group for ray_axis, _ in directions):
                        continue
                    main = next((other for other, directions in group
                                 if (wire.get("cross_ref") or other.get("cross_ref"))
                                 and not other.get("branch_parent")
                                 and other.get("wire_designation") == parent
                                 and (axis, -sign) in directions), None)
                    if main is not None:
                        restore_trunk(pid, wire, main)
                        if wire.get("cross_ref"):
                            restored_trunks[wire["cross_ref"], parent] = wire
                        break
        for page in pages:
            pid = page["id"]
            for wire in page.get("wires") or []:
                # 旧版可能把错误子线号沿接收页传播到多段主线，甚至另一个跨接点。
                source = restored_trunks.get((wire.get("cross_annot_inherited"),
                                              wire.get("branch_parent")))
                if source is not None and not wire.get("locked"):
                    restore_trunk(pid, wire, source)
                if wire.get("wire_designation") and wire.get("branch_parent"):
                    ancestry[wire["wire_designation"]] = wire["branch_parent"]
                name = wire.get("cross_ref")
                if name:
                    groups.setdefault(name, []).append((page["id"], wire))
                if not wire.get("aux_base"):
                    for block_pin in cross_block_wire_names(wire, blocks):
                        block_groups.setdefault(block_pin, []).append((pid, wire))
        fields = ("wire_designation", "branch_parent", "annot_width", "annot_color", "annot_prefix")

        def sync_group(name, group, *, block=False):
            if len({pid for pid, _ in group}) < 2:
                return False
            sources = [wire for _, wire in group if wire.get("wire_designation")
                       and wire.get("cross_annot_inherited") != name]
            if not sources:
                return False
            names = {wire["wire_designation"] for wire in sources}
            leaves = set(names)
            for designation in names:
                seen = {designation}
                parent = ancestry.get(designation)
                while parent and parent not in seen:
                    leaves.discard(parent)
                    seen.add(parent)
                    parent = ancestry.get(parent)
            if len(leaves) != 1:
                return False
            designation = next(iter(leaves))
            source = max((wire for wire in sources if wire["wire_designation"] == designation),
                         key=lambda wire: (bool(wire.get("annot_marks")),
                                           wire.get("annot_width") is not None))
            if block and not source.get("branch_parent"):
                return False
            updated = False

            def inherit(pid, wire):
                nonlocal updated
                before = tuple(wire.get(field) for field in fields)
                for field in fields:
                    if field in source:
                        wire[field] = source[field]
                    else:
                        wire.pop(field, None)
                if before != tuple(wire.get(field) for field in fields):
                    updated = True
                    wire["cross_annot_inherited"] = name
                    changed.add(pid)
                    if source.get("branch_parent") and (wire.get("a") or wire.get("b")):
                        if wire.get("annot_marks") == []:
                            wire.pop("annot_marks")

            source_pages = {pid for pid, wire in group if wire is source}
            compatible = {"", None, designation}
            ancestor = ancestry.get(designation)
            while ancestor and ancestor not in compatible:
                compatible.add(ancestor)
                ancestor = ancestry.get(ancestor)
            ancestors = compatible - {"", None, designation}
            if (ancestry.get(source.get("branch_parent"))
                    and any(wire.get("branch_parent") and wire.get("wire_designation") in ancestors
                            for wire in sources)):
                # 已有的上一级支路线号锚定了这个跨页接点，子子线号不能反向覆盖它。
                return False

            def compatible_wire(wire):
                return (wire.get("wire_designation") in compatible
                        or (block and wire.get("cross_annot_inherited") == name))

            for pid, wire in group:
                if wire is source or wire.get("locked"):
                    continue
                if block and (pid in source_pages or not compatible_wire(wire)):
                    continue
                inherit(pid, wire)
                if pid in source_pages or not source.get("branch_parent"):
                    continue
                if wire.get("cross_annot_inherited") != name:
                    wire["cross_annot_inherited"] = name
                    changed.add(pid)
                paths = paths_by_page[pid]
                by_id = {id(record): path for record, path in paths}
                contacts = {(p.x(), p.y()) for _, path in paths if len(path) >= 2
                            for p in (path[0], path[-1])}
                pending, seen = [wire], {id(wire)}
                for current in pending:
                    path = by_id[id(current)]
                    for x, y in contacts:
                        point = QPointF(x, y)
                        if not wire_rays_at(path, point):
                            continue
                        group_at_point = wire_contact_group(current, point, paths)
                        parent_rays = {ray for record, rays in group_at_point
                                       if block and record.get("wire_designation") in ancestors
                                       for ray in rays}
                        trunk_axes = {axis for axis, sign in parent_rays if (axis, -sign) in parent_rays}
                        for other, directions in group_at_point:
                            if id(other) in seen or other.get("locked"):
                                continue
                            if not compatible_wire(other):
                                continue
                            if (other.get("wire_designation") in ancestors
                                    and any(axis in trunk_axes for axis, _ in directions)):
                                continue
                            seen.add(id(other))
                            inherit(pid, other)
                            pending.append(other)
            return updated

        for name, group in groups.items():
            sync_group(name, group)
        # A receiving wire can continue through a second cross-block pin.
        # Repeat only while a block group has passed on a new annotation.
        for _ in block_groups:
            updated = False
            for name, group in block_groups.items():
                updated |= sync_group(name, group, block=True)
            if not updated:
                break
        return changed

    @staticmethod
    def _reconcile_wire_widths(pages, preferred=None):
        """同一线号使用同一线径；优先本次明确编辑的值，其次已有的原始线标。"""
        preferred = preferred or {}
        groups = {}
        for page in pages:
            for wire in page.get("wires") or []:
                if not isinstance(wire, dict) or wire.get("aux_base"):
                    continue
                designation = str(wire.get("wire_designation") or "").strip()
                if designation:
                    groups.setdefault(designation, []).append((page["id"], wire))

        changed = set()
        for designation, rows in groups.items():
            if designation in preferred:
                width = preferred[designation]
            else:
                candidates = []
                for _, wire in rows:
                    try:
                        value = float(wire.get("annot_width"))
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(value) and value > 0:
                        priority = (not wire.get("cross_annot_inherited"), bool(wire.get("annot_marks")))
                        candidates.append((priority, value))
                if not candidates:
                    continue
                width = max(candidates, key=lambda candidate: candidate[0])[1]
            for page_id, wire in rows:
                if width is None:
                    if "annot_width" in wire:
                        wire.pop("annot_width")
                        changed.add(page_id)
                elif wire.get("annot_width") != width:
                    wire["annot_width"] = width
                    changed.add(page_id)
        return changed

    def _sync_cross_annotations(self, *, preferred_widths=None, sync_labels=True):
        from copy import deepcopy

        pages = self._all_pages_with_current()
        before = {page["id"]: deepcopy(page.get("wires") or []) for page in pages}
        changed = self._reconcile_wire_widths(pages, preferred_widths)
        if sync_labels:
            changed.update(self._inherit_cross_annotations(pages))
            changed.update(self._reconcile_wire_widths(pages, preferred_widths))
        self.db.set_pages_wires({page["id"]: page["wires"] for page in pages
                                 if page["id"] in changed})
        if self.current_page_id in changed:
            for item in self.scene.items():
                if isinstance(item, WireItem):
                    item.refresh()
            self.scene.invalidate_wire_crossings()
        return [{"page_id": page["id"], "before": before[page["id"]],
                 "after": deepcopy(page["wires"])} for page in pages if page["id"] in changed]

    @staticmethod
    def _cross_wire_names(wire, blocks):
        """普通跨接点和跨接块点位使用同一组跨接名称。"""
        cross_ref = wire.get("cross_ref")
        names = [str(cross_ref)] if cross_ref else []
        names.extend(cross_block_wire_names(wire, blocks))
        return names

    def _resolve_cross_nets(self):
        """按跨接名称传递合并网络，跨接块使用块名称与点位编号。"""
        pages = self.db.list_pages()
        blocks = cross_blocks_by_uid(pages)
        groups, wire_names, nets = {}, {}, {}
        changed = []
        for page in pages:
            for wire in page.get("wires", []):
                names = self._cross_wire_names(wire, blocks)
                if names:
                    key = (page["id"], wire["uid"])
                    wire_names[key] = names
                    nets[key] = wire.get("net_id")
                    for name in names:
                        groups.setdefault(name, []).append(key)
        while groups:
            pending = {key: None for key in groups.pop(next(iter(groups)))}
            wires = {}
            while pending:
                key = next(iter(pending))
                pending.pop(key)
                wires[key] = None
                for name in wire_names[key]:
                    pending.update((other, None) for other in groups.pop(name, ()) if other not in wires)
            if len(wires) < 2:
                continue
            final_net = next((nets[key] for key in wires if nets[key] is not None), None)
            if final_net is None:
                final_net = self.db.create_net("", next(iter(wires))[0])
            for pid, uid in wires:
                if nets[pid, uid] != final_net:
                    self.db.set_wire_net(pid, uid, final_net)
                    changed.append((pid, uid, final_net))
        # 同步更新当前页内存中的 wire 并刷新显示（避免 _save_current_page 覆盖）
        cur_page_wires = {it.wire.get("uid"): it
                          for it in self.scene.items() if isinstance(it, WireItem)}
        for pid, uid, net in changed:
            if pid == self.current_page_id and uid in cur_page_wires:
                cur_page_wires[uid].wire["net_id"] = net
                cur_page_wires[uid].refresh()
        self._sync_cross_annotations()
        self._refresh_cross_ref_tree()
        # 跨接关系变化 → 线号出现过的图纸路径立即重建
        self._mark_wire_nav_dirty()

    def _refresh_cross_ref_tree(self):
        """把所有页面的跨接点与跨接块汇总到图纸导航树（同名分组、注明所在页面）。"""
        entries = []
        blocks = []
        for page in self.db.list_pages():
            for w in page.get("wires", []):
                cr = w.get("cross_ref")
                if cr:
                    entries.append({"name": cr, "page_id": page["id"],
                                    "page_name": page["name"], "wire_uid": w.get("uid")})
            for el in page.get("elements", []):
                if isinstance(el, dict) and el.get("type") == "cross_block" and el.get("uid"):
                    n = int(el.get("points", 2) or 2)
                    hidden = set(el.get("hide_point_labels") or ())
                    visible = [key for i in range(1, n + 1) if (key := f"P{i}") not in hidden]
                    summary = " · ".join(visible)
                    blocks.append({"name": el.get("name") or "跨接块",
                                   "page_id": page["id"], "page_name": page["name"],
                                   "uid": el["uid"], "points": len(visible), "summary": summary})
        self.page_tree.set_cross_refs(entries)
        self.page_tree.set_cross_blocks(blocks)

    def _jump_to_cross_block(self, page_id, name):
        """双击导航树中的跨接块：切换到对应页面并定位/选中该方块。"""
        from .canvas import CrossBlockItem
        if page_id != self.current_page_id:
            self._switch_page(page_id)
        if self.scene.mode == "place":
            self.scene.set_pending_device(None, None)   # 仅退出放置；画线/跨接模式保持
        self.page_tree.select_cross_block(page_id, name)
        target = None
        for it in self.scene.items():
            if isinstance(it, CrossBlockItem) and it.block_name == name:
                target = it
                break
        if target is not None:
            self.scene.clearSelection()
            target.setSelected(True)
            self.view.centerOn(target)

    def _sync_cross_block(self, source, old_name, old_pins, current_wires, sync_count,
                          remark_changes, spec_change):
        count = int(source.element["points"])
        new_name = source.block_name
        renamed = old_name != new_name
        old_prefix = old_name + "."

        def rename_wire_refs(wire):
            changed = False
            for field in ("cross_ref", "cross_annot_inherited"):
                reference = wire.get(field)
                if isinstance(reference, str) and reference.startswith(old_prefix):
                    pin = reference[len(old_prefix):]
                    if re.fullmatch(r"P[1-9][0-9]*", pin):
                        wire[field] = f"{new_name}.{pin}"
                        changed = True
            return changed

        def resize_peer(block):
            positions = [p.x() for p in block.point_local_positions()]
            old_count = len(positions)
            block.prepareGeometryChange()
            el = block.element
            el["w"] = block.w
            el["pin_x"] = positions[:count] + [0.0] * max(0, count - old_count)
            el["points"] = count
            hidden = block.hidden_pins()
            added = {f"P{i}" for i in range(old_count + 1, count + 1)}
            removed = {f"P{i}" for i in range(count + 1, old_count + 1)}
            el["hide_point_labels"] = sorted((hidden | added) - removed) or None
            pending = (set(el.get("unplaced_pins") or ()) | added) - removed
            if pending:
                el["unplaced_pins"] = sorted(pending)
            else:
                el.pop("unplaced_pins", None)
            for field in ("pin_refs", "label_offsets"):
                if isinstance(el.get(field), dict):
                    el[field] = {key: value for key, value in el[field].items() if key not in removed} or None
            return removed

        def update_peer(block):
            el = block.element
            peer_count = int(el["points"])
            removed = None
            if sync_count and peer_count != count:
                removed = resize_peer(block)
                peer_count = count
            remarks = block.pin_refs()
            updated = dict(remarks)
            for i in range(1, peer_count + 1):
                pin = f"P{i}"
                if pin in remark_changes:
                    if remark_changes[pin]:
                        updated[pin] = remark_changes[pin]
                    else:
                        updated.pop(pin, None)
            description_changed = spec_change is not None and el.get("spec_text") != spec_change
            if updated != remarks or description_changed or renamed:
                block.prepareGeometryChange()
                if updated != remarks:
                    el["pin_refs"] = updated or None
                if description_changed:
                    el["spec_text"] = spec_change
                if renamed:
                    el["name"] = new_name
                if removed is None:
                    removed = set()
            return removed

        removed_here = {source.element["uid"]: set(old_pins).difference(
            f"P{i}" for i in range(1, count + 1))} if sync_count else {}
        for item in self.scene.items():
            if (isinstance(item, CrossBlockItem) and item is not source
                    and item.block_name == old_name):
                removed = update_peer(item)
                if removed is not None:
                    removed_here[item.element["uid"]] = removed
                    item.update()
        updated = wire_pin_removal_updates(current_wires, (), (), removed_pins=removed_here)
        removed_wires = {uid for uid, data in updated.items() if data is None}
        for uid, data in updated.items():
            wire = self.scene.find_wire_item(uid)
            if data is None:
                self.scene.removeItem(wire)
            else:
                wire.wire.update(data)
                wire.refresh()
        if removed_wires:
            self.scene.prune_aux_wires(removed_wires)
        if renamed:
            for wire in self.scene.items():
                if isinstance(wire, WireItem) and rename_wire_refs(wire.wire):
                    wire.refresh()
        if sync_count:
            self.scene._pin_conn_cache = None
            self.scene.invalidate_wire_crossings()

        for page in self.db.list_pages():
            if page["id"] == self.current_page_id:
                continue
            removed = {}
            for index, el in enumerate(page["elements"]):
                if el.get("type") == "cross_block" and (el.get("name") or i18n.tr("跨接块")) == old_name:
                    peer = CrossBlockItem(dict(el))
                    removed_pins = update_peer(peer)
                    if removed_pins is not None:
                        if sync_count and int(el.get("points", 2) or 2) != count:
                            page["elements"][index] = peer.element
                        else:
                            if renamed:
                                el["name"] = new_name
                            if spec_change is not None:
                                el["spec_text"] = spec_change
                            el["pin_refs"] = peer.element.get("pin_refs")
                        removed[el["uid"]] = removed_pins
            if removed:
                self.db.set_page_elements(page["id"], page["elements"])
            updated = wire_pin_removal_updates(page["wires"], (), (), removed_pins=removed)
            wires = [updated.get(wire["uid"], wire) for wire in page["wires"]]
            wires = [wire for wire in wires if wire is not None]
            refs_changed = False
            if renamed:
                for wire in wires:
                    refs_changed = rename_wire_refs(wire) or refs_changed
            if updated or refs_changed:
                self.db.set_page_wires(page["id"], wires)

    def _edit_cross_block(self, block_item, is_new=False):
        """双击/新建跨接块：设置名称、点位数、尺寸、点距与点位备注。"""
        if not isinstance(block_item, CrossBlockItem):
            return
        el = block_item.element
        name = old_name = block_item.block_name
        templates = []
        if is_new:
            templates = [element for page in self._all_pages_with_current()
                         for element in page.get("elements") or []
                         if element.get("type") == "cross_block" and element.get("uid") != el.get("uid")]
            existing_names = {element.get("name") or "跨接块" for element in templates}
            index = 1
            while name in existing_names:
                name = f"跨接块{index}"
                index += 1
        dlg = CrossBlockDialog(name,
                               int(el.get("points", 2) or 2),
                               block_item.w, block_item.h,
                               float(el.get("spacing", 40.0)),
                               block_item.pin_refs(),
                               el.get("bg_color") or "",
                               el.get("label_offsets"), self,
                               show_name=block_item.show_name(),
                               spec_text=block_item.spec_text(),
                               pin_radius=block_item.pin_radius,
                               pin_color=el.get("pin_color") or "",
                               pin_connected=el.get("pin_color_connected") or "",
                               hidden_labels=list(block_item.hidden_pins()),
                               border_color=el.get("border_color") or "",
                               text_color=el.get("text_color") or "",
                               formatting=el.get("text_format"),
                               templates=templates,
                               pins_at_top=bool(el.get("pins_at_top")),
                               pin_x=block_item._saved_pin_x(),
                               pin_positions=(() if is_new else
                                              [p.x() for p in block_item.point_local_positions()]),
                               unplaced_pins=el.get("unplaced_pins") or (),
                               is_new=is_new)
        initial_values = None if is_new else dlg.result_values()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            if is_new:
                self.scene.removeItem(block_item)
                self.scene.mark_dirty()
            return
        values = dlg.result_values()
        if values == initial_values:
            return
        (name, points, w, h, spacing, pin_refs, bg, label_offsets, text_opts) = values
        before = self.scene.page_state() if not is_new else None
        other_pages = {page["id"]: page for page in self.db.list_pages()
                       if page["id"] != self.current_page_id} if before is not None else {}
        old_pins = {key: pos for key, pos, _ in block_item.pin_points()}
        sync_count = not is_new and points != len(old_pins)
        old_remarks = initial_values[5] if initial_values is not None else {}
        remark_changes = {pin: pin_refs.get(pin) for pin in old_remarks.keys() | pin_refs.keys()
                          if old_remarks.get(pin) != pin_refs.get(pin)} if not is_new else {}
        spec = text_opts["spec_text"]
        spec_change = (spec if initial_values is not None
                       and spec != initial_values[8]["spec_text"] else None)
        block_item.prepareGeometryChange()
        el["name"] = name
        el["points"] = points
        el["pins_at_top"] = text_opts["pins_at_top"]
        if text_opts["pin_x"] is not None:
            el["pin_x"] = text_opts["pin_x"]
        else:
            el.pop("pin_x", None)
        el["w"] = w
        el["h"] = h
        el["spacing"] = spacing
        el["pin_refs"] = pin_refs or None
        el["bg_color"] = bg or None
        el["border_color"] = text_opts["border_color"]
        el["text_color"] = text_opts["text_color"]
        el["text_format"] = text_opts["text_format"]
        el["label_offsets"] = label_offsets or None
        # 文字内容（可编辑/可删除）、点位大小与连接前后颜色
        el["show_name"] = bool(text_opts.get("show_name", True))
        if spec is None:
            el.pop("spec_text", None)
        elif is_new or spec_change is not None:
            el["spec_text"] = spec
        el["pin_radius"] = float(text_opts.get("pin_radius") or 3.5)
        el["pin_color"] = text_opts.get("pin_color") or None
        el["pin_color_connected"] = text_opts.get("pin_color_connected") or None
        el["hide_point_labels"] = text_opts.get("hide_point_labels") or None
        if text_opts["unplaced_pins"]:
            el["unplaced_pins"] = text_opts["unplaced_pins"]
        else:
            el.pop("unplaced_pins", None)
        if shift := text_opts.get("center_shift"):
            # 重定中心时补偿块的位置，原有引脚和所属导线仍留在原处。
            moving_selection = getattr(self.scene, "_moving_selection", False)
            self.scene._moving_selection = True
            try:
                block_item.setPos(block_item.pos() + block_item._map_local(QPointF(shift, 0)))
            finally:
                self.scene._moving_selection = moving_selection
        block_item.restore_pin_clearance(dlg.original_hidden_pins())
        if not is_new and (name != old_name or sync_count or remark_changes or spec_change is not None):
            self._sync_cross_block(block_item, old_name, old_pins, before["wires"], sync_count,
                                   remark_changes, spec_change)
        new_pins = {key: pos for key, pos, _ in block_item.pin_points()}
        if new_pins != old_pins:
            if any(old_pins[key] != new_pins[key] for key in old_pins.keys() & new_pins.keys()):
                self.scene._device_moved(el["uid"])
            self.scene.invalidate_wire_crossings()
        block_item.update()
        self.scene.mark_dirty()
        self._save_current_page()      # 先落盘：跨接合并/导航索引需看到本次改动
        self._resolve_cross_nets()
        if before is not None:
            after = self.scene.page_state()
            related = []
            for page in self.db.list_pages():
                previous = other_pages.get(page["id"])
                if previous is None:
                    continue
                old_data = {key: previous[key] for key in ("elements", "wires")}
                new_data = {key: page[key] for key in old_data}
                if old_data != new_data:
                    related.append({"page_id": page["id"], "before": old_data, "after": new_data})
            if related or any(before[key] != after[key] for key in ("elements", "wires")):
                self._push_undo({"op": "page_snapshot", "label": "编辑跨接块",
                                 "before": before, "after": after, "related_pages": related})
        tip = i18n.trf("（不同图纸同名跨接块的 P1..P{points} 自动连通）", points=points)
        self.statusBar().showMessage(
            i18n.trf("跨接块 “{name}” 已保存 {tip}", name=name, tip=tip), 6000)

    def _edit_text_note(self, item):
        """新建/双击文字备注：编辑内容与字体/字号/颜色/旋转；内容留空则删除该备注。"""
        if not isinstance(item, TextNoteItem):
            return
        before = self.scene.page_state()
        dlg = TextNoteDialog(
            item.element.get("text", ""),
            item.element.get("font", ""),
            float(item.element.get("size") or TextNoteItem.DEFAULT_SIZE),
            item.element.get("color") or "#212121",
            float(item.element.get("rotation") or 0.0),
            self, formatting=item.element)
        # 新建备注时弹出：取消则删除这条尚未编辑的备注
        if not dlg.exec():
            if getattr(item, "_is_new", False):
                self.scene.removeItem(item)
                self.scene.mark_dirty()
                self.scene.push_page_undo(before, "新建文字")
            return
        text, font, color, size, rotation = dlg.result_values()
        item._is_new = False
        if not text:
            self.scene.removeItem(item)
        else:
            item.set_text(text)
            item.set_style(font=font, color=color, size=size, rotation=rotation,
                           formatting=dlg.format_buttons.values())
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, "编辑文字")

    def _jump_to_cross_ref(self, page_id, name, wire_uid):
        """双击导航树中的跨接点：切换到对应页面并定位/选中该导线。
        不改变当前缩放比例，也不打断画线 / 跨接模式。"""
        from .canvas import WireItem
        if page_id != self.current_page_id:
            self._switch_page(page_id)
        if self.scene.mode == "place":
            self.scene.set_pending_device(None, None)   # 仅退出放置；画线/跨接模式保持
        # 导航树已重建，重新选中对应节点并保持展开（不缩回）
        self.page_tree.select_cross_ref(page_id, name, wire_uid)
        target = None
        for it in self.scene.items():
            if isinstance(it, WireItem) and it.wire.get("uid") == wire_uid:
                target = it
                break
        if target is None:
            for it in self.scene.items():
                if isinstance(it, WireItem) and it.wire.get("cross_ref") == name:
                    target = it
                    break
        if target is not None:
            self.scene.clearSelection()
            target.setSelected(True)
            self.view.centerOn(target)

    def _wire_component(self, seed_uid, seed_page_id=None, *, include_number_family=True):
        """返回与种子导线连通的全部导线（跨页、含跨接块点位），并查集实现。

        连通判定与画布 `WireItem._wires_joined` 同源（canvas.wires_joined）：
          1) 同页：端点对端点承接、带持久 end_conn 的端点落线、共线重叠；
             断口 break_marks 两侧不连通（T 型打断后三根线互相独立）；
          2) 同一器件引脚 (el, pin) 上的多根导线；
          3) aux_base 指向的宿主导线；
          4) 跨页：同一 cross_ref 名称 / 跨接块规范名。
        不再读历史 net_id（拖动/断开后不会更新）。连通结果只由持久几何与
        持久标记（points / break_marks / end_conn / cross_ref / aux_base）计算，
        因此保存并重载后结果一致。
        """
        from .canvas import wires_joined
        pages = self._all_pages_with_current()
        rows = []
        blocks = cross_blocks_by_uid(pages)
        for page in pages:
            pid, pname = page.get("id"), page.get("name")
            for w in (page.get("wires") or []):
                if not isinstance(w, dict):
                    continue
                raw = w.get("_geom") or w.get("points") or []
                poly = []
                for p in raw:
                    try:
                        poly.append(QPointF(float(p[0]), float(p[1])))
                    except (TypeError, ValueError, IndexError):
                        continue
                rows.append({"page_id": pid, "page_name": pname,
                             "wire_uid": w.get("uid"), "wire": w, "points": poly})
        if not rows:
            return []
        parent = list(range(len(rows)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(i, j):
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

        def union_groups(groups):
            for idxs in groups.values():
                idxs = list(idxs)
                for j in idxs[1:]:
                    union(idxs[0], j)

        # ---- 1) 跨接名称 / 跨接块规范名 ----
        cross_groups = {}
        for i, row in enumerate(rows):
            row["cross_names"] = self._cross_wire_names(row["wire"], blocks)
            for name in row["cross_names"]:
                cross_groups.setdefault(name, set()).add(i)
        union_groups(cross_groups)

        # ---- 2) 同一器件引脚 / aux_base 宿主 ----
        pin_groups = {}
        uid_index = {}
        for i, row in enumerate(rows):
            w = row["wire"]
            uid = row.get("wire_uid")
            if uid is not None:
                uid_index[str(uid)] = i
            for k in ("a", "b"):
                ref = w.get(k)
                if not isinstance(ref, dict) or ref.get("el") in (None, ""):
                    continue
                pin_groups.setdefault((str(ref.get("el")), str(ref.get("pin"))),
                                      set()).add(i)
        union_groups(pin_groups)
        for i, row in enumerate(rows):
            base = row["wire"].get("aux_base")
            base_uid = base.get("uid") if isinstance(base, dict) else base
            if base_uid is not None:
                j = uid_index.get(str(base_uid))
                if j is not None:
                    union(i, j)

        # ---- 3) 同页电气连通（与画布断口语义完全一致） ----
        by_page = {}
        for i, row in enumerate(rows):
            if len(row["points"]) >= 2:
                by_page.setdefault(row["page_id"], []).append(i)
        for idxs in by_page.values():
            for x in range(len(idxs)):
                i = idxs[x]
                for y in range(x + 1, len(idxs)):
                    j = idxs[y]
                    if find(i) == find(j):
                        continue
                    if wires_joined(rows[i]["wire"], rows[i]["points"],
                                    rows[j]["wire"], rows[j]["points"]):
                        union(i, j)

        families = {}
        for i, row in enumerate(rows):
            wire = row["wire"]
            parent_designation = str(wire.get("branch_parent") or "").strip()
            designation = str(wire.get("wire_designation") or "").strip()
            family = parent_designation or designation
            if family:
                families.setdefault(family, set()).add(i)
        if include_number_family:
            union_groups(families)

        if seed_uid is None:
            groups = {}
            for i, row in enumerate(rows):
                groups.setdefault(find(i), []).append(row)
            return list(groups.values())

        seed_idx = None
        for i, row in enumerate(rows):
            if row.get("wire_uid") == seed_uid and row.get("page_id") == seed_page_id:
                seed_idx = i
                break
        if seed_idx is None:
            for i, row in enumerate(rows):
                if row.get("wire_uid") == seed_uid:
                    seed_idx = i
                    break
        if seed_idx is None:
            return []
        root = find(seed_idx)
        return [rows[i] for i in range(len(rows)) if find(i) == root]

    @staticmethod
    def _branch_find_continuations(entries, designation=None):
        """把紫色延续到首尾相接的线段；接入母线中段时到此为止。"""
        from .canvas import wire_contact_group

        paths_by_page = {}
        cross_names = {}
        for row in entries:
            paths_by_page.setdefault(row["page_id"], []).append(
                (row.get("wire") or {}, row.get("points") or []))
            cross_ref = row.get("wire", {}).get("cross_ref")
            cross_names[id(row)] = set(row.get("cross_names", [cross_ref] if cross_ref else ()))
        pending = [row for row in entries if row.get("wire", {}).get("branch_parent")]
        parents = {row["wire"].get("wire_designation"): row["wire"]["branch_parent"]
                   for row in pending if row["wire"].get("wire_designation")}

        def depth(wire):
            parent = wire.get("branch_parent")
            seen = set()
            while parent and parent not in seen:
                seen.add(parent)
                parent = parents.get(parent)
            return len(seen)

        if designation is not None:
            pending = [row for row in pending if row["wire"].get("wire_designation") == designation]
        visited = {(row["page_id"], row["wire_uid"]): depth(row["wire"]) for row in pending}
        while pending:
            row = pending.pop()
            points = row.get("points") or []
            local = set()
            if len(points) >= 2:
                for point in (points[0], points[-1]):
                    group = wire_contact_group(row["wire"], point, paths_by_page[row["page_id"]])
                    if len(set().union(*(rays for _, rays in group))) == 2:
                        local.update(id(wire) for wire, rays in group if len(rays) == 1)
            for other in entries:
                key = (other["page_id"], other["wire_uid"])
                if key in visited or not key[1]:
                    continue
                other_wire = other.get("wire") or {}
                if other_wire.get("wire_designation") and not other_wire.get("branch_parent"):
                    continue
                if designation is not None and other_wire.get("wire_designation") not in (
                        None, "", designation):
                    continue
                if id(other_wire) in local or cross_names[id(row)] & cross_names[id(other)]:
                    visited[key] = visited[row["page_id"], row["wire_uid"]]
                    pending.append(other)
        result = {}
        for (page_id, uid), level in visited.items():
            result.setdefault(page_id, {})[uid] = level
        return result

    def _apply_page_find_highlight(self, page_id):
        if self._find_win is None:
            return
        from copy import deepcopy

        preview = self._find_win.preview_scene
        preview.page_id = page_id
        page = self.db.get_page(page_id) or {}
        preview.set_page_name(page.get("name", ""))
        preview.reload_frame(self.scene.frame_cfg)
        preview.drawing_languages = self.scene.drawing_languages
        preview.find_dim_opacity = self.scene.find_dim_opacity
        preview.find_object_dim_opacity = self.scene.find_object_dim_opacity
        preview.default_wire = dict(self.scene.default_wire)
        preview.divider_color = self.scene.divider_color
        preview.load_elements(deepcopy(self.scene.serialize()), self._resolve_part,
                              deepcopy(self.scene.serialize_wires()))
        preview.set_dividers(self.db.list_page_dividers(page_id))
        preview.set_find_highlight(self._find_highlight.get(page_id, set()),
                                      self._find_branch_highlight.get(page_id, set()),
                                      unannotated=self._find_unannotated, active=True,
                                      focus_uids=(None if self._find_branch_focus is None
                                                  else self._find_branch_focus.get(page_id, {})))

    def _find_unannotated_wires(self):
        if self.current_page_id is None or self._archive_view is not None:
            return
        unannotated = {}
        for group in self._wire_component(None, include_number_family=False):
            if any(str(row["wire"].get("wire_designation") or "").strip() for row in group
                   if not row["wire"].get("aux_base")):
                continue
            for row in group:
                if row["wire_uid"] and not row["wire"].get("aux_base"):
                    unannotated.setdefault(row["page_id"], set()).add(row["wire_uid"])
        if not unannotated:
            QMessageBox.information(self, i18n.tr("查找未标注线束"), i18n.tr("没有未标注的线束"))
            return
        self._clear_find_highlight()
        self.scene.clearSelection()
        self._find_unannotated = True
        self._find_highlight = unannotated
        page_ids = set(unannotated)
        self.page_tree.set_find_pages(page_ids)
        self.scene.set_mode("find")
        if page_ids and self.current_page_id not in page_ids:
            self._switch_page(min(page_ids))
        self._apply_page_find_highlight(self.current_page_id)
        self._open_find_window()
        self._apply_page_find_highlight(self.current_page_id)
        self._apply_find_lock("window")
        self._find_win.set_find(i18n.tr("查找未标注线束"), page_ids)

    def _show_wire_find(self, seeds, title=None, center_item=None,
                        target_page_id=None):
        """统一的“同一根线”定位：seeds=[(uid, page_id), ...]。

        线束导航双击查找、查找线号对话框、查找模式点击导线都走这里，
        统一使用 `_wire_component` 的电气/几何连通判定（含跨页跨接、跨接块），
        保证“已标线号后又接上的新线”被算进同一根。
        """
        pairs = []
        for item in seeds or []:
            if isinstance(item, dict):
                uid, pid = item.get("wire_uid"), item.get("page_id")
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                uid, pid = item[0], item[1]
            else:
                uid, pid = item, self.current_page_id
            if uid:
                pairs.append((uid, pid))
        if not pairs:
            return False
        self._find_unannotated = False
        self._find_branch_focus = None
        self._save_current_page()      # 当前页可能刚画完尚未落盘
        entries = []
        seen = set()
        for uid, pid in pairs:
            comp = self._wire_component(uid, pid)
            if not comp:
                comp = [{"page_id": pid, "page_name": "", "wire_uid": uid}]
            for e in comp:
                key = (e.get("page_id"), e.get("wire_uid"))
                if key in seen:
                    continue
                seen.add(key)
                entries.append(e)
        if not entries:
            return False
        seed_keys = set(pairs)
        branch_name = next((row["wire"].get("wire_designation") for row in entries
                            if (row["wire_uid"], row["page_id"]) in seed_keys
                            and row.get("wire", {}).get("branch_parent")), None)
        if branch_name:
            self._find_branch_focus = self._branch_find_continuations(entries, branch_name)
        branch_highlight = self._branch_find_continuations(entries)
        if not title:
            title = "导线"
        page_ids = {e["page_id"] for e in entries if e.get("page_id") is not None}
        page_ids.add(self.current_page_id)
        uids_current = {e.get("wire_uid") for e in entries
                        if e.get("page_id") == self.current_page_id
                        and e.get("wire_uid")}
        # 当前页以画布实时几何再补一遍（引脚到引脚的导线没有保存折点，避免漏识别）
        if center_item is not None:
            wid = center_item.wire.get("uid")
            if wid:
                uids_current.add(wid)
            try:
                for w in center_item._connected_wires():
                    cid = w.wire.get("uid")
                    if cid:
                        uids_current.add(cid)
            except Exception:
                pass
        # 命中导线按页面保存：该线束连到的每一页都记下对应导线，切页时重放绿色点画线
        self._find_highlight = {}
        self._find_branch_highlight = {}
        for e in entries:
            pid, wid = e.get("page_id"), e.get("wire_uid")
            if pid is None or not wid:
                continue
            self._find_highlight.setdefault(pid, set()).add(wid)
        self._find_branch_highlight = branch_highlight
        self._find_highlight.setdefault(self.current_page_id, set()).update(uids_current)
        self.page_tree.set_find_pages(page_ids)
        target_pid = (target_page_id if target_page_id in page_ids else
                      (self.current_page_id if self.current_page_id in page_ids
                       else sorted(page_ids)[0]))
        if target_pid != self.current_page_id:
            self._switch_page(target_pid)      # 切页时重放该页绿色高亮
        else:
            self._apply_page_find_highlight(target_pid)
        # 进入查找模式：场景模式保持 find，切页重载不会把查找窗口关掉
        self.scene.set_mode("find")
        # 打开独立查找窗口（只保留导航 + 图纸，命中处绿色）
        self._open_find_window()
        self._apply_page_find_highlight(self.current_page_id)
        self._apply_find_lock("window")     # 查找窗口打开后，主窗口整体禁止操作
        if self._find_win is not None:
            self._find_win.set_find(title, page_ids)
            anchor = center_item
            if anchor is None or anchor.scene() is not self.scene:
                uids = self._find_highlight.get(self.current_page_id, set())
                for it in self.scene.items():
                    if isinstance(it, WireItem) and it.wire.get("uid") in uids:
                        anchor = it
                        break
            if anchor is not None and anchor.scene() is self.scene:
                self._find_win.view.centerOn(anchor.sceneBoundingRect().center())
        self.statusBar().showMessage(i18n.trf(
            "查找 “{title}”：命中 {pages} 个页面、{wires} 段相连导线"
            "（导航与导线绿色显示）",
            title=title, pages=len(page_ids), wires=len(entries)), 6000)
        return True

    def _find_wire_by_designation(self, des):
        """按查找模式的连通判定定位整束导线。"""
        des = str(des or "").strip()
        if not des:
            return
        if des not in self._wire_number_index():
            QMessageBox.information(self, "线束导航",
                                    i18n.trf("未找到线号 {des}", des=des))
            return
        # 线号 → 每页对应的导线 uid（当前页用画布实时数据）
        hits = []
        cur_wires = None
        if self.current_page_id is not None:
            cur_wires = self.scene.serialize_wires()
        for p in self.db.list_pages():
            pid = p.get("id")
            rows = cur_wires if pid == self.current_page_id else (p.get("wires") or [])
            for w in rows or []:
                if not isinstance(w, dict) or w.get("aux_base"):
                    continue
                if str(w.get("wire_designation") or "").strip() != des:
                    continue
                uid = w.get("uid")
                if uid:
                    hits.append((uid, pid))
        if not hits:
            QMessageBox.information(self, "线束导航",
                                    i18n.trf("未找到线号 {des}", des=des))
            return
        # 默认定位到最上面一页（hits 按 db.list_pages() 顺序），
        # 其余页的线在查找窗口里手动点击定位。
        target_pid = hits[0][1]
        center = None
        if target_pid == self.current_page_id:
            for it in self.scene.items():
                if (isinstance(it, WireItem)
                        and str(it.wire.get("wire_designation") or "").strip() == des):
                    center = it
                    break
        self._show_wire_find(hits, title=des, center_item=center,
                             target_page_id=target_pid)

    def _on_wire_found(self, wire_item):
        """查找模式点击导线：按电气/几何连通性（含跨页跨接、跨接块点位）汇总整束导线。"""
        uid = wire_item.wire.get("uid")
        title = (wire_item.wire.get("wire_designation")
                 or wire_item.wire.get("cross_ref") or "导线")
        self._show_wire_find([(uid, self.current_page_id)], title=title,
                             center_item=wire_item)

    def refresh_device_list(self):
        """重建元件列表；异常时也保证恢复重绘（避免列表“冻住”后看不到任何更新）。"""
        # 点位红/绿状态一律按当前场景实时重建：先让“已连接”缓存失效，避免读到旧状态
        try:
            self.scene._pin_conn_cache = None
        except Exception:
            pass
        scrollbar = self.device_list.verticalScrollBar()
        offset = scrollbar.value()
        try:
            self._fill_device_list()
            self._apply_parts_filter()
            self.device_list.doItemsLayout()
            scrollbar.setValue(offset)
            self._refresh_library_project_usage()
        finally:
            self.device_list.setUpdatesEnabled(True)
            # 原理图改动（引脚/线号/型号/增删插头）立即同步到已打开的线束图
            win = getattr(self, "_harness_win", None)
            if win is not None:
                try:
                    win.refresh()
                except Exception:
                    pass

    def _fill_device_list(self):
        """元件列表：柜子为顶层节点，每个柜子下分柜内/柜外零部件两组；
        无柜子项目则只有一个顶层节点、零部件平铺；每个零部件下方自动列出其设备的
        插头子节点，拖动插头即可单独放置到图纸。"""
        self.device_list.setUpdatesEnabled(False)
        expanded_state = (self._parts_browse_expanded if self._parts_browse_expanded is not None
                          else self._capture_tree_expanded())
        self.device_list.clear()
        self._pin_arm_chip = None   # 点位方块随列表重建，旧控件指针作废
        # 旧高亮节点/方块已随列表销毁，只保留定位键，重建后按新节点重新着色
        self._tree_highlight = []
        self._tree_highlight_anchor = None
        self._pin_chips = {}        # payload → _PinChip（画布双击点位定位用）
        self._chip_items = {}       # payload → 承载点位网格的树行
        self._conn_items = {}       # (part_id, connector_id) → 插头树节点
        parts = self.db.list_project_parts()
        # 旧工程可能残留重名数据（读取不报错，但列表明确标记，便于用户改名）
        _name_count = {}
        for p in parts:
            key = str(p.get("name") or "").strip().lower()
            if key:
                _name_count[key] = _name_count.get(key, 0) + 1
        self._dup_part_names = {k for k, c in _name_count.items() if c > 1}
        self._part_placements_cache = self._part_placements()   # 统一“已放置”来源
        placed = self._placed_keys_all(self._part_placements_cache)
        if self._project_mode() == "none":
            # 无柜子项目：零部件直接平铺在“无柜子项目”节点下，不区分柜内/柜外
            self._fill_device_list_none(parts, placed, expanded_state)
            return
        none_id = self.db.get_none_cabinet_id()
        # 有柜子模式：只遍历普通柜子，排除“无柜子项目”记录
        cabinets = [c for c in self.db.list_cabinets() if c["id"] != none_id]
        if not cabinets:
            # 尚无柜子：提示用户右键新建柜子或无柜子项目
            tip = QTreeWidgetItem([i18n.tr("（暂无柜子，请右键点击列表空白处新建）"),
                                   "", "", "", ""])
            tip.setData(0, Qt.ItemDataRole.UserRole, {"type": "empty"})
            tip.setFlags(tip.flags() & ~Qt.ItemFlag.ItemIsSelectable & ~Qt.ItemFlag.ItemIsDragEnabled)
            tip.setForeground(0, QColor(theme.palette(theme.current())["sub"]))
            self.device_list.addTopLevelItem(tip)
            # 空工程也要应用保存的列宽：否则重启后列宽看起来“回到默认”
            self._apply_device_cols()
            self._reapply_tree_highlight()
            self.device_list.setUpdatesEnabled(True)
            return
        for cab in cabinets:
            body = next((p for p in parts
                         if p.get("kind") == "cabinet" and p.get("cabinet_id") == cab["id"]
                         and p.get("link_cabinet_id") == cab["id"]), None)
            model = (body or {}).get("part_number") or ""
            citem = QTreeWidgetItem([cab["name"], cab["name"], model,
                                     "", " ".join((cab.get("remark") or "").splitlines())])
            citem.setData(0, Qt.ItemDataRole.UserRole, {"type": "cabinet", "id": cab["id"]})
            category_icons.set_item_icon(citem, folder="cabinet")
            cabinet_font = theme.cabinet_name_font()
            citem.setFont(0, cabinet_font)
            citem.setFont(1, cabinet_font)
            self.device_list.addTopLevelItem(citem)
            # 柜本体插头集中在柜子顶部，插头和点位仍可直接拖入图纸。
            if body and body.get("device_id"):
                connector_group = self._new_group_item(
                    i18n.tr("柜子插头"), {"type": "cabinet_connectors", "cabinet_id": cab["id"]},
                    folder="cabinet_connectors")
                citem.addChild(connector_group)
                self._add_connector_children(connector_group, body, placed)
                if not connector_group.childCount():
                    citem.removeChild(connector_group)
            for key, title in (("cabinet", "柜内零部件"), ("field", "柜外零部件")):
                # 柜本体零部件不进入柜内/柜外列表，通过柜子右键“放置柜本体”使用
                group = [p for p in parts
                         if p.get("cabinet_id") == cab["id"] and p.get("mounting") == key
                         and not (p.get("kind") == "cabinet"
                                  and p.get("link_cabinet_id") == cab["id"])]
                gitem = self._new_group_item(
                    i18n.tr(title),
                    {"type": "mount", "cabinet_id": cab["id"], "mounting": key},
                    folder="inside" if key == "cabinet" else "outside")
                citem.addChild(gitem)
                self._fill_part_folders(gitem, group, cab["id"], key, placed)
        self._restore_tree_expanded(expanded_state)
        # 列宽：沿用用户拖动后的保存值（无论列表是否有内容都会应用）
        self._apply_device_cols()
        # 点位网格行撑满列表宽度并贴左侧
        self._fit_parts_default_width()
        self._reapply_tree_highlight()
        self.device_list.setUpdatesEnabled(True)

    def _fill_part_folders(self, root, parts, cabinet_id, mounting, placed):
        folders = self.db.list_part_folders(cabinet_id, mounting) if cabinet_id is not None else []
        folder_ids = {folder["id"] for folder in folders}
        children = {}
        for folder in folders:
            parent_id = folder["parent_id"]
            children.setdefault(parent_id if parent_id in folder_ids else None, []).append(folder)
        by_folder = {}
        for part in parts:
            folder_id = part.get("part_folder_id")
            by_folder.setdefault(folder_id if folder_id in folder_ids else None, []).append(part)

        def add_children(parent, parent_id):
            for folder in children.get(parent_id, ()):
                item = self._new_group_item(
                    folder["name"], {"type": "folder", "id": folder["id"],
                                     "cabinet_id": cabinet_id, "mounting": mounting})
                parent.addChild(item)
                add_children(item, folder["id"])
                for part in by_folder.get(folder["id"], ()):
                    self._add_part_node(item, part, cabinet_id, placed)

        add_children(root, None)
        unclassified = by_folder.get(None, ())
        if unclassified and folders:
            item = self._new_group_item(
                i18n.tr("未分类"),
                {"type": "mount", "cabinet_id": cabinet_id, "mounting": mounting,
                 "unclassified": True})
            root.addChild(item)
            root = item
        for part in unclassified:
            self._add_part_node(root, part, cabinet_id, placed)
        return bool(parts or folders)

    def _fill_device_list_none(self, parts, placed, expanded_state):
        """无柜子项目：一个顶层柜子节点，零部件直接平铺其下，不区分柜内/柜外。"""
        none_id = self.db.get_none_cabinet_id()
        parent_item = None
        if none_id is not None:
            cab = self.db.get_cabinet(none_id) or {}
            none_title = i18n.tr("无柜子项目")
            citem = QTreeWidgetItem([cab.get("name") or none_title,
                                     cab.get("name") or "", "", "", ""])
            citem.setData(0, Qt.ItemDataRole.UserRole,
                          {"type": "cabinet", "id": none_id})
            category_icons.set_item_icon(citem, folder=True)
            cabinet_font = theme.cabinet_name_font()
            citem.setFont(0, cabinet_font)
            citem.setFont(1, cabinet_font)
            self.device_list.addTopLevelItem(citem)
            parent_item = citem
        # 无柜子项目记录缺失（异常数据）时回退为顶层平铺，保证列表可用
        root = parent_item if parent_item is not None \
            else self.device_list.invisibleRootItem()
        components = [p for p in parts if p.get("kind") != "cabinet"]
        if not self._fill_part_folders(root, components, none_id, "cabinet", placed):
            tip = QTreeWidgetItem(
                [i18n.tr("（暂无元件，请右键点击列表空白处新建）"), "", "", "", ""])
            tip.setData(0, Qt.ItemDataRole.UserRole, {"type": "empty"})
            tip.setFlags(tip.flags() & ~Qt.ItemFlag.ItemIsSelectable
                         & ~Qt.ItemFlag.ItemIsDragEnabled)
            tip.setForeground(0, QColor(theme.palette(theme.current())["sub"]))
            if parent_item is not None:
                parent_item.addChild(tip)
            else:
                self.device_list.addTopLevelItem(tip)
        self._restore_tree_expanded(expanded_state)
        self._apply_device_cols()
        self._fit_parts_default_width()
        self._reapply_tree_highlight()
        self.device_list.setUpdatesEnabled(True)

    def _fit_parts_default_width(self):
        """未保存布局时，元件列表保持用户指定的 200px 默认宽度。"""
        if self._layout_saved:
            return      # 用户已保存过宽度 → 尊重用户设置
        sizes = self.main_split.sizes()
        if len(sizes) >= 2 and sizes[0] != self.PARTS_PANEL_DEFAULT_WIDTH:
            total = max(sum(sizes), self.PARTS_PANEL_DEFAULT_WIDTH + 300)
            self.main_split.setSizes([
                self.PARTS_PANEL_DEFAULT_WIDTH,
                max(300, total - self.PARTS_PANEL_DEFAULT_WIDTH),
            ])

    # ---------- 布局尺寸持久化 ----------
    def _restore_ui_layout(self):
        """恢复上次保存的分隔条尺寸与元件列表列宽。"""
        s = QSettings()
        st = s.value("ui/main_split", type=QByteArray)
        if isinstance(st, QByteArray) and not st.isEmpty():
            self.main_split.restoreState(st)
        st = s.value("ui/left_split", type=QByteArray)
        if isinstance(st, QByteArray) and not st.isEmpty():
            self.left_split.restoreState(st)
        # 显式像素尺寸兜底：避免个别环境下 saveState 失效导致宽度回到默认
        main_px = self._parse_cols(s.value("ui/main_split_sizes"))
        if main_px and len(main_px) >= 2 and all(x > 0 for x in main_px[:2]):
            self.main_split.setSizes(main_px)
        left_px = self._parse_cols(s.value("ui/left_split_sizes"))
        if left_px and all(x > 0 for x in left_px):
            self.left_split.setSizes(left_px)
        # 是否已有用户保存过的布局：有则以用户值为准，不再自动调整默认宽度
        main_state = s.value("ui/main_split", type=QByteArray)
        self._layout_saved = bool(
            main_px or (isinstance(main_state, QByteArray) and not main_state.isEmpty()))
        self._device_cols = self._parse_cols(s.value("ui/device_cols"))
        self._device_header = s.value("ui/device_header", type=QByteArray)

    @staticmethod
    def _parse_cols(raw):
        """列宽配置解析：注册表返回 list，ini 返回 "a, b, c" 字符串。"""
        if raw is None:
            return None
        if isinstance(raw, str):
            raw = raw.split(",")
        cols = []
        for c in raw:
            try:
                cols.append(int(str(c).strip()))
            except ValueError:
                cols.append(0)
        return cols or None

    @staticmethod
    def _int_setting(key, default, lo=None, hi=None):
        """读取整型设置并钳制到 [lo, hi]，异常时回退默认值。"""
        try:
            val = int(QSettings().value(key, default))
        except (TypeError, ValueError):
            val = int(default)
        if lo is not None:
            val = max(lo, val)
        if hi is not None:
            val = min(hi, val)
        return val

    def _set_parts_view_settings(self, icon_margin, tree_indent, persist=True):
        """应用元件列表显示设置：点位图标左侧距离 + 层级缩进。"""
        margin = max(0, min(60, int(icon_margin)))
        indent = max(0, min(60, int(tree_indent)))
        self._parts_icon_margin = margin
        self._parts_indent = indent
        self.device_list.left_margin = margin
        self.device_list.setIndentation(indent)
        self.page_tree.setIndentation(indent)
        self.device_list.schedule_grid_fit()
        if persist:
            s = QSettings()
            s.setValue("ui/parts_icon_margin", margin)
            s.setValue(_SIDEBAR_TREE_INDENT_KEY, indent)

    def _apply_font_size(self, size, persist=True):
        """应用全局字体大小（8-24 pt）：更新应用默认字体并同步未自定义字体的控件。"""
        size = max(8, min(24, int(size)))
        self._font_size = size
        app = QApplication.instance()
        if app is not None:
            try:
                base = QFont(app.font())
                base.setPointSize(size)
                app.setFont(base)
            except RuntimeError:
                base = None
            if base is not None:
                # 仅调整仍继承默认字体的控件；设置了自有字体的控件保持不变
                for w in app.allWidgets():
                    try:
                        if w.testAttribute(Qt.WidgetAttribute.WA_SetFont):
                            continue
                        f = QFont(w.font())
                        if f.pointSize() != size:
                            f.setPointSize(size)
                            w.setFont(f)
                    except (RuntimeError, TypeError):
                        continue
        if persist:
            QSettings().setValue("ui/font_size", size)
        # 字号变化后按新字号重建列表（初始化阶段属性可能尚未就绪）
        try:
            self.refresh_device_list()
        except Exception:
            pass
        try:
            self.page_tree.reload()
        except Exception:
            pass

    def _save_ui_layout(self, *_):
        """拖动分隔条后实时保存（左面板 / 图纸导航 / 画布 的相对尺寸）。"""
        if self.left_split.isHidden():
            return
        main_sizes, left_sizes = self.main_split.sizes(), self.left_split.sizes()
        if not all(main_sizes) or not all(left_sizes):
            return
        s = QSettings()
        s.setValue("ui/main_split", self.main_split.saveState())
        s.setValue("ui/left_split", self.left_split.saveState())
        # 同时保存显式像素尺寸：saveState 在个别环境可能失效，像素值作为兜底
        s.setValue("ui/main_split_sizes", main_sizes)
        s.setValue("ui/left_split_sizes", left_sizes)
        if not self.dock_lib.isHidden() and self.dock_lib.width() > 0:
            s.setValue("ui/library_dock_width", self.dock_lib.width())
        self._layout_saved = True

    def _save_toolbar_state(self, *_):
        """保存工具栏摆放位置（拖动到哪一行 / 上下边缘 / 浮动窗口）。"""
        # 编辑态只有“保存并退出”才写入；取消不得改动已保存布局
        if getattr(self, "_toolbar_edit_on", False):
            return
        QSettings().setValue("ui/toolbar_state", self.saveState())

    def _toolbar_edit_targets(self):
        """可参与“操作栏编辑”的工具栏（两排主操作栏 + 右侧导线属性栏）。"""
        return [tb for tb in (getattr(self, "main_toolbar", None),
                              getattr(self, "main_toolbar_row2", None),
                              getattr(self, "wire_toolbar", None))
                if tb is not None]

    def _toggle_toolbar_edit(self, on):
        """视图菜单“操作栏编辑”：进入/退出顶部操作栏布局编辑。

        进入：允许条目拖动并显示非模态编辑面板；
        退出：保存顺序后恢复常规不可拖动状态。每个图标都是独立个体，
        落点即插入位置，因此不再把功能区块强制收拢成连续整体。
        """
        tbs = self._toolbar_edit_targets()
        if not tbs:
            return
        if on:
            if getattr(self, "_toolbar_edit_on", False):
                return
            # 记录完整结构（含分隔线对象与两排分布），供“取消”精确还原
            self._toolbar_edit_snapshot = {tb: tb.snapshot_actions() for tb in tbs}
            self._toolbar_edit_new_actions = []
            self._toolbar_edit_on = True
            for tb in tbs:
                tb.set_drag_edit_mode(True)
                tb._selected_sep = None
                tb.setCursor(Qt.CursorShape.SizeAllCursor)
                tb.update()
        else:
            if not getattr(self, "_toolbar_edit_on", False):
                return
            self._toolbar_edit_on = False
            self._destroy_sep_ghost()
            for tb in tbs:
                tb.set_drag_edit_mode(False)
                tb._selected_sep = None
                tb.setCursor(Qt.CursorShape.ArrowCursor)
                tb.update()
            self._save_toolbar_order()
            self._save_toolbar_state()
            self._toolbar_edit_new_actions = []
            if getattr(self, "_toolbar_edit_panel", None) is not None:
                self._toolbar_edit_panel.hide()
            self.statusBar().showMessage(i18n.tr("操作栏布局已保存"), 4000)
            return
        if self._toolbar_edit_panel is None:
            self._toolbar_edit_panel = _ToolbarEditPanel(self)
        self._toolbar_edit_panel.show()
        self.statusBar().showMessage(
            i18n.tr("操作栏编辑中：按住图标拖动，松开落位；拖动面板里的竖线可插入分隔线"),
            10000)

    def _cancel_toolbar_edit(self):
        """取消操作栏编辑：完整还原进入前的顺序、分隔线与两排分布，不保存。"""
        tbs = self._toolbar_edit_targets()
        snapshot = getattr(self, "_toolbar_edit_snapshot", {}) or {}
        new_actions = list(getattr(self, "_toolbar_edit_new_actions", []) or [])
        self._toolbar_edit_on = False
        self._destroy_sep_ghost()
        for tb in tbs:
            tb.set_drag_edit_mode(False)
            if tb in snapshot:
                tb.restore_actions(snapshot[tb])
            tb.setCursor(Qt.CursorShape.ArrowCursor)
            tb.update()
        # 编辑态新增的分隔线不属于进入前状态，取消时一并删除
        for a in new_actions:
            a.setParent(None)
            a.deleteLater()
        self._toolbar_edit_new_actions = []
        if getattr(self, "_toolbar_edit_panel", None) is not None:
            self._toolbar_edit_panel.hide()
        act = getattr(self, "act_toolbar_edit", None)
        if act is not None and act.isChecked():
            act.blockSignals(True)
            act.setChecked(False)
            act.blockSignals(False)
        self.statusBar().showMessage(i18n.tr("已取消操作栏编辑"), 3000)

    # ---------- 编辑态：拖动竖线插入分隔 ----------
    def _toolbar_edit_hit(self, global_pos):
        """返回鼠标所在编辑工具栏及局部 x；不在任何编辑工具栏上时返回 (None, None)。"""
        for tb in self._toolbar_edit_targets():
            local = tb.mapFromGlobal(global_pos)
            if tb.rect().contains(local):
                return tb, local.x()
        return None, None

    def _destroy_sep_ghost(self):
        if getattr(self, "_sep_ghost", None) is not None:
            self._sep_ghost.hide()
            self._sep_ghost.deleteLater()
            self._sep_ghost = None

    def _sep_drag_start(self, global_pos):
        """从面板竖线拖柄开始拖动：生成跟随鼠标的小竖线拖影。"""
        self._destroy_sep_ghost()
        pm = QPixmap(9, 28)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(QPen(QColor("#1565c0"), 3))
        p.drawLine(4, 2, 4, 25)
        p.end()
        ghost = QLabel()
        ghost.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.WindowStaysOnTopHint)
        ghost.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ghost.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ghost.setWindowOpacity(0.75)
        ghost.setPixmap(pm)
        ghost.resize(pm.size())
        self._sep_ghost_offset = QPoint(4, 14)
        ghost.move(global_pos - self._sep_ghost_offset)
        ghost.show()
        self._sep_ghost = ghost

    def _sep_drag_update(self, global_pos):
        """拖动中：拖影跟随鼠标，落点竖线提示插到哪两个图标之间。"""
        if getattr(self, "_sep_ghost", None) is not None:
            self._sep_ghost.move(global_pos - self._sep_ghost_offset)
        tb, x = self._toolbar_edit_hit(global_pos)
        for t in self._toolbar_edit_targets():
            if t is not tb and t._drop_indicator is not None:
                t._drop_indicator = None
                t.update()
        if tb is not None:
            tb._set_drop_indicator(tb._target_before(x))

    def _sep_drag_finish(self, global_pos):
        """松手：在落点所在的相邻两图标之间插入一条分隔竖线。"""
        tb, x = self._toolbar_edit_hit(global_pos)
        self._destroy_sep_ghost()
        for t in self._toolbar_edit_targets():
            if t._drop_indicator is not None:
                t._drop_indicator = None
                t.update()
        if tb is None:
            self.statusBar().showMessage(i18n.tr("已取消插入分隔竖线"), 2000)
            return
        sep = tb.insert_separator_at(tb._target_before(x))
        tb._selected_sep = sep
        tb.update()
        self._toolbar_edit_new_actions.append(sep)
        self.statusBar().showMessage(i18n.tr("已插入分隔竖线"), 2000)

    def _toolbar_delete_separator(self):
        """编辑态：删除当前选中的那条分隔竖线。"""
        for tb in self._toolbar_edit_targets():
            sep = tb.selected_separator()
            if sep is None:
                continue
            tb.removeAction(sep)
            tb._selected_sep = None
            tb.update()
            new_actions = getattr(self, "_toolbar_edit_new_actions", []) or []
            if sep in new_actions:
                new_actions.remove(sep)
            self.statusBar().showMessage(i18n.tr("已删除分隔竖线"), 2000)
            return
        self.statusBar().showMessage(i18n.tr("请先在操作栏上单击要删除的竖线"), 3000)

    def _save_toolbar_order(self, *_):
        """保存顶部操作栏的条目顺序（每个分类都可单独拖动换位）。"""
        # 编辑态只有“保存并退出”才写入持久化；取消不得改动已保存布局
        if getattr(self, "_toolbar_edit_on", False):
            return
        s = QSettings()
        s.setValue("ui/toolbar_order_main", self.main_toolbar.order_keys())
        s.setValue("ui/toolbar_order_main2", self.main_toolbar_row2.order_keys())
        s.setValue("ui/toolbar_order_wire", self.wire_toolbar.order_keys())

    def _find_toolbar_action(self, key):
        """在所有顶部工具栏中按 tb_key 找到动作及其当前所属工具栏。"""
        for tb in (self.main_toolbar, self.main_toolbar_row2, self.wire_toolbar):
            for a in tb.actions():
                if str(a.property("tb_key") or "") == key:
                    return tb, a
        return None, None

    def _apply_saved_toolbar_orders(self):
        """Restore saved orders, falling back to the current shipped arrangement."""
        defaults = (
            (self.main_toolbar, "ui/toolbar_order_main",
             "line repeat_connect cross annotate sepx3 terminal cabinet_term sepx5 find sepx0 "
             "wire_join divider sepx2 undo redo sepx1 text rect ellipse arrow import_img import_gallery "
             "sepx4 wire_color wire_width wire_type wire_spacing"),
            (self.main_toolbar_row2, "ui/toolbar_order_main2",
             "rotate mirror_h mirror_v position_lock sepx2 delete zoom_in zoom_out fit sepx0 "
             "align_h align_v align_hdist align_vdist sepx1 harness cabinet_open cabinet_arrange"),
            (self.wire_toolbar, "ui/toolbar_order_wire", ""),
        )
        settings = QSettings()
        orders = {}
        for toolbar, key, default in defaults:
            saved = settings.value(key, default.split())
            orders[toolbar] = [saved] if isinstance(saved, str) and saved else list(saved or [])
        history = [key for key in ("undo", "redo")
                   if not any(key in order for order in orders.values())]
        if history:
            order = next((keys for keys in orders.values() if "undo" in keys or "redo" in keys),
                         orders[self.main_toolbar])
            if "undo" in order:
                index = order.index("undo") + 1
            elif "redo" in order:
                index = order.index("redo")
            elif "text" in order:
                index = order.index("text")
            else:
                index = len(order)
            order[index:index] = history
        if not any("repeat_connect" in order for order in orders.values()):
            for order in orders.values():
                if "line" in order:
                    order.insert(order.index("line") + 1, "repeat_connect")
                    break
        if not any("wire_spacing" in order for order in orders.values()):
            for order in orders.values():
                if "wire_type" in order:
                    order.insert(order.index("wire_type") + 1, "wire_spacing")
                    break
        # Move buttons first. Separator keys are local to each row.
        for toolbar, keys in orders.items():
            for key in keys:
                owner, action = self._find_toolbar_action(key)
                if action is None or action.isSeparator() or owner is toolbar:
                    continue
                owner.removeAction(action)
                toolbar.addAction(action)
                widget = action.defaultWidget() if hasattr(action, "defaultWidget") else None
                if widget is not None:
                    widget.removeEventFilter(owner)
                    widget.installEventFilter(toolbar)
                    widget.show()
        for toolbar, keys in orders.items():
            toolbar.rebuild_layout(keys)

    def _restore_toolbar_state(self):
        """启动时恢复工具栏摆放，并强制回到“上下两排”。

        旧版本保存的 toolbar_state 里两排没有断点，restoreState 会把第二排合并回
        第一排；这里恢复后清空重排，确保 main_toolbar / main_toolbar_row2 永远
        分处上下两排（条目顺序仍按 toolbar_order_* 恢复）。
        """
        st = QSettings().value("ui/toolbar_state", type=QByteArray)
        if isinstance(st, QByteArray) and not st.isEmpty():
            self.restoreState(st)
        self._dock_main_toolbars()
        # 设备库面板不允许被隐藏：忽略旧版保存的隐藏状态
        if getattr(self, "dock_lib", None) is not None:
            self.dock_lib.setVisible(True)

    def _dock_main_toolbars(self):
        area = Qt.ToolBarArea.TopToolBarArea
        tbs = (self.main_toolbar, self.schematic_export_toolbar, self.main_toolbar_row2,
               self.wire_toolbar, self.toolbar_separator)
        for tb in tbs:
            self.removeToolBar(tb)
        self.addToolBar(area, self.main_toolbar)
        self.addToolBar(area, self.schematic_export_toolbar)
        self.addToolBarBreak(area)
        self.addToolBar(area, self.main_toolbar_row2)
        self.addToolBar(area, self.wire_toolbar)
        self.addToolBarBreak(area)
        self.addToolBar(area, self.toolbar_separator)
        for tb in tbs:
            tb.setVisible(True)

    def _reset_window_layout(self):
        """恢复窗口初始布局：工具栏回顶部、左右面板回到默认宽度。"""
        s = QSettings()
        for key in ("ui/main_split", "ui/main_split_sizes",
                    "ui/left_split", "ui/left_split_sizes",
                    "ui/library_dock_width",
                    "ui/toolbar_state", "ui/device_cols", "ui/device_header",
                    "ui/toolbar_order_main", "ui/toolbar_order_main2",
                    "ui/toolbar_order_wire"):
            s.remove(key)
        self._dock_main_toolbars()
        self._apply_saved_toolbar_orders()
        # 右侧设备库停靠面板回右侧（且始终可见，不能关闭）
        if getattr(self, "dock_lib", None) is not None:
            self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_lib)
            if self.center_stack.currentIndex() != 0:
                self.dock_lib.setVisible(True)
        # 左右分隔条恢复默认比例
        self.main_split.setSizes([self.PARTS_PANEL_DEFAULT_WIDTH, 1020])
        self.left_split.setSizes([240, 420])
        self._layout_saved = False
        # 元件列表列宽回自动计算
        self._device_cols = None
        self._device_header = None
        self.refresh_device_list()
        # 欢迎页隐藏侧边面板，编辑页再显示
        if self.center_stack.currentIndex() == 0:
            self.left_split.setVisible(False)
            self.dock_lib.setVisible(False)
        self.statusBar().showMessage(i18n.tr("窗口布局已恢复初始位置"), 4000)

    def _save_device_cols(self, *_):
        """元件列表列宽变化后实时保存（像素宽度 + 表头状态双份）。"""
        cols = [self.device_list.columnWidth(c)
                for c in range(self.device_list.columnCount())]
        self._device_cols = cols
        s = QSettings()
        s.setValue("ui/device_cols", cols)
        # 表头状态同时保存：可保留列宽/列顺序，像素值作为兜底
        try:
            self._device_header = self.device_list.header().saveState()
            s.setValue("ui/device_header", self._device_header)
        except Exception:
            pass

    def _keep_device_column_widths(self):
        """新建或改名后沿用当前列宽，避免新名称改变整列宽度。"""
        self._device_cols = [self.device_list.columnWidth(column)
                             for column in range(self.device_list.columnCount())]

    def _refresh_after_part_creation(self):
        # 首次添加时允许自动适配；之后列宽不随新元件、展开状态或滚动位置变化。
        if any((item.data(0, Qt.ItemDataRole.UserRole) or {}).get("type") == "part"
               for item in iter_tree_items(self.device_list)):
            self._keep_device_column_widths()
        self.refresh_device_list()

    def _apply_device_cols(self):
        """应用保存的列宽，程序调整布局时暂停宽度记录。"""
        n = self.device_list.columnCount()
        cols = self._device_cols
        if cols and len(cols) != n:
            cols = None            # 列数变化（旧保存值错位）→ 忽略旧值
        st = getattr(self, "_device_header", None)
        header = self.device_list.header()
        with QSignalBlocker(header):
            if not cols and isinstance(st, QByteArray) and not st.isEmpty():
                if header.restoreState(st):
                    cols = [self.device_list.columnWidth(c) for c in range(n)]
                    header.moveSection(header.visualIndex(4), 2)
                header.setStretchLastSection(False)
                header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            if cols:
                for column, width in enumerate(cols):
                    if width > 0:
                        self.device_list.setColumnWidth(column, width)
            else:
                for column in range(n):
                    if column == n - 1:  # 备注列按固定初始宽度显示，长备注由视图省略。
                        self.device_list.setColumnWidth(column, header.defaultSectionSize())
                        continue
                    self.device_list.resizeColumnToContents(column)
                    self.device_list.setColumnWidth(column, min(200, self.device_list.columnWidth(column)))

    @staticmethod
    def _tree_node_key(data):
        """元件列表节点的稳定标识（用于重建后恢复展开/收起状态）。"""
        if not isinstance(data, dict):
            return None
        t = data.get("type")
        if t == "cabinet":
            return f"cab:{data.get('id')}"
        if t == "cabinet_connectors":
            return f"cabinet_connectors:{data.get('cabinet_id')}"
        if t == "mount":
            key = f"mount:{data.get('cabinet_id')}:{data.get('mounting')}"
            return f"{key}:unclassified" if data.get("unclassified") else key
        if t == "folder":
            return f"folder:{data.get('id')}"
        if t == "part":
            return f"part:{data.get('id')}"
        if t == "connector":
            return f"conn:{data.get('part_id')}:{data.get('connector_id')}"
        return None

    def _capture_tree_expanded(self):
        """记录当前展开状态：{节点键: 是否展开}。"""
        state = {}

        def walk(item):
            key = self._tree_node_key(item.data(0, Qt.ItemDataRole.UserRole))
            if key is not None and item.childCount():
                state[key] = item.isExpanded()
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.device_list.topLevelItemCount()):
            walk(self.device_list.topLevelItem(i))
        return state

    def _apply_parts_filter(self, *_):
        """搜索只隐藏节点，保留已有点位控件与拖放数据。"""
        self._parts_filter_timer.stop()
        keywords = self.parts_search.text().casefold().split()
        unplaced_only = bool(self.parts_placement_filter.currentData())
        filtering = bool(keywords) or unplaced_only
        if filtering and self._parts_browse_expanded is None:
            self._parts_browse_expanded = self._capture_tree_expanded()
        shown = False

        def walk(item, parent_text=""):
            nonlocal shown
            data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            kind = data.get("type")
            if kind in ("part", "connector"):
                eligible = not unplaced_only or not data.get("fully_placed")
                if keywords:
                    haystack = " ".join((parent_text, *(item.text(i)
                                        for i in range(self.device_list.columnCount())))).casefold()
                    eligible = eligible and all(word in haystack for word in keywords)
                shown = shown or eligible
                item.setHidden(not eligible)
                return eligible
            if kind not in ("cabinet", "cabinet_connectors", "mount", "folder"):
                item.setHidden(filtering)
                return not filtering
            path = parent_text + " " + item.text(0)
            visible = [walk(item.child(i), path) for i in range(item.childCount())]
            eligible = not filtering or any(visible)
            item.setHidden(not eligible)
            if filtering and eligible:
                item.setExpanded(True)
            return eligible

        was_enabled = self.device_list.updatesEnabled()
        self.device_list.setUpdatesEnabled(False)
        try:
            for i in range(self.device_list.topLevelItemCount()):
                walk(self.device_list.topLevelItem(i))
            if not filtering and self._parts_browse_expanded is not None:
                self._restore_tree_expanded(self._parts_browse_expanded)
                self._parts_browse_expanded = None
            self.parts_no_matches.setVisible(filtering and not shown)
        finally:
            self.device_list.setUpdatesEnabled(was_enabled)
        self.device_list.schedule_grid_fit()

    def _restore_tree_expanded(self, state):
        """重建后恢复展开状态；没有记录的节点默认收起。"""

        def walk(item):
            data = item.data(0, Qt.ItemDataRole.UserRole)
            key = self._tree_node_key(data)
            if item.childCount():
                item.setExpanded(state.get(key, False))
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.device_list.topLevelItemCount()):
            walk(self.device_list.topLevelItem(i))

    @staticmethod
    def _unplaced_part_color():
        return QColor(theme.status_red())

    def _add_part_node(self, parent_item, p, cabinet_id, placed):
        """在（分组/文件夹）节点下添加一个零部件节点，并生成其插头/引脚子节点。"""
        is_link = p.get("kind") == "cabinet"
        remark = p.get("remark") or ""
        list_remark = " ".join(line.strip() for line in remark.splitlines() if line.strip())
        # 第二列 = 设备库中的设备名称（不是项目零部件名称）
        dev_id = self._part_device_id(p)
        full_dev = {}
        if dev_id:
            try:
                _p2, full_dev = self._resolve_part(p["id"])
                full_dev = full_dev or {}
            except Exception:
                full_dev = {}
        device_name = str(full_dev.get("name") or "")
        model = str(full_dev.get("part_number", p.get("part_number")) or "")
        # 第三列仅显示零部件型号；第四列（插头型号）留给下面的插头节点
        item = QTreeWidgetItem([p["name"], device_name, model, "", list_remark])
        category = full_dev.get("category") or ("cabinet" if is_link else "other")
        item.setData(0, Qt.ItemDataRole.UserRole,
                     {"type": "part", "id": p["id"], "cabinet_id": cabinet_id,
                      "category": category,
                      "fully_placed": self._part_placement_status(
                          p, self._part_placements_cache, full_dev, placed=placed) == "full"})
        tooltip = [p["name"], *(value for value in (device_name, model, remark) if value)]
        if str(p.get("name") or "").strip().lower() in getattr(self, "_dup_part_names", set()):
            tooltip.append(i18n.tr("该元件标识在工程内重复，请重命名后保存。"))
        item.setToolTip(0, "\n".join(tooltip))
        item.setToolTip(4, remark)
        # 零部件本身不可拖动（只允许拖动其插头 / 端子点位）
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
        # 任意图纸页上有这个元件的实例（整件、插头或点位），元件行即变绿。
        part_placed = bool(self._part_placements_cache.get(p["id"]))
        color = QColor(theme.palette(theme.current())["success"]) if part_placed else self._unplaced_part_color()
        for c in range(self.device_list.columnCount()):
            item.setForeground(c, color)
        parent_item.addChild(item)
        # 零部件下自动生成插头子节点（来自其关联设备），拖动即放置
        self._add_connector_children(item, p, placed)
        return item

    def _part_device_id(self, part):
        """零部件的设备 id；柜子引用使用被引用柜子的柜本体设备（实时跟随设备库更新）。"""
        did = part.get("device_id")
        if not did and part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            did = self.db.get_cabinet_body_device_id(part["link_cabinet_id"])
        return did

    def _add_connector_children(self, parent_item, part, placed=None):
        """在零部件节点下生成插头/点位。

        普通设备：插头子节点（可单独拖放）。
        多页分布：每个插头一个可展开/收起的列表分组，分组内是该插头的点位网格。
        端子排：不再拆引脚，一个端子序号就是一个点位，全部点位放在同一个网格里。

        注意：插头与引脚一律按设备库中的录入顺序输出，不做任何自动排序
        （端子序号 / 插头型号 / 引脚序号允许包含空格，也原样显示）。
        """
        did = self._part_device_id(part)
        if not did:
            return
        try:
            _part, full = self._resolve_part(part["id"])
        except Exception:
            return
        if not full:
            return
        pin_level = uses_pin_level_symbols(full)
        is_terminal = full.get("category") == "terminal"
        placed = placed or set()
        unplaced_color = self._unplaced_part_color()
        GREEN = QColor(theme.palette(theme.current())["success"])
        conns = list(full.get("connectors", []))

        if is_terminal:
            # 端子排：端子序号 + 引脚名 组成点位标号（1A 1B 2A 2B）
            points = []
            for i, conn in enumerate(conns, start=1):
                sequence = terminal_sequence(conn, i)
                pins = list(conn.get("pins", []))
                for p in pins:
                    label = terminal_pin_label(sequence, p)
                    points.append({
                        "text": label,
                        "payload": f"pin:{part['id']}:{conn['id']}:{p['id']}",
                        "placed": (part["id"], conn["id"], p["id"]) in placed,
                        "tooltip": i18n.trf(
                            "端子 {label}{name}\n拖到图纸放置该端子引脚",
                            label=label,
                            name=(i18n.trf("（{name}）", name=p['name'])
                                  if p.get('name') else '')),
                    })
            if points:
                grid = PinPointGrid(points, self._activate_pin_payload,
                                    clicked=self._arm_pin_chip,
                                    located=self._locate_payload,
                                    drag_mime=SchematicView._PART_MIME,
                                    menu_actions=self._add_pin_remark_actions)
                gitem = QTreeWidgetItem([""])
                gitem.setFlags(Qt.ItemFlag.NoItemFlags)
                parent_item.addChild(gitem)
                gitem.setFirstColumnSpanned(True)
                self.device_list.add_grid_row(gitem, grid)
                self._register_pin_chips(grid, gitem)
            return

        for conn in conns:
            pins = list(conn.get("pins", []))
            plug_title = str(conn.get("plug_no") or "")
            if not plug_title.strip():
                plug_title = str(part.get("name") or conn["id"])
            models = [" ".join(line.strip() for line in str(conn.get(key) or "").splitlines()
                               if line.strip()) for key in ("model", "model_wire")]
            plug_models = " / ".join(model for model in models if model)
            remark = (remark_text(part, full, connector_remark_key(conn["id"]))
                      if supports_connector_remarks(full) else "")
            list_remark = " ".join(line.strip() for line in remark.splitlines() if line.strip())
            if not pin_level:
                ci = QTreeWidgetItem([plug_title, "", "", plug_models, list_remark])
                ci.setToolTip(4, remark)
                ci.setToolTip(0, i18n.trf(
                    "插头 {plug}（{n} 个点位）{models}\n"
                    "拖到图纸中仅放置该插头的符号与点位",
                    plug=plug_title, n=len(pins),
                    models=('　' + plug_models) if plug_models else ''))
                ci.setData(0, Qt.ItemDataRole.UserRole,
                           {"type": "connector", "part_id": part["id"],
                            "connector_id": conn["id"],
                            "placed": (part["id"], conn["id"], None) in placed,
                            "fully_placed": (part["id"], conn["id"], None) in placed})
                self._conn_items[(part["id"], conn["id"])] = ci
                color = GREEN if (part["id"], conn["id"], None) in placed else unplaced_color
                for c in range(self.device_list.columnCount()):
                    ci.setForeground(c, color)
                parent_item.addChild(ci)
                continue

            points = []
            for p in pins:
                num = p.get("number") or p.get("id")
                pkey = (part["id"], conn["id"], p["id"])
                points.append({
                    "text": str(num),
                    "payload": f"pin:{part['id']}:{conn['id']}:{p['id']}",
                    "placed": pkey in placed,
                    "tooltip": i18n.trf(
                        "插头 {plug} · 引脚 {pin} {name}\n拖到图纸中单独放置该点位",
                        plug=plug_title, pin=num, name=p.get('name') or ''),
                })
            if not points and not remark:
                continue
            gi = QTreeWidgetItem([plug_title, "", "", plug_models, list_remark])
            gi.setToolTip(4, remark)
            gi.setData(0, Qt.ItemDataRole.UserRole,
                       {"type": "connector", "part_id": part["id"],
                        "connector_id": conn["id"], "group_only": True,
                        "placed": any(pt["placed"] for pt in points),
                        "fully_placed": all(pt["placed"] for pt in points)})
            gi.setToolTip(0, i18n.trf(
                "插头 {plug}（{n} 个点位）\n"
                "点击三角展开/收起点位；图形化编辑器里可统一修改本插头引脚图形",
                plug=plug_title, n=len(points)))
            self._conn_items[(part["id"], conn["id"])] = gi
            # 插头行：该插头下任一实例已放置即绿（部分放置时这里绿）
            color = GREEN if any(pt["placed"] for pt in points) else unplaced_color
            for c in range(self.device_list.columnCount()):
                gi.setForeground(c, color)
            if part.get("kind") != "cabinet" and full.get("category") != "cabinet":
                f = gi.font(0)
                f.setBold(True)
                gi.setFont(0, f)
            parent_item.addChild(gi)
            if not points:
                continue

            grid = PinPointGrid(points, self._activate_pin_payload,
                                clicked=self._arm_pin_chip,
                                located=self._locate_payload,
                                drag_mime=SchematicView._PART_MIME,
                                menu_actions=self._add_pin_remark_actions)
            gitem = QTreeWidgetItem([""])
            gitem.setFlags(Qt.ItemFlag.NoItemFlags)
            # 挂在插头节点下：插头行自带三角箭头，可展开/收起本插头的点位
            gi.addChild(gitem)
            gitem.setFirstColumnSpanned(True)
            self.device_list.add_grid_row(gitem, grid)
            self._register_pin_chips(grid, gitem)

    def _register_pin_chips(self, grid, gitem):
        """登记点位方块与所在树行，供画布双击点位时紫色定位。"""
        for chip in getattr(grid, "chips", []):
            self._pin_chips[chip._payload] = chip
            self._chip_items[chip._payload] = gitem

    def _activate_pin_payload(self, payload):
        """图形化点位双击：已放置则定位，否则进入放置模式。"""
        if self._archive_view is not None:
            return
        part_id, cid, pid = self._parse_part_payload(payload)
        if part_id is None:
            return
        placed_keys = self._placed_keys_all()
        if cid is not None and pid is None:
            if (part_id, cid, None) in placed_keys:
                self._locate_part(part_id, cid)
            else:
                self._place_part(part_id, connector_id=cid)
            return
        if pid is not None:
            if (part_id, cid, pid) in placed_keys:
                self._locate_part(part_id, cid, pid)
            else:
                self._place_part(part_id, connector_id=cid, pin_id=pid)

    def _locate_payload(self, payload):
        """点位方块右键“转到位置”：跳转到该点位（或所属插头）在图纸上的位置。"""
        part_id, cid, pid = self._parse_part_payload(payload)
        if part_id is None:
            return
        self._locate_part(part_id, cid, pid)

    def _add_pin_remark_actions(self, menu, payload, placed):
        part_id, connector_id, pin_id = self._parse_part_payload(payload)
        self._add_remark_actions(menu, part_id, connector_id, pin_id, placed)

    def _add_remark_actions(self, menu, part_id, connector_id, pin_id, placed):
        if self._archive_view is not None or part_id is None:
            return
        part, device = self._resolve_part(part_id)
        if not part or not device:
            return
        targets = [(PART_REMARK, "显示元件备注", "删除元件备注")]
        if connector_id is not None and supports_connector_remarks(device):
            targets.append((connector_remark_key(connector_id), "显示插头备注", "删除插头备注"))
        if pin_id is not None:
            targets.append((point_remark_key(connector_id, pin_id), "显示点位备注", "删除点位备注"))
        for key, show_label, delete_label in targets:
            show = menu.addAction(i18n.tr(show_label), lambda k=key:
                                  self._change_list_remark(part_id, connector_id, pin_id, k, True))
            show.setEnabled(bool(remark_text(part, device, key)))
            if placed:
                menu.addAction(i18n.tr(delete_label), lambda k=key:
                               self._change_list_remark(part_id, connector_id, pin_id, k, False))

    def _change_list_remark(self, part_id, connector_id, pin_id, key, show):
        if (part_id, connector_id, pin_id) in self._placed_keys_all():
            item = self._locate_part(part_id, connector_id, pin_id)
            if item is not None:
                self.scene.set_device_remark(item, key, show)
        elif show:
            self._place_part(part_id, connector_id, pin_id, show_remark=key)

    def _new_group_item(self, title, data, *, folder=True):
        item = QTreeWidgetItem([title, "", "", "", ""])
        category_icons.set_item_icon(item, folder=folder)
        item.setData(0, Qt.ItemDataRole.UserRole, data)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        f = item.font(0)
        f.setBold(True)
        item.setFont(0, f)
        return item

    def _on_device_double_click(self, item, col=0):
        item = _component_action_row(item)
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        if data.get("type") == "connector":
            if data.get("group_only"):
                return  # 引脚级类别：插头节点仅作分组，展开后拖引脚
            # 双击插头子节点：若已放置则定位，否则进入放置模式（跨页同样识别）
            part_id = data["part_id"]
            cid = data["connector_id"]
            if (part_id, cid, None) in self._placed_keys_all():
                self._locate_part(part_id, cid)
            else:
                self._place_part(part_id, connector_id=cid)
            return
        if data.get("type") == "pin":
            # 双击引脚子节点（控制器/柜子/端子排）：已放置则定位，否则单独放置该引脚
            part_id = data["part_id"]
            cid = data["connector_id"]
            pinid = data["pin_id"]
            if (part_id, cid, pinid) in self._placed_keys_all():
                self._locate_part(part_id, cid, pinid)
            else:
                self._place_part(part_id, connector_id=cid, pin_id=pinid)
            return
        if data.get("type") == "part":
            if self._archive_view is None:
                self._edit_part(data["id"])

    # ---------- 柜子（顶层组织；本身也是零部件） ----------
    def _new_cabinet(self):
        if self.db.get_none_cabinet_id() is not None:
            QMessageBox.information(self, "新建柜子", "无柜子项目下不能再新建柜子")
            return
        dlg = CabinetDialog(self.db, parent=self)
        dlg.library_changed.connect(self._on_library_changed)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        cab_id = self.db.create_cabinet(**dlg.result_fields())
        self.page_tree.reload()
        self.refresh_device_list()
        pid = self.page_tree.first_page_id()
        if pid:
            self._switch_page(pid)
        cab = self.db.get_cabinet(cab_id)
        self.statusBar().showMessage(i18n.trf(
            "已新建柜子 “{name}”，图纸文件夹与“零部件说明”已自动创建",
            name=cab['name']), 6000)

    def _new_none_cabinet(self):
        """新建无柜子项目：真实柜子记录，零部件平铺其下，与普通柜子互斥。"""
        if self.db.has_regular_cabinet():
            QMessageBox.information(self, "新建无柜子项目",
                                    "已有柜子时不能创建无柜子项目")
            return
        cid = self.db.create_none_cabinet()
        if cid is None:
            QMessageBox.information(self, "新建无柜子项目",
                                    "已有柜子时不能创建无柜子项目")
            return
        self._sync_divider_button()
        self.page_tree.reload()
        self.refresh_device_list()
        cab = self.db.get_cabinet(cid) or {}
        self.statusBar().showMessage(i18n.trf(
            "已新建无柜子项目 “{name}”（零部件平铺，不区分柜内/柜外）",
            name=cab.get('name') or i18n.tr("无柜子项目")), 6000)

    def _edit_cabinet(self, cabinet_id):
        cab = self.db.get_cabinet(cabinet_id)
        if cab is None:
            return
        dlg = CabinetDialog(self.db, cab, self)
        dlg.library_changed.connect(self._on_library_changed)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dlg.result_fields()
        self.db.update_cabinet(cabinet_id, **fields)
        if fields.get("name") != cab["name"]:
            self._keep_device_column_widths()
            with QSignalBlocker(self.page_tree):
                self.page_tree.reload(self.current_page_id)
                if self.center_stack.currentWidget() is self.cover_page:
                    self.page_tree.select_cover()
        self.part_cache.clear()
        self._refresh_part_views()

    def _delete_cabinet(self, cabinet_id):
        cab = self.db.get_cabinet(cabinet_id)
        if cab is None:
            return
        r = QMessageBox.question(
            self, "删除柜子",
            i18n.trf("确定删除柜子 “{name}”？\n\n"
                     "其柜内/柜外零部件、柜本体引用、分界线、图纸文件夹（含全部页面内容）"
                     "以及正式版记录都会被删除，且无法恢复。", name=cab['name']))
        if r != QMessageBox.StandardButton.Yes:
            return
        if self.current_page_id is not None:
            try:
                self._save_current_page()
            except Exception:
                pass
        try:
            self.db.delete_cabinet(cabinet_id)
        except Exception as exc:
            QMessageBox.warning(self, "删除柜子", i18n.trf(
                "删除柜子失败：{err}\n\n请先关闭查阅中的正式版图纸后重试。", err=exc))
            return
        self.part_cache.clear()
        self._find_highlight = {}
        self._find_branch_highlight = {}
        self._find_unannotated = False
        self._find_branch_focus = None
        self.scene.clearSelection()
        self.scene.set_find_highlight(set())
        # 柜子及其页面已删除：跨接点/跨接块汇总必须重新统计，否则导航会残留旧条目
        self.page_tree._last_cross_sel = None
        self.page_tree._last_block_sel = None
        self.page_tree.reload()
        self._refresh_cross_ref_tree()
        self.refresh_device_list()
        # 删除无柜子项目后模式回到 cabinet，分界线按钮随之恢复可用
        self._sync_divider_button()
        if self.current_page_id is not None and self.db.get_page(self.current_page_id):
            self._switch_page(self.current_page_id)
        else:
            pid = self.page_tree.first_page_id()
            if pid:
                self._switch_page(pid)
            else:
                self.current_page_id = None
                self.scene.load_elements([], self._resolve_part, [])
                self._reload_dividers()

    # ---------- 项目零部件 CRUD ----------
    def _first_regular_cabinet_id(self):
        """第一个普通柜子的 id（排除无柜子项目）；没有任何柜子时返回 None。"""
        none_id = self.db.get_none_cabinet_id()
        for c in self.db.list_cabinets():
            if c["id"] != none_id:
                return c["id"]
        return None

    def _new_part(self, cabinet_id=None, mounting="cabinet", suggest_category=None,
                  default_folder_id=None):
        none_id = self.db.get_none_cabinet_id()
        no_cabinet = none_id is not None
        if no_cabinet:
            # 无柜子项目：零部件一律归属于无柜子项目，且不区分柜内/柜外
            cabinet_id, mounting = none_id, "cabinet"
        elif cabinet_id is None:
            cabinet_id = self._first_regular_cabinet_id()
        if cabinet_id is None:
            QMessageBox.information(self, i18n.tr("新建元件"), "请先新建柜子或无柜子项目")
            return
        recent_key = "project/last_part_device"
        preset_device_id = None
        recent = self.db.get_setting(recent_key)
        if recent is None:
            recent = self.db.get_setting("project/last_cabinet_part_device")
        try:
            recent_id = int(recent)
        except (TypeError, ValueError):
            recent_id = None
        if recent_id is not None:
            device = self.db.get_device_full(recent_id)
            if device and device.get("category") != "terminal":
                preset_device_id = recent_id
        # 根据柜内已有零部件推断 suggest_category（排除柜本体）
        if preset_device_id is None and suggest_category is None:
            parts = [p for p in self.db.list_project_parts(cabinet_id=cabinet_id, mounting=mounting)
                     if not (p.get("kind") == "cabinet"
                             and p.get("link_cabinet_id") == cabinet_id)]
            cats = [p.get("category") for p in parts if p.get("category")]
            suggest_category = cats[0] if cats else None
        dlg = PartDialog(self.db, default_cabinet_id=cabinet_id,
                         default_mounting=mounting, suggest_category=suggest_category,
                         preset_device_id=preset_device_id,
                         default_folder_id=default_folder_id, parent=self,
                         no_cabinet=no_cabinet)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dlg.result_fields()
        names = self._create_parts(fields, dlg.result_quantity())
        if not names:
            return
        self.db.set_setting(recent_key, fields["device_id"])
        if len(names) == 1:
            self.statusBar().showMessage(
                i18n.trf("已新建元件 “{name}”", name=names[0]), 4000)
        else:
            self.statusBar().showMessage(i18n.trf(
                "已新建 {n} 个元件：{first} ~ {last}",
                n=len(names), first=names[0], last=names[-1]), 5000)

    def _create_parts(self, fields, quantity=1):
        """按数量批量新建零部件：名称填 KA、数量 10 → 自动生成 KA1~KA10。

        若基础名后已有同类序号（如已存在 KA1~KA3），从最大序号之后继续编号，避免重名。
        零部件必须归属真实柜子记录（普通柜子或无柜子项目），绝不创建无归属零部件。
        """
        none_id = self.db.get_none_cabinet_id()
        if none_id is not None:
            fields["cabinet_id"] = none_id
            fields["mounting"] = "cabinet"
        elif fields.get("cabinet_id") is None:
            cabinet_id = self._first_regular_cabinet_id()
            if cabinet_id is None:
                QMessageBox.information(self, i18n.tr("新建元件"),
                                        "请先新建柜子或无柜子项目")
                return []
            fields["cabinet_id"] = cabinet_id
        base = str(fields.get("name") or "").strip()
        qty = max(1, int(quantity or 1))
        if qty == 1:
            existing = self.db.project_part_name_exists(base)
            if existing is not None:
                QMessageBox.warning(
                    self, i18n.tr("元件重名"),
                    i18n.trf("工程中已存在元件标识“{name}”，不能重复创建。", name=base))
                return []
            names = [base]
        else:
            pat = re.compile(r"^" + re.escape(base) + r"(\d+)$")
            start = 0
            for p in self.db.list_project_parts():
                m = pat.match(str(p.get("name") or ""))
                if m:
                    start = max(start, int(m.group(1)))
            names = [f"{base}{start + i}" for i in range(1, qty + 1)]
        created = []
        for name in names:
            f = dict(fields)
            f["name"] = name
            try:
                part_id = self.db.create_project_part(**f)
            except ValueError as exc:
                QMessageBox.warning(self, i18n.tr("元件重名"), str(exc))
                break
            self.part_cache.pop(part_id, None)
            created.append(name)
        self._refresh_after_part_creation()
        return created

    def _new_terminal_part(self, cabinet_id=None, mounting="cabinet",
                           default_folder_id=None):
        """项目内新建端子排：输入数量 → 自动生成 1..N 序号（插入方式同插头点位）。

        端子排必须归属真实柜子记录（普通柜子或无柜子项目）。
        """
        none_id = self.db.get_none_cabinet_id()
        if none_id is not None:
            # 无柜子项目：端子排归属无柜子项目，不区分柜内/柜外
            cabinet_id, mounting = none_id, "cabinet"
        elif cabinet_id is None:
            cabinet_id = self._first_regular_cabinet_id()
        if cabinet_id is None:
            QMessageBox.information(self, "新建端子排", "请先新建柜子或无柜子项目")
            return
        dlg = TerminalPartDialog(self.db, default_cabinet_id=cabinet_id,
                                 default_mounting=mounting,
                                 default_folder_id=default_folder_id, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dlg.result_fields()
        if none_id is not None:
            fields["cabinet_id"] = none_id
            fields["mounting"] = "cabinet"
        elif fields.get("cabinet_id") is None:
            fields["cabinet_id"] = cabinet_id
        try:
            part_id = self.db.create_terminal_block(**fields)
        except ValueError as exc:
            QMessageBox.warning(self, "新建端子排失败", str(exc))
            return
        self.part_cache.pop(part_id, None)
        self._refresh_after_part_creation()
        self.statusBar().showMessage(i18n.trf(
            "已新建端子排（端子 1..{count}，点位逐个拖入图纸）",
            count=fields['count']), 5000)

    def _change_terminal_count(self, part_id):
        """修改已放置端子排的端子数量（用于后续扩展）；已放图纸的端子不能被移除。"""
        import json as _json
        part = self.db.get_project_part(part_id)
        if part is None or part.get("quantity") is None:
            return
        old = max(1, int(part["quantity"]))
        new, ok = QInputDialog.getInt(
            self, "修改端子数量", "端子数量（1..500）：", old, 1, 500)
        if not ok or new == old:
            return
        if new < old:
            used = set()
            for row in self.db.conn.execute("SELECT elements FROM pages"):
                try:
                    elements = _json.loads(row["elements"] or "[]")
                except (_json.JSONDecodeError, TypeError):
                    continue
                for e in elements:
                    if e.get("part_id") != part_id:
                        continue
                    idx = self.db.terminal_connector_index(e.get("connector_id"))
                    if idx is not None and idx > new:
                        used.add(idx)
            if used:
                QMessageBox.warning(
                    self, "无法减少端子数量",
                    i18n.trf("端子序号 {nums} 已放置到图纸中，请先删除这些点位后再减少数量。",
                             nums=i18n.tr("、").join(str(i) for i in sorted(used))))
                return
        self.db.update_project_part(part_id, quantity=new)
        self.part_cache.pop(part_id, None)
        self.refresh_device_list()
        self.statusBar().showMessage(
            i18n.trf("端子数量已改为 {n}", n=new), 4000)

    def _new_part_folder(self, cabinet_id, mounting, parent_id=None):
        title = i18n.tr("新建文件夹" if parent_id is None else "新建子文件夹")
        name, ok = QInputDialog.getText(self, title, i18n.tr("文件夹名称："))
        if not ok or not name.strip():
            return
        try:
            folder_id = self.db.create_part_folder(name.strip(), cabinet_id=cabinet_id,
                                                   mounting=mounting, parent_id=parent_id)
        except ValueError as exc:
            QMessageBox.warning(self, title, str(exc))
            return
        self.refresh_device_list()
        pending = [self.device_list.topLevelItem(i)
                   for i in range(self.device_list.topLevelItemCount())]
        while pending:
            item = pending.pop()
            data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if data.get("type") == "folder" and data.get("id") == folder_id:
                ancestor = item.parent()
                while ancestor is not None:
                    ancestor.setExpanded(True)
                    ancestor = ancestor.parent()
                self.device_list.scrollToItem(item)
                break
            pending.extend(item.child(i) for i in range(item.childCount()))

    def _move_part_order(self, part_id, step):
        if self.db.move_project_part(part_id, step):
            self.refresh_device_list()
            item = self._find_part_tree_item(part_id)
            if item is not None:
                self.device_list.setCurrentItem(item)
                self.device_list.scrollToItem(item)

    def _move_part_to_folder(self, part_id, folder_id, *, mounting=None):
        """移动到文件夹，或移到指定柜内/柜外分组的未分类位置。"""
        part = self.db.get_project_part(part_id)
        if part is None:
            return
        fields = {"part_folder_id": folder_id}
        if folder_id is not None:
            rows = [f for f in self.db.list_part_folders() if f["id"] == folder_id]
            if not rows:
                return
            f = rows[0]
            fields["cabinet_id"] = f.get("cabinet_id")
            fields["mounting"] = f.get("mounting") or "cabinet"
        elif mounting in MOUNT_NAMES and self.db.get_none_cabinet_id() is None:
            fields["mounting"] = mounting
        self.db.update_project_part(part_id, **fields)
        self.part_cache.pop(part_id, None)
        self.refresh_device_list()
        if folder_id is not None:
            message = i18n.tr("零部件已移动到文件夹")
        elif "mounting" in fields:
            message = i18n.trf("零部件已移至{mount}（未分类）",
                               mount=i18n.tr(MOUNT_NAMES[fields["mounting"]]))
        else:
            message = i18n.tr("零部件已移出文件夹（未分类）")
        self.statusBar().showMessage(message, 4000)

    def _rename_part_folder(self, folder_id):
        rows = [f for f in self.db.list_part_folders() if f["id"] == folder_id]
        if not rows:
            return
        name, ok = QInputDialog.getText(self, "重命名文件夹", "文件夹名称：",
                                        text=rows[0]["name"])
        if not ok or not name.strip():
            return
        self.db.rename_folder(folder_id, name.strip())
        self.refresh_device_list()

    def _delete_part_folder(self, folder_id):
        r = QMessageBox.question(
            self, "删除文件夹",
            "确定删除该文件夹及其子文件夹？其中的元件会移到“未分类”。")
        if r != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.delete_part_folder(folder_id)
        except Exception as exc:
            QMessageBox.critical(self, "删除文件夹失败", str(exc))
            return
        self.refresh_device_list()

    def _edit_part(self, part_id):
        part = self._get_part(part_id)
        if part is None:
            return
        if part.get("kind") == "cabinet" and part.get("link_cabinet_id"):
            self._edit_cabinet(part["link_cabinet_id"])
            return
        dlg = PartDialog(self.db, part=part, parent=self)
        dlg.edit_device_requested.connect(lambda device_id: self._edit_device_in_library(device_id, parent=dlg))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        fields = dlg.result_fields()
        before = self.db.get_project_part(part_id) or dict(part)
        references = None
        try:
            if (fields["device_id"] != before.get("device_id")
                    or self.db.device_scope(fields["device_id"]) == "global"):
                self._save_current_page()
                references = self.db.replace_project_part_device(part_id, **fields)
            else:
                self.db.update_project_part(part_id, **fields)
        except ValueError as exc:
            QMessageBox.warning(self, i18n.tr("无法更新元件"), str(exc))
            return
        after = self.db.get_project_part(part_id) or dict(before, **fields)
        if after.get("name") != before.get("name"):
            self._keep_device_column_widths()
        self.part_cache.clear()
        self._refresh_replaced_part_views(references)
        self._push_part_update(part_id, before, after, "修改元件属性", references)

    def _refresh_replaced_part_views(self, references):
        drawing = None
        if references:
            if any(p["page_id"] == self.current_page_id for p in references["pages"]):
                drawing = self.db.get_page(self.current_page_id)
            self.lib_panel.refresh()
            if references["layout"] and self._layout_win is not None:
                self._layout_win.refresh_devices(graphics_changed=True)
                self._layout_win.reload()
        self._refresh_part_views(drawing)

    def _delete_part(self, part_id):
        part = self._get_part(part_id)
        if part is None:
            QMessageBox.information(self, "删除元件", "该元件已不存在，列表将刷新。")
            self.refresh_device_list()
            return
        if (part.get("kind") == "cabinet"
                and part.get("link_cabinet_id") == part.get("cabinet_id")):
            QMessageBox.information(
                self, "柜本体", "柜本体随柜子自动创建，不能单独删除；请到“柜子管理”中删除整个柜子。")
            return
        r = QMessageBox.question(
            self, "删除元件",
            i18n.trf("确定删除元件 “{name}”？图纸上引用它的实例会一并删除。",
                     name=part['name']))
        if r != QMessageBox.StandardButton.Yes:
            return
        page_id = self.current_page_id
        try:
            self._save_current_page()
            # Older pages may lack rendered geometry for pin-connected wires.
            for page in self.db.list_pages():
                if page["id"] == page_id:
                    continue
                removed = {el.get("uid") for el in page["elements"] if el.get("part_id") == part_id}
                affected = [wire for wire in page["wires"] if not wire.get("_geom")
                            and any((wire.get(key) or {}).get("el") in removed for key in ("a", "b"))]
                if affected:
                    temporary = SchematicScene(db=self.db)
                    temporary.load_elements(page["elements"], self._resolve_part, page["wires"])
                    geometry = {item.wire["uid"]: [[pt.x(), pt.y()] for pt in item._points]
                                for item in temporary.items() if isinstance(item, WireItem)}
                    for wire in affected:
                        if wire.get("uid") in geometry:
                            wire["_geom"] = geometry[wire["uid"]]
                    self.db.set_page_wires(page["id"], page["wires"])
            self.db.delete_project_part(part_id)
        except Exception as exc:
            QMessageBox.critical(self, "删除失败", str(exc))
            return
        self.part_cache.pop(part_id, None)
        # 重建导航节点时 Qt 可能自动选中另一页，刷新期间不触发切页。
        with QSignalBlocker(self.page_tree):
            if self._layout_win is not None and self._layout_win.db is self.db:
                self._layout_win.refresh_after_part_deleted(part_id)
            if page_id is None:
                self.refresh_device_list()
                return
            try:
                self._switch_page(page_id, save_current=False)
                item = self.page_tree._find_page_item(page_id)
                if item is not None:
                    self.page_tree.setCurrentItem(item)
            except Exception as exc:
                QMessageBox.warning(self, "刷新图纸失败", str(exc))

    def _placed_keys_on_current(self):
        """返回当前图纸上已放置的 {(part_id, connector_id|None, pin_id|None)} 集合。

        pin_id 非 None 表示该实例只渲染单个引脚（控制器/柜子/端子排的引脚级放置）。
        """
        from .canvas import DeviceItem
        import json as _json
        keys = set()
        for it in self.scene.items():
            if isinstance(it, DeviceItem):
                pin_id = None
                shown = it.element.get("pins_shown")
                if shown:
                    try:
                        arr = _json.loads(shown) if isinstance(shown, str) else shown
                        if isinstance(arr, list) and len(arr) == 1:
                            pin_id = arr[0]
                    except (ValueError, TypeError, _json.JSONDecodeError):
                        pin_id = None
                keys.add((it.element.get("part_id"), it.element.get("connector_id"), pin_id))
        return keys

    def _part_placements(self):
        """统一「已放置」判定：按 part_id 扫描全部图纸页的真实元素（跨所有页）。

        当前页用画布实时数据（未保存的改动也算已放置），不依赖列表标记、
        缓存字段等第二来源。返回 {part_id: [出现处 dict, ...]}。
        """
        import json as _json
        placements = {}
        for page in self._all_pages_with_current():
            for el in (page.get("elements") or []):
                if not isinstance(el, dict):
                    continue
                pid = el.get("part_id")
                if pid is None:
                    continue
                shown = el.get("pins_shown")
                try:
                    arr = _json.loads(shown) if isinstance(shown, str) else shown
                except (ValueError, TypeError, _json.JSONDecodeError):
                    arr = None
                placements.setdefault(pid, []).append({
                    "page_id": page.get("id"),
                    "page_name": page.get("name") or "",
                    "connector_id": el.get("connector_id"),
                    "pin_id": arr[0] if isinstance(arr, list) and len(arr) == 1 else None,
                    "uid": el.get("uid"),
                    "tag": el.get("tag") or "",
                    "x": el.get("x"),
                    "y": el.get("y"),
                })
        return placements

    def _prune_dangling_xref_notes(self):
        """工程级级联清理：删除任何图纸元素后，清除指向它的交叉引用说明。"""
        valid = {o.get("uid") for occs in self._part_placements().values()
                 for o in occs if o.get("uid")}
        return self.scene.prune_xref_notes(valid)

    def _placed_keys_all(self, placements=None):
        """全部图纸页已放置的 {(part_id, connector_id|None, pin_id|None)}。

        整件实例（connector_id/pin_id 均为空）会展开为其全部插头与点位，
        整插头实例展开为该插头下的全部点位：这样“插头行/点位行变绿”与
        元件整体 full 判定都只依赖 _part_placements() 这一份数据。
        """
        placements = self._part_placements() if placements is None else placements
        keys = set()
        for pid, occs in placements.items():
            full_conns = None   # 懒加载该元件的插头结构
            for o in occs:
                cid = o.get("connector_id")
                pin_id = o.get("pin_id")
                keys.add((pid, cid, pin_id))
                if pin_id is not None:
                    continue
                if full_conns is None:
                    try:
                        _p, full = self._resolve_part(pid)
                    except Exception:
                        full = {}
                    full_conns = list((full or {}).get("connectors") or [])
                for c in full_conns:
                    if cid is not None and c.get("id") != cid:
                        continue
                    keys.add((pid, c.get("id"), None))
                    for p in (c.get("pins") or []):
                        keys.add((pid, c.get("id"), p.get("id")))
        return keys

    # ---------- 跨图纸点位 / 插头唯一性 ----------
    @staticmethod
    def _placement_pin_id(el):
        """元素只显示单个引脚时返回该引脚 id；整插头/整件返回 None。"""
        shown = (el or {}).get("pins_shown")
        try:
            arr = json.loads(shown) if isinstance(shown, str) else shown
        except (ValueError, TypeError, json.JSONDecodeError):
            arr = None
        return arr[0] if isinstance(arr, list) and len(arr) == 1 else None

    @classmethod
    def _placement_occurrences(cls, pages):
        """把全部页面元素展开成带图纸名/位置的出现处列表。"""
        out = []
        for page in pages or []:
            for el in page.get("elements") or []:
                if not isinstance(el, dict) or el.get("part_id") is None:
                    continue
                out.append({
                    "part_id": el.get("part_id"),
                    "connector_id": el.get("connector_id"),
                    "pin_id": cls._placement_pin_id(el),
                    "page_id": page.get("id"),
                    "page_name": page.get("name") or "",
                    "uid": el.get("uid"),
                    "tag": el.get("tag") or "",
                    "x": el.get("x"),
                    "y": el.get("y"),
                })
        return out

    @staticmethod
    def _placements_conflict(a, b):
        """两个出现处是否覆盖同一插头/点位（整件 > 整插头 > 单点位）。

        整件符号（connector_id 为空）是多页表示 / 交叉引用用的元件级实例，
        不参与点位 / 插头的全工程唯一性判断；只有插头级与点位级实例互查。
        """
        if a.get("part_id") != b.get("part_id"):
            return False
        if a.get("connector_id") is None or b.get("connector_id") is None:
            return False
        if a.get("connector_id") != b.get("connector_id"):
            return False
        return (a.get("pin_id") is None or b.get("pin_id") is None
                or a.get("pin_id") == b.get("pin_id"))

    @staticmethod
    def _placement_blocked(new, existing):
        """新放置（new）是否应被已有实例（existing）拦下。

        整件符号是多页表示 / 交叉引用用的元件级实例，本身允许跨页重复；
        但一个点位 / 插头一旦在任意页（整件或局部）出现，就不能再放第二次。
        """
        if new.get("part_id") != existing.get("part_id"):
            return False
        if new.get("connector_id") is None:
            return False
        if existing.get("connector_id") is None:
            return True
        if new.get("connector_id") != existing.get("connector_id"):
            return False
        return (new.get("pin_id") is None or existing.get("pin_id") is None
                or new.get("pin_id") == existing.get("pin_id"))

    def _placement_label(self, part_id, connector_id, pin_id):
        """用于提示的实例名称，如「插头 “Q1” 的 XH2.5」「点位 “Q1” 的插头 … 引脚 3」。"""
        try:
            part, dev = self._resolve_part(part_id)
        except Exception:
            part, dev = None, None
        name = (part or {}).get("name") or str(part_id)
        conn = None
        if connector_id is not None:
            conn = next((c for c in (dev or {}).get("connectors") or []
                         if c.get("id") == connector_id), None)
        plug = (conn or {}).get("model") or (conn or {}).get("plug_no") or connector_id
        if pin_id is not None:
            pin = next((p for p in (conn or {}).get("pins") or []
                        if p.get("id") == pin_id), None) if conn else None
            num = (pin or {}).get("number") or (pin or {}).get("id") or pin_id
            noun = i18n.tr("端子序号" if (dev or {}).get("category") == "terminal"
                           else "点位")
            return i18n.trf("{noun} “{name}” 的插头 {plug} 引脚 {num}",
                            noun=noun, name=name, plug=plug, num=num)
        if connector_id is not None:
            return i18n.trf("插头 “{name}” 的 {plug}", name=name, plug=plug)
        return i18n.trf("元件 “{name}”", name=name)

    @staticmethod
    def _placement_location(occ):
        """冲突位置说明：标号 + 图纸内坐标。"""
        bits = []
        if occ.get("tag"):
            bits.append(i18n.trf("标号 {tag}", tag=occ["tag"]))
        try:
            if occ.get("x") is not None and occ.get("y") is not None:
                bits.append(i18n.trf("位置 {x}, {y}",
                                     x=f"{float(occ['x']):.0f}",
                                     y=f"{float(occ['y']):.0f}"))
        except (TypeError, ValueError):
            pass
        return ("（" + "，".join(bits) + "）") if bits else ""

    def _placement_conflict_text(self, new, other):
        """统一的重复放置提示：指名冲突图纸与位置。"""
        return i18n.trf(
            "{label} 已在〈{page}〉使用{loc}，同一插头/点位在全工程只能放置一次。",
            label=self._placement_label(new.get("part_id"), new.get("connector_id"),
                                        new.get("pin_id")),
            page=other.get("page_name") or i18n.tr("未命名图纸"),
            loc=self._placement_location(other))

    def _check_placement_conflict(self, part_id, connector_id, pin_id):
        """放置前校验（画布 place_device 回调）：返回提示文案，无冲突返回 None。"""
        if part_id is None:
            return None
        new = {"part_id": part_id, "connector_id": connector_id, "pin_id": pin_id}
        for occ in self._placement_occurrences(self._all_pages_with_current()):
            if self._placement_blocked(new, occ):
                return self._placement_conflict_text(new, occ)
        return None

    def _find_conflict_in_pages(self, pages, only_uids=None):
        """在给定页面集合里查找重复出现处；only_uids 限定“新放置”的 uid。"""
        occs = self._placement_occurrences(pages)
        cands = [o for o in occs
                 if only_uids is None or o.get("uid") in only_uids]
        for new in cands:
            for other in occs:
                if other is new:
                    continue
                if new.get("uid") and other.get("uid") == new.get("uid"):
                    continue
                if self._placement_blocked(new, other):
                    return new, other
        return None

    def _undo_redo_placement_conflict(self, rec, reverse):
        """撤销/重做前校验：即将恢复的实例是否会在全工程内重复。"""
        if not rec:
            return None
        op = rec.get("op")
        if op == "page_snapshot":
            data = rec.get("after") if reverse else rec.get("before")
            if not isinstance(data, dict) or data.get("page_id") is None:
                return None
            pid = data.get("page_id")
            if pid == self.current_page_id:
                current = {el.get("uid") for el in self.scene.serialize()
                           if isinstance(el, dict)}
            else:
                page = self.db.get_page(pid) or {}
                current = {el.get("uid") for el in (page.get("elements") or [])
                           if isinstance(el, dict)}
            target = [el for el in (data.get("elements") or [])
                      if isinstance(el, dict) and el.get("part_id") is not None]
            new_uids = {el.get("uid") for el in target
                        if el.get("uid") not in current}
            if not new_uids:
                return None
            pages = self._all_pages_with_current()
            for page in pages:
                if page.get("id") == pid:
                    page["elements"] = data.get("elements") or []
                    page["wires"] = data.get("wires") or []
            found = self._find_conflict_in_pages(pages, only_uids=new_uids)
            return self._placement_conflict_text(*found) if found else None
        if op not in ("add_device", "remove_device"):
            return None
        adds = ((op == "add_device" and reverse)
                or (op == "remove_device" and not reverse))
        if not adds:
            return None
        el = rec.get("element") or {}
        if el.get("part_id") is None:
            return None
        new = {
            "part_id": el.get("part_id"),
            "connector_id": el.get("connector_id"),
            "pin_id": self._placement_pin_id(el),
        }
        for occ in self._placement_occurrences(self._all_pages_with_current()):
            if occ.get("uid") == el.get("uid"):
                continue
            if self._placement_blocked(new, occ):
                return self._placement_conflict_text(new, occ)
        return None

    def _duplicate_placement_groups(self, pages=None):
        """全工程重复点位分组：同一组内出现处互相覆盖同一插头/点位。"""
        occs = self._placement_occurrences(
            self.db.list_pages() if pages is None else pages)
        parent = list(range(len(occs)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(len(occs)):
            for j in range(i + 1, len(occs)):
                if self._placements_conflict(occs[i], occs[j]):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[rj] = ri
        groups = {}
        for i in range(len(occs)):
            groups.setdefault(find(i), []).append(occs[i])
        return [g for g in groups.values() if len(g) > 1]

    def _delete_duplicate_elements(self, dup_uids):
        """按 uid 删除历史重复出现处及其导线；返回删除数量。"""
        if not dup_uids:
            return 0
        removed = 0
        changed = set()
        for page in self.db.list_pages():
            els = page.get("elements") or []
            keep = [el for el in els if el.get("uid") not in dup_uids]
            if len(keep) == len(els):
                continue
            removed += len(els) - len(keep)
            wires = [w for w in (page.get("wires") or [])
                     if (w.get("a") or {}).get("el") not in dup_uids
                     and (w.get("b") or {}).get("el") not in dup_uids]
            self.db.set_page_elements(page["id"], keep)
            self.db.set_page_wires(page["id"], wires)
            changed.add(page["id"])
        if changed:
            self.page_tree.reload()
            if self.current_page_id in changed:
                self._switch_page(self.current_page_id)
        return removed

    def _check_historical_duplicates(self):
        """打开工程后检测历史重复点位，由用户决定保留第一处还是全部保留。"""
        if self.db is None:
            return
        groups = self._duplicate_placement_groups()
        if not groups:
            return
        signature = hashlib.md5(repr(sorted(
            (o.get("page_id"), o.get("uid")) for g in groups for o in g
        )).encode("utf-8")).hexdigest()
        if str(self.db.get_setting("dup_placements_ack") or "") == signature:
            return
        dup_count = sum(len(g) - 1 for g in groups)
        lines = []
        for g in groups[:8]:
            first = g[0]
            for occ in g[1:]:
                lines.append(i18n.trf(
                    "· {label}：〈{p1}〉 ↔ 〈{p2}〉",
                    label=self._placement_label(
                        occ.get("part_id"), occ.get("connector_id"),
                        occ.get("pin_id")),
                    p1=first.get("page_name") or i18n.tr("未命名图纸"),
                    p2=occ.get("page_name") or i18n.tr("未命名图纸")))
        if len(groups) > 8:
            lines.append(i18n.trf("……另有 {n} 组重复", n=len(groups) - 8))
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(i18n.tr("发现重复点位"))
        box.setText(i18n.trf(
            "打开工程时检测到 {n} 处重复点位/插头（{g} 组）。",
            n=dup_count, g=len(groups)))
        box.setInformativeText(
            i18n.tr("同一插头/点位在全工程只能放置一次。历史数据不会被静默删除，"
                    "请选择处理方式：\n") + "\n".join(lines))
        b_first = box.addButton(i18n.tr("保留第一处（删除其余）"),
                                QMessageBox.ButtonRole.AcceptRole)
        box.addButton(i18n.tr("全部保留"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(b_first)
        box.exec()
        if box.clickedButton() is not b_first:
            # 用户选择全部保留（或直接关闭）：记录签名，避免每次打开都重复提示
            self.db.set_setting("dup_placements_ack", signature)
            self.statusBar().showMessage(
                i18n.trf("已保留 {n} 处历史重复点位，后续放置仍按唯一性拦截",
                         n=dup_count), 6000)
            return
        dup_uids = {o.get("uid") for g in groups for o in g[1:] if o.get("uid")}
        removed = self._delete_duplicate_elements(dup_uids)
        self.db.set_setting("dup_placements_ack", None)
        self.statusBar().showMessage(
            i18n.trf("已清理 {n} 处重复点位/插头（每组保留第一处）", n=removed), 6000)

    def _part_placement_status(self, part, placements=None, full=None, *, placed=None):
        """区分查找结果中的全部放置、部分放置和未放置。

        规则（分层，不做一刀切）：
        - 无插头/点位：整件已放置即 full；
        - 多页分布 / 端子排：所有插头下的所有点位都放置才算 full；
        - 普通设备：每个插头（整插头实例）都放置才算 full；
        只要有任意实例但未满足上述条件 → partial；完全没有 → none。
        """
        placements = self._part_placements() if placements is None else placements
        occs = placements.get(part.get("id")) or []
        if not occs:
            return "none"
        if full is None:
            try:
                _p, full = self._resolve_part(part["id"])
            except Exception:
                full = {}
        full = full or {}
        conns = list(full.get("connectors") or [])
        if not conns:
            return "full"
        # 与 _placed_keys_all 同源展开（整件/整插头实例覆盖其下全部插头与点位）
        if placed is None:
            placed = self._placed_keys_all({part.get("id"): occs})
        if uses_pin_level_symbols(full):
            required = {(part["id"], c["id"], p["id"]) for c in conns
                        for p in (c.get("pins") or [])}
        else:
            required = {(part["id"], c["id"], None) for c in conns}
        if not required:
            return "full"
        return "full" if required <= placed else "partial"

    def _part_placement_occurrences(self, part_id, connector_id=None,
                                    pin_id=None, placements=None):
        """从统一索引里取某元件（或某插头/点位）的出现处列表。"""
        placements = self._part_placements() if placements is None else placements
        out = []
        for o in placements.get(part_id) or []:
            if connector_id is not None and o.get("connector_id") != connector_id:
                continue
            if pin_id is not None and o.get("pin_id") != pin_id:
                continue
            out.append(o)
        return out

    def _locate_part(self, part_id, connector_id=None, pin_id=None):
        """在图纸中定位零部件（或其某个插头/引脚实例）：选中并滚动到可视区域。
        若当前页没有，遍历所有页面找到后切换过去再定位。"""
        from .canvas import DeviceItem

        def _pin_of(shown):
            try:
                arr = json.loads(shown) if isinstance(shown, str) else shown
            except (ValueError, TypeError, json.JSONDecodeError):
                arr = None
            return arr[0] if isinstance(arr, list) and len(arr) == 1 else None

        def _match(el):
            if el.get("part_id") != part_id or el.get("connector_id") != connector_id:
                return False
            return _pin_of(el.get("pins_shown")) == pin_id

        def _match_whole(el):
            """整件实例：同时覆盖其全部插头/点位（展开后的已放置键要用到）。"""
            return (el.get("part_id") == part_id
                    and el.get("connector_id") is None
                    and _pin_of(el.get("pins_shown")) is None)

        def _match_plug_whole(el):
            """整插头实例：点位未单独放置时，退回到该点位所属插头的位置。"""
            return (pin_id is not None and el.get("part_id") == part_id
                    and el.get("connector_id") == connector_id
                    and _pin_of(el.get("pins_shown")) is None)

        def _find_on_scene():
            for it in self.scene.items():
                if isinstance(it, DeviceItem) and _match(it.element):
                    return it
            if pin_id is not None:
                for it in self.scene.items():
                    if isinstance(it, DeviceItem) and _match_plug_whole(it.element):
                        return it
            if connector_id is not None or pin_id is not None:
                for it in self.scene.items():
                    if isinstance(it, DeviceItem) and _match_whole(it.element):
                        return it
            return None

        it = _find_on_scene()
        if it is None:
            # 到其他页面查找
            for page in self.db.list_pages():
                pid = page["id"]
                if pid == self.current_page_id:
                    continue
                els = page.get("elements") or []
                if any(_match(e) or _match_plug_whole(e) or _match_whole(e) for e in els):
                    self._switch_page(pid)
                    it = _find_on_scene()
                    break
        if it is None:
            name = self._get_part(part_id).get("name") if self._get_part(part_id) else str(part_id)
            QMessageBox.information(
                self, "定位",
                i18n.trf("零部件 “{name}” 尚未放置到任何图纸。", name=name))
            return
        # 停在项目封面时画布不可见：先切回画布，否则选中/居中都发生在隐藏页上
        if self.center_stack.currentIndex() == 2:
            self.center_stack.setCurrentIndex(1)
        self.scene.clearSelection()
        it.setSelected(True)
        view = self.view
        try:
            view.ensureVisible(it, 80, 80)
        except Exception:
            pass
        view.centerOn(it)
        return it

    # ---------- 查找元件 / BOM ----------
    def _select_part_row(self, part_id):
        """在元件列表中选中并滚动到指定零部件行（查找元件结果回填）。"""
        def walk(item):
            data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if data.get("type") == "part" and data.get("id") == part_id:
                return item
            for i in range(item.childCount()):
                found = walk(item.child(i))
                if found is not None:
                    return found
            return None

        for i in range(self.device_list.topLevelItemCount()):
            found = walk(self.device_list.topLevelItem(i))
            if found is not None:
                self.device_list.setCurrentItem(found)
                self.device_list.scrollToItem(found,
                                              QAbstractItemView.ScrollHint.PositionAtCenter)
                return found
        return None

    # ---------- 画布双击插头/点位 → 元件列表紫色定位 ----------
    TREE_HIGHLIGHT_COLOR = "#6a1b9a"      # 深紫文字（浅色主题）
    TREE_HIGHLIGHT_BG = "#f3e5f5"        # 浅紫底色，保证树节点文字可读

    def _on_canvas_instance_double_clicked(self, dev_item, pin_key=None):
        """双击画布上的插头/点位实例：定位元件列表对应节点并紫色显示。

        - 单引脚点位实例 → 对应点位方块
        - 插头实例 → 对应插头节点
        - 整个零件实例 → 零部件节点
        同时自动展开折叠的父节点并滚动到可见；点击空白 / Esc 后恢复原色。
        """
        element = getattr(dev_item, "element", {}) or {}
        part_id = element.get("part_id") or getattr(dev_item, "part_id", None)
        if part_id is None:
            return
        cid = element.get("connector_id")
        if cid is None:
            cid = getattr(dev_item, "_connector_id", None)
        pid = None
        if getattr(dev_item, "is_point", False):
            shown = element.get("pins_shown")
            if isinstance(shown, str):
                try:
                    shown = json.loads(shown)
                except (TypeError, ValueError):
                    shown = None
            if isinstance(shown, (list, tuple)) and len(shown) == 1:
                pid = shown[0]
        if pid is None and pin_key is not None and not str(pin_key).startswith("idx:"):
            pid = pin_key
        self._clear_tree_highlight()
        if pid is not None:
            payload = f"pin:{part_id}:{cid}:{pid}"
            if payload in self._pin_chips:
                self._tree_highlight_key = ("chip", payload)
                self._reapply_tree_highlight(scroll=True)
                return
            # 整件放置（无 connector_id）时按“零件 + 引脚”匹配点位方块
            for known in self._pin_chips:
                if (known.startswith(f"pin:{part_id}:")
                        and known.endswith(f":{pid}")):
                    self._tree_highlight_key = ("chip", known)
                    self._reapply_tree_highlight(scroll=True)
                    return
        if cid is not None:
            self._tree_highlight_key = ("conn", part_id, cid)
        else:
            self._tree_highlight_key = ("conn", part_id, None)
        self._reapply_tree_highlight(scroll=True)

    def _find_part_tree_item(self, part_id):
        def walk(item):
            data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if data.get("type") == "part" and data.get("id") == part_id:
                return item
            for i in range(item.childCount()):
                found = walk(item.child(i))
                if found is not None:
                    return found
            return None

        for i in range(self.device_list.topLevelItemCount()):
            found = walk(self.device_list.topLevelItem(i))
            if found is not None:
                return found
        return None

    def _clear_tree_highlight(self, *_):
        """恢复被紫色定位的树节点/点位方块原色（保持节点展开状态）。"""
        for kind, obj, saved in getattr(self, "_tree_highlight", []):
            try:
                if kind == "item":
                    for col, brush in ((saved or {}).get("fg") or {}).items():
                        obj.setForeground(col, QBrush(brush))
                    for col, brush in ((saved or {}).get("bg") or {}).items():
                        obj.setBackground(col, QBrush(brush))
                        obj.setData(col, _TREE_HL_ROLE, None)
                else:
                    obj.set_highlight(False)
            except (RuntimeError, AttributeError):
                pass
        self._tree_highlight = []
        self._tree_highlight_anchor = None
        self._tree_highlight_key = None

    def _reapply_tree_highlight(self, scroll=False):
        """按当前定位键重新着色（列表重建 / 切页后仍能定位）。

        只着色双击的那一个节点：插头 → 该插头行；点位 → 该点位方块。
        除外节点保持原样（绿色文字、无底色）。行底色额外写入 ``_TREE_HL_ROLE``，
        由 ``_PartsHighlightDelegate`` 真正绘制，避免应用级 QSS 覆盖 setBackground。
        """
        key = getattr(self, "_tree_highlight_key", None)
        if not key:
            return None
        # 重复着色前先恢复旧记录，防止同一行追加两次导致清除时还原成紫色
        if getattr(self, "_tree_highlight", []):
            keep = self._tree_highlight_key
            self._clear_tree_highlight()
            self._tree_highlight_key = keep
        dark = getattr(self, "_dark", False)
        purple = QColor("#ce93d8" if dark else self.TREE_HIGHLIGHT_COLOR)
        bg_name = "#2e1a33" if dark else self.TREE_HIGHLIGHT_BG
        backdrop = QBrush(QColor(bg_name))
        if key[0] == "chip":
            payload = key[1]
            chip = self._pin_chips.get(payload)
            anchor = self._chip_items.get(payload)
            if chip is None or anchor is None:
                return None
            chip.set_highlight(True)
            self._tree_highlight.append(("chip", chip, None))
        else:
            part_id, cid = key[1], key[2]
            anchor = self._conn_items.get((part_id, cid)) if cid is not None else None
            if anchor is None:
                anchor = self._find_part_tree_item(part_id)
            if anchor is None:
                self._tree_highlight_key = None
                return None
            saved = {"fg": {}, "bg": {}}
            for c in range(self.device_list.columnCount()):
                saved["fg"][c] = QBrush(anchor.foreground(c))
                saved["bg"][c] = QBrush(anchor.background(c))
                anchor.setForeground(c, purple)
                anchor.setBackground(c, backdrop)
                # 关键：QSS 会用样式表绘制行背景，必须让委托拿到这个角色才会真正铺底
                anchor.setData(c, _TREE_HL_ROLE, bg_name)
            self._tree_highlight.append(("item", anchor, saved))
        # 自动展开所有折叠的父节点
        p = anchor.parent()
        while p is not None:
            p.setExpanded(True)
            p = p.parent()
        self._tree_highlight_anchor = anchor
        if scroll:
            node = anchor
            while node is not None:
                if node.isHidden():
                    with QSignalBlocker(self.parts_search):
                        self.parts_search.clear()
                    self._apply_parts_filter()
                    parent = anchor.parent()
                    while parent is not None:
                        parent.setExpanded(True)
                        parent = parent.parent()
                    break
                node = node.parent()
            if key[0] == "chip":
                self.device_list.scroll_to_pin(anchor, chip)
            else:
                self.device_list.scrollToItem(
                    anchor, QAbstractItemView.ScrollHint.PositionAtCenter)
        return anchor

    def _jump_to_wire(self, page_id, uid):
        """切到导线所在页并选中、居中该导线。"""
        from .canvas import WireItem
        if page_id is not None and page_id != self.current_page_id:
            self._switch_page(page_id)
        for w in self.scene.items():
            if isinstance(w, WireItem) and w.wire.get("uid") == uid:
                self.scene.clearSelection()
                w.setSelected(True)
                self.view.centerOn(w)
                return True
        self.statusBar().showMessage(i18n.tr("未找到对应的导线。"), 4000)
        return False

    def _find_part_entries(self):
        """查找面板用的元件条目：附带插头/点位结构，供结果树展开到子项。"""
        entries = []
        for part in self.db.list_project_parts():
            entry = dict(part)
            try:
                _p, full = self._resolve_part(part["id"])
            except Exception:
                full = {}
            entry["connectors"] = [
                {"id": c.get("id"), "plug_no": c.get("plug_no") or "",
                 "model": c.get("model") or "", "model_wire": c.get("model_wire") or "",
                 "pins": [{"id": p.get("id"),
                           "number": p.get("number") or "",
                           "name": p.get("name") or ""}
                          for p in (c.get("pins") or [])]}
                for c in ((full or {}).get("connectors") or [])
            ]
            entries.append(entry)
        return entries

    def _find_component_dialog(self, search_type="part"):
        parts = self._find_part_entries()
        placements = self._part_placements()   # 与元件列表绿色标记同一来源
        statuses = {p.get("id"): self._part_placement_status(p, placements)
                    for p in parts}
        wire_tree = WireNavTree(find_only=True)
        wire_tree.rebuild(self._wire_number_index())
        dlg = ComponentFindDialog(parts, placements, self, statuses=statuses, wire_tree=wire_tree)
        dlg.set_type(search_type)
        result = dlg.exec()
        # 关闭查找框后焦点可能为空，主动还给画布，保证 Ctrl+Z / Ctrl+Y 等窗口快捷键可用
        self.view.setFocus()
        if result != QDialog.DialogCode.Accepted:
            return
        wire = dlg.selected_wire()
        if wire:
            self._find_wire_by_designation(wire)
            return
        target = dlg.selected_target()
        if target:
            # 插头/点位子项：走与交叉引用相同的定位通路
            self._jump_to_occurrence(target.get("page_id"), target.get("uid"))
            return
        part_id = dlg.selected_part_id()
        if part_id is None:
            return
        found = self._select_part_row(part_id)
        part = self._get_part(part_id) or {}
        occs = placements.get(part_id) or []
        if occs:
            occ = occs[0]
            self._jump_to_occurrence(occ.get("page_id"), occ.get("uid"))
        else:
            part_name = part.get("name") or part_id
            QMessageBox.information(
                self, i18n.tr("查找"),
                i18n.trf("元件 “{name}” 尚未放置到图纸。", name=part_name))
        if found is not None:
            self.statusBar().showMessage(
                i18n.trf("已在元件列表中选中 “{name}”", name=part.get("name") or ""), 4000)

    def _project_bom_rows(self, *, by_cabinet=False):
        parts = self.db.list_project_parts()
        if by_cabinet:
            for part in parts:
                context, device = self.db.get_part_context(part["id"])
                if context is not None:
                    part.update(device_id=context.get("device_id"), remark=context.get("remark"),
                                pin_remarks=context.get("pin_remarks"))
                if device is not None:
                    part.update(device_name=device.get("name"), part_number=device.get("part_number"),
                                category=device.get("category"), subcategory=device.get("subcategory"),
                                library_remark=device.get("remark"))
        pages = self._all_pages_with_current()
        occs = collect_occurrences(pages, {p["id"]: p for p in parts},
                                   context_fn=self.db.get_part_context)
        devices = {}

        def connectors_for(part):
            did = part.get("device_id")
            if not did:
                return ()
            if did not in devices:
                devices[did] = (self.db.get_device_full(did) or {}).get("connectors") or ()
            selected = part.get("connector_id")
            return [c for c in devices[did] if not selected or c.get("id") == selected]

        def remark_connectors_for(part):
            if part.get("quantity") is not None:
                _part, device = self.db.get_part_context(part["id"])
                return (device or {}).get("connectors") or ()
            return connectors_for(part)

        return build_bom_rows(parts, occs, connectors_for=connectors_for,
                              remark_connectors_for=remark_connectors_for,
                              by_cabinet=by_cabinet and self.db.get_none_cabinet_id() is None)

    def action_export_bom(self, *, xlsx_only=False):
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出 BOM"),
            f"{self._project_file_stem()}_BOM.xlsx",
            "Excel (*.xlsx)" if xlsx_only else "Excel (*.xlsx);;CSV (*.csv)")
        if not path:
            return
        if xlsx_only and not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            check_export_target(path)
            with ExportProgress(self, "导出 BOM") as progress:
                progress.stage(10, "正在统计元件…")
                csv_output = path.lower().endswith(".csv")
                rows = self._project_bom_rows(by_cabinet=not csv_output)
                exporter = export_bom_csv if csv_output else export_bom_xlsx
                progress.stage(50, "正在写入 BOM…")
                progress.write(lambda: exporter(rows, path))
        except Exception as exc:
            QMessageBox.critical(self, i18n.tr("导出 BOM"), export_error_message(exc, path))
            return
        self.statusBar().showMessage(i18n.trf(
            "BOM 已导出：{path}（{n} 行）", path=path, n=len(rows)), 6000)

    def _place_part(self, part_id, connector_id=None, pin_id=None, *, show_remark=None):
        if self._archive_view is not None:
            return
        part, dev = self._resolve_part(part_id)
        if part is None:
            return
        noun = i18n.tr("端子序号" if (dev or {}).get("category") == "terminal"
                       else "插头")
        label = ""
        pins_subset = None
        if pin_id is not None:
            # 引脚级放置（控制器/柜子/端子排）：每个引脚独立实例
            part = dict(part)
            part["connector_id"] = connector_id
            pins_subset = [pin_id]
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            pin = next((p for p in (conn or {}).get("pins", [])
                        if p.get("id") == pin_id), None) if conn else None
            label = i18n.trf(
                "{noun} “{model}” 引脚 {pin}", noun=noun,
                model=(conn or {}).get('model') or connector_id,
                pin=(pin or {}).get('number') or pin_id)
        elif connector_id:
            # 插头/端子序号单独放置：复制 part 并注入 connector_id，只渲染该组点位
            part = dict(part)
            part["connector_id"] = connector_id
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            label = i18n.trf("{noun} “{model}”", noun=noun,
                             model=conn.get('model') if conn else '')
        # 进入 "place" 模式后，Esc 或在画布点击一次都能退出 / 放置
        if show_remark is not None:
            part = dict(part, _placement_remark=show_remark)
        self.scene.set_pending_device(part, dev, pins_subset=pins_subset)
        what = label or f"“{part['name']}”"
        self.statusBar().showMessage(i18n.trf(
            "放置 {what}：在画布点击放置；右键取消", what=what), 10000)

    def _delete_selected_checked(self):
        """删除所选：若选中了交叉引用说明框则删除该条引用，否则整删。"""
        notes = [it for it in self.scene.selectedItems()
                 if isinstance(it, CrossRefNoteItem)]
        remarks = [it for it in self.scene.selectedItems() if isinstance(it, DeviceRemarkItem)]
        if remarks:
            for it in remarks:
                self.scene.set_device_remark(it.owner, it.key, False)
        elif notes:
            for it in notes:
                self._delete_xref_note(it.owner_uid, it.ref_uid)
        else:
            self.scene.remove_selected()
            cleared = getattr(self.scene, "_last_cleared_wire_designations", None)
            if cleared:
                self.scene._last_cleared_wire_designations = set()
                self._cascade_clear_descendant_wires(cleared)

    def _cascade_clear_descendant_wires(self, candidate_names):
        """若主线号在整个工程中已全部清除，则级联清除所有页中以它为祖先的子线号（含多级子线）。"""
        from copy import deepcopy
        candidates = {str(n or "").strip() for n in (candidate_names or ()) if str(n or "").strip()}
        if not candidates or self.db is None:
            return
        pages = self._all_pages_with_current()
        present = set()
        for page in pages:
            for w in page.get("wires") or []:
                d = str(w.get("wire_designation") or "").strip()
                if d:
                    present.add(d)
        dead = {c for c in candidates if c not in present}
        if not dead:
            return
        expanded = set(dead)
        grown = True
        while grown:
            grown = False
            for page in pages:
                for w in page.get("wires") or []:
                    wdes = str(w.get("wire_designation") or "").strip()
                    wp = str(w.get("branch_parent") or "").strip()
                    if wp in expanded or any(wdes.startswith(p + "/") for p in expanded):
                        if wdes and wdes not in expanded:
                            expanded.add(wdes)
                            grown = True
        changed_any = False
        for page in pages:
            before = deepcopy(page.get("wires") or [])
            after = deepcopy(before)
            for w in after:
                wdes = str(w.get("wire_designation") or "").strip()
                wp = str(w.get("branch_parent") or "").strip()
                if (wdes in expanded or wp in expanded
                        or any(wdes.startswith(p + "/") for p in expanded)):
                    clear_wire_designation(w, restore_parent=False)
            if before != after:
                changed_any = True
                if page["id"] == self.current_page_id:
                    self.scene.restore_wires(after)
                else:
                    self.db.set_page_wires(page["id"], after)
        if changed_any:
            self._save_current_page()
            self._mark_wire_nav_dirty()

    def _asset_library_available(self):
        return self.db is not None and (self.current_page_id is not None or self._archive_view is None)

    def _asset_icon(self, kind):
        return self._tool_icon(kind)

    def _show_asset_library(self):
        self.left_tabs.setCurrentWidget(self.asset_page)

    def _asset_library_changed(self, asset_id=None, *, notify_harness=True):
        self.refresh_asset_list()
        if asset_id is not None:
            if self.db.get_image_asset(asset_id) is None:
                self._remove_deleted_image_items(asset_id)
            else:
                self._refresh_scene_asset_pixmaps(asset_id)
        if notify_harness and self._harness_win is not None:
            self._harness_win._refresh_shared_image_assets(asset_id)

    def _remove_deleted_image_items(self, aid):
        # 当前页已放置的图片同步移除（其他页已由数据库级联清理）
        for it in list(self.scene.items()):
            if isinstance(it, ImageItem) and it.element.get("asset_id") == aid:
                self.scene.removeItem(it)
        if self.current_page_id is not None:
            self._save_current_page()

    def _refresh_scene_asset_pixmaps(self, asset_id):
        """素材内容更新后刷新当前页同一素材的图片，并落盘。"""
        pm = self.scene._pixmap_for_asset(asset_id)
        changed = False
        for it in list(self.scene.items()):
            if isinstance(it, ImageItem) and it.element.get("asset_id") == asset_id:
                it.reload_pixmap(pm)
                changed = True
        if changed and self.current_page_id is not None:
            self._save_current_page()

    def _on_image_context(self, item, screen_pos):
        """图纸右键图片：恢复默认尺寸 / 编辑图片 / 删除。"""
        menu = QMenu(self)
        act_reset = menu.addAction("恢复默认尺寸")
        act_edit = menu.addAction("编辑图片…")
        act_del = menu.addAction("删除")
        chosen = menu.exec(screen_pos)
        if chosen is act_reset:
            item.reset_default_size()
            if self.current_page_id is not None:
                self._save_current_page()
        elif chosen is act_edit:
            self._open_asset_editor(item.element.get("asset_id"))
        elif chosen is act_del:
            self.scene.removeItem(item)
            if self.current_page_id is not None:
                self._save_current_page()

    def _on_dropped_image(self, payload, scene_pos):
        """从图片素材库拖入图纸：在场景位置生成可缩放图片。"""
        if self.current_page_id is None or self._archive_view is not None:
            return
        try:
            asset_id = int(payload)
        except (TypeError, ValueError):
            return
        before = self.scene.page_state()
        item = self.scene.create_image_item(asset_id, scene_pos)
        if item is None:
            self.statusBar().showMessage(i18n.tr("图片素材不存在或已损坏"), 4000)
            return
        self.scene.push_page_undo(before, "放置图片")
        self._save_current_page()
        self.statusBar().showMessage(i18n.tr("已放置图片素材（右下角手柄调大小）"), 4000)

    def _on_dropped_part(self, payload, scene_pos):
        """从元件列表拖入画布：在场景位置直接放置。
        payload: "part:{id}" 整个零部件；"conn:{part_id}:{connector_id}" 仅某个插头；
        "pin:{part_id}:{connector_id}:{pin_id}" 单个引脚（控制器/柜子/端子排）。
        若引脚较多（≥ 8）且为整个零部件，弹对话框让用户选本页显示的引脚。"""
        if self.current_page_id is None or self._archive_view is not None:
            return
        if str(payload).startswith("part:"):
            # 零部件本身不允许拖入图纸：只能拖插头或端子点位
            self.statusBar().showMessage(
                "零部件本身不能拖入图纸，请拖动它的插头或端子点位", 4000)
            return
        part_id, connector_id, pin_id = self._parse_part_payload(payload)
        if part_id is None:
            return
        part, dev = self._resolve_part(part_id)
        if part is None:
            return
        if pin_id is not None:
            # 引脚级拖放：每个引脚独立实例，各自渲染/连线
            part = dict(part)
            part["connector_id"] = connector_id
            if self.scene.place_device(part, dev, scene_pos,
                                       pins_subset=[pin_id], from_list=True) is None:
                return
            self._save_current_page()
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            pin = next((p for p in (conn or {}).get("pins", [])
                        if p.get("id") == pin_id), None) if conn else None
            self.statusBar().showMessage(i18n.trf(
                "已放置引脚 {pin}",
                pin=(pin or {}).get('number') or pin_id), 4000)
            return
        if connector_id:
            part = dict(part)
            part["connector_id"] = connector_id
            if self.scene.place_device(part, dev, scene_pos, from_list=True) is None:
                return
            self._save_current_page()
            conn = next((c for c in (dev or {}).get("connectors", [])
                         if c.get("id") == connector_id), None)
            self.statusBar().showMessage(i18n.trf(
                "已放置插头 “{plug}”",
                plug=(conn or {}).get('model') or connector_id), 4000)
            return
        pins_subset = None
        from .canvas import DeviceItem
        pin_cnt = len([pid for pid, _ in
                       DeviceItem(part, dev, {"uid": "x", "x": 0, "y": 0, "tag": "X"},
                                  scene_ref=self.scene).pin_subset_options()])
        if pin_cnt >= 8:
            dlg = PinSubsetDialog(part, dev, self.scene, self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            pins_subset = dlg.result_pins()
        if self.scene.place_device(part, dev, scene_pos, pins_subset, from_list=True) is None:
            return
        self._save_current_page()
        self.statusBar().showMessage(i18n.trf(
            "已放置 “{name}”（{mounting}）",
            name=part['name'], mounting=part.get('mounting')), 4000)

    @staticmethod
    def _parse_part_payload(payload):
        """解析元件列表拖拽 payload → (part_id, connector_id|None, pin_id|None)。"""
        try:
            if isinstance(payload, int):
                return payload, None, None
            text = str(payload)
            if text.startswith("pin:"):
                _, pid, cid, pinid = text.split(":", 3)
                return int(pid), int(cid), int(pinid)
            if text.startswith("conn:"):
                _, pid, cid = text.split(":", 2)
                return int(pid), int(cid), None
            if text.startswith("part:"):
                return int(text.split(":", 1)[1]), None, None
            return int(text), None, None   # 兼容旧的纯数字格式
        except (ValueError, TypeError):
            return None, None, None

    def _device_list_menu(self, pos):
        """元件列表右键：弹出对应节点的操作菜单。"""
        if self._archive_view is not None:
            return
        item = self.device_list.itemAt(pos)
        menu = self._build_device_list_menu(item)
        add_expand_collapse_actions(menu, self.device_list)
        menu.exec(self.device_list.viewport().mapToGlobal(pos))

    def _build_device_list_menu(self, item):
        """按节点类型构建右键菜单（柜子/柜内柜外分组/文件夹/零部件/插头/引脚）。"""
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        kind = data.get("type") if data else None
        none_id = self.db.get_none_cabinet_id()
        menu = QMenu(self)
        menu.addAction(i18n.tr("打开设备库管理…"), self.action_library)
        menu.addAction(i18n.tr("类型管理…"),
                       lambda: self.action_category_manager((data or {}).get("category")))
        menu.addSeparator()

        def add_folder_action(label, cab_id, mounting, parent_id=None):
            menu.addSeparator()
            menu.addAction(i18n.tr(label),
                           lambda: self._new_part_folder(cab_id, mounting, parent_id))

        if kind == "cabinet":
            cab_id = data["id"]
            if none_id is not None and cab_id == none_id:
                # 无柜子项目不区分柜内/柜外，也不允许再新建柜子
                menu.addAction(i18n.tr("新建元件…"), lambda: self._new_part(cab_id, "cabinet"))
                menu.addAction(i18n.tr("新建端子排"),
                               lambda: self._new_terminal_part(cab_id, "cabinet"))
                add_folder_action("新建文件夹…", cab_id, "cabinet")
                menu.addSeparator()
                menu.addAction("删除无柜子项目", lambda: self._delete_cabinet(cab_id))
            else:
                menu.addAction(i18n.tr("新建柜子…"), self._new_cabinet)
                menu.addSeparator()
                _add_cabinet_edit_actions(menu, self.db, cab_id, self._edit_cabinet,
                                          self._edit_device_in_library)
                menu.addSeparator()
                menu.addAction("删除柜子", lambda: self._delete_cabinet(cab_id))
        elif kind == "folder":
            cab_id = data["cabinet_id"]
            mounting = data.get("mounting") or "cabinet"
            menu.addAction(i18n.trf("新建{mount}元件…",
                                    mount=i18n.tr(MOUNT_NAMES.get(mounting, ''))),
                           lambda: self._new_part(cab_id, mounting,
                                                  default_folder_id=data["id"]))
            menu.addAction(i18n.tr("新建端子排"),
                           lambda: self._new_terminal_part(cab_id, mounting, data["id"]))
            add_folder_action("新建子文件夹…", cab_id, mounting, data["id"])
            menu.addSeparator()
            menu.addAction("重命名文件夹…", lambda: self._rename_part_folder(data["id"]))
            menu.addAction("删除文件夹", lambda: self._delete_part_folder(data["id"]))
        elif kind == "mount":
            mounting = data.get("mounting", "cabinet")
            cab_id = data.get("cabinet_id")
            mount = i18n.tr(MOUNT_NAMES.get(mounting, ''))
            menu.addAction(i18n.trf("新建{mount}元件…", mount=mount),
                           lambda: self._new_part(cab_id, mounting))
            menu.addAction(i18n.tr("新建端子排"),
                           lambda: self._new_terminal_part(cab_id, mounting))
            if cab_id is not None:
                add_folder_action("新建柜外文件夹…" if mounting == "field" else "新建柜内文件夹…",
                                  cab_id, mounting)
        elif kind == "part":
            menu.addAction(i18n.tr("修改元件…"), lambda: self._edit_part(data["id"]))
            part_row = self.db.get_project_part(data["id"])
            device_id = (part_row or {}).get("device_id")
            edit_device = menu.addAction(
                i18n.tr("修改零部件…"), lambda: self._edit_device_in_library(device_id))
            edit_device.setEnabled(bool(device_id and self.db.get_device_full(device_id)))
            if part_row is not None and part_row.get("quantity") is not None:
                change_count = menu.addAction(i18n.tr("修改端子数量…"),
                                              lambda: self._change_terminal_count(data["id"]))
                menu.insertAction(edit_device, change_count)
            move_menu = menu.addMenu(i18n.tr("移动到"))
            if part_row is not None:
                folders = self.db.list_part_folders(part_row.get("cabinet_id"))
                cur_fid = part_row.get("part_folder_id")
                cur_mount = part_row.get("mounting") or "cabinet"
                groups = MOUNT_NAMES.items() if none_id is None else [(None, "")]
                for index, (mounting, title) in enumerate(groups):
                    if index:
                        move_menu.addSeparator()
                    mount = i18n.tr(title) if title else ""
                    label = (i18n.trf("{mount}（未分类）", mount=mount)
                             if mount else i18n.tr("未分类"))
                    act = move_menu.addAction(
                        label, lambda _mount=mounting: self._move_part_to_folder(
                            data["id"], None, mounting=_mount))
                    act.setCheckable(True)
                    act.setChecked(cur_fid is None and (mounting is None or cur_mount == mounting))
                    for folder in folders:
                        if mounting is not None and (folder.get("mounting") or "cabinet") != mounting:
                            continue
                        label = folder["path"] + (i18n.trf("（{mount}）", mount=mount) if mount else "")
                        act = move_menu.addAction(
                            label, lambda _fid=folder["id"]: self._move_part_to_folder(data["id"], _fid))
                        act.setCheckable(True)
                        act.setChecked(folder["id"] == cur_fid)
            else:
                move_menu.setEnabled(False)
            siblings = self.db.project_part_siblings(data["id"])
            index = siblings.index(data["id"]) if data["id"] in siblings else -1
            for label, step in (("上移", -1), ("下移", 1)):
                action = menu.addAction(i18n.tr(label),
                                        lambda _step=step: self._move_part_order(data["id"], _step))
                action.setEnabled(index >= 0 and 0 <= index + step < len(siblings))
            menu.addSeparator()
            menu.addAction(i18n.tr("删除元件"), lambda: self._delete_part(data["id"]))
        elif kind == "connector":
            pid = data["part_id"]
            cid = data["connector_id"]
            placed_keys = self._placed_keys_all()
            if data.get("group_only"):
                owner = _component_action_row(item)
                if owner is not item:
                    menu.deleteLater()
                    menu = self._build_device_list_menu(owner)
                # 引脚级设备的插头行：整插头/整件已放置→转到插头；
                # 仅个别点位放置→转到该插头下第一个已放置的点位
                if (pid, cid, None) in placed_keys:
                    menu.addAction("转到位置", lambda: self._locate_part(pid, cid))
                else:
                    pin = next((p for (p0, c0, p) in placed_keys
                                if p0 == pid and c0 == cid and p is not None), None)
                    if pin is not None:
                        menu.addAction("转到位置",
                                       lambda checked=False, _p=pin: self._locate_part(pid, cid, _p))
            else:
                # 只有已放置（绿色）的插头才提供跳转；未放置不显示该入口
                placed = data.get("placed")
                if placed is None:
                    placed = (pid, cid, None) in placed_keys
                if placed:
                    menu.addAction("转到位置", lambda: self._locate_part(pid, cid))
                self._add_remark_actions(menu, pid, cid, None, placed)
        elif kind == "pin":
            # 引脚节点（控制器/柜子/端子排）：仅已放置（绿色）的点位可跳转
            pid = data["part_id"]
            cid = data["connector_id"]
            pinid = data["pin_id"]
            placed = (pid, cid, pinid) in self._placed_keys_all()
            if placed:
                menu.addAction("转到位置", lambda: self._locate_part(pid, cid, pinid))
            self._add_remark_actions(menu, pid, cid, pinid, placed)
        elif item is None:
            # 列表空白处提供两种项目创建入口。
            has_cabinet = self.db.has_regular_cabinet()
            if none_id is not None:
                menu.addAction(i18n.tr("新建元件…"), lambda: self._new_part(none_id, "cabinet"))
                menu.addAction(i18n.tr("新建端子排"),
                               lambda: self._new_terminal_part(none_id, "cabinet"))
                menu.addSeparator()
            elif has_cabinet:
                menu.addAction(i18n.tr("新建柜内元件…"), lambda: self._new_part(None, "cabinet"))
                menu.addAction(i18n.tr("新建柜外元件…"), lambda: self._new_part(None, "field"))
                menu.addAction(i18n.tr("新建端子排"),
                               lambda: self._new_terminal_part(None, "cabinet"))
                menu.addSeparator()
            create_cabinet = menu.addAction(i18n.tr("新建柜子…"), self._new_cabinet)
            create_cabinet.setEnabled(none_id is None)
            create_none = menu.addAction("新建无柜子项目…", self._new_none_cabinet)
            create_none.setEnabled(none_id is None and not has_cabinet)
        return menu

    def _delete_device_tree_selection(self):
        """元件列表内按 Delete：删除选中的零部件或文件夹（与右键菜单等效）。"""
        if self._archive_view is not None:
            return
        it = self.device_list.currentItem()
        if it is None:
            return
        d = it.data(0, Qt.ItemDataRole.UserRole)
        if not d:
            return
        if d.get("type") == "part":
            self._delete_part(d["id"])
        elif d.get("type") == "folder" and d.get("id") is not None:
            self._delete_part_folder(d["id"])

    def _recent_files(self):
        files = QSettings().value("recent_files", [])
        if isinstance(files, str):
            return [files] if files else []
        return list(files) if files else []

    def _add_recent(self, path):
        files = [p for p in self._recent_files() if p != path]
        files.insert(0, path)
        QSettings().setValue("recent_files", files[:8])
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self):
        self.m_recent.clear()
        files = self._recent_files()
        self.m_recent.setEnabled(bool(files))
        for p in files:
            self.m_recent.addAction(p, lambda pp=p: self._open_recent(pp))
        if files:
            self.m_recent.addSeparator()
            self.m_recent.addAction("清除列表", self._clear_recent)

    def _clear_recent(self):
        QSettings().setValue("recent_files", [])
        self._rebuild_recent_menu()
        if hasattr(self, "welcome_list"):
            self._welcome_reload()

    def open_project_path(self, path):
        """通过命令行参数、双击 `.ocdb` 文件或拖放到窗口/图标打开指定工程。"""
        if not path:
            return
        self._open_recent(os.path.abspath(str(path)))

    def _dropped_ocdb_path(self, event):
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return None
        for url in mime.urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                if local.lower().endswith(".ocdb") and os.path.isfile(local):
                    return local
        return None

    def dragEnterEvent(self, event):
        if self._dropped_ocdb_path(event):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        path = self._dropped_ocdb_path(event)
        if path:
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda p=path: self.open_project_path(p))
            return
        super().dropEvent(event)

    def _open_recent(self, path):
        if not os.path.exists(path):
            QMessageBox.warning(self, "文件不存在",
                                i18n.trf("找不到文件：\n{path}", path=path))
            QSettings().setValue("recent_files",
                                 [p for p in self._recent_files() if p != path])
            self._rebuild_recent_menu()
            return
        if not self._confirm_discard():
            return
        try:
            self.db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "打开失败", str(e))
            return
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    # ---------- 动作 ----------
    def action_new(self):
        """新建工程：先选择存储位置，工程从创建起就落在该文件上。"""
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getSaveFileName(self, "新建工程（选择存储位置）", "", FILE_FILTER)
        if not path:
            return
        if not path.lower().endswith(".ocdb"):
            path += ".ocdb"
        try:
            self.db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "新建失败", str(e))
            return
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    def action_open_reference(self):
        from .reference_file import REFERENCE_FILTER, ReferenceFileDialog

        path, _filter = QFileDialog.getOpenFileName(self, i18n.tr("打开参考文件…"),
                                                    project_import_location(self.db), i18n.tr(REFERENCE_FILTER))
        if path:
            if path.lower().endswith(".ocdb"):
                from .project_reference import ProjectReferenceWindow
                try:
                    dialog = ProjectReferenceWindow(path, self)
                except Exception as exc:
                    QMessageBox.warning(self, "打开参考文件失败", str(exc))
                    return
            else:
                dialog = ReferenceFileDialog(path, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.show()

    def action_open(self):
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "打开工程", "", FILE_FILTER)
        if not path:
            return
        try:
            self.db = Database(path)
        except Exception as e:
            QMessageBox.critical(self, "打开失败", str(e))
            return
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._after_db_change()
        self._enter_project()

    def action_close_project(self):
        """关闭当前工程，返回起始页（新建 / 打开历史工程文件）。"""
        if not self._confirm_discard():
            return
        self._finish_project_timer()
        self.current_page_id = None
        self.scene.page_id = None
        self.db = Database()          # 空的内存工程
        QSettings().setValue("last_file", "")
        self._after_db_change()

    def action_save_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "另存工程", "", FILE_FILTER)
        if not path:
            return False
        if not path.lower().endswith(".ocdb"):
            path += ".ocdb"
        self._save_current_page()
        try:
            self.db.save_as(path)
            self.recovery.track()
        except Exception as e:
            QMessageBox.critical(self, "保存失败", str(e))
            return False
        QSettings().setValue("last_file", path)
        self._add_recent(path)
        self._update_title()
        self.statusBar().showMessage(i18n.trf("已保存到 {path}", path=path), 4000)
        return True

    def action_save(self):
        if self.db.path is None:
            self.action_save_as()
        else:
            self._save_current_page()
            self.db.snapshot_project_devices()
            persist_project_text_styles(self.db)
            self.statusBar().showMessage(i18n.trf("已保存到 {path}", path=self.db.path), 3000)

    def action_new_part(self):
        """新建零部件（设备库）：填写信息并点击“添加至设备库”后才入库，
        与右键设备库新增设备完全一致。"""
        dlg = NewDeviceDialog(self.db, self)
        dlg.types_changed.connect(self._on_library_changed)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
            return
        self._on_library_changed()
        scope = i18n.tr("通用" if self.db.device_scope(dlg.created_device_id) == "global"
                        else "项目")
        self.statusBar().showMessage(
            i18n.trf("已添加零部件到{scope}设备库", scope=scope), 4000)
        self._edit_device_in_library(dlg.created_device_id)

    def _edit_device_in_library(self, device_id, *, parent=None):
        """Open the source definition of a called device."""
        target = self.db.device_definition_edit_target(device_id)
        dlg = DeviceLibraryDialog(self.db, parent or self, device_id=target)
        dlg.library_changed.connect(self._on_library_changed)
        dlg.called_devices_synced.connect(self._refresh_called_device_views)
        dlg.connector_image_changed.connect(self._refresh_harness_connector_images)
        dlg.save_requested.connect(self.action_save_as)
        if parent is None:
            dlg.show()
        else:
            dlg.exec()

    def action_cabinets(self):
        page_id = self.current_page_id
        dlg = CabinetManagerDialog(self.db, self)
        dlg.library_changed.connect(self._on_library_changed)
        dlg.exec()
        self._sync_divider_button()
        self.part_cache.clear()
        self.page_tree.reload(page_id)
        self.refresh_device_list()
        if page_id is not None and self.db.get_page(page_id):
            self._switch_page(page_id)
        else:
            pid = self.page_tree.first_page_id()
            if pid:
                self._switch_page(pid)
            else:
                self.current_page_id = None
                self.scene.load_elements([], self._resolve_part, [])
                self._reload_dividers()

    def _project_mode(self):
        """当前工程模式：'cabinet' 有柜子 / 'none' 无柜子（存 QSettings，不写工程文件）。"""
        return load_project_mode(self.db)

    def _sync_divider_button(self):
        """柜内外分界线按钮：仅「有柜子模式」可用。"""
        btn = getattr(self, "btn_divider", None)
        if btn is None:
            return
        ok = self._project_mode() == "cabinet"
        btn.setEnabled(ok)
        btn.setToolTip("添加柜内/柜外分界线" if ok
                       else "无柜子模式不区分柜内/柜外，无需添加分界线")

    def action_add_divider(self):
        if self._project_mode() == "none":
            QMessageBox.information(
                self, "添加分界线",
                "当前为无柜子模式，不区分柜内/柜外，无需添加分界线。")
            return
        if self.current_page_id is None:
            QMessageBox.information(self, "添加分界线", "请先选择一张图纸。")
            return
        if not self.db.list_cabinets():
            QMessageBox.information(self, "添加分界线",
                                    "柜内/柜外分界线用于区分所属柜子，"
                                    "请先新建柜子后再添加分界线。")
            return
        dlg = DividerDialog(self.db, parent=self, default_color=self.scene.divider_color)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.db.add_page_divider(self.current_page_id, **dlg.result_fields())
        self._reload_dividers()

    def _edit_divider(self, divider_id):
        if self.scene.read_only or self.current_page_id is None:
            return
        for d in self.db.list_page_dividers(self.current_page_id):
            if d["id"] != divider_id:
                continue
            dlg = DividerDialog(self.db, divider=d, parent=self,
                                default_color=self.scene.divider_color)
            result = dlg.exec()
            if result == DividerDialog.DELETE:
                self._delete_divider(divider_id)
            elif result == QDialog.DialogCode.Accepted:
                self.db.update_page_divider(divider_id, **dlg.result_fields())
                self._reload_dividers()
            return

    def _delete_divider(self, divider_id):
        self.db.delete_page_divider(divider_id)
        self._reload_dividers()

    def _canvas_menu(self, scene_pos):
        """主操作页面右键只用于“移动”：不弹菜单，按住右键拖动即可平移图纸。"""
        return

    def _cross_wire_property_source(self, wire_item):
        """查找实际跨页连通的线号，避免把仅有父子编号关系的线当作属性来源。"""
        uid = wire_item.wire.get("uid")
        if not uid:
            return None
        rows = self._wire_component(uid, self.current_page_id, include_number_family=False)
        if not any(row["page_id"] != self.current_page_id and row["cross_names"] for row in rows):
            return None
        numbered = {}
        for row in rows:
            wire = row["wire"]
            designation = str(wire.get("wire_designation") or "").strip()
            if designation and not wire.get("aux_base"):
                numbered.setdefault(designation, []).append(wire)
        branches = [name for name, wires in numbered.items()
                    if any(wire.get("branch_parent") for wire in wires)
                    and uid in self._branch_find_continuations(rows, name).get(self.current_page_id, {})]
        if len(branches) == 1:
            sources = numbered[branches[0]]
        elif not branches and len(numbered) == 1:
            sources = next(iter(numbered.values()))
            if any(wire.get("branch_parent") for wire in sources):
                return None
        else:
            return None
        return max(sources, key=lambda wire: (bool(wire.get("annot_marks")),
                                              wire.get("annot_width") is not None))

    def _edit_wire_props(self, wire_item):
        """子线属性只作用于当前区段，主线属性同步到同束的非分支段。"""
        old_des = str(wire_item.wire.get("wire_designation") or "").strip()
        old_width = wire_item.wire.get("annot_width")
        source = self._cross_wire_property_source(wire_item) if not old_des else None
        template = wire_item.wire
        if source is not None:
            template = dict(template)
            for key in ("wire_designation", "annot_width", "annot_color", "bundle_color",
                        "bundle_color_hex"):
                if key in source:
                    template[key] = source[key]
                else:
                    template.pop(key, None)
            old_des = str(source["wire_designation"]).strip()
        dlg = WirePropertiesDialog(template, self)
        original_diameter = dlg.cb_diameter.currentText().strip()
        original_color = dlg.cb_bundle.currentText().strip()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_des = dlg.designation_text()
        if source is not None and not new_des:
            QMessageBox.warning(self, dlg.windowTitle(), i18n.tr("线号不能为空。"))
            return
        if new_des and new_des != old_des:
            # 线号不允许重复：排除本线束自身的导线
            uids = {w.wire.get("uid") for w in (wire_item._connected_wires() or [])
                    if w.wire.get("uid")}
            if wire_item.wire.get("uid"):
                uids.add(wire_item.wire.get("uid"))
            pages = self._designation_conflicts(new_des, uids)
            if pages:
                QMessageBox.warning(
                    self, "线号重复",
                    i18n.trf("线号 {des} 已被占用（页面：{pages}），请更换线号。",
                             des=new_des, pages=', '.join(pages)))
                return
        if source is not None:
            updated = dlg.apply_to(dict(template))
            local_style = {key: updated[key] for key in ("color", "line_width", "line_type", "line_spacing")
                           if updated[key] != template.get(key)}
            self._update_wire_designation(old_des, new_des,
                                          width_changed=dlg.cb_diameter.currentText().strip() != original_diameter,
                                          width=updated.get("annot_width"),
                                          color_changed=updated["bundle_color"] != original_color,
                                          color=updated["bundle_color"], local_wire=wire_item.wire,
                                          local_style=local_style)
            return
        before = self.scene.page_state()
        dlg.apply_to(wire_item.wire)
        # 线材颜色同时作为标注颜色名称，线标第二行随导线参数变化
        mat = str(wire_item.wire.get("bundle_color") or "").strip()
        if mat:
            wire_item.wire["annot_color"] = mat
        if wire_item.wire.get("branch_parent"):
            bundle = [wire_item]
        else:
            bundle = [w for w in (wire_item._connected_wires() or [wire_item])
                      if not w.wire.get("aux_base") and not w.wire.get("branch_parent")]
            if wire_item not in bundle:
                bundle.append(wire_item)
        keys = ("color", "line_width", "line_type", "line_spacing", "wire_designation",
                "annot_width", "annot_color", "bundle_color", "bundle_color_hex")
        src = wire_item.wire
        for w in bundle:
            for k in keys:
                if k in src:
                    w.wire[k] = src[k]
                else:
                    w.wire.pop(k, None)
            w.refresh()
        if new_des and src.get("annot_width") != old_width:
            self._commit_wire_annotation(before["wires"], label="修改导线属性",
                                         selected=before["selected"], sync_labels=False,
                                         preferred_widths={new_des: src.get("annot_width")})
            return
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, "修改导线属性")
        self._save_current_page()
        self._mark_wire_nav_dirty()

    def _annotate_wire_bundle(self, wire_item, scene_pos=None):
        """手动线号标注：首次设置线号；已有线号时直接在点击处生成线标。

        - 线标位置 = 鼠标点击点在导线上的投影；
        - 已记录线号后，用线标工具再点只会新增线标，不再弹框改线号；
        - 双击导线 / 线标（scene_pos=None）才进入线号修改对话框。
        """
        if wire_item is None or self._archive_view is not None:
            return
        if scene_pos is None:
            # 双击线标：只读查看“标注内容”，不显示导线属性（线号/线径/颜色等参数）。
            # 旧工程可能存在“有标注位置、没有文字”的空壳线标：先从同束导线取唯一线号
            # 补全再展示，避免打开后是一片空白。
            lines = [str(t) for t in wire_item._annotation_lines()
                     if str(t or "").strip()]
            if not lines:
                des, src = "", None
                for w in [wire_item] + list(wire_item._connected_wires() or []):
                    d = str(w.wire.get("wire_designation") or "").strip()
                    if d:
                        des, src = d, w
                        break
                if des:
                    wire_item.wire["wire_designation"] = des
                    if src is not None and src is not wire_item:
                        if (not str(wire_item.wire.get("annot_color") or "").strip()
                                and src.wire.get("annot_color")):
                            wire_item.wire["annot_color"] = src.wire["annot_color"]
                        if (wire_item.wire.get("annot_width") in (None, "")
                                and src.wire.get("annot_width") not in (None, "")):
                            wire_item.wire["annot_width"] = src.wire["annot_width"]
                    wire_item.refresh()
                    self.scene.mark_dirty()
                    self._save_current_page()
                    lines = [str(t) for t in wire_item._annotation_lines()
                             if str(t or "").strip()]
            dlg = QDialog(self)
            dlg.setWindowTitle("线号标注（只读）")
            dlg.setMinimumWidth(220)
            v = QVBoxLayout(dlg)
            if not lines:
                v.addWidget(QLabel(i18n.tr("该处线标为空：所属导线没有线号。")))
            for text in lines:
                lab = QLabel(str(text))
                lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                v.addWidget(lab)
            btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            btns.rejected.connect(dlg.reject)
            v.addWidget(btns)
            dlg.exec()
            return
        import copy as _copy
        from .canvas import GRID
        bundle = [w for w in (wire_item._connected_wires() or [wire_item])
                  if not w.wire.get("aux_base")]
        if not bundle:
            return
        existing = ""
        existing_src = None
        for w in bundle:
            des = str(w.wire.get("wire_designation") or "").strip()
            if des:
                existing = des
                existing_src = w
                break

        def _click_mark():
            point = wire_item.nearest_on_path(scene_pos) if scene_pos is not None else None
            return [point.x(), point.y()] if point is not None else None

        before = _copy.deepcopy(self.scene.serialize_wires())
        preferred_widths = {}
        template = dict(wire_item.wire)
        if existing:
            template["wire_designation"] = existing
        else:
            template["annot_width"] = ANNOT_DEFAULT_WIDTH
        if existing and scene_pos is not None:
            # 已记录线号：不再弹框，直接在该处生成线标。
            # 线号可能只存在于同束的另一段（拆分 / 跨接）：必须先把点击段补齐，
            # 否则会生成“有标注位置、没有文字”的空壳线标。
            changed_text = False
            if str(wire_item.wire.get("wire_designation") or "").strip() != existing:
                wire_item.wire["wire_designation"] = existing
                changed_text = True
            if existing_src is not None and existing_src is not wire_item:
                src = existing_src.wire
                if src.get("annot_prefix") and existing.startswith(src["annot_prefix"]):
                    wire_item.wire["annot_prefix"] = src["annot_prefix"]
                if (not str(wire_item.wire.get("annot_color") or "").strip()
                        and str(src.get("annot_color") or "").strip()):
                    wire_item.wire["annot_color"] = src["annot_color"]
                    changed_text = True
                if (wire_item.wire.get("annot_width") in (None, "")
                        and src.get("annot_width") not in (None, "")):
                    wire_item.wire["annot_width"] = src["annot_width"]
                    changed_text = True
            mark = _click_mark()
            if mark is None:
                return
            lst = wire_item.wire.get("annot_marks")
            if not isinstance(lst, list):
                lst = []
                wire_item.wire["annot_marks"] = lst
            dup = False
            for m in lst:
                try:
                    if abs(float(m[0]) - mark[0]) < 0.5 and abs(float(m[1]) - mark[1]) < 0.5:
                        dup = True
                        break
                except (TypeError, ValueError, IndexError):
                    continue
            if not dup:
                lst.append(mark)
                msg = i18n.tr("已在该处生成线标")
            elif changed_text:
                msg = i18n.trf("该处已有线标，已补全线号 {des}", des=existing)
            else:
                msg = i18n.trf("该处已存在线标（{des}）", des=existing)
            wire_item.refresh()
        else:
            m = re.match(r"^(.+?)(\d+)$", existing) if existing else None
            prefix_hint = m.group(1) if m else "W"
            dlg = WirePropertiesDialog(
                template, self, annotate=True,
                lock_designation=bool(existing),
                known_prefixes=self._wire_prefixes(),
                default_number=self._next_designation_number(prefix_hint))
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            if dlg.delete_requested:
                # 清除被点击这一处的线标；若该主线号在工程中已无残留，级联清除所有下级子线号
                old_des = str(wire_item.wire.get("wire_designation") or "").strip()
                clear_wire_designation(wire_item.wire, restore_parent=False)
                wire_item.refresh()
                if old_des:
                    self._cascade_clear_descendant_wires({old_des})
                msg = "已删除该处线标"
            else:
                des = dlg.designation_text()
                uids = {w.wire.get("uid") for w in bundle if w.wire.get("uid")}
                pages = (self._designation_conflicts(des, uids)
                         if des and not dlg.annotation_prefix() else [])
                if pages:
                    # 线号不允许重复：不写回、不保存、不记撤销，用户可重新标注
                    QMessageBox.warning(
                        self, "线号重复",
                        i18n.trf("线号 {des} 已被占用（页面：{pages}），请更换线号。",
                                 des=des, pages=', '.join(pages)))
                    return
                dlg.apply_to(template)
                des = str(template.get("wire_designation") or "")
                color = str(template.get("annot_color") or "").strip()
                width = template.get("annot_width")
                if des:
                    preferred_widths[des.strip()] = width
                # 被点击导线写入线号/颜色/线径；留空的项不写（线标不显示该行）
                wire_item.wire["wire_designation"] = des
                prefix = template.get("annot_prefix")
                if prefix:
                    wire_item.wire["annot_prefix"] = prefix
                else:
                    wire_item.wire.pop("annot_prefix", None)
                if color:
                    wire_item.wire["annot_color"] = color
                else:
                    wire_item.wire.pop("annot_color", None)
                if width is None:
                    wire_item.wire.pop("annot_width", None)
                else:
                    wire_item.wire["annot_width"] = width
                if not existing:
                    # 首次标注时，整束共用此次选定的线号、颜色和线径。
                    for w in bundle:
                        w.wire["wire_designation"] = des
                        if prefix:
                            w.wire["annot_prefix"] = prefix
                        if color:
                            w.wire["annot_color"] = color
                        else:
                            w.wire.pop("annot_color", None)
                        if width is None:
                            w.wire.pop("annot_width", None)
                        else:
                            w.wire["annot_width"] = width
                if scene_pos is not None or not existing:
                    # 手动标注：线标只出现在鼠标点击处；同束其它线不再自动画中点线标
                    mark = _click_mark()
                    wire_item.wire["annot_marks"] = [mark] if mark else []
                    if not existing:
                        for w in bundle:
                            if w is not wire_item:
                                w.wire["annot_marks"] = []
                for w in bundle:
                    w.refresh()
                msg = i18n.tr("已标注该处线标") if existing else \
                    i18n.trf("已标注线束（{n} 根导线）", n=len(bundle))
        self._commit_wire_annotation(before, preferred_widths=preferred_widths)
        self._mark_wire_nav_dirty()
        self.statusBar().showMessage(msg, 3000)

    def _next_branch_designation(self, parent, used_designations=None):
        used = {str(name).casefold() for name in
                (self._wire_number_index() if used_designations is None else used_designations)}
        return next((f"{parent}/{number}" for number in range(1, MAX_BRANCH_SEQUENCE + 1)
                     if f"{parent}/{number}".casefold() not in used), None)

    def _numbered_branch_scope(self, wire_item, scene_pos, *, junction_choices=None, through_repairs=None):
        scope = self.scene.device_branch_scope(wire_item, scene_pos, junction_choices=junction_choices,
                                               through_repairs=through_repairs)
        if scope is None and not (junction_choices and all(result for _, result in junction_choices)):
            component = self._wire_component(wire_item.wire.get("uid"), self.current_page_id,
                                             include_number_family=False)
            records = [row["wire"] for row in component if not row["wire"].get("aux_base")]
            ancestry = {w["wire_designation"]: w["branch_parent"] for w in records
                        if w.get("wire_designation") and w.get("branch_parent")}
            names = {w["wire_designation"] for w in records if w.get("wire_designation")
                     and not w.get("branch_parent")}
            names.update(parent for parent in ancestry.values() if parent not in ancestry)
            if len(names) == 1 and (junction_choices or any(
                    row["page_id"] != self.current_page_id for row in component)):
                if junction_choices is not None:
                    junction_choices.clear()
                scope = self.scene.device_branch_scope(wire_item, scene_pos,
                                                       network_parent=next(iter(names)),
                                                       through_repairs=through_repairs,
                                                       junction_choices=junction_choices)
        return scope

    def _choose_branch_junction(self, choices):
        dlg = QDialog(self)
        dlg.setWindowTitle(i18n.tr("选择主线分支点"))
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel(i18n.tr("选择主线分支点，沿所选导线向另一侧标注子线号。")))
        points = QListWidget()
        # 连接点选项行距加大，避免两个选项挤在一起误点
        points.setSpacing(4)
        points.setMinimumWidth(360)
        layout.addWidget(points)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        points.itemActivated.connect(lambda: buttons.button(QDialogButtonBox.StandardButton.Ok).click())
        pen = QPen(QColor("#ff8c27"), 2)
        ring = self.scene.addEllipse(QRectF(-9, -9, 18, 18), pen)
        ring.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        ring.setZValue(1000)
        for index, (point, scope) in enumerate(choices, 1):
            label = scope[0] if scope else i18n.tr("无可用主线号")
            points.addItem(i18n.trf("连接点 {n}  ({x}, {y})  ·  {name}",
                                   n=index, x=f"{point.x():g}", y=f"{point.y():g}", name=label))
            row_height = points.fontMetrics().height() + 18
            points.item(points.count() - 1).setSizeHint(QSize(0, row_height))
        points.setMinimumHeight(min(8, len(choices)) * (points.fontMetrics().height() + 26) + 8)

        def locate(index):
            if index < 0:
                return
            point, scope = choices[index]
            self.scene.set_junction_pick(point)
            ring.setPos(point)
            self.view.centerOn(point)
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(scope is not None)

        points.currentRowChanged.connect(locate)
        points.setCurrentRow(0)
        dlg.adjustSize()
        dlg.move(self.mapToGlobal(QPoint(max(0, self.width() - dlg.width() - 24), 78)))
        try:
            return choices[points.currentRow()][1] if dlg.exec() == QDialog.DialogCode.Accepted else None
        finally:
            self.scene.removeItem(ring)
            self.scene.clear_junction_pick()

    def _branch_annotate_wire(self, wire_item, scene_pos=None):
        if wire_item is None or self._archive_view is not None:
            return
        from copy import deepcopy

        choices = []
        through_repairs = []
        scope = self._numbered_branch_scope(wire_item, scene_pos, junction_choices=choices,
                                            through_repairs=through_repairs)
        if choices and any(result for _, result in choices):
            scope = self._choose_branch_junction(choices)
            if scope is None:
                return
        if scope is None:
            QMessageBox.information(self, i18n.tr("线号分支标注"),
                                    i18n.tr("请选一段通过连接点接入已有线号的导线。"))
            return
        parent, segments, child_end = scope
        existing = next((item.wire for item, _, _ in segments
                         if item.wire.get("branch_parent") == parent
                         and item.wire.get("wire_designation")), None)
        if existing is None:
            existing = next((item.wire for item, _ in through_repairs
                             if item.wire.get("branch_parent") == parent), None)
        existing_name = existing["wire_designation"] if existing else ""
        default = existing_name or self._next_branch_designation(parent)
        if default is None:
            QMessageBox.information(self, i18n.tr("线号分支标注"),
                                    i18n.tr("该父线号的 1 至 100 已用完。"))
            return
        template = dict(existing or wire_item.wire)
        settings = QSettings()
        if existing is None:
            template["annot_width"] = ANNOT_DEFAULT_WIDTH
            color = settings.value("wire_annotation/last_branch_annot_color")
            if color is not None:
                template["annot_color"] = color
        dlg = WirePropertiesDialog(template, self, annotate=True, branch_of=parent,
                                   branch_default=default)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        designation = dlg.designation_text()
        prefix = parent + "/"
        suffix = designation[len(prefix):] if designation.startswith(prefix) else ""
        if (designation != existing_name
                and suffix not in {str(number) for number in range(1, MAX_BRANCH_SEQUENCE + 1)}):
            QMessageBox.warning(self, i18n.tr("分支号无效"),
                                i18n.tr("子线号须由父线号、斜杠和 1 至 100 的序号组成（例如 GND/1）。"))
            return
        used = {name.casefold() for name in self._wire_number_index()}
        if designation.casefold() in used and designation.casefold() != existing_name.casefold():
            QMessageBox.warning(self, i18n.tr("分支号重复"), i18n.tr("该子线号已被占用。"))
            return

        before = deepcopy(self.scene.serialize_wires())
        dlg.apply_to(template)
        settings.setValue("wire_annotation/last_branch_annot_color", template.get("annot_color", ""))
        self._apply_branch_annotation(parent, designation, segments, child_end, template, scene_pos,
                                      through_repairs=through_repairs)
        self._commit_wire_annotation(before, preferred_widths={designation: template.get("annot_width", ANNOT_DEFAULT_WIDTH)})
        self._mark_wire_nav_dirty()
        self.view.setFocus()

    def _apply_branch_annotation(self, parent, designation, segments, child_end, template, scene_pos,
                                 *, through_repairs=()):
        # Only change the through wire after confirmation and inside the undo snapshot.
        repairs = dict(through_repairs)
        marked_items = []
        for item, start, end in segments:
            if end is not None:
                pieces = self.scene.split_connected_wire_at(item, end)
                if pieces:
                    if item in repairs:
                        repairs[pieces[1]] = repairs.pop(item)
                    item = pieces[0]
            if start is not None:
                pieces = self.scene.split_connected_wire_at(item, start)
                if pieces:
                    if item in repairs:
                        repairs[pieces[0]] = repairs.pop(item)
                    item = pieces[1]
            same_branch = (item.wire.get("wire_designation") == designation
                           and item.wire.get("branch_parent") == parent)
            item.wire.update(wire_designation=designation, branch_parent=parent,
                             annot_color=template.get("annot_color") or "白色",
                             annot_width=template.get("annot_width", ANNOT_DEFAULT_WIDTH))
            if not same_branch:
                item.wire["annot_marks"] = []
                item.wire.pop("annot_offsets", None)
            item.wire.pop("cross_annot_inherited", None)
            item.wire.pop("branch_child_end", None)
            if child_end is not None:
                for key in ("a", "b"):
                    end = item._end_pos(key)
                    if end is not None and (end - child_end).manhattanLength() <= 1.2:
                        item.wire["branch_child_end"] = key
            marked_items.append(item)
            item.refresh()
        for item, source in repairs.items():
            if item in marked_items or item.wire.get("annot_marks"):
                continue
            clear_wire_designation(item.wire, restore_parent=False)
            for key in ("wire_designation", "branch_parent", "annot_prefix", "annot_width",
                        "annot_color", "bundle_color", "bundle_color_hex"):
                if key in source:
                    item.wire[key] = source[key]
            item.wire["annot_marks"] = []
            item.refresh()
        if scene_pos is None or any(item.wire.get("annot_marks") for item in marked_items):
            return
        candidates = [(item, item.nearest_on_path(scene_pos)) for item in marked_items]
        mark = min(((item, point) for item, point in candidates if point is not None),
                   key=lambda candidate: (candidate[1] - scene_pos).manhattanLength(),
                   default=None)
        if mark is not None:
            item, point = mark
            item.wire["annot_marks"] = [[point.x(), point.y()]]
            item.refresh()

    def _commit_wire_annotation(self, before, *, preferred_widths=None, sync_labels=True,
                                label="线号标注", selected=None):
        from copy import deepcopy

        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self._save_current_page()
        pages = [change for change in self._sync_cross_annotations(
            preferred_widths=preferred_widths, sync_labels=sync_labels)
                 if change["page_id"] != self.current_page_id]
        if self.current_page_id is not None:
            pages.append({"page_id": self.current_page_id, "before": before,
                          "after": deepcopy(self.scene.serialize_wires()), "selected": selected})
            self._push_undo({"op": "wire_annotate", "label": label, "pages": pages})

    def _page_cabinet_id(self, page, folders=None):
        """页面所属柜子 id：兼容 page 自带 cabinet_id，或沿文件夹层级查找。"""
        if not isinstance(page, dict):
            return None
        cid = page.get("cabinet_id")
        if cid:
            return cid
        if folders is None:
            folders = {f["id"]: f for f in self.db.list_folders()}
        fid = page.get("folder_id")
        seen = set()
        while fid is not None and fid not in seen:
            seen.add(fid)
            folder = folders.get(fid)
            if not folder:
                break
            if folder.get("cabinet_id"):
                return folder["cabinet_id"]
            fid = folder.get("parent_id")
        return None

    @staticmethod
    def _branch_paths(bundle):
        return [(wire, [QPointF(*p[:2]) for p in wire.get("_geom") or wire.get("points") or []])
                for wire in bundle]

    @staticmethod
    def _automatic_annotation_position(items):
        candidates = []
        for item in items:
            if item is not None:
                place = item.annotation_placement()
                if place is not None:
                    candidates.append((place[0], item, place[1]))
        best = max(candidates, key=lambda candidate: candidate[0], default=None)
        return (best[1], best[2]) if best is not None else None

    def _auto_annotate_wires(self, scope, prefix="W"):
        """Assign one main designation to each wholly unnumbered electrical net."""
        if self.current_page_id is None or self._archive_view is not None:
            return
        from copy import deepcopy

        prefix = str(prefix or "W").strip() or "W"
        pages = {page["id"]: page for page in self._all_pages_with_current()}
        selected = set(pages) if scope == "all" else {self.current_page_id}
        if scope == "cabinet":
            folders = {folder["id"]: folder for folder in self.db.list_folders()}
            cabinet = self._page_cabinet_id(pages[self.current_page_id], folders)
            selected.update(pid for pid, page in pages.items()
                            if cabinet is None or self._page_cabinet_id(page, folders) == cabinet)
        used = set(self._wire_number_index())
        before = {}
        scenes = {self.current_page_id: self.scene}
        records = {(pid, wire.get("uid")): wire for pid, page in pages.items()
                   for wire in page["wires"]}
        number = 1
        count = 0
        from PySide6.QtWidgets import QProgressDialog

        progress = QProgressDialog(i18n.tr("正在分析电气连接并标注主线号…"), "", 0, 0, self)
        progress.setWindowTitle(i18n.tr("自动标注主线号"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.show()
        QApplication.processEvents()
        try:
            groups = self._wire_component(None, include_number_family=False)
            progress.setRange(0, max(1, len(groups)))
            for index, group in enumerate(groups):
                progress.setValue(index)
                real = [row for row in group if not row["wire"].get("aux_base")]
                if any(str(row["wire"].get("wire_designation") or "").strip()
                       or row["wire"].get("branch_parent") for row in real):
                    continue
                if not any(row["page_id"] in selected for row in real):
                    continue
                targets = [row for row in real if len(row["points"]) >= 2
                           and not row["wire"].get("locked")]
                if not targets:
                    continue
                while f"{prefix}{number}" in used:
                    number += 1
                designation = f"{prefix}{number}"
                used.add(designation)
                count += 1
                by_page = {}
                for row in targets:
                    pid, uid = row["page_id"], row["wire_uid"]
                    if pid not in before:
                        before[pid] = deepcopy(pages[pid]["wires"])
                    wire = records[pid, uid]
                    clear_wire_designation(wire, restore_parent=False)
                    wire.update(wire_designation=designation, annot_color="白",
                                annot_width=ANNOT_DEFAULT_WIDTH, annot_marks=[])
                    by_page.setdefault(pid, []).append(row)
                for pid, rows in by_page.items():
                    if pid not in scenes:
                        page = pages[pid]
                        scenes[pid] = SchematicScene(db=self.db)
                        scenes[pid].load_elements(page.get("elements") or [],
                                                  self._resolve_part, deepcopy(page["wires"]))
                    mark = self._automatic_annotation_position(
                        scenes[pid].find_wire_item(row["wire_uid"]) for row in rows)
                    if mark is not None:
                        item, point = mark
                        records[pid, item.wire["uid"]]["annot_marks"] = [[point.x(), point.y()]]
            progress.setValue(max(1, len(groups)))
        finally:
            progress.close()
        if not before:
            self.statusBar().showMessage(i18n.tr("没有需要标注的线束（均已有线号或无导线）"), 3000)
            return
        changes = []
        for pid, old in before.items():
            wires = pages[pid]["wires"]
            if pid == self.current_page_id:
                for item in self.scene.items():
                    if isinstance(item, WireItem):
                        item.refresh()
            else:
                self.db.set_page_wires(pid, wires)
            changes.append({"page_id": pid, "before": old, "after": deepcopy(wires)})
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self._save_current_page()
        self._push_undo({"op": "wire_annotate", "pages": changes})
        self._mark_wire_nav_dirty()
        self.statusBar().showMessage(i18n.trf("已自动标注 {n} 个主线号", n=count), 5000)

    def _edit_wires_props(self, wires):
        """批量修改导线属性：以第一根为初始值，确定后套用到所有选中导线。"""
        if not wires:
            return
        old_des = str(wires[0].wire.get("wire_designation") or "").strip()
        dlg = WirePropertiesDialog(wires[0].wire, self)
        if not dlg.exec():
            return
        new_des = dlg.designation_text()
        if new_des and new_des != old_des:
            # 线号不允许重复：排除所选导线自身
            uids = {w.wire.get("uid") for w in wires if w.wire.get("uid")}
            pages = self._designation_conflicts(new_des, uids)
            if pages:
                QMessageBox.warning(
                    self, "线号重复",
                    i18n.trf("线号 {des} 已被占用（页面：{pages}），请更换线号。",
                             des=new_des, pages=', '.join(pages)))
                return
        before = self.scene.page_state()
        preferred_widths = {}
        for w in wires:
            old_width = w.wire.get("annot_width")
            dlg.apply_to(w.wire)
            width = w.wire.get("annot_width")
            if new_des and width != old_width:
                preferred_widths[new_des] = width
            w.refresh()
        if preferred_widths:
            self._commit_wire_annotation(before["wires"], label="修改导线属性",
                                         selected=before["selected"], sync_labels=False,
                                         preferred_widths=preferred_widths)
            return
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self._mark_wire_nav_dirty()

    def _edit_default_wire_props(self):
        """设置“未来新导线”的默认属性（写回 scene.default_wire）。"""
        dlg = WirePropertiesDialog(dict(self.scene.default_wire), self)
        dlg.setWindowTitle("新导线默认属性")
        if not dlg.exec():
            return
        dlg.apply_to(self.scene.default_wire)
        self.scene.default_wire.pop("uid", None)
        self._save_default_wire_style()
        self._sync_wire_toolbar_from_defaults()
        self.statusBar().showMessage(i18n.tr("已更新新导线的默认属性"), 3000)

    def _set_wires_locked(self, wires, locked):
        for w in wires:
            if locked:
                w.wire["locked"] = True
            else:
                w.wire.pop("locked", None)
            w.refresh()
        self.scene.mark_dirty()
        self.statusBar().showMessage(
            "导线已固定位置（不可移动）" if locked else "导线已解除位置固定", 3000)

    def _delete_wires(self, wires):
        for w in list(wires):
            self.scene.remove_wire(w.wire.get("uid", ""))

    def _selected_wires(self):
        from .canvas import WireAnnotItem
        result = {}
        for item in self.scene.items():
            if not item.isSelected():
                continue
            wire = item if isinstance(item, WireItem) else (
                item.owner if isinstance(item, WireAnnotItem) else None)
            if wire is not None:
                result[wire.wire.get("uid")] = wire
        return list(result.values())

    def _cut_schematic_selection(self):
        if self.scene.read_only or self.db is None or self.current_page_id is None:
            return
        items = [item for item in reversed(self.scene.items())
                 if isinstance(item, (DeviceItem, CrossBlockItem)) and item.isSelected()]
        wires = [wire for wire in self._selected_wires() if len(wire._points) >= 2]
        owner_ids = {item.element["uid"] for item in items}
        wire_ids = {wire.wire["uid"] for wire in wires}
        wires.extend(wire for wire in self.scene.items() if isinstance(wire, WireItem)
                     and wire.wire["uid"] not in wire_ids
                     and (wire.wire.get("aux_base") or {}).get("uid") in wire_ids
                     and (wire.wire.get("a") or {}).get("el") in owner_ids)
        if not items and not wires:
            self.statusBar().showMessage(i18n.tr("请先选中要剪切的图元"), 3000)
            return
        records = [dict(deepcopy(item.element), x=item.pos().x(), y=item.pos().y()) for item in items]
        self._cut_schematic_wires = [{"points": [point.toTuple() for point in wire._points],
                                      "wire": deepcopy(wire.wire)} for wire in wires]
        self.scene.set_mode("select")
        self.scene.remove_selected(items=items + wires, label="剪切图元")
        self._cut_schematic_parts = records
        self._schematic_clipboard = None
        self._save_current_page()
        self.statusBar().showMessage(i18n.trf("已剪切 {n} 个图元，粘贴时以鼠标位置为准",
                                               n=len(records) + len(wires)), 5000)

    def _place_cut_schematic_parts(self, position):
        records = self._cut_schematic_parts
        wires = self._cut_schematic_wires
        if not (records or wires) or self.scene.read_only or self.db is None or self.current_page_id is None:
            return
        placed = list(self._placement_occurrences(self._all_pages_with_current()))
        anchor = QPointF(records[0]["x"], records[0]["y"]) if records else QPointF(*wires[0]["points"][0])
        delta = self.scene._snap(position) - anchor
        if any(self.scene._wire_overlap_blocked([QPointF(*point) + delta for point in wire["points"]])
               for wire in wires if len(wire["points"]) >= 2):
            self.statusBar().showMessage(i18n.tr("此处会与已有导线重叠，请选择其他位置粘贴"), 4000)
            return
        items = []
        for original in records:
            data = deepcopy(original)
            data.update(x=original["x"] + delta.x(), y=original["y"] + delta.y())
            if data.get("type") == "cross_block":
                if any(element.get("uid") == data["uid"] for page in self._all_pages_with_current()
                       for element in page["elements"]):
                    return
                items.append(CrossBlockItem(data, scene_ref=self.scene))
                continue
            part_id = original.get("part_id")
            part, device = self._resolve_part(part_id)
            if part is None:
                self.statusBar().showMessage(i18n.tr("剪切的零部件已从工程中删除"), 4000)
                return
            new = {"part_id": part_id, "connector_id": original.get("connector_id"),
                   "pin_id": self._placement_pin_id(original)}
            for occurrence in placed:
                if occurrence.get("uid") == original["uid"] or self._placement_blocked(new, occurrence):
                    self.statusBar().showMessage(self._placement_conflict_text(new, occurrence), 5000)
                    return
            for note in self.scene._element_xref_notes(data):
                for field, shift in (("x", delta.x()), ("y", delta.y())):
                    if note.get(field) is not None:
                        note[field] = float(note[field]) + shift
            if data.get("xref_note") and not data.get("xref_notes"):
                for field, shift in (("xref_note_x", delta.x()), ("xref_note_y", delta.y())):
                    if data.get(field) is not None:
                        data[field] = float(data[field]) + shift
            item = DeviceItem(part, device, data, scene_ref=self.scene)
            if item._pin_crossing_hit() is not None:
                self.statusBar().showMessage(i18n.tr("引脚不能放在导线交叉处，请选择其他位置"), 4000)
                return
            items.append(item)

        before = self.scene.page_state()
        self.scene.clearSelection()
        for item in items:
            self.scene.addItem(item)
            if isinstance(item, DeviceItem):
                for note in self.scene._element_xref_notes(item.element):
                    self.scene._add_xref_note_item(item, item.element, note)
            item.setSelected(True)
        from .wire_clipboard import clone_wires
        moved_wires = clone_wires(wires, delta.x(), delta.y(), self._ensure_net,
                                  element_ids={item.element["uid"] for item in items})
        for data in moved_wires:
            wire = WireItem(data, scene_ref=self.scene)
            self.scene.addItem(wire)
            wire.setSelected(True)
        self.scene._refresh_aux_wires()
        self._cut_schematic_parts = []
        self._cut_schematic_wires = []
        self.scene.set_mode("select")
        self.scene.invalidate_wire_crossings()
        self.scene.mark_dirty()
        self.scene.push_page_undo(before, "粘贴图元")
        self.scene.elements_changed.emit()
        self._save_current_page()
        self._refresh_cross_ref_tree()
        self.view.setFocus()
        self.statusBar().showMessage(i18n.trf("已粘贴 {n} 个图元", n=len(items) + len(moved_wires)), 3000)

    def _copy_schematic_selection(self):
        """复制选中的导线、图形和文字备注，并同时提供纯文字剪贴板。"""
        self._copy_from_scene(self.scene, self._selected_wires(), (id(self.db), self.current_page_id))

    def _copy_from_scene(self, scene, selected, source):
        groups = []
        if scene is not self.scene and scene.read_only:
            from .reference_parts import capture_parts
            groups = capture_parts(scene, [item for item in reversed(scene.items())
                                           if isinstance(item, DeviceItem) and item.isSelected()])
        wire_items = scene.wire_copy_selection(selected)
        if groups:
            # 点位直接落在主线上时辅助接线没有长度，框选也未必能命中它。
            owners = {el["uid"] for group in groups for el in group["elements"]}
            hosts = {w.wire.get("uid") for w in wire_items}
            wire_items.extend(w for w in scene.items() if isinstance(w, WireItem)
                              and w.wire.get("uid") not in hosts
                              and (w.wire.get("aux_base") or {}).get("uid") in hosts
                              and (w.wire.get("a") or {}).get("el") in owners)
        wires = [{"points": [[p.x(), p.y()] for p in item._points],
                  "wire": deepcopy(item.wire)}
                 for item in wire_items]
        # 按底层到顶层保存图形，粘贴后保留原来的叠放顺序。
        shapes = [dict(deepcopy(item.element), x=item.pos().x(), y=item.pos().y())
                  for item in reversed(scene.items())
                  if isinstance(item, ShapeItem) and item.kind in ("rect", "ellipse")
                  and item.isSelected()]
        texts = [dict(deepcopy(item.element), type="text_note",
                      x=item.pos().x(), y=item.pos().y())
                 for item in reversed(scene.items())
                 if isinstance(item, TextNoteItem) and item.isSelected()]
        count = len(wires) + len(shapes) + len(texts) + sum(len(g["elements"]) for g in groups)
        if not count:
            return 0
        self._cut_schematic_parts = []
        self._cut_schematic_wires = []
        self._schematic_clipboard = (wires, shapes, texts, groups)
        self._schematic_clipboard_source = source
        self._schematic_paste_count = 0
        if texts:
            # 图纸内 Ctrl+V 会复制文字对象；复制到记事本等外部程序时取得文字内容。
            QApplication.clipboard().setText("\n".join(
                str(item.get("text") or "") for item in texts))
        self.statusBar().showMessage(
            i18n.trf("已复制 {n} 个图元", n=count), 3000)
        return count

    def _paste_schematic_selection(self):
        """剪切的零部件粘贴到鼠标位置，复制的图元按原有规则粘贴。"""
        if self._archive_view is not None or self.db is None or self.current_page_id is None:
            return
        if self._cut_schematic_parts or self._cut_schematic_wires:
            viewport = self.view.viewport()
            cursor = viewport.mapFromGlobal(QCursor.pos())
            if not viewport.isVisible() or not viewport.rect().contains(cursor):
                self.statusBar().showMessage(i18n.tr("请将鼠标移到原理图上再粘贴"), 4000)
                return
            self._place_cut_schematic_parts(self.view.mapToScene(cursor))
            return
        if self._schematic_clipboard is None:
            self.statusBar().showMessage(i18n.tr("剪贴板中没有线束、图形或文字"), 3000)
            return
        from .canvas import GRID
        from .wire_clipboard import clone_wires
        wires, shapes, *extra = self._schematic_clipboard
        texts = extra[0] if extra else []
        groups = extra[1] if len(extra) > 1 else []
        same_page = self._schematic_clipboard_source == (id(self.db), self.current_page_id)
        dx = dy = 0
        if same_page:
            found = False
            start = self._schematic_paste_count + 1
            for radius in range(start, start + 50):
                distance = GRID * 2 * radius
                for x, y in ((distance, distance), (distance, -distance), (-distance, distance),
                             (-distance, -distance), (distance, 0), (0, distance),
                             (-distance, 0), (0, -distance)):
                    if all(not self.scene._wire_overlap_blocked(
                            [QPointF(p[0] + x, p[1] + y) for p in entry["points"]])
                           for entry in wires):
                        dx, dy, found = x, y, True
                        break
                if found:
                    break
            if not found:
                self.statusBar().showMessage(i18n.tr("附近没有可放置线束的位置，请调整图纸后粘贴"), 4000)
                return
        before = self.scene.page_state()
        elements, created = [], []
        if groups:
            from .reference_parts import prepare_paste
            viewport = self.view.viewport()
            cursor = viewport.mapFromGlobal(QCursor.pos())
            if viewport.isVisible() and viewport.rect().contains(cursor):
                anchor = groups[0]["elements"][0]
                delta = self.scene._snap(self.view.mapToScene(cursor)) - QPointF(anchor["x"], anchor["y"])
                dx, dy = delta.x(), delta.y()
            try:
                elements, wires, created = prepare_paste(self, groups, wires, dx, dy)
            except (ValueError, KeyError, sqlite3.Error) as exc:
                QMessageBox.warning(self, "粘贴参考元件失败", str(exc))
                return
        records = clone_wires(wires, dx, dy, self._ensure_net,
                              element_ids={el["uid"] for el in elements})
        self.scene.clearSelection()
        old_callback, old_loading = self.scene.undo_callback, self.scene._loading
        self.scene.undo_callback = None
        self.scene._loading = True
        made = []
        try:
            for el in elements:
                part, device = self._resolve_part(el["part_id"])
                item = DeviceItem(part, device, el, scene_ref=self.scene)
                self.scene.addItem(item)
                item.setSelected(True)
                made.append(item)
            for record in records:
                item = self.scene.addWire_from_dict(record)
                if item is not None:
                    made.append(item)
            # 所有宿主均已加入场景后，再统一解析复制范围内的分支关系。
            for item in made:
                if isinstance(item, WireItem):
                    item.refresh()
                item.setSelected(True)
            for original in shapes:
                data = deepcopy(original)
                data.update(uid=uuid4().hex, x=original["x"] + dx, y=original["y"] + dy)
                item = ShapeItem(data, scene_ref=self.scene)
                self.scene.addItem(item)
                item.setSelected(True)
                made.append(item)
            for original in texts:
                data = deepcopy(original)
                data.update(uid=uuid4().hex, x=original["x"] + dx, y=original["y"] + dy)
                item = TextNoteItem(data, scene_ref=self.scene)
                self.scene.addItem(item)
                item.setSelected(True)
                made.append(item)
        finally:
            self.scene.undo_callback = old_callback
            self.scene._loading = old_loading
        if made:
            if same_page:
                self._schematic_paste_count += 1
            self.scene.invalidate_wire_crossings()
            self.scene.update()
            self.scene.mark_dirty()
            if created:
                before["_reference_parts"] = created
            self.scene.push_page_undo(before, "粘贴图元")
            self._save_current_page()
            if elements:
                self._refresh_after_part_creation()
                self.lib_panel.refresh()
                self.scene.elements_changed.emit()
            self.scene.set_mode("select")
            self.view.setFocus()
        self.statusBar().showMessage(i18n.trf("已粘贴 {n} 个图元", n=len(made)), 3000)

    def _select_line_mode(self, mode):
        self._line_mode = mode
        if self.scene.mode != mode:
            self._enter_mode(mode)

    def _enter_mode(self, mode):
        """统一入口：切换绘图指令；再次点击同一模式按钮即退出该模式。

        查找模式先进入“待选线”状态，点中导线后才弹出查找窗口。
        """
        self.scene.set_pending_device(None, None)
        # 再点一次同一个模式按钮 = 退出该模式（画线 / 查找）
        if mode != "select" and self.scene.mode == mode:
            if mode == "find":
                self.page_tree.clear_find_results()
                self._clear_find_highlight()
            self.scene.set_mode("select")
            self.view.setFocus()
            return
        if mode == "find":
            # 重新进入查找：清掉上一次的绿色标记，且只允许单根线
            self.page_tree.clear_find_results()
            self._clear_find_highlight()
            self.scene.clearSelection()
        self.scene.set_mode(mode)
        self.view.setFocus()
        hints = {
            "select": "选择模式：单击选中元件，按住右键拖动平移画布",
            "line": ("画线模式：单击起点 → 单击加折点；点引脚 / 线束端点 / 已有线"
                     "自动相连；双击或右键结束"),
            "line_diagonal": i18n.tr("画斜线：单击起点，再单击终点，直接连接两点"),
            "arrow": "箭头模式：按住拖动画箭头（方向跟随拖拽方向）；双击已画箭头可改颜色/大小/线型",
            "find": "查找模式：点击一根导线，随后弹出查找窗口；命中的页面与导线显示为绿色",
            "text": "文字模式：点击图纸空白处添加备注；双击已有备注可修改内容（留空删除）",
            "rect": "矩形工具：按住左键拖出矩形；线色/线型取上方导线属性工具栏，填充色取填充按钮",
            "ellipse": "椭圆工具：按住左键拖出椭圆；线色/线型取上方导线属性工具栏，填充色取填充按钮",
            "wire_break": "中断点：点击导线，在该处把线束打断（保留中断点位置）",
            "wire_trim": "剪切导线：点击要剪掉的悬空侧，Esc 取消",
            "wire_glue": "粘合线束：选择两根导线，沿自由端延伸至交点或同轴接合",
        }
        self.statusBar().showMessage(hints.get(mode, ""), 10000)

    def _enter_repeat_connect(self):
        if (self.current_page_id is None or self.scene.read_only
                or not self.btn_repeat_connect.isEnabled()):
            return
        if self.scene.mode in REPEAT_CONNECT_MODES:
            self.scene.set_mode("select")
        elif not self.scene.start_repeat_connect():
            self.scene.wait_for_repeat_sample()
        self.view.setFocus()

    def _exit_current_mode(self):
        """Esc 或查找隔离时的统一退出：回到选择模式并解除查找隔离。"""
        # Esc 同时清除元件列表的紫色定位高亮（保持节点展开状态）
        self._clear_tree_highlight()
        if self.scene.mode == "find":
            self.page_tree.clear_find_results()
            self._clear_find_highlight()
        if self.scene.mode in (*REPEAT_CONNECT_MODES, *WIRE_DRAW_MODES, "place", "crossref", "crossblock",
                               "find", "text", "rect", "ellipse", "arrow", "annotate",
                               "branch_annot", "terminal_place", "wire_break", "wire_glue", "wire_trim"):
            self.scene.set_mode("select")
        # 无条件按当前模式重设光标：即使场景模式已是 select，也清掉标注/查找等残留光标
        try:
            self.view.apply_mode_cursor()
        except Exception:
            pass

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and isinstance(watched, QWidget)):
            window = watched.window()
            if (window is self or isinstance(window, QToolBar) and window.parentWidget() is self):
                if self.scene.mode == "terminal_place" and event.key() == Qt.Key.Key_Escape:
                    event.accept()
                    if event.type() == QEvent.Type.KeyPress:
                        self._exit_current_mode()
                        self.view.setFocus()
                    return True
                if self.scene.repeat_key_event(event):
                    return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        """Esc 统一退出当前模式：即使焦点在工具栏按钮上也生效，避免模式未退出。"""
        if event.key() == Qt.Key.Key_Escape:
            self._exit_current_mode()
            if self.scene.mode != "select":
                self.view.setFocus()
            event.accept()
            return
        super().keyPressEvent(event)

    def _clear_find_highlight(self):
        """清除查找绿色标记（含按页保存的记录）。"""
        self._find_highlight = {}
        self._find_branch_highlight = {}
        self._find_unannotated = False
        self._find_branch_focus = None
        self.scene.set_find_highlight([])

    def _set_schematic_locked(self, locked):
        """5：线束窗口打开期间锁住原理图 UI（菜单/工具栏/画布/元件列表），关闭后恢复。

        只禁用主窗口内的部件与动作，不调用 self.setEnabled(False)，
        避免连带禁用以主窗口为 parent 的线束窗口本身。
        """
        if locked:
            if getattr(self, "_schematic_lock_state", None):
                return
            targets, acts = [], []
            targets.append(self.menuBar())
            cw = self.centralWidget()
            if cw is not None:
                targets.append(cw)
            toolbars = self.findChildren(QToolBar)
            targets.extend(toolbars)
            targets.extend(self.findChildren(QDockWidget))
            acts.extend(self.menuBar().findChildren(QAction))
            for tb in toolbars:
                acts.extend(tb.findChildren(QAction))
            state, seen = [], set()
            for obj in list(targets) + list(acts):
                if id(obj) in seen:
                    continue
                seen.add(id(obj))
                try:
                    state.append((obj, obj.isEnabled()))
                except RuntimeError:
                    continue
            self._schematic_lock_state = state
            for obj, _en in state:
                obj.setEnabled(False)
        else:
            state = getattr(self, "_schematic_lock_state", None) or []
            for obj, en in state:
                try:
                    obj.setEnabled(en)
                except RuntimeError:
                    pass
            self._schematic_lock_state = []

    def _project_is_open(self):
        """是否已打开工程：起始页（index 0）视为未打开，画布/封面均算打开。"""
        try:
            return (self.db is not None
                    and self.center_stack.currentIndex() in (1, 2))
        except RuntimeError:
            return False

    def _update_project_only_entries(self):
        """未打开工程时禁用线束图 / 面板开孔 / 柜内布局入口。"""
        enabled = self._project_is_open()
        for obj in (getattr(self, "btn_harness", None),
                    getattr(self, "schematic_export_toolbar", None),
                    getattr(self, "drawing_language_menu", None),
                    getattr(self, "act_production", None),
                    getattr(self, "act_health", None),
                    getattr(self, "btn_cabinet_open", None),
                    getattr(self, "btn_cabinet_arrange", None)):
            if obj is not None:
                obj.setEnabled(enabled)

    def _open_harness_window(self):
        """打开线束图独立窗口（先保存当前页，保证线号数据最新）。"""
        if not self._project_is_open():
            return
        if self.current_page_id is not None:
            self._save_current_page()
        if self._harness_win is None:
            # 线束图是独立图纸：只从数据库读取连接器/引脚/线号，
            # 不把原理图画面作为底图嵌入（否则线束图里会出现原理图内容）。
            win = HarnessWindow(self.db, self)
            win.destroyed.connect(self._on_harness_window_closed)
            self._harness_win = win
        else:
            self._harness_win.refresh(force=True)
        self._harness_win.show()
        self._harness_win.raise_()
        self._harness_win.activateWindow()
        self._set_schematic_locked(True)

    def _on_harness_window_closed(self):
        self._harness_win = None
        self._set_schematic_locked(False)

    def _cabinet_id_from_item(self, item):
        """从元件树节点（柜子/安装面/文件夹/零部件）向上解析柜子 id。"""
        while item is not None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(data, dict):
                kind = data.get("type")
                if kind == "cabinet" and data.get("id"):
                    return int(data["id"])
                if kind in ("mount", "folder", "part") and data.get("cabinet_id"):
                    return int(data["cabinet_id"])
            item = item.parent()
        return None

    def _remember_cabinet_selection(self, cur, _prev=None):
        cid = self._cabinet_id_from_item(cur)
        if cid is not None:
            self._last_cabinet_id = cid

    def _selected_cabinet_id(self):
        """当前操作的柜子 id：树选中项 → 最近选中的柜子 → 当前图纸所属柜子。

        「无柜子项目」不算真正柜子，返回 None（电柜布置模式需先建柜/选柜）。
        """
        if self.db is None:
            return None
        none_id = self.db.get_none_cabinet_id()
        cid = self._cabinet_id_from_item(self.device_list.currentItem())
        if cid is None:
            cid = self._last_cabinet_id
        if cid is None and getattr(self, "current_page_id", None) is not None:
            page = self.db.get_page(self.current_page_id) or {}
            cid = self._page_cabinet_id(page)
        if not cid or (none_id is not None and int(cid) == int(none_id)):
            return None
        return int(cid)

    def _open_cabinet_layout_window(self):
        """电柜布置独立窗口；必须先选中一个柜子。"""
        if not self._project_is_open():
            return
        cid = self._selected_cabinet_id()
        if cid is None:
            QMessageBox.information(
                self, "电柜布置",
                "请先在左侧「元件列表」中选择一个柜子（或该柜子的柜内零部件），"
                "再进入电柜布置模式。")
            return
        from .cabinet_layout import CabinetLayoutWindow
        if self._layout_win is None:
            win = CabinetLayoutWindow(self.db, cid, self)
            win.layout_model_changed.connect(self._layout_model_changed)
            win.settings_requested.connect(self.open_cabinet_settings)
            win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            win.destroyed.connect(self._on_layout_window_closed)
            self._layout_win = win
        else:
            self._layout_win.set_cabinet(cid)
        self._layout_win.show()
        self._layout_win.raise_()
        self._layout_win.activateWindow()

    def _layout_model_changed(self, device_id):
        affected = {device_id, self.db.device_definition_edit_target(device_id)}
        self.device_cache.clear()
        self.part_cache.clear()
        self.lib_panel.refresh()
        for dialog in self.findChildren(DeviceLibraryDialog):
            if dialog.db is self.db and dialog.current_id in affected and dialog.isVisible():
                dialog._load_detail()

    def _on_layout_window_closed(self):
        self._layout_win = None
        self._refresh_library_project_usage()

    def _open_hole_panel_window(self):
        """柜位孔图（开孔）独立窗口。"""
        if not self._project_is_open():
            return
        cid = self._selected_cabinet_id()
        from .hole_panel import HoleWindow
        if self._hole_win is None:
            win = HoleWindow(self.db, cid, self)
            win.settings_requested.connect(self.open_cabinet_settings)
            win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            win.destroyed.connect(self._on_hole_window_closed)
            self._hole_win = win
        else:
            if cid is not None:
                self._hole_win.set_cabinet(cid)
            else:
                self._hole_win.refresh_cabinets()
        self._hole_win.show()
        self._hole_win.raise_()
        self._hole_win.activateWindow()

    def _on_hole_window_closed(self):
        self._hole_win = None
        self._refresh_library_project_usage()

    def _refresh_library_project_usage(self):
        self.lib_panel.refresh_project_usage()
        for dialog in self.findChildren(DeviceLibraryDialog):
            if dialog.isVisible() and dialog.db is self.db:
                dialog.refresh_project_usage()

    def _open_find_window(self):
        """打开查找独立窗口（只保留图纸导航 + 图纸，尺寸小于主窗口）。"""
        if self._find_win is None:
            win = FindWindow(self.db, self)
            win.page_tree.page_selected.connect(self._on_find_page_selected)
            win.closed.connect(self._on_find_window_closed)
            self._find_win = win
        self._find_win.sync_page(self.current_page_id)
        self._find_win.show()
        self._find_win.raise_()
        self._find_win.activateWindow()

    def _on_find_page_selected(self, page_id):
        """在查找窗口中切页：任意页面都可切，保持查找模式不退出。

        命中页由 `_switch_page` 重放绿色高亮；没有命中的页面也允许查看，
        其导线恢复为正常显示。只有 Esc / 点退出才结束查找模式。
        """
        if page_id is None or page_id == self.current_page_id:
            return
        self._switch_page(page_id)
        self.page_tree.reload(page_id)

    def _on_find_window_closed(self):
        """查找窗口关闭：清除绿色标记、解除主窗口隔离并自动退出查找模式。"""
        self._find_win = None
        self.page_tree.clear_find_results()
        self._clear_find_highlight()
        self._apply_find_lock(None)
        if self.scene.mode == "find":
            self.scene.set_mode("select")

    def _apply_find_lock(self, stage):
        """查找模式隔离主窗口。

        stage=None 解除；"armed"=查找待选线（只保留画布可点线）；
        "window"=查找窗口已打开（主画布也不可操作）。
        """
        if getattr(self, "_find_lock_stage", None) == stage:
            return
        self._find_lock_stage = stage
        on = stage is not None
        for w in ([self.menuBar(), self.page_tree, self.device_list,
                   self.dock_lib, self.wire_toolbar, self.schematic_export_toolbar]
                  + getattr(self, "_toolbar_lock_widgets", [])
                  + ([self.wire_nav_page] if getattr(self, "wire_nav_page", None) is not None else [])):
            w.setEnabled(not on)
        for a in (getattr(self, "_menu_actions", []) + getattr(self, "_toolbar_actions", [])
                  + [getattr(self, "act_settings", None)]):
            if a is not None:
                a.setEnabled(not on)
        # 只有“待选线”阶段需要主画布可点，窗口打开后主画布也锁住
        self.view.setEnabled(stage != "window")
        if stage is None:
            self._update_project_only_entries()
            self._sync_align_buttons()
        self._sync_undo_buttons()

    def _on_scene_mode_changed(self, mode):
        """场景模式切换 → 同步模式按钮（浅红高亮）与查找隔离状态。"""
        capture_keys = mode in (*REPEAT_CONNECT_MODES, "terminal_place")
        if capture_keys != getattr(self, "_mode_keys_active", False):
            self._mode_keys_active = capture_keys
            app = QApplication.instance()
            if capture_keys:
                app.installEventFilter(self)
            else:
                app.removeEventFilter(self)
        if mode != "terminal_place" and self._terminal_place_state is not None:
            self.statusBar().clearMessage()
        if mode not in REPEAT_CONNECT_MODES and getattr(self, "_repeat_keys_active", False):
            self.statusBar().clearMessage()
        self._repeat_keys_active = mode in REPEAT_CONNECT_MODES
        if not self.scene.selectedItems():
            self._sync_wire_color_button(self._default_toolbar_color())
        kind = ((self._terminal_place_state or {}).get("kind")
                if mode == "terminal_place" else None)
        self._style_mode_btns(mode in WIRE_DRAW_MODES, mode in ("crossref", "crossblock"),
                              mode == "find", mode == "text",
                              mode == "rect", mode == "ellipse", mode == "annotate",
                              mode == "terminal_place" and kind == "terminal",
                              mode == "terminal_place" and kind == "cabinet",
                              mode == "arrow",
                              branch_active=mode == "branch_annot",
                              join_active=mode in ("wire_break", "wire_glue"))
        # 离开粘合模式后清空“已选第一根线”，避免下次进入时误粘
        if mode != "wire_glue":
            self._pending_glue_uid = None
            if self.statusBar().currentMessage() == i18n.tr("点击高亮交点选择粘合位置，Esc 取消"):
                self.statusBar().clearMessage()
        # 离开端子排放置模式后清空放置队列，避免切页/退出后残留
        if mode != "terminal_place":
            self._terminal_place_state = None
            self._clear_pin_arm()
        # 退出查找模式时关闭查找窗口（先置空，避免 closeEvent 回调递归）
        if mode != "find":
            if self._find_win is not None:
                win = self._find_win
                self._find_win = None
                win.close()
                self.page_tree.clear_find_results()
                self._clear_find_highlight()
            self._apply_find_lock(None)
        else:
            # 仅“已选中导线并打开查找窗口”后才锁主窗口；
            # 刚进入查找模式不锁，便于先切换页面、再选其它页面的导线
            self._apply_find_lock("window" if self._find_win is not None else None)
        hints = {
            "crossref": "跨接模式：点击导线任意点输入跨接名称，不同页面同名自动连通",
            "crossblock": "跨接块模式：点击空白放置虚线方块，双击方块编辑名称与点位数",
            "annotate": "线号标注：点击导线为其线束设置线号 / 线径 / 颜色；代表线自动显示标签",
            "branch_annot": (
                "线号分支标注：点击已标线号的导线，为该段设置分支号"),
            "terminal_place": (
                "点位放置：点击图纸放置选中点位" if kind == "pin"
                else ("电柜插头放置：点击图纸放置下一个点位" if kind == "cabinet"
                      else "端子排放置：点击图纸放置下一个端子点位")),
            "find": "查找模式：点击一根导线，随后弹出查找窗口；命中的页面与导线显示为绿色",
            "text": "文字模式：点击图纸空白处添加备注；双击已有备注可修改内容（留空删除）",
            "rect": "矩形工具：按住左键拖出矩形；线色/线型取上方导线属性工具栏，填充色取填充按钮",
            "ellipse": "椭圆工具：按住左键拖出椭圆；线色/线型取上方导线属性工具栏，填充色取填充按钮",
            "wire_break": "中断点：点击导线，在该处把线束打断（保留中断点位置）",
            "wire_trim": "剪切导线：点击要剪掉的悬空侧，Esc 取消",
            "wire_glue": "粘合线束：选择两根导线，沿自由端延伸至交点或同轴接合",
            "repeat_connect_pick": i18n.tr("重复连接：点选样板导线，按 Ctrl 可多选，按 Enter 确认。"),
            "repeat_connect": i18n.tr("重复连接：复制所选样板的完整路径。点击起点，移动鼠标选择出线侧，再点击确认。"),
        }
        if mode in hints:
            self.statusBar().showMessage(hints[mode], 0 if mode == "repeat_connect_pick" else 10000)

    def action_library(self, *, scope=None):
        dlg = DeviceLibraryDialog(self.db, self)
        if scope in dlg.scope_pages:
            dlg.lib_tabs.setCurrentWidget(dlg.scope_pages[scope])
        dlg.library_changed.connect(self._on_library_changed)
        dlg.called_devices_synced.connect(self._refresh_called_device_views)
        dlg.connector_image_changed.connect(self._refresh_harness_connector_images)
        dlg.save_requested.connect(self.action_save_as)
        dlg.show()

    def action_category_manager(self, category=None):
        dlg = CategoryManagerDialog(self.db, self)
        if category:
            dlg.select_type(category)
        dlg.exec()
        if dlg.modified:
            self._on_library_changed()

    def action_category_icons(self):
        dialog = CategoryIconDialog(self.db, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if dialog.new_icons:
                category_icons.save_custom_icons(dialog.new_icons)
            category_icons.save_preferences(dialog.icons)
            self._refresh_category_presentation()

    def open_category_language_settings(self, *, dialog_parent=None):
        return self.action_settings(page="界面语言", dialog_parent=dialog_parent)

    def _refresh_category_presentation(self):
        self.lib_panel.refresh()
        for dialog in self.findChildren(DeviceLibraryDialog):
            if dialog.isVisible() and dialog.db is self.db:
                dialog.refresh_category_presentation()
        for dialog in self.findChildren(SharedLibraryDialog):
            if dialog.isVisible():
                dialog._show_parts()
        if self._layout_win is not None:
            self._layout_win.refresh_devices(graphics_changed=True)
            self._layout_win.reload()
        if self._hole_win is not None:
            self._hole_win.refresh_part_list()

    def _refresh_harness_connector_images(self):
        self.db.snapshot_project_devices()
        if self._harness_win is not None:
            self._harness_win.refresh()

    def action_shared_library(self):
        """在客户端内直接登录服务器，浏览 / 上传 / 下载共享设备库。"""
        dlg = SharedLibraryDialog(self.db, self)
        dlg.library_changed.connect(self._on_library_changed)
        dlg.show()

    def action_gallery(self):
        """打开本地图库窗口（独立窗口）。"""
        dlg = GalleryDialog(self, pick_mode=False)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.show()
        self._gallery_dialog = dlg

    def action_gallery_import(self):
        """批量导入外部文件到本地图库。"""
        dlg = GalleryDialog(self, pick_mode=False)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.show()
        self._gallery_dialog = dlg
        QTimer.singleShot(0, dlg._import_files)

    def action_online_gallery(self):
        """共享图库（在线）：与共享设备库共用同一套登录与会话。"""
        try:
            from .gallery_online import OnlineGalleryDialog
        except Exception as exc:
            QMessageBox.warning(self, "共享图库（在线）",
                                "无法打开共享图库（在线）：%s" % exc)
            return
        dlg = OnlineGalleryDialog(self)
        dlg.changed.connect(self._refresh_gallery_dialog)
        dlg.show()
        self._online_gallery_dialog = dlg

    def _refresh_gallery_dialog(self):
        dlg = getattr(self, "_gallery_dialog", None)
        if dlg is None:
            return
        try:
            if dlg.isVisible():
                dlg.refresh()
        except RuntimeError:
            self._gallery_dialog = None

    def action_open_share(self):
        """用默认浏览器打开共享设备库网页；地址取「设置 → 共享设备库」。"""
        url = saved_share_url()
        if not url:
            self.action_settings()
            url = saved_share_url()
            if not url:
                return
        QDesktopServices.openUrl(QUrl(url))
        self.statusBar().showMessage(i18n.tr("已打开共享网页：%s") % url, 5000)

    def action_export_library(self):
        """设备库导出：把通用库 + 当前项目库打包成 .oclib 供分享/上传网页。"""
        base = (os.path.dirname(self.db.path) if self.db.path
                else os.path.dirname(os.path.abspath(__file__)))
        default = os.path.join(
            base, f"{self._project_file_stem()}_"
                  + time.strftime("设备库_%Y%m%d.oclib"))
        path, _flt = QFileDialog.getSaveFileName(
            self, i18n.tr("导出设备库"), default,
            i18n.tr("设备库文件 (*.oclib);;所有文件 (*)"))
        if not path:
            return
        if not path.lower().endswith(".oclib"):
            path += ".oclib"
        try:
            check_export_target(path, replace=True)
            with ExportProgress(self, "导出设备库") as progress:
                progress.stage(10, "正在整理设备与附件…")
                n = self.db.export_library(path, report=progress.stage, run_bg=progress.write)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导出设备库"),
                                export_error_message(exc, path))
            return
        QMessageBox.information(
            self, i18n.tr("导出设备库"),
            i18n.trf("已导出 {n} 个设备到：\n{path}\n\n"
                     "该文件可直接分享，或上传到设备库共享网页供他人下载导入。",
                     n=n, path=path))
        self.statusBar().showMessage(
            i18n.trf("已导出设备库（{n} 个设备）：{path}", n=n, path=path), 6000)

    def action_import_library(self):
        """设备库导入：读取 .oclib 并按选择处理同名设备。"""
        path, _flt = QFileDialog.getOpenFileName(
            self, i18n.tr("导入设备库"),
            project_import_location(self.db, time.strftime("设备库_%Y%m%d.oclib")),
            i18n.tr("设备库文件 (*.oclib);;所有文件 (*)"))
        if not path:
            return
        box = QMessageBox(self)
        box.setWindowTitle(i18n.tr("导入设备库"))
        box.setText(i18n.tr("遇到同名设备时如何处理？"))
        box.setInformativeText(i18n.tr(
            "覆盖：删除现有同名设备后导入；跳过：保留现有设备；"
            "自动改名：新导入的设备追加序号。"))
        btn_over = box.addButton(i18n.tr("覆盖"), QMessageBox.ButtonRole.AcceptRole)
        btn_skip = box.addButton(i18n.tr("跳过"), QMessageBox.ButtonRole.ActionRole)
        btn_rename = box.addButton(i18n.tr("自动改名"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_over:
            policy = "overwrite"
        elif clicked is btn_skip:
            policy = "skip"
        elif clicked is btn_rename:
            policy = "rename"
        else:
            return
        try:
            stats = self.db.import_library(path, conflict=policy)
        except Exception as exc:
            QMessageBox.warning(self, i18n.tr("导入设备库"),
                                i18n.trf("导入失败：{err}", err=exc))
            return
        self._on_library_changed()
        QMessageBox.information(
            self, i18n.tr("导入设备库"),
            i18n.trf("导入完成：新增 {added} 个，覆盖 {replaced} 个，"
                     "跳过 {skipped} 个，失败 {failed} 个。",
                     added=stats["added"], replaced=stats["replaced"],
                     skipped=stats["skipped"], failed=stats["failed"]))
        self.statusBar().showMessage(
            i18n.trf("已从 {path} 导入设备库", path=path), 6000)

    def action_seed(self):
        self.db.seed_sample_devices()
        self.device_cache.clear()
        self.lib_panel.refresh()
        self.statusBar().showMessage(i18n.tr("已插入示例设备，可在右侧设备库中双击查看或新建项目零部件"), 5000)

    def action_fit(self):
        self.view.fitInView(self.scene.frame_rect.adjusted(-40, -40, 40, 40),
                            Qt.AspectRatioMode.KeepAspectRatio)

    def _erc_jump_to_issue(self, issue):
        """跳转到 ERC 故障所在原理图页，并用高亮红框标出具体故障点位/器件/导线。"""
        page_id = issue.get("page_id")
        if page_id is not None and (page_id != self.current_page_id or self.center_stack.currentIndex() != 1):
            self._switch_page(page_id)
        rect = self.scene.show_erc_highlight(
            el_uids=issue.get("el_uids") or (),
            pin_ids=issue.get("pin_ids") or (),
            wire_uids=issue.get("wire_uids") or (),
            points=issue.get("points") or (),
        )
        if rect is not None and not rect.isNull():
            padded = rect.adjusted(-160.0, -120.0, 160.0, 120.0)
            self.view.centerOn(padded.center())
            self.view.ensureVisible(padded, 40, 40)
            self.view.viewport().update()

    def action_erc(self, *, health=False):
        """运行电气规则检查（ERC），支持双击结果跳转到对应原理图页并红框定位故障。"""
        from .erc import ERCDialog, run_erc
        from .project_health import inspect_project

        self._save_current_page()
        old = getattr(self, "_erc_dlg", None)
        if old is not None:
            try:
                old.close()
            except RuntimeError:
                pass
        dlg = ERCDialog(
            self.db, self,
            inspector=inspect_project if health else run_erc,
            on_jump_issue=self._erc_jump_to_issue,
            on_clear_highlight=lambda: self.scene.clear_erc_highlight(),
        )
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.destroyed.connect(lambda *_: setattr(self, "_erc_dlg", None))
        if health:
            dlg.setWindowTitle("工程体检")
        self._erc_dlg = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def action_frame_settings(self):
        """修改原理图尺寸及各张图纸的标题栏内容。"""
        dlg = FrameSettingsDialog(self.db, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            # 保留未在本对话框暴露的配置（柜内/柜外分界线、旧版内容兼容字段等）
            cfg = dict(self.db.get_frame_settings())
            cfg.update(dlg.result_cfg())
            self.db.save_frame_settings(cfg)
            self.scene.reload_frame(self.db.frame_cfg_for_page(self.current_page_id))
            self._refresh_cover()
            win = getattr(self, "_harness_win", None)
            if win is not None:
                try:
                    win.reload_frame_contents()
                except RuntimeError:
                    self._harness_win = None
            self.statusBar().showMessage(i18n.tr("图框设置已更新"), 3000)

    def _edit_page_frame_content_for(self, page_id):
        """图纸导航里双击某张图纸名称 → 切到该页并编辑它的图框内容。"""
        if page_id is None:
            return
        if page_id != self.current_page_id:
            self._switch_page(page_id)
        self._edit_page_frame_content()

    def _edit_page_frame_content(self):
        """双击当前页图框 / 图纸名称：只编辑这一页的图框内容。"""
        if self.current_page_id is None or self._archive_view is not None:
            self.statusBar().showMessage(i18n.tr("请先打开一张图纸再编辑图框内容"), 3000)
            return
        content = self.db.get_page_frame(self.current_page_id)
        dlg = FrameContentDialog(content, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.db.save_page_frame(self.current_page_id, dlg.result_cfg())
        self.scene.reload_frame(self.db.frame_cfg_for_page(self.current_page_id))
        self._refresh_cover()
        self.statusBar().showMessage(i18n.tr("当前页图框内容已更新"), 3000)

    # ---------- PDF 零部件清单 ----------
    LIST_W, LIST_H = 1240, 1754          # A4 纵向 150 dpi

    def action_export_pdf(self):
        """按图幅矢量导出 PDF：可选导出页面；强制亮色渲染，保证文字与图形正确。"""
        if self._archive_view is not None:
            QMessageBox.information(self, "导出 PDF",
                                    "查阅正式版图纸时不能导出，请先关闭查阅。")
            return
        pages = [page for page in self.db.list_all_pages()
                 if page.get("folder_kind") != "parts_doc"
                 and page.get("folder_name") != PARTS_DOC_FOLDER
                 and page.get("name") != PARTS_DOC_FOLDER]
        if not pages or self.current_page_id is None:
            QMessageBox.information(self, "导出 PDF", "当前工程没有可导出的页面。")
            return
        dlg = PdfExportDialog(pages, self.current_page_id, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        targets = dlg.selected_page_ids()
        if not targets:
            QMessageBox.information(self, "导出 PDF", "请至少勾选一个页面。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 PDF", f"{self._project_file_stem()}_原理图.pdf", PDF_FILTER)
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        self._save_current_page()
        self.statusBar().showMessage(i18n.tr("正在导出 PDF…"), 0)
        try:
            with ImportProgress(self, "导出 PDF") as progress:
                progress.show()
                progress.report_gui_stage(0, i18n.tr("正在准备导出原理图…"))
                self._export_schematic_pdf_to(
                    path, targets,
                    report=progress.report_gui_stage,
                    run_bg=progress.run_stage,
                )
        except Exception as exc:
            self.statusBar().clearMessage()
            QMessageBox.warning(self, "导出 PDF", export_error_message(exc, path))
            return
        self.statusBar().showMessage(
            i18n.trf("已导出 PDF：{path}", path=path), 5000)

    def _export_schematic_pdf_to(self, path, targets, *, on_page=None, report=None, run_bg=None):
        check_export_target(path, replace=True)
        cfg = self.db.get_frame_settings()
        w_px, h_px = frame_size_px(cfg)
        keep = self.current_page_id
        keep_highlight = {pid: set(v) for pid, v in self._find_highlight.items()}
        from . import canvas as _canvas
        old_dark = _canvas.DARK_CANVAS
        from .drawing_export import write_linked_pdf

        pdf_data = QByteArray()
        buffer = QBuffer(pdf_data)
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        writer = QPdfWriter(buffer)
        # 页面尺寸严格等于图框：1mm = 4px
        writer.setPageSize(QPageSize(QSizeF(w_px / 4.0, h_px / 4.0),
                                     QPageSize.Unit.Millimeter))
        writer.setPageMargins(QMarginsF(0, 0, 0, 0))
        writer.setResolution(300)
        painter = QPainter(writer)
        marks, destinations = [], {}
        nav_entries, nav_toc, nav_links, nav_boxes = [], [], [], {}
        page_names = {p["id"]: (p.get("name") or "") for p in self.db.list_all_pages()}
        # 输出用高分辨率栅格：图形与字体按同一比例缩放，避免矢量导出时文字大小错乱
        max_pixels = 24_000_000
        scale = min(2.0, max(1.0, math.sqrt(max_pixels / max(1.0, w_px * h_px))))
        img_w, img_h = int(w_px * scale), int(h_px * scale)
        try:
            # PDF 固定按白纸黑线渲染：深色主题下图纸会反色（白线落在白纸上）
            _canvas.DARK_CANVAS = False
            self.scene.pdf_export_mode = True      # 不画背景网格
            self.scene.refresh_remark_ink()
            self.scene.clearSelection()
            self.scene.set_find_highlight(set())
            self._find_highlight = {}
            target = QRectF(0, 0, writer.width(), writer.height())
            for i, pid in enumerate(targets):
                if on_page is not None:
                    on_page(i + 1, len(targets))
                if report is not None:
                    pct = 5 + int(55 * i / max(1, len(targets)))
                    report(pct, i18n.trf("正在渲染原理图（{index}/{total}）…", index=i + 1, total=len(targets)))
                if pid != self.current_page_id:
                    self._switch_page(pid, save_current=False)
                if i > 0:
                    writer.newPage()
                frame = self.scene.frame_rect
                for item in self.scene.items():
                    if isinstance(item, CrossRefNoteItem) and item.ref_uid:
                        rect = item.sceneBoundingRect()
                        marks.append((i, ((rect.left() - frame.left()) / frame.width(),
                                          (rect.top() - frame.top()) / frame.height(),
                                          (rect.right() - frame.left()) / frame.width(),
                                          (rect.bottom() - frame.top()) / frame.height()),
                                      item.ref_uid))
                    elif isinstance(item, DeviceItem) and item.element.get("uid"):
                        rect = item.sceneBoundingRect()
                        dest = (
                            i, max(0.0, (rect.left() - frame.left() - 30) / frame.width()),
                            max(0.0, (rect.top() - frame.top() - 30) / frame.height()))
                        destinations[item.element["uid"]] = dest
                        info = self._pdf_nav_info(item)
                        if info:
                            info.update({
                                "page": i, "page_name": page_names.get(pid, ""), "dest": dest[1:],
                                "rect": ((rect.left() - frame.left()) / frame.width(),
                                         (rect.top() - frame.top()) / frame.height(),
                                         (rect.right() - frame.left()) / frame.width(),
                                         (rect.bottom() - frame.top()) / frame.height()),
                            })
                            nav_entries.append(info)
                painter.fillRect(target, QColor("#ffffff"))
                # 严格按图框范围渲染成图片，再整幅绘制到页面（页面尺寸=图框尺寸）
                image = QImage(img_w, img_h, QImage.Format.Format_RGB32)
                image.fill(QColor("#ffffff"))
                ip = QPainter(image)
                ip.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                ip.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
                ip.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                self.scene.render(ip, QRectF(0, 0, img_w, img_h),
                                  self.scene.frame_rect,
                                  Qt.AspectRatioMode.IgnoreAspectRatio)
                ip.end()
                painter.drawImage(target, image)
            if report is not None:
                report(62, i18n.tr("正在生成元件列表页…"))
            # 追加「元件列表」索引页，并建立左侧书签 + 列表↔图纸互跳链接 + 选中项高亮
            nav_toc, nav_links, nav_boxes = self._build_pdf_navigation(
                painter, writer, targets, nav_entries, page_names)
        finally:
            painter.end()
            buffer.close()
            _canvas.DARK_CANVAS = old_dark
            self.scene.pdf_export_mode = False
            self.scene.refresh_remark_ink()
            self._find_highlight = keep_highlight
            if self.current_page_id != keep:
                self._switch_page(keep, save_current=False)
                self.page_tree.reload(keep)
            self._find_highlight = keep_highlight
            self._apply_page_find_highlight(self.current_page_id)
            self.scene.update()
        raw_pdf = bytes(pdf_data)
        if run_bg is not None:
            def _post_process(emit):
                write_linked_pdf(
                    path, raw_pdf, marks, destinations,
                    toc=nav_toc, links=nav_links, focus_boxes=nav_boxes,
                    on_progress=lambda frac, msg: emit(65 + int(35 * frac), i18n.tr(msg)),
                )
            run_bg(_post_process, report=True)
        else:
            write_linked_pdf(
                path, raw_pdf, marks, destinations,
                toc=nav_toc, links=nav_links, focus_boxes=nav_boxes,
            )

    # ---------- PDF 导航：左侧元件书签（按柜子→柜内外→文件夹→零部件→插头/点位）+ 列表页 + 互跳链接 ----------
    def _pdf_folder_path(self, folder_id):
        """解析零部件所属文件夹名称（支持多级嵌套，形如 '控制 / 开关'）。"""
        if not folder_id:
            return ""
        fmap = getattr(self, "_pdf_folder_map", None)
        if fmap is None:
            rows = self.db.conn.execute(
                "SELECT id, name, parent_id FROM folders WHERE kind='part'"
            ).fetchall()
            fmap = {int(r["id"]): (str(r["name"] or "").strip(), r["parent_id"]) for r in rows}
            self._pdf_folder_map = fmap
        parts, seen = [], set()
        cur = int(folder_id)
        while cur in fmap and cur not in seen:
            seen.add(cur)
            nm, parent_id = fmap[cur]
            if nm:
                parts.append(nm)
            if not parent_id:
                break
            cur = int(parent_id)
        return " / ".join(reversed(parts))

    def _pdf_nav_info(self, item):
        """从画布器件图元提取 PDF 元件列表所需信息（含多柜子、柜内外、自定义文件夹归类）。"""
        from .db import MOUNT_NAMES, plug_display_name
        part = getattr(item, "part", None) or {}
        el = item.element
        name = str(part.get("name") or "").strip()
        if not name or part.get("kind") == "cabinet" and not el.get("connector_id"):
            return None
        dev = getattr(item, "device", None) or {}
        conns = dev.get("connectors") or []
        cid = el.get("connector_id")
        conn = next((c for c in conns if c.get("id") == cid), None)
        plug = str((conn or {}).get("plug_no") or "").strip() or name
        shown = el.get("pins_shown")
        if isinstance(shown, str):
            try:
                shown = json.loads(shown)
            except ValueError:
                shown = None
        pins = []
        if isinstance(shown, list) and shown:
            wanted = set(shown)
            target_conns = [conn] if conn is not None else conns
            for c in target_conns:
                for p in c.get("pins") or []:
                    if p.get("id") in wanted:
                        num = str(p.get("number") or "").strip()
                        if num and num not in pins:
                            pins.append(num)
        cab_names = getattr(self, "_pdf_cab_names", None)
        if cab_names is None:
            cab_names = {c["id"]: c["name"] for c in self.db.list_cabinets()}
            self._pdf_cab_names = cab_names
        if self._project_mode() == "none":
            cab = "无柜子项目"
            mount = ""
            mount_ord = 0
        else:
            cab = cab_names.get(part.get("cabinet_id"), "") or "未分组"
            mkey = part.get("mounting") or "cabinet"
            mount = MOUNT_NAMES.get(mkey, "")
            mount_ord = 0 if mkey == "cabinet" else 1
        folder = self._pdf_folder_path(part.get("part_folder_id"))
        group = f"{cab} · {mount}" if mount else cab
        return {
            "uid": el.get("uid"), "cab": cab, "mount": mount, "mount_ord": mount_ord,
            "folder": folder, "group": group, "part": name, "plug": plug,
            "variant": str(dev.get("symbol_variant") or "").strip().lower(),
            "conn_count": len(conns),
            "tag": str(el.get("tag") or "").strip(), "pins": " ".join(pins),
        }

    def _build_pdf_navigation(self, painter, writer, targets, entries, page_names):
        """在 PDF 末尾绘制「元件列表」索引页，建立左侧书签 + 图纸↔列表双向高亮链接（图中蓝框 / 列表紫底）。"""
        self._pdf_cab_names = None
        self._pdf_folder_map = None
        toc = [(1, i18n.tr("图纸"), 0, None, None)]
        for i, pid in enumerate(targets):
            toc.append((2, page_names.get(pid) or f"{i + 1}", i, None, None))
        if not entries:
            return toc, [], {}

        def _natural(text):
            return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(text or ""))]

        links, focus_boxes = [], {}
        next_list_page = len(targets)

        if entries:
            entries = sorted(entries, key=lambda e: (
                _natural(e["cab"]), e["mount_ord"],
                0 if e["folder"] else 1, _natural(e["folder"]),
                _natural(e["part"]), _natural(e["plug"]),
                _natural(e["pins"] or e["tag"]), e["page"], e["dest"][1], e["dest"][0],
            ))
            first_list = next_list_page
            rows, part_list_pages = self._draw_pdf_part_index(painter, writer, entries, first_list)
            next_list_page += part_list_pages
            for idx, e in enumerate(entries):
                dkey = f"d{idx}"
                focus_boxes[dkey] = (e["page"], e["rect"], "blue_box")
                row = rows.get(idx)
                if row is not None:
                    list_page, lrect = row
                    lkey = f"l{idx}"
                    focus_boxes[lkey] = (list_page, lrect, "purple_fill")
                    links.append((list_page, lrect, e["page"], e["dest"], dkey, 2.6))
                    links.append((
                        e["page"], e["rect"], list_page,
                        (max(0.0, lrect[0] - 0.02), max(0.0, lrect[1] - 0.04)), lkey, 1.6,
                    ))
                else:
                    links.append((e["page"], e["rect"], e["page"], e["dest"], dkey, 2.6))

            # 左侧书签严格按：元件列表 → 柜子 → 柜内/柜外 → 文件夹（如有）→ 零部件 → [插头序号 → 点位序号]
            toc.append((1, i18n.tr("元件列表"), first_list, None, None))
            last_cab = last_mount = last_folder = last_part = last_plug = None
            for idx, e in enumerate(entries):
                dkey = f"d{idx}"
                if e["cab"] != last_cab:
                    toc.append((2, e["cab"], e["page"], e["dest"], None))
                    last_cab = e["cab"]
                    last_mount = last_folder = last_part = last_plug = None
                base_lvl = 2
                if e["mount"]:
                    base_lvl = 3
                    if e["mount"] != last_mount:
                        toc.append((3, e["mount"], e["page"], e["dest"], None))
                        last_mount = e["mount"]
                        last_folder = last_part = last_plug = None
                if e["folder"]:
                    folder_lvl = base_lvl + 1
                    if e["folder"] != last_folder:
                        toc.append((folder_lvl, e["folder"], e["page"], e["dest"], None))
                        last_folder = e["folder"]
                        last_part = last_plug = None
                    part_lvl = folder_lvl + 1
                else:
                    if last_folder is not None:
                        last_folder = None
                        last_part = last_plug = None
                    part_lvl = base_lvl + 1

                is_multi_or_term = e["variant"] in ("multipage", "terminal") or bool(e["pins"])
                if e["part"] != last_part:
                    toc.append((part_lvl, e["part"], e["page"], e["dest"], dkey))
                    last_part = e["part"]
                    last_plug = None

                if is_multi_or_term:
                    plug_lbl = e["plug"] or e["part"]
                    if plug_lbl != last_plug:
                        toc.append((part_lvl + 1, plug_lbl, e["page"], e["dest"], dkey))
                        last_plug = plug_lbl
                    pin_lbl = e["pins"] or e["tag"] or plug_lbl
                    toc.append((part_lvl + 2, pin_lbl, e["page"], e["dest"], dkey))
                elif e["conn_count"] > 1 and e["plug"]:
                    if e["plug"] != last_plug:
                        toc.append((part_lvl + 1, e["plug"], e["page"], e["dest"], dkey))
                        last_plug = e["plug"]
        return toc, links, focus_boxes

    def _draw_pdf_part_index(self, painter, writer, entries, first_page):
        """把元件条目按 柜子·柜内外 → 文件夹 → 零部件 → 插头序号 · 点位 分栏画成索引页。"""
        W, H = float(writer.width()), float(writer.height())
        margin = W * 0.03
        row_h = max(34.0, H / 68.0)
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(max(14, int(row_h * 0.58)))
        bold = QFont(font)
        bold.setBold(True)
        title_font = QFont(bold)
        title_font.setPixelSize(int(row_h * 0.95))
        ncols = 3 if W >= H else 2
        gap = margin * 0.6
        col_w = (W - 2 * margin - gap * (ncols - 1)) / ncols
        top = margin + row_h * 2.4
        rows_per_col = max(4, int((H - margin - top) // row_h))
        per_page = rows_per_col * ncols

        lines, last_group, last_folder, last_part = [], None, None, None
        for idx, e in enumerate(entries):
            if e["group"] != last_group:
                lines.append(("group", e["group"], "", None))
                last_group = e["group"]
                last_folder = last_part = None
            if e["folder"] != last_folder:
                if e["folder"]:
                    lines.append(("folder", f"[{e['folder']}]", "", None))
                last_folder = e["folder"]
                last_part = None
            if e["part"] != last_part:
                lines.append(("part", e["part"], "", None))
                last_part = e["part"]
            plug_lbl = e["plug"] or e["part"]
            pin_lbl = e["pins"] or e["tag"]
            if pin_lbl and pin_lbl != plug_lbl:
                item_text = f"{plug_lbl}  ·  {pin_lbl}"
            else:
                item_text = plug_lbl
            lines.append(("item", item_text, "", idx))

        rows = {}
        link_color = QColor("#1a56b8")
        painter.save()
        try:
            page_no = 0
            for start in range(0, len(lines), per_page):
                writer.newPage()
                painter.fillRect(QRectF(0, 0, W, H), QColor("#ffffff"))
                painter.setPen(QColor("#000000"))
                painter.setFont(title_font)
                painter.drawText(QRectF(margin, margin, W - 2 * margin, row_h * 1.4),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                 i18n.tr("元件列表") + f"  ({page_no + 1})")
                painter.setFont(font)
                painter.setPen(QColor("#666666"))
                painter.drawText(QRectF(margin, margin + row_h * 1.3, W - 2 * margin, row_h),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                 i18n.tr("点击条目定位到图纸（蓝框），点击图纸中的元件可返回本列表（紫底高亮）"))
                for k, (kind, text, right, idx) in enumerate(lines[start:start + per_page]):
                    col, r = divmod(k, rows_per_col)
                    x = margin + col * (col_w + gap)
                    y = top + r * row_h
                    rect = QRectF(x, y, col_w, row_h)
                    if kind == "group":
                        painter.fillRect(rect, QColor("#dce5f2"))
                        painter.setFont(bold)
                        painter.setPen(QColor("#111111"))
                    elif kind == "folder":
                        painter.fillRect(rect, QColor("#f2f5fa"))
                        painter.setFont(bold)
                        painter.setPen(QColor("#334155"))
                    elif kind == "part":
                        painter.setFont(bold)
                        painter.setPen(QColor("#222222"))
                    else:
                        painter.setFont(font)
                        painter.setPen(link_color)
                    indent = {"group": 0.0, "folder": row_h * 0.4, "part": row_h * 0.8, "item": row_h * 1.5}[kind]
                    fm = painter.fontMetrics()
                    avail = max(10.0, col_w - indent - row_h * 0.3)
                    painter.drawText(QRectF(x + indent, y, avail, row_h),
                                     int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                     fm.elidedText(text, Qt.TextElideMode.ElideRight, int(avail)))
                    if idx is not None:
                        painter.setPen(QPen(QColor("#d5dbe5"), 1))
                        painter.drawLine(QPointF(x + indent, y + row_h), QPointF(x + col_w, y + row_h))
                        rows[idx] = (first_page + page_no,
                                     (x / W, y / H, (x + col_w) / W, (y + row_h) / H))
                page_no += 1
        finally:
            painter.restore()
        return rows, page_no

    def action_export_dxf(self):
        """把原理图的矢量图元和文字按页并排写入 DXF。"""
        pages = [page for page in self.db.list_all_pages()
                 if page.get("folder_kind") != "parts_doc"
                 and page.get("folder_name") != PARTS_DOC_FOLDER
                 and page.get("name") != PARTS_DOC_FOLDER] if self.db else []
        if not pages or self.current_page_id is None:
            QMessageBox.information(self, "导出 DXF", "当前工程没有可导出的页面。")
            return
        if self._archive_view is not None:
            QMessageBox.information(self, "导出 DXF",
                                    "查阅正式版图纸时不能导出，请先关闭查阅。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 DXF", f"{self._project_file_stem()}_原理图.dxf", DXF_FILTER)
        if not path:
            return
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        self._save_current_page()
        from .production import schematic_dxf
        try:
            with ExportProgress(self, "导出 DXF") as progress:
                schematic_dxf(self, path, pages, progress)
        except Exception as exc:
            QMessageBox.warning(self, "导出 DXF", export_error_message(exc, path))
            return
        self.statusBar().showMessage(i18n.trf(
            "已导出 DXF（{n} 张图纸并排）：{path}",
            n=len(pages), path=path), 6000)

    def action_about(self):
        box = QMessageBox(self)
        box.setWindowTitle("关于 OrangeCircuit")
        box.setWindowIcon(logo_icon())
        box.setIconPixmap(logo_pixmap(64))
        box.setTextFormat(Qt.TextFormat.RichText)
        sub = theme.palette(theme.current())["sub"]
        box.setText(
            "<b style='font-size:14pt'>OrangeCircuit 橘子电气</b>"
            f"<span style='color:{sub}'>　v{APP_VERSION}</span><br>"
            f"<span style='color:{sub}'>国产电气原理图 · 线束图 · "
            "柜内布局设计软件</span><br><br>"
            "让电气设计像剥橘子一样轻松。OrangeCircuit 以清爽的界面、"
            "顺手的操作和开箱即用的设备库，帮助工程师把更多时间留给真正的设计。"
            "<br><br>"
            "<b>能做些什么</b><br>"
            "• 原理图：连续折线并线、跨页跨接、批量线号与自动交叉引用<br>"
            "• 设备库：通用库 + 项目库，符号与引脚支持图形化编辑和表格批量维护<br>"
            "• 柜内布局与开孔：柜体、隔板与自定义孔模板自由组合<br>"
            "• 线束图：插头图示、线束清单，PDF / DXF / Excel 一键导出<br>"
            "• 换机迁移：设置、设备库与孔模板打包成一个 .ozip，一步搬迁<br><br>"
            "本软件完全开源，禁止商用！ 人类文明基于传承，技术应该服务于大众而不是藏着掖着！"
            "<br><br>"
            "<b>作者：</b>老橘<br>"
            "<b>联系方式：</b>136117949@qq.com<br>"
            "<b>当前版本：</b>" + APP_VERSION)
        box.exec()

    def action_version(self):
        """帮助菜单 → 版本信息：当前版本、打包日期、检查更新。"""
        VersionInfoDialog(self).exec()

    def _startup_update_check(self):
        """启动时安静检查更新（可在版本信息里关闭）。"""
        if bool(QSettings().value("update/auto_check", True, type=bool)):
            auto_check_updates(self)

    def action_canvas_background(self):
        """兼容旧入口：统一打开设置中的“背景”页。"""
        return self.action_settings(page="背景")

    def _apply_background_settings(self, configs):
        """保存并立即应用全部页面背景设置。"""
        configs = configs if isinstance(configs, dict) else {}
        for mode, cfg in configs.items():
            if mode in canvas_background.MODES and isinstance(cfg, dict):
                canvas_background.save(mode, cfg)
        cover = configs.get("cover") or canvas_background.load("cover")
        self._welcome_bg = str(cover.get("path") or "")
        QSettings().setValue("ui/welcome_bg", self._welcome_bg)
        try:
            self.scene.reload_background()
        except (RuntimeError, AttributeError):
            pass
        page = self.center_stack.widget(0)
        if page is not None:
            page.update()
        for widget in QApplication.topLevelWidgets():
            if widget is self:
                continue
            reload_bg = getattr(widget, "_reload_background", None)
            if callable(reload_bg):
                try:
                    reload_bg()
                except (RuntimeError, AttributeError):
                    pass

    def _populate_drawing_language_menu(self):
        menu = self.drawing_language_menu
        menu.clear()
        if not self._project_is_open():
            return
        languages = drawing_languages.for_project(self.db)
        for name in languages.names:
            action = menu.addAction(name, lambda _checked=False, name=name: self._set_drawing_language(name))
            action.setCheckable(True)
            action.setChecked(name == languages.active)
        menu.addSeparator()
        menu.addAction(i18n.tr("新增图纸语言…"), self._add_drawing_language)
        menu.addAction(i18n.tr("多语言编辑…"), self._open_drawing_language_editor)

    def _open_drawing_language_editor(self):
        if not self._project_is_open():
            return
        from .drawing_language_editor import DrawingLanguageEditor
        editor = self.findChild(DrawingLanguageEditor)
        if editor is None:
            editor = DrawingLanguageEditor(self, drawing_languages.for_project(self.db))
        editor.show()
        editor.raise_()
        editor.activateWindow()

    def _set_drawing_language(self, name):
        if not self._project_is_open():
            return
        drawing_languages.for_project(self.db).select(name)
        self._refresh_drawing_language()

    def _refresh_drawing_language(self):
        self.scene.refresh_device_remarks()
        for item in self.scene.items():
            if isinstance(item, TextNoteItem):
                item.refresh_drawing_text()
            elif isinstance(item, WireItem):
                item._sync_annot_mark()
                item._sync_cross_marker()
            elif isinstance(item, CrossRefNoteItem):
                item.refresh_drawing_text()
        self.scene.update()
        if self._harness_win is not None:
            self._harness_win.refresh_drawing_language()
        self.view.viewport().update()

    def _add_drawing_language(self):
        if not self._project_is_open():
            return
        name, accepted = QInputDialog.getText(self, i18n.tr("新增图纸语言…"),
                                              i18n.tr("语言名称（例如 English 或 Deutsch）："))
        if accepted:
            try:
                drawing_languages.for_project(self.db).add(name)
            except ValueError as error:
                QMessageBox.warning(self, i18n.tr("多语言"), i18n.tr(str(error)))

    def _export_drawing_languages(self, *, dialog_parent=None, include_all=False):
        if not self._project_is_open():
            return
        parent = dialog_parent or self
        path, _ = QFileDialog.getSaveFileName(parent, i18n.tr("导出图纸文字表…"),
                                              f"{self._project_file_stem()}_多语言设置.xlsx",
                                              "Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        self._save_current_page()
        if self._harness_win is not None:
            self._harness_win._save_state()
        try:
            with ExportProgress(parent, "导出图纸文字表") as progress:
                check_export_target(path)
                pages = self.db.list_pages()
                folders = {folder["id"]: folder for folder in self.db.list_folders()}
                cabinets = {cabinet["id"]: cabinet["name"] for cabinet in self.db.list_cabinets()}
                page_cabinets = {
                    page["id"]: cabinets.get(self._page_cabinet_id(page, folders), "") for page in pages
                }
                count = drawing_languages.for_project(self.db).export_xlsx(
                    path, pages=pages, page_cabinets=page_cabinets,
                    include_all=include_all, report=progress.stage, run_bg=progress.write)
        except (ImportError, OSError, ValueError) as error:
            QMessageBox.warning(parent, i18n.tr("导出图纸文字表…"), export_error_message(error, path))
            return
        self.statusBar().showMessage(i18n.trf("已导出 {n} 条图纸文字", n=count), 4000)

    def _import_drawing_languages(self, *, dialog_parent=None):
        from zipfile import BadZipFile

        if not self._project_is_open():
            return
        parent = dialog_parent or self
        path, _ = QFileDialog.getOpenFileName(
            parent, i18n.tr("导入图纸文字表…"),
            project_import_location(self.db, "多语言设置.xlsx"), "Excel (*.xlsx)")
        if not path:
            return
        self._save_current_page()
        languages = drawing_languages.for_project(self.db)
        try:
            count = languages.import_xlsx(path)
        except (BadZipFile, ImportError, OSError, ValueError) as error:
            QMessageBox.warning(parent, i18n.tr("多语言"), i18n.tr(str(error)))
            return
        self._refresh_drawing_language()
        self._populate_drawing_language_menu()
        QMessageBox.information(
            parent, i18n.tr("多语言"),
            i18n.trf("已导入 {n} 条译文。当前图纸语言为 {language}。",
                     n=count, language=languages.active))

    def action_settings(self, page=None, *, dialog_parent=None):
        """设置窗口：程序底色、图纸显示、快捷键，确定后立即生效并持久化。"""
        # 已移除入口（解除连接 / 打印…）的旧快捷键键位：一次性清理
        _s = QSettings()
        for _stale in ("harness/shortcut_disconnect", "harness/shortcut_print"):
            if _s.contains(_stale):
                _s.remove(_stale)
        dlg = SettingsDialog(
            self._theme_key, self.shortcuts,
            find_dim_pct=round((1.0 - self.scene.find_dim_opacity) * 100),
            find_object_dim_pct=round((1.0 - self.scene.find_object_dim_opacity) * 100),
            pin_color=self.scene.pin_color_default,
            pin_connected=self.scene.pin_color_connected,
            divider_color=self.scene.divider_color,
            wire_color=self.scene.default_wire["color"],
            icon_margin=self._parts_icon_margin,
            tree_indent=self._parts_indent,
            welcome_bg=self._welcome_bg,
            font_size=self._font_size,
            language=i18n.lang(),
            share_url=saved_share_url(),
            share_auto_login=bool(QSettings().value("devlib/auto_login", False, type=bool)),
            gallery_dir=configured_gallery_dir(),
            db=self.db, parent=dialog_parent or self, start_page=page)
        # 主题一键切换：点选单选按钮就即时预览，取消时恢复原来的配色
        _old_theme = self._theme_key
        old_backgrounds = dlg.result_backgrounds()
        old_annotation = (dlg.result_annot_side(), dlg.result_annot_style())
        old_harness = (dlg.result_harness(), dlg.result_title_color(),
                       dlg.result_harness_draw_shortcut(), dlg.result_harness_shortcuts(),
                       dlg.result_annotation_styles())
        for _key, _rb in getattr(dlg, "_theme_radios", {}).items():
            _rb.toggled.connect(
                lambda checked, k=_key: self._apply_theme(k, persist=False)
                if checked else None)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        if not accepted and not dlg.was_imported() and self._theme_key != _old_theme:
            self._apply_theme(_old_theme, persist=False)
        if dlg.was_imported():
            # 整体导入已直接写入配置与设备库：放弃本窗口控件的旧值，按新配置重载
            dlg.deleteLater()
            self._reload_after_config_import()
            if accepted:
                self.statusBar().showMessage(
                    i18n.tr("配置包已导入并应用"), 4000)
            return accepted
        if not accepted:
            dlg.deleteLater()
            return False
        category_edits = dlg.category_language_table.edits()
        category_presentation.save_names(category_edits)
        _s.setValue(STYLE_KEY, {"family": dlg.cb_remark_font.currentFont().family(),
                               "size": dlg.sp_remark_size.value(),
                               "color": dlg.btn_remark_color._color,
                               "max_dist": dlg.sp_remark_distance.value()})
        blocks = [item for item in self.scene.items() if isinstance(item, CrossBlockItem)
                  and item.element.get("show_pin_remarks")]
        for block in blocks:
            block.prepareGeometryChange()
        _s.setValue(CROSS_TABLE_STYLE_KEY, {"family": dlg.cross_table_font.currentFont().family(),
                                           **{key: field.value() for key, field in dlg.cross_table_fields.items()}})
        for block in blocks:
            block.update()
        self.scene.refresh_device_remarks()
        dim_size = dlg.sp_cabinet_dim_size.value()
        snap_size = dlg.sp_hole_dim_snap.value()
        snap_size_changed = snap_size != dimension_snap_size()
        if snap_size_changed:
            QSettings().setValue(DIMENSION_SNAP_SIZE_KEY, snap_size)
        if dim_size != default_dimension_size(db=self.db):
            save_default_dimension_size(dim_size, db=self.db)
            self._refresh_cabinet_dimension_styles()
        elif snap_size_changed and self._hole_win is not None:
            self._hole_win.canvas.refresh_dimension_style()
        for kind, editor in dlg.cabinet_name_editors.items():
            style = editor.values()
            if style == editor.initial_values:
                continue
            save_default_name_style(kind, style, db=self.db)
            if kind == "hole" and self._hole_win is not None:
                self._hole_win.refresh_annotations()
            if kind == "layout" and self._layout_win is not None:
                self._layout_win.refresh_name_styles()
        # 图库目录：保存后立即重新扫描；已打开的图库窗口同步切换
        if dlg.result_gallery_dir() != configured_gallery_dir():
            set_gallery_dir(dlg.result_gallery_dir())
            reset_gallery()
            _gdlg = getattr(self, "_gallery_dialog", None)
            try:
                if _gdlg is not None and _gdlg.isVisible():
                    _gdlg.reload_library()
            except RuntimeError:
                self._gallery_dialog = None
        # 共享设备库：地址写入旧配置键 devlib/share_url，老配置自动沿用
        QSettings().setValue("devlib/share_url", dlg.result_share_url())
        QSettings().setValue("devlib/auto_login", dlg.result_share_auto_login())
        shortcuts = dlg.result_shortcuts()
        shortcuts_changed = shortcuts != self.shortcuts
        if shortcuts_changed:
            self.shortcuts = shortcuts
            self._save_shortcuts()
        divider_color, wire_color = dlg.result_drawing_colors()
        canvas_settings = (dlg.result_find_dim(), dlg.result_pin_color(),
                           dlg.result_pin_connected(), divider_color, dlg.sp_find_object_dim.value())
        if canvas_settings != (round((1.0 - self.scene.find_dim_opacity) * 100),
                               self.scene.pin_color_default, self.scene.pin_color_connected,
                               self.scene.divider_color,
                               round((1.0 - self.scene.find_object_dim_opacity) * 100)):
            self._set_canvas_settings(*canvas_settings)
        if wire_color != self.scene.default_wire["color"]:
            self.scene.default_wire["color"] = wire_color
            self._save_default_wire_style()
            self._sync_wire_toolbar_from_defaults()
        parts_settings = (dlg.result_icon_margin(), dlg.result_tree_indent())
        if parts_settings != (self._parts_icon_margin, self._parts_indent):
            self._set_parts_view_settings(*parts_settings)
        if dlg.chk_work_timer.isChecked() != self._work_timer_enabled:
            self._set_work_timer_enabled(dlg.chk_work_timer.isChecked())
        backgrounds = dlg.result_backgrounds()
        if backgrounds != old_backgrounds:
            self._apply_background_settings(backgrounds)
        if dlg.result_font_size() != self._font_size:
            self._apply_font_size(dlg.result_font_size())
        save_wire_color_texts(dlg.result_wire_colors())
        # 线标默认位置：立即按新方向重排未手动拖过的线标
        vert_side, horiz_side = dlg.result_annot_side()
        style = dlg.result_annot_style()
        if ((vert_side, horiz_side), style) != old_annotation:
            for key, value in ((ANNOT_VERT_SIDE_KEY, vert_side), (ANNOT_HORIZ_SIDE_KEY, horiz_side),
                               (ANNOT_FONT_FAMILY_KEY, style["font_family"]),
                               (ANNOT_TEXT_FORMAT_KEY, style["formatting"]),
                               (ANNOT_FONT_SIZE_KEY, style["font_size"]),
                               (ANNOT_TEXT_COLOR_KEY, style["text_color"]),
                               (ANNOT_SLASH_COLOR_KEY, style["slash_color"]),
                               (ANNOT_MAX_DIST_KEY, style["max_dist"])):
                _s.setValue(key, value)
            for it in self.scene.items():
                if isinstance(it, WireItem):
                    try:
                        it.refresh()
                    except RuntimeError:
                        pass
            self.scene.update()
        new_harness = (dlg.result_harness(), dlg.result_title_color(),
                       dlg.result_harness_draw_shortcut(), dlg.result_harness_shortcuts(),
                       dlg.result_annotation_styles())
        harness_changed = new_harness != old_harness
        if harness_changed:
            dimensions, title_color, draw_shortcut, key_sequences, annotations = new_harness
            for key, value in dimensions.items():
                harness_config.set_num(key, value)
            harness_config.set_text("title_text_color", title_color)
            harness_config.set_text("draw_shortcut", draw_shortcut)
            for action, seq in key_sequences.items():
                harness_config.set_harness_shortcut(action, seq)
            for kind, style in annotations.items():
                harness_config.set_annotation_style(kind, **style)
        if dlg.result_reset_layout():
            self._reset_window_layout()
        brightness = dlg.sp_paper_brightness.value()
        if brightness != theme.paper_brightness():
            theme.set_paper_brightness(brightness)
            self.scene.update()
            for window in QApplication.topLevelWidgets():
                if window.isVisible():
                    if isinstance(window, HarnessWindow):
                        window.canvas.update()
                    for view in window.findChildren(QGraphicsView):
                        view.viewport().update()
        # 主题已随单选按钮即时预览，关闭时仅保存。
        if dlg.result_theme() != _old_theme:
            theme.save_key(dlg.result_theme())
        # 界面语言：切换后立即生效（菜单、按钮、面板、对话框统一重译）
        new_lang = dlg.result_language()
        language_changed = new_lang != i18n.lang()
        if language_changed:
            i18n.set_lang(new_lang)
            QSettings().setValue("ui/language", new_lang)
            i18n.retranslate_all()
            for widget in QApplication.allWidgets():
                if isinstance(widget, work_timer.WorkTimerLabel):
                    widget.refresh()
            try:
                self.refresh_device_list()
                self.page_tree.reload()
                self._refresh_cross_ref_tree()
                self._refresh_wire_nav()
            except (RuntimeError, AttributeError):
                pass
        if language_changed or category_edits:
            self._refresh_category_presentation()
        # 工具栏提示里拼有快捷键与动态文案，语言切换后重新生成
        if shortcuts_changed or language_changed:
            self._apply_shortcuts()
        if language_changed:
            self._update_title()
        self.statusBar().showMessage(i18n.tr("设置已保存"), 3000)
        # 线束图设置即时生效：刷新所有已打开的线束图窗口
        if harness_changed:
            for w in QApplication.topLevelWidgets():
                if not isinstance(w, HarnessWindow) or not w.isVisible():
                    continue
                try:
                    w.apply_harness_settings()
                except (RuntimeError, AttributeError):
                    pass
        dlg.deleteLater()
        return True

    def open_harness_settings(self):
        """线束图窗口的“设置…”按钮 → 直接定位到线束图设置页并应用。"""
        return self.action_settings(page="线束图")

    def open_cabinet_settings(self):
        return self.action_settings(page="开孔与布局图")

    def _refresh_cabinet_dimension_styles(self):
        for window in (self._hole_win, self._layout_win):
            if window is not None:
                window.canvas.refresh_dimension_style()

    def _set_welcome_bg(self, path):
        """兼容旧配置：把起始页图片写入统一 cover 背景配置。"""
        self._welcome_bg = str(path or "")
        QSettings().setValue("ui/welcome_bg", self._welcome_bg)
        cfg = canvas_background.load("cover")
        cfg["path"] = self._welcome_bg
        canvas_background.save("cover", cfg)
        page = self.center_stack.widget(0)
        if page is not None:
            page.update()

    def _reload_after_config_import(self):
        """整体导入后：按 QSettings 里的新配置刷新主界面、设备库与线束窗口。"""
        s = QSettings()
        category_presentation.reset_cache()
        category_icons.preferences.cache_clear()
        category_icons.custom_icons.cache_clear()
        self._apply_theme(theme.load_key(), persist=False)
        try:
            font_size = int(s.value("ui/font_size", 10))
        except (TypeError, ValueError):
            font_size = 10
        self._apply_font_size(font_size, persist=False)
        lang = str(s.value("ui/language", "zh") or "zh")
        if lang != i18n.lang():
            i18n.set_lang(lang)
        i18n.retranslate_all()
        self._load_canvas_settings()
        self._set_parts_view_settings(s.value("ui/parts_icon_margin", 10),
                                      s.value(_SIDEBAR_TREE_INDENT_KEY, SIDEBAR_INDENT),
                                      persist=False)
        self._set_work_timer_enabled(s.value(work_timer.ENABLED_KEY, True, type=bool),
                                     persist=False)
        self._set_welcome_bg(str(s.value("ui/welcome_bg", "") or ""))
        self._apply_background_settings({
            mode: canvas_background.load(mode) for mode in canvas_background.MODES})
        if self._hole_win is not None:
            self._hole_win.refresh_annotations()
        if self._layout_win is not None:
            self._layout_win.refresh_name_styles()
        self._refresh_cabinet_dimension_styles()
        self.shortcuts = self._load_shortcuts()
        self._apply_shortcuts()
        self.device_cache.clear()
        self.lib_panel.restore_view_settings()
        self._restore_default_wire_style()
        self._sync_wire_toolbar_from_defaults()
        self.lib_panel.refresh()
        self._refresh_category_presentation()
        try:
            self.page_tree.reload()
            self._refresh_cross_ref_tree()
            self._refresh_wire_nav()
        except (RuntimeError, AttributeError):
            pass
        for w in QApplication.topLevelWidgets():
            if isinstance(w, HarnessWindow) and w.isVisible():
                try:
                    w.apply_harness_settings()
                except (RuntimeError, AttributeError):
                    pass
        self._update_title()
        self.statusBar().showMessage(i18n.tr("已按导入的配置刷新"), 4000)

    def _load_canvas_settings(self):
        """启动时读取图纸显示设置（查找减淡 / 端子点颜色）并注入画布。"""
        s = QSettings()
        try:
            dim_pct = int(s.value("ui/find_dim_pct", 70))
        except (TypeError, ValueError):
            dim_pct = 70
        try:
            object_dim_pct = int(s.value("ui/find_object_dim_pct", 55))
        except (TypeError, ValueError):
            object_dim_pct = dim_pct
        self._set_canvas_settings(dim_pct,
                                  str(s.value("ui/pin_color", "#d32f2f")),
                                  str(s.value("ui/pin_color_connected", "#2e7d32")),
                                  str(s.value("ui/divider_color", DEFAULT_DIVIDER_COLOR)),
                                  object_dim_pct, persist=False)

    def _set_canvas_settings(self, find_dim_pct, pin_color, pin_connected, divider_color,
                             find_object_dim_pct, *, persist=True):
        """应用查找减淡、端子点颜色和分界线颜色。"""
        pct = max(0, min(100, int(find_dim_pct)))
        self.scene.find_dim_opacity = (100 - pct) / 100.0
        object_pct = max(0, min(100, int(find_object_dim_pct)))
        self.scene.find_object_dim_opacity = (100 - object_pct) / 100.0
        self.scene.pin_color_default = pin_color or "#d32f2f"
        self.scene.pin_color_connected = pin_connected or "#2e7d32"
        color = QColor(divider_color)
        self.scene.divider_color = color_to_str(color) if color.isValid() else DEFAULT_DIVIDER_COLOR
        if persist:
            s = QSettings()
            s.setValue("ui/find_dim_pct", pct)
            s.setValue("ui/find_object_dim_pct", object_pct)
            s.setValue("ui/pin_color", self.scene.pin_color_default)
            s.setValue("ui/pin_color_connected", self.scene.pin_color_connected)
            s.setValue("ui/divider_color", self.scene.divider_color)
        # 立即重放当前查找高亮（透明度按新设置）并重绘点位颜色
        if self._find_highlight:
            self._apply_page_find_highlight(self.current_page_id)
        self.scene.update()

    @staticmethod
    def _load_shortcuts():
        """读取通用快捷键；键存在但值为空串 = 用户已清除（保持空绑定）。"""
        out = dict(DEFAULT_SHORTCUTS)
        s = QSettings()
        for key, default in DEFAULT_SHORTCUTS.items():
            if s.contains(f"shortcuts/{key}"):
                out[key] = str(s.value(f"shortcuts/{key}") or "")
            else:
                out[key] = default
        repeat = QKeySequence(out["repeat_connect"])
        if not repeat.isEmpty() and (repeat[0] == QKeySequence("Ctrl+C")[0]
                                     or any(out["repeat_connect"] == value
                                            for key, value in out.items() if key != "repeat_connect")):
            out["repeat_connect"] = ""
        return out

    def _save_shortcuts(self):
        s = QSettings()
        for key, val in self.shortcuts.items():
            s.setValue(f"shortcuts/{key}", val)

    def _register_tool_shortcuts(self):
        """从操作栏复用按钮及子命令；禁用状态与点击图标保持一致。"""
        buttons = self._tool_shortcut_buttons
        buttons["wire_color"] = self.btn_wire_color
        commands = {key: (button, button.click) for key, button in buttons.items()}
        commands.update({
            "line_ortho": (self.btn_line, lambda: self._select_line_mode("line")),
            "line_diagonal": (self.btn_line, lambda: self._select_line_mode("line_diagonal")),
            "crossref": (self.btn_cross, lambda: self._enter_cross_mode("crossref", from_menu=True)),
            "crossblock": (self.btn_cross, lambda: self._enter_cross_mode("crossblock", from_menu=True)),
            "branch_annot": (self.btn_annot, lambda: self._enter_annot_mode("branch", from_menu=True)),
            "auto_annot": (self.btn_annot, lambda: self._enter_annot_mode("auto", from_menu=True)),
            "wire_break": (self.btn_wire_join, lambda: self._enter_wire_join_mode("break", from_menu=True)),
            "wire_glue": (self.btn_wire_join, lambda: self._enter_wire_join_mode("glue", from_menu=True)),
            "find_part": (self.btn_find, lambda: self._find_component_dialog("part")),
            "find_wire": (self.btn_find, lambda: self._find_component_dialog("wire")),
            "find_unmarked": (self.btn_find, self._find_unannotated_wires),
            "lock": (self.btn_position_lock, lambda: self._set_selected_position_lock(True)),
            "unlock": (self.btn_position_lock, lambda: self._set_selected_position_lock(False)),
            "wire_width": (self.cb_wire_width, self.cb_wire_width.showPopup),
            "wire_type": (self.cb_wire_type, self.cb_wire_type.showPopup),
            "wire_spacing": (self.ed_wire_spacing, self._focus_wire_spacing),
        })
        self._tool_shortcut_actions = {}
        for key, label in TOOL_SHORTCUTS.items():
            owner, run = commands[key]
            act = QAction(i18n.tr(label), self)
            act.triggered.connect(lambda checked=False, w=owner, fn=run: fn() if w.isEnabled() else None)
            self.addAction(act)
            self._tool_shortcut_actions[key] = act

    def _focus_wire_spacing(self):
        self.ed_wire_spacing.setFocus()
        self.ed_wire_spacing.selectAll()

    def _apply_shortcuts(self):
        """把所有可配置快捷键应用到对应的按钮 / QAction（选择模式固定为 Esc）。"""
        ks = {k: QKeySequence(self.shortcuts.get(k, DEFAULT_SHORTCUTS.get(k, "")))
              for k in DEFAULT_SHORTCUTS}
        # 撤销 / 重做：重做额外保留 Ctrl+Shift+Z（若用户把主键设成同值则去重）
        self.act_undo.setShortcut(ks["undo"])
        redo_keys = [ks["redo"]]
        alt_redo = QKeySequence("Ctrl+Shift+Z")
        # 用户清除重做（空绑定）时不再保留备用键，保证“清空”是真的无绑定
        if (not ks["redo"].isEmpty()
                and alt_redo.toString() not in {s.toString() for s in redo_keys}):
            redo_keys.append(alt_redo)
        self.act_redo.setShortcuts([s for s in redo_keys if not s.isEmpty()])
        self.btn_line.setShortcut(ks["line"])
        self.act_repeat_connect.setShortcut(ks["repeat_connect"])
        self.btn_cross.setShortcut(ks["cross"])
        self.btn_find.setShortcut(ks["find"])
        self.act_break_wire.setShortcut(ks["break_wire"])
        self.act_delete.setShortcut(ks["delete"])
        self.act_rotate.setShortcut(ks["rotate"])
        self.act_zoom_in.setShortcut(ks["zoom_in"])
        self.act_zoom_out.setShortcut(ks["zoom_out"])
        self.act_fit.setShortcut(ks["fit"])
        if not hasattr(self, "_tool_shortcut_actions"):
            self._register_tool_shortcuts()
        for key, action in self._tool_shortcut_actions.items():
            action.setShortcut(ks[key])
        # 悬停提示同步显示当前快捷键
        tips = {
            "line": ("画线", self.btn_line,
                     i18n.tr("点图标画线，点右侧小三角选择正交画线或两点斜线。")),
            "repeat_connect": ("重复连接", self.btn_repeat_connect,
                               "可先选样板导线，或进入后点选导线并按 Enter。Esc 退出"),
            "cross": ("跨接", self.btn_cross,
                      "点图标切换跨接点模式，点底部小三角选择跨接点 / 跨接块；再点一下退出"),
            "find": ("查找", self.btn_find, "先进入查找模式，再点一根导线弹出查找窗口；再点一下退出"),
            "break_wire": ("打断当前线束", None,
                           "与画线模式按 Enter 相同：结束当前导线，仍留在画线模式"),
            "delete": ("删除所选", None, ""),
            "rotate": ("右旋 90°", None,
                       "把选中的零部件顺时针旋转 90 度；选中交叉圆弧时只切换圆弧方向"),
            "zoom_in": ("放大", None, ""),
            "zoom_out": ("缩小", None, ""),
            "fit": ("适应窗口", None, ""),
        }
        for key, (label, widget, extra) in tips.items():
            shortcut = self.shortcuts.get(key, "")
            label = i18n.tr(label)
            if shortcut:
                text = i18n.trf("{label}（{shortcut}）", label=label, shortcut=shortcut)
            else:
                text = label
            if extra:
                text += i18n.trf("：{extra}", extra=i18n.tr(extra))
            if widget is not None:
                widget.setToolTip(text)
        for b, label in getattr(self, "_action_buttons", []):
            key = {"删除所选": "delete", "放大": "zoom_in",
                   "缩小": "zoom_out", "适应窗口": "fit"}.get(label)
            if key:
                b.setToolTip(i18n.trf("{label}（{shortcut}）", label=i18n.tr(label),
                                      shortcut=self.shortcuts.get(key, "")))
        # 旋转按钮的提示
        for b, kind in getattr(self, "_icon_buttons", []):
            if kind == "rotate":
                b.setToolTip(i18n.trf("右旋 90°（{shortcut}）",
                                      shortcut=self.shortcuts.get("rotate", "")))
        if hasattr(self, "_sync_undo_buttons"):
            self._sync_undo_buttons()

    def _refresh_navigation_icons(self):
        category_icons.refresh_tree(self.device_list)
        category_icons.refresh_tree(self.page_tree)
        if self._find_win is not None:
            category_icons.refresh_tree(self._find_win.page_tree)

    def _apply_theme(self, key, persist=True):
        """切换整个程序的主题配色（六套，仅屏幕显示，不影响导出）。

        key 兼容旧调用：True/False → black/white，或旧的 "dark"/"light"。
        """
        if isinstance(key, bool):
            key = "black" if key else "white"
        key = theme.normalize(key)
        self._theme_key = key
        self._dark = theme.is_dark(key)
        theme.apply_app(key)
        self._refresh_navigation_icons()
        for buttons in (self._parts_browse_buttons, self._wire_browse_buttons):
            for kind, button in buttons.items():
                button.setIcon(self._tool_icon(kind))
        self.lib_panel.refresh_icons()
        if persist:
            theme.save_key(key)
        # 同一帧内对整棵控件树做样式往返，左侧标签/导航立即换色
        theme.repolish_all(self)
        # 图纸底色跟随主题：深色主题下线条/文字自动反相为浅色
        from . import canvas as canvas_mod
        canvas_mod.DARK_CANVAS = theme.CANVAS[key]["dark"]
        if getattr(self, "_find_win", None) is not None:
            self._find_win.wire_color_legend.refresh_colors(canvas_mod.DARK_CANVAS)
        self.scene.refresh_remark_ink()
        # 重绘工具栏图标与模式按钮（选中浅红 / 未选中跟随底色）
        if hasattr(self, "_icon_buttons"):
            self._refresh_tool_icons()
            self._style_icon_buttons()
        if hasattr(self, "schematic_export_toolbar"):
            for button in self.schematic_export_toolbar.findChildren(QToolButton):
                if button.parentWidget().objectName() == "schematicExportGroup":
                    theme.style_export_button(button)
        if hasattr(self, "btn_line"):
            mode = self.scene.mode
            kind = ((self._terminal_place_state or {}).get("kind")
                    if mode == "terminal_place" else None)
            self._style_mode_btns(mode in WIRE_DRAW_MODES, mode in ("crossref", "crossblock"),
                                  mode == "find", mode == "text",
                                  mode == "rect", mode == "ellipse", mode == "annotate",
                                  mode == "terminal_place" and kind == "terminal",
                                  mode == "terminal_place" and kind == "cabinet",
                                  mode == "arrow", mode == "branch_annot",
                                  mode in ("wire_break", "wire_glue"))
        # 图纸 / 图框 / 线束 / 点位颜色全部按新底色重绘；设备库与元件列表同步刷新图标
        self.scene.update()
        self.view.viewport().update()
        if hasattr(self, "_sync_wire_toolbar_from_defaults"):
            self._sync_wire_toolbar_from_defaults()
        if hasattr(self, "lib_panel"):
            self.lib_panel.refresh()
        if hasattr(self, "device_list"):
            self.refresh_device_list()
        # 起始页配色跟随底色，并重绘渐变背景
        if hasattr(self, "_welcome_card"):
            self._style_welcome()
            w0 = self.center_stack.widget(0)
            if w0 is not None:
                w0.update()
        # 右下角计时文字立即跟随新主题（不等下一秒刷新）
        if getattr(self, "work_timer_label", None) is not None:
            self.work_timer_label.refresh()
        # 已打开的线束图 / 孔位图 / 柜内布局窗口同步换色（含画布重绘）
        theme.refresh_open_windows(key)

    def _on_library_changed(self):
        self.db.snapshot_project_devices()
        # 设备库（符号/图标/引脚）变更后立即全局生效：清两级缓存、刷新元件列表并重载当前页
        self.device_cache.clear()
        self.part_cache.clear()
        self.lib_panel.refresh()
        for dialog in self.findChildren(DeviceLibraryDialog):
            if dialog.isVisible() and dialog.db is self.db:
                dialog.refresh_if_device_removed()
                dialog.refresh_called_device_labels()
        if self._layout_win is not None and self._layout_win.db is self.db:
            self._layout_win.refresh_devices(graphics_changed=True)
            self._layout_win.reload()
        self._sync_divider_button()
        self._refresh_part_views()

    def _refresh_part_views(self, drawing=None):
        """后台同步元件列表和当前图纸，保留主窗口和导航的当前位置。"""
        if self.current_page_id is not None and self._archive_view is None:
            state = self.scene.page_state()
            source = drawing if drawing is not None else state
            self.scene.load_elements(source["elements"], self._resolve_part, source["wires"])
            self.scene.select_uids(state["selected"])
            if self._prune_dangling_xref_notes():
                self._save_current_page()
            if self._find_win is not None:
                self._find_win.sync_page(self.current_page_id)
        self._refresh_timer.stop()
        self._flush_scene_refresh(elements_changed=True)

    def _confirm_discard(self):
        if self.db.path is None:
            # 只看工程自身内容：通用设备库是全局共享的，不算未保存工程
            has = (bool(self.db.list_devices("", scope="project"))
                   or bool(self.db.list_folders()))
            if not has:
                return True
            r = QMessageBox.question(
                self, "未保存的工程",
                "当前工程尚未保存到文件，是否另存？",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel)
            if r == QMessageBox.StandardButton.Save:
                return self.action_save_as()
            if r == QMessageBox.StandardButton.Cancel:
                return False
        return True

    def closeEvent(self, event):
        if not self._confirm_discard():
            event.ignore()
            return
        self._finish_project_timer()
        QSettings().setValue("ui/main_window_geometry", self.saveGeometry())
        # 退出前保存面板宽度与列宽，避免重启后恢复默认
        self._save_ui_layout()
        self._save_toolbar_state()
        self._save_toolbar_order()
        self._save_device_cols()
        self.recovery.release()
        event.accept()
