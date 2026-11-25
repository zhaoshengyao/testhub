"""浏览器探索（统一引擎 site_explorer）— pipeline 集成测试

第一批编排改造后：
- manual / ai_explore 均由 apps.ui_automation.site_explorer.explore_site_sync 统一承接，
  pipeline 不再直接调用 capture_traffic_sync / capture_traffic_ai_sync
- 引擎失败不降级（fail-hard）：run.status='failed'，不再有 best-effort 跳过
"""
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.pipeline.services import run_phase1
from apps.ui_automation.browser_explore import BrowserUseUnavailable

# run_phase1 现在把 analyze_api_requests 的返回值当契约读（failed/skipped 即整条失败），
# mock 必须返回真实结构的 dict，否则裸 MagicMock 会被误判成「分析失败」。
ANALYZE_OK = {'analyzed': 0, 'failed': False, 'skipped': False, 'reason': '', 'usage': None}


@override_settings(IS_TESTING=True)
class BrowserExplorePipelineTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from apps.projects.models import Project
        from apps.requirement_analysis.models import AIModelConfig, PromptConfig
        from apps.testcases.models import TestCase

        User = get_user_model()
        self.user = User.objects.create_user(username='pl_bu_test', password='pass')
        self.project = Project.objects.create(name='PL-BU', owner=self.user)
        self.api_project = Project.objects.create(category='api',
            name='目标接口项目', project_type='HTTP', status='active', owner=self.user)
        # api_key 必填：Stage 0 前置检查用 _resolve_api_analysis_config() 校验接口分析
        # 阶段是否有可用模型（无 key 视为不可用 → 启动即失败）
        AIModelConfig.objects.create(name='W', model_type='deepseek', role='writer',
                                      base_url='https://x', model_name='m', is_active=True,
                                      api_key='test-key', created_by=self.user)
        PromptConfig.objects.create(name='WP', prompt_type='writer', content='p',
                                     is_active=True, created_by=self.user)
        tc1 = TestCase.objects.create(project=self.project, author=self.user,
                                      title='TC1', status='draft', test_type='functional')
        tc2 = TestCase.objects.create(project=self.project, author=self.user,
                                      title='TC2', status='draft', test_type='functional')
        self.testcase_ids = [tc1.id, tc2.id]

    def _make_run(self, explore_mode='manual', goal=''):
        from apps.pipeline.models import PipelineRun
        return PipelineRun.objects.create(
            name='AI 探索运行', project=self.project, created_by=self.user,
            source='text',
            input_config={
                'source': 'text', 'requirement_text': 'x',
                'api_scan': {
                    'enabled': True,
                    'api_project_id': self.api_project.id,
                    'explore_mode': explore_mode,
                    'target_url': 'https://www.shop.com',
                    'goal': goal,
                    'mode': 'crawl',
                },
            },
            options={'auto_review': True}, status='created', progress=0,
            artifacts={'testcase_ids': self.testcase_ids},
        )

    def _fake_result(self):
        """explore_site_sync 返回契约。"""
        return {
            'har': {'log': {'entries': [
                {'request': {'url': 'https://api.shop.com/api/login', 'method': 'POST',
                             'headers': [], 'postData': {'mimeType': 'application/json', 'text': '{}'}},
                 'response': {'status': 200}},
            ]}},
            'login_detected': False, 'login_success': True,
            'auth_headers': [], 'request_count': 1, 'storage_state': {},
            'page_snapshots': [], 'error': None,
        }

    def _fake_gen(self, task, usage_holder=None, credentials=None):
        task.status = 'completed'
        task.final_test_cases = '场景：登录'
        task.save()

    def test_ai_explore_routes_to_unified_engine(self):
        """ai_explore 模式由统一引擎承接，config 保留 explore_mode/goal 供引擎内部路由。"""
        captured = {}

        def _explore(target, account, password, config, storage_state=None):
            captured['config'] = config
            return self._fake_result()

        with patch('apps.api_testing.services.analyze_api_requests',
                   return_value=ANALYZE_OK), \
                patch('apps.ui_automation.site_explorer.explore_site_sync',
                      side_effect=_explore), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            run = self._make_run(explore_mode='ai_explore', goal='探索目标站')
            result = run_phase1(str(run.id), api_credentials={'account': 'u', 'password': 'p'})

        self.assertEqual(result.status, 'completed')
        self.assertEqual(captured['config'].get('explore_mode'), 'ai_explore')
        self.assertEqual(captured['config'].get('goal'), '探索目标站')

    def test_manual_routes_to_unified_engine(self):
        with patch('apps.api_testing.services.analyze_api_requests',
                   return_value=ANALYZE_OK) as mock_analyze, \
                patch('apps.ui_automation.site_explorer.explore_site_sync') as mock_explore, \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            mock_explore.return_value = self._fake_result()
            run = self._make_run(explore_mode='manual')
            run_phase1(str(run.id))
        mock_explore.assert_called_once()
        mock_analyze.assert_called_once()

    def test_engine_failure_fails_run_no_degradation(self):
        """browser-use 不可用（引擎抛错）时流水线直接失败，不降级、不分析、不评审。"""
        with patch('apps.api_testing.services.analyze_api_requests',
                   return_value=ANALYZE_OK) as mock_analyze, \
                patch('apps.ui_automation.site_explorer.explore_site_sync',
                      side_effect=BrowserUseUnavailable('browser-use 未安装')), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            run = self._make_run(explore_mode='ai_explore')
            with self.assertRaises(RuntimeError):
                run_phase1(str(run.id))

        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'browser_exploring')
        self.assertIsNone(run.artifacts.get('api_collection_id'))
        self.assertIsNone(run.artifacts.get('review_id'))
        mock_analyze.assert_not_called()

    def test_storage_state_persisted_encrypted(self):
        """探索成功后 storage_state 加密写入 artifacts，且凭据不落明文。"""
        from apps.pipeline.services import _decrypt_storage_state

        fake_ss = {'cookies': [{'name': 'sid', 'value': 'x'}]}
        with patch('apps.api_testing.services.analyze_api_requests',
                   return_value=ANALYZE_OK) as mock_analyze, \
                patch('apps.ui_automation.site_explorer.explore_site_sync') as mock_explore, \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            result_dict = self._fake_result()
            result_dict['storage_state'] = fake_ss
            mock_explore.return_value = result_dict
            run = self._make_run(explore_mode='ai_explore', goal='g')
            result = run_phase1(str(run.id), api_credentials={'account': 'u', 'password': 'p'})

        enc = result.artifacts.get('api_scan_storage_state_enc')
        self.assertIsInstance(enc, str)
        self.assertTrue(enc)
        self.assertEqual(_decrypt_storage_state(enc), fake_ss)
        # 凭据不落明文
        self.assertNotIn('account', result.artifacts)
        self.assertNotIn('password', result.artifacts)
        mock_analyze.assert_called_once()

    def test_reuse_storage_state_loads_prior(self):
        """reuse_storage_state=true 且无凭据时，复用上次运行的登录态（免密重跑），
        storage_state 透传给引擎。"""
        from apps.pipeline.services import _encrypt_storage_state

        fake_ss = {'cookies': [{'name': 'sid', 'value': 'prev'}]}
        prev = self._make_run(explore_mode='ai_explore')
        prev.status = 'completed'
        prev.progress = 100
        prev.input_config = {
            'source': 'text', 'requirement_text': 'x',
            'target_url': 'https://www.shop.com',
            'api_scan': {'enabled': True, 'target_url': 'https://www.shop.com'},
        }
        prev.artifacts = {'api_scan_storage_state_enc': _encrypt_storage_state(fake_ss)}
        prev.save()

        captured = {}

        def _explore(target, account, password, config, storage_state=None):
            captured['storage_state'] = storage_state
            return self._fake_result()

        with patch('apps.api_testing.services.analyze_api_requests',
                   return_value=ANALYZE_OK), \
                patch('apps.ui_automation.site_explorer.explore_site_sync',
                      side_effect=_explore), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            run = self._make_run(explore_mode='ai_explore', goal='g')
            run.input_config['api_scan']['reuse_storage_state'] = True
            run.save()
            run_phase1(str(run.id))  # 无凭据 → 走免密重跑
        self.assertEqual(captured.get('storage_state'), fake_ss)
