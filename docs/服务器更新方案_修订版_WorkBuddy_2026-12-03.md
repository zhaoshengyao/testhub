# TestHub 服务器更新方案（修订版 v3）— 基于现有自包含部署的增量更新

> 日期：2026-12-03 · 编制：WorkBuddy（只读勘察后出具）· 状态：**待用户审核，未执行**
> 替代对象：`docs/服务器部署执行清单_WorkBuddy_2026-12-03.md` 与 `docs/生产化部署方案_D8_2026-12-03.md`（二者假设与服务器现状不符，不建议执行）
> 目标：把 TestHub 代码更新到服务器，保持对外 `http://192.168.2.88:8090/` 可用
> 原则：**不新建、不改造、不碰第三方系统、不猜密钥**——原地增量更新 + 可回滚

---

## 一、为什么作废 D8 清单（现状 vs 假设）

| 项 | D8 清单假设 | 服务器实测（2026-12-03 只读） | 结论 |
|---|---|---|---|
| 部署路径 | `/opt/testhub` 全新 clone | `/opt/testhub` 不存在；实际 `/home/zw/TestHub` | 清单路径全错 |
| 进程管理 | 4 个 systemd 单元自启 | supervisord 管 6 个 program，无 systemd 单元 | 装 systemd 会双管理冲突 |
| 后端端口 | Daphne 占 8000 | **8000 被 StableWatch 的 gunicorn 占用**；TestHub Daphne 在 **8001** | 按清单做会撞端口、影响他系统 |
| 前端入口 | 系统 nginx + 8090 | 目录内独立 nginx 实例占 8090，反代到 8001 | 系统 nginx 装不上（端口冲突） |
| Node | ≥20.19，装 Node22 | 系统 node **v12.22.11** | Vite7 构建必失败，且装 Node22 违反约束 |
| 数据库 | 新建 MySQL 库 | MySQL 8.0 实为 8.4 已损坏；现有 `.env` 带 `DB_PASSWORD`，未见 `USE_SQLITE`（**后端类型待现场确认**） | 不能新建库 |
| 代码获取 | `git clone` GitHub | `/home/zw/TestHub` **不是 git 仓库**，无 `.git` | 无 pull 机制 |
| 密钥 | 向用户索要后写入 `.env` | 现有 `.env` 已含全部密钥且服务在跑 | 复用即可，不要新建/覆盖 |

> 一句话：D8 写的是"**在裸机上从零搭一套系统级生产环境**"，而服务器是一台**共享机、已有正在运行的自包含部署**。照 D8 执行 = 在别人地基上再盖一栋楼。

---

## 二、现状基线（只读勘察确认）

| 项 | 值 |
|---|---|
| 系统 | openEuler 22.03 LTS-SP3，systemd 249，init=systemd |
| 代码目录 | `/home/zw/TestHub`（非 git 仓库） |
| Python | 系统 3.9.9；自包含 `/home/zw/TestHub/venv` = **3.12.16**（uv 安装） |
| 关键依赖 | daphne 4.2.1 / channels 4.3.2 已装 |
| Redis | 目录内 `bin/redis-server`，监听 **127.0.0.1:6380** |
| 进程守护 | `/home/zw/TestHub/venv/bin/supervisord -c deploy/supervisord.conf` |
| 6 个 program | redis / daphne(8001) / celery(solo) / celery-longrun(solo) / scheduler(60s) / nginx(8090) |
| nginx | 目录内实例 `nginx-self.conf`，8090 → 127.0.0.1:8001，静态在 `frontend/dist`、`static_files/` |
| 对外状态 | `curl http://127.0.0.1:8090/` = **200**，前端产物日期 11-02（服务在跑） |
| 磁盘 | `/` 挂载 33G 可用 |
| SSH | root 可登录（凭据已有） |

---

## 三、红线（执行时绝不可越）

1. **不碰 8000 端口与 StableWatch**（`/home/zw/sw/backend`），不查、不停、不改。TestHub 只认 8001。
2. **不安装任何系统级软件**：不 `yum/apt install`、不装 Node、不装系统 nginx、不编译 Redis。现状已有的一切原样复用。
3. **不新建/覆盖 `.env`**：现有 `.env` 含 `SECRET_KEY`、`FIELD_ENCRYPTION_KEY`、`DB_PASSWORD` 等，原样保留；文档中不得出现任何密钥值。
4. **不碰运行时数据**：`media/`、`private_reports/`、`private_task_runs/`、`logs/`、`venv/`、`bin/`、`uv-python/`、`dev.sqlite3` 全部保留。
5. **8090 是对外服务**：涉及 nginx/Daphne 重启会有秒级中断，需用户确认时间窗口。

---

## 四、两条更新路线（按本次变更范围二选一）

### 路线 A：仅后端 Python 变更（推荐，风险最低）

不碰 Node、不碰前端产物、不碰 nginx 配置。

```bash
# 0) 在服务器做可回滚快照（只备份将被覆盖的源码子树 + 数据）
cd /home/zw/TestHub
tar czf /home/zw/testhub_backup_$(date +%Y%m%d_%H%M%S).tar.gz \
    backend/ manage.py requirements*.txt frontend/src frontend/package.json frontend/package-lock.json 2>/dev/null

# 1) 上传新源码（本地 Windows 侧，用已装 paramiko 走 SFTP 或直接 scp；不新增软件）
#    → 覆盖 backend/、manage.py、requirements*.txt、frontend/src 等"源码子树"
#    → 严禁覆盖 .env / media / private_* / logs / venv / bin

# 2) 服务器侧：migrate + collectstatic（Django 环境用自包含 venv）
cd /home/zw/TestHub
export DJANGO_SETTINGS_MODULE=backend.settings
./venv/bin/python manage.py migrate --noinput
./venv/bin/python manage.py collectstatic --noinput

# 3) 按需装新 pip 依赖（仅当 requirements 有变化；用目录内 venv）
./venv/bin/python -m pip install -r requirements.txt

# 4) 重启受影响的 program（supervisor，不停 nginx 就不中断 8090）
./venv/bin/supervisorctl -c deploy/supervisord.conf restart daphne celery celery-longrun scheduler
./venv/bin/supervisorctl -c deploy/supervisord.conf status
```

### 路线 B：含前端变更

服务器 node v12 跑不了 Vite7，装 Node22 又违反"不装第三方软件"约束。**合规解法：本地 Windows 构建，上传 `frontend/dist`。**

```bash
# 本地 Windows（已有 build 流程）：
#   cd frontend && set NODE_OPTIONS=--max-old-space-size=12288 && npx vite build
# 上传构建产物到服务器 /home/zw/TestHub/frontend/dist/（覆盖前先快照）

# 服务器侧无需 node，只做：确认产物属主/权限 → 让 supervisor 重启 nginx（秒级中断）
cd /home/zw/TestHub
./venv/bin/supervisorctl -c deploy/supervisord.conf restart nginx
```

> 前端构建产物必须与后端 API 版本匹配；若只改前端文案/样式，可只走路线 B 的前半段。

---

## 五、回滚（任一步失败立即执行）

```bash
cd /home/zw
# 1) 解压最近一次快照到临时目录，逐个覆盖回源码子树（不要动 .env 与数据）
tar xzf testhub_backup_<时间戳>.tar.gz -C /home/zw/restore_tmp
# 2) 重启受影响服务
cd /home/zw/TestHub && ./venv/bin/supervisorctl -c deploy/supervisord.conf restart all
# 3) 验收 8090 返回 200
```

---

## 六、验收清单（全部通过才算完成）

| # | 检查 | 命令/操作 | 预期 |
|---|---|---|---|
| V1 | 首页 | `curl -sI http://127.0.0.1:8090/` | 200，返回 HTML |
| V2 | API 反代 | `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8090/api/` | 200/401/403/405 均非 502 |
| V3 | 数据库后端 | 只读确认当前 `.env` 走 SQLite 还是 MySQL，`manage.py check` 无 DB 报错 | 与现有服务一致 |
| V4 | Admin | 浏览器 `http://192.168.2.88:8090/admin/` | 登录页样式完整 |
| V5 | 前端 | 浏览器登录后进工作台，无白屏 | 正常 |
| V6 | WebSocket | 编排页启动一条流水线 | 进度条实时刷新 |
| V7 | 进程稳态 | `supervisorctl -c deploy/supervisord.conf status` | 6 个 program 全 RUNNING，5 分钟后无反复重启 |
| V8 | 他系统无感 | `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/` | StableWatch 仍在线（**不介入，只观察**） |

---

## 七、仍需你确认/提供的（执行前必须回答）

| # | 问题 | 为什么必须问 |
|---|---|---|
| Q1 | 本次更新**范围**：只后端？还是含前端？有无数据库迁移？ | 决定走路线 A 还是 A+B |
| Q2 | **代码怎么传上服务器**：本地打包上传（推荐，无需 git 凭据）？还是你手动上传？要不要把现有目录初始化为 git 仓库？ | 现有目录非 git，无 pull 机制；沙箱无 GitHub 凭据 |
| Q3 | 当前 `.env` 的**数据库后端**到底是 SQLite 还是 MySQL？Redis broker 地址？AI 网关 key 是否要变动？ | 现有服务在跑但白名单未抓到 `USE_SQLITE`，不能猜；密钥值不要贴给我 |
| Q4 | 8090 是否允许**秒级中断**（重启 nginx/Daphne）？允许的时间窗口？ | 涉及对外服务 |
| Q5 | 是否确认以**现有自包含部署为准**，D8 的 systemd 系统级方案彻底作废？ | 避免两套并行 |

---

## 八、D8 清单逐条处置

| D8 步骤 | 处置 |
|---|---|
| §2 前置检查 | 作废（redis-cli 不在系统 PATH、node 版本检查不适用） |
| §3.1 clone 到 /opt | 作废，改为"本地打包上传源码子树到 `/home/zw/TestHub`" |
| §3.2 新建 MySQL 库 | 作废，复用现有数据库配置 |
| §3.3 写 `.env` | 作废，现有 `.env` 原样保留 |
| §3.4 `deploy.sh` | 作废（内含 `git pull` + `systemctl restart`，均不适用）；改为路线 A/B 的手动步骤 |
| §3.5 装 systemd 单元 | 作废，继续用 supervisord |
| §3.6 装系统 nginx | 作废，用目录内 nginx-self.conf |
| §3.7 防火墙 | 保留（8090 已通，通常无需再动） |
| §4 验收 V1-V7 | 保留并修订为本文第六节 V1-V8 |
| §7 回滚 | 修订为本文第五节 tar 快照回滚 |

---

> 状态：**待审核**。你确认 Q1~Q5 后，我再按选定路线执行；在得到明确指令前不动服务器。
