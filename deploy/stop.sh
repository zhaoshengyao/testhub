#!/usr/bin/env bash
# =====================================================================
# TestHub 服务停止（Linux systemd）
# 用法：sudo bash deploy/stop.sh
# 仅停止 TestHub 相关服务。若 Redis/Nginx 还供其他用途，可注释对应行保留。
# =====================================================================
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "请使用 root 运行：sudo bash $0"; exit 1; }

echo "==> 停止 TestHub 应用服务..."
systemctl stop testhub-daphne testhub-celery testhub-celery-longrun testhub-scheduler

echo "==> 停止 Nginx 反代..."
systemctl stop nginx

# 若 Redis 仅服务于 TestHub，可取消下一行注释一并停止：
# systemctl stop redis-server 2>/dev/null || systemctl stop redis 2>/dev/null || true

echo "==> 已停止 TestHub 服务。"
echo "查看状态：  systemctl is-active testhub-daphne testhub-celery testhub-celery-longrun testhub-scheduler nginx"
