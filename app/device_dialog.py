"""设备库管理对话框与元件选择对话框。"""
import json
import os

from PySide6.QtCore import (QByteArray, QPointF, QRectF, QSettings, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import QBrush, QColor, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
                               QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QLineEdit)

from .db import (CATEGORIES, CATEGORY_NAMES, SYMBOL_VARIANTS,
                 resolve_variant)
from .canvas import compute_pin_layout
from .symbol_editor import SymbolEditorDialog, decode_symbol
from . import i18n

# 柜内布局图以“保留文件名前缀 + 原文件名”的形式存进附件表，
# 这样导出/导入设备库时布局图会跟附件一起往返，无需额外的数据结构。
LAYOUT_ATT_PREFIX = "__cabinet_layout__"


def _image_filter():
    """图片选择过滤器：按 Qt 实际支持的格式动态生成（PNG/JPG/BMP/GIF/WEBP/TIFF/SVG…）。"""
    exts = []
    for fmt in QImageReader.supportedImageFormats():
        e = bytes(fmt).decode("ascii", "ignore")
        if e and e not in exts:
            exts.append(e)
    for e in ("svg", "svgz"):
        if e not in exts:
            exts.append(e)
    pats = " ".join(f"*.{e}" for e in exts)
    return i18n.trf("图片 ({pats});;所有文件 (*.*)", pats=pats)


def _polish_table(table):
    """插头 / 引脚 / 符号表格统一外观：网格线、交替行、隐藏行号、行高适中、表头左对齐。"""
    table.setAlternatingRowColors(True)
    table.setShowGrid(True)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(28)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


def _load_image_data(data):
    """把图片字节加载成 QPixmap；位图失败时按 SVG 矢量图渲染（支持各种图片类型）。"""
    if not data:
        return QPixmap()
    pm = QPixmap()
    if pm.loadFromData(data):
        return pm
    try:
        from PySide6.QtSvg import QSvgRenderer
    except Exception:
        return QPixmap()
    renderer = QSvgRenderer(QByteArray(data))
    if not renderer.isValid():
        return QPixmap()
    size = renderer.defaultSize()
    if not size.isValid() or size.isEmpty():
        size = QSize(800, 600)
    pm = QPixmap(size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    renderer.render(p)
    p.end()
    return pm


class _ZoomPanImage(QWidget):
    """可滚轮缩放 / 左键拖动平移的图片视图（线束端插头图示）。

    - 鼠标滚轮以指针位置为中心缩放；
    - 按住左键拖动平移；
    - 双击恢复自适应显示；
    - 无图时居中显示占位文字。
    """

    MIN_SCALE = 0.05
    MAX_SCALE = 20.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pm = QPixmap()
        self._text = ""
        self._scale = 1.0
        self._offset = QPointF(0.0, 0.0)
        self._press_pos = None
        self._press_off = QPointF(0.0, 0.0)
        self.setMinimumSize(220, 130)
        self.setStyleSheet("border:1px solid #bdbdbd; background:#fafafa;")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(i18n.tr("鼠标滚轮缩放；按住左键拖动平移；双击恢复自适应"))

    # ---------- 数据 ----------
    def set_pixmap(self, pm):
        self._pm = QPixmap(pm) if pm is not None else QPixmap()
        self.update()

    def pixmap(self):
        return self._pm

    def set_text(self, text):
        self._text = str(text or "")
        self.update()

    def fit_to_view(self):
        """按图片自身尺寸自适应当前控件大小。"""
        if self._pm.isNull():
            self._scale = 1.0
            self._offset = QPointF(0.0, 0.0)
            return
        w = max(1, self.width() - 8)
        h = max(1, self.height() - 8)
        self._scale = min(w / float(self._pm.width()), h / float(self._pm.height()))
        self._scale = min(self.MAX_SCALE, max(self.MIN_SCALE, self._scale))
        self._offset = QPointF(0.0, 0.0)
        self.update()

    def set_display_size(self, w, h):
        """按指定显示宽高缩放（宽/高输入框），图片仍居中。"""
        if self._pm.isNull():
            return
        sc = min(max(1.0, float(w)) / self._pm.width(),
                 max(1.0, float(h)) / self._pm.height())
        self._scale = min(self.MAX_SCALE, max(self.MIN_SCALE, sc))
        self._offset = QPointF(0.0, 0.0)
        self.update()

    def display_size(self):
        if self._pm.isNull():
            return QSize(0, 0)
        return QSize(int(round(self._pm.width() * self._scale)),
                     int(round(self._pm.height() * self._scale)))

    # ---------- 绘制 ----------
    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#fafafa"))
        if self._pm.isNull():
            p.setPen(QPen(QColor("#757575")))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)
            p.end()
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w = self._pm.width() * self._scale
        h = self._pm.height() * self._scale
        cx = self.width() / 2.0 + self._offset.x()
        cy = self.height() / 2.0 + self._offset.y()
        p.drawPixmap(QRectF(cx - w / 2.0, cy - h / 2.0, w, h),
                     self._pm, QRectF(self._pm.rect()))
        p.end()

    # ---------- 缩放 / 平移 ----------
    def wheelEvent(self, event):
        if self._pm.isNull():
            super().wheelEvent(event)
            return
        step = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        ns = min(self.MAX_SCALE, max(self.MIN_SCALE, self._scale * step))
        k = ns / self._scale
        pos = event.position()
        relx = pos.x() - self.width() / 2.0
        rely = pos.y() - self.height() / 2.0
        # 以指针下的图片点为锚：缩放后该点在屏幕上保持不动
        self._offset = QPointF(relx * (1.0 - k) + self._offset.x() * k,
                               rely * (1.0 - k) + self._offset.y() * k)
        self._scale = ns
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self._pm.isNull():
            self._press_pos = event.position()
            self._press_off = QPointF(self._offset)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            d = event.position() - self._press_pos
            self._offset = QPointF(self._press_off.x() + d.x(),
                                   self._press_off.y() + d.y())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._press_pos is not None:
            self._press_pos = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if not self._pm.isNull():
            self.fit_to_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event):
        old = event.oldSize()
        super().resizeEvent(event)
        if not self._pm.isNull() and (not old.isValid() or old.width() <= 0):
            self.fit_to_view()


def _term_seq_value(conn):
    """端子排“端子序号”的显示值：与图纸 _terminal_seq 规则一致（型号优先，否则插头序号）。

    允许序号包含空格，原样返回，不做 strip / 重排。
    """
    import re as _re
    model = str(conn.get("model") or "")
    if _re.fullmatch(r"\s*\d+(?:\s*-\s*\d+)?\s*", model):
        return model
    return str(conn.get("plug_no") or model or "1")


def _device_text(d):
    text = f"[{i18n.tr(CATEGORY_NAMES.get(d['category'], d['category']))}] {d['name']}"
    if d["part_number"]:
        text += f"   ({d['part_number']})"
    return text


def _populate_category_combo(combo, current_key=None):
    """按模块级 CATEGORIES 重建元件类型下拉（含用户自定义类型）。"""
    combo.blockSignals(True)
    combo.clear()
    for key, label in CATEGORIES:
        combo.addItem(label, key)
    combo.blockSignals(False)
    if current_key is not None:
        combo.setCurrentIndex(max(0, combo.findData(current_key)))


def _prompt_new_category(parent, db, combo):
    """弹出输入框新建设备类型并选中；返回新类型 key。"""
    text, ok = QInputDialog.getText(parent, i18n.tr("新建设备类型"),
                                    i18n.tr("类型名称："))
    if not ok or not text.strip():
        return None
    key, _label = db.add_custom_category(text.strip())
    _populate_category_combo(combo, key)
    return key


def _fill_category_nodes(tree, root, devices, select_id, bold):
    """按元件类型分组添加设备节点到 root（None = 树顶层），返回命中的设备节点。"""
    select_item = None
    known = [k for k, _ in CATEGORIES]
    extra = []
    for d in devices:
        c = d.get("category", "other")
        if c not in known and c not in extra:
            extra.append(c)
    cat_list = list(CATEGORIES) + [(k, CATEGORY_NAMES.get(k, k)) for k in extra]
    for key, label in cat_list:
        devs = [d for d in devices if d["category"] == key]
        if not devs:
            continue
        node = QTreeWidgetItem([i18n.trf("{label}（{n}）",
                                         label=i18n.tr(label), n=len(devs))])
        node.setFlags(node.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        node.setFont(0, bold)
        for d in devs:
            text = d["name"] + (f"   ({d['part_number']})" if d["part_number"] else "")
            child = QTreeWidgetItem([text])
            child.setData(0, Qt.ItemDataRole.UserRole, d["id"])
            child.setToolTip(0, _device_text(d))
            node.addChild(child)
            if d["id"] == select_id:
                select_item = child
        if root is None:
            tree.addTopLevelItem(node)
        else:
            root.addChild(node)
    return select_item


def fill_device_tree(tree, devices, select_id=None, scope=None):
    """填充设备树。

    scope=None：通用设备库 / 项目设备库 两个根节点（兼容旧布局）；
    scope='global'/'project'：只显示指定库，按类型直接分组。
    select_id 命中时选中该设备。库根节点与类型节点均不可选。
    """
    tree.clear()
    bold = tree.font()
    bold.setBold(True)
    if scope in ("global", "project"):
        scoped = [d for d in devices if d.get("scope", "project") == scope]
        select_item = _fill_category_nodes(tree, None, scoped, select_id, bold)
        if select_item is not None:
            tree.setCurrentItem(select_item)
        tree.expandAll()
        return
    select_item = None
    for scope_key, scope_label in (("global", "通用设备库"), ("project", "项目设备库")):
        scoped = [d for d in devices if d.get("scope", "project") == scope_key]
        if not scoped:
            continue
        root = QTreeWidgetItem([i18n.trf("{label}（{n}）",
                                         label=i18n.tr(scope_label), n=len(scoped))])
        root.setFlags(root.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        root.setData(0, Qt.ItemDataRole.UserRole, {"type": "scope", "scope": scope_key})
        root.setFont(0, bold)
        tree.addTopLevelItem(root)
        hit = _fill_category_nodes(tree, root, scoped, select_id, bold)
        if hit is not None:
            select_item = hit
    if select_item is not None:
        tree.setCurrentItem(select_item)
    tree.expandAll()


class NewDeviceDialog(QDialog):
    """新建零部件（设备库）：点击“添加至设备库”后才真正入库。

    通用设备库与项目设备库等效，可在此选择归属；两个库中不允许出现同名设备。
    """

    def __init__(self, db, parent=None, scope="project", category="other"):
        super().__init__(parent)
        self.db = db
        self.created_device_id = None
        self.setWindowTitle(i18n.tr("新建零部件"))
        self.setMinimumWidth(460)
        form = QFormLayout(self)
        self.cb_scope = QComboBox()
        self.cb_scope.addItem(i18n.tr("项目设备库（当前工程）"), "project")
        self.cb_scope.addItem(i18n.tr("通用设备库（跨项目共享）"), "global")
        self.cb_scope.setCurrentIndex(max(0, self.cb_scope.findData(scope)))
        self.cb_cat = QComboBox()
        _populate_category_combo(self.cb_cat, category)
        self.b_new_cat = QPushButton(i18n.tr("新建类型…"))
        cat_row = QHBoxLayout()
        cat_row.addWidget(self.cb_cat, 1)
        cat_row.addWidget(self.b_new_cat)
        self.cb_variant = QComboBox()
        for key, label in SYMBOL_VARIANTS:
            self.cb_variant.addItem(label, key)
        # 用户手动选过符号变体后，切换类型不再覆盖变体（先选变体、再选类型的场景）
        self._variant_touched = False
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText(i18n.tr("名称，如：中间继电器"))
        self.ed_part = QLineEdit()
        self.ed_part.setPlaceholderText(i18n.tr("物料型号（可选）"))
        self.lbl_term_hint = QLabel(i18n.tr(
            "端子排固定 1 个端子序号；端子序号里配几个引脚就有几个点位"
            "（引脚名决定点位标号，如 A/B → 1A、1B）"))
        self.lbl_term_hint.setStyleSheet("color:#757575;")
        self.lbl_term_hint.setWordWrap(True)
        self.ed_remark = QPlainTextEdit()
        self.ed_remark.setFixedHeight(60)
        form.addRow(i18n.tr("归属:"), self.cb_scope)
        form.addRow(i18n.tr("类型:"), cat_row)
        form.addRow(i18n.tr("符号变体:"), self.cb_variant)
        form.addRow(i18n.tr("名称:"), self.ed_name)
        form.addRow(i18n.tr("物料型号:"), self.ed_part)
        form.addRow(self.lbl_term_hint)
        form.addRow(i18n.tr("备注:"), self.ed_remark)
        self.lbl_warn = QLabel("")
        self.lbl_warn.setStyleSheet("color:#c62828;")
        self.lbl_warn.setWordWrap(True)
        form.addRow(self.lbl_warn)
        btns = QHBoxLayout()
        self.b_add = QPushButton(i18n.tr("添加至设备库"))
        self.b_add.setDefault(True)
        self.b_cancel = QPushButton(i18n.tr("取消"))
        btns.addStretch(1)
        btns.addWidget(self.b_add)
        btns.addWidget(self.b_cancel)
        form.addRow(btns)

        self.b_add.clicked.connect(self._on_add)
        self.b_cancel.clicked.connect(self.reject)
        self.b_new_cat.clicked.connect(
            lambda: _prompt_new_category(self, self.db, self.cb_cat))
        self.cb_cat.currentIndexChanged.connect(self._sync_pairs)
        self.cb_variant.activated.connect(self._on_variant_activated)
        self.cb_scope.currentIndexChanged.connect(self._check_name)
        self.ed_name.textChanged.connect(self._check_name)
        self._sync_pairs()

    def _on_variant_activated(self, *_):
        """用户手动选择过符号变体，之后切换类型不再覆盖它。"""
        self._variant_touched = True

    def _sync_pairs(self, *_):
        cat = self.cb_cat.currentData()
        self.lbl_term_hint.setVisible(cat == "terminal")
        # 未手动选过变体时，按类别给出默认符号变体；选过则保持用户的选择
        if self._variant_touched:
            return
        idx = self.cb_variant.findData(resolve_variant(cat, ""))
        if idx >= 0:
            self.cb_variant.setCurrentIndex(idx)

    def _conflict(self):
        return self.db.other_library_device(self.ed_name.text(),
                                            self.cb_scope.currentData())

    def _check_name(self, *_):
        other = self._conflict()
        if other is None:
            self.lbl_warn.setText("")
            return
        other_lib = "项目设备库" if self.cb_scope.currentData() == "global" else "通用设备库"
        self.lbl_warn.setText(i18n.trf(
            "名称与{lib}中的“{name}”重复，请修改一个名称后再添加。",
            lib=i18n.tr(other_lib), name=other['name']))

    def _on_add(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, i18n.tr("名称不能为空"),
                                i18n.tr("请填写零部件名称。"))
            return
        self._check_name()
        if self._conflict() is not None:
            QMessageBox.warning(
                self, i18n.tr("名称重复"),
                i18n.tr("该名称已存在于另一个设备库中。通用设备库与项目设备库等效，"
                        "请修改一个名称后再添加。"))
            return
        scope = self.cb_scope.currentData()
        cat = self.cb_cat.currentData()
        if cat == "terminal":
            self.created_device_id = self.db.create_terminal_device(
                name, self.ed_part.text().strip(), scope=scope)
            if self.ed_remark.toPlainText().strip():
                self.db.update_device(self.created_device_id,
                                      remark=self.ed_remark.toPlainText())
        else:
            self.created_device_id = self.db.create_device(
                cat, name, self.ed_part.text().strip(),
                self.ed_remark.toPlainText(), scope=scope,
                symbol_variant=self.cb_variant.currentData())
        self.accept()


class DeviceLibraryDialog(QDialog):
    """设备库编辑器：设备信息 / 多插头与引脚 / 附件（手册）。"""

    library_changed = Signal()

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.current_id = None
        self._loading = False
        self.setWindowTitle(i18n.tr("设备库管理"))
        self.resize(1020, 660)

        # 左侧：搜索 + 两个库并排（选项卡）的设备树
        left = QWidget()
        lv = QVBoxLayout(left)
        self.search = QLineEdit()
        self.search.setPlaceholderText(i18n.tr("搜索名称 / 物料型号"))
        self.lib_tabs = QTabWidget()
        self.trees = {}
        self.labels = {"global": "通用设备库", "project": "项目设备库"}
        for scope, label in (("global", "通用设备库"), ("project", "项目设备库")):
            t = QTreeWidget()
            t.setHeaderHidden(True)
            t.itemSelectionChanged.connect(self._on_select_device)
            self.lib_tabs.addTab(t, i18n.tr(label))
            self.trees[scope] = t
        self.tree = self.trees["project"]
        btns = QHBoxLayout()
        self.b_new = QPushButton(i18n.tr("新建"))
        self.b_copy = QPushButton(i18n.tr("复制"))
        self.b_del = QPushButton(i18n.tr("删除"))
        for b in (self.b_new, self.b_copy, self.b_del):
            btns.addWidget(b)
        lv.addWidget(self.search)
        lv.addWidget(self.lib_tabs, 1)
        lv.addLayout(btns)

        # 右侧：选项卡
        tabs = QTabWidget()

        # -- 基本信息 --
        w1 = QWidget()
        form = QFormLayout(w1)
        self.cb_cat = QComboBox()
        _populate_category_combo(self.cb_cat)
        self.b_new_cat = QPushButton(i18n.tr("新建类型…"))
        cat_row = QHBoxLayout()
        cat_row.addWidget(self.cb_cat, 1)
        cat_row.addWidget(self.b_new_cat)
        self.cb_variant = QComboBox()
        for key, label in SYMBOL_VARIANTS:
            self.cb_variant.addItem(label, key)
        self.ed_name = QLineEdit()
        self.ed_part = QLineEdit()
        self.ed_remark = QPlainTextEdit()
        self.ed_remark.setFixedHeight(64)
        form.addRow(i18n.tr("元件类型:"), cat_row)
        form.addRow(i18n.tr("符号变体:"), self.cb_variant)
        form.addRow(i18n.tr("名称:"), self.ed_name)
        form.addRow(i18n.tr("物料型号:"), self.ed_part)
        form.addRow(i18n.tr("备注:"), self.ed_remark)
        self.lbl_warn = QLabel("")
        self.lbl_warn.setStyleSheet("color:#c62828;")
        self.lbl_warn.setWordWrap(True)
        form.addRow(self.lbl_warn)
        hint = QLabel(i18n.tr("修改后自动保存（无需手动点击保存）"))
        hint.setStyleSheet("color:#757575;")
        form.addRow(hint)

        # -- 插头与引脚 --
        w2 = QWidget()
        h2 = QHBoxLayout(w2)
        self.gb_conn = QGroupBox(i18n.tr("插头（可创建多个）"))
        gb1 = self.gb_conn
        v1 = QVBoxLayout(gb1)
        self.conn_table = QTableWidget(0, 3)
        self.conn_table.setHorizontalHeaderLabels(
            [i18n.tr("插头序号"), i18n.tr("零件端插头型号"), i18n.tr("线束端插头型号")])
        self.conn_table.horizontalHeader().setStretchLastSection(True)
        _polish_table(self.conn_table)
        cbtns = QHBoxLayout()
        self.b_add_conn = QPushButton(i18n.tr("添加插头"))
        self.b_del_conn = QPushButton(i18n.tr("删除插头"))
        cbtns.addWidget(self.b_add_conn)
        cbtns.addWidget(self.b_del_conn)
        v1.addWidget(self.conn_table, 1)
        v1.addLayout(cbtns)
        # 线束端插头图示：随插头保存，选中插头时在此页显示（滚轮缩放 / 左键拖动）
        self.lbl_conn_img = _ZoomPanImage()
        self.lbl_conn_img.set_text(i18n.tr("（未导入线束端插头图示）"))
        ibtns = QHBoxLayout()
        self.b_conn_img = QPushButton(i18n.tr("导入线束端插头图示…"))
        self.b_conn_img_clear = QPushButton(i18n.tr("清除图片"))
        ibtns.addWidget(self.b_conn_img)
        ibtns.addWidget(self.b_conn_img_clear)
        ibtns.addStretch(1)
        # 说明图显示宽/高可调
        self.sp_conn_img_w = QDoubleSpinBox()
        self.sp_conn_img_w.setRange(40, 4000)
        self.sp_conn_img_w.setDecimals(0)
        self.sp_conn_img_w.setPrefix(i18n.tr("宽 "))
        self.sp_conn_img_h = QDoubleSpinBox()
        self.sp_conn_img_h.setRange(40, 4000)
        self.sp_conn_img_h.setDecimals(0)
        self.sp_conn_img_h.setPrefix(i18n.tr("高 "))
        self.sp_conn_img_w.valueChanged.connect(self._apply_conn_img_size)
        self.sp_conn_img_h.valueChanged.connect(self._apply_conn_img_size)
        ibtns.addWidget(self.sp_conn_img_w)
        ibtns.addWidget(self.sp_conn_img_h)
        v1.addWidget(self.lbl_conn_img, 1)
        v1.addLayout(ibtns)
        gb2 = QGroupBox(i18n.tr("引脚定义"))
        v2 = QVBoxLayout(gb2)
        self.pin_table = QTableWidget(0, 3)
        self.pin_table.setHorizontalHeaderLabels(
            [i18n.tr("针脚号"), i18n.tr("引脚定义"), i18n.tr("说明")])
        self.pin_table.horizontalHeader().setStretchLastSection(False)
        self.pin_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        self.pin_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.pin_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        _polish_table(self.pin_table)
        # 引脚可多选（Ctrl / Shift），便于一次删除多个引脚
        self.pin_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.pin_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        pbtns = QHBoxLayout()
        self.b_add_pin = QPushButton(i18n.tr("添加引脚"))
        self.b_del_pin = QPushButton(i18n.tr("删除引脚"))
        self.b_del_pin.setToolTip(i18n.tr("可按住 Ctrl / Shift 多选引脚后一次删除"))
        pbtns.addWidget(self.b_add_pin)
        pbtns.addWidget(self.b_del_pin)
        v2.addWidget(self.pin_table, 1)
        v2.addLayout(pbtns)
        h2.addWidget(gb1, 1)
        h2.addWidget(gb2, 2)

        # -- 附件 --
        w3 = QWidget()
        v3 = QVBoxLayout(w3)
        self.att_list = QListWidget()
        abtns = QHBoxLayout()
        self.b_add_att = QPushButton(i18n.tr("添加附件（手册）"))
        self.b_exp_att = QPushButton(i18n.tr("导出选中"))
        self.b_del_att = QPushButton(i18n.tr("删除"))
        abtns.addWidget(self.b_add_att)
        abtns.addWidget(self.b_exp_att)
        abtns.addWidget(self.b_del_att)
        v3.addWidget(QLabel(i18n.tr("附件作为元件手册存储在工程文件内：")))
        v3.addWidget(self.att_list, 1)
        v3.addLayout(abtns)

        # -- 柜内布局图 --
        w5 = QWidget()
        v5 = QVBoxLayout(w5)
        self.lbl_layout_img = _ZoomPanImage()
        self.lbl_layout_img.set_text(i18n.tr("（未导入柜内布局图）"))
        lbtns = QHBoxLayout()
        self.b_layout_img = QPushButton(i18n.tr("导入柜内布局图…"))
        self.b_layout_clear = QPushButton(i18n.tr("清除图片"))
        lbtns.addWidget(self.b_layout_img)
        lbtns.addWidget(self.b_layout_clear)
        lbtns.addStretch(1)
        v5.addWidget(QLabel(i18n.tr(
            "柜内布局图支持导入各种图片（PNG/JPG/BMP/GIF/WEBP/SVG 等），随设备一起保存：")))
        v5.addWidget(self.lbl_layout_img, 1)
        v5.addLayout(lbtns)

        # -- 符号与点位 --
        w4 = QWidget()
        v4 = QVBoxLayout(w4)
        size_row = QHBoxLayout()
        self.b_sym_gui = QPushButton(i18n.tr("打开图形化符号编辑器…"))
        self.b_sym_gui.setStyleSheet("padding:4px 10px;font-weight:bold;")
        size_row.addWidget(self.b_sym_gui)
        size_row.addStretch(1)
        self.b_sym_auto = QPushButton(i18n.tr("恢复自动布局"))
        size_row.addWidget(self.b_sym_auto)
        v4.addLayout(size_row)
        self.lbl_sym_mode = QLabel("")
        # “当前：……”状态文字不再显示（用户要求：符号与点位不需要显示当前状态）
        self.lbl_sym_mode.setVisible(False)
        v4.addStretch(1)

        tabs.addTab(w1, i18n.tr("基本信息"))
        tabs.addTab(w2, i18n.tr("插头与引脚"))
        tabs.addTab(w4, i18n.tr("符号与点位"))
        tabs.addTab(w5, i18n.tr("柜内布局图"))
        tabs.addTab(w3, i18n.tr("附件"))
        self.tab_pins_index = 1
        self._detail_tabs = tabs

        self.split = QSplitter()
        self.split.addWidget(left)
        self.split.addWidget(tabs)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 3)
        root = QVBoxLayout(self)
        root.addWidget(self.split, 1)
        bottom = QHBoxLayout()
        self.b_save = QPushButton(i18n.tr("保存工程到文件…"))
        self.b_save.setEnabled(db.path is None)
        bottom.addWidget(self.b_save)
        bottom.addStretch(1)
        self.b_close = QPushButton(i18n.tr("关闭"))
        bottom.addWidget(self.b_close)
        root.addLayout(bottom)

        # 信号
        self.search.textChanged.connect(lambda *_: self.refresh_list())
        self.b_new.clicked.connect(self._new_device)
        self.b_copy.clicked.connect(self._copy_device)
        self.b_del.clicked.connect(self._del_device)
        self.lib_tabs.currentChanged.connect(self._on_tab_changed)
        self.cb_cat.currentIndexChanged.connect(self._autosave_now)
        self.cb_variant.currentIndexChanged.connect(self._autosave_now)
        self.b_new_cat.clicked.connect(self._new_category)
        self.ed_name.textChanged.connect(self._schedule_autosave)
        self.ed_part.textChanged.connect(self._schedule_autosave)
        self.ed_remark.textChanged.connect(self._schedule_autosave)
        self.ed_name.editingFinished.connect(self._on_name_finished)
        self.ed_part.editingFinished.connect(self._on_name_finished)
        self.conn_table.cellChanged.connect(self._conn_cell_changed)
        self.conn_table.itemSelectionChanged.connect(self._load_pins)
        self.b_add_conn.clicked.connect(self._add_conn)
        self.b_del_conn.clicked.connect(self._del_conn)
        self.pin_table.cellChanged.connect(self._pin_cell_changed)
        self.b_add_pin.clicked.connect(self._add_pin)
        self.b_del_pin.clicked.connect(self._del_pin)
        self.b_add_att.clicked.connect(self._add_att)
        self.b_exp_att.clicked.connect(self._exp_att)
        self.b_del_att.clicked.connect(self._del_att)
        self.att_list.itemDoubleClicked.connect(self._open_att)
        self.b_conn_img.clicked.connect(self._import_conn_img)
        self.b_conn_img_clear.clicked.connect(self._clear_conn_img)
        self.b_layout_img.clicked.connect(self._import_layout_img)
        self.b_layout_clear.clicked.connect(self._clear_layout_img)
        self.b_sym_gui.clicked.connect(self._sym_gui)
        self.b_sym_auto.clicked.connect(self._sym_auto)
        self.b_save.clicked.connect(self._request_save)
        self.b_close.clicked.connect(self._close)

        # 基本信息自动保存（停止输入后写库，切换设备时立即写库）
        self._last_name = ""
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._flush_autosave)

        self._restore_layout()
        self.refresh_list()

    save_requested = Signal()

    def _request_save(self):
        self.save_requested.emit()

    def open_device(self, device_id):
        """按 id 定位并加载某台设备（供设备库面板双击直接进入配置）。"""
        self.search.clear()
        self.refresh_list(device_id)

    # ---------- 列表 ----------
    def _on_tab_changed(self, index):
        tree = self.lib_tabs.widget(index)
        if isinstance(tree, QTreeWidget):
            self.tree = tree
        if self._loading:
            return
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_autosave()
        item = self.tree.currentItem()
        did = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if isinstance(did, int):
            self.current_id = did
            self._load_detail()
        else:
            self._clear_detail()

    def refresh_list(self, select_id=None):
        self._loading = True
        cur = select_id if select_id is not None else self.current_id
        devices = self.db.list_devices(self.search.text().strip())
        for scope, tree in self.trees.items():
            scoped = [d for d in devices if d.get("scope", "project") == scope]
            fill_device_tree(tree, scoped, cur, scope=scope)
            self.lib_tabs.setTabText(
                self.lib_tabs.indexOf(tree),
                i18n.trf("{label}（{n}）",
                         label=i18n.tr(self.labels[scope]), n=len(scoped)))
        if isinstance(cur, int):
            self.tree = self.trees[self.db.device_scope(cur)]
            self.lib_tabs.setCurrentWidget(self.tree)
        else:
            self.tree = self.lib_tabs.currentWidget()
            if not isinstance(self.tree, QTreeWidget):
                self.tree = self.trees["project"]
        self._loading = False
        item = self.tree.currentItem()
        did = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(did, int):
            if isinstance(cur, int):
                self.current_id = cur
                self._load_detail()
            else:
                self._clear_detail()
            return
        self.current_id = did
        self._load_detail()

    def _on_select_device(self):
        if self._loading:
            return
        tree = self.sender()
        if not isinstance(tree, QTreeWidget):
            tree = self.tree
        item = tree.currentItem()
        did = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(did, int):
            return   # 点击的是库/类型分组节点，保持当前详情
        # 切换设备前先写库，避免把上一个设备的未保存修改写错对象
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_autosave()
        self.tree = tree
        self.current_id = did
        self._load_detail()

    def _clear_detail(self):
        self._loading = True
        self.current_id = None
        self._last_name = ""
        self.ed_name.clear()
        self.ed_part.clear()
        self.ed_remark.clear()
        self.cb_variant.setCurrentIndex(0)
        self.conn_table.setRowCount(0)
        self.pin_table.setRowCount(0)
        self.att_list.clear()
        if hasattr(self, "lbl_conn_img"):
            self.lbl_conn_img.set_pixmap(QPixmap())
            self.lbl_conn_img.set_text(i18n.tr("（未导入线束端插头图示）"))
        self._apply_term_terms(None)
        self._load_layout_img()
        self._loading = False

    def _apply_term_terms(self, category):
        """端子排用“端子序号 / 引脚”术语，其他设备仍用“插头 / 针脚”。"""
        is_term = category == "terminal"
        self.gb_conn.setTitle(i18n.tr(
            "端子序号（每片端子一个）" if is_term else "插头（可创建多个）"))
        # 端子排只需要终端子序号：端子型号与线束端型号两列隐藏
        self.conn_table.setHorizontalHeaderLabels(
            [i18n.tr("端子序号"), "", ""] if is_term
            else [i18n.tr("插头序号"), i18n.tr("零件端插头型号"),
                  i18n.tr("线束端插头型号")])
        self.conn_table.setColumnHidden(1, is_term)
        self.conn_table.setColumnHidden(2, is_term)
        self.b_add_conn.setText(i18n.tr("添加端子序号" if is_term else "添加插头"))
        self.b_del_conn.setText(i18n.tr("删除端子序号" if is_term else "删除插头"))
        self.pin_table.setHorizontalHeaderLabels(
            [i18n.tr("引脚"), i18n.tr("引脚定义"), i18n.tr("说明")] if is_term
            else [i18n.tr("针脚号"), i18n.tr("引脚定义"), i18n.tr("说明")])
        self.b_conn_img.setText(i18n.tr("导入端子说明图…" if is_term
                                        else "导入线束端插头图示…"))
        self._detail_tabs.setTabText(
            self.tab_pins_index,
            i18n.tr("端子序号与引脚" if is_term else "插头与引脚"))

    # ---------- 详情 ----------
    def _load_detail(self):
        dev = self.db.get_device_full(self.current_id)
        if dev is None:
            self._clear_detail()
            return
        self._apply_term_terms(dev.get("category"))
        self._loading = True
        self.cb_cat.setCurrentIndex(max(0, self.cb_cat.findData(dev["category"])))
        sv = dev.get("symbol_variant") or ""
        idx = self.cb_variant.findData(sv)
        if idx < 0:
            # 旧数据/旧工程里的 auto：显示解析后的具体变体（保存后即落为手动值）
            idx = self.cb_variant.findData(
                resolve_variant(dev.get("category"), sv))
        self.cb_variant.setCurrentIndex(max(0, idx))
        self.ed_name.setText(dev["name"])
        self.ed_part.setText(dev["part_number"])
        self.ed_remark.setPlainText(dev["remark"])
        self._last_name = dev["name"]
        self.lbl_warn.setText("")
        self._load_connectors(dev)
        self._refresh_sym_mode(decode_symbol(dev.get("symbol")))
        self.att_list.clear()
        for a in dev["attachments"]:
            # 柜内布局图存在附件表里，但不在附件列表中出现
            if str(a.get("filename") or "").startswith(LAYOUT_ATT_PREFIX):
                continue
            item = QListWidgetItem(a["filename"])
            item.setData(Qt.ItemDataRole.UserRole, a["id"])
            self.att_list.addItem(item)
        self._load_layout_img()
        self._loading = False

    def _load_connectors(self, dev=None):
        self._loading = True
        dev = dev or self.db.get_device_full(self.current_id)
        cat = dev.get("category")
        variant = resolve_variant(cat, dev.get("symbol_variant") or "")
        is_term = cat == "terminal"
        self.conn_table.setRowCount(0)
        for conn in dev["connectors"]:
            row = self.conn_table.rowCount()
            self.conn_table.insertRow(row)
            if is_term:
                # 端子排只有端子序号一列（与图纸实际使用的序号一致）
                values = (_term_seq_value(conn), "", "")
            else:
                values = (conn.get("plug_no") or "", conn["model"],
                          conn.get("model_wire") or "")
            for col, val in enumerate(values):
                it = QTableWidgetItem(val)
                it.setData(Qt.ItemDataRole.UserRole, conn["id"])
                self.conn_table.setItem(row, col, it)
        if self.conn_table.rowCount():
            self.conn_table.selectRow(0)
        self._loading = False
        # 单体符号与端子排只允许 1 个插头（分离符号可多插头），已有 1 个时禁用“添加”
        limited = is_term or variant == "simple"
        self.b_add_conn.setEnabled(not (limited and self.conn_table.rowCount() >= 1))
        self.b_add_conn.setToolTip(
            i18n.tr("端子排只能有 1 个端子序号；多层请在引脚名里区分") if is_term
            else i18n.tr("单体符号只能有 1 个插头；如需多个请把符号变体改为分离符号或多页分布")
            if variant == "simple" else "")
        # 多插头 + 单体符号：插头行亮浅红色，提示需要删除后重新创建
        warn = (not is_term) and variant == "simple" and self.conn_table.rowCount() > 1
        if warn:
            bg = QBrush(QColor("#ffcdd2"))
            for r in range(self.conn_table.rowCount()):
                for c in range(self.conn_table.columnCount()):
                    cell = self.conn_table.item(r, c)
                    if cell is not None:
                        cell.setBackground(bg)
        self.conn_table.setToolTip(
            i18n.tr("该符号变体只能有 1 个插头；标红的插头需要删除后重新创建")
            if warn else "")
        self._load_pins()

    def _current_conn_id(self):
        row = self.conn_table.currentRow()
        if row < 0:
            return None
        it = self.conn_table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _load_pins(self):
        self._loading = True
        self.pin_table.setRowCount(0)
        cid = self._current_conn_id()
        if cid is not None:
            full = self.db.get_device_full(self.current_id)
            for conn in full["connectors"]:
                if conn["id"] == cid:
                    for p in conn["pins"]:
                        row = self.pin_table.rowCount()
                        self.pin_table.insertRow(row)
                        for col, val in enumerate((p.get("number", ""),
                                                   p.get("definition", ""),
                                                   p.get("description", ""))):
                            cell = QTableWidgetItem(val)
                            if col == 0:
                                cell.setData(Qt.ItemDataRole.UserRole, p["id"])
                            self.pin_table.setItem(row, col, cell)
                    break
        self._loading = False
        self._refresh_conn_img()

    # ---------- 插头说明图 ----------
    def _refresh_conn_img(self):
        """当前选中插头的说明图（无图时显示占位提示）。

        图片按视图自适应显示；之后可滚轮缩放、左键拖动，或用宽/高输入框调初始显示尺寸。
        """
        if not hasattr(self, "lbl_conn_img"):
            return
        cid = self._current_conn_id()
        data = self.db.get_connector_image(cid) if cid is not None else None
        pm = _load_image_data(data) if data else QPixmap()
        self._conn_pm = pm
        self.lbl_conn_img.set_pixmap(pm)
        if pm.isNull():
            self.lbl_conn_img.set_text(i18n.tr("（未导入线束端插头图示）"))
            return
        self.lbl_conn_img.set_text("")
        self.lbl_conn_img.fit_to_view()
        sz = self.lbl_conn_img.display_size()
        for sp, v in ((self.sp_conn_img_w, sz.width()), (self.sp_conn_img_h, sz.height())):
            sp.blockSignals(True)
            sp.setValue(max(sp.minimum(), min(sp.maximum(), v)))
            sp.blockSignals(False)

    def _apply_conn_img_size(self, *_):
        """按宽/高输入框设置图片显示尺寸（之后仍可滚轮缩放 / 左键拖动）。"""
        pm = getattr(self, "_conn_pm", None)
        if pm is None or pm.isNull() or not hasattr(self, "lbl_conn_img"):
            return
        self.lbl_conn_img.set_display_size(self.sp_conn_img_w.value(),
                                           self.sp_conn_img_h.value())

    def _import_conn_img(self):
        cid = self._current_conn_id()
        is_term = self.cb_cat.currentData() == "terminal"
        label = i18n.tr("端子说明图" if is_term else "线束端插头图示")
        if cid is None:
            QMessageBox.information(
                self, i18n.trf("导入{label}", label=label),
                i18n.tr("请先在上方插头列表中选择一个插头。"))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.trf("选择{label}", label=label), "", _image_filter())
        if not path:
            return
        from pathlib import Path
        self.db.set_connector_image(cid, Path(path).read_bytes())
        self._refresh_conn_img()

    def _clear_conn_img(self):
        cid = self._current_conn_id()
        if cid is None:
            return
        self.db.set_connector_image(cid, None)
        self._refresh_conn_img()

    # ---------- 设备操作 ----------
    def _new_category(self):
        """新建设备类型；已打开设备时保持该设备类型不变，仅把新类型加入下拉。"""
        prev = self.cb_cat.currentData() if self.current_id is not None else None
        key = _prompt_new_category(self, self.db, self.cb_cat)
        if key and prev is not None:
            _populate_category_combo(self.cb_cat, prev)

    def _new_device(self):
        """新建零部件：先填写信息，点击“添加至设备库”后才入库。"""
        tree = self.lib_tabs.currentWidget()
        scope = "global" if tree is self.trees.get("global") else "project"
        dlg = NewDeviceDialog(self.db, self, scope=scope)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
            return
        self.current_id = dlg.created_device_id
        self.refresh_list(dlg.created_device_id)
        self.library_changed.emit()

    def _copy_device(self):
        if self.current_id is None:
            return
        new_id = self.db.copy_device(self.current_id)
        self.refresh_list(new_id)
        self.library_changed.emit()

    def _del_device(self):
        if self.current_id is None:
            return
        r = QMessageBox.question(
            self, i18n.tr("删除设备"),
            i18n.tr("确定删除该设备？其插头、引脚、附件将一并删除。"))
        if r != QMessageBox.StandardButton.Yes:
            return
        self.db.delete_device(self.current_id)
        self.current_id = None
        self.refresh_list()
        self.library_changed.emit()

    # ---------- 基本信息自动保存 ----------
    def _schedule_autosave(self, *_):
        if self._loading or self.current_id is None:
            return
        self._save_timer.start()

    def _autosave_now(self, *_):
        if self._loading or self.current_id is None:
            return
        self._save_timer.stop()
        self._flush_autosave()
        # 切换元件类型/符号变体后立即刷新插头区：端子排术语、可添加数量限制
        # 都已变化，不必删除插头再重新添加
        if self.current_id is not None:
            self._apply_term_terms(self.cb_cat.currentData())
            self._load_connectors()

    def _on_name_finished(self):
        if self._loading or self.current_id is None:
            return
        self._save_timer.stop()
        self._flush_autosave(interactive=True)

    def _flush_autosave(self, interactive=False):
        """把基本信息写入设备库；跨库同名时提醒并要求修改。"""
        if self._loading or self.current_id is None:
            return
        name = self.ed_name.text().strip() or "未命名设备"
        scope = self.db.device_scope(self.current_id)
        if name != self._last_name:
            other = self.db.other_library_device(name, scope, exclude_id=self.current_id)
            if other is not None:
                other_lib = "项目设备库" if scope == "global" else "通用设备库"
                self.lbl_warn.setText(i18n.trf(
                    "名称与{lib}中的“{name}”重复，请修改一个名称。",
                    lib=i18n.tr(other_lib), name=other['name']))
                if interactive:
                    QMessageBox.warning(
                        self, i18n.tr("名称重复"),
                        i18n.trf("设备名称“{name}”已存在于{lib}。"
                                 "通用设备库与项目设备库等效，必须修改其中一个名称。",
                                 name=name, lib=i18n.tr(other_lib)))
                    self._loading = True
                    self.ed_name.setText(self._last_name)
                    self._loading = False
                return
        self.lbl_warn.setText("")
        self.db.update_device(self.current_id,
                              category=self.cb_cat.currentData(),
                              symbol_variant=self.cb_variant.currentData(),
                              name=name,
                              part_number=self.ed_part.text().strip(),
                              remark=self.ed_remark.toPlainText())
        self._last_name = name
        self._refresh_current_item_text(name)
        self.library_changed.emit()

    def _refresh_current_item_text(self, name):
        item = self.tree.currentItem()
        if item is None or not isinstance(item.data(0, Qt.ItemDataRole.UserRole), int):
            return
        part_number = self.ed_part.text().strip()
        item.setText(0, name + (f"   ({part_number})" if part_number else ""))

    def _close(self):
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_autosave()
        self._save_layout()
        self.accept()

    def closeEvent(self, event):
        # 直接点窗口关闭时也把未写入的输入保存下来
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_autosave()
        self._save_layout()
        super().closeEvent(event)

    # ---------- 窗口布局持久化 ----------
    def _save_layout(self):
        """记住窗口尺寸、左右分栏位置与表格列宽，下次打开时恢复。"""
        s = QSettings()
        s.setValue("devlib/geometry", self.saveGeometry())
        s.setValue("devlib/split", self.split.saveState())
        s.setValue("devlib/conn_header",
                   self.conn_table.horizontalHeader().saveState())
        s.setValue("devlib/pin_header",
                   self.pin_table.horizontalHeader().saveState())

    def _restore_layout(self):
        s = QSettings()
        geo = s.value("devlib/geometry")
        if isinstance(geo, QByteArray):
            self.restoreGeometry(geo)
        state = s.value("devlib/split")
        if isinstance(state, QByteArray):
            self.split.restoreState(state)
        hdr = s.value("devlib/conn_header")
        if isinstance(hdr, QByteArray):
            self.conn_table.horizontalHeader().restoreState(hdr)
        hdr = s.value("devlib/pin_header")
        if isinstance(hdr, QByteArray):
            self.pin_table.horizontalHeader().restoreState(hdr)

    # ---------- 插头操作 ----------
    def _conn_cell_changed(self, row, col):
        if self._loading or self.current_id is None:
            return
        it = self.conn_table.item(row, col)
        cid = it.data(Qt.ItemDataRole.UserRole) if it else None
        if cid is not None:
            # 插头序号 / 插头型号允许包含空格：原样保存，不做 strip
            if col == 2:
                self.db.update_connector(cid, model_wire=it.text())
            elif col == 1:
                self.db.update_connector(cid, model=it.text())
            elif self.cb_cat.currentData() == "terminal":
                # 端子排只有一个“端子序号”：型号与插头序号同时写入，
                # 保证图纸（型号优先）与显示值都随修改实时更新
                self.db.update_connector(cid, model=it.text(), plug_no=it.text())
            else:
                self.db.update_connector(cid, plug_no=it.text())
            self._reload_symbol_table()
        self.library_changed.emit()

    def _add_conn(self):
        if self.current_id is None:
            return
        n = self.conn_table.rowCount() + 1
        is_term = self.cb_cat.currentData() == "terminal"
        variant = resolve_variant(self.cb_cat.currentData(),
                                  self.cb_variant.currentData())
        if self.conn_table.rowCount() >= 1 and variant == "simple" and not is_term:
            QMessageBox.warning(
                self, i18n.tr("无法添加"),
                i18n.tr("单体符号只能有 1 个插头；如需多个插头，请先在“基本信息”里把"
                        "符号变体改为“分离符号”或“多页分布”。"))
            return
        try:
            self.db.add_connector(self.current_id, f"端子{n}" if is_term else str(n))
        except ValueError as exc:
            QMessageBox.warning(self, i18n.tr("无法添加"), str(exc))
            return
        self._load_connectors()
        self.conn_table.selectRow(self.conn_table.rowCount() - 1)
        self._reload_symbol_table()
        self.library_changed.emit()

    def _del_conn(self):
        cid = self._current_conn_id()
        if cid is None:
            return
        self.db.delete_connector(cid)
        self._load_connectors()
        self._reload_symbol_table()
        self.library_changed.emit()

    # ---------- 引脚操作 ----------
    def _pin_cell_changed(self, row, col):
        if self._loading:
            return
        it = self.pin_table.item(row, 0)
        pid = it.data(Qt.ItemDataRole.UserRole) if it else None
        if pid is None:
            return
        if col >= 3:
            return
        # 列映射：0=针脚号，1=引脚定义，2=说明
        # （信号名由“零部件+插头+针脚”自动生成，不再单独维护）
        fields = {("number", "definition", "description")[col]:
                  self.pin_table.item(row, col).text()}
        self.db.update_pin(pid, **fields)
        self._reload_symbol_table()
        self.library_changed.emit()

    def _add_pin(self):
        cid = self._current_conn_id()
        if cid is None:
            return
        n = self.pin_table.rowCount() + 1
        is_term = self.cb_cat.currentData() == "terminal"
        # 端子排默认用 A/B/C… 作为引脚名（点位标号为 1A、1B）
        label = chr(64 + n) if is_term and n <= 26 else str(n)
        self.db.add_pin(cid, label)
        self._load_pins()
        self.pin_table.selectRow(self.pin_table.rowCount() - 1)
        self._reload_symbol_table()
        self.library_changed.emit()

    def _del_pin(self):
        """删除引脚：支持 Ctrl / Shift 多选后一次删除多个。"""
        rows = sorted({i.row() for i in self.pin_table.selectionModel().selectedRows()})
        if not rows:
            row = self.pin_table.currentRow()
            rows = [row] if row >= 0 else []
        pids = []
        for row in rows:
            it = self.pin_table.item(row, 0)
            pid = it.data(Qt.ItemDataRole.UserRole) if it else None
            if pid is not None:
                pids.append(pid)
        if not pids:
            return
        if len(pids) > 1:
            reply = QMessageBox.question(
                self, i18n.tr("删除引脚"),
                i18n.trf("确定要删除所选的 {n} 个引脚吗？此操作不可恢复。",
                         n=len(pids)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return
        for pid in pids:
            self.db.delete_pin(pid)
        self._load_pins()
        self._reload_symbol_table()
        self.library_changed.emit()

    # ---------- 符号与点位 ----------
    def _sym_auto(self):
        """清除自定义图形符号（含各插头的独立符号），恢复自动布局。"""
        if self.current_id is None:
            return
        self.db.update_device_symbol(self.current_id, None)
        for c in self.db.get_device_full(self.current_id).get("connectors", []):
            self.db.set_connector_symbol(c["id"], None)
        self._refresh_sym_mode(None)
        self.library_changed.emit()

    def _auto_symbol_for_connector(self, dev, conn):
        """某插头无自定义符号时，用与画布一致的自动布局生成占位符号。"""
        pseudo = {"category": dev.get("category", "other"),
                  "symbol_variant": dev.get("symbol_variant", "auto"),
                  "symbol": None,
                  "connectors": [conn]}
        w, h, pts = compute_pin_layout(pseudo, connector_id=conn.get("id"))
        pins = [{"pin_id": pid, "x": pt.x(), "y": pt.y(), "label": label}
                for label, _m, pt, pid in pts if pid is not None]
        return {"w": w, "h": h, "shapes": [], "pins": pins}

    def _load_terminal_template(self, dev):
        """读取端子排模板端子图形（devices.symbol.terminal_template）。"""
        raw = decode_symbol(dev.get("symbol"))
        if isinstance(raw, dict) and isinstance(raw.get("terminal_template"), dict):
            t = raw["terminal_template"]
            if isinstance(t.get("shapes"), list):
                return t
        return None

    def _load_pin_template(self, dev):
        """读取引脚模板图形（devices.symbol.pin_template，柜子/控制器共用）。"""
        raw = decode_symbol(dev.get("symbol"))
        if isinstance(raw, dict) and isinstance(raw.get("pin_template"), dict):
            t = raw["pin_template"]
            if isinstance(t.get("shapes"), list):
                return t
        return None

    def _default_pin_template(self):
        """默认引脚模板：一个小方块 + 基准引脚（顶缘中点）+ {pin} 说明。

        端子排与柜子/控制器共用；顶/底层通过不同插头区分，说明文字支持占位符。
        """
        return {"w": 44, "h": 36,
                "shapes": [{"type": "rect", "x": -22, "y": -18, "w": 44, "h": 36,
                            "stroke": "#212121", "fill": ""}],
                "pins": [{"pin_id": "BASE", "x": 0, "y": -18, "label": "1"}],
                "labels": [{"text": "{pin}", "x": 7, "y": -3, "size": 7.5,
                            "stroke": "#37474f"}]}

    def _sym_gui(self):
        """打开图形化符号编辑器。

        编辑器形态只由符号变体决定（元件类型仅用于设备库分类）：
        terminal / multipage → 每个引脚一张独立画布（端子排、控制器式）；
        split → 有插头时每个插头一张独立画布，无插头时整设备单画布；
        simple → 整设备单画布。
        """
        if self.current_id is None:
            return
        dev = self.db.get_device_full(self.current_id)
        cat = dev.get("category", "other")
        variant = resolve_variant(cat, dev.get("symbol_variant") or "")
        is_term = (variant == "terminal")
        # 引脚定义/说明：传给图形化编辑器，供说明文字里的 {pin_def}/{pin_desc} 预览
        pin_meta = {}
        for c in dev.get("connectors") or []:
            for p in c.get("pins", []) or []:
                if isinstance(p, dict) and p.get("id") is not None:
                    pin_meta[p["id"]] = {"definition": p.get("definition", ""),
                                         "description": p.get("description", "")}
        # ---- 逐引脚变体（端子排 / 多页分布）：每个引脚一张独立画布 ----
        if variant in ("terminal", "multipage"):
            pin_defs = []
            pin_groups = []
            conns = dev.get("connectors") or []
            multi_layer = len(conns) > 1
            for j, c in enumerate(conns, start=1):
                grp = []
                for p in c.get("pins", []):
                    pid = p.get("id")
                    if pid is None:
                        continue
                    lb = p.get("number") or p.get("name") or str(pid)
                    if is_term:
                        # 端子标号 = 自动生成的端子序号 + 引脚名（与元件列表/图纸一致），
                        # 编辑器里以第 1 个端子为预览；多层级端子显示 1-2 形式
                        lb = f"{('1-' + str(j)) if multi_layer else '1'}{lb}"
                    pin_defs.append((pid, lb))
                    grp.append((pid, lb))
                if grp:
                    pin_groups.append((c.get("model", ""), grp))
            if not pin_defs:
                QMessageBox.information(
                    self, i18n.tr("图形化点位"),
                    i18n.tr("请先在“插头与引脚”页为该设备定义引脚。"))
                return
            raw_sym = decode_symbol(dev.get("symbol")) or {}
            dev_info = {"category": cat,
                        "symbol_variant": dev.get("symbol_variant", "auto"),
                        "variant": variant,
                        "name": dev.get("name", ""),
                        "part": "",
                        "term": "1" if is_term else "",
                        "model": dev.get("part_number", ""),
                        "plugs": [{"model": c.get("model", ""),
                                   "model_wire": c.get("model_wire", ""),
                                   "plug_no": c.get("plug_no", ""),
                                   "count": len(c.get("pins", []) or []),
                                   "pin_def": (c.get("pins") or [{}])[0].get("definition", ""),
                                   "pin_desc": (c.get("pins") or [{}])[0].get("description", "")}
                                  for c in conns]}
            base_tmpl = (raw_sym.get("pin_template")
                         or raw_sym.get("terminal_template")
                         or self._default_pin_template())
            old_syms = (raw_sym.get("pin_symbols")
                        if isinstance(raw_sym.get("pin_symbols"), dict) else {})
            pin_symbols = {}
            for pid, label in pin_defs:
                ps = old_syms.get(str(pid), old_syms.get(pid))
                if isinstance(ps, dict) and isinstance(ps.get("shapes"), list):
                    pin_symbols[pid] = ps
                    continue
                # 首次编辑：用当前模板为该引脚生成独立副本，保持原图外观
                seeded = dict(base_tmpl)
                _bp = (base_tmpl.get("pins") or [{}])[0]
                seeded["pins"] = [{"pin_id": pid,
                                   "x": float(_bp.get("x", 0) or 0),
                                   "y": float(_bp.get("y", 0) or 0),
                                   "label": label,
                                   "color": _bp.get("color", ""),
                                   "lr_x": _bp.get("lr_x", 0),
                                   "lr_y": _bp.get("lr_y", -9)}]
                pin_symbols[pid] = seeded
            dlg = SymbolEditorDialog(
                None, 44, 36, self, pins=pin_defs, pin_symbols=pin_symbols,
                pin_groups=pin_groups, device_info=dev_info, pin_meta=pin_meta,
                pin_group_label=i18n.tr("端子序号（分组）:" if is_term
                                        else "插头（分组）:"))
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            saved = dlg.result_dict() or {}
            syms = saved.get("pin_symbols")
            if isinstance(syms, dict) and syms:
                # 统一存每引脚独立图形；旧模板键移除，
                # 否则图纸会优先用共用模板渲染，看不到逐引脚的修改
                new_sym = dict(raw_sym)
                new_sym["pin_symbols"] = syms
                for _k in ("pin_template", "terminal_template", "pin_template_plugs"):
                    new_sym.pop(_k, None)
                self.db.update_device_symbol(self.current_id, new_sym)
            kind_label = i18n.tr("端子排" if is_term else "多页分布")
            group_label = i18n.tr("端子序号仅作分组" if is_term else "插头下拉仅作分组")
            self.lbl_sym_mode.setText(i18n.trf(
                "<span style='color:#2e7d32'>当前：{kind}按引脚独立图形"
                "（每个引脚单独编辑，{group}）</span>",
                kind=kind_label, group=group_label))
            self.library_changed.emit()
            return
        conns = dev.get("connectors") or []
        # ---- 分离符号：每个插头一张独立画布 ----
        if variant == "split" and conns:
            conn_syms = {}
            for c in conns:
                sym = self.db.get_connector_symbol(c["id"])
                if not sym:
                    sym = self._auto_symbol_for_connector(dev, c)
                conn_syms[c["id"]] = sym
            dlg = SymbolEditorDialog(
                None, 140, 90, self, connectors=conns, connector_symbols=conn_syms,
                pin_meta=pin_meta,
                device_info={"category": dev.get("category", "other"),
                             "symbol_variant": dev.get("symbol_variant", "auto")})
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            result = dlg.result_dict() or {}
            saved = result.get("connectors", {})
            for c in conns:
                self.db.set_connector_symbol(c["id"], saved.get(f"conn:{c['id']}"))
            n = len([c for c in conns if self.db.get_connector_symbol(c["id"])])
            self.lbl_sym_mode.setText(i18n.trf(
                "<span style='color:#2e7d32'>当前：按插头独立符号"
                "（{n}/{total} 个插头已自定义，拖入插头即按其符号渲染）</span>",
                n=n, total=len(conns)))
            self.library_changed.emit()
            return
        # 无插头设备：整设备单画布
        cur_sym = decode_symbol(dev.get("symbol"))
        if not cur_sym:
            # 用当前 connectors.pins 先构造一个占位 symbol，让用户能看到引脚
            auto_w, auto_h, auto_pins = compute_pin_layout(dev)
            pins_arr = []
            for label, _, pt, pid in auto_pins:
                pins_arr.append({"pin_id": pid, "x": pt.x(), "y": pt.y(), "label": label})
            cur_sym = {"w": auto_w, "h": auto_h, "shapes": [], "pins": pins_arr}
        w = float(cur_sym.get("w", 140))
        h = float(cur_sym.get("h", 90))
        dlg = SymbolEditorDialog(cur_sym, w, h, self, pin_meta=pin_meta)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        symbol_json = dlg.result_dict()
        self.db.update_device_symbol(self.current_id, symbol_json)
        self._refresh_sym_mode(decode_symbol(symbol_json))
        self.library_changed.emit()

    def _refresh_sym_mode(self, sym):
        """在 tab 顶部显示当前符号模式（图形化 / 自动布局）。"""
        if sym and "shapes" in sym:
            n_shapes = len(sym.get("shapes", []))
            n_pins = len(sym.get("pins", []))
            self.lbl_sym_mode.setText(i18n.trf(
                "<span style='color:#2e7d32'>当前：图形化自定义符号 "
                "（{n_shapes} 个形状 · {n_pins} 个引脚点位 · {w:.0f}×{h:.0f}px）</span>",
                n_shapes=n_shapes, n_pins=n_pins,
                w=float(sym.get('w', 0)), h=float(sym.get('h', 0))))
        elif sym:
            self.lbl_sym_mode.setText(i18n.tr(
                "<span style='color:#ef6c00'>当前：仅自定义点位（旧格式，无图形化形状）</span>"))
        else:
            self.lbl_sym_mode.setText(i18n.tr(
                "<span style='color:#616161'>当前：自动布局符号（由设备库引脚自动排布）</span>"))

    # ---------- 附件操作 ----------
    def _add_att(self):
        if self.current_id is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, i18n.tr("选择附件（手册 PDF 等）"))
        if not path:
            return
        from pathlib import Path
        p = Path(path)
        self.db.add_attachment(self.current_id, p.name, p.read_bytes())
        self._load_detail()
        self.library_changed.emit()

    def _exp_att(self):
        item = self.att_list.currentItem()
        if item is None:
            return
        aid = item.data(Qt.ItemDataRole.UserRole)
        fn, blob = self.db.get_attachment(aid)
        if fn is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, i18n.tr("导出附件"), fn)
        if path:
            with open(path, "wb") as f:
                f.write(blob)

    def _open_att(self, item):
        """双击附件：导出到系统临时目录后用系统默认程序打开。"""
        aid = item.data(Qt.ItemDataRole.UserRole)
        fn, blob = self.db.get_attachment(aid)
        if fn is None:
            return
        import os
        import tempfile
        safe = fn.replace("/", "_").replace("\\", "_").replace(":", "_")
        path = os.path.join(tempfile.gettempdir(), f"oc_att_{safe}")
        try:
            with open(path, "wb") as f:
                f.write(blob)
            if hasattr(os, "startfile"):
                os.startfile(path)
            else:
                import subprocess
                import sys
                subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", path])
        except OSError as exc:
            QMessageBox.warning(self, i18n.tr("打开附件"),
                                i18n.trf("无法打开附件：{err}", err=exc))

    def _del_att(self):
        item = self.att_list.currentItem()
        if item is None:
            return
        self.db.delete_attachment(item.data(Qt.ItemDataRole.UserRole))
        self._load_detail()
        self.library_changed.emit()

    # ---------- 柜内布局图 ----------
    def _layout_att_id(self):
        """当前设备的柜内布局图附件 id（没有则返回 None）。"""
        if self.current_id is None:
            return None
        dev = self.db.get_device_full(self.current_id)
        for a in (dev or {}).get("attachments") or []:
            if str(a.get("filename") or "").startswith(LAYOUT_ATT_PREFIX):
                return a.get("id")
        return None

    def _load_layout_img(self):
        """把当前设备的柜内布局图显示到“柜内布局图”页。"""
        self.lbl_layout_img.set_pixmap(QPixmap())
        self.lbl_layout_img.set_text(i18n.tr("（未导入柜内布局图）"))
        aid = self._layout_att_id()
        if aid is None:
            return
        _fn, blob = self.db.get_attachment(aid)
        pm = _load_image_data(blob)
        if pm.isNull():
            self.lbl_layout_img.set_text(i18n.tr("（该图片格式无法显示）"))
            return
        self.lbl_layout_img.set_pixmap(pm)

    def _clear_layout_att(self):
        aid = self._layout_att_id()
        if aid is not None:
            self.db.delete_attachment(aid)

    def _import_layout_img(self):
        """导入柜内布局图：支持各种图片格式，一台设备只保留一张。"""
        if self.current_id is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("选择柜内布局图"), "", _image_filter())
        if not path:
            return
        try:
            with open(path, "rb") as f:
                blob = f.read()
        except OSError as exc:
            QMessageBox.warning(self, i18n.tr("导入柜内布局图"),
                                i18n.trf("无法读取该文件：{err}", err=exc))
            return
        self._clear_layout_att()
        self.db.add_attachment(
            self.current_id, LAYOUT_ATT_PREFIX + os.path.basename(path), blob)
        self._load_detail()
        self.library_changed.emit()

    def _clear_layout_img(self):
        if self.current_id is None:
            return
        self._clear_layout_att()
        self._load_detail()
        self.library_changed.emit()
