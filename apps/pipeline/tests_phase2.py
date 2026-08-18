"""AI 测试流水线 - Phase 2 接口扫描测试

覆盖:
- run_phase1 的 Stage 4-6（抓包→落库→AI 分析）编排
- 凭据 runtime 透传、不落库
- 幂等（重入 skip_existing 不重复建 ApiRequest）
- AI 分析失败不阻断主流程
- serializer 对 api_project_id 的存在性 + 可见性校验
"""

from unittest.mock import patch, MagicMock

from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework import status

User = get_user_model()


@override_settings(IS_TESTING=True)
class Phase2ApiScanTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_api_test', password='pass')
        from apps.projects.models import Project
        self.project = Project.objects.create(name='PL-API', owner=self.user)
        self.api_project = Project.objects.create(category='api',
            name='目标接口项目', project_type='HTTP', status='active', owner=self.user)
        # writer 配置（Phase 1 前置条件）
        from apps.requirement_analysis.models import AIModelConfig, PromptConfig
        AIModelConfig.objects.create(name='W', model_type='deepseek', role='writer',
                                      base_url='https://x', model_name='m', is_active=True,
                                      created_by=self.user)
        PromptConfig.objects.create(name='WP', prompt_type='writer', content='p',
                                     is_active=True, created_by=self.user)
        # 预置用例，跳过真实生成/采纳（走幂等分支）
        from apps.testcases.models import TestCase
        tc1 = TestCase.objects.create(project=self.project, author=self.user,
                                      title='TC1', status='draft', test_type='functional')
        tc2 = TestCase.objects.create(project=self.project, author=self.user,
                                      title='TC2', status='draft', test_type='functional')
        self.testcase_ids = [tc1.id, tc2.id]

    def _make_run(self):
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='接口扫描运行', project=self.project, created_by=self.user,
            source='text',
            input_config={
                'source': 'text', 'requirement_text': 'x',
                'api_scan': {
                    'enabled': True,
                    'api_project_id': self.api_project.id,
                    'target_url': 'https://api.example.com',
                    'mode': 'crawl',
                },
            },
            options={'auto_review': True}, status='created', progress=0,
        )
        run.artifacts['testcase_ids'] = self.testcase_ids
        run.save()
        return run

    def _fake_har(self):
        return {
            'har': {'log': {'entries': [
                {'request': {'url': 'https://api.example.com/api/login', 'method': 'POST',
                             'headers': [{'name': 'Content-Type', 'value': 'application/json'}],
                             'postData': {'mimeType': 'application/json', 'text': '{"u":"x"}'}},
                 'response': {'status': 200}},
                {'request': {'url': 'https://api.example.com/api/users', 'method': 'GET'},
                 'response': {'status': 200}},
            ]}},
            'login_detected': True, 'request_count': 2, 'storage_state': {},
        }

    @patch('apps.api_testing.services.analyze_api_requests')
    @patch('apps.ui_automation.traffic_capture.capture_traffic_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_run_phase1_api_scan(self, mock_gen, mock_capture, mock_analyze):
        def _fake_gen(task, usage_holder=None):
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_capture.return_value = self._fake_har()
        mock_analyze.return_value = {'analyzed': 2, 'failed': False}

        run = self._make_run()
        from apps.pipeline.services import run_phase1
        result = run_phase1(str(run.id), api_credentials={'account': 'u', 'password': 'p'})

        self.assertEqual(result.status, 'completed')
        self.assertEqual(result.progress, 100)
        self.assertEqual(result.artifacts.get('api_request_count'), 2)
        self.assertTrue(result.artifacts.get('login_detected'))
        self.assertIsNotNone(result.artifacts.get('api_collection_id'))
        mock_analyze.assert_called_once()
        from apps.api_testing.models import ApiRequest
        self.assertEqual(
            ApiRequest.objects.filter(
                collection_id=result.artifacts['api_collection_id']).count(), 2)

    @patch('apps.api_testing.services.analyze_api_requests')
    @patch('apps.ui_automation.traffic_capture.capture_traffic_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_idempotent_skip_existing(self, mock_gen, mock_capture, mock_analyze):
        def _fake_gen(task, usage_holder=None):
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_capture.return_value = self._fake_har()
        mock_analyze.return_value = {'analyzed': 2, 'failed': False}

        run = self._make_run()
        from apps.pipeline.services import run_phase1
        from apps.api_testing.models import ApiRequest
        run_phase1(str(run.id))
        count_after_first = ApiRequest.objects.count()
        # 模拟重试：重置状态，保留 testcase_ids 与 review_id
        run.refresh_from_db()
        run.status = 'created'
        run.save()
        run_phase1(str(run.id))  # 第二次：skip_existing 不重复建
        self.assertEqual(ApiRequest.objects.count(), count_after_first)

    @patch('apps.api_testing.services.analyze_api_requests')
    @patch('apps.ui_automation.traffic_capture.capture_traffic_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_analyze_failure_not_block(self, mock_gen, mock_capture, mock_analyze):
        def _fake_gen(task, usage_holder=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_capture.return_value = self._fake_har()
        mock_analyze.return_value = {'analyzed': 0, 'failed': True}

        run = self._make_run()
        from apps.pipeline.services import run_phase1
        result = run_phase1(str(run.id))  # analyze 失败（返回 failed）不应阻断
        self.assertEqual(result.status, 'completed')

    def test_credentials_decrypted_from_encrypted_input_config(self):
        """生产路径：凭据仅以加密态落库，run_phase1 不带 api_credentials 入参，
        worker 从 input_config 解密后传给采集器。"""
        from apps.pipeline.services import run_phase1
        from unittest.mock import patch

        run = self._make_run()
        # 模拟 serializer.create 的加密落库（仅凭据加密，其余配置不变）
        from apps.api_testing.crypto import VariableCrypto
        import json as _json
        run.input_config['api_scan']['credentials_enc'] = VariableCrypto().encrypt(
            _json.dumps({'account': 'u2', 'password': 'p2'}, ensure_ascii=False)
        )
        run.save()

        captured = {}

        def _fake_gen(task, usage_holder=None):
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()

        def _manual(target, account, password, instruction, options, domains, storage_state=None):
            captured['account'] = account
            captured['password'] = password
            return self._fake_har()

        with patch('apps.api_testing.services.analyze_api_requests'), \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync'), \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync',
                      side_effect=_manual), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = _fake_gen
            result = run_phase1(str(run.id))  # 不带 api_credentials 入参

        self.assertEqual(result.status, 'completed')
        self.assertEqual(captured.get('account'), 'u2')
        self.assertEqual(captured.get('password'), 'p2')

    @patch('apps.api_testing.services.analyze_api_requests')
    @patch('apps.pipeline.services._run_generation')
    def test_run_phase1_api_scan_swagger_strategy(self, mock_gen, mock_analyze):
        """Swagger/OpenAPI 抓取策略：fetch 规范 → SwaggerImporter 入库 → AI 分析。"""
        def _fake_gen(task, usage_holder=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_analyze.return_value = {'analyzed': 3, 'failed': False}

        spec = {
            'openapi': '3.0.0',
            'info': {'title': 'Demo'},
            'servers': [{'url': 'https://api.example.com'}],
            'paths': {
                '/users': {'get': {'operationId': 'listUsers'}},
                '/users/{id}': {
                    'get': {'operationId': 'getUser'},
                    'post': {'operationId': 'createUser'},
                },
            },
        }
        run = self._make_run()
        run.input_config['api_scan']['strategy'] = 'swagger'
        run.input_config['api_scan']['swagger_url'] = 'https://api.example.com/openapi.json'
        run.save()

        from apps.pipeline.services import run_phase1
        from unittest.mock import patch as _patch
        with _patch('apps.api_testing.openapi_fetch.fetch_openapi_spec', return_value=spec):
            result = run_phase1(str(run.id))

        self.assertEqual(result.status, 'completed')
        self.assertEqual(result.artifacts.get('api_scan_strategy'), 'swagger')
        self.assertEqual(result.artifacts.get('api_request_count'), 3)
        self.assertIsNotNone(result.artifacts.get('api_collection_id'))
        mock_analyze.assert_called_once()
        from apps.api_testing.models import ApiRequest, ApiCollection
        coll = ApiCollection.objects.get(id=result.artifacts['api_collection_id'])
        self.assertTrue(coll.name.startswith('Swagger导入-'))
        self.assertEqual(
            ApiRequest.objects.filter(collection_id=coll.id).count(), 3)

    @patch('apps.pipeline.services._run_generation')
    def test_run_phase1_api_scan_swagger_ssrf_skips(self, mock_gen):
        """swagger_url 使用危险协议时，SSRF 防护跳过扫描且不创建接口。"""
        def _fake_gen(task, usage_holder=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen

        run = self._make_run()
        run.input_config['api_scan']['strategy'] = 'swagger'
        run.input_config['api_scan']['swagger_url'] = 'file:///etc/passwd'
        run.save()

        from apps.pipeline.services import run_phase1
        result = run_phase1(str(run.id))

        self.assertEqual(result.status, 'completed')
        self.assertTrue(result.artifacts.get('api_scan_skipped'))
        self.assertIn('SSRF', result.artifacts.get('api_scan_error', ''))
        from apps.api_testing.models import ApiRequest
        self.assertEqual(ApiRequest.objects.count(), 0)


@override_settings(IS_TESTING=True)
class PipelineApiScanValidationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_val_user', password='pass')
        self.other = User.objects.create_user(username='pl_val_other', password='pass')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        from apps.projects.models import Project
        self.project = Project.objects.create(name='PV', owner=self.user)
        self.my_api = Project.objects.create(category='api',
            name='我的', project_type='HTTP', status='active', owner=self.user)
        self.other_api = Project.objects.create(category='api',
            name='他人', project_type='HTTP', status='active', owner=self.other)

    def _payload(self, api_project_id, with_creds=True):
        p = {
            'name': 'x', 'project_id': self.project.id,
            'source': 'text', 'requirement_text': 'x',
            'api_scan': {'enabled': True, 'api_project_id': api_project_id},
        }
        if with_creds:
            p['api_scan']['account'] = 'a'
            p['api_scan']['password'] = 'b'
        return p

    def test_api_project_visibility_enforced(self):
        resp = self.client.post('/api/pipeline/runs/', self._payload(self.other_api.id), format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_api_project_valid_and_credentials_encrypted_not_plaintext(self):
        resp = self.client.post('/api/pipeline/runs/', self._payload(self.my_api.id), format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        from apps.pipeline.models import PipelineRun
        from apps.pipeline.services import _decrypt_credentials
        run = PipelineRun.objects.get(id=resp.data['id'])
        # 明文凭据绝不落库
        self.assertNotIn('account', run.input_config['api_scan'])
        self.assertNotIn('password', run.input_config['api_scan'])
        # 凭据加密后以 credentials_enc 落库，且可解密还原
        enc = run.input_config['api_scan'].get('credentials_enc')
        self.assertIsInstance(enc, str)
        self.assertTrue(enc)
        self.assertEqual(_decrypt_credentials(enc), {'account': 'a', 'password': 'b'})
        # 详情接口响应不应泄露 credentials_enc（含密文）
        detail = self.client.get(f'/api/pipeline/runs/{run.id}/')
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertNotIn(
            'credentials_enc',
            detail.data['input_config']['api_scan'],
        )

    def test_swagger_strategy_requires_swagger_url(self):
        p = self._payload(self.my_api.id, with_creds=False)
        p['api_scan']['strategy'] = 'swagger'
        resp = self.client.post('/api/pipeline/runs/', p, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_swagger_strategy_accepts_valid_url(self):
        p = self._payload(self.my_api.id, with_creds=False)
        p['api_scan']['strategy'] = 'swagger'
        p['api_scan']['swagger_url'] = 'https://api.example.com/v3/api-docs'
        resp = self.client.post('/api/pipeline/runs/', p, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.get(id=resp.data['id'])
        self.assertEqual(run.input_config['api_scan']['strategy'], 'swagger')
        self.assertEqual(
            run.input_config['api_scan']['swagger_url'],
            'https://api.example.com/v3/api-docs')

    def test_api_scan_domains_must_be_list_of_strings(self):
        """domains 必须是字符串数组，字符串/其他类型应被拒绝（避免逐字符拆成破碎 allowlist）。"""
        # 合法：字符串数组
        ok = self._payload(self.my_api.id)
        ok['api_scan']['domains'] = ['api.shop.com', 'cdn.shop.com']
        resp = self.client.post('/api/pipeline/runs/', ok, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

        # 非法：字符串（会被逐字符拆碎）
        bad_str = self._payload(self.my_api.id)
        bad_str['api_scan']['domains'] = 'api.shop.com'
        resp = self.client.post('/api/pipeline/runs/', bad_str, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # 非法：数组含非字符串
        bad_elem = self._payload(self.my_api.id)
        bad_elem['api_scan']['domains'] = ['api.shop.com', 123]
        resp = self.client.post('/api/pipeline/runs/', bad_elem, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

