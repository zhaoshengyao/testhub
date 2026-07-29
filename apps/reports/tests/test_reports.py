# -*- coding: utf-8 -*-
"""
Reports 应用测试：测试报告、Dashboard 统计
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.projects.models import Project
from apps.executions.models import TestPlan, TestRun, TestRunCase
from apps.testcases.models import TestCase as TestCaseModel
from apps.reports.models import TestReport

User = get_user_model()


class TestReportModelTest(TestCase):
    """测试报告模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='reportuser', email='r@e.com', password='R123!')
        self.project = Project.objects.create(name='Report Proj', owner=self.user)

    def test_create_report(self):
        report = TestReport.objects.create(
            project=self.project,
            name='Q1 Report',
            report_type='execution',
            generated_by=self.user,
            summary={'total': 10, 'passed': 8},
            content={'details': 'all good'}
        )
        self.assertEqual(report.name, 'Q1 Report')
        self.assertEqual(report.report_type, 'execution')
        self.assertEqual(report.summary['passed'], 8)

    def test_default_values(self):
        report = TestReport.objects.create(
            project=self.project,
            name='Default Report',
            generated_by=self.user
        )
        self.assertEqual(report.report_type, 'execution')
        self.assertEqual(report.summary, {})
        self.assertEqual(report.content, {})


class DashboardAPITest(TestCase):
    """Dashboard 统计 API 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='dashuser', email='d@e.com', password='D123!')
        self.project = Project.objects.create(name='Dash Proj', owner=self.user)
        self.plan = TestPlan.objects.create(name='Dash Plan', creator=self.user)
        self.run = TestRun.objects.create(
            name='Dash Run', test_plan=self.plan,
            project=self.project, creator=self.user, assignee=self.user
        )
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_dashboard_endpoint(self):
        """测试 Dashboard 概览数据"""
        response = self.client.get('/api/reports/reports/dashboard/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('active_plans', response.data)
        self.assertIn('total_cases', response.data)
        self.assertIn('pass_rate', response.data)

    def test_dashboard_with_project_filter(self):
        """测试按项目过滤 Dashboard"""
        response = self.client.get(f'/api/reports/reports/dashboard/?project={self.project.id}')
        self.assertEqual(response.status_code, 200)

    def test_status_distribution(self):
        """测试状态分布"""
        response = self.client.get('/api/reports/reports/status_distribution/')
        self.assertEqual(response.status_code, 200)
        # 所有状态都应该在结果中
        for s in ['untested', 'passed', 'failed', 'blocked', 'retest']:
            self.assertIn(s, response.data)

    def test_execution_trend(self):
        """测试执行趋势"""
        response = self.client.get('/api/reports/reports/execution_trend/?days=7')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 7)

    def test_team_workload(self):
        """测试团队工作量"""
        response = self.client.get('/api/reports/reports/team_workload/')
        self.assertEqual(response.status_code, 200)

    def test_ai_efficiency(self):
        """测试AI效能分析"""
        response = self.client.get('/api/reports/reports/ai_efficiency/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('adoption_rate', response.data)

    def test_dashboard_unauthenticated(self):
        """测试未认证访问"""
        self.client.credentials()
        response = self.client.get('/api/reports/reports/dashboard/')
        self.assertEqual(response.status_code, 401)


class ReportCRUDTest(TestCase):
    """报告 CRUD 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='cruduser', email='c@e.com', password='C123!')
        self.project = Project.objects.create(name='CRUD Proj', owner=self.user)
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_list_reports(self):
        """测试报告列表"""
        TestReport.objects.create(
            project=self.project, name='R1', generated_by=self.user)
        response = self.client.get('/api/reports/reports/')
        self.assertEqual(response.status_code, 200)

    def test_create_report(self):
        """测试创建报告"""
        response = self.client.post('/api/reports/reports/', {
            'project': self.project.id,
            'name': 'New Report',
            'report_type': 'summary',
            'summary': {'key': 'value'},
            'content': {'data': 'test'}
        }, format='json')
        self.assertEqual(response.status_code, 201)
