#!/usr/bin/env bash
# =====================================================================
# TestHub 服务启动（Linux systemd）
# 用法：sudo bash deploy/start.sh
# 前提：已执行过 deploy/deploy_prod_linux.sh 完成部署
# =====================================================================
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "请使用 root 运行：sudo bash $0"; exit 1; }

echo "==> 启动 TestHub 相关服务..."

# 基础依赖：Redis（Channels / Celery / 缓存）
systemctl start redis-server 2>/dev/null || systemctl start redis 2>/dev/null || \
    echo "警告：Redis 未启动，请确认已安装（Channels/Celery 依赖它）"

# 反代
systemctl start nginx

# 应用服务（Daphne / 默认队列 / longrun 队列 / 调度器）
systemctl start testhub-daphne testhub-celery testhub-celery-longrun testhub-scheduler

echo "==> 启动完成，当前状态："
systemctl is-active testhub-daphne testhub-celery testhub-celery-longrun testhub-scheduler nginx \
    || true

echo ""
echo "访问地址："
echo "  前端界面：  http://<服务器IP>/"
echo "  后台管理：  http://<服务器IP>/admin/"
echo ""
echo "查看日志：  journalctl -u testhub-daphne -f"
