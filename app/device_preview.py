"""共享设备库预览图：复用画布 DeviceItem 的离屏渲染。

本模块只供 GUI 线程调用（所有 Qt 图元都在调用线程创建），不引入第三方依赖。
"""
import copy
import json

from PySide6.QtCore import QBuffer, QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QGraphicsScene

from .canvas import DeviceItem
from .db import resolve_variant

# 单张预览体积上限（服务端同样按 400KB 校验）
_MAX_IMAGE_BYTES = 400 * 1024


def _as_int(value, fallback):
    """尽量转 int；无法转换时保留原值（与 canvas 的字符串/整数混合查找兼容）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return value if value is not None else fallback


def _symbol_dict(device):
    """取 device.symbol 的 dict 形式；字符串则解析后写回副本。"""
    sym = device.get("symbol")
    if isinstance(sym, str):
        try:
            sym = json.loads(sym)
        except Exception:                      # noqa: BLE001
            sym = None
    if isinstance(sym, dict):
        device["symbol"] = sym
        return sym
    return None


def _prepare_device(device):
    """深拷贝设备并补齐 connector_id / pin_id，绝不修改传入对象。"""
    dev = copy.deepcopy(device) if isinstance(device, dict) else {}
    conns = dev.get("connectors")
    if not isinstance(conns, list):
        conns = []
        dev["connectors"] = conns
    for ci, conn in enumerate(conns):
        if not isinstance(conn, dict):
            conn = {"pins": []}
            conns[ci] = conn
        cid = conn.get("connector_id")
        if cid is None:
            cid = conn.get("id")
        if cid is None:
            cid = ci + 1
        cid = _as_int(cid, ci + 1)
        conn["connector_id"] = cid
        conn["id"] = cid              # DeviceItem 按 connector["id"] 匹配
        pins = conn.get("pins")
        if not isinstance(pins, list):
            pins = []
            conn["pins"] = pins
        for pi, pin in enumerate(pins):
            if not isinstance(pin, dict):
                pin = {}
                pins[pi] = pin
            pid = pin.get("pin_id")
            if pid is None:
                pid = pin.get("id")
            if pid is None:
                pid = pi + 1
            pid = _as_int(pid, pi + 1)
            pin["pin_id"] = pid
            pin["id"] = pid
    return dev


def _key_matches(key, valid):
    """字符串键与整数 id 交叉匹配（canvas 同时支持两种键）。"""
    if key in valid:
        return True
    try:
        return int(key) in valid
    except (TypeError, ValueError):
        return False


def _remap_pin_symbol_keys(psyms, pins, valid):
    """pin_symbols 的键若是 0/1/… 顺序索引，按插头内引脚顺序重映射。

    真实 id 能全部匹配时保持不动；只有顺序索引与合成 id 不一致时才整体重映射。
    """
    if all(_key_matches(key, valid) for key in psyms):
        return psyms
    n = len(pins)
    int_keys = []
    all_int = True
    for key in psyms:
        try:
            int_keys.append(int(key))
        except (TypeError, ValueError):
            all_int = False
            break
    base = None
    if all_int:
        kset = set(int_keys)
        if kset == set(range(n)):
            base = 0
        elif kset == set(range(1, n + 1)):
            base = 1
        elif kset and min(kset) >= 1 \
                and kset.issubset(set(range(1, n + 1))):
            base = 1
        elif kset and 0 in kset and kset.issubset(set(range(n))):
            base = 0
    if base is None:
        return psyms
    remapped = {}
    for key, value in psyms.items():
        try:
            idx = int(key) - base
        except (TypeError, ValueError):
            idx = -1
        if 0 <= idx < n:
            remapped[pins[idx].get("pin_id")] = value
        else:
            remapped[key] = value
    return remapped


def _normalize_symbol_pin_ids(device, conn):
    """按目标插头把模板/逐引脚图形的 pin_id 对齐到真实（或合成）引脚 id。

    只补缺失或无法匹配的部分，已有且能匹配的真实 id 保持不动。
    """
    sym = _symbol_dict(device)
    pins = [p for p in (conn.get("pins") or []) if isinstance(p, dict)]
    if not sym or not pins:
        return
    valid = {p.get("pin_id") for p in pins}
    first_pid = pins[0].get("pin_id")
    if first_pid is None:
        return
    tmpl = sym.get("pin_template")
    if isinstance(tmpl, dict):
        for bp in tmpl.get("pins") or []:
            if not isinstance(bp, dict):
                continue
            pid = bp.get("pin_id")
            if pid is None or not _key_matches(pid, valid):
                bp["pin_id"] = first_pid
    psyms = sym.get("pin_symbols")
    if isinstance(psyms, dict) and psyms:
        sym["pin_symbols"] = _remap_pin_symbol_keys(psyms, pins, valid)


def _target_for_connector(device, conn):
    """返回 (connector_id, pins_shown)：单引脚插头只渲染该引脚，多引脚渲染整插头。"""
    _normalize_symbol_pin_ids(device, conn)
    pins = [p for p in (conn.get("pins") or []) if isinstance(p, dict)]
    if len(pins) == 1:
        return conn.get("id"), [pins[0].get("pin_id")]
    return conn.get("id"), None


def _preview_target(device):
    """决定预览渲染目标：柜子整体 / 端子排 / 控制器 / 单引脚实例。"""
    dev = _prepare_device(device)
    sym = _symbol_dict(dev) or {}
    conns = dev.get("connectors") or []
    cat = dev.get("category")
    if resolve_variant(cat, dev.get("symbol_variant")) == "split":
        return None, None
    has_pin_template = isinstance(sym.get("pin_template"), dict)
    if cat == "terminal":
        for conn in conns:
            pins = [p for p in (conn.get("pins") or []) if isinstance(p, dict)]
            if pins:
                _normalize_symbol_pin_ids(dev, conn)
                return conn.get("id"), [pins[0].get("pin_id")]
        return None, None
    if cat == "controller":
        if has_pin_template and conns:
            return _target_for_connector(dev, conns[0])
        return None, None
    if cat == "cabinet":
        if has_pin_template and conns:
            return _target_for_connector(dev, conns[0])
        return None, None
    return None, None


def _render_multipage_box(device, max_w, max_h):
    """分页符号预览只画一个方框，并在框内写零部件名称。"""
    width = max(80, min(int(max_w), 180))
    height = max(56, min(int(max_h), 132))
    image = QImage(QSize(width, height), QImage.Format.Format_ARGB32)
    if image.isNull():
        return None
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rect = QRectF(8, 8, width - 16, height - 16)
    painter.setPen(QPen(QColor("#37474f"), 1.4))
    painter.setBrush(QColor("#ffffff"))
    painter.drawRect(rect)
    font = QFont()
    font.setPointSizeF(max(7.0, min(13.0, height / 10.0)))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#263238"))
    painter.drawText(
        rect.adjusted(7, 7, -7, -7),
        Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
        str(device.get("name") or "未命名零部件"))
    painter.end()
    return image


def _split_preview_connectors(device):
    """分离符号参与预览的插头：按原顺序最多 3 个。"""
    result = []
    for conn in (device or {}).get("connectors") or []:
        if not isinstance(conn, dict):
            continue
        result.append(conn)
        if len(result) >= 3:
            break
    return result


def _render_split_image(device, max_w, max_h):
    """把最多 3 个分离插头横向合成到一张预览图。"""
    prepared = _prepare_device(device)
    connectors = _split_preview_connectors(prepared)
    if not connectors:
        return None
    count = len(connectors)
    gap = 10 if count > 1 else 0
    cell_w = max(24, (int(max_w) - gap * (count - 1)) // count)
    cell_h = max(24, int(max_h))
    images = []
    connector_device = copy.deepcopy(prepared)
    # 插头在合成图中各画一次；设备级保持 simple，避免每个插头内部又画一套分离符号。
    connector_device["symbol_variant"] = "simple"
    for conn in connectors:
        cid = conn.get("id") or conn.get("connector_id")
        if cid is None:
            continue
        image = render_device_image(connector_device, cell_w, cell_h, cid, None)
        if image is not None and not image.isNull():
            images.append(image)
    if not images:
        return None
    width = max(1, sum(image.width() for image in images) + gap * (len(images) - 1))
    height = max(1, max(image.height() for image in images))
    out = QImage(QSize(width, height), QImage.Format.Format_ARGB32)
    if out.isNull():
        return None
    out.fill(QColor("#ffffff"))
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    x = 0
    for image in images:
        painter.drawImage(QPointF(x, (height - image.height()) / 2.0), image)
        x += image.width() + gap
    painter.end()
    return out


def render_device_image(device, max_w, max_h, connector_id=None, pins_shown=None, *, part_name=None):
    """把设备渲染成等比缩放的 QImage（白底、抗锯齿），失败返回 None。"""
    category = str((device or {}).get("category") or "")
    variant = resolve_variant(category, (device or {}).get("symbol_variant"))
    if variant == "multipage" and category != "terminal" and pins_shown is None:
        return _render_multipage_box(device or {}, max_w, max_h)
    if variant == "split" and connector_id is None:
        split = _render_split_image(device or {}, max_w, max_h)
        if split is not None:
            return split
    dev = _prepare_device(device)
    part = {
        "name": (device.get("name") or "") if part_name is None else part_name,
        "kind": ("cabinet" if device.get("category") == "cabinet"
                 and connector_id is None else "device"),
    }
    if connector_id is not None:
        part["connector_id"] = connector_id
    element = {"x": 0, "y": 0, "rotation": 0}
    connector_symbol = None
    if connector_id is not None:
        element["connector_id"] = connector_id
        conn = next((c for c in dev.get("connectors") or []
                     if c.get("id") == connector_id), None)
        if conn is not None:
            _normalize_symbol_pin_ids(dev, conn)
            connector_symbol = conn.get("symbol")
    if pins_shown:
        element["pins_shown"] = json.dumps(list(pins_shown))

    scene = QGraphicsScene()
    item = DeviceItem(part, dev, element, connector_symbol=connector_symbol)
    scene.addItem(item)
    painter = None
    try:
        rect = item.sceneBoundingRect().adjusted(-8, -8, 8, 8)
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        scale = min(float(max_w) / rect.width(), float(max_h) / rect.height())
        w = max(1, int(round(rect.width() * scale)))
        h = max(1, int(round(rect.height() * scale)))
        image = QImage(QSize(w, h), QImage.Format.Format_ARGB32)
        if image.isNull():
            return None
        image.fill(QColor("#ffffff"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        scene.render(painter, QRectF(0, 0, w, h), rect,
                     Qt.AspectRatioMode.KeepAspectRatio)
        return image
    finally:
        if painter is not None:
            painter.end()
        scene.removeItem(item)


def png_bytes(image):
    """把 QImage 编码为 PNG 字节；失败返回 b""。"""
    if image is None or image.isNull():
        return b""
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    ok = image.save(buf, "PNG")
    buf.close()
    return bytes(data) if ok else b""


def build_previews(devices, max_total_bytes=24 * 1024 * 1024, on_progress=None):
    """批量生成预览：返回 [{"index","small","large"}]（PNG bytes）。

    单件异常跳过；大/小图超 400KB 时降尺寸重试，仍超限则丢弃该件；
    累计体积超过 max_total_bytes 时停止生成，已生成项保留。
    """
    items = list(devices)
    total = len(items)
    result = []
    used = 0
    for index, device in enumerate(items):
        try:
            connector_id, pins_shown = _preview_target(device)
            large = render_device_image(device, 640, 480, connector_id, pins_shown)
            large_bytes = png_bytes(large)
            if not large_bytes:
                continue
            if len(large_bytes) > _MAX_IMAGE_BYTES:
                large = render_device_image(device, 400, 300, connector_id, pins_shown)
                large_bytes = png_bytes(large)
            small = render_device_image(device, 176, 132, connector_id, pins_shown)
            small_bytes = png_bytes(small)
            if not small_bytes:
                continue
            if len(small_bytes) > _MAX_IMAGE_BYTES:
                small = render_device_image(device, 120, 90, connector_id, pins_shown)
                small_bytes = png_bytes(small)
            if (not large_bytes or not small_bytes
                    or len(large_bytes) > _MAX_IMAGE_BYTES
                    or len(small_bytes) > _MAX_IMAGE_BYTES):
                continue
            if used + len(large_bytes) + len(small_bytes) > max_total_bytes:
                break
            result.append({"index": index, "small": small_bytes,
                           "large": large_bytes})
            used += len(large_bytes) + len(small_bytes)
        except Exception:                      # noqa: BLE001
            continue
        finally:
            if on_progress is not None:
                try:
                    on_progress(index + 1, total)
                except Exception:              # noqa: BLE001
                    pass
    return result
