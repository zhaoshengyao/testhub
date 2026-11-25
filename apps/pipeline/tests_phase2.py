"""AI 测试流水线 - Phase 2 浏览器探索 + 接口分析测试

覆盖（第一批编排改造后）:
- run_phase1 编排：需求分析 → 写用例 → 浏览器探索 → 接口分析 → 自动评审
- explore_site_sync 统一浏览器引擎的调用契约（凭据/登录选择器/storage_state 透传）
- 探索失败不降级（fail-hard）：run.status='failed' + artifacts.failed_stage 记录
- 凭据 runtime 透传、不落库
- 幂等（重入 skip_existing 不重复建 ApiRequest）
- AI 分析失败 fail-hard（用户铁律：失败不降级，整条流水线判 failed）
- serializer 对 api_project_id 的存在性 + 可见性校验
"""

import json
from unittest.mock import patch, MagicMock, AsyncMock

from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework import status

User = get_user_model()

# run_phase1 把 analyze_api_requests 的返回值当契约读（failed/skipped 即整条失败），
# mock 必须返回真实结构的 dict，否则裸 MagicMock 会被误判成「分析失败」。
ANALYZE_OK = {'analyzed': 0, 'failed': False, 'skipped': False, 'reason': '', 'usage': None}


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
        # api_key 必填：Stage 0 前置检查会用 _resolve_api_analysis_config() 校验
        # 接口分析阶段是否有可用模型（无 key 视为不可用 → 启动即失败）。
        AIModelConfig.objects.create(name='W', model_type='deepseek', role='writer',
                                      base_url='https://x', model_name='m', is_active=True,
                                      api_key='test-key', created_by=self.user)
        PromptConfig.objects.create(name='WP', prompt_type='writer', content='p',
                                     is_active=True, created_by=self.user)
        # 预置用例，跳过真实生成/采纳（走幂等分支）
        from apps.testcases.models import TestCase
        tc1 = TestCase.objects.create(project=self.project, author=self.user,
                                      title='TC1', status='draft', test_type='functional')
        tc2 = TestCase.objects.create(project=self.project, author=self.user,
                                      title='TC2', status='draft', test_type='functional')
        self.testcase_ids = [tc1.id, tc2.id]

        # 第二批 Stage 3.5（UI 用例生成）需要 writer 模型走 LLM；
        # 集成测试不连真实模型，统一 mock 为返回 1 条合法 UI 用例。
        # 真实生成逻辑由 tests_ui_cases.py 单独覆盖。
        self._ui_llm_patcher = patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(return_value={
                'choices': [{'message': {'content': json.dumps([
                    {'name': '集成测试UI用例', 'priority': 'medium', 'steps': [
                        {'action_type': 'click', 'description': '点击菜单'}]}
                ])}}],
                'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2},
            }),
        )
        self._ui_llm_patcher.start()
        self.addCleanup(self._ui_llm_patcher.stop)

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
        """模拟 explore_site_sync 的返回契约（统一浏览器探索引擎）。"""
        return {
            'har': {'log': {'entries': [
                {'request': {'url': 'https://api.example.com/api/login', 'method': 'POST',
                             'headers': [{'name': 'Content-Type', 'value': 'application/json'}],
                             'postData': {'mimeType': 'application/json', 'text': '{"u":"x"}'}},
                 'response': {'status': 200}},
                {'request': {'url': 'https://api.example.com/api/users', 'method': 'GET'},
                 'response': {'status': 200}},
            ]}},
            'login_detected': True, 'login_success': True,
            'auth_headers': [], 'request_count': 2, 'storage_state': {},
            'page_snapshots': [
                {'url': 'https://api.example.com/login', 'title': '登录',
                 'elements': [{'tag': 'input', 'placeholder': '用户名', 'name': 'u', 'type': 'text'},
                              {'tag': 'button', 'text': '登录'}]},
                {'url': 'https://api.example.com/users', 'title': '用户列表',
                 'elements': [{'tag': 'button', 'text': '新增'},
                              {'tag': 'input', 'placeholder': '搜索', 'name': 'q', 'type': 'text'}]},
            ],
            'error': None,
        }

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_run_phase1_api_scan(self, mock_gen, mock_explore, mock_analyze):
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_explore.return_value = self._fake_har()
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

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_idempotent_skip_existing(self, mock_gen, mock_explore, mock_analyze):
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_explore.return_value = self._fake_har()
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

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_analyze_failure_fails_hard(self, mock_gen, mock_explore, mock_analyze):
        """AI 接口分析失败 → 整条流水线 failed（失败不降级铁律）。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_explore.return_value = self._fake_har()
        mock_analyze.return_value = {
            'analyzed': 0, 'failed': True, 'skipped': False,
            'reason': 'LLM 调用失败（测试注入）',
        }

        run = self._make_run()
        # 预置 ui_case_ids 跳过 Stage 3.5（该阶段需真实 writer LLM，隔离 Stage 4 验证）
        run.artifacts['ui_case_ids'] = [999999]
        run.save()
        from apps.pipeline.services import run_phase1
        with self.assertRaises(RuntimeError):
            run_phase1(str(run.id))
        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'api_analyzing')

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_analyze_skipped_fails_hard(self, mock_gen, mock_explore, mock_analyze):
        """配置缺失导致分析未执行 → 同样 fail-hard，不静默 completed。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_explore.return_value = self._fake_har()
        mock_analyze.return_value = {
            'analyzed': 0, 'failed': False, 'skipped': True,
            'reason': '无可用配置',
        }

        run = self._make_run()
        # 预置 ui_case_ids 跳过 Stage 3.5（该阶段需真实 writer LLM，隔离 Stage 4 验证）
        run.artifacts['ui_case_ids'] = [999999]
        run.save()
        from apps.pipeline.services import run_phase1
        with self.assertRaises(RuntimeError):
            run_phase1(str(run.id))
        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'api_analyzing')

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

        def _fake_gen(task, usage_holder=None, credentials=None):
            captured['stage1_credentials'] = credentials
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()

        def _manual(target, account, password, config, storage_state=None):
            captured['account'] = account
            captured['password'] = password
            return self._fake_har()

        with patch('apps.api_testing.services.analyze_api_requests',
                   return_value=ANALYZE_OK), \
                patch('apps.ui_automation.site_explorer.explore_site_sync',
                      side_effect=_manual), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = _fake_gen
            result = run_phase1(str(run.id))  # 不带 api_credentials 入参

        self.assertEqual(result.status, 'completed')
        self.assertEqual(captured.get('account'), 'u2')
        self.assertEqual(captured.get('password'), 'p2')
        # 2026-11-23：text 模式Stage1无需访问页面，凭据不注入（仅 ai_recognition 需要）
        self.assertEqual(captured.get('stage1_credentials'), {})

    def test_stage1_credentials_injected_for_ai_recognition(self):
        """页面识别模式：落库密文解密后必须经 _run_generation 传给 Stage1 的 agent。"""
        from apps.pipeline.services import run_phase1
        from unittest.mock import patch
        from apps.api_testing.crypto import VariableCrypto
        import json as _json

        run = self._make_run()
        run.source = 'ai_recognition'
        run.input_config['source'] = 'ai_recognition'
        run.input_config['api_scan']['credentials_enc'] = VariableCrypto().encrypt(
            _json.dumps({'account': 'fin_user', 'password': 'fin_pwd'}, ensure_ascii=False)
        )
        run.save()

        captured = {}

        def _fake_gen(task, usage_holder=None, credentials=None):
            captured['stage1_credentials'] = credentials
            task.status = 'completed'
            task.final_test_cases = '场景：登录后查看台账'
            task.save()

        def _manual(target, account, password, config, storage_state=None):
            return self._fake_har()

        with patch('apps.api_testing.services.analyze_api_requests',
                   return_value=ANALYZE_OK), \
                patch('apps.ui_automation.site_explorer.explore_site_sync',
                      side_effect=_manual), \
                patch('apps.pipeline.services._run_generation') as mock_gen:
            mock_gen.side_effect = _fake_gen
            result = run_phase1(str(run.id))

        self.assertEqual(result.status, 'completed')
        self.assertEqual(captured.get('stage1_credentials'),
                         {'account': 'fin_user', 'password': 'fin_pwd'})

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.pipeline.services._run_generation')
    def test_run_phase1_api_scan_swagger_strategy(self, mock_gen, mock_analyze):
        """Swagger/OpenAPI 抓取策略：fetch 规范 → SwaggerImporter 入库 → AI 分析。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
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
    def test_run_phase1_api_scan_swagger_ssrf_fails_hard(self, mock_gen):
        """swagger_url 使用危险协议时，SSRF 防护直接失败（不降级、不产用例）。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen

        run = self._make_run()
        run.input_config['api_scan']['strategy'] = 'swagger'
        run.input_config['api_scan']['swagger_url'] = 'file:///etc/passwd'
        run.save()

        from apps.pipeline.services import run_phase1
        with self.assertRaises(RuntimeError) as ctx:
            run_phase1(str(run.id))

        self.assertIn('SSRF', str(ctx.exception))
        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'browser_exploring')
        self.assertIn('SSRF', run.error_message or '')
        from apps.api_testing.models import ApiRequest
        self.assertEqual(ApiRequest.objects.count(), 0)

    # ────────────────────────────────────────────────────────────
    # 新增：fail-hard / 登录选择器透传 / 页面快照 / 阶段顺序
    # ────────────────────────────────────────────────────────────

    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_explore_failure_fails_run_no_degradation(self, mock_gen, mock_explore):
        """浏览器探索失败 → run 失败不降级：status='failed'、failed_stage 记录、
        不创建接口、不执行自动评审（用户铁律：宁愿不生产用例都不要降级）。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_explore.side_effect = RuntimeError('登录失败：未检测到登录成功标志')

        run = self._make_run()
        from apps.pipeline.services import run_phase1
        with self.assertRaises(RuntimeError) as ctx:
            run_phase1(str(run.id))

        self.assertIn('浏览器探索失败', str(ctx.exception))
        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'browser_exploring')
        self.assertIn('浏览器探索失败', run.current_stage or '')
        # 功能用例已产出（Stage 2 先行），但接口/评审不产出
        self.assertTrue(run.artifacts.get('testcase_ids'))
        self.assertIsNone(run.artifacts.get('api_collection_id'))
        self.assertIsNone(run.artifacts.get('review_id'))
        from apps.api_testing.models import ApiRequest
        self.assertEqual(ApiRequest.objects.count(), 0)
        # 错误日志已记录
        err_logs = [l for l in (run.stage_logs or []) if l.get('level') == 'error']
        self.assertTrue(any('浏览器探索失败' in l['msg'] for l in err_logs))

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_login_selectors_passed_to_explorer(self, mock_gen, mock_explore, mock_analyze):
        """前端三组登录 CSS 选择器应注入 explore_config['login_selectors'] 透传给引擎。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_explore.return_value = self._fake_har()
        mock_analyze.return_value = {'analyzed': 2, 'failed': False}

        run = self._make_run()
        run.input_config['api_scan'].update({
            'username_sel': 'input[name="username"]',
            'password_sel': 'input[type="password"]',
            'submit_sel': 'button.login-btn',
        })
        run.save()

        from apps.pipeline.services import run_phase1
        run_phase1(str(run.id))

        mock_explore.assert_called_once()
        call_args = mock_explore.call_args
        config = call_args.args[3] if call_args.args else call_args.kwargs.get('config')
        self.assertEqual(config.get('login_selectors'), {
            'username_sel': 'input[name="username"]',
            'password_sel': 'input[type="password"]',
            'submit_sel': 'button.login-btn',
        })

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_page_snapshots_saved_to_artifacts(self, mock_gen, mock_explore, mock_analyze):
        """探索产出的 page_snapshots 应存入 artifacts（供第二批 UI 用例生成）。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen
        fake = self._fake_har()
        mock_explore.return_value = fake
        mock_analyze.return_value = {'analyzed': 2, 'failed': False}

        run = self._make_run()
        from apps.pipeline.services import run_phase1
        result = run_phase1(str(run.id))

        self.assertEqual(len(result.artifacts.get('page_snapshots', [])), 2)
        self.assertEqual(result.artifacts.get('page_snapshot_count'), 2)

    @patch('apps.api_testing.services.analyze_api_requests', return_value=ANALYZE_OK)
    @patch('apps.ui_automation.site_explorer.explore_site_sync')
    @patch('apps.pipeline.services._run_generation')
    def test_review_runs_after_api_analysis(self, mock_gen, mock_explore, mock_analyze):
        """新编排：自动评审在浏览器探索 + 接口分析之后执行（stage_logs 顺序佐证）。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = '场景：登录'
            task.save()
        mock_gen.side_effect = _fake_gen
        mock_explore.return_value = self._fake_har()
        mock_analyze.return_value = {'analyzed': 2, 'failed': False}

        run = self._make_run()
        from apps.pipeline.services import run_phase1
        result = run_phase1(str(run.id))

        msgs = [l['msg'] for l in (result.stage_logs or [])]
        idx_explore_done = next(
            (i for i, m in enumerate(msgs) if m.startswith('浏览器探索完成')), -1)
        idx_api_analyze = next(
            (i for i, m in enumerate(msgs) if m.startswith('开始 AI 接口分析')), -1)
        idx_review = next(
            (i for i, m in enumerate(msgs) if m == '开始自动评审'), -1)
        self.assertGreaterEqual(idx_explore_done, 0, '缺少浏览器探索完成日志')
        self.assertGreaterEqual(idx_api_analyze, 0, '缺少接口分析日志')
        self.assertGreaterEqual(idx_review, 0, '缺少自动评审日志')
        self.assertLess(idx_explore_done, idx_api_analyze)
        self.assertLess(idx_api_analyze, idx_review)
        # 评审产物与接口产物都存在
        self.assertIsNotNone(result.artifacts.get('review_id'))
        self.assertIsNotNone(result.artifacts.get('api_collection_id'))


    @patch('apps.pipeline.services._run_generation')
    def test_analyze_unexpected_exception_fails_run(self, mock_gen):
        """analyze_api_requests 意外抛异常时同样 fail-hard，不能停在 api_analyzing。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = 'x'
            task.save()
        mock_gen.side_effect = _fake_gen

        run = self._make_run()
        run.artifacts['ui_case_ids'] = [999999]  # 隔离 Stage 3.5
        run.save()

        from apps.pipeline.services import run_phase1
        with patch('apps.api_testing.services.analyze_api_requests',
                   side_effect=RuntimeError('boom')), \
                patch('apps.ui_automation.site_explorer.explore_site_sync',
                      return_value=self._fake_har()):
            with self.assertRaises(RuntimeError):
                run_phase1(str(run.id))

        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'api_analyzing')
        self.assertIn('boom', run.error_message or '')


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

    def test_login_selectors_validation(self):
        """登录选择器必须是字符串；空白字符串应被拒绝（空选择器无意义）。"""
        # 合法：非空 CSS 选择器
        ok = self._payload(self.my_api.id)
        ok['api_scan']['username_sel'] = 'input[name="user"]'
        ok['api_scan']['password_sel'] = 'input[type="password"]'
        ok['api_scan']['submit_sel'] = 'button[type="submit"]'
        resp = self.client.post('/api/pipeline/runs/', ok, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.get(id=resp.data['id'])
        self.assertEqual(run.input_config['api_scan']['username_sel'], 'input[name="user"]')

        # 非法：空白字符串
        bad_blank = self._payload(self.my_api.id)
        bad_blank['api_scan']['username_sel'] = '   '
        resp = self.client.post('/api/pipeline/runs/', bad_blank, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # 非法：非字符串类型
        bad_type = self._payload(self.my_api.id)
        bad_type['api_scan']['submit_sel'] = 123
        resp = self.client.post('/api/pipeline/runs/', bad_type, format='json')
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



@override_settings(IS_TESTING=True)
class Phase1WithoutApiScanTests(TestCase):
    """回归：api_scan 未启用时 Stage 3/3.5/4 整段跳过，收尾不能踩 NameError。

    2026-11-18 发现：ui_case_ids 只在 api_scan 分支内赋值，收尾日志
    （f"，UI用例 {len(ui_case_ids)} 条"）在分支外引用 → api_scan 关闭的流水线
    必然 NameError，且该路径此前没有任何测试覆盖。
    """

    def setUp(self):
        from apps.projects.models import Project
        from apps.requirement_analysis.models import AIModelConfig, PromptConfig

        self.user = User.objects.create_user(username='pl_no_scan', password='pw')
        self.project = Project.objects.create(name='无扫描项目', owner=self.user)
        AIModelConfig.objects.create(
            name='W', model_type='deepseek', role='writer', base_url='https://x',
            model_name='m', is_active=True, created_by=self.user)
        PromptConfig.objects.create(
            name='W Prompt', prompt_type='writer', content='你是用例专家',
            is_active=True, created_by=self.user)

    @patch('apps.pipeline.services._run_generation')
    def test_completes_without_api_scan(self, mock_gen):
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = (
                '测试用例: 登录功能\n'
                '前置条件: 已注册用户\n'
                '测试步骤: 1. 输入账号 admin\n'
                '预期结果: 登录成功\n'
                '优先级: 高\n'
            )
            task.save()
        mock_gen.side_effect = _fake_gen

        from apps.pipeline.models import PipelineRun
        from apps.pipeline.services import run_phase1
        run = PipelineRun.objects.create(
            name='无接口扫描运行', project=self.project, created_by=self.user,
            source='text',
            input_config={'source': 'text', 'requirement_text': '登录功能'},
            options={'auto_review': False}, status='created', progress=0,
        )
        result = run_phase1(str(run.id))

        result.refresh_from_db()
        self.assertEqual(result.status, 'completed')
        self.assertTrue(result.artifacts.get('testcase_ids'))
        # 无 token 段时也要给出可读结构（前端据此隐藏用量卡片）
        self.assertIn('token_usage', result.artifacts)


@override_settings(IS_TESTING=True)
class ExploreYieldAssertTests(TestCase):
    """_assert_explore_yielded：接口站点 0 请求不得被页面快照豁免（P1-2）。"""

    def setUp(self):
        from apps.projects.models import Project
        self.user = User.objects.create_user(username='pl_yield', password='pw')
        self.project = Project.objects.create(name='产出校验', owner=self.user)

    def _make_run(self):
        from apps.pipeline.models import PipelineRun
        return PipelineRun.objects.create(
            name='产出校验运行', project=self.project, created_by=self.user,
            source='text', input_config={'source': 'text', 'requirement_text': 'x'},
            options={}, status='browser_exploring', progress=55,
        )

    def test_api_site_zero_requests_with_snapshots_fails(self):
        from apps.pipeline.services import _assert_explore_yielded
        run = self._make_run()
        with self.assertRaises(RuntimeError):
            _assert_explore_yielded(
                run, 'manual', request_count=8, page_snapshot_count=5,
                site_reports=[{'url': 'https://api.test.com', 'role': 'api',
                               'request_count': 0}],
                api_request_count=0,
            )
        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'browser_exploring')

    def test_page_site_only_snapshots_passes(self):
        from apps.pipeline.services import _assert_explore_yielded
        run = self._make_run()
        # 无接口站点、只有页面快照 → 告警放行，run 状态不变
        _assert_explore_yielded(
            run, 'manual', request_count=0, page_snapshot_count=5,
            site_reports=[], api_request_count=None,
        )
        run.refresh_from_db()
        self.assertEqual(run.status, 'browser_exploring')
        self.assertIsNone(run.artifacts.get('failed_stage'))

    def test_nothing_collected_fails(self):
        from apps.pipeline.services import _assert_explore_yielded
        run = self._make_run()
        with self.assertRaises(RuntimeError):
            _assert_explore_yielded(
                run, 'ai_explore', request_count=0, page_snapshot_count=0,
                site_reports=[], api_request_count=None,
            )
        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')


@override_settings(IS_TESTING=True)
class Stage0ApiAnalysisPreflightTests(TestCase):
    """Stage 0 必须拦住「接口分析无可用模型配置」。

    回归背景（2026-11-19）：配置缺失此前要跑到 Stage 4 才暴露，实测让一条流水线
    白跑 48 分钟（需求分析 + 浏览器探索 + UI 用例生成全部做完后才失败）。
    """

    def setUp(self):
        from apps.projects.models import Project
        from apps.requirement_analysis.models import AIModelConfig, PromptConfig

        self.user = User.objects.create_user(username='pl_preflight', password='pass')
        self.project = Project.objects.create(name='前置检查', owner=self.user)
        # writer 存在但 api_key 为空：write 阶段不校验 key，接口分析阶段视为不可用
        AIModelConfig.objects.create(
            name='W', model_type='deepseek', role='writer', base_url='https://x',
            model_name='m', is_active=True, api_key='', created_by=self.user)
        PromptConfig.objects.create(
            name='WP', prompt_type='writer', content='p', is_active=True,
            created_by=self.user)

    def _make_run(self, api_scan_enabled=True):
        from apps.pipeline.models import PipelineRun
        api_scan = {'enabled': True, 'api_project_id': 9999} if api_scan_enabled else {'enabled': False}
        return PipelineRun.objects.create(
            name='前置检查运行', project=self.project, created_by=self.user,
            source='text',
            input_config={'source': 'text', 'requirement_text': 'x', 'api_scan': api_scan},
            options={}, status='created', progress=0,
        )

    def test_missing_api_analysis_config_fails_at_start(self):
        from apps.pipeline.services import run_phase1
        run = self._make_run()
        with self.assertRaises(RuntimeError):
            run_phase1(str(run.id))

        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertIn('接口分析模型配置', run.error_message)
        self.assertEqual(run.artifacts.get('failed_stage'), 'analyzing')
        # 关键：前几个阶段一个都没跑，不能留下需求/用例产物
        self.assertFalse(run.artifacts.get('requirement_task_id'))
        self.assertFalse(run.artifacts.get('testcase_ids'))

    @patch('apps.pipeline.services._run_generation')
    def test_api_scan_disabled_does_not_require_analysis_config(self, mock_gen):
        """api_scan 关闭时 Stage 4 不执行，不该因为没分析配置而拦下流水线。"""
        def _fake_gen(task, usage_holder=None, credentials=None):
            task.status = 'completed'
            task.final_test_cases = (
                '测试用例: 登录功能\n'
                '前置条件: 已注册用户\n'
                '测试步骤: 1. 输入账号 admin\n'
                '预期结果: 登录成功\n'
                '优先级: 高\n'
            )
            task.save()
        mock_gen.side_effect = _fake_gen

        from apps.pipeline.services import run_phase1
        run = self._make_run(api_scan_enabled=False)
        result = run_phase1(str(run.id))

        result.refresh_from_db()
        self.assertEqual(result.status, 'completed')


@override_settings(IS_TESTING=True)
class ExploreFailureAttributionTests(TestCase):
    """0 产出归因：全部站点都因 LLM 侧失败时，头号原因必须是网关。

    2026-11-19 事故：网关饱和 3.5 分钟，两条站点全部挂在 LLM 预检上，但流水线
    报的是「采集链路异常 / 登录态失效 / 目标站点不可达」——把用户引去查站点和
    账号（PITFALLS #36：报错归因错比不报错更难查）。
    """

    def setUp(self):
        from apps.projects.models import Project
        self.user = User.objects.create_user(username='pl_attr', password='pw')
        self.project = Project.objects.create(name='归因', owner=self.user)

    def _make_run(self):
        from apps.pipeline.models import PipelineRun
        return PipelineRun.objects.create(
            name='归因运行', project=self.project, created_by=self.user,
            source='text', input_config={'source': 'text', 'requirement_text': 'x'},
            options={}, status='browser_exploring', progress=55,
        )

    def test_all_sites_llm_failure_blames_gateway(self):
        from apps.pipeline.services import _assert_explore_yielded
        run = self._make_run()
        llm_err = ('AI 探索所依赖的 LLM 网关不可用（持续）：http://192.168.2.10:3000/v1'
                   '（model=Qwen3）')
        with self.assertRaises(RuntimeError):
            _assert_explore_yielded(
                run, 'ai_explore', request_count=0, page_snapshot_count=0,
                site_reports=[
                    {'url': 'http://a/1', 'role': 'page', 'request_count': 0,
                     'snapshot_count': 0, 'error': llm_err},
                    {'url': 'http://b/2', 'role': 'page', 'request_count': 0,
                     'snapshot_count': 0, 'error': llm_err},
                ],
                api_request_count=None,
            )
        run.refresh_from_db()
        msg = run.error_message or ''
        self.assertIn('LLM', msg)
        self.assertIn('与目标站点/登录配置无关', msg,
                      '必须明确排除站点/登录，否则用户会去查错方向')
        self.assertNotIn('登录态失效只采到登录页', msg)

    def test_mixed_failure_keeps_generic_message(self):
        """一站 LLM 失败、一站登录失效 → 不能一口咬定是网关。"""
        from apps.pipeline.services import _assert_explore_yielded
        run = self._make_run()
        with self.assertRaises(RuntimeError):
            _assert_explore_yielded(
                run, 'ai_explore', request_count=0, page_snapshot_count=0,
                site_reports=[
                    {'url': 'http://a/1', 'role': 'page', 'request_count': 0,
                     'snapshot_count': 0,
                     'error': 'AI 探索所依赖的 LLM 网关不可用：x'},
                    {'url': 'http://b/2', 'role': 'api', 'request_count': 0,
                     'snapshot_count': 0, 'error': '登录失败：用户名或密码错误'},
                ],
                api_request_count=None,
            )
        run.refresh_from_db()
        self.assertNotIn('与目标站点/登录配置无关', run.error_message or '')
