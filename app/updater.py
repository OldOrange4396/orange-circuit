"""在线更新：版本比较、版本清单拉取、安装包下载校验与安装启动。

服务端约定（静态文件方案，不改 server.py）：
    https://orangecircuit.cloud/updates/version.json
    https://orangecircuit.cloud/updates/<安装包文件名>

清单字段（UTF-8 JSON）：
    version       最新版本号，如 "1.2.0"（必填）
    release_date  发布日期，如 "2026-11-11"
    notes         更新说明，字符串或字符串数组
    url           安装包地址，可写绝对地址或相对 version.json 的文件名
    size          安装包字节数（可选，填写后会校验）
    sha256        安装包 SHA-256（可选，填写后会校验）
    force         是否强制更新（可选，仅用于展示提示）

下载目录：%TEMP%\\OrangeCircuitUpdate；校验通过后才允许启动安装程序。
"""
import errno
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from PySide6.QtCore import QSettings, QThread, Signal

from . import APP_BUILD_DATE, APP_VERSION, APP_WEBSITE

UA = "OrangeCircuit-Desktop/%s" % APP_VERSION
# 默认版本清单地址；可通过设置项 update/feed_url 或环境变量 ORANGECIRCUIT_UPDATE_FEED 覆盖
DEFAULT_FEED_URL = APP_WEBSITE + "/updates/version.json"
FEED_SETTING_KEY = "update/feed_url"
AUTO_CHECK_KEY = "update/auto_check"
DOWNLOAD_DIR_NAME = "OrangeCircuitUpdate"

CHECK_TIMEOUT = 10          # 版本清单请求超时（秒）
DOWNLOAD_TIMEOUT = 30       # 安装包下载的单次读超时（秒）
CHUNK = 128 * 1024
DISK_MARGIN = 20 * 1024 * 1024


class UpdateError(Exception):
    """带人话提示的更新错误。kind: network / timeout / ssl / http / protocol /
    disk / permission / interrupted / verify / cancelled。"""

    def __init__(self, message, kind="network"):
        super().__init__(message)
        self.kind = str(kind or "network")


# ---------------------------------------------------------------- 版本号
def parse_version(text):
    """把 "v1.2.3" / "1.2" / "1.2.3.4" 解析成可比较的整数元组；无数字返回 None。"""
    nums = re.findall(r"\d+", str(text or ""))
    if not nums:
        return None
    out = [int(n) for n in nums[:4]]
    while len(out) < 3:
        out.append(0)
    return tuple(out)


def is_newer(remote, current=None):
    """远端版本是否高于当前版本（仅修订号变化也算新版本）。"""
    cur = parse_version(current if current is not None else APP_VERSION)
    new = parse_version(remote)
    if new is None:
        return False
    if cur is None:
        cur = (0, 0, 0)
    return new > cur


def build_date_text():
    """打包日期：打包后取 exe 的文件时间，源码运行取 APP_BUILD_DATE。"""
    if getattr(sys, "frozen", False):
        try:
            return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(sys.executable)))
        except OSError:
            pass
    return APP_BUILD_DATE or "-"


def human_size(num):
    try:
        num = int(num or 0)
    except (TypeError, ValueError):
        num = 0
    if num <= 0:
        return "-"
    if num < 1024:
        return "%d B" % num
    if num < 1024 * 1024:
        return "%.1f KB" % (num / 1024.0)
    return "%.2f MB" % (num / (1024.0 * 1024.0))


# ---------------------------------------------------------------- 版本清单
def feed_url():
    """当前使用的版本清单地址（设置 / 环境变量可覆盖，便于本地联调）。"""
    env = str(os.environ.get("ORANGECIRCUIT_UPDATE_FEED") or "").strip()
    if env:
        return env
    try:
        saved = str(QSettings().value(FEED_SETTING_KEY, "", type=str) or "").strip()
    except Exception:
        saved = ""
    return saved or DEFAULT_FEED_URL


def _http_error_message(exc, url):
    status = int(getattr(exc, "code", 0) or 0)
    if status == 404:
        return UpdateError(
            "服务器上还没有版本清单（HTTP 404）。\n"
            "请确认 updates/version.json 已上传，或联系作者。", "http")
    if status >= 500:
        return UpdateError(
            "更新服务器暂时不可用（HTTP %d），请稍后重试。" % status, "http")
    return UpdateError("请求版本信息失败（HTTP %d）。" % status, "http")


def _request_url(url):
    """Percent-encode non-ASCII path/query characters for urllib on Windows."""
    parts = urlsplit(str(url or ""))
    path = quote(unquote(parts.path), safe="/:@")
    query = quote(unquote(parts.query), safe="=&?/:@")
    fragment = quote(unquote(parts.fragment), safe="")
    return urlunsplit((parts.scheme, parts.netloc, path, query, fragment))


def _url_reason(exc):
    """把底层网络异常翻译成用户能看懂的原因。"""
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "连接更新服务器超时，请检查网络后重试。", "timeout"
    if isinstance(reason, ssl.SSLError):
        return ("HTTPS 证书校验失败，请检查系统时间或网络代理设置。", "ssl")
    if isinstance(reason, socket.gaierror):
        return ("无法解析更新服务器地址，请检查网络连接或 DNS 设置。", "network")
    text = str(reason or exc)
    return ("无法连接更新服务器，请检查网络后重试。\n（%s）" % text, "network")


def fetch_update_info(url=None, timeout=CHECK_TIMEOUT):
    """同步拉取并解析版本清单。调用方应放到后台线程，避免阻塞界面。"""
    url = _request_url(str(url or feed_url()).strip())
    if not re.match(r"^https?://", url, re.I):
        raise UpdateError("版本清单地址无效：%s" % url, "protocol")
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json",
        "Cache-Control": "no-cache",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise _http_error_message(exc, url)
    except urllib.error.URLError as exc:
        msg, kind = _url_reason(exc)
        raise UpdateError(msg, kind)
    except (socket.timeout, TimeoutError):
        raise UpdateError("连接更新服务器超时，请检查网络后重试。", "timeout")
    except ssl.SSLError:
        raise UpdateError("HTTPS 证书校验失败，请检查系统时间或网络代理设置。", "ssl")
    except OSError as exc:
        msg, kind = _url_reason(exc)
        raise UpdateError(msg, kind)

    if raw.lstrip()[:1] == b"<":
        raise UpdateError(
            "更新服务返回了网页而不是版本清单，可能还没有配置好，请联系作者。",
            "protocol")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise UpdateError("服务器返回的版本信息不是有效的 JSON，请联系作者。", "protocol")
    if not isinstance(data, dict):
        raise UpdateError("服务器返回的版本信息格式不正确，请联系作者。", "protocol")

    version = str(data.get("version") or "").strip()
    if not version or parse_version(version) is None:
        raise UpdateError("版本清单缺少有效的 version 字段，请联系作者。", "protocol")

    notes = data.get("notes", data.get("changelog", ""))
    if isinstance(notes, (list, tuple)):
        notes = "\n".join(str(x) for x in notes)
    notes = str(notes or "").strip()

    url_value = str(data.get("url") or data.get("package_url")
                    or data.get("download_url") or "").strip()
    if url_value:
        # 相对地址按清单所在目录解析，便于静态托管
        url_value = _request_url(urljoin(url, url_value))
        if not re.match(r"^https?://", url_value, re.I):
            raise UpdateError("版本清单里的安装包地址无效，请联系作者。", "protocol")

    try:
        size = int(data.get("size") or data.get("package_size") or 0)
    except (TypeError, ValueError):
        size = 0
    sha = str(data.get("sha256") or data.get("hash") or "").strip().lower()
    if sha and not re.match(r"^[0-9a-f]{64}$", sha):
        sha = ""

    return {
        "version": version,
        "release_date": str(data.get("release_date") or data.get("date") or "").strip(),
        "notes": notes,
        "url": url_value,
        "size": max(0, size),
        "sha256": sha,
        "force": bool(data.get("force", False)),
        "feed_url": url,
    }


# ---------------------------------------------------------------- 下载与校验
def default_download_dir():
    return os.path.join(tempfile.gettempdir(), DOWNLOAD_DIR_NAME)


def _package_name(info, url):
    base = unquote(os.path.basename(urlsplit(url).path or ""))
    base = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", base).strip()
    if not base:
        base = "OrangeCircuit-%s-Setup.exe" % str(info.get("version") or "").strip()
    return base[:150]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _disk_error(exc, path):
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return UpdateError(
            "磁盘空间不足，安装包无法写入。\n"
            "请清理 %s 所在磁盘后重试。" % os.path.dirname(path), "disk")
    if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return UpdateError(
            "没有写入权限，无法保存安装包。\n"
            "请检查目录 %s 的权限或杀毒软件拦截，也可以手动下载安装包。"
            % os.path.dirname(path), "permission")
    return UpdateError("保存安装包失败：%s" % exc, "disk")


def download_installer(info, target_dir=None, progress=None, cancel=None):
    """下载安装包到临时目录并校验。成功后返回文件路径。

    progress(done, total) 会按块回调；cancel 为 threading.Event，可随时取消。
    """
    url = str(info.get("url") or "").strip()
    if not url:
        raise UpdateError("服务端没有提供安装包下载地址，请联系作者。", "protocol")
    target_dir = target_dir or default_download_dir()
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as exc:
        raise _disk_error(exc, os.path.join(target_dir, "x"))

    final_path = os.path.join(target_dir, _package_name(info, url))
    part_path = final_path + ".part"
    declared = int(info.get("size") or 0)

    # 提前检查磁盘空间，避免下载到一半才失败
    try:
        free = shutil.disk_usage(target_dir).free
    except OSError:
        free = 0
    if declared > 0 and free and free < declared + DISK_MARGIN:
        raise UpdateError(
            "磁盘空间不足：安装包需要 %s，临时目录只有 %s 可用。\n"
            "请清理磁盘后重试。" % (human_size(declared), human_size(free)), "disk")

    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        resp = urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT)
    except urllib.error.HTTPError as exc:
        if int(getattr(exc, "code", 0) or 0) == 404:
            raise UpdateError(
                "安装包不存在（HTTP 404），可能还未上传完成。请稍后重试或联系作者。",
                "http")
        raise UpdateError("下载安装包失败（HTTP %d），请稍后重试。"
                          % int(getattr(exc, "code", 0) or 0), "http")
    except urllib.error.URLError as exc:
        msg, kind = _url_reason(exc)
        raise UpdateError(msg, kind)
    except (socket.timeout, TimeoutError):
        raise UpdateError("下载安装包超时，请检查网络后重试。", "timeout")
    except ssl.SSLError:
        raise UpdateError("HTTPS 证书校验失败，请检查系统时间或网络代理设置。", "ssl")
    except OSError as exc:
        msg, kind = _url_reason(exc)
        raise UpdateError(msg, kind)

    total = declared
    try:
        length = int(resp.headers.get("Content-Length") or 0)
        if length > 0:
            total = length
    except (TypeError, ValueError):
        pass

    done = 0
    hasher = hashlib.sha256()
    try:
        with open(part_path, "wb") as f:
            while True:
                if cancel is not None and cancel.is_set():
                    raise UpdateError("已取消下载。", "cancelled")
                block = resp.read(CHUNK)
                if not block:
                    break
                f.write(block)
                hasher.update(block)
                done += len(block)
                if progress:
                    try:
                        progress(done, total)
                    except Exception:
                        pass
    except UpdateError:
        _remove_quietly(part_path)
        raise
    except OSError as exc:
        _remove_quietly(part_path)
        if isinstance(exc, (socket.timeout, TimeoutError)):
            raise UpdateError("下载过程中网络中断，请重试。", "interrupted")
        raise _disk_error(exc, part_path)
    finally:
        try:
            resp.close()
        except Exception:
            pass

    if cancel is not None and cancel.is_set():
        _remove_quietly(part_path)
        raise UpdateError("已取消下载。", "cancelled")

    # 校验：先比大小，再比 SHA-256（清单未填写的项跳过）
    if declared > 0 and done != declared:
        _remove_quietly(part_path)
        raise UpdateError(
            "安装包校验失败：文件大小不一致（应为 %s，实际 %s）。\n"
            "文件可能下载不完整，请重试。" % (human_size(declared), human_size(done)),
            "verify")
    expect_sha = str(info.get("sha256") or "").strip().lower()
    if expect_sha:
        actual = hasher.hexdigest()
        if actual != expect_sha:
            _remove_quietly(part_path)
            raise UpdateError(
                "安装包校验失败：SHA-256 不一致，文件可能已损坏。\n"
                "请重试；多次失败请联系作者重新上传安装包。", "verify")

    try:
        os.replace(part_path, final_path)
    except OSError as exc:
        _remove_quietly(part_path)
        raise _disk_error(exc, final_path)
    return final_path


def _remove_quietly(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------- 安装
def _ps_quote(text):
    return str(text or "").replace("'", "''")


def launch_installer(installer_path, pid=None):
    """写一个等待当前进程退出的 PowerShell 助手，再由它启动安装程序。

    Windows 上安装程序会检测同名程序是否仍在运行；先把安装延迟到本进程退出后，
    可以避免“程序正在运行，无法覆盖文件”的安装失败。
    """
    if os.name != "nt":
        raise UpdateError("当前系统暂不支持自动安装，请手动运行安装包。", "protocol")
    installer_path = os.path.abspath(str(installer_path or ""))
    if not os.path.isfile(installer_path):
        raise UpdateError("安装包不存在，可能已被删除，请重新下载。", "protocol")
    pid = int(pid or os.getpid())

    work_dir = tempfile.mkdtemp(prefix="oc_update_")
    script_path = os.path.join(work_dir, "install_update.ps1")
    target = _ps_quote(installer_path)
    if installer_path.lower().endswith(".msi"):
        start_line = ("Start-Process -FilePath 'msiexec.exe' "
                      "-ArgumentList '/i \"%s\" /qn /norestart'" % target)
    else:
        start_line = ("Start-Process -FilePath '%s' "
                      "-ArgumentList '/SILENT','/CLOSEAPPLICATIONS','/NORESTART'"
                      % target)

    script = (
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        "$targetPid = %d\n"
        "for ($i = 0; $i -lt 600; $i++) {\n"
        "    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) { break }\n"
        "    Start-Sleep -Milliseconds 500\n"
        "}\n"
        "%s\n"
        "Start-Sleep -Seconds 2\n"
        "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force\n"
    ) % (pid, start_line)

    try:
        with open(script_path, "w", encoding="utf-8-sig") as f:
            f.write(script)
    except OSError as exc:
        raise _disk_error(exc, script_path)

    powershell = shutil.which("powershell.exe") or "powershell.exe"
    try:
        subprocess.Popen(
            [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", script_path],
            cwd=work_dir,
            creationflags=0x08000000,   # CREATE_NO_WINDOW
            close_fds=True,
        )
    except OSError as exc:
        _remove_quietly(script_path)
        raise UpdateError("无法启动安装程序：%s" % exc, "protocol")
    return script_path


# ---------------------------------------------------------------- 后台线程
_RUNNING_THREADS = set()


def _start_thread(thread):
    """启动后台线程并保持强引用，避免对话框关闭后线程对象被回收。"""
    _RUNNING_THREADS.add(thread)

    def _cleanup():
        _RUNNING_THREADS.discard(thread)
        thread.deleteLater()

    thread.finished.connect(_cleanup)
    thread.start()
    return thread


class UpdateCheckThread(QThread):
    """后台拉取版本清单。"""

    found = Signal(object)
    failed = Signal(str, str)

    def __init__(self, url=None, parent=None):
        super().__init__(parent)
        self.url = url

    def run(self):
        try:
            info = fetch_update_info(self.url)
        except UpdateError as exc:
            self.failed.emit(str(exc), exc.kind)
            return
        except Exception as exc:                       # noqa: BLE001 - 兜底给用户提示
            self.failed.emit("检查更新失败：%s" % exc, "unknown")
            return
        self.found.emit(info)


class DownloadThread(QThread):
    """后台下载安装包，带进度与取消。"""

    progress = Signal(int, int)
    failed = Signal(str, str)
    done = Signal(str)

    def __init__(self, info, target_dir=None, parent=None):
        super().__init__(parent)
        self.info = dict(info or {})
        self.target_dir = target_dir
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            path = download_installer(
                self.info, self.target_dir,
                progress=lambda done, total: self.progress.emit(int(done), int(total)),
                cancel=self._cancel)
        except UpdateError as exc:
            self.failed.emit(str(exc), exc.kind)
            return
        except Exception as exc:                       # noqa: BLE001
            self.failed.emit("下载失败：%s" % exc, "unknown")
            return
        self.done.emit(path)


def start_check(url=None):
    return _start_thread(UpdateCheckThread(url))


def start_download(info, target_dir=None):
    return _start_thread(DownloadThread(info, target_dir))
