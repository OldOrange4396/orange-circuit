# 验收清单

- [x] R1：`DeviceLibraryDialog._sym_gui` 仅按 `resolve_variant` 分流；terminal/multipage 逐引脚、split 逐插头、simple 整设备单画布；端子标号与 `{term}` 仅在 terminal 变体出现
- [x] R1：`resolve_variant("terminal","terminal")` 返回 `terminal`（离屏探针通过）
- [x] R2：`PartDialog` 新建时设备树不含 `terminal` 类设备，编辑已有零部件时保留完整列表
- [x] R3：属性面板每个数值字段右侧有滑条，数字与滑条双向同步，范围按位置/尺寸/字号/角度区分
- [x] R4：工具栏有“文字”按钮，点击空白创建备注，双击可编辑，留空删除，备注随页面序列化保存并重载
- [x] R5：颜色行显示当前色块与红橙黄绿青蓝紫 7 个常用色块，点击立即应用，色块与标签左对齐
- [x] R6：文件菜单有“导出 DXF…”，导出的 DXF 含 HEADER/ENTITIES/EOF、每页图框与图元、文字备注，且多页沿 X 并排
- [x] R7：PDF 导出的源矩形为 `scene.frame_rect`，目标为整页，保持比例并白底填充
- [x] 验证：`python -m compileall app` 通过
- [x] 验证：`python tests/smoke_test.py` 通过
- [x] 清理：临时离屏探针脚本已删除
