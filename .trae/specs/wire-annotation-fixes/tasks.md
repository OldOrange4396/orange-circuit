# 任务清单

## 1. 导线删除联动辅助线
- [x] `canvas.py` 新增 `collect_aux_dependents` / `prune_aux_wires`
- [x] `remove_selected` / `remove_wire` / `remove_device` / `load_elements` 接入
- [x] `main_window.py` `remove_wire` undo 恢复 `aux_wires`
- [x] 验证：删线后点位恢复默认色、辅助线消失

## 2. 画线轴向容错
- [x] `AXIS_TOL = 18.0`
- [x] `_axis_lock_point()` + 落点 / 预览接入
- [x] 验证：轻微偏移仍为直线

## 3. 设置界面
- [x] 左侧导航宽度 150 → 190
- [x] 线号标注颜色编辑器改 `QTableWidget` + 添加/删除按钮
- [x] `_ArrowSpin` 自绘上下箭头，所有数量步进 1（删除 `setSingleStep(4)`）
- [x] 验证：箭头可见、每次 ±1

## 4. 线号标注图标重绘
- [x] `_mode_icon("annotate")` 改为导线 + 斜杠 + 圆角标签样式
- [x] 验证：深浅底色均清晰

## 5. 连接后保留线号
- [x] `add_wire` 继承相连导线的 `wire_designation` / `annot_color` / `annot_width`
- [x] `_merge_endpoint_pair`、`_merge_collinear_partial`/`_inherit_pins_from` 继承
- [x] `_split_wire_at` 保持标注字段传递
- [x] 验证：标注后并线线号不消失

## 6. 同一线束共用线号 / 分处线径独立
- [x] `WirePropertiesDialog` 增加 `lock_designation`
- [x] `_annotate_wire_bundle` 按“已有线号则只读线号、只改当前处线径/颜色”实现
- [x] 双击导线修改整束线号
- [x] 验证：第二处标注线号不可改、线径可改

## 7. 线标可选中/修改/删除
- [x] 新增 `WireAnnotItem`（可选中、命中区域、选中高亮）
- [x] `WireItem.refresh` 同步标注子图元
- [x] 双击线标打开标注对话框
- [x] `remove_selected` 删除线标（仅清除该处标注）
- [x] 验证：单击选中、双击修改、Delete 删除

## 8. 对齐/均分图标
- [x] `_align_icon` 按“横线穿三圆 / 竖线穿三圆 / 横向等距三圆 / 纵向等距三圆”重绘
- [x] 验证：四个按钮图标语义清晰

## 9. 柜子点位坐标一致
- [x] `symbol_editor.serialize` 改存绝对坐标并写入真实 `frame_x/frame_y`
- [x] `load_from` 兼容旧数据
- [x] 验证：虚线框内点位在图纸上仍位于框内（相对位置一致）

## 10. 端子放置同高监测 + 移除自动排序
- [x] `mouseMoveEvent` 始终计算同高橙色虚线，吸附垂直线束时同时生效
- [x] `terminal_place` 落点应用同高 y
- [x] 删除 `TerminalSortDialog`、`_sort_terminals`、`_sort_terminal_elements`
- [x] 删除菜单项、undo 分支、`_op_label` 项
- [x] 验证：放置吸附垂直线时仍显示同高虚线；无自动排序入口

## 验证
- [x] `python -m py_compile app/canvas.py app/main_window.py app/symbol_editor.py app/harness_window.py main.py`
- [x] `$env:QT_QPA_PLATFORM="offscreen"; python main.py --screenshot "$env:TEMP\smoke.png"` 退出码 0
- [x] 10 项人工核对完成
