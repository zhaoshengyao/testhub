"""自定义 JWT 认证：优先从 httpOnly Cookie 读取 access_token，回退到 Authorization Bearer 头。

目的：
- 浏览器侧可将 JWT 存于 httpOnly + Secure + SameSite Cookie（配合 axios withCredentials），
  避免令牌明文落入 localStorage 被 XSS 窃取（review P1-7）。
- 第三方 API 客户端仍可用标准的 Authorization: Bearer <token> 头，向后兼容（含后端测试）。
"""
from rest_framework_simplejwt.authentication import JWTAuthentication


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
