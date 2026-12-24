"""从三维网格生成安装视图的可见线，隐藏内部结构和三角网格接缝。"""
from collections import OrderedDict
from threading import Lock
import hashlib
import json
import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from .step_io import loads_mesh
from .visible_edges import mesh_visible_edges

_IMAGES = OrderedDict()
_IMAGES_LOCK = Lock()
_VISIBLE_LINES_TAG = "oc_stp_visible_lines"
_VISIBLE_LINES_VERSION = "3"
LAYOUT_VECTOR_TAG = "oc_layout_vector_lines"


def stp_layout_image(db, device_id):
    aid = db.device_attachment_id(device_id, "__stp_mesh__")
    if aid is None:
        return None
    _name, blob = db.get_attachment(aid)
    if _name == "__stp_mesh__box.json" and db.device_attachment_id(device_id, "__cabinet_layout__"):
        return None
    dev = db.get_device_full(device_id) or {}
    width, height = float(dev.get("layout_w") or 0), float(dev.get("layout_h") or 0)
    preview_id = db.device_attachment_id(device_id, "__cabinet_layout__")
    _, preview = db.get_attachment(preview_id) if preview_id is not None else (None, None)
    return stp_image_from_data(blob, preview, width, height)


def stp_image_from_data(blob, preview, width, height, *, mesh=None):
    if not blob or width <= 0 or height <= 0:
        return None
    key = (hashlib.sha256(blob).digest(), width, height)
    with _IMAGES_LOCK:
        if key in _IMAGES:
            _IMAGES.move_to_end(key)
            return _IMAGES[key]
    image = None
    if preview:
        saved = QImage.fromData(preview)
        if saved.text(_VISIBLE_LINES_TAG) == _VISIBLE_LINES_VERSION:
            image = saved
    if image is None:
        try:
            mesh = mesh if mesh is not None else loads_mesh(blob)
        except (ValueError, TypeError):
            return None
        if not mesh or not mesh.get("verts") or not mesh.get("faces"):
            return None
        image = mesh_layout_image(mesh, width, height)
    if image is None:
        return None
    with _IMAGES_LOCK:
        _IMAGES[key] = image
        while len(_IMAGES) > 16:
            _IMAGES.popitem(last=False)
    return image


def mesh_layout_image(mesh, width, height):
    verts = mesh["verts"]
    try:
        xs, ys = [v[0] for v in verts], [v[1] for v in verts]
        minx, miny, maxx, maxy = min(xs), min(ys), max(xs), max(ys)
        segments = mesh_visible_edges(mesh)
    except (ValueError, IndexError, TypeError):
        return None
    scale = min(4.0, 2400.0/max(width, height))
    pad = max(2, math.ceil(scale * 0.3) + 1)
    image = QImage(max(8, math.ceil(width*scale)+2*pad), max(8, math.ceil(height*scale)+2*pad),
                   QImage.Format.Format_ARGB32)
    image.setText(_VISIBLE_LINES_TAG, _VISIBLE_LINES_VERSION)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(pad, pad)
    painter.scale(scale, scale)
    painter.setPen(QPen(QColor("#263238"), 0.6))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    sx, sy = width/max(maxx-minx, 1e-9), height/max(maxy-miny, 1e-9)
    lines = []
    for x1, y1, x2, y2 in segments:
        painter.drawLine(QPointF(x1*sx, height-y1*sy), QPointF(x2*sx, height-y2*sy))
        lines.append([round(x1*sx/width, 8), round(1-y1*sy/height, 8),
                      round(x2*sx/width, 8), round(1-y2*sy/height, 8)])
    painter.end()
    image.setText(LAYOUT_VECTOR_TAG, json.dumps(lines, separators=(",", ":")))
    return image
