#!/usr/bin/env bash
# 停止 TestHub（自包含 supervisor 模式）
APP=/home/zw/TestHub
CTL="$APP/venv/bin/supervisorctl"
CONF="$APP/deploy/supervisord.conf"

"$CTL" -c "$CONF" stop all || true
"$CTL" -c "$CONF" shutdown || true
echo "已停止 TestHub 全部服务（redis / daphne / celery / celery-longrun / scheduler / nginx）"
