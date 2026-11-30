"""中文 → 英文 词典（窗口与图形部分：线束图、零部件对话框、画布、数据库显示名）。"""

EN_MAP = {
    # ---------- 通用：位置 / 线型 / 占位 ----------
    "{mount}零部件": "{mount} component",
    "实线": "Solid",
    "虚线": "Dashed",
    "点线": "Dotted",
    "点划线": "Dash-dot",
    "未命名": "Unnamed",
    "提示": "Notice",
    "删除图元": "Delete item",
    "新增图形": "Add shape",
    "框选": "Rubber-band select",
    "移动导线": "Move wire",
    "移动图元": "Move item",
    "重命名零部件…": "Rename part…",

    # ---------- 线束图窗口 ----------
    "滚轮缩放图示，按住右键拖动平移": "Scroll to zoom; drag with the right button to pan",
    "（未导入插头图示）": "(No connector image imported)",
    "（该零部件或插头已删除）": "(This part or connector has been deleted)",
    "从线束图中移除": "Remove from harness diagram",
    "引脚名称": "Pin name",
    "线号": "Wire no.",
    "线径": "Wire size",
    "线束标注": "Harness Label",
    "线束信息": "Harness Info",
    "未填": "Not set",
    "线束长度": "Harness length",
    "清除该线束的线号、颜色与线径标注": "Clear the wire no., color and wire size of this bundle",
    "（无线号）": "(No wire no.)",
    "编辑线束标注…": "Edit harness label…",
    "删除线束标注": "Delete harness label",
    "删除该线束": "Delete this bundle",
    "图框": "Frame",
    "直接输入图框宽度，自动生成图框": "Enter the frame width directly to generate the frame",
    "画线束": "Draw harness",
    "中断点": "Break point",
    "在线束上插入分支点，表示线束分支": "Insert a branch point on a bundle to mark a branch",
    "输入线束长度": "Enter harness length",
    "点击对应线束端，输入长度 mm": "Click the bundle end and enter its length in mm",
    "切换线束图；各线束的卡片、线束与图框尺寸独立保存":
        "Switch harness diagram; each harness keeps its own cards, bundles and frame size",
    "新建线束": "New Harness",
    "新增一份线束图并切换到该线束": "Add a harness diagram and switch to it",
    "柜外零部件 / 柜子插头\n拖动插头到右侧图中":
        "Field parts / cabinet connectors\nDrag a connector into the drawing on the right",
    "全部零部件\n拖动插头到右侧图中":
        "All parts\nDrag a connector into the drawing on the right",
    "全部零部件": "All parts",
    "（无零部件）": "(No parts)",
    "线号（点击高亮线束）": "Wire no. (click to highlight the bundle)",
    "柜子插头": "Cabinet connectors",
    "（无柜外零部件）": "(No field parts)",
    "（无柜子插头）": "(No cabinet connectors)",
    "（工程中暂无线号）": "(No wire no. in this project yet)",
    "已放入线束图": "Placed in harness diagram",
    "未放入线束图": "Not placed in harness diagram",
    "线束名称：": "Harness name:",
    "已插入中断点（分支）；可点击“输入线束长度”为分支填写长度":
        "Branch point inserted; click “Enter harness length” to fill in the branch length",
    "画线束：左键落点（靠近图示中心自动连接），双击 / 右键 / Enter 完成":
        "Draw harness: click to place points (auto-connect near the image center); "
        "finish with double-click / right-click / Enter",
    "画线束：左键依次落点，双击 / 右键 / Enter 完成":
        "Draw harness: click points in order; finish with double-click / right-click / Enter",
    "中断点：点击线束插入分支点": "Break point: click a bundle to insert a branch point",
    "输入线束长度：点击对应线束（或线束端）后输入 mm":
        "Harness length: click the bundle (or bundle end) and enter mm",
    "输入线束长度：点击对应线束端后输入 mm":
        "Harness length: click the bundle end and enter mm",
    "已放置 {n} 个插头 · {m} 条线束": "{n} connectors · {m} bundles placed",
    "图号: ": "Drawing no.: ",
    "设计: ": "Designed by: ",
    "审核: ": "Checked by: ",
    "日期: ": "Date: ",

    # ---------- 零部件对话框 ----------
    "编辑零部件": "Edit Part",
    "项目中的应用名称，如：主控制器、回油压力传感器":
        "Name used in this project, e.g. main controller, return pressure sensor",
    " 个": " pcs",
    "批量新建：名称填基础名（如 KA），数量填 10 → 自动生成 KA1~KA10":
        "Batch create: enter a base name (e.g. KA) and a quantity of 10 → KA1~KA10 are generated",
    "数量:": "Quantity:",
    "基础名称，如 KA；数量填 10 → 自动生成 KA1~KA10":
        "Base name, e.g. KA; quantity 10 → KA1~KA10 are generated",
    "设备零部件（关联设备库型号）": "Device part (linked to a device library model)",
    "柜子引用（把另一个柜子当零部件）": "Cabinet reference (another cabinet as a part)",
    "新建…": "New…",
    "在当前柜子/柜内柜外下新建零部件文件夹":
        "Create a part folder under the current cabinet / mounting",
    "所属柜子:": "Cabinet:",
    "位置:": "Mounting:",
    "文件夹:": "Folder:",
    "引用柜子:": "Referenced cabinet:",
    "关联设备库（双击选择具体型号，设备库本身不分柜内柜外；选定后其插头自动生成，可在元件列表中单独拖入图纸）:":
        "Device library (double-click to pick a model; the library is not split by mounting; "
        "its connectors are generated automatically and can be dragged into the drawing "
        "individually from the component list):",
    "新建设备…": "New device…",
    "新建设备时可选择添加到通用设备库（跨项目共享）或当前项目设备库":
        "When creating a device you can add it to the shared library or to this project's library",
    "柜内零部件无需区分类型，柜子类型仅在柜外新建或柜本体使用。":
        "Cabinet-side parts need no type; the cabinet type is only used for field parts or the cabinet body.",
    "（未分配柜子）": "(No cabinet)",
    "（未分类）": "(Uncategorized)",
    "未指定柜子": "No cabinet specified",
    "请先选择所属柜子。": "Select a cabinet first.",
    "请选择所属柜子。": "Select a cabinet.",
    "新建文件夹": "New Folder",
    "类型为柜子引用，无需选择设备型号。": "Type is cabinet reference; no device model needed.",
    "已关联设备：{name}  {pn}    插头 {conns} 个 / 点位 {pins} 个（自动生成）":
        "Linked device: {name}  {pn}    {conns} connectors / {pins} pins (auto-generated)",
    "请填写该零部件在本项目中的名称。": "Enter this part's name for the project.",
    "未关联设备": "No device linked",
    "请选择设备库中的具体型号。": "Select a specific model from the device library.",
    "未引用柜子": "No cabinet referenced",
    "请选择要作为零部件引用的柜子。": "Select the cabinet to reference as a part.",

    # ---------- 端子排对话框 ----------
    "留空则自动使用型号名称": "Leave empty to use the model name",
    " 个端子": " terminals",
    "端子排名称:": "Terminal block name:",
    "端子型号（设备库）:": "Terminal model (device library):",
    "端子数量:": "Terminal count:",
    "（{n} 个引脚）": " ({n} pins)",
    "（未定义点位）": " (no pins defined)",
    "该型号还没有插头与引脚，请先在设备库中定义。":
        "This model has no connector or pins yet; define them in the device library first.",
    "该型号含 {n} 个端子序号（多层端子）：每片端子会复制全部端子序号。":
        "This model has {n} terminal numbers (multi-level): every terminal copies all of them.",
    "1 片端子 = 1 个端子序号，含 {pins} 个引脚。":
        "1 terminal = 1 terminal number with {pins} pins.",
    "新建后按端子数量生成 1..N 号端子，每个端子含全部引脚。":
        "After creating, terminals 1..N are generated per the count, each with all pins.",
    "未选择型号": "No model selected",
    "请先在设备库中新建端子排型号（端子分类）。":
        "Create a terminal block model (terminal category) in the device library first.",

    # ---------- 柜子对话框 / 柜子管理 ----------
    "编辑柜子": "Edit Cabinet",
    "如：+AP1": "e.g. +AP1",
    "每行一条，如：\n防护等级=IP54\n尺寸=2000×800×600\n插件=风机插件\n定义=现场操作箱":
        "One per line, e.g.\nProtection=IP54\nSize=2000×800×600\nPlug-in=fan module\n"
        "Definition=field control box",
    "柜子名称:": "Cabinet name:",
    "柜号:": "Cabinet code:",
    "属性 / 插件 / 定义:": "Attributes / plug-ins / definition:",
    "设备库…": "Device library…",
    "柜体设备（设备库）:": "Cabinet body device (device library):",
    "柜体符号:": "Cabinet symbol:",
    "柜子的重载/多针插头在柜体设备上定义（设备库 → 柜子分类），与零部件的插头点位机制相同。":
        "The cabinet's heavy-duty / multi-pin connectors are defined on the cabinet body device "
        "(device library → cabinet category), same as the connector pin mechanism for parts.",
    "{name}（{n} 个插头）": "{name} ({n} connectors)",
    "图形化柜体符号…": "Graphical cabinet symbol…",
    "当前：{shapes} 形状 · {pins} 引脚 · {w}×{h}px":
        "Current: {shapes} shapes · {pins} pins · {w}×{h}px",
    "当前：默认柜体矩形（未图形化）": "Current: default cabinet rectangle (not graphical)",
    "请填写柜子名称。": "Enter a cabinet name.",
    "已存在名为 “{name}” 的柜子，请换一个名称。":
        "A cabinet named “{name}” already exists; choose another name.",
    "未关联柜体设备": "No cabinet body device linked",
    "柜子必须从零件库中调用柜体设备（柜子分类）。\n请点击右侧“设备库…”按钮，先在设备库中新建柜子类型设备并定义其插头。":
        "A cabinet must use a cabinet body device from the part library (cabinet category).\n"
        "Click the “Device library…” button and create a cabinet-type device with its "
        "connectors first.",
    "柜子管理": "Cabinet Manager",
    "项目模式": "Project mode",
    "有柜子模式（柜内 / 柜外 + 分界线）": "Cabinet mode (cabinet / field + divider)",
    "无柜子模式（不区分柜内 / 柜外）": "No-cabinet mode (cabinet / field not distinguished)",
    "柜子（创建后自动生成图纸文件夹与\"零部件说明\"文件夹）:":
        "Cabinets (a drawing folder and a \"Part Notes\" folder are created automatically):",
    "属性 / 插件 / 定义…": "Attributes / plug-ins / definition…",
    "请先删除无柜子项目": "Delete the no-cabinet project first",
    "无柜子模式：零部件平铺显示，不区分柜内/柜外，无需分界线。（柜子数据保留，切回有柜子模式即可恢复）":
        "No-cabinet mode: parts are shown flat, without cabinet/field distinction or dividers. "
        "(Cabinet data is kept; switch back to cabinet mode to restore it.)",
    "有柜子模式：柜子下区分柜内/柜外，可按图纸添加柜内外分界线。":
        "Cabinet mode: parts are split into cabinet/field, and dividers can be added per page.",
    "确定删除无柜子项目 “{name}”？\n\n其中的全部零部件都会被删除，项目模式将回到有柜子模式。":
        "Delete the no-cabinet project “{name}”?\n\nAll its parts will be deleted and the "
        "project returns to cabinet mode.",
    "确定删除柜子 “{name}”？\n\n其柜内/柜外零部件、柜本体引用、分界线以及同名图纸文件夹都会被删除。":
        "Delete the cabinet “{name}”?\n\nIts cabinet/field parts, cabinet body reference, "
        "dividers and same-named drawing folder will also be deleted.",
    "编辑柜内/柜外分界线": "Edit Cabinet/Field Divider",
    "删除该分界线": "Delete This Divider",
    "确定删除当前分界线？": "Delete the current divider?",
    "如：上进 / 下出": "e.g. top in / bottom out",
    "柜内方向": "Cabinet side",
    "分界线以上为柜内": "Above the divider is cabinet side",
    "分界线以下为柜内": "Below the divider is cabinet side",
    "归属柜子:": "Cabinet:",
    "标注:": "Label:",
    "位置（距图框顶部）:": "Position (from frame top):",

    # ---------- 画布 ----------
    "柜子：{name}\n可作为柜内/柜外元件被其他柜子引用":
        "Cabinet: {name}\nCan be referenced by other cabinets as a cabinet/field component",
    "{name}\n型号: {pn}\n{mount}": "{name}\nModel: {pn}\n{mount}",
    "\n设备库: {name}": "\nDevice library: {name}",
    "\n仅渲染插头: {model}": "\nRender connector only: {model}",
    "线圈": "Coil",
    "触点": "Contact",
    "跨接 → ": "Jumper → ",
    "跨接点：可拖动沿导线移动；Delete 删除；双击修改名称":
        "Jumper point: drag along the wire to move; Delete to remove; double-click to rename",
    "文字备注：拖动调整位置，双击修改内容与样式（支持多行）":
        "Text note: drag to move; double-click to edit content and style (multi-line)",
    "矩形 / 椭圆：拖动移动，右下角手柄调大小，双击设置填充，Delete 删除":
        "Rectangle / ellipse: drag to move, bottom-right handle to resize, double-click to set "
        "fill, Delete to remove",
    "图片素材：拖动移动，右下角手柄调大小，Delete 删除":
        "Image asset: drag to move, bottom-right handle to resize, Delete to remove",
    "该零部件 “{name}” 已存在于图纸中，位置已高亮。":
        "The part “{name}” already exists on the page; its position is highlighted.",
    "日期 / 页名": "Date / page name",
    "{banner}｜本图为正式版图纸，无法修改":
        "{banner} | This is a released drawing and cannot be modified",
    "引脚吸附 · 点击即接线": "Pin snap · click to wire",
    "端点吸附 · 自动相连": "End snap · auto-connect",
    "并线 · 在这里形成 T 型连接": "Junction · forms a T connection here",
    "第 1 步：单击确定起点（可落在引脚 / 线束端点 / 导线上）":
        "Step 1: click to set the start point (pin / bundle end / wire)",
    "第 2 步：已加 {n} 个折点 · 继续单击加折点，": "Step 2: {n} vertices added · click to add more, ",
    "双击 / 右键 / Enter 结束": "double-click / right-click / Enter to finish",
    "Backspace 撤销上一点   ·   Esc 退出画线":
        "Backspace undo last point   ·   Esc exit drawing",
    "连接到导线": "Connect to Wire",
    "点位 “{key}” 与一根导线重叠但尚未连接，\n是否将该点位连接到这根导线上？":
        "Pin “{key}” overlaps a wire but is not connected.\nConnect this pin to that wire?",
    "引脚 “{key}” 与一根导线重叠但尚未连接，\n是否将该引脚连接到这根导线上？":
        "Component pin “{key}” overlaps a wire but is not connected.\nConnect this pin to that wire?",

    # ---------- 数据层提示 ----------
    "设备类型名称不能为空。": "Device type name cannot be empty.",
    "未找到该端子排型号": "Terminal block model not found",
    "该端子排型号还没有插头与点位，请先在设备库中定义。":
        "This terminal block model has no connector or pins yet; define them in the device "
        "library first.",
    "端子排只能有 1 个端子序号；多层请在引脚名里区分（例如 A/B、上层/下层）。":
        "A terminal block can have only 1 terminal number; distinguish levels in pin names "
        "(e.g. A/B, upper/lower).",
    "单体符号只能有 1 个插头；如需多个请把符号变体改为分离符号或多页分布。":
        "A simple symbol can have only 1 connector; for more, change the symbol variant to "
        "split or multipage.",
    "文件夹内仍有页面，请先删除或移动页面": "Folder still contains pages; delete or move them first",
    "文件夹内仍有子文件夹": "Folder still contains subfolders",
}
