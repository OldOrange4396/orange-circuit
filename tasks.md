# 第四轮 5 项需求 · 任务清单（tasks.md）

> 规格详见 [spec.md](spec.md) 的“第四轮 5 项需求”章节。每完成一项立即 `py_compile`，全部完成后统一冒烟与离屏验证。

## 阶段 A：原理图修复

- [x] **T1 删除元件后左侧列表刷新（需求 1）** — `app/canvas.py`
  - `remove_selected` 中 `wire.get("b", {})` / `get("a", {})` 改为 `(... or {})`（`b=None` 是辅助接线的常态）；
  - 排查同类写法；
  - 验收：删除带辅助接线的插头/点位不抛异常，左侧插头行立即变红。

- [x] **T2 点位连线保持 + 拖动实时延伸（需求 2）** — `app/canvas.py`
  - `_reanchor_point_aux` 不再收缩成一点、不再删除辅助接线；命中导线时只更新 `aux_base` 为网格交点，`points=[base]`；
  - `WireItem.refresh` 保持“点位→接入点”连线；
  - `WireItem.paint` 在 `aux_base` 存在时始终绘制接入点实心点（含零长度情形）；
  - 确认 `_device_moved` 拖动中刷新 aux 导线；
  - 验收：放线上有点、拖动中/松手后都有线；交点网格化、无多余孤点。

## 阶段 B：线号标注

- [x] **T3 标注按钮三角 + 自动标注前缀（需求 3）** — `app/main_window.py`
  - `_mode_icon("annotate")` 追加右侧向下小三角；
  - `AutoAnnotateDialog` 增加“线号前缀”（`QLineEdit`，默认 W）与 `prefix()`；
  - `_enter_annot_mode` 传前缀；`_auto_annotate_wires(scope, prefix)` 按 `前缀+数字` 编号；
  - 验收：三角可见；输入 A 后线号 A1/A2…，不受 W 影响。

## 阶段 C：线束图

- [x] **T4 右键平移 + 滚轮缩放 + 与原理图同步（需求 4）** — `app/harness_window.py`
  - 新增 `_HarnessView(QGraphicsView)`：代理画布、右键拖动平移、滚轮 0.2–4 倍缩放、统一处理拖放；
  - `_build_ui` 中间列替换 `QScrollArea` 为 `_HarnessView`；
  - 帧/内容尺寸变化时 `view.sync_canvas()`；
  - `refresh()` 删除原理图已失效的卡片（`_connector_info` 为 None）；`_restore_pending_cards` 跳过失效项；
  - 验收：平移/缩放正常；原理图删除插头后线束图卡片与左侧树同步消失。

- [x] **T5 更大图框 + 左上导航 + 多线束 + 红绿状态（需求 5）** — `app/harness_window.py`
  - 图框范围上限 20000（spin、canvas clamp、内容尺寸、加载校验）；
  - 左侧树上方加线束下拉导航与“新建线束”；
  - `harness_state` 升级为 `{version:2, active, harnesses:[...]}`，旧格式自动迁移；
  - `_save_active_into_doc` / `_activate_harness` / `_clear_cards` / `_new_harness`；
  - `_used_connector_keys()` 跨全部线束统计；`_populate_tree` 插头行绿/红着色，拖入/删除后即时更新；
  - 验收：可新建/切换多线束且各自独立保存；插头拖入任一线束后所有线束下均为绿，未拖入为红。

## 阶段 D：整体验证

- [x] **T6 编译 + 冒烟 + 离屏验证**
  - `python -m py_compile app/canvas.py app/main_window.py app/harness_window.py` → exit 0；
  - `python tests/smoke_test.py` → exit 0；
  - 离屏脚本覆盖 T1/T2/T3/T4/T5 的验收断言（使用 `study/ceshi4.ocdb` 副本）；
  - `python main.py --screenshot <临时 png>` 核对标注按钮三角。

## 依赖关系

- T1 与 T2 都改 `app/canvas.py`，先 T1（删除路径）再 T2（辅助接线逻辑）。
- T3 独立，可与 T1/T2 并行。
- T4 是 T5 的基础（视图容器先换，再改多线束状态与导航）。
- T6 必须在全部完成后执行。

***

# 第六轮 1 项需求 · 任务清单

> 规格详见 [spec.md](spec.md) 的“第六轮 1 项需求”章节。

## 阶段 E：引脚定义列

- [x] **T7 数据库新增 definition 字段** — `app/db.py`
  - 主库 `SCHEMA.pins` 与 `glib.pins` 建表加 `definition TEXT NOT NULL DEFAULT ''`；
  - `_ensure_columns` 的 `specs` 加 `"pins"`；通用库迁移检查 `glib.pins` 并 ALTER；
  - `add_pin(..., definition="")`、`update_pin` 允许 `definition`、`copy_device` 复制 definition；
  - 验收：旧工程打开后 `PRAGMA table_info(pins)` 含 definition；写入/读回正常。

- [x] **T8 引脚表扩为三列（针脚号 / 引脚定义 / 说明）** — `app/device_dialog.py`
  - `pin_table = QTableWidget(0, 3)`；表头与端子排表头（`_apply_term_terms`）同步；
  - 列宽策略：第 0 列 ResizeToContents，第 1、2 列 Stretch，`setStretchLastSection(False)`；
  - `_load_pins` 三元组读取；`_pin_cell_changed` 字段映射 `("number", "definition", "description")` 并做越界保护；
  - 验收：三列显示与编辑落库；端子排表头正确；旧工程定义列为空。

## 阶段 F：说明文字调用引脚定义/说明

- [x] **T9 占位符扩展** — `app/canvas.py`
  - `fill_label_placeholders` 增 `pin_def`/`pin_desc` 参数与替换键；
  - `DeviceItem._pin_meta(pid)` 按 pin_id 查 definition/description；
  - `_paint_template_pin_labels` 逐引脚传入；`_paint_part_labels` 仅单引脚实例传入；
  - 验收：`{pin_def}`/`{pin_desc}` 在图纸按引脚替换，空值不留悬空分隔符。

- [x] **T10 图形化编辑器支持新占位符** — `app/symbol_editor.py` + `app/device_dialog.py`
  - `_LabelDialog.PLACEHOLDERS`/`TERMINAL_PLACEHOLDERS` 增 `pin_def`/`pin_desc`，按钮改 `QGridLayout` 每行 2 个；
  - `SymbolEditorDialog` 新增 `pin_meta=None`，按当前预览引脚维护 `_preview_pin_meta`（单点位/模板多插头/分离多插头/切换预览插头四处赋值）；
  - `_label_preview` 传 `pin_def`/`pin_desc`；`_PinLabelItem` tooltip 补说明；
  - `_add_label` scope 判定纳入两个新占位符；
  - `_sym_gui` 构造 `pin_meta` 并在三条路径（逐引脚 / 分离符号 / 单画布）传入，`dev_info["plugs"]` 补首引脚 `pin_def`/`pin_desc`；
  - 验收：编辑器插入按钮→预览即时显示；保存后图纸一致。

## 阶段 G：整体验证

- [x] **T11 编译 + 冒烟 + 离屏验证**
  - `python -m py_compile app/db.py app/device_dialog.py app/canvas.py app/symbol_editor.py` → exit 0；
  - `python tests/smoke_test.py` → exit 0；
  - 离屏脚本覆盖 T7–T10：迁移、库读写、三列表格、占位符替换、编辑器预览；
  - 人工核对真实工程插入占位符并保存后的图纸渲染。

## 依赖关系

- T7 必须先于 T8、T10（字段存在后界面与编辑器才能读写）。
- T9 与 T8 独立，可与 T8 并行；T10 依赖 T9（共用 `fill_label_placeholders`）。
- T11 必须在 T7–T10 全部完成后执行。

***

# 第七轮 3 项需求 · 任务清单

> 规格详见 [spec.md](spec.md) 的“第七轮 3 项需求”章节。

- [x] **T12 交叉跳线只画一个半圆弧（需求 1）** — `app/canvas.py` + `app/main_window.py`
  - 交叉记录新增 `side`（画在横线侧 / 竖线侧），方向同时读取两根线的 `cross_dirs`；
  - 新增 `_is_arc_owner`（uid 较小一方画弧），避免两根线各画半弧拼成整圆；
  - `paint` 缺口按 `side` 挖在对应线段上，画弧只由归属方画一个；
  - `toggle_crossing_dir` 按 `side` 取反；右键菜单只留“切换跳线方向”一个选项；
  - 验收：十字交叉只有一个半圆弧，两个方向可切换，菜单只有一个选项。

- [x] **T13 图纸导航不显示零部件文件夹（需求 2）** — `app/main_window.py`
  - `PageTree.reload` 过滤 `kind in ("part", "parts_doc")`；
  - 验收：新建柜内零部件文件夹后图纸导航不新增同名节点。

- [x] **T14 零部件右键“移动到”文件夹（需求 3）** — `app/main_window.py`
  - `_build_device_list_menu` 零部件分支新增“移动到”子菜单（本柜子全部零部件文件夹 + 当前勾选 + 移出文件夹）；
  - 新增 `_move_part_to_folder`：写 `part_folder_id` 并同步 `cabinet_id/mounting`，清缓存并刷新列表；
  - 验收：移动后零部件出现在目标文件夹下，柜内/柜外同步正确；移出后回到未分类。

- [x] **T15 编译 + 冒烟 + 离屏验证**
  - `python -m py_compile app/canvas.py app/main_window.py app/db.py` → exit 0；
  - `python tests/smoke_test.py` → exit 0；
  - 离屏脚本覆盖 T12–T14（单弧/方向切换、导航过滤、移动到文件夹）。

# 第八轮 6 项需求 · 任务清单

> 规格详见 [spec.md](spec.md) 的“第八轮 6 项需求”章节。

- [x] **T16 删除柜子同步清理跨接点/跨接块导航（需求 1）** — `app/main_window.py`
  - `_delete_cabinet` 重置 `page_tree` 的跨接点/跨接块选中记忆，`reload()` 后立即调用 `_refresh_cross_ref_tree()`；
  - 验收：删除柜子后导航中的跨接点/跨接块不再包含该柜子页面，最后一页删除后汇总为空。

- [x] **T17 元件列表名称去掉括号计数（需求 2）** — `app/main_window.py`
  - `_fill_device_list` 的“柜内零部件 / 柜外零部件 / 文件夹 / 未分类”四类节点去掉 `（数量）` 后缀；
  - 手动输入的柜子名、文件夹名、零部件名、设备名保持原样；
  - 验收：元件列表第一列不再出现 `（n）`。

- [x] **T18 主操作页面右键只用于平移（需求 3）** — `app/main_window.py`
  - `_canvas_menu` 入口直接返回，不弹任何菜单、不改变选中；
  - 删除无调用方的 `_crossing_menu/_wire_menu/_device_menu/_blank_menu`；
  - 验收：空白/导线/元件/交叉点右键单击均无菜单，右键拖动仍可平移。

- [x] **T19 设置左侧导航间距放宽（需求 4）** — `app/main_window.py`
  - `SettingsDialog.__init__` 设置根布局边距/间距、`nav` 宽度 210、`nav.setSpacing(4)`、item padding `9px 12px`；
  - 验收：分类行高与行间距明显放大，文字不贴边。

- [x] **T20 全局字体大小（需求 5）** — `app/main_window.py` + `main.py`
  - `SettingsDialog` 新增字号控件（8–24 pt，默认 `ui/font_size`）与 `result_font_size()`；
  - `MainWindow._apply_font_size` 设置 `QApplication` 默认字体并刷新元件列表/图纸导航；
  - `main.py` 启动时读取并应用已保存字号；
  - 验收：字号修改立即生效，重启后保持。

- [x] **T21 中英文切换（需求 6）** — 新增 `app/i18n.py`、`app/i18n_en.py`，接入 `main.py` 及各 UI 模块
  - `i18n`：`lang/set_lang/tr/trf/install/apply_tree/retranslate_all`，Show 事件过滤器覆盖运行期菜单/对话框/消息框，原文与英文双存；
  - `i18n_en.py`：扫描 `app/*.py` 中文系统字面量生成 `EN_MAP`，动态数量用 `trf` 模板；
  - `SettingsDialog` 新增“界面语言”页（中文/English）；
  - `action_settings` 接受后立即切换语言并刷新主窗口、图纸导航、元件列表、已打开窗口；
  - 不翻译用户输入名称、线号、备注及画布图纸文字；
  - 验收：英文模式下全部系统文案为英文，用户输入保持原文；切回中文完整恢复。

- [x] **T22 编译 + 冒烟 + 离屏验证**
  - `python -m py_compile app/main_window.py app/db.py app/canvas.py app/i18n.py app/i18n_en.py main.py` → exit 0；
  - `python tests/smoke_test.py` → 输出 “smoke test OK”；
  - 离屏脚本覆盖 T16–T21：柜子删除后跨接点清空、元件列表无括号计数、右键无菜单、设置导航间距、字号生效、中英文切换与还原。

***

# 第七轮 7 项需求 · 任务清单

> 规格详见 [spec.md](spec.md) 的“第七轮 7 项需求”章节。P0 已在前一轮完成。

- [x] **T23 共享库列表精简（需求 4）** — `app/shared_library.py`
- [x] **T24 零件类型中文化（需求 6）** — `设备库网页/server.py`
- [x] **T25 上传选择窗口缩小并放大预览（需求 7）** — `app/shared_library.py`
- [x] **T26 注册无验证码 + IP 限流 + 自动登录（需求 2）** — `store.py`/`server.py`/`shared_library.py`
- [x] **T27 审核、通知、管理员后台、操作日志（需求 3）** — `store.py`/`server.py`/`library.html`/`shared_library.py`
- [x] **T28 首页改为开发记录（需求 1）** — `设备库网页/index.html`
- [x] **T29 编译 + 服务端联调 + 离屏 UI + 首页 grep 验证**

