"""element_persist 单元测试：AI 链路元素沉淀到项目元素库。

2026-12-16：智能分析（ai_recognition）顺手沉淀页面元素，编排免重走流水线探索。
"""
from django.test import TestCase

from apps.projects.models import Project
from apps.users.models import User
from apps.ui_automation.element_persist import (
    MAX_ELEMENTS_PER_PAGE,
    persist_page_elements,
)
from apps.ui_automation.models import Element


def _make_snapshot(url='/finance/contract', elements=None):
    return {'url': url, 'page_id': url, 'title': '合同中心',
            'elements': elements or []}


def _make_element(text='详情按钮', tag='button', value='.detail-btn'):
    return {
        'tag': tag, 'text': text, 'name': text,
        'locator': {'strategy': 'css', 'value': value,
                    'backups': [{'strategy': 'text', 'value': text}]},
    }


class PersistPageElementsTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='persist_u', password='x', email='p@t.com')
        self.project = Project.objects.create(
            name='沉淀项目', owner=self.user)

    def test_creates_elements_with_fields(self):
        snaps = [
            _make_snapshot('/finance/contract', [
                _make_element('详情按钮', 'button', '.detail-btn'),
                _make_element('名称输入', 'input', '#name-input'),
                _make_element('首页链接', 'a', 'a.home'),
            ]),
            _make_snapshot('/finance/ledger', [
                _make_element('导出按钮', 'button', '.export'),
            ]),
        ]
        stats = persist_page_elements(self.project, self.user, snaps)
        self.assertEqual(stats['created'], 4)
        self.assertEqual(stats['pages'], 2)

        btn = Element.objects.get(project=self.project,
                                  page='/finance/contract',
                                  name='详情按钮@/finance/contract')
        self.assertEqual(btn.element_type, 'BUTTON')
        self.assertEqual(btn.locator_value, '.detail-btn')
        self.assertEqual(btn.locator_strategy.name, 'css')
        self.assertTrue(btn.backup_locators)
        self.assertIn('AI页面识别', btn.description)
        inp = Element.objects.get(project=self.project,
                                  name='名称输入@/finance/contract')
        self.assertEqual(inp.element_type, 'INPUT')
        link = Element.objects.get(project=self.project,
                                   name='首页链接@/finance/contract')
        self.assertEqual(link.element_type, 'LINK')
        ledger = Element.objects.get(project=self.project,
                                     page='/finance/ledger')
        self.assertEqual(ledger.element_type, 'BUTTON')

    def test_dedup_on_second_run(self):
        snaps = [_make_snapshot('/p', [_make_element()])]
        first = persist_page_elements(self.project, self.user, snaps)
        second = persist_page_elements(self.project, self.user, snaps)
        self.assertEqual(first['created'], 1)
        self.assertEqual(second['created'], 0)
        self.assertEqual(second['reused'], 1)
        self.assertEqual(Element.objects.filter(project=self.project).count(), 1)

    def test_skips_without_locator_value(self):
        snaps = [_make_snapshot('/p', [
            {'tag': 'button', 'text': '无定位器'},
            _make_element('正常'),
        ])]
        stats = persist_page_elements(self.project, self.user, snaps)
        self.assertEqual(stats['created'], 1)
        self.assertEqual(stats['skipped'], 1)

    def test_respects_max_per_page(self):
        many = [_make_element(f'按钮{i}', value=f'.btn-{i}')
                for i in range(MAX_ELEMENTS_PER_PAGE + 20)]
        stats = persist_page_elements(
            self.project, self.user, [_make_snapshot('/p', many)])
        self.assertEqual(stats['created'], MAX_ELEMENTS_PER_PAGE)

    def test_empty_guard(self):
        for project, user in ((None, self.user), (self.project, None)):
            stats = persist_page_elements(project, user,
                                          [_make_snapshot('/p', [_make_element()])])
            self.assertEqual(stats['created'], 0)
        self.assertEqual(Element.objects.count(), 0)
