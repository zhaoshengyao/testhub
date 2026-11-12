#!/usr/bin/env bash
# =====================================================================
# TestHub 生产部署脚本（Linux）
# 形态：systemd 守护 + Nginx 同源反代 + Daphne(ASGI) + Celery(双队列)
#       + 定时调度器 + Redis。数据层用 SQLite（演示/内网，数据不重要）。
#
# 用法：
#   sudo bash deploy_prod_linux.sh            # 首次部署 / 后续更新
#
# 前置要求：
#   - 代码已放到 /opt/testhub_platform（可用 APP_DIR 变量修改）
#   - 服务器能访问公网或用内网镜像（pip / npm / apt），否则需手动预装依赖
#   - Python 3.10+（建议 3.12）、Node >= 20.19（vite7 要求）
#
# 本脚本修正了原 docs/APP/PROD_DEPLOY_LINUX.md 的几处真实缺陷：
#   * 补 migrate（否则新库无表，服务起不来）
#   * Nginx 静态目录指向 static_files（与 settings.STATIC_ROOT 一致）
#   * 补 /admin/ 反代（否则 simpleui 后台被 SPA 吞掉）
#   * 补 testhub-scheduler（唯一真实定时器）与 longrun 专用 worker
# =====================================================================
set -euo pipefail

# ============================ 可配置项 ============================
APP_DIR="/opt/testhub_platform"
DEPLOY_USER="testhub"
# 内网无公网时，取消下面两行注释并改成你的内网镜像：
# export PIP_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
# export NPM_CONFIG_REGISTRY="https://registry.npmmirror.com"
# ================================================================

log()  { echo -e "\033[32m[INFO]\033[0m $*"; }
warn() { echo -e "\033[33m[WARN]\033[0m $*"; }
die()  { echo -e "\033[31m[ERR ]\033[0m $*" >&2; exit 1; }

# 必须以 root 运行
[[ $EUID -eq 0 ]] || die "请使用 root 运行：sudo bash $0"

# 脚本所在目录（用于定位 systemd / nginx 模板）
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

[[ -d "$APP_DIR" ]] || die "未找到 $APP_DIR，请先把代码放到该目录"
cd "$APP_DIR"

command -v python3 >/dev/null 2>&1 || die "未安装 python3"
command -v nginx   >/dev/null 2>&1 || warn "nginx 未安装，稍后尝试 apt 安装"
command -v redis-server >/dev/null 2>&1 || warn "redis-server 未安装，稍后尝试 apt 安装"
command -v node    >/dev/null 2>&1 || warn "node 未安装，稍后尝试 apt 安装"
if ! node -v 2>/dev/null | grep -qE '^v(2[0-9]|[3-9][0-9])'; then
    warn "Node 版本建议 >= 20.19（vite7 要求），当前：$(node -v 2>/dev/null || echo 未安装)"
fi

# 以部署用户执行命令（root 下用 runuser，免 sudoers 配置）
as_user() { runuser -u "$DEPLOY_USER" -- bash -c "$*"; }

# ---------------- 1) 系统依赖（容错：内网无外网仅警告） ----------------
log "安装系统依赖（python3-venv / nginx / redis / node / 图像库）..."
apt-get update >/dev/null 2>&1 || warn "apt-get update 失败（可能无外网），跳过"
apt-get install -y python3-venv python3-dev nginx redis-server nodejs npm \
    build-essential libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 \
    >/dev/null 2>&1 || warn "部分系统依赖安装失败，请手动确认"

# ---------------- 2) 部署用户 ----------------
if ! id "$DEPLOY_USER" >/dev/null 2>&1; then
    log "创建部署用户 $DEPLOY_USER"
    useradd -m -s /bin/bash "$DEPLOY_USER" || warn "创建用户失败，将继续以现有用户运行"
fi
chown -R "$DEPLOY_USER:$DEPLOY_USER" "$APP_DIR" 2>/dev/null || true

# ---------------- 3) Python 虚拟环境 + 依赖 ----------------
VENV="$APP_DIR/venv"
if [[ ! -d "$VENV" ]]; then
    log "创建虚拟环境 $VENV"
    as_user "python3 -m venv $VENV"
fi
log "安装 Python 依赖（可能需要几分钟）..."
as_user "source $VENV/bin/activate && pip install --upgrade pip && pip install -r $APP_DIR/requirements.txt" \
    || die "Python 依赖安装失败，请检查网络 / pip 源"

# ---------------- 4) 生成 .env（若不存在） ----------------
if [[ ! -f "$APP_DIR/.env" ]]; then
    log "生成 $APP_DIR/.env（SQLite + 随机密钥）"
    SRV_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
    SECRET=$(runuser -u "$DEPLOY_USER" -- python3 -c 'import secrets;print(secrets.token_urlsafe(50))')
    FKEY=$(runuser -u "$DEPLOY_USER" -- python3 -c 'import secrets;print(secrets.token_hex(32))')
    cat > "$APP_DIR/.env" <<EOF
SECRET_KEY=$SECRET
FIELD_ENCRYPTION_KEY=$FKEY
DEBUG=False
ALLOWED_HOSTS=127.0.0.1,localhost${SRV_IP:+,${SRV_IP}}
USE_SQLITE=true
REDIS_URL=redis://127.0.0.1:6379/0
MARK_ZOMBIE_RUNS_ENABLED=true
CLEANUP_TASK_RUNS_ENABLED=false
CLEANUP_FINDINGS_ENABLED=false
EOF
    chown "$DEPLOY_USER:$DEPLOY_USER" "$APP_DIR/.env"
    chmod 600 "$APP_DIR/.env"
    log "已写入 .env，ALLOWED_HOSTS 含服务器 IP：${SRV_IP:-未探测到，请手动补}"
else
    log ".env 已存在，跳过生成（保留现有配置）"
fi

# 确保运行时目录存在
as_user "mkdir -p $APP_DIR/media $APP_DIR/private_reports $APP_DIR/private_task_runs"

# ---------------- 5) 数据库迁移 + 静态收集 ----------------
log "执行数据库迁移..."
as_user "source $VENV/bin/activate && python $APP_DIR/manage.py migrate --noinput" || die "migrate 失败"
log "收集静态文件..."
as_user "source $VENV/bin/activate && python $APP_DIR/manage.py collectstatic --noinput" || die "collectstatic 失败"

# ---------------- 6) 前端构建 ----------------
log "安装前端依赖并构建（约 1-3 分钟）..."
cd "$APP_DIR/frontend"
as_user "cd $APP_DIR/frontend && npm install" || warn "npm install 失败（内网请配置 npm 镜像）"
as_user "cd $APP_DIR/frontend && NODE_OPTIONS=--max-old-space-size=12288 npm run build" \
    || die "前端构建失败"
cd "$APP_DIR"

# ---------------- 7) 安装 systemd 单元 ----------------
log "安装 systemd 服务..."
for svc in daphne celery celery-longrun scheduler; do
    install -m 644 "$SCRIPT_DIR/systemd/testhub-$svc.service" "/etc/systemd/system/testhub-$svc.service"
done

# ---------------- 8) 安装 Nginx 配置 ----------------
log "安装 Nginx 配置..."
install -m 644 "$SCRIPT_DIR/nginx/testhub.conf" /etc/nginx/conf.d/testhub.conf
rm -f /etc/nginx/sites-enabled/default
nginx -t || die "Nginx 配置语法错误，请检查 nginx/testhub.conf"

# ---------------- 9) 启动服务 ----------------
log "启动 Redis / Nginx / 应用服务..."
systemctl enable --now redis-server >/dev/null 2>&1 \
    || systemctl enable --now redis >/dev/null 2>&1 \
    || warn "Redis 启动失败，请手动处理（Channels/Celery 依赖它）"
systemctl enable --now nginx
systemctl daemon-reload
systemctl enable --now testhub-daphne testhub-celery testhub-celery-longrun testhub-scheduler

# ---------------- 10) 完成提示 ----------------
SRV_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
log "============================================================"
log "部署完成！访问地址："
log "  前端界面：  http://${SRV_IP:-服务器IP}/"
log "  后台管理：  http://${SRV_IP:-服务器IP}/admin/"
log "============================================================"
cat <<'NOTE'

【首次创建管理员账号】（否则用已有账号登录）：
  sudo -u testhub bash -c 'cd /opt/testhub_platform && source venv/bin/activate && \
     python manage.py createsuperuser'

【常用运维】：
  systemctl status testhub-daphne testhub-celery testhub-celery-longrun testhub-scheduler
  journalctl -u testhub-daphne -f
  sudo bash deploy_prod_linux.sh     # 重新部署/更新（重新 build 前端，不覆盖 .env）

【说明】：
  * 数据库用 SQLite（dev.sqlite3），数据不重要，无需 MySQL；
    若需重置，停服务后删除 dev.sqlite3 再重新跑本脚本的 migrate 步骤即可。
  * 性能/安全长任务走独立 longrun 队列，避免阻塞默认队列。
  * 健康检查 / 定时压测由 testhub-scheduler 常驻执行（Celery beat 在本项目是死配置）。
  * 演示期建议保持 DEBUG=False；若需排障可临时把 .env 的 DEBUG 改为 True 后
    `systemctl restart testhub-daphne`。
NOTE
