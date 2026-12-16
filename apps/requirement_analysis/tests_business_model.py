"""业务模型提取/聚合/合并单测（2026-11-23 P0-3）。

不启动浏览器、不调 LLM，覆盖：
- 溯源铁律：无 source 的条目一律丢弃
- 快照聚合：page_graph / form_fields / dialogs 字段并入
- 合并去重与 source_version
- prompt 注入文本优先保留规则与状态机
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

from django.test import SimpleTestCase

from apps.requirement_analysis.business_model import (
    validate_business_model, build_business_model_from_snapshots,
    merge_business_models, format_business_model_for_prompt,
)


class ValidationTests(SimpleTestCase):
    def test_source_required_for_all_items(self):
        raw = {
            'entities': [
                {'name': '有来源', 'fields': ['金额'], 'source': '需求 3.2 节'},
                {'name': '无来源', 'fields': ['状态'], 'source': ''},
            ],
            'business_rules': [
                {'id': 'BR-001', 'description': '金额>10000 需总监审批', 'source': '需求 3.2 节'},
                {'id': 'BR-002', 'description': '猜测的规则', 'source': ''},
            ],
            'state_machines': [
                {'entity': '审批单据', 'states': ['草稿', '通过'], 'source': '需求 4.1 节'},
                {'entity': '虚构实体', 'states': ['A'], 'source': ''},
            ],
        }
        out = validate_business_model(raw)
        self.assertEqual(len(out['entities']), 1)
        self.assertEqual(out['entities'][0]['name'], '有来源')
        self.assertEqual(len(out['business_rules']), 1)
        self.assertEqual(out['business_rules'][0]['id'], 'BR-001')
        self.assertEqual(len(out['state_machines']), 1)

    def test_empty_model_never_raises(self):
        out = validate_business_model({})
        self.assertEqual(out['entities'], [])
        self.assertEqual(out['page_graph'], [])


class SnapshotAggregationTests(SimpleTestCase):
    def test_page_graph_and_form_fields_extracted(self):
        snaps = [
            {
                'url': 'https://x.com/finance/ledger?status=pending',
                'page_id': '/finance/ledger?status=pending',
                'title': '审批台账',
                'form_fields': [{'name': 'amount', 'placeholder': '金额', 'tag': 'input'}],
                'dialogs': [{'elements': [{'placeholder': '审批意见', 'tag': 'textarea'}]}],
                'outbound_links': [
                    {'from': '/finance/ledger?status=pending',
                     'to': '/finance/ledger/detail?id={id}',
                     'trigger': 'click [查看]', 'observed_url_change': True},
                ],
            }
        ]
        out = build_business_model_from_snapshots(snaps)
        self.assertEqual(len(out['pages']), 1)
        self.assertIn('金额', out['pages'][0]['form_fields'])
        self.assertIn('审批意见', out['pages'][0]['form_fields'])
        self.assertEqual(len(out['page_graph']), 1)
        self.assertEqual(out['page_graph'][0]['to'], '/finance/ledger/detail?id={id}')
        self.assertIn('页面快照', out['page_graph'][0]['source'])

    def test_duplicate_edges_deduped(self):
        edge = {'from': '/a', 'to': '/b', 'trigger': 'click [查看]', 'observed_url_change': True}
        snaps = [
            {'url': 'https://x.com/a', 'page_id': '/a', 'outbound_links': [edge]},
            {'url': 'https://x.com/a2', 'page_id': '/a2', 'outbound_links': [edge]},
        ]
        out = build_business_model_from_snapshots(snaps)
        self.assertEqual(len(out['page_graph']), 1)

    def test_empty_snapshots(self):
        out = build_business_model_from_snapshots([])
        self.assertEqual(out['pages'], [])
        self.assertEqual(out['page_graph'], [])


class MergeTests(SimpleTestCase):
    def test_merge_dedups_and_computes_version(self):
        rule = {'id': 'BR-001', 'description': '规则A', 'source': '需求 1'}
        m1 = {'business_rules': [rule], 'entities': [], 'state_machines': [], 'page_graph': [], 'pages': []}
        m2 = {'business_rules': [rule, {'id': 'BR-002', 'description': '规则B', 'source': '需求 2'}],
              'entities': [], 'state_machines': [], 'page_graph': [], 'pages': []}
        merged = merge_business_models(m1, m2)
        self.assertEqual(len(merged['business_rules']), 2)
        self.assertEqual(len(merged['source_version']), 16)

    def test_prompt_text_includes_rules(self):
        model = {
            'business_rules': [{'id': 'BR-001', 'description': '金额>10000 需总监审批', 'source': '需求 3.2'}],
            'state_machines': [{'entity': '单据', 'states': ['草稿', '通过'], 'source': '需求 4'}],
        }
        text = format_business_model_for_prompt(model)
        self.assertIn('BR-001', text)
        self.assertIn('金额>10000', text)
        self.assertIn('state_machines', text)


class SnapshotBusinessMaterialTests(SimpleTestCase):
    """Bug3 回归：快照业务语义（title/按钮/导航/表单）必须能被喂给提取器。"""

    def test_material_includes_business_actions(self):
        from apps.requirement_analysis.business_model import build_snapshot_business_material

        snaps = [{
            'url': 'https://x/finance/ledger',
            'page_id': '/finance/ledger',
            'title': '项目资金台账 - 资金协同子系统',
            'elements': [
                {'tag': 'button', 'text': '登记实收', 'index': 1},
                {'tag': 'button', 'text': '去催收', 'index': 2},
                {'tag': 'link', 'text': '资金驾驶舱', 'href': '/finance/dashboard', 'index': 3},
                {'tag': 'button', 'text': '', 'index': 4},  # 无文本按钮不进素材
            ],
            'form_fields': [
                {'tag': 'input', 'placeholder': '请输入项目名称', 'name': 'projectName'},
            ],
        }]
        text = build_snapshot_business_material(snaps)
        self.assertIn('项目资金台账', text)
        self.assertIn('登记实收', text)
        self.assertIn('去催收', text)
        self.assertIn('资金驾驶舱', text)
        self.assertIn('/finance/dashboard', text)
        self.assertIn('请输入项目名称', text)
        self.assertNotIn('index', text)  # 噪音字段不进 prompt

    def test_empty_snapshots_yield_empty_material(self):
        from apps.requirement_analysis.business_model import build_snapshot_business_material
        self.assertEqual(build_snapshot_business_material([]), '')
        self.assertEqual(build_snapshot_business_material([None, {}]), '')

    def test_extract_from_snapshots_uses_material(self):
        from apps.requirement_analysis.business_model import extract_business_model_from_snapshots

        snaps = [{
            'title': '项目资金台账', 'page_id': '/finance/ledger',
            'elements': [{'tag': 'button', 'text': '登记实收'}],
            'form_fields': [],
        }]
        config = SimpleNamespace(model_name='x', api_key='x', base_url='http://x/v1',
                                 max_tokens=100, temperature=0, top_p=1)

        async def fake_call(model_config, messages, max_tokens=4096):
            user_text = messages[-1]['content']
            self.assertIn('登记实收', user_text, '快照按钮文本必须进入 user prompt')
            self.assertIn('页面快照业务语义', user_text, '来源标注必须是页面快照')
            return {'choices': [{'message': {'content': json.dumps({
                'entities': [{'name': '资金台账', 'fields': ['实收金额'], 'source': '项目资金台账'}],
                'business_rules': [],
                'state_machines': [],
            })}}]}

        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(side_effect=fake_call)):
            out = asyncio.run(extract_business_model_from_snapshots(
                snaps, config, '页面快照业务语义'))
        self.assertEqual(len(out['entities']), 1)
        self.assertEqual(out['entities'][0]['name'], '资金台账')


class ExtractFailureTests(SimpleTestCase):
    def test_llm_failure_returns_empty_not_raises(self):
        from apps.requirement_analysis.business_model import extract_business_model_from_text

        config = SimpleNamespace(model_name='x', api_key='x', base_url='http://127.0.0.1:1/v1',
                                 max_tokens=100, temperature=0, top_p=1)
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(side_effect=RuntimeError('gateway 403'))):
            out = asyncio.run(extract_business_model_from_text('需求文档内容', config))
        self.assertEqual(out['business_rules'], [])


class InferredRulesTests(SimpleTestCase):
    """2026-12-16 竞品推断层：域白名单开关、规则校验、模型合并与 prompt 注入。"""

    def test_infer_enabled_by_system_type(self):
        from apps.requirement_analysis.business_model import _infer_enabled

        self.assertTrue(_infer_enabled('财务管理系统'))
        self.assertTrue(_infer_enabled('Oracle ERP'))
        self.assertTrue(_infer_enabled('CRM 客户关系管理'))
        self.assertTrue(_infer_enabled('后台管理系统'))
        self.assertFalse(_infer_enabled('斗地主游戏'))
        self.assertFalse(_infer_enabled(''))
        self.assertFalse(_infer_enabled(None))

    def test_validate_inferred_rules_filters_bad_entries(self):
        from apps.requirement_analysis.business_model import validate_inferred_rules

        rules = validate_inferred_rules([
            {'id': 'IN-001', 'description': '已审批合同不可删除', 'confidence': 0.8,
             'based_on': '合同管理', 'rule_kind': 'state'},
            {'id': 'IN-002', 'description': '必填校验', 'confidence': 0.9,
             'based_on': '新增弹窗', 'rule_kind': 'page'},
            {'description': '无 based_on 应被丢弃', 'confidence': 0.9, 'based_on': '', 'rule_kind': 'page'},
            {'description': 'kind 非法应被丢弃', 'confidence': 0.9, 'based_on': 'X', 'rule_kind': 'weird'},
            {'description': 'confidence 越界应被丢弃', 'confidence': 1.5, 'based_on': 'X', 'rule_kind': 'page'},
            'not-a-dict',
        ])
        self.assertEqual(len(rules), 2)
        self.assertEqual(rules[0]['executable'], 'manual')
        self.assertEqual(rules[1]['executable'], 'page')
        self.assertEqual(rules[1]['id'], 'IN-002')

    def test_merge_keeps_system_profile(self):
        m1 = {'entities': [], 'business_rules': [], 'state_machines': [], 'page_graph': [], 'pages': []}
        m2 = {'entities': [], 'business_rules': [], 'state_machines': [], 'page_graph': [], 'pages': [],
              'system_profile': {'system_type': '财务管理系统', 'confidence': 0.9},
              'inferred_rules': [{'id': 'IN-001', 'description': 'x', 'confidence': 0.8,
                                  'based_on': '合同', 'rule_kind': 'state', 'executable': 'manual'}]}
        merged = merge_business_models(m1, m2)
        self.assertEqual(merged['system_profile']['system_type'], '财务管理系统')
        self.assertEqual(len(merged['inferred_rules']), 1)

    def test_prompt_text_includes_inferred_rules(self):
        model = {
            'business_rules': [],
            'state_machines': [],
            'system_profile': {'system_type': '财务管理系统', 'confidence': 0.9},
            'inferred_rules': [{'id': 'IN-001', 'description': '有下游的凭证不可删除',
                                'confidence': 0.8, 'based_on': '凭证管理',
                                'rule_kind': 'state', 'executable': 'manual'}],
        }
        text = format_business_model_for_prompt(model)
        self.assertIn('财务管理系统', text)
        self.assertIn('IN-001', text)
        self.assertIn('有下游的凭证不可删除', text)

    def test_infer_rules_skips_llm_when_domain_disabled(self):
        from apps.requirement_analysis.business_model import infer_business_rules_from_profile

        config = SimpleNamespace(model_name='x', api_key='x', base_url='http://x/v1',
                                 max_tokens=100, temperature=0, top_p=1)
        profile = {'system_type': '斗地主游戏', 'infer_enabled': False,
                   'page_entities': [{'page_id': '/p', 'entity': '牌局', 'crud_entries': []}]}
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(side_effect=AssertionError('域白名单未命中时不应调用 LLM'))):
            rules = asyncio.run(infer_business_rules_from_profile(profile, [], config))
        self.assertEqual(rules, [])

    def test_infer_failure_returns_empty_not_raises(self):
        from apps.requirement_analysis.business_model import infer_business_rules_from_profile

        config = SimpleNamespace(model_name='x', api_key='x', base_url='http://127.0.0.1:1/v1',
                                 max_tokens=100, temperature=0, top_p=1)
        profile = {'system_type': '财务管理系统', 'infer_enabled': True, 'page_entities': []}
        with patch('apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                   new=AsyncMock(side_effect=RuntimeError('gateway 403'))):
            rules = asyncio.run(infer_business_rules_from_profile(profile, [], config))
        self.assertEqual(rules, [])
