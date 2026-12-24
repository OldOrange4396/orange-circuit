"""Read-only checks shared by the interactive inspector and production reports."""
from collections import Counter

from .cabinet_store import PENDING_AUX_FACE
from .erc import run_erc


def inspect_project(db):
    issues, stats = run_erc(db)
    locations = {}
    for page in db.list_pages():
        for element in page["elements"]:
            if isinstance(element, dict) and element.get("part_id"):
                locations.setdefault(element["part_id"], []).append(
                    (page["id"], page["name"], element))
    layout = Counter()
    if "part_id" in {r[1] for r in db.conn.execute("PRAGMA table_info(cabinet_layout_items)")}:
        layout.update((r[0], r[1]) for r in db.conn.execute(
            "SELECT cabinet_id,part_id FROM cabinet_layout_items WHERE face<>? AND part_id>0",
            (PENDING_AUX_FACE,)))
    linked = set()
    if "part_id" in {r[1] for r in db.conn.execute("PRAGMA table_info(cabinet_holes)")}:
        linked.update((r[0], r[1]) for r in db.conn.execute(
            "SELECT cabinet_id,part_id FROM cabinet_holes WHERE part_id>0"))
    none = str(db.get_setting(db.NONE_CABINET_ID_KEY) or "")
    devices = {}
    for part in db.list_project_parts():
        pid, did = part["id"], part.get("device_id")
        if part.get("link_cabinet_id") or not did:
            continue
        refs = locations.get(pid, [])

        def add(rule, message, severity="warning", ref=None):
            page_id, page_name, element = ref or (refs[0] if refs else (None, "", {}))
            issues.append(dict(severity=severity, code=rule, rule_name=rule,
                               page_id=page_id, page_name=page_name or part.get("cabinet_name") or "",
                               target=part["name"], message=message,
                               el_uids=[element["uid"]] if element.get("uid") else [],
                               wire_uids=[], pin_ids=[], points=[], locations=[]))

        if did not in devices:
            devices[did] = db.get_device_full(did)
        dev = devices[did]
        if not dev:
            add("设备引用", "找不到对应的设备记录", "error")
            continue
        dev = db.expand_terminal_block(part, dev)
        connectors = {c["id"]: c for c in dev["connectors"]}
        numbers = Counter(str(c.get("plug_no") or "").strip() for c in connectors.values())
        duplicates = [n for n, count in numbers.items() if n and count > 1]
        if duplicates:
            add("插头序号", "存在重复的插头序号 " + "、".join(duplicates))
        for ref in refs:
            cid = ref[2].get("connector_id")
            if cid and cid not in connectors:
                add("插头引用", "图纸中的插头已不属于该设备，请核对型号和点位", "error", ref)
        if dev.get("category") == "cabinet":
            continue
        if not refs:
            add("原理图放置", "未在原理图中找到该元件，请确认是否为备用件")
        cabinet = part.get("cabinet_id")
        if cabinet and str(cabinet) != none and part["mounting"] == "cabinet":
            count = layout[cabinet, pid]
            if count > 1:
                add("柜内布局", "同一元件存在多条布局记录，请核对")
            if not count and (cabinet, pid) not in linked:
                add("柜内布局", "柜内元件未在布局图放置，也未关联开孔图孔位")
                if dev.get("category") != "terminal" and (not dev.get("layout_w") or not dev.get("layout_h")):
                    add("安装尺寸", "缺少安装宽度或高度")
    stats["errors"] = sum(x["severity"] == "error" for x in issues)
    stats["warnings"] = len(issues) - stats["errors"]
    return issues, stats


def write_report(db, path):
    issues, stats = inspect_project(db)
    lines = [f"工程体检    错误 {stats['errors']} 项    警告 {stats['warnings']} 项"]
    for issue in issues:
        level = "错误" if issue["severity"] == "error" else "警告"
        lines.append("  |  ".join([level, issue["rule_name"], issue["page_name"],
                                   str(issue["target"]), issue["message"]]))
    path.write_text("\n".join(lines), encoding="utf-8-sig")
    return stats
