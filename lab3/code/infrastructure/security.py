"""账号安全：手机号校验、加盐慢哈希、会话令牌。

REQ-017 要求密码加盐哈希。标准做法是 bcrypt 或 Argon2，本实现不引第三方依赖，
改用标准库 hashlib.pbkdf2_hmac（SHA-256、12 万次迭代、16 字节随机盐），
与前者同属"加盐慢哈希"，差别写进实验报告的偏离说明。
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import re
import secrets

from domain.errors import ValidationError

PHONE_PATTERN = re.compile(r"^1[3-9]\d{9}$")
PBKDF2_ROUNDS = 120_000
SALT_BYTES = 16


def validate_phone(phone: str) -> str:
    """校验 11 位大陆手机号（REQ-020 异常情况 3）。"""
    cleaned = (phone or "").strip()
    if not PHONE_PATTERN.match(cleaned):
        raise ValidationError("手机号格式不正确，应为 11 位大陆手机号")
    return cleaned


def new_salt() -> str:
    """生成随机盐。"""
    return secrets.token_hex(SALT_BYTES)


def hash_password(password: str, salt: str) -> str:
    """PBKDF2-HMAC-SHA256 加盐哈希，返回十六进制摘要。"""
    if len(password) < 6:
        raise ValidationError("密码至少 6 位")
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS
    )
    return digest.hex()


def verify_password(password: str, salt: str, expected: str) -> bool:
    """常量时间比较密码摘要。"""
    try:
        actual = hash_password(password, salt)
    except ValidationError:
        return False
    return hmac.compare_digest(actual, expected)


def new_token() -> str:
    """生成会话令牌。"""
    return secrets.token_urlsafe(32)


def new_order_no(prefix: str = "CB") -> str:
    """生成业务单号：前缀 + 日期时间 + 4 位随机数（唯一约束兜底重试）。"""
    stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    return f"{prefix}{stamp}{secrets.randbelow(10_000):04d}"
