"""AI 接口分析服务（analyze_api_requests）测试

mock LLM 调用，验证：
- 无 AIServiceConfig / api_key 为空 → 跳过
- LLM 返回有效 JSON → 写回 patch（name/description/assertions），auth_dep 被剔除
- LLM 异常 → 返回 failed=True + reason，绝不覆盖原始 description（由 pipeline fail-hard）
- 网关 403/429/5xx → 指数退避重试（PITFALLS #36）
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

    def test_llm_error_marks_failure_without_overwriting_description(self):
        """LLM 失败返回 failed=True，但绝不覆盖 HAR 导入的原始 description。"""
        self._cfg()
        original_desc = self.req1.description
        from apps.api_testing.services import analyze_api_requests
        with patch('apps.api_testing.services.requests.post',
                   side_effect=Exception('boom')):
            res = analyze_api_requests([self.req1.id])
        self.assertTrue(res['failed'])
        self.assertIn('reason', res)
        self.req1.refresh_from_db()
        self.assertEqual(self.req1.description, original_desc)

    def test_gateway_403_retried(self):
        """网关饱和 403 必须重试（PITFALLS #36），不是立即失败。"""
        self._cfg()
        from apps.api_testing.services import analyze_api_requests
        # 必须返回非空结果：空数组现在按「输出被截断/未按要求输出」判失败
        # （fail-hard），不能用来验证重试成功路径。
        content = json.dumps([{'id': self.req1.id, 'patch': {'name': '重试成功'}}])
        resp_403 = MagicMock()
        resp_403.status_code = 403
        resp_403.headers = {}
        with patch('apps.api_testing.services.time.sleep'), \
             patch('apps.api_testing.services.requests.post',
                   side_effect=[resp_403, self._mock_resp(content)]) as m:
            res = analyze_api_requests([self.req1.id])
        self.assertFalse(res['failed'])
        self.assertEqual(m.call_count, 2)


class ApiAnalysisConfigResolutionTests(TestCase):
    """接口分析的模型配置解析（2026-11-19 回归修复）。

    背景：analyze_api_requests 曾只认 AIServiceConfig(role='description')，而现网该表
    为空、所有 LLM 配置都在 AIModelConfig（「AI 配置中心」），导致 Stage 4 必然
    skipped → 依「失败不降级」铁律整条流水线在接口分析阶段失败。
    """

    def setUp(self):
        self.user = User.objects.create_user(username='api_resolve', password='pass')
        from apps.api_testing.models import ApiRequest
        self.req = ApiRequest.objects.create(
            name='GET /api/x', method='GET', url='https://x/api/x', created_by=self.user)

    def _model(self, role, key='sk-model'):
        from apps.requirement_analysis.models import AIModelConfig
        return AIModelConfig.objects.create(
            name=role, model_type='deepseek', role=role,
            base_url='https://gw/v1', model_name='m', api_key=key,
            is_active=True, created_by=self.user)

    def _service_cfg(self, role='description', key='sk-svc'):
        from apps.api_testing.models import AIServiceConfig
        return AIServiceConfig.objects.create(
            name=role, service_type='deepseek', role=role, api_key=key,
            base_url='https://llm', model_name='m', is_active=True, created_by=self.user)

    def test_prefers_aimodelconfig_writer(self):
        from apps.api_testing.services import _resolve_api_analysis_config
        w = self._model('writer')
        self.assertEqual(_resolve_api_analysis_config().id, w.id)

    def test_reviewer_fallback_when_writer_has_no_key(self):
        from apps.api_testing.services import _resolve_api_analysis_config
        self._model('writer', key='')
        r = self._model('reviewer')
        self.assertEqual(_resolve_api_analysis_config().id, r.id)

    def test_aiserviceconfig_fallback_when_no_aimodelconfig(self):
        from apps.api_testing.services import _resolve_api_analysis_config
        svc = self._service_cfg()
        self.assertEqual(_resolve_api_analysis_config().id, svc.id)

    def test_returns_none_when_nothing_usable(self):
        from apps.api_testing.services import _resolve_api_analysis_config
        self._model('writer', key='')
        self._service_cfg(key='')
        self.assertIsNone(_resolve_api_analysis_config())

    def test_analyze_runs_with_aimodelconfig_only(self):
        """只配 AIModelConfig（现网真实形态）时，接口分析必须真的执行。"""
        from apps.api_testing.services import analyze_api_requests
        self._model('writer')
        content = json.dumps([{'id': self.req.id, 'patch': {'name': '接口X'}}])
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = {
            'choices': [{'message': {'content': content}}],
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2},
        }
        with patch('apps.api_testing.services.requests.post', return_value=resp):
            res = analyze_api_requests([self.req.id])
        self.assertFalse(res['skipped'])
        self.assertFalse(res['failed'])
        self.assertEqual(res['analyzed'], 1)
        self.req.refresh_from_db()
        self.assertEqual(self.req.name, '接口X')

    def test_batches_large_request_set(self):
        """接口多量时必须分批调用。

        回归背景（2026-11-19）：曾把所有接口塞进单个 prompt，93 个接口时模型返回的
        JSON 远超 max_tokens(4096)，被截断后解析失败 → fail-hard，流水线跑完前几个
        阶段后在最后一阶段挂掉。
        """
        from apps.api_testing.services import analyze_api_requests, _API_ANALYZE_BATCH_SIZE
        from apps.api_testing.models import ApiRequest as _ApiRequest
        self._model('writer')
        extra = [
            _ApiRequest.objects.create(
                name=f'GET /api/n{i}', method='GET', url=f'https://x/n{i}',
                created_by=self.user)
            for i in range(_API_ANALYZE_BATCH_SIZE * 2)
        ]
        all_ids = [self.req.id] + [r.id for r in extra]
        total = len(all_ids)

        calls = []

        def _post(url, **kwargs):
            # requests.post 由 _post_chat_completions 以关键字参数调用
            prompt = kwargs['json']['messages'][0]['content']
            calls.append(prompt)
            ids = [
                int(line.split('=')[1].split(' ')[0])
                for line in prompt.splitlines() if line.startswith('- id=')
            ]
            body = json.dumps([{'id': i, 'patch': {'name': f'接口{i}'}} for i in ids])
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status.return_value = None
            resp.json.return_value = {'choices': [{'message': {'content': body}}]}
            return resp

        with patch('apps.api_testing.services.requests.post', side_effect=_post):
            res = analyze_api_requests(all_ids)

        expected = (total + _API_ANALYZE_BATCH_SIZE - 1) // _API_ANALYZE_BATCH_SIZE
        self.assertFalse(res['failed'])
        self.assertEqual(res['analyzed'], total)
        self.assertEqual(len(calls), expected)
        # 每批都不能超过上限
        for prompt in calls:
            n = len([ln for ln in prompt.splitlines() if ln.startswith('- id=')])
            self.assertLessEqual(n, _API_ANALYZE_BATCH_SIZE)

    def test_empty_llm_result_is_failure(self):
        """模型返回空数组 = 未按要求输出（常为截断），必须判失败而非成功 0 条。"""
        from apps.api_testing.services import analyze_api_requests
        self._model('writer')
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = {'choices': [{'message': {'content': '[]'}}]}
        with patch('apps.api_testing.services.requests.post', return_value=resp):
            res = analyze_api_requests([self.req.id])
        self.assertTrue(res['failed'])
        self.assertIn('无法解析', res['reason'])
