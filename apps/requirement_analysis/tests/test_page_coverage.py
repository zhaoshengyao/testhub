"""页面覆盖硬校验测试：识别页面数低于阈值时自动补探索。

2026-12-17：TASK_EE719203 只识别登录页+首页 → 仅生成 20 条用例。
方案1：第一轮识别页面数 < AI_MIN_EXPLORED_PAGES 时，带已访问清单补探索一轮并合并结果。
"""
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.test import TestCase, override_settings

from apps.requirement_analysis import services as ra_services


def _snap(url):
    return {'url': url, 'page_id': url, 'title': url,
            'elements': [{'tag': 'button', 'text': 'x',
                          'locator': {'strategy': 'css', 'value': '.x'}}]}


@override_settings(AI_MIN_EXPLORED_PAGES=6)
class PageCoverageSupplementTest(TestCase):
    """方案1：覆盖校验触发补探索。"""

    def _run(self, fake_run):
        with patch('apps.ui_automation.ai_agent.run_full_process_sync',
                   side_effect=fake_run):
            return async_to_sync(ra_services.AIService.access_and_analyze_page)(
                'https://x.example/', '生成测试用例',
                credentials={'account': 'admin', 'password': 'pw'})

    def test_supplement_triggered_and_merged(self):
        calls = []

        def fake_run(task_desc, **kwargs):
            calls.append(task_desc)
            if len(calls) == 1:
                return {'page_content': '第一轮正文', 'extracted_count': 1,
                        'page_elements': [_snap('/login'), _snap('/index')]}
            return {'page_content': '第二轮正文', 'extracted_count': 1,
                    'page_elements': [_snap('/login'), _snap('/p3'), _snap('/p4'),
                                      _snap('/p5'), _snap('/p6'), _snap('/p7')]}

        result = self._run(fake_run)
        self.assertEqual(len(calls), 2, '页面数低于阈值应触发第二轮补探索')
        self.assertIn('补探索任务', calls[1])
        self.assertIn('/login', calls[1], '补探索指令应带已访问页面清单')
        self.assertIn('登录账号：admin', calls[1], '补探索轮同样注入凭据')
        urls = {s['url'] for s in result['page_elements']}
        self.assertEqual(len(urls), 7, '两轮页面快照应按 URL 去重合并')
        self.assertIn('第一轮正文', result['page_content'])
        self.assertIn('第二轮正文', result['page_content'])

    def test_no_supplement_when_coverage_ok(self):
        calls = []

        def fake_run(task_desc, **kwargs):
            calls.append(task_desc)
            return {'page_content': '正文', 'extracted_count': 1,
                    'page_elements': [_snap(f'/p{i}') for i in range(8)]}

        result = self._run(fake_run)
        self.assertEqual(len(calls), 1, '页面数达标不应触发补探索')
        self.assertEqual(len(result['page_elements']), 8)

    def test_supplement_failure_keeps_first_round(self):
        calls = []

        def fake_run(task_desc, **kwargs):
            calls.append(task_desc)
            if len(calls) == 1:
                return {'page_content': '第一轮正文', 'extracted_count': 1,
                        'page_elements': [_snap('/login')]}
            raise RuntimeError('补探索炸了')

        result = self._run(fake_run)
        self.assertEqual(len(calls), 2)
        self.assertIn('第一轮正文', result['page_content'],
                      '补探索失败时应沿用第一轮结果')
        self.assertEqual({s['url'] for s in result['page_elements']}, {'/login'})

    def test_credentials_not_duplicated_in_first_round(self):
        """凭据注入只走 _build_task 一处，首轮任务不得出现两份凭据块。"""
        calls = []

        def fake_run(task_desc, **kwargs):
            calls.append(task_desc)
            return {'page_content': 'c', 'extracted_count': 1,
                    'page_elements': [_snap(f'/p{i}') for i in range(8)]}

        self._run(fake_run)
        self.assertEqual(calls[0].count('【站点登录凭据】'), 1)
