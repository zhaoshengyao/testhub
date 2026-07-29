"""AI 探索（browser-use）采集模式 — pipeline 集成测试

覆盖:
- ai_explore 模式路由到 capture_traffic_ai_sync；manual 模式路由到 capture_traffic_sync
- ai_explore 将 goal 透传给采集器
- 采集失败（browser-use 不可用）时 best-effort 跳过入库/分析，流水线仍 completed
"""
from unittest.mock import patch, MagicMock

from django.test import TestCase, override_settings

from apps.pipeline.services import run_phase1
from apps.ui_automation.browser_explore import BrowserUseUnavailable


@override_settings(IS_TESTING=True)
class BrowserExplorePipelineTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from apps.projects.models import Project
        from apps.api_testing.models import ApiProject
        from apps.requirement_analysis.models import AIModelConfig, PromptConfig
        from apps.testcases.models import TestCase

        User = get_user_model()
        self.user = User.objects.create_user(username='pl_bu_test', password='pass')
        self.project = Project.objects.create(name='PL-BU', owner=self.user)
        self.api_project = ApiProject.objects.create(
            name='目标接口项目', project_type='HTTP', status='IN_PROGRESS', owner=self.user)
        AIModelConfig.objects.create(name='W', model_type='deepseek', role='writer',
                                      base_url='https://x', model_name='m', is_active=True,
                                      created_by=self.user)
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

    def _fake_har(self):
        return {
            'har': {'log': {'entries': [
                {'request': {'url': 'https://api.shop.com/api/login', 'method': 'POST',
                             'headers': [], 'postData': {'mimeType': 'application/json', 'text': '{}'}},
                 'response': {'status': 200}},
            ]}},
            'login_detected': False, 'request_count': 1, 'storage_state': {},
        }

    def _fake_gen(self, task):
        task.status = 'completed'
        task.final_test_cases = '场景：登录'
        task.save()

    def test_ai_explore_routes_to_browser_explore(self):
        with patch('apps.api_testing.services.analyze_api_requests') as mock_analyze, \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync') as mock_manual, \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync') as mock_ai, \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            mock_ai.return_value = self._fake_har()
            run = self._make_run(explore_mode='ai_explore', goal='探索目标站')
            result = run_phase1(str(run.id), api_credentials={'account': 'u', 'password': 'p'})

        self.assertEqual(result.status, 'completed')
        mock_ai.assert_called_once()
        mock_manual.assert_not_called()
        mock_analyze.assert_called_once()

    def test_manual_routes_to_traffic_capture(self):
        with patch('apps.api_testing.services.analyze_api_requests') as mock_analyze, \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync') as mock_manual, \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync') as mock_ai, \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            mock_manual.return_value = self._fake_har()
            run = self._make_run(explore_mode='manual')
            run_phase1(str(run.id))
        mock_manual.assert_called_once()
        mock_ai.assert_not_called()
        mock_analyze.assert_called_once()

    def test_ai_explore_passes_goal(self):
        captured = {}

        def _ai(target, account, password, goal, options, domains, storage_state=None):
            captured['goal'] = goal
            return self._fake_har()

        with patch('apps.api_testing.services.analyze_api_requests'), \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync'), \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync',
                      side_effect=_ai), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            run = self._make_run(explore_mode='ai_explore', goal='自定义探索目标')
            run_phase1(str(run.id))
        self.assertEqual(captured['goal'], '自定义探索目标')

    def test_ai_explore_capture_failure_best_effort(self):
        """browser-use 不可用时跳过入库/分析，流水线仍 completed。"""
        with patch('apps.api_testing.services.analyze_api_requests') as mock_analyze, \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync'), \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync',
                      side_effect=BrowserUseUnavailable('browser-use 未安装')), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            run = self._make_run(explore_mode='ai_explore')
            result = run_phase1(str(run.id))

        self.assertEqual(result.status, 'completed')
        self.assertTrue(result.artifacts.get('api_scan_skipped'))
        self.assertIn('browser-use 未安装', result.artifacts.get('api_scan_error', ''))
        mock_analyze.assert_not_called()

    def test_storage_state_persisted_encrypted(self):
        """捕获成功后 storage_state 加密写入 artifacts，且凭据不落明文。"""
        from apps.pipeline.services import _decrypt_storage_state

        fake_ss = {'cookies': [{'name': 'sid', 'value': 'x'}]}
        with patch('apps.api_testing.services.analyze_api_requests') as mock_analyze, \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync'), \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync') as mock_ai, \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            har = self._fake_har()
            har['storage_state'] = fake_ss
            mock_ai.return_value = har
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

    def test_reuse_storage_state_loads_prior_ai(self):
        """reuse_storage_state=true 且无凭据时，复用上次运行的登录态（免密重跑）。"""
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

        def _ai(target, account, password, goal, options, domains, storage_state=None):
            captured['storage_state'] = storage_state
            return self._fake_har()

        with patch('apps.api_testing.services.analyze_api_requests'), \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync'), \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync',
                      side_effect=_ai), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            run = self._make_run(explore_mode='ai_explore', goal='g')
            run.input_config['api_scan']['reuse_storage_state'] = True
            run.save()
            run_phase1(str(run.id))  # 无凭据 → 走免密重跑
        self.assertEqual(captured.get('storage_state'), fake_ss)

    def test_reuse_storage_state_loads_prior_manual(self):
        """manual 模式同样支持 reuse_storage_state 免密重跑。"""
        from apps.pipeline.services import _encrypt_storage_state

        fake_ss = {'cookies': [{'name': 'sid', 'value': 'prev2'}]}
        prev = self._make_run(explore_mode='manual')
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

        def _manual(target, account, password, instruction, options, domains, storage_state=None):
            captured['storage_state'] = storage_state
            return self._fake_har()

        with patch('apps.api_testing.services.analyze_api_requests'), \
                patch('apps.ui_automation.browser_explore.capture_traffic_ai_sync'), \
                patch('apps.ui_automation.traffic_capture.capture_traffic_sync',
                      side_effect=_manual), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = self._fake_gen
            run = self._make_run(explore_mode='manual')
            run.input_config['api_scan']['reuse_storage_state'] = True
            run.save()
            run_phase1(str(run.id))
        self.assertEqual(captured.get('storage_state'), fake_ss)
