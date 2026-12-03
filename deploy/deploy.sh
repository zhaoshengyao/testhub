#!/usr/bin/env bash
# TestHub 一键部署/更新脚本（Linux 服务器 192.168.2.88）
# 前提：仓库已 clone 到 /opt/testhub（其他路径请改 deploy/*.service 与 nginx conf 里的路径），
#       Python3/MySQL/Redis 已装，.env 已按 docs/生产化部署方案_D8_2026-12-03.md 配好。
# 用法：cd /opt/testhub && bash deploy/deploy.sh
#       （需要 root 或 sudo；脚本内 systemctl 假定当前用户可操作 systemd）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
echo "=== TestHub deploy @ $ROOT ==="

# 1. 代码更新（仅快进合并，避免服务器上出现意外合并提交）
git pull --ff-only

# 2. 后端依赖
if [ ! -d venv ]; then
    echo "--- creating venv ---"
    python3 -m venv venv
fi
source venv/bin/activate
pip install -U pip
pip install -r requirements.txt

# 3. 数据库迁移 + Django 静态文件
python manage.py migrate --noinput
python manage.py collectstatic --noinput

# 4. 前端构建（node_modules 缺失时用 npm ci 精确还原 lockfile）
cd frontend
if [ ! -d node_modules ]; then
    echo "--- npm ci ---"
    npm ci
fi
npm run build
cd ..

# 5. 重启服务（首次部署前需先完成 systemd 单元安装，见方案文档 §三）
systemctl restart testhub.service testhub-scheduler.service testhub-celery.service testhub-celery-longrun.service
systemctl reload nginx 2>/dev/null || true

# 6. 状态总览
systemctl --no-pager --lines=0 status testhub testhub-scheduler testhub-celery testhub-celery-longrun nginx || true

echo "=== done. verify: http://192.168.2.88:8090/ ==="
