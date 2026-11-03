# 导线线号标注 / 图标 / 设置 / 端子放置修复规格

## 目标
按用户 10 项反馈逐一修复。所有改动限定在 `d:\laojuzhitu`，不新增业务文档。

## 范围与精确改动

### A. `app/canvas.py`

#### A1. 删除导线时同步取消点位辅助线（需求 1）
- 新增 `SchematicScene.collect_aux_dependents(removed_uids)`：
  - 递归收集 `wire.get("aux_base")` 的 `uid` 属于 `removed_uids`（或宿主已不存在）的辅助导线，返回 `WireItem` 列表。
- 新增 `SchematicScene.prune_aux_wires(removed_uids=None)`：
  - 循环收集并 `removeItem` 上述辅助线，返回是否有删除；调用后置空 `_pin_conn_cache`、`invalidate_wire_crossings()`、`update()`、`elements_changed.emit()`。
- `remove_selected()`：记录本次删除的所选 `WireItem` 与“与删除元件相连的 WireItem”的 uid，全部删除后调用 `prune_aux_wires(uids)`。
- `remove_wire(wire_uid)`：删除前收集该线的辅助依赖，一并删除；undo 记录新增 `"aux_wires": [wire dict...]`。
- `remove_device()`：删除与设备相连导线后调用 `prune_aux_wires(removed_uid 集合)`，并把被连带删除的辅助线 dict 并入现有 `"wires"` undo 快照。
- `load_elements()` 末尾调用 `prune_aux_wires()`，清理历史遗留的“宿主已删除”辅助线。
- `main_window._apply_undo` 的 `remove_wire` 分支：`reverse=False` 时同时用 `addWire_from_dict` 恢复 `rec.get("aux_wires")`。

#### A2. 画线轴向容错（需求 2）
- 新增常量 `AXIS_TOL = 18.0`（约 2 格；仅用于“近似水平/垂直”判定）。
- 新增 `SchematicScene._axis_lock_point(anchor, p)`：
  - `|dy| <= AXIS_TOL` 且以水平位移为主 → 返回 `(p.x, anchor.y)`；
  - `|dx| <= AXIS_TOL` 且以垂直位移为主 → 返回 `(anchor.x, p.y)`；
  - 否则原样返回。
- `mousePressEvent` 的 `mode == "line"` 普通折点分支：由 `self._line_pts.append(self._snap(pos))` 改为先 `_snap` 再 `_axis_lock_point(self._line_anchor(), snap)`。
- `mouseMoveEvent` 中画线预览 `_line_hover` 的计算同样套用 `_axis_lock_point`，保证预览与落点一致。
- `_axis_point_on_wire` 已有同轴优先逻辑，不改。

#### A3. 线标可选中 / 可修改 / 可删除（需求 6、7）
- 新增 `WireAnnotItem(QGraphicsItem)`：
  - 构造参数 `owner`（`WireItem`）；`setFlag(ItemIsSelectable)`，`setZValue(owner.zValue() + 0.4)`。
  - `update_geometry(mid, lines, font)`：计算斜杠 + 三行文字矩形，`prepareGeometryChange()`。
  - `boundingRect()`：文字矩形外扩 3px。
  - `shape()`：斜杠线段 + 文字矩形描边（`QPainterPathStroker` 宽度 3），保证可点选。
  - `paint()`：`INK()` 自适应底色；先画 45° 斜杠，再画 线号/颜色/线径 三行；选中时文字区画淡蓝底 + 蓝色虚线框。
  - 不实现拖动，位置由 `owner.refresh()` 重算。
- `WireItem.__init__` 增加 `self._annot_item = None`。
- `WireItem.refresh()` 在 `_sync_cross_marker()` 后调用 `self._sync_annot_mark()`。
- `WireItem` 新增：
  - `_annotation_mid()`：最长线段中点（从 `_paint_designation_label` 提取）。
  - `_annotation_lines()`：`[线号, 颜色文字, 线径文字]`，逻辑沿用原绘制。
  - `_sync_annot_mark()`：辅助线（`aux_base`）或无线号时删除已有标注子图元；否则创建/更新 `WireAnnotItem`。
  - 删除 `_paint_designation_label()` 及其在 `paint()` 中的调用（绘制迁移到 `WireAnnotItem`）。
- `SchematicScene.mouseDoubleClickEvent`（select 模式）：在 `WireItem` 判定前增加
  `if isinstance(it, WireAnnotItem): self.wire_annotate_requested.emit(it.owner); accept; return`。
- `SchematicScene.remove_selected()`：先把 `WireAnnotItem` 收集为 `annot_marks`；对每个：
  - 清除其 `owner.wire` 的 `wire_designation`、`annot_color`、`annot_width`，`owner.refresh()`，`removeItem(mark)`，`changed = True`。
- `WireItem.wire` 数据模型保持：`wire_designation`（同线束共享）、`annot_color`、`annot_width`（每处标注独立）。

#### A4. 相连导线共用线号 / 标注不丢失（需求 5、6）
- `add_wire()`：补默认属性后，若新线无 `wire_designation` 且非辅助线，查找与其重叠/端点相接的已有 `WireItem`；若其有 `wire_designation`，复制 `wire_designation`、`annot_color`、`annot_width` 到新线。
- `_merge_endpoint_pair()`：跨接名继承后，对 `wire_designation`/`annot_color`/`annot_width` 做同样“w1 缺失则继承 w2”。
- `_merge_collinear_partial()` 已调用 `it._inherit_pins_from(w)`；在 `_inherit_pins_from` 中加入上述三项的缺失继承。
- `_split_wire_at()` 现有 `attrs` 已携带标注字段，保持；新增注释说明。

### B. `app/main_window.py`

#### B1. 设置界面（需求 3）
- `SettingsDialog.__init__`：`self.nav.setFixedWidth(150)` → `190`；`QListWidget` 项内边距沿用 QSS，不改主题。
- “线号标注”页：
  - 移除 `QPlainTextEdit` 颜色编辑器，改为 `QTableWidget(0, 1)`：
    - 表头 `["颜色名称"]`；`horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)`；`verticalHeader().setVisible(False)`；`setSelectionBehavior(SelectRows)`；`setEditTriggers` 允许双击编辑。
    - 初始行来自 `load_wire_color_texts()`。
    - 下方按钮行：`添加颜色`（追加可编辑空行并进入编辑）、`删除选中`（删除选中行）。
  - `result_wire_colors()` 改为读取表格第 0 列，过滤空值。
  - imports 增加 `QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView`。
- 线束图数量控件：
  - 新增 `_ArrowSpin(QWidget)`：内部 `QSpinBox` + 右侧上下两个 `QToolButton`（每个约 12×11），箭头用 `QPainter` 自绘（上三角/下三角），点击分别 `stepUp()`/`stepDown()`；提供 `value()`、`setValue()`、`setRange()`、`setSuffix()` 代理。
  - `SettingsDialog._spin()` 返回 `_ArrowSpin`，默认 `setSingleStep(1)`。
  - 删除 `self.sp_har_table_cols.setSingleStep(4)`，确保所有数量控件每次只加减 1。
  - `result_harness()` 读取接口保持 `.value()` 不变。
- 两个主题 QSS 均补充（可选，若自绘按钮已足够则不加）：`QSpinBox { padding-right: 14px; }`，避免文字压住按钮。

#### B2. 线号标注工具栏图标（需求 4）
- 重写 `_mode_icon("annotate")`：
  - 24px 视觉：一条水平导线（y≈16），中部 45° 斜杠；右上方圆角矩形标签（描边）内含两条短横线（代表线号/线径文字）。
  - 保留右下角小三角，表示展开子模式菜单；使用 `_pen(1.5)`、抗锯齿、`INK` 无关的传入 `col`。
- 保持 `_refresh_tool_icons` 对 `annotate` 的调用逻辑不变。

#### B3. 对齐 / 均分图标（需求 8）
- `_align_icon(kind)` 完全重绘，抗锯齿打开，画在 20×20：
  - `h`：水平线 `(1,10)-(19,10)` 穿过三个空心圆，圆心 `(3,10),(10,10),(17,10)`，半径 2.4。
  - `v`：竖直线 `(10,1)-(10,19)` 穿过三个空心圆，圆心 `(10,3),(10,10),(10,17)`，半径 2.4。
  - `hdist`：三个空心圆横向排列 `(3,10),(10,10),(17,10)`，无参考线，间距相同；可加两条极短间距刻度。
  - `vdist`：三个空心圆纵向排列 `(10,3),(10,10),(10,17)`，无参考线，间距相同。
- 保留 `_refresh_tool_icons` 分支不变。

#### B4. 线号标注对话框（需求 6）
- `WirePropertiesDialog.__init__` 增加参数 `lock_designation=False`：
  - 为真时 `self.ed_design.setReadOnly(True)`，`setToolTip("同一条线已有线号，整束共用；此处只能修改线径/颜色")`；
  - 表单上方增加提示 `QLabel("该线束已有线号：X（不可修改线号，可单独修改线径）")`。
- `_annotate_wire_bundle(wire_item)` 重写：
  - `bundle = wire_item._connected_wires() or [wire_item]`；
  - `existing = 第一个非空 wire_designation`；
  - `template = dict(wire_item.wire)`，若 `existing` 则 `template["wire_designation"]=existing`；
  - `dlg = WirePropertiesDialog(template, self, annotate=True, lock_designation=bool(existing))`。
  - `delete_requested`：仅清除被点击导线的 `wire_designation`/`annot_color`/`annot_width`，提示“已删除该处线标”。
  - 应用：
    - 被点击导线：写入 `wire_designation`、`annot_color`、`annot_width`。
    - 若原本无 `existing`：整束所有导线写入相同 `wire_designation` 与 `annot_color`；各自 `annot_width` 未设置时取对话框值，已设置则保留。
    - 若原本有 `existing`：线号不改；只更新被点击导线的颜色/线径（其他线标保持各自的线径）。
  - 所有 bundle 导线 `refresh()`；保持现有 before/after 快照与 undo。

#### B5. 双击导线修改整束线号
- 导线双击处理函数（`wire_double_clicked` 槽，约 `_edit_wire_props`）：
  - 若 `ed_design` 值变化：对 `wire_item._connected_wires()` 全部写入新 `wire_designation` 与 `annot_color`；各线保留自己的 `annot_width`。
  - 全部 `refresh()` 后 `invalidate_wire_crossings()`。

#### B6. 端子排：移除自动排序，仅保留放置（需求 10）
- 删除 `TerminalSortDialog` 类（约 1632-1671）。
- 工具栏端子按钮：
  - 将 `_MenuModeButton` 改为普通 `QToolButton`（沿用 32×28、20px 图标），不再挂 `terminal_menu`；tooltip 改为“端子排：点击进入端子排放置”。
  - 删除“端子排自动排序”菜单项。
- `_enter_terminal_tool(mode, from_menu=False)`：删除 `mode == "sort"` 分支（约 4012-4024），只保留 `place`；更新 docstring。
- 删除 `_sort_terminals()` 与 `_sort_terminal_elements()`。
- `_apply_undo()`：删除 `if op == "terminal_sort"` 整段；`_op_label` 删除 `"terminal_sort"` 项。
- 全局搜索确认无 `TerminalSortDialog`、`_sort_terminals`、`terminal_sort` 残留。

### C. `app/canvas.py`：端子放置同高监测（需求 10）
- 新增 `WireItem.segment_orientation_at(pos, tol=2.0)`：返回 `"h"`/`"v"`/`None`，用于判断吸附点所在导线段方向。
- `SchematicScene.mouseMoveEvent` 的 `mode in ("place", "terminal_place")`：
  - **始终**计算 `other = self._nearest_pin_of_other(self._mouse_pos, ALIGN_TOL)`；
  - 若 `other` 存在：设置 `self._place_align_guide = (other_y, min_x, max_x)`（橙色虚线）。
  - 导线吸附：
    - `found = self._nearest_wire_point(...)`；
    - 若有 `found` 且 `other` 存在且吸附段为垂直段 → `snap = QPointF(found.x, guide_y)`；
    - 若吸附段为水平段 → 保留 `found`，但仍显示同高虚线；
    - 若只有 `found` → 用 `found`；若只有 `other` → `snap = (grid x, guide_y)`。
  - 端子放置时 `_place_snap` 使用上述结果。
- `mousePressEvent` 的 `terminal_place` 分支：`pos` 优先 `_place_snap`；否则网格吸附后若 `_place_align_guide` 存在则 `y = guide_y`。
- `_nearest_pin_of_other` 保持仅比较引脚中心 y，符合“只判断引脚中心高度”。

### D. `app/symbol_editor.py`：柜子图形化点位坐标不一致（需求 9）
- 根因：`_SymbolScene.serialize()` 把坐标减去虚线框中心后始终写 `frame_x=0/frame_y=0`；柜子多插头编辑器在多个页签间共享图形，但各页签各自归一化到自己的虚线框中心，虚线框被拖动后点位与图形原点不一致。
- 修复：
  - `serialize(w, h)` 不再平移 shapes/pins/labels，直接保存编辑器场景绝对坐标；
  - 写出 `out["frame_x"] = float(fx)`、`out["frame_y"] = float(fy)`（虚线框中心，`frame_pos()` 返回值）；
  - 更新函数注释：图纸端 `canvas.normalize_symbol_origin()` 会以 `frame_x/frame_y` 为原点平移，因此图纸与编辑器相对位置一致。
- `load_from(symbol)` 已按绝对坐标恢复并读取 `frame_x/frame_y`，无需改动；旧数据（`frame_x=0`、坐标已归一化）仍兼容。

## 验证
1. `python -m py_compile app/canvas.py app/main_window.py app/symbol_editor.py app/harness_window.py main.py`
2. 离屏冒烟：`$env:QT_QPA_PLATFORM="offscreen"; python main.py --screenshot "$env:TEMP\smoke.png"`（退出码 0）
3. 逐项人工核对 1-10，重点：
   - 删除标注过点位的导线后，点位恢复默认色、辅助线消失；
   - 画线轻微偏移仍为直线；
   - 设置页左侧更宽、颜色表可增删、数量控件有上下箭头且步进 1；
   - 标注线号后连接新线，线号仍在；同一线第二处标注时线号只读；
   - 线标可单击选中、双击修改、Delete 删除；
   - 对齐/均分为圆圈样式；
   - 柜子编辑器点位在虚线框内且图纸一致；
   - 端子放置吸附垂直线束时仍显示橙色同高虚线，且无自动排序入口。

## 需要确认
请批准后开始实施；实施中若发现 `_inherit_pins_from`、画线预览 `_line_hover` 等具体位置与上述描述有差异，按等价逻辑落地并在 `tasks.md` 勾选。
