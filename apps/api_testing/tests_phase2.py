"""AI 接口分析服务（analyze_api_requests）测试

mock LLM 调用，验证：
- 无 AIServiceConfig / api_key 为空 → 跳过
- LLM 返回有效 JSON → 写回 patch（name/description/assertions），auth_dep 被剔除
- LLM 异常 → 写「[AI 分析失败，待手动补全]」且不抛异常
"""

import json
from unittest.mock import patch, MagicMock

from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model

User = get_user_model()


@override_settings(IS_TESTING=True)
class AnalyzeApiRequestsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='api_an', password='pass')
        from apps.api_testing.models import ApiRequest, AIServiceConfig
        self.ApiRequest = ApiRequest
        self.AIServiceConfig = AIServiceConfig
        self.req1 = ApiRequest.objects.create(
            name='POST /api/login', method='POST', url='https://x/api/login',
            created_by=self.user)
        self.req2 = ApiRequest.objects.create(
            name='GET /api/users', method='GET', url='https://x/api/users',
            created_by=self.user)

    def _cfg(self, api_key='sk-123'):
        return self.AIServiceConfig.objects.create(
            name='desc', service_type='deepseek', role='description',
            api_key=api_key, base_url='https://llm', model_name='m',
            is_active=True, created_by=self.user)

    def _mock_resp(self, content):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = {'choices': [{'message': {'content': content}}]}
        return resp

    def test_no_config_skip(self):
        from apps.api_testing.services import analyze_api_requests
        with patch('apps.api_testing.services.requests.post') as m:
            res = analyze_api_requests([self.req1.id, self.req2.id])
        self.assertTrue(res['skipped'])
        m.assert_not_called()

    def test_empty_api_key_skip(self):
        self._cfg(api_key='')
        from apps.api_testing.services import analyze_api_requests
        with patch('apps.api_testing.services.requests.post') as m:
            res = analyze_api_requests([self.req1.id, self.req2.id])
        self.assertTrue(res['skipped'])
        m.assert_not_called()

    def test_success_patch_excludes_auth_dep(self):
        self._cfg()
        content = json.dumps([
            {'id': self.req1.id, 'patch': {
                'name': '用户登录',
                'description': '登录接口 [需登录态]',
                'assertions': [{'type': 'status_code', 'expected': 200, 'enabled': True}]}},
            # req2 仅含 auth_dep（模型无此字段）→ 应被剔除且不应抛 FieldError
            {'id': self.req2.id, 'patch': {'auth_dep': 'Bearer'}},
        ])
        from apps.api_testing.services import analyze_api_requests
        with patch('apps.api_testing.services.requests.post',
                   return_value=self._mock_resp(content)):
            res = analyze_api_requests([self.req1.id, self.req2.id])
        self.assertEqual(res['analyzed'], 2)
        self.req1.refresh_from_db()
        self.req2.refresh_from_db()
        self.assertEqual(self.req1.name, '用户登录')
        self.assertIn('[需登录态]', self.req1.description)
        # req2 仅 auth_dep 被剔除 → name 保持原值（无 FieldError）
        self.assertEqual(self.req2.name, 'GET /api/users')

    def test_name_patch_still_applied(self):
        """auth_dep 被剔除，但同 patch 中的合法字段（name）仍应写回。"""
        self._cfg()
        content = json.dumps([
            {'id': self.req2.id, 'patch': {
                'name': '获取用户列表', 'auth_dep': 'Bearer'}},
        ])
        from apps.api_testing.services import analyze_api_requests
        with patch('apps.api_testing.services.requests.post',
                   return_value=self._mock_resp(content)):
            analyze_api_requests([self.req2.id])
        self.req2.refresh_from_db()
        self.assertEqual(self.req2.name, '获取用户列表')

    def test_llm_error_marks_failure(self):
        self._cfg()
        from apps.api_testing.services import analyze_api_requests
        with patch('apps.api_testing.services.requests.post',
                   side_effect=Exception('boom')):
            res = analyze_api_requests([self.req1.id])
        self.assertTrue(res['failed'])
        self.req1.refresh_from_db()
        self.assertIn('[AI 分析失败', self.req1.description)
