"""帮助菜单的简易说明与内嵌 Markdown 手册。"""

from html import escape
import re

from PySide6.QtCore import QFile, QIODevice, Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QSplitter, QTextBrowser,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from . import i18n, usage_manual_rc
from .layout_state import remember_splitter

# 修改 docs/使用说明.md 后，从仓库根目录更新程序内嵌的副本：
# pyside6-rcc --compress-algo zlib --compress 9 --threshold 0 docs/usage_manual.qrc -o app/usage_manual_rc.py
# 同步更新官网手册：python docs/build_web_manual.py


USAGE_GUIDE = (
    ("先确认项目结构",
     "需要开孔图和柜内布局时建立柜子；只做原理图与线束图时可建立无柜子项目。两种结构互斥，请在项目开始时确定。"),
    ("按项目定义引脚",
     "控制器、显示屏等设备的引脚定义可能随项目变化。建议在项目开始时，将所需零部件从通用设备库复制到项目设备库，再按项目要求填写引脚定义。"),
    ("需要时迁移本机配置",
     "重装软件或换电脑前，在「设置 → 导入导出」导出 .ozip 配置包，可带上程序设置、设备库和孔模板。工程图纸仍以 .ocdb 单独保存。"),
    ("新建零部件时先编辑符号",
     "新建零部件后，先在「符号与点位」的图形化点位编辑器中检查或编辑图形和引脚位置。绘制原理图时暂时用不到插头图示和柜内布局图，可以后续再补充。"),
    ("绘制或导入符号图形",
     "简单图形可以直接在图形化点位编辑器中绘制；复杂图形可以在 CAD 中绘制，再以 DXF 导入。"),
    ("在项目设备库中建立电控柜",
     "建议在项目设备库中新建电控柜，便于按当前项目管理柜体和插头。"),
    ("生成元件交叉引用",
     "将支持交叉引用的元件拖入原理图后，右键点击元件，选择「添加交叉引用」。勾选要引用的插头或点位，软件会自动生成说明。"),
    ("在线束图中查看路径和线长",
     "线束图中的插头引脚与原理图自动对应。填写线束图中的实际分段长度后，软件会按走线路径自动汇总线长。点击线束图右侧列表中的线号，可以高亮该线号在图纸上的完整路径。"),
    ("给分支标注子线号",
     "原理图中有分支时，可以在对应线段标注子线号。按主线号搜索时也会找到它的子线，子线的线径和颜色可以单独设置。"),
    ("出图前逐项核对",
     "导出前可通过「图纸 → 电气规则检查…」自动检查未标注线号、悬空端点、跨页跨接与电气逻辑（双击结果可直接跳转定位），再配合「查找未标注线束」并抽查导出的 PDF。"),
    ("在布局图和开孔图中使用柜内零部件",
     "在开孔图中，将柜内零部件拖到对应孔位即可关联。柜内布局可使用三维模型，缺少模型时可手绘简易外形。两张图共用同一批柜内零部件。每个零部件只能关联一个孔位，已放入柜内布局的零部件不能再关联孔位。"),
    ("了解线束图的插头来源",
     "有柜项目的线束图读取柜子插头和柜外零部件的插头。无柜子项目读取全部零部件的插头。未导入插头图示时，线束图只显示引脚表格。"),
    ("需要更新时查看版本信息",
     "在「帮助 → 版本信息」中查看当前版本和打包日期，可手动检查更新。启动时的自动检查只发现新版本时才提示。"),
)


def _help_dialog(parent, title, width, height):
    dialog = QDialog(parent)
    dialog.setWindowTitle(i18n.tr(title))
    dialog.resize(width, height)
    layout = QVBoxLayout(dialog)

    guide = QTextBrowser(dialog)
    guide.setOpenLinks(False)
    guide.document().setDocumentMargin(14)
    layout.addWidget(guide, 1)

    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
    buttons.button(QDialogButtonBox.StandardButton.Close).setText(i18n.tr("关闭"))
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog, guide


def show_usage_help(parent):
    dialog, guide = _help_dialog(parent, "简易使用说明", 740, 620)
    sections = [
        f'<p style="margin-top:0; margin-bottom:12px"><b>{index}. {escape(title)}</b>'
        f'<br>{escape(description)}</p>'
        for index, (title, description) in enumerate(USAGE_GUIDE, start=1)
    ]
    guide.setHtml("".join(sections))
    dialog.exec()


def show_usage_manual(parent):
    dialog, guide = _help_dialog(parent, "使用说明", 1080, 690)
    resource = QFile(":/help/usage.md")
    if resource.open(QIODevice.OpenModeFlag.ReadOnly):
        markdown = bytes(resource.readAll()).decode("utf-8-sig")
        resource.close()
        # 独立 Markdown 保留文本目录，内嵌阅读器使用左侧导航。
        guide.setMarkdown(re.sub(r"^## 目录[ \t]*\r?\n.*?(?=^## )", "", markdown,
                                 count=1, flags=re.MULTILINE | re.DOTALL))
        document = guide.document()
        chapters = QTreeWidget()
        chapters.setHeaderLabel(i18n.tr("目录"))
        chapters.setMinimumWidth(170)
        chapters.setUniformRowHeights(True)
        chapter = None
        block = document.begin()
        while block.isValid():
            level = block.blockFormat().headingLevel()
            if level == 2 or (level == 3 and chapter is not None):
                item = QTreeWidgetItem(chapters if level == 2 else chapter, [block.text()])
                item.setData(0, Qt.ItemDataRole.UserRole, block.position())
                if level == 2:
                    chapter = item
            block = block.next()

        def jump(item, _column):
            target = document.findBlock(item.data(0, Qt.ItemDataRole.UserRole))
            y = document.documentLayout().blockBoundingRect(target).top()
            guide.verticalScrollBar().setValue(round(y))

        chapters.itemClicked.connect(jump)
        chapters.itemActivated.connect(jump)

        layout = dialog.layout()
        layout.removeWidget(guide)
        split = QSplitter(Qt.Orientation.Horizontal, dialog)
        split.setChildrenCollapsible(False)
        split.addWidget(chapters)
        split.addWidget(guide)
        split.setStretchFactor(1, 1)
        split.setSizes([230, 820])
        remember_splitter(split, "ui/usage_manual_split")
        layout.insertWidget(0, split, 1)
    else:
        guide.setPlainText(i18n.tr("无法读取内嵌的使用说明。"))
    dialog.exec()
