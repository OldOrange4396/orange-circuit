"""Conservative attachment cleanup. Never merge independent devices or snapshots."""
from contextlib import closing
import gzip
from pathlib import Path
import sqlite3

from PySide6.QtWidgets import QMessageBox

from .import_progress import run_import
from .project_recovery import backup_root, snapshot
from .db import Database


def scan(conn):
    # Avoid loading whole BLOBs into Python. Compare bytes only for same-size candidates.
    rows = conn.execute("""
        WITH candidates AS (
            SELECT device_id, filename, length(data) n, min(id) keep_id
            FROM attachments GROUP BY device_id, filename, length(data) HAVING count(*) > 1
        )
        SELECT a.id, k.id, a.device_id, a.filename, c.n, d.name
        FROM candidates c JOIN attachments k ON k.id=c.keep_id
        JOIN attachments a ON a.device_id=c.device_id AND a.filename=c.filename
        JOIN devices d ON a.device_id=d.id
        WHERE a.id<>k.id AND length(a.data)=c.n AND a.data=k.data
          AND instr(d.symbol,'attachment_id')=0 AND instr(d.connector_symbols,'attachment_id')=0
          AND NOT EXISTS (SELECT 1 FROM connectors x WHERE x.device_id=d.id
                          AND instr(x.symbol,'attachment_id')>0)
        ORDER BY a.id
    """).fetchall()
    free = conn.execute("PRAGMA freelist_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    removed = {r[0] for r in rows}
    sources = [r for r in conn.execute(
        "SELECT id, filename, length(data) FROM attachments WHERE instr(filename,?)=1 "
        "AND substr(data,1,12)=? ORDER BY id", (Database.GALLERY_LAYOUT_PREFIX, b"ISO-10303-21"))
        if r[0] not in removed and r[1].lower().endswith((".stp", ".step"))]
    return rows, free, sources


def inspect_file(path):
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as conn:
        return scan(conn)


def compact(path, plan, folder):
    from .shared_library import _pack_gallery_step
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=rw", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            if scan(conn) != plan:
                raise ValueError("设备库已变化，请重新扫描。")
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' "
                            "AND tbl_name='attachments' COLLATE NOCASE").fetchone():
                raise ValueError("附件表有自定义触发器，已停止整理。")
            backup = snapshot(path, folder, keep=None)
            conn.executemany("DELETE FROM attachments WHERE id=?", [(row[0],) for row in plan[0]])
            for aid, name, _ in plan[2]:
                raw = conn.execute("SELECT data FROM attachments WHERE id=?", (aid,)).fetchone()[0]
                packed = _pack_gallery_step(raw)
                if packed:
                    if gzip.decompress(packed) != raw:
                        raise ValueError(f"{name} 压缩后校验失败")
                    conn.execute("UPDATE attachments SET data=? WHERE id=?", (packed, aid))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        try:
            conn.execute("VACUUM")
        except sqlite3.Error as exc:
            raise ValueError(f"重复附件已整理，空间回收未完成。备份在 {backup}\n{exc}") from exc
        return backup


def organize(window):
    title = "一键设备库整理与瘦身"
    # Project copies may be locked or referenced by old drawings. Leave them untouched.
    path = next((row[2] for row in window.db.conn.execute("PRAGMA database_list")
                 if row[1] == "glib"), "")
    if not path:
        QMessageBox.information(window, title, "通用设备库未连接。")
        return
    try:
        plan = run_import(window, title, "正在比对通用库附件…", lambda: inspect_file(path))
        rows, free, sources = plan
        if not rows and not free and not sources:
            QMessageBox.information(window, title, "通用设备库没有可整理的重复附件、旧版模型或空闲页。")
            return
        box = QMessageBox(window)
        box.setWindowTitle(title)
        box.setText(f"通用库发现 {len(rows)} 个同设备、同名且内容相同的多余附件。\n"
                    f"重复内容 {sum(r[4] for r in rows)/1048576:.2f} MB，空闲页 {free/1048576:.2f} MB。")
        box.setInformativeText(f"先备份整个通用库，再清理重复项、尝试无损压缩 {len(sources)} 个旧版 STEP 副本"
                               "并回收空闲空间。项目库和其他设备的副本保持独立。是否继续？")
        if rows or sources:
            box.setDetailedText("\n".join([f"去重  {r[5]}  {r[3]}  {r[4]} B" for r in rows] +
                                          [f"压缩  {r[1]}  {r[2]} B" for r in sources]))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        before = Path(path).stat().st_size
        folder = backup_root() / "Libraries"
        saved = run_import(window, title, "正在备份、校验并整理通用设备库…",
                           lambda: compact(path, plan, folder))
        # Cleaning duplicate bytes does not change symbols. Do not reload the canvas.
        window.lib_panel.refresh()
        released = max(0, before - Path(path).stat().st_size)
        QMessageBox.information(window, title, f"已回收 {released/1048576:.2f} MB。\n备份位置\n{saved}")
    except Exception as exc:
        QMessageBox.warning(window, title, str(exc))
