# 任务清单（2026-10-29）

> 按依赖顺序执行；每完成一项立即用 `TodoWrite` 勾选，并在该项末尾跑一次编译校验。

## T1. R3 跨接模式光标复位（小改，先做）
- [x] `app/canvas.py`：`SchematicView.apply_mode_cursor()`；`SchematicScene.set_mode` 改为调用它。
- [x] `app/canvas.py`：中键/右键平移的按下、释放统一走 `viewport()` + `apply_mode_cursor()`。
- [x] `app/main_window.py`：`_enter_mode`/`_enter_cross_mode` 结束后 `self.view.setFocus()`；新增 `MainWindow.keyPressEvent` 处理 Esc。
- 验证：离屏探针 crossref→select 光标为箭头；compiled。

## T2. R2 跨接块文字全部可调 + 去来源页标签
- [x] `CrossBlockItem`：`label_offsets` 支持 `name`/`spec`；新增 `name_rect()/spec_rect()`；`paint/boundingRect` 使用；新增 `_hide_all_text`。
- [x] `CrossBlockLabelDialog`：`_hide_all_text=True`；增加 name/spec 拖动句柄；`result_offsets` 覆盖新键。
- [x] `PageTree._rebuild_cross_blocks`：子节点只显示 `summary`，页名放 tooltip/UserRole。
- 验证：离屏探针偏移与句柄键；树文本不含页名。

## T3. R4 跨接块点位网格 + 连接变色
- [x] `point_local_positions()` 点位 x 吸附 `GRID`。
- [x] `paint()` 用 `connected_pin_refs()`/`pin_refs` 判定连接色 `pin_color_connected`。
- [x] `invalidate_wire_crossings()` 追加 CrossBlockItem 刷新。
- 验证：探针断言 pin_points 全为 10 的倍数、连接判定命中。

## T4. R5 颜色透明度
- [x] `app/canvas.py`：`pick_color_alpha`、`color_to_str`。
- [x] `main_window.pick_color_grid`：alpha 滑条 + 预览；自定义色走 `pick_color_alpha`。
- [x] `SettingsDialog._pick_color`、`WirePropertiesDialog._pick_color`、`TextNoteDialog._pick_color` 改造。
- [x] `CrossBlockDialog._sync_bg_btn` 预览用 rgba()。
- [x] `symbol_editor.py` 3 处颜色对话框改造。
- 验证：`color_to_str` 9 位；`pick_color_grid` 返回值可解析。

## T5. R7 关于
- [x] `action_about` 文案改“制作人：老橘”。
- [x] 帮助菜单移除独立的“设计人：老橘”占位项（不在帮助菜单新增选项）。
- 验证：文案断言。

## T6. R1 查找连通（核心）
- [x] `MainWindow._wire_component(seed_uid, seed_page_id)`：并查集 + 6 条合并规则（含跨接块规范名）。
- [x] `_on_wire_found` 改用 `_wire_component`，删除旧闭包。
- 验证：三线跨页用例 + 十字相交排除。

## T7. R8 删除柜子
- [x] `db.delete_project_part`：安全端点取值，修复 `a=None` 崩溃。
- [x] `db.delete_cabinet`：按页面清理 nets/dividers/archives/pages，再删文件夹。
- [x] `_delete_cabinet`：确认文案、保存当前页、try/except、缓存与高亮清理。
- 验证：复现用例删除成功且相关数据清空；smoke 通过。

## T8. R6 正式版
- [x] `action_archive_page`：发布前 `QMessageBox.question`。
- [x] `SchematicScene.archive_banner` + `drawForeground` 顶部说明。
- [x] `_open_archive_view` 设置 banner；`action_close_archive`/`_switch_page` 清除。
- 验证：No 不发布；查阅时 banner 含名称与“无法修改”。

## T9. R9 PDF 导出
- [x] 新增 `PdfExportDialog`（复选页面、全选/全不选）。
- [x] `action_export_pdf` 重写：选页、亮色强制、渲染提示、清理高亮/选择、仅切换选中页、finally 恢复。
- 验证：临时 PDF 存在、页数=选中数、`DARK_CANVAS` 恢复。

## T10. 总验证
- [x] `python -m compileall -q app`
- [x] `python tests/smoke_test.py`
- [x] 全部离屏探针通过；删除临时探针文件。
- [x] 汇总回复用户（含 R2 的确认点）。
