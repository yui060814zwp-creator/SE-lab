#!/usr/bin/env python3
"""在 GitHub Actions 的真实 Docker 引擎上验证实验五镜像与数据卷持久化。

脚本只打印测试步骤与状态，不打印初始化令牌、密码或访问令牌。凭据在运行时随机生成。
"""
from __future__ import annotations

import http.client
import json
import secrets
import subprocess
import sys
import time

CONTAINER = "lab5-smoke"
VOLUME = "lab5-smoke-data"
IMAGE = "lab5:test"
PORT = 8080
HOST = "127.0.0.1"


def docker(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    """执行 docker 命令；失败时输出命令结果。"""
    result = subprocess.run(
        ["docker", *args], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    if check and result.returncode != 0:
        print(result.stdout)
        raise SystemExit(f"docker {' '.join(args[:3])} failed")
    return result


def call(method: str, path: str, body: dict | None = None,
         token: str | None = None) -> tuple[int, dict | None]:
    """调用容器公开的 HTTP 接口。"""
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    connection = http.client.HTTPConnection(HOST, PORT, timeout=10)
    connection.request(method, path, body=payload, headers=headers)
    response = connection.getresponse()
    raw = response.read()
    connection.close()
    data = json.loads(raw.decode("utf-8")) if raw else None
    return response.status, data


def expect(status: int, data: dict | None, expected: int, label: str,
           code: str | None = None) -> dict | None:
    """核对状态码与错误码。"""
    if status != expected or (code is not None and (data or {}).get("code") != code):
        raise SystemExit(f"{label}: expected {expected}/{code}, got {status}/{data}")
    print(f"PASS  {label}: HTTP {status}")
    return data


def wait_ready(timeout: int = 60) -> bool:
    """轮询就绪接口，返回 initialized。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, data = call("GET", "/v1/ready")
            if status == 200 and isinstance(data, dict):
                print(f"PASS  GET /v1/ready: {json.dumps(data, ensure_ascii=False)}")
                return bool(data.get("initialized"))
        except OSError:
            pass
        time.sleep(1)
    logs = docker(["logs", CONTAINER], check=False).stdout
    print(logs)
    raise SystemExit("container did not become ready")


def start_container(token: str) -> None:
    """创建容器并等待就绪。"""
    docker(["run", "-d", "--name", CONTAINER,
            "-p", f"127.0.0.1:{PORT}:8080",
            "--mount", f"source={VOLUME},target=/data",
            "-e", f"COURSE_BOOTSTRAP_TOKEN={token}", IMAGE])
    print("PASS  docker run: 容器已启动")


def main() -> int:
    token = secrets.token_urlsafe(32)
    admin_password = "Admin#" + secrets.token_urlsafe(16)
    member_password = "Member#" + secrets.token_urlsafe(16)
    admin_username = "course_admin"
    member_username = "lab_member"

    docker(["rm", "-f", CONTAINER], check=False)
    docker(["volume", "rm", "-f", VOLUME], check=False)
    docker(["volume", "create", VOLUME])
    # 命名卷根目录默认可能是 root 所有；与离线评测器一样先放开 /data 权限。
    docker(["run", "--rm", "--user", "0", "--entrypoint", "/bin/chmod",
            "-v", f"{VOLUME}:/data", IMAGE, "1777", "/data"])
    print("PASS  volume: 已创建并设置 /data 可写")

    try:
        start_container(token)
        if wait_ready():
            raise SystemExit("fresh volume must report initialized=false")

        status, data = call("POST", "/v1/bootstrap",
                            {"username": admin_username, "password": admin_password},
                            token=token)
        expect(status, data, 201, "POST /v1/bootstrap", None)
        admin_id = data["id"]
        if data.get("displayName") != "课程业务管理员" or data.get("role") != "admin":
            raise SystemExit("bootstrap account fields mismatch")
        print(f"PASS  bootstrap account: id={admin_id}, role=admin")

        if not wait_ready():
            raise SystemExit("after bootstrap initialized should be true")

        status, data = call("POST", "/v1/auth/login",
                            {"username": admin_username, "password": admin_password})
        expect(status, data, 200, "POST /v1/auth/login")
        admin_token = data["accessToken"]
        if data.get("user", {}).get("id") != admin_id:
            raise SystemExit("login user id mismatch")

        status, data = call("GET", "/v1/me", token=admin_token)
        expect(status, data, 200, "GET /v1/me")
        if data.get("id") != admin_id:
            raise SystemExit("me id mismatch")

        status, data = call("POST", "/v1/accounts",
                            {"username": member_username, "password": member_password})
        expect(status, data, 201, "POST /v1/accounts")
        member = data
        status, data = call("POST", "/v1/accounts",
                            {"username": member_username, "password": member_password})
        expect(status, data, 409, "duplicate registration", "USERNAME_TAKEN")

        status, data = call("POST", "/v1/auth/login",
                            {"username": member_username, "password": member_password})
        expect(status, data, 200, "member login")
        member_token = data["accessToken"]
        status, data = call("GET", "/v1/accounts", token=member_token)
        expect(status, data, 403, "member list accounts", "FORBIDDEN")

        status, data = call("POST", "/v1/item", {"value": 990}, token=admin_token)
        expect(status, data, 201, "POST /v1/item 990")
        first_id = data["id"]
        status, data = call("POST", "/v1/item", {"value": 350}, token=admin_token)
        expect(status, data, 201, "POST /v1/item 350")
        second_id = data["id"]

        status, data = call("PATCH", f"/v1/item?id={first_id}",
                            {"value": 1200}, token=member_token)
        expect(status, data, 403, "member PATCH item", "FORBIDDEN")
        status, data = call("PATCH", f"/v1/item?id={first_id}",
                            {"value": 1200}, token=admin_token)
        expect(status, data, 200, "admin PATCH item")
        if data.get("value") != 1200:
            raise SystemExit("PATCH value mismatch")
        status, data = call("DELETE", f"/v1/item?id={second_id}", token=admin_token)
        expect(status, data, 204, "admin DELETE item")
        status, data = call("GET", "/v1/item", token=admin_token)
        expect(status, data, 200, "GET /v1/item")
        if data.get("items") != [{"id": first_id, "value": 1200}]:
            raise SystemExit(f"item list mismatch: {data}")

        # 同卷重建：删除容器后用同一个卷重新启动。
        docker(["rm", "-f", CONTAINER])
        print("PASS  docker rm: 容器已删除，数据卷保留")
        start_container(token)
        if not wait_ready():
            raise SystemExit("restart must keep initialized=true")

        status, data = call("POST", "/v1/bootstrap",
                            {"username": "another_admin", "password": admin_password},
                            token=token)
        expect(status, data, 409, "bootstrap after restart", "ALREADY_INITIALIZED")

        status, data = call("POST", "/v1/auth/login",
                            {"username": admin_username, "password": admin_password})
        expect(status, data, 200, "admin login after restart")
        admin_token = data["accessToken"]
        status, data = call("GET", "/v1/me", token=admin_token)
        expect(status, data, 200, "GET /v1/me after restart")
        if data.get("id") != admin_id:
            raise SystemExit("admin id changed after restart")
        status, data = call("GET", "/v1/item", token=admin_token)
        expect(status, data, 200, "GET /v1/item after restart")
        if data.get("items") != [{"id": first_id, "value": 1200}]:
            raise SystemExit(f"persisted item mismatch: {data}")
        status, data = call("GET", f"/v1/item?id={second_id}", token=admin_token)
        expect(status, data, 404, "deleted item after restart", "NOT_FOUND")
        print(f"PASS  persistence: member={member['id']}, items={data and 'ok'}")
        print("DOCKER_SMOKE_OK")
        return 0
    finally:
        docker(["rm", "-f", CONTAINER], check=False)
        docker(["volume", "rm", "-f", VOLUME], check=False)


if __name__ == "__main__":
    raise SystemExit(main())
