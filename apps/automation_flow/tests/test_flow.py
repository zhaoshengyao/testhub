# -*- coding: utf-8 -*-
"""自动化编排模块测试（B1+B2 范围）。

约束：不真跑 Playwright 子进程（执行阶段 mock 掉 LongRunningTaskRunner），
不依赖 Celery（enqueue 用 eager 调用或 mock delay）。
"""
import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.api_testing.models import Environment as ApiEnvironment, TestSuite as ApiTestSuite
from apps.defects.models import Defect, DefectComment
from apps.projects.models import Project
from apps.testcases.models import TestCase as CoreTestCase
from apps.ui_automation.models import Element, LocatorStrategy, TestCase as UiTestCase, TestSuite

from ..matcher import (
    is_direct_nav_step,
    match_api_requests_by_description,
    match_element_by_description,
    parse_action,
)
from ..models import AutomationFlowRun, AutomationReport
from ..services import (
    _auto_create_defects,
    confirm_defects,
    create_flow,
    generate_final_report,
    list_flow_defects,
    run_flow,
)
from .. import services

User = get_user_model()


def _mk_project(user, **kw):
    defaults = dict(name='编排测试项目', owner=user, status='active')
    defaults.update(kw)
    return Project.objects.create(**defaults)


def _mk_core_case(project, **kw):
    defaults = dict(
        project=project,
        title='登录功能-输入账号密码点击登录',
        steps='1. 输入用户名 admin\n2. 输入密码 123456\n3. 点击登录按钮',
        expected_result='页面跳转到首页',
        test_type='ui',
        status='draft',
        author=project.owner,
    )
    defaults.update(kw)
    return CoreTestCase.objects.create(**defaults)


def _mk_element(project, name, **kw):
    ls, _ = LocatorStrategy.objects.get_or_create(name='css', defaults={'description': 'css'})
    defaults = dict(project=project, name=name, locator_strategy=ls,
                    locator_value='.btn', page='/login', element_type='BUTTON')
    defaults.update(kw)
    return Element.objects.create(**defaults)


class MatcherTests(TestCase):
    """元素匹配器（宁缺勿错红线）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='matcher-user', password='x')
        self.project = _mk_project(self.user)
        self.login_btn = _mk_element(self.project, '登录按钮@/login', description='登录页提交按钮')
        self.user_input = _mk_element(self.project, '用户名输入框@/login', description='用户名输入框')
        self.other_page_btn = _mk_element(self.project, '登录按钮@/home', description='首页按钮', page='/home')

    def test_parse_action_click(self):
        action, needs = parse_action('点击登录按钮')
        self.assertEqual(action, 'click')
        self.assertTrue(needs)

    def test_parse_action_fill(self):
        action, needs = parse_action('输入用户名 admin')
        self.assertEqual(action, 'fill')
        self.assertTrue(needs)

    def test_parse_action_default_wait(self):
        action, needs = parse_action('等待页面加载完成')
        self.assertEqual(action, 'waitFor')
        self.assertFalse(needs)

    def test_match_label_exact(self):
        el, conf = match_element_by_description(self.project, '点击登录按钮', page_hint='/login')
        self.assertEqual(el.id, self.login_btn.id)
        self.assertGreaterEqual(conf, 0.34)

    def test_match_without_page_hint_still_finds(self):
        el, _ = match_element_by_description(self.project, '点击登录按钮')
        # 无 page_hint 时两个同名元素都可能命中——只要求命中一个真实元素
        self.assertIn(el.id, {self.login_btn.id, self.other_page_btn.id})

    def test_no_match_returns_none(self):
        el, conf = match_element_by_description(self.project, '上传一份非常独特的附件xyz')
        self.assertIsNone(el)

    def test_page_hint_excludes_other_pages(self):
        el, _ = match_element_by_description(self.project, '点击登录按钮', page_hint='/home')
        self.assertEqual(el.id, self.other_page_btn.id)

    def test_quoted_name_exact_match(self):
        """WP6：引号内名字与元素 label 完全相等 → 满分确定匹配。"""
        el, conf = match_element_by_description(
            self.project, '点击“登录按钮”完成登录', page_hint='/login')
        self.assertEqual(el.id, self.login_btn.id)
        self.assertGreaterEqual(conf, 0.99)

    def test_quoted_core_word_exact_match(self):
        """WP6：引号内为核心词（去掉类型后缀）也命中。"""
        el, conf = match_element_by_description(
            self.project, '在“登录”处点击', page_hint='/login')
        self.assertEqual(el.id, self.login_btn.id)
        self.assertGreaterEqual(conf, 0.99)

    def test_quoted_name_no_false_positive(self):
        """WP6：引号名与元素完全无关时不误配。"""
        el, conf = match_element_by_description(
            self.project, '点击“购物车”', page_hint='/login')
        self.assertIsNone(el)


class CreateFlowTests(TestCase):
    """触发校验（服务端）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='flow-user', password='x')
        self.client.force_authenticate(user=self.user)
        self.project = _mk_project(self.user, name='触发校验项目')

    def test_reject_case_not_in_project(self):
        other_project = _mk_project(self.user, name='别项目')
        case = _mk_core_case(other_project)
        with self.assertRaises(ValueError):
            create_flow(
                user=self.user, project_id=self.project.id, case_ids=[case.id],
            )

    def test_reject_missing_ui_base_url(self):
        case = _mk_core_case(self.project)
        with self.assertRaises(ValueError) as ctx:
            create_flow(user=self.user, project_id=self.project.id, case_ids=[case.id])
        self.assertIn('ui_base_url', str(ctx.exception))

    def test_ui_base_url_override_fills_empty_project(self):
        """对话框补填：空项目用 override 启动并回写项目（下次无需再填）。"""
        _mk_element(self.project, '登录按钮@/login')
        case = _mk_core_case(self.project)
        flow = create_flow(
            user=self.user, project_id=self.project.id, case_ids=[case.id],
            ui_base_url='http://override.example/')
        self.assertEqual(flow.ui_base_url, 'http://override.example/')
        self.project.refresh_from_db()
        self.assertEqual(self.project.ui_base_url, 'http://override.example/')
        self.assertEqual(flow.allocation[str(case.id)], 'ui')

    def test_ui_base_url_override_rejects_non_http(self):
        """补填值非 http(s) 协议 → 拒绝启动。"""
        case = _mk_core_case(self.project)
        with self.assertRaises(ValueError) as ctx:
            create_flow(
                user=self.user, project_id=self.project.id, case_ids=[case.id],
                ui_base_url='ftp://nope.example/')
        self.assertIn('http', str(ctx.exception))

    def test_reject_no_element_assets(self):
        self.project.ui_base_url = 'http://127.0.0.1:8000'
        self.project.save()
        case = _mk_core_case(self.project)
        with self.assertRaises(ValueError) as ctx:
            create_flow(user=self.user, project_id=self.project.id, case_ids=[case.id])
        self.assertIn('元素', str(ctx.exception))

    def test_ok_with_element_assets(self):
        self.project.ui_base_url = 'http://127.0.0.1:8000'
        self.project.save()
        _mk_element(self.project, '登录按钮@/login')
        case = _mk_core_case(self.project)
        flow = create_flow(user=self.user, project_id=self.project.id, case_ids=[case.id])
        self.assertEqual(flow.status, AutomationFlowRun.STATUS_CREATED)
        self.assertEqual(flow.allocation[str(case.id)], 'ui')

    def test_functional_defaults_to_skip(self):
        self.project.ui_base_url = 'http://127.0.0.1:8000'
        self.project.save()
        _mk_element(self.project, '按钮@/login')
        case = _mk_core_case(self.project, test_type='functional')
        flow = create_flow(user=self.user, project_id=self.project.id, case_ids=[case.id])
        self.assertEqual(flow.allocation[str(case.id)], 'skip')

    def test_api_env_must_belong_or_global(self):
        someone = User.objects.create_user(username='other', password='x')
        other_project = _mk_project(someone, name='他人项目')
        env = ApiEnvironment.objects.create(
            name='他人LOCAL', scope='LOCAL', project=other_project, created_by=someone)
        self.project.ui_base_url = 'http://127.0.0.1:8000'
        self.project.save()
        _mk_element(self.project, '按钮@/login')
        case = _mk_core_case(self.project, test_type='api')
        with self.assertRaises(ValueError) as ctx:
            create_flow(
                user=self.user, project_id=self.project.id, case_ids=[case.id],
                case_allocations=[{'case_id': case.id, 'target': 'api'}],
                api_environment_id=env.id,
            )
        self.assertIn('接口环境', str(ctx.exception))


class RunFlowTests(TestCase):
    """状态机 + 生成 + 执行（子进程 mock）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='run-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        _mk_element(self.project, '登录按钮@/login')
        _mk_element(self.project, '用户名输入框@/login')
        self.case = _mk_core_case(self.project)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_full_flow_ui_branch(self, MockRunner):
        runner = MockRunner.return_value
        runner.status = 'success'
        runner.error = None

        flow = create_flow(user=self.user, project_id=self.project.id, case_ids=[self.case.id])
        # 直接同步跑（绕过 Celery）
        run_flow(str(flow.id))
        flow.refresh_from_db()

        self.assertEqual(flow.status, AutomationFlowRun.STATUS_COMPLETED)
        self.assertEqual(flow.progress, 100)

        # 产物校验
        artifacts = flow.artifacts
        self.assertIn('ui_case_ids', artifacts)
        ui_case_id = artifacts['ui_case_ids'][0]
        ui_case = UiTestCase.objects.filter(id=ui_case_id).first()
        self.assertIsNotNone(ui_case)
        cm = artifacts['case_map'][str(self.case.id)]
        self.assertEqual(cm['status'], 'generated')
        self.assertEqual(cm['ui_case_id'], ui_case_id)

        # 报告 version=1
        self.assertTrue(AutomationReport.objects.filter(flow=flow, version=1).exists())

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_skipped_when_no_elements_for_case(self, MockRunner):
        """方案 v3 Stage A：无 Element 资产且无快照 → 用例标 skipped，不生成。"""
        empty_project = _mk_project(self.user, name='空项目', ui_base_url='http://127.0.0.1:8000')
        case = _mk_core_case(empty_project)
        flow = AutomationFlowRun.objects.create(
            project=empty_project, creator=self.user,
            source_case_ids=[case.id], allocation={str(case.id): 'ui'},
            ui_base_url=empty_project.ui_base_url,
        )
        runner = MockRunner.return_value
        runner.status = 'success'
        run_flow(str(flow.id))
        flow.refresh_from_db()
        cm = flow.artifacts['case_map'][str(case.id)]
        self.assertEqual(cm['status'], 'skipped')
        self.assertIn('Element', cm.get('reason', ''))
        self.assertEqual(flow.status, AutomationFlowRun.STATUS_COMPLETED)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_needs_manual_binding_marked(self, MockRunner):
        runner = MockRunner.return_value
        runner.status = 'success'
        # 步骤文本与元素完全不相关
        self.case.steps = '1. 点击一个非常独特的不存在按钮xyzq'
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        run_flow(str(flow.id))
        flow.refresh_from_db()
        from apps.ui_automation.models import TestCaseStep
        steps = TestCaseStep.objects.filter(test_case__in=flow.artifacts['ui_case_ids'])
        self.assertTrue(any(s.description.startswith('[需人工绑定]') for s in steps))


class ApiViewTests(TestCase):
    """视图鉴权与写保护。"""

    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create_user(username='api-owner', password='x')
        self.other = User.objects.create_user(username='api-other', password='x')
        self.project = _mk_project(self.owner, name='API项目', ui_base_url='http://127.0.0.1:8000')
        _mk_element(self.project, '登录按钮@/login')
        self.case = _mk_core_case(self.project)
        self.client.force_authenticate(user=self.owner)

    def _create_via_api(self):
        return self.client.post('/api/automation-flow/flows/', {
            'project_id': self.project.id,
            'case_ids': [self.case.id],
        }, format='json')

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    @mock.patch('apps.automation_flow.tasks.run_automation_flow.delay')
    def test_create_flow_api(self, mock_delay, MockRunner):
        resp = self._create_via_api()
        self.assertEqual(resp.status_code, 201)
        mock_delay.assert_called_once()

    def _add_other_to_project(self):
        """让 other 用户成为项目成员（能看到 flow），但不是创建人 → 403 而非 404。"""
        from apps.projects.models import ProjectMember
        ProjectMember.objects.create(project=self.project, user=self.other)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    @mock.patch('apps.automation_flow.tasks.run_automation_flow.delay')
    def test_cancel_requires_owner(self, mock_delay, MockRunner):
        resp = self._create_via_api()
        flow_id = resp.data['id']
        self._add_other_to_project()
        self.client.force_authenticate(user=self.other)
        resp2 = self.client.post(f'/api/automation-flow/flows/{flow_id}/cancel/')
        self.assertEqual(resp2.status_code, 403)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    @mock.patch('apps.automation_flow.tasks.run_automation_flow.delay')
    def test_retry_requires_owner(self, mock_delay, MockRunner):
        resp = self._create_via_api()
        flow_id = resp.data['id']
        self._add_other_to_project()
        self.client.force_authenticate(user=self.other)
        resp2 = self.client.post(f'/api/automation-flow/flows/{flow_id}/retry/')
        self.assertEqual(resp2.status_code, 403)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    @mock.patch('apps.automation_flow.tasks.run_automation_flow.delay')
    def test_reports_action(self, mock_delay, MockRunner):
        runner = MockRunner.return_value
        runner.status = 'success'
        resp = self._create_via_api()
        flow_id = resp.data['id']
        # 同步跑完
        run_flow(flow_id)
        resp2 = self.client.get(f'/api/automation-flow/flows/{flow_id}/reports/')
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(len(resp2.data), 1)
        self.assertEqual(resp2.data[0]['version'], 1)


class FinalReportTests(TestCase):
    """B4 终版报告：仅待确认状态可生成；未决缺陷视为放弃删除。"""

    def setUp(self):
        self.user = User.objects.create_user(username='final-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://x')
        self.flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[], allocation={},
        )

    def test_final_requires_awaiting(self):
        """非待确认状态生成终版 → ValueError（views 转 400）。"""
        with self.assertRaises(ValueError):
            generate_final_report(self.flow, self.user)

    def test_final_dismisses_undecided_and_stats(self):
        d1 = Defect.objects.create(title='[自动] d1', project=self.project,
                                   severity='major', status='pending',
                                   is_auto_generated=True, created_by=self.user)
        d2 = Defect.objects.create(title='[自动] d2', project=self.project,
                                   severity='major', status='open',
                                   is_auto_generated=True, confirmed_by=self.user,
                                   confirmed_at=timezone.now(), created_by=self.user)
        self.flow.status = AutomationFlowRun.STATUS_AWAITING_CONFIRMATION
        self.flow.artifacts = {'defect_ids': [d1.id, d2.id]}
        self.flow.save()
        flow = generate_final_report(self.flow, self.user, comment='备注')
        self.assertEqual(flow.status, AutomationFlowRun.STATUS_COMPLETED)
        self.assertFalse(Defect.objects.filter(id=d1.id).exists())  # 未决→删除
        self.assertTrue(Defect.objects.filter(id=d2.id).exists())   # 已确认→保留
        report = AutomationReport.objects.get(flow=flow, version=2)
        stats = report.summary['defect_stats']
        self.assertEqual(stats['auto_total'], 2)
        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['dismissed'], 1)
        self.assertEqual(report.content['confirm_comment'], '备注')


class UiExecutorRegressionTests(TestCase):
    """FIX-1 回归：执行器读 project.ui_base_url（不再访问幻影 base_url）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='fix1-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://fix1.example.com')

    def test_executor_reads_ui_base_url(self):
        """属性级断言：Project 实例没有 base_url；executor 依赖 ui_base_url。"""
        from apps.ui_automation.test_executor import TestExecutor
        suite = TestSuite.objects.create(project=self.project, name='FIX1套件')
        executor = TestExecutor(test_suite=suite)
        # FIX-1 后：执行器启动前只应读 ui_base_url；读 base_url 会 AttributeError
        self.assertTrue(hasattr(self.project, 'ui_base_url'))
        self.assertFalse(hasattr(self.project, 'base_url'))
        self.assertEqual(self.project.ui_base_url, 'http://fix1.example.com')
        # 源码级断言：不再包含幻影字段访问
        import inspect
        src = inspect.getsource(type(executor))
        self.assertNotIn('project.base_url', src.replace('project.ui_base_url', ''))


# ---------------------------------------------------------------------------
# B3 接口分支（2026-12-01 小方案：匹配 / 组装去重 / 执行 / Allure / 报告口径）
# ---------------------------------------------------------------------------

def _mk_api_request(project, name, url='/api/user/login', method='POST', **kw):
    from apps.api_testing.models import ApiCollection, ApiRequest
    collection = kw.pop('collection', None) or ApiCollection.objects.create(
        name='默认集合', project=project)
    defaults = dict(
        collection=collection, name=name, description='',
        request_type='HTTP', method=method, url=url,
        assertions=[{'type': 'status_code', 'operator': 'equals', 'value': 200}],
        extractors=[],
        created_by=project.owner,
    )
    defaults.update(kw)
    return ApiRequest.objects.create(**defaults)


class ApiMatcherTests(TestCase):
    """接口请求匹配器（宁缺勿错；只匹配 HTTP）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='api-matcher-user', password='x')
        self.project = _mk_project(self.user)
        self.login_api = _mk_api_request(self.project, name='用户登录接口', url='/api/user/login')
        _mk_api_request(self.project, name='注销接口', url='/api/user/logout')

    def test_match_by_name_and_url(self):
        hits = match_api_requests_by_description(
            self.project, '验证用户登录接口返回 token，调用 /api/user/login')
        self.assertTrue(hits)
        self.assertEqual(hits[0][0].id, self.login_api.id)

    def test_no_match_returns_empty(self):
        hits = match_api_requests_by_description(
            self.project, '导出月度报表并生成 excel 文件')
        self.assertEqual(hits, [])

    def test_websocket_type_excluded(self):
        _mk_api_request(self.project, name='用户登录接口WS', url='/ws/login',
                        request_type='WEBSOCKET')
        hits = match_api_requests_by_description(self.project, 'websocket 用户登录接口')
        self.assertTrue(all(req.request_type == 'HTTP' for req, _s in hits))


class ApiBranchFlowTests(TestCase):
    """B3 接口分支端到端（引擎与 Allure mock；不真打 HTTP）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='b3-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        self.env = ApiEnvironment.objects.create(
            name='B3全局环境', scope='GLOBAL', is_active=True, created_by=self.user)
        self.login_req = _mk_api_request(self.project, name='用户登录接口', url='/api/user/login')

    @staticmethod
    def _fake_engine_result(test_suite, executed_by, execution=None, environment=None):
        from apps.api_testing.models import TestExecution as ApiTestExecution
        ex = ApiTestExecution.objects.create(
            test_suite=test_suite, status='COMPLETED',
            start_time=timezone.now(), end_time=timezone.now(),
            total_requests=1, passed_requests=1, failed_requests=0,
            executed_by=executed_by,
        )
        return {'success': True, 'execution': ex, 'results': [],
                'passed_count': 1, 'failed_count': 0, 'total_count': 1,
                'context_snapshot': {}}

    def _mk_api_flow(self, cases, allocation=None):
        alloc = allocation or {str(c.id): 'api' for c in cases}
        return AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[c.id for c in cases], allocation=alloc,
            api_environment=self.env,
        )

    @mock.patch('apps.api_testing.allure_builder.build_allure_report', return_value='execution_1')
    @mock.patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite')
    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_api_branch_full_flow(self, MockRunner, MockEngine, MockAllure):
        """无 UI 用例时接口分支独立执行（回归 Stage D 早退重构）+ 全链路产物。"""
        MockEngine.side_effect = self._fake_engine_result
        case = _mk_core_case(self.project, title='用户登录接口校验',
                             steps='1. 调用用户登录接口 /api/user/login\n2. 校验返回 code 为 0',
                             expected_result='登录成功返回 token', test_type='api')
        flow = self._mk_api_flow([case])
        run_flow(str(flow.id))
        flow.refresh_from_db()

        self.assertEqual(flow.status, AutomationFlowRun.STATUS_COMPLETED)
        artifacts = flow.artifacts
        suite = ApiTestSuite.objects.get(id=artifacts['api_suite_id'])
        self.assertTrue(suite.continue_on_failure)
        self.assertEqual(suite.environment_id, self.env.id)
        cm = artifacts['case_map'][str(case.id)]
        self.assertEqual(cm['status'], 'generated')
        self.assertEqual(cm['api_request_ids'], [self.login_req.id])
        self.assertEqual(artifacts['api_execution_stats']['passed'], 1)
        self.assertEqual(artifacts['api_allure_report'], 'execution_1')

        # 红线：资产未被改动；覆盖层持有深拷贝断言
        self.login_req.refresh_from_db()
        self.assertEqual(self.login_req.assertions,
                         [{'type': 'status_code', 'operator': 'equals', 'value': 200}])
        sreq = suite.testsuiterequest_set.get(request_id=self.login_req.id)
        self.assertEqual(sreq.assertions, self.login_req.assertions)

        # 报告：source=api + 请求级口径标注
        report = AutomationReport.objects.get(flow=flow, version=1)
        executions = report.summary['executions']
        self.assertEqual([e['source'] for e in executions], ['api'])
        self.assertEqual(executions[0]['count_unit'], 'request')

    @mock.patch('apps.api_testing.allure_builder.build_allure_report', return_value='execution_2')
    @mock.patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite')
    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_api_dedup_merge(self, MockRunner, MockEngine, MockAllure):
        """P1-4：两条用例命中同一 ApiRequest → 套件内仅一条关联，来源可追溯。"""
        MockEngine.side_effect = self._fake_engine_result
        c1 = _mk_core_case(self.project, title='用户登录接口正向校验',
                           steps='调用用户登录接口 /api/user/login', test_type='api')
        c2 = _mk_core_case(self.project, title='用户登录接口异常校验',
                           steps='调用用户登录接口 /api/user/login', test_type='api')
        flow = self._mk_api_flow([c1, c2])
        run_flow(str(flow.id))
        flow.refresh_from_db()

        suite = ApiTestSuite.objects.get(id=flow.artifacts['api_suite_id'])
        self.assertEqual(suite.testsuiterequest_set.count(), 1)  # 唯一约束未炸
        self.assertEqual(sorted(flow.artifacts['api_request_sources'][str(self.login_req.id)]),
                         sorted([c1.id, c2.id]))
        self.assertEqual(flow.artifacts['api_matched'], 2)

    def test_api_unmatched_no_suite(self):
        """匹配不到 → unmatched，不建套件、不执行、不造请求（红线）。"""
        case = _mk_core_case(self.project, title='完全无关的用例xyzq',
                             steps='1. 做一件非常独特的事情', test_type='api')
        flow = self._mk_api_flow([case])
        run_flow(str(flow.id))
        flow.refresh_from_db()
        self.assertEqual(flow.status, AutomationFlowRun.STATUS_COMPLETED)
        self.assertEqual(flow.artifacts['case_map'][str(case.id)]['status'], 'unmatched')
        self.assertNotIn('api_suite_id', flow.artifacts)
        self.assertNotIn('api_execution_id', flow.artifacts)

    def test_api_skipped_without_pool(self):
        """Stage A：项目无 ApiRequest 资产池 → 用例标 skipped，流程不失败。"""
        empty = _mk_project(self.user, name='无接口资产项目')
        case = _mk_core_case(empty, title='用户登录接口校验', test_type='api')
        flow = AutomationFlowRun.objects.create(
            project=empty, creator=self.user,
            source_case_ids=[case.id], allocation={str(case.id): 'api'},
            api_environment=self.env,
        )
        run_flow(str(flow.id))
        flow.refresh_from_db()
        self.assertEqual(flow.status, AutomationFlowRun.STATUS_COMPLETED)
        cm = flow.artifacts['case_map'][str(case.id)]
        self.assertEqual(cm['status'], 'skipped')
        self.assertIn('ApiRequest', cm.get('reason', ''))
        self.assertNotIn('api_suite_id', flow.artifacts)


# ---------------------------------------------------------------------------
# B4 缺陷自动建账 + 确认 + 终版报告（2026-12-01 小方案 D1-D4）
# ---------------------------------------------------------------------------

class B4ApiDefectFlowTests(TestCase):
    """B4：接口执行失败 → 自动建账 → awaiting → 确认 → 终版（引擎 mock）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='b4-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        self.env = ApiEnvironment.objects.create(
            name='B4全局环境', scope='GLOBAL', is_active=True, created_by=self.user)
        self.login_req = _mk_api_request(self.project, name='用户登录接口', url='/api/user/login')

    @staticmethod
    def _fake_engine_fail_result(test_suite, executed_by, execution=None, environment=None):
        """接口失败桩：1 条请求断言失败（status_code 500 ≠ 200）。"""
        from apps.api_testing.models import TestExecution as ApiTestExecution
        ex = ApiTestExecution.objects.create(
            test_suite=test_suite, status='FAILED',
            start_time=timezone.now(), end_time=timezone.now(),
            total_requests=1, passed_requests=0, failed_requests=1,
            executed_by=executed_by,
            results=[{
                'name': '用户登录接口', 'method': 'POST', 'url': '/api/user/login',
                'status_code': 500, 'response_time': 12.0, 'passed': False,
                'error': 'Assertion failed: status_code equals 200 (got 500)',
                'assertions_results': [{'name': 'status_code', 'type': 'equals',
                                        'passed': False, 'error': 'expected 200 got 500'}],
                'extracted_variables': {}, 'extractor_results': [],
            }],
        )
        return {'success': False, 'execution': ex, 'results': ex.results,
                'passed_count': 0, 'failed_count': 1, 'total_count': 1,
                'context_snapshot': {}}

    def _mk_failed_api_flow(self):
        case = _mk_core_case(self.project, title='用户登录接口校验',
                             steps='调用用户登录接口 /api/user/login', test_type='api')
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[case.id], allocation={str(case.id): 'api'},
            api_environment=self.env,
        )
        return case, flow

    def _run_failed_flow(self, flow):
        with mock.patch('apps.api_testing.allure_builder.build_allure_report',
                        return_value='execution_b4'), \
             mock.patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite',
                        side_effect=self._fake_engine_fail_result), \
             mock.patch('apps.automation_flow.services.LongRunningTaskRunner'):
            run_flow(str(flow.id))
        flow.refresh_from_db()
        return flow

    def test_api_fail_creates_pending_defect_and_awaits(self):
        """D1+D2：失败请求 → pending 缺陷（含源用例 FK），流程挂起待确认。"""
        case, flow = self._mk_failed_api_flow()
        self._run_failed_flow(flow)

        self.assertEqual(flow.status, AutomationFlowRun.STATUS_AWAITING_CONFIRMATION)
        self.assertEqual(len(flow.artifacts['defect_ids']), 1)
        defect = Defect.objects.get(id=flow.artifacts['defect_ids'][0])
        self.assertEqual(defect.status, 'pending')
        self.assertTrue(defect.is_auto_generated)
        self.assertEqual(defect.testcase_id, case.id)
        self.assertEqual(defect.project_id, self.project.id)
        self.assertEqual(defect.severity, 'major')
        dmap = flow.artifacts['defect_map'][str(defect.id)]
        self.assertEqual(dmap['kind'], 'api')
        self.assertEqual(dmap['source_case_id'], case.id)
        # 清单接口（views defects action 的数据源）
        rows = list_flow_defects(flow)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], defect.id)
        self.assertEqual(rows[0]['kind'], 'api')

    def test_confirm_then_final_records_comment_and_stats(self):
        """D3+D4：确认→open+confirmed_by/at+评论；终版 v2 记录统计与备注。"""
        case, flow = self._mk_failed_api_flow()
        self._run_failed_flow(flow)
        defect_id = flow.artifacts['defect_ids'][0]

        result = confirm_defects(flow, self.user, defect_ids=[defect_id],
                                 comment='确认为有效缺陷')
        self.assertEqual(result['confirmed'], 1)
        defect = Defect.objects.get(id=defect_id)
        self.assertEqual(defect.status, 'open')
        self.assertEqual(defect.confirmed_by, self.user)
        self.assertIsNotNone(defect.confirmed_at)
        self.assertTrue(DefectComment.objects.filter(
            defect_id=defect_id, author=self.user, content='确认为有效缺陷').exists())
        flow.refresh_from_db()
        self.assertEqual(flow.status, AutomationFlowRun.STATUS_AWAITING_CONFIRMATION)  # 留待终版

        flow2 = generate_final_report(flow, self.user, comment='终版备注')
        self.assertEqual(flow2.status, AutomationFlowRun.STATUS_COMPLETED)
        report = AutomationReport.objects.get(flow=flow2, version=2)
        stats = report.summary['defect_stats']
        self.assertEqual(stats['auto_total'], 1)
        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['dismissed'], 0)
        self.assertEqual(report.content['confirm_comment'], '终版备注')
        self.assertEqual(report.content['defects'][0]['id'], defect_id)

    def test_final_dismisses_undecided_defect(self):
        """D3 反向：不勾选直接生成终版 → 未决缺陷删除（放弃）。"""
        case, flow = self._mk_failed_api_flow()
        self._run_failed_flow(flow)
        defect_id = flow.artifacts['defect_ids'][0]

        generate_final_report(flow, self.user)
        self.assertFalse(Defect.objects.filter(id=defect_id).exists())
        report = AutomationReport.objects.get(flow=flow, version=2)
        stats = report.summary['defect_stats']
        self.assertEqual(stats['confirmed'], 0)
        self.assertEqual(stats['dismissed'], 1)

    def test_confirm_rejects_foreign_defect(self):
        """红线：不能借道确认非本编排登记的缺陷。"""
        case, flow = self._mk_failed_api_flow()
        self._run_failed_flow(flow)
        foreign = Defect.objects.create(title='别人的缺陷', project=self.project,
                                        severity='minor', status='pending',
                                        is_auto_generated=True, created_by=self.user)
        with self.assertRaises(ValueError):
            confirm_defects(flow, self.user, defect_ids=[foreign.id])
        self.assertTrue(Defect.objects.filter(id=foreign.id, status='pending').exists())


class B4UiDefectUnitTests(TestCase):
    """B4：UI 失败行建账（不经执行器：直接构造 TestCaseExecution 与 artifacts）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='b4ui-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://u')
        self.case = _mk_core_case(self.project)
        self.ui_case = UiTestCase.objects.create(
            name='生成UI用例', project=self.project, status='draft', created_by=self.user)
        self.suite = TestSuite.objects.create(project=self.project, name='编排-b4ui-ui')
        self.flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            artifacts={
                'ui_suite_id': self.suite.id,
                'ui_case_ids': [self.ui_case.id],
                'case_map': {str(self.case.id): {
                    'status': 'generated', 'ui_case_id': self.ui_case.id,
                    'steps': 2, 'needs_binding': 0}},
                'executions': [{'source': 'ui', 'id': 999999, 'status': 'FAILED',
                                'passed': 0, 'failed': 1, 'total': 1,
                                'suite_id': self.suite.id}],
            })
        from apps.ui_automation.models import TestCaseExecution
        TestCaseExecution.objects.create(
            test_case=self.ui_case, project=self.project, test_suite=self.suite,
            execution_source='suite', status='failed',
            error_message='元素未找到: 登录按钮', created_by=self.user)

    def test_ui_failed_row_creates_defect(self):
        from ..services import _auto_create_defects
        _auto_create_defects(self.flow)
        self.flow.refresh_from_db()
        self.assertEqual(len(self.flow.artifacts['defect_ids']), 1)
        defect = Defect.objects.get(id=self.flow.artifacts['defect_ids'][0])
        self.assertEqual(defect.status, 'pending')
        self.assertEqual(defect.testcase_id, self.case.id)  # 反查到源核心用例
        self.assertIn('UI 用例执行失败', defect.title)
        self.assertEqual(self.flow.artifacts['defect_map'][str(defect.id)]['kind'], 'ui')

    def test_passing_flow_creates_no_defects(self):
        """无失败行 → 不建账（run_flow 端到端走 COMPLETED 分支）。"""
        from ..services import _auto_create_defects
        from apps.ui_automation.models import TestCaseExecution
        TestCaseExecution.objects.all().delete()
        _auto_create_defects(self.flow)
        self.flow.refresh_from_db()
        self.assertNotIn('defect_ids', self.flow.artifacts)


class B5ProductionReadinessTests(TestCase):
    """B5 生产化：retry 刷新心跳（僵尸巡检 pending 判据依赖）、
    ui_base_url 冻结值漂移即失败（D-a 执行前比对）。
    """

    def setUp(self):
        self.user = User.objects.create_user(username='b5-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://x')

    def test_retry_refreshes_last_heartbeat(self):
        """retry 后 last_heartbeat 必须刷新：否则老 run 翻 queued 后
        会被僵尸巡检的 pending 判据（按 last_heartbeat）立刻误判。"""
        from ..services import retry_flow
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[], allocation={}, status='failed',
            error_message='x')
        AutomationFlowRun.objects.filter(id=flow.id).update(last_heartbeat=None)

        with mock.patch('apps.automation_flow.tasks.run_automation_flow.delay'), \
                mock.patch('apps.automation_flow.services.LongRunningTaskRunner'):
            retry_flow(flow, self.user)

        flow.refresh_from_db()
        self.assertEqual(flow.status, 'queued')
        self.assertIsNotNone(flow.last_heartbeat)

    def test_ui_branch_fails_when_base_url_drifted(self):
        """触发时冻结的 ui_base_url 与项目当前值不一致 → RuntimeError，
        由 run_flow 落 failed，绝不拿新地址跑旧编排。"""
        from ..services import _execute_ui_branch
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[], allocation={},
            ui_base_url='http://frozen-host',
            artifacts={'ui_case_ids': [1], 'case_map': {}})
        self.project.ui_base_url = 'http://changed-host'
        self.project.save(update_fields=['ui_base_url'])

        with self.assertRaises(RuntimeError) as ctx:
            _execute_ui_branch(flow)
        self.assertIn('http://frozen-host', str(ctx.exception))
        self.assertIn('http://changed-host', str(ctx.exception))


class BindingTests(TestCase):
    """人工绑定：面板数据（binding_items）+ 批量绑定（bind_steps）。"""

    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create_user(username='bind-owner', password='x')
        self.other = User.objects.create_user(username='bind-other', password='x')
        self.project = _mk_project(self.owner, name='绑定项目',
                                   ui_base_url='http://127.0.0.1:8000')
        self.el_ok = _mk_element(self.project, '某按钮@/index', description='页面上的按钮')
        self.case = _mk_core_case(self.project)
        self.client.force_authenticate(user=self.owner)

    def _mk_flow_with_binding(self):
        """造一个含 [需人工绑定] 步骤的已完成编排（步骤文本与元素全无关）。"""
        self.case.steps = '1. 点击一个非常独特的不存在按钮xyzq'
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.owner,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        with mock.patch('apps.automation_flow.services.LongRunningTaskRunner') as mr:
            mr.return_value.status = 'success'
            run_flow(str(flow.id))
        flow.refresh_from_db()
        return flow

    def _need_step(self, flow):
        from apps.ui_automation.models import TestCaseStep
        return TestCaseStep.objects.filter(
            test_case__in=flow.artifacts['ui_case_ids'],
            description__startswith='[需人工绑定] ').first()

    def test_binding_items_lists_pending_steps_and_elements(self):
        flow = self._mk_flow_with_binding()
        resp = self.client.get(
            f'/api/automation-flow/flows/{flow.id}/binding_items/')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertGreaterEqual(len(data['items']), 1)
        self.assertIn('不存在按钮xyzq', data['items'][0]['description'])
        self.assertEqual(data['items'][0]['step_id'], self._need_step(flow).id)
        self.assertGreaterEqual(len(data['elements']), 1)
        self.assertEqual(data['needs_manual_binding'],
                         flow.artifacts.get('needs_manual_binding'))

    def test_bind_steps_clears_flag_and_refreshes_counts(self):
        flow = self._mk_flow_with_binding()
        step = self._need_step(flow)
        resp = self.client.post(
            f'/api/automation-flow/flows/{flow.id}/bind_steps/',
            {'bindings': [{'step_id': step.id, 'element_id': self.el_ok.id}]},
            format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['bound'], 1)
        self.assertEqual(resp.json()['needs_manual_binding'], 0)
        step.refresh_from_db()
        self.assertEqual(step.element_id, self.el_ok.id)
        self.assertFalse(step.description.startswith('[需人工绑定]'))
        flow.refresh_from_db()
        self.assertEqual(flow.artifacts.get('needs_manual_binding'), 0)

    def test_bind_steps_forbidden_for_non_creator(self):
        from apps.projects.models import ProjectMember
        ProjectMember.objects.create(project=self.project, user=self.other)
        flow = self._mk_flow_with_binding()
        step = self._need_step(flow)
        self.client.force_authenticate(user=self.other)
        resp = self.client.post(
            f'/api/automation-flow/flows/{flow.id}/bind_steps/',
            {'bindings': [{'step_id': step.id, 'element_id': self.el_ok.id}]},
            format='json')
        self.assertEqual(resp.status_code, 403)

    def test_bind_steps_rejects_foreign_project_element(self):
        other_project = _mk_project(self.owner, name='别的项目')
        foreign_el = _mk_element(other_project, '外来元素')
        flow = self._mk_flow_with_binding()
        step = self._need_step(flow)
        resp = self.client.post(
            f'/api/automation-flow/flows/{flow.id}/bind_steps/',
            {'bindings': [{'step_id': step.id, 'element_id': foreign_el.id}]},
            format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['bound'], 0)
        self.assertEqual(len(resp.json()['errors']), 1)
        step.refresh_from_db()
        self.assertIsNone(step.element)

    def test_bind_steps_requires_bindings(self):
        flow = self._mk_flow_with_binding()
        resp = self.client.post(
            f'/api/automation-flow/flows/{flow.id}/bind_steps/', {}, format='json')
        self.assertEqual(resp.status_code, 400)


# ---------------------------------------------------------------------------
# 自动绑定增强（2026-12-10）：地址栏直操作 / 跨页复用 / 自愈兜底与回填
# ---------------------------------------------------------------------------

class DirectNavStepTests(TestCase):
    """地址栏导航类步骤：判定函数 + 生成侧 openUrl 特判（不进绑定清单）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='nav-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        _mk_element(self.project, '登录按钮@/login')
        self.case = _mk_core_case(self.project)

    def test_address_bar_with_absolute_url(self):
        ok, url = is_direct_nav_step('在地址栏输入并访问 https://192.168.2.68:6088/index')
        self.assertTrue(ok)
        self.assertEqual(url, 'https://192.168.2.68:6088/index')

    def test_address_bar_with_relative_path(self):
        ok, url = is_direct_nav_step('直接在地址栏输入 /finance/dashboard')
        self.assertTrue(ok)
        self.assertEqual(url, '/finance/dashboard')

    def test_visit_verb_with_url_without_address_bar_word(self):
        ok, url = is_direct_nav_step('访问 https://example.com/home')
        self.assertTrue(ok)
        self.assertEqual(url, 'https://example.com/home')

    def test_normal_steps_not_nav(self):
        ok, _ = is_direct_nav_step('点击登录按钮')
        self.assertFalse(ok)
        ok, _ = is_direct_nav_step('输入用户名 admin')
        self.assertFalse(ok)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_generation_marks_open_url_and_excludes_binding(self, MockRunner):
        """地址栏步骤 → openUrl + 带 URL；其余仍走 [需人工绑定]；计数只算后者。"""
        runner = MockRunner.return_value
        runner.status = 'success'
        runner.error = None
        self.case.steps = ('1. 在地址栏输入并访问 https://192.168.2.68:6088/index\n'
                           '2. 点击一个非常独特的不存在按钮xyzq')
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        run_flow(str(flow.id))
        flow.refresh_from_db()
        from apps.ui_automation.models import TestCaseStep
        steps = TestCaseStep.objects.filter(
            test_case__in=flow.artifacts['ui_case_ids']).order_by('step_number')
        self.assertEqual(steps.count(), 2)
        nav = steps.first()
        self.assertEqual(nav.action_type, 'openUrl')
        self.assertEqual(nav.input_value, 'https://192.168.2.68:6088/index')
        self.assertFalse(nav.description.startswith('[需人工绑定]'))
        self.assertTrue(steps.last().description.startswith('[需人工绑定]'))
        self.assertEqual(flow.artifacts.get('needs_manual_binding'), 1)


class EnterSubmitStepTests(TestCase):
    """回车提交类步骤：「点击前往或按回车」在上一生成步骤为 fill 时，
    转成对该输入框的 keyPress Enter（复用元素），不再进人工绑定清单。"""

    def setUp(self):
        self.user = User.objects.create_user(username='enter-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        _mk_element(self.project, '分页跳转输入框@/finance/contract',
                    locator_value='.el-pagination__jump .el-input__inner',
                    page='/finance/contract', element_type='INPUT')
        self.case = _mk_core_case(self.project)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_enter_after_fill_becomes_keypress(self, MockRunner):
        runner = MockRunner.return_value
        runner.status = 'success'
        runner.error = None
        self.case.steps = ('1. 在分页跳转输入框输入 2\n'
                           '2. 点击前往或按回车确认')
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        run_flow(str(flow.id))
        flow.refresh_from_db()
        from apps.ui_automation.models import TestCaseStep
        steps = TestCaseStep.objects.filter(
            test_case__in=flow.artifacts['ui_case_ids']).order_by('step_number')
        # 元素页 /finance/contract ≠ 起始页 → 先插一条 [自动导航]
        self.assertEqual(steps.count(), 3)
        self.assertEqual(steps.first().action_type, 'openUrl')
        press = steps.last()
        self.assertEqual(press.action_type, 'keyPress')
        self.assertEqual(press.key_value, 'Enter')
        self.assertIsNotNone(press.element)
        self.assertEqual(press.element.name, '分页跳转输入框@/finance/contract')
        self.assertFalse(press.description.startswith('[需人工绑定]'))
        self.assertEqual(flow.artifacts.get('needs_manual_binding'), 0)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_goto_without_enter_word_becomes_keypress(self, MockRunner):
        """「点击“前往”」（不含「按回车」措辞）同样转成对上一步输入框的 keyPress。"""
        runner = MockRunner.return_value
        runner.status = 'success'
        runner.error = None
        self.case.steps = ('1. 在分页跳转输入框输入 0\n'
                           '2. 点击“前往”')
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        run_flow(str(flow.id))
        flow.refresh_from_db()
        from apps.ui_automation.models import TestCaseStep
        steps = TestCaseStep.objects.filter(
            test_case__in=flow.artifacts['ui_case_ids']).order_by('step_number')
        self.assertEqual(steps.count(), 3)
        press = steps.last()
        self.assertEqual(press.action_type, 'keyPress')
        self.assertEqual(press.key_value, 'Enter')
        self.assertEqual(press.element.name, '分页跳转输入框@/finance/contract')
        self.assertEqual(flow.artifacts.get('needs_manual_binding'), 0)


class AssertStepClassificationTests(TestCase):
    """断言步骤细分：「验证/校验」类描述按语义分派 assert_type，
    页面级断言（urlContains/pageContains）不进人工绑定清单。"""

    def setUp(self):
        self.user = User.objects.create_user(username='assert-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        _mk_element(self.project, '登录按钮@/login')
        self.case = _mk_core_case(self.project)

    def _generate(self, steps_text):
        from apps.ui_automation.models import TestCaseStep
        runner = mock.Mock()
        runner.status = 'success'
        runner.error = None
        self.case.steps = steps_text
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        with mock.patch('apps.automation_flow.services.LongRunningTaskRunner',
                        return_value=runner):
            run_flow(str(flow.id))
        flow.refresh_from_db()
        return TestCaseStep.objects.filter(
            test_case__in=flow.artifacts['ui_case_ids']).order_by('step_number')

    def test_jump_verify_becomes_url_contains(self):
        """「验证跳转至 XX」→ urlContains（页面级，不进绑定清单）。"""
        steps = self._generate('1. 点击资金驾驶舱入口\n2. 验证跳转至合同中心')
        assert_step = steps.last()
        self.assertEqual(assert_step.action_type, 'assert')
        self.assertEqual(assert_step.assert_type, 'urlContains')
        self.assertFalse(assert_step.description.startswith('[需人工绑定]'))

    def test_page_content_verify_becomes_page_contains(self):
        """「验证页面显示 XX」→ pageContains（页面级）。"""
        steps = self._generate('1. 点击资金驾驶舱入口\n2. 验证页面显示资金驾驶舱标题')
        assert_step = steps.last()
        self.assertEqual(assert_step.action_type, 'assert')
        self.assertEqual(assert_step.assert_type, 'pageContains')
        self.assertFalse(assert_step.description.startswith('[需人工绑定]'))

    def test_plain_verify_keeps_text_contains(self):
        """普通「验证 XX 文本」保持元素级 textContains（由用户绑元素）。"""
        steps = self._generate('1. 点击一个独特的不存在按钮abcxyz\n2. 验证按钮文本包含提交')
        assert_step = steps.last()
        self.assertEqual(assert_step.action_type, 'assert')
        self.assertEqual(assert_step.assert_type, 'textContains')

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_enter_word_without_prev_fill_stays_manual(self, MockRunner):
        """没有前置 fill 时（如「按回车刷新页面」）不转换，保持原判定。"""
        runner = MockRunner.return_value
        runner.status = 'success'
        runner.error = None
        self.case.steps = '1. 点击一个非常独特的不存在按钮xyzq后按回车'
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        run_flow(str(flow.id))
        flow.refresh_from_db()
        from apps.ui_automation.models import TestCaseStep
        steps = TestCaseStep.objects.filter(
            test_case__in=flow.artifacts['ui_case_ids']).order_by('step_number')
        self.assertEqual(steps.count(), 1)
        self.assertTrue(steps.first().description.startswith('[需人工绑定]'))


class CrossPageReuseTests(TestCase):
    """通用组件跨页复用：页面内零命中时放开页面限制（0.6 折仍须过阈值）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='cross-user', password='x')
        self.project = _mk_project(self.user)
        self.jump_input = _mk_element(
            self.project, '分页跳转输入框@/finance/ledger',
            description='分页跳转输入框', page='/finance/ledger')

    def test_reuse_from_other_page_when_hint_page_empty(self):
        el, conf = match_element_by_description(
            self.project, '在分页跳转输入框输入 3', page_hint='/finance/other')
        self.assertIsNotNone(el)
        self.assertEqual(el.id, self.jump_input.id)
        self.assertGreaterEqual(conf, 0.34)
        self.assertLess(conf, 1.0)  # 跨页打折不给满分

    def test_unrelated_semantics_still_none(self):
        el, _ = match_element_by_description(
            self.project, '点击一个非常独特的不存在按钮xyzq', page_hint='/finance/other')
        self.assertIsNone(el)


class FirstStepNavPreflightTests(TestCase):
    """页面状态机导航前置：任一步骤操作非当前页元素 → 该步前自动插 openUrl。"""

    def setUp(self):
        self.user = User.objects.create_user(username='navpre-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        # 项目须有 Element 资产，否则分配阶段会把 UI 用例整体跳过
        _mk_element(self.project, '首页横幅@/', description='首页横幅', page='/')
        self.case = _mk_core_case(self.project)

    def _run(self, steps_text):
        self.case.steps = steps_text
        self.case.save()
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        with mock.patch('apps.automation_flow.services.LongRunningTaskRunner') as mr:
            mr.return_value.status = 'success'
            run_flow(str(flow.id))
        flow.refresh_from_db()
        from apps.ui_automation.models import TestCaseStep
        return list(TestCaseStep.objects.filter(
            test_case__in=flow.artifacts['ui_case_ids']).order_by('step_number'))

    def test_first_step_on_other_page_gets_nav(self):
        _mk_element(self.project, '合同详情入口@/finance/contract',
                    description='合同详情入口', page='/finance/contract')
        steps = self._run('1. 点击合同详情入口\n2. 点击一个非常独特的不存在按钮xyzq')
        self.assertEqual(len(steps), 3)
        nav = steps[0]
        self.assertEqual(nav.step_number, 1)
        self.assertEqual(nav.action_type, 'openUrl')
        self.assertEqual(nav.input_value, '/finance/contract')
        self.assertTrue(nav.description.startswith('[自动导航]'))
        # 原首步顺延为第 2 步且仍带元素绑定
        self.assertEqual(steps[1].step_number, 2)
        self.assertEqual(steps[1].element.name, '合同详情入口@/finance/contract')
        # 第 2 条描述（未命中）仍是 [需人工绑定]，绑定计数不因导航步骤膨胀
        self.assertTrue(steps[2].description.startswith('[需人工绑定]'))

    def test_first_step_on_home_page_no_nav(self):
        _mk_element(self.project, '首页登录按钮@/', page='/')
        steps = self._run('1. 点击首页登录按钮')
        self.assertEqual(len(steps), 1)
        self.assertNotEqual(steps[0].action_type, 'openUrl')

    def test_first_step_blank_page_no_nav(self):
        _mk_element(self.project, '首页登录按钮2@/x', page='')
        steps = self._run('1. 点击首页登录按钮2')
        self.assertEqual(len(steps), 1)
        self.assertNotEqual(steps[0].action_type, 'openUrl')

    def test_first_step_nav_step_no_double_nav(self):
        # 首步本身是地址栏步骤 → 已有导航，不再叠加
        steps = self._run('1. 在地址栏输入并访问 https://example.com/x\n'
                          '2. 点击一个非常独特的不存在按钮xyzq')
        self.assertEqual(steps[0].action_type, 'openUrl')
        self.assertEqual(steps[0].input_value, 'https://example.com/x')
        self.assertFalse(steps[0].description.startswith('[自动导航]'))

    def test_first_step_unmatched_no_nav(self):
        # 首步未命中元素（需人工绑定）→ 无法推断页面，不插导航
        steps = self._run('1. 点击一个非常独特的不存在按钮xyzq')
        self.assertEqual(len(steps), 1)
        self.assertNotEqual(steps[0].action_type, 'openUrl')

    def test_first_step_full_url_page_gets_nav(self):
        # page 存的是完整 URL（元素库实测形态之一）→ 提取 path 判定并完整 goto
        _mk_element(self.project, '驾驶舱入口@http://127.0.0.1:8000/finance/dashboard',
                    description='驾驶舱入口',
                    page='http://127.0.0.1:8000/finance/dashboard')
        steps = self._run('1. 点击驾驶舱入口')
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0].action_type, 'openUrl')
        self.assertEqual(steps[0].input_value, 'http://127.0.0.1:8000/finance/dashboard')
        self.assertEqual(steps[1].step_number, 2)

    def test_first_step_non_path_page_no_nav(self):
        # page 是中文名等非路径形态（无法构造 URL）→ 忽略不触发
        _mk_element(self.project, '登录页元素@x', description='登录页元素', page='登录页')
        steps = self._run('1. 点击登录页元素')
        self.assertEqual(len(steps), 1)
        self.assertNotEqual(steps[0].action_type, 'openUrl')

    def test_deep_page_step_after_login_gets_nav(self):
        # R17 最大失败来源：登录步骤（元素 page 为中文名）之后的第 N 步
        # 直接操作深层页元素 → 导航应插在该步之前而非用例最前
        _mk_element(self.project, '登录用户名框@x', description='登录用户名框', page='登录页')
        _mk_element(self.project, '合同详情入口@/finance/contract',
                    description='合同详情入口', page='/finance/contract')
        steps = self._run('1. 在登录用户名框输入 admin\n'
                          '2. 点击登录用户名框\n'
                          '3. 点击合同详情入口')
        self.assertEqual(len(steps), 4)
        self.assertEqual([s.step_number for s in steps], [1, 2, 3, 4])
        # 第 1、2 步是登录步骤（无导航），导航插在第 3 位
        self.assertNotEqual(steps[0].action_type, 'openUrl')
        self.assertNotEqual(steps[1].action_type, 'openUrl')
        self.assertEqual(steps[2].action_type, 'openUrl')
        self.assertEqual(steps[2].input_value, '/finance/contract')
        self.assertTrue(steps[2].description.startswith('[自动导航]'))
        self.assertEqual(steps[3].element.name, '合同详情入口@/finance/contract')

    def test_step_after_address_bar_nav_no_extra_nav(self):
        # 地址栏步骤已把页面切到目标页 → 后续同页元素不再叠加导航
        _mk_element(self.project, '关键字输入框@/finance/contract',
                    description='关键字输入框', page='/finance/contract')
        steps = self._run('1. 在地址栏输入并访问 https://example.com/finance/contract\n'
                          '2. 在关键字输入框输入 合同')
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0].action_type, 'openUrl')
        self.assertFalse(steps[0].description.startswith('[自动导航]'))
        self.assertNotEqual(steps[1].action_type, 'openUrl')
        self.assertEqual(steps[1].element.name, '关键字输入框@/finance/contract')

    def test_menu_element_never_triggers_nav(self):
        # R20 实测：菜单/链接元素（el-menu-item、link_text、a 选择器）存在于多个
        # 页面，page 记录的是点击去向——不能作为导航依据，否则破坏
        # "从起点页点击菜单"的用例语义
        _mk_element(self.project, '财务工作台@/index',
                    description='财务工作台菜单',
                    locator_value='.el-menu-item:has-text("财务工作台")',
                    page='/index')
        _mk_element(self.project, '首页链接@/index',
                    description='首页链接',
                    locator_value='a:has-text("首页")',
                    page='/index')
        steps = self._run('1. 点击财务工作台菜单\n2. 点击首页链接')
        self.assertEqual(len(steps), 2)
        self.assertNotEqual(steps[0].action_type, 'openUrl')
        self.assertNotEqual(steps[1].action_type, 'openUrl')


class HealedBackfillTests(TestCase):
    """ui_runner 自愈回填：healed 执行日志 → 登记 Element + 绑回步骤 + 刷计数。"""

    def setUp(self):
        self.user = User.objects.create_user(username='heal-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        _mk_element(self.project, '登录按钮@/login')
        self.case = _mk_core_case(self.project)
        self.case.steps = '1. 点击一个非常独特的不存在按钮xyzq'
        self.case.save()

    def _mk_flow_with_need_step(self):
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        with mock.patch('apps.automation_flow.services.LongRunningTaskRunner') as mr:
            mr.return_value.status = 'success'
            run_flow(str(flow.id))
        flow.refresh_from_db()
        return flow

    def _heal_logs(self, step):
        return json.dumps([{
            'step_number': 1, 'action_type': 'click', 'description': step.description,
            'success': True, 'healed': True,
            'healed_locator': {'strategy': 'css', 'value': '.pagination__jump'},
            'step_id': step.id, 'page_url': 'http://127.0.0.1:8000/finance/ledger?page=2',
        }], ensure_ascii=False)

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_backfill_registers_element_and_binds(self, MockRunner):
        runner = MockRunner.return_value
        runner.status = 'success'
        flow = self._mk_flow_with_need_step()
        from apps.ui_automation.models import (
            TestCaseExecution, TestCaseStep, TestCase as UiTestCase)
        ui_case = UiTestCase.objects.get(id=flow.artifacts['ui_case_ids'][0])
        step = TestCaseStep.objects.filter(
            test_case=ui_case, description__startswith='[需人工绑定] ').first()
        suite = TestSuite.objects.create(project=self.project, name='自愈回填套件')
        TestCaseExecution.objects.create(
            test_case=ui_case, project=self.project, test_suite=suite,
            execution_source='suite', status='passed', created_by=self.user,
            execution_logs=self._heal_logs(step),
        )
        from ..executors.ui_runner import _backfill_healed_steps

        class _W:
            @staticmethod
            def log(msg, level='info'):
                pass

        bound = _backfill_healed_steps(suite, flow, _W())
        self.assertEqual(bound, 1)
        step.refresh_from_db()
        self.assertIsNotNone(step.element)
        self.assertEqual(step.element.locator_value, '.pagination__jump')
        self.assertEqual(step.element.page, '/finance/ledger')
        self.assertFalse(step.description.startswith('[需人工绑定]'))
        flow.refresh_from_db()
        self.assertEqual(flow.artifacts.get('needs_manual_binding'), 0)
        # 元素进了元素库，下一次匹配可直接命中（跨页兜底二重保险）
        self.assertTrue(Element.objects.filter(
            project=self.project, locator_value='.pagination__jump').exists())

    @mock.patch('apps.automation_flow.services.LongRunningTaskRunner')
    def test_backfill_is_idempotent(self, MockRunner):
        runner = MockRunner.return_value
        runner.status = 'success'
        flow = self._mk_flow_with_need_step()
        from apps.ui_automation.models import (
            TestCaseExecution, TestCaseStep, TestCase as UiTestCase)
        ui_case = UiTestCase.objects.get(id=flow.artifacts['ui_case_ids'][0])
        step = TestCaseStep.objects.filter(
            test_case=ui_case, description__startswith='[需人工绑定] ').first()
        suite = TestSuite.objects.create(project=self.project, name='自愈幂等套件')
        TestCaseExecution.objects.create(
            test_case=ui_case, project=self.project, test_suite=suite,
            execution_source='suite', status='passed', created_by=self.user,
            execution_logs=self._heal_logs(step),
        )
        from ..executors.ui_runner import _backfill_healed_steps

        class _W:
            @staticmethod
            def log(msg, level='info'):
                pass

        self.assertEqual(_backfill_healed_steps(suite, flow, _W()), 1)
        # 第二次：前缀已剥，不应重复计数或重复绑定
        self.assertEqual(_backfill_healed_steps(suite, flow, _W()), 0)
        step.refresh_from_db()
        self.assertFalse(step.description.startswith('[需人工绑定]'))


class UnboundStepSelfHealTests(TestCase):
    """executor 无元素 fill/click 兜底：LLM 定位成功执行 + 失败明确报错。"""

    def setUp(self):
        self.user = User.objects.create_user(username='sh-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://sh.example.com')

    def _executor(self):
        from apps.ui_automation.test_executor import TestExecutor
        suite = TestSuite.objects.create(project=self.project, name='自愈兜底套件')
        return TestExecutor(test_suite=suite)

    def _step(self, action):
        return {
            'step_number': 1, 'action_type': action, 'description': '[需人工绑定] 输入工时 168',
            'input_value': '168', 'element': None, 'wait_time': 1000, 'id': 42,
        }

    @mock.patch('apps.ui_automation.test_executor.TestExecutor._heal_via_llm')
    @mock.patch('apps.ui_automation.test_executor.TestExecutor._can_self_heal')
    def test_unbound_fill_executes_via_heal(self, mock_can, mock_heal):
        mock_can.return_value = True
        mock_heal.return_value = ('css', '.worktime-input')
        executor = self._executor()
        executor.current_page = mock.MagicMock()
        result = executor.execute_step_playwright(self._step('fill'))
        self.assertTrue(result['success'])
        self.assertTrue(result['healed'])
        self.assertEqual(result['healed_locator']['strategy'], 'css')
        self.assertEqual(result['step_id'], 42)
        executor.current_page.fill.assert_called_once()
        args = executor.current_page.fill.call_args
        self.assertEqual(args[0][0], '.worktime-input')
        self.assertEqual(args[0][1], '168')

    @mock.patch('apps.ui_automation.test_executor.TestExecutor._heal_via_llm')
    @mock.patch('apps.ui_automation.test_executor.TestExecutor._can_self_heal')
    def test_unbound_click_executes_via_heal(self, mock_can, mock_heal):
        mock_can.return_value = True
        mock_heal.return_value = ('text', '前往')
        executor = self._executor()
        executor.current_page = mock.MagicMock()
        result = executor.execute_step_playwright(self._step('click'))
        self.assertTrue(result['success'])
        executor.current_page.click.assert_called_once()

    @mock.patch('apps.ui_automation.test_executor.TestExecutor._can_self_heal')
    def test_unbound_step_without_heal_fails_with_clear_error(self, mock_can):
        mock_can.return_value = False
        executor = self._executor()
        executor.current_page = mock.MagicMock()
        result = executor.execute_step_playwright(self._step('fill'))
        self.assertFalse(result['success'])
        self.assertIn('人工绑定', result['error'] or '')

    @mock.patch('apps.ui_automation.test_executor.TestExecutor._can_self_heal')
    def test_open_url_navigates_with_base(self, mock_can):
        executor = self._executor()
        executor.current_page = mock.MagicMock()
        step = {
            'step_number': 1, 'action_type': 'openUrl',
            'description': '直接在地址栏输入 /finance/dashboard',
            'input_value': '/finance/dashboard', 'element': None, 'wait_time': 1000,
        }
        result = executor.execute_step_playwright(step)
        self.assertTrue(result['success'])
        executor.current_page.goto.assert_called_once()
        self.assertEqual(
            executor.current_page.goto.call_args[0][0], 'http://sh.example.com/finance/dashboard')


class SelfHealAuditTests(TestCase):
    """WP4 自愈审计：回填写审计 + 回滚（create 删元素 / reuse 保留元素）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='audit-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://127.0.0.1:8000')
        _mk_element(self.project, '登录按钮@/login')
        self.case = _mk_core_case(self.project)
        self.case.steps = '1. 点击一个非常独特的不存在按钮xyzq'
        self.case.save()

    def _mk_flow_and_heal(self):
        """跑一次编排 + 伪造 healed 日志 + 执行回填，返回 (flow, step)。"""
        flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id], allocation={str(self.case.id): 'ui'},
            ui_base_url='http://127.0.0.1:8000',
        )
        with mock.patch('apps.automation_flow.services.LongRunningTaskRunner') as mr:
            mr.return_value.status = 'success'
            run_flow(str(flow.id))
        flow.refresh_from_db()
        from apps.ui_automation.models import (
            TestCaseExecution, TestCaseStep, TestCase as UiTestCase, TestSuite)
        ui_case = UiTestCase.objects.get(id=flow.artifacts['ui_case_ids'][0])
        step = TestCaseStep.objects.filter(
            test_case=ui_case, description__startswith='[需人工绑定] ').first()
        suite = TestSuite.objects.create(project=self.project, name='审计套件')
        TestCaseExecution.objects.create(
            test_case=ui_case, project=self.project, test_suite=suite,
            execution_source='suite', status='passed', created_by=self.user,
            execution_logs=json.dumps([{
                'step_number': 1, 'action_type': 'click', 'description': step.description,
                'success': True, 'healed': True,
                'healed_locator': {'strategy': 'css', 'value': '.audit-heal-btn'},
                'step_id': step.id, 'page_url': 'http://127.0.0.1:8000/finance/ledger',
            }], ensure_ascii=False),
        )
        from ..executors.ui_runner import _backfill_healed_steps

        class _W:
            @staticmethod
            def log(msg, level='info'):
                pass

        _backfill_healed_steps(suite, flow, _W())
        flow.refresh_from_db()
        return flow, step

    def test_backfill_writes_audit(self):
        flow, step = self._mk_flow_and_heal()
        from ..models import SelfHealAudit
        audit = SelfHealAudit.objects.filter(flow=flow).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.action, 'create')
        self.assertEqual(audit.step_id, step.id)
        self.assertEqual(audit.locator_value, '.audit-heal-btn')
        self.assertFalse(audit.reverted)

    def test_revert_create_deletes_element_and_restores_step(self):
        flow, step = self._mk_flow_and_heal()
        from ..models import SelfHealAudit
        from apps.ui_automation.models import Element
        audit = SelfHealAudit.objects.filter(flow=flow).first()
        element_id = audit.element_id

        result = services.revert_self_heal_audit(flow, audit.id)
        self.assertEqual(result['detail'], '已回滚')
        # 元素被删除
        self.assertFalse(Element.objects.filter(id=element_id).exists())
        # 步骤还原为待绑定
        step.refresh_from_db()
        self.assertIsNone(step.element)
        self.assertTrue(step.description.startswith('[需人工绑定] '))
        # 计数回弹
        flow.refresh_from_db()
        self.assertEqual(flow.artifacts.get('needs_manual_binding'), 1)
        # 审计标记已回滚
        audit.refresh_from_db()
        self.assertTrue(audit.reverted)

    def test_revert_reuse_keeps_element_when_referenced(self):
        flow, step = self._mk_flow_and_heal()
        from ..models import SelfHealAudit
        from apps.ui_automation.models import (
            Element, TestCaseStep, TestCase as UiTestCase)
        audit = SelfHealAudit.objects.filter(flow=flow).first()
        element_id = audit.element_id
        # 另一个步骤也引用同一元素（模拟元素被复用）
        ui_case = UiTestCase.objects.get(id=flow.artifacts['ui_case_ids'][0])
        other = TestCaseStep.objects.create(
            test_case=ui_case, step_number=2,
            action_type='click', description='点击另一个按钮', element_id=element_id)

        services.revert_self_heal_audit(flow, audit.id)
        # 元素仍存在（被 other 引用）
        self.assertTrue(Element.objects.filter(id=element_id).exists())
        step.refresh_from_db()
        self.assertTrue(step.description.startswith('[需人工绑定] '))

    def test_double_revert_rejected(self):
        flow, _step = self._mk_flow_and_heal()
        from ..models import SelfHealAudit
        audit = SelfHealAudit.objects.filter(flow=flow).first()
        services.revert_self_heal_audit(flow, audit.id)
        with self.assertRaises(ValueError):
            services.revert_self_heal_audit(flow, audit.id)


class FailureClassificationTests(TestCase):
    """WP3：报告失败自动分类（_classify_failure_message / _ui_failure_breakdown）。"""

    def test_classify_message_buckets(self):
        cases = [
            ('候选定位诊断：0 个匹配「保存」', 'element_missing'),
            ('元素未找到: 登录按钮', 'element_missing'),
            ('断言失败：URL 未包含 finance/detail', 'assertion'),
            ('期望文本「保存成功」未出现', 'assertion'),
            ('LLM 自愈失败: 429 rate limit exceeded', 'llm'),
            ('TimeoutError: Timeout 30000ms exceeded', 'timeout'),
            ('等待页面加载超时', 'timeout'),
            ('页面被目标系统强制登出', 'other'),
            (None, 'other'),
            ('', 'other'),
        ]
        for msg, expected in cases:
            with self.subTest(msg=msg):
                self.assertEqual(services._classify_failure_message(msg), expected)

    def test_breakdown_in_report_summary(self):
        """失败分类随 v1 报告落 summary，且按 error_message 分桶计数。"""
        from apps.ui_automation.models import TestCaseExecution
        user = User.objects.create_user(username='cls-user', password='x')
        project = _mk_project(user, ui_base_url='http://u')
        case = _mk_core_case(project)
        ui_case = UiTestCase.objects.create(
            name='分类用例', project=project, status='draft', created_by=user)
        suite = TestSuite.objects.create(project=project, name='编排-cls-ui')
        messages = [
            ('候选定位诊断：0 个匹配「保存」', 'element_missing'),
            ('TimeoutError: Timeout 30000ms exceeded', 'timeout'),
            ('断言失败：URL 未包含 finance/detail', 'assertion'),
            ('页面被目标系统强制登出', 'other'),
        ]
        for msg, _bucket in messages:
            TestCaseExecution.objects.create(
                test_case=ui_case, project=project, test_suite=suite,
                execution_source='suite', status='failed',
                error_message=msg, created_by=user)
        TestCaseExecution.objects.create(
            test_case=ui_case, project=project, test_suite=suite,
            execution_source='suite', status='passed',
            error_message='', created_by=user)
        flow = AutomationFlowRun.objects.create(
            project=project, creator=user,
            source_case_ids=[case.id], allocation={str(case.id): 'ui'},
            artifacts={
                'ui_suite_id': suite.id,
                'ui_case_ids': [ui_case.id],
                'ui_execution_id': 1,  # 仅触发 UI executions 分支读取
                'case_map': {str(case.id): {
                    'status': 'generated', 'ui_case_id': ui_case.id,
                    'steps': 1, 'needs_binding': 0}},
            })
        # 关联真实执行记录：_ui_failure_breakdown 按 ui_execution_id 找执行
        from apps.ui_automation.models import TestExecution as UiExecution
        ui_exec = UiExecution.objects.create(
            test_suite=suite, project=project, status='FAILED',
            passed_cases=1, failed_cases=4, total_cases=5)
        flow.artifacts['ui_execution_id'] = ui_exec.id
        flow.save(update_fields=['artifacts'])

        services._stage_reporting_initial(flow)
        report = AutomationReport.objects.get(flow=flow, version=1)
        breakdown = report.summary['failure_breakdown']
        self.assertEqual(breakdown['element_missing'], 1)
        self.assertEqual(breakdown['timeout'], 1)
        self.assertEqual(breakdown['assertion'], 1)
        self.assertEqual(breakdown['other'], 1)
        self.assertEqual(breakdown['llm'], 0)
        # executions[0] 里同样带分类
        ui_entry = next(e for e in report.summary['executions'] if e['source'] == 'ui')
        self.assertEqual(ui_entry['failure_breakdown'], breakdown)


class AutomationFlowScheduleTests(TestCase):
    """WP7：编排定时调度——next_run_time 计算、到点触发建编排、统计推进、API 动作。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp7-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://x')
        self.case = _mk_core_case(self.project)
        # create_flow 对 target='ui' 要求项目已有 UI 元素资产（否则要求流水线来源）
        from apps.ui_automation.models import Element, LocatorStrategy
        strategy, _ = LocatorStrategy.objects.get_or_create(name='CSS选择器')
        Element.objects.create(
            project=self.project, name='登录按钮',
            locator_strategy=strategy, locator_value='#login-btn')

    def _mk_schedule(self, **kw):
        from ..models import AutomationFlowSchedule
        defaults = dict(
            project=self.project, name='每日回归', created_by=self.user,
            trigger_type=AutomationFlowSchedule.TRIGGER_DAILY,
            trigger_config={'time': '09:00'},
            allocation={str(self.case.id): 'ui'},
        )
        defaults.update(kw)
        return AutomationFlowSchedule.objects.create(**defaults)

    # ---- next_run_time 计算 ----

    def test_calculate_next_run_daily(self):
        import datetime as dt
        from django.utils import timezone as dj_tz
        from ..models import AutomationFlowSchedule  # noqa: F401 确保模型已加载
        s = self._mk_schedule()
        base = dj_tz.make_aware(dt.datetime(2026, 12, 15, 8, 0))
        self.assertEqual(
            dj_tz.localtime(s.calculate_next_run(base)).strftime('%Y-%m-%d %H:%M'),
            '2026-12-15 09:00')
        base2 = dj_tz.make_aware(dt.datetime(2026, 12, 15, 10, 0))
        self.assertEqual(
            dj_tz.localtime(s.calculate_next_run(base2)).strftime('%Y-%m-%d %H:%M'),
            '2026-12-16 09:00')

    def test_calculate_next_run_weekly(self):
        import datetime as dt
        from django.utils import timezone as dj_tz
        from ..models import AutomationFlowSchedule
        s = self._mk_schedule(
            trigger_type=AutomationFlowSchedule.TRIGGER_WEEKLY,
            trigger_config={'weekday': 4, 'time': '20:00'})  # 周五
        base = dj_tz.make_aware(dt.datetime(2026, 12, 14, 8, 0))  # 周一
        nxt = dj_tz.localtime(s.calculate_next_run(base))
        self.assertEqual((nxt.weekday(), nxt.hour, nxt.day), (4, 20, 18))  # 12-18 周五
        base2 = dj_tz.make_aware(dt.datetime(2026, 12, 18, 21, 0))  # 周五已过点
        nxt2 = dj_tz.localtime(s.calculate_next_run(base2))
        self.assertEqual((nxt2.weekday(), nxt2.day), (4, 25))  # 下周五

    def test_calculate_next_run_interval(self):
        import datetime as dt
        from django.utils import timezone as dj_tz
        from ..models import AutomationFlowSchedule
        s = self._mk_schedule(
            trigger_type=AutomationFlowSchedule.TRIGGER_INTERVAL,
            trigger_config={'hours': 2})
        base = dj_tz.make_aware(dt.datetime(2026, 12, 15, 8, 0))
        self.assertEqual(
            dj_tz.localtime(s.calculate_next_run(base)).strftime('%Y-%m-%d %H:%M'),
            '2026-12-15 10:00')

    def test_parse_hhmm(self):
        from ..models import AutomationFlowSchedule
        self.assertEqual(AutomationFlowSchedule._parse_hhmm('9:5'), (9, 5))
        self.assertEqual(AutomationFlowSchedule._parse_hhmm('bad'), (9, 0))
        self.assertEqual(AutomationFlowSchedule._parse_hhmm('25:70'), (23, 59))

    # ---- 到点触发 ----

    def test_run_due_schedules_creates_flow_and_marks(self):
        import datetime as dt
        from django.utils import timezone
        from ..models import AutomationFlowSchedule  # noqa: F401
        from ..services import run_due_schedules
        s = self._mk_schedule(
            next_run_time=timezone.now() - dt.timedelta(minutes=5))
        with mock.patch('apps.automation_flow.tasks.run_automation_flow.delay') as mock_delay:
            n = run_due_schedules()
        self.assertEqual(n, 1)
        mock_delay.assert_called()
        s.refresh_from_db()
        self.assertEqual(s.total_runs, 1)
        self.assertEqual(s.successful_runs, 1)
        self.assertIsNotNone(s.last_flow)
        self.assertEqual(s.last_flow.status, 'queued')
        self.assertEqual(s.last_flow.allocation, {str(self.case.id): 'ui'})
        self.assertGreater(s.next_run_time, timezone.now())

    def test_run_due_schedules_skips_future(self):
        import datetime as dt
        from django.utils import timezone
        from ..services import run_due_schedules
        s = self._mk_schedule(next_run_time=timezone.now() + dt.timedelta(hours=1))
        self.assertEqual(run_due_schedules(), 0)
        s.refresh_from_db()
        self.assertEqual(s.total_runs, 0)

    def test_trigger_schedule_failure_recorded(self):
        """create_flow 抛错（如 allocation 指向不存在的用例）→ 计入 failed_runs。"""
        import datetime as dt
        from django.utils import timezone
        from ..models import AutomationFlowSchedule
        from ..services import run_due_schedules
        sched = self._mk_schedule(
            allocation={'999999999': 'ui'},
            next_run_time=timezone.now() - dt.timedelta(minutes=1))
        run_due_schedules()
        sched.refresh_from_db()
        self.assertEqual(sched.total_runs, 1)
        self.assertEqual(sched.failed_runs, 1)
        self.assertIn('error', sched.last_result)

    # ---- API ----

    def _api(self):
        api = APIClient()
        api.force_authenticate(self.user)
        return api

    def test_schedule_api_create_and_actions(self):
        api = self._api()
        payload = {
            'project': self.project.id, 'name': '每日回归',
            'trigger_type': 'DAILY', 'trigger_config': {'time': '09:00'},
            'allocation': {str(self.case.id): 'ui'},
        }
        resp = api.post('/api/automation-flow/schedules/', payload, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertIn('next_run_time', resp.data)
        sid = resp.data['id']

        resp = api.post(f'/api/automation-flow/schedules/{sid}/pause/')
        self.assertEqual(resp.data['status'], 'PAUSED')
        resp = api.post(f'/api/automation-flow/schedules/{sid}/resume/')
        self.assertEqual(resp.data['status'], 'ACTIVE')
        self.assertIn('next_run_time', resp.data)

        with mock.patch('apps.automation_flow.tasks.run_automation_flow.delay'):
            resp = api.post(f'/api/automation-flow/schedules/{sid}/trigger_now/')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertIn('flow_id', resp.data)

        resp = api.delete(f'/api/automation-flow/schedules/{sid}/')
        self.assertIn(resp.status_code, (200, 204))

    def test_serializer_rejects_bad_trigger_config(self):
        api = self._api()
        resp = api.post('/api/automation-flow/schedules/', {
            'project': self.project.id, 'name': 'x',
            'trigger_type': 'DAILY', 'trigger_config': {'time': '99:99'},
            'allocation': {},
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        resp = api.post('/api/automation-flow/schedules/', {
            'project': self.project.id, 'name': 'x',
            'trigger_type': 'INTERVAL', 'trigger_config': {'hours': 0},
            'allocation': {},
        }, format='json')
        self.assertEqual(resp.status_code, 400)


class FlowNotifyTests(TestCase):
    """WP7：编排终态钉钉通知（_notify_flow_finished）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp7n-user', password='x')
        self.project = _mk_project(self.user)
        self.case = _mk_core_case(self.project)
        self.flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[self.case.id],
            allocation={str(self.case.id): 'ui'},
            status='awaiting_confirmation',
            artifacts={
                'defect_ids': [11, 22],
                'executions': [{'source': 'ui', 'id': None, 'status': 'FAILED',
                                'passed': 3, 'failed': 2, 'total': 5}],
            })

    def test_awaiting_flow_notifies_with_defect_count(self):
        from ..services import _notify_flow_finished
        # services 里是函数内 import，需 patch 真实模块属性
        with mock.patch(
                'apps.core.notification_service.NotificationService') as NS:
            NS.get_active_bots.return_value = [{'name': 'test-bot'}]
            NS.send_webhook.return_value = None
            _notify_flow_finished(self.flow)
            NS.get_active_bots.assert_called()
            NS.send_webhook.assert_called()
            payload = NS.send_webhook.call_args[0][1]
            self.assertIn('2', payload)  # 待确认缺陷数

    def test_no_bots_is_silent(self):
        from ..services import _notify_flow_finished
        with mock.patch(
                'apps.core.notification_service.NotificationService') as NS:
            NS.get_active_bots.return_value = []
            _notify_flow_finished(self.flow)  # 不抛错即通过
            NS.send_webhook.assert_not_called()


class InferredManualFailureTests(TestCase):
    """提示词改造（2026-12-16）：推断规则(人工)失败不建账 + 设计方法覆盖统计。"""

    def _mk_flow_with_ui(self, core_tags, infer_tags=None):
        """核心用例(带 tags) + 对应 UiTestCase + 失败执行 + 编排 case_map。"""
        from apps.ui_automation.models import TestCase as UiTestCase
        from apps.ui_automation.models import TestCaseExecution
        from apps.ui_automation.models import TestExecution as UiExecution

        user = User.objects.create_user(username='infer-user', password='x')
        project = _mk_project(user, ui_base_url='http://u')
        core = _mk_core_case(project)
        core.tags = core_tags
        core.save(update_fields=['tags'])
        ui_case = UiTestCase.objects.create(
            name='推断用例', project=project, status='draft', created_by=user)
        suite = TestSuite.objects.create(project=project, name='编排-infer')
        TestCaseExecution.objects.create(
            test_case=ui_case, project=project, test_suite=suite,
            execution_source='suite', status='failed',
            error_message='候选定位诊断：0 个匹配「保存」', created_by=user)
        TestCaseExecution.objects.create(
            test_case=ui_case, project=project, test_suite=suite,
            execution_source='suite', status='failed',
            error_message='TimeoutError: Timeout 30000ms exceeded', created_by=user)
        ui_exec = UiExecution.objects.create(
            test_suite=suite, project=project, status='FAILED',
            passed_cases=0, failed_cases=2, total_cases=2)
        flow = AutomationFlowRun.objects.create(
            project=project, creator=user,
            source_case_ids=[core.id], allocation={str(core.id): 'ui'},
            status='awaiting_confirmation',
            artifacts={
                'ui_suite_id': suite.id,
                'ui_case_ids': [ui_case.id],
                'ui_execution_id': ui_exec.id,
                'case_map': {str(core.id): {
                    'status': 'generated', 'ui_case_id': ui_case.id,
                    'steps': 1, 'needs_binding': 0}},
            })
        return flow, ui_case

    def test_inferred_manual_failure_skipped(self):
        """rule:IN- 用例失败 → 不建账、计数 inferred_manual_skipped。"""
        flow, _ui_case = self._mk_flow_with_ui(
            ['rule:IN-001', 'rule:IN-002', 'design:边界值'])
        flow = AutomationFlowRun.objects.get(id=flow.id)
        _auto_create_defects(flow)
        flow.refresh_from_db()
        # 全部为推断规则失败：无建账（defect_ids 未写入），跳过计数为 2
        self.assertFalse(flow.artifacts.get('defect_ids'))
        self.assertEqual(flow.artifacts.get('inferred_manual_skipped'), 2)
        self.assertFalse(
            Defect.objects.filter(
                project=flow.project, is_auto_generated=True).exists())

    def test_normal_failure_still_creates_defect(self):
        """普通用例失败仍建账（回归保护）。"""
        flow, _ui_case = self._mk_flow_with_ui(['design:场景法'])
        flow = AutomationFlowRun.objects.get(id=flow.id)
        _auto_create_defects(flow)
        flow.refresh_from_db()
        self.assertEqual(len(flow.artifacts.get('defect_ids') or []), 2)

    def test_ui_failure_breakdown_inferred_bucket(self):
        """失败分布：rule:IN- 优先归 inferred_manual 桶，不按关键词细分。"""
        from ..services import _ui_failure_breakdown
        flow, _ui_case = self._mk_flow_with_ui(['rule:IN-001'])
        breakdown = _ui_failure_breakdown(flow)
        self.assertEqual(breakdown['inferred_manual'], 2)
        self.assertEqual(breakdown['element_missing'], 0)
        self.assertEqual(breakdown['timeout'], 0)

    def test_design_method_coverage(self):
        """报告覆盖统计：按 tags design: 前缀聚合 + unlabeled。"""
        flow, _ui_case = self._mk_flow_with_ui(
            ['design:等价类', 'rule:IN-009'])
        user = flow.creator
        extra = _mk_core_case(flow.project)
        extra.tags = []
        extra.save(update_fields=['tags'])
        flow.artifacts['case_map'][str(extra.id)] = {
            'status': 'generated', 'steps': 1, 'needs_binding': 0}
        flow.save(update_fields=['artifacts'])
        coverage = services._design_method_coverage(flow)
        self.assertEqual(coverage['total'], 2)
        self.assertEqual(coverage['methods'], {'等价类': 1})
        self.assertEqual(coverage['unlabeled'], 1)
