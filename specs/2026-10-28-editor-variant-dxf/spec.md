# 图形化编辑器按符号变体统一 / 文字备注 / DXF 导出 / PDF 图框裁剪

## 1. 背景与现状

- 项目：`d:\laojuzhitu`，PySide6 电气绘图软件。
- `app/device_dialog.py::DeviceLibraryDialog._sym_gui` 目前按 **元件类型** 分流：
  - `category in ("controller", "terminal")` → 逐引脚独立画布；
  - 其余有插头设备（含柜子）→ 逐插头独立画布；
  - 无插头设备 → 整设备单画布。
- `app/db.py` 已有符号变体：`simple`（单体）、`split`（分离）、`terminal`（端子排）、`multipage`（多页分布），并由 `resolve_variant(category, declared)` 解析。
- `app/project_parts.py::PartDialog` 的设备树列出全部设备，端子类设备可被当作普通零部件关联；`TerminalPartDialog._fill_devices` 已只保留 `category == "terminal"`。
- `app/symbol_editor.py::SymbolEditorDialog`：
  - 逐引脚模式已有左侧点位书签（`_pin_mode` / `pin_bookmarks`）；
  - `_show_pin_group` 用 `device_info["category"] == "terminal"` 决定 `{term}` 预览；
  - `_refresh_prop_panel` 为每个字段生成 `QDoubleSpinBox`，无滑条；
  - 颜色编辑使用 `QPushButton("线条颜色"/"填充颜色"/"点位颜色")` + `QColorDialog`。
- `app/canvas.py::SchematicScene` 支持 `select/place/line/crossref/crossblock/find` 模式；`serialize()` / `load_elements()` 只处理 `DeviceItem` 与 `CrossBlockItem`，没有图纸文字备注图元。
- `app/main_window.py::action_export_pdf` 已按 `scene.frame_rect` 渲染到 PDF，但没有 DXF 导出，工具栏也没有文字备注按钮。

## 2. 需求与实现方案

### R1 图形化点位编辑器只由符号变体决定（与端子排、控制器一致）

**文件**：`app/device_dialog.py`、`app/symbol_editor.py`

- `_sym_gui()` 改为先计算
  `variant = resolve_variant(dev.get("category","other"), dev.get("symbol_variant") or "")`，按变体分流：
  - `terminal` / `multipage`：逐引脚独立画布（沿用原控制器/端子排分支），顶部按插头/端子序号分组，左侧点位书签；
  - `split`：若有插头 → 逐插头独立画布；无插头 → 整设备单画布；
  - `simple`：整设备单画布（不再因存在多个插头而拆成逐插头）。
- 端子标号（`1` / `1-2` 前缀）、`dev_info["term"]`、分组标题“端子序号（分组）”、状态栏文案都由 `variant == "terminal"` 决定，而不是 `category == "terminal"`。
- `SymbolEditorDialog` 新增 `self._variant = resolve_variant(...)`；`_show_pin_group` 中 `{term}` 预览改用 `self._variant == "terminal"`。
- 元件类型仅用于设备库分类、默认变体与标签前缀，不再决定编辑器形态。

### R2 只有端子类型零部件可用于“新建端子排”

**文件**：`app/project_parts.py`

- `PartDialog.__init__`：新建零部件（`part is None`）时，从设备树数据中过滤掉 `category == "terminal"` 的设备；编辑已有零部件时保持原有列表，避免历史端子引用无法打开。
- `TerminalPartDialog._fill_devices` 已只列出 `terminal`，保持不变。

### R3 位置调节数字右侧增加滑条

**文件**：`app/symbol_editor.py`

- `_refresh_prop_panel` 中每个属性字段由单个 `QDoubleSpinBox` 改为一行 `[QDoubleSpinBox][QSlider]`：
  - 新增 `self._prop_sliders`（字段 → 滑条）；重建表单时清空。
  - 位置类字段（`x, y, cx, cy, x1, y1, x2, y2, lr_x, lr_y`）范围 `-600..600`；
  - 尺寸类（`w, h, rx, ry`）`1..400`；字号 `size` `1..60`；角度 `rotation` `0..360`。
  - 数字 → 滑条（blockSignals 防回环）；滑条 → 数字（复用现有 `_apply_prop`）。
- 滑条与数字同一行、左对齐，避免面板变宽。

### R4 上方操作栏增加“文字”备注工具

**文件**：`app/canvas.py`、`app/main_window.py`

- `canvas.py` 新增 `TextNoteItem(QGraphicsSimpleTextItem)`：
  - element：`{"type": "text_note", "uid", "x", "y", "text", "size"}`；
  - 可选中/拖动；位置变化写回 `element["x"/"y"]` 并 `mark_dirty()`；
  - 颜色使用 `INK("#212121")`，深色图纸自动适配。
- `SchematicScene`：
  - 新增信号 `text_note_edit = Signal(object)`；
  - 新增模式 `text`：点击空白创建 `TextNoteItem`（位置吸附 `GRID`），发出 `text_note_edit`，随后回到 `select`；光标为 I 型；
  - `select` 模式下双击 `TextNoteItem` 发出 `text_note_edit`；
  - `remove_selected`、`serialize`、`load_elements` 纳入 `TextNoteItem`；`keyPressEvent` 的 Esc 分支加入 `text`。
- `main_window.py`：
  - 工具栏新增“文字”模式按钮（22×22 矢量 `T` 图标），点击进入/退出 `text` 模式；
  - `_style_mode_btns` 增加文字高亮参数，`_on_scene_mode_changed` 与主题切换处同步；
  - 连接 `text_note_edit` 到 `QInputDialog.getText` 编辑备注（多行也可保持单行输入，空文本则删除该备注）。

### R5 颜色修改改为图形色块 + 常用默认色

**文件**：`app/symbol_editor.py`

- 新增常用色常量：红 `#c62828`、橙 `#ef6c00`、黄 `#f9a825`、绿 `#2e7d32`、青 `#0097a7`、蓝 `#1565c0`、紫 `#6a1b9a`。
- 属性面板颜色行改为：
  - 当前颜色色块按钮（18×18，点击打开 `QColorDialog`，显示当前颜色）；
  - 7 个常用色块按钮，点击立即应用；
  - 线条 / 填充 / 点位颜色共用同一套色块行；
  - 色块与“更多…”按钮同一行左对齐，固定尺寸，避免与文字错位。
- 新增 `_apply_stroke_color(hex)` / `_apply_fill_color(hex)` / `_apply_pin_color(hex)`，复用现有颜色写回逻辑；`_pick_prop_color` / `_pick_pin_color` 保留供“当前色块”弹窗使用。

### R6 新增 DXF 导出（全部图纸并排）

**文件**：`app/main_window.py`

- 文件菜单新增“导出 DXF…”，过滤器 `DXF 文件 (*.dxf)`。
- `action_export_dxf()`：
  1. `_save_current_page()`，记录当前页；
  2. 逐页 `_switch_page(pid)`，收集图元到全局坐标：
     - 图框外框矩形（`scene.frame_rect`）；
     - `WireItem._points` 折线，逐段 LINE；
     - `DeviceItem.sceneBoundingRect()` 外框 LINE；
     - `CrossBlockItem` 外框 LINE；
     - `TextNoteItem` → TEXT（文本、位置、字号）；
  3. 每页沿 X 并排：页间距 `100` 场景像素，页宽取 `frame_rect.width()`；
  4. 输出 ASCII DXF R12：`0/SECTION/2/ENTITIES … 0/ENDSEC/0/EOF`，实体为 `LINE`（`10/20/11/21`）与 `TEXT`（`10/20/40/1`），图层 `0`；
  5. 最后恢复原页并刷新图纸树。
- 不依赖 `ezdxf`；坐标 Y 取反以符合 DXF 向上为正。

### R7 PDF 导出严格按图框范围

**文件**：`app/main_window.py`

- `action_export_pdf()` 保持页面尺寸 = `FRAME_SIZES`（mm），渲染目标改为 `QRectF(0, 0, writer.width(), writer.height())`，源矩形 `scene.frame_rect`，`KeepAspectRatio`，先以白底填充再渲染。
- 单页与多页均逐页按各自图框范围输出，不包含图框外的画布空白。

## 3. 验收标准

- `python -m compileall app` 通过。
- `python tests/smoke_test.py` 通过。
- 离屏探针：
  - 变体分流：`terminal/multipage/split/simple` 四种设备进入对应编辑器分支；
  - `PartDialog` 新建时设备树不含 `terminal` 设备，编辑时保留；
  - 文字备注创建 → 序列化 → 重新加载后文本与坐标一致；
  - DXF 文件包含 ENTITIES、每页图框 LINE、末尾 EOF；
  - PDF 文件生成且大小 > 0，页面尺寸与图框比例一致。
- 手工检查：编辑器点位书签、位置滑条、7 色色块、工具栏“文字”、DXF 并排布局、PDF 单/多页图框范围。

## 4. 决策记录

- `simple` 多插头设备统一为整设备单画布，符合“单体符号”语义。
- `split` 保留逐插头独立画布，因为分离符号需要分别绘制线圈/触点。
- `terminal` 变体可作用于非端子类别设备（逐引脚编辑器与端子标号），但元件类型仍保持原分类，仅设备库分类使用。
- DXF 只导出直线/文字基础图元，不导出颜色/线型/填充，满足“图纸并排排列即可”。
