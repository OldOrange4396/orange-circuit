"""帮助菜单里的版本信息 / 检查更新 / 在线下载安装界面。"""
import os

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QTextBrowser, QVBoxLayout,
                               QWidget)

from . import APP_VERSION, APP_WEBSITE, i18n
from .logo import logo_pixmap
from .updater import (AUTO_CHECK_KEY, UpdateError, build_date_text,
                      human_size, is_newer, launch_installer, start_check,
                      start_download)


def _auto_check_enabled():
    return bool(QSettings().value(AUTO_CHECK_KEY, True, type=bool))


class UpdateAvailableDialog(QDialog):
    """发现新版本：展示版本号与更新说明，由用户选择立即更新 / 稍后。"""

    def __init__(self, info, parent=None):
        super().__init__(parent)
        self.info = dict(info or {})
        remote = str(self.info.get("version") or "")
        self.setWindowTitle(i18n.trf("发现新版本 {v}", v=remote))
        self.setMinimumWidth(480)
        self.resize(520, 420)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)

        title = QLabel(i18n.trf("新版本 {v} 可用", v=remote))
        f = QFont(self.font())
        f.setPointSize(max(11, f.pointSize() + 3))
        f.setBold(True)
        title.setFont(f)
        v.addWidget(title)

        detail = [i18n.trf("当前版本：{v}", v=APP_VERSION)]
        if self.info.get("release_date"):
            detail.append(i18n.trf("发布日期：{d}", d=self.info["release_date"]))
        if self.info.get("size"):
            detail.append(i18n.trf("安装包大小：{s}", s=human_size(self.info["size"])))
        sub = QLabel("　|　".join(detail))
        sub.setWordWrap(True)
        v.addWidget(sub)

        v.addWidget(QLabel(i18n.tr("更新说明")))
        self.notes = QTextBrowser()
        self.notes.setPlainText(str(self.info.get("notes") or i18n.tr("（无更新说明）")))
        self.notes.setMinimumHeight(180)
        v.addWidget(self.notes, 1)

        hint = ""
        if not self.info.get("url"):
            hint = i18n.tr("服务端暂未提供安装包地址，请稍后重试或联系作者。")
        elif self.info.get("force"):
            hint = i18n.tr("此版本为重要更新，建议尽快安装。")
        if hint:
            lab = QLabel(hint)
            lab.setWordWrap(True)
            v.addWidget(lab)

        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_later = QPushButton(i18n.tr("稍后"))
        self.btn_later.clicked.connect(self.reject)
        self.btn_now = QPushButton(i18n.tr("立即更新"))
        self.btn_now.setDefault(True)
        self.btn_now.setEnabled(bool(self.info.get("url")))
        self.btn_now.clicked.connect(self.accept)
        row.addWidget(self.btn_later)
        row.addWidget(self.btn_now)
        v.addLayout(row)


class DownloadDialog(QDialog):
    """下载安装包：进度、校验、失败重试、下载完成后启动安装并退出。"""

    def __init__(self, info, parent=None):
        super().__init__(parent)
        self.info = dict(info or {})
        self.installer_path = ""
        self._thread = None
        self.setWindowTitle(i18n.tr("在线更新"))
        self.setMinimumWidth(460)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)

        self.lab_title = QLabel(i18n.trf("正在下载 OrangeCircuit {v}…",
                                        v=self.info.get("version") or ""))
        f = QFont(self.font())
        f.setBold(True)
        self.lab_title.setFont(f)
        self.lab_title.setWordWrap(True)
        v.addWidget(self.lab_title)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        v.addWidget(self.bar)

        self.lab_status = QLabel(i18n.tr("准备下载…"))
        self.lab_status.setWordWrap(True)
        v.addWidget(self.lab_status)

        self.lab_error = QLabel("")
        self.lab_error.setWordWrap(True)
        self.lab_error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lab_error.setStyleSheet("color:#c62828;")
        self.lab_error.hide()
        v.addWidget(self.lab_error)

        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_retry = QPushButton(i18n.tr("重试"))
        self.btn_retry.clicked.connect(self._start)
        self.btn_retry.hide()
        self.btn_install = QPushButton(i18n.tr("立即安装并退出"))
        self.btn_install.setDefault(True)
        self.btn_install.clicked.connect(self._install)
        self.btn_install.hide()
        self.btn_cancel = QPushButton(i18n.tr("取消下载"))
        self.btn_cancel.clicked.connect(self._cancel)
        self.btn_close = QPushButton(i18n.tr("关闭"))
        self.btn_close.clicked.connect(self.reject)
        self.btn_close.hide()
        for b in (self.btn_retry, self.btn_install, self.btn_cancel, self.btn_close):
            row.addWidget(b)
        v.addLayout(row)

        self._start()

    # ---------- 下载 ----------
    def _start(self):
        if self._thread is not None and self._thread.isRunning():
            return
        self.installer_path = ""
        self.lab_title.setText(i18n.trf("正在下载 OrangeCircuit {v}…",
                                       v=self.info.get("version") or ""))
        self.lab_status.setText(i18n.tr("正在连接下载服务器…"))
        self.lab_error.hide()
        self.lab_error.clear()
        self.bar.setRange(0, 0 if not self.info.get("size") else 100)
        self.bar.setValue(0)
        self.btn_retry.hide()
        self.btn_close.hide()
        self.btn_install.hide()
        self.btn_cancel.show()
        self.btn_cancel.setEnabled(True)

        thread = start_download(self.info)
        self._thread = thread
        thread.progress.connect(self._on_progress)
        thread.failed.connect(self._on_failed)
        thread.done.connect(self._on_done)

    def _on_progress(self, done, total):
        if total and total > 0:
            if self.bar.maximum() != 100:
                self.bar.setRange(0, 100)
            pct = max(0, min(100, int(done * 100 / total)))
            self.bar.setValue(pct)
            self.lab_status.setText(i18n.trf(
                "已下载 {done} / {total}（{pct}%）",
                done=human_size(done), total=human_size(total), pct=pct))
        else:
            if self.bar.maximum() != 0:
                self.bar.setRange(0, 0)
            self.lab_status.setText(i18n.trf("已下载 {done}", done=human_size(done)))

    def _on_failed(self, message, kind):
        self._thread = None
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.lab_title.setText(i18n.tr("下载失败"))
        self.lab_status.setText(i18n.tr("安装包尚未下载完成，程序未做任何修改。"))
        self.lab_error.setText(str(message))
        self.lab_error.show()
        self.btn_cancel.hide()
        self.btn_retry.show()
        self.btn_retry.setDefault(True)
        self.btn_close.show()

    def _on_done(self, path):
        self._thread = None
        self.installer_path = str(path)
        self.bar.setRange(0, 100)
        self.bar.setValue(100)
        self.lab_title.setText(i18n.tr("下载完成，校验通过"))
        self.lab_status.setText(i18n.trf(
            "安装包已保存到临时目录：{p}", p=os.path.dirname(path)))
        self.btn_cancel.hide()
        self.btn_retry.hide()
        self.btn_install.show()
        self.btn_install.setDefault(True)
        self.btn_close.show()
        r = QMessageBox.question(
            self, i18n.tr("安装更新"),
            i18n.tr("安装包已下载并校验通过，现在安装并退出程序吗？\n"
                    "安装程序会在本程序退出后自动启动。"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if r == QMessageBox.StandardButton.Yes:
            self._install()

    def _install(self):
        if not self.installer_path:
            return
        try:
            launch_installer(self.installer_path)
        except UpdateError as exc:
            self.lab_error.setText(str(exc))
            self.lab_error.show()
            QMessageBox.warning(self, i18n.tr("无法安装更新"), str(exc))
            return
        # quit() 不触发主窗口的未保存确认；更新场景下直接退出，让安装程序接管
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()

    def _cancel(self):
        if self._thread is not None:
            self._thread.cancel()
        self.btn_cancel.setEnabled(False)
        self.lab_status.setText(i18n.tr("正在取消下载…"))

    def closeEvent(self, event):
        if self._thread is not None:
            self._thread.cancel()
        super().closeEvent(event)


class VersionInfoDialog(QDialog):
    """帮助 → 版本信息：当前版本、打包日期、检查更新与自动检查开关。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self.setWindowTitle(i18n.tr("版本信息"))
        self.setMinimumWidth(420)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)

        head = QHBoxLayout()
        icon = QLabel()
        pm = logo_pixmap(48)
        if not pm.isNull():
            icon.setPixmap(pm)
        head.addWidget(icon)
        title = QLabel("OrangeCircuit " + i18n.tr("橘子电气"))
        f = QFont(self.font())
        f.setPointSize(max(11, f.pointSize() + 3))
        f.setBold(True)
        title.setFont(f)
        head.addWidget(title, 1)
        v.addLayout(head)

        self.lab_version = QLabel(i18n.trf("当前版本：{v}", v=APP_VERSION))
        self.lab_build = QLabel(i18n.trf("编译/打包日期：{d}", d=build_date_text()))
        v.addWidget(self.lab_version)
        v.addWidget(self.lab_build)

        self.chk_auto = QCheckBox(i18n.tr("启动时自动检查更新"))
        self.chk_auto.setToolTip(i18n.tr("安静检查，只有发现新版本时才提示"))
        self.chk_auto.setChecked(_auto_check_enabled())
        self.chk_auto.toggled.connect(self._save_auto_check)
        v.addWidget(self.chk_auto)

        self.lab_status = QLabel("")
        self.lab_status.setWordWrap(True)
        self.lab_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.lab_status)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_website = QPushButton(i18n.tr("打开官网"))
        self.btn_website.setToolTip(APP_WEBSITE)
        self.btn_website.clicked.connect(self._open_website)
        row.addWidget(self.btn_website)
        row.addStretch(1)
        self.btn_check = QPushButton(i18n.tr("检查更新"))
        self.btn_check.setDefault(True)
        self.btn_check.clicked.connect(self._start_check)
        self.btn_close = QPushButton(i18n.tr("关闭"))
        self.btn_close.clicked.connect(self.accept)
        row.addWidget(self.btn_check)
        row.addWidget(self.btn_close)
        v.addLayout(row)

    def _save_auto_check(self, checked):
        QSettings().setValue(AUTO_CHECK_KEY, bool(checked))

    def _open_website(self):
        opened = False
        try:
            opened = bool(QDesktopServices.openUrl(QUrl(APP_WEBSITE)))
        except Exception:                       # noqa: BLE001 - 不让浏览器异常冒到界面
            opened = False
        if not opened:
            QMessageBox.warning(
                self, i18n.tr("无法打开官网"),
                i18n.trf("无法自动打开浏览器，请手动访问：\n{url}", url=APP_WEBSITE))

    def _start_check(self):
        if self._thread is not None and self._thread.isRunning():
            return
        self.btn_check.setEnabled(False)
        self.lab_status.setStyleSheet("")
        self.lab_status.setText(i18n.tr("正在连接更新服务器…"))
        thread = start_check()
        self._thread = thread
        thread.found.connect(self._on_found)
        thread.failed.connect(self._on_failed)

    def _on_found(self, info):
        self._thread = None
        self.btn_check.setEnabled(True)
        self.btn_check.setDefault(True)
        remote = str(info.get("version") or "")
        if not is_newer(remote, APP_VERSION):
            self.lab_status.setStyleSheet("color:#2e7d32;")
            self.lab_status.setText(i18n.trf("已是最新版本（{v}）。", v=APP_VERSION))
            QMessageBox.information(
                self, i18n.tr("检查更新"),
                i18n.trf("当前已是最新版本（{v}）。", v=APP_VERSION))
            return
        self.lab_status.setStyleSheet("color:#1565c0;")
        self.lab_status.setText(i18n.trf("发现新版本 {v}。", v=remote))
        dlg = UpdateAvailableDialog(info, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            DownloadDialog(info, self).exec()

    def _on_failed(self, message, kind):
        self._thread = None
        self.btn_check.setEnabled(True)
        self.btn_check.setDefault(True)
        self.lab_status.setStyleSheet("color:#c62828;")
        self.lab_status.setText(str(message))
        QMessageBox.warning(self, i18n.tr("检查更新失败"), str(message))


def auto_check_updates(parent=None):
    """启动时的安静检查：只有发现新版本才弹窗，失败不打扰用户。"""
    if not _auto_check_enabled():
        return None
    thread = start_check()

    def _found(info):
        if not is_newer(str(info.get("version") or ""), APP_VERSION):
            return
        dlg = UpdateAvailableDialog(info, parent)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            DownloadDialog(info, parent).exec()

    thread.found.connect(_found)
    # 网络不通 / 服务端异常时保持安静，不弹任何提示
    return thread
