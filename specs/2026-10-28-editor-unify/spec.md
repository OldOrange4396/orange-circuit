# 规格说明：暗色修复 + 图形化点位编辑器统一（2026-10-28）

## 1. 目标

一次性解决用户提出的 10 项问题，核心目标有两个：

1. 黑色模式下所有相关界面（元件列表端子/序号、图形化点位编辑器左侧书签、编辑器工具栏图标）不再出现白色块；
2. 图形化点位编辑器在所有设备类型上操作方式统一（说明可引用占位符、不自动塞插头名称、柜子不再特化），并补齐插头双端型号、手动符号变体、自定义设备类型、单体符号单插头限制、虚线框可移动。

## 2. 现状与根因（已确认）

| 编号 | 根因位置 |
|---|---|
| 1 | `app/main_window.py` `_PinChip.__init__`（约 L128–160）硬编码浅绿/浅红背景，暗色切换后 `refresh_device_list()` 重建仍为浅色 |
| 2 | `app/symbol_editor.py` `SymbolEditorDialog.__init__` 中 `pin_bookmarks.setStyleSheet(...)`（约 L1424–1428）硬编码 `#fafafa` |
| 3 | `app/symbol_editor.py` `_editor_icon()`（约 L1037–1149）固定 `#37474f` / `#212121` / `DEFAULT_PIN_COLOR`，未走 `_ink()` |
| 4 | `app/symbol_editor.py` `_FrameItem`（约 L659–728）`ItemIsMovable=False`，`mousePressEvent` 非手柄区域 `event.ignore()`；且 `set_frame_size` 总是重建在原点 |
| 5 | `app/device_dialog.py` `_sym_gui()` 中 `cabinet` 走 `template_mode=True` 的特殊分支（约 L1017–1064），与普通多插头设备不一致 |
| 6 | `app/db.py` `SYMBOL_VARIANTS` 含 `("auto", "自动按类别判定")`；`NewDeviceDialog` 无变体选择 |
| 7 | `app/device_dialog.py` `_load_connectors()` 仅对 `terminal` 限制 1 个插头；`db.add_connector` 同样只拦 terminal |
| 8 | `app/db.py` connectors 只有 `model` 一列；`app/canvas.py` `fill_label_placeholders` 只有 `{plug}`；`_LabelDialog.PLACEHOLDERS` 写“插头型号” |
| 9 | `app/db.py` 类型仅来自模块常量 `CATEGORIES`，无持久化自定义类型 |
| 10 | `app/symbol_editor.py` `_add_label` 仅 `_template_mode or _pin_mode` 允许占位符；`_load_tab` 的模板分支自动补 `{pin}` 与 `"{name}-{plug}-{pin}"` 标题 |

## 3. 逐项设计（文件 → 函数 → 改动）

### R1 暗色：元件列表端子/序号色块
文件：`app/main_window.py`
- `_PinChip.__init__`：在方法内 `from . import canvas as _canvas`，按 `_canvas.DARK_CANVAS` 选择两套 QSS：
  - 已放置：亮色保持现状；暗色 `background:#1b3a20; color:#81c784; border:1px solid #43a047`。
  - 未放置：亮色保持现状；暗色 `background:#3a1d1d; color:#ef9a9a; border:1px solid #e57373`。
- 主题切换无需额外代码：`_apply_theme()` 已调用 `refresh_device_list()`（L4181–4182）重建全部 chip。

### R2 暗色：编辑器左侧点位书签
文件：`app/symbol_editor.py`
- `SymbolEditorDialog.__init__`：用局部变量 `dark = DARK_CANVAS`（从 `.canvas` 导入模块后读取）生成两套样式：
  - 暗色：`QListWidget{...background:#232323;border:1px solid #4a4a4a;}`、`item{border-bottom:1px solid #3a3a3a;}`、`item:selected{background:#4a2a2a;color:#ff8a80;border-left:3px solid #d32f2f;}`。
  - 亮色：沿用现有样式。

### R3 暗色：工具栏操作图标
文件：`app/symbol_editor.py`
- `_editor_icon(kind)`：`col = _ink("#37474f")`；`number` 分支的描边 `_ink("#212121")`、填充 `_ink(DEFAULT_PIN_COLOR)`；其余颜色同步改为 `_ink(...)`。`_ink` 已按 `DARK_CANVAS` 反相。

### R4 虚线框可移动
文件：`app/symbol_editor.py`
- `_FrameItem.__init__`：`self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)`，保留 `Selectable=False`。
- `mousePressEvent`：手柄区进入缩放；其余区域调用 `super()` 以支持拖动；仍不参与选择。
- `mouseMoveEvent`（缩放）：`sp` 用 `self.mapFromScene(event.scenePos())`，宽高按 `round(x*2/SHAPE_GRID)*SHAPE_GRID` 计算，支持框已偏移。
- `mouseReleaseEvent`：缩放结束仍回调 `_on_frame_resized(w,h)`；拖动结束调用 `scene.mark_dirty()`。
- `_SymbolScene.set_frame_size(w, h)`：重建前记录旧 `frame_item.pos()`，重建后恢复（默认 0,0）；新增 `frame_pos()` 返回值。
- `_SymbolScene.serialize(w,h)`：额外输出 `frame_x`、`frame_y`（虚线框左上角场景坐标，取整）。
- `_SymbolScene.load_from(data)`：保存 `self._frame_pos = (data.get("frame_x",0), data.get("frame_y",0))`；`_load_tab` 在 `set_frame_size` 后调用 `frame_item.setPos(...)`。
- `SymbolEditorDialog._on_frame_size_changed/_on_frame_resized`：继续调用 `set_frame_size`，位置自动保留。
- `SymbolEditorDialog._fit_view`：以 `frame_item.sceneBoundingRect()` 参与自适应范围。
- 兼容：`app/canvas.py` 不读取 `frame_x/frame_y`，图纸渲染仍按 `w/h` 居中，已有数据无影响。

### R5 柜子编辑器去特化
文件：`app/device_dialog.py` `_sym_gui()`
- 将 `cabinet` 移出 `if cat in PIN_LEVEL_CATEGORIES` 的模板分支：
  - `cat == "controller" or cat == "terminal"` 仍走逐引脚独立画布（不变）；
  - `cabinet` 与普通多插头设备一致：走 `conns` 分支——每个插头独立画布，`connector_symbols` 由 `self.db.get_connector_symbol(c["id"])`（缺失时 `_auto_symbol_for_connector`）提供，保存时对每个 connector 调 `set_connector_symbol`。
- 仍保留 `dev_info` 供占位符使用；`lbl_sym_mode` 文案改为“按插头独立符号”。
- 渲染兼容：`PIN_LEVEL_CATEGORIES` 保持不变（canvas 行为不动）；`app/canvas.py` `DeviceItem` 的 `is_cabinet` 分支保持现状（柜体仍读 `cabinet_symbol`）。

### R6 符号变体手动选择
文件：`app/db.py`
- `SYMBOL_VARIANTS` 删除 `("auto", ...)`。
- `create_device(..., symbol_variant="simple", ...)`：默认改为 `simple`。
- `resolve_variant(category, declared)` 保持兼容：`declared` 为空或 `auto` 时仍按 `_VARIANT_AUTO_MAP` 解析（旧工程/旧数据可正常显示）。
文件：`app/device_dialog.py`
- `DeviceLibraryDialog._load_device`（读 `symbol_variant` 处）：若值为 `auto`，用 `resolve_variant(category, "auto")` 选中对应项；用户不改则下次自动保存时写入具体变体。
- `NewDeviceDialog`：新增 `cb_variant`（遍历 `SYMBOL_VARIANTS`，默认 `resolve_variant(category, "")`），新增表单行“符号变体:”；`_on_add` 传 `symbol_variant=self.cb_variant.currentData()`；`cb_cat` 变化时联动刷新默认变体（仅当用户未手动改过）。

### R7 单体符号仅允许一个插头
文件：`app/device_dialog.py` + `app/db.py`
- `_load_connectors`：`variant = resolve_variant(dev.get("category"), dev.get("symbol_variant"))`；`limited = variant in ("simple", "split")` 或 `category == "terminal"`；已有 1 个时禁用 `b_add_conn`，tooltip 分别为“单体符号只能有 1 个插头”/端子排原文案。
- `_add_conn`：同条件提前拦截并 `QMessageBox.warning`，不再调用 db。
- `db.add_connector`：读取 `category, symbol_variant`，`resolve_variant` 为 `simple/split` 且 `n>=1` 时 `raise ValueError("单体符号只能有 1 个插头；如需多个请把符号变体改为分离符号或多页分布。")`；terminal 逻辑保留。

### R8 插头型号拆为零件端 / 线束端
数据层 `app/db.py`：
- 主库与 `glib` 的 `connectors` 建表都增加 `model_wire TEXT NOT NULL DEFAULT ''`。
- `_ensure_columns()` 的 `connectors` 规格增加 `("model_wire", "TEXT NOT NULL DEFAULT ''")`；`_attach_global()` 后对 `glib.connectors` 单独执行同样的 `ALTER TABLE`（存在性检查）。
- `update_connector(connector_id, model=None, model_wire=None)`：两字段独立更新，`None` 表示不动，兼容现有位置参数调用。
- `add_connector(device_id, model="", model_wire="", allow_extra=False)`。
- `get_device_full` 已用 `SELECT *`，自动带出新字段；`list_devices`/预览按需读取。
渲染层 `app/canvas.py`：
- `fill_label_placeholders(..., plug="", wire_plug="", ...)`，替换表增加 `("wire_plug", wire_plug)`。
- 所有调用处（`_paint_part_labels` / `_paint_template_pin_labels` / `_paint_terminal` 等）在能拿到 connector 时传 `wire_plug=conn.get("model_wire", "")`；device 级模板传 `""`。
编辑器 `app/symbol_editor.py`：
- `_LabelDialog.PLACEHOLDERS` 改为：`("name","零部件名称")`、`("plug","零件端插头型号")`、`("wire_plug","线束端插头型号")`、`("pin","引脚序号")`、`("term","端子序号")`、`("part","柜内零部件名称")`。
- `_label_preview` 传 `wire_plug=info.get("wire_plug","")`。
- `_load_tab` 切插头时同时设置 `_device_info["plug"] = c.get("model","")`、`_device_info["wire_plug"] = c.get("model_wire","")`；`_on_preview_plug_changed` 同步。
- 工具栏说明提示文案改为“{plug}零件端插头型号 {wire_plug}线束端插头型号”。
设备库 UI `app/device_dialog.py`：
- `conn_table` 改为 2 列，表头 `["零件端插头型号","线束端插头型号"]`。
- `_load_connectors` 两列都写值并把 connector id 存入两列 `UserRole`。
- `_conn_cell_changed(row,col)`：col 0 → `update_connector(cid, model=text)`；col 1 → `update_connector(cid, model_wire=text)`。
- `_add_conn` 默认 `model=f"插头{n}"`，`model_wire=""`。
- `app/library_panel.py::_preview`：插头行显示 `插头 {model}（线束端 {model_wire or '未命名'}）（N 针）`（无 model_wire 时保持原格式）。
- 测试兼容：`tests/smoke_test.py` 现有对 `connectors[-1]["model"]` 的断言保持不变。

### R9 设备类型可自定义新建
文件：`app/db.py`
- 新增设置键 `categories/custom`，值为 `{"key": "label"}`。
- `Database.list_categories()`：返回 `CATEGORIES + 自定义项`（去重，保持顺序）。
- `Database.add_custom_category(label)`：生成稳定 key `custom_<8位序号>`，写入设置，同步追加到模块级 `CATEGORIES`、`CATEGORY_NAMES`，并 `TAG_PREFIX.setdefault(key, "P")`；返回 `(key, label)`。
- `Database` 在 `_ensure_schema`/打开工程后调用 `_load_custom_categories()`，把已存类型补进模块级字典（存在才补，避免重复）。
- 新建时 `add_connector`/`create_device` 无需改动，category 只是文本。
文件：`app/device_dialog.py`
- `DeviceLibraryDialog` 基本信息“元件类型”行改为 `QHBoxLayout`：`cb_cat` + `QPushButton("新建类型…")`；点击 `QInputDialog.getText` 取名称，`db.add_custom_category` 后重建 `cb_cat` 并选中新类型。
- `NewDeviceDialog`：同样加“新建类型…”按钮，重建 `cb_cat` 并选中新类型。
- `fill_device_tree`/`_fill_category_nodes` 改用 `db.list_categories()`（`fill_device_tree` 已接收 `db` 时直接用；无 db 时退回模块 `CATEGORIES`）。
- 未知类型回退显示原始 key（`CATEGORY_NAMES.get(k, k)`）。

### R10 全部设备编辑器操作统一
文件：`app/symbol_editor.py`
- 删除 `_load_tab` 中“模板点位自动补 `{pin}` 说明”和“自动加 `{name}-{plug}-{pin}` 标题”两段（约 L1912–1930）。保留仅“按现有 labels 刷新预览”。
- `_add_label`：`placeholders_ok = True`（所有模式），说明文字一律按 `_PinLabelItem` 保存（含 `scope`），不再生成普通 `_TextItem`；`_LabelDialog` 的 `allow_placeholders` 参数保留但恒为 True。
- `_LabelDialog` 删除“普通符号编辑…”提示分支（不再出现）。
- `normalize_label_template` 不变（继续兼容旧模板标题）。
- 结果保存：`_SymbolScene.serialize` 已输出 `labels`；单画布/多插头/单点位三种模式的 `result_dict` 已覆盖，无需改结构。
- 柜子去特化后，所有设备都走“添加说明 → 插入占位符”的同一入口。

## 4. 兼容与迁移

- 旧工程 connectors 自动补 `model_wire` 列；为空时行为等同旧版。
- 旧 `symbol_variant='auto'` 仅在 UI 显示时解析，不改库；用户一旦保存基本信息即写为具体变体。
- 旧模板符号（`pin_template*`）保留读取：端子排/控制器仍可载入旧数据；柜子改为读取 connector 符号，若旧柜子仅有 `pin_template`，首次打开编辑器时以第一个插头符号为初始内容（`get_connector_symbol` 为空则 `_auto_symbol_for_connector`）。
- 编辑器保存的 `frame_x/frame_y` 只影响编辑器内虚线框位置，图纸渲染不变。

## 5. 验收步骤

1. `python -m compileall -q app` 无语法错误。
2. `python tests/smoke_test.py` 全绿（含插头 model 断言）。
3. 离屏探针（临时脚本，完成后删除）：
   - 暗色 `_PinChip` 采样像素非白色；
   - 暗色编辑器 `pin_bookmarks` 背景 ≈ `#232323`；
   - 暗色 `_editor_icon("label")` 前景像素为浅色（> 180）。
4. 手工/自动检查：
   - 虚线框可拖动且保存重开位置保留；
   - 柜子编辑器顶部按插头分页、每页独立图形；
   - 变体下拉无“自动”，新建设备可选变体；
   - simple/split 设备添加第二个插头被禁用并提示；
   - 插头表两列可编辑，图纸说明 `{plug}`/`{wire_plug}` 分别显示；
   - 自定义类型出现在元件类型下拉与设备树分组；
   - 所有设备“说明”对话框都能插入占位符，且不再自动出现插头名称标题。
5. 清理 `tests/_probe_dark_*.py` 与 `tests/_probe_dark_*.png`。

## 6. 风险

- R5 柜子渲染链路：canvas 柜体分支读 `cabinet_symbol`，编辑器改为 connector 符号后，柜体放置的显示可能不随编辑更新。本规格只统一编辑器入口，渲染保持现状；若验收发现柜体图形不更新，再单独调整 canvas 柜体分支为“优先 connector 符号，回退 cabinet_symbol”。
- R8 字段改名会影响 `library_panel` 预览与任何直接读 `conn["model"]` 的代码；已逐一列出修改点。
