"""CSRF 收窄中间件（替换原先对全 /api/ 全局豁免的 DisableCSRFMiddleware）。

设计目标（纵深防御，兼容 JWT-in-Cookie 与 Authorization: Bearer 两种认证）：
- 安全方法（GET/HEAD/OPTIONS/TRACE）天然不受 CSRF 影响，跳过。
- 携带 ``Authorization: Bearer`` 头的请求：自定义头跨站无法设置（且受 CORS 约束），
  本身抗 CSRF，跳过校验。
- 匿名请求（无 access_token Cookie，如登录/注册/登出）：跳过校验。
- 仅当请求处于「Cookie 认证路径」（存在 access_token Cookie、无 Bearer 头）时，
  校验双提交 CSRF：要求请求头 X-CSRFToken 与 Cookie csrftoken 一致。
  DRF API 视图默认 csrf_exempt，Django CsrfViewMiddleware 不会对其生效，
  故此处直接校验（review P2-1）。前端 axios 已配置 xsrfCookieName/xsrfHeaderName，
  会自动读取 csrftoken Cookie 并回传 X-CSRFToken。

对每个 /api/ 响应确保下发 csrftoken Cookie（httponly=False 以便前端读取双提交；
与 httponly 的 JWT Cookie 区分）。CSRF_COOKIE_HTTPONLY 须为 False（Django 默认）。
"""
import hmac
import logging

from django.conf import settings
from django.http import HttpResponseForbidden
from django.middleware.csrf import get_token
from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger(__name__)

_SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS', 'TRACE'})

# 认证生命周期端点豁免（review P2-1）：
# - 这些端点被跨站强制调用的危害极低（强制登出仅骚扰、强制刷新读不到响应）；
# - 反之若不豁免，浏览器残留过期 JWT Cookie 而 csrftoken 丢失时，
#   登录/刷新都会被 403 拦截，用户将无法自救（锁死）。
_CSRF_EXEMPT_PATHS = frozenset({
    '/api/auth/login/',
    '/api/auth/register/',
    '/api/auth/token/refresh/',
    '/api/auth/logout/',
})


class CookieAuthCSRFMiddleware(MiddlewareMixin):
    """收窄 CSRF 豁免范围：仅对 Bearer / 匿名 / 安全方法放行；Cookie 认证路径校验双提交 CSRF。"""

    def process_request(self, request):
        if not request.path.startswith('/api/'):
            # 非 API 路径保持 Django 默认 CSRF 行为（如 admin）
            return
        if request.method in _SAFE_METHODS:
            return
        if request.path in _CSRF_EXEMPT_PATHS:
            # 认证生命周期端点豁免，避免残留过期 Cookie 时用户被 403 锁死
            return
        auth = request.META.get('HTTP_AUTHORIZATION', '')
        if auth.lower().startswith('bearer '):
            # Bearer 路径天然抗 CSRF
            return
        # 无 JWT Cookie（匿名，如登录/注册/登出）→ 跳过；仅 Cookie 认证路径需校验
        if not request.COOKIES.get('access_token'):
            return
        # Cookie 认证路径：双提交 CSRF 校验（X-CSRFToken 头 vs csrftoken Cookie）。
        cookie_token = request.COOKIES.get('csrftoken')
        header_token = request.META.get('HTTP_X_CSRFTOKEN')
        if not cookie_token or not header_token or not hmac.compare_digest(cookie_token, header_token):
            logger.warning(
                'CSRF 双提交校验失败（路径=%s，缺 csrftoken Cookie 或 X-CSRFToken 头不匹配）',
                request.path,
            )
            return HttpResponseForbidden('CSRF 校验失败')

    def process_response(self, request, response):
        if request.path.startswith('/api/'):
            # 确保下发 csrftoken Cookie（双提交 CSRF 所需，前端 axios 自动读取并回传为 X-CSRFToken）
            if not request.COOKIES.get('csrftoken') and 'csrftoken' not in response.cookies:
                token = get_token(request)
                response.set_cookie(
                    'csrftoken', token,
                    max_age=settings.CSRF_COOKIE_AGE,
                    domain=settings.CSRF_COOKIE_DOMAIN,
                    path=settings.CSRF_COOKIE_PATH,
                    secure=settings.CSRF_COOKIE_SECURE,
                    httponly=False,  # 必须可被 JS 读取才能完成双提交
                    samesite=settings.CSRF_COOKIE_SAMESITE,
                )
        return response
