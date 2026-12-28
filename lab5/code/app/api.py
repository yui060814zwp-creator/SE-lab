"""公共 API 路由、鉴权、校验与响应。

协议来自实验五的 OpenAPI 约定（common-v1）。本项目选择 food（外卖点餐与配送），
支持 admin、customer、merchant、courier 四种角色；注册默认角色为 customer。
"""
from __future__ import annotations

import hmac
import json
import math
import re
import sqlite3
import sys
import urllib.parse
from dataclasses import dataclass, field

from app.errors import ApiError
from app.security import (
    validate_display_name,
    validate_password,
    validate_username,
)
from app.store import ROLES, Store

CONTRACT = "common-v1"
PROJECT = "food"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
LOGIN_CHALLENGE = 'CourseLogin realm="common-v1"'


@dataclass
class Response:
    """一次 HTTP 响应。"""

    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


def _json_response(payload: object, status: int = 200,
                   headers: dict[str, str] | None = None) -> Response:
    body = json.dumps(payload, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    result_headers = {"Content-Type": "application/json; charset=utf-8"}
    result_headers.update(headers or {})
    return Response(status, body, result_headers)


def _no_content() -> Response:
    return Response(204, b"", {})


class _DuplicateKey(ValueError):
    """JSON 对象中出现重复字段。"""


def _object_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey(key)
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(value)


class Api:
    """把 HTTP 请求映射到账号与业务记录操作。"""

    def __init__(self, store: Store, bootstrap_token: str | None) -> None:
        self.store = store
        self.bootstrap_token = bootstrap_token or ""

    # ------------------------------------------------------------------
    # 入口与错误处理
    # ------------------------------------------------------------------
    def handle(self, method: str, target: str,
               headers: dict[str, str], body: bytes) -> Response:
        """处理一次请求，业务异常统一转成 JSON 错误。"""
        try:
            return self._dispatch(method.upper(), target, headers, body)
        except ApiError as error:
            return _json_response(
                {"code": error.code, "message": error.message},
                error.status,
                error.headers,
            )
        except sqlite3.Error:
            return _json_response(
                {"code": "NOT_READY", "message": "存储暂时不可用，请稍后重试"},
                503,
            )
        except Exception:  # pylint: disable=broad-except - 兜底并记录
            print("unexpected API error", file=sys.stderr)
            return _json_response(
                {"code": "INTERNAL_ERROR", "message": "服务内部错误"}, 500
            )

    def _dispatch(self, method: str, target: str,
                  headers: dict[str, str], body: bytes) -> Response:
        split = urllib.parse.urlsplit(target)
        path = urllib.parse.unquote(split.path)
        pairs = urllib.parse.parse_qsl(split.query, keep_blank_values=True)

        if path == "/v1/ready":
            if method != "GET":
                raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 GET")
            self._check_query(pairs, set())
            return self._ready()

        if path == "/v1/bootstrap":
            if method != "POST":
                raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 POST")
            return self._bootstrap(headers, pairs, body)

        if path == "/v1/accounts":
            if method == "POST":
                return self._register(pairs, headers, body)
            if method == "GET":
                return self._list_accounts(headers, pairs)
            raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 GET 与 POST")

        if path == "/v1/auth/login":
            if method != "POST":
                raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 POST")
            return self._login(pairs, headers, body)

        if path == "/v1/auth/logout":
            if method != "POST":
                raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 POST")
            return self._logout(headers, pairs)

        if path == "/v1/me":
            if method != "GET":
                raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 GET")
            return self._me(headers, pairs)

        match = re.fullmatch(r"/v1/accounts/([^/]+)/access", path)
        if match is not None:
            if method != "PUT":
                raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 PUT")
            return self._update_access(match.group(1), headers, pairs, body)

        if path == "/v1/item":
            if method == "GET":
                return self._read_items(headers, pairs)
            if method == "POST":
                return self._create_item(headers, pairs, body)
            if method == "PATCH":
                return self._update_item(headers, pairs, body)
            if method == "DELETE":
                return self._delete_item(headers, pairs)
            raise ApiError(405, "METHOD_NOT_ALLOWED", "只支持 GET、POST、PATCH 与 DELETE")

        raise ApiError(404, "NOT_FOUND", "接口不存在")

    # ------------------------------------------------------------------
    # 认证、查询与 JSON 解析
    # ------------------------------------------------------------------
    @staticmethod
    def _bearer(headers: dict[str, str]) -> str | None:
        value = headers.get("authorization", "")
        parts = value.split()
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
            return None
        return parts[1]

    def _require_bootstrap(self, headers: dict[str, str]) -> None:
        token = self._bearer(headers)
        expected = self.bootstrap_token
        if not expected or not token:
            raise ApiError(401, "UNAUTHENTICATED", "缺少或错误的初始化令牌",
                           {"WWW-Authenticate": "Bearer"})
        try:
            same = hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))
        except UnicodeEncodeError:
            same = False
        if not same:
            raise ApiError(401, "UNAUTHENTICATED", "缺少或错误的初始化令牌",
                           {"WWW-Authenticate": "Bearer"})

    def _authenticate(self, conn: sqlite3.Connection,
                      headers: dict[str, str]) -> dict[str, object]:
        token = self._bearer(headers)
        if not token:
            raise ApiError(401, "UNAUTHENTICATED", "缺少登录令牌",
                           {"WWW-Authenticate": "Bearer"})
        account = self.store.authenticate(conn, token)
        if account is None:
            raise ApiError(401, "UNAUTHENTICATED", "登录令牌无效或已失效",
                           {"WWW-Authenticate": "Bearer"})
        return account

    @staticmethod
    def _require_admin(account: dict[str, object]) -> None:
        if account["role"] != "admin":
            raise ApiError(403, "FORBIDDEN", "需要业务管理员权限")

    @staticmethod
    def _check_query(pairs: list[tuple[str, str]], allowed: set[str],
                     required: tuple[str, ...] = ()) -> dict[str, str]:
        """只允许列出的查询参数；重复、未知与空 id 均返回 422。"""
        result: dict[str, str] = {}
        for key, value in pairs:
            if key not in allowed or key in result:
                raise ApiError(422, "INVALID_REQUEST", "查询参数不符合接口约定")
            result[key] = value
        for key in required:
            if key not in result:
                raise ApiError(422, "INVALID_REQUEST", f"缺少查询参数 {key}")
        if "id" in result and result["id"] == "":
            raise ApiError(422, "INVALID_REQUEST", "id 不能为空")
        return result

    @staticmethod
    def _json_body(headers: dict[str, str], body: bytes) -> dict[str, object]:
        """要求 UTF-8 application/json，拒绝重复字段与非法 JSON。"""
        content_type = headers.get("content-type", "")
        media = content_type.split(";", 1)[0].strip().lower()
        if media != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "正文须为 application/json")
        for part in content_type.split(";")[1:]:
            if "=" in part:
                key, value = part.split("=", 1)
                if key.strip().lower() == "charset":
                    charset = value.strip().strip('"').lower()
                    if charset not in ("utf-8", "utf8"):
                        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "正文须为 UTF-8")
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError(400, "INVALID_JSON", "正文不是有效的 UTF-8") from exc
        try:
            data = json.loads(text, object_pairs_hook=_object_hook,
                              parse_constant=_reject_constant)
        except (ValueError, RecursionError) as exc:
            raise ApiError(400, "INVALID_JSON", "正文不是有效的 JSON") from exc
        if not isinstance(data, dict):
            raise ApiError(422, "INVALID_REQUEST", "正文须为 JSON 对象")
        return data

    @staticmethod
    def _account_fields(data: dict[str, object], allowed: set[str],
                        required: tuple[str, ...]) -> None:
        if any(key not in allowed for key in data):
            raise ApiError(422, "INVALID_REQUEST", "包含未声明的字段")
        for key in required:
            if key not in data:
                raise ApiError(422, "INVALID_REQUEST", f"缺少字段 {key}")

    # ------------------------------------------------------------------
    # 字段校验
    # ------------------------------------------------------------------
    def _login_fields(self, data: dict[str, object]) -> tuple[str, str]:
        self._account_fields(data, {"username", "password"}, ("username", "password"))
        return (validate_username(data["username"]),
                validate_password(data["password"]))

    def _register_fields(self, data: dict[str, object]) -> tuple[str, str, str]:
        self._account_fields(data, {"username", "password", "displayName"},
                             ("username", "password"))
        username = validate_username(data["username"])
        password = validate_password(data["password"])
        if "displayName" in data:
            display = validate_display_name(data["displayName"])
        else:
            display = username
        return username, password, display

    @staticmethod
    def _access_fields(data: dict[str, object]) -> tuple[str, str]:
        if any(key not in {"role", "status"} for key in data):
            raise ApiError(422, "INVALID_REQUEST", "包含未声明的字段")
        if "role" not in data or "status" not in data:
            raise ApiError(422, "INVALID_REQUEST", "需要同时提交 role 与 status")
        role = data["role"]
        status = data["status"]
        if not isinstance(role, str) or role not in ROLES:
            raise ApiError(422, "INVALID_REQUEST", "角色不在当前项目支持范围内")
        if status not in ("active", "disabled"):
            raise ApiError(422, "INVALID_REQUEST", "状态只能是 active 或 disabled")
        return role, status

    @staticmethod
    def _item_value(data: dict[str, object]) -> int:
        if "value" not in data:
            raise ApiError(422, "INVALID_REQUEST", "缺少字段 value")
        value = data["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ApiError(422, "INVALID_REQUEST", "value 须为 0～1000000 的整数金额")
        if isinstance(value, float):
            if not math.isfinite(value) or value != int(value):
                raise ApiError(422, "INVALID_REQUEST", "value 须为 0～1000000 的整数金额")
        amount = int(value)
        if amount < 0 or amount > 1_000_000:
            raise ApiError(422, "INVALID_REQUEST", "value 须为 0～1000000 的整数金额")
        return amount

    @staticmethod
    def _check_id(identifier: str) -> str:
        if not ID_RE.fullmatch(identifier):
            raise ApiError(422, "INVALID_REQUEST", "资源 ID 格式不正确")
        return identifier

    # ------------------------------------------------------------------
    # 账号相关操作
    # ------------------------------------------------------------------
    def _ready(self) -> Response:
        with self.store.db.read() as conn:
            initialized = self.store.initialized(conn)
        return _json_response({
            "ready": True,
            "contract": CONTRACT,
            "project": PROJECT,
            "initialized": initialized,
        })

    def _bootstrap(self, headers: dict[str, str],
                   pairs: list[tuple[str, str]], body: bytes) -> Response:
        self._require_bootstrap(headers)
        self._check_query(pairs, set())
        data = self._json_body(headers, body)
        username, password = self._login_fields(data)
        with self.store.db.write() as conn:
            account = self.store.bootstrap(conn, username, password)
        return _json_response(account, 201)

    def _register(self, pairs: list[tuple[str, str]],
                  headers: dict[str, str], body: bytes) -> Response:
        self._check_query(pairs, set())
        data = self._json_body(headers, body)
        username, password, display = self._register_fields(data)
        with self.store.db.write() as conn:
            account = self.store.register(conn, username, password, display)
        return _json_response(account, 201)

    def _login(self, pairs: list[tuple[str, str]],
               headers: dict[str, str], body: bytes) -> Response:
        self._check_query(pairs, set())
        data = self._json_body(headers, body)
        username, password = self._login_fields(data)
        with self.store.db.write() as conn:
            result = self.store.login(conn, username, password)
        if result is None:
            raise ApiError(401, "INVALID_CREDENTIALS", "用户名或密码不正确",
                           {"WWW-Authenticate": LOGIN_CHALLENGE})
        token, account = result
        return _json_response({
            "accessToken": token,
            "tokenType": "Bearer",
            "user": account,
        })

    def _logout(self, headers: dict[str, str],
                pairs: list[tuple[str, str]]) -> Response:
        with self.store.db.write() as conn:
            self._authenticate(conn, headers)
            self._check_query(pairs, set())
            token = self._bearer(headers)
            assert token is not None
            self.store.logout(conn, token)
        return _no_content()

    def _me(self, headers: dict[str, str],
            pairs: list[tuple[str, str]]) -> Response:
        with self.store.db.read() as conn:
            account = self._authenticate(conn, headers)
            self._check_query(pairs, set())
        return _json_response(account)

    def _list_accounts(self, headers: dict[str, str],
                       pairs: list[tuple[str, str]]) -> Response:
        with self.store.db.read() as conn:
            account = self._authenticate(conn, headers)
            self._require_admin(account)
            self._check_query(pairs, set())
            items = self.store.list_accounts(conn)
        return _json_response({"items": items})

    def _update_access(self, target_id: str, headers: dict[str, str],
                       pairs: list[tuple[str, str]], body: bytes) -> Response:
        with self.store.db.write() as conn:
            caller = self._authenticate(conn, headers)
            self._require_admin(caller)
            self._check_query(pairs, set())
            self._check_id(target_id)
            if target_id == caller["id"] or target_id == self.store.initial_admin_id(conn):
                raise ApiError(403, "FORBIDDEN", "不能修改本人或初始业务管理员")
            data = self._json_body(headers, body)
            role, status = self._access_fields(data)
            account = self.store.update_access(conn, target_id, role, status)
            if account is None:
                raise ApiError(404, "NOT_FOUND", "账号不存在")
        return _json_response(account)

    # ------------------------------------------------------------------
    # 业务记录（food：菜品）
    # ------------------------------------------------------------------
    def _read_items(self, headers: dict[str, str],
                    pairs: list[tuple[str, str]]) -> Response:
        with self.store.db.read() as conn:
            self._authenticate(conn, headers)
            query = self._check_query(pairs, {"id"})
            if "id" in query:
                identifier = self._check_id(query["id"])
                item = self.store.get_item(conn, identifier)
                if item is None:
                    raise ApiError(404, "NOT_FOUND", "业务记录不存在")
                return _json_response(item)
            return _json_response({"items": self.store.list_items(conn)})

    def _create_item(self, headers: dict[str, str],
                     pairs: list[tuple[str, str]], body: bytes) -> Response:
        with self.store.db.write() as conn:
            account = self._authenticate(conn, headers)
            self._require_admin(account)
            self._check_query(pairs, set())
            data = self._json_body(headers, body)
            value = self._item_value(data)
            item = self.store.create_item(conn, value)
        return _json_response({"id": item["id"]}, 201)

    def _update_item(self, headers: dict[str, str],
                     pairs: list[tuple[str, str]], body: bytes) -> Response:
        with self.store.db.write() as conn:
            account = self._authenticate(conn, headers)
            self._require_admin(account)
            query = self._check_query(pairs, {"id"}, ("id",))
            identifier = self._check_id(query["id"])
            data = self._json_body(headers, body)
            value = self._item_value(data)
            item = self.store.update_item(conn, identifier, value)
            if item is None:
                raise ApiError(404, "NOT_FOUND", "业务记录不存在")
        return _json_response(item)

    def _delete_item(self, headers: dict[str, str],
                     pairs: list[tuple[str, str]]) -> Response:
        with self.store.db.write() as conn:
            account = self._authenticate(conn, headers)
            self._require_admin(account)
            query = self._check_query(pairs, {"id"}, ("id",))
            identifier = self._check_id(query["id"])
            if not self.store.delete_item(conn, identifier):
                raise ApiError(404, "NOT_FOUND", "业务记录不存在")
        return _no_content()
