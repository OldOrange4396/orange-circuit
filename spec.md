# 老橘图纸 · 第三轮 6 项需求 实施规格（Spec）

> 目标：按用户本轮 6 条反馈修复编辑器/图纸交互。
> 涉及文件：`app/main_window.py`、`app/canvas.py`、`app/symbol_editor.py`。

## 一、现状与结论

| # | 需求                               | 现状                                                                                          | 根因/改动点                                                            |
| - | -------------------------------- | ------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| 1 | 统一图形可选“当前插头/全部插头”                | 只有一个按钮，固定作用于当前插头分组（`symbol_editor._apply_to_group_pins`，\~L2627）                            | 按钮改为带下拉菜单；函数增加 `scope` 参数，“全部插头”遍历 `_pin_group_list()` 的所有分组      |
| 2 | 电控柜端子图标=方块+红点；选插头而非柜子            | 图标是竖长柜体（`_mode_icon` 的 `cabinet_term`，\~L3722）；对话框按“电控柜零部件”选择（`_terminal_parts("cabinet")`） | 重画图标；选择列表改为“电控柜下的插头”，放置队列只排队所选插头的引脚                               |
| 3 | 元件列表第二列：插头行留空                    | 插头/插头分组行第二列填了 `full.get("name")`（\~L6065、\~L6092）                                           | 两处第二列改为 `""`，零部件行不变                                               |
| 4 | 正交模式图标为“十”                       | 现有图标是横+竖折线带两点（`_mode_icon` 的 `ortho`，\~L3754）                                               | 改为一条横线 + 一条竖线组成的“十”                                               |
| 5 | 线标：线号只首次记录；线标在点击处生成；可再次生成；可选中可删除 | 线标固定画在最長段中点；每次标注都弹对话框；删除线标会清空该线线号                                                           | 标注信号带点击坐标；新增 `wire["annot_marks"]` 多线标存储；已有线号时直接生成线标不再弹框；删除只删该处线标 |
| 6 | 拖动点位后交点不在网格、右侧多出一个点              | 拖动单点位后辅助接线仍连旧基础点；基础点是导线投影，未网格化                                                              | 拖动单点位时重锚辅助接线到新导线的网格交点；拖离导线则删除该辅助接线；清理零长度/残留导线                     |

## 二、逐项规格

### 需求 1：统一图形范围可选（`app/symbol_editor.py`）

1. 工具条（\~L1459-1465）：

   * `b_apply = _tool_btn("apply", "统一图形：可统一当前插头或全部插头")`

   * 新建 `QMenu(b_apply)`，加入两个动作：

     * `统一当前插头` → `self._apply_to_group_pins("plug")`

     * `统一全部插头` → `self._apply_to_group_pins("all")`

   * `b_apply.setMenu(menu)`、`b_apply.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)`；
     `b_apply.clicked.connect(lambda: self._apply_to_group_pins("plug"))`（主按钮默认=当前插头）。

   * 若 `_tool_btn` 返回的不是 `QToolButton`，改用 `QToolButton` 并应用现有图标，保证可挂菜单。
2. `_apply_to_group_pins(self, scope="plug")`：

   * 目标引脚：

     * `plug`：`_current_pin_group()`（现状）；

     * `all`：`[item for _m, grp in self._pin_group_list() for item in grp]`。

   * 目标排除 `self._cur_key` 与不在 `_tab_data` 的键；数量为 0 时提示：“没有其他点位可统一”。

   * 确认框文案按范围区分，并显示目标插头数（`len(_pin_group_list())`）与点位数。

   * 同步字段沿用现状：`shapes / w / h / frame_x / frame_y / labels`；
     引脚属性沿用 `cur_base` 的 `color / lr_x / lr_y / show_label`；
     额外同步 `pin_radius`（若 `cur` 有）；`pin_id`、`label` 保留目标自己的。

   * 写回后 `self.scene.mark_dirty()`，提示“已统一到当前插头 N 个点位 / 全部插头 M 个点位”。

### 需求 2：电控柜端子放置（`app/main_window.py`）

1. `_mode_icon("cabinet_term")`（\~L3722）改为：

   ```
   p.setPen(_pen(1.5)); p.setBrush(Qt.BrushStyle.NoBrush)
   p.drawRect(QRectF(4.5, 7.0, 13.0, 9.0))
   p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor("#d32f2f"))
   p.drawEllipse(QPointF(11.0, 4.6), 2.2, 2.2)
   ```

   即“一个方块 + 顶部中央红点”，与端子排图标区分（无竖分隔线）。
2. 新增 `_cabinet_plug_parts(self)`：

   * 遍历 `db.list_project_parts()`，`_resolve_part` 得到设备；

   * 仅取 `dev.get("category") == "cabinet"` 的零部件；

   * 对其 `connectors` 每项产出：
     `{"id": (part_id, conn_id), "name": f"{p['name'] or '柜子'} · 插头 {plug_title}", "count": len(pins), "connector_id": conn_id}`；
     `plug_title` 用 `conn.get("plug_no") or conn.get("id")`。

   * 无结果时返回 `[]`。
3. `PLACE_TOOL_INFO["cabinet"]` 改为：
   `{"title": "电控柜端子放置", "label": "插头", "unit": "个点位", "empty": "请先在元件列表中新建带插头的电控柜。"}`
4. `_enter_terminal_tool`：

   * `kind == "cabinet"` 时用 `_cabinet_plug_parts()`，否则 `_terminal_parts(kind)`；

   * `dlg.part_id()` 可能是 `(part_id, conn_id)` 元组：

     ```
     sel = dlg.part_id()
     part_id, conn_id = sel if isinstance(sel, tuple) else (sel, None)
     ```

   * 后续已放置检测、候选队列在 `conn_id is not None` 时只处理该 connector：

     * 当前页 `_placed_keys_on_current()` 过滤 `cid0 == conn_id`；

     * 其他页元素过滤 `el.get("connector_id") == conn_id`；

     * 候选循环只遍历该 connector 的 pins。

   * 其余（排序、提示、退出、逐点放置）保持现状。
5. `TerminalPlaceDialog` 无需改结构；`id` 直接接收元组，显示文案用 `p["name"]`。

### 需求 3：元件列表第二列插头行留空（`app/main_window.py`）

`_add_connector_children`（\~L6000）两处：

* 非引脚级插头行（\~L6065）：`QTreeWidgetItem([plug_title, "", "", plug_models, "拖到图纸单独放置"])`

* 引脚级插头分组行（\~L6092）：`QTreeWidgetItem([plug_title, "", "", plug_models, "拖动下方点位"])`
  零部件行（`_add_part_node`，\~L5959）第二列仍为设备名称，不改。

### 需求 4：正交模式图标“十”（`app/main_window.py`）

`_mode_icon("ortho")`（\~L3754）替换为：

```
p.setPen(_pen(2.0)); p.setBrush(Qt.BrushStyle.NoBrush)
p.drawLine(QPointF(4.5, 11.0), QPointF(17.5, 11.0))
p.drawLine(QPointF(11.0, 4.5), QPointF(11.0, 17.5))
```

（无圆点、无箭头；选中时仍用红色重绘，逻辑不变。）

### 需求 5：线标（`app/canvas.py`、`app/main_window.py`）

数据模型：

* 导线字典新增可选字段 `annot_marks: [[x, y], ...]`（场景坐标，显式线标位置）。

* 存在该键 → 只在这些位置画线标（可以为空 = 不画）；

* 不存在该键 → 兼容旧数据/自动标注，仍按最长段中点画 1 个线标。

`app/canvas.py`：

1. 信号改为 `wire_annotate_requested = Signal(object, object)`（wire\_item, scene\_pos）。
2. 标注模式点击（\~L6862）：

   ```
   hit = self._wire_at(event.scenePos(), 10.0)
   if hit is not None:
       self.wire_annotate_requested.emit(hit, QPointF(event.scenePos()))
   ```
3. 双击线标（\~L7025）：`emit(it.owner, QPointF(it.mark_pos))`。
4. `WireAnnotItem`：新增 `self.mark_pos = QPointF()`，`update_geometry` 里记录 `mark_pos`；新增 `self.mark_index = None` 由同步函数写入。
5. `WireItem`：

   * `self._annot_items = []` 替代 `self._annot_item`。

   * `_drop_annot_mark()` 删除全部标注子图元并清空列表。

   * `_sync_annot_mark()` 重写：

     ```
     des = wire_designation
     if aux_base or not des: drop; return
     marks = self.wire.get("annot_marks")
     if isinstance(marks, list):
         positions = [QPointF(m[0], m[1]) for m in marks if 合法]
     else:
         mid = self._annotation_mid()
         positions = [mid] if mid else []
     ```

     按 positions 数量复用/新建 `WireAnnotItem`，逐个 `update_geometry`，设置 `mark_index = i`；
     多余项 `removeItem` + `setParentItem(None)` 后从列表移除。
6. 合并/拆分导线的标注字段复制处（\~L3318、\~L6079-6115）：

   * 合并：若任一方有 `annot_marks`，取并集（坐标相同去重）写入合并后的线。

   * 拆分：把原 `annot_marks` 按“落点在哪一段”分给各段（按段包围盒判断），至少保留一个。
7. `remove_selected`（\~L4961）线标删除分支改为：

   ```
   marks = [it for it in sel if isinstance(it, WireAnnotItem)]
   for mark in marks:
       owner = mark.owner
       if owner is None or owner.scene() is not self: continue
       lst = owner.wire.get("annot_marks")
       if isinstance(lst, list):
           idx = mark.mark_index
           if idx is None or idx >= len(lst):
               idx = _nearest_mark_index(lst, mark.mark_pos)
           if idx is not None: lst.pop(idx)
           owner.refresh()
       else:
           owner.wire["wire_designation"] = ""
           owner.wire["annot_color"] = ""
           owner.wire["annot_width"] = ""
           owner.refresh()
       changed = True
   ```

   删除线标不再清空线号（显式线标情形）；线号仍可通过双击导线修改。

`app/main_window.py`：

1. 连接保持 `self.scene.wire_annotate_requested.connect(self._annotate_wire_bundle)`（槽新增第二参数）。
2. `_annotate_wire_bundle(self, wire_item, scene_pos=None)` 重写分支：

   * 计算 `bundle` 与 `existing`（现状）。

   * **已有线号**：不弹对话框；把点击点投影到导线并网格化：

     ```
     p = wire_item.nearest_on_path(QPointF(scene_pos))
     orient = wire_item.segment_orientation_at(p)
     p = snap_free_axis(p, orient)   # 水平段取整 x，垂直段取整 y
     marks = wire_item.wire.setdefault("annot_marks", [])
     marks.append([round(p.x(),1), round(p.y(),1)])
     wire_item.refresh(); 保存 + undo("wire_annotate")；状态“已在该处生成线标”
     ```

   * **首次标注**：保留 `WirePropertiesDialog`（线号必填）；

     * 取消 → 直接返回；

     * `delete_requested` → 现状（清该线线号/颜色/线径）；

     * 接受 → 整束写入 `wire_designation/annot_color`，各线线径规则不变；
       被点击线 `annot_marks = [[点击投影点]]`；
       其余同束线 `annot_marks = []`（防止自动在中点再画一个线标）。

   * 保存、`invalidate_wire_crossings()`、`mark_dirty()`、`_push_undo`、状态提示保持现状。
3. `GRID` 若未导入则从 `canvas` 导入，用于点击点网格化。

验收：

* 首次用线标点线束 → 弹一次框；线标出现在鼠标点击处。

* 同一线在其他位置再点线标 → 不弹框，立即在点击处生成同样线号的线标。

* 双击导线修改线号 → 该线所有线标同步更新；双击线标同样进入修改框。

* 单击线标出现淡蓝选中框；Delete 只删除被选中的那一个线标。

* 自动标注保持旧行为（中线标），不受影响。

### 需求 6：拖动点位交点网格化 / 不多出点（`app/canvas.py`）

1. 新增 `CanvasScene._snap_wire_point(self, wire_item, pt)`：

   ```
   orient = wire_item.segment_orientation_at(pt)
   if orient == "h": return QPointF(round(pt.x()/GRID)*GRID, pt.y())
   if orient == "v": return QPointF(pt.x(), round(pt.y()/GRID)*GRID)
   return QPointF(round(pt.x()/GRID)*GRID, round(pt.y()/GRID)*GRID)
   ```

   （垂直于导线的坐标保持导线坐标，沿导线方向吸附到 10px 网格 → 交点必在网格上。）
2. 新增 `CanvasScene._reanchor_point_aux(self, device, tol=12.0)`：

   * 仅处理 `device.is_point`；

   * `uid = device.element.get("uid")`，取 `device.pin_points()[0]` 的场景点 `sp`；

   * 收集辅助接线：`WireItem` 且 `wire["aux_base"]` 且 `a.el == uid`；

   * `found = self._nearest_wire_point(sp, tol, exclude_el=uid)`：

     * 命中：`snap = self._snap_wire_point(found[1], found[0])`；
       对每条辅助接线：
       `wire["aux_base"] = {"uid": host.wire["uid"], "pos": [snap.x(), snap.y()]}`，
       `wire["points"] = [[snap.x(), snap.y()]]`，
       若宿主有 `net_id` 则同步；`w.refresh()`。

     * 未命中：删除这些辅助接线（`removeItem`），并把其 uid 记入删除集合，随后 `prune_aux_wires`；
       即拖离导线时断开，不再保留“连回旧基础点”的长线，避免残留交点。
3. 新增 `CanvasScene._prune_zero_length_wires(self)`：

   * 删除 `aux_base` 辅助接线中 `len(_points) < 2` 或首尾距离 `< 1.0` 的线；

   * 在 `finalize_device_move` 末尾调用，防止残留点。
4. `finalize_device_move(connect_new=True, device)`（\~L5504）：

   * 在“精确贴线”与 `auto_connect_pins` 之前插入：

     ```
     if isinstance(device, DeviceItem) and device.is_point:
         self._reanchor_point_aux(device)
     ```

   * 末尾 `normalize_junctions()` 之后调用 `_prune_zero_length_wires()`。
5. 保持 `place_device` 的“新增点位”路径不变（用户反馈新增正常），只修拖动路径。

验收：

* 在导线上放置点位 → 拖动（沿线/换一根线/拖到空白）：

  * 连接交点落在 10px 网格交叉点上；

  * 不出现右侧多余的点/残留交点；

  * 拖到空白处：辅助短线被移除，点位单独存在；

  * 拖到另一根线：只在落点处出现一个交点，并接入该线。

* 整插头/整件拖动行为不变（仍保留基础点逻辑）。

## 三、验证步骤

1. `python -m py_compile app/canvas.py app/main_window.py app/symbol_editor.py`（exit 0）。
2. `python tests/smoke_test.py`（exit 0）。
3. 离屏脚本（`QT_QPA_PLATFORM=offscreen`）：

   * 打开图形化点位编辑器，断言“统一图形”按钮带 2 个菜单动作；调用 `_apply_to_group_pins("all")` 后所有 `pin:*` 键的 `shapes` 一致。

   * 断言 `cabinet_term` 图标可生成（QPixmap 非空）且 `_cabinet_plug_parts()` 非空（用 `study/ceshi4.ocdb`）。

   * 构造 WireItem，断言 `annot_marks` 两个位置生成 2 个 `WireAnnotItem`；模拟删除一个后剩 1 个。

   * 构造单点位 + 辅助接线，调用 `_reanchor_point_aux`，断言 `aux_base.pos` 为网格坐标。
4. `python main.py --screenshot <临时 png>` 检查主工具栏 6 个改动后的图标外观。
5. 将工程 `study/ceshi4.ocdb` 拷贝一份做拖动点位截图核对（交点/多余点）。

## 四、兼容与风险

* `annot_marks` 为新增可选字段：旧工程无此键时仍按原“中点线标”显示；首次手动标注后才转为显式位置。

* 删除线标不再清空线号（仅显式线标情形）；旧数据（无 `annot_marks`）删除行为保持原样。

* 电控柜端子放置改为按插头选择，旧入口仍从同一按钮进入；`_terminal_parts` 保留给端子排使用。

* 单点位拖动改为重锚辅助接线，取代旧的“固定基础点”行为；整插头/整件拖动不受影响。

***

# 第四轮 5 项需求 实施规格（Spec）

> 目标：修复上一轮遗留问题，并完成线束图交互升级。
> 涉及文件：`app/canvas.py`、`app/main_window.py`、`app/harness_window.py`。
> 说明：本轮“需求 2”明确**推翻**上一轮“点位拖离导线就断开”的设计，以本轮规格为准。

## 一、现状与根因

| # | 需求                                      | 根因（已定位）                                                                                                                                                                                               | 改动点                                                                                     |
| - | --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| 1 | 插头拖入图纸后删除，左侧元件列表不刷新                     | `SchematicScene.remove_selected` 删除与被删元件相连的导线时写成 `w.wire.get("b", {}).get("el")`；辅助接线的 `b` 存的是 `None`，`.get` 抛 `AttributeError`，函数在 `elements_changed.emit()` 之前中断 → 列表不刷新（已用 `study/ceshi4.ocdb` 复现） | `app/canvas.py` `remove_selected` \~L5053-5058 改为 `(w.wire.get("b") or {})`；同类取值一并加固    |
| 2 | 点位放线上后连接点消失；拖动时连线存在，松手就停                | `_reanchor_point_aux` 松手时把基础点改成点位当前位置且 `points=[当前位置]` → 辅助线收缩成一点，连线与连接点消失；拖离导线还会删除辅助线                                                                                                                | `app/canvas.py` `_reanchor_point_aux`、`WireItem.refresh`、`WireItem.paint` 接入点绘制         |
| 3 | 线号标注按钮右侧无三角；自动标注需选前缀（前缀+序号）             | `_mode_icon("annotate")` 没有画右侧小三角（跨接图标有）；`AutoAnnotateDialog` 只有范围，`_auto_annotate_wires` 固定 `W` 前缀                                                                                                   | `app/main_window.py` 图标、`AutoAnnotateDialog`、`_enter_annot_mode`、`_auto_annotate_wires` |
| 4 | 线束图右键平移、滚轮缩放；零件与原理图同步（原理图删除即线束图删除）      | 线束图中间是 `QScrollArea`，画布不处理平移/缩放；`refresh()` 对已失效卡片只 `apply_info(None)` 变“缺失”，不删除                                                                                                                      | `app/harness_window.py` 新增 `_HarnessView`、`refresh()` 清理失效卡片                            |
| 5 | 图框更大；左上导航+多线束；多线束零部件使用状态统一；插头拖入→绿，未拖入→红 | 图框上限 8000；单份 `harness_state`；左侧树无绿/红着色                                                                                                                                                                | `app/harness_window.py` 图框范围、状态数据结构、左侧导航、树着色                                            |

## 二、逐项规格

### 需求 1：删除元件后左侧列表必须刷新（`app/canvas.py`）

1. `SchematicScene.remove_selected`（\~L5053-5058）：

   * 把 `(w.wire.get("a", {}).get("el") in removed_uids
           or w.wire.get("b", {}).get("el") in removed_uids)`
     改为：

     ```
     a_el = (w.wire.get("a") or {}).get("el")
     b_el = (w.wire.get("b") or {}).get("el")
     if a_el in removed_uids or b_el in removed_uids:
     ```
2. 全文件排查同类模式：`wire.get("b", {})` / `wire.get("a", {})` 在值可能为 `None` 的地方统一改 `(... or {})`。
3. `remove_selected` 结束后保持现有 `self._pin_conn_cache = None`、`update()`、`elements_changed.emit()` 调用顺序（不得提前 return）。
4. 验收：删除一个带辅助接线的插头/点位不再抛异常；左侧对应插头行立即变红（未放置色）。

### 需求 2：点位与线保持连接并可拖动延伸（`app/canvas.py`）

**行为定义（本轮生效）**

* 点位放在导线上后，点位圆心视为与导线连接；

* 点位可自由拖动；拖动过程中与松手后，辅助接线**始终**从“导线上的接入点（交点）”延伸到点位圆心（仍显示连接）；不再因松手而收缩/删除；

* 接入点（交点）落在宿主导线上的网格交点，并绘制实心连接点。

**实现**

1. `_reanchor_point_aux(self, device, tol=12.0)`（\~L5600-5647）重写为：

   ```
   uid = device.element.get("uid"); sp = device.pin_points()[0][1]
   aux = [w for w in items if WireItem and w.wire.get("aux_base")
          and (w.wire.get("a") or {}).get("el") == uid]
   if not aux: return
   found = self._nearest_wire_point(sp, tol, exclude_el=uid)
   if found is None:
       # 拖离导线：保留原 aux_base 与 points，连线继续延伸，不删除
       return
   host = found[1]
   base = self._snap_wire_point(host, host.nearest_on_path(sp))
   for it in aux:
       it.wire["aux_base"] = {"uid": host.wire.get("uid"),
                              "pos": [round(base.x(),1), round(base.y(),1)]}
       it.wire["points"] = [[round(base.x(),1), round(base.y(),1)]]
       if host.wire.get("net_id") is not None:
           it.wire["net_id"] = host.wire.get("net_id")
       it.refresh()
   self._pin_conn_cache = None
   self.invalidate_wire_crossings()
   ```

   * 不再删除辅助接线；宿主导线被删除时仍由 `_prune_zero_length_wires()` 清理。
2. `WireItem.refresh`（\~L2370-2394）：

   * 保留 `a`（点位引脚场景坐标）作为辅助线起点；

   * 仅当 `a` 与宿主接入点距离 `<1.0` 时允许 `pts[-1]=a[0]`（此时视觉零长度，但数据仍是连接）；

   * 其余情况 `pts[-1]=anchor`（宿主上的接入点），保证拖动时始终画 `点位→接入点` 的连线。
3. `WireItem.paint` 接入点实心点（\~L2882-2897）：

   * 只要 `aux_base` 且宿主存在，就画连接点；

   * 位置 = `self._points[-1]`（`len(_points) >= 2`）否则 `aux_base["pos"]`；

   * 去掉“收缩成一点不画点”的分支（用户本轮要求连接点必须可见）。
4. `finalize_device_move`：

   * 单点位顺序保持：`_snap_point_device_to_wire` → `auto_connect_pins` → `_reanchor_point_aux`；

   * `_prune_zero_length_wires` 不得删除仍有宿主的零长度辅助线（现状已如此，保持）。
5. 拖动过程中的实时延伸：继续依赖 `DeviceItem.itemChange` → `scene._device_moved(uid)` 刷新相关 `WireItem`；确认 `_device_moved` 内对本元件相关 `aux_base` 导线调用 `refresh()`（若只刷新主连线，则补上 aux 导线）。
6. 验收：

   * 把点位放到导线上 → 圆心处/导线上显示连接点，点位引脚为“已连接色”；

   * 拖动点位（沿线拖动、拖向空白、拖到另一根线）：拖动中与松手后都有“点位→接入点”的连线；

   * 交点吸附网格；不会每拖一次就多出一个孤立点；

   * 拖到另一根线时接入点切换到新导线。

### 需求 3：线号标注按钮三角 + 自动标注前缀（`app/main_window.py`）

1. `_mode_icon("annotate")`（\~L3705-3710）：

   * 保留“竖线 + 斜线”图标主体（可整体左移 1.5px 让出右侧），追加与跨接图标相同的小三角：

     ```
     tri.moveTo(16.0, 9.4); tri.lineTo(21.0, 9.4); tri.lineTo(18.5, 13.6)
     ```

   * 三角填充当前图标颜色；点击区域继续由 `_MenuModeButton` 的 `ARROW_W` 处理。
2. `AutoAnnotateDialog`（\~L1749-1770）新增“线号前缀”：

   * `self.ed_prefix = QLineEdit("W")`，`setMaxLength(8)`，占位提示“前缀 + 数字，如 W12 / A3”；

   * 表单顺序：标注范围 → 线号前缀 → 说明文字；

   * 新增 `prefix()`：`text().strip() or "W"`。
3. `_enter_annot_mode`（\~L4088-4094）：`self._auto_annotate_wires(dlg.scope(), dlg.prefix())`。
4. `_auto_annotate_wires(self, scope, prefix="W")`（\~L7532-7596）：

   * `prefix = str(prefix or "W").strip() or "W"`；

   * 最大值匹配：`re.match(re.escape(prefix) + r"(\d+)$", 线号)`；

   * 新线号：`f"{prefix}{num}"`，`num` 从范围内同前缀最大值 +1 递增；

   * 其余（跳过已有线号、整束写入、跨页保存、撤销、提示）不变；提示文案含前缀。
5. 验收：

   * 标注按钮右侧出现小三角，点三角弹出“手动/自动”菜单；

   * 自动标注对话框有前缀输入，默认 W；

   * 输入 `A` 后新线号为 `A1`、`A2`…，且与已有 `W` 线号互不影响。

### 需求 4：线束图平移/缩放 + 与原理图同步（`app/harness_window.py`）

1. 新增 `_HarnessView(QGraphicsView)`（放在 `_HarnessCanvas` 之前）：

   * `__init__(canvas)`：`QGraphicsScene(self)` + `addWidget(canvas)`（返回 `self.proxy`）；
     `setRenderHint(Antialiasing)`；`setTransformationAnchor(AnchorUnderMouse)`；
     `setHorizontalScrollBarPolicy/vertical = AsNeeded`；`setDragMode(NoDrag)`；
     `setAcceptDrops(True)`；`self.setMouseTracking(True)`。

   * 右键拖动平移：`mousePressEvent` 右键记录 `_pan_from = event.position()`；`mouseMoveEvent` 按住右键时 `hbar.setValue(hbar.value() - dx)`、`vbar.setValue(...)`；`mouseReleaseEvent` 右键结束平移并 `accept()`；右键单击（位移 ≤4px）不弹菜单（线束图不依赖右键菜单）。

   * 滚轮缩放：`wheelEvent`（并安装 `viewport().installEventFilter(self)` 捕获 `QEvent.Wheel` 保证优先）：
     `factor = 1.15 if delta>0 else 1/1.15`；`new_zoom = clamp(self.zoom*factor, 0.2, 4.0)`；
     `setTransformationAnchor(AnchorUnderMouse)` 后 `scale(new_zoom/self.zoom)`，更新 `self.zoom`；`event.accept()`。

   * 尺寸同步：`sync_canvas()`：

     ```
     w = max(canvas.minimumWidth(), self.viewport().width())
     h = max(canvas.minimumHeight(), self.viewport().height())
     canvas.resize(w, h); self.proxy.setGeometry(QRectF(0,0,w,h))
     self.scene().setSceneRect(QRectF(-400,-300,w+800,h+600))  # 留平移余量
     ```

     `resizeEvent` 调 `sync_canvas()`；对外提供 `connect(canvas)` 或由窗口在帧/内容尺寸变化时调用 `view.sync_canvas()`。

   * 拖放：`dragEnterEvent/dragMoveEvent` 接受 `MIME_HARNESS`；`dropEvent` 解析 JSON，
     `p = self.mapToScene(event.position().toPoint())`，`self.canvas.connector_dropped.emit(part_id, cid, p.toPoint())`。
     为避免代理重复处理，构造时 `canvas.setAcceptDrops(False)`（画布原有 `dropEvent` 保留但不触发）。
2. `HarnessWindow._build_ui` 中间列（\~L1213-1221）：

   * 删除 `QScrollArea`，改为 `self.view = _HarnessView(self.canvas)`；

   * `self.canvas = _HarnessCanvas(self.view)` 在 view 构造前创建（`_HarnessView(canvas)` 内部 addWidget）。

   * 其余 `split` 结构与右侧线号列表不变。
3. 帧/内容尺寸变化时调用 `self.view.sync_canvas()`：

   * `_on_frame_changed`、`_update_content_extent`、`__init__` 末尾、`_activate_harness` 末尾。
4. 与原理图同步（`refresh()` \~L1506-1517）：

   * 遍历 `self._cards`，`info = self._connector_info(card.part_id, card.connector_id)`；

   * `info is None` → `self._remove_card(card)`（原理图已删除该零部件/插头 → 线束图同步删除卡片）；

   * `_restore_pending_cards` 中 `info is None` 的规格直接跳过并丢弃（不生成“缺失”卡片）。
5. 验收：

   * 线束图内右键按住拖动 → 图纸跟随平移；滚轮 → 以鼠标为中心缩放（0.2–4 倍）；

   * 原理图删除某插头后，线束图自动刷新，该卡片消失；左侧树也同步消失。

### 需求 5：线束图框更大 + 左上导航 + 多线束 + 使用状态（`app/harness_window.py`）

1. 图框范围：

   * `sp_frame_w/sp_frame_h` `setRange(200, 20000)`（\~L1172-1183）；

   * `_HarnessCanvas.set_frame_size` clamp 上限 20000（\~L669-676）；

   * `_update_content_extent` 上限 20000（\~L1710）；

   * `_load_state` 合法性检查上限 20000；

   * 默认值仍取 `harness_config`，不改默认。
2. 左上导航（`_build_ui` 左侧列，树上方）：

   * 新增行：`QLabel("线束图")` + `self.cb_harness = QComboBox()` + `self.btn_new_harness = QPushButton("新建线束")`。

   * `cb_harness` 数据存 harness id；切换 → `_activate_harness(id)`。

   * `btn_new_harness` → `QInputDialog.getText` 默认名 `线束 N`；新增条目后激活。

   * `_populate_harness_combo()` 重建列表并选中当前 id（blockSignals）。
3. 数据结构（持久化键仍为 `harness_state`）：

   ```
   {"version": 2,
    "active": "hid",
    "harnesses": [{"id","name","frame_w","frame_h","cards":[...],
                   "bundles":[...],"selected_wire":""}]}
   ```

   * `_load_state()`：

     * 读到 `version==2` → 逐项做与旧格式相同的字段清洗；

     * 读到旧格式（顶层 `frame_w/cards/bundles`）→ 包装成单条 `{"id": uuid, "name": "线束 1", ...}`；

     * 无数据 → 单条默认线束。

   * `_save_state()`：先 `_save_active_into_doc()`（把运行时 `_cards/bundles/frame/selected_wire` 写回当前条目），再把整个 doc 序列化。

   * `_save_active_into_doc()`：当前条目 `cards` 用 `_cards` 的规格（同上一轮 `_save_state` 字段），`bundles` 用 `canvas.bundles`。

   * `_activate_harness(hid)`：

     ```
     保存当前 → 切换 id → _clear_cards() → 设置 frame 尺寸（spin blockSignals）
     → canvas.set_bundles(条目 bundles) → _selected_wire=条目值
     → self._pending_cards = 条目 cards → refresh() → view.sync_canvas()
     → _populate_harness_combo() → _save_state()
     ```

   * `_clear_cards()`：对每个 card `_remove_card(card)`；`self._cards = []`；`self._pending_cards = []`。

   * `__init__` 改为：`self._doc = self._load_doc()`；`self._active_id`；载入当前条目（替代现有 `state=...` 的直读）。
4. 跨线束“使用情况统一”着色：

   * 新增 `_used_connector_keys()`：把当前 `_cards` + `_doc` 中**所有** harness 条目的 cards 按 `(part_id, connector_id)` 去重返回集合。

   * `_populate_tree()`：

     * 用 `used = self._used_connector_keys()`；

     * 插头行颜色：`GREEN` (#2e7d32) if key in used else `RED` (#c62828)，所有列 `setForeground`；

     * 零部件行：其所有 connectors 都在 used → GREEN，否则 RED（无 connectors 时保持默认黑色）。

     * 树项 tooltip 追加“已放入线束图 / 未放入线束图”。

   * `_add_card` 成功后、`_remove_card` 后：调用 `_populate_tree()`（或 `refresh()` 的树部分），保证拖入即变绿、删除即变红。
5. 验收：

   * 图框可输入并生成 20000px 内任意尺寸；

   * 左上导航可新建/切换多个线束，各线束卡片、线束、图框尺寸独立保存；

   * 任一插头拖入任一线束图后，左侧树该插头在所有线束下均为绿色；从未拖入为红色；

   * 关闭重开、切换线束后状态保持。

## 三、验证步骤

1. `python -m py_compile app/canvas.py app/main_window.py app/harness_window.py`（exit 0）。
2. `python tests/smoke_test.py`（exit 0）。
3. 离屏脚本（`QT_QPA_PLATFORM=offscreen`，用 `study/ceshi4.ocdb` 副本）：

   * 需求 1：定位当前页已放置的 DeviceItem，调用 `remove_selected()`，断言不再抛 `AttributeError`，且对应插头树节点前景色为红。

   * 需求 2：构造水平导线 + 单点位，调用 `auto_connect_pins`/`_reanchor_point_aux`，断言存在 `aux_base` 导线、`aux_base.pos` 为网格坐标、`_points` 首尾不同（连线可见）；把点位拖到空白再 finalize，断言辅助线仍存在且 `aux_base` 不变。

   * 需求 3：断言 `_mode_icon("annotate")` 非空；`AutoAnnotateDialog.prefix()` 默认 `W`；用内存库造 2 个未标注线束调用 `_auto_annotate_wires("page","A")`，断言线号为 `A1`、`A2`。

   * 需求 4：实例化 HarnessWindow（内存 db），断言中间容器是 `_HarnessView`；调用 `view.zoom` 相关方法后 `zoom` 在 0.2–4；删除某 part 后 `refresh()` 使对应卡片数量减少。

   * 需求 5：断言 `_doc` 含 ≥1 条 harness；调用 `_new_harness("线束 2")` 后条目 +1、`cb_harness` 项数 +1；把同一插头卡片加入线束 2 后 `_used_connector_keys()` 命中，切回线束 1 仍是绿色。
4. `python main.py --screenshot <临时 png>` 检查标注按钮三角外观。
5. 用真实工程副本打开线束图窗口，人工核对右键平移、滚轮缩放、多线束切换与红/绿状态。

## 四、兼容与风险

* 旧 `harness_state` 自动迁移为单条“线束 1”，不丢数据；保存后升级为 version 2。

* 线束图中间改为 `QGraphicsView + QGraphicsProxyWidget`：画布仍是原 `_HarnessCanvas`，绘制与坐标不变；
  拖放改由 view 统一处理，避免代理拖放兼容问题。

* 本轮点位辅助接线**不再因拖离导线而删除**（推翻上一轮行为）；如需断开，删除点位即可。

***

# 第六轮 1 项需求 实施规格（Spec）

> 目标：设备库“插头与引脚”页新增“引脚定义”列，并让“引脚定义 / 引脚说明”可在图形化点位编辑器的说明文字中按占位符调用。
> 涉及文件：`app/db.py`、`app/device_dialog.py`、`app/canvas.py`、`app/symbol_editor.py`。
> 保持向后兼容：旧库/旧工程的引脚“引脚定义”为空，说明里引用占位符时按空值规则连带去掉相邻分隔符。

## 一、现状

| 项   | 现状                                                                                                                                                                                         |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 引脚表 | [device\_dialog.py](file:///d:/laojuzhitu/app/device_dialog.py#L555-L570) `QTableWidget(0, 2)`，表头 `["针脚号", "说明"]`；端子排为 `["引脚", "说明"]`                                                      |
| 读引脚 | `_load_pins` 用 `enumerate((p["number"], p["description"]))`（L875-893）                                                                                                                      |
| 写引脚 | `_pin_cell_changed` 用 `fields = {("number", "description")[col]: text}`（L1124-1135）                                                                                                        |
| 数据库 | `pins` 表有 `number / name / description`；`name` 是历史遗留、界面未使用；无 `definition`                                                                                                                  |
| 占位符 | [canvas.py](file:///d:/laojuzhitu/app/canvas.py#L148-L179) `fill_label_placeholders` 支持 `{pin}/{name}/{plug}/{wire_plug}/{plug_no}/{term}/{element}/{part}/{count}/{tag}/{model}`，无引脚定义/说明 |
| 编辑器 | `SymbolEditorDialog(pins=[(pid, label)], ...)` 只带引脚序号；说明对话框 `_LabelDialog.PLACEHOLDERS` 只列上述旧占位符                                                                                           |

## 二、逐项规格

### 需求 1：插头与引脚新增“引脚定义”列（`app/db.py` + `app/device_dialog.py`）

1. 数据字段：

   * `pins` 表新增列 `definition TEXT NOT NULL DEFAULT ''`（`definition` = 引脚定义，`description` = 引脚说明，`number` = 针脚号）。

   * [db.py](file:///d:/laojuzhitu/app/db.py#L73-L82) 主库 `SCHEMA.pins` 与 [db.py](file:///d:/laojuzhitu/app/db.py#L370-L377) `glib.pins` 建表语句同时加该列。

   * `_ensure_columns()` 的 `specs` 增加 `"pins": [("definition", "TEXT NOT NULL DEFAULT ''")]`；通用库迁移处（L385-392 附近）对 `glib.pins` 做同样 `ALTER TABLE ... ADD COLUMN`（用 `PRAGMA glib.table_info(pins)` 判断）。

   * `add_pin(connector_id, number, name="", description="", definition="")`：`INSERT` 语句带上 `definition`。

   * `update_pin` 允许字段集合增加 `"definition"`。

   * `copy_device`（L1192-1207）复制引脚时补 `p.get("definition", "")`。

   * `name` 列保持原样不动（不作为“引脚定义”使用，避免与历史数据语义冲突）。

2. [device\_dialog.py](file:///d:/laojuzhitu/app/device_dialog.py#L555-L570) 引脚表：

   * `self.pin_table = QTableWidget(0, 3)`；

   * 表头（非端子排）`["针脚号", "引脚定义", "说明"]`；端子排（`_apply_term_terms` L769-792）`["引脚", "引脚定义", "说明"]`；

   * 列宽策略：`setStretchLastSection(False)`；`horizontalHeader().setSectionResizeMode(0, ResizeToContents)`、第 1、2 列 `Stretch`（`QHeaderView` 已可用，导入缺失则补 import）。

   * 行高/交替色等 `_polish_table` 不变。

3. 读写：

   * `_load_pins`（L875-893）：`enumerate((p.get("number", ""), p.get("definition", ""), p.get("description", "")))`，第 0 列仍写 `UserRole = p["id"]`。

   * `_pin_cell_changed`（L1124-1135）：`fields = {("number", "definition", "description")[col]: ...}`；`col` 越界（>=3）直接 return。

   * `_add_pin`（L1137-1149）不传 definition（新引脚为空）。

   * 引脚序号/信号名自动生成逻辑不变。

4. 验收：

   * 选中任一插头，引脚表显示三列，旧工程“引脚定义”列为空白；

   * 在“引脚定义”列输入文字后切走再切回、关闭重开工程仍在；

   * 端子排页表头同步为“引脚 / 引脚定义 / 说明”；

   * 引脚表增删引脚、复制设备后 definition 一并保留。

### 需求 2：引脚定义 / 引脚说明可在说明文字中调用（`app/canvas.py` + `app/symbol_editor.py`）

**占位符命名**：`{pin_def}` = 引脚定义，`{pin_desc}` = 引脚说明。

1. [canvas.py](file:///d:/laojuzhitu/app/canvas.py#L148-L179) `fill_label_placeholders`：

   * 签名追加 `pin_def="", pin_desc=""`；

   * 替换循环加入 `("pin_def", pin_def)`、`("pin_desc", pin_desc)`，沿用既有空值规则（空则连带删除相邻 `-·/` 分隔符）；

   * 函数 docstring 补两行说明。

2. [canvas.py](file:///d:/laojuzhitu/app/canvas.py#L642) `DeviceItem` 取引脚字段：

   * 新增 `_pin_meta(self, pid)`：遍历 `self.device.get("connectors", [])` 的 `pins`，按 `p["id"] == pid` 返回 `(p.get("definition",""), p.get("description",""))`；未命中返回 `("", "")`；`pid is None` 返回空。

   * `_paint_template_pin_labels`（L1732-1786）：对当前 `pid` 取 meta，传入 `pin_def=...`、`pin_desc=...`。

   * `_paint_part_labels`（L1818-1855）：仅当 `len(self._pins) == 1` 时取该引脚 meta 并传入；多引脚实例传空（部件级说明无法对应单个引脚）。

3. [symbol\_editor.py](file:///d:/laojuzhitu/app/symbol_editor.py):

   * `_LabelDialog.PLACEHOLDERS` 增 `("pin_def", "引脚定义（设备库）")`、`("pin_desc", "引脚说明（设备库）")`；`TERMINAL_PLACEHOLDERS` 同样增这两项。

   * 占位符按钮容器由 `QHBoxLayout` 改为 `QGridLayout`（每行 2 个），避免 8–9 个按钮把对话框撑宽。

   * `SymbolEditorDialog.__init__` 追加可选参数 `pin_meta=None`（`{pin_id: {"definition": str, "description": str}}`，键可为 int 或 str），保存为 `self._pin_meta`；新增 `self._preview_pin_meta = ("", "")` 作为当前预览引脚的两个值。

   * 设置预览引脚的位置：

     * `_load_tab` 单点位模式（`pin:{pid}`，L2362-2385）：取该 `pid` 的 meta 写入 `_preview_pin_meta`；

     * `_load_tab` 模板多插头（L2347-2361）：取该插头第 1 个引脚的 meta；

     * `_load_tab` 分离符号多插头（L2386-2405）：取该插头第 1 个引脚的 meta；

     * `_on_preview_plug_changed`（L2718-2732）：若预览插头条目带 `pin_def`/`pin_desc` 则用之，否则清空。

   * `_label_preview`（L2702-2716）追加 `pin_def=self._preview_pin_meta[0]`、`pin_desc=self._preview_pin_meta[1]`。

   * `_PinLabelItem` 的 tooltip（L617-620）追加 `{pin_def}引脚定义 {pin_desc}引脚说明`。

4. [device\_dialog.py](file:///d:/laojuzhitu/app/device_dialog.py#L1246-L1389) `_sym_gui` 传引脚 meta：

   * 统一构造 `pin_meta = {p["id"]: {"definition": p.get("definition", ""), "description": p.get("description", "")} for c in conns for p in c.get("pins", []) if p.get("id") is not None}`。

   * 逐引脚（terminal / multipage）路径：`SymbolEditorDialog(..., pin_meta=pin_meta, ...)`；`dev_info["plugs"]` 每项追加 `"pin_def"`/`"pin_desc"`（该插头第 1 个引脚的值）。

   * 分离符号（split）路径：`SymbolEditorDialog(..., pin_meta=pin_meta, ...)`。

   * 无插头单画布路径：`SymbolEditorDialog(cur_sym, w, h, self, pin_meta=pin_meta)`。

5. 图纸与编辑器一致性：

   * 编辑器预览与图纸渲染都调用同一个 `fill_label_placeholders`，新增占位符自动“所见即所得”；

   * 含 `{pin_desc}`/`{pin_def}` 的说明按 `{pin}` 规则处理：含 `{pin}` 或两个新占位符的说明归为 `scope="pin"`（逐引脚显示），其余为 `scope="part"`。`_add_label` 的 scope 判定正则改为
     `re.search(r"\{pin\}|\{pin_def\}|\{pin_desc\}", text)`。

6. 验收：

   * 在设备库给某插头引脚填“引脚定义=电源正”“说明=24V”；

   * 打开图形化点位编辑器 → 添加说明 → 点“引脚定义/引脚说明”按钮插入 `{pin_def}`/`{pin_desc}`，预览实时显示对应文字；

   * 保存后图纸上该插头各引脚显示各自定义/说明；替换值为空的引脚不出现悬空 `-`/`·`；

   * 旧工程（未填引脚定义）打开无异常、说明文字不出现 `{pin_def}` 原文残留。

## 三、验证步骤

1. `python -m py_compile app/db.py app/device_dialog.py app/canvas.py app/symbol_editor.py` → exit 0。
2. `python tests/smoke_test.py` → exit 0。
3. 离屏脚本（`QT_QPA_PLATFORM=offscreen`，用 `study/ceshi4.ocdb` 副本）：

   * 迁移断言：打开旧工程后 `PRAGMA table_info(pins)` 含 `definition`；

   * 库写入断言：`db.add_pin(cid, "1", definition="电源正", description="24V")` 后 `get_device_full` 能读回两字段；`update_pin(pid, definition="GND")` 生效；

   * 对话框断言：构造 `DeviceLibraryDialog`，选中含该引脚的设备，断言 `pin_table.columnCount() == 3`、第 1 行三列文本与库一致；改写第 1 列后 `update_pin` 收到 `definition`；

   * 占位符断言：`fill_label_placeholders("{pin}-{pin_def}/{pin_desc}", pin_label="1", pin_def="电源正", pin_desc="24V") == "1-电源正/24V"`；空值时 `fill_label_placeholders("{pin}-{pin_def}", pin_label="1") == "1"`；

   * 编辑器断言：`SymbolEditorDialog(..., pins=[(pid, "1")], pin_meta={pid: {...}}, ...)` 的 `_label_preview("{pin_def}")` 返回“电源正”。
4. 人工核对：真实工程打开“图形化点位编辑器”，插入两种占位符并保存，切到图纸查看渲染结果。

## 四、兼容与风险

* 新增 `definition` 列由 `_ensure_columns` / glib 迁移自动补齐，旧工程无需重建；读写全部使用 `.get("definition", "")`。

* 不改用历史 `name` 列，避免既有数据被当作“引脚定义”显示。

* 部件级说明（scope=part）只在单引脚实例上取引脚定义/说明；多引脚整件实例仍为空，避免出现“所有引脚共用同一段文字”的歧义。

***

# 第七轮 3 项需求 实施规格（Spec）

> 目标：修正交叉跳线圆弧、图纸导航误显示零部件文件夹、零部件右键“移动到”文件夹。
> 涉及文件：`app/canvas.py`、`app/main_window.py`。

## 一、问题与根因

| # | 需求                                 | 根因                                                             | 改动点                                                                                                                |
| - | ---------------------------------- | -------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| 1 | 交叉处出现整圆（而非半圆弧）；只要两个方向的半圆弧；右键只需一个选项 | 两根线各自计算交叉时都判定“自己这一侧该画弧”，各画半弧拼成整圆；右键菜单给了两个方向选项                  | `WireItem._add_crossing` 圆弧归属、`_compute_crossings`、`paint` 缺口/画弧、`toggle_crossing_dir`；`MainWindow._crossing_menu` |
| 2 | 新建柜内零部件文件夹后，图纸导航多出同名空文件夹           | `PageTree.reload` 只过滤 `parts_doc`，`kind='part'` 的文件夹被当作图纸文件夹显示 | `PageTree.reload` 过滤 `kind in ('part', 'parts_doc')`                                                               |
| 3 | 零部件右键增加“移动到”，选择柜内文件夹把元件移入          | 零部件菜单只有定位/放置/编辑/删除，无移动入口                                       | `_build_device_list_menu` 增加“移动到”子菜单；新增 `_move_part_to_folder`                                                     |

## 二、逐项规格

### 需求 1：交叉跳线只画一个半圆弧（`app/canvas.py` + `app/main_window.py`）

1. 交叉记录新增 `side`（`"h"` 画在水平线侧 / `"v"` 画在竖线侧）：

   * 方向来源：`cross_dirs[key]`（本线或对方线任一记录均可，保证两根线读同一方向）→ `"h"`/`"v"`；否则按原默认（水平线所属线 `arc_dir == "h"` → `"h"`，否则 `"v"`）。
2. 圆弧归属：新增 `WireItem._is_arc_owner(other)`，按 `uid` 字典序比较，只有 uid 较小的一方 `arc=True`；无 uid 时按图元对象 id 比较。

   * T 型交叉（`same_net`）仍不画弧。
3. `paint`：

   * 挖缺口按 `side` 决定（画在水平侧 → 横线段在交点 ±`ARC_R` 断开；竖侧 → 竖线段断开），与谁画弧无关；

   * 画弧只画 `arc=True` 的交叉，方向按 `side`（横侧为上半弧，竖侧为左半弧）。
4. `toggle_crossing_dir` 的当前方向改用 `side` 判断后取反。
5. `MainWindow._crossing_menu`：菜单只保留一个可点选项“切换跳线方向”（当前方向写入禁用标题）；点击后把两根线的 `cross_dirs` 都写为相反方向并刷新。
6. 验收：

   * 十字交叉处只出现一个半圆弧，不再出现整圆/3/4 圆；

   * 半圆弧只有两个方向（横侧 / 竖侧），右键菜单只有一个选项，点一次即换向；

   * T 型连接仍是实心圆点、无圆弧；旋转指令（Ctrl+R）对选中的交叉点仍是切换方向。

### 需求 2：图纸导航不显示零部件文件夹（`app/main_window.py`）

`PageTree.reload`（\~L2394）：

```python
folders = [f for f in self.db.list_folders()
           if f.get("kind") not in ("part", "parts_doc")]
```

验收：在柜子右键“新建柜内零部件文件夹”后，元件列表出现该文件夹，图纸导航不新增同名节点；已有工程的图纸导航不再出现空文件夹。

### 需求 3：零部件右键“移动到”文件夹（`app/main_window.py`）

1. `_build_device_list_menu` 的 `kind == "part"` 分支，在“编辑零部件…”后新增 `移动到` 子菜单：

   * 列出该零部件所属柜子的全部零部件文件夹（`db.list_part_folders(cabinet_id)`），标签 `名称（柜内/柜外）`，当前所在文件夹勾选；

   * 若当前已在某文件夹内，追加“移出文件夹（未分类）”；

   * 无文件夹时显示禁用的“（暂无零部件文件夹）”。
2. 新增 `_move_part_to_folder(part_id, folder_id)`：

   * `db.update_project_part(part_id, part_folder_id=fid, cabinet_id=文件夹柜子, mounting=文件夹柜内/柜外)`；

   * `folder_id=None` 时只清空 `part_folder_id`；

   * 清 `part_cache`、`refresh_device_list()`、状态栏提示。
3. 验收：

   * 右键零部件 → 移动到 → 选柜内文件夹后，零部件出现在该文件夹节点下，柜内/柜外分类同步正确；

   * “移出文件夹”后回到“未分类”，图纸上的引用不受影响。

## 三、验证步骤

1. `python -m py_compile app/canvas.py app/main_window.py app/db.py` → exit 0。
2. `python tests/smoke_test.py` → exit 0。
3. 离屏脚本（`QT_QPA_PLATFORM=offscreen`，`study/ceshi4.ocdb` 副本）：

   * 构造横/竖两根导线：交叉列表两方合计恰有 1 个 `arc=True`，两方 `side` 相同；设置方向后仍为 1 个弧且方向翻转；

   * 新建柜内零部件文件夹后 `PageTree` 节点文本不含该文件夹名；

   * `_build_device_list_menu` 的零部件菜单含“移动到”子菜单且列出该文件夹；调用 `_move_part_to_folder` 后库中 `part_folder_id` 正确，元件列表该零部件出现在文件夹节点下；移出后为 `None`。
4. 人工核对：真实工程右键交叉点只出现一个半圆弧与一个菜单选项；新建柜内文件夹后图纸导航无新增；移动到文件夹后树结构正确。

## 四、兼容与风险

* `crossing` 新增 `side` 字段，旧 `cross_dirs` 数据无需迁移；读取时同时看两根线，避免只有一根线记录方向时两侧方向不一致。

* 画弧归属改为按 uid：圆弧外观不变，只保证每处交叉最多一个字形；缺口仍按方向挖在对应线段上。

* 图纸导航过滤 `kind='part'`：零部件文件夹本来就只属于元件列表，过滤后不影响图纸页面。

* “移动到”仅在本柜子文件夹之间移动，不跨柜子/项目类型。

# 第八轮 6 项需求 实施规格（Spec）

> 目标：删除柜子时同步清理跨接点/跨接块导航；元件列表去掉括号计数；主画布右键只用于平移图纸；设置左侧导航间距放宽；新增全局字体大小；新增中英文切换（覆盖全部系统界面，立即生效）。
> 涉及文件：`app/main_window.py`、`app/db.py`、`app/canvas.py`、`main.py`、`app/i18n.py`（新增）、`app/i18n_en.py`（新增）。

## 一、问题与根因

| # | 需求             | 根因                                                                                                       | 改动点                                                                      |
| - | -------------- | -------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| 1 | 删除柜子后跨接点仍在     | `_delete_cabinet` 只 `page_tree.reload()`，没有重建跨接点/跨接块汇总；`PageTree` 仍持有内存里的 `_cross_entries/_cross_blocks` | `MainWindow._delete_cabinet`、`_refresh_cross_ref_tree`、`PageTree.reload` |
| 2 | 元件列表名称带 `（数量）` | `_fill_device_list` 给“柜内零部件/柜外零部件/文件夹/未分类”拼接了计数                                                          | `MainWindow._fill_device_list`                                           |
| 3 | 主操作页面右键功能太多    | `SchematicView.customContextMenuRequested → _canvas_menu`，按命中对象弹导线/元件/空白/交叉点菜单                           | `MainWindow._canvas_menu` 及四个子菜单方法                                       |
| 4 | 设置左侧文字太紧密      | `SettingsDialog.nav` 使用默认行高与零间距                                                                          | `SettingsDialog.__init__`                                                |
| 5 | 需要全局字体大小       | 无字体设置项，界面字号固定跟随系统默认                                                                                      | `SettingsDialog`、`MainWindow`、`main.py`                                  |
| 6 | 需要中英文切换        | 无 i18n 基础设施，所有文案直接写死中文                                                                                   | 新增 `app/i18n.py`、`app/i18n_en.py`，各 UI 模块接入                              |

## 二、逐项规格

### 需求 1：删除柜子一并清理跨接点/跨接块导航（`app/main_window.py`）

1. `_delete_cabinet`（约 L6549）在 `self.db.delete_cabinet(cabinet_id)` 成功后：

   * `self.page_tree._last_cross_sel = None`

   * `self.page_tree._last_block_sel = None`

   * `self.page_tree.reload()`

   * 紧接着调用 `self._refresh_cross_ref_tree()`（无论后面是否切页都要调用，保证无剩余页面时也清空）。
2. `_refresh_cross_ref_tree`（约 L5531）保持“只从 `db.list_pages()` 读取”的实现；页面对应的 `wires/elements` 已随 `delete_cabinet` 删除，因此重建后不再包含该柜子的跨接点与跨接块。
3. `delete_cabinet` 已删除页面、`nets`、`page_archives`、`page_dividers`、图纸文件夹；跨接点数据存在页面 `wires.cross_ref` 中，无需新增表级清理。
4. 验收：删除柜子后，图纸导航顶部“跨接点（N组）/跨接块（N组）”中不再出现该柜子任何页面；删除最后一个柜子/最后一页后，两个汇总节点显示为 0 组或不再有子项。

### 需求 2：元件列表名称去掉括号及其中内容（`app/main_window.py`）

`_fill_device_list`（约 L5888）中三处系统计数全部去掉：

```python
gitem = self._new_group_item(title, {...})                 # 原 f"{title}（{len(group)}）"
fitem = self._new_group_item(f["name"], {...})             # 原 f"{f['name']}（{len(...)}）"
uitem = self._new_group_item("未分类", {...})               # 原 f"未分类（{len(...)}）"
```

* 只删除“系统自动追加的计数括号”，文件夹名、柜子名、零部件名、设备名等手动输入内容保持原样。

* 验收：元件列表第一列为“柜内零部件 / 柜外零部件 / 文件夹名 / 未分类”，不再出现 `（3）` 这类后缀。

### 需求 3：主操作页面右键只用于移动（平移图纸）

1. `_canvas_menu`（约 L7580）入口直接 `return`：右键单击不再弹出任何菜单，也不再因右键改变选中对象。
2. 删除已无调用方的 `_crossing_menu`、`_wire_menu`、`_device_menu`、`_blank_menu`（约 L7619–L7699），避免遗留“看不见的入口”。
3. 右键按住拖动平移保留：由 `SchematicView` 的右键拖动逻辑继续处理；交叉跳线换向仍可通过既有 Ctrl+R 旋转指令完成。
4. 验收：

   * 画布空白、导线、元件、交叉点右键单击均不出现菜单；

   * 右键按住拖动仍可平移图纸；

   * 导线属性/删除/固定、分界线、柜子管理等功能仍可从工具栏、菜单栏或元件列表进入。

### 需求 4：设置左侧导航间距放宽（`app/main_window.py`）

`SettingsDialog.__init__`（约 L1194）：

```python
root.setContentsMargins(12, 12, 12, 12)
root.setSpacing(12)
self.nav.setFixedWidth(210)
self.nav.setSpacing(4)
self.nav.setStyleSheet("QListWidget::item{padding:9px 12px;}")
```

* 验收：设置窗口左侧每个分类的行高与行间距明显放大，文字不贴边。

### 需求 5：全局字体大小（`app/main_window.py` + `main.py`）

1. `SettingsDialog` 新增“界面语言”页（见需求 6），页内新增：

   * `self.sp_font_size = QSpinBox()`，范围 8–24，后缀 `" pt"`，默认取 `QSettings().value("ui/font_size", 10)`。

   * `result_font_size()` 返回整数。
2. `MainWindow._apply_font_size(size, persist=True)`：

   * `QSettings().setValue("ui/font_size", size)`；

   * `f = QApplication.font(); f.setPointSize(size); QApplication.setFont(f)`；

   * 遍历 `QApplication.allWidgets()`，对仍使用默认字体的控件 `setFont(f)`；已有 `font-size` QSS 的欢迎页/提示文字保持自身样式；

   * `refresh_device_list()`、`page_tree.reload()`，让树节点字体重新按新默认字号生成。
3. `main.py` 创建 `QApplication` 后、创建主窗口前读取 `ui/font_size` 并设置为应用默认字体；无设置时保持系统默认。
4. `action_settings` 接受后调用 `_apply_font_size(dlg.result_font_size())`。
5. 验收：设置为 16pt 后，菜单、工具栏提示、面板、对话框文字整体放大；重启后仍为 16pt；切回 10pt 恢复。

### 需求 6：中英文切换（全部系统界面，立即生效）

#### 6.1 新增 `app/i18n.py`

```python
LANG_KEY = "ui/language"          # "zh" / "en"
def lang(): ...                   # 读取 QSettings，默认 "zh"
def set_lang(code): ...           # 持久化并更新当前语言
def tr(text): ...                 # 精确查 EN_MAP；未命中返回中文
def trf(template, *args): ...     # 英文模板 .format(*args)
def install(app): ...             # 安装 Show 事件过滤器
def apply_tree(obj): ...          # 递归翻译控件/动作/菜单/表头
def retranslate_all(): ...        # 全部顶层窗口先还原中文再按当前语言翻译
```

* `EN_MAP` 从 `app/i18n_en.py` 导入；`trf` 的模板键保留 `{...}` 占位符（用于“跨接点（{n}组）”等动态数量）。

* `apply_tree` 覆盖：

  * `QLabel.text`、`QAbstractButton.text`、`QGroupBox.title`、`QWidget.windowTitle`；

  * `QLineEdit.placeholderText`、`QToolTip` 类 `toolTip/statusTip`；

  * `QAction.text/toolTip/statusTip`（菜单项）；

  * `QTabWidget` 页签、`QComboBox` 选项、`QTableWidget/QTreeWidget` 表头；

  * `QDialogButtonBox` 内的标准按钮文字。

* 翻译前把原文存到对象属性 `_i18n_zh`（QTreeWidgetItem 用 `Qt.UserRole + 1`）；切回中文时按原文还原。

* **不翻译**：`QLineEdit/QTextEdit/QPlainTextEdit` 的实际内容、画布场景里的图纸文字、设备库/元件/柜子/文件夹/页面等用户输入名称；`QTreeWidget` 的用户数据单元格不参与自动翻译，系统节点文字在构造处用 `tr()`/`trf()`。

* `install(app)` 监听 `QEvent.Show`：对 `QMenu`、`QDialog`、其他顶层/弹窗控件先 `apply_tree(widget)`，保证运行期新建的菜单、消息框、输入框也显示英文。

* `retranslate_all()` 遍历 `QApplication.topLevelWidgets()` 与已打开窗口，实现切换语言后立即刷新。

#### 6.2 新增 `app/i18n_en.py`

* 用 AST/正则扫描 `app/*.py` 中含中文的字符串字面量，形成 `EN_MAP = {"中文原文": "English", ...}`。

* 覆盖范围（全部系统界面）：主窗口菜单/工具栏提示/左右面板/右键之外的系统按钮、设置窗口、设备库管理、符号编辑器、线束图窗口、零部件说明、各类 QMessageBox/QInputDialog 标题与正文、状态栏提示。

* 动态模板单独维护，例如：
  `"跨接点（{n}组）": "Cross points ({n} groups)"`、`"已放置 “{name}”": "Placed “{name}”"`。

* 用户输入的名称、型号、线号、备注、引脚名等不进入字典。

#### 6.3 接入各模块

1. `main.py`：`QApplication` 创建后 `i18n.install(app)`；创建 `MainWindow` 后若 `lang()=="en"` 调用 `i18n.apply_tree(win)`。
2. `app/main_window.py`：

   * `SettingsDialog` 新增“界面语言”页：

     * `cb_lang = QComboBox()`，选项 `中文` / `English`，数据 `zh` / `en`，当前值 `i18n.lang()`；

     * `result_language()` 返回 `zh/en`。

   * `action_settings` 接受后：

     * `i18n.set_lang(dlg.result_language())`；

     * `i18n.retranslate_all()`；

     * `self.page_tree.reload()`、`self._refresh_cross_ref_tree()`、`self.refresh_device_list()`、`self._apply_shortcuts()`、`self._style_welcome()`；

     * 已打开的查找窗口/线束图窗口也调用其刷新/翻译。

   * 所有动态系统文案（状态栏、树分组标题、跨接点/跨接块汇总标题、带数量的提示）改用 `tr()`/`trf()`；新增 `MainWindow._status(msg, ms)` 统一走 `tr()`，替换 `self.statusBar().showMessage(` 调用。
3. `app/device_dialog.py`、`app/symbol_editor.py`、`app/harness_window.py`、`app/project_parts.py`、`app/library_panel.py`：

   * 系统控件文字、按钮、分组标题、表头、菜单、对话框标题与提示接入 `tr()`/`trf()`；

   * 用户输入内容（设备名、型号、引脚名、符号名、备注等）保持原文。
4. 切换语言后无需重启：设置窗口确定后主窗口与所有已打开窗口立即更新。

#### 6.4 验收

* 中文模式：现有功能与文案完全不变。

* 英文模式：主窗口菜单/工具栏提示/左右面板/设置/设备库/线束图/对话框等系统文案显示英文；元件名、设备名、柜子名、页面名、线号、备注等保持用户输入原文；画布图纸内容不翻译。

* 切换回中文：所有系统文案恢复中文，不出现中英混杂或残留英文。

* 英语模式下新建的菜单、消息框、输入框也为英文（Show 事件过滤器覆盖）。

## 三、验证步骤

1. `python -m py_compile app/main_window.py app/db.py app/canvas.py app/i18n.py app/i18n_en.py main.py` → exit 0。
2. `python tests/smoke_test.py` → 输出 “smoke test OK” 且 exit 0。
3. 离屏脚本（`QT_QPA_PLATFORM=offscreen`，`study/ceshi4.ocdb` 副本）：

   * 建柜子+页面+带 `cross_ref` 的导线 → `db.delete_cabinet` → `page_tree.reload()` + `_refresh_cross_ref_tree()` → 断言 `_cross_entries` 为空、跨接块为空；

   * `refresh_device_list()` 后断言分组文本不含 `（`、`）`；

   * `_canvas_menu(QPointF)` 后 `QApplication.activePopupWidget()` 为 `None`；

   * 断言 `SettingsDialog.nav.spacing()==4` 且 stylesheet 含 `padding`；

   * `_apply_font_size(16)` 后 `QApplication.font().pointSize()==16`，`QSettings` 写入；

   * `i18n.set_lang("en")` + `retranslate_all()`：遍历主窗口控件/动作，收集仍含 CJK 的文本，白名单仅允许用户数据单元格与输入框内容；再切回 `zh`，断言文本恢复中文。
4. 人工核对：真实工程删除柜子后导航无残留跨接点；元件列表无 `（n）`；右键单击无菜单、右键拖动可平移；设置左侧间距变宽；字号切换立即生效；中英文即时切换且用户输入保持不变。

## 四、兼容与风险

* 跨接点本身存储在页面 `wires.cross_ref`，不迁库；本次只修导航刷新时机。

* 右键菜单移除后，导线属性/删除/固定、分界线、柜子管理等入口仍在菜单栏、工具栏、元件列表中，功能不丢失。

* 全局字号通过 `QApplication.setFont` 与控件遍历实现；欢迎页/提示等使用 QSS 固定 `font-size` 的位置保持原样式，避免布局错乱。

* i18n 采用“原文 ↔ 英文”双存与 Show 事件翻译，避免逐条重构；未命中的新文案自动回退中文，不会崩溃。

* 自动翻译只作用于系统控件，绝不改写用户输入与画布图纸文字。

***

# 第九轮 共享设备库第二批 实施规格（Spec）

> 目标：在第一批（登录/上传/下载/筛选）基础上完成 3 项：零部件预览图、排序、点赞/点踩。
> 约束：旧 `library.db` 平滑迁移；旧库无预览图统一占位；预览图复用 `DeviceItem` 离屏渲染；计数防刷；
> 下载次数只在文件真正传输完成后 +1；接口向后兼容；仅 Python 3.8 标准库；当前按 `http://118.89.24.62:8765` 工作，不假设 HTTPS。
> 涉及文件：`设备库网页/store.py`、`设备库网页/server.py`、`设备库网页/index.html`、
> `app/device_preview.py`（新增）、`app/shared_library.py`、`app/db.py`。

## 一、接口与数据设计

### 1.1 SQLite 结构（`设备库网页/store.py`）

`libraries` 表新增 3 列（旧库通过 `ALTER TABLE` 自动补齐，默认 0）：

| 列 | 类型 | 含义 |
| - | - | - |
| `download_count` | `INTEGER NOT NULL DEFAULT 0` | 真正完成下载的次数（整库 1 次，单件每次 1） |
| `like_count` | `INTEGER NOT NULL DEFAULT 0` | 点赞用户数（每人最多 1） |
| `dislike_count` | `INTEGER NOT NULL DEFAULT 0` | 点踩用户数（每人最多 1） |

新增表（`SCHEMA` 中 `CREATE TABLE IF NOT EXISTS`，旧库自动建）：

```sql
CREATE TABLE IF NOT EXISTS likes(
    library_id TEXT NOT NULL,
    username TEXT NOT NULL,
    value INTEGER NOT NULL DEFAULT 0,      -- 1 赞 / -1 踩
    mtime INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(library_id, username)
);
CREATE INDEX IF NOT EXISTS idx_likes_library ON likes(library_id);
```

`Store.__init__` 在 `executescript(SCHEMA)` 后调用 `_ensure_columns()`：
读取 `PRAGMA table_info(libraries)`，缺列时逐列 `ALTER TABLE`，然后 `commit`。
`_lib_from_row` 返回 `download_count/like_count/dislike_count`（统一 `int(... or 0)`）。

新增方法：

* `increment_download(lid)`：`UPDATE libraries SET download_count=download_count+1 WHERE id=?`。
* `votes_for(username)`：`SELECT library_id, value FROM likes WHERE username=?` → `{lid: ±1}`。
* `set_vote(lid, username, value)`：
  * `value == 0` → `DELETE FROM likes WHERE library_id=? AND username=?`（取消）；
  * 无记录 → `INSERT`；有记录 → `UPDATE value/mtime`（同一用户不会重复计数）；
  * `SELECT SUM(CASE WHEN value=1 THEN 1 ELSE 0 END), SUM(CASE WHEN value=-1 THEN 1 ELSE 0 END)`
    回写 `libraries.like_count/dislike_count`；
  * 返回 `{"like_count": n, "dislike_count": m, "my_vote": value}`（同一事务、持锁）。
* `delete_library(lid)` 同步 `DELETE FROM likes WHERE library_id=?`。

`add_library` / `replace_libraries` 保持旧字段兼容：新列使用默认 0，旧 JSON 迁移的库计数为 0。

### 1.2 HTTP 接口（`设备库网页/server.py`）

| 接口 | 变化 |
| - | - |
| `GET /api/libraries?sort=time\|downloads\|likes&q=…&mine=1` | 返回排序后的库；每库含 `download_count/like_count/dislike_count/my_vote`；每个 part 含 `has_preview: bool` |
| `GET /preview/<lib_id>/<index>?size=s\|l` | 返回 PNG（登录后可访问）；无图返回 404，网页显示占位 |
| `POST /api/vote` `{id, value: 1\|-1\|0}` | 新增；校验库存在；返回计数与 `my_vote` |
| `GET /library/<id>` | 文件完整写出后 `increment_download`；客户端中断/异常不计 |
| `GET /part/<id>/<index>` | 单件文件完整写出后 `increment_download`（每次单件 +1） |
| `POST /api/upload` | 请求体新增可选 `previews: [{index, small: b64, large: b64}]`；无此项时行为与旧版完全一致 |

排序规则（`/api/libraries`）：`time`→`mtime`、`downloads`→`(download_count, mtime)`、`likes`→`(like_count, mtime)`，均降序；未知 `sort` 回退 `time`。

预览存储：

* `config.json` 新增可选项 `preview_dir`（默认 `previews`，相对路径按程序目录解析）；`load_config()` 解析并 `makedirs`。
* 目录结构 `previews/<lib_id>/<index>_s.png`、`<index>_l.png`；上传成功后写入，删除库时整个目录删除。
* `save_previews(lid, items, part_count)`：
  * `items` 不合法/为空 → 跳过，不影响上传成功；
  * `index` 必须为 `0 <= index < part_count`；
  * base64 strict 解码，校验 PNG 头 `\x89PNG\r\n\x1a\n`；
  * 单张上限 400KB；整包解码总量上限 32MB；超限的条目跳过并打印警告；
  * 先写 `*.tmp` 再 `os.replace`，避免半截文件。
* `preview_indices(lid)` 用进程内缓存（首次 `listdir`）返回可用下标集合；上传/删除时失效。
* `_send` 支持 `extra` 覆盖默认 `Cache-Control`；预览响应使用 `private, max-age=86400`。
* `create_backup()` 的 tar 包同时加入 `previews` 目录（arcname=`previews`）。

### 1.3 `.oclib` 导出补充（`app/db.py`）

`export_library_payload()` 导出连接器/引脚时追加可选字段（旧导入端忽略，向后兼容）：

```python
conns.append({..., "connector_id": c["id"], "pins": [{..., "pin_id": p["id"]}]})
```

用途：生成预览时能精确匹配图形化编辑器里的 connector / pin（端子排 `pin_symbols`、模板点位）。
旧 `.oclib` 无这两个字段时，预览生成器按连接器顺序合成 `connector_id`，仍可正常渲染。

## 二、预览图生成（新增 `app/device_preview.py`）

### 2.1 渲染

* `render_device_image(device, max_w, max_h, connector_id=None, pins_shown=None) -> QImage`
  * 复用 `canvas.DeviceItem`：
    ```python
    part = {"name": device.get("name") or "",
            "kind": "cabinet" if device.get("category") == "cabinet" else "device"}
    if connector_id is not None: part["connector_id"] = connector_id
    element = {"x": 0, "y": 0, "rotation": 0, "connector_id": connector_id}
    if pins_shown: element["pins_shown"] = json.dumps(pins_shown)
    scene = QGraphicsScene(); item = DeviceItem(part, device, element); scene.addItem(item)
    ```
  * `rect = item.sceneBoundingRect().adjusted(-pad, -pad, pad, pad)`（`pad=8`，覆盖针脚文字）；
  * `scale = min(max_w/rect.width(), max_h/rect.height())`，目标 `w=max(1,int(rect.width()*scale))`、
    `h=max(1,int(rect.height()*scale))`；**按源矩形等比计算目标尺寸，不使用 `scaled()` 拉伸**；
  * 白底 `#ffffff` + `Antialiasing`，`scene.render(painter, QRectF(0,0,w,h), rect, KeepAspectRatio)`；
  * 结束后 `scene.removeItem(item)`，避免泄漏；
  * `device.symbol` 为字符串时先 `json.loads`；解析失败按无符号处理，仍渲染默认框。

### 2.2 视图选择（覆盖 pin_template / terminal_template / 单引脚）

`_preview_target(device)` 返回 `(connector_id, pins_shown)`：

1. `category == "terminal"` 且存在 connectors → 取第 1 个 connector：
   * `connector_id = conn.get("connector_id")`（缺失则合成 `1`）；
   * `pins_shown`：若该 connector 只有 1 个引脚 → `[pin_id]`（触发“单引脚实例”路径），否则 `None`（整插头一字排开）；
   * 该路径覆盖 `terminal_template`、`pin_symbols`、`pin_template`。
2. `category == "controller"` 且 `symbol` 含 `pin_template` 且有 connectors → 与 terminal 同规则（触发 `_paint_pin_template`）。
3. `category == "cabinet"`：
   * `symbol` 含 `pin_template` 且有 connectors → 按连接器渲染（电控柜端子点位）；
   * 否则整件渲染（`part.kind="cabinet"` → 柜体图形化符号/柜体图标）。
4. 其他类别 → 整件渲染（`connector_id=None`）。
5. 若合成 ID：补 `device = dict(device)`，给 connectors/pins 写入 `id` 与 `pin_id`，并把 `symbol.pins[].pin_id`
   按 connector 内引脚顺序重映射，保证模板图形能对应上。

### 2.3 尺寸与体积

* 大图 `640×480`；小图 `176×132`；若单张 PNG 超限则用 `400×300` / `120×90` 重渲染一次。
* `build_previews(devices, max_total_bytes=24MB, on_progress=None) -> list[dict]`
  * 逐设备渲染，返回 `[{"index": i, "small": png_bytes, "large": png_bytes}, ...]`；
  * 单张超过 400KB 或累计超过 24MB 时停止/跳过后续大图，小图也超限则丢弃该件；
  * `on_progress(done, total)` 供 UI 更新“正在生成预览图…”。
* 所有 Qt 调用必须在 GUI 线程（上传前在 `SharedLibraryDialog` 内生成，不放进 `_Worker`）。

## 三、桌面客户端（`app/shared_library.py`）

### 3.1 网络层 `SharedClient`

* `libraries(q="", sort="time")`：`/api/libraries?sort=…&q=…`（`urlencode`）。
* `upload(path, progress=None, previews=None)`：payload 增加 `previews`，每项
  `{"index", "small": base64, "large": base64}`；`previews` 为空时请求体与旧版一致。
* `vote(lid, value)`：`POST /api/vote`，返回计数。
* 错误映射沿用 401/403/404/413/5xx 与 SSL 分支。

### 3.2 界面

1. 排序：
   * 搜索行增加 `排序` 下拉：`上传时间(time)` / `下载次数(downloads)` / `点赞数(likes)`；
   * 切换立即 `_refresh()`，请求带 `sort`。
2. 库表列改为：`设备库 / 上传者 / 上传时间 / 大小 / 零部件 / 下载 / 点赞`（7 列），显示计数。
3. 点赞/点踩：
   * 操作行新增 `赞 N` / `踩 M` 两个按钮；选中库后启用；
   * 点击规则：当前 `my_vote` 等于点击值 → 发送 `0`（取消）；否则发送该值（切换）；
   * 结果回写 `self._libraries` 对应项并刷新按钮/表格；`sort=="likes"` 时再 `_refresh()` 重排。
4. 上传预览：
   * `_choose_upload_local`：构造 payload 后在 UI 线程调用 `build_previews(payload["devices"], on_progress=...)`，
     状态栏显示“正在生成预览图… %d/%d”；完成后把 `previews` 传给 `_upload_batch`。
   * `_choose_upload`：逐个读取 `.oclib` JSON → `build_previews`；解析失败或生成失败时该文件无预览继续上传，
     状态栏提示“预览图生成失败，已仅上传设备库”。
   * `_upload_batch(paths, previews_map=None)`：每个文件传对应预览；失败重试沿用原路径。
5. 不新增桌面预览展示（网页为只读预览入口；桌面端本批只做排序与点赞）。

## 四、网页端（`设备库网页/index.html`）

1. 工具栏新增 `<select id="sort">`：上传时间/下载次数/点赞数；`load()` 请求带 `sort`，切换后重新拉取。
2. 库卡片：
   * 元信息追加 `下载 N · 赞 M · 踩 K`；
   * 操作区新增 `赞 N` / `踩 K` 按钮（`data-act="vote"`、`data-value=1/-1`），当前用户已投票时高亮；
   * 点击按“同值取消、异值切换”调用 `/api/vote`，成功后就地更新计数并重绘；`sort=="likes"` 时重新 `load()`。
3. 零部件行：
   * `零部件名称` 前显示 40×30 缩略图：`/preview/<lib>/<index>?size=s`；
   * `has_preview=false`（含所有旧库）显示统一灰底 “OC” 占位，不发起请求；
   * 点击缩略图打开只读大图弹层（`/preview/...?size=l`，`onerror` 回退 `size=s`）；
     弹层显示名称/型号/类型，点击遮罩、✕ 或 Esc 关闭。
4. 所有新增文字走 `esc()`，不引入第三方库、不改变现有上传/下载/删除流程。

## 五、迁移与兼容

* 旧 `library.db`：`Store` 启动时自动 `ALTER TABLE` + 建 `likes` 表；旧库 `download_count/like_count/dislike_count=0`、`my_vote=0`。
* 旧 `uploads/` 文件无预览目录 → `has_preview=false`，网页占位，不报错。
* 旧 `.oclib`：无 connector_id/pin_id，预览按合成 ID 渲染；个别端子排逐引脚图形可能回退默认端子格，但不会失败。
* 旧网页缓存：接口只增字段不改旧字段；`/api/libraries` 默认排序仍为 `time`。
* 备份包新增 `previews/`，恢复时与 `uploads/` 同级还原。

## 六、验证步骤

1. `python -m py_compile 设备库网页/store.py 设备库网页/server.py app/device_preview.py app/shared_library.py app/db.py` → exit 0。
2. `python tests/smoke_test.py` → exit 0。
3. 临时目录 `_tmp_b2` 起独立服务端（端口 18766），执行联调脚本：
   * **旧库迁移**：手工建旧版 `libraries` 表（无 3 个计数列）+ 1 条记录 → `Store` 打开后断言列存在、计数为 0、`likes` 表存在、该库可正常列出。
   * **预览上传**：用离屏 `QApplication` 生成 `simple / terminal(terminal_template) / controller(pin_template) / cabinet / 单引脚` 预览，
     断言 PNG 非空、宽高比与 `sceneBoundingRect` 一致（误差 ≤1px）、单库预览总量受控；
     `SharedClient.upload(..., previews=...)` 后 `GET /preview/<id>/<i>?size=s|l` 返回 PNG magic。
   * **占位**：旧库/无预览库 `has_preview=false`，`/preview/...` 返回 404（网页显示占位）。
   * **排序**：`sort=time/downloads/likes` 返回顺序符合计数；非法 sort 回退 time。
   * **防刷**：同一用户赞→赞→踩→取消，`like_count/dislike_count` 依次为 (1,0)、(1,0)、(0,1)、(0,0)；
     两个用户各赞一次 → `like_count=2`。
   * **下载计数**：列表/预览不增加；完整下载整库后 +1；完整下载单件后 +1；中断下载不计。
   * **鉴权**：未登录 `/api/libraries`、`/api/vote`、`/preview/...` 分别 401。
   * **旧 `library.db` 实机**：在旧库副本上启动服务，确认网页可登录、列表/下载正常。
4. 人工核对：网页展开库看缩略图/大图、切换三种排序、点赞与取消；桌面端切换排序、点赞/踩、上传后网页可见预览。
5. 测试结束删除 `_tmp_b2` 与临时服务进程。

## 七、取舍与风险

* 预览图生成在 UI 线程（`QGraphicsScene` 生命周期要求）；零部件很多时会有短暂停顿，用进度文字与 24MB 上限控制。
* 预览图随包上传会增加请求体；服务于体积控制，超限时降级为更小尺寸或少于全部零部件的预览。
* 下载计数按“文件请求完整写出”计，桌面批量下载 N 个单件会 +N；这是可接受的近似口径。
* 本批不做 HTTPS、不做域名 A 记录，仍用 IP 地址访问；第三批（宣传落地页）另做。

***

# 第七轮 7 项需求 实施规格（Spec）

> 目标：补齐上一轮未交付的 4/6/7、2/3、1；P0（多件上传）已完成，不再改动。
> 涉及文件：`设备库网页/store.py`、`设备库网页/server.py`、`设备库网页/index.html`、
> `设备库网页/library.html`、`app/shared_library.py`。

## 一、最终口径

1. **注册**：任意用户名+密码（邮箱可选、不做验证码）；注册成功直接建会话登录；
   同 IP 24 小时限注册 N 个（`register_ip_limit` 默认 3、`register_ip_window_hours` 默认 24），
   真实 IP 取 `X-Forwarded-For` 首段（`trust_proxy` 默认 true）并回退到 socket 地址；
   记录注册 IP/时间。保留 `register_open` 开关，关闭时接口返回人话提示。
2. **审核**：新库默认 `approved`（`upload_default_status` 可配）；管理员网页 `/admin`
   可查看全部库（含 `hidden`），支持通过/退回/删除。
   * 退回：`status='hidden'` + `status_reason` + 操作人/时间；他人列表与下载不可见，本人仍可见并显示状态。
   * 删除：移除库，并保留通知。
   * 退回/删除写 `notifications`（type=hidden/deleted、库名、原因、时间、已读=0）；
     客户端登录后拉取未读，角标/弹窗提示，可看历史并标记已读；网页库页同样展示。
   * 所有管理员动作写 `admin_log`（操作人、时间、库、动作、原因）。
3. **网站**：首页改为「老橘电气原理图开发记录」，以版本时间线/更新内容/已知问题/下版计划为主；
   不出登录/上传/下载相关 DOM；下载按钮按 `site_download_url` 可配置置灰；无外链/CDN；深色+移动端。

## 二、逐项改动

### 4. 共享库列表精简（`app/shared_library.py`）
* `lib_table` 由 8 列改为 4 列：`设备库 / 零部件 / 上传时间 / 预览`，预览列在最右。
* 作者、备注、大小、下载数、点赞数、状态原因全部放入行 tooltip；名称后追加「· 我的库」/「· 已下架」。
* `_apply_thumbs` 改为贴到最右列；`_vote` 不再更新不存在的点赞列，改为刷新行 tooltip。

### 6. 零件类型中文化（`设备库网页/server.py`）
* 新增内置映射：relay 继电器、contactor 接触器、controller 控制器、sensor 传感器、
  switch 开关/按钮、breaker 断路器、power 电源、terminal 端子、cabinet 柜子、other 其他。
* `parts_from_payload` 取值顺序：payload 自定义名 → 内置映射 → 原始键；空键仍显示「未分类」。

### 7. 本地上传选择窗口（`app/shared_library.py`）
* `_UploadPickerDialog` 尺寸 780×560 → 680×500，收紧边距。
* 新增「预览」列（约 96×72 图标），行高 64、表头 34、关闭网格线；当前筛选结果分批生成预览（每 tick 少量，避免卡顿）。

### 2. 注册（server + client）
* `store.py`：新增 `register_events` 表与 `record_register/register_count`。
* `server.py`：`/api/register` 去掉验证码校验；新增 IP 限流、密码强度、重名、邮箱可选校验；
  成功后直接 `new_session` + Set-Cookie。`_client_ip` 支持可信代理头。
* `REGISTER_HTML` 重写为无需验证码的表单。
* `app/shared_library.py`：`SharedClient.register()`；登录区新增「注册」按钮与 `_RegisterDialog`；
  成功复用登录成功流程（自动登录、拉列表）。

### 3. 审核/通知（server + store + web + client）
* `store.py`：libraries 增 `status/status_reason/status_at/status_by`；新增 `notifications`、`admin_log` 表及读写方法；
  旧库默认 approved。
* `server.py`：
  * `/api/libraries` 过滤 `hidden`（本人/管理员除外）；预览、整库、单件下载同样校验可见性。
  * `/api/admin/libraries`（GET）、`/api/admin/library`（POST action=approve/hide/delete）。
  * `/api/notifications`（GET，含未读数）、`/api/notifications/read`（POST，ids 或 all）。
  * 新增 `/admin` 网页：库列表 + 操作按钮 + 通知/操作日志。
* `library.html`：导航加「通知」角标，弹层列出历史并可标记已读。
* `app/shared_library.py`：登录后拉通知；未读时状态栏提示 + 弹窗；「通知」按钮打开历史对话框（标记已读）；
  列表显示本人隐藏库状态与原因。

### 1. 首页改版（`设备库网页/index.html`）
* 标题「老橘电气原理图开发记录」+ OrangeCircuit 副标；LOGO/老橘署名/备案占位保留。
* 首屏改为最新版本摘要；主体：版本时间线（含每次更新做了什么）、已知问题、下个版本计划；
  功能罗列缩为次要卡片。无登录/注册/上传/库区块 DOM；下载按钮仍由模板占位控制；深色模式+移动端。

## 三、验证

1. `python -m py_compile 设备库网页/store.py 设备库网页/server.py app/shared_library.py`
2. 临时目录起服务端（临时端口、`adduser` 建管理员）：
   * 注册 4 次同 IP → 前 3 次 200 且带会话，第 4 次 429 人话；关闭注册 → 403。
   * 上传新库 → status=approved；管理员 hide → 他人列表不可见、本人可见、通知未读+1；
     标记已读后未读=0；delete → 通知 type=deleted；admin_log 有对应记录。
   * `/admin` 页面 200；非管理员访问 403。
3. `QT_QPA_PLATFORM=offscreen` 离屏脚本：
   * 分类视图「全部+各类型+数量」、切换后条数与类型匹配；
   * 上传选择器尺寸/预览列/行高断言；
   * 多选下载合并、头像换账号不串、删除按钮状态（本人可点/他人不可点/管理员可点）。
4. 源码 grep：首页 HTML 无 `login/register/drop/fileInput/library` 关键字；`/library`、`/login` 仍 200。

