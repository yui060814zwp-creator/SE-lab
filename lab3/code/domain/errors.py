"""统一错误码与异常。

对外语义固定为 REQ-002 与 REQ-012 约定的四种：
403 越权、404 不存在（不区分"无权限"）、409 状态冲突、422 输入非法。
错误信息只写业务语义，不含 SQL、堆栈与内部路径（REQ-017）。
"""

from __future__ import annotations


class AppError(Exception):
    """所有业务异常的基类，携带 HTTP 状态码与机器可读错误码。"""

    status = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None,
                 status: int | None = None, detail: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        self.detail = detail or {}

    def to_dict(self) -> dict:
        """转成接口返回体。"""
        body = {"ok": False, "code": self.code, "message": self.message}
        if self.detail:
            body["detail"] = self.detail
        return body


class ValidationError(AppError):
    """输入不合法：字段缺失、格式错误、金额越界等。"""

    status = 422
    code = "invalid_input"


class Unauthorized(AppError):
    """未登录或凭证失效。"""

    status = 401
    code = "unauthorized"


class Forbidden(AppError):
    """越权：角色不符或数据归属不符（REQ-002）。"""

    status = 403
    code = "forbidden"


class NotFound(AppError):
    """对象不存在，或不属于当前用户可见范围。"""

    status = 404
    code = "not_found"


class Conflict(AppError):
    """状态冲突：并发先到者已改写状态、幂等键内容已变化等。"""

    status = 409
    code = "conflict"


class IllegalTransition(Conflict):
    """REQ-021：未定义的状态转换或终态再变更。"""

    code = "illegal_transition"


class PaymentError(AppError):
    """支付与退款通道异常：验签失败、金额不一致、回执失败。"""

    status = 409
    code = "payment_error"
