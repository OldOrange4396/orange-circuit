# 第六轮界面与交互修正 —— 技术规格（Spec）

## 背景与范围
用户本轮提出 10 条需求，集中在「起始页可见性、工具栏底色、图片素材、等比缩放、柜子模式、镜像文字、设置窗口、工具栏排序、图纸导航」。本轮只改 UI 与交互，不改数据库文件格式（无柜子模式标志存 QSettings，不写入 .ocdb）。

涉及文件：
- `app/main_window.py`：起始页样式、工具栏、设置窗口、元件列表、素材库、图片菜单、柜子模式、图纸导航。
- `app/canvas.py`：ShapeItem / ImageItem 等比缩放与图片右键、镜像文字不翻转、图片默认尺寸。
- `app/symbol_editor.py`：图形化编辑器内矩形/椭圆/直线 Shift 等比缩放。
- `app/db.py`：删除素材级联清理图纸图片、素材图片数据更新。
- `app/project_parts.py`：柜子管理窗口增加项目模式选择。

## 需求与实现设计（决策完备）

### R1 起始页「新建工程」浅橘背景
文件：`app/main_window.py` → `_style_welcome()`（约 L2302-2356）。
- 深色、浅色两套 `primary` 样式都改为：
  - 背景 `#ffe3cf`，文字 `#b24610`，无边框，圆角 8px，字号 14px，字重 600。
  - hover 背景 `#ffd5b5`；pressed 背景 `#ffc9a0`。
- 其余 secondary / 列表样式不动。

### R2 工具栏按钮统一底色（画线 / 跨接 / 查找 / 文字 / 矩形 / 椭圆 / 导入图形）
文件：`app/main_window.py` → `_paint_mode_btn()`（约 L3016-3033）。
- 浅色主题未选中改为：`bg="#eef1f5"`, `border="#dbe4f0"`, `hover="#e2ecf8"`，菜单分隔线 `#dbe4f0`。
- 深色主题保持 `#3c3f41 / #555555 / #4a4d4f`；选中态保持浅红。
- 新增 `_paint_icon_btn(btn, dark)`：给所有 `setAutoRaise(True)` 的图标按钮（导入图形、撤销/重做、旋转、镜像、删除/缩放/适应、对齐）应用同一套底色/圆角/hover。
- 在 `_build_toolbar()` 末尾对所有已登记按钮（`self._icon_buttons` 中的按钮 + `self._toolbar_lock_widgets` 中未被前者的 QToolButton）调用一次；主题切换（`_apply_theme`）时重新调用。
- `btn_import_img` 尺寸与模式按钮统一为 32×28（当前 28×28 可保留，但必须应用底色）。

### R10 图纸导航删除「零部件说明」
文件：`app/main_window.py` → `PageTree.reload()` / `_folder_item()`（约 L1501-1550）。
- `reload()` 构造 `children` 前过滤 `kind == "parts_doc"` 的文件夹（顶层与子级都不再挂到树）。
- `_folder_item()` 删除 `"零部件说明" if kind == "parts_doc"` 的特殊文案分支（保留通用 `folder["name"]`）。
- 数据库里的 parts_doc 文件夹与页面仍保留（不删数据），只是导航不展示。
- 元件列表「说明」列保持不动（用户原话指图纸导航）。

### R4 所有缩放手柄支持 Shift 等比
文件：`app/canvas.py` → `ShapeItem`（L3528-3696）、`ImageItem`（L3699-3825）。
- `ShapeItem.mousePressEvent`：开始缩放时记录 `self._resize_base = (w, h)`。
- `ShapeItem.mouseMoveEvent`：当 `event.modifiers() & Qt.KeyboardModifier.ShiftModifier` 且 `_resize_base` 有效：
  - `scale = max(new_w / base_w, new_h / base_h)`（取较大相对变化，避免缩成 0）；
  - `w = max(GRID, round(base_w * scale / GRID) * GRID)`，`h` 同理；
  - 仍保持左上角固定（图形原点）。
- `ImageItem.mousePressEvent` / `mouseMoveEvent`：同样记录 `_resize_base`；Shift 时按原图宽高比（优先 `_orig_pm` 比例）计算 `w`，`h = w * orig_h / orig_w`；不做网格吸附（与原行为一致）。
- 文件：`app/symbol_editor.py` → `_ResizeMixin`（L316-390）。
  - `mousePressEvent` 启动缩放时调用新钩子 `_begin_resize(key)`（子类可覆盖，默认记录 `self._resize_base`）。
  - `mouseMoveEvent` 若按住 Shift 且 `_resize_base` 有效，调用 `self._shift_adjust(key, p)`，默认返回 `p`。
  - `_RectItem`（L393-413）/`_EllipseItem`（L433-453）：`_begin_resize` 记录 rect；`_shift_adjust` 按原宽高比取较大缩放。
  - `_LineItem`（L474-493）：`_begin_resize` 记录 line；`_shift_adjust` 保持原方向，把鼠标位移投影到原单位向量，长度 = 投影长度（最小 4），端点 = 固定端点 + 单位向量 * 长度。

### R3 图片素材：删除级联、配置页、右键恢复默认尺寸
文件：`app/db.py`
- 新增 `delete_image_asset_cascade(asset_id)`：
  1. 遍历 `pages` 表（`SELECT id, elements FROM pages`），JSON 解析 `elements`；
  2. 删除 `type == "image"` 且 `asset_id == aid` 的元素；
  3. 有变化则 `UPDATE pages SET elements=?`；
  4. 最后 `delete_image_asset(aid)`。
- 新增 `update_image_asset_data(asset_id, blob)`（`UPDATE image_assets SET data=?`），并保留名称。

文件：`app/main_window.py`
- `_delete_selected_asset()`：确认文案改为“图纸中已放置的该图片也会一并删除”；改调 `delete_image_asset_cascade`；然后从当前 `scene` 移除对应 `ImageItem`，落盘 `_save_current_page()`，刷新素材列表。
- 新增 `ImageAssetDialog`（QDialog，放在 main_window.py 类区）：
  - 左侧预览（自适应），右侧控件：旋转 90° 按钮、水平翻转、垂直翻转、亮度滑条（-100..100）、对比度滑条（-100..100）、重置、保存/取消。
  - 编辑基于 `db.get_image_asset` 返回的原图；保存时 PNG 编码后调用 `update_image_asset_data`。
  - 打开入口：素材列表双击（`self.asset_list.itemDoubleClicked`）与右键菜单“编辑图片…”（`_asset_menu` 增加动作）。
  - 保存后刷新素材缩略图；当前页已放置同一 asset 的 `ImageItem` 需要替换 `_orig_pm` 并 `_rescale()`（`ImageItem.reload_pixmap(pm)`）。
- 右键图片：`canvas.ImageItem` 增加 `contextMenuEvent` → `scene_ref.image_context.emit(self, event.screenPos())`；`SchematicScene` 增加 `image_context = Signal(object, object)`。
- `main_window` 连接 `image_context` → 弹出菜单：
  - 「恢复默认尺寸」→ `ImageItem.reset_default_size()`（最长边 160px、取整到 GRID，与 `create_image_item` 默认一致）；
  - 「编辑图片…」（按 asset_id 打开配置页）；
  - 「删除」→ `scene.removeItem` + 落盘。
- `ImageItem` 新增 `reset_default_size()` 与 `reload_pixmap(pm)`。

### R5 无柜子 / 有柜子模式
存储：QSettings 键 `project_mode/<工程绝对路径或 demo>`，值 `"cabinet"` / `"none"`，默认 `"cabinet"`。
文件：`app/main_window.py`
- 新增 `_load_project_mode()` / `_save_project_mode(mode)`；`open_project` 后刷新。
- `action_cabinets()` 打开 `CabinetManagerDialog` 后重新读取模式并刷新：`page_tree.reload()`、`refresh_device_list()`、`_sync_divider_button()`、`_switch_page`/空页回退。
- 无柜子模式（`mode == "none"`）：
  - `_fill_device_list()`：不显示「未分配柜子」节点，也不显示柜内/柜外分组；所有 `list_project_parts()` 结果直接作为顶层零部件节点（按原文件夹逻辑改成单级、无文件夹分组）。
  - `action_add_divider()` / `_add_divider()`：直接提示“当前为无柜子模式，不区分柜内/柜外，无需添加分界线”。
  - `_sync_divider_button()`：顶部「柜内外分界线」按钮置灰。
  - 新建柜子入口禁用（柜子管理窗口中）。
- 有柜子模式：完全保持现有逻辑（柜子顶层 + 柜内/柜外 + 未分配柜子分组 + 分界线）。
- 新建零部件时，无柜子模式一律 `cabinet_id=None, mounting="cabinet"`，不生成任何占位柜子。

文件：`app/project_parts.py` → `CabinetManagerDialog`
- 顶部增加「项目模式」单选：有柜子模式 / 无柜子模式，读取并写入 QSettings（与主窗口同一键）。
- 无柜子模式下隐藏/禁用“新建柜子”“分配柜子”等柜子操作，显示说明文字。
- 关闭时通过现有 `library_changed` 信号通知主窗口刷新。

### R6 顶部「柜内外分界线」按钮
文件：`app/main_window.py` → `_build_toolbar()` 与新增 `_divider_icon()`。
- 新增图标按钮 `self.btn_divider`，图标：中间一条水平横线，线上方文字 `IN`，线下方文字 `OUT`（20×20 矢量绘制，颜色随主题）。
- 点击 → `self.action_add_divider()`。
- 工具提示：“添加柜内/柜外分界线（仅限有柜子模式）”。
- `_sync_divider_button()`：`mode == "cabinet"` 时启用，否则 `setEnabled(False)`；在启动、切换工程、切换模式后调用。
- 登记到 `_icon_buttons` 与 `_toolbar_lock_widgets`，并支持 R9 排序。

### R7 镜像只翻位置，文字不翻转
文件：`app/canvas.py`
- 新增 `_UprightTextPainter` 代理类（模块级，靠近 `INK`）：包装真实 `QPainter`，仅重写 `drawText`。
  - `drawText(QRectF, flags, text)` / `drawText(QPointF, text)` / `drawText(QRect, ...)`：以文本矩形中心或文本基点为中心，`save → translate(a) → scale(sx, sy) → translate(-a) → drawText → restore`。
  - 其余方法通过 `__getattr__` 透传。
- `DeviceItem.paint()`（L1062）开头：若 `self._mirror_x or self._mirror_y`，把 `painter` 包装为 `_UprightTextPainter(painter, sx, sy)`，后续整段绘制与嵌套方法（`_paint_symbol_shapes`/`_paint_part_labels`/`_paint_pin_markers` 等）都使用该代理。
- 效果：图形、点位、文字位置按镜像移动；文字字形方向保持正常，不再左右/上下反向。
- 引脚出线方向（`pin_points` 中 `dx/dy` 取反）保持现状。

### R8 设置窗口左侧分类导航
文件：`app/main_window.py` → `SettingsDialog`（L662-830）。
- 布局改为：`QHBoxLayout`（左导航 + 右内容），窗口默认 `760×560`，最小 `680×480`。
- 左侧 `QListWidget`（固定宽 150）分类：
  1. 外观配色（程序底色 / 图纸显示）
  2. 元件列表（显示设置）
  3. 起始页（背景图）
  4. 窗口与布局（复位按钮）
  5. 快捷键（列表）
- 右侧 `QStackedWidget`，每页放现有 GroupBox（`box_bg` / `box_draw` → 页1，`box_parts` → 页2，`box_home` → 页3，`box_win` → 页4，`box_key` → 页5）。控件与取值逻辑不变。
- 底部保留“重置为默认 / 取消 / 确定”；左侧列表切换仅 `setCurrentIndex`。
- 保存/取消/复位逻辑保持原样（`result_reset_layout()` 等）。

### R9 顶部操作栏条目级拖动排序
文件：`app/main_window.py`
- 新增 `_ReorderToolBar(QToolBar)`：
  - `installEventFilter` 对加入的 QWidget 监听 `MouseButtonPress/MouseMove/MouseButtonRelease`。
  - 按下左键记录起点；移动超过 10px 且按下时在按钮/控件上（QToolButton / QPushButton），进入“重排”状态，`event.accept()` 并显示拖动光标；否则放行给原控件（保证点击正常）。
  - 移动时按 `actionGeometry(act)` 的中心 x 与鼠标 x 计算插入位置；`removeAction(act)` 后 `insertAction(before_act, act)`（只重排 widgetAction，separator 保持原位）。
  - 释放时结束重排并 `emit order_changed`。
- `_build_toolbar()` / `_build_wire_toolbar()` 使用 `_ReorderToolBar`；每个 `addWidget` 返回的 QAction 设置 `setProperty("tb_key", key)`（如 `line`/`cross`/`find`/`text`/`rect`/`ellipse`/`import_img`/`undo`/`redo`/`rotate`/`mirror_h`/`mirror_v`/`delete`/`zoom_in`/`zoom_out`/`fit`/`align_h`/`align_v`/`align_hdist`/`align_vdist`/`divider`；导线栏 `wire_color`/`wire_width`/`wire_type`）。
- 顺序持久化：`QSettings` 键 `ui/toolbar_order_main` / `ui/toolbar_order_wire`，值为 `tb_key` 列表。
  - 构建完成后调用 `_apply_toolbar_order(tb, key)`：把存在的 action 按保存顺序 `removeAction` + `addAction` 依次重排。
  - `order_changed` → 保存当前顺序；`closeEvent` 也保存一次。
- `_reset_window_layout()` 中清除这两个键，并按构建默认顺序重建（复位后调用 `_apply_toolbar_order` 或直接重建工具栏后应用空顺序）。
- 与 `saveState/restoreState` 兼容：位置恢复后再应用条目顺序。

## 非目标
- 不修改 .ocdb 表结构；不迁移已有工程。
- 不改跨页/导线/符号编辑的核心算法。
- 不新增菜单栏入口（图片配置从素材库进入）。

## 验证计划
1. `python -m py_compile app\\main_window.py app\\canvas.py app\\symbol_editor.py app\\db.py app\\project_parts.py`
2. `python tests\\smoke_test.py`
3. 离屏断言脚本（临时，验证后删除）：
   - 起始页按钮样式包含 `#ffe3cf`；
   - 浅色主题下模式按钮样式含 `background:#eef1f5`；
   - `PageTree` 中不存在文字为“零部件说明”的节点；
   - `ShapeItem` 按住 Shift 拖动后宽高比与初始一致；
   - 删除素材后当前页与另一页的 `ImageItem` 均消失；
   - 无柜子模式下 `_fill_device_list` 无“未分配柜子”节点；
   - 镜像 `DeviceItem` 的文字绘制使用 `_UprightTextPainter`；
   - 设置窗口左侧列表 5 项、右侧 `QStackedWidget` 5 页；
   - 工具栏 `tb_key` 顺序保存/恢复后一致。
4. `QT_QPA_PLATFORM=offscreen` 截图：起始页、主界面工具栏、设置窗口、无柜子模式元件列表。
5. 清理临时脚本/截图；恢复本次测试改写的 QSettings（`theme=light`、`ui/toolbar_order_*` 删除、`ui/project_mode/*` 删除、不残留测试工程）。

## 风险与回滚
- 条目拖拽排序可能干扰按钮点击：设置 10px 阈值，未超阈值不拦截。
- 镜像文字代理只包裹 `DeviceItem.paint`，影响范围可控；如异常可整体回退该包装。
- 图片级联删除会改动工程页面数据：先操作 DB 再刷新场景，删除前必须用户确认。
- 无柜子模式为 QSettings 开关，异常时可把键改回 `cabinet` 恢复原行为。

## 验收
以上 R1-R10 全部实现、验证计划全通过后，向用户汇报并附截图要点。需要用户确认本 spec 后才开始改代码。
