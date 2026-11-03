# 规格：元件列表新增列 + 导线交互 7 项修复（第二轮）

## 1. 目标与范围

在 `d:\laojuzhitu`（Orange Circuit，PySide6 电气原理图软件）中完成用户第二轮提出的 7 项需求：

| # | 需求原文要点 | 归属文件 |
|---|---|---|
| R1 | 元件列表在第二列插入「零部件名称」 | `app/main_window.py` |
| R2 | 元件列表底部横向滑条用滚轮滚动速度更慢 | `app/main_window.py` |
| R3 | 画线连到其他线束形成连接点后撤销，线消失但连接点残留 | `app/canvas.py` + `app/main_window.py` |
| R4 | 拉线与其它线平行时误报红色重叠警告，只有真正重叠才报警 | `app/canvas.py` |
| R5 | 无法画直线：直线中途点在绘制过程中被立即判无效 | `app/canvas.py` |
| R6 | 拖动有交点的导线时，交点要实时跟随（现在是松手后才跟随） | `app/canvas.py` |
| R7 | 已生成的直线，首尾端点只允许沿该线轴向延长，不允许拉成折线 | `app/canvas.py` |

不在范围内：第一轮已完成的设置项（点位左边距 / 层级缩进）、设备库、PDF 导出等。

---

## 2. R1 — 元件列表新增「零部件名称」列

### 现状
`app/main_window.py`：

- L1808 `self.device_list.setHeaderLabels(["名称", "型号", "插头型号", "说明"])` → 4 列。
- L3925 零部件行 `QTreeWidgetItem([p["name"], model, "", remark])`（列1=型号）。
- L4034 / L4060 插头行 `QTreeWidgetItem([f"插头{plug_no}", "", plug_models, "…"])`。
- L3677 柜子行、L3669/L3748 空提示行、L3727 未分配柜子行、L4104 `_new_group_item` 均为 4 列。
- 列宽持久化：L3755-3764 按 `self._device_cols` 数字列宽；L3858 `_save_device_cols` 写入 `ui/device_cols`。

### 决策（新列顺序）
`名称 | 零部件名称 | 型号 | 插头型号 | 说明`
即：0=名称，1=零部件名称，2=零部件型号，3=插头型号（零件端/线束端），4=说明。

### 改动
1. L1808 列标题改为：
```python
self.device_list.setHeaderLabels(["名称", "零部件名称", "型号", "插头型号", "说明"])
```
2. `_add_part_node`（L3925）：零部件行的「名称」与「零部件名称」两者都填 `p["name"]`：
```python
item = QTreeWidgetItem([p["name"], p["name"], model, "", remark])
```
   注释同步改为「第三列仅显示零部件型号；第四列（插头型号）留给插头节点」。
3. `_add_connector_children` 中两处插头行（L4034、L4060）把第二列填为所属零部件名称 `part["name"]`，型号列留空：
```python
ci = QTreeWidgetItem([f"插头{plug_no}", part["name"], "", plug_models, "拖到图纸单独放置"])
gi = QTreeWidgetItem([f"插头{plug_no}", part["name"], "", plug_models, "拖动下方点位"])
```
4. 其余 4 列构造点补足为 5 列：
   - L3669 / L3748 空提示行 → `[... , "", "", "", ""]`（首列文字 + 4 个空）
   - L3677 柜子行 → `[cab["name"], cab["name"], cab.get("code") or "", "", "柜子"]`
   - L3727 未分配柜子行 → `["未分配柜子", "", "", "", f"{len(orphans)} 个零部件"]`
   - `_new_group_item`（L4104）→ `QTreeWidgetItem([title, "", "", "", ""])`
   - L4016 / L4075 点位网格行 `QTreeWidgetItem([""])` 保持不变（`setFirstColumnSpanned(True)` + itemWidget，不参与列语义）。
5. 旧列宽兼容（L3755-3764）：仅当保存的列数与当前列数一致时才套用，否则重算：
```python
cols = self._device_cols
if not cols or len(cols) != self.device_list.columnCount():
    cols = None
```
   随后保持原有 `setColumnWidth` / `resizeColumnToContents`（上限 200）与 `_save_device_cols()` 兜底逻辑。这样旧工程保存的 4 列宽度不会错位。
6. 颜色遍历使用 `columnCount()`（L3958、L4042、L4067）无需改动。

### 验收
- 元件列表出现 5 列，标题为「名称/零部件名称/型号/插头型号/说明」。
- 零部件行：名称=零部件名，零部件名称=同名，型号=part_number（柜子引用为被引用柜名）。
- 插头行：零部件名称=所属零部件名，型号列为空，插头型号列为「零件端 / 线束端」型号。
- 从旧版本升级（`ui/device_cols` 存有 4 个值）时不报错、列宽不错位。

---

## 3. R2 — 横向滑条滚轮减速

### 现状
`_PartsTree`（`app/main_window.py` L460-517）继承 `QTreeWidget`，未处理滚轮；底部横向滑条由 Qt 默认按 `singleStep × wheelScrollLines` 步进（每格约 40-60px），用户觉得过快。

### 决策
对横向滑条单独限速，不影响纵向浏览（纵向滚轮仍走原生行为）。

### 改动
1. `_PartsTree.__init__`（L468-472）末尾增加：
```python
self._hstep = 16                     # 滚轮一格的水平步长（像素）
bar = self.horizontalScrollBar()
bar.setSingleStep(8)                 # 拖动箭头/原生滚动的步长
bar.installEventFilter(self)         # 拦截滑条自身的滚轮事件
```
2. 在 `_PartsTree` 中重写事件过滤与滚轮：
```python
def eventFilter(self, obj, ev):
    """横向滑条上的滚轮：按固定小步长滚动，降低默认速度。"""
    if obj is self.horizontalScrollBar() and ev.type() == QEvent.Type.Wheel:
        d = ev.angleDelta().y() or ev.angleDelta().x()
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() - int(d / 120.0 * self._hstep))
        return True
    return super().eventFilter(obj, ev)

def wheelEvent(self, ev):
    """Shift+滚轮 = 缓慢横向滚动（每格 16px）；其余保持原生纵向滚动。"""
    if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier:
        d = ev.angleDelta().y() or ev.angleDelta().x()
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() - int(d / 120.0 * self._hstep))
        ev.accept()
        return
    super().wheelEvent(ev)
```
3. 导入 `QEvent`：`app/main_window.py` L5-7 的 `from PySide6.QtCore import (...)` 列表中加入 `QEvent`。

（`scrollContentsBy` 已会调用 `_fit_grid_rows()`，滚动后网格行位置自动跟随。）

### 验收
- 鼠标悬停在底部横向滑条上滚轮：每格水平位移约 16px（原为数十像素），可停在任意中间位置。
- Shift+滚轮在列表区域：同样以小步长横向滚动。
- 普通滚轮 / 上下键 / 拖动滑条功能不变。

---

## 4. R3 — 撤销「添加导线」后连接点残留

### 根因
`SchematicScene.add_wire`（`app/canvas.py` L4220-4311 区间）在落线后调用 `normalize_junctions()`，该流程会把被 T 接的既有导线在连接点处**拆成两根**（`_split_wire_at`），并可能合并共线线段。撤销记录只有：
```python
self.undo_callback({"op": "add_wire", "uid": w.wire["uid"], "wire_dict": deepcopy(w.wire)})
```
`MainWindow._apply_undo`（`app/main_window.py` L2933-2937）撤销时只按 uid 删除新线，被拆开的两根旧线仍然端点重合，`_draw_junction_dots` 照旧画出实心连接点 → 残留。

### 决策
撤销/重做「添加导线」改为**导线集合快照恢复**，彻底消除拆分/合并副作用（不只是补一次 `normalize_junctions`）。

### 改动
1. `app/canvas.py` `SchematicScene` 新增方法（放在 `serialize_wires` 附近）：
```python
def restore_wires(self, wire_dicts):
    """用给定导线字典整体替换画布上的所有导线（撤销/重做用，不做连接点重整）。"""
    for it in list(self.items()):
        if isinstance(it, WireItem):
            self.removeItem(it)
    for wd in wire_dicts or []:
        self.addWire_from_dict(_copy.deepcopy(wd))
    self.invalidate_wire_crossings()
    self.update()
    self.mark_dirty()
```
2. `add_wire`：
   - 方法体最前（任何几何改动之前）记录 `before = self.serialize_wires()`；
   - 原 `undo_callback({...})` 改为携带快照：
```python
self.undo_callback({"op": "add_wire", "uid": w.wire["uid"],
                    "wire_dict": _copy.deepcopy(w.wire),
                    "before": before,
                    "after": self.serialize_wires()})
```
3. `MainWindow._apply_undo`（L2933-2937）改为：
```python
elif op == "add_wire":
    if rec.get("before") is not None:
        self.scene.restore_wires(rec["before"] if not reverse else rec["after"])
    elif not reverse:
        self._remove_wire_by_uid(rec["uid"])
    else:
        self.scene.addWire_from_dict(rec["wire_dict"])
```
   `elif` 分支保留旧工程/旧记录兼容。
4. `_remove_wire_by_uid` 不需要额外调用 `normalize_junctions()`（不再依赖它善后），保持现状即可。

### 验收
- 画一根线接到既有线束形成 T 型连接点（出现实心点）→ Ctrl+Z：新线消失，既有线恢复为一条完整导线，实心连接点消失；Ctrl+Y 重做后连接点重新出现。
- 撤销后再撤销（历史多条）不会破坏其它导线。
- 撤销后保存/重开图纸，连线上无多余折点。

---

## 5. R4 — 重叠红色警告的误报

### 现状
- `WireItem._polyline_overlaps(pa, pb, tol=0.6, min_len=1.0)`（L1726-1757）：判断两条折线是否在共享区间内重叠。
- 调用处 `_overlaps_with_others`（L2721-2736）与 `_pan_overlap`（L2738-2760）都传 `tol=1.5`、`min_len` 取默认 1.0。
- `tol=1.5` 表示坐标相差 1.5px 即算共线，`min_len=1.0` 表示重叠 1px 即报警 → 平行且相距 1-2px 的线、或十字交叉/端点相邻处的小区间会被误判为「重叠」，出现红色 DashDot 警告（`set_overlap_preview` / L4852-4859）。

### 决策
把「重叠」收紧为**坐标几乎完全一致且共享段有实际长度**：`tol=0.6`（与画线 0.6px 判定一致）、`min_len=4.0`。

### 改动
1. `_polyline_overlaps` 默认参数改为 `def _polyline_overlaps(self, pa, pb, tol=0.6, min_len=4.0)`。
2. 两处调用去掉 `tol=1.5` 显式传参（使用默认值），即：
   - `_overlaps_with_others`：`self._polyline_overlaps(path, other._points)`；
   - `_pan_overlap`：同样不再传 `tol=1.5`。
3. 判定保持原有语义（同一方向段、同坐标、区间交集长度 > `min_len`），不新增几何条件。

### 验收
- 把端点拖到与另一根线平行（两线间距 ≥ 10px，网格 10px）时**不出现**红色警告，可以正常落位。
- 真正的重叠（把一段线拖到另一根线同一坐标、共享长度 > 4px）仍出现红色警告并拒绝落位。

---

## 6. R5 — 恢复画直线能力

### 根因
`SchematicScene.mousePressEvent` 画线分支（L5123-5135）：
```python
sp = self._snap(pos)
if self._line_pts: anchor = self._line_pts[-1]
else: anchor = self._line_start["pos"] if self._line_start else None
if anchor is not None and (abs(sp.y() - anchor.y()) <= 0.6 or abs(sp.x() - anchor.x()) <= 0.6):
    self.update(); event.accept(); return     # ← 共线中途点被当场吞掉
self._line_pts.append(sp)
```
用户画直线时每次点击都与锚点共线 → 点击全部被忽略，线画不出来。用户要求的语义是「画完之后再把中途断点判为无效」，不是绘制过程中屏蔽。

### 决策
删除绘制期的共线屏蔽；共线冗余点由落线后的既有简化逻辑（`normalize_junctions` / `_simplify_point_list`）合并。

### 改动
`app/canvas.py` L5123-5135 的 `else:` 分支整体替换为：
```python
else:
    # 继续添加直角折点；共线的中途点先接受，落线后由简化逻辑合并
    self._line_pts.append(self._snap(pos))
```

### 验收
- 画一条水平直线（起点→中点→终点，三次点击同一直线）：可以正常落线；最终导线只有首尾两个折点（中间点被合并）。
- 画 L 形 / 多折线仍正常；Enter/双击/落到引脚或线上的收尾行为不变。

---

## 7. R6 — 拖动时交点实时跟随

### 根因
`SchematicScene.invalidate_wire_crossings`（L3658-3666）在导线几何变化时只把各 `WireItem` 的交叉缓存置脏并 `it.update()`，**没有刷新 scene 前景层**。连接点/交点图像绘制在 `drawForeground`（L4861）→ `_draw_junction_dots`（L5026-5055），只有 `normalize_junctions()`、松手 `release` 或整体 `self.update()` 时才重绘 → 拖动过程中连接点滞后。

### 改动
在 `invalidate_wire_crossings` 末尾补一次场景前景重绘：
```python
def invalidate_wire_crossings(self):
    self._pin_conn_cache = None
    for it in self.items():
        if isinstance(it, WireItem):
            it._crossings_dirty = True
            it.update()
        elif isinstance(it, CrossBlockItem):
            it.update()
    self.update()          # 前景层（连接点/交点标记）随拖动实时重绘
```

### 验收
- 拖动一根与其它线有交点/连接点的导线：连接点与交点标记在**拖动过程中**跟随移动，不再松手后才跳过去。
- 拖拽结束后的位置与拖动中一致；性能无明显卡顿（单页导线量常规规模）。

---

## 8. R7 — 直线端点仅允许轴向延长

### 现状
`WireItem._apply_endpoint_drag`（L2382-2420 起）：自由端点可向任意方向移动（吸附网格 / 吸到其它线端点或路径）。两顶点直线（`_straight_info(self._points)` 返回 `("h"/"v", coord, lo, hi, first_is_low)`，L4324-4334）被拉成折线，与用户要求冲突。

### 决策
**仅**当当前导线是「两顶点直线」且拖动的是首/尾自由端点时，锁定另一坐标（水平线锁 y、垂直线锁 x），使端点只能沿轴线延长/缩短；折线导线行为不变。

### 改动
在 `_apply_endpoint_drag` 内，吸附解析完成、构造 `cand` 之前插入轴向锁定：
```python
# 已生成的直线：首尾端点只允许沿该线轴向延长，不允许拉成折线
if len(self._points) == 2:
    info = self._straight_info(self._points)
    if info:
        _kind, _coord = info[0], info[1]
        if _kind == "h":
            sp.setY(_coord)
        elif _kind == "v":
            sp.setX(_coord)
```
位置：紧随 `if scene is not None: ... scene._end_snap = ...` 之后、`cand = []` 之前；`sp` 已是 `QPointF`，`setY/setX` 直接生效。轴向锁定后再走原有「候选路径 + `_overlaps_with_others`」检查，重叠拒绝逻辑不变。

### 验收
- 生成一条水平直线后拖动其左/右端点：只能在水平方向移动，不能拖出斜线/折线；拖动后仍是两个顶点。
- 生成一条竖直线同理（只能上下延长）。
- 折线导线（≥3 顶点）的端点仍可任意方向拖动（保持原功能）。

---

## 9. 验证步骤

1. 语法检查：
```
python -m py_compile app/main_window.py app/canvas.py
```
2. 冒烟测试：
```
python tests/smoke_test.py     # 期望输出 smoke test OK
```
3. 截图自检：
```
python main.py --screenshot d:\laojuzhitu\.tmp_shot.png
```
   删除临时截图（`DeleteFile`）后再交付。
4. 手工回归（逐条对应 R1-R7 的验收项）：新建/打开工程 → 画直线 → 拉平行线 → T 接后撤销 → 拖动交点线 → 拖动直线端点 → 滚轮横向滑动 → 检查 5 列表头与插头行第二列。

---

## 10. 风险与约束

- R1 改列会改变 `QTreeWidgetItem` 列数：任何新构造点都必须 5 列，否则后续列显示错位；已在本规格列出全部构造点（L3669/3677/3727/3748/3925/4034/4060/4104）。
- R3 快照恢复会把该时刻全部导线重建：需 `deepcopy`，且必须复用 `addWire_from_dict`（不走 `add_wire`），避免再次触发 `normalize_junctions` 与二次撤销记录。
- R4 收紧容差后，真实重叠的识别阈值变为 4px；网格 10px，正常操作不受影响。
- R7 只处理两顶点直线；不得影响 `_apply_seg_drag`（段中点拖动）与多选整体平移。
