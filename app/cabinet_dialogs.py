"""柜体尺寸与板面设置对话框（柜内布局 / 柜位孔图共用）。"""
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QComboBox, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QVBoxLayout)

from .cabinet_store import (DOOR_MODES, FACE_NAMES, cabinet_dims, face_hole_size,
                            frame_sides, panel_thickness)


def _mm_spin(value=0.0, lo=0.0, hi=5000.0, decimals=1):
    sp = QDoubleSpinBox()
    sp.setRange(lo, hi)
    sp.setDecimals(decimals)
    sp.setSuffix(" mm")
    sp.setValue(float(value or 0))
    return sp


class CabinetSizeDialog(QDialog):
    """柜体外形的名称与宽 W / 高 H / 深 D。"""

    def __init__(self, db, cabinet_id, parent=None):
        super().__init__(parent)
        self.db = db
        self.cabinet_id = cabinet_id
        cab = db.get_cabinet(cabinet_id) or {}
        self.setWindowTitle("柜体尺寸")
        self.setMinimumWidth(340)
        form = QFormLayout()
        self.ed_name = QLineEdit(cab.get("name") or "")
        w, h, d = cabinet_dims(cab)
        self.sp_w = _mm_spin(w or 600.0, 1, 5000)
        self.sp_h = _mm_spin(h or 1800.0, 1, 5000)
        self.sp_d = _mm_spin(d or 400.0, 1, 5000)
        form.addRow("名称:", self.ed_name)
        form.addRow("宽 W:", self.sp_w)
        form.addRow("高 H:", self.sp_h)
        form.addRow("深 D:", self.sp_d)
        form.addRow(QLabel("六面尺寸按柜体自动推导：\n"
                           "正面/背 = W×H，左/右 = D×H，上/下 = W×D。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(btns)

    def accept(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "柜体尺寸", "柜体名称不能为空。")
            return
        if name != (self.db.get_cabinet(self.cabinet_id) or {}).get("name"):
            if self.db.cabinet_name_exists(name, exclude_id=self.cabinet_id):
                QMessageBox.warning(self, "柜体尺寸", "柜体名称已存在，请修改。")
                return
            self.db.update_cabinet(self.cabinet_id, name=name)
        self.sp_w.setValue(max(1.0, self.sp_w.value()))
        self.sp_h.setValue(max(1.0, self.sp_h.value()))
        self.sp_d.setValue(max(1.0, self.sp_d.value()))
        self.db.update_cabinet_size(self.cabinet_id, self.sp_w.value(),
                                    self.sp_h.value(), self.sp_d.value())
        super().accept()


class NewCabinetDialog(QDialog):
    """新建柜体：名称 + 宽 W / 高 H / 深 D，一次创建（可没有任何柜内零件）。"""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.created_id = None
        self.setWindowTitle("新建柜体")
        self.setMinimumWidth(340)
        form = QFormLayout()
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("例如：控制柜 1")
        self.sp_w = _mm_spin(600.0, 1, 5000)
        self.sp_h = _mm_spin(1800.0, 1, 5000)
        self.sp_d = _mm_spin(400.0, 1, 5000)
        form.addRow("名称:", self.ed_name)
        form.addRow("宽 W:", self.sp_w)
        form.addRow("高 H:", self.sp_h)
        form.addRow("深 D:", self.sp_d)
        form.addRow(QLabel("新柜体只需外形尺寸即可开孔；\n柜内零件可在「柜内布局」里再添加。"))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(btns)

    def accept(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "新建柜体", "柜体名称不能为空。")
            return
        if self.db.cabinet_name_exists(name):
            QMessageBox.warning(self, "新建柜体", "柜体名称已存在，请换一个名称。")
            return
        cabinet_id = self.db.create_cabinet(name)
        if cabinet_id is None:
            QMessageBox.warning(self, "新建柜体", "新建失败（柜体名称可能已存在）。")
            return
        self.db.update_cabinet_size(cabinet_id, max(1.0, self.sp_w.value()),
                                    max(1.0, self.sp_h.value()),
                                    max(1.0, self.sp_d.value()))
        self.created_id = cabinet_id
        super().accept()


def create_cabinet_interactive(db, parent=None):
    """新建柜体并立即填写 W/H/D；返回新柜体 id（取消返回 None）。"""
    dlg = NewCabinetDialog(db, parent)
    if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_id is None:
        return None
    return dlg.created_id


class ShellDialog(QDialog):
    """柜壳设置（示意级 3D 用）：开门方式 / 底座 / 边缘边框。"""

    def __init__(self, store, cabinet_id, parent=None):
        super().__init__(parent)
        self.store = store
        self.cabinet_id = cabinet_id
        self.setWindowTitle("柜壳设置（示意）")
        self.setMinimumWidth(400)
        shell = store.shell_config(cabinet_id)
        cab = store.cabinet(cabinet_id) or {}
        W, H, D = cabinet_dims(cab)

        root = QVBoxLayout(self)
        form = QFormLayout()
        self.cb_door = QComboBox()
        for key, name in DOOR_MODES:
            self.cb_door.addItem(name, key)
        idx = self.cb_door.findData(shell.get("door_mode") or "none")
        self.cb_door.setCurrentIndex(max(0, idx))
        form.addRow("开门方式:", self.cb_door)
        self.sp_dt = _mm_spin(shell.get("door_thickness") or 2, 0, 50)
        self.sp_gap = _mm_spin(shell.get("door_gap") or 3, 0, 200)
        form.addRow("门板厚度:", self.sp_dt)
        form.addRow("门缝:", self.sp_gap)
        # 柜门边框：四周留边，中间为门芯（左开 / 右开 / 双开 / 正面盖板均适用）
        self.sp_door_frame = _mm_spin(shell.get("door_frame") or 0, 0, 500)
        self.sp_door_frame.setToolTip(
            "柜门四周边框宽度；0 表示无边框（整块门板）。仅对开门 / 盖板方式生效。")
        form.addRow("柜门边框:", self.sp_door_frame)
        root.addLayout(form)

        # 底座（与地面平齐，宽 / 深跟随柜体）
        self.chk_base = QCheckBox("带底座（落在地面上，柜体随之抬高）")
        self.chk_base.setChecked(bool(shell.get("base_on")))
        root.addWidget(self.chk_base)
        base_form = QFormLayout()
        self.sp_bh = _mm_spin(shell.get("base_h") or 100, 0, 2000)
        base_form.addRow("底座高:", self.sp_bh)
        base_form.addRow("", QLabel("宽 / 深自动跟随柜体尺寸"))
        root.addLayout(base_form)

        # 边框
        self.chk_frame = QCheckBox("加边缘边框（可作为打孔载体）")
        self.chk_frame.setChecked(bool(shell.get("frame_on")))
        root.addWidget(self.chk_frame)
        frame_form = QFormLayout()
        self.sp_fw = _mm_spin(shell.get("frame_w") or 40, 0, 500)
        self.sp_fr = _mm_spin(shell.get("frame_r") or 0, 0, 200)
        frame_form.addRow("边框宽度:", self.sp_fw)
        frame_form.addRow("边框倒圆角:", self.sp_fr)
        root.addLayout(frame_form)
        sides = frame_sides(shell.get("frame_sides"))
        side_bar = QHBoxLayout()
        self.chk_left = QCheckBox("左边")
        self.chk_right = QCheckBox("右边")
        self.chk_top = QCheckBox("上边")
        self.chk_bottom = QCheckBox("下边")
        self.chk_left.setChecked("left" in sides)
        self.chk_right.setChecked("right" in sides)
        self.chk_top.setChecked("top" in sides)
        self.chk_bottom.setChecked("bottom" in sides)
        for chk in (self.chk_left, self.chk_right, self.chk_top, self.chk_bottom):
            side_bar.addWidget(chk)
        side_bar.addStretch(1)
        root.addLayout(side_bar)
        root.addWidget(QLabel("边框面会在孔位图的“面”下拉里出现，可单独绘制孔。"))

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

        self.chk_base.toggled.connect(self._sync)
        self.chk_frame.toggled.connect(self._sync)
        self.cb_door.currentIndexChanged.connect(self._sync)
        self._sync()

    def _sync(self, *_):
        self.sp_bh.setEnabled(self.chk_base.isChecked())
        self.sp_fw.setEnabled(self.chk_frame.isChecked())
        self.sp_fr.setEnabled(self.chk_frame.isChecked())
        for chk in (self.chk_left, self.chk_right, self.chk_top, self.chk_bottom):
            chk.setEnabled(self.chk_frame.isChecked())
        opened = (self.cb_door.currentData() or "none") != "none"
        self.sp_door_frame.setEnabled(opened)

    def sides(self):
        out = []
        if self.chk_left.isChecked():
            out.append("left")
        if self.chk_right.isChecked():
            out.append("right")
        if self.chk_top.isChecked():
            out.append("top")
        if self.chk_bottom.isChecked():
            out.append("bottom")
        return frame_sides(out)

    def accept(self):
        # 底座宽 / 深固定跟随柜体尺寸：确认时按当前柜体记录取，避免依赖 __init__ 的局部变量
        cab = self.store.cabinet(self.cabinet_id) or {}
        base_w, _base_h, base_d = cabinet_dims(cab)
        self.store.save_shell(
            self.cabinet_id,
            door_mode=self.cb_door.currentData() or "none",
            door_thickness=self.sp_dt.value(),
            door_gap=self.sp_gap.value(),
            base_on=self.chk_base.isChecked(),
            base_w=base_w,
            base_h=self.sp_bh.value(),
            base_d=base_d,
            frame_on=self.chk_frame.isChecked(),
            frame_w=self.sp_fw.value(),
            frame_r=self.sp_fr.value(),
            frame_sides=self.sides(),
            door_frame=self.sp_door_frame.value())
        super().accept()


class FaceConfigDialog(QDialog):
    """柜内布局：某面的安装板设置；孔位图：正面门板尺寸。"""

    def __init__(self, store, cabinet_id, face, mode="layout", parent=None):
        super().__init__(parent)
        self.store = store
        self.cabinet_id = cabinet_id
        self.face = face
        self.mode = mode
        self.setWindowTitle("%s · 板面设置" % FACE_NAMES.get(face, face))
        self.setMinimumWidth(360)
        cab = store.cabinet(cabinet_id) or {}
        conf = store.face_config(cabinet_id, face)
        shell = store.shell_config(cabinet_id)
        root = QVBoxLayout(self)
        if mode == "layout":
            self.chk_panel = QCheckBox("该面有安装板")
            self.chk_panel.setChecked(bool(conf.get("has_panel")))
            root.addWidget(self.chk_panel)
            form = QFormLayout()
            self.sp_pw = _mm_spin(conf.get("panel_w"), 0, 5000)
            self.sp_ph = _mm_spin(conf.get("panel_h"), 0, 5000)
            self.sp_pt = _mm_spin(panel_thickness(conf), 0, 100)
            form.addRow("柜内面板宽:", self.sp_pw)
            form.addRow("柜内面板高:", self.sp_ph)
            form.addRow("板厚:", self.sp_pt)
            root.addLayout(form)
            self.chk_panel.toggled.connect(self._sync)
            self._sync()
        else:
            door_w, door_h = face_hole_size(cab, "front", conf)
            if face == "front":
                form = QFormLayout()
                self.sp_dw = _mm_spin(conf.get("door_w") or door_w, 1, 5000)
                self.sp_dh = _mm_spin(conf.get("door_h") or door_h, 1, 5000)
                self.sp_dt = _mm_spin(conf.get("door_t") or 0, 0, 100)
                form.addRow("门板宽:", self.sp_dw)
                form.addRow("门板高:", self.sp_dh)
                form.addRow("门板厚:", self.sp_dt)
                root.addLayout(form)
                root.addWidget(QLabel("柜内布局的“主（正面）”安装板不受门板尺寸影响。"))
            else:
                w, h = face_hole_size(cab, face, conf, shell)
                root.addWidget(QLabel(
                    "该面孔位图尺寸由柜体自动推导：%.1f × %.1f mm。" % (w, h)))
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _sync(self, *_):
        on = self.chk_panel.isChecked()
        for sp in (self.sp_pw, self.sp_ph, self.sp_pt):
            sp.setEnabled(on)

    def accept(self):
        if self.mode == "layout":
            self.store.save_face_config(
                self.cabinet_id, self.face,
                has_panel=self.chk_panel.isChecked(),
                panel_w=self.sp_pw.value(), panel_h=self.sp_ph.value(),
                panel_t=self.sp_pt.value())
        elif self.face == "front":
            self.store.save_face_config(
                self.cabinet_id, self.face,
                door_w=self.sp_dw.value(), door_h=self.sp_dh.value(),
                door_t=self.sp_dt.value())
        super().accept()
