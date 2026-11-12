#!/usr/bin/env bash
# =====================================================================
# TestHub 严格自包含部署（所有内容只写入 /home/zw/TestHub）
# 形态：uv 独立 Python3.12 + 目录内 Redis(6380)
#       + supervisor 守护 + 目录内独立 nginx 实例(8090)
# 用法：bash /home/zw/TestHub/deploy/bootstrap.sh
# =====================================================================
set -euo pipefail

APP=/home/zw/TestHub
LOG=$APP/logs/deploy.log
mkdir -p "$APP/logs" "$APP/bin" "$APP/run" "$APP/nginx_run/logs" \
         "$APP/media" "$APP/private_reports" "$APP/private_task_runs"
exec >>"$LOG" 2>&1

step() { echo; echo "===== [$(date '+%Y-%m-%d %H:%M:%S')] $* ====="; }

# ---- 1) uv + 独立 Python 3.12（不写系统目录） ----
step "1/8 准备 uv 与独立 Python 3.12"
export UV_INSTALL_DIR="$APP/bin"
export UV_PYTHON_INSTALL_DIR="$APP/uv-python"
export UV_CACHE_DIR="$APP/.uv-cache"
export PATH="$APP/bin:$PATH"
if [ ! -x "$APP/bin/uv" ]; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$APP/bin" sh || true
fi
# 若安装器仍落到 ~/.local/bin，则搬进目录
if [ ! -x "$APP/bin/uv" ] && [ -x "$HOME/.local/bin/uv" ]; then
    cp "$HOME/.local/bin/uv" "$APP/bin/uv"
fi
[ -x "$APP/bin/uv" ] || { echo "FATAL: uv 安装失败"; exit 1; }
uv --version
uv python install 3.12

# ---- 2) 虚拟环境 ----
step "2/8 创建虚拟环境 $APP/venv"
if [ ! -x "$APP/venv/bin/python" ]; then
    uv venv --python 3.12 "$APP/venv"
fi
PY="$APP/venv/bin/python"
"$PY" -V

# ---- 3) 核心依赖 ----
step "3/8 安装核心 Python 依赖"
uv pip install --python "$PY" -r "$APP/deploy/requirements-core.txt"

# ---- 4) supervisor ----
step "4/8 安装 supervisor"
uv pip install --python "$PY" supervisor

# ---- 5) Redis 编译（目录内）----
step "5/8 编译 Redis"
if [ ! -x "$APP/bin/redis-server" ]; then
    if [ ! -f "$APP/redis.tar.gz" ]; then
        curl -fsSL -o "$APP/redis.tar.gz" https://download.redis.io/releases/redis-7.2.11.tar.gz
    fi
    tar xzf "$APP/redis.tar.gz" -C "$APP"
    RD=$(ls -d "$APP"/redis-7.* | head -1)
    make -C "$RD" -j2 redis-server redis-cli
    cp "$RD/src/redis-server" "$RD/src/redis-cli" "$APP/bin/"
fi
"$APP/bin/redis-server" --version

# ---- 6) .env ----
step "6/8 生成 .env"
if [ ! -f "$APP/.env" ]; then
    SECRET=$("$PY" -c 'import secrets;print(secrets.token_urlsafe(50))')
    FKEY=$("$PY" -c 'import secrets;print(secrets.token_hex(32))')
    cat > "$APP/.env" <<EOF
SECRET_KEY=$SECRET
FIELD_ENCRYPTION_KEY=$FKEY
DEBUG=False
ALLOWED_HOSTS=127.0.0.1,localhost,192.168.2.88
USE_SQLITE=true
REDIS_URL=redis://127.0.0.1:6380/0
MARK_ZOMBIE_RUNS_ENABLED=true
CLEANUP_TASK_RUNS_ENABLED=false
CLEANUP_FINDINGS_ENABLED=false
EOF
    chmod 600 "$APP/.env"
fi

# ---- 7) migrate + collectstatic ----
step "7/8 数据库迁移 + 静态收集"
cd "$APP"
export DJANGO_SETTINGS_MODULE=backend.settings
"$PY" manage.py migrate --noinput
"$PY" manage.py collectstatic --noinput

# ---- 8) 启动 supervisor ----
step "8/8 启动 supervisor"
CTL="$APP/venv/bin/supervisorctl"
SUP="$APP/venv/bin/supervisord"
CONF="$APP/deploy/supervisord.conf"
mkdir -p "$APP/nginx_run/logs"
if "$CTL" -c "$CONF" status >/dev/null 2>&1; then
    "$CTL" -c "$CONF" restart all || true
else
    "$SUP" -c "$CONF"
fi
sleep 5
"$CTL" -c "$CONF" status || true

step "部署脚本执行完毕"
echo "ALL_DONE"
