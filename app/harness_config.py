"""线束图默认参数：用 QSettings 持久化，设置窗口与线束图窗口共用。"""
from PySide6.QtCore import QSettings

NUM_DEFAULTS = {
    "image_w": 320,        # 插头图示块默认宽
    "image_h": 170,        # 插头图示块默认高
    "table_w": 470,        # 表格块默认宽
    "table_h": 260,        # 表格块默认高（0 = 按行数自动）
    "table_cols": 4,       # 表格列数（按列均衡分配引脚，任意 1..N）
    "pair_limit": 260,     # 图片块与表格块中心最大距离
    "pair_gap": 8,         # 图片块与表格块之间的初始间距（像素）
    "frame_w": 1188,       # 图框默认宽（像素）
    "frame_h": 840,        # 图框默认高（像素）
    "grid_on": 1,          # 图纸网格开关（1=显示）
    "grid_step": 5,        # 网格间距（mm）
}

TEXT_DEFAULTS = {
    "frame_project": "项目名称",
    "frame_no": "HW-0001",
    "frame_designer": "",
    "frame_checker": "",
    "frame_date": "",
}


def num(key, default=None):
    """读取数值设置；非法值回退默认值。"""
    fallback = NUM_DEFAULTS.get(key, 0) if default is None else default

    def _norm(v, d):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return int(d)

    val = QSettings().value("harness/" + key, fallback)
    out = _norm(val, fallback)
    if key == "table_cols":
        # 列数完全跟设置走：任意 1..N，不再限制为 4 的倍数
        out = max(1, out)
    if key == "grid_on":
        out = 1 if out else 0
    if key == "grid_step":
        out = max(1, min(100, out))
    if key in ("image_w", "image_h", "table_w", "pair_limit", "pair_gap",
               "frame_w", "frame_h"):
        out = max(0 if key == "pair_gap" else 40, out)
    if key == "table_h":
        out = max(0, out)
    return out


def text(key, default=None):
    fallback = TEXT_DEFAULTS.get(key, "") if default is None else default
    val = QSettings().value("harness/" + key, fallback)
    return fallback if val is None else str(val)


def set_num(key, value):
    QSettings().setValue("harness/" + key, int(value))


def set_text(key, value):
    QSettings().setValue("harness/" + key, str(value or ""))


def snapshot():
    out = {k: num(k) for k in NUM_DEFAULTS}
    out.update({k: text(k) for k in TEXT_DEFAULTS})
    return out


# 线束图内部仍以像素存尺寸（便于和画布坐标一致）；界面统一按 mm 显示。
# 换算基准与图纸一致：1 mm = 4 px（默认图框 1188×840 px 即 297×210 mm，A4 横向）。
PX_PER_MM = 4.0


def px_to_mm(px):
    """像素 → 毫米（界面显示用）。"""
    try:
        return float(px) / PX_PER_MM
    except (TypeError, ValueError):
        return 0.0


def mm_to_px(mm):
    """毫米 → 像素（内部存储用）。"""
    try:
        return int(round(float(mm) * PX_PER_MM))
    except (TypeError, ValueError):
        return 0

