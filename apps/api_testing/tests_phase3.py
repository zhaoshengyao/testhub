"""Phase 2 闭环测试：采集集合 → 异步执行 → Allure 报告。

重点验证 ApiCollectionViewSet.execute_and_report action（已改 Celery 异步）：
- 仅取 HTTP 接口（WebSocket 被过滤）
- 复用/创建同名 TestSuite（幂等）
- 同步 TestSuiteRequest 列表
- 预创建 TestExecution(PENDING) 立即返回 execution_id
- 投递 Celery 任务异步执行（测试中以同步方式运行任务，模拟 worker）
- 轮询 TestExecution 可得最终 COMPLETED，且报告生成被触发
- 引擎异常时任务标记 FAILED + 记录 error_message（不阻断视图）
- 越权隔离（其他用户 404）
"""
import os
import re
import shutil
import tempfile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from unittest.mock import patch, MagicMock
from django.utils import timezone

from apps.api_testing.models import (
    ApiCollection, ApiRequest, TestSuite, TestExecution,
)
from apps.projects.models import Project
from apps.api_testing.tasks import run_api_collection_execution
from apps.users.models import User


class ExecuteCollectionAndReportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='apitester', password='pw123456', email='api@test.com')
        self.project = Project.objects.create(category='api', 
            name='P1', project_type='HTTP', status='active', owner=self.user)
        self.collection = ApiCollection.objects.create(name='C1', project=self.project)

        # 3 个 HTTP 接口 + 1 个 WebSocket（应被过滤）
        for i in range(3):
            ApiRequest.objects.create(
                collection=self.collection, name=f'R{i}', method='GET',
                url=f'https://api.example.com/v1/r{i}', request_type='HTTP',
                assertions=[{'type': 'status_code', 'expected': 200}],
                created_by=self.user)
        ApiRequest.objects.create(
            collection=self.collection, name='WS', method='GET',
            url='wss://api.example.com/socket', request_type='WEBSOCKET',
            created_by=self.user)

        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/api-testing/collections/{self.collection.id}/execute-and-report/'

    def _mock_exec(self, suite, executed_by, environment=None, execution=None):
        """模拟执行引擎：更新传入的 execution（与真实引擎同构），返回 dict。"""
        if execution is None:
            execution = TestExecution.objects.create(
                test_suite=suite, executed_by=executed_by)
        execution.status = 'COMPLETED'
        execution.total_requests = 3
        execution.passed_requests = 3
        execution.failed_requests = 0
        execution.results = [
            {'name': 'R0', 'method': 'GET', 'url': 'https://api.example.com/v1/r0', 'passed': True},
            {'name': 'R1', 'method': 'GET', 'url': 'https://api.example.com/v1/r1', 'passed': True},
            {'name': 'R2', 'method': 'GET', 'url': 'https://api.example.com/v1/r2', 'passed': True},
        ]
        execution.end_time = timezone.now()
        execution.save()
        return {'execution': execution}

    def _patch_task_sync(self):
        """将 Celery 任务替换为同步执行（不依赖 worker / eager 配置），模拟 worker 隔离。"""
        mock_task = MagicMock()
        # 视图现在透传第三个参数 environment_id（未激活环境时为 None）
        mock_task.delay.side_effect = lambda execution_id, user_id, environment_id=None: run_api_collection_execution(
            execution_id, user_id, environment_id)
        return patch('apps.api_testing.tasks.run_api_collection_execution', mock_task)

    def test_execute_and_report_success(self):
        with self._patch_task_sync(), \
             patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite',
                   side_effect=self._mock_exec) as mock_engine, \
             patch('apps.api_testing.allure_builder.build_allure_report',
                   return_value='/media/api-testing/allure-reports/execution_1/summary.html') as mock_allure:
            resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        # 立即返回：PENDING + execution_id，report_url 暂为空
        self.assertIn('execution_id', data)
        self.assertEqual(data['status'], 'PENDING')
        self.assertIsNone(data['report_url'])

        # 任务同步跑完后，执行记录应已推进到 COMPLETED
        execution = TestExecution.objects.get(id=data['execution_id'])
        self.assertEqual(execution.status, 'COMPLETED')
        self.assertEqual(execution.total_requests, 3)
        self.assertEqual(execution.passed_requests, 3)
        self.assertEqual(execution.failed_requests, 0)
        mock_engine.assert_called_once()
        mock_allure.assert_called_once()

        # 创建了复用 TestSuite + 3 个 TestSuiteRequest（WebSocket 被过滤）
        suite = TestSuite.objects.get(project=self.project, name=f'采集集合-{self.collection.id}')
        self.assertEqual(suite.testsuiterequest_set.count(), 3)
        self.assertEqual(
            set(suite.testsuiterequest_set.values_list('request__name', flat=True)),
            {'R0', 'R1', 'R2'})

    def test_execute_and_report_passes_active_environment(self):
        """未显式传 environment_id 时，应回退到项目已激活环境（含 verify_ssl 开关）。"""
        from apps.api_testing.models import Environment

        env = Environment.objects.create(
            name='SSL Active Env', scope='LOCAL', project=self.project,
            created_by=self.user, is_active=True, verify_ssl=False,
        )
        with patch('apps.api_testing.tasks.run_api_collection_execution') as mock_task, \
             patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite',
                   side_effect=self._mock_exec), \
             patch('apps.api_testing.allure_builder.build_allure_report', return_value='x'):
            self.client.post(self.url)

        # delay 第三个参数必须是激活环境的 id
        args = mock_task.delay.call_args[0]
        self.assertEqual(len(args), 3, f'delay 应传 3 个参数，实际 {args}')
        self.assertEqual(args[2], env.id, '应回退到项目已激活环境的 id')

    def test_execute_and_report_falls_back_to_global_environment(self):
        """没有项目级激活环境时，应回退到全局激活环境（scope=GLOBAL）。"""
        from apps.api_testing.models import Environment

        env = Environment.objects.create(
            name='Global SSL Env', scope='GLOBAL', project=None,
            created_by=self.user, is_active=True, verify_ssl=False,
        )
        with patch('apps.api_testing.tasks.run_api_collection_execution') as mock_task, \
             patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite',
                   side_effect=self._mock_exec), \
             patch('apps.api_testing.allure_builder.build_allure_report', return_value='x'):
            self.client.post(self.url)

        args = mock_task.delay.call_args[0]
        self.assertEqual(args[2], env.id, '项目无激活环境时应回退到全局激活环境')

    def test_execute_and_report_idempotent(self):
        """重复执行：仍只有 1 个 suite、3 个 request（不累积 / 与集合同步）。"""
        with self._patch_task_sync(), \
             patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite',
                   side_effect=self._mock_exec), \
             patch('apps.api_testing.allure_builder.build_allure_report', return_value='x'):
            self.client.post(self.url)
            self.client.post(self.url)

        self.assertEqual(
            TestSuite.objects.filter(name=f'采集集合-{self.collection.id}').count(), 1)
        suite = TestSuite.objects.get(name=f'采集集合-{self.collection.id}')
        self.assertEqual(suite.testsuiterequest_set.count(), 3)

    def test_execute_and_report_no_http(self):
        ApiRequest.objects.filter(request_type='HTTP').delete()
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 400)
        # 400 时不应创建执行记录
        self.assertEqual(TestExecution.objects.count(), 0)

    def test_execute_and_report_task_failure_records_error(self):
        """引擎异常：任务内捕获并标记 FAILED + error_message（不阻断视图返回 200）。"""
        def _delay_raising(execution_id, user_id, environment_id=None):
            try:
                run_api_collection_execution(execution_id, user_id, environment_id)
            except Exception:
                pass  # worker 中异常已被任务内部处理，这里模拟 worker 隔离

        with patch('apps.api_testing.tasks.run_api_collection_execution') as mock_task:
            mock_task.delay.side_effect = _delay_raising
            with patch('apps.api_testing.execution_engine.ApiExecutionEngine.execute_test_suite',
                       side_effect=RuntimeError('boom')):
                resp = self.client.post(self.url)

        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        execution = TestExecution.objects.get(id=data['execution_id'])
        self.assertEqual(execution.status, 'FAILED')
        self.assertTrue(execution.error_message)

    def test_permission_denied_for_other_user(self):
        other = User.objects.create_user(username='otherguy', password='pw123456', email='o@test.com')
        client2 = APIClient()
        client2.force_authenticate(other)
        resp = client2.post(self.url)
        self.assertEqual(resp.status_code, 404)


@override_settings(IS_TESTING=True)
class ApiTestExecutionReportAuthTests(TestCase):
    """Allure 报告访问鉴权：报告存于 REPORTS_ROOT，仅经签名端点访问。"""

    def setUp(self):
        self.user = User.objects.create_user(username='repouser', password='pw123456', email='r@test.com')
        self.other = User.objects.create_user(username='repoother', password='pw123456', email='o@test.com')
        self.project = Project.objects.create(category='api', 
            name='RP', project_type='HTTP', status='active', owner=self.user)
        self.suite = TestSuite.objects.create(name='S', project=self.project, created_by=self.user)
        self.execution = TestExecution.objects.create(
            test_suite=self.suite, executed_by=self.user, status='COMPLETED')

        self.tmp = tempfile.mkdtemp()
        self.report_dir = os.path.join(
            self.tmp, 'api-testing', 'allure-reports', f'execution_{self.execution.id}')
        os.makedirs(self.report_dir, exist_ok=True)
        with open(os.path.join(self.report_dir, 'summary.html'), 'w', encoding='utf-8') as f:
            f.write('<html><body><a href="index.html">查看完整Allure报告</a></body></html>')

        self.url = f'/api/api-testing/test-executions/{self.execution.id}/report/'
        self.client = APIClient()

        # 让视图（读取 settings.REPORTS_ROOT）指向临时目录
        self.report_settings = self.settings(REPORTS_ROOT=self.tmp)
        self.report_settings.enable()

    def tearDown(self):
        self.report_settings.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _token(self):
        from apps.core.security import sign_report_token
        return sign_report_token(self.execution.id, scope='api')

    def test_unauthenticated_without_token_forbidden(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 403)

    def test_valid_token_grants_access(self):
        token = self._token()
        resp = self.client.get(self.url, {'token': token})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'\xe6\x9f\xa5\xe7\x9c\x8b\xe5\xae\x8c\xe6\x95\xb4', resp.content)  # 「查看完整」
        # 注入的链接携带一个对该 execution 有效的签名 token（不依赖壁钟秒级对齐，避免 flaky）
        m = re.search(rb'index\.html\?token=([^"\s<]+)', resp.content)
        self.assertIsNotNone(m, '响应未注入带 token 的报告链接')
        from apps.core.security import verify_report_token
        self.assertTrue(
            verify_report_token(m.group(1).decode(), self.execution.id, scope='api'),
            '注入的 token 未通过签名校验',
        )

    def test_wrong_token_forbidden(self):
        resp = self.client.get(self.url, {'token': '12345.deadbeef'})
        self.assertEqual(resp.status_code, 403)

    def test_member_without_token_still_requires_token(self):
        """token 是唯一鉴权凭证（等价于成员级访问，且可限时分享）；成员无 token 亦拒绝。"""
        self.client.force_authenticate(self.user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 403)

    def test_other_user_forbidden(self):
        self.client.force_authenticate(self.other)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 403)

    def test_path_traversal_blocked(self):
        resp = self.client.get(self.url, {'token': self._token(), 'file': '../../../secret.txt'})
        # basename 去除路径分隔，文件不在报告目录 → 404
        self.assertEqual(resp.status_code, 404)

    def test_missing_report_404(self):
        from apps.core.security import sign_report_token
        empty = TestExecution.objects.create(
            test_suite=self.suite, executed_by=self.user, status='COMPLETED')
        resp = self.client.get(
            f'/api/api-testing/test-executions/{empty.id}/report/', {'token': sign_report_token(empty.id, scope='api')})
        self.assertEqual(resp.status_code, 404)
