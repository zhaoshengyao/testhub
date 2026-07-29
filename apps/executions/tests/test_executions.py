# -*- coding: utf-8 -*-
"""
Executions 应用测试：测试计划、测试执行、执行用例状态流转
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.projects.models import Project
from apps.testcases.models import TestCase as TestCaseModel
from apps.versions.models import Version
from apps.executions.models import TestPlan, TestRun, TestRunCase

User = get_user_model()


class TestPlanCRUDTest(TestCase):
    """测试计划 CRUD 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='planuser',
            email='plan@example.com',
            password='PlanPass123!'
        )
        self.project = Project.objects.create(name='Plan Project', owner=self.user)
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_create_test_plan(self):
        """测试创建测试计划"""
        response = self.client.post('/api/executions/plans/', {
            'name': 'Release v1.0 Plan',
            'description': 'First release test plan',
            'projects': [self.project.id],
            'testcases': []
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name'], 'Release v1.0 Plan')

    def test_list_test_plans(self):
        """测试计划列表"""
        TestPlan.objects.create(name='Plan A', creator=self.user)
        TestPlan.objects.create(name='Plan B', creator=self.user)
        response = self.client.get('/api/executions/plans/')
        self.assertEqual(response.status_code, 200)

    def test_retrieve_test_plan(self):
        """测试获取计划详情"""
        plan = TestPlan.objects.create(name='Detail Plan', creator=self.user)
        response = self.client.get(f'/api/executions/plans/{plan.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['name'], 'Detail Plan')

    def test_update_test_plan(self):
        """测试更新计划"""
        plan = TestPlan.objects.create(name='Old Plan', creator=self.user)
        response = self.client.patch(f'/api/executions/plans/{plan.id}/', {
            'name': 'Updated Plan',
            'is_active': False
        }, format='json')
        self.assertEqual(response.status_code, 200)
        plan.refresh_from_db()
        self.assertEqual(plan.name, 'Updated Plan')

    def test_delete_test_plan(self):
        """测试删除计划"""
        plan = TestPlan.objects.create(name='Delete Me', creator=self.user)
        response = self.client.delete(f'/api/executions/plans/{plan.id}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(TestPlan.objects.filter(id=plan.id).exists())


class TestRunTest(TestCase):
    """测试执行测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='runuser',
            email='run@example.com',
            password='RunPass123!'
        )
        self.project = Project.objects.create(name='Run Project', owner=self.user)
        self.plan = TestPlan.objects.create(name='Run Plan', creator=self.user)
        self.run = TestRun.objects.create(
            name='Test Run 1',
            test_plan=self.plan,
            project=self.project,
            creator=self.user,
            assignee=self.user
        )
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_list_test_runs(self):
        """测试执行列表"""
        response = self.client.get('/api/executions/runs/')
        self.assertEqual(response.status_code, 200)

    def test_retrieve_test_run(self):
        """测试获取执行详情"""
        response = self.client.get(f'/api/executions/runs/{self.run.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['name'], 'Test Run 1')

    def test_update_run_status(self):
        """测试更新执行状态"""
        response = self.client.patch(f'/api/executions/runs/{self.run.id}/', {
            'status': 'in_progress'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, 'in_progress')

    def test_progress_stats_empty(self):
        """测试进度统计 - 无用例"""
        stats = self.run.progress_stats
        self.assertEqual(stats['total'], 0)
        self.assertEqual(stats['progress'], 0)


class TestRunCaseStatusTest(TestCase):
    """执行用例状态流转测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='caseuser',
            email='case@example.com',
            password='CasePass123!'
        )
        self.project = Project.objects.create(name='Case Project', owner=self.user)
        self.version = Version.objects.create(name='v1.0', created_by=self.user)
        self.plan = TestPlan.objects.create(name='Case Plan', creator=self.user)
        self.run = TestRun.objects.create(
            name='Case Run',
            test_plan=self.plan,
            project=self.project,
            creator=self.user,
            assignee=self.user
        )
        self.testcase = TestCaseModel.objects.create(
            title='Login Test',
            project=self.project,
            expected_result='User can login',
            author=self.user
        )
        self.run_case = TestRunCase.objects.create(
            test_run=self.run,
            testcase=self.testcase
        )

    def test_default_status_untested(self):
        """测试默认状态为 untested"""
        self.assertEqual(self.run_case.status, 'untested')

    def test_progress_stats_with_cases(self):
        """测试进度统计 - 有用例"""
        stats = self.run.progress_stats
        self.assertEqual(stats['total'], 1)
        self.assertEqual(stats['untested'], 1)
        self.assertEqual(stats['progress'], 0)

    def test_status_transition_to_passed(self):
        """测试状态流转到通过"""
        self.run_case.status = 'passed'
        self.run_case.actual_result = 'Login successful'
        self.run_case.executed_by = self.user
        self.run_case.save()
        stats = self.run.progress_stats
        self.assertEqual(stats['passed'], 1)
        self.assertEqual(stats['progress'], 100.0)

    def test_status_transition_to_failed(self):
        """测试状态流转到失败"""
        self.run_case.status = 'failed'
        self.run_case.actual_result = 'Login failed - wrong password'
        self.run_case.executed_by = self.user
        self.run_case.save()
        stats = self.run.progress_stats
        self.assertEqual(stats['failed'], 1)
        self.assertEqual(stats['progress'], 100.0)

    def test_multiple_cases_progress(self):
        """测试多用例进度计算"""
        tc2 = TestCaseModel.objects.create(
            title='Logout Test',
            project=self.project,
            expected_result='User can logout',
            author=self.user
        )
        rc2 = TestRunCase.objects.create(test_run=self.run, testcase=tc2)

        self.run_case.status = 'passed'
        self.run_case.save()
        rc2.status = 'failed'
        rc2.save()

        stats = self.run.progress_stats
        self.assertEqual(stats['total'], 2)
        self.assertEqual(stats['passed'], 1)
        self.assertEqual(stats['failed'], 1)
        self.assertEqual(stats['progress'], 100.0)
