"""程序级配置的整体备份 / 恢复（设置 → 导入导出）。

打包格式 .ozip（zip，UTF-8 JSON）：

    manifest.json              包清单：format / version / 创建时间 / 各部分计数
    settings.json             程序设置（QSettings 全量键值）
    devices/global.oclib      通用设备库
    devices/project.oclib     当前项目设备库
    holes/hole_templates.json 孔模板（导入孔 + 自定义孔，程序级共享库）

孔模板只随本配置包在本机迁移；线上共享设备库上传仍只上传设备库内容。
"""
import base64
import json
import os
import tempfile
import time
import zipfile

from PySide6.QtCore import QByteArray, QSettings, QSize

BACKUP_FORMAT = "orange-circuit-config-backup"
BACKUP_VERSION = 1
BACKUP_EXT = ".ozip"

MANIFEST_NAME = "manifest.json"
SETTINGS_NAME = "settings.json"
DEVICES_GLOBAL = "devices/global.oclib"
DEVICES_PROJECT = "devices/project.oclib"
HOLES_NAME = "holes/hole_templates.json"

SETTINGS_FORMAT = "orange-circuit-settings"
HOLES_FORMAT = "orange-circuit-hole-templates"

# 不随配置包迁移的键：会话令牌 / DPAPI 加密凭据（换机后不可解密）/ 本机路径类
SKIP_KEYS = {
    "last_file",
    "recent_files",
    "devlib/sid",
    "devlib/cred_enc",
}


# ---------- QSettings 值的安全编码 ----------
def _encode_value(value):
    """把 QSettings 的取值编码成 JSON 可用的 {t, d} 结构。"""
    if isinstance(value, QByteArray):
        return {"t": "bytes",
                "d": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (bytes, bytearray)):
        return {"t": "bytes",
                "d": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, bool):
        return {"t": "bool", "d": bool(value)}
    if isinstance(value, int):
        return {"t": "int", "d": int(value)}
    if isinstance(value, float):
        return {"t": "float", "d": float(value)}
    if isinstance(value, QSize):
        return {"t": "size", "d": [value.width(), value.height()]}
    if isinstance(value, (list, tuple)):
        return {"t": "list", "d": [_encode_value(v) for v in value]}
    return {"t": "str", "d": "" if value is None else str(value)}


def _decode_value(raw):
    """把 {t, d} 结构还原成可写回 QSettings 的值。"""
    if not isinstance(raw, dict):
        return raw
    kind = raw.get("t")
    data = raw.get("d")
    if kind == "bytes":
        try:
            return QByteArray(base64.b64decode(data or ""))
        except (ValueError, TypeError):
            return QByteArray()
    if kind == "bool":
        return bool(data)
    if kind == "int":
        try:
            return int(data)
        except (TypeError, ValueError):
            return 0
    if kind == "float":
        try:
            return float(data)
        except (TypeError, ValueError):
            return 0.0
    if kind == "size":
        try:
            return QSize(int(data[0]), int(data[1]))
        except (TypeError, ValueError, IndexError):
            return QSize()
    if kind == "list":
        return [_decode_value(v) for v in (data or [])]
    return "" if data is None else str(data)


def settings_snapshot():
    """当前程序设置的全量快照（跳过令牌、凭据与本机路径类键）。"""
    settings = QSettings()
    items = {}
    for key in settings.allKeys():
        if key in SKIP_KEYS:
            continue
        items[key] = _encode_value(settings.value(key))
    return {"format": SETTINGS_FORMAT, "version": 1, "items": items}


def apply_settings(payload, conflict="overwrite", settings=None):
    """把设置快照写回 QSettings。

    conflict='skip'：只补齐本机没有的键；其余策略一律覆盖。
    返回实际写入 / 跳过的键数。
    """
    if not isinstance(payload, dict):
        return {"applied": 0, "skipped": 0}
    settings = settings or QSettings()
    applied = skipped = 0
    for key, raw in (payload.get("items") or {}).items():
        if conflict == "skip" and settings.contains(key):
            skipped += 1
            continue
        settings.setValue(key, _decode_value(raw))
        applied += 1
    settings.sync()
    return {"applied": applied, "skipped": skipped}


# ---------- 孔模板（程序级共享库，走 cabinet_store 的现有接口） ----------
def _hole_store(db, cabinet_store=None):
    if cabinet_store is not None:
        return cabinet_store
    from .cabinet_store import CabinetStore
    return CabinetStore(db)


def _shape_points(raw):
    if isinstance(raw, str):
        try:
            return json.loads(raw or "[]")
        except (ValueError, TypeError):
            return []
    return raw if isinstance(raw, dict) else list(raw or [])


def hole_templates_payload(db, cabinet_store=None):
    """读取全部孔模板（导入孔 + 自定义孔都在程序级共享库里）。"""
    shapes = []
    if db is not None:
        try:
            shapes = _hole_store(db, cabinet_store).custom_shapes()
        except Exception:
            shapes = []
    out = []
    for row in shapes:
        out.append({
            "name": str(row.get("name") or ""),
            "w": float(row.get("w") or 0),
            "h": float(row.get("h") or 0),
            "points": _shape_points(row.get("points")),
            "kind": str(row.get("kind") or "custom"),
            "dims": _shape_points(row.get("dims")),
            "created_at": str(row.get("created_at") or ""),
        })
    return {"format": HOLES_FORMAT, "version": BACKUP_VERSION, "shapes": out}


def _unique_shape_name(name, used):
    for i in range(1, 1000):
        cand = "%s (%d)" % (name, i)
        if cand not in used:
            return cand
    return name


def import_hole_templates(payload, db, conflict="skip", cabinet_store=None):
    """导入孔模板；同名按 conflict 处理（skip / overwrite / rename）。"""
    stats = {"added": 0, "replaced": 0, "skipped": 0, "failed": 0}
    if db is None or not isinstance(payload, dict):
        return stats
    store = _hole_store(db, cabinet_store)
    try:
        used = {str(s.get("name") or "") for s in store.custom_shapes()}
    except Exception:
        used = set()
    for item in payload.get("shapes") or []:
        if not isinstance(item, dict):
            stats["failed"] += 1
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            stats["failed"] += 1
            continue
        points = _shape_points(item.get("points"))
        kind = "imported" if item.get("kind") == "imported" else "custom"
        dims = _shape_points(item.get("dims"))
        try:
            if name in used:
                if conflict == "skip":
                    stats["skipped"] += 1
                    continue
                if conflict == "overwrite":
                    store.save_custom_shape(name, item.get("w") or 0,
                                            item.get("h") or 0, points, kind=kind, dims=dims)
                    stats["replaced"] += 1
                    continue
                name = _unique_shape_name(name, used)
            store.save_custom_shape(name, item.get("w") or 0,
                                    item.get("h") or 0, points, kind=kind, dims=dims)
            used.add(name)
            stats["added"] += 1
        except Exception:
            stats["failed"] += 1
    return stats


# ---------- 设备库 ----------
def _import_device_payload(db, payload, conflict):
    empty = {"added": 0, "replaced": 0, "skipped": 0, "failed": 0}
    if not isinstance(payload, dict) or not payload.get("devices"):
        return dict(empty)
    fd, tmp = tempfile.mkstemp(suffix=".oclib")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        return db.import_library(tmp, conflict=conflict)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _merge_stats(total, part):
    for key in ("added", "replaced", "skipped", "failed"):
        total[key] = int(total.get(key, 0)) + int((part or {}).get(key, 0))
    return total


# ---------- 导出 ----------
def export_backup(db, path, cabinet_store=None, *, report=None, run_bg=None):
    """把当前全部配置打包成 .ozip；返回 manifest 字典。"""
    if db is None:
        raise ValueError("当前没有可导出的工程数据库。")
    if report:
        report(10, "正在整理通用设备库…")
    global_payload = db.export_library_payload(scopes=("global",))
    if report:
        report(35, "正在整理项目设备库…")
    project_payload = db.export_library_payload(scopes=("project",))
    if report:
        report(60, "正在整理设置与孔模板…")
    settings_payload = settings_snapshot()
    holes_payload = hole_templates_payload(db, cabinet_store)
    manifest = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "app": "OrangeCircuit",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "settings_count": len(settings_payload.get("items") or {}),
        "device_count": (len(global_payload.get("devices") or [])
                         + len(project_payload.get("devices") or [])),
        "global_device_count": len(global_payload.get("devices") or []),
        "project_device_count": len(project_payload.get("devices") or []),
        "hole_template_count": len(holes_payload.get("shapes") or []),
        "includes": [SETTINGS_NAME, DEVICES_GLOBAL, DEVICES_PROJECT, HOLES_NAME],
    }

    def write():
        tmp = str(path) + ".tmp"
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(MANIFEST_NAME,
                            json.dumps(manifest, ensure_ascii=False, indent=1))
                zf.writestr(SETTINGS_NAME,
                            json.dumps(settings_payload, ensure_ascii=False,
                                       separators=(",", ":")))
                zf.writestr(DEVICES_GLOBAL,
                            json.dumps(global_payload, ensure_ascii=False,
                                       separators=(",", ":")))
                zf.writestr(DEVICES_PROJECT,
                            json.dumps(project_payload, ensure_ascii=False,
                                       separators=(",", ":")))
                zf.writestr(HOLES_NAME,
                            json.dumps(holes_payload, ensure_ascii=False,
                                       separators=(",", ":")))
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    if report:
        report(75, "正在压缩配置包…")
    if run_bg:
        run_bg(write)
    else:
        write()
    return manifest


# ---------- 校验 / 导入 ----------
def read_backup(path):
    """校验并读取配置包；返回 (manifest, parts)。格式或版本不对时抛 ValueError。"""
    if not zipfile.is_zipfile(path):
        raise ValueError("不是有效的配置备份包（应为 .ozip / zip）。")
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        if MANIFEST_NAME not in names:
            raise ValueError("配置包里缺少清单文件，可能不是本程序的备份。")
        try:
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("配置包清单损坏，无法解析。")
        if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
            raise ValueError("不是本程序的配置备份包。")
        try:
            version = int(manifest.get("version") or 0)
        except (TypeError, ValueError):
            version = 0
        if version < 1:
            raise ValueError("配置包版本号无效。")
        if version > BACKUP_VERSION:
            raise ValueError("配置包由更高版本的程序创建（版本 %d），"
                             "请升级程序后再导入。" % version)
        parts = {}
        for name in (SETTINGS_NAME, DEVICES_GLOBAL, DEVICES_PROJECT, HOLES_NAME):
            if name not in names:
                parts[name] = None
                continue
            try:
                parts[name] = json.loads(zf.read(name).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                parts[name] = None
        return manifest, parts


def import_backup(db, path, conflict="skip", cabinet_store=None):
    """按 conflict（skip / overwrite / rename）整体导入配置包。"""
    manifest, parts = read_backup(path)
    if conflict not in ("skip", "overwrite", "rename"):
        conflict = "skip"
    devices = {"added": 0, "replaced": 0, "skipped": 0, "failed": 0}
    _merge_stats(devices, _import_device_payload(
        db, parts.get(DEVICES_GLOBAL), conflict))
    _merge_stats(devices, _import_device_payload(
        db, parts.get(DEVICES_PROJECT), conflict))
    holes = import_hole_templates(parts.get(HOLES_NAME), db, conflict=conflict,
                                  cabinet_store=cabinet_store)
    settings = apply_settings(parts.get(SETTINGS_NAME), conflict=conflict)
    return {
        "manifest": manifest,
        "devices": devices,
        "holes": holes,
        "settings": settings,
    }
