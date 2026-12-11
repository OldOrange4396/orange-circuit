"""画布背景图：平铺 / 居中 / 拉伸、透明度、模糊、去饱和。

沿用项目原有的「上传背景图」思路（QSettings 持久化 + QFileDialog 选择图片），
在绘图区纸张上叠加一层可调背景，避免图太花抢走线条。

五种页面各自保存一份配置：
    cover / schematic / harness / hole / layout
仅影响屏幕显示；各导出入口在离屏/PDF 绘制时会跳过背景图。
"""
import json
import os

from PySide6.QtCore import QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QLabel, QPushButton,
                               QSlider, QVBoxLayout, QWidget)

from . import i18n
from .import_progress import run_import

MODES = {
    "cover": "起始页",
    "schematic": "原理图",
    "harness": "线束图",
    "hole": "开孔图",
    "layout": "布局图",
}

DEFAULTS = {
    "path": "",
    "fit": "tile",        # tile / center / stretch
    "opacity": 30,        # 0-100，偏保守
    "blur": 15,           # 0-100
    "desat": 40,          # 0-100
}

FIT_VALUES = ("tile", "center", "stretch", "cover", "contain")
FIT_LABELS = [
    ("平铺", "tile"),
    ("居中（原尺寸）", "center"),
    ("拉伸（不保持比例）", "stretch"),
    ("铺满（裁切）", "cover"),
    ("适应（完整显示）", "contain"),
]

_pix_cache = {}


def _key(mode):
    return "ui/canvas_bg/%s" % str(mode or "schematic")


def load(mode):
    cfg = dict(DEFAULTS)
    if mode == "cover":
        cfg.update({"fit": "cover", "opacity": 100, "blur": 0, "desat": 0})
    raw = QSettings().value(_key(mode), "")
    if not raw and mode == "cover":
        # 兼容旧版起始页单图设置：默认铺满，之后统一保存到 cover 配置。
        legacy = str(QSettings().value("ui/welcome_bg", "") or "")
        if legacy:
            cfg["path"] = legacy
    if raw:
        try:
            data = json.loads(str(raw))
            if isinstance(data, dict):
                cfg.update({k: data[k] for k in DEFAULTS if k in data})
        except (ValueError, TypeError):
            pass
    for k in ("opacity", "blur", "desat"):
        try:
            cfg[k] = max(0, min(100, int(cfg.get(k) or 0)))
        except (TypeError, ValueError):
            cfg[k] = DEFAULTS[k]
    if cfg.get("fit") not in FIT_VALUES:
        cfg["fit"] = "tile"
    cfg["path"] = str(cfg.get("path") or "")
    return cfg


def save(mode, cfg):
    data = {k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}
    QSettings().setValue(_key(mode), json.dumps(data, ensure_ascii=False))
    _pix_cache.clear()


def invalidate(mode=None):
    _pix_cache.clear()


def is_active(cfg):
    return bool(cfg and cfg.get("path") and cfg.get("opacity", 0) > 0
                and os.path.isfile(str(cfg.get("path"))))


def _processed_pixmap(cfg):
    """按模糊/去饱和参数处理一次源图并缓存（不随缩放重复处理）。"""
    path = str(cfg.get("path") or "")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    blur = int(cfg.get("blur") or 0)
    desat = int(cfg.get("desat") or 0)
    key = (path, mtime, blur, desat)
    hit = _pix_cache.get(key)
    if hit is not None:
        return hit
    image = _process_image(path, blur, desat)
    if image.isNull():
        return None
    return _cache_background(key, image)


def _process_image(path, blur, desat):
    img = QImage(path)
    if img.isNull():
        return img
    # 超大图先压到 2000px 以内，保证拖动滑杆时仍然流畅
    max_side = 2000
    if max(img.width(), img.height()) > max_side:
        img = img.scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    if desat > 0:
        gray = img.convertToFormat(QImage.Format.Format_Grayscale8)
        gray = gray.convertToFormat(QImage.Format.Format_ARGB32)
        out = QImage(img.size(), QImage.Format.Format_ARGB32_Premultiplied)
        out.fill(QColor(255, 255, 255, 0))
        p = QPainter(out)
        p.drawImage(0, 0, gray)
        p.setOpacity(1.0 - desat / 100.0)
        p.drawImage(0, 0, img)
        p.end()
        img = out
    if blur > 0:
        # 缩小再平滑放大 = 低成本模糊，避免引入额外依赖
        factor = 1.0 / (1.0 + blur / 100.0 * 12.0)
        sw = max(8, int(img.width() * factor))
        sh = max(8, int(img.height() * factor))
        img = img.scaled(sw, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
        img = img.scaled(max(sw, int(sw / factor)), max(sh, int(sh / factor)),
                         Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    return img


def _cache_background(key, image):
    pm = QPixmap.fromImage(image)
    if len(_pix_cache) > 8:
        _pix_cache.clear()
    _pix_cache[key] = pm
    return pm


def paint(painter, target, cfg):
    """把背景图画到 target（QRectF，画布坐标）内；不改变画笔状态。"""
    if not is_active(cfg) or target is None or target.isEmpty():
        return
    pm = _processed_pixmap(cfg)
    if pm is None or pm.isNull():
        return
    painter.save()
    try:
        painter.setClipRect(target)
        painter.setOpacity(max(0.0, min(1.0, float(cfg.get("opacity") or 0) / 100.0)))
        fit = cfg.get("fit") or "tile"
        if fit == "stretch":
            painter.drawPixmap(target, pm, QRectF(pm.rect()))
        elif fit == "cover":
            k = max(target.width() / max(1, pm.width()),
                    target.height() / max(1, pm.height()))
            sw = max(1, int(round(pm.width() * k)))
            sh = max(1, int(round(pm.height() * k)))
            sx = max(0, (sw - int(target.width())) // 2)
            sy = max(0, (sh - int(target.height())) // 2)
            painter.drawPixmap(target, pm,
                               QRectF(sx, sy, target.width(), target.height()))
        elif fit == "contain":
            k = min(target.width() / max(1, pm.width()),
                    target.height() / max(1, pm.height()))
            w = max(1, int(round(pm.width() * k)))
            h = max(1, int(round(pm.height() * k)))
            x = target.left() + (target.width() - w) / 2.0
            y = target.top() + (target.height() - h) / 2.0
            painter.drawPixmap(QRectF(x, y, w, h), pm, QRectF(pm.rect()))
        elif fit == "center":
            w, h = pm.width(), pm.height()
            if w > target.width() or h > target.height():
                k = min(target.width() / max(1, w), target.height() / max(1, h))
                w, h = max(1, int(w * k)), max(1, int(h * k))
            x = target.left() + (target.width() - w) / 2.0
            y = target.top() + (target.height() - h) / 2.0
            painter.drawPixmap(QRectF(x, y, w, h), pm, QRectF(pm.rect()))
        else:
            painter.drawTiledPixmap(target, pm)
    finally:
        painter.restore()


class _Preview(QWidget):
    """对话框内的示例纸面：网格 + 线条 + 背景图，实时显示效果。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cfg = dict(DEFAULTS)
        self.setMinimumHeight(190)

    def set_config(self, cfg):
        self.cfg = dict(cfg)
        self.update()

    def paintEvent(self, _event):
        from . import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = theme.canvas(theme.current())
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.fillRect(rect, QColor(pal["board_paper"]))
        # 网格
        p.setPen(QColor(pal["board_grid"]))
        step = 16
        x = rect.left()
        while x <= rect.right():
            p.drawLine(QRectF(x, rect.top(), 0, rect.height()).topLeft(),
                       QRectF(x, rect.bottom(), 0, 0).topLeft())
            x += step
        y = rect.top()
        while y <= rect.bottom():
            p.drawLine(QRectF(rect.left(), y, 0, 0).topLeft(),
                       QRectF(rect.right(), y, 0, 0).topLeft())
            y += step
        # 示例线条（代表工程内容）
        p.setPen(QColor("#1f2a37"))
        p.drawLine(rect.left() + 24, rect.top() + 46, rect.right() - 30, rect.top() + 46)
        p.setPen(QColor("#c62828"))
        p.drawLine(rect.left() + 24, rect.top() + 96, rect.right() - 60, rect.top() + 96)
        p.setPen(QColor("#2e7d32"))
        p.drawLine(rect.left() + 60, rect.top() + 40, rect.left() + 60, rect.bottom() - 28)
        paint(p, rect, self.cfg)
        p.setPen(QColor("#b24610"))
        p.drawRect(rect)


class BackgroundEditor(QWidget):
    """设置页内嵌的单页背景编辑器。"""

    def __init__(self, mode, parent=None):
        super().__init__(parent)
        self.mode = str(mode or "schematic")
        self.cfg = load(self.mode)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.preview = _Preview(self)
        lay.addWidget(self.preview, 1)

        form = QFormLayout()
        row = QHBoxLayout()
        self.lbl_path = QLabel("")
        row.addWidget(self.lbl_path, 1)
        btn_pick = QPushButton("选择图片…")
        btn_clear = QPushButton("恢复默认")
        row.addWidget(btn_pick)
        row.addWidget(btn_clear)
        form.addRow("背景图片:", row)
        self.cb_fit = QComboBox()
        for text, key in FIT_LABELS:
            self.cb_fit.addItem(text, key)
        form.addRow("显示方式:", self.cb_fit)
        self.sl_opacity, _ = self._slider(form, "透明度:", 0, 100)
        self.sl_blur, _ = self._slider(form, "模糊:", 0, 100)
        self.sl_desat, _ = self._slider(form, "去饱和（灰度）:", 0, 100)
        lay.addLayout(form)
        tip = QLabel("背景图只影响该页面的屏幕显示，不会写入 PDF / DXF 等导出文件。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:palette(mid);font-size:11px;")
        lay.addWidget(tip)

        btn_pick.clicked.connect(self._pick)
        btn_clear.clicked.connect(self._clear)
        self.cb_fit.currentIndexChanged.connect(self._changed)
        for slider in (self.sl_opacity, self.sl_blur, self.sl_desat):
            slider.valueChanged.connect(self._changed)
        self._sync_controls()

    @staticmethod
    def _slider(form, label, lo, hi):
        row = QHBoxLayout()
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(lo, hi)
        value = QLabel("")
        value.setMinimumWidth(36)
        row.addWidget(slider, 1)
        row.addWidget(value)
        form.addRow(label, row)
        slider.valueChanged.connect(lambda v, lb=value: lb.setText("%d%%" % int(v)))
        return slider, row

    def _sync_controls(self):
        path = str(self.cfg.get("path") or "")
        self.lbl_path.setText(os.path.basename(path) if path else "（未设置）")
        idx = self.cb_fit.findData(self.cfg.get("fit") or "tile")
        self.cb_fit.blockSignals(True)
        self.cb_fit.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_fit.blockSignals(False)
        for slider, key in ((self.sl_opacity, "opacity"), (self.sl_blur, "blur"),
                            (self.sl_desat, "desat")):
            slider.blockSignals(True)
            slider.setValue(int(self.cfg.get(key) or 0))
            slider.blockSignals(False)
        self.preview.set_config(self.cfg)

    def _changed(self, *_):
        self.cfg.update({
            "fit": self.cb_fit.currentData() or "tile",
            "opacity": int(self.sl_opacity.value()),
            "blur": int(self.sl_blur.value()),
            "desat": int(self.sl_desat.value()),
        })
        self.preview.set_config(self.cfg)

    def _pick(self):
        path, _filter = QFileDialog.getOpenFileName(
            self, i18n.trf("选择{mode}背景图片", mode=i18n.tr(MODES.get(self.mode, self.mode))),
            str(self.cfg.get("path") or ""),
            i18n.tr("图片 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*.*)"))
        if path:
            blur = int(self.cfg.get("blur") or 0)
            desat = int(self.cfg.get("desat") or 0)

            def load():
                try:
                    mtime = os.path.getmtime(path)
                except OSError:
                    return None, QImage()
                return (path, mtime, blur, desat), _process_image(path, blur, desat)

            key, image = run_import(self, "导入背景图片", "正在生成背景图片预览…", load)
            if not image.isNull():
                _cache_background(key, image)
            self.cfg["path"] = path
            self._sync_controls()

    def _clear(self):
        self.cfg["path"] = ""
        self._sync_controls()

    def result_config(self):
        return dict(self.cfg)


class BackgroundDialog(QDialog):
    """旧版独立背景对话框：保留供兼容调用，主界面入口统一到设置页。"""

    def __init__(self, mode, parent=None, preview_cb=None):
        super().__init__(parent)
        self.mode = str(mode or "schematic")
        self.original = load(self.mode)
        self.preview_cb = preview_cb
        self.setWindowTitle("画布背景图 · %s" % MODES.get(self.mode, self.mode))
        self.resize(520, 500)
        lay = QVBoxLayout(self)
        self.editor = BackgroundEditor(self.mode, self)
        self.cb_fit = self.editor.cb_fit
        self.sl_opacity = self.editor.sl_opacity
        self.sl_blur = self.editor.sl_blur
        self.sl_desat = self.editor.sl_desat
        self.preview = self.editor.preview
        lay.addWidget(self.editor, 1)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        for widget in (self.editor.cb_fit, self.editor.sl_opacity,
                       self.editor.sl_blur, self.editor.sl_desat):
            if hasattr(widget, "currentIndexChanged"):
                widget.currentIndexChanged.connect(self._preview)
            else:
                widget.valueChanged.connect(self._preview)

    def _preview(self, *_):
        if callable(self.preview_cb):
            self.preview_cb(self.editor.result_config())

    def reject(self):
        if callable(self.preview_cb):
            self.preview_cb(dict(self.original))
        super().reject()

    def result_config(self):
        return self.editor.result_config()


def open_dialog(mode, parent, refresh_cb=None, preview_cb=None):
    """打开背景设置；确定后保存，取消时由对话框恢复原样。

    preview_cb(cfg) 用于让真实画布随滑杆实时预览（不写盘）。
    """
    dlg = BackgroundDialog(mode, parent, preview_cb=preview_cb)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return False
    save(mode, dlg.result_config())
    if callable(refresh_cb):
        refresh_cb()
    return True
