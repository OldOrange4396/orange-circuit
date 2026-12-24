"""本地图库：以真实文件夹为准的图形素材库。

硬要求（用户指定）：
- 图库就是软件根目录下的 `图库/` 文件夹（打包后为 exe 同级目录），
  按类型分为 `DXF/`、`图片/`、`STP/`、`其他/` 四个子目录；
- 用户可以直接在资源管理器里把文件拖进这些子目录，软件启动 / 点「刷新图库」
  时扫描同步；文件被删掉后列表条目自然消失；
- 软件内导入的图也会原样复制进这个文件夹，图和文件夹是同一份数据；
- 同名不同内容自动加序号，相同内容（SHA-256）不重复保存。

`图库/图库信息.json` 只保存「来源、导入时间、内容哈希」等少量说明，
图片本体永远在 `图库/<类型>/` 里，不放进数据库或隐藏目录。
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import zipfile

from .gallery_package import IMPORT_FOLDER, is_package_path

from PySide6.QtCore import QBuffer, QByteArray, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QImage, QImageReader, QPainter, QPen,
                           QPixmap)

GALLERY_DIR_NAME = "图库"
META_NAME = "图库信息.json"
MANUAL_FOLDER = "手动绘制"
SCREENSHOT_FOLDER = "截取的图片"


def is_protected_folder(category):
    return str(category).split("/")[-1].casefold() in {
        MANUAL_FOLDER.casefold(), IMPORT_FOLDER.casefold(), SCREENSHOT_FOLDER.casefold()}


MANIFEST_NAME = "manifest.json"
ZIP_FORMAT = "orange-circuit-gallery"
ZIP_VERSION = 1

# 类型键 → 子目录名（磁盘上的中文目录名就是用户看到的分类）
TYPE_DIRS = {"image": "图片", "dxf": "DXF", "stp": "STP", "other": "其他"}
TYPE_LABELS = {"image": "图片", "dxf": "DXF", "stp": "STP", "other": "其他"}
TYPE_ORDER = ("image", "dxf", "stp", "other")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".svg",
              ".tif", ".tiff", ".ico"}
DXF_EXTS = {".dxf"}
STP_EXTS = {".stp", ".step", ".stl"}
GALLERY_FILE_EXTS = IMAGE_EXTS | DXF_EXTS | {".stp", ".step"}


def is_gallery_file(name):
    return os.path.splitext(str(name or ""))[1].lower() in GALLERY_FILE_EXTS


def type_of_name(name):
    """按扩展名判断类型；未知类型归入「其他」。"""
    ext = os.path.splitext(str(name or ""))[1].lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in DXF_EXTS:
        return "dxf"
    if ext in STP_EXTS:
        return "stp"
    return "other"


def type_label(key):
    return TYPE_LABELS.get(key, "其他")


def app_root():
    """程序根目录：源码运行 = 项目根目录；打包运行 = exe 同级目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_gallery_root():
    """默认图库目录：源码运行 = 项目根目录；打包运行 = exe 同级的 `图库`。"""
    return os.path.join(app_root(), GALLERY_DIR_NAME)


def _settings():
    from PySide6.QtCore import QSettings
    return QSettings("OrangeCircuit", "OrangeCircuit")


def configured_gallery_dir():
    """设置页保存的图库目录；未设置时返回空字符串。"""
    try:
        return str(_settings().value("gallery/dir", "", type=str) or "").strip()
    except Exception:
        return ""


def set_gallery_dir(path):
    """保存图库目录设置；传空字符串表示恢复默认（安装目录下的 `图库`）。"""
    try:
        s = _settings()
        text = str(path or "").strip()
        if text:
            s.setValue("gallery/dir", os.path.abspath(os.path.expanduser(text)))
        else:
            s.remove("gallery/dir")
        s.sync()
        return True
    except Exception:
        return False


def _ensure_dirs(root):
    os.makedirs(root, exist_ok=True)
    for name in TYPE_DIRS.values():
        os.makedirs(os.path.join(root, name), exist_ok=True)


def _publish_bundled_empty_dirs(root):
    """打包运行时：安装包内附带的空图库目录结构首次启动搬到目标目录。"""
    bundled = os.path.join(getattr(sys, "_MEIPASS", ""), GALLERY_DIR_NAME)
    if not (getattr(sys, "frozen", False) and os.path.isdir(bundled)):
        return
    for name in TYPE_DIRS.values():
        target = os.path.join(root, name)
        if os.path.isdir(target) and not os.listdir(target):
            source = os.path.join(bundled, name)
            if os.path.isdir(source):
                for fn in os.listdir(source):
                    if fn.startswith("."):
                        continue
                    try:
                        shutil.copyfile(os.path.join(source, fn),
                                        os.path.join(target, fn))
                    except OSError:
                        pass


def gallery_root():
    """当前生效的图库文件夹路径。

    优先级：测试环境变量 > 设置页「图库目录」> 安装目录/项目根目录下的 `图库` >
    用户目录兜底。设置页路径无法创建时自动退回默认目录，保证首次安装无需配置。
    """
    override = os.environ.get("LAOJU_GALLERY_DIR")
    if override:
        root = os.path.abspath(override)
        _ensure_dirs(root)
        return root
    candidates = []
    configured = configured_gallery_dir()
    if configured:
        candidates.append(os.path.abspath(os.path.expanduser(configured)))
    candidates.append(default_gallery_root())
    for root in candidates:
        try:
            _ensure_dirs(root)
            _publish_bundled_empty_dirs(root)
            return root
        except OSError:
            continue
    fallback = os.path.join(os.path.expanduser("~"), ".orangecircuit",
                            GALLERY_DIR_NAME)
    _ensure_dirs(fallback)
    return fallback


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
        ts = float(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def safe_name(name):
    text = str(name or "").replace("\\", "/").split("/")[-1]
    for ch in '<>:"/\\|?*\r\n\t':
        text = text.replace(ch, "_")
    text = text.strip().strip(".")
    return text[:120] or "未命名"


def _sha256(data):
    return hashlib.sha256(bytes(data or b"")).hexdigest()


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


# ---------------- 缩略图 ----------------
def _cache_dir():
    base = os.path.join(tempfile.gettempdir(), "orangecircuit_gallery_thumbs")
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        return ""
    return base


def _cache_path(item, w, h, *, dark=False):
    base = _cache_dir()
    if not base:
        return ""
    key = hashlib.sha1(
        ("%s|%s|%s|%dx%d" % (item.get("path"), item.get("size"),
                             item.get("mtime"), w, h)).encode("utf-8", "replace")
    ).hexdigest()
    if type_of_name(item.get("path") or "") == "dxf":
        # 文字度量变更后使旧缩略图失效。
        key += "-dxf-v6-" + ("dark" if dark else "light")
    return os.path.join(base, key + ".png")


def _image_thumb(path, w, h):
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    img = reader.read()
    if img.isNull() and os.path.splitext(path)[1].lower() == ".svg":
        try:
            from PySide6.QtSvg import QSvgRenderer
            renderer = QSvgRenderer(path)
            if renderer.isValid():
                img = QImage(w * 2, h * 2, QImage.Format.Format_ARGB32)
                img.fill(Qt.GlobalColor.transparent)
                p = QPainter(img)
                renderer.render(p)
                p.end()
        except Exception:
            img = QImage()
    if img.isNull():
        return None
    return img.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)


def record_dxf(path, *, text_policy):
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext, recorder
    from ezdxf.addons.drawing.config import Configuration
    from ezdxf.fonts import fonts
    from ezdxf.tools.text_layout import LayoutError

    class TextContext(RenderContext):
        def resolve_font(self, entity):
            # CAD 文件常引用本机未安装的 SHX 字体；中文用系统中文字体，
            # 避免默认西文字体把汉字绘制成空白或方框。
            raw = str(getattr(entity.dxf, "text", ""))
            if entity.dxftype() == "MTEXT":
                raw = entity.plain_text()
            if any("\u3400" <= c <= "\u9fff" for c in raw):
                for name in ("msyh.ttc", "simsun.ttc", "NotoSansCJK-Regular.ttc"):
                    face = fonts.find_font_face(name)
                    if face.filename:
                        return face
            return super().resolve_font(entity)

    class DrawingFrontend(Frontend):
        def draw_complex_mtext(self, mtext, properties):
            try:
                super().draw_complex_mtext(mtext, properties)
            except LayoutError:
                # CAD 原字体换成系统字体后，原文字框可能比单个字还窄。
                # 仅在排版失败时以自动宽度重试，保留插入点、对齐和行内格式。
                retry = mtext.copy()
                retry.dxf.width = 0
                try:
                    super().draw_complex_mtext(retry, properties)
                except LayoutError:
                    retry.text = retry.plain_text()
                    self.draw_simple_mtext(retry, properties)

    doc = ezdxf.readfile(path)
    backend = recorder.Recorder()
    DrawingFrontend(TextContext(doc), backend, Configuration(
        text_policy=text_policy)).draw_layout(doc.modelspace(), finalize=True)
    return backend.player()


def dxf_geometry(path, *, fill=False):
    """提取描边线段与填充区域，每个填充区域保留自己的外轮廓和孔。"""
    from ezdxf.addons.drawing import recorder
    from ezdxf.addons.drawing.config import TextPolicy

    policy = TextPolicy.FILLING if fill else TextPolicy.OUTLINE
    player = record_dxf(path, text_policy=policy)
    segments, fills = [], []

    def add(a, b):
        if not a.isclose(b):
            segments.append((float(a.x), float(a.y), float(b.x), float(b.y)))

    def contours(paths):
        for source in paths:
            for sub in source.sub_paths():
                yield list(sub.flattening(0.02))

    def add_fill(rings):
        polygons = [[(float(p.x), float(p.y)) for p in ring]
                    for ring in rings if len(ring) >= 3]
        if polygons:
            fills.append(polygons)

    for record, _properties in player.recordings():
        if isinstance(record, recorder.PointsRecord):
            pts = list(record.points.vertices())
            if fill and len(pts) > 2:
                add_fill([pts])
            else:
                for a, b in zip(pts, pts[1:]):
                    add(a, b)
                if len(pts) > 2:
                    add(pts[-1], pts[0])
        elif isinstance(record, recorder.SolidLinesRecord):
            pts = list(record.lines.vertices())
            for a, b in zip(pts[::2], pts[1::2]):
                add(a, b)
        elif isinstance(record, recorder.FilledPathsRecord) and fill:
            add_fill(contours(record.paths))
        elif isinstance(record, (recorder.PathRecord, recorder.FilledPathsRecord)):
            paths = [record.path] if isinstance(record, recorder.PathRecord) else record.paths
            for ring in contours(paths):
                for a, b in zip(ring, ring[1:]):
                    add(a, b)
    return segments, fills


def dxf_segments(path, *, strict=False):
    """将 DXF 可见图元转为轮廓线，保留块变换、曲线和文字轮廓。"""
    try:
        segments, _ = dxf_geometry(path)
        return segments
    except Exception:
        if strict:
            raise
        return []


def _dxf_thumb(path, w, h, *, dark=False):
    from .dxf_symbol import paint_dxf, read_dxf
    try:
        data = read_dxf(path)
    except Exception:
        return None
    scale = min((w-24)/data["source_w"], (h-24)/data["source_h"])
    draw_w, draw_h = data["source_w"]*scale, data["source_h"]*scale
    data.update(x=(w-draw_w)/2, y=(h-draw_h)/2, w=draw_w, h=draw_h, line_width=1.0)
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    paint_dxf(painter, data, QColor("#ffffff" if dark else "#263238"))
    painter.end()
    return img


def _stp_thumb(path, w, h):
    try:
        from .step_io import parse_step, project_faces
    except Exception:
        return None
    try:
        faces = parse_step(path)
        if not faces:
            return None
        proj = project_faces(faces, hidden=False)
    except Exception:
        return None
    polys = proj.get("polys") or []
    if not polys:
        return None
    if len(polys) > 2000:
        polys = polys[:2000]
    minu, minv, maxu, maxv = proj["bbox"][:4]
    scale = min((w - 20) / max(maxu - minu, 1e-9),
                (h - 20) / max(maxv - minv, 1e-9))
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor("#37474f"), 0.8))
    ox = (w - (maxu - minu) * scale) / 2.0
    oy = (h - (maxv - minv) * scale) / 2.0
    for poly in polys:
        pts = [(ox + (u - minu) * scale, h - (oy + (vv - minv) * scale))
               for u, vv, _z in poly]
        if len(pts) < 2:
            continue
        for i in range(len(pts) - 1):
            p.drawLine(int(pts[i][0]), int(pts[i][1]),
                       int(pts[i + 1][0]), int(pts[i + 1][1]))
        p.drawLine(int(pts[-1][0]), int(pts[-1][1]),
                   int(pts[0][0]), int(pts[0][1]))
    p.end()
    return img


def _generic_thumb(name, w, h):
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor("#cfd8dc"), 1.2))
    p.setBrush(QColor("#f5f7f9"))
    p.drawRoundedRect(QRectF(6, 6, w - 12, h - 12), 8, 8)
    ext = os.path.splitext(str(name or ""))[1].lstrip(".").upper() or "FILE"
    f = QFont()
    f.setPixelSize(max(12, int(h * 0.22)))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("#607d8b"))
    p.drawText(QRectF(6, 6, w - 12, h - 12), int(Qt.AlignmentFlag.AlignCenter), ext[:6])
    p.end()
    return img


def _encode_png(img):
    if img is None or img.isNull():
        return None
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    ok = img.save(buf, "PNG")
    buf.close()
    return bytes(ba.data()) if ok else None


def thumbnail_bytes(item, w=160, h=100, *, dark=False):
    """生成 / 读取缓存缩略图 PNG 字节；失败返回 None。"""
    path = item.get("path") or ""
    if not path or not os.path.isfile(path):
        return None
    cached = _cache_path(item, w, h, dark=dark)
    if cached and os.path.isfile(cached):
        try:
            return _read_bytes(cached)
        except OSError:
            pass
    key = item.get("type") or type_of_name(path)
    img = None
    if key == "image":
        img = _image_thumb(path, w, h)
    elif key == "dxf":
        img = _dxf_thumb(path, w, h, dark=dark)
    elif key == "stp":
        img = _stp_thumb(path, w, h)
    if img is None:
        img = _generic_thumb(os.path.basename(path), w, h)
    data = _encode_png(img)
    if data and cached:
        try:
            with open(cached, "wb") as f:
                f.write(data)
        except OSError:
            pass
    return data


# ---------------- 图库本体 ----------------
class GalleryLibrary:
    """以文件夹为准的本地图库；所有列表都来自实时扫描。"""

    def __init__(self, root=None):
        self.root = os.path.abspath(root or gallery_root())
        self._lock = threading.RLock()
        self._hash_cache = {}
        self._meta = {}
        self.ensure_layout()
        self._meta = self._load_meta()
        self.scan()

    # ----- 目录与元信息 -----
    def ensure_layout(self):
        os.makedirs(self.root, exist_ok=True)
        for name in TYPE_DIRS.values():
            os.makedirs(os.path.join(self.root, name, IMPORT_FOLDER), exist_ok=True)
        os.makedirs(self._category_path("dxf", MANUAL_FOLDER), exist_ok=True)
        os.makedirs(self._category_path("image", SCREENSHOT_FOLDER), exist_ok=True)

    def _meta_path(self):
        return os.path.join(self.root, META_NAME)

    def _load_meta(self):
        try:
            with open(self._meta_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("items")
            return dict(items) if isinstance(items, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_meta(self):
        try:
            tmp = self._meta_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "items": self._meta}, f,
                          ensure_ascii=False, indent=1)
            os.replace(tmp, self._meta_path())
        except OSError:
            pass

    def _hash_path(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return ""
        key = (path, st.st_size, st.st_mtime_ns)
        if key in self._hash_cache:
            return self._hash_cache[key]
        try:
            digest = hashlib.sha256()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            value = digest.hexdigest()
        except OSError:
            value = ""
        self._hash_cache[key] = value
        return value

    def _item_from_path(self, path):
        rel = os.path.relpath(path, self.root).replace("\\", "/")
        parts = rel.split("/")
        folder = parts[0] if len(parts) > 1 else ""
        key = type_of_name(path)
        if key == "other":
            # 扩展名不认识时按用户放入的子目录归类
            for k, name in TYPE_DIRS.items():
                if folder == name:
                    key = k
                    break
        try:
            st = os.stat(path)
            size = int(st.st_size)
            mtime = float(st.st_mtime)
        except OSError:
            size, mtime = 0, 0.0
        meta = self._meta.get(rel) or {}
        if meta and (int(meta.get("size") or -1) != size
                     or float(meta.get("mtime") or 0) != mtime):
            # 文件被替换：旧哈希失效，来源保留
            meta = {"source": meta.get("source") or "", "created": meta.get("created")}
            self._meta[rel] = meta
        sha = meta.get("sha256") or ""
        return {
            "id": rel.replace("\\", "/"),
            "rel": rel.replace("\\", "/"),
            "path": path,
            "name": os.path.basename(path),
            "type": key,
            "size": size,
            "mtime": mtime,
            "created": float(meta.get("created") or mtime),
            "source": str(meta.get("source") or "手动放入"),
            "sha256": sha,
        }

    def scan(self):
        """重新扫描图库文件夹（含用户直接放在根目录或任意子目录里的文件）。

        只列出支持的扩展名，文件被删除后条目自然消失。
        """
        with self._lock:
            self.ensure_layout()
            items = []
            alive = set()
            for base, dirs, files in os.walk(self.root):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for fn in sorted(files):
                    if fn.startswith(".") or fn.lower().endswith((".tmp", ".part")):
                        continue
                    if os.path.abspath(base) == os.path.abspath(self.root) \
                            and fn == META_NAME:
                        continue
                    path = os.path.join(base, fn)
                    if not os.path.isfile(path):
                        continue
                    rel = os.path.relpath(path, self.root).replace("\\", "/")
                    alive.add(rel)
                    if is_gallery_file(fn):
                        items.append(self._item_from_path(path))
            # 清理已被用户删掉的元信息
            stale = [k for k in self._meta if k not in alive]
            if stale:
                for k in stale:
                    self._meta.pop(k, None)
                self._save_meta()
            items.sort(key=lambda it: (-(it.get("created") or 0), it.get("name", "")))
            return items

    def list_items(self, type_key="", search=""):
        return self.filter_items(self.scan(), type_key, search)

    @staticmethod
    def filter_items(items, type_key="", search=""):
        items = list(items)
        if type_key:
            key, _, folder = type_key.partition("/")
            items = [it for it in items if it.get("type") == key
                     and (not folder or it["rel"].startswith(TYPE_DIRS[key] + "/" + folder + "/"))]
        q = str(search or "").strip().lower()
        if q:
            items = [it for it in items
                     if q in it["name"].lower() or q in it["source"].lower()]
        return items

    def counts(self):
        out = {k: 0 for k in TYPE_ORDER}
        for it in self.scan():
            out[it["type"]] = out.get(it["type"], 0) + 1
        return out

    def get(self, item_id):
        rel = str(item_id or "").replace("\\", "/")
        path = os.path.join(self.root, *rel.split("/"))
        if not os.path.isfile(path):
            return None
        return self._item_from_path(path)

    def total_size(self):
        return sum(it["size"] for it in self.scan())

    # ----- 新增 -----
    def _find_duplicate(self, sha, size, folder_prefix=None, *, kind, step_source=None):
        if not sha:
            return None
        items = [it for it in self.scan() if it["type"] == kind
                 and (not folder_prefix or it["rel"].startswith(folder_prefix))]
        fingerprints = {(sha, size)}
        if kind == "stp":
            source_sha = step_source[0] if step_source else sha
            for it in items:
                if source_sha in (self._meta.get(it["rel"], {}).get("step_sources") or ()):
                    return it
            if step_source:
                fingerprints.add(step_source)
        match_sizes = {length for _, length in fingerprints}
        for it in items:
            if it["size"] in match_sizes:
                value = it["sha256"] or self._hash_path(it["path"])
                if (value, it["size"]) in fingerprints:
                    it["sha256"] = value
                    return it
        return None

    def _unique_dest(self, folder, filename):
        stem, ext = os.path.splitext(filename)
        candidate = filename
        i = 2
        while os.path.exists(os.path.join(folder, candidate)):
            candidate = "%s (%d)%s" % (stem, i, ext)
            i += 1
        return candidate

    def add_bytes(self, name, data, source="", created=None, category=(), *,
                  software_import=True, step_source=None):
        """写入一张图；返回 (item, duplicate)。相同内容不会重复保存。"""
        raw = bytes(data or b"")
        filename = safe_name(name)
        if not is_gallery_file(filename):
            raise OSError("图库只支持 DXF、STP 和图片文件。")
        key = type_of_name(filename)
        sha = _sha256(raw)
        with self._lock:
            parts = ()
            if all(part not in ("", ".", "..") and safe_name(part) == part for part in category):
                parts = tuple(category)
                if parts and parts[0].casefold() == IMPORT_FOLDER.casefold():
                    parts = parts[1:]
            destination = "/".join((IMPORT_FOLDER, *parts) if software_import else parts)
            folder = self._category_path(key, destination)
            prefix = TYPE_DIRS[key] + "/" + destination + "/"
            dup = self._find_duplicate(sha, len(raw), None if software_import else prefix,
                                       kind=key, step_source=step_source)
            if dup is not None:
                meta = self._meta.get(dup["rel"], {})
                updated = dict(meta, created=dup["created"], size=dup["size"], mtime=dup["mtime"])
                if not dup.get("source") or dup.get("source") == "手动放入":
                    dup["source"] = str(source or dup.get("source") or "手动放入")
                updated["source"] = dup["source"]
                if dup["sha256"]:
                    updated["sha256"] = dup["sha256"]
                if key == "stp" and step_source:
                    sources = set(meta.get("step_sources") or ())
                    sources.add(step_source[0])
                    updated["step_sources"] = sorted(sources)
                if updated != meta:
                    self._meta[dup["rel"]] = updated
                    self._save_meta()
                return dup, True
            os.makedirs(folder, exist_ok=True)
            filename = self._unique_dest(folder, filename)
            path = os.path.join(folder, filename)
            with open(path, "wb") as f:
                f.write(raw)
            rel = os.path.relpath(path, self.root).replace("\\", "/")
            now = float(created or time.time())
            try:
                os.utime(path, (now, now))
            except OSError:
                pass
            st = os.stat(path)
            self._meta[rel] = {
                "source": str(source or "手动导入"), "created": now,
                "sha256": sha, "size": int(st.st_size),
                "mtime": float(st.st_mtime)}
            if key == "stp" and step_source:
                self._meta[rel]["step_sources"] = [step_source[0]]
            self._save_meta()
            return self._item_from_path(path), False

    def add_screenshot(self, name, data):
        return self.add_bytes(name, data, source="图片素材库 · 截图",
                              category=(SCREENSHOT_FOLDER,), software_import=False)

    def existing_file(self, path):
        root = os.path.normcase(os.path.realpath(self.root))
        resolved = os.path.realpath(path)
        if os.path.normcase(resolved).startswith(root + os.sep) and os.path.isfile(resolved):
            with self._lock:
                return self._item_from_path(resolved)

    def save_manual(self, name, data):
        with self._lock:
            folder = self._category_path("dxf", MANUAL_FOLDER)
            os.makedirs(folder, exist_ok=True)
            stem = safe_name(name)[:110]
            path = os.path.join(folder, self._unique_dest(folder, stem.removesuffix(".dxf") + ".dxf"))
            with open(path, "xb") as stream:
                stream.write(data)
            return path

    def add_file(self, path, source="", move=False, category=()):
        """把外部文件复制（move=True 时移动）进图库；返回 (item, duplicate)。"""
        path = os.path.abspath(str(path or ""))
        if not os.path.isfile(path):
            raise OSError("文件不存在：%s" % path)
        existing = self.existing_file(path)
        if existing:
            return existing, True
        item, duplicate = self.add_bytes(os.path.basename(path),
                                         _read_bytes(path), source=source, category=category)
        if move and not duplicate and item["size"] == os.path.getsize(path):
            try:
                os.remove(path)
            except OSError:
                pass
        return item, duplicate

    def category_folders(self, key):
        """列出文件类型下的子文件夹，包括空文件夹。"""
        root = os.path.join(self.root, TYPE_DIRS[key])
        resolved_root = os.path.normcase(os.path.realpath(root))
        folders = []
        for base, dirs, _ in os.walk(root):
            dirs[:] = [name for name in dirs if not name.startswith(".")
                       and os.path.realpath(os.path.join(base, name)) == os.path.join(
                           os.path.realpath(base), name)]
            for name in dirs:
                folder = os.path.join(base, name)
                if os.path.normcase(os.path.realpath(folder)).startswith(resolved_root + os.sep):
                    folders.append(os.path.relpath(folder, root).replace(os.sep, "/"))
        return sorted(folders, key=str.casefold)

    def _category_path(self, key, category):
        parts = category.split("/") if category else []
        if any(part.startswith(".") or safe_name(part) != part for part in parts):
            raise ValueError("文件夹名称无效。")
        root = os.path.abspath(self.root)
        folder = os.path.join(root, TYPE_DIRS[key], *parts)
        resolved_root = os.path.normcase(os.path.realpath(root))
        if not os.path.normcase(os.path.realpath(folder)).startswith(resolved_root + os.sep):
            raise ValueError("请选择图库内的文件夹。")
        return folder

    def create_category(self, key, category):
        with self._lock:
            os.mkdir(self._category_path(key, category))

    def _rename_path(self, source, target):
        root = os.path.normcase(os.path.realpath(self.root)) + os.sep
        if any(not os.path.normcase(os.path.realpath(path)).startswith(root)
               for path in (source, target)):
            raise ValueError("请选择图库内的文件。")
        if source == target:
            return
        if os.path.exists(target) and not os.path.samefile(source, target):
            raise FileExistsError("已存在同名文件或文件夹。")
        old = os.path.relpath(source, self.root).replace(os.sep, "/")
        new = os.path.relpath(target, self.root).replace(os.sep, "/")
        os.rename(source, target)
        for path in list(self._meta):
            if path == old or path.startswith(old + "/"):
                self._meta[new + path[len(old):]] = self._meta.pop(path)
        self._hash_cache.clear()
        self._save_meta()

    def rename_file(self, item_id, name):
        """重命名文件，保留原扩展名和元信息。"""
        name = str(name or "").strip()
        if not name or safe_name(name) != name:
            raise ValueError("请输入有效的文件名称。")
        with self._lock:
            item = self.get(item_id)
            if item is None:
                raise FileNotFoundError("图库文件已不存在。")
            extension = os.path.splitext(item["name"])[1]
            target = os.path.join(os.path.dirname(item["path"]), name + extension)
            self._rename_path(item["path"], target)
            return self._item_from_path(target)

    def rename_category(self, key, category, name):
        """重命名分类文件夹并更新其所有子文件的元信息。"""
        if not category or is_protected_folder(category):
            raise ValueError("软件导入、截取的图片和类型根文件夹不能重命名。")
        name = str(name or "").strip()
        if not name or name.startswith(".") or safe_name(name) != name:
            raise ValueError("请输入有效的文件夹名称。")
        with self._lock:
            source = self._category_path(key, category)
            parent = category.rpartition("/")[0]
            renamed = "/".join(filter(None, (parent, name)))
            target = self._category_path(key, renamed)
            self._rename_path(source, target)
            return renamed

    def move_to_category(self, item_id, category):
        """移动文件并迁移元信息，同名文件自动编号。"""
        with self._lock:
            item = self.get(item_id)
            if item is None:
                raise FileNotFoundError("图库文件已不存在。")
            folder = self._category_path(item["type"], category)
            if not os.path.isdir(folder):
                raise FileNotFoundError("目标文件夹已不存在。")
            if os.path.normcase(os.path.realpath(os.path.dirname(item["path"]))) == os.path.normcase(os.path.realpath(folder)):
                return item
            target = os.path.join(folder, self._unique_dest(folder, item["name"]))
            os.rename(item["path"], target)
            relative = os.path.relpath(target, self.root).replace(os.sep, "/")
            metadata = self._meta.pop(item["rel"], None)
            if metadata is not None:
                self._meta[relative] = metadata
                self._save_meta()
            return self._item_from_path(target)

    def remove(self, item_or_id):
        item = (item_or_id if isinstance(item_or_id, dict)
                else self.get(item_or_id))
        if not item:
            return False
        try:
            os.remove(item["path"])
        except OSError:
            return False
        self._meta.pop(item.get("rel") or "", None)
        self._save_meta()
        return True

    # ----- 打包分享 -----
    def package_items(self):
        """整库导出、上传和封面都不使用软件自动收集的文件。"""
        return [item for item in self.scan() if is_package_path(item["rel"])]

    def export_zip(self, zip_path, item_ids=None, with_thumbs=False, *, report=None):
        """导出图库 ZIP；with_thumbs=True 时附带 `_thumbs/` 预览图（分享用）。"""
        items = self.package_items()
        if item_ids:
            wanted = {str(x).replace("\\", "/") for x in item_ids}
            items = [it for it in items if it["rel"] in wanted]
        manifest = {
            "format": ZIP_FORMAT,
            "version": ZIP_VERSION,
            "app": "OrangeCircuit",
            "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "items": [],
        }
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for index, it in enumerate(items):
                if report:
                    report(5 + 90 * index // len(items), f"正在打包图库 {index + 1}/{len(items)}…")
                try:
                    raw = _read_bytes(it["path"])
                except OSError:
                    continue
                arc = it["rel"].replace("\\", "/")
                zf.writestr(arc, raw)
                sha = it.get("sha256") or _sha256(raw)
                manifest["items"].append({
                    "file": arc,
                    "name": it["name"],
                    "type": it["type"],
                    "size": it["size"],
                    "sha256": sha,
                    "source": it.get("source") or "",
                    "created": it.get("created") or it.get("mtime") or time.time(),
                })
                if with_thumbs:
                    try:
                        png = thumbnail_bytes(it, 320, 200)
                    except Exception:
                        png = None
                    if png:
                        zf.writestr("_thumbs/%s.png" % sha, png)
            zf.writestr(MANIFEST_NAME,
                        json.dumps(manifest, ensure_ascii=False, indent=2))
        return len(manifest["items"])

    def import_zip(self, zip_path, source="图库包导入", progress=None):
        """导入图库 ZIP；progress(percent, text) 用于提示当前写到第几张。"""
        stats = {"added": 0, "duplicated": 0, "failed": 0, "names": []}
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            entries = []
            if MANIFEST_NAME in names:
                try:
                    manifest = json.loads(
                        zf.read(MANIFEST_NAME).decode("utf-8", "replace"))
                    entries = manifest.get("items") or []
                except Exception:
                    entries = []
            if not entries:
                entries = [{"file": n, "name": os.path.basename(n)}
                           for n in zf.namelist()
                           if n != MANIFEST_NAME and not n.endswith("/")
                           and not n.startswith("_thumbs/")]
            total = max(1, len(entries))
            for idx, ent in enumerate(entries):
                name = ent.get("name") or os.path.basename(
                    str(ent.get("file") or "")) or "未命名"
                if progress:
                    progress(int(idx * 100 / total), "正在写入：%s" % name)
                arc = str(ent.get("file") or "").replace("\\", "/")
                if not arc or arc not in names:
                    stats["failed"] += 1
                    continue
                if (not is_gallery_file(arc) or not is_gallery_file(name)
                        or type_of_name(arc) != type_of_name(name)):
                    stats["failed"] += 1
                    continue
                try:
                    raw = zf.read(arc)
                except Exception:
                    stats["failed"] += 1
                    continue
                expect = str(ent.get("sha256") or "")
                if expect and _sha256(raw) != expect:
                    stats["failed"] += 1
                    continue
                name = ent.get("name") or os.path.basename(arc)
                try:
                    parts = arc.replace("\\", "/").split("/")
                    category = parts[1:-1] if parts[0].casefold() == TYPE_DIRS[type_of_name(name)].casefold() else ()
                    item, dup = self.add_bytes(name, raw, source=source,
                                               created=ent.get("created"), category=category)
                except OSError:
                    stats["failed"] += 1
                    continue
                if dup:
                    stats["duplicated"] += 1
                else:
                    stats["added"] += 1
                    stats["names"].append(item["name"])
        return stats


# ---------------- 全局单例 / 记录入口 ----------------
_LIB = None
_LIB_ROOT = None
_LIB_LOCK = threading.Lock()


def gallery():
    """获取当前图库实例（路径变化时自动重建）。"""
    global _LIB, _LIB_ROOT
    root = gallery_root()
    with _LIB_LOCK:
        if _LIB is None or _LIB_ROOT != root:
            _LIB = GalleryLibrary(root)
            _LIB_ROOT = root
        return _LIB


def reset_gallery():
    """设置页修改图库目录后调用：丢弃旧实例，下次访问按新目录重建。"""
    global _LIB, _LIB_ROOT
    with _LIB_LOCK:
        _LIB = None
        _LIB_ROOT = None


def warmup_gallery():
    """软件启动时扫描一次，确保目录存在、清理失效条目。"""
    try:
        lib = gallery()
        lib.scan()
        return lib
    except Exception:
        return None


def record_import(path, source=""):
    """任何功能的导入入口都调用这里：把原文件复制进图库。

    返回 (item, duplicate)；失败时静默返回 (None, False)，绝不影响原导入流程。
    """
    try:
        return gallery().add_file(path, source=source)
    except Exception:
        return None, False


def record_import_bytes(name, data, source="", *, step_source=None):
    try:
        return gallery().add_bytes(name, data, source=source, step_source=step_source)
    except Exception:
        return None, False
