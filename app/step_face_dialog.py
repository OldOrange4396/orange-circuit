"""STP 导入：先预览模型，再分别点选「安装面」与「底面」，生成二维投影。

- 安装面：决定二维投影的朝外方向（投影的深度轴 / 观察方向）；
- 底面：决定二维图的上下方向，用来定位投影图。
两个面都选定后，按 (u, v, w) 正交基投影，得到二维轮廓与深度。
"""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF)
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QGridLayout,
                               QHBoxLayout, QLabel, QPushButton, QToolButton,
                               QVBoxLayout, QWidget)

from .cabinet_3d import pan_camera, rotate_camera, view_gesture_settings
from types import SimpleNamespace

from .step_io import (MIN_FACE_AREA, _face_tris, face_area, face_basis,
                      face_is_plane, face_usable, mesh_from_faces, part_face_mask)

# B4：选面对话框左上角的六个正交视图方向（世界坐标 x 右 / y 向内 / z 上）
VIEW_DIRS = (
    ("前", (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), "前视（从柜外看 +y）"),
    ("后", (0.0, -1.0, 0.0), (0.0, 0.0, 1.0), "后视（从柜内看 -y）"),
    ("左", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), "左视（从 -x 看向 +x）"),
    ("右", (-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), "右视（从 +x 看向 -x）"),
    ("俯", (0.0, 0.0, -1.0), (0.0, 1.0, 0.0), "俯视（从上往下）"),
    ("仰", (0.0, 0.0, 1.0), (0.0, -1.0, 0.0), "仰视（从下往上）"),
)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _norm(v):
    length = math.sqrt(_dot(v, v))
    if length < 1e-9:
        return (0.0, 0.0, 1.0)
    return (v[0] / length, v[1] / length, v[2] / length)


def _centroid(points):
    n = max(1, len(points))
    return (sum(p[0] for p in points) / n,
            sum(p[1] for p in points) / n,
            sum(p[2] for p in points) / n)


def prepare_face_preview(faces):
    """计算选面视图的数据，可在 STEP 读取线程中执行。"""
    visible = part_face_mask(faces)
    usable = [ok and face_usable(face) for face, ok in zip(faces, visible)]
    framed = [face for face, ok in zip(faces, visible) if ok] or faces
    xs = [p[0] for face in framed for p in face["poly"]]
    ys = [p[1] for face in framed for p in face["poly"]]
    zs = [p[2] for face in framed for p in face["poly"]]
    center = tuple((min(axis) + max(axis)) / 2 for axis in (xs, ys, zs))
    radius = max(1.0, 0.5 * math.sqrt(sum((max(axis) - min(axis)) ** 2
                                           for axis in (xs, ys, zs))))
    indices = [i for i, ok in enumerate(visible) if ok]
    fast = (sorted(indices, key=lambda i: face_area(faces[i]), reverse=True)[:1800]
            if len(indices) > 1800 else indices)
    centers = {i: _sub(_centroid(faces[i]["poly"]), center) for i in indices}
    return visible, usable, center, radius, indices, fast, centers


class _FaceView(QWidget):
    """STP 面的正交预览：左键旋转、滚轮缩放、点选面。"""

    def __init__(self, faces, parent=None, *, prepared=None):
        super().__init__(parent)
        self.faces = faces
        self.yaw = math.radians(-58.0)
        self.pitch = math.radians(24.0)
        self.zoom = 1.0
        # B1：自由旋转后的相机基（None 时由 yaw / pitch 推导）
        self._fwd = None
        self._up = None
        self._pan = (0.0, 0.0, 0.0)
        self.pick = None            # 最近点击的面
        self.install = None         # 安装面
        self.bottom = None          # 底面
        self.hover = None
        self.callback = None
        self.setMinimumSize(560, 400)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        (self.visible_faces, self.usable, self._center, self._radius,
         self._visible_indices, self._fast_indices, self._face_centers) = (
            prepare_face_preview(faces) if prepared is None else prepared)
        self._last = None
        self._press_position = None
        self._dragged = False
        self._projected_key = None
        self._projected = []
        self._pick_triangles = {}

    # ---- 相机 ----
    def _basis(self):
        """返回 (fwd, up)；显式基优先，保证可无死角自由旋转。"""
        if self._fwd is not None and self._up is not None:
            return self._fwd, self._up
        cp, sp = math.cos(self.pitch), math.sin(self.pitch)
        cy, sy = math.cos(self.yaw), math.sin(self.yaw)
        fwd = _norm((-cy * cp, -sy * cp, -sp))
        up = _norm(_cross(_norm(_cross(fwd, (0.0, 0.0, 1.0))), fwd))
        return fwd, up

    def _axes(self):
        fwd, up = self._basis()
        eye_dir = _mul(fwd, -1.0)
        right = _cross(fwd, up)
        if math.sqrt(_dot(right, right)) < 1e-6:
            right = _cross(fwd, (0.0, 0.0, 1.0))
        right = _norm(right)
        up = _norm(_cross(right, fwd))
        return eye_dir, right, up

    def _rotate(self, dx, dy):
        """与布局图和孔位图共用旋转方向设置。"""
        fwd, up = self._basis()
        camera = SimpleNamespace(fwd=fwd, up=up, yaw=self.yaw, pitch=self.pitch)
        invert_x, invert_y = view_gesture_settings()
        rotate_camera(camera, dx, dy, invert_x=invert_x, invert_y=invert_y)
        self._fwd, self._up = camera.fwd, camera.up
        self.yaw, self.pitch = camera.yaw, camera.pitch

    # ---- 交互 ----
    def set_view(self, fwd, up):
        """B4：切到指定正交视图（保留当前缩放）。"""
        self._fwd = _norm(fwd)
        self._up = _norm(up)
        self.yaw = math.atan2(-self._fwd[1], -self._fwd[0])
        self.pitch = math.asin(max(-1.0, min(1.0, -self._fwd[2])))
        self.update()

    def mousePressEvent(self, event):
        self._last = event.position()
        self._press_position = event.position()
        self._dragged = False

    def mouseMoveEvent(self, event):
        pos = event.position()
        if event.buttons() & Qt.MouseButton.LeftButton and self._last is not None:
            dx = pos.x() - self._last.x()
            dy = pos.y() - self._last.y()
            if self._press_position is not None:
                self._dragged |= (pos - self._press_position).manhattanLength() > 4
            # B1：完全自由旋转，不再把俯仰限制在 ±1.45
            self._rotate(dx, dy)
            self._last = pos
            self.update()
            return
        if event.buttons() & (Qt.MouseButton.MiddleButton | Qt.MouseButton.RightButton) and self._last is not None:
            fwd, up = self._basis()
            camera = SimpleNamespace(fwd=fwd, up=up, yaw=self.yaw, pitch=self.pitch,
                                     px=self._pan[0], py=self._pan[1], pz=self._pan[2])
            inv_x, inv_y = view_gesture_settings("pan")
            pan_camera(camera, pos.x()-self._last.x(), pos.y()-self._last.y(),
                       self.zoom, inv_x, inv_y)
            self._pan = (camera.px, camera.py, camera.pz)
            self._last = pos
            self._dragged = True
            self.update()
            return
        hit = self._hit_test(pos)
        if hit is not None and not self.usable[hit]:
            hit = None
        if hit != self.hover:
            self.hover = hit
            self.update()

    def wheelEvent(self, event):
        self.zoom = max(0.2, min(20.0, self.zoom * (1.12 if event.angleDelta().y() > 0 else 1 / 1.12)))
        self.update()

    def _hit_test(self, pos):
        point = QPointF(pos)
        eye, right, up = self._axes()
        scale, origin = self._projection()
        dx = (point.x() - self.width() / 2) / scale
        dy = (self.height() / 2 - point.y()) / scale
        ray = tuple(o + dx * r + dy * u for o, r, u in zip(origin, right, up))
        best_idx = None
        best_depth = -math.inf
        for _, idx, path, _ in reversed(self._projected_faces(moving=False)):
            if not path.boundingRect().contains(point) or not path.contains(point):
                continue
            depth = self._pick_depth(idx, ray, eye)
            if depth is None:
                continue
            if (depth > best_depth + 1e-6
                    or (abs(depth - best_depth) <= 1e-6 and self.usable[idx]
                        and best_idx is not None and not self.usable[best_idx])):
                best_depth, best_idx = depth, idx
        return best_idx

    def _pick_depth(self, idx, ray, eye):
        face = self.faces[idx]
        if face_is_plane(face):
            normal = face["normal"]
            divisor = _dot(normal, eye)
            if abs(divisor) > 1e-9:
                return _dot(_sub(face["poly"][0], ray), normal) / divisor
            return None

        # 曲面使用原几何网格的三角化，只在首次候选时生成。
        if idx not in self._pick_triangles:
            self._pick_triangles[idx] = _face_tris(face["poly"], face["normal"],
                                                   holes=face.get("holes") or ())
        closest = None
        for a, b, c in self._pick_triangles[idx]:
            ab, ac = _sub(b, a), _sub(c, a)
            perpendicular = _cross(eye, ac)
            determinant = _dot(ab, perpendicular)
            if abs(determinant) <= 1e-9:
                continue
            offset = _sub(ray, a)
            u = _dot(offset, perpendicular) / determinant
            cross = _cross(offset, ab)
            v = _dot(eye, cross) / determinant
            if u >= -1e-8 and v >= -1e-8 and u + v <= 1.00000001:
                depth = _dot(ac, cross) / determinant
                closest = depth if closest is None else max(closest, depth)
        return closest

    def mouseReleaseEvent(self, event):
        pos = event.position()
        moved = ((pos - self._press_position).manhattanLength()
                 if self._press_position is not None else 0.0)
        self._last = None
        self._press_position = None
        if event.button() != Qt.MouseButton.LeftButton or self._dragged or moved > 4:
            self.update()
            return
        hit = self._hit_test(pos)
        if hit is not None:
            self.pick = hit if self.usable[hit] else None
            self.update()
            if self.callback is not None:
                self.callback(hit)

    # ---- 绘制 ----
    def _hint_rect(self):
        """B1：提示文字的绘制区域——贴在视图底部，避开左上角的六视图按钮。"""
        return QRectF(8.0, self.height() - 26.0, self.width() - 16.0, 18.0)

    def _projection(self):
        scale = self.zoom * max(1, min(self.width(), self.height())) / (2.4 * self._radius)
        origin = tuple(center + pan for center, pan in zip(self._center, self._pan))
        return scale, origin

    def _projected_faces(self, moving):
        eye, right, up = self._axes()
        key = (eye, right, up, self._pan, self.zoom, self.width(), self.height(), moving)
        if key == self._projected_key:
            return self._projected
        items = []
        indices = self._fast_indices if moving else self._visible_indices
        scale, origin = self._projection()
        cx = self.width() / 2 - _dot(origin, right) * scale
        cy = self.height() / 2 + _dot(origin, up) * scale

        def polygon(points):
            return QPolygonF([QPointF(cx + _dot(p, right) * scale,
                                      cy - _dot(p, up) * scale) for p in points])

        for idx in indices:
            face = self.faces[idx]
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.OddEvenFill)
            for loop in (face["poly"], *(face.get("holes") or [])):
                if len(loop) >= 3:
                    path.addPolygon(polygon(loop))
                    path.closeSubpath()
            depth = _dot(self._face_centers[idx], eye)
            items.append((depth, idx, path, _dot(face["normal"], eye) > 0))
        items.sort(key=lambda item: item[0])
        self._projected_key, self._projected = key, items
        return items

    def paintEvent(self, _event):
        moving = self._last is not None and self._dragged
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, not moving)
        painter.fillRect(self.rect(), QColor("#f7f9fa"))
        painter.setPen(QPen(QColor("#546e7a"), 0.8))
        for _, idx, path, facing in self._projected_faces(moving):
            if idx == self.install:
                fill = QColor("#81c784")        # 安装面：绿
            elif idx == self.bottom:
                fill = QColor("#64b5f6")        # 底面：蓝
            elif idx == self.pick:
                fill = QColor("#ef9a9a")        # 当前点选：红
            elif idx == self.hover:
                fill = QColor("#ffcc80")
            elif facing:
                fill = QColor("#cfd8dc")
            else:
                fill = QColor("#eceff1")
            painter.setBrush(QBrush(fill))
            painter.drawPath(path)
        # B1：提示文字原先画在 (12, 22)，正好被左上角的六视图按钮压住。
        # 改为画在视图底部居中，二者不再互相遮挡。
        painter.setPen(QPen(QColor("#37474f")))
        font = QFont("Microsoft YaHei", 9)
        painter.setFont(font)
        painter.drawText(
            self._hint_rect(),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            "左键拖动旋转 · 中键平移 · 滚轮缩放 · 单击面后在下方选择「设为安装面 / 设为底面」")


class StepFaceDialog(QDialog):
    """STP 选面对话框：返回安装面 / 底面组合出的投影基。"""

    def __init__(self, faces, parent=None, file_name="", *, prepared=None):
        super().__init__(parent)
        self.setWindowTitle("导入 STP - 选择安装面与底面")
        self.faces = faces
        self.install = None
        self.bottom = None
        self.pick = None
        self.basis = None
        self.size = (0.0, 0.0, 0.0)
        lay = QVBoxLayout(self)
        tip = QLabel(("模型：%s\n先单击一个面，再在下方点「设为安装面」；"
                      "然后再单击另一面点「设为底面」。\n"
                      "安装面决定二维投影的朝外方向，底面决定二维图的上下方向。") % file_name)
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.view = _FaceView(faces, prepared=prepared)
        self.view.callback = self.on_face_selected
        lay.addWidget(self.view, 1)
        # B4：视图左上角六个正交方向按钮（前/后/左/右/俯/仰），
        # 方便先把模型转到正对某个面，再单击选面。
        self.view_btns = QWidget(self.view)
        grid = QGridLayout(self.view_btns)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(2)
        for i, (text, fwd, up, tip) in enumerate(VIEW_DIRS):
            btn = QToolButton(self.view_btns)
            btn.setText(text)
            btn.setToolTip(tip)
            btn.setAutoRaise(False)
            btn.setFixedSize(30, 24)
            btn.clicked.connect(
                lambda _=False, f=fwd, u=up: self.view.set_view(f, u))
            grid.addWidget(btn, i // 3, i % 3)
        self.view_btns.adjustSize()
        self.view_btns.move(8, 8)
        self.view_btns.raise_()
        # B2：不再显示右上角浮动的小三维预览——三维预览统一用设备管理
        # 右侧常驻的「三维预览图」，且与选面时看到的模型完全同源。
        self.simplify_model = QCheckBox("精简模型外形")
        self.simplify_model.setChecked(True)
        self.simplify_model.setToolTip(
            "勾选后轻量整理外形。取消勾选后保留细节，不按面数简化。"
            "两种方式都会去掉 STEP 中明确标记的封闭内腔。")
        lay.addWidget(self.simplify_model)
        self.lbl_info = QLabel("尚未选择安装面 / 底面。")
        lay.addWidget(self.lbl_info)
        row = QHBoxLayout()
        self.b_install = QPushButton("设为安装面")
        self.b_install.clicked.connect(self._set_install)
        self.b_install.setEnabled(False)
        self.b_bottom = QPushButton("设为底面")
        self.b_bottom.clicked.connect(self._set_bottom)
        self.b_bottom.setEnabled(False)
        row.addWidget(self.b_install)
        row.addWidget(self.b_bottom)
        row.addStretch(1)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row.addWidget(self.buttons)
        lay.addLayout(row)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.resize(720, 560)

    # ---- 选择 ----
    def on_face_selected(self, index):
        """单击面：仅记录“当前点选”，由下方按钮决定它是什么面。"""
        if not self._face_ok(index):
            self.pick = None
            self.b_install.setEnabled(False)
            self.b_bottom.setEnabled(False)
            self.lbl_info.setText(
                "面 %d 是曲面 / 退化面（曲面或平面面积 < %.1f mm²），"
                "不能作为安装面或底面。" % (index + 1, MIN_FACE_AREA))
            return
        self.pick = index
        self.b_install.setEnabled(True)
        self.b_bottom.setEnabled(True)
        self.lbl_info.setText("已点选：面 %d，请在下方选择「设为安装面」或「设为底面」。"
                              % (index + 1))

    def _face_ok(self, index):
        if index is None or index < 0 or index >= len(self.faces):
            return False
        return bool(getattr(self.view, "usable", [])[index]) if index < len(
            getattr(self.view, "usable", [])) else face_usable(self.faces[index])

    def _set_install(self):
        if not self._face_ok(self.pick):
            return
        self.install = self.pick
        self.view.install = self.install
        self.view.update()
        self._rebuild()

    def _set_bottom(self):
        if not self._face_ok(self.pick):
            return
        self.bottom = self.pick
        self.view.bottom = self.bottom
        self.view.update()
        self._rebuild()

    def _part_faces(self):
        """属于本零件的面（排除与本体分离的构造实体，如卡簧钢丝）。"""
        return [f for f, ok in zip(self.faces, self.view.visible_faces) if ok] or self.faces

    def _rebuild(self):
        """安装面给 w（朝外），底面给 v（朝上），u = v × w。"""
        if self.install is None or self.bottom is None:
            msg = []
            msg.append("安装面：%s" % ("面 %d" % (self.install + 1)
                                    if self.install is not None else "未选"))
            msg.append("底面：%s" % ("面 %d" % (self.bottom + 1)
                                  if self.bottom is not None else "未选"))
            self.lbl_info.setText("　".join(msg) + "　还需选全两项才能生成投影。")
            self.basis = None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            return
        w = _norm(self.faces[self.install]["normal"])
        bottom_poly = self.faces[self.bottom]["poly"]
        all_pts = [p for face in self._part_faces() for p in face["poly"]]
        # C4：底面法线优先（保证两面互相垂直时二维图严格水平/垂直），
        # 朝向按“从底面中心指向模型中心”校正；正交归一在 face_basis 内完成。
        up_hint = _sub(_centroid(all_pts), _centroid(bottom_poly))
        self.basis = face_basis(w, self.faces[self.bottom]["normal"], up_hint)
        # A5：安装面所在的深度（用户实际选中的那个大面），不是全体顶点的
        # 最小深度——否则安装面背后的细弹簧丝（y=-62.9）会被当成贴板锚点。
        inst_poly = self.faces[self.install]["poly"]
        self.w_install = sum(_dot(p, self.basis[2]) for p in inst_poly) / len(inst_poly)

        def span(axis):
            coordinates = [_dot(p, axis) for p in all_pts]
            return max(coordinates) - min(coordinates)

        self.size = tuple(span(axis) for axis in self.basis)
        self.lbl_info.setText(
            "安装面：面 %d　底面：面 %d　投影尺寸：%.1f × %.1f mm　深度：%.1f mm"
            % (self.install + 1, self.bottom + 1, *self.size))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

    def geometry_builder(self):
        """采集界面选项，在后台按选定的面生成唯一一份保存网格。"""
        faces = self.faces
        basis = self.basis
        w_install = self.w_install
        width, height, _ = self.size
        simplify = self.simplify_model.isChecked()
        roles = {id(faces[self.install]): "install", id(faces[self.bottom]): "bottom"}

        def build():
            options = {"max_faces": 6000, "max_cell": 0.025} if simplify else {"max_faces": None}
            mesh = mesh_from_faces(faces, basis, w_install=w_install,
                                   exterior_faces=True, face_roles=roles, **options)
            return (width, height, mesh["size"][2]), mesh

        return build

    def accept(self):
        if self.basis is None:
            return
        super().accept()
