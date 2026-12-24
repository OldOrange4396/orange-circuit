"""Immutable project releases. Store a portable project and its fixed drawing set."""
from contextlib import closing
from datetime import datetime
import hashlib
from pathlib import Path
import sqlite3
import zlib


LAST = "release/last_version"
BLOCK = 256 * 1024


def status(db):
    previous = db.get_setting(LAST) or ""
    if not previous:
        # Upgrade from single-page releases without allowing a version rollback.
        versions = [r[0] for r in db.conn.execute(
            "SELECT DISTINCT last_archive_version FROM pages WHERE last_archive_version<>''")]
        previous = max(versions, key=lambda v: tuple(map(int, v.split("."))), default="")
    count = db.conn.execute("SELECT count(*) FROM project_releases").fetchone()[0]
    return previous, count


def list_releases(db):
    return [dict(row) for row in db.conn.execute(
        "SELECT id,name,version,created_at FROM project_releases ORDER BY id DESC")]


def _validate(db, version):
    previous, count = status(db)
    if count >= db.ARCHIVE_LIMIT:
        raise ValueError("本工程已有 999 个正式版，请先删除旧版。")
    return db.checked_archive_version(version, previous)


def _project_copy(db, destination, version):
    # Use SQLite backup to include WAL commits. Strip history and free pages
    # before storing the copy, so a release cannot recursively contain its ancestors.
    with closing(sqlite3.connect(destination)) as out:
        db.conn.backup(out, name="main")
        out.execute("PRAGMA journal_mode=DELETE")
        out.execute("PRAGMA trusted_schema=OFF")
        with out:
            for table in ("release_files", "release_blocks", "project_releases", "page_archives"):
                out.execute(f"DELETE FROM {table}")
            out.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (LAST, version))
        out.execute("VACUUM")
        if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("工程快照校验失败。")


def publish_files(db, version, name, pdf, project, *, revision=None):
    if db.conn.in_transaction:
        raise ValueError("工程正在写入，请稍后重新发布。")
    version = _validate(db, version)
    _project_copy(db, project, version)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        if revision is not None and db.conn.execute("PRAGMA main.data_version").fetchone()[0] != revision:
            raise ValueError("发布期间工程被其他窗口修改，请重新发布。")
        _validate(db, version)
        rid = db.conn.execute("INSERT INTO project_releases(name,version,created_at) VALUES(?,?,?)",
                              (f"{name}（整套正式版 V{version} · {stamp}）", version, stamp)).lastrowid
        for kind, path in (("project", project), ("pdf", pdf)):
            with Path(path).open("rb") as stream:
                if not stream.peek(1):
                    raise ValueError("正式版文件为空。")
                for pos, chunk in enumerate(iter(lambda: stream.read(BLOCK), b"")):
                    digest = hashlib.sha256(chunk).digest()
                    if not db.conn.execute("SELECT 1 FROM release_blocks WHERE digest=?", (digest,)).fetchone():
                        db.conn.execute("INSERT INTO release_blocks VALUES(?,?)", (digest, zlib.compress(chunk, 3)))
                    db.conn.execute("INSERT INTO release_files VALUES(?,?,?,?)", (rid, kind, pos, digest))
        db.conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (LAST, version))
    return rid


def content(db, rid, kind):
    count = 0
    for pos, digest, blob in db.conn.execute(
            "SELECT f.position,f.digest,b.data FROM release_files f LEFT JOIN release_blocks b "
            "ON b.digest=f.digest WHERE f.release_id=? AND f.kind=? ORDER BY f.position", (rid, kind)):
        raw = zlib.decompress(blob) if blob else b""
        if pos != count or hashlib.sha256(raw).digest() != digest:
            raise ValueError("正式版文件校验失败。")
        count += 1
        yield raw
    if not count:
        raise ValueError("正式版不存在或已被删除。")


def save_copy(db, rid, kind, path):
    path = Path(path)
    with path.open("xb") as out:
        try:
            for chunk in content(db, rid, kind):
                out.write(chunk)
            out.flush()
        except Exception:
            out.close()
            path.unlink(missing_ok=True)
            raise


def remove(db, release_ids, legacy_ids):
    with db.conn:
        if release_ids:
            ids = [(rid,) for rid in release_ids]
            db.conn.executemany("DELETE FROM release_files WHERE release_id=?", ids)
            db.conn.executemany("DELETE FROM project_releases WHERE id=?", ids)
            db.conn.execute("DELETE FROM release_blocks WHERE digest NOT IN (SELECT digest FROM release_files)")
        db.conn.executemany("DELETE FROM page_archives WHERE id=?", [(aid,) for aid in legacy_ids])
