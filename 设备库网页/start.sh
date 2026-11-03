#!/usr/bin/env bash
# 设备库共享网页：Linux / macOS 一键启动
#   ./start.sh              # 启动服务（默认 0.0.0.0:8765）
#   ./start.sh adduser 张三 密码   # 添加成员
#   ./start.sh backup       # 立即备份一次
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null 2>&1 || { echo "未找到 python3，请先安装 Python 3.8+"; exit 1; }
exec "$PY" server.py "$@"
