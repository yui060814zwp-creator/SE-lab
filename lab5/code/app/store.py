"""SQLite 存储：账号、会话、初始化标记与菜品记录。

本实验沿用前序实验的 SQLite 与“业务数据放 /data”的做法。每次请求使用独立连接，
写操作以 BEGIN IMMEDIATE 串行化，保证并发注册、初始化与记录编号的唯一性。
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.errors import ApiError
from app.security import (
    hash_password,
    new_salt,
    new_token,
    verify_password,
)

ROLES = frozenset({"customer", "merchant", "courier", "admin"})
DEFAULT_ROLE = "customer"
INITIAL_ADMIN_NAME = "课程业务管理员"
DEFAULT_SHOP = "校园食刻·默认店铺"
DEFAULT_STOCK = 100

ACCOUNT_SEQ_RE = re.compile(r"^u(\d+)$")
ITEM_SEQ_RE = re.compile(r"^I(\d+)$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    seq           INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL,
    status        TEXT NOT NULL,
    salt          TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    account_seq INTEGER NOT NULL REFERENCES accounts(seq) ON DELETE CASCADE,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_account ON sessions(account_seq);

CREATE TABLE IF NOT EXISTS items (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    value     INTEGER NOT NULL CHECK (value >= 0),
    shop_name TEXT NOT NULL,
    dish_name TEXT NOT NULL,
    stock     INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""


def now_text() -> str:
    """UTC 秒级时间戳。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def account_id(seq: int) -> str:
    """账号的稳定公开 ID。"""
    return f"u{seq:09d}"


def item_id(seq: int) -> str:
    """业务记录的稳定公开 ID。"""
    return f"I{seq:09d}"


def account_seq(identifier: str) -> int | None:
    """解析本服务生成的账号 ID；不是本服务格式时返回 None。"""
    match = ACCOUNT_SEQ_RE.fullmatch(identifier)
    return int(match.group(1)) if match else None


def item_seq(identifier: str) -> int | None:
    """解析本服务生成的记录 ID。"""
    match = ITEM_SEQ_RE.fullmatch(identifier)
    return int(match.group(1)) if match else None


def public_account(row: sqlite3.Row) -> dict[str, Any]:
    """只输出协议约定的五个账号字段。"""
    return {
        "id": account_id(int(row["seq"])),
        "username": str(row["username"]),
        "displayName": str(row["display_name"]),
        "role": str(row["role"]),
        "status": str(row["status"]),
    }


def public_item(row: sqlite3.Row) -> dict[str, Any]:
    """业务记录只输出 id 与金额。"""
    return {"id": item_id(int(row["seq"])), "value": int(row["value"])}


class Database:
    """数据库门面：负责建库与读写事务。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        """建立连接：行工厂、外键与等锁超时。"""
        conn = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    def init(self) -> None:
        """建表并设置 WAL；可重复调用。"""
        conn = self.connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """只读事务：同一请求内看到一致快照。"""
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """写事务：先拿写锁，异常整体回滚。"""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


class Store:
    """账号与菜品记录的持久化操作。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # 元数据与初始化
    # ------------------------------------------------------------------
    @staticmethod
    def _meta(conn: sqlite3.Connection, key: str) -> str | None:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    @staticmethod
    def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def initialized(self, conn: sqlite3.Connection) -> bool:
        """初始管理员是否已经持久化提交。"""
        return self._meta(conn, "initialized") == "1"

    def initial_admin_id(self, conn: sqlite3.Connection) -> str | None:
        """初始业务管理员的公开 ID。"""
        value = self._meta(conn, "initial_admin_seq")
        if not value:
            return None
        try:
            return account_id(int(value))
        except ValueError:
            return None

    def bootstrap(self, conn: sqlite3.Connection, username: str,
                  password: str) -> dict[str, Any]:
        """创建唯一初始管理员，并原子写入初始化标记。"""
        count = int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        if self.initialized(conn) or count > 0:
            raise ApiError(409, "ALREADY_INITIALIZED", "初始管理员已经创建")
        salt = new_salt()
        cursor = conn.execute(
            "INSERT INTO accounts "
            "(username, display_name, role, status, salt, password_hash, created_at) "
            "VALUES (?, ?, 'admin', 'active', ?, ?, ?)",
            (username, INITIAL_ADMIN_NAME, salt, hash_password(password, salt), now_text()),
        )
        seq = int(cursor.lastrowid)
        self._set_meta(conn, "initialized", "1")
        self._set_meta(conn, "initial_admin_seq", str(seq))
        return self.account_row(conn, seq)

    # ------------------------------------------------------------------
    # 账号
    # ------------------------------------------------------------------
    def account_row(self, conn: sqlite3.Connection, seq: int) -> dict[str, Any]:
        """按序号读取账号公开字段。"""
        row = conn.execute("SELECT * FROM accounts WHERE seq = ?", (seq,)).fetchone()
        if row is None:
            raise ApiError(404, "NOT_FOUND", "账号不存在")
        return public_account(row)

    def find_account(self, conn: sqlite3.Connection, seq: int) -> sqlite3.Row | None:
        """按序号读取原始行。"""
        return conn.execute("SELECT * FROM accounts WHERE seq = ?", (seq,)).fetchone()

    def register(self, conn: sqlite3.Connection, username: str, password: str,
                 display_name: str) -> dict[str, Any]:
        """注册默认角色为 customer 的启用账号。"""
        if not self.initialized(conn):
            raise ApiError(409, "NOT_INITIALIZED", "服务尚未完成初始化")
        exists = conn.execute(
            "SELECT 1 FROM accounts WHERE username = ?", (username,)
        ).fetchone()
        if exists is not None:
            raise ApiError(409, "USERNAME_TAKEN", "用户名已被占用")
        salt = new_salt()
        try:
            cursor = conn.execute(
                "INSERT INTO accounts "
                "(username, display_name, role, status, salt, password_hash, created_at) "
                "VALUES (?, ?, ?, 'active', ?, ?, ?)",
                (username, display_name, DEFAULT_ROLE, salt,
                 hash_password(password, salt), now_text()),
            )
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, "USERNAME_TAKEN", "用户名已被占用") from exc
        return self.account_row(conn, int(cursor.lastrowid))

    def login(self, conn: sqlite3.Connection, username: str,
              password: str) -> tuple[str, dict[str, Any]] | None:
        """校验凭据并签发独立令牌；失败时返回 None。"""
        row = conn.execute(
            "SELECT * FROM accounts WHERE username = ?", (username,)
        ).fetchone()
        if row is None or row["status"] != "active":
            return None
        if not verify_password(password, str(row["salt"]), str(row["password_hash"])):
            return None
        token = new_token()
        while True:
            try:
                conn.execute(
                    "INSERT INTO sessions (token, account_seq, created_at) VALUES (?, ?, ?)",
                    (token, int(row["seq"]), now_text()),
                )
                break
            except sqlite3.IntegrityError:
                token = new_token()
        return token, public_account(row)

    def authenticate(self, conn: sqlite3.Connection, token: str) -> dict[str, Any] | None:
        """按 Bearer 令牌读取账号；停用账号视为无效。"""
        row = conn.execute(
            "SELECT a.* FROM sessions s JOIN accounts a ON a.seq = s.account_seq "
            "WHERE s.token = ?",
            (token,),
        ).fetchone()
        if row is None or row["status"] != "active":
            return None
        return public_account(row)

    def logout(self, conn: sqlite3.Connection, token: str) -> None:
        """撤销单个令牌。"""
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    def list_accounts(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        """全部账号，按 ID 的 ASCII 字典序升序。"""
        rows = conn.execute("SELECT * FROM accounts ORDER BY seq").fetchall()
        return [public_account(row) for row in rows]

    def update_access(self, conn: sqlite3.Connection, target_id: str, role: str,
                      status: str) -> dict[str, Any] | None:
        """更新账号角色与状态；实际变化时撤销该账号全部令牌。"""
        seq = account_seq(target_id)
        if seq is None:
            return None
        row = self.find_account(conn, seq)
        if row is None:
            return None
        changed = str(row["role"]) != role or str(row["status"]) != status
        if changed:
            conn.execute(
                "UPDATE accounts SET role = ?, status = ? WHERE seq = ?",
                (role, status, seq),
            )
            conn.execute("DELETE FROM sessions WHERE account_seq = ?", (seq,))
            row = self.find_account(conn, seq)
        assert row is not None
        return public_account(row)

    # ------------------------------------------------------------------
    # 业务记录（food：菜品）
    # ------------------------------------------------------------------
    def create_item(self, conn: sqlite3.Connection, value: int) -> dict[str, Any]:
        """新增一条菜品记录，服务端补齐默认店铺、菜名与库存。"""
        cursor = conn.execute(
            "INSERT INTO items (value, shop_name, dish_name, stock, created_at) "
            "VALUES (?, ?, '菜品', ?, ?)",
            (value, DEFAULT_SHOP, DEFAULT_STOCK, now_text()),
        )
        seq = int(cursor.lastrowid)
        conn.execute("UPDATE items SET dish_name = ? WHERE seq = ?",
                     (f"菜品 {seq}", seq))
        return {"id": item_id(seq), "value": value}

    def list_items(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        """尚未删除的全部记录，顺序按创建顺序。"""
        rows = conn.execute("SELECT * FROM items ORDER BY seq").fetchall()
        return [public_item(row) for row in rows]

    def get_item(self, conn: sqlite3.Connection, identifier: str) -> dict[str, Any] | None:
        """按 ID 查询记录。"""
        seq = item_seq(identifier)
        if seq is None:
            return None
        row = conn.execute("SELECT * FROM items WHERE seq = ?", (seq,)).fetchone()
        return public_item(row) if row is not None else None

    def update_item(self, conn: sqlite3.Connection, identifier: str,
                    value: int) -> dict[str, Any] | None:
        """只更新金额，保留 ID 与内部菜品字段。"""
        seq = item_seq(identifier)
        if seq is None:
            return None
        cursor = conn.execute("UPDATE items SET value = ? WHERE seq = ?", (value, seq))
        if cursor.rowcount != 1:
            return None
        row = conn.execute("SELECT * FROM items WHERE seq = ?", (seq,)).fetchone()
        return public_item(row) if row is not None else None

    def delete_item(self, conn: sqlite3.Connection, identifier: str) -> bool:
        """删除记录；已删除的 ID 不会复用。"""
        seq = item_seq(identifier)
        if seq is None:
            return False
        cursor = conn.execute("DELETE FROM items WHERE seq = ?", (seq,))
        return cursor.rowcount == 1
