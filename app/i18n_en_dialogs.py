"""中文 → 英文 词典（对话框与编辑器部分：设备库、符号编辑器等）。"""

EN_MAP = {
    # ---------- 设备库 / 对话框：通用按钮与标签 ----------
    "复制": "Duplicate",
    "确认": "Confirm",
    "附件": "Attachments",
    "基本信息": "Basic Info",
    "插头与引脚": "Connectors & Pins",
    "端子序号与引脚": "Terminal Nos. & Pins",
    "符号与点位": "Symbol & Pin Points",
    "新建类型…": "New Category…",
    "新建设备类型": "New Device Category",
    "类型名称：": "Category name:",
    "归属:": "Library:",
    "类型:": "Category:",
    "符号变体:": "Symbol Variant:",
    "物料型号:": "Part Number:",
    "备注:": "Remark:",
    "元件备注:": "Component Remark:",
    "默认（沿用零部件）": "Default (From Device)",
    "文字颜色:": "Text Color:",
    "选择颜色…": "Choose Color…",
    "点位:": "Connection Point:",
    "点位备注:": "Point Remark:",
    "插头备注:": "Connector Remark:",
    "点位备注": "Point Remark",
    "点位备注（元件列表）": "Point Remark (Component List)",
    "元件类型:": "Part Category:",
    "添加至设备库": "Add to Device Library",
    "设备库管理": "Device Library Manager",
    "未命名设备": "Unnamed Device",
    "（未命名）": "(Unnamed)",
    "打开配置…": "Open Settings…",
    "复制设备…": "Duplicate Device…",
    "删除设备": "Delete Device",
    "保存工程到文件…": "Save Project to File…",
    "搜索名称 / 物料型号": "Search name / part number",
    "双击设备可打开配置": "Double-click a device to open its settings",
    "修改后自动保存（无需手动点击保存）":
        "Saved automatically after changes (no manual save needed)",

    # ---------- 设备库：归属 / 元件类型 / 符号变体 ----------
    "通用设备库": "General Device Library",
    "项目设备库": "Project Device Library",
    "项目设备库（当前工程）": "Project Device Library (current project)",
    "通用设备库（跨项目共享）": "General Device Library (shared across projects)",
    "名称与{lib}中的“{name}”重复，请修改一个名称后再添加。":
        "The name duplicates “{name}” in {lib}. Change one of the names before adding.",
    "名称与{lib}中的“{name}”重复，请修改一个名称。":
        "The name duplicates “{name}” in {lib}. Please change one of the names.",
    "设备名称“{name}”已存在于{lib}。通用设备库与项目设备库等效，必须修改其中一个名称。":
        "The device name “{name}” already exists in {lib}. "
        "The General and Project device libraries are equivalent, so one of the names must be changed.",
    "{label}（{n}）": "{label} ({n})",
    "{lib}：新增设备…": "{lib}: New Device…",
    "删除所选设备（{n} 个）": "Delete Selected Devices ({n})",
    "继电器": "Relay",
    "接触器": "Contactor",
    "控制器": "Controller",
    "传感器": "Sensor",
    "开关/按钮": "Switch / Button",
    "断路器": "Breaker",
    "电源": "Power Supply",
    "端子": "Terminal",
    "其他": "Other",
    "单体符号（传感器、开关等，一个符号多点位）":
        "Single symbol (sensors, switches, etc.; one symbol with multiple pins)",
    "分离符号（继电器、接触器等，线圈、触点等按插头分别绘制）":
        "Split symbol (relays, contactors, etc.; coils and contacts drawn by connector)",
    "端子排（1 个端子序号 + 多个引脚；多层用引脚名区分）":
        "Terminal block (1 terminal number + multiple pins; use pin names for layers)",
    "多页分布（控制器、电控柜等，点位可跨多张图纸排布）":
        "Multi-page (controllers, cabinets, etc.; pins placed across drawing pages)",

    # ---------- 新建设备对话框 ----------
    "名称，如：中间继电器": "Name, e.g. intermediate relay",
    "物料型号（可选）": "Part Number (optional)",
    "端子排固定 1 个端子序号；端子序号里配几个引脚就有几个点位（引脚名决定点位标号，如 A/B → 1A、1B）":
        "A terminal block has exactly 1 terminal number; the pins configured under it are the "
        "pin points (pin names set the point labels, e.g. A/B → 1A, 1B)",
    "名称不能为空": "Name Required",
    "请填写零部件名称。": "Please enter the part name.",
    "名称重复": "Duplicate Name",
    "该名称已存在于另一个设备库中。通用设备库与项目设备库等效，请修改一个名称后再添加。":
        "This name already exists in the other device library. "
        "The General and Project device libraries are equivalent, so change one of the names before adding.",

    # ---------- 设备库主对话框 ----------
    "鼠标滚轮缩放；按住左键拖动平移；双击恢复自适应":
        "Scroll to zoom; hold the left button to pan; double-click to fit",
    "插头（可创建多个）": "Connectors (multiple allowed)",
    "插头序号": "Connector No.",
    "零件端插头型号": "Part-side Connector Model",
    "线束端插头型号": "Harness-side Connector Model",
    "添加插头": "Add Connector",
    "删除插头": "Delete Connector",
    "（未导入插头图片）": "(No connector image imported)",
    "导入图片…": "Import Image…",
    "把图片导入到当前选中的插头":
        "Import an image into the currently selected connector",
    "导入 DXF…": "Import DXF…",
    "把 DXF 图示导入到当前选中的插头":
        "Import a DXF drawing into the currently selected connector",
    "插头图片": "Connector Image",
    "选择 DXF 文件": "Select DXF File",
    "无法读取该 DXF，文件中没有可用的线条。":
        "Unable to read this DXF because it contains no usable lines.",
    "无法生成 DXF 预览图。": "Unable to generate a DXF preview.",
    "请先在上方插头列表中选择一个插头。": "Select a connector in the list above first.",
    "清除图片": "Clear Image",
    "宽 ": "W ",
    "高 ": "H ",
    "引脚定义": "Pin Definition",
    "针脚号": "Pin No.",
    "引脚序号": "Pin No.",
    "添加引脚": "Add Pin",
    "删除引脚": "Delete Pin",
    "可按住 Ctrl / Shift 多选引脚后一次删除":
        "Hold Ctrl / Shift to select several pins and delete them at once",
    "添加附件（手册）": "Add Attachment (Manual)",
    "导出选中": "Export Selected",
    "附件作为元件手册存储在工程文件内：":
        "Attachments are stored inside the project file as part manuals:",
    "打开图形化符号编辑器…": "Open Graphical Symbol Editor…",
    "恢复自动布局": "Restore Auto Layout",
    "引脚点位（由插头引脚生成；位置请在图形化编辑器中拖动调整）:":
        "Pin points (generated from connector pins; drag them in the graphical editor to adjust):",
    "引脚点位（由端子序号下的引脚生成；位置请在图形化编辑器中拖动调整）:":
        "Pin points (generated from the pins under the terminal number; drag them in the "
        "graphical editor to adjust):",
    "端子序号（每片端子一个）": "Terminal Nos. (one per terminal)",
    "添加端子序号": "Add Terminal No.",
    "删除端子序号": "Delete Terminal No.",
    "导入端子说明图…": "Import Terminal Diagram…",
    "端子排只能有 1 个端子序号；多层请在引脚名里区分":
        "A terminal block can only have 1 terminal number; distinguish layers by pin name",
    "单体符号只能有 1 个插头；如需多个请把符号变体改为分离符号或多页分布":
        "A single symbol can only have 1 connector; to use several, change the symbol variant to "
        "split symbol or multi-page",
    "该符号变体只能有 1 个插头；标红的插头需要删除后重新创建":
        "This symbol variant allows only 1 connector; the connectors shown in red must be "
        "deleted and recreated",
    "端子说明图": "Terminal Diagram",
    "线束端插头图示": "Harness-side Connector Image",
    "导入{label}": "Import {label}",
    "选择{label}": "Select {label}",
    "图片 ({pats});;所有文件 (*.*)": "Images ({pats});;All Files (*.*)",
    "请先在上方插头列表中选择一个插头。":
        "Please select a connector in the list above first.",
    "确定删除该设备？其插头、引脚、附件将一并删除。":
        "Delete this device? Its connectors, pins and attachments will be deleted as well.",
    "名称与{lib}中的“{name}”重复，请修改一个名称。":
        "The name duplicates “{name}” in {lib}. Please change one of the names.",
    "无法添加": "Cannot Add",
    "单体符号只能有 1 个插头；如需多个插头，请先在“基本信息”里把符号变体改为“分离符号”或“多页分布”。":
        "A single symbol can only have 1 connector. To use several connectors, first change the "
        "symbol variant to “Split symbol” or “Multi-page” on the Basic Info tab.",
    "确定要删除所选的 {n} 个引脚吗？此操作不可恢复。":
        "Delete the {n} selected pins? This cannot be undone.",
    "（默认）": "(Default)",
    "图形化点位": "Graphical Pin Points",
    "请先在“插头与引脚”页为该设备定义引脚。":
        "Please define pins for this device on the Connectors & Pins tab first.",
    "端子序号（分组）:": "Terminal No. (group):",
    "插头（分组）:": "Connector (group):",
    "多页分布": "Multi-page",
    "插头下拉仅作分组": "the connector dropdown is only for grouping",
    "端子序号仅作分组": "the terminal number is only for grouping",

    # ---------- 符号模式状态（内部状态提示） ----------
    "<span style='color:#2e7d32'>当前：{kind}按引脚独立图形（每个引脚单独编辑，{group}）</span>":
        "<span style='color:#2e7d32'>Current: {kind} with one shape per pin "
        "(each pin edited separately; {group})</span>",
    "<span style='color:#2e7d32'>当前：按插头独立符号（{n}/{total} 个插头已自定义，"
    "拖入插头即按其符号渲染）</span>":
        "<span style='color:#2e7d32'>Current: one symbol per connector "
        "({n}/{total} connectors customized; a dragged connector uses its own symbol)</span>",
    "<span style='color:#2e7d32'>当前：图形化自定义符号 （{n_shapes} 个形状 · "
    "{n_pins} 个引脚点位 · {w:.0f}×{h:.0f}px）</span>":
        "<span style='color:#2e7d32'>Current: graphical custom symbol "
        "({n_shapes} shapes · {n_pins} pin points · {w:.0f}×{h:.0f}px)</span>",
    "<span style='color:#ef6c00'>当前：仅自定义点位（旧格式，无图形化形状）</span>":
        "<span style='color:#ef6c00'>Current: custom pin points only "
        "(legacy format, no graphical shapes)</span>",
    "<span style='color:#616161'>当前：自动布局符号（由设备库引脚自动排布）</span>":
        "<span style='color:#616161'>Current: auto-layout symbol "
        "(arranged automatically from the device library pins)</span>",

    # ---------- 附件 ----------
    "选择附件（手册 PDF 等）": "Select Attachment (manual PDF, etc.)",
    "导出附件": "Export Attachment",
    "重命名附件": "Rename Attachment",
    "新文件名（可省略原扩展名）：": "New filename (original extension is optional):",
    "请输入有效的附件文件名。": "Enter a valid attachment filename.",
    "此文件名由程序保留。": "This filename is reserved by the application.",
    "打开附件": "Open Attachment",
    "无法打开附件：{err}": "Cannot open attachment: {err}",
    "点击左侧附件查看预览。": "Select an attachment on the left to preview it.",
    "正在用 Word 生成预览…": "Generating the preview in Word…",
    "此电脑需要安装 Microsoft Word 才能预览 DOCX。": "Microsoft Word is required to preview DOCX files.",
    "Word 生成预览超时。双击附件可打开。": "Word took too long to generate the preview. Double-click to open the attachment.",
    "Word 无法生成此文档的预览。双击附件可打开。": "Word could not generate the preview. Double-click to open the attachment.",
    "页码": "Page",
    "缩放": "Zoom",
    "按住左键拖动文档，Ctrl + 滚轮缩放。": "Drag with the left mouse button to pan. Use Ctrl + wheel to zoom.",
    "仅显示文件开头。双击左侧附件可查看全文。": (
        "Only the beginning is shown. Double-click the attachment to open the full file."),
    "无法预览此文件。双击左侧附件可打开。": (
        "This file cannot be previewed. Double-click the attachment to open it."),

    # ---------- 图形化符号与点位编辑器：工具栏 ----------
    "图形化符号与点位编辑器": "Graphical Symbol & Pin Point Editor",
    "选中需要标注的点位": "Select the pin to annotate",
    "点击引脚字段按钮后，在图形上选择对应点位，字段会绑定到该引脚。": (
        "Click a pin field, then select its pin in the drawing."),
    "选择（Esc）": "Select (Esc)",
    "矩形：在画布拖出方框": "Rectangle: drag a box on the canvas",
    "椭圆：在画布拖出椭圆": "Ellipse: drag an ellipse on the canvas",
    "直线：在画布拖出直线": "Line: drag a line on the canvas",
    "序号：显示选中引脚的序号（按引脚名字自动生成）":
        "Pin No.: show the number of the selected pin (generated from the pin name)",
    "导入图形：支持 PNG/JPG/BMP/GIF/WEBP/SVG 图片与 DXF 线条":
        "Import Graphic: supports PNG/JPG/BMP/GIF/WEBP/SVG images and DXF lines",
    "旋转 90°：把选中的图形/说明绕自身中心旋转":
        "Rotate 90°: rotate the selected shapes/labels around their own center",
    "统一图形：可统一当前、指定或全部插头":
        "Unify Shapes: apply to the current connector, a chosen connector, or all connectors",
    "统一当前插头": "Unify Current Connector",
    "统一指定插头": "Unify Chosen Connector",
    "统一全部插头": "Unify All Connectors",
    "删除所选（Del）：图形/说明直接删除；引脚序号隐藏（引脚保留）":
        "Delete Selected (Del): shapes/labels are deleted; pin numbers are hidden (pins kept)",
    "适应大小：一键回到自适应大小，完整显示虚线框与符号":
        "Fit: return to the fitted size so the frame and symbol are fully visible",
    "提示：Esc 回选择；按住中键/右键平移；滚轮缩放":
        "Hint: Esc returns to select; hold the middle/right button to pan; scroll to zoom",

    # ---------- 编辑器：说明文字对话框 ----------
    "添加说明": "Add Label",
    "输入文字；或点下面的定义插入占位符":
        "Enter text, or click a definition below to insert a placeholder",
    "可引用的定义（插入后在图纸上按对应含义替换）：":
        "Definitions you can reference (replaced with the matching value on the drawing):",
    "提示：{pin} 按当前引脚显示；{pin:引脚ID} 只显示指定引脚（例如 {pin:1000055}，整元件只显示一次）。":
        "Tip: {pin} follows the current pin; {pin:pin ID} shows only the given pin "
        "(for example {pin:1000055}) once per element.",
    "零部件名称（设备库）": "Part Name (device library)",
    "元件名称（元件列表）": "Element Name (parts list)",
    "元件备注（元件列表）": "Element Remark (parts list)",
    "引脚序号": "Pin No.",
    "引脚定义（设备库）": "Pin Definition (device library)",
    "引脚类型": "Pin Type",
    "引脚类型（设备库）": "Pin Type (device library)",
    "引脚备注（设备库）": "Pin Remarks (device library)",
    "预览：{text}": "Preview: {text}",
    "（空）": "(empty)",

    # ---------- 编辑器：画布 ----------
    "序号：拖动可调整位置（相对点位保存，图纸同步生效）":
        "Pin No.: drag to adjust its position (saved relative to the pin and applied to the drawing)",
    "插头: {model}\n引脚: {label}": "Connector: {model}\nPin: {label}",
    "说明文字：双击改内容（支持 {name}零部件名称 {element}元件名称 "
    "{remark}元件备注 {plug}插头型号 {pin}引脚序号 {pin:引脚ID}指定引脚 "
    "{term}端子序号 {pin_def}引脚定义 {pin_desc}引脚说明；不含定义时即普通文字）；\n"
    "位置拖动、字号/颜色/角度在右侧面板修改；保存后按占位符适配":
        "Label: double-click to edit the text (supports {name}part name {element}element name "
        "{remark}element remark {plug}connector model {pin}pin no. {pin:pin ID}given pin "
        "{term}terminal no. "
        "{pin_def}pin definition {pin_desc}pin description; text without definitions is plain "
        "text);\nDrag to move; font size/color/angle are edited in the right panel; "
        "applied to every pin by placeholders after saving",
    "说明：文字/说明（可引用定义：{name}零部件名称 {element}元件名称 "
    "{remark}元件备注 {plug}零件端插头型号 "
    "{wire_plug}线束端插头型号 {plug_no}插头序号 {pin}引脚序号 "
    "{term}端子序号；端子排只提供端子序号与引脚序号）\n"
    "不含定义时就是普通文字":
        "Label: text/label (can reference definitions: {name}part name {element}element name "
        "{remark}element remark {plug}part-side connector model "
        "{wire_plug}harness-side connector model {plug_no}connector no. {pin}pin no. "
        "{term}terminal no.; terminal blocks only provide terminal no. and pin no.)\n"
        "Text without definitions is plain text",
    "符号占位范围 {w:.0f}×{h:.0f}px\n"
    "虚线框中心与图纸原点一致；拖右下角蓝色手柄可调大小；右侧面板输入框亦可修改":
        "Symbol footprint {w:.0f}×{h:.0f}px\n"
        "The frame center matches the drawing origin; drag the blue handle at the bottom-right "
        "to resize, or use the boxes in the right panel",
    "图片丢失": "Image Missing",
    "载入符号时找不到图片文件：\n{path}\n（该图形项将被跳过）":
        "Image file not found while loading the symbol:\n{path}\n(this item will be skipped)",

    # ---------- 编辑器：右侧属性面板 ----------
    "图形属性": "Shape Properties",
    "引脚点位（由插头引脚生成，只读；点击可在画布上选中对应引脚）:":
        "Pin points (generated from connector pins; read-only, click to select "
        "the matching pin on the canvas):",
    "端子点大小：画布上点位圆点的半径（图纸渲染同步）":
        "Pin dot size: radius of the pin dots on the canvas (applied to the drawing)",
    "符号尺寸": "Symbol Size",
    "虚线框大小:": "Frame size:",
    "端子点大小:": "Pin dot size:",
    "模板预览": "Template Preview",
    "预览插头:": "Preview Connector:",
    "（未命名插头）": "(Unnamed connector)",
    "{model}（{count} 针）": "{model} ({count} pins)",
    "点位书签：点击切换引脚；双击改标签":
        "Pin bookmarks: click to switch pins; double-click to rename",
    "未选中图形：单击画布中的图形即可编辑":
        "No shape selected: click a shape on the canvas to edit it",
    "类型：{kind}": "Type: {kind}",
    "矩形": "Rectangle",
    "椭圆": "Ellipse",
    "直线": "Line",
    "文字": "Text",
    "宽": "W",
    "高": "H",
    "角度": "Angle",
    "字号": "Font Size",
    "圆心X": "Center X",
    "圆心Y": "Center Y",
    "半径X": "Radius X",
    "半径Y": "Radius Y",
    "序号X": "Label X",
    "序号Y": "Label Y",
    "拖动滑条调节数值": "Drag the slider to adjust the value",
    "线条色": "Line Color",
    "填充色": "Fill Color",
    "点位色": "Pin Color",
    "无填充（交叉线）": "No fill (cross lines)",
    "当前颜色（点击打开取色器）": "Current color (click to open the color picker)",
    "自定义颜色：取色后加入默认颜色":
        "Custom color: picked colors are added to the defaults",
    "选择点位颜色": "Select Pin Color",

    # ---------- 编辑器：操作提示与消息 ----------
    "添加序号": "Add Pin Number",
    "当前画布还没有引脚点位。": "There are no pin points on the canvas yet.",
    "请先在画布中选中一个引脚点位，再点“序号”。":
        "Select a pin point on the canvas first, then click “Pin No.”.",
    "统一图形": "Unify Shapes",
    "没有其他点位可统一。": "There are no other pin points to unify.",
    "全部 {n} 个插头": "all {n} connectors",
    "当前插头": "the current connector",
    "插头 {plug}": "connector {plug}",
    "将把当前点位的图形、说明与点位属性覆盖到{scope}的 {n} 个引脚。\n"
    "此操作会替换这些引脚已有的图形与说明，是否继续？":
        "The current pin's shapes, labels and pin properties will be copied to "
        "{n} pins of {scope}.\nThis replaces the existing shapes and labels of those pins. Continue?",
    "已把当前图形、说明与点位属性统一到{scope}其余 {n} 个引脚":
        "Applied the current shapes, labels and pin properties to the other {n} pins of {scope}",
    "引脚 {pid}：点击编辑该点位图形；双击改标签":
        "Pin {pid}: click to edit this pin's shapes; double-click to rename",
    "图形文件 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.dxf);;"
    "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg);;"
    "DXF 线条 (*.dxf);;所有文件 (*.*)":
        "Graphic Files (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.dxf);;"
        "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg);;"
        "DXF Lines (*.dxf);;All Files (*.*)",
    "无法读取该文件。": "Cannot read this file.",
    "导入 DXF": "Import DXF",
    "DXF 文件 (*.dxf);;所有文件 (*.*)": "DXF Files (*.dxf);;All Files (*.*)",
    "缺少库": "Missing Library",
    "导入 DXF 需要 ezdxf 库。\n请在命令行运行：\n    pip install ezdxf":
        "Importing DXF requires the ezdxf library.\nPlease run in a command line:\n    pip install ezdxf",
    "读取失败：{err}": "Read failed: {err}",
    "编辑引脚": "Edit Pin",
    "pin_id = {pid}\n引脚标签:": "pin_id = {pid}\nPin label:",
    "当前符号还没有任何引脚点位。\n\n"
    "这样创建的元器件在原理图上没有可以连线的针脚。\n是否仍要保存？":
        "This symbol has no pin points yet.\n\n"
        "The part created this way has no pins that can be wired on the schematic.\n"
        "Save anyway?",

    # ---------- 设备库侧边面板 ----------
    "（线束端 {wire}）": "(harness side {wire})",
    "（{n} 针）:": "({n} pins):",
    "确定要删除所选 {n} 个设备吗？此操作不可恢复。":
        "Delete the {n} selected devices? This cannot be undone.",
    "确定要删除该设备吗？此操作不可恢复。":
        "Delete this device? This cannot be undone.",
}
