# 任务清单：第二轮 7 项需求

> 依据 `spec.md`（`d:\laojuzhitu\.trae\specs\round2-parts-wire-fixes\spec.md`）。全部完成。

## T1 元件列表新增「零部件名称」列（R1）
- [x] `app/main_window.py` 列标题改 5 列「名称 / 零部件名称 / 型号 / 插头型号 / 说明」。
- [x] `_add_part_node`：零部件行 `[p["name"], p["name"], model, "", remark]`。
- [x] `_add_connector_children`：插头行第二列填 `part["name"]`，型号列空，插头型号列保持 `plug_models`。
- [x] 补齐 5 列构造点：空提示行（2 处）、柜子行、未分配柜子行、`_new_group_item`。
- [x] 列宽恢复：保存列数与 `columnCount()` 不一致时忽略并重算。
- 验证：截图确认表头为「名称 / 零部件名称 / 型号」起首三列，A 柜行显示「A柜 | A柜 | 主控制柜」，插头行显示「插头1 | A柜」。

## T2 横向滑条滚轮减速（R2）
- [x] `_PartsTree.__init__`：`_hstep=16`、`horizontalScrollBar().setSingleStep(8)`、`installEventFilter(self)`。
- [x] 新增 `eventFilter`：拦截横向滑条的 `Wheel` 事件，按 16px/格滚动。
- [x] 新增 `wheelEvent`：Shift+滚轮同样 16px/格横向滚动，其余走原生。
- [x] 导入 `QEvent`。
- 验证：模块编译通过；步长逻辑为每格 16px（原为 Qt 默认整行步进）。

## T3 撤销添加导线后连接点残留（R3）
- [x] `SchematicScene.restore_wires(wire_dicts)`：清空导线后从字典重建，不 normalize。
- [x] `add_wire`：入口记录 `before = serialize_wires()`；`undo_callback` 附加 `before` / `after`。
- [x] `MainWindow._apply_undo` 的 `add_wire` 分支：优先 `restore_wires(before/after)`，保留旧分支兜底。
- 验证（无界面脚本）：T 接前 1 根线 → 落线后 3 根（被拆分）→ `restore_wires` 后恢复为 1 根、端点 (0,0)-(300,0)，连接点残留消除。

## T4 重叠红色警告误报（R4）
- [x] `_polyline_overlaps` 默认 `tol=0.6, min_len=4.0`。
- [x] `_overlaps_with_others`、`_pan_overlap` 去掉 `tol=1.5` 传参。
- 验证：间距 1.2px 的平行线新判定返回 `[]`（旧 tol=1.5 会整段误报）；真实重叠（共享 130px）仍返回重叠区间。

## T5 恢复画直线能力（R5）
- [x] 删除画线分支中的共线中途点屏蔽，改为直接 `append(self._snap(pos))`。
- 验证：起点 (0,0) → 中途点 (150,0) → 终点 (300,0) 落线后导线仅 2 个顶点。

## T6 拖动时交点实时跟随（R6）
- [x] `invalidate_wire_crossings` 末尾补 `self.update()`（前景层连接点/交点实时重绘）。

## T7 直线端点仅允许轴向延长（R7）
- [x] `_apply_endpoint_drag`：两顶点直线按 `SchematicScene._straight_info` 锁定另一坐标（h→锁 y，v→锁 x）。
- 验证：水平线端点拖到 (200,160) → 实际落点 (200,100)，未拉成折线；折线导线端点仍可自由拖动。

## T8 验证与清理
- [x] `python -m py_compile app/main_window.py app/canvas.py` 通过。
- [x] `python tests/smoke_test.py` → `smoke test OK`。
- [x] `python main.py --screenshot` 截图核对 5 列与列表布局，临时截图与验证脚本已删除。
