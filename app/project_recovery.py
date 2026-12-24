"""Local rolling project snapshots. The active drawing database is never replaced."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QLockFile, QObject, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox


def backup_root():
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)) / "Backups"


def snapshot(source, folder, page=None, keep=10):
    source = Path(source).resolve()
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = folder / f"{stamp}-{uuid.uuid4().hex[:8]}.ocdb"
    temp = target.with_suffix(".partial")
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(temp)) as dst:
            src.backup(dst, pages=256)
            if page:
                with dst:
                    dst.execute("UPDATE pages SET elements=?, wires=? WHERE id=?", page)
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("备份校验失败")
        temp.replace(target)
        if keep:
            for old in sorted(folder.glob("????????-??????-??????-????????.ocdb"))[:-keep]:
                old.unlink(missing_ok=True)
        return target
    finally:
        temp.unlink(missing_ok=True)


class ProjectRecovery(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.root = backup_root() / "Projects"
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pending = self.marker = self.lock = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.setSingleShot(True)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.finish)
        QTimer.singleShot(600, self.check_sessions)

    def check_sessions(self):
        try:
            if not self.root.exists():
                return
            for marker in sorted(self.root.glob("*.session"), key=lambda p: p.stat().st_mtime, reverse=True):
                lock = QLockFile(str(marker) + ".lock")
                lock.setStaleLockTime(0)
                if not lock.tryLock(0):
                    continue
                try:
                    path = marker.read_text(encoding="utf8")
                    versions = sorted(self.folder(path).glob("*.ocdb"))
                    if versions:
                        answer = QMessageBox.question(self.window, "检测到异常退出",
                            f"上次打开的工程可能未正常关闭。\n{path}\n最近备份 {versions[-1].stem[:15]}\n"
                            "是否将此备份另存为独立工程？原工程不会被覆盖。")
                        if answer == QMessageBox.StandardButton.Yes:
                            self.restore(versions[-1])
                    marker.unlink(missing_ok=True)
                finally:
                    lock.unlock()
        except OSError as exc:
            self.window.statusBar().showMessage(f"读取恢复记录失败 {exc}", 8000)

    def folder(self, path):
        path = Path(path).resolve()
        key = hashlib.sha256(str(path).casefold().encode()).hexdigest()[:12]
        return self.root / (path.stem[:48] + "-" + key)

    def track(self):
        self.release()
        path = self.window.db.path
        if not path:
            return
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.marker = self.root / (uuid.uuid4().hex + ".session")
            self.lock = QLockFile(str(self.marker) + ".lock")
            if not self.lock.tryLock(0):
                raise OSError("无法锁定恢复记录")
            self.marker.write_text(str(Path(path).resolve()), encoding="utf8")
            self.timer.start(1500)
        except OSError as exc:
            self.window.statusBar().showMessage(f"创建恢复记录失败 {exc}", 8000)

    def release(self):
        self.timer.stop()
        if self.marker:
            try:
                self.marker.unlink(missing_ok=True)
            except OSError:
                pass
            self.lock.unlock()
            self.marker = self.lock = None

    def tick(self):
        w = self.window
        if not w.db.path:
            return
        if (not w._project_is_open() or self.pending or QApplication.activeModalWidget()
                or QApplication.mouseButtons() or w.db.conn.in_transaction):
            self.timer.start(15000)
            return
        self.timer.start(300000)
        try:
            page = None
            if w.current_page_id is not None and w._archive_view is None:
                page = (json.dumps(w.scene.serialize(), ensure_ascii=False),
                        json.dumps(w.scene.serialize_wires(copy_records=True), ensure_ascii=False), w.current_page_id)
            self.pending = self.pool.submit(snapshot, w.db.path, self.folder(w.db.path), page)
            self.poll.start(500)
        except Exception as exc:
            w.statusBar().showMessage(f"自动备份失败 {exc}", 10000)

    def finish(self):
        if self.pending and self.pending.done():
            self.poll.stop()
            job, self.pending = self.pending, None
            try:
                job.result()
            except Exception as exc:
                self.window.statusBar().showMessage(f"自动备份失败 {exc}", 10000)

    def browse(self):
        path = self.window.db.path
        folder = self.folder(path) if path else self.root
        name, _ = QFileDialog.getOpenFileName(self.window, "选择备份另存为新工程",
            str(folder if folder.exists() else self.root), "工程备份 (*.ocdb)")
        if name:
            self.restore(Path(name))

    def restore(self, source):
        path, _ = QFileDialog.getSaveFileName(self.window, "恢复到新文件", "恢复的工程.ocdb", "工程 (*.ocdb)")
        if not path:
            return
        dest = Path(path if path.lower().endswith(".ocdb") else path + ".ocdb")
        try:
            with source.open("rb") as src, dest.open("xb") as out:
                try:
                    shutil.copyfileobj(src, out)
                except OSError:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise
        except OSError as exc:
            QMessageBox.warning(self.window, "请选择新的文件名", str(exc))
            return
        self.window.open_project_path(str(dest))
