# TestHub 智能测试管理平台

基于 `Django + Vue3` 的一体化测试平台，覆盖 AI 用例生成、API 测试、Web UI 自动化、Android APP 自动化、测试执行与报告、数据工厂等能力。

## 1. 核心能力

- AI 需求分析与测试用例生成（`apps/requirement_analysis`）
- API 测试与定时任务（`apps/api_testing`）
- Web UI 自动化（Selenium / Playwright，`apps/ui_automation`）
- AI 智能模式（Browser-use 驱动页面理解与执行，`apps/ui_automation/ai_*`）
- Android APP 自动化（Airtest，`apps/app_automation`）
- 测试执行、报告与通知（`apps/executions`、`apps/reports`、`apps/core`）
- 数据工厂（字符串、编码、随机数、加密、JSON、Crontab、测试数据生成，`apps/data_factory`）

## 2. 技术栈

### 后端

- Python 3.12
- Django 4.2 + DRF
- MySQL（默认）
- JWT 鉴权（SimpleJWT + Token 黑名单）
- Celery + Redis（异步任务）
- Channels + Redis（WebSocket）
- drf-spectacular（OpenAPI/Swagger）

### 前端

- Vue 3 + Vite
- Element Plus
- Pinia + Vue Router + Axios
- ECharts / Monaco Editor / vue-i18n

## 3. 项目结构

```text
.
├─ backend/                  # Django 全局配置（settings/urls/asgi/celery）
├─ apps/
│  ├─ users/                 # 用户与认证
│  ├─ projects/              # 项目管理
│  ├─ testcases/             # 用例管理
│  ├─ testsuites/            # 套件管理
│  ├─ executions/            # 执行记录
│  ├─ reports/               # 报告
│  ├─ reviews/               # 用例评审
│  ├─ versions/              # 版本管理
│  ├─ requirement_analysis/  # AI 需求分析与用例生成
│  ├─ assistant/             # AI 助手
│  ├─ api_testing/           # API 测试
│  ├─ ui_automation/         # Web UI 自动化
│  ├─ app_automation/        # Android APP 自动化
│  ├─ data_factory/          # 数据工厂
│  └─ core/                  # 配置中心/通用能力/调度命令
├─ frontend/                 # Vue3 前端
├─ docs/                     # 功能文档与排查指南
├─ media/                    # 上传文件与报告产物
├─ logs/                     # 运行日志
├─ start_all_windows.bat     # Windows 一键启动
└─ start_all_linux.sh        # Linux 一键启动
```

## 4. 环境要求

- Python `3.12`
- Node.js `18+`
- MySQL `8+`
- Redis `6+`（建议，Celery/Channels 依赖）

可选：
- Java 17+（Allure 相关）
- Chrome/Firefox + 对应 WebDriver（UI 自动化）
- ADB / Android 设备（APP 自动化）

## 5. 快速开始（本地开发）

### 5.1 克隆项目

```bash
git clone <your-repo-url>
cd testhub_platform-dev
```

### 5.2 后端启动

```bash
python -m venv venv
# Windows
venv\Scripts\activate
# Linux/macOS
source venv/bin/activate

pip install -r requirements.txt
```

配置环境变量：

```bash
cp .env.example .env
```

初始化数据库：

```bash
python manage.py migrate
python manage.py createsuperuser
```

启动 Django：

```bash
python manage.py runserver 0.0.0.0:8000
```

### 5.3 前端启动

```bash
cd frontend
npm install
npm run dev
```

默认前端地址：`http://localhost:3000`  
默认后端地址：`http://localhost:8000`

## 6. 常用运行命令

统一调度器（API/UI/APP 定时任务）：

```bash
python manage.py run_all_scheduled_tasks --interval 60
```

Celery Worker：

```bash
celery -A backend worker -l info
```

（可选）Playwright 浏览器依赖：

```bash
playwright install
```

（可选）Daphne 启动 ASGI（WebSocket）：

```bash
daphne -b 0.0.0.0 -p 8000 backend.asgi:application
```

## 7. 一键启动脚本

- Windows：`start_all_windows.bat`
- Linux：`start_all_linux.sh`

脚本会尝试启动：

- Django 服务（8000）
- Vue 开发服务（3000）
- 统一定时任务调度器
- Celery Worker

## 8. API 与管理入口

- Swagger：`/api/docs/`
- ReDoc：`/api/redoc/`
- OpenAPI Schema：`/api/schema/`
- Django Admin：`/admin/`

完整路由入口见 `backend/urls.py`，主要前缀包括：

- `/api/auth/`
- `/api/projects/`
- `/api/testcases/`
- `/api/testsuites/`
- `/api/executions/`
- `/api/reviews/`
- `/api/requirement-analysis/`
- `/api/ui-automation/`
- `/api/app-automation/`
- `/api/data-factory/`

## 9. 关键环境变量（`.env`）

- `SECRET_KEY`：Django 密钥
- `DEBUG`：开发模式开关
- `ALLOWED_HOSTS`：允许访问主机
- `CORS_ALLOWED_ORIGINS`：前端跨域白名单
- `DB_NAME` / `DB_USER` / `DB_PASSWORD` / `DB_HOST` / `DB_PORT`
- `REDIS_URL`：Celery、Channels 连接地址
- `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD`
- `LANGUAGE_CODE` / `TIME_ZONE`

## 10. 相关文档

更多模块细节请看 `docs/` 目录，例如：

- `docs/APP/APP自动化快速开始.md`
- `docs/UI自动化测试执行说明.md`
- `docs/数据工厂快速开始.md`
- `docs/问题排查指南.md`

