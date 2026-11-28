"""全局配置：数据库、支付渠道、超时阈值与分页常量。

超时阈值做成配置项而不是常量，一是为了让实验二的"3 分钟提醒、5 分钟自动取消"
能被测试在毫秒级触达，二是 REQ-024 要求支付渠道可配置切换。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _env_int(name: str, default: int) -> int:
    """读取整型环境变量，非法值回退默认值。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """运行期配置。"""

    db_path: str = str(BASE_DIR / "data" / "campus_bite.db")
    host: str = "127.0.0.1"
    port: int = 8000
    # 支付渠道：sandbox（默认）或 wechat，切换只改这里（REQ-024）
    pay_channel: str = os.environ.get("CAMPUS_BITE_PAY_CHANNEL", "sandbox")
    pay_secret: str = os.environ.get("CAMPUS_BITE_PAY_SECRET", "sandbox-secret-2026")
    token_secret: str = os.environ.get("CAMPUS_BITE_TOKEN_SECRET", "token-secret-2026")
    token_ttl_seconds: int = 7 * 24 * 3600
    # 订单与配送的时间阈值
    pay_timeout_seconds: int = _env_int("CAMPUS_BITE_PAY_TIMEOUT", 15 * 60)
    accept_remind_seconds: int = _env_int("CAMPUS_BITE_ACCEPT_REMIND", 3 * 60)
    accept_timeout_seconds: int = _env_int("CAMPUS_BITE_ACCEPT_TIMEOUT", 5 * 60)
    pick_timeout_seconds: int = _env_int("CAMPUS_BITE_PICK_TIMEOUT", 10 * 60)
    idempotency_ttl_seconds: int = 30 * 60
    # 业务约束
    delivery_fee_cents: int = 300
    start_price_cents: int = 1500
    max_addresses: int = 10
    page_size: int = 20
    log_page_size: int = 50
    query_max_days: int = 90
    retention_days: int = 180
    login_max_fails: int = 5
    login_lock_seconds: int = 10 * 60
    data_cutoff_minutes: int = 60
    extras: dict = field(default_factory=dict)
