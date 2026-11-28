"""Local DWG conversion using the LibreDWG executable shipped with the app."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import i18n


def _converter_path():
    local = Path(__file__).resolve().parent / "assets" / "libredwg" / "dwg2dxf.exe"
    if getattr(sys, "frozen", False):
        installed = Path(sys.executable).resolve().parent / "app" / "assets" / "libredwg" / local.name
        if installed.is_file():
            return installed
    return local


def render_dwg(path, render_dxf):
    converter = _converter_path()
    if not converter.is_file():
        raise RuntimeError(i18n.tr("当前安装缺少内置 DWG 读取组件。"))
    with TemporaryDirectory(prefix="oc_dwg_") as folder:
        scratch = Path(folder)
        shutil.copyfile(path, scratch / "input.dwg")
        try:
            result = subprocess.run(
                [str(converter), "-o", "preview.dxf", "input.dwg"],
                cwd=scratch, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(i18n.tr("读取 DWG 超时。")) from exc
        output = scratch / "preview.dxf"
        if not output.is_file() or output.stat().st_size == 0:
            details = result.stderr.decode("utf-8", errors="replace").strip()
            message = i18n.tr("内置读取组件无法转换此 DWG 文件。")
            if details:
                message += "\n" + details[-500:]
            raise RuntimeError(message)
        return render_dxf(str(output))
