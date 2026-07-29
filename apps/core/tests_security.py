"""SSRF 防护工具测试（apps.core.security）"""

from unittest.mock import patch, MagicMock

from django.test import TestCase

from apps.core.security import (
    validate_url_scheme,
    validate_ssrf_url,
    safe_http_get,
    safe_http_post,
    UnsafeUrlScheme,
)


class ValidateUrlSchemeTests(TestCase):
    def test_allows_http_and_https(self):
        for url in ('http://example.com', 'https://example.com/path?x=1',
                    'https://192.168.1.1:8080/api', 'http://[::1]:9000'):
            with self.subTest(url=url):
                parsed = validate_url_scheme(url)
                self.assertTrue(parsed.netloc)

    def test_rejects_dangerous_schemes(self):
        dangerous = [
            'file:///etc/passwd',
            'gopher://169.254.169.254/',
            'ftp://internal/secret',
            'dict://attacker:11211/',
            'javascript:alert(1)',
            'data:text/html,<script>alert(1)</script>',
            'php://filter/resource=index.php',
        ]
        for url in dangerous:
            with self.subTest(url=url):
                with self.assertRaises(UnsafeUrlScheme):
                    validate_url_scheme(url)

    def test_rejects_empty_and_missing_scheme(self):
        for url in ('', None, '   '):
            with self.subTest(url=url):
                with self.assertRaises(UnsafeUrlScheme):
                    validate_url_scheme(url)

    def test_rejects_missing_netloc(self):
        with self.assertRaises(UnsafeUrlScheme):
            validate_url_scheme('http://')
        with self.assertRaises(UnsafeUrlScheme):
            validate_url_scheme('https:')


class ValidateSsrfUrlTests(TestCase):
    def test_blocks_metadata_even_when_private_allowed(self):
        # 云元数据无论是否允许私网都必须拦截（SSRF 高危）
        with self.assertRaises(UnsafeUrlScheme):
            validate_ssrf_url('http://169.254.169.254/latest/meta-data/', allow_private=True)
        with self.assertRaises(UnsafeUrlScheme):
            validate_ssrf_url('http://169.254.169.254/', allow_private=False)

    def test_blocks_private_by_default(self):
        for url in ('http://192.168.1.1/admin', 'http://10.0.0.5:8080/api',
                    'http://127.0.0.1:9000', 'http://172.16.0.1/x'):
            with self.subTest(url=url):
                with self.assertRaises(UnsafeUrlScheme):
                    validate_ssrf_url(url)

    def test_allows_private_when_explicit(self):
        # 自托管 LLM（如本机 Ollama）应被允许
        for url in ('http://localhost:11434', 'http://192.168.1.100:8000/v1'):
            with self.subTest(url=url):
                parsed = validate_ssrf_url(url, allow_private=True)
                self.assertTrue(parsed.netloc)

    def test_allows_public(self):
        # 公共地址（离线无法解析时亦视为允许，避免误杀）
        parsed = validate_ssrf_url('https://api.openai.com/v1/chat/completions')
        self.assertTrue(parsed.netloc)


class SafeHttpWrapperTests(TestCase):
    @patch('apps.core.security.requests.get')
    def test_safe_http_get_allows_http(self, mock_get):
        safe_http_get('http://example.com', timeout=5)
        mock_get.assert_called_once()

    @patch('apps.core.security.requests.get')
    def test_safe_http_get_blocks_file_scheme(self, mock_get):
        with self.assertRaises(UnsafeUrlScheme):
            safe_http_get('file:///etc/passwd')
        mock_get.assert_not_called()

    @patch('apps.core.security.requests.post')
    def test_safe_http_post_allows_https(self, mock_post):
        safe_http_post('https://example.com/api', json={'a': 1})
        mock_post.assert_called_once()

    @patch('apps.core.security.requests.post')
    def test_safe_http_post_blocks_gopher(self, mock_post):
        with self.assertRaises(UnsafeUrlScheme):
            safe_http_post('gopher://169.254.169.254/')
        mock_post.assert_not_called()

    @patch('apps.core.security.requests.get')
    def test_safe_http_get_blocks_private_redirect_target(self, mock_get):
        # 首次响应 302 跳转到私网/元数据，二次校验应拦截，且不发起第二跳请求
        redirect = MagicMock()
        redirect.is_redirect = True
        redirect.headers = {'Location': 'http://169.254.169.254/secret'}
        mock_get.return_value = redirect
        with self.assertRaises(UnsafeUrlScheme):
            safe_http_get('http://public.example.com/start', allow_private=False)
        mock_get.assert_called_once()


class CookieAuthCSRFMiddlewareTests(TestCase):
    """P2-1：收窄 CSRF 豁免范围 —— Cookie 认证路径仍需双提交校验，Bearer/匿名放行。"""

    def setUp(self):
        from apps.users.models import User
        from rest_framework_simplejwt.tokens import RefreshToken
        self.user = User.objects.create_user(username='csrf_user', password='pass')
        refresh = RefreshToken.for_user(self.user)
        self.access_cookie = str(refresh.access_token)

    def _client(self, csrf_cookie=False):
        from django.test import Client
        client = Client()
        client.cookies['access_token'] = self.access_cookie
        if csrf_cookie:
            client.cookies['csrftoken'] = 'csrfvalue123'
        return client

    def test_cookie_auth_post_requires_csrf(self):
        # 有 access_token Cookie、无 X-CSRFToken → CsrfViewMiddleware 应拦截（403）
        client = self._client()
        resp = client.post('/api/projects/', {'name': 'csrf-test'})
        self.assertEqual(resp.status_code, 403)

    def test_cookie_auth_post_with_csrf_passes(self):
        # 有 access_token Cookie 且双提交 X-CSRFToken 匹配 → 通过（非 403，CSRF 已满足）
        client = self._client(csrf_cookie=True)
        resp = client.post('/api/projects/', {'name': 'csrf-test'}, HTTP_X_CSRFTOKEN='csrfvalue123')
        self.assertNotEqual(resp.status_code, 403)

    def test_bearer_auth_post_skips_csrf(self):
        # Authorization: Bearer 路径天然抗 CSRF，中间件应跳过校验
        from rest_framework.test import APIClient
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {self.access_cookie}')
        resp = client.post('/api/projects/', {'name': 'bearer-test'})
        self.assertNotEqual(resp.status_code, 403)
