"""共享设备库窗口：在桌面端直接登录服务器、浏览/上传/下载设备库与单个零部件。

服务端接口完全沿用现有网页服务（/api/login、/api/libraries、/api/upload、
/library/<id>、/part/<id>/<index>），网页端零改动。
所有网络请求都在后台 QThread 里执行，UI 线程只负责刷新界面与进度。

第一批体验改进：
- 「记住密码」用 Windows DPAPI 加密保存（非 Windows 自动降级为不记住）；
- 服务器地址统一在「设置 → 共享设备库」里配置，沿用 devlib/share_url；
- 默认走 https://orangecircuit.cloud；域名解析/TLS/超时失败时自动改用备用 IP 重试一次，
  并在窗口顶部明确提示当前用的是备用地址（不修改用户保存的地址）；
- 支持多选零部件、按设备类型筛选后批量下载；上传可直接从本地设备库选择。
"""
import base64
import ctypes
import gzip
import hashlib
import http.client
import json
import os
import re
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from functools import lru_cache
from urllib.parse import quote, urlencode, urlsplit

from . import APP_WEBSITE, category_icons, category_presentation, i18n, theme
from .branch_tree import BranchTree, iter_tree_items
from .db import global_library_path, library_payload_from_sqlite

from PySide6.QtCore import (QBuffer, QByteArray, QSettings, QSize, Qt, QThread,
                            QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QImage, QPainter,
                           QPainterPath, QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QSplitter, QTableWidget,
                               QTableWidgetItem, QTextEdit, QTreeWidgetItem, QVBoxLayout, QWidget)

SETTINGS_URL_KEY = "devlib/share_url"      # 与旧版菜单/设置页共用，老配置可直接读取
SETTINGS_SID_KEY = "devlib/sid"
SETTINGS_USER_KEY = "devlib/username"
SETTINGS_NICK_KEY = "devlib/nickname"      # 展示名；为空回落账号名
SETTINGS_CRED_KEY = "devlib/cred_enc"      # DPAPI 加密后的账号密码
SETTINGS_AUTO_KEY = "devlib/auto_login"    # 是否记住密码并自动登录
SETTINGS_GEOM_KEY = "devlib/dialog_geometry"  # 记住窗口上次大小/位置
SETTINGS_SPLIT_KEY = "devlib/split_sizes"     # 卡片区/零件表上下分隔位置
MAX_ATTACHMENT_MB = 5                      # 单个零部件附件上限（服务端配置可覆盖）
LAYOUT_ATT_PREFIX = "__cabinet_layout__"   # 与 device_dialog 保持一致的柜内布局图前缀
STP_MESH_PREFIX = "__stp_mesh__"           # STP 网格附件前缀
LAYOUT_GEOM_PREFIX = "__layout_geom__"     # 手绘轮廓附件前缀
CARD_COLUMNS = 4                           # 自适应列数的初始值（窗口变宽后自动增加）
CARD_COLUMNS_MIN = 2                       # 最窄时至少 2 列
CARD_COLUMNS_MAX = 6                       # 足够宽时最多 6 列
CARD_MIN_WIDTH = 200                       # 自适应列宽的下限（卡片最小 190，不溢出）
CARD_VISIBLE_LIMIT = 24                    # 卡片区至少展示这么多个，再超出走「查看更多」
CARD_ROW_HEIGHT = 92                       # 卡片 82 高 + 10 行距
CARD_MIN_HEIGHT = 178                      # 上方卡片区最小高度：正好 2 行卡片
BOTTOM_MIN_HEIGHT = 120                    # 下方零件表最小可用高度（表头 + 1 行）
SETTINGS_PART_COLS_KEY = "devlib/part_column_widths"   # 零部件表列宽记忆
PART_COLUMN_DEFAULT_WIDTHS = (52, 72, 200, 140, 110, 150)  # 序号/预览/名称/型号/类型/引脚
DEFAULT_SHARE_URL = APP_WEBSITE
# 域名连不上（DNS 解析不到 / TLS 失败 / 超时）时的备用地址，只用于本次运行内的自动重试
FALLBACK_SHARE_URL = "http://118.89.24.62:8765"
ALL_CATEGORIES_KEY = "\x00all"             # cat_list「全部」项标识；未分类用空字符串区分
MAX_UPLOAD_BYTES = 120 * 1024 * 1024       # 与服务端默认 max_upload_mb=120 一致
AVATAR_MAX_BYTES = 2 * 1024 * 1024         # 与服务端一致
AVATAR_SIZE = 256


class ShareSession:
    """图库与共享设备库共用的登录会话（进程内唯一实例 SESSION）。

    两个窗口都从这里取 sid / 账号 / 昵称，登录、退出、改头像或昵称后
    通过回调互相通知；QSettings 只做持久化，不再各自维护一份登录判定。
    """

    def __init__(self):
        self._subs = []
        self.sid = ""
        self.user = ""
        self.nickname = ""
        self.admin = False
        self.reload()

    def reload(self):
        s = QSettings()
        self.sid = str(s.value(SETTINGS_SID_KEY, "", type=str) or "")
        self.user = str(s.value(SETTINGS_USER_KEY, "", type=str) or "")
        self.nickname = str(s.value(SETTINGS_NICK_KEY, "", type=str) or "")
        return self

    @property
    def display(self):
        """展示名：昵称优先，没有昵称回落账号名。"""
        return (self.nickname or "").strip() or self.user

    def subscribe(self, fn):
        if fn not in self._subs:
            self._subs.append(fn)

    def unsubscribe(self, fn):
        try:
            self._subs.remove(fn)
        except ValueError:
            pass

    def _notify(self):
        for fn in list(self._subs):
            try:
                fn()
            except Exception:
                pass

    def set_login(self, sid, user, nickname="", admin=False):
        s = QSettings()
        s.setValue(SETTINGS_SID_KEY, str(sid or ""))
        s.setValue(SETTINGS_USER_KEY, str(user or ""))
        s.setValue(SETTINGS_NICK_KEY, str(nickname or ""))
        s.sync()
        self.sid = str(sid or "")
        self.user = str(user or "")
        self.nickname = str(nickname or "")
        self.admin = bool(admin)
        self._notify()

    def set_profile(self, nickname=None, admin=None):
        if nickname is not None:
            self.nickname = str(nickname or "")
            QSettings().setValue(SETTINGS_NICK_KEY, self.nickname)
        if admin is not None:
            self.admin = bool(admin)
        self._notify()

    def clear(self):
        s = QSettings()
        s.remove(SETTINGS_SID_KEY)
        s.remove(SETTINGS_USER_KEY)
        s.remove(SETTINGS_NICK_KEY)
        s.sync()
        self.sid = ""
        self.user = ""
        self.nickname = ""
        self.admin = False
        self._notify()


SESSION = ShareSession()


def avatar_cache_dir():
    """本地头像缓存目录（与服务端 avatars/ 独立，不混入设备库文件）。"""
    base = os.path.join(os.path.expanduser("~"), ".orangecircuit", "avatars")
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        return ""
    return base


def avatar_cache_paths(username):
    key = hashlib.sha1(("oc-avatar:" + str(username or "")).encode("utf-8")).hexdigest()[:24]
    base = avatar_cache_dir()
    if not base:
        return "", ""
    return os.path.join(base, key + ".png"), os.path.join(base, key + ".ver")


def avatar_hue(name):
    h = 0
    for ch in str(name or "公"):
        h = (h * 31 + ord(ch)) % 360
    return h


def _derived_category_labels(parts):
    """为历史上只剩 custom_ 键的库补可读名称。

    优先使用用户已填写的子类型，其次使用零部件名称；多个名称有共同中文
    前后缀时取共同部分，否则取第一个名称。不会改写原始 category 键。
    """
    grouped = {}
    explicit = {}
    for part in parts or []:
        key = str((part or {}).get("category") or "").strip()
        if not key:
            continue
        label = str(part.get("category_name") or "").strip()
        if label and label != key:
            explicit[key] = label
            continue
        sub = str(part.get("subcategory") or "").strip()
        if sub:
            candidate = sub.split("/", 1)[0].strip()
        else:
            name = str(part.get("name") or "").strip()
            runs = re.findall(r"[\u4e00-\u9fff]{2,}", name)
            candidate = max(runs, key=len) if runs else name
        if candidate:
            grouped.setdefault(key, []).append(candidate)

    result = {}
    for key, candidates in grouped.items():
        if key in explicit:
            continue
        values = list(dict.fromkeys(candidates))
        if len(values) == 1:
            result[key] = values[0]
            continue
        suffix = os.path.commonprefix([value[::-1] for value in values])[::-1]
        prefix = os.path.commonprefix(values)
        if len(suffix) >= 2 and not suffix.isascii():
            result[key] = suffix
        elif len(prefix) >= 2 and not prefix.isascii():
            result[key] = prefix
        else:
            result[key] = values[0]
    return result


def _category_source(part, names, derived):
    key = str((part or {}).get("category") or "").strip()
    custom = str((part or {}).get("category_name") or "").strip()
    if custom and custom != key:
        return custom
    return names.get(key) or derived.get(key) or ("未分类" if not key else key)


# ---------------- Windows DPAPI（无第三方依赖） ----------------
def dpapi_available():
    """当前系统是否可用 Windows DPAPI。非 Windows 返回 False。"""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.crypt32)
    except Exception:
        return False


def _dpapi_call(encrypt, data):
    """调用 CryptProtectData / CryptUnprotectData，返回 bytes。"""
    if not dpapi_available():
        raise OSError("当前系统不支持 Windows DPAPI。")
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    raw = bytes(data)
    buf = ctypes.create_string_buffer(raw, max(1, len(raw)))
    blob_in = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    fn = (ctypes.windll.crypt32.CryptProtectData if encrypt
          else ctypes.windll.crypt32.CryptUnprotectData)
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI %s失败。" % ("加密" if encrypt else "解密"))
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def protect_text(text):
    """把明文加密成可直接写入 QSettings 的 base64 字符串。"""
    return base64.b64encode(_dpapi_call(True, str(text).encode("utf-8"))).decode("ascii")


def unprotect_text(token):
    """解密 protect_text 的产物；失败返回空串。"""
    try:
        raw = base64.b64decode(str(token or "").encode("ascii"))
        return _dpapi_call(False, raw).decode("utf-8")
    except Exception:
        return ""


class ShareError(Exception):
    """带“人话”提示的网络/接口错误。kind: http / ssl / network / protocol。"""

    def __init__(self, message, status=0, kind="network"):
        super().__init__(message)
        self.status = int(status or 0)
        self.kind = kind


def normalize_url(text):
    url = str(text or "").strip().rstrip("/")
    if not url:
        return ""
    if not re.match(r"^(http|https)://", url, re.I):
        url = "http://" + url
    return url


def saved_share_url():
    """读取 QSettings 里的服务器地址；为空时回退到默认地址。"""
    url = normalize_url(QSettings().value(SETTINGS_URL_KEY, "", type=str))
    return url or DEFAULT_SHARE_URL


def safe_filename(name, fallback="设备库"):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(name or "")).strip() or fallback
    return name[:120]


def human_size(num):
    try:
        num = int(num or 0)
    except (TypeError, ValueError):
        num = 0
    if num < 1024:
        return "%d B" % num
    if num < 1024 * 1024:
        return "%.1f KB" % (num / 1024.0)
    return "%.2f MB" % (num / (1024.0 * 1024.0))


def human_time(ts):
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def merge_oclib_files(paths, dest):
    """把多个单件 .oclib 合并成一个 .oclib（设备数组拼接，分类表合并）。"""
    merged = None
    for path in paths:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            continue
        if merged is None:
            merged = data
            merged["categories"] = dict(data.get("categories") or {})
            merged["devices"] = list(data.get("devices") or [])
        else:
            merged["devices"].extend(list(data.get("devices") or []))
            for key, val in (data.get("categories") or {}).items():
                merged["categories"].setdefault(key, val)
    if merged is None:
        raise ShareError("下载内容为空，无法合并。", kind="protocol")
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, separators=(",", ":"))
    return dest


def b64_size(text):
    """base64 文本对应的原始字节数（用于上传前的本地预检）。"""
    return len(str(text or "")) * 3 // 4


def mb_text(num_bytes):
    num_bytes = float(num_bytes or 0)
    if num_bytes < 1048576.0:
        return "%.1fKB" % (num_bytes / 1024.0)
    return "%.1fMB" % (num_bytes / 1048576.0)


def attachment_title(filename):
    """附件的人话名称：柜内布局图 / STP 网格 / 手绘轮廓 / 普通附件。"""
    name = str(filename or "")
    if name.startswith(LAYOUT_ATT_PREFIX):
        return "柜内布局图"
    if name.startswith(STP_MESH_PREFIX):
        return "STP 网格"
    if name.startswith(LAYOUT_GEOM_PREFIX):
        return "手绘轮廓"
    return "附件「%s」" % (name or "未命名附件")


def attachment_offender(devices, limit_bytes):
    """返回第一个超限附件提示（点名是哪个附件、多大、上限多少）；没有返回空串。"""
    for dev in devices or []:
        if not isinstance(dev, dict):
            continue
        dev_name = str(dev.get("name") or "").strip() or "未命名零部件"
        for att in dev.get("attachments") or []:
            if not isinstance(att, dict):
                continue
            fname = str(att.get("filename") or "")
            b64 = att.get("data_b64")
            size = b64_size(b64)
            if size <= limit_bytes:
                continue
            # base64 估算会因补位略大于原始字节，超过时按真实长度复核
            try:
                size = len(base64.b64decode(str(b64 or "")))
            except Exception:
                pass
            if size > limit_bytes:
                return ("零部件「%s」的%s %s，超过 %gMB 上限，请压缩或替换后再上传"
                        % (dev_name, attachment_title(fname), mb_text(size),
                           limit_bytes / 1048576.0))
    return ""


def _encode_image(image, limit_bytes):
    """把 QImage 压到 limit_bytes 内：先 PNG，再逐级缩小 + JPEG；失败返回 b""。"""
    for scale in (1.0, 0.85, 0.7, 0.55, 0.4, 0.28, 0.18):
        img = image
        if scale != 1.0:
            w = max(1, int(image.width() * scale))
            h = max(1, int(image.height() * scale))
            img = image.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        for fmt, quality in (("PNG", -1), ("JPG", 88), ("JPG", 76)):
            data = QByteArray()
            buf = QBuffer(data)
            buf.open(QBuffer.OpenModeFlag.WriteOnly)
            ok = img.save(buf, fmt, quality)
            buf.close()
            out = bytes(data) if ok else b""
            if out and len(out) <= limit_bytes:
                return out
    return b""


def _compress_b64_image(b64, limit_bytes):
    """解码 -> 压缩 -> 重新 base64；无法压缩到上限内返回 ("", 原始大小)。"""
    try:
        blob = base64.b64decode(str(b64 or ""))
    except Exception:
        return "", 0
    image = QImage()
    if not image.loadFromData(blob):
        return "", len(blob)
    out = _encode_image(image, limit_bytes)
    if not out:
        return "", len(blob)
    return base64.b64encode(out).decode("ascii"), len(blob)


def _compress_b64_blob(b64, limit_bytes):
    """文本类附件（STP 网格 / 手绘轮廓 JSON）gzip 后重新 base64。

    压完仍超过上限返回空串（由调用方给出明确提示）。
    """
    try:
        blob = base64.b64decode(str(b64 or ""))
    except Exception:
        return ""
    if not blob:
        return ""
    packed = gzip.compress(blob, 9)
    if len(packed) < len(blob) and len(packed) <= limit_bytes:
        return base64.b64encode(packed).decode("ascii")
    return ""


def optimize_library_payload(payload, limit_mb):
    """上传前处理所有超限资源。

    插头图片 / 柜内布局图先压缩；STP 网格与手绘轮廓 JSON 先 gzip。
    压不进上限的普通附件直接点名报错（附件名 + 实际大小 + 5MB 上限）。
    返回 (payload, 压缩提示列表, 错误提示)；错误提示非空时不应继续上传。
    """
    limit_bytes = int(float(limit_mb or MAX_ATTACHMENT_MB) * 1024 * 1024)
    notes, error = [], ""
    for dev in payload.get("devices") or []:
        if not isinstance(dev, dict):
            continue
        dev_name = str(dev.get("name") or "").strip() or "未命名零部件"
        for conn in dev.get("connectors") or []:
            if not isinstance(conn, dict):
                continue
            raw = conn.get("image_b64")
            if not raw or b64_size(raw) <= limit_bytes:
                continue
            new_b64, old_size = _compress_b64_image(raw, limit_bytes)
            if not new_b64:
                return payload, notes, (
                    "零部件「%s」的插头图片 %s，压缩后仍超过 %gMB 上限，请替换后再上传"
                    % (dev_name, mb_text(old_size), limit_bytes / 1048576.0))
            conn["image_b64"] = new_b64
            notes.append("零部件「%s」的插头图片 %s → %s（已压缩）"
                         % (dev_name, mb_text(old_size), mb_text(b64_size(new_b64))))
        for att in dev.get("attachments") or []:
            if not isinstance(att, dict):
                continue
            fname = str(att.get("filename") or "")
            raw = att.get("data_b64")
            if not raw or b64_size(raw) <= limit_bytes:
                continue
            try:
                old_size = len(base64.b64decode(str(raw)))
            except Exception:
                old_size = b64_size(raw)
            title = attachment_title(fname)
            if fname.startswith(LAYOUT_ATT_PREFIX):
                new_b64, _old = _compress_b64_image(raw, limit_bytes)
            elif (fname.startswith(STP_MESH_PREFIX)
                  or fname.startswith(LAYOUT_GEOM_PREFIX)):
                new_b64 = _compress_b64_blob(raw, limit_bytes)
            else:
                new_b64 = ""
            if not new_b64:
                return payload, notes, (
                    "零部件「%s」的%s %s，超过 %gMB 上限，压缩后仍放不进，"
                    "请精简或替换后再上传"
                    % (dev_name, title, mb_text(old_size),
                       limit_bytes / 1048576.0))
            att["data_b64"] = new_b64
            notes.append("零部件「%s」的%s %s → %s（已压缩）"
                         % (dev_name, title, mb_text(old_size),
                            mb_text(b64_size(new_b64))))
        bad = attachment_offender([dev], limit_bytes)
        if bad:
            return payload, notes, bad
    return payload, notes, error


@lru_cache(maxsize=2)
def _shared_ssl_context(insecure):
    context = ssl.create_default_context()
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


class SharedClient:
    """纯 Python 网络层：不依赖 Qt，便于单独测试。"""

    def __init__(self, base_url, sid="", insecure=False, timeout=20):
        self.base_url = normalize_url(base_url)
        if not self.base_url:
            raise ShareError("请先在「设置 → 共享设备库」填写服务器地址，"
                             "例如 https://orangecircuit.cloud", kind="protocol")
        self.sid = str(sid or "")
        self.insecure = bool(insecure)
        self.timeout = int(timeout)
        self.user = ""
        # 服务端下发的「类型键→中文名」映射，客户端与服务端共用同一份
        self.categories = {}
        # 单个零部件附件上限（/api/config 下发，未取到时用默认 5MB）
        self.max_attachment_mb = MAX_ATTACHMENT_MB
        # 本机系统代理偶尔会错误处理本站 TLS。首次失败后，本次客户端实例改用直连。
        self._bypass_system_proxy = False

    # ---------- 基础设施 ----------
    def _ssl_context(self):
        if not self.base_url.lower().startswith("https://"):
            return None
        return _shared_ssl_context(self.insecure)

    def _opener(self, *, direct=False):
        ctx = self._ssl_context()
        handlers = []
        if ctx is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        if direct or self._bypass_system_proxy:
            # 显式传入空代理表，阻止 urllib 再读取 Windows 系统代理。
            handlers.append(urllib.request.ProxyHandler({}))
        return urllib.request.build_opener(*handlers)

    def _open(self, req, timeout):
        """读取请求遇到连接重置时重试一次；系统代理故障时尝试直连。"""
        try:
            return self._opener().open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError) as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            reset = isinstance(reason, (ConnectionResetError, http.client.RemoteDisconnected))
            read_only = req.get_method() in ("GET", "HEAD")
            using_proxy = (not self._bypass_system_proxy
                           and urllib.request.getproxies().get(urlsplit(req.full_url).scheme))
            proxy_tls = (isinstance(reason, ssl.SSLError)
                         and not isinstance(reason, ssl.SSLCertVerificationError))
            direct = bool(using_proxy and (proxy_tls or (reset and read_only)))
            if not direct and not (reset and read_only):
                raise
            retry = urllib.request.Request(
                req.full_url, data=req.data, headers=dict(req.header_items()),
                origin_req_host=req.origin_req_host, unverifiable=req.unverifiable,
                method=req.get_method())
            retry.unredirected_hdrs.update(req.unredirected_hdrs)
            response = self._opener(direct=direct).open(retry, timeout=timeout)
            if direct:
                self._bypass_system_proxy = True
            return response

    def _headers(self, with_body):
        h = {"User-Agent": "OrangeCircuit-Desktop/1.0"}
        if with_body:
            h["Content-Type"] = "application/json"
        if self.sid:
            h["Cookie"] = "ocl_sid=" + self.sid
        return h

    def _take_sid(self, headers):
        for raw in (headers.get_all("Set-Cookie") or []):
            for part in raw.split(";"):
                piece = part.strip()
                if piece.startswith("ocl_sid="):
                    val = piece.split("=", 1)[1].strip()
                    if val:
                        self.sid = val
                        return val

    def _error_from(self, status, raw):
        msg = ""
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
            if isinstance(data, dict):
                msg = str(data.get("error") or "")
        except Exception:
            msg = ""
        if status == 401:
            return ShareError("登录已过期或未登录，请重新登录。", status, "http")
        if status == 403:
            return ShareError(msg or "没有权限执行该操作。", status, "http")
        if status == 413:
            return ShareError("文件超过服务器允许的大小（默认 120MB）。", status, "http")
        if status == 404:
            return ShareError(msg or "设备库或零部件不存在，可能已被删除。", status, "http")
        if status >= 500:
            return ShareError("服务器内部错误（HTTP %d），请稍后重试或联系管理员。" % status,
                              status, "http")
        return ShareError(msg or ("请求失败（HTTP %d）。" % status), status, "http")

    def _request(self, path, payload=None, method=None, timeout=None):
        url = self.base_url + path
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method,
                                     headers=self._headers(data is not None))
        try:
            with self._open(req, timeout or self.timeout) as resp:
                self._take_sid(resp.headers)
                raw = resp.read()
                try:
                    return json.loads(raw.decode("utf-8"))
                except ValueError:
                    raise ShareError("服务器返回了无法识别的数据（可能地址指错了）。", kind="protocol")
        except urllib.error.HTTPError as exc:
            raise self._error_from(exc.code, exc.read())
        except urllib.error.URLError as exc:
            raise self._connection_error(exc.reason)
        except (TimeoutError, OSError) as exc:
            raise self._connection_error(exc)

    def _connection_error(self, reason):
        detail = getattr(reason, "verify_message", None) or str(reason)
        host = urlsplit(self.base_url).hostname
        if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(reason):
            return ShareError("HTTPS 证书校验失败：%s\n校验信息：%s" % (host, detail),
                              kind="ssl")
        if isinstance(reason, ssl.SSLError):
            return ShareError("HTTPS 连接失败：%s\n错误信息：%s" % (host, detail))
        return ShareError("无法连接服务器 %s：%s" % (host, detail))

    # ---------- 账号 ----------
    def login(self, username, password):
        data = self._request("/api/login", {"username": username, "password": password})
        self.user = str(data.get("user") or username)
        return data

    def register(self, username, password, email="", agree_terms=True):
        """注册并自动登录（服务端直接下发会话 Cookie）。

        协议版本从服务端 /api/terms 读取，注册时必须带上 agree_terms 与版本号。
        """
        payload = {"username": str(username or "").strip(),
                   "password": str(password or "")}
        if str(email or "").strip():
            payload["email"] = str(email).strip()
        if agree_terms:
            try:
                info = self._request("/api/terms")
            except ShareError:
                raise ShareError("无法获取用户协议版本，请检查服务器地址或升级客户端后再注册。",
                                 kind="protocol")
            payload["agree_terms"] = True
            payload["terms_version"] = str((info or {}).get("version") or "")
            if not payload["terms_version"]:
                raise ShareError("服务器没有返回用户协议版本，请联系管理员。", kind="protocol")
        data = self._request("/api/register", payload)
        self.user = str(data.get("user") or username)
        return data

    def notifications(self):
        """通知列表：{ok, unread, notifications:[{id,type,library_name,reason,created,read}]}。"""
        return self._request("/api/notifications")

    def mark_notifications_read(self, ids=None):
        """ids 为列表时只标记这些；为空表示全部已读。"""
        payload = {"ids": [int(x) for x in ids]} if ids else {}
        return self._request("/api/notifications/read", payload)

    def admin_library(self, library_id, action, reason=""):
        """管理员审核：action=approve / hide / delete。仅管理员账号可用。"""
        return self._request("/api/admin/library",
                             {"id": str(library_id), "action": str(action),
                              "reason": str(reason or "")})

    def site_config(self):
        """公开站点配置：自助注册开关、站点名等（无需登录）。"""
        return self._request("/api/config")

    def session(self):
        """有效则返回 dict；未登录返回 None（不抛异常）。"""
        try:
            return self._request("/api/session")
        except ShareError as exc:
            if exc.status == 401:
                return None
            raise

    def logout(self):
        try:
            self._request("/api/logout", {})
        finally:
            self.sid = ""

    # ---------- 个人资料 / 头像 ----------
    def profile(self):
        """当前用户资料：user / email / admin / avatar_url。"""
        return self._request("/api/profile")

    def upload_avatar(self, png_bytes):
        """上传头像（服务端居中裁方形并缩放为 256/64）。"""
        raw = bytes(png_bytes or b"")
        if not raw:
            # 不再把空内容发给服务端，避免弹出「请选择一张图片」
            raise ShareError("没有读取到图片内容，请重新选择一张。", kind="protocol")
        if len(raw) > AVATAR_MAX_BYTES:
            raise ShareError("头像不能超过 2MB，请先压缩或裁剪。", kind="protocol")
        data = base64.b64encode(raw).decode("ascii")
        return self._request("/api/profile", {"image_b64": data})

    def set_nickname(self, nickname):
        """改昵称；空字符串表示清除昵称（回落账号名）。"""
        return self._request("/api/profile", {"nickname": str(nickname or "")})

    def fetch_avatar(self, username, small=False):
        """下载头像 PNG 字节；没有头像时抛出 404 的 ShareError。"""
        path = "/avatar/%s" % quote(str(username or ""), safe="")
        if small:
            path += "?size=s"
        return self._binary(path)

    def fetch_public_avatar(self, username, small=True):
        """游客可见的上传者头像（共享设备库 / 共享图库卡片用）。"""
        path = "/avatar-pub/%s" % quote(str(username or ""), safe="")
        if small:
            path += "?size=s"
        return self._binary(path)

    def _binary(self, path, timeout=None):
        url = self.base_url + path
        req = urllib.request.Request(url, headers=self._headers(False))
        try:
            with self._open(req, timeout or self.timeout) as resp:
                self._take_sid(resp.headers)
                return resp.read()
        except urllib.error.HTTPError as exc:
            raise self._error_from(exc.code, exc.read())
        except urllib.error.URLError as exc:
            raise self._connection_error(exc.reason)
        except (TimeoutError, OSError) as exc:
            raise self._connection_error(exc)

    # ---------- 设备库 ----------
    def libraries(self, q="", sort="time", review=False):
        params = {"sort": str(sort or "time")}
        if q:
            params["q"] = str(q)
        if review:
            params["review"] = "1"
        path = "/api/libraries?" + urlencode(params)
        data = self._request(path, timeout=min(self.timeout, 6))
        cats = data.get("categories")
        if isinstance(cats, dict) and cats:
            self.categories = dict(cats)
        return data.get("libraries") or []

    def upload(self, path, progress=None, previews=None, note="",
               library_name="", mode=""):
        """上传单个设备库文件（.oclib / .ocdb）；progress 为真实发送进度。

        mode="whole"：服务端按原始字节保存，不重排、不合并（整库上传）。
        """
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            raise ShareError("读取文件失败：%s" % exc)
        if size > MAX_UPLOAD_BYTES:
            raise ShareError("文件 %.2fMB 超过上限 %dMB。"
                             % (size / 1048576.0, MAX_UPLOAD_BYTES // 1048576), 413, "http")
        with open(path, "rb") as f:
            raw = f.read()
        # 客户端兜底：直接上传现成 .oclib 时也按附件上限预检，避免传到一半才失败
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            offender = attachment_offender(
                parsed.get("devices") or [],
                int(float(self.max_attachment_mb or MAX_ATTACHMENT_MB) * 1024 * 1024))
            if offender:
                raise ShareError(offender, 413, "http")
        payload = {"name": os.path.basename(path),
                   "data_b64": base64.b64encode(raw).decode("ascii")}
        if mode:
            payload["mode"] = str(mode)
        if note:
            payload["note"] = str(note)[:200]
        if library_name:
            payload["library_name"] = str(library_name)[:60]
        if previews:
            def _b64(value):
                if isinstance(value, (bytes, bytearray)):
                    return base64.b64encode(value).decode("ascii")
                return str(value or "")

            payload["previews"] = [
                {"index": int(item.get("index", i)),
                 "small": _b64(item.get("small")),
                 "large": _b64(item.get("large"))}
                for i, item in enumerate(previews)]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        parts = urlsplit(self.base_url)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        base_path = parts.path.rstrip("/")
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=120, context=self._ssl_context())
        else:
            conn = http.client.HTTPConnection(host, port, timeout=120)
        try:
            conn.putrequest("POST", base_path + "/api/upload")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body)))
            conn.putheader("User-Agent", "OrangeCircuit-Desktop/1.0")
            if self.sid:
                conn.putheader("Cookie", "ocl_sid=" + self.sid)
            conn.endheaders()
            sent, total = 0, len(body)
            step = 256 * 1024
            while sent < total:
                conn.send(body[sent:sent + step])
                sent += step
                if progress:
                    progress(min(100, int(sent * 100 / total)))
            resp = conn.getresponse()
            raw_resp = resp.read()
            if resp.status != 200:
                raise self._error_from(resp.status, raw_resp)
            try:
                return json.loads(raw_resp.decode("utf-8"))
            except ValueError:
                raise ShareError("服务器返回了无法识别的数据。", kind="protocol")
        except ssl.SSLError:
            raise ShareError("HTTPS 证书校验失败（自签名或域名不匹配）。", kind="ssl")
        except ShareError:
            raise
        except (http.client.HTTPException, OSError) as exc:
            raise ShareError("上传失败：%s" % exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def vote(self, lid, value):
        """点赞/点踩：value 为 1、-1 或 0（取消）。返回服务端计数与 my_vote。"""
        return self._request("/api/vote", {"id": lid, "value": int(value)})

    def delete_library(self, lid):
        """删除设备库（服务端仅允许上传者本人或管理员）。"""
        return self._request("/api/delete", {"id": str(lid)})

    def rename_library(self, name):
        """修改自己设备库的名称。"""
        return self._request("/api/library/rename", {"name": str(name)[:60]})

    def fetch_preview(self, lid, index, small=True):
        """下载零部件预览图 PNG 字节；没有预览时抛 404 的 ShareError。"""
        path = "/preview/%s/%d?size=%s" % (quote(str(lid), safe=""), int(index),
                                           "s" if small else "l")
        return self._binary(path, timeout=min(self.timeout, 8))

    def fetch_device_detail(self, lid, index, *, preview=False):
        suffix = "/%s/%d" % (quote(str(lid), safe=""), int(index))
        try:
            payload = self._request("/api/device-detail" + suffix + ("?preview=1" if preview else ""))
        except ShareError as exc:
            if exc.status != 404:
                raise
            payload = json.loads(self._binary("/part" + suffix).decode("utf-8"))
        devices = payload.get("devices") if isinstance(payload, dict) else None
        if not devices or not isinstance(devices[0], dict):
            raise ShareError("未找到零部件详情。", kind="protocol")
        return devices[0]

    def _download(self, path, dest, progress=None):
        os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
        req = urllib.request.Request(self.base_url + path, headers=self._headers(False))
        try:
            with self._open(req, 120) as resp:
                self._take_sid(resp.headers)
                if "text/html" in (resp.headers.get("Content-Type") or "").lower():
                    # 未登录时服务端会 302 到 /login，urllib 跟随后会拿到网页
                    raise ShareError("登录已过期或未登录，请重新登录。", 401, "http")
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                tmp = dest + ".part"
                with open(tmp, "wb") as f:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if progress and total:
                            progress(min(99, int(done * 100 / total)))
                os.replace(tmp, dest)
                if progress:
                    progress(100)
                return dest
        except urllib.error.HTTPError as exc:
            raise self._error_from(exc.code, exc.read())
        except urllib.error.URLError as exc:
            text = str(exc.reason)
            if isinstance(exc.reason, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in text:
                raise ShareError("HTTPS 证书校验失败（自签名或域名不匹配）。", kind="ssl")
            raise ShareError("下载失败：%s" % text)
        except (TimeoutError, OSError) as exc:
            raise ShareError("下载失败：%s" % exc)

    def download_library(self, lid, dest, progress=None):
        return self._download("/library/" + quote(str(lid)), dest, progress)

    def download_part(self, lid, index, dest, progress=None):
        return self._download("/part/%s/%s" % (quote(str(lid)), int(index)), dest, progress)


class _Worker(QThread):
    """把一个阻塞调用放到后台线程；progress(percent, text)。"""

    progressed = Signal(int, str)
    done = Signal(object)
    failed = Signal(object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            result = self._fn(lambda pct, text="": self.progressed.emit(int(pct), text))
        except ShareError as exc:
            self.failed.emit(exc)
        except Exception as exc:          # 兜底：不把 Python 堆栈丢给用户
            self.failed.emit(ShareError("操作失败：%s" % exc, kind="protocol"))
        else:
            self.done.emit(result)


class _ThumbWorker(QThread):
    """后台拉取一张预览缩略图。done/​failed 都带 (key, payload)。"""

    done = Signal(object)
    failed = Signal(object)

    def __init__(self, client, key, parent=None, *, split=False):
        super().__init__(parent)
        self._client = client
        self._split = split
        self._key = key                  # (lid, index, small)

    def run(self):
        lid, index, small = self._key
        try:
            try:
                if self._split:
                    data = self._client.fetch_device_detail(lid, index, preview=True)
                else:
                    data = self._client.fetch_preview(lid, index, small=small)
            except ShareError as exc:
                if exc.status != 404 or self._split:
                    raise
                data = self._client.fetch_device_detail(lid, index, preview=True)
            self.done.emit((self._key, data))
        except Exception as exc:
            self.failed.emit((self._key, exc))


class _AvatarWorker(QThread):
    """后台拉取上传者的公开头像；失败时保留首字母色块。"""

    done = Signal(object)
    failed = Signal(object)

    def __init__(self, client, username, parent=None):
        super().__init__(parent)
        self._client = client
        self._username = str(username or "")

    def run(self):
        try:
            data = self._client.fetch_public_avatar(self._username, small=True)
            self.done.emit((self._username, data))
        except Exception as exc:
            self.failed.emit((self._username, exc))


class _UploadOptionsDialog(QDialog):
    """上传 .oclib 文件时填写目标库名与备注。"""

    def __init__(self, library_name="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("上传到我的设备库")
        self.resize(420, 200)
        root = QVBoxLayout(self)
        target = QLabel("将上传到你的库：%s"
                        % (library_name or "（首次上传将创建你的库）"))
        target.setStyleSheet("font-weight:600;")
        target.setWordWrap(True)
        root.addWidget(target)
        form = QGridLayout()
        form.addWidget(QLabel("库名"), 0, 0)
        self.name_edit = QLineEdit(library_name or "我的设备库")
        self.name_edit.setMaxLength(60)
        form.addWidget(self.name_edit, 0, 1)
        form.addWidget(QLabel("备注"), 1, 0)
        self.note_edit = QLineEdit()
        self.note_edit.setMaxLength(200)
        self.note_edit.setPlaceholderText("可选，最多 200 字，所有人可见")
        form.addWidget(self.note_edit, 1, 1)
        root.addLayout(form)
        tip = QLabel("重复的零部件按（名称＋型号＋类型）覆盖旧内容，不会拒传。")
        tip.setStyleSheet("color:palette(mid);font-size:12px;")
        root.addWidget(tip)
        btns = QHBoxLayout()
        btns.addStretch(1)
        ok = QPushButton("开始上传")
        cancel = QPushButton("取消")
        btns.addWidget(ok)
        btns.addWidget(cancel)
        root.addLayout(btns)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)

    def values(self):
        return (self.name_edit.text().strip()[:60],
                self.note_edit.text().strip()[:200])


class _UploadPickerDialog(QDialog):
    """从本地设备库（通用库 + 当前工程）勾选要共享的零部件，可按设备类型筛选。"""

    def __init__(self, db, library_name="", parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("从本地设备库上传")
        self.resize(680, 500)
        self._cat_map = {}
        self._rows = []
        self._preview_cache = {}
        self._preview_queue = []
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(12)
        self.target_label = QLabel("将上传到你的库：%s"
                                   % (library_name or "（首次上传将创建你的库）"))
        self.target_label.setStyleSheet("font-weight:600;")
        self.target_label.setWordWrap(True)
        root.addWidget(self.target_label)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("设备类型："))
        self.cb_cat = QComboBox()
        self.cb_cat.addItem("全部类型", "")
        for key, label in db.list_categories():
            self._cat_map[key] = label
            self.cb_cat.addItem(label, key)
        top.addWidget(self.cb_cat, 1)
        self.btn_select_cat = QPushButton("全选当前类型")
        self.btn_clear = QPushButton("清除选择")
        top.addWidget(self.btn_select_cat)
        top.addWidget(self.btn_clear)
        root.addLayout(top)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["选择", "预览", "库", "设备类型", "零部件 / 型号"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setIconSize(QSize(88, 64))
        self.table.verticalHeader().setDefaultSectionSize(70)
        self.table.horizontalHeader().setFixedHeight(34)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 112)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        form = QGridLayout()
        form.addWidget(QLabel("库名："), 0, 0)
        self.name_edit = QLineEdit(library_name or "我的设备库")
        self.name_edit.setMaxLength(60)
        form.addWidget(self.name_edit, 0, 1)
        form.addWidget(QLabel("备注："), 1, 0)
        self.note_edit = QLineEdit()
        self.note_edit.setMaxLength(200)
        self.note_edit.setPlaceholderText("可选，最多 200 字，所有人可见")
        form.addWidget(self.note_edit, 1, 1)
        root.addLayout(form)

        tip = QLabel("勾选后点「打包并上传」，软件会在后台生成 .oclib 并上传，不再需要先导出文件。\n"
                     "共享库只按设备类型分类，不包含柜内/柜外等本地使用信息。")
        tip.setStyleSheet("color:palette(mid);font-size:12px;")
        tip.setWordWrap(True)
        root.addWidget(tip)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_ok = QPushButton("打包并上传")
        self.btn_cancel = QPushButton("取消")
        btns.addWidget(self.btn_ok)
        btns.addWidget(self.btn_cancel)
        root.addLayout(btns)

        self.cb_cat.currentIndexChanged.connect(self._fill)
        self.btn_select_cat.clicked.connect(self._select_visible)
        self.btn_clear.clicked.connect(self._clear_checks)
        self.btn_ok.clicked.connect(self._accept)
        self.btn_cancel.clicked.connect(self.reject)
        self.name_edit.textChanged.connect(
            lambda text: self.target_label.setText(
                "将上传到你的库：%s" % (text.strip() or "（首次上传将创建你的库）")))
        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(25)
        self._preview_timer.timeout.connect(self._pump_previews)
        self._fill()

    def _placeholder_icon(self):
        pm = QPixmap(96, 72)
        pm.fill(QColor("#f1f2f4"))
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QColor("#8b95a3"))
        font = QFont()
        font.setBold(True)
        font.setPixelSize(14)
        painter.setFont(font)
        painter.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "OC")
        painter.end()
        return QIcon(pm)

    def _fill(self):
        cat = str(self.cb_cat.currentData() or "")
        devices = self.db.list_devices("")
        if cat:
            devices = [d for d in devices if d.get("category") == cat]
        self._rows = devices
        self.table.setRowCount(len(devices))
        self._preview_queue = []
        fallback = self._placeholder_icon()
        for row, dev in enumerate(devices):
            chk = QTableWidgetItem("")
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, int(dev["id"]))
            self.table.setItem(row, 0, chk)
            preview = QTableWidgetItem("")
            preview.setIcon(fallback)
            self.table.setItem(row, 1, preview)
            scope_text = "通用库" if str(dev.get("scope")) == "global" else "当前工程"
            self.table.setItem(row, 2, QTableWidgetItem(scope_text))
            cat_label = self._cat_map.get(str(dev.get("category") or ""),
                                          str(dev.get("category") or "-"))
            self.table.setItem(row, 3, QTableWidgetItem(cat_label))
            self.table.setItem(row, 4, QTableWidgetItem(
                "%s / %s" % (dev.get("name") or "", dev.get("part_number") or "-")))
            self.table.setRowHeight(row, 70)
            dev_id = int(dev["id"])
            pm = self._preview_cache.get(dev_id)
            if isinstance(pm, QPixmap):
                preview.setIcon(QIcon(pm))
            elif dev_id not in self._preview_cache:
                self._preview_queue.append(dev_id)
        if self._preview_queue:
            self._preview_timer.start()
        else:
            self._preview_timer.stop()

    def _pump_previews(self):
        """分批生成预览，避免一次性渲染大量图元卡住窗口。"""
        try:
            from app.device_preview import png_bytes, render_device_image
        except Exception:
            self._preview_queue = []
            self._preview_timer.stop()
            return
        for _ in range(2):
            if not self._preview_queue:
                self._preview_timer.stop()
                break
            dev_id = self._preview_queue.pop(0)
            if dev_id in self._preview_cache:
                continue
            pm = None
            try:
                full = self.db.get_device_full(dev_id)
                if full:
                    raw = png_bytes(render_device_image(full, 120, 90))
                    if raw:
                        pm = QPixmap()
                        if not pm.loadFromData(raw, "PNG"):
                            pm = None
            except Exception:
                pm = None
            self._preview_cache[dev_id] = pm
            for row, dev in enumerate(self._rows):
                if int(dev["id"]) != dev_id:
                    continue
                item = self.table.item(row, 1)
                if item is not None:
                    item.setIcon(QIcon(pm) if isinstance(pm, QPixmap)
                                 else self._placeholder_icon())
                break

    def _select_visible(self):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.CheckState.Checked)

    def _clear_checks(self):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.CheckState.Unchecked)

    def _accept(self):
        ids = [self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
               for row in range(self.table.rowCount())
               if self.table.item(row, 0) is not None
               and self.table.item(row, 0).checkState() == Qt.CheckState.Checked]
        if not ids:
            QMessageBox.warning(self, "从本地设备库上传", "请至少勾选一个零部件。")
            return
        name = safe_filename(self.name_edit.text().strip() or "我的设备库")
        self.result_ids = [int(x) for x in ids]
        self.result_name = name
        self.result_library_name = self.name_edit.text().strip()[:60]
        self.result_note = self.note_edit.text().strip()[:200]
        self.accept()


class _RegisterDialog(QDialog):
    """注册新账号：用户名 + 密码，邮箱可选；注册前必须勾选同意用户协议。"""

    def __init__(self, parent=None, terms_url=""):
        super().__init__(parent)
        self.setWindowTitle("注册账号")
        self.resize(460, 330)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)
        tip = QLabel("注册成功后会自动登录。同一网络 24 小时内最多注册 3 个账号"
                     "（服务器可在 config.json 调整）。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:palette(mid);font-size:12px;")
        root.addWidget(tip)
        form = QGridLayout()
        form.addWidget(QLabel("用户名"), 0, 0)
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("字母、数字、_ . -，最多 32 位")
        self.user_edit.setMaxLength(32)
        form.addWidget(self.user_edit, 0, 1)
        form.addWidget(QLabel("密码"), 1, 0)
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("至少 6 位")
        form.addWidget(self.pass_edit, 1, 1)
        form.addWidget(QLabel("邮箱"), 2, 0)
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("可选，不填也能注册")
        form.addWidget(self.email_edit, 2, 1)
        root.addLayout(form)

        # 用户协议：链接用系统默认浏览器打开，必须勾选后才能点「注册」
        agree_row = QHBoxLayout()
        agree_row.setSpacing(4)
        self.agree_box = QCheckBox("我已阅读并同意")
        agree_row.addWidget(self.agree_box)
        link = QLabel()
        link.setTextFormat(Qt.TextFormat.RichText)
        if terms_url:
            href = str(terms_url).replace('"', "%22")
            link.setText('<a href="%s">《橘子电气软件与设备库共享服务用户协议》</a>' % href)
            link.setToolTip(terms_url)
            link.setCursor(Qt.CursorShape.PointingHandCursor)
            link.setStyleSheet("font-size:12.5px;")
            link.linkActivated.connect(
                lambda url: QDesktopServices.openUrl(QUrl(url)))
        else:
            link.setText("《橘子电气软件与设备库共享服务用户协议》")
            link.setStyleSheet("font-size:12.5px;color:palette(mid);")
        agree_row.addWidget(link, 1)
        root.addLayout(agree_row)
        self.agree_hint = QLabel("请先勾选同意用户协议")
        theme.set_text_tone(self.agree_hint, "warning")
        self.agree_hint.setStyleSheet("font-size:12px;")
        root.addWidget(self.agree_hint)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.ok_btn = QPushButton("注册并登录")
        self.ok_btn.setEnabled(False)
        cancel = QPushButton("取消")
        btns.addWidget(self.ok_btn)
        btns.addWidget(cancel)
        root.addLayout(btns)
        self.ok_btn.clicked.connect(self._accept)
        cancel.clicked.connect(self.reject)
        self.agree_box.toggled.connect(self._sync_agree)
        self.user_edit.setFocus()

    def _sync_agree(self, checked):
        self.ok_btn.setEnabled(bool(checked))
        self.agree_hint.setText("" if checked else "请先勾选同意用户协议")

    def _accept(self):
        if not self.agree_box.isChecked():
            QMessageBox.warning(self, "注册账号", "请先阅读并勾选同意《用户协议》。")
            return
        if not self.user_edit.text().strip():
            QMessageBox.warning(self, "注册账号", "请填写用户名。")
            return
        if len(self.pass_edit.text()) < 6:
            QMessageBox.warning(self, "注册账号", "密码至少 6 位。")
            return
        self.accept()

    def values(self):
        return (self.user_edit.text().strip(),
                self.pass_edit.text(),
                self.email_edit.text().strip())


class _ElidedLabel(QLabel):
    """按可用宽度中间省略的标签，避免长库名把卡片布局撑变形。"""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full = str(text or "")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self.setToolTip(self._full)
        self.setText(self._full)

    def set_full_text(self, text):
        self._full = str(text or "")
        self.setToolTip(self._full)
        self._refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self):
        width = max(0, self.width())
        text = self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, width)
        if text != self.text():
            self.setText(text)


class _PreviewLabel(QLabel):
    """右侧大图标签：保留原图，尺寸变化时重新等比缩放，避免图片被裁切。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._source = QPixmap()

    def set_source(self, pixmap):
        self._source = pixmap if isinstance(pixmap, QPixmap) else QPixmap()
        self._rescale()

    def clear_source(self):
        self._source = QPixmap()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self):
        if self._source.isNull():
            return
        w = max(16, self.width() - 12)
        h = max(16, self.height() - 12)
        self.setText("")
        QLabel.setPixmap(self, self._source.scaled(
            w, h, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))


class _LibraryCard(QFrame):
    """一个上传者的设备库卡片：头像作封面，正文只显示昵称与库信息。"""

    clicked = Signal(object)
    double_clicked = Signal(object)

    def __init__(self, lib, parent=None):
        super().__init__(parent)
        self.lib = dict(lib or {})
        self.lid = str(self.lib.get("id") or "")
        self.setObjectName("libCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(190)
        self.setFixedHeight(82)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        self.cover = QLabel()
        self.cover.setFixedSize(56, 56)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignVCenter)
        owner = str(self.lib.get("owner") or "未知作者")
        shown = str(self.lib.get("owner_name") or owner)
        hue = avatar_hue(owner)
        bg = QColor.fromHsl((hue * 255) // 360, 158, 230).name()
        fg = QColor.fromHsl((hue * 255) // 360, 115, 82).name()
        self.cover.setText((shown or owner)[:1].upper())
        self.cover.setStyleSheet(
            "border-radius:28px;background:%s;color:%s;"
            "font-weight:700;font-size:20px;" % (bg, fg))

        col = QVBoxLayout()
        col.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.author_label = _ElidedLabel(shown)
        self.author_label.setStyleSheet("font-weight:700;font-size:12.5px;")
        top.addWidget(self.author_label, 1)
        state = str(self.lib.get("status") or "approved")
        mine = bool(self.lib.get("mine"))
        if state in ("pending", "rejected"):
            self.setProperty("state", state)
        # 卡片只留上传人/库名/零件数；审核等异常状态才出小角标，其余进 tooltip
        reason = str(self.lib.get("status_reason") or "").strip()
        if mine and state == "rejected" and reason:
            short = reason if len(reason) <= 14 else reason[:14] + "…"
            text = "审核未通过 · " + short
        else:
            labels = {"approved": "我的" if mine else "", "pending": "审核中",
                      "rejected": "审核未通过", "deleted": "已删除"}
            text = labels.get(state, state)
            if mine and state != "approved":
                text = "我的 · " + text
        styles = {
            "pending": "background:#dcfce7;color:#15803d;",
            "rejected": "background:#fee2e2;color:#b91c1c;",
            "deleted": "background:#f1f3f5;color:#6b7280;",
        }
        self.badge = badge = QLabel(text)
        badge.setStyleSheet(
            "font-size:10.5px;font-weight:700;border-radius:7px;padding:1px 5px;"
            + styles.get(state, "background:#e8f6ee;color:#1f9254;"))
        if state == "rejected" and self.lib.get("status_reason"):
            badge.setToolTip("审核未通过 · 原因：%s" % self.lib.get("status_reason"))
        elif state == "deleted" and self.lib.get("status_reason"):
            badge.setToolTip("删除原因：%s" % self.lib.get("status_reason"))
        elif state == "pending":
            badge.setToolTip("审核中：通过后其他人才可见")
        badge.setVisible(bool(text))
        top.addWidget(badge)
        col.addLayout(top)

        name = str(self.lib.get("name") or "未命名设备库").strip() or "未命名设备库"
        self.name_label = _ElidedLabel(name)
        self.name_label.setStyleSheet(
            "font-size:12.5px;color:%s;" % theme.palette(theme.current())["fg"])
        col.addWidget(self.name_label)

        meta = "%d 零件" % int(self.lib.get("count") or 0)
        self.meta_label = QLabel(meta)
        self.meta_label.setStyleSheet("font-size:11px;color:palette(mid);")
        col.addWidget(self.meta_label)
        lay.addLayout(col, 1)

    def set_selected(self, selected):
        self.setProperty("selected", "true" if selected else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def set_cover(self, pixmap):
        if isinstance(pixmap, QPixmap) and not pixmap.isNull():
            self.cover.setPixmap(pixmap.scaled(
                56, 56, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation))
            self.cover.setStyleSheet("border-radius:28px;background:transparent;")
        else:
            self.cover.setPixmap(QPixmap())
            owner = str(self.lib.get("owner") or "?")
            shown = str(self.lib.get("owner_name") or owner)
            hue = avatar_hue(owner)
            bg = QColor.fromHsl((hue * 255) // 360, 158, 230).name()
            fg = QColor.fromHsl((hue * 255) // 360, 115, 82).name()
            self.cover.setText((shown or owner)[:1].upper())
            self.cover.setStyleSheet(
                "border-radius:28px;background:%s;color:%s;"
                "font-weight:700;font-size:20px;" % (bg, fg))

    def set_avatar(self, pixmap):
        """上传者头像直接作为卡片封面。"""
        self.set_cover(pixmap)

    def set_tooltip(self, text):
        self.setToolTip(text)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.lib)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.lib)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _AllLibrariesDialog(QDialog):
    """全部设备库列表：可搜索、按时间/下载/赞排序，选中后回到主窗口定位。"""

    def __init__(self, libs, current_id="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("全部设备库")
        self.resize(760, 520)
        self._all = list(libs or [])
        self._filtered = []
        self.chosen = None
        self._current_id = str(current_id or "")

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索：库名 / 上传者")
        self.search_edit.setClearButtonEnabled(True)
        top.addWidget(self.search_edit, 1)
        top.addWidget(QLabel("排序"))
        self.cb_sort = QComboBox()
        self.cb_sort.addItem("上传时间", "time")
        self.cb_sort.addItem("下载次数", "downloads")
        self.cb_sort.addItem("点赞数", "likes")
        top.addWidget(self.cb_sort)
        lay.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["库名", "上传人", "零件数", "上传时间", "下载", "赞"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.btn_open = QPushButton("定位到该库")
        self.btn_open.setDefault(True)
        self.btn_cancel = QPushButton("取消")
        buttons.addWidget(self.btn_open)
        buttons.addWidget(self.btn_cancel)
        lay.addLayout(buttons)

        self.search_edit.textChanged.connect(self._fill)
        self.cb_sort.currentIndexChanged.connect(self._fill)
        self.table.doubleClicked.connect(lambda *_: self._accept_current())
        self.btn_open.clicked.connect(self._accept_current)
        self.btn_cancel.clicked.connect(self.reject)
        self._fill()

    def _fill(self):
        query = self.search_edit.text().strip().casefold()
        sort = str(self.cb_sort.currentData() or "time")
        items = [lib for lib in self._all
                 if not query
                 or query in str(lib.get("name") or "").casefold()
                 or query in str(lib.get("owner") or "").casefold()
                 or query in str(lib.get("owner_name") or "").casefold()]
        key = {"downloads": "download_count", "likes": "like_count"}.get(sort, "mtime")
        items.sort(key=lambda lib: int(lib.get(key) or 0), reverse=True)
        self._filtered = items

        self.table.setRowCount(0)
        for row, lib in enumerate(items):
            self.table.insertRow(row)
            values = [str(lib.get("name") or "未命名设备库"),
                      str(lib.get("owner_name") or lib.get("owner") or "-"),
                      str(int(lib.get("count") or 0)),
                      human_time(lib.get("mtime")),
                      str(int(lib.get("download_count") or 0)),
                      str(int(lib.get("like_count") or 0))]
            first = QTableWidgetItem(values[0])
            first.setData(Qt.ItemDataRole.UserRole, lib)
            self.table.setItem(row, 0, first)
            for col, value in enumerate(values[1:], start=1):
                self.table.setItem(row, col, QTableWidgetItem(value))
        for row, lib in enumerate(items):
            if str(lib.get("id") or "") == self._current_id:
                self.table.selectRow(row)
                break
        if items and not self.table.selectionModel().hasSelection():
            self.table.selectRow(0)

    def _accept_current(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self._filtered):
            return
        self.chosen = self._filtered[row]
        self.accept()


class ShareLoginPanel(QGroupBox):
    """图库与共享设备库共用的登录区：布局 / 字段 / 按钮 / 提示完全一致。

    窗口只负责连接信号，并把 apply_auth() 的状态传进来，避免两套登录样式。
    """

    login_clicked = Signal()
    logout_clicked = Signal()
    register_clicked = Signal()
    account_clicked = Signal()

    def __init__(self, title="共享设备库", parent=None):
        super().__init__(title, parent)
        self._dpapi = dpapi_available()
        grid = QGridLayout(self)

        self.avatar_label = QLabel("?")
        self.avatar_label.setFixedSize(28, 28)
        self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_label.setStyleSheet(
            "border-radius:14px;background:#f4f5f7;color:#5b6675;font-weight:700;")
        grid.addWidget(self.avatar_label, 0, 0)
        self.site_label = QLabel(title)
        self.site_label.setStyleSheet("font-size:15px;font-weight:700;")
        grid.addWidget(self.site_label, 0, 1)
        self.state_label = QLabel("未登录")
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        self.state_label.setStyleSheet("font-weight:700;")
        grid.addWidget(self.state_label, 0, 2)
        self.btn_refresh = QPushButton("刷新列表")
        grid.addWidget(self.btn_refresh, 0, 3)

        self.user_label = QLabel("账号")
        grid.addWidget(self.user_label, 1, 0)
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("账号或邮箱")
        grid.addWidget(self.user_edit, 1, 1, 1, 3)

        self.pass_label = QLabel("密码")
        grid.addWidget(self.pass_label, 2, 0)
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("密码")
        grid.addWidget(self.pass_edit, 2, 1)
        self.chk_remember = QCheckBox("记住密码并自动登录")
        if self._dpapi:
            self.chk_remember.setToolTip(
                "密码用 Windows DPAPI 加密后保存在本机，只有当前 Windows 账户能解密；退出登录时清除。")
        else:
            self.chk_remember.setEnabled(False)
            self.chk_remember.setText("记住密码（当前系统不支持，已禁用）")
            self.chk_remember.setToolTip("非 Windows 或系统未提供 DPAPI，出于安全不保存密码。")
        grid.addWidget(self.chk_remember, 2, 2)
        self.btn_login = QPushButton("登录")
        self.btn_login.setProperty("accountAction", "login")
        grid.addWidget(self.btn_login, 2, 3)

        self.btn_notice = QPushButton("通知")
        self.btn_notice.setToolTip("查看管理员退回/删除等通知")
        grid.addWidget(self.btn_notice, 3, 0)
        # 自助注册已关闭：按钮保留但不显示，账号统一由管理员分配
        self.btn_register = QPushButton("注册账号")
        self.btn_register.setVisible(False)
        self.btn_register.setEnabled(False)
        grid.addWidget(self.btn_register, 3, 1)
        self.btn_account = QPushButton("账号设置（昵称 / 头像）")
        self.btn_account.setToolTip("修改昵称与头像；网页端与桌面客户端共用同一份资料")
        grid.addWidget(self.btn_account, 3, 2)
        self.btn_logout = QPushButton("退出登录")
        self.btn_logout.setProperty("accountAction", "logout")
        grid.addWidget(self.btn_logout, 3, 3)

        self.addr_hint = QLabel("尚未配置服务器地址，请前往「设置 → 共享设备库」填写。")
        theme.set_text_tone(self.addr_hint, "warning")
        self.addr_hint.setStyleSheet("font-size:12px;")
        self.addr_hint.setVisible(False)
        grid.addWidget(self.addr_hint, 4, 0, 1, 4)
        grid.setColumnStretch(1, 1)

        self.btn_login.clicked.connect(self.login_clicked)
        self.btn_logout.clicked.connect(self.logout_clicked)
        self.btn_register.clicked.connect(self.register_clicked)
        self.btn_account.clicked.connect(self.account_clicked)
        self.apply_auth(False)

    def set_address_ok(self, ok):
        self.addr_hint.setVisible(not ok)

    def apply_auth(self, logged, display="", admin=False, register_open=False,
                   busy=False):
        text = (i18n.trf("已登录 · {name}", name=display) +
                (i18n.tr("（管理员）") if admin else "")
                if logged else i18n.tr("未登录（仅可下载）"))
        self.state_label.setText(text)
        theme.set_text_tone(self.state_label, "success" if logged else "sub")
        for widget in (self.user_label, self.pass_label, self.user_edit, self.pass_edit,
                       self.chk_remember, self.btn_login):
            widget.setVisible(not logged)
        self.btn_login.setEnabled(not logged and not busy)
        self.btn_logout.setVisible(logged)
        self.btn_logout.setEnabled(logged and not busy)
        self.btn_account.setEnabled(logged and not busy)
        self.btn_account.setToolTip(
            "" if logged else "登录后可修改昵称与头像")
        can_register = bool(register_open and not logged and not busy)
        self.btn_register.setVisible(can_register)
        self.btn_register.setEnabled(can_register)
        self.user_edit.setEnabled(not logged and not busy)
        self.pass_edit.setEnabled(not logged and not busy)
        self.chk_remember.setEnabled(self._dpapi and not logged and not busy)


class AccountDialog(QDialog):
    """账号设置：改昵称 + 改头像（图库与设备库共用同一个入口）。"""

    changed = Signal()

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.client = client
        self.setWindowTitle("账号设置")
        self.setMinimumWidth(440)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 12)
        v.setSpacing(10)

        head = QHBoxLayout()
        self.avatar = QLabel("?")
        self.avatar.setFixedSize(56, 56)
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar.setStyleSheet(
            "border-radius:28px;background:#f4f5f7;color:#5b6675;font-weight:700;"
            "font-size:18px;")
        head.addWidget(self.avatar)
        info = QVBoxLayout()
        info.setSpacing(2)
        self.lbl_user = QLabel("")
        self.lbl_user.setStyleSheet("font-weight:700;font-size:14px;")
        self.lbl_hint = QLabel("上传者卡片、图库与设备库优先显示昵称；没有昵称回落账号名。")
        self.lbl_hint.setStyleSheet("color:palette(mid);font-size:11.5px;")
        self.lbl_hint.setWordWrap(True)
        info.addWidget(self.lbl_user)
        info.addWidget(self.lbl_hint)
        head.addLayout(info, 1)
        v.addLayout(head)

        form = QGridLayout()
        form.addWidget(QLabel("昵称"), 0, 0)
        self.ed_nick = QLineEdit()
        self.ed_nick.setMaxLength(20)
        self.ed_nick.setPlaceholderText("2~20 个字；留空恢复账号名")
        form.addWidget(self.ed_nick, 0, 1)
        self.lbl_nick = QLabel("")
        theme.set_text_tone(self.lbl_nick, "warning")
        self.lbl_nick.setStyleSheet("font-size:11.5px;")
        form.addWidget(self.lbl_nick, 1, 1)
        form.setColumnStretch(1, 1)
        v.addLayout(form)

        acts = QHBoxLayout()
        self.btn_avatar = QPushButton("更换头像…")
        self.btn_avatar.clicked.connect(self._pick_avatar)
        self.btn_save = QPushButton("保存昵称")
        self.btn_save.clicked.connect(self._save_nickname)
        # 关键：不能让「更换头像…」成为默认按钮，否则在昵称框里回车会弹出选图
        self.btn_avatar.setAutoDefault(False)
        self.btn_avatar.setDefault(False)
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(False)
        self.ed_nick.returnPressed.connect(self._save_nickname)
        acts.addWidget(self.btn_avatar)
        acts.addWidget(self.btn_save)
        acts.addStretch(1)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_btn = box.button(QDialogButtonBox.StandardButton.Close)
        close_btn.setText("关闭")
        close_btn.setAutoDefault(False)
        box.rejected.connect(self.reject)
        acts.addWidget(box)
        v.addLayout(acts)

        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color:palette(mid);font-size:11.5px;")
        v.addWidget(self.lbl_status)
        self._workers = []
        self._load()

    def _load(self):
        self.lbl_user.setText(SESSION.display or "未登录")
        self.ed_nick.setText(SESSION.nickname or "")
        self._set_avatar_from_cache()

    def _set_avatar_from_cache(self):
        small, _ver = avatar_cache_paths(SESSION.user)
        pm = QPixmap(small) if small else QPixmap()
        if not pm.isNull():
            self._apply_avatar(pm)
            return
        name = SESSION.display or "?"
        self.avatar.setPixmap(QPixmap())
        self.avatar.setText(name[:1].upper())
        hue = avatar_hue(name)
        bg = QColor.fromHsl((hue * 255) // 360, 158, 230).name()
        fg = QColor.fromHsl((hue * 255) // 360, 115, 82).name()
        self.avatar.setStyleSheet(
            "border-radius:28px;background:%s;color:%s;font-weight:700;font-size:18px;"
            % (bg, fg))

    def _apply_avatar(self, pm):
        out = QPixmap(56, 56)
        out.fill(Qt.GlobalColor.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addEllipse(0, 0, 56, 56)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, pm.scaled(
            56, 56, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation))
        painter.end()
        self.avatar.setText("")
        self.avatar.setPixmap(out)

    def _run(self, fn, done, busy=""):
        if busy:
            self.lbl_status.setText(busy)
        worker = _Worker(fn, self)
        worker.done.connect(done)
        worker.failed.connect(self._fail)
        worker.finished.connect(lambda w=worker: self._release(w))
        self._workers.append(worker)
        worker.start()

    def _release(self, worker):
        if worker in self._workers:
            self._workers.remove(worker)
        worker.deleteLater()

    def _fail(self, exc):
        self.lbl_status.setText("")
        QMessageBox.warning(self, "账号设置",
                            str(exc) if isinstance(exc, ShareError) else str(exc))

    def _save_nickname(self):
        text = self.ed_nick.text().strip()
        if text:
            if len(text) < 2 or len(text) > 20:
                self.lbl_nick.setText("昵称需要 2~20 个字")
                return
            if re.search(r"[\x00-\x1f\x7f<>\"'\\]", text):
                self.lbl_nick.setText("昵称不能包含引号、尖括号或控制字符")
                return
        self.lbl_nick.setText("")
        self._run(lambda progress: self.client.set_nickname(text),
                  self._on_saved, "正在保存昵称…")

    def _on_saved(self, data):
        data = data or {}
        name = str(data.get("nickname") or "")
        SESSION.set_profile(nickname=name)
        self.lbl_status.setText("昵称已保存：%s" % (SESSION.display or ""))
        self.lbl_user.setText(SESSION.display)
        self.changed.emit()

    def _pick_avatar(self):
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("选择头像"), "", i18n.tr("图片 (*.png *.jpg *.jpeg *.bmp *.webp)"))
        if not path:
            return
        try:
            if os.path.getsize(path) <= 0:
                QMessageBox.warning(self, "账号设置", "这张图片是空文件，请换一张。")
                return
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as exc:
            QMessageBox.warning(self, "账号设置", "读取图片失败：%s" % exc)
            return
        self._run(lambda progress: self.client.upload_avatar(raw),
                  self._on_avatar, "正在上传头像…")

    def _on_avatar(self, data):
        data = data or {}
        url = str(data.get("avatar_url") or "")
        self.lbl_status.setText("头像已更新，网页端同步生效。")
        if not url:
            return
        self._run(lambda progress: self.client.fetch_avatar(SESSION.user, small=True),
                  self._on_avatar_bytes, "正在刷新头像…")

    def _on_avatar_bytes(self, raw):
        pm = QPixmap()
        if raw:
            pm.loadFromData(raw)
        if not pm.isNull():
            self._apply_avatar(pm)
        self.changed.emit()

    def closeEvent(self, event):
        for worker in list(self._workers):
            if not worker.wait(1200):
                worker.setParent(None)
        self._workers = []
        super().closeEvent(event)


class SharedLibraryDialog(QDialog):
    library_changed = Signal()

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self._pal = theme.palette(theme.current())
        self._dark = theme.is_dark(theme.current())
        self.client = None
        self.user = ""
        self.admin = False
        self._libraries = []
        self._parts_all = []
        self._parts = []
        self._workers = []
        self._pending = None          # (fn, on_done, worker)：自签名证书/备用地址二次重试用
        self._failed_uploads = []
        self._upload_previews = {}
        self._busy = False
        self._auto_mode = False
        self._avatar_url = ""
        self._avatar_checked = False
        self._register_open = False
        self._max_attachment_mb = MAX_ATTACHMENT_MB
        self._dpapi = dpapi_available()
        # 登录态来自进程内共享会话（与「共享图库（在线）」同一份）
        self._sid = SESSION.sid
        self.user = SESSION.user
        self._url = saved_share_url()               # 未配置时用默认域名，老用户保存的地址原样沿用
        # 域名连不上时是否已自动切到备用 IP；只在本次窗口内有效，不写回设置
        self._using_fallback = False
        self._fallback_reason = ""
        self._thumbs = {}            # (lid, index, small) -> QPixmap
        self._thumb_pending = set()
        self._thumb_queue = []
        self._thumb_workers = []
        self._avatars = {}           # 上传者 -> QPixmap / None（无头像）
        self._avatar_pending = set()
        self._avatar_workers = []
        self._ph_small = self._make_placeholder()
        self._ph_icon = QIcon(self._ph_small)
        self._upload_name = ""
        self._upload_note = ""
        self._notifications = []
        self._notified_ids = set()
        self._notice_dialog = None
        self._notice_table = None
        self._notice_state = None
        self._unread = 0
        self._selected_id = ""
        self._cards = {}             # 库 id -> _LibraryCard
        self._show_all_cards = False
        self._card_columns = CARD_COLUMNS
        self._card_limit = CARD_VISIBLE_LIMIT
        self._split_saved = False
        self._split_ready = False
        self._clamping = False
        self._cat_names = self._builtin_categories()   # 服务端映射兜底
        self._derived_cat_names = {}
        self.setWindowTitle("共享设备库（在线）")
        self.setMinimumSize(900, 600)
        self.resize(1100, 760)
        self._restore_geometry()
        self._build_ui()
        self._restore_fields()
        self._apply_auth_state()
        SESSION.subscribe(self._on_shared_session)
        QTimer.singleShot(200, self._startup)

    def _on_shared_session(self):
        """另一个窗口登录 / 退出 / 改昵称后，用同一份会话更新本窗口。"""
        sid, user = SESSION.sid, SESSION.user
        if user and not self.user:
            # 图库窗口刚登录：直接沿用同一个 sid，不要求在这里再登录一次
            self.user = user
            self._sid = sid
            self.admin = bool(SESSION.admin)
            if self.client is not None:
                self.client.sid = sid
                self.client.user = user
            self._apply_auth_state()
            self._restore_session()
        elif not user and self.user:
            self.user = ""
            self._sid = ""
            self.admin = False
            if self.client is not None:
                self.client.sid = ""
                self.client.user = ""
            self._apply_auth_state()
            self._refresh()
        elif user:
            self._apply_auth_state()
            self._render_cards()

    def _builtin_categories(self):
        """当前软件的类型映射：本地自定义名称优先，内置名称兜底。"""
        try:
            from app.db import CATEGORY_NAMES
            names = dict(CATEGORY_NAMES)
        except Exception:
            names = {"relay": "继电器", "contactor": "接触器", "controller": "控制器",
                     "sensor": "传感器", "switch": "开关/按钮", "breaker": "断路器",
                     "power": "电源", "terminal": "端子", "cabinet": "柜子",
                     "other": "其他"}
        try:
            if self.db is not None:
                names.update(dict(self.db.list_categories()))
        except Exception:
            pass
        return names

    def _category_label(self, part):
        key = str((part or {}).get("category") or "").strip()
        source = _category_source(part, self._cat_names, getattr(self, "_derived_cat_names", {}))
        return category_presentation.label(key, source)

    def _category_path_label(self, part):
        category = str(part.get("category") or "")
        return " / ".join(filter(None, (self._category_label(part),
                                         category_presentation.display_path(
                                             category, str(part.get("subcategory") or "")))))

    def _restore_geometry(self):
        size = QSettings().value(SETTINGS_GEOM_KEY, QSize(1100, 760))
        if isinstance(size, QSize) and size.width() >= 900 and size.height() >= 600:
            self.resize(size)
        else:
            self.resize(1100, 760)

    def _save_geometry(self):
        QSettings().setValue(SETTINGS_GEOM_KEY, self.size())

    # ---------------- 卡片区高度 / 自适应列数 ----------------
    def _split_limits(self):
        """上方卡片区的最小/最大高度：2 行卡片起，最多占分隔区的 75%。"""
        top_min = CARD_MIN_HEIGHT
        total = self.body_splitter.height() if hasattr(self, "body_splitter") else 0
        if total <= 0:
            return top_min, top_min
        top_max = max(top_min, int(total * 0.75))
        top_max = min(top_max, max(top_min, total - BOTTOM_MIN_HEIGHT - 4))
        return top_min, top_max

    def _clamp_splitter(self):
        if self._clamping or not hasattr(self, "body_splitter"):
            return
        total = self.body_splitter.height()
        if total <= 0:
            return
        top, _bottom = self.body_splitter.sizes()
        top_min, top_max = self._split_limits()
        if top < top_min or top > top_max:
            top = max(top_min, min(top, top_max))
            self._clamping = True
            try:
                self.body_splitter.setSizes([top, max(0, total - top)])
            finally:
                self._clamping = False

    def _on_splitter_moved(self, pos, index):
        if self._clamping:
            return
        self._clamp_splitter()
        sizes = self.body_splitter.sizes()
        if sizes:
            QSettings().setValue(SETTINGS_SPLIT_KEY, list(sizes))
        self._sync_card_layout()

    def _auto_columns(self):
        """按卡片区可用宽度自适应列数：2~6 列，保证每列不窄于 CARD_MIN_WIDTH。"""
        if not hasattr(self, "card_scroll"):
            return self._card_columns
        width = self.card_scroll.viewport().width()
        if width <= 0:
            return self._card_columns
        spacing = self._card_grid.spacing()
        cols = (width + spacing) // (CARD_MIN_WIDTH + spacing)
        return max(CARD_COLUMNS_MIN, min(CARD_COLUMNS_MAX, int(cols)))

    def _visible_card_limit(self):
        """可见上限随高度增加；至少 CARD_VISIBLE_LIMIT，超出的走「查看更多」。"""
        height = self.card_scroll.viewport().height() if hasattr(self, "card_scroll") else 0
        rows = max(2, (height - 4) // CARD_ROW_HEIGHT) if height > 0 else 2
        return max(CARD_VISIBLE_LIMIT, self._card_columns * (rows + 1))

    def _sync_card_layout(self):
        if not hasattr(self, "card_scroll"):
            return
        cols = self._auto_columns()
        limit = self._visible_card_limit()
        if cols == self._card_columns and limit == self._card_limit:
            return
        self._card_columns = cols
        self._card_limit = limit
        if self._libraries:
            self._render_cards()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._split_ready:
            self._split_ready = True
            if not self._split_saved:
                total = self.body_splitter.height()
                if total > 0:
                    top_min, top_max = self._split_limits()
                    top = max(top_min, min(int(total * 0.62), top_max))
                    self._clamping = True
                    try:
                        self.body_splitter.setSizes([top, max(0, total - top)])
                    finally:
                        self._clamping = False
        self._sync_card_layout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "body_splitter"):
            self._clamp_splitter()
            self._sync_card_layout()

    def closeEvent(self, event):
        SESSION.unsubscribe(self._on_shared_session)
        self._save_geometry()
        super().closeEvent(event)

    def done(self, result):
        self._save_geometry()
        super().done(result)

    # ---------------- UI ----------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 登录区与「共享图库（在线）」共用同一个组件，保证布局/字段/按钮/提示一致
        self.account_panel = ShareLoginPanel("共享设备库（在线）", self)
        self.user_edit = self.account_panel.user_edit
        self.pass_edit = self.account_panel.pass_edit
        self.chk_remember = self.account_panel.chk_remember
        self.btn_login = self.account_panel.btn_login
        self.btn_logout = self.account_panel.btn_logout
        self.btn_register = self.account_panel.btn_register
        self.btn_notice = self.account_panel.btn_notice
        self.avatar_label = self.account_panel.avatar_label
        self.site_label = self.account_panel.site_label
        self.state_label = self.account_panel.state_label
        self.btn_refresh = self.account_panel.btn_refresh
        self.btn_avatar = self.account_panel.btn_account
        self.addr_hint = self.account_panel.addr_hint
        self.account_panel.set_address_ok(bool(self._url))
        root.addWidget(self.account_panel)

        # 实际在用备用地址时，这里明确说明，避免设置页显示域名、状态栏却出现 IP 而互相矛盾
        self.net_hint = QLabel("")
        self.net_hint.setWordWrap(True)
        theme.set_text_tone(self.net_hint, "warning")
        self.net_hint.setStyleSheet("font-size:12px;")
        self.net_hint.setVisible(False)
        root.addWidget(self.net_hint)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索：库名 / 上传者 / 零部件名称、型号")
        self.search_edit.setClearButtonEnabled(True)
        search_row.addWidget(self.search_edit, 1)
        self.btn_search = QPushButton("搜索")
        search_row.addWidget(self.btn_search)
        search_row.addWidget(QLabel("排序"))
        self.cb_sort = QComboBox()
        self.cb_sort.addItem("上传时间", "time")
        self.cb_sort.addItem("下载次数", "downloads")
        self.cb_sort.addItem("点赞数", "likes")
        search_row.addWidget(self.cb_sort)
        # 管理员审核筛选：与图库后台同一套措辞，默认「全部」
        self.cb_lib_status = QComboBox()
        for label, key in (("全部", ""), ("未审核", "pending"),
                           ("已通过", "approved"), ("已拒绝", "rejected")):
            self.cb_lib_status.addItem(label, key)
        self.cb_lib_status.setToolTip("按审核状态筛选设备库（仅管理员可见）")
        self.cb_lib_status.setVisible(False)
        self.cb_lib_status.currentIndexChanged.connect(lambda *_: self._render_cards())
        search_row.addWidget(self.cb_lib_status)
        root.addLayout(search_row)

        body = QSplitter(Qt.Orientation.Vertical)
        body.setChildrenCollapsible(False)
        self.body_splitter = body

        self.card_scroll = QScrollArea()
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.card_host = QWidget()
        self._card_grid = QGridLayout(self.card_host)
        self._card_grid.setContentsMargins(2, 2, 2, 2)
        self._card_grid.setSpacing(10)
        self._card_grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.card_scroll.setWidget(self.card_host)
        card_box = QWidget()
        card_box.setMinimumHeight(CARD_MIN_HEIGHT)   # 至少能完整显示 2 行卡片
        card_lay = QVBoxLayout(card_box)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(2)
        card_lay.addWidget(self.card_scroll, 1)
        more_row = QHBoxLayout()
        more_row.setContentsMargins(0, 0, 2, 0)
        more_row.addStretch(1)
        self.btn_more = QPushButton("查看更多…")
        self.btn_more.setToolTip("库太多时打开完整列表，可搜索、排序并定位到某个设备库")
        self.btn_more.setVisible(False)
        self.btn_more.clicked.connect(self._toggle_more_cards)
        more_row.addWidget(self.btn_more)
        card_lay.addLayout(more_row)
        body.addWidget(card_box)

        bottom = QWidget()
        bottom.setMinimumHeight(BOTTOM_MIN_HEIGHT)   # 拖动到顶时仍留住零件表
        bottom_lay = QHBoxLayout(bottom)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        bottom_lay.setSpacing(10)

        cat_panel = QWidget()
        cat_lay = QVBoxLayout(cat_panel)
        cat_lay.setContentsMargins(0, 0, 0, 0)
        cat_lay.setSpacing(4)
        cat_lay.addWidget(QLabel("设备类型"))
        self.cat_list = BranchTree()
        self.cat_list.setHeaderHidden(True)
        self.cat_list.setIndentation(16)
        self.cat_list.header().setStretchLastSection(False)
        self.cat_list.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.cat_list.setMinimumWidth(145)
        self.cat_list.setMaximumWidth(180)
        cat_lay.addWidget(self.cat_list, 1)
        bottom_lay.addWidget(cat_panel)

        self.part_table = QTableWidget(0, 6)
        self.part_table.setHorizontalHeaderLabels(
            ["序号", "预览", "零部件名称", "型号", "类型", "插头 / 引脚"])
        self.part_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.part_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.part_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.part_table.verticalHeader().setVisible(False)
        self.part_table.setIconSize(QSize(58, 44))
        self.part_table.verticalHeader().setDefaultSectionSize(50)
        self._setup_part_columns()
        self.part_table.itemDoubleClicked.connect(self._on_part_double_clicked)
        # 类型与引脚在右侧大预览里展示，窄列表不再重复占宽
        self.part_table.setColumnHidden(4, True)
        self.part_table.setColumnHidden(5, True)
        bottom_lay.addWidget(self.part_table, 1)

        self.detail_box = QFrame()
        self.detail_box.setObjectName("detailBox")
        self.detail_box.setMinimumWidth(260)
        self.detail_box.setMaximumWidth(320)
        detail_lay = QVBoxLayout(self.detail_box)
        detail_lay.setContentsMargins(10, 8, 10, 8)
        detail_lay.setSpacing(6)
        caption = QLabel("零部件预览")
        caption.setStyleSheet(
            "font-size:11.5px;letter-spacing:1px;color:%s;font-weight:700;" % self._pal["sub"])
        detail_lay.addWidget(caption)
        self.detail_image = _PreviewLabel("选择一个零部件\n这里显示大图")
        self.detail_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 只在空间充裕时撑大图片区：面板被分隔条压矮时允许收缩，
        # 否则布局会按 150px 硬性回夹，标题/信息文字被顶到图片上重叠。
        self.detail_image.setMinimumHeight(24)
        self.detail_image.setSizePolicy(QSizePolicy.Policy.Expanding,
                                        QSizePolicy.Policy.Preferred)
        self.detail_image.setStyleSheet(
            "background:%s;border:1px solid %s;border-radius:8px;"
            "color:%s;font-size:12px;" % (
                self._pal["input"] if self._dark else "#f7f8fa",
                self._pal["border"], self._pal["sub"]))
        detail_lay.addWidget(self.detail_image, 1)
        # 名称固定单行，超长中间省略，保证文字块高度恒定且永远在图片下方
        self.detail_title = _ElidedLabel("未选择零部件")
        self.detail_title.setStyleSheet("font-size:14px;font-weight:700;")
        detail_lay.addWidget(self.detail_title)
        self.detail_meta = QLabel("在左侧零件列表点选一项，可查看型号、类型与引脚信息。")
        self.detail_meta.setWordWrap(True)
        self.detail_meta.setStyleSheet(
            "font-size:11.5px;color:%s;line-height:1.6;" % self._pal["sub"])
        detail_lay.addWidget(self.detail_meta)
        bottom_lay.addWidget(self.detail_box)

        self.sel_label = QLabel("")
        self.sel_label.setStyleSheet("color:%s;font-size:11.5px;" % self._pal["sub"])
        bottom_lay.addWidget(self.sel_label)
        self.sel_label.setVisible(False)

        body.addWidget(bottom)
        body.setStretchFactor(0, 3)
        body.setStretchFactor(1, 2)
        body.setSizes([300, 240])
        saved = QSettings().value(SETTINGS_SPLIT_KEY, [])
        try:
            saved = [int(x) for x in saved]
        except (TypeError, ValueError):
            saved = []
        if len(saved) == 2 and saved[0] > 0 and saved[1] > 0:
            body.setSizes(saved)
            self._split_saved = True
        body.splitterMoved.connect(self._on_splitter_moved)
        root.addWidget(body, 1)

        if self._dark:
            card_bg = self._pal["panel"]
            card_bd = self._pal["border"]
            card_hover = self._pal["hover"]
            card_sel = self._pal["sel_bg"]
        else:
            card_bg, card_bd = "#ffffff", "#e3e6ea"
            card_hover, card_sel = "#fffaf6", "#fff5ed"
        self.setStyleSheet(
            "QFrame#libCard{background:%s;border:1px solid %s;border-radius:10px;}"
            "QFrame#libCard[state=\"pending\"]{border:2px solid #16a34a;}"
            "QFrame#libCard[state=\"rejected\"]{border:2px solid #dc2626;}"
            "QFrame#libCard:hover{border-color:#f0b489;background:%s;}"
            "QFrame#libCard[selected=\"true\"]{border:2px solid #e8611a;background:%s;}"
            "QFrame#detailBox{background:%s;border:1px solid %s;border-radius:10px;}"
            % (card_bg, card_bd, card_hover, card_sel, card_bg, card_bd))

        self.lib_state = QLabel("")
        self.lib_state.setWordWrap(True)
        self.lib_state.setStyleSheet("font-size:11.5px;")
        self.lib_state.setVisible(False)
        root.addWidget(self.lib_state)

        actions = QHBoxLayout()
        self.btn_upload_whole = QPushButton("上传整个本地库…")
        self.btn_upload_whole.setToolTip(
            "把本地通用设备库 .ocdb 整份原样上传（含全部附件与图片）")
        self.btn_upload_local = QPushButton("从本地设备库上传…")
        self.btn_upload = QPushButton("上传 .ocdb / .oclib 文件…")
        self.btn_retry = QPushButton("重试失败项")
        actions.addWidget(self.btn_upload_whole)
        actions.addWidget(self.btn_upload_local)
        actions.addWidget(self.btn_upload)
        actions.addWidget(self.btn_retry)
        actions.addStretch(1)
        self.btn_like = QPushButton("赞 0")
        self.btn_dislike = QPushButton("踩 0")
        self.btn_like.setEnabled(False)
        self.btn_dislike.setEnabled(False)
        actions.addWidget(self.btn_like)
        actions.addWidget(self.btn_dislike)
        self.btn_rename = QPushButton("改名")
        self.btn_delete = QPushButton("删除")
        self.btn_approve = QPushButton("审核通过")
        self.btn_reject = QPushButton("审核不通过")
        self.btn_approve.setVisible(False)
        self.btn_reject.setVisible(False)
        actions.addWidget(self.btn_rename)
        actions.addWidget(self.btn_delete)
        actions.addWidget(self.btn_approve)
        actions.addWidget(self.btn_reject)
        root.addLayout(actions)

        downloads = QHBoxLayout()
        downloads.addStretch(1)
        self.btn_download_lib = QPushButton("下载整库并导入")
        self.btn_download_part = QPushButton("下载选中零部件")
        self.btn_download_cat = QPushButton("下载此类型全部")
        downloads.addWidget(self.btn_download_cat)
        downloads.addWidget(self.btn_download_lib)
        downloads.addWidget(self.btn_download_part)
        root.addLayout(downloads)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        self.status = QLabel("")
        self.status.setStyleSheet("color:palette(mid);")
        root.addWidget(self.progress)
        root.addWidget(self.status)

        hint = QLabel("登录状态由服务器 config.json 的 session_minutes 控制（默认 720 分钟）。"
                      "共享库只按设备类型分类，不含柜内/柜外等本地使用信息。")
        hint.setStyleSheet("color:palette(mid);font-size:12px;")
        root.addWidget(hint)

        self.btn_upload_whole.clicked.connect(self._choose_upload_whole)
        self.btn_upload_local.clicked.connect(self._choose_upload_local)
        self.btn_upload.clicked.connect(self._choose_upload)
        self.btn_retry.clicked.connect(self._retry_uploads)
        self.btn_download_lib.clicked.connect(self._download_library)
        self.btn_download_part.clicked.connect(self._download_selected_parts)
        self.btn_download_cat.clicked.connect(self._download_category)
        self.btn_rename.clicked.connect(self._rename_library)
        self.btn_delete.clicked.connect(self._delete_library)
        self.btn_approve.clicked.connect(lambda: self._admin_review("approve"))
        self.btn_reject.clicked.connect(lambda: self._admin_review("hide"))
        self.account_panel.login_clicked.connect(self._login)
        self.account_panel.register_clicked.connect(self._register)
        self.account_panel.account_clicked.connect(self._open_account)
        self.btn_notice.clicked.connect(self._show_notifications)
        self.btn_logout.clicked.connect(self._logout)
        self.btn_refresh.clicked.connect(self._refresh)
        self.btn_search.clicked.connect(self._refresh)
        self.cb_sort.currentIndexChanged.connect(self._refresh)
        self.btn_like.clicked.connect(lambda: self._vote(1))
        self.btn_dislike.clicked.connect(lambda: self._vote(-1))
        self.search_edit.returnPressed.connect(self._refresh)
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.part_table.itemSelectionChanged.connect(self._update_selection_label)
        self._visible_thumb_timer = QTimer(self)
        self._visible_thumb_timer.setSingleShot(True)
        self._visible_thumb_timer.timeout.connect(self._request_visible_part_thumbs)
        self.part_table.verticalScrollBar().valueChanged.connect(self._schedule_visible_thumbs)
        self.part_table.verticalScrollBar().rangeChanged.connect(self._schedule_visible_thumbs)
        self.pass_edit.returnPressed.connect(self._login)
        self.cat_list.currentItemChanged.connect(self._apply_part_filter)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(350)
        self._search_timer.timeout.connect(self._refresh)

    def _restore_fields(self):
        s = QSettings()
        self.user_edit.setText(str(s.value(SETTINGS_USER_KEY, "", type=str) or ""))
        auto = bool(s.value(SETTINGS_AUTO_KEY, False, type=bool))
        self.chk_remember.setChecked(auto and self._dpapi)
        if auto and self._dpapi:
            token = str(s.value(SETTINGS_CRED_KEY, "", type=str) or "")
            cred = unprotect_text(token)
            if cred:
                try:
                    data = json.loads(cred)
                    self.user_edit.setText(str(data.get("username") or ""))
                    self.pass_edit.setText(str(data.get("password") or ""))
                except (ValueError, TypeError):
                    pass
        if not self._url:
            self.status.setText("请先在「设置 → 共享设备库」填写服务器地址。")

    # ---------------- 启动与配置 ----------------
    def _startup(self):
        if not self._url:
            self.status.setText("尚未配置服务器地址，请前往「设置 → 共享设备库」填写。")
            return
        # 图库窗口可能已经先登录：以共享会话为准，不要再用构造时的旧状态覆盖
        SESSION.reload()
        if SESSION.sid and not self._sid:
            self._sid = SESSION.sid
        if SESSION.user and not self.user:
            self.user = SESSION.user
            self.admin = bool(SESSION.admin)
        self._refresh_register_state()
        if self._sid:
            self._restore_session()
        elif self.chk_remember.isChecked() and self.pass_edit.text():
            self._login(auto=True)
        else:
            self._enter_guest("未登录（仅可下载）：可浏览和下载已公开设备库，上传需登录。")

    def _refresh_register_state(self):
        """后台开关自助注册时，客户端注册按钮同步显示/隐藏。"""
        if not self._ensure_client():
            return
        self._run_quiet(
            lambda progress: self.client.site_config(),
            lambda data: self._on_site_config(data))

    def _on_site_config(self, data):
        data = data or {}
        self._register_open = bool(data.get("register_open"))
        try:
            value = float(data.get("max_attachment_mb") or MAX_ATTACHMENT_MB)
            if value > 0:
                self._max_attachment_mb = value
        except (TypeError, ValueError):
            self._max_attachment_mb = MAX_ATTACHMENT_MB
        if self.client is not None:
            self.client.max_attachment_mb = self._max_attachment_mb
        self._apply_auth_state()

    def _enter_guest(self, reason=""):
        """无有效会话时进入游客模式：只读浏览/下载，不弹登录框阻塞。"""
        self._auto_mode = False
        self.user = ""
        self.admin = False
        self._sid = ""
        if self.client is not None:
            self.client.sid = ""
            self.client.user = ""
        SESSION.clear()
        self._apply_auth_state()
        if reason:
            self.status.setText(reason)
        if self._url:
            self._refresh()
        else:
            self.status.setText("尚未配置服务器地址，请前往「设置 → 共享设备库」填写。")

    def _restore_session(self):
        if not self._sid:
            return
        if not self._ensure_client():
            return
        self.client.sid = self._sid
        self._run(lambda progress: self.client.session(), self._on_session_restored,
                  "正在验证登录状态…")

    def _on_session_restored(self, data):
        if not data:
            self._sid = ""
            SESSION.clear()
            self._apply_auth_state()
            if self.chk_remember.isChecked() and self.pass_edit.text():
                self._login(auto=True)
            else:
                self._enter_guest("登录已过期，已进入游客模式（仅可下载）。")
            return
        self.user = str(data.get("user") or "")
        self.admin = bool(data.get("admin"))
        # 左上角统一用「共享设备库（在线）」，不再显示站点名「橘子电气」
        cats = data.get("categories")
        if isinstance(cats, dict) and cats:
            self._cat_names.update(cats)
        self._avatar_url = str(data.get("avatar_url") or "")
        self._avatar_checked = False
        self.client.user = self.user
        SESSION.set_login(self._sid, self.user,
                          nickname=str(data.get("nickname") or ""),
                          admin=self.admin)
        self._set_avatar_placeholder()
        self._apply_auth_state()
        self._refresh()
        QTimer.singleShot(500, self._load_notifications)

    def _apply_auth_state(self):
        logged = bool(self.user)
        self.account_panel.apply_auth(logged, SESSION.display or self.user,
                                      self.admin, self._register_open, self._busy)
        self.btn_notice.setEnabled(logged and not self._busy)
        self.btn_notice.setToolTip("" if logged else "登录后可查看通知")
        self.cb_lib_status.setVisible(bool(logged and self.admin))
        self._update_notice_button(self._unread)
        if not logged:
            self._set_avatar_placeholder("")
        self.btn_upload_local.setEnabled(logged and not self._busy)
        self.btn_upload_local.setToolTip("" if logged else "登录后可上传")
        self.btn_upload_whole.setEnabled(logged and not self._busy)
        self.btn_upload_whole.setToolTip("" if logged else "登录后可上传")
        self.btn_upload.setEnabled(logged and not self._busy)
        self.btn_upload.setToolTip("" if logged else "登录后可上传")
        can_browse = bool(self._url) and not self._busy
        self.btn_refresh.setEnabled(can_browse)
        self.btn_search.setEnabled(can_browse)
        lib = self._selected_library()
        # 游客也能下载已公开库；列表接口匿名只返回 approved
        has_lib = lib is not None
        can_manage = bool(logged and has_lib and lib and (lib.get("mine") or self.admin))
        can_rename = bool(logged and has_lib and lib and lib.get("mine"))
        self.btn_like.setText("赞 %d" % int((lib or {}).get("like_count") or 0))
        self.btn_dislike.setText("踩 %d" % int((lib or {}).get("dislike_count") or 0))
        self.btn_like.setEnabled(logged and has_lib and not self._busy)
        self.btn_dislike.setEnabled(logged and has_lib and not self._busy)
        self.btn_like.setToolTip("" if logged else "登录后可点赞")
        self.btn_dislike.setToolTip("" if logged else "登录后可点踩")
        self.btn_rename.setEnabled(can_rename and not self._busy)
        self.btn_rename.setToolTip(
            "" if can_rename else ("登录后可改名" if not logged
                                   else "只能修改自己上传的设备库名称"))
        self.btn_delete.setEnabled(can_manage and not self._busy)
        self.btn_delete.setToolTip(
            "" if can_manage else ("登录后可删除" if not logged
                                   else "只有上传者本人或管理员可以删除设备库"))
        pending = bool(has_lib and str((lib or {}).get("status") or "approved") == "pending")
        review_visible = bool(logged and self.admin and pending)
        self.btn_approve.setVisible(review_visible)
        self.btn_reject.setVisible(review_visible)
        self.btn_approve.setEnabled(review_visible and not self._busy)
        self.btn_reject.setEnabled(review_visible and not self._busy)
        self._update_library_state(lib if has_lib else None)
        has_part = bool(self.part_table.selectionModel()
                        and self.part_table.selectionModel().selectedRows())
        self.btn_download_lib.setEnabled(has_lib and not self._busy)
        self.btn_download_part.setEnabled(has_part and not self._busy)
        self.btn_download_cat.setEnabled(has_lib and bool(self._parts_all) and not self._busy)
        self.btn_retry.setEnabled(logged and bool(self._failed_uploads) and not self._busy)

    def _set_busy(self, busy, text=""):
        self._busy = busy
        self.progress.setVisible(busy)
        if busy:
            self.progress.setValue(0)
            self.status.setText(text)
        self._apply_auth_state()
        for w in (self.search_edit, self.cb_sort, self.cat_list):
            w.setEnabled(not busy)
        if busy:
            self.btn_retry.setEnabled(False)

    def _on_progress(self, pct, text):
        self.progress.setValue(max(0, min(100, int(pct))))
        if text:
            self.status.setText(text)

    # ---------------- 预览缩略图 ----------------
    def _make_placeholder(self):
        """没有预览图时的灰底「OC」占位，避免出现空白列。"""
        pm = QPixmap(88, 64)
        if self._dark:
            bg, bd, inner, fg = (self._pal["alt"], self._pal["border_strong"],
                                 self._pal["panel"], self._pal["sub"])
        else:
            bg, bd, inner, fg = "#f1f2f4", "#dfe3e8", "#ffffff", "#8b95a3"
        pm.fill(QColor(bg))
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QColor(bd))
        painter.setBrush(QColor(inner))
        painter.drawRoundedRect(4, 4, 80, 56, 8, 8)
        painter.setPen(QColor(fg))
        font = QFont()
        font.setBold(True)
        font.setPixelSize(16)
        painter.setFont(font)
        painter.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "OC")
        painter.end()
        return pm

    def _request_thumb(self, lid, index, small=True, priority=False):
        key = (str(lid), int(index), bool(small))
        if key in self._thumbs or key in self._thumb_pending or key in self._thumb_queue:
            return
        # 预览属于公开读接口：游客（未登录）也要加载，不能再用 self.user 拦掉
        if self.client is None:
            return
        if priority:
            self._thumb_queue.insert(0, key)
        else:
            self._thumb_queue.append(key)
        self._pump_thumbs()

    def _pump_thumbs(self):
        while self._thumb_queue and len(self._thumb_workers) < 4:
            key = self._thumb_queue.pop(0)
            if key in self._thumbs or key in self._thumb_pending:
                continue
            self._thumb_pending.add(key)
            from .db import resolve_variant
            part = next((part for lib in self._libraries if str(lib.get("id")) == key[0]
                         for part in lib.get("parts", []) if part.get("index") == key[1]), {})
            split = resolve_variant(part.get("category"), part.get("symbol_variant")) == "split"
            worker = _ThumbWorker(self.client, key, self, split=split)
            self._thumb_workers.append(worker)
            worker.done.connect(self._on_thumb_done)
            worker.failed.connect(self._on_thumb_failed)
            worker.finished.connect(lambda _w=worker: self._release_thumb(_w))
            worker.start()

    def _on_thumb_done(self, payload):
        key, data = payload
        self._thumb_pending.discard(key)
        pm = QPixmap()
        if isinstance(data, dict):
            from .device_preview import _preview_target, render_device_image
            width, height = (120, 70) if key[2] else (440, 300)
            connector_id, pins_shown = _preview_target(data)
            rendered = render_device_image(data, width, height, connector_id, pins_shown)
            if rendered is not None:
                pm = QPixmap.fromImage(rendered)
        elif data:
            pm.loadFromData(bytes(data), "PNG")
        ok = not pm.isNull()
        self._thumbs[key] = pm if ok else None
        self._apply_thumb(key)

    def _on_thumb_failed(self, payload):
        key, _exc = payload
        self._thumb_pending.discard(key)
        self._thumbs[key] = None
        self._apply_thumb(key)

    def _apply_thumb(self, key):
        lid, index, small = key
        pm = self._thumbs[key]
        if small:
            if lid == self._selected_id:
                for row, part in enumerate(self._parts):
                    if int(part.get("index", 0)) == index:
                        item = self.part_table.item(row, 1)
                        if item is not None:
                            item.setIcon(QIcon(pm) if pm is not None else self._ph_icon)
                        break
        elif lid == self._selected_id:
            selected = self._selected_parts()
            if selected and int(selected[0].get("index", 0)) == index:
                self._update_detail_preview()

    def _release_thumb(self, worker):
        if worker in self._thumb_workers:
            self._thumb_workers.remove(worker)
        worker.deleteLater()
        self._pump_thumbs()

    def _apply_thumbs(self):
        """把已缓存的缩略图贴到零件表与右侧大预览；卡片封面固定用头像。"""
        lib = self._selected_library()
        if lib:
            lid = str(lib.get("id") or "")
            for row, part in enumerate(self._parts):
                item = self.part_table.item(row, 1)
                if item is None:
                    continue
                pm = self._thumbs.get((lid, int(part.get("index", 0)), True))
                item.setIcon(QIcon(pm) if isinstance(pm, QPixmap) else self._ph_icon)
        self._update_detail_preview()

    def _ensure_client(self):
        if not self._url:
            QMessageBox.warning(self, "共享设备库",
                                "尚未配置服务器地址，请前往「设置 → 共享设备库」填写。")
            self.status.setText("尚未配置服务器地址，请前往「设置 → 共享设备库」填写。")
            return False
        target = FALLBACK_SHARE_URL if self._using_fallback else self._url
        if self.client is None or self.client.base_url != normalize_url(target):
            self.client = SharedClient(target, sid=self._sid)
            self.client.max_attachment_mb = self._max_attachment_mb
        return True

    def _update_net_hint(self):
        """明确写出当前实际在用的地址，避免与「设置」页显示的地址互相矛盾。"""
        if not self._using_fallback:
            self.net_hint.setText("")
            self.net_hint.setVisible(False)
            return
        lines = str(self._fallback_reason or "").strip().splitlines()
        reason = lines[0][:120] if lines else "连接失败"
        self.net_hint.setText(
            "当前使用备用地址 %s（原地址 %s 连接失败：%s）。"
            "域名恢复后重新打开本窗口会自动切回。" % (FALLBACK_SHARE_URL, self._url, reason))
        self.net_hint.setToolTip(
            "首次连接 %s 失败（DNS 解析不到 / 证书错误 / 超时），已自动改用备用 IP 重试。\n"
            "「设置 → 共享设备库」里的地址没有被修改，下次打开窗口会重新优先尝试域名。" % self._url)
        self.net_hint.setVisible(True)

    def _switch_to_fallback(self, reason):
        """切到备用 IP；只影响本次窗口，不写回 devlib/share_url。"""
        old = self.client
        self._using_fallback = True
        self._fallback_reason = reason
        self.client = SharedClient(FALLBACK_SHARE_URL,
                                   sid=self._sid or (old.sid if old else ""),
                                   insecure=bool(old.insecure) if old else False)
        self.client.max_attachment_mb = self._max_attachment_mb
        self._update_net_hint()

    def _try_fallback(self, worker, exc):
        """域名连不上（DNS / TLS / 超时）时，自动换备用 IP 重试一次。"""
        pending = self._pending
        if self._using_fallback or not pending or pending[2] is not worker:
            return False
        if not isinstance(exc, ShareError) or exc.status != 0:
            return False
        if exc.kind not in ("network", "ssl"):
            return False
        if normalize_url(self._url).lower() != DEFAULT_SHARE_URL.lower():
            return False
        fn, on_done = pending[0], pending[1]
        self._pending = None
        self._switch_to_fallback(str(exc))
        self._run(fn, on_done, "原地址连接失败，正在改用备用地址重试…")
        return True

    # ---------------- 后台任务 ----------------
    def _run(self, fn, on_done, busy_text):
        if self._busy:
            return
        self._set_busy(True, busy_text)
        worker = _Worker(fn, self)
        self._pending = (fn, on_done, worker)
        self._workers.append(worker)
        worker.progressed.connect(self._on_progress)
        worker.done.connect(lambda result: self._finish(worker, on_done, result))
        worker.failed.connect(lambda exc: self._fail(worker, exc))
        worker.start()

    def _run_quiet(self, fn, on_done):
        """后台执行但不占用界面忙碌状态，用于通知这类无感刷新。"""
        worker = _Worker(fn, self)
        self._workers.append(worker)
        worker.done.connect(
            lambda result: self._finish_quiet(worker, on_done, result))
        worker.failed.connect(lambda exc: self._release(worker))
        worker.start()

    def _finish_quiet(self, worker, on_done, result):
        self._release(worker)
        if on_done:
            on_done(result)

    def _finish(self, worker, on_done, result):
        self._release(worker)
        self._pending = None
        self._set_busy(False)
        self.status.setText("")
        if on_done:
            on_done(result)

    def _fail(self, worker, exc):
        self._release(worker)
        self._set_busy(False)
        # 域名连不上时优先自动换备用地址，而不是直接弹错误框
        if self._try_fallback(worker, exc):
            return
        if isinstance(exc, ShareError) and exc.kind == "ssl" and self.client \
                and not self.client.insecure and self._pending:
            answer = QMessageBox.question(
                self, "HTTPS 证书不受信任",
                "%s\n\n如果是自签名证书，可跳过校验继续（仅本次运行有效）。是否继续？" % exc,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer == QMessageBox.StandardButton.Yes:
                self.client.insecure = True
                fn, on_done = self._pending[0], self._pending[1]
                self._pending = None
                self._run(fn, on_done, "正在跳过证书校验重试…")
                return
        msg = str(exc) if isinstance(exc, ShareError) else ("操作失败：%s" % exc)
        if isinstance(exc, ShareError) and exc.status == 401:
            self._auto_mode = False
            self._enter_guest("%s（已进入游客模式，仅可下载）" % msg)
            return
        if self._auto_mode:
            self._auto_mode = False
            self._enter_guest("自动登录失败：%s（已进入游客模式，仅可下载）" % msg)
            return
        if isinstance(exc, ShareError) and exc.kind == "network":
            self.status.setText(msg)
            return
        QMessageBox.warning(self, "共享设备库", msg)

    def _release(self, worker):
        if worker in self._workers:
            self._workers.remove(worker)
        worker.deleteLater()

    # ---------------- 登录 ----------------
    def _login(self, auto=False):
        if not self._ensure_client():
            return
        name = self.user_edit.text().strip()
        pwd = self.pass_edit.text()
        if not name or not pwd:
            if not auto:
                QMessageBox.warning(self, "共享设备库", "请填写账号和密码。")
            return
        self._auto_mode = bool(auto)
        self._sid = ""
        self.client.sid = ""
        self._run(lambda progress: self.client.login(name, pwd), self._on_login,
                  "正在自动登录…" if auto else "正在登录…")

    def _on_login(self, data):
        self._auto_mode = False
        self.user = str(data.get("user") or self.user_edit.text().strip())
        self.admin = False
        self._sid = self.client.sid
        SESSION.set_login(self._sid, self.user)
        self._save_credentials()
        self.pass_edit.clear()
        self.status.setText("登录成功。")
        self._apply_auth_state()
        self._run(lambda progress: self.client.session(), self._on_session_restored,
                  "正在读取账号信息…")

    def _register(self):
        if not self._ensure_client() or self._busy:
            return
        if self.user:
            QMessageBox.information(self, "注册账号",
                                    "当前已登录，请先退出登录再注册新账号。")
            return
        dlg = _RegisterDialog(self, self.client.base_url.rstrip("/") + "/terms")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, pwd, email = dlg.values()
        self._sid = ""
        self.client.sid = ""
        self._auto_mode = False
        self.user_edit.setText(name)
        self.pass_edit.setText(pwd)
        self._run(lambda progress: self.client.register(name, pwd, email),
                  self._on_registered, "正在注册…")

    def _on_registered(self, data):
        if not (data or {}).get("user"):
            QMessageBox.warning(self, "注册账号",
                                "服务器没有返回账号信息，请稍后重试。")
            return
        self.status.setText("注册成功，已自动登录。")
        self._on_login(data)

    # ---------------- 通知（管理员退回 / 删除） ----------------
    def _load_notifications(self):
        if not self.user or not self._ensure_client():
            return
        self._run_quiet(lambda progress: self.client.notifications(),
                        self._on_notifications)

    def _on_notifications(self, data):
        data = data or {}
        self._notifications = list(data.get("notifications") or [])
        self._unread = int(data.get("unread") or 0)
        self._update_notice_button(self._unread)
        fresh = []
        for item in self._notifications:
            nid = int(item.get("id") or 0)
            if nid and not item.get("read") and nid not in self._notified_ids:
                self._notified_ids.add(nid)
                fresh.append(item)
        if self._notice_table is not None:
            self._fill_notice_table()
        if fresh:
            self._show_notifications(popup=True)

    def _update_notice_button(self, unread=0):
        unread = int(unread or 0)
        if unread > 0:
            self.btn_notice.setText("通知（%d）" % unread)
            theme.set_text_tone(self.btn_notice, "warning")
            self.btn_notice.setStyleSheet("font-weight:700;")
            self.btn_notice.setToolTip("有 %d 条未读通知，点击查看" % unread)
        else:
            self.btn_notice.setText("通知")
            theme.set_text_tone(self.btn_notice, None)
            self.btn_notice.setStyleSheet("")
            self.btn_notice.setToolTip("查看管理员退回/删除等通知")

    def _show_notifications(self, popup=False):
        if not self.user:
            QMessageBox.information(self, "通知", "请先登录后再查看通知。")
            return
        if self._notice_dialog is not None:
            self._notice_dialog.show()
            self._notice_dialog.raise_()
            self._notice_dialog.activateWindow()
            self._fill_notice_table()
            self._load_notifications()
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("通知")
        dlg.resize(640, 430)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self._notice_state = QLabel("")
        self._notice_state.setStyleSheet("color:palette(mid);")
        lay.addWidget(self._notice_state)
        table = QTableWidget(0, 4)
        table.setHorizontalHeaderLabels(["时间", "类型", "设备库", "说明"])
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(38)
        table.setShowGrid(False)
        table.setWordWrap(True)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(table, 1)
        self._notice_table = table
        self._notice_detail = QTextEdit()
        self._notice_detail.setReadOnly(True)
        self._notice_detail.setMinimumHeight(110)
        self._notice_detail.setPlaceholderText("选中一条通知查看完整备注。")
        lay.addWidget(self._notice_detail)
        table.itemSelectionChanged.connect(self._update_notice_detail)
        btns = QHBoxLayout()
        btn_sel = QPushButton("标记选中已读")
        btn_all = QPushButton("全部标记已读")
        btn_close = QPushButton("关闭")
        btn_sel.clicked.connect(self._mark_selected_notifications)
        btn_all.clicked.connect(lambda: self._mark_notifications(None))
        btn_close.clicked.connect(dlg.accept)
        btns.addStretch(1)
        btns.addWidget(btn_sel)
        btns.addWidget(btn_all)
        btns.addWidget(btn_close)
        lay.addLayout(btns)
        self._notice_dialog = dlg
        dlg.finished.connect(self._on_notice_closed)
        self._fill_notice_table()
        dlg.show()

    def _on_notice_closed(self, _result=0):
        self._notice_dialog = None
        self._notice_table = None
        self._notice_state = None
        self._notice_detail = None

    def _fill_notice_table(self):
        table = self._notice_table
        if table is None:
            return
        types = {"approved": "审核通过", "hidden": "审核未通过", "deleted": "已删除"}
        table.setRowCount(len(self._notifications))
        for row, item in enumerate(self._notifications):
            unread = not bool(item.get("read"))
            values = [human_time(item.get("created")),
                      types.get(str(item.get("type")), str(item.get("type") or "通知")),
                      str(item.get("library_name") or "-"),
                      str(item.get("reason") or "")]
            for col, val in enumerate(values):
                cell = QTableWidgetItem(val)
                if col == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, int(item.get("id") or 0))
                    if unread:
                        cell.setText(val + "（未读）")
                if unread:
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
                table.setItem(row, col, cell)
        table.resizeRowsToContents()
        if self._unread > 0:
            self._notice_state.setText("共 %d 条通知，其中 %d 条未读。点击任意一条可在下方查看完整备注。"
                                       % (len(self._notifications), self._unread))
        else:
            self._notice_state.setText("共 %d 条通知，已全部读过。点击任意一条可在下方查看完整备注。"
                                       % len(self._notifications))
        if self._notifications and table.currentRow() < 0:
            table.selectRow(0)
        self._update_notice_detail()

    def _update_notice_detail(self):
        detail = getattr(self, "_notice_detail", None)
        table = self._notice_table
        if detail is None or table is None:
            return
        row = table.currentRow()
        if row < 0 or row >= len(self._notifications):
            detail.clear()
            return
        item = self._notifications[row]
        types = {"approved": "审核通过", "hidden": "审核未通过", "deleted": "已删除"}
        result = types.get(str(item.get("type")), str(item.get("type") or "通知"))
        lines = [
            "设备库：%s" % (item.get("library_name") or "-"),
            "结果：%s" % result,
            "审批时间：%s" % human_time(item.get("created")),
            "审批人：%s" % (str(item.get("actor") or "").strip() or "-"),
            "",
            "管理员备注：",
            str(item.get("reason") or "（无备注）"),
        ]
        detail.setPlainText("\n".join(lines))

    def _mark_selected_notifications(self):
        table = self._notice_table
        if table is None:
            return
        rows = sorted({index.row() for index in table.selectedIndexes()})
        ids = []
        for row in rows:
            cell = table.item(row, 0)
            if cell is not None:
                nid = int(cell.data(Qt.ItemDataRole.UserRole) or 0)
                if nid:
                    ids.append(nid)
        if not ids:
            QMessageBox.information(self, "通知", "请先选中要标记已读的通知。")
            return
        self._mark_notifications(ids)

    def _mark_notifications(self, ids=None):
        if not self.user or not self._ensure_client():
            return
        ids = list(ids or [])
        self._run_quiet(
            lambda progress: self.client.mark_notifications_read(ids or None),
            self._on_notifications_marked)

    def _on_notifications_marked(self, data):
        self.status.setText("已标记为已读。")
        self._load_notifications()

    # ---------------- 头像（网页端与客户端共用） ----------------
    def _set_avatar_placeholder(self, name=None):
        name = str(name or SESSION.display or self.user or "")
        self.avatar_label.setPixmap(QPixmap())
        if not name:
            self.avatar_label.setText("?")
            self.avatar_label.setStyleSheet(
                "border-radius:14px;background:#f4f5f7;color:#5b6675;font-weight:700;")
            return
        hue = avatar_hue(name)
        bg = QColor.fromHsl((hue * 255) // 360, 158, 230).name()
        fg = QColor.fromHsl((hue * 255) // 360, 115, 82).name()
        self.avatar_label.setText(name[:1].upper())
        self.avatar_label.setStyleSheet(
            "border-radius:14px;background:%s;color:%s;font-weight:700;" % (bg, fg))

    def _set_avatar_pixmap(self, png_bytes):
        data = bytes(png_bytes or b"")
        if not data:
            return False
        pm = QPixmap()
        if not pm.loadFromData(data, "PNG"):
            return False
        self.avatar_label.setText("")
        self.avatar_label.setPixmap(pm.scaled(
            28, 28, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation))
        return True

    def _sync_avatar(self, url):
        """优先用本地缓存，版本号变化或没有缓存时才请求服务端。"""
        self._avatar_url = str(url or "")
        if not self.user:
            self._set_avatar_placeholder("")
            return
        path, ver_path = avatar_cache_paths(self.user)
        cached_ver = ""
        try:
            with open(ver_path, "r", encoding="utf-8") as f:
                cached_ver = f.read().strip()
        except OSError:
            cached_ver = ""
        if path and self._avatar_url and os.path.isfile(path) and cached_ver == self._avatar_url:
            try:
                with open(path, "rb") as f:
                    if self._set_avatar_pixmap(f.read()):
                        return
            except OSError:
                pass
        if not self._avatar_url:
            self._set_avatar_placeholder()
            return
        self._run(lambda progress: self.client.fetch_avatar(self.user),
                  self._on_avatar_fetched, "正在同步头像…")

    def _on_avatar_fetched(self, data):
        if not self.user:
            return
        if not self._set_avatar_pixmap(data):
            self._set_avatar_placeholder()
            return
        path, ver_path = avatar_cache_paths(self.user)
        try:
            if path:
                tmp = path + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(bytes(data or b""))
                os.replace(tmp, path)
            if ver_path:
                with open(ver_path, "w", encoding="utf-8") as f:
                    f.write(self._avatar_url)
        except OSError:
            pass

    def _open_account(self):
        """账号设置：昵称 + 头像（图库与设备库共用同一个对话框）。"""
        if not self.user:
            QMessageBox.information(self, "账号设置", "请先登录后再修改昵称与头像。")
            return
        if not self._ensure_client():
            return
        dlg = AccountDialog(self.client, self)
        dlg.changed.connect(self._on_account_changed)
        dlg.exec()
        self._on_account_changed()

    def _on_account_changed(self):
        if not self.user or not self.client:
            return
        self._run(lambda progress: self.client.profile(),
                  self._on_profile_refreshed, "正在同步账号资料…")

    def _on_profile_refreshed(self, data):
        data = data or {}
        nick = str(data.get("nickname") or "")
        if nick != SESSION.nickname:
            SESSION.set_profile(nickname=nick)
        self._avatar_url = str(data.get("avatar_url") or "")
        self._avatar_checked = True
        self._sync_avatar(self._avatar_url)
        self._apply_auth_state()
        self._refresh()
        self.status.setText("账号资料已更新：%s" % (SESSION.display or self.user))

    def _save_credentials(self):
        s = QSettings()
        if not self.chk_remember.isChecked() or not self._dpapi:
            s.remove(SETTINGS_CRED_KEY)
            s.setValue(SETTINGS_AUTO_KEY, False)
            return
        data = json.dumps({"username": self.user_edit.text().strip(),
                           "password": self.pass_edit.text()}, ensure_ascii=False)
        try:
            token = protect_text(data)
        except OSError as exc:
            self.status.setText("密码未保存：%s" % exc)
            s.remove(SETTINGS_CRED_KEY)
            s.setValue(SETTINGS_AUTO_KEY, False)
            return
        s.setValue(SETTINGS_CRED_KEY, token)
        s.setValue(SETTINGS_AUTO_KEY, True)

    def _clear_credentials(self):
        s = QSettings()
        s.remove(SETTINGS_CRED_KEY)
        s.setValue(SETTINGS_AUTO_KEY, False)
        self.chk_remember.setChecked(False)

    def _logout(self):
        client = self.client
        if client is not None:
            self._run(lambda progress: client.logout(), lambda result: None, "正在退出…")
        self.user = ""
        self.admin = False
        self._sid = ""
        self._avatar_url = ""
        self._avatar_checked = False
        SESSION.clear()
        self._clear_credentials()
        self._clear_cards()
        self._selected_id = ""
        self._libraries = []
        self._parts = []
        self._parts_all = []
        self.cat_list.blockSignals(True)
        self.cat_list.clear()
        self.cat_list.blockSignals(False)
        self.part_table.setRowCount(0)
        self._thumbs.clear()
        self._notifications = []
        self._notified_ids.clear()
        self._unread = 0
        if self._notice_dialog is not None:
            self._notice_dialog.close()
        self._update_detail_preview()
        self._apply_auth_state()
        self.status.setText("已退出登录，本机保存的密码已清除。")

    # ---------------- 零部件表列宽 ----------------
    def _setup_part_columns(self):
        """所有列可拖动调整；名称列给 200px 初始宽度，并记住上次的列宽。"""
        header = self.part_table.horizontalHeader()
        for col in range(self.part_table.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(36)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._part_header_menu)
        header.setToolTip("拖动表头可调整列宽；右键表头可恢复默认列宽")

        widths = list(PART_COLUMN_DEFAULT_WIDTHS)
        saved = QSettings().value(SETTINGS_PART_COLS_KEY, [])
        if isinstance(saved, (list, tuple)) and len(saved) == len(widths):
            try:
                widths = [max(0, int(w)) for w in saved]
            except (TypeError, ValueError):
                widths = list(PART_COLUMN_DEFAULT_WIDTHS)
        for col, width in enumerate(widths):
            if width:
                self.part_table.setColumnWidth(col, width)
        header.sectionResized.connect(self._save_part_column_widths)

    def _save_part_column_widths(self, *args):
        # 隐藏列读回宽度是 0，保留上次/默认值，避免把设置写成全 0
        prev = QSettings().value(SETTINGS_PART_COLS_KEY, [])
        prev = ([int(w) for w in prev]
                if isinstance(prev, (list, tuple)) and len(prev) == 6 else None)
        widths = []
        for i in range(self.part_table.columnCount()):
            width = self.part_table.columnWidth(i)
            if width <= 0:
                width = (prev[i] if prev else 0) or PART_COLUMN_DEFAULT_WIDTHS[i]
            widths.append(width)
        QSettings().setValue(SETTINGS_PART_COLS_KEY, widths)

    def _reset_part_columns(self):
        for col, width in enumerate(PART_COLUMN_DEFAULT_WIDTHS):
            self.part_table.setColumnWidth(col, width)
        QSettings().setValue(SETTINGS_PART_COLS_KEY,
                             list(PART_COLUMN_DEFAULT_WIDTHS))

    def _part_header_menu(self, pos):
        menu = QMenu(self.part_table)
        action = menu.addAction("恢复默认列宽")
        action.triggered.connect(self._reset_part_columns)
        menu.exec(self.part_table.horizontalHeader().mapToGlobal(pos))

    # ---------------- 列表 ----------------
    def _on_search_changed(self):
        if self._url:
            self._search_timer.start()

    def _refresh(self):
        # 游客也能刷新：服务端匿名只返回 approved 库
        if not self._ensure_client():
            return
        q = self.search_edit.text().strip()
        sort = str(self.cb_sort.currentData() or "time")
        self._run(lambda progress: self.client.libraries(
            q, sort, review=self.admin), self._fill_libraries,
                  "正在刷新列表…")

    def _library_tooltip(self, lib):
        """卡片悬停时显示完整信息（下架库带原因）。"""
        lib = lib or {}
        status = str(lib.get("status") or "approved")
        status_text = {"approved": "已公开", "hidden": "已下架",
                       "pending": "审核中", "deleted": "已删除"}.get(status, status)
        lines = ["库名：%s" % (lib.get("name") or "未命名设备库"),
                 "作者：%s" % (lib.get("owner_name") or lib.get("owner") or "-"),
                 "上传时间：%s" % human_time(lib.get("mtime")),
                 "零件数：%d" % int(lib.get("count") or 0),
                 "大小：%s" % human_size(lib.get("size")),
                 "下载 %d 次　赞 %d　踩 %d" % (
                     int(lib.get("download_count") or 0),
                     int(lib.get("like_count") or 0),
                     int(lib.get("dislike_count") or 0)),
                 "备注：%s" % (str(lib.get("note") or "").strip() or "无"),
                 "状态：%s" % status_text]
        if status == "pending":
            lines.append("待审核：提交人 %s，提交时间 %s" % (
                lib.get("owner_name") or lib.get("owner") or "-",
                human_time(lib.get("mtime"))))
            lines.append("提示：审核通过后其他人才可见，可在「通知」查看结果。")
        if status in ("hidden", "deleted") and lib.get("status_reason"):
            lines.append("%s原因：%s"
                         % ("审核未通过" if status == "hidden" else "删除",
                            lib.get("status_reason")))
        return "\n".join(lines)

    def _clear_cards(self):
        for card in list(self._cards.values()):
            self._card_grid.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self._cards = {}

    def _on_card_clicked(self, lib):
        self._select_library(lib)

    def _on_card_double_clicked(self, lib):
        self._select_library(lib)
        parts = self._parts_all or []
        if parts:
            self._open_remote_device_review(parts[0])

    def _on_part_double_clicked(self, item):
        if item is None:
            return
        row = item.row()
        if 0 <= row < len(self._parts):
            self._open_remote_device_review(self._parts[row])

    def _open_remote_device_review(self, part):
        lib = self._selected_library()
        if not lib or not self.client or not part or self._busy:
            return
        lid, index = lib["id"], int(part["index"])
        category = self._category_path_label(part)

        def show(device):
            from .shared_device_detail import SharedDeviceDetailDialog
            dialog = SharedDeviceDetailDialog(device, category, self)
            dialog.exec()
            dialog.deleteLater()

        self._run(lambda progress: self.client.fetch_device_detail(lid, index),
                  show, "正在读取零部件详情…")

    def _select_library(self, lib):
        lid = str((lib or {}).get("id") or "")
        if lid != self._selected_id:
            self._selected_id = lid
            for key, card in self._cards.items():
                card.set_selected(key == lid)
        self._show_parts()
        self._apply_auth_state()

    def _fill_libraries(self, libs):
        self._libraries = list(libs or [])
        cats = getattr(self.client, "categories", None)
        if isinstance(cats, dict) and cats:
            self._cat_names.update(cats)
        self._show_all_cards = False
        self._render_cards()

        if self._libraries:
            keep = next((item for item in self._libraries
                         if str(item.get("id") or "") == self._selected_id), None)
            self._select_library(keep or self._libraries[0])
        else:
            self._selected_id = ""
            self._show_parts()
        self._apply_thumbs()
        self._apply_avatars()
        for lib in self._libraries:
            owner = str(lib.get("owner") or "")
            if lib.get("owner_avatar"):
                self._request_avatar(owner)
            cover = lib.get("cover")
            if isinstance(cover, int):
                self._request_thumb(lib.get("id"), cover)
        shown = len(self._filtered_libraries())
        if shown != len(self._libraries):
            self.status.setText("共 %d 个设备库（当前筛选显示 %d 个）。"
                                % (len(self._libraries), shown))
        else:
            self.status.setText("共 %d 个设备库。" % len(self._libraries))
        self._apply_auth_state()
        if not self._avatar_checked:
            self._avatar_checked = True
            self._sync_avatar(self._avatar_url)

    def _filtered_libraries(self):
        """管理员按审核状态筛选后的列表；非管理员或选「全部」时原样返回。"""
        status = self.cb_lib_status.currentData() if hasattr(self, "cb_lib_status") \
            and self.cb_lib_status.isVisible() else ""
        if not status:
            return self._libraries
        return [x for x in self._libraries
                if str(x.get("status") or "approved") == status]

    def _render_cards(self):
        self._clear_cards()
        cols = max(1, self._card_columns)
        libs = self._filtered_libraries()
        visible = (libs if self._show_all_cards
                   else libs[:self._card_limit])
        for idx, lib in enumerate(visible):
            card = _LibraryCard(lib, self.card_host)
            card.set_tooltip(self._library_tooltip(lib))
            card.clicked.connect(self._on_card_clicked)
            card.double_clicked.connect(self._on_card_double_clicked)
            self._cards[str(lib.get("id") or "")] = card
            self._card_grid.addWidget(card, idx // cols, idx % cols)
        for col in range(CARD_COLUMNS_MAX):
            self._card_grid.setColumnStretch(col, 1 if col < cols else 0)

        total = len(libs)
        show_more = total > self._card_limit
        self.btn_more.setVisible(show_more)
        if show_more:
            if self._show_all_cards:
                self.btn_more.setText("收起，只显示前 %d 个" % self._card_limit)
            else:
                self.btn_more.setText("查看更多…（共 %d 个）" % total)
        self._apply_thumbs()
        self._apply_avatars()
        if self.client is not None:
            for lib in visible:
                owner = str(lib.get("owner") or "")
                if lib.get("owner_avatar"):
                    self._request_avatar(owner)
                cover = lib.get("cover")
                if isinstance(cover, int):
                    self._request_thumb(lib.get("id"), cover)

    def _apply_avatars(self):
        for lib in self._libraries:
            card = self._cards.get(str(lib.get("id") or ""))
            if card is None:
                continue
            owner = str(lib.get("owner") or "")
            pm = self._avatars.get(owner)
            if pm is not None:
                card.set_avatar(pm)

    def _request_avatar(self, owner):
        owner = str(owner or "")
        if not owner or owner in self._avatars or owner in self._avatar_pending:
            return
        if self.client is None:
            return
        self._avatar_pending.add(owner)
        worker = _AvatarWorker(self.client, owner, self)
        self._avatar_workers.append(worker)
        worker.done.connect(self._on_avatar_done)
        worker.failed.connect(self._on_avatar_failed)
        worker.finished.connect(lambda _w=worker: self._release_avatar(_w))
        worker.start()

    def _on_avatar_done(self, payload):
        owner, data = payload
        self._avatar_pending.discard(owner)
        pm = QPixmap()
        ok = bool(data) and pm.loadFromData(bytes(data or b""), "PNG")
        self._avatars[owner] = pm if ok else None
        self._apply_avatars()

    def _on_avatar_failed(self, payload):
        owner, _exc = payload
        self._avatar_pending.discard(owner)
        self._avatars[owner] = None

    def _release_avatar(self, worker):
        if worker in self._avatar_workers:
            self._avatar_workers.remove(worker)
        worker.deleteLater()

    def _toggle_more_cards(self):
        """库太多时打开完整列表；选中后展开全部卡片并定位到该库。"""
        if len(self._libraries) <= self._card_limit:
            return
        if self._show_all_cards:
            self._show_all_cards = False
            self._render_cards()
            lib = self._selected_library()
            if lib:
                self._select_library(lib)
            return
        dlg = _AllLibrariesDialog(self._libraries, self._selected_id, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.chosen:
            return
        lid = str(dlg.chosen.get("id") or "")
        self._show_all_cards = True
        self._render_cards()
        lib = next((item for item in self._libraries
                    if str(item.get("id") or "") == lid), dlg.chosen)
        self._select_library(lib)
        card = self._cards.get(lid)
        if card is not None:
            self.card_scroll.ensureWidgetVisible(card)

    def _selected_library(self):
        for lib in self._libraries:
            if str(lib.get("id") or "") == self._selected_id:
                return lib
        return None

    def _vote(self, value):
        lib = self._selected_library()
        if not lib or not self.user or self._busy:
            return
        lid = lib.get("id")
        value = int(value)
        target = 0 if int(lib.get("my_vote") or 0) == value else value

        def on_done(data):
            data = data or {}
            for item in self._libraries:
                if item.get("id") == lid:
                    item["like_count"] = int(data.get("like_count") or 0)
                    item["dislike_count"] = int(data.get("dislike_count") or 0)
                    item["my_vote"] = int(data.get("my_vote") or 0)
                    break
            card = self._cards.get(str(lid))
            if card is not None:
                card.set_tooltip(self._library_tooltip(lib))
            self._apply_auth_state()
            if str(self.cb_sort.currentData() or "time") == "likes":
                self._refresh()

        self._run(lambda progress: self.client.vote(lid, target), on_done,
                  "正在提交评价…")

    def _show_parts(self):
        lib = self._selected_library()
        self._parts_all = list((lib or {}).get("parts") or [])
        self._derived_cat_names = _derived_category_labels(self._parts_all)
        if not lib:
            self._parts = []
            self.part_table.setRowCount(0)
            self.cat_list.blockSignals(True)
            self.cat_list.clear()
            self.cat_list.blockSignals(False)
            self._update_detail_preview()
            return
        current = self.cat_list.currentItem()
        role = Qt.ItemDataRole.UserRole
        wanted = current.data(0, role) if current else ALL_CATEGORIES_KEY
        expanded = {item.data(0, role): item.isExpanded()
                    for item in iter_tree_items(self.cat_list) if item.childCount()}
        counts, labels = {}, {}
        for part in self._parts_all:
            category = str(part.get("category") or "")
            subcategory = str(part.get("subcategory") or "")
            pieces = subcategory.split("/") if subcategory else []
            for depth in range(len(pieces) + 1):
                path = "/".join(pieces[:depth])
                key = (category, path)
                if key not in counts:
                    counts[key] = 0
                    labels[key] = (
                        category_presentation.subcategory_label(category, path)
                        if depth else self._category_label(part))
                counts[key] += 1
        self.cat_list.blockSignals(True)
        self.cat_list.clear()
        all_item = QTreeWidgetItem(self.cat_list, ["全部 (%d)" % len(self._parts_all)])
        all_item.setData(0, role, ALL_CATEGORIES_KEY)
        nodes = {}
        target = all_item
        for key in sorted(counts):
            category, subcategory = key
            parent = nodes[(category, subcategory.rpartition("/")[0])] if subcategory else self.cat_list
            item = QTreeWidgetItem(parent, ["%s (%d)" % (labels[key], counts[key])])
            nodes[key] = item
            source = _category_source({"category": category}, self._cat_names, self._derived_cat_names)
            item.setIcon(0, theme.folder_icon() if subcategory else category_icons.category_icon(
                category, source))
            item.setToolTip(0, self._category_path_label(
                {"category": category, "subcategory": subcategory}))
            item.setData(0, role, json.dumps(key, ensure_ascii=False))
            if item.data(0, role) == wanted:
                target = item
        for item in nodes.values():
            if item.childCount():
                item.setExpanded(expanded.get(item.data(0, role), True))
        self.cat_list.setCurrentItem(target)
        self.cat_list.blockSignals(False)
        self._apply_part_filter()

    def _apply_part_filter(self, *_args):
        item = self.cat_list.currentItem()
        data = (str(item.data(0, Qt.ItemDataRole.UserRole) or "")
                if item else ALL_CATEGORIES_KEY)
        cat = None if data == ALL_CATEGORIES_KEY else data
        category, subcategory = json.loads(cat) if cat is not None else (None, "")
        self._parts = [p for p in self._parts_all if category is None or (
            str(p.get("category") or "") == category and (
                not subcategory or str(p.get("subcategory") or "") == subcategory
                or str(p.get("subcategory") or "").startswith(subcategory + "/")))]
        self.part_table.setRowCount(len(self._parts))
        for row, part in enumerate(self._parts):
            raw = str(part.get("name") or "").strip()
            has_name = bool(raw) and raw != "未命名设备"
            model = str(part.get("model") or "").strip()
            shown = raw if has_name else (model or "未命名零部件")
            if not has_name:
                shown += "（无名称·按型号显示）"
            values = [str(int(part.get("index", row)) + 1),
                      "",
                      shown,
                      model or "-",
                      self._category_path_label(part),
                      "%d 个 / %d 脚" % (int(part.get("connectors") or 0),
                                        int(part.get("pins") or 0))]
            for col, val in enumerate(values):
                item = QTableWidgetItem(val)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, int(part.get("index", row)))
                if col == 2:
                    item.setToolTip(shown)
                self.part_table.setItem(row, col, item)
        self.part_table.resizeRowsToContents()
        self.sel_label.setText("")
        self._apply_thumbs()
        self._schedule_visible_thumbs()
        self._update_detail_preview()
        self._apply_auth_state()

    def _selected_parts(self):
        model = self.part_table.selectionModel()
        if model is None:
            return []
        rows = sorted({i.row() for i in model.selectedRows()})
        return [self._parts[r] for r in rows if 0 <= r < len(self._parts)]

    def _schedule_visible_thumbs(self, *_):
        self._visible_thumb_timer.start(0)

    def _request_visible_part_thumbs(self):
        lib = self._selected_library()
        first = self.part_table.rowAt(0)
        if lib is None or first < 0:
            return
        last = self.part_table.rowAt(self.part_table.viewport().height() - 1)
        last = len(self._parts) - 1 if last < 0 else last
        for part in self._parts[first:last + 3]:
            self._request_thumb(lib["id"], int(part.get("index", 0)), priority=True)

    def _update_selection_label(self):
        parts = self._selected_parts()
        if not parts:
            self.sel_label.setText("")
        else:
            names = []
            for p in parts[:4]:
                raw = str(p.get("name") or "").strip()
                shown = raw if raw and raw != "未命名设备" \
                    else (str(p.get("model") or "").strip() or "未命名零部件")
                names.append("%s（%s）" % (shown, p.get("model") or "-"))
            more = " 等 %d 个" % len(parts) if len(parts) > 4 else ""
            self.sel_label.setText("已选：%s%s" % ("、".join(names), more))
        self._update_detail_preview()
        self._apply_auth_state()

    def _update_detail_preview(self):
        """右侧大预览：选中零部件时显示大图与基本信息，未选中给占位提示。"""
        lib = self._selected_library()
        parts = self._selected_parts()
        part = parts[0] if parts else None
        if not lib or not part:
            self.detail_image.clear_source()
            self.detail_image.setPixmap(QPixmap())
            self.detail_image.setText("选择一个零部件\n这里显示大图")
            self.detail_title.set_full_text("未选择零部件")
            self.detail_meta.setText("在左侧零件列表点选一项，可查看型号、类型与引脚信息。")
            return
        lid = str(lib.get("id") or "")
        index = int(part.get("index", 0))
        raw = str(part.get("name") or "").strip()
        model = str(part.get("model") or "").strip()
        shown = raw if raw and raw != "未命名设备" else (model or "未命名零部件")
        self.detail_title.set_full_text(shown)
        extra = "　等 %d 个已选" % len(parts) if len(parts) > 1 else ""
        self.detail_meta.setText(
            "型号：%s\n类型：%s\n插头：%d 个　引脚：%d 个\n序号：%d　所属：%s%s"
            % (model or "-", self._category_path_label(part),
               int(part.get("connectors") or 0), int(part.get("pins") or 0),
               index + 1, lib.get("name") or "-", extra))
        key = (lid, index, False)
        pm = self._thumbs.get(key)
        if isinstance(pm, QPixmap) and not pm.isNull():
            self.detail_image.set_source(pm)
        else:
            self.detail_image.clear_source()
            self.detail_image.setPixmap(QPixmap())
            if key in self._thumbs:
                self.detail_image.setText("预览加载失败")
            else:
                self.detail_image.setText("正在加载预览…")
                self._request_thumb(lid, index, small=False, priority=True)

    # ---------------- 上传 ----------------
    def _generate_previews(self, devices, title="共享设备库"):
        """在 GUI 线程生成上传预览；失败返回空列表，继续无预览上传。"""
        devices = list(devices or [])
        if not devices:
            return []
        try:
            from app.device_preview import build_previews
        except Exception as exc:
            QMessageBox.warning(self, title, "预览图生成失败，已仅上传设备库：%s" % exc)
            return []

        def on_progress(done, count):
            self.status.setText("正在生成预览图… %d/%d" % (int(done), int(count)))
            self.status.repaint()

        self.status.setText("正在生成预览图… 0/%d" % len(devices))
        self.status.repaint()
        try:
            return build_previews(devices, on_progress=on_progress)
        except Exception as exc:
            QMessageBox.warning(self, title, "预览图生成失败，已仅上传设备库：%s" % exc)
            return []

    def _my_library_name(self):
        for lib in self._libraries:
            if lib.get("mine") and str(lib.get("name") or "").strip():
                return str(lib["name"]).strip()
        return ""

    def _choose_upload_local(self):
        if self.db is None or not self._ensure_client():
            return
        dlg = _UploadPickerDialog(self.db, self._my_library_name(), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            payload = self.db.export_library_payload(device_ids=dlg.result_ids)
        except Exception as exc:
            QMessageBox.warning(self, "从本地设备库上传", "打包失败：%s" % exc)
            return
        if not payload.get("devices"):
            QMessageBox.warning(self, "从本地设备库上传", "所选零部件没有可导出的内容。")
            return
        payload, notes, err = optimize_library_payload(
            payload, self._max_attachment_mb)
        if err:
            QMessageBox.warning(self, "共享设备库", err)
            return
        if notes:
            QMessageBox.information(
                self, "共享设备库",
                "以下内容超过 %gMB，已压缩后随库上传：\n%s"
                % (self._max_attachment_mb, "\n".join(notes)))
        name = safe_filename(dlg.result_name)
        if not name.lower().endswith(".oclib"):
            name += ".oclib"
        path = os.path.join(self._temp_dir(), name)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            if os.path.getsize(path) > MAX_UPLOAD_BYTES:
                QMessageBox.warning(self, "共享设备库",
                                    "打包后 %.2fMB，超过 %dMB 上限，请减少勾选的零部件。"
                                    % (os.path.getsize(path) / 1048576.0,
                                       MAX_UPLOAD_BYTES // 1048576))
                return
        except OSError as exc:
            QMessageBox.warning(self, "从本地设备库上传", "写入临时文件失败：%s" % exc)
            return
        self._failed_uploads = []
        previews = self._generate_previews(payload.get("devices") or [],
                                          "从本地设备库上传")
        self._upload_batch([path], previews_map={path: previews},
                           library_name=dlg.result_library_name,
                           note=dlg.result_note)

    def _whole_attachment_offender(self, devices):
        """整库原样上传的附件预检：原样上传无法压缩，超限直接点名拦下。"""
        limit = int(float(self._max_attachment_mb or MAX_ATTACHMENT_MB) * 1048576)
        for dev in devices or []:
            if not isinstance(dev, dict):
                continue
            dev_name = str(dev.get("name") or "").strip() or "未命名零部件"
            for att in dev.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                fname = str(att.get("filename") or "").strip() or "附件"
                size = b64_size(att.get("data_b64"))
                if size <= limit:
                    continue
                try:
                    size = len(base64.b64decode(str(att.get("data_b64") or "")))
                except Exception:
                    pass
                if size > limit:
                    return ("零部件「%s」的%s %s，超过 %gMB 上限；"
                            "整库原样上传不能压缩，请先在本地库替换或删除该附件。"
                            % (dev_name, attachment_title(fname), mb_text(size),
                               limit / 1048576.0))
        return ""

    def _choose_upload_whole(self):
        """上传整个本地库：直接读 .ocdb 原始字节，原样上传，不重新拼装。"""
        if self.db is None or not self._ensure_client():
            return
        path = global_library_path()
        if not os.path.isfile(path):
            QMessageBox.warning(self, "上传整个本地库",
                                "没有找到本地通用设备库文件：\n%s" % path)
            return
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            QMessageBox.warning(self, "上传整个本地库", "读取文件失败：%s" % exc)
            return
        if size > MAX_UPLOAD_BYTES:
            QMessageBox.warning(
                self, "上传整个本地库",
                "本地库 %.2fMB，超过 %dMB 上限，请先精简附件。"
                % (size / 1048576.0, MAX_UPLOAD_BYTES // 1048576))
            return
        try:
            with open(path, "rb") as f:
                raw = f.read()
            payload = library_payload_from_sqlite(raw)
        except Exception as exc:
            QMessageBox.warning(self, "上传整个本地库", "解析本地库失败：%s" % exc)
            return
        devices = payload.get("devices") or []
        if not devices:
            QMessageBox.warning(self, "上传整个本地库", "本地库里没有零部件。")
            return
        offender = self._whole_attachment_offender(devices)
        if offender:
            QMessageBox.warning(self, "共享设备库", offender)
            return
        opts = _UploadOptionsDialog(self._my_library_name(), self)
        if opts.exec() != QDialog.DialogCode.Accepted:
            return
        library_name, note = opts.values()
        previews = self._generate_previews(devices, "上传整个本地库")
        self._failed_uploads = []
        self._upload_batch(
            [path], previews_map={path: previews if previews else None},
            library_name=library_name, note=note, modes={path: "whole"})
        self.status.setText("正在原样上传本地库（%d 个零部件，%.2fMB）…"
                            % (len(devices), size / 1048576.0))

    def _choose_upload(self):
        paths, _flt = QFileDialog.getOpenFileNames(
            self, i18n.tr("选择要共享的设备库"), "",
            i18n.tr("设备库文件 (*.oclib *.ocdb);;所有文件 (*)"))
        if not paths:
            return
        ok_paths, too_big = [], []
        for p in paths:
            try:
                if os.path.getsize(p) > MAX_UPLOAD_BYTES:
                    too_big.append(os.path.basename(p))
                    continue
            except OSError:
                too_big.append(os.path.basename(p))
                continue
            ok_paths.append(p)
        if too_big:
            QMessageBox.warning(self, "共享设备库",
                                "以下文件超过 120MB，已跳过：\n" + "\n".join(too_big))
        if not ok_paths:
            return
        opts = _UploadOptionsDialog(self._my_library_name(), self)
        if opts.exec() != QDialog.DialogCode.Accepted:
            return
        library_name, note = opts.values()
        previews_map = {}
        modes = {}
        send_paths = []
        for p in ok_paths:
            try:
                with open(p, "rb") as f:
                    raw = f.read()
            except OSError:
                continue
            if raw[:16] == b"SQLite format 3\x00":
                # .ocdb 整库：原样上传，字节不做任何重排
                try:
                    data = library_payload_from_sqlite(raw)
                except ValueError as exc:
                    QMessageBox.warning(self, os.path.basename(p), str(exc))
                    continue
                devices = list(data.get("devices") or [])
                if not devices:
                    continue
                offender = self._whole_attachment_offender(devices)
                if offender:
                    QMessageBox.warning(self, os.path.basename(p), offender)
                    continue
                previews = self._generate_previews(devices, "上传 .ocdb 文件")
                if previews:
                    previews_map[p] = previews
                modes[p] = "whole"
                send_paths.append(p)
                continue
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            devices = list(data.get("devices") or [])
            if not devices:
                continue
            # 上传前预检附件体积；插头图/布局图超限会先尝试压缩
            data, notes, err = optimize_library_payload(data, self._max_attachment_mb)
            if err:
                QMessageBox.warning(self, os.path.basename(p), err)
                continue
            upload_path = p
            if notes:
                QMessageBox.information(
                    self, "共享设备库",
                    "%s：以下内容超过 %gMB，已压缩后随库上传：\n%s"
                    % (os.path.basename(p), self._max_attachment_mb,
                       "\n".join(notes)))
                try:
                    opt_dir = os.path.join(self._temp_dir(), "_opt")
                    os.makedirs(opt_dir, exist_ok=True)
                    upload_path = os.path.join(opt_dir, os.path.basename(p))
                    with open(upload_path, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                except OSError as exc:
                    QMessageBox.warning(self, os.path.basename(p),
                                        "写入压缩后的临时文件失败：%s" % exc)
                    continue
            previews = self._generate_previews(devices, "上传 .oclib 文件")
            if previews:
                previews_map[upload_path] = previews
            send_paths.append(upload_path)
        if not send_paths:
            return
        self._failed_uploads = []
        self._upload_batch(send_paths, previews_map=previews_map,
                           library_name=library_name, note=note, modes=modes)

    def _retry_uploads(self):
        if not self._failed_uploads:
            return
        paths = [p for p, _msg in self._failed_uploads]
        self._failed_uploads = []
        self._upload_batch(paths, previews_map=self._upload_previews,
                           library_name=self._upload_name,
                           note=self._upload_note, modes=self._upload_modes)

    def _upload_batch(self, paths, previews_map=None, library_name="", note="",
                      modes=None):
        if not self._ensure_client():
            return
        self._upload_previews = dict(previews_map or {})
        self._upload_modes = dict(modes or {})
        self._upload_name = str(library_name or "")[:60]
        self._upload_note = str(note or "")[:200]
        total = len(paths)

        def job(progress):
            results = []
            for i, path in enumerate(paths):
                base_name = os.path.basename(path)

                def sub(pct, _i=i, _name=base_name):
                    progress(int((_i + pct / 100.0) * 100 / total),
                             "正在上传 %s（%d/%d）%d%%" % (_name, _i + 1, total, pct))

                progress(int(i * 100 / total),
                         "正在上传 %s（%d/%d）" % (base_name, i + 1, total))
                try:
                    res = self.client.upload(
                        path, lambda pct, _sub=sub: _sub(pct),
                        previews=self._upload_previews.get(path),
                        note=self._upload_note,
                        library_name=self._upload_name,
                        mode=self._upload_modes.get(path, ""))
                except ShareError as exc:
                    results.append((path, None, str(exc)))
                else:
                    results.append((path, res, ""))
            return results

        self._run(job, self._on_upload_done, "准备上传…")

    def _on_upload_done(self, results):
        results = list(results or [])
        fails = [(p, msg) for p, res, msg in results if res is None]
        self._failed_uploads = fails
        ok = [res for _p, res, _msg in results if res]
        self._thumbs.clear()
        if fails:
            detail = "\n".join("%s：%s" % (os.path.basename(p), m)
                              for p, m in fails[:6])
            QMessageBox.warning(self, "共享设备库",
                                "有 %d 个文件上传失败，可点「重试失败项」：\n%s"
                                % (len(fails), detail))
        if ok:
            added = sum(int(r.get("added") or 0) for r in ok)
            replaced = sum(int(r.get("replaced") or 0) for r in ok)
            last = ok[-1]
            lib_title = str(last.get("name") or "我的设备库")
            pending_note = ("\n审核中：通过后其他人才可见，结果会在「通知」里提醒。"
                            if str(last.get("status") or "") == "pending" else "")
            self.status.setText(
                "已并入「%s」：新增 %d 件，覆盖 %d 件（当前共 %d 件）。%s"
                % (lib_title, added, replaced, int(last.get("count") or 0),
                   pending_note.replace("\n", "")))
            QMessageBox.information(
                self, "上传完成",
                "已并入「%s」：\n新增 %d 件，覆盖 %d 件（重复项按名称＋型号＋类型覆盖）。\n"
                "当前库共 %d 件零部件。%s"
                % (lib_title, added, replaced, int(last.get("count") or 0),
                   pending_note))
        elif not fails:
            self.status.setText("上传完成。")
        self._apply_auth_state()
        self._refresh()

    # ---------------- 改名 / 删除 ----------------
    def _rename_library(self):
        lib = self._selected_library()
        if not lib or not self.user or self._busy:
            return
        if not lib.get("mine"):
            QMessageBox.information(self, "共享设备库", "只能修改自己上传的设备库名称。")
            return
        name, ok = QInputDialog.getText(
            self, i18n.tr("修改库名"), i18n.tr("新的库名（最多 60 字）："),
            QLineEdit.EchoMode.Normal, str(lib.get("name") or ""))
        if not ok:
            return
        name = str(name or "").strip()[:60]
        if not name:
            QMessageBox.warning(self, "修改库名", "库名不能为空。")
            return

        def on_done(data):
            data = data or {}
            self.status.setText("库名已改为「%s」。" % (data.get("name") or name))
            self._refresh()

        self._run(lambda progress: self.client.rename_library(name), on_done,
                  "正在修改库名…")

    def _update_library_state(self, lib):
        """详情区显示选中库的审核状态、提交人/时间与退回原因。"""
        if getattr(self, "lib_state", None) is None:
            return
        if not self.user or not lib:
            self.lib_state.setVisible(False)
            return
        status = str(lib.get("status") or "approved")
        owner = str(lib.get("owner_name") or lib.get("owner") or "-")
        submitted = human_time(lib.get("mtime"))
        if status == "pending":
            text = "待审核 · 提交人：%s · 提交时间：%s" % (owner, submitted)
            if self.admin:
                text += "（管理员可审核通过或退回）"
            tone = "warning"
        elif status == "hidden":
            text = "审核未通过 · 原因：%s" % (str(lib.get("status_reason") or "无"))
            tone = "error"
        elif status == "deleted":
            text = "已删除 · 原因：%s" % (str(lib.get("status_reason") or "无"))
            tone = "sub"
        else:
            self.lib_state.setVisible(False)
            return
        self.lib_state.setText(text)
        theme.set_text_tone(self.lib_state, tone)
        self.lib_state.setVisible(True)

    def _ask_reject_reason(self):
        """审核不通过的多行备注输入框：必填 1~200 字，空内容不能提交。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("审核不通过")
        dlg.resize(470, 300)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        tip = QLabel("请填写退回原因（必填，1~200 字）。提交后会通过站内通知发送给上传者。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        edit = QPlainTextEdit()
        edit.setPlaceholderText("例如：库内零部件与标题不符，请补充型号后再提交。")
        lay.addWidget(edit, 1)
        counter = QLabel("0 / 200")
        counter.setStyleSheet("color:palette(mid);font-size:11.5px;")
        lay.addWidget(counter)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_submit = QPushButton("提交退回")
        btn_submit.setEnabled(False)
        row.addWidget(btn_cancel)
        row.addWidget(btn_submit)
        lay.addLayout(row)

        def sync():
            raw = edit.toPlainText().strip()
            counter.setText("%d / 200" % len(raw))
            theme.set_text_tone(counter, "error" if len(raw) > 200 else "sub")
            btn_submit.setEnabled(1 <= len(raw) <= 200)

        edit.textChanged.connect(sync)
        btn_cancel.clicked.connect(dlg.reject)
        btn_submit.clicked.connect(dlg.accept)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        reason = edit.toPlainText().strip()
        return reason if 1 <= len(reason) <= 200 else None

    def _admin_review(self, action):
        lib = self._selected_library()
        if not self.admin or not lib or not self.user or self._busy:
            return
        if str(lib.get("status") or "") != "pending":
            QMessageBox.information(self, "审核", "只有待审核的设备库可以审核。")
            return
        title = str(lib.get("name") or "设备库")
        reason = ""
        if action == "hide":
            reason = self._ask_reject_reason()
            if reason is None:
                return
        else:
            text, ok = QInputDialog.getMultiLineText(
                self, "审核通过", "可选备注（会随通知发送给上传者，最多 200 字）：", "")
            if not ok:
                return
            reason = str(text or "").strip()
            if len(reason) > 200:
                QMessageBox.warning(self, "审核通过", "备注最多 200 字，请精简后再提交。")
                return
        lid = str(lib.get("id") or "")

        def on_done(data):
            self.status.setText(("已通过「%s」，已通知上传者。" if action == "approve"
                                 else "已退回「%s」，已通知上传者。") % title)
            self._refresh()
            self._load_notifications()

        self._run(lambda progress: self.client.admin_library(lid, action, reason),
                  on_done, "正在提交审核结果…")

    def _delete_library(self):
        lib = self._selected_library()
        if not lib or not self.user or self._busy:
            return
        if not (lib.get("mine") or self.admin):
            QMessageBox.information(self, "共享设备库",
                                    "只有上传者本人或管理员可以删除设备库。")
            return
        owner = str(lib.get("owner_name") or lib.get("owner") or "-")
        title = str(lib.get("name") or "设备库")
        answer = QMessageBox.question(
            self, "删除设备库",
            "确定要删除设备库「%s」吗？\n\n上传者：%s\n零部件：%d 件\n\n"
            "删除后无法恢复；如需保留请先下载整库。"
            % (title, owner, int(lib.get("count") or 0)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        lid = lib.get("id")

        def on_done(data):
            self._thumbs.clear()
            self.status.setText("已删除设备库「%s」。" % title)
            self._refresh()

        self._run(lambda progress: self.client.delete_library(lid), on_done,
                  "正在删除设备库…")

    def _download_library(self):
        lib = self._selected_library()
        if not lib:
            return
        ext = str(lib.get("file_ext") or ".oclib").lower()
        if ext not in (".oclib", ".ocdb"):
            ext = ".oclib"
        name = safe_filename(lib.get("name") or "设备库")
        if not name.lower().endswith(ext):
            name += ext
        dest = os.path.join(self._temp_dir(), name)
        lid = lib.get("id")

        def job(progress):
            return self.client.download_library(
                lid, dest, lambda pct: progress(pct, "正在下载 %s…" % name))

        self._run(job, lambda path: self._after_download(path), "准备下载…")

    def _download_selected_parts(self):
        parts = self._selected_parts()
        if not parts:
            return
        if len(parts) == 1:
            self._download_parts(parts)
        else:
            self._download_parts(parts, merge=True)

    def _current_category_label(self):
        item = self.cat_list.currentItem()
        if item is None:
            return "全部类型"
        text = item.text(0)
        return text.rsplit(" (", 1)[0] if text.endswith(")") else text

    def _download_category(self):
        item = self.cat_list.currentItem()
        if item is None or str(item.data(0, Qt.ItemDataRole.UserRole) or "") \
                == ALL_CATEGORIES_KEY:
            QMessageBox.information(self, "共享设备库",
                                    "请先在左侧「按设备类型浏览」里选择一个设备类型，"
                                    "再下载该类型全部。")
            return
        parts = self._parts
        if not parts:
            return
        label = self._current_category_label()
        if len(parts) > 1:
            answer = QMessageBox.question(
                self, "下载此类型全部",
                "将下载并合并「%s」的 %d 个零部件，然后一次性导入。是否继续？"
                % (label, len(parts)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._download_parts(parts, merge=True)

    def _download_parts(self, parts, merge=False):
        lib = self._selected_library()
        if not lib:
            return
        lid = lib.get("id")
        total = len(parts)

        if not merge:
            part = parts[0]
            name = safe_filename("%s_%s" % (lib.get("name") or "设备库",
                                           part.get("name") or "零部件"))
            if not name.lower().endswith(".oclib"):
                name += ".oclib"
            dest = os.path.join(self._temp_dir(), name)
            idx = int(part.get("index", 0))

            def job(progress):
                return self.client.download_part(
                    lid, idx, dest,
                    lambda pct: progress(pct, "正在下载 %s（%s）…"
                                         % (part.get("name") or "", part.get("model") or "-")))

            self._run(job, lambda path: self._after_download(path), "准备下载…")
            return

        base = safe_filename((lib.get("name") or "设备库")
                             + "_" + self._current_category_label())
        dest = os.path.join(self._temp_dir(), base + "_合并.oclib")
        tmp_dir = os.path.join(self._temp_dir(), "_parts_%d" % int(time.time()))

        def job(progress):
            os.makedirs(tmp_dir, exist_ok=True)
            paths = []
            for i, part in enumerate(parts):
                idx = int(part.get("index", i))
                sub = os.path.join(tmp_dir, "p_%03d.oclib" % i)

                def sub_progress(pct, _i=i, _part=part):
                    progress(int((_i + pct / 100.0) * 100 / total),
                             "正在下载 %s（%s）（%d/%d）%d%%"
                             % (_part.get("name") or "", _part.get("model") or "-",
                                _i + 1, total, pct))

                self.client.download_part(lid, idx, sub, sub_progress)
                paths.append(sub)
            return merge_oclib_files(paths, dest)

        self._run(job, lambda path: self._after_download(path), "准备下载…")

    def _temp_dir(self):
        path = os.path.join(tempfile.gettempdir(), "ocl_shared")
        os.makedirs(path, exist_ok=True)
        return path

    def _after_download(self, path):
        if self.db is None:
            QMessageBox.information(self, "下载完成", "已保存到：\n%s" % path)
            return
        box = QMessageBox(self)
        box.setWindowTitle("导入设备库")
        box.setText("已下载到：\n%s\n\n是否导入当前工程设备库？同名设备如何处理？" % path)
        btn_over = box.addButton("覆盖同名", QMessageBox.ButtonRole.AcceptRole)
        btn_skip = box.addButton("跳过同名", QMessageBox.ButtonRole.ActionRole)
        btn_rename = box.addButton("自动改名", QMessageBox.ButtonRole.ActionRole)
        box.addButton("仅保存文件", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_over:
            conflict = "overwrite"
        elif clicked is btn_skip:
            conflict = "skip"
        elif clicked is btn_rename:
            conflict = "rename"
        else:
            QMessageBox.information(self, "下载完成", "文件已保存到：\n%s" % path)
            return
        try:
            stats = self.db.import_library(path, conflict=conflict)
        except Exception as exc:
            QMessageBox.warning(self, "导入设备库", "导入失败：%s" % exc)
            return
        QMessageBox.information(
            self, "导入设备库",
            "导入完成：新增 %d，覆盖 %d，跳过 %d，失败 %d。"
            % (stats.get("added", 0), stats.get("replaced", 0),
               stats.get("skipped", 0), stats.get("failed", 0)))
        self.library_changed.emit()

    # ---------------- 关闭 ----------------
    def closeEvent(self, event):
        for w in list(self._workers):
            w.wait(1500)
        super().closeEvent(event)
