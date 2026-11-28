"""设备库共享网页的 SQLite 存储层（标准库 sqlite3，零第三方依赖）。

小团队（2~10 人、设备数百条）用 SQLite + WAL 足够；单机单进程部署，
所有读写走一把进程内锁，避免并发写坏库。首次升级会把旧的
users.json / libraries.json 自动导入，并把原文件移到 data/legacy/ 作为备份。

表结构：
    users(username, algo, iter, salt, hash, email, role, created, last_login,
          avatar, note, ip, disabled)
    libraries(id, owner, name, file, size, mtime, count, parts_json)
    meta(key, value)
"""
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    username TEXT PRIMARY KEY,
    algo TEXT NOT NULL DEFAULT 'pbkdf2_sha256',
    iter INTEGER NOT NULL DEFAULT 200000,
    salt TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL DEFAULT '',
    email TEXT UNIQUE,
    role TEXT NOT NULL DEFAULT 'member',
    is_owner INTEGER NOT NULL DEFAULT 0,
    created TEXT,
    last_login TEXT,
    avatar TEXT NOT NULL DEFAULT '',
    nickname TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    disabled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS libraries(
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    file TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    mtime INTEGER NOT NULL DEFAULT 0,
    count INTEGER NOT NULL DEFAULT 0,
    parts_json TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    download_count INTEGER NOT NULL DEFAULT 0,
    like_count INTEGER NOT NULL DEFAULT 0,
    dislike_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'approved',
    status_reason TEXT NOT NULL DEFAULT '',
    status_at INTEGER NOT NULL DEFAULT 0,
    status_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_libraries_owner ON libraries(owner);
CREATE TABLE IF NOT EXISTS gallery(
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'other',
    ext TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    file TEXT NOT NULL DEFAULT '',
    thumb TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    status_reason TEXT NOT NULL DEFAULT '',
    status_at INTEGER NOT NULL DEFAULT 0,
    status_by TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    download_count INTEGER NOT NULL DEFAULT 0,
    like_count INTEGER NOT NULL DEFAULT 0,
    dislike_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_gallery_owner ON gallery(owner);
CREATE INDEX IF NOT EXISTS idx_gallery_status ON gallery(status, created);
CREATE INDEX IF NOT EXISTS idx_gallery_type ON gallery(type);
CREATE INDEX IF NOT EXISTS idx_gallery_sha ON gallery(sha256);
CREATE TABLE IF NOT EXISTS gallery_likes(
    gallery_id TEXT NOT NULL,
    username TEXT NOT NULL,
    value INTEGER DEFAULT 0,
    mtime INTEGER DEFAULT 0,
    PRIMARY KEY(gallery_id, username)
);
CREATE INDEX IF NOT EXISTS idx_gallery_likes_item
    ON gallery_likes(gallery_id);
CREATE TABLE IF NOT EXISTS likes(
    library_id TEXT NOT NULL,
    username TEXT NOT NULL,
    value INTEGER DEFAULT 0,
    mtime INTEGER DEFAULT 0,
    PRIMARY KEY(library_id, username)
);
CREATE INDEX IF NOT EXISTS idx_likes_library ON likes(library_id);
CREATE TABLE IF NOT EXISTS notifications(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    type TEXT NOT NULL,
    library_id TEXT NOT NULL DEFAULT '',
    library_name TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL DEFAULT 0,
    read INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(username, read);
CREATE TABLE IF NOT EXISTS admin_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    library_id TEXT NOT NULL DEFAULT '',
    library_name TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS register_events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_register_events_ip ON register_events(ip, created);
CREATE TABLE IF NOT EXISTS content(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS consents(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    terms_version TEXT NOT NULL DEFAULT '',
    agreed_at INTEGER NOT NULL DEFAULT 0,
    ip TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_consents_user ON consents(username, agreed_at);
CREATE TABLE IF NOT EXISTS meta(
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


class Store:
    def __init__(self, db_path):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
            self._ensure_columns()

    def _ensure_columns(self):
        """旧库迁移：补齐新增列（可重复执行）。"""
        lib_cols = {r["name"] for r in
                    self._conn.execute("PRAGMA table_info(libraries)").fetchall()}
        for name in ("download_count", "like_count", "dislike_count"):
            if name not in lib_cols:
                self._conn.execute(
                    "ALTER TABLE libraries ADD COLUMN %s INTEGER NOT NULL DEFAULT 0"
                    % name)
        if "note" not in lib_cols:
            self._conn.execute(
                "ALTER TABLE libraries ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        if "status" not in lib_cols:
            # 旧库默认公开，避免升级后全部被隐藏
            self._conn.execute(
                "ALTER TABLE libraries ADD COLUMN status TEXT NOT NULL "
                "DEFAULT 'approved'")
        if "status_reason" not in lib_cols:
            self._conn.execute(
                "ALTER TABLE libraries ADD COLUMN status_reason TEXT NOT NULL DEFAULT ''")
        if "status_at" not in lib_cols:
            self._conn.execute(
                "ALTER TABLE libraries ADD COLUMN status_at INTEGER NOT NULL DEFAULT 0")
        if "status_by" not in lib_cols:
            self._conn.execute(
                "ALTER TABLE libraries ADD COLUMN status_by TEXT NOT NULL DEFAULT ''")
        user_cols = {r["name"] for r in
                     self._conn.execute("PRAGMA table_info(users)").fetchall()}
        if "avatar" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''")
        if "nickname" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN nickname TEXT NOT NULL DEFAULT ''")
        if "note" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        if "ip" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN ip TEXT NOT NULL DEFAULT ''")
        if "disabled" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
        if "is_owner" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN is_owner INTEGER NOT NULL DEFAULT 0")
        gallery_cols = {r["name"] for r in
                        self._conn.execute("PRAGMA table_info(gallery)").fetchall()}
        for name in ("like_count", "dislike_count"):
            if name not in gallery_cols:
                self._conn.execute(
                    "ALTER TABLE gallery ADD COLUMN %s INTEGER NOT NULL DEFAULT 0"
                    % name)
        notice_cols = {r["name"] for r in
                       self._conn.execute("PRAGMA table_info(notifications)").fetchall()}
        if "actor" not in notice_cols:
            self._conn.execute(
                "ALTER TABLE notifications ADD COLUMN actor TEXT NOT NULL DEFAULT ''")
        self._conn.commit()
        self.ensure_owner()

    def ensure_owner(self):
        """确保系统里至少有一个主管理员；旧库优先把 admin（或最早的管理员）设为 owner。"""
        with self._lock:
            has_owner = int(self._conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE is_owner=1").fetchone()["n"] or 0)
            if has_owner:
                return ""
            row = self._conn.execute(
                "SELECT username FROM users WHERE username='admin'").fetchone()
            if not row:
                row = self._conn.execute(
                    "SELECT username FROM users WHERE role='admin' "
                    "ORDER BY created ASC, username ASC LIMIT 1").fetchone()
            if not row:
                return ""
            name = row["username"]
            self._conn.execute(
                "UPDATE users SET is_owner=1, role='admin' WHERE username=?", (name,))
            self._conn.commit()
            return name

    def owner_name(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT username FROM users WHERE is_owner=1 "
                "ORDER BY created ASC, username ASC LIMIT 1").fetchone()
        return row["username"] if row else ""

    def active_admin_count(self, exclude_owner=False):
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE role='admin' AND disabled=0"
                + (" AND is_owner=0" if exclude_owner else "")).fetchone()
        return int(row["n"] if row else 0)

    # ---------- 通用 ----------
    def meta_get(self, key, default=""):
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, key, value):
        with self._lock:
            self._conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               (key, str(value)))
            self._conn.commit()

    def backup_to(self, path):
        """把数据库安全地快照到 path（SQLite 在线备份，不阻塞读）。"""
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            dst = sqlite3.connect(path)
            try:
                self._conn.backup(dst)
                dst.commit()
            finally:
                dst.close()

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ---------- 账号 ----------
    @staticmethod
    def _user_from_row(row):
        return {
            "algo": row["algo"], "iter": int(row["iter"] or 0),
            "salt": row["salt"], "hash": row["hash"],
            "email": row["email"] or "", "role": row["role"] or "member",
            "created": row["created"] or "", "last_login": row["last_login"] or "",
            "avatar": row["avatar"] or "", "note": row["note"] or "",
            "nickname": row["nickname"] or "",
            "ip": row["ip"] or "", "disabled": bool(int(row["disabled"] or 0)),
            "is_owner": bool(int(row["is_owner"] or 0)),
        }

    def users(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM users").fetchall()
        return {r["username"]: self._user_from_row(r) for r in rows}

    def user(self, username):
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE username=?",
                                     (str(username),)).fetchone()
        return self._user_from_row(row) if row else {}

    def user_by_email(self, email):
        with self._lock:
            row = self._conn.execute("SELECT username FROM users WHERE lower(email)=lower(?)",
                                     (str(email or ""),)).fetchone()
        return row["username"] if row else None

    def count_users(self):
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
        return int(row["n"] if row else 0)

    def set_user(self, username, password_fields, email="", role="member"):
        """password_fields：hash_password() 返回的 dict。"""
        fields = password_fields or {}
        with self._lock:
            self._conn.execute(
                "INSERT INTO users(username, algo, iter, salt, hash, email, role, created) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(username) DO UPDATE SET "
                "algo=excluded.algo, iter=excluded.iter, salt=excluded.salt, "
                "hash=excluded.hash, email=excluded.email, role=excluded.role",
                (str(username), str(fields.get("algo") or "pbkdf2_sha256"),
                 int(fields.get("iter") or 200000), str(fields.get("salt") or ""),
                 str(fields.get("hash") or ""), str(email or "") or None,
                 str(role or "member"), time.strftime("%Y-%m-%d %H:%M:%S")))
            self._conn.commit()

    def delete_user(self, username):
        with self._lock:
            self._conn.execute("DELETE FROM users WHERE username=?", (str(username),))
            self._conn.commit()

    def touch_login(self, username, ip=""):
        """记录最后登录时间；ip 非空时同时保存最近登录 IP。"""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            if ip:
                self._conn.execute(
                    "UPDATE users SET last_login=?, ip=? WHERE username=?",
                    (now, str(ip), str(username)))
            else:
                self._conn.execute("UPDATE users SET last_login=? WHERE username=?",
                                   (now, str(username)))
            self._conn.commit()

    def set_user_note(self, username, note):
        with self._lock:
            self._conn.execute("UPDATE users SET note=? WHERE username=?",
                               (str(note or ""), str(username)))
            self._conn.commit()

    def set_user_ip(self, username, ip):
        with self._lock:
            self._conn.execute("UPDATE users SET ip=? WHERE username=?",
                               (str(ip or ""), str(username)))
            self._conn.commit()

    def set_user_disabled(self, username, disabled):
        with self._lock:
            self._conn.execute("UPDATE users SET disabled=? WHERE username=?",
                               (1 if disabled else 0, str(username)))
            self._conn.commit()

    def set_user_role(self, username, role):
        with self._lock:
            self._conn.execute("UPDATE users SET role=? WHERE username=?",
                               (str(role or "member"), str(username)))
            self._conn.commit()

    def set_user_owner(self, username, owner=True):
        with self._lock:
            self._conn.execute("UPDATE users SET is_owner=? WHERE username=?",
                               (1 if owner else 0, str(username)))
            self._conn.commit()

    def admin_accounts(self, q="", role="", offset=0, limit=50):
        """后台账号列表（含上传库数量），返回 (items, total)。

        搜索匹配用户名 / 邮箱 / 备注 / IP；role 为空表示全部。
        """
        q = str(q or "").strip().lower()
        role = str(role or "").strip().lower()
        where, params = [], []
        if q:
            like = "%" + q + "%"
            where.append("(lower(u.username) LIKE ? OR lower(COALESCE(u.email,'')) LIKE ? "
                         "OR lower(u.note) LIKE ? OR u.ip LIKE ?)")
            params += [like, like, like, like]
        if role:
            where.append("u.role=?")
            params.append(role)
        cond = (" WHERE " + " AND ".join(where)) if where else ""
        with self._lock:
            total = int(self._conn.execute(
                "SELECT COUNT(*) AS n FROM users u" + cond, params).fetchone()["n"] or 0)
            rows = self._conn.execute(
                "SELECT u.*, (SELECT COUNT(*) FROM libraries l "
                "WHERE l.owner=u.username) AS lib_count FROM users u" + cond +
                " ORDER BY u.created DESC, u.username ASC LIMIT ? OFFSET ?",
                params + [max(1, int(limit)), max(0, int(offset))]).fetchall()
        items = []
        for r in rows:
            items.append({
                "username": r["username"], "role": r["role"] or "member",
                "email": r["email"] or "", "created": r["created"] or "",
                "last_login": r["last_login"] or "", "ip": r["ip"] or "",
                "note": r["note"] or "",
                "is_owner": bool(int(r["is_owner"] or 0)),
                "disabled": bool(int(r["disabled"] or 0)),
                "library_count": int(r["lib_count"] or 0),
            })
        return items, total

    def set_avatar(self, username, filename):
        """保存头像文件名（由服务端生成，不含路径）；空串表示清除。"""
        with self._lock:
            self._conn.execute("UPDATE users SET avatar=? WHERE username=?",
                               (str(filename or ""), str(username)))
            self._conn.commit()

    def nickname(self, username):
        with self._lock:
            row = self._conn.execute(
                "SELECT nickname FROM users WHERE username=?",
                (str(username),)).fetchone()
        return (row["nickname"] or "") if row else ""

    def nickname_taken(self, nickname, exclude=""):
        """昵称不区分大小写唯一；空昵称不占用名额。"""
        text = str(nickname or "").strip()
        if not text:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT username FROM users WHERE lower(nickname)=lower(?) "
                "AND username<>? LIMIT 1", (text, str(exclude or ""))).fetchone()
        return bool(row)

    def set_nickname(self, username, nickname):
        with self._lock:
            self._conn.execute("UPDATE users SET nickname=? WHERE username=?",
                               (str(nickname or "").strip(), str(username)))
            self._conn.commit()

    def display_names(self):
        """用户名 -> 展示名（昵称优先，没有昵称回落账号名）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT username, nickname FROM users").fetchall()
        return {r["username"]: ((r["nickname"] or "").strip() or r["username"])
                for r in rows}

    def set_password_hash(self, username, password_fields):
        """仅更新密码相关字段，保留头像、邮箱、角色。"""
        fields = password_fields or {}
        with self._lock:
            self._conn.execute(
                "UPDATE users SET algo=?, iter=?, salt=?, hash=? WHERE username=?",
                (fields.get("algo"), int(fields.get("iter") or 200000),
                 fields.get("salt"), fields.get("hash"), str(username)))
            self._conn.commit()

    def replace_users(self, users):
        """整体替换账号表（仅供命令行兼容用途）。"""
        with self._lock:
            self._conn.execute("DELETE FROM users")
            for name, rec in (users or {}).items():
                if isinstance(rec, dict):
                    self._conn.execute(
                        "INSERT INTO users(username, algo, iter, salt, hash, email, role, created) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                        (str(name), str(rec.get("algo") or "pbkdf2_sha256"),
                         int(rec.get("iter") or 200000), str(rec.get("salt") or ""),
                         str(rec.get("hash") or ""), str(rec.get("email") or "") or None,
                         str(rec.get("role") or "member"),
                         str(rec.get("created") or "")))
            self._conn.commit()

    # ---------- 设备库 ----------
    @staticmethod
    def _lib_from_row(row):
        try:
            parts = json.loads(row["parts_json"] or "[]")
        except ValueError:
            parts = []
        return {
            "id": row["id"], "owner": row["owner"] or "", "name": row["name"],
            "file": row["file"], "size": int(row["size"] or 0),
            "mtime": int(row["mtime"] or 0), "count": int(row["count"] or 0),
            "note": row["note"] or "",
            "download_count": int(row["download_count"] or 0),
            "like_count": int(row["like_count"] or 0),
            "dislike_count": int(row["dislike_count"] or 0),
            "status": str(row["status"] or "approved"),
            "status_reason": str(row["status_reason"] or ""),
            "status_at": int(row["status_at"] or 0),
            "status_by": str(row["status_by"] or ""),
            "parts": parts if isinstance(parts, list) else [],
        }

    def libraries(self, sort="time"):
        """按 sort 排序：time→上传时间；downloads→下载数；likes→点赞数；未知回退 time。"""
        order = {
            "time": "mtime DESC",
            "downloads": "download_count DESC, mtime DESC",
            "likes": "like_count DESC, mtime DESC",
        }.get(str(sort or "time"), "mtime DESC")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM libraries ORDER BY %s" % order).fetchall()
        return [self._lib_from_row(r) for r in rows]

    def library(self, lid):
        with self._lock:
            row = self._conn.execute("SELECT * FROM libraries WHERE id=?",
                                     (str(lid),)).fetchone()
        return self._lib_from_row(row) if row else None

    def library_for_owner(self, owner):
        """每个账号最多一个共享库：返回该用户最新的库（旧库可能有多条，迁移后会合并）。"""
        if not owner:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM libraries WHERE owner=? AND status<>'deleted' "
                "ORDER BY mtime DESC LIMIT 1",
                (str(owner),)).fetchone()
        return self._lib_from_row(row) if row else None

    def libraries_for_owner(self, owner):
        """该账号的全部库（按上传时间从旧到新，供合并迁移使用）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM libraries WHERE owner=? ORDER BY mtime ASC",
                (str(owner),)).fetchall()
        return [self._lib_from_row(r) for r in rows]

    def owners_with_duplicates(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT owner, COUNT(*) AS n FROM libraries "
                "WHERE owner<>'' GROUP BY owner HAVING n>1").fetchall()
        return [r["owner"] for r in rows]

    def add_library(self, entry):
        with self._lock:
            self._conn.execute(
                "INSERT INTO libraries(id, owner, name, file, size, mtime, count, "
                "parts_json, note, status) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(entry["id"]), str(entry.get("owner") or ""), str(entry["name"]),
                 str(entry["file"]), int(entry.get("size") or 0),
                 int(entry.get("mtime") or time.time()), int(entry.get("count") or 0),
                 json.dumps(entry.get("parts") or [], ensure_ascii=False),
                 str(entry.get("note") or ""),
                 str(entry.get("status") or "approved")))
            self._conn.commit()
        return entry

    def update_library(self, lid, *, name=None, file=None, size=None, mtime=None,
                       count=None, parts=None, note=None, status=None,
                       status_reason=None, status_at=None, status_by=None):
        """更新库的元数据（只更新传入的字段）。"""
        sets = []
        values = []
        if name is not None:
            sets.append("name=?"); values.append(str(name))
        if file is not None:
            sets.append("file=?"); values.append(str(file))
        if size is not None:
            sets.append("size=?"); values.append(int(size))
        if mtime is not None:
            sets.append("mtime=?"); values.append(int(mtime))
        if count is not None:
            sets.append("count=?"); values.append(int(count))
        if parts is not None:
            sets.append("parts_json=?")
            values.append(json.dumps(parts, ensure_ascii=False))
        if note is not None:
            sets.append("note=?"); values.append(str(note))
        if status is not None:
            sets.append("status=?"); values.append(str(status))
        if status_reason is not None:
            sets.append("status_reason=?"); values.append(str(status_reason))
        if status_at is not None:
            sets.append("status_at=?"); values.append(int(status_at))
        if status_by is not None:
            sets.append("status_by=?"); values.append(str(status_by))
        if not sets:
            return False
        values.append(str(lid))
        with self._lock:
            self._conn.execute(
                "UPDATE libraries SET %s WHERE id=?" % ", ".join(sets), values)
            self._conn.commit()
        return True

    def merge_owner_libraries(self, base_id, remove_ids, name, file, size, mtime, parts):
        """把同一账号的多条库合并为一条：更新 base 并删除其余记录及其点赞。"""
        remove_ids = [str(x) for x in remove_ids if str(x) != str(base_id)]
        with self._lock:
            try:
                self._conn.execute("BEGIN")
                self._conn.execute(
                    "UPDATE libraries SET name=?, file=?, size=?, mtime=?, count=?, parts_json=? "
                    "WHERE id=?",
                    (str(name), str(file), int(size), int(mtime), int(len(parts)),
                     json.dumps(parts, ensure_ascii=False), str(base_id)))
                for rid in remove_ids:
                    self._conn.execute("DELETE FROM libraries WHERE id=?", (rid,))
                    self._conn.execute("DELETE FROM likes WHERE library_id=?", (rid,))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return True

    def ensure_owner_unique_index(self):
        """确保每个 owner 只有一条库；旧库存在重复时先迁移再建索引。"""
        try:
            with self._lock:
                self._conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_libraries_one_owner "
                    "ON libraries(owner) WHERE owner<>''")
                self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def delete_library(self, lid):
        with self._lock:
            self._conn.execute("DELETE FROM libraries WHERE id=?", (str(lid),))
            self._conn.execute("DELETE FROM likes WHERE library_id=?", (str(lid),))
            self._conn.commit()

    def increment_download(self, lid):
        """下载计数 +1；失败静默返回 False，不影响下载响应。"""
        if not lid:
            return False
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE libraries SET download_count=download_count+1 WHERE id=?",
                    (str(lid),))
                self._conn.commit()
            return True
        except Exception:
            return False

    # ---------- 在线图库 ----------
    @staticmethod
    def _gallery_from_row(row):
        if row is None:
            return None
        return {
            "id": row["id"], "owner": row["owner"] or "",
            "name": row["name"], "type": row["type"] or "other",
            "ext": row["ext"] or "", "size": int(row["size"] or 0),
            "sha256": row["sha256"] or "", "source": row["source"] or "",
            "note": row["note"] or "", "file": row["file"] or "",
            "thumb": row["thumb"] or "",
            "status": row["status"] or "pending",
            "status_reason": row["status_reason"] or "",
            "status_at": int(row["status_at"] or 0),
            "status_by": row["status_by"] or "",
            "created": int(row["created"] or 0),
            "updated": int(row["updated"] or 0),
            "download_count": int(row["download_count"] or 0),
            "like_count": int(row["like_count"] or 0),
            "dislike_count": int(row["dislike_count"] or 0),
        }

    def gallery(self, gid):
        with self._lock:
            row = self._conn.execute("SELECT * FROM gallery WHERE id=?",
                                     (str(gid),)).fetchone()
        return self._gallery_from_row(row)

    def gallery_items(self, status="", q="", type_key="", owner="",
                      limit=500, sort="time"):
        sql = "SELECT * FROM gallery"
        where, values = [], []
        if status:
            where.append("status=?")
            values.append(str(status))
        if type_key:
            where.append("type=?")
            values.append(str(type_key))
        if owner:
            where.append("owner=?")
            values.append(str(owner))
        if q:
            where.append("(name LIKE ? OR note LIKE ? OR owner LIKE ?)")
            like = "%" + str(q) + "%"
            values.extend([like, like, like])
        if where:
            sql += " WHERE " + " AND ".join(where)
        orders = {
            "time": "created DESC, updated DESC",
            "likes": "like_count DESC, dislike_count ASC, created DESC",
            "downloads": "download_count DESC, created DESC",
            "name": "name COLLATE NOCASE ASC, created DESC",
        }
        sql += " ORDER BY " + orders.get(str(sort or "time"), orders["time"]) + " LIMIT ?"
        values.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, tuple(values)).fetchall()
        return [self._gallery_from_row(r) for r in rows]

    def gallery_find_sha(self, sha256, owner=None):
        if not sha256:
            return None
        with self._lock:
            if owner:
                row = self._conn.execute(
                    "SELECT * FROM gallery WHERE sha256=? AND owner=? LIMIT 1",
                    (str(sha256), str(owner))).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM gallery WHERE sha256=? LIMIT 1",
                    (str(sha256),)).fetchone()
        return self._gallery_from_row(row)

    def gallery_owners(self):
        """所有上传过图库的账号（一人一包迁移用）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT owner FROM gallery WHERE owner<>''").fetchall()
        return [r["owner"] for r in rows]

    def gallery_replace(self, gid, entry):
        """整体替换一条图库记录（合并成一人一包时用）。"""
        with self._lock:
            self._conn.execute(
                "UPDATE gallery SET owner=?, name=?, type=?, ext=?, size=?, "
                "sha256=?, source=?, note=?, file=?, thumb=?, status=?, "
                "status_reason=?, status_at=?, status_by=?, updated=? WHERE id=?",
                (str(entry.get("owner") or ""), str(entry.get("name") or "未命名"),
                 str(entry.get("type") or "other"), str(entry.get("ext") or ""),
                 int(entry.get("size") or 0), str(entry.get("sha256") or ""),
                 str(entry.get("source") or ""), str(entry.get("note") or ""),
                 str(entry.get("file") or ""), str(entry.get("thumb") or ""),
                 str(entry.get("status") or "pending"),
                 str(entry.get("status_reason") or ""),
                 int(entry.get("status_at") or 0),
                 str(entry.get("status_by") or ""), int(time.time()),
                 str(gid)))
            self._conn.commit()
        return self.gallery(gid)

    def gallery_add(self, entry):
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                "INSERT INTO gallery(id, owner, name, type, ext, size, sha256, "
                "source, note, file, thumb, status, created, updated) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(entry["id"]), str(entry.get("owner") or ""),
                 str(entry["name"]), str(entry.get("type") or "other"),
                 str(entry.get("ext") or ""), int(entry.get("size") or 0),
                 str(entry.get("sha256") or ""), str(entry.get("source") or ""),
                 str(entry.get("note") or ""), str(entry.get("file") or ""),
                 str(entry.get("thumb") or ""), str(entry.get("status") or "pending"),
                 int(entry.get("created") or now), now))
            self._conn.commit()
        return self.gallery(entry["id"])

    def gallery_update(self, gid, *, status=None, status_reason=None,
                       status_at=None, status_by=None, note=None, name=None,
                       download_count=None):
        sets, values = [], []
        if status is not None:
            sets.append("status=?"); values.append(str(status))
        if status_reason is not None:
            sets.append("status_reason=?"); values.append(str(status_reason))
        if status_at is not None:
            sets.append("status_at=?"); values.append(int(status_at))
        if status_by is not None:
            sets.append("status_by=?"); values.append(str(status_by))
        if note is not None:
            sets.append("note=?"); values.append(str(note))
        if name is not None:
            sets.append("name=?"); values.append(str(name))
        if download_count is not None:
            sets.append("download_count=?"); values.append(int(download_count))
        if not sets:
            return self.gallery(gid)
        sets.append("updated=?")
        values.append(int(time.time()))
        values.append(str(gid))
        with self._lock:
            self._conn.execute("UPDATE gallery SET %s WHERE id=?" % ", ".join(sets),
                               tuple(values))
            self._conn.commit()
        return self.gallery(gid)

    def gallery_delete(self, gid):
        with self._lock:
            self._conn.execute("DELETE FROM gallery WHERE id=?", (str(gid),))
            self._conn.commit()

    def increment_gallery_download(self, gid):
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE gallery SET download_count=download_count+1 WHERE id=?",
                    (str(gid),))
                self._conn.commit()
            return True
        except Exception:
            return False

    def votes_for(self, username):
        """当前用户对每个库的投票：{library_id: 1 / -1}。"""
        if not username:
            return {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT library_id, value FROM likes WHERE username=?",
                (str(username),)).fetchall()
        return {r["library_id"]: int(r["value"] or 0)
                for r in rows if int(r["value"] or 0) in (1, -1)}

    def gallery_votes_for(self, username):
        """当前用户对各在线图库包的赞 / 踩。"""
        if not username:
            return {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT gallery_id, value FROM gallery_likes WHERE username=?",
                (str(username),)).fetchall()
        return {r["gallery_id"]: int(r["value"] or 0)
                for r in rows if int(r["value"] or 0) in (1, -1)}

    def set_gallery_vote(self, gid, username, value):
        """同一用户对同一在线图库包最多一票，并回写聚合计数。"""
        value = int(value)
        if value not in (1, -1, 0):
            raise ValueError("投票值必须是 1、-1 或 0")
        gid, username = str(gid), str(username)
        with self._lock:
            if value == 0:
                self._conn.execute(
                    "DELETE FROM gallery_likes WHERE gallery_id=? AND username=?",
                    (gid, username))
            else:
                self._conn.execute(
                    "INSERT INTO gallery_likes(gallery_id, username, value, mtime) "
                    "VALUES(?, ?, ?, ?) ON CONFLICT(gallery_id, username) "
                    "DO UPDATE SET value=excluded.value, mtime=excluded.mtime",
                    (gid, username, value, int(time.time())))
            agg = self._conn.execute(
                "SELECT SUM(CASE WHEN value=1 THEN 1 ELSE 0 END) AS likes, "
                "SUM(CASE WHEN value=-1 THEN 1 ELSE 0 END) AS dislikes "
                "FROM gallery_likes WHERE gallery_id=?", (gid,)).fetchone()
            like_count = int(agg["likes"] or 0)
            dislike_count = int(agg["dislikes"] or 0)
            self._conn.execute(
                "UPDATE gallery SET like_count=?, dislike_count=? WHERE id=?",
                (like_count, dislike_count, gid))
            self._conn.commit()
        return {"like_count": like_count, "dislike_count": dislike_count,
                "my_vote": value}

    def set_vote(self, lid, username, value):
        """同一用户对同一库最多一票：0=取消、无记录=新增、有记录=更新；聚合计数回写。"""
        value = int(value)
        if value not in (1, -1, 0):
            raise ValueError("投票值必须是 1、-1 或 0")
        lid, username = str(lid), str(username)
        with self._lock:
            if value == 0:
                self._conn.execute(
                    "DELETE FROM likes WHERE library_id=? AND username=?",
                    (lid, username))
            else:
                row = self._conn.execute(
                    "SELECT value FROM likes WHERE library_id=? AND username=?",
                    (lid, username)).fetchone()
                if row is None:
                    self._conn.execute(
                        "INSERT INTO likes(library_id, username, value, mtime) "
                        "VALUES(?, ?, ?, ?)",
                        (lid, username, value, int(time.time())))
                else:
                    self._conn.execute(
                        "UPDATE likes SET value=?, mtime=? "
                        "WHERE library_id=? AND username=?",
                        (value, int(time.time()), lid, username))
            agg = self._conn.execute(
                "SELECT SUM(CASE WHEN value=1 THEN 1 ELSE 0 END) AS likes, "
                "SUM(CASE WHEN value=-1 THEN 1 ELSE 0 END) AS dislikes "
                "FROM likes WHERE library_id=?", (lid,)).fetchone()
            like_count = int(agg["likes"] or 0)
            dislike_count = int(agg["dislikes"] or 0)
            self._conn.execute(
                "UPDATE libraries SET like_count=?, dislike_count=? WHERE id=?",
                (like_count, dislike_count, lid))
            self._conn.commit()
        return {"like_count": like_count, "dislike_count": dislike_count,
                "my_vote": value}

    # ---------- 通知 / 管理员日志 / 注册限流 ----------
    def add_notification(self, username, kind, library_id="", library_name="",
                         reason="", actor=""):
        """给上传者写一条通知（type=approved / hidden / deleted 等），返回通知 id。"""
        if not username:
            return 0
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO notifications(username, type, library_id, library_name, "
                "reason, actor, created, read) VALUES(?, ?, ?, ?, ?, ?, ?, 0)",
                (str(username), str(kind), str(library_id), str(library_name),
                 str(reason), str(actor or ""), int(time.time())))
            self._conn.commit()
        return int(cur.lastrowid or 0)

    def notifications(self, username, limit=100):
        if not username:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notifications WHERE username=? "
                "ORDER BY created DESC, id DESC LIMIT ?",
                (str(username), int(limit))).fetchall()
        return [{"id": int(r["id"]), "type": r["type"],
                 "library_id": r["library_id"] or "",
                 "library_name": r["library_name"] or "",
                 "reason": r["reason"] or "", "actor": r["actor"] or "",
                 "created": int(r["created"] or 0),
                 "read": bool(int(r["read"] or 0))} for r in rows]

    def unread_notifications(self, username):
        if not username:
            return 0
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM notifications "
                "WHERE username=? AND read=0", (str(username),)).fetchone()
        return int(row["n"] if row else 0)

    def mark_notifications_read(self, username, ids=None):
        """ids 为空表示全部已读。返回受影响条数。"""
        if not username:
            return 0
        with self._lock:
            if ids:
                clean = [int(x) for x in ids if str(x).isdigit()]
                if not clean:
                    return 0
                marks = ",".join("?" for _ in clean)
                cur = self._conn.execute(
                    "UPDATE notifications SET read=1 WHERE username=? AND id IN (%s)"
                    % marks, [str(username)] + clean)
            else:
                cur = self._conn.execute(
                    "UPDATE notifications SET read=1 WHERE username=? AND read=0",
                    (str(username),))
            self._conn.commit()
        return int(cur.rowcount or 0)

    def add_admin_log(self, actor, action, library_id="", library_name="",
                      detail=""):
        with self._lock:
            self._conn.execute(
                "INSERT INTO admin_log(actor, action, library_id, library_name, "
                "detail, created) VALUES(?, ?, ?, ?, ?, ?)",
                (str(actor), str(action), str(library_id), str(library_name),
                 str(detail), int(time.time())))
            self._conn.commit()

    def admin_logs(self, limit=200):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM admin_log ORDER BY created DESC, id DESC LIMIT ?",
                (int(limit),)).fetchall()
        return [{"id": int(r["id"]), "actor": r["actor"] or "",
                 "action": r["action"] or "",
                 "library_id": r["library_id"] or "",
                 "library_name": r["library_name"] or "",
                 "detail": r["detail"] or "", "created": int(r["created"] or 0)}
                for r in rows]

    def record_register(self, ip, username=""):
        with self._lock:
            self._conn.execute(
                "INSERT INTO register_events(ip, username, created) "
                "VALUES(?, ?, ?)", (str(ip or "?"), str(username), int(time.time())))
            self._conn.commit()

    def add_consent(self, username, terms_version, ip=""):
        """记录用户同意协议：谁、哪个版本、何时、从哪个 IP。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO consents(username, terms_version, agreed_at, ip) "
                "VALUES(?, ?, ?, ?)",
                (str(username), str(terms_version), int(time.time()), str(ip or "")))
            self._conn.commit()

    def consents(self, username=None, limit=200):
        with self._lock:
            if username:
                rows = self._conn.execute(
                    "SELECT * FROM consents WHERE username=? "
                    "ORDER BY agreed_at DESC, id DESC LIMIT ?",
                    (str(username), int(limit))).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM consents ORDER BY agreed_at DESC, id DESC LIMIT ?",
                    (int(limit),)).fetchall()
        return [{"id": int(r["id"]), "username": r["username"],
                 "terms_version": r["terms_version"],
                 "agreed_at": int(r["agreed_at"]), "ip": r["ip"]} for r in rows]

    def register_count(self, ip, since=0):
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM register_events "
                "WHERE ip=? AND created>=?", (str(ip or "?"), int(since))).fetchone()
        return int(row["n"] if row else 0)

    # ---------- 网站内容（key-value，管理员在线编辑） ----------
    def get_content(self, key, default=""):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM content WHERE key=?", (str(key),)).fetchone()
        return str(row["value"]) if row else str(default)

    def set_content(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT INTO content(key, value, updated_at) VALUES(?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at",
                (str(key), str(value), int(time.time())))
            self._conn.commit()

    def delete_content(self, key):
        with self._lock:
            self._conn.execute("DELETE FROM content WHERE key=?", (str(key),))
            self._conn.commit()

    def content_updated_at(self, key):
        with self._lock:
            row = self._conn.execute(
                "SELECT updated_at FROM content WHERE key=?", (str(key),)).fetchone()
        return int(row["updated_at"] or 0) if row else 0

    def replace_libraries(self, libs):
        with self._lock:
            self._conn.execute("DELETE FROM libraries")
            for e in libs or []:
                if isinstance(e, dict) and e.get("id"):
                    self._conn.execute(
                        "INSERT INTO libraries(id, owner, name, file, size, mtime, count, parts_json) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                        (str(e["id"]), str(e.get("owner") or ""), str(e.get("name") or ""),
                         str(e.get("file") or ""), int(e.get("size") or 0),
                         int(e.get("mtime") or 0), int(e.get("count") or 0),
                         json.dumps(e.get("parts") or [], ensure_ascii=False)))
            self._conn.commit()

    def files_in_use(self):
        with self._lock:
            rows = self._conn.execute("SELECT file FROM libraries").fetchall()
        return {r["file"] for r in rows}


def migrate_from_json(store, users_path, libs_path, archive_dir):
    """把旧版 users.json / libraries.json 导入 SQLite，原文件移到 archive_dir。"""
    if store.meta_get("legacy_migrated") == "1":
        return {"users": 0, "libraries": 0}
    counts = {"users": 0, "libraries": 0}
    os.makedirs(archive_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")

    users = {}
    if os.path.isfile(users_path):
        try:
            with open(users_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            users = data.get("users") if isinstance(data, dict) else {}
            if not isinstance(users, dict):
                users = {}
        except (OSError, ValueError):
            users = {}
        for name, rec in users.items():
            if not isinstance(rec, dict):
                continue
            store.set_user(name, rec, email=rec.get("email") or "",
                           role=rec.get("role") or "member")
            counts["users"] += 1
        try:
            os.replace(users_path, os.path.join(archive_dir, "users.json.%s" % stamp))
        except OSError:
            pass

    libs = []
    if os.path.isfile(libs_path):
        try:
            with open(libs_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            libs = data.get("libraries") if isinstance(data, dict) else []
            if not isinstance(libs, list):
                libs = []
        except (OSError, ValueError):
            libs = []
        for e in libs:
            if isinstance(e, dict) and e.get("id") and store.library(e["id"]) is None:
                store.add_library(e)
                counts["libraries"] += 1
        try:
            os.replace(libs_path, os.path.join(archive_dir, "libraries.json.%s" % stamp))
        except OSError:
            pass

    store.meta_set("legacy_migrated", "1")
    return counts
