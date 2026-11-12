"""认证端点 CSRF 回归测试（2026-10-12 登录 403 锁死事故）。

事故复盘：
- 浏览器访问前端用的是 LAN IP（http://192.168.2.168:3000），vite 代理 `changeOrigin: true`
  把转发请求的 Host 改写成 127.0.0.1:8000，浏览器 Origin 仍是 LAN IP；
- 用户浏览器残留 Django `sessionid`（历史登录时 `login(request, user)` 种下的），
  DRF 认证链走到 `SessionAuthentication` → `enforce_csrf()` 对 **/api/auth/login/** 也做
  Origin 校验 → Origin ∉ CSRF_TRUSTED_ORIGINS → 403（112 字节）→ 登录页进不去、无法自救。

修复：`apps/users/auth.py::AuthEndpointSafeSessionAuthentication` 让认证生命周期端点
（复用 `backend.middleware._CSRF_EXEMPT_PATHS`）跳过 session CSRF；其余端点照旧强校验。
"""
from django.contrib.auth import get_user_model
from django.test import Client, TestCase

User = get_user_model()

LAN_ORIGIN = 'http://192.168.2.168:3000'


class AuthEndpointCsrfTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='csrf_probe', password='Probe-pass-123')

    def _client_with_residual_session(self):
        """模拟"浏览器里还留着有效的 sessionid"，并拿到 csrftoken Cookie。"""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get('/api/auth/me/')  # 触发下发 csrftoken Cookie
        return client

    def _login(self, client, origin=None, csrf_header=True):
        headers = {}
        if origin:
            headers['HTTP_ORIGIN'] = origin
            headers['HTTP_REFERER'] = origin + '/'
        if csrf_header and 'csrftoken' in client.cookies:
            headers['HTTP_X_CSRFTOKEN'] = client.cookies['csrftoken'].value
        return client.post(
            '/api/auth/login/',
            {'username': 'csrf_probe', 'password': 'Probe-pass-123'},
            content_type='application/json', **headers)

    def test_login_works_with_residual_session_and_lan_origin(self):
        """核心回归：残留 session + LAN Origin（含正确双提交头）不得 403。"""
        client = self._client_with_residual_session()
        resp = self._login(client, origin=LAN_ORIGIN)
        self.assertEqual(resp.status_code, 200, resp.content.decode('utf-8', 'replace'))
        self.assertIn('access', resp.json())

    def test_login_works_with_residual_session_and_no_csrf_token(self):
        """残留 session 但前端没带 X-CSRFToken 时也不得锁死登录。"""
        client = self._client_with_residual_session()
        resp = self._login(client, origin=LAN_ORIGIN, csrf_header=False)
        self.assertEqual(resp.status_code, 200, resp.content.decode('utf-8', 'replace'))

    def test_login_works_without_session(self):
        """匿名场景（无残留 Cookie）不受影响。"""
        resp = self._login(Client(enforce_csrf_checks=True), origin=LAN_ORIGIN)
        self.assertEqual(resp.status_code, 200)

    def test_non_auth_endpoint_still_enforces_session_csrf(self):
        """反向断言：非认证生命周期端点仍必须做 session CSRF 校验（未被整体放开）。"""
        client = self._client_with_residual_session()
        resp = client.post('/api/users/',
                           {'username': 'x', 'password': 'y'},
                           content_type='application/json',
                           HTTP_ORIGIN=LAN_ORIGIN,
                           HTTP_REFERER=LAN_ORIGIN + '/')
        self.assertEqual(resp.status_code, 403, resp.content.decode('utf-8', 'replace'))
        self.assertIn('CSRF', resp.content.decode('utf-8', 'replace'))

    def test_refresh_endpoint_is_exempt_too(self):
        """token/refresh 同样豁免：否则过期 Cookie 会让用户连刷新都做不了。"""
        from backend.middleware import _CSRF_EXEMPT_PATHS

        self.assertIn('/api/auth/token/refresh/', _CSRF_EXEMPT_PATHS)
        self.assertIn('/api/auth/login/', _CSRF_EXEMPT_PATHS)
