"""参考图剪贴板。源图元、元件、设备三个层级分别映射。"""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .db import decode_point_remarks


def capture_parts(scene, items):
    """复制时取出完整定义，参考窗口关闭后仍能粘贴。"""
    groups, definitions = {}, {}
    for item in items:
        part = item.part
        pid, did = part["id"], part.get("device_id")
        if not did:
            raise ValueError("选中元件缺少零部件定义，无法复制。")
        if did not in definitions:
            rows = scene.db._device_library_rows(did, "glib" if scene.db._is_global(did) else "main")
            if not rows:
                raise ValueError("未找到参考元件对应的零部件。")
            definitions[did] = rows
        if pid not in groups:
            identity = f"{Path(scene.db.path).resolve()}|{pid}"
            groups[pid] = dict(part=deepcopy(part), rows=definitions[did], elements=[],
                               source="reference/part/" + sha256(identity.encode()).hexdigest())
        groups[pid]["elements"].append(dict(deepcopy(item.element), x=item.x(), y=item.y()))
    return list(groups.values())


def _unique_name(db, base):
    name, index = base, 1
    while db.project_part_name_exists(name) is not None:
        name = base + "-重复" + (str(index) if index > 1 else "")
        index += 1
    return name


def _can_reuse(editor, pid, elements, placed):
    for el in elements:
        if el.get("connector_id") is None:
            return False
        new = dict(part_id=pid, connector_id=el["connector_id"],
                   pin_id=editor._placement_pin_id(el))
        if any(editor._placement_blocked(new, old) for old in placed):
            return False
    return True


def prepare_paste(editor, groups, wires, dx, dy):
    db = editor.db
    none_id = db.get_none_cabinet_id()
    cabinet = none_id or editor._first_regular_cabinet_id()
    if cabinet is None:
        cabinet = db.create_none_cabinet()
        none_id = cabinet
    placed = editor._placement_occurrences(editor._all_pages_with_current())
    definitions, instances, created, endpoints = {}, [], [], {}
    with db.conn:
        for group in groups:
            part, rows = group["part"], group["rows"]
            source_id = part["device_id"]
            if source_id not in definitions:
                definitions[source_id] = (db._find_existing_project_device(rows, native=True)
                                          or db._copy_definition_to_project(rows))
            ids = definitions[source_id]
            device_id = ids["devices"][source_id]
            elements = db._remap_snapshot_refs(group["elements"], ids)
            key = group["source"]
            previous = db.get_setting(key)
            pid = int(previous) if previous and previous.isdecimal() else None
            existing = db.get_project_part(pid) if pid else None
            if (not existing or existing["device_id"] != device_id
                    or not _can_reuse(editor, pid, elements, placed)):
                base = rows["devices"][0]["name"].strip() or part["name"]
                fields = db._remap_snapshot_refs(dict(
                    connector_id=part.get("connector_id"),
                    pin_remarks=decode_point_remarks(part.get("pin_remarks"))), ids)
                pid = db.create_project_part(
                    _unique_name(db, base), cabinet, "cabinet" if none_id else "field",
                    device_id=device_id, remark=part.get("remark") or "",
                    text_color=part.get("text_color") or "", quantity=part.get("quantity"),
                    _defer_commit=True, **fields)
                db.conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                                (key, str(pid)))
                row = dict(db.conn.execute(
                    "SELECT * FROM project_parts WHERE id=?", (pid,)).fetchone())
                created.append((row, key, previous))
            for element in elements:
                uid = uuid4().hex
                endpoints[element["uid"]] = (uid, ids)
                element.update(uid=uid, part_id=pid, x=element["x"]+dx, y=element["y"]+dy)
                for field in list(element):
                    if field.startswith("xref_note"):
                        element.pop(field)
                instances.append(element)
        copied = deepcopy(wires)
        for entry in copied:
            for end in ("a", "b"):
                ref = entry["wire"].get(end)
                if not ref or ref.get("el") not in endpoints:
                    continue
                uid, ids = endpoints[ref["el"]]
                entry["wire"][end] = db._remap_snapshot_refs(dict(ref, el=uid), ids)
    return instances, copied, created


def restore_parts(db, rows, redo):
    """图纸撤销同步处理本次新建的元件，复用的元件不参与删除。"""
    with db.conn:
        for row, key, previous in rows:
            if redo:
                columns = list(row)
                db.conn.execute(
                    f"INSERT INTO project_parts({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
                    tuple(row.values()))
            else:
                db.conn.execute("DELETE FROM project_parts WHERE id=?", (row["id"],))
            value = str(row["id"]) if redo else previous
            if value is None:
                db.conn.execute("DELETE FROM settings WHERE key=?", (key,))
            else:
                db.conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                                (key, value))
