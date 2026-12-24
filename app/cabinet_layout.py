"""柜内布局模式：柜体六面安装板、零部件等比放置、吸附与持久化。

本模块独立于 harness_window，主窗口只负责菜单入口。
"""
import json
import logging
import math
import os

from PySide6.QtCore import (QBuffer, QIODevice, QMarginsF, QMimeData, QPointF, QRectF,
                            QSettings, QSizeF, Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QDrag, QFont, QFontMetricsF, QGuiApplication, QIcon,
                           QImage, QKeySequence, QPageSize, QPainter, QPen,
                           QPdfWriter, QPicture, QPixmap, QPolygonF, QTextLayout, QTextOption, QTransform)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFontComboBox, QFormLayout, QFrame, QGroupBox,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
                               QGraphicsItem, QGraphicsObject, QGraphicsScene,
                               QGraphicsView)

from .color_dialog import choose_color
from .import_progress import ExportProgress
from .export_target import check_export_target, export_error_message
from .branch_tree import refresh_status_red
from . import canvas_background, category_presentation, drawing_icons, i18n, theme, work_timer
from .cabinet_3d import (Cabinet3DView, Cabinet3DWindow, Scene,
                         _item_footprint, _note_style, build_scene, fixterm_layout_lines)
from .cabinet_dialogs import FaceConfigDialog
from .cabinet_store import (CabinetStore, FACE_NAMES, FIXTERM_D, FIXTERM_H, PENDING_AUX_FACE,
                            FIXTERM_W, cabinet_dims, face_hole_size,
                            face_layout_size, rotated_size,
                            terminal_total_width)
from .cabinet_text_style import (DIMENSION_SIZE_DEFAULT, NameStyleEditor,
                                 default_dimension_size, default_name_style, name_style)
from .custom_hole_dialog import (CustomHoleDialog, dimension_layout,
                                 placing_geometry)
from .device_dialog import LAYOUT_ATT_PREFIX, STP_MESH_PREFIX, _decode_image_data
from .import_progress import LayoutLoadProgress
from .project_filenames import project_filename
from .text_format import TextFormatButtons, apply_text_format

DEVICE_MIME = "application/x-cabinet-device-id"
PART_MIME = "application/x-cabinet-part-id"
AUX_MIME = "application/x-cabinet-aux-id"   # A3：辅件区域 → 安装板
# A1：进入「辅件区域」的辅件类型（导轨 / 线槽 / 固定端子）
AUX_KINDS = ("rail35", "duct", "fixterm")
# 辅件分类组名：柜内布局的辅件框与孔位图的「柜内零件」树共用同一名称
AUX_GROUP_TITLE = "导轨、线槽、固定端子"
SECTION_INDEX_COLOR = "#2e7d32"
SNAP_MM = 4.0            # 吸附阈值（数据单位 mm，屏幕缩放不参与计算）

# DN35 导轨腰孔：长边沿导轨长度方向（横向），短边沿 35mm 截面方向，孔间距 8mm
RAIL_HOLE_LONG = 12.0
RAIL_HOLE_SHORT = 4.8
RAIL_HOLE_GAP = 8.0
RAIL_HOLE_PITCH = RAIL_HOLE_LONG + RAIL_HOLE_GAP
RAIL_HOLE_MARGIN = 10.0

# A8：固定端子（E/UK 系列端板）外形尺寸集中在 cabinet_store 定义（9×35×43mm），
# 二维 / 三维共用同一份常量，避免两处写死不一致。

# 柜内布局的面：主（正面）= 布孔图「背面」的柜内区域；背 → 门后（对应孔位图的门）
LAYOUT_FACE_LABELS = {
    "back": "主（正面）",
    "top": "上",
    "bottom": "下",
    "left": "左",
    "right": "右",
    "front": "门后",
    "front_left": "左门",
    "front_right": "右门",
}


def layout_faces(shell):
    """当前开门方式下可布置的面；双开门把门后拆成左门 / 右门。"""
    faces = [("back", "主（正面）"), ("top", "上"), ("bottom", "下"),
             ("left", "左"), ("right", "右")]
    if (shell or {}).get("door_mode") == "double":
        faces += [("front_left", "左门"), ("front_right", "右门")]
    else:
        faces.append(("front", "门后"))
    return faces


def layout_face_label(face):
    return LAYOUT_FACE_LABELS.get(face) or FACE_NAMES.get(face) or face


def _json_list(value):
    """points / dims 字段兼容字符串与已解析列表。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return []
    return value if isinstance(value, list) else []


def _paint_layout_text(painter, rect, flags, text, sink):
    if sink is None:
        painter.drawText(rect, int(flags), text)
        return
    font = painter.font()
    if font.pixelSize() < 0:
        screen = QGuiApplication.primaryScreen()
        dpi = screen.logicalDotsPerInchY() if screen is not None else 96.0
        font.setPixelSize(max(1, round(font.pointSizeF() * dpi / 72.0)))
    metrics = QFontMetricsF(font)
    lines = []
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WordWrap)
    for value in text.split("\n"):
        if not int(flags) & int(Qt.TextFlag.TextWordWrap) or not any(c.isspace() for c in value):
            lines.append((value, metrics.horizontalAdvance(value), metrics.lineSpacing(), metrics.ascent()))
            continue
        layout = QTextLayout(value, font)
        layout.setTextOption(option)
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(rect.width())
            lines.append((value[line.textStart():line.textStart()+line.textLength()],
                          line.naturalTextWidth(), line.height(), line.ascent()))
        layout.endLayout()
    y = rect.top()
    if int(flags) & int(Qt.AlignmentFlag.AlignVCenter) and not int(flags) & int(Qt.AlignmentFlag.AlignTop):
        y += (rect.height() - sum(line[2] for line in lines)) / 2
    painter.save()
    try:
        painter.setFont(font)
        for value, width, height, ascent in lines:
            x = rect.left()
            if int(flags) & int(Qt.AlignmentFlag.AlignHCenter):
                x += (rect.width() - width) / 2
            sink(painter, QPointF(x, y + ascent), value)
            y += height
    finally:
        painter.restore()


def device_layout_dims(device):
    return (float((device or {}).get("layout_w") or 0),
            float((device or {}).get("layout_h") or 0))


def _box_model(size):
    from .step_io import pack_model
    w, h, d = size
    vertices = [(x, y, z) for z in (0, d) for x, y in ((0, 0), (w, 0), (w, h), (0, h))]
    faces = []
    for a, b, c, e in ((3,2,1,0), (4,5,6,7), (0,1,5,4),
                       (1,2,6,5), (2,3,7,6), (3,0,4,7)):
        faces.extend(((a,b,c), (a,c,e)))
    mesh = dict(verts=vertices, faces=faces, size=size, w_install=0, layout_box=True)
    from .gallery import _encode_png
    from .layout_projection import mesh_layout_image
    png = _encode_png(mesh_layout_image(mesh, w, h))
    return size, [("__stp_mesh__box.json", pack_model(mesh, b"")[0]),
                  ("__cabinet_layout____stp__box.png", png)]


def _choose_layout_model(parent, dev):
    from pathlib import Path
    from .gallery_ui import pick_gallery_files
    from .project_filenames import project_import_location
    from .eplan_dialog import _step_layout

    msg = QMessageBox(parent)
    msg.setWindowTitle("创建三维模型")
    msg.setText("「%s」没有三维模型，是否创建并同步到对应零部件？" % dev.get("name", ""))
    if dev.get("id") and parent.db._is_global(parent.db.device_definition_edit_target(dev["id"])):
        msg.setInformativeText("将同步到关联的通用库零部件，不覆盖已有三维模型。")
    role = QMessageBox.ButtonRole.ActionRole
    box = msg.addButton("输入长宽高", role)
    external = msg.addButton("从外部导入", role)
    gallery = msg.addButton("从图库导入", role)
    skip = msg.addButton("暂不创建", QMessageBox.ButtonRole.RejectRole)
    msg.setDefaultButton(skip)
    msg.exec()
    choice = msg.clickedButton()
    if choice is box:
        dlg = QDialog(parent)
        dlg.setWindowTitle("创建长方体（毫米）")
        form = QFormLayout(dlg)
        fields = []
        for label, value in zip(("长（水平）", "宽（竖直）", "高（安装深度）"),
                                (*device_layout_dims(dev), dev.get("layout_d"))):
            spin = QDoubleSpinBox()
            spin.setRange(0.01, 100000)
            spin.setValue(float(value or 10))
            spin.setSuffix(" mm")
            fields.append(spin)
            form.addRow(label, spin)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() == QDialog.Accepted:
            return _box_model(tuple(field.value() for field in fields))
        return None
    if choice is gallery:
        paths = pick_gallery_files(parent, multi=False, types=("stp",), title="从图库导入三维模型")
        path = paths[0] if paths else None
    elif choice is external:
        path, _ = QFileDialog.getOpenFileName(parent, "选择 STP 文件",
                    project_import_location(parent.db), "STP/STEP (*.stp *.step)")
    else:
        return None
    if path:
        try:
            file = Path(path)
            return _step_layout(parent, file.name, file.read_bytes(), title="导入 STP")
        except Exception as exc:
            QMessageBox.warning(parent, "导入 STP", "无法导入三维模型：%s" % exc)
    return None


def _device_for_layout(db, device_id):
    device = db.get_device_full(device_id)
    if not device or all(value > 0 for value in device_layout_dims(device)):
        return device
    from .device_dialog import STP_MESH_PREFIX
    from .step_io import loads_mesh

    attachment = db.device_attachment_id(device_id, STP_MESH_PREFIX)
    if attachment is not None:
        _name, data = db.get_attachment(attachment)
        mesh = loads_mesh(data)
        size = (mesh or {}).get("size") or []
        if len(size) >= 2 and all(float(v) > 0 for v in size[:2]):
            device = dict(device, layout_w=float(size[0]), layout_h=float(size[1]))
    return device


def placement_error(device, conf, *, check_size=True):
    """拖入前的检查；返回空字符串表示允许放置。"""
    if not conf or not conf.get("has_panel"):
        return "该面没有安装板：请先在「板面设置」里勾选“该面有安装板”。"
    if float(conf.get("panel_w") or 0) <= 0 or float(conf.get("panel_h") or 0) <= 0:
        return "该面安装板尺寸未填写：请先填写柜内面板宽高。"
    # 端子排例外：单节宽度/高度可在拖入时手动输入，但仍必须来自设备或手动填写
    if not check_size or (device or {}).get("category") == "terminal":
        return ""
    w, h = device_layout_dims(device)
    if w <= 0 or h <= 0:
        return "请先填写布局图宽高"
    return ""


def device_layout_image(db, device_id):
    from .layout_projection import stp_layout_image
    outline = stp_layout_image(db, device_id)
    if outline is not None:
        return outline
    attachment = db.device_attachment_id(device_id, LAYOUT_ATT_PREFIX)
    if attachment is not None:
        _, blob = db.get_attachment(attachment)
        return _decode_image_data(blob)
    return QImage()


def device_layout_pixmap(db, device_id, cache=None):
    """取设备「柜内布局图」附件并解码成 QPixmap。"""
    if cache is not None and device_id in cache:
        return cache[device_id]
    pm = QPixmap.fromImage(device_layout_image(db, device_id))
    if cache is not None:
        cache[device_id] = pm
    return pm


def _section_font(sw, sh):
    """A6：端子节序号字体——字号随节宽自动缩放（节越窄字号越小）。

    画布的坐标单位是 mm，QFont 的像素字号在这里同样是 mm，
    因此直接用节宽 / 节高算出的字号在任何缩放下都与每节大小成比例。
    """
    size = min(max(0.9, float(sw) * 0.62), max(1.2, float(sh) * 0.22))
    font = QFont("Microsoft YaHei")
    font.setPixelSize(max(1, int(round(size))))
    font.setBold(True)
    return font


def _note_font(style):
    """文字备注字体：字号按点（pt）解释，与二维画布其它文字同源。"""
    font = QFont(style.get("font") or "Microsoft YaHei")
    try:
        size = float(style.get("size") or 12.0)
    except (TypeError, ValueError):
        size = 12.0
    font.setPointSizeF(max(1.0, size))
    return apply_text_format(font, style)


def _note_text_rect(style):
    """多行备注文字在画布上的包围盒（mm）。"""
    fm = QFontMetricsF(_note_font(style))
    flags = (Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft
             | Qt.AlignmentFlag.AlignTop)
    rect = fm.boundingRect(QRectF(0, 0, 2000, 2000), int(flags),
                           style.get("text") or " ")
    return (max(8.0, rect.width() + 4.0), max(6.0, rect.height() + 2.0))


class LayoutItem(QGraphicsObject):
    """一个柜内零部件：数据坐标以板左下角为原点，Y 向上。"""

    def __init__(self, canvas, rec, device, pixmap, ghost_face=None):
        super().__init__()
        self.canvas_ref = canvas
        self.rec = dict(rec)
        self.device = device or {}
        self.pixmap = pixmap or QPixmap()
        self.export_lines = ()
        self.kind = (self.rec.get("kind") or "device")
        self.is_terminal = (self.device.get("category") == "terminal")
        # A3：同一柜子的零部件只放一次；其它版面上的已放置元件以“幽灵”
        # 形式显示（半透明、不可拖动），双击即可跳到它真正所在的版面。
        self.ghost_face = ghost_face
        # 零部件自身的布局图角度（设备库里的「旋转角度」），叠加到放置旋转上
        self.layout_rot = float(self.device.get("layout_rot") or 0)
        self._press_scene = None
        self._start_xy = None
        self._moved = False
        self._dragging = False
        self._group_drag = False
        self._resize_edge = None
        self._resize_press = None
        self._resize_start_length = 0.0
        self._resize_start_center = None
        if self.kind in ("rail35", "duct"):
            self.setAcceptHoverEvents(True)
        self._last_commit = (float(self.rec.get("x") or 0),
                             float(self.rec.get("y") or 0))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, not ghost_face)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        if ghost_face:
            self.setOpacity(0.38)
            self.setZValue(-5000)
        self._update_geometry()

    # ----- 几何 -----
    def unrotated_box(self):
        if self.kind == "note":
            return _note_text_rect(_note_style(self.rec))
        if self.kind == "rail35":
            return (max(1.0, float(self.rec.get("length") or 0)), 35.0)
        if self.kind == "duct":
            return (max(1.0, float(self.rec.get("length") or 0)),
                    max(1.0, float(self.rec.get("width") or 0)))
        if self.kind == "fixterm":
            q = max(1, int(self.rec.get("quantity") or 1))
            return (FIXTERM_W * q, FIXTERM_H)
        if self.kind == "draw":
            return (max(1.0, float(self.rec.get("single_w") or 0)),
                    max(1.0, float(self.rec.get("single_h") or 0)))
        if self.is_terminal:
            q = int(self.rec.get("quantity") or 1)
            sw = float(self.rec.get("single_w") or 0)
            sh = float(self.rec.get("single_h") or 0)
            return (terminal_total_width(q, sw), sh)
        w, h = device_layout_dims(self.device)
        return (w, h)

    def _paint_transform(self, uw, uh):
        return (QTransform()
                .translate(self._bw / 2.0, self._bh / 2.0)
                .rotate(int(round(self.total_rotation())) % 360)
                .translate(-uw / 2.0, -uh / 2.0))

    def _resize_edge_at(self, point):
        """命中导轨 / 线槽左右端边；返回 left / right / None。"""
        if self.kind not in ("rail35", "duct") or self.ghost_face:
            return None
        uw, uh = self.unrotated_box()
        tx = self._paint_transform(uw, uh)
        scale = max(1e-6, self.canvas_ref._scene_scale())
        tol = 6.0 / scale

        def seg_dist(p, a, b):
            dx, dy = b.x() - a.x(), b.y() - a.y()
            length2 = dx * dx + dy * dy
            if length2 <= 1e-12:
                return math.hypot(p.x() - a.x(), p.y() - a.y())
            t = max(0.0, min(1.0, ((p.x() - a.x()) * dx
                                     + (p.y() - a.y()) * dy) / length2))
            qx, qy = a.x() + dx * t, a.y() + dy * t
            return math.hypot(p.x() - qx, p.y() - qy)

        left_a, left_b = tx.map(QPointF(0, 0)), tx.map(QPointF(0, uh))
        right_a, right_b = tx.map(QPointF(uw, 0)), tx.map(QPointF(uw, uh))
        distances = [
            (seg_dist(point, left_a, left_b), "left"),
            (seg_dist(point, right_a, right_b), "right"),
        ]
        distance, edge = min(distances)
        return edge if distance <= tol else None

    def _resize_to(self, length):
        uw, uh = self.unrotated_box()
        length = max(10.0, min(5000.0, float(length)))
        if abs(length - uw) < 1e-9 or self._resize_start_center is None:
            return
        delta = length - self._resize_start_length
        angle = math.radians(self.total_rotation())
        axis = QPointF(math.cos(angle), math.sin(angle))
        shift = (delta / 2.0 if self._resize_edge == "right"
                 else -delta / 2.0)
        center = QPointF(
            self._resize_start_center.x() + axis.x() * shift,
            self._resize_start_center.y() + axis.y() * shift)
        new_bw, new_bh = rotated_size(length, uh, self.total_rotation())
        scene_x = center.x() - new_bw / 2.0
        scene_y = center.y() - new_bh / 2.0
        self.rec["length"] = length
        self.rec["x"] = scene_x
        self.rec["y"] = self.canvas_ref.board_h - scene_y - new_bh
        self.refresh_from_record()

    def total_rotation(self):
        return float(self.rec.get("rotation") or 0) + self.layout_rot

    def bbox_size(self):
        w, h = self.unrotated_box()
        return rotated_size(w, h, self.total_rotation())

    def _update_geometry(self):
        self.prepareGeometryChange()
        bw, bh = self.bbox_size()
        self._bw, self._bh = max(0.0, bw), max(0.0, bh)
        self.setPos(float(self.rec.get("x") or 0),
                    self.canvas_ref.board_h - float(self.rec.get("y") or 0) - self._bh)
        # 名称文字自适应布局随几何一起重算（依赖板面尺寸与元件位置）
        self._name_info = self._name_layout()
        # A1：层级持久化在 rec["z"]；线槽 / 导轨始终压在最底层
        self.setZValue(self.layer_value())

    def layer_value(self):
        """A1：导轨 / 线槽整体下移到 -10000 基准，再叠加用户调整的 z。"""
        if self.ghost_face:
            return -6000        # A3：其它版面的“已放置”幽灵件压在活动件下面
        try:
            z = int(self.rec.get("z") or 0)
        except (TypeError, ValueError):
            z = 0
        if self.kind in ("rail35", "duct"):
            return -10000 + z
        return z

    def refresh_from_record(self):
        self._update_geometry()
        self.update()

    def boundingRect(self):
        # A1：名称文字可能画在图形上方（y=-13..-1），也可能比图形更宽
        # （max(宽,40)）。包围盒必须覆盖全部绘制内容，否则拖动 / 旋转时
        # 旧位置的文字不在脏区内，不会被重绘，屏幕上就留下残影。
        width = max(self._bw, 40.0) + 6.0
        rect = QRectF(-2.0, -16.0, width, self._bh + 18.0)
        info = getattr(self, "_name_info", None)
        if info is not None:
            # 名称框（可能换行 / 在图形外侧）必须计入包围盒，否则绘制被裁
            rect = rect.united(info[0].adjusted(-2.0, -2.0, 2.0, 2.0))
        return rect

    def shape(self):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addRect(QRectF(0, 0, self._bw, self._bh))
        return path

    # ----- 绘制 -----
    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        uw, uh = self.unrotated_box()
        rot = int(round(self.total_rotation())) % 360
        painter.save()
        painter.translate(self._bw / 2.0, self._bh / 2.0)
        painter.rotate(rot)
        painter.translate(-uw / 2.0, -uh / 2.0)
        if self.kind == "note":
            pass
        elif self.kind == "rail35":
            self._paint_rail(painter, uw, uh)
        elif self.kind == "duct":
            self._paint_duct(painter, uw, uh)
        elif self.kind == "fixterm":
            self._paint_fixterm(painter, uw, uh)
        elif self.kind == "draw":
            self._paint_draw(painter, uw, uh)
        elif self.pixmap.isNull():
            self._paint_placeholder(painter, uw, uh)
        elif self.is_terminal:
            q = max(1, int(self.rec.get("quantity") or 1))
            sw = float(self.rec.get("single_w") or 0)
            sh = float(self.rec.get("single_h") or uh)
            for i in range(q):
                if sw <= 0 or sh <= 0:
                    continue
                # B2：每节的布局图非等比拉伸铺满单节 宽×高
                self._paint_device_layout(painter, QRectF(i * sw, 0, sw, sh))
            if sw > 0:
                # A7：每一片外围黑色细边框，二维上一眼区分每节
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor("#1a1a1a"), 0))
                for i in range(q):
                    painter.drawRect(QRectF(i * sw, 0, sw, sh))
                # 相邻两节的共享竖边再显式补一条窄实心线：PDF 后端会合并
                # 相邻矩形的描边，共享边可能只剩 0 宽采样而看不见。
                for i in range(1, q):
                    painter.fillRect(QRectF(i * sw - 0.17, 0, 0.34, sh),
                                     QColor("#1a1a1a"))
        else:
            # B2：导入的布局图按元件设定的 宽×高 非等比拉伸铺满（圆会变椭圆）
            self._paint_device_layout(painter, QRectF(0, 0, uw, uh))
        painter.restore()
        if self.ghost_face:
            # A3：其它版面已放置的元件：浅色虚线框 + “面名”标注，
            # 只作提示，不参与本面编辑（双击可跳过去）。
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#90a4ae"), 0, Qt.PenStyle.DashLine))
            painter.drawRect(QRectF(0, 0, self._bw, self._bh))
            return
        if self.kind == "note":
            # 文字备注不画绿色边框，选中时才给虚线提示
            if self.isSelected():
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor("#d94f04"), 0, Qt.PenStyle.DashLine))
                painter.drawRect(QRectF(0, 0, self._bw, self._bh))
            return
        # C9：已放置 = 绿色实线；拖动中（尚未落位）= 红色；选中 = 橙色
        if self.isSelected():
            border = QColor("#d94f04")
        elif self._dragging:
            border = QColor("#c62828")
        else:
            border = QColor("#2e7d32")
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border, 0))
        painter.drawRect(QRectF(0, 0, self._bw, self._bh))
        if self.kind in ("rail35", "duct") and not self.canvas_ref.export_mode:
            uw, uh = self.unrotated_box()
            transform = self._paint_transform(uw, uh)
            radius = 3.2 / max(1e-6, self.canvas_ref._scene_scale())
            painter.setPen(QPen(QColor("#1565c0"), 1.0 / max(
                1e-6, self.canvas_ref._scene_scale())))
            painter.setBrush(QBrush(QColor("#ffffff")))
            for u in (0.0, uw):
                center = transform.map(QPointF(u, uh / 2.0))
                painter.drawEllipse(center, radius, radius)

    def _name_text(self):
        if self.kind in ("rail35", "fixterm"):
            return ""
        if self.kind == "duct":
            width = float(self.rec.get("width") or 0)
            return "%.1f" % width if width > 0 else ""
        return str(self.rec.get("label") or self.device.get("name") or "").strip()

    def _name_layout(self):
        """按设置的字号排版，较长的名称在图形外侧换行。"""
        name = self._name_text()
        if not name:
            return None
        bw = self._bw
        avail = max(24.0, bw - 4.0)
        style = name_style(self.rec, self.canvas_ref.default_text_style)
        font = QFont(style["font"])
        font.setPointSizeF(style["size"])
        fm = QFontMetricsF(font)
        text_w = fm.horizontalAdvance(name)
        one_line = text_w <= avail + 1e-6
        if one_line:
            h = fm.height()
            # 名称统一画在图形外侧上方，避免压住元件图片内容；
            # 上方越界时由 _clamp_name_rect 改到下方 / 贴板面顶部。
            rect = QRectF(2.0, -h - 1.0, max(avail, text_w + 2.0), h)
        else:
            # 保留完整型号，只有空格分隔的名称才按词换行。
            wrap_w = max(avail, *(fm.horizontalAdvance(token) + 2 for token in name.split()))
            bound = fm.boundingRect(
                QRectF(0.0, 0.0, wrap_w, 1000.0),
                int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft),
                name)
            rect = QRectF(2.0, -max(1.0, bound.height()) - 1.0,
                          wrap_w, max(1.0, bound.height()))
        return self._clamp_name_rect(rect), font, not one_line, name, style["color"]

    def _clamp_name_rect(self, rect):
        """文字框夹在画布可见范围内（不越出板面、不被裁掉）。"""
        canvas = self.canvas_ref
        board_w = float(getattr(canvas, "board_w", 0) or 0)
        board_h = float(getattr(canvas, "board_h", 0) or 0)
        if board_w <= 0 or board_h <= 0:
            return rect
        px, py = self.pos().x(), self.pos().y()
        if py + rect.top() < 0:
            # 上方越界：优先改到图形下方，下方也放不下就贴到板面顶部
            if py + self._bh + rect.height() + 2.0 <= board_h:
                rect.moveTop(self._bh + 2.0)
            else:
                rect.moveTop(-py + 1.0)
        if px + rect.left() < 0:
            rect.moveLeft(-px + 1.0)
        if px + rect.right() > board_w:
            rect.moveLeft(max(-px + 1.0, board_w - rect.width() - px - 1.0))
        return rect

    def _paint_name(self, painter):
        """元件名整条端子排只画一次，单节图不叠名字。"""
        info = getattr(self, "_name_info", None) or self._name_layout()
        if info is None:
            return
        rect, font, wrapped, name, color = info
        painter.setFont(font)
        painter.setPen(QColor(color))
        flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if wrapped:
            flags |= Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop
        self._paint_text(painter, rect, flags, name)

    def _paint_terminal_numbers(self, painter, uw, uh):
        if not self.is_terminal:
            return
        quantity = max(1, int(self.rec.get("quantity") or 1))
        if quantity <= 1:
            return
        sec_w = float(self.rec.get("single_w") or uw / quantity)
        sec_h = float(self.rec.get("single_h") or uh)
        painter.setPen(QColor(SECTION_INDEX_COLOR))
        painter.setFont(_section_font(sec_w, min(sec_h, uh)))
        for index in range(quantity):
            self._paint_text(
                painter,
                QRectF(index * sec_w, 0, sec_w, max(2.0, sec_h * 0.26)),
                Qt.AlignmentFlag.AlignCenter, str(index + 1))

    def draw_overlay_text(self, painter):
        """在场景所有图形之后绘制名称 / 备注，确保文字始终位于最上层。"""
        painter.save()
        painter.setTransform(self.sceneTransform(), True)
        if self.ghost_face:
            name = (self.rec.get("label") or self.device.get("name")
                    or layout_face_label(self.ghost_face))
            painter.setFont(QFont("Microsoft YaHei", 7))
            painter.setPen(QColor("#546e7a"))
            self._paint_text(
                painter,
                QRectF(2, -13, max(self._bw, 60.0), 12),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "%s（%s）" % (name, layout_face_label(self.ghost_face)))
        elif self.kind == "note":
            uw, uh = self.unrotated_box()
            self._paint_note(painter, uw, uh)
        else:
            uw, uh = self.unrotated_box()
            self._paint_terminal_numbers(painter, uw, uh)
            self._paint_name(painter)
        painter.restore()

    def _paint_note(self, painter, uw, uh):
        """A9：多行文字备注（字号 / 颜色 / 字体来自 points JSON）。"""
        style = _note_style(self.rec)
        painter.setPen(QColor(style.get("color") or "#212121"))
        painter.setFont(_note_font(style))
        self._paint_text(painter,
            QRectF(0, 0, uw, uh),
            int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignTop),
            style.get("text") or "")

    def _paint_device_layout(self, painter, rect):
        if not self.export_lines:
            painter.drawPixmap(rect, self.pixmap, QRectF(self.pixmap.rect()))
            return
        painter.setPen(QPen(QColor("#263238"), 0))
        width, height = rect.width(), rect.height()
        x, y = rect.x(), rect.y()
        for x1, y1, x2, y2 in self.export_lines:
            painter.drawLine(QPointF(x + x1 * width, y + y1 * height),
                             QPointF(x + x2 * width, y + y2 * height))

    def _paint_placeholder(self, painter, uw, uh):
        painter.setBrush(QBrush(QColor("#cfd4d8")))
        painter.setPen(QPen(QColor("#8d969c"), 0.5))
        painter.drawRect(QRectF(0, 0, uw, uh))
        painter.setPen(QColor("#424242"))
        painter.setFont(QFont("Microsoft YaHei", 7))
        self._paint_text(painter, QRectF(0, 0, uw, uh), Qt.AlignmentFlag.AlignCenter,
                         self.device.get("name") or "零部件")

    def _paint_text(self, painter, rect, flags, text):
        _paint_layout_text(painter, rect, flags, text, self.canvas_ref.dxf_text_sink)

    # ----- DN35 导轨 / 线槽 / 手动绘制 -----
    def _paint_rail(self, painter, uw, uh):
        # 蓝灰双色导轨：底色 + 上下两条亮/暗边线
        painter.setBrush(QBrush(QColor("#cfd8dc")))
        painter.setPen(QPen(QColor("#78909c"), 0))
        painter.drawRect(QRectF(0, 0, uw, uh))
        painter.setPen(QPen(QColor("#eceff1"), 0))
        painter.drawLine(QPointF(0, uh * 0.18), QPointF(uw, uh * 0.18))
        painter.setPen(QPen(QColor("#90a4ae"), 0))
        painter.drawLine(QPointF(0, uh * 0.82), QPointF(uw, uh * 0.82))
        # A1：12×4.8 腰孔，长边沿导轨长度方向（横向），孔间距 8mm
        sw, sh = RAIL_HOLE_LONG, RAIL_HOLE_SHORT
        painter.setBrush(QBrush(QColor("#fafcfd")))
        painter.setPen(QPen(QColor("#78909c"), 0))
        centers = []
        cx = RAIL_HOLE_MARGIN
        while cx <= uw - RAIL_HOLE_MARGIN + 1e-6:
            centers.append(cx)
            cx += RAIL_HOLE_PITCH
        if not centers:
            centers = [uw / 2.0]
        for cx in centers:
            if cx - sw / 2.0 < 0.5 or cx + sw / 2.0 > uw - 0.5:
                continue
            painter.drawRoundedRect(
                QRectF(cx - sw / 2.0, uh / 2.0 - sh / 2.0, sw, sh),
                sh / 2.0, sh / 2.0)

    def _paint_duct(self, painter, uw, uh):
        # 线槽原样式：浅灰底 + 两侧槽壁 + 中间高光 + 虚线中缝
        painter.setBrush(QBrush(QColor("#dce3e8")))
        painter.setPen(QPen(QColor("#90a4ae"), 0))
        painter.drawRect(QRectF(0, 0, uw, uh))
        wall = min(3.0, max(0.8, uh * 0.18))
        painter.setBrush(QBrush(QColor("#b0bec5")))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRect(QRectF(0, 0, uw, wall))
        painter.drawRect(QRectF(0, uh - wall, uw, wall))
        painter.setPen(QPen(QColor("#f4f7f9"), 0))
        painter.drawLine(QPointF(0, uh * 0.5), QPointF(uw, uh * 0.5))
        painter.setPen(QPen(QColor("#90a4ae"), 0, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(0, uh * 0.5), QPointF(uw, uh * 0.5))

    def _paint_fixterm(self, painter, uw, uh):
        """在二维图里逐节绘制固定端子 STP 的正交轮廓。"""
        q = max(1, int(self.rec.get("quantity") or 1))
        sw = uw / q
        lines = fixterm_layout_lines()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#1a1a1a"), 0))
        for i in range(q):
            offset = i * sw
            if not lines:
                painter.drawRect(QRectF(offset, 0, sw, uh))
            for x1, y1, x2, y2 in lines:
                painter.drawLine(QPointF(offset + x1 * sw / FIXTERM_W, uh - y1 * uh / FIXTERM_H),
                                 QPointF(offset + x2 * sw / FIXTERM_W, uh - y2 * uh / FIXTERM_H))

    def _paint_draw(self, painter, uw, uh):
        pts = _json_list(self.rec.get("points"))
        if len(pts) < 2:
            self._paint_placeholder(painter, uw, uh)
            return
        # B2：手动绘制的图形按自身包围盒非等比拉伸铺满设定的 宽×高
        sx_list = [float(p[0]) for p in pts]
        sy_list = [float(p[1]) for p in pts]
        x0, x1 = min(sx_list), max(sx_list)
        y0, y1 = min(sy_list), max(sy_list)
        kx = (uw / (x1 - x0)) if (x1 - x0) > 1e-9 else 1.0
        ky = (uh / (y1 - y0)) if (y1 - y0) > 1e-9 else 1.0

        def mape(p):
            return QPointF((float(p[0]) - x0) * kx,
                           uh - (float(p[1]) - y0) * ky)

        poly = QPolygonF([mape(p) for p in pts])
        painter.setBrush(QBrush(QColor(150, 150, 150, 30)))
        painter.setPen(QPen(QColor("#6d757c"), 0))
        painter.drawPolygon(poly)
        self._paint_baked_dims(painter, uh, _json_list(self.rec.get("dims")),
                               x0, y0, kx, ky)

    def _paint_baked_dims(self, painter, uh, dims, x0=0.0, y0=0.0, kx=1.0, ky=1.0):
        """绘制自定义孔位绘图导出的标注（la/lb/ext/text_pt 已烘焙）。

        B2：与图形一起按同一组缩放系数 (kx, ky) 拉伸，保证标注与图形重合。
        """
        if not dims:
            return
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)

        def mxy(x, y):
            return QPointF((float(x) - x0) * kx, uh - (float(y) - y0) * ky)

        for dim in dims:
            color = QColor("#00695c")
            style = dim.get("style") or {}
            font = apply_text_format(QFont(style.get("font") or "Microsoft YaHei"), style)
            font.setPixelSize(max(6, int(round(float(style.get("size") or 9)))))
            painter.setPen(QPen(color, 0))
            if dim.get("kind") != "text":
                ext = dim.get("ext") or []
                for i in range(0, len(ext) - 1, 2):
                    painter.drawLine(mxy(ext[i][0], ext[i][1]),
                                     mxy(ext[i + 1][0], ext[i + 1][1]))
                la, lb = dim.get("la"), dim.get("lb")
                if la and lb:
                    painter.drawLine(mxy(la[0], la[1]), mxy(lb[0], lb[1]))
            tp = dim.get("text_pt") or (0.0, 0.0)
            pt = mxy(tp[0], tp[1])
            text = str(dim.get("text") or "")
            self._draw_px_text(painter, pt.x(), pt.y(), text, font, color)
        painter.restore()

    def _draw_px_text(self, painter, x, y, text, font, color):
        """在场景坐标按固定屏幕字号居中绘制（与孔位图画布一致）。"""
        from .hole_panel import draw_screen_text
        view = self.canvas_ref
        draw_screen_text(painter, x, y, text, font, color, text_sink=view.dxf_text_sink,
                         reference_scale=view._scene_scale() if view.export_mode else None)

    # ----- 拖动 -----
    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            win = self.canvas_ref.window_ref
            if self.ghost_face:
                win.jump_to_item(self.ghost_face, self.rec.get("id"))
            else:
                win.edit_item(self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def hoverMoveEvent(self, event):
        if self.kind in ("rail35", "duct"):
            edge = self._resize_edge_at(event.pos())
            self.setCursor(Qt.CursorShape.SizeHorCursor if edge
                           else Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        if self.ghost_face:
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            was_selected = self.isSelected()
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.setSelected(not was_selected)
                if not self.isSelected():
                    event.accept()
                    return
            elif not was_selected:
                # 点击未选中的零件才重置选择；点击已选中的零件保留整组选择。
                scene = self.scene()
                if scene is not None:
                    scene.clearSelection()
                self.setSelected(True)
            if self.rec.get("locked"):
                self.canvas_ref.window_ref.show_status(
                    "该对象位置已锁定，右键「解锁位置」后可拖动。", warn=True)
                event.accept()
                return
            self._resize_edge = self._resize_edge_at(event.pos())
            if self._resize_edge is not None:
                self._resize_press = event.scenePos()
                self._resize_start_length = self.unrotated_box()[0]
                self._resize_start_center = QPointF(
                    self.pos().x() + self._bw / 2.0,
                    self.pos().y() + self._bh / 2.0)
                self._moved = False
                event.accept()
                return
            self._group_drag = len(self.canvas_ref.selected_items()) > 1
            if self._group_drag:
                self.canvas_ref.begin_group_drag(self)
            self._press_scene = event.scenePos()
            self._start_xy = (float(self.rec.get("x") or 0),
                              float(self.rec.get("y") or 0))
            self._moved = False
            event.accept()
            return
        # 右键交给视图做平移
        event.ignore()

    def mouseMoveEvent(self, event):
        if self._resize_press is not None:
            delta = event.scenePos() - self._resize_press
            if abs(delta.x()) > 0.3 or abs(delta.y()) > 0.3:
                self._moved = True
                self._dragging = True
            angle = math.radians(self.total_rotation())
            projected = delta.x() * math.cos(angle) + delta.y() * math.sin(angle)
            direction = 1.0 if self._resize_edge == "right" else -1.0
            self._resize_to(self._resize_start_length + direction * projected)
            self.update()
            event.accept()
            return
        if self._press_scene is None:
            return
        delta = event.scenePos() - self._press_scene
        if abs(delta.x()) > 0.3 or abs(delta.y()) > 0.3:
            if not self._moved:
                self._dragging = True
            self._moved = True
            self.update()
        nx = self._start_xy[0] + delta.x()
        ny = self._start_xy[1] - delta.y()
        if self._group_drag:
            self.canvas_ref.move_group(delta.x(), -delta.y(),
                                       snap=self.canvas_ref.snap_on)
        else:
            self.canvas_ref.move_item_to(self, nx, ny,
                                         snap=self.canvas_ref.snap_on, warn=False)
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._resize_press is not None:
            if self._moved:
                self.canvas_ref.commit_item(self, warn=False)
                self.canvas_ref.window_ref._refresh_aux()
                self.canvas_ref.window_ref.show_status(
                    "%s长度：%.1f mm" % (
                        "导轨" if self.kind == "rail35" else "线槽",
                        float(self.rec.get("length") or 0)))
            self._resize_press = None
            self._resize_edge = None
            self._resize_start_center = None
            self._dragging = False
            self._moved = False
            self.update()
            event.accept()
            return
        if self._press_scene is not None and self._moved:
            if self._group_drag:
                self.canvas_ref.commit_group()
            else:
                self.canvas_ref.commit_item(self, warn=True)
        elif self._group_drag:
            self.canvas_ref.cancel_group_drag()
        self._press_scene = None
        self._dragging = False
        self._group_drag = False
        self.update()
        event.accept()

    def contextMenuEvent(self, event):
        if self.ghost_face:
            event.ignore()
            return
        self.canvas_ref.item_menu(self, event.screenPos())
        event.accept()


class _AuxList(QListWidget):
    """A3：辅件区域（导轨 / 线槽 / 固定端子）。

    只允许拖「待放置」行：拖到安装板上才生成真正的布局对象。
    「已放置」行来自版面已有对象，不能再拖（否则会重复生成）。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDragDropMode(QListWidget.DragDropMode.DragOnly)
        self.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.setAlternatingRowColors(True)

    def startDrag(self, actions):
        item = self.currentItem()
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not data or data[0] != "pending":
            return
        mime = QMimeData()
        mime.setData(AUX_MIME, str(data[1]).encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class _DeviceTree(QTreeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QTreeWidget.DragDropMode.DragOnly)
        self.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)

    def startDrag(self, actions):
        item = self.currentItem()
        pid = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(pid, int) or pid <= 0 or not (item.flags() & Qt.ItemFlag.ItemIsDragEnabled):
            return
        from PySide6.QtCore import QMimeData
        mime = QMimeData()
        mime.setData(PART_MIME, str(pid).encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


def _footprints_overlap(dx, dy, first, second, tolerance):
    """安装板 Y 轴向上，画布旋转角按顺时针计算。"""
    w, h, angle = first
    ow, oh, other_angle = second
    if min(w, h, ow, oh) <= 0:
        return False
    for axis in (angle, angle+90, other_angle, other_angle+90):
        rad = math.radians(axis)
        distance = abs(dx * math.cos(rad) - dy * math.sin(rad))
        a, b = math.radians(angle-axis), math.radians(other_angle-axis)
        extent = (abs(w*math.cos(a)) + abs(h*math.sin(a))
                  + abs(ow*math.cos(b)) + abs(oh*math.sin(b))) / 2
        if distance >= extent - tolerance:
            return False
    return True


class LayoutCanvas(QGraphicsView):
    """按 mm 坐标工作的画布；缩放只改变显示变换，不参与任何计算。"""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.window_ref = window
        self.default_text_style = default_name_style("layout", db=getattr(window, "db", None))
        self.scene_ref = QGraphicsScene(self)
        self.setScene(self.scene_ref)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setAcceptDrops(True)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self._bg_cfg = canvas_background.load("layout")
        self.export_mode = False
        self.dxf_text_sink = None
        self.setBackgroundBrush(QColor(theme.canvas(theme.current())["workspace"]))
        self.board_w = 0.0
        self.board_h = 0.0
        self.grid_on = True
        self.grid_step = 10.0
        self.snap_on = True
        self.items = []
        self._align_lines = []
        self._box_selecting = False
        self._box_start = None
        self._box_rect = QRectF()
        self._box_base = set()
        self._group_drag = None
        # C8：右键平移 / 滚轮缩放（可缩到很小）
        self._panning = False
        self._pan_last = None
        self._pan_moved = False
        # C7：标注模式（与自定义孔位绘制的标注同一套几何）
        self.dim_mode = False
        self.dimension_size = default_dimension_size(db=getattr(window, "db", None))
        self.dim_kind = "linear"
        self.dims = []
        self._anno_a = None
        self._anno_b = None
        self._anno_hover = None
        self._anno_placing = False
        self._dim_rects = []
        # B8：捕捉高亮；B10：当前选中的标注
        self._snap_mark = None
        self._sel_dim = None

    # ----- 板面 -----
    def refresh_dimension_style(self):
        self.dimension_size = default_dimension_size(db=getattr(self.window_ref, "db", None))
        self.viewport().update()

    def set_board(self, w, h):
        self.board_w, self.board_h = max(0.0, float(w)), max(0.0, float(h))
        # B9：场景比板面多留一圈空白，缩小到整板可见时右键仍能平移
        margin = max(self.board_w, self.board_h) * 0.5
        self.scene_ref.setSceneRect(
            QRectF(-margin, -margin,
                   self.board_w + 2 * margin, self.board_h + 2 * margin))
        self.items = []
        self._box_selecting = False
        self._box_start = None
        self._box_base = set()
        self._box_rect = QRectF()
        self._group_drag = None
        self._clear_align_lines()
        self.scene_ref.clear()
        self._anno_a = self._anno_b = self._anno_hover = None
        self._anno_placing = False
        self.viewport().update()
        self.fit_board()

    def fit_board(self):
        if self.board_w <= 0 or self.board_h <= 0:
            return
        self.fitInView(QRectF(0, 0, self.board_w, self.board_h),
                       Qt.AspectRatioMode.KeepAspectRatio)

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_board()

    def add_item(self, rec, device, pixmap, ghost_face=None):
        item = LayoutItem(self, rec, device, pixmap, ghost_face=ghost_face)
        self.scene_ref.addItem(item)
        self.items.append(item)
        return item

    def focus_item(self, rec_id):
        """A3：把视图居中到指定布局项（双击 / 跳转后调用）。"""
        for it in self.items:
            if it.ghost_face:
                continue
            if str(it.rec.get("id")) == str(rec_id):
                self.scene_ref.clearSelection()
                it.setSelected(True)
                self.centerOn(it)
                return it
        return None

    def clear_items(self):
        for it in list(self.items):
            self.scene_ref.removeItem(it)
        self.items = []

    def item_by_id(self, item_id):
        for it in self.items:
            if it.rec.get("id") == item_id:
                return it
        return None

    # ----- 网格 -----
    def drawBackground(self, painter, rect):
        pal = theme.canvas(theme.current())
        if self.export_mode:
            # 导出固定白纸 + 白底安装板，不受主题影响
            painter.fillRect(rect, QColor("#ffffff"))
            paper, grid = QColor("#ffffff"), QColor("#e3e7ec")
        else:
            painter.fillRect(rect, QColor(pal["workspace"]))
            # 背景图只铺在安装板之外，板面内保持纯色与网格。
            canvas_background.paint(
                painter, rect.united(self.sceneRect()), self._bg_cfg)
            paper, grid = QColor(pal["board_paper"]), QColor(pal["board_grid"])
        if self.board_w <= 0 or self.board_h <= 0:
            return
        board = QRectF(0, 0, self.board_w, self.board_h)
        # 安装底板：纸面色底 + 浅色网格
        painter.fillRect(board, paper)
        if not self.export_mode and self.grid_on and self.grid_step > 0:
            pen = QPen(grid, 0)
            painter.setPen(pen)
            x = 0.0
            while x <= self.board_w + 1e-6:
                painter.drawLine(QPointF(x, 0), QPointF(x, self.board_h))
                x += self.grid_step
            y = 0.0
            while y <= self.board_h + 1e-6:
                painter.drawLine(QPointF(0, y), QPointF(self.board_w, y))
                y += self.grid_step
        painter.setPen(QPen(QColor("#e04b1a"), 0))
        painter.drawRect(board)
        if self.export_mode:
            return
        painter.setPen(QColor("#cfd8dc"))
        painter.drawLine(QPointF(0, self.board_h / 2.0),
                         QPointF(self.board_w, self.board_h / 2.0))
        painter.drawLine(QPointF(self.board_w / 2.0, 0),
                         QPointF(self.board_w / 2.0, self.board_h))

    # ----- 标注（C7：与自定义孔位绘制的标注同一套） -----
    def set_dims(self, dims):
        use = []
        for dim in dims or []:
            rec = dict(dim)
            rec["a"] = _json_list(rec.get("a")) or [0.0, 0.0]
            rec["b"] = _json_list(rec.get("b")) or [0.0, 0.0]
            rec["offset"] = _json_list(rec.get("offset")) or [0.0, 0.0]
            use.append(rec)
        self.dims = use
        self._sel_dim = None
        self.viewport().update()

    def dim_value_text(self, dim):
        a, b = dim["a"], dim["b"]
        if dim.get("kind") == "linear":
            value = abs(b[0] - a[0]) if dim.get("axis") == "x" else abs(b[1] - a[1])
        else:
            value = math.hypot(b[0] - a[0], b[1] - a[1])
        return "%.2f mm" % value

    def _scene_scale(self):
        imm = self.transform()
        return math.hypot(imm.m11(), imm.m12()) or 1.0

    def _anno_anchors(self):
        """标注可捕捉点：板边/板中心 + 各元件包围盒的边、角、中心。"""
        pts = [(0.0, 0.0), (self.board_w / 2.0, 0.0), (self.board_w, 0.0),
               (0.0, self.board_h / 2.0), (self.board_w / 2.0, self.board_h / 2.0),
               (self.board_w, self.board_h / 2.0), (0.0, self.board_h),
               (self.board_w / 2.0, self.board_h), (self.board_w, self.board_h)]
        for it in self.items:
            x, y = float(it.rec.get("x") or 0), float(it.rec.get("y") or 0)
            bw, bh = it.bbox_size()
            pts.extend([(x, y), (x + bw / 2.0, y), (x + bw, y),
                        (x, y + bh / 2.0), (x + bw / 2.0, y + bh / 2.0),
                        (x + bw, y + bh / 2.0), (x, y + bh),
                        (x + bw / 2.0, y + bh), (x + bw, y + bh)])
        return pts

    def _snap_pt(self, x, y):
        thr = 8.0 / max(1e-6, self._scene_scale())
        best = None
        for px, py in self._anno_anchors():
            dist = math.hypot(px - x, py - y)
            if dist <= thr and (best is None or dist < best[0]):
                best = (dist, px, py)
        if best:
            self._snap_mark = (best[1], best[2])
            return (best[1], best[2])
        self._snap_mark = None
        return (x, y)

    def _draw_snap_marks(self, painter):
        """B8：标注时把所有可捕捉点高亮出来，并放大当前吸附点。"""
        if not self.dim_mode or self.board_w <= 0 or self.board_h <= 0:
            return
        scale = max(1e-6, self._scene_scale())
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor("#1e88e5"), 0))
        painter.setBrush(QBrush(QColor("#ffffff")))
        r = 1.6 / scale
        for px, py in self._anno_anchors():
            painter.drawRect(QRectF(px - r, self.board_h - py - r, 2 * r, 2 * r))
        if self._snap_mark is not None:
            px, py = self._snap_mark
            cy = self.board_h - py
            painter.setPen(QPen(QColor("#d94f04"), 1.2 / scale))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            rr = 5.0 / scale
            painter.drawEllipse(QPointF(px, cy), rr, rr)
            painter.drawLine(QPointF(px - rr * 1.7, cy), QPointF(px + rr * 1.7, cy))
            painter.drawLine(QPointF(px, cy - rr * 1.7), QPointF(px, cy + rr * 1.7))
        painter.restore()

    def _anno_click(self, scene_pos):
        x = scene_pos.x()
        y = self.board_h - scene_pos.y()
        if self._anno_a is None:
            self._anno_a = self._snap_pt(x, y)
            self.window_ref.show_status(
                "标注起点：X=%.2f Y=%.2f，请点击第二点。" % self._anno_a)
        elif not self._anno_placing:
            self._anno_b = self._snap_pt(x, y)
            self._anno_placing = True
            self.window_ref.show_status("已选第二点，移动鼠标放置尺寸线后单击。")
        else:
            kind = self.dim_kind
            a, b = self._anno_a, self._anno_b
            if kind in ("x", "y"):
                axis = kind
                off = ((0.0, y - a[1]) if axis == "x"
                       else (x - a[0], 0.0))
            else:
                axis, off = placing_geometry(a, b, kind, x, y)
            self.window_ref.add_layout_dim(
                "linear" if kind in ("x", "y") else kind, axis, a, b, off)
            self._anno_a = self._anno_b = self._anno_hover = None
            self._anno_placing = False
        self.viewport().update()

    def _draw_item_text_overlay(self, painter):
        """图形 / 标注之后统一绘制对象文字，保证任何状态下都在最上层。"""
        for item in sorted(self.items, key=lambda value: value.zValue()):
            if item.isVisible():
                item.draw_overlay_text(painter)

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        self._draw_snap_marks(painter)
        if self._box_selecting and not self._box_rect.isEmpty():
            scale = max(1e-6, self._scene_scale())
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(QColor("#1565c0"), 1.2 / scale,
                                Qt.PenStyle.DashLine))
            fill = QColor("#1565c0")
            fill.setAlpha(28)
            painter.setBrush(fill)
            painter.drawRect(self._box_rect.normalized())
            painter.restore()
        if not self.dims and self._anno_a is None:
            self._draw_item_text_overlay(painter)
            return
        from .hole_panel import draw_screen_text
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont("Microsoft YaHei")
        font.setPixelSize(round(12 * self.dimension_size / DIMENSION_SIZE_DEFAULT))
        color = QColor("#00695c")
        self._dim_rects = []

        def P(pt):
            return QPointF(float(pt[0]), self.board_h - float(pt[1]))

        def draw_one(kind, axis, a, b, offset, text, dashed=False):
            la, lb, ext, text_pt = dimension_layout(a, b, kind, axis, offset)
            scale = max(1e-6, self._scene_scale())
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 0, Qt.PenStyle.DashLine if dashed
                                else Qt.PenStyle.SolidLine))
            for p0, p1 in ext:
                painter.drawLine(P(p0), P(p1))
            painter.setPen(QPen(color, 1.2 if dashed else 0.8))
            painter.drawLine(P(la), P(lb))
            ang = math.atan2(lb[1] - la[1], lb[0] - la[0])
            tick = 3.0 / scale
            nx, ny = -math.sin(ang) * tick, math.cos(ang) * tick
            for p in (la, lb):
                painter.drawLine(P((p[0] - nx, p[1] - ny)),
                                 P((p[0] + nx, p[1] + ny)))
            mid = P(text_pt)
            if kind == "linear" and axis == "y":
                # 竖排标注：向左旋转 90°，摆在尺寸线左侧
                painter.save()
                painter.translate(mid)
                painter.rotate(-90)
                tw, th = draw_screen_text(painter, 0.0, 0.0, text, font, color,
                                          text_sink=self.dxf_text_sink,
                                          reference_scale=scale if self.export_mode else None)
                painter.restore()
                box = QRectF(mid.x() - th / 2.0, mid.y() - tw / 2.0, th, tw)
            else:
                y = mid.y() - (QFontMetricsF(font).lineSpacing() / 2.0 + 2.0) / scale
                tw, th = draw_screen_text(painter, mid.x(), y, text, font, color,
                                          text_sink=self.dxf_text_sink,
                                          reference_scale=scale if self.export_mode else None)
                box = QRectF(mid.x() - tw / 2.0, y - th / 2.0, tw, th)
            pad = 4.0 / scale
            return box.adjusted(-pad, -pad, pad, pad)

        for dim in self.dims:
            kind = dim.get("kind") or "linear"
            axis = dim.get("axis") or "x"
            selected = (self._sel_dim is not None
                        and dim.get("id") == self._sel_dim.get("id"))
            old = color
            if selected:
                color = QColor("#d94f04")
            box = draw_one(kind, axis, dim["a"], dim["b"],
                           dim["offset"], self.dim_value_text(dim))
            color = old
            self._dim_rects.append((box, dim))
        if self._anno_a is not None:
            painter.setBrush(QBrush(QColor("#80cbc4")))
            painter.setPen(QPen(color, 0))
            painter.drawEllipse(P(self._anno_a), 3.5, 3.5)
            if self._anno_placing and self._anno_hover is not None:
                a, b = self._anno_a, self._anno_b
                hx, hy = self._anno_hover
                if self.dim_kind in ("x", "y"):
                    axis = self.dim_kind
                    off = ((0.0, hy - a[1]) if axis == "x"
                           else (hx - a[0], 0.0))
                    pkind = "linear"
                else:
                    pkind = self.dim_kind
                    axis, off = placing_geometry(a, b, pkind, hx, hy)
                if pkind == "linear":
                    value = (abs(b[0] - a[0]) if axis == "x"
                             else abs(b[1] - a[1]))
                else:
                    value = math.hypot(b[0] - a[0], b[1] - a[1])
                draw_one(pkind, axis, a, b, off,
                         "%.2f mm" % value, dashed=True)
        painter.restore()
        self._draw_item_text_overlay(painter)

    # ----- 吸附 / 夹回 -----
    def _clamp(self, x, y, bw, bh):
        max_x = max(0.0, self.board_w - bw)
        max_y = max(0.0, self.board_h - bh)
        nx, ny = min(max(0.0, x), max_x), min(max(0.0, y), max_y)
        return nx, ny, (abs(nx - x) > 1e-6 or abs(ny - y) > 1e-6)

    def _snap(self, item, x, y, bw, bh, ignore_items=()):
        """网格 + 其它零部件边缘/中心 + 板中心线；返回 (x, y, 对齐线)。"""
        lines = []
        if not self.snap_on:
            return x, y, lines
        ignored = set(ignore_items or ())
        others = [it for it in self.items if it is not item and it not in ignored and not it.ghost_face]
        x_anchors = [(x, "left"), (x + bw / 2.0, "center"), (x + bw, "right")]
        y_anchors = [(y, "bottom"), (y + bh / 2.0, "center"), (y + bh, "top")]
        x_targets = [0.0, self.board_w / 2.0, self.board_w]
        y_targets = [0.0, self.board_h / 2.0, self.board_h]
        for it in others:
            ox, oy = float(it.rec.get("x") or 0), float(it.rec.get("y") or 0)
            obw, obh = it.bbox_size()
            x_targets.extend([ox, ox + obw / 2.0, ox + obw])
            y_targets.extend([oy, oy + obh / 2.0, oy + obh])

        best_dx = None
        for anchor, _kind in x_anchors:
            for target in x_targets:
                d = target - anchor
                if abs(d) <= SNAP_MM and (best_dx is None or abs(d) < abs(best_dx[0])):
                    best_dx = (d, target)
        if best_dx is not None:
            x += best_dx[0]
            lines.append(("v", best_dx[1]))
        elif self.grid_on and self.grid_step > 0:
            x = round(x / self.grid_step) * self.grid_step

        best_dy = None
        for anchor, _kind in y_anchors:
            for target in y_targets:
                d = target - anchor
                if abs(d) <= SNAP_MM and (best_dy is None or abs(d) < abs(best_dy[0])):
                    best_dy = (d, target)
        if best_dy is not None:
            y += best_dy[0]
            lines.append(("h", best_dy[1]))
        elif self.grid_on and self.grid_step > 0:
            y = round(y / self.grid_step) * self.grid_step
        return x, y, lines

    def _show_align_lines(self, lines):
        self._clear_align_lines()
        pen = QPen(QColor("#e04b1a"), 0, Qt.PenStyle.DashLine)
        for direction, value in lines:
            if direction == "v":
                line = self.scene_ref.addLine(value, 0.0, value, self.board_h, pen)
            else:
                sy = self.board_h - value
                line = self.scene_ref.addLine(0.0, sy, self.board_w, sy, pen)
            line.setZValue(1000)
            self._align_lines.append(line)

    def _clear_align_lines(self):
        for line in self._align_lines:
            self.scene_ref.removeItem(line)
        self._align_lines = []

    def move_item_to(self, item, x, y, snap=True, warn=False):
        if item.rec.get("locked") and warn:
            self.window_ref.show_status(
                "该对象位置已锁定，右键「解锁位置」后再移动。", warn=True)
            return False
        bw, bh = item.bbox_size()
        lines = []
        if snap:
            x, y, lines = self._snap(item, x, y, bw, bh)
        nx, ny, clamped = self._clamp(x, y, bw, bh)
        item.rec["x"], item.rec["y"] = nx, ny
        item.refresh_from_record()
        self._show_align_lines(lines)
        if warn and clamped:
            self.window_ref.show_status("放置越界，已夹回板内。", warn=True)
        return clamped

    def begin_group_drag(self, anchor):
        """记录多选组的起始位置与整体包围盒。"""
        items = [it for it in self.selected_items()
                 if not it.ghost_face and not it.rec.get("locked")]
        if len(items) < 2:
            self._group_drag = None
            return
        starts = {}
        min_x = min_y = float("inf")
        max_x = max_y = float("-inf")
        for item in items:
            x = float(item.rec.get("x") or 0)
            y = float(item.rec.get("y") or 0)
            bw, bh = item.bbox_size()
            starts[item] = (x, y)
            min_x, min_y = min(min_x, x), min(min_y, y)
            max_x, max_y = max(max_x, x + bw), max(max_y, y + bh)
        self._group_drag = {
            "items": items,
            "starts": starts,
            "anchor": anchor,
            "bounds": (min_x, min_y, max_x, max_y),
        }
        self._clear_align_lines()

    def move_group(self, dx, dy, snap=True):
        """整组按同一位移移动，并保持成员之间的相对位置。"""
        group = self._group_drag
        if group is None:
            return False
        min_x, min_y, max_x, max_y = group["bounds"]
        width, height = max_x - min_x, max_y - min_y
        target_x, target_y = min_x + dx, min_y + dy
        lines = []
        if snap:
            target_x, target_y, lines = self._snap(
                group["anchor"], target_x, target_y, width, height,
                ignore_items=group["items"])
        target_x, target_y, _clamped = self._clamp(
            target_x, target_y, width, height)
        actual_dx, actual_dy = target_x - min_x, target_y - min_y
        for item, (start_x, start_y) in group["starts"].items():
            item.rec["x"], item.rec["y"] = start_x + actual_dx, start_y + actual_dy
            item.refresh_from_record()
        self._show_align_lines(lines)
        self.viewport().update()
        return True

    def commit_group(self):
        """提交整组移动；与组外正常零件重叠时整组退回原位。"""
        group = self._group_drag
        if group is None:
            return False
        items = group["items"]
        members = set(items)
        for item in items:
            if item.kind in ("rail35", "duct", "note", "fixterm"):
                continue
            hit = self.overlap_hit(
                float(item.rec.get("x") or 0),
                float(item.rec.get("y") or 0), *item.bbox_size(),
                exclude=item, exclude_items=members)
            if hit is not None:
                for member, (x, y) in group["starts"].items():
                    member.rec["x"], member.rec["y"] = x, y
                    member.refresh_from_record()
                self._clear_align_lines()
                self._group_drag = None
                self.viewport().update()
                self.window_ref.show_status(
                    "多选对象与「%s」重叠，已整组退回原位。"
                    % (hit.rec.get("label") or hit.device.get("name") or "零部件"),
                    warn=True)
                return False
        for item in items:
            self.window_ref.store.update_layout_item(
                item.rec["id"],
                x=item.rec["x"], y=item.rec["y"],
                rotation=item.rec.get("rotation") or 0,
                quantity=item.rec.get("quantity") or 1,
                length=item.rec.get("length") or 0,
                width=item.rec.get("width") or 0,
                single_w=item.rec.get("single_w") or 0,
                single_h=item.rec.get("single_h") or 0)
            item._last_commit = (item.rec["x"], item.rec["y"])
        self._clear_align_lines()
        self._group_drag = None
        self.window_ref._refresh_preview()
        self.window_ref.show_status("已一起移动 %d 个对象。" % len(items))
        return True

    def cancel_group_drag(self):
        self._clear_align_lines()
        self._group_drag = None

    def overlap_hit(self, x, y, bw, bh, exclude=None, exclude_items=(), footprint=None):
        """A2：落位碰撞检测；导轨 / 线槽 / 固定端子 / 文字备注允许互相叠放。"""
        ignored = set(exclude_items or ())
        for it in self.items:
            if it.ghost_face or it is exclude or it in ignored:
                continue
            if it.kind in ("rail35", "duct", "note", "fixterm"):
                # A3：固定端子允许与其它元件重叠，不参与碰撞检测
                continue
            ox = float(it.rec.get("x") or 0)
            oy = float(it.rec.get("y") or 0)
            obw, obh = it.bbox_size()
            tol = 0.2
            if (x < ox + obw - tol and ox < x + bw - tol
                    and y < oy + obh - tol and oy < y + bh - tol):
                # 包围盒相交只作初筛，旋转矩形还要沿两者的局部轴检查。
                shape = ((*exclude.unrotated_box(), exclude.total_rotation()) if exclude
                         else footprint or (bw, bh, 0))
                other = (*it.unrotated_box(), it.total_rotation())
                if _footprints_overlap(x + bw/2 - ox - obw/2, y + bh/2 - oy - obh/2,
                                       shape, other, tol):
                    return it
        return None

    def commit_item(self, item, warn=False):
        self._clear_align_lines()
        if warn and item.kind not in ("rail35", "duct", "note", "fixterm"):
            x, y = item.rec["x"], item.rec["y"]
            bw, bh = item.bbox_size()
            hit = self.overlap_hit(x, y, bw, bh, exclude=item)
            if hit is not None:
                # A2：与其他零部件重叠 → 退回上一次落位并提示
                lx, ly = getattr(item, "_last_commit", (x, y))
                item.rec["x"], item.rec["y"] = lx, ly
                item.refresh_from_record()
                self.window_ref.show_status(
                    "与「%s」重叠，已退回原位（零部件之间不允许重叠）。"
                    % (hit.rec.get("label") or hit.device.get("name") or "零部件"),
                    warn=True)
                return
            item._last_commit = (x, y)
        self.window_ref.store.update_layout_item(
            item.rec["id"], x=item.rec["x"], y=item.rec["y"],
            rotation=item.rec.get("rotation") or 0,
            quantity=item.rec.get("quantity") or 1,
            length=item.rec.get("length") or 0,
            width=item.rec.get("width") or 0,
            single_w=item.rec.get("single_w") or 0,
            single_h=item.rec.get("single_h") or 0)
        self.window_ref._refresh_preview()
        if warn:
            x, y = item.rec["x"], item.rec["y"]
            self.window_ref.show_status(
                "位置：X=%.1f mm  Y=%.1f mm（板左下角为原点）" % (x, y))

    # ----- 交互 -----
    def item_menu(self, item, screen_pos):
        menu = QMenu(self)
        act_prop = menu.addAction("属性…")
        db = self.window_ref.db
        did = item.rec.get("device_id")
        sync = None
        if (did and db.device_attachment_id(did, "__stp_mesh__")
                and db.layout_model_target(did)):
            sync = menu.addAction(i18n.tr("同步三维到通用库零部件"))
        act_rename = menu.addAction("改名…")
        act_rot = menu.addAction("旋转角度…")
        act_lock = menu.addAction("解锁位置" if item.rec.get("locked")
                                  else "锁定位置")
        menu.addSeparator()
        act_up = menu.addAction("上一层")
        act_down = menu.addAction("下一层")
        menu.addSeparator()
        act_copy = menu.addAction("复制")
        act_unplace = (menu.addAction(i18n.tr("停止放置"))
                       if item.kind in AUX_KINDS else None)
        act_del = menu.addAction("删除")
        chosen = menu.exec(screen_pos)
        if chosen is None:
            return
        if chosen is sync:
            with db.conn:
                updated = db.sync_layout_model(did)
            if updated:
                self.window_ref.layout_model_changed.emit(did)
                self.window_ref.show_status("已同步三维到关联的通用库零部件")
        elif chosen is act_prop:
            self.window_ref.edit_item(item)
        elif chosen is act_rename:
            self.window_ref.rename_item(item)
        elif chosen is act_rot:
            self.window_ref.rotate_item_dialog(item)
        elif chosen is act_lock:
            self.window_ref.toggle_lock(item)
        elif chosen is act_up:
            self.window_ref.shift_layer(1)
        elif chosen is act_down:
            self.window_ref.shift_layer(-1)
        elif chosen is act_copy:
            self.window_ref.copy_selected()
        elif chosen is act_unplace:
            self.window_ref._remove_aux(item.rec["id"], unplace=True)
        elif chosen is act_del:
            if item.kind in AUX_KINDS:
                self.window_ref._remove_aux(item.rec["id"])
            else:
                self.window_ref.delete_selected()

    def selected_items(self):
        return [it for it in self.items if it.isSelected()]

    def layout_item_at(self, view_pos):
        item = self.itemAt(view_pos)
        while item is not None and not isinstance(item, LayoutItem):
            item = item.parentItem()
        return item if isinstance(item, LayoutItem) and not item.ghost_face else None

    def _update_box_selection(self):
        rect = self._box_rect.normalized()
        hits = {item for item in self.items
                if not item.ghost_face and item.sceneBoundingRect().intersects(rect)}
        selected = self._box_base | hits
        for item in self.items:
            item.setSelected(not item.ghost_face and item in selected)
        self.viewport().update()

    def nearest_item_at(self, pt, tol=0.8):
        """B8：找到包围盒锚点最靠近某点的零部件（智能标注的驱动对象）。"""
        bx, by = float(pt[0]), float(pt[1])
        best = None
        for it in self.items:
            if it.rec.get("locked"):
                continue
            x, y = float(it.rec.get("x") or 0), float(it.rec.get("y") or 0)
            bw, bh = it.bbox_size()
            for ax, ay in ((x, y), (x + bw / 2.0, y), (x + bw, y),
                           (x, y + bh / 2.0), (x + bw / 2.0, y + bh / 2.0),
                           (x + bw, y + bh / 2.0), (x, y + bh),
                           (x + bw / 2.0, y + bh), (x + bw, y + bh)):
                d = math.hypot(ax - bx, ay - by)
                if d <= tol and (best is None or d < best[0]):
                    best = (d, it)
        return best[1] if best else None

    def dim_at(self, view_pos):
        """点中标注文字 → 返回对应标注记录。"""
        pt = self.mapToScene(view_pos)
        for box, dim in self._dim_rects:
            if box.adjusted(-3, -3, 3, 3).contains(pt):
                return dim
        return None

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            dim = self.dim_at(event.position().toPoint())
            if dim is not None:
                self.window_ref.edit_layout_dim(dim)
                event.accept()
                return
            item = self.itemAt(event.position().toPoint())
            if isinstance(item, LayoutItem) and item.kind == "note" \
                    and self.window_ref is not None:
                self.window_ref.edit_note(item)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        from .selection import is_select_all, select_scene_items
        if is_select_all(event) and select_scene_items(self.scene()):
            self.viewport().update()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            # B8：与孔位图一致，ESC 退出标注模式并清掉未完成的标注
            self._box_selecting = False
            self._box_start = None
            self._box_base = set()
            self._box_rect = QRectF()
            if self.dim_mode or self._anno_a is not None:
                self.window_ref.exit_layout_dim_mode()
            self._anno_a = self._anno_b = self._anno_hover = None
            self._anno_placing = False
            self.viewport().update()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete:
            if self._sel_dim is not None:
                dim = self._sel_dim
                self._sel_dim = None
                self.window_ref.delete_layout_dim(dim.get("id"))
                self.viewport().update()
                event.accept()
                return
            self.window_ref.delete_selected()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy) or (
                event.key() == Qt.Key.Key_C and
                event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.window_ref.copy_selected()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste) or (
                event.key() == Qt.Key.Key_V and
                event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.window_ref.paste_items()
            event.accept()
            return
        if event.key() == Qt.Key.Key_R:
            for it in self.selected_items():
                self.window_ref.rotate_item(it)
            event.accept()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if (event.mimeData().hasFormat(PART_MIME)
                or event.mimeData().hasFormat(AUX_MIME)):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if (event.mimeData().hasFormat(PART_MIME)
                or event.mimeData().hasFormat(AUX_MIME)):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        pos = self.mapToScene(event.position().toPoint())
        if event.mimeData().hasFormat(AUX_MIME):
            # A3：辅件从「辅件区域」拖到安装板才落位
            try:
                item_id = int(bytes(event.mimeData().data(AUX_MIME)).decode())
            except (ValueError, TypeError):
                return
            event.acceptProposedAction()
            self.window_ref.drop_aux(item_id, pos)
            return
        if not event.mimeData().hasFormat(PART_MIME):
            super().dropEvent(event)
            return
        try:
            part_id = int(bytes(event.mimeData().data(PART_MIME)).decode())
        except (ValueError, TypeError):
            return
        if part_id <= 0:
            event.ignore()
            return
        event.acceptProposedAction()
        self.window_ref.drop_part(part_id, pos)

    # ----- 缩放 / 平移（C8） -----
    def zoom_by(self, factor):
        cur = self._scene_scale()
        target = cur * factor
        lo, hi = 0.002, 120.0
        if target < lo:
            factor = lo / cur
        elif target > hi:
            factor = hi / cur
        if abs(factor - 1.0) < 1e-9:
            return
        self.scale(factor, factor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._panning = True
            self._pan_moved = False
            self._pan_last = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if self.dim_mode and event.button() == Qt.MouseButton.LeftButton:
            self._anno_click(self.mapToScene(event.position().toPoint()))
            event.accept()
            return
        # B10：先判断是否点到标注文字框，选中后可按 Delete 删除
        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.position().toPoint())
            for box, dim in self._dim_rects:
                if box.contains(scene_pos):
                    self._sel_dim = dim
                    self.scene_ref.clearSelection()
                    self.viewport().update()
                    event.accept()
                    return
            if self._sel_dim is not None:
                self._sel_dim = None
                self.viewport().update()
            if self.layout_item_at(event.position().toPoint()) is None:
                self._box_selecting = True
                self._box_start = scene_pos
                self._box_rect = QRectF(scene_pos, scene_pos)
                self._box_base = (set(self.selected_items())
                                  if event.modifiers()
                                  & Qt.KeyboardModifier.ControlModifier else set())
                if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self.scene_ref.clearSelection()
                self.viewport().update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._box_selecting and self._box_start is not None:
            pos = self.mapToScene(event.position().toPoint())
            self._box_rect = QRectF(self._box_start, pos).normalized()
            self._update_box_selection()
            event.accept()
            return
        if self._panning and self._pan_last is not None:
            pos = event.position().toPoint()
            delta = pos - self._pan_last
            self._pan_last = pos
            if abs(delta.x()) > 2 or abs(delta.y()) > 2:
                self._pan_moved = True
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        if self.dim_mode and self.board_w > 0 and self.board_h > 0:
            p = self.mapToScene(event.position().toPoint())
            # B8：实时吸附并高亮最近的捕捉点（第一点之前也显示）
            self._snap_pt(p.x(), self.board_h - p.y())
            if self._anno_a is not None:
                self._anno_hover = (p.x(), self.board_h - p.y())
            self.viewport().update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if (self._box_selecting
                and event.button() == Qt.MouseButton.LeftButton):
            pos = self.mapToScene(event.position().toPoint())
            self._box_rect = QRectF(self._box_start, pos).normalized()
            self._update_box_selection()
            self._box_selecting = False
            self._box_start = None
            self._box_base = set()
            self.viewport().update()
            self.window_ref.show_status(
                "框选完成：已选择 %d 个对象。" % len(self.selected_items()))
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton and self._panning:
            self._panning = False
            self._pan_last = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        if self._pan_moved:
            self._pan_moved = False
            event.accept()
            return
        scene_pos = self.mapToScene(event.pos())
        for box, dim in self._dim_rects:
            if box.contains(scene_pos):
                menu = QMenu(self)
                act_del = menu.addAction("删除标注")
                if menu.exec(event.globalPos()) is act_del:
                    self.window_ref.delete_layout_dim(dim.get("id"))
                event.accept()
                return
        super().contextMenuEvent(event)

    def wheelEvent(self, event):
        # 不需要 Ctrl：滚轮直接缩放（可缩到很小）
        self.zoom_by(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
        event.accept()


class ExportChooseDialog(QDialog):
    """B4：点击导出先弹版面选择框（与原理图导出选页一致）。"""

    def __init__(self, faces, current, kind, parent=None):
        super().__init__(parent)
        title = "PDF" if kind == "pdf" else "DXF"
        self.setWindowTitle("导出 %s：选择版面" % title)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("勾选要导出的版面（可多选）："))
        self._boxes = []
        for face in faces:
            cb = QCheckBox(layout_face_label(face))
            cb.setChecked(face == current)
            cb.setProperty("face", face)
            self._boxes.append(cb)
            lay.addWidget(cb)
        row = QHBoxLayout()
        b_all = QPushButton("全选")
        b_all.clicked.connect(self._check_all)
        b_none = QPushButton("全不选")
        b_none.clicked.connect(self._check_none)
        row.addWidget(b_all)
        row.addWidget(b_none)
        row.addStretch(1)
        lay.addLayout(row)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _check_all(self):
        for cb in self._boxes:
            cb.setChecked(True)

    def _check_none(self):
        for cb in self._boxes:
            cb.setChecked(False)

    def selected_faces(self):
        return [cb.property("face") for cb in self._boxes if cb.isChecked()]


class LayoutItemDialog(QDialog):
    """零部件属性：X/Y（板左下角为原点）、宽高、旋转角；端子排可改数量。"""

    def __init__(self, item, parent=None):
        super().__init__(parent)
        self.item = item
        self.setWindowTitle("零部件属性")
        form = QFormLayout(self)
        self.lbl_name = QLabel((item.rec.get("label") or item.device.get("name") or ""))
        self.sp_x = QDoubleSpinBox()
        self.sp_y = QDoubleSpinBox()
        for sp in (self.sp_x, self.sp_y):
            sp.setRange(-10000, 10000)
            sp.setDecimals(1)
            sp.setSuffix(" mm")
        self.sp_x.setValue(float(item.rec.get("x") or 0))
        self.sp_y.setValue(float(item.rec.get("y") or 0))
        self.cb_rot = QComboBox()
        for r in (0, 90, 180, 270):
            self.cb_rot.addItem("%d°" % r, r)
        self.cb_rot.setCurrentIndex(max(0, self.cb_rot.findData(
            int(round(float(item.rec.get("rotation") or 0))) % 360)))
        bw, bh = item.bbox_size()
        uw, uh = item.unrotated_box()
        self.lbl_size = QLabel("%.1f × %.1f mm" % (bw, bh))
        form.addRow("名称:", self.lbl_name)
        form.addRow("X（距板左边）:", self.sp_x)
        form.addRow("Y（距板下边）:", self.sp_y)
        form.addRow("旋转角:", self.cb_rot)
        form.addRow("显示尺寸:", self.lbl_size)
        self.sp_qty = self.sp_sw = self.sp_sh = None
        if item.is_terminal:
            self.sp_qty = QSpinBox()
            self.sp_qty.setRange(1, 1000)
            self.sp_qty.setValue(int(item.rec.get("quantity") or 1))
            self.sp_sw = QDoubleSpinBox()
            self.sp_sw.setRange(0, 500)
            self.sp_sw.setDecimals(1)
            self.sp_sw.setValue(float(item.rec.get("single_w") or 0))
            self.sp_sh = QDoubleSpinBox()
            self.sp_sh.setRange(0, 500)
            self.sp_sh.setDecimals(1)
            self.sp_sh.setValue(float(item.rec.get("single_h") or 0))
            form.addRow("端子数量:", self.sp_qty)
            form.addRow("单节宽度:", self.sp_sw)
            form.addRow("单节高度:", self.sp_sh)
            form.addRow(QLabel("端子排总长 %.1f×%d = %.1f mm" % (
                self.sp_sw.value(), self.sp_qty.value(),
                terminal_total_width(self.sp_qty.value(), self.sp_sw.value()))))
        elif item.kind == "rail35":
            self.sp_len = QDoubleSpinBox()
            self.sp_len.setRange(10, 5000)
            self.sp_len.setDecimals(1)
            self.sp_len.setSuffix(" mm")
            self.sp_len.setValue(max(10.0, float(
                item.rec.get("length") or uw)))
            form.addRow("导轨长度:", self.sp_len)
            form.addRow(QLabel("DN35 导轨高度固定为 35 mm。"))
        elif item.kind == "duct":
            self.sp_len = QDoubleSpinBox()
            self.sp_len.setRange(10, 5000)
            self.sp_len.setDecimals(1)
            self.sp_len.setSuffix(" mm")
            self.sp_len.setValue(max(10.0, float(
                item.rec.get("length") or uw)))
            self.sp_w = QDoubleSpinBox()
            self.sp_w.setRange(5, 500)
            self.sp_w.setDecimals(1)
            self.sp_w.setSuffix(" mm")
            self.sp_w.setValue(max(5.0, float(
                item.rec.get("width") or uh)))
            form.addRow("线槽长度:", self.sp_len)
            form.addRow("线槽宽度:", self.sp_w)
        elif item.kind == "fixterm":
            form.addRow(QLabel("固定端子为标准固定尺寸，不可调节长度或宽高。"))
        self.geometry_inputs = [("x", self.sp_x.value, self.sp_x.value()),
                                ("y", self.sp_y.value, self.sp_y.value()),
                                ("rotation", self.cb_rot.currentData, self.cb_rot.currentData())]
        if self.sp_qty is not None:
            self.geometry_inputs.extend(
                (key, spin.value, spin.value())
                for key, spin in (("quantity", self.sp_qty), ("single_w", self.sp_sw),
                                  ("single_h", self.sp_sh)))
        elif item.kind in ("rail35", "duct"):
            self.geometry_inputs.append(
                ("length", self.sp_len.value, self.sp_len.value()))
            if item.kind == "duct":
                self.geometry_inputs.append(
                    ("width", self.sp_w.value, self.sp_w.value()))
        self.name_style = NameStyleEditor(
            item.canvas_ref.default_text_style, self, override=item.rec.get("name_style") or "")
        form.addRow(i18n.tr("元件名称文字样式"), self.name_style)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def apply(self):
        changed = {key: get() for key, get, initial in self.geometry_inputs if get() != initial}
        self.item.rec.update(changed, name_style=self.name_style.stored_override())
        self.item.refresh_from_record()
        return bool(changed)


class RailDialog(QDialog):
    """DN35 导轨：只输入长度，高度固定 35mm。"""

    def __init__(self, parent=None, name="", length=200.0):
        super().__init__(parent)
        self.setWindowTitle("DN35 导轨")
        form = QFormLayout(self)
        self.ed_name = QLineEdit(name)
        self.sp_len = QDoubleSpinBox()
        self.sp_len.setRange(10, 5000)
        self.sp_len.setDecimals(1)
        self.sp_len.setSuffix(" mm")
        self.sp_len.setValue(max(10.0, float(length or 200.0)))
        form.addRow("名称:", self.ed_name)
        form.addRow("长度:", self.sp_len)
        form.addRow(QLabel("高 35 mm（DN35 标准导轨），图形按长度生成。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def values(self):
        return (self.ed_name.text().strip(), self.sp_len.value())


class DuctDialog(QDialog):
    """线槽：输入线槽宽度与长度。"""

    def __init__(self, parent=None, name="", width=40.0, length=300.0):
        super().__init__(parent)
        self.setWindowTitle("线槽")
        form = QFormLayout(self)
        self.ed_name = QLineEdit(name)
        self.sp_w = QDoubleSpinBox()
        self.sp_w.setRange(5, 500)
        self.sp_w.setDecimals(1)
        self.sp_w.setSuffix(" mm")
        self.sp_w.setValue(max(5.0, float(width or 40.0)))
        self.sp_len = QDoubleSpinBox()
        self.sp_len.setRange(10, 5000)
        self.sp_len.setDecimals(1)
        self.sp_len.setSuffix(" mm")
        self.sp_len.setValue(max(10.0, float(length or 300.0)))
        form.addRow("名称:", self.ed_name)
        form.addRow("线槽宽度:", self.sp_w)
        form.addRow("长度:", self.sp_len)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def values(self):
        return (self.ed_name.text().strip(), self.sp_w.value(),
                self.sp_len.value())


class FixTermDialog(QDialog):
    """A8：固定端子（E/UK 系列端板）——尺寸固定，只输入名称与数量。"""

    def __init__(self, parent=None, name="", quantity=1):
        super().__init__(parent)
        self.setWindowTitle("固定端子")
        form = QFormLayout(self)
        self.ed_name = QLineEdit(name)
        self.sp_qty = QSpinBox()
        self.sp_qty.setRange(1, 200)
        self.sp_qty.setValue(max(1, int(quantity or 1)))
        form.addRow("名称:", self.ed_name)
        form.addRow("数量:", self.sp_qty)
        form.addRow(QLabel(f"单节 {FIXTERM_W:g} × {FIXTERM_H:g} mm（深 {FIXTERM_D:g} mm），"
                           "按数量并排生成。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def values(self):
        return (self.ed_name.text().strip(), self.sp_qty.value())


def part_layout_suffix(db, part):
    """柜内零部件在树上的尺寸提示；返回 (后缀, 是否可拖入)。"""
    if part.get("category") == "cabinet_connector":
        model = str(part.get("device_name") or "").strip()
        return ("  (%s)" % model if model else ""), False
    device_id = part.get("device_id")
    dev = _device_for_layout(db, device_id) if device_id else None
    if dev is None:
        return "  未关联设备型号（不可布置）", False
    w, h = device_layout_dims(dev)
    if dev.get("category") == "terminal":
        qty = max(1, int(part.get("quantity") or 1))
        return "  端子 %d 节 · 单节 %.1f×%.1f" % (qty, w, h), True
    if w > 0 and h > 0:
        return "  %.1f×%.1f" % (w, h), True
    return "  缺少布局图宽高", True


def part_category_groups(parts):
    """柜内零部件按设备类别分组 → [(key, 组名, [part, ...])]。

    唯一分类来源：柜内布局的零部件树与孔位图的「柜内零件」都调用这里，
    不要在任一界面另写一套判断。顺序遵循 db.CATEGORIES，未知类别追加在后。
    """
    from .db import CATEGORIES, CATEGORY_NAMES
    groups = {}
    for part in parts:
        groups.setdefault(part.get("category") or "other", []).append(part)
    out = []
    for key, label in CATEGORIES:
        rows = groups.pop(key, [])
        if rows:
            out.append((key, category_presentation.label(key, label), rows))
    for key, rows in groups.items():
        label = (i18n.tr("柜子插头") if key == "cabinet_connector" else
                 category_presentation.label(key, CATEGORY_NAMES.get(key, key)))
        out.append((key, label, rows))
    return out


def cross_view_part_state(store, cabinet_id):
    """返回 (绿色零件 id 集合, 已关联孔位零件 id 集合)。

    布局图“已放置”和孔位图“已关联”共同决定两边零件是否为绿色。
    """
    placed = {int(rec.get("part_id") or 0)
              for rec in store.layout_items_all(cabinet_id)
              if str(rec.get("kind") or "device") != "note"}
    placed.discard(0)
    linked = set(store.hole_part_ids(cabinet_id))
    return placed | linked, linked


def _fill_part_tree(tree, db, parts, placed_ids=None):
    """只列当前柜子的柜内零部件（按设备类别分组），不混入设备库普通元件。

    C9：已放置在当前面上的零部件显示绿色，未放置的保持红色。
    分类顺序 / 组名来自 part_category_groups，与孔位图共用同一套分类来源。
    """
    placed = set(placed_ids or ())
    scroll_y = tree.verticalScrollBar().value()
    scroll_x = tree.horizontalScrollBar().value()
    tree.clear()

    def add_part(top, part):
        suffix, droppable = part_layout_suffix(db, part)
        it = QTreeWidgetItem(top, ["%s%s" % (part.get("name") or "", suffix)])
        it.setData(0, Qt.ItemDataRole.UserRole, part.get("id"))
        it.setData(0, Qt.ItemDataRole.UserRole + 1, part.get("device_id"))
        placed_now = int(part.get("id") or 0) in placed
        it.setForeground(0, QBrush(QColor("#2e7d32" if placed_now else theme.status_red())))
        if droppable:
            it.setToolTip(0, "拖入柜内安装板放置")
        else:
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            it.setToolTip(0, i18n.tr("柜子插头仅供查看，不能拖入布局图")
                          if part.get("category") == "cabinet_connector" else
                          i18n.tr("该零部件未关联设备型号，无法取得布局图与宽高"))
        return it

    for _key, label, rows in part_category_groups(parts):
        top = QTreeWidgetItem(tree, [label])
        top.setFlags(Qt.ItemFlag.ItemIsEnabled)
        for part in rows:
            add_part(top, part)
    tree.expandAll()
    tree.horizontalScrollBar().setValue(
        min(scroll_x, tree.horizontalScrollBar().maximum()))
    tree.verticalScrollBar().setValue(
        min(scroll_y, tree.verticalScrollBar().maximum()))


class _LayoutPreview(Cabinet3DView):
    """右上角三维预览：双击打开可旋转缩放的大窗口。

    与孔位图 / 三维大窗共用同一套鼠标手势（方向、灵敏度见 cabinet_3d），
    这里不再单独维护旋转方向。
    """

    def __init__(self, opener):
        super().__init__(cache_frame=True)
        self._opener = opener
        self.view_controls = self.add_axial_controls()

    def mouseDoubleClickEvent(self, event):
        if self._opener is not None:
            self._opener()
        event.accept()


class NoteDialog(QDialog):
    """A9：文字备注——多行文字，可改字号、颜色、字体。"""

    def __init__(self, parent=None, style=None):
        super().__init__(parent)
        self.setWindowTitle("文字备注")
        self.resize(420, 320)
        style = _note_style({"points": style or {}})
        self._color = QColor(style.get("color") or "#212121")
        form = QFormLayout(self)
        self.txt = QPlainTextEdit()
        self.txt.setPlainText(style.get("text") or "")
        self.txt.setPlaceholderText("可输入多行文字…")
        form.addRow("文字:", self.txt)
        self.cb_font = QFontComboBox()
        self.cb_font.setCurrentFont(QFont(style.get("font") or "Microsoft YaHei"))
        form.addRow("字体:", self.cb_font)
        self.format_buttons = TextFormatButtons(style, self, preview=self.txt)
        form.addRow(i18n.tr("文字格式"), self.format_buttons)
        self.sp_size = QDoubleSpinBox()
        self.sp_size.setRange(4.0, 200.0)
        self.sp_size.setDecimals(1)
        self.sp_size.setSingleStep(1.0)
        self.sp_size.setValue(float(style.get("size") or 12.0))
        form.addRow("字号:", self.sp_size)
        self.b_color = QPushButton()
        self.b_color.setAutoDefault(False)
        self.b_color.clicked.connect(self._pick_color)
        self._sync_color_btn()
        form.addRow("颜色:", self.b_color)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        form.addRow(btns)

    def _sync_color_btn(self):
        self.b_color.setText(self._color.name())
        self.b_color.setStyleSheet(
            "background:%s;color:%s;" % (
                self._color.name(),
                "#ffffff" if self._color.lightness() < 128 else "#212121"))

    def _pick_color(self):
        col = choose_color(self._color, self, "选择文字颜色")
        if col.isValid():
            self._color = col
            self._sync_color_btn()

    def value(self):
        return {"text": self.txt.toPlainText(),
                "size": float(self.sp_size.value()),
                "color": self._color.name(),
                "font": self.cb_font.currentFont().family(),
                **self.format_buttons.values()}


class CabinetLayoutWindow(QWidget):
    """柜内布局独立窗口。"""

    settings_requested = Signal()
    layout_model_changed = Signal(int)

    def __init__(self, db, cabinet_id=None, parent=None):
        super().__init__(parent)
        # 独立顶层窗口（与线束图一致），不再作为主界面的子控件显示
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.Window)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle("柜内布局")
        self.resize(1180, 780)
        self.db = db
        self.store = CabinetStore(db)
        self.clipboard = []
        self._pm_cache = {}
        self._pm_revision = 0
        self.current_cabinet_id = cabinet_id
        self.current_face = "back"

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("柜体:"))
        self.cb_cab = QComboBox()
        self.cb_cab.setFont(theme.cabinet_name_font())
        self.cb_cab.setMinimumWidth(180)
        toolbar.addWidget(self.cb_cab)
        toolbar.addWidget(QLabel("面:"))
        self.cb_face = QComboBox()
        toolbar.addWidget(self.cb_face)
        self.b_face = _push("板面设置…")
        toolbar.addWidget(self.b_face)
        self.b_rotate = _icon_push("rotate", "旋转：点击后输入自定义角度旋转选中对象")
        toolbar.addWidget(self.b_rotate)
        self.b_align_h = _icon_push(
            "align_h", "水平对齐：选中多个对象时，按第一个的水平中心对齐")
        self.b_align_v = _icon_push(
            "align_v", "垂直对齐：选中多个对象时，按第一个的垂直中心对齐")
        toolbar.addWidget(self.b_align_h)
        toolbar.addWidget(self.b_align_v)
        self.b_dim = _icon_push(
            "dim", "标注：与孔位图一致，点两点后移动鼠标落位，可捕捉端点/中心")
        self.b_dim.setCheckable(True)
        self.b_note = _icon_push(
            "text", "文字备注：添加多行文字，可改字号 / 颜色 / 字体；双击可编辑")
        self.b_up = _icon_push(
            "up", "上一层：把选中对象（元件 / 导轨 / 线槽 / 文字备注）抬高一层")
        self.b_down = _icon_push(
            "down", "下一层：把选中对象（元件 / 导轨 / 线槽 / 文字备注）降低一层")
        self.cb_dim = QComboBox()
        self.cb_dim.addItem("线性", "linear")
        self.cb_dim.addItem("对齐", "aligned")
        self.cb_dim.setCurrentIndex(max(0, self.cb_dim.findData(
            QSettings().value("ui/layout_dim_kind", "linear"))))
        self.cb_dim.setToolTip("标注类型：线性（水平/垂直）或对齐（两点直线距离）")
        toolbar.addWidget(self.b_dim)
        toolbar.addWidget(self.cb_dim)
        toolbar.addWidget(self.b_note)
        toolbar.addWidget(self.b_up)
        toolbar.addWidget(self.b_down)
        toolbar.addStretch(1)
        self.b_settings = _icon_push("settings", "打开开孔与布局图设置")
        self.b_settings.clicked.connect(lambda: self.settings_requested.emit())
        toolbar.addWidget(self.b_settings)

        # B7/B4：第一排最右放导出；第二排只放视图与三维工具
        self.chk_grid = _icon_push("grid", "网格显示开关")
        self.chk_grid.setCheckable(True)
        settings = QSettings()
        self.chk_grid.setChecked(settings.value("ui/layout_grid_visible", True, type=bool))
        self.cb_step = QComboBox()
        for v in (1, 5, 10):
            self.cb_step.addItem("%d mm" % v, v)
        self.cb_step.setCurrentIndex(self.cb_step.findData(
            settings.value("ui/layout_grid_step", 10, type=int)))
        if self.cb_step.currentIndex() < 0:
            self.cb_step.setCurrentIndex(2)
        self.chk_snap = _icon_push(
            "snap", "捕捉：拖动时吸附到网格、其它零部件边缘/中心与板中心线")
        self.chk_snap.setCheckable(True)
        self.chk_snap.setChecked(settings.value("ui/layout_snap", True, type=bool))
        self.b_zoom_in = _icon_push("zoom_in", "放大")
        self.b_zoom_out = _icon_push("zoom_out", "缩小")
        self.b_fit = _icon_push("fit", "适应：把整块板铺满视图")
        self.b_3d_all = _push("整柜三维")
        self.b_3d_all.setToolTip("打开整个柜子的三维大图（可旋转 / 缩放 / 剖切）")
        self.b_3d_face = _push("本面三维")
        self.b_3d_face.setToolTip("只预览当前版面（安装板 / 零部件 / 孔位），不含柜壳")
        self.b_pdf = _push("导出 PDF")
        self.b_pdf.setToolTip("选择要导出的版面后导出 PDF")
        self.b_dxf = _push("导出 DXF")
        self.b_dxf.setToolTip("选择要导出的版面后导出 DXF")
        # 导出按钮固定在第一排最右侧，第二排只保留下方视图工具。
        toolbar.addWidget(self.b_pdf)
        toolbar.addWidget(self.b_dxf)

        viewbar = QHBoxLayout()
        viewbar.addStretch(1)
        for wgt in (self.b_3d_all, self.b_3d_face, self.chk_grid, self.cb_step,
                    self.chk_snap, self.b_zoom_in, self.b_zoom_out, self.b_fit):
            viewbar.addWidget(wgt)

        self.tree = _DeviceTree()
        self.canvas = LayoutCanvas(self)
        # C1：右上角三维预览（与孔位图一致）；双击可打开大图
        self.preview = _LayoutPreview(self.open_3d_window)
        self.preview.setMinimumSize(160, 120)
        self.preview.set_labels(False)
        self.preview.setToolTip(
            "柜内布局三维示意（安装板红色高亮）；左键旋转、右键平移、"
            "滚轮缩放、双击放大查看")
        from .hole_panel import PreviewBox
        self.preview_box = PreviewBox(self.canvas, self.preview)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(60)
        self._preview_timer.timeout.connect(self._rebuild_preview)
        self._hole_state_sig = None
        self._hole_state_timer = QTimer(self)
        self._hole_state_timer.setInterval(1000)
        self._hole_state_timer.timeout.connect(self._sync_hole_part_state)

        # C4：在柜内零件之上单独一框，放导轨 / 线槽 / 固定端子
        # A8：这一组只在柜内布局窗口出现，不进入原理图的元件列表
        self.box_shapes = QGroupBox(AUX_GROUP_TITLE)
        shapes_lay = QVBoxLayout(self.box_shapes)
        self.b_rail = _push("DN35 导轨…")
        self.b_rail.setToolTip("只输入长度，高固定 35mm，自动生成")
        self.b_duct = _push("线槽…")
        self.b_duct.setToolTip("输入线槽宽度与长度，自动生成")
        self.b_fixterm = _push("固定端子…")
        self.b_fixterm.setToolTip(
            f"固定端子：单节 {FIXTERM_W:g} × {FIXTERM_H:g} mm，可输入数量")
        shapes_lay.addWidget(self.b_rail)
        shapes_lay.addWidget(self.b_duct)
        shapes_lay.addWidget(self.b_fixterm)

        side = QVBoxLayout()
        side.setContentsMargins(0, 0, 0, 0)
        side.addWidget(self.box_shapes)
        self.lbl_parts = QLabel("柜内零部件（拖入安装板）")
        self.lbl_parts.setWordWrap(True)
        # A3：辅件区域——新建的导轨 / 线槽 / 固定端子先落在这里，
        # 必须拖到安装板上才真正放置，避免一新建就叠在版面中央。
        self.lbl_aux = QLabel("辅件区域（拖动到安装板才落位）")
        self.lbl_aux.setWordWrap(True)
        self.lbl_aux.setProperty("muted", True)
        self.aux_list = _AuxList(self)
        self.aux_list.setToolTip("「已放置」是该柜子版面里已有的导轨 / 线槽 / 固定端子"
                                 "（重开工程后仍在），双击可跳到所在面；\n"
                                 "「待放置」是新建后还没落位的辅件，拖到安装板上即可落位。")
        self.aux_list.itemDoubleClicked.connect(self._aux_double_clicked)
        self.aux_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.aux_list.customContextMenuRequested.connect(self._aux_menu)
        self.left_splitter = QSplitter(Qt.Orientation.Vertical)
        self.left_splitter.setChildrenCollapsible(False)
        for label, view in ((self.lbl_parts, self.tree), (self.lbl_aux, self.aux_list)):
            section = QWidget()
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.addWidget(label)
            section_layout.addWidget(view, 1)
            self.left_splitter.addWidget(section)
        self.left_splitter.setSizes([400, 132])
        splitter_state = settings.value("ui/layout_left_splitter_state")
        if splitter_state is not None:
            try:
                self.left_splitter.restoreState(splitter_state)
            except (TypeError, RuntimeError):
                pass
        self.left_splitter.splitterMoved.connect(
            lambda: settings.setValue("ui/layout_left_splitter_state", self.left_splitter.saveState()))
        side.addWidget(self.left_splitter, 1)
        body = QHBoxLayout()
        body.addLayout(side, 1)
        body.addWidget(self.canvas, 4)
        root = QVBoxLayout(self)
        self.layout_load_progress = LayoutLoadProgress(self)
        root.addWidget(self.layout_load_progress)
        root.addWidget(theme.drawing_toolbar(toolbar, viewbar))
        root.addLayout(body, 1)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        # 右下角工作计时（与主窗口共用同一进程时钟）
        self.work_timer_label = work_timer.WorkTimerLabel(self)
        bottom.addWidget(self.work_timer_label)
        root.addLayout(bottom)

        self.cb_cab.currentIndexChanged.connect(self._on_cabinet_changed)
        self.cb_face.currentIndexChanged.connect(self._on_face_changed)
        self.b_face.clicked.connect(self._edit_face)
        self.b_rotate.clicked.connect(self.rotate_selected)
        self.b_align_h.clicked.connect(lambda: self.align_selected("h"))
        self.b_align_v.clicked.connect(lambda: self.align_selected("v"))
        self.b_dim.toggled.connect(self._on_dim_toggled)
        self.b_note.clicked.connect(self.add_note)
        self.b_up.clicked.connect(lambda: self.shift_layer(1))
        self.b_down.clicked.connect(lambda: self.shift_layer(-1))
        self.canvas.dim_kind = self.cb_dim.currentData()
        self.cb_dim.currentIndexChanged.connect(self._on_dim_kind_changed)
        self.b_rail.clicked.connect(self.add_rail)
        self.b_duct.clicked.connect(self.add_duct)
        self.b_fixterm.clicked.connect(self.add_fixterm)
        self.b_pdf.clicked.connect(lambda: self._export_choose("pdf"))
        self.b_dxf.clicked.connect(lambda: self._export_choose("dxf"))
        self.b_3d_all.clicked.connect(self.open_3d_window)
        self.b_3d_face.clicked.connect(self.open_face_3d_window)
        self.canvas.grid_on = self.chk_grid.isChecked()
        self.canvas.grid_step = float(self.cb_step.currentData())
        self.canvas.snap_on = self.chk_snap.isChecked()
        self.chk_grid.toggled.connect(self._on_grid_changed)
        self.cb_step.currentIndexChanged.connect(self._on_grid_changed)
        self.chk_snap.toggled.connect(self._on_snap_changed)
        self.b_zoom_in.clicked.connect(lambda: self.canvas.zoom_by(1.2))
        self.b_zoom_out.clicked.connect(lambda: self.canvas.zoom_by(1 / 1.2))
        self.b_fit.clicked.connect(self.canvas.fit_board)
        self.preview_box.b_reset.clicked.connect(self._place_preview)

    # ----- 状态 -----
    def show_status(self, text, warn=False):
        if warn:
            logging.getLogger(__name__).info("%s", text)

    def _reload_background(self):
        self.canvas._bg_cfg = canvas_background.load("layout")
        self.canvas.viewport().update()

    def apply_ui_theme(self):
        """主题切换：刷新画布外围、局部按钮样式与列表颜色。"""
        self.canvas.setBackgroundBrush(
            QColor(theme.canvas(theme.current())["workspace"]))
        for button in self.findChildren(QToolButton):
            kind = button.property("layoutIcon")
            if kind:
                button.setIcon(_cmd_icon(kind))
                theme.style_toolbar_button(button)
        self.preview_box.apply_ui_theme()
        if getattr(self, "work_timer_label", None) is not None:
            self.work_timer_label.refresh()
        self.canvas.viewport().update()
        refresh_status_red(self.tree)

    def _current_cabinet(self):
        if self.current_cabinet_id is None:
            return None
        cab = self.db.get_cabinet(self.current_cabinet_id)
        if cab is None:
            return None
        # 旧工程未填尺寸：按 0 保留，提示用户填写
        return cab

    def refresh_cabinets(self, *, report=None):
        none_id = self.db.get_none_cabinet_id()
        cabs = [c for c in self.db.list_cabinets()
                if not (none_id is not None and int(c["id"]) == int(none_id))]
        cur = self.current_cabinet_id
        self.cb_cab.blockSignals(True)
        self.cb_cab.clear()
        for cab in cabs:
            w, h, d = (float(cab.get("w") or 0), float(cab.get("h") or 0),
                       float(cab.get("d") or 0))
            label = cab["name"]
            if w > 0 and h > 0 and d > 0:
                label += "  %.0f×%.0f×%.0f" % (w, h, d)
            self.cb_cab.addItem(label, cab["id"])
        if cabs:
            idx = self.cb_cab.findData(cur) if cur is not None else 0
            self.cb_cab.setCurrentIndex(max(0, idx))
            self.current_cabinet_id = self.cb_cab.currentData()
        else:
            self.current_cabinet_id = None
        self.cb_cab.blockSignals(False)
        self.reload(report=report)

    def _on_cabinet_changed(self, *_):
        self.current_cabinet_id = self.cb_cab.currentData()
        self.reload()
        self.refresh_devices()

    def set_cabinet(self, cabinet_id):
        """外部（主窗口）指定当前柜子并刷新布局。"""
        if cabinet_id is None:
            return
        self.current_cabinet_id = cabinet_id
        if self.isVisible():
            self._load_layout_for_display()

    def _on_face_changed(self, *_):
        self.current_face = self.cb_face.currentData() or "back"
        self.reload()
        self.refresh_devices()

    def _sync_face_options(self):
        """按当前开门方式重建面列表；双开门才有左门 / 右门。"""
        cab = self._current_cabinet()
        shell = (self.store.shell_config(self.current_cabinet_id)
                 if cab is not None else None)
        faces = layout_faces(shell)
        keys = [k for k, _ in faces]
        cur = self.current_face if self.current_face in keys else "back"
        self.cb_face.blockSignals(True)
        if [self.cb_face.itemData(i) for i in range(self.cb_face.count())] != keys:
            self.cb_face.clear()
            for key, label in faces:
                self.cb_face.addItem(label, key)
        self.cb_face.setCurrentIndex(max(0, self.cb_face.findData(cur)))
        self.cb_face.blockSignals(False)
        self.current_face = self.cb_face.currentData() or "back"

    def _on_grid_changed(self, *_):
        self.canvas.grid_on = self.chk_grid.isChecked()
        step = self.cb_step.currentData() or 10
        self.canvas.grid_step = float(step)
        settings = QSettings()
        settings.setValue("ui/layout_grid_visible", self.canvas.grid_on)
        settings.setValue("ui/layout_grid_step", step)
        self.canvas.viewport().update()

    def _on_snap_changed(self, on):
        self.canvas.snap_on = bool(on)
        QSettings().setValue("ui/layout_snap", self.canvas.snap_on)

    def refresh_devices(self, *, graphics_changed=False):
        """只列当前柜子的柜内零部件（不混入设备库普通元件）。"""
        if graphics_changed:
            getattr(self.db, "_mesh_cache", {}).clear()
            self._pm_cache.clear()
            self._pm_revision += 1
        cid = self.current_cabinet_id
        cab = self._current_cabinet()
        if cid is None or cab is None:
            _fill_part_tree(self.tree, self.db, [])
            self.lbl_parts.setText("柜内零部件（请先选择柜体）")
            return
        parts = self.db.list_cabinet_drawing_parts(cid)
        # A3：已放置状态按整个柜子统计（其它版面放过的也算已放置）
        # 两个库共用同一条状态链：孔位图里已关联过的零件，在布局图里也视为绿色。
        placed, linked_ids = cross_view_part_state(self.store, cid)
        self._hole_state_sig = frozenset(linked_ids)
        _fill_part_tree(self.tree, self.db, parts, placed)
        self.lbl_parts.setText(i18n.trf("柜内零部件 · {name}（{n} 个，拖入安装板）",
                                       name=cab.get("name") or "", n=len(parts)))
        if not parts:
            self.show_status("该柜子还没有柜内零部件，请先在「图纸导航 → 柜内零部件」中新建。",
                             warn=True)

    def _sync_hole_part_state(self):
        """孔位图关联变化后，刷新布局图中对应零件的绿色状态。"""
        cid = self.current_cabinet_id
        if cid is None or not self.isVisible():
            return
        linked = frozenset(self.store.hole_part_ids(cid))
        if linked == self._hole_state_sig:
            return
        self._hole_state_sig = linked
        self.refresh_devices()

    def _edit_face(self):
        if self.current_cabinet_id is None:
            return
        dlg = FaceConfigDialog(self.store, self.current_cabinet_id,
                               self.current_face, "layout", self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._sync_face_options()
            self.reload()
            self.refresh_devices()

    def _face_conf(self):
        return self.store.face_config(self.current_cabinet_id, self.current_face)

    # ----- 板面/内容 -----
    def reload(self, *, report=None):
        cab = self._current_cabinet()
        self.canvas.clear_items()
        self._sync_face_options()
        placed = self.store.layout_items_all(self.current_cabinet_id) if cab else []
        self._refresh_aux(placed)
        if report is not None:
            report(50)
        if cab is None:
            self.canvas.set_board(0, 0)
            if report is None:
                self._refresh_preview()
            self.show_status("无柜体", warn=True)
            return
        w, h, d = (float(cab.get("w") or 0), float(cab.get("h") or 0),
                   float(cab.get("d") or 0))
        if w <= 0 or h <= 0 or d <= 0:
            self.canvas.set_board(0, 0)
            if report is None:
                self._refresh_preview()
            self.show_status("柜体尺寸未填写", warn=True)
            return
        conf = self._face_conf()
        size = face_layout_size(cab, self.current_face, conf)
        if size is None:
            self.canvas.set_board(0, 0)
            if report is None:
                self._refresh_preview()
            self.show_status("%s：未设置安装板" % layout_face_label(self.current_face),
                             warn=True)
            return
        self.canvas.set_board(*size)
        for index, rec in enumerate(placed, 1):
            face_of = rec.get("face") or "back"
            self._add_item_from_record(
                rec, ghost_face=(face_of if face_of != self.current_face
                                 else None))
            if report is not None:
                report(50 + 15 * index // len(placed))
        self.canvas.set_dims(self.store.layout_dims(
            self.current_cabinet_id, self.current_face))
        if report is None:
            self._refresh_preview()
        self.show_status("%s · 板面 %.1f × %.1f mm · 对象 %d 个" % (
            layout_face_label(self.current_face), size[0], size[1],
            len(self.canvas.items)))

    def _add_item_from_record(self, rec, ghost_face=None, canvas=None):
        """按 kind 重建画布对象：普通元件取布局图，导轨 / 线槽 / 绘制走图形。"""
        canvas = canvas or self.canvas
        kind = rec.get("kind") or "device"
        if kind == "device":
            dev = self.db.get_device_full(rec.get("device_id"))
            if dev is None:
                return None
            pm = device_layout_pixmap(self.db, dev["id"], self._pm_cache)
            return canvas.add_item(rec, dev, pm, ghost_face=ghost_face)
        return canvas.add_item(rec, {}, QPixmap(), ghost_face=ghost_face)

    def jump_to_item(self, face, rec_id):
        """A3：双击零部件 → 切到它所在的版面并居中显示。"""
        if face and face != self.current_face:
            idx = self.cb_face.findData(face)
            if idx >= 0:
                self.cb_face.setCurrentIndex(idx)   # 触发 _on_face_changed → reload
        item = self.canvas.focus_item(rec_id)
        if item is not None:
            self.show_status("已转到 %s：%s" % (
                layout_face_label(face or self.current_face),
                item.rec.get("label") or item.device.get("name") or "零部件"))

    def _refresh_preview(self):
        if self.isVisible():
            self._preview_timer.start()

    def _rebuild_preview(self):
        """整柜轻量预览，只高亮当前面的安装板。"""
        cab = self._current_cabinet()
        w, h, d = (float((cab or {}).get("w") or 0),
                   float((cab or {}).get("h") or 0),
                   float((cab or {}).get("d") or 0))
        if cab is None or w <= 0 or h <= 0 or d <= 0:
            self.preview.set_scene(Scene())
            self.preview.set_highlight(None)
            return
        self.preview.set_scene(build_scene(
            self.db, self.store, self.current_cabinet_id,
            show_dims=False, show_hole_text=False, show_labels=False,
            hole_preview_tolerance=0.15, mesh_decimation=600))
        conf = self.store.face_config(self.current_cabinet_id,
                                      self.current_face) or {}
        has_panel = (bool(conf.get("has_panel"))
                     and float(conf.get("panel_w") or 0) > 0
                     and float(conf.get("panel_h") or 0) > 0)
        if has_panel:
            self.preview.set_highlight("panel:" + self.current_face,
                                       QColor("#d32f2f").getRgb()[:3])
        else:
            self.preview.set_highlight(None)

    def open_3d_window(self):
        """B4：双击预览打开大图，可旋转 / 缩放查看。"""
        if self.current_cabinet_id is None:
            return
        big = Cabinet3DWindow(self.db, self.current_cabinet_id, self,
                              annotations=False, fast_preview=True)
        big.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        big.show()
        big.raise_()
        self._big_3d = big

    def open_face_3d_window(self):
        """B7：只预览当前版面（不含柜壳）的三维大图。"""
        if self.current_cabinet_id is None:
            return
        big = Cabinet3DWindow(self.db, self.current_cabinet_id, self,
                              only_face=self.current_face, annotations=False,
                              fast_preview=True)
        big.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        big.show()
        big.raise_()
        self._big_3d = big

    # ================= B10：导出 PDF / DXF =================
    def _export_faces(self, all_faces, faces=None):
        if self.current_cabinet_id is None:
            self.show_status("请先选择柜体。", warn=True)
            return None, []
        cab = self.db.get_cabinet(self.current_cabinet_id) or {}
        available = self._generated_faces()
        requested = set(faces) if faces is not None else (
            set(available) if all_faces else {self.current_face})
        sel = [face for face in available if face in requested]
        if not sel:
            return cab, []
        return cab, sel

    def _export_choose(self, kind):
        """B4：点击导出先弹选择框，勾选要导出的版面。"""
        if self.current_cabinet_id is None:
            self.show_status("请先选择柜体。", warn=True)
            return
        faces = self._generated_faces()
        if not faces:
            QMessageBox.information(self, "导出柜内布局", "请先在板面设置中启用安装板并填写宽高。")
            return
        dlg = ExportChooseDialog(faces, self.current_face, kind, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        sel = dlg.selected_faces()
        if not sel:
            self.show_status("请至少选择一个版面。", warn=True)
            return
        if kind == "pdf":
            self.export_pdf(faces=sel)
        else:
            self.export_dxf(faces=sel)

    def _generated_faces(self):
        """按柜体面顺序返回已启用且尺寸有效的安装板。"""
        if self.current_cabinet_id is None:
            return []
        shell = self.store.shell_config(self.current_cabinet_id)
        out = []
        for face, _label in layout_faces(shell):
            conf = self.store.face_config(self.current_cabinet_id, face) or {}
            if face_layout_size(None, face, conf):
                out.append(face)
        return out

    def _face_export_metrics(self, cab, face):
        """导出板面尺寸必须与二维画布同一套坐标（A2）。

        以前这里用 face_hole_size（整面尺寸），画布用 face_layout_size
        （安装板尺寸），导出时再把安装板居中画出，但零部件仍按安装板
        局部坐标绘制，于是整体跑到左下角。现在统一按安装板尺寸出图，
        安装板原点即版面原点，与屏幕坐标完全一致。
        """
        shell = self.store.shell_config(self.current_cabinet_id)
        conf = self.store.face_config(self.current_cabinet_id, face) or {}
        size = face_layout_size(cab, face, conf)
        if size:
            return float(size[0]), float(size[1]), conf
        bw, bh = face_hole_size(cab, face, conf, shell)
        return bw, bh, conf

    def export_pdf(self, all_faces=False, faces=None):
        cab, faces = self._export_faces(all_faces, faces)
        if not faces:
            return
        default = project_filename(self.db, "%s-柜内布局.pdf" % (cab.get("name") or "柜体"))
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出柜内布局 PDF"), default, "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        try:
            with ExportProgress(self, "导出柜内布局 PDF") as progress:
                pages = self.export_pdf_to(path, faces=faces, progress=progress)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "导出柜内布局 PDF", export_error_message(exc, path))
            return
        self.show_status("已导出 %d 页柜内布局 PDF：%s" % (pages, path))

    def export_pdf_to(self, path, *, all_faces=False, faces=None, progress=None):
        cab, faces = self._export_faces(all_faces, faces)
        if not faces:
            return 0
        check_export_target(path)
        writer = QPdfWriter(str(path))
        self._render_export_strip(writer, cab, faces, progress=progress)
        return 1

    def _export_canvas(self, cab, face, w_px, h_px):
        """离屏 LayoutCanvas：PDF 直接复用画布绘制，不再用方块占位。

        与屏幕上的柜内布局画布使用同一个 LayoutItem.paint / drawBackground /
        drawForeground：
        - 元件图片、端子排分节与节序号、导轨腰孔、线槽槽壁、手动绘制图形；
        - 名称文字（自适应字号 + 绿色）、文字备注、标注与尺寸文字；
        导出只调整采样尺寸（w_px / h_px），不改变任何形状语义。
        """
        bw, bh, _conf = self._face_export_metrics(cab, face)
        view = LayoutCanvas(self)
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setBackgroundBrush(QColor("#ffffff"))
        # 导出不画编辑网格，也不使用屏幕主题色 / 背景图
        view.export_mode = True
        view.grid_on = False
        view.resize(max(1, int(w_px)), max(1, int(h_px)))
        view.set_board(bw, bh)
        for rec in self.store.layout_items(self.current_cabinet_id, face):
            self._add_item_from_record(rec, canvas=view)
        view.set_dims(self.store.layout_dims(
            self.current_cabinet_id, face))
        view.fit_board()
        # 保持尺寸文字相对于编辑画布的字号，不使用打印机的 DPI 推算。
        screen_scale = self.canvas._scene_scale()
        view.setTransform(QTransform().scale(screen_scale, screen_scale))
        return view, bw, bh

    def _paint_layout_canvas(self, painter, view, bw, bh, vw, vh,
                             ox=0.0, oy=0.0):
        """把画布的三段绘制（背景 / 场景对象 / 前景标注）画到任意画笔。

        PDF 导出与自检共用这一处；文字 / 图片 / 端子分节 / 导轨线槽全部
        沿用画布实现，只改变输出尺寸，不做任何形状简化。
        """
        sx, sy = vw / bw, vh / bh
        painter.save()
        painter.translate(ox, oy)
        painter.scale(sx, sy)
        view.drawBackground(painter, QRectF(0, 0, bw, bh))
        painter.restore()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        view.scene_ref.render(
            painter, QRectF(ox, oy, vw, vh), QRectF(0, 0, bw, bh),
            Qt.AspectRatioMode.IgnoreAspectRatio)
        painter.restore()
        painter.save()
        painter.translate(ox, oy)
        painter.scale(sx, sy)
        view.drawForeground(painter, QRectF(0, 0, bw, bh))
        painter.restore()

    def _render_export_strip(self, writer, cab, faces, *, dxf=False, progress=None):
        """One sheet, top-aligned faces, all at the original board scale."""
        from .layout_projection import LAYOUT_VECTOR_TAG

        margin, gap, top = 8.0, 20.0, 18.0
        offset = margin
        panels = []
        for face in faces:
            bw, bh, _ = self._face_export_metrics(cab, face)
            panels.append((face, offset, bw, bh))
            offset += bw + gap
        page_w = offset - gap + margin
        page_h = top + max(bh for _, _, _, bh in panels) + margin
        writer.setResolution(254)
        writer.setPageSize(QPageSize(QSizeF(page_w, page_h), QPageSize.Unit.Millimeter))
        writer.setPageMargins(QMarginsF())
        scale = writer.resolution() / 25.4
        boards, footprints, texts = [], [], []
        vectors = {}
        painter = QPainter()
        if not painter.begin(writer):
            raise OSError("无法写入柜内布局图。")

        def write_text(painter, baseline, text):
            if not text.strip():
                return
            if not dxf:
                painter.drawText(baseline, text)
                return
            matrix = painter.worldTransform()
            pos = matrix.map(baseline)
            run = matrix.map(baseline + QPointF(1, 0)) - pos
            rise = matrix.map(baseline + QPointF(0, 1)) - pos
            height = QFontMetricsF(painter.font()).capHeight()
            ink = painter.pen().color()
            texts.append((text, (pos.x() / scale, page_h - pos.y() / scale),
                          height * math.hypot(rise.x(), rise.y()) / scale,
                          math.degrees(math.atan2(-run.y(), run.x())),
                          (ink.red(), ink.green(), ink.blue())))

        try:
            for index, (face, x0, bw, bh) in enumerate(panels):
                if progress:
                    progress.stage(5 + (60 if dxf else 90) * index // len(panels),
                                   f"正在绘制布局图 {index + 1}/{len(panels)}…")
                vw, vh = bw * scale, bh * scale
                view, _, _ = self._export_canvas(cab, face, round(vw), round(vh))
                view.dxf_text_sink = write_text
                try:
                    if dxf:
                        for item in view.items:
                            device_id = item.rec.get("device_id")
                            if not device_id or item.pixmap.isNull():
                                continue
                            if device_id not in vectors:
                                image = device_layout_image(self.db, device_id)
                                vectors[device_id] = _json_list(image.text(LAYOUT_VECTOR_TAG))
                            item.export_lines = vectors[device_id]
                            w, h = item.unrotated_box()
                            box_w, box_h = item.bbox_size()
                            transform = QTransform().translate(
                                item.pos().x() + box_w / 2, item.pos().y() + box_h / 2
                            ).rotate(round(item.total_rotation())).translate(-w / 2, -h / 2)
                            corners = (transform.map(QPointF(x, y))
                                       for x, y in ((0, 0), (w, 0), (w, h), (0, h)))
                            footprints.append([(x0 + p.x(), page_h - top - p.y()) for p in corners])
                    self._paint_layout_canvas(painter, view, bw, bh, vw, vh, x0 * scale, top * scale)
                    font = QFont("Microsoft YaHei")
                    font.setPixelSize(round(5 * scale))
                    painter.setFont(font)
                    painter.setPen(QColor("#263238"))
                    title = layout_face_label(face)
                    title_width = QFontMetricsF(font).horizontalAdvance(title)
                    write_text(painter, QPointF(x0 * scale + (vw - title_width) / 2,
                                                (top - 5) * scale), title)
                    boards.append((x0, page_h - top - bh, bw, bh))
                finally:
                    view.deleteLater()
        finally:
            painter.end()
        return page_h, boards, footprints, texts

    def export_dxf(self, all_faces=False, faces=None):
        cab, faces = self._export_faces(all_faces, faces)
        if not faces:
            return
        default = project_filename(self.db, "%s-柜内布局.dxf" % (cab.get("name") or "柜体"))
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出柜内布局 DXF"), default, "DXF (*.dxf)")
        if not path:
            return
        if not path.lower().endswith(".dxf"):
            path += ".dxf"
        try:
            with ExportProgress(self, "导出柜内布局 DXF") as progress:
                images = self.export_dxf_to(path, faces=faces, progress=progress)
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("导出 DXF"), export_error_message(exc, path))
            return
        if images:
            QMessageBox.information(
                self, i18n.tr("导出 DXF"),
                i18n.tr("移动 DXF 时请同时移动同名的图片文件夹。"))

    def export_dxf_to(self, path, *, faces=None, all_faces=False, progress=None):
        from .cabinet_dxf import write_layout_dxf

        cab, faces = self._export_faces(all_faces, faces)
        if not faces:
            return None
        check_export_target(path)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        writer = QPdfWriter(buffer)
        height, boards, footprints, texts = self._render_export_strip(
            writer, cab, faces, dxf=True, progress=progress)
        pdf = bytes(buffer.data())

        def write():
            return write_layout_dxf(path, pdf, height, boards, footprints, texts)

        if progress:
            progress.stage(70, "正在写入布局 DXF 与图片…")
            return progress.write(write)
        return write()

    def _place_preview(self):
        box = getattr(self, "preview_box", None)
        if box is not None:
            box.restore()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_preview()

    def showEvent(self, event):
        super().showEvent(event)
        self._place_preview()
        self._load_layout_for_display()
        if not self._hole_state_timer.isActive():
            self._hole_state_timer.start()

    def _load_layout_for_display(self):
        self._preview_timer.stop()
        progress = self.layout_load_progress
        progress.start(
            (50, self._layout_images_job, self._apply_layout_images),
            (70, lambda: self.refresh_cabinets(report=progress.report)),
            (80, self.refresh_devices),
            (95, self._rebuild_preview),
            (100, self.preview.repaint),
        )

    def _layout_images_job(self):
        from .layout_projection import stp_image_from_data

        progress = self.layout_load_progress
        revision = self._pm_revision
        progress.report(5)
        placed = self.store.layout_items_all(self.current_cabinet_id) if self.current_cabinet_id else []
        models = {}
        for record in placed:
            device_id = record.get("device_id")
            if (record.get("kind") or "device") != "device" or not device_id:
                continue
            if device_id in models or device_id in self._pm_cache:
                continue
            aid = self.db.device_attachment_id(device_id, LAYOUT_ATT_PREFIX)
            if aid is None:
                continue
            device = self.db.get_device_full(device_id) or {}
            mesh_id = self.db.device_attachment_id(device_id, STP_MESH_PREFIX)
            mesh_name, mesh = self.db.get_attachment(mesh_id) if mesh_id is not None else (None, None)
            if mesh_name == "__stp_mesh__box.json":
                mesh = None
            _, preview = self.db.get_attachment(aid)
            models[device_id] = (mesh, preview, float(device.get("layout_w") or 0),
                                 float(device.get("layout_h") or 0))
        progress.report(15)

        def prepare(report):
            images = {}
            for index, (device_id, (mesh, preview, width, height)) in enumerate(models.items(), 1):
                image = stp_image_from_data(mesh, preview, width, height)
                images[device_id] = image if image is not None else _decode_image_data(preview)
                report(15 + 35 * index // len(models))
            return revision, images

        return prepare

    def _apply_layout_images(self, result):
        revision, images = result
        if revision == self._pm_revision:
            for device_id, image in images.items():
                self._pm_cache[device_id] = QPixmap.fromImage(image)

    def hideEvent(self, event):
        self._preview_timer.stop()
        self._hole_state_timer.stop()
        self.layout_load_progress.cancel()
        super().hideEvent(event)

    # ----- 放置 -----
    def drop_part(self, part_id, scene_pos):
        """柜内零部件拖入：解析所属设备后放置。"""
        if part_id <= 0:
            return None
        part = self.db.get_project_part(part_id)
        if part is None:
            self.show_status("零部件不存在，可能已被删除。", warn=True)
            return None
        device_id = part.get("device_id")
        if not device_id:
            msg = "该零部件未关联设备型号，无法取得布局图与宽高。"
            QMessageBox.warning(self, "柜内布局", msg)
            self.show_status(msg, warn=True)
            return None
        return self.drop_device(device_id, scene_pos,
                                label=part.get("name") or "",
                                default_qty=max(1, int(part.get("quantity") or 1)),
                                part_id=part_id)

    def drop_device(self, device_id, scene_pos, label=None, default_qty=1,
                    part_id=0):
        dev = _device_for_layout(self.db, device_id)
        if dev is None:
            return None
        conf = self._face_conf()
        err = placement_error(dev, conf, check_size=False)
        if err:
            QMessageBox.warning(self, "柜内布局", err)
            self.show_status(err, warn=True)
            return None
        # A3：同一个柜子的零部件只允许放置一次（不同版面共享同一份放置），
        # 再次拖入时直接跳到它已经所在的版面，而不是重复生成。
        for rec in self.store.layout_items_all(self.current_cabinet_id):
            if str(rec.get("kind") or "device") != "device":
                continue
            same = False
            if part_id:
                same = int(rec.get("part_id") or 0) == int(part_id)
            else:
                same = (str(rec.get("device_id")) == str(device_id)
                        and not int(rec.get("part_id") or 0))
            if same:
                msg = "「%s」已经放在「%s」版面，已为你跳转（同一柜子只放一次）。" % (
                    rec.get("label") or dev.get("name") or "零部件",
                    layout_face_label(rec.get("face")))
                self.show_status(msg, warn=True)
                self.jump_to_item(rec.get("face"), rec.get("id"))
                return None
        from .cabinet_3d import _stp_mesh
        model = None
        if _stp_mesh(self.db, device_id, max_faces=600) is None and not (
                float(dev.get("layout_d") or 0) > 0 and min(device_layout_dims(dev)) > 0):
            model = _choose_layout_model(self, dev)
            if model:
                w, h, depth = model[0]
                dev = dict(dev, layout_w=w, layout_h=h, layout_d=depth)
        err = placement_error(dev, conf)
        if err:
            QMessageBox.warning(self, "柜内布局", err)
            return None
        pm = device_layout_pixmap(self.db, device_id, self._pm_cache)
        is_term = dev.get("category") == "terminal"
        quantity, single_w, single_h = 1, 0.0, 0.0
        if is_term:
            # B9：不再弹宽高 / 个数输入，直接取零部件数据的端子数量与单节宽高
            quantity = max(1, int(default_qty or 1))
            single_w, single_h = device_layout_dims(dev)
            if single_w <= 0 or single_h <= 0:
                msg = "端子排缺少单节布局宽高：请先在设备库中填写柜内布局图宽高。"
                QMessageBox.warning(self, "柜内布局", msg)
                self.show_status(msg, warn=True)
                return None
        text = label or dev.get("name") or ""
        w, h = device_layout_dims(dev)
        if is_term:
            uw, uh = terminal_total_width(quantity, single_w), single_h
        else:
            uw, uh = w, h
        rotation = float(dev.get("layout_rot") or 0)
        bw, bh = rotated_size(uw, uh, rotation)
        x = scene_pos.x()
        y = self.canvas.board_h - scene_pos.y() - bh
        nx, ny, clamped = self.canvas._clamp(x, y, bw, bh)
        hit = self.canvas.overlap_hit(nx, ny, bw, bh, footprint=(uw, uh, rotation))
        if hit is not None:
            msg = ("与「%s」重叠：零部件之间不允许重叠，请换一个位置。"
                   % (hit.rec.get("label") or "零部件"))
            QMessageBox.warning(self, "柜内布局", msg)
            self.show_status(msg, warn=True)
            return None
        item_id = self.store.add_layout_item(
            self.current_cabinet_id, self.current_face, device_id,
            nx, ny, rotation=0, quantity=quantity,
            single_w=single_w if is_term else w,
            single_h=single_h if is_term else h,
            label=text, part_id=part_id, model=model)
        rec = self.store.layout_item(self.current_cabinet_id, item_id)
        if model:
            self._pm_cache.clear()
            self._pm_revision += 1
            dev = _device_for_layout(self.db, rec["device_id"])
            pm = device_layout_pixmap(self.db, rec["device_id"], self._pm_cache)
            self.layout_model_changed.emit(rec["device_id"])
        item = self.canvas.add_item(rec, dev, pm)
        # A6：新放置的对象单独选中，不叠加原有选择
        self.canvas.scene_ref.clearSelection()
        item.setSelected(True)
        # B3：延迟重建零件树，避免拖动源在 drop 事件中被清空导致后续无法再拖
        QTimer.singleShot(0, self.refresh_devices)
        self._refresh_preview()
        # E9：落位后立即重绘（端子排文字不必等滚轮/缩放才出现）
        self.canvas.scene_ref.update()
        self.canvas.viewport().update()
        if clamped:
            self.show_status("放置越界，已夹回板内。", warn=True)
        else:
            self.show_status("已放置 %s：X=%.1f Y=%.1f mm" % (text, nx, ny))
        return item

    # ----- 导轨 / 线槽 / 手动绘制（C4 / B1） -----
    def _auto_name(self, prefix, kind):
        used = [it.rec.get("label") or "" for it in self.canvas.items
                if (it.rec.get("kind") or "device") == kind]
        if kind in AUX_KINDS and self.current_cabinet_id is not None:
            used.extend(rec["label"] for rec in self.store.layout_items(
                self.current_cabinet_id, PENDING_AUX_FACE) if rec["kind"] == kind)
        index = 1
        while ("%s%d" % (prefix, index)) in used:
            index += 1
        return "%s%d" % (prefix, index)

    def _place_shape(self, kind, label, bw, bh, **extra):
        # A3：导轨 / 线槽 / 固定端子不直接落到版面，先进「辅件区域」，
        # 必须由用户拖到安装板上才生成（避免新建即压住已有零部件）。
        if kind in ("rail35", "duct", "fixterm"):
            return self._queue_aux(kind, label, bw, bh, **extra)
        return self._create_shape(kind, label, bw, bh, **extra)

    def _queue_aux(self, kind, label, bw, bh, **extra):
        """保存为当前柜子的待放置辅件。"""
        if self.current_cabinet_id is None:
            self.show_status("请先选择柜体。", warn=True)
            return
        self.store.add_layout_item(
            self.current_cabinet_id, PENDING_AUX_FACE, 0, 0, 0,
            single_w=bw, single_h=bh, label=label, kind=kind, **extra)
        self._refresh_aux()
        self.show_status("已加入辅件区域：%s（%s）。请按住拖到安装板上落位。"
                         % (label, ("%.1f × %.1f mm" % (bw, bh))))
        return None

    def _refresh_aux(self, placed=None):
        """投影当前柜子已放置和待放置的辅件记录。"""
        self.aux_list.clear()
        cid = self.current_cabinet_id
        if placed is None:
            placed = self.store.layout_items_all(cid) if cid is not None else []
        placed = [rec for rec in placed if rec.get("kind") in AUX_KINDS]
        pending = self.store.layout_items(cid, PENDING_AUX_FACE) if cid is not None else []
        for rec in placed:
            item = QListWidgetItem("已放置 · %s · %s（%.0f × %.0f）" % (
                layout_face_label(rec.get("face") or "back"),
                rec.get("label") or "辅件",
                float(rec.get("single_w") or 0),
                float(rec.get("single_h") or 0)))
            item.setData(Qt.ItemDataRole.UserRole,
                         ("placed", rec.get("id"), rec.get("face") or "back"))
            item.setForeground(QBrush(QColor(theme.palette(theme.current())["success"])))
            self.aux_list.addItem(item)
        for rec in pending:
            item = QListWidgetItem("待放置 · %s（%.0f × %.0f）" % (
                rec["label"], rec["single_w"], rec["single_h"]))
            item.setData(Qt.ItemDataRole.UserRole, ("pending", rec["id"]))
            item.setForeground(QBrush(QColor(theme.status_red())))
            self.aux_list.addItem(item)
        self.lbl_aux.setText(i18n.trf("辅件区域（已放置 {placed} · 待放置 {pending}）",
                                     placed=len(placed), pending=len(pending)))

    def _aux_menu(self, pos):
        row = self.aux_list.itemAt(pos)
        data = row.data(Qt.ItemDataRole.UserRole) if row is not None else None
        if not data:
            return
        state, item_id = data[:2]
        rec = self.store.layout_item(self.current_cabinet_id, item_id) or {}
        menu = QMenu(self.aux_list)
        edit = menu.addAction(i18n.tr("编辑尺寸…"))
        edit.setEnabled((rec.get("kind") or "") in ("rail35", "duct"))
        stop = menu.addAction(i18n.tr("停止放置")) if state == "placed" else None
        delete = menu.addAction(i18n.tr("删除"))
        chosen = menu.exec(self.aux_list.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is edit:
            self.edit_aux(item_id)
        elif chosen is stop:
            self._remove_aux(item_id, unplace=True)
        elif chosen is delete:
            self._remove_aux(item_id)

    def _remove_aux(self, item_id, *, unplace=False):
        rec = self.store.layout_item(self.current_cabinet_id, item_id)
        if rec is None or rec["kind"] not in AUX_KINDS:
            return
        placed = rec["face"] != PENDING_AUX_FACE
        if unplace:
            if not placed:
                return
            self.store.update_layout_item(item_id, face=PENDING_AUX_FACE)
        else:
            self.store.delete_layout_item(item_id)
        if placed:
            item = next((it for it in self.canvas.items if it.rec["id"] == item_id), None)
            if item is not None:
                self.canvas.scene_ref.removeItem(item)
                self.canvas.items.remove(item)
            self.canvas._clear_align_lines()
            self._refresh_preview()
        self._refresh_aux()
        label = rec["label"] or "辅件"
        status = ("已停止放置「{name}」，可从待放置列表重新拖入。"
                  if unplace else "已删除辅件「{name}」。")
        self.show_status(i18n.trf(status, name=label))

    def _aux_double_clicked(self, item):
        """双击辅件区域只编辑尺寸；落到安装板必须由用户拖动完成。"""
        data = item.data(Qt.ItemDataRole.UserRole) or ()
        if len(data) < 2:
            return
        self.edit_aux(data[1])

    def edit_aux(self, item_id):
        """编辑辅件参数：导轨调长度，线槽调长宽，固定端子保持固定尺寸。"""
        rec = self.store.layout_item(self.current_cabinet_id, item_id)
        if rec is None:
            self.show_status("辅件记录不存在，可能已被删除。", warn=True)
            return
        kind = rec.get("kind") or ""
        fields = None
        if kind == "rail35":
            dlg = RailDialog(self, rec.get("label") or "",
                             rec.get("length") or 200.0)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            label, length = dlg.values()
            fields = {"label": label, "length": length}
        elif kind == "duct":
            dlg = DuctDialog(self, rec.get("label") or "",
                             rec.get("width") or 40.0,
                             rec.get("length") or 300.0)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            label, width, length = dlg.values()
            fields = {"label": label, "width": width, "length": length}
        elif kind == "fixterm":
            self.show_status("固定端子使用标准固定尺寸，不能调节尺寸。",
                             warn=True)
            return
        else:
            return
        self.store.update_layout_item(item_id, **fields)
        rec.update(fields)
        canvas_item = next((it for it in self.canvas.items
                            if it.rec.get("id") == item_id), None)
        if canvas_item is not None:
            canvas_item.rec.update(fields)
            canvas_item.refresh_from_record()
            self.canvas._clear_align_lines()
        self._refresh_aux()
        self._refresh_preview()
        self.canvas.scene_ref.update()
        self.canvas.viewport().update()
        self.show_status("已更新「%s」：%s" % (
            fields.get("label") or "辅件",
            ("长度 %.1f mm" % fields["length"]) if kind == "rail35"
            else ("%.1f × %.1f mm" % (fields["length"], fields["width"]))))

    def drop_aux(self, item_id, scene_pos):
        """把待放置辅件移动到当前安装板，保留原记录与参数。"""
        if self.canvas.board_w <= 0 or self.canvas.board_h <= 0:
            self.show_status("当前面没有安装板，无法放置。", warn=True)
            return None
        rec = self.store.layout_item(self.current_cabinet_id, item_id)
        if rec is None or rec["face"] != PENDING_AUX_FACE or rec["kind"] not in AUX_KINDS:
            return None
        w, h, _ = _item_footprint(self.db, rec)
        bw, bh = rotated_size(w, h, rec["rotation"])
        x = scene_pos.x() - bw / 2.0
        y = self.canvas.board_h - scene_pos.y() - bh / 2.0
        nx, ny, _clamped = self.canvas._clamp(x, y, bw, bh)
        fields = dict(face=self.current_face, x=nx, y=ny)
        self.store.update_layout_item(item_id, **fields)
        rec.update(fields)
        item = self._add_item_from_record(rec)
        self.canvas.scene_ref.clearSelection()
        item.setSelected(True)
        self._refresh_aux()
        self._refresh_preview()
        self.show_status("已放置 %s：X=%.1f Y=%.1f mm" % (rec["label"], nx, ny))
        return item

    def _create_shape(self, kind, label, bw, bh, x=None, y=None, **extra):
        if self.canvas.board_w <= 0 or self.canvas.board_h <= 0:
            self.show_status("当前面没有安装板，无法放置。", warn=True)
            return None
        if x is None or y is None:
            x = max(0.0, (self.canvas.board_w - bw) / 2.0)
            y = max(0.0, (self.canvas.board_h - bh) / 2.0)
        nx, ny, _ = self.canvas._clamp(x, y, bw, bh)
        if kind not in ("rail35", "duct", "note", "fixterm"):
            hit = self.canvas.overlap_hit(nx, ny, bw, bh)
            if hit is not None:
                msg = ("与「%s」重叠：零部件之间不允许重叠，请换一个位置。"
                       % (hit.rec.get("label") or "零部件"))
                QMessageBox.warning(self, "柜内布局", msg)
                self.show_status(msg, warn=True)
                return None
        item_id = self.store.add_layout_item(
            self.current_cabinet_id, self.current_face, 0, nx, ny,
            rotation=0, single_w=bw, single_h=bh, label=label, kind=kind,
            **extra)
        rec = {"id": item_id, "cabinet_id": self.current_cabinet_id,
               "face": self.current_face, "device_id": 0, "x": nx, "y": ny,
               "rotation": 0, "scale": 1, "quantity": 1,
               "single_w": bw, "single_h": bh, "label": label, "kind": kind}
        rec.update(extra)
        item = self.canvas.add_item(rec, {}, QPixmap())
        self.canvas.scene_ref.clearSelection()
        item.setSelected(True)
        self._refresh_preview()
        self.show_status("已生成 %s：%.1f × %.1f mm" % (label, bw, bh))
        self.canvas.scene_ref.update()
        self.canvas.viewport().update()
        return item

    def add_rail(self):
        dlg = RailDialog(self, self._auto_name("导轨", "rail35"), 200.0)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, length = dlg.values()
        self._place_shape("rail35", name or self._auto_name("导轨", "rail35"),
                          length, 35.0, length=length)

    def add_duct(self):
        dlg = DuctDialog(self, self._auto_name("线槽", "duct"), 40.0, 300.0)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, width, length = dlg.values()
        self._place_shape("duct", name or self._auto_name("线槽", "duct"),
                          length, width, length=length, width=width)

    def add_fixterm(self):
        """固定端子按单节模型实际尺寸并排放置。"""
        dlg = FixTermDialog(self, self._auto_name("固定端子", "fixterm"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, qty = dlg.values()
        qty = max(1, int(qty or 1))
        self._place_shape("fixterm", name or self._auto_name("固定端子", "fixterm"),
                          FIXTERM_W * qty, FIXTERM_H, quantity=qty)

    def add_draw(self):
        """B1：与孔位图「自定义孔位绘制」共用同一个绘图窗口。"""
        if self.canvas.board_w <= 0 or self.canvas.board_h <= 0:
            self.show_status("当前面没有安装板，无法手动绘制。", warn=True)
            return
        dlg = CustomHoleDialog(self.store, self,
                               name=self._auto_name("绘制", "draw"),
                               save_template=False,
                               title="手动绘制（柜内布局）", name_label="零部件名称",
                               outline_target="layout")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._place_shape("draw", dlg.result_name or self._auto_name("绘制", "draw"),
                          dlg.result_w, dlg.result_h,
                          points=json.dumps(dlg.result_points, ensure_ascii=False),
                          dims=json.dumps(dlg.result_dims, ensure_ascii=False))

    # ----- 文字备注（A9） -----
    def add_note(self):
        if self.canvas.board_w <= 0 or self.canvas.board_h <= 0:
            self.show_status("当前面没有安装板，无法添加文字备注。", warn=True)
            return
        dlg = NoteDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        style = dlg.value()
        if not (style.get("text") or "").strip():
            self.show_status("文字为空，未添加备注。", warn=True)
            return
        w, h = _note_text_rect(style)
        x = max(0.0, (self.canvas.board_w - w) / 2.0)
        y = max(0.0, (self.canvas.board_h - h) / 2.0)
        pts = json.dumps(style, ensure_ascii=False)
        item_id = self.store.add_layout_item(
            self.current_cabinet_id, self.current_face, 0, x, y,
            label=style["text"], kind="note", points=pts)
        rec = {"id": item_id, "cabinet_id": self.current_cabinet_id,
               "face": self.current_face, "device_id": 0, "x": x, "y": y,
               "rotation": 0, "kind": "note", "label": style["text"],
               "points": pts}
        item = self.canvas.add_item(rec, {}, QPixmap())
        item.setSelected(True)
        self._refresh_preview()
        self.show_status("已添加文字备注：可拖动位置，双击可编辑文字 / 字号 / 颜色 / 字体。")

    def edit_note(self, item):
        style = _note_style(item.rec)
        dlg = NoteDialog(self, style)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        style = dlg.value()
        pts = json.dumps(style, ensure_ascii=False)
        self.store.update_layout_item(item.rec["id"], label=style["text"],
                                      points=pts)
        item.rec["label"] = style["text"]
        item.rec["points"] = pts
        item.refresh_from_record()
        self._refresh_preview()
        self.show_status("文字备注已更新。")

    # ----- 旋转 / 对齐 / 锁定（B5 / B6） -----
    def rotate_selected(self):
        sel = self.canvas.selected_items()
        if not sel:
            self.show_status("请先在安装板上选中要旋转的对象。", warn=True)
            return
        cur = float(sel[0].rec.get("rotation") or 0)
        angle, ok = QInputDialog.getDouble(
            self, "旋转角度", "输入旋转角度（度，逆时针为正）：",
            cur, -360.0, 360.0, 1)
        if not ok:
            return
        for item in sel:
            self.set_item_angle(item, angle)
        self.show_status("已把 %d 个对象旋转到 %.1f°" % (len(sel), angle))

    def shift_layer(self, delta):
        """A1：上一层 / 下一层（元件、导轨、线槽、文字备注都可用，层级持久化）。"""
        sel = self.canvas.selected_items()
        if not sel:
            self.show_status("请先在安装板上选中要调整层级的对象。", warn=True)
            return
        for item in sel:
            try:
                z = int(item.rec.get("z") or 0) + int(delta)
            except (TypeError, ValueError):
                z = int(delta)
            item.rec["z"] = z
            self.store.update_layout_item(item.rec["id"], z=z)
            item.refresh_from_record()
        self.canvas.scene_ref.update()
        self._refresh_preview()
        self.show_status("已调整 %d 个对象的层级（%s）"
                         % (len(sel), "上一层" if delta > 0 else "下一层"))

    def rotate_item_dialog(self, item):
        cur = float(item.rec.get("rotation") or 0)
        angle, ok = QInputDialog.getDouble(
            self, "旋转角度", "输入旋转角度（度，逆时针为正）：",
            cur, -360.0, 360.0, 1)
        if not ok:
            return
        self.set_item_angle(item, angle)
        self.show_status("已旋转到 %.1f°" % angle)

    def set_item_angle(self, item, angle):
        if item.rec.get("locked"):
            self.show_status("该对象位置已锁定，无法旋转。", warn=True)
            return
        item.rec["rotation"] = float(angle) % 360.0
        item.refresh_from_record()
        self.canvas.move_item_to(item, float(item.rec.get("x") or 0),
                                 float(item.rec.get("y") or 0),
                                 snap=False, warn=False)
        self.canvas.commit_item(item)
        self._refresh_preview()

    def align_selected(self, axis):
        sel = self.canvas.selected_items()
        if len(sel) < 2:
            self.show_status("请先选中至少两个对象再对齐。", warn=True)
            return
        ref = sel[0]
        rx, ry = float(ref.rec.get("x") or 0), float(ref.rec.get("y") or 0)
        rw, rh = ref.bbox_size()
        moved = 0
        for item in sel[1:]:
            if item.rec.get("locked"):
                continue
            bw, bh = item.bbox_size()
            if axis == "h":     # 水平对齐：垂直中心一致
                nx, ny = float(item.rec.get("x") or 0), ry + (rh - bh) / 2.0
            else:               # 垂直对齐：水平中心一致
                nx, ny = rx + (rw - bw) / 2.0, float(item.rec.get("y") or 0)
            self.canvas.move_item_to(item, nx, ny, snap=False, warn=False)
            self.canvas.commit_item(item)
            moved += 1
        self.show_status("已对齐 %d 个对象（基准：第一个选中对象）" % moved)

    def toggle_lock(self, item):
        locked = 0 if item.rec.get("locked") else 1
        item.rec["locked"] = locked
        self.store.update_layout_item(item.rec["id"], locked=locked)
        item.update()
        self.show_status("已%s位置：%s" % ("锁定" if locked else "解锁",
                                       item.rec.get("label") or "对象"))

    def rename_item(self, item):
        name, ok = QInputDialog.getText(
            self, "改名", "名称：", QLineEdit.EchoMode.Normal,
            item.rec.get("label") or "")
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        item.rec["label"] = name
        self.store.update_layout_item(item.rec["id"], label=name)
        item.refresh_from_record()
        if item.kind in AUX_KINDS:
            self._refresh_aux()
        self._refresh_preview()
        # E9：改名后立即重绘文字
        self.canvas.scene_ref.update()
        self.canvas.viewport().update()
        self.show_status("已改名为 %s" % name)

    # ----- 标注（C7） -----
    def _on_dim_toggled(self, on):
        self.canvas.dim_mode = bool(on)
        self.canvas._anno_a = self.canvas._anno_b = None
        self.canvas._anno_placing = False
        self.canvas._snap_mark = None
        self.canvas.setCursor(Qt.CursorShape.CrossCursor if on
                              else Qt.CursorShape.ArrowCursor)
        if on:
            self.show_status("标注：点击起点 → 点击终点 → 移动鼠标后单击落位。")
        self.canvas.viewport().update()

    def _on_dim_kind_changed(self, *_):
        self.canvas.dim_kind = self.cb_dim.currentData() or "linear"
        QSettings().setValue("ui/layout_dim_kind", self.canvas.dim_kind)

    def exit_layout_dim_mode(self):
        """B8：ESC 退出标注模式（图标按钮同步弹起）。"""
        self.b_dim.blockSignals(True)
        self.b_dim.setChecked(False)
        self.b_dim.blockSignals(False)
        self._on_dim_toggled(False)
        self.show_status("已退出标注模式。")

    def edit_layout_dim(self, dim):
        """B8：双击标注改数值 → 沿标注方向移动关联零部件（智能标注）。"""
        from PySide6.QtWidgets import QInputDialog
        if not dim:
            return
        a = list(_json_list(dim.get("a")) or [0.0, 0.0])
        b = list(_json_list(dim.get("b")) or [0.0, 0.0])
        kind = dim.get("kind") or "linear"
        axis = dim.get("axis") or "x"
        if kind == "linear":
            cur = abs(b[0] - a[0]) if axis == "x" else abs(b[1] - a[1])
        else:
            cur = math.hypot(b[0] - a[0], b[1] - a[1])
        value, ok = QInputDialog.getDouble(
            self, "标注设置", "尺寸 (mm)：", cur, 0.0, 100000.0, 2)
        if not ok or abs(value - cur) < 1e-9:
            return
        delta = value - cur
        item = self.canvas.nearest_item_at(b)
        ref_is_b = item is not None
        if item is None:
            item = self.canvas.nearest_item_at(a)
        if item is None:
            self.show_status("该标注没有关联零部件，只用于测量。", warn=True)
            return
        ox, oy = float(item.rec["x"]), float(item.rec["y"])
        if axis == "aligned":
            length = cur or 1.0
            ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
            if not ref_is_b:
                ux, uy = -ux, -uy
            shift = (ux * delta, uy * delta)
        elif axis == "x":
            sign = 1.0 if b[0] >= a[0] else -1.0
            shift = ((sign if ref_is_b else -sign) * delta, 0.0)
        else:
            sign = 1.0 if b[1] >= a[1] else -1.0
            shift = (0.0, (sign if ref_is_b else -sign) * delta)
        self.canvas.move_item_to(item, ox + shift[0], oy + shift[1],
                                 snap=False)
        self.canvas.commit_item(item)
        dx = float(item.rec["x"]) - ox
        dy = float(item.rec["y"]) - oy
        if ref_is_b:
            b = [b[0] + dx, b[1] + dy]
        else:
            a = [a[0] + dx, a[1] + dy]
        if kind == "linear":
            new_val = abs(b[0] - a[0]) if axis == "x" else abs(b[1] - a[1])
        else:
            new_val = math.hypot(b[0] - a[0], b[1] - a[1])
        self.store.update_layout_dim(dim["id"], a=a, b=b,
                                     text="%.2f mm" % new_val)
        self.canvas.set_dims(self.store.layout_dims(
            self.current_cabinet_id, self.current_face))
        self.show_status("已按标注把「%s」移动 %.2f mm，当前尺寸 %.2f mm" % (
            item.rec.get("label") or "零部件", dx or dy, new_val))

    def add_layout_dim(self, kind, axis, a, b, offset):
        if self.current_cabinet_id is None:
            return
        if kind == "linear":
            value = abs(b[0] - a[0]) if axis == "x" else abs(b[1] - a[1])
        else:
            value = math.hypot(b[0] - a[0], b[1] - a[1])
        self.store.add_layout_dim(self.current_cabinet_id, self.current_face,
                                  kind, axis, a, b, offset,
                                  "%.2f mm" % value)
        self.canvas.set_dims(self.store.layout_dims(
            self.current_cabinet_id, self.current_face))
        self.show_status("已添加标注：%.2f mm" % value)

    def delete_layout_dim(self, dim_id):
        if dim_id is None:
            return
        self.store.delete_layout_dim(dim_id)
        self.canvas.set_dims(self.store.layout_dims(
            self.current_cabinet_id, self.current_face))
        self.show_status("已删除标注")

    # ----- 编辑 -----
    def refresh_name_styles(self):
        self.canvas.default_text_style = default_name_style("layout", db=self.db)
        for item in self.canvas.items:
            item.refresh_from_record()

    def refresh_after_part_deleted(self, part_id):
        removed = [item for item in self.canvas.items if item.rec.get("part_id") == part_id]
        for item in removed:
            self.canvas.scene_ref.removeItem(item)
            self.canvas.items.remove(item)
        if removed:
            self.canvas._clear_align_lines()
            self._refresh_preview()
            for view in self.findChildren(Cabinet3DWindow):
                if view.isVisible() and view.cabinet_id == self.current_cabinet_id:
                    QTimer.singleShot(0, view, view.reload)
        self.refresh_devices()

    def edit_item(self, item):
        if item.kind == "note":
            self.edit_note(item)
            return
        dlg = LayoutItemDialog(item, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            geometry_changed = dlg.apply()
            self.store.update_layout_item(item.rec["id"], name_style=item.rec["name_style"])
            if not geometry_changed:
                return
            self.canvas.move_item_to(item, item.rec["x"], item.rec["y"],
                                     snap=self.canvas.snap_on, warn=True)
            self.canvas.commit_item(item)
            if item.kind in AUX_KINDS:
                self._refresh_aux()
            self.show_status("属性已更新：X=%.1f Y=%.1f 旋转=%d°" % (
                item.rec["x"], item.rec["y"],
                int(round(float(item.rec.get("rotation") or 0))) % 360))

    def rotate_item(self, item, quiet=False):
        rot = (int(round(float(item.rec.get("rotation") or 0))) + 90) % 360
        item.rec["rotation"] = rot
        item.refresh_from_record()
        self.canvas.move_item_to(item, item.rec["x"], item.rec["y"],
                                 snap=True, warn=True)
        self.canvas.commit_item(item)
        if not quiet:
            self.show_status("已旋转 %d°" % rot)

    def delete_selected(self):
        sel = self.canvas.selected_items()
        if not sel:
            return
        returned_aux = False
        for it in sel:
            rec = it.rec
            if it.kind in AUX_KINDS:
                self.store.update_layout_item(rec["id"], face=PENDING_AUX_FACE)
                returned_aux = True
            else:
                self.store.delete_layout_item(rec["id"])
            self.canvas.scene_ref.removeItem(it)
            if it in self.canvas.items:
                self.canvas.items.remove(it)
        if returned_aux:
            self._refresh_aux()
        self.canvas._clear_align_lines()
        self.refresh_devices()
        self._refresh_preview()
        # E9：删除后立即重绘，不必滚轮触发
        self.canvas.scene_ref.update()
        self.canvas.viewport().update()
        self.show_status("已删除 %d 个对象" % len(sel))

    def copy_selected(self):
        self.clipboard = []
        for it in self.canvas.selected_items():
            if int(it.rec.get("part_id") or 0) < 0:
                continue
            self.clipboard.append({
                "device_id": it.rec.get("device_id"),
                "x": it.rec.get("x"), "y": it.rec.get("y"),
                "rotation": it.rec.get("rotation") or 0,
                "quantity": it.rec.get("quantity") or 1,
                "single_w": it.rec.get("single_w") or 0,
                "single_h": it.rec.get("single_h") or 0,
                "label": it.rec.get("label") or "",
                "name_style": it.rec.get("name_style") or "",
                "kind": it.rec.get("kind") or "device",
                "length": it.rec.get("length") or 0,
                "width": it.rec.get("width") or 0,
                "points": it.rec.get("points") or "",
                "dims": it.rec.get("dims") or "",
                "part_id": it.rec.get("part_id") or 0,
            })
        if self.clipboard:
            self.show_status("已复制 %d 个对象" % len(self.clipboard))

    def paste_items(self):
        if not self.clipboard or self.current_cabinet_id is None:
            return
        conf = self._face_conf()
        pasted = 0
        for src in self.clipboard:
            kind = src.get("kind") or "device"
            dev = None
            if kind == "device":
                dev = self.db.get_device_full(src["device_id"])
                if dev is None or placement_error(dev, conf):
                    continue
            x = float(src["x"]) + 10.0
            y = float(src["y"]) - 10.0
            if kind == "device" and dev.get("category") == "terminal":
                bw = terminal_total_width(src["quantity"], src["single_w"])
                bh = float(src["single_h"] or 0)
            elif kind == "device":
                bw, bh = device_layout_dims(dev)
            else:
                bw, bh = float(src["single_w"] or 0), float(src["single_h"] or 0)
            bw, bh = rotated_size(bw, bh, src["rotation"])
            nx, ny, _clamped = self.canvas._clamp(x, y, bw, bh)
            item_id = self.store.add_layout_item(
                self.current_cabinet_id, self.current_face,
                (dev or {}).get("id") or 0, nx, ny,
                rotation=src["rotation"], quantity=src["quantity"],
                single_w=src["single_w"], single_h=src["single_h"],
                label=src["label"], kind=kind, length=src["length"],
                width=src["width"], points=src["points"], dims=src["dims"],
                part_id=src.get("part_id") or 0, name_style=src.get("name_style") or "")
            rec = self.store.layout_item(self.current_cabinet_id, item_id)
            pm = (device_layout_pixmap(self.db, dev["id"], self._pm_cache)
                  if kind == "device" else QPixmap())
            self.canvas.add_item(rec, dev or {}, pm)
            pasted += 1
        self.refresh_devices()
        self._refresh_preview()
        self.show_status("已粘贴 %d 个对象" % pasted)


def _push(text):
    from PySide6.QtWidgets import QPushButton
    return QPushButton(text)


def _cmd_icon(kind, color=None):
    """工具栏指令图标：线性风格；颜色跟随主题（深色主题自动换亮色）。"""
    stroke_width = theme.SECONDARY_TOOL_STROKE
    if kind == "settings":
        return drawing_icons.settings_icon(color, stroke_width=stroke_width)
    if kind == "rotate":
        return drawing_icons.rotate_icon(color, stroke_width=stroke_width)
    if kind in ("align_h", "align_v"):
        return drawing_icons.align_icon(kind[-1], color, stroke_width=stroke_width)
    if kind == "dim":
        return drawing_icons.dimension_icon(color, stroke_width=stroke_width)
    if kind == "text":
        return drawing_icons.mode_icon("text", color, stroke_width=stroke_width)
    if kind in ("zoom_in", "zoom_out", "fit"):
        return drawing_icons.tool_icon(kind, color, stroke_width=stroke_width)
    color = color or theme.tool_icon_color()
    def build(stroke):
        drawing = QPicture()
        p = theme.ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(color), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "grid":
            p.setPen(QPen(QColor(color), 1.0))
            for v in (4, 10, 16):
                p.drawLine(v, 3, v, 17)
                p.drawLine(3, v, 17, v)
        elif kind == "snap":
            # 磁吸：网格交点 + 小十字
            p.setPen(QPen(QColor(color), 1.0))
            p.drawLine(10, 3, 10, 17)
            p.drawLine(3, 10, 17, 10)
            p.setBrush(QBrush(QColor(color)))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(10, 10), 2.2, 2.2)
        elif kind == "mirror_x":
            # 兼容旧图标调用（界面已取消镜像功能）
            pen_dash = QPen(QColor(color), 1.0, Qt.PenStyle.DashLine)
            p.setPen(pen_dash)
            p.drawLine(2, 10, 18, 10)
            p.setPen(QPen(QColor(color), 1.4))
            p.setBrush(QBrush(QColor(color)))
            p.drawPolygon(QPolygonF([QPointF(5, 10), QPointF(10, 10), QPointF(7.5, 5)]))
            p.drawPolygon(QPolygonF([QPointF(10, 10), QPointF(15, 10), QPointF(12.5, 15)]))
        elif kind == "mirror_y":
            pen_dash = QPen(QColor(color), 1.0, Qt.PenStyle.DashLine)
            p.setPen(pen_dash)
            p.drawLine(10, 2, 10, 18)
            p.setPen(QPen(QColor(color), 1.4))
            p.setBrush(QBrush(QColor(color)))
            p.drawPolygon(QPolygonF([QPointF(10, 5), QPointF(10, 10), QPointF(5, 7.5)]))
            p.drawPolygon(QPolygonF([QPointF(10, 10), QPointF(10, 15), QPointF(15, 12.5)]))
        elif kind in ("up", "down"):
            if kind == "down":
                p.translate(20, 20)
                p.rotate(180)
            p.drawLine(QPointF(10, 16), QPointF(10, 4))
            p.drawPolyline([QPointF(5.5, 8.5), QPointF(10, 4), QPointF(14.5, 8.5)])
        p.end()
        return drawing

    return theme.vector_tool_icon(build, stroke_width=stroke_width)


def _icon_push(kind, tip):
    from PySide6.QtWidgets import QToolButton
    btn = QToolButton()
    btn.setProperty("layoutIcon", kind)
    btn.setIcon(_cmd_icon(kind))
    btn.setToolTip(tip)
    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    theme.style_toolbar_button(btn)
    return btn
