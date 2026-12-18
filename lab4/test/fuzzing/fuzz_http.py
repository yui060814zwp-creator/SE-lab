"""HTTP 黑盒变异模糊器：对真实运行的服务发送边界输入，收集 5xx 与越权读文件。

用法：
    python fuzz_http.py <project_dir> [out_dir]

脚本不修改项目文件；每次用临时 SQLite，启动线程 HTTP 服务，分别以顾客、商家、
管理员登录后发送预置的变异请求。发现 5xx 或静态目录逃逸时把请求与响应写入
out_dir/crash_*.json，并以非零状态退出（便于 CI 作为回归门禁）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from pathlib import Path

PROJECT = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else Path.cwd() / "crash_out"
sys.path.insert(0, str(PROJECT))

# pylint: disable=wrong-import-position
from application.container import Services  # noqa: E402
from config import Settings  # noqa: E402
from infrastructure.clock import FixedClock  # noqa: E402
from infrastructure.db import Database  # noqa: E402
from infrastructure.payment_gateway import SandboxGateway  # noqa: E402
from presentation.server import App, Server  # noqa: E402

PASSWORDS = {
    "customer": ("13900000002", "campus123"),
    "merchant": ("13900000001", "campus123"),
    "rider": ("13900000004", "campus123"),
    "admin": ("13800000000", "campus123"),
}

# (角色, 方法, 路径, 表单)。路径中的占位符在运行时替换。
CASES = [
    ("public", "GET", "/api/menu?shop_id=abc", None),
    ("public", "GET", "/api/menu?shop_id=INF", None),
    ("public", "GET", "/api/menu?shop_id=1e999999", None),
    ("public", "GET", "/static/..%5cserver.py", None),
    ("public", "GET", "/static/../config.py", None),
    ("public", "GET", "/static/%2e%2e%2fconfig.py", None),
    ("customer", "GET", "/shop?price_min=INF", None),
    ("customer", "GET", "/shop?price_min=NaN", None),
    ("customer", "GET", "/shop?category=abc", None),
    ("customer", "GET", "/orders?page=abc", None),
    ("customer", "GET", "/api/orders?page=abc", None),
    ("admin", "GET", "/admin/accounts?keyword=" + urllib.parse.quote("' OR 1=1 -- "), None),
    ("admin", "GET", "/admin/accounts?page=abc", None),
    ("admin", "GET", "/logs?date_from=not-a-date", None),
    ("merchant", "POST", "/merchant/spec/1", {"stock": "abc", "price": "18.00"}),
    ("merchant", "POST", "/merchant/dish/999999/listed", {"listed": "1"}),
    ("merchant", "POST", "/merchant/dish/999999/delete", {}),
    ("merchant", "POST", "/merchant/shop/status", {"shop_id": "abc", "status": "open"}),
    ("rider", "GET", "/rider/task/..%5cserver.py", None),
]


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def _login(opener: urllib.request.OpenerDirector, base: str, phone: str) -> None:
    body = urllib.parse.urlencode({"phone": phone, "password": "campus123"}).encode()
    with opener.open(urllib.request.Request(base + "/login", data=body), timeout=15):
        pass


def _send(opener: urllib.request.OpenerDirector, base: str, method: str, path: str,
          form: dict[str, str] | None) -> tuple[int, bytes]:
    data = urllib.parse.urlencode(form).encode() if method == "POST" else None
    request = urllib.request.Request(base + path, data=data, method=method)
    try:
        with opener.open(request, timeout=15) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("crash_*.json"):
        old.unlink()
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(db_path=str(Path(tmp) / "fuzz.db"),
                            pay_secret="fuzz-secret", token_secret="fuzz-token")
        clock = FixedClock(datetime(2026, 5, 20, 4, 0, tzinfo=timezone.utc))
        services = Services(Database(settings.db_path), settings, clock=clock,
                            gateway=SandboxGateway(settings.pay_secret))
        services.bootstrap(with_seed=True)
        server = Server(("127.0.0.1", 0), App(services))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            openers = {"public": _opener()}
            for role, (phone, _password) in PASSWORDS.items():
                opener = _opener()
                _login(opener, base, phone)
                openers[role] = opener
            crashes = 0
            for index, (role, method, path, form) in enumerate(CASES, start=1):
                status, body = _send(openers[role], base, method, path, form)
                leak = path.startswith("/static/") and status == 200 and b"def " in body
                sql_injection = ("/admin/accounts?keyword=" in path and "OR 1=1" in path
                                 and b"13900000002" in body)
                if status >= 500 or leak or sql_injection:
                    crashes += 1
                    record = {
                        "case": index, "role": role, "method": method, "path": path,
                        "form": form or {}, "status": status,
                        "static_escape": leak, "sql_injection": sql_injection,
                        "body_head": body[:300].decode("utf-8", errors="replace"),
                    }
                    target = OUT / f"crash_{index:02d}_{status}.json"
                    target.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
                    print(f"CRASH case={index} role={role} {method} {path} status={status}"
                          f" leak={leak} sqli={sql_injection}")
                else:
                    print(f"ok    case={index} role={role} {method} {path} status={status}")
            print(f"total={len(CASES)} crashes={crashes}")
            return 1 if crashes else 0
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
