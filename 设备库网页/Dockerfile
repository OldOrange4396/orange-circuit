# 设备库共享网页：零第三方依赖，只需标准库
FROM python:3.11-slim

WORKDIR /app

COPY server.py store.py index.html ./

# 数据目录（用卷挂载到宿主机，重建容器不丢数据）
VOLUME ["/app/data", "/app/uploads", "/app/backups", "/app/logs"]

EXPOSE 8765

ENV PYTHONUNBUFFERED=1

CMD ["python", "server.py"]
