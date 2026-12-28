"""统一错误类型：HTTP 状态码、机器可读 code 与可选响应头。"""
from __future__ import annotations


class ApiError(Exception):
    """可直接转换为 JSON 错误响应的业务异常。"""

    def __init__(self, status: int, code: str, message: str,
                 headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}
