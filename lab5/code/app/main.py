"""实验五 HTTP 服务入口：监听 0.0.0.0:8080，数据写入 /data。

启动时初始化 SQLite 结构，空库只建表；初始管理员由携带 COURSE_BOOTSTRAP_TOKEN
的 POST /v1/bootstrap 创建。容器内以 `python -m app.main` 启动。
"""
from __future__ import annotations

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.api import Api, Response
from app.store import Database, Store


class Handler(BaseHTTPRequestHandler):
    """把标准库 HTTP 请求交给 Api，并完整写出响应。"""

    protocol_version = "HTTP/1.1"
    server_version = "CampusBiteLab5/1.0"
    server: "ApiServer"

    def _handle(self, method: str) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        headers = {key.lower(): value for key, value in self.headers.items()}
        response: Response = self.server.api.handle(method, self.path, headers, body)
        self.send_response(response.status)
        for key, value in response.headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        if response.body:
            self.wfile.write(response.body)

    def do_GET(self) -> None:  # noqa: N802 - http.server 约定的方法名
        """处理 GET。"""
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        """处理 POST。"""
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        """处理 PUT。"""
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        """处理 PATCH。"""
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        """处理 DELETE。"""
        self._handle("DELETE")

    def log_message(self, format: str, *args: object) -> None:  # pylint: disable=redefined-builtin
        """静音访问日志，避免容器日志被逐请求刷屏。"""
        return


class ApiServer(ThreadingHTTPServer):
    """带 Api 引用的多线程 HTTP 服务器。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], api: Api) -> None:
        super().__init__(address, Handler)
        self.api = api


def build_server(db_path: str | Path, bootstrap_token: str | None,
                 host: str = "0.0.0.0", port: int = 8080) -> ApiServer:
    """初始化存储并构造服务，便于本地测试复用。"""
    db = Database(db_path)
    db.init()
    store = Store(db)
    api = Api(store, bootstrap_token)
    return ApiServer((host, port), api)


def main() -> None:
    """按环境变量启动服务。"""
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    server = build_server(
        data_dir / "app.db",
        os.environ.get("COURSE_BOOTSTRAP_TOKEN"),
        host=host,
        port=port,
    )
    print(f"校园食刻 API 已启动：http://{host}:{port}，数据目录 {data_dir}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
