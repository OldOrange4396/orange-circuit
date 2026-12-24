"""本地图库包和发行版共用的目录规则，无界面依赖。"""

IMPORT_FOLDER = "软件导入"


def is_package_path(relative):
    return IMPORT_FOLDER not in str(relative).replace("\\", "/").split("/")
