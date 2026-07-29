"""Swagger / OpenAPI 规范抓取测试

覆盖:
- fetch_openapi_spec：JSON / YAML 解析、非规范文本报错、SSRF 协议拒绝
- discover_openapi_spec：常见路径探测
- ApiProjectViewSet.discover_swagger 视图端点（成功 / 缺参 / 探测失败）
"""

import json
from unittest.mock import patch, MagicMock

from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework import status

from apps.core.security import UnsafeUrlScheme
from django.contrib.auth import get_user_model

User = get_user_model()


def _mock_resp(text, headers=None):
    r = MagicMock()
    r.text = text
    r.headers = headers or {}
    r.raise_for_status.return_value = None
    return r


class OpenApiFetchTests(TestCase):
    def test_fetch_json_spec(self):
        spec = {'swagger': '2.0', 'info': {'title': 'T'}, 'paths': {'/a': {'get': {}}}}
        with patch('apps.api_testing.openapi_fetch.safe_http_get',
                   return_value=_mock_resp(json.dumps(spec), {'Content-Type': 'application/json'})):
            from apps.api_testing.openapi_fetch import fetch_openapi_spec
            out = fetch_openapi_spec('https://x/api-docs')
        self.assertEqual(out['swagger'], '2.0')

    def test_fetch_yaml_spec(self):
        yaml_text = "openapi: '3.0.0'\ninfo:\n  title: Y\npaths:\n  /b:\n    get: {}\n"
        with patch('apps.api_testing.openapi_fetch.safe_http_get',
                   return_value=_mock_resp(yaml_text)):
            from apps.api_testing.openapi_fetch import fetch_openapi_spec
            out = fetch_openapi_spec('https://x/openapi.yaml')
        self.assertEqual(out['openapi'], '3.0.0')

    def test_fetch_invalid_raises(self):
        with patch('apps.api_testing.openapi_fetch.safe_http_get',
                   return_value=_mock_resp('<html>not a spec</html>')):
            from apps.api_testing.openapi_fetch import fetch_openapi_spec
            with self.assertRaises(ValueError):
                fetch_openapi_spec('https://x/')

    def test_fetch_ssrf_rejected(self):
        with patch('apps.api_testing.openapi_fetch.safe_http_get',
                   side_effect=UnsafeUrlScheme('file not allowed')):
            from apps.api_testing.openapi_fetch import fetch_openapi_spec
            with self.assertRaises(UnsafeUrlScheme):
                fetch_openapi_spec('file:///etc/passwd')

    def test_discover_openapi_spec(self):
        spec = {'openapi': '3.0.0', 'info': {'title': 'D'}, 'paths': {'/c': {'get': {}}}}
        side = [
            _mock_resp('<html>no</html>'),  # 根路径不是规范
            _mock_resp(json.dumps(spec), {'Content-Type': 'application/json'}),  # /v3/api-docs 命中
        ]
        with patch('apps.api_testing.openapi_fetch.safe_http_get', side_effect=side):
            from apps.api_testing.openapi_fetch import discover_openapi_spec
            url, out = discover_openapi_spec('https://x.com')
        self.assertEqual(url, 'https://x.com/v3/api-docs')
        self.assertEqual(out['openapi'], '3.0.0')

    def test_discover_not_found_raises(self):
        side = [_mock_resp('<html>no</html>') for _ in range(10)]
        with patch('apps.api_testing.openapi_fetch.safe_http_get', side_effect=side):
            from apps.api_testing.openapi_fetch import discover_openapi_spec
            with self.assertRaises(ValueError):
                discover_openapi_spec('https://x.com')

    def test_looks_like_spec(self):
        from apps.api_testing.openapi_fetch import _looks_like_spec
        self.assertTrue(_looks_like_spec({'paths': {'/x': {}}}))
        self.assertTrue(_looks_like_spec({'swagger': '2.0'}))
        self.assertTrue(_looks_like_spec({'openapi': '3.0.0'}))
        self.assertFalse(_looks_like_spec({'foo': 'bar'}))
        self.assertFalse(_looks_like_spec('not dict'))


class DiscoverSwaggerActionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='disc_user', password='p')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_discover_success(self):
        spec = {'openapi': '3.0.0', 'info': {'title': 'Pet', 'version': '1.0'},
                'paths': {'/a': {}, '/b': {}}}
        with patch('apps.api_testing.openapi_fetch.discover_openapi_spec',
                   return_value=('https://x/openapi.json', spec)):
            resp = self.client.post(
                '/api/api-testing/projects/discover-swagger/',
                {'base_url': 'https://x.com'}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['swagger_url'], 'https://x/openapi.json')
        self.assertEqual(resp.data['path_count'], 2)
        self.assertEqual(resp.data['title'], 'Pet')
        self.assertEqual(resp.data['version'], '1.0')

    def test_discover_missing_base_url(self):
        resp = self.client.post('/api/api-testing/projects/discover-swagger/', {}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_discover_failure_returns_400(self):
        with patch('apps.api_testing.openapi_fetch.discover_openapi_spec',
                   side_effect=ValueError('not found')):
            resp = self.client.post(
                '/api/api-testing/projects/discover-swagger/',
                {'base_url': 'https://x.com'}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
