"""
ASGI config for backend project.
支持 Daphne (WebSocket) 和 runserver (仅 HTTP) 两种模式
"""

import os
import logging

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')

django_asgi_app = get_asgi_application()

logger = logging.getLogger(__name__)

try:
    from channels.auth import AuthMiddlewareStack
    from channels.routing import ProtocolTypeRouter, URLRouter
    from backend import routing as websocket_routing
    from apps.core.ws_protocol import JWTCookieAuthMiddleware

    application = ProtocolTypeRouter({
        "http": django_asgi_app,
        # JWT Cookie 中间件包在 AuthMiddlewareStack 之内、紧贴 URLRouter：
        # 优先用 httpOnly Cookie 的 access_token 填充 scope['user']，session 兜底，
        # 使 TaskRunConsumer.require_auth=True 能真正生效（P3）。
        "websocket": AuthMiddlewareStack(
            JWTCookieAuthMiddleware(
                URLRouter(websocket_routing.websocket_urlpatterns)
            )
        ),
    })
    logger.info("ASGI 已启用 WebSocket 支持 (需通过 Daphne 启动)")
except ImportError:
    application = django_asgi_app
    logger.warning("channels 未安装，WebSocket 不可用，仅支持 HTTP")
except Exception as e:
    application = django_asgi_app
    logger.warning(f"WebSocket 初始化失败: {e}，降级为仅 HTTP 模式")