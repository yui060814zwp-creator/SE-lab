"""M1 账号与权限：注册、登录、会话、停用与强制下线。

REQ-001 的异常处理在这里：手机号唯一、连续 5 次失败锁定 10 分钟、
停用账号登录失败且不泄露原因。管理员账号不允许自助注册（预置）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from application.base import BaseService
from domain.enums import ROLE_LABELS, LogType, Role
from domain.errors import Conflict, NotFound, Unauthorized, ValidationError
from domain.models import Account
from infrastructure import repositories as repo
from infrastructure.clock import local_text, parse_db, to_db
from infrastructure.security import (
    hash_password,
    new_salt,
    new_token,
    validate_phone,
    verify_password,
)

SELF_REGISTER_ROLES = (Role.CUSTOMER, Role.MERCHANT, Role.RIDER)


@dataclass
class LoginResult:
    """登录成功后返回账号与令牌。"""

    account: Account
    token: str
    expires_at: str


class AccountService(BaseService):
    """账号服务。"""

    def register(self, conn: sqlite3.Connection, *, phone: str, password: str,
                 role: str, name: str = "") -> Account:
        """注册：四类角色可自助注册，管理员由平台预置。"""
        phone = validate_phone(phone)
        if str(role) not in {str(item) for item in SELF_REGISTER_ROLES}:
            raise ValidationError("管理员账号由平台预置，不开放自助注册")
        if repo.account_by_phone(conn, phone) is not None:
            raise Conflict("该手机号已注册，请直接登录或找回密码")
        salt = new_salt()
        account_id = repo.insert(
            conn,
            "accounts",
            {
                "phone": phone,
                "name": (name or f"{ROLE_LABELS[str(role)]}用户").strip()[:20],
                "role": str(role),
                "salt": salt,
                "password_hash": hash_password(password, salt),
                "status": "active",
                "failed_attempts": 0,
                "locked_until": None,
                "token_version": 1,
                "created_at": to_db(self.clock.now()),
            },
        )
        return Account.from_row(repo.account_by_id(conn, account_id))

    def login(self, conn: sqlite3.Connection, *, phone: str, password: str,
              ip: str = "") -> LoginResult:
        """登录：校验锁定、密码、账号状态，成功后签发 7 天令牌。"""
        phone = validate_phone(phone)
        row = repo.account_by_phone(conn, phone)
        if row is None:
            raise Unauthorized("手机号或密码不正确")
        account = Account.from_row(row)
        now = self.clock.now()
        locked_until = parse_db(account.locked_until)
        if locked_until and now < locked_until:
            raise Unauthorized(f"错误次数过多，账号锁定至 {local_text(account.locked_until)}")
        if not account.is_active:
            raise Unauthorized("账号已被停用，请联系平台管理员")
        if not verify_password(password, account.salt, account.password_hash):
            self._on_login_failed(conn, account)
            raise Unauthorized("手机号或密码不正确")
        repo.update(conn, "accounts", account.id,
                    {"failed_attempts": 0, "locked_until": None})
        token = self._open_session(conn, account)
        self.services.audit.record(
            conn, actor_id=account.id, actor_role=account.role, log_type=LogType.LOGIN,
            target_type="account", target_no=account.phone,
            after={"result": "success"}, ip=ip,
        )
        expires_at = to_db(now + timedelta(seconds=self.settings.token_ttl_seconds))
        return LoginResult(account=account, token=token, expires_at=expires_at)

    def _on_login_failed(self, conn: sqlite3.Connection, account: Account) -> None:
        """失败计数：达到 5 次锁 10 分钟，并清零计数避免无限延长锁定。"""
        attempts = account.failed_attempts + 1
        if attempts >= self.settings.login_max_fails:
            locked = self.clock.now() + timedelta(seconds=self.settings.login_lock_seconds)
            repo.update(conn, "accounts", account.id,
                        {"failed_attempts": 0, "locked_until": to_db(locked)})
            return
        repo.update(conn, "accounts", account.id, {"failed_attempts": attempts})

    def _open_session(self, conn: sqlite3.Connection, account: Account) -> str:
        """建会话，同时清理该账号的过期会话。"""
        now = self.clock.now()
        for row in repo.sessions_of_account(conn, account.id):
            expires = parse_db(row["expires_at"])
            if expires is None or expires <= now:
                conn.execute("DELETE FROM sessions WHERE token = ?", (row["token"],))
        token = new_token()
        repo.insert(
            conn,
            "sessions",
            {
                "token": token,
                "account_id": account.id,
                "expires_at": to_db(now + timedelta(seconds=self.settings.token_ttl_seconds)),
                "created_at": to_db(now),
            },
        )
        return token

    def authenticate(self, conn: sqlite3.Connection, token: str | None) -> Account:
        """按令牌取当前账号；过期、停用、伪造一律 401。"""
        if not token:
            raise Unauthorized("请先登录")
        row = repo.session_by_token(conn, token)
        if row is None:
            raise Unauthorized("登录已失效，请重新登录")
        expires = parse_db(row["expires_at"])
        if expires is None or expires <= self.clock.now():
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            raise Unauthorized("登录已过期，请重新登录")
        account_row = repo.account_by_id(conn, int(row["account_id"]))
        if account_row is None:
            raise Unauthorized("登录已失效，请重新登录")
        account = Account.from_row(account_row)
        if not account.is_active:
            raise Unauthorized("账号已被停用")
        return account

    def logout(self, conn: sqlite3.Connection, token: str) -> None:
        """退出登录：删除服务端会话。"""
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    def force_logout(self, conn: sqlite3.Connection, account_id: int) -> int:
        """强制下线：凭证泄露时使已签发令牌立即失效（REQ-017）。"""
        return conn.execute("DELETE FROM sessions WHERE account_id = ?", (account_id,)).rowcount

    def set_status(self, conn: sqlite3.Connection, admin: Account, account_id: int,
                   status: str, ip: str = "") -> None:
        """平台停用／启用账号，只允许管理员操作。"""
        if admin.role != Role.ADMIN:
            self.services.audit.record_denied(conn, admin, action="disable_account",
                                              target_no=str(account_id), ip=ip)
            raise ValidationError("只有平台管理员可以停用账号")
        if status not in {"active", "disabled"}:
            raise ValidationError("账号状态只能为 active 或 disabled")
        row = repo.account_by_id(conn, account_id)
        if row is None:
            raise NotFound("账号不存在")
        before = Account.from_row(row)
        repo.update(conn, "accounts", account_id, {"status": status})
        if status == "disabled":
            self.force_logout(conn, account_id)
        self.services.audit.record(
            conn, actor_id=admin.id, actor_role=admin.role,
            log_type=LogType.ACCOUNT_DISABLE, target_type="account",
            target_no=before.phone,
            before={"status": before.status}, after={"status": status}, ip=ip,
        )
        self.services.notify.safe_push(
            conn, account_id, "账号状态变更",
            f"您的账号已被平台{'停用' if status == 'disabled' else '启用'}。",
        )
