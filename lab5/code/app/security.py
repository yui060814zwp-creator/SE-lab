"""账号字段校验、密码哈希与会话令牌。

账号规则与实验三/四保持一致：用户名是 3～32 位 ASCII 小写标识，密码按 Unicode
标量计数 8～128 位，使用 PBKDF2-HMAC-SHA256 加盐保存。本模块不依赖第三方库。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from app.errors import ApiError

USERNAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,31}$")
PBKDF2_ROUNDS = 120_000
SALT_BYTES = 16


def _has_surrogate(value: str) -> bool:
    """JSON 中可能存在孤立代理项，它不是 Unicode 标量。"""
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def validate_username(value: object) -> str:
    """校验用户名并返回原值。"""
    if not isinstance(value, str) or not USERNAME_RE.fullmatch(value):
        raise ApiError(422, "INVALID_REQUEST",
                       "用户名须为 3～32 位小写字母、数字、点、下划线或连字符，且以字母开头")
    return value


def validate_password(value: object) -> str:
    """密码按 Unicode 标量计数，长度 8～128，按原值保存哈希。"""
    if not isinstance(value, str) or not 8 <= len(value) <= 128 or _has_surrogate(value):
        raise ApiError(422, "INVALID_REQUEST", "密码须为 8～128 个 Unicode 字符")
    return value


def validate_display_name(value: object) -> str:
    """显示名 1～80 个标量，至少一个非半角空格，禁止 ASCII 控制字符。"""
    valid = (
        isinstance(value, str)
        and 1 <= len(value) <= 80
        and not _has_surrogate(value)
        and value.strip(" ") != ""
        and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    )
    if not valid:
        raise ApiError(422, "INVALID_REQUEST",
                       "显示名须为 1～80 个字符，不能全为空格，且不能包含控制字符")
    return value


def new_salt() -> str:
    """生成随机盐的十六进制文本。"""
    return secrets.token_hex(SALT_BYTES)


def hash_password(password: str, salt: str) -> str:
    """PBKDF2-HMAC-SHA256 加盐哈希。"""
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS
    )
    return digest.hex()


def verify_password(password: str, salt: str, expected: str) -> bool:
    """常量时间比较密码摘要。"""
    try:
        actual = hash_password(password, salt)
    except (ValueError, UnicodeError):
        return False
    return hmac.compare_digest(actual, expected)


def new_token() -> str:
    """生成 43 位 URL 安全的登录令牌。"""
    return secrets.token_urlsafe(32)
