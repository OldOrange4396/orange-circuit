"""中文 → 英文 词典（仅系统界面文案；用户输入内容不在此表中）。"""

EN_MAP = {
    # ---------- 通用按钮 / 标签 ----------
    "取消": "Cancel",
    "删除": "Delete",
    "删除选中": "Delete Selected",
    "重置": "Reset",
    "选择": "Choose",
    "选择颜色": "Select Color",
    "自定义…": "Custom…",
    "自定义颜色": "Custom Color",
    "全选": "Select All",
    "全不选": "Select None",
    "反选": "Invert Selection",
    "取消全部": "Clear All",
    "确定": "OK",
    "关闭": "Close",
    "名称": "Name",
    "名称:": "Name:",
    "名称：": "Name:",
    "颜色": "Color",
    "颜色:": "Color:",
    "颜色名称": "Color Name",
    "内容:": "Content:",
    "字体:": "Font:",
    "字号:": "Font size:",
    "旋转:": "Rotation:",
    "宽度:": "Width:",
    "高度:": "Height:",
    "透明度": "Opacity",
    "透明": "Transparent",
    "透明度：0% 完全透明，100% 不透明":
        "Opacity: 0% fully transparent, 100% opaque",
    "当前颜色（点击打开取色器）": "Current color (click to pick)",
    "导出设备库…": "Export Device Library…",
    "导入设备库…": "Import Device Library…",
    "导出设备库": "Export Device Library",
    "导入设备库": "Import Device Library",
    "覆盖": "Overwrite",
    "跳过": "Skip",
    "自动改名": "Auto Rename",
    "设备库文件 (*.oclib);;所有文件 (*)":
        "Device library (*.oclib);;All files (*)",
    "遇到同名设备时如何处理？": "How should duplicate device names be handled?",
    "覆盖：删除现有同名设备后导入；跳过：保留现有设备；"
    "自动改名：新导入的设备追加序号。":
        "Overwrite: replace existing devices; Skip: keep existing devices; "
        "Auto Rename: append a number to imported names.",
    "导出失败：{err}": "Export failed: {err}",
    "导入失败：{err}": "Import failed: {err}",
    "已导出 {n} 个设备到：\n{path}\n\n"
    "该文件可直接分享，或上传到设备库共享网页供他人下载导入。":
        "Exported {n} device(s) to:\n{path}\n\n"
        "You can share this file or upload it to the shared library web page.",
    "已导出设备库（{n} 个设备）：{path}":
        "Device library exported ({n} devices): {path}",
    "导入完成：新增 {added} 个，覆盖 {replaced} 个，"
    "跳过 {skipped} 个，失败 {failed} 个。":
        "Import finished: {added} added, {replaced} replaced, "
        "{skipped} skipped, {failed} failed.",
    "已从 {path} 导入设备库": "Device library imported from {path}",
    "当前透明度预览": "Current opacity preview",
    "加 1": "Increase by 1",
    "减 1": "Decrease by 1",
    "显示": "Show",
    "文件": "File",
    "编辑": "Edit",
    "视图": "View",
    "帮助": "Help",
    "关于": "About",
    "退出": "Exit",
    "保存": "Save",
    "撤销": "Undo",
    "重做": "Redo",
    "放大": "Zoom In",
    "缩小": "Zoom Out",
    "适应窗口": "Fit to Window",
    "删除所选": "Delete Selection",
    "右旋 90°": "Rotate 90° CW",
    "旋转 90°": "Rotate 90°",
    "水平翻转": "Flip Horizontal",
    "垂直翻转": "Flip Vertical",
    "水平镜像": "Mirror Horizontally",
    "垂直镜像": "Mirror Vertically",
    "亮度": "Brightness",
    "对比度": "Contrast",
    "线宽": "Line Width",
    "线型": "Line Style",
    "线号 / 线名": "Wire No. / Name",
    "线号标注": "Wire Designation",
    "线束图": "Harness Diagram",
    "图纸": "Drawing",
    "跨接点": "Cross Reference",
    "跨接块": "Cross Block",
    "端子排": "Terminal Block",
    "插头": "Connector",
    "引脚": "Pin",
    "柜子": "Cabinet",
    "柜本体": "Cabinet Body",
    "元件": "Part",
    "元件列表": "Parts List",
    "零部件": "Part",
    "设备库": "Device Library",
    "图纸导航": "Drawing Navigation",
    "线束导航": "Harness Navigation",
    "未分类": "Uncategorized",
    "无柜子项目": "No-Cabinet Project",
    "柜内零部件": "Cabinet Parts",
    "柜外零部件": "Field Parts",
    "当前页面": "Current Page",
    "当前图纸": "Current Drawing",
    "当前位置": "Current Position",
    "导线": "Wire",
    "其它": "Other",
    "自定义": "Custom",
    "白色": "White",
    "黑色": "Black",
    # 注：单字颜色名（黑/白/红…）属于导线颜色数据，不翻译，避免写入工程时被改写
    "中文": "Chinese",
    "设置": "Settings",
    "界面": "Interface",
    "窗口": "Window",
    "起始页": "Start Page",
    "快捷键": "Shortcuts",

    # ---------- 主窗口：标题 / 起始页 ----------
    "未命名工程* — ": "Untitled Project* — ",
    "OrangeCircuit 电气原理图": "OrangeCircuit Schematic",
    "未命名工程* — OrangeCircuit 电气原理图": "Untitled Project* — OrangeCircuit Schematic",
    "电气原理图设计 · 线束与跨接管理": "Schematic Design · Harness & Cross-Reference Management",
    "最近工程": "Recent Projects",
    "从历史记录移除": "Remove from History",
    "+  新建工程": "+  New Project",
    "打开工程": "Open Project",
    "打开上方列表中选中的工程（也可双击列表项）": "Open the selected project in the list above (or double-click it)",
    "打开其他工程…": "Open Other Project…",
    "移除所选": "Remove Selected",
    "只从历史列表移除，不会删除工程文件；文件请在资源管理器中手动删除":
        "Only removes it from the history list; the project file is not deleted. Delete the file manually in Explorer.",
    "清空历史": "Clear History",
    "只清空历史列表，不会删除任何工程文件": "Only clears the history list; no project files are deleted",
    "支持多页图纸、跨页跨接、图框自定义与 PDF 导出":
        "Supports multi-page drawings, cross-page references, custom frames, and PDF export",
    "还没有历史工程，点击下方“新建工程”开始": "No recent projects yet. Click “New Project” below to start",
    "清空历史记录（不删除文件）": "Clear history (files are not deleted)",
    "工程已打开：在左侧“图纸导航”中右键柜子即可新建页面":
        "Project opened: right-click a cabinet in Drawing Navigation to create a new page",
    "排列": "Arrange",
    "请先按住 Ctrl 多选至少两个零部件。": "Hold Ctrl to select at least two parts first.",

    # ---------- 主窗口：菜单 / 工具栏 ----------
    "新建工程…": "New Project…",
    "打开工程…": "Open Project…",
    "另存为…": "Save As…",
    "发布图纸为正式版…": "Publish Drawing as Release…",
    "查阅正式版图纸": "View Released Drawing",
    "将正式版图纸覆盖当前图纸…": "Overwrite Current Drawing with Release…",
    "关闭查阅（返回当前图纸）": "Close View (Back to Current Drawing)",
    "最近打开": "Recent",
    "关闭当前工程（返回起始页）": "Close Current Project (Back to Start Page)",
    "导出 PDF…": "Export PDF…",
    "导出 DXF…": "Export DXF…",
    "复制导线": "Copy Wire",
    "粘贴导线": "Paste Wire",
    "图框设置…": "Frame Settings…",
    "柜子管理…": "Cabinet Manager…",
    "添加分界线…": "Add Divider…",
    "打开设备库管理…": "Open Device Library…",
    "新建零部件…": "New Part…",
    "插入示例设备": "Insert Sample Device",
    "主工具栏": "Main Toolbar",
    "跨接：点击切换跨接模式；点右侧小三角选择跨接点 / 跨接块":
        "Cross Reference: click to toggle cross mode; click the small arrow on the right to choose cross point / cross block",
    "正交模式：开启后画线只能水平/竖直": "Orthogonal mode: when enabled, wires can only be horizontal/vertical",
    "跨接点（点击导线输入名称）": "Cross Reference (click a wire to enter a name)",
    "跨接块（点击空白放置虚线方块）": "Cross Block (click empty space to place a dashed block)",
    "线号标注：点击进入手动标注；点右侧小三角选择手动 / 自动标注":
        "Wire Designation: click for manual designation; click the small arrow on the right to choose manual / auto",
    "手动标注（点击导线输入线号 / 线径 / 颜色）":
        "Manual designation (click a wire to enter number / size / color)",
    "自动标注（按线束批量编号）": "Auto designation (number bundles in batch)",
    "端子排：点击进入端子排放置": "Terminal Block: click to enter terminal placement",
    "电控柜端子放置：点击进入电控柜插件点位顺序放置":
        "Cabinet terminal placement: click to place cabinet plug pins in order",
    "线束图：打开线束图窗口（拖动插头生成线束表）":
        "Harness Diagram: open the harness window (drag connectors to generate the harness table)",
    "电柜面板开孔模式（功能待后续更新）": "Cabinet panel cut-out mode (planned for a later update)",
    "电柜面板开孔模式：功能待后续更新": "Cabinet panel cut-out mode: planned for a later update",
    "电柜端子布置模式（功能待后续更新）": "Cabinet terminal layout mode (planned for a later update)",
    "电柜端子布置模式：功能待后续更新": "Cabinet terminal layout mode: planned for a later update",
    "导入图形：把图片加入图片素材库（可拖入图纸放置）":
        "Import Graphic: add an image to the image asset library (drag it onto the drawing to place)",
    "撤销（Ctrl+Z）": "Undo (Ctrl+Z)",
    "重做（Ctrl+Y）": "Redo (Ctrl+Y)",
    "打断当前线束": "Break Current Bundle",
    "右旋 90°：旋转所选零部件；选中交叉圆弧时切换圆弧方向":
        "Rotate 90° CW: rotate selected parts; when a crossing arc is selected, toggle its arc direction",
    "水平镜像：左右翻转所选零部件": "Mirror Horizontally: flip selected parts left/right",
    "垂直镜像：上下翻转所选零部件": "Mirror Vertically: flip selected parts up/down",
    "水平对齐：所有零部件的 Y 对齐到最后选中者":
        "Align Horizontally: align the Y of all parts to the last selected part",
    "垂直对齐：所有零部件的 X 对齐到最后选中者":
        "Align Vertically: align the X of all parts to the last selected part",
    "水平均分：按 X 排序，两端固定、中间等距":
        "Distribute Horizontally: sort by X, keep both ends fixed, space the rest evenly",
    "垂直均分：按 Y 排序，两端固定、中间等距":
        "Distribute Vertically: sort by Y, keep both ends fixed, space the rest evenly",
    "添加柜内/柜外分界线": "Add Inside/Outside Divider",
    "手动线号标注：点击导线，为整束导线设置线号 / 线径 / 颜色；Esc 退出":
        "Manual wire designation: click a wire to set the designation / size / color for the whole bundle; Esc to exit",
    "选择模式：单击选中元件，拖动平移画布（右键按住）；Esc 可随时回到此模式":
        "Select mode: click to select a part, drag to pan the canvas (hold the right button); press Esc to return to this mode",
    "画线模式（F8）：单击起点 → 单击加折点；点引脚 / 线束端点 / 已有线自动相连；双击 / 右键 / Enter 结束，Backspace 撤销上一点，Esc 退出":
        "Draw Wire Mode (F8): click the start point → click to add a bend; clicking a pin / bundle end / existing wire connects automatically; double-click / right-click / Enter to finish, Backspace to undo the last point, Esc to exit",
    "查找模式：点击一根导线，随后弹出查找窗口；命中的页面与导线显示为绿色":
        "Find Mode: click a wire to open the Find window; matching pages and wires are shown in green",
    "文字模式：点击图纸空白处添加备注；双击已有备注可修改内容（留空删除）":
        "Text Mode: click empty space to add a note; double-click an existing note to edit it (empty deletes it)",
    "矩形工具：按住左键拖出矩形；线色/线型取上方导线属性工具栏，填充色取填充按钮":
        "Rectangle tool: drag with the left button; line color/style come from the wire toolbar above, fill color from the Fill button",
    "椭圆工具：按住左键拖出椭圆；线色/线型取上方导线属性工具栏，填充色取填充按钮":
        "Ellipse tool: drag with the left button; line color/style come from the wire toolbar above, fill color from the Fill button",
    "跨接模式：点击导线任意点输入跨接名称，不同页面同名自动连通；Esc 退出":
        "Cross Reference Mode: click any point on a wire to enter a cross name; same names on different pages connect automatically; Esc to exit",
    "跨接块模式：点击空白放置虚线方块，双击方块编辑名称与点位数；Esc 退出":
        "Cross Block Mode: click empty space to place a dashed block; double-click it to edit its name and pin count; Esc to exit",
    "线号标注：点击导线为其线束设置线号 / 线径 / 颜色；代表线自动显示标签；Esc 退出":
        "Wire Designation: click a wire to set the designation / size / color for its bundle; the representative wire shows a label automatically; Esc to exit",
    "点位放置：点击图纸放置选中点位；Esc 取消": "Pin placement: click the drawing to place the selected pin; Esc to cancel",
    "电控柜端子放置：点击图纸放置下一个点位；Esc 退出":
        "Cabinet terminal placement: click the drawing to place the next pin; Esc to exit",
    "端子排放置：点击图纸放置下一个端子点位；Esc 退出":
        "Terminal block placement: click the drawing to place the next terminal pin; Esc to exit",
    "画线": "Draw Wire",
    "正交折线：单击起点/折点，点到引脚或已有线自动相连；双击 / 右键 / Enter 结束，Backspace 撤销上一点；再点一下退出":
        "Orthogonal polyline: click the start point/bend; clicking a pin or existing wire connects automatically; double-click / right-click / Enter to finish, Backspace to undo the last point; click again to exit",
    "跨接": "Cross Reference",
    "点图标切换跨接点模式，点底部小三角选择跨接点 / 跨接块；再点一下退出":
        "Click the icon to toggle cross reference mode; click the small arrow at the bottom to choose cross point / cross block; click again to exit",
    "查找": "Find",
    "先进入查找模式，再点一根导线弹出查找窗口；再点一下退出":
        "Enter Find mode first, then click a wire to open the Find window; click again to exit",
    "与画线模式按 Enter 相同：结束当前导线，仍留在画线模式":
        "Same as pressing Enter in Draw Wire mode: finish the current wire but stay in Draw Wire mode",
    "把选中的零部件顺时针旋转 90 度；选中交叉圆弧时只切换圆弧方向":
        "Rotate the selected parts 90 degrees clockwise; when a crossing arc is selected, only its direction is toggled",
    "右旋 90°（": "Rotate 90° CW (",

    # ---------- 设置窗口 ----------
    "外观配色": "Appearance",
    "界面语言": "Interface Language",
    "窗口与布局": "Windows & Layout",
    "程序底色": "Application Background",
    "图纸显示": "Drawing Display",
    "查找模式下，未命中线束降低的透明度百分比":
        "Percentage of opacity reduction for non-matching bundles in Find mode",
    "查找时非命中线束降低透明度:": "Dim non-matching bundles in Find mode:",
    "端子点默认颜色": "Default Pin Color",
    "端子点已连接颜色": "Connected Pin Color",
    "端子点默认颜色:": "Default pin color:",
    "端子点已连接颜色:": "Connected pin color:",
    "界面语言:": "Interface language:",
    "整个程序界面使用的默认字号（重启后仍保持）":
        "Default font size used across the whole application (persists after restart)",
    "全局字体大小:": "Global font size:",
    "切换语言后立即生效；元件名称、设备名称等手动输入内容保持原文。":
        "Takes effect immediately after switching; manually entered content such as part and device names stays unchanged.",
    "元件列表中点位图标与列表左边缘的距离":
        "Distance between the pin icon and the left edge of the parts list",
    "点位图标左侧距离:": "Pin icon left margin:",
    "元件列表层级缩进：子节点相对父节点向右缩进的距离":
        "Parts list hierarchy indent: horizontal offset of child nodes from their parent",
    "层级缩进距离:": "Hierarchy indent:",
    "恢复工具栏与面板的初始位置": "Restore initial toolbar and panel positions",
    "勾选后点击“确定”：工具栏回到顶部、设备库面板回到右侧、左右面板宽度恢复默认":
        "When checked and you click OK: the toolbar returns to the top, the device library panel returns to the right, and left/right panel widths are reset",
    "工具栏可直接拖动移动位置；勾选此项可在确定时一次性复位。":
        "The toolbar can be dragged to reposition; check this option to reset everything at once when confirming.",
    "选择图片…": "Choose Image…",
    "恢复默认": "Restore Default",
    "背景图片:": "Background image:",
    "（默认背景）": "(Default background)",
    "选择起始页背景图片": "Choose Start Page Background",
    "图片文件 (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;所有文件 (*.*)":
        "Image Files (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;All Files (*.*)",
    "：点击选择颜色": ": click to choose a color",
    "导线颜色名称（线号标注下拉选项）": "Wire Color Names (options in Wire Designation)",
    "添加颜色": "Add Color",
    "每行一个颜色名称，双击可编辑；保存后线号标注对话框的颜色下拉立即同步。":
        "One color name per line; double-click to edit. After saving, the color dropdown in the Wire Designation dialog updates immediately.",
    "线束图默认参数": "Harness Diagram Defaults",
    "图片宽度:": "Image width:",
    "图片高度:": "Image height:",
    "表格宽度:": "Table width:",
    "表格列数:": "Table columns:",
    "图片与表格间距:": "Image/table gap:",
    "图片与表格最大距离:": "Max image/table distance:",
    "默认图框宽度:": "Default frame width:",
    "默认图框高度:": "Default frame height:",
    "表格行数按列数与点位数自动换算；线束图窗口内仍可单独调整。":
        "Table rows are calculated automatically from columns and pin count; each harness window can still be adjusted individually.",
    "图框内容": "Frame Content",
    "项目名称": "Project Name",
    "项目名称:": "Project name:",
    "图号": "Drawing No.",
    "图号:": "Drawing No.:",
    "设计": "Designed by",
    "设计:": "Designed by:",
    "审核": "Checked by",
    "审核:": "Checked by:",
    "日期": "Date",
    "日期:": "Date:",
    "快捷键（选中输入框后按下组合键）": "Shortcuts (click a field, then press the key combination)",
    "画线模式（正交折线）": "Draw Wire Mode (Orthogonal Polyline)",
    "跨接模式（跨接点 / 跨接块）": "Cross Reference Mode (Cross Point / Cross Block)",
    "查找模式": "Find Mode",
    "打断当前线束（同画线模式 Enter）":
        "Break Current Bundle (same as Enter in Draw Wire Mode)",

    # ---------- 对话框：导出 / 图片素材 / 颜色 ----------
    "导出 PDF —— 选择页面": "Export PDF — Select Pages",
    "勾选需要导出的页面（默认全选）：": "Check the pages to export (all selected by default):",
    "页面 #": "Page #",
    "图片素材配置": "Image Asset Settings",
    "图片无法读取": "Cannot Read Image",
    "图片无法读取，未保存。": "The image cannot be read and was not saved.",
    "选择本页显示的引脚 —— ": "Choose pins shown on this page — ",
    "该零部件引脚较多，本页只需要一部分。\n勾选需要在当前图纸上显示并可连线的引脚；未勾选的在本页隐藏，可在其他图纸上单独放置。":
        "This part has many pins, but only some are needed on this page.\nCheck the pins to show and connect on this drawing; unchecked pins are hidden here and can be placed separately on other drawings.",
    "颜色（文字）": "Color (text)",
    "线径 (mm²)": "Wire Size (mm²)",
    "可选，如 W1 / L(+) / M1": "Optional, e.g. W1 / L(+) / M1",
    "同一条线已有线号，整束共用；此处只能修改线径/颜色":
        "This wire already has a designation shared by the whole bundle; only size/color can be changed here",
    "该线束已有线号：": "This bundle already has a designation: ",
    "（不可修改线号，可单独修改线径）": " (designation cannot be changed; size can be edited)",
    "删除该标注": "Delete This Label",
    "清除该处线标的线号、颜色与线径标注":
        "Clear the wire number, color, and size label at this location",
    "预览：": "Preview:",
    "选择导线颜色": "Select Wire Color",
    "自动线号标注": "Auto Wire Designation",
    "当前柜子全部图纸": "All Drawings of Current Cabinet",
    "标注范围": "Range",
    "前缀 + 数字，如 W12 / A3": "Prefix + number, e.g. W12 / A3",
    "线号前缀": "Wire Prefix",
    "按线束自动编号：已有同前缀线号按现有编号重排为连续序号；\n未标注线束接在其后继续编号。":
        "Automatic numbering by bundle: existing designations with the same prefix are renumbered consecutively;\nunmarked bundles continue after them.",

    # ---------- 对话框：端子 / 跨接 / 备注 ----------
    "端子排放置": "Place Terminal Block",
    "个端子": "terminals",
    "按端子序号从大到小依次放置未使用的端子点位；\n每次点击图纸放置一个点位，Esc 退出放置模式。":
        "Place unused terminal pins in descending terminal-number order;\neach click places one pin on the drawing; press Esc to exit placement mode.",
    "输入或选择跨接名称（同名跨接点自动跨页连通）":
        "Enter or select a cross name (same names connect across pages automatically)",
    "跨接名称:": "Cross name:",
    "可直接手动输入；也可选择已有跨接点。\n跨接块点位名称为“跨接块名称.点名”，选中即与该点连通。\n留空 = 取消该跨接点。":
        "Type a name directly, or select an existing cross point.\nCross block pin names are “block name.pin name”; selecting one connects to that pin.\nEmpty = remove this cross point.",
    "：拖动调整位置；双击恢复默认": ": drag to reposition; double-click to restore the default",
    "调整跨接块文字位置": "Adjust Cross Block Text Positions",
    "拖动全部文字调整位置（吸附 5px 网格）；双击文字恢复默认位置。":
        "Drag any text to reposition (snaps to a 5 px grid); double-click a text to restore its default position.",
    "编辑跨接块": "Edit Cross Block",
    "如：X1（不同图纸同名跨接块互相连通）":
        "e.g. X1 (cross blocks with the same name on different drawings connect to each other)",
    "在图中显示块名称": "Show block name on drawing",
    "显示说明文字": "Show description text",
    "留空则隐藏说明文字": "Leave empty to hide the description text",
    "跨接点未连接时的颜色（留默认则跟随“设置”）":
        "Color when the cross reference is unconnected (leave default to follow Settings)",
    "跨接点已连接时的颜色（留默认则跟随“设置”）":
        "Color when the cross reference is connected (leave default to follow Settings)",
    "修改跨接块的背景颜色（默认半透明紫）":
        "Change the cross block background color (default: translucent purple)",
    "跨接块名称:": "Cross block name:",
    "跨接点位数:": "Cross pins:",
    "点位间距:": "Pin spacing:",
    "点位大小:": "Pin size:",
    "点位颜色（未连接）:": "Pin color (unconnected):",
    "点位颜色（已连接）:": "Pin color (connected):",
    "背景颜色:": "Background color:",
    "说明文字:": "Description:",
    "图形化拖动 P1..Pn 文字位置": "Drag P1..Pn text positions graphically",
    "文字位置:": "Text positions:",
    "每点跨接名称（留空 = 按序号对应同名块）：":
        "Cross name per pin (empty = match by index to blocks with the same name):",
    "说明：同名跨接块按 P1↔P1、P2↔P2 对应连通；某点填写名称后改按名称跨页连通（与跨接点相同）。":
        "Note: cross blocks with the same name connect P1↔P1, P2↔P2; if a name is entered for a pin, it connects across pages by name (same as cross references).",
    "跨接块背景颜色": "Cross Block Background Color",
    "跨接点已连接颜色": "Cross Reference Connected Color",
    "跨接点未连接颜色": "Cross Reference Unconnected Color",
    "默认（跟随设置）": "Default (follow Settings)",
    "编辑文字位置…（已自定义 ": "Edit text positions… (customized ",
    "编辑文字位置…": "Edit Text Positions…",
    "默认（半透明紫）": "Default (translucent purple)",
    "（留空按序号对应；可选已有跨接点）":
        "(empty = match by index; existing cross references can be selected)",
    "文字备注": "Text Note",
    "输入图纸备注内容（支持多行；留空则删除该备注）":
        "Enter drawing note text (multi-line supported; leave empty to delete this note)",
    "文字颜色": "Text Color",
    "点击选择文字颜色（支持透明度）": "Click to choose the text color (opacity supported)",
    "暂无已标注的线号": "No designated wires yet",

    # ---------- 图纸导航 / 页面菜单 ----------
    "新建页面": "New Page",
    "新建页面…": "New Page…",
    "页面名称:": "Page name:",
    "请先创建柜子（图纸会随柜子自动生成）。":
        "Create a cabinet first (drawings are generated automatically with the cabinet).",
    "重命名页面": "Rename Page",
    "重命名页面…": "Rename Page…",
    "删除页面": "Delete Page",
    "查找：": "Find:",
    "图框设置": "Frame Settings",
    "图框宽度:": "Frame width:",
    "图框高度:": "Frame height:",
    "列数:": "Columns:",
    "行数:": "Rows:",
    "标题栏宽度:": "Title block width:",
    "标题栏高度:": "Title block height:",

    # ---------- 左侧面板 / 元件列表 ----------
    "零部件名称": "Part Name",
    "型号": "Model",
    "插头型号": "Connector Model",
    "说明": "Description",
    "导入图形…": "Import Graphic…",
    "从本地选择图片，加入图片素材库（随工程保存）":
        "Choose an image from disk and add it to the image asset library (saved with the project)",
    "删除图片素材库中选中的图片": "Delete the selected image from the image asset library",
    "拖动素材到图纸即可放置，右下角手柄可调大小":
        "Drag an asset onto the drawing to place it; use the bottom-right handle to resize",
    "图片素材库": "Image Assets",
    "元件列表（柜子 → 柜内/柜外 → 文件夹）":
        "Parts List (Cabinet → Inside/Outside → Folder)",
    "（暂无柜子：在此右键 → 新建柜子 / 新建无柜子项目…）":
        "(No cabinets yet: right-click here → New Cabinet / New No-Cabinet Project…)",
    "（暂无零部件：右键 → 新建零部件…）": "(No parts yet: right-click → New Part…)",
    "引用的柜子": "Referenced Cabinet",
    "拖到图纸单独放置": "Drag onto the drawing to place separately",
    "拖动下方点位": "Drag a pin below",

    # ---------- 柜子 / 零部件操作 ----------
    "新建柜子": "New Cabinet",
    "无柜子项目下不能再新建柜子": "Cannot create a cabinet under a no-cabinet project",
    "新建无柜子项目": "New No-Cabinet Project",
    "已有柜子时不能创建无柜子项目":
        "Cannot create a no-cabinet project when cabinets already exist",
    "删除柜子": "Delete Cabinet",
    "新建零部件": "New Part",
    "请先新建柜子或无柜子项目": "Create a cabinet or a no-cabinet project first",
    "新建端子排": "New Terminal Block",
    "新建端子排失败": "Failed to Create Terminal Block",
    "修改端子数量": "Change Terminal Count",
    "端子数量（1..500）：": "Terminal count (1..500):",
    "无法减少端子数量": "Cannot Reduce Terminal Count",
    "新建零部件文件夹": "New Part Folder",
    "文件夹名称：": "Folder name:",
    "零部件已移动到文件夹": "Part moved to the folder",
    "零部件已移出文件夹（未分类）": "Part moved out of the folder (uncategorized)",
    "重命名文件夹": "Rename Folder",
    "删除文件夹": "Delete Folder",
    "确定删除该文件夹？文件夹内的零部件会移到“未分类”，不会被删除。":
        "Delete this folder? Parts inside it will be moved to “Uncategorized” and will not be deleted.",
    "删除文件夹失败": "Failed to Delete Folder",
    "该零部件已不存在，列表将刷新。": "This part no longer exists; the list will be refreshed.",
    "柜本体随柜子自动创建，不能单独删除；请到“柜子管理”中删除整个柜子。":
        "The cabinet body is created automatically with the cabinet and cannot be deleted separately; delete the whole cabinet in Cabinet Manager.",
    "删除零部件": "Delete Part",
    "删除失败": "Delete Failed",
    "刷新图纸失败": "Failed to Refresh Drawing",
    "端子序号": "Terminal No.",

    # ---------- 图片素材 / 放置 ----------
    "（拖动到图纸放置）": "(Drag onto the drawing to place)",
    "导入图形": "Import Graphic",
    "无法读取图片：": "Cannot read image:",
    "图片": "Image",
    "请先在图片素材库中选择一张图片": "Select an image in the image asset library first",
    "删除图片素材": "Delete Image Asset",
    "恢复默认尺寸": "Restore Default Size",
    "编辑图片…": "Edit Image…",
    "重命名…": "Rename…",
    "重命名图片素材": "Rename Image Asset",
    "名称：": "Name:",
    "图片素材不存在或已损坏": "The image asset does not exist or is corrupted",
    "放置图片": "Place Image",
    "已放置图片素材（右下角手柄调大小）":
        "Image asset placed (use the bottom-right handle to resize)",
    "零部件本身不能拖入图纸，请拖动它的插头或端子点位":
        "A part cannot be dragged onto the drawing; drag its connector or terminal pins instead",
    "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg);;所有文件 (*.*)":
        "Image Files (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg);;All Files (*.*)",

    # ---------- 元件列表右键菜单 ----------
    "新建端子排…": "New Terminal Block…",
    "删除无柜子项目": "Delete No-Cabinet Project",
    "新建柜内零部件…": "New Inside Part…",
    "新建柜外零部件…": "New Outside Part…",
    "新建端子排（柜内）…": "New Terminal Block (Inside)…",
    "新建柜内零部件文件夹…": "New Inside Part Folder…",
    "柜子属性 / 插件 / 定义…": "Cabinet Attributes / Plugs / Definitions…",
    "新建柜子…": "New Cabinet…",
    "新建": "New",
    "零部件…": "Part…",
    "重命名文件夹…": "Rename Folder…",
    "端子排…": "Terminal Block…",
    "文件夹…": "Folder…",
    "定位到图纸": "Locate on Drawing",
    "放置到图纸": "Place on Drawing",
    "编辑零部件…": "Edit Part…",
    "移动到": "Move to",
    "移出文件夹（未分类）": "Move out of folder (uncategorized)",
    "（暂无零部件文件夹）": "(No part folders)",
    "修改端子数量…": "Change Terminal Count…",
    "放置插头到图纸": "Place Connector on Drawing",
    "放置引脚到图纸": "Place Pin on Drawing",
    "新建无柜子项目…": "New No-Cabinet Project…",
    "清除列表": "Clear List",

    # ---------- 工程文件操作 ----------
    "新建工程（选择存储位置）": "New Project (Choose Location)",
    "新建失败": "Create Failed",
    "另存工程": "Save Project As",
    "保存失败": "Save Failed",
    "工程为实时保存模式，无需手动保存":
        "The project saves in real time; manual saving is not needed",
    "通用": "General",
    "项目": "Project",
    "重命名零部件": "Rename Part",
    "添加分界线": "Add Divider",
    "请先选择一张图纸。": "Select a drawing first.",
    "无柜子模式不区分柜内/柜外，无需添加分界线":
        "No-cabinet mode does not distinguish inside/outside, so no divider is needed",
    "当前为无柜子模式，不区分柜内/柜外，无需添加分界线。":
        "No-cabinet mode is active; inside/outside are not distinguished, so no divider is needed.",
    "柜内/柜外分界线用于区分所属柜子，请先新建柜子后再添加分界线。":
        "The inside/outside divider distinguishes cabinets; create a cabinet before adding a divider.",
    "电气工程 (*.ocdb);;所有文件 (*.*)": "Electrical Project (*.ocdb);;All Files (*.*)",
    "PDF 文件 (*.pdf)": "PDF Files (*.pdf)",
    "DXF 文件 (*.dxf)": "DXF Files (*.dxf)",

    # ---------- 撤销 / 绘图操作 ----------
    "旋转圆弧": "Rotate Arc",
    "旋转图元": "Rotate Item",
    "镜像图元": "Mirror Item",
    "绘图操作": "Drawing Operation",
    "删除元件": "Delete Part",
    "放置元件": "Place Part",
    "删除导线": "Delete Wire",
    "添加导线": "Add Wire",
    "正式版覆盖当前图纸": "Overwrite Drawing with Release",
    "新导线默认属性": "Default New Wire Properties",
    "已更新新导线的默认属性": "Default properties for new wires updated",
    "导线已固定位置（不可移动）": "Wire position fixed (immovable)",
    "导线已解除位置固定": "Wire position unfixed",
    "剪贴板中没有导线": "No wires in the clipboard",
    "已在该处生成线标": "Wire label created here",
    "已删除该处线标": "Wire label deleted here",

    # ---------- 正式版图纸 ----------
    "（暂无正式版图纸）": "(No released drawings)",
    "正式版 #": "Release #",
    "请先打开一张图纸。": "Open a drawing first.",
    "查阅正式版图纸时不能发布，请先关闭查阅。":
        "Cannot publish while viewing a released drawing; close the view first.",
    "发布图纸为正式版": "Publish Drawing as Release",
    "发布失败。": "Publishing failed.",
    "当前图纸已发布为正式版。打开“文件 → 查阅正式版图纸”即可只读查看。":
        "The current drawing has been published as a release. Open “File → View Released Drawing” to view it read-only.",
    "正式版图纸不存在或已被删除。": "The released drawing does not exist or has been deleted.",
    "查阅正式版图纸：只读不可修改。如需修改，请用“文件 → 将正式版图纸覆盖当前图纸”。":
        "Viewing the released drawing: read-only. To modify it, use “File → Overwrite Current Drawing with Release”.",
    "已关闭查阅，返回当前图纸。": "View closed; back to the current drawing.",
    "覆盖": "Overwrite",
    "找不到对应的当前图纸。": "The corresponding current drawing cannot be found.",
    "将正式版图纸覆盖当前图纸": "Overwrite Current Drawing with Release",
    "已用正式版图纸覆盖当前图纸；如需恢复，请点击撤销（Ctrl+Z）。":
        "The current drawing has been overwritten by the release; click Undo (Ctrl+Z) to restore it.",

    # ---------- 文字 / 查找 / 线束导航 ----------
    "新建文字": "New Text",
    "编辑文字": "Edit Text",
    "未找到线号 ": "Wire number not found: ",
    "线束导航：定位线号 ": "Harness Navigation: locate wire number ",
    "查找 “": "Find “",
    "”：命中 ": "”: matched ",
    " 个页面、": " page(s), ",
    " 段相连导线（导航与导线绿色显示）":
        " connected wire segment(s) (navigation and wires shown in green)",

    # ---------- 窗口 / 布局 / 设备库 ----------
    "窗口布局已恢复初始位置": "Window layout restored to its initial state",
    "设备库": "Device Library",
    "图纸导航": "Drawing Navigation",
    "线束导航": "Harness Navigation",
    "图片素材库": "Image Assets",
    "图纸": "Drawing",
    "当前图纸": "Current Drawing",

    # ---------- 状态栏 / 提示消息 ----------
    "设置已保存": "Settings saved",
    "图框设置已更新": "Frame settings updated",
    "已插入示例设备，可在右侧设备库中双击查看或新建项目零部件":
        "Sample device inserted; in the Device Library on the right, double-click to view it or create a project part",
    "查阅正式版图纸时不能导出，请先关闭查阅。":
        "Cannot export while viewing a released drawing; close the view first.",
    "当前工程没有可导出的页面。": "The current project has no pages to export.",
    "请至少勾选一个页面。": "Check at least one page.",
    "导出 PDF": "Export PDF",
    "导出 DXF": "Export DXF",
    "正在导出 PDF…": "Exporting PDF…",
    "导出失败：": "Export failed:",
    "已导出 PDF：": "PDF exported: ",
    "写入失败：": "Write failed:",
    "已导出 DXF（": "DXF exported (",
    " 张图纸并排）：": " drawing(s) side by side): ",
    "端口排放置": "Terminal Block Placement",
    "端子排放置": "Terminal Block Placement",
    "电控柜端子放置": "Cabinet Terminal Placement",
    "插头": "Connector",
    "个点位": "pins",
    "点位放置": "Pin Placement",
    "点位": "Pin",
    "按插头 / 引脚顺序依次放置未使用的点位；\n每次点击图纸放置一个点位，Esc 退出放置模式。":
        "Place unused pins in connector/pin order;\neach click places one pin on the drawing; press Esc to exit placement mode.",
    "该零部件已全部放置。": "All pins of this part have been placed.",
    "已全部放置": "All Placed",
    "该零部件的全部点位已放置完成。": "All pins of this part have been placed.",
    "下一个：": "Next: ",
    "：已选 “": ": selected “",
    "”，剩余 ": "”, remaining ",
    " 个点位；点击图纸放置，Esc 退出": " pin(s); click the drawing to place, Esc to exit",
    "已选点位 “": "Selected pin “",
    "”：点击图纸放置；Esc 取消": "”: click the drawing to place; Esc to cancel",

    # ---------- 导线属性工具条 ----------
    "导线属性": "Wire Properties",
    "导线颜色": "Wire Color",
    "线宽（仅作用于新绘制的导线）": "Line width (applies to newly drawn wires only)",
    "线型：选中导线 / 矩形 / 椭圆时修改它们的线型；未选中时作为新绘制对象的默认线型":
        "Line style: changes the style of selected wires / rectangles / ellipses; when nothing is selected, sets the default for new objects",
    "导线颜色（": "Wire color (",
    "填充颜色": "Fill Color",
    "填充设置": "Fill Settings",
    "取消填充": "Remove Fill",
    "填充设置…": "Fill Settings…",
    "删除图形": "Delete Shape",
    "删除所选（零部件 / 文件夹）": "Delete Selection (Parts / Folders)",
    "退出当前模式": "Exit Current Mode",
    "已撤销：": "Undone: ",
    "已重做：": "Redone: ",

    # ---------- 柜子管理 / 分界线 ----------
    "无柜子项目": "No-Cabinet Project",
    "新建柜子": "New Cabinet",
    "新建无柜子项目": "New No-Cabinet Project",
    "删除柜子": "Delete Cabinet",
    "新建零部件": "New Part",
    "新建端子排": "New Terminal Block",
    "新建零部件文件夹": "New Part Folder",
    "重命名文件夹": "Rename Folder",
    "删除文件夹": "Delete Folder",
    "删除零部件": "Delete Part",
    "定位": "Locate",

    # ---------- 关于 ----------
    "关于 OrangeCircuit": "About OrangeCircuit",
    "<b>OrangeCircuit 电气原理图设计软件</b><br><br>设备库 / 柜子 / 项目零部件（柜内·柜外）/ 柜内柜外分界线 /<br>连续折线并线 / 跨页跨接 / PDF 导出<br><br>制作人：老橘":
        "<b>OrangeCircuit Schematic Design Software</b><br><br>Device Library / Cabinets / Project Parts (Inside · Outside) / Inside-Outside Divider /<br>Continuous Polyline Merging / Cross-Page References / PDF Export<br><br>Made by: Lao Ju",
    "未保存的工程": "Unsaved Project",
    "当前工程尚未保存到文件，是否另存？":
        "The current project has not been saved to a file. Save it now?",

    # ---------- 补充：历史 / 端子 / 覆盖确认 ----------
    "文件不存在": "File Not Found",
    "打开失败": "Open Failed",
    "请先在历史列表中选择一个工程（也可直接双击打开）":
        "Select a project in the history list first (or double-click it to open)",
    "请先在元件列表中新建端子排。": "Create a terminal block in the parts list first.",
    "请先在元件列表中新建带插头的电控柜。":
        "Create a cabinet with connectors in the parts list first.",
    "线号重复": "Duplicate Wire Number",
    "没有需要标注的线束（均已有线号或无导线）":
        "No bundles need designating (all already have numbers or contain no wires)",
    "已标注该处线标": "Wire label applied here",
    "确定要用该正式版图纸覆盖当前图纸吗？\n\n此操作会导致现有最新图纸内容全部消失。\n覆盖后仍可通过“撤销”（Ctrl+Z）恢复被覆盖的内容。":
        "Overwrite the current drawing with this released drawing?\n\nAll current drawing content will be lost.\nAfter overwriting, the previous content can still be restored with Undo (Ctrl+Z).",

    # ---------- 动态结构节点（trf 模板） ----------
    "跨接点（{n}组）": "Cross References ({n} groups)",
    "⟲{name}（{n}处）": "⟲{name} ({n} locations)",
    "跨接块（{n}组）": "Cross Blocks ({n} groups)",
    "▣{name}（{n}块 · {p}点）": "▣{name} ({n} blocks · {p} pins)",
    "{prefix}（{n}）": "{prefix} ({n})",
    "{des}    {count} 根 / {pages} 页": "{des}    {count} wires / {pages} pages",
    "{label}（{shortcut}）": "{label} ({shortcut})",
    "右旋 90°（{shortcut}）": "Rotate 90° CW ({shortcut})",
    "：{extra}": ": {extra}",
}
