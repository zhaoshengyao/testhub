#!/usr/bin/env bash
# 启动 TestHub（自包含 supervisor 模式）
APP=/home/zw/TestHub
CTL="$APP/venv/bin/supervisorctl"
SUP="$APP/venv/bin/supervisord"
CONF="$APP/deploy/supervisord.conf"

if "$CTL" -c "$CONF" status >/dev/null 2>&1; then
    "$CTL" -c "$CONF" start all
else
    "$SUP" -c "$CONF"
    sleep 3
fi
"$CTL" -c "$CONF" status
echo ""
echo "访问地址：http://192.168.2.88:8090/   （后台 /admin/）"
