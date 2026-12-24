"""Windows `.ocdb` 工程文件关联与命令行/拖放路径解析。

支持：
1. 双击 `.ocdb` 文件直接用橘子电气打开；
2. 将 `.ocdb` 文件拖动到软件 exe / 桌面图标上直接打开；
3. 打包版启动时自动检查并写入当前用户（HKCU）注册表关联，无需管理员权限。
"""
import ctypes
import os
import sys
from pathlib import Path

FILE_EXT = ".ocdb"
PROG_ID = "OrangeCircuit.Project"
FILE_DESC = "橘子电气工程文件"
_SHCNE_ASSOCCHANGED = 0x08000000
_SHCNF_IDLIST = 0x0000


def extract_project_path_from_argv(argv=None):
    """从启动参数中提取第一个存在的 `.ocdb` 工程文件路径，无则返回 None。"""
    args = list(sys.argv[1:] if argv is None else argv[1:])
    for raw in args:
        text = str(raw or "").strip().strip('"')
        if not text or text.startswith("-"):
            continue
        p = Path(text)
        if p.suffix.lower() == FILE_EXT and p.is_file():
            try:
                return str(p.resolve())
            except OSError:
                return os.path.abspath(str(p))
    return None


def _set_hkcu_default(winreg, subkey, value):
    """写入 HKCU\\subkey 默认值，仅当值发生变化时返回 True。"""
    old = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as k:
            old, _ = winreg.QueryValueEx(k, "")
    except OSError:
        old = None
    if old == value:
        return False
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_WRITE) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, value)
    return True


def register_windows_file_association(exe_path=None, *, force=False):
    """在当前用户 HKCU 注册表关联 `.ocdb` 到 OrangeCircuit.exe。

    默认仅在打包后的 frozen `.exe` 环境下自动执行，避免开发期用 python.exe 覆盖正式版关联。
    """
    if sys.platform != "win32":
        return False
    if exe_path is None:
        if not force and not getattr(sys, "frozen", False):
            return False
        exe_path = sys.executable
    exe = os.path.abspath(str(exe_path))
    if not exe.lower().endswith(".exe") or not os.path.isfile(exe):
        return False

    try:
        import winreg
    except ImportError:
        return False

    exe_name = os.path.basename(exe)
    open_cmd = f'"{exe}" "%1"'
    icon_val = f'"{exe}",0'
    changed = False
    try:
        changed |= _set_hkcu_default(winreg, f"Software\\Classes\\{FILE_EXT}", PROG_ID)
        changed |= _set_hkcu_default(winreg, f"Software\\Classes\\{PROG_ID}", FILE_DESC)
        changed |= _set_hkcu_default(winreg, f"Software\\Classes\\{PROG_ID}\\DefaultIcon", icon_val)
        changed |= _set_hkcu_default(winreg, f"Software\\Classes\\{PROG_ID}\\shell\\open\\command", open_cmd)
        changed |= _set_hkcu_default(
            winreg, f"Software\\Classes\\Applications\\{exe_name}\\shell\\open\\command", open_cmd
        )
        if changed:
            ctypes.windll.shell32.SHChangeNotify(_SHCNE_ASSOCCHANGED, _SHCNF_IDLIST, None, None)
    except OSError:
        return False
    return True
