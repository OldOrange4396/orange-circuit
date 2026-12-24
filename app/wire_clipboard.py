"""复制线束几何、参数和选中范围内的连接，避免引用原图的元件。"""
from copy import deepcopy
import uuid


def clone_wires(entries, dx, dy, create_net, *, element_ids=()):
    from .canvas import clear_wire_designation

    entry_ids = {entry["wire"].get("uid") for entry in entries if entry.get("wire")}
    valid = [entry for entry in entries if len(entry.get("points") or []) >= 2
             or (entry.get("points") and (wire := entry.get("wire") or {}).get("aux_base")
                 and wire["aux_base"].get("uid") in entry_ids
                 and (wire.get("a") or {}).get("el") in element_ids)]
    sources = [(entry, str((entry.get("wire") or {}).get("uid") or uuid.uuid4().hex))
               for entry in valid]
    uid_map = {source:uuid.uuid4().hex for _entry,source in sources}
    nets = {}
    break_groups = {}
    result = []
    def point(value):
        return [round(float(value[0])+dx, 1), round(float(value[1])+dy, 1)]
    for entry,original_uid in sources:
        data = deepcopy(entry.get("wire") or entry.get("props") or {})
        clear_wire_designation(data, restore_parent=False)
        data["uid"] = uid_map[original_uid]
        net_key = data.get("net_id")
        if net_key is None:net_key = ("unassigned",original_uid)
        if net_key not in nets:nets[net_key] = create_net()
        data["net_id"] = nets[net_key]
        for end in ("a", "b"):
            if (data.get(end) or {}).get("el") not in element_ids:
                data[end] = None
        points = entry["points"]
        # A zero-length auxiliary uses its sole point as the host anchor.
        if len(points) >= 2:
            points = points[int(bool(data.get("a"))):-1 if data.get("b") else None]
        data["points"] = [point(p) for p in points]
        data.pop("_geom",None)
        data.pop("pin_detached",None)
        if groups := data.get("break_junction_ends"):
            data["break_junction_ends"] = {
                end: break_groups.setdefault(group, uuid.uuid4().hex) for end, group in groups.items()
            }
        data["locked"] = False
        links = {key:uid_map[str(value)] for key,value in (data.get("end_conn") or {}).items()
                 if str(value) in uid_map}
        if links:data["end_conn"] = links
        else:data.pop("end_conn",None)
        base = data.get("aux_base")
        if isinstance(base,dict) and str(base.get("uid")) in uid_map:
            base["uid"] = uid_map[str(base["uid"])]
            if base.get("pos"):base["pos"] = point(base["pos"])
        else:
            data.pop("aux_base",None)
            data.pop("aux_connect",None)
        if isinstance(data.get("break_marks"), list):
            data["break_marks"] = [point(p) for p in data["break_marks"]]
        if data.get("cross_ref_pos"):data["cross_ref_pos"] = point(data["cross_ref_pos"])
        result.append(data)
    return result
