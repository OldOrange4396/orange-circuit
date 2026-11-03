# 第七轮任务清单（Tasks）

> 前置：`spec.md` 已获用户确认后开始。

## T1 起始页历史项目点击反馈（R1）
- [x] `main_window.py` `_style_welcome()`：`welcomeList::item:hover` 增加浅橘色系背景（深色主题用半透明浅色），`::item:selected` 使用更明显的选中底色与文字色。
- [x] 确认历史条目行内控件仍透明、可双击打开；键盘选中同样有反馈。

## T2 项目模式入库 + 无柜子项目基础（R2/R3）
- [x] `db.py` 增加 `get_setting/set_setting`、`get_project_mode/set_project_mode`、`get_none_cabinet_id`、`create_none_cabinet`、`has_regular_cabinet`、`migrate_orphan_parts`。
- [x] `create_none_cabinet()`：仅当无普通柜子；无柜子项目已存在则返回其 id；写入 `project/none_cabinet_id` 与 `project/mode=none`；不创建设备库虚拟柜体。
- [x] `migrate_orphan_parts()`：`cabinet_id` 为空的零部件 → 有柜子时迁入第一个柜子“柜内”，否则创建无柜子项目并迁入；`Database.__init__` 末尾调用。
- [x] `project_parts.py` `load_project_mode/save_project_mode` 改为读写工程 settings，并读取一次旧 QSettings 键做迁移。
- [x] `CabinetManagerDialog`：无柜子模式下隐藏/禁用“新建柜子”，模式切换改用 DB 存储；“无柜子项目”作为柜子记录展示且可确认删除（删除后模式回 `cabinet`）。
- [x] `PartDialog`：存在无柜子项目时视为 `_no_cabinet`，`result_fields()` 固定写入无柜子项目柜子 id、`mounting="cabinet"`。

## T3 元件列表取消“未分配柜子”（R2/R3）
- [x] `_fill_device_list()` 删除 `orphans` / `未分配柜子` 节点分支；`_fill_device_list_none()` 改为在“无柜子项目”柜子节点下平铺零部件。
- [x] 右键菜单：空白/根节点提供“新建柜子…”与“新建无柜子项目”；互斥时禁用并提示；无柜子项目节点下只提供“新建零部件 / 新建端子排”。
- [x] `_new_part` / `_new_terminal_part` 移除 `unassigned=True` 路径；无柜子时先提示创建无柜子项目或柜子。
- [x] `_build_device_list_menu` 删除 `orphan` 分支；`_delete_cabinet` 对“无柜子项目”删除后重置模式并刷新。

## T4 线号标注（R4）
- [x] `canvas.py` `WireItem.paint()`：在有 `wire_designation` 且为本线束标注代表线时，绘制 `线号 · 线径 · 颜色名` 标签（白底、不旋转、避让线宽）。
- [x] `canvas.py` 新增 `annotate` 模式：点击导线 → 发出 `wire_annotate_requested(wire_item)` 信号；`apply_mode_cursor` 增加标注光标。
- [x] `main_window.py` 新增 `WireAnnotateDialog`（线号、线径/线宽、颜色，可复用现有导线属性控件）。
- [x] 新增 `_enter_wire_annot_mode(mode)`、`_annotate_wire_bundle(wire_item)`：整线束应用属性，仅代表线 `annot_show=True`。
- [x] 新增 `_auto_annotate_wires(scope)`：当前页/当前柜子全部图纸；按线束顺序分配 `W1..Wn`，跳过已有线号；写入 `wire_annotate` 撤销记录（before/after wires）。
- [x] `_apply_undo` / `_op_label` 支持 `wire_annotate`。
- [x] `_build_toolbar()` 新增线号标注按钮（主图标手动模式，小三角菜单选择手动/自动），登记 `_icon_buttons` 与排序 key。

## T5 端子排放置与自动排序（R5a）
- [x] `canvas.py` 新增 `terminal_place` 模式与红色圆点自定义光标；点击发出 `terminal_point_requested(QPointF)`。
- [x] `main_window.py` 新增 `_terminal_parts()` 与端子排选择对话框（默认取元件列表当前端子排）。
- [x] 新增 `_enter_terminal_tool(mode)`：放置模式设置待放端子排、按“端子序号从大到小 + 引脚自然顺序”计算未使用点位；每次点击放置一个引脚实例。
- [x] 新增 `_placed_terminal_keys()`（当前页已放置点位集合）与放置完成提示、Esc 退出恢复光标。
- [x] 新增 `TerminalSortDialog`：选择端子排、方向（左→右递增/右→左递增）、范围（当前页面/当前柜子全部图纸）。
- [x] 新增 `_sort_terminals(part_id, direction, scope)`：按页面顺序 + 横坐标重排已放置实例的端子序号（多层端子按层分别排序），写回 `elements` 并刷新；写入可撤销记录。
- [x] `_build_toolbar()` 新增端子排按钮与两种模式菜单，登记图标与排序 key。

## T6 线束图窗口（R5b）
- [x] 新增 `app/harness_window.py`：`HarnessWindow`（左树 + 右图形区）、拖放 mime、插头卡片、刷新与移除。
- [x] 左树内容：柜外零部件插头 + 柜子插头（柜本体设备插头），按零部件分组展示。
- [x] 卡片绘制：线束端插头图示（`db.get_connector_image`，无图占位）+ 表格标题“零部件名称 + 插头名称 + 插头母端型号” + 行“引脚名称 / 线号 / 线径 / 颜色”。
- [x] 线号/线径/颜色从工程所有页面的 `wires` 中按“元素 uid + 引脚 key”反查；未接线显示 `—`。
- [x] `_build_toolbar()` 新增“线束图”按钮，点击打开/前置窗口。

## T7 验证与清理
- [x] `python -m py_compile app\main_window.py app\canvas.py app\db.py app\project_parts.py app\harness_window.py`
- [x] `python tests\smoke_test.py`
- [x] 离屏断言：R1 样式、R2 无“未分配柜子”、R3 互斥与持久化、R4 标注/撤销、R5a 放置顺序与排序、R5b 卡片数据。
- [x] 离屏截图复核起始页 / 元件列表（无柜子项目）/ 线号标注 / 线束图窗口。
- [x] 删除临时脚本与截图；确认未污染真实 QSettings。

# Task Dependencies
- T3 依赖 T2（项目模式与无柜子项目 API）。
- T4、T5、T6 互相独立，可在 T2/T3 完成后并行。
- T7 依赖 T1–T6。
