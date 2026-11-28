"""Explain write and Windows sharing errors consistently across exports."""

import errno
import os
from pathlib import Path

from . import i18n


class ExportTargetError(OSError):
    pass


def _target_message(error, path):
    name = os.fspath(path) if path is not None else ""
    if getattr(error, "winerror", None) in (32, 33) or error.errno == errno.EBUSY:
        return i18n.trf("同名文件正被其他程序占用，无法覆盖。请关闭该文件后重试，或换个文件名。\n{path}",
                       path=name)
    if isinstance(error, PermissionError) or error.errno in (errno.EACCES, errno.EPERM):
        return i18n.trf("没有权限写入目标文件。请检查文件是否只读，或选择其他保存位置。\n{path}",
                       path=name)
    return None


def check_export_target(path, *, replace=False):
    """Probe an existing Windows file without creating or truncating it."""
    path = Path(path)
    if os.name != "nt" or not path.is_file():
        return

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                          wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    access = 0x40000000 | (0x00010000 if replace else 0)  # GENERIC_WRITE, DELETE
    handle = open_file(str(path), access, 7, None, 3, 0, None)  # share all, OPEN_EXISTING
    if handle != ctypes.c_void_p(-1).value:
        close_handle(handle)
        return
    code = ctypes.get_last_error()
    if code in (2, 3):
        return  # The previous file disappeared before the probe.
    error = ctypes.WinError(code)
    message = _target_message(error, path)
    if message:
        raise ExportTargetError(message) from error
    raise error


def export_error_message(error, path=None):
    if isinstance(error, ExportTargetError):
        return str(error)
    if isinstance(error, OSError):
        message = _target_message(error, error.filename or path)
        if message:
            return message
    return i18n.trf("导出失败：{err}", err=error)
