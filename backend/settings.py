from pathlib import Path
from decouple import config
from django.core.exceptions import ImproperlyConfigured
import os
import sys

BASE_DIR = Path(__file__).resolve().parent.parent

# 检测是否在运行测试（manage.py test 或 pytest）
IS_TESTING = 'test' in sys.argv or 'pytest' in sys.argv or os.environ.get('DJANGO_TEST') == 'true'


def _require_env(name, *, test_default):
    """生产/非测试环境强制从环境变量读取，缺失即启动失败；测试环境使用安全的固定占位值。"""
    value = config(name, default=None)
    if value in (None, ''):
        if IS_TESTING:
            return test_default
        raise ImproperlyConfigured(
            f'{name} 必须通过环境变量（或 .env）配置，生产环境禁止使用弱默认值。'
        )
    return value


# SECRET_KEY：生产环境强制配置，缺失即拒绝启动；测试环境使用固定占位密钥（不接入真实签名）
SECRET_KEY = _require_env('SECRET_KEY', test_default='test-secret-key-unit-tests-only-not-for-production')

# DEBUG：安全默认 False（生产不应开启调试）；可通过环境变量显式开启用于开发
DEBUG = config('DEBUG', default=False, cast=bool)

# 字段级加密密钥（独立于 SECRET_KEY，用于加密数据库中的敏感字段如 api_key）。
# 生产环境强制配置，缺失即启动失败；测试环境使用固定占位密钥。
FIELD_ENCRYPTION_KEY = _require_env(
    'FIELD_ENCRYPTION_KEY',
    test_default='test-field-encryption-key-not-for-production-xxxxxxxx',
)

# 根据DEBUG模式设置ALLOWED_HOSTS，生产环境不应使用通配符
if DEBUG:
    ALLOWED_HOSTS = ['*']
else:
    ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1,0.0.0.0',
                           cast=lambda v: [s.strip() for s in v.split(',')])

DJANGO_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

THIRD_PARTY_APPS = [
    'simpleui',
    'rest_framework',
    'rest_framework.authtoken',
    'rest_framework_simplejwt',  # 添加JWT支持
    'rest_framework_simplejwt.token_blacklist',  # JWT token黑名单
    'corsheaders',
    'django_filters',
    'drf_spectacular',
    'channels',
]

LOCAL_APPS = [
    'apps.users',
    'apps.projects',
    'apps.testcases',

    'apps.executions',
    'apps.reports',
    'apps.reviews',
    'apps.versions',
    'apps.assistant',
    'apps.requirement_analysis',
    'apps.api_testing',
    'apps.ui_automation.apps.UiAutomationConfig',
    'apps.app_automation.apps.AppAutomationConfig',  # APP自动化测试
    'apps.core.apps.CoreConfig',
    'apps.data_factory',
    'apps.defects',
    'apps.variables.apps.VariablesConfig',
    'apps.mock_server.apps.MockServerConfig',
    'apps.pipeline.apps.PipelineConfig',
    'apps.perf_testing.apps.PerfTestingConfig',
    'apps.security_testing.apps.SecurityTestingConfig',
    'apps.automation_flow.apps.AutomationFlowConfig',
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    # 仅对 Bearer / 匿名 / 安全方法放行；Cookie 认证路径仍由 CsrfViewMiddleware 校验双提交 CSRF。
    # 取代原先对全 /api/ 全局禁用 CSRF 的 DisableCSRFMiddleware（纵深防御，review P2-1）。
    'backend.middleware.CookieAuthCSRFMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'backend.wsgi.application'
ASGI_APPLICATION = 'backend.asgi.application'

# ── 数据库配置 ──────────────────────────────────────────────────────
# 开发环境默认使用文件版 SQLite（项目根目录 dev.sqlite3），免去本地安装
# 与维护 MySQL 的负担；如需切回 MySQL，在 .env 中设置 USE_SQLITE=false 即可。
# 执行单元测试（manage.py test / pytest）时始终使用 SQLite 内存库，
# 保证用例间数据隔离、且不依赖任何外部数据库进程。
USE_SQLITE = config('USE_SQLITE', default=True, cast=bool)

if IS_TESTING:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': ':memory:',
        }
    }
elif USE_SQLITE:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': str(BASE_DIR / 'dev.sqlite3'),
            'OPTIONS': {
                # 开发环境多进程（runserver + celery worker）并发读写同一文件，
                # 加大 busy_timeout 缓解 'database is locked' 报错
                'timeout': 30,
            },
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': config('DB_NAME', default='testhub'),
            'USER': config('DB_USER', default='root'),
            'PASSWORD': config('DB_PASSWORD', default=''),  # 移除硬编码默认密码
            'HOST': config('DB_HOST', default='127.0.0.1'),
            'PORT': config('DB_PORT', default='3306'),
            'OPTIONS': {
                'charset': 'utf8mb4',
                'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
            },
            'TEST': {},
        }
    }


# ── SQLite 并发优化：启用 WAL 日志模式，降低多进程锁竞争 ──────────────
def _enable_sqlite_wal(sender, connection, **kwargs):
    if connection.vendor == 'sqlite':
        with connection.cursor() as cur:
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA busy_timeout=30000;")


from django.db.backends.signals import connection_created

connection_created.connect(_enable_sqlite_wal)

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
# https://docs.djangoproject.com/en/4.2/topics/i18n/
# Supported language codes: 'en-us' (English), 'zh-hans' (Simplified Chinese), 'ja' (Japanese), 'ko' (Korean), etc.
# See: https://en.wikipedia.org/wiki/List_of_tz_database_time_zones for timezone list
LANGUAGE_CODE = config('LANGUAGE_CODE', default='zh-hans')
TIME_ZONE = config('TIME_ZONE', default='Asia/Shanghai')
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'static_files')

# 数据工厂的静态文件目录
STATIC_FILES_URL = '/static_files/'
STATIC_FILES_ROOT = os.path.join(BASE_DIR, 'static_files')

MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

# 报告根目录（独立于 MEDIA_ROOT，避免 Allure 报告被静态文件路由公开访问；
# 报告仅经签名端点 /api-testing/test-executions/<id>/report/ 访问）。
REPORTS_ROOT = config('REPORTS_ROOT', default=os.path.join(BASE_DIR, 'private_reports'))

# 长任务运行目录（性能测试 / 安全扫描 / MQTT 三模块共用）
# ⚠️ 绝不能放 MEDIA_ROOT —— MEDIA_URL='/media/' 意味着其下文件无需认证即可公开访问，
#    而这里会存放压测报告、扫描 raw JSON（含源码路径与片段）、MQTT 消息 payload（可能含敏感数据）。
#    与 REPORTS_ROOT 同理，产物一律经签名端点下载。清理策略见清理命令 cleanup_task_runs。
TASK_RUNS_ROOT = config('TASK_RUNS_ROOT', default=os.path.join(BASE_DIR, 'private_task_runs'))

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Custom User Model
AUTH_USER_MODEL = 'users.User'

# DRF Settings
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'apps.users.auth.CookieJWTAuthentication',  # 优先 Cookie(httpOnly) 读 JWT，回退 Bearer 头
        'rest_framework_simplejwt.authentication.JWTAuthentication',  # 标准 Bearer 头（API 客户端）
        'rest_framework.authentication.TokenAuthentication',  # 保留Token认证（兼容）
        # Session 认证：豁免认证生命周期端点的 CSRF（防残留 Cookie 把登录 403 锁死），
        # 详见 apps/users/auth.py 的注释（2026-10-12 登录 403 事故）
        'apps.users.auth.AuthEndpointSafeSessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    # 统一使用 apps.core.pagination.StandardPagination（支持 ?page_size=n）
    # 此前用原生 PageNumberPagination，page_size 被静默忽略、固定每页 20 条，
    # 导致列表截断、全量导出只出第一页等问题（2026-09-01 修复）。
    'DEFAULT_PAGINATION_CLASS': 'apps.core.pagination.StandardPagination',
    'PAGE_SIZE': 20,
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ],
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
}


# JWT Settings
from datetime import timedelta

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=60),  # access_token 60分钟
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),  # refresh_token 7天
    'ROTATE_REFRESH_TOKENS': True,  # 刷新时轮换refresh_token
    'BLACKLIST_AFTER_ROTATION': True,  # 旧的refresh_token加入黑名单
    'UPDATE_LAST_LOGIN': True,  # 更新最后登录时间

    'ALGORITHM': 'HS256',
    'SIGNING_KEY': SECRET_KEY,
    'VERIFYING_KEY': None,
    'AUDIENCE': None,
    'ISSUER': None,
    'JWK_URL': None,
    'LEEWAY': 0,

    'AUTH_HEADER_TYPES': ('Bearer',),
    'AUTH_HEADER_NAME': 'HTTP_AUTHORIZATION',
    'USER_ID_FIELD': 'id',
    'USER_ID_CLAIM': 'user_id',
    'USER_AUTHENTICATION_RULE': 'rest_framework_simplejwt.authentication.default_user_authentication_rule',

    'AUTH_TOKEN_CLASSES': ('rest_framework_simplejwt.tokens.AccessToken',),
    'TOKEN_TYPE_CLAIM': 'token_type',
    'TOKEN_USER_CLASS': 'rest_framework_simplejwt.models.TokenUser',

    'JTI_CLAIM': 'jti',

    'SLIDING_TOKEN_REFRESH_EXP_CLAIM': 'refresh_exp',
    'SLIDING_TOKEN_LIFETIME': timedelta(minutes=5),
    'SLIDING_TOKEN_REFRESH_LIFETIME': timedelta(days=1),
}

# Cookie Secure 总开关（统一管理 CSRF 与 JWT 三类 Cookie）
# ⚠️ 只有当站点真正跑在 HTTPS 下才能为 True。若站点是纯 HTTP（如内网 http://ip:8090），
# 浏览器会直接丢弃带 Secure 的 Cookie：csrftoken 缺失 → 所有写操作被 CSRF 校验拦成 403，
# access_token/refresh_token 缺失 → 认证退化为 session 通道。故此处改为显式可配置。
COOKIE_SECURE = config('COOKIE_SECURE', default=not DEBUG, cast=bool)

# CSRF Settings - 根据DEBUG模式设置
if DEBUG:
    CSRF_USE_SESSIONS = False
    CSRF_COOKIE_HTTPONLY = False
    CSRF_COOKIE_SAMESITE = 'Lax'
else:
    # 注意：csrftoken（双提交 CSRF）Cookie 必须可被 JS 读取，故保持 httponly=False（Django 默认）；
    # 真正的会话令牌 access_token/refresh_token 由后端单独以 httponly=True 写入（review P2-1）。
    CSRF_COOKIE_HTTPONLY = False
    CSRF_COOKIE_SAMESITE = config('CSRF_COOKIE_SAMESITE', default='Strict')

CSRF_COOKIE_SECURE = COOKIE_SECURE

# CORS Settings
import socket

def get_local_ip():
    """获取本地IP地址"""
    try:
        # 创建socket连接来获取本地IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        local_ip = s.getsockname()[0]
        s.close()
        return local_ip
    except (OSError, socket.error) as e:
        import logging
        logging.getLogger(__name__).warning("获取本地IP失败: %s", e)
        return '127.0.0.1'

# 获取本地IP
LOCAL_IP = get_local_ip()


cors_origins_str = config('CORS_ALLOWED_ORIGINS', default='')
parsed_cors_origins = [s.strip() for s in cors_origins_str.split(',') if s.strip()]

if DEBUG:
    # 开发环境默认允许本地地址，同时合并环境变量里的配置
    # 优先使用环境变量配置的地址，确保服务器IP优先级最高
    # 额外允许的 CORS 来源通过 EXTRA_CORS_ORIGINS 环境变量配置（逗号分隔）
    extra_cors_origins = [s.strip() for s in config('EXTRA_CORS_ORIGINS', default='').split(',') if s.strip()]
    CORS_ALLOWED_ORIGINS = [
        *parsed_cors_origins,  # 环境变量配置的地址优先
        *extra_cors_origins,  # 额外 CORS 来源
        f"http://{LOCAL_IP}:3000",  # 自动添加本地IP地址
        f"http://{LOCAL_IP}:8080",  # 自动添加本地IP地址
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ]
    CORS_ALLOW_CREDENTIALS = True
    # 支持EventSource (SSE) 的额外CORS头部
    CORS_ALLOW_HEADERS = [
        'accept',
        'accept-encoding',
        'authorization',
        'content-type',
        'dnt',
        'origin',
        'user-agent',
        'x-csrftoken',
        'x-requested-with',
        'cache-control',  # 添加 SSE 需要的头部
    ]
else:
    # 生产环境 CORS 配置（fail-closed：未显式配置来源时不允许任何跨域，
    # 避免结合 SSE/凭证泄露；与 requirement_analysis 严格白名单保持一致，review P2-2）
    if parsed_cors_origins:
        # 如果配置了 CORS_ALLOWED_ORIGINS，使用配置的值
        CORS_ALLOWED_ORIGINS = parsed_cors_origins
    else:
        # 未配置时显式为空（不开放全部来源），仅同源可用
        CORS_ALLOWED_ORIGINS = []
        CORS_ALLOW_ALL_ORIGINS = False

    CORS_ALLOW_CREDENTIALS = True
    CORS_ALLOW_HEADERS = [
        'accept',
        'accept-encoding',
        'authorization',
        'content-type',
        'dnt',
        'origin',
        'user-agent',
        'x-csrftoken',
        'x-requested-with',
        'cache-control',  # 添加 SSE 需要的头部
    ]
    # SSE 需要的额外配置
    CORS_EXPOSE_HEADERS = ['Content-Type', 'Cache-Control']

# CSRF Settings
#
# ⚠️ 为什么需要白名单（2026-10-12 登录 403 事故）：
#   前端 vite 开发服务器的代理是 `changeOrigin: true`（见 frontend/vite.config.js），
#   它会把转发到 8000 的请求 Host 改写成 127.0.0.1:8000，而浏览器发出的 Origin 仍是
#   用户实际访问的地址（LAN IP / 反代域名）。Django 的 CSRF origin 校验同时比对
#   Origin == http(s)://Host 与 CSRF_TRUSTED_ORIGINS，两者都不匹配就 403。
#   → 用 LAN IP（如 http://192.168.2.168:3000）访问时，凡走 session 认证的 POST 都会 403。
#   除本白名单外，还需保证认证生命周期端点不受 session CSRF 约束（见
#   apps/users/auth.py::AuthEndpointSafeSessionAuthentication）。


def _csv_config(key):
    """读取逗号分隔的配置项，去空、去尾斜杠。"""
    return [s.strip().rstrip('/') for s in config(key, default='').split(',') if s.strip()]


def _dev_lan_origins(port):
    """DEBUG 下枚举本机局域网 IP，生成 http://<ip>:<port> 来源（多网卡/换 IP 免改配置）。"""
    import socket

    ips = set()
    try:
        # 主机名解析（可拿到多张网卡的地址）
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except Exception:
        pass
    try:
        # 取默认出口网卡地址（更贴近浏览器实际访问用的那个 IP）
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(('8.8.8.8', 80))
            ips.add(sock.getsockname()[0])
        finally:
            sock.close()
    except Exception:
        pass
    return [f'http://{ip}:{port}' for ip in sorted(ips) if ip and not ip.startswith('127.')]


CSRF_TRUSTED_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    # 额外来源（LAN IP / 反向代理域名，逗号分隔）：EXTRA_CSRF_TRUSTED_ORIGINS=http://a:3000,https://b.com
    *_csv_config('EXTRA_CSRF_TRUSTED_ORIGINS'),
]
if DEBUG:
    CSRF_TRUSTED_ORIGINS += _dev_lan_origins(3000)
CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(CSRF_TRUSTED_ORIGINS))  # 去重保序

# Spectacular Settings
SPECTACULAR_SETTINGS = {
    'TITLE': 'TestHub API',
    'DESCRIPTION': 'Test Case Management Platform API',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
}

# Celery / Channels / Cache 统一使用 REDIS_URL；生产环境强制配置（禁止内嵌弱密码默认），测试环境使用本地默认
REDIS_URL = _require_env('REDIS_URL', test_default='redis://127.0.0.1:6379/0')

# Celery Configuration
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True

# 任务队列路由
# ⚠️ 三模块的 A 类任务（压测 / 安全扫描）必须走 longrun 队列，绝不进默认 celery 队列 ——
#    本机 worker 是 --pool=solo --concurrency=1，一个长任务即可独占整条队列，
#    让 app_automation / pipeline / 环境健康检查全部饿死。
#    longrun 队列由 start_dev.bat 中的专用 worker 消费（独立进程，与默认队列互不影响）。
# 注意：MQTT 长监听不在此列 —— 它属 B 类，由视图直接拉起独立进程，永不进 Celery。
CELERY_TASK_ROUTES = {
    'apps.perf_testing.tasks.*': {'queue': 'longrun'},
    'apps.security_testing.tasks.*': {'queue': 'longrun'},
    'apps.automation_flow.tasks.*': {'queue': 'longrun'},
}

# 外部工具路径表（性能 / 安全 / MQTT 三模块共用，由 apps.core.tool_registry 消费）
# 留空表示不显式指定，由注册表按 which() → `python -m <module>` 顺序自动解析。
# ⚠️ 铁律 9：这里**只允许 pip 包**（装主 venv 或独立 venv 均可），
#    不登记任何需要下载 exe / 安装软件的工具（DAST 已整体砍掉，见方案 §1.2）。
EXTERNAL_TOOL_PATHS = {
    # SAST：独立 venv（依赖树含 opentelemetry 全家桶 + cryptography 50，绝不能进主 venv）
    'semgrep': config(
        'SEMGREP_PATH',
        default=os.path.join(BASE_DIR, 'venv-semgrep', 'Scripts', 'semgrep.exe'),
    ),
    # 以下是主 venv 内的 console script，留空走自动解析
    'bandit': '',
    'detect_secrets': '',
    'pip_audit': '',
    # Node 内置子命令（非 pip 包，但前端项目本身依赖 Node，符合铁律 9）
    'npm': '',
}

# ⚠️ 死配置，切勿依赖（2026-09-14 实测）：全仓无任何代码读取 CELERY_BEAT_SCHEDULE，
#    start_dev.bat 也没有拉起 `celery beat` 进程 —— 所以下面这条
#    environment-health-check（每 5 分钟）**从未执行过**。
#    真实调度器 = 自定义命令 `manage.py run_all_scheduled_tasks`（start_dev.bat 内，
#    --interval 60），新增定时任务请挂到它的主循环里（见 core/scheduler_state.py）。
CELERY_BEAT_SCHEDULE = {
    'environment-health-check': {
        'task': 'api_testing.health_check_all_environments',
        'schedule': 300.0,  # 每5分钟检查一次（当前无人调度，仅历史遗留）
    },
}

# 长任务维护开关（由 run_all_scheduled_tasks 主循环消费，非 Celery Beat）
# 产物清理默认关闭 —— 删除文件属危险操作，需显式开启后才每日自动执行
CLEANUP_TASK_RUNS_ENABLED = config('CLEANUP_TASK_RUNS_ENABLED', default=False, cast=bool)
CLEANUP_TASK_RUNS_DAYS = config('CLEANUP_TASK_RUNS_DAYS', default=30, cast=int)
# Finding 观测行裁剪**独立开关**且默认关闭 —— 它删的是 **DB 行**（不只磁盘），
# 刻意不搭在 CLEANUP_TASK_RUNS_ENABLED 上：否则"打开磁盘清理"会连带开始删数据库记录，
# 语义被悄悄放大。裁剪只删较老的观测行，代表行（Max id）始终保留（见 C6 方案）。
CLEANUP_FINDINGS_ENABLED = config('CLEANUP_FINDINGS_ENABLED', default=False, cast=bool)
CLEANUP_FINDINGS_KEEP_OBSERVATIONS = config(
    'CLEANUP_FINDINGS_KEEP_OBSERVATIONS', default=5, cast=int,
)
# 僵尸任务判定默认开启 —— 只改状态不改数据，判据保守（30 分钟无心跳 / 60 分钟未被领取）
MARK_ZOMBIE_RUNS_ENABLED = config('MARK_ZOMBIE_RUNS_ENABLED', default=True, cast=bool)

# Channels Configuration
CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {
            'hosts': [REDIS_URL],
        },
    },
}

# Cache Configuration
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'unique-snowflake',
        'TIMEOUT': 300,  # 默认缓存超时5分钟
    }
}

# Email Configuration
EMAIL_BACKEND = 'apps.api_testing.custom_email_backend.CustomEmailBackend'
EMAIL_HOST = config('EMAIL_HOST', default='smtp.gmail.com')
EMAIL_PORT = config('EMAIL_PORT', default=587, cast=int)
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=True, cast=bool)
EMAIL_USE_SSL = config('EMAIL_USE_SSL', default=False, cast=bool)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='webmaster@localhost')

# For 163 email with SSL, you might need this setting
EMAIL_TIMEOUT = 30

# 确保日志目录存在
log_dir = os.path.join(BASE_DIR, 'logs')
os.makedirs(log_dir, exist_ok=True)

# Logging
# 日志轮转参数（可用环境变量覆盖）：
#   LOG_MAX_BYTES=52428800 → 单个日志文件上限(默认 50MB)，超过即滚动
#   LOG_BACKUP_COUNT=5     → 保留的历史备份数(默认 5)，超出自动删除最旧的
# 注：daphne/celery/scheduler 多个进程会写同一个 app.log，轮转瞬间存在极小的竞态，
#     演示/内网场景可接受；supervisor 层面对各服务 stdout/stderr 另有独立轮转做兜底。
LOG_MAX_BYTES = config('LOG_MAX_BYTES', default=50 * 1024 * 1024, cast=int)
LOG_BACKUP_COUNT = config('LOG_BACKUP_COUNT', default=5, cast=int)

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'file': {
            'level': 'INFO',
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': os.path.join(log_dir, 'app.log'),
            'maxBytes': LOG_MAX_BYTES,
            'backupCount': LOG_BACKUP_COUNT,
            'encoding': 'utf-8',
            'formatter': 'verbose',
        },
        'error_file': {
            'level': 'ERROR',
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': os.path.join(log_dir, 'error.log'),
            'maxBytes': LOG_MAX_BYTES,
            'backupCount': max(2, LOG_BACKUP_COUNT - 2),
            'encoding': 'utf-8',
            'formatter': 'verbose',
        },
        'console': {
            'level': 'DEBUG',
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'loggers': {
        # 其他具体模块的 logger 配置
        'django': {
            'handlers': ['file', 'error_file', 'console'],
            'level': 'INFO',
            'propagate': True,
        },
        'apps.api_testing.views': {
            'handlers': ['file', 'error_file', 'console'],
            'level': 'INFO',
            'propagate': True,
        },
        'apps.data_factory.tools.json_tools': {
            'handlers': ['file', 'error_file', 'console'],
            'level': 'INFO',
            'propagate': False,
        },
        'apps.data_factory.tools.encoding_tools': {
            'handlers': ['file', 'error_file', 'console'],
            'level': 'INFO',
            'propagate': False,
        },
        'apps.data_factory.tools': {
            'handlers': ['file', 'error_file', 'console'],
            'level': 'INFO',
            'propagate': True,
        },
    },
    'root': {
        'handlers': ['file', 'error_file', 'console'],
        'level': 'INFO',
        # 'propagate': True,
    },
}

# 指定simpleui默认的主题,指定一个文件名，相对路径就从simpleui的theme目录读取
SIMPLEUI_DEFAULT_THEME = 'admin.lte.css'
# 是否显示图标
SIMPLEUI_DEFAULT_ICON = True
# 是否关闭登录页粒子效果
SIMPLEUI_LOGIN_PARTICLES = True
# 后台管理首页，可以是url或者html文件
# SIMPLEUI_HOME_PAGE = 'https://www.baidu.com/'  # 后面可以扩展为大屏显示做统计
# 自定义首页标题
# SIMPLEUI_HOME_TITLE = 'Dashboard'
# # 自定义首页图标 首页图标,支持element-ui和fontawesome的图标，参考https://fontawesome.com/icons图标
# SIMPLEUI_HOME_ICON = 'fa fa-gauge'
# 设置simpleui 点击首页图标跳转的地址
# 不要写死 IP/端口：本地开发(Debug=True)前端跑在 3000，生产由 Nginx 同源托管前端，
# 直接用 '/' 即可（访问 admin 的同一地址的根路径就是前端界面）。
# 需要指向独立域名/端口时，用环境变量覆盖：SIMPLEUI_INDEX=http://xxx:8090
SIMPLEUI_INDEX = config(
    'SIMPLEUI_INDEX',
    default=('http://localhost:3000' if DEBUG else '/'),
)
# 自定义后台的Logo：留空则使用 simpleui 自带的本地 logo。
# （原来指向 https://static.djangoproject.com/... 外网图标，内网环境加载不出来还会拖慢后台首屏）
SIMPLEUI_LOGO = config('SIMPLEUI_LOGO', default='')
# 是否显示首页信息
SIMPLEUI_HOME_INFO = False
# 是否显示快捷入口
SIMPLEUI_HOME_QUICK = True
# 是否显示最近动作
SIMPLEUI_HOME_ACTION = True
# 使用分析
SIMPLEUI_ANALYSIS = False
# 离线模式
SIMPLEUI_STATIC_OFFLINE = True
# True或None 默认显示加载遮罩层，指定为False 不显示遮罩层。默认显示
SIMPLEUI_LOADING = True
# 设置菜单icon，参考https://element.eleme.cn/#/zh-CN/component/icon
SIMPLEUI_ICON = {
    # 一级菜单项
    '测试执行管理': 'el-icon-s-tools',
    '用户管理': 'el-icon-user-solid',
    '令牌黑名单': 'el-icon-warning-outline',
    '接口测试': 'el-icon-s-platform',
    '智能助手': 'el-icon-chat-dot-round',
    '用例评审管理': 'el-icon-edit-outline',
    '认证令牌': 'el-icon-key',
    '认证和授权': 'el-icon-s-check',
    '需求分析': 'el-icon-notebook-2',

    # 二级菜单项
    '测试执行': 'el-icon-s-operation',
    '测试执行历史': 'el-icon-time',
    '测试执行用例': 'el-icon-document',
    '测试计划': 'el-icon-document-checked',
    '用户': 'el-icon-user',
    '用户配置': 'el-icon-setting',
    'Blacklisted Tokens': 'el-icon-warning-outline',
    'Outstanding Tokens': 'el-icon-s-custom',
    'API请求': 'el-icon-s-promotion',
    'API集合': 'el-icon-s-grid',
    'API项目': 'el-icon-s-custom',
    '任务执行日志': 'el-icon-s-data',
    '定时任务': 'el-icon-time',
    '测试套件': 'el-icon-suitcase',
    '环境变量': 'el-icon-school',
    '请求历史': 'el-icon-odometer',
    '智能助手会话': 'el-icon-chat-dot-round',
    '智能助手消息': 'el-icon-message',
    '测试用例评审': 'el-icon-check',
    '评审分配': 'el-icon-guide',
    '评审意见': 'el-icon-s-custom',
    '评审模板': 'el-icon-document',
    'Tokens': 'el-icon-key',
    '组': 'el-icon-s-custom',
    '业务需求': 'el-icon-document-checked',
    '分析任务': 'el-icon-stopwatch',
    '生成的测试用例': 'el-icon-document',
    '需求文档': 'el-icon-document',
}

# ---------------------------------------------------------------------------
# AI 页面内容回传上限（2026-11-23）
# 仅用于「兜底路径」——即 AgentHistoryList 结构化抽取失败时 str(history) 的截断长度。
# 主路径走 ai_agent.extract_structured_page_content 抽取的页面文本，不受此值影响。
# 结构化抽取拿不到内容时 str(history) 是浏览器动作日志，业务价值低，故默认收紧到 12000。
AI_PAGE_CONTENT_LIMIT = config('AI_PAGE_CONTENT_LIMIT', default=12000, cast=int)

# 开发环境，暂时禁用迁移历史检查
# SILENCED_SYSTEM_CHECKS = ['django.db.migrations.InconsistentMigrationHistory']
