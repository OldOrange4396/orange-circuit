"""共享图库（在线）：客户端浏览 / 下载 / 上传，与在线设备库共用同一套登录与会话。"""
import base64
import html
import http.client
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QIcon, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea, QSplitter,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

from . import i18n, theme
from .gallery import (TYPE_LABELS, gallery, human_size, thumbnail_bytes,
                      is_gallery_file, type_of_name)
from .gallery_ui import pick_gallery_files
from .shared_library import (SESSION, AccountDialog, SETTINGS_USER_KEY,
                             ShareError, ShareLoginPanel, SharedClient, _Worker,
                             avatar_cache_paths, avatar_hue, saved_share_url)

_DETACHED_WORKERS = set()


def _entry_type(entry):
    """图库条目的文件类型键，未知类型统一归入 other。"""
    key = str((entry or {}).get("type") or "")
    return key if key in ("image", "dxf", "stp", "other") else "other"


def _entry_folder(entry):
    """服务端 ZIP 路径中的分类文件夹，去掉首级文件类型和文件名。"""
    path = str((entry or {}).get("path") or "").replace("\\", "/")
    parts = [part for part in path.split("/") if part]
    return "/".join(parts[1:-1])


def _entry_matches_type(entry, key):
    """按“文件类型/多级文件夹”筛选条目；文件夹筛选包含其所有子文件夹。"""
    type_key, _, folder = str(key or "").partition("/")
    if _entry_type(entry) != type_key:
        return False
    entry_folder = _entry_folder(entry)
    return not folder or entry_folder == folder or entry_folder.startswith(folder + "/")


def _folder_counts(entries):
    """每个文件类型下各层级文件夹的条目数。"""
    counts = {}
    for entry in entries or []:
        type_key = _entry_type(entry)
        parts = _entry_folder(entry).split("/") if _entry_folder(entry) else []
        for depth in range(1, len(parts) + 1):
            key = (type_key, "/".join(parts[:depth]))
            counts[key] = counts.get(key, 0) + 1
    return counts


def _detach_worker(worker):
    worker.setParent(None)
    _DETACHED_WORKERS.add(worker)

    def _done(w=worker):
        _DETACHED_WORKERS.discard(w)
        w.deleteLater()

    worker.finished.connect(_done)


class GalleryClient(SharedClient):
    """在共享设备库客户端基础上增加图库接口；登录态完全复用。"""

    def gallery_list(self, q="", type_key="", mine=False, sort="time"):
        from urllib.parse import urlencode
        params = {"thumbs": "0", "sort": str(sort or "time")}
        if q:
            params["q"] = str(q)
        if type_key:
            params["type"] = str(type_key)
        if mine:
            params["mine"] = "1"
        path = "/api/gallery"
        if params:
            path += "?" + urlencode(params)
        return self._request(path, timeout=min(self.timeout, 6))

    def admin_gallery_list(self, status="", q="", type_key="", sort="time"):
        params = {"sort": str(sort or "time")}
        if status:
            params["status"] = status
        if q:
            params["q"] = q
        if type_key:
            params["type"] = type_key
        path = "/api/admin/gallery"
        if params:
            from urllib.parse import urlencode
            path += "?" + urlencode(params)
        return self._request(path, timeout=min(self.timeout, 6))

    def vote(self, gallery_id, value):
        """给在线图库包点赞 / 点踩；value=0 表示取消。"""
        return self._request("/api/gallery/vote",
                             {"id": str(gallery_id), "value": int(value)})

    def upload_gallery(self, name, data, type_key="", desc="", lib_name="",
                       source="", thumb_png=b"", progress=None, path=""):
        """上传到自己的图库包；progress(percent, text) 显示真实上传百分比。"""
        payload = {
            "name": str(name or "未命名"),
            "type": str(type_key or ""),
            "data_b64": base64.b64encode(bytes(data or b"")).decode("ascii"),
            "desc": str(desc or ""),
            "lib_name": str(lib_name or ""),
            "source": str(source or "客户端上传"),
        }
        if thumb_png:
            payload["thumb_b64"] = base64.b64encode(bytes(thumb_png)).decode("ascii")
        if path:
            payload["path"] = str(path).replace("\\", "/")
        return self._post_json_stream("/api/gallery/upload", payload,
                                      timeout=180, progress=progress)

    def _post_json_stream(self, path, payload, timeout=180, progress=None):
        """带百分比的 JSON POST：按 Content-Length 分块发送，逐段回报进度。"""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        parts = urllib.parse.urlsplit(self.base_url)
        conn_cls = (http.client.HTTPSConnection
                    if parts.scheme.lower() == "https" else http.client.HTTPConnection)
        kwargs = {"timeout": timeout}
        if parts.scheme.lower() == "https":
            kwargs["context"] = self._ssl_context()
        conn = conn_cls(parts.hostname or "", parts.port, **kwargs)
        headers = self._headers(True)
        headers["Content-Length"] = str(len(body))
        headers["Accept"] = "application/json"
        target = (parts.path or "") + (parts.query and ("?" + parts.query) or "") + path
        try:
            conn.putrequest("POST", target)
            for key, val in headers.items():
                conn.putheader(key, val)
            conn.endheaders()
            total = max(1, len(body))
            sent = 0
            step = 256 * 1024
            while sent < len(body):
                chunk = body[sent:sent + step]
                conn.send(chunk)
                sent += len(chunk)
                if progress:
                    progress(int(sent * 100 / total),
                             "正在上传 %d%%（%.1f / %.1f MB）"
                             % (int(sent * 100 / total), sent / 1048576.0,
                                total / 1048576.0))
            resp = conn.getresponse()
            raw = resp.read()
            self._take_sid(resp.msg)
            if resp.status >= 400:
                raise self._error_from(resp.status, raw)
            try:
                return json.loads(raw.decode("utf-8"))
            except ValueError:
                raise ShareError("服务器返回了无法识别的数据（可能地址指错了）。",
                                 kind="protocol")
        except ShareError:
            raise
        except (TimeoutError, OSError) as exc:
            raise ShareError("上传中断或连接超时：%s" % exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def admin_gallery(self, gid, action, reason=""):
        return self._request("/api/admin/gallery",
                             {"id": str(gid), "action": str(action),
                              "reason": str(reason or "")})

    def download_gallery(self, gid):
        return self._binary("/gallery/%s/file" % str(gid))

    def download_owner_gallery(self, owner):
        from urllib.parse import quote
        return self._binary("/gallery/owner/%s.zip" % quote(str(owner or ""), safe=""))

    def gallery_entries(self, gid):
        """图库包内条目（含单张预览 / 下载地址）。"""
        return self._request("/api/gallery/%s/entries" % str(gid))

    def fetch_bytes(self, path, timeout=None):
        """按服务端返回的相对地址取字节（缩略图 / 预览图）。"""
        return self._binary(path, timeout=timeout)

    def download_to(self, path, dest, progress=None):
        """流式下载到本地文件，progress(percent, text) 可用于进度条。"""
        url = path if str(path).startswith("http") else self.base_url + str(path)
        req = urllib.request.Request(url, headers=self._headers(False))
        try:
            with self._open(req, max(self.timeout, 120)) as resp:
                self._take_sid(resp.headers)
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                with open(dest, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if progress:
                            if total:
                                pct = int(done * 100 / total)
                                text = "已下载 %.1f / %.1f MB" % (
                                    done / 1048576.0, total / 1048576.0)
                            else:
                                pct = 0
                                text = "已下载 %.1f MB" % (done / 1048576.0)
                            progress(pct, text)
        except urllib.error.HTTPError as exc:
            raise self._error_from(exc.code, exc.read())
        except urllib.error.URLError as exc:
            raise ShareError("无法连接服务器：%s" % exc.reason, kind="network")
        return dest

    def download_owner_to(self, owner, dest, progress=None):
        from urllib.parse import quote
        path = "/gallery/owner/%s.zip" % quote(str(owner or ""), safe="")
        return self.download_to(path, dest, progress)


class _OwnerItemDelegate(QStyledItemDelegate):
    """上传者方块：按审核状态画 2px 绿 / 红圆角边框。

    卡片本身是 QListWidget 的 item（没有独立 QSS），所以边框必须由 delegate 自绘，
    画在 super().paint() 之后，保证不会被选中背景或图标覆盖。
    """

    COLORS = {"pending": "#16a34a", "rejected": "#dc2626"}

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        state = str(index.data(Qt.ItemDataRole.UserRole + 1) or "")
        color = self.COLORS.get(state)
        if not color:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(option.rect.adjusted(2, 2, -2, -2), 8, 8)
        painter.restore()


class _UploadDialog(QDialog):
    """上传前的「库名 + 说明」：库名为必填，说明可选。"""

    def __init__(self, title, lib_name="", desc="", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(460, 260)
        v = QVBoxLayout(self)
        tip = QLabel("再次上传会更新你自己图库包的库名和说明，不会新建第二个包。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:palette(mid);font-size:12px;")
        v.addWidget(tip)
        form = QGridLayout()
        form.addWidget(QLabel("库名"), 0, 0)
        self.ed_name = QLineEdit(str(lib_name or ""))
        self.ed_name.setMaxLength(60)
        self.ed_name.setPlaceholderText("必填，例如：常用电气图库")
        form.addWidget(self.ed_name, 0, 1)
        form.addWidget(QLabel("说明"), 1, 0, Qt.AlignmentFlag.AlignTop)
        self.ed_desc = QPlainTextEdit()
        self.ed_desc.setPlaceholderText("可选，说明图库内容，方便别人搜索")
        self.ed_desc.setFixedHeight(90)
        self.ed_desc.setPlainText(str(desc or ""))
        form.addWidget(self.ed_desc, 1, 1)
        v.addLayout(form)
        self.lbl_msg = QLabel("")
        theme.set_text_tone(self.lbl_msg, "error")
        self.lbl_msg.setStyleSheet("font-size:12px;")
        v.addWidget(self.lbl_msg)
        row = QHBoxLayout()
        row.addStretch(1)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                               QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Ok).setText("上传")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        box.accepted.connect(self._ok)
        box.rejected.connect(self.reject)
        row.addWidget(box)
        v.addLayout(row)

    def _ok(self):
        if not self.ed_name.text().strip():
            self.lbl_msg.setText("请填写库名。")
            return
        self.accept()

    def values(self):
        return (self.ed_name.text().strip()[:60],
                self.ed_desc.toPlainText().strip()[:500])


class _PreviewCard(QFrame):
    """单个图库条目的预览卡片：单击选中，双击放大，右下角单独下载。"""

    open_requested = Signal(object)
    download_requested = Signal(object)
    select_requested = Signal(object)

    def __init__(self, entry, parent=None):
        super().__init__(parent)
        self.entry = dict(entry or {})
        self._selected = False
        self.setObjectName("galleryCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_style()
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)
        self.lbl_thumb = QLabel(self.entry.get("type_label") or "预览")
        self.lbl_thumb.setObjectName("galleryThumb")
        self.lbl_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_thumb.setFixedSize(168, 112)
        v.addWidget(self.lbl_thumb, 0, Qt.AlignmentFlag.AlignHCenter)
        name = QLabel(self.entry.get("name") or "未命名")
        name.setToolTip(self.entry.get("name") or "")
        name.setStyleSheet("font-size:12px;")
        v.addWidget(name)
        meta = QLabel("%s · %s" % (
            self.entry.get("type_label") or "其他",
            human_size(self.entry.get("size"))))
        meta.setStyleSheet("color:palette(mid);font-size:11px;")
        v.addWidget(meta)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("下载")
        btn.setFixedHeight(24)
        btn.setStyleSheet("font-size:12px;padding:0 10px;")
        btn.clicked.connect(lambda: self.download_requested.emit(self.entry))
        row.addWidget(btn)
        v.addLayout(row)

    def _apply_style(self):
        border = "2px solid palette(highlight)" if self._selected \
            else "1px solid palette(mid)"
        self.setStyleSheet(
            "QFrame#galleryCard{border:%s;border-radius:10px;%s}"
            "QLabel#galleryThumb{background:palette(base);border-radius:6px;"
            "color:palette(mid);font-size:12px;}"
            % (border,
               "background:palette(alternate-base);" if self._selected else ""))

    def set_selected(self, ok):
        ok = bool(ok)
        if ok == self._selected:
            return
        self._selected = ok
        self._apply_style()

    def is_selected(self):
        return self._selected

    def set_thumb(self, data):
        pm = QPixmap()
        try:
            pm.loadFromData(data or b"")
        except Exception:
            pm = QPixmap()
        if pm.isNull():
            return
        self.lbl_thumb.setText("")
        self.lbl_thumb.setPixmap(pm.scaled(
            self.lbl_thumb.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.select_requested.emit(self.entry)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_requested.emit(self.entry)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _ZoomView(QScrollArea):
    """可放大 / 缩小 / 适应窗口的图片视图（图片看原图用）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._src = QPixmap()
        self._scale = 1.0
        self.setWidgetResizable(False)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWidget(self.label)

    def set_image(self, pm):
        self._src = QPixmap(pm)
        self.fit()

    def fit(self):
        if self._src.isNull():
            return
        area = self.viewport().size()
        if area.width() < 20 or area.height() < 20:
            return
        self._scale = min(area.width() / float(self._src.width()),
                          area.height() / float(self._src.height()), 1.0)
        self._apply()

    def reset_100(self):
        self._scale = 1.0
        self._apply()

    def zoom(self, factor):
        if self._src.isNull():
            return
        self._scale = max(0.05, min(8.0, self._scale * factor))
        self._apply()

    def _apply(self):
        if self._src.isNull():
            return
        size = QSize(max(1, int(self._src.width() * self._scale)),
                     max(1, int(self._src.height() * self._scale)))
        self.label.setPixmap(self._src.scaled(
            size, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
        self.label.resize(size)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
            event.accept()
            return
        super().wheelEvent(event)


class _PreviewDialog(QDialog):
    """大图预览：图片看原图，DXF / STP 用客户端已有渲染能力出大图。"""

    def __init__(self, title, raw, type_key, name, on_download=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("预览 · %s" % (name or title or ""))
        self.resize(980, 720)
        v = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel(title or name or "预览"))
        bar.addStretch(1)
        for text, factor in (("放大", 1.25), ("缩小", 1 / 1.25)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, f=factor: self.view.zoom(f))
            bar.addWidget(b)
        b_fit = QPushButton("适应窗口")
        b_fit.clicked.connect(lambda: self.view.fit())
        bar.addWidget(b_fit)
        b_real = QPushButton("100%")
        b_real.clicked.connect(lambda: self.view.reset_100())
        bar.addWidget(b_real)
        v.addLayout(bar)
        self.view = _ZoomView(self)
        v.addWidget(self.view, 1)
        self.lbl_hint = QLabel("按住 Ctrl + 滚轮可缩放")
        self.lbl_hint.setStyleSheet("color:palette(mid);font-size:11px;")
        v.addWidget(self.lbl_hint)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        if on_download:
            b_dl = QPushButton("下载到本地图库")
            b_dl.clicked.connect(on_download)
            bottom.addWidget(b_dl)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        box.rejected.connect(self.reject)
        bottom.addWidget(box)
        v.addLayout(bottom)
        pm = QPixmap()
        key = str(type_key or "").lower()
        if key in ("dxf", "stp"):
            tmp = os.path.join(tempfile.gettempdir(),
                               "oc_gallery_preview_%d%s" % (int(time.time() * 1000),
                                                            os.path.splitext(name or "")[1] or ".tmp"))
            try:
                with open(tmp, "wb") as f:
                    f.write(raw or b"")
                png = thumbnail_bytes({"path": tmp, "type": key, "name": name},
                                      1200, 900)
                if png:
                    pm.loadFromData(png)
            except Exception:
                pm = QPixmap()
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        else:
            try:
                pm.loadFromData(raw or b"")
            except Exception:
                pm = QPixmap()
        if pm.isNull():
            self.lbl_hint.setText("这个文件暂时无法生成预览，可以直接下载查看。")
        self.view.set_image(pm)


class OnlineGalleryDialog(QDialog):
    """共享图库（在线）：上传者方块卡片 + 左侧分类 + 右侧预览。"""

    changed = Signal()

    def __init__(self, parent=None, local_lib=None, upload_paths=None):
        super().__init__(parent)
        self.local_lib = local_lib or gallery()
        # 来自本地图库窗口的「上传选中图」：窗口打开后直接推送这些路径
        self._upload_paths = list(upload_paths or [])
        self._items = []
        self._workers = []
        self._owners = {}
        self._owner_items = {}
        self._entries_cache = {}
        self._owner_entries = []
        self._cards = {}
        self._thumb_cache = {}
        self._thumb_queue = deque()
        self._thumb_pending = {}
        self._avatar_cache = {}
        self._avatar_urls = {}
        self._selected_entry = None
        self._selected_card = None
        self._focus_owner = ""
        self._my_pack = {}
        self._current_owner = ""
        self._current_type = "image"
        # 登录态来自与共享设备库共用的进程内会话
        self._sid = SESSION.sid
        self._user = SESSION.user
        self._admin = bool(SESSION.admin)
        self._my_avatar_url = ""         # 当前登录用户头像版本（左上角显示）
        self._session_echo = False       # 自己写入会话时忽略回调，避免重复刷新
        self.client = None
        self.setWindowTitle("共享图库（在线）")
        self.resize(1180, 820)
        self._build_ui()
        self._apply_login_state()
        self._init_client()
        SESSION.subscribe(self._on_shared_session)
        self.refresh()
        if self._user:
            self._restore_session()
        if self._upload_paths:
            QTimer.singleShot(400, self._upload_pending)

    # ---------- UI ----------
    def _build_ui(self):
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        # 与共享设备库同一套登录区（布局 / 字段 / 按钮 / 提示一致）
        self.account_panel = ShareLoginPanel("共享图库（在线）", self)
        self.account_panel.btn_notice.setVisible(False)
        self.account_panel.login_clicked.connect(self._login)
        self.account_panel.logout_clicked.connect(self._logout)
        self.account_panel.account_clicked.connect(self._open_account)
        self.account_panel.btn_refresh.clicked.connect(self.refresh)
        v.addWidget(self.account_panel)
        self.lbl_server = QLabel("")
        self.lbl_server.setStyleSheet("color:palette(mid);font-size:12px;")
        v.addWidget(self.lbl_server)

        filt = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索上传者 / 图库名 / 说明")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.returnPressed.connect(self.refresh)
        self.chk_mine = QCheckBox("只看我的图库")
        self.chk_mine.setVisible(False)
        self.chk_mine.stateChanged.connect(lambda *_: self.refresh())
        self.cb_status = QComboBox()
        for label, key in (("全部", ""), ("未审核", "pending"),
                           ("已通过", "approved"), ("已拒绝", "rejected")):
            self.cb_status.addItem(label, key)
        self.cb_status.setToolTip("按审核状态筛选图库（仅管理员可见）")
        self.cb_status.setVisible(False)
        self.cb_status.currentIndexChanged.connect(lambda *_: self.refresh())
        self.cb_sort = QComboBox()
        for label, key in (("最新更新", "time"), ("赞最多", "likes"),
                           ("下载最多", "downloads"), ("名称", "name")):
            self.cb_sort.addItem(label, key)
        self.cb_sort.currentIndexChanged.connect(lambda *_: self.refresh())
        filt.addWidget(self.ed_search, 1)
        filt.addWidget(self.chk_mine)
        filt.addWidget(self.cb_status)
        filt.addWidget(self.cb_sort)
        v.addLayout(filt)

        self.lbl_owners = QLabel("上传者（点一个方块查看他的图库）")
        self.lbl_owners.setStyleSheet("color:palette(mid);font-size:12px;")
        v.addWidget(self.lbl_owners)
        self.owner_list = QListWidget()
        self.owner_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.owner_list.setMovement(QListWidget.Movement.Static)
        self.owner_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.owner_list.setIconSize(QSize(88, 88))
        self.owner_list.setGridSize(QSize(140, 142))
        self.owner_list.setWordWrap(True)
        self.owner_list.setFixedHeight(172)
        self.owner_list.setItemDelegate(_OwnerItemDelegate(self.owner_list))
        self.owner_list.itemSelectionChanged.connect(self._on_owner_changed)
        v.addWidget(self.owner_list)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.type_list = QListWidget()
        self.type_list.setFixedWidth(150)
        self.type_list.itemSelectionChanged.connect(self._on_type_changed)
        split.addWidget(self.type_list)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(8, 0, 0, 0)
        self.owner_head = QWidget()
        oh = QHBoxLayout(self.owner_head)
        oh.setContentsMargins(0, 0, 0, 0)
        oh.setSpacing(10)
        self.lbl_avatar = QLabel("")
        self.lbl_avatar.setFixedSize(40, 40)
        self.lbl_avatar.setStyleSheet("font-size:15px;font-weight:600;color:#fff;"
                                      "border-radius:20px;background:#8b95a3;")
        self.lbl_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        oh.addWidget(self.lbl_avatar)
        self.lbl_owner = QLabel("")
        self.lbl_owner.setWordWrap(True)
        self.lbl_owner.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_owner.setStyleSheet("font-size:12px;")
        oh.addWidget(self.lbl_owner, 1)
        self.b_like = QPushButton("赞 0")
        self.b_like.setFixedHeight(26)
        self.b_like.clicked.connect(lambda: self._vote_gallery(1))
        oh.addWidget(self.b_like)
        self.b_dislike = QPushButton("踩 0")
        self.b_dislike.setFixedHeight(26)
        self.b_dislike.clicked.connect(lambda: self._vote_gallery(-1))
        oh.addWidget(self.b_dislike)
        rv.addWidget(self.owner_head)
        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_host = QWidget()
        self.preview_grid = QGridLayout(self.preview_host)
        self.preview_grid.setContentsMargins(0, 0, 0, 0)
        self.preview_grid.setSpacing(10)
        self.preview_scroll.setWidget(self.preview_host)
        rv.addWidget(self.preview_scroll, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        v.addWidget(split, 1)

        prog_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedWidth(260)
        self.progress.setVisible(False)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setStyleSheet("color:palette(mid);font-size:12px;")
        self.lbl_progress.setVisible(False)
        prog_row.addWidget(self.progress)
        prog_row.addWidget(self.lbl_progress, 1)
        v.addLayout(prog_row)

        btns = QHBoxLayout()
        self.b_download_sel = QPushButton("下载选中图")
        self.b_download_sel.setToolTip("先在右侧预览里单击选中一张图，再点这里只下载那一张")
        self.b_download_sel.setEnabled(False)
        self.b_download_sel.clicked.connect(self._download_selected)
        self.b_download = QPushButton("下载图库全部内容")
        self.b_download.setToolTip("把该上传者的整个图库包下载并合并到本地图库")
        self.b_download.clicked.connect(self._download_owner)
        self.b_upload = QPushButton("从本地图库选一张上传…")
        self.b_upload.setToolTip("在本地图库里选中一张已有图，直接追加到你在线的图库包")
        self.b_upload.clicked.connect(self._upload_single)
        self.b_upload_all = QPushButton("上传整个本地图库…")
        self.b_upload_all.setToolTip("把本地图库增量添加到你在共享图库（在线）的同一个图库包")
        self.b_upload_all.clicked.connect(self._upload_all)
        self.b_approve = QPushButton("通过")
        self.b_approve.clicked.connect(lambda: self._admin_action("approve"))
        self.b_reject = QPushButton("拒绝")
        self.b_reject.clicked.connect(lambda: self._admin_action("reject"))
        self.b_delete = QPushButton("删除")
        self.b_delete.clicked.connect(lambda: self._admin_action("delete"))
        for b in (self.b_approve, self.b_reject, self.b_delete):
            b.setVisible(False)
            btns.addWidget(b)
        btns.addWidget(self.b_download_sel)
        btns.addWidget(self.b_download)
        btns.addWidget(self.b_upload)
        btns.addWidget(self.b_upload_all)
        btns.addStretch(1)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color:palette(mid);font-size:12px;")
        btns.addWidget(self.lbl_status)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        box.rejected.connect(self.reject)
        btns.addWidget(box)
        v.addLayout(btns)

    def _init_client(self):
        url = saved_share_url()
        if not url:
            self.lbl_server.setText("未配置共享服务器地址（请到「设置 → 共享设备库」填写）")
            self.account_panel.set_address_ok(False)
            self._set_enabled(False)
            return
        try:
            self.client = GalleryClient(url, sid=self._sid)
        except ShareError as exc:
            self.lbl_server.setText(str(exc))
            self.account_panel.set_address_ok(False)
            self._set_enabled(False)
            return
        self.lbl_server.setText(url)
        self.account_panel.set_address_ok(True)
        self.account_panel.user_edit.setText(QSettings().value(
            SETTINGS_USER_KEY, "", type=str) or self._user)
    def _set_enabled(self, ok):
        for b in (self.b_download, self.b_download_sel,
                  self.b_upload, self.b_upload_all, self.cb_sort,
                  self.b_like, self.b_dislike):
            b.setEnabled(ok)
        if not ok:
            self.b_download_sel.setEnabled(False)

    # ---------- 网络 ----------
    def _run(self, fn, done, busy="正在加载…", with_progress=False):
        if not self.client:
            QMessageBox.warning(self, "共享图库（在线）", "请先配置共享服务器地址。")
            return
        self.lbl_status.setText(busy)
        if with_progress:
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.progress.setVisible(True)
            self.lbl_progress.setVisible(True)
            self.lbl_progress.setText(busy)
        worker = _Worker(fn, self)
        worker.progressed.connect(self._on_progress)
        worker.done.connect(done)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(lambda w=worker: self._drop_worker(w))
        self._workers.append(worker)
        worker.start()

    def _on_progress(self, pct, text=""):
        if self.progress.isVisible():
            self.progress.setValue(max(0, min(100, int(pct))))
        if text:
            self.lbl_progress.setText(text)

    def _hide_progress_soon(self):
        QTimer.singleShot(1200, self._hide_progress)

    def _hide_progress(self):
        self.progress.setVisible(False)
        self.lbl_progress.setVisible(False)
        self.lbl_progress.setText("")

    def _drop_worker(self, worker):
        if worker in self._workers:
            self._workers.remove(worker)
        worker.deleteLater()

    def _on_failed(self, exc):
        self.lbl_status.setText("")
        self._hide_progress()
        if isinstance(exc, ShareError) and exc.kind == "network":
            self.lbl_status.setText(str(exc))
            return
        QMessageBox.warning(self, "共享图库（在线）", str(exc))

    def refresh(self):
        if not self.client:
            return
        sort = str(self.cb_sort.currentData() or "time")
        if self._admin:
            status = self.cb_status.currentData()
            q = self.ed_search.text().strip()
            self._run(lambda progress: self.client.admin_gallery_list(
                status=status, q=q, sort=sort), self._on_items, "正在加载审核列表…")
        else:
            q = self.ed_search.text().strip()
            mine = self.chk_mine.isChecked()
            self._run(lambda progress: self.client.gallery_list(
                q=q, mine=mine, sort=sort), self._on_items)

    def _on_items(self, data):
        self.lbl_status.setText("")
        self._items = list((data or {}).get("items") or [])
        self._entries_cache = {}
        groups = {}
        for it in self._items:
            owner = it.get("owner") or "匿名"
            groups.setdefault(owner, []).append(it)
        self._owners = groups
        for it in self._items:
            if self._user and (it.get("owner") or "") == self._user:
                self._my_pack = it
                break
        keep = self._current_owner
        self.owner_list.blockSignals(True)
        self.owner_list.clear()
        self._owner_items = {}
        self._avatar_urls = {}
        for owner, packs in sorted(groups.items(),
                                   key=self._owner_sort_key,
                                   reverse=self._sort_descending()):
            count = sum(int(x.get("entry_count") or 0) for x in packs)
            lib_name = str(packs[0].get("name") or "")
            shown = str(packs[0].get("owner_name") or owner)
            likes = sum(int(x.get("like_count") or 0) for x in packs)
            dislikes = sum(int(x.get("dislike_count") or 0) for x in packs)
            state = str(packs[0].get("status") or "approved")
            label = {"pending": " · 未审核", "rejected": " · 已拒绝"}.get(state, "")
            item = QListWidgetItem("%s%s  ·  赞%d / 踩%d\n%s" % (
                shown, label, likes, dislikes, lib_name or ("%d 个条目" % count)))
            item.setToolTip("%s%s\n%s\n赞 %d · 踩 %d" % (
                shown, label, lib_name, likes, dislikes))
            item.setData(Qt.ItemDataRole.UserRole, owner)
            item.setData(Qt.ItemDataRole.UserRole + 1, state)
            item.setIcon(QIcon(self._owner_avatar_pixmap(packs[0], 88)))
            self.owner_list.addItem(item)
            self._owner_items[owner] = item
            avatar = packs[0].get("owner_avatar") or ""
            if avatar:
                self._avatar_urls[owner] = avatar
        self.owner_list.blockSignals(False)
        if self.owner_list.count():
            target = 0
            focus = self._focus_owner or keep
            self._focus_owner = ""
            if focus in self._owner_items:
                target = self.owner_list.row(self._owner_items[focus])
            self.owner_list.blockSignals(True)
            self.owner_list.setCurrentRow(target)
            self.owner_list.blockSignals(False)
            self._on_owner_changed()
        else:
            self._current_owner = ""
            self.type_list.clear()
            self._clear_previews()
            self.lbl_avatar.clear()
            self.lbl_owner.setText("还没有公开的图库。你上传后需要管理员审核。")
        if self._avatar_urls:
            self._load_avatars(set(self._avatar_urls.values()))
        self.lbl_status.setText("共 %d 位上传者" % len(groups))

    def _owner_sort_key(self, item):
        _owner, packs = item
        sort = str(self.cb_sort.currentData() or "time")
        if sort == "likes":
            return (sum(int(x.get("like_count") or 0) for x in packs),
                    max((x.get("updated") or x.get("created") or 0) for x in packs))
        if sort == "downloads":
            return (sum(int(x.get("download_count") or 0) for x in packs),
                    max((x.get("updated") or x.get("created") or 0) for x in packs))
        if sort == "name":
            shown = str(packs[0].get("owner_name") or packs[0].get("owner") or "")
            return shown.casefold()
        return max((x.get("updated") or x.get("created") or 0) for x in packs)

    def _sort_descending(self):
        return str(self.cb_sort.currentData() or "time") != "name"

    def _current_pack(self):
        packs = self._owners.get(self._current_owner) or []
        return packs[0] if packs else None

    def _vote_gallery(self, value):
        pack = self._current_pack()
        if not pack or not self.client:
            return
        if not self._user:
            QMessageBox.information(
                self, i18n.tr("共享图库（在线）"), i18n.tr("请先登录后再评价图库。"))
            return
        lid = str(pack.get("id") or "")
        current = int(pack.get("my_vote") or 0)
        target = 0 if current == int(value) else int(value)

        def done(data):
            data = data or {}
            for item in self._items:
                if str(item.get("id") or "") == lid:
                    item["like_count"] = int(data.get("like_count") or 0)
                    item["dislike_count"] = int(data.get("dislike_count") or 0)
                    item["my_vote"] = int(data.get("my_vote") or 0)
            if str(self.cb_sort.currentData() or "") == "likes":
                self.refresh()
            else:
                self._on_items({"items": self._items})

        self._run(lambda progress: self.client.vote(lid, target), done,
                  "正在提交评价…")

    def _on_owner_changed(self, *_):
        item = self.owner_list.currentItem()
        if not item:
            return
        owner = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not owner:
            return
        self._current_owner = owner
        packs = self._owners.get(owner) or []
        pending = [p for p in packs if p.get("id") not in self._entries_cache]
        if not pending:
            self._render_owner_detail()
            return

        def job(progress):
            out = {}
            total = max(1, len(pending))
            for idx, pack in enumerate(pending):
                progress(int(idx * 100 / total),
                         "正在读取 %s 的图库…" % owner)
                try:
                    data = self.client.gallery_entries(pack.get("id"))
                    out[pack.get("id")] = list((data or {}).get("entries") or [])
                except Exception:
                    out[pack.get("id")] = []
            return out

        self._run(job, self._on_owner_entries, "正在读取图库内容…")

    def _on_owner_entries(self, data):
        self.lbl_status.setText("")
        self._entries_cache.update(data or {})
        self._render_owner_detail()

    def _render_owner_detail(self):
        owner = self._current_owner
        packs = self._owners.get(owner) or []
        pack = packs[0] if packs else {}
        likes = sum(int(item.get("like_count") or 0) for item in packs)
        dislikes = sum(int(item.get("dislike_count") or 0) for item in packs)
        my_vote = int(pack.get("my_vote") or 0)
        self.b_like.setText(("✔ " if my_vote == 1 else "") + "赞 %d" % likes)
        self.b_dislike.setText(("✔ " if my_vote == -1 else "") + "踩 %d" % dislikes)
        self.b_like.setEnabled(bool(self._user and pack))
        self.b_dislike.setEnabled(bool(self._user and pack))
        self.b_like.setToolTip("给这个图库包点赞" if self._user else "登录后可点赞")
        self.b_dislike.setToolTip("给这个图库包点踩" if self._user else "登录后可点踩")
        entries = []
        for pack in packs:
            entries.extend(self._entries_cache.get(pack.get("id")) or [])
        self._owner_entries = entries
        counts = self._type_counts(entries)
        folders = _folder_counts(entries)
        parts = ["%s %d" % (TYPE_LABELS.get(k, k), counts[k])
                 for k in ("image", "dxf", "stp", "other") if counts[k]]
        self._render_avatar(owner)
        self.lbl_owner.setText(self._owner_html(owner, packs, entries, parts))
        self.type_list.blockSignals(True)
        self.type_list.clear()
        for key in ("image", "dxf", "stp", "other"):
            it = QListWidgetItem("%s（%d）" % (TYPE_LABELS.get(key, key),
                                              counts[key]))
            it.setData(Qt.ItemDataRole.UserRole, key)
            self.type_list.addItem(it)
            for (folder_type, folder), count in sorted(
                    ((k, n) for k, n in folders.items() if k[0] == key),
                    key=lambda item: item[0][1].casefold()):
                child = QListWidgetItem("　↳ %s（%d）" % (folder, count))
                child.setData(Qt.ItemDataRole.UserRole, key + "/" + folder)
                self.type_list.addItem(child)
        self.type_list.blockSignals(False)
        if not entries:
            self._clear_previews()
            self.lbl_owner.setText(
                self._owner_html(owner, packs, entries, [])
                + "<br>这个图库暂时没有已公开的图。")
            return
        current = self._current_type
        if not any(_entry_matches_type(entry, current) for entry in entries):
            current = current.partition("/")[0]
        if counts.get(current, 0) <= 0:
            current = next((k for k in ("image", "dxf", "stp", "other")
                            if counts.get(k, 0) > 0), "image")
        self._current_type = current
        row = next((index for index in range(self.type_list.count())
                    if self.type_list.item(index).data(Qt.ItemDataRole.UserRole)
                    == current), 0)
        self.type_list.blockSignals(True)
        self.type_list.setCurrentRow(row)
        self.type_list.blockSignals(False)
        self._fill_previews()

    @staticmethod
    def _type_counts(entries):
        counts = {"image": 0, "dxf": 0, "stp": 0, "other": 0}
        for ent in entries:
            key = ent.get("type") if ent.get("type") in counts else "other"
            counts[key] += 1
        return counts

    def _on_type_changed(self, *_):
        item = self.type_list.currentItem()
        if not item:
            return
        self._current_type = str(item.data(Qt.ItemDataRole.UserRole) or "image")
        self._fill_previews()

    def _clear_previews(self):
        self._thumb_queue.clear()
        self._cards = {}
        self._selected_entry = None
        self._selected_card = None
        self._update_selected_btn()
        while self.preview_grid.count():
            item = self.preview_grid.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def _select_card(self, ent):
        card = None
        for cand in self.preview_host.findChildren(_PreviewCard):
            if cand.entry is ent:
                card = cand
                break
        for cand in self.preview_host.findChildren(_PreviewCard):
            cand.set_selected(cand is card)
        self._selected_card = card
        self._selected_entry = card.entry if card else None
        self._update_selected_btn()

    def _update_selected_btn(self):
        self.b_download_sel.setEnabled(
            bool(self.client) and self._selected_entry is not None)

    def _download_selected(self):
        if not self._selected_entry:
            QMessageBox.information(self, "共享图库（在线）",
                                    "请先在右侧预览里单击选中一张图。")
            return
        self._download_entry(self._selected_entry)

    def _fill_previews(self):
        self._clear_previews()
        items = [entry for entry in self._owner_entries
                 if _entry_matches_type(entry, self._current_type)]
        if not items:
            lab = QLabel("这个分类下还没有图。")
            lab.setStyleSheet("color:palette(mid);font-size:12px;")
            self.preview_grid.addWidget(lab, 0, 0)
            return
        pending = []
        for idx, ent in enumerate(items[:200]):
            card = _PreviewCard(ent, self.preview_host)
            card.open_requested.connect(self._open_preview)
            card.download_requested.connect(self._download_entry)
            card.select_requested.connect(self._select_card)
            self.preview_grid.addWidget(card, idx // 4, idx % 4)
            url = ent.get("thumb_url") or ""
            if url:
                self._cards[url] = card
                if url in self._thumb_cache:
                    card.set_thumb(self._thumb_cache[url])
                else:
                    pending.append(url)
        self.preview_grid.setColumnStretch(4, 1)
        self.preview_grid.setRowStretch((len(items[:200]) // 4) + 1, 1)
        self._thumb_queue.extend(dict.fromkeys(pending))
        self._pump_thumbs()

    def _pump_thumbs(self):
        if not self.client:
            return
        client = self.client
        while self._thumb_queue and len(self._thumb_pending) < 4:
            url = self._thumb_queue.popleft()
            if url in self._thumb_cache or url in self._thumb_pending:
                continue
            worker = _Worker(
                lambda _progress, u=url: (u, client.fetch_bytes(u, timeout=8)), self)
            self._thumb_pending[url] = worker
            worker.done.connect(self._apply_thumb)
            worker.finished.connect(
                lambda w=worker, u=url: self._finish_thumb(w, u))
            self._workers.append(worker)
            worker.start()

    def _apply_thumb(self, result):
        url, raw = result
        self._thumb_cache[url] = raw
        card = self._cards.get(url)
        if card is not None:
            card.set_thumb(raw)

    def _finish_thumb(self, worker, url):
        self._thumb_pending.pop(url, None)
        self._drop_worker(worker)
        self._pump_thumbs()
    # ---------- 头像 / 标题 ----------
    def _load_avatars(self, urls):
        if not self.client:
            return
        urls = [u for u in urls if u and u not in self._avatar_cache]
        if not urls:
            return

        def job(progress):
            out = {}
            total = max(1, len(urls))
            for idx, url in enumerate(urls):
                try:
                    out[url] = self.client.fetch_bytes(url)
                except Exception:
                    pass
                progress(int((idx + 1) * 100 / total),
                         "正在加载头像 %d/%d" % (idx + 1, len(urls)))
            return out

        self._run(job, self._apply_avatars, "正在加载头像…")

    def _apply_avatars(self, data):
        self._avatar_cache.update(data or {})
        for owner, item in self._owner_items.items():
            packs = self._owners.get(owner) or []
            if packs:
                item.setIcon(QIcon(self._owner_avatar_pixmap(packs[0], 88)))
        self._render_avatar(self._current_owner)

    @staticmethod
    def _round_pixmap(pm, size=40):
        out = QPixmap(size, size)
        out.fill(Qt.GlobalColor.transparent)
        if pm is None or pm.isNull():
            return out
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addEllipse(0, 0, size, size)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, pm.scaled(
            size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation))
        painter.end()
        return out

    @staticmethod
    def _letter_avatar(text, color, size=40):
        out = QPixmap(size, size)
        out.fill(Qt.GlobalColor.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color or "#8b95a3"))
        painter.drawEllipse(0, 0, size, size)
        font = QFont()
        font.setPointSizeF(size * 0.42)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(out.rect(), Qt.AlignmentFlag.AlignCenter,
                         (str(text or "?")[:1] or "?").upper())
        painter.end()
        return out

    def _owner_avatar_pixmap(self, pack, size=88):
        """上传者卡片图标：头像优先，没有头像时用首字确定性色块。"""
        pack = pack or {}
        url = str(pack.get("owner_avatar") or "")
        raw = self._avatar_cache.get(url) if url else None
        if raw:
            pm = QPixmap()
            try:
                pm.loadFromData(raw)
            except Exception:
                pm = QPixmap()
            if not pm.isNull():
                return self._round_pixmap(pm, size)
        initial = str(pack.get("owner_initial")
                      or (pack.get("owner_name") or pack.get("owner") or "?")[:1]
                      or "?")
        color = str(pack.get("owner_color") or "#8b95a3")
        return self._letter_avatar(initial, color, size)

    def _render_avatar(self, owner):
        if not owner:
            self.lbl_avatar.clear()
            return
        packs = self._owners.get(owner) or []
        pack = packs[0] if packs else {}
        self.lbl_avatar.setPixmap(self._owner_avatar_pixmap(pack, 40))

    @staticmethod
    def _status_meta(pack):
        st = str((pack or {}).get("status") or "approved")
        text = {"pending": "待审核", "approved": "已公开",
                "rejected": "已拒绝"}.get(st, st)
        tone = {"pending": "warning", "rejected": "error"}.get(st, "sub")
        return text, theme.palette(theme.current())[tone]

    def _owner_html(self, owner, packs, entries, parts):
        esc = lambda s: html.escape(str(s or ""))
        names = []
        for pack in packs:
            name = str(pack.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
        lib = " / ".join(names)
        desc = ""
        for pack in packs:
            text = str(pack.get("note") or "").strip()
            if text:
                desc = text
                break
        status_text, status_color = self._status_meta(
            packs[0] if packs else {})
        shown = str((packs[0] if packs else {}).get("owner_name") or owner)
        colors = theme.palette(theme.current())
        out = "<span style='font-size:14px;font-weight:600'>%s</span>" % esc(shown)
        if lib:
            out += " <span style='color:%s;font-weight:600'>· %s</span>" % (colors["warning"], esc(lib))
        if packs and status_text != "已公开":
            out += " <span style='color:%s;font-weight:600'>[%s]</span>" % (
                status_color, esc(status_text))
        out += "<br><span style='color:%s'>共 %d 个条目（%s）</span>" % (
            colors["sub"], len(entries), esc(" / ".join(parts) if parts else "空"))
        likes = sum(int(pack.get("like_count") or 0) for pack in packs)
        dislikes = sum(int(pack.get("dislike_count") or 0) for pack in packs)
        out += " <span style='color:%s'>赞 %d</span>" % (colors["success"], likes)
        out += " <span style='color:%s'>踩 %d</span>" % (colors["error"], dislikes)
        if desc:
            out += "<br><span style='color:%s'>说明：%s</span>" % (colors["sub"], esc(desc))
        out += ("<br><span style='color:%s'>单击预览图选中，双击放大；"
                "右下角可单张下载。</span>") % colors["sub"]
        return out

    # ---------- 预览 / 下载 ----------
    def _open_preview(self, ent):
        url = ent.get("download_url") or ""
        if not url or not self.client:
            return
        name = ent.get("name") or "预览"

        def done(raw):
            self.lbl_status.setText("")
            self._hide_progress()
            if not raw:
                QMessageBox.warning(self, "共享图库（在线）", "服务器没有返回预览内容。")
                return
            dlg = _PreviewDialog("预览 · %s" % name, raw, ent.get("type"), name,
                                 lambda: self._download_entry(ent), self)
            dlg.exec()

        self._run(lambda progress: self.client.fetch_bytes(url), done,
                  "正在加载预览…", with_progress=True)

    def _download_entry(self, ent):
        if not ent or not ent.get("download_url") or not self.client:
            return
        name = ent.get("name") or "download"
        suffix = os.path.splitext(name)[1] or ".bin"
        tmp = os.path.join(tempfile.gettempdir(),
                           "oc_gallery_item_%d%s" % (int(time.time() * 1000), suffix))

        def job(progress):
            self.client.download_to(
                ent["download_url"], tmp,
                lambda pct, text: progress(int(pct * 0.85),
                                           "正在下载 %s… %d%%" % (name, pct)))
            progress(90, "正在写入本地图库…")
            item, dup = self.local_lib.add_file(
                tmp, source="共享图库（在线） · 单张下载")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return {"item": item, "dup": dup}

        self._run(job, self._on_entry_downloaded, "正在下载…", with_progress=True)

    def _on_entry_downloaded(self, result):
        self.lbl_status.setText("")
        self.progress.setValue(100)
        self.lbl_progress.setText("下载完成")
        self._hide_progress_soon()
        item = (result or {}).get("item") or {}
        if (result or {}).get("dup"):
            msg = "这张图本地已存在，已跳过：%s" % (item.get("name") or "")
        else:
            msg = "已下载并保存到本地图库：%s" % (item.get("name") or "")
        self.changed.emit()
        QMessageBox.information(self, "共享图库（在线）", msg)

    def _download_owner(self):
        if not self.client:
            return
        owner = self._current_owner
        if not owner:
            QMessageBox.information(self, "共享图库（在线）", "请先点选一位上传者。")
            return
        tmp = os.path.join(tempfile.gettempdir(),
                           "oc_owner_gallery_%d.zip" % int(time.time() * 1000))

        def job(progress):
            self.client.download_owner_to(
                owner, tmp,
                lambda pct, text: progress(int(pct * 0.7),
                                           "正在下载整包… %d%%" % pct))
            progress(72, "正在写入本地图库…")
            stats = self.local_lib.import_zip(
                tmp, source="共享图库（在线） · 整包下载",
                progress=lambda pct, text: progress(
                    72 + int(pct * 0.28), text or "正在写入本地图库…"))
            try:
                os.remove(tmp)
            except OSError:
                pass
            return stats

        self._run(job, lambda stats: self._on_owner_downloaded(owner, stats),
                  "正在下载整包…", with_progress=True)

    def _on_owner_downloaded(self, owner, stats):
        self.lbl_status.setText("")
        stats = stats or {}
        self.progress.setValue(100)
        self.lbl_progress.setText("下载完成")
        self._hide_progress_soon()
        msg = ("已下载 %s 的图库：成功 %d 张，跳过 %d 张（本地已存在），失败 %d 张。"
               % (owner, stats.get("added", 0), stats.get("duplicated", 0),
                  stats.get("failed", 0)))
        self.changed.emit()
        QMessageBox.information(self, "共享图库（在线）", msg)

    # ---------- 登录（与共享设备库共用同一个会话） ----------
    def _restore_session(self):
        if not self.client or not self._user:
            return

        def _probe(progress):
            try:
                return self.client.session()
            except ShareError:
                return None

        self._run(_probe, self._on_session)

    def _on_session(self, data):
        data = data or {}
        self._user = str(data.get("user") or "")
        self._admin = bool(data.get("admin"))
        if not self._user and SESSION.sid and SESSION.sid != self._sid:
            # 探测期间另一个窗口登录了新会话：不要用旧结果覆盖它
            return
        if not self._user:
            self._sid = ""
            if self.client:
                self.client.sid = ""
            SESSION.clear()
        else:
            self._session_echo = True
            try:
                SESSION.set_login(self._sid, self._user,
                                  nickname=str(data.get("nickname") or ""),
                                  admin=self._admin)
            finally:
                self._session_echo = False
        self._apply_login_state()
        if self._user:
            self._sync_my_avatar(str(data.get("avatar_url") or ""))
        self.refresh()

    def _on_shared_session(self):
        """设备库窗口登录 / 退出 / 改昵称后，本窗口同步（同一个 sid）。"""
        if self._session_echo:
            return
        if SESSION.user and not self._user:
            self._user = SESSION.user
            self._sid = SESSION.sid
            self._admin = bool(SESSION.admin)
            if self.client:
                self.client.sid = self._sid
                self.client.user = self._user
            self._apply_login_state()
            self._restore_session()
        elif not SESSION.user and self._user:
            self._user = ""
            self._sid = ""
            self._admin = False
            if self.client:
                self.client.sid = ""
                self.client.user = ""
            self._apply_login_state()
            self.refresh()
        else:
            self._apply_login_state()
            self._sync_my_avatar(self._my_avatar_url)
            if self._owners:
                self.refresh()

    def _apply_login_state(self):
        logged = bool(self._user)
        self.account_panel.apply_auth(
            logged, SESSION.display or self._user, self._admin, False, False)
        self.chk_mine.setVisible(logged)
        if not logged:
            self.chk_mine.setChecked(False)
        self.cb_status.setVisible(bool(logged and self._admin))
        for b in (self.b_approve, self.b_reject, self.b_delete):
            b.setVisible(bool(logged and self._admin))
        self.b_upload.setEnabled(logged)
        self.b_upload_all.setEnabled(logged)
        self.b_like.setEnabled(bool(logged and self._current_pack()))
        self.b_dislike.setEnabled(bool(logged and self._current_pack()))
        if not logged:
            self._my_avatar_url = ""
            self._set_my_avatar_placeholder("")
        self._update_selected_btn()

    # ---------- 左上角头像（与设备库 / 网页共用同一份资料） ----------
    def _set_my_avatar_placeholder(self, name=""):
        label = self.account_panel.avatar_label
        name = str(name or SESSION.display or self._user or "")
        label.setPixmap(QPixmap())
        if not name:
            label.setText("?")
            label.setStyleSheet(
                "border-radius:14px;background:#f4f5f7;color:#5b6675;font-weight:700;")
            return
        hue = avatar_hue(name)
        bg = QColor.fromHsl((hue * 255) // 360, 158, 230).name()
        fg = QColor.fromHsl((hue * 255) // 360, 115, 82).name()
        label.setText(name[:1].upper())
        label.setStyleSheet(
            "border-radius:14px;background:%s;color:%s;font-weight:700;" % (bg, fg))

    def _apply_my_avatar_pixmap(self, pm):
        label = self.account_panel.avatar_label
        out = QPixmap(28, 28)
        out.fill(Qt.GlobalColor.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addEllipse(0, 0, 28, 28)
        painter.setClipPath(clip)
        painter.drawPixmap(0, 0, pm.scaled(
            28, 28, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation))
        painter.end()
        label.setText("")
        label.setPixmap(out)

    def _sync_my_avatar(self, url=""):
        """优先本地缓存；版本变化才请求服务端。取不到时回落到昵称首字色块。"""
        self._my_avatar_url = str(url or self._my_avatar_url or "")
        if not self._user:
            self._set_my_avatar_placeholder("")
            return
        path, ver_path = avatar_cache_paths(self._user)
        cached_ver = ""
        try:
            with open(ver_path, "r", encoding="utf-8") as f:
                cached_ver = f.read().strip()
        except OSError:
            cached_ver = ""
        if (path and self._my_avatar_url and os.path.isfile(path)
                and cached_ver == self._my_avatar_url):
            pm = QPixmap(path)
            if not pm.isNull():
                self._apply_my_avatar_pixmap(pm)
                return
        if not self._my_avatar_url:
            self._set_my_avatar_placeholder()
            return

        def job(progress):
            try:
                return self.client.fetch_avatar(self._user, small=True)
            except ShareError:
                return b""

        self._run(job, self._on_my_avatar, "正在同步头像…")

    def _on_my_avatar(self, raw):
        self.lbl_status.setText("")
        pm = QPixmap()
        if raw:
            pm.loadFromData(bytes(raw))
        if pm.isNull():
            self._set_my_avatar_placeholder()
            return
        self._apply_my_avatar_pixmap(pm)
        path, ver_path = avatar_cache_paths(self._user)
        try:
            if path:
                tmp = path + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(bytes(raw))
                os.replace(tmp, path)
            if ver_path:
                with open(ver_path, "w", encoding="utf-8") as f:
                    f.write(self._my_avatar_url)
        except OSError:
            pass

    def _login(self):
        if not self.client:
            return
        name = self.account_panel.user_edit.text().strip()
        pwd = self.account_panel.pass_edit.text()
        if not name or not pwd:
            QMessageBox.warning(self, "共享图库（在线）", "请填写账号和密码。")
            return

        def job(progress):
            self.client.login(name, pwd)
            return self.client.session()

        self._run(job, self._on_login, "正在登录…")

    def _on_login(self, data):
        data = data or {}
        self._user = str(data.get("user") or self.client.user or "").strip()
        self._sid = self.client.sid
        self._admin = bool(data.get("admin"))
        self._session_echo = True
        try:
            SESSION.set_login(self._sid, self._user,
                              nickname=str(data.get("nickname") or ""),
                              admin=self._admin)
        finally:
            self._session_echo = False
        self.account_panel.pass_edit.clear()
        self.lbl_status.setText("登录成功。")
        self._apply_login_state()
        self._sync_my_avatar(str(data.get("avatar_url") or ""))
        self.refresh()

    def _logout(self):
        if self.client:
            try:
                self.client.logout()
            except ShareError:
                pass
            self.client.sid = ""
            self.client.user = ""
        self._user = ""
        self._sid = ""
        self._admin = False
        self._session_echo = True
        try:
            SESSION.clear()
        finally:
            self._session_echo = False
        self._apply_login_state()
        self.refresh()

    def _open_account(self):
        if not self._user or not self.client:
            QMessageBox.information(self, "账号设置", "请先登录后再修改昵称与头像。")
            return
        dlg = AccountDialog(self.client, self)
        dlg.exec()
        # 昵称 / 头像保存后，按服务端最新资料刷新左上角头像与全部展示位
        self._restore_session()
        self._apply_login_state()
        self.refresh()

    # ---------- 上传 ----------
    def _my_lib_name(self):
        return str((self._my_pack or {}).get("name") or "")

    def _my_desc(self):
        return str((self._my_pack or {}).get("note") or "")

    def _ask_upload_meta(self, title):
        dlg = _UploadDialog(title, self._my_lib_name(), self._my_desc(), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        return dlg.values()

    def _upload_pending(self):
        paths, self._upload_paths = self._upload_paths, []
        if paths:
            self.upload_local_paths(paths)

    def _upload_single(self):
        """从本地图库挑一张已有图上传（追加到自己的在线图库包），不再新建文件。"""
        if not self._user:
            QMessageBox.information(self, "共享图库（在线）", "请先登录后再上传。")
            return
        paths = pick_gallery_files(self, multi=False,
                                   title="从本地图库选一张，上传到在线")
        if not paths:
            return
        self.upload_local_paths(paths[:1])

    def upload_local_paths(self, paths):
        """把本地图库里已有的文件直接推送到线上自己的图库包（可来自本地图库窗口）。"""
        paths = [p for p in (paths or []) if p]
        if not paths:
            return
        if not self._user:
            QMessageBox.information(self, "共享图库（在线）", "请先登录后再上传。")
            return
        path = paths[0]
        if not is_gallery_file(path):
            QMessageBox.warning(self, "共享图库（在线）", "只支持上传 DXF、STP 和图片文件。")
            return
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as exc:
            QMessageBox.warning(self, "共享图库（在线）", "读取文件失败：%s" % exc)
            return
        meta = self._ask_upload_meta("上传到我的在线图库")
        if not meta:
            return
        lib_name, desc = meta
        name = os.path.basename(path)
        type_key = type_of_name(name)
        relative_path = name
        normalized = os.path.normcase(os.path.abspath(path))
        for entry in self.local_lib.scan():
            if os.path.normcase(os.path.abspath(entry.get("path") or "")) == normalized:
                relative_path = entry.get("rel") or name
                break
        thumb = thumbnail_bytes({"path": path, "type": type_key}, 160, 100)
        self._run(lambda progress: self.client.upload_gallery(
            name, raw, type_key=type_key, desc=desc, lib_name=lib_name,
            source="本地图库 · 上传到在线", thumb_png=thumb or b"",
            progress=progress, path=relative_path),
            self._on_uploaded, "正在上传…", with_progress=True)

    def _upload_all(self):
        if not self._user:
            QMessageBox.information(self, "共享图库（在线）", "请先登录后再上传。")
            return
        items = self.local_lib.scan()
        if not items:
            QMessageBox.information(self, "共享图库（在线）",
                                    "本地图库是空的，没有可上传的内容。")
            return
        meta = self._ask_upload_meta("上传整个本地图库")
        if not meta:
            return
        lib_name, desc = meta
        tmp = os.path.join(tempfile.gettempdir(),
                           "oc_gallery_upload_%d.zip" % int(time.time()))
        thumb = b""
        try:
            thumb = thumbnail_bytes(items[0], 160, 100) if items else b""
        except Exception:
            thumb = b""
        name = "%s.zip" % (lib_name or ("图库_%s" % time.strftime("%Y%m%d")))

        def job(progress):
            progress(0, "正在打包本地图库…")
            self.local_lib.export_zip(tmp, with_thumbs=True)
            with open(tmp, "rb") as f:
                raw = f.read()
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self.client.upload_gallery(
                name, raw, type_key="pack", desc=desc, lib_name=lib_name,
                source="客户端整库上传", thumb_png=thumb or b"",
                progress=progress)

        self._run(job, self._on_uploaded, "正在上传整个图库…", with_progress=True)

    def _on_uploaded(self, data):
        self.lbl_status.setText("")
        self.progress.setValue(100)
        self.lbl_progress.setText("上传完成")
        self._hide_progress_soon()
        data = data or {}
        if data.get("duplicate"):
            QMessageBox.information(
                self, "共享图库（在线）",
                "相同内容已在你自己的图库包里，未重复保存。")
        elif data.get("id"):
            added = int(data.get("added") or 0)
            tail = "等待管理员审核后公开。" if data.get("status") == "pending" \
                else "已公开。"
            QMessageBox.information(
                self, "共享图库（在线）",
                "已追加到你的图库包「%s」（新增 %d 个文件）。%s"
                % (data.get("name") or self._my_lib_name() or "我的图库",
                   added, tail))
        else:
            QMessageBox.warning(self, "共享图库（在线）", "服务器没有返回上传结果。")
        self.changed.emit()
        self._focus_owner = self._user
        self.refresh()

    # ---------- 管理 ----------
    def _admin_action(self, action):
        pack = None
        for it in self._owners.get(self._current_owner) or []:
            pack = it
            break
        if not pack:
            QMessageBox.information(self, "共享图库（在线）", "请先选择一位上传者。")
            return
        reason = ""
        if action == "reject":
            reason, ok = QInputDialog.getText(
                self, i18n.tr("审核图库"), i18n.tr("拒绝原因（必填）："))
            if not ok:
                return
            reason = reason.strip()
            if not reason:
                QMessageBox.warning(self, "审核图库", "请填写拒绝原因。")
                return
        elif action == "delete":
            if QMessageBox.question(
                    self, "删除图库",
                    "确定彻底删除该图库条目和原文件吗？不可恢复。") \
                    != QMessageBox.StandardButton.Yes:
                return
        self._run(lambda progress: self.client.admin_gallery(
            pack["id"], action, reason),
            lambda data: self._on_admin(data), "正在提交…")

    def _on_admin(self, data):
        self.lbl_status.setText("")
        self.refresh()

    # ---------- 其他 ----------
    def showEvent(self, event):
        super().showEvent(event)
        if self.client and not getattr(self, "_restored", False):
            self._restored = True
            self._restore_session()

    def closeEvent(self, event):
        SESSION.unsubscribe(self._on_shared_session)
        self._thumb_queue.clear()
        for worker in list(self._workers):
            if worker in self._thumb_pending.values() or not worker.wait(1500):
                _detach_worker(worker)
        self._workers = []
        super().closeEvent(event)
