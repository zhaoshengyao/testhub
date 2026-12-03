"""第二批业务深度用例生成单测（2026-11-23 P0-4）。

覆盖：tags 溯源标记、rule 查重、模型为空跳过、LLM 失败不抛、评审并集。
"""
import json
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from apps.pipeline.models import PipelineRun
from apps.projects.models import Project
from apps.testcases.models import TestCase as TestCaseModel

User = get_user_model()

FAKE_CASES = """| 用例ID | 测试目标 | 前置条件 | 操作步骤 | 预期结果 | 优先级 | 测试类型 | 关联需求 |
|---|---|---|---|---|---|---|---|
| BR_001 | 大额审批需总监复核 [BR-001] | 用户已登录 | 1. 录入金额 20000\\n2. 提交单据 | 进入总监审批节点 | 高 | 功能测试 | - |
| BR_002 | 大额审批被拒绝 [BR-001] | 用户已登录 | 1. 录入金额 20000\\n2. 提交单据 | 提示需总监审批且状态仍为草稿 | 高 | 功能测试 | - |
"""


class BusinessCaseGenerationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='bizcases', password='x')
        self.project = Project.objects.create(name='业务深度用例项目', owner=self.user)
        self.run = PipelineRun.objects.create(
            name='业务深度测试', project=self.project, created_by=self.user,
        )
        self.task = SimpleNamespace(
            writer_model_config=SimpleNamespace(),
            writer_prompt_config=SimpleNamespace(content='你是测试专家'),
        )
        self.model = {
            'business_rules': [
                {'id': 'BR-001', 'description': '金额>10000 需总监审批', 'source': '需求 3.2'},
            ],
            'state_machines': [],
            'page_graph': [],
        }

    def _llm_response(self, content=FAKE_CASES):
        return {'choices': [{'message': {'content': content}}]}

    def test_generate_with_rule_tags(self):
        from apps.pipeline.services import _generate_business_cases_from_model

        self.run.artifacts['business_model'] = self.model
        self.run.save()
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(return_value=self._llm_response())):
            ids = _generate_business_cases_from_model(self.run, self.task)

        self.assertGreaterEqual(len(ids), 1)
        tc = TestCaseModel.objects.get(id=ids[0])
        self.assertIn('business_deep', tc.tags)
        self.assertTrue(any(t.startswith('rule:BR-001') for t in tc.tags))
        self.assertEqual(self.run.artifacts['business_case_ids'], ids)

    def test_idempotent_skip(self):
        from apps.pipeline.services import _generate_business_cases_from_model

        self.run.artifacts['business_model'] = self.model
        self.run.artifacts['business_case_ids'] = [99999]
        self.run.save()
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(return_value=self._llm_response())) as mock:
            ids = _generate_business_cases_from_model(self.run, self.task)
        self.assertEqual(ids, [99999])
        mock.assert_not_called()

    def test_empty_model_skips(self):
        from apps.pipeline.services import _generate_business_cases_from_model

        self.run.artifacts['business_model'] = {}
        self.run.save()
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(return_value=self._llm_response())) as mock:
            ids = _generate_business_cases_from_model(self.run, self.task)
        self.assertEqual(ids, [])
        mock.assert_not_called()

    def test_llm_failure_does_not_raise(self):
        from apps.pipeline.services import _generate_business_cases_from_model

        self.run.artifacts['business_model'] = self.model
        self.run.save()
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(side_effect=RuntimeError('gateway 403'))):
            ids = _generate_business_cases_from_model(self.run, self.task)
        self.assertEqual(ids, [])

    def test_first_batch_rule_covered_is_skipped(self):
        from apps.pipeline.services import _generate_business_cases_from_model

        existing = TestCaseModel.objects.create(
            project=self.project, author=self.user, title='首批已覆盖',
            tags=['rule:BR-001'],
        )
        self.run.artifacts['business_model'] = self.model
        self.run.artifacts['testcase_ids'] = [existing.id]
        self.run.save()
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(return_value=self._llm_response())):
            ids = _generate_business_cases_from_model(self.run, self.task)
        self.assertEqual(ids, [], '首批已覆盖的规则不应重复生成')


class SnapshotBusinessExtractionStageTests(TestCase):
    """Stage 3.25：快照产生后补提取业务语义（Bug3 修复）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='snapbiz', password='x')
        self.project = Project.objects.create(name='快照业务项目', owner=self.user)
        self.run = PipelineRun.objects.create(
            name='快照业务测试', project=self.project, created_by=self.user,
        )
        self.task = SimpleNamespace(writer_model_config=SimpleNamespace())
        self.snaps = [{
            'url': 'https://x/finance/ledger', 'page_id': '/finance/ledger',
            'title': '项目资金台账',
            'elements': [{'tag': 'button', 'text': '登记实收', 'index': 1}],
            'form_fields': [], 'outbound_links': [],
        }]

    def _llm_response(self):
        payload = {
            'entities': [{'name': '资金台账', 'fields': ['实收金额'], 'source': '项目资金台账'}],
            'business_rules': [
                {'id': 'BR-SNAP-001', 'description': '登记实收后台账更新', 'source': '登记实收'},
            ],
            'state_machines': [],
        }
        return {'choices': [{'message': {'content': json.dumps(payload)}}]}

    def test_stage_extracts_from_snapshots_and_marks_idempotent(self):
        from apps.pipeline.services import _extract_business_model_from_snapshots_stage

        self.run.artifacts['page_snapshots'] = self.snaps
        self.run.artifacts['business_model'] = {
            'business_rules': [{'id': 'BR-LOGIN-001', 'description': '登录校验', 'source': '登录页'}],
        }
        self.run.save()

        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(return_value=self._llm_response())):
            merged = _extract_business_model_from_snapshots_stage(self.run, self.task)

        ids = [r['id'] for r in merged['business_rules']]
        self.assertIn('BR-SNAP-001', ids, '快照提取的业务规则应并入业务模型')
        self.assertTrue(merged['_snapshot_extracted'], '必须打幂等标记')

        # 再调一次：不应再次调用 LLM
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(side_effect=AssertionError('不应再次调用 LLM'))):
            merged2 = _extract_business_model_from_snapshots_stage(self.run, self.task)
        self.assertEqual(merged2['business_rules'], merged['business_rules'], '幂等：规则不累加')

    def test_stage_skips_without_snapshots(self):
        from apps.pipeline.services import _extract_business_model_from_snapshots_stage

        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(side_effect=AssertionError('无快照不应调 LLM'))):
            out = _extract_business_model_from_snapshots_stage(self.run, self.task)
        self.assertFalse(out.get('_snapshot_extracted'))


class StructuredPageTextMarkerTests(SimpleTestCase):
    """批次5（2026-12-01）：generation_log 中页面正文定界符的解析。

    真事故：旧逻辑 `.split('\\n\\n', 1)[0]` 只取第一个空行前的首段，真实页面正文几乎必含段落空行，
    Stage 1.5 于是一直只拿到一小截 → 规则/状态机提取接近 0。
    """

    def test_new_marker_keeps_paragraphs(self):
        from apps.pipeline.services import (
            STRUCTURED_PAGE_END, STRUCTURED_PAGE_START, _extract_structured_page_text,
        )

        body = '合同台账\n\n状态：待审批\n\n审批人：张三'
        log = STRUCTURED_PAGE_START + body + STRUCTURED_PAGE_END + '\n\n' + '旧日志'
        self.assertEqual(_extract_structured_page_text(log), body)

    def test_legacy_marker_returns_first_paragraph(self):
        from apps.pipeline.services import STRUCTURED_PAGE_START, _extract_structured_page_text

        log = STRUCTURED_PAGE_START + '首段\n\n第二段\n\n第三段'
        self.assertEqual(_extract_structured_page_text(log), '首段',
                         '历史 task 只有起始标记，保持旧首段行为（幂等结果不变）')

    def test_absent_marker_returns_empty(self):
        from apps.pipeline.services import _extract_structured_page_text

        self.assertEqual(_extract_structured_page_text(''), '')
        self.assertEqual(_extract_structured_page_text(None), '')
        self.assertEqual(_extract_structured_page_text('普通日志，没有标记'), '')


class RunGenerationWritesEndMarkerTests(TestCase):
    """批次5：_run_generation 暂存页面正文时必须写结束标记。"""

    def setUp(self):
        self.user = User.objects.create_user(username='rg_marker', password='x')
        self.project = Project.objects.create(name='结束标记项目', owner=self.user)

    def test_ai_recognition_writes_end_marker_with_full_body(self):
        from apps.pipeline.services import (
            STRUCTURED_PAGE_END, STRUCTURED_PAGE_START, _run_generation,
        )
        from apps.requirement_analysis.models import TestCaseGenerationTask

        task = TestCaseGenerationTask.objects.create(
            task_id='rg-marker-001', project=self.project, created_by=self.user,
            task_type='ai_recognition', target_url='http://fin.example/',
            ai_instruction='分析页面', status='pending',
            generation_log='已有的旧日志',
        )
        page_content = {'page_content': '合同台账\n\n状态：待审批', 'summary': 'ok', 'source': 'page_texts'}

        async def fake_page(url, instruction, credentials=None):
            return page_content

        async def fake_generate(t, page_content=None, instruction='', usage_holder=None):
            return '测试用例: 合同审批'

        with patch('apps.requirement_analysis.services.AIService.access_and_analyze_page', new=fake_page), \
                patch('apps.requirement_analysis.models.AIModelService.generate_test_cases_from_page_content',
                      new=fake_generate):
            _run_generation(task)

        task.refresh_from_db()
        log = task.generation_log
        self.assertIn(STRUCTURED_PAGE_START, log)
        self.assertIn(STRUCTURED_PAGE_END, log)
        start = log.index(STRUCTURED_PAGE_START) + len(STRUCTURED_PAGE_START)
        end = log.index(STRUCTURED_PAGE_END)
        self.assertEqual(log[start:end], '合同台账\n\n状态：待审批', '含空行的正文必须完整落在两标记之间')
        self.assertTrue(log.endswith('已有的旧日志'), '旧日志必须保留在后面')


class AcceptanceMetricsCommandTests(TestCase):
    """批次5：pipeline_acceptance_metrics 命令的 6 项指标采集（只读）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='metrics_user', password='x')
        self.project = Project.objects.create(name='验收指标项目', owner=self.user)
        self.run = PipelineRun.objects.create(
            name='财务系统验收', project=self.project, created_by=self.user,
            source='ai_recognition', status='completed',
        )

    def _mk_case(self, title, tags, description='', steps=''):
        return TestCaseModel.objects.create(
            project=self.project, author=self.user, title=title, description=description,
            steps=steps, expected_result='', priority='medium', test_type='functional',
            status='draft', tags=tags,
        )

    def test_six_metrics_collected(self):
        from io import StringIO

        from django.core.management import call_command
        from apps.requirement_analysis.models import TestCaseGenerationTask

        from apps.pipeline.services import STRUCTURED_PAGE_END, STRUCTURED_PAGE_START

        c1 = self._mk_case('大额合同需总监审批', ['business_deep', 'rule:BR-001'],
                           description='合同从草稿到审批中', steps='提交合同')
        c2 = self._mk_case('NAV_首页菜单可点击', [])
        c3 = self._mk_case('报销台账导出', ['business_deep', 'rule:BR-002', 'cross_page_candidate'])
        self.run.artifacts.update({
            'testcase_ids': [c1.id, c2.id],
            'business_case_ids': [c3.id],
            'business_model': {
                'entities': [{'name': '合同', 'fields': [], 'source': 'x'}],
                'business_rules': [
                    {'id': 'BR-001', 'description': '大额审批', 'source': 'x'},
                    {'id': 'BR-002', 'description': '导出', 'source': 'x'},
                    {'id': 'BR-003', 'description': '未覆盖', 'source': 'x'},
                ],
                'state_machines': [{
                    'entity': '合同', 'states': ['草稿', '审批中'],
                    'transitions': [{'from': '草稿', 'to': '审批中', 'trigger': '提交'}],
                    'source': 'x',
                }],
            },
            'requirement_task_id': 'metrics-task-001',
        })
        self.run.save()
        task = TestCaseGenerationTask.objects.create(
            task_id='metrics-task-001', project=self.project, created_by=self.user,
            title='t', status='completed',
            generation_log=STRUCTURED_PAGE_START + '合同台账' + STRUCTURED_PAGE_END + '旧日志',
        )
        self.assertIsNotNone(task)

        out = StringIO()
        call_command('pipeline_acceptance_metrics', '--run', str(self.run.id), stdout=out)
        text = out.getvalue()

        self.assertIn('[1] 规则覆盖率：2/3 = 66.7%', text)
        self.assertIn('BR-003', text, '缺失规则应列出')
        self.assertIn('[2] 状态流转覆盖：1/1', text)
        self.assertIn('草稿 → 审批中', text)
        self.assertIn('[3] 跨页业务流用例（cross_page_candidate）：1', text)
        self.assertIn('[4] 业务实体用例：2', text, 'NAV_ 前缀用例不计入')
        self.assertIn('大额合同需总监审批', text)
        self.assertIn('报销台账导出', text)
        self.assertNotIn('NAV_首页菜单可点击', text)
        self.assertIn('页面正文来源：page_texts', text)
        self.assertIn('业务模型：实体 1  规则 3  状态机 1', text)
        self.assertIn('[6] 用例总数：3（首批 2 + 第二批 1；business_deep 标签 2，NAV_ 前缀 1）', text)

    def test_nav_jump_titles_filtered_from_entity_cases(self):
        """批次6 口径优化：「跳转至/跳转到」标题是页面间导航，不计入业务实体用例。"""
        from io import StringIO

        from django.core.management import call_command

        c_nav = self._mk_case('验证从项目列表点击台账链接跳转至 /finance/ledger', ['business_deep'])
        c_biz = self._mk_case('报销台账金额计算校验', ['business_deep'])
        self.run.artifacts.update({'testcase_ids': [c_nav.id, c_biz.id]})
        self.run.save()

        out = StringIO()
        call_command('pipeline_acceptance_metrics', '--run', str(self.run.id), stdout=out)
        text = out.getvalue()

        self.assertIn('[4] 业务实体用例：1', text)
        self.assertIn('报销台账金额计算校验', text)
        self.assertNotIn('跳转至 /finance/ledger', text)
        self.assertIn('本次过滤跳转类 1 条', text)

    def test_json_export_and_legacy_source(self):
        import json
        import os
        import tempfile
        from io import StringIO

        from django.core.management import call_command
        from apps.requirement_analysis.models import TestCaseGenerationTask

        from apps.pipeline.services import STRUCTURED_PAGE_START

        TestCaseGenerationTask.objects.create(
            task_id='metrics-task-legacy', project=self.project, created_by=self.user,
            title='t', status='completed',
            generation_log=STRUCTURED_PAGE_START + '只有起始标记的旧日志',
        )
        self.run.artifacts['requirement_task_id'] = 'metrics-task-legacy'
        self.run.save()

        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        try:
            call_command('pipeline_acceptance_metrics', '--run', str(self.run.id), '--json', path,
                         stdout=StringIO())
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
        finally:
            os.remove(path)

        self.assertEqual(len(data['runs']), 1)
        r = data['runs'][0]
        self.assertEqual(r['page_text_source'], 'legacy')
        self.assertEqual(r['case_counts']['total'], 0)
        self.assertEqual(r['rule_coverage']['percent'], 0.0)
        self.assertIn('无结构化评分', r['review']['note'])

    def test_requires_run_or_list(self):
        from io import StringIO

        from django.core.management import call_command
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command('pipeline_acceptance_metrics', stdout=StringIO())

        out = StringIO()
        call_command('pipeline_acceptance_metrics', '--list', stdout=out)
        self.assertIn(str(self.run.id), out.getvalue())
