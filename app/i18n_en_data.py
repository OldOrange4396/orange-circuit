"""中文 → 英文 词典（主窗口动态消息模板：数量、名称拼接等）。"""
EN_MAP = {
    # ---------- 设备库页签 ----------
    "{label}（{n}）": "{label} ({n})",
    # ---------- 图纸导航 / 查找 / 页面 ----------
    "页面 #{id}": "Page #{id}",
    "图纸{n:02d}": "Drawing {n:02d}",
    "确定删除页面 “{name}”？": "Delete page “{name}”?",
    "查找：{title}": "Find: {title}",
    "查找 “{title}”：命中 {pages} 个页面、{wires} 段相连导线"
    "（导航与导线绿色显示）":
        "Find “{title}”: {pages} pages and {wires} connected wire segments matched "
        "(navigation and wires shown in green)",
    # ---------- 线号 / 线束 ----------
    "该线束已有线号：{des}（不可修改线号，可单独修改线径）":
        "This bundle already has designation {des} "
        "(designation cannot be changed; diameter can be changed)",
    "预览：{des}": "Preview: {des}",
    "未找到线号 {des}": "Designation {des} not found",
    "线束导航：定位线号 {des}（命中 {n} 个页面）":
        "Wire navigation: located designation {des} ({n} pages matched)",
    "线号 {des} 已被占用（页面：{pages}），请更换线号。":
        "Wire designation {des} is already used (pages: {pages}); please choose another.",
    "已标注线束（{n} 根导线）": "Wire bundle annotated ({n} wires)",
    "自动线号标注完成：已标注 {annotated} 个线束，"
    "重排 {renamed} 个已有线号（前缀 {prefix}）":
        "Auto designation complete: {annotated} bundles annotated, "
        "{renamed} existing designations renumbered (prefix {prefix})",
    # ---------- 端子放置 ----------
    "下一个：{hint}": "Next: {hint}",
    "{title}：已选 “{name}”，剩余 {remaining} 个点位；点击图纸放置，Esc 退出":
        "{title}: selected “{name}”, {remaining} points remaining; "
        "click the drawing to place, Esc to exit",
    "已选点位 “{label}”：点击图纸放置；Esc 取消":
        "Point “{label}” selected: click the drawing to place; Esc to cancel",
    "放置 {what}：在画布点击放置；右键 / Esc 取消":
        "Place {what}: click the canvas to place; right-click / Esc to cancel",
    "已放置引脚 {pin}": "Pin {pin} placed",
    "已放置插头 “{plug}”": "Connector “{plug}” placed",
    "已放置 “{name}”（{mounting}）": "“{name}” placed ({mounting})",
    "{noun} “{model}” 引脚 {pin}": "{noun} “{model}” pin {pin}",
    "{noun} “{model}”": "{noun} “{model}”",
    # ---------- 元件列表点位提示 ----------
    "端子 {label}{num}{name}\n拖到图纸放置该端子引脚":
        "Terminal {label}{num}{name}\nDrag onto the drawing to place this terminal pin",
    "（{name}）": " ({name})",
    "插头 {plug}（{n} 个点位）{models}\n拖到图纸中仅放置该插头的符号与点位":
        "Connector {plug} ({n} points){models}\n"
        "Drag onto the drawing to place only this connector's symbol and points",
    "插头 {plug} · 引脚 {pin} {name}\n拖到图纸中单独放置该点位":
        "Connector {plug} · pin {pin} {name}\nDrag onto the drawing to place this point alone",
    "插头 {plug}（{n} 个点位）\n点击三角展开/收起点位；图形化编辑器里可统一修改本插头引脚图形":
        "Connector {plug} ({n} points)\nClick the arrow to expand/collapse points; "
        "use the graphical editor to restyle all pin graphics of this connector",
    # ---------- 撤销 / 重做 / 正式版 ----------
    "已撤销：{label}": "Undone: {label}",
    "已重做：{label}": "Redone: {label}",
    "正式版 #{id}": "Release #{id}",
    "确定把 “{page}” 发布为正式版图纸吗？\n\n发布后将生成只读快照，正式版图纸无法修改。":
        "Publish “{page}” as a released drawing?\n\n"
        "A read-only snapshot will be created; released drawings cannot be modified.",
    # ---------- 跨接块 ----------
    "（自定义连通：{named}）": " (custom links: {named})",
    "（不同图纸同名跨接块的 P1..P{points} 自动连通）":
        " (cross blocks with the same name are auto-linked P1..P{points} across drawings)",
    "跨接块 “{name}” 已保存 {tip}": "Cross block “{name}” saved {tip}",
    # ---------- 柜子 / 零部件 ----------
    "已新建柜子 “{name}”，图纸文件夹与“零部件说明”已自动创建":
        "Cabinet “{name}” created; its drawing folder and part notes were created automatically",
    "已新建无柜子项目 “{name}”（零部件平铺，不区分柜内/柜外）":
        "No-cabinet project “{name}” created (parts are flat, no inside/outside distinction)",
    "确定删除柜子 “{name}”？\n\n其柜内/柜外零部件、柜本体引用、分界线、"
    "图纸文件夹（含全部页面内容）以及正式版记录都会被删除，且无法恢复。":
        "Delete cabinet “{name}”?\n\nIts inside/outside parts, cabinet body references, "
        "dividers, drawing folder (with all page content) and release records will be "
        "deleted and cannot be recovered.",
    "删除柜子失败：{err}\n\n请先关闭查阅中的正式版图纸后重试。":
        "Failed to delete cabinet: {err}\n\n"
        "Close any released drawing in review mode and try again.",
    "已新建零部件 “{name}”": "Part “{name}” created",
    "已新建 {n} 个零部件：{first} ~ {last}": "{n} parts created: {first} ~ {last}",
    "已新建端子排（端子 1..{count}，点位逐个拖入图纸）":
        "Terminal strip created (terminals 1..{count}; drag each point onto the drawing)",
    "端子序号 {nums} 已放置到图纸中，请先删除这些点位后再减少数量。":
        "Terminal numbers {nums} are already placed on the drawing; "
        "delete those points before reducing the count.",
    "端子数量已改为 {n}": "Terminal count changed to {n}",
    "确定删除零部件 “{name}”？图纸上引用它的实例会一并删除。":
        "Delete part “{name}”? Instances referencing it on drawings will be deleted too.",
    "零部件 “{name}” 尚未放置到任何图纸。":
        "Part “{name}” has not been placed on any drawing yet.",
    "新建{mount}零部件…": "New {mount} part…",
    "新建{mount}端子排…": "New {mount} terminal strip…",
    "新建{mount}文件夹…": "New {mount} folder…",
    "（{mount}）": " ({mount})",
    "柜内": "Inside",
    "柜外": "Outside",
    # ---------- 图片素材 ----------
    "图片{id}": "Image {id}",
    "{name}（拖动到图纸放置）": "{name} (drag onto the drawing to place)",
    "无法读取图片：{file}": "Cannot read image: {file}",
    "已导入 {n} 张图片到素材库": "{n} images imported into the asset library",
    "确定删除素材 “{name}” 吗？\n\n图纸中已放置的该图片也会一并删除。":
        "Delete asset “{name}”?\n\nThe image already placed on drawings will be deleted too.",
    # ---------- 设备库 / 设置 ----------
    "{cab} · 插头 {plug}": "{cab} · connector {plug}",
    "已添加零部件到{scope}设备库": "Part added to the {scope} device library",
    "{title}：点击选择颜色": "{title}: click to pick a color",
    "选择{title}": "Choose {title}",
    "选择本页显示的引脚 —— {name}": "Choose pins to show on this page — {name}",
    "{key}：拖动调整位置；双击恢复默认": "{key}: drag to move; double-click to reset",
    "{key}（留空按序号对应；可选已有跨接点）":
        "{key} (blank = match by index; an existing cross point can be picked)",
    "{n} 点 · 间距{spacing:.0f}": "{n} points · spacing {spacing:.0f}",
    "编辑文字位置…（已自定义 {n} 个）": "Edit text positions… ({n} customized)",
    # ---------- 文件 / 状态栏 / 导出 ----------
    "找不到工程文件：\n{path}": "Project file not found:\n{path}",
    "找不到文件：\n{path}": "File not found:\n{path}",
    "已保存到 {path}": "Saved to {path}",
    "导线颜色（{color}）": "Wire color ({color})",
    "已复制 {n} 根导线": "{n} wires copied",
    "已粘贴 {n} 根导线": "{n} wires pasted",
    "导出失败：{err}": "Export failed: {err}",
    "写入失败：{err}": "Write failed: {err}",
    "已导出 PDF：{path}": "PDF exported: {path}",
    "已导出 DXF（{n} 张图纸并排）：{path}":
        "DXF exported ({n} drawings side by side): {path}",
    # ---------- 列表分隔符 ----------
    "，": ",",
    "、": ", ",
}
