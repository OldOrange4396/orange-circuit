"""帮助菜单中的电气文字符号速查表。"""

from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox,
                               QHeaderView, QTableWidget, QTableWidgetItem, QVBoxLayout)


BASIC_SYMBOLS = (
    ("继电器、接触器", "", (("继电器", "KA"), ("接触器", "KM"))),
    ("测量设备", "P", (("电流表", "PA"), ("电压表", "PV"))),
    ("电力电路的开关器件", "Q", (("断路器", "QF"), ("电动机保护开关", "QM"), ("隔离开关", "QS"))),
    ("电阻器", "R", (("电位器", "RP"), ("热敏电阻器", "RT"), ("压敏电阻器", "RV"))),
    ("控制、记忆、信号电路的开关器件选择器", "S",
     (("控制开关、选择开关", "SA"), ("按钮开关", "SB"), ("压力传感器", "SP"),
      ("位置传感器", "SQ"), ("转速传感器", "SR"), ("温度传感器", "ST"))),
    ("变压器", "T", (("电流互感器", "TA"), ("电力变压器", "TM"), ("电压互感器", "TV"))),
    ("调制器、变换器", "U", (("编码器、整流器", ""),)),
    ("电子管、晶体管", "V", (("电子管", "VE"), ("控制电路用电源的整流器", "VC"))),
    ("传输通导、天线", "W", (("电缆", ""), ("波导", ""))),
    ("端子插头插座", "X", (("测试插孔", "XJ"), ("插头", "XP"), ("插座", "XS"), ("端子板", "XT"))),
    ("电气操作的机械器件", "Y",
     (("电磁铁", "YA"), ("电磁制动器", "YB"), ("电磁离合器", "YC"),
      ("电动阀", "YM"), ("电磁阀", "YV"))),
)

AUXILIARY_SYMBOLS = (
    ("AC", "交流"), ("AUT", "自动"), ("ACC", "加速"), ("AUX", "辅助"),
    ("ASY", "异步"), ("BRK", "制动"), ("BW", "向后"), ("CW", "顺时针"),
    ("CWW", "逆时针"), ("D", "延时"),
    ("DC", "直流"), ("E", "接地"), ("F", "快速"), ("FB", "反馈"),
    ("FW", "正，向前"), ("IN", "输入"), ("INC", "增"), ("L", "左"),
    ("MAN", "手动"), ("N", "中性线"),
    ("OFF", "断开"), ("ON", "接通"), ("OUT", "输出"), ("PE", "保护接地"),
    ("SET", "复位"), ("RUN", "运转"), ("ST", "启动"), ("SET", "置位"),
    ("STE", "步进"),
)


def show_symbol_help(parent, *, auxiliary=False):
    if auxiliary:
        title = "辅助文字符号"
        headers = ("符号", "名称")
        rows = AUXILIARY_SYMBOLS
    else:
        title = "基本文字符号"
        headers = ("设备、装置和元器件种类", "名称", "单字母符号", "双字母符号")
        rows = [(category, name, letter, code)
                for category, letter, entries in BASIC_SYMBOLS for name, code in entries]

    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(520 if auxiliary else 880, 600)
    layout = QVBoxLayout(dialog)
    table = QTableWidget(len(rows), len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            table.setItem(row, column, QTableWidgetItem(value))
    if not auxiliary:
        first_row = 0
        for _, letter, entries in BASIC_SYMBOLS:
            count = len(entries)
            if count > 1:
                table.setSpan(first_row, 0, count, 1)
                if letter:
                    table.setSpan(first_row, 2, count, 1)
            first_row += count
    layout.addWidget(table)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()
