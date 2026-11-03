"""无界面冒烟测试：验证数据层与画布核心逻辑。运行：python tests/smoke_test.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402

from app.db import Database  # noqa: E402
from app.canvas import compute_pin_layout, next_tag, ortho_route  # noqa: E402


class FakeItem:
    def __init__(self, tag):
        self.element = {"tag": tag}


db = Database()
db.seed_sample_devices()
assert len(db.list_devices("")) >= 6, "示例设备数量不对"

dev = db.get_device_full(db.list_devices("")[0]["id"])
assert dev and "connectors" in dev and "attachments" in dev

# 插头 / 引脚 CRUD（单体符号只允许 1 个插头，这里用多页分布设备测试多插头）
multi_id = db.create_device("controller", "测试控制器", symbol_variant="multipage")
cid = db.add_connector(multi_id, "TEST-1")
pid = db.add_pin(cid, "1", "A", "测试引脚")
db.update_pin(pid, name="B")
full = db.get_device_full(multi_id)
assert full["connectors"][-1]["pins"][0]["name"] == "B"
db.update_connector(cid, model="TEST-1X")
assert db.get_device_full(multi_id)["connectors"][-1]["model"] == "TEST-1X"
db.delete_pin(pid)
db.delete_connector(cid)
assert all(c["model"] != "TEST-1X" for c in db.get_device_full(multi_id)["connectors"])

# 设备更新 / 复制 / 删除
db.update_device(dev["id"], name="改名设备")
assert db.get_device_full(dev["id"])["name"] == "改名设备"
copy_id = db.copy_device(dev["id"])
assert db.get_device_full(copy_id)["name"].endswith("副本")
n_conns = len(db.get_device_full(copy_id)["connectors"])
db.delete_device(copy_id)
assert db.get_device_full(copy_id) is None

# 附件
aid = db.add_attachment(dev["id"], "manual.pdf", b"%PDF-fake")
fn, blob = db.get_attachment(aid)
assert fn == "manual.pdf" and blob == b"%PDF-fake"
db.delete_attachment(aid)

# 图纸结构
fid = db.create_folder("测试文件夹")
pgid = db.create_page(fid, "T1")
db.set_page_elements(pgid, [{"uid": "a", "device_id": dev["id"], "x": 0, "y": -100, "tag": "K1"}])
page = db.get_page(pgid)
assert page["elements"][0]["tag"] == "K1"
assert page["wires"] == []
db.set_page_wires(pgid, [{"uid": "w1", "a": {"el": "a", "pin": 1}, "b": {"el": "b", "pin": 2}}])
assert db.get_page(pgid)["wires"][0]["a"]["pin"] == 1
assert [p["name"] for p in db.list_pages_in(fid)] == ["T1"]

# 柜子：创建后自动生成图纸文件夹 + “零部件说明”子文件夹 + 默认页面 + 柜本体零部件
cab = db.create_cabinet("A 柜", "主控制柜", "主控柜", "防护等级=IP54\n插件=风机插件")
cab2 = db.create_cabinet("B 柜", "+AP2")
cabs = {c["id"]: c for c in db.list_cabinets()}
assert cab in cabs and cabs[cab]["code"] == "主控制柜"
folders = {f["id"]: f for f in db.list_folders()}
fid_cab = cabs[cab]["folder_id"]
assert folders[fid_cab]["kind"] == "cabinet" and folders[fid_cab]["name"] == "A 柜"
doc = cabs[cab]["doc_folder_id"]
assert folders[doc]["kind"] == "parts_doc" and folders[doc]["parent_id"] == fid_cab
assert db.list_pages_in(fid_cab), "创建柜子应自动生成图纸页面"
assert db.list_pages_in(doc), "零部件说明文件夹应有页面"
body = [p for p in db.list_project_parts(cabinet_id=cab) if p["kind"] == "cabinet"]
assert body and body[0]["link_cabinet_id"] == cab, "柜子本身应是一个零部件"
assert dict(db.get_cabinet_attrs(cabs[cab]))["防护等级"] == "IP54"

# 项目零部件：按柜子 + 柜内/柜外组织，同一设备型号可建多个实例
pid1 = db.create_project_part("主控制器", cab, "cabinet", device_id=dev["id"])
pid2 = db.create_project_part("主控制器备份", cab, "cabinet", device_id=dev["id"])
pid3 = db.create_project_part("回油压力传感器", cab, "field", device_id=dev["id"])
assert db.get_project_part(pid1)["part_number"] == dev["part_number"]
assert len(db.list_project_parts(cab, "field")) == 1
assert len(db.list_project_parts(search="主控制器")) == 2
part, dev_full = db.get_part_context(pid1)
assert part["name"] == "主控制器" and dev_full["id"] == dev["id"]

# 柜子引用柜子：B 柜可作为 A 柜的柜外零部件
link = db.create_project_part("B 柜", cab, "field", kind="cabinet", link_cabinet_id=cab2)
lp = db.get_project_part(link)
assert lp["kind"] == "cabinet" and lp["link_cabinet_name"] == "B 柜"
assert lp["device_id"] is None

# 分界线：可多条、归属不同柜子，并能指定哪一侧为柜内
d1 = db.add_page_divider(pgid, cab, "上进", 40.0, "top")
d2 = db.add_page_divider(pgid, cab2, "下出", 78.0, "bottom")
divs = db.list_page_dividers(pgid)
assert len(divs) == 2 and divs[0]["cabinet_name"] == "A 柜" and divs[1]["y_pct"] == 78.0
assert divs[0]["inside_side"] == "top" and divs[1]["inside_side"] == "bottom"
db.update_page_divider(d1, y_pct=42.0, inside_side="bottom")
assert db.list_page_dividers(pgid)[0]["y_pct"] == 42.0
assert db.list_page_dividers(pgid)[0]["inside_side"] == "bottom"
db.delete_page_divider(d2)
assert len(db.list_page_dividers(pgid)) == 1

# 网络：并线共享 net_id，删除网络会同时清理引用它的线段
nid = db.create_net("L+ 24V", pgid)
db.rename_net(nid, "24V+")
assert db.get_net(nid)["name"] == "24V+"
db.set_page_wires(pgid, [{"uid": "w1", "net_id": nid,
                          "a": {"el": "a", "pin": 1}, "b": {"el": "b", "pin": 2}}])
db.delete_net(nid)
assert db.get_page(pgid)["wires"] == []

# 删除柜子：连带清理其零部件、柜本体引用、分界线与图纸文件夹
db.delete_cabinet(cab)
assert db.get_cabinet(cab) is None
assert db.get_project_part(pid1) is None and db.get_project_part(link) is None
assert db.get_project_part(pid3) is None
assert db.list_page_dividers(pgid) == []
assert fid_cab not in {f["id"] for f in db.list_folders()}
assert db.get_cabinet(cab2) is not None
db.delete_project_part(pid2)
assert db.get_project_part(pid2) is None

# 图框设置：分隔线默认关闭，可开启并持久化
cfg = db.get_frame_settings()
assert cfg["show_divider"] is False
cfg["show_divider"] = True
db.save_frame_settings(cfg)
assert db.get_frame_settings()["show_divider"] is True
try:
    db.delete_folder(fid)
    raise AssertionError("非空文件夹应禁止删除")
except ValueError:
    db.delete_page(pgid)
    db.delete_folder(fid)

# 工程另存（含旧格式元素，用于验证自动迁移）
fid2 = db.create_folder("兼容测试")
pg2 = db.create_page(fid2, "旧格式")
db.set_page_elements(pg2, [{"uid": "old", "device_id": dev["id"],
                            "x": 0, "y": 0, "tag": "K9"}])
tmp = os.path.join(tempfile.mkdtemp(), "t.ocdb")
db.save_as(tmp)
db2 = Database(tmp)
assert len(db2.list_devices("")) == len(db.list_devices(""))
# 旧工程兼容：页面元素里的 device_id 会自动迁移为项目零部件引用
mig = db2.get_page(pg2)["elements"][0]
assert mig.get("part_id") and db2.get_project_part(mig["part_id"]) is not None

# 符号布局与位号
w, h, pts = compute_pin_layout(dev)
assert w > 0 and h > 0 and len(pts) >= 2
assert next_tag([], "relay") == "K1"
assert next_tag([FakeItem("K3")], "relay") == "K4"
assert next_tag([FakeItem("KM1")], "contactor") == "KM2"

# 正交走线：两端出线 + 垂直干线，至少 4 个路径元素
path = ortho_route(QPointF(0, 0), -1, QPointF(200, 100), 1)
assert path.elementCount() >= 4

print("smoke test OK")
