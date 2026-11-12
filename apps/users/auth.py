"""自定义 JWT 认证：优先从 httpOnly Cookie 读取 access_token，回退到 Authorization Bearer 头。

目的：
- 浏览器侧可将 JWT 存于 httpOnly + Secure + SameSite Cookie（配合 axios withCredentials），
  避免令牌明文落入 localStorage 被 XSS 窃取（review P1-7）。
- 第三方 API 客户端仍可用标准的 Authorization: Bearer <token> 头，向后兼容（含后端测试）。
"""
from rest_framework.authentication import SessionAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication

from backend.middleware import _CSRF_EXEMPT_PATHS


class CookieJWTAuthentication(JWTAuthentication):
    """从 Cookie 读取 access_token；无 Cookie 时回退到标准 Bearer 头。"""

    def authenticate(self, request):
        header = self.get_header(request)
        if header is None:
            # 无 Authorization 头，尝试从 httpOnly Cookie 读取
            raw_token = request.COOKIES.get('access_token')
            if raw_token is None:
                return None
            validated_token = self.get_validated_token(raw_token)
            return self.get_user(validated_token), validated_token
        # 有 Authorization 头，走标准 Bearer 流程
        return super().authenticate(request)


class AuthEndpointSafeSessionAuthentication(SessionAuthentication):
    """SessionAuthentication 的收窄版：认证生命周期端点不做 session CSRF 校验。

    为什么需要（2026-10-12 登录 403 锁死事故）：
    `CookieAuthCSRFMiddleware` 已豁免 login/register/token-refresh/logout（注释写明
    "避免残留过期 Cookie 时用户被 403 锁死，无法自救"），但 DRF 的
    `SessionAuthentication.enforce_csrf()` 会在浏览器**仍持有 sessionid** 时，对这几个
    端点再校验一次 Origin/Referer：
      - 前端经 vite 代理访问时 `changeOrigin: true` 会把 Host 改写成 127.0.0.1:8000，
        而浏览器发送的 Origin 仍是真实来源（如 http://192.168.2.168:3000）；
      - Django 的 CSRF origin 校验要求 Origin ∈ CSRF_TRUSTED_ORIGINS，
        于是 LAN IP / 反向代理域名访问必然 403，且**连登录页都进不去**（实测 112 字节
        `{"detail":"CSRF Failed: Origin checking failed - ..."}`）。

    此处复用 `_CSRF_EXEMPT_PATHS`（与中间件**同一处定义**，避免同一语义写两遍）：
    豁免仅限认证生命周期端点，其余端点的 session CSRF 双提交校验照旧生效。
    """

    def authenticate(self, request):
        user = getattr(request._request, 'user', None)
        if not user or not user.is_active:
            return None
        if request.path in _CSRF_EXEMPT_PATHS:
            return (user, None)
        self.enforce_csrf(request)
        return (user, None)
