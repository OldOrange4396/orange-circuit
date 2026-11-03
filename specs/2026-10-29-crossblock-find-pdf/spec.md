# 跨接 / 查找 / 颜色 / 柜子 / 正式版 / PDF 修复 —— 实施规格

日期：2026-10-29　　目标程序：`d:\laojuzhitu`（PySide6 自绘电气原理图，`app/`）

## 0. 范围与验收总则

本轮实现用户提出的 9 项需求，全部落在现有文件内，不新增运行期模块：

| 编号 | 需求                         | 主要文件                                                        |
| -- | -------------------------- | ----------------------------------------------------------- |
| R1 | 查找：跨接后的线所连接的线也要识别为同一根线     | `app/main_window.py`、`app/canvas.py`                        |
| R2 | 跨接块所有文字位置可调；不显示“来自哪一张图”的标签 | `app/canvas.py`、`app/main_window.py`                        |
| R3 | 退出跨接模式后鼠标光标必须复位            | `app/canvas.py`、`app/main_window.py`                        |
| R4 | 跨接块点位对齐网格；点位连接后变色          | `app/canvas.py`                                             |
| R5 | 所有颜色调节增加透明度                | `app/canvas.py`、`app/main_window.py`、`app/symbol_editor.py` |
| R6 | 发布正式版弹窗确认；正式版图框顶部加说明       | `app/main_window.py`、`app/canvas.py`                        |
| R7 | “帮助 → 关于”加制作人“老橘”          | `app/main_window.py`                                        |
| R8 | 图中有内容时也能删除柜子，并同步清理图纸内容     | `app/db.py`、`app/main_window.py`                            |
| R9 | PDF 导出可选页面；修复字体/图形         | `app/main_window.py`                                        |

验收：`python -m compileall -q app` 通过；`python tests/smoke_test.py` 通过；离屏探针逐项断言（见第 10 节）；临时探针文件用后删除。

***

## 1. R1 查找：跨接后的相连线识别

**现状问题**：`MainWindow._on_wire_found`（约 2896 行）先用当前页 `WireItem._connected_wires()` 取组，再在 `db.list_all_wires()` 结果上按 `net_id / cross_ref / 端点` 做闭包。跨页命中的导线本身可能与同页其它导线通过 **端点重合 / T 型并线 / 同一引脚** 相连，但这段“几何连通”没有继续扩展，因此跨接之后的线被漏掉。

**改动**（`app/main_window.py`）：

1. 新增 `MainWindow._wire_component(seed_uid, seed_page_id) -> dict`

   * 数据源：`self.db.list_pages()`（每页含 `elements`、`wires`），不依赖切换页面。

   * 建立并查集：节点 = `(page_id, wire_uid)`。

   * 合并规则（任一成立即同一根线）：
     a. `net_id` 非空且相等；
     b. `cross_ref` 非空且相等；
     c. 跨接块点位规范名相同：由元素中的 `cross_block`（`uid、name、pin_refs`）把导线端点 `(el=块 uid, pin=Px)` 映射为 `f"{块名}.{点名}"`（点名 = `pin_refs[Px]` 或 `Px`），同名合并；
     d. 两端 `(el,pin)` 完全相同（接同一引脚/端子）；
     e. 同页几何连通：任一根导线端点落在另一根折线上（距离 ≤ 3.0px，T 型并线），或两端点重合；**仅十字相交不合并**（复用 `app/canvas.py` 的 `_dist_to_polyline` 语义，按 `wire["points"]` 数据实现）。

   * 返回 `{uids, net_ids, cross_refs, entries:[{page_id,page_name,wire_uid,label}]}`。
2. `_on_wire_found` 改为：保存当前页 → 调 `_wire_component` → 用返回的 `entries` 生成绿色高亮 `_find_highlight`、`page_ids`、当前页 `uids_current`；删除原闭包循环与 `related()`；保留查找窗口与锁定逻辑不变。

**不做**：相交但不相连的十字线不合并；跨页仅靠坐标同位（不同页）不合并。

***

## 2. R2 跨接块文字全部可调 + 去掉来源图标签

**改动 A（`app/canvas.py`** **`CrossBlockItem`）**：

* `label_offsets()` 既有字典扩展支持两个保留键：`"name"`（块名称文字）、`"spec"`（“N 点 · 间距XX”说明文字）。`P1..Pn` 保持原键。

* 新增 `name_rect()`、`spec_rect()`：在默认位置基础上叠加 `label_offsets` 中的偏移；`paint()` 改用这两个矩形绘制名称与说明文字。

* `boundingRect()` 把 `name_rect()`、`spec_rect()` 一并 union。

* 新增标志 `_hide_all_text`（图形化编辑器预览用）：为 True 时 `paint()` 不画名称、说明、点位文字，只画块体与点位圆。

**改动 B（`app/main_window.py`** **`CrossBlockLabelDialog`** **/** **`_BlockLabelText`）**：

* 预览块设置 `_hide_all_text = True`。

* 句柄增加：`"name"`（显示块名称）、`"spec"`（显示 `f"{points} 点 · 间距{spacing:.0f}"`），与 `P1..Pn` 统一用 `set_home(rect.center(), offset)`；`result_offsets()` 对 `name/spec` 同样只保留非零偏移。

* 提示文案改为“拖动全部文字调整位置（吸附 5px 网格）；双击恢复默认”。

* `CrossBlockItem` 类的 `_hide_labels` 保留（旧编辑器兼容），`_hide_all_text` 优先。

**改动 C（`app/main_window.py`** **`PageTree._rebuild_cross_blocks`，约 1148 行）**：

* 子节点文字由 `f"{page_name} · {summary}"` 改为只显示 `summary`；`page_name` 放入 `setToolTip(0, page_name)` 与 `UserRole` 数据，跳转逻辑不变。

***

## 3. R3 退出跨接模式光标复位

**根因**：

* 光标只设在 `viewport()`，而中键平移在视图本体 `self.setCursor()` 上设/清，右键平移又直接改 `viewport()`；`unsetCursor()` 的继承恢复在不同路径下不一致，导致“有时仍是 Ø 图标”。

* 点击工具栏按钮后焦点在按钮上，Esc 不会到达画布，模式实际未退出（光标自然仍是 Ø）。

**改动**：

1. `app/canvas.py` `SchematicView` 新增 `apply_mode_cursor()`：按 `scene.mode` 计算光标（crossref=Ø、find=放大镜、line/crossblock=绿十字、text=IBeam、place=方框+、其余=箭头），**同时** `self.setCursor(cur)` 与 `self.viewport().setCursor(cur)`；`place` 模式且无待放置元件时用箭头。
2. `SchematicScene.set_mode` 对每个视图调用 `v.apply_mode_cursor()`（`hasattr` 保护），不再直接 `setCursor/unsetCursor`。
3. 中键平移：按下/移动用 `viewport().setCursor(ClosedHand)`，释放调用 `apply_mode_cursor()` 恢复；右键平移释放同上。
4. `app/main_window.py`：`_enter_mode`、`_enter_cross_mode` 在 `set_mode` 后 `self.view.setFocus()`；新增 `MainWindow.keyPressEvent`：`Esc` 且 `scene.mode != "select"` 时调用 `_exit_current_mode()` 并 accept（模态对话框优先接收，不受影响）。

***

## 4. R4 跨接块点位网格对齐 + 连接变色

**改动（`app/canvas.py`** **`CrossBlockItem`）**：

1. `point_local_positions()`：每个点位局部 x 由 `-w/2 + MARGIN + i*spacing` 改为再 `round(x/GRID)*GRID`。块自身位置已按 `GRID` 吸附（`_clamp_to_frame`），因此点位场景坐标严格落在 10px 网格上；`pin_points()` 随之对齐。
2. `paint()` 点位颜色：取 `scene = self.scene_ref or scene()`，`conn = scene.connected_pin_refs()`；某点 `f"P{i+1}"` 满足 `(element["uid"], key) in conn` 或该点在 `pin_refs` 中有自定义跨接名 → 使用 `INK(scene.pin_color_connected or "#2e7d32")`（默认绿色）；否则保持原边框色。
3. `SchematicScene.invalidate_wire_crossings()` 中追加对 `CrossBlockItem` 的 `update()`，保证导线增删后点位颜色立即刷新（`add_wire` 已有 `self.update()`，双保险）。

***

## 5. R5 所有颜色调节加透明度

**新增公共能力（`app/canvas.py`，模块级）**：

* `pick_color_alpha(parent, current="#212121", title="选择颜色") -> QColor`：`QColorDialog` 且 `ColorDialogOption.ShowAlphaChannel`。

* `color_to_str(c) -> str`：`alpha < 255` 用 `c.name(QColor.NameFormat.HexArgb)`，否则 `c.name()`。

**改造调用点**：

1. `app/main_window.py` `pick_color_grid`：网格下方加“透明度”`QSlider(0..255)` + 预览块；选色块时把当前 alpha 应用后再返回；自定义色改用 `pick_color_alpha`；返回值统一经 `color_to_str`。所有 `pick_color_grid` 使用处（跨接块背景、默认导线颜色）无需再改。
2. `SettingsDialog._pick_color(btn)`（约 365 行）→ `pick_color_alpha` + `color_to_str`。
3. `WirePropertiesDialog._pick_color`（约 508 行）→ `pick_color_alpha` + `color_to_str`；线色预览按含 alpha 的颜色绘制。
4. `TextNoteDialog._pick_color`（约 866 行）→ `pick_color_alpha` + `color_to_str`；`TextNoteItem._apply_style` 已直接 `QColor(color)`，支持 `#AARRGGBB`。
5. `app/symbol_editor.py` 三处 `QColorDialog.getColor`（约 2057/2081/2091 行）→ `pick_color_alpha`；写回统一 `color_to_str`。
6. 预览按钮样式（`CrossBlockDialog._sync_bg_btn`、设置页色块）：含 alpha 时用 `rgba(r,g,b,a)` 写 QSS，避免 `#AARRGGBB` 在样式表解析异常。

**兼容**：旧数据仍为 `#RRGGBB`，`QColor` 正常解析；无迁移。

***

## 6. R6 发布正式版确认 + 图框顶部说明

**改动（`app/main_window.py`）**：

1. `action_archive_page`：保存当前页前弹出 `QMessageBox.question`：“发布为正式版后，该图纸将保存为只读快照，后续修改不会同步到正式版。确定发布吗？”否 → 返回。
2. `_open_archive_view`：在 `set_page_name` 后新增 `self.scene.archive_banner = f"{arc.get('name') or '正式版图纸'}｜本图为正式版图纸，无法修改"`。
3. 关闭查阅 / 切页恢复普通图纸时（`action_close_archive`、`_switch_page`、`_load_page` 入口）把 `scene.archive_banner = ""`。
4. `app/canvas.py`：`SchematicScene.__init__` 增加 `self.archive_banner = ""`；`drawForeground` 在 `archive_banner` 非空时于图框内顶部居中绘制：红色描边/浅红底矩形 + 文字（字号 11pt 加粗，`INK("#c62828")`），矩形限制在 `frame_inner` 内、距顶 6px。

***

## 7. R7 关于对话框

`app/main_window.py` `action_about`：把“设计人：老橘”改为“制作人：老橘”（保留其余文案，不新增菜单项）。

***

## 8. R8 删除柜子（含图纸内容）

**根因（已复现）**：`app/db.py` `delete_project_part` 的连线过滤：

```python
w.get("a", {}).get("el") not in gone and w.get("b", {}).get("el") not in gone
```

当导线一端为 `None`（自由端点，极常见）且另一端引用了被删元件时，`w.get("a", {})` 返回 `None`，`.get` 抛 `AttributeError` → `delete_cabinet` 中断 → 柜子删不掉。

**改动**：

1. `app/db.py`

   * `delete_project_part`：新增内部函数 `_el(w)` 安全取端点元素 uid（`ref = w.get(k); return ref.get("el") if isinstance(ref, dict) else None`），重写过滤；`gone` 为空时仍跳过。

   * `delete_cabinet`：先收集被删页面 id（`folder_id / doc_folder_id` 及其子文件夹内页面），逐页 `delete_page` 语义清理：删除 `nets(page_id)`、`page_dividers(page_id)`、`page_archives(page_id)`、`pages`，再删文件夹；补 `self.conn.commit()`。保证“图纸相关内容同步删除”。
2. `app/main_window.py` `_delete_cabinet`：

   * 确认文案补充“该柜子的图纸页面及其中的元件、连线、跨接点、正式版记录都会一并删除”。

   * 删除前 `self._save_current_page()`；删除包 `try/except`，失败 `QMessageBox.critical` 并返回；成功后清 `part_cache/device_cache` 相关项、`page_tree.reload()`、`refresh_device_list()`，按现有逻辑切页或清空画布，并清空查找高亮/撤销栈中失效项（仅清 `_find_highlight`）。

***

## 9. R9 PDF 导出

**改动（`app/main_window.py`）**：

1. 新增 `PdfExportDialog(QDialog)`（与 `action_export_pdf` 同文件）：

   * `QListWidget`，每页一项、`CheckState`，文字 `f"{folder_name} / {name}"`，`UserRole=page_id`，默认全选；

   * 按钮：全选 / 全不选 / 确定 / 取消；

   * 返回 `selected_page_ids()`（按列表顺序）。
2. `action_export_pdf` 重写：

   * 查阅正式版时直接提示“请先关闭查阅”（与 DXF 一致）；

   * 用 `PdfExportDialog` 选页；未选 → 提示后返回；

   * 导出前 `self._save_current_page()`；若处于 find 模式先 `_clear_find_highlight()` 并 `scene.set_find_highlight([])`，并 `scene.clearSelection()`；

   * **强制亮色渲染**：`from . import canvas as _canvas`，保存 `_canvas.DARK_CANVAS`，导出期间 `_canvas.DARK_CANVAS = False`，`finally` 恢复；保证 PDF 为白底黑线，修复深色主题下白线/黑底问题；

   * `painter.setRenderHints(Antialiasing|TextAntialiasing|SmoothPixmapTransform)`；`writer.setPageSize` / `setPageMargins(0)` 保持；逐页 `scene.render(painter, target, scene.frame_rect, KeepAspectRatio)`；

   * 仅切换实际选中的页面，结束后回到原页并 `page_tree.reload(keep)`；`painter.end()` 与主题恢复放 `finally`。
3. 字体：保持矢量渲染（`QGraphicsScene.render` 到 `QPdfWriter` 即嵌入字体）；不额外缩放字体，仅修复底/墨色与渲染提示，避免字与图“发灰/反色”。

***

## 10. 验证（离屏探针，临时文件用后删除）

1. `python -m compileall -q app`。
2. `python tests/smoke_test.py`。
3. 离屏探针（`QT_QPA_PLATFORM=offscreen`、`QApplication`）：

   * R1：内存库两页，A 页 W1 跨接名 X，B 页 W2 跨接名 X 且 W2/W3 端点相接；`_wire_component(W1)` 必须含 W1/W2/W3；另造一根仅十字相交线断言不含。

   * R2：`CrossBlockItem.name_rect()/spec_rect()` 有偏移后位置变化；`CrossBlockLabelDialog` 含 `name/spec/P1..Pn` 句柄并返回偏移；树节点文字不含页名。

   * R3：`set_mode("crossref")` 后 `view.viewport().cursor().shape()` 为自定义位图；`set_mode("select")` 后为 `ArrowCursor`；中键平移释放后仍为箭头。

   * R4：任意 `w/h/spacing` 下所有 `pin_points()` 场景坐标 x、y 均为 10 的整数倍；给点位接一根线后 `paint` 使用的连接色判定为真（检查 `connected_pin_refs` 命中）。

   * R5：`pick_color_grid` 返回含 alpha 的字符串可被 `QColor` 解析且 alpha 正确；`color_to_str` 对 alpha<255 输出 9 位。

   * R6：`action_archive_page` 在 `QMessageBox.question` 返回 No 时不创建存档；`scene.archive_banner` 在查阅时非空。

   * R7：`action_about` 文案含“制作人：老橘”。

   * R8：复现用例（`a=None, b` 指向被删元件）删除柜子成功，页面/存档/分界线/nets 清空。

   * R9：`PdfExportDialog` 默认全选、可只选一页；导出到临时 PDF 文件存在且页数=选中数；导出期间 `DARK_CANVAS` 恢复原值。
4. 探针文件放 `%TEMP%`，验证后删除。

## 11. 需要用户确认

* R2 的“不显示标签来自哪一张图”按“导航树“跨接块”子节点去掉页名前缀（页名移入工具提示）”实现；若指的是连线上的 `→页名` 跨页标记，请指出，我再调整。

* R9 PDF 字体问题若在强制亮色渲染后仍存在，将追加“导出专用字体回退（QFont 显式指定常见中文字体）”处理。

