# -*- coding: utf-8 -*-
"""
全局分页契约测试

背景（2026-09-01）：全局 DEFAULT_PAGINATION_CLASS 曾是 DRF 原生
PageNumberPagination，未开启 page_size_query_param，`?page_size=n` 被静默忽略、
固定每页 20 条。由此引发前端缺陷：走全局默认分页的端点（UI 用例、UI 元素、
接口请求等）列表被截断在 20 条，靠"拉全量 + 客户端分发"建树的页面（接口管理、
接口自动化）还会跨项目混入。

注意：部分 viewset 有自己的分页类（如 testcases.TestCasePagination，默认 10 条、
上限 100），本测试用 **走全局默认** 的 /api/ui-automation/test-cases/ 验证契约。
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from apps.core.pagination import StandardPagination
from apps.projects.models import Project
from apps.ui_automation.models import TestCase as UiTestCase

User = get_user_model()

UI_CASES_URL = '/api/ui-automation/test-cases/'


class GlobalPaginationContractTest(APITestCase):
    """全局分页类必须支持 ?page_size=n"""

    def setUp(self):
        self.user = User.objects.create_superuser(
            username='pagination_tester', password='pwd123456', email='pt@example.com'
        )
        self.client.force_authenticate(self.user)
        self.project = Project.objects.create(
            name='分页测试项目', owner=self.user, category='ui'
        )
        UiTestCase.objects.bulk_create([
            UiTestCase(
                name=f'分页用例-{i}',
                project=self.project,
                status='draft',
                priority='medium',
                created_by=self.user,
            )
            for i in range(35)
        ])

    def test_settings_use_core_standard_pagination(self):
        """全局默认分页类必须指向 core 的统一定义"""
        self.assertEqual(
            settings.REST_FRAMEWORK['DEFAULT_PAGINATION_CLASS'],
            'apps.core.pagination.StandardPagination',
        )

    def test_pagination_class_attributes(self):
        self.assertEqual(StandardPagination.page_size, 20)
        self.assertEqual(StandardPagination.page_size_query_param, 'page_size')
        self.assertGreaterEqual(StandardPagination.max_page_size, 100)

    def test_global_default_page_size_is_20(self):
        resp = self.client.get(UI_CASES_URL, {'project': self.project.id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['count'], 35)
        self.assertEqual(len(resp.data['results']), 20)

    def test_page_size_query_param_is_honored(self):
        resp = self.client.get(
            UI_CASES_URL, {'project': self.project.id, 'page_size': 30}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['count'], 35)
        self.assertEqual(len(resp.data['results']), 30)

    def test_page_size_larger_than_dataset_returns_all(self):
        resp = self.client.get(
            UI_CASES_URL, {'project': self.project.id, 'page_size': 1000}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 35)

    def test_page_size_is_capped_by_max_page_size(self):
        resp = self.client.get(
            UI_CASES_URL, {'project': self.project.id, 'page_size': 99999}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertLessEqual(len(resp.data['results']), StandardPagination.max_page_size)

    def test_second_page_returns_remaining_items(self):
        resp = self.client.get(
            UI_CASES_URL, {'project': self.project.id, 'page_size': 30, 'page': 2}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 5)

    def test_testcases_viewset_keeps_its_own_pagination(self):
        """用例管理有独立分页类（默认 10 条、上限 100），行为不受全局改动影响"""
        from apps.testcases.models import TestCase

        TestCase.objects.bulk_create([
            TestCase(title=f'功能用例-{i}', project=self.project, author=self.user)
            for i in range(12)
        ])
        resp = self.client.get('/api/testcases/', {'project': self.project.id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 10)

        resp = self.client.get(
            '/api/testcases/', {'project': self.project.id, 'page_size': 12}
        )
        self.assertEqual(len(resp.data['results']), 12)
