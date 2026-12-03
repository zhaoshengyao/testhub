# TestHub 服务器部署执行清单（D8 · 交接 WorkBuddy 执行）

> ⚠️ **已弃用（2026-12-03）：本清单未在服务器执行。** 服务器实测为共享机 + supervisord 自包含部署（/home/zw/TestHub 非 git 仓库、daphne 8001、目录内 nginx 实例占 8090、SQLite、系统 node v12），与本清单假设的裸机 systemd 形态完全不符。实际按 `docs/服务器更新方案_修订版_WorkBuddy_2026-12-03.md` 执行并已上线，结果见 `docs/本次部署总结_给DSH_2026-12-03.md`。保留仅作历史参考；如需重新部署，必须先勘察服务器现状再定方案。

> 日期：2026-12-03 · 编制：主会话 Agent（批次8） · 执行者：WorkBuddy
> 目标：把 TestHub（Django 4.2 + Vue3/Vite7）部署到 Linux 生产服务器 **192.168.2.88**，对外 `http://192.168.2.88:8090/`
> 上游方案文档：`docs/生产化部署方案_D8_2026-12-03.md`（架构与原理，本文档是可执行版）
> 交付物：本仓库 `deploy/` 下 7 个文件已就绪（4 个 systemd 单元 + nginx conf + deploy.sh + 方案文档）

## 0. 执行边界（WorkBuddy 必读）

1. **不改任何业务代码**。本任务只做部署执行与配置；发现代码问题记录并回报，不要顺手修。
2. **敏感信息不猜测**：`.env` 里的数据库密码、AI 网关 key 等缺失时，**向用户索要**，不得硬编码占位值上线。
3. **逐步走，每步验收**：每条命令执行后核对「预期」再进入下一步；任何一步失败，按 §6 速查表诊断，诊断不出贴原始报错回报用户。
4. 所有命令默认在服务器上以部署用户执行；需要 root 的已加 `sudo`。

## 1. 已知事实

| 项 | 值 |
|---|---|
| 服务器 | 192.168.2.88（Linux，发行版未确认，Ubuntu/CentOS 命令都给出） |
| 已装组件 | Python3 / MySQL / Redis（用户确认） |
| 代码仓库 | `https://github.com/zhaoshengyao/testhub.git`（origin，私有与否未确认） |
| 分支 | `testhub-dev`（部署分支；**不要用 main**） |
| 服务器代码路径 | `/opt/testhub`（deploy/*.service 与 nginx conf 均按此路径写死；换路径需同步改这两个文件） |
| 对外端口 | 8090（Nginx）→ 后端 127.0.0.1:8000（Daphne，仅本机） |
| SSH 用户/端口 | **待用户提供**（本文以 `<user>@192.168.2.88` 占位） |
| 前端构建要求 | Node **≥ 20.19**（Vite 7 要求；推荐 22 LTS） |
| 未确认项 | 服务器是否已装 Node/Nginx；MySQL 库与账号是否已建；git 拉取凭据 → §2/§3 处理 |

## 2. 前置检查（SSH 登录服务器后逐条执行）

```bash
# 2.1 基础组件版本（预期：Python ≥3.10；git 有输出）
python3 --version && git --version
node -v && npm -v    # 若无 Node 或版本 <20.19 → 装：见下方 2.1a

# 2.1a（仅当需要）安装 Node 22 LTS
# Debian/Ubuntu:
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - && sudo apt install -y nodejs
# CentOS/Rocky:
curl -fsSL https://rpm.nodesource.com/setup_22.x | sudo bash - && sudo yum install -y nodejs

# 2.2 MySQL 在跑（预期：Active / mysqld alive）
systemctl status mysql --no-pager | head -3   # CentOS 服务名可能为 mysqld/mariadb

# 2.3 Redis 在跑（预期：PONG）
redis-cli ping

# 2.4 端口空闲（预期：8090 与 8000 都无输出=空闲；有输出→先处理占用，回报用户）
ss -tlnp | grep -E ':(8090|8000)\b'

# 2.5 磁盘余量（预期：/opt 所在分区 avail ≥ 2G）
df -h /opt

# 2.6 git 可达仓库（预期：能列出远程分支；私有仓库会要求凭据 → 向用户要 PAT 或配 deploy key）
git ls-remote --heads https://github.com/zhaoshengyao/testhub.git | head -5
```

## 3. 部署主流程

### 3.1 拉代码

```bash
sudo mkdir -p /opt && cd /opt
sudo git clone -b testhub-dev https://github.com/zhaoshengyao/testhub.git testhub
cd /opt/testhub && git log --oneline -3
# 预期：最新提交包含 e976ce0（refactor(ui-automation) SelfHealMixin）之后的批次8提交
```

### 3.2 数据库确认（二选一，先问用户用哪种）

```bash
# A) 已有库/账号：跳过，仅需把连接信息记入 .env
# B) 新建库与账号（占位密码 <DB_PASS> 向用户确认后替换）：
mysql -uroot -p <<'SQL'
CREATE DATABASE IF NOT EXISTS testhub CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'testhub'@'127.0.0.1' IDENTIFIED BY '<DB_PASS>';
GRANT ALL PRIVILEGES ON testhub.* TO 'testhub'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL
```

### 3.3 写 .env（项目根；systemd 直接读它）

```bash
cd /opt/testhub
sudo tee .env >/dev/null <<'EOF'
DEBUG=False
ALLOWED_HOSTS=localhost,127.0.0.1,192.168.2.88
EXTRA_CSRF_TRUSTED_ORIGINS=http://192.168.2.88:8090
DB_NAME=testhub
DB_USER=testhub
DB_PASSWORD=<问用户>
DB_HOST=127.0.0.1
DB_PORT=3306
# ↓ 以下按用户提供的现有配置迁移：Redis/Celery broker、AI 网关（DeepSeek/Qwen 等 key）、
#   浏览器自动化站点地址等。逐项向用户确认，不要留占位值上线。
EOF
sudo chmod 600 .env
```

### 3.4 一键构建（venv/依赖/迁移/静态/前端）

```bash
cd /opt/testhub && sudo bash deploy/deploy.sh 2>&1 | tee /tmp/deploy_first.log
# 预期：pip/migrate/collectstatic/npm build 全部成功；
# 结尾 systemctl restart 若报 "Unit not found" 属预期（单元还没装，§3.5 装完回来重跑一次）
```

### 3.5 安装 systemd 服务（自启 + 崩溃自动拉起）

```bash
cd /opt/testhub
sudo cp deploy/testhub.service deploy/testhub-scheduler.service \
        deploy/testhub-celery.service deploy/testhub-celery-longrun.service \
        /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now testhub testhub-scheduler testhub-celery testhub-celery-longrun

# 验收（预期：4 个服务全部 active (running)）
systemctl --no-pager status testhub testhub-scheduler testhub-celery testhub-celery-longrun | grep -E 'service|Active'
curl -sI http://127.0.0.1:8000/admin/login/ | head -1   # 预期：HTTP/1.1 200 OK
```

### 3.6 安装 Nginx 站点

```bash
sudo apt install -y nginx        # CentOS/Rocky: sudo yum install -y nginx
sudo cp /opt/testhub/deploy/nginx_testhub.conf /etc/nginx/conf.d/testhub.conf
sudo nginx -t                    # 预期：syntax is ok / test is successful
sudo systemctl enable --now nginx && sudo systemctl reload nginx
```

### 3.7 防火墙放行 8090

```bash
sudo ufw allow 8090/tcp          # Ubuntu
# CentOS/Rocky: sudo firewall-cmd --permanent --add-port=8090/tcp && sudo firewall-cmd --reload
```

## 4. 验收清单（全部通过才算完成）

| # | 检查 | 命令/操作 | 预期 |
|---|---|---|---|
| V1 | 首页 | 服务器上 `curl -sI http://127.0.0.1:8090/` | `HTTP/1.1 200`，返回 HTML |
| V2 | API 反代 | `curl -s http://127.0.0.1:8090/api/ -o /dev/null -w '%{http_code}'` | 200/403/405 等非 502 |
| V3 | Admin | 浏览器开 `http://192.168.2.88:8090/admin/` | 登录页样式完整（static 已生效） |
| V4 | 前端页面 | 浏览器开 `http://192.168.2.88:8090/` | 登录后进入工作台，无白屏 |
| V5 | WebSocket | 在编排页启动一条流水线 | 进度条实时刷新（WS 通） |
| V6 | 服务稳态 | `systemctl --no-pager | grep -E 'testhub\|nginx'` | 4 个 testhub 服务 + nginx 均 active，重启 5 分钟后无 restarting |
| V7 | 错误日志 | `journalctl -u testhub --since '-10 min' | grep -i error` | 无 ERROR |

## 5. 完成后回报模板（贴回给用户/主会话）

```
D8 部署执行结果：
- §2 前置检查：全部通过 / 异常项：<列出>
- §3 各步：3.1~3.7 逐步 exit 状态
- 验收：V1~V7 逐项通过/失败
- 服务器实际环境差异：发行版=<值>，Node=<值>，Nginx=<值>
- 遗留问题：<如有>
```

## 6. 故障速查

| 症状 | 诊断 | 处置 |
|---|---|---|
| V1/V2 返回 502 | `journalctl -u testhub -n 50` | Daphne 没起：常见为 .env 缺变量/依赖缺失，按日志补齐后 `sudo systemctl restart testhub` |
| 前端白屏 | 浏览器 F12 看 404 | `ls /opt/testhub/frontend/dist` 确认构建产物；nginx conf `root` 路径与实际一致 |
| admin 样式丢失 | `curl -sI http://127.0.0.1:8090/static/admin/...` | collectstatic 没跑或 alias 路径错：重跑 §3.4，核对 conf `/static/` alias |
| V5 WS 不刷新 | 浏览器 F12 Network→WS | 确认请求是 `/ws/...` 且 101；nginx conf `/ws/` 段生效（reload 过） |
| migrate 连库失败 | 报错里的 DB host/user | 核对 .env 与 §3.2 授权；`mysql -u testhub -p -h 127.0.0.1 testhub` 手测 |
| 400 Host not valid / 403 CSRF | 报错原文 | 核对 .env 的 ALLOWED_HOSTS / EXTRA_CSRF_TRUSTED_ORIGINS 含 `192.168.2.88` |
| git clone 要密码 | — | 向用户要 PAT（clone URL 换 `https://<PAT>@github.com/...`）或配 deploy key |
| 端口被占 | `ss -tlnp | grep 8090` | 回报用户由谁占用，勿擅自 kill |

## 7. 回滚

```bash
cd /opt/testhub
git log --oneline -5                      # 找上一个已验证提交
sudo git checkout <commit>
sudo bash deploy/deploy.sh
```

## 附：本仓库交付物索引

| 文件 | 用途 |
|---|---|
| `deploy/testhub.service` | Daphne（127.0.0.1:8000） |
| `deploy/testhub-scheduler.service` | 计划任务调度（--interval 60） |
| `deploy/testhub-celery.service` | Celery 默认队列（prefork c=2） |
| `deploy/testhub-celery-longrun.service` | Celery longrun 队列（c=1） |
| `deploy/nginx_testhub.conf` | Nginx 站点（8090） |
| `deploy/deploy.sh` | 一键构建/更新 |
| `docs/生产化部署方案_D8_2026-12-03.md` | 架构与原理（含安全注意：报告目录不入 Nginx 等） |
