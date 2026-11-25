"""第二批业务深度用例生成单测（2026-11-23 P0-4）。

覆盖：tags 溯源标记、rule 查重、模型为空跳过、LLM 失败不抛、评审并集。
"""
import json
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

from django.contrib.auth import get_user_model
from django.test import TestCase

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
