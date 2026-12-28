FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

COPY requirements.txt .
COPY app/ ./app/

# 创建普通用户并让其拥有 /data；数据库文件实际路径由应用指向 /data/app.db
RUN useradd --create-home --user-group appuser \
    && mkdir -p /data \
    && chown appuser:appuser /data \
    && chmod 1777 /data

USER appuser
EXPOSE 8080

# 默认启动命令：监听 0.0.0.0:8080，数据写入 /data
CMD ["python", "-m", "app.main"]
