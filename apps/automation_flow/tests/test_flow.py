# -*- coding: utf-8 -*-
"""自动化编排模块测试（B1+B2 范围）。

约束：不真跑 Playwright 子进程（执行阶段 mock 掉 LongRunningTaskRunner），
不依赖 Celery（enqueue 用 eager 调用或 mock delay）。
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.api_testing.models import Environment as ApiEnvironment
from apps.projects.models import Project
from apps.testcases.models import TestCase as CoreTestCase
from apps.ui_automation.models import Element, LocatorStrategy, TestCase as UiTestCase, TestSuite

from ..matcher import match_element_by_description, parse_action
from ..models import AutomationFlowRun, AutomationReport
from ..services import create_flow, generate_final_report, run_flow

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
    """终版报告骨架。"""

    def setUp(self):
        self.user = User.objects.create_user(username='final-user', password='x')
        self.project = _mk_project(self.user, ui_base_url='http://x')
        self.flow = AutomationFlowRun.objects.create(
            project=self.project, creator=self.user,
            source_case_ids=[], allocation={},
        )

    def test_generate_final_report(self):
        flow = generate_final_report(self.flow, self.user)
        self.assertEqual(flow.status, AutomationFlowRun.STATUS_COMPLETED)
        self.assertTrue(AutomationReport.objects.filter(flow=flow, version=2).exists())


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
