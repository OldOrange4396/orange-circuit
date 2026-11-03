# 第六轮任务清单（Tasks）

> 前置：`spec.md` 已获用户确认后开始。

## T1 起始页浅橘按钮（R1）
- [x] `main_window.py` `_style_welcome()` 深/浅两套 `welcomePrimary` 改为 `#ffe3cf` 底 + `#b24610` 字 + hover `#ffd5b5`。
- [x] 离屏检查起始页按钮样式串包含 `#ffe3cf`。

## T2 工具栏底色（R2）
- [x] `_paint_mode_btn()` 浅色未选中：`bg=#eef1f5`、`border=#dbe4f0`、`hover=#e2ecf8`。
- [x] 新增 `_paint_icon_btn()`，对导入图形、撤销/重做、旋转、镜像、删除/缩放/适应、对齐按钮应用统一底色。
- [x] `_apply_theme()` 后重新应用；`btn_import_img` 有底色。

## T3 图纸导航去掉「零部件说明」（R10）
- [x] `PageTree.reload()` 过滤 `kind == "parts_doc"` 文件夹（含子级）。
- [x] `_folder_item()` 去掉特殊文案分支。
- [x] 断言 PageTree 中无文本“零部件说明”节点。

## T4 Shift 等比缩放（R4）
- [x] `canvas.ShapeItem`：按下记录 `_resize_base`；Shift 时按原宽高比取较大缩放。
- [x] `canvas.ImageItem`：Shift 时按原图比例缩放，保持 `_orig_pm` 比例。
- [x] `symbol_editor._ResizeMixin`：新增 `_begin_resize` / `_shift_adjust` 钩子。
- [x] `_RectItem` / `_EllipseItem` / `_LineItem` 实现等比（直线保持角度）。
- [x] 离屏断言：Shift 缩放后宽高比与初始一致（容差 0.5）。

## T5 图片素材（R3）
- [x] `db.delete_image_asset_cascade(asset_id)`：扫描 pages.elements、删除匹配图片、再删素材。
- [x] `db.update_image_asset_data(asset_id, blob)`。
- [x] `_delete_selected_asset()` 改用级联删除；当前页移除 ImageItem 并落盘；确认文案更新。
- [x] 新增 `ImageAssetDialog`（旋转/翻转/亮度/对比度/重置/保存），素材双击与右键“编辑图片…”打开。
- [x] `ImageItem.reload_pixmap()`；保存后刷新当前页同 asset 图片。
- [x] `ImageItem.contextMenuEvent` → `scene.image_context`；右键菜单含“恢复默认尺寸”（最长边 160、GRID 取整）、“编辑图片…”、“删除”。
- [x] 离屏断言：删除素材后两页均无该 asset 的 ImageItem；恢复默认尺寸后 `w/h` 符合 160 上限。

## T6 无柜子 / 有柜子模式（R5）
- [x] `main_window._load_project_mode/_save_project_mode`（QSettings `project_mode/<工程路径>`，默认 `cabinet`）。
- [x] `_fill_device_list()`：`mode == "none"` 时不显示“未分配柜子”，不显示柜内/柜外分组，零部件直接顶层。
- [x] `_add_divider()` 无柜子模式提示并返回；`_sync_divider_button()` 禁用分界线按钮。
- [x] `CabinetManagerDialog`（project_parts.py）顶部“项目模式”单选；无柜子模式禁用柜子操作；写 QSettings 并经 `library_changed` 刷新主窗口。
- [x] 无柜子模式新建零部件始终 `cabinet_id=None, mounting="cabinet"`。
- [x] 离屏断言：无柜子模式元件列表无“未分配柜子”节点；有柜子模式行为不变。

## T7 顶部「柜内外分界线」按钮（R6）
- [x] `_divider_icon()`：横线 + 上方 IN + 下方 OUT。
- [x] `btn_divider` 加入主工具栏，点击调用 `action_add_divider`，登记 `_icon_buttons` / `_toolbar_lock_widgets`。
- [x] `_sync_divider_button()` 在有柜子模式启用、无柜子模式置灰；启动、开工程、切模式后调用。

## T8 镜像文字不翻转（R7）
- [x] 新增 `_UprightTextPainter`（仅重写 drawText，其余透传）。
- [x] `DeviceItem.paint()` 在 `_mirror_x/_mirror_y` 时包装 painter。
- [x] 目视/离屏：镜像后文字方向正常、位置随镜像移动。

## T9 设置窗口左侧分类（R8）
- [x] `SettingsDialog` 改为左 `QListWidget`（5 类）+ 右 `QStackedWidget`（5 页），默认 760×560。
- [x] 现有 GroupBox 迁入对应页，控件与取值逻辑不变；底部按钮保留。
- [x] 离屏断言：列表 5 项、stack 5 页。

## T10 工具栏条目级拖动排序（R9）
- [x] 新增 `_ReorderToolBar`：10px 阈值拖拽、`actionGeometry` 计算插入点、`removeAction/insertAction`。
- [x] `_build_toolbar` / `_build_wire_toolbar` 改用该类；每个 widgetAction 设置 `tb_key`。
- [x] `_apply_toolbar_order` 恢复 `ui/toolbar_order_main` / `ui/toolbar_order_wire`；`order_changed` 与 `closeEvent` 保存。
- [x] `_reset_window_layout()` 清除顺序键并恢复默认。
- [x] 离屏断言：手动设置顺序后保存再恢复，`tb_key` 顺序一致。

## T11 验证与清理
- [x] `python -m py_compile app\\main_window.py app\\canvas.py app\\symbol_editor.py app\\db.py app\\project_parts.py`
- [x] `python tests\\smoke_test.py`
- [x] 运行离屏断言脚本（全部 PASS）
- [x] 截取起始页/主界面/设置窗口/无柜子模式截图复核
- [x] 删除临时脚本与截图
- [x] 清理 QSettings 污染（`ui/toolbar_order_*`、`ui/project_mode/*`、保持 `theme=light`）
- [x] 向用户汇报
