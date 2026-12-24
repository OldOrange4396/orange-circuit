"""电气规则检查（ERC）：分析当前工程全部原理图页的连接拓扑与电气逻辑。"""
import json
from collections import defaultdict

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from . import i18n, theme

RULE_NAMES = {
    "MULTI_PIN_BLOCK": "多脚器件未单点放置",
    "DUP_NON_TERMINAL_PIN": "非端子引脚重复放置",
    "UNCONNECTED_DISCRETE_PIN": "离散元件引脚未接线",
    "POWER_GROUND_SHORT": "电源与地线短路",
    "VOLTAGE_DOMAIN_CONFLICT": "不同电压域混接",
    "CAN_POLARITY_MISMATCH": "CAN 总线极性/配对异常",
    "MISSING_POWER_OR_GND": "有源器件缺电源或地",
    "OPEN_LOAD_CIRCUIT": "负载缺少驱动或接地回路",
    "DANGLING_WIRE_END": "导线悬空未连通",
    "BRANCH_GAUGE_INVALID": "主线与子线线径不合理",
    "BRANCH_PARENT_MISMATCH": "主线与子线号不匹配",
    "DISCONNECTED_SAME_WIRE_NAME": "不相连导线同名冲突",
    "NET_GAUGE_CONFLICT": "同线号线径不一致",
    "NET_COLOR_CONFLICT": "同线号颜色不一致",
    "UNNAMED_NET": "连通网络缺少线号",
    "SINGLE_NODE_BUS": "总线/跨页线号仅连接单点",
}

_ACTIVE_DEVICE_NAMES = {
    "JY6542控制器", "JY6545显控一体", "JY6410拓展模块", "DM430-1-1-1-1",
    "双轴倾角传感器", "CAN遥控接收器", "通用XY手柄-自复位",
}
_LOAD_KEYWORDS = ("开关阀", "比例阀", "信号灯", "警示灯", "蜂鸣器")


def _classify_pin(dev_name, dev_cat, pin):
    num = str(pin.get("number") or "").upper()
    defn = str(pin.get("definition") or "").upper()
    desc = str(pin.get("description") or "").upper()
    text = f"{num} {defn} {desc}"

    if "悬空" in text or defn == "NC":
        return "NC"
    if "CAN" in text or ("CAN" in dev_name.upper() and num in ("2", "7")):
        if "H" in defn or "CANH" in text or (num == "7" and "CAN" in dev_name.upper()):
            return "CANH"
        if "L" in defn or "CANL" in text or (num == "2" and "CAN" in dev_name.upper()):
            return "CANL"
    if (any(k in text for k in ("PGND", "SGND", "AI-GND", "GND", "电源-", "24V-", "12V-", "5V-", "5-", "12-", "24-"))
            or (dev_cat == "power" and num == "-")
            or (dev_name == "CAN遥控接收器" and num == "-")):
        return "GND"
    if any(k in text for k in ("P24V", "24V+", "24+")) or (dev_name == "24V电源" and num == "+"):
        return "PWR_24V"
    if any(k in text for k in ("12V+", "12+")) or (dev_name == "12V电源" and num == "+"):
        return "PWR_12V"
    if any(k in text for k in ("5V+", "P5V")) or "5+" in text.split():
        return "PWR_5V"
    if any(k in text for k in ("火线", "零线")) or (dev_cat == "power" and num in ("L", "N")):
        return "AC_220V"
    if any(k in text for k in ("VCC", "电源+")) or (dev_name == "CAN遥控接收器" and num == "+"):
        return "PWR_POS"
    return "SIGNAL"


def _net_voltage_domain(desig):
    u = str(desig or "").upper().strip()
    if not u:
        return None
    if u in ("L", "N") or "220V" in u or "AC" in u:
        return "AC_220V"
    if "5V" in u:
        return "5V"
    if "24V" in u:
        return "24V"
    if "12V" in u and "GND" not in u:
        return "12V"
    if "GND" in u:
        return "GND"
    return None


def run_erc(db):
    """对 Database 执行电气规则检查，返回 (issues, stats)。"""
    conn = db.conn
    devs = {r["id"]: dict(r) for r in conn.execute("SELECT id, name, category, symbol_variant FROM devices")}
    parts = {r["id"]: dict(r) for r in conn.execute("SELECT id, name, device_id FROM project_parts")}
    conns = {r["id"]: dict(r) for r in conn.execute("SELECT id, device_id, plug_no FROM connectors")}
    pins = {r["id"]: dict(r) for r in conn.execute(
        "SELECT id, connector_id, number, name, definition, description FROM pins")}
    pins_by_conn = defaultdict(list)
    for p in pins.values():
        pins_by_conn[p["connector_id"]].append(p)

    pages = conn.execute("SELECT id, name, elements, wires FROM pages ORDER BY id").fetchall()
    issues = []

    def add_issue(severity, code, page_id, page_name, target, message, *,
                  el_uids=None, pin_ids=None, wire_uids=None, points=None, locations=None):
        issues.append({
            "severity": severity,
            "code": code,
            "rule_name": RULE_NAMES.get(code, code),
            "page_id": page_id,
            "page_name": page_name or "",
            "target": target or "",
            "message": message,
            "el_uids": list(dict.fromkeys(el_uids or [])),
            "pin_ids": list(dict.fromkeys(pin_ids or [])),
            "wire_uids": list(dict.fromkeys(wire_uids or [])),
            "points": [tuple(p) for p in (points or [])],
            "locations": list(locations or []),
        })

    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    # 物理连通并查集（不按同名线号强行合并，仅按实际接线、跨接点/跨接块、端子/柜子过孔合并，
    # 用于检出“互不相连却标注了同一个线号”的同名冲突）
    phys_parent = {}

    def phys_find(x):
        phys_parent.setdefault(x, x)
        while phys_parent[x] != x:
            phys_parent[x] = phys_parent[phys_parent[x]]
            x = phys_parent[x]
        return x

    def phys_union(a, b):
        ra, rb = phys_find(a), phys_find(b)
        if ra != rb:
            phys_parent[ra] = rb

    el_by_uid = {}
    pin_placements = defaultdict(list)      # (part_id, pin_id) -> [(page_id, page_name, el_uid)]
    connected_el_pins = set()               # (el_uid, pin_id)
    part_connected_roles = defaultdict(set)
    part_first_page = {}                    # part_id -> (page_id, page_name)
    part_el_uids = defaultdict(list)        # part_id -> [(page_id, el_uid)]
    net_pin_roles = defaultdict(set)        # root -> {(role, label)}
    net_pin_locs = defaultdict(list)        # root -> [(role, label, page_id, page_name, el_uid, pin_id)]
    net_first_page = {}                     # root -> (page_id, page_name)
    net_desigs = defaultdict(set)
    desig_colors = defaultdict(set)
    desig_gauges = defaultdict(set)
    desig_parent = {}                       # child_desig -> parent_desig
    desig_explicit_bp = defaultdict(set)    # child_desig -> set of explicit branch_parent
    desig_page = {}
    desig_wires = defaultdict(list)         # desig -> [(page_id, wire_uid)]
    can_nets = {}                           # UPPER_DESIG -> (page_id, page_name)
    load_pin_nets = defaultdict(dict)       # (part_id, conn_id) -> {pin_num: root}
    load_page = {}
    load_el_uids = defaultdict(list)        # (part_id, conn_id) -> [el_uid]

    sch_page_count = 0
    total_wire_count = 0
    cross_blocks = {}
    for pg in pages:
        for e in json.loads(pg["elements"] or "[]"):
            if isinstance(e, dict) and e.get("type") == "cross_block" and e.get("uid"):
                cross_blocks[str(e["uid"])] = e

    for pg in pages:
        els = json.loads(pg["elements"] or "[]")
        ws = json.loads(pg["wires"] or "[]")
        if els or ws:
            sch_page_count += 1
        total_wire_count += len(ws)
        pg_id, pg_name = int(pg["id"]), pg["name"] or ""

        for e in els:
            if e.get("type") in ("shape", "text_note", "cross_block"):
                continue
            uid = e.get("uid")
            pid = e.get("part_id")
            cid = e.get("connector_id")
            if not uid or not pid or pid not in parts:
                continue
            el_by_uid[uid] = (pg_id, pg_name, e)
            part_first_page.setdefault(pid, (pg_id, pg_name))
            part_el_uids[pid].append((pg_id, uid))
            pt = parts[pid]
            dv = devs.get(pt["device_id"], {})
            conn_pins = pins_by_conn.get(cid, [])
            ps = e.get("pins_shown")
            if isinstance(ps, str):
                try:
                    ps = json.loads(ps)
                except Exception:
                    ps = None

            variant = str(dv.get("symbol_variant") or "").strip().lower()
            if variant == "multipage":
                if not isinstance(ps, list) or len(ps) != 1:
                    add_issue(
                        "error", "MULTI_PIN_BLOCK", pg_id, pg_name, pt["name"],
                        f"多页符号 {pt['name']}({dv.get('name', '')}) 应按单点插头符号放置",
                        el_uids=[uid],
                    )
            elif variant in ("simple", "split") and isinstance(ps, list) and len(ps) == 1 and len(conn_pins) > 1:
                add_issue(
                    "error", "MULTI_PIN_BLOCK", pg_id, pg_name, pt["name"],
                    f"单体/分离器件 {pt['name']}({dv.get('name', '')}) 不应拆成单点放置，应按完整符号/插头放置",
                    el_uids=[uid],
                )

            shown = [pins[x] for x in ps if x in pins] if isinstance(ps, list) else conn_pins
            for pin in shown:
                pin_placements[(pid, pin["id"])].append((pg_id, pg_name, uid))

        # 收集本页导线端点、线段、end_conn / aux_base 宿主导线，用于判定悬空端头与几何接触连通
        hosted_points = defaultdict(list)
        page_wire_ends = []     # [(w_uid, (x, y))]
        page_wire_segs = []     # [(w_uid, (x1, y1), (x2, y2))]
        for w in ws:
            w_uid = str(w.get("uid") or "")
            ec = w.get("end_conn")
            pts = [p for p in (w.get("points") or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
            if isinstance(ec, dict):
                for side, target_uid in ec.items():
                    if not target_uid:
                        continue
                    pt = pts[0] if side == "a" and pts else (pts[-1] if side == "b" and pts else None)
                    if pt is not None:
                        hosted_points[str(target_uid)].append((float(pt[0]), float(pt[1])))
                    else:
                        hosted_points[str(target_uid)].append(None)
                    if w_uid:
                        union(("wire", pg_id, w_uid), ("wire", pg_id, str(target_uid)))
                        phys_union(("wire", pg_id, w_uid), ("wire", pg_id, str(target_uid)))
            ab = w.get("aux_base")
            if isinstance(ab, dict) and ab.get("uid"):
                pos = ab.get("pos")
                if isinstance(pos, (list, tuple)) and len(pos) >= 2:
                    hosted_points[str(ab["uid"])].append((float(pos[0]), float(pos[1])))
                else:
                    hosted_points[str(ab["uid"])].append(None)
                if w_uid:
                    union(("wire", pg_id, w_uid), ("wire", pg_id, str(ab["uid"])))
                    phys_union(("wire", pg_id, w_uid), ("wire", pg_id, str(ab["uid"])))
            if w_uid and pts:
                page_wire_ends.append((w_uid, (float(pts[0][0]), float(pts[0][1]))))
                if len(pts) >= 2:
                    page_wire_ends.append((w_uid, (float(pts[-1][0]), float(pts[-1][1]))))
                    for k in range(len(pts) - 1):
                        page_wire_segs.append((
                            w_uid,
                            (float(pts[k][0]), float(pts[k][1])),
                            (float(pts[k + 1][0]), float(pts[k + 1][1])),
                        ))

        def _pt_touches_other_wire(self_uid, pt):
            px, py = float(pt[0]), float(pt[1])
            for ouid, (ox, oy) in page_wire_ends:
                if ouid != self_uid and abs(px - ox) <= 4.0 and abs(py - oy) <= 4.0:
                    return ouid
            for ouid, (x1, y1), (x2, y2) in page_wire_segs:
                if ouid == self_uid:
                    continue
                dx, dy = x2 - x1, y2 - y1
                sq = dx * dx + dy * dy
                if sq <= 1e-6:
                    continue
                t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / sq))
                cx, cy = x1 + t * dx, y1 + t * dy
                if (px - cx) ** 2 + (py - cy) ** 2 <= 16.0:
                    return ouid
            return None

        for w in ws:
            desig = str(w.get("wire_designation") or "").strip()
            w_uid = str(w.get("uid") or "")
            ec = w.get("end_conn") if isinstance(w.get("end_conn"), dict) else {}
            w_pts = w.get("points") or []
            if desig:
                desig_page.setdefault(desig, (pg_id, pg_name))
                if w_uid:
                    desig_wires[desig].append((pg_id, w_uid))
                if w.get("color"):
                    desig_colors[desig].add(w["color"])
                raw_w = w.get("annot_width") or w.get("gauge")
                if raw_w is not None and str(raw_w).strip() != "":
                    try:
                        gw = round(float(raw_w), 3)
                        if gw > 0:
                            desig_gauges[desig].add(gw)
                    except (TypeError, ValueError):
                        pass
                bp = str(w.get("branch_parent") or "").strip()
                if bp:
                    desig_explicit_bp[desig].add(bp)
                if not bp and "/" in desig:
                    cand = desig.rsplit("/", 1)[0].strip()
                    if cand:
                        bp = cand
                if bp and bp != desig:
                    desig_parent.setdefault(desig, bp)
                    union(("net", desig), ("net", bp))
                if "CAN" in desig.upper():
                    can_nets.setdefault(desig.upper(), (pg_id, pg_name))
            xref = str(w.get("cross_ref") or "").strip()
            wire_node = ("wire", pg_id, w_uid) if w_uid else None
            if desig and wire_node is not None:
                union(wire_node, ("net", desig))
            if xref:
                if wire_node is not None:
                    union(wire_node, ("xref", xref))
                    phys_union(wire_node, ("xref", xref))
                if desig:
                    union(("net", desig), ("xref", xref))
                xref_dom = _net_voltage_domain(xref)
                if xref_dom and desig:
                    union(("net", desig), ("net", xref))
            # 跨接块连通：同名跨接块按点位（P1↔P1）跨页连通，若点位填了自定义跨接名则按跨接名连通
            has_cross_block = False
            for side in ("a", "b"):
                ep = w.get(side)
                if isinstance(ep, dict) and ep.get("el") and ep.get("pin") is not None:
                    blk = cross_blocks.get(str(ep["el"]))
                    if blk is not None:
                        has_cross_block = True
                        pin_key = str(ep["pin"])
                        blk_name = str(blk.get("name") or "跨接块").strip()
                        cb_key = f"{blk_name}.{pin_key}"
                        if wire_node is not None:
                            union(wire_node, ("xref", cb_key))
                            phys_union(wire_node, ("xref", cb_key))
                        if desig:
                            union(("net", desig), ("xref", cb_key))
                        pt_names = blk.get("point_names") or {}
                        custom = str(pt_names.get(pin_key) or "").strip()
                        if custom:
                            if wire_node is not None:
                                union(wire_node, ("xref", custom))
                                phys_union(wire_node, ("xref", custom))
                            if desig:
                                union(("net", desig), ("xref", custom))
            ep_nodes = []
            for side in ("a", "b"):
                ep = w.get(side)
                if isinstance(ep, dict) and ep.get("el") and ep.get("pin") is not None:
                    node = ("ep", ep["el"], ep["pin"])
                    connected_el_pins.add((ep["el"], ep["pin"]))
                    ep_nodes.append(node)
                    if wire_node is not None:
                        union(node, wire_node)
                        phys_union(node, wire_node)
                        # 端子排同节上下层、柜子/插头同引脚跨页直通，物理上视为同一电气节点
                        el_info = el_by_uid.get(ep["el"])
                        if el_info is not None:
                            e_dict = el_info[2]
                            pt_dict = parts.get(e_dict.get("part_id"), {})
                            dv_dict = devs.get(pt_dict.get("device_id"), {})
                            dcat = dv_dict.get("category") or ""
                            if dcat == "terminal" and e_dict.get("connector_id") is not None:
                                phys_union(node, ("term_pass", e_dict["part_id"], e_dict["connector_id"]))
                            elif dcat in ("cabinet", "plug") or pt_dict.get("kind") == "cabinet":
                                phys_union(node, ("pin_pass", e_dict["part_id"], ep["pin"]))
                    if desig:
                        union(node, ("net", desig))
                else:
                    # 检查自由端是否通过 end_conn / aux_base / cross_ref / 跨接块 / 其它导线端点接触接入
                    has_conn = bool(ec.get(side))
                    if side == "b" and w.get("aux_base"):
                        has_conn = True
                    if w.get("cross_ref") or w.get("cross_pair") or has_cross_block:
                        has_conn = True
                    end_pt = w_pts[0] if side == "a" and w_pts else (w_pts[-1] if side == "b" and w_pts else None)
                    if not has_conn and w_uid in hosted_points:
                        if end_pt is not None:
                            for hp in hosted_points[w_uid]:
                                if hp is None or (abs(hp[0] - float(end_pt[0])) <= 4.0 and abs(hp[1] - float(end_pt[1])) <= 4.0):
                                    has_conn = True
                                    break
                        else:
                            has_conn = True
                    if not has_conn and end_pt is not None and w_uid:
                        other_uid = _pt_touches_other_wire(w_uid, end_pt)
                        if other_uid is not None:
                            has_conn = True
                            union(wire_node, ("wire", pg_id, other_uid))
                            phys_union(wire_node, ("wire", pg_id, other_uid))
                    if not has_conn and not w.get("aux_connect"):
                        pts_arg = [(float(end_pt[0]), float(end_pt[1]))] if isinstance(end_pt, (list, tuple)) and len(end_pt) >= 2 else None
                        add_issue(
                            "error", "DANGLING_WIRE_END", pg_id, pg_name,
                            desig or w_uid[:6],
                            f"导线 {desig or w_uid[:6]} 的 {side.upper()} 端悬空未真正连通（缺少引脚或有效 T 接标记）",
                            wire_uids=[w_uid] if w_uid else None,
                            points=pts_arg,
                        )
            if len(ep_nodes) == 2:
                union(ep_nodes[0], ep_nodes[1])

    # Rule 2: 非端子类器件同一引脚重复放置
    for (pid, pin_id), locs in pin_placements.items():
        pt = parts.get(pid, {})
        dv = devs.get(pt.get("device_id"), {})
        if dv.get("category") == "terminal":
            continue
        if len(locs) > 1:
            pnum = pins.get(pin_id, {}).get("number")
            pg_names = "、".join(name for _, name, _ in locs)
            first_pg = locs[0][0]
            add_issue(
                "error", "DUP_NON_TERMINAL_PIN", first_pg, locs[0][1],
                f"{pt.get('name')}.{pnum}",
                f"引脚 {pnum} 重复放置于：{pg_names}",
                pin_ids=[(u, pin_id) for pg, _, u in locs if pg == first_pg],
            )

    # Rule 3 + 收集网络角色与负载回路
    for uid, (pg_id, pg_name, e) in el_by_uid.items():
        pid = e["part_id"]
        cid = e.get("connector_id")
        pt = parts[pid]
        dv = devs.get(pt["device_id"], {})
        dname, dcat = dv.get("name", ""), dv.get("category", "")
        conn_pins = pins_by_conn.get(cid, [])
        ps = e.get("pins_shown")
        if isinstance(ps, str):
            try:
                ps = json.loads(ps)
            except Exception:
                ps = None
        shown = [pins[x] for x in ps if x in pins] if isinstance(ps, list) else conn_pins

        for pin in shown:
            role = _classify_pin(dname, dcat, pin)
            if (uid, pin["id"]) not in connected_el_pins:
                if role != "NC" and pin.get("description") != "常闭" and len(conn_pins) < 8:
                    pnum = pin.get("number") or "(单脚)"
                    add_issue(
                        "error", "UNCONNECTED_DISCRETE_PIN", pg_id, pg_name,
                        f"{pt['name']}.{pnum}",
                        f"{pt['name']} 引脚 {pnum} 未连接导线",
                        el_uids=[uid],
                        pin_ids=[(uid, pin["id"])],
                    )
                continue
            part_connected_roles[pid].add(role)
            root = find(("ep", uid, pin["id"]))
            lbl = f"{pt['name']}.{pin.get('number')}"
            net_pin_roles[root].add((role, lbl))
            net_pin_locs[root].append((role, lbl, pg_id, pg_name, uid, pin["id"], dcat))
            net_first_page.setdefault(root, (pg_id, pg_name))
            load_pin_nets[(pid, cid)][str(pin.get("number") or "")] = root
            load_page.setdefault((pid, cid), (pg_id, pg_name))
            load_el_uids[(pid, cid)].append(uid)

    for key in list(parent.keys()):
        if key[0] == "net":
            net_desigs[find(key)].add(key[1])

    # Rule 4, 5, 6: 网络级检查
    for root, role_items in net_pin_roles.items():
        roles = {r for r, _ in role_items}
        desigs = net_desigs.get(root, set())
        domains = {_net_voltage_domain(d) for d in desigs} - {None}
        pg_id, pg_name = net_first_page.get(root, (None, ""))
        net_label = "/".join(sorted(desigs)) or "(未命名网络)"

        locs = net_pin_locs.get(root, [])
        net_w_uids = [wu for d in desigs for p_id, wu in desig_wires.get(d, []) if p_id == pg_id]

        has_pos = bool(roles & {"PWR_24V", "PWR_12V", "PWR_5V", "PWR_POS"})
        has_gnd = "GND" in roles or "GND" in domains
        if has_pos and has_gnd:
            short_pins = [(u, pid_) for r_, _, p_id, _, u, pid_, _ in locs
                          if p_id == pg_id and r_ in ("PWR_24V", "PWR_12V", "PWR_5V", "PWR_POS", "GND")]
            add_issue(
                "error", "POWER_GROUND_SHORT", pg_id, pg_name, net_label,
                f"网络 {net_label} 同时连接正电源与地线",
                pin_ids=short_pins,
                wire_uids=net_w_uids if not short_pins else None,
            )

        v_map = defaultdict(list)
        for r_, lbl_, p_id, p_nm, u, pid_, dcat_ in locs:
            if r_ == "PWR_24V":
                v_map["24V"].append((lbl_, p_id, p_nm, u, pid_, dcat_))
            elif r_ == "PWR_12V":
                v_map["12V"].append((lbl_, p_id, p_nm, u, pid_, dcat_))
            elif r_ == "PWR_5V":
                v_map["5V"].append((lbl_, p_id, p_nm, u, pid_, dcat_))
            elif r_ == "AC_220V":
                v_map["220VAC"].append((lbl_, p_id, p_nm, u, pid_, dcat_))
        if "24V" in domains:
            v_map.setdefault("24V", [])
        if "12V" in domains:
            v_map.setdefault("12V", [])
        if "5V" in domains:
            v_map.setdefault("5V", [])
        if "AC_220V" in domains:
            v_map.setdefault("220VAC", [])
        if len(v_map) > 1:
            parts_desc = []
            for vk in sorted(v_map.keys()):
                pin_names = list(dict.fromkeys(x[0] for x in v_map[vk]))[:4]
                parts_desc.append(f"{vk}({', '.join(pin_names)})" if pin_names else vk)
            all_v_locs = [x for lst in v_map.values() for x in lst]
            # 优先定位到非电源器件（控制器/负载等元件引脚），电源本身一般不会错；多插头/多页时支持逐个切换定位
            non_pwr_locs = [x for x in all_v_locs if x[5] != "power"]
            focus_locs = non_pwr_locs or all_v_locs
            loc_entries = []
            seen_loc = set()
            for lbl_, p_id, p_nm, u, pid_, _ in focus_locs:
                k_loc = (p_id, u, pid_)
                if k_loc in seen_loc:
                    continue
                seen_loc.add(k_loc)
                loc_entries.append({
                    "page_id": p_id,
                    "page_name": p_nm,
                    "label": lbl_,
                    "pin_ids": [(u, pid_)],
                    "el_uids": [u],
                    "wire_uids": [],
                    "points": [],
                })
            if loc_entries:
                target_pg = loc_entries[0]["page_id"]
                target_pg_name = loc_entries[0]["page_name"]
                first_pins = loc_entries[0]["pin_ids"]
                target_lbl = "、".join(e["label"] for e in loc_entries[:3]) + ("…" if len(loc_entries) > 3 else "")
            else:
                target_pg, target_pg_name = pg_id, pg_name
                first_pins = []
                target_lbl = net_label
            v_wires = [wu for d in desigs for p_id, wu in desig_wires.get(d, []) if p_id == target_pg]
            add_issue(
                "error", "VOLTAGE_DOMAIN_CONFLICT", target_pg, target_pg_name, target_lbl,
                f"网络 {net_label} 混接不同电压域：{' / '.join(parts_desc)}",
                pin_ids=first_pins,
                wire_uids=v_wires if not first_pins else None,
                locations=loc_entries,
            )

        if "CANH" in roles and "CANL" in roles:
            can_pins = [(u, pid_) for r_, _, p_id, _, u, pid_, _ in locs if p_id == pg_id and r_ in ("CANH", "CANL")]
            add_issue(
                "error", "CAN_POLARITY_MISMATCH", pg_id, pg_name, net_label,
                f"网络 {net_label} 将 CANH 与 CANL 引脚短接",
                pin_ids=can_pins,
            )
        for d in sorted(desigs):
            du = d.upper()
            dw = [wu for p_id, wu in desig_wires.get(d, []) if p_id == pg_id]
            if "CAN" in du and du.endswith("H") and "CANL" in roles:
                cp = [(u, pid_) for r_, _, p_id, _, u, pid_, _ in locs if p_id == pg_id and r_ == "CANL"]
                add_issue("error", "CAN_POLARITY_MISMATCH", pg_id, pg_name, d, f"线号 {d} 误接到 CANL 引脚",
                          pin_ids=cp, wire_uids=dw)
            if "CAN" in du and du.endswith("L") and "CANH" in roles:
                cp = [(u, pid_) for r_, _, p_id, _, u, pid_, _ in locs if p_id == pg_id and r_ == "CANH"]
                add_issue("error", "CAN_POLARITY_MISMATCH", pg_id, pg_name, d, f"线号 {d} 误接到 CANH 引脚",
                          pin_ids=cp, wire_uids=dw)

    for cn, (pg_id, pg_name) in sorted(can_nets.items()):
        if cn.endswith("H") and (cn[:-1] + "L") not in can_nets:
            add_issue("error", "CAN_POLARITY_MISMATCH", pg_id, pg_name, cn, f"存在 {cn} 但缺少配对 {cn[:-1]}L")
        if cn.endswith("L") and (cn[:-1] + "H") not in can_nets:
            add_issue("error", "CAN_POLARITY_MISMATCH", pg_id, pg_name, cn, f"存在 {cn} 但缺少配对 {cn[:-1]}H")

    # Rule 7: 有源器件供电与地
    for pid, pt in parts.items():
        if not pt.get("device_id"):
            continue
        dv = devs.get(pt["device_id"], {})
        if dv.get("name") in _ACTIVE_DEVICE_NAMES:
            roles = part_connected_roles.get(pid, set())
            pg_id, pg_name = part_first_page.get(pid, (None, ""))
            p_uids = [u for p_id, u in part_el_uids.get(pid, []) if p_id == pg_id]
            if not (roles & {"PWR_24V", "PWR_12V", "PWR_5V", "PWR_POS"}):
                add_issue("error", "MISSING_POWER_OR_GND", pg_id, pg_name, pt["name"],
                          f"有源器件 {pt['name']}({dv['name']}) 缺少正电源引脚连接", el_uids=p_uids)
            if "GND" not in roles:
                add_issue("error", "MISSING_POWER_OR_GND", pg_id, pg_name, pt["name"],
                          f"有源器件 {pt['name']}({dv['name']}) 缺少 GND 接地引脚连接", el_uids=p_uids)

    # Rule 8: 2脚负载闭环
    for (pid, cid), pnets in load_pin_nets.items():
        pt = parts[pid]
        dv = devs.get(pt["device_id"], {})
        dname = dv.get("name", "")
        cplug = conns.get(cid, {}).get("plug_no", "")
        is_load = any(k in dname for k in _LOAD_KEYWORDS) or cplug == "线圈"
        if not is_load or len(pnets) != 2:
            continue
        pg_id, pg_name = load_page.get((pid, cid), (None, ""))
        l_uids = load_el_uids.get((pid, cid), [])
        roots = list(pnets.values())
        if roots[0] == roots[1]:
            add_issue("error", "OPEN_LOAD_CIRCUIT", pg_id, pg_name, pt["name"],
                      f"负载 {pt['name']} 两端被短接到同一网络", el_uids=l_uids)
            continue
        r_has_gnd = [
            ("GND" in {r for r, _ in net_pin_roles.get(rt, set())})
            or any("GND" in d.upper() for d in net_desigs.get(rt, set()))
            for rt in roots
        ]
        if not any(r_has_gnd):
            add_issue("error", "OPEN_LOAD_CIRCUIT", pg_id, pg_name, pt["name"],
                      f"负载 {pt['name']} 缺少 GND 回路", el_uids=l_uids)
        elif all(r_has_gnd):
            add_issue("error", "OPEN_LOAD_CIRCUIT", pg_id, pg_name, pt["name"],
                      f"负载 {pt['name']} 两端均接 GND，无驱动电压", el_uids=l_uids)

    # Rule 9: 同线号颜色冲突（Warning）
    for d, cols in sorted(desig_colors.items()):
        if len(cols) > 1:
            pg_id, pg_name = desig_page.get(d, (None, ""))
            dw = [wu for p_id, wu in desig_wires.get(d, []) if p_id == pg_id]
            add_issue("warning", "NET_COLOR_CONFLICT", pg_id, pg_name, d,
                      f"线号 {d} 存在多种颜色：{'、'.join(sorted(cols))}", wire_uids=dw)

    # Rule 10: 同线号线径冲突（Warning）
    for d, gs in sorted(desig_gauges.items()):
        if len(gs) > 1:
            pg_id, pg_name = desig_page.get(d, (None, ""))
            dw = [wu for p_id, wu in desig_wires.get(d, []) if p_id == pg_id]
            gtxt = " / ".join(f"{g:g}mm²" for g in sorted(gs))
            add_issue("warning", "NET_GAUGE_CONFLICT", pg_id, pg_name, d,
                      f"线号 {d} 在不同线段标注了不同线径：{gtxt}", wire_uids=dw)

    # Rule 11: 主线与子线线径关系校验（子线线径不得大于主线；末端叶子子线与主线同线径时给警告）
    parent_set = set(desig_parent.values())
    for child, parent_d in sorted(desig_parent.items()):
        c_gs = desig_gauges.get(child)
        p_gs = desig_gauges.get(parent_d)
        if not c_gs or not p_gs:
            continue
        c_max = max(c_gs)
        p_min = min(p_gs)
        pg_id, pg_name = desig_page.get(child, (None, ""))
        dw = [wu for p_id, wu in desig_wires.get(child, []) if p_id == pg_id]
        if c_max > p_min + 1e-6:
            add_issue(
                "error", "BRANCH_GAUGE_INVALID", pg_id, pg_name, child,
                f"子线 {child}（{c_max:g}mm²）线径大于主线 {parent_d}（{p_min:g}mm²）",
                wire_uids=dw,
            )
        elif abs(c_max - p_min) <= 1e-6 and child not in parent_set:
            add_issue(
                "warning", "BRANCH_GAUGE_INVALID", pg_id, pg_name, child,
                f"子线 {child}（{c_max:g}mm²）与主线 {parent_d}（{p_min:g}mm²）线径相同，无需拆分子线或请核对线径",
                wire_uids=dw,
            )

    # Rule 11b: 主线号与子线号匹配校验（前缀父线缺失 / 与实际所属主线不一致）
    all_desigs = set(desig_page.keys())
    for d in sorted(all_desigs):
        pg_id, pg_name = desig_page.get(d, (None, ""))
        dw = [wu for p_id, wu in desig_wires.get(d, []) if p_id == pg_id]
        prefix_p = d.rsplit("/", 1)[0].strip() if "/" in d else ""
        bps = sorted(desig_explicit_bp.get(d) or ())
        reported_mismatch = False
        for bp in bps:
            if prefix_p and bp != prefix_p:
                add_issue(
                    "error", "BRANCH_PARENT_MISMATCH", pg_id, pg_name, d,
                    f"子线号 {d} 的前缀父线（{prefix_p}）与实际所属主线（{bp}）不一致，请删除并重新标注",
                    wire_uids=dw,
                )
                reported_mismatch = True
            elif bp not in all_desigs:
                add_issue(
                    "error", "BRANCH_PARENT_MISMATCH", pg_id, pg_name, d,
                    f"子线号 {d} 所属主线号 {bp} 在工程中不存在，请补标主线号或删除该子线号",
                    wire_uids=dw,
                )
                reported_mismatch = True
        if not reported_mismatch and prefix_p and prefix_p not in all_desigs:
            add_issue(
                "error", "BRANCH_PARENT_MISMATCH", pg_id, pg_name, d,
                f"子线号 {d} 对应的主线号 {prefix_p} 在工程中不存在，请补标主线号或删除该子线号",
                wire_uids=dw,
            )

    # Rule 11c: 不相连导线同名冲突校验（同一线号标注在 2 处及以上互不相连的导线上）
    page_name_by_id = {int(pg["id"]): (pg["name"] or "") for pg in pages}
    for d, wlist in sorted(desig_wires.items()):
        if len(wlist) < 2:
            continue
        comps = defaultdict(list)
        for p_id, wu in wlist:
            comps[phys_find(("wire", p_id, wu))].append((p_id, wu))
        if len(comps) >= 2:
            comp_pages = []
            locs = []
            for items_c in comps.values():
                first_pid = items_c[0][0]
                first_pname = page_name_by_id.get(first_pid, "")
                if first_pname and first_pname not in comp_pages:
                    comp_pages.append(first_pname)
                locs.append({
                    "page_id": first_pid,
                    "page_name": first_pname,
                    "el_uids": [],
                    "pin_ids": [],
                    "wire_uids": [wu for p_id, wu in items_c if p_id == first_pid],
                    "points": [],
                })
            first_loc = locs[0]
            pg_summary = " / ".join(comp_pages[:4]) + ("…" if len(comp_pages) > 4 else "")
            add_issue(
                "error", "DISCONNECTED_SAME_WIRE_NAME",
                first_loc["page_id"], first_loc["page_name"], d,
                f"线号 {d} 标注在 {len(comps)} 处互不相连的导线上（{pg_summary}），请修改其中一个线号或补充跨接",
                wire_uids=first_loc["wire_uids"],
                locations=locs,
            )

    # Rule 12: 连通网络完全缺少线号 / CAN 总线仅连单点
    for root, role_items in net_pin_roles.items():
        desigs = net_desigs.get(root, set())
        pg_id, pg_name = net_first_page.get(root, (None, ""))
        locs = net_pin_locs.get(root, [])
        if not desigs and len(role_items) >= 2:
            sample = " ↔ ".join(lbl for _, lbl in sorted(role_items)[:2])
            p_ids = [(u, pid_) for _, _, p_id, _, u, pid_, _ in locs if p_id == pg_id]
            add_issue("warning", "UNNAMED_NET", pg_id, pg_name, sample,
                      f"连通网络（{sample}）未标注任何线号", pin_ids=p_ids)
        if any("CAN" in d.upper() for d in desigs) and len(role_items) < 2:
            lbl = "/".join(sorted(desigs))
            p_ids = [(u, pid_) for _, _, p_id, _, u, pid_, _ in locs if p_id == pg_id]
            add_issue("warning", "SINGLE_NODE_BUS", pg_id, pg_name, lbl,
                      f"CAN 总线 {lbl} 全工程仅连接了 {len(role_items)} 个引脚，请检查是否漏接节点",
                      pin_ids=p_ids)

    stats = {
        "pages": sch_page_count,
        "parts": sum(1 for pt in parts.values() if pt.get("device_id")),
        "wires": total_wire_count,
        "errors": sum(1 for x in issues if x["severity"] == "error"),
        "warnings": sum(1 for x in issues if x["severity"] == "warning"),
    }
    return issues, stats


class ERCDialog(QDialog):
    """电气规则检查结果对话框：支持按级别筛选、重新检查、双击跳转图纸并红框标注故障位置。"""

    def __init__(self, db, parent=None, *, on_jump_page=None, on_jump_issue=None, on_clear_highlight=None,
                 inspector=run_erc):
        super().__init__(parent)
        self._inspector = inspector
        self._db = db
        self._on_jump_page = on_jump_page
        self._on_jump_issue = on_jump_issue
        self._on_clear_highlight = on_clear_highlight
        self._issues = []
        self._stats = {}
        self._loc_cursor = {}  # id(issue) -> next location index for multi-location cycling

        self.setWindowTitle(i18n.tr("电气规则检查"))
        self.resize(820, 500)

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.lbl_summary = QLabel()
        top.addWidget(self.lbl_summary, 1)
        self.chk_err = QCheckBox(i18n.tr("显示错误"))
        self.chk_err.setChecked(True)
        self.chk_warn = QCheckBox(i18n.tr("显示警告"))
        self.chk_warn.setChecked(True)
        self.chk_err.toggled.connect(self._render_rows)
        self.chk_warn.toggled.connect(self._render_rows)
        top.addWidget(self.chk_err)
        top.addWidget(self.chk_warn)
        self.btn_recheck = QPushButton(i18n.tr("重新检查"))
        self.btn_recheck.clicked.connect(self.refresh)
        top.addWidget(self.btn_recheck)
        lay.addLayout(top)

        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setHeaderLabels([
            i18n.tr("级别"), i18n.tr("规则"), i18n.tr("图纸"), i18n.tr("对象"), i18n.tr("说明"),
        ])
        hdr = self.tree.header()
        # 各列均可手动拖动调整宽度/顺序；说明列按内容撑开，超出窗口时出现底部横向滚动条
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(False)
        hdr.setSectionsMovable(False)
        hdr.setMinimumSectionSize(48)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.tree.setWordWrap(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree.itemDoubleClicked.connect(self._jump_selected)
        lay.addWidget(self.tree, 1)

        bottom = QHBoxLayout()
        self.btn_jump = QPushButton(i18n.tr("定位到图纸"))
        self.btn_jump.clicked.connect(self._jump_selected)
        bottom.addWidget(self.btn_jump)
        bottom.addStretch(1)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(self.accept)
        bottom.addWidget(btns)
        lay.addLayout(bottom)

        self.refresh()

    def refresh(self):
        self._issues, self._stats = self._inspector(self._db)
        st = self._stats
        if st["errors"] == 0 and st["warnings"] == 0:
            self.lbl_summary.setText(i18n.trf(
                "检查通过：共 {pages} 页原理图、{parts} 个零部件、{wires} 段导线，未发现电气规则问题。",
                pages=st["pages"], parts=st["parts"], wires=st["wires"],
            ))
            theme.set_text_tone(self.lbl_summary, "success")
        else:
            self.lbl_summary.setText(i18n.trf(
                "共检查 {pages} 页原理图、{parts} 个零部件、{wires} 段导线 · 错误 {errors} 项 · 警告 {warnings} 项",
                pages=st["pages"], parts=st["parts"], wires=st["wires"],
                errors=st["errors"], warnings=st["warnings"],
            ))
            theme.set_text_tone(self.lbl_summary, "error" if st["errors"] else "warning")
        self._render_rows()

    def _render_rows(self):
        self.tree.clear()
        self._loc_cursor.clear()
        show_err = self.chk_err.isChecked()
        show_warn = self.chk_warn.isChecked()
        pal = theme.palette(theme.current())
        err_brush = QBrush(QColor(theme.status_red()))
        warn_brush = QBrush(QColor(pal["warning"]))
        for item in self._issues:
            sev = item["severity"]
            if sev == "error" and not show_err:
                continue
            if sev == "warning" and not show_warn:
                continue
            sev_label = i18n.tr("错误") if sev == "error" else i18n.tr("警告")
            row = QTreeWidgetItem([
                sev_label,
                i18n.tr(item["rule_name"]),
                item["page_name"],
                item["target"],
                item["message"],
            ])
            row.setData(0, Qt.ItemDataRole.UserRole, item)
            row.setForeground(0, err_brush if sev == "error" else warn_brush)
            for col in range(5):
                row.setToolTip(col, item["message"])
            self.tree.addTopLevelItem(row)
        self.btn_jump.setEnabled(self.tree.topLevelItemCount() > 0)
        self._fit_columns()

    def _fit_columns(self):
        """按内容设置各列初始宽度（用户仍可拖动调整），说明列完整显示不截断。"""
        hdr = self.tree.header()
        for col in range(5):
            self.tree.resizeColumnToContents(col)
            hdr.resizeSection(col, hdr.sectionSize(col) + 18)
        hdr.resizeSection(4, max(hdr.sectionSize(4), 360))

    def _jump_selected(self, *_):
        cur = self.tree.currentItem()
        if cur is None:
            return
        issue = cur.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(issue, dict):
            return
        locs = issue.get("locations") or []
        target_issue = issue
        if len(locs) > 1:
            key = self.tree.indexOfTopLevelItem(cur)
            idx = self._loc_cursor.get(key, 0) % len(locs)
            self._loc_cursor[key] = (idx + 1) % len(locs)
            loc = locs[idx]
            target_issue = dict(issue)
            target_issue["page_id"] = loc["page_id"]
            target_issue["page_name"] = loc["page_name"]
            target_issue["pin_ids"] = loc.get("pin_ids") or []
            target_issue["el_uids"] = loc.get("el_uids") or []
            target_issue["wire_uids"] = loc.get("wire_uids") or []
            target_issue["points"] = loc.get("points") or []
            self.btn_jump.setText(i18n.trf(
                "定位到图纸 ({cur}/{total} · {label})",
                cur=idx + 1, total=len(locs), label=loc.get("label") or loc.get("page_name") or "",
            ))
        else:
            self.btn_jump.setText(i18n.tr("定位到图纸"))
        if self._on_jump_issue is not None:
            self._on_jump_issue(target_issue)
        elif self._on_jump_page is not None and target_issue.get("page_id") is not None:
            self._on_jump_page(target_issue["page_id"])

    def closeEvent(self, event):
        if self._on_clear_highlight is not None:
            try:
                self._on_clear_highlight()
            except Exception:
                pass
        super().closeEvent(event)
