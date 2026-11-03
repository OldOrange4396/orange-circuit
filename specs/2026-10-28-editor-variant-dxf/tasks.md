# 任务清单

## T1 图形化编辑器按符号变体分流（R1）
- [x] `app/device_dialog.py::_sym_gui`：引入 `resolve_variant`，按 `terminal/multipage → 逐引脚`、`split → 逐插头/单画布`、`simple → 单画布` 分流
- [x] 端子标号、`{term}` 预览、分组标题、状态栏文案改用 `variant == "terminal"`
- [x] `app/symbol_editor.py`：新增 `self._variant`，`_show_pin_group` 改用变体判断
- [x] 修复 `db.resolve_variant`：显式 `terminal` 变体不再被误判为 `simple`

## T2 新建端子排仅允许端子类设备（R2）
- [x] `app/project_parts.py::PartDialog.__init__`：新建时过滤 `category == "terminal"`，编辑时保留

## T3 属性面板位置滑条（R3）
- [x] `app/symbol_editor.py`：导入 `QSlider`，新增 `_prop_sliders`
- [x] `_refresh_prop_panel` 每个字段生成数字 + 滑条，双向同步，按字段设置范围

## T4 图纸文字备注工具（R4）
- [x] `app/canvas.py`：新增 `TextNoteItem`，序列化/反序列化/删除/拖动持久化
- [x] `SchematicScene` 新增 `text` 模式、`text_note_edit` 信号、Esc 处理、双击编辑
- [x] `app/main_window.py`：工具栏文字按钮、`_mode_icon("text")`、模式高亮同步、`QInputDialog` 编辑备注

## T5 颜色图形化与常用色（R5）
- [x] `app/symbol_editor.py`：7 色常量与色块行；线条/填充/点位颜色统一使用
- [x] 当前颜色色块 + “更多…”打开 `QColorDialog`；色块与文字左对齐

## T6 DXF 导出（R6）
- [x] `app/main_window.py`：`DXF_FILTER`、文件菜单项、`action_export_dxf`
- [x] 逐页收集图框/导线/设备外框/跨接块/文字备注，按页并排，写 ASCII DXF（LINE/TEXT）
- [x] 导出后恢复原页

## T7 PDF 图框范围（R7）
- [x] `action_export_pdf`：按页面像素矩形为目标、`frame_rect` 为源、`KeepAspectRatio`、白底

## T8 验证与清理
- [x] `python -m compileall app`
- [x] `python tests/smoke_test.py`
- [x] 离屏探针验证 R1/R2/R4/R6/R7
- [x] 删除临时探针脚本
