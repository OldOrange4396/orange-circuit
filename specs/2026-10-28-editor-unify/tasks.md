# 任务清单：暗色修复 + 图形化点位编辑器统一

> 依赖规格：`specs/2026-10-28-editor-unify/spec.md`

- [x] T1 `_PinChip` 暗色配色；编辑器 `pin_bookmarks` 暗色样式；`_editor_icon` 全部改用 `_ink()`（`app/main_window.py`, `app/symbol_editor.py`）
  - 验收：暗色下色块/书签/图标无白块；离屏像素采样通过
- [x] T2 `_FrameItem` 支持拖动；`set_frame_size` 保留位置；`serialize/load_from` 增加 `frame_x/frame_y`；`_fit_view` 含框位置（`app/symbol_editor.py`）
  - 验收：拖框可移动，保存重开位置保留，缩放仍以框中心对称
- [x] T3 柜子移出 `template_mode`，走普通多插头独立画布并保存 connector 符号（`app/device_dialog.py`）
  - 验收：柜子编辑器按插头分页，行为与其他多插头设备一致
- [x] T4 `SYMBOL_VARIANTS` 去掉 auto；`create_device` 默认 simple；旧 auto 显示解析值；新建对话框加变体选择（`app/db.py`, `app/device_dialog.py`）
  - 验收：下拉无“自动”；新旧数据均可选择/保存具体变体
- [x] T5 simple/split 仅允许 1 个插头（UI 禁用 + db 拦截）（`app/device_dialog.py`, `app/db.py`）
  - 验收：第二次“添加插头”被禁用并给出提示
- [x] T6 connectors 增加 `model_wire`（主库/glib/迁移）；插头表两列；`{wire_plug}` 占位符贯通 canvas/编辑器预览/设备库预览（`app/db.py`, `app/canvas.py`, `app/symbol_editor.py`, `app/device_dialog.py`, `app/library_panel.py`）
  - 验收：两列可编辑；图纸与编辑器预览分别显示零件端/线束端型号
- [x] T7 自定义设备类型：settings 持久化 + 模块字典同步 + 两处对话框“新建类型…”（`app/db.py`, `app/device_dialog.py`）
  - 验收：新建类型立即可选，设备树出现新分组，重启工程仍在
- [x] T8 统一编辑器：所有模式说明均支持占位符；删除模板模式自动 `{pin}` 与 `"{name}-{plug}-{pin}"`（`app/symbol_editor.py`）
  - 验收：所有设备“说明”对话框占位符按钮一致；不再自动出现插头名称标题
- [x] T9 验证与清理：compileall、smoke_test、离屏探针、删除临时探针（`app/*`, `tests/*`）
  - 验收：全部通过，临时文件已删除

## 执行顺序

T1 → T2 → T4 → T6 → T7 → T5 → T3 → T8 → T9

（T4/T6/T7 涉及模型与迁移，先落地；T3/T8 依赖编辑器结构调整，放后面。）

## 验证记录（2026-10-28）

- `python -m compileall -q app`：通过
- `python tests/smoke_test.py`：`smoke test OK`（为适配“单体符号仅 1 个插头”，插头 CRUD 用例改用多页分布设备）
- 离屏探针：暗色色块 `#1b3a20/#3a1d1d`、书签背景 `#232323`、图标亮度 191–232；虚线框拖动后位置 `(-50,20)` 且序列化/重载一致；柜子编辑器走 2 插头独立画布；变体下拉无 auto；第二个插头被拦截；`model_wire` 读写正常；自定义类型重启后仍在；占位符含 `wire_plug`
- 临时探针 `tests/_probe_dark_*`、`tests/_probe_verify.py` 已删除
