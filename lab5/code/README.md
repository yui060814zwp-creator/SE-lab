# 校园食刻 · 公共 API 服务（实验五）

本目录是实验五的构建上下文。系统题目为 **food（外卖点餐与配送）**，使用 Python 3.12
标准库与 SQLite，实现课程公共 API 的 13 项操作（8 项账号操作 + 5 项业务记录操作）。

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `COURSE_BOOTSTRAP_TOKEN` | 创建首个业务管理员的初始化令牌，由评测机注入 |
| `DATA_DIR` | 数据目录，默认 `/data`；SQLite 文件为 `$DATA_DIR/app.db` |
| `PORT` | 监听端口，默认 `8080`（容器内应为 8080） |

## 本地运行

```bash
export COURSE_BOOTSTRAP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export DATA_DIR=/tmp/campus-bite-data
python -m app.main
```

服务监听 `0.0.0.0:8080`。空库启动时 `GET /v1/ready` 返回 `initialized:false`，
携带初始化令牌调用 `POST /v1/bootstrap` 后变为 `true`。

## Docker

```bash
docker build --platform linux/amd64 -t course-api:lab5 .
docker run -d --name course-lab5 -p 127.0.0.1:8080:8080 \
  --mount source=course-data,target=/data \
  -e COURSE_BOOTSTRAP_TOKEN course-api:lab5
curl -i http://127.0.0.1:8080/v1/ready
```

基础镜像为 `python:3.12-slim`，构建过程不访问网络；无第三方依赖，`wheels/` 无需
放置 wheel 文件。数据保存在 `/data/app.db`，删除容器后复用数据卷即可保留账号与记录。

## 接口

| 操作 | 方法与路径 |
| --- | --- |
| 就绪检查 | `GET /v1/ready` |
| 创建初始管理员 | `POST /v1/bootstrap` |
| 注册 | `POST /v1/accounts` |
| 登录 | `POST /v1/auth/login` |
| 当前身份 | `GET /v1/me` |
| 登出 | `POST /v1/auth/logout` |
| 账号列表 | `GET /v1/accounts` |
| 更新账号角色与状态 | `PUT /v1/accounts/{accountId}/access` |
| 新增/查询/修改/删除业务记录 | `POST/GET/PATCH/DELETE /v1/item` |

访问令牌通过 `Authorization: Bearer <accessToken>` 传递。账号类接口拒绝未声明字段；
业务记录接口只强制要求整数金额 `value`（0～1000000），其余字段由服务端补齐。
